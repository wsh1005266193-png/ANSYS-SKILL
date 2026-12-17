from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest

from sim_geom_opt.config import ModelSize, Tolerances, resolve_tolerances
from sim_geom_opt.features import (
    FaceGeometry,
    FaceInfo,
    candidate_groups,
    classify_faces,
    face_adjacency,
    measure_face,
    solid_faces,
    _classify_one,
)
from sim_geom_opt.geometry import (
    BBox3,
    GeometryError,
    combine_solids,
    export_step,
    extract_solids,
    load_shape,
    shape_bbox,
    shape_counts,
    shape_surface_area,
    shape_volume,
)
from sim_geom_opt.optimizer import inspect_file
from sim_geom_opt.config import config_from_mapping, conservative_rules_for


def test_load_inspect_and_measure_rounded_plate(models: dict[str, Path]) -> None:
    path = models["rounded"]
    shape = load_shape(path)
    counts = shape_counts(shape)
    assert counts == {"solids": 1, "shells": 1, "faces": 30, "edges": 65, "vertices": 30}
    assert shape_volume(shape) == pytest.approx(59735.244066, abs=1e-3)
    assert shape_surface_area(shape) > 0
    assert shape_bbox(shape).diagonal() == pytest.approx(117.341383, abs=1e-3)

    inventory = inspect_file(path)
    assert inventory["counts"]["faces"] == 30
    assert len(inventory["faces"]) == 30
    surfaces = Counter(face["surface"] for face in inventory["faces"])
    assert surfaces["cylinder"] == 15
    assert surfaces["sphere"] == 8
    hole_centres = sorted(
        tuple(round(v, 3) for v in face["center"])
        for face in inventory["faces"]
        if face["concave"] is True and face["radius"] == pytest.approx(1.5)
    )
    assert hole_centres == [(70.0, 30.0, 5.0), (85.0, 30.0, 5.0)]


def test_load_rejects_missing_and_non_step(models: dict[str, Path], tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_shape(tmp_path / "nope.step")
    bad = tmp_path / "model.x_t"
    bad.write_text("not step", encoding="utf-8")
    with pytest.raises(GeometryError, match="STEP"):
        load_shape(bad)


def test_roundtrip_export_preserves_volume_and_counts(models: dict[str, Path], tmp_path: Path) -> None:
    shape = load_shape(models["rounded"])
    out = export_step(shape, tmp_path / "roundtrip.step")
    reloaded = load_shape(out)
    assert shape_counts(reloaded) == shape_counts(shape)
    assert shape_volume(reloaded) == pytest.approx(shape_volume(shape), rel=1e-9)
    with pytest.raises(GeometryError):
        export_step(shape, tmp_path / "bad.brep")


def test_classify_features_on_rounded_plate(models: dict[str, Path]) -> None:
    shape = load_shape(models["rounded"])
    solid = extract_solids(shape)[0]
    faces = solid_faces(solid)
    geometries = [measure_face(face, i + 1) for i, face in enumerate(faces)]
    adjacency = face_adjacency(solid, faces)

    cfg = config_from_mapping(
        {
            "mode": "structural",
            "rules": {"small_holes": True, "small_bosses": True},
            "tolerances": {
                "small_fillet_radius": 1.5,
                "small_hole_radius": 2.0,
                "small_boss_radius": 2.0,
                "small_boss_height": 4.0,
            },
        }
    )
    resolved = resolve_tolerances(cfg.tolerances, ModelSize(117.34, 15000.0, 1), "structural")
    infos = classify_faces(geometries, faces, adjacency, cfg.rules, resolved)
    kinds = Counter(info.kind for info in infos if info.kind)
    assert kinds["fillet"] == 20
    assert kinds["hole"] == 2
    # Small boss = cylinder side + top cap.
    assert kinds["boss"] == 2
    assert sum(1 for info in infos if info.detail == "boss_cap") == 1
    hole = next(info for info in infos if info.kind == "hole")
    assert hole.geom.concave is True
    assert hole.geom.angular_span == pytest.approx(2 * 3.141592653589793, rel=1e-6)
    fillet = next(info for info in infos if info.kind == "fillet" and info.geom.surface_type == "cylinder")
    assert fillet.geom.concave is False
    assert fillet.geom.angular_span == pytest.approx(3.141592653589793 / 2, rel=1e-5)


def test_combine_solids_keeps_assembly_solids(models: dict[str, Path], tmp_path: Path) -> None:
    shape = load_shape(models["assembly"])
    solids = extract_solids(shape)
    assert len(solids) == 2
    combined = combine_solids(solids)
    assert shape_counts(combined)["solids"] == 2
    out = export_step(combined, tmp_path / "assembly.step")
    assert len(extract_solids(load_shape(out))) == 2


def test_candidate_groups_do_not_merge_different_feature_kinds() -> None:
    bbox = BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 1.0))

    def info(index: int, kind: str | None, *, protected: bool = False) -> FaceInfo:
        geom = FaceGeometry(
            index=index,
            area=1.0,
            perimeter=4.0,
            hydraulic_diameter=1.0,
            center=(float(index), 0.0, 0.0),
            bbox=bbox,
            surface_type="plane",
        )
        return FaceInfo(geom=geom, face=None, kind=kind, detail=kind, protected=protected)  # type: ignore[arg-type]

    infos = [
        info(1, "hole"),
        info(2, "trim"),
        info(3, "fillet"),
        info(4, "fillet"),
        info(5, "hole", protected=True),
    ]
    adjacency = [{1}, {0, 2}, {1, 3}, {2, 4}, {3}]
    groups = candidate_groups(infos, adjacency)
    assert groups == [[0], [1], [2, 3]]


def test_compact_small_square_plane_is_not_a_planar_chamfer() -> None:
    # Mirrors the real DZ097 pocket-bottom face (area 43.48, perimeter ~31):
    # small hydraulic diameter but not a narrow strip.
    bbox = BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 0.0))
    geom = FaceGeometry(
        index=1,
        area=43.48,
        perimeter=31.0,
        hydraulic_diameter=4.0 * 43.48 / 31.0,
        center=(0.0, 0.0, 0.0),
        bbox=bbox,
        surface_type="plane",
    )
    from sim_geom_opt.config import FeatureRules, ResolvedTolerances

    rules = FeatureRules(
        fillets=True,
        chamfers=True,
        sliver_faces=True,
        planar_slivers=True,
        small_holes=True,
        small_bosses=True,
    )
    tolerances = ResolvedTolerances(
        small_fillet_radius=4.0,
        small_chamfer_width=3.2,
        small_hole_radius=2.0,
        small_boss_radius=2.0,
        small_boss_height=4.0,
        sliver_width=1.1,
        tiny_face_area=22.0,
        sliver_max_area=700.0,
        protection_margin=0.0,
        max_volume_change_percent=2.0,
    )
    assert _classify_one(geom, rules, tolerances) is None
