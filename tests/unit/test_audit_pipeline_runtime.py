from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

import cae_auto.pipeline as pipeline_module
from cae_auto import cli
from cae_auto.ansys.runtime import SolverBusyError
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult
from cae_auto.contract import load_case_file
from cae_auto.pipeline import (
    PipelineOutcome,
    UnsupportedPipelineCase,
    run_case,
    run_inventory_for_case,
)
from cae_auto.run_manifest import (
    EvidenceCheck,
    EvidenceVerification,
    load_manifest,
    sha256_file,
)

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
CHAIN_DIR = BENCH / "prestressed_rv_case"
CASE_ID = "prestressed_rv_case"


def _chain_case():
    return load_case_file(CHAIN_DIR / "case.yaml").case


def _write_case(tmp_path: Path, case, name: str = "case.yaml") -> Path:
    payload = case.model_dump(mode="json")
    target = tmp_path / name
    target.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    return target


def _valid_chain_raw() -> dict:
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
        (run_dir / "results_after_update.json").write_text(
            json.dumps(after), encoding="utf-8"
        )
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


def _inventory_batch_factory(*, mutate_staged=False, on_stage=None, captured=None):
    def fake_runner(run_dir, **kwargs):
        run_dir = Path(run_dir)
        if captured is not None:
            captured["run_dir"] = run_dir
        input_dir = run_dir / "input"
        input_dir.mkdir(parents=True)
        staged = input_dir / "model.stp"
        if mutate_staged:
            staged.write_bytes(b"different staged geometry")
        else:
            shutil.copy2(kwargs["geometry_file"], staged)
        if on_stage is not None:
            on_stage(Path(kwargs["geometry_file"]))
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


def _inventory_fixture(tmp_path: Path) -> tuple[Path, Path]:
    case = _chain_case()
    model = tmp_path / "model.stp"
    shutil.copy2(CHAIN_DIR / "input" / "Cantilever.stp", model)
    prepared = case.model_copy(
        update={"model": case.model.model_copy(update={"file": str(model)})}
    )
    case_path = _write_case(tmp_path, prepared, "inventory_case.yaml")
    return case_path, model


def test_manifest_verification_failure_marks_outcome_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    failed_check = EvidenceCheck(
        kind="stage_evidence",
        owner="prestressed_modal_random",
        path="results.json",
        expected_sha256="0" * 64,
        actual_sha256="1" * 64,
        expected_size_bytes=10,
        actual_size_bytes=11,
        ok=False,
        issue="hash_mismatch",
    )
    monkeypatch.setattr(
        pipeline_module,
        "verify_evidence_hashes",
        lambda manifest, run_dir: EvidenceVerification(checks=(failed_check,)),
    )
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="verifyfail01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "failed"
    assert outcome.transport_ok is True
    assert outcome.manifest_verified is False
    assert outcome.metrics == {}
    assert "manifest 校验失败" in (outcome.error or "")
    assert "hash_mismatch" in (outcome.error or "")
    result = json.loads((Path(outcome.run_dir) / "pipeline_result.json").read_text(encoding="utf-8"))
    assert result["status"] == "failed"
    assert result["metrics"] == {}
    manifest = load_manifest(outcome.run_dir)
    assert manifest.final_status.value == "failed"
    assert manifest.stages[0].status.value == "failed"


def test_cli_returns_nonzero_when_manifest_verification_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    failed = PipelineOutcome(
        case_id=CASE_ID,
        run_id="verifyfailcli",
        analysis="static_prestressed_modal_random_vibration",
        status="failed",
        run_dir="unused",
        manifest_path="unused",
        manifest_verified=False,
        transport_ok=True,
        duration_s=0.1,
        metrics={},
        error="manifest 校验失败: hash_mismatch",
    )
    monkeypatch.setattr(cli, "run_case", lambda *a, **k: failed)
    code = cli.main(["run-case", str(CHAIN_DIR / "case.yaml"), "--run-id", "verifyfailcli"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert "manifest 校验失败" in payload["error"]


def test_relative_run_root_resolves_run_dir_without_path_duplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _fake_runner_factory(raw, after),
    )
    outcome = run_case(
        CHAIN_DIR / "case.yaml",
        run_id="relroot01",
        inventory_path=CHAIN_DIR / "observed_inventory.json",
        run_root="runs",
    )
    assert outcome.status == "succeeded"
    assert outcome.manifest_verified is True
    expected_run_dir = (tmp_path / "runs" / CASE_ID / "relroot01").resolve()
    assert Path(outcome.run_dir) == expected_run_dir
    assert Path(outcome.run_dir).is_absolute()
    manifest = load_manifest(outcome.run_dir)
    paths = [ref.path for ref in manifest.inputs]
    assert "input/case_snapshot.yaml" in paths
    assert "input/inventory_snapshot.json" in paths
    assert all("runs/runs" not in path and not path.startswith("runs/") for path in paths)
    for ref in manifest.inputs:
        assert (Path(outcome.run_dir) / ref.path).is_file()


def test_case_changed_during_prepare_is_rejected_before_solver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _chain_case()
    prepared = case.model_copy(
        update={
            "model": case.model.model_copy(
                update={"file": str(CHAIN_DIR / "input" / "Cantilever.stp")}
            )
        }
    )
    case_path = _write_case(tmp_path, prepared)
    original_bytes = case_path.read_bytes()
    original_prepare = pipeline_module._prepare_route

    def mutating_prepare(case_arg, inventory, **kwargs):
        result = original_prepare(case_arg, inventory, **kwargs)
        case_path.write_bytes(original_bytes + b"\n# changed during prepare\n")
        return result

    monkeypatch.setattr(pipeline_module, "_prepare_route", mutating_prepare)
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        lambda *a, **k: pytest.fail("solver must not start after input change"),
    )
    with pytest.raises(ValueError, match="case 输入.*被修改"):
        run_case(
            case_path,
            run_id="freezeprep01",
            inventory_path=CHAIN_DIR / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )
    assert not (tmp_path / "runs").exists()


def test_inventory_changed_during_prepare_is_rejected_before_solver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inv_path = tmp_path / "observed_inventory.json"
    original_bytes = (CHAIN_DIR / "observed_inventory.json").read_bytes()
    inv_path.write_bytes(original_bytes)
    original_prepare = pipeline_module._prepare_route

    def mutating_prepare(case_arg, inventory, **kwargs):
        result = original_prepare(case_arg, inventory, **kwargs)
        inv_path.write_bytes(original_bytes + b"\n")
        return result

    monkeypatch.setattr(pipeline_module, "_prepare_route", mutating_prepare)
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        lambda *a, **k: pytest.fail("solver must not start after input change"),
    )
    with pytest.raises(ValueError, match="inventory 输入.*被修改"):
        run_case(
            CHAIN_DIR / "case.yaml",
            run_id="freezeinv01",
            inventory_path=inv_path,
            run_root=tmp_path / "runs",
        )


def test_run_case_validates_timeouts_and_element_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        lambda *a, **k: pytest.fail("solver must not start for invalid parameters"),
    )
    base = {
        "run_id": "param01",
        "inventory_path": CHAIN_DIR / "observed_inventory.json",
        "run_root": tmp_path / "runs",
    }
    with pytest.raises(ValueError, match="timeout_s"):
        run_case(CHAIN_DIR / "case.yaml", timeout_s=0, **base)
    with pytest.raises(ValueError, match="timeout_s"):
        run_case(CHAIN_DIR / "case.yaml", timeout_s=-3, **base)
    with pytest.raises(ValueError, match="timeout_s"):
        run_case(CHAIN_DIR / "case.yaml", timeout_s=True, **base)
    with pytest.raises(ValueError, match="setup_timeout_s"):
        run_case(CHAIN_DIR / "case.yaml", setup_timeout_s=0, **base)
    with pytest.raises(ValueError, match="setup_timeout_s"):
        run_case(CHAIN_DIR / "case.yaml", setup_timeout_s=-1, **base)
    for bad in (0.0, -1.0, float("nan"), float("inf"), True):
        with pytest.raises(ValueError, match="element_size_mm"):
            run_case(CHAIN_DIR / "case.yaml", element_size_mm=bad, **base)


def test_cli_structured_errors_do_not_leak_tracebacks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def busy(*args, **kwargs):
        raise SolverBusyError("另一个求解任务占用租约")

    monkeypatch.setattr(cli, "run_case", busy)
    code = cli.main(["run-case", str(CHAIN_DIR / "case.yaml"), "--run-id", "busy01"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert "占用租约" in payload["error"]

    def timed_out(*args, **kwargs):
        raise TimeoutError("timeout budget exhausted while waiting for solver lease")

    monkeypatch.setattr(cli, "run_case", timed_out)
    code = cli.main(["run-case", str(CHAIN_DIR / "case.yaml"), "--run-id", "timeout01"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert "timeout" in payload["error"]

    def inventory_failed(*args, **kwargs):
        raise RuntimeError("geometry inventory failed; see journal")

    monkeypatch.setattr(cli, "run_inventory_for_case", inventory_failed)
    code = cli.main(["inventory", str(CHAIN_DIR / "case.yaml"), "--run-id", "invfail01"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert "geometry inventory failed" in payload["error"]

    def rejected(*args, **kwargs):
        raise UnsupportedPipelineCase("unsupported scope")

    monkeypatch.setattr(cli, "run_case", rejected)
    code = cli.main(["run-case", str(CHAIN_DIR / "case.yaml"), "--run-id", "rej01"])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected"
    assert "unsupported scope" in payload["error"]


def test_cli_rejects_invalid_timeout_and_plan_element_size(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = cli.main(
        ["run-case", str(CHAIN_DIR / "case.yaml"), "--run-id", "valtimeout01", "--timeout-s", "0"]
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected"
    assert "timeout_s" in payload["error"]

    code = cli.main(["plan", str(CHAIN_DIR / "case.yaml"), "--element-size-mm", "0"])
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected"
    assert "element_size_mm" in payload["error"]


def test_inventory_output_cannot_target_model_or_case(tmp_path: Path) -> None:
    case_path, model_path = _inventory_fixture(tmp_path)
    with pytest.raises(ValueError, match="模型"):
        run_inventory_for_case(
            case_path,
            run_id="protect01",
            output_path=model_path,
            run_root=tmp_path / "runs",
        )
    with pytest.raises(ValueError, match="case"):
        run_inventory_for_case(
            case_path,
            run_id="protect02",
            output_path=case_path,
            run_root=tmp_path / "runs",
        )
    existing = tmp_path / "existing.step"
    existing.write_bytes(b"model bytes")
    with pytest.raises(FileExistsError, match="非 JSON"):
        run_inventory_for_case(
            case_path,
            run_id="protect03",
            output_path=existing,
            run_root=tmp_path / "runs",
        )
    out_dir = tmp_path / "outdir"
    out_dir.mkdir()
    with pytest.raises(ValueError, match="目录"):
        run_inventory_for_case(
            case_path,
            run_id="protect04",
            output_path=out_dir,
            run_root=tmp_path / "runs",
        )
    assert model_path.read_bytes() == (CHAIN_DIR / "input" / "Cantilever.stp").read_bytes()
    assert not (tmp_path / "runs").exists()


def test_inventory_success_binds_staged_hash_and_writes_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, model_path = _inventory_fixture(tmp_path)
    captured: dict = {}
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _inventory_batch_factory(captured=captured),
    )
    monkeypatch.setattr(
        pipeline_module,
        "read_inventory",
        lambda run_dir: {"schema_version": "1.0", "bodies": [{"index": 0}], "model_sha256": "stale"},
    )
    target = tmp_path / "out.json"
    result = run_inventory_for_case(
        case_path,
        run_id="invok01",
        output_path=target,
        run_root="runs",
    )
    assert result == target.resolve()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["model_sha256"] == sha256_file(model_path)
    assert data["bodies"] == [{"index": 0}]
    expected_run_dir = (tmp_path / "runs" / CASE_ID / "inventory_invok01").resolve()
    assert captured["run_dir"] == expected_run_dir
    assert captured["run_dir"].is_absolute()
    assert not any(path.name.endswith(".tmp") for path in tmp_path.iterdir())


def test_inventory_detects_source_model_changed_during_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, model_path = _inventory_fixture(tmp_path)

    def mutate_source(_source: Path) -> None:
        model_path.write_bytes(model_path.read_bytes() + b"\n# changed during inventory\n")

    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _inventory_batch_factory(on_stage=mutate_source),
    )
    monkeypatch.setattr(
        pipeline_module,
        "read_inventory",
        lambda run_dir: {"schema_version": "1.0", "bodies": []},
    )
    target = tmp_path / "out.json"
    with pytest.raises(RuntimeError, match="运行期间被修改"):
        run_inventory_for_case(
            case_path,
            run_id="toctou01",
            output_path=target,
            run_root=tmp_path / "runs",
        )
    assert not target.exists()


def test_inventory_detects_staged_copy_hash_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _model_path = _inventory_fixture(tmp_path)
    monkeypatch.setattr(
        pipeline_module,
        "run_workbench_mechanical_batch",
        _inventory_batch_factory(mutate_staged=True),
    )
    monkeypatch.setattr(
        pipeline_module,
        "read_inventory",
        lambda run_dir: {"schema_version": "1.0", "bodies": []},
    )
    target = tmp_path / "out.json"
    with pytest.raises(RuntimeError, match="分阶段模型副本"):
        run_inventory_for_case(
            case_path,
            run_id="staged01",
            output_path=target,
            run_root=tmp_path / "runs",
        )
    assert not target.exists()
