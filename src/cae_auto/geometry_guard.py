"""Two-stage geometry simplification guards (B-03 §8.2).

Stage 1 (no case): optimizer candidates are only proposals; without protected
regions the verdict is ``needs_review`` and never "safe".
Stage 2 (after case binding): derive protected regions from selection rules
(support/load/contact/thermal/excitation/topology), check the optimizer's
removed-feature list against them, and fail closed on intersection.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence


def _inventory_faces(inventory: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    faces: dict[int, Mapping[str, Any]] = {}
    bodies = inventory.get("bodies") if isinstance(inventory, Mapping) else None
    if not isinstance(bodies, list):
        return faces
    for body in bodies:
        if not isinstance(body, Mapping):
            continue
        raw_faces = body.get("faces")
        if not isinstance(raw_faces, list):
            continue
        for face in raw_faces:
            if not isinstance(face, Mapping):
                continue
            face_id = face.get("id")
            if isinstance(face_id, int) and not isinstance(face_id, bool):
                faces[face_id] = face
    return faces


def _group_face_signature(
    inventory: Mapping[str, Any], face_ids: Sequence[int]
) -> dict[str, Any]:
    faces = _inventory_faces(inventory)
    ids = sorted({int(item) for item in face_ids if isinstance(item, int) and not isinstance(item, bool) and item > 0})
    area_sum = 0.0
    centroid_sum = [0.0, 0.0, 0.0]
    for face_id in ids:
        face = faces.get(face_id)
        if face is None:
            continue
        area = face.get("area_raw")
        if isinstance(area, (int, float)) and not isinstance(area, bool):
            area_sum += float(area)
        centroid = face.get("centroid_raw")
        if isinstance(centroid, (list, tuple)) and len(centroid) == 3:
            for axis in range(3):
                if isinstance(centroid[axis], (int, float)) and not isinstance(
                    centroid[axis], bool
                ):
                    centroid_sum[axis] += float(centroid[axis])
    return {
        "face_ids": ids,
        "face_count": len(ids),
        "area_sum_raw": round(area_sum, 6),
        "centroid_mean_raw": [
            round(value / len(ids), 6) if ids else None for value in centroid_sum
        ],
    }


def _iter_protection_selectors(case: Any) -> list[tuple[str, str, str]]:
    """Return (usage, selector, kind_hint) pairs from a CaseSpec-like object."""
    selected: list[tuple[str, str, str]] = []

    def add(selector: Any, usage: str) -> None:
        if isinstance(selector, str) and selector.strip():
            selected.append((usage, selector.strip(), ""))

    for support in getattr(case, "supports", None) or []:
        add(getattr(support, "target", None), "supports")
    for load in getattr(case, "loads", None) or []:
        add(getattr(load, "target", None), "loads")
    thermal = getattr(case, "thermal", None)
    if thermal is not None:
        for source in getattr(thermal, "sources", None) or []:
            add(getattr(source, "target", None), "thermal_sources")
        for item in getattr(thermal, "convection_targets", None) or []:
            add(item, "thermal_convection")
    harmonic = getattr(case, "harmonic_response", None)
    if harmonic is not None:
        add(getattr(getattr(harmonic, "excitation", None), "target", None), "harmonic_excitation")
    transient = getattr(case, "transient_structural", None)
    if transient is not None:
        add(getattr(getattr(transient, "excitation", None), "target", None), "transient_excitation")
    topology = getattr(case, "topology_optimization", None)
    if topology is not None:
        add(getattr(topology, "design_region", None), "topology_design_region")
        for item in getattr(topology, "exclude_regions", None) or []:
            add(item, "topology_exclude_region")
    for material in getattr(case, "materials", None) or []:
        add(getattr(material, "target", None), "materials")
    for bolt in getattr(case, "bolts", None) or []:
        add(getattr(bolt, "reference_body", None), "bolt_reference_body")
        add(getattr(bolt, "mobile_body", None), "bolt_mobile_body")
        for face_id in getattr(bolt, "reference_face_ids", None) or []:
            selected.append(("bolt_reference_face", f"face_ids:{face_id}", ""))
        for face_id in getattr(bolt, "mobile_face_ids", None) or []:
            selected.append(("bolt_mobile_face", f"face_ids:{face_id}", ""))
    return selected


def derive_protected_regions(case: Any, inventory: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve case selection rules into protected face/body regions."""
    from cae_auto.planning.static_resolver import (
        resolve_body_selector,
        resolve_face_selector,
    )

    protected_face_ids: set[int] = set()
    protected_body_ids: set[int] = set()
    regions: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for usage, selector, _hint in _iter_protection_selectors(case):
        if selector.startswith("face_ids:"):
            try:
                face_id = int(selector.split(":", 1)[1])
            except ValueError:
                unresolved.append({"usage": usage, "selector": selector, "reason": "bad_face_id"})
                continue
            protected_face_ids.add(face_id)
            regions.append({"usage": usage, "kind": "face", "selector": selector, "face_ids": [face_id]})
            continue
        try:
            if selector.startswith("body:"):
                ids, _audit = resolve_body_selector(case, selector, inventory)
                protected_body_ids.update(int(item) for item in ids)
                regions.append(
                    {"usage": usage, "kind": "body", "selector": selector, "body_ids": [int(item) for item in ids]}
                )
            elif selector.startswith("face:"):
                ids, _audit = resolve_face_selector(case, selector, inventory)
                face_ids = sorted({int(item) for item in ids})
                protected_face_ids.update(face_ids)
                regions.append(
                    {
                        "usage": usage,
                        "kind": "face",
                        "selector": selector,
                        "face_ids": face_ids,
                        "signature": _group_face_signature(inventory, face_ids),
                    }
                )
            else:
                unresolved.append(
                    {"usage": usage, "selector": selector, "reason": "unsupported_selector_prefix"}
                )
        except Exception as exc:
            unresolved.append(
                {
                    "usage": usage,
                    "selector": selector,
                    "reason": f"{type(exc).__name__}: {exc}",
                }
            )
    return {
        "protected_face_ids": sorted(protected_face_ids),
        "protected_body_ids": sorted(protected_body_ids),
        "regions": regions,
        "unresolved": unresolved,
    }


def _distance(a: Sequence[float], b: Sequence[float]) -> float:
    return math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b)))


def check_removed_features_against_protection(
    removed_features: Sequence[Mapping[str, Any]],
    protected: Mapping[str, Any],
    inventory: Mapping[str, Any],
    *,
    explicit_protected_regions: bool = False,
) -> dict[str, Any]:
    """Stage-2 check: proposal deletions must not intersect protected regions."""
    protected_face_ids = {
        int(item) for item in (protected.get("protected_face_ids") or [])
        if isinstance(item, int) and not isinstance(item, bool)
    }
    unresolved = list(protected.get("unresolved") or [])
    removed = [item for item in removed_features if isinstance(item, Mapping)]
    faces = _inventory_faces(inventory)
    protected_points: list[tuple[int, Sequence[float]]] = []
    for face_id in protected_face_ids:
        face = faces.get(face_id)
        if isinstance(face, Mapping):
            centroid = face.get("centroid_raw")
            if (
                isinstance(centroid, (list, tuple))
                and len(centroid) == 3
                and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in centroid)
            ):
                protected_points.append((face_id, [float(x) for x in centroid]))

    protection_source = (
        "explicit_config"
        if explicit_protected_regions
        else ("derived_from_case" if protected_face_ids or protected.get("protected_body_ids") else "none")
    )
    violations: list[dict[str, Any]] = []
    for index, item in enumerate(removed):
        raw_face_ids = item.get("face_ids")
        item_face_ids = set()
        if isinstance(raw_face_ids, list):
            for value in raw_face_ids:
                if isinstance(value, int) and not isinstance(value, bool):
                    item_face_ids.add(value)
        direct_overlap = sorted(item_face_ids & protected_face_ids)
        center = item.get("center")
        center_ok = (
            isinstance(center, (list, tuple))
            and len(center) == 3
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in center)
        )
        max_radius = item.get("max_radius")
        radius = (
            float(max_radius)
            if isinstance(max_radius, (int, float)) and not isinstance(max_radius, bool) and float(max_radius) >= 0
            else 0.0
        )
        near_faces: list[int] = []
        if center_ok:
            for face_id, centroid in protected_points:
                if _distance(center, centroid) <= radius + 1e-9:
                    near_faces.append(face_id)
        if direct_overlap or near_faces:
            violations.append(
                {
                    "removed_index": index,
                    "kind": item.get("kind"),
                    "solid_id": item.get("solid_id"),
                    "center": list(center) if center_ok else None,
                    "face_ids": sorted(item_face_ids),
                    "overlap_face_ids": direct_overlap,
                    "near_face_ids": sorted(set(near_faces)),
                    "reason": "protected_region_intersection",
                }
            )
    if unresolved:
        status = "needs_review"
        message = (
            "存在无法解析的保护区选择器，不能声称几何简化安全: "
            + "; ".join(str(entry.get("selector")) for entry in unresolved[:6])
        )
    elif protection_source == "none":
        status = "needs_review"
        message = "未指定或无法推导保护区：只能输出候选清单，不能声称安全"
    elif violations:
        status = "blocked"
        message = f"候选删除特征与保护区相交（{len(violations)} 项），需人工确认或使用保守模型"
    else:
        status = "pass"
        message = "候选删除特征未与保护区相交"
    return {
        "status": status,
        "protection_source": protection_source,
        "protected_face_ids": sorted(protected_face_ids),
        "protected_body_ids": list(protected.get("protected_body_ids") or []),
        "removed_count": len(removed),
        "violations": violations,
        "unresolved": unresolved,
        "message": message,
    }


def evaluate_study_geometry_review(
    study_dir: str | Path, *, case: Any, inventory: Mapping[str, Any]
) -> dict[str, Any] | None:
    """If the study recorded a geometry optimization, run the stage-2 guard."""
    directory = Path(study_dir).expanduser().resolve()
    study_path = directory / "study.json"
    if not study_path.is_file():
        return None
    try:
        study = json.loads(study_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    gate = study.get("geometry_gate") if isinstance(study, Mapping) else None
    if not isinstance(gate, Mapping):
        return None
    opt_record = gate.get("optimization_result")
    if not isinstance(opt_record, Mapping):
        return None
    rel_path = opt_record.get("path")
    if not isinstance(rel_path, str) or not rel_path.strip():
        return None
    opt_path = (directory / rel_path).resolve()
    if not opt_path.is_file():
        return {
            "status": "needs_review",
            "protection_source": "none",
            "violations": [],
            "unresolved": [],
            "message": f"找不到几何优化结果文件: {opt_path}",
        }
    try:
        payload = json.loads(opt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {
            "status": "needs_review",
            "protection_source": "none",
            "violations": [],
            "unresolved": [],
            "message": f"几何优化结果无法解析: {exc}",
        }
    summary = payload.get("summary") if isinstance(payload, Mapping) else None
    removed = summary.get("removed_features") if isinstance(summary, Mapping) else []
    if not isinstance(removed, list) or not removed:
        return None
    protected = derive_protected_regions(case, inventory)
    # explicit_protected_regions if user config supplied regions
    config_snapshot = gate.get("config_snapshot")
    explicit = False
    if isinstance(config_snapshot, Mapping) and gate.get("decision") == "optimize":
        # config snapshot content is not embedded; treat rule-derived case
        # protection as authoritative after case binding.
        explicit = False
    result = check_removed_features_against_protection(
        removed, protected, inventory, explicit_protected_regions=explicit
    )
    result["removed_features"] = [
        {
            "kind": item.get("kind"),
            "solid_id": item.get("solid_id"),
            "face_ids": item.get("face_ids"),
        }
        for item in removed
        if isinstance(item, Mapping)
    ]
    return result


__all__ = [
    "derive_protected_regions",
    "check_removed_features_against_protection",
    "evaluate_study_geometry_review",
]
