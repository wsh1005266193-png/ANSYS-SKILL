"""Local solver lease and ANSYS executable discovery."""

from __future__ import annotations

import json
import os
import socket
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path


class SolverBusyError(RuntimeError):
    """Raised when another CAE-AUTO solver run owns the local ANSYS lease."""


def _pid_alive(pid: int) -> bool:
    """Return whether a local PID exists; unknown errors conservatively count as alive."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        ERROR_INVALID_PARAMETER = 87
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        open_process = kernel32.OpenProcess
        open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        open_process.restype = wintypes.HANDLE
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        handle = open_process(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if handle:
            close_handle(handle)
            return True
        # ERROR_INVALID_PARAMETER 表示 PID 不存在；ERROR_ACCESS_DENIED 等无法确认的情况按存活处理。
        return ctypes.get_last_error() != ERROR_INVALID_PARAMETER
    import errno

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        return getattr(exc, "errno", None) != errno.ESRCH
    return True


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
        self.token: str | None = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_s
        hostname = socket.gethostname()
        while True:
            self.token = uuid.uuid4().hex
            payload = json.dumps(
                {
                    "holder": self.holder,
                    "pid": os.getpid(),
                    "host": hostname,
                    "acquired_utc": datetime.now(timezone.utc).isoformat(),
                    "token": self.token,
                },
                ensure_ascii=False,
            )
            try:
                fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._reap_stale_lock(hostname):
                    continue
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

    def _reap_stale_lock(self, hostname: str) -> bool:
        """Remove a lock only when it is still the same dead local-owner payload we read."""
        try:
            raw = self.lock_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return True
        except (OSError, UnicodeDecodeError):
            return False
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return False
        if not isinstance(payload, dict):
            return False
        pid = payload.get("pid")
        if payload.get("host") != hostname:
            return False
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return False
        if _pid_alive(pid):
            return False
        # unlink 前确认锁仍是同一份陈旧内容，避免误删其他进程刚重建的新锁。
        try:
            current = self.lock_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return True
        except (OSError, UnicodeDecodeError):
            return False
        if current != raw:
            return False
        try:
            self.lock_path.unlink()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def release(self) -> None:
        if not self._owned:
            return
        try:
            try:
                raw = self.lock_path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return
            payload = json.loads(raw)
            if not isinstance(payload, dict) or payload.get("token") != self.token:
                return
            try:
                self.lock_path.unlink()
            except FileNotFoundError:
                return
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
