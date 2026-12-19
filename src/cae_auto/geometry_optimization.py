"""Optional bridge to the embedded SIM-GEOM-OPT geometry subskill.

This module deliberately uses only the Python standard library and runs the
optimizer in the subskill's own isolated virtual environment.  Importing
``cae_auto`` therefore never imports OCP/VTK and cannot alter the existing
ANSYS solver environment or its pinned dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any


OPTIMIZER_MODES: tuple[str, ...] = (
    "structural",
    "thermal-steady",
    "thermal-transient",
    "icepak",
)


class GeometryOptimizationError(RuntimeError):
    """The optional geometry optimizer could not be resolved, launched, or completed."""


@dataclass(frozen=True)
class GeometryOptimizationOutcome:
    output: str
    mode: str
    counts_before: dict[str, int]
    counts_after: dict[str, int]
    removed_feature_count: int
    warnings: tuple[str, ...]
    optimizer_root: str
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": "succeeded",
            "output": self.output,
            "mode": self.mode,
            "counts_before": self.counts_before,
            "counts_after": self.counts_after,
            "removed_feature_count": self.removed_feature_count,
            "warnings": list(self.warnings),
            "optimizer_root": self.optimizer_root,
            "summary": self.summary,
        }


def resolve_optimizer_root() -> Path:
    """Locate the SIM-GEOM-OPT subskill inside ANSYS-SKILL without touching sys.path."""
    candidates: list[Path] = []
    env_root = os.environ.get("SIM_GEOM_OPT_HOME")
    if env_root:
        candidates.append(Path(env_root))
    here = Path(__file__).resolve()
    # .../ANSYS-SKILL/src/cae_auto/geometry_optimization.py -> .../ANSYS-SKILL
    if len(here.parents) > 2:
        candidates.append(here.parents[2] / "subskills" / "sim-geom-opt")
    cwd = Path.cwd().resolve()
    candidates.extend(
        (
            cwd / "subskills" / "sim-geom-opt",
            cwd.parent / "subskills" / "sim-geom-opt",
        )
    )
    for candidate in candidates:
        entry = candidate / "src" / "sim_geom_opt" / "__main__.py"
        if entry.is_file():
            return candidate.resolve()
    searched = "; ".join(str(p) for p in candidates)
    raise GeometryOptimizationError(
        "未找到 SIM-GEOM-OPT 子技能。请检查 ANSYS-SKILL/subskills/sim-geom-opt，"
        "或设置环境变量 SIM_GEOM_OPT_HOME；"
        f"已检查: {searched}"
    )


def resolve_optimizer_python(optimizer_root: Path) -> Path:
    """Prefer an env override, then the optimizer's own isolated venv."""
    candidates: list[Path] = []
    env_python = os.environ.get("SIM_GEOM_OPT_PYTHON")
    if env_python:
        candidates.append(Path(env_python))
    candidates.extend(
        (
            optimizer_root / ".venv" / "Scripts" / "python.exe",
            optimizer_root / ".venv" / "bin" / "python",
        )
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise GeometryOptimizationError(
        "未找到 SIM-GEOM-OPT 的隔离 Python 解释器。请设置 SIM_GEOM_OPT_PYTHON，"
        f"或在 {optimizer_root} 创建 .venv 并安装 requirements.txt"
    )


def build_optimize_command(
    python_executable: str | Path,
    model_path: str | Path,
    output_path: str | Path,
    *,
    mode: str | None = None,
    config_path: str | Path | None = None,
) -> list[str]:
    if mode is not None and mode not in OPTIMIZER_MODES:
        raise GeometryOptimizationError(
            f"未知几何优化 mode={mode!r}；可用值: {', '.join(OPTIMIZER_MODES)}"
        )
    command = [
        str(python_executable),
        "-X",
        "utf8",
        "-m",
        "sim_geom_opt",
        "optimize",
        str(model_path),
        "--output",
        str(output_path),
    ]
    if mode is not None:
        command.extend(["--mode", mode])
    if config_path is not None:
        command.extend(["--config", str(config_path)])
    return command


def _require_counts(value: Any, field: str) -> dict[str, int]:
    if not isinstance(value, dict):
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT 输出 {field} 必须为对象，实际为 {type(value).__name__}: {value!r}"
        )
    counts: dict[str, int] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not key:
            raise GeometryOptimizationError(f"SIM-GEOM-OPT 输出 {field} 键必须为非空字符串: {key!r}")
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise GeometryOptimizationError(
                f"SIM-GEOM-OPT 输出 {field}[{key!r}] 必须为非负整数，实际为 {item!r}"
            )
        counts[key] = item
    return counts


def _require_warnings(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT 输出 warnings 必须为字符串列表，实际为 {value!r}"
        )
    return tuple(value)


def _same_path(first: Path, second: Path) -> bool:
    try:
        if first.exists() and second.exists():
            return first.samefile(second)
    except OSError:
        pass
    return first.resolve() == second.resolve()


def optimize_geometry_file(
    model_path: str | Path,
    output_path: str | Path,
    *,
    mode: str | None = None,
    config_path: str | Path | None = None,
    timeout_s: int = 300,
) -> GeometryOptimizationOutcome:
    """Run SIM-GEOM-OPT as an isolated subprocess and return its JSON summary.

    Order of operations for a complete ANSYS study:
      1. ``optimize-geometry`` on the original STEP;
      2. build/update the case against the returned optimized STEP;
      3. run existing ``inventory`` and ``run-case`` unchanged.

    The joint is intentionally a separate CLI command, not an implicit hook in
    ``run_case``: removing faces changes face IDs and invalidates selectors
    computed from the unoptimized geometry.
    """
    source = Path(model_path).resolve()
    target = Path(output_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"输入模型不存在: {source}")
    if _same_path(source, target):
        raise GeometryOptimizationError("输出路径不能与输入模型相同；原模型必须保持不变")
    if target.exists():
        raise GeometryOptimizationError(f"输出路径已存在，拒绝覆盖: {target}")
    resolved_config: Path | None = None
    if config_path is not None:
        resolved_config = Path(config_path).resolve()
        if not resolved_config.is_file():
            raise FileNotFoundError(f"配置文件不存在: {resolved_config}")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
        raise GeometryOptimizationError(f"timeout_s 必须为正整数，收到 {timeout_s!r}")

    optimizer_root = resolve_optimizer_root()
    python_executable = resolve_optimizer_python(optimizer_root)
    command = build_optimize_command(
        python_executable,
        source,
        target,
        mode=mode,
        config_path=resolved_config,
    )
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    src_path = str(optimizer_root / "src")
    previous_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src_path + (os.pathsep + previous_pythonpath if previous_pythonpath else "")
    try:
        completed = subprocess.run(
            command,
            cwd=str(optimizer_root),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT 超时（{timeout_s}s），输出未确认生成: {target}"
        ) from exc
    except OSError as exc:
        raise GeometryOptimizationError(f"无法启动 SIM-GEOM-OPT 解释器 {python_executable}: {exc}") from exc

    if completed.returncode != 0:
        detail = completed.stdout.strip() or completed.stderr.strip() or f"exit code {completed.returncode}"
        raise GeometryOptimizationError(f"SIM-GEOM-OPT 拒绝或失败（rc={completed.returncode}）: {detail[-1600:]}")
    try:
        summary = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        tail = completed.stdout.strip()[-800:] or completed.stderr.strip()[-800:]
        raise GeometryOptimizationError(f"SIM-GEOM-OPT 输出不是有效 JSON: {tail}") from exc
    if not isinstance(summary, dict) or summary.get("status") != "succeeded":
        raise GeometryOptimizationError(f"SIM-GEOM-OPT 未报告成功: {str(summary)[:800]}")
    if not target.is_file():
        raise GeometryOptimizationError(f"SIM-GEOM-OPT 报告成功但输出模型不存在: {target}")
    if target.stat().st_size <= 0:
        raise GeometryOptimizationError(f"SIM-GEOM-OPT 输出模型为空文件: {target}")
    raw_mode = summary.get("mode")
    if not isinstance(raw_mode, str) or raw_mode not in OPTIMIZER_MODES:
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT 输出 mode 缺失或非法: {raw_mode!r}；允许值: {', '.join(OPTIMIZER_MODES)}"
        )
    if mode is not None and raw_mode != mode:
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT 输出 mode={raw_mode!r} 与请求 mode={mode!r} 不一致"
        )
    counts_before = _require_counts(summary.get("counts_before"), "counts_before")
    counts_after = _require_counts(summary.get("counts_after"), "counts_after")
    removed_raw = summary.get("removed_feature_count")
    if isinstance(removed_raw, bool) or not isinstance(removed_raw, int) or removed_raw < 0:
        raise GeometryOptimizationError(
            "SIM-GEOM-OPT 输出 removed_feature_count 必须为非负整数，"
            f"实际为 {removed_raw!r}"
        )
    warnings = _require_warnings(summary.get("warnings"))
    return GeometryOptimizationOutcome(
        output=str(target),
        mode=raw_mode,
        counts_before=counts_before,
        counts_after=counts_after,
        removed_feature_count=removed_raw,
        warnings=warnings,
        optimizer_root=str(optimizer_root),
        summary=summary,
    )
