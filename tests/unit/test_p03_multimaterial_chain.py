"""P0-3: multi-material + multi-body + beam-bolt static->modal->random_vibration chain."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto import pipeline
from cae_auto.ansys.materials_import import MultiMaterialStaticSetup
from cae_auto.ansys.modal_random import render_modal_random_setup
from cae_auto.ansys.prestressed_modal_random import render_prestressed_modal_random_setup
from cae_auto.ansys.prestressed_modal_random import render_prestressed_modal_random_readback
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    GravitySpec,
    MaterialSpec,
    PsdPoint,
    RandomVibrationSpec,
    WorkflowStep,
)
from cae_auto.planning.prestressed_modal_random_resolver import (
    build_prestressed_modal_random_setup_from_case,
)
from cae_auto.planning.workflow import plan_workflow

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "cases" / "_benchmarks" / "bolt_cover_case"


def _multi_bolt_chain_case():
    case = load_case_file(FIXTURE / "case.yaml").case
    inventory = json.loads(
        (FIXTURE / "observed_inventory.json").read_text(encoding="utf-8")
    )
    materials = [
        MaterialSpec(target="body:cavity", grade="5052-H34"),
        MaterialSpec(target="body:cover", grade="6061-T651"),
    ]
    rv = RandomVibrationSpec(
        direction="Z",
        reference="base",
        psd=[
            PsdPoint(frequency_Hz=20.0, psd_g2_Hz=0.01),
            PsdPoint(frequency_Hz=2000.0, psd_g2_Hz=0.001),
        ],
    )
    updated = case.model_copy(
        update={
            "case_id": "bolt_cover_prestressed_rv",
            "materials": materials,
            "loads": [],
            "gravity": GravitySpec(direction=(0.0, 0.0, -1.0), acceleration_m_s2=9.80665),
            "random_vibration": rv,
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
                WorkflowStep(id="base_rv", kind="random_vibration", depends_on=["modal_prestressed"]),
            ],
        }
    )
    return updated, inventory


def test_chain_planner_accepts_multimaterial_and_bolts() -> None:
    case, _ = _multi_bolt_chain_case()
    plan = plan_workflow(case)
    assert plan.route == "static_prestressed_modal_random_vibration"


def test_multimaterial_bolt_chain_resolver_and_script_compile_ready() -> None:
    case, inventory = _multi_bolt_chain_case()
    resolved = build_prestressed_modal_random_setup_from_case(
        case, inventory, element_size_mm=2.0
    )
    static = resolved.setup.static
    rv = resolved.setup.rv
    assert isinstance(static, MultiMaterialStaticSetup)
    assert [m.name for m in static.materials] == ["5052-H34", "6061-T651"]
    assert static.body_materials == ((0, "5052-H34"), (1, "6061-T651"))
    assert len(static.bolts) == 4
    assert static.bolt_body_pairs == ((0, 1),) * 4
    assert [m.name for m in static.bolt_materials] == ["BOLT_304_STAINLESS"]
    assert rv.material is None
    assert rv.active_body_indices == (0, 1)
    assert rv.direction == "Z"
    assert len(rv.psd_points) == 2
    assert rv.result_prefix == "rv_bolt_cover_prestressed_rv"

    summary = resolved.to_dict()
    assert summary["setup"]["static"]["material"] is None
    assert [m["name"] for m in summary["setup"]["static"]["materials"]] == [
        "5052-H34",
        "6061-T651",
    ]
    assert summary["setup"]["static"]["body_materials"] == [
        {"body_index": 0, "material": "5052-H34"},
        {"body_index": 1, "material": "6061-T651"},
    ]
    assert len(summary["setup"]["static"]["bolts"]) == 4
    assert any("多材料逐 body MatML" in item for item in resolved.assumptions)
    assert any("bolt_connection" in item for item in resolved.assumptions)

    script = render_prestressed_modal_random_setup(resolved.setup)
    assert script.isascii()
    compile(script, "<multi_chain>", "exec")
    for token in (
        "@MULTI_MATERIAL_MODE@",
        "@MULTI_MATERIALS_XML@",
        "@EXPECTED_MATERIALS@",
        "@BODY_MATERIALS@",
        "@BOLT_COUNT@",
        "@BOLTS_JSON@",
        "@BOLT_MATERIALS_XML@",
    ):
        assert token not in script, token
    assert "MULTI_MATERIAL_MODE = True" in script
    assert "BODY_MATERIALS = [[0, \"5052-H34\"], [1, \"6061-T651\"]]" in script
    assert "BOLT_COUNT = 4" in script
    assert "AddEarthGravity()" in script
    assert "AddEquivalentStressPSD()" in script
    assert "conns.AddBeam()" in script
    assert "contact.Suppressed = True" in script
    assert render_prestressed_modal_random_readback().isascii()


def test_pipeline_prepare_route_renders_multimaterial_bolt_chain_script() -> None:
    case, inventory = _multi_bolt_chain_case()
    route, template, setup, readback, assumptions, resolution, resolved = (
        pipeline._prepare_route(
            case,
            inventory,
            element_size_mm=2.0,
            allow_model_default_material=False,
        )
    )
    assert route == "static_prestressed_modal_random_vibration"
    assert template == "Random Vibration"
    assert setup.isascii()
    compile(setup, "<chain_pipeline>", "exec")
    assert "MULTI_MATERIAL_MODE = True" in setup
    assert "BOLT_COUNT = 4" in setup
    assert resolution["setup"]["static"]["bolts"]
    assert any("多材料" in item for item in assumptions)


def test_modal_random_single_route_template_prefers_psd_equivalent_stress_api() -> None:
    from cae_auto.contract import load_case_file
    from cae_auto.planning.modal_random_resolver import build_modal_random_setup_from_case

    fixture = ROOT / "cases" / "_benchmarks" / "rv_case"
    case = load_case_file(fixture / "case.yaml").case
    inventory = json.loads(
        (fixture / "observed_inventory.json").read_text(encoding="utf-8")
    )
    resolved = build_modal_random_setup_from_case(case, inventory, element_size_mm=2.0)
    script = render_modal_random_setup(resolved.setup)
    assert "AddEquivalentStressPSD()" in script
    assert "if hasattr(solution, \"AddEquivalentStressPSD\")" in script
