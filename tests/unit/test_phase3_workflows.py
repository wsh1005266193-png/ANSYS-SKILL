from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest
import yaml

from cae_auto.contract import load_case_file
from cae_auto.contract.models import FatigueSpec, SnPoint, WorkflowStep
from cae_auto.planning import (
    UnsupportedWorkflow,
    build_fatigue_static_setup_from_case,
    plan_workflow,
)
from cae_auto.pipeline import (
    _summarize_metrics,
    _validate_metrics,
    preview_case,
)

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
CHAIN_DIR = BENCH / "prestressed_rv_case"
CHAIN_CASE = CHAIN_DIR / "case.yaml"


def _fatigue_case():
    case = load_case_file(CHAIN_CASE).case
    fatigue = FatigueSpec(
        method="stress_life",
        loading_type="fully_reversed",
        stress_component="signed_von_mises",
        scale_factor=1.0,
        infinite_life_cycles=1e9,
        sn_curve=[
            SnPoint(stress_amplitude_Pa=400e6, cycles=1e3),
            SnPoint(stress_amplitude_Pa=200e6, cycles=1e4),
            SnPoint(stress_amplitude_Pa=100e6, cycles=1e5),
            SnPoint(stress_amplitude_Pa=50e6, cycles=1e6),
        ],
    )
    return case.model_copy(
        update={
            "random_vibration": None,
            "fatigue": fatigue,
            "workflow": [
                WorkflowStep(id="static", kind="static_structural"),
                WorkflowStep(id="fatigue", kind="fatigue", depends_on=["static"]),
            ],
        }
    )


def test_static_fatigue_plan_resolver_and_preview() -> None:
    case = _fatigue_case()
    plan = plan_workflow(case)
    assert plan.route == "static_fatigue"
    inventory = json.loads((CHAIN_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_fatigue_static_setup_from_case(
        case.model_copy(update={"workflow": None}), inventory, element_size_mm=2.0
    )
    assert resolved.active_body_ids == (1,)
    tmp = Path(tempfile.mkdtemp(prefix="audit_fatigue_chain_"))
    try:
        prepared = case.model_copy(
            update={"model": case.model.model_copy(update={"file": str(CHAIN_DIR / "input" / "Cantilever.stp")})}
        )
        path = tmp / "case.yaml"
        path.write_text(yaml.safe_dump(prepared.model_dump(mode="json"), allow_unicode=True), encoding="utf-8")
        preview = preview_case(path, inventory_path=CHAIN_DIR / "observed_inventory.json")
        assert preview["single_route"] == "static_fatigue"
        assert preview["one_shot_supported"] is True, preview["blockers"]
        assert preview["blockers"] == []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_fatigue_metrics_summary_and_validation() -> None:
    raw = {
        "max_total_deformation": "1.0E-04 [m]",
        "max_equivalent_stress": "91.77058E6 [Pa]",
        "reaction_total": "100 [N]",
        "fatigue_life_maximum_cycles": 1000000.0,
        "fatigue_life_minimum_cycles": 133013.69,
        "fatigue_damage_maximum": 7518.02,
        "fatigue_damage_minimum": 1000.0,
        "fatigue_safety_factor_maximum": 15.0,
        "fatigue_safety_factor_minimum": 0.5448,
        "material_mode": "modified_single_material_in_place",
        "fatigue_analysis_state_after_solve": "Solved",
        "fatigue_solution_state_after_solve": "Solved",
        "fatigue_tool_state_after_solve": "Solved",
    }
    metrics = _summarize_metrics("static_fatigue", raw, {"readback_status": "OK"})
    assert metrics["max_total_deformation_m"] == pytest.approx(1e-4)
    assert metrics["fatigue_life_min_cycles"] == pytest.approx(133013.69)
    assert metrics["fatigue_state"] == "Solved"
    assert _validate_metrics(metrics) is None
    raw2 = dict(raw)
    raw2["fatigue_life_minimum_cycles"] = None
    assert _validate_metrics(_summarize_metrics("static_fatigue", raw2, None)) is not None


def test_fatigue_workflow_requires_static_and_fatigue() -> None:
    case = _fatigue_case()
    with pytest.raises(UnsupportedWorkflow):
        plan_workflow(case.model_copy(update={"fatigue": None}))
    with pytest.raises(UnsupportedWorkflow):
        plan_workflow(case.model_copy(update={"loads": [], "gravity": None}))
