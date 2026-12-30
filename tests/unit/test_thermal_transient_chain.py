"""Offline unit tests for the steady_thermal -> transient_thermal chain (no ANSYS)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from cae_auto.ansys.thermal_transient_chain import (
    ThermalTransientChainSetup,
    render_thermal_transient_chain_journal,
    render_thermal_transient_chain_readback,
    render_thermal_transient_chain_setup,
    run_thermal_transient_chain,
)
from cae_auto.ansys import thermal_transient_chain as chain_module
from cae_auto.ansys.transient_thermal import (
    TransientThermalHistoryPoint,
    TransientThermalMaterialOverride,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    CaseSpec,
    FaceIdsRule,
    HeatSource,
    StructuralProperties,
    ThermalHistoryPoint,
    WorkflowStep,
)
from cae_auto.planning.thermal_transient_chain_resolver import (
    InvalidThermalTransientChainHistory,
    MissingThermalTransientChainMaterialProperties,
    MissingThermalTransientChainSpec,
    ThermalTransientChainBoundaryConflict,
    ThermalTransientChainInitialTemperatureConflict,
    UnsupportedThermalTransientChainScope,
    build_thermal_transient_chain_setup_from_case,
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


def _payload(
    base_case,
    *,
    properties=EXPLICIT_PROPS,
    transient=None,
    workflow=True,
    **updates,
) -> dict:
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
        {"end_time_s": 10.0, "time_step_s": 1.0}
        if transient is None
        else transient
    )
    if workflow:
        payload["workflow"] = [
            {"id": "steady", "kind": "steady_thermal"},
            {"id": "transient", "kind": "transient_thermal", "depends_on": ["steady"]},
        ]
    payload.update(updates)
    return payload


def make_case(base_case, **kwargs) -> CaseSpec:
    return CaseSpec.model_validate(_payload(base_case, **kwargs))


def _resolve(case: CaseSpec, inventory: dict, **kwargs):
    return build_thermal_transient_chain_setup_from_case(case, inventory, **kwargs)


def _good_setup(**changes) -> ThermalTransientChainSetup:
    kwargs = dict(
        active_body_indices=(0,),
        fixed_face_ids=(24,),
        element_size_mm=2.0,
        temperature_C=25.0,
        body_heat_power_W=10.0,
        body_volume_m3=1.44e-5,
        insulated_face_ids=(25, 26, 27, 28, 29),
        end_time_s=10.0,
        time_step_s=1.0,
        material=TransientThermalMaterialOverride(
            "AL-LIKE-K121", 2700.0, 121.0, 900.0
        ),
        result_prefix="thermal_transient_chain",
    )
    kwargs.update(changes)
    return ThermalTransientChainSetup(**kwargs)


# ---------------------------------------------------------------------------
# Resolver: valid paths
# ---------------------------------------------------------------------------


def test_chain_resolves_with_workflow_and_explicit_material(base_case, inventory) -> None:
    resolved = _resolve(make_case(base_case), inventory, element_size_mm=1.5)
    setup = resolved.setup
    assert resolved.active_body_ids == (0,)
    assert resolved.material_mode == "explicit_thermal_override"
    assert resolved.thermal_source_kind == "body"
    assert setup.active_body_indices == (0,)
    assert setup.fixed_face_ids == (24,)
    assert setup.temperature_C == 25.0
    assert setup.body_heat_power_W == 10.0
    assert setup.body_volume_m3 == pytest.approx(1.44e-5, rel=1e-6)
    assert setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.44e-5, rel=1e-6)
    assert setup.insulated_face_ids == (25, 26, 27, 28, 29)
    assert setup.end_time_s == 10.0 and setup.time_step_s == 1.0
    assert setup.element_size_mm == 1.5
    assert setup.material is not None
    assert setup.material.density_kg_m3 == 2700.0
    assert setup.material.thermal_conductivity_W_mK == 121.0
    assert setup.material.specific_heat_J_kgK == 900.0
    assert resolved.material_override == setup.material
    assert any("density" in item and "k=" in item and "cp=" in item for item in resolved.assumptions)
    assert any("初始温度" in item and "Workbench" in item for item in resolved.assumptions)
    assert any("Steady-State Thermal" in item and "Transient Thermal" in item for item in resolved.assumptions)
    data = resolved.to_dict()
    assert data["material_mode"] == "explicit_thermal_override"
    assert data["setup"]["fixed_face_ids"] == [24]
    assert data["setup"]["material"]["density_kg_m3"] == 2700.0
    assert "initial_temperature_C" not in data["setup"]


def test_chain_accepts_direct_dispatch_without_workflow(base_case, inventory) -> None:
    resolved = _resolve(make_case(base_case, workflow=False), inventory)
    assert resolved.setup.fixed_face_ids == (24,)
    assert resolved.material_mode == "explicit_thermal_override"


def test_chain_resolves_library_material_and_histories(base_case, inventory) -> None:
    payload = _payload(
        base_case,
        transient={
            "end_time_s": 10.0,
            "time_step_s": 0.5,
            "source_history": [
                {"time_s": 0.0, "value": 0.0},
                {"time_s": 1.0, "value": 10.0},
            ],
            "sink_temperature_history": [
                {"time_s": 0.0, "value": 25.0},
                {"time_s": 10.0, "value": 50.0},
            ],
        },
    )
    payload["materials"] = [{"target": "body:beam", "grade": "6061-T651"}]
    resolved = _resolve(CaseSpec.model_validate(payload), inventory)
    assert resolved.material_mode == "library_thermal_override"
    assert resolved.setup.material is not None
    assert resolved.setup.material.density_kg_m3 == 2700.0
    assert resolved.setup.material.thermal_conductivity_W_mK == 167.0
    assert resolved.setup.material.specific_heat_J_kgK == 896.0
    assert [p.value for p in resolved.setup.source_history] == [0.0, 10.0]
    assert [p.value for p in resolved.setup.sink_temperature_history] == [25.0, 50.0]
    assert "材质库" in resolved.assumptions[0]


def test_chain_model_default_material_opt_in(base_case, inventory) -> None:
    case = make_case(base_case, properties=None, workflow=False)
    with pytest.raises(MissingThermalTransientChainMaterialProperties, match="allow_model_default_material"):
        _resolve(case, inventory)
    resolved = _resolve(case, inventory, allow_model_default_material=True)
    assert resolved.material_mode == "model_default_unmodified"
    assert resolved.setup.material is None
    assert "allow_model_default_material=True" in resolved.assumptions[0]


def test_chain_face_source_convection_histories(base_case, inventory) -> None:
    payload = _payload(
        base_case,
        transient={
            "end_time_s": 10.0,
            "time_step_s": 1.0,
            "convection_ambient_history": [
                {"time_s": 0.0, "value": 25.0},
                {"time_s": 10.0, "value": 35.0},
            ],
            "convection_coefficient_history": [
                {"time_s": 0.0, "value": 10.0},
                {"time_s": 10.0, "value": 20.0},
            ],
        },
    )
    payload["selection_rules"]["face:F_tip"] = TIP_RULE.model_dump()
    payload["selection_rules"]["face:F_sides"] = FaceIdsRule(
        mode="face_ids", ids=[26, 27, 28, 29]
    ).model_dump()
    payload["thermal"] = {
        "sources": [{"target": "face:F_tip", "power_W": 10.0}],
        "ambient_C": 25.0,
        "convection_W_m2K": 10.0,
        "convection_targets": ["face:F_sides"],
    }
    resolved = _resolve(CaseSpec.model_validate(payload), inventory)
    setup = resolved.setup
    assert resolved.thermal_source_kind == "face"
    assert setup.heat_flow_face_ids == (25,)
    assert setup.heat_flow_W == 10.0
    assert setup.body_heat_power_W is None
    assert setup.convection_face_ids == (26, 27, 28, 29)
    assert setup.ambient_C == 25.0
    assert setup.film_coefficient_W_m2K == 10.0
    assert setup.insulated_face_ids == ()
    assert [p.value for p in setup.convection_ambient_history] == [25.0, 35.0]
    assert [p.value for p in setup.convection_coefficient_history] == [10.0, 20.0]


# ---------------------------------------------------------------------------
# Resolver: invalid combinations
# ---------------------------------------------------------------------------


def test_chain_missing_blocks_and_initial_temperature_conflict(base_case, inventory) -> None:
    case = make_case(base_case)
    with pytest.raises(MissingThermalTransientChainSpec, match="transient_thermal"):
        _resolve(case.model_copy(update={"transient_thermal": None}), inventory)
    with pytest.raises(MissingThermalTransientChainSpec, match="case.thermal"):
        _resolve(case.model_copy(update={"thermal": None}), inventory)
    spec = case.transient_thermal
    assert spec is not None
    bad = spec.model_copy(update={"initial_temperature_C": 25.0})
    with pytest.raises(ThermalTransientChainInitialTemperatureConflict, match="initial_temperature_C"):
        _resolve(case.model_copy(update={"transient_thermal": bad}), inventory)


@pytest.mark.parametrize(
    "workflow",
    [
        [
            {"id": "transient", "kind": "transient_thermal"},
            {"id": "steady", "kind": "steady_thermal", "depends_on": ["transient"]},
        ],
        [
            {"id": "steady", "kind": "steady_thermal"},
            {"id": "static", "kind": "static_structural", "depends_on": ["steady"]},
        ],
        [
            {"id": "steady", "kind": "steady_thermal"},
            {"id": "transient", "kind": "transient_thermal"},
        ],
    ],
)
def test_chain_rejects_non_linear_or_wrong_workflow(base_case, inventory, workflow) -> None:
    payload = _payload(base_case)
    payload["workflow"] = workflow
    if any(step["kind"] == "static_structural" for step in workflow):
        payload["loads"] = [{"type": "force", "target": "face:F_sink", "vector_N": (0.0, -1.0, 0.0)}]
    case = CaseSpec.model_validate(payload)
    with pytest.raises((UnsupportedThermalTransientChainScope, ValueError)):
        _resolve(case, inventory)


@pytest.mark.parametrize(
    "field",
    ["thermal_conductivity_W_mK", "specific_heat_J_kgK", "density_kg_m3"],
)
def test_chain_rejects_missing_k_cp_rho(base_case, inventory, field: str) -> None:
    payload = _payload(base_case)
    payload["materials"][0]["properties"][field] = None
    if field == "density_kg_m3":
        # density is required by StructuralProperties; bypass revalidation via
        # model_copy on a valid case to exercise the resolver guard.
        case = make_case(base_case)
        props = case.materials[0].properties
        assert props is not None
        bad_props = props.model_copy(update={"density_kg_m3": None})
        bad_material = case.materials[0].model_copy(update={"properties": bad_props})
        case = case.model_copy(update={"materials": [bad_material]})
        with pytest.raises(MissingThermalTransientChainMaterialProperties, match="density_kg_m3"):
            _resolve(case, inventory)
        with pytest.raises(MissingThermalTransientChainMaterialProperties, match="density_kg_m3"):
            _resolve(case, inventory, allow_model_default_material=True)
        return
    case = CaseSpec.model_validate(payload)
    with pytest.raises(MissingThermalTransientChainMaterialProperties, match=field):
        _resolve(case, inventory)
    with pytest.raises(MissingThermalTransientChainMaterialProperties, match=field):
        _resolve(case, inventory, allow_model_default_material=True)


def test_chain_rejects_support_material_source_and_boundary_errors(base_case, inventory) -> None:
    case = make_case(base_case)
    bad = case.model_copy(update={"supports": [case.supports[0], case.supports[0]]})
    with pytest.raises(UnsupportedThermalTransientChainScope, match="恰好一个 fixed support"):
        _resolve(bad, inventory)
    bad = case.model_copy(update={"materials": [case.materials[0], case.materials[0]]})
    with pytest.raises(UnsupportedThermalTransientChainScope, match="一个 materials"):
        _resolve(bad, inventory)
    thermal = case.thermal
    assert thermal is not None
    multi_source = thermal.model_copy(
        update={
            "sources": [
                HeatSource(target="body:beam", power_W=10.0),
                HeatSource(target="face:F_sink", power_W=5.0),
            ]
        }
    )
    with pytest.raises(UnsupportedThermalTransientChainScope, match="恰好一个热源"):
        _resolve(case.model_copy(update={"thermal": multi_source}), inventory)
    conflict = thermal.model_copy(
        update={"convection_W_m2K": 10.0, "convection_targets": ["face:F_sink"]}
    )
    with pytest.raises(ThermalTransientChainBoundaryConflict, match="重叠|冲突"):
        _resolve(case.model_copy(update={"thermal": conflict}), inventory)


def test_chain_rejects_unsupported_fields_and_convection_history_without_convection(
    base_case, inventory
) -> None:
    case = make_case(base_case, workflow=False)
    for update, needle in (
        ({"loads": [{"type": "force"}]}, "loads"),
        ({"gravity": {"direction": (0.0, -1.0, 0.0)}}, "gravity"),
        ({"requested_metrics": ["max_temperature"]}, "requested_metrics"),
        ({"coupling": "thermal_structural_one_way"}, "coupling"),
    ):
        with pytest.raises(UnsupportedThermalTransientChainScope, match=needle):
            _resolve(case.model_copy(update=update), inventory)
    spec = case.transient_thermal
    assert spec is not None
    bad = spec.model_copy(
        update={
            "convection_ambient_history": [
                ThermalHistoryPoint(time_s=0.0, value=25.0),
                ThermalHistoryPoint(time_s=10.0, value=30.0),
            ]
        }
    )
    with pytest.raises(UnsupportedThermalTransientChainScope, match="convection_ambient_history"):
        _resolve(case.model_copy(update={"transient_thermal": bad}), inventory)


def test_chain_rejects_strength_fields_and_invalid_history_and_element_size(
    base_case, inventory
) -> None:
    payload = _payload(base_case)
    payload["materials"][0]["properties"]["yield_strength_Pa"] = 5.0e8
    with pytest.raises(UnsupportedThermalTransientChainScope, match="yield_strength_Pa"):
        _resolve(CaseSpec.model_validate(payload), inventory)

    case = make_case(base_case)
    spec = case.transient_thermal
    assert spec is not None
    bad = spec.model_copy(
        update={
            "source_history": [
                ThermalHistoryPoint(time_s=0.5, value=0.0),
                ThermalHistoryPoint(time_s=5.0, value=10.0),
            ]
        }
    )
    with pytest.raises(InvalidThermalTransientChainHistory, match="time_s=0"):
        _resolve(case.model_copy(update={"transient_thermal": bad}), inventory)
    for value in (0.0, float("nan"), True):
        with pytest.raises(UnsupportedThermalTransientChainScope, match="element_size_mm"):
            _resolve(case, inventory, element_size_mm=value)


# ---------------------------------------------------------------------------
# Dataclass validation boundaries
# ---------------------------------------------------------------------------


def test_chain_setup_dataclass_valid_and_heat_generation() -> None:
    setup = _good_setup()
    assert setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.44e-5, rel=1e-9)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"active_body_indices": ()}, "active_body_indices"),
        ({"active_body_indices": (0, 1)}, "一个活动体"),
        ({"fixed_face_ids": ()}, "fixed_face_ids"),
        ({"heat_flow_face_ids": (25,), "heat_flow_W": 10.0}, "一个热源"),
        ({"heat_flow_face_ids": (25,), "heat_flow_W": 0.0, "body_heat_power_W": None, "body_volume_m3": None}, "heat_flow_W"),
        ({"end_time_s": 0.0}, "end_time_s"),
        ({"time_step_s": 11.0}, "time_step_s"),
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"temperature_C": -300.0}, "绝对零度"),
        ({"result_prefix": "bad prefix"}, "result_prefix"),
        ({"insulated_face_ids": (24,)}, "冲突"),
    ],
)
def test_chain_invalid_setup_rejected(changes: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _good_setup(**changes)


def test_chain_setup_rejects_convection_history_without_convection() -> None:
    with pytest.raises(ValueError, match="convection_ambient_history"):
        _good_setup(
            convection_ambient_history=(
                TransientThermalHistoryPoint(0.0, 25.0),
                TransientThermalHistoryPoint(1.0, 30.0),
            )
        )
    with pytest.raises(ValueError, match="convection_coefficient_history"):
        _good_setup(
            convection_coefficient_history=(
                TransientThermalHistoryPoint(0.0, 10.0),
                TransientThermalHistoryPoint(1.0, 20.0),
            )
        )


# ---------------------------------------------------------------------------
# Rendering: ASCII / compile / API and field assertions
# ---------------------------------------------------------------------------


def test_chain_setup_script_ascii_compiles_and_targets_both_analyses() -> None:
    setup = _good_setup(
        source_history=(
            TransientThermalHistoryPoint(0.0, 0.0),
            TransientThermalHistoryPoint(5.0, 10.0),
        ),
        sink_temperature_history=(
            TransientThermalHistoryPoint(0.0, 25.0),
            TransientThermalHistoryPoint(10.0, 50.0),
        ),
    )
    script = render_thermal_transient_chain_setup(setup)
    assert script.isascii()
    compile(script, "thermal_transient_chain_setup.py", "exec")
    assert "@ROUND_DIR@" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    assert "FIXED_FACE_IDS = [24]" in script
    assert "TEMPERATURE_C = 25.0" in script
    assert "BODY_POWER_ENABLED = True" in script
    assert "HEAT_GENERATION_W_M3 = 694444.444" in script
    assert "END_TIME_S = 10.0" in script
    assert "TIME_STEP_S = 1.0" in script
    assert "SOURCE_HISTORY_TIMES_S = [0.0, 5.0]" in script
    assert "SINK_TEMPERATURE_HISTORY_VALUES_C = [25.0, 50.0]" in script
    assert "MATERIAL_ENABLED = True" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert "MATERIAL_K = 121.0" in script
    assert "MATERIAL_CP = 900.0" in script
    # Two thermal analyses discriminated by type/name/initial-condition hints,
    # not by a PhysicsType-only assumption.
    assert "def classify_thermal_analysis(analysis):" in script
    assert "def find_analyses(model):" in script
    assert "len(thermal) != 2" in script
    assert 'cls == "steady"' in script and 'cls == "transient"' in script
    assert '"transient" in text' in script
    assert 'analysis_type == "static"' in script
    assert "initial_hint" in script and "InitialTimeStep" in script
    assert "could not discriminate the two thermal analyses" in script
    # Workbench result-link initial temperature object is required, not a
    # hand-written constant initial temperature.
    assert "imported_initial_temperature_objects" in script
    assert "check_transient_imported_initial_temperature(transient, steady)" in script
    assert "clean_text" not in script
    assert "initial_condition_links(transient, steady)" in script
    assert "transient_thermal_imported_initial_temperature_present" in script
    assert "AddInitialTemperature" not in script
    assert "INITIAL_TEMPERATURE_C" not in script
    # Spatial BCs on both analyses; histories only on transient.
    assert 'configure_thermal(steady, bodies, selection_enum, "steady", False)' in script
    assert 'configure_thermal(transient, bodies, selection_enum, "transient", True)' in script
    assert "configure_time_settings(transient)" in script
    assert "steady_thermal_setup" in script and "transient_thermal_setup" in script
    assert "analysis.AddTemperature()" in script
    assert "analysis.AddInternalHeatGeneration()" in script
    assert "analysis.AddPerfectlyInsulated()" in script
    assert "heat_generation_unit_scale(hg_unit)" in script
    assert "LoadVariationType.ConstantOrHeatFlow" in script
    assert "temp.Magnitude =" not in script
    assert "set_field_history(field, times, values)" in script
    assert "VariableDefinitionType.Discrete" in script
    assert 'use_histories and SOURCE_HISTORY_TIMES_S' in script
    # Time controls on transient only, same verified API.
    assert '("StepEndTime", float(END_TIME_S))' in script and 'setattr(settings, attr, Quantity(expected, "s"))' in script
    assert '("TimeStep", float(TIME_STEP_S))' in script
    assert '("InitialTimeStep", float(TIME_STEP_S))' in script
    assert '("MaximumTimeStep", float(TIME_STEP_S))' in script
    assert '("MinimumTimeStep", float(TIME_STEP_S))' in script
    # Shared material override writes density + k + cp in place.
    assert "material.GetEngineeringDataMaterial()" in script
    assert '"Density"' in script and '"Thermal Conductivity"' in script and '"Specific Heat"' in script
    assert "variable.SetDoubleData(0, float(value))" in script
    assert "model.Materials.RefreshMaterials()" in script
    assert "density_matches_request" in script
    assert "material_alpha_preserved" in script
    assert "cte_per_K" in script
    assert "model.Materials.GetChildren(DataModelObjectCategory.Material, True)" in script
    # Results for both analyses, mesh once, no direct solve in setup script.
    assert "steady.Solution.AddTemperature()" in script
    assert "transient.Solution.AddTemperature()" in script
    assert "CalculateTimeHistory = True" in script
    assert "model.Solve" not in script
    assert "mesh.UseAdaptiveSizing = False" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    ) < script.index("mesh.GenerateMesh()")
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script
    assert "write_text(STATUS_PATH, status)" in script


def test_chain_default_material_and_diagnostic_flags() -> None:
    setup = _good_setup(material=None)
    script = render_thermal_transient_chain_setup(setup)
    compile(script, "chain_default.py", "exec")
    assert "MATERIAL_ENABLED = False" in script
    assert "default_material_record(model, bodies)" in script
    diag = render_thermal_transient_chain_setup(setup, diagnostic_only=True)
    compile(diag, "chain_diag.py", "exec")
    assert "DIAGNOSTIC_ONLY = True" in diag


def test_chain_readback_script_ascii_compiles_and_audits_both_sides() -> None:
    setup = _good_setup()
    script = render_thermal_transient_chain_readback(setup)
    assert script.isascii()
    compile(script, "thermal_transient_chain_readback.py", "exec")
    assert "@ROUND_DIR@" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    assert "results_after_update.json" in script
    assert "ACTIVE_BODY_INDICES = [0]" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert "MATERIAL_K = 121.0" in script and "MATERIAL_CP = 900.0" in script
    assert "EXPECTED_ELEMENT_SIZE_MM = 2.0" in script
    assert "def classify_thermal_analysis(analysis):" in script
    assert "could not discriminate steady/transient thermal analyses" in script
    assert 'prefix + "_analysis_state"' in script
    assert 'prefix + "_solution_state"' in script
    assert "steady_thermal_result_TemperatureResult_" in script
    assert "transient_thermal_result_TemperatureResult_" in script
    assert "transient_thermal_imported_initial_temperature_kind" in script
    assert "transient_thermal_imported_initial_temperature_state" in script
    assert "transient_thermal_imported_initial_temperature_present" in script
    assert "transient_thermal_imported_initial_temperature_solved" in script
    assert "steady_thermal_analysis_solved" in script
    assert "transient_thermal_analysis_solved" in script
    assert "steady_thermal_temperature_result_solved" in script
    assert "transient_thermal_temperature_result_solved" in script
    assert "material_density_matches_request" in script
    assert "material_density_single_point" in script
    assert "material_k_matches_request" in script
    assert "material_cp_matches_request" in script
    assert "material_alpha_present" in script
    assert "mesh_adaptive_disabled" in script
    assert "mesh_element_size_matches_request" in script
    assert "solve.out" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script


def test_chain_readback_without_setup_uses_none_expectations() -> None:
    script = render_thermal_transient_chain_readback()
    assert script.isascii()
    compile(script, "thermal_transient_chain_readback_generic.py", "exec")
    assert "ACTIVE_BODY_INDICES = None" in script
    assert "MATERIAL_DENSITY = None" in script
    assert "EXPECTED_ELEMENT_SIZE_MM = None" in script
    assert "transient_thermal_imported_initial_temperature_state" in script


# ---------------------------------------------------------------------------
# Journal and runner pre-checks (no ANSYS launch)
# ---------------------------------------------------------------------------


def test_journal_is_ascii_links_two_thermal_systems_and_orders_calls(tmp_path) -> None:
    geom = Path("C:/ansys_work/probe/model.step")
    journal = render_thermal_transient_chain_journal(
        tmp_path,
        geometry_file=geom,
        setup_timeout_s=420,
        finalize_update=True,
    )
    assert journal.isascii()
    compile(journal, "journal.py", "exec")
    assert "Steady-State Thermal" in journal
    assert "Transient Thermal" in journal
    assert "GetTemplate(TemplateName=STEADY_THERMAL_TEMPLATE" in journal
    assert "GetTemplate(TemplateName=TRANSIENT_THERMAL_TEMPLATE" in journal
    assert "CreateSystemFromTemplateAndSystem(Template=transient_tpl, System=steady)" in journal
    assert "CreateSharesConnection" in journal
    assert "ImportFile(FilePath=GEOM_FILE)" in journal
    assert "steady.Update()" in journal and "transient.Update()" in journal
    # Import -> steady geometry update -> linked transient system -> ordered
    # finalize updates (steady solve before transient transfer/solve).
    assert journal.index("ImportFile(FilePath=GEOM_FILE)") < journal.index(
        "CreateSystemFromTemplateAndSystem"
    )
    finalize = journal.index("if FINALIZE_UPDATE:")
    steady_finalize = journal.index("steady.Update()", finalize)
    transient_finalize = journal.index("transient.Update()", finalize)
    assert steady_finalize < transient_finalize
    assert journal.index("CreateSystemFromTemplateAndSystem") < finalize
    assert "SendCommand" in journal
    assert 'read_text(os.path.join(ROUND_DIR, "unit_sync.py"))' in journal
    assert "after=StandardNMM" in journal
    assert "DONE" in journal and "FAILED" in journal
    assert "@" not in journal


def test_runner_rejects_existing_non_ascii_and_diagnostic(tmp_path) -> None:
    config = _good_setup()
    with pytest.raises(FileExistsError):
        run_thermal_transient_chain(
            tmp_path, geometry_file=Path("C:/ansys_work/model.step"), config=config
        )
    with pytest.raises(ValueError, match="ASCII"):
        run_thermal_transient_chain(
            tmp_path / "中文目录" / "run",
            geometry_file=Path("C:/ansys_work/model.step"),
            config=config,
        )
    with pytest.raises(ValueError, match="diagnostic_only"):
        run_thermal_transient_chain(
            tmp_path / "fresh",
            geometry_file=Path("C:/ansys_work/model.step"),
            config=config,
            diagnostic_only=True,
        )
    with pytest.raises(FileNotFoundError):
        run_thermal_transient_chain(
            tmp_path / "fresh2",
            geometry_file=Path("C:/ansys_work/missing.step"),
            config=config,
        )


def test_runner_writes_unit_sync_before_journal(tmp_path, monkeypatch) -> None:
    import subprocess

    config = _good_setup()
    geom = tmp_path / "model.step"
    geom.write_text("fake step", encoding="utf-8")
    run_dir = tmp_path / "fresh_unit_sync"

    class _Lease:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    class _Proc:
        pid = 4242

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(
        chain_module,
        "workbench_executable",
        lambda version="252": Path("RunWB2.exe"),
    )
    monkeypatch.setattr(chain_module, "SolverLease", _Lease)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc())
    result = run_thermal_transient_chain(run_dir, geometry_file=geom, config=config)
    assert result.returncode == 0
    assert (run_dir / "unit_sync.py").is_file()
    assert "StandardNMM" in (run_dir / "unit_sync.py").read_text(encoding="ascii")
    assert "unit_sync.py" in (run_dir / "journal.wbjn").read_text(encoding="ascii")
    setup_text = (run_dir / "mech_setup.py").read_text(encoding="ascii")
    readback_text = (run_dir / "mech_readback.py").read_text(encoding="ascii")
    assert "thermal_transient_chain" in setup_text
    assert "results_after_update.json" in readback_text


def test_chain_readback_is_explicitly_readback_only_in_verification() -> None:
    from cae_auto.verification import compare_initial_and_readback

    after = {
        "steady_thermal_result_TemperatureResult_maximum": "53.69 [C]",
        "steady_thermal_result_TemperatureResult_minimum": "25.0 [C]",
        "steady_thermal_result_TemperatureResult_average": "44.06 [C]",
        "transient_thermal_result_TemperatureResult_maximum": "53.69 [C]",
        "transient_thermal_result_TemperatureResult_minimum": "25.0 [C]",
        "transient_thermal_result_TemperatureResult_average": "44.06 [C]",
    }
    comparison = compare_initial_and_readback(
        {}, after, route="steady_thermal_transient_thermal"
    )
    assert comparison.ok is None
    assert comparison.classification() == "partial_unverified"
    assert comparison.readback_only_count == 6
    assert comparison.compared_count == 0
    assert comparison.mismatches == ()
    assert comparison.unverified == ()


def test_chain_readback_contains_time_and_initial_condition_checks() -> None:
    script = render_thermal_transient_chain_readback(_good_setup())
    assert "transient_step_end_time_matches_request" in script
    assert "transient_time_step_matches_request" in script
    assert "transient_thermal_initial_condition_link_present" in script
    assert "EXPECTED_END_TIME_S = 10.0" in script
    assert "EXPECTED_TIME_STEP_S = 1.0" in script


def test_transient_thermal_scripts_fail_closed_on_units_and_nonuniform() -> None:
    from cae_auto.ansys.transient_thermal import (
        TransientThermalSetup,
        render_transient_thermal_readback as render_single_readback,
    )

    setup = TransientThermalSetup(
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
    )
    readback = render_single_readback(setup)
    assert "clean_text" not in readback
    assert "initial_temperature_uniform" in readback
    assert "initial_temperature_matches_request" in readback
    assert "time_step_end_matches_request" in readback
    assert "time_step_matches_request" in readback
    setup_script = render_thermal_transient_chain_setup(_good_setup())
    assert "refusing index fallback" in setup_script
    assert "_require_material_units(before" in setup_script
    assert "density_unit_supported" in setup_script


def test_chain_metric_summary_reads_material_mode_from_setup_results() -> None:
    from cae_auto.pipeline import _summarize_metrics, _validate_metrics

    raw = {
        "setup_complete": "1",
        "material_mode": "modified_single_material_in_place",
    }
    after = {
        "steady_thermal_result_TemperatureResult_maximum": "53.69 [C]",
        "steady_thermal_result_TemperatureResult_minimum": "25.0 [C]",
        "steady_thermal_result_TemperatureResult_average": "44.06 [C]",
        "transient_thermal_result_TemperatureResult_maximum": "53.69 [C]",
        "transient_thermal_result_TemperatureResult_minimum": "25.0 [C]",
        "transient_thermal_result_TemperatureResult_average": "44.06 [C]",
        "steady_thermal_analysis_state": "Solved",
        "transient_thermal_analysis_state": "Solved",
        "transient_thermal_imported_initial_temperature_state": "Solved",
    }
    metrics = _summarize_metrics("steady_thermal_transient_thermal", raw, after)
    assert metrics["material_mode"] == "modified_single_material_in_place"
    assert _validate_metrics(metrics) is None


def test_readback_scripts_verify_history_tables_post_update() -> None:
    chain_rb = render_thermal_transient_chain_readback(_good_setup())
    assert chain_rb.isascii()
    compile(chain_rb, "chain_history_rb.py", "exec")
    assert "scan_history_fields(transient)" in chain_rb
    assert "temperature_history" in chain_rb and "_persisted" in chain_rb
    assert "internal_heat_generation_history" in chain_rb
    assert "source_history" not in chain_rb  # setup-only config; readback uses persisted tables

    from cae_auto.ansys.transient_thermal import (
        TransientThermalSetup,
        render_transient_thermal_readback as render_single_readback,
    )

    setup = TransientThermalSetup(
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
    )
    single_rb = render_single_readback(setup)
    compile(single_rb, "single_history_rb.py", "exec")
    assert "scan_history_fields(analysis)" in single_rb
    assert "temperature_history" in single_rb and "_persisted" in single_rb
    assert "heat_flow_history" in single_rb
