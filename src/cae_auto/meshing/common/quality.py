"""Mesh quality gate validation and evaluation (ANSYS Mechanical volume metrics).

Metric names are the ones the v252 Mechanical ``MeshMetricType`` actually
exposes for a 3-D volume mesh (verified by live probe, see docs/MESHING.md):
ElementQuality, Skewness, AspectRatio, JacobianRatio. Mechanical's volume
mesh metric list has no OrthogonalQuality; ElementQuality is used as the
combined primary quality metric instead. Thresholds live in
``config/mesh_defaults.yaml`` per domain and are engineering starting points.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

GATE_KEYS = (
    "min_element_quality",
    "min_average_element_quality",
    "max_skewness",
    "max_aspect_ratio",
    "max_jacobian_ratio",
    "require_mesh_nonempty",
)
QUALITY_METRICS = ("ElementQuality", "Skewness", "AspectRatio", "JacobianRatio")
NATIVE_GATE_METRICS = ("ElementQuality", "Skewness", "AspectRatio")


def _require_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数，实际 {value!r}")
    return number


def validate_quality_gates(gates: Any, *, label: str = "quality_gates") -> dict[str, Any]:
    """Validate a complete gate mapping (all keys required, extra keys rejected)."""
    if not isinstance(gates, Mapping):
        raise ValueError(f"{label} 必须是 mapping，实际 {type(gates).__name__}")
    expected = set(GATE_KEYS)
    missing = sorted(expected - set(gates))
    extra = sorted(set(gates) - expected)
    if missing or extra:
        raise ValueError(f"{label} 键不完整: missing={missing} extra={extra}")
    out: dict[str, Any] = {}
    for key in ("min_element_quality", "min_average_element_quality", "max_skewness"):
        number = _require_number(gates[key], f"{label}.{key}")
        if not 0.0 <= number <= 1.0:
            raise ValueError(f"{label}.{key} 必须在 0..1，实际 {number}")
        out[key] = number
    for key in ("max_aspect_ratio", "max_jacobian_ratio"):
        number = _require_number(gates[key], f"{label}.{key}")
        if number < 1.0:
            raise ValueError(f"{label}.{key} 必须 >= 1，实际 {number}")
        out[key] = number
    flag = gates["require_mesh_nonempty"]
    if not isinstance(flag, bool):
        raise ValueError(f"{label}.require_mesh_nonempty 必须是布尔值")
    out["require_mesh_nonempty"] = flag
    return out


def merge_quality_gates(defaults: Mapping[str, Any], overrides: Any, *, label: str = "quality_gates") -> dict[str, Any]:
    """Merge spec overrides over domain defaults; unknown keys are rejected."""
    base = validate_quality_gates(defaults, label=f"{label}.defaults")
    if overrides is None:
        return base
    if not isinstance(overrides, Mapping):
        raise ValueError(f"{label} 覆盖项必须是 mapping")
    extra = sorted(set(overrides) - set(GATE_KEYS))
    if extra:
        raise ValueError(f"{label} 含未知键: {extra}；允许键 {list(GATE_KEYS)}")
    merged = dict(base)
    merged.update(overrides)
    return validate_quality_gates(merged, label=label)


def parse_metric_value(value: Any) -> float | None:
    """Parse a Mechanical metric readback such as '0.98', '90 [deg]', or float.

    Comma decimals (for example ``"0,98"``) are explicitly rejected and return
    ``None`` (fail-closed) instead of guessing a locale.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        token = value.strip().split()[0] if value.strip() else ""
        try:
            number = float(token)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def _valid_number(value: Any) -> float | None:
    """Only real finite numbers are accepted; bool is not a number here."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def normalize_mechanical_metrics(raw_metrics: Any) -> dict[str, dict[str, float | None]]:
    """Turn script JSON metric readbacks into numeric min/max/avg/std per metric.

    If the script reports which Mechanical MeshMetric was actually active
    (``rec['metric']``) and it differs from the requested key, values are
    discarded (all None) so a silently un-switched metric can never satisfy a
    gate under another name.  A metric record carrying an ``error`` is also
    discarded entirely (fail-closed) even if some numeric fields were read
    before the error.
    """
    empty = {
        "minimum": None,
        "maximum": None,
        "average": None,
        "standard_deviation": None,
    }
    result: dict[str, dict[str, float | None]] = {}
    if not isinstance(raw_metrics, Mapping):
        return result
    for name, rec in raw_metrics.items():
        if not isinstance(rec, Mapping):
            result[str(name)] = dict(empty)
            continue
        if rec.get("error"):
            result[str(name)] = dict(empty)
            continue
        reported = rec.get("metric")
        if reported is None or str(reported).strip() != str(name):
            # Missing or mismatched identity is fail-closed: never evaluate
            # numbers under a metric name the script did not confirm active.
            result[str(name)] = dict(empty)
            continue
        result[str(name)] = {
            "minimum": parse_metric_value(rec.get("minimum")),
            "maximum": parse_metric_value(rec.get("maximum")),
            "average": parse_metric_value(rec.get("average")),
            "standard_deviation": parse_metric_value(rec.get("standard_deviation")),
        }
    return result


def mechanical_metric_errors(raw_metrics: Any) -> dict[str, str]:
    """Return per-metric error strings recorded by the Mechanical script."""
    errors: dict[str, str] = {}
    if isinstance(raw_metrics, Mapping):
        for name, rec in raw_metrics.items():
            if isinstance(rec, Mapping) and rec.get("error"):
                errors[str(name)] = str(rec.get("error"))
    return errors


def _mesh_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        token = value.strip().split()[0] if value.strip() else ""
        try:
            number = float(token)
        except ValueError:
            return None
        if not math.isfinite(number) or not number.is_integer():
            return None
        return int(number)
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def evaluate_native_quality(
    native_stats: Any,
    *,
    max_warning_percent: float = 1.0,
    check_warnings: bool = False,
) -> dict[str, Any]:
    """L1/L3 checks over Mechanical native GetVolumeMeshQuality* readbacks.

    ``warning_percentage_failed`` is returned as a percent (0-100) by v252
    (live probe: AR warning 3/2882 -> 0.1041).  JacobianRatio native queries
    throw on this physics preference in v252, so only ElementQuality /
    Skewness / AspectRatio are required here.
    """
    errors: list[str] = []
    actual: dict[str, Any] = {}
    if not isinstance(native_stats, Mapping):
        return {
            "error_count_ok": False,
            "warning_ok": None,
            "errors": ["缺少 ansys_quality_stats"],
            "actual": {},
        }
    for name in NATIVE_GATE_METRICS:
        rec = native_stats.get(name)
        if not isinstance(rec, Mapping):
            errors.append(f"{name}: 缺少原生质量统计记录")
            actual[name] = None
            continue
        if rec.get("error"):
            errors.append(f"{name}: {rec.get('error')}")
        count = parse_metric_value(rec.get("count_failed"))
        if count is None:
            detail = rec.get("count_failed_error") or "count_failed 缺失或无法解析"
            errors.append(f"{name}: {detail}")
        elif count != 0:
            errors.append(f"{name}: count_failed={count}")
        warn_pct = parse_metric_value(rec.get("warning_percentage_failed"))
        warn_count = parse_metric_value(rec.get("warning_count"))
        if check_warnings and warn_pct is None:
            detail = rec.get("warning_percentage_failed_error") or "warning_percentage_failed 缺失或无法解析"
            errors.append(f"{name}: {detail}")
        actual[name] = {
            "count_failed": count,
            "warning_count": warn_count,
            "warning_percentage_pct": warn_pct,
        }
    error_count_ok = not errors
    warning_ok: bool | None = None
    if check_warnings:
        over: list[str] = []
        missing_warning = False
        for name in NATIVE_GATE_METRICS:
            entry = actual.get(name)
            if not isinstance(entry, Mapping) or entry.get("warning_percentage_pct") is None:
                missing_warning = True
                continue
            pct = float(entry["warning_percentage_pct"])
            if pct > float(max_warning_percent) + 1e-12:
                over.append(f"{name}={pct:.6g}%")
        warning_ok = bool(not missing_warning and not over)
        if over:
            errors.append("原生 warning 占比超限: " + ", ".join(over))
    return {
        "error_count_ok": error_count_ok,
        "warning_ok": warning_ok,
        "errors": errors,
        "actual": actual,
    }


def evaluate_custom_exceedance(
    custom_exceedance: Any,
    *,
    max_fraction: float = 0.01,
) -> dict[str, Any]:
    """L3 custom-threshold exceedance from temporary WarningLimit rewrite."""
    errors: list[str] = []
    actual: dict[str, Any] = {}
    if not isinstance(custom_exceedance, Mapping):
        return {"ok": False, "errors": ["缺少 custom_exceedance"], "actual": {}}
    for name in NATIVE_GATE_METRICS:
        rec = custom_exceedance.get(name)
        if not isinstance(rec, Mapping):
            errors.append(f"{name}: 缺少 custom_exceedance 记录")
            actual[name] = None
            continue
        if rec.get("error"):
            errors.append(f"{name}: {rec.get('error')}")
        if rec.get("restore_error"):
            errors.append(f"{name}: {rec.get('restore_error')}")
        threshold = parse_metric_value(rec.get("threshold"))
        applied = parse_metric_value(rec.get("applied_limit"))
        if applied is None:
            errors.append(f"{name}: applied_limit 缺失或无法解析（阈值是否生效未验证）")
        elif threshold is not None and abs(applied - threshold) > max(
            1e-12, 1e-9 * max(1.0, abs(threshold))
        ):
            errors.append(
                f"{name}: applied_limit {applied} != requested threshold {threshold}"
            )
        pct = parse_metric_value(rec.get("warning_percentage"))
        if pct is None:
            errors.append(f"{name}: warning_percentage 缺失或无法解析")
        elif pct / 100.0 > float(max_fraction) + 1e-12:
            errors.append(f"{name}: 超限占比 {pct / 100.0:.6g} > {max_fraction}")
        actual[name] = {
            "threshold": rec.get("threshold"),
            "applied_limit": rec.get("applied_limit"),
            "warning_percentage_pct": pct,
            "fraction": None if pct is None else pct / 100.0,
        }
    return {"ok": not errors, "errors": errors, "actual": actual}


def evaluate_quality_gates(
    gates: Mapping[str, Any],
    metrics: Mapping[str, Mapping[str, Any]],
    mesh_stats: Mapping[str, Any],
    *,
    native_stats: Any = None,
    custom_exceedance: Any = None,
    gate_mode: str = "strict",
    max_warning_percent: float = 1.0,
    max_custom_exceedance_fraction: float = 0.01,
) -> dict[str, Any]:
    """Evaluate gates against normalized metrics and mesh counts.

    ``strict`` (default) keeps the legacy 6 worst-element checks and always
    enforces L1 native error=0; missing ``ansys_quality_stats`` fails closed
    (the native check is never skipped).  ``balanced`` replaces the
    worst-element checks with native error=0 + native warning percentage <=
    max_warning_percent + custom-threshold exceedance fraction <=
    max_custom_exceedance_fraction. Missing/unparsable values fail closed.
    """
    validated = validate_quality_gates(gates)
    if gate_mode not in ("strict", "balanced"):
        raise ValueError(f"gate_mode 必须是 strict 或 balanced，实际 {gate_mode!r}")
    checks: list[dict[str, Any]] = []

    def add(name: str, actual: Any, comparator: str, threshold: Any, passed: bool, detail: str = "") -> None:
        checks.append(
            {
                "name": name,
                "actual": actual,
                "comparator": comparator,
                "threshold": threshold,
                "passed": bool(passed),
                "detail": detail,
            }
        )

    nodes = _mesh_count(mesh_stats.get("nodes"))
    elements = _mesh_count(mesh_stats.get("elements"))
    nonempty_ok = bool(nodes is not None and elements is not None and nodes > 0 and elements > 0)
    if validated["require_mesh_nonempty"]:
        add("mesh_nonempty", {"nodes": nodes, "elements": elements}, ">", 0, nonempty_ok, "" if nonempty_ok else "节点/单元缺失或为 0")
    else:
        add("mesh_nonempty", {"nodes": nodes, "elements": elements}, ">", 0, True, "gate disabled")

    eq = metrics.get("ElementQuality") or {}
    eq_min = _valid_number(eq.get("minimum"))
    eq_avg = _valid_number(eq.get("average"))
    skew = _valid_number((metrics.get("Skewness") or {}).get("maximum"))
    aspect = _valid_number((metrics.get("AspectRatio") or {}).get("maximum"))
    jac = _valid_number((metrics.get("JacobianRatio") or {}).get("maximum"))

    if gate_mode == "strict":
        add(
            "element_quality_min",
            eq_min,
            ">=",
            validated["min_element_quality"],
            eq_min is not None and eq_min >= validated["min_element_quality"],
            "" if eq_min is not None else "ElementQuality 指标缺失或无法解析",
        )
        add(
            "element_quality_average",
            eq_avg,
            ">=",
            validated["min_average_element_quality"],
            eq_avg is not None and eq_avg >= validated["min_average_element_quality"],
            "" if eq_avg is not None else "ElementQuality 指标缺失或无法解析",
        )
        add(
            "skewness_max",
            skew,
            "<=",
            validated["max_skewness"],
            skew is not None and skew <= validated["max_skewness"],
            "" if skew is not None else "Skewness 指标缺失或无法解析",
        )
        add(
            "aspect_ratio_max",
            aspect,
            "<=",
            validated["max_aspect_ratio"],
            aspect is not None and aspect <= validated["max_aspect_ratio"],
            "" if aspect is not None else "AspectRatio 指标缺失或无法解析",
        )
        add(
            "jacobian_ratio_max",
            jac,
            "<=",
            validated["max_jacobian_ratio"],
            jac is not None and jac <= validated["max_jacobian_ratio"],
            "" if jac is not None else "JacobianRatio 指标缺失或无法解析",
        )

    if isinstance(native_stats, Mapping) and native_stats:
        native_result = evaluate_native_quality(
            native_stats,
            max_warning_percent=max_warning_percent,
            check_warnings=(gate_mode == "balanced"),
        )
        add(
            "native_error_count",
            native_result.get("actual"),
            "==",
            0,
            bool(native_result.get("error_count_ok")),
            "; ".join(native_result.get("errors") or []) if not native_result.get("error_count_ok") else "",
        )
        if gate_mode == "balanced":
            add(
                "native_warning_fraction",
                native_result.get("actual"),
                "<=",
                float(max_warning_percent),
                bool(native_result.get("warning_ok")),
                "; ".join(native_result.get("errors") or []) if not native_result.get("warning_ok") else "",
            )
            custom_result = evaluate_custom_exceedance(
                custom_exceedance, max_fraction=max_custom_exceedance_fraction
            )
            add(
                "custom_exceedance_fraction",
                custom_result.get("actual"),
                "<=",
                float(max_custom_exceedance_fraction),
                bool(custom_result.get("ok")),
                "; ".join(custom_result.get("errors") or []) if not custom_result.get("ok") else "",
            )
    else:
        # Both modes fail closed when the native stats are missing/empty: the
        # L1 error=0 check must never be silently skipped (strict would otherwise
        # accept a mesh with failing elements when an old/truncated result has
        # no ansys_quality_stats block).
        add(
            "native_error_count",
            None,
            "==",
            0,
            False,
            f"{gate_mode} 模式缺少 ansys_quality_stats，无法验证原生 error=0（fail-closed）",
        )
        if gate_mode == "balanced":
            add(
                "native_warning_fraction",
                None,
                "<=",
                float(max_warning_percent),
                False,
                "balanced 模式缺少 ansys_quality_stats，无法评估原生 warning 占比",
            )
            custom_result = evaluate_custom_exceedance(
                custom_exceedance, max_fraction=max_custom_exceedance_fraction
            )
            add(
                "custom_exceedance_fraction",
                custom_result.get("actual"),
                "<=",
                float(max_custom_exceedance_fraction),
                bool(custom_result.get("ok")),
                "; ".join(custom_result.get("errors") or []) if not custom_result.get("ok") else "",
            )

    failed = sum(1 for c in checks if not c["passed"])
    return {"passed": failed == 0, "failed_count": failed, "checks": checks, "gate_mode": gate_mode}
