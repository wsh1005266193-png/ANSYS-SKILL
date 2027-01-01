"""Local solver lease and ANSYS executable discovery."""

from __future__ import annotations

import json
import math
import os
import socket
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from cae_auto.paths import get_lock_path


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
        lock_path: str | Path | None = None,
        timeout_s: float = 600.0,
        poll_s: float = 1.0,
        corrupt_stale_s: float = 600.0,
    ) -> None:
        if (
            isinstance(corrupt_stale_s, bool)
            or not isinstance(corrupt_stale_s, (int, float))
            or not math.isfinite(float(corrupt_stale_s))
            or float(corrupt_stale_s) < 0.0
        ):
            raise ValueError(f"corrupt_stale_s 必须是非负有限数，实际 {corrupt_stale_s!r}")
        self.holder = holder
        self.lock_path = Path(get_lock_path() if lock_path is None else lock_path)
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self.corrupt_stale_s = float(corrupt_stale_s)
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
            busy = False
            tmp_path = self.lock_path.with_name(
                f".{self.lock_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            try:
                with open(tmp_path, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                try:
                    # 硬链接原子发布完整内容，避免“空的半写锁文件”阻塞后续运行。
                    os.link(tmp_path, self.lock_path)
                    self._owned = True
                    return
                except FileExistsError:
                    busy = True
                except OSError:
                    # 文件系统不支持硬链接时退回 O_EXCL 创建（兼容旧行为）。
                    try:
                        fd = os.open(
                            self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY
                        )
                    except FileExistsError:
                        busy = True
                    else:
                        with os.fdopen(fd, "w", encoding="utf-8") as handle:
                            handle.write(payload)
                        self._owned = True
                        return
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if busy:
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

    def _reap_stale_lock(self, hostname: str) -> bool:
        """Remove a lock only when it is still the same stale content we read.

        Corrupt/unparseable locks (e.g. a crash left a half-written JSON file)
        are reclaimed only after their mtime is older than ``corrupt_stale_s``;
        fresh corrupt locks are left alone so a live writer is never raced.
        """
        try:
            raw_bytes = self.lock_path.read_bytes()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        try:
            raw = raw_bytes.decode("utf-8")
            payload = json.loads(raw)
        except (UnicodeDecodeError, ValueError):
            return self._reap_corrupt_lock(raw_bytes)
        if not isinstance(payload, dict):
            return self._reap_corrupt_lock(raw_bytes)
        host = payload.get("host")
        if not isinstance(host, str) or not host:
            return self._reap_corrupt_lock(raw_bytes)
        if host != hostname:
            return False
        pid = payload.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return self._reap_corrupt_lock(raw_bytes)
        if _pid_alive(pid):
            return False
        return self._unlink_if_unchanged(raw_bytes)

    def _corrupt_lock_is_stale(self) -> bool:
        try:
            mtime = self.lock_path.stat().st_mtime
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return (time.time() - mtime) >= self.corrupt_stale_s

    def _reap_corrupt_lock(self, raw_bytes: bytes) -> bool:
        if not self._corrupt_lock_is_stale():
            return False
        return self._unlink_if_unchanged(raw_bytes)

    def _unlink_if_unchanged(self, expected: bytes) -> bool:
        """Unlink only if the lock still holds ``expected``.

        Portable stdlib has no atomic compare-and-unlink, so the file is
        re-read immediately before unlink to keep the TOCTOU window minimal.
        """
        try:
            current = self.lock_path.read_bytes()
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if current != expected:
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
                raw_bytes = self.lock_path.read_bytes()
            except (OSError, ValueError):
                return
            try:
                raw = raw_bytes.decode("utf-8")
                payload = json.loads(raw)
            except (UnicodeDecodeError, ValueError):
                return
            if not isinstance(payload, dict) or payload.get("token") != self.token:
                return
            try:
                current = self.lock_path.read_bytes()
            except (OSError, ValueError):
                return
            if current != raw_bytes:
                return
            try:
                self.lock_path.unlink()
            except FileNotFoundError:
                return
            except OSError:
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


def workbench_batch_launch(
    executable: str | Path, *, version: str = "252"
) -> tuple[Path, dict[str, str] | None]:
    """Resolve the hidden-console batch launcher and its environment.

    In ANSYS v252, ``RunWB2.exe`` re-launches ``AnsysFW.exe`` through the
    Windows Terminal console host even when the parent process is started with
    ``CREATE_NO_WINDOW``; the visible console is titled with the AnsysFW.exe
    path and pops up on the desktop.  The official ``runwb2.bat`` invokes
    ``AnsysFW.exe`` directly after setting ``AWP_ROOT<version>``, ``IN_WB2``
    and the framing tool PATH entries.  Mirror exactly that environment and
    launch ``AnsysFW.exe`` directly so ``CREATE_NO_WINDOW`` keeps the batch
    console hidden.  Nonexistent paths (including unit-test doubles) fall back
    to the supplied executable unchanged.

    Do NOT set ``ANS_CLR_HOST``: ``RunWB2.exe`` only forces ``Mono`` when
    ``mscoree`` (.NET Framework) is missing and it must fall back to the
    bundled Mono runtime.  Forcing ``ANS_CLR_HOST=Mono`` on a .NET-capable
    machine makes the framework run under Mono, where the
    ``Ans.IPC.Remoting.Server.ServerToClientConnection`` bootstrap fails with
    ``Invalid port number 0`` and ``target.Update()`` aborts with
    "无法启动Mechanical编辑器" (verified on-machine 2027-01-01: direct launch
    without ``ANS_CLR_HOST`` passes, with it fails; ``ANSYS_USE_QT`` and
    ``KMP_WARNINGS`` are likewise not set by ``runwb2.bat`` and are not
    required).
    """
    candidate = Path(executable)
    framework_exe = candidate.with_name("AnsysFW.exe")
    if not framework_exe.is_file():
        return candidate, None
    try:
        ansys_root = candidate.parents[3]
    except IndexError:
        return candidate, None
    env = os.environ.copy()
    env[f"AWP_ROOT{version}"] = str(ansys_root)
    env["IN_WB2"] = "1"
    bindir = candidate.parent
    tool_paths = [
        bindir,
        ansys_root / "tp" / "IntelCompiler" / "2023.1.0" / "winx64",
        ansys_root / "tp" / "IntelMKL" / "2024.2.3" / "winx64",
        ansys_root / "tp" / "hdf5" / "winx64",
        ansys_root / "tp" / "qt" / "5.15.18" / "winx64" / "bin",
    ]
    existing_path = env.get("PATH", "")
    path_parts = [str(p) for p in tool_paths if p.is_dir()]
    if existing_path:
        path_parts.append(existing_path)
    env["PATH"] = os.pathsep.join(path_parts)
    env.pop("ANS_CLR_HOST", None)
    return framework_exe, env


def launch_workbench_interactive(project_path: str | Path, *, version: str = "252") -> int:
    """以交互 GUI 方式打开 Workbench 工程（不占求解租约、不等待退出），返回进程 pid。

    v252 实测：``RunWB2.exe -F <project.wbpj>`` 打开项目页（原理图，不自动进
    Mechanical）；GUI 会创建 ``proj_files/.lock`` 并独占 ``.wbpj``，正常关闭窗口
    （Ctrl+S 保存后关闭）会释放锁与进程。
    """
    project = Path(project_path).expanduser().resolve()
    if not project.is_file():
        raise FileNotFoundError(f"Workbench 工程不存在: {project}")
    exe = workbench_executable(version)
    kwargs: dict[str, object] = {
        "cwd": str(project.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
    proc = subprocess.Popen([str(exe), "-F", str(project)], **kwargs)
    return int(proc.pid)
