from __future__ import annotations

from dataclasses import replace
import json
import math
from pathlib import Path

import pytest

import fixture_factory
from sim_geom_opt import cli
import sim_geom_opt.optimizer as optimizer_module
from sim_geom_opt.config import (
    FeatureRules,
    ModelSize,
    ResolvedTolerances,
    Tolerances,
    config_from_mapping,
    resolve_tolerances,
)
from sim_geom_opt.features import (
    FaceGeometry,
    _classify_cylinder_groups,
    _classify_one,
    _is_axis_cap_plane,
    classify_faces,
    face_adjacency,
    measure_face,
    solid_faces,
)
from sim_geom_opt.geometry import (
    BBox3,
    extract_solids,
    load_shape,
    shape_bbox,
    shape_surface_area,
    shape_volume,
)
from sim_geom_opt.optimizer import (
    ProtectedFaceRef,
    _attempt_defeature,
    _non_candidate_faces_survive,
    _snapshots_survive,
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
    concave: bool = True,
    angle_end: float = 2.0 * math.pi,
    axial_max: float = 10.0,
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


def _plane_geom(
    *,
    index: int = 1,
    area: float = 10.0,
    perimeter: float = 14.0,
    center: tuple[float, float, float] = (0.0, 0.0, 0.0),
    bbox: BBox3 | None = None,
    plane_normal: tuple[float, float, float] | None = (0.0, 0.0, 1.0),
    surface_type: str = "plane",
) -> FaceGeometry:
    return FaceGeometry(
        index=index,
        area=area,
        perimeter=perimeter,
        hydraulic_diameter=4.0 * area / perimeter,
        center=center,
        bbox=bbox if bbox is not None else BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 0.0)),
        surface_type=surface_type,
        plane_normal=plane_normal,
    )


# --- P1-2: 平面顶盖必须检查法向与径向包络 ---


def test_center_hole_pad_top_face_is_not_marked_hole_cap(tmp_path: Path) -> None:
    model = fixture_factory.make_small_pad_with_center_hole(tmp_path / "pad.step")
    shape = load_shape(model)
    solid = extract_solids(shape)[0]
    faces = solid_faces(solid)
    geoms = [measure_face(face, index + 1) for index, face in enumerate(faces)]
    adjacency = face_adjacency(solid, faces)
    cfg = config_from_mapping(
        {
            "mode": "structural",
            "rules": {"small_holes": True, "small_bosses": False},
            "tolerances": {"small_hole_radius": 2.0, "small_fillet_radius": 0.0},
        }
    )
    tolerance = resolve_tolerances(
        cfg.tolerances,
        ModelSize(shape_bbox(shape).diagonal(), shape_surface_area(shape), 1),
        "structural",
    )
    infos = classify_faces(geoms, faces, adjacency, cfg.rules, tolerance)
    assert sum(1 for info in infos if info.kind == "hole") == 1
    assert sum(1 for info in infos if info.detail == "hole_cap") == 0
    top_faces = [info for info in infos if info.geom.surface_type == "plane"]
    assert len(top_faces) == 2
    assert all(info.kind is None for info in top_faces)

    cfg_path = _write_config(
        tmp_path,
        "pad.yaml",
        "mode: structural\n"
        "rules: {small_holes: true, small_bosses: false}\n"
        "tolerances: {small_hole_radius: 2.0, small_fillet_radius: 0.0, max_volume_change_percent: 100}\n",
    )
    out = tmp_path / "pad_opt.step"
    result = optimize_file(model, out, config_path=cfg_path).to_dict()
    assert result["status"] == "succeeded"
    assert result["counts_after"]["faces"] == 3
    assert result["volume_after"] == pytest.approx(math.pi * 2.25**2 * 6.0, abs=1e-3)
    holes = [item for item in result["removed_features"] if item["kind"] == "hole"]
    assert len(holes) == 1
    assert holes[0]["face_count"] == 1


def test_axis_cap_plane_rejects_non_parallel_normal(tmp_path: Path) -> None:
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    from OCP.TopoDS import TopoDS

    box = BRepPrimAPI_MakeBox(2.0, 2.0, 2.0).Shape()
    face_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(box, TopAbs_FACE, face_map)
    faces = [TopoDS.Face_s(face_map.FindKey(i)) for i in range(1, face_map.Extent() + 1)]
    bottom = next(
        face
        for face in faces
        if abs(measure_face(face, 1).center[2]) <= 1e-9
        and abs(abs(measure_face(face, 1).plane_normal[2]) - 1.0) <= 1e-6  # type: ignore[index]
    )
    # Face centroid (1,1,0) lies on the X axis line y=1,z=0 and its area/radius
    # satisfy the old cap heuristic, but the plane normal (Z) is perpendicular
    # to the cylinder axis (X), so it must not be treated as a cap.
    assert _is_axis_cap_plane(bottom, (0.0, 1.0, 0.0), (1.0, 0.0, 0.0), 2.0) is False


# --- P0: 深孔深度约束与凹 torus/sphere 保留 ---


def test_deep_small_hole_depth_limit_and_explicit_override() -> None:
    deep = _cyl_geom(radius=1.5, concave=True, axial_max=20.0)
    assert _classify_cylinder_groups([deep], RULES, replace(TOL, small_hole_depth=5.0))[0] is None
    # User cannot make the constraint stricter than the 8*radius long-hole guard.
    assert _classify_cylinder_groups([deep], RULES, replace(TOL, small_hole_depth=0.01))[0] is None
    # A shallow hole within max(small_hole_depth, 8r) is still removable.
    shallow = _cyl_geom(radius=1.5, concave=True, axial_max=10.0)
    assert _classify_cylinder_groups([shallow], RULES, replace(TOL, small_hole_depth=5.0))[0] == (
        "hole",
        "small_hole",
    )
    # Explicitly raising small_hole_depth allows defeating the deep hole.
    assert _classify_cylinder_groups([deep], RULES, replace(TOL, small_hole_depth=25.0))[0] == (
        "hole",
        "small_hole",
    )


def test_deep_small_hole_plate_kept_by_auto_depth_and_removed_when_raised(tmp_path: Path) -> None:
    model = fixture_factory.make_deep_small_hole_plate(tmp_path / "deep_hole.step")
    before = inspect_file(model)
    assert before["counts"]["faces"] == 8

    auto_cfg = _write_config(
        tmp_path,
        "deep_auto.yaml",
        "mode: structural\nrules: {small_holes: true, small_bosses: false}\n"
        "tolerances: {small_hole_radius: 2.0}\n",
    )
    kept = optimize_file(model, tmp_path / "deep_kept.step", config_path=auto_cfg).to_dict()
    assert kept["status"] == "succeeded"
    assert not any(item["kind"] == "hole" for item in kept["removed_features"])
    assert kept["counts_after"]["faces"] == 8
    assert any(
        face["surface"] == "cylinder"
        and face["center"] == pytest.approx([30.0, 20.0, 20.0], abs=1e-3)
        for face in inspect_file(tmp_path / "deep_kept.step")["faces"]
    )

    raised_cfg = _write_config(
        tmp_path,
        "deep_raised.yaml",
        "mode: structural\nrules: {small_holes: true, small_bosses: false}\n"
        "tolerances: {small_hole_radius: 2.0, small_hole_depth: 25.0}\n",
    )
    removed = optimize_file(model, tmp_path / "deep_removed.step", config_path=raised_cfg).to_dict()
    assert removed["status"] == "succeeded"
    assert removed["counts_after"]["faces"] == 6
    assert removed["volume_after"] == pytest.approx(72000.0, abs=1e-3)
    hole_groups = [item for item in removed["removed_features"] if item["kind"] == "hole"]
    assert len(hole_groups) == 1
    assert hole_groups[0]["face_count"] == 2
    assert "hole_cap" in hole_groups[0]["details"]


@pytest.mark.parametrize("surface_type", ["torus", "sphere"])
def test_concave_torus_and_sphere_are_not_fillets(surface_type: str) -> None:
    kwargs: dict[str, object] = {
        "index": 1,
        "area": 10.0,
        "perimeter": 12.0,
        "hydraulic_diameter": 1.0,
        "center": (0.0, 0.0, 0.0),
        "bbox": BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
        "surface_type": surface_type,
        "radius": 1.0 if surface_type == "sphere" else 4.0,
    }
    if surface_type == "torus":
        kwargs["minor_radius"] = 1.0
    concave = FaceGeometry(**kwargs, concave=True)  # type: ignore[arg-type]
    assert _classify_one(concave, RULES, TOL) is None
    unknown = FaceGeometry(**kwargs, concave=None)  # type: ignore[arg-type]
    assert _classify_one(unknown, RULES, TOL) is None
    convex = FaceGeometry(**kwargs, concave=False)  # type: ignore[arg-type]
    assert _classify_one(convex, RULES, TOL) == ("fillet", "fillet")


def test_concave_torus_groove_and_sphere_dimple_are_kept(tmp_path: Path) -> None:
    model = fixture_factory.make_concave_torus_sphere_plate(tmp_path / "concave.step")
    inventory = inspect_file(model)
    torus = [face for face in inventory["faces"] if face["surface"] == "torus"]
    sphere = [face for face in inventory["faces"] if face["surface"] == "sphere"]
    assert torus and torus[0]["concave"] is True
    assert sphere and sphere[0]["concave"] is True
    assert torus[0]["minor_radius"] == pytest.approx(1.0)
    assert sphere[0]["radius"] == pytest.approx(2.0)

    cfg = _write_config(
        tmp_path,
        "concave.yaml",
        "mode: structural\n"
        "unify_same_domain: false\n"
        "rules: {fillets: true, chamfers: false, sliver_faces: false, small_holes: false, small_bosses: false}\n"
        "tolerances: {small_fillet_radius: 3.0}\n",
    )
    out = tmp_path / "concave_opt.step"
    result = optimize_file(model, out, config_path=cfg).to_dict()
    assert result["status"] == "succeeded"
    assert result["removed_features"] == []
    assert result["counts_after"]["faces"] == inventory["counts"]["faces"]
    after = inspect_file(out)
    assert any(face["surface"] == "torus" and face["concave"] is True for face in after["faces"])
    assert any(face["surface"] == "sphere" and face["concave"] is True for face in after["faces"])


# --- P1-4: chamfers 独立门控语义 ---


def test_chamfers_false_blocks_sliver_fallback_on_chamfered_box(tmp_path: Path) -> None:
    model = fixture_factory.make_chamfered_box(tmp_path / "chamfer.step")
    cfg = _write_config(
        tmp_path,
        "chamfers_off.yaml",
        "mode: structural\n"
        "unify_same_domain: false\n"
        "rules: {chamfers: false, sliver_faces: true, planar_slivers: true}\n"
        "tolerances: {small_chamfer_width: 1.5, sliver_max_area: 250, tiny_face_area: 20}\n",
    )
    result = optimize_file(model, tmp_path / "chamfers_off.step", config_path=cfg).to_dict()
    assert result["counts_before"]["faces"] == 26
    assert result["counts_after"]["faces"] == 26
    assert result["removed_features"] == []
    assert result["volume_after"] == pytest.approx(result["volume_before"], abs=1e-9)


def test_chamfers_true_is_independent_of_planar_and_sliver_gates(tmp_path: Path) -> None:
    model = fixture_factory.make_chamfered_box(tmp_path / "chamfer.step")
    cfg = _write_config(
        tmp_path,
        "chamfers_only.yaml",
        "mode: structural\n"
        "rules: {chamfers: true, sliver_faces: false, planar_slivers: false}\n",
    )
    out = tmp_path / "chamfers_only.step"
    result = optimize_file(model, out, config_path=cfg).to_dict()
    assert result["counts_after"]["faces"] == 6
    assert result["volume_after"] == pytest.approx(60000.0, abs=1e-3)
    assert [item["kind"] for item in result["removed_features"]] == ["trim"]
    assert all("chamfer" in item["details"] for item in result["removed_features"])


def test_planar_sliver_remains_gated_by_planar_slivers() -> None:
    # Compact tiny square: tiny enough, narrow enough, but NOT a strip-like
    # chamfer (area/perimeter^2 = 0.0625 > 0.035).
    compact = _plane_geom(area=0.25, perimeter=2.0, center=(0.0, 0.0, 0.0))
    tolerances = replace(
        TOL,
        small_chamfer_width=0.4,
        tiny_face_area=0.3,
        sliver_width=0.6,
        sliver_max_area=10.0,
    )
    rules_off = FeatureRules(
        fillets=True,
        chamfers=True,
        sliver_faces=True,
        planar_slivers=False,
        small_holes=True,
        small_bosses=True,
    )
    assert _classify_one(compact, rules_off, tolerances) is None
    rules_on = replace(rules_off, planar_slivers=True)
    assert _classify_one(compact, rules_on, tolerances) == ("trim", "sliver_face")


def test_cone_is_not_removed_via_sliver_when_chamfers_false() -> None:
    cone = FaceGeometry(
        index=1,
        area=0.2,
        perimeter=2.0,
        hydraulic_diameter=0.4,
        center=(0.0, 0.0, 0.0),
        bbox=BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),
        surface_type="cone",
    )
    tolerances = replace(
        TOL,
        small_chamfer_width=0.1,  # not narrow: hydraulic diameter 0.4 > 0.2
        tiny_face_area=0.3,
        sliver_width=0.6,
        sliver_max_area=10.0,
    )
    rules_off = FeatureRules(
        fillets=True,
        chamfers=False,
        sliver_faces=True,
        planar_slivers=True,
        small_holes=True,
        small_bosses=True,
    )
    assert _classify_one(cone, rules_off, tolerances) is None
    rules_on = replace(rules_off, chamfers=True)
    assert _classify_one(cone, rules_on, tolerances) == ("trim", "sliver_face")


# --- P1-1: 多实体按实体自身尺度推导阈值 ---


def test_multi_solid_thresholds_are_derived_per_solid(tmp_path: Path) -> None:
    model = fixture_factory.make_mixed_scale_assembly(tmp_path / "mixed.step")
    before = inspect_file(model)
    assert before["counts"]["solids"] == 2
    cfg = _write_config(
        tmp_path,
        "mixed.yaml",
        "mode: structural\nrules: {small_holes: true, small_bosses: false}\n",
    )
    out = tmp_path / "mixed_opt.step"
    result = optimize_file(model, out, config_path=cfg).to_dict()
    assert result["status"] == "succeeded"
    solid_tols = result["solid_tolerances"]
    assert set(solid_tols) == {"1", "2"}
    assert solid_tols["1"]["small_hole_radius"] == pytest.approx(0.015 * math.sqrt(100**2 + 60**2 + 10**2), abs=0.02)
    assert solid_tols["2"]["small_hole_radius"] == pytest.approx(0.015 * math.sqrt(10**2 + 10**2 + 4**2), abs=0.01)
    assert solid_tols["2"]["small_hole_radius"] < result["tolerances"]["small_hole_radius"] / 4.0

    # Large part hole r=1.5 is below its own scale threshold and removed;
    # small part hole r=0.5 is above its own 0.22 threshold and must stay.
    assert {item["solid_id"] for item in result["removed_features"]} == {1}
    assert all(item["kind"] == "hole" for item in result["removed_features"])
    after = inspect_file(out)
    assert after["counts"]["solids"] == 2
    big_curved = [
        face for face in after["faces"]
        if face["solid_id"] == 1 and face["surface"] != "plane"
    ]
    assert big_curved == []
    small_curved = [
        face for face in after["faces"]
        if face["solid_id"] == 2 and face["surface"] == "cylinder"
    ]
    assert len(small_curved) == 1
    assert small_curved[0]["radius"] == pytest.approx(0.5)
    assert small_curved[0]["concave"] is True


# --- P1-3: partial 语义与诊断 ---


def test_partial_on_reanalysis_error_preserves_output_and_diagnostics(
    models: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _write_config(
        tmp_path,
        "tiny_volume.yaml",
        "mode: structural\n"
        "unify_same_domain: false\n"
        "tolerances: {max_volume_change_percent: 0.001}\n"
        "protected_regions:\n"
        "  - name: load_patch\n    kind: load\n    box: {min: [42, 26, -1], max: [58, 34, 11]}\n",
    )
    real_analyze = optimizer_module._analyze_current
    calls = {"count": 0}

    def flaky_analyze(*args, **kwargs):
        calls["count"] += 1
        if calls["count"] >= 2:
            raise RuntimeError("boom reanalysis")
        return real_analyze(*args, **kwargs)

    monkeypatch.setattr(optimizer_module, "_analyze_current", flaky_analyze)
    out = tmp_path / "partial.step"
    rc = cli.main(["optimize", str(models["rounded"]), "--output", str(out), "--config", str(cfg)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert payload["status"] == "partial"
    assert payload["completed"] is False
    assert payload["partial_reasons"]
    assert any("boom reanalysis" in reason for reason in payload["partial_reasons"])
    assert payload["diagnostics"]["partial"] is True
    assert payload["diagnostics"]["solids"]["1"]["analysis_error"]
    assert payload["diagnostics"]["solids"]["1"]["iteration_limit"] is None
    assert not any("迭代上限" in warning for warning in payload["warnings"])
    assert any("boom reanalysis" in str(item.get("reason")) for item in payload["skipped_features"])
    assert any("partial" in warning for warning in payload["warnings"])
    assert out.is_file()
    assert payload["counts_after"]["solids"] == 1


def test_partial_on_iteration_limit_reports_remaining_candidates(
    models: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_config(
        tmp_path,
        "iter.yaml",
        "mode: structural\n"
        "unify_same_domain: false\n"
        "tolerances: {small_fillet_radius: 1.5, small_hole_radius: 2.0, small_boss_radius: 2.0, small_boss_height: 4.0}\n"
        "protected_regions:\n"
        "  - name: load_patch\n    kind: load\n    box: {min: [42, 26, -1], max: [58, 34, 11]}\n",
    )
    real_analyze = optimizer_module._analyze_current
    cache: dict[int, tuple] = {}

    def cached_analyze(solid, *args, **kwargs):
        key = id(solid)
        if key not in cache:
            cache[key] = real_analyze(solid, *args, **kwargs)
        return cache[key]

    monkeypatch.setattr(optimizer_module, "_analyze_current", cached_analyze)
    monkeypatch.setattr(
        optimizer_module,
        "_attempt_defeature",
        lambda solid, faces, **kwargs: (solid, None),
    )
    monkeypatch.setattr(optimizer_module, "_group_fully_removed", lambda *args, **kwargs: True)
    out = tmp_path / "iter_partial.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    assert result["status"] == "partial"
    assert result["completed"] is False
    assert result["partial_reasons"]
    assert any("迭代上限" in reason for reason in result["partial_reasons"])
    assert result["diagnostics"]["solids"]["1"]["iteration_limit"] is not None
    assert result["diagnostics"]["unprocessed_candidates"] >= 1
    assert any("迭代上限" in str(item.get("reason")) for item in result["skipped_features"])
    assert out.is_file()


# --- P1-5: 非候选面存活快照校验 ---


def _snapshot(index: int, geom: FaceGeometry) -> ProtectedFaceRef:
    return ProtectedFaceRef(solid_id=1, geom=geom)


def test_snapshots_reject_merged_coplanar_faces_but_allow_growth() -> None:
    old_a = _plane_geom(
        index=1,
        area=100.0,
        perimeter=40.0,
        center=(5.0, 5.0, 0.0),
        bbox=BBox3((0.0, 0.0, 0.0), (10.0, 10.0, 0.0)),
    )
    old_b = _plane_geom(
        index=2,
        area=100.0,
        perimeter=40.0,
        center=(15.0, 5.0, 0.0),
        bbox=BBox3((10.0, 0.0, 0.0), (20.0, 10.0, 0.0)),
    )
    merged = _plane_geom(
        index=1,
        area=200.0,
        perimeter=60.0,
        center=(10.0, 5.0, 0.0),
        bbox=BBox3((0.0, 0.0, 0.0), (20.0, 10.0, 0.0)),
    )
    grown = _plane_geom(
        index=1,
        area=160.0,
        perimeter=52.0,
        center=(6.0, 5.0, 0.0),
        bbox=BBox3((0.0, 0.0, 0.0), (12.0, 10.0, 0.0)),
    )
    # Two distinct old faces collapsing onto one new face must be rejected.
    assert _snapshots_survive([merged], [_snapshot(1, old_a), _snapshot(2, old_b)], 0.5) is False
    # One old face legitimately growing (same underlying plane covering old
    # centroid) is accepted.
    assert _snapshots_survive([grown], [_snapshot(1, old_a)], 0.5) is True
    # A missing face is rejected.
    assert _snapshots_survive([grown], [_snapshot(2, old_b)], 0.5) is False


def test_snapshots_allow_seam_split_cylinder_reconstitution() -> None:
    half_a = _cyl_geom(radius=1.5, concave=True, angle_end=math.pi, axial_max=10.0)
    half_b = replace(
        half_a,
        index=2,
        center=(0.0, 0.0, 5.0),
        angular_samples=_ang_samples(math.pi, 2.0 * math.pi),
    )
    full = replace(
        half_a,
        index=1,
        area=half_a.area + half_b.area,
        angular_span=2.0 * math.pi,
        angular_samples=_ang_samples(0.0, 2.0 * math.pi),
    )
    # Both angular halves extent 0..π measurements in _cyl_geom use u span; the
    # snapshot helper only needs angular_span + same axis/radius/axial bounds.
    assert _snapshots_survive([full], [_snapshot(1, half_a), _snapshot(2, half_b)], 0.5) is True


def test_attempt_defeature_rejects_when_non_candidate_face_disappears(
    models: dict[str, Path],
) -> None:
    shape = load_shape(models["rounded"])
    solid = extract_solids(shape)[0]
    faces = solid_faces(solid)
    geoms = [measure_face(face, index + 1) for index, face in enumerate(faces)]
    hole_pos = next(
        pos
        for pos, geom in enumerate(geoms)
        if geom.surface_type == "cylinder"
        and geom.concave is True
        and geom.radius == pytest.approx(1.5)
        and geom.center == pytest.approx((70.0, 30.0, 5.0), abs=1e-3)
    )
    top_pos = next(
        pos
        for pos, geom in enumerate(geoms)
        if geom.surface_type == "plane" and geom.area > 5000.0 and geom.center[2] == pytest.approx(10.0, abs=1e-3)
    )
    diagonal = shape_bbox(solid).diagonal()
    tolerance = resolve_tolerances(
        Tolerances(), ModelSize(diagonal, shape_surface_area(solid), 1), "structural"
    )
    kwargs = dict(
        baseline_volume=shape_volume(solid),
        baseline_bbox=shape_bbox(solid),
        bbox_tolerance=max(1e-5, 0.002 * diagonal),
        tolerances=tolerance,
        protected_faces=(),
        solid_id=1,
        center_tolerance=max(1e-3, 0.003 * diagonal),
    )
    # Snapshot of a non-candidate top face survives the hole removal.
    result, reason = _attempt_defeature(
        solid,
        [faces[hole_pos]],
        survivor_faces=[_snapshot(1, geoms[top_pos])],
        **kwargs,
    )
    assert result is not None and reason is None
    # Snapshot of a face that the same removal deletes is caught.
    result, reason = _attempt_defeature(
        solid,
        [faces[hole_pos]],
        survivor_faces=[_snapshot(1, geoms[hole_pos])],
        **kwargs,
    )
    assert result is None
    assert reason is not None and "非候选面" in reason


def test_optimize_skips_when_non_candidate_survival_check_fails(
    models: dict[str, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _write_config(
        tmp_path,
        "survivor_fault.yaml",
        "mode: structural\n"
        "unify_same_domain: false\n"
        "tolerances: {small_fillet_radius: 1.5, small_hole_radius: 2.0, small_boss_radius: 2.0, small_boss_height: 4.0}\n"
        "protected_regions:\n"
        "  - name: load_patch\n    kind: load\n    box: {min: [42, 26, -1], max: [58, 34, 11]}\n",
    )
    monkeypatch.setattr(
        optimizer_module,
        "_non_candidate_faces_survive",
        lambda after_geoms, survivor_faces, center_tolerance: False,
    )
    out = tmp_path / "survivor_fault.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    assert result["removed_features"] == []
    assert result["counts_after"]["faces"] == result["counts_before"]["faces"]
    assert result["skipped_features"]
    assert all("非候选面" in str(item.get("reason")) for item in result["skipped_features"])
    assert _non_candidate_faces_survive([], [], 0.5) is True
