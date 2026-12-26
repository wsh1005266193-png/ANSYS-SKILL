"""Generic Workbench batch transport.

Workbench IronPython (2.7) creates a project/system, imports geometry, links a
Mechanical model and sends an external Mechanical script. Numerical modeling
details live in the Mechanical script, not in this transport layer.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from ._iron_helpers import iron_string as _iron_string
from .runtime import SolverLease, workbench_executable
from .run_staging import write_runner_scripts


@dataclass(frozen=True)
class WorkbenchBatchResult:
    returncode: int | None
    timed_out: bool
    duration_s: float
    round_dir: str
    done: bool
    failed_marker: bool
    journal_log: str
    stdout_path: str
    stderr_path: str
    lease_wait_s: float = 0.0
    solver_exec_s: float = 0.0

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


def _terminate_process_tree(proc: subprocess.Popen) -> None:
    """Best-effort cross-platform termination of a Workbench child process tree."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError):
            pass


def substitute_run_tokens(
    text: str,
    *,
    round_dir: str | Path,
    geometry_file: str | Path,
) -> str:
    """Substitute ``@ROUND_DIR@`` / ``@GEOM_FILE@`` with safe IronPython literals.

    Uses :func:`_iron_string` (JSON string literal) so quotes, newlines and
    backslashes are escaped uniformly.  Legacy templates wrapping the token in
    ``r"..."`` are supported by replacing the whole literal; bare tokens are
    replaced with the quoted literal as well.
    """
    tokens = {
        "@ROUND_DIR@": _iron_string(round_dir),
        "@GEOM_FILE@": _iron_string(geometry_file),
    }
    result = text
    for token, literal in tokens.items():
        for quoted in (f'r"{token}"', f"r'{token}'", f'"{token}"', f"'{token}'"):
            result = result.replace(quoted, literal)
        result = result.replace(token, literal)
    return result


UNIT_SYNC_MARKER = "CAE-AUTO unit-system sync"
TARGET_UNIT_SYSTEM = "StandardNMM"  # mm, kg, N, s, mV, mA (user-preferred mm/kg/s UMS)


def render_unit_sync_script(round_dir: str | Path) -> str:
    """Return the Mechanical script that synchronizes the project unit system.

    v252 exposes ``ExtAPI.DataModel.Project.UnitSystem`` as a
    ``UserUnitSystemType`` enum; plain string assignment raises TypeError, so the
    enum member ``UserUnitSystemType.StandardNMM`` must be used.  The readback is
    written to ``<round_dir>/unit_system.txt`` for the journal/pipeline evidence.
    """
    path = Path(round_dir).resolve()
    if not str(path).isascii():
        raise ValueError(f"unit sync 路径必须为 ASCII: {path}")
    script = '''"""CAE-AUTO unit-system sync (IronPython 2.7)."""
import os

ROUND_DIR = @ROUND_DIR@
OUT_PATH = os.path.join(ROUND_DIR, "unit_system.txt")
try:
    proj = ExtAPI.DataModel.Project
    before = unicode(proj.UnitSystem)
    if before != "StandardNMM":
        proj.UnitSystem = UserUnitSystemType.StandardNMM
    after = unicode(proj.UnitSystem)
    text = "requested=StandardNMM\\nbefore=" + before + "\\nafter=" + after + "\\n"
except Exception as exc:
    text = "requested=StandardNMM\\nerror=" + repr(exc) + "\\n"
fh = open(OUT_PATH, "wb")
try:
    fh.write(text.encode("utf-8"))
finally:
    fh.close()
'''
    return script.replace("@ROUND_DIR@", _iron_string(path))


def render_workbench_journal(
    round_dir: Path,
    *,
    template: str,
    geometry_file: Path,
    setup_script_name: str = "mech_setup.py",
    readback_script_name: str | None = "mech_readback.py",
    setup_timeout_s: int = 240,
    finalize_update: bool = True,
) -> str:
    """Return a Workbench journal safe for IronPython 2.7 (ASCII only)."""
    rdir = _iron_string(round_dir.resolve())
    geom = _iron_string(geometry_file.resolve())
    tpl = _iron_string(template)
    setup_name = _iron_string(setup_script_name)
    readback_name = _iron_string(readback_script_name) if readback_script_name else "None"
    finalize_literal = "True" if finalize_update else "False"
    return f'''# CAE-AUTO generated Workbench journal. ASCII only for IronPython 2.7.
import json
import os
import time
import traceback

ROUND_DIR = {rdir}
PROJ_DIR = os.path.join(ROUND_DIR, "proj")
PROJ = os.path.join(PROJ_DIR, "proj.wbpj")
LOG = os.path.join(ROUND_DIR, "journal_log.txt")
GEOM_FILE = {geom}
TEMPLATE = {tpl}
SETUP_NAME = {setup_name}
READBACK_NAME = {readback_name}
SETUP_TIMEOUT_S = {int(setup_timeout_s)}


def log(text):
    try:
        fh = open(LOG, "a")
        fh.write((unicode(text) + u"\\n").encode("utf-8"))
        fh.close()
    except Exception:
        pass


def read_text(path):
    fh = open(path, "r")
    try:
        return fh.read()
    finally:
        fh.close()


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def wait_for(path, timeout_s):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if os.path.isfile(path):
            return True
        time.sleep(0.5)
    return os.path.isfile(path)


def main():
    t0 = time.time()
    if os.path.isdir(PROJ_DIR):
        raise RuntimeError("proj directory already exists: " + PROJ_DIR)
    os.makedirs(PROJ_DIR)
    log("----- journal start %s -----" % time.strftime("%Y-%m-%d %H:%M:%S"))
    log("ROUND_DIR=" + ROUND_DIR)
    log("TEMPLATE=" + TEMPLATE)

    tpl = GetTemplate(TemplateName=TEMPLATE, Solver="ANSYS")
    target = GetSystem(Name=tpl.CreateSystem().Name)
    log("[OK] created target system " + unicode(target.Name))

    before = [unicode(getattr(x, "Name", x)) for x in GetAllSystems()]
    ImportFile(FilePath=GEOM_FILE)
    after = [unicode(getattr(x, "Name", x)) for x in GetAllSystems()]
    created = [name for name in after if name not in before]
    log("ImportFile new systems=" + repr(created))
    if not created:
        raise RuntimeError("ImportFile did not create a geometry system")
    geom_sys = GetSystem(Name=created[0])

    src = geom_sys.GetComponent(Name="Geometry")
    dst = target.GetComponent(Name="Geometry")
    CreateSharesConnection(ReplaceComponent=dst, ComponentToShare=src)
    log("[OK] geometry shared into " + unicode(target.Name))

    Save(FilePath=PROJ, Overwrite=True)
    log("[OK] saved before Model update")
    target.Update()
    log("[OK] target Update for geometry import completed")
    Save(FilePath=PROJ, Overwrite=True)

    model = target.GetContainer(ComponentName="Model")
    if model is None:
        raise RuntimeError("target model container is None")

    unit_code = read_text(os.path.join(ROUND_DIR, "unit_sync.py"))
    model.SendCommand(Language="Python", Command=unit_code)
    unit_path = os.path.join(ROUND_DIR, "unit_system.txt")
    if not wait_for(unit_path, 30):
        raise RuntimeError("unit system sync did not finish within 30s")
    unit_text = read_text(unit_path)
    log("[OK] unit_system " + unit_text.replace("\\n", " | "))
    if "after=StandardNMM" not in unit_text:
        raise RuntimeError("unit system sync failed: " + unit_text)

    setup_path = os.path.join(ROUND_DIR, SETUP_NAME)
    setup_code = read_text(setup_path)
    log("[..] sending Mechanical setup script, chars=%d" % len(setup_code))
    model.SendCommand(Language="Python", Command=setup_code)
    status_path = os.path.join(ROUND_DIR, "mech_status.txt")
    wait_for(status_path, SETUP_TIMEOUT_S)
    setup_status = read_text(status_path).strip() if os.path.isfile(status_path) else "NO_STATUS"
    log("Mechanical setup status=" + setup_status)
    if setup_status != "OK":
        raise RuntimeError("Mechanical setup did not finish OK")

    log("[OK] setup completed in %.1fs" % (time.time() - t0))
    model.Exit()
    log("[OK] model.Exit after setup")
    Save(FilePath=PROJ, Overwrite=True)

    # A Workbench Update persists/solves the Mechanical model. Numerical values
    # are only accepted after a separate readback from the reopened model.
    if {finalize_literal}:
        t1 = time.time()
        target.Update()
        log("[OK] target Update (solve/persist) completed in %.1fs" % (time.time() - t1))
        Save(FilePath=PROJ, Overwrite=True)

        if READBACK_NAME:
            readback_code = read_text(os.path.join(ROUND_DIR, READBACK_NAME))
            model.SendCommand(Language="Python", Command=readback_code)
            log("[..] readback script sent, chars=%d" % len(readback_code))
            if not wait_for(os.path.join(ROUND_DIR, "results_after_update.json"), SETUP_TIMEOUT_S):
                raise RuntimeError("readback results_after_update.json not written within SETUP_TIMEOUT_S")
            model.Exit()
            log("[OK] readback sent and model exited")
            Save(FilePath=PROJ, Overwrite=True)
            readback_path = os.path.join(ROUND_DIR, "results_after_update.json")
            try:
                readback_fh = open(readback_path, "rb")
                try:
                    readback_payload = readback_fh.read()
                finally:
                    readback_fh.close()
                readback_data = json.loads(readback_payload.decode("utf-8"))
            except Exception as exc:
                raise RuntimeError("readback results_after_update.json unreadable: %r" % (exc,))
            if not isinstance(readback_data, dict):
                raise RuntimeError("readback results_after_update.json is not a JSON object")
            if readback_data.get("readback_status") != "OK":
                raise RuntimeError("readback_status is %r, expected OK" % (readback_data.get("readback_status"),))
            for flag in ("error", "analysis_error", "materials_error"):
                if readback_data.get(flag):
                    raise RuntimeError("readback failure flag %s=%r" % (flag, readback_data.get(flag)))
            log("[OK] readback results_after_update.json verified OK")

    write_text(os.path.join(ROUND_DIR, "DONE"), "ok")
    log("----- journal DONE in %.1fs -----" % (time.time() - t0))


try:
    main()
except Exception as exc:
    log("[FAIL] " + repr(exc))
    try:
        log(traceback.format_exc())
    except Exception:
        pass
    write_text(os.path.join(ROUND_DIR, "FAILED"), repr(exc))
'''


def run_workbench_mechanical_batch(
    round_dir: str | Path,
    *,
    template: str,
    geometry_file: str | Path,
    mech_setup_script: str,
    mech_readback_script: str | None = None,
    timeout_s: int = 900,
    setup_timeout_s: int = 240,
    version: str = "252",
    finalize_update: bool = True,
    input_prepared: bool = False,
) -> WorkbenchBatchResult:
    """Run one Workbench batch job under the single-host solver lease.

    ``round_dir`` must be a fresh ASCII directory. Scripts are written before
    launch and remain there as run evidence.  With ``input_prepared=True`` the
    caller (pipeline staging) has already created ``round_dir/input`` and staged
    the exact model file passed as ``geometry_file``; the runner will not
    recreate or copy it.
    """
    run_dir = Path(round_dir).resolve()
    if not str(run_dir).isascii():
        raise ValueError(f"run_dir 必须为 ASCII 路径: {run_dir}")
    geometry = Path(geometry_file).resolve()
    if not geometry.is_file():
        raise FileNotFoundError(f"geometry_file 不存在: {geometry}")
    if not finalize_update and mech_readback_script is not None:
        raise ValueError("finalize_update=False 时不能提供 mech_readback_script")
    run_dir_created = False
    if input_prepared:
        input_dir = run_dir / "input"
        if not run_dir.is_dir() or not input_dir.is_dir():
            raise FileNotFoundError(
                f"input_prepared=True 需要预先存在的 run_dir/input: {run_dir}"
            )
        staged_geometry = geometry
    else:
        if run_dir.exists():
            raise FileExistsError(f"round_dir 已存在，拒绝覆盖旧证据: {run_dir}")
        run_dir.mkdir(parents=True)
        run_dir_created = True
        input_dir = run_dir / "input"
        input_dir.mkdir()
        staged_name = geometry.name if geometry.name.isascii() else f"model{geometry.suffix.lower()}"
        staged_geometry = input_dir / staged_name
        shutil.copy2(geometry, staged_geometry)
    def _substitute_tokens(text: str) -> str:
        return substitute_run_tokens(
            text, round_dir=run_dir, geometry_file=staged_geometry
        )

    journal = render_workbench_journal(
        run_dir,
        template=template,
        geometry_file=staged_geometry,
        readback_script_name="mech_readback.py" if mech_readback_script is not None else None,
        setup_timeout_s=setup_timeout_s,
        finalize_update=finalize_update,
    )
    write_runner_scripts(
        run_dir,
        setup_text=_substitute_tokens(mech_setup_script),
        readback_text=(
            _substitute_tokens(mech_readback_script)
            if mech_readback_script is not None
            else None
        ),
        journal_text=journal,
    )
    journal_path = run_dir / "journal.wbjn"
    stdout_path = run_dir / "workbench_stdout.log"
    stderr_path = run_dir / "workbench_stderr.log"
    exe = workbench_executable(version)
    started = time.monotonic()
    deadline = started + timeout_s
    timed_out = False
    lease_timeout_s = max(0.0, deadline - time.monotonic())
    lease_started = time.monotonic()
    workbench_started = False
    try:
        with SolverLease(f"cae_auto:{run_dir.name}", timeout_s=lease_timeout_s):
            lease_acquired = time.monotonic()
            lease_wait_s = round(lease_acquired - lease_started, 3)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"等待求解租约后已耗尽总超时预算 {timeout_s}s，未启动 Workbench: {run_dir}"
                )
            with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
                popen_kwargs: dict[str, object] = {
                    "cwd": str(run_dir),
                    "stdout": stdout,
                    "stderr": stderr,
                    "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
                }
                if os.name != "nt":
                    popen_kwargs["start_new_session"] = True
                proc = subprocess.Popen(
                    [str(exe), "-B", "-R", str(journal_path)],
                    **popen_kwargs,
                )
                workbench_started = True
                returncode = None
                cleaned = False
                try:
                    try:
                        returncode = proc.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        _terminate_process_tree(proc)
                        try:
                            returncode = proc.wait(timeout=30)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            try:
                                returncode = proc.wait(timeout=5)
                            except subprocess.TimeoutExpired as exc:
                                cleaned = True
                                raise RuntimeError(
                                    f"Workbench 进程 {proc.pid} 在终止进程树/kill 后仍未退出"
                                ) from exc
                        cleaned = True
                finally:
                    if not cleaned and returncode is None:
                        _terminate_process_tree(proc)
                        try:
                            proc.kill()
                        except Exception:
                            pass
    except BaseException:
        if run_dir_created and not workbench_started:
            from cae_auto.meshing.common.run_support import discard_partial_run_dir

            discard_partial_run_dir(run_dir)
        raise
    log_path = run_dir / "journal_log.txt"
    journal_log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    solver_exec_s = round(time.monotonic() - lease_acquired, 3)
    return WorkbenchBatchResult(
        returncode=returncode,
        timed_out=timed_out,
        duration_s=round(time.monotonic() - started, 3),
        round_dir=str(run_dir),
        done=(run_dir / "DONE").is_file(),
        failed_marker=(run_dir / "FAILED").is_file(),
        journal_log=journal_log,
        stdout_path=str(stdout_path),
        stderr_path=str(stderr_path),
        lease_wait_s=lease_wait_s,
        solver_exec_s=solver_exec_s,
    )
