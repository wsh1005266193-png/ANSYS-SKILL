from __future__ import annotations

import json
import math
import os
from pathlib import Path

import pytest

from sim_geom_opt import cli
import sim_geom_opt.optimizer as optimizer_module
from sim_geom_opt.config import FeatureRules, ResolvedTolerances, config_from_mapping
from sim_geom_opt.features import FaceGeometry, FaceInfo, _classify_cylinder_groups
from sim_geom_opt.geometry import (
    BBox3,
    GeometryError,
    extract_solids,
    load_shape,
    shape_counts,
)
from sim_geom_opt.optimizer import (
    _attempt_defeature,
    _healing_summary,
    _is_protected,
    _require_positive_finite,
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


def _ang_samples(start: float, end: float, step: float = 0.04) -> tuple[float, ...]:
    span = end - start
    count = max(12, int(math.ceil(span / step)) + 1)
    return tuple(((start + span * i / (count - 1)) % (2.0 * math.pi)) for i in range(count))


def _cyl_geom(
    *,
    radius: float = 1.0,
    concave: bool = False,
    angle_end: float = math.pi / 2.0,
    axial_max: float = 3.0,
) -> FaceGeometry:
    return FaceGeometry(
        index=1,
        area=10.0,
        perimeter=10.0,
        hydraulic_diameter=1.0,
        center=(0.0, 0.0, 1.0),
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


def _decision(geom: FaceGeometry):
    return _classify_cylinder_groups([geom], RULES, TOL)[0]


# --- G-09 / G-10: 圆柱面整圈与局部圆角门槛 ---


def test_full_circle_cylinder_still_classified_boss() -> None:
    geom = _cyl_geom(angle_end=2.0 * math.pi, axial_max=3.0)
    assert _decision(geom) == ("boss", "small_boss")


def test_348_degree_arc_is_not_full_circle_any_more() -> None:
    # 旧阈值 0.22 rad 会把缺口约 0.209 rad（12°）的弧认作整圈→small_boss
    geom = _cyl_geom(angle_end=math.radians(348.0), axial_max=3.0)
    assert _decision(geom) == ("fillet", "fillet")


def test_quarter_fillet_still_classified() -> None:
    geom = _cyl_geom(angle_end=math.pi / 2.0, axial_max=3.0)
    assert _decision(geom) == ("fillet", "fillet")


def test_tiny_partial_arc_and_short_axial_extent_are_not_fillets() -> None:
    tiny_arc = _cyl_geom(angle_end=0.2, axial_max=3.0)
    assert _decision(tiny_arc) is None
    short_axial = _cyl_geom(angle_end=math.pi / 2.0, axial_max=0.05)
    assert _decision(short_axial) is None


# --- G-11: protected_regions / protected_solids 严格类型 ---


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "thermal-steady", "protected_regions": False},
        {"mode": "thermal-steady", "protected_regions": {}},
        {"mode": "thermal-steady", "protected_regions": None},
        {"mode": "structural", "protected_solids": {}},
        {"mode": "structural", "protected_solids": False},
    ],
)
def test_falsy_protection_values_are_rejected_not_swallowed(payload: dict) -> None:
    with pytest.raises(ValueError, match="必须是"):
        config_from_mapping(payload)


# --- G-01: 体积基线有限正数 ---


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf"), True])
def test_require_positive_finite_rejects_nonpositive_and_nonfinite(bad: float) -> None:
    with pytest.raises(GeometryError):
        _require_positive_finite(bad, "基线体积")
    with pytest.raises(GeometryError):
        _attempt_defeature(
            None,  # type: ignore[arg-type]
            [],
            baseline_volume=bad,
            baseline_bbox=BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
            bbox_tolerance=0.1,
            tolerances=TOL,
        )
    assert _require_positive_finite(3.5, "基线体积") == 3.5


# --- G-05: 保护区按包围盒相交判定（长面质心在外也受保护） ---


def test_protected_box_uses_bbox_intersection_not_only_centroid() -> None:
    cfg = config_from_mapping(
        {
            "mode": "structural",
            "protected_regions": [
                {
                    "name": "patch",
                    "kind": "load",
                    "box": {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
                }
            ],
        }
    )
    bbox = BBox3((-5.0, 0.5, 0.5), (10.0, 0.5, 0.5))
    geom = FaceGeometry(
        index=1,
        area=15.0,
        perimeter=30.0,
        hydraulic_diameter=1.0,
        center=(2.5, 0.5, 0.5),  # 质心在 box 之外
        bbox=bbox,
        surface_type="plane",
    )
    info = FaceInfo(geom=geom, face=None)  # type: ignore[arg-type]
    assert _is_protected(info, 1, cfg, TOL, (), 0.5) is True


def test_protected_sphere_uses_bbox_distance_not_only_centroid() -> None:
    cfg = config_from_mapping(
        {
            "mode": "structural",
            "protected_regions": [
                {"name": "spot", "kind": "load", "sphere": {"center": [0.0, 0.0, 0.0], "radius": 0.5}}
            ],
        }
    )
    bbox = BBox3((-1.0, 0.0, 0.0), (10.0, 0.0, 0.0))
    geom = FaceGeometry(
        index=1,
        area=9.6,
        perimeter=19.2,
        hydraulic_diameter=1.0,
        center=(5.2, 0.0, 0.0),  # 质心远离球心，但长面 BBox 覆盖球心→穿过保护区
        bbox=bbox,
        surface_type="plane",
    )
    info = FaceInfo(geom=geom, face=None)  # type: ignore[arg-type]
    assert _is_protected(info, 1, cfg, TOL, (), 0.5) is True


# --- G-12: healing 报告覆盖辅助面 ---


def test_healing_summary_counts_auxiliary_faces_and_area() -> None:
    arc_geom = FaceGeometry(
        index=1,
        area=10.0,
        perimeter=8.0,
        hydraulic_diameter=1.0,
        center=(0.0, 0.0, 1.0),
        bbox=BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 2.0)),
        surface_type="cylinder",
        radius=1.0,
        concave=False,
    )
    facet_geom = FaceGeometry(
        index=2,
        area=2.5,
        perimeter=7.0,
        hydraulic_diameter=1.0,
        center=(0.0, 0.0, 1.0),
        bbox=BBox3((0.0, 0.0, 0.0), (0.1, 1.0, 2.0)),
        surface_type="plane",
    )
    infos = [
        FaceInfo(geom=arc_geom, face=None, kind="fillet", detail="fillet"),  # type: ignore[arg-type]
        FaceInfo(geom=facet_geom, face=None, kind=None),  # type: ignore[arg-type]
    ]
    summary = _healing_summary(infos, [0], [1])
    assert summary["face_count"] == 2
    assert summary["face_ids"] == [1, 2]
    assert summary["total_area"] == pytest.approx(12.5)
    assert summary["healed_auxiliary_faces"] == 1
    assert summary["surface_types"] == ["cylinder", "plane"]


# --- G-03: extract_solids 去重与 shape_counts 一致 ---


def test_extract_solids_deduplicates_repeated_solid_reference(models: dict[str, Path]) -> None:
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    shape = load_shape(models["rounded"])
    solid = extract_solids(shape)[0]
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    builder.Add(compound, solid)
    builder.Add(compound, solid)
    assert len(extract_solids(compound)) == 1
    assert shape_counts(compound)["solids"] == 1


# --- G-04 / G-07: CLI 输出保护与后缀入口校验（不进入 OCC 求解） ---


def test_inspect_output_same_as_input_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    model = tmp_path / "model.step"
    model.write_bytes(b"original-model-bytes")
    rc = cli.main(["inspect", str(model), "--output", str(model)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2 and payload["status"] == "rejected"
    assert model.read_bytes() == b"original-model-bytes"


def test_inspect_output_hardlink_to_input_rejected(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = tmp_path / "model.step"
    model.write_bytes(b"original-model-bytes")
    alias = tmp_path / "alias.json"
    try:
        os.link(model, alias)
    except OSError:
        pytest.skip("hardlinks unavailable on this filesystem")
    rc = cli.main(["inspect", str(model), "--output", str(alias)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2 and payload["status"] == "rejected"
    assert model.read_bytes() == b"original-model-bytes"


def test_optimize_bad_output_suffix_rejected_before_ocp(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = tmp_path / "model.step"
    model.write_bytes(b"dummy")
    out = tmp_path / "out.brep"
    rc = cli.main(["optimize", str(model), "--output", str(out)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2 and payload["status"] == "rejected"
    assert "step" in payload["error"].lower() or "stp" in payload["error"].lower()
    assert not out.exists()


# --- G-06: 写后校验失败不污染目标文件；已有目标直接拒绝覆盖 ---


def test_verification_failure_leaves_no_new_target(
    models: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "never_created.step"

    def broken_export(shape, path):
        Path(path).write_bytes(b"not a valid step")
        return Path(path)

    monkeypatch.setattr(optimizer_module, "export_step", broken_export)
    with pytest.raises(GeometryError):
        optimize_file(models["chamfered"], out, mode="structural")
    assert not out.exists()
    assert not list(tmp_path.glob(".simgeom_verify_*"))


def test_existing_target_is_rejected_and_left_untouched(
    models: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "keep_me.step"
    out.write_bytes(b"previous-good-output")
    with pytest.raises(ValueError, match="拒绝覆盖"):
        optimize_file(models["chamfered"], out, mode="structural")
    assert out.read_bytes() == b"previous-good-output"
    assert not list(tmp_path.glob(".simgeom_*"))
