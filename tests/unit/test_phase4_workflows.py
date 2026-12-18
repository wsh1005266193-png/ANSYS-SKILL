from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest
import yaml

from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    TopologyOptimizationSpec,
    TransientExcitation,
    TransientHistoryPoint,
    TransientStructuralSpec,
    WorkflowStep,
)
from cae_auto.planning import (
    build_topology_static_setup_from_case,
    build_transient_structural_setup_from_case,
    plan_workflow,
)
from cae_auto.pipeline import (
    _parse_quantity,
    _summarize_metrics,
    _validate_metrics,
    preview_case,
)

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"


def _temp_preview(case, inv_dir: Path):
    tmp = Path(tempfile.mkdtemp(prefix="audit_chain_"))
    model = inv_dir / "input" / "Cantilever.stp"
    prepared = case.model_copy(update={"model": case.model.model_copy(update={"file": str(model)})})
    (tmp / "input").mkdir()
    shutil.copy2(model, tmp / "input" / "Cantilever.stp")
    path = tmp / "case.yaml"
    path.write_text(yaml.safe_dump(prepared.model_dump(mode="json"), allow_unicode=True), encoding="utf-8")
    try:
        return preview_case(path, inventory_path=inv_dir / "observed_inventory.json")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_static_to_topology_workflow_plan_preview_resolver() -> None:
    inv_dir = BENCH / "cantilever_loads_case"
    case = load_case_file(inv_dir / "case.yaml").case.model_copy(
        update={
            "topology_optimization": TopologyOptimizationSpec(
                design_region="body:beam",
                exclude_regions=["face:F_fixed", "face:F_pressure"],
                objective="minimize_compliance",
                volume_fraction_percent=40.0,
                member_size_min_mm=3.0,
                member_size_max_mm=12.0,
                smoothing=True,
                export_stl=True,
                max_iterations=15,
            ),
            "workflow": [
                WorkflowStep(id="static", kind="static_structural"),
                WorkflowStep(id="topology", kind="topology_optimization", depends_on=["static"]),
            ],
        }
    )
    plan = plan_workflow(case)
    assert plan.route == "static_topology_optimization"
    inventory = json.loads((inv_dir / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_topology_static_setup_from_case(
        case.model_copy(update={"workflow": None}), inventory, element_size_mm=2.0
    )
    assert resolved.active_body_ids == (1,)
    preview = _temp_preview(case, inv_dir)
    assert preview["single_route"] == "static_topology_optimization"
    assert preview["one_shot_supported"] is True, preview["blockers"]
    assert preview["blockers"] == []


def test_topology_metric_summary_and_validation() -> None:
    raw = {
        "max_total_deformation": "9.369746612566844E-05 [m]",
        "max_equivalent_stress": "97491749.754397765 [Pa]",
        "reaction_total": "100.17512534182239 [N]",
        "topology_original_volume": "4.2250001985877361E-06 [m m m]",
        "topology_final_volume": "2.564299963925265E-06 [m m m]",
        "topology_original_mass": "0.033166251605507568 [kg]",
        "topology_final_mass": "0.020129754637309816 [kg]",
        "topology_percent_volume_of_original": "60.6934874176",
        "topology_percent_mass_of_original": "60.6934870927",
        "topology_iteration_number": "8",
        "topology_density_minimum": "0.0010000000475",
        "topology_density_maximum": "1.0",
        "material_mode": "modified_single_material_in_place",
        "static_state": "Solved",
        "static_solution_state": "Solved",
        "topology_state": "Solved",
        "topology_solution_state": "Solved",
        "topology_density_state": "Solved",
        "warnings": [],
    }
    metrics = _summarize_metrics("static_topology_optimization", raw, {"readback_status": "OK"})
    assert metrics["static_total_deformation_max_m"] == pytest.approx(9.369746612566844e-5)
    assert metrics["topology_original_volume_m3"] == pytest.approx(4.2250001986e-6)
    assert metrics["topology_final_mass_kg"] == pytest.approx(0.020129754637)
    assert metrics["topology_percent_volume_of_original_pct"] == pytest.approx(60.6934874176)
    assert metrics["topology_iteration_number"] == pytest.approx(8.0)
    assert _validate_metrics(metrics) is None
    assert _parse_quantity("4.225E-06 [m m m]", "volume_m3") == pytest.approx(4.225e-6)


def test_modal_to_transient_workflow_plan_preview_resolver() -> None:
    inv_dir = BENCH / "cantilever_loads_case"
    case = load_case_file(inv_dir / "case.yaml").case
    case = case.model_copy(
        update={
            "gravity": None,
            "loads": [],
            "transient_structural": TransientStructuralSpec(
                method="msup",
                end_time_s=0.1,
                time_step_s=0.01,
                damping_ratio=0.02,
                excitation=TransientExcitation(
                    type="force",
                    target="face:F_tip",
                    history=[
                        TransientHistoryPoint(time_s=0.0, value=0.0),
                        TransientHistoryPoint(time_s=0.05, value=100.0),
                        TransientHistoryPoint(time_s=0.1, value=100.0),
                    ],
                ),
            ),
            "workflow": [
                WorkflowStep(id="modal", kind="modal"),
                WorkflowStep(id="transient", kind="transient_structural", depends_on=["modal"]),
            ],
        }
    )
    plan = plan_workflow(case)
    assert plan.route == "transient_structural"
    inventory = json.loads((inv_dir / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_transient_structural_setup_from_case(
        case.model_copy(update={"workflow": None}), inventory, element_size_mm=2.0
    )
    assert resolved.active_body_ids == (1,)
    preview = _temp_preview(case, inv_dir)
    assert preview["single_route"] == "transient_structural"
    assert preview["one_shot_supported"] is True, preview["blockers"]
    assert preview["blockers"] == []


def test_transient_metric_summary_and_validation() -> None:
    raw = {
        "max_total_deformation_over_time": "0.00025468041787599739 [m]",
        "max_equivalent_stress_over_time": "101599424.82185549 [Pa]",
        "material_mode": "modified_single_material_in_place",
        "final_modal_state": "Solved",
        "final_transient_state": "Solved",
    }
    metrics = _summarize_metrics("transient_structural", raw, {"readback_status": "OK"})
    assert metrics["transient_max_total_deformation_m"] == pytest.approx(2.54680417876e-4)
    assert metrics["transient_max_equivalent_stress_Pa"] == pytest.approx(101599424.82)
    assert _validate_metrics(metrics) is None
