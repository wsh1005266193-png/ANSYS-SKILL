"""Auto local-refinement suggestions derived from a geometry inventory.

Pure functions: consumes the inventory mapping (raw numbers in
``raw_length_unit``) plus a base global size in millimetres, and returns
suggested body/face sizing controls. No I/O, no ANSYS calls, no domain
imports.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from .geometry import RAW_LENGTH_UNITS_TO_MM, validate_raw_length_unit
from .selectors import (
    _validate_inventory,
    _surface_type,
    _face_radius_raw,
    _face_area_raw,
)

THIN_BODY_BBOX_RATIO = 0.20
THIN_BODY_VOLUME_RATIO = 0.10
THIN_BODY_LAYERS = 3.0

DEFAULT_CYLINDER_CIRCUMFERENCE_DIVISIONS = 12.0
DEFAULT_FILLET_ARC_DIVISIONS = 3.0
MAX_CYLINDER_FACE_SUGGESTIONS = 50

SMALL_FACE_DEFEATURE_RATIO = 0.10
SMALL_FACE_SKIP_RATIO = 0.50
FILLET_MIN_SIZE_MM = 0.05

_DOMAINS = ("structural", "thermal_solid")


def _positive(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{label} 必须是有限正数，实际 {value!r}")
    return number


def _policy_positive(policy: Mapping[str, Any], key: str, default: float) -> float:
    if key not in policy or policy[key] is None:
        return default
    value = policy[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"policy.{key} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"policy.{key} 必须是有限正数，实际 {value!r}")
    return number


def _body_metrics(
    body: Mapping[str, Any], factor: float
) -> tuple[float, float, float, float | None, float | None]:
    """Return (t_box_mm, l_body_mm, mid_extent_mm, t_vol_mm, volume_mm3)."""
    vertices = body["vertices_raw"]
    bmin = [math.inf, math.inf, math.inf]
    bmax = [-math.inf, -math.inf, -math.inf]
    for point in vertices:
        for axis in range(3):
            value = float(point[axis])
            bmin[axis] = min(bmin[axis], value)
            bmax[axis] = max(bmax[axis], value)
    extents = [(bmax[axis] - bmin[axis]) * factor for axis in range(3)]
    positive = sorted(extent for extent in extents if extent > 1e-12)
    if not positive:
        raise ValueError("body 包围盒退化，无法计算尺寸建议")
    t_box = positive[0]
    l_body = positive[-1]
    mid_extent = positive[1] if len(positive) > 1 else positive[0]

    raw_volume = body.get("volume_raw")
    volume_mm3: float | None = None
    if (
        isinstance(raw_volume, (int, float))
        and not isinstance(raw_volume, bool)
        and math.isfinite(float(raw_volume))
        and float(raw_volume) > 0.0
    ):
        volume_mm3 = float(raw_volume) * factor ** 3

    area_mm2: float | None = None
    faces = body.get("faces")
    if isinstance(faces, list) and faces:
        area_sum = 0.0
        area_ok = True
        for face in faces:
            if not isinstance(face, Mapping):
                area_ok = False
                break
            raw_area = face.get("area_raw")
            if (
                isinstance(raw_area, (int, float))
                and not isinstance(raw_area, bool)
                and math.isfinite(float(raw_area))
                and float(raw_area) >= 0.0
            ):
                area_sum += float(raw_area)
            else:
                area_ok = False
                break
        if area_ok and area_sum > 0.0:
            area_mm2 = area_sum * factor ** 2

    t_vol: float | None = None
    if volume_mm3 is not None and area_mm2 is not None and area_mm2 > 0.0:
        t_vol = 2.0 * volume_mm3 / area_mm2
    return t_box, l_body, mid_extent, t_vol, volume_mm3


def suggest_refinements(
    inventory: Mapping[str, Any],
    *,
    base_global_mm: float,
    raw_length_unit: str = "mm",
    domain: str = "structural",
    policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Suggest local body/face refinements for the given inventory.

    Rules (all pure, deterministic):
      1. thin bodies (bbox / 2V/A gate) -> body sizing at ``t_body / 3``;
      2. cylindrical faces -> face sizing ``2*pi*R / n_circ``;
      3. torus faces (fillets) -> face sizing ``2*R*sin(pi/(2*n_arc))``;
      4. small faces two-tier gate -> skip refinement (defeature candidate).
    """
    base = _positive(base_global_mm, "base_global_mm")
    if domain not in _DOMAINS:
        raise ValueError(f"domain 必须是 {list(_DOMAINS)} 之一，实际 {domain!r}")
    unit = validate_raw_length_unit(raw_length_unit)
    factor = RAW_LENGTH_UNITS_TO_MM[unit]
    if policy is None:
        policy_map: Mapping[str, Any] = {}
    elif isinstance(policy, Mapping):
        policy_map = policy
    else:
        raise ValueError(f"policy 必须是 mapping 或 None，实际 {type(policy).__name__}")
    n_circ = _policy_positive(
        policy_map,
        "cylinder_circumference_divisions",
        DEFAULT_CYLINDER_CIRCUMFERENCE_DIVISIONS,
    )
    n_arc = _policy_positive(
        policy_map, "fillet_arc_divisions", DEFAULT_FILLET_ARC_DIVISIONS
    )

    bodies = _validate_inventory(inventory)

    faces_seen = 0
    feature_ok = True
    for body in bodies:
        for face in body.get("faces") or []:
            faces_seen += 1
            if _surface_type(face) is None:
                feature_ok = False
    geometry_features_available = faces_seen > 0 and feature_ok

    suggestions: list[dict[str, Any]] = []
    notes: list[str] = []
    skipped_small_faces: list[dict[str, Any]] = []

    cylinder_emitted = 0
    cylinder_total_hits = 0
    missing_radius_faces = 0

    for body_index, body in enumerate(bodies):
        t_box, l_body, mid_extent, t_vol, _volume_mm3 = _body_metrics(body, factor)

        thin_by_box = (t_box / mid_extent) <= THIN_BODY_BBOX_RATIO
        thin_by_vol = t_vol is not None and (t_vol / mid_extent) <= THIN_BODY_VOLUME_RATIO
        thin_flag = thin_by_box or thin_by_vol
        if thin_flag:
            t_body = min(t_box, t_vol) if t_vol is not None else t_box
            h_thin = min(base, t_body / THIN_BODY_LAYERS)
            t_vol_text = f"{t_vol:.4g}" if t_vol is not None else "n/a"
            if h_thin < base * 0.999:
                reason = (
                    f"薄体：t_box={t_box:.4g} mm, t_vol={t_vol_text} mm, "
                    f"t_body={t_body:.4g} mm, mid_extent={mid_extent:.4g} mm, "
                    f"L={l_body:.4g} mm; h=min(base_global={base:.4g}, t_body/3)={h_thin:.4g} mm"
                )
                suggestions.append(
                    {
                        "target": "body",
                        "body_indices": [body_index],
                        "size_mm": h_thin,
                        "behavior": "soft",
                        "rule": "thin_body",
                        "reason": reason,
                        "confidence": "high",
                        "level": "medium",
                    }
                )
            else:
                notes.append(
                    f"body {body_index} 判定为薄体但 t_body/3={h_thin:.4g} mm 不小于 base_global={base:.4g} mm，无需 body sizing"
                )

        for face in body.get("faces") or []:
            face_id = face.get("id")
            valid_face_id = isinstance(face_id, int) and not isinstance(face_id, bool)

            area_raw = _face_area_raw(face)
            area_mm2 = area_raw * factor ** 2 if area_raw is not None else None
            small_skip = False
            if area_mm2 is not None and area_mm2 > 0.0:
                d_eq = 2.0 * math.sqrt(area_mm2 / math.pi)
                if d_eq < SMALL_FACE_DEFEATURE_RATIO * base:
                    if valid_face_id:
                        skipped_small_faces.append(
                            {
                                "face_id": face_id,
                                "body_index": body_index,
                                "rule": "defeature_candidate",
                                "d_eq_mm": d_eq,
                                "area_mm2": area_mm2,
                                "reason": (
                                    f"等效直径 d_eq={d_eq:.4g} mm < 0.1*base_global={SMALL_FACE_DEFEATURE_RATIO * base:.4g} mm，"
                                    "不生成局部 sizing（defeature 候选）"
                                ),
                            }
                        )
                    else:
                        notes.append(
                            f"body {body_index} 存在缺少有效 id 的小面（d_eq={d_eq:.4g} mm），未记录 defeature 候选"
                        )
                    small_skip = True
                elif d_eq < SMALL_FACE_SKIP_RATIO * base:
                    notes.append(
                        f"skip_small_face_sizing: face {face_id} (body {body_index}) "
                        f"d_eq={d_eq:.4g} mm 在 [0.1h, 0.5h) 区间，跳过局部加密"
                    )
                    small_skip = True
            if small_skip:
                continue

            surface_type = _surface_type(face)
            if surface_type is None:
                continue
            surface_lower = surface_type.lower()

            if "cylinder" in surface_lower:
                radius_raw = _face_radius_raw(face)
                if radius_raw is None:
                    missing_radius_faces += 1
                    notes.append(
                        f"face {face_id} (body {body_index}) 为圆柱面但缺少有效 radius_raw，跳过"
                    )
                    continue
                if not valid_face_id:
                    notes.append(f"body {body_index} 存在缺少有效 id 的圆柱面，跳过")
                    continue
                radius_mm = radius_raw * factor
                h_cyl = min(base, 2.0 * math.pi * radius_mm / n_circ)
                if h_cyl < FILLET_MIN_SIZE_MM:
                    skipped_small_faces.append(
                        {
                            "face_id": face_id,
                            "body_index": body_index,
                            "rule": "defeature_candidate",
                            "size_mm": h_cyl,
                            "reason": (
                                f"圆柱面 R={radius_mm:.4g} mm 建议尺寸 {h_cyl:.4g} mm "
                                f"< {FILLET_MIN_SIZE_MM} mm，跳过并列为 defeature 候选"
                            ),
                        }
                    )
                    notes.append(
                        f"face {face_id} (body {body_index}) 圆柱面尺寸 {h_cyl:.4g} mm 过小，已列入 skipped_small_faces"
                    )
                    continue
                cylinder_total_hits += 1
                if cylinder_emitted >= MAX_CYLINDER_FACE_SUGGESTIONS:
                    continue
                cylinder_emitted += 1
                suggestions.append(
                    {
                        "target": "face",
                        "face_ids": [face_id],
                        "size_mm": h_cyl,
                        "behavior": "soft",
                        "rule": "cylinder_face",
                        "reason": (
                            f"圆柱面 R={radius_mm:.4g} mm, n_circ={n_circ:g}; "
                            f"h=min(base_global={base:.4g}, 2*pi*R/n_circ)={h_cyl:.4g} mm"
                        ),
                        "confidence": "high",
                        "level": "medium",
                    }
                )
            elif "torus" in surface_lower:
                radius_raw = _face_radius_raw(face)
                if radius_raw is None:
                    missing_radius_faces += 1
                    notes.append(
                        f"face {face_id} (body {body_index}) 为圆角/环面但缺少有效 radius_raw，跳过"
                    )
                    continue
                if not valid_face_id:
                    notes.append(f"body {body_index} 存在缺少有效 id 的圆角面，跳过")
                    continue
                radius_mm = radius_raw * factor
                h_fillet = min(
                    base, 2.0 * radius_mm * math.sin(math.pi / (2.0 * n_arc))
                )
                if h_fillet < FILLET_MIN_SIZE_MM:
                    skipped_small_faces.append(
                        {
                            "face_id": face_id,
                            "body_index": body_index,
                            "rule": "defeature_candidate",
                            "size_mm": h_fillet,
                            "reason": (
                                f"圆角 R={radius_mm:.4g} mm 建议尺寸 {h_fillet:.4g} mm "
                                f"< {FILLET_MIN_SIZE_MM} mm，跳过并列为 defeature 候选"
                            ),
                        }
                    )
                    notes.append(
                        f"face {face_id} (body {body_index}) 圆角尺寸 {h_fillet:.4g} mm 过小，已列入 skipped_small_faces"
                    )
                    continue
                suggestions.append(
                    {
                        "target": "face",
                        "face_ids": [face_id],
                        "size_mm": h_fillet,
                        "behavior": "soft",
                        "rule": "fillet",
                        "reason": (
                            f"圆角/环面 R={radius_mm:.4g} mm, n_arc={n_arc:g}; "
                            f"h=min(base_global={base:.4g}, 2*R*sin(pi/(2*n_arc)))={h_fillet:.4g} mm"
                        ),
                        "confidence": "medium",
                        "level": "medium",
                    }
                )

    if cylinder_total_hits > MAX_CYLINDER_FACE_SUGGESTIONS:
        notes.append(
            f"圆柱面规则命中 {cylinder_total_hits} 条，超过上限 {MAX_CYLINDER_FACE_SUGGESTIONS}，"
            f"已截断 {cylinder_total_hits - MAX_CYLINDER_FACE_SUGGESTIONS} 条"
        )
    if missing_radius_faces:
        geometry_features_available = False
    if not geometry_features_available:
        notes.append(
            "inventory 缺少 surface_type 或部分面缺失有效几何特征字段，圆柱/圆角规则降级或不可用；仅薄体规则生效"
        )
    notes.append(
        "inventory 无法识别保护面（接触面/热源面/载荷或约束面），自动规则不排除任何面；如需保护请在 spec 中显式指定"
    )

    return {
        "suggestions": suggestions,
        "geometry_features_available": geometry_features_available,
        "notes": notes,
        "skipped_small_faces": skipped_small_faces,
    }
