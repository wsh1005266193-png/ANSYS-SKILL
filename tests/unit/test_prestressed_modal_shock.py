from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from cae_auto.ansys.modal_shock import (
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    ModalShockSetup,
    SRSPoint,
)
from cae_auto.ansys.prestressed_modal_shock import (
    PrestressedModalShockReadbackConfig,
    PrestressedModalShockSetup,
    render_prestressed_modal_shock_journal,
    render_prestressed_modal_shock_readback,
    render_prestressed_modal_shock_setup,
    run_prestressed_modal_shock,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyIdsRule,
    FaceIdsRule,
    ForceLoad,
    GravitySpec,
    MaterialSpec,
    PressureLoad,
    PsdPoint,
    ShockPsdSpec,
    StructuralProperties,
    WorkflowStep,
)
from cae_auto.planning.modal_shock_resolver import ResolvedModalShockCase
from cae_auto.planning.prestressed_modal_shock_resolver import (
    PrestressedModalShockMappingError,
    UnsupportedPrestressedModalShockScope,
    build_prestressed_modal_shock_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "cases" / "_benchmarks" / "shock_srs_case"


def _fixture():
    case = load_case_file(CASE_DIR / "case.yaml").case
    inv = json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    return case, inv


def _valid_case(*, workflow: bool = False):
    case, inv = _fixture()
    props = StructuralProperties(
        youngs_modulus_Pa=70e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
    )
    rules = dict(case.selection_rules)
    rules["face:tip"] = FaceIdsRule(mode="face_ids", ids=[361])
    updates: dict = {
        "materials": [
            MaterialSpec(target="body:beam", grade="AL-LIKE-E70", properties=props)
        ],
        "gravity": GravitySpec(direction=(0.0, 0.0, -1.0), acceleration_m_s2=9.80665),
        "selection_rules": rules,
        "loads": [
            ForceLoad(type="force", target="face:tip", vector_N=(0.0, 10.0, 0.0)),
            PressureLoad(type="pressure", target="face:tip", value_Pa=1000.0),
        ],
    }
    if workflow:
        updates["workflow"] = [
            WorkflowStep(id="static", kind="static_structural"),
            WorkflowStep(id="modal", kind="modal", depends_on=["static"]),
            WorkflowStep(id="srs", kind="response_spectrum_srs", depends_on=["modal"]),
        ]
    return case.model_copy(update=updates), inv


def _resolved(workflow: bool = False):
    case, inv = _valid_case(workflow=workflow)
    return build_prestressed_modal_shock_setup_from_case(case, inv, element_size_mm=2.0)


def test_resolver_maps_static_modal_srs_chain() -> None:
    resolved = _resolved(workflow=True)
    setup = resolved.setup
    static = setup.static
    shock = setup.shock
    assert resolved.active_body_ids == (1,)
    assert static.active_body_indices == shock.active_body_indices == (1,)
    assert static.fixed_face_ids == shock.fixed_face_ids == (368,)
    assert static.element_size_mm == setup.shock.element_size_mm == 2.0
    assert static.result_prefix == "static_prestress"
    assert static.gravity is not None
    assert len(static.forces) == 1
    assert static.forces[0].face_ids == (361,)
    assert static.forces[0].vector_N == (0.0, 10.0, 0.0)
    assert len(static.pressures) == 1
    assert static.pressures[0].magnitude_Pa == 1000.0
    assert static.material is not None and shock.material is not None
    assert static.material.youngs_modulus_Pa == shock.material.youngs_modulus_Pa == 70e9
    assert static.material.poisson_ratio == shock.material.poisson_ratio == 0.33
    assert static.material.density_kg_m3 == shock.material.density_kg_m3 == 2700.0
    assert shock.direction == "Y"
    assert shock.damping_ratio == 0.02
    assert shock.mode_combination == "CQC"
    assert shock.maximum_modes == 6
    assert shock.outputs == (OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS)
    assert [(p.frequency_hz, p.acceleration_g) for p in shock.srs_points] == [
        (20.0, 1.0),
        (20000.0, 1.0),
    ]
    # body + fixed support audits are shared and must be deduplicated; the
    # force and pressure on the same face selector also deduplicate to one.
    assert len(resolved.audits) == 3
    assert {audit.selector for audit in resolved.audits} == {
        "body:beam",
        "face:F_fixed",
        "face:tip",
    }
    assert resolved.workflow and [step["id"] for step in resolved.workflow] == [
        "static",
        "modal",
        "srs",
    ]
    assumptions = " | ".join(resolved.assumptions)
    assert "PreStressEnvironmentModalIC" in assumptions
    assert "ModalEnvironmentRSIC" in assumptions
    assert "static_stage" in assumptions
    assert "不含静力预应力" not in assumptions
    as_dict = resolved.to_dict()
    assert as_dict["setup"]["static"]["gravity"] is not None
    assert as_dict["setup"]["static"]["forces"][0]["face_ids"] == [361]
    assert as_dict["setup"]["shock"]["srs_points"] == [
        {"frequency_hz": 20.0, "acceleration_g": 1.0},
        {"frequency_hz": 20000.0, "acceleration_g": 1.0},
    ]


def test_resolver_accepts_case_without_workflow_and_rejects_wrong_workflow() -> None:
    resolved = _resolved(workflow=False)
    assert resolved.workflow == ()
    case, inv = _valid_case()
    wrong = case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="static", kind="static_structural"),
                WorkflowStep(id="modal", kind="modal", depends_on=["static"]),
                WorkflowStep(id="rv", kind="random_vibration", depends_on=["modal"]),
            ]
        }
    )
    with pytest.raises(UnsupportedPrestressedModalShockScope, match="workflow kinds"):
        build_prestressed_modal_shock_setup_from_case(wrong, inv)
    two_step = case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="static", kind="static_structural"),
                WorkflowStep(id="modal", kind="modal", depends_on=["static"]),
            ]
        }
    )
    with pytest.raises(UnsupportedPrestressedModalShockScope, match="3 步"):
        build_prestressed_modal_shock_setup_from_case(two_step, inv)
    non_linear = case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="static", kind="static_structural"),
                WorkflowStep(id="modal", kind="modal", depends_on=["static"]),
                WorkflowStep(id="srs", kind="response_spectrum_srs", depends_on=["static"]),
            ]
        }
    )
    with pytest.raises(UnsupportedPrestressedModalShockScope, match="线性依赖"):
        build_prestressed_modal_shock_setup_from_case(non_linear, inv)


def test_resolver_rejects_missing_shock_unsupported_kind_and_missing_material() -> None:
    case, inv = _valid_case()
    with pytest.raises(ValueError):
        build_prestressed_modal_shock_setup_from_case(
            case.model_copy(update={"shock": None}), inv
        )
    psd_shock = ShockPsdSpec(
        kind="psd",
        direction="Y",
        psd=[PsdPoint(frequency_Hz=20.0, psd_g2_Hz=0.01), PsdPoint(frequency_Hz=200.0, psd_g2_Hz=0.02)],
    )
    with pytest.raises(ValueError):
        build_prestressed_modal_shock_setup_from_case(
            case.model_copy(update={"shock": psd_shock}), inv
        )
    default_material_case, _ = _fixture()
    default_material_case = default_material_case.model_copy(
        update={
            "gravity": GravitySpec(direction=(0.0, 0.0, -1.0), acceleration_m_s2=9.80665),
        }
    )
    with pytest.raises(ValueError):
        build_prestressed_modal_shock_setup_from_case(default_material_case, inv)
    with pytest.raises(ValueError):
        build_prestressed_modal_shock_setup_from_case(
            case.model_copy(update={"requested_metrics": ["max_shock_stress"]}), inv
        )


def test_resolver_rejects_multiple_active_bodies() -> None:
    case, inv = _valid_case()
    rules = dict(case.selection_rules)
    rules["body:beam"] = BodyIdsRule(mode="body_ids", ids=[0, 1])
    with pytest.raises(UnsupportedPrestressedModalShockScope, match="单个活动体"):
        build_prestressed_modal_shock_setup_from_case(
            case.model_copy(update={"selection_rules": rules}), inv
        )


def test_resolver_rejects_inconsistent_stage_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    case, inv = _valid_case()
    resolved = build_prestressed_modal_shock_setup_from_case(case, inv, element_size_mm=2.0)
    fake_setup = replace(resolved.setup.shock, active_body_indices=(0,))
    fake = ResolvedModalShockCase(
        setup=fake_setup,
        active_body_ids=(0,),
        audits=(),
        assumptions=(),
    )
    import cae_auto.planning.prestressed_modal_shock_resolver as resolver_module

    monkeypatch.setattr(
        resolver_module, "build_modal_shock_setup_from_case", lambda *a, **k: fake
    )
    with pytest.raises(PrestressedModalShockMappingError, match="active_body_indices"):
        build_prestressed_modal_shock_setup_from_case(case, inv, element_size_mm=2.0)

    fake_fixed = ResolvedModalShockCase(
        setup=replace(resolved.setup.shock, fixed_face_ids=(361,)),
        active_body_ids=(1,),
        audits=(),
        assumptions=(),
    )
    monkeypatch.setattr(
        resolver_module, "build_modal_shock_setup_from_case", lambda *a, **k: fake_fixed
    )
    with pytest.raises(PrestressedModalShockMappingError, match="fixed_face_ids"):
        build_prestressed_modal_shock_setup_from_case(case, inv, element_size_mm=2.0)


def test_setup_validate_rejects_mismatched_stages() -> None:
    setup = _resolved().setup
    assert isinstance(setup, PrestressedModalShockSetup)
    setup.validate()
    with pytest.raises(ValueError, match="fixed_face_ids"):
        PrestressedModalShockSetup(
            static=setup.static, shock=replace(setup.shock, fixed_face_ids=(361,))
        ).validate()
    with pytest.raises(ValueError, match="active_body_indices"):
        PrestressedModalShockSetup(
            static=setup.static, shock=replace(setup.shock, active_body_indices=(0,))
        ).validate()
    assert setup.shock.material is not None
    with pytest.raises(ValueError, match="youngs_modulus_Pa"):
        PrestressedModalShockSetup(
            static=setup.static,
            shock=replace(
                setup.shock,
                material=replace(setup.shock.material, youngs_modulus_Pa=1.0),
            ),
        ).validate()
    with pytest.raises(ValueError, match="显式单材料覆盖"):
        PrestressedModalShockSetup(
            static=replace(setup.static, material=None), shock=setup.shock
        ).validate()
    with pytest.raises(ValueError, match="element_size_mm"):
        PrestressedModalShockSetup(
            static=setup.static, shock=replace(setup.shock, element_size_mm=3.0)
        ).validate()


def test_render_setup_embeds_inputs_links_and_result_keys() -> None:
    setup = _resolved().setup
    script = render_prestressed_modal_shock_setup(setup)

    assert script.isascii()
    assert "@ROUND_DIR@" in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert "ACTIVE_BODY_INDICES = [1]" in script
    assert "FIXED_FACE_IDS = [368]" in script
    assert "ELEMENT_SIZE_MM = 2.0" in script
    assert "MAXIMUM_MODES = 6" in script
    assert 'RS_DIRECTION = "Y"' in script
    assert "SRS_FREQS_HZ = [20.0, 20000.0]" in script
    assert "SRS_ACCEL_G = [1.0, 1.0]" in script
    assert "DAMPING_RATIO = 0.02" in script
    assert 'MODE_COMBINATION = "CQC"' in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = True" in script
    assert "INCLUDE_EQUIVALENT_STRESS = True" in script
    assert "GRAVITY_ENABLED = True" in script
    assert "GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, 0.0, -9.80665]" in script
    assert '"face_ids": [361]' in script
    assert '"vector_N": [0.0, 10.0, 0.0]' in script
    assert '"magnitude_Pa": 1000.0' in script
    assert "model.AddStaticStructuralAnalysis()" in script
    assert "model.AddModalAnalysis()" in script
    assert "PreStressEnvironmentModalIC = static" in script
    assert "ModalEnvironmentRSIC = modal" in script
    assert "static.AddFixedSupport()" in script
    assert "modal.AddFixedSupport()" not in script
    assert "fixed_support_owner" in script and "static_structural" in script
    assert "static.AddEarthGravity()" in script
    assert "static.AddForce()" in script
    assert "static.AddPressure()" in script
    assert "static_solution.AddTotalDeformation()" in script
    assert "static_solution.AddEquivalentStress()" in script
    assert "static_solution.AddForceReaction()" in script
    assert 'static_reaction.BoundaryConditionSelection = DATA["static_fixed"]' in script
    assert "rs.AddRSAcceleration()" in script
    assert 'set_rs_acceleration(rs, DATA["fixed"])' in script
    _main_start = script.index("def main():")
    _main_rs = script.index("configure_rs_settings(rs)", _main_start)
    _main_call = script.index('set_rs_acceleration(rs, DATA["fixed"])', _main_rs)
    assert _main_rs < _main_call < script.index("configure_results(static, rs)", _main_rs)
    assert "RSBoundaryConditionSelectionType.AllSupports" in script
    assert "load.BoundaryCondition = fixed" in script
    assert "AddDirectionalDeformation()" in script
    assert "AddEquivalentStressRS()" in script
    assert "ModesCombinationType" in script
    assert "ConstantDampingRatio" in script
    assert "SpectrumType.SinglePoint" in script
    assert "solve_out_static.txt" in script
    assert "solve_out_modal.txt" in script
    assert "solve_out_rs.txt" in script
    assert "static_total_deformation_maximum" in script
    assert "static_equivalent_stress_maximum" in script
    assert "static_reaction_total" in script
    assert "final_rs_directional_deformation_maximum" in script
    assert "final_rs_equivalent_stress_maximum" in script
    assert "model.Solve(True)" in script
    assert 'driver = "model.Solve(True)+ordered Solution.Solve(True)"' in script
    assert (
        script.index('DATA["static"].Solution.Solve(True)')
        < script.index('DATA["modal"].Solution.Solve(True)')
        < script.index('DATA["rs"].Solution.Solve(True)')
    )
    load_idx = script.index("field = load.LoadData")
    boundary_idx = script.index("load.BoundaryCondition = RSBoundaryConditionSelectionType.AllSupports")
    direction_idx = script.index("load.Direction = direction_member")
    assert load_idx < boundary_idx < direction_idx
    compile(script, "<prestressed_modal_shock_setup>", "exec")


def test_render_setup_respects_direction_outputs_and_mesh_options() -> None:
    setup = _resolved().setup
    shock = replace(
        setup.shock,
        direction="Z",
        damping_ratio=0.05,
        mode_combination="SRSS",
        outputs=(OUTPUT_EQUIVALENT_STRESS,),
    )
    from cae_auto.ansys.mesh_script import MeshOptions

    script = render_prestressed_modal_shock_setup(
        PrestressedModalShockSetup(static=setup.static, shock=shock),
        mesh_options=MeshOptions(element_order="quadratic"),
    )
    assert 'RS_DIRECTION = "Z"' in script
    assert "DAMPING_RATIO = 0.05" in script
    assert 'MODE_COMBINATION = "SRSS"' in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = False" in script
    assert "INCLUDE_EQUIVALENT_STRESS = True" in script
    assert "CAE_MESH_CONTROLS_APPLIED" in script
    compile(script, "<prestressed_modal_shock_setup_mesh>", "exec")


def test_render_readback_is_ascii_compiles_and_has_required_keys() -> None:
    script = render_prestressed_modal_shock_readback()
    assert script.isascii()
    assert "@ROUND_DIR@" in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert 'STATIC_PREFIX = "static"' in script
    assert 'MODAL_PREFIX = "modal"' in script
    assert 'RESPONSE_SPECTRUM_PREFIX = "responsespectrum"' in script
    assert "results_after_update.json" in script
    assert "PreStressEnvironmentModalIC" in script
    assert "ModalEnvironmentRSIC" in script
    assert "RSAcceleration" in script
    assert "EquivalentStressRS" in script
    assert "ForceReaction" in script
    assert "ModesCombinationType" in script
    assert "ConstantDampingRatio" in script
    assert "fixed_support_owner" in script
    assert "static_result_TotalDeformation_maximum" in script
    assert "static_result_EquivalentStress_maximum" in script
    assert "static_result_ForceReaction_total" in script
    assert "static_reaction_total" in script
    assert "responsespectrum_result_DirectionalDeformation_maximum" in script
    assert "responsespectrum_result_EquivalentStressRS_maximum" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script
    compile(script, "<prestressed_modal_shock_readback>", "exec")


def test_readback_config_validation_and_custom_prefixes() -> None:
    config = PrestressedModalShockReadbackConfig(
        static_prefix="st", modal_prefix="md", response_spectrum_prefix="rs"
    )
    script = render_prestressed_modal_shock_readback(config)
    assert 'STATIC_PREFIX = "st"' in script
    assert 'MODAL_PREFIX = "md"' in script
    assert 'RESPONSE_SPECTRUM_PREFIX = "rs"' in script
    assert "st_result_TotalDeformation_maximum" in script
    with pytest.raises(ValueError):
        PrestressedModalShockReadbackConfig(static_prefix="bad-prefix").validate()


def test_render_journal_creates_three_linked_systems_in_order(tmp_path: Path) -> None:
    run_dir = tmp_path / "linked_run"
    geometry = tmp_path / "model.stp"
    script = render_prestressed_modal_shock_journal(run_dir, geometry_file=geometry)
    assert script.isascii()
    assert not set(re.findall(r"@[A-Z0-9_]+@", script))
    assert 'GetTemplate(TemplateName="Static Structural", Solver="ANSYS")' in script
    assert 'GetTemplate(TemplateName="Modal", Solver="ANSYS")' in script
    assert 'GetTemplate(TemplateName="Response Spectrum", Solver="ANSYS")' in script
    assert "static_tpl.CreateSystem()" in script
    assert "CreateSharesConnection(ReplaceComponent=dst, ComponentToShare=src)" in script
    assert "CreateSystemFromTemplateAndSystem(Template=modal_tpl, System=static)" in script
    assert "CreateSystemFromTemplateAndSystem(Template=rs_tpl, System=modal)" in script
    assert "static.Update()" in script
    assert "modal.Update()" in script
    assert "rs.Update()" in script
    assert (
        script.index("static.Update()")
        < script.index("modal.Update()")
        < script.index("rs.Update()")
    )
    # final solve/persist block order after readback setup (last occurrences)
    assert script.rindex("static.Update()") < script.rindex("modal.Update()") < script.rindex("rs.Update()")
    assert "unit_sync.py" in script and "unit_system.txt" in script
    assert "mech_status.txt" in script
    assert "results_after_update.json" in script
    assert "SolverLease" not in script
    assert "DONE" in script and "FAILED" in script
    assert "workbench_link.txt" in script
    assert "workbench_static_system.txt" in script
    assert "workbench_modal_system.txt" in script
    assert "workbench_rs_system.txt" in script
    compile(script, "<prestressed_modal_shock_journal>", "exec")


def test_run_refuses_existing_run_dir(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(FileExistsError):
        run_prestressed_modal_shock(
            existing,
            geometry_file=tmp_path / "missing.stp",
            config=_resolved().setup,
        )
    missing_input = tmp_path / "prepared"
    (missing_input / "input").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        run_prestressed_modal_shock(
            missing_input,
            geometry_file=tmp_path / "missing.stp",
            config=_resolved().setup,
            input_prepared=True,
        )
