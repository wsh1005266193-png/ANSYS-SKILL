from __future__ import annotations

from dataclasses import replace

import pytest

from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.GeomAbs import GeomAbs_SurfaceType
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS

from sim_geom_opt.config import FeatureRules, Tolerances, resolve_tolerances, ModelSize
from sim_geom_opt.features import FaceGeometry, FaceInfo
from sim_geom_opt.geometry import BBox3
from sim_geom_opt.optimizer import _broken_fillet_healing_plan


def _box_faces():
    shape = BRepPrimAPI_MakeBox(10.0, 10.0, 1.5).Shape()
    face_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, face_map)
    return [TopoDS.Face_s(face_map.FindKey(i)) for i in range(1, face_map.Extent() + 1)]


def _side_face_with_height():
    for face in _box_faces():
        adaptor = BRepAdaptor_Surface(face)
        if adaptor.GetType() != GeomAbs_SurfaceType.GeomAbs_Plane:
            continue
        normal = adaptor.Plane().Axis().Direction()
        if abs(normal.Z()) < 0.1:
            return face
    raise AssertionError("no vertical side face found")


def _arc(index: int, *, axial_min: float = 0.0, axial_max: float = 1.5) -> FaceInfo:
    geom = FaceGeometry(
        index=index,
        area=2.88,
        perimeter=5.2,
        hydraulic_diameter=2.2,
        center=(0.0, 0.0, 0.75),
        bbox=BBox3((0.0, 0.0, axial_min), (1.0, 1.0, axial_max)),
        surface_type="cylinder",
        radius=2.5,
        angular_span=0.767,
        axial_length=axial_max - axial_min,
        concave=False,
        axis_direction=(0.0, 0.0, 1.0),
        axial_min=axial_min,
        axial_max=axial_max,
    )
    return FaceInfo(geom=geom, face=None, kind="fillet", detail="fillet")  # type: ignore[arg-type]


def _facet(index: int, face, *, area: float = 6.75, protected: bool = False) -> FaceInfo:
    geom = FaceGeometry(
        index=index,
        area=area,
        perimeter=13.5,
        hydraulic_diameter=2.0,
        center=(0.0, 0.0, 0.75),
        bbox=BBox3((0.0, 0.0, 0.0), (0.1, 10.0, 1.5)),
        surface_type="plane",
    )
    return FaceInfo(geom=geom, face=face, kind=None, protected=protected)


def _tolerances():
    return resolve_tolerances(Tolerances(), ModelSize(215.0, 75240.0, 1), "structural")


def test_healing_plan_matches_tiny_vertical_side_facet() -> None:
    side_face = _side_face_with_height()
    infos = [_arc(1), _facet(2, side_face)]
    plan = _broken_fillet_healing_plan(infos, [{1}, {0}], [0], _tolerances())
    assert plan == ([0], [1])


def test_healing_plan_rejects_protected_and_large_facets() -> None:
    side_face = _side_face_with_height()
    protected = [_arc(1), _facet(2, side_face, protected=True)]
    assert _broken_fillet_healing_plan(protected, [{1}, {0}], [0], _tolerances()) is None
    large = [_arc(1), _facet(2, side_face, area=500.0)]
    assert _broken_fillet_healing_plan(large, [{1}, {0}], [0], _tolerances()) is None
    wrong_span = [_arc(1, axial_min=0.0, axial_max=1.0), _facet(2, side_face)]
    assert _broken_fillet_healing_plan(wrong_span, [{1}, {0}], [0], _tolerances()) is None


def test_healing_plan_expands_arcs_that_share_one_side_facet() -> None:
    side_face = _side_face_with_height()
    infos = [_arc(1), _facet(2, side_face), _arc(3)]
    adjacency = [{1}, {0, 2}, {1}]
    plan = _broken_fillet_healing_plan(infos, adjacency, [0], _tolerances())
    assert plan == ([0, 2], [1])


def test_healing_plan_obeys_planar_sliver_and_chamfer_rule_gates() -> None:
    side_face = _side_face_with_height()
    infos = [_arc(1), _facet(2, side_face)]
    adjacency = [{1}, {0}]
    base = FeatureRules(
        fillets=True,
        chamfers=True,
        sliver_faces=True,
        planar_slivers=True,
        small_holes=False,
        small_bosses=False,
    )
    assert _broken_fillet_healing_plan(
        infos, adjacency, [0], _tolerances(), rules=base
    ) == ([0], [1])
    # Thermal defaults keep planar faces; healing must not delete side facets.
    assert _broken_fillet_healing_plan(
        infos, adjacency, [0], _tolerances(), rules=replace(base, planar_slivers=False)
    ) is None
    assert _broken_fillet_healing_plan(
        infos, adjacency, [0], _tolerances(), rules=replace(base, sliver_faces=False)
    ) is None

    # A strip-like chamfer side facet must be preserved when chamfers=false.
    chamfer_like = [_arc(1), _facet(2, side_face, area=6.0)]
    assert _broken_fillet_healing_plan(
        chamfer_like, adjacency, [0], _tolerances(), rules=replace(base, chamfers=False)
    ) is None
    assert _broken_fillet_healing_plan(
        chamfer_like, adjacency, [0], _tolerances(), rules=base
    ) == ([0], [1])

