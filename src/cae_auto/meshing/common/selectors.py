"""Rule-based face selectors for mesh refinement (pure functions).

A selector is a small declarative rule evaluated against the geometry
inventory (``observed_inventory.json``) so users do not have to hand-pick
face ids. All sizes/coordinates are reported in millimetres; raw inventory
numbers are converted with :data:`cae_auto.meshing.common.geometry.RAW_LENGTH_UNITS_TO_MM`.

No I/O and no domain imports: only the standard library and sibling
``common`` helpers.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from .geometry import RAW_LENGTH_UNITS_TO_MM, validate_raw_length_unit

SELECTOR_RULES = (
    "cylinder_radius_le",
    "cylinder_radius_ge",
    "face_area_le",
    "centroid_axis_le",
    "centroid_axis_ge",
    "surface_type_contains",
)

_NUMERIC_RULES = frozenset(
    {
        "cylinder_radius_le",
        "cylinder_radius_ge",
        "face_area_le",
        "centroid_axis_le",
        "centroid_axis_ge",
    }
)
_CENTROID_RULES = frozenset({"centroid_axis_le", "centroid_axis_ge"})
_ALLOWED_KEYS = frozenset({"rule", "value", "size_mm", "behavior", "axis"})
_AXES = ("x", "y", "z")
_BEHAVIORS = ("soft", "hard")


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数，实际 {value!r}")
    return number


def _positive(value: Any, label: str) -> float:
    number = _finite_number(value, label)
    if number <= 0.0:
        raise ValueError(f"{label} 必须是有限正数，实际 {value!r}")
    return number


def _non_negative(value: Any, label: str) -> float:
    number = _finite_number(value, label)
    if number < 0.0:
        raise ValueError(f"{label} 必须是非负数，实际 {value!r}")
    return number


def _validate_inventory(inventory: Any) -> list[Mapping[str, Any]]:
    """Validate the inventory skeleton and return its bodies list.

    Only the structural skeleton is checked here; legacy inventories that
    lack ``surface_type`` / ``radius_raw`` on faces remain valid and are
    degraded by the callers instead of being rejected.
    """
    if not isinstance(inventory, Mapping):
        raise ValueError(f"inventory 必须是 mapping，实际 {type(inventory).__name__}")
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        raise ValueError("inventory 缺少非空 bodies 列表")
    validated: list[Mapping[str, Any]] = []
    for index, body in enumerate(bodies):
        if not isinstance(body, Mapping):
            raise ValueError(f"inventory.bodies[{index}] 必须是 mapping")
        vertices = body.get("vertices_raw")
        if not isinstance(vertices, list) or not vertices:
            raise ValueError(f"inventory.bodies[{index}].vertices_raw 必须是非空列表")
        for v_index, point in enumerate(vertices):
            if not isinstance(point, (list, tuple)) or len(point) != 3:
                raise ValueError(
                    f"inventory.bodies[{index}].vertices_raw[{v_index}] 必须是长度为 3 的坐标"
                )
            for axis, coord in enumerate(point):
                if isinstance(coord, bool) or not isinstance(coord, (int, float)):
                    raise ValueError(
                        f"inventory.bodies[{index}].vertices_raw[{v_index}][{axis}] 必须是数值"
                    )
                if not math.isfinite(float(coord)):
                    raise ValueError(
                        f"inventory.bodies[{index}].vertices_raw[{v_index}][{axis}] 必须是有限数"
                    )
        faces = body.get("faces")
        if faces is not None:
            if not isinstance(faces, list):
                raise ValueError(f"inventory.bodies[{index}].faces 必须是列表")
            for f_index, face in enumerate(faces):
                if not isinstance(face, Mapping):
                    raise ValueError(
                        f"inventory.bodies[{index}].faces[{f_index}] 必须是 mapping"
                    )
        validated.append(body)
    return validated


def _surface_type(face: Mapping[str, Any]) -> str | None:
    value = face.get("surface_type")
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _face_radius_raw(face: Mapping[str, Any]) -> float | None:
    value = face.get("radius_raw")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        return None
    return number


def _face_area_raw(face: Mapping[str, Any]) -> float | None:
    value = face.get("area_raw")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        return None
    return number


def _face_centroid_raw(face: Mapping[str, Any]) -> tuple[float, float, float] | None:
    value = face.get("centroid_raw")
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes))
        or len(value) != 3
    ):
        return None
    coords: list[float] = []
    for axis, coord in enumerate(value):
        if isinstance(coord, bool) or not isinstance(coord, (int, float)):
            return None
        number = float(coord)
        if not math.isfinite(number):
            return None
        coords.append(number)
    return (coords[0], coords[1], coords[2])


def validate_face_selectors(raw: Any) -> list[dict[str, Any]]:
    """Validate and normalize raw selector definitions.

    ``None`` means "no selectors" and returns an empty list. Unknown keys,
    unknown rules, wrong value types and invalid optional fields all raise
    ``ValueError`` instead of being silently ignored.
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"selectors 必须是列表，实际 {type(raw).__name__}")
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        label = f"selectors[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{label} 必须是 mapping，实际 {type(item).__name__}")
        unknown = sorted(str(key) for key in item.keys() if key not in _ALLOWED_KEYS)
        if unknown:
            raise ValueError(f"{label} 含未知键: {unknown}")
        rule = item.get("rule")
        if not isinstance(rule, str) or rule not in SELECTOR_RULES:
            raise ValueError(f"{label}.rule 必须是 {list(SELECTOR_RULES)} 之一，实际 {rule!r}")
        if "value" not in item or item["value"] is None:
            raise ValueError(f"{label}.value 必填")
        raw_value = item["value"]
        if rule in _NUMERIC_RULES:
            value: Any = _non_negative(raw_value, f"{label}.value")
        else:
            if not isinstance(raw_value, str) or not raw_value.strip():
                raise ValueError(f"{label}.value 必须是非空字符串，实际 {raw_value!r}")
            value = raw_value.strip()
        entry: dict[str, Any] = {"rule": rule, "value": value}
        if "size_mm" in item and item["size_mm"] is not None:
            entry["size_mm"] = _positive(item["size_mm"], f"{label}.size_mm")
        behavior = item.get("behavior", "soft")
        if behavior is None:
            behavior = "soft"
        if not isinstance(behavior, str) or behavior.strip().lower() not in _BEHAVIORS:
            raise ValueError(f"{label}.behavior 必须是 soft 或 hard，实际 {behavior!r}")
        entry["behavior"] = behavior.strip().lower()
        axis = item.get("axis")
        if rule in _CENTROID_RULES:
            if not isinstance(axis, str) or axis.strip().lower() not in _AXES:
                raise ValueError(
                    f"{label}.axis 对 {rule} 必填且必须是 x/y/z，实际 {axis!r}"
                )
            entry["axis"] = axis.strip().lower()
        elif axis is not None:
            if not isinstance(axis, str) or axis.strip().lower() not in _AXES:
                raise ValueError(f"{label}.axis 必须是 x/y/z，实际 {axis!r}")
            entry["axis"] = axis.strip().lower()
        normalized.append(entry)
    return normalized


def _match_face(
    rule: Mapping[str, Any], face: Mapping[str, Any], factor: float
) -> tuple[bool | None, str | None]:
    """Evaluate one rule against one face.

    Returns ``(matched, missing_field)``: ``matched is None`` means the face
    lacks the field required by the rule and was skipped.
    """
    name = rule["rule"]
    value = rule["value"]
    if name in ("cylinder_radius_le", "cylinder_radius_ge"):
        surface_type = _surface_type(face)
        if surface_type is None:
            return None, "surface_type"
        if "cylinder" not in surface_type.lower():
            return False, None
        radius_raw = _face_radius_raw(face)
        if radius_raw is None:
            return None, "radius_raw"
        radius_mm = radius_raw * factor
        if name.endswith("_le"):
            return radius_mm <= value, None
        return radius_mm >= value, None
    if name == "face_area_le":
        area_raw = _face_area_raw(face)
        if area_raw is None:
            return None, "area_raw"
        return area_raw * factor * factor <= value, None
    if name in _CENTROID_RULES:
        centroid = _face_centroid_raw(face)
        if centroid is None:
            return None, "centroid_raw"
        axis_index = _AXES.index(rule["axis"])
        coord_mm = centroid[axis_index] * factor
        if name.endswith("_le"):
            return coord_mm <= value, None
        return coord_mm >= value, None
    if name == "surface_type_contains":
        surface_type = _surface_type(face)
        if surface_type is None:
            return None, "surface_type"
        return value.lower() in surface_type.lower(), None
    raise ValueError(f"未知规则: {name!r}")  # pragma: no cover - validated earlier


def resolve_face_selectors(
    inventory: Mapping[str, Any],
    selectors: Any,
    *,
    raw_length_unit: str = "mm",
) -> dict[str, Any]:
    """Resolve selector rules against an inventory, returning matched face ids."""
    unit = validate_raw_length_unit(raw_length_unit)
    factor = RAW_LENGTH_UNITS_TO_MM[unit]
    bodies = _validate_inventory(inventory)
    normalized = validate_face_selectors(selectors)

    faces_seen = 0
    feature_ok = True
    for body in bodies:
        for face in body.get("faces") or []:
            faces_seen += 1
            if _surface_type(face) is None:
                feature_ok = False
    geometry_features_available = faces_seen > 0 and feature_ok

    notes: list[str] = []
    if not geometry_features_available:
        notes.append(
            "inventory 缺少 surface_type 或部分面缺失该字段，几何特征类规则降级/跳过（旧版盘点）"
        )

    rule_results: list[dict[str, Any]] = []
    all_matched: set[int] = set()
    total_skipped_no_valid_id = 0
    for index, rule in enumerate(normalized):
        name = rule["rule"]
        matched: set[int] = set()
        missing_counts: dict[str, int] = {}
        skipped_no_valid_id = 0
        for body in bodies:
            for face in body.get("faces") or []:
                face_id = face.get("id")
                if isinstance(face_id, bool) or not isinstance(face_id, int):
                    skipped_no_valid_id += 1
                    missing_counts["id"] = missing_counts.get("id", 0) + 1
                    continue
                is_match, missing = _match_face(rule, face, factor)
                if missing is not None:
                    missing_counts[missing] = missing_counts.get(missing, 0) + 1
                    continue
                if is_match:
                    matched.add(face_id)
        total_skipped_no_valid_id += skipped_no_valid_id
        error: str | None = None
        if missing_counts:
            detail = ", ".join(
                f"{field}×{count}" for field, count in sorted(missing_counts.items())
            )
            error = f"跳过缺少有效字段的面: {detail}"
            notes.append(f"selectors[{index}] ({name}) {error}")
            if any(field in ("surface_type", "radius_raw") for field in missing_counts):
                geometry_features_available = False
        sorted_matched = sorted(matched)
        rule_results.append(
            {
                "index": index,
                "rule": name,
                "matched_face_ids": sorted_matched,
                "error": error,
                "skipped_no_valid_id": skipped_no_valid_id,
            }
        )
        all_matched.update(sorted_matched)

    return {
        "rules": rule_results,
        "matched_face_ids": sorted(all_matched),
        "geometry_features_available": geometry_features_available,
        "skipped_no_valid_id": total_skipped_no_valid_id,
        "notes": notes,
    }
