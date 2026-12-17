"""Local solver lease and ANSYS executable discovery."""

from __future__ import annotations

import json
import os
import socket
import time
from datetime import datetime, timezone
from pathlib import Path


class SolverBusyError(RuntimeError):
    """Raised when another CAE-AUTO solver run owns the local ANSYS lease."""


class SolverLease:
    """Single-host inter-process file lease; deliberately does not break live locks."""

    def __init__(
        self,
        holder: str,
        *,
        lock_path: str | Path = r"G:\ansys_work\.cae_auto_solver.lock",
        timeout_s: float = 600.0,
        poll_s: float = 1.0,
    ) -> None:
        self.holder = holder
        self.lock_path = Path(lock_path)
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self._owned = False

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_s
        payload = json.dumps(
            {
                "holder": self.holder,
                "pid": os.getpid(),
                "host": socket.gethostname(),
                "acquired_utc": datetime.now(timezone.utc).isoformat(),
            },
            ensure_ascii=False,
        )
        while True:
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if time.monotonic() >= deadline:
                    try:
                        owner = self.lock_path.read_text(encoding="utf-8")
                    except OSError:
                        owner = "<unreadable>"
                    raise SolverBusyError(
                        f"等待 {self.timeout_s:.0f}s 仍未取得 ANSYS 求解租约；占用者: {owner}"
                    ) from None
                time.sleep(self.poll_s)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            self._owned = True
            return

    def release(self) -> None:
        if self._owned:
            try:
                self.lock_path.unlink()
            finally:
                self._owned = False

    def __enter__(self) -> "SolverLease":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


def find_ansys_root(version: str = "252") -> Path:
    env_name = f"AWP_ROOT{version}"
    value = os.environ.get(env_name)
    if not value:
        raise RuntimeError(f"未设置 {env_name}，无法定位 ANSYS v{version}")
    root = Path(value)
    if not root.is_dir():
        raise FileNotFoundError(f"{env_name} 指向的目录不存在: {root}")
    return root


def workbench_executable(version: str = "252") -> Path:
    executable = find_ansys_root(version) / "Framework" / "bin" / "Win64" / "RunWB2.exe"
    if not executable.is_file():
        raise FileNotFoundError(f"RunWB2.exe 不存在: {executable}")
    return executable
