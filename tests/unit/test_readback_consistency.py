"""D2 readback consistency tests: SI normalization, 99 MPa fail-closed, 1x/4x groups."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

import cae_auto.pipeline as pipeline_module
from cae_auto import cli
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult
from cae_auto.pipeline import ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION, run_case
from cae_auto.verification import compare_initial_and_readback

BENCH = Path(__file__).resolve().parents[2] / "cases" / "_benchmarks"
CHAIN_DIR = BENCH / "prestressed_rv_case"


def _dz097_r01_payloads() -> tuple[dict, dict]:
    """Real DZ097 r01 values needed for the D2 regression."""

    raw = {
        "setup_complete": "1",
        "final_static_state": "Solved",
        "final_static_solution_state": "Solved",
        "final_modal_state": "Solved",
        "final_modal_solution_state": "Solved",
        "final_rv_state": "Solved",
        "final_rv_solution_state": "Solved",
        "static_total_deformation_maximum": "0.0016814607311847766 [mm]",
        "static_equivalent_stress_maximum": "0.46232470256924296 [MPa]",
        "static_reaction_total": "2.3668771084713551 [N]",
        "baseline_rv_directional_deformation_maximum": "0.049341101199388504 [mm]",
        "baseline_rv_equivalent_stress_maximum": "12.293149471282959 [MPa]",
        "scaled_rv_directional_deformation_maximum": "0.098682202398777008 [mm]",
        "scaled_rv_equivalent_stress_maximum": "24.586298942565918 [MPa]",
        "baseline_psd_level_scale": "1.0",
        "scaled_psd_level_scale": "4.0",
        "linearity_scale_factor": "4.0",
        "material_mode": "imported_engineering_data_matml_per_body",
    }
    after = {
        "readback_status": "OK",
        "static_analysis_state": "Solved",
        "static_solution_state": "Solved",
        "modal_analysis_state": "Solved",
        "modal_solution_state": "Solved",
        "rv_analysis_state": "Solved",
        "rv_solution_state": "Solved",
        "static_result_TotalDeformation_maximum": "0.0016814607311847766 [mm]",
        "static_result_EquivalentStress_maximum": "0.46232470256924296 [MPa]",
        "static_result_ForceReaction_total": "2.3668771084713551 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "0.049341101199388504 [mm]",
        "spectrum_result_EquivalentStressPSD_maximum": "12.293149471282959 [MPa]",
    }
    return raw, after


def test_real_r01_readback_matches_and_keeps_1x_4x_separate() -> None:
    raw, after = _dz097_r01_payloads()
    result = compare_initial_and_readback(
        raw, after, route=ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    )
    assert result.ok is True
    assert result.compared_count == 5
    assert result.mismatches == ()
    assert result.unverified == ()
    assert result.metrics["static_equivalent_stress_max_Pa"]["initial_value_si"] == pytest.approx(
        462324.70256924296
    )
    linearity = result.linearity_4x
    assert linearity["status"] == "ok"
    assert linearity["baseline_group"] == "1x"
    assert linearity["scaled_group"] == "4x"
    assert linearity["expected_amplitude_ratio"] == pytest.approx(2.0)
    assert linearity["observed_ratios"]["directional_deformation"] == pytest.approx(2.0)
    assert linearity["observed_ratios"]["equivalent_stress"] == pytest.approx(2.0)
    assert linearity["ratio_ok"] is True
    # 4x values stay out of the formal (1x) comparison metrics.
    assert "scaled_rv_equivalent_stress_maximum" not in result.metrics


def test_99mpa_readback_mismatch_fails_and_keeps_both_raw_values() -> None:
    raw, after = _dz097_r01_payloads()
    after["static_result_EquivalentStress_maximum"] = "99 [MPa]"
    result = compare_initial_and_readback(
        raw, after, route=ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    )
    assert result.ok is False
    assert len(result.mismatches) == 1
    mismatch = result.mismatches[0]
    assert mismatch["metric"] == "static_equivalent_stress_max_Pa"
    assert mismatch["initial_raw"] == "0.46232470256924296 [MPa]"
    assert mismatch["readback_raw"] == "99 [MPa]"
    assert mismatch["initial_value_si"] == pytest.approx(462324.70256924296)
    assert mismatch["readback_value_si"] == pytest.approx(99e6)
    assert mismatch["rel_diff"] > 0.99
    assert mismatch["match"] is False


def test_static_legacy_payload_solution_results_and_unit_normalization() -> None:
    raw = {
        "max_total_deformation": "1.6814607311847766 [mm]",
        "max_equivalent_stress": "0.46232470256924296 [MPa]",
        "reaction_total": "2.3668771084713551 [N]",
    }
    after = {
        "readback_status": "OK",
        "solution_results": [
            {
                "kind": "TotalDeformation",
                "maximum": "0.0016814607311847766 [m]",
                "state": "Solved",
            },
            {
                "kind": "EquivalentStress",
                "maximum": "462324.70256924296 [Pa]",
                "state": "Solved",
            },
            {
                "kind": "ForceReaction",
                "state": "Solved",
                "x_axis": "0 [N]",
                "y_axis": "0 [N]",
                "z_axis": "2.3668771084713551 [N]",
            },
        ],
    }
    result = compare_initial_and_readback(raw, after, route="static_multimaterial")
    assert result.ok is True
    assert result.compared_count == 3
    assert result.metrics["reaction_total_N"]["readback_value_si"] == pytest.approx(
        2.3668771084713551
    )

    after["solution_results"][1]["maximum"] = "0.4623 [kPa]"
    bad = compare_initial_and_readback(raw, after, route="static_multimaterial")
    assert bad.ok is False
    assert [item["metric"] for item in bad.mismatches] == ["max_equivalent_stress_Pa"]


def test_group_unverified_when_scale_keys_missing() -> None:
    raw, after = _dz097_r01_payloads()
    raw.pop("baseline_psd_level_scale")
    raw.pop("scaled_psd_level_scale")
    raw.pop("linearity_scale_factor")
    result = compare_initial_and_readback(
        raw, after, route=ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    )
    assert result.ok is True
    assert result.linearity_4x["status"] == "group_unverified"
    assert result.linearity_4x["ratio_ok"] is None


def _fake_runner_factory(raw: dict, after: dict):
    def fake_runner(run_dir, **kwargs):
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        input_dir = run_dir / "input"
        input_dir.mkdir(exist_ok=True)
        shutil.copy2(kwargs["geometry_file"], input_dir / "model.stp")
        (run_dir / "results.json").write_text(json.dumps(raw), encoding="utf-8")
        (run_dir / "results_after_update.json").write_text(
            json.dumps(after), encoding="utf-8"
        )
        (run_dir / "DONE").write_text("ok", encoding="utf-8")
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
            failed_marker=False,
            journal_log="",
            stdout_path="",
            stderr_path="",
        )

    return fake_runner


def test_run_case_fails_on_mismatch_and_allow_flag_downgrades_to_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw, after = _dz097_r01_payloads()
    after["static_result_EquivalentStress_maximum"] = "99 [MPa]"
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="rb99fail01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert outcome.transport_ok is False
    assert outcome.manifest_verified is True
    assert (outcome.error or "").startswith("readback_consistency_mismatch")
    assert "99 [MPa]" in (outcome.error or "")
    assert outcome.metrics == {}
    comparison = outcome.verification["numerical_checks"]["readback_consistency"]
    assert comparison["ok"] is False
    assert comparison["mismatches"][0]["initial_value_si"] == pytest.approx(
        462324.70256924296
    )
    assert comparison["mismatches"][0]["readback_value_si"] == pytest.approx(99e6)
    resolution = json.loads(
        (Path(outcome.run_dir) / "pipeline_resolution.json").read_text(encoding="utf-8")
    )
    assert resolution["verification"]["numerical_checks"]["readback_consistency"]["ok"] is False

    allowed = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="rb99allow01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
        allow_readback_mismatch=True,
    )
    assert allowed.status == "succeeded"
    assert allowed.transport_ok is True
    assert allowed.manifest_verified is True
    assert allowed.metrics["static_equivalent_stress_max_Pa"] == pytest.approx(
        462324.70256924296
    )
    assert any("readback_consistency_mismatch_allowed" in item for item in allowed.warnings)
    assert any("allow-readback-mismatch" in item for item in allowed.assumptions)
    comparison_allowed = allowed.verification["numerical_checks"]["readback_consistency"]
    assert comparison_allowed["allowed_readback_mismatch"] is True
    assert comparison_allowed["ok"] is False


def test_cli_passes_readback_flags_to_run_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    captured: dict = {}

    def fake_run_case(case_yaml, **kwargs):
        captured.update(kwargs)
        return pipeline_module.PipelineOutcome(
            case_id="prestressed_rv_case",
            run_id=kwargs["run_id"],
            analysis=ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
            status="succeeded",
            run_dir=str(tmp_path),
            manifest_path=None,
            manifest_verified=True,
            transport_ok=True,
            duration_s=0.1,
            metrics={},
            input_hashes={},
        )

    monkeypatch.setattr(cli, "run_case", fake_run_case)
    rc = cli.main(
        [
            "run-case",
            str(CHAIN_DIR / "case.yaml"),
            "--run-id",
            "rbcli01",
            "--inventory",
            str(CHAIN_DIR / "observed_inventory.json"),
            "--run-root",
            str(tmp_path / "runs"),
            "--readback-rel-tol",
            "2e-3",
            "--allow-readback-mismatch",
        ]
    )
    assert rc == 0
    assert captured["readback_rel_tol"] == pytest.approx(2e-3)
    assert captured["allow_readback_mismatch"] is True
    capsys.readouterr()


def test_readback_without_shared_metrics_is_unverified_and_fails() -> None:
    raw, after = _dz097_r01_payloads()
    only_states = {
        key: value
        for key, value in after.items()
        if key == "readback_status" or key.endswith(("_analysis_state", "_solution_state"))
    }
    result = compare_initial_and_readback(
        raw, only_states, route=ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    )
    assert result.ok is False
    assert result.compared_count == 0
    assert result.mismatches == ()


def test_setup_only_initial_readback_is_partial_unverified_not_fatal() -> None:
    """耦合热-结构初始回读为 setup-only 时：后处理指标有效但没有可比初值，
    应为 partial_unverified（允许求解成功+有限采用），不得伪称 complete_verified，
    也不得按 unavailable 直接判 solve 失败。"""
    raw = {"readback_status": "OK", "setup_complete": True}
    after = {
        "readback_status": "OK",
        "thermal_result_TemperatureResult_maximum": "80 [C]",
        "thermal_result_TemperatureResult_minimum": "20 [C]",
        "structural_result_DirectionalDeformation_maximum": "0.1 [mm]",
        "structural_result_EquivalentStress_maximum": "50 [MPa]",
    }
    result = compare_initial_and_readback(
        raw, after, route="thermal_structural_one_way"
    )
    assert result.classification() == "partial_unverified"
    assert result.ok is None
    assert result.compared_count == 0
    assert result.mismatches == ()
    assert all(
        item["status"] == "missing_initial" and item["readback_value_si"] is not None
        for item in result.unverified
    )
