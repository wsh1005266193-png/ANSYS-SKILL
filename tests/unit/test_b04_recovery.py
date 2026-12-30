"""B-04 failure recovery, study-status manifest scan and run-id reuse tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto import cli
from cae_auto.contract import load_case_file
from cae_auto.pipeline import PipelineOutcome, run_case
from cae_auto.study import load_study, record_run, study_status

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
STATIC_CASE = BENCH / "cantilever_static" / "case.yaml"
STATIC_INV = STATIC_CASE.parent / "observed_inventory.json"
BOLT_CASE = BENCH / "bolt_cover_case" / "case.yaml"


def _study(tmp_path: Path, study_id: str = "b04study") -> Path:
    study = tmp_path / "study"
    (study / "runs").mkdir(parents=True, exist_ok=True)
    (study / "study.json").write_text(
        json.dumps({"schema_version": "1.0", "study_id": study_id, "runs": []}),
        encoding="utf-8",
    )
    return study


def _write_failed_manifest(study: Path, *, case_id: str, run_id: str) -> Path:
    run_dir = study / "runs" / case_id / run_id
    (run_dir / "input").mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "case_id": case_id,
        "run_id": run_id,
        "created_at": "2026-12-30T00:00:00.000000Z",
        "updated_at": "2026-12-30T00:00:01.000000Z",
        "operator": "cae-auto pipeline",
        "tool_name": "cae-auto",
        "tool_version": "1.3.10",
        "inputs": [
            {"role": "case", "path": "input/case_snapshot.yaml", "sha256": "a" * 64, "size_bytes": 1},
            {"role": "model", "path": "input/model.step", "sha256": "b" * 64, "size_bytes": 1},
            {"role": "inventory", "path": "input/inventory_snapshot.json", "sha256": "c" * 64, "size_bytes": 1},
        ],
        "solver_environment": {"awp_root252": "C:/ANSYS/v252", "package_versions": []},
        "stages": [],
        "final_status": "failed",
        "source_revision": {"git_head": "abc", "git_dirty": True},
    }
    (run_dir / "run_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return run_dir


def test_exception_failed_run_is_registered_from_manifest(tmp_path: Path) -> None:
    study = _study(tmp_path)
    run_dir = _write_failed_manifest(study, case_id="case1", run_id="r01")
    manifest_before = (run_dir / "run_manifest.json").read_bytes()

    result = cli._register_failed_study_run(
        study,
        case_yaml=STATIC_CASE,
        run_id="r01",
        run_root=study / "runs",
        error="TimeoutError: solver lease timeout while waiting",
    )
    assert result["status"] == "recorded"
    data = load_study(study)
    record = data["runs"][0]
    assert record["run_id"] == "r01"
    assert record["status"] == "failed"
    assert record["error"].startswith("TimeoutError")
    assert record["case_sha256"] == "a" * 64
    assert record["model_sha256"] == "b" * 64
    assert record["inventory_sha256"] == "c" * 64
    assert record["source_identity"] == {"git_head": "abc", "git_dirty": True}
    assert record["retryable"] is True
    assert "新的 run-id" in record["next_step"]
    # failed evidence directory is preserved untouched
    assert run_dir.is_dir()
    assert (run_dir / "run_manifest.json").read_bytes() == manifest_before


def test_cli_exception_registers_failed_run_and_study_status_sees_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    study = _study(tmp_path, "b04cli")
    case_id = load_case_file(BOLT_CASE).case.case_id

    def fake_run_case(case_yaml, *, run_id, **kwargs):
        run_dir = study / "runs" / case_id / run_id
        (run_dir / "input").mkdir(parents=True)
        _write_failed_manifest(study, case_id=case_id, run_id=run_id)
        raise TimeoutError("solver lease timeout: solver busy")

    monkeypatch.setattr(cli, "run_case", fake_run_case)
    rc = cli.main(["run-case", str(BOLT_CASE), "--run-id", "r-leaseto", "--study", str(study)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["status"] == "failed"
    assert out["study_record"]["status"] == "recorded"

    status = study_status(study)
    runs = [item for item in status["runs"] if item["run_id"] == "r-leaseto"]
    assert len(runs) == 1
    assert runs[0]["status"] == "failed"
    assert runs[0]["stale"] is True  # no geometry binding in minimal study
    assert status["unregistered_runs"] == []



def test_study_status_scans_unregistered_manifests(tmp_path: Path) -> None:
    study = _study(tmp_path)
    _write_failed_manifest(study, case_id="case1", run_id="orphan01")
    status = study_status(study)
    assert status["unregistered_runs"]
    orphan = status["unregistered_runs"][0]
    assert orphan["run_id"] == "orphan01"
    assert orphan["final_status"] == "failed"
    assert orphan["registered"] is False
    assert "未登记" in status["next_step"]

    record_run(
        study,
        run_id="orphan01",
        kind="run-case",
        run_dir=study / "runs" / "case1" / "orphan01",
        status="failed",
        error="registered later",
    )
    status = study_status(study)
    assert status["unregistered_runs"] == []


def test_occupied_run_id_message_is_clear_and_old_manifest_is_kept(
    tmp_path: Path,
) -> None:
    case = load_case_file(STATIC_CASE).case
    run_root = tmp_path / "runs"
    existing = run_root / case.case_id / "dup01"
    existing.mkdir(parents=True)
    old_manifest = existing / "run_manifest.json"
    old_manifest.write_text('{"marker": "old"}\n', encoding="utf-8")
    with pytest.raises(FileExistsError, match="新的 --run-id"):
        run_case(
            STATIC_CASE,
            run_id="dup01",
            inventory_path=STATIC_INV,
            run_root=run_root,
        )
    assert old_manifest.read_text(encoding="utf-8") == '{"marker": "old"}\n'
