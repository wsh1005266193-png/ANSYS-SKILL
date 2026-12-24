from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from cae_auto.ansys.prestressed_modal_transient import (
    PrestressedModalTransientSetup,
    render_prestressed_modal_transient_readback,
    render_prestressed_modal_transient_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyIdsRule,
    CaseSpec,
    TransientExcitation,
    TransientHistoryPoint,
    TransientStructuralSpec,
    WorkflowStep,
)
from cae_auto.planning import prestressed_modal_transient_resolver as tr_mod
from cae_auto.planning.prestressed_modal_transient_resolver import (
    ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
    PrestressedModalTransientMappingError,
    UnsupportedPrestressedModalTransientScope,
    build_prestressed_modal_transient_setup_from_case,
)
from cae_auto.planning.static_resolver import UnsupportedStaticScope
from cae_auto.planning.transient_resolver import (
    UnsupportedTransientScope,
    build_transient_structural_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_static"


def transient_spec(**updates) -> TransientStructuralSpec:
    data = {
        "method": "msup",
        "end_time_s": 0.1,
        "time_step_s": 0.01,
        "damping_ratio": 0.02,
        "excitation": {
            "type": "force",
            "target": "face:F_load",
            "history": [
                {"time_s": 0.0, "value": 0.0},
                {"time_s": 0.05, "value": 100.0},
                {"time_s": 0.1, "value": 100.0},
            ],
        },
    }
    data.update(updates)
    return TransientStructuralSpec(**data)


@pytest.fixture(scope="module")
def base_case() -> CaseSpec:
    return load_case_file(FIXTURE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def make_case(base_case: CaseSpec, **updates) -> CaseSpec:
    payload = {
        "transient_structural": transient_spec(),
        "workflow": [
            WorkflowStep(id="prestress", kind="static_structural"),
            WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            WorkflowStep(
                id="transient_out",
                kind="transient_structural",
                depends_on=["modal_prestressed"],
            ),
        ],
    }
    payload.update(updates)
    return base_case.model_copy(update=payload)


def build(case: CaseSpec, inventory: dict, **kwargs):
    kwargs.setdefault("element_size_mm", 2.0)
    return build_prestressed_modal_transient_setup_from_case(case, inventory, **kwargs)


def test_route_constant() -> None:
    assert (
        ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL
        == "static_prestressed_modal_transient_structural"
    )


def test_resolver_builds_static_modal_transient_stages(base_case, inventory) -> None:
    resolved = build(make_case(base_case), inventory)
    setup = resolved.setup
    assert isinstance(setup, PrestressedModalTransientSetup)
    assert setup.maximum_modes == 6
    assert setup.static.result_prefix == "static_prestress"
    assert setup.static.active_body_indices == (1,)
    assert setup.static.fixed_face_ids == (368,)
    assert setup.static.forces[0].face_ids == (362,)
    assert setup.transient.method == "msup"
    assert setup.transient.active_body_indices == (1,)
    assert setup.transient.fixed_face_ids == (368,)
    assert setup.transient.excitation.type == "force"
    assert setup.transient.excitation.face_ids == (362,)
    assert [point.time_s for point in setup.transient.excitation.history] == [0.0, 0.05, 0.1]
    assert [point.value for point in setup.transient.excitation.history] == [0.0, 100.0, 100.0]
    assert setup.transient.end_time_s == 0.1
    assert setup.transient.time_step_s == 0.01
    assert setup.transient.damping_ratio == 0.02
    assert setup.transient.force_direction == (0.0, 1.0, 0.0)
    assert resolved.active_body_ids == (1,)
    assert [item["kind"] for item in resolved.workflow] == [
        "static_structural",
        "modal",
        "transient_structural",
    ]
    selectors = {audit.selector for audit in resolved.audits}
    assert {"body:beam", "face:F_fixed", "face:F_load"} <= selectors
    joined = " ".join(resolved.assumptions)
    assert "PreStressEnvironmentModalIC" in joined
    assert "ModalEnvironmentTransientMSUPIC" in joined
    assert "FixedSupport 仅施加在 Static Structural" in joined
    assert "static_structural -> modal -> transient_structural" in joined
    assert "v252_probe" in joined
    assert "ConstantDampingRatio=0.02" in joined

    restored = json.loads(json.dumps(resolved.to_dict(), ensure_ascii=False, sort_keys=True))
    assert restored["active_body_ids"] == [1]
    assert set(restored["setup"]) == {"static", "modal", "transient"}
    assert restored["setup"]["static"]["result_prefix"] == "static_prestress"
    assert restored["setup"]["static"]["fixed_face_ids"] == [368]
    assert restored["setup"]["modal"]["maximum_modes"] == 6
    assert restored["setup"]["transient"]["method"] == "msup"
    assert restored["setup"]["transient"]["excitation"]["history"][1] == {
        "time_s": 0.05,
        "value": 100.0,
    }
    assert restored["setup"]["transient"]["maximum_modes"] == 6
    assert restored["audits"]


def test_two_step_static_to_transient_shortcut_shares_the_same_chain(base_case, inventory) -> None:
    case = make_case(
        base_case,
        workflow=[
            WorkflowStep(id="prestress", kind="static_structural"),
            WorkflowStep(id="transient_out", kind="transient_structural", depends_on=["prestress"]),
        ],
    )
    resolved = build(case, inventory)
    assert resolved.setup.transient.method == "msup"
    assert resolved.setup.static.fixed_face_ids == (368,)
    assert [item["kind"] for item in resolved.workflow] == [
        "static_structural",
        "transient_structural",
    ]
    joined = " ".join(resolved.assumptions)
    assert "static_to_transient_shortcut" in joined
    assert "三个分析" in joined


def test_workflow_is_optional_and_when_given_must_be_the_linear_chain(base_case, inventory) -> None:
    no_workflow = make_case(base_case, workflow=None)
    resolved = build(no_workflow, inventory)
    assert resolved.workflow == ()
    assert "static_structural -> modal -> transient_structural" in " ".join(
        resolved.assumptions
    )

    wrong_kinds = make_case(
        base_case,
        workflow=[
            WorkflowStep(id="modal", kind="modal"),
            WorkflowStep(
                id="transient", kind="transient_structural", depends_on=["modal"]
            ),
        ],
    )
    with pytest.raises(UnsupportedPrestressedModalTransientScope, match="仅处理"):
        build(wrong_kinds, inventory)

    nonlinear = make_case(
        base_case,
        workflow=[
            WorkflowStep(id="prestress", kind="static_structural"),
            WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            WorkflowStep(
                id="transient_out",
                kind="transient_structural",
                depends_on=["prestress", "modal_prestressed"],
            ),
        ],
    )
    with pytest.raises(UnsupportedPrestressedModalTransientScope, match="线性依赖"):
        build(nonlinear, inventory)


def test_missing_static_loads_rejected(base_case, inventory) -> None:
    case = make_case(base_case, loads=[], gravity=None)
    with pytest.raises(UnsupportedStaticScope, match="至少需要"):
        build(case, inventory)


def test_missing_transient_spec_rejected(base_case, inventory) -> None:
    case = make_case(base_case, transient_structural=None)
    with pytest.raises(UnsupportedPrestressedModalTransientScope, match="transient_structural"):
        build(case, inventory)


def test_downstream_transient_scope_rejected(base_case, inventory) -> None:
    case = make_case(base_case, transient_structural=transient_spec(method="direct"))
    with pytest.raises(UnsupportedTransientScope, match="只读"):
        build(case, inventory)


def test_extra_top_level_analysis_block_rejected(base_case, inventory) -> None:
    case = make_case(base_case, harmonic_response={})
    with pytest.raises(UnsupportedStaticScope, match="harmonic_response"):
        build(case, inventory)


def test_multiple_active_bodies_rejected(base_case, inventory) -> None:
    rules = dict(base_case.selection_rules)
    rules["body:beam"] = BodyIdsRule(mode="body_ids", ids=[0, 1])
    case = make_case(base_case, selection_rules=rules)
    with pytest.raises(UnsupportedPrestressedModalTransientScope, match="单个活动体"):
        build(case, inventory)


def test_fixed_face_mismatch_rejected(base_case, inventory, monkeypatch) -> None:
    case = make_case(base_case)

    def fake_downstream(downstream_case, inv, *, element_size_mm):
        real = build_transient_structural_setup_from_case(
            downstream_case, inv, element_size_mm=element_size_mm
        )
        return SimpleNamespace(
            setup=replace(real.setup, fixed_face_ids=(362,)),
            audits=real.audits,
            assumptions=real.assumptions,
        )

    monkeypatch.setattr(tr_mod, "build_transient_structural_setup_from_case", fake_downstream)
    with pytest.raises(PrestressedModalTransientMappingError, match="fixed_face_ids 不一致"):
        build(case, inventory)


def test_active_body_mismatch_rejected(base_case, inventory, monkeypatch) -> None:
    case = make_case(base_case)

    def fake_downstream(downstream_case, inv, *, element_size_mm):
        real = build_transient_structural_setup_from_case(
            downstream_case, inv, element_size_mm=element_size_mm
        )
        return SimpleNamespace(
            setup=replace(real.setup, active_body_indices=(0,)),
            audits=real.audits,
            assumptions=real.assumptions,
        )

    monkeypatch.setattr(tr_mod, "build_transient_structural_setup_from_case", fake_downstream)
    with pytest.raises(PrestressedModalTransientMappingError, match="active_body_indices 不一致"):
        build(case, inventory)


def test_setup_validation_rejects_cross_stage_mismatch(base_case, inventory) -> None:
    resolved = build(make_case(base_case), inventory)
    with pytest.raises(ValueError, match="active_body_indices"):
        PrestressedModalTransientSetup(
            static=resolved.setup.static,
            transient=replace(resolved.setup.transient, active_body_indices=(0,)),
        )
    with pytest.raises(ValueError, match="fixed_face_ids"):
        PrestressedModalTransientSetup(
            static=resolved.setup.static,
            transient=replace(resolved.setup.transient, fixed_face_ids=(362,)),
        )


def test_rendered_setup_is_ascii_compilable_and_orders_static_prestress(base_case, inventory) -> None:
    resolved = build(make_case(base_case), inventory)
    script = render_prestressed_modal_transient_setup(resolved.setup)
    assert script.isascii()
    compile(script, "prestressed_modal_transient_setup.py", "exec")
    for keyword in (
        "Model.AddStaticStructuralAnalysis()",
        "Model.AddModalAnalysis()",
        "condition.PreStressEnvironmentModalIC = STATIC",
        "PreStressEnvironmentModalIC",
        "condition.ModalEnvironmentTransientMSUPIC = MODAL",
        "ModalEnvironmentTransientMSUPIC",
        "fixed_static = STATIC.AddFixedSupport()",
        "STATIC.AddEarthGravity()",
        "STATIC.AddForce()",
        "STATIC.AddPressure()",
        "MaximumModesToFind",
        "settings.StepEndTime = Quantity(float(END_TIME_S), \"s\")",
        "settings.TimeStep = Quantity(float(TIME_STEP_S), \"s\")",
        "settings.InitialTimeStep = Quantity(float(TIME_STEP_S), \"s\")",
        "settings.MaximumTimeStep = Quantity(float(TIME_STEP_S), \"s\")",
        "settings.MinimumTimeStep = Quantity(float(TIME_STEP_S), \"s\")",
        "settings.ConstantDampingRatio = float(DAMPING_RATIO)",
        "solve_out_static.txt",
        "solve_out_modal.txt",
        "solve_out_transient.txt",
        "static_total_deformation_maximum",
        "static_equivalent_stress_maximum",
        "static_reaction_",
        "read_result_values(DATA[\"total_deformation\"], \"total_deformation\")",
        "read_result_values(DATA[\"equivalent_stress\"], \"equivalent_stress\")",
        'RES["max_total_deformation_over_time"]',
        "MaximumOfMaximumOverTime",
        'RES["chain"] = "static_structural -> prestressed_modal -> transient_structural"',
        "setup_complete",
        "readback_status",
    ):
        assert keyword in script, keyword
    # Fixed support belongs to Static, never Modal/Transient.
    assert "MODAL.AddFixedSupport" not in script
    assert "TRANS.AddFixedSupport" not in script
    # Geometry/FixedSupport is assigned before both MSUP links.
    assert script.index("    configure_geometry(model)") < script.index(
        "    link_static_to_modal()"
    )
    assert script.index("    link_static_to_modal()") < script.index(
        "    link_modal_to_transient()"
    )


def test_rendered_pressure_setup_uses_pressure_magnitude_field(base_case, inventory) -> None:
    spec = transient_spec(
        excitation={
            "type": "pressure",
            "target": "face:F_load",
            "history": [
                {"time_s": 0.0, "value": 0.0},
                {"time_s": 0.05, "value": 1000.0},
                {"time_s": 0.1, "value": 1000.0},
            ],
        }
    )
    resolved = build(make_case(base_case, transient_structural=spec), inventory)
    script = render_prestressed_modal_transient_setup(resolved.setup)
    assert script.isascii()
    compile(script, "prestressed_modal_transient_pressure_setup.py", "exec")
    assert 'EXCITATION_TYPE = "pressure"' in script
    assert "STATIC.AddPressure()" in script
    assert "TRANS.AddPressure()" in script
    assert "field = load.Magnitude" in script


def test_rendered_readback_is_ascii_compilable_and_has_result_keys() -> None:
    script = render_prestressed_modal_transient_readback()
    assert script.isascii()
    compile(script, "prestressed_modal_transient_readback.py", "exec")
    for keyword in (
        "results_after_update.json",
        "readback_status",
        "static_analysis_name",
        "static_state",
        "static_solution_state",
        "modal_analysis_name",
        "modal_state",
        "modal_solution_state",
        "transient_analysis_name",
        "transient_state",
        "transient_solution_state",
        "PreStressEnvironmentModalIC",
        "ModalEnvironmentTransientMSUPIC",
        "static_fixed_support_state",
        "fixed_support_owner",
        "static_result_TotalDeformation_maximum",
        "static_result_EquivalentStress_maximum",
        "static_result_ForceReaction_total",
        "total_deformation_MaximumOfMaximumOverTime",
        "max_total_deformation_over_time",
        "max_equivalent_stress_over_time",
        "solve_out_static.txt",
        "solve_out_modal.txt",
        "solve_out_transient.txt",
        "materials_error",
    ):
        assert keyword in script, keyword
    assert "static_result_TotalDeformation_maximum" in script
    assert 'OUT[key + "_" + prop.lower()] = clean(getattr(obj, prop))' in script


def test_explicit_shortcut_chain_without_workflow_records_shortcut_assumption(base_case, inventory) -> None:
    case = make_case(
        base_case,
        workflow=None,
        analysis_chain="static_transient_structural",
    )
    resolved = build(case, inventory)
    joined = " ".join(resolved.assumptions)
    assert "static_to_transient_shortcut" in joined
    assert "三个分析" in joined
