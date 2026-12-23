"""Optional bridge to the embedded SIM-GEOM-OPT geometry subskill.

This module deliberately uses only the Python standard library and runs the
optimizer in the subskill's own isolated virtual environment.  Importing
``cae_auto`` therefore never imports OCP/VTK and cannot alter the existing
ANSYS solver environment or its pinned dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Sequence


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
            # Preserve the path as constructed (including symlinked venvs) so a
            # venv python is not resolved through its symlink target; sys.prefix
            # and pyvenv.cfg belong to the link path, not the target binary.
            return candidate.expanduser().absolute()
    raise GeometryOptimizationError(
        "未找到 SIM-GEOM-OPT 的隔离 Python 解释器。请设置 SIM_GEOM_OPT_PYTHON，"
        f"或在 {optimizer_root} 创建 .venv 并安装 requirements.txt"
    )


def probe_optimizer_python(
    python_executable: str | Path, *, timeout_s: float = 60.0
) -> str:
    """Light import self-check (yaml + OCP) before launching the subskill.

    Returns ``sys.prefix`` reported by the interpreter; raises a clear
    GeometryOptimizationError with the interpreter path and stderr/stdout on
    failure.
    """
    python_path = Path(python_executable)
    command = [
        str(python_executable),
        "-c",
        "import sys, yaml, OCP; print(sys.prefix)",
    ]
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(timeout_s),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT 隔离 Python 自检超时（{timeout_s}s）: {python_executable}"
        ) from exc
    except OSError as exc:
        raise GeometryOptimizationError(
            f"无法启动 SIM-GEOM-OPT 隔离 Python {python_executable}: {exc}"
        ) from exc
    if completed.returncode != 0:
        detail = (
            completed.stderr.strip()
            or completed.stdout.strip()
            or f"exit code {completed.returncode}"
        )
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT 隔离 Python 自检失败（{python_path}，缺少 PyYAML/OCP 或环境不可用）"
            f": rc={completed.returncode}: {detail[-1000:]}"
        )
    return completed.stdout.strip()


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
    probe_optimizer_python(python_executable, timeout_s=min(60, timeout_s))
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


def _subprocess_env(optimizer_root: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    src_path = str(optimizer_root / "src")
    previous_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src_path + (
        os.pathsep + previous_pythonpath if previous_pythonpath else ""
    )
    return env


def _run_sub_skill_json(
    command: list[str],
    *,
    optimizer_root: Path,
    python_executable: Path,
    timeout_s: int,
    label: str,
) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            command,
            cwd=str(optimizer_root),
            env=_subprocess_env(optimizer_root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT {label} 超时（{timeout_s}s）"
        ) from exc
    except OSError as exc:
        raise GeometryOptimizationError(
            f"无法启动 SIM-GEOM-OPT 解释器 {python_executable}: {exc}"
        ) from exc
    if completed.returncode != 0:
        detail = (
            completed.stdout.strip()
            or completed.stderr.strip()
            or f"exit code {completed.returncode}"
        )
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT {label} 拒绝或失败（rc={completed.returncode}）: {detail[-1600:]}"
        )
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        tail = completed.stdout.strip()[-800:] or completed.stderr.strip()[-800:]
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT {label} 输出不是有效 JSON: {tail}"
        ) from exc
    if not isinstance(payload, dict):
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT {label} 输出顶层必须为 JSON 对象，实际为 {type(payload).__name__}"
        )
    return payload


def build_inspect_command(
    python_executable: str | Path, model_path: str | Path
) -> list[str]:
    return [
        str(python_executable),
        "-X",
        "utf8",
        "-m",
        "sim_geom_opt",
        "inspect",
        str(model_path),
    ]


def inspect_geometry_file(
    model_path: str | Path, *, timeout_s: int = 120
) -> dict[str, Any]:
    """Run SIM-GEOM-OPT ``inspect`` in its isolated subprocess and return its JSON payload."""
    source = Path(model_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(f"输入模型不存在: {source}")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
        raise GeometryOptimizationError(f"timeout_s 必须为正整数，收到 {timeout_s!r}")
    optimizer_root = resolve_optimizer_root()
    python_executable = resolve_optimizer_python(optimizer_root)
    probe_optimizer_python(python_executable, timeout_s=min(60, timeout_s))
    payload = _run_sub_skill_json(
        build_inspect_command(python_executable, source),
        optimizer_root=optimizer_root,
        python_executable=python_executable,
        timeout_s=timeout_s,
        label="inspect",
    )
    counts = payload.get("counts")
    if not isinstance(counts, dict):
        raise GeometryOptimizationError(f"SIM-GEOM-OPT inspect 输出缺少 counts: {payload!r}")
    solids = counts.get("solids")
    if isinstance(solids, bool) or not isinstance(solids, int) or solids < 1:
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT inspect 输出 counts.solids 非法: {solids!r}"
        )
    return payload


def build_assemble_command(
    python_executable: str | Path,
    parts: Sequence[tuple[str, str | Path]],
    output_path: str | Path,
) -> list[str]:
    if not parts:
        raise GeometryOptimizationError("至少需要一个子零件才能装配")
    labels = [str(label) for label, _ in parts]
    if any(not label for label in labels):
        raise GeometryOptimizationError("子零件 id 不能为空")
    if len(set(labels)) != len(labels):
        raise GeometryOptimizationError(f"子零件 id 不能重复: {labels}")
    command = [
        str(python_executable),
        "-X",
        "utf8",
        "-m",
        "sim_geom_opt",
        "assemble",
        "--output",
        str(output_path),
    ]
    for label, path in parts:
        command.extend(["--part", f"{label}={path}"])
    return command


def _validate_assembly_payload(
    payload: dict[str, Any], labels: list[str], target: Path
) -> dict[str, Any]:
    if payload.get("status") != "succeeded":
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT assemble 未报告成功: {str(payload)[:800]}"
        )
    raw_output = payload.get("output")
    if not isinstance(raw_output, str) or not raw_output:
        raise GeometryOptimizationError("SIM-GEOM-OPT assemble 输出缺少 output")
    if Path(raw_output).resolve() != target.resolve():
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT assemble output 与请求不一致: {raw_output!r} != {str(target)!r}"
        )
    if not target.is_file():
        raise GeometryOptimizationError(f"SIM-GEOM-OPT assemble 报告成功但输出不存在: {target}")
    if target.stat().st_size <= 0:
        raise GeometryOptimizationError(f"SIM-GEOM-OPT assemble 输出为空文件: {target}")
    solid_count = payload.get("solid_count")
    if solid_count != len(labels):
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT assemble solid_count={solid_count!r} 与子零件数 {len(labels)} 不一致"
        )
    raw_parts = payload.get("parts")
    if not isinstance(raw_parts, list) or len(raw_parts) != len(labels):
        raise GeometryOptimizationError(
            f"SIM-GEOM-OPT assemble parts 数量与子零件数 {len(labels)} 不一致"
        )
    validated_parts: list[dict[str, Any]] = []
    for expected_index, (label, raw_part) in enumerate(zip(labels, raw_parts)):
        if not isinstance(raw_part, dict):
            raise GeometryOptimizationError(f"assemble parts[{expected_index}] 必须是对象")
        if raw_part.get("id") != label:
            raise GeometryOptimizationError(
                f"assemble parts[{expected_index}].id={raw_part.get('id')!r} 与声明顺序 {label!r} 不一致"
            )
        if raw_part.get("solid_index") != expected_index:
            raise GeometryOptimizationError(
                f"assemble parts[{expected_index}].solid_index={raw_part.get('solid_index')!r} 非法"
            )
        volume = raw_part.get("volume_raw")
        if (
            isinstance(volume, bool)
            or not isinstance(volume, (int, float))
            or not math.isfinite(float(volume))
            or float(volume) <= 0.0
        ):
            raise GeometryOptimizationError(
                f"assemble parts[{expected_index}].volume_raw 非法: {volume!r}"
            )
        for field in ("face_count", "vertex_count"):
            value = raw_part.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise GeometryOptimizationError(
                    f"assemble parts[{expected_index}].{field} 非法: {value!r}"
                )
        bbox = raw_part.get("bbox_raw")
        if not isinstance(bbox, dict) or not isinstance(bbox.get("min"), list) or not isinstance(
            bbox.get("max"), list
        ):
            raise GeometryOptimizationError(
                f"assemble parts[{expected_index}].bbox_raw 非法: {bbox!r}"
            )
        if len(bbox["min"]) != 3 or len(bbox["max"]) != 3:
            raise GeometryOptimizationError(
                f"assemble parts[{expected_index}].bbox_raw 必须为 3 维: {bbox!r}"
            )
        validated_parts.append(dict(raw_part))
    return {
        "status": "succeeded",
        "output": str(target.resolve()),
        "solid_count": len(labels),
        "parts": validated_parts,
    }


def assemble_geometry_parts(
    parts: Sequence[tuple[str, str | Path]],
    output_path: str | Path,
    *,
    timeout_s: int = 300,
) -> dict[str, Any]:
    """Combine single-solid STEP parts into a multi-solid assembly STEP via SIM-GEOM-OPT."""
    if not parts:
        raise GeometryOptimizationError("至少需要一个子零件才能装配")
    labels = [str(label) for label, _ in parts]
    target = Path(output_path).resolve()
    if target.exists():
        raise GeometryOptimizationError(f"输出路径已存在，拒绝覆盖: {target}")
    for label, raw_path in parts:
        source = Path(raw_path).resolve()
        if not source.is_file():
            raise FileNotFoundError(f"子零件 {label!r} 输入文件不存在: {source}")
        if source == target:
            raise GeometryOptimizationError("输出路径不能与任一子零件输入相同")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
        raise GeometryOptimizationError(f"timeout_s 必须为正整数，收到 {timeout_s!r}")
    optimizer_root = resolve_optimizer_root()
    python_executable = resolve_optimizer_python(optimizer_root)
    probe_optimizer_python(python_executable, timeout_s=min(60, timeout_s))
    resolved_parts = [(str(label), str(Path(path).resolve())) for label, path in parts]
    command = build_assemble_command(python_executable, resolved_parts, target)
    payload = _run_sub_skill_json(
        command,
        optimizer_root=optimizer_root,
        python_executable=python_executable,
        timeout_s=timeout_s,
        label="assemble",
    )
    return _validate_assembly_payload(payload, labels, target)
