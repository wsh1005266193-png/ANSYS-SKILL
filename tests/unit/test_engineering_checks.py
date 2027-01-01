"""B-05 engineering sanity checks: protocol, static/thermal/dynamic families."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.engineering_checks import (
    check_fatigue_binding,
    check_harmonic_inputs,
    check_modal_mass_participation,
    check_rv_modal_coverage,
    check_static_face_conflicts,
    check_static_reaction_balance,
    check_thermal_boundary,
    check_thermal_energy_balance,
    check_thermal_temperature_range,
    check_transient_resolution,
    evaluate_engineering_checks,
)


def test_static_reaction_balance_pass_fail_and_unverified() -> None:
    snapshot = {
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [
            {"type": "force", "target": "face:F_load", "vector_N": [0.0, 40.0, 0.0]},
            {"type": "force", "target": "face:F_load", "vector_N": [0.0, 60.0, 0.0]},
        ],
        "selection_rules": {
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "face:F_load": {"mode": "face_ids", "ids": [2]},
        },
    }
    passed = check_static_reaction_balance(
        snapshot, {"reaction_total_N": 100.5}
    )
    assert passed["status"] == "pass"
    assert passed["blocks_adoption"] is True
    assert passed["observed"]["expected_reaction_N"] == pytest.approx(100.0)
    assert passed["observed"]["relative_deviation"] == pytest.approx(0.005, rel=0.01)

    failed = check_static_reaction_balance(snapshot, {"reaction_total_N": 200.0})
    assert failed["status"] == "fail"
    assert failed["blocks_adoption"] is True

    missing = check_static_reaction_balance(snapshot, {})
    assert missing["status"] == "unverified"
    assert "reaction_total" in missing["message"]

    # pressure-only expected resultant cannot be derived offline -> unverified
    pressure_snapshot = {
        **snapshot,
        "loads": [{"type": "pressure", "target": "face:F_load", "value_Pa": 1000.0}],
    }
    pressure = check_static_reaction_balance(
        pressure_snapshot, {"reaction_total_N": 10.0}, inventory={"bodies": []}
    )
    assert pressure["status"] == "unverified"
    assert "压力" in pressure["message"]

    # gravity resultant uses inventory body mass
    gravity_snapshot = {
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [],
        "gravity": {"direction": [0.0, -1.0, 0.0], "acceleration_m_s2": 9.80665},
        "materials": [{"target": "body:beam"}],
        "selection_rules": {
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "body:beam": {"mode": "body_ids", "ids": [0]},
        },
    }
    inventory = {"bodies": [{"index": 0, "mass": "2.0 [kg]", "faces": []}]}
    expected = 2.0 * 9.80665
    gravity_pass = check_static_reaction_balance(
        gravity_snapshot, {"reaction_total_N": expected}, inventory=inventory
    )
    assert gravity_pass["status"] == "pass"
    assert gravity_pass["observed"]["expected_reaction_N"] == pytest.approx(expected)
    gravity_fail = check_static_reaction_balance(
        gravity_snapshot, {"reaction_total_N": expected * 2}, inventory=inventory
    )
    assert gravity_fail["status"] == "fail"


def test_static_face_constraints_checks_empty_missing_and_overlap() -> None:
    ok_snapshot = {
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0, 1, 0]}],
        "selection_rules": {
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "face:F_load": {"mode": "face_ids", "ids": [2]},
        },
    }
    assert check_static_face_conflicts(ok_snapshot)["status"] == "pass"

    overlap = json.loads(json.dumps(ok_snapshot))
    overlap["loads"][0]["target"] = "face:F_fixed"
    overlap_result = check_static_face_conflicts(overlap)
    assert overlap_result["status"] == "warn"
    assert overlap_result["blocks_adoption"] is False

    empty_supports = {**ok_snapshot, "supports": []}
    assert check_static_face_conflicts(empty_supports)["status"] == "fail"

    missing_rule = {**ok_snapshot, "selection_rules": {"face:F_fixed": {"mode": "face_ids", "ids": [1]}}}
    assert check_static_face_conflicts(missing_rule)["status"] == "fail"


def test_thermal_boundary_temperature_and_energy_balance() -> None:
    thermal = {
        "thermal": {
            "sources": [{"target": "body:beam", "power_W": 10.0}],
            "ambient_C": 25.0,
        },
        "selection_rules": {"body:beam": {"mode": "body_ids", "ids": [0]}},
    }
    boundary = check_thermal_boundary(thermal, route="steady_thermal")
    assert boundary["status"] == "pass"
    assert check_thermal_boundary(
        {"thermal": {"sources": []}}, route="steady_thermal"
    )["status"] == "fail"
    missing_rule = {**thermal, "selection_rules": {}}
    assert check_thermal_boundary(missing_rule, route="steady_thermal")["status"] == "fail"

    temps = {"min_temperature_C": 25.0, "max_temperature_C": 53.0, "avg_temperature_C": 40.0}
    assert check_thermal_temperature_range(temps)["status"] == "pass"
    assert check_thermal_temperature_range(
        {"min_temperature_C": 60.0, "max_temperature_C": 50.0}
    )["status"] == "fail"
    assert check_thermal_temperature_range(
        {"min_temperature_C": -300.0, "max_temperature_C": 10.0}
    )["status"] == "fail"
    assert check_thermal_temperature_range({})["status"] == "unverified"

    unverified = check_thermal_energy_balance(thermal, temps, {}, {})
    assert unverified["status"] == "unverified"
    assert "能量平衡" in unverified["message"] or "热能平衡" in unverified["message"]
    passed = check_thermal_energy_balance(
        thermal, temps, {}, {"heat_balance_W": 10.2}
    )
    assert passed["status"] == "pass"
    failed = check_thermal_energy_balance(
        thermal, temps, {}, {"heat_balance_W": 20.0}
    )
    assert failed["status"] == "fail"


def test_rv_modal_coverage_and_srs_harmonic_band() -> None:
    rv_snapshot = {
        "random_vibration": {
            "direction": "Z",
            "psd": [
                {"frequency_Hz": 20.0, "psd_g2_Hz": 0.002},
                {"frequency_Hz": 2000.0, "psd_g2_Hz": 0.01},
            ],
            "maximum_modes": 6,
        }
    }
    insufficient = check_rv_modal_coverage(
        rv_snapshot, {"modal_frequencies_hz": [100.0, 500.0, 1000.0]}
    )
    assert insufficient["status"] == "warn"
    assert insufficient["blocks_adoption"] is True
    passed = check_rv_modal_coverage(
        rv_snapshot, {"modal_frequencies_hz": [500.0, 3500.0]}
    )
    assert passed["status"] == "pass"
    unverified = check_rv_modal_coverage(rv_snapshot, {})
    assert unverified["status"] == "unverified"

    srs_snapshot = {
        "shock": {
            "kind": "srs",
            "direction": "Z",
            "spectrum": [
                {"frequency_Hz": 20.0, "acceleration_g": 1.0},
                {"frequency_Hz": 2000.0, "acceleration_g": 5.0},
            ],
        }
    }
    srs_warn = evaluate_engineering_checks(
        case_snapshot=srs_snapshot,
        outcome={"metrics": {"modal_frequencies_hz": [500.0]}},
        route="response_spectrum_srs",
    )
    srs_check = next(item for item in srs_warn if item["check_id"] == "srs.frequency_band")
    assert srs_check["status"] == "warn"
    srs_pass = evaluate_engineering_checks(
        case_snapshot=srs_snapshot,
        outcome={"metrics": {"modal_frequencies_hz": [5000.0]}},
        route="response_spectrum_srs",
    )
    assert next(item for item in srs_pass if item["check_id"] == "srs.frequency_band")["status"] == "pass"

    harmonic_snapshot = {
        "harmonic_response": {
            "excitation": {"type": "force", "target": "face:F_load", "amplitude": 10.0, "phase_deg": 0.0},
            "frequency_range": {"start_Hz": 20.0, "end_Hz": 500.0, "points": 51},
            "damping_ratio": 0.02,
        }
    }
    harmonic_ok = check_harmonic_inputs(
        harmonic_snapshot, {"harmonic_peak_frequency_Hz": 120.0}
    )
    assert harmonic_ok is not None and harmonic_ok["status"] == "pass"
    missing_peak = check_harmonic_inputs(harmonic_snapshot, {})
    assert missing_peak is not None and missing_peak["status"] == "unverified"


def test_transient_resolution_and_fatigue_binding() -> None:
    good = {
        "transient_structural": {
            "method": "msup",
            "end_time_s": 10.0,
            "time_step_s": 0.5,
            "damping_ratio": 0.02,
            "excitation": {
                "type": "force",
                "target": "face:F_load",
                "history": [
                    {"time_s": 0.0, "value": 0.0},
                    {"time_s": 1.0, "value": 10.0},
                    {"time_s": 10.0, "value": 0.0},
                ],
            },
        }
    }
    good_check = check_transient_resolution(good)
    assert good_check is not None and good_check["status"] == "pass"

    coarse = json.loads(json.dumps(good))
    coarse["transient_structural"]["time_step_s"] = 2.0
    coarse_check = check_transient_resolution(coarse)
    assert coarse_check is not None and coarse_check["status"] == "warn"
    assert any("too_few_steps" in item or "coarser" in item for item in coarse_check["observed"]["issues"])

    invalid = json.loads(json.dumps(good))
    invalid["transient_structural"]["excitation"]["history"][-1]["time_s"] = 20.0
    invalid_check = check_transient_resolution(invalid)
    assert invalid_check is not None and invalid_check["status"] == "fail"

    fatigue = {
        "fatigue": {
            "method": "stress_life",
            "sn_curve": [
                {"stress_amplitude_Pa": 1.0e9, "cycles": 1.0e4},
                {"stress_amplitude_Pa": 5.0e8, "cycles": 1.0e6},
            ],
            "loading_type": "fully_reversed",
            "stress_component": "signed_von_mises",
            "scale_factor": 1.0,
        }
    }
    fatigue_ok = check_fatigue_binding(fatigue, "static_fatigue")
    assert fatigue_ok is not None and fatigue_ok["status"] == "pass"
    fatigue_missing = check_fatigue_binding({}, "static_fatigue")
    assert fatigue_missing is not None and fatigue_missing["status"] == "unverified"
    assert check_fatigue_binding({}, "static_loads") is None


def test_evaluate_protocol_shape_for_static_and_thermal() -> None:
    snapshot = {
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0, 100, 0]}],
        "selection_rules": {
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "face:F_load": {"mode": "face_ids", "ids": [2]},
        },
        "acceptance": {"limits": {"max_equivalent_stress_Pa": 2.0e8}},
    }
    checks = evaluate_engineering_checks(
        case_snapshot=snapshot,
        outcome={"metrics": {"reaction_total_N": 99.5}},
        route="static_loads",
    )
    assert checks
    for check in checks:
        assert set(check) == {
            "check_id",
            "status",
            "inputs",
            "observed",
            "threshold",
            "evidence",
            "message",
            "blocks_adoption",
        }
        assert check["status"] in ("pass", "warn", "unverified", "fail")
    reaction = next(item for item in checks if item["check_id"] == "static.reaction_balance")
    assert reaction["status"] == "pass"
    assert reaction["threshold"]["relative_tolerance"] == pytest.approx(0.01)


def test_review_summary_includes_engineering_checks_in_trust_state(
    tmp_path: Path,
) -> None:
    from test_review_summary import _make_r01_run, _with_run_identity
    from cae_auto.review import build_review_summary, render_review_markdown

    run_dir = _make_r01_run(tmp_path)
    _with_run_identity(run_dir, case_id="dz097", run_id="r01", model_sha256="a" * 64)
    summary = build_review_summary(run_dir)
    checks = summary["trust_state"]["engineering_checks"]
    assert checks == summary["engineering_checks"]
    coverage = next(item for item in checks if item["check_id"] == "modal.coverage")
    assert coverage["status"] == "warn"
    assert coverage["blocks_adoption"] is True
    assert "engineering_check_warn:modal.coverage" in summary["unresolved_flags"]
    markdown = render_review_markdown(summary)
    assert "### engineering_checks" in markdown
    assert "modal.coverage" in markdown


def test_reaction_balance_mass_evidence_is_unit_aware_and_fail_closed() -> None:
    """Mass evidence must not crash on error strings, misread units, or zero gravity."""
    snapshot = {
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0.0, 40.0, 0.0]}],
        "gravity": {"direction": [0.0, -1.0, 0.0], "acceleration_m_s2": 9.80665},
        "materials": [{"target": "body:beam"}],
        "selection_rules": {
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "face:F_load": {"mode": "face_ids", "ids": [2]},
            "body:beam": {"mode": "body_ids", "ids": [0]},
        },
    }

    # Gram-labelled mass must convert to kg, not be read as 2000 kg.
    inv_grams = {"bodies": [{"index": 0, "mass": "2000 [g]"}]}
    grams = check_static_reaction_balance(
        snapshot,
        {"reaction_total_N": 40.0 - 2.0 * 9.80665},
        inventory=inv_grams,
    )
    assert grams["status"] == "pass"
    assert grams["observed"]["expected_reaction_N"] == pytest.approx(40.0 - 2.0 * 9.80665)

    # Error strings produced by mechanical readback ("ERR " + repr(exc)) must not
    # crash the check nor fabricate a mass from digits inside the error text.
    inv_err = {"bodies": [{"index": 0, "mass": "ERR ValueError('Body 5 Mass failed')"}]}
    err = check_static_reaction_balance(
        snapshot, {"reaction_total_N": 40.0}, inventory=inv_err
    )
    assert err["status"] == "unverified"

    # Non-positive numeric mass is invalid evidence: gravity must never be
    # silently zeroed into a pass.
    inv_zero = {"bodies": [{"index": 0, "mass": 0.0}]}
    zero = check_static_reaction_balance(
        snapshot, {"reaction_total_N": 40.0}, inventory=inv_zero
    )
    assert zero["status"] == "unverified"


def test_transient_source_history_feature_spacing_is_enforced() -> None:
    """source_history uses the documented feature-spacing rule, not absolute times."""
    case = {
        "transient_structural": {
            "end_time_s": 20.0,
            "time_step_s": 8.0,
            "source_history": [
                {"time_s": 0.0, "value": 0.0},
                {"time_s": 5.0, "value": 10.0},
                {"time_s": 10.0, "value": 5.0},
            ],
        }
    }
    check = check_transient_resolution(case)
    assert check is not None
    assert "time_step_coarser_than_source_history" in check["observed"]["issues"]

    single = {
        "transient_structural": {
            "end_time_s": 20.0,
            "time_step_s": 8.0,
            "source_history": [{"time_s": 0.0, "value": 0.0}],
        }
    }
    check_single = check_transient_resolution(single)
    assert check_single is not None
    assert "time_step_coarser_than_source_history" not in check_single["observed"]["issues"]
    # Research review §4: the threshold record must cite the ANSYS official
    # ~20-points-per-period criterion and flag min_steps as provisional.
    assert "ITS=1/(20f)" in check_single["threshold"]["rule_note"]
    assert "provisional" in check_single["threshold"]["rule_note"]


def test_modal_mass_participation_threshold_missing_and_invalid() -> None:
    """EC8/EN 1998-1 >=90% cumulative effective modal mass per direction."""
    below = check_modal_mass_participation(
        {},
        {"modal_effective_mass_ratios": {"x": 0.93, "y": 0.88, "z": 0.96}},
    )
    assert below["check_id"] == "modal.mass_participation"
    assert below["status"] == "warn"
    assert below["blocks_adoption"] is True
    assert below["observed"]["below_threshold"] == ["y"]
    assert below["threshold"]["min_cumulative_ratio"] == pytest.approx(0.90)
    assert "EN 1998-1 4.3.3.3.1(3)" in below["threshold"]["basis"]
    assert "合理性检查" in below["message"]
    assert "不构成 V&V validation" in below["message"]

    ok = check_modal_mass_participation(
        {}, {"modal_effective_mass_ratios": {"x": 0.90, "y": 0.95, "z": 0.97}}
    )
    assert ok["status"] == "pass"
    assert ok["blocks_adoption"] is True

    # Flat per-direction keys are also accepted per the documented contract.
    flat = check_modal_mass_participation(
        {}, {"modal_effective_mass_ratio_x": 0.95, "modal_effective_mass_ratio_z": 0.91}
    )
    assert flat["status"] == "pass"
    assert flat["observed"]["ratios"] == {"x": 0.95, "z": 0.91}

    # Missing evidence must stay unverified — never a fabricated pass.
    missing = check_modal_mass_participation({}, {})
    assert missing["status"] == "unverified"
    assert missing["blocks_adoption"] is True
    assert "不视为已合格" in missing["message"]
    assert check_modal_mass_participation({}, {"modal_frequencies_hz": [1.0]})["status"] == "unverified"

    # Unreadable ratio evidence (out of range / non-numeric) fails closed to
    # unverified instead of judging only the readable subset.
    out_of_range = check_modal_mass_participation(
        {}, {"modal_effective_mass_ratios": {"x": 1.5, "y": 0.95}}
    )
    assert out_of_range["status"] == "unverified"
    assert out_of_range["observed"]["invalid_directions"] == {"x": "1.5"}
    err_text = check_modal_mass_participation(
        {}, {"modal_effective_mass_ratios": {"x": "ERR ValueError('no mass')", "y": 0.95}}
    )
    assert err_text["status"] == "unverified"
    assert "x" in err_text["observed"]["invalid_directions"]
    empty_map = check_modal_mass_participation({}, {"modal_effective_mass_ratios": {}})
    assert empty_map["status"] == "unverified"


def test_modal_mass_participation_wiring_follows_rv_srs_families() -> None:
    """Family-driven protocol identical to modal.coverage: RV/SRS get the check."""
    rv_snapshot = {
        "random_vibration": {
            "direction": "Z",
            "psd": [
                {"frequency_Hz": 20.0, "psd_g2_Hz": 0.002},
                {"frequency_Hz": 2000.0, "psd_g2_Hz": 0.01},
            ],
            "maximum_modes": 6,
        }
    }
    ratios = {"modal_effective_mass_ratios": {"x": 0.93, "y": 0.97, "z": 0.85}}
    rv_checks = evaluate_engineering_checks(
        case_snapshot=rv_snapshot,
        outcome={"metrics": {"modal_frequencies_hz": [500.0, 3500.0], **ratios}},
        route="static_prestressed_modal_random_vibration",
    )
    rv_check = next(item for item in rv_checks if item["check_id"] == "modal.mass_participation")
    assert rv_check["status"] == "warn"  # z=0.85 below 0.90
    assert rv_check["blocks_adoption"] is True

    rv_no_data = evaluate_engineering_checks(
        case_snapshot=rv_snapshot,
        outcome={"metrics": {"modal_frequencies_hz": [500.0, 3500.0]}},
        route="static_prestressed_modal_random_vibration",
    )
    # 无有效质量读回键不接入该检查：当前无生产者，不能无条件把 RV/SRS 永久降级。
    assert all(item["check_id"] != "modal.mass_participation" for item in rv_no_data)
    # 一旦读回出现该键（即使为空/无效），检查仍按 fail-closed 接入。
    rv_empty = evaluate_engineering_checks(
        case_snapshot=rv_snapshot,
        outcome={
            "metrics": {
                "modal_frequencies_hz": [500.0, 3500.0],
                "modal_effective_mass_ratios": {},
            }
        },
        route="static_prestressed_modal_random_vibration",
    )
    rv_empty_check = next(
        item for item in rv_empty if item["check_id"] == "modal.mass_participation"
    )
    assert rv_empty_check["status"] == "unverified"
    assert rv_empty_check["blocks_adoption"] is True

    srs_snapshot = {
        "shock": {
            "kind": "srs",
            "direction": "Z",
            "spectrum": [
                {"frequency_Hz": 20.0, "acceleration_g": 1.0},
                {"frequency_Hz": 2000.0, "acceleration_g": 5.0},
            ],
        }
    }
    srs_checks = evaluate_engineering_checks(
        case_snapshot=srs_snapshot,
        outcome={"metrics": {"modal_frequencies_hz": [5000.0], **ratios}},
        route="response_spectrum_srs",
    )
    srs_check = next(item for item in srs_checks if item["check_id"] == "modal.mass_participation")
    assert srs_check["status"] == "warn"

    # Static/thermal routes must NOT gain the modal mass participation check.
    static_snapshot = {
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0, 100, 0]}],
        "selection_rules": {
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "face:F_load": {"mode": "face_ids", "ids": [2]},
        },
    }
    static_checks = evaluate_engineering_checks(
        case_snapshot=static_snapshot,
        outcome={"metrics": {"reaction_total_N": 100.0, **ratios}},
        route="static_loads",
    )
    assert all(item["check_id"] != "modal.mass_participation" for item in static_checks)
