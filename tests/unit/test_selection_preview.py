"""Selection preview (Batch 2): group collection, script rendering, image compositing (no Workbench launch)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.ansys.selection_preview import (
    PREVIEW_LEGEND,
    _compose_preview_image,
    collect_preview_groups,
    render_selection_preview_script,
    run_selection_preview,
)

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inventory_samples"

CASE_TEXT = """schema_version: "1.0"
case_id: t_preview
model:
  file: model.stp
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


def _inventory() -> dict:
    return json.loads((FIXTURES / "ui_asm_acpt_20261224.json").read_text(encoding="utf-8"))


def _write_case(directory: Path) -> Path:
    (directory / "model.stp").write_text("solid stub\n", encoding="utf-8")
    case = directory / "case.yaml"
    case.write_text(CASE_TEXT, encoding="utf-8")
    return case


def test_collect_preview_groups_maps_bound_uses_and_candidates(tmp_path: Path) -> None:
    case = _write_case(tmp_path)
    groups = collect_preview_groups(case, _inventory())
    by_key = {group["key"]: group for group in groups}

    assert by_key["supports"]["face_ids"] == [94]
    assert by_key["supports"]["color"] == "#2f6feb"
    assert by_key["supports"]["ns_name"] == "PV_supports"
    assert by_key["loads"]["face_ids"] == [96]
    assert by_key["loads"]["color"] == "#d73a49"
    # 预选候选来自 suggest_selections（含固定/载荷候选）
    assert by_key["candidate"]["color"] == "#2ea043"
    assert 94 in by_key["candidate"]["face_ids"] and 96 in by_key["candidate"]["face_ids"]
    # 没有热 / 激励块时不产生 excitation 组
    assert "excitation" not in by_key


def test_render_script_is_ascii_and_embeds_groups() -> None:
    groups = [
        {"key": "supports", "ns_name": "PV_supports", "face_ids": [94]},
        {"key": "candidate", "ns_name": "PV_candidate", "face_ids": [94, 96]},
        {"key": "unknown_kind", "ns_name": "X", "face_ids": [1]},
    ]
    script = render_selection_preview_script(groups)
    assert script.isascii()
    assert "@GROUPS_JSON@" not in script
    assert "PV_supports" in script
    assert "SelectionTypeEnum.GeometryEntities" in script
    assert "mech_status.txt" in script
    assert '"unknown_kind"' not in script


def _make_preview_images(tmp_path: Path) -> tuple[Path, Path, Path]:
    from PIL import Image, ImageDraw

    base = Image.new("RGB", (120, 100), "white")
    base_path = tmp_path / "base.png"
    base.save(base_path)

    hi = Image.new("RGB", (120, 100), "white")
    ImageDraw.Draw(hi).rectangle([40, 40, 70, 70], fill=(210, 40, 40))
    hi_path = tmp_path / "group_loads.png"
    hi.save(hi_path)

    legend_only = Image.new("RGB", (120, 100), "white")
    ImageDraw.Draw(legend_only).rectangle([4, 4, 16, 16], fill=(210, 40, 40))
    legend_path = tmp_path / "group_supports.png"
    legend_only.save(legend_path)
    return base_path, hi_path, legend_path


def test_compose_paints_group_mask_excluding_legend_corner(tmp_path: Path) -> None:
    base_path, hi_path, legend_path = _make_preview_images(tmp_path)
    groups = [
        {"key": "loads", "label": "载荷", "color": "#d73a49"},
        {"key": "supports", "label": "固定约束", "color": "#2f6feb"},
    ]
    image, drawn, notes = _compose_preview_image(base_path, {"loads": str(hi_path), "supports": str(legend_path)}, groups)

    assert drawn == ["loads"]
    assert any(note.startswith("supports:") for note in notes)
    arr = image.load()
    # 被高亮矩形内部不再是纯白
    assert arr[55, 55] != (255, 255, 255)
    # 左上角图例区（被排除）仍是原底色
    assert arr[8, 8] == (255, 255, 255)
    # 矩形外保持底图白色
    assert arr[5, 80] == (255, 255, 255)


def test_compose_prefers_bound_colours_over_candidates(tmp_path: Path) -> None:
    """候选先画、已绑定用途后画：同一块面既是候选又是载荷时显示载荷色（红），不是候选绿。"""
    base_path, hi_path, _ = _make_preview_images(tmp_path)
    groups = [
        {"key": "candidate", "label": "预选候选", "color": "#2ea043"},
        {"key": "loads", "label": "载荷", "color": "#d73a49"},
    ]
    image, drawn, _notes = _compose_preview_image(
        base_path,
        {"loads": str(hi_path), "candidate": str(hi_path)},
        groups,
    )
    assert set(drawn) == {"loads", "candidate"}
    r, g, b = image.load()[55, 55]
    assert r > g + 20 and r > b + 20, f"重叠区应显示载荷的红色，实际 {(r, g, b)}"


def test_preview_legend_matches_ui_contract() -> None:
    assert [entry["key"] for entry in PREVIEW_LEGEND] == ["supports", "loads", "excitation", "candidate"]
    assert PREVIEW_LEGEND[0]["color"] == "#2f6feb"
    assert PREVIEW_LEGEND[1]["color"] == "#d73a49"
    assert PREVIEW_LEGEND[2]["color"] == "#e8890c"
    assert PREVIEW_LEGEND[3]["color"] == "#2ea043"


def test_run_selection_preview_validates_inputs(tmp_path: Path) -> None:
    case = _write_case(tmp_path)
    with pytest.raises(ValueError):
        run_selection_preview(case, study_dir=tmp_path, run_id="bad id!")
    with pytest.raises(FileNotFoundError):
        run_selection_preview(case, study_dir=tmp_path / "missing-study", run_id="pv01")

    study = tmp_path / "study"
    (study / "02_inventory").mkdir(parents=True)
    (study / "02_inventory" / "observed_inventory.json").write_text(
        json.dumps(_inventory()), encoding="utf-8"
    )
    (study / "04_preview" / "pv01").mkdir(parents=True)
    with pytest.raises(FileExistsError):
        run_selection_preview(case, study_dir=study, run_id="pv01")


def test_run_selection_preview_does_not_delete_preexisting_round_dir(tmp_path: Path) -> None:
    """遗留/并发的 round_dir 已存在时应拒绝覆盖并原样保留，不能被 finally 清掉。"""
    case = _write_case(tmp_path)
    study = tmp_path / "study"
    (study / "02_inventory").mkdir(parents=True)
    (study / "02_inventory" / "observed_inventory.json").write_text(
        json.dumps(_inventory()), encoding="utf-8"
    )
    run_root = tmp_path / "runs"
    round_dir = run_root / "t_preview" / "selection_preview_pv01"
    round_dir.mkdir(parents=True)
    marker = round_dir / "old_evidence.txt"
    marker.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        run_selection_preview(case, study_dir=study, run_id="pv01", run_root=run_root)
    assert marker.is_file(), "已存在的旧 round_dir 不能被清理掉"


def test_run_selection_preview_cleans_preview_dir_when_save_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cae_auto.ansys.selection_preview as sp
    from cae_auto.ansys.workbench_batch import WorkbenchBatchResult

    case = _write_case(tmp_path)
    study = tmp_path / "study"
    (study / "02_inventory").mkdir(parents=True)
    (study / "02_inventory" / "observed_inventory.json").write_text(
        json.dumps(_inventory()), encoding="utf-8"
    )
    run_root = tmp_path / "runs"
    round_dir = run_root / "t_preview" / "selection_preview_pv01"

    def fake_batch(*args, **kwargs):
        round_dir.mkdir(parents=True, exist_ok=True)
        base = round_dir / "base.png"
        base.write_bytes(b"base")
        (round_dir / "selection_preview_result.json").write_text(
            json.dumps({"images": {"base": str(base), "supports": str(base)}}),
            encoding="utf-8",
        )
        (round_dir / "DONE").write_text("ok", encoding="utf-8")
        return WorkbenchBatchResult(
            returncode=0,
            timed_out=False,
            duration_s=0.1,
            round_dir=str(round_dir),
            done=True,
            failed_marker=False,
            journal_log="",
            stdout_path="",
            stderr_path="",
        )

    class _BoomImage:
        def save(self, *args, **kwargs):
            raise OSError("disk full")

    monkeypatch.setattr(sp, "run_workbench_mechanical_batch", fake_batch)
    monkeypatch.setattr(
        sp,
        "_compose_preview_image",
        lambda *args, **kwargs: (_BoomImage(), ["supports"], ["note"]),
    )
    with pytest.raises(OSError, match="disk full"):
        run_selection_preview(case, study_dir=study, run_id="pv01", run_root=run_root)
    assert not (study / "04_preview" / "pv01").exists()

def test_preview_report_includes_topology_and_entity_selector_skipped(tmp_path: Path) -> None:
    from cae_auto.ansys.selection_preview import collect_preview_groups_report

    case = _write_case(tmp_path)
    text = case.read_text(encoding="utf-8") + """topology_optimization:
  design_region: face:F_load
  exclude_regions: [body:all]
  volume_fraction_percent: 50.0
"""
    case.write_text(text, encoding="utf-8")
    report = collect_preview_groups_report(case, _inventory())
    by_key = {group["key"]: group for group in report["groups"]}
    assert by_key["topology"]["face_ids"] == [96]
    assert by_key["topology"]["color"] == "#8250df"
    assert any(
        item["selector"] == "body:all" and item["reason"].startswith("entity_selector_unsupported")
        for item in report["skipped"]
    )
    assert all("reason" in item and "selector" in item for item in report["skipped"])

