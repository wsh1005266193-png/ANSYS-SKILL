"""v1.3.1 chain catalog, explicit analysis_chain and chain-selection gate."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from cae_auto import cli, pipeline
from cae_auto.contract.models import AnalysisChainSpec, CaseSpec
from cae_auto.planning.chain_catalog import (
    CHAIN_BY_ID,
    CHAIN_CATALOG,
    FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED,
    FEASIBILITY_INFEASIBLE,
    FEASIBILITY_SUPPORTED,
    LINK_RESULT_COUPLED,
    LINK_SHARED_MODEL,
    LINK_SINGLE,
    SHARED_MODEL_ALLOWED_KINDS,
    classify_result_chain_kinds,
    classify_shared_model_kinds,
    list_chains,
    shared_model_spec,
)
from cae_auto.planning.chain_gate import evaluate_chain_gate
from cae_auto.pipeline import preview_case, run_case

BENCH = Path(__file__).resolve().parents[2] / "cases" / "_benchmarks"


def _copy_case(tmp_path: Path, name: str, label: str | None = None) -> tuple[Path, dict]:
    dst = tmp_path / (label or name)
    shutil.copytree(BENCH / name, dst)
    case_path = dst / "case.yaml"
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    raw["model"]["file"] = f"input/{Path(raw['model']['file']).name}"
    return case_path, raw


def _write(case_path: Path, raw: dict) -> Path:
    case_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return case_path


def _case(raw: dict) -> CaseSpec:
    return CaseSpec.model_validate(raw)


def test_catalog_has_unique_ids_and_link_metadata() -> None:
    ids = [entry.chain_id for entry in CHAIN_CATALOG]
    assert len(ids) == len(set(ids))
    for entry in CHAIN_CATALOG:
        data = entry.to_dict()
        assert data["steps"] and data["link_type"] in {
            LINK_SINGLE,
            LINK_RESULT_COUPLED,
            LINK_SHARED_MODEL,
        }
        assert data["status"] in {"supported", "implemented_unverified", "planned"}
        if entry.link_type == LINK_RESULT_COUPLED:
            assert entry.edges
        if entry.link_type == LINK_SINGLE:
            assert len(entry.steps) == 1 and not entry.edges
    # planned thermal-stress entries remain in catalog with feasible status
    planned = CHAIN_BY_ID["transient_thermal_static_structural"]
    assert planned.status == "planned"
    assert planned.feasibility == FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED
    assert planned.implemented is False
    # removed example must not exist
    assert "static_modal_transient_topology" not in CHAIN_BY_ID


def test_shared_model_spec_and_feasibility() -> None:
    spec = shared_model_spec()
    assert spec["link_type"] == LINK_SHARED_MODEL
    assert spec["result_transfer"] == "none"
    assert set(SHARED_MODEL_ALLOWED_KINDS) == {
        "static_structural",
        "steady_thermal",
        "transient_thermal",
        "modal",
    }
    ok = classify_shared_model_kinds(["static_structural", "steady_thermal"])
    assert ok["feasibility"] == FEASIBILITY_SUPPORTED
    assert ok["link_type"] == LINK_SHARED_MODEL
    assert ok["status"] == "supported"
    dup = classify_shared_model_kinds(["static_structural", "static_structural"])
    assert dup["feasibility"] == FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED
    too_few = classify_shared_model_kinds(["static_structural"])
    assert too_few["feasibility"] == FEASIBILITY_INFEASIBLE
    complex_kind = classify_shared_model_kinds(["static_structural", "random_vibration"])
    assert complex_kind["feasibility"] == FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED


def test_custom_result_chain_feasibility() -> None:
    known = classify_result_chain_kinds(["static_structural", "modal", "random_vibration"])
    assert known["feasibility"] == FEASIBILITY_SUPPORTED
    assert known["chain_id"] == "static_modal_random_vibration"
    planned = classify_result_chain_kinds(
        ["transient_thermal", "static_structural"]
    )
    assert planned["feasibility"] == FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED
    assert planned["status"] == "planned"
    feasible_new = classify_result_chain_kinds(
        ["steady_thermal", "transient_thermal", "static_structural"]
    )
    assert feasible_new["feasibility"] == FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED
    bad = classify_result_chain_kinds(["static_structural", "topology_optimization", "modal"])
    assert bad["feasibility"] == FEASIBILITY_INFEASIBLE
    single = classify_result_chain_kinds(["steady_thermal"])
    assert single["feasibility"] == FEASIBILITY_INFEASIBLE


def test_analysis_chain_schema_validation() -> None:
    with pytest.raises(Exception):
        AnalysisChainSpec(id="static_modal", steps=["static_structural", "modal"])
    with pytest.raises(Exception):
        AnalysisChainSpec(type="shared_model", steps=["static_structural", "modal"])
    with pytest.raises(Exception):
        AnalysisChainSpec(type="shared_model", analyses=[])
    with pytest.raises(Exception):
        AnalysisChainSpec(id="BAD-ID")
    assert AnalysisChainSpec(steps=["static_structural", "modal"]).steps == [
        "static_structural",
        "modal",
    ]
    assert (
        AnalysisChainSpec(
            type="shared_model", analyses=["static_structural", "steady_thermal"]
        ).type
        == "shared_model"
    )


def test_preview_requires_chain_for_ambiguous_legacy_case(tmp_path: Path) -> None:
    case_path, raw = _copy_case(tmp_path, "prestressed_rv_case")
    raw.pop("workflow", None)
    raw.pop("analysis_chain", None)
    # random_vibration + static blocks are ambiguous without explicit chain
    _write(case_path, raw)
    preview = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert preview["next_action"] == "confirm_required"
    assert "chain_selection" in preview["required_confirmations"]
    assert preview["analysis_chain"]["selection_required"] is True
    assert any(
        item["chain_id"] == "static_modal_random_vibration"
        for item in preview["chain_options"]
    )
    assert any(item["link_type"] == LINK_SHARED_MODEL for item in preview["chain_options"])


def test_preview_explicit_chain_without_workflow_derives_steps(tmp_path: Path) -> None:
    case_path, raw = _copy_case(tmp_path, "prestressed_rv_case")
    raw.pop("workflow", None)
    raw["analysis_chain"] = "static_modal_random_vibration"
    _write(case_path, raw)
    preview = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert preview["next_action"] == "run_once"
    assert preview["blockers"] == []
    assert preview["workflow_plan"]["route"] == "static_prestressed_modal_random_vibration"
    assert preview["analysis_chain"]["chain_id"] == "static_modal_random_vibration"
    assert preview["analysis_chain"]["selection_source"] == "analysis_chain"
    assert preview["chain_audit"]["link_type"] == LINK_RESULT_COUPLED
    assert len(preview["chain_audit"]["edges"]) == 2


def test_preview_legacy_workflow_still_accepted(tmp_path: Path) -> None:
    case_path, _raw = _copy_case(tmp_path, "prestressed_rv_case")
    preview = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert preview["next_action"] == "run_once"
    assert preview["chain_gate"]["selection_source"] == "legacy_workflow"
    assert preview["chain_gate"]["selection_required"] is False


def test_preview_chain_mismatch_planned_and_unknown(tmp_path: Path) -> None:
    case_path, raw = _copy_case(tmp_path, "prestressed_rv_case")
    raw["analysis_chain"] = "static_modal"
    _write(case_path, raw)
    mismatch = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert mismatch["next_action"] == "fix_input"
    assert any("不一致" in item for item in mismatch["blockers"])

    case_path2, raw2 = _copy_case(tmp_path, "prestressed_rv_case", "chain2")
    raw2["analysis_chain"] = "transient_thermal_static_structural"
    _write(case_path2, raw2)
    planned = preview_case(case_path2, inventory_path=case_path2.parent / "observed_inventory.json")
    assert planned["next_action"] == "fix_input"
    assert planned["analysis_chain"]["status"] == "planned"
    assert any("chain_not_implemented" in item for item in planned["blockers"])

    case_path3, raw3 = _copy_case(tmp_path, "prestressed_rv_case", "chain3")
    raw3["analysis_chain"] = "not_a_registered_chain"
    _write(case_path3, raw3)
    unknown = preview_case(case_path3, inventory_path=case_path3.parent / "observed_inventory.json")
    assert unknown["next_action"] == "fix_input"
    assert any("chain_unknown" in item for item in unknown["blockers"])


def test_run_case_rejects_missing_chain_before_solver(tmp_path: Path, monkeypatch) -> None:
    case_path, raw = _copy_case(tmp_path, "prestressed_rv_case")
    raw.pop("workflow", None)
    raw.pop("analysis_chain", None)
    _write(case_path, raw)

    called = {"runner": False}

    def unexpected_runner(*args, **kwargs):
        called["runner"] = True
        raise AssertionError("solver must not start without explicit chain")

    monkeypatch.setattr(pipeline, "run_workbench_mechanical_batch", unexpected_runner)
    with pytest.raises(Exception, match="chain_selection_required"):
        run_case(
            case_path,
            run_id="nochain01",
            inventory_path=case_path.parent / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )
    assert called["runner"] is False


def test_run_case_rejects_planned_chain_before_solver(tmp_path: Path, monkeypatch) -> None:
    case_path, raw = _copy_case(tmp_path, "prestressed_rv_case")
    raw["analysis_chain"] = "transient_thermal_static_structural"
    _write(case_path, raw)

    called = {"runner": False}

    def unexpected_runner(*args, **kwargs):
        called["runner"] = True
        raise AssertionError("solver must not start for planned chain")

    monkeypatch.setattr(pipeline, "run_workbench_mechanical_batch", unexpected_runner)
    with pytest.raises(Exception, match="chain_not_implemented"):
        run_case(
            case_path,
            run_id="planned01",
            inventory_path=case_path.parent / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )
    assert called["runner"] is False


def test_cli_chains_list_and_check(capsys) -> None:
    rc = cli.main(["chains", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert any(item["chain_id"] == "static_modal" for item in payload["chains"])
    assert payload["shared_model"]["type"] == LINK_SHARED_MODEL

    rc = cli.main(["chains", "--check", "static_structural,modal,random_vibration"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["chain_id"] == "static_modal_random_vibration"

    rc = cli.main(["chains", "--check-shared", "static_structural,steady_thermal"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["link_type"] == LINK_SHARED_MODEL

    rc = cli.main(["chains", "--check", "static_structural,topology_optimization,modal"])
    assert rc == 2
    out = json.loads(capsys.readouterr().out)
    assert out["feasibility"] == FEASIBILITY_INFEASIBLE


def test_shared_model_unknown_duplicate_is_infeasible() -> None:
    result = classify_shared_model_kinds(["not_a_kind", "not_a_kind"])
    assert result["feasibility"] == FEASIBILITY_INFEASIBLE
    assert result["status"] == "infeasible"


def test_shared_model_and_transient_required_inputs_include_thermal() -> None:
    assert "thermal" in CHAIN_BY_ID["transient_thermal"].required_inputs
    transient_info = next(
        item for item in shared_model_spec()["allowed_analyses"] if item["kind"] == "transient_thermal"
    )
    assert "thermal" in transient_info["required_inputs"]


def test_preview_legacy_workflow_warns_legacy_compat(tmp_path: Path) -> None:
    case_path, _raw = _copy_case(tmp_path, "prestressed_rv_case")
    preview = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert any("legacy_chain_compat" in item for item in preview["chain_gate"]["warnings"])


def test_run_case_rejects_explicit_chain_workflow_mismatch(tmp_path: Path, monkeypatch) -> None:
    case_path, raw = _copy_case(tmp_path, "prestressed_rv_case")
    raw["analysis_chain"] = "modal_harmonic_response"
    _write(case_path, raw)
    called = {"runner": False}

    def unexpected_runner(*args, **kwargs):
        called["runner"] = True
        raise AssertionError("solver must not start for chain/workflow mismatch")

    monkeypatch.setattr(pipeline, "run_workbench_mechanical_batch", unexpected_runner)
    with pytest.raises(Exception, match="不一致"):
        run_case(
            case_path,
            run_id="mismatch01",
            inventory_path=case_path.parent / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )
    assert called["runner"] is False


def test_preview_explicit_thermal_chain_allows_model_default_material(tmp_path: Path) -> None:
    case_path, raw = _copy_case(tmp_path, "thermal_case")
    raw["analysis_chain"] = "steady_thermal"
    raw["materials"][0].pop("properties", None)
    raw["materials"][0]["grade"] = "UNKNOWN-GRADE"
    _write(case_path, raw)
    preview = preview_case(
        case_path,
        inventory_path=case_path.parent / "observed_inventory.json",
        allow_model_default_material=True,
    )
    assert preview["next_action"] == "run_once"
    assert preview["analysis_chain"]["chain_id"] == "steady_thermal"


def test_explicit_mesh_use_adaptive_sizing_true_rejected_before_solver(tmp_path: Path) -> None:
    from cae_auto.pipeline import _resolve_mesh_options

    case_path, raw = _copy_case(tmp_path, "cantilever_static")
    raw["mesh"] = {
        "decision": "explicit",
        "global_size_mm": 2.0,
        "use_adaptive_sizing": True,
    }
    _write(case_path, raw)
    case = _case(raw)
    with pytest.raises(ValueError, match="use_adaptive_sizing"):
        _resolve_mesh_options(case, element_size_mm=2.0)


def test_cli_chains_rejects_check_and_check_shared_together(capsys) -> None:
    rc = cli.main(
        [
            "chains",
            "--check",
            "static_structural,modal",
            "--check-shared",
            "static_structural,steady_thermal",
        ]
    )
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["status"] == "rejected"
    assert "--check-shared" in out["error"]


def test_gate_preserves_legacy_warning_with_unverified_status() -> None:
    from dataclasses import replace

    from cae_auto.planning.chain_catalog import CHAIN_BY_ID
    from cae_auto.planning.chain_gate import _gate_from_entry

    entry = replace(CHAIN_BY_ID["static_structural"], implemented=True, verified=False)
    gate = _gate_from_entry(entry, selection_source="legacy_static", options=())
    assert any("legacy_chain_compat" in item for item in gate.warnings)
    assert any("chain_unverified" in item for item in gate.warnings)
