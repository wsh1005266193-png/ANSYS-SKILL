from __future__ import annotations

import pytest

from cae_auto.meshing.backends.mechanical_study import _quality_progression
from cae_auto.meshing.common.quality import (
    evaluate_custom_exceedance,
    evaluate_native_quality,
    evaluate_quality_gates,
)

GATES = {
    "min_element_quality": 0.30,
    "min_average_element_quality": 0.70,
    "max_skewness": 0.85,
    "max_aspect_ratio": 5.0,
    "max_jacobian_ratio": 10.0,
    "require_mesh_nonempty": True,
}


def _metrics(eq_min: float = 0.35, eq_avg: float = 0.8, skew: float = 0.2, ar: float = 2.0, jac: float = 1.5) -> dict:
    return {
        "ElementQuality": {"minimum": eq_min, "maximum": 1.0, "average": eq_avg, "standard_deviation": 0.01},
        "Skewness": {"minimum": 0.0, "maximum": skew, "average": 0.1, "standard_deviation": 0.01},
        "AspectRatio": {"minimum": 1.0, "maximum": ar, "average": 1.2, "standard_deviation": 0.1},
        "JacobianRatio": {"minimum": 1.0, "maximum": jac, "average": 1.0, "standard_deviation": 0.0},
    }


def _native(eq_err: int = 0, skew_err: int = 0, ar_err: int = 0, warn_pct: float = 0.1) -> dict:
    def rec(err: int) -> dict:
        return {
            "count_failed": err,
            "warning_count": 0,
            "warning_percentage_failed": warn_pct,
        }
    return {
        "ElementQuality": rec(eq_err),
        "Skewness": rec(skew_err),
        "AspectRatio": rec(ar_err),
        "JacobianRatio": {"count_failed_error": "not supported"},
    }


def _custom(pct: float = 0.1) -> dict:
    return {
        "ElementQuality": {"threshold": 0.3, "applied_limit": 0.3, "warning_count": 1, "warning_percentage": pct},
        "Skewness": {"threshold": 0.85, "applied_limit": 0.85, "warning_count": 1, "warning_percentage": pct},
        "AspectRatio": {"threshold": 5.0, "applied_limit": 5.0, "warning_count": 1, "warning_percentage": pct},
    }


def test_native_quality_l1_and_l3() -> None:
    ok = evaluate_native_quality(_native(), check_warnings=True)
    assert ok["error_count_ok"] is True
    assert ok["warning_ok"] is True
    bad_err = evaluate_native_quality(_native(eq_err=2), check_warnings=False)
    assert bad_err["error_count_ok"] is False
    bad_warn = evaluate_native_quality(_native(warn_pct=1.5), check_warnings=True)
    assert bad_warn["error_count_ok"] is True
    assert bad_warn["warning_ok"] is False
    missing = evaluate_native_quality({}, check_warnings=True)
    assert missing["error_count_ok"] is False
    assert missing["warning_ok"] is False


def test_custom_exceedance_percent_units() -> None:
    ok = evaluate_custom_exceedance(_custom(pct=0.1041), max_fraction=0.01)
    assert ok["ok"] is True
    bad = evaluate_custom_exceedance(_custom(pct=1.5), max_fraction=0.01)
    assert bad["ok"] is False
    missing = evaluate_custom_exceedance({}, max_fraction=0.01)
    assert missing["ok"] is False
    err = _custom()
    err["Skewness"] = {"error": "setter boom"}
    assert evaluate_custom_exceedance(err)["ok"] is False


def test_custom_exceedance_rejects_unapplied_or_missing_threshold() -> None:
    unapplied = _custom(pct=0.1)
    unapplied["AspectRatio"]["applied_limit"] = 10.0
    result = evaluate_custom_exceedance(unapplied, max_fraction=0.01)
    assert result["ok"] is False
    assert any("applied_limit" in item and "AspectRatio" in item for item in result["errors"])

    missing_applied = _custom(pct=0.1)
    del missing_applied["Skewness"]["applied_limit"]
    missing_result = evaluate_custom_exceedance(missing_applied, max_fraction=0.01)
    assert missing_result["ok"] is False
    assert any("applied_limit" in item and "Skewness" in item for item in missing_result["errors"])

    unrestored = _custom(pct=0.1)
    unrestored["ElementQuality"]["restore_error"] = "old=0.3 restored=5.0"
    assert evaluate_custom_exceedance(unrestored)["ok"] is False


def test_strict_mode_keeps_six_checks_and_adds_native_l1_when_provided() -> None:
    mesh_stats = {"nodes": 100, "elements": 200}
    # P1-7: strict mode must not skip the L1 native error=0 check when the
    # ansys_quality_stats block is missing/empty (fail-closed).
    plain = evaluate_quality_gates(GATES, _metrics(), mesh_stats)
    assert plain["passed"] is False
    assert plain["gate_mode"] == "strict"
    names = [c["name"] for c in plain["checks"]]
    assert "element_quality_min" in names
    assert "native_error_count" in names
    plain_native = next(c for c in plain["checks"] if c["name"] == "native_error_count")
    assert plain_native["passed"] is False
    assert "ansys_quality_stats" in plain_native["detail"]

    with_native = evaluate_quality_gates(GATES, _metrics(), mesh_stats, native_stats=_native())
    assert with_native["passed"] is True
    assert "native_error_count" in [c["name"] for c in with_native["checks"]]

    strict_fail = evaluate_quality_gates(
        GATES, _metrics(eq_min=0.01), mesh_stats, native_stats=_native()
    )
    assert strict_fail["passed"] is False

    native_fail = evaluate_quality_gates(GATES, _metrics(), mesh_stats, native_stats=_native(ar_err=1))
    assert native_fail["passed"] is False
    assert any(c["name"] == "native_error_count" and not c["passed"] for c in native_fail["checks"])


@pytest.mark.parametrize("missing_native", [None, {}, [], "bad"])
def test_strict_missing_native_stats_fails_closed(missing_native) -> None:
    result = evaluate_quality_gates(
        GATES,
        _metrics(),
        {"nodes": 100, "elements": 200},
        native_stats=missing_native,
    )
    assert result["gate_mode"] == "strict"
    assert result["passed"] is False
    native_check = next(c for c in result["checks"] if c["name"] == "native_error_count")
    assert native_check["passed"] is False
    assert "fail-closed" in native_check["detail"]


def test_balanced_mode_uses_fractions_not_worst_element() -> None:
    mesh_stats = {"nodes": 100, "elements": 200}
    # worst-element strict thresholds would fail (EQ min 0.01, AR 20), but balanced
    # accepts native error=0 + warning<=1% + custom exceedance<=1%
    loose = _metrics(eq_min=0.01, ar=20.0)
    result = evaluate_quality_gates(
        GATES,
        loose,
        mesh_stats,
        native_stats=_native(warn_pct=0.5),
        custom_exceedance=_custom(pct=0.9),
        gate_mode="balanced",
    )
    assert result["passed"] is True
    names = [c["name"] for c in result["checks"]]
    assert "element_quality_min" not in names
    assert "native_warning_fraction" in names
    assert "custom_exceedance_fraction" in names

    bad_warn = evaluate_quality_gates(
        GATES,
        loose,
        mesh_stats,
        native_stats=_native(warn_pct=2.0),
        custom_exceedance=_custom(pct=0.5),
        gate_mode="balanced",
    )
    assert bad_warn["passed"] is False

    bad_custom = evaluate_quality_gates(
        GATES,
        loose,
        mesh_stats,
        native_stats=_native(warn_pct=0.5),
        custom_exceedance=_custom(pct=2.0),
        gate_mode="balanced",
    )
    assert bad_custom["passed"] is False

    missing_native = evaluate_quality_gates(
        GATES,
        loose,
        mesh_stats,
        native_stats=None,
        custom_exceedance=_custom(),
        gate_mode="balanced",
    )
    assert missing_native["passed"] is False

    missing_custom = evaluate_quality_gates(
        GATES,
        loose,
        mesh_stats,
        native_stats=_native(),
        custom_exceedance=None,
        gate_mode="balanced",
    )
    assert missing_custom["passed"] is False


def test_invalid_gate_mode_rejected() -> None:
    with pytest.raises(ValueError):
        evaluate_quality_gates(GATES, _metrics(), {"nodes": 1, "elements": 1}, gate_mode="loose")


def test_l4_quality_progression_flags_regressions_beyond_tolerance() -> None:
    runs = [
        {"level": "coarse", "metrics": _metrics(eq_min=0.80, eq_avg=0.90, skew=0.20, ar=2.0)},
        {"level": "medium", "metrics": _metrics(eq_min=0.79, eq_avg=0.90, skew=0.205, ar=2.05)},
        {"level": "fine", "metrics": _metrics(eq_min=0.78, eq_avg=0.90, skew=0.21, ar=2.1)},
    ]
    prog = _quality_progression(runs, tolerance=0.05)
    assert prog["enabled"] is True
    assert prog["ok"] is True
    assert prog["violations"] == []

    bad = [
        {"level": "coarse", "metrics": _metrics(eq_min=0.80)},
        {"level": "fine", "metrics": _metrics(eq_min=0.60)},
    ]
    prog_bad = _quality_progression(bad, tolerance=0.05)
    assert prog_bad["ok"] is False
    assert any(v["metric"] == "ElementQuality" for v in prog_bad["violations"])
    assert _quality_progression([{"level": "medium", "metrics": _metrics()}])["ok"] is None


def test_l4_quality_progression_ignores_small_max_metric_fluctuation() -> None:
    # P1-2: AR max 3.0 -> 3.2 (+6.7%) is normal worst-element noise and must not
    # be reported as a regression when the absolute change is below the floor.
    runs = [
        {"level": "coarse", "metrics": _metrics(eq_min=0.80, eq_avg=0.90, skew=0.20, ar=3.0)},
        {"level": "medium", "metrics": _metrics(eq_min=0.80, eq_avg=0.90, skew=0.205, ar=3.2)},
    ]
    prog = _quality_progression(runs, tolerance=0.05)
    assert prog["ok"] is True
    assert prog["violations"] == []
    assert "AspectRatio.maximum" in prog["absolute_tolerances"]


def test_l4_quality_progression_still_flags_large_regressions() -> None:
    runs = [
        {"level": "coarse", "metrics": _metrics(eq_min=0.80, eq_avg=0.90, skew=0.20, ar=2.0)},
        {"level": "fine", "metrics": _metrics(eq_min=0.85, eq_avg=0.90, skew=0.20, ar=5.0)},
    ]
    prog = _quality_progression(runs, tolerance=0.05)
    assert prog["ok"] is False
    assert any(
        v["metric"] == "AspectRatio" and v["field"] == "maximum"
        for v in prog["violations"]
    )

    eq_runs = [
        {"level": "coarse", "metrics": _metrics(eq_min=0.80)},
        {"level": "fine", "metrics": _metrics(eq_min=0.75)},
    ]
    eq_prog = _quality_progression(eq_runs, tolerance=0.05)
    assert eq_prog["ok"] is False
    assert any(v["metric"] == "ElementQuality" for v in eq_prog["violations"])
