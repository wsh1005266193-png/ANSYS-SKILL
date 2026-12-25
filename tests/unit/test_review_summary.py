"""A3 four-column review summary, 4x separation, mesh reference and adoption."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from cae_auto import cli
from cae_auto.review import (
    build_review_summary,
    record_adoption,
    render_review_markdown,
    validate_adoption,
    write_review_summary,
)

ROUTE = "static_prestressed_modal_random_vibration"


def _r01_payloads() -> tuple[dict, dict]:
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
    }
    after = {
        "readback_status": "OK",
        "static_result_TotalDeformation_maximum": "0.0016814607311847766 [mm]",
        "static_result_EquivalentStress_maximum": "0.46232470256924296 [MPa]",
        "static_result_ForceReaction_total": "2.3668771084713551 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "0.049341101199388504 [mm]",
        "spectrum_result_EquivalentStressPSD_maximum": "12.293149471282959 [MPa]",
    }
    return raw, after


def _make_r01_run(tmp_path: Path, *, case_extra: dict | None = None) -> Path:
    run_dir = tmp_path / "r01"
    (run_dir / "input").mkdir(parents=True)
    raw, after = _r01_payloads()
    (run_dir / "results.json").write_text(json.dumps(raw), encoding="utf-8")
    (run_dir / "results_after_update.json").write_text(json.dumps(after), encoding="utf-8")
    outcome = {
        "case_id": "dz097",
        "run_id": "r01",
        "analysis": ROUTE,
        "status": "succeeded",
        "transport_ok": True,
        "manifest_verified": True,
        "duration_s": 331.6,
        "metrics": {
            "static_total_deformation_max_m": 1.6814607311847766e-06,
            "static_equivalent_stress_max_Pa": 462324.702569243,
            "static_reaction_total_N": 2.366877108471355,
            "random_1sigma_directional_deformation_m": 4.9341101199388503e-05,
            "random_1sigma_equivalent_stress_Pa": 12293149.471282959,
            "scaled_4x_directional_deformation_m": 9.868220239877701e-05,
            "scaled_4x_equivalent_stress_Pa": 24586298.942565918,
            "modal_frequencies_hz": [
                471.0304643012,
                721.5575375724,
                876.8342836768,
                954.1230170356,
                1281.308732646,
                1377.23949119,
            ],
            "mesh_nodes": 388163,
            "mesh_elements": 189233,
            "mesh_min_element_quality": 0.10920150943330659,
            "mesh_avg_element_quality": 0.8123021625978115,
            "mesh_max_skewness": 0.9881146961548762,
            "mesh_max_aspect_ratio": 22.978,
            "mesh_max_jacobian_ratio": 36.297000000000004,
        },
        "assumptions": ["units: StandardNMM"],
        "warnings": [],
        "error": None,
        "timing": {"total_duration_s": 331.6},
    }
    (run_dir / "pipeline_result.json").write_text(json.dumps(outcome), encoding="utf-8")
    resolution = {
        "route": ROUTE,
        "unit_system": {"after": "StandardNMM"},
        "timing": {"total_duration_s": 331.6},
    }
    (run_dir / "pipeline_resolution.json").write_text(
        json.dumps(resolution), encoding="utf-8"
    )
    mesh_extra = {
        "mesh_stats": {"nodes": 388163, "elements": 189233},
        "quality": {
            "ElementQuality": {
                "minimum": "0.10920150943330659",
                "average": "0.81230216259781152",
                "maximum": "0.99994747829156361",
            },
            "Skewness": {
                "minimum": "0.01",
                "maximum": "0.9881146961548762",
            },
            "AspectRatio": {
                "minimum": "1.0074",
                "maximum": "22.978",
            },
            "JacobianRatio": {
                "minimum": "1",
                "maximum": "36.297000000000004",
            },
        },
    }
    (run_dir / "mesh_extra.json").write_text(json.dumps(mesh_extra), encoding="utf-8")
    case_snapshot = {
        "case_id": "dz097",
        "random_vibration": {
            "direction": "Z",
            "psd": [
                {"frequency_Hz": 20.0, "psd_g2_Hz": 0.002326},
                {"frequency_Hz": 2000.0, "psd_g2_Hz": 0.01},
            ],
        },
    }
    if case_extra:
        case_snapshot.update(case_extra)
    (run_dir / "input" / "case_snapshot.yaml").write_text(
        yaml.safe_dump(case_snapshot, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return run_dir


def test_r01_four_column_summary_and_mesh_reference(tmp_path: Path) -> None:
    run_dir = _make_r01_run(tmp_path)
    summary = build_review_summary(run_dir)
    assert set(("schema_version", "solver_execution", "mesh_quality", "numerical_checks", "adoption")) <= set(summary)
    execution = summary["solver_execution"]
    assert execution["status"] == "succeeded"
    assert "scaled_4x_equivalent_stress_Pa" in execution["all_metrics"]
    assert "scaled_4x_equivalent_stress_Pa" not in execution["metrics_1x"]
    assert "static_equivalent_stress_max_Pa" in execution["metrics_1x"]

    mesh = summary["mesh_quality"]
    assert mesh["status"] == "not_enabled"
    assert mesh["advisory_only"] is True
    reference = mesh["reference_comparison"]
    assert reference["failed_count"] == 4
    assert set(reference["failed_names"]) == {
        "min_element_quality",
        "max_skewness",
        "max_aspect_ratio",
        "max_jacobian_ratio",
    }
    checks = {item["name"]: item for item in reference["checks"]}
    assert checks["min_average_element_quality"]["passed"] is True
    assert checks["min_element_quality"]["passed"] is False

    numerical = summary["numerical_checks"]
    assert numerical["readback_consistency"]["ok"] is True
    assert numerical["readback_consistency"]["status"] == "compared"
    assert numerical["readback_consistency"]["compared_count"] == 5
    linearity = numerical["linearity_4x"]
    assert linearity["status"] == "ok"
    assert linearity["baseline_group"] == "1x"
    assert linearity["scaled_group"] == "4x"
    assert linearity["observed_ratios"]["equivalent_stress"] == pytest.approx(2.0)
    assert numerical["convergence"]["linked"] is False
    coverage = numerical["modal_coverage"]
    assert coverage["sufficient"] is False
    assert coverage["highest_extracted_hz"] == pytest.approx(1377.23949119)
    assert coverage["required_hz"] == pytest.approx(3000.0)
    assert "modal_coverage_insufficient" in summary["unresolved_flags"]

    markdown = render_review_markdown(summary)
    for heading in (
        "## 1. solver_execution",
        "## 2. mesh_quality",
        "## 3. numerical_checks",
        "## 4. adoption",
    ):
        assert heading in markdown
    assert "4× 缩放值不混入本表" in markdown


def test_mesh_quality_gate_pass_and_fail_when_enabled(tmp_path: Path) -> None:
    run_dir = _make_r01_run(
        tmp_path / "pass",
        case_extra={
            "mesh": {
                "decision": "explicit",
                "gate_mode": "strict",
                "quality_gates": {
                    "min_element_quality": 0.1,
                    "min_average_element_quality": 0.7,
                    "max_skewness": 1.0,
                    "max_aspect_ratio": 25.0,
                    "max_jacobian_ratio": 40.0,
                },
            }
        },
    )
    outcome = json.loads((run_dir / "pipeline_result.json").read_text(encoding="utf-8"))
    outcome["metrics"]["mesh_quality_gates_passed"] = True
    (run_dir / "pipeline_result.json").write_text(json.dumps(outcome), encoding="utf-8")
    summary = build_review_summary(run_dir)
    assert summary["mesh_quality"]["status"] == "pass"
    assert summary["mesh_quality"]["enabled"] is True
    assert summary["mesh_quality"]["advisory_only"] is False
    assert "mesh_quality_gate_failed" not in summary["unresolved_flags"]

    outcome["metrics"]["mesh_quality_gates_passed"] = False
    (run_dir / "pipeline_result.json").write_text(json.dumps(outcome), encoding="utf-8")
    failed = build_review_summary(run_dir)
    assert failed["mesh_quality"]["status"] == "fail"
    assert "mesh_quality_gate_failed" in failed["unresolved_flags"]


def test_validate_adoption_rejects_unresolved_without_scope_or_engineering_claim() -> None:
    base = {
        "decision": "accepted_with_limitations",
        "reason": "L3 selected; static peak above 5% accepted",
        "scope": "Static peak at hole edge only",
        "operator": "tester",
    }
    assert validate_adoption(base, unresolved_flags=["modal_coverage_insufficient"]) == []
    errors = validate_adoption(
        {**base, "decision": "accepted_for_engineering"},
        unresolved_flags=["modal_coverage_insufficient"],
    )
    assert any("accepted_for_engineering" in item for item in errors)
    errors = validate_adoption(
        {**base, "scope": "  "}, unresolved_flags=["modal_coverage_insufficient"]
    )
    assert any("scope" in item for item in errors)
    assert any(
        "decision" in item
        for item in validate_adoption({**base, "decision": "maybe"}, unresolved_flags=[])
    )


def test_record_adoption_validates_writes_and_preserves_existing_files(
    tmp_path: Path,
) -> None:
    run_dir = _make_r01_run(tmp_path)
    results_path = run_dir / "results.json"
    manifest_path = run_dir / "run_manifest.json"
    manifest_path.write_text('{"immutable": true}\n', encoding="utf-8")
    before = {
        results_path: hashlib.sha256(results_path.read_bytes()).hexdigest(),
        manifest_path: hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
    }
    with pytest.raises(ValueError, match="accepted_for_engineering"):
        record_adoption(
            run_dir,
            decision="accepted_for_engineering",
            reason="try full acceptance",
            scope=None,
            operator="tester",
        )
    assert not (run_dir / "adoption.json").exists()

    payload = record_adoption(
        run_dir,
        decision="accepted_with_limitations",
        reason="L3 selected; modal coverage 6 modes < 3000 Hz",
        scope="Static peak at R1.7 hole edge; modal coverage limitation recorded",
        operator="tester",
        reviewer="reviewer-a",
    )
    assert payload["status"] == "recorded"
    adoption = json.loads((run_dir / "adoption.json").read_text(encoding="utf-8"))
    assert adoption["decision"] == "accepted_with_limitations"
    assert adoption["operator"] == "tester"
    assert "modal_coverage_insufficient" in adoption["unresolved_flags"]
    assert (run_dir / "review_summary.json").is_file()
    assert (run_dir / "review_summary.md").is_file()
    summary = json.loads((run_dir / "review_summary.json").read_text(encoding="utf-8"))
    assert summary["adoption"]["decision"] == "accepted_with_limitations"
    for path, digest in before.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


@pytest.mark.parametrize(
    ("stored", "expected_status"),
    [
        (
            {"ok": None, "compared_count": 0, "readback_only_count": 0, "mismatches": []},
            "not_available",
        ),
        (
            {"ok": True, "compared_count": 0, "readback_only_count": 2, "mismatches": []},
            "readback_only",
        ),
        (
            {
                "ok": False,
                "compared_count": 1,
                "readback_only_count": 0,
                "mismatches": [{"metric": "max_total_deformation"}],
            },
            "mismatch",
        ),
        (
            {"ok": False, "compared_count": 0, "readback_only_count": 0, "mismatches": []},
            "not_available",
        ),
    ],
)
def test_review_readback_status_is_normalized_for_consumers(
    tmp_path: Path, stored: dict, expected_status: str
) -> None:
    run_dir = _make_r01_run(tmp_path)
    outcome = json.loads((run_dir / "pipeline_result.json").read_text(encoding="utf-8"))
    outcome["verification"] = {
        "numerical_checks": {"readback_consistency": stored}
    }
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome), encoding="utf-8"
    )
    summary = build_review_summary(run_dir)
    readback = summary["numerical_checks"]["readback_consistency"]
    assert readback["status"] == expected_status
    assert readback["ok"] == stored["ok"]
    markdown = render_review_markdown(summary)
    assert "### readback_consistency" in markdown


def _with_run_identity(
    run_dir: Path, *, case_id: str, run_id: str, model_sha256: str
) -> None:
    outcome = json.loads((run_dir / "pipeline_result.json").read_text(encoding="utf-8"))
    outcome["case_id"] = case_id
    outcome["run_id"] = run_id
    outcome["input_hashes"] = {"model_sha256": model_sha256}
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome), encoding="utf-8"
    )


def _linked_convergence(
    *, case_id: str, run_id: str, model_sha256: str, converged: bool = True
) -> dict:
    return {
        "schema_version": "1.0",
        "status": "succeeded",
        "completion": "complete",
        "completed_levels": [1, 2, 3],
        "case_id": case_id,
        "run_id": run_id,
        "model_sha256": model_sha256,
        "sizes_mm": [2.8, 2.0, 1.4],
        "tolerance": 0.05,
        "finest_pair": "L2-L3",
        "finest_pair_max_relative_change": 0.01,
        "converged": converged,
        "decision_mode": "legacy",
        "gci_grade": "pass",
        "gci_converged": True,
        "runs": [],
        "error": None,
    }


def test_linked_convergence_matches_current_run_evidence(tmp_path: Path) -> None:
    run_dir = _make_r01_run(tmp_path)
    model_sha = "a" * 64
    _with_run_identity(
        run_dir, case_id="dz097", run_id="convA_L1", model_sha256=model_sha
    )
    good = _linked_convergence(
        case_id="dz097", run_id="convA", model_sha256=model_sha
    )
    summary = build_review_summary(run_dir, convergence_result=good)
    convergence = summary["numerical_checks"]["convergence"]
    assert convergence["linked"] is True
    assert convergence["linkage_verified"] is True
    assert convergence["linkage_issues"] == []
    assert convergence["converged"] is True
    assert "convergence_linkage_mismatch" not in summary["unresolved_flags"]


def test_linked_convergence_mismatch_fails_closed(tmp_path: Path) -> None:
    run_dir = _make_r01_run(tmp_path)
    _with_run_identity(
        run_dir, case_id="dz097", run_id="convA_L1", model_sha256="a" * 64
    )
    bad = _linked_convergence(
        case_id="other_case", run_id="otherConv", model_sha256="b" * 64
    )
    summary = build_review_summary(run_dir, convergence_result=bad)
    convergence = summary["numerical_checks"]["convergence"]
    assert convergence["linked"] is False
    assert convergence["status"] == "linkage_mismatch"
    assert convergence["linkage_verified"] is False
    assert convergence["converged"] is None
    issues = convergence["linkage_issues"]
    assert any(item.startswith("case_id_mismatch") for item in issues)
    assert any(item.startswith("run_id_mismatch") for item in issues)
    assert "model_sha256_mismatch" in issues
    assert "convergence_linkage_mismatch" in summary["unresolved_flags"]
    assert "convergence_incomplete" not in summary["unresolved_flags"]

    linked_path = tmp_path / "other_convergence.json"
    linked_path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="convergence_linkage_mismatch"):
        record_adoption(
            run_dir,
            decision="accepted_for_engineering",
            reason="use linked convergence",
            scope=None,
            operator="tester",
            linked_convergence=str(linked_path),
        )


def test_local_convergence_result_in_own_directory_is_self_verified(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "convSelf"
    run_dir.mkdir()
    result = {
        "status": "succeeded",
        "completion": "complete",
        "case_id": "dz097",
        "run_id": "convSelf",
        "run_dir": str(run_dir),
        "model_sha256": "a" * 64,
        "converged": True,
        "sizes_mm": [2.8, 2.0, 1.4],
        "tolerance": 0.05,
    }
    (run_dir / "convergence_result.json").write_text(
        json.dumps(result), encoding="utf-8"
    )
    summary = build_review_summary(run_dir)
    convergence = summary["numerical_checks"]["convergence"]
    assert convergence["linked"] is True
    assert convergence["linkage_verified"] is True
    assert convergence["linkage_issues"] == []
    assert "convergence_linkage_mismatch" not in summary["unresolved_flags"]


def test_mesh_quality_stored_gate_requires_actual_bool_true(tmp_path: Path) -> None:
    run_dir = _make_r01_run(
        tmp_path,
        case_extra={
            "mesh": {
                "decision": "explicit",
                "gate_mode": "strict",
                "quality_gates": {
                    "min_element_quality": 0.1,
                    "min_average_element_quality": 0.7,
                    "max_skewness": 1.0,
                    "max_aspect_ratio": 25.0,
                    "max_jacobian_ratio": 40.0,
                },
            }
        },
    )
    outcome = json.loads((run_dir / "pipeline_result.json").read_text(encoding="utf-8"))
    outcome["metrics"]["mesh_quality_gates_passed"] = "true"
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome), encoding="utf-8"
    )
    summary = build_review_summary(run_dir)
    assert summary["mesh_quality"]["status"] == "fail"
    assert "mesh_quality_gate_failed" in summary["unresolved_flags"]

    outcome["metrics"]["mesh_quality_gates_passed"] = True
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome), encoding="utf-8"
    )
    (run_dir / "mesh_extra.json").write_text(
        json.dumps({"mesh_stats": {"nodes": 1, "elements": 1}}), encoding="utf-8"
    )
    missing_quality = build_review_summary(run_dir)
    assert missing_quality["mesh_quality"]["status"] == "fail"
    assert "mesh_quality_gate_failed" in missing_quality["unresolved_flags"]


def test_cli_review_run_and_record_adoption(tmp_path: Path, capsys) -> None:
    run_dir = _make_r01_run(tmp_path)
    rc = cli.main(["review-run", str(run_dir)])
    output = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert output["status"] == "written"
    assert Path(output["review_summary_md"]).is_file()

    rc_bad = cli.main(
        [
            "record-adoption",
            str(run_dir),
            "--decision",
            "accepted_for_engineering",
            "--reason",
            "no limitations",
            "--operator",
            "tester",
        ]
    )
    rejected = json.loads(capsys.readouterr().out)
    assert rc_bad == 2
    assert rejected["status"] == "rejected"

    rc_ok = cli.main(
        [
            "record-adoption",
            str(run_dir),
            "--decision",
            "accepted_with_limitations",
            "--reason",
            "modal coverage limitation accepted",
            "--scope",
            "Modal coverage 6 modes; local R1.7 refinement planned",
            "--operator",
            "tester",
        ]
    )
    recorded = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert recorded["status"] == "recorded"
    assert (run_dir / "adoption.json").is_file()
