from __future__ import annotations

from pathlib import Path

import pytest

import cae_auto.pipeline as pipeline_module
from cae_auto.contract import load_case_file
from cae_auto.contract.models import BoltSpec
from cae_auto.pipeline import (
    ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
    UnsupportedPipelineCase,
    _summarize_metrics,
    _validate_metrics,
    _validate_readback,
    _validate_route_evidence,
    classify_case,
    preview_case,
)

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
CHAIN_DIR = BENCH / "prestressed_rv_case"


def _case(name: str):
    return load_case_file(BENCH / name / "case.yaml").case


def _static():
    return _case("cantilever_loads_case")


def _thermal():
    return _case("thermal_case")


def _rv():
    return _case("rv_case")


def _srs():
    return _case("shock_srs_case")


def _coupled():
    return _case("coupled_thermal_case")


@pytest.mark.parametrize(
    ("fixture", "route"),
    [
        ("cantilever_static", "static_loads"),
        ("cantilever_loads_case", "static_loads"),
        ("two_bar_multimaterial", "static_multimaterial"),
        ("thermal_case", "steady_thermal"),
        ("rv_case", "random_vibration"),
        ("coupled_thermal_case", "thermal_structural_one_way"),
        ("shock_srs_case", "response_spectrum_srs"),
        ("prestressed_rv_case", ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION),
    ],
)
def test_single_family_routes_still_classify(fixture: str, route: str) -> None:
    assert classify_case(_case(fixture)) == route


def test_pure_harmonic_and_transient_classify() -> None:
    harmonic = _static().model_copy(
        update={"loads": [], "gravity": None, "harmonic_response": object()}
    )
    transient = _static().model_copy(
        update={"loads": [], "gravity": None, "transient_structural": object()}
    )
    assert classify_case(harmonic) == "harmonic_response"
    assert classify_case(transient) == "transient_structural"


@pytest.mark.parametrize(
    ("name", "case"),
    [
        ("static+fatigue", _static().model_copy(update={"fatigue": object()})),
        ("thermal+fatigue", _thermal().model_copy(update={"fatigue": object()})),
        ("rv+fatigue", _rv().model_copy(update={"fatigue": object()})),
        ("srs+fatigue", _srs().model_copy(update={"fatigue": object()})),
        ("coupling+fatigue", _coupled().model_copy(update={"fatigue": object()})),
        ("static+topology", _static().model_copy(update={"topology_optimization": object()})),
        ("thermal+topology", _thermal().model_copy(update={"topology_optimization": object()})),
        ("rv+topology", _rv().model_copy(update={"topology_optimization": object()})),
        ("srs+topology", _srs().model_copy(update={"topology_optimization": object()})),
        ("coupling+topology", _coupled().model_copy(update={"topology_optimization": object()})),
        ("static+harmonic", _static().model_copy(update={"harmonic_response": object()})),
        ("rv+harmonic", _rv().model_copy(update={"harmonic_response": object()})),
        ("thermal+harmonic", _thermal().model_copy(update={"harmonic_response": object()})),
        ("srs+harmonic", _srs().model_copy(update={"harmonic_response": object()})),
        ("static+transient", _static().model_copy(update={"transient_structural": object()})),
        ("rv+transient", _rv().model_copy(update={"transient_structural": object()})),
        (
            "harmonic+fatigue",
            _static().model_copy(
                update={"harmonic_response": object(), "fatigue": object()}
            ),
        ),
        (
            "transient+fatigue",
            _static().model_copy(
                update={"transient_structural": object(), "fatigue": object()}
            ),
        ),
        (
            "shock+coupling",
            _srs().model_copy(update={"coupling": "thermal_structural_one_way"}),
        ),
        (
            "shock+harmonic",
            _srs().model_copy(update={"harmonic_response": object()}),
        ),
        (
            "shock+transient",
            _srs().model_copy(update={"transient_structural": object()}),
        ),
    ],
)
def test_unconsumed_top_level_blocks_are_rejected(name: str, case) -> None:
    with pytest.raises(UnsupportedPipelineCase, match="未消费|不能与其它"):
        classify_case(case)


def test_thermal_plus_static_message_preserved() -> None:
    mixed = _thermal().model_copy(
        update={
            "loads": _static().loads,
            "gravity": _static().gravity,
        }
    )
    with pytest.raises(UnsupportedPipelineCase, match="thermal \\+ static"):
        classify_case(mixed)


@pytest.mark.parametrize(
    "base_case",
    [
        _static(),
        _thermal(),
        _rv(),
        _srs(),
        _coupled(),
        _case("prestressed_rv_case"),
    ],
)
def test_bolts_and_requested_metrics_rejected_uniformly(base_case) -> None:
    bolted = base_case.model_copy(
        update={"bolts": [BoltSpec(id="B1", position_mm=(1.0, 2.0, 3.0))]}
    )
    with pytest.raises(UnsupportedPipelineCase, match="螺栓"):
        classify_case(bolted)
    requested = base_case.model_copy(update={"requested_metrics": ["max_temperature"]})
    with pytest.raises(UnsupportedPipelineCase, match="requested_metrics"):
        classify_case(requested)


def test_bolts_rejected_even_with_harmonic_sentinel() -> None:
    case = _static().model_copy(
        update={
            "harmonic_response": object(),
            "bolts": [BoltSpec(id="B1", position_mm=(0.0, 0.0, 1.0))],
        }
    )
    with pytest.raises(UnsupportedPipelineCase, match="螺栓"):
        classify_case(case)


def test_preview_passes_element_size_into_workflow_resolver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, object] = {}

    def fake_build(case, inventory, route, element_size_mm):
        seen["element_size_mm"] = element_size_mm
        seen["route"] = route
        raise ValueError("captured element size")

    monkeypatch.setattr(pipeline_module, "_build_workflow_resolved", fake_build)
    preview = preview_case(
        CHAIN_DIR / "case.yaml",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        element_size_mm=0.75,
    )
    assert seen["element_size_mm"] == 0.75
    assert seen["route"] is not None
    assert any("captured element size" in blocker for blocker in preview["blockers"])
    assert preview["one_shot_supported"] is False


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf"), True])
def test_preview_rejects_invalid_element_size(bad: float) -> None:
    with pytest.raises(ValueError, match="element_size_mm"):
        preview_case(
            CHAIN_DIR / "case.yaml",
            inventory_path=CHAIN_DIR / "observed_inventory.json",
            element_size_mm=bad,
        )


def test_harmonic_summary_respects_requested_outputs() -> None:
    base = {
        "requested_outputs": "total_deformation",
        "harmonic_total_deformation_maximum": "1.0E-5 [m]",
        "harmonic_total_deformation_reported_frequency": "120 [Hz]",
        "final_modal_state": "Solved",
        "final_modal_solution_state": "Solved",
        "final_harmonic_state": "Solved",
        "final_harmonic_solution_state": "Solved",
        "material_mode": "model_default_unmodified",
    }
    metrics = _summarize_metrics("harmonic_response", base, {"readback_status": "OK"})
    assert metrics["harmonic_total_deformation_max_m"] == pytest.approx(1e-5)
    assert metrics["harmonic_peak_frequency_Hz"] == pytest.approx(120.0)
    assert "harmonic_equivalent_stress_max_Pa" not in metrics
    assert "harmonic_peak_stress_frequency_Hz" not in metrics
    assert _validate_metrics(metrics) is None

    stress_only = {
        "requested_outputs": "equivalent_stress",
        "harmonic_equivalent_stress_maximum": "2.0E7 [Pa]",
        "harmonic_equivalent_stress_reported_frequency": "240 [Hz]",
        "final_modal_state": "Solved",
        "final_harmonic_state": "Solved",
        "material_mode": "model_default_unmodified",
    }
    metrics2 = _summarize_metrics("harmonic_response", stress_only, {"readback_status": "OK"})
    assert metrics2["harmonic_equivalent_stress_max_Pa"] == pytest.approx(2.0e7)
    assert metrics2["harmonic_peak_stress_frequency_Hz"] == pytest.approx(240.0)
    assert "harmonic_total_deformation_max_m" not in metrics2
    assert _validate_metrics(metrics2) is None

    legacy = dict(base)
    legacy.pop("requested_outputs")
    legacy["harmonic_equivalent_stress_maximum"] = "2.0E7 [Pa]"
    legacy["harmonic_equivalent_stress_reported_frequency"] = "240 [Hz]"
    metrics3 = _summarize_metrics("harmonic_response", legacy, {"readback_status": "OK"})
    assert "harmonic_total_deformation_max_m" in metrics3
    assert "harmonic_equivalent_stress_max_Pa" in metrics3
    assert _validate_metrics(metrics3) is None


def test_random_vibration_existing_raw_state_fields_are_enforced() -> None:
    raw = {
        "baseline_rv_directional_deformation_maximum": "4.8E-6 [m]",
        "baseline_rv_equivalent_stress_maximum": "1.9E6 [Pa]",
        "scaled_rv_directional_deformation_maximum": "9.6E-6 [m]",
        "scaled_rv_equivalent_stress_maximum": "3.8E6 [Pa]",
        "material_mode": "modified_single_material_in_place",
        "final_modal_state": "Solved",
        "final_modal_solution_state": "Solved",
        "final_rv_state": "Solved",
        "final_rv_solution_state": "Solved",
    }
    metrics = _summarize_metrics("random_vibration", raw, {"readback_status": "OK"})
    assert metrics["modal_state"] == "Solved"
    assert metrics["modal_solution_state"] == "Solved"
    assert metrics["rv_state"] == "Solved"
    assert metrics["rv_solution_state"] == "Solved"
    assert _validate_metrics(metrics) is None

    bad = dict(raw)
    bad["final_rv_solution_state"] = "UnderDefined"
    error = _validate_metrics(_summarize_metrics("random_vibration", bad, None))
    assert "rv_solution_state" in (error or "")

    legacy = dict(raw)
    for key in (
        "final_modal_state",
        "final_modal_solution_state",
        "final_rv_state",
        "final_rv_solution_state",
    ):
        legacy.pop(key)
    legacy_metrics = _summarize_metrics("random_vibration", legacy, None)
    assert "modal_state" not in legacy_metrics
    assert _validate_metrics(legacy_metrics) is None


def test_readback_emitted_state_fields_must_be_solved() -> None:
    assert _validate_readback(
        {
            "readback_status": "OK",
            "analysis_state": "Solved",
            "solution_state": "Solved",
            "modal_fixed_support_state": "FullyDefined",
        }
    ) is None
    bad = _validate_readback(
        {"readback_status": "OK", "analysis_state": "Solved", "solution_state": "UnderDefined"}
    )
    assert "solution_state" in (bad or "")
    bad2 = _validate_readback(
        {"readback_status": "OK", "harmonic_analysis_state": "UnderDefined"}
    )
    assert "harmonic_analysis_state" in (bad2 or "")


@pytest.mark.parametrize(
    "route",
    [
        "static_loads",
        "static_multimaterial",
        "steady_thermal",
        "random_vibration",
        "harmonic_response",
        "transient_structural",
        "response_spectrum_srs",
        "thermal_structural_one_way",
        "static_topology_optimization",
        "thermal_static_chain",
    ],
)
def test_route_evidence_requires_setup_complete(route: str) -> None:
    missing = _validate_route_evidence(route, {"placeholder": 1})
    assert "setup_complete" in (missing or "")
    invalid = _validate_route_evidence(route, {"setup_complete": "0"})
    assert "setup_complete" in (invalid or "")


def test_static_fatigue_setup_complete_is_enforced() -> None:
    # fatigue_static.py now emits setup_complete="1"; missing or invalid is fatal.
    missing = _validate_route_evidence("static_fatigue", {"placeholder": 1})
    assert "setup_complete" in (missing or "")
    invalid = _validate_route_evidence("static_fatigue", {"setup_complete": "0"})
    assert "setup_complete" in (invalid or "")
