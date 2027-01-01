"""ADRs 0009 / AI-01：next 向导的离线确定性、stage 判定与输出契约测试。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from cae_auto import cli, guide, study
from cae_auto.guide import STAGES, STEP_DEFS, GuideTargetError, build_next_payload

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "cases" / "_benchmarks" / "bolt_cover_case"
STEP_KEYS = ["inventory", "case", "plan", "run", "review", "adoption"]
STEP_STATUSES = {"done", "todo", "blocked", "warning"}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_study(
    tmp_path: Path,
    *,
    study_id: str = "nextstudy",
    mesh: dict | None = None,
    with_inventory: bool = True,
    with_case: bool = True,
    with_study_json: bool = True,
) -> dict[str, Path]:
    """按 start-case 布局构造最小 study（与 test_bugfix_study_cli._write_study 同构）。"""
    study_dir = tmp_path / "studies" / study_id
    for sub in ("01_geometry", "02_inventory", "03_case", "runs"):
        (study_dir / sub).mkdir(parents=True)

    model_bytes = (FIXTURE / "input" / "bolt_cover_case.step").read_bytes()
    final_model = study_dir / "01_geometry" / "source.step"
    final_model.write_bytes(model_bytes)

    raw = yaml.safe_load((FIXTURE / "case.yaml").read_text(encoding="utf-8"))
    raw["case_id"] = study_id
    raw["model"]["file"] = "../01_geometry/source.step"
    raw["mesh"] = {"decision": "default"} if mesh is None else mesh
    case_path = study_dir / "03_case" / "case.yaml"
    case_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    inventory = json.loads(
        (FIXTURE / "observed_inventory.json").read_text(encoding="utf-8")
    )
    inventory["model_sha256"] = _sha(model_bytes)
    inventory_text = json.dumps(inventory, ensure_ascii=False, indent=2)
    inventory_path = study_dir / "02_inventory" / "observed_inventory.json"
    if with_inventory:
        inventory_path.write_text(inventory_text, encoding="utf-8", newline="\n")
    inventory_sha = _sha(inventory_text.encode("utf-8"))

    study_json = {
        "schema_version": "1.0",
        "study_id": study_id,
        "created_at": "2026-12-21T00:00:00Z",
        "updated_at": "2026-12-21T00:00:00Z",
        "tool_version": "0.9.1",
        "model": {
            "source": {"path": str(final_model), "sha256": _sha(model_bytes)},
            "final": {
                "path": "01_geometry/source.step",
                "sha256": _sha(model_bytes),
            },
            "optimized": False,
        },
        "geometry_gate": {
            "decision": "skip",
            "mode": None,
            "config": None,
            "executed_at": "2026-12-21T00:00:00Z",
        },
        "inventory": {
            "path": "02_inventory/observed_inventory.json",
            "sha256": inventory_sha,
            "model_sha256": _sha(model_bytes),
        },
        "case": {
            "path": "03_case/case.yaml",
            "sha256": _sha(case_path.read_bytes()),
        },
        "mesh_gate": {"decision": "default"},
        "runs": [],
    }
    if with_study_json:
        (study_dir / "study.json").write_text(
            json.dumps(study_json, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if not with_case:
        case_path.unlink()
    return {
        "study_dir": study_dir,
        "case_path": case_path,
        "final_model": final_model,
        "inventory_path": inventory_path,
        "study_json": study_dir / "study.json",
    }


def _record_run(
    paths: dict[str, Path],
    *,
    run_id: str = "r01",
    case_id: str = "nextstudy",
    status: str = "succeeded",
    error: str | None = None,
) -> Path:
    study_dir = paths["study_dir"]
    run_dir = study_dir / "runs" / case_id / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    study.record_run(
        study_dir,
        run_id=run_id,
        kind="run-case",
        run_dir=run_dir,
        status=status,
        case_sha256=_sha(paths["case_path"].read_bytes()),
        model_sha256=_sha(paths["final_model"].read_bytes()),
        inventory_sha256=_sha(paths["inventory_path"].read_bytes()),
        metrics={},
        error=error,
    )
    return run_dir


def _assert_contract(payload: dict) -> None:
    expected_keys = {
        "schema_version",
        "study_dir",
        "study_id",
        "stage",
        "headline",
        "next_action",
        "blocking",
        "warnings",
        "steps",
        "details",
    }
    assert expected_keys.issubset(payload.keys())
    assert payload["schema_version"] == "1.0"
    assert payload["stage"] in STAGES
    assert isinstance(payload["headline"], str) and payload["headline"]
    assert isinstance(payload["blocking"], list)
    assert isinstance(payload["warnings"], list)
    for item in payload["blocking"]:
        assert {"code", "message", "fix"} <= set(item.keys())
    action = payload["next_action"]
    assert {"id", "title", "why", "command", "blocking", "manual"} <= set(action.keys())
    assert isinstance(action["command"], list)
    assert isinstance(action["blocking"], bool)
    assert isinstance(action["manual"], bool)
    assert [step["key"] for step in payload["steps"]] == STEP_KEYS
    for step in payload["steps"]:
        assert step["status"] in STEP_STATUSES
    assert isinstance(payload["details"], dict)
    # 全量 JSON 可序列化
    json.dumps(payload, ensure_ascii=False)


def _step_map(payload: dict) -> dict[str, str]:
    return {step["key"]: step["status"] for step in payload["steps"]}


def test_inventory_missing_stage(tmp_path: Path) -> None:
    paths = _write_study(tmp_path, with_inventory=False)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "inventory_missing"
    assert payload["blocking"][0]["code"] == "inventory_missing"
    assert _step_map(payload)["inventory"] == "blocked"
    assert payload["next_action"]["command"][:3] == [
        "cae-auto",
        "inventory",
        str(paths["case_path"].resolve()),
    ]
    assert payload["next_action"]["manual"] is False


def test_inventory_corrupt_is_structured_blocking(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    paths["inventory_path"].write_text("{not json", encoding="utf-8")
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "inventory_missing"
    assert payload["blocking"][0]["code"] == "inventory_unreadable"


def test_case_missing_stage(tmp_path: Path) -> None:
    paths = _write_study(tmp_path, with_case=False)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "case_missing"
    assert payload["blocking"][0]["code"] == "case_missing"
    assert payload["next_action"]["manual"] is True
    assert payload["next_action"]["command"] == []
    assert _step_map(payload)["inventory"] == "done"
    assert _step_map(payload)["case"] == "blocked"


def test_missing_study_json_is_structured_blocking(tmp_path: Path) -> None:
    paths = _write_study(tmp_path, with_study_json=False)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "inventory_missing"
    assert payload["blocking"][0]["code"] == "study_invalid"
    assert payload["next_action"]["manual"] is True


def test_corrupt_study_json_is_structured_blocking(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    paths["study_json"].write_text("{not json", encoding="utf-8")
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "inventory_missing"
    assert payload["blocking"][0]["code"] == "study_invalid"
    assert "study.json" in payload["blocking"][0]["message"]


def test_plan_fix_input_on_skeleton_case(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    paths["case_path"].write_text(
        'schema_version: "1.0"\ncase_id: "nextstudy"\ntitle: ""\n'
        "model:\n  file: ../01_geometry/source.step\n  units: mm\n"
        "mesh:\n  decision: ask\n",
        encoding="utf-8",
    )
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "plan_fix_input"
    assert payload["blocking"][0]["code"] == "case_invalid"
    assert _step_map(payload)["case"] == "blocked"
    assert _step_map(payload)["plan"] == "blocked"
    assert payload["next_action"]["manual"] is True
    assert payload["next_action"]["command"][:2] == ["cae-auto", "plan"]


def test_plan_fix_input_on_missing_material_rules(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    raw = yaml.safe_load(paths["case_path"].read_text(encoding="utf-8"))
    raw["selection_rules"].pop("face:F_fixed")
    paths["case_path"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "plan_fix_input"
    assert any(
        "missing selection_rules" in item["message"] for item in payload["blocking"]
    )


def test_preview_exception_becomes_structured_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _write_study(tmp_path)

    def _boom(*args, **kwargs):
        raise RuntimeError("preview exploded")

    monkeypatch.setattr(guide, "preview_case", _boom)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "plan_fix_input"
    assert any("preview exploded" in item["message"] for item in payload["blocking"])
    assert payload["next_action"]["manual"] is True


def test_plan_confirm_required_mesh_ask(tmp_path: Path) -> None:
    paths = _write_study(tmp_path, mesh={"decision": "ask"})
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "plan_confirm_required"
    assert payload["next_action"]["manual"] is True
    assert payload["next_action"]["command"] == []
    assert any(item["code"] == "mesh_decision" for item in payload["blocking"])
    assert _step_map(payload)["plan"] == "done"


def test_ready_to_run_stage(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "ready_to_run"
    command = payload["next_action"]["command"]
    assert command[:2] == ["cae-auto", "run-case"]
    assert str(paths["case_path"].resolve()) in command
    assert "--study" in command and str(paths["study_dir"].resolve()) in command
    assert "--run-id" in command
    assert payload["blocking"][0]["code"] == "run_pending"
    assert _step_map(payload)["run"] == "todo"


def test_case_unconfirmed_after_baseline_change(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    study.confirm_case(paths["study_dir"], operator="tester")
    paths["case_path"].write_text(
        paths["case_path"].read_text(encoding="utf-8") + "\n# draft edit\n",
        encoding="utf-8",
    )
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "case_unconfirmed"
    assert payload["blocking"][0]["code"] == "case_unconfirmed"
    assert payload["next_action"]["command"] == [
        "cae-auto",
        "study-confirm-case",
        str(paths["study_dir"].resolve()),
    ]


def test_failed_latest_run_is_blocking_with_retry(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    _record_run(paths, run_id="r01", status="failed", error="solver lease timeout")
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "ready_to_run"
    assert payload["next_action"]["id"] == "retry_run"
    failed = [item for item in payload["blocking"] if item["code"] == "last_run_failed"]
    assert failed and "solver lease timeout" in failed[0]["message"]
    assert payload["next_action"]["command"][:2] == ["cae-auto", "run-case"]
    assert _step_map(payload)["run"] == "blocked"


def test_run_needs_review_stage(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    run_dir = _record_run(paths)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "run_needs_review"
    assert payload["next_action"]["command"] == [
        "cae-auto",
        "review-run",
        str(run_dir.resolve()),
    ]
    assert payload["next_action"]["manual"] is False
    assert any(item["code"] == "review_missing" for item in payload["blocking"])
    steps = _step_map(payload)
    assert steps["run"] == "done"
    assert steps["review"] == "todo"


def test_run_needs_adoption_stage(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    run_dir = _record_run(paths)
    (run_dir / "review_summary.json").write_text("{}", encoding="utf-8")
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "run_needs_adoption"
    assert payload["next_action"]["manual"] is True
    assert payload["next_action"]["command"][:2] == ["cae-auto", "record-adoption"]
    assert any(item["code"] == "adoption_missing" for item in payload["blocking"])
    steps = _step_map(payload)
    assert steps["review"] == "done"
    assert steps["adoption"] == "todo"


def test_results_stale_stage(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    run_dir = _record_run(paths)
    (run_dir / "review_summary.json").write_text("{}", encoding="utf-8")
    (run_dir / "adoption.json").write_text("{}", encoding="utf-8")
    # 运行后修改 case.yaml：study_status.case_changed → 过期
    paths["case_path"].write_text(
        paths["case_path"].read_text(encoding="utf-8") + "\n# load tweak\n",
        encoding="utf-8",
    )
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "results_stale"
    stale = [item for item in payload["blocking"] if item["code"] == "results_stale"]
    assert stale and "case_changed" in stale[0]["message"]
    assert payload["next_action"]["id"] == "rerun_stale"
    assert payload["next_action"]["command"][:2] == ["cae-auto", "run-case"]
    assert payload["warnings"]


def test_stale_latest_run_blocks_review_and_adoption(tmp_path: Path) -> None:
    """过期运行不得建议 review/adoption：先以新 run_id 重跑。"""
    paths = _write_study(tmp_path)
    _record_run(paths)
    # 运行后修改 case.yaml：最新 run 相对当前输入过期
    paths["case_path"].write_text(
        paths["case_path"].read_text(encoding="utf-8") + "\n# load tweak\n",
        encoding="utf-8",
    )
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "results_stale"
    codes = [item["code"] for item in payload["blocking"]]
    assert "latest_run_stale" in codes
    assert "review_missing" not in codes and "adoption_missing" not in codes
    assert payload["next_action"]["id"] == "rerun_stale"
    assert payload["next_action"]["command"][:2] == ["cae-auto", "run-case"]
    assert payload["next_action"]["manual"] is False
    steps = _step_map(payload)
    assert steps["run"] == "warning"
    assert steps["review"] != "done" and steps["adoption"] != "done"


def test_done_stage_when_all_complete(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    run_dir = _record_run(paths)
    (run_dir / "review_summary.json").write_text("{}", encoding="utf-8")
    (run_dir / "adoption.json").write_text("{}", encoding="utf-8")
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "done"
    assert payload["blocking"] == []
    assert payload["next_action"]["blocking"] is False
    assert payload["next_action"]["command"] == []
    assert all(step["status"] == "done" for step in payload["steps"])


def test_case_path_target_detects_study(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    payload = build_next_payload(paths["case_path"])
    _assert_contract(payload)
    assert payload["study_id"] == "nextstudy"
    assert payload["study_dir"] == str(paths["study_dir"].resolve())
    assert payload["stage"] == "ready_to_run"


def test_empty_directory_is_structured_not_crash(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    payload = build_next_payload(empty)
    _assert_contract(payload)
    assert payload["stage"] == "inventory_missing"
    assert any(item["code"] == "study_invalid" for item in payload["blocking"])


def test_invalid_targets_raise_guide_target_error(tmp_path: Path) -> None:
    with pytest.raises(GuideTargetError):
        build_next_payload(tmp_path / "does-not-exist")
    not_yaml = tmp_path / "notes.txt"
    not_yaml.write_text("hello", encoding="utf-8")
    with pytest.raises(GuideTargetError):
        build_next_payload(not_yaml)
    with pytest.raises(GuideTargetError):
        build_next_payload("")


def test_cli_next_rejects_invalid_target_with_exit_code_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["next", str(tmp_path / "missing-study")])
    out = capsys.readouterr().out
    assert rc == 2
    payload = json.loads(out)
    assert payload["status"] == "rejected"
    assert payload["error"]


def test_cli_next_returns_json_and_is_read_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _write_study(tmp_path)
    before = {
        name: paths[name].read_bytes()
        for name in ("study_json", "case_path", "inventory_path")
    }
    rc = cli.main(["next", str(paths["study_dir"])])
    out_first = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out_first)
    _assert_contract(payload)
    assert payload["stage"] == "ready_to_run"
    assert payload["study_id"] == "nextstudy"

    rc2 = cli.main(["next", str(paths["case_path"])])
    out_second = capsys.readouterr().out
    assert rc2 == 0
    payload_second = json.loads(out_second)
    _assert_contract(payload_second)
    assert payload_second["stage"] == payload["stage"]
    assert payload_second["next_action"] == payload["next_action"]

    for name, data in before.items():
        assert paths[name].read_bytes() == data
    assert not (paths["study_dir"] / "runs" / "nextstudy").exists()


def test_cli_next_corrupt_study_exits_zero_with_blocking(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = _write_study(tmp_path)
    paths["study_json"].write_text("{broken", encoding="utf-8")
    rc = cli.main(["next", str(paths["study_dir"])])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload["stage"] == "inventory_missing"
    assert payload["blocking"][0]["code"] == "study_invalid"


def test_step_defs_are_fixed_six_items() -> None:
    assert [key for key, _ in STEP_DEFS] == STEP_KEYS
    for _, label in STEP_DEFS:
        assert isinstance(label, str) and label


def test_confirm_required_with_convergence_uses_mesh_convergence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mesh.decision=convergence 需要 allow_model_default_material 确认时，
    向导命令必须是 mesh-convergence（与预检 recommended_command 一致）。"""
    paths = _write_study(tmp_path)
    fake_preview = {
        "next_action": "confirm_required",
        "required_confirmations": ["allow_model_default_material"],
        "blockers": [],
        "mesh_gate": {
            "declared": True,
            "decision": "convergence",
            "pending": False,
            "options": [],
            "note": "mesh.decision=convergence：请运行 mesh-convergence 做网格收敛研究",
        },
    }
    monkeypatch.setattr(guide, "preview_case", lambda *args, **kwargs: fake_preview)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "plan_confirm_required"
    command = payload["next_action"]["command"]
    assert command[:2] == ["cae-auto", "mesh-convergence"]
    assert "--allow-model-default-material" in command


def test_study_status_failure_is_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """study_status 抛异常时不能落入 done（未知状态不得当作未过期）。"""
    paths = _write_study(tmp_path)

    def _boom(*args, **kwargs):
        raise RuntimeError("status exploded")

    monkeypatch.setattr(guide.study_module, "study_status", _boom)
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "study_status_unavailable"
    assert payload["stage"] != "done"
    assert any(item["code"] == "study_status_failed" for item in payload["blocking"])


def test_record_adoption_command_includes_scope_and_reviewer(tmp_path: Path) -> None:
    paths = _write_study(tmp_path)
    run_dir = _record_run(paths)
    (run_dir / "review_summary.json").write_text("{}", encoding="utf-8")
    payload = build_next_payload(paths["study_dir"])
    _assert_contract(payload)
    assert payload["stage"] == "run_needs_adoption"
    command = payload["next_action"]["command"]
    assert "--scope" in command and "--reviewer" in command
    fix_text = next(
        item["fix"] for item in payload["blocking"] if item["code"] == "adoption_missing"
    )
    assert "--scope" in fix_text and "--reviewer" in fix_text
