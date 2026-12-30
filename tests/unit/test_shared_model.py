"""Offline unit tests for the v1.3.1 shared_model analysis group (no ANSYS)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.mechanical_static_loads import (
    GravityLoad,
    MechanicalStaticLoadsSetup,
)
from cae_auto.ansys.shared_model import (
    SharedMaterialOverride,
    SharedModalConfig,
    SharedModelSetup,
    render_shared_model_readback,
    render_shared_model_setup,
    required_material_fields,
    shared_model_template_name,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    AnalysisChainSpec,
    BodyExtremeCentroidRule,
    BoltSpec,
    FaceIdsRule,
    FatigueSpec,
    ForceLoad as ForceSpec,
    GravitySpec,
    HarmonicExcitation,
    HarmonicFrequencyRange,
    HarmonicResponseSpec,
    HeatSource,
    MaterialSpec,
    MomentLoad as MomentSpec,
    PsdPoint,
    RandomVibrationSpec,
    ShockSrsSpec,
    SnPoint,
    SrsPoint,
    StructuralProperties,
    ThermalHistoryPoint,
    ThermalSpec,
    TopologyOptimizationSpec,
    TransientExcitation,
    TransientHistoryPoint,
    TransientStructuralSpec,
    TransientThermalSpec,
    WorkflowStep,
)
from cae_auto.planning.shared_model_resolver import (
    MissingSharedModelChain,
    UnsupportedSharedModelScope,
    build_shared_model_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "thermal_case"
ALL_PROPS = StructuralProperties(
    youngs_modulus_Pa=70.0e9,
    poisson_ratio=0.33,
    density_kg_m3=2700.0,
    thermal_conductivity_W_mK=121.0,
    specific_heat_J_kgK=900.0,
)
STRUCT_ONLY_PROPS = StructuralProperties(
    youngs_modulus_Pa=70.0e9,
    poisson_ratio=0.33,
    density_kg_m3=2700.0,
)
TIP_RULE = BodyExtremeCentroidRule(
    mode="body_extreme_centroid",
    bodies=[0],
    axis="X",
    side="max",
    tolerance_raw=1.0e-6,
    min_area_raw=100.0,
)
SIDES_RULE = FaceIdsRule(mode="face_ids", ids=[26, 27, 28, 29])

COMMON_KEYS = (
    "analysis_count",
    "expected_analysis_count",
    "analyses_inventory",
    "static_total_deformation_maximum",
    "static_equivalent_stress_maximum",
    "static_reaction_total",
    "static_result_TotalDeformation_maximum",
    "static_result_EquivalentStress_maximum",
    "static_result_ForceReaction_total",
    "steady_temperature_maximum",
    "steady_temperature_minimum",
    "steady_temperature_average",
    "transient_temperature_maximum",
    "transient_temperature_minimum",
    "transient_temperature_average",
    "transient_initial_temperature_readback",
    "transient_step_end_time_readback",
    "transient_time_step_readback",
    "modal_maximum_modes_read",
    "modal_first_frequency_Hz",
    "modal_max_frequency_Hz",
    "transfer_artifacts",
    "imported_loads",
    "modal_prestress_link",
    "result_transfer_detected",
    "material_mode",
    "active_material_names",
    "mesh_element_size_mm",
    "mesh_use_adaptive_sizing_readback",
)


@pytest.fixture(scope="module")
def base_case():
    return load_case_file(FIXTURE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads(
        (FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8")
    )


def _make_case(
    base_case,
    kinds,
    *,
    material=None,
    loads="default",
    gravity="default",
    thermal="default",
    transient_thermal="default",
    chain="default",
):
    rules = dict(base_case.selection_rules)
    rules["face:F_tip"] = TIP_RULE
    rules["face:F_sides"] = SIDES_RULE
    if material is None:
        material = MaterialSpec(
            target="body:beam", grade="AL-LIKE-K121", properties=ALL_PROPS
        )
    if loads == "default":
        if "static_structural" in kinds:
            loads = [
                ForceSpec(
                    type="force",
                    target="face:F_tip",
                    vector_N=(0.0, -20.0, 0.0),
                )
            ]
        else:
            loads = []
    if gravity == "default":
        gravity = (
            GravitySpec(direction=(0.0, -1.0, 0.0), acceleration_m_s2=9.80665)
            if "static_structural" in kinds
            else None
        )
    has_thermal_kind = any(
        kind in ("steady_thermal", "transient_thermal") for kind in kinds
    )
    if thermal == "default":
        thermal = (
            ThermalSpec(
                sources=[HeatSource(target="body:beam", power_W=10.0)],
                ambient_C=25.0,
            )
            if has_thermal_kind
            else None
        )
    if transient_thermal == "default":
        if "transient_thermal" in kinds:
            transient_thermal = TransientThermalSpec(
                end_time_s=10.0,
                time_step_s=1.0,
                initial_temperature_C=25.0,
            )
        else:
            transient_thermal = None
    if chain == "default":
        chain = AnalysisChainSpec(type="shared_model", analyses=list(kinds))
    return base_case.model_copy(
        update={
            "materials": [material],
            "loads": list(loads),
            "gravity": gravity,
            "thermal": thermal,
            "transient_thermal": transient_thermal,
            "selection_rules": rules,
            "analysis_chain": chain,
        }
    )


def _resolve(case, inventory, **kwargs):
    return build_shared_model_setup_from_case(case, inventory, **kwargs)


# ---------------------------------------------------------------------------
# Resolver: valid paths
# ---------------------------------------------------------------------------


def test_static_plus_steady_shares_model_and_keeps_independent_boundaries(
    base_case, inventory
) -> None:
    resolved = _resolve(
        _make_case(base_case, ["static_structural", "steady_thermal"]), inventory
    )
    setup = resolved.setup
    assert resolved.template_name == "Static Structural"
    assert setup.template_name == "Static Structural"
    assert setup.kinds == ("static_structural", "steady_thermal")
    assert resolved.active_body_ids == (0,)
    assert setup.active_body_indices == (0,)
    assert setup.fixed_face_ids == (24,)
    assert setup.element_size_mm == 2.0
    assert setup.material is not None
    assert setup.material.label == "AL-LIKE-K121"
    assert setup.material.applied_fields() == (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
    )
    assert setup.static is not None
    assert setup.static.fixed_face_ids == (24,)
    assert setup.static.forces[0].face_ids == (25,)
    assert setup.static.gravity is not None
    assert setup.steady_thermal is not None
    assert setup.steady_thermal.temperature_face_ids == (24,)
    assert setup.steady_thermal.temperature_C == 25.0
    assert setup.steady_thermal.body_heat_power_W == 10.0
    assert setup.steady_thermal.insulated_face_ids == (25, 26, 27, 28, 29)
    assert setup.transient_thermal is None and setup.modal is None
    assert {audit.selector for audit in resolved.audits} == {
        "body:beam",
        "face:F_sink",
        "face:F_tip",
    }
    text = "\n".join(resolved.assumptions)
    assert "不建立任何结果传递链接" in text
    assert "共享 Geometry" in text
    assert "Fixed Support" in text
    data = resolved.to_dict()
    assert data["template_name"] == "Static Structural"
    assert data["setup"]["kinds"] == ["static_structural", "steady_thermal"]
    assert data["setup"]["material"]["thermal_conductivity_W_mK"] == 121.0


def test_steady_plus_transient_thermal_requires_initial_temp_and_shares_boundaries(
    base_case, inventory
) -> None:
    transient = TransientThermalSpec(
        end_time_s=10.0,
        time_step_s=1.0,
        initial_temperature_C=25.0,
        source_history=[
            ThermalHistoryPoint(time_s=0.0, value=10.0),
            ThermalHistoryPoint(time_s=5.0, value=20.0),
        ],
    )
    resolved = _resolve(
        _make_case(
            base_case,
            ["steady_thermal", "transient_thermal"],
            transient_thermal=transient,
        ),
        inventory,
    )
    setup = resolved.setup
    assert resolved.template_name == "Steady-State Thermal"
    assert setup.kinds == ("steady_thermal", "transient_thermal")
    assert setup.static is None and setup.modal is None
    assert setup.steady_thermal is not None and setup.transient_thermal is not None
    assert setup.steady_thermal.temperature_face_ids == (24,)
    assert setup.transient_thermal.temperature_face_ids == (24,)
    assert setup.transient_thermal.initial_temperature_C == 25.0
    assert setup.transient_thermal.end_time_s == 10.0
    assert setup.transient_thermal.time_step_s == 1.0
    assert setup.transient_thermal.source_history[1].value == 20.0
    assert setup.material is not None
    assert required_material_fields(setup.kinds) == (
        "density_kg_m3",
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
    )
    script = render_shared_model_setup(setup)
    assert script.isascii()
    compile(script, "shared_model_steady_transient.py", "exec")
    assert 'TEMPLATE_NAME = "Steady-State Thermal"' in script
    assert "AddTransientThermalAnalysis" in script
    assert "configure_steady_thermal(" in script
    assert "configure_transient_thermal(" in script
    assert "STATIC_ENABLED = False" in script
    assert "MODAL_ENABLED = False" in script
    assert script.count("mesh.GenerateMesh()") == 1
    assert "INITIAL_TEMPERATURE_C = 25.0" in script
    assert "END_TIME_S = 10.0" in script
    assert "TIME_STEP_S = 1.0" in script
    assert "SOURCE_HISTORY_VALUES_W = [10.0, 20.0]" in script


def test_static_plus_modal_adds_modal_without_prestress_link(
    base_case, inventory
) -> None:
    resolved = _resolve(
        _make_case(base_case, ["static_structural", "modal"]), inventory
    )
    setup = resolved.setup
    assert resolved.template_name == "Static Structural"
    assert setup.modal is not None
    assert setup.modal.maximum_modes == 6
    assert setup.steady_thermal is None and setup.transient_thermal is None
    script = render_shared_model_setup(setup)
    compile(script, "shared_model_static_modal.py", "exec")
    assert "model.AddModalAnalysis()" in script
    assert 'configure_static(analyses["static_structural"]' in script
    assert 'configure_modal(analyses["modal"])' in script
    assert "MaximumModesToFind" in script
    assert "PreStressEnvironmentModalIC =" not in script
    assert "ModalEnvironmentPSDIC =" not in script
    assert "ModalEnvironmentTransientMSUPIC =" not in script
    assert "CreateSystemFromTemplateAndSystem" not in script
    rb = render_shared_model_readback(setup)
    compile(rb, "shared_model_static_modal_rb.py", "exec")
    assert '"modal_maximum_modes_read"' in rb
    assert '"modal_prestress_link"' in rb
    assert '"transfer_artifacts"' in rb


def test_all_four_kinds_template_priority_and_scripts(base_case, inventory) -> None:
    resolved = _resolve(
        _make_case(
            base_case,
            [
                "modal",
                "transient_thermal",
                "steady_thermal",
                "static_structural",
            ],
        ),
        inventory,
    )
    setup = resolved.setup
    assert resolved.template_name == "Static Structural"
    assert setup.kinds == (
        "modal",
        "transient_thermal",
        "steady_thermal",
        "static_structural",
    )
    assert setup.static is not None
    assert setup.steady_thermal is not None
    assert setup.transient_thermal is not None
    assert setup.modal is not None
    assert setup.modal.maximum_modes == 6

    setup_script = render_shared_model_setup(setup)
    assert setup_script.isascii()
    compile(setup_script, "shared_model_setup_all.py", "exec")
    assert "@" not in setup_script.replace("@ROUND_DIR@", "")
    # Analysis creation APIs for the missing analyses.
    assert "AddStaticStructuralAnalysis" in setup_script
    assert "AddSteadyStateThermalAnalysis" in setup_script
    assert "AddTransientThermalAnalysis" in setup_script
    assert "AddModalAnalysis" in setup_script
    # Every analysis gets its own independent boundary configuration.
    assert 'configure_static(analyses["static_structural"]' in setup_script
    assert 'configure_steady_thermal(' in setup_script
    assert 'analyses["steady_thermal"]' in setup_script
    assert 'configure_transient_thermal(' in setup_script
    assert 'analyses["transient_thermal"]' in setup_script
    assert 'configure_modal(analyses["modal"])' in setup_script
    assert setup_script.count("analysis.AddFixedSupport()") == 2
    assert setup_script.count("analysis.AddTemperature()") == 1
    # Shared mesh generated only once.
    assert setup_script.count("mesh.GenerateMesh()") == 1
    assert "do_mesh(model)" in setup_script
    # No result-transfer links and fail-closed transfer artifact checks.
    assert "CreateSystemFromTemplateAndSystem" not in setup_script
    assert "PreStressEnvironmentModalIC =" not in setup_script
    assert "ModalEnvironmentPSDIC =" not in setup_script
    assert "RES[\"transfer_artifacts\"]" in setup_script
    assert '"imported_loads"' in setup_script
    # Shared model result keys and status markers.
    assert 'RES["setup_complete"] = "1"' in setup_script
    assert 'RES["generator"] = "shared_model"' in setup_script
    assert 'RES["readback_status"] = "OK"' in setup_script
    assert "model.Solve(True)" in setup_script
    assert "analysis.Solution.Solve(True)" in setup_script
    for key in COMMON_KEYS:
        assert key in setup_script, f"setup script missing key {key}"

    readback_script = render_shared_model_readback(setup)
    assert readback_script.isascii()
    compile(readback_script, "shared_model_readback_all.py", "exec")
    assert "@" not in readback_script.replace("@ROUND_DIR@", "")
    assert 'write_json("results_after_update.json", OUT)' in readback_script
    assert 'OUT["readback_status"] = "OK"' in readback_script
    assert 'OUT["readback_status"] = "FAIL"' in readback_script
    assert 'EXPECTED_KINDS = ["modal", "transient_thermal", "steady_thermal", "static_structural"]' in readback_script
    # Per-analysis state keys are emitted through the prefix/alias helpers.
    assert 'write_state_keys("static", ["static_structural"], analysis)' in setup_script
    assert 'write_state_keys("steady", ["steady_thermal"], analysis)' in setup_script
    assert 'write_state_keys("transient", ["transient_thermal"], analysis)' in setup_script
    assert 'write_state_keys("modal", [], analysis)' in setup_script
    assert '"static_structural": "static"' in readback_script
    assert '"steady_thermal": "steady"' in readback_script
    assert '"transient_thermal": "transient"' in readback_script
    assert '"modal": "modal"' in readback_script
    assert 'OUT[prefix + "_analysis_state"]' in readback_script
    assert 'OUT[prefix + "_solution_state"]' in readback_script
    assert 'OUT[alias + "_analysis_state"]' in readback_script
    for key in COMMON_KEYS:
        assert key in readback_script, f"readback script missing key {key}"
    assert '"analysis_count"' in readback_script
    assert '"expected_analysis_count"' in readback_script
    assert 'checks["no_transfer_artifacts"]' in readback_script
    assert 'checks["no_modal_result_transfer_links"]' in readback_script
    assert 'checks["transient_initial_temperature_matches_request"]' in readback_script
    assert 'checks["modal_maximum_modes_matches_request"]' in readback_script
    assert 'checks["mesh_element_size_matches_request"]' in readback_script
    assert 'checks["fixed_face_bindings_match"]' in readback_script


def test_template_priority_without_static(base_case, inventory) -> None:
    assert shared_model_template_name(["modal", "steady_thermal"]) == "Steady-State Thermal"
    assert shared_model_template_name(["modal", "transient_thermal"]) == "Transient Thermal"
    assert shared_model_template_name(["modal"]) == "Modal"
    resolved = _resolve(
        _make_case(base_case, ["modal", "transient_thermal"]), inventory
    )
    assert resolved.template_name == "Transient Thermal"
    assert resolved.setup.static is None
    assert resolved.setup.transient_thermal is not None
    assert resolved.setup.modal is not None
    script = render_shared_model_setup(resolved.setup)
    compile(script, "shared_model_transient_modal.py", "exec")
    assert 'TEMPLATE_NAME = "Transient Thermal"' in script
    assert "AddModalAnalysis" in script
    assert "configure_modal(" in script


def test_static_plus_modal_allows_struct_only_material(base_case, inventory) -> None:
    material = MaterialSpec(
        target="body:beam", grade="STRUCT-ONLY", properties=STRUCT_ONLY_PROPS
    )
    resolved = _resolve(
        _make_case(
            base_case,
            ["static_structural", "modal"],
            material=material,
        ),
        inventory,
    )
    setup = resolved.setup
    assert setup.material is not None
    assert setup.material.applied_fields() == (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
    )
    assert setup.material.thermal_conductivity_W_mK is None
    assert setup.material.specific_heat_J_kgK is None
    script = render_shared_model_setup(setup)
    assert "MATERIAL_K = None" in script
    assert "MATERIAL_CP = None" in script
    assert "MATERIAL_E_PA = 70000000000.0" in script


def test_material_library_grade_resolves_shared_card(base_case, inventory) -> None:
    material = MaterialSpec(target="body:beam", grade="6061-T651")
    resolved = _resolve(
        _make_case(
            base_case,
            ["static_structural", "steady_thermal"],
            material=material,
        ),
        inventory,
    )
    setup = resolved.setup
    assert setup.material is not None
    assert setup.material.youngs_modulus_Pa == pytest.approx(68.9e9)
    assert setup.material.density_kg_m3 == pytest.approx(2700.0)
    assert setup.material.thermal_conductivity_W_mK == pytest.approx(167.0)
    assert setup.material.specific_heat_J_kgK == pytest.approx(896.0)
    text = "\n".join(resolved.assumptions)
    assert "材质库" in text and "6061-T651" in text


def test_allow_model_default_material_opt_in(base_case, inventory) -> None:
    material = MaterialSpec(target="body:beam", grade="MODEL_DEFAULT")
    case = _make_case(
        base_case,
        ["static_structural", "modal"],
        material=material,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="allow_model_default_material"):
        _resolve(case, inventory)
    resolved = _resolve(case, inventory, allow_model_default_material=True)
    setup = resolved.setup
    assert setup.material is None
    assert setup.static is not None
    assert setup.static.material is None
    assert "allow_model_default_material=True" in resolved.assumptions[0]
    script = render_shared_model_setup(setup)
    compile(script, "shared_model_default_material.py", "exec")
    assert "MATERIAL_ENABLED = False" in script
    rb = render_shared_model_readback(setup)
    compile(rb, "shared_model_default_material_rb.py", "exec")
    assert "MATERIAL_ENABLED = False" in rb
    assert '"model_default_unmodified"' in rb


def test_unknown_material_grade_rejected_even_with_model_default_flag(
    base_case, inventory
) -> None:
    material = MaterialSpec(target="body:beam", grade="UNKNOWN_GRADE")
    case = _make_case(
        base_case,
        ["static_structural", "modal"],
        material=material,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="unknown_material_grade"):
        _resolve(case, inventory)
    with pytest.raises(UnsupportedSharedModelScope, match="unknown_material_grade"):
        _resolve(case, inventory, allow_model_default_material=True)


def test_allow_model_default_material_with_thermal_group(
    base_case, inventory
) -> None:
    material = MaterialSpec(target="body:beam", grade="MODEL_DEFAULT")
    case = _make_case(
        base_case,
        ["steady_thermal", "transient_thermal"],
        material=material,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="allow_model_default_material"):
        _resolve(case, inventory)
    resolved = _resolve(case, inventory, allow_model_default_material=True)
    setup = resolved.setup
    assert setup.material is None
    assert setup.steady_thermal is not None and setup.transient_thermal is not None
    assert "allow_model_default_material=True" in resolved.assumptions[0]
    script = render_shared_model_setup(setup)
    compile(script, "shared_model_default_thermal.py", "exec")
    assert "MATERIAL_ENABLED = False" in script


def test_implicit_convection_default_rejected(base_case, inventory) -> None:
    thermal = ThermalSpec(
        sources=[HeatSource(target="body:beam", power_W=10.0)],
        ambient_C=25.0,
        convection_W_m2K=10.0,
    )
    case = _make_case(
        base_case,
        ["static_structural", "steady_thermal"],
        thermal=thermal,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="convection_targets"):
        _resolve(case, inventory)


def test_resolved_to_dict_is_json_serializable(base_case, inventory) -> None:
    resolved = _resolve(
        _make_case(
            base_case,
            ["static_structural", "steady_thermal", "modal"],
        ),
        inventory,
    )
    payload = json.dumps(resolved.to_dict(), ensure_ascii=False)
    assert "static_structural" in payload
    assert "modal" in payload


def test_transient_thermal_histories_rendered_and_in_assumptions(
    base_case, inventory
) -> None:
    transient = TransientThermalSpec(
        end_time_s=5.0,
        time_step_s=0.5,
        initial_temperature_C=20.0,
        source_history=[
            ThermalHistoryPoint(time_s=0.0, value=5.0),
            ThermalHistoryPoint(time_s=5.0, value=15.0),
        ],
        sink_temperature_history=[
            ThermalHistoryPoint(time_s=0.0, value=25.0),
            ThermalHistoryPoint(time_s=5.0, value=30.0),
        ],
        convection_ambient_history=[
            ThermalHistoryPoint(time_s=0.0, value=25.0),
            ThermalHistoryPoint(time_s=5.0, value=28.0),
        ],
        convection_coefficient_history=[
            ThermalHistoryPoint(time_s=0.0, value=10.0),
            ThermalHistoryPoint(time_s=5.0, value=20.0),
        ],
    )
    thermal = ThermalSpec(
        sources=[HeatSource(target="body:beam", power_W=10.0)],
        ambient_C=25.0,
        convection_W_m2K=10.0,
        convection_targets=["face:F_sides"],
    )
    resolved = _resolve(
        _make_case(
            base_case,
            ["steady_thermal", "transient_thermal"],
            thermal=thermal,
            transient_thermal=transient,
        ),
        inventory,
    )
    setup = resolved.setup
    assert setup.transient_thermal is not None
    script = render_shared_model_setup(setup)
    compile(script, "shared_model_histories.py", "exec")
    assert "SINK_TEMPERATURE_HISTORY_VALUES_C = [25.0, 30.0]" in script
    assert "SOURCE_HISTORY_VALUES_W = [5.0, 15.0]" in script
    assert "CONVECTION_AMBIENT_HISTORY_VALUES_C = [25.0, 28.0]" in script
    assert "CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K = [10.0, 20.0]" in script
    assert "set_field_history(" in script
    assert "transient_time_history_tables_json" in script
    assert any("source_history" in item for item in resolved.assumptions)


# ---------------------------------------------------------------------------
# Resolver: invalid combinations
# ---------------------------------------------------------------------------


def test_missing_or_non_shared_chain_rejected(base_case, inventory) -> None:
    case = _make_case(base_case, ["static_structural", "steady_thermal"])
    with pytest.raises(MissingSharedModelChain, match="analysis_chain"):
        _resolve(case.model_copy(update={"analysis_chain": None}), inventory)
    with pytest.raises(MissingSharedModelChain, match="analysis_chain"):
        _resolve(case.model_copy(update={"analysis_chain": "shared_model"}), inventory)
    coupled = AnalysisChainSpec.model_construct(
        id=None, type="result_coupled", steps=["static_structural", "modal"], analyses=None
    )
    with pytest.raises(MissingSharedModelChain, match="analysis_chain"):
        _resolve(case.model_copy(update={"analysis_chain": coupled}), inventory)


def test_single_and_duplicate_and_complex_kinds_rejected(base_case, inventory) -> None:
    single = _make_case(
        base_case,
        ["modal"],
        chain=AnalysisChainSpec(type="shared_model", analyses=["modal"]),
    )
    with pytest.raises(UnsupportedSharedModelScope, match="至少需要 2"):
        _resolve(single, inventory)
    duplicate = _make_case(
        base_case,
        ["modal"],
        chain=AnalysisChainSpec(type="shared_model", analyses=["modal", "modal"]),
    )
    with pytest.raises(UnsupportedSharedModelScope, match="同类型"):
        _resolve(duplicate, inventory)
    complex_case = _make_case(
        base_case,
        ["static_structural"],
        loads=[ForceSpec(type="force", target="face:F_tip", vector_N=(0.0, -20.0, 0.0))],
        gravity=GravitySpec(direction=(0.0, -1.0, 0.0)),
        chain=AnalysisChainSpec(
            type="shared_model", analyses=["static_structural", "random_vibration"]
        ),
    )
    with pytest.raises(UnsupportedSharedModelScope, match="random_vibration"):
        _resolve(complex_case, inventory)
    unknown_chain = AnalysisChainSpec.model_construct(
        id=None,
        type="shared_model",
        steps=None,
        analyses=["static_structural", "bogus_kind"],
    )
    unknown_case = _make_case(
        base_case,
        ["static_structural"],
        loads=[ForceSpec(type="force", target="face:F_tip", vector_N=(0.0, -20.0, 0.0))],
        gravity=GravitySpec(direction=(0.0, -1.0, 0.0)),
        chain=unknown_chain,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="bogus_kind"):
        _resolve(unknown_case, inventory)


def test_missing_k_cp_rejected_but_transient_missing_initial_temp_rejected(
    base_case, inventory
) -> None:
    material = MaterialSpec(
        target="body:beam", grade="NO-K-CP", properties=STRUCT_ONLY_PROPS
    )
    case = _make_case(
        base_case,
        ["static_structural", "steady_thermal"],
        material=material,
    )
    with pytest.raises(
        UnsupportedSharedModelScope, match="thermal_conductivity_W_mK|specific_heat_J_kgK"
    ):
        _resolve(case, inventory)

    partial = ALL_PROPS.model_copy(update={"specific_heat_J_kgK": None})
    case2 = _make_case(
        base_case,
        ["static_structural", "steady_thermal"],
        material=MaterialSpec(target="body:beam", grade="NO-CP", properties=partial),
    )
    with pytest.raises(UnsupportedSharedModelScope, match="specific_heat_J_kgK"):
        _resolve(case2, inventory)

    transient = TransientThermalSpec(
        end_time_s=10.0, time_step_s=1.0, initial_temperature_C=None
    )
    case3 = _make_case(
        base_case,
        ["steady_thermal", "transient_thermal"],
        transient_thermal=transient,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="initial_temperature_C"):
        _resolve(case3, inventory)
    with pytest.raises(UnsupportedSharedModelScope, match="initial_temperature_C"):
        _resolve(case3, inventory, allow_model_default_material=True)


def test_strength_fields_rejected(base_case, inventory) -> None:
    with_strength = ALL_PROPS.model_copy(update={"yield_strength_Pa": 5.0e8})
    case = _make_case(
        base_case,
        ["static_structural", "steady_thermal"],
        material=MaterialSpec(
            target="body:beam", grade="STRENGTH", properties=with_strength
        ),
    )
    with pytest.raises(UnsupportedSharedModelScope, match="yield_strength_Pa"):
        _resolve(case, inventory)


def test_structural_blocks_require_matching_kinds(base_case, inventory) -> None:
    loads_without_static = _make_case(
        base_case,
        ["steady_thermal", "modal"],
        loads=[ForceSpec(type="force", target="face:F_tip", vector_N=(0.0, -20.0, 0.0))],
        gravity=None,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="只适用于"):
        _resolve(loads_without_static, inventory)

    thermal_without_kind = _make_case(
        base_case,
        ["static_structural", "modal"],
        thermal=ThermalSpec(
            sources=[HeatSource(target="body:beam", power_W=10.0)],
            ambient_C=25.0,
        ),
    )
    with pytest.raises(UnsupportedSharedModelScope, match="thermal"):
        _resolve(thermal_without_kind, inventory)

    thermal_missing = _make_case(
        base_case,
        ["static_structural", "steady_thermal"],
        thermal=None,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="thermal"):
        _resolve(thermal_missing, inventory)

    transient_without_kind = _make_case(
        base_case,
        ["static_structural", "steady_thermal"],
        transient_thermal=TransientThermalSpec(
            end_time_s=1.0, time_step_s=0.1, initial_temperature_C=25.0
        ),
    )
    with pytest.raises(UnsupportedSharedModelScope, match="transient_thermal"):
        _resolve(transient_without_kind, inventory)

    transient_missing = _make_case(
        base_case,
        ["steady_thermal", "transient_thermal"],
        transient_thermal=None,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="transient_thermal"):
        _resolve(transient_missing, inventory)


def test_missing_static_load_and_boundary_problems_rejected(
    base_case, inventory
) -> None:
    no_load = _make_case(
        base_case,
        ["static_structural", "modal"],
        loads=[],
        gravity=None,
    )
    with pytest.raises(UnsupportedSharedModelScope, match="机械载荷"):
        _resolve(no_load, inventory)

    moment_case = _make_case(
        base_case,
        ["static_structural", "modal"],
        loads=[
            MomentSpec(type="moment", target="face:F_tip", vector_Nm=(0.0, 1.0, 0.0))
        ],
    )
    with pytest.raises(UnsupportedSharedModelScope, match="moment"):
        _resolve(moment_case, inventory)

    case = _make_case(base_case, ["static_structural", "steady_thermal"])
    with pytest.raises(UnsupportedSharedModelScope, match="恰好一个 fixed support"):
        _resolve(
            case.model_copy(update={"supports": [case.supports[0], case.supports[0]]}),
            inventory,
        )

    multiple_sources = case.thermal.model_copy(
        update={
            "sources": [
                HeatSource(target="body:beam", power_W=10.0),
                HeatSource(target="face:F_tip", power_W=5.0),
            ]
        }
    )
    with pytest.raises(UnsupportedSharedModelScope, match="恰好一个热源"):
        _resolve(
            case.model_copy(update={"thermal": multiple_sources}),
            inventory,
        )

    no_ambient = case.thermal.model_copy(update={"ambient_C": None})
    with pytest.raises(UnsupportedSharedModelScope, match="ambient_C"):
        _resolve(case.model_copy(update={"thermal": no_ambient}), inventory)

    material = case.materials[0]
    with pytest.raises(UnsupportedSharedModelScope, match="单材料"):
        _resolve(
            case.model_copy(update={"materials": [material, material]}),
            inventory,
        )


@pytest.mark.parametrize(
    "update",
    [
        {"requested_metrics": ["max_temperature"]},
        {"coupling": "thermal_structural_one_way"},
        {"bolts": [BoltSpec(id="b1", position_mm=(10.0, 0.0, 0.0))]},
        {
            "random_vibration": RandomVibrationSpec(
                direction="X",
                psd=[
                    PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.01),
                    PsdPoint(frequency_Hz=20.0, psd_g2_Hz=0.01),
                ],
            )
        },
        {
            "shock": ShockSrsSpec(
                kind="srs",
                direction="X",
                spectrum=[
                    SrsPoint(frequency_Hz=10.0, acceleration_g=1.0),
                    SrsPoint(frequency_Hz=20.0, acceleration_g=1.0),
                ],
            )
        },
        {"workflow": [WorkflowStep(id="a", kind="steady_thermal")]},
        {
            "harmonic_response": HarmonicResponseSpec(
                method="msup",
                excitation=HarmonicExcitation(
                    type="force", target="face:F_tip", amplitude=1.0
                ),
                frequency_range=HarmonicFrequencyRange(
                    start_Hz=10.0, end_Hz=100.0, points=5
                ),
                damping_ratio=0.02,
            )
        },
        {
            "transient_structural": TransientStructuralSpec(
                method="msup",
                end_time_s=1.0,
                time_step_s=0.1,
                excitation=TransientExcitation(
                    type="force",
                    target="face:F_tip",
                    history=[
                        TransientHistoryPoint(time_s=0.0, value=0.0),
                        TransientHistoryPoint(time_s=1.0, value=1.0),
                    ],
                ),
                damping_ratio=0.02,
            )
        },
        {
            "fatigue": FatigueSpec(
                method="stress_life",
                sn_curve=[
                    SnPoint(stress_amplitude_Pa=1.0e8, cycles=1000.0),
                    SnPoint(stress_amplitude_Pa=2.0e8, cycles=100000.0),
                ],
            )
        },
        {
            "topology_optimization": TopologyOptimizationSpec(
                design_region="body:beam", volume_fraction_percent=50.0
            )
        },
    ],
)
def test_unsupported_top_level_blocks_rejected(base_case, inventory, update) -> None:
    case = _make_case(base_case, ["static_structural", "steady_thermal"]).model_copy(
        update=update
    )
    with pytest.raises(UnsupportedSharedModelScope, match="不支持"):
        _resolve(case, inventory)


def test_missing_selection_rule_and_bad_element_size_rejected(
    base_case, inventory
) -> None:
    case = _make_case(base_case, ["static_structural", "steady_thermal"])
    rules = dict(case.selection_rules)
    rules.pop("face:F_tip")
    bad = case.model_copy(
        update={
            "loads": [
                ForceSpec(
                    type="force",
                    target="face:missing_rule",
                    vector_N=(0.0, -20.0, 0.0),
                )
            ],
            "selection_rules": rules,
        }
    )
    with pytest.raises(UnsupportedSharedModelScope, match="selection_rules"):
        _resolve(bad, inventory)
    with pytest.raises(UnsupportedSharedModelScope, match="element_size_mm"):
        _resolve(case, inventory, element_size_mm=0.0)
    with pytest.raises(UnsupportedSharedModelScope, match="element_size_mm"):
        _resolve(case, inventory, element_size_mm=float("nan"))


# ---------------------------------------------------------------------------
# Dataclass validation boundaries and helpers
# ---------------------------------------------------------------------------


def _good_static_setup() -> MechanicalStaticLoadsSetup:
    return MechanicalStaticLoadsSetup(
        active_body_indices=(0,),
        fixed_face_ids=(24,),
        element_size_mm=2.0,
        gravity=GravityLoad(9.80665, (0.0, -1.0, 0.0)),
        material=SingleMaterialOverride("AL", 70.0e9, 0.33, 2700.0),
    )


def _good_shared_setup(**changes) -> SharedModelSetup:
    kwargs = dict(
        kinds=("static_structural", "modal"),
        template_name="Static Structural",
        active_body_indices=(0,),
        fixed_face_ids=(24,),
        element_size_mm=2.0,
        material=SharedMaterialOverride(
            label="AL",
            youngs_modulus_Pa=70.0e9,
            poisson_ratio=0.33,
            density_kg_m3=2700.0,
        ),
        static=_good_static_setup(),
        modal=SharedModalConfig(),
    )
    kwargs.update(changes)
    return SharedModelSetup(**kwargs)


def test_required_material_fields_union() -> None:
    assert required_material_fields(["static_structural", "modal"]) == (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
    )
    assert required_material_fields(["steady_thermal", "transient_thermal"]) == (
        "density_kg_m3",
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
    )
    assert required_material_fields(["modal", "transient_thermal"]) == (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
    )
    assert required_material_fields(["static_structural", "steady_thermal"]) == (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
    )


def test_shared_model_setup_validation_boundaries() -> None:
    setup = _good_shared_setup()
    assert setup.template_name == "Static Structural"
    with pytest.raises(ValueError, match="至少需要 2"):
        _good_shared_setup(kinds=("modal",))
    with pytest.raises(ValueError, match="重复"):
        _good_shared_setup(
            kinds=("modal", "modal"),
            static=None,
        )
    with pytest.raises(ValueError, match="template_name"):
        _good_shared_setup(template_name="Modal")
    full_material = SharedMaterialOverride(
        label="AL",
        youngs_modulus_Pa=70.0e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
        thermal_conductivity_W_mK=121.0,
        specific_heat_J_kgK=900.0,
    )
    with pytest.raises(ValueError, match="对应配置为 None"):
        _good_shared_setup(
            kinds=("static_structural", "steady_thermal"),
            material=full_material,
            modal=None,
        )
    with pytest.raises(ValueError, match="对应配置为 None"):
        _good_shared_setup(
            kinds=("static_structural", "steady_thermal"),
            material=full_material,
            steady_thermal=None,
            modal=None,
        )
    with pytest.raises(ValueError, match="fixed_face_ids"):
        _good_shared_setup(
            static=_good_static_setup().__class__(
                active_body_indices=(0,),
                fixed_face_ids=(25,),
                element_size_mm=2.0,
                gravity=GravityLoad(9.80665, (0.0, -1.0, 0.0)),
                material=SingleMaterialOverride("AL", 70.0e9, 0.33, 2700.0),
            )
        )
    with pytest.raises(ValueError, match="density_kg_m3"):
        _good_shared_setup(
            material=SharedMaterialOverride(
                label="AL", youngs_modulus_Pa=70.0e9, poisson_ratio=0.33
            )
        )
    with pytest.raises(ValueError, match="maximum_modes"):
        _good_shared_setup(modal=SharedModalConfig(maximum_modes=0))
    with pytest.raises(ValueError, match="result_prefix"):
        _good_shared_setup(result_prefix="bad prefix")
    with pytest.raises(ValueError, match="element_size_mm"):
        _good_shared_setup(element_size_mm=0.0)


# ---------------------------------------------------------------------------
# Rendering: ASCII, compile, mesh options, readback
# ---------------------------------------------------------------------------


def test_render_with_mesh_options_generates_shared_mesh_once(
    base_case, inventory
) -> None:
    from cae_auto.ansys.mesh_script import MeshOptions

    resolved = _resolve(
        _make_case(base_case, ["static_structural", "steady_thermal"]), inventory
    )
    script = render_shared_model_setup(
        resolved.setup,
        mesh_options=MeshOptions(growth_rate=1.2, element_order="quadratic"),
    )
    assert script.isascii()
    compile(script, "shared_model_mesh_options.py", "exec")
    assert "CAE_MESH_CONTROLS_APPLIED" in script
    assert script.count("mesh.GenerateMesh()") == 1
    assert "mesh.GrowthRate = 1.2" in script
    assert "mesh.ElementOrder = ElementOrder.Quadratic" in script


def test_zero_arg_readback_compiles_and_checks_generic_states() -> None:
    script = render_shared_model_readback()
    assert script.isascii()
    compile(script, "shared_model_readback_zero_arg.py", "exec")
    assert "EXPECTED_KINDS = None" in script
    assert "EXPECTED_ANALYSIS_COUNT = None" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert '"transfer_artifacts"' in script
    assert '"imported_loads"' in script


def test_shared_model_modal_missing_frequencies_fails_route_evidence() -> None:
    from cae_auto.pipeline import _validate_route_evidence

    raw = {
        "setup_complete": "1",
        "kinds": ["modal"],
        "modal_analysis_state": "Solved",
        "modal_solution_state": "Solved",
        "modal_first_frequency_Hz": 10.0,
        "modal_max_frequency_Hz": 20.0,
        "result_transfer_detected": False,
    }
    error = _validate_route_evidence("shared_model", raw)
    assert error and "modal_frequencies_hz" in error
    raw["modal_frequencies_hz"] = [10.0, 20.0]
    assert _validate_route_evidence("shared_model", raw) is None
    raw.pop("modal_max_frequency_Hz")
    assert _validate_route_evidence("shared_model", raw) and "modal_max_frequency_Hz" in str(_validate_route_evidence("shared_model", raw))


def test_shared_model_setup_rejects_static_material_mismatch() -> None:
    bad_static = MechanicalStaticLoadsSetup(
        active_body_indices=(0,),
        fixed_face_ids=(24,),
        element_size_mm=2.0,
        gravity=GravityLoad(9.80665, (0.0, -1.0, 0.0)),
        material=SingleMaterialOverride("AL", 71.0e9, 0.33, 2700.0),
    )
    with pytest.raises(ValueError, match="不一致"):
        _good_shared_setup(static=bad_static)


def test_shared_model_setup_rejects_steady_transient_boundary_mismatch(
    base_case, inventory
) -> None:
    from dataclasses import replace

    transient = TransientThermalSpec(
        end_time_s=10.0,
        time_step_s=1.0,
        initial_temperature_C=25.0,
    )
    resolved = _resolve(
        _make_case(
            base_case,
            ["steady_thermal", "transient_thermal"],
            transient_thermal=transient,
        ),
        inventory,
    )
    setup = resolved.setup
    with pytest.raises(ValueError, match="空间热边界不一致"):
        replace(
            setup,
            transient_thermal=replace(setup.transient_thermal, temperature_C=30.0),
        )


def test_shared_model_material_library_uses_union_fields_only(
    base_case, inventory, monkeypatch
) -> None:
    from types import SimpleNamespace

    from cae_auto.planning import shared_model_resolver as smr

    seen = {}

    monkeypatch.setattr(smr, "material_library_has_grade", lambda grade: True)

    def fake_resolve(material, *, applied_fields):
        seen["fields"] = tuple(applied_fields)
        return SimpleNamespace(properties=STRUCT_ONLY_PROPS)

    monkeypatch.setattr(smr, "resolve_structural_material", fake_resolve)
    from cae_auto.planning import static_loads_resolver as slr

    def fake_static_resolve(material, *, applied_fields=None, library=None):
        seen.setdefault("static_fields", tuple(applied_fields) if applied_fields is not None else ())
        return SimpleNamespace(properties=STRUCT_ONLY_PROPS)

    monkeypatch.setattr(slr, "resolve_structural_material", fake_static_resolve)
    case = _make_case(
        base_case,
        ["static_structural", "modal"],
        material=MaterialSpec(target="body:beam", grade="STRUCT-ONLY"),
    )
    _resolve(case, inventory)
    assert seen["fields"] == (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
    )


def test_shared_model_missing_result_key_fails_route_evidence() -> None:
    from cae_auto.pipeline import _validate_route_evidence

    raw = {
        "setup_complete": "1",
        "kinds": ["static_structural", "steady_thermal"],
        "static_total_deformation_maximum": "0.1 [mm]",
        "static_equivalent_stress_maximum": "1 [MPa]",
        "static_reaction_total": "1 [N]",
        "static_analysis_state": "Solved",
        "static_solution_state": "Solved",
        "steady_temperature_maximum": "50 [C]",
        "steady_temperature_minimum": "25 [C]",
        "steady_analysis_state": "Solved",
        "steady_solution_state": "Solved",
        "result_transfer_detected": False,
    }
    error = _validate_route_evidence("shared_model", raw)
    assert error and "steady_temperature_average" in error
    raw["steady_temperature_average"] = "40 [C]"
    assert _validate_route_evidence("shared_model", raw) is None


def test_shared_model_readback_checks_boundary_signatures_and_histories(
    base_case, inventory
) -> None:
    setup = _resolve(
        _make_case(base_case, ["static_structural", "steady_thermal"]), inventory
    ).setup
    rb = render_shared_model_readback(setup)
    assert rb.isascii()
    compile(rb, "shared_model_boundary_rb.py", "exec")
    assert "EXPECTED_STATIC_SIGNATURE" in rb
    assert "EXPECTED_THERMAL_SIGNATURE" in rb
    assert "static_force_bindings_match" in rb
    assert "static_pressure_bindings_match" in rb
    assert "static_gravity_binding_matches" in rb
    assert "_temperature_bindings_match" in rb
    assert "_heat_flow_bindings_match" in rb
    assert "_body_heat_generation_matches" in rb
    assert "_convection_bindings_match" in rb
    assert "_insulated_bindings_match" in rb
    assert "boundary_snapshot" in rb
    assert "_persisted" in rb and "temperature_history" in rb
    assert "history_record_matches" in rb


def test_shared_model_steady_transient_readback_history_checks(
    base_case, inventory
) -> None:
    transient = TransientThermalSpec(
        end_time_s=10.0,
        time_step_s=1.0,
        initial_temperature_C=25.0,
        source_history=[
            ThermalHistoryPoint(time_s=0.0, value=5.0),
            ThermalHistoryPoint(time_s=5.0, value=15.0),
        ],
    )
    setup = _resolve(
        _make_case(
            base_case,
            ["steady_thermal", "transient_thermal"],
            transient_thermal=transient,
        ),
        inventory,
    ).setup
    rb = render_shared_model_readback(setup)
    compile(rb, "shared_model_st_hist_rb.py", "exec")
    assert "transient_thermal" in rb and "_heat_flow_bindings_match" in rb
    assert "_body_heat_generation_matches" in rb
    assert "_convection_bindings_match" in rb
    assert "_insulated_bindings_match" in rb
