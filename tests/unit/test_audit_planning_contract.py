"""Regression tests for the 2026-12-19 audit fixes in contract/planning layers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from cae_auto.contract import load_case_file
from cae_auto.contract.loader import DuplicateKeyError, _UniqueKeyLoader
from cae_auto.contract.models import (
    FatigueSpec,
    HarmonicExcitation,
    HarmonicFrequencyRange,
    HarmonicResponseSpec,
    HeatSource,
    SnPoint,
    ThermalSpec,
    TopologyOptimizationSpec,
    WorkflowStep,
)
from cae_auto.planning.coupled_thermal_resolver import (
    UnsupportedCoupledThermalScope,
    build_coupled_thermal_structural_from_case,
)
from cae_auto.planning.modal_random_resolver import (
    UnsupportedRandomVibrationScope,
    build_modal_random_setup_from_case,
)
from cae_auto.planning.modal_shock_resolver import (
    UnsupportedModalShockScope,
    build_modal_shock_setup_from_case,
)
from cae_auto.planning.multimaterial_resolver import build_multimaterial_static_setup_from_case
from cae_auto.planning.scope_guard import unsupported_top_level_fields
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import (
    SelectionResolutionError,
    UnsupportedStaticScope,
    _static_material_label,
    build_static_setup_from_case,
)
from cae_auto.planning.thermal_resolver import (
    UnsupportedThermalScope,
    build_thermal_setup_from_case,
)
from cae_auto.planning.workflow import (
    SUPPORTED_ROUTES,
    UnsupportedWorkflow,
    plan_workflow,
)

BENCH = Path(__file__).resolve().parents[2] / "cases" / "_benchmarks"

FATIGUE = FatigueSpec(
    sn_curve=[
        SnPoint(stress_amplitude_Pa=2.0e8, cycles=1.0e3),
        SnPoint(stress_amplitude_Pa=1.0e8, cycles=1.0e6),
    ],
    loading_type="fully_reversed",
)
TOPOLOGY = TopologyOptimizationSpec(
    design_region="body:beam", volume_fraction_percent=40.0
)


def _load(name: str):
    directory = BENCH / name
    case = load_case_file(directory / "case.yaml", check_model_exists=False).case
    inventory = json.loads(
        (directory / "observed_inventory.json").read_text(encoding="utf-8")
    )
    return case, inventory


def _parse_yaml(text: str):
    return yaml.load(text, Loader=_UniqueKeyLoader)


# ---------------------------------------------------------------- YAML merge keys


def test_yaml_merge_key_expands_and_explicit_key_overrides() -> None:
    data = _parse_yaml(
        """
base: &base
  a: 1
  b: 2
child:
  <<: *base
  b: 20
  c: 3
"""
    )
    assert data["child"] == {"a": 1, "b": 20, "c": 3}


def test_yaml_merge_key_multiple_sources_follow_yaml_precedence() -> None:
    data = _parse_yaml(
        """
a: &a
  x: 1
  y: 1
b: &b
  y: 2
  z: 2
child:
  <<: [*a, *b]
  w: 3
"""
    )
    assert data["child"] == {"x": 1, "y": 1, "z": 2, "w": 3}


def test_yaml_duplicate_explicit_keys_still_rejected() -> None:
    with pytest.raises(DuplicateKeyError):
        _parse_yaml("a: 1\na: 2\n")


def test_yaml_duplicate_explicit_key_with_merge_is_still_rejected() -> None:
    with pytest.raises(DuplicateKeyError):
        _parse_yaml(
            """
base: &base
  a: 1
child:
  <<: *base
  a: 2
  a: 3
"""
        )


# ---------------------------------------------------------------- routes / scope


def test_supported_routes_covers_all_workflow_routes() -> None:
    expected = {
        "static_prestressed_modal",
        "static_prestressed_modal_random_vibration",
        "random_vibration",
        "response_spectrum_srs",
        "thermal_static_chain",
        "static_fatigue",
        "harmonic_response",
        "transient_structural",
        "static_topology_optimization",
        "steady_thermal_transient_thermal",
        "static_transient_structural",
        "static_prestressed_modal_response_spectrum_srs",
        "static_prestressed_modal_harmonic_response",
        "static_prestressed_modal_transient_structural",
    }
    assert set(SUPPORTED_ROUTES) == expected
    assert len(SUPPORTED_ROUTES) == 14


def test_scope_guard_reports_unconsumed_analysis_blocks() -> None:
    case, _ = _load("cantilever_loads_case")
    assert unsupported_top_level_fields(case, {"loads", "gravity"}) == []
    for name in (
        "thermal",
        "transient_thermal",
        "random_vibration",
        "shock",
        "coupling",
        "harmonic_response",
        "transient_structural",
        "fatigue",
        "topology_optimization",
        "workflow",
    ):
        mutated = case.model_copy(update={name: object()})
        assert name in unsupported_top_level_fields(mutated, {"loads", "gravity"})
    for name, value in (("bolts", [object()]), ("requested_metrics", ["x"])):
        mutated = case.model_copy(update={name: value})
        assert name in unsupported_top_level_fields(mutated, {"loads", "gravity"})


def test_static_loads_resolver_rejects_all_unconsumed_blocks() -> None:
    case, inventory = _load("cantilever_loads_case")
    mutated = case.model_copy(
        update={
            "harmonic_response": object(),
            "transient_structural": object(),
            "topology_optimization": object(),
            "coupling": "thermal_structural_one_way",
            "workflow": [object()],
            "fatigue": FATIGUE,
        }
    )
    with pytest.raises(UnsupportedStaticScope) as info:
        build_static_loads_setup_from_case(mutated, inventory, element_size_mm=2.0)
    message = str(info.value)
    for token in (
        "harmonic_response",
        "transient_structural",
        "topology_optimization",
        "coupling",
        "workflow",
        "fatigue",
    ):
        assert token in message


def test_static_resolver_rejects_fatigue_block() -> None:
    case, inventory = _load("cantilever_static")
    with pytest.raises(UnsupportedStaticScope, match="fatigue"):
        build_static_setup_from_case(
            case.model_copy(update={"fatigue": FATIGUE}), inventory, element_size_mm=2.0
        )


def test_modal_random_resolver_rejects_fatigue_block() -> None:
    case, inventory = _load("rv_case")
    with pytest.raises(UnsupportedRandomVibrationScope, match="fatigue"):
        build_modal_random_setup_from_case(
            case.model_copy(update={"fatigue": FATIGUE}), inventory, element_size_mm=2.0
        )


def test_modal_shock_resolver_rejects_fatigue_block() -> None:
    case, inventory = _load("shock_srs_case")
    with pytest.raises(UnsupportedModalShockScope, match="fatigue"):
        build_modal_shock_setup_from_case(
            case.model_copy(update={"fatigue": FATIGUE}), inventory, element_size_mm=2.0
        )


def test_thermal_resolver_rejects_fatigue_block() -> None:
    case, inventory = _load("thermal_case")
    with pytest.raises(UnsupportedThermalScope, match="fatigue"):
        build_thermal_setup_from_case(
            case.model_copy(update={"fatigue": FATIGUE}),
            inventory,
            element_size_mm=2.0,
            allow_model_default_material=True,
        )


def test_coupled_thermal_resolver_rejects_fatigue_block() -> None:
    case, inventory = _load("coupled_thermal_case")
    with pytest.raises(UnsupportedCoupledThermalScope, match="fatigue"):
        build_coupled_thermal_structural_from_case(
            case.model_copy(update={"fatigue": FATIGUE}),
            inventory,
            element_size_mm=2.0,
            allow_model_default_material=True,
        )


def test_multimaterial_resolver_rejects_fatigue_block() -> None:
    case, inventory = _load("two_bar_multimaterial")
    with pytest.raises(UnsupportedStaticScope, match="fatigue"):
        build_multimaterial_static_setup_from_case(
            case.model_copy(update={"fatigue": FATIGUE}), inventory, element_size_mm=2.0
        )


# ---------------------------------------------------------------- static resolver safety


def test_static_material_label_is_bounded_for_long_case_id() -> None:
    case, _ = _load("cantilever_static")
    material = case.materials[0].model_copy(update={"grade": None})
    long_case = case.model_copy(update={"case_id": "c" * 64, "materials": [material]})
    label = _static_material_label(long_case)
    assert label.isascii() and len(label) <= 64


def test_static_resolver_rejects_nonfinite_or_nonpositive_element_size() -> None:
    case, inventory = _load("cantilever_static")
    for value in (-1.0, 0.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="element_size_mm"):
            build_static_setup_from_case(case, inventory, element_size_mm=value)


def test_static_resolver_rejects_suppressed_active_body() -> None:
    case, inventory = _load("cantilever_static")
    resolved = build_static_setup_from_case(case, inventory, element_size_mm=2.0)
    bad_inventory = json.loads(json.dumps(inventory))
    for body in bad_inventory["bodies"]:
        if body.get("index") in set(resolved.active_body_ids):
            body["suppressed"] = True
    with pytest.raises(SelectionResolutionError, match="suppressed"):
        build_static_setup_from_case(case, bad_inventory, element_size_mm=2.0)


# ---------------------------------------------------------------- workflow field-level scope


def test_workflow_srs_accepts_grade_only_material() -> None:
    case, _ = _load("shock_srs_case")
    material = case.materials[0]
    grade_only = material.model_copy(update={"grade": material.grade or "STEEL", "properties": None})
    workflow = [
        WorkflowStep(id="modal", kind="modal"),
        WorkflowStep(id="srs", kind="response_spectrum_srs", depends_on=["modal"]),
    ]
    planned = plan_workflow(
        case.model_copy(update={"materials": [grade_only], "workflow": workflow})
    )
    assert planned.route == "response_spectrum_srs"


def test_workflow_thermal_chain_requires_ambient_C() -> None:
    case, _ = _load("cantilever_loads_case")
    props = case.materials[0].properties
    assert props is not None
    props_with_kcp = props.model_copy(
        update={"thermal_conductivity_W_mK": 45.0, "specific_heat_J_kgK": 460.0}
    )
    material = case.materials[0].model_copy(update={"properties": props_with_kcp})
    workflow = [
        WorkflowStep(id="thermal", kind="steady_thermal"),
        WorkflowStep(id="static", kind="static_structural", depends_on=["thermal"]),
    ]
    thermal = ThermalSpec(
        sources=[HeatSource(target="body:beam", power_W=10.0)], ambient_C=None
    )
    mutated = case.model_copy(
        update={"materials": [material], "thermal": thermal, "workflow": workflow}
    )
    with pytest.raises(UnsupportedWorkflow, match="ambient_C"):
        plan_workflow(mutated)


def test_workflow_thermal_chain_requires_k_and_cp_pair() -> None:
    case, _ = _load("cantilever_loads_case")
    props = case.materials[0].properties
    assert props is not None
    props_k_only = props.model_copy(
        update={"thermal_conductivity_W_mK": 45.0, "specific_heat_J_kgK": None}
    )
    material = case.materials[0].model_copy(update={"properties": props_k_only})
    workflow = [
        WorkflowStep(id="thermal", kind="steady_thermal"),
        WorkflowStep(id="static", kind="static_structural", depends_on=["thermal"]),
    ]
    thermal = ThermalSpec(
        sources=[HeatSource(target="body:beam", power_W=10.0)], ambient_C=25.0
    )
    mutated = case.model_copy(
        update={"materials": [material], "thermal": thermal, "workflow": workflow}
    )
    with pytest.raises(UnsupportedWorkflow, match="specific_heat_J_kgK"):
        plan_workflow(mutated)


def test_workflow_harmonic_pressure_requires_zero_phase() -> None:
    case, _ = _load("rv_case")
    harmonic = HarmonicResponseSpec(
        method="msup",
        excitation=HarmonicExcitation(
            type="pressure", target="face:F_tip", amplitude=100.0, phase_deg=30.0
        ),
        frequency_range=HarmonicFrequencyRange(start_Hz=20.0, end_Hz=200.0, points=5),
        damping_ratio=0.02,
    )
    workflow = [
        WorkflowStep(id="modal", kind="modal"),
        WorkflowStep(id="harmonic", kind="harmonic_response", depends_on=["modal"]),
    ]
    mutated = case.model_copy(
        update={
            "random_vibration": None,
            "harmonic_response": harmonic,
            "workflow": workflow,
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="phase_deg"):
        plan_workflow(mutated)


def test_workflow_fatigue_rejects_vibration_only_fields() -> None:
    case, _ = _load("cantilever_loads_case")
    fatigue = FatigueSpec(
        sn_curve=list(FATIGUE.sn_curve),
        loading_type="fully_reversed",
        exposure_duration_s=10.0,
    )
    workflow = [
        WorkflowStep(id="static", kind="static_structural"),
        WorkflowStep(id="fatigue", kind="fatigue", depends_on=["static"]),
    ]
    mutated = case.model_copy(update={"fatigue": fatigue, "workflow": workflow})
    with pytest.raises(UnsupportedWorkflow, match="exposure_duration_s"):
        plan_workflow(mutated)
