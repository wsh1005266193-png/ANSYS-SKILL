"""v1.3.1 templates, benchmarks and release_check flow coverage."""

from __future__ import annotations

import runpy
from pathlib import Path

import yaml

from cae_auto.contract.models import CaseSpec
from cae_auto.pipeline import preview_case

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"

TEMPLATES = (
    "transient_thermal_template.yaml",
    "steady_thermal_transient_thermal_template.yaml",
    "static_modal_harmonic_response_template.yaml",
    "static_modal_response_spectrum_srs_template.yaml",
    "static_modal_transient_structural_template.yaml",
    "static_transient_structural_template.yaml",
    "shared_model_template.yaml",
)

NEW_BENCHMARKS = (
    "transient_thermal",
    "transient_thermal_hist",
    "steady_transient_thermal",
    "static_modal_harmonic",
    "static_modal_srs",
    "static_modal_transient",
    "static_transient_direct",
    "shared_static_steady",
    "shared_steady_transient",
    "shared_static_modal",
    "shared_modal_transient",
)

NEW_FLOWS = (
    "transient_thermal",
    "transient_thermal_hist",
    "steady_transient_thermal",
    "static_transient_structural",
    "static_modal_harmonic",
    "static_modal_srs",
    "static_modal_transient",
    "shared_static_steady",
    "shared_steady_transient",
    "shared_static_modal",
    "shared_modal_transient",
)


def test_v131_templates_validate_against_case_contract() -> None:
    for name in TEMPLATES:
        path = ROOT / "templates" / name
        assert path.is_file(), name
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        case = CaseSpec.model_validate(raw)
        assert case.analysis_chain is not None
        assert case.requested_metrics == []
        assert raw["model"]["file"] == "input/model.step"


def test_v131_benchmarks_preview_run_once() -> None:
    for name in NEW_BENCHMARKS:
        case_dir = BENCH / name
        assert (case_dir / "case.yaml").is_file(), name
        assert (case_dir / "observed_inventory.json").is_file(), name
        assert (case_dir / "input").is_dir(), name
        preview = preview_case(
            case_dir / "case.yaml",
            inventory_path=case_dir / "observed_inventory.json",
        )
        assert preview["next_action"] == "run_once", (name, preview.get("blockers"))


def test_release_check_includes_new_flows_with_existing_cases() -> None:
    namespace = runpy.run_path(str(ROOT / "scripts" / "release_check.py"))
    specs = namespace["FLOW_SPECS"]
    for flow in NEW_FLOWS:
        assert flow in specs, flow
        spec = specs[flow]
        assert spec["kind"] == "run-case"
        case_path = ROOT / spec["case"]
        assert case_path.is_file(), (flow, case_path)
        assert (case_path.parent / "observed_inventory.json").is_file(), flow
        assert (case_path.parent / "input").is_dir(), flow
