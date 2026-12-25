from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import cae_auto.pipeline as pipeline_module
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult
from cae_auto.contract import load_case_file
from cae_auto.contract.models import PressureLoad
from cae_auto.planning import UnsupportedWorkflow, plan_workflow
from cae_auto.pipeline import (
    ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
    _inventory_binding_status,
    _parse_quantity,
    _summarize_metrics,
    _validate_metrics,
    _validate_readback,
    _validate_resolution_reconciliation,
    _validate_route_evidence,
    preview_case,
    run_case,
)
from cae_auto.run_manifest import load_manifest

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
CHAIN_DIR = BENCH / "prestressed_rv_case"
RV_DIR = BENCH / "rv_case"


def _write_case(tmp_path: Path, case, name: str = "case.yaml") -> Path:
    payload = case.model_dump(mode="json")
    target = tmp_path / name
    target.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return target


def _chain_case():
    return load_case_file(CHAIN_DIR / "case.yaml").case


def _rv_case():
    return load_case_file(RV_DIR / "case.yaml").case


def _valid_chain_raw():
    return {
        "setup_complete": "1",
        "final_static_state": "Solved",
        "final_static_solution_state": "Solved",
        "final_modal_state": "Solved",
        "final_modal_solution_state": "Solved",
        "final_rv_state": "Solved",
        "final_rv_solution_state": "Solved",
        "static_total_deformation_maximum": "1.0E-04 [m]",
        "static_equivalent_stress_maximum": "1.0E8 [Pa]",
        "static_reaction_total": "1.0E2 [N]",
        "baseline_rv_directional_deformation_maximum": "1.0E-6 [m]",
        "baseline_rv_equivalent_stress_maximum": "1.0E6 [Pa]",
        "scaled_rv_directional_deformation_maximum": "2.0E-6 [m]",
        "scaled_rv_equivalent_stress_maximum": "2.0E6 [Pa]",
        "material_mode": "modified_single_material_in_place",
    }


def _fake_runner_factory(raw: dict, after: dict, on_run=None):
    def fake_runner(run_dir, **kwargs):
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        input_dir = run_dir / "input"
        input_dir.mkdir(exist_ok=True)
        shutil.copy2(kwargs["geometry_file"], input_dir / "model.stp")
        if on_run is not None:
            on_run()
        (run_dir / "results.json").write_text(json.dumps(raw), encoding="utf-8")
        (run_dir / "results_after_update.json").write_text(json.dumps(after), encoding="utf-8")
        (run_dir / "DONE").write_text("ok", encoding="utf-8")
        (run_dir / "journal.wbjn").write_text("# fake journal", encoding="utf-8")
        (run_dir / "unit_sync.py").write_text("# fake unit sync", encoding="utf-8")
        (run_dir / "unit_system.txt").write_text(
            "requested=StandardNMM" + chr(10) + "before=StandardNMM" + chr(10) + "after=StandardNMM" + chr(10),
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


def test_parse_quantity_converts_units_and_rejects_unknown() -> None:
    assert _parse_quantity("1.2E-02 [mm]", "length_m") == pytest.approx(1.2e-5)
    assert _parse_quantity("95.0E3 [kPa]", "stress_pa") == pytest.approx(9.5e7)
    assert _parse_quantity("25 [C]", "temperature_c") == pytest.approx(25.0)
    assert _parse_quantity("298.15 [K]", "temperature_c") == pytest.approx(25.0)
    assert _parse_quantity("100.5 [N]", "force_n") == pytest.approx(100.5)
    assert _parse_quantity("0.002 [m]", "length_m") == pytest.approx(0.002)
    assert _parse_quantity("137421.034", "stress_pa") == pytest.approx(137421.034)
    assert _parse_quantity("1.0 [furlong]", "length_m") is None
    assert _parse_quantity("nan [m]", "length_m") is None
    assert _parse_quantity("inf [m]", "length_m") is None
    assert _parse_quantity(None, "length_m") is None
    assert _parse_quantity(True, "length_m") is None


def test_summarize_metrics_converts_to_si_and_chain_states() -> None:
    raw = _valid_chain_raw()
    raw["static_total_deformation_maximum"] = "1.2E-02 [mm]"
    raw["static_equivalent_stress_maximum"] = "95.0 [MPa]"
    raw["baseline_rv_directional_deformation_maximum"] = "4.826 [um]"
    metrics = _summarize_metrics(ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION, raw, {"readback_status": "OK"})
    assert metrics["static_total_deformation_max_m"] == pytest.approx(1.2e-5)
    assert metrics["static_equivalent_stress_max_Pa"] == pytest.approx(95.0e6)
    assert metrics["random_1sigma_directional_deformation_m"] == pytest.approx(4.826e-6)
    assert metrics["static_state"] == "Solved"
    assert _validate_metrics(metrics) is None
    assert _validate_route_evidence(ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION, raw) is None


def test_validation_rejects_failed_readback_none_metrics_and_bad_states() -> None:
    assert _validate_readback({"readback_status": "OK"}) is not None
    assert "状态字段" in (_validate_readback({"readback_status": "OK"}) or "")
    assert _validate_readback(
        {"readback_status": "OK", "analysis_state": "Solved", "solution_state": "Solved"}
    ) is None
    assert "FAIL" in (_validate_readback({"readback_status": "FAIL", "error": "boom"}) or "")
    assert _validate_readback({"error": "missing status"}) is not None
    assert _validate_readback({}) is not None
    assert _validate_metrics({"max_total_deformation_m": None, "material_mode": "x"}) is not None
    assert _validate_metrics({"max_total_deformation_m": float("nan"), "material_mode": "x"}) is not None
    assert _validate_metrics({"max_total_deformation_m": 1.0, "modal_state": "NotSolved"}) is not None
    assert _validate_metrics({"material_mode": "x"}) is not None
    bad = _valid_chain_raw()
    bad["final_modal_state"] = "UnderDefined"
    assert "final_modal_state" in (_validate_route_evidence(ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION, bad) or "")


def test_reconciliation_checks_fixed_faces_loads_bolts_and_material_mode() -> None:
    case = SimpleNamespace(
        supports=[SimpleNamespace(target="face:F_fixed")],
        loads=[SimpleNamespace(type="force", target="face:F_load")],
        bolts=[],
        selection_rules={},
    )
    resolution = {
        "audits": [
            {"selector": "face:F_fixed", "resolved_ids": [10, 11]},
            {"selector": "face:F_load", "resolved_ids": [20]},
        ]
    }
    good = {
        "fixed_face_ids": [10, 11],
        "force_loads": [{"face_ids": [20]}],
        "force_load_count": 1,
        "bolt_count": 0,
    }
    assert _validate_resolution_reconciliation(
        "static_loads", good, case=case, resolution=resolution
    ) is None
    bad_fixed = dict(good, fixed_face_ids=[10, 12])
    assert "fixed_face_ids" in (
        _validate_resolution_reconciliation(
            "static_loads", bad_fixed, case=case, resolution=resolution
        )
        or ""
    )
    bad_force = dict(good, force_loads=[{"face_ids": [21]}])
    assert "force_loads" in (
        _validate_resolution_reconciliation(
            "static_loads", bad_force, case=case, resolution=resolution
        )
        or ""
    )
    bad_count = dict(good, force_load_count=2)
    assert "force_load_count" in (
        _validate_resolution_reconciliation(
            "static_loads", bad_count, case=case, resolution=resolution
        )
        or ""
    )
    bad_bolt = dict(good, bolt_count=1)
    assert "bolt_count" in (
        _validate_resolution_reconciliation(
            "static_loads", bad_bolt, case=case, resolution=resolution
        )
        or ""
    )
    metrics = {
        "max_total_deformation_m": 1.0,
        "material_mode": "modified_single_material_in_place",
    }
    assert _validate_metrics(
        metrics, resolution={"material_mode": "model_default_unmodified"}
    ) is not None
    assert _validate_metrics(
        metrics, resolution={"material_mode": "explicit_thermal_override"}
    ) is None
    assert _validate_metrics(
        {**metrics, "material_mode": "not_a_mode"}
    ) is not None


def test_stage_run_inputs_avoids_snapshot_filename_collisions(tmp_path: Path) -> None:
    from cae_auto.staging import StagingError, stage_run_inputs

    geometry = tmp_path / "case_snapshot.yaml"
    geometry.write_text("fake geometry bytes", encoding="utf-8")
    staged = stage_run_inputs(
        tmp_path / "run1",
        case_bytes=b"real case",
        inventory_bytes=b"{}",
        geometry_file=geometry,
    )
    assert staged.case_snapshot.read_text(encoding="utf-8") == "real case"
    assert staged.geometry_snapshot is not None
    assert staged.geometry_snapshot.name == "model.yaml"
    assert staged.geometry_snapshot.read_text(encoding="utf-8") == "fake geometry bytes"

    with pytest.raises(StagingError, match="文件名非法或冲突"):
        stage_run_inputs(
            tmp_path / "run2",
            case_bytes=b"real case",
            extra_files={"bad": ("case_snapshot.yaml", b"overwrite")},
        )
    with pytest.raises(StagingError, match="文件名非法或冲突"):
        stage_run_inputs(
            tmp_path / "run3",
            case_bytes=b"real case",
            extra_files={"bad": ("sub/file.yaml", b"nested")},
        )


def test_inventory_binding_missing_mismatch_and_verified() -> None:
    rc = _rv_case()
    model = RV_DIR / "input" / "Cantilever.stp"
    state, message = _inventory_binding_status({}, model)
    assert state == "missing" and "model_sha256" in (message or "")
    good = hashlib.sha256(model.read_bytes()).hexdigest()
    state, _ = _inventory_binding_status({"model_sha256": good}, model)
    assert state == "verified"
    state, _ = _inventory_binding_status({"model_sha256": "0" * 64}, model)
    assert state == "mismatch"
    assert rc is not None


def test_preview_legacy_damping_blocked_makes_one_shot_false(tmp_path: Path) -> None:
    case = _rv_case()
    rv = case.random_vibration.model_copy(update={"damping_ratio": 0.02})
    updated = case.model_copy(
        update={
            "random_vibration": rv,
            "model": case.model.model_copy(update={"file": str(RV_DIR / "input" / "Cantilever.stp")}),
        }
    )
    path = _write_case(tmp_path, updated)
    preview = preview_case(path, inventory_path=RV_DIR / "observed_inventory.json")
    assert preview["single_route"] == "random_vibration"
    assert preview["one_shot_supported"] is False
    assert any("damping" in blocker for blocker in preview["blockers"])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.model_copy(
            update={"random_vibration": c.random_vibration.model_copy(update={"direction": "-Y"})}
        ),
        lambda c: c.model_copy(
            update={"random_vibration": c.random_vibration.model_copy(update={"damping_ratio": 0.02})}
        ),
        lambda c: c.model_copy(
            update={
                "random_vibration": c.random_vibration.model_copy(
                    update={
                        "psd": [
                            c.random_vibration.psd[0].model_copy(update={"psd_g2_Hz": 0.0}),
                            c.random_vibration.psd[1],
                        ]
                    }
                )
            }
        ),
        lambda c: c.model_copy(
            update={
                "materials": [
                    c.materials[0].model_copy(
                        update={
                            "properties": c.materials[0].properties.model_copy(
                                update={"yield_strength_Pa": 2.5e8}
                            )
                        }
                    )
                ]
            }
        ),
        lambda c: c.model_copy(
            update={"loads": [*c.loads[:-1], PressureLoad(type="pressure", target="face:F_pressure", value_Pa=0.0)]}
        ),
    ],
)
def test_workflow_value_violations_fail_plan_and_preview(tmp_path: Path, mutate) -> None:
    case = mutate(_chain_case())
    with pytest.raises(UnsupportedWorkflow):
        plan_workflow(case)
    prepared = case.model_copy(
        update={"model": case.model.model_copy(update={"file": str(CHAIN_DIR / "input" / "Cantilever.stp")})}
    )
    path = _write_case(tmp_path, prepared)
    preview = preview_case(path, inventory_path=CHAIN_DIR / "observed_inventory.json")
    assert preview["one_shot_supported"] is False
    assert preview["blockers"]
    assert preview["workflow_plan"] is None


def test_workflow_inventory_dependent_violation_blocked_in_preview(tmp_path: Path) -> None:
    case = _chain_case()
    rules = dict(case.selection_rules)
    rules["body:beam"] = rules["body:beam"].model_copy(update={"ids": [0, 1]})
    prepared = case.model_copy(
        update={
            "selection_rules": rules,
            "model": case.model.model_copy(update={"file": str(CHAIN_DIR / "input" / "Cantilever.stp")}),
        }
    )
    path = _write_case(tmp_path, prepared)
    preview = preview_case(path, inventory_path=CHAIN_DIR / "observed_inventory.json")
    assert preview["one_shot_supported"] is False
    assert any("单个活动体" in blocker or "workflow" in blocker for blocker in preview["blockers"])


def test_preview_inventory_binding_flags_and_override(tmp_path: Path) -> None:
    inv = json.loads((CHAIN_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    inv.pop("model_sha256", None)
    inv_path = tmp_path / "observed_inventory.json"
    inv_path.write_text(json.dumps(inv), encoding="utf-8")
    preview = preview_case(CHAIN_DIR / "case.yaml", inventory_path=inv_path)
    assert preview["one_shot_supported"] is False
    assert any("model_sha256" in blocker for blocker in preview["blockers"])
    allowed = preview_case(
        CHAIN_DIR / "case.yaml", inventory_path=inv_path, allow_unverified_inventory=True
    )
    assert allowed["one_shot_supported"] is True
    assert allowed["blockers"] == []


def test_run_case_rejects_unverified_inventory_before_solver(tmp_path: Path) -> None:
    inv = json.loads((CHAIN_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    inv.pop("model_sha256")
    inv_path = tmp_path / "observed_inventory.json"
    inv_path.write_text(json.dumps(inv), encoding="utf-8")
    with pytest.raises(ValueError, match="model_sha256"):
        run_case(
            CHAIN_DIR / "case.yaml",
            run_id="missing_hash01",
            inventory_path=inv_path,
            run_root=tmp_path / "runs",
        )
    inv["model_sha256"] = "0" * 64
    inv_path.write_text(json.dumps(inv), encoding="utf-8")
    with pytest.raises(ValueError, match="不一致"):
        run_case(
            CHAIN_DIR / "case.yaml",
            run_id="mismatch01",
            inventory_path=inv_path,
            run_root=tmp_path / "runs",
            allow_unverified_inventory=True,
        )


def test_run_case_fake_success_and_hash_bound_manifest(tmp_path: Path, monkeypatch) -> None:
    raw = _valid_chain_raw()
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "static_result_TotalDeformation_maximum": "1.0E-04 [m]",
        "static_result_EquivalentStress_maximum": "1.0E8 [Pa]",
        "static_result_ForceReaction_total": "1.0E2 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "1.0E-6 [m]",
        "spectrum_result_EquivalentStressPSD_maximum": "1.0E6 [Pa]",
    }
    monkeypatch.setattr(
        pipeline_module, "run_workbench_mechanical_batch", _fake_runner_factory(raw, after)
    )
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="fakeok01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    assert outcome.transport_ok is True
    assert outcome.manifest_verified is True
    assert outcome.metrics["static_total_deformation_max_m"] == pytest.approx(1.0e-4)
    assert outcome.error is None
    manifest = load_manifest(outcome.run_dir)
    by_role = {ref.role: ref for ref in manifest.inputs}
    original_case = (CHAIN_DIR / "case.yaml").read_bytes()
    assert by_role["case"].sha256 == hashlib.sha256(original_case).hexdigest()
    snapshot = Path(outcome.run_dir) / "input" / "case_snapshot.yaml"
    assert snapshot.read_bytes() == original_case


def test_run_case_readback_fail_marks_failed(tmp_path: Path, monkeypatch) -> None:
    raw = _valid_chain_raw()
    after = {"readback_status": "FAIL", "error": "simulated readback failure"}
    monkeypatch.setattr(
        pipeline_module, "run_workbench_mechanical_batch", _fake_runner_factory(raw, after)
    )
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="fakefail01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert outcome.transport_ok is False
    assert outcome.metrics == {}
    assert "readback" in (outcome.error or "")
    manifest = load_manifest(outcome.run_dir)
    assert manifest.final_status.value == "failed"


def test_run_case_missing_or_stale_metric_marks_failed(tmp_path: Path, monkeypatch) -> None:
    raw = _valid_chain_raw()
    raw.pop("static_reaction_total")
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "static_result_TotalDeformation_maximum": "1.0E-04 [m]",
        "static_result_EquivalentStress_maximum": "1.0E8 [Pa]",
        "static_result_ForceReaction_total": "1.0E2 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "1.0E-6 [m]",
        "spectrum_result_EquivalentStressPSD_maximum": "1.0E6 [Pa]",
    }
    monkeypatch.setattr(
        pipeline_module, "run_workbench_mechanical_batch", _fake_runner_factory(raw, after)
    )
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="fakemissing01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert "static_reaction_total_N" in (outcome.error or "")

    raw2 = _valid_chain_raw()
    raw2["final_static_state"] = "UnderDefined"
    monkeypatch.setattr(
        pipeline_module, "run_workbench_mechanical_batch", _fake_runner_factory(raw2, after)
    )
    outcome2 = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="fakestate01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome2.status == "failed"
    assert "static_state" in (outcome2.error or "")


def test_run_case_freezes_inputs_before_run(tmp_path: Path, monkeypatch) -> None:
    case = _chain_case()
    model_path = CHAIN_DIR / "input" / "Cantilever.stp"
    prepared = case.model_copy(
        update={"model": case.model.model_copy(update={"file": str(model_path)})}
    )
    case_path = _write_case(tmp_path, prepared, "editable_case.yaml")
    original_bytes = case_path.read_bytes()
    raw = _valid_chain_raw()
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "static_result_TotalDeformation_maximum": "1.0E-04 [m]",
        "static_result_EquivalentStress_maximum": "1.0E8 [Pa]",
        "static_result_ForceReaction_total": "1.0E2 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "1.0E-6 [m]",
        "spectrum_result_EquivalentStressPSD_maximum": "1.0E6 [Pa]",
    }

    def mutate_case_during_run():
        case_path.write_bytes(original_bytes + b"\n# changed during run\n")

    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after, on_run=mutate_case_during_run),
    )
    outcome = run_case(
        case_path,
        run_id="freeze01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    snapshot = Path(outcome.run_dir) / "input" / "case_snapshot.yaml"
    assert snapshot.read_bytes() == original_bytes
    assert any("input_source_changed_during_run" in item for item in outcome.assumptions)
    resolution = json.loads((Path(outcome.run_dir) / "pipeline_resolution.json").read_text(encoding="utf-8"))
    assert resolution["input_source_changed_during_run"]["case"] is True
    manifest = load_manifest(outcome.run_dir)
    by_role = {ref.role: ref for ref in manifest.inputs}
    assert by_role["case"].sha256 == hashlib.sha256(original_bytes).hexdigest()


def test_run_case_missing_required_delivery_files_marks_failed(tmp_path, monkeypatch) -> None:
    raw = _valid_chain_raw()
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "static_result_TotalDeformation_maximum": "1.0E-04 [m]",
        "static_result_EquivalentStress_maximum": "1.0E8 [Pa]",
        "static_result_ForceReaction_total": "1.0E2 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "1.0E-6 [m]",
        "spectrum_result_EquivalentStressPSD_maximum": "1.0E6 [Pa]",
    }
    base = _fake_runner_factory(raw, after)

    def runner_without_unit_sync(run_dir, **kwargs):
        result = base(run_dir, **kwargs)
        (Path(run_dir) / "unit_sync.py").unlink()
        return result

    monkeypatch.setattr(pipeline_module, "run_workbench_mechanical_batch", runner_without_unit_sync)
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="missingdelivery01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert outcome.transport_ok is False
    assert "missing required delivery files" in (outcome.error or "")
    assert "unit_sync.py" in (outcome.error or "")


def test_parse_quantity_case_sensitive_force_prefixes_and_volume_aliases() -> None:
    assert _parse_quantity("1 [MN]", "force_n") == pytest.approx(1e6)
    assert _parse_quantity("1 [mN]", "force_n") == pytest.approx(1e-3)
    assert _parse_quantity("1 [kN]", "force_n") == pytest.approx(1e3)
    assert _parse_quantity("1 [N]", "force_n") == pytest.approx(1.0)
    assert _parse_quantity("1 [uN]", "force_n") == pytest.approx(1e-6)
    assert _parse_quantity("1 [mn]", "force_n") is None
    assert _parse_quantity("1 [lbf]", "force_n") is None
    assert _parse_quantity("1 [MPa]", "stress_pa") == pytest.approx(1e6)
    assert _parse_quantity("1 [kpa]", "stress_pa") == pytest.approx(1e3)
    assert _parse_quantity("4.225 [m m m]", "volume_m3") == pytest.approx(4.225)
    assert _parse_quantity("4.225 [mm mm mm]", "volume_m3") == pytest.approx(4.225e-9)


def test_run_case_stages_inputs_and_manifest_before_solver(tmp_path, monkeypatch) -> None:
    from cae_auto.staging import stage_run_inputs
    from cae_auto import staging as staging_module

    raw = _valid_chain_raw()
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "static_result_TotalDeformation_maximum": "1.0E-04 [m]",
        "static_result_EquivalentStress_maximum": "1.0E8 [Pa]",
        "static_result_ForceReaction_total": "1.0E2 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "1.0E-6 [m]",
        "spectrum_result_EquivalentStressPSD_maximum": "1.0E6 [Pa]",
    }
    base = _fake_runner_factory(raw, after)
    observed = {}

    def observing_runner(run_dir, **kwargs):
        run_path = Path(run_dir)
        observed["input_prepared"] = kwargs.get("input_prepared")
        observed["geometry"] = Path(kwargs["geometry_file"]).resolve()
        observed["run_dir_exists"] = run_path.is_dir()
        observed["case_snapshot_exists"] = (run_path / "input" / "case_snapshot.yaml").is_file()
        observed["inventory_snapshot_exists"] = (run_path / "input" / "inventory_snapshot.json").is_file()
        observed["manifest_before"] = (run_path / "run_manifest.json").is_file()
        if observed["manifest_before"]:
            observed["manifest_running"] = "running" in (run_path / "run_manifest.json").read_text(encoding="utf-8")
        result = base(run_dir, **kwargs)
        return result

    monkeypatch.setattr(pipeline_module, "run_workbench_mechanical_batch", observing_runner)
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="staged01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    assert observed["input_prepared"] is True
    assert observed["run_dir_exists"] is True
    assert observed["case_snapshot_exists"] is True
    assert observed["inventory_snapshot_exists"] is True
    assert observed["manifest_before"] is True
    assert observed["manifest_running"] is True
    assert observed["geometry"].parent == (Path(outcome.run_dir) / "input").resolve()
    assert outcome.input_hashes["case_sha256"] == hashlib.sha256(CHAIN_DIR.joinpath("case.yaml").read_bytes()).hexdigest()
    assert outcome.input_hashes["model_sha256"] == hashlib.sha256(Path(outcome.run_dir, "input", observed["geometry"].name).read_bytes()).hexdigest()
    manifest = load_manifest(outcome.run_dir)
    roles = {ref.role for ref in manifest.inputs}
    assert {"case", "inventory", "geometry", "materials_library", "mesh_config", "engineering_data"} <= roles
    assert outcome.timing["stage_started_at"] <= outcome.timing["stage_ended_at"]
    assert outcome.timing["stage_duration_s"] is not None
    resolution = json.loads((Path(outcome.run_dir) / "pipeline_resolution.json").read_text(encoding="utf-8"))
    assert resolution["timing"]["lease_wait_s"] == 0.0
    assert resolution["input_hashes"]["model_sha256"] == outcome.input_hashes["model_sha256"]


def test_run_case_rejects_staged_copy_hash_mismatch_before_solver(tmp_path, monkeypatch) -> None:
    from cae_auto import staging as staging_module

    raw = _valid_chain_raw()
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "static_result_TotalDeformation_maximum": "1.0E-04 [m]",
        "static_result_EquivalentStress_maximum": "1.0E8 [Pa]",
        "static_result_ForceReaction_total": "1.0E2 [N]",
        "spectrum_result_DirectionalDeformation_maximum": "1.0E-6 [m]",
        "spectrum_result_EquivalentStressPSD_maximum": "1.0E6 [Pa]",
    }

    def bad_copyfile(src, dst, *args, **kwargs):
        Path(dst).write_bytes(b"tampered staged copy")
        return dst

    monkeypatch.setattr(staging_module.shutil, "copyfile", bad_copyfile)
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        lambda *a, **k: pytest.fail("solver must not start when staged copy hash mismatches"),
    )
    with pytest.raises(ValueError, match="副本 SHA-256"):
        run_case(
            CHAIN_DIR / "case.yaml",
            run_id="stagebad01",
            inventory_path=CHAIN_DIR / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )
    run_dir = tmp_path / "runs" / "prestressed_rv_case" / "stagebad01"
    assert not run_dir.exists()
