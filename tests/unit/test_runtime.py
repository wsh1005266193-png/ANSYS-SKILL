from __future__ import annotations

import json
import os
import socket
import subprocess
import types
from pathlib import Path

import pytest

from cae_auto.ansys import runtime, workbench_batch
from cae_auto.ansys.runtime import (
    SolverBusyError,
    SolverLease,
    find_ansys_root,
    workbench_batch_launch,
    workbench_executable,
)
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


def _read_lock(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _install_fake_lease(monkeypatch: pytest.MonkeyPatch) -> list:
    leases: list = []

    class FakeLease:
        def __init__(
            self,
            holder: str,
            *,
            lock_path: str | Path | None = None,
            timeout_s: float = 600.0,
            poll_s: float = 1.0,
        ) -> None:
            self.holder = holder
            self.lock_path = lock_path
            self.timeout_s = timeout_s
            self.poll_s = poll_s
            self.entered = False
            self.exited = False
            self.exit_exc: BaseException | None = None
            leases.append(self)

        def __enter__(self) -> "FakeLease":
            self.entered = True
            return self

        def __exit__(self, exc_type, exc, tb) -> bool:
            self.exited = True
            self.exit_exc = exc
            return False

    monkeypatch.setattr(workbench_batch, "SolverLease", FakeLease)
    return leases


class _Clock:
    def __init__(self, values: list[float]) -> None:
        self._values = list(values)

    def __call__(self) -> float:
        if not self._values:
            raise AssertionError("unexpected extra time.monotonic() call")
        return self._values.pop(0)


def _fake_subprocess(popen, run) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        TimeoutExpired=subprocess.TimeoutExpired,
        DEVNULL=subprocess.DEVNULL,
        CREATE_NO_WINDOW=0,
        Popen=popen,
        run=run,
    )


def test_solver_lease_payload_contains_token_and_release_requires_match(tmp_path: Path) -> None:
    lock = tmp_path / "solver.lock"
    lease = SolverLease("owner", lock_path=lock, timeout_s=0.2, poll_s=0.01)
    lease.acquire()
    payload = _read_lock(lock)
    assert isinstance(payload["token"], str)
    assert len(payload["token"]) == 32
    assert lease.token == payload["token"]

    replacement = {
        "holder": "other",
        "pid": 12345,
        "host": socket.gethostname(),
        "acquired_utc": "2026-01-01T00:00:00+00:00",
        "token": "other-token",
    }
    lock.write_text(json.dumps(replacement), encoding="utf-8")
    lease.release()
    assert _read_lock(lock) == replacement
    lock.unlink()


def test_solver_lease_release_tolerates_missing_lock(tmp_path: Path) -> None:
    lock = tmp_path / "solver.lock"
    lease = SolverLease("owner", lock_path=lock, timeout_s=0.05, poll_s=0.01)
    lease.acquire()
    lock.unlink()
    lease.release()
    assert not lock.exists()


def test_solver_lease_reclaims_stale_lock_from_dead_local_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "solver.lock"
    stale = {
        "holder": "dead",
        "pid": 424242,
        "host": socket.gethostname(),
        "acquired_utc": "2026-01-01T00:00:00+00:00",
        "token": "stale-token",
    }
    lock.write_text(json.dumps(stale), encoding="utf-8")
    checked: list[int] = []

    def fake_pid_alive(pid: int) -> bool:
        checked.append(pid)
        return False

    monkeypatch.setattr(runtime, "_pid_alive", fake_pid_alive)
    lease = SolverLease("fresh", lock_path=lock, timeout_s=0.2, poll_s=0.01)
    lease.acquire()
    try:
        payload = _read_lock(lock)
        assert payload["holder"] == "fresh"
        assert payload["token"] == lease.token
        assert payload["token"] != "stale-token"
        assert 424242 in checked
    finally:
        lease.release()
    assert not lock.exists()


def test_solver_lease_waits_for_live_pid_and_keeps_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "solver.lock"
    active = {
        "holder": "active-holder",
        "pid": 424242,
        "host": socket.gethostname(),
        "token": "active-token",
    }
    content = json.dumps(active)
    lock.write_text(content, encoding="utf-8")
    monkeypatch.setattr(runtime, "_pid_alive", lambda pid: True)
    with pytest.raises(SolverBusyError, match="active-holder"):
        SolverLease("waiter", lock_path=lock, timeout_s=0.05, poll_s=0.01).acquire()
    assert lock.read_text(encoding="utf-8") == content


def test_solver_lease_does_not_reap_unparseable_or_remote_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "solver.lock"
    monkeypatch.setattr(runtime, "_pid_alive", lambda pid: False)
    contents = [
        "not json",
        json.dumps(
            {
                "holder": "remote",
                "pid": 424242,
                "host": f"{socket.gethostname()}-elsewhere",
                "token": "remote-token",
            }
        ),
    ]
    for content in contents:
        lock.write_text(content, encoding="utf-8")
        with pytest.raises(SolverBusyError, match="占用者"):
            SolverLease("waiter", lock_path=lock, timeout_s=0.03, poll_s=0.01).acquire()
        assert lock.read_text(encoding="utf-8") == content
    lock.unlink()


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


def test_workbench_journal_fails_when_readback_results_missing(tmp_path: Path) -> None:
    journal = render_workbench_journal(
        tmp_path / "round", template="Static Structural", geometry_file=tmp_path / "model.stp"
    )
    warning = 'if not wait_for(os.path.join(ROUND_DIR, "results_after_update.json"), SETUP_TIMEOUT_S):'
    failure = 'raise RuntimeError("readback results_after_update.json not written within SETUP_TIMEOUT_S")'
    assert warning in journal
    assert failure in journal
    assert journal.index(warning) < journal.index(failure)
    assert journal.index(failure) < journal.index('write_text(os.path.join(ROUND_DIR, "DONE"), "ok")')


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


def test_runner_shares_lock_wait_in_total_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    leases = _install_fake_lease(monkeypatch)
    monkeypatch.setattr(workbench_batch, "workbench_executable", lambda version="252": tmp_path / "RunWB2.exe")
    monkeypatch.setattr(workbench_batch, "time", types.SimpleNamespace(monotonic=_Clock([100.0, 100.0, 100.0, 111.0, 111.0])))

    popen_calls: list = []

    def fake_popen(*args, **kwargs):
        popen_calls.append((args, kwargs))
        raise AssertionError("Popen must not be called when the budget is exhausted")

    monkeypatch.setattr(workbench_batch, "subprocess", _fake_subprocess(fake_popen, lambda *a, **k: None))
    with pytest.raises(TimeoutError, match="超时预算"):
        run_workbench_mechanical_batch(
            tmp_path / "round",
            template="Static Structural",
            geometry_file=geom,
            mech_setup_script="pass\n",
            timeout_s=10,
        )
    assert popen_calls == []
    assert len(leases) == 1
    lease = leases[0]
    assert lease.timeout_s == pytest.approx(10.0)
    assert lease.entered and lease.exited
    assert isinstance(lease.exit_exc, TimeoutError)


def test_runner_process_wait_uses_remaining_budget_and_taskkill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    leases = _install_fake_lease(monkeypatch)
    monkeypatch.setattr(workbench_batch, "workbench_executable", lambda version="252": tmp_path / "RunWB2.exe")
    monkeypatch.setattr(
        workbench_batch, "time", types.SimpleNamespace(monotonic=_Clock([200.0, 200.0, 200.0, 200.0, 202.0, 202.5, 202.5]))
    )

    waits: list[float | None] = []

    class FakeProc:
        pid = 4321

        def __init__(self) -> None:
            self.kill_calls = 0

        def wait(self, timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                raise subprocess.TimeoutExpired(["RunWB2.exe"], timeout)
            return 9

        def kill(self) -> None:
            self.kill_calls += 1

    proc = FakeProc()
    popen_calls: list = []

    def fake_popen(args, **kwargs):
        popen_calls.append(args)
        return proc

    run_calls: list = []

    def fake_run(args, **kwargs):
        run_calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(workbench_batch, "subprocess", _fake_subprocess(fake_popen, fake_run))
    result = run_workbench_mechanical_batch(
        tmp_path / "round",
        template="Static Structural",
        geometry_file=geom,
        mech_setup_script="pass\n",
        timeout_s=10,
    )
    assert len(popen_calls) == 1
    assert waits[0] == pytest.approx(8.0)
    assert waits[1] == 30
    assert proc.kill_calls == 0
    assert len(run_calls) == 1
    assert run_calls[0][0] == ["taskkill", "/PID", "4321", "/T", "/F"]
    assert run_calls[0][1]["check"] is False
    assert result.timed_out is True
    assert result.returncode == 9
    assert result.duration_s == pytest.approx(2.5)
    assert leases[0].exited and leases[0].exit_exc is None


def test_runner_kills_process_when_taskkill_wait_times_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    _install_fake_lease(monkeypatch)
    monkeypatch.setattr(workbench_batch, "workbench_executable", lambda version="252": tmp_path / "RunWB2.exe")
    monkeypatch.setattr(
        workbench_batch, "time", types.SimpleNamespace(monotonic=_Clock([300.0, 300.0, 300.0, 300.0, 301.0, 302.0, 302.0]))
    )
    waits: list[float | None] = []

    class FakeProc:
        pid = 4321

        def __init__(self) -> None:
            self.kill_calls = 0

        def wait(self, timeout=None):
            waits.append(timeout)
            if len(waits) < 3:
                raise subprocess.TimeoutExpired(["RunWB2.exe"], timeout)
            return 137

        def kill(self) -> None:
            self.kill_calls += 1

    proc = FakeProc()
    monkeypatch.setattr(
        workbench_batch,
        "subprocess",
        _fake_subprocess(lambda args, **kwargs: proc, lambda *a, **k: subprocess.CompletedProcess(a[0], 0)),
    )
    result = run_workbench_mechanical_batch(
        tmp_path / "round",
        template="Static Structural",
        geometry_file=geom,
        mech_setup_script="pass\n",
        timeout_s=10,
    )
    assert waits[0] == pytest.approx(9.0)
    assert waits[1] == 30
    assert waits[2] == 5
    assert proc.kill_calls == 1
    assert result.timed_out is True
    assert result.returncode == 137


def test_runner_raises_if_process_survives_kill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    leases = _install_fake_lease(monkeypatch)
    monkeypatch.setattr(workbench_batch, "workbench_executable", lambda version="252": tmp_path / "RunWB2.exe")
    monkeypatch.setattr(workbench_batch, "time", types.SimpleNamespace(monotonic=_Clock([400.0, 400.0, 400.0, 400.0, 401.0])))
    waits: list[float | None] = []

    class FakeProc:
        pid = 4321

        def __init__(self) -> None:
            self.kill_calls = 0

        def wait(self, timeout=None):
            waits.append(timeout)
            raise subprocess.TimeoutExpired(["RunWB2.exe"], timeout)

        def kill(self) -> None:
            self.kill_calls += 1

    proc = FakeProc()
    monkeypatch.setattr(
        workbench_batch,
        "subprocess",
        _fake_subprocess(lambda args, **kwargs: proc, lambda *a, **k: subprocess.CompletedProcess(a[0], 0)),
    )
    with pytest.raises(RuntimeError, match="仍未退出"):
        run_workbench_mechanical_batch(
            tmp_path / "round",
            template="Static Structural",
            geometry_file=geom,
            mech_setup_script="pass\n",
            timeout_s=10,
        )
    assert waits[0] == pytest.approx(9.0)
    assert waits[1] == 30
    assert waits[2] == 5
    assert proc.kill_calls == 1
    assert leases[0].exited
    assert isinstance(leases[0].exit_exc, RuntimeError)


def test_batch_launch_uses_ansys_fw_and_hidden_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "v252" / "Framework" / "bin" / "Win64"
    bindir.mkdir(parents=True)
    runwb2 = bindir / "RunWB2.exe"
    ansysfw = bindir / "AnsysFW.exe"
    runwb2.write_bytes(b"")
    ansysfw.write_bytes(b"")
    qt_bin = tmp_path / "v252" / "tp" / "qt" / "5.15.18" / "winx64" / "bin"
    qt_bin.mkdir(parents=True)
    monkeypatch.setenv("PATH", r"C:\Windows\System32")
    # ANS_CLR_HOST=Mono forces the framework onto the bundled Mono runtime,
    # where the ServerToClient IPC bootstrap fails with "Invalid port number 0"
    # and target.Update() cannot start the Mechanical editor (verified on the
    # real machine 2027-01-01). The launcher must never set or inherit it.
    monkeypatch.setenv("ANS_CLR_HOST", "Mono")

    exe, env = workbench_batch_launch(runwb2, version="252")

    assert exe == ansysfw
    assert env is not None
    assert env["AWP_ROOT252"] == str(tmp_path / "v252")
    assert env["IN_WB2"] == "1"
    assert "ANS_CLR_HOST" not in env
    assert "ANSYS_USE_QT" not in env
    assert "KMP_WARNINGS" not in env
    parts = env["PATH"].split(os.pathsep)
    assert parts[:2] == [str(bindir), str(qt_bin)]
    assert parts[-1] == r"C:\Windows\System32"


def test_batch_launch_falls_back_to_runwb2_without_ansys_fw(tmp_path: Path) -> None:
    runwb2 = tmp_path / "RunWB2.exe"
    runwb2.write_bytes(b"")

    exe, env = workbench_batch_launch(runwb2)

    assert exe == runwb2
    assert env is None


def test_runner_launches_ansys_fw_directly_with_hidden_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    bindir = tmp_path / "v252" / "Framework" / "bin" / "Win64"
    bindir.mkdir(parents=True)
    runwb2 = bindir / "RunWB2.exe"
    ansysfw = bindir / "AnsysFW.exe"
    runwb2.write_bytes(b"")
    ansysfw.write_bytes(b"")
    _install_fake_lease(monkeypatch)
    monkeypatch.setattr(workbench_batch, "workbench_executable", lambda version="252": runwb2)

    captured: dict = {}

    class FakeProc:
        pid = 4321

        def wait(self, timeout=None):
            return 0

    def fake_popen(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return FakeProc()

    monkeypatch.setattr(
        workbench_batch,
        "subprocess",
        _fake_subprocess(
            fake_popen,
            lambda *a, **k: subprocess.CompletedProcess(a[0], 0),
        ),
    )
    result = run_workbench_mechanical_batch(
        tmp_path / "round",
        template="Static Structural",
        geometry_file=geom,
        mech_setup_script="pass\n",
        timeout_s=10,
    )

    assert result.returncode == 0
    assert captured["args"] == [
        str(ansysfw),
        "-B",
        "-R",
        str(tmp_path / "round" / "journal.wbjn"),
    ]
    assert captured["kwargs"]["env"]["IN_WB2"] == "1"
    assert captured["kwargs"]["env"]["AWP_ROOT252"] == str(tmp_path / "v252")


def test_installed_v252_paths_are_discoverable() -> None:
    root = find_ansys_root("252")
    assert root.is_dir()
    exe = workbench_executable("252")
    assert exe.name.lower() == "runwb2.exe"
    assert exe.is_file()
