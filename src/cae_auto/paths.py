"""Centralized, environment-overridable paths and environment preflight (E3).

Every getter reads the environment at call time so a host can relocate run
roots without editing source; the defaults resolve inside <repo>/ansys_work/cae_auto.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_WORK_ROOT = _REPO_ROOT / "ansys_work"
LEGACY_RUN_ROOT = str(_WORK_ROOT / "cae_auto" / "cases")
LEGACY_STUDY_ROOT = str(_WORK_ROOT / "cae_auto" / "studies")
LEGACY_MESH_RUN_ROOT = str(_WORK_ROOT / "cae_auto" / "mesh")
LEGACY_LOCK_PATH = str(_WORK_ROOT / ".cae_auto_solver.lock")

ENV_RUN_ROOT = "CAE_AUTO_RUN_ROOT"
ENV_STUDY_ROOT = "CAE_AUTO_STUDY_ROOT"
ENV_MESH_RUN_ROOT = "CAE_AUTO_MESH_RUN_ROOT"
ENV_LOCK_PATH = "CAE_AUTO_LOCK_FILE"


def _env_path(name: str, fallback: str) -> Path:
    value = os.environ.get(name)
    if isinstance(value, str) and value.strip():
        return Path(value.strip()).expanduser()
    return Path(fallback)


def get_run_root() -> Path:
    return _env_path(ENV_RUN_ROOT, LEGACY_RUN_ROOT)


def get_study_root() -> Path:
    return _env_path(ENV_STUDY_ROOT, LEGACY_STUDY_ROOT)


def get_mesh_run_root() -> Path:
    return _env_path(ENV_MESH_RUN_ROOT, LEGACY_MESH_RUN_ROOT)


def get_lock_path() -> Path:
    return _env_path(ENV_LOCK_PATH, LEGACY_LOCK_PATH)


def _module_version(name: str) -> str | None:
    try:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version(name)
        except PackageNotFoundError:
            return None
    except Exception:
        return None


def _writable_path_check(path: Path, *, expect_dir: bool = True) -> tuple[str, str]:
    if path.exists():
        if expect_dir and not path.is_dir():
            return "unavailable", f"{path} 已存在但不是目录"
        if not expect_dir and path.is_dir():
            return "unavailable", f"{path} 已存在但不是文件"
        if os.access(path, os.W_OK):
            return "ok", f"{path} 存在且可写"
        return "unavailable", f"{path} 存在但不可写"
    parent = path.parent
    while not parent.exists() and parent != parent.parent:
        parent = parent.parent
    if not parent.exists():
        return "unavailable", f"{path} 的父目录不存在"
    if os.access(parent, os.W_OK):
        return "ok", f"{path} 尚不存在，将在可写父目录 {parent} 下创建"
    return "unavailable", f"{path} 的最近存在父目录不可写: {parent}"


def check_environment() -> list[dict[str, Any]]:
    """Return an offline environment check list for the ``doctor`` command."""

    checks: list[dict[str, Any]] = []

    py_ok = sys.version_info >= (3, 11)
    checks.append(
        {
            "name": "python",
            "status": "ok" if py_ok else "error",
            "detail": f"{sys.version.split()[0]} at {sys.executable} (需要 >= 3.11)",
            "version": sys.version.split()[0],
        }
    )

    for module_name, package_name, required in (
        ("pydantic", "pydantic", True),
        ("yaml", "PyYAML", True),
        ("pytest", "pytest", False),
        ("numpy", "numpy", False),
        ("ansys.mapdl.reader.rst", "ansys-mapdl-reader", False),
    ):
        available = False
        try:
            available = importlib.util.find_spec(module_name) is not None
        except (ImportError, ModuleNotFoundError, ValueError):
            available = False
        status = "ok" if available else ("error" if required else "unverified")
        checks.append(
            {
                "name": f"dependency:{package_name}",
                "status": status,
                "detail": (
                    f"{package_name} 可用（版本 {_module_version(package_name) or 'unknown'}）"
                    if available
                    else f"{package_name} 未安装" + ("（必需）" if required else "（可选，相关步骤将标 unavailable）")
                ),
            }
        )

    awp_raw = os.environ.get("AWP_ROOT252")
    awp_root: Path | None = None
    if isinstance(awp_raw, str) and awp_raw.strip():
        awp_root = Path(awp_raw.strip()).expanduser()
        if awp_root.is_dir():
            checks.append(
                {
                    "name": "ansys:awp_root252",
                    "status": "ok",
                    "detail": f"AWP_ROOT252={awp_root}",
                    "path": str(awp_root),
                }
            )
        else:
            checks.append(
                {
                    "name": "ansys:awp_root252",
                    "status": "unavailable",
                    "detail": f"AWP_ROOT252 指向目录不存在: {awp_root}",
                    "path": str(awp_root),
                }
            )
    else:
        checks.append(
            {
                "name": "ansys:awp_root252",
                "status": "unverified",
                "detail": "AWP_ROOT252 未设置；无 ANSYS 机器上属正常，真机流程将未验证",
            }
        )

    runwb2 = (
        awp_root / "Framework" / "bin" / "Win64" / "RunWB2.exe"
        if awp_root is not None
        else None
    )
    if runwb2 is not None and runwb2.is_file():
        checks.append(
            {
                "name": "ansys:runwb2",
                "status": "ok",
                "detail": f"RunWB2.exe 存在: {runwb2}",
                "path": str(runwb2),
            }
        )
    elif awp_root is not None and awp_root.is_dir():
        checks.append(
            {
                "name": "ansys:runwb2",
                "status": "unavailable",
                "detail": f"RunWB2.exe 不存在: {runwb2}",
            }
        )
    else:
        checks.append(
            {
                "name": "ansys:runwb2",
                "status": "unverified",
                "detail": "AWP_ROOT252 不可用，未检查 RunWB2.exe",
            }
        )

    for name, getter in (
        ("path:run_root", get_run_root),
        ("path:study_root", get_study_root),
        ("path:mesh_run_root", get_mesh_run_root),
    ):
        path = getter()
        status, detail = _writable_path_check(path)
        checks.append(
            {
                "name": name,
                "status": status,
                "detail": detail,
                "path": str(path),
            }
        )

    lock_path = get_lock_path()
    lock_status, lock_detail = _writable_path_check(lock_path, expect_dir=False)
    checks.append(
        {
            "name": "path:solver_lock",
            "status": lock_status,
            "detail": f"{lock_detail}; lock_exists={lock_path.exists()}",
            "path": str(lock_path),
        }
    )

    try:
        from cae_auto.geometry_optimization import (
            resolve_optimizer_python,
            resolve_optimizer_root,
        )

        optimizer_root = resolve_optimizer_root()
        try:
            optimizer_python = resolve_optimizer_python(optimizer_root)
            checks.append(
                {
                    "name": "subskill:sim-geom-opt",
                    "status": "ok",
                    "detail": f"root={optimizer_root}; python={optimizer_python}",
                    "root": str(optimizer_root),
                    "python": str(optimizer_python),
                }
            )
        except Exception as exc:
            checks.append(
                {
                    "name": "subskill:sim-geom-opt",
                    "status": "unavailable",
                    "detail": f"root={optimizer_root}; python 未解析: {exc}",
                    "root": str(optimizer_root),
                }
            )
    except Exception as exc:
        checks.append(
            {
                "name": "subskill:sim-geom-opt",
                "status": "unavailable",
                "detail": f"SIM-GEOM-OPT 子技能不可用（可选能力）: {exc}",
            }
        )

    try:
        from cae_auto.engineering_data import (
            engineering_data_xml_path,
            material_library_file_path,
        )

        library_path = Path(material_library_file_path())
        xml_path = Path(engineering_data_xml_path())
        missing = [
            label
            for label, candidate in (("material_library", library_path), ("engineering_data_xml", xml_path))
            if not candidate.is_file()
        ]
        if missing:
            checks.append(
                {
                    "name": "materials:library",
                    "status": "unavailable",
                    "detail": f"缺少 {', '.join(missing)}; library={library_path}; xml={xml_path}",
                    "library_path": str(library_path),
                    "xml_path": str(xml_path),
                }
            )
        else:
            checks.append(
                {
                    "name": "materials:library",
                    "status": "ok",
                    "detail": f"library={library_path}; xml={xml_path}",
                    "library_path": str(library_path),
                    "xml_path": str(xml_path),
                }
            )
    except Exception as exc:
        checks.append(
            {
                "name": "materials:library",
                "status": "unavailable",
                "detail": f"材质库检查失败: {type(exc).__name__}: {exc}",
            }
        )

    return checks


def doctor_summary(checks: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate check statuses; unverified ANSYS on offline machines is not a failure."""

    counts: dict[str, int] = {}
    for item in checks:
        status = str(item.get("status", "unknown"))
        counts[status] = counts.get(status, 0) + 1
    blocking = bool(counts.get("error") or counts.get("unavailable"))
    return {
        "status": "warnings" if blocking else "ok",
        "counts": counts,
        "offline_capable": not bool(counts.get("error")),
        "ansys_verified": any(
            item.get("name") == "ansys:runwb2" and item.get("status") == "ok"
            for item in checks
        ),
    }


def render_doctor_markdown(checks: list[dict[str, Any]]) -> str:
    summary = doctor_summary(checks)
    lines = [
        "# Environment Doctor",
        "",
        f"- status: `{summary['status']}`",
        f"- ansys_verified: `{str(summary['ansys_verified']).lower()}`",
        f"- offline_capable: `{str(summary['offline_capable']).lower()}`",
        "",
        "| Check | Status | Detail |",
        "| --- | --- | --- |",
    ]
    for item in checks:
        detail = str(item.get("detail") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| `{item.get('name')}` | {item.get('status')} | {detail} |"
        )
    lines.append("")
    return "\n".join(lines)
