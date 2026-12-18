from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
import yaml

from cae_auto.ansys.thermal_static_chain import (
    render_thermal_static_chain_readback,
    render_thermal_static_chain_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    ForceLoad,
    GravitySpec,
    StructuralProperties,
    WorkflowStep,
)
from cae_auto.planning import (
    UnsupportedWorkflow,
    build_thermal_static_chain_setup_from_case,
    plan_workflow,
)
from cae_auto.pipeline import preview_case

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
THERMAL_DIR = BENCH / "thermal_case"


def _thermal_chain_case():
    case = load_case_file(THERMAL_DIR / "case.yaml").case
    model = THERMAL_DIR / "input" / "beam_100x12x12.step"
    props = StructuralProperties(
        youngs_modulus_Pa=70e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
        thermal_conductivity_W_mK=121.0,
        specific_heat_J_kgK=900.0,
    )
    material = case.materials[0].model_copy(
        update={"grade": "AL-LIKE-CHAIN-K121", "properties": props}
    )
    rules = dict(case.selection_rules)
    rules["face:F_tip"] = rules["face:F_sink"].model_copy(update={"side": "max"})
    return case.model_copy(
        update={
            "model": case.model.model_copy(update={"file": str(model)}),
            "materials": [material],
            "supports": [case.supports[0]],
            "loads": [
                ForceLoad(type="force", target="face:F_tip", vector_N=(0.0, -20.0, 0.0))
            ],
            "gravity": GravitySpec(direction=(0.0, -1.0, 0.0), acceleration_m_s2=9.80665),
            "workflow": [
                WorkflowStep(id="thermal", kind="steady_thermal"),
                WorkflowStep(id="static", kind="static_structural", depends_on=["thermal"]),
            ],
            "selection_rules": rules,
        }
    )


def test_thermal_static_chain_plan_resolver_and_render() -> None:
    case = _thermal_chain_case()
    plan = plan_workflow(case)
    assert plan.route == "thermal_static_chain"
    assert plan.kinds == ("steady_thermal", "static_structural")
    inventory = json.loads((THERMAL_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_thermal_static_chain_setup_from_case(
        case.model_copy(update={"workflow": None}), inventory, element_size_mm=2.0
    )
    assert resolved.active_body_ids == (0,)
    setup_script = render_thermal_static_chain_setup(resolved.setup)
    readback_script = render_thermal_static_chain_readback(resolved.setup)
    compile(setup_script, "<thermal_chain_setup>", "exec")
    compile(readback_script, "<thermal_chain_readback>", "exec")
    assert setup_script.isascii() and readback_script.isascii()
    assert "temperature" in setup_script.lower()


def test_thermal_static_chain_preview_one_shot() -> None:
    case = _thermal_chain_case()
    tmp = Path(tempfile.mkdtemp(prefix="audit_thermal_chain_"))
    try:
        path = tmp / "case.yaml"
        path.write_text(
            yaml.safe_dump(case.model_dump(mode="json"), allow_unicode=True), encoding="utf-8"
        )
        preview = preview_case(path, inventory_path=THERMAL_DIR / "observed_inventory.json")
        assert preview["single_route"] == "thermal_static_chain"
        assert preview["one_shot_supported"] is True, preview["blockers"]
        assert preview["blockers"] == []
    finally:
        import shutil

        shutil.rmtree(tmp, ignore_errors=True)


def test_plan_rejects_missing_thermal_or_static_inputs() -> None:
    case = _thermal_chain_case()
    no_thermal = case.model_copy(update={"thermal": None})
    with pytest.raises(UnsupportedWorkflow, match="steady_thermal"):
        plan_workflow(no_thermal)
    no_loads = case.model_copy(update={"loads": [], "gravity": None})
    with pytest.raises(UnsupportedWorkflow, match="static_structural"):
        plan_workflow(no_loads)
    no_workflow_steps = case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="thermal", kind="steady_thermal"),
            ]
        }
    )
    with pytest.raises(Exception):
        plan_workflow(no_workflow_steps)
