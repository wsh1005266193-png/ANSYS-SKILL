"""v1.3.1 run_case-level mock tests for transient_thermal, thermal chain and shared_model."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import cae_auto.pipeline as pipeline_module
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult
from cae_auto.pipeline import run_case

BENCH = Path(__file__).resolve().parents[2] / "cases" / "_benchmarks"


def _fake_runner_factory(raw: dict, after: dict, *, failed_marker: bool = False):
    def fake_runner(run_dir, **kwargs):
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "input").mkdir(exist_ok=True)
        (run_dir / "results.json").write_text(json.dumps(raw), encoding="utf-8")
        (run_dir / "results_after_update.json").write_text(
            json.dumps(after), encoding="utf-8"
        )
        (run_dir / "DONE").write_text("ok", encoding="utf-8")
        if failed_marker:
            (run_dir / "FAILED").write_text("failed", encoding="utf-8")
        (run_dir / "journal.wbjn").write_text("# fake journal", encoding="utf-8")
        (run_dir / "unit_sync.py").write_text("# fake unit sync", encoding="utf-8")
        (run_dir / "unit_system.txt").write_text(
            "requested=StandardNMM\nbefore=StandardNMM\nafter=StandardNMM\n",
            encoding="utf-8",
        )
        (run_dir / "mech_setup.py").write_text("# fake setup", encoding="utf-8")
        (run_dir / "mech_status.txt").write_text("OK", encoding="utf-8")
        return WorkbenchBatchResult(
            returncode=0,
            timed_out=False,
            duration_s=0.1,
            round_dir=str(run_dir),
            done=True,
            failed_marker=failed_marker,
            journal_log="",
            stdout_path="",
            stderr_path="",
        )

    return fake_runner


def _shared_payloads() -> tuple[dict, dict]:
    raw = {
        "setup_complete": "1",
        "kinds": ["static_structural", "steady_thermal"],
        "static_total_deformation_maximum": "0.1 [mm]",
        "static_equivalent_stress_maximum": "1 [MPa]",
        "static_reaction_total": "2 [N]",
        "static_analysis_state": "Solved",
        "static_solution_state": "Solved",
        "steady_temperature_maximum": "50 [C]",
        "steady_temperature_minimum": "25 [C]",
        "steady_temperature_average": "40 [C]",
        "steady_analysis_state": "Solved",
        "steady_solution_state": "Solved",
        "result_transfer_detected": False,
        "material_mode": "modified_single_material_in_place",
    }
    after = {
        "readback_status": "OK",
        "analysis_kinds": ["static_structural", "steady_thermal"],
        "static_total_deformation_maximum": "0.1 [mm]",
        "static_equivalent_stress_maximum": "1 [MPa]",
        "static_reaction_total": "2 [N]",
        "static_analysis_state": "Solved",
        "static_solution_state": "Solved",
        "steady_temperature_maximum": "50 [C]",
        "steady_temperature_minimum": "25 [C]",
        "steady_temperature_average": "40 [C]",
        "steady_analysis_state": "Solved",
        "steady_solution_state": "Solved",
        "material_mode": "modified_single_material_in_place",
    }
    return raw, after


def test_run_case_shared_model_mock_success(tmp_path: Path, monkeypatch) -> None:
    raw, after = _shared_payloads()
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    case_dir = BENCH / "shared_static_steady"
    outcome = run_case(
        case_dir / "case.yaml",
        run_id="shmock01",
        inventory_path=case_dir / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    assert outcome.manifest_verified is True
    assert outcome.transport_ok is True
    assert outcome.analysis == "shared_model"
    assert outcome.metrics["static_equivalent_stress_max_Pa"] == pytest.approx(1e6)
    assert outcome.metrics["steady_temperature_avg_C"] == pytest.approx(40.0)
    assert outcome.verification["chain_gate"]["status"] == "supported"


def test_run_case_shared_model_missing_readback_key_fails(
    tmp_path: Path, monkeypatch
) -> None:
    raw, after = _shared_payloads()
    after.pop("steady_temperature_average")
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    case_dir = BENCH / "shared_static_steady"
    outcome = run_case(
        case_dir / "case.yaml",
        run_id="shmock02",
        inventory_path=case_dir / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert outcome.metrics == {}
    assert "steady_temperature_average" in (outcome.error or "")


def test_run_case_shared_model_transfer_detected_fails(
    tmp_path: Path, monkeypatch
) -> None:
    raw, after = _shared_payloads()
    raw["result_transfer_detected"] = True
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    case_dir = BENCH / "shared_static_steady"
    outcome = run_case(
        case_dir / "case.yaml",
        run_id="shmock03",
        inventory_path=case_dir / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert "result_transfer_detected" in (outcome.error or "")


def _transient_payloads() -> tuple[dict, dict]:
    raw = {
        "setup_complete": "1",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "min_temperature": "25 [C]",
        "max_temperature": "26 [C]",
        "avg_temperature": "25.5 [C]",
        "material": {"mode": "modified_single_material_in_place"},
    }
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "result_TemperatureResult_minimum": "25 [C]",
        "result_TemperatureResult_maximum": "26 [C]",
        "result_TemperatureResult_average": "25.5 [C]",
    }
    return raw, after


def test_run_case_transient_thermal_mock_success(tmp_path: Path, monkeypatch) -> None:
    raw, after = _transient_payloads()
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    case_dir = BENCH / "transient_thermal_hist"
    outcome = run_case(
        case_dir / "case.yaml",
        run_id="ttmock01",
        inventory_path=case_dir / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    assert outcome.manifest_verified is True
    assert outcome.metrics["max_temperature_C"] == pytest.approx(26.0)
    assert outcome.verification["numerical_checks"]["readback_consistency"]["ok"] is True
    assert outcome.trust_state["schema_version"] == "1.0"
    assert outcome.trust_state["numerical"] == "verified"
    result_payload = json.loads(
        (Path(outcome.run_dir) / "pipeline_result.json").read_text(encoding="utf-8")
    )
    assert result_payload["trust_state"]["execution"] == "succeeded"
    run_dir = Path(outcome.run_dir)
    snapshot_path = run_dir / "capability_snapshot.json"
    assert snapshot_path.is_file()
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert snapshot["route"] == "transient_thermal"
    assert snapshot["status"] in (
        "verified",
        "implemented_unverified",
        "planned",
        "blocked",
    )
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    ref = manifest["capability_snapshot"]
    assert ref["path"] == "capability_snapshot.json"
    assert ref["route"] == snapshot["route"]
    import hashlib

    assert ref["sha256"] == hashlib.sha256(snapshot_path.read_bytes()).hexdigest()


def test_run_case_transient_thermal_readback_mismatch_fails(
    tmp_path: Path, monkeypatch
) -> None:
    raw, after = _transient_payloads()
    after["result_TemperatureResult_maximum"] = "99 [C]"
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    case_dir = BENCH / "transient_thermal"
    outcome = run_case(
        case_dir / "case.yaml",
        run_id="ttmock02",
        inventory_path=case_dir / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert (outcome.error or "").startswith("readback_consistency_mismatch")
    assert outcome.metrics == {}


def test_run_case_steady_transient_chain_mock_readback_only(
    tmp_path: Path, monkeypatch
) -> None:
    raw = {
        "setup_complete": "1",
        "material_mode": "modified_single_material_in_place",
        "transient_thermal_time_settings": {
            "StepEndTime": "10 [sec]",
            "TimeStep": "1 [sec]",
            "InitialTimeStep_apply": "False",
            "InitialTimeStep_readback": "0.1 [sec]",
        },
    }
    after = {
        "readback_status": "OK",
        "steady_thermal_analysis_state": "Solved",
        "transient_thermal_analysis_state": "Solved",
        "steady_thermal_result_TemperatureResult_maximum": "53 [C]",
        "steady_thermal_result_TemperatureResult_minimum": "25 [C]",
        "steady_thermal_result_TemperatureResult_average": "44 [C]",
        "transient_thermal_result_TemperatureResult_maximum": "53 [C]",
        "transient_thermal_result_TemperatureResult_minimum": "25 [C]",
        "transient_thermal_result_TemperatureResult_average": "44 [C]",
        "transient_thermal_imported_initial_temperature_state": "Solved",
        "transient_thermal_initial_condition_link_present": True,
        "material": {"name": "X"},
    }
    monkeypatch.setattr(
        pipeline_module,
        "run_thermal_transient_chain",
        _fake_runner_factory(raw, after),
    )
    case_dir = BENCH / "steady_transient_thermal"
    outcome = run_case(
        case_dir / "case.yaml",
        run_id="sttmock01",
        inventory_path=case_dir / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    assert outcome.metrics["transient_temperature_max_C"] == pytest.approx(53.0)
    comparison = outcome.verification["numerical_checks"]["readback_consistency"]
    assert comparison["readback_only_count"] == 6
    # readback_only evidence is not an initial-vs-readback comparison pass.
    assert comparison["ok"] is None
    assert comparison["status"] == "partial_unverified"


def test_run_case_steady_transient_chain_mock_missing_readback_fails(
    tmp_path: Path, monkeypatch
) -> None:
    raw = {
        "setup_complete": "1",
        "material_mode": "modified_single_material_in_place",
    }
    after = {
        "readback_status": "OK",
        "steady_thermal_analysis_state": "Solved",
        "transient_thermal_analysis_state": "Solved",
        "steady_thermal_result_TemperatureResult_maximum": "53 [C]",
        "steady_thermal_result_TemperatureResult_minimum": "25 [C]",
        "steady_thermal_result_TemperatureResult_average": "44 [C]",
        "transient_thermal_result_TemperatureResult_maximum": "53 [C]",
        "transient_thermal_result_TemperatureResult_minimum": "25 [C]",
        "transient_thermal_imported_initial_temperature_state": "Solved",
        "transient_thermal_initial_condition_link_present": True,
        "material": {"name": "X"},
    }
    monkeypatch.setattr(
        pipeline_module,
        "run_thermal_transient_chain",
        _fake_runner_factory(raw, after),
    )
    case_dir = BENCH / "steady_transient_thermal"
    outcome = run_case(
        case_dir / "case.yaml",
        run_id="sttmock02",
        inventory_path=case_dir / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert outcome.metrics == {}
    assert "transient_temperature_avg_C" in (outcome.error or "") or "temperature" in (
        outcome.error or ""
    )
