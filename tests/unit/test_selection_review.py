"""Selection review loop (Batch 3): targets, script rendering, diff/apply, lock state, open/sync (no real Workbench)."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from cae_auto.ansys import selection_review as sr
from cae_auto.ansys.selection_review import (
    ReviewStaleError,
    apply_review_changes,
    clean_selection_review,
    collect_review_targets,
    compute_review_changes,
    format_change_summary,
    ns_name_for_selector,
    open_selection_review,
    project_lock_state,
    render_reopen_journal,
    render_review_read_script,
    render_review_setup_script,
    sync_selections_from_project,
)
from cae_auto.contract.loader import load_case_file

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inventory_samples"

CASE_TEXT = """schema_version: "1.0"
case_id: t_review
model:
  file: ../01_geometry/source.stp
  units: mm
materials:
  - target: body:all
    properties:
      youngs_modulus_Pa: 210000000000.0
      poisson_ratio: 0.3
      density_kg_m3: 7850.0
supports:
  - type: fixed
    target: face:F_fixed
loads:
  - type: force
    target: face:F_load
    vector_N: [0, 100, 0]
selection_rules:
  body:all: {mode: body_ids, ids: [0, 1]}
  face:F_fixed: {mode: face_ids, ids: [94]}
  face:F_load: {mode: face_ids, ids: [96]}
analysis_chain: static_structural
"""

SHARED_TARGET_CASE = CASE_TEXT.replace(
    "loads:\n  - type: force\n    target: face:F_load",
    "loads:\n  - type: force\n    target: face:F_fixed",
)


def _inventory() -> dict:
    return json.loads((FIXTURES / "ui_asm_acpt_20261224.json").read_text(encoding="utf-8"))


def _make_study(root: Path, case_text: str = CASE_TEXT) -> tuple[Path, Path]:
    study = root / "study_t"
    (study / "01_geometry").mkdir(parents=True, exist_ok=True)
    (study / "01_geometry" / "source.stp").write_text("solid stub\n", encoding="utf-8")
    inv_dir = study / "02_inventory"
    inv_dir.mkdir(parents=True, exist_ok=True)
    (inv_dir / "observed_inventory.json").write_text(json.dumps(_inventory()), encoding="utf-8")
    case_dir = study / "03_case"
    case_dir.mkdir(parents=True, exist_ok=True)
    case = case_dir / "case.yaml"
    case.write_text(case_text, encoding="utf-8")
    (study / "study.json").write_text(
        json.dumps({"schema_version": "1.0", "study_id": "study_t"}), encoding="utf-8"
    )
    return study, case


# ---------------------------------------------------------------------------
# targets / naming / scripts
# ---------------------------------------------------------------------------


def test_collect_review_targets_maps_supports_and_loads(tmp_path: Path) -> None:
    _, case_path = _make_study(tmp_path)
    bundle = load_case_file(case_path)
    targets, skipped = collect_review_targets(bundle.case, _inventory())
    assert skipped == []
    by_selector = {item["selector"]: item for item in targets}
    assert set(by_selector) == {"face:F_fixed", "face:F_load"}
    fixed = by_selector["face:F_fixed"]
    assert fixed["usage_labels"] == ["固定约束"]
    assert fixed["original_face_ids"] == [94]
    assert fixed["ns_name"] == "PV_F_fixed"
    load = by_selector["face:F_load"]
    assert load["usage_labels"] == ["力载荷"]
    assert load["original_face_ids"] == [96]
    assert load["ns_name"] == "PV_F_load"


def test_collect_review_targets_merges_shared_selector_and_skips_unknown(tmp_path: Path) -> None:
    _, case_path = _make_study(tmp_path, SHARED_TARGET_CASE)
    bundle = load_case_file(case_path)
    targets, skipped = collect_review_targets(bundle.case, _inventory())
    assert len(targets) == 1
    assert targets[0]["selector"] == "face:F_fixed"
    assert targets[0]["usage_labels"] == ["固定约束", "力载荷"]
    assert targets[0]["original_face_ids"] == [94]
    assert skipped == []

    # support 指向未定义的选择器 → 进 skipped，不阻塞其他目标
    undefined_case = CASE_TEXT.replace("target: face:F_fixed", "target: face:no_such_rule", 1)
    case_path.write_text(undefined_case, encoding="utf-8")
    bundle = load_case_file(case_path)
    targets, skipped = collect_review_targets(bundle.case, _inventory())
    assert [item["selector"] for item in targets] == ["face:F_load"]
    assert skipped and skipped[0]["selector"] == "face:no_such_rule"


def test_ns_name_sanitizes_and_uniquifies() -> None:
    taken: set[str] = set()
    assert ns_name_for_selector("face:固定面B", taken) == "PV_固定面B"
    again = ns_name_for_selector("face:固定面B", taken)
    assert again == "PV_固定面B_2"
    assert ns_name_for_selector("face:a b/c:d", set()) == "PV_a_b_c_d"


def test_render_scripts_are_ascii_and_embed_targets(tmp_path: Path) -> None:
    setup = render_review_setup_script(
        [{"ns_name": "PV_固定面B", "original_face_ids": [94, 96]}]
    )
    assert setup.isascii()
    assert "@TARGETS_JSON@" not in setup
    assert "AddNamedSelection" in setup
    assert "review_setup_result.json" in setup
    assert "\\u56fa" in setup and "\\u5b9a" in setup

    sync_dir = tmp_path / "sync_round"
    read = render_review_read_script(sync_dir)
    assert read.isascii()
    assert "readback.json" in read
    assert "NamedSelection" in read
    assert "@SYNC_DIR@" not in read

    proj = tmp_path / "proj" / "proj.wbpj"
    journal = render_reopen_journal(proj, sync_dir, setup_timeout_s=77)
    assert journal.isascii()
    assert "Open(FilePath=" in journal
    assert "SETUP_TIMEOUT_S = 77" in journal
    assert json.dumps(str(proj.resolve())) in journal

    with pytest.raises(ValueError):
        render_review_read_script(tmp_path / "中文目录")


def test_project_lock_state_free_stale_missing(tmp_path: Path) -> None:
    proj = tmp_path / "proj" / "proj.wbpj"
    assert project_lock_state(proj) == "missing"
    proj.parent.mkdir(parents=True)
    proj.write_text("<project/>", encoding="utf-8")
    assert project_lock_state(proj) == "free"
    lock = proj.parent / "proj_files" / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("26472\nMAVIS\n", encoding="utf-8")
    # .lock 在但 .wbpj 可写 → 强杀残留锁
    assert project_lock_state(proj) == "stale"
    lock.unlink()
    assert project_lock_state(proj) == "free"


# ---------------------------------------------------------------------------
# diff / apply
# ---------------------------------------------------------------------------


def _manifest() -> dict:
    return {
        "schema_version": "1.0",
        "review_id": "rv1",
        "targets": [
            {
                "selector": "face:F_fixed",
                "ns_name": "PV_F_fixed",
                "usage_labels": ["固定约束"],
                "mode": "face_ids",
                "original_face_ids": [94],
            },
            {
                "selector": "face:F_load",
                "ns_name": "PV_F_load",
                "usage_labels": ["力载荷"],
                "mode": "face_ids",
                "original_face_ids": [96],
            },
        ],
    }


def test_compute_review_changes_marks_unchanged_and_changed() -> None:
    readback = {
        "named_selections": [
            {"name": "PV_F_fixed", "face_ids": [94]},
            {"name": "PV_F_load", "face_ids": [104, 96]},
        ]
    }
    changes, problems = compute_review_changes(_manifest(), readback)
    assert problems == []
    by_selector = {item["selector"]: item for item in changes}
    assert by_selector["face:F_fixed"]["status"] == "unchanged"
    load = by_selector["face:F_load"]
    assert load["status"] == "changed"
    assert load["before_face_ids"] == [96]
    assert load["after_face_ids"] == [96, 104]
    assert load["added"] == [104]
    assert load["removed"] == []
    assert format_change_summary(by_selector["face:F_fixed"]) == "固定约束：保持 1 个面"
    assert format_change_summary(load) == "力载荷：改为 2 个面（+1 / -0）"


def test_compute_review_changes_current_rule_ids_overrides_before() -> None:
    readback = {"named_selections": [{"name": "PV_F_load", "face_ids": [96, 104]}]}
    changes, _problems = compute_review_changes(
        _manifest(),
        readback,
        current_rule_ids={"face:F_load": [96, 104]},
    )
    load = next(item for item in changes if item["selector"] == "face:F_load")
    assert load["status"] == "unchanged"


def test_compute_review_changes_reports_missing_empty_and_unknown_faces() -> None:
    readback = {
        "named_selections": [
            {"name": "PV_F_load", "face_ids": []},
        ]
    }
    changes, problems = compute_review_changes(_manifest(), readback, inventory_face_ids={94, 96, 104})
    by_selector = {item["selector"]: item for item in changes}
    assert by_selector["face:F_fixed"]["status"] == "missing"
    assert by_selector["face:F_load"]["status"] == "invalid"
    assert any("找不到" in item for item in problems)
    assert any("0 个面" in item for item in problems)

    unknown_readback = {
        "named_selections": [
            {"name": "PV_F_fixed", "face_ids": [94]},
            {"name": "PV_F_load", "face_ids": [9999]},
        ]
    }
    changes, problems = compute_review_changes(
        _manifest(), unknown_readback, inventory_face_ids={94, 96, 104}
    )
    load = next(item for item in changes if item["selector"] == "face:F_load")
    assert load["status"] == "invalid"
    assert load["unknown_face_ids"] == [9999]
    assert any("不在当前盘点" in item for item in problems)


def test_apply_review_changes_updates_only_target_rule(tmp_path: Path) -> None:
    _study, case_path = _make_study(tmp_path)
    changes = [
        {
            "selector": "face:F_load",
            "status": "changed",
            "before_face_ids": [96],
            "after_face_ids": [96, 104],
            "added": [104],
            "removed": [],
        },
        {"selector": "face:F_fixed", "status": "unchanged", "before_face_ids": [94], "after_face_ids": [94]},
    ]
    sha_before, sha_after = apply_review_changes(case_path, changes)
    assert sha_before != sha_after
    data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    assert data["selection_rules"]["face:F_load"] == {"mode": "face_ids", "ids": [96, 104]}
    assert data["selection_rules"]["face:F_fixed"] == {"mode": "face_ids", "ids": [94]}
    assert data["selection_rules"]["body:all"] == {"mode": "body_ids", "ids": [0, 1]}
    assert data["supports"][0]["target"] == "face:F_fixed"
    # 写回后的 case 仍能通过契约加载
    bundle = load_case_file(case_path)
    assert bundle.case.selection_rules["face:F_load"].ids == [96, 104]

    # 无 changed 时不改文件
    same_a, same_b = apply_review_changes(case_path, [{"selector": "face:F_fixed", "status": "unchanged"}])
    assert same_a == same_b


# ---------------------------------------------------------------------------
# open / sync orchestration (mocked Workbench)
# ---------------------------------------------------------------------------


def test_open_selection_review_creates_manifest_and_launches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    study, case_path = _make_study(tmp_path)
    run_root = tmp_path / "runs"
    launched: list[tuple] = []

    def fake_batch(round_dir, **kwargs):
        rdir = Path(round_dir)
        rdir.mkdir(parents=True)
        (rdir / "proj").mkdir()
        (rdir / "proj" / "proj.wbpj").write_text("<project/>", encoding="utf-8")
        script = kwargs["mech_setup_script"]
        line = next(item for item in script.splitlines() if item.startswith("TARGETS = json.loads("))
        literal = line[len("TARGETS = json.loads("):-1]
        embedded = json.loads(json.loads(literal))
        results = {
            "named_selections": [
                {"ns_name": item["ns_name"], "face_ids": item["face_ids"]} for item in embedded
            ],
            "errors": [],
        }
        (rdir / "review_setup_result.json").write_text(json.dumps(results), encoding="utf-8")
        return SimpleNamespace(done=True, returncode=0, timed_out=False, failed_marker=False)

    def fake_launch(project_path, *, version="252"):
        launched.append((Path(project_path), version))
        return 4321

    monkeypatch.setattr(sr, "run_workbench_mechanical_batch", fake_batch)
    monkeypatch.setattr(sr, "launch_workbench_interactive", fake_launch)

    payload = open_selection_review(
        case_path,
        study_dir=study,
        review_id="rv-probe",
        run_root=run_root,
    )
    assert payload["status"] == "ok"
    assert payload["launched"] is True
    assert payload["pid"] == 4321
    assert [item["selector"] for item in payload["targets"]] == ["face:F_fixed", "face:F_load"]
    review_dir = Path(payload["review_dir"])
    assert review_dir.is_dir()
    manifest = json.loads((review_dir / "review_manifest.json").read_text(encoding="utf-8"))
    assert manifest["review_id"] == "rv-probe"
    assert manifest["study_id"] == "study_t"
    assert manifest["targets"][0]["ns_name"] == "PV_F_fixed"
    assert manifest["case_sha256"] == sr.sha256_file(case_path)
    assert manifest["model_sha256"] == sr.sha256_file(study / "01_geometry" / "source.stp")
    inventory_path = study / "02_inventory" / "observed_inventory.json"
    assert manifest["inventory_sha256"] == sr.sha256_file(inventory_path)
    for target in manifest["targets"]:
        signature = target["geometry_signature"]
        assert signature["face_count"] == len(target["original_face_ids"])
        assert signature["missing_face_ids"] == []
    evidence = study / "04_preview" / "rv-probe" / "review_manifest.json"
    assert evidence.is_file()
    assert launched and launched[0][0].name == "proj.wbpj"

    # 同 review_id 再来一次 → 拒绝覆盖
    with pytest.raises(FileExistsError):
        open_selection_review(case_path, study_dir=study, review_id="rv-probe", run_root=run_root)


def test_open_selection_review_refuses_when_another_review_is_active(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study, case_path = _make_study(tmp_path)
    run_root = tmp_path / "runs"
    active_proj = run_root / "reviews" / "study_t" / "rv-open" / "proj" / "proj.wbpj"
    active_proj.parent.mkdir(parents=True)
    active_proj.write_text("<project/>", encoding="utf-8")
    os.chmod(active_proj, stat.S_IREAD)  # 模拟 GUI 占用：.wbpj 不可写

    try:
        assert project_lock_state(active_proj) == "active"
        with pytest.raises(RuntimeError, match="已有打开的 Workbench 复核窗口"):
            open_selection_review(case_path, study_dir=study, review_id="rv-next", run_root=run_root)
    finally:
        os.chmod(active_proj, stat.S_IWRITE | stat.S_IREAD)


def test_open_selection_review_does_not_delete_foreign_dir_on_concurrent_create(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """预检后并发冒出来的 review_dir 不是本次创建的：FileExistsError 时不能把别人目录删掉。"""
    study, case_path = _make_study(tmp_path)
    run_root = tmp_path / "runs"

    def fake_batch(round_dir, **kwargs):
        rdir = Path(round_dir)
        rdir.mkdir(parents=True)
        (rdir / "foreign.txt").write_text("other caller", encoding="utf-8")
        raise FileExistsError("round_dir 已存在，拒绝覆盖旧证据")

    monkeypatch.setattr(sr, "run_workbench_mechanical_batch", fake_batch)
    with pytest.raises(FileExistsError):
        open_selection_review(case_path, study_dir=study, review_id="rv-race", run_root=run_root)
    foreign = run_root / "reviews" / "study_t" / "rv-race" / "foreign.txt"
    assert foreign.is_file(), "并发冒出来的 review 目录不能被删"
    assert not (study / "04_preview" / "rv-race").exists()


def test_open_selection_review_cleans_up_when_evidence_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """批处理成功但证据写盘失败：要清理本次创建的 review_dir 与 evidence 目录，不留 7 MB 半成品。"""
    study, case_path = _make_study(tmp_path)
    run_root = tmp_path / "runs"

    def fake_batch(round_dir, **kwargs):
        rdir = Path(round_dir)
        rdir.mkdir(parents=True)
        (rdir / "proj").mkdir()
        (rdir / "proj" / "proj.wbpj").write_text("<project/>", encoding="utf-8")
        script = kwargs["mech_setup_script"]
        line = next(item for item in script.splitlines() if item.startswith("TARGETS = json.loads("))
        embedded = json.loads(json.loads(line[len("TARGETS = json.loads("):-1]))
        results = {
            "named_selections": [
                {"ns_name": item["ns_name"], "face_ids": item["face_ids"]} for item in embedded
            ],
            "errors": [],
        }
        (rdir / "review_setup_result.json").write_text(json.dumps(results), encoding="utf-8")
        return SimpleNamespace(done=True, returncode=0, timed_out=False, failed_marker=False)

    real_write = sr.write_json_atomic

    def flaky_write(path, data):
        target = Path(path)
        if "04_preview" in str(target):
            raise OSError("disk full")
        return real_write(path, data)

    monkeypatch.setattr(sr, "run_workbench_mechanical_batch", fake_batch)
    monkeypatch.setattr(sr, "write_json_atomic", flaky_write)
    with pytest.raises(OSError):
        open_selection_review(case_path, study_dir=study, review_id="rv-broken", run_root=run_root)
    assert not (run_root / "reviews" / "study_t" / "rv-broken").exists()
    assert not (study / "04_preview" / "rv-broken").exists()


def _prepare_review_dir(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    study, case_path = _make_study(tmp_path)
    run_root = tmp_path / "runs"
    review_dir = run_root / "reviews" / "study_t" / "rv1"
    (review_dir / "proj").mkdir(parents=True)
    (review_dir / "proj" / "proj.wbpj").write_text("<project/>", encoding="utf-8")
    inventory_path = study / "02_inventory" / "observed_inventory.json"
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    manifest = {
        "schema_version": "1.0",
        "review_id": "rv1",
        "study_id": "study_t",
        "study_dir": str(study),
        "case_path": str(case_path),
        "case_sha256": sr.sha256_file(case_path),
        "model_sha256": sr.sha256_file(study / "01_geometry" / "source.stp"),
        "inventory_path": str(inventory_path),
        "inventory_sha256": sr.sha256_file(inventory_path),
        "project_path": str(review_dir / "proj" / "proj.wbpj"),
        "review_dir": str(review_dir),
        "targets": [
            {
                "selector": "face:F_fixed",
                "ns_name": "PV_F_fixed",
                "usage_labels": ["固定约束"],
                "mode": "face_ids",
                "original_face_ids": [94],
                "geometry_signature": sr.target_geometry_signature(inventory, [94]),
            },
            {
                "selector": "face:F_load",
                "ns_name": "PV_F_load",
                "usage_labels": ["力载荷"],
                "mode": "face_ids",
                "original_face_ids": [96],
                "geometry_signature": sr.target_geometry_signature(inventory, [96]),
            },
        ],
    }
    (review_dir / "review_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return study, case_path, run_root, review_dir


def test_sync_reads_named_selections_updates_case_and_cleans_review_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    calls: list[tuple] = []

    def fake_readback(project_path, rdir, **kwargs):
        calls.append((Path(project_path), Path(rdir)))
        return {
            "named_selections": [
                {"name": "PV_F_fixed", "face_ids": [94]},
                {"name": "PV_F_load", "face_ids": [96, 104]},
            ],
            "bound_objects": [],
        }

    monkeypatch.setattr(sr, "_run_existing_project_readback", fake_readback)

    payload = sync_selections_from_project(
        case_path, study_dir=study, review_id="rv1", run_root=run_root
    )
    assert payload["status"] == "ok"
    assert payload["applied"] is True
    assert payload["cleaned_review_dir"] is True
    assert "固定约束：保持 1 个面" in payload["summary"]
    assert "力载荷：改为 2 个面（+1 / -0）" in payload["summary"]
    assert calls and calls[0][1] == review_dir
    data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    assert data["selection_rules"]["face:F_load"] == {"mode": "face_ids", "ids": [96, 104]}
    assert data["selection_rules"]["face:F_fixed"] == {"mode": "face_ids", "ids": [94]}
    assert (study / "04_preview" / "rv1" / "sync_result.json").is_file()
    assert (study / "04_preview" / "rv1" / "review_manifest.json").is_file()
    assert not review_dir.exists()

    # 已清理后再次 sync → 清单不存在
    with pytest.raises(FileNotFoundError):
        sync_selections_from_project(case_path, study_dir=study, review_id="rv1", run_root=run_root)


def test_sync_rejects_when_project_is_active(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    proj = review_dir / "proj" / "proj.wbpj"
    os.chmod(proj, stat.S_IREAD)
    try:
        with pytest.raises(RuntimeError, match="Workbench 窗口还开着"):
            sync_selections_from_project(case_path, study_dir=study, review_id="rv1", run_root=run_root)
    finally:
        os.chmod(proj, stat.S_IWRITE | stat.S_IREAD)
    assert review_dir.exists(), "锁冲突时不能破坏/清理工程"


def test_sync_cleans_stale_lock_and_writes_unchanged_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    lock = review_dir / "proj" / "proj_files" / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("26472\nMAVIS\n", encoding="utf-8")
    before_text = case_path.read_text(encoding="utf-8")

    monkeypatch.setattr(
        sr,
        "_run_existing_project_readback",
        lambda project_path, rdir, **kwargs: {
            "named_selections": [
                {"name": "PV_F_fixed", "face_ids": [94]},
                {"name": "PV_F_load", "face_ids": [96]},
            ],
            "bound_objects": [],
        },
    )
    payload = sync_selections_from_project(case_path, study_dir=study, review_id="rv1", run_root=run_root)
    assert payload["stale_lock_cleaned"] is True
    assert payload["applied"] is False
    assert not lock.exists()
    assert case_path.read_text(encoding="utf-8") == before_text
    assert not review_dir.exists()
    result = json.loads((study / "04_preview" / "rv1" / "sync_result.json").read_text(encoding="utf-8"))
    assert result["applied"] is False
    assert all(item["status"] == "unchanged" for item in result["changes"])


def test_sync_rejects_manifest_without_case_path_and_keeps_review_dir(tmp_path: Path) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    manifest_path = review_dir / "review_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.pop("case_path")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="case_path"):
        sync_selections_from_project(case_path, study_dir=study, review_id="rv1", run_root=run_root)
    assert review_dir.exists()


def test_sync_rejects_manifest_without_targets_and_keeps_review_dir(tmp_path: Path) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    manifest_path = review_dir / "review_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"] = []
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="targets"):
        sync_selections_from_project(case_path, study_dir=study, review_id="rv1", run_root=run_root)
    assert review_dir.exists()


def test_study_id_of_rejects_invalid_study_json_id(tmp_path: Path) -> None:
    study = tmp_path / "study_bad"
    study.mkdir()
    (study / "study.json").write_text(
        json.dumps({"schema_version": "1.0", "study_id": "../../evil"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="study_id"):
        sr._study_id_of(study)


def test_sync_rejects_non_ascii_review_dir_before_side_effects(tmp_path: Path) -> None:
    study, case_path = _make_study(tmp_path)
    review_dir = tmp_path / "中文复核"
    (review_dir / "proj").mkdir(parents=True)
    project = review_dir / "proj" / "proj.wbpj"
    project.write_text("<project/>", encoding="utf-8")
    lock = review_dir / "proj" / "proj_files" / ".lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("26472\nMAVIS\n", encoding="utf-8")
    (review_dir / "review_manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "review_id": "rv1",
                "case_path": str(case_path),
                "project_path": str(project),
                "targets": [{"selector": "face:F_fixed", "ns_name": "PV_F_fixed"}],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="ASCII"):
        sync_selections_from_project(case_path, study_dir=study, review_dir=review_dir)
    assert lock.exists(), "ASCII 预检失败前不能删残留锁"
    assert not (review_dir / "sync_round").exists(), "ASCII 预检失败前不能建 sync_round"


def test_sync_rejects_invalid_manifest_review_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    manifest_path = review_dir / "review_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["review_id"] = "../evil"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="review_id"):
        sync_selections_from_project(case_path, study_dir=study, review_id="rv1", run_root=run_root)
    assert review_dir.exists()


def test_open_selection_review_rechecks_active_review_after_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study, case_path = _make_study(tmp_path)
    run_root = tmp_path / "runs"
    active_proj = run_root / "reviews" / "study_t" / "rv-other" / "proj" / "proj.wbpj"

    def fake_batch(round_dir, **kwargs):
        rdir = Path(round_dir)
        rdir.mkdir(parents=True)
        (rdir / "proj").mkdir()
        (rdir / "proj" / "proj.wbpj").write_text("<project/>", encoding="utf-8")
        script = kwargs["mech_setup_script"]
        line = next(item for item in script.splitlines() if item.startswith("TARGETS = json.loads("))
        embedded = json.loads(json.loads(line[len("TARGETS = json.loads("):-1]))
        results = {
            "named_selections": [
                {"ns_name": item["ns_name"], "face_ids": item["face_ids"]}
                for item in embedded
            ],
            "errors": [],
        }
        (rdir / "review_setup_result.json").write_text(json.dumps(results), encoding="utf-8")
        active_proj.parent.mkdir(parents=True, exist_ok=True)
        active_proj.write_text("<project/>", encoding="utf-8")
        os.chmod(active_proj, stat.S_IREAD)
        return SimpleNamespace(done=True, returncode=0, timed_out=False, failed_marker=False)

    monkeypatch.setattr(sr, "run_workbench_mechanical_batch", fake_batch)
    try:
        with pytest.raises(RuntimeError, match="已有打开的 Workbench 复核窗口"):
            open_selection_review(
                case_path,
                study_dir=study,
                review_id="rv-race2",
                run_root=run_root,
                launch_gui=False,
            )
        assert not (run_root / "reviews" / "study_t" / "rv-race2").exists()
        assert not (study / "04_preview" / "rv-race2").exists()
    finally:
        os.chmod(active_proj, stat.S_IWRITE | stat.S_IREAD)

def _fake_readback_changed(project_path, rdir, **kwargs):
    return {
        "named_selections": [
            {"name": "PV_F_fixed", "face_ids": [94]},
            {"name": "PV_F_load", "face_ids": [96, 104]},
        ],
        "bound_objects": [],
    }


@pytest.mark.parametrize(
    ("mutate", "expected_reason"),
    [
        ("case", "case_changed"),
        ("model", "model_changed"),
        ("inventory", "inventory_changed"),
        ("target_signature", "target_geometry_changed:face:F_load"),
    ],
)
def test_sync_fails_closed_with_review_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutate: str, expected_reason: str
) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    if mutate == "case":
        case_path.write_text(CASE_TEXT + "\n# edited\n", encoding="utf-8")
    elif mutate == "model":
        (study / "01_geometry" / "source.stp").write_text(
            "solid changed\n", encoding="utf-8"
        )
    elif mutate == "inventory":
        inv_path = study / "02_inventory" / "observed_inventory.json"
        inv_path.write_text(json.dumps(_inventory()) + "\n", encoding="utf-8")
    else:
        manifest_path = review_dir / "review_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["targets"][1]["geometry_signature"]["area_sum_raw"] = 1.0
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(sr, "_run_existing_project_readback", _fake_readback_changed)
    before = case_path.read_bytes()
    with pytest.raises(ReviewStaleError, match=expected_reason):
        sync_selections_from_project(
            case_path, study_dir=study, review_id="rv1", run_root=run_root
        )
    assert review_dir.exists()
    assert case_path.read_bytes() == before

    with pytest.raises(ValueError, match="force-reason"):
        sync_selections_from_project(
            case_path,
            study_dir=study,
            review_id="rv1",
            run_root=run_root,
            force=True,
        )
    payload = sync_selections_from_project(
        case_path,
        study_dir=study,
        review_id="rv1",
        run_root=run_root,
        force=True,
        force_reason="reviewed manually",
    )
    assert payload["status"] == "ok"
    assert payload["force_used"] is True
    assert payload["force_reason"] == "reviewed manually"
    assert expected_reason in payload["stale_reasons"]


def test_sync_backs_up_case_and_reports_rule_mode_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    manifest_path = review_dir / "review_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["targets"][1]["mode"] = "body_extreme_centroid"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    original = case_path.read_bytes()
    monkeypatch.setattr(sr, "_run_existing_project_readback", _fake_readback_changed)
    payload = sync_selections_from_project(
        case_path, study_dir=study, review_id="rv1", run_root=run_root
    )
    backup = case_path.with_name(case_path.name + ".bak")
    assert backup.is_file()
    assert backup.read_bytes() == original
    assert payload["backup_path"] == str(backup)
    assert payload["comment_loss_risk"] is True
    assert payload["rule_mode_changed"] == ["face:F_load"]
    assert any("body_extreme_centroid" in item and "face_ids" in item for item in payload["summary"])
    result = json.loads(
        (study / "04_preview" / "rv1" / "sync_result.json").read_text(encoding="utf-8")
    )
    assert result["rule_mode_changed"] == ["face:F_load"]
    changed = [item for item in result["changes"] if item["status"] == "changed"]
    assert changed[0]["rule_mode_changed"] is True
    assert changed[0]["before_mode"] == "body_extreme_centroid"


def test_clean_selection_review_discards_without_touching_case(
    tmp_path: Path,
) -> None:
    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    before = case_path.read_bytes()
    payload = clean_selection_review(
        study_dir=study, review_id="rv1", run_root=run_root
    )
    assert payload["status"] == "cleaned"
    assert not review_dir.exists()
    assert case_path.read_bytes() == before
    with pytest.raises(FileNotFoundError):
        clean_selection_review(study_dir=study, review_id="rv1", run_root=run_root)


def test_cli_sync_reports_review_stale_and_clean_command_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from cae_auto import cli

    study, case_path, run_root, review_dir = _prepare_review_dir(tmp_path)
    manifest_path = review_dir / "review_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["case_sha256"] = "0" * 64
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setattr(sr, "_run_existing_project_readback", _fake_readback_changed)
    code = cli.main(
        [
            "sync-selections-from-project",
            str(case_path),
            "--study",
            str(study),
            "--review-dir",
            str(review_dir),
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert code == 2
    assert out["status"] == "review_stale"
    assert "case_changed" in out["error"]
    assert review_dir.exists()

    code_clean = cli.main(
        [
            "clean-selection-review",
            str(case_path),
            "--study",
            str(study),
            "--review-dir",
            str(review_dir),
        ]
    )
    cleaned = json.loads(capsys.readouterr().out)
    assert code_clean == 0
    assert cleaned["status"] == "cleaned"
    assert not review_dir.exists()

