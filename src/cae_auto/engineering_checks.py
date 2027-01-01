"""Minimal engineering sanity checks (B-05).

Each check follows the uniform protocol::

    {
      "check_id": str,
      "status": "pass|warn|unverified|fail",
      "inputs": [...],
      "observed": {...},
      "threshold": {...},
      "evidence": [...],
      "message": str,
      "blocks_adoption": bool,
    }

Scope statement (V&V wording, research review §2): every check in this module
is an engineering **plausibility/sanity check** over declared inputs and
read-back evidence.  It is **not** V&V validation — no experimental data is
compared and no model-form accuracy is quantified; a ``pass`` here must never
be presented as "validated".  Formal validation stays a human engineering
judgement recorded via adoption ``scope``/``reviewer``.

Tolerances are provisional defaults per analysis family/unit system (documented
in docs/adr/0008-engineering-checks-and-tolerances.md); they are not a global
percentage and must be calibrated against real v252 runs before advertising
"automatic engineering acceptance".
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from cae_auto._utils import is_finite_number
from cae_auto.quantity import parse_quantity

DEFAULT_TOLERANCES: dict[str, float] = {
    # Provisional per-family defaults; override via ``tolerances`` argument.
    # static_reaction_relative=0.01 / thermal_energy_relative=0.05: no
    # authoritative standard clause found (NAFEMS/ASME publish no public
    # numeric values; research review §4) — provisional per ADR 0008, to be
    # calibrated against real v252 runs; do not advertise automatic acceptance
    # before calibration.
    "static_reaction_relative": 0.01,
    "thermal_energy_relative": 0.05,
    # transient_min_steps=10: no standard source either.  The ANSYS official
    # criterion is frequency based (~20 points per response period,
    # ITS = 1/(20f), ansyshelp ds_guidelines_int_time; step loads may need
    # 1/(180f)); 10 steps is only a conservative catch-all lower bound for
    # cases without any usable frequency/feature information.
    "transient_min_steps": 10.0,
}

STATIC_ROUTES = frozenset(
    {
        "static_loads",
        "static_multimaterial",
        "static_fatigue",
        "static_topology_optimization",
        "static_prestressed_modal",
        "static_prestressed_modal_random_vibration",
        "static_prestressed_modal_response_spectrum_srs",
        "static_prestressed_modal_harmonic_response",
        "static_prestressed_modal_transient_structural",
        "static_transient_structural",
        "thermal_static_chain",
        "thermal_structural_one_way",
    }
)
THERMAL_ROUTES = frozenset(
    {
        "steady_thermal",
        "transient_thermal",
        "thermal_static_chain",
        "thermal_structural_one_way",
        "steady_thermal_transient_thermal",
        "shared_model",
    }
)


def _check(
    check_id: str,
    status: str,
    *,
    inputs: Sequence[str] = (),
    observed: Mapping[str, Any] | None = None,
    threshold: Mapping[str, Any] | None = None,
    evidence: Sequence[str] = (),
    message: str = "",
    blocks_adoption: bool = True,
) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "status": status,
        "inputs": list(inputs),
        "observed": dict(observed or {}),
        "threshold": dict(threshold or {}),
        "evidence": list(evidence),
        "message": message,
        "blocks_adoption": bool(blocks_adoption),
    }


def _finite(value: Any) -> float | None:
    if not is_finite_number(value):
        return None
    return float(value)


def _extract_reaction_total(metrics: Mapping[str, Any]) -> tuple[str | None, float | None]:
    preferred = (
        "reaction_total_N",
        "static_reaction_total_N",
        "structural_reaction_total_N",
    )
    for key in preferred:
        value = _finite(metrics.get(key))
        if value is not None:
            return key, value
    for key, value in metrics.items():
        if "reaction" in str(key) and str(key).endswith("_N"):
            parsed = _finite(value)
            if parsed is not None:
                return str(key), parsed
    return None, None


def _vector3(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    parsed = [_finite(item) for item in value]
    if any(item is None for item in parsed):
        return None
    return (float(parsed[0]), float(parsed[1]), float(parsed[2]))


def _parse_mass_kg(body: Mapping[str, Any]) -> float | None:
    """Parse body mass as positive kg evidence.

    Unit-labelled strings ("2.0 [kg]", "2000 [g]") go through the shared unit
    table so a mislabeled unit never silently changes the gravity resultant;
    error strings from mechanical readback ("ERR ...") and non-positive values
    are rejected (unverified) instead of crashing or zeroing gravity.
    """
    for key in ("mass_kg", "mass"):
        parsed = parse_quantity(body.get(key), "mass_kg")
        if parsed is not None and parsed > 0:
            return parsed
    return None


def _active_body_ids(case_snapshot: Mapping[str, Any], inventory: Mapping[str, Any]) -> list[int] | None:
    """Best-effort active body ids for gravity mass from material selectors."""
    rules = case_snapshot.get("selection_rules")
    materials = case_snapshot.get("materials")
    if not isinstance(rules, Mapping) or not isinstance(materials, list):
        return None
    active: set[int] = set()
    found_any = False
    for material in materials:
        if not isinstance(material, Mapping):
            continue
        target = material.get("target")
        rule = rules.get(target) if isinstance(target, str) else None
        if not isinstance(rule, Mapping):
            return None
        mode = rule.get("mode")
        if mode == "body_ids" and isinstance(rule.get("ids"), list):
            for item in rule["ids"]:
                if isinstance(item, int) and not isinstance(item, bool) and item >= 0:
                    active.add(item)
                    found_any = True
        elif mode == "body_name" and isinstance(rule.get("names"), list):
            bodies = inventory.get("bodies") if isinstance(inventory, Mapping) else None
            if not isinstance(bodies, list):
                return None
            names = {str(name) for name in rule["names"]}
            for body in bodies:
                if isinstance(body, Mapping) and str(body.get("name", "")) in names:
                    index = body.get("index")
                    if isinstance(index, int) and not isinstance(index, bool):
                        active.add(index)
                        found_any = True
        else:
            return None
    return sorted(active) if found_any else None


def check_static_reaction_balance(
    case_snapshot: Mapping[str, Any],
    metrics: Mapping[str, Any],
    *,
    inventory: Mapping[str, Any] | None = None,
    relative_tolerance: float = 0.01,
) -> dict[str, Any]:
    """Compare reaction_total_N against applied force/gravity resultant."""
    observed_key, observed = _extract_reaction_total(metrics)
    loads = case_snapshot.get("loads")
    force_sum = (0.0, 0.0, 0.0)
    pressure_count = 0
    if isinstance(loads, list):
        for load in loads:
            if not isinstance(load, Mapping):
                continue
            load_type = load.get("type")
            if load_type == "force":
                vector = _vector3(load.get("vector_N"))
                if vector is None:
                    return _check(
                        "static.reaction_balance",
                        "fail",
                        inputs=["case.loads"],
                        message="force 载荷 vector_N 无法解析",
                        blocks_adoption=True,
                    )
                force_sum = tuple(force_sum[i] + vector[i] for i in range(3))
            elif load_type == "pressure":
                pressure_count += 1
            elif load_type == "moment":
                # Moments do not change the translational force balance.
                continue
    gravity_force = (0.0, 0.0, 0.0)
    gravity = case_snapshot.get("gravity")
    has_gravity = isinstance(gravity, Mapping)
    if has_gravity:
        direction = _vector3(gravity.get("direction"))
        acceleration = _finite(gravity.get("acceleration_m_s2", 9.80665))
        if direction is None or acceleration is None:
            return _check(
                "static.reaction_balance",
                "unverified",
                inputs=["case.gravity"],
                message="gravity 方向/加速度无法解析",
                blocks_adoption=True,
            )
        mass: float | None = None
        if isinstance(inventory, Mapping):
            bodies = inventory.get("bodies")
            active_ids = _active_body_ids(case_snapshot, inventory)
            if isinstance(bodies, list) and active_ids is not None:
                by_index = {
                    body.get("index"): body
                    for body in bodies
                    if isinstance(body, Mapping)
                    and isinstance(body.get("index"), int)
                    and not isinstance(body.get("index"), bool)
                }
                masses = [_parse_mass_kg(by_index[i]) for i in active_ids if i in by_index]
                if masses and all(item is not None for item in masses):
                    mass = sum(float(item) for item in masses if item is not None)
                elif len(bodies) == 1 and len(active_ids) == 1:
                    parsed = _parse_mass_kg(bodies[0])
                    if parsed is not None:
                        mass = parsed
        if mass is None:
            return _check(
                "static.reaction_balance",
                "unverified",
                inputs=["case.gravity", "inventory.mass"],
                observed={"observed_reaction_N": observed},
                message="缺少活动体质量证据，无法推导重力合力",
                blocks_adoption=True,
            )
        norm = math.sqrt(sum(component * component for component in direction))
        if norm <= 0:
            return _check(
                "static.reaction_balance",
                "fail",
                inputs=["case.gravity"],
                message="gravity.direction 为零向量",
                blocks_adoption=True,
            )
        gravity_force = tuple(
            mass * acceleration * direction[i] / norm for i in range(3)
        )
    if observed is None:
        return _check(
            "static.reaction_balance",
            "unverified",
            inputs=["metrics.reaction_total_N", "case.loads", "case.gravity"],
            message="缺少 reaction_total 回读指标，无法核对静力反力平衡",
            blocks_adoption=True,
        )
    if pressure_count and inventory is None:
        return _check(
            "static.reaction_balance",
            "unverified",
            inputs=["case.loads", "metrics.reaction_total_N"],
            observed={
                "observed_reaction_N": observed,
                "pressure_load_count": pressure_count,
            },
            message="存在压力载荷但缺少几何证据，无法推导压力合力",
            blocks_adoption=True,
        )
    if pressure_count:
        return _check(
            "static.reaction_balance",
            "unverified",
            inputs=["case.loads", "metrics.reaction_total_N", "inventory"],
            observed={
                "observed_reaction_N": observed,
                "pressure_load_count": pressure_count,
            },
            message="离线检查尚未推导压力载荷合力（需面法向/有效压力面积证据）",
            blocks_adoption=True,
        )
    if all(abs(component) <= 1e-15 for component in force_sum) and not has_gravity:
        return _check(
            "static.reaction_balance",
            "unverified",
            inputs=["case.loads", "case.gravity"],
            observed={"observed_reaction_N": observed},
            message="没有可解析的外载荷合力（force/gravity 为空）",
            blocks_adoption=True,
        )
    try:
        from cae_auto.ansys.mechanical_static_loads import expected_support_reaction_N

        expected_vec = expected_support_reaction_N(
            force_sum_N=force_sum,
            gravity_body_force_N=gravity_force,
        )
    except Exception as exc:  # pragma: no cover - defensive
        return _check(
            "static.reaction_balance",
            "unverified",
            message=f"expected_support_reaction_N 不可用: {exc}",
            blocks_adoption=True,
        )
    expected_magnitude = math.sqrt(sum(component * component for component in expected_vec))
    scale = max(abs(expected_magnitude), abs(observed), 1e-12)
    deviation = abs(observed - expected_magnitude) / scale
    passed = deviation <= relative_tolerance
    return _check(
        "static.reaction_balance",
        "pass" if passed else "fail",
        inputs=[
            "case.loads",
            "case.gravity",
            "metrics.reaction_total_N",
            *(["inventory.mass"] if has_gravity else []),
        ],
        observed={
            "observed_reaction_N": observed,
            "metric_key": observed_key,
            "expected_reaction_N": expected_magnitude,
            "relative_deviation": deviation,
        },
        threshold={
            "relative_tolerance": relative_tolerance,
            "unit": "N",
            "basis": "force+gravity resultant (pressure not included)",
        },
        evidence=["pipeline_result.json.metrics", "results_after_update.json"],
        message=(
            f"反力合力与外力平衡（相对偏差 {deviation:.4g}）"
            if passed
            else f"反力合力不平衡：观测 {observed:.6g} N，期望 {expected_magnitude:.6g} N，相对偏差 {deviation:.4g}"
        ),
        blocks_adoption=True,
    )


def _rule_face_ids(snapshot: Mapping[str, Any], selector: Any) -> set[int] | None:
    if not isinstance(selector, str):
        return None
    rules = snapshot.get("selection_rules")
    if not isinstance(rules, Mapping):
        return None
    rule = rules.get(selector)
    if not isinstance(rule, Mapping):
        return None
    if rule.get("mode") == "face_ids" and isinstance(rule.get("ids"), list):
        return {
            int(item)
            for item in rule["ids"]
            if isinstance(item, int) and not isinstance(item, bool) and item > 0
        }
    return None


def check_static_face_conflicts(case_snapshot: Mapping[str, Any]) -> dict[str, Any]:
    """Check fixed/load faces exist and do not obviously conflict."""
    supports = case_snapshot.get("supports")
    loads = case_snapshot.get("loads")
    if not isinstance(supports, list) or not supports:
        return _check(
            "static.face_constraints",
            "fail",
            inputs=["case.supports"],
            message="固定约束为空，存在刚体运动/约束不足风险",
            blocks_adoption=True,
        )
    rules = case_snapshot.get("selection_rules")
    if not isinstance(rules, Mapping):
        rules = {}
    fixed_ids: set[int] = set()
    fixed_selectors: set[str] = set()
    for support in supports:
        target = support.get("target") if isinstance(support, Mapping) else None
        if not isinstance(target, str) or not target.strip():
            return _check(
                "static.face_constraints",
                "fail",
                inputs=["case.supports"],
                message="固定约束缺少 target 选择器",
                blocks_adoption=True,
            )
        if target not in rules:
            return _check(
                "static.face_constraints",
                "fail",
                inputs=["case.selection_rules", target],
                message=f"固定约束选择器 {target!r} 缺少选择规则",
                blocks_adoption=True,
            )
        fixed_selectors.add(target)
        ids = _rule_face_ids(case_snapshot, target)
        if ids is not None:
            if not ids:
                return _check(
                    "static.face_constraints",
                    "fail",
                    inputs=["case.selection_rules", target],
                    message=f"固定约束面 {target!r} 为空",
                    blocks_adoption=True,
                )
            fixed_ids.update(ids)
    load_selectors: set[str] = set()
    load_ids: set[int] = set()
    load_count = 0
    if isinstance(loads, list):
        for load in loads:
            if not isinstance(load, Mapping):
                continue
            target = load.get("target")
            if not isinstance(target, str) or not target.strip():
                return _check(
                    "static.face_constraints",
                    "fail",
                    inputs=["case.loads"],
                    message="载荷缺少 target 选择器",
                    blocks_adoption=True,
                )
            if target not in rules:
                return _check(
                    "static.face_constraints",
                    "fail",
                    inputs=["case.selection_rules", target],
                    message=f"载荷选择器 {target!r} 缺少选择规则",
                    blocks_adoption=True,
                )
            load_count += 1
            load_selectors.add(target)
            ids = _rule_face_ids(case_snapshot, target)
            if ids is not None:
                if not ids:
                    return _check(
                        "static.face_constraints",
                        "fail",
                        inputs=["case.selection_rules", target],
                        message=f"载荷面 {target!r} 为空",
                        blocks_adoption=True,
                    )
                load_ids.update(ids)
    overlap_selectors = sorted(fixed_selectors & load_selectors)
    overlap_ids = sorted(fixed_ids & load_ids)
    if overlap_selectors or overlap_ids:
        return _check(
            "static.face_constraints",
            "warn",
            inputs=["case.supports", "case.loads", "case.selection_rules"],
            observed={
                "overlap_selectors": overlap_selectors,
                "overlap_face_ids": overlap_ids,
                "fixed_face_count": len(fixed_ids),
                "load_face_count": len(load_ids),
            },
            message=(
                "固定约束面与载荷面重叠："
                + ", ".join(overlap_selectors or [str(item) for item in overlap_ids[:8]])
                + "；请确认是否为有意的面内约束/加载"
            ),
            blocks_adoption=False,
        )
    return _check(
        "static.face_constraints",
        "pass",
        inputs=["case.supports", "case.loads", "case.selection_rules"],
        observed={
            "fixed_face_count": len(fixed_ids),
            "load_face_count": len(load_ids),
            "load_count": load_count,
        },
        message="固定约束/载荷面可追溯且未发现重叠",
        blocks_adoption=True,
    )


def _temperature_values(metrics: Mapping[str, Any]) -> dict[str, float]:
    values: dict[str, float] = {}
    for key, value in metrics.items():
        key_text = str(key)
        lowered = key_text.lower()
        if "temperature" not in lowered and not key_text.endswith("_C"):
            continue
        if not any(token in lowered for token in ("min", "max", "avg", "average")):
            continue
        number = _finite(value)
        if number is not None:
            values[key_text] = number
    return values


def check_thermal_boundary(case_snapshot: Mapping[str, Any], *, route: str | None) -> dict[str, Any]:
    """Check heat sources / thermal boundaries exist and are traceable."""
    thermal = case_snapshot.get("thermal")
    transient = case_snapshot.get("transient_thermal")
    rules = case_snapshot.get("selection_rules")
    if not isinstance(rules, Mapping):
        rules = {}
    if not isinstance(thermal, Mapping) and not isinstance(transient, Mapping):
        return _check(
            "thermal.boundary_traceability",
            "unverified",
            inputs=["case.thermal", "case.transient_thermal"],
            message="缺少 thermal/transient_thermal 输入块，无法核对热边界",
            blocks_adoption=True,
        )
    sources: list[Any] = []
    for container in (thermal, transient):
        if not isinstance(container, Mapping):
            continue
        raw_sources = container.get("sources") or container.get("heat_sources")
        if isinstance(raw_sources, list):
            sources.extend(raw_sources)
    if not sources:
        return _check(
            "thermal.boundary_traceability",
            "fail",
            inputs=["case.thermal.sources"],
            message="热源列表为空",
            blocks_adoption=True,
        )
    targets: list[str] = []
    for source in sources:
        target = source.get("target") if isinstance(source, Mapping) else None
        if isinstance(target, str) and target.strip():
            targets.append(target.strip())
        else:
            return _check(
                "thermal.boundary_traceability",
                "fail",
                inputs=["case.thermal.sources"],
                message="热源缺少 target 选择器",
                blocks_adoption=True,
            )
    boundary_targets: list[str] = []
    for container in (thermal, transient):
        if not isinstance(container, Mapping):
            continue
        raw_convection = container.get("convection_targets")
        if isinstance(raw_convection, list):
            for item in raw_convection:
                if isinstance(item, str) and item.strip():
                    boundary_targets.append(item.strip())
    missing_rules = sorted(
        {item for item in [*targets, *boundary_targets] if item not in rules}
    )
    if missing_rules:
        return _check(
            "thermal.boundary_traceability",
            "fail",
            inputs=["case.selection_rules", "case.thermal"],
            observed={"missing_rules": missing_rules},
            message="热边界/热源选择器缺少选择规则: " + ", ".join(missing_rules),
            blocks_adoption=True,
        )
    return _check(
        "thermal.boundary_traceability",
        "pass",
        inputs=["case.thermal", "case.selection_rules"],
        observed={"source_targets": targets, "boundary_targets": boundary_targets},
        message="热源/热边界对象可追溯",
        blocks_adoption=True,
    )


def check_thermal_temperature_range(metrics: Mapping[str, Any]) -> dict[str, Any]:
    values = _temperature_values(metrics)
    if not values:
        return _check(
            "thermal.temperature_range",
            "unverified",
            inputs=["metrics.temperature"],
            message="缺少温度指标，无法核对温度范围/方向/单位",
            blocks_adoption=True,
        )
    lower = -273.15
    if any(value < lower for value in values.values()):
        return _check(
            "thermal.temperature_range",
            "fail",
            inputs=["metrics.temperature"],
            observed={"temperatures_C": values},
            threshold={"min_absolute_C": lower},
            message="温度低于绝对零度（-273.15 C），单位或数值异常",
            blocks_adoption=True,
        )
    min_values = [value for key, value in values.items() if "min" in key.lower()]
    max_values = [value for key, value in values.items() if "max" in key.lower()]
    if min_values and max_values and max(min_values) > min(max_values):
        return _check(
            "thermal.temperature_range",
            "fail",
            inputs=["metrics.temperature"],
            observed={"temperatures_C": values},
            message="温度 min 大于 max，指标方向/字段异常",
            blocks_adoption=True,
        )
    return _check(
        "thermal.temperature_range",
        "pass",
        inputs=["metrics.temperature"],
        observed={"temperatures_C": values},
        threshold={"min_absolute_C": lower},
        message="温度范围/方向/单位检查通过（数值为 SI 摄氏度）",
        blocks_adoption=True,
    )


def _thermal_input_power_W(case_snapshot: Mapping[str, Any]) -> float | None:
    total = 0.0
    found = False
    for container_key in ("thermal", "transient_thermal"):
        container = case_snapshot.get(container_key)
        if not isinstance(container, Mapping):
            continue
        sources = container.get("sources") or container.get("heat_sources")
        if not isinstance(sources, list):
            continue
        for source in sources:
            if not isinstance(source, Mapping):
                continue
            power = _finite(source.get("power_W"))
            if power is not None:
                total += power
                found = True
    return total if found else None


def check_thermal_energy_balance(
    case_snapshot: Mapping[str, Any],
    metrics: Mapping[str, Any],
    raw: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
    *,
    relative_tolerance: float = 0.05,
) -> dict[str, Any]:
    input_power = _thermal_input_power_W(case_snapshot)
    if input_power is None:
        return _check(
            "thermal.energy_balance",
            "unverified",
            inputs=["case.thermal.sources"],
            message="缺少热源功率输入，无法核对能量平衡",
            blocks_adoption=True,
        )
    balance_value: float | None = None
    balance_key: str | None = None
    for container in (after, raw):
        if not isinstance(container, Mapping):
            continue
        for key, value in container.items():
            key_text = str(key)
            lowered = key_text.lower()
            if any(
                token in lowered
                for token in (
                    "energy_balance",
                    "heat_balance",
                    "heat_out",
                    "heat_flow_total",
                    "heat_reaction_total",
                )
            ):
                parsed = _finite(value)
                if parsed is not None:
                    balance_value = parsed
                    balance_key = key_text
                    break
        if balance_value is not None:
            break
    if balance_value is None:
        return _check(
            "thermal.energy_balance",
            "unverified",
            inputs=["case.thermal.sources", "results_after_update.json"],
            observed={"input_power_W": input_power},
            message="缺少热能平衡回读证据（热输入与边界散热/热流结果），不能宣称热结果已验证",
            blocks_adoption=True,
        )
    scale = max(abs(input_power), abs(balance_value), 1e-12)
    deviation = abs(abs(balance_value) - abs(input_power)) / scale
    passed = deviation <= relative_tolerance
    return _check(
        "thermal.energy_balance",
        "pass" if passed else "fail",
        inputs=["case.thermal.sources", f"readback.{balance_key}"],
        observed={
            "input_power_W": input_power,
            "readback_balance_W": balance_value,
            "relative_deviation": deviation,
        },
        threshold={"relative_tolerance": relative_tolerance, "unit": "W"},
        message=(
            f"热能平衡检查通过（相对偏差 {deviation:.4g}）"
            if passed
            else f"热能不平衡：输入 {input_power:.6g} W，回读 {balance_value:.6g} W"
        ),
        blocks_adoption=True,
    )


def _modal_frequencies(metrics: Mapping[str, Any]) -> list[float]:
    raw = metrics.get("modal_frequencies_hz")
    if not isinstance(raw, list):
        return []
    freqs: list[float] = []
    for item in raw:
        number = _finite(item)
        if number is not None and number > 0:
            freqs.append(number)
    return freqs


def check_rv_modal_coverage(
    case_snapshot: Mapping[str, Any], metrics: Mapping[str, Any]
) -> dict[str, Any]:
    rv = case_snapshot.get("random_vibration")
    if not isinstance(rv, Mapping):
        return _check(
            "modal.coverage",
            "unverified",
            inputs=["case.random_vibration"],
            message="缺少 random_vibration 输入，无法核对模态频带覆盖",
            blocks_adoption=True,
        )
    psd = rv.get("psd")
    if not isinstance(psd, list) or not psd:
        return _check(
            "modal.coverage",
            "fail",
            inputs=["case.random_vibration.psd"],
            message="random_vibration.psd 为空",
            blocks_adoption=True,
        )
    try:
        from types import SimpleNamespace

        from cae_auto.planning.modal_plan import (
            evaluate_modal_coverage,
            resolve_rv_modal_plan,
        )

        points = []
        for item in psd:
            if not isinstance(item, Mapping):
                continue
            frequency = _finite(item.get("frequency_Hz"))
            if frequency is not None:
                points.append(SimpleNamespace(frequency_Hz=frequency))
        if not points:
            return _check(
                "modal.coverage",
                "fail",
                inputs=["case.random_vibration.psd"],
                message="PSD 频率点无法解析",
                blocks_adoption=True,
            )
        coverage_factor = float(rv.get("coverage_factor", 1.5))
        plan = resolve_rv_modal_plan(
            SimpleNamespace(
                psd=points,
                coverage_factor=coverage_factor,
                target_frequency_hz=rv.get("target_frequency_hz"),
                maximum_modes=rv.get("maximum_modes"),
            )
        )
        coverage = evaluate_modal_coverage(
            metrics.get("modal_frequencies_hz"),
            required_hz=plan.required_frequency_hz,
            maximum_modes=plan.maximum_modes,
            coverage_factor=plan.coverage_factor,
        )
    except Exception as exc:
        return _check(
            "modal.coverage",
            "unverified",
            inputs=["case.random_vibration", "metrics.modal_frequencies_hz"],
            message=f"模态覆盖计算失败: {type(exc).__name__}: {exc}",
            blocks_adoption=True,
        )
    sufficient = coverage.get("sufficient")
    observed = {
        "highest_extracted_hz": coverage.get("highest_extracted_hz"),
        "required_hz": coverage.get("required_hz"),
        "severity": coverage.get("severity"),
        "coverage_factor": plan.coverage_factor,
        "maximum_modes": plan.maximum_modes,
    }
    if sufficient is True:
        return _check(
            "modal.coverage",
            "pass",
            inputs=["case.random_vibration.psd", "metrics.modal_frequencies_hz"],
            observed=observed,
            threshold={"required_hz": coverage.get("required_hz")},
            message="随机振动频带覆盖满足要求",
            blocks_adoption=True,
        )
    if sufficient is False:
        return _check(
            "modal.coverage",
            "warn",
            inputs=["case.random_vibration.psd", "metrics.modal_frequencies_hz"],
            observed=observed,
            threshold={"required_hz": coverage.get("required_hz")},
            message="模态提取最高频率低于 PSD 激励频带要求（覆盖不足）",
            blocks_adoption=True,
        )
    return _check(
        "modal.coverage",
        "unverified",
        inputs=["case.random_vibration.psd", "metrics.modal_frequencies_hz"],
        observed=observed,
        message="模态覆盖未验证（缺少模态频率或有效覆盖参数）",
        blocks_adoption=True,
    )


def check_modal_mass_participation(
    case_snapshot: Mapping[str, Any],
    metrics: Mapping[str, Any],
) -> dict[str, Any]:
    """Cumulative effective modal mass participation per direction (EC8).

    Criterion (EN 1998-1 4.3.3.3.1(3) / EC8, research review §3): the
    extracted modes shall together capture at least 90% of the total body
    mass for every excitation direction — or, equivalently, all modes whose
    effective modal mass exceeds 5% of the total must be included.  This
    check implements the cumulative-ratio form; the >5% mode-listing form
    needs per-mode data the pipeline does not read back yet, so it is not
    attempted here.

    Input contract for ``metrics`` — the current solver readback emits **no**
    such key yet (repo-wide search found only ``modal_frequencies_hz``), so
    until post-processing starts producing them this check stays
    ``unverified`` and never fabricates a qualified pass:

    - ``modal_effective_mass_ratios``: mapping direction -> cumulative
      effective modal mass ratio within (0, 1], e.g.
      ``{"x": 0.93, "y": 0.88, "z": 0.97}``;
    - alternatively the flat keys ``modal_effective_mass_ratio_x`` /
      ``modal_effective_mass_ratio_y`` / ``modal_effective_mass_ratio_z``
      carrying the same per-direction cumulative ratios.

    Missing or unreadable evidence => ``unverified`` (blocks_adoption=True);
    any direction below the threshold => ``warn`` (blocks_adoption=True).
    """
    threshold = 0.90
    directions: dict[str, Any] = {}
    raw_map = metrics.get("modal_effective_mass_ratios")
    if isinstance(raw_map, Mapping):
        directions.update(raw_map)
    for suffix in ("x", "y", "z"):
        key = f"modal_effective_mass_ratio_{suffix}"
        if key in metrics and suffix not in directions:
            directions[suffix] = metrics[key]
    inputs = ["metrics.modal_effective_mass_ratios"]
    if not directions:
        return _check(
            "modal.mass_participation",
            "unverified",
            inputs=inputs,
            message=(
                "缺少每方向累计有效模态质量占比证据"
                "（modal_effective_mass_ratios / modal_effective_mass_ratio_*），"
                "无法核对 EC8/EN 1998-1 ≥90% 判据；不视为已合格"
            ),
            blocks_adoption=True,
        )
    observed_ratios: dict[str, float] = {}
    invalid: dict[str, str] = {}
    for direction, value in sorted(directions.items(), key=lambda item: str(item[0])):
        parsed = _finite(value)
        if parsed is None or parsed <= 0.0 or parsed > 1.0001:
            invalid[str(direction)] = repr(value)
            continue
        observed_ratios[str(direction)] = parsed
    if invalid or not observed_ratios:
        # Partially unreadable evidence cannot prove full per-direction
        # compliance; fail closed to unverified instead of judging the
        # readable subset only.
        return _check(
            "modal.mass_participation",
            "unverified",
            inputs=inputs,
            observed={
                "ratios": observed_ratios,
                "invalid_directions": invalid,
            },
            message=(
                "有效模态质量占比存在无法解析为 (0,1] 比例的方向，"
                "不能判定覆盖率"
            ),
            blocks_adoption=True,
        )
    below = {
        direction: ratio
        for direction, ratio in observed_ratios.items()
        if ratio < threshold
    }
    threshold_block = {
        "min_cumulative_ratio": threshold,
        "basis": "EN 1998-1 4.3.3.3.1(3): cumulative effective modal mass >= 90% per direction",
    }
    if below:
        return _check(
            "modal.mass_participation",
            "warn",
            inputs=inputs,
            observed={"ratios": observed_ratios, "below_threshold": sorted(below)},
            threshold=threshold_block,
            message=(
                "模态有效质量占比不足（合理性检查，不构成 V&V validation）："
                + ", ".join(
                    f"{direction}={ratio:.4g}" for direction, ratio in sorted(below.items())
                )
                + " 低于 0.90；建议增加提取模态数或复核方向参与质量"
            ),
            blocks_adoption=True,
        )
    return _check(
        "modal.mass_participation",
        "pass",
        inputs=inputs,
        observed={"ratios": observed_ratios},
        threshold=threshold_block,
        message=(
            "各方向累计有效模态质量占比 ≥0.90（合理性检查，不构成 V&V validation）"
        ),
        blocks_adoption=True,
    )


def check_dynamic_frequency_band(
    case_snapshot: Mapping[str, Any],
    metrics: Mapping[str, Any],
    *,
    route: str | None,
) -> dict[str, Any] | None:
    """SRS/harmonic excitation band vs highest extracted modal frequency."""
    freqs = _modal_frequencies(metrics)
    highest_modal = max(freqs) if freqs else None
    shock = case_snapshot.get("shock")
    harmonic = case_snapshot.get("harmonic_response")
    if isinstance(shock, Mapping) and shock.get("kind") == "srs":
        spectrum = shock.get("spectrum")
        band = None
        if isinstance(spectrum, list):
            values = [
                _finite(item.get("frequency_Hz"))
                for item in spectrum
                if isinstance(item, Mapping)
            ]
            values = [value for value in values if value is not None]
            if values:
                band = max(values)
        if band is None:
            return _check(
                "srs.frequency_band",
                "fail",
                inputs=["case.shock.spectrum"],
                message="SRS 频谱缺少有效频率点",
                blocks_adoption=True,
            )
        if highest_modal is None:
            return _check(
                "srs.frequency_band",
                "unverified",
                inputs=["case.shock.spectrum", "metrics.modal_frequencies_hz"],
                observed={"required_hz": band},
                message="SRS 频带覆盖未验证（缺少模态频率）",
                blocks_adoption=True,
            )
        sufficient = highest_modal >= band
        return _check(
            "srs.frequency_band",
            "pass" if sufficient else "warn",
            inputs=["case.shock.spectrum", "metrics.modal_frequencies_hz"],
            observed={
                "highest_extracted_hz": highest_modal,
                "required_hz": band,
            },
            threshold={"required_hz": band},
            message=(
                "SRS 激励频带覆盖满足要求"
                if sufficient
                else "SRS 激励最高频率高于模态提取最高频率（频带覆盖不足）"
            ),
            blocks_adoption=True,
        )
    if isinstance(harmonic, Mapping):
        frequency_range = harmonic.get("frequency_range")
        band = (
            _finite(frequency_range.get("end_Hz"))
            if isinstance(frequency_range, Mapping)
            else None
        )
        if band is None:
            return _check(
                "harmonic.frequency_band",
                "fail",
                inputs=["case.harmonic_response.frequency_range"],
                message="谐响应频率范围缺少有效 end_Hz",
                blocks_adoption=True,
            )
        if highest_modal is None:
            return _check(
                "harmonic.frequency_band",
                "unverified",
                inputs=["case.harmonic_response", "metrics.modal_frequencies_hz"],
                observed={"required_hz": band},
                message="谐响应频带覆盖未验证（缺少模态频率）",
                blocks_adoption=True,
            )
        sufficient = highest_modal >= band
        return _check(
            "harmonic.frequency_band",
            "pass" if sufficient else "warn",
            inputs=["case.harmonic_response", "metrics.modal_frequencies_hz"],
            observed={"highest_extracted_hz": highest_modal, "required_hz": band},
            threshold={"required_hz": band},
            message=(
                "谐响应频带覆盖满足要求"
                if sufficient
                else "谐响应最高分析频率高于模态提取最高频率（频带覆盖不足）"
            ),
            blocks_adoption=True,
        )
    return None


def check_harmonic_inputs(
    case_snapshot: Mapping[str, Any], metrics: Mapping[str, Any]
) -> dict[str, Any] | None:
    harmonic = case_snapshot.get("harmonic_response")
    if not isinstance(harmonic, Mapping):
        return None
    frequency_range = harmonic.get("frequency_range")
    damping = _finite(harmonic.get("damping_ratio"))
    excitation = harmonic.get("excitation")
    issues: list[str] = []
    if not isinstance(frequency_range, Mapping):
        issues.append("missing frequency_range")
    else:
        start = _finite(frequency_range.get("start_Hz"))
        end = _finite(frequency_range.get("end_Hz"))
        points = frequency_range.get("points")
        if start is None or end is None or not isinstance(points, (int, float)) or points < 2:
            issues.append("invalid frequency step/range")
    if damping is None or not (0 < damping < 1):
        issues.append("invalid damping_ratio")
    if not isinstance(excitation, Mapping):
        issues.append("missing excitation")
    else:
        if not isinstance(excitation.get("target"), str):
            issues.append("missing excitation target")
        if _finite(excitation.get("amplitude")) is None:
            issues.append("missing excitation amplitude")
        if _finite(excitation.get("phase_deg", 0.0)) is None:
            issues.append("invalid excitation phase")
    peak_values = [
        _finite(value)
        for key, value in metrics.items()
        if "harmonic" in str(key) and "frequency" in str(key).lower()
    ]
    peak_values = [value for value in peak_values if value is not None]
    if not peak_values:
        issues.append("missing peak frequency metric")
    if issues:
        return _check(
            "harmonic.inputs",
            "fail" if any("invalid" in item for item in issues) else "unverified",
            inputs=["case.harmonic_response", "metrics.harmonic_peak_frequency_Hz"],
            observed={"issues": issues, "peak_frequencies_Hz": peak_values},
            message="谐响应输入/峰值回读检查未通过: " + "; ".join(issues),
            blocks_adoption=True,
        )
    return _check(
        "harmonic.inputs",
        "pass",
        inputs=["case.harmonic_response", "metrics.harmonic_peak_frequency_Hz"],
        observed={"peak_frequencies_Hz": peak_values, "damping_ratio": damping},
        threshold={"damping_range": "(0,1)", "min_points": 2},
        message="谐响应频率步长/阻尼/相位/峰值频率检查通过",
        blocks_adoption=True,
    )


def check_transient_resolution(case_snapshot: Mapping[str, Any]) -> dict[str, Any] | None:
    transient = case_snapshot.get("transient_structural")
    thermal = case_snapshot.get("transient_thermal")
    spec = transient if isinstance(transient, Mapping) else (
        thermal if isinstance(thermal, Mapping) else None
    )
    if spec is None:
        return None
    end_time = _finite(spec.get("end_time_s"))
    time_step = _finite(spec.get("time_step_s"))
    if end_time is None or time_step is None or end_time <= 0 or time_step <= 0:
        return _check(
            "transient.resolution",
            "fail",
            inputs=["case.transient_*"],
            message="瞬态 end_time_s/time_step_s 缺失或非正",
            blocks_adoption=True,
        )
    steps = end_time / time_step
    issues: list[str] = []
    history = None
    excitation = spec.get("excitation")
    if isinstance(excitation, Mapping):
        history = excitation.get("history")
    if isinstance(history, list) and history:
        last_time = history[-1]
        if isinstance(last_time, Mapping):
            last = _finite(last_time.get("time_s"))
            if last is not None and last > end_time + 1e-12:
                issues.append("history_end_exceeds_end_time")
            # excitation feature resolution: time step should resolve history spacing
            times = [
                _finite(item.get("time_s"))
                for item in history
                if isinstance(item, Mapping)
            ]
            times = [item for item in times if item is not None]
            spacings = [b - a for a, b in zip(times, times[1:]) if b > a]
            if spacings and time_step > max(spacings) + 1e-12:
                issues.append("time_step_coarser_than_history_features")
    source_history = spec.get("source_history")
    if isinstance(source_history, list) and source_history:
        times = [
            _finite(item.get("time_s"))
            for item in source_history
            if isinstance(item, Mapping)
        ]
        times = [item for item in times if item is not None]
        # Same feature-spacing rule as the excitation history branch (and as
        # this check's own documented threshold): compare the step against the
        # spacing between source changes, not the last absolute timestamp.
        spacings = [b - a for a, b in zip(times, times[1:]) if b > a]
        if spacings and time_step > max(spacings) + 1e-12:
            issues.append("time_step_coarser_than_source_history")
    if steps < DEFAULT_TOLERANCES["transient_min_steps"]:
        # No authoritative source for a fixed step count; the ANSYS official
        # criterion is ITS = 1/(20f) (~20 points per response period).  This
        # 10-step floor is only a conservative catch-all when no response
        # frequency or feature spacing is available.
        issues.append(f"too_few_steps:{steps:.4g}")
    status = "fail" if any(
        item.startswith("history_end_exceeds") for item in issues
    ) else ("warn" if issues else "pass")
    return _check(
        "transient.resolution",
        status,
        inputs=["case.transient_*"],
        observed={
            "end_time_s": end_time,
            "time_step_s": time_step,
            "step_count": steps,
            "issues": issues,
        },
        threshold={
            "min_steps": DEFAULT_TOLERANCES["transient_min_steps"],
            "rule": "time_step <= excitation/history feature spacing",
            # Research review §4: ANSYS Help ds_guidelines_int_time prescribes
            # ~20 points per response period (ITS = 1/(20f)); the numeric
            # min_steps floor itself has no standard source and stays
            # provisional (ADR 0008) pending v252 calibration.
            "rule_note": (
                "ANSYS 官方准则：响应频率每周期约 20 点（ITS=1/(20f)）；"
                "min_steps=10 无标准出处，仅为保守兜底下限（provisional）"
            ),
        },
        message=(
            "瞬态时间步分辨率/时间表边界检查通过"
            if not issues
            else "瞬态时间分辨率/边界问题: " + "; ".join(issues)
        ),
        blocks_adoption=True,
    )


def check_fatigue_binding(case_snapshot: Mapping[str, Any], route: str | None) -> dict[str, Any] | None:
    fatigue = case_snapshot.get("fatigue")
    if not isinstance(fatigue, Mapping) and route != "static_fatigue":
        return None
    if not isinstance(fatigue, Mapping):
        return _check(
            "fatigue.binding",
            "unverified",
            inputs=["case.fatigue"],
            message="缺少 fatigue 输入，无法核对 S-N 曲线/均值应力/循环定义",
            blocks_adoption=True,
        )
    issues: list[str] = []
    sn_curve = fatigue.get("sn_curve")
    if not isinstance(sn_curve, list) or len(sn_curve) < 2:
        issues.append("sn_curve_missing_or_short")
    loading_type = fatigue.get("loading_type")
    if loading_type == "ratio" and _finite(fatigue.get("loading_ratio")) is None:
        issues.append("loading_ratio_missing")
    if "stress_component" not in fatigue:
        issues.append("stress_component_defaulted")
    if "scale_factor" not in fatigue:
        issues.append("scale_factor_defaulted")
    # Upstream static run binding: fatigue route must have static metrics present
    # in the same artifact; verify via outcome metrics in caller (not available here),
    # so record the declaration requirement as unverified when absent.
    return _check(
        "fatigue.binding",
        "fail" if issues and any("missing" in item or "short" in item for item in issues) else ("unverified" if issues else "pass"),
        inputs=["case.fatigue"],
        observed={
            "loading_type": loading_type,
            "loading_ratio": fatigue.get("loading_ratio"),
            "stress_component": fatigue.get("stress_component"),
            "scale_factor": fatigue.get("scale_factor"),
            "sn_curve_points": len(sn_curve) if isinstance(sn_curve, list) else 0,
            "issues": issues,
        },
        message=(
            "疲劳输入（S-N 曲线/均值应力/循环定义）检查通过；上游静力 run 绑定需由 adoption linked evidence 复核"
            if not issues
            else "疲劳输入存在默认/缺失项: " + "; ".join(issues)
        ),
        blocks_adoption=True,
    )


def _route_family(route: str | None, case_snapshot: Mapping[str, Any]) -> set[str]:
    families: set[str] = set()
    route_text = route or ""
    if route_text in STATIC_ROUTES or "static" in route_text:
        families.add("static")
    if route_text in THERMAL_ROUTES or "thermal" in route_text:
        families.add("thermal")
    if route_text in (
        "random_vibration",
        "static_prestressed_modal_random_vibration",
    ) or isinstance(case_snapshot.get("random_vibration"), Mapping):
        families.add("random_vibration")
    if route_text == "response_spectrum_srs" or isinstance(case_snapshot.get("shock"), Mapping):
        families.add("srs")
    if route_text in ("harmonic_response", "static_prestressed_modal_harmonic_response") or isinstance(
        case_snapshot.get("harmonic_response"), Mapping
    ):
        families.add("harmonic")
    if route_text in (
        "transient_structural",
        "static_prestressed_modal_transient_structural",
        "static_transient_structural",
        "transient_thermal",
        "steady_thermal_transient_thermal",
    ) or isinstance(case_snapshot.get("transient_structural"), Mapping) or isinstance(
        case_snapshot.get("transient_thermal"), Mapping
    ):
        families.add("transient")
    if route_text == "static_fatigue" or isinstance(case_snapshot.get("fatigue"), Mapping):
        families.add("fatigue")
    if route_text == "static_topology_optimization" or isinstance(
        case_snapshot.get("topology_optimization"), Mapping
    ):
        families.add("topology")
    if route_text == "shared_model":
        families.add("shared_model")
    return families


def evaluate_engineering_checks(
    *,
    case_snapshot: Mapping[str, Any] | None,
    outcome: Mapping[str, Any] | None = None,
    route: str | None = None,
    raw: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
    inventory: Mapping[str, Any] | None = None,
    tolerances: Mapping[str, float] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate the minimal engineering sanity checks for the route/family.

    All returned checks are plausibility/sanity checks over declared inputs
    and read-back evidence; they are not V&V validation (see module
    docstring).  ``modal.mass_participation`` applies to random-vibration /
    response-spectrum families, but is appended only once an effective-mass
    readback key is present: the current solver readback emits no such key,
    so unconditional wiring would permanently downgrade every RV/SRS run to
    ``limited`` without a producer.  When evidence is present (even invalid or
    empty) the check runs and stays fail-closed.
    """
    snapshot = case_snapshot if isinstance(case_snapshot, Mapping) else {}
    outcome_map = outcome if isinstance(outcome, Mapping) else {}
    metrics = outcome_map.get("metrics") if isinstance(outcome_map.get("metrics"), Mapping) else {}
    tol = dict(DEFAULT_TOLERANCES)
    if isinstance(tolerances, Mapping):
        for key, value in tolerances.items():
            number = _finite(value)
            if number is not None and number > 0:
                tol[str(key)] = number
    families = _route_family(route, snapshot)
    checks: list[dict[str, Any]] = []

    has_static_config = any(
        key in snapshot for key in ("supports", "loads", "gravity")
    )
    if "static" in families and has_static_config:
        if isinstance(snapshot.get("loads"), list) or isinstance(snapshot.get("gravity"), Mapping):
            checks.append(
                check_static_reaction_balance(
                    snapshot,
                    metrics,
                    inventory=inventory,
                    relative_tolerance=tol["static_reaction_relative"],
                )
            )
        checks.append(check_static_face_conflicts(snapshot))

    if "thermal" in families:
        checks.append(check_thermal_boundary(snapshot, route=route))
        checks.append(check_thermal_temperature_range(metrics))
        checks.append(
            check_thermal_energy_balance(
                snapshot,
                metrics,
                raw,
                after,
                relative_tolerance=tol["thermal_energy_relative"],
            )
        )

    if "random_vibration" in families:
        checks.append(check_rv_modal_coverage(snapshot, metrics))
    if "random_vibration" in families or "srs" in families:
        # 仅在读回出现有效质量证据键时接入检查（当前无生产者，避免无条件阻断采用）。
        has_mass_ratios = "modal_effective_mass_ratios" in metrics or any(
            f"modal_effective_mass_ratio_{suffix}" in metrics
            for suffix in ("x", "y", "z")
        )
        if has_mass_ratios:
            checks.append(check_modal_mass_participation(snapshot, metrics))
    band_check = check_dynamic_frequency_band(snapshot, metrics, route=route)
    if band_check is not None:
        checks.append(band_check)
    harmonic_check = check_harmonic_inputs(snapshot, metrics)
    if harmonic_check is not None:
        checks.append(harmonic_check)
    transient_check = check_transient_resolution(snapshot)
    if transient_check is not None:
        checks.append(transient_check)
    fatigue_check = check_fatigue_binding(snapshot, route)
    if fatigue_check is not None:
        checks.append(fatigue_check)
    return checks


__all__ = [
    "DEFAULT_TOLERANCES",
    "evaluate_engineering_checks",
    "check_static_reaction_balance",
    "check_static_face_conflicts",
    "check_thermal_boundary",
    "check_thermal_temperature_range",
    "check_thermal_energy_balance",
    "check_rv_modal_coverage",
    "check_modal_mass_participation",
    "check_dynamic_frequency_band",
    "check_harmonic_inputs",
    "check_transient_resolution",
    "check_fatigue_binding",
]
