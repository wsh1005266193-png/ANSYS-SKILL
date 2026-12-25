from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path

import pytest

from sim_geom_opt import cli
import sim_geom_opt.optimizer as optimizer_module
from sim_geom_opt.config import (
    FeatureRules,
    ResolvedTolerances,
    config_from_mapping,
    load_config,
)
from sim_geom_opt.features import (
    FaceGeometry,
    FaceInfo,
    _FULL_CIRCLE_MAX_GAP_RAD,
    _classify_cylinder_groups,
    group_summary,
)
from sim_geom_opt.geometry import (
    BBox3,
    GeometryError,
    cleanup_stale_temp_files,
    export_step,
    extract_solids,
    free_non_solid_topologies,
    load_shape,
    shape_bbox,
    shape_volume,
)
from sim_geom_opt.optimizer import (
    ProtectedFaceRef,
    _unify_same_domain,
    _verify_exported_solids,
    inspect_file,
    optimize_file,
)


TOL = ResolvedTolerances(
    small_fillet_radius=1.5,
    small_chamfer_width=1.0,
    small_hole_radius=2.0,
    small_boss_radius=2.0,
    small_boss_height=4.0,
    sliver_width=0.5,
    tiny_face_area=1.0,
    sliver_max_area=10.0,
    protection_margin=0.0,
    max_volume_change_percent=2.0,
)
RULES = FeatureRules(
    fillets=True,
    chamfers=True,
    sliver_faces=True,
    planar_slivers=True,
    small_holes=True,
    small_bosses=True,
)


def _write_config(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _ang_samples(start: float, end: float, step: float = 0.04) -> tuple[float, ...]:
    span = end - start
    count = max(12, int(math.ceil(span / step)) + 1)
    return tuple(((start + span * i / (count - 1)) % (2.0 * math.pi)) for i in range(count))


def _cyl_geom(
    *,
    radius: float = 1.5,
    concave: bool = False,
    angle_end: float = math.pi / 2.0,
    axial_max: float = 3.0,
) -> FaceGeometry:
    return FaceGeometry(
        index=1,
        area=10.0,
        perimeter=10.0,
        hydraulic_diameter=1.0,
        center=(0.0, 0.0, axial_max / 2.0),
        bbox=BBox3((0.0, 0.0, 0.0), (2.0, 2.0, axial_max)),
        surface_type="cylinder",
        radius=radius,
        angular_span=angle_end,
        axial_length=axial_max,
        concave=concave,
        axis_origin=(0.0, 0.0, 0.0),
        axis_direction=(0.0, 0.0, 1.0),
        angular_samples=_ang_samples(0.0, angle_end),
        axial_min=0.0,
        axial_max=axial_max,
    )


# --- P2-5: optimize 拒绝覆盖已存在的输出文件 ---


def test_optimize_file_refuses_existing_output_and_preserves_bytes(
    models: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "existing.step"
    out.write_bytes(b"previous-result-bytes")
    original = out.read_bytes()
    with pytest.raises(ValueError, match="拒绝覆盖"):
        optimize_file(models["chamfered"], out, mode="structural")
    assert out.read_bytes() == original
    assert not list(tmp_path.glob(".simgeom_*"))


def test_cli_optimize_refuses_existing_output_with_rejected_json(
    models: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "existing.step"
    out.write_bytes(b"previous-result-bytes")
    rc = cli.main(["optimize", str(models["chamfered"]), "--output", str(out)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["status"] == "rejected"
    assert "拒绝覆盖" in payload["error"]
    assert out.read_bytes() == b"previous-result-bytes"


# --- P2-4: optimize 导出后逐 solid 体积/包围盒回读对账 ---


def test_verify_exported_solids_checks_volume_and_bbox(models: dict[str, Path]) -> None:
    chamfered = extract_solids(load_shape(models["chamfered"]))[0]
    rounded = extract_solids(load_shape(models["rounded"]))[0]
    expected = [(1, shape_volume(chamfered), shape_bbox(chamfered))]
    _verify_exported_solids([chamfered], expected)
    with pytest.raises(GeometryError, match="体积"):
        _verify_exported_solids([rounded], expected)

    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.TopoDS import TopoDS

    transform = gp_Trsf()
    transform.SetTranslation(gp_Vec(5.0, 0.0, 0.0))
    moved_shape = BRepBuilderAPI_Transform(chamfered, transform, True).Shape()
    moved = TopoDS.Solid_s(moved_shape)
    with pytest.raises(GeometryError, match="包围盒"):
        _verify_exported_solids([moved], expected)
    with pytest.raises(GeometryError, match="实体数量"):
        _verify_exported_solids([chamfered, moved], expected)


def test_optimize_export_readback_mismatch_rejects_without_output(
    models: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_config(
        tmp_path,
        "struct.yaml",
        """mode: structural
tolerances:
  small_fillet_radius: 1.5
  small_hole_radius: 2.0
  small_boss_radius: 2.0
  small_boss_height: 4.0
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [42, 26, -1], max: [58, 34, 11]}
""",
    )
    real_load_shape = optimizer_module.load_shape
    tampered_shape = real_load_shape(models["chamfered"])

    def tampered_load(path, *args, **kwargs):
        shape = real_load_shape(path, *args, **kwargs)
        if ".simgeom_verify_" in Path(path).name:
            return tampered_shape
        return shape

    monkeypatch.setattr(optimizer_module, "load_shape", tampered_load)
    out = tmp_path / "readback_mismatch.step"
    with pytest.raises(GeometryError, match="体积|包围盒|实体数量"):
        optimize_file(models["rounded"], out, config_path=cfg)
    assert not out.exists()
    assert not list(tmp_path.glob(".simgeom_*"))


# --- P2-6: inspect --output 必须是 .json ---


def test_inspect_output_rejects_step_and_non_json(
    models: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other_step = tmp_path / "other.step"
    other_step.write_bytes(b"existing-model-bytes")
    rc = cli.main(["inspect", str(models["rounded"]), "--output", str(other_step)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2 and payload["status"] == "rejected"
    assert ".json" in payload["error"]
    assert other_step.read_bytes() == b"existing-model-bytes"

    other_txt = tmp_path / "inventory.txt"
    rc = cli.main(["inspect", str(models["rounded"]), "--output", str(other_txt)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2 and payload["status"] == "rejected"
    assert not other_txt.exists()

    ok = tmp_path / "inventory.json"
    rc = cli.main(["inspect", str(models["rounded"]), "--output", str(ok)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0 and payload["status"] == "succeeded"
    assert json.loads(ok.read_text(encoding="utf-8"))["counts"]["solids"] == 1


# --- P2-7: CLI 顶层异常/argparse 统一 rejected JSON ---


@pytest.mark.parametrize("exc_type", [TypeError, KeyError, AttributeError])
def test_cli_catches_unexpected_exceptions_as_rejected_json(
    models: dict[str, Path],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    exc_type: type[Exception],
) -> None:
    def boom(*args, **kwargs):
        raise exc_type("unexpected boom")

    monkeypatch.setattr(cli, "inspect_file", boom)
    rc = cli.main(["inspect", str(models["rounded"])])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["status"] == "rejected"
    assert exc_type.__name__ in payload["error"]
    assert "unexpected boom" in payload["error"]


def test_cli_argparse_errors_are_rejected_json(
    models: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    rc = cli.main(["optimize", str(models["rounded"])])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["status"] == "rejected"
    assert "命令行参数错误" in payload["error"]

    rc = cli.main(["not-a-command"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2 and payload["status"] == "rejected"


# --- P2-8: 陈旧临时文件清理 ---


def test_cleanup_stale_temp_files_only_reserved_names(tmp_path: Path) -> None:
    stale_names = {
        ".simgeom_stale.step",
        ".simgeom_verify_dead.step",
        ".simgeom_assembly_old.stp",
        ".simgeom_inspect_old.json.tmp",
    }
    for name in stale_names:
        (tmp_path / name).write_bytes(b"stale")
    excluded = tmp_path / ".simgeom_keep.step"
    excluded.write_bytes(b"keep")
    notes = tmp_path / ".simgeom_notes.txt"
    notes.write_bytes(b"user-notes")
    model = tmp_path / "model.step"
    model.write_bytes(b"user-model")
    directory = tmp_path / ".simgeom_dir.step"
    directory.mkdir()

    removed = cleanup_stale_temp_files(tmp_path, exclude=(excluded,))
    assert {path.name for path in removed} == stale_names
    for name in stale_names:
        assert not (tmp_path / name).exists()
    assert excluded.exists()
    assert notes.exists()
    assert model.exists()
    assert directory.is_dir()


def test_optimize_cleans_stale_temp_files_before_export(
    models: dict[str, Path], tmp_path: Path
) -> None:
    stale = tmp_path / ".simgeom_verify_oldkill.step"
    stale.write_bytes(b"leftover")
    out = tmp_path / "fresh.step"
    result = optimize_file(models["chamfered"], out, mode="structural").to_dict()
    assert result["status"] == "succeeded"
    assert not stale.exists()
    assert out.is_file()
    assert not list(tmp_path.glob(".simgeom_*"))


# --- P2-1: 全圈角度间隙阈值收紧 ---


def test_near_full_circle_with_small_opening_is_not_full_circle() -> None:
    assert _FULL_CIRCLE_MAX_GAP_RAD <= 0.06
    # 356° 弧：开口约 0.0698 rad，超过 0.06 阈值，必须按开口弧/圆角处理而非整圈凸台。
    arc = _cyl_geom(angle_end=math.radians(356.0), axial_max=3.0)
    assert _classify_cylinder_groups([arc], RULES, TOL)[0] == ("fillet", "fillet")
    # 真正整圈仍归为 small_boss。
    full = _cyl_geom(angle_end=2.0 * math.pi, axial_max=3.0)
    assert _classify_cylinder_groups([full], RULES, TOL)[0] == ("boss", "small_boss")


# --- P2-2: same-domain 合并后复核受保护面与包围盒 ---


def test_unify_same_domain_rechecks_protected_faces_and_bbox(
    models: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sim_geom_opt.features import measure_face, solid_faces

    shape = load_shape(models["rounded"])
    solid = extract_solids(shape)[0]
    face_geom = measure_face(solid_faces(solid)[0], 1)
    ref = ProtectedFaceRef(solid_id=1, geom=face_geom)

    normal_result, normal_warning = _unify_same_domain(
        solid,
        baseline_volume=shape_volume(solid),
        tolerances=TOL,
        bbox_tolerance=0.1,
        solid_id=1,
    )
    assert not normal_result.IsNull()
    assert normal_warning is None

    real_survive = optimizer_module._protected_faces_survive_in
    monkeypatch.setattr(optimizer_module, "_protected_faces_survive_in", lambda *a, **k: False)
    result, warning = _unify_same_domain(
        solid,
        baseline_volume=shape_volume(solid),
        tolerances=TOL,
        protected_faces=[ref],
        bbox_tolerance=0.1,
        solid_id=1,
        center_tolerance=0.1,
    )
    assert result is solid
    assert warning is not None and "受保护面" in warning
    monkeypatch.setattr(optimizer_module, "_protected_faces_survive_in", real_survive)

    real_bbox = optimizer_module.shape_bbox
    calls = {"n": 0}

    def shifted_bbox(shape_arg, *args, **kwargs):
        box = real_bbox(shape_arg, *args, **kwargs)
        calls["n"] += 1
        if calls["n"] == 2:
            return BBox3((box.min[0] - 1.0, box.min[1], box.min[2]), box.max)
        return box

    monkeypatch.setattr(optimizer_module, "shape_bbox", shifted_bbox)
    result, warning = _unify_same_domain(
        solid,
        baseline_volume=shape_volume(solid),
        tolerances=TOL,
        bbox_tolerance=0.01,
        solid_id=1,
    )
    assert result is solid
    assert warning is not None and "包围盒" in warning


# --- P2-15: 被拒组在几何变化后有限重试 ---


def test_rejected_group_is_retried_after_geometry_changes(
    models: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_config(
        tmp_path,
        "retry.yaml",
        """mode: structural
tolerances:
  small_fillet_radius: 1.5
  small_hole_radius: 2.0
  small_boss_radius: 2.0
  small_boss_height: 4.0
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [42, 26, -1], max: [58, 34, 11]}
""",
    )
    real_attempt = optimizer_module._attempt_defeature
    calls = {"n": 0}

    def flaky_attempt(solid, faces, **kwargs):
        calls["n"] += 1
        if calls["n"] <= 2:
            # First call rejects the all-candidates batch; second call fails
            # one individual group once (before any geometry change).
            return None, "injected transient failure"
        return real_attempt(solid, faces, **kwargs)

    monkeypatch.setattr(optimizer_module, "_attempt_defeature", flaky_attempt)
    out = tmp_path / "retry.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    assert result["status"] == "succeeded"
    assert result["removed_features"]
    assert result["skipped_features"] == []
    assert result["counts_after"]["faces"] == 6
    assert result["volume_after"] == pytest.approx(60000.0, abs=1e-3)


# --- P2-14: removed/skipped 摘要包含面 ID ---


def test_group_summary_includes_face_ids() -> None:
    first = FaceGeometry(
        index=7,
        area=1.0,
        perimeter=4.0,
        hydraulic_diameter=1.0,
        center=(0.0, 0.0, 0.0),
        bbox=BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
        surface_type="plane",
    )
    second = replace(first, index=3)
    infos = [
        FaceInfo(geom=first, face=None, kind="trim", detail="chamfer"),  # type: ignore[arg-type]
        FaceInfo(geom=second, face=None, kind="trim", detail="chamfer"),  # type: ignore[arg-type]
    ]
    summary = group_summary(infos, [0, 1])
    assert summary["face_ids"] == [3, 7]
    assert summary["face_count"] == 2


def test_removed_features_summary_has_face_ids(
    models: dict[str, Path], tmp_path: Path
) -> None:
    result = optimize_file(models["chamfered"], tmp_path / "chamfer_ids.step", mode="structural").to_dict()
    removed = result["removed_features"][0]
    assert len(removed["face_ids"]) == removed["face_count"]
    assert all(isinstance(value, int) for value in removed["face_ids"])


# --- P2-10: STEP 工作单位显式设置 ---


def test_step_working_unit_is_explicitly_mm(
    models: dict[str, Path], tmp_path: Path
) -> None:
    from OCP.Interface import Interface_Static

    shape = load_shape(models["rounded"])
    assert Interface_Static.CVal_s("xstep.cascade.unit") == "MM"
    inventory = inspect_file(models["rounded"])
    assert inventory["units"].startswith("mm")
    out = export_step(shape, tmp_path / "unit.step")
    assert out.is_file()
    assert Interface_Static.CVal_s("write.step.unit") == "MM"


# --- P2-11: 非 solid 拓扑警告 ---


def test_loose_shell_triggers_non_solid_topology_warning(
    models: dict[str, Path], tmp_path: Path
) -> None:
    from OCP.BRep import BRep_Builder
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS, TopoDS_Compound

    shape = load_shape(models["rounded"])
    solid = extract_solids(shape)[0]
    extra = BRepPrimAPI_MakeBox(5.0, 5.0, 5.0).Shape()
    shell_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(extra, TopAbs_SHELL, shell_map)
    shell = TopoDS.Shell_s(shell_map.FindKey(1))
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, solid)
    builder.Add(compound, shell)
    model = export_step(compound, tmp_path / "loose_shell.step")

    free = free_non_solid_topologies(load_shape(model))
    assert free["shells"] == 1
    assert inspect_file(model)["non_solid_topology"]["shells"] == 1

    out = tmp_path / "loose_shell_opt.step"
    result = optimize_file(model, out, mode="structural").to_dict()
    assert result["status"] == "succeeded"
    assert any("非实体拓扑" in warning for warning in result["warnings"])
    assert result["counts_after"]["solids"] == 1


# --- P2-16: 空 YAML、name 校验、--part 参数边界与 protected_solids 警告 ---


def test_empty_or_comment_only_yaml_is_rejected(tmp_path: Path) -> None:
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(ValueError, match="配置文件为空"):
        load_config(empty)
    comment_only = tmp_path / "comments.yaml"
    comment_only.write_text("# only a comment\n", encoding="utf-8")
    with pytest.raises(ValueError, match="配置文件为空"):
        load_config(comment_only)
    explicit_default = tmp_path / "default.yaml"
    explicit_default.write_text("{}\n", encoding="utf-8")
    assert load_config(explicit_default).mode == "structural"


@pytest.mark.parametrize("bad_name", [None, "", "   ", 123])
def test_region_name_must_be_nonempty_string(bad_name: object) -> None:
    with pytest.raises(ValueError, match="name"):
        config_from_mapping(
            {
                "mode": "structural",
                "protected_regions": [
                    {
                        "name": bad_name,
                        "kind": "load",
                        "box": {"min": [0, 0, 0], "max": [1, 1, 1]},
                    }
                ],
            }
        )


def test_parse_part_args_rejects_unsafe_label_and_dash_path() -> None:
    with pytest.raises(ValueError, match="ID"):
        cli._parse_part_args(["bad label=part.step"])
    with pytest.raises(ValueError, match="PATH"):
        cli._parse_part_args(["part=-part.step"])
    assert cli._parse_part_args([" cavity = a=b.step "]) == [("cavity", "a=b.step")]


def test_thermal_all_protected_solids_suppresses_region_warning(
    models: dict[str, Path], tmp_path: Path
) -> None:
    cfg = _write_config(
        tmp_path,
        "protected_solid.yaml",
        "mode: thermal-steady\nprotected_solids: [1]\n",
    )
    out = tmp_path / "protected_solid.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    assert result["status"] == "succeeded"
    assert not any("protected_regions" in warning for warning in result["warnings"])
