"""A3 four-column review summary, 4x separation, mesh reference and adoption."""

from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path

import pytest
import yaml

from cae_auto import cli
from cae_auto import review as review_module
from cae_auto.mesh_fingerprint import mesh_settings_fingerprint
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
        "input_hashes": {
            "case_sha256": "c" * 64,
            "inventory_sha256": "d" * 64,
            "model_sha256": "a" * 64,
        },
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
    assert mesh["status"] == "unverified"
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
    assert numerical["readback_consistency"]["status"] == "complete_verified"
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
    assert "mesh_quality_failed" in failed["unresolved_flags"]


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
        standalone_confirmed=True,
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
            "unavailable",
        ),
        (
            {"ok": True, "compared_count": 0, "readback_only_count": 2, "mismatches": []},
            "partial_unverified",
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
            "unavailable",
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
    existing_hashes = outcome.get("input_hashes")
    if not isinstance(existing_hashes, dict):
        existing_hashes = {}
    outcome["input_hashes"] = {**existing_hashes, "model_sha256": model_sha256}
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
        "case_sha256": "c" * 64,
        "inventory_sha256": "d" * 64,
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
    assert "convergence_failed" not in summary["unresolved_flags"]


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
    assert "convergence_failed" in summary["unresolved_flags"]
    assert "convergence_incomplete" not in summary["unresolved_flags"]

    linked_path = tmp_path / "other_convergence.json"
    linked_path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="convergence_failed"):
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
    assert "convergence_failed" not in summary["unresolved_flags"]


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
    assert "mesh_quality_failed" in summary["unresolved_flags"]

    outcome["metrics"]["mesh_quality_gates_passed"] = True
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome), encoding="utf-8"
    )
    (run_dir / "mesh_extra.json").write_text(
        json.dumps({"mesh_stats": {"nodes": 1, "elements": 1}}), encoding="utf-8"
    )
    missing_quality = build_review_summary(run_dir)
    assert missing_quality["mesh_quality"]["status"] == "fail"
    assert "mesh_quality_failed" in missing_quality["unresolved_flags"]


def test_unresolved_flags_has_no_dead_verification_param_and_uses_stored_checks(
    tmp_path: Path,
) -> None:
    # P2-14: the unused verification parameter was removed; stored verification
    # numerical checks still feed unresolved flags through build_review_summary.
    assert "verification" not in inspect.signature(
        review_module._unresolved_flags
    ).parameters
    run_dir = _make_r01_run(tmp_path)
    outcome = json.loads((run_dir / "pipeline_result.json").read_text(encoding="utf-8"))
    outcome["verification"] = {
        "numerical_checks": {
            "readback_consistency": {
                "ok": None,
                "status": "not_available",
                "mismatches": [],
            },
            "linearity_4x": {"status": "group_unverified"},
            "modal_coverage": {"sufficient": None, "required_hz": 2000.0},
        }
    }
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome), encoding="utf-8"
    )
    summary = build_review_summary(run_dir)
    flags = summary["unresolved_flags"]
    assert "readback_unavailable" in flags
    assert "linearity_unverified" in flags
    assert "modal_coverage_unverified" in flags


@pytest.mark.parametrize("coverage_factor", [None, "abc", [], -1.0, 0.5, float("inf")])
def test_modal_coverage_invalid_coverage_factor_is_unverified_not_crash(
    tmp_path: Path, coverage_factor: object
) -> None:
    # P2-15: coverage_factor null/invalid types/out-of-range must not raise
    # TypeError; review falls back to unverified modal coverage.
    run_dir = _make_r01_run(
        tmp_path,
        case_extra={
            "random_vibration": {
                "direction": "Z",
                "coverage_factor": coverage_factor,
                "psd": [
                    {"frequency_Hz": 20.0, "psd_g2_Hz": 0.002326},
                    {"frequency_Hz": 2000.0, "psd_g2_Hz": 0.01},
                ],
            }
        },
    )
    snapshot = yaml.safe_load(
        (run_dir / "input" / "case_snapshot.yaml").read_text(encoding="utf-8")
    )
    outcome = json.loads((run_dir / "pipeline_result.json").read_text(encoding="utf-8"))
    assert (
        review_module._modal_coverage_from_snapshot(snapshot, outcome, ROUTE) is None
    )
    summary = build_review_summary(run_dir)
    coverage = summary["numerical_checks"]["modal_coverage"]
    assert coverage["sufficient"] is None
    assert coverage["severity"] == "unverified"
    markdown = render_review_markdown(summary)
    assert "### modal_coverage" in markdown


def test_modal_coverage_snapshot_coverage_factor_type_error_is_caught_directly() -> None:
    snapshot = {
        "random_vibration": {
            "coverage_factor": None,
            "psd": [{"frequency_Hz": 20.0}],
        }
    }
    outcome = {"metrics": {"modal_frequencies_hz": [10.0, 20.0]}}
    assert (
        review_module._modal_coverage_from_snapshot(snapshot, outcome, ROUTE) is None
    )


def test_read_json_size_limit_and_atomic_write_chmod_fsync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P2-16: oversized JSON is rejected; atomic write chmods temp to 0644 and
    # fsyncs the parent directory after replace.
    path = tmp_path / "payload.json"
    path.write_text('{"a": 1}', encoding="utf-8")
    monkeypatch.setattr(review_module, "_MAX_JSON_BYTES", 4)
    assert review_module._read_json(path) is None
    monkeypatch.setattr(review_module, "_MAX_JSON_BYTES", 64)
    assert review_module._read_json(path) == {"a": 1}

    chmods: list[tuple[Path, int]] = []
    original_chmod = review_module.os.chmod

    def record_chmod(target: Path, mode: int) -> None:
        chmods.append((Path(target), mode))
        original_chmod(target, mode)

    fsynced: list[Path] = []
    monkeypatch.setattr(review_module.os, "chmod", record_chmod)
    monkeypatch.setattr(
        review_module,
        "_fsync_directory",
        lambda directory: fsynced.append(Path(directory)),
    )
    target = tmp_path / "out.txt"
    review_module._atomic_write_text(target, "hello\n")
    assert target.read_text(encoding="utf-8") == "hello\n"
    assert chmods and chmods[0][1] == 0o644
    assert target.parent in fsynced


def test_transactional_write_rolls_back_on_second_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("old-a\n", encoding="utf-8")
    second.write_text("old-b\n", encoding="utf-8")

    # Patch only the b.txt replace failure while delegating others to os.replace.
    real_replace = review_module.os.replace

    def selective_replace(src: Path, dst: Path) -> None:
        if Path(dst).name == "b.txt":
            raise OSError("second replace boom")
        real_replace(src, dst)

    monkeypatch.setattr(review_module.os, "replace", selective_replace)
    with pytest.raises(OSError, match="second replace boom"):
        review_module._write_files_transactionally(
            [(first, "new-a\n"), (second, "new-b\n")]
        )
    assert first.read_text(encoding="utf-8") == "old-a\n"
    assert second.read_text(encoding="utf-8") == "old-b\n"
    assert list(tmp_path.glob("*.tmp")) == []
    assert list(tmp_path.glob(".*.tmp")) == []


def test_write_review_summary_transaction_keeps_previous_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _make_r01_run(tmp_path)
    json_path, md_path = write_review_summary(run_dir)
    before_json = json_path.read_bytes()
    before_md = md_path.read_bytes()
    real_replace = review_module.os.replace

    def fail_md_replace(src: Path, dst: Path) -> None:
        if Path(dst).name == "review_summary.md":
            raise OSError("md replace boom")
        real_replace(src, dst)

    monkeypatch.setattr(review_module.os, "replace", fail_md_replace)
    with pytest.raises(OSError, match="md replace boom"):
        write_review_summary(run_dir)
    assert json_path.read_bytes() == before_json
    assert md_path.read_bytes() == before_md
    assert list(run_dir.glob("*.tmp")) == []


def test_review_summary_materializes_allowed_readback_mismatch(tmp_path: Path) -> None:
    # P2-17: allowed_readback_mismatch is always present in the summary/markdown.
    run_dir = _make_r01_run(tmp_path / "stored")
    outcome = json.loads((run_dir / "pipeline_result.json").read_text(encoding="utf-8"))
    outcome["verification"] = {
        "numerical_checks": {
            "readback_consistency": {
                "ok": False,
                "status": "mismatch",
                "compared_count": 1,
                "mismatches": [
                    {
                        "metric": "static_equivalent_stress_max_Pa",
                        "initial_raw": "1",
                        "readback_raw": "2",
                        "rel_diff": 0.5,
                    }
                ],
                "allowed_readback_mismatch": True,
            }
        }
    }
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome), encoding="utf-8"
    )
    summary = build_review_summary(run_dir)
    assert summary["numerical_checks"]["readback_consistency"]["allowed_readback_mismatch"] is True
    markdown = render_review_markdown(summary)
    assert "allowed_readback_mismatch: `true`" in markdown

    warning_dir = _make_r01_run(tmp_path / "warning")
    warning_outcome = json.loads(
        (warning_dir / "pipeline_result.json").read_text(encoding="utf-8")
    )
    warning_outcome["warnings"] = [
        "readback_consistency_mismatch_allowed: detail"
    ]
    warning_outcome["verification"] = {
        "numerical_checks": {
            "readback_consistency": {
                "ok": False,
                "status": "mismatch",
                "compared_count": 1,
                "mismatches": [{"metric": "m", "initial_raw": "1", "readback_raw": "2", "rel_diff": 0.5}],
            }
        }
    }
    (warning_dir / "pipeline_result.json").write_text(
        json.dumps(warning_outcome), encoding="utf-8"
    )
    warning_summary = build_review_summary(warning_dir)
    assert warning_summary["numerical_checks"]["readback_consistency"]["allowed_readback_mismatch"] is True


def test_review_convergence_summary_and_markdown_include_gci_fields(
    tmp_path: Path,
) -> None:
    # P2-17: GCI summary fields are surfaced in summary and markdown.
    run_dir = _make_r01_run(tmp_path)
    model_sha = "a" * 64
    _with_run_identity(
        run_dir, case_id="dz097", run_id="convG_L1", model_sha256=model_sha
    )
    linked = _linked_convergence(
        case_id="dz097", run_id="convG", model_sha256=model_sha
    )
    linked.update(
        {
            "gci_grade": "pass",
            "gci_converged": True,
            "gci_complete": True,
            "observed_order_p": 2.0,
            "gci_fine_pct": 1.25,
            "gci_mid_pct": 2.5,
            "asymptotic_ratio": 1.0,
            "monotonic": True,
            "extrapolated_value": 102.5,
        }
    )
    summary = build_review_summary(run_dir, convergence_result=linked)
    convergence = summary["numerical_checks"]["convergence"]
    assert convergence["gci_grade"] == "pass"
    assert convergence["gci_converged"] is True
    assert convergence["observed_order_p"] == 2.0
    assert convergence["gci_fine_pct"] == 1.25
    assert convergence["gci_mid_pct"] == 2.5
    assert convergence["asymptotic_ratio"] == 1.0
    assert convergence["monotonic"] is True
    assert convergence["extrapolated_value"] == 102.5
    markdown = render_review_markdown(summary)
    for field in (
        "gci_grade",
        "gci_converged",
        "observed_order_p",
        "gci_fine_pct",
        "gci_mid_pct",
        "asymptotic_ratio",
        "monotonic",
        "extrapolated_value",
    ):
        assert f"- {field}:" in markdown


def test_record_adoption_rolls_back_on_summary_failure_and_records_study_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P2-18: summary failure must not leave adoption.json recorded; a study
    # index failure is reported instead of silently swallowed.
    run_dir = _make_r01_run(tmp_path)
    kwargs = dict(
        decision="accepted_with_limitations",
        reason="modal coverage limitation accepted",
        scope="Modal coverage limited; static stress accepted locally",
        operator="tester",
        standalone_confirmed=True,
    )

    def broken_summary(*args, **kwargs):
        raise RuntimeError("summary write boom")

    monkeypatch.setattr(review_module, "write_review_summary", broken_summary)
    with pytest.raises(RuntimeError, match="summary write boom"):
        record_adoption(run_dir, **kwargs)
    assert not (run_dir / "adoption.json").exists()

    adoption_path = run_dir / "adoption.json"
    previous_payload = {"decision": "rejected", "status": "recorded", "reason": "old"}
    adoption_path.write_text(json.dumps(previous_payload), encoding="utf-8")
    with pytest.raises(RuntimeError, match="summary write boom"):
        record_adoption(run_dir, **kwargs)
    assert json.loads(adoption_path.read_text(encoding="utf-8")) == previous_payload

    monkeypatch.undo()
    (tmp_path / "study.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "study_id": "rollback_test",
                "geometry_gate": {"decision": "skip"},
                "model": {"final": {"sha256": "a" * 64}},
                "inventory": {"sha256": "d" * 64, "model_sha256": "a" * 64},
                "case": {"sha256": "c" * 64},
            }
        ),
        encoding="utf-8",
    )
    import cae_auto.study as study_module

    monkeypatch.setattr(study_module, "load_study", lambda path: {"adoptions": []})

    def broken_save(path, data):
        raise OSError("study save boom")

    monkeypatch.setattr(study_module, "save_study", broken_save)
    result = record_adoption(run_dir, **kwargs)
    assert result["status"] == "recorded"
    assert result["study_index"]["status"] == "failed"
    assert "study save boom" in result["study_index"]["error"]
    assert adoption_path.is_file()
    assert (run_dir / "review_summary.json").is_file()


def test_mesh_quality_reference_uses_actual_profile_and_balanced_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P2-19: thermal_solid profile selects thermal defaults; balanced mode
    # evaluates native/custom checks rather than worst-element limits.
    thermal_dir = _make_r01_run(
        tmp_path / "thermal",
        case_extra={
            "mesh": {
                "decision": "explicit",
                "quality_profile": "thermal_solid",
            }
        },
    )
    thermal_summary = build_review_summary(thermal_dir)
    mesh = thermal_summary["mesh_quality"]
    assert mesh["quality_profile"] == "thermal_solid"
    reference = mesh["reference_comparison"]
    assert reference["profile"] == "thermal_solid_defaults"
    checks = {item["name"]: item for item in reference["checks"]}
    assert checks["min_element_quality"]["limit"] == pytest.approx(0.20)
    assert checks["min_average_element_quality"]["limit"] == pytest.approx(0.65)
    assert checks["max_skewness"]["limit"] == pytest.approx(0.90)

    balanced_dir = _make_r01_run(
        tmp_path / "balanced",
        case_extra={
            "mesh": {
                "decision": "explicit",
                "gate_mode": "balanced",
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
    extra_path = balanced_dir / "mesh_extra.json"
    extra = json.loads(extra_path.read_text(encoding="utf-8"))
    native_metrics = ("ElementQuality", "Skewness", "AspectRatio")
    extra["ansys_quality_stats"] = {
        name: {
            "count_failed": 0,
            "warning_count": 0,
            "warning_percentage_failed": 0.0,
        }
        for name in native_metrics
    }
    extra["custom_exceedance"] = {
        name: {
            "threshold": 0.85,
            "applied_limit": 0.85,
            "warning_percentage": 0.0,
        }
        for name in native_metrics
    }
    extra_path.write_text(json.dumps(extra), encoding="utf-8")
    outcome_path = balanced_dir / "pipeline_result.json"
    outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
    outcome["metrics"]["mesh_quality_gates_passed"] = True
    outcome_path.write_text(json.dumps(outcome), encoding="utf-8")

    balanced = build_review_summary(balanced_dir)["mesh_quality"]
    assert balanced["gate_mode"] == "balanced"
    assert balanced["status"] == "pass"
    check_names = {item["name"] for item in balanced["checks"]}
    assert "native_error_count" in check_names
    assert "native_warning_fraction" in check_names
    assert "custom_exceedance_fraction" in check_names
    assert "element_quality_min" not in check_names
    assert all(item["passed"] is True for item in balanced["checks"])

    extra.pop("ansys_quality_stats")
    extra_path.write_text(json.dumps(extra), encoding="utf-8")
    failed_summary = build_review_summary(balanced_dir)
    assert failed_summary["mesh_quality"]["status"] == "fail"
    assert "mesh_quality_failed" in failed_summary["unresolved_flags"]


def test_render_review_markdown_defends_against_non_mapping_checks_and_mismatches(
    tmp_path: Path,
) -> None:
    # P2-20: corrupted stored checks/mismatches elements must render as
    # unverified instead of raising AttributeError.
    run_dir = _make_r01_run(tmp_path)
    summary = build_review_summary(run_dir)
    summary["mesh_quality"]["checks"] = [
        "corrupt-check",
        {"name": "min_element_quality", "value": 0.5, "rule": "min", "limit": 0.3, "passed": True},
    ]
    summary["mesh_quality"]["reference_comparison"]["checks"] = ["bad-ref"]
    summary["numerical_checks"]["readback_consistency"]["mismatches"] = [
        "corrupt-mismatch",
        {"metric": "m", "initial_raw": "1", "readback_raw": "2", "rel_diff": 0.5},
    ]
    markdown = render_review_markdown(summary)
    assert "unverified（无效项已跳过）" in markdown
    assert "corrupt-check" not in markdown

    corrupted_sections = dict(summary)
    corrupted_sections["mesh_quality"] = "broken"
    corrupted_sections["numerical_checks"] = "broken"
    corrupted_sections["adoption"] = "broken"
    rendered = render_review_markdown(corrupted_sections)
    assert "## 2. mesh_quality" in rendered
    assert "## 4. adoption" in rendered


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
            "--accept-standalone",
        ]
    )
    recorded = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert recorded["status"] == "recorded"
    assert (run_dir / "adoption.json").is_file()

def test_partial_readback_missing_force_reaction_is_not_consistency_pass(
    tmp_path: Path,
) -> None:
    run_dir = _make_r01_run(tmp_path)
    after_path = run_dir / "results_after_update.json"
    after = json.loads(after_path.read_text(encoding="utf-8"))
    after.pop("static_result_ForceReaction_total")
    after_path.write_text(json.dumps(after), encoding="utf-8")

    summary = build_review_summary(run_dir)
    readback = summary["numerical_checks"]["readback_consistency"]
    assert readback["status"] == "partial_unverified"
    assert readback["classification"] == "partial_unverified"
    assert readback["ok"] is not True
    assert "static_reaction_total_N" in readback["unverified_metrics"]
    assert "readback_unverified" in summary["unresolved_flags"]
    trust = summary["trust_state"]
    assert trust["numerical"] == "partial_unverified"
    assert trust["adoption_eligibility"] == "limited"
    assert "readback_mismatch" not in trust["fatal_flags"]
    markdown = render_review_markdown(summary)
    assert "unverified_metrics" in markdown
    assert "static_reaction_total_N" in markdown
    assert "readback_only" in markdown
    assert "## 5. trust_state" in markdown


def test_default_mesh_and_explicit_without_gates_are_not_formal_evidence(
    tmp_path: Path,
) -> None:
    default_dir = _make_r01_run(tmp_path / "default")
    default_summary = build_review_summary(default_dir)
    assert default_summary["mesh_quality"]["status"] == "unverified"
    assert default_summary["trust_state"]["mesh"] == "unverified"
    assert "mesh_quality_unverified" in default_summary["unresolved_flags"]

    explicit_dir = _make_r01_run(
        tmp_path / "explicit_no_gates",
        case_extra={"mesh": {"decision": "explicit"}},
    )
    explicit_summary = build_review_summary(explicit_dir)
    assert explicit_summary["mesh_quality"]["status"] == "not_enabled"
    assert explicit_summary["trust_state"]["mesh"] == "not_enabled"
    assert "mesh_quality_unverified" in explicit_summary["unresolved_flags"]

    disabled_dir = _make_r01_run(
        tmp_path / "explicit_disabled",
        case_extra={"mesh": {"decision": "explicit", "quality_policy": "disabled"}},
    )
    disabled_summary = build_review_summary(disabled_dir)
    assert disabled_summary["mesh_quality"]["status"] == "not_enabled"
    assert disabled_summary["mesh_quality"]["quality_policy_disabled"] is True
    assert disabled_summary["trust_state"]["mesh"] == "not_enabled"
    assert disabled_summary["trust_state"]["adoption_eligibility"] == "limited"

    passed_dir = _make_r01_run(
        tmp_path / "explicit_pass",
        case_extra={
            "mesh": {
                "decision": "explicit",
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
    outcome_path = passed_dir / "pipeline_result.json"
    outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
    outcome["metrics"]["mesh_quality_gates_passed"] = True
    outcome_path.write_text(json.dumps(outcome), encoding="utf-8")
    passed_summary = build_review_summary(passed_dir)
    assert passed_summary["mesh_quality"]["status"] == "pass"
    assert passed_summary["trust_state"]["mesh"] == "passed"


def test_acceptance_basis_and_standalone_confirmation(tmp_path: Path) -> None:
    run_dir = _make_r01_run(tmp_path)
    summary = build_review_summary(run_dir)
    assert summary["trust_state"]["acceptance_basis"] == "missing"
    assert summary["trust_state"]["geometry_gate"] == "standalone"
    assert "acceptance_basis_missing" in summary["unresolved_flags"]
    assert "standalone_geometry" in summary["unresolved_flags"]

    accepted_dir = _make_r01_run(
        tmp_path / "with_acceptance",
        case_extra={"acceptance": {"limits": {"max_equivalent_stress_Pa": 5.0e8}}},
    )
    accepted_summary = build_review_summary(accepted_dir)
    assert accepted_summary["trust_state"]["acceptance_basis"] == "provided"
    assert "acceptance_basis_missing" not in accepted_summary["unresolved_flags"]

    with pytest.raises(ValueError, match="standalone"):
        record_adoption(
            run_dir,
            decision="accepted_with_limitations",
            reason="limited scope",
            scope="static only",
            operator="tester",
        )
    payload = record_adoption(
        run_dir,
        decision="accepted_with_limitations",
        reason="limited scope",
        scope="static only",
        operator="tester",
        standalone_confirmed=True,
    )
    adoption = json.loads((run_dir / "adoption.json").read_text(encoding="utf-8"))
    assert adoption["operator_source"] == "explicit"
    assert adoption["standalone_confirmed"] is True
    assert adoption["trust_state"]["schema_version"] == "1.0"
    assert adoption["trust_state"]["adoption_eligibility"] == "limited"
    assert payload["status"] == "recorded"
    with pytest.raises(ValueError, match="operator 必须显式提供"):
        record_adoption(
            run_dir,
            decision="rejected",
            reason="no adoption",
            operator=None,
        )


def test_review_material_and_contact_states_from_case_snapshot(tmp_path: Path) -> None:
    material_dir = _make_r01_run(
        tmp_path / "model_default",
        case_extra={
            "materials": [{"target": "body:beam", "grade": "MODEL_DEFAULT"}],
            "selection_rules": {"body:beam": {"mode": "body_ids", "ids": [0]}},
        },
    )
    summary = build_review_summary(material_dir)
    assert summary["trust_state"]["material_state"] == "model_default_confirmed"
    assert summary["trust_state"]["contact_state"] == "not_applicable"
    assert "grade_unapplied" in summary["unresolved_flags"]

    multi_dir = _make_r01_run(
        tmp_path / "multi_body",
        case_extra={
            "materials": [
                {"target": "body:a", "grade": "6061-T651"},
                {"target": "body:b", "grade": "6061-T651"},
            ],
            "selection_rules": {
                "body:a": {"mode": "body_ids", "ids": [0]},
                "body:b": {"mode": "body_ids", "ids": [1]},
            },
        },
    )
    multi = build_review_summary(multi_dir)
    assert multi["trust_state"]["contact_state"] == "unconfirmed"
    assert "unsupported_or_unconfirmed_contact" in multi["trust_state"]["fatal_flags"]
    assert multi["trust_state"]["adoption_eligibility"] == "reject"

def test_convergence_mesh_fingerprint_and_case_inventory_binding(tmp_path: Path) -> None:
    mesh = {
        "decision": "explicit",
        "global_size_mm": 2.0,
        "growth_rate": 1.2,
        "quality_gates": {"min_element_quality": 0.1},
    }
    run_dir = _make_r01_run(tmp_path / "mesh", case_extra={"mesh": mesh})
    _with_run_identity(run_dir, case_id="dz097", run_id="convA_L1", model_sha256="a" * 64)
    linked = _linked_convergence(case_id="dz097", run_id="convA", model_sha256="a" * 64)
    linked["mesh_fingerprints"] = {"convA_L1": mesh_settings_fingerprint(mesh)}
    summary = build_review_summary(run_dir, convergence_result=linked)
    convergence = summary["numerical_checks"]["convergence"]
    assert convergence["linked"] is True
    assert convergence["linkage_verified"] is True
    assert convergence["linkage_issues"] == []

    # modify growth rate/refinement of the final run → mesh fingerprint mismatch
    snapshot_path = run_dir / "input" / "case_snapshot.yaml"
    snapshot = yaml.safe_load(snapshot_path.read_text(encoding="utf-8"))
    snapshot["mesh"]["growth_rate"] = 1.5
    snapshot_path.write_text(yaml.safe_dump(snapshot, allow_unicode=True), encoding="utf-8")
    mismatch = build_review_summary(run_dir, convergence_result=linked)
    convergence = mismatch["numerical_checks"]["convergence"]
    assert convergence["linked"] is False
    assert convergence["status"] == "linkage_mismatch"
    assert "mesh_fingerprint_mismatch" in convergence["linkage_issues"]
    assert "convergence_failed" in mismatch["unresolved_flags"]
    assert mismatch["trust_state"]["convergence"] == "failed"
    assert "convergence_failed" in mismatch["trust_state"]["fatal_flags"]

    # case/inventory hash mismatch also fails closed
    other = _make_r01_run(tmp_path / "case_mismatch")
    _with_run_identity(other, case_id="dz097", run_id="convA_L1", model_sha256="a" * 64)
    bad_case = _linked_convergence(case_id="dz097", run_id="convA", model_sha256="a" * 64)
    bad_case["case_sha256"] = "e" * 64
    bad_summary = build_review_summary(other, convergence_result=bad_case)
    issues = bad_summary["numerical_checks"]["convergence"]["linkage_issues"]
    assert "case_sha256_mismatch" in issues
    assert bad_summary["numerical_checks"]["convergence"]["linked"] is False


def test_convergence_effective_criterion_is_explicit(tmp_path: Path) -> None:
    run_dir = _make_r01_run(tmp_path)
    _with_run_identity(run_dir, case_id="dz097", run_id="convG_L1", model_sha256="a" * 64)
    linked = _linked_convergence(case_id="dz097", run_id="convG", model_sha256="a" * 64)
    linked.update(
        {
            "decision_mode": "gci",
            "effective_criterion": "gci",
            "legacy_converged": False,
            "gci_converged": True,
            "criterion": {
                "mode": "gci",
                "definition": "gci.grade == pass (Richardson/GCI)",
                "converged": True,
            },
        }
    )
    summary = build_review_summary(run_dir, convergence_result=linked)
    convergence = summary["numerical_checks"]["convergence"]
    assert convergence["effective_criterion"] == "gci"
    assert convergence["legacy_converged"] is False
    assert convergence["gci_converged"] is True
    assert convergence["criterion"]["mode"] == "gci"
    markdown = render_review_markdown(summary)
    assert "effective_criterion" in markdown
    assert "legacy_converged" in markdown

