"""v2 sizing helpers (pure functions; opt-in via ``size_strategy: auto_v2``).

The legacy formula in :mod:`cae_auto.meshing.common.sizing` stays the default.
These helpers implement the multi-source v2 candidate from the meshing
research: per-body thickness (with a thin-body gate for ``2V/A``), node-budget
back-calculation and per-level curvature angles. No I/O and no domain imports.

Experimental/not wired yet (P2-4): ``curvature_chord_mm``, ``sagitta_mm``,
``normal_angle_deg_for_sagitta``, ``curvature_angle_for_level`` and
``estimate_nodes`` are primitive helpers currently exercised by tests only;
the planner never passes ``h_physics`` and uses fixed ``curvature_angle_deg``.
They stay available for future opt-in wiring without changing default output.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from .sizing import validate_level

CURVATURE_ANGLES_BY_LEVEL_DEG = {"coarse": 45.0, "medium": 30.0, "fine": 20.0}

# Large-mesh asymptotic node coefficients N ~ c_e * V / h^3.
NODE_COEFFICIENT_BY_ELEMENT = {
    "hex8": 1.2,
    "hex20": 4.0,
    "tet4": 1.41,
    "tet10": 11.3,
    "program_controlled": 11.3,
}


def _positive(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{label} 必须是有限正数，实际 {value!r}")
    return number


def curvature_chord_mm(radius_mm: float, angle_deg: float) -> float:
    """Chord length of a circular arc with radius R and central angle theta."""
    radius = _positive(radius_mm, "radius_mm")
    angle = _positive(angle_deg, "angle_deg")
    if angle >= 360.0:
        raise ValueError(f"angle_deg 必须 < 360，实际 {angle}")
    return 2.0 * radius * math.sin(math.radians(angle) / 2.0)


def sagitta_mm(radius_mm: float, angle_deg: float) -> float:
    """Maximum distance between an arc and its chord."""
    radius = _positive(radius_mm, "radius_mm")
    angle = _positive(angle_deg, "angle_deg")
    if angle >= 360.0:
        raise ValueError(f"angle_deg 必须 < 360，实际 {angle}")
    return radius * (1.0 - math.cos(math.radians(angle) / 2.0))


def normal_angle_deg_for_sagitta(radius_mm: float, sagitta: float) -> float:
    """Equivalent CurvatureNormalAngle (deg) giving a sagitta delta on radius R."""
    radius = _positive(radius_mm, "radius_mm")
    delta = _positive(sagitta, "sagitta")
    if delta >= 2.0 * radius:
        raise ValueError("sagitta 必须小于 2*radius")
    ratio = max(-1.0, min(1.0, 1.0 - delta / radius))
    return math.degrees(2.0 * math.acos(ratio))


def curvature_angle_for_level(
    level: str,
    *,
    coarse: float = CURVATURE_ANGLES_BY_LEVEL_DEG["coarse"],
    medium: float = CURVATURE_ANGLES_BY_LEVEL_DEG["medium"],
    fine: float = CURVATURE_ANGLES_BY_LEVEL_DEG["fine"],
) -> float:
    """Per-level CurvatureNormalAngle suggestion (coarse 45 / medium 30 / fine 20 deg)."""
    validate_level(level)
    values = {"coarse": coarse, "medium": medium, "fine": fine}
    value = _positive(values[level], f"curvature angle for {level}")
    if value >= 180.0:
        raise ValueError(f"曲率角必须 < 180，实际 {value}")
    return float(value)


def estimate_nodes(
    volume_mm3: float,
    h_mm: float,
    *,
    c_e: float = NODE_COEFFICIENT_BY_ELEMENT["program_controlled"],
    boundary_extra_factor: float = 1.3,
) -> float:
    """Estimate node count: N ~ boundary_extra_factor * c_e * V / h^3."""
    volume = _positive(volume_mm3, "volume_mm3")
    h = _positive(h_mm, "h_mm")
    coef = _positive(c_e, "c_e")
    extra = _positive(boundary_extra_factor, "boundary_extra_factor")
    return extra * coef * volume / (h ** 3)


def budget_size_mm(
    volume_mm3: float,
    node_budget: int,
    *,
    c_e: float = NODE_COEFFICIENT_BY_ELEMENT["program_controlled"],
    eta: float = 0.5,
) -> float:
    """Size cap from node budget: h_budget = (c_e * V / (eta * node_budget))^(1/3)."""
    volume = _positive(volume_mm3, "volume_mm3")
    if isinstance(node_budget, bool) or not isinstance(node_budget, int) or node_budget <= 0:
        raise ValueError(f"node_budget 必须是正整数，实际 {node_budget!r}")
    coef = _positive(c_e, "c_e")
    design_fraction = _positive(eta, "eta")
    if design_fraction > 1.0:
        raise ValueError(f"eta 必须在 (0, 1]，实际 {design_fraction}")
    return (coef * volume / (design_fraction * node_budget)) ** (1.0 / 3.0)


def derive_base_global_size_mm_v2(
    inventory: Mapping[str, Any],
    auto_cfg: Mapping[str, Any],
    *,
    raw_length_unit: str = "mm",
    node_budget: int,
    c_e: float = NODE_COEFFICIENT_BY_ELEMENT["program_controlled"],
    eta: float = 0.5,
    boundary_extra_factor: float = 1.3,
    n_c: float = 14.0,
    n_t: float = 3.0,
    h_physics: float | None = None,
) -> tuple[float, dict[str, Any]]:
    """v2 global size: clamp(min(Lmax/n_c, min_body(t_body/n_t), h_budget, h_physics)).

    ``t_body`` uses the per-body minimum bbox extent; ``t_vol = 2*V/A`` only
    participates when the body is flagged thin, so short/stout bodies and cubes
    are not mistaken for thin plates.
    """
    from .geometry import RAW_LENGTH_UNITS_TO_MM, validate_raw_length_unit

    unit = validate_raw_length_unit(raw_length_unit)
    factor = RAW_LENGTH_UNITS_TO_MM[unit]
    if not isinstance(inventory, Mapping):
        raise ValueError("inventory 必须是 mapping")
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        raise ValueError("inventory 缺少非空 bodies")
    lower = _positive(auto_cfg["lower_bound_mm"], "auto_size.lower_bound_mm")
    upper = _positive(auto_cfg["upper_bound_mm"], "auto_size.upper_bound_mm")
    if lower >= upper:
        raise ValueError(f"auto_size 下界必须小于上界: {lower} >= {upper}")
    n_c_val = _positive(n_c, "n_c")
    n_t_val = _positive(n_t, "n_t")

    gmin = [math.inf, math.inf, math.inf]
    gmax = [-math.inf, -math.inf, -math.inf]
    body_details: list[dict[str, Any]] = []
    total_volume = 0.0
    volume_ok = True
    h_feature = math.inf
    for index, body in enumerate(bodies):
        if not isinstance(body, Mapping):
            raise ValueError(f"inventory.bodies[{index}] 必须是 mapping")
        vertices = body.get("vertices_raw")
        if not isinstance(vertices, list) or not vertices:
            raise ValueError(f"inventory.bodies[{index}].vertices_raw 必须是非空列表")
        bmin = [math.inf, math.inf, math.inf]
        bmax = [-math.inf, -math.inf, -math.inf]
        for point in vertices:
            if not isinstance(point, (list, tuple)) or len(point) != 3:
                raise ValueError(f"inventory.bodies[{index}].vertices_raw 含非法坐标")
            for axis in range(3):
                value = float(point[axis])
                if not math.isfinite(value):
                    raise ValueError(f"inventory.bodies[{index}].vertices_raw 含非有限坐标")
                bmin[axis] = min(bmin[axis], value)
                bmax[axis] = max(bmax[axis], value)
                gmin[axis] = min(gmin[axis], value)
                gmax[axis] = max(gmax[axis], value)
        extents = [(bmax[a] - bmin[a]) * factor for a in range(3)]
        positive = sorted(e for e in extents if e > 1e-12)
        if not positive:
            raise ValueError(f"inventory.bodies[{index}] 包围盒退化")
        t_box = positive[0]
        l_body = positive[-1]
        # Plate-like gate: compare thickness with the middle bbox extent so a
        # slender beam (100x10x10) is not mistaken for a thin plate (1x100x100).
        mid_extent = positive[1] if len(positive) > 1 else positive[0]
        raw_volume = body.get("volume_raw")
        volume_mm3 = None
        if (
            isinstance(raw_volume, (int, float))
            and not isinstance(raw_volume, bool)
            and math.isfinite(float(raw_volume))
            and float(raw_volume) > 0.0
        ):
            volume_mm3 = float(raw_volume) * factor ** 3
            total_volume += volume_mm3
        else:
            volume_ok = False
        area_mm2 = None
        faces = body.get("faces")
        if isinstance(faces, list) and faces:
            area_sum = 0.0
            area_seen = True
            for face in faces:
                if not isinstance(face, Mapping):
                    area_seen = False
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
                    area_seen = False
                    break
            if area_seen and area_sum > 0.0:
                area_mm2 = area_sum * factor ** 2
        t_vol = None
        if volume_mm3 is not None and area_mm2 is not None and area_mm2 > 0.0:
            t_vol = 2.0 * volume_mm3 / area_mm2
        thin_flag = (t_box / mid_extent <= 0.20) or (
            t_vol is not None and (t_vol / mid_extent) <= 0.10
        )
        t_body = min(t_box, t_vol) if (thin_flag and t_vol is not None) else t_box
        body_h = t_body / n_t_val
        h_feature = min(h_feature, body_h)
        body_details.append(
            {
                "index": index,
                "name": str(body.get("name", f"body_{index}")),
                "l_body_mm": l_body,
                "t_box_mm": t_box,
                "t_vol_mm": t_vol,
                "thin_flag": bool(thin_flag),
                "t_body_mm": t_body,
                "h_feature_mm": body_h,
                "volume_mm3": volume_mm3,
                "surface_area_mm2": area_mm2,
            }
        )

    extent = [gmax[a] - gmin[a] for a in range(3)]
    l_max = max(extent) * factor
    if not (math.isfinite(l_max) and l_max > 0.0):
        raise ValueError("inventory 全局包围盒退化")
    h_bbox = l_max / n_c_val
    h_budget = None
    if volume_ok and total_volume > 0.0:
        h_budget = budget_size_mm(total_volume, node_budget, c_e=c_e, eta=eta)
    candidates: list[tuple[str, float]] = [("h_bbox", h_bbox), ("h_feature", h_feature)]
    if h_budget is not None:
        candidates.append(("h_budget", h_budget))
    if h_physics is not None:
        candidates.append(("h_physics", _positive(h_physics, "h_physics")))
    limiting_name, raw = min(candidates, key=lambda item: item[1])
    h_max = min(upper, l_max / 8.0)
    if h_max <= lower:
        h_max = upper
    clamped = min(max(raw, lower), h_max)
    rationale: dict[str, Any] = {
        "mode": "auto_v2",
        "formula": "clamp(min(L_max/n_c, min_body(t_body/n_t), h_budget, h_physics), lower_bound_mm, min(upper_bound_mm, L_max/8))",
        "raw_length_unit": unit,
        "l_max_mm": l_max,
        "n_c": n_c_val,
        "h_bbox_mm": h_bbox,
        "n_t": n_t_val,
        "h_feature_mm": h_feature,
        "h_budget_mm": h_budget,
        "h_physics_mm": h_physics,
        "c_e": _positive(c_e, "c_e"),
        "eta": _positive(eta, "eta"),
        "boundary_extra_factor": _positive(boundary_extra_factor, "boundary_extra_factor"),
        "node_budget": int(node_budget),
        "total_volume_mm3": total_volume if volume_ok else None,
        "limiting_term": limiting_name,
        "raw_mm": raw,
        "lower_bound_mm": lower,
        "upper_bound_mm": upper,
        "h_max_mm": h_max,
        "clamped": clamped != raw,
        "result_mm": clamped,
        "bodies": body_details,
    }
    return clamped, rationale
