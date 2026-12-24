"""Offline unit tests for the standalone transient_thermal route (no ANSYS)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from cae_auto.ansys.transient_thermal import (
    TransientThermalHistoryPoint,
    TransientThermalMaterialOverride,
    TransientThermalSetup,
    render_transient_thermal_readback,
    render_transient_thermal_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    CaseSpec,
    FaceIdsRule,
    HeatSource,
    MaterialSpec,
    StructuralProperties,
    ThermalHistoryPoint,
    ThermalSpec,
    TransientThermalSpec,
)
from cae_auto.planning.static_resolver import SelectionResolutionError
from cae_auto.planning.transient_thermal_resolver import (
    InvalidTransientThermalHistory,
    MissingTransientThermalMaterialProperties,
    MissingTransientThermalSpec,
    TransientThermalBoundaryConflict,
    UnsupportedTransientThermalScope,
    build_transient_thermal_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "thermal_case"
EXPLICIT_PROPS = StructuralProperties(
    youngs_modulus_Pa=70.0e9,
    poisson_ratio=0.33,
    density_kg_m3=2700.0,
    thermal_conductivity_W_mK=121.0,
    specific_heat_J_kgK=900.0,
)
TIP_RULE = BodyExtremeCentroidRule(
    mode="body_extreme_centroid",
    bodies=[0],
    axis="X",
    side="max",
    tolerance_raw=1.0e-6,
    min_area_raw=100.0,
)


@pytest.fixture(scope="module")
def base_case():
    return load_case_file(FIXTURE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def _payload(base_case, *, properties=EXPLICIT_PROPS, transient=None, **updates) -> dict:
    payload = copy.deepcopy(base_case.model_dump(mode="python"))
    if properties is None:
        payload["materials"] = [{"target": "body:beam", "grade": "MODEL_DEFAULT"}]
    else:
        payload["materials"] = [
            {
                "target": "body:beam",
                "grade": "AL-LIKE-K121",
                "properties": copy.deepcopy(properties.model_dump(mode="python")),
            }
        ]
    payload["transient_thermal"] = (
        {
            "end_time_s": 10.0,
            "time_step_s": 1.0,
            "initial_temperature_C": 25.0,
        }
        if transient is None
        else transient
    )
    payload.update(updates)
    return payload


def make_case(base_case, **kwargs) -> CaseSpec:
    return CaseSpec.model_validate(_payload(base_case, **kwargs))


def _resolve(case: CaseSpec, inventory: dict, **kwargs):
    return build_transient_thermal_setup_from_case(case, inventory, **kwargs)


def _good_setup(**changes) -> TransientThermalSetup:
    kwargs = dict(
        active_body_indices=(0,),
        temperature_face_ids=(24,),
        temperature_C=25.0,
        body_heat_power_W=10.0,
        body_volume_m3=1.44e-5,
        insulated_face_ids=(25, 26, 27, 28, 29),
        element_size_mm=2.0,
        result_prefix="transient_thermal",
        end_time_s=10.0,
        time_step_s=1.0,
        initial_temperature_C=25.0,
        material=TransientThermalMaterialOverride(
            "AL-LIKE-K121", 2700.0, 121.0, 900.0
        ),
    )
    kwargs.update(changes)
    return TransientThermalSetup(**kwargs)


# ---------------------------------------------------------------------------
# Contract (TransientThermalSpec)
# ---------------------------------------------------------------------------


def test_contract_accepts_valid_transient_thermal_and_histories(base_case) -> None:
    spec = TransientThermalSpec(
        end_time_s=10.0,
        time_step_s=0.5,
        initial_temperature_C=25.0,
        source_history=[
            ThermalHistoryPoint(time_s=0.0, value=0.0),
            ThermalHistoryPoint(time_s=1.0, value=10.0),
            ThermalHistoryPoint(time_s=10.0, value=10.0),
        ],
        sink_temperature_history=[
            ThermalHistoryPoint(time_s=0.0, value=25.0),
            ThermalHistoryPoint(time_s=10.0, value=125.0),
        ],
        convection_ambient_history=[
            ThermalHistoryPoint(time_s=0.0, value=20.0),
            ThermalHistoryPoint(time_s=10.0, value=30.0),
        ],
        convection_coefficient_history=[
            ThermalHistoryPoint(time_s=0.0, value=10.0),
            ThermalHistoryPoint(time_s=10.0, value=20.0),
        ],
    )
    assert spec.end_time_s == 10.0
    assert len(spec.source_history) == 3
    case = make_case(base_case, transient=spec.model_dump(mode="python"))
    assert case.transient_thermal is not None
    assert case.transient_thermal.time_step_s == 0.5


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"time_step_s": 11.0}, "time_step_s"),
        ({"source_history": [{"time_s": 0.0, "value": 1.0}]}, "at least 2"),
        (
            {
                "source_history": [
                    {"time_s": 0.1, "value": 0.0},
                    {"time_s": 1.0, "value": 1.0},
                ]
            },
            "time_s=0",
        ),
        (
            {
                "source_history": [
                    {"time_s": 0.0, "value": 1.0},
                    {"time_s": 0.0, "value": 2.0},
                ]
            },
            "严格递增",
        ),
        (
            {
                "source_history": [
                    {"time_s": 0.0, "value": 1.0},
                    {"time_s": 11.0, "value": 2.0},
                ]
            },
            "end_time_s",
        ),
        (
            {
                "sink_temperature_history": [
                    {"time_s": 0.0, "value": -273.15},
                    {"time_s": 1.0, "value": 25.0},
                ]
            },
            "-273.15",
        ),
        (
            {
                "convection_coefficient_history": [
                    {"time_s": 0.0, "value": 0.0},
                    {"time_s": 1.0, "value": 10.0},
                ]
            },
            "大于 0",
        ),
        (
            {
                "source_history": [
                    {"time_s": 0.0, "value": 0.0},
                    {"time_s": 1.0, "value": 0.0},
                ]
            },
            "不能全为 0",
        ),
        ({"initial_temperature_C": -273.15}, "-273.15"),
        ({"unknown_field": 1}, "Extra"),
    ],
)
def test_contract_rejects_invalid_transient_thermal(changes: dict, message: str) -> None:
    payload = {"end_time_s": 10.0, "time_step_s": 1.0, "initial_temperature_C": 25.0}
    payload.update(changes)
    with pytest.raises(ValidationError, match=message):
        TransientThermalSpec.model_validate(payload)


def test_contract_allows_none_initial_temperature_for_chain_validation(base_case) -> None:
    spec = TransientThermalSpec(end_time_s=10.0, time_step_s=1.0)
    assert spec.initial_temperature_C is None
    payload = _payload(
        base_case,
        transient={"end_time_s": 10.0, "time_step_s": 1.0},
    )
    case = CaseSpec.model_validate(payload)
    assert case.transient_thermal is not None
    assert case.transient_thermal.initial_temperature_C is None


# ---------------------------------------------------------------------------
# Resolver: valid paths
# ---------------------------------------------------------------------------


def test_resolver_body_source_explicit_material(base_case, inventory) -> None:
    resolved = _resolve(make_case(base_case), inventory, element_size_mm=1.5)
    setup = resolved.setup
    assert resolved.active_body_ids == (0,)
    assert resolved.material_mode == "explicit_thermal_override"
    assert resolved.thermal_source_kind == "body"
    assert setup.active_body_indices == (0,)
    assert setup.temperature_face_ids == (24,)
    assert setup.temperature_C == 25.0
    assert setup.body_heat_power_W == 10.0
    assert setup.body_volume_m3 == pytest.approx(1.44e-5, rel=1e-6)
    assert setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.44e-5, rel=1e-6)
    assert setup.heat_flow_W is None
    assert setup.insulated_face_ids == (25, 26, 27, 28, 29)
    assert setup.element_size_mm == 1.5
    assert setup.end_time_s == 10.0 and setup.time_step_s == 1.0
    assert setup.initial_temperature_C == 25.0
    assert setup.material is not None
    assert setup.material.label == "AL-LIKE-K121"
    assert setup.material.density_kg_m3 == 2700.0
    assert setup.material.thermal_conductivity_W_mK == 121.0
    assert setup.material.specific_heat_J_kgK == 900.0
    assert resolved.material_override == setup.material
    assert any("density" in item and "k=" in item and "cp=" in item for item in resolved.assumptions)
    assert any("初始温度" in item or "initial_temperature_C" in item for item in resolved.assumptions)
    data = resolved.to_dict()
    assert data["material_mode"] == "explicit_thermal_override"
    assert data["setup"]["initial_temperature_C"] == 25.0
    assert data["setup"]["material"]["density_kg_m3"] == 2700.0
    assert data["material_override"]["density_kg_m3"] == 2700.0


def test_resolver_histories_are_attached(base_case, inventory) -> None:
    transient = {
        "end_time_s": 10.0,
        "time_step_s": 0.5,
        "initial_temperature_C": 20.0,
        "source_history": [
            {"time_s": 0.0, "value": 0.0},
            {"time_s": 2.0, "value": 12.0},
            {"time_s": 10.0, "value": 12.0},
        ],
        "sink_temperature_history": [
            {"time_s": 0.0, "value": 20.0},
            {"time_s": 10.0, "value": 60.0},
        ],
    }
    resolved = _resolve(make_case(base_case, transient=transient), inventory)
    setup = resolved.setup
    assert [p.value for p in setup.source_history] == [0.0, 12.0, 12.0]
    assert [p.time_s for p in setup.source_history] == [0.0, 2.0, 10.0]
    assert [p.value for p in setup.sink_temperature_history] == [20.0, 60.0]
    assert any("source_history" in item for item in resolved.assumptions)
    assert any("sink_temperature_history" in item for item in resolved.assumptions)


def test_resolver_face_source_convection_and_histories(base_case, inventory) -> None:
    payload = _payload(base_case, transient={
        "end_time_s": 10.0,
        "time_step_s": 1.0,
        "initial_temperature_C": 25.0,
        "convection_ambient_history": [
            {"time_s": 0.0, "value": 25.0},
            {"time_s": 10.0, "value": 35.0},
        ],
        "convection_coefficient_history": [
            {"time_s": 0.0, "value": 10.0},
            {"time_s": 10.0, "value": 20.0},
        ],
    })
    payload["selection_rules"]["face:F_tip"] = TIP_RULE.model_dump()
    payload["selection_rules"]["face:F_sides"] = FaceIdsRule(mode="face_ids", ids=[26, 27, 28, 29]).model_dump()
    payload["thermal"] = {
        "sources": [{"target": "face:F_tip", "power_W": 10.0}],
        "ambient_C": 25.0,
        "convection_W_m2K": 10.0,
        "convection_targets": ["face:F_sides"],
    }
    case = CaseSpec.model_validate(payload)
    resolved = _resolve(case, inventory)
    setup = resolved.setup
    assert resolved.thermal_source_kind == "face"
    assert setup.heat_flow_face_ids == (25,)
    assert setup.heat_flow_W == 10.0
    assert setup.body_heat_power_W is None and setup.body_volume_m3 is None
    assert setup.convection_face_ids == (26, 27, 28, 29)
    assert setup.ambient_C == 25.0
    assert setup.film_coefficient_W_m2K == 10.0
    assert setup.insulated_face_ids == ()
    assert [p.value for p in setup.convection_ambient_history] == [25.0, 35.0]
    assert [p.value for p in setup.convection_coefficient_history] == [10.0, 20.0]


def test_resolver_library_grade_material(base_case, inventory) -> None:
    payload = _payload(base_case)
    payload["materials"] = [{"target": "body:beam", "grade": "6061-T651"}]
    resolved = _resolve(CaseSpec.model_validate(payload), inventory)
    assert resolved.material_mode == "library_thermal_override"
    assert resolved.setup.material is not None
    assert resolved.setup.material.density_kg_m3 == 2700.0
    assert resolved.setup.material.thermal_conductivity_W_mK == 167.0
    assert resolved.setup.material.specific_heat_J_kgK == 896.0
    assert "材质库" in resolved.assumptions[0]


def test_resolver_model_default_material_requires_explicit_opt_in(base_case, inventory) -> None:
    case = make_case(base_case, properties=None)
    with pytest.raises(MissingTransientThermalMaterialProperties, match="allow_model_default_material"):
        _resolve(case, inventory)
    resolved = _resolve(case, inventory, allow_model_default_material=True)
    assert resolved.material_mode == "model_default_unmodified"
    assert resolved.setup.material is None
    assert "allow_model_default_material=True" in resolved.assumptions[0]


# ---------------------------------------------------------------------------
# Resolver: invalid combinations
# ---------------------------------------------------------------------------


def test_resolver_missing_spec_and_thermal(base_case, inventory) -> None:
    case = make_case(base_case)
    with pytest.raises(MissingTransientThermalSpec, match="transient_thermal"):
        _resolve(case.model_copy(update={"transient_thermal": None}), inventory)
    with pytest.raises(MissingTransientThermalSpec, match="case.thermal"):
        _resolve(case.model_copy(update={"thermal": None}), inventory)


def test_resolver_requires_initial_temperature(base_case, inventory) -> None:
    case = make_case(base_case)
    spec = case.transient_thermal
    assert spec is not None
    bad = spec.model_copy(update={"initial_temperature_C": None})
    with pytest.raises(UnsupportedTransientThermalScope, match="initial_temperature_C"):
        _resolve(case.model_copy(update={"transient_thermal": bad}), inventory)


@pytest.mark.parametrize(
    "update, needle",
    [
        ({"loads": [{"type": "force"}]}, "loads"),
        ({"gravity": {"direction": (0.0, -1.0, 0.0)}}, "gravity"),
        ({"bolts": [{"id": "b1", "position_mm": (1.0, 0.0, 0.0)}]}, "bolts"),
        ({"random_vibration": {"direction": "X"}}, "random_vibration"),
        ({"shock": {"kind": "srs"}}, "shock"),
        ({"coupling": "thermal_structural_one_way"}, "coupling"),
        ({"harmonic_response": {"method": "msup"}}, "harmonic_response"),
        ({"transient_structural": {"method": "msup"}}, "transient_structural"),
        ({"fatigue": {"method": "stress_life"}}, "fatigue"),
        ({"topology_optimization": {"optimization_type": "topology_density"}}, "topology_optimization"),
        ({"workflow": [{"id": "s", "kind": "steady_thermal"}]}, "workflow"),
        ({"requested_metrics": ["max_temperature"]}, "requested_metrics"),
    ],
)
def test_resolver_rejects_unsupported_top_level_fields(
    base_case, inventory, update: dict, needle: str
) -> None:
    case = make_case(base_case).model_copy(update=update)
    with pytest.raises(UnsupportedTransientThermalScope, match=needle):
        _resolve(case, inventory)


def test_resolver_rejects_multiple_supports_and_materials(base_case, inventory) -> None:
    case = make_case(base_case)
    bad = case.model_copy(update={"supports": [case.supports[0], case.supports[0]]})
    with pytest.raises(UnsupportedTransientThermalScope, match="恰好一个 fixed support"):
        _resolve(bad, inventory)
    bad = case.model_copy(update={"materials": [case.materials[0], case.materials[0]]})
    with pytest.raises(UnsupportedTransientThermalScope, match="一个 materials"):
        _resolve(bad, inventory)


@pytest.mark.parametrize(
    "field",
    ["thermal_conductivity_W_mK", "specific_heat_J_kgK", "density_kg_m3"],
)
def test_resolver_rejects_missing_k_cp_rho(base_case, inventory, field: str) -> None:
    if field == "density_kg_m3":
        payload = _payload(base_case)
        case = CaseSpec.model_validate(payload)
        props = case.materials[0].properties
        assert props is not None
        bad_props = props.model_copy(update={"density_kg_m3": None})
        bad_material = case.materials[0].model_copy(update={"properties": bad_props})
        case = case.model_copy(update={"materials": [bad_material]})
    else:
        payload = _payload(base_case)
        payload["materials"][0]["properties"][field] = None
        case = CaseSpec.model_validate(payload)
    with pytest.raises(MissingTransientThermalMaterialProperties, match=field):
        _resolve(case, inventory)
    with pytest.raises(MissingTransientThermalMaterialProperties, match=field):
        _resolve(case, inventory, allow_model_default_material=True)


def test_resolver_zero_or_negative_material_property_rejected(base_case, inventory) -> None:
    case = make_case(base_case)
    props = case.materials[0].properties
    assert props is not None
    bad_props = props.model_copy(update={"specific_heat_J_kgK": 0.0})
    bad_material = case.materials[0].model_copy(update={"properties": bad_props})
    with pytest.raises(MissingTransientThermalMaterialProperties, match="specific_heat_J_kgK"):
        _resolve(case.model_copy(update={"materials": [bad_material]}), inventory)


def test_resolver_rejects_strength_fields(base_case, inventory) -> None:
    payload = _payload(base_case)
    payload["materials"][0]["properties"]["yield_strength_Pa"] = 5.0e8
    with pytest.raises(UnsupportedTransientThermalScope, match="yield_strength_Pa"):
        _resolve(CaseSpec.model_validate(payload), inventory)


def test_resolver_boundary_conflict_and_convection_history_requirements(base_case, inventory) -> None:
    payload = _payload(base_case)
    payload["thermal"] = {
        "sources": [{"target": "body:beam", "power_W": 10.0}],
        "ambient_C": 25.0,
        "convection_W_m2K": 10.0,
        "convection_targets": ["face:F_sink"],
    }
    with pytest.raises(TransientThermalBoundaryConflict, match="重叠|冲突"):
        _resolve(CaseSpec.model_validate(payload), inventory)

    payload = _payload(
        base_case,
        transient={
            "end_time_s": 10.0,
            "time_step_s": 1.0,
            "initial_temperature_C": 25.0,
            "convection_ambient_history": [
                {"time_s": 0.0, "value": 25.0},
                {"time_s": 10.0, "value": 30.0},
            ],
        },
    )
    with pytest.raises(UnsupportedTransientThermalScope, match="convection_ambient_history"):
        _resolve(CaseSpec.model_validate(payload), inventory)


def test_resolver_rejects_invalid_histories_after_model_copy(base_case, inventory) -> None:
    case = make_case(base_case, transient={
        "end_time_s": 10.0,
        "time_step_s": 1.0,
        "initial_temperature_C": 25.0,
        "source_history": [
            {"time_s": 0.0, "value": 0.0},
            {"time_s": 5.0, "value": 10.0},
        ],
    })
    spec = case.transient_thermal
    assert spec is not None
    bad_history = [
        ThermalHistoryPoint(time_s=0.5, value=0.0),
        ThermalHistoryPoint(time_s=5.0, value=10.0),
    ]
    bad_spec = spec.model_copy(update={"source_history": bad_history})
    with pytest.raises(InvalidTransientThermalHistory, match="time_s=0"):
        _resolve(case.model_copy(update={"transient_thermal": bad_spec}), inventory)


def test_resolver_invalid_element_size_and_foreign_face(base_case, inventory) -> None:
    case = make_case(base_case)
    for value in (0.0, float("nan"), True):
        with pytest.raises(UnsupportedTransientThermalScope, match="element_size_mm"):
            _resolve(case, inventory, element_size_mm=value)
    payload = _payload(base_case)
    payload["selection_rules"]["face:F_sink"] = {"mode": "face_ids", "ids": [999999]}
    with pytest.raises(SelectionResolutionError):
        _resolve(CaseSpec.model_validate(payload), inventory)


# ---------------------------------------------------------------------------
# Dataclass validation boundaries
# ---------------------------------------------------------------------------


def test_setup_dataclass_valid_and_heat_generation() -> None:
    setup = _good_setup()
    setup.validate()
    assert setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.44e-5, rel=1e-9)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"active_body_indices": ()}, "active_body_indices"),
        ({"active_body_indices": (0, 1)}, "一个活动体"),
        ({"temperature_face_ids": ()}, "temperature_face_ids"),
        ({"initial_temperature_C": None}, "initial_temperature_C"),
        ({"initial_temperature_C": -300.0}, "绝对零度"),
        ({"end_time_s": 0.0}, "end_time_s"),
        ({"time_step_s": 0.0}, "time_step_s"),
        ({"time_step_s": 11.0}, "time_step_s"),
        ({"heat_flow_face_ids": (25,), "heat_flow_W": 10.0}, "一个热源"),
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"result_prefix": "热分析"}, "result_prefix"),
        ({"insulated_face_ids": (24,)}, "冲突"),
        (
            {
                "convection_coefficient_history": (
                    TransientThermalHistoryPoint(0.0, 10.0),
                    TransientThermalHistoryPoint(1.0, 20.0),
                ),
            },
            "convection_coefficient_history",
        ),
    ],
)
def test_invalid_thermal_setup_rejected(changes: dict, message: str) -> None:
    setup = _good_setup(**changes)
    with pytest.raises(ValueError, match=message):
        setup.validate()


def test_setup_rejects_convection_history_without_convection_and_bad_history() -> None:
    setup = _good_setup(
        convection_ambient_history=(
            TransientThermalHistoryPoint(0.0, 25.0),
            TransientThermalHistoryPoint(1.0, 30.0),
        )
    )
    with pytest.raises(ValueError, match="convection_ambient_history"):
        setup.validate()
    bad = _good_setup(
        source_history=(
            TransientThermalHistoryPoint(0.0, 1.0),
            TransientThermalHistoryPoint(20.0, 1.0),
        )
    )
    with pytest.raises(ValueError, match="end_time_s"):
        bad.validate()
    bad = _good_setup(
        sink_temperature_history=(
            TransientThermalHistoryPoint(0.0, -300.0),
            TransientThermalHistoryPoint(1.0, 25.0),
        )
    )
    with pytest.raises(ValueError, match="-273.15"):
        bad.validate()


def test_material_override_validation() -> None:
    with pytest.raises(ValueError, match="label"):
        TransientThermalMaterialOverride("热材料", 2700.0, 121.0, 900.0)
    with pytest.raises(ValueError, match="density_kg_m3"):
        TransientThermalMaterialOverride("A", 0.0, 121.0, 900.0)
    with pytest.raises(ValueError, match="thermal_conductivity_W_mK"):
        TransientThermalMaterialOverride("A", 2700.0, float("nan"), 900.0)
    with pytest.raises(ValueError, match="specific_heat_J_kgK"):
        TransientThermalMaterialOverride("A", 2700.0, 121.0, -1.0)


# ---------------------------------------------------------------------------
# Rendering: ASCII / compile / API and field assertions
# ---------------------------------------------------------------------------


def test_setup_script_ascii_compiles_and_contains_transient_api() -> None:
    setup = _good_setup(
        source_history=(
            TransientThermalHistoryPoint(0.0, 0.0),
            TransientThermalHistoryPoint(5.0, 10.0),
            TransientThermalHistoryPoint(10.0, 10.0),
        ),
        sink_temperature_history=(
            TransientThermalHistoryPoint(0.0, 25.0),
            TransientThermalHistoryPoint(10.0, 50.0),
        ),
    )
    script = render_transient_thermal_setup(setup)
    assert script.isascii()
    compile(script, "transient_thermal_setup.py", "exec")
    assert "@ROUND_DIR@" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    assert "END_TIME_S = 10.0" in script
    assert "TIME_STEP_S = 1.0" in script
    assert "INITIAL_TEMPERATURE_C = 25.0" in script
    assert "SOURCE_HISTORY_TIMES_S = [0.0, 5.0, 10.0]" in script
    assert "SOURCE_HISTORY_VALUES_W = [0.0, 10.0, 10.0]" in script
    assert "SINK_TEMPERATURE_HISTORY_VALUES_C = [25.0, 50.0]" in script
    assert "MATERIAL_ENABLED = True" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert "MATERIAL_K = 121.0" in script
    assert "MATERIAL_CP = 900.0" in script
    # Time controls mirror the verified transient structural API.
    assert '("StepEndTime", float(END_TIME_S))' in script and 'setattr(settings, attr, Quantity(expected, "s"))' in script
    assert '("TimeStep", float(TIME_STEP_S))' in script
    assert '("InitialTimeStep", float(TIME_STEP_S))' in script
    assert '("MaximumTimeStep", float(TIME_STEP_S))' in script
    assert '("MinimumTimeStep", float(TIME_STEP_S))' in script
    # Initial temperature uses explicit candidate attempts + readback verification.
    assert "AddInitialTemperature" in script
    assert "InitialTemperatureValue" in script
    assert "configure_initial_temperature(analysis, selection_enum)" in script
    assert "verify_temperature_value(raw, expected_c, label + \".\" + attr)" in script
    assert "attempts=%r" in script
    # Time-history Field API from transient_structural.
    assert "def set_field_history(field, times, values):" in script
    assert "VariableDefinitionType.Discrete" in script
    assert "def verify_field_history(label, field, expected_times, expected_values):" in script
    assert 'set_field_history(field, times, values)' in script
    assert 'record["temperature_history"]' in script
    # Load API from mechanical_thermal.
    assert "analysis.AddTemperature()" in script
    assert "analysis.AddInternalHeatGeneration()" in script
    assert "heat_generation_unit_scale(hg_unit)" in script
    assert "analysis.AddConvection()" in script
    assert "analysis.AddPerfectlyInsulated()" in script
    assert "temp.Magnitude =" not in script
    assert "set_field_output(temp.Magnitude, Quantity(" in script
    # Material override writes density + k + cp in place and verifies density.
    assert "material.GetEngineeringDataMaterial()" in script
    assert '"Density"' in script
    assert '"Thermal Conductivity"' in script
    assert '"Specific Heat"' in script
    assert "variable.SetDoubleData(0, float(value))" in script
    assert "model.Materials.RefreshMaterials()" in script
    assert "density_matches_request" in script
    assert "density_single_point" in script
    assert "material_alpha_preserved" in script
    assert "cte_per_K" in script
    assert "default_material_record(model, bodies)" in script
    # Thermal transient classification is not merely PhysicsType-based.
    assert "def classify_thermal_analysis(analysis):" in script
    assert '"transient" in text' in script
    assert 'analysis_type == "static"' in script
    assert "initial_hint" in script and "InitialTimeStep" in script
    assert 'classification != "transient"' in script
    assert "model.Solve(True)" in script
    assert 'temperature_result.Name = RESULT_PREFIX + "_Temperature"' in script
    assert "MaximumOfMaximumOverTime" in script
    assert '"max_temperature"' in script and '"min_temperature"' in script and '"avg_temperature"' in script
    assert '"max_temperature_over_time"' in script
    assert '"readback_status": "OK"' in script
    assert "mesh.UseAdaptiveSizing = False" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    ) < script.index("mesh.GenerateMesh()")
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script
    assert "write_text(STATUS_PATH, status)" in script


def test_face_source_and_convection_history_script_fields() -> None:
    setup = _good_setup(
        temperature_face_ids=(24,),
        temperature_C=25.0,
        body_heat_power_W=None,
        body_volume_m3=None,
        heat_flow_face_ids=(25,),
        heat_flow_W=12.5,
        insulated_face_ids=(),
        convection_face_ids=(26, 27, 28, 29),
        ambient_C=25.0,
        film_coefficient_W_m2K=10.0,
        source_history=(
            TransientThermalHistoryPoint(0.0, 5.0),
            TransientThermalHistoryPoint(10.0, 12.5),
        ),
        convection_ambient_history=(
            TransientThermalHistoryPoint(0.0, 25.0),
            TransientThermalHistoryPoint(10.0, 35.0),
        ),
        convection_coefficient_history=(
            TransientThermalHistoryPoint(0.0, 10.0),
            TransientThermalHistoryPoint(10.0, 20.0),
        ),
    )
    script = render_transient_thermal_setup(setup)
    compile(script, "transient_thermal_face.py", "exec")
    assert "HEAT_FLOW_ENABLED = True" in script
    assert "BODY_POWER_ENABLED = False" in script
    assert "CONVECTION_ENABLED = True" in script
    assert "CONVECTION_AMBIENT_HISTORY_TIMES_S = [0.0, 10.0]" in script
    assert "CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K = [10.0, 20.0]" in script
    assert 'record["heat_flow_history"]' in script
    assert 'record["film_coefficient_history"]' in script
    assert 'record["ambient_temperature_history"]' in script


def test_default_material_script_disables_override() -> None:
    setup = _good_setup(material=None)
    script = render_transient_thermal_setup(setup)
    compile(script, "transient_thermal_default.py", "exec")
    assert "MATERIAL_ENABLED = False" in script
    assert 'RES["material"] = default_material_record(model, bodies)' in script


def test_readback_script_ascii_compiles_and_audits() -> None:
    setup = _good_setup()
    script = render_transient_thermal_readback(setup)
    assert script.isascii()
    compile(script, "transient_thermal_readback.py", "exec")
    assert "@ROUND_DIR@" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    assert "results_after_update.json" in script
    assert "ACTIVE_BODY_INDICES = [0]" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert "MATERIAL_K = 121.0" in script
    assert "MATERIAL_CP = 900.0" in script
    assert "EXPECTED_ELEMENT_SIZE_MM = 2.0" in script
    assert "def classify_thermal_analysis(analysis):" in script
    assert 'classification != "transient"' in script or 'analysis_class != "transient"' in script
    assert "TemperatureResult" in script
    assert "max_temperature" in script
    assert "min_temperature" in script
    assert "avg_temperature" in script
    assert "max_temperature_over_time" in script
    assert "material_density_matches_request" in script
    assert "density_single_point" in script
    assert "material_k_matches_request" in script
    assert "material_cp_matches_request" in script
    assert "material_alpha_present" in script
    assert "mesh_adaptive_disabled" in script
    assert "mesh_element_size_matches_request" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script
    assert 'OUT["analysis_state"]' in script
    assert 'OUT["solution_state"]' in script
    assert "StepEndTime" in script


def test_readback_without_setup_uses_none_expectations() -> None:
    script = render_transient_thermal_readback()
    assert script.isascii()
    compile(script, "transient_thermal_readback_generic.py", "exec")
    assert "ACTIVE_BODY_INDICES = None" in script
    assert "MATERIAL_DENSITY = None" in script
    assert "EXPECTED_ELEMENT_SIZE_MM = None" in script
    assert "material_density_matches_request" in script
