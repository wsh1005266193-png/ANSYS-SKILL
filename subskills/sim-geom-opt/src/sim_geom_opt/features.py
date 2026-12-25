"""Face geometry measurements, feature classification, and face adjacency."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable, Sequence

from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRep import BRep_Tool
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.GProp import GProp_GProps
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_VERTEX
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS, TopoDS_Face, TopoDS_Shape, TopoDS_Solid
from OCP.gp import gp_Pnt, gp_Vec

from .config import FeatureRules, ResolvedTolerances
from .geometry import BBox3, shape_bbox


TWO_PI = 2.0 * math.pi


@dataclass(frozen=True)
class FaceGeometry:
    index: int
    area: float
    perimeter: float
    hydraulic_diameter: float
    center: tuple[float, float, float]
    bbox: BBox3
    surface_type: str
    radius: float | None = None
    minor_radius: float | None = None
    angular_span: float | None = None
    axial_length: float | None = None
    concave: bool | None = None
    axis_origin: tuple[float, float, float] | None = None
    axis_direction: tuple[float, float, float] | None = None
    angular_samples: tuple[float, ...] | None = None
    axial_min: float | None = None
    axial_max: float | None = None
    plane_normal: tuple[float, float, float] | None = None
    sphere_center: tuple[float, float, float] | None = None


@dataclass
class FaceInfo:
    geom: FaceGeometry
    face: TopoDS_Face
    kind: str | None = None
    detail: str | None = None
    protected: bool = False

    @property
    def index(self) -> int:
        return self.geom.index

    @property
    def area(self) -> float:
        return self.geom.area

    @property
    def center(self) -> tuple[float, float, float]:
        return self.geom.center

    @property
    def bbox(self) -> BBox3:
        return self.geom.bbox

    @property
    def surface_type(self) -> str:
        return self.geom.surface_type

    def shape_summary(self) -> dict[str, object]:
        return {
            "id": self.index,
            "kind": self.kind,
            "detail": self.detail,
            "surface": self.geom.surface_type,
            "area": round(self.geom.area, 6),
            "center": [round(v, 6) for v in self.geom.center],
            "bbox": self.geom.bbox.to_dict(),
            "radius": None if self.geom.radius is None else round(self.geom.radius, 6),
            "protected": self.protected,
        }


def _surface_type_name(adaptor: BRepAdaptor_Surface) -> str:
    raw = str(adaptor.GetType()).split(".")[-1]
    if raw.startswith("GeomAbs_"):
        raw = raw[len("GeomAbs_") :]
    return raw.lower()


def _face_perimeter(face: TopoDS_Face) -> float:
    edge_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(face, TopAbs_EDGE, edge_map)
    perimeter = 0.0
    for edge_index in range(1, edge_map.Extent() + 1):
        edge = TopoDS.Edge_s(edge_map.FindKey(edge_index))
        props = GProp_GProps()
        BRepGProp.LinearProperties_s(edge, props)
        perimeter += float(props.Mass())
    return perimeter


def _cylinder_infos(adaptor: BRepAdaptor_Surface, face: TopoDS_Face) -> dict[str, object]:
    cylinder = adaptor.Cylinder()
    radius = float(cylinder.Radius())
    axis = cylinder.Axis()
    origin = axis.Location()
    direction = axis.Direction()
    axis_origin = (float(origin.X()), float(origin.Y()), float(origin.Z()))
    raw_direction = (float(direction.X()), float(direction.Y()), float(direction.Z()))
    direction_norm = math.sqrt(sum(v * v for v in raw_direction))
    if direction_norm <= 1e-15:
        raise ValueError("圆柱轴方向为零向量")
    canonical = [v / direction_norm for v in raw_direction]
    # Canonicalize sign so reversed axis definitions of the same geometric line
    # share one deterministic frame.
    for component in canonical:
        if abs(component) > 1e-12:
            if component < 0.0:
                canonical = [-v for v in canonical]
            break
    axis_direction = (canonical[0], canonical[1], canonical[2])
    u0, u1 = float(adaptor.FirstUParameter()), float(adaptor.LastUParameter())
    v0, v1 = float(adaptor.FirstVParameter()), float(adaptor.LastVParameter())
    angular_span = abs(u1 - u0)
    if angular_span > TWO_PI + 1e-6:
        angular_span = angular_span % TWO_PI
    axial_length = abs(v1 - v0)
    # BRepGProp_Face.Normal follows the topological face orientation.  For a
    # concave cylinder (hole) it points toward the axis; for a convex cylinder
    # (boss/edge fillet) it points away from the axis.
    u_mid = 0.5 * (u0 + u1)
    v_mid = 0.5 * (v0 + v1)
    point = gp_Pnt()
    adaptor.D0(u_mid, v_mid, point)
    oriented_point = gp_Pnt()
    normal = gp_Vec()
    BRepGProp_Face(face).Normal(u_mid, v_mid, oriented_point, normal)
    px, py, pz = float(point.X()), float(point.Y()), float(point.Z())
    ox, oy, oz = axis_origin
    dx, dy, dz = axis_direction
    vx, vy, vz = px - ox, py - oy, pz - oz
    projection = vx * dx + vy * dy + vz * dz
    rx, ry, rz = vx - projection * dx, vy - projection * dy, vz - projection * dz
    dot = float(normal.X()) * rx + float(normal.Y()) * ry + float(normal.Z()) * rz
    concave: bool | None = None
    if math.hypot(rx, ry, rz) > 1e-12 and normal.Magnitude() > 1e-15:
        concave = dot < 0.0
    # Sample angles around the canonical axis so a cylindrical face that a
    # STEP exporter split into halves/segments can be recognized as one full
    # cylinder later by angular coverage rather than by one face's U span.
    dx, dy, dz = axis_direction
    ref = (1.0, 0.0, 0.0) if abs(dx) < 0.9 else (0.0, 1.0, 0.0)
    ex = (
        dy * ref[2] - dz * ref[1],
        dz * ref[0] - dx * ref[2],
        dx * ref[1] - dy * ref[0],
    )
    ex_norm = math.sqrt(sum(v * v for v in ex))
    ex = (ex[0] / ex_norm, ex[1] / ex_norm, ex[2] / ex_norm)
    ey = (
        dy * ex[2] - dz * ex[1],
        dz * ex[0] - dx * ex[2],
        dx * ex[1] - dy * ex[0],
    )
    sample_count = max(12, min(512, int(math.ceil(max(angular_span, 1e-6) / 0.04)) + 1))
    samples: list[float] = []
    for sample_index in range(sample_count):
        u = u0 + (u1 - u0) * (sample_index / max(1, sample_count - 1))
        sample_point = gp_Pnt()
        adaptor.D0(u, v_mid, sample_point)
        sx = float(sample_point.X()) - axis_origin[0]
        sy = float(sample_point.Y()) - axis_origin[1]
        sz = float(sample_point.Z()) - axis_origin[2]
        projection = sx * dx + sy * dy + sz * dz
        rx, ry, rz = sx - projection * dx, sy - projection * dy, sz - projection * dz
        angle = math.atan2(rx * ey[0] + ry * ey[1] + rz * ey[2], rx * ex[0] + ry * ex[1] + rz * ex[2])
        samples.append(angle % TWO_PI)
    # Actual axial bounds come from the face geometry projected onto the
    # canonical axis.  Never derive them from axis_origin: that origin is an
    # arbitrary point on the infinite axis and is shared by all faces of a
    # split cylinder, which would collapse an 8 mm segmented boss to 4 mm.
    axial_projections: list[float] = []
    vertex_explorer = TopExp_Explorer(face, TopAbs_VERTEX)
    while vertex_explorer.More():
        vertex = TopoDS.Vertex_s(vertex_explorer.Current())
        point_v = BRep_Tool.Pnt_s(vertex)
        axial_projections.append(
            float(point_v.X()) * dx + float(point_v.Y()) * dy + float(point_v.Z()) * dz
        )
        vertex_explorer.Next()
    for u_probe in (u0, 0.5 * (u0 + u1), u1):
        for v_probe in (v0, v1):
            probe = gp_Pnt()
            adaptor.D0(u_probe, v_probe, probe)
            axial_projections.append(
                float(probe.X()) * dx + float(probe.Y()) * dy + float(probe.Z()) * dz
            )
    axial_min = min(axial_projections)
    axial_max = max(axial_projections)
    return {
        "radius": radius,
        "angular_span": angular_span,
        "axial_length": axial_length,
        "concave": concave,
        "axis_origin": axis_origin,
        "axis_direction": axis_direction,
        "angular_samples": tuple(samples),
        "axial_min": axial_min,
        "axial_max": axial_max,
    }


def _midpoint_normal(face: TopoDS_Face, adaptor: BRepAdaptor_Surface) -> tuple[gp_Pnt, gp_Vec]:
    u0, u1 = float(adaptor.FirstUParameter()), float(adaptor.LastUParameter())
    v0, v1 = float(adaptor.FirstVParameter()), float(adaptor.LastVParameter())
    u_mid = 0.5 * (u0 + u1)
    v_mid = 0.5 * (v0 + v1)
    point = gp_Pnt()
    adaptor.D0(u_mid, v_mid, point)
    oriented_point = gp_Pnt()
    normal = gp_Vec()
    BRepGProp_Face(face).Normal(u_mid, v_mid, oriented_point, normal)
    return point, normal


def _within(p, center, vector) -> float:
    return (
        (float(p.X()) - center[0]) * vector[0]
        + (float(p.Y()) - center[1]) * vector[1]
        + (float(p.Z()) - center[2]) * vector[2]
    )


def _torus_infos(adaptor: BRepAdaptor_Surface, face: TopoDS_Face) -> dict[str, object]:
    torus = adaptor.Torus()
    major = float(torus.MajorRadius())
    minor = float(torus.MinorRadius())
    axis = torus.Axis()
    loc = axis.Location()
    direction = axis.Direction()
    dx, dy, dz = float(direction.X()), float(direction.Y()), float(direction.Z())
    dnorm = math.sqrt(dx * dx + dy * dy + dz * dz)
    ox, oy, oz = float(loc.X()), float(loc.Y()), float(loc.Z())
    concave: bool | None = None
    normalized_axis: tuple[float, float, float] | None = None
    if dnorm > 1e-15:
        dx, dy, dz = dx / dnorm, dy / dnorm, dz / dnorm
        normalized_axis = (dx, dy, dz)
        point, normal = _midpoint_normal(face, adaptor)
        vx, vy, vz = float(point.X()) - ox, float(point.Y()) - oy, float(point.Z()) - oz
        proj = vx * dx + vy * dy + vz * dz
        rx, ry, rz = vx - proj * dx, vy - proj * dy, vz - proj * dz
        rlen = math.sqrt(rx * rx + ry * ry + rz * rz)
        if rlen > 1e-12 and normal.Magnitude() > 1e-15:
            # Closest point on the tube centerline circle.  The centerline lies
            # in the plane through the torus location perpendicular to its
            # axis; the axial offset (proj) belongs to the tube cross-section,
            # not to the centerline, so it must not be added here.
            cx = ox + (rx / rlen) * major
            cy = oy + (ry / rlen) * major
            cz = oz + (rz / rlen) * major
            dot = (
                float(normal.X()) * (float(point.X()) - cx)
                + float(normal.Y()) * (float(point.Y()) - cy)
                + float(normal.Z()) * (float(point.Z()) - cz)
            )
            concave = dot < 0.0
    result: dict[str, object] = {
        "minor_radius": minor,
        "radius": major,
        "concave": concave,
    }
    if normalized_axis is not None:
        result["axis_origin"] = (ox, oy, oz)
        result["axis_direction"] = normalized_axis
    return result


def _sphere_infos(adaptor: BRepAdaptor_Surface, face: TopoDS_Face) -> dict[str, object]:
    sphere = adaptor.Sphere()
    radius = float(sphere.Radius())
    center = sphere.Location()
    c = (float(center.X()), float(center.Y()), float(center.Z()))
    point, normal = _midpoint_normal(face, adaptor)
    concave: bool | None = None
    if normal.Magnitude() > 1e-15:
        v = (
            float(point.X()) - c[0],
            float(point.Y()) - c[1],
            float(point.Z()) - c[2],
        )
        if math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2) > 1e-12:
            dot = float(normal.X()) * v[0] + float(normal.Y()) * v[1] + float(normal.Z()) * v[2]
            concave = dot < 0.0
    return {"radius": radius, "concave": concave, "sphere_center": c}


def measure_face(face: TopoDS_Face, index: int) -> FaceGeometry:
    """Measure one face: area, centroid, bbox, perimeter and surface params."""
    if face.IsNull():
        raise ValueError(f"face {index} 为空")
    adaptor = BRepAdaptor_Surface(face)
    surface_type = _surface_type_name(adaptor)
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    area = float(props.Mass())
    if not math.isfinite(area) or area < 0.0:
        raise ValueError(f"face {index} 面积非法: {area!r}")
    centre = props.CentreOfMass()
    center = (float(centre.X()), float(centre.Y()), float(centre.Z()))
    perimeter = _face_perimeter(face)
    hydraulic = (4.0 * area / perimeter) if perimeter > 1e-12 else 0.0
    bbox = shape_bbox(face, label=f"face {index}")
    kwargs: dict[str, object] = {}
    if surface_type == "cylinder":
        kwargs.update(_cylinder_infos(adaptor, face))
    elif surface_type == "torus":
        kwargs.update(_torus_infos(adaptor, face))
    elif surface_type == "sphere":
        kwargs.update(_sphere_infos(adaptor, face))
    elif surface_type == "plane":
        direction = adaptor.Plane().Axis().Direction()
        dx, dy, dz = float(direction.X()), float(direction.Y()), float(direction.Z())
        norm = math.sqrt(dx * dx + dy * dy + dz * dz)
        if norm > 1e-15:
            kwargs["plane_normal"] = (dx / norm, dy / norm, dz / norm)
    return FaceGeometry(
        index=index,
        area=area,
        perimeter=perimeter,
        hydraulic_diameter=hydraulic,
        center=center,
        bbox=bbox,
        surface_type=surface_type,
        **kwargs,  # type: ignore[arg-type]
    )


def solid_faces(solid: TopoDS_Solid) -> list[TopoDS_Face]:
    face_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(solid, TopAbs_FACE, face_map)
    faces: list[TopoDS_Face] = []
    for i in range(1, face_map.Extent() + 1):
        faces.append(TopoDS.Face_s(face_map.FindKey(i)))
    return faces


def face_adjacency(solid: TopoDS_Solid, faces: Sequence[TopoDS_Face]) -> list[set[int]]:
    """Return 0-based face adjacency using shared topological edges."""
    edge_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(solid, TopAbs_EDGE, edge_map)
    edge_to_faces: dict[int, list[int]] = {}
    for face_pos, face in enumerate(faces):
        local_edges = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(face, TopAbs_EDGE, local_edges)
        seen: set[int] = set()
        for j in range(1, local_edges.Extent() + 1):
            edge = TopoDS.Edge_s(local_edges.FindKey(j))
            edge_index = edge_map.FindIndex(edge)
            if edge_index <= 0 or edge_index in seen:
                continue
            seen.add(edge_index)
            edge_to_faces.setdefault(edge_index, []).append(face_pos)
    adjacency: list[set[int]] = [set() for _ in faces]
    for positions in edge_to_faces.values():
        for i, left in enumerate(positions):
            for right in positions[i + 1 :]:
                if left != right:
                    adjacency[left].add(right)
                    adjacency[right].add(left)
    return adjacency


def radial_distance_to_axis(
    point: tuple[float, float, float],
    origin: tuple[float, float, float],
    direction: tuple[float, float, float],
) -> float:
    vx, vy, vz = (point[i] - origin[i] for i in range(3))
    dx, dy, dz = direction
    norm = math.sqrt(dx * dx + dy * dy + dz * dz)
    if norm <= 1e-15:
        raise ValueError("圆柱轴方向为零向量")
    ux, uy, uz = dx / norm, dy / norm, dz / norm
    proj = vx * ux + vy * uy + vz * uz
    rx, ry, rz = vx - proj * ux, vy - proj * uy, vz - proj * uz
    return math.sqrt(rx * rx + ry * ry + rz * rz)


def _is_narrow(geom: FaceGeometry, tolerances: ResolvedTolerances) -> bool:
    # For a long strip-like chamfer face, hydraulic diameter ~= 2 * strip
    # width; compare against twice the configured nominal chamfer width.
    return (
        geom.hydraulic_diameter <= 2.0 * tolerances.small_chamfer_width
        and geom.area <= tolerances.sliver_max_area
    )


def _is_strip_like(geom: FaceGeometry) -> bool:
    # Real planar chamfer/sliver strips have a high perimeter-to-area aspect
    # ratio (area / perimeter^2 well below a square's 1/16 = 0.0625).
    return geom.perimeter > 1e-12 and geom.area / (geom.perimeter * geom.perimeter) <= 0.035


def _is_chamfer_geometry(geom: FaceGeometry, tolerances: ResolvedTolerances) -> bool:
    """Geometry-only chamfer/bevel predicate (independent of rule switches)."""
    if geom.surface_type == "plane":
        return _is_narrow(geom, tolerances) and _is_strip_like(geom)
    if geom.surface_type == "cone":
        return _is_narrow(geom, tolerances)
    return False


def _is_tiny_or_sliver(geom: FaceGeometry, tolerances: ResolvedTolerances) -> bool:
    sliverish = (
        geom.hydraulic_diameter <= tolerances.sliver_width
        and geom.area <= tolerances.sliver_max_area
    )
    return geom.area <= tolerances.tiny_face_area or sliverish


def _classify_one(geom: FaceGeometry, rules: FeatureRules, tolerances: ResolvedTolerances) -> tuple[str, str] | None:
    if geom.surface_type == "cylinder":
        # Cylinders are classified as a coaxial group in classify_faces so
        # split full cylinders cannot bypass hole/boss rules.
        return None
    if geom.surface_type == "torus":
        if (
            rules.fillets
            and geom.concave is False
            and geom.minor_radius is not None
            and geom.minor_radius <= tolerances.small_fillet_radius
        ):
            # Only convex torus patches count as fillets; concave torus grooves
            # (e.g. O-ring / seal grooves) are functional features and retained.
            return ("fillet", "fillet")
        return None
    if geom.surface_type == "sphere":
        if (
            rules.fillets
            and geom.concave is False
            and geom.radius is not None
            and geom.radius <= tolerances.small_fillet_radius
        ):
            return ("fillet", "fillet")
        return None

    narrow = _is_narrow(geom, tolerances)
    strip_like = _is_strip_like(geom)
    sliverish = (
        geom.hydraulic_diameter <= tolerances.sliver_width
        and geom.area <= tolerances.sliver_max_area
    )
    tiny = geom.area <= tolerances.tiny_face_area
    if geom.surface_type == "plane":
        # Chamfer classification is a geometry predicate owned solely by
        # rules.chamfers.  It is intentionally independent from
        # rules.planar_slivers / rules.sliver_faces, and a face recognized as
        # a chamfer must never fall back to the tiny/sliver path when
        # rules.chamfers is false.
        if narrow and strip_like:
            return ("trim", "chamfer") if rules.chamfers else None
        if rules.planar_slivers and rules.sliver_faces and (tiny or (sliverish and strip_like)):
            return ("trim", "sliver_face")
        return None
    if geom.surface_type == "cone":
        # Cones are chamfers/countersinks/sloped functional faces; with
        # rules.chamfers false they must not be deleted through tiny/sliver.
        if not rules.chamfers:
            return None
        if narrow:
            return ("trim", "chamfer")
        if rules.sliver_faces and (tiny or sliverish):
            return ("trim", "sliver_face")
        return None
    if rules.sliver_faces and (tiny or sliverish):
        return ("trim", "sliver_face")
    return None


def _max_angular_gap(samples: Sequence[float]) -> float:
    angles = sorted(samples)
    if len(angles) < 2:
        return TWO_PI
    gaps = [angles[i + 1] - angles[i] for i in range(len(angles) - 1)]
    gaps.append(angles[0] + TWO_PI - angles[-1])
    return max(gaps)


# 圆柱面角采样步长约 0.04 rad（见 _cylinder_infos 的 sample_count）。整圈判定只应
# 容忍 2~3 倍采样误差，而不是任意大缺口（0.22 rad ≈ 12.6° 会漏掉小缺口开口）。
_FULL_CIRCLE_MAX_GAP_RAD = 0.12
# 非整圈局部圆弧要按"圆角"删除，至少应覆盖可观的角度范围和轴向长度；避免把
# 小半径的局部沟槽/凸筋碎圆柱面误当圆角。
_MIN_PARTIAL_FILLET_ANGULAR_SPAN_RAD = 0.35
_MIN_PARTIAL_FILLET_AXIAL_RADIUS_RATIO = 0.1
# 圆柱形小孔除半径外还必须有深度/长径比约束：贯穿薄板的小螺栓孔仍可清理，
# 但深油道/冷却通道（深径比大）默认保留，需显式提高 small_hole_depth 才会删除。
_MAX_HOLE_DEPTH_RADIUS_RATIO = 8.0


def _classify_cylinder_groups(
    geometries: Sequence[FaceGeometry],
    rules: FeatureRules,
    tolerances: ResolvedTolerances,
) -> dict[int, tuple[str, str] | None]:
    """Classify coaxial cylindrical faces using aggregate angular coverage.

    A STEP exporter may split a full cylindrical hole/boss into two halves.
    Each half has a ~π U-span; judging per face would misclassify those halves
    as fillets and bypass small-hole/boss rules.  Coaxial faces with the same
    radius/concavity are therefore merged for coverage and axial extent.
    """
    groups: list[dict[str, object]] = []
    face_group: dict[int, int] = {}
    for pos, geom in enumerate(geometries):
        if (
            geom.surface_type != "cylinder"
            or geom.radius is None
            or geom.concave is None
            or geom.axis_origin is None
            or geom.axis_direction is None
            or geom.angular_samples is None
            or geom.axial_min is None
            or geom.axial_max is None
        ):
            continue
        direction = geom.axis_direction
        matched: int | None = None
        for gpos, group in enumerate(groups):
            gdir = group["direction"]
            assert isinstance(gdir, tuple)
            alignment = sum(a * b for a, b in zip(direction, gdir))
            if abs(alignment - 1.0) > 1e-4:
                continue
            if bool(geom.concave) != bool(group["concave"]):
                continue
            base_radius = float(group["radius"])
            if abs(geom.radius - base_radius) > max(1e-5, 1e-3 * base_radius):
                continue
            axial_gap_tolerance = max(1e-4, 1e-3 * max(1.0, base_radius))
            if (
                geom.axial_max < float(group["axial_min"]) - axial_gap_tolerance
                or geom.axial_min > float(group["axial_max"]) + axial_gap_tolerance
            ):
                continue
            origin = geom.axis_origin
            base_origin = group["origin"]
            assert isinstance(base_origin, tuple)
            diff = tuple(origin[i] - base_origin[i] for i in range(3))
            projection = sum(a * b for a, b in zip(diff, gdir))
            perp = tuple(diff[i] - projection * gdir[i] for i in range(3))
            if math.sqrt(sum(v * v for v in perp)) > max(1e-4, 5e-3 * base_radius):
                continue
            matched = gpos
            break
        if matched is None:
            group = {
                "direction": direction,
                "origin": geom.axis_origin,
                "radius": geom.radius,
                "concave": geom.concave,
                "samples": [],
                "axial_min": float(geom.axial_min),
                "axial_max": float(geom.axial_max),
            }
            groups.append(group)
            matched = len(groups) - 1
        group = groups[matched]
        samples = group["samples"]
        assert isinstance(samples, list)
        samples.extend(geom.angular_samples)
        group["axial_min"] = min(float(group["axial_min"]), float(geom.axial_min))
        group["axial_max"] = max(float(group["axial_max"]), float(geom.axial_max))
        face_group[pos] = matched

    decisions: dict[int, tuple[str, str] | None] = {}
    for gpos, group in enumerate(groups):
        samples = group["samples"]
        assert isinstance(samples, list)
        max_gap = _max_angular_gap(samples)
        full_circle = max_gap <= _FULL_CIRCLE_MAX_GAP_RAD
        radius = float(group["radius"])
        concave = bool(group["concave"])
        axial_extent = float(group["axial_max"]) - float(group["axial_min"])
        if full_circle:
            if concave:
                hole_depth_limit = max(
                    float(tolerances.small_hole_depth),
                    _MAX_HOLE_DEPTH_RADIUS_RATIO * radius,
                )
                decision: tuple[str, str] | None = (
                    ("hole", "small_hole")
                    if rules.small_holes
                    and radius <= tolerances.small_hole_radius
                    and axial_extent <= hole_depth_limit
                    else None
                )
            else:
                decision = (
                    ("boss", "small_boss")
                    if rules.small_bosses
                    and radius <= tolerances.small_boss_radius
                    and axial_extent <= tolerances.small_boss_height
                    else None
                )
        else:
            angular_coverage = TWO_PI - max_gap
            min_axial = max(1e-6, _MIN_PARTIAL_FILLET_AXIAL_RADIUS_RATIO * radius)
            decision = (
                ("fillet", "fillet")
                if rules.fillets
                and not concave
                and radius <= tolerances.small_fillet_radius
                and angular_coverage >= _MIN_PARTIAL_FILLET_ANGULAR_SPAN_RAD
                and axial_extent >= min_axial
                else None
            )
        for pos, owner in face_group.items():
            if owner == gpos:
                decisions[pos] = decision
    return decisions


def _plane_normal_vector(face: TopoDS_Face) -> tuple[float, float, float] | None:
    try:
        direction = BRepAdaptor_Surface(face).Plane().Axis().Direction()
    except Exception:  # noqa: BLE001 —— 非平面或退化面按无法验证处理
        return None
    dx, dy, dz = float(direction.X()), float(direction.Y()), float(direction.Z())
    norm = math.sqrt(dx * dx + dy * dy + dz * dz)
    if norm <= 1e-15:
        return None
    return (dx / norm, dy / norm, dz / norm)


def _face_boundary_max_radial(
    face: TopoDS_Face,
    origin: tuple[float, float, float],
    direction: tuple[float, float, float],
) -> float | None:
    """Largest radial distance of the face boundary from an axis.

    Vertices alone miss the maximum radius of a circle whose only TOPODS
    vertex sits at the seam; sampled edge midpoints close that gap for
    analytic caps while avoiding the sqrt(2) overestimate of AABB corners.
    """
    max_radial: float | None = None

    def consider(point: gp_Pnt) -> None:
        nonlocal max_radial
        radial = radial_distance_to_axis(
            (float(point.X()), float(point.Y()), float(point.Z())),
            origin,
            direction,
        )
        max_radial = radial if max_radial is None else max(max_radial, radial)

    vertex_explorer = TopExp_Explorer(face, TopAbs_VERTEX)
    while vertex_explorer.More():
        consider(BRep_Tool.Pnt_s(TopoDS.Vertex_s(vertex_explorer.Current())))
        vertex_explorer.Next()
    edge_explorer = TopExp_Explorer(face, TopAbs_EDGE)
    while edge_explorer.More():
        edge = TopoDS.Edge_s(edge_explorer.Current())
        try:
            curve = BRepAdaptor_Curve(edge)
            t0, t1 = float(curve.FirstParameter()), float(curve.LastParameter())
            for fraction in (0.25, 0.5, 0.75):
                sample = gp_Pnt()
                curve.D0(t0 + (t1 - t0) * fraction, sample)
                consider(sample)
        except Exception:  # noqa: BLE001 —— 退化边界采样失败不放大包络
            pass
        edge_explorer.Next()
    return max_radial


def _is_axis_cap_plane(
    face: TopoDS_Face | None,
    origin: tuple[float, float, float],
    direction: tuple[float, float, float],
    radius: float,
) -> bool:
    """Check a planar cap really closes a coaxial hole/boss.

    A small pad/washer top face whose centroid lies on the axis is NOT a hole
    cap: its plane must be perpendicular to the cylinder axis and its whole
    radial envelope must stay within the feature radius.
    """
    if face is None:
        return False
    normal = _plane_normal_vector(face)
    if normal is None:
        return False
    alignment = abs(
        normal[0] * direction[0] + normal[1] * direction[1] + normal[2] * direction[2]
    )
    if alignment < 0.999:
        return False
    max_radial = _face_boundary_max_radial(face, origin, direction)
    if max_radial is None:
        return False
    envelope = max(1.2 * radius, radius + 1e-6)
    return max_radial <= envelope


def classify_faces(
    geometries: Sequence[FaceGeometry],
    faces: Sequence[TopoDS_Face],
    adjacency: Sequence[set[int]],
    rules: FeatureRules,
    tolerances: ResolvedTolerances,
) -> list[FaceInfo]:
    if len(geometries) != len(faces):
        raise ValueError("geometries 与 faces 长度不一致")
    infos: list[FaceInfo] = []
    cylinder_decisions = _classify_cylinder_groups(geometries, rules, tolerances)
    for pos, (geom, face) in enumerate(zip(geometries, faces)):
        info = FaceInfo(geom=geom, face=face)
        classified = (
            cylinder_decisions.get(pos)
            if geom.surface_type == "cylinder"
            else _classify_one(geom, rules, tolerances)
        )
        if classified is not None:
            info.kind, info.detail = classified
        infos.append(info)

    # Planar corner scraps left by chamfering all edges of a box (or tiny
    # planar bevel remnants) inherit chamfer semantics from their neighbours.
    #  - chamfers=true: absorb tiny/sliver planar scraps bounded only by
    #    chamfer faces so the whole chamfer set is removed consistently;
    #  - chamfers=false: never let tiny/sliver rules remove those scraps
    #    (or the chamfer strips themselves) as generic slivers.
    chamfer_like = {
        pos
        for pos, info in enumerate(infos)
        if info.geom.surface_type in ("plane", "cone")
        and _is_chamfer_geometry(info.geom, tolerances)
    }
    for pos, info in enumerate(infos):
        if info.geom.surface_type != "plane" or pos in chamfer_like:
            continue
        neighbors = [neighbor for neighbor in adjacency[pos] if neighbor != pos]
        if not neighbors:
            continue
        adjacent_to_chamfer = any(neighbor in chamfer_like for neighbor in neighbors)
        if not adjacent_to_chamfer:
            continue
        if not _is_tiny_or_sliver(info.geom, tolerances):
            continue
        if rules.chamfers:
            if all(
                neighbor in chamfer_like or infos[neighbor].detail == "chamfer"
                for neighbor in neighbors
            ):
                info.kind = "trim"
                info.detail = "chamfer"
        else:
            if info.kind == "trim":
                info.kind = None
                info.detail = None

    # Blind-hole bottoms and small round-boss top caps belong to the same
    # feature; include them so defeaturing removes the complete feature.
    for idx, info in enumerate(infos):
        if info.kind not in ("hole", "boss") or info.geom.surface_type != "cylinder":
            continue
        origin = info.geom.axis_origin
        direction = info.geom.axis_direction
        radius = info.geom.radius
        if origin is None or direction is None or radius is None:
            continue
        max_cap_area = math.pi * radius * radius * 1.8
        for neighbor_pos in adjacency[idx]:
            neighbor = infos[neighbor_pos]
            # A flat boss cap can also look like a small planar chamfer/sliver;
            # cap ownership takes precedence over the generic trim category.
            if neighbor.kind not in (None, "trim") or neighbor.geom.surface_type != "plane":
                continue
            if neighbor.geom.area > max_cap_area:
                continue
            radial = radial_distance_to_axis(neighbor.geom.center, origin, direction)
            if radial > max(0.35 * radius, 1e-9):
                continue
            if not _is_axis_cap_plane(neighbor.face, origin, direction, radius):
                continue
            neighbor.kind = info.kind
            neighbor.detail = f"{info.kind}_cap"
    return infos


def candidate_groups(
    infos: Sequence[FaceInfo],
    adjacency: Sequence[set[int]],
) -> list[list[int]]:
    """Connected components among non-protected candidates of the same kind.

    Different feature families frequently touch in real castings: a small hole
    meets a chamfer/trim face, which meets a fillet band.  Merging across kinds
    turns many independent small features into one giant "feature" whose
    removal is either rejected by volume guards or much too aggressive.
    Hole/boss caps already share their parent kind, so keeping the kind
    boundary still removes each hole/boss as one complete feature.
    """
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    candidates = {i for i, info in enumerate(infos) if info.kind is not None and not info.protected}
    for i in candidates:
        parent[i] = i
    for i in candidates:
        for j in adjacency[i]:
            if j in candidates and infos[i].kind == infos[j].kind:
                union(i, j)
    groups: dict[int, list[int]] = {}
    for i in sorted(candidates):
        groups.setdefault(find(i), []).append(i)
    return [sorted(group) for group in groups.values()]


_KIND_PRIORITY = {"hole": 0, "boss": 1, "fillet": 2, "trim": 3}


def group_summary(infos: Sequence[FaceInfo], indices: Iterable[int]) -> dict[str, object]:
    members = [infos[i] for i in indices]
    if not members:
        raise ValueError("特征组为空")
    priority = min(_KIND_PRIORITY.get(m.kind or "trim", 9) for m in members)
    kind = next((name for name, rank in _KIND_PRIORITY.items() if rank == priority), "trim")
    details = sorted({m.detail for m in members if m.detail})
    total_area = sum(m.area for m in members)
    if total_area > 0.0:
        center = tuple(sum(m.center[axis] * m.area for m in members) / total_area for axis in range(3))
    else:
        center = tuple(sum(m.center[axis] for m in members) / len(members) for axis in range(3))
    radius_values = [m.geom.radius for m in members if m.geom.radius is not None]
    return {
        "kind": kind,
        "details": details,
        "face_count": len(members),
        "total_area": round(total_area, 6),
        "center": [round(float(v), 6) for v in center],
        "max_radius": None if not radius_values else round(max(radius_values), 6),
        "surface_types": sorted({m.geom.surface_type for m in members}),
    }


def group_signature(infos: Sequence[FaceInfo], indices: Iterable[int]) -> tuple[object, ...]:
    parts: list[tuple[object, ...]] = []
    for i in indices:
        g = infos[i].geom
        parts.append(
            (
                g.surface_type,
                round(g.area, 2),
                tuple(round(v, 2) for v in g.center),
                None if g.radius is None else round(g.radius, 2),
            )
        )
    return tuple(sorted(parts, key=repr))
