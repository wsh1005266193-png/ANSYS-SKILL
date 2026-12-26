"""M-10：standalone 路径在租约失败/未启动 Workbench 前失败时清理 scaffold，且不影响 input_prepared=True。"""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from cae_auto.ansys import workbench_batch
from cae_auto.ansys.runtime import SolverBusyError
from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch

ROOT = Path(__file__).resolve().parents[2]
GEOMETRY = ROOT / "cases" / "_benchmarks" / "rv_case" / "input" / "Cantilever.stp"


class _FakeLease:
    instances: list["_FakeLease"] = []
    mode = "busy"  # busy | slow_acquire | ok

    def __init__(self, holder: str, *, timeout_s: float = 0.0, **kwargs: Any) -> None:
        self.holder = holder
        self.timeout_s = timeout_s
        self.acquired = False
        self.released = False
        _FakeLease.instances.append(self)

    def acquire(self) -> None:
        if _FakeLease.mode == "busy":
            raise SolverBusyError("等待租约超时（测试模拟）")
        if _FakeLease.mode == "slow_acquire":
            time.sleep(1.1)
        self.acquired = True

    def release(self) -> None:
        self.released = True

    def __enter__(self) -> "_FakeLease":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()


class _FakeProc:
    pid = 4242

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:  # pragma: no cover - 正常路径不会调用
        pass


@pytest.fixture(autouse=True)
def _reset_fake_lease(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeLease.instances = []
    _FakeLease.mode = "busy"
    monkeypatch.setattr(workbench_batch, "SolverLease", _FakeLease)
    monkeypatch.setattr(workbench_batch, "workbench_executable", lambda version: "fake-RunWB2.exe")


def _call(round_dir: Path, *, input_prepared: bool = False, timeout_s: int = 5) -> Any:
    return run_workbench_mechanical_batch(
        round_dir,
        template="Static Structural",
        geometry_file=GEOMETRY,
        mech_setup_script="# wp10 m10 test\n",
        timeout_s=timeout_s,
        setup_timeout_s=5,
        version="252",
        input_prepared=input_prepared,
    )


def test_standalone_lease_conflict_cleans_scaffold_and_releases(
    tmp_path: Path,
) -> None:
    round_dir = tmp_path / "round"
    with pytest.raises(SolverBusyError):
        _call(round_dir)
    assert not round_dir.exists(), "租约失败后不应残留 standalone scaffold"
    lease = _FakeLease.instances[-1]
    assert lease.acquired is False
    # __enter__ 获取失败时未持有锁，with 不会调用 __exit__，无需 release。
    assert lease.released is False


def test_prepared_lease_conflict_keeps_caller_staged_directory(tmp_path: Path) -> None:
    round_dir = tmp_path / "round"
    input_dir = round_dir / "input"
    input_dir.mkdir(parents=True)
    staged = input_dir / "Cantilever.stp"
    shutil.copy2(GEOMETRY, staged)
    with pytest.raises(SolverBusyError):
        _call(round_dir, input_prepared=True)
    assert staged.is_file(), "input_prepared=True 的调用方目录不得被删除"
    lease = _FakeLease.instances[-1]
    assert lease.acquired is False


def test_lease_acquired_but_deadline_exhausted_cleans_scaffold(tmp_path: Path) -> None:
    _FakeLease.mode = "slow_acquire"
    round_dir = tmp_path / "round"
    with pytest.raises(TimeoutError, match="未启动 Workbench"):
        _call(round_dir, timeout_s=1)
    assert not round_dir.exists()
    lease = _FakeLease.instances[-1]
    assert lease.acquired is True
    assert lease.released is True


def test_popen_failure_before_start_cleans_scaffold_and_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeLease.mode = "ok"

    def fail_popen(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("fake RunWB2 missing")

    monkeypatch.setattr(workbench_batch.subprocess, "Popen", fail_popen)
    round_dir = tmp_path / "round"
    with pytest.raises(FileNotFoundError):
        _call(round_dir)
    assert not round_dir.exists()
    lease = _FakeLease.instances[-1]
    assert lease.released is True


def test_success_path_keeps_round_dir_and_releases_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _FakeLease.mode = "ok"
    monkeypatch.setattr(workbench_batch.subprocess, "Popen", lambda *a, **k: _FakeProc())
    round_dir = tmp_path / "round"
    result = _call(round_dir)
    assert result.returncode == 0
    assert result.timed_out is False
    assert round_dir.is_dir()
    assert (round_dir / "mech_setup.py").is_file()
    assert (round_dir / "journal.wbjn").is_file()
    lease = _FakeLease.instances[-1]
    assert lease.released is True
