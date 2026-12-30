from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.ansys.prestressed_modal_random import (
    render_prestressed_modal_random_readback,
    render_prestressed_modal_random_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import BoltSpec, CaseSpec, WorkflowStep
from cae_auto.pipeline import (
    UnsupportedPipelineCase,
    _summarize_metrics,
    classify_case,
    preview_case,
)
from cae_auto.planning import (
    ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
    UnsupportedRandomVibrationScope,
    UnsupportedWorkflow,
    build_modal_random_setup_from_case,
    build_prestressed_modal_random_setup_from_case,
    plan_workflow,
)
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
CHAIN_DIR = BENCH / "prestressed_rv_case"
CHAIN_CASE = CHAIN_DIR / "case.yaml"
CHAIN_INV = CHAIN_DIR / "observed_inventory.json"


def _case():
    return load_case_file(CHAIN_CASE).case


def test_valid_chain_plans_and_routes() -> None:
    case = _case()
    plan = plan_workflow(case)
    assert plan.route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    assert plan.kinds == ("static_structural", "modal", "random_vibration")
    assert [s.id for s in plan.steps] == ["prestress", "modal_prestressed", "base_rv"]
    assert classify_case(case) == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION


def test_preview_exposes_workflow_plan_and_is_one_shot() -> None:
    preview = preview_case(CHAIN_CASE)
    assert preview["single_route"] == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    assert preview["one_shot_supported"] is True
    assert preview["blockers"] == []
    assert preview["workflow_plan"]["route"] == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    assert preview["requested_families"] == ["static_structural", "modal", "random_vibration"]


def test_contract_rejects_single_step_duplicate_unknown_and_cycle() -> None:
    case = _case()
    payload = case.model_dump()
    with pytest.raises(ValidationError, match="至少需要 2 个步骤"):
        CaseSpec.model_validate({**payload, "workflow": [WorkflowStep(id="only", kind="modal")]})
    with pytest.raises(ValidationError, match="不能重复"):
        CaseSpec.model_validate(
            {
                **payload,
                "workflow": [
                    WorkflowStep(id="a", kind="static_structural"),
                    WorkflowStep(id="a", kind="modal", depends_on=["a"]),
                ],
            }
        )
    with pytest.raises(ValidationError, match="未知步骤"):
        CaseSpec.model_validate(
            {
                **payload,
                "workflow": [
                    WorkflowStep(id="a", kind="static_structural"),
                    WorkflowStep(id="b", kind="modal", depends_on=["ghost"]),
                ],
            }
        )
    with pytest.raises(ValidationError, match="循环依赖"):
        CaseSpec.model_validate(
            {
                **payload,
                "workflow": [
                    WorkflowStep(id="a", kind="static_structural", depends_on=["b"]),
                    WorkflowStep(id="b", kind="modal", depends_on=["a"]),
                    WorkflowStep(id="c", kind="random_vibration", depends_on=["b"]),
                ],
            }
        )


def test_plan_rejects_uncovered_inputs_and_non_linear_dependencies() -> None:
    case = _case()
    no_rv = case.model_copy(update={"random_vibration": None})
    with pytest.raises(UnsupportedWorkflow, match="未提供"):
        plan_workflow(no_rv)
    uncovered = case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            ]
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="未编排 random_vibration"):
        plan_workflow(uncovered)
    invalid_chain = case.model_copy(
        update={
            "random_vibration": None,
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_a", kind="modal", depends_on=["prestress"]),
                WorkflowStep(id="modal_b", kind="modal", depends_on=["modal_a"]),
            ],
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="不支持该组合链|仅支持单链"):
        plan_workflow(invalid_chain)
    shortcut = case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
                WorkflowStep(id="base_rv", kind="random_vibration", depends_on=["prestress"]),
            ]
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="单链|线性依赖"):
        plan_workflow(shortcut)
    with pytest.raises(UnsupportedWorkflow, match="requested_metrics"):
        plan_workflow(case.model_copy(update={"requested_metrics": ["x"]}))
    bolt = BoltSpec(
        id="B1",
        position_mm=(1.0, 2.0, 3.0),
        diameter_mm=3.0,
        connection="beam",
        reference_body="body:beam",
        mobile_body="body:beam",
    )
    assert plan_workflow(case.model_copy(update={"bolts": [bolt]})).route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    # bolts 只在该链开放：static -> modal 链仍拒绝
    static_modal = case.model_copy(
        update={
            "random_vibration": None,
            "bolts": [bolt],
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            ],
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="bolts"):
        plan_workflow(static_modal)
    with pytest.raises(ValidationError):
        WorkflowStep(id="x", kind="not_a_kind")


def test_resolver_builds_static_and_rv_stages_consistently() -> None:
    case = _case()
    inventory = json.loads(CHAIN_INV.read_text(encoding="utf-8"))
    resolved = build_prestressed_modal_random_setup_from_case(case, inventory, element_size_mm=2.0)
    static = resolved.setup.static
    rv = resolved.setup.rv
    assert static.gravity is not None
    assert len(static.forces) == 2
    assert len(static.pressures) == 1
    assert rv.direction == "Y"
    assert len(rv.psd_points) == 2
    assert rv.maximum_modes == 6
    assert static.active_body_indices == rv.active_body_indices
    assert static.fixed_face_ids == rv.fixed_face_ids
    assert any("prestress_link" in item for item in resolved.assumptions)
    assert any("template default" in item or "模板默认" in item for item in resolved.assumptions)
    assert len(resolved.audits) >= 4
    as_dict = resolved.to_dict()
    assert as_dict["setup"]["static"]["forces"][0]["face_ids"]


def test_old_single_family_resolver_refuses_workflow_case() -> None:
    case = _case()
    inventory = json.loads(CHAIN_INV.read_text(encoding="utf-8"))
    with pytest.raises(UnsupportedRandomVibrationScope, match="workflow"):
        build_modal_random_setup_from_case(case, inventory, element_size_mm=2.0)


def test_rendered_scripts_are_ascii_compilable_and_embed_links_and_loads() -> None:
    case = _case()
    inventory = json.loads(CHAIN_INV.read_text(encoding="utf-8"))
    resolved = build_prestressed_modal_random_setup_from_case(case, inventory, element_size_mm=2.0)
    setup = render_prestressed_modal_random_setup(resolved.setup)
    readback = render_prestressed_modal_random_readback()
    compile(setup, "<prestressed_setup>", "exec")
    compile(readback, "<prestressed_readback>", "exec")
    assert setup.isascii() and readback.isascii()
    for token in (
        "AddStaticStructuralAnalysis",
        "AddModalAnalysis",
        "PreStressEnvironmentModalIC",
        "ModalEnvironmentPSDIC",
        "AddEarthGravity",
        "AddForce",
        "AddPressure",
        "static_total_deformation_maximum",
        "static_reaction_",
    ):
        assert token in setup
    assert "PreStressEnvironmentModalIC" in readback
    assert "TotalDeformation" in readback
    assert "@ROUND_DIR@" in setup and "@ROUND_DIR@" in readback


def test_metric_summary_for_prestressed_chain() -> None:
    metrics = _summarize_metrics(
        ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
        {
            "static_total_deformation_maximum": "1.2E-04 [m]",
            "static_equivalent_stress_maximum": "95.0E6 [Pa]",
            "static_reaction_total": "100.5 [N]",
            "baseline_rv_directional_deformation_maximum": "4.0E-06 [m]",
            "baseline_rv_equivalent_stress_maximum": "1.5E6 [Pa]",
            "scaled_rv_directional_deformation_maximum": "8.0E-06 [m]",
            "scaled_rv_equivalent_stress_maximum": "3.0E6 [Pa]",
            "material_mode": "modified_single_material_in_place",
            "final_static_state": "Solved",
            "final_modal_state": "Solved",
            "final_rv_state": "Solved",
        },
    )
    assert metrics["static_total_deformation_max_m"] == pytest.approx(1.2e-4)
    assert metrics["static_equivalent_stress_max_Pa"] == pytest.approx(95.0e6)
    assert metrics["random_1sigma_directional_deformation_m"] == pytest.approx(4.0e-6)
    assert metrics["scaled_4x_equivalent_stress_Pa"] == pytest.approx(3.0e6)
    assert metrics["modal_state"] == "Solved"


def test_chain_material_scope_accepts_multimaterial_and_rejects_missing_props() -> None:
    case = _case()
    # P0-3: prestressed RV chain accepts multiple materials (inventory-level
    # body/material conflicts are checked later by the chain resolver).
    multi = case.model_copy(
        update={"materials": [*case.materials, *case.materials]}
    )
    assert plan_workflow(multi).route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    no_props = case.materials[0].model_copy(update={"properties": None})
    with pytest.raises(UnsupportedWorkflow, match="unknown_material_grade"):
        plan_workflow(case.model_copy(update={"materials": [no_props]}))
    # Other chains remain single-material.
    static_modal = case.model_copy(
        update={
            "random_vibration": None,
            "materials": [*case.materials, *case.materials],
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            ],
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="单材料"):
        plan_workflow(static_modal)
