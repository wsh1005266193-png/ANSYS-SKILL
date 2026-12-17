"""Load-aware geometry simplification for ANSYS structural and thermal models."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
import math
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
    FaceGeometry,
    FaceInfo,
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
    combine_solids,
    export_step,
    extract_solids,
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

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "succeeded",
            "input": self.input_path,
            "output": self.output_path,
            "mode": self.mode,
            "rules": self.rules,
            "tolerances": self.tolerances,
            "counts_before": self.counts_before,
            "counts_after": self.counts_after,
            "volume_before": round(self.volume_before, 6),
            "volume_after": round(self.volume_after, 6),
            "removed_feature_count": len(self.removed_features),
            "removed_features": self.removed_features,
            "skipped_feature_count": len(self.skipped_features),
            "skipped_features": self.skipped_features,
            "warnings": self.warnings,
            "elapsed_seconds": round(self.elapsed_seconds, 4),
        }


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
        "units": "model native units (STEP/ANSYS typical: mm)",
        "counts": shape_counts(shape),
        "bbox": shape_bbox(shape, label="model").to_dict(),
        "bbox_diagonal": round(size.bbox_diagonal, 6),
        "surface_area": round(size.surface_area, 6),
        "volume": round(shape_volume(shape), 6),
        "solids": solid_entries,
        "faces": entries,
    }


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
    for ref in protected_faces:
        if not any(
            _geom_matches_geom(geom, ref.geom, center_tolerance) for geom in raw_after.geoms
        ):
            return False
    return True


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
                # Candidate features are small; using the face centroid keeps a
                # load patch at one end from protecting a whole longitudinal
                # fillet whose bounding box spans the complete part.
                if region_box.expanded(margin).distance_to_point(info.center) <= 1e-9:
                    return True
            elif isinstance(selector, SphereSelector):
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
    if change_pct > tolerances.max_volume_change_percent + 1e-9:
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
    if not _protected_faces_survive(result, solid_id, protected_faces, center_tolerance):
        return None, "去特征会连带破坏受保护面"
    return result, None


def _unify_same_domain(
    solid: TopoDS_Solid,
    *,
    baseline_volume: float,
    tolerances: ResolvedTolerances,
) -> tuple[TopoDS_Solid, str | None]:
    try:
        unifier = ShapeUpgrade_UnifySameDomain(solid, True, True, True)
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
        change_pct = abs(volume - baseline_volume) / baseline_volume * 100.0
        if not math.isfinite(volume) or change_pct > tolerances.max_volume_change_percent + 1e-9:
            return solid, "same-domain 合并引起体积变化超限，已跳过"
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
) -> tuple[list[int], list[int]] | None:
    """Find tiny coplanar side facets that must be removed with broken arcs.

    After neighbouring fillets are removed, OCC sometimes leaves two short
    convex arc fragments plus their tiny vertical side facets.  Defeaturing
    the arc alone is a no-op, but submitting the arc(s) together with the
    matched side facet(s) restores the clean sharp corner.  Only small planar
    faces perpendicular to the cylinder axis with the exact same axial span
    as the fragment qualify; large walls/top faces and protected faces never
    enter this auxiliary set.
    """
    if not group:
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
        max_aux_area = max(
            tolerances.tiny_face_area * 1.5,
            math.pi * geom.radius * geom.radius * 0.75,
        )
        for neighbor_pos in adjacency[index]:
            neighbor = infos[neighbor_pos]
            if neighbor.protected or neighbor.geom.surface_type != "plane":
                continue
            if neighbor.kind not in (None, "trim"):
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
) -> tuple[TopoDS_Solid, list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Optimize one solid.

    Returns ``(new_solid, removed_groups, skipped_groups, warnings)``.
    """
    baseline_volume = shape_volume(solid)
    baseline_bbox = shape_bbox(solid, label=f"solid {solid_id}")
    infos, adjacency = _analyze_current(
        solid, solid_id, config, rules, tolerances, face_refs, center_tolerance
    )
    candidate_indices = [i for i, info in enumerate(infos) if info.kind is not None and not info.protected]
    if not candidate_indices:
        result, warning = (_unify_same_domain(solid, baseline_volume=baseline_volume, tolerances=tolerances)
                           if config.unify_same_domain else (solid, None))
        return result, [], [], [warning] if warning else []

    removed: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    current = solid
    initial_groups = candidate_groups(infos, adjacency)

    # Fast path: try all candidates together.  Most clean models succeed here
    # and avoid repeated face analysis.
    batch_faces = [infos[i].face for i in candidate_indices]
    protected_now = [ProtectedFaceRef(solid_id, info.geom) for info in infos if info.protected]
    batch, _batch_reason = _attempt_defeature(
        solid,
        batch_faces,
        baseline_volume=baseline_volume,
        baseline_bbox=baseline_bbox,
        bbox_tolerance=bbox_tolerance,
        tolerances=tolerances,
        protected_faces=protected_now,
        solid_id=solid_id,
        center_tolerance=center_tolerance,
    )
    if batch is not None:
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
        if batch_complete:
            current = batch
            for group in initial_groups:
                summary = dict(initial_summaries[tuple(group)])
                summary["solid_id"] = solid_id
                removed.append(summary)
    if current is solid:
        # Controlled fallback: remove one connected feature group at a time,
        # skipping groups that fail geometric validity / volume / bbox checks.
        rejected: set[tuple[object, ...]] = set()
        max_iterations = max(64, len(infos) * 2 + len(initial_groups) * 2)
        for _ in range(max_iterations):
            current_infos, current_adjacency = _analyze_current(
                current, solid_id, config, rules, tolerances, face_refs, center_tolerance
            )
            groups = candidate_groups(current_infos, current_adjacency)
            pending: list[tuple[list[int], tuple[object, ...]]] = []
            for group in groups:
                sig = group_signature(current_infos, group)
                if sig not in rejected:
                    pending.append((group, sig))
            if not pending:
                break
            pending.sort(key=lambda item: _group_sort_key(current_infos, item[0]))
            group, sig = pending[0]
            summary = group_summary(current_infos, group)
            summary["solid_id"] = solid_id
            group_bbox_tolerance = (
                max(bbox_tolerance, tolerances.small_boss_height)
                if summary["kind"] == "boss"
                else bbox_tolerance
            )
            current_bbox = shape_bbox(current, label=f"solid {solid_id} current")
            protected_now = [
                ProtectedFaceRef(solid_id, info.geom) for info in current_infos if info.protected
            ]
            attempt, reason = _attempt_defeature(
                current,
                [current_infos[i].face for i in group],
                baseline_volume=baseline_volume,
                baseline_bbox=current_bbox,
                bbox_tolerance=group_bbox_tolerance,
                tolerances=tolerances,
                protected_faces=protected_now,
                solid_id=solid_id,
                center_tolerance=center_tolerance,
            )
            record_group = list(group)
            if attempt is None and summary["kind"] == "fillet":
                plan = _broken_fillet_healing_plan(
                    current_infos, current_adjacency, group, tolerances
                )
                if plan is not None:
                    healing_members, auxiliary = plan
                    healing_summary = group_summary(current_infos, healing_members)
                    healing_summary["solid_id"] = solid_id
                    healing_summary["healed_auxiliary_faces"] = len(auxiliary)
                    healing_attempt, _healing_reason = _attempt_defeature(
                        current,
                        [
                            current_infos[i].face
                            for i in (*healing_members, *auxiliary)
                        ],
                        baseline_volume=baseline_volume,
                        baseline_bbox=current_bbox,
                        bbox_tolerance=bbox_tolerance,
                        tolerances=tolerances,
                        protected_faces=protected_now,
                        solid_id=solid_id,
                        center_tolerance=center_tolerance,
                    )
                    if healing_attempt is not None:
                        attempt = healing_attempt
                        summary = healing_summary
                        record_group = healing_members
            if attempt is None:
                rejected.add(sig)
                skipped_summary = dict(summary)
                skipped_summary["reason"] = reason or "去特征失败"
                skipped.append(skipped_summary)
                continue
            raw_after = _analyze_raw_solid(attempt, solid_id, 1)
            if not _group_fully_removed(
                raw_after.geoms,
                [current_infos[i].geom for i in record_group],
                summary,
                center_tolerance,
            ):
                rejected.add(sig)
                skipped_summary = dict(summary)
                skipped_summary["reason"] = "去特征后目标特征仍存在（可能被合并或重分类）"
                skipped.append(skipped_summary)
                continue
            removed.append(summary)
            current = attempt

    warnings: list[str] = []
    if config.unify_same_domain:
        current, warning = _unify_same_domain(current, baseline_volume=baseline_volume, tolerances=tolerances)
        if warning:
            warnings.append(warning)
    if skipped:
        warnings.append(f"有 {len(skipped)} 个候选特征组未删除，原因见 skipped_features")
    return current, removed, skipped, warnings


def _rules_dict(rules: FeatureRules) -> dict[str, bool]:
    return {f.name: getattr(rules, f.name) for f in fields(rules)}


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
    if source.exists() and target.exists() and source.resolve() == target.resolve():
        raise ValueError("输出路径不能与输入模型相同；原模型必须保持不变")
    config = load_config(config_path, cli_mode=mode)
    rules, warnings = conservative_rules_for(config)

    shape = load_shape(source)
    solids = extract_solids(shape)
    size = model_size(shape)
    tolerances = resolve_tolerances(config.tolerances, size, config.mode)
    if any(sid > len(solids) for sid in config.protected_solids):
        raise ValueError(f"protected_solids 超出实体数量 {len(solids)}: {config.protected_solids}")

    counts_before = shape_counts(shape)
    volume_before = shape_volume(shape)

    raw_solids: list[_RawSolid] = []
    next_face_id = 1
    for solid_id, solid in enumerate(solids, start=1):
        raw = _analyze_raw_solid(solid, solid_id, next_face_id)
        raw_solids.append(raw)
        next_face_id += len(raw.geoms)
    face_refs = _build_face_refs(raw_solids, config)

    center_tolerance = max(1e-3, 0.003 * size.bbox_diagonal)
    # Fillets/holes/chamfers/trim must not move the outer envelope.  Only a
    # boss/pin removal may shrink it (by at most small_boss_height), so the
    # boss allowance is applied per boss group in optimize_solid, not globally.
    bbox_tolerance = max(1e-5, 0.002 * size.bbox_diagonal)

    if not config.protected_regions and config.mode != "structural":
        warnings.append("未提供 protected_regions：热关键区未被显式标记，建议标记 heat_source/cooling/airflow 等区域")

    output_solids: list[TopoDS_Solid] = []
    removed_features: list[dict[str, Any]] = []
    skipped_features: list[dict[str, Any]] = []
    for raw in raw_solids:
        if raw.solid_id in config.protected_solids:
            output_solids.append(raw.solid)
            continue
        optimized, removed, skipped, solid_warnings = optimize_solid(
            raw.solid,
            solid_id=raw.solid_id,
            config=config,
            rules=rules,
            tolerances=tolerances,
            face_refs=face_refs,
            center_tolerance=center_tolerance,
            bbox_tolerance=bbox_tolerance,
        )
        output_solids.append(optimized)
        removed_features.extend(removed)
        skipped_features.extend(skipped)
        warnings.extend(solid_warnings)

    optimized_shape = combine_solids(output_solids)
    export_step(optimized_shape, target)
    # Re-open the written file to catch a broken export before reporting success.
    verified = load_shape(target)
    counts_after = shape_counts(verified)
    volume_after = shape_volume(verified)
    if counts_after.get("solids") != counts_before.get("solids"):
        raise GeometryError(
            f"输出模型实体数量不一致：before={counts_before.get('solids')} after={counts_after.get('solids')}"
        )

    result = OptimizationResult(
        input_path=str(source),
        output_path=str(target),
        mode=config.mode,
        rules=_rules_dict(rules),
        tolerances=tolerances.to_dict(),
        counts_before=counts_before,
        counts_after=counts_after,
        volume_before=volume_before,
        volume_after=volume_after,
        removed_features=removed_features,
        skipped_features=skipped_features,
        warnings=warnings,
        elapsed_seconds=time.perf_counter() - started,
    )
    return result
