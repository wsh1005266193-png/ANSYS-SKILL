"""Offline unit tests for the steady_thermal -> static_structural chain."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.ansys.mechanical_static_loads import ForceLoad as ChainForceLoad
from cae_auto.ansys.mechanical_static_loads import GravityLoad as ChainGravityLoad
from cae_auto.ansys.mechanical_static_loads import PressureLoad as ChainPressureLoad
from cae_auto.ansys import thermal_static_chain as thermal_static_chain_module
from cae_auto.ansys.thermal_static_chain import (
    ThermalStaticChainSetup,
    UnifiedMaterialOverride,
    render_thermal_static_chain_journal,
    render_thermal_static_chain_readback,
    render_thermal_static_chain_setup,
    run_thermal_static_chain,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    BoltSpec,
    FaceIdsRule,
    ForceLoad as ForceSpec,
    GravitySpec,
    MaterialSpec,
    MomentLoad as MomentSpec,
    PressureLoad as PressureSpec,
    RandomVibrationSpec,
    PsdPoint,
    ShockSrsSpec,
    SrsPoint,
    StructuralProperties,
    ThermalSpec,
    HeatSource,
    WorkflowStep,
)
from cae_auto.planning.thermal_chain_resolver import (
    MissingThermalChainMechanicalLoads,
    MissingThermalChainThermalSpec,
    UnsupportedThermalChainScope,
    build_thermal_static_chain_setup_from_case,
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
SINK_RULE = BodyExtremeCentroidRule(
    mode="body_extreme_centroid",
    bodies=[0],
    axis="X",
    side="min",
    tolerance_raw=1.0e-6,
    min_area_raw=100.0,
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


def _chain_case(base_case, *, properties=EXPLICIT_PROPS, loads=None, gravity="default"):
    materials = [
        MaterialSpec(
            target="body:beam",
            grade="AL-LIKE-K121",
            properties=properties,
        )
    ]
    if properties is None:
        materials = [MaterialSpec(target="body:beam", grade="MODEL_DEFAULT")]
    rules = dict(base_case.selection_rules)
    rules["face:F_tip"] = TIP_RULE
    if loads is None:
        loads = [ForceSpec(type="force", target="face:F_tip", vector_N=(0.0, -20.0, 0.0))]
    if gravity == "default":
        gravity_value = GravitySpec(direction=(0.0, -1.0, 0.0), acceleration_m_s2=9.80665)
    else:
        gravity_value = gravity
    return base_case.model_copy(
        update={
            "materials": materials,
            "loads": list(loads),
            "gravity": gravity_value,
            "selection_rules": rules,
        }
    )


def _resolve(case, inventory, **kwargs):
    return build_thermal_static_chain_setup_from_case(case, inventory, **kwargs)


# ---------------------------------------------------------------------------
# Resolver: valid paths
# ---------------------------------------------------------------------------


def test_probe_fixture_resolves_unified_chain(base_case, inventory) -> None:
    resolved = _resolve(_chain_case(base_case), inventory, element_size_mm=2.0)
    setup = resolved.setup
    assert resolved.material_mode == "explicit_unified_override"
    assert resolved.thermal_source_kind == "body"
    assert resolved.active_body_ids == (0,)
    assert setup.active_body_indices == (0,)
    assert setup.fixed_face_ids == (24,)
    assert setup.temperature_C == 25.0
    assert setup.reference_temperature_C == 25.0
    assert setup.heat_flow_W is None
    assert setup.body_heat_power_W == 10.0
    assert setup.body_volume_m3 == pytest.approx(1.44e-5, rel=1e-6)
    assert setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.44e-5, rel=1e-6)
    assert setup.insulated_face_ids == (25, 26, 27, 28, 29)
    assert setup.convection_face_ids == ()
    assert setup.element_size_mm == 2.0
    assert setup.gravity == ChainGravityLoad(9.80665, (0.0, -1.0, 0.0))
    assert setup.forces == (ChainForceLoad((25,), (0.0, -20.0, 0.0)),)
    assert setup.pressures == ()
    assert setup.material == UnifiedMaterialOverride(
        label="AL-LIKE-K121",
        youngs_modulus_Pa=70.0e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
        thermal_conductivity_W_mK=121.0,
        specific_heat_J_kgK=900.0,
    )
    assert [a.selector for a in resolved.audits] == ["body:beam", "face:F_sink", "face:F_tip"]
    text = "\n".join(resolved.assumptions)
    assert "统一单材料卡" in text
    assert "k=121" in text and "cp=900" in text
    assert "Imported Body Temperature" in text
    assert "固定面" in text and "Fixed Support" in text
    assert "α" in text and "默认值" in text
    assert resolved.to_dict()["setup"]["material"]["thermal_conductivity_W_mK"] == 121.0


def test_face_heat_flow_pressure_and_convection_resolve(base_case, inventory) -> None:
    thermal = ThermalSpec(
        sources=[HeatSource(target="face:F_tip", power_W=10.0)],
        ambient_C=25.0,
        convection_W_m2K=10.0,
        convection_targets=["face:F_sides"],
    )
    rules = dict(base_case.selection_rules)
    rules["face:F_tip"] = TIP_RULE
    rules["face:F_sides"] = FaceIdsRule(mode="face_ids", ids=[26, 27, 28, 29])
    case = base_case.model_copy(
        update={
            "materials": [MaterialSpec(target="body:beam", grade="AL-LIKE-P", properties=EXPLICIT_PROPS)],
            "thermal": thermal,
            "loads": [PressureSpec(type="pressure", target="face:F_tip", value_Pa=20000.0)],
            "gravity": None,
            "selection_rules": rules,
        }
    )
    # _chain_case sets gravity/loads itself; build directly and re-attach rules.
    case = _chain_case(base_case, loads=[PressureSpec(type="pressure", target="face:F_tip", value_Pa=20000.0)], gravity=None).model_copy(
        update={"thermal": thermal, "selection_rules": rules}
    )
    resolved = _resolve(case, inventory)
    setup = resolved.setup
    assert resolved.thermal_source_kind == "face"
    assert setup.heat_flow_face_ids == (25,)
    assert setup.heat_flow_W == 10.0
    assert setup.body_heat_power_W is None
    assert setup.body_volume_m3 is None
    assert setup.convection_face_ids == (26, 27, 28, 29)
    assert setup.film_coefficient_W_m2K == 10.0
    assert setup.ambient_C == 25.0
    assert setup.insulated_face_ids == ()
    assert setup.pressures == (ChainPressureLoad((25,), 20000.0),)
    assert setup.forces == ()
    assert setup.gravity is None
    assert setup.temperature_C == 25.0 and setup.reference_temperature_C == 25.0


def test_model_default_material_opt_in(base_case, inventory) -> None:
    case = _chain_case(base_case, properties=None)
    with pytest.raises(UnsupportedThermalChainScope, match="allow_model_default_material"):
        _resolve(case, inventory)
    resolved = _resolve(case, inventory, allow_model_default_material=True)
    assert resolved.material_mode == "model_default_unmodified"
    assert resolved.setup.material is None
    assert resolved.setup.gravity is not None
    assert resolved.setup.forces == (ChainForceLoad((25,), (0.0, -20.0, 0.0)),)
    assert "allow_model_default_material=True" in resolved.assumptions[0]


def test_element_size_and_prefix_are_passed_through(base_case, inventory) -> None:
    resolved = _resolve(
        _chain_case(base_case), inventory, element_size_mm=1.5, result_prefix="chain_custom"
    )
    assert resolved.setup.element_size_mm == 1.5
    assert resolved.setup.result_prefix == "chain_custom"


# ---------------------------------------------------------------------------
# Resolver: invalid combinations
# ---------------------------------------------------------------------------


def test_missing_thermal_rejected(base_case, inventory) -> None:
    case = _chain_case(base_case).model_copy(update={"thermal": None})
    with pytest.raises(MissingThermalChainThermalSpec, match="case.thermal"):
        _resolve(case, inventory)


def test_missing_mechanical_loads_rejected(base_case, inventory) -> None:
    case = _chain_case(base_case, loads=[], gravity=None)
    with pytest.raises(MissingThermalChainMechanicalLoads, match="机械载荷"):
        _resolve(case, inventory)


def test_missing_ambient_rejected(base_case, inventory) -> None:
    case = _chain_case(base_case)
    thermal = case.thermal.model_copy(update={"ambient_C": None})
    with pytest.raises(UnsupportedThermalChainScope, match="ambient_C"):
        _resolve(case.model_copy(update={"thermal": thermal}), inventory)


def test_missing_k_cp_without_default_rejected(base_case, inventory) -> None:
    partial = StructuralProperties(
        youngs_modulus_Pa=70.0e9, poisson_ratio=0.33, density_kg_m3=2700.0
    )
    with pytest.raises(UnsupportedThermalChainScope, match="k/cp"):
        _resolve(_chain_case(base_case, properties=partial), inventory)
    with pytest.raises(UnsupportedThermalChainScope, match="k/cp"):
        _resolve(_chain_case(base_case, properties=partial), inventory, allow_model_default_material=True)


def test_missing_single_k_or_cp_rejected(base_case, inventory) -> None:
    only_k = EXPLICIT_PROPS.model_copy(update={"specific_heat_J_kgK": None})
    with pytest.raises(UnsupportedThermalChainScope, match="specific_heat_J_kgK"):
        _resolve(_chain_case(base_case, properties=only_k), inventory)


def test_strength_fields_rejected(base_case, inventory) -> None:
    with_strength = EXPLICIT_PROPS.model_copy(update={"yield_strength_Pa": 5.0e8})
    with pytest.raises(UnsupportedThermalChainScope, match="yield_strength_Pa"):
        _resolve(_chain_case(base_case, properties=with_strength), inventory)


def test_multiple_fixed_supports_rejected(base_case, inventory) -> None:
    case = _chain_case(base_case)
    case = case.model_copy(update={"supports": [case.supports[0], case.supports[0]]})
    with pytest.raises(UnsupportedThermalChainScope, match="恰好一个 fixed support"):
        _resolve(case, inventory)


def test_multiple_heat_sources_rejected(base_case, inventory) -> None:
    case = _chain_case(base_case)
    thermal = case.thermal.model_copy(
        update={
            "sources": [
                HeatSource(target="body:beam", power_W=10.0),
                HeatSource(target="face:F_tip", power_W=5.0),
            ]
        }
    )
    with pytest.raises(UnsupportedThermalChainScope, match="恰好一个热源"):
        _resolve(case.model_copy(update={"thermal": thermal}), inventory)


def test_multiple_materials_rejected(base_case, inventory) -> None:
    case = _chain_case(base_case)
    mat = case.materials[0]
    case = case.model_copy(update={"materials": [mat, mat]})
    with pytest.raises(UnsupportedThermalChainScope, match="单材料"):
        _resolve(case, inventory)


def test_moment_load_rejected(base_case, inventory) -> None:
    case = _chain_case(
        base_case,
        loads=[MomentSpec(type="moment", target="face:F_tip", vector_Nm=(0.0, 1.0, 0.0))],
    )
    with pytest.raises(UnsupportedThermalChainScope, match="moment"):
        _resolve(case, inventory)


def test_negative_pressure_rejected(base_case, inventory) -> None:
    case = _chain_case(
        base_case, loads=[PressureSpec(type="pressure", target="face:F_tip", value_Pa=-5.0)]
    )
    with pytest.raises(ValueError):
        _resolve(case, inventory)


def test_zero_force_rejected(base_case, inventory) -> None:
    with pytest.raises(Exception):
        ForceSpec(type="force", target="face:F_tip", vector_N=(0.0, 0.0, 0.0))


@pytest.mark.parametrize(
    "update",
    [
        {"requested_metrics": ["max_temperature"]},
        {"coupling": "thermal_structural_one_way"},
        {"bolts": [BoltSpec(id="b1", position_mm=(10.0, 0.0, 0.0))]},
        {
            "random_vibration": RandomVibrationSpec(
                direction="X",
                psd=[PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.01), PsdPoint(frequency_Hz=20.0, psd_g2_Hz=0.01)],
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
    ],
)
def test_unsupported_fields_rejected(base_case, inventory, update) -> None:
    case = _chain_case(base_case).model_copy(update=update)
    with pytest.raises(UnsupportedThermalChainScope, match="不支持"):
        _resolve(case, inventory)


def test_overlapping_thermal_boundaries_rejected(base_case, inventory) -> None:
    case = _chain_case(base_case)
    thermal = case.thermal.model_copy(
        update={"convection_W_m2K": 10.0, "convection_targets": ["face:F_sink"]}
    )
    with pytest.raises(ValueError, match="重叠|冲突"):
        _resolve(case.model_copy(update={"thermal": thermal}), inventory)


def test_invalid_element_size_rejected(base_case, inventory) -> None:
    with pytest.raises(UnsupportedThermalChainScope, match="element_size_mm"):
        _resolve(_chain_case(base_case), inventory, element_size_mm=0.0)
    with pytest.raises(UnsupportedThermalChainScope, match="element_size_mm"):
        _resolve(_chain_case(base_case), inventory, element_size_mm=float("nan"))


# ---------------------------------------------------------------------------
# Dataclass validation boundaries
# ---------------------------------------------------------------------------


def _good_setup(**changes) -> ThermalStaticChainSetup:
    kwargs = dict(
        active_body_indices=(0,),
        fixed_face_ids=(24,),
        element_size_mm=2.0,
        temperature_C=25.0,
        body_heat_power_W=10.0,
        body_volume_m3=1.44e-5,
        insulated_face_ids=(25, 26, 27, 28, 29),
        reference_temperature_C=25.0,
        gravity=ChainGravityLoad(9.80665, (0.0, -1.0, 0.0)),
        forces=(ChainForceLoad((25,), (0.0, -20.0, 0.0)),),
        material=UnifiedMaterialOverride(
            "AL-LIKE-K121", 70.0e9, 0.33, 2700.0, 121.0, 900.0
        ),
    )
    kwargs.update(changes)
    return ThermalStaticChainSetup(**kwargs)


def test_setup_dataclass_valid_and_heat_generation() -> None:
    setup = _good_setup()
    assert setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.44e-5, rel=1e-9)
    assert setup.heat_flow_W is None


def test_setup_rejects_both_sources() -> None:
    with pytest.raises(ValueError, match="只支持一个热源"):
        _good_setup(heat_flow_face_ids=(25,), heat_flow_W=10.0, insulated_face_ids=(26,))


def test_setup_rejects_no_mechanical_load() -> None:
    with pytest.raises(ValueError, match="gravity / forces / pressures"):
        _good_setup(gravity=None, forces=())


def test_setup_rejects_missing_fixed_faces_and_bad_size() -> None:
    with pytest.raises(ValueError, match="fixed_face_ids"):
        _good_setup(fixed_face_ids=())
    with pytest.raises(ValueError, match="element_size_mm"):
        _good_setup(element_size_mm=-1.0)
    with pytest.raises(ValueError, match="reference_temperature_C"):
        _good_setup(reference_temperature_C=-300.0)


def test_setup_rejects_boundary_overlap() -> None:
    with pytest.raises(ValueError, match="冲突"):
        _good_setup(insulated_face_ids=(24,))


def test_setup_rejects_bad_convection_triplet() -> None:
    with pytest.raises(ValueError, match="convection_face_ids"):
        _good_setup(convection_face_ids=(26,), ambient_C=25.0, insulated_face_ids=(27,))
    with pytest.raises(ValueError, match="film_coefficient_W_m2K"):
        _good_setup(
            convection_face_ids=(26,), ambient_C=25.0, film_coefficient_W_m2K=0.0, insulated_face_ids=(27,)
        )


def test_setup_rejects_invalid_material() -> None:
    with pytest.raises(ValueError, match="poisson_ratio"):
        UnifiedMaterialOverride("X", 70.0e9, 0.5, 2700.0, 121.0, 900.0)
    with pytest.raises(ValueError, match="thermal_conductivity_W_mK"):
        UnifiedMaterialOverride("X", 70.0e9, 0.3, 2700.0, 0.0, 900.0)
    with pytest.raises(ValueError, match="result_prefix"):
        _good_setup(result_prefix="bad prefix")


# ---------------------------------------------------------------------------
# Rendering: ASCII, compile, key fields
# ---------------------------------------------------------------------------


def test_setup_script_ascii_compiles_and_contains_chain_fields() -> None:
    config = _good_setup()
    script = render_thermal_static_chain_setup(config)
    assert script.isascii()
    compile(script, "thermal_static_chain_setup.py", "exec")
    assert script.replace("@ROUND_DIR@", "").count("@") == 0
    assert "FIXED_FACE_IDS = [24]" in script
    assert "TEMPERATURE_C = 25.0" in script
    assert "REFERENCE_TEMPERATURE_C = 25.0" in script
    assert "ELEMENT_SIZE_MM = 2.0" in script
    assert "BODY_POWER_ENABLED = True" in script
    assert "HEAT_GENERATION_W_M3 = 694444.444" in script
    assert "HEAT_FLOW_ENABLED = False" in script
    assert "CONVECTION_ENABLED = False" in script
    assert "INSULATED_FACE_IDS = [25, 26, 27, 28, 29]" in script
    assert "MATERIAL_ENABLED = True" in script
    assert "MATERIAL_E_PA = 70000000000.0" in script
    assert "MATERIAL_NU = 0.33" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert "MATERIAL_K = 121.0" in script
    assert "MATERIAL_CP = 900.0" in script
    assert "GRAVITY_ENABLED = True" in script
    assert "GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]" in script
    assert 'FORCE_LOADS = [{"face_ids": [25], "vector_N": [0.0, -20.0, 0.0]}]' in script
    assert "PRESSURE_LOADS = []" in script
    # Thermal side uses the verified API.
    assert "thermal.AddTemperature()" in script
    assert "thermal.AddInternalHeatGeneration()" in script
    assert "heat_generation_unit_scale(hg_unit)" in script
    assert "Quantity(hg_expected, hg_unit)" in script
    assert "thermal.AddPerfectlyInsulated()" in script
    assert "thermal.AddConvection()" in script
    # Structural side uses the verified API.
    assert "structural.AddFixedSupport()" in script
    assert 'structural.EnvironmentTemperature = Quantity(float(REFERENCE_TEMPERATURE_C), "C")' in script
    assert "analysis.AddEarthGravity()" in script
    assert "analysis.AddForce()" in script
    assert "analysis.AddPressure()" in script
    assert "structural.AddTemperature" not in script
    assert "solution.AddTotalDeformation()" in script
    assert "solution.AddEquivalentStress()" in script
    assert "solution.AddForceReaction()" in script
    assert "reaction.BoundaryConditionSelection = fixed" in script
    # Unified material override on shared Engineering Data.
    assert "material.GetEngineeringDataMaterial()" in script
    assert '"Thermal Conductivity"' in script and '"Specific Heat"' in script
    assert '.SetDoubleData(0, float(value))' in script
    assert "model.Materials.RefreshMaterials()" in script
    assert '"Isotropic Thermal Conductivity"' in script
    assert '"Specific Heat Constant Pressure"' in script
    assert '"Isotropic Elasticity"' in script
    assert "cte_per_K" in script
    assert "apply_unified_material_override(model, bodies)" in script
    # Temperature link evidence and analysis discrimination.
    assert 'physics == "thermal"' in script
    assert 'physics == "mechanical"' in script
    assert "AddSteadyStateThermalAnalysis" not in script
    assert "AddStaticStructuralAnalysis" not in script
    assert "imported_group_snapshot(structural)" in script
    assert "Imported Load (Solution)" in script
    # Mesh: adaptive sizing disabled before ElementSize.
    assert "mesh.UseAdaptiveSizing = False" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert script.index('mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")') < script.index(
        "mesh.GenerateMesh()"
    )
    # Setup only; Workbench Update solves.
    assert "model.Solve" not in script
    assert 'if adaptive is not False' in script
    assert 'status = "OK"' in script and 'status = "FAIL"' in script
    assert 'RES["setup_complete"] = "1"' in script


def test_face_source_and_pressure_script_fields() -> None:
    config = _good_setup(
        body_heat_power_W=None,
        body_volume_m3=None,
        heat_flow_face_ids=(25,),
        heat_flow_W=12.5,
        insulated_face_ids=(),
        gravity=None,
        forces=(),
        pressures=(ChainPressureLoad((25,), 20000.0),),
        convection_face_ids=(26, 27, 28, 29),
        ambient_C=25.0,
        film_coefficient_W_m2K=10.0,
    )
    script = render_thermal_static_chain_setup(config)
    compile(script, "setup_face.py", "exec")
    assert "HEAT_FLOW_ENABLED = True" in script
    assert "HEAT_FLOW_FACE_IDS = [25]" in script and "HEAT_FLOW_W = 12.5" in script
    assert "BODY_POWER_ENABLED = False" in script
    assert "CONVECTION_ENABLED = True" in script
    assert "FILM_COEFFICIENT_W_M2K = 10.0" in script and "AMBIENT_C = 25.0" in script
    assert 'PRESSURE_LOADS = [{"face_ids": [25], "magnitude_Pa": 20000.0}]' in script
    assert "GRAVITY_ENABLED = False" in script
    assert "analysis.AddEarthGravity()" in script  # code exists, gated by flag
    assert 'record["gravity"] = apply_gravity_load(structural)' in script


def test_default_material_script_disables_override() -> None:
    config = _good_setup(material=None)
    script = render_thermal_static_chain_setup(config)
    compile(script, "setup_default.py", "exec")
    assert "MATERIAL_ENABLED = False" in script
    assert "apply_unified_material_override(model, bodies)" in script
    assert 'RES["material"] = default_material_record(model, bodies)' in script


def test_readback_script_ascii_compiles_and_audits() -> None:
    config = _good_setup()
    script = render_thermal_static_chain_readback(config)
    assert script.isascii()
    compile(script, "thermal_static_chain_readback.py", "exec")
    assert script.replace("@ROUND_DIR@", "").count("@") == 0
    assert 'write_json("results_after_update.json", OUT)' in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"]' in script
    assert "structural_imported_body_temperature_state" in script
    assert "thermal_analysis_state" in script and "structural_analysis_state" in script
    assert "mesh_element_size_mm" in script and "mesh_use_adaptive_sizing_readback" in script
    assert "mesh_element_size_matches_request" in script
    assert "material_k_matches_request" in script
    assert "material_cp_matches_request" in script
    assert "material_alpha_present" in script
    assert "ACTIVE_BODY_INDICES = [0]" in script
    assert "active_material_names" in script
    assert "single_material" in script
    assert "solve.out" in script
    assert "materials_error" in script
    assert 'RESULT_PREFIX' in script
    assert "MATERIAL_K = 121.0" in script and "MATERIAL_CP = 900.0" in script


def test_journal_is_ascii_links_two_systems_and_solves_in_order(tmp_path) -> None:
    geom = Path("C:/ansys_work/probe/model.step")
    journal = render_thermal_static_chain_journal(
        tmp_path,
        geometry_file=geom,
        setup_timeout_s=420,
        finalize_update=True,
    )
    assert journal.isascii()
    compile(journal, "journal.py", "exec")
    assert "Steady-State Thermal" in journal and "Static Structural" in journal
    assert "CreateSystemFromTemplateAndSystem" in journal
    assert "CreateSharesConnection" in journal
    assert "thermal.Update()" in journal and "static.Update()" in journal
    assert journal.index("thermal.Update()", journal.index("if FINALIZE_UPDATE:")) < journal.index(
        "static.Update()", journal.index("if FINALIZE_UPDATE:")
    )
    assert "SendCommand" in journal
    assert "DONE" in journal and "FAILED" in journal
    assert "@" not in journal


# ---------------------------------------------------------------------------
# Runner pre-checks (no ANSYS launch)
# ---------------------------------------------------------------------------


def test_runner_rejects_existing_or_non_ascii_dir(tmp_path) -> None:
    config = _good_setup()
    with pytest.raises(FileExistsError):
        run_thermal_static_chain(tmp_path, geometry_file=Path("C:/ansys_work/model.step"), config=config)
    with pytest.raises(ValueError, match="ASCII"):
        run_thermal_static_chain(
            tmp_path / "中文目录" / "run",
            geometry_file=Path("C:/ansys_work/model.step"),
            config=config,
        )
    with pytest.raises(ValueError, match="diagnostic_only"):
        run_thermal_static_chain(
            tmp_path / "fresh",
            geometry_file=Path("C:/ansys_work/model.step"),
            config=config,
            diagnostic_only=True,
        )
    with pytest.raises(FileNotFoundError):
        run_thermal_static_chain(
            tmp_path / "fresh2", geometry_file=Path("C:/ansys_work/missing.step"), config=config
        )


def test_runner_writes_unit_sync_before_journal(tmp_path, monkeypatch) -> None:
    import contextlib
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
        thermal_static_chain_module, "workbench_executable", lambda version="252": Path("RunWB2.exe")
    )
    monkeypatch.setattr(thermal_static_chain_module, "SolverLease", _Lease)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: _Proc())
    result = run_thermal_static_chain(run_dir, geometry_file=geom, config=config)
    assert result.returncode == 0
    assert (run_dir / "unit_sync.py").is_file()
    assert "StandardNMM" in (run_dir / "unit_sync.py").read_text(encoding="ascii")
    assert "unit_sync.py" in (run_dir / "journal.wbjn").read_text(encoding="ascii")
    assert (run_dir / "mech_setup.py").is_file()
    assert (run_dir / "journal.wbjn").is_file()
