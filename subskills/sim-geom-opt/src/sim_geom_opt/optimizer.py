"""Load-aware geometry simplification for ANSYS structural and thermal models."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.TopAbs import TopAbs_VERTEX
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Face, TopoDS_Shape, TopoDS_Solid

from .config import (
    BoxSelector,
    FaceIdSelector,
    FeatureRules,
    ModelSize,
    ProtectedRegion,
    ResolvedTolerances,
    RuntimeConfig,
    SphereSelector,
    Tolerances,
    conservative_rules_for,
    load_config,
    resolve_tolerances,
)
from .features import (
    TWO_PI,
    FaceGeometry,
    FaceInfo,
    _is_chamfer_geometry,
    candidate_groups,
    classify_faces,
    face_adjacency,
    group_signature,
    group_summary,
    measure_face,
    solid_faces,
)
from .geometry import (
    BBox3,
    GeometryError,
    cleanup_stale_temp_files,
    combine_solids,
    export_step,
    extract_solids,
    free_non_solid_topologies,
    load_shape,
    model_size,
    shape_bbox,
    shape_counts,
    shape_surface_area,
    shape_volume,
)


@dataclass(frozen=True)
class ProtectedFaceRef:
    """Snapshot of a protected face from the original model (by inspect face id)."""

    solid_id: int
    geom: FaceGeometry


@dataclass(frozen=True)
class AssemblyResult:
    output_path: str
    solid_count: int
    parts: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "succeeded",
            "output": self.output_path,
            "solid_count": self.solid_count,
            "parts": [dict(item) for item in self.parts],
        }


@dataclass(frozen=True)
class OptimizationResult:
    input_path: str
    output_path: str
    mode: str
    rules: dict[str, bool]
    tolerances: dict[str, float]
    counts_before: dict[str, int]
    counts_after: dict[str, int]
    volume_before: float
    volume_after: float
    removed_features: list[dict[str, Any]]
    skipped_features: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0
    status: str = "succeeded"
    solid_tolerances: dict[str, dict[str, float]] = field(default_factory=dict)
    partial_reasons: list[str] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "completed": self.status == "succeeded",
            "input": self.input_path,
            "output": self.output_path,
            "mode": self.mode,
            "rules": self.rules,
            "tolerances": self.tolerances,
            "solid_tolerances": self.solid_tolerances,
            "counts_before": self.counts_before,
            "counts_after": self.counts_after,
            "volume_before": round(self.volume_before, 6),
            "volume_after": round(self.volume_after, 6),
            "removed_feature_count": len(self.removed_features),
            "removed_features": self.removed_features,
            "skipped_feature_count": len(self.skipped_features),
            "skipped_features": self.skipped_features,
            "warnings": self.warnings,
            "partial_reasons": self.partial_reasons,
            "diagnostics": self.diagnostics,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
        }


def _require_positive_finite(value: float, label: str) -> float:
    """Validate a finite positive scalar (volume baseline etc.) before division."""
    if isinstance(value, bool):
        raise GeometryError(f"{label} 必须为有限正数，实际 {value!r}")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise GeometryError(f"{label} 必须为有限正数，实际 {value!r}") from exc
    if not math.isfinite(number) or number <= 0.0:
        raise GeometryError(f"{label} 必须为有限正数，实际 {value!r}")
    return number


@dataclass
class _RawSolid:
    solid_id: int
    solid: TopoDS_Solid
    faces: list[TopoDS_Face]
    geoms: list[FaceGeometry]
    adjacency: list[set[int]]


def _analyze_raw_solid(solid: TopoDS_Solid, solid_id: int, start_face_id: int) -> _RawSolid:
    faces = solid_faces(solid)
    geoms = [measure_face(face, start_face_id + pos) for pos, face in enumerate(faces)]
    adjacency = face_adjacency(solid, faces)
    return _RawSolid(solid_id=solid_id, solid=solid, faces=faces, geoms=geoms, adjacency=adjacency)


def inspect_file(path: str | Path) -> dict[str, Any]:
    """Return a JSON-serializable geometry inventory for configuring protected regions."""
    model_path = Path(path)
    shape = load_shape(model_path)
    solids = extract_solids(shape)
    entries: list[dict[str, Any]] = []
    solid_entries: list[dict[str, Any]] = []
    next_face_id = 1
    for solid_id, solid in enumerate(solids, start=1):
        raw = _analyze_raw_solid(solid, solid_id, next_face_id)
        next_face_id += len(raw.geoms)
        solid_entries.append(
            {
                "id": solid_id,
                "faces": len(raw.faces),
                "volume": round(shape_volume(solid), 6),
                "bbox": shape_bbox(solid, label=f"solid {solid_id}").to_dict(),
            }
        )
        for geom in raw.geoms:
            entries.append(
                {
                    "id": geom.index,
                    "solid_id": solid_id,
                    "surface": geom.surface_type,
                    "area": round(geom.area, 6),
                    "perimeter": round(geom.perimeter, 6),
                    "hydraulic_diameter": round(geom.hydraulic_diameter, 6),
                    "center": [round(v, 6) for v in geom.center],
                    "bbox": geom.bbox.to_dict(),
                    "radius": None if geom.radius is None else round(geom.radius, 6),
                    "minor_radius": None if geom.minor_radius is None else round(geom.minor_radius, 6),
                    "angular_span": None if geom.angular_span is None else round(geom.angular_span, 6),
                    "axial_length": None if geom.axial_length is None else round(geom.axial_length, 6),
                    "concave": geom.concave,
                }
            )
    size = model_size(shape)
    return {
        "file": str(model_path),
        "units": "mm (OCC STEP working unit; coordinates converted on read)",
        "counts": shape_counts(shape),
        "bbox": shape_bbox(shape, label="model").to_dict(),
        "bbox_diagonal": round(size.bbox_diagonal, 6),
        "surface_area": round(size.surface_area, 6),
        "volume": round(shape_volume(shape), 6),
        "solids": solid_entries,
        "non_solid_topology": free_non_solid_topologies(shape),
        "faces": entries,
    }


def assemble_files(
    parts: Sequence[tuple[str, str | Path]],
    output_path: str | Path,
) -> AssemblyResult:
    """按声明顺序把多个单实体 STEP 复合为一个多实体装配 STEP（不融合实体）。"""
    if not parts:
        raise ValueError("至少需要一个子零件输入")
    labels = [str(label) for label, _ in parts]
    if any(not label for label in labels):
        raise ValueError("子零件 id 不能为空")
    if len(set(labels)) != len(labels):
        raise ValueError(f"子零件 id 不能重复: {labels}")
    target = Path(output_path)
    if target.suffix.lower() not in (".step", ".stp"):
        raise ValueError(f"输出文件必须为 .step 或 .stp，收到: {target}")
    if target.exists():
        raise ValueError(f"输出路径已存在，拒绝覆盖: {target}")
    inputs: list[Path] = []
    for label, raw in parts:
        source = Path(raw)
        if not source.is_file():
            raise FileNotFoundError(f"子零件 {label!r} 输入文件不存在: {source}")
        if source.resolve() == target.resolve():
            raise ValueError("输出路径不能与任一子零件输入相同")
        inputs.append(source)
    cleanup_stale_temp_files(target.parent, exclude=(*inputs, target))

    solids: list[TopoDS_Solid] = []
    source_volumes: list[float] = []
    for label, source in zip(labels, inputs):
        shape = load_shape(source)
        found = extract_solids(shape)
        if len(found) != 1:
            raise ValueError(
                f"子零件 {label!r} 必须恰好包含 1 个实体，实际 {len(found)} 个: {source}"
            )
        solids.append(found[0])
        source_volumes.append(
            _require_positive_finite(shape_volume(found[0]), f"子零件 {label!r} 体积")
        )

    compound = combine_solids(solids)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".simgeom_assembly_", suffix=".step", dir=str(target.parent)
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        export_step(compound, temp_path)
        verified = load_shape(temp_path)
        verified_solids = extract_solids(verified)
        if len(verified_solids) != len(labels):
            raise GeometryError(
                f"装配输出实体数不一致：期望 {len(labels)}，实际 {len(verified_solids)}"
            )
        entries: list[dict[str, Any]] = []
        for index, (label, source, expected_volume, solid) in enumerate(
            zip(labels, inputs, source_volumes, verified_solids)
        ):
            volume = shape_volume(solid)
            if not math.isfinite(volume) or volume <= 0.0:
                raise GeometryError(f"装配输出子零件 {label!r} 体积非法: {volume!r}")
            if abs(volume - expected_volume) > max(1e-6, 1e-5 * expected_volume):
                raise GeometryError(
                    f"装配输出子零件 {label!r} 体积与输入不一致: "
                    f"{expected_volume} -> {volume}"
                )
            counts = shape_counts(solid)
            entries.append(
                {
                    "id": label,
                    "input": str(source.resolve()),
                    "solid_index": index,
                    "volume_raw": round(volume, 6),
                    "bbox_raw": shape_bbox(
                        solid, label=f"assembly solid {index}"
                    ).to_dict(),
                    "face_count": int(counts.get("faces", 0)),
                    "vertex_count": int(counts.get("vertices", 0)),
                }
            )
        os.replace(temp_path, target)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
    return AssemblyResult(
        output_path=str(target), solid_count=len(labels), parts=tuple(entries)
    )


def _point_distance(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def _build_face_refs(
    raw_solids: Sequence[_RawSolid],
    config: RuntimeConfig,
) -> list[ProtectedFaceRef]:
    total_faces = sum(len(raw.geoms) for raw in raw_solids)
    wanted: set[int] = set()
    for region in config.protected_regions:
        for selector in region.selectors:
            if isinstance(selector, FaceIdSelector):
                for face_id in selector.ids:
                    if face_id > total_faces:
                        raise ValueError(f"protected_regions 引用了不存在的 face_id={face_id}；模型共 {total_faces} 个面")
                    wanted.add(face_id)
    refs: list[ProtectedFaceRef] = []
    if not wanted:
        return refs
    for raw in raw_solids:
        for geom in raw.geoms:
            if geom.index in wanted:
                refs.append(ProtectedFaceRef(solid_id=raw.solid_id, geom=geom))
    return refs


def _matches_face_ref(
    info: FaceInfo,
    solid_id: int,
    refs: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> bool:
    for ref in refs:
        if ref.solid_id != solid_id:
            continue
        if _geom_matches_geom(info.geom, ref.geom, center_tolerance):
            return True
    return False


def _geom_matches_geom(
    candidate: FaceGeometry,
    reference: FaceGeometry,
    center_tolerance: float,
    *,
    area_fraction: float = 0.35,
) -> bool:
    if candidate.surface_type != reference.surface_type:
        return False
    if _point_distance(candidate.center, reference.center) > center_tolerance:
        return False
    area_tolerance = max(area_fraction * reference.area, 1e-6)
    return abs(candidate.area - reference.area) <= area_tolerance


def _protected_faces_survive_in(
    after_geoms: Sequence[FaceGeometry],
    protected_faces: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> bool:
    for ref in protected_faces:
        if not any(
            _geom_matches_geom(geom, ref.geom, center_tolerance) for geom in after_geoms
        ):
            return False
    return True


def _protected_faces_survive(
    solid: TopoDS_Solid,
    solid_id: int,
    protected_faces: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> bool:
    """Every face protected before a removal must still exist after it.

    A protected sphere/fillet patch can disappear indirectly when OCC deletes
    its neighbouring support surfaces.  Checking only that the protected face
    was excluded from the candidate list is therefore insufficient.
    """
    if not protected_faces:
        return True
    raw_after = _analyze_raw_solid(solid, solid_id, 1)
    return _protected_faces_survive_in(raw_after.geoms, protected_faces, center_tolerance)


def _dot3(a: Sequence[float], b: Sequence[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _geom_covers_snapshot(
    old: FaceGeometry,
    new: FaceGeometry,
    center_tolerance: float,
) -> bool:
    """Whether ``new`` is the same underlying face as ``old`` (possibly grown).

    Removing an adjacent candidate feature legitimately extends a neighbouring
    plane/cylinder (its area and centroid can change).  Identity therefore uses
    the underlying analytic surface plus coverage of the old centroid, rather
    than a tight area/centroid equality.  Merging two old faces into one new
    face is caught separately by the one-to-one assignment in
    ``_snapshots_survive``.
    """
    if old.surface_type != new.surface_type:
        return False
    if old.surface_type == "plane":
        if old.plane_normal is not None and new.plane_normal is not None:
            if abs(_dot3(old.plane_normal, new.plane_normal)) < 0.999:
                return False
            delta = (
                old.center[0] - new.center[0],
                old.center[1] - new.center[1],
                old.center[2] - new.center[2],
            )
            if abs(_dot3(delta, new.plane_normal)) > center_tolerance:
                return False
        elif _point_distance(old.center, new.center) > center_tolerance:
            return False
        return new.bbox.distance_to_point(old.center) <= center_tolerance
    if old.surface_type == "cylinder":
        if old.radius is None or new.radius is None:
            return False
        if abs(old.radius - new.radius) > max(1e-4, 1e-3 * max(old.radius, new.radius)):
            return False
        if old.axis_direction is not None and new.axis_direction is not None:
            if abs(_dot3(old.axis_direction, new.axis_direction)) < 0.999:
                return False
            if old.axis_origin is not None and new.axis_origin is not None:
                delta = tuple(
                    old.axis_origin[i] - new.axis_origin[i] for i in range(3)
                )
                projection = _dot3(delta, new.axis_direction)
                perp = tuple(
                    delta[i] - projection * new.axis_direction[i] for i in range(3)
                )
                if math.sqrt(sum(v * v for v in perp)) > center_tolerance:
                    return False
        return new.bbox.distance_to_point(old.center) <= center_tolerance
    if old.surface_type == "sphere":
        if old.radius is None or new.radius is None:
            return False
        if abs(old.radius - new.radius) > max(1e-4, 1e-3 * max(old.radius, new.radius)):
            return False
        if old.sphere_center is not None and new.sphere_center is not None:
            if _point_distance(old.sphere_center, new.sphere_center) > center_tolerance:
                return False
            if abs(_point_distance(old.center, new.sphere_center) - new.radius) > center_tolerance:
                return False
        elif _point_distance(old.center, new.center) > center_tolerance:
            return False
        return new.bbox.distance_to_point(old.center) <= center_tolerance
    if old.surface_type == "torus":
        if old.radius is None or new.radius is None:
            return False
        if abs(old.radius - new.radius) > max(1e-4, 1e-3 * max(old.radius, new.radius)):
            return False
        if old.minor_radius is not None and new.minor_radius is not None:
            if abs(old.minor_radius - new.minor_radius) > max(
                1e-4, 1e-3 * max(old.minor_radius, new.minor_radius)
            ):
                return False
        if old.axis_direction is not None and new.axis_direction is not None:
            if abs(_dot3(old.axis_direction, new.axis_direction)) < 0.999:
                return False
        if old.axis_origin is not None and new.axis_origin is not None:
            if _point_distance(old.axis_origin, new.axis_origin) > center_tolerance:
                return False
        return new.bbox.distance_to_point(old.center) <= center_tolerance
    return _geom_matches_geom(old, new, center_tolerance)


def _can_share_split_cylinder(
    old: FaceGeometry,
    new: FaceGeometry,
    owners: Sequence[FaceGeometry],
    center_tolerance: float,
) -> bool:
    """Allow seam-split cylinder halves to merge back into one full cylinder.

    A STEP exporter may split a closed cylinder into two half-cylinder faces.
    OCC defeaturing can legitimately reconstitute the full cylinder (same
    axis/radius/axial span, angular coverage summing to 2*pi).  This preserves
    the surface and does not lose a functional face boundary, unlike merging
    two distinct neighbouring planes.
    """
    if old.surface_type != "cylinder" or new.surface_type != "cylinder":
        return False
    if old.angular_span is None or new.angular_span is None:
        return False
    if old.angular_span >= TWO_PI - 1e-3:
        return False
    if new.angular_span < TWO_PI - 0.2:
        return False
    if not owners:
        return False
    fragments = [old, *owners]
    for fragment in fragments:
        if fragment.surface_type != "cylinder":
            return False
        if fragment.angular_span is None:
            return False
        if not _geom_covers_snapshot(fragment, new, center_tolerance):
            return False
        if fragment.axial_min is None or fragment.axial_max is None:
            return False
        if new.axial_min is None or new.axial_max is None:
            return False
        if abs(fragment.axial_min - new.axial_min) > center_tolerance:
            return False
        if abs(fragment.axial_max - new.axial_max) > center_tolerance:
            return False
        if bool(fragment.concave) != bool(new.concave):
            return False
    coverage = sum(float(fragment.angular_span) for fragment in fragments)
    if abs(coverage - TWO_PI) > 0.25:
        return False
    old_area = sum(fragment.area for fragment in fragments)
    if old_area <= 0.0 or abs(new.area - old_area) > 0.05 * old_area + 1e-6:
        return False
    return True


def _snapshots_survive(
    after_geoms: Sequence[FaceGeometry],
    snapshots: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> bool:
    """Require every snapshot to match a surviving face without silent merges.

    One-to-one assignment catches OCC merging two adjacent non-candidate faces
    into one larger face.  The only allowed many-to-one case is a seam-split
    full cylinder reconstituted from complementary angular fragments (see
    ``_can_share_split_cylinder``).
    """
    owners: dict[int, list[FaceGeometry]] = {}
    for ref in snapshots:
        old = ref.geom
        matched: int | None = None
        for index, geom in enumerate(after_geoms):
            if index in owners:
                continue
            if _geom_covers_snapshot(old, geom, center_tolerance):
                matched = index
                break
        if matched is None:
            for index, geom in enumerate(after_geoms):
                if index not in owners:
                    continue
                if _can_share_split_cylinder(
                    old, geom, owners[index], center_tolerance
                ):
                    matched = index
                    break
        if matched is None:
            return False
        owners.setdefault(matched, []).append(old)
    return True


def _non_candidate_faces_survive(
    after_geoms: Sequence[FaceGeometry],
    survivor_faces: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> bool:
    """All faces that were neither candidates nor protected must still exist."""
    if not survivor_faces:
        return True
    return _snapshots_survive(after_geoms, survivor_faces, center_tolerance)


def _group_fully_removed(
    after_geoms: Sequence[FaceGeometry],
    member_geoms: Sequence[FaceGeometry],
    summary: dict[str, Any],
    center_tolerance: float,
) -> bool:
    """Verify a candidate group truly disappeared from the resulting solid.

    OCC may merge split half-cylinders back into one full cylinder.  Such a
    face is no longer a candidate after reclassification, but it was not
    removed; checking only "no remaining candidates" would over-report it.
    """
    for old in member_geoms:
        if any(
            _geom_matches_geom(new, old, center_tolerance, area_fraction=0.35)
            for new in after_geoms
        ):
            return False
    aggregate_area = float(summary["total_area"])
    aggregate_center = tuple(float(v) for v in summary["center"])
    surface_types = set(summary["surface_types"])
    max_radius = summary.get("max_radius")
    # Localized hole/boss features can also be restructured into a different
    # number of cylindrical fragments (e.g. four quarters -> two halves).  Any
    # matching-radius cylinder inside the group's original bounding box means
    # the feature geometry is still there.
    if str(summary.get("kind")) in ("hole", "boss") and max_radius is not None:
        xs_min = min(old.bbox.min[0] for old in member_geoms) - center_tolerance
        ys_min = min(old.bbox.min[1] for old in member_geoms) - center_tolerance
        zs_min = min(old.bbox.min[2] for old in member_geoms) - center_tolerance
        xs_max = max(old.bbox.max[0] for old in member_geoms) + center_tolerance
        ys_max = max(old.bbox.max[1] for old in member_geoms) + center_tolerance
        zs_max = max(old.bbox.max[2] for old in member_geoms) + center_tolerance
        for new in after_geoms:
            if new.surface_type not in surface_types or new.radius is None:
                continue
            if abs(new.radius - float(max_radius)) > max(1e-3, 0.05 * max(1.0, float(max_radius))):
                continue
            if (
                xs_min <= new.center[0] <= xs_max
                and ys_min <= new.center[1] <= ys_max
                and zs_min <= new.center[2] <= zs_max
            ):
                return False
    for new in after_geoms:
        if new.surface_type not in surface_types:
            continue
        if max_radius is None:
            if new.radius is not None:
                continue
        elif new.radius is None or abs(new.radius - float(max_radius)) > max(
            1e-3, 0.05 * max(1.0, float(max_radius))
        ):
            continue
        if _point_distance(new.center, aggregate_center) > center_tolerance:
            continue
        if abs(new.area - aggregate_area) <= 0.35 * aggregate_area + 1e-6:
            return False
    return True


def _is_protected(
    info: FaceInfo,
    solid_id: int,
    config: RuntimeConfig,
    tolerances: ResolvedTolerances,
    face_refs: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> bool:
    if _matches_face_ref(info, solid_id, face_refs, center_tolerance):
        return True
    for region in config.protected_regions:
        margin = tolerances.protection_margin if region.margin is None else region.margin
        for selector in region.selectors:
            if isinstance(selector, BoxSelector):
                region_box = BBox3(selector.min, selector.max)
                expanded = region_box.expanded(margin)
                if expanded.distance_to_point(info.center) <= 1e-9:
                    return True
                # A long face can cross a load/heat zone while its centroid lies
                # outside.  Treat it as protected when the protected region's
                # centre falls inside the (margin-expanded) face bounding box.
                # Do not simply test raw bbox intersection: a longitudinal
                # fillet ending at a flange contact patch would otherwise be
                # frozen as a whole just because its end cap touches the patch.
                if info.geom.bbox.expanded(margin).distance_to_point(region_box.center()) <= 1e-9:
                    return True
            elif isinstance(selector, SphereSelector):
                # A long face whose centroid lies outside the sphere can still
                # cross the protected zone (sphere centre inside the face's
                # bounding box).  Do not use a padded bbox distance here: the
                # AABB of a quarter-cylinder fillet includes empty corner
                # space and would over-protect fillets merely near the sphere.
                if info.geom.bbox.distance_to_point(selector.center) <= 1e-12:
                    return True
                if _point_distance(info.center, selector.center) <= selector.radius + margin:
                    return True
            # FaceIdSelector is handled by face_refs above.
    return False


def _mark_protected(
    infos: list[FaceInfo],
    adjacency: Sequence[set[int]],
    solid_id: int,
    config: RuntimeConfig,
    tolerances: ResolvedTolerances,
    face_refs: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> None:
    for info in infos:
        info.protected = _is_protected(info, solid_id, config, tolerances, face_refs, center_tolerance)
    # Hole/boss caps belong to the same feature as their cylinder.  Keep the
    # whole feature when the cap is protected.  Fillet bands are not propagated:
    # a load patch at one end should not freeze an entire longitudinal fillet
    # loop whose centroids lie outside the protected region.
    changed = True
    while changed:
        changed = False
        for idx, info in enumerate(infos):
            if info.kind not in ("hole", "boss") or info.protected:
                continue
            for neighbor_pos in adjacency[idx]:
                neighbor = infos[neighbor_pos]
                if neighbor.protected and neighbor.kind == info.kind:
                    info.protected = True
                    changed = True
                    break


def _analyze_current(
    solid: TopoDS_Solid,
    solid_id: int,
    config: RuntimeConfig,
    rules: FeatureRules,
    tolerances: ResolvedTolerances,
    face_refs: Sequence[ProtectedFaceRef],
    center_tolerance: float,
) -> tuple[list[FaceInfo], list[set[int]]]:
    faces = solid_faces(solid)
    geoms = [measure_face(face, pos + 1) for pos, face in enumerate(faces)]
    adjacency = face_adjacency(solid, faces)
    infos = classify_faces(geoms, faces, adjacency, rules, tolerances)
    _mark_protected(infos, adjacency, solid_id, config, tolerances, face_refs, center_tolerance)
    return infos, adjacency


def _attempt_defeature(
    solid: TopoDS_Solid,
    faces: Sequence[TopoDS_Face],
    *,
    baseline_volume: float,
    baseline_bbox: BBox3,
    bbox_tolerance: float,
    tolerances: ResolvedTolerances,
    protected_faces: Sequence[ProtectedFaceRef] = (),
    survivor_faces: Sequence[ProtectedFaceRef] = (),
    solid_id: int = 1,
    center_tolerance: float = 0.0,
) -> tuple[TopoDS_Solid | None, str | None]:
    baseline_volume = _require_positive_finite(baseline_volume, "基线体积")
    try:
        return _attempt_defeature_impl(
            solid,
            faces,
            baseline_volume=baseline_volume,
            baseline_bbox=baseline_bbox,
            bbox_tolerance=bbox_tolerance,
            tolerances=tolerances,
            protected_faces=protected_faces,
            survivor_faces=survivor_faces,
            solid_id=solid_id,
            center_tolerance=center_tolerance,
        )
    except Exception as exc:  # noqa: BLE001 —— OCC Standard_Failure 等按组失败返回
        return None, f"去特征几何内核异常: {type(exc).__name__}: {exc}"


def _attempt_defeature_impl(
    solid: TopoDS_Solid,
    faces: Sequence[TopoDS_Face],
    *,
    baseline_volume: float,
    baseline_bbox: BBox3,
    bbox_tolerance: float,
    tolerances: ResolvedTolerances,
    protected_faces: Sequence[ProtectedFaceRef] = (),
    survivor_faces: Sequence[ProtectedFaceRef] = (),
    solid_id: int = 1,
    center_tolerance: float = 0.0,
) -> tuple[TopoDS_Solid | None, str | None]:
    if not faces:
        return None, "空候选面"
    before_volume = shape_volume(solid)
    before_face_count = shape_counts(solid).get("faces", 0)
    builder = BRepAlgoAPI_Defeaturing()
    builder.SetShape(solid)
    for face in faces:
        builder.AddFaceToRemove(face)
    builder.Build()
    if not builder.IsDone():
        return None, "OCC 去特征未完成"
    candidate = builder.Shape()
    if candidate.IsNull():
        return None, "OCC 去特征返回空形状"
    try:
        solids = extract_solids(candidate)
    except GeometryError:
        return None, "去特征结果不含有效实体"
    if len(solids) != 1:
        return None, "去特征结果实体数量不是 1"
    result = solids[0]
    if not BRepCheck_Analyzer(result).IsValid():
        return None, "去特征结果未通过 BRepCheck 几何有效性检查"
    volume = shape_volume(result)
    if not math.isfinite(volume) or volume <= 0.0:
        return None, "去特征结果体积非法"
    # OCC can report IsDone=True while leaving the shape untouched when a
    # partial fillet loop is offered for removal.  Treat a no-op as failure so
    # the caller never reports a feature as removed when it still exists.
    if (
        shape_counts(result).get("faces", 0) == before_face_count
        and abs(volume - before_volume) <= 1e-9 * max(1.0, abs(before_volume))
    ):
        return None, "去特征未产生实际几何变化（no-op）"
    change_pct = abs(volume - baseline_volume) / baseline_volume * 100.0
    if not math.isfinite(change_pct) or change_pct > tolerances.max_volume_change_percent + 1e-9:
        return None, (
            f"体积变化 {change_pct:.4f}% 超过上限 {tolerances.max_volume_change_percent:.4f}%"
        )
    bbox = shape_bbox(result, label="defeature result")
    for before, after in zip(
        (*baseline_bbox.min, *baseline_bbox.max),
        (*bbox.min, *bbox.max),
    ):
        if abs(before - after) > bbox_tolerance:
            return None, "包围盒变化超过允许阈值"
    if protected_faces or survivor_faces:
        raw_after = _analyze_raw_solid(result, solid_id, 1)
        if protected_faces and not _protected_faces_survive_in(
            raw_after.geoms, protected_faces, center_tolerance
        ):
            return None, "去特征会连带破坏受保护面"
        if survivor_faces and not _non_candidate_faces_survive(
            raw_after.geoms, survivor_faces, center_tolerance
        ):
            return None, "去特征会连带破坏非候选面"
    return result, None


def _unify_same_domain(
    solid: TopoDS_Solid,
    *,
    baseline_volume: float,
    tolerances: ResolvedTolerances,
    protected_faces: Sequence[ProtectedFaceRef] = (),
    solid_id: int = 1,
    center_tolerance: float = 0.0,
    bbox_tolerance: float | None = None,
) -> tuple[TopoDS_Solid, str | None]:
    try:
        before_bbox = (
            shape_bbox(solid, label=f"solid {solid_id} before same-domain")
            if bbox_tolerance is not None
            else None
        )
        # Never concatenate/rebuild B-spline faces during cleanup; only merge
        # same-domain analytic faces/edges, then re-check the guards below.
        unifier = ShapeUpgrade_UnifySameDomain(solid, True, True, False)
        unifier.Build()
        candidate = unifier.Shape()
        if candidate.IsNull():
            return solid, "same-domain 合并未返回有效形状，已保留未合并结果"
        solids = extract_solids(candidate)
        if len(solids) != 1:
            return solid, "same-domain 合并改变实体数量，已跳过"
        result = solids[0]
        if not BRepCheck_Analyzer(result).IsValid():
            return solid, "same-domain 合并结果未通过几何有效性检查，已跳过"
        volume = shape_volume(result)
        if not math.isfinite(volume) or volume <= 0.0:
            return solid, "same-domain 合并结果体积非法，已跳过"
        try:
            baseline = _require_positive_finite(baseline_volume, "same-domain 基线体积")
        except GeometryError as exc:
            return solid, f"{exc}，已跳过"
        change_pct = abs(volume - baseline) / baseline * 100.0
        if not math.isfinite(change_pct) or change_pct > tolerances.max_volume_change_percent + 1e-9:
            return solid, "same-domain 合并引起体积变化超限，已跳过"
        if before_bbox is not None and bbox_tolerance is not None:
            after_bbox = shape_bbox(result, label=f"solid {solid_id} after same-domain")
            for before, after in zip(
                (*before_bbox.min, *before_bbox.max),
                (*after_bbox.min, *after_bbox.max),
            ):
                if abs(before - after) > bbox_tolerance:
                    return solid, "same-domain 合并引起包围盒变化超限，已跳过"
        if protected_faces:
            raw_after = _analyze_raw_solid(result, solid_id, 1)
            if not _protected_faces_survive_in(
                raw_after.geoms, protected_faces, center_tolerance
            ):
                return solid, "same-domain 合并会破坏受保护面，已跳过"
        return result, None
    except Exception as exc:  # surfaced as a warning, never silently swallowed
        return solid, f"same-domain 合并失败，已跳过: {type(exc).__name__}: {exc}"


def _group_sort_key(infos: Sequence[FaceInfo], indices: Sequence[int]) -> tuple[int, float, int]:
    summary = group_summary(infos, indices)
    priority = {"hole": 0, "boss": 1, "fillet": 2, "trim": 3}.get(str(summary["kind"]), 9)
    return (priority, -float(summary["total_area"]), -len(indices))


def _plane_normal(face: TopoDS_Face) -> tuple[float, float, float]:
    direction = BRepAdaptor_Surface(face).Plane().Axis().Direction()
    return (float(direction.X()), float(direction.Y()), float(direction.Z()))


def _face_axial_bounds(
    face: TopoDS_Face, direction: tuple[float, float, float]
) -> tuple[float, float] | None:
    values: list[float] = []
    explorer = TopExp_Explorer(face, TopAbs_VERTEX)
    while explorer.More():
        point = BRep_Tool.Pnt_s(TopoDS.Vertex_s(explorer.Current()))
        values.append(
            float(point.X()) * direction[0]
            + float(point.Y()) * direction[1]
            + float(point.Z()) * direction[2]
        )
        explorer.Next()
    if not values:
        return None
    return (min(values), max(values))


def _broken_fillet_healing_plan(
    infos: Sequence[FaceInfo],
    adjacency: Sequence[set[int]],
    group: Sequence[int],
    tolerances: ResolvedTolerances,
    rules: FeatureRules | None = None,
) -> tuple[list[int], list[int]] | None:
    """Find tiny coplanar side facets that must be removed with broken arcs.

    After neighbouring fillets are removed, OCC sometimes leaves two short
    convex arc fragments plus their tiny vertical side facets.  Defeaturing
    the arc alone is a no-op, but submitting the arc(s) together with the
    matched side facet(s) restores the clean sharp corner.  Only small planar
    faces perpendicular to the cylinder axis with the exact same axial span
    as the fragment qualify; large walls/top faces and protected faces never
    enter this auxiliary set.  When ``rules`` is supplied, auxiliary planar
    faces obey the declared planar-sliver/chamfer gates so thermal modes
    (``planar_slivers=false``) and ``chamfers=false`` never lose side walls.
    """
    if not group:
        return None
    if rules is not None and not (rules.planar_slivers and rules.sliver_faces):
        return None
    members: set[int] = set(group)
    for index in group:
        info = infos[index]
        if info.kind != "fillet" or info.protected or info.geom.surface_type != "cylinder":
            return None
    auxiliary: set[int] = set()
    for index in list(group):
        geom = infos[index].geom
        if (
            geom.axis_direction is None
            or geom.axial_min is None
            or geom.axial_max is None
            or geom.radius is None
        ):
            continue
        direction = geom.axis_direction
        axial_span = abs(geom.axial_max - geom.axial_min)
        axial_tolerance = max(1e-3, 0.05 * axial_span)
        # Conservative cap: besides tiny-face threshold, limit auxiliary facet
        # area relative to the fillet strip size so a functional wall next to a
        # large-radius fillet is not swept away as a "side facet".
        max_aux_area = max(
            tolerances.tiny_face_area * 1.5,
            min(
                math.pi * geom.radius * geom.radius * 0.75,
                2.0 * geom.radius * axial_span,
            ),
        )
        for neighbor_pos in adjacency[index]:
            neighbor = infos[neighbor_pos]
            if neighbor.protected or neighbor.geom.surface_type != "plane":
                continue
            if neighbor.kind not in (None, "trim"):
                continue
            if rules is not None and (
                not rules.chamfers
                and _is_chamfer_geometry(neighbor.geom, tolerances)
            ):
                continue
            normal = _plane_normal(neighbor.face)
            alignment = abs(
                normal[0] * direction[0]
                + normal[1] * direction[1]
                + normal[2] * direction[2]
            )
            if alignment > 0.25:
                continue
            bounds = _face_axial_bounds(neighbor.face, direction)
            if bounds is None:
                continue
            if (
                abs(bounds[0] - geom.axial_min) > axial_tolerance
                or abs(bounds[1] - geom.axial_max) > axial_tolerance
            ):
                continue
            if neighbor.geom.area > max_aux_area:
                continue
            auxiliary.add(neighbor_pos)
    if not auxiliary:
        return None
    # If two arc fragments share one tiny side facet, remove them together.
    for aux_index in auxiliary:
        for neighbor_pos in adjacency[aux_index]:
            neighbor = infos[neighbor_pos]
            if (
                neighbor.kind == "fillet"
                and not neighbor.protected
                and neighbor.geom.surface_type == "cylinder"
            ):
                members.add(neighbor_pos)
    return sorted(members), sorted(auxiliary)


def _healing_summary(
    infos: Sequence[FaceInfo],
    healing_members: Sequence[int],
    auxiliary: Sequence[int],
) -> dict[str, Any]:
    """Summary covering both arcs and the auxiliary facets actually removed."""
    summary = dict(group_summary(infos, healing_members))
    auxiliary_area = sum(infos[i].geom.area for i in auxiliary)
    summary["face_count"] = int(summary["face_count"]) + len(auxiliary)
    summary["total_area"] = round(float(summary["total_area"]) + auxiliary_area, 6)
    summary["healed_auxiliary_faces"] = len(auxiliary)
    face_ids = set(int(v) for v in summary.get("face_ids", []))
    face_ids.update(int(infos[i].geom.index) for i in auxiliary)
    summary["face_ids"] = sorted(face_ids)
    surface_types = set(summary["surface_types"])
    surface_types.update(infos[i].geom.surface_type for i in auxiliary)
    summary["surface_types"] = sorted(surface_types)
    return summary


def optimize_solid(
    solid: TopoDS_Solid,
    *,
    solid_id: int,
    config: RuntimeConfig,
    rules: FeatureRules,
    tolerances: ResolvedTolerances,
    face_refs: Sequence[ProtectedFaceRef],
    center_tolerance: float,
    bbox_tolerance: float,
) -> tuple[
    TopoDS_Solid,
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[str],
    dict[str, Any],
]:
    """Optimize one solid.

    Returns ``(new_solid, removed_groups, skipped_groups, warnings, partial_info)``.
    ``partial_info["partial"]`` is true when candidate features remain
    unattempted because the iteration cap was reached or geometry re-analysis
    failed; the returned solid is still a valid intermediate result.
    """
    baseline_volume = _require_positive_finite(shape_volume(solid), f"solid {solid_id} 基线体积")
    baseline_bbox = shape_bbox(solid, label=f"solid {solid_id}")
    infos, adjacency = _analyze_current(
        solid, solid_id, config, rules, tolerances, face_refs, center_tolerance
    )
    candidate_indices = [i for i, info in enumerate(infos) if info.kind is not None and not info.protected]
    if not candidate_indices:
        warning: str | None = None
        result = solid
        if config.unify_same_domain:
            protected_now = [
                ProtectedFaceRef(solid_id, info.geom) for info in infos if info.protected
            ]
            result, warning = _unify_same_domain(
                solid,
                baseline_volume=baseline_volume,
                tolerances=tolerances,
                protected_faces=protected_now,
                solid_id=solid_id,
                center_tolerance=center_tolerance,
                bbox_tolerance=bbox_tolerance,
            )
        return result, [], [], [warning] if warning else [], {
            "partial": False,
            "reasons": [],
            "iteration_limit": None,
            "iterations_used": 0,
            "analysis_error": None,
            "unprocessed_candidates": 0,
        }

    removed: list[dict[str, Any]] = []
    current = solid
    initial_groups = candidate_groups(infos, adjacency)

    # Fast path: try all candidates together.  Most clean models succeed here
    # and avoid repeated face analysis.
    batch_faces = [infos[i].face for i in candidate_indices]
    protected_now = [ProtectedFaceRef(solid_id, info.geom) for info in infos if info.protected]
    survivor_now = [
        ProtectedFaceRef(solid_id, info.geom)
        for info in infos
        if info.kind is None and not info.protected
    ]
    batch, _batch_reason = _attempt_defeature(
        solid,
        batch_faces,
        baseline_volume=baseline_volume,
        baseline_bbox=baseline_bbox,
        bbox_tolerance=bbox_tolerance,
        tolerances=tolerances,
        protected_faces=protected_now,
        survivor_faces=survivor_now,
        solid_id=solid_id,
        center_tolerance=center_tolerance,
    )
    if batch is not None:
        try:
            raw_after = _analyze_raw_solid(batch, solid_id, 1)
            initial_summaries = {
                tuple(group): group_summary(infos, group) for group in initial_groups
            }
            batch_complete = all(
                _group_fully_removed(
                    raw_after.geoms,
                    [infos[i].geom for i in group],
                    initial_summaries[tuple(group)],
                    center_tolerance,
                )
                for group in initial_groups
            )
        except Exception:  # noqa: BLE001 —— 批处理不复核失败则退回逐组
            batch_complete = False
        if batch_complete:
            current = batch
            for group in initial_groups:
                summary = dict(initial_summaries[tuple(group)])
                summary["solid_id"] = solid_id
                removed.append(summary)
    cap_skipped: list[dict[str, Any]] = []
    partial_reasons: list[str] = []
    analysis_error: str | None = None
    iteration_limit_hit = False
    iterations_used = 0
    max_iterations = 0
    current_infos = infos
    current_adjacency = adjacency
    current_analysis_valid = False
    skipped: list[dict[str, Any]] = []
    if current is solid:
        # Controlled fallback: remove one connected feature group at a time,
        # skipping groups that fail geometric validity / volume / bbox checks.
        # A rejected group may be retried once after later removals change the
        # geometry (bounded retry; stable failures stay rejected).
        rejected: dict[tuple[object, ...], tuple[int, int]] = {}
        skipped_by_sig: dict[tuple[object, ...], dict[str, Any]] = {}
        max_group_attempts = 2
        geometry_version = 0
        accepted_bbox_baseline = baseline_bbox
        max_iterations = max(64, len(infos) * 2 + len(initial_groups) * 2)
        loop_completed = False
        for iteration in range(max_iterations):
            iterations_used = iteration + 1
            try:
                current_infos, current_adjacency = _analyze_current(
                    current, solid_id, config, rules, tolerances, face_refs, center_tolerance
                )
                groups = candidate_groups(current_infos, current_adjacency)
                current_analysis_valid = True
            except Exception as exc:  # noqa: BLE001
                message = f"当前几何重新分析失败: {type(exc).__name__}: {exc}"
                cap_skipped.append({
                    "solid_id": solid_id,
                    "kind": "unknown",
                    "reason": message,
                })
                partial_reasons.append(message)
                analysis_error = message
                current_analysis_valid = False
                break
            pending: list[tuple[list[int], tuple[object, ...]]] = []
            for group in groups:
                sig = group_signature(current_infos, group)
                record = rejected.get(sig)
                if record is None:
                    pending.append((group, sig))
                    continue
                rejected_version, reject_count = record
                if (
                    rejected_version < geometry_version
                    and reject_count < max_group_attempts
                ):
                    pending.append((group, sig))
            if not pending:
                loop_completed = True
                break
            pending.sort(key=lambda item: _group_sort_key(current_infos, item[0]))
            group, sig = pending[0]
            summary = group_summary(current_infos, group)
            summary["solid_id"] = solid_id
            is_boss = summary["kind"] == "boss"
            # Boss removal may legitimately shrink the envelope once by at most
            # small_boss_height, measured against the original global baseline
            # (so successive bosses cannot accumulate drift).  Non-boss groups
            # are compared with the baseline accepted after those boss shrinks,
            # never with the moving per-group current bbox.
            if is_boss:
                attempt_baseline_bbox = baseline_bbox
                group_bbox_tolerance = max(bbox_tolerance, tolerances.small_boss_height)
            else:
                attempt_baseline_bbox = accepted_bbox_baseline
                group_bbox_tolerance = bbox_tolerance
            protected_now = [
                ProtectedFaceRef(solid_id, info.geom) for info in current_infos if info.protected
            ]
            survivor_now = [
                ProtectedFaceRef(solid_id, info.geom)
                for info in current_infos
                if info.kind is None and not info.protected
            ]
            attempt, reason = _attempt_defeature(
                current,
                [current_infos[i].face for i in group],
                baseline_volume=baseline_volume,
                baseline_bbox=attempt_baseline_bbox,
                bbox_tolerance=group_bbox_tolerance,
                tolerances=tolerances,
                protected_faces=protected_now,
                survivor_faces=survivor_now,
                solid_id=solid_id,
                center_tolerance=center_tolerance,
            )
            record_group = list(group)
            if attempt is None and summary["kind"] == "fillet":
                try:
                    plan = _broken_fillet_healing_plan(
                        current_infos, current_adjacency, group, tolerances, rules=rules
                    )
                except Exception as exc:  # noqa: BLE001
                    plan = None
                    reason = (
                        f"{reason or '去特征失败'}；healing 规划异常: "
                        f"{type(exc).__name__}: {exc}"
                    )
                if plan is not None:
                    healing_members, auxiliary = plan
                    healing_summary = _healing_summary(current_infos, healing_members, auxiliary)
                    healing_summary["solid_id"] = solid_id
                    submitted = set(healing_members) | set(auxiliary)
                    healing_survivors = [
                        ProtectedFaceRef(solid_id, info.geom)
                        for pos, info in enumerate(current_infos)
                        if pos not in submitted and info.kind is None and not info.protected
                    ]
                    healing_attempt, healing_reason = _attempt_defeature(
                        current,
                        [
                            current_infos[i].face
                            for i in (*healing_members, *auxiliary)
                        ],
                        baseline_volume=baseline_volume,
                        baseline_bbox=accepted_bbox_baseline,
                        bbox_tolerance=bbox_tolerance,
                        tolerances=tolerances,
                        protected_faces=protected_now,
                        survivor_faces=healing_survivors,
                        solid_id=solid_id,
                        center_tolerance=center_tolerance,
                    )
                    if healing_attempt is not None:
                        attempt = healing_attempt
                        summary = healing_summary
                        record_group = healing_members
                    elif healing_reason:
                        reason = f"{reason or '去特征失败'}；healing 失败: {healing_reason}"
            if attempt is None:
                reject_count = rejected.get(sig, (geometry_version, 0))[1] + 1
                rejected[sig] = (geometry_version, reject_count)
                skipped_summary = dict(summary)
                skipped_summary["reason"] = reason or "去特征失败"
                skipped_by_sig[sig] = skipped_summary
                continue
            try:
                raw_after = _analyze_raw_solid(attempt, solid_id, 1)
                fully_removed = _group_fully_removed(
                    raw_after.geoms,
                    [current_infos[i].geom for i in record_group],
                    summary,
                    center_tolerance,
                )
                removal_error: str | None = None
            except Exception as exc:  # noqa: BLE001
                fully_removed = False
                removal_error = f"{type(exc).__name__}: {exc}"
            if not fully_removed:
                reject_count = rejected.get(sig, (geometry_version, 0))[1] + 1
                rejected[sig] = (geometry_version, reject_count)
                skipped_summary = dict(summary)
                skipped_summary["reason"] = (
                    "去特征后目标特征仍存在（可能被合并或重分类）"
                    if removal_error is None
                    else f"去特征后校验异常: {removal_error}"
                )
                skipped_by_sig[sig] = skipped_summary
                continue
            removed.append(summary)
            rejected.pop(sig, None)
            skipped_by_sig.pop(sig, None)
            current = attempt
            geometry_version += 1
            current_analysis_valid = False
            if is_boss:
                try:
                    accepted_bbox_baseline = shape_bbox(
                        current, label=f"solid {solid_id} after boss removal"
                    )
                except Exception:  # noqa: BLE001
                    pass
        if not loop_completed and analysis_error is None:
            iteration_limit_hit = True
            cap_message = f"达到迭代上限 {max_iterations}，剩余候选特征未处理"
            partial_reasons.append(cap_message)
            try:
                current_infos, current_adjacency = _analyze_current(
                    current, solid_id, config, rules, tolerances, face_refs, center_tolerance
                )
                remaining_groups = candidate_groups(current_infos, current_adjacency)
            except Exception as exc:  # noqa: BLE001
                remaining_groups = []
                cap_skipped.append({
                    "solid_id": solid_id,
                    "kind": "unknown",
                    "reason": (
                        f"达到迭代上限后重分析剩余特征失败: "
                        f"{type(exc).__name__}: {exc}"
                    ),
                })
            for group in remaining_groups:
                sig = group_signature(current_infos, group)
                if sig in rejected:
                    continue
                summary = group_summary(current_infos, group)
                summary["solid_id"] = solid_id
                summary["reason"] = cap_message
                cap_skipped.append(summary)
        skipped = list(skipped_by_sig.values())
    skipped.extend(cap_skipped)

    warnings: list[str] = []
    if config.unify_same_domain:
        unify_warning: str | None = None
        protected_for_unify: list[ProtectedFaceRef] = []
        if config.protected_regions:
            try:
                if current_analysis_valid:
                    unify_infos = current_infos
                else:
                    unify_infos, _ = _analyze_current(
                        current,
                        solid_id,
                        config,
                        rules,
                        tolerances,
                        face_refs,
                        center_tolerance,
                    )
                    current_infos = unify_infos
                    current_analysis_valid = True
                protected_for_unify = [
                    ProtectedFaceRef(solid_id, info.geom)
                    for info in unify_infos
                    if info.protected
                ]
            except Exception as exc:  # noqa: BLE001
                unify_warning = (
                    f"same-domain 合并前重新分析失败，已跳过: "
                    f"{type(exc).__name__}: {exc}"
                )
        if unify_warning is None:
            current, unify_warning = _unify_same_domain(
                current,
                baseline_volume=baseline_volume,
                tolerances=tolerances,
                protected_faces=protected_for_unify,
                solid_id=solid_id,
                center_tolerance=center_tolerance,
                bbox_tolerance=bbox_tolerance,
            )
        if unify_warning:
            warnings.append(unify_warning)
    if skipped:
        warnings.append(f"有 {len(skipped)} 个候选特征组未删除，原因见 skipped_features")
    if cap_skipped:
        if iteration_limit_hit:
            warnings.append(
                f"迭代上限/回退提前终止：仍有 {len(cap_skipped)} 个候选特征未处理（详见 skipped_features）"
            )
        elif analysis_error is not None:
            warnings.append(
                f"几何重新分析异常导致提前终止：仍有 {len(cap_skipped)} 个候选特征未处理（详见 skipped_features）"
            )
    if partial_reasons:
        warnings.append("优化未完全完成（partial）：部分候选特征未处理，详见 partial_reasons/diagnostics")
    partial_info = {
        "partial": bool(partial_reasons),
        "reasons": list(partial_reasons),
        "iteration_limit": max_iterations if iteration_limit_hit else None,
        "iterations_used": iterations_used,
        "analysis_error": analysis_error,
        "unprocessed_candidates": len(cap_skipped),
    }
    return current, removed, skipped, warnings, partial_info


def _rules_dict(rules: FeatureRules) -> dict[str, bool]:
    return {f.name: getattr(rules, f.name) for f in fields(rules)}


def _verify_exported_solids(
    verified_solids: Sequence[TopoDS_Solid],
    expected: Sequence[tuple[int, float, BBox3]],
) -> None:
    """Read-back reconciliation: every exported solid must match in-memory shape."""
    if len(verified_solids) != len(expected):
        raise GeometryError(
            f"输出模型实体数量与内存结果不一致：期望 {len(expected)}，实际 {len(verified_solids)}"
        )
    for position, (solid_id, expected_volume, expected_bbox) in enumerate(expected):
        solid = verified_solids[position]
        volume = shape_volume(solid)
        if not math.isfinite(volume) or volume <= 0.0:
            raise GeometryError(f"输出 solid {solid_id} 体积非法: {volume!r}")
        volume_tolerance = max(1e-6, 1e-5 * expected_volume)
        if abs(volume - expected_volume) > volume_tolerance:
            raise GeometryError(
                f"输出 solid {solid_id} 体积与内存优化结果不一致: "
                f"{expected_volume} -> {volume}"
            )
        actual_bbox = shape_bbox(solid, label=f"output solid {solid_id}")
        bbox_tolerance = max(
            1e-4,
            1e-5 * max(expected_bbox.diagonal(), actual_bbox.diagonal()),
        )
        for axis, (before, after) in enumerate(
            zip(
                (*expected_bbox.min, *expected_bbox.max),
                (*actual_bbox.min, *actual_bbox.max),
            )
        ):
            if abs(before - after) > bbox_tolerance:
                raise GeometryError(
                    f"输出 solid {solid_id} 包围盒与内存优化结果不一致"
                    f"（边界索引 {axis}）: {before} -> {after}"
                )


def optimize_file(
    input_path: str | Path,
    output_path: str | Path,
    *,
    config_path: str | Path | None = None,
    mode: str | None = None,
) -> OptimizationResult:
    """Optimize one STEP model and export a separate optimized STEP file."""
    started = time.perf_counter()
    source = Path(input_path)
    target = Path(output_path)
    if target.suffix.lower() not in (".step", ".stp"):
        raise ValueError(f"输出文件必须为 .step 或 .stp，收到: {target}")
    if target.exists():
        same_path = False
        if source.exists():
            try:
                same_path = source.resolve() == target.resolve() or os.path.samefile(source, target)
            except OSError:
                same_path = source.resolve() == target.resolve()
        if same_path:
            raise ValueError("输出路径不能与输入模型相同；原模型必须保持不变")
        raise ValueError(f"输出路径已存在，拒绝覆盖: {target}")
    config = load_config(config_path, cli_mode=mode)
    rules, warnings = conservative_rules_for(config)
    cleanup_stale_temp_files(target.parent, exclude=(source, target))

    shape = load_shape(source)
    solids = extract_solids(shape)
    size = model_size(shape)
    # Model-level thresholds are retained in the JSON summary for
    # compatibility; each solid is actually optimized with thresholds derived
    # from its own bbox diagonal / surface area so small parts in an assembly
    # do not inherit the whole-model scale.
    model_tolerances = resolve_tolerances(config.tolerances, size, config.mode)
    if any(sid > len(solids) for sid in config.protected_solids):
        raise ValueError(f"protected_solids 超出实体数量 {len(solids)}: {config.protected_solids}")

    counts_before = shape_counts(shape)
    volume_before = _require_positive_finite(shape_volume(shape), "输入模型体积")

    raw_solids: list[_RawSolid] = []
    next_face_id = 1
    for solid_id, solid in enumerate(solids, start=1):
        raw = _analyze_raw_solid(solid, solid_id, next_face_id)
        raw_solids.append(raw)
        next_face_id += len(raw.geoms)
    face_refs = _build_face_refs(raw_solids, config)

    free_topology = free_non_solid_topologies(shape)
    free_total = sum(free_topology.values())
    if free_total:
        details = ", ".join(
            f"{name}={count}" for name, count in free_topology.items() if count
        )
        warnings.append(
            f"输入含非实体拓扑（{details}）：本工具只优化并输出 solid，"
            "独立 shell/面/边/点不会保留"
        )
    unprotected_solids = [
        sid for sid in range(1, len(solids) + 1) if sid not in config.protected_solids
    ]
    if (
        not config.protected_regions
        and config.mode != "structural"
        and unprotected_solids
    ):
        warnings.append("未提供 protected_regions：热关键区未被显式标记，建议标记 heat_source/cooling/airflow 等区域")

    output_solids: list[TopoDS_Solid] = []
    removed_features: list[dict[str, Any]] = []
    skipped_features: list[dict[str, Any]] = []
    partial_reasons: list[str] = []
    solid_tolerances: dict[str, dict[str, float]] = {}
    solid_diagnostics: dict[str, dict[str, Any]] = {}
    for raw in raw_solids:
        solid_bbox = shape_bbox(raw.solid, label=f"solid {raw.solid_id}")
        solid_diagonal = solid_bbox.diagonal()
        solid_size = ModelSize(
            bbox_diagonal=solid_diagonal,
            surface_area=shape_surface_area(raw.solid),
            solid_count=1,
        )
        tolerances = resolve_tolerances(config.tolerances, solid_size, config.mode)
        solid_tolerances[str(raw.solid_id)] = tolerances.to_dict()
        center_tolerance = max(1e-3, 0.003 * solid_diagonal)
        # Fillets/holes/chamfers/trim must not move the outer envelope.  Only
        # a boss/pin removal may shrink it (by at most small_boss_height), so
        # the boss allowance is applied per boss group in optimize_solid.
        bbox_tolerance = max(1e-5, 0.002 * solid_diagonal)
        if raw.solid_id in config.protected_solids:
            solid_diagnostics[str(raw.solid_id)] = {
                "partial": False,
                "protected_solid": True,
                "reasons": [],
                "iteration_limit": None,
                "iterations_used": 0,
                "analysis_error": None,
                "unprocessed_candidates": 0,
            }
            output_solids.append(raw.solid)
            continue
        optimized, removed, skipped, solid_warnings, partial_info = optimize_solid(
            raw.solid,
            solid_id=raw.solid_id,
            config=config,
            rules=rules,
            tolerances=tolerances,
            face_refs=face_refs,
            center_tolerance=center_tolerance,
            bbox_tolerance=bbox_tolerance,
        )
        partial_info = dict(partial_info)
        partial_info["solid_tolerances"] = tolerances.to_dict()
        solid_diagnostics[str(raw.solid_id)] = partial_info
        if partial_info.get("partial"):
            for reason in partial_info.get("reasons", []):
                partial_reasons.append(f"solid {raw.solid_id}: {reason}")
        output_solids.append(optimized)
        removed_features.extend(removed)
        skipped_features.extend(skipped)
        warnings.extend(solid_warnings)

    optimized_shape = combine_solids(output_solids)
    expected_solids: list[tuple[int, float, BBox3]] = []
    for index, solid in enumerate(output_solids, start=1):
        expected_solids.append(
            (
                index,
                _require_positive_finite(shape_volume(solid), f"输出 solid {index} 体积"),
                shape_bbox(solid, label=f"输出 solid {index}"),
            )
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".simgeom_verify_", suffix=".step", dir=str(target.parent)
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        # 先写临时文件并重读校验；全部通过后才原子替换目标，失败不污染目标
        export_step(optimized_shape, temp_path)
        verified = load_shape(temp_path)
        verified_solids = extract_solids(verified)
        counts_after = shape_counts(verified)
        volume_after = shape_volume(verified)
        if not math.isfinite(volume_after) or volume_after <= 0.0:
            raise GeometryError(f"输出模型体积非法: {volume_after!r}")
        if counts_after.get("solids") != counts_before.get("solids"):
            raise GeometryError(
                f"输出模型实体数量不一致：before={counts_before.get('solids')} after={counts_after.get('solids')}"
            )
        _verify_exported_solids(verified_solids, expected_solids)
        os.replace(temp_path, target)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
    diagnostics = {
        "partial": bool(partial_reasons),
        "partial_reasons": list(partial_reasons),
        "solids": solid_diagnostics,
        "unprocessed_candidates": sum(
            int(info.get("unprocessed_candidates", 0)) for info in solid_diagnostics.values()
        ),
        "output_written": True,
    }

    result = OptimizationResult(
        input_path=str(source),
        output_path=str(target),
        mode=config.mode,
        rules=_rules_dict(rules),
        tolerances=model_tolerances.to_dict(),
        solid_tolerances=solid_tolerances,
        counts_before=counts_before,
        counts_after=counts_after,
        volume_before=volume_before,
        volume_after=volume_after,
        removed_features=removed_features,
        skipped_features=skipped_features,
        warnings=warnings,
        elapsed_seconds=time.perf_counter() - started,
        status="partial" if partial_reasons else "succeeded",
        partial_reasons=partial_reasons,
        diagnostics=diagnostics,
    )
    return result
