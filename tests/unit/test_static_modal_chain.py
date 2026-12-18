from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.ansys.prestressed_modal import (
    PrestressedModalSetup,
    render_prestressed_modal_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import WorkflowStep
from cae_auto.planning import (
    ROUTE_PRESTRESSED_MODAL,
    build_prestressed_modal_setup_from_case,
    plan_workflow,
)
from cae_auto.pipeline import ROUTE_PRESTRESSED_MODAL as PIPELINE_ROUTE, classify_case, preview_case
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
CHAIN_DIR = BENCH / "prestressed_rv_case"
CHAIN_CASE = CHAIN_DIR / "case.yaml"
CHAIN_INV = CHAIN_DIR / "observed_inventory.json"


def _static_modal_case():
    case = load_case_file(CHAIN_CASE).case
    return case.model_copy(
        update={
            "random_vibration": None,
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            ],
        }
    )


def test_static_modal_route_plan_and_classification() -> None:
    case = _static_modal_case()
    plan = plan_workflow(case)
    assert plan.route == ROUTE_PRESTRESSED_MODAL == PIPELINE_ROUTE
    assert plan.kinds == ("static_structural", "modal")
    assert classify_case(case) == ROUTE_PRESTRESSED_MODAL


def test_static_modal_resolver_and_render() -> None:
    case = _static_modal_case()
    inventory = json.loads(CHAIN_INV.read_text(encoding="utf-8"))
    resolved = build_prestressed_modal_setup_from_case(case, inventory, element_size_mm=2.0)
    setup = resolved.setup
    assert isinstance(setup, PrestressedModalSetup)
    assert setup.maximum_modes == 6
    assert setup.static.gravity is not None
    assert len(setup.static.forces) == 2
    assert len(setup.static.pressures) == 1
    assert resolved.active_body_ids == (1,)
    script = render_prestressed_modal_setup(setup)
    compile(script, "<prestressed_modal_setup>", "exec")
    assert script.isascii()
    for token in (
        "AddModalAnalysis",
        "PreStressEnvironmentModalIC",
        "MaximumModesToFind",
        "UseAdaptiveSizing",
        "solve_out_modal.txt",
        'record_states("final")',
    ):
        assert token in script
    assert "PSD" not in script


def test_static_modal_requires_random_vibration_absent_and_covered() -> None:
    case = load_case_file(CHAIN_CASE).case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="prestress", kind="static_structural"),
                WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            ]
        }
    )
    # random_vibration still present while workflow omits it -> rejected
    with pytest.raises(Exception, match="未编排 random_vibration"):
        plan_workflow(case)


def test_preview_static_modal_is_one_shot() -> None:
    # use a temp copy with absolute model path so preview can use repo inventory
    import tempfile
    import yaml

    case = _static_modal_case()
    model = CHAIN_DIR / "input" / "Cantilever.stp"
    prepared = case.model_copy(update={"model": case.model.model_copy(update={"file": str(model)})})
    tmp = Path(tempfile.mkdtemp(prefix="audit_static_modal_"))
    try:
        path = tmp / "case.yaml"
        path.write_text(yaml.safe_dump(prepared.model_dump(mode="json"), allow_unicode=True), encoding="utf-8")
        preview = preview_case(path, inventory_path=CHAIN_INV)
        assert preview["single_route"] == ROUTE_PRESTRESSED_MODAL
        assert preview["one_shot_supported"] is True
        assert preview["blockers"] == []
        assert preview["workflow_plan"]["route"] == ROUTE_PRESTRESSED_MODAL
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)
