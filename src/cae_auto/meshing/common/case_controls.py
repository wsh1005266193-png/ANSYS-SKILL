"""Post-mesh control readback checks for ``case.mesh explicit``.

Pure functions shared by the pipeline when validating ``mesh_extra.json``.
Mirrors the fail-closed comparison style of ``applied_control_checks`` in the
mesh-only backend, but only checks fields the case actually requested.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping

from .methods import METHOD_ENUMS

_QTY = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")
_ORDER_DISPLAY = {"quadratic": "Quadratic", "linear": "Linear", "program_controlled": "ProgramControlled"}
_SIZING_NAMES = {
    "body": ("Body Sizing", "几何体尺寸调整"),
    "face": ("Face Sizing", "面尺寸调整"),
}
_LENGTH_FACTORS = {
    "m": 1000.0,
    "mm": 1.0,
    "cm": 10.0,
    "um": 0.001,
    "micron": 0.001,
    "in": 25.4,
    "mil": 0.0254,
    "ft": 304.8,
    "yd": 914.4,
}


def parse_length_mm(value: Any) -> float | None:
    """Parse a Mechanical Quantity string like '0.002 [m]' into mm.

    A missing or unrecognized unit fails closed (returns ``None``) instead of
    silently assuming millimetres: Mechanical readbacks without a unit could
    be in the active length unit, so guessing would make size gates unreliable.
    Comma decimals are rejected as ambiguous (1,234 vs 1.234).
    """
    if not isinstance(value, str):
        return None
    match = _QTY.match(value)
    if not match:
        return None
    unit = (match.group(2) or "").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    if not unit:
        return None
    factor = _LENGTH_FACTORS.get(unit)
    if factor is None:
        return None
    number = float(match.group(1))
    if not math.isfinite(number):
        return None
    return number * factor


def parse_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text.split()[0])
        except (ValueError, IndexError):
            return None
        return number if math.isfinite(number) else None
    return None


def _close(actual: float | None, expected: float, *, rel: float = 1e-4, abs_floor: float = 1e-9) -> bool:
    return actual is not None and abs(actual - expected) <= max(abs_floor, rel * abs(expected))


def _int_list_or_none(value: Any) -> list[int] | None:
    """Parse a readback index list without ever raising.

    Only real integers are accepted (``bool`` is rejected).  Strings such as
    ``"1.0"``/``"abc"``, floats and ``None`` fail closed by returning ``None``
    so the caller can report an explicit error instead of crashing the report.
    """
    if not isinstance(value, list):
        return None
    parsed: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            return None
        parsed.append(int(item))
    return parsed


def check_case_mesh_controls(mesh_controls: Any) -> dict[str, Any]:
    """Validate the expected/readback pair written by ``mesh_script.py``.

    Any missing block, non-mapping structure, missing field, error marker or
    mismatch fails closed and is reported in ``errors``.
    """
    errors: list[str] = []
    checks: dict[str, Any] = {}
    if not isinstance(mesh_controls, Mapping):
        return {"ok": False, "checks": checks, "errors": ["缺少网格控制回读块 mesh_controls"]}
    expected = mesh_controls.get("expected")
    readback = mesh_controls.get("readback")
    if not isinstance(expected, Mapping):
        errors.append("mesh_controls.expected 缺失或不是 mapping")
    if not isinstance(readback, Mapping):
        errors.append("mesh_controls.readback 缺失或不是 mapping")
    if errors:
        return {"ok": False, "checks": checks, "errors": errors}

    expected_global = parse_number(expected.get("global_size_mm"))
    actual_global = parse_length_mm(readback.get("global_size"))
    global_ok = expected_global is not None and expected_global > 0.0 and _close(actual_global, expected_global)
    checks["global_size_ok"] = bool(global_ok)
    if not global_ok:
        errors.append(f"全局尺寸回读不一致: expected={expected_global!r} readback={readback.get('global_size')!r}")

    expected_adaptive = bool(expected.get("use_adaptive_sizing", False))
    adaptive_raw = readback.get("use_adaptive_sizing")
    adaptive_ok = adaptive_raw is not None and str(adaptive_raw).strip() == str(expected_adaptive)
    checks["use_adaptive_sizing_ok"] = bool(adaptive_ok)
    if not adaptive_ok:
        errors.append(f"UseAdaptiveSizing 回读不一致: expected={str(expected_adaptive)!r} readback={adaptive_raw!r}")

    expected_optimization = bool(expected.get("mesh_optimization", False))
    actual_optimization = str(readback.get("mesh_optimization", "")).strip()
    optimization_ok = True
    if expected_optimization:
        optimization_ok = actual_optimization == "True"
    elif actual_optimization == "True":
        optimization_ok = False
    checks["mesh_optimization_ok"] = bool(optimization_ok)
    if not optimization_ok:
        errors.append(f"MeshOptimization 回读不一致: expected={str(expected_optimization)!r} readback={actual_optimization!r}")

    expected_tq = parse_number(expected.get("target_quality"))
    if expected_tq is not None:
        actual_tq = parse_number(readback.get("target_quality"))
        tq_ok = _close(actual_tq, expected_tq, rel=1e-4, abs_floor=1e-6)
        checks["target_quality_ok"] = bool(tq_ok)
        if not tq_ok:
            errors.append(f"TargetQuality 回读不一致: expected={expected_tq!r} readback={readback.get('target_quality')!r}")

    expected_methods = expected.get("methods") if isinstance(expected.get("methods"), list) else None
    observed_methods = readback.get("methods") if isinstance(readback.get("methods"), list) else []
    methods_present = isinstance(expected.get("methods"), list)
    methods_ok = methods_present and len(observed_methods) == len(expected_methods or [])
    method_details: list[dict[str, Any]] = []
    if not methods_present:
        errors.append("mesh_controls.expected.methods 缺失或不是列表")
    for index, want in enumerate(expected_methods or []):
        observed_item = observed_methods[index] if index < len(observed_methods) else None
        if not isinstance(want, Mapping) or not isinstance(observed_item, Mapping):
            methods_ok = False
            errors.append(f"methods[{index}] 回读项缺失或格式错误")
            continue
        name = str(want.get("method", ""))
        enum_member, algorithm_member = METHOD_ENUMS.get(name, (None, None))
        rb = observed_item.get("readback") if isinstance(observed_item.get("readback"), Mapping) else {}
        actual_method = str(rb.get("method", "")).strip()
        method_ok = enum_member is not None and (actual_method == enum_member or actual_method.endswith("." + str(enum_member)))
        if algorithm_member is not None:
            actual_algorithm = str(rb.get("algorithm", "")).strip()
            algorithm_ok = actual_algorithm == algorithm_member or actual_algorithm.endswith("." + str(algorithm_member))
        else:
            algorithm_ok = True
        suppressed_ok = str(rb.get("suppressed", "")).strip() == "False"
        active_ok = str(rb.get("active", "")).strip() == "True"
        selected = observed_item.get("selected_entity_ids")
        location = rb.get("location_ids")
        selected_valid = (
            isinstance(selected, list)
            and bool(selected)
            and all(isinstance(x, int) and not isinstance(x, bool) for x in selected)
        )
        location_valid = (
            selected_valid
            and isinstance(location, list)
            and "location_ids_error" not in rb
            and all(isinstance(x, int) and not isinstance(x, bool) for x in location)
            and bool(location)
        )
        if want.get("scope") == "all" or observed_item.get("scope") == "all":
            # Mechanical may drop suppressed/inactive bodies from an all-bodies selection.
            location_ok = bool(
                location_valid
                and set(int(x) for x in location).issubset(set(int(x) for x in selected))
            )
        else:
            location_ok = bool(
                location_valid
                and sorted(int(x) for x in location) == sorted(int(x) for x in selected)
            )
        observed_body_indices = _int_list_or_none(observed_item.get("body_indices"))
        want_body_indices = _int_list_or_none(want.get("body_indices"))
        body_indices_error: str | None = None
        if observed_body_indices is None:
            body_indices_error = (
                f"methods[{index}].body_indices 回读缺失或含非整数值: "
                f"{observed_item.get('body_indices')!r}"
            )
        elif want_body_indices is None:
            body_indices_error = (
                f"methods[{index}] 期望的 body_indices 非法: {want.get('body_indices')!r}"
            )
        elif observed_body_indices != want_body_indices:
            body_indices_error = (
                f"methods[{index}].body_indices 回读不一致: "
                f"expected={want_body_indices!r} observed={observed_body_indices!r}"
            )
        body_indices_ok = (
            body_indices_error is None
            and observed_body_indices == want_body_indices
        )
        if body_indices_error is not None:
            errors.append(body_indices_error)
        scope_ok = (
            observed_item.get("scope") == (want.get("scope") or "body") and body_indices_ok
        )
        ok = bool(method_ok and algorithm_ok and suppressed_ok and active_ok and location_ok and scope_ok)
        method_details.append(
            {
                "index": index,
                "expected_method": name,
                "ok": ok,
                "method_ok": bool(method_ok),
                "algorithm_ok": bool(algorithm_ok),
                "suppressed_ok": bool(suppressed_ok),
                "active_ok": bool(active_ok),
                "scope_ok": bool(scope_ok),
                "location_ok": bool(location_ok),
                "body_indices_ok": bool(body_indices_ok),
                "body_indices": observed_body_indices,
                "body_indices_error": body_indices_error,
                "readback_method": actual_method,
                "readback_name": rb.get("name"),
                "readback_algorithm": rb.get("algorithm"),
                "selected_entity_ids": selected,
                "readback_location_ids": location,
            }
        )
        if not ok:
            methods_ok = False
            errors.append(f"methods[{index}] 控制回读不一致（method/algorithm/suppressed/active/location）")
    if observed_methods and not expected_methods:
        methods_ok = False
    checks["methods_ok"] = bool(methods_ok)

    expected_order = expected.get("element_order")
    if expected_order is not None:
        want = _ORDER_DISPLAY.get(str(expected_order))
        actual_order = str(readback.get("element_order", "")).strip()
        order_ok = want is not None and actual_order == want
        checks["element_order_ok"] = bool(order_ok)
        if not order_ok:
            errors.append(f"ElementOrder 回读不一致: expected={want!r} readback={actual_order!r}")

    expected_capture = expected.get("capture_curvature")
    if expected_capture is not None:
        actual_capture = str(readback.get("capture_curvature", "")).strip()
        capture_ok = actual_capture == str(bool(expected_capture))
        checks["capture_curvature_ok"] = bool(capture_ok)
        if not capture_ok:
            errors.append(
                f"CaptureCurvature 回读不一致: expected={str(bool(expected_capture))!r} readback={actual_capture!r}"
            )
        if expected_capture and expected.get("curvature_normal_angle_deg") is not None:
            want_angle = parse_number(expected.get("curvature_normal_angle_deg"))
            actual_angle = parse_number(readback.get("curvature_normal_angle"))
            angle_ok = want_angle is not None and _close(actual_angle, want_angle, rel=1e-4, abs_floor=1e-3)
            checks["curvature_angle_ok"] = bool(angle_ok)
            if not angle_ok:
                errors.append(
                    f"CurvatureNormalAngle 回读不一致: expected={want_angle!r} readback={readback.get('curvature_normal_angle')!r}"
                )

    expected_growth = expected.get("growth_rate")
    if expected_growth is not None:
        want_growth = parse_number(expected_growth)
        actual_growth = parse_number(readback.get("growth_rate"))
        growth_ok = want_growth is not None and _close(actual_growth, want_growth, rel=1e-4, abs_floor=1e-4)
        checks["growth_rate_ok"] = bool(growth_ok)
        if not growth_ok:
            errors.append(f"GrowthRate 回读不一致: expected={want_growth!r} readback={readback.get('growth_rate')!r}")

    expected_ref_raw = expected.get("refinements")
    expected_ref_present = isinstance(expected_ref_raw, list)
    expected_ref = expected_ref_raw if isinstance(expected_ref_raw, list) else []
    observed = readback.get("sizings") if isinstance(readback.get("sizings"), list) else []
    if not expected_ref_present:
        errors.append("mesh_controls.expected.refinements 缺失或不是列表")
    refinements_ok = expected_ref_present
    details: list[dict[str, Any]] = []
    if len(observed) != len(expected_ref):
        errors.append(
            f"局部 sizing 数量不一致: expected={len(expected_ref)} readback={len(observed)}"
        )
    for index, want in enumerate(expected_ref):
        observed_item = observed[index] if index < len(observed) else None
        if not isinstance(want, Mapping) or not isinstance(observed_item, Mapping):
            refinements_ok = False
            details.append({"index": index, "ok": False, "error": "expected/observed entry missing or not a mapping"})
            errors.append(f"refinements[{index}] 回读项缺失或格式错误")
            continue
        target = str(want.get("target", ""))
        want_ids = want.get("ids") if isinstance(want.get("ids"), list) else []
        selected = observed_item.get("selected_entity_ids")
        obs_readback = observed_item.get("readback") if isinstance(observed_item.get("readback"), Mapping) else {}
        selected_valid = (
            isinstance(selected, list)
            and all(isinstance(x, int) and not isinstance(x, bool) for x in selected)
            and list(selected) == [int(x) for x in want_ids]
        )
        target_ok = target in _SIZING_NAMES and observed_item.get("target") == target and selected_valid
        want_size = parse_number(want.get("size_mm"))
        actual_size = parse_length_mm(obs_readback.get("element_size"))
        size_ok = want_size is not None and _close(actual_size, want_size)
        want_behavior = str(want.get("behavior", "soft")).lower()
        behavior_ok = str(obs_readback.get("behavior", "")).strip().lower() == want_behavior
        name_ok = str(obs_readback.get("name", "")).strip() in _SIZING_NAMES.get(target, ())
        type_ok = str(obs_readback.get("type", "")).strip() == "ElementSize"
        suppressed_ok = str(obs_readback.get("suppressed", "")).strip() == "False"
        location = obs_readback.get("location_ids")
        location_before = obs_readback.get("location_ids_before_mesh")
        selected_sorted = sorted(int(x) for x in selected if isinstance(x, int) and not isinstance(x, bool))
        location_after_ok = (
            isinstance(location, list)
            and "location_ids_error" not in obs_readback
            and all(isinstance(x, int) and not isinstance(x, bool) for x in location)
            and sorted(int(x) for x in location) == selected_sorted
        )
        # v252 face sizing may read back Location.Ids as an empty list AFTER
        # GenerateMesh; the pre-mesh binding readback (stored by mesh_script)
        # is accepted as a fallback when the post-mesh list is empty.
        location_before_ok = (
            isinstance(location_before, list)
            and all(isinstance(x, int) and not isinstance(x, bool) for x in location_before)
            and sorted(int(x) for x in location_before) == selected_sorted
            and selected_sorted != []
        )
        location_ok = bool(location_after_ok or (isinstance(location, list) and len(location) == 0 and location_before_ok))
        ok = bool(target_ok and size_ok and behavior_ok and name_ok and type_ok and suppressed_ok and location_ok)
        details.append(
            {
                "index": index,
                "target": target,
                "ok": ok,
                "target_ok": bool(target_ok),
                "size_ok": bool(size_ok),
                "behavior_ok": bool(behavior_ok),
                "name_ok": bool(name_ok),
                "type_ok": bool(type_ok),
                "suppressed_ok": bool(suppressed_ok),
                "location_ok": bool(location_ok),
                "requested_size_mm": want_size,
                "readback_size_mm": actual_size,
                "requested_behavior": want_behavior,
                "readback_behavior": obs_readback.get("behavior"),
                "readback_name": obs_readback.get("name"),
                "readback_type": obs_readback.get("type"),
                "readback_suppressed": obs_readback.get("suppressed"),
                "selected_entity_ids": selected,
                "readback_location_ids": location,
                "readback_location_ids_before_mesh": location_before,
            }
        )
        if not ok:
            refinements_ok = False
            errors.append(f"refinements[{index}] 控制回读不一致（target/size/behavior/name/type/suppressed/location）")

    checks["refinements_ok"] = bool(
        refinements_ok and expected_ref_present and len(observed) == len(expected_ref)
    )
    checks["all_ok"] = bool(
        global_ok
        and adaptive_ok
        and checks.get("element_order_ok", True)
        and checks.get("capture_curvature_ok", True)
        and checks.get("curvature_angle_ok", True)
        and checks.get("growth_rate_ok", True)
        and checks.get("mesh_optimization_ok", True)
        and checks.get("target_quality_ok", True)
        and checks.get("methods_ok", True)
        and checks["refinements_ok"]
    )
    return {
        "ok": bool(checks["all_ok"]),
        "checks": checks,
        "errors": errors,
        "refinement_details": details,
        "method_details": method_details,
    }


__all__ = ["check_case_mesh_controls", "parse_length_mm", "parse_number"]
