from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from cae_auto import cli, convergence
from cae_auto.study import load_study

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "cases" / "_benchmarks" / "bolt_cover_case"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_study(tmp_path: Path, *, study_id: str = "bugstudy") -> tuple[Path, Path]:
    """按 start-case 的目录布局构造 study：01_geometry / 02_inventory / 03_case。"""
    study = tmp_path / "studies" / study_id
    (study / "01_geometry").mkdir(parents=True)
    (study / "02_inventory").mkdir(parents=True)
    (study / "03_case").mkdir(parents=True)
    (study / "runs").mkdir(parents=True)

    model_bytes = (FIXTURE / "input" / "bolt_cover_case.step").read_bytes()
    final_model = study / "01_geometry" / "source.step"
    final_model.write_bytes(model_bytes)

    raw = yaml.safe_load((FIXTURE / "case.yaml").read_text(encoding="utf-8"))
    raw["case_id"] = study_id
    raw["model"]["file"] = "../01_geometry/source.step"
    raw["mesh"] = {"decision": "default"}
    case_path = study / "03_case" / "case.yaml"
    case_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )

    inventory = json.loads(
        (FIXTURE / "observed_inventory.json").read_text(encoding="utf-8")
    )
    inventory["model_sha256"] = _sha(model_bytes)
    inventory_path = study / "02_inventory" / "observed_inventory.json"
    inventory_path.write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2), encoding="utf-8"
    )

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
            "sha256": _sha(inventory_path.read_bytes()),
            "model_sha256": _sha(model_bytes),
        },
        "case": {
            "path": "03_case/case.yaml",
            "sha256": _sha(case_path.read_bytes()),
        },
        "mesh_gate": {"decision": "default"},
        "runs": [],
    }
    (study / "study.json").write_text(
        json.dumps(study_json, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return study, case_path


def _write_convergence_case(study: Path) -> Path:
    raw = yaml.safe_load(
        (study / "03_case" / "case.yaml").read_text(encoding="utf-8")
    )
    raw["mesh"] = {"decision": "convergence"}
    path = study / "03_case" / "case_convergence.yaml"
    path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return path


def _run_cli(
    capsys: pytest.CaptureFixture[str], argv: list[str]
) -> tuple[int, dict[str, Any]]:
    rc = cli.main(argv)
    captured = capsys.readouterr()
    return rc, json.loads(captured.out)


def test_plan_finds_study_inventory_implicitly_and_via_study_option(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    study, case_path = _write_study(tmp_path)
    expected_inventory = (
        study / "02_inventory" / "observed_inventory.json"
    ).resolve()

    rc, payload = _run_cli(capsys, ["plan", str(case_path)])
    assert rc == 0
    assert Path(payload["inventory_path"]) == expected_inventory
    assert payload["inventory_exists"] is True
    assert not any("inventory missing" in b for b in payload["blockers"])

    rc, payload = _run_cli(
        capsys, ["plan", str(case_path), "--study", str(study)]
    )
    assert rc == 0
    assert Path(payload["inventory_path"]) == expected_inventory
    assert payload["inventory_exists"] is True
    assert not any("inventory missing" in b for b in payload["blockers"])

    custom_inventory = tmp_path / "custom_inventory.json"
    custom_inventory.write_bytes(expected_inventory.read_bytes())
    rc, payload = _run_cli(
        capsys,
        [
            "plan",
            str(case_path),
            "--study",
            str(study),
            "--inventory",
            str(custom_inventory),
        ],
    )
    assert rc == 0
    assert Path(payload["inventory_path"]) == custom_inventory.resolve()
    assert not any("inventory missing" in b for b in payload["blockers"])


def test_run_case_study_without_inventory_uses_study_inventory_and_records_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    study, case_path = _write_study(tmp_path)
    expected_inventory = (
        study / "02_inventory" / "observed_inventory.json"
    ).resolve()
    run_dir = study / "runs" / "r01"
    run_dir.mkdir(parents=True)
    captured: dict[str, Any] = {}

    def fake_run_case(case_yaml: Any, **kwargs: Any) -> SimpleNamespace:
        captured["case_yaml"] = Path(case_yaml)
        captured.update(kwargs)
        return SimpleNamespace(
            status="succeeded",
            run_dir=str(run_dir),
            metrics={"max_equivalent_stress_Pa": 123.0},
            error=None,
            to_dict=lambda: {
                "case_id": "bugstudy",
                "run_id": "r01",
                "status": "succeeded",
                "run_dir": str(run_dir),
                "metrics": {"max_equivalent_stress_Pa": 123.0},
                "error": None,
            },
        )

    monkeypatch.setattr(cli, "run_case", fake_run_case)
    rc, payload = _run_cli(
        capsys,
        ["run-case", str(case_path), "--run-id", "r01", "--study", str(study)],
    )
    assert rc == 0
    assert payload["status"] == "succeeded"
    assert Path(captured["inventory_path"]) == expected_inventory
    assert Path(captured["run_root"]) == (study / "runs").resolve()
    assert not (study / "03_case" / "observed_inventory.json").exists()

    study_data = load_study(study)
    assert len(study_data["runs"]) == 1
    run_record = study_data["runs"][0]
    assert run_record["run_id"] == "r01"
    assert run_record["kind"] == "run-case"
    assert run_record["status"] == "succeeded"
    assert run_record["run_dir"] == "runs/r01"
    assert run_record["metrics"] == {"max_equivalent_stress_Pa": 123.0}
    assert run_record["error"] is None
    assert study_data["mesh_gate"] == {"decision": "default"}


def test_mesh_convergence_finds_study_inventory_and_honors_explicit_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study, _case_path = _write_study(tmp_path)
    conv_case = _write_convergence_case(study)
    expected_inventory = (
        study / "02_inventory" / "observed_inventory.json"
    ).resolve()
    calls: list[dict[str, Any]] = []

    def fake_run_case(case_yaml: Any, **kwargs: Any) -> SimpleNamespace:
        calls.append({"case_yaml": Path(case_yaml), **kwargs})
        return SimpleNamespace(
            status="succeeded", metrics={"max_disp": 1.0}, error=None
        )

    monkeypatch.setattr(convergence.pipeline, "run_case", fake_run_case)
    result = convergence.run_mesh_convergence(
        conv_case,
        run_id="c01",
        run_root=study / "runs",
        timeout_s=30,
        setup_timeout_s=10,
    )
    assert result["status"] == "succeeded"
    assert result["converged"] is True
    assert len(calls) == 3
    for call in calls:
        assert Path(call["inventory_path"]) == expected_inventory
    run_dir = Path(result["run_dir"])
    assert run_dir.is_dir()
    for level in (1, 2, 3):
        assert (run_dir / "level_cases" / f"level_{level}.yaml").is_file()

    custom_inventory = tmp_path / "custom_inventory.json"
    custom_inventory.write_bytes(expected_inventory.read_bytes())
    calls.clear()
    result2 = convergence.run_mesh_convergence(
        conv_case,
        run_id="c02",
        run_root=study / "runs",
        inventory_path=custom_inventory,
        timeout_s=30,
        setup_timeout_s=10,
    )
    assert result2["status"] == "succeeded"
    assert len(calls) == 3
    for call in calls:
        assert Path(call["inventory_path"]) == custom_inventory.resolve()

    with pytest.raises(FileNotFoundError, match="inventory"):
        convergence.run_mesh_convergence(
            conv_case,
            run_id="c03",
            run_root=study / "runs",
            inventory_path=tmp_path / "missing_inventory.json",
        )


def test_mesh_convergence_cli_forwards_inventory_option(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    study, _case_path = _write_study(tmp_path)
    conv_case = _write_convergence_case(study)
    custom_inventory = tmp_path / "custom_inventory.json"
    custom_inventory.write_bytes(
        (study / "02_inventory" / "observed_inventory.json").read_bytes()
    )
    captured: dict[str, Any] = {}

    def fake_run_mesh_convergence(case_yaml: Any, **kwargs: Any) -> dict[str, Any]:
        captured["case_yaml"] = Path(case_yaml)
        captured.update(kwargs)
        return {"status": "succeeded"}

    monkeypatch.setattr(convergence, "run_mesh_convergence", fake_run_mesh_convergence)
    rc, payload = _run_cli(
        capsys,
        [
            "mesh-convergence",
            str(conv_case),
            "--run-id",
            "c01",
            "--run-root",
            str(study / "runs"),
            "--inventory",
            str(custom_inventory),
        ],
    )
    assert rc == 0
    assert payload == {"status": "succeeded"}
    assert captured["inventory_path"] == str(custom_inventory)
    assert captured["run_root"] == str(study / "runs")
    assert captured["run_id"] == "c01"

    captured.clear()
    rc, _payload = _run_cli(
        capsys,
        [
            "mesh-convergence",
            str(conv_case),
            "--run-id",
            "c02",
            "--run-root",
            str(study / "runs"),
        ],
    )
    assert rc == 0
    assert captured["inventory_path"] is None


def test_run_case_registration_failure_emits_single_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from cae_auto import study as study_module
    from cae_auto.pipeline import PipelineOutcome

    study, case_path = _write_study(tmp_path)
    outcome = PipelineOutcome(
        case_id="bugstudy",
        run_id="r01",
        analysis="static_loads",
        status="succeeded",
        run_dir=str(tmp_path / "runs" / "r01"),
        manifest_path=None,
        manifest_verified=True,
        transport_ok=True,
        duration_s=0.1,
        metrics={},
        assumptions=(),
        error=None,
    )
    monkeypatch.setattr(cli, "run_case", lambda *a, **k: outcome)

    def boom(*args, **kwargs):
        raise RuntimeError("registration boom")

    monkeypatch.setattr(study_module, "record_run", boom)
    rc = cli.main(["run-case", str(case_path), "--run-id", "r01", "--study", str(study)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["status"] == "succeeded"
    assert any("study_record_error" in item and "registration boom" in item for item in payload["warnings"])


def test_run_case_study_records_snapshot_hashes_from_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from cae_auto.pipeline import PipelineOutcome

    study, case_path = _write_study(tmp_path)
    outcome = PipelineOutcome(
        case_id="bugstudy",
        run_id="r02",
        analysis="static_loads",
        status="succeeded",
        run_dir=str(tmp_path / "runs" / "r02"),
        manifest_path=None,
        manifest_verified=True,
        transport_ok=True,
        duration_s=0.2,
        metrics={},
        assumptions=(),
        error=None,
        input_hashes={
            "case_sha256": "a" * 64,
            "model_sha256": "b" * 64,
            "inventory_sha256": "c" * 64,
        },
        mesh_decision="default",
    )
    monkeypatch.setattr(cli, "run_case", lambda *a, **k: outcome)
    rc = cli.main(["run-case", str(case_path), "--run-id", "r01", "--study", str(study)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    data = load_study(study)
    record = next(item for item in data["runs"] if item["run_id"] == "r01")
    assert record["case_sha256"] == "a" * 64
    assert record["model_sha256"] == "b" * 64
    assert record["inventory_sha256"] == "c" * 64
    assert payload["status"] == "succeeded"


def test_cli_rejects_study_and_run_root_together(tmp_path: Path, capsys) -> None:
    study = tmp_path / "study"
    study.mkdir()
    (study / "study.json").write_text(
        json.dumps({"schema_version": "1.0", "study_id": "s1"}), encoding="utf-8"
    )
    case = FIXTURE / "case.yaml"
    for argv in (
        ["run-case", str(case), "--run-id", "r1", "--study", str(study), "--run-root", str(tmp_path / "runs")],
        ["mesh-convergence", str(case), "--run-id", "c1", "--study", str(study), "--run-root", str(tmp_path / "runs")],
    ):
        capsys.readouterr()
        rc = cli.main(argv)
        out = json.loads(capsys.readouterr().out)
        assert rc == 2
        assert out["status"] == "rejected"
        assert "--run-root" in out["error"]
