#!/usr/bin/env python3
"""安全重建根隔离环境 ANSYS_cae_wish（Windows + Python 3.12）。

本机仓库根目录继承了 Low Mandatory Level ACL；若直接在仓库内执行
``py -3.12 -m venv ANSYS_cae_wish``，新环境会继承该 ACL 并导致 .NET /
``clr`` 加载失败。本脚本因此：

1. 在仓库外同卷的父目录创建临时 venv（ACL 干净）；
2. 用 ``--no-cache-dir`` 安装 requirements.txt（避开本机 pip 缓存卡顿）；
3. 校验依赖固定版本、关键导入（含 ``clr``）、``pip check`` 与 venv 隔离性；
4. 原子替换现有 ``ANSYS_cae_wish``，移动后再次校验；任一步失败都保留旧环境。

用法（仓库根目录执行）：``py -3.12 -X utf8 scripts\\rebuild_env.py``。
退出码：0 成功；1 构建/校验失败；2 参数或前置条件不满足。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ENV_NAME = "ANSYS_cae_wish"
ENV_DIR = REPO_ROOT / ENV_NAME
REQUIREMENTS = REPO_ROOT / "requirements.txt"
REQUIRED_PYTHON = (3, 12)


VERIFY_CODE = r'''
import site
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from packaging.requirements import Requirement

failed = []
if sys.prefix == sys.base_prefix:
    failed.append("环境未隔离: sys.prefix == sys.base_prefix")
if site.ENABLE_USER_SITE:
    failed.append("环境未隔离: user site-packages 已启用")

req_file = Path(sys.argv[1])
lines = [
    line.strip()
    for line in req_file.read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.strip().startswith("#")
]
for line in lines:
    req = Requirement(line)
    try:
        got = version(req.name)
        if got not in req.specifier:
            failed.append(f"{req.name}: 期望 {req.specifier}, 实际 {got}")
    except PackageNotFoundError:
        failed.append(f"{req.name}: 未安装")

modules = [
    "PIL",
    "numpy",
    "pydantic",
    "yaml",
    "pytest",
    "gmsh",
    "ansys.mapdl.reader.rst",
    "ansys.mapdl.core",
    "ansys.mechanical.core",
    "ansys.workbench.core",
    "ansys.fluent.core",
    "clr",
]
for name in modules:
    try:
        __import__(name)
    except Exception as exc:  # noqa: BLE001 - 汇总所有导入失败
        failed.append(f"import {name}: {type(exc).__name__}: {exc}")

if failed:
    print("\n".join("  " + item for item in failed))
    raise SystemExit(1)

print(f"verified {len(lines)} pinned requirements and {len(modules)} imports (clr OK)")
'''


class RebuildError(RuntimeError):
    """重建过程中的可预期失败。"""


def _python_version(python: Path) -> tuple[int, int] | None:
    try:
        result = subprocess.run(
            [str(python), "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    parts = (result.stdout or "").strip().split(".")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1])


def _resolve_base_python(explicit: str | None) -> Path:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit).expanduser())
    else:
        py = shutil.which("py")
        if py:
            try:
                result = subprocess.run(
                    [py, "-3.12", "-c", "import sys; print(sys.executable)"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=20,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                result = None
            if result is not None and result.returncode == 0:
                lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
                if lines:
                    candidates.append(Path(lines[-1]))
        base_executable = getattr(sys, "_base_executable", "")
        if base_executable:
            candidates.append(Path(base_executable))
        candidates.append(Path(sys.executable))

    for candidate in candidates:
        if candidate.is_file() and _python_version(candidate) == REQUIRED_PYTHON:
            return candidate.resolve()
    wanted = ".".join(str(part) for part in REQUIRED_PYTHON)
    raise RebuildError(f"找不到 Python {wanted} 解释器；可用 --python 显式指定")


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP"):
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _verify_env(env_dir: Path) -> None:
    python = env_dir / "Scripts" / "python.exe"
    if not python.is_file():
        raise RebuildError(f"环境缺少解释器: {python}")

    print("[verify] pip check ...", flush=True)
    checked = subprocess.run(
        [str(python), "-m", "pip", "check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_clean_env(),
        cwd=str(env_dir.parent),
        timeout=180,
        check=False,
    )
    if checked.returncode != 0:
        detail = ((checked.stdout or "") + (checked.stderr or "")).strip()
        raise RebuildError(f"pip check 失败:\n{detail}")

    print("[verify] 锁定版本 / 关键导入（含 clr）...", flush=True)
    verified = subprocess.run(
        [str(python), "-X", "utf8", "-c", VERIFY_CODE, str(REQUIREMENTS)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_clean_env(),
        cwd=str(env_dir.parent),
        timeout=300,
        check=False,
    )
    detail = ((verified.stdout or "") + (verified.stderr or "")).strip()
    if verified.returncode != 0:
        raise RebuildError(f"依赖/导入校验失败:\n{detail}")
    print(f"         {detail}", flush=True)


def _swap_into_place(build_dir: Path, *, keep_backup: bool) -> Path | None:
    """把 build_dir 原子替换为 ENV_DIR；移动后复验失败则回滚旧环境。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = REPO_ROOT.parent / f".{ENV_NAME}.backup-{stamp}-{os.getpid()}"
    had_old = ENV_DIR.exists()
    if had_old:
        if backup.exists():
            raise RebuildError(f"备份目录已存在: {backup}")
        os.replace(ENV_DIR, backup)

    try:
        os.replace(build_dir, ENV_DIR)
    except Exception:
        if had_old and backup.exists() and not ENV_DIR.exists():
            os.replace(backup, ENV_DIR)
        raise

    try:
        _verify_env(ENV_DIR)
    except Exception:
        if ENV_DIR.exists():
            os.replace(ENV_DIR, build_dir)
        if had_old and backup.exists():
            os.replace(backup, ENV_DIR)
        raise

    if had_old and not keep_backup:
        shutil.rmtree(backup, ignore_errors=True)
        return None
    return backup if had_old else None


def rebuild(base_python: Path, *, keep_backup: bool) -> Path | None:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    build_dir = REPO_ROOT.parent / f".{ENV_NAME}.build-{stamp}-{os.getpid()}"
    if build_dir.exists():
        raise RebuildError(f"临时构建目录已存在: {build_dir}")
    if REPO_ROOT.drive.lower() != REPO_ROOT.parent.drive.lower():
        raise RebuildError("仓库父目录与仓库不在同一盘符，无法原子移动")

    try:
        print(f"[1/4] 在仓库外创建临时 venv: {build_dir}", flush=True)
        subprocess.run(
            [str(base_python), "-m", "venv", str(build_dir)],
            check=True,
            timeout=300,
        )
        python = build_dir / "Scripts" / "python.exe"
        if not python.is_file():
            raise RebuildError(f"venv 未生成解释器: {python}")

        print("[2/4] 安装 requirements.txt（--no-cache-dir，可能耗时数分钟）...", flush=True)
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--no-cache-dir",
                "--no-input",
                "--progress-bar",
                "off",
                "--disable-pip-version-check",
                "-r",
                str(REQUIREMENTS),
            ],
            check=True,
            env=_clean_env(),
        )

        print("[3/4] 校验临时环境 ...", flush=True)
        _verify_env(build_dir)

        print("[4/4] 替换现有环境并复验 ...", flush=True)
        backup = _swap_into_place(build_dir, keep_backup=keep_backup)
        print(f"[OK] {ENV_NAME} 重建完成: {ENV_DIR}", flush=True)
        if backup is not None:
            print(f"     旧环境备份保留在: {backup}", flush=True)
        return backup
    finally:
        if build_dir.exists():
            shutil.rmtree(build_dir, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="安全重建 ANSYS-SKILL 的隔离 Python 3.12 环境 ANSYS_cae_wish",
    )
    parser.add_argument(
        "--python",
        default=None,
        help="用于创建 venv 的 Python 3.12 解释器路径（默认自动查找 py -3.12 / 当前解释器）",
    )
    parser.add_argument(
        "--keep-backup",
        action="store_true",
        help="重建成功后保留旧环境备份（默认验证通过即删除旧环境）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not REQUIREMENTS.is_file():
        print(f"[错误] 缺少依赖文件: {REQUIREMENTS}", file=sys.stderr)
        return 2
    try:
        base_python = _resolve_base_python(args.python)
    except RebuildError as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 2

    print(f"仓库: {REPO_ROOT}", flush=True)
    print(f"基础 Python {'.'.join(map(str, REQUIRED_PYTHON))}: {base_python}", flush=True)
    started = time.monotonic()
    try:
        rebuild(base_python, keep_backup=args.keep_backup)
    except (RebuildError, subprocess.CalledProcessError, OSError) as exc:
        print(f"[失败] 重建未完成，现有环境保持不变: {exc}", file=sys.stderr)
        return 1
    print(f"耗时 {time.monotonic() - started:.1f}s", flush=True)
    print(
        f"下一步: $env:PYTHONPATH=\"$PWD\\src\"; .\\{ENV_NAME}\\Scripts\\python.exe -X utf8 -m cae_auto.cli doctor",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
