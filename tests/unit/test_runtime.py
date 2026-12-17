from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.ansys.runtime import SolverBusyError, SolverLease, find_ansys_root, workbench_executable
from cae_auto.ansys.workbench_batch import render_workbench_journal, run_workbench_mechanical_batch


def test_solver_lease_is_exclusive_and_releasable(tmp_path: Path) -> None:
    lock = tmp_path / "solver.lock"
    first = SolverLease("first", lock_path=lock, timeout_s=0.2, poll_s=0.02)
    first.acquire()
    assert lock.is_file()
    assert '"holder": "first"' in lock.read_text(encoding="utf-8")
    with pytest.raises(SolverBusyError, match="first"):
        SolverLease("second", lock_path=lock, timeout_s=0.05, poll_s=0.01).acquire()
    first.release()
    assert not lock.exists()
    with SolverLease("third", lock_path=lock, timeout_s=0.05, poll_s=0.01):
        assert lock.is_file()
    assert not lock.exists()


def test_workbench_journal_is_ascii_and_contains_dynamic_paths(tmp_path: Path) -> None:
    round_dir = tmp_path / "round"
    geom = tmp_path / "model.stp"
    journal = render_workbench_journal(round_dir, template="Static Structural", geometry_file=geom)
    assert journal.isascii()
    assert json.dumps(str(round_dir.resolve())) in journal
    assert "Static Structural" in journal
    assert "CreateSharesConnection" in journal
    assert "SendCommand" in journal
    assert "if True:" in journal
    inventory_journal = render_workbench_journal(
        round_dir, template="Static Structural", geometry_file=geom, finalize_update=False
    )
    assert "if False:" in inventory_journal
    with pytest.raises(ValueError, match="ASCII"):
        render_workbench_journal(tmp_path / "中文", template="Static Structural", geometry_file=geom)


def test_runner_rejects_existing_round_without_launching(tmp_path: Path) -> None:
    existing = tmp_path / "r01"
    existing.mkdir()
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    with pytest.raises(FileExistsError):
        run_workbench_mechanical_batch(
            existing,
            template="Static Structural",
            geometry_file=geom,
            mech_setup_script="pass\n",
        )


def test_runner_rejects_non_ascii_run_dir_before_launch(tmp_path: Path) -> None:
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    with pytest.raises(ValueError, match="ASCII"):
        run_workbench_mechanical_batch(
            tmp_path / "中文run",
            template="Static Structural",
            geometry_file=geom,
            mech_setup_script="pass\n",
        )


def test_installed_v252_paths_are_discoverable() -> None:
    root = find_ansys_root("252")
    assert root.is_dir()
    exe = workbench_executable("252")
    assert exe.name.lower() == "runwb2.exe"
    assert exe.is_file()
