from __future__ import annotations

import math

import pytest

import cae_auto.gci as gci_module
from cae_auto.gci import (
    classify_and_order,
    effective_refinement_ratio,
    evaluate_metric_gci,
    metric_role,
    summarize_gci,
)


def test_nasa_three_grid_vector() -> None:
    # NASA GRC example: fine->coarse values (0.97050, 0.96854, 0.96178), r=2
    rec = evaluate_metric_gci(
        [0.96178, 0.96854, 0.97050],
        [2.0, 1.0, 0.5],
        None,
        p_theory=2.0,
        tolerance=0.05,
        role="primary",
    )
    assert rec["convergence_type"] == "monotonic_convergence"
    assert rec["observed_order_p"] == pytest.approx(1.7861696, rel=1e-6)
    assert rec["gci_fine_pct"] == pytest.approx(0.103083, rel=1e-4)
    assert rec["gci_mid_pct"] == pytest.approx(0.356249, rel=1e-4)
    assert rec["asymptotic_ratio"] == pytest.approx(1.002024, rel=1e-4)
    assert rec["extrapolated_value"] == pytest.approx(0.9713003, rel=1e-5)
    assert rec["verdict"] == "pass"


def test_nonuniform_r_iteration_recovers_analytic_order() -> None:
    h = [2.24, 1.4, 1.0]  # coarse -> fine
    values = [100.0 + 0.1 * x * x for x in h]
    rec = evaluate_metric_gci(values, h, None, p_theory=2.0, tolerance=0.05)
    assert rec["observed_order_p"] == pytest.approx(2.0, abs=1e-6)
    direct = math.log((values[0] - values[1]) / (values[1] - values[2])) / math.log(1.4)
    assert abs(rec["observed_order_p"] - direct) > 0.1
    assert rec["r_source"] == "nominal"
    assert rec["verdict"] == "pass"


def test_effective_refinement_ratio_uses_elements() -> None:
    n = [1000, 8000, 64000]  # coarse -> fine; doubling r in 3D
    rec = evaluate_metric_gci(
        [100.0, 102.0, 102.5],
        [4.0, 2.0, 1.0],
        n,
        p_theory=2.0,
        tolerance=0.05,
    )
    assert rec["r_source"] == "elements"
    assert rec["r21_effective"] == pytest.approx(2.0)
    assert rec["r32_effective"] == pytest.approx(2.0)
    assert effective_refinement_ratio(1000, 8000) == pytest.approx(2.0)
    assert effective_refinement_ratio(0, 10) is None


def test_two_level_assumed_order_never_pass() -> None:
    rec = evaluate_metric_gci([10.0, 10.1], [2.0, 1.0], None, p_theory=1.0, tolerance=0.05)
    assert rec["p_source"] == "assumed"
    assert rec["fs"] == 3.0
    assert rec["asymptotic_ratio"] is None
    assert rec["verdict"] == "warn"
    assert "two_level_assumed_order" in rec["reasons"]


def test_monotonic_divergence_fails_with_negative_order() -> None:
    # coarse 1.0, mid 1.2, fine 1.3 -> eps21=0.1, eps32=-0.2? choose sequence with 0<rho<1
    order = classify_and_order(1.3, 1.2, 1.1, 2.0, 2.0)  # eps21=-0.1, eps32=-0.1 -> rho=1 degenerate
    assert order["type"] == "non_asymptotic"
    # increasing increments: fine=1.0, mid=1.1, coarse=1.3 => eps21=0.1, eps32=0.2 -> rho? 2 -> converging;
    # divergence: fine=1.0, mid=1.3, coarse=1.35 => eps21=0.3, eps32=0.05 -> rho=0.1667
    div = classify_and_order(1.0, 1.3, 1.35, 2.0, 2.0)
    assert div["type"] == "monotonic_divergence"
    assert div["p_status"] == "negative"
    rec = evaluate_metric_gci([1.35, 1.3, 1.0], [2.0, 1.0, 0.5], None, p_theory=2.0)
    assert rec["verdict"] == "fail"
    assert rec["gci_fine_pct"] is None


def test_oscillatory_convergence_can_warn_but_not_pass() -> None:
    order = classify_and_order(1.0, 1.2, 0.9, 2.0, 2.0)  # eps21=0.2, eps32=-0.3 -> rho=-1.5
    assert order["type"] == "oscillatory_convergence"
    assert order["p"] is not None and order["p"] > 0
    rec = evaluate_metric_gci([0.9, 1.2, 1.0], [2.0, 1.0, 0.5], None, p_theory=2.0, tolerance=1.0)
    assert rec["verdict"] in ("warn", "fail")
    assert rec["verdict"] != "pass"
    assert "oscillatory_convergence" in rec["reasons"]


def test_gci_exceeds_tolerance_fails() -> None:
    rec = evaluate_metric_gci([10.0, 11.0, 11.2], [2.0, 1.0, 0.5], None, p_theory=2.0, tolerance=0.001)
    assert rec["gci_fine_pct"] > 100 * 0.001
    assert rec["verdict"] == "fail"
    assert "gci_exceeds_tolerance" in rec["reasons"]


def test_crosses_zero_warns() -> None:
    rec = evaluate_metric_gci([-1.0, 0.5, 0.7], [2.0, 1.0, 0.5], None, p_theory=2.0, tolerance=10.0)
    assert rec["crosses_zero"] is True
    assert rec["verdict"] == "warn"
    assert "crosses_zero" in rec["reasons"]


def test_zero_change_warns_and_does_not_fail() -> None:
    rec = evaluate_metric_gci([5.0, 5.0, 5.0], [2.0, 1.0, 0.5], None, p_theory=2.0)
    assert rec["convergence_type"] == "zero_change"
    assert rec["gci_fine_pct"] == 0.0
    assert rec["extrapolated_value"] == 5.0
    assert rec["verdict"] == "warn"
    assert "zero_change" in rec["reasons"]


def test_missing_or_non_finite_inputs_unknown() -> None:
    rec = evaluate_metric_gci([1.0], [1.0], None, p_theory=2.0)
    assert rec["verdict"] == "unknown"
    rec2 = evaluate_metric_gci([1.0, float("nan"), 2.0], [2.0, 1.0, 0.5], None)
    assert rec2["verdict"] == "unknown"
    rec3 = evaluate_metric_gci([0.0, 0.0, 0.0], [2.0, 1.0, 0.5], None)
    assert rec3["verdict"] in ("fail", "unknown")


def test_classify_and_order_uniform_keys_and_no_dead_p_min() -> None:
    # P2-1: P_MIN is dead and removed; every branch must expose the same keys
    # including rho so consumers never hit KeyError.
    assert not hasattr(gci_module, "P_MIN")
    expected_keys = {"type", "monotonic", "p", "p_status", "rho", "iterations"}
    cases = [
        (float("nan"), 1.0, 2.0, 2.0, 2.0),  # invalid_input
        (5.0, 5.0, 5.0, 2.0, 2.0),  # zero_change
        (1.0, 1.0, 2.0, 2.0, 2.0),  # eps21_zero
        (1.0, 1.2, 1.1, 2.0, 2.0),  # oscillatory_divergence
        (1.0, 1.3, 1.35, 2.0, 2.0),  # monotonic_divergence
        (1.0, 1.2, 0.9, 2.0, 2.0),  # oscillatory_convergence
        (0.97050, 0.96854, 0.96178, 2.0, 2.0),  # monotonic_convergence
    ]
    for args in cases:
        record = classify_and_order(*args)
        assert set(record) == expected_keys, record
        assert "rho" in record

    degenerate = classify_and_order(1.0, 2.0, 1.0, 2.0, 2.0)
    assert degenerate["p_status"] == "rho_degenerate"
    assert set(degenerate) == expected_keys
    nonfinite_rho = classify_and_order(1.0, float("nan"), 2.0, 2.0, 2.0)
    assert nonfinite_rho["rho"] is None
    assert set(nonfinite_rho) == expected_keys


def test_zero_scale_is_fail_closed_for_both_two_and_three_levels() -> None:
    # P2-2: all-zero scale semantics unified as fail (zero_change remains warn,
    # tested separately below).
    two = evaluate_metric_gci([0.0, 0.0], [2.0, 1.0], None, p_theory=2.0)
    assert two["verdict"] == "fail"
    assert "zero_scale" in two["reasons"]
    three = evaluate_metric_gci([0.0, 0.0, 0.0], [2.0, 1.0, 0.5], None, p_theory=2.0)
    assert three["verdict"] == "fail"
    assert "zero_scale" in three["reasons"]


def test_p_out_of_band_warns_with_flag_not_fail() -> None:
    # P2-3: observed p=0.8 is outside [0.5*2, 2*2]; stays warn but is explicit.
    # Oberkampf & Roy recipe (research review §1): the record must also
    # escalate the safety factor to Fs=3.0 instead of the 3-grid Fs=1.25.
    values = [10 + 4**0.8, 10 + 2**0.8, 11.0]
    rec = evaluate_metric_gci(values, [4.0, 2.0, 1.0], None, p_theory=2.0, tolerance=10.0)
    assert rec["observed_order_p"] == pytest.approx(0.8, abs=1e-6)
    assert rec["p_in_expected_band"] is False
    assert "p_out_of_reasonable_band" in rec["reasons"]
    assert rec["verdict"] == "warn"
    assert rec["fs"] == 3.0
    assert rec["fs_escalated"] is True


def test_p_out_of_band_escalation_overrides_lower_requested_fs() -> None:
    # The escalation must be independent of the caller-requested fs_multi:
    # both 1.25 and 3.0 requests land on Fs=3.0 with identical GCI numbers,
    # and a more conservative request (5.0) is never loosened.
    values = [10 + 4**0.8, 10 + 2**0.8, 11.0]
    rec_125 = evaluate_metric_gci(
        values, [4.0, 2.0, 1.0], None, p_theory=2.0, tolerance=10.0, fs_multi=1.25
    )
    rec_300 = evaluate_metric_gci(
        values, [4.0, 2.0, 1.0], None, p_theory=2.0, tolerance=10.0, fs_multi=3.0
    )
    rec_500 = evaluate_metric_gci(
        values, [4.0, 2.0, 1.0], None, p_theory=2.0, tolerance=10.0, fs_multi=5.0
    )
    for rec in (rec_125, rec_300):
        assert rec["fs"] == 3.0
        assert rec["fs_escalated"] is True
        assert rec["gci_fine_pct"] == pytest.approx(rec_125["gci_fine_pct"])
    # A more conservative request wins numerically (max(fs_multi, 3.0)) and is
    # still flagged as already-conservative so no layer may "recompute" it
    # down to 3.0.
    assert rec_500["fs"] == 5.0
    assert rec_500["fs_escalated"] is True
    assert rec_500["gci_fine_pct"] > rec_125["gci_fine_pct"]


def test_in_band_p_keeps_requested_fs_and_no_escalation() -> None:
    # NASA/Celik three-grid example: p=1.7862 stays inside [1.0, 4.0], so the
    # base 3-grid Fs=1.25 must survive untouched (no spurious escalation).
    rec = evaluate_metric_gci(
        [0.96178, 0.96854, 0.97050],
        [2.0, 1.0, 0.5],
        None,
        p_theory=2.0,
        tolerance=0.05,
        role="primary",
    )
    assert rec["p_in_expected_band"] is True
    assert "p_out_of_reasonable_band" not in rec["reasons"]
    assert rec["fs"] == 1.25
    assert rec["fs_escalated"] is False
    assert rec["verdict"] == "pass"


def test_small_fine_value_uses_scale_normalizer_and_warns() -> None:
    # P2-4: |phi1| ~ 0 falls back to scale normalizer; result must not pass.
    rec = evaluate_metric_gci(
        [4.0, 1.0, 1e-12], [4.0, 2.0, 1.0], None, p_theory=2.0, tolerance=10.0
    )
    assert rec["normalizer"] == "scale"
    assert "normalization_fallback" in rec["reasons"]
    assert rec["gci_fine_pct"] is not None
    assert rec["verdict"] in ("warn", "fail")
    assert rec["verdict"] != "pass"


def test_summarize_roles_and_grade() -> None:
    assert metric_role("max_total_deformation_m") == "primary"
    assert metric_role("max_equivalent_stress_Pa") == "diagnostic"
    assert metric_role("strain_energy_J") == "primary"
    assert metric_role("modal_frequency_1_Hz") == "primary"
    assert metric_role("reaction_total_N") == "primary"
    assert metric_role("some_other_metric") == "secondary"

    by_metric = {
        "max_total_deformation_m": {"role": "primary", "verdict": "pass", "reasons": [], "gci_fine_pct": 1.0, "observed_order_p": 2.0},
        "strain_energy_J": {"role": "secondary", "verdict": "warn", "reasons": ["x"], "gci_fine_pct": 2.0},
        "max_equivalent_stress_Pa": {"role": "diagnostic", "verdict": "fail", "reasons": ["stress"], "gci_fine_pct": 30.0},
    }
    summary = summarize_gci(by_metric)
    assert summary["grade"] == "pass"
    assert summary["gci_converged"] is True
    # V&V wording (research review §2): GCI covers discretization uncertainty
    # only — never model/material/load error — and the scope must be explicit.
    assert summary["uncertainty_scope"] == "discretization_only"
    assert summary["primary_metrics"] == ["max_total_deformation_m"]
    assert summary["secondary_metrics"] == ["strain_energy_J"]
    assert summary["diagnostic_metrics"] == ["max_equivalent_stress_Pa"]
    assert summary["max_gci_fine_pct"] == 30.0
    assert summary["worst_primary_metric"] == "max_total_deformation_m"

    only_diag = summarize_gci({"max_equivalent_stress_Pa": {"role": "diagnostic", "verdict": "fail"}})
    assert only_diag["grade"] == "unknown"
    assert only_diag["gci_converged"] is None
    assert only_diag["uncertainty_scope"] == "discretization_only"
    empty = summarize_gci({})
    assert empty["grade"] == "unknown"
    assert empty["uncertainty_scope"] == "discretization_only"
