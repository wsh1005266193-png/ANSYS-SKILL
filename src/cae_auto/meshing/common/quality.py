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
    """Parse a Mechanical metric readback such as '0.98', '90 [deg]', or float."""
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


def evaluate_quality_gates(
    gates: Mapping[str, Any],
    metrics: Mapping[str, Mapping[str, Any]],
    mesh_stats: Mapping[str, Any],
) -> dict[str, Any]:
    """Evaluate gates against normalized metrics and mesh counts.

    Returns a JSON-serializable dict: passed, failed_count, checks. Missing or
    unparsable metric values fail the associated check (never silently pass).
    """
    validated = validate_quality_gates(gates)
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
    failed = sum(1 for c in checks if not c["passed"])
    return {"passed": failed == 0, "failed_count": failed, "checks": checks}
