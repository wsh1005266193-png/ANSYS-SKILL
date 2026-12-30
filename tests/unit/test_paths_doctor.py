"""E3 path centralization, env overrides and doctor (offline)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from cae_auto import cli, paths, pipeline
from cae_auto.ansys.runtime import SolverLease
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "cases" / "_benchmarks"


def test_paths_legacy_fallback_and_env_overrides(tmp_path: Path, monkeypatch) -> None:
    for name in (
        paths.ENV_RUN_ROOT,
        paths.ENV_STUDY_ROOT,
        paths.ENV_MESH_RUN_ROOT,
        paths.ENV_LOCK_PATH,
    ):
        monkeypatch.delenv(name, raising=False)
    assert paths.get_run_root() == Path(paths.LEGACY_RUN_ROOT)
    assert paths.get_study_root() == Path(paths.LEGACY_STUDY_ROOT)
    assert paths.get_mesh_run_root() == Path(paths.LEGACY_MESH_RUN_ROOT)
    assert paths.get_lock_path() == Path(paths.LEGACY_LOCK_PATH)
    # Whitespace-only env values fall back to the legacy path.
    monkeypatch.setenv(paths.ENV_RUN_ROOT, "   ")
    assert paths.get_run_root() == Path(paths.LEGACY_RUN_ROOT)

    monkeypatch.setenv(paths.ENV_RUN_ROOT, str(tmp_path / "runs"))
    monkeypatch.setenv(paths.ENV_STUDY_ROOT, str(tmp_path / "studies"))
    monkeypatch.setenv(paths.ENV_MESH_RUN_ROOT, str(tmp_path / "mesh"))
    monkeypatch.setenv(paths.ENV_LOCK_PATH, str(tmp_path / "solver.lock"))
    assert paths.get_run_root() == tmp_path / "runs"
    assert paths.get_study_root() == tmp_path / "studies"
    assert paths.get_mesh_run_root() == tmp_path / "mesh"
    assert paths.get_lock_path() == tmp_path / "solver.lock"


def test_solver_lease_default_lock_uses_env(tmp_path: Path, monkeypatch) -> None:
    lock = tmp_path / "locks" / "solver.lock"
    monkeypatch.setenv(paths.ENV_LOCK_PATH, str(lock))
    lease = SolverLease("tester", timeout_s=1.0, poll_s=0.01)
    assert lease.lock_path == lock
    with lease:
        assert lock.is_file()
    assert not lock.exists()


def test_check_environment_offline_reports_ansys_unverified(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv(paths.ENV_RUN_ROOT, str(tmp_path / "runs"))
    monkeypatch.setenv(paths.ENV_STUDY_ROOT, str(tmp_path / "studies"))
    monkeypatch.setenv(paths.ENV_MESH_RUN_ROOT, str(tmp_path / "mesh"))
    monkeypatch.setenv(paths.ENV_LOCK_PATH, str(tmp_path / "mesh" / ".lock"))
    monkeypatch.delenv("AWP_ROOT252", raising=False)
    checks = paths.check_environment()
    by_name = {item["name"]: item for item in checks}
    assert by_name["python"]["status"] == "ok"
    assert by_name["dependency:pydantic"]["status"] == "ok"
    assert by_name["dependency:PyYAML"]["status"] == "ok"
    assert by_name["ansys:awp_root252"]["status"] == "unverified"
    assert by_name["ansys:runwb2"]["status"] == "unverified"
    assert by_name["path:run_root"]["status"] == "ok"
    assert by_name["path:study_root"]["status"] == "ok"
    assert by_name["path:mesh_run_root"]["status"] == "ok"
    assert by_name["path:solver_lock"]["status"] == "ok"
    summary = paths.doctor_summary(checks)
    assert summary["offline_capable"] is True
    assert summary["ansys_verified"] is False


def test_doctor_cli_json_and_markdown_never_fail_without_ansys(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.setenv(paths.ENV_RUN_ROOT, str(tmp_path / "runs"))
    monkeypatch.setenv(paths.ENV_STUDY_ROOT, str(tmp_path / "studies"))
    monkeypatch.setenv(paths.ENV_MESH_RUN_ROOT, str(tmp_path / "mesh"))
    monkeypatch.setenv(paths.ENV_LOCK_PATH, str(tmp_path / "mesh" / ".lock"))
    monkeypatch.delenv("AWP_ROOT252", raising=False)
    rc = cli.main(["doctor"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["status"] in ("ok", "warnings")
    names = {item["name"] for item in payload["checks"]}
    assert "ansys:awp_root252" in names
    assert "path:run_root" in names
    assert payload["summary"]["ansys_verified"] is False

    rc_md = cli.main(["doctor", "--format", "markdown"])
    text = capsys.readouterr().out
    assert rc_md == 0
    assert "# Environment Doctor" in text
    assert "`ansys:awp_root252`" in text


def _fake_static_runner(raw: dict[str, Any], after: dict[str, Any]):
    def fake_runner(run_dir: Any, **kwargs: Any) -> WorkbenchBatchResult:
        directory = Path(run_dir)
        directory.mkdir(parents=True, exist_ok=True)
        input_dir = directory / "input"
        input_dir.mkdir(exist_ok=True)
        shutil.copy2(kwargs["geometry_file"], input_dir / "model.stp")
        for name, content in {
            "journal.wbjn": "# fake journal",
            "unit_sync.py": "# fake unit sync",
            "unit_system.txt": "requested=StandardNMM\nafter=StandardNMM\n",
            "mech_setup.py": "# fake setup",
            "DONE": "ok",
            "results.json": json.dumps(raw),
            "results_after_update.json": json.dumps(after),
        }.items():
            (directory / name).write_text(content, encoding="utf-8")
        return WorkbenchBatchResult(
            returncode=0,
            timed_out=False,
            duration_s=0.1,
            round_dir=str(directory),
            done=True,
            failed_marker=False,
            journal_log="",
            stdout_path="",
            stderr_path="",
        )

    return fake_runner


def test_run_case_default_run_root_reads_env_at_call_time(
    tmp_path: Path, monkeypatch
) -> None:
    env_root = tmp_path / "env-runs"
    monkeypatch.setenv(paths.ENV_RUN_ROOT, str(env_root))
    monkeypatch.setenv("AWP_ROOT252", "C:/fake-ansys")
    monkeypatch.setattr(paths, "get_run_root", paths.get_run_root)  # keep call-time read
    raw = {
        "setup_complete": "1",
        "max_total_deformation": "1.0E-6 [m]",
        "max_equivalent_stress": "1.0E6 [Pa]",
        "reaction_total": "10 [N]",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "material_mode": "modified_single_material_in_place",
    }
    after = {
        "readback_status": "OK",
        "analysis_state": "Solved",
        "solution_state": "Solved",
        "results": [
            {"kind": "TotalDeformation", "maximum": "1.0E-6 [m]"},
            {"kind": "EquivalentStress", "maximum": "1.0E6 [Pa]"},
            {"kind": "ForceReaction", "Total": "10 [N]"},
        ],
    }
    monkeypatch.setattr(
        pipeline,
        "run_workbench_mechanical_batch",
        _fake_static_runner(raw, after),
    )
    outcome = pipeline.run_case(
        BENCH / "cantilever_static" / "case.yaml",
        run_id="envroot01",
        inventory_path=BENCH / "cantilever_static" / "observed_inventory.json",
    )
    assert outcome.status == "succeeded"
    expected = (env_root / "cantilever_static" / "envroot01").resolve()
    assert Path(outcome.run_dir) == expected
    assert (expected / "results.json").is_file()
    assert (expected / "run_manifest.json").is_file()


def test_defaults_yaml_documents_env_overrides() -> None:
    defaults = yaml.safe_load((REPO / "config" / "defaults.yaml").read_text(encoding="utf-8"))
    overrides = defaults["solver"]["env_overrides"]
    assert overrides == {
        "run_root": "CAE_AUTO_RUN_ROOT",
        "study_root": "CAE_AUTO_STUDY_ROOT",
        "mesh_run_root": "CAE_AUTO_MESH_RUN_ROOT",
        "lock_file": "CAE_AUTO_LOCK_FILE",
    }
    assert "not loaded by runtime code" in defaults["solver"]["note"]


def test_check_environment_treats_existing_lock_file_as_writable(
    tmp_path: Path, monkeypatch
) -> None:
    lock = tmp_path / "solver.lock"
    lock.write_text("1 pid\n", encoding="ascii")
    monkeypatch.setenv(paths.ENV_RUN_ROOT, str(tmp_path / "runs"))
    monkeypatch.setenv(paths.ENV_STUDY_ROOT, str(tmp_path / "studies"))
    monkeypatch.setenv(paths.ENV_MESH_RUN_ROOT, str(tmp_path / "mesh"))
    monkeypatch.setenv(paths.ENV_LOCK_PATH, str(lock))
    monkeypatch.delenv("AWP_ROOT252", raising=False)
    checks = paths.check_environment()
    by_name = {item["name"]: item for item in checks}
    assert by_name["path:solver_lock"]["status"] == "ok"
    assert "lock_exists=True" in by_name["path:solver_lock"]["detail"]
