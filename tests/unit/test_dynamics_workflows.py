from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

import pytest
import yaml

from cae_auto.contract import load_case_file
from cae_auto.contract.models import HarmonicResponseSpec, StructuralProperties, WorkflowStep
from cae_auto.planning import (
    UnsupportedWorkflow,
    build_modal_shock_setup_from_case,
    plan_workflow,
)
from cae_auto.pipeline import preview_case

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
RV_DIR = BENCH / "rv_case"
SRS_DIR = BENCH / "shock_srs_case"


def _preview_temp(tmp_path: Path, case, inv_path: Path):
    prepared = case.model_copy(
        update={"model": case.model.model_copy(update={"file": str(tmp_path / "input" / "Cantilever.stp")})}
    )
    (tmp_path / "input").mkdir(exist_ok=True)
    shutil.copy2(SRS_DIR / "input" / "Cantilever.stp", tmp_path / "input" / "Cantilever.stp")
    path = tmp_path / "case.yaml"
    path.write_text(yaml.safe_dump(prepared.model_dump(mode="json"), allow_unicode=True), encoding="utf-8")
    return preview_case(path, inventory_path=inv_path)


def test_modal_to_random_vibration_workflow_maps_to_existing_route(tmp_path: Path) -> None:
    case = load_case_file(RV_DIR / "case.yaml").case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="modal", kind="modal"),
                WorkflowStep(id="rv", kind="random_vibration", depends_on=["modal"]),
            ]
        }
    )
    plan = plan_workflow(case)
    assert plan.route == "random_vibration"
    preview = _preview_temp(tmp_path, case, RV_DIR / "observed_inventory.json")
    assert preview["single_route"] == "random_vibration"
    assert preview["one_shot_supported"] is True
    assert preview["blockers"] == []


def test_modal_to_srs_workflow_supports_explicit_material(tmp_path: Path) -> None:
    case = load_case_file(SRS_DIR / "case.yaml").case
    srs = case.shock
    props = StructuralProperties(
        youngs_modulus_Pa=70000000000.0,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
    )
    material = case.materials[0].model_copy(update={"grade": "AL-LIKE-E70", "properties": props})
    case = case.model_copy(
        update={
            "materials": [material],
            "workflow": [
                WorkflowStep(id="modal", kind="modal"),
                WorkflowStep(id="srs", kind="response_spectrum_srs", depends_on=["modal"]),
            ],
        }
    )
    plan = plan_workflow(case)
    assert plan.route == "response_spectrum_srs"
    inventory = json.loads((SRS_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_modal_shock_setup_from_case(
        case.model_copy(update={"workflow": None}), inventory, element_size_mm=2.0
    )
    assert resolved.setup.material is not None
    assert resolved.setup.material.label == "AL-LIKE-E70"
    preview = _preview_temp(tmp_path, case, SRS_DIR / "observed_inventory.json")
    assert preview["single_route"] == "response_spectrum_srs"
    assert preview["one_shot_supported"] is True
    assert preview["blockers"] == []


def test_workflow_rejects_uncovered_static_inputs_and_new_sections() -> None:
    case = load_case_file(RV_DIR / "case.yaml").case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="modal", kind="modal"),
                WorkflowStep(id="rv", kind="random_vibration", depends_on=["modal"]),
            ],
            "gravity": {"direction": [0, 0, -1], "acceleration_m_s2": 9.80665},
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="未编排 static_structural"):
        plan_workflow(case)
    case2 = load_case_file(RV_DIR / "case.yaml").case.model_copy(
        update={
            "workflow": [
                WorkflowStep(id="modal", kind="modal"),
                WorkflowStep(id="rv", kind="random_vibration", depends_on=["modal"]),
            ],
            "harmonic_response": HarmonicResponseSpec.model_validate(
                {
                    "method": "msup",
                    "excitation": {"type": "force", "target": "face:F_tip", "amplitude": 10.0},
                    "frequency_range": {"start_Hz": 10.0, "end_Hz": 1000.0, "points": 10},
                    "damping_ratio": 0.02,
                }
            ),
        }
    )
    with pytest.raises(UnsupportedWorkflow, match="未编排 harmonic_response"):
        plan_workflow(case2)


def test_modal_to_harmonic_workflow_maps_to_harmonic_route(tmp_path: Path) -> None:
    case = load_case_file(RV_DIR / "case.yaml").case.model_copy(
        update={
            "random_vibration": None,
            "harmonic_response": HarmonicResponseSpec.model_validate(
                {
                    "method": "msup",
                    "excitation": {"type": "force", "target": "face:F_tip", "amplitude": 100.0},
                    "frequency_range": {"start_Hz": 20.0, "end_Hz": 2000.0, "points": 20},
                    "damping_ratio": 0.02,
                }
            ),
            "selection_rules": {
                **load_case_file(RV_DIR / "case.yaml").case.selection_rules,
                "face:F_tip": load_case_file(RV_DIR / "case.yaml").case.selection_rules["face:F_fixed"].model_copy(
                    update={"side": "max"}
                ),
            },
            "workflow": [
                WorkflowStep(id="modal", kind="modal"),
                WorkflowStep(id="harmonic", kind="harmonic_response", depends_on=["modal"]),
            ],
        }
    )
    plan = plan_workflow(case)
    assert plan.route == "harmonic_response"
    preview = _preview_temp(tmp_path, case, RV_DIR / "observed_inventory.json")
    assert preview["single_route"] == "harmonic_response"
    assert preview["one_shot_supported"] is True, preview["blockers"]
    assert preview["blockers"] == []
