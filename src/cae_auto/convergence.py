"""case 级网格收敛研究（v0.9.1）。

当用户 case 顶层声明 ``mesh.decision: convergence`` 时，由本模块对同一 case
生成若干档全局网格尺寸的显式网格 level case，逐档调用
:func:`cae_auto.pipeline.run_case`，对比各档 ``metrics`` 中公共的有限数值指标，
输出收敛判定与报告。

本模块只做数值指标敏感性检查，不宣称物理模型或工程验收结论。
"""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from cae_auto import pipeline
from cae_auto.contract import load_case_file
from cae_auto.gci import evaluate_metric_gci, metric_role, summarize_gci
from cae_auto.pipeline import DEFAULT_RUN_ROOT
from cae_auto.run_manifest import atomic_write_json

DEFAULT_TOLERANCE = 0.05
DEFAULT_FACTOR = 1.4
DEFAULT_LEVELS = 3

_RUN_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")
_MAX_RUN_ID_LENGTH = 48

_NOTE = (
    "网格收敛研究只对比各档成功运行中公共的有限数值指标"
    "（mesh_ 前缀的网格统计/质量指标不参与对比）："
    "以最细相邻两档的最大相对变化是否不超过 tolerance 作为 converged 判定；"
    "不构成物理模型、边界条件或工程验收结论。"
)


def _validate_run_id(run_id: Any) -> str:
    if not isinstance(run_id, str) or not _RUN_ID.match(run_id):
        raise ValueError("run_id 必须匹配 [A-Za-z0-9][A-Za-z0-9_.-]{0,47}（最长 48 字符）")
    return run_id


def _validate_levels(levels: Any) -> int:
    if isinstance(levels, bool) or not isinstance(levels, int) or not 2 <= levels <= 5:
        raise ValueError(f"levels 必须是 2..5 的整数，收到 {levels!r}")
    return int(levels)


def _validate_factor(factor: Any) -> float:
    if (
        isinstance(factor, bool)
        or not isinstance(factor, (int, float))
        or not math.isfinite(float(factor))
        or not 1.0 < float(factor) <= 5.0
    ):
        raise ValueError(f"factor 必须为有限数且满足 1.0 < factor <= 5.0，收到 {factor!r}")
    return float(factor)


def _validate_finite_positive(value: Any, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0.0
    ):
        raise ValueError(f"{name} 必须为有限正数，收到 {value!r}")
    return float(value)


def _resolve_sizes(
    sizes: Any,
    *,
    levels: int,
    factor: float,
    element_size_mm: float,
) -> list[float]:
    if sizes is None:
        derived = [
            element_size_mm * factor ** ((levels - 1) / 2 - i)
            for i in range(levels)
        ]
        return [
            _validate_finite_positive(size, f"推导的第 {index} 档尺寸")
            for index, size in enumerate(derived, start=1)
        ]
    if not isinstance(sizes, (list, tuple)):
        raise ValueError(
            "sizes 必须是 2..5 个有限正数的列表，或留空以按 levels/factor 推导；"
            f"收到 {type(sizes).__name__}: {sizes!r}"
        )
    if not 2 <= len(sizes) <= 5:
        raise ValueError(
            "sizes 必须包含 2..5 档尺寸（coarse -> fine 严格递减），"
            f"收到 {len(sizes)} 个: {list(sizes)!r}"
        )
    resolved = [
        _validate_finite_positive(size, f"sizes[{index}]")
        for index, size in enumerate(sizes)
    ]
    for index in range(1, len(resolved)):
        if not resolved[index] < resolved[index - 1]:
            raise ValueError(
                "sizes 必须严格递减（coarse -> fine，每一档 < 前一档），"
                f"收到 sizes[{index - 1}]={resolved[index - 1]!r}, "
                f"sizes[{index}]={resolved[index]!r}"
            )
    return resolved


def _resolve_inventory_path(
    case_source_path: Path, inventory_path: str | Path | None
) -> Path:
    if inventory_path:
        resolved = Path(inventory_path).expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(
                f"inventory 不存在: {resolved}；请先生成 observed_inventory.json"
            )
        return resolved
    default = case_source_path.parent / "observed_inventory.json"
    if default.is_file():
        return default
    if case_source_path.parent.name == "03_case":
        study_dir = case_source_path.parent.parent
        candidate = study_dir / "02_inventory" / "observed_inventory.json"
        if (study_dir / "study.json").is_file() and candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"inventory 不存在: {default}；请先生成 observed_inventory.json"
    )


def _check_suffixed_run_ids(run_id: str, level_count: int) -> None:
    longest = f"{run_id}_L{level_count}"
    if len(longest) > _MAX_RUN_ID_LENGTH:
        raise ValueError(
            f"run_id 拼接档位后缀后超过 {_MAX_RUN_ID_LENGTH} 字符"
            f"（{longest!r} 长度 {len(longest)}），请缩短 run_id"
        )


def _is_finite_number(value: Any) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _common_numeric_metric_names(runs: list[dict[str, Any]]) -> list[str]:
    if not runs:
        return []
    common: set[str] | None = None
    for run in runs:
        numeric_keys = {
            key
            for key, value in run["metrics"].items()
            # 网格统计（mesh_nodes/mesh_elements/mesh_*_quality）随网格必然变化，
            # 只描述网格本身，不是解是否稳定的判据；不参与收敛对比。
            if _is_finite_number(value) and not key.startswith("mesh_")
        }
        common = numeric_keys if common is None else (common & numeric_keys)
    return sorted(common or set())


def _build_comparisons(
    runs: list[dict[str, Any]], metric_names: list[str]
) -> list[dict[str, Any]]:
    comparisons: list[dict[str, Any]] = []
    for previous, current in zip(runs, runs[1:]):
        between = f"L{previous['level']}-L{current['level']}"
        for name in metric_names:
            a = float(previous["metrics"][name])
            b = float(current["metrics"][name])
            relative = abs(b - a) / max(abs(a), abs(b), 1e-300)
            comparisons.append(
                {
                    "between": between,
                    "metric": name,
                    "a": a,
                    "b": b,
                    "relative_change": relative,
                }
            )
    return comparisons


def _finest_pair_summary(
    runs: list[dict[str, Any]], comparisons: list[dict[str, Any]]
) -> tuple[str | None, float | None]:
    if len(runs) < 2:
        return None, None
    finest_pair = f"L{runs[-2]['level']}-L{runs[-1]['level']}"
    relative_changes = [
        item["relative_change"]
        for item in comparisons
        if item["between"] == finest_pair
    ]
    if not relative_changes:
        return finest_pair, None
    return finest_pair, max(relative_changes)


def _normalize_inherited_mesh(
    raw_mesh: Any, *, size_mm: float, base_element_size_mm: float
) -> tuple[dict[str, Any], dict[str, Any]]:
    """P0-6: build a level case mesh block inheriting the original template settings.

    Only settings that keep the same grid family are carried: growth_rate,
    capture_curvature, curvature_normal_angle_deg, element_order and
    refinements (scheme A: local sizes scale with the same level ratio
    ``size_mm / base_element_size_mm``). ``quality_gates`` are intentionally
    not inherited so convergence runs are not interrupted by gate failures.
    """
    mesh: dict[str, Any] = {"decision": "explicit", "global_size_mm": float(size_mm)}
    info: dict[str, Any] = {
        "inherited_keys": [],
        "refinements": "none",
        "base_element_size_mm": float(base_element_size_mm),
    }
    if not isinstance(raw_mesh, Mapping):
        return mesh, info
    for key in (
        "growth_rate",
        "capture_curvature",
        "curvature_normal_angle_deg",
        "element_order",
        "method",
        "methods",
    ):
        if key in raw_mesh and raw_mesh[key] is not None:
            mesh[key] = raw_mesh[key]
            info["inherited_keys"].append(key)
    raw_refinements = raw_mesh.get("refinements")
    if isinstance(raw_refinements, list) and raw_refinements:
        ratio = float(size_mm) / float(base_element_size_mm)
        scaled: list[dict[str, Any]] = []
        for item in raw_refinements:
            if isinstance(item, Mapping) and item.get("size_mm") is not None:
                copied = dict(item)
                copied["size_mm"] = float(item["size_mm"]) * ratio
                scaled.append(copied)
        mesh["refinements"] = scaled
        info["refinements"] = "scaled"
        info["refinement_scale"] = ratio
    elif isinstance(raw_refinements, list):
        info["refinements"] = "empty"
    return mesh, info


def _resolve_p_theory(case: Any, p_theory: float | None) -> tuple[float, str]:
    if p_theory is not None:
        return _validate_finite_positive(p_theory, "p_theory"), "explicit"
    mesh = getattr(case, "mesh", None)
    order = getattr(mesh, "element_order", None) if mesh is not None else None
    if order == "linear":
        return 1.0, "element_order"
    if order == "quadratic":
        return 2.0, "element_order"
    return 2.0, "default"


def _build_gci_block(
    successful_runs: list[dict[str, Any]],
    *,
    tolerance: float,
    p_theory: float,
    qoi_metrics: Sequence[str] | None = None,
) -> dict[str, Any]:
    metric_names = _common_numeric_metric_names(successful_runs)
    sizes = [float(run["size_mm"]) for run in successful_runs]
    n_elements = [run["metrics"].get("mesh_elements") for run in successful_runs]
    by_metric: dict[str, Any] = {}
    for name in metric_names:
        values = [run["metrics"][name] for run in successful_runs]
        role = "primary" if qoi_metrics and name in qoi_metrics else metric_role(name)
        by_metric[name] = evaluate_metric_gci(
            values,
            sizes,
            n_elements,
            p_theory=p_theory,
            tolerance=tolerance,
            role=role,
        )
    summary = summarize_gci(by_metric, qoi_metrics=qoi_metrics)
    by_metric_out = summary.pop("by_metric", by_metric)
    return {
        "enabled": True,
        "config": {
            "tolerance": tolerance,
            "fs_multi": 1.25,
            "fs_two": 3.0,
            "min_r": 1.3,
            "asym_band": [0.9, 1.1],
            "p_theory": p_theory,
        },
        "levels_used": min(3, len(successful_runs)),
        "by_metric": by_metric_out,
        "summary": summary,
    }


def _format_number(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return f"{float(value):.10g}"
    return str(value)


def _render_report(result: dict[str, Any]) -> str:
    metric_names = result["metric_names"]
    lines = [
        "# Mesh Convergence Report",
        "",
        f"- case_id: `{result['case_id']}`",
        f"- run_id: `{result['run_id']}`",
        f"- status: `{result['status']}`",
        "- sizes_mm (coarse -> fine): "
        + ", ".join(_format_number(size) for size in result["sizes_mm"]),
        f"- tolerance: {_format_number(result['tolerance'])}",
        f"- factor: {_format_number(result['factor'])}",
        f"- levels_requested: {result['levels_requested']}",
        "",
        "## Level summary",
        "",
    ]
    header = ["Level", "Size (mm)", "Run ID", "Status", *metric_names, "Error"]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("| " + " | ".join(["---"] * len(header)) + " |")
    runs_by_level = {run["level"]: run for run in result["runs"]}
    for level, size in enumerate(result["sizes_mm"], start=1):
        run = runs_by_level.get(level)
        if run is None:
            row = [f"L{level}", _format_number(size), "-", "not_run", *("-" for _ in metric_names), "-"]
            lines.append("| " + " | ".join(row) + " |")
            continue
        row = [
            f"L{level}",
            _format_number(run["size_mm"]),
            str(run["run_id"]),
            str(run["status"]),
        ]
        for name in metric_names:
            value = run["metrics"].get(name)
            row.append(_format_number(value) if _is_finite_number(value) else "-")
        error_text = (
            str(run["error"]).replace("|", "\\|").replace("\n", " ")
            if run["error"]
            else "-"
        )
        row.append(error_text)
        lines.append("| " + " | ".join(row) + " |")

    lines.extend(["", "## Comparisons", ""])
    if result["comparisons"]:
        lines.append("| Between | Metric | A | B | Relative Change |")
        lines.append("| --- | --- | --- | --- | --- |")
        for item in result["comparisons"]:
            lines.append(
                "| "
                + " | ".join(
                    (
                        str(item["between"]),
                        str(item["metric"]),
                        _format_number(item["a"]),
                        _format_number(item["b"]),
                        _format_number(item["relative_change"]),
                    )
                )
                + " |"
            )
    else:
        lines.append("无可用数值指标对比。")

    lines.extend(["", "## GCI / Richardson", ""])
    gci = result.get("gci") if isinstance(result.get("gci"), Mapping) else {}
    gci_summary = gci.get("summary") if isinstance(gci.get("summary"), Mapping) else {}
    lines.append(f"- decision_mode: `{result.get('decision_mode', 'legacy')}`")
    lines.append(f"- gci_grade: `{gci_summary.get('grade', 'unknown')}`")
    lines.append(f"- gci_converged: `{gci_summary.get('gci_converged')}`")
    lines.append(
        f"- primary_metrics: {', '.join(gci_summary.get('primary_metrics') or []) or '无（无主指标，grade=unknown）'}"
    )
    if gci_summary.get("worst_primary_metric"):
        lines.append(f"- worst_primary_metric: `{gci_summary['worst_primary_metric']}`")
    if gci_summary.get("gci_fine_pct") is not None:
        lines.append(f"- gci_fine_pct: {_format_number(gci_summary.get('gci_fine_pct'))}")
    if gci_summary.get("observed_order_p") is not None:
        lines.append(f"- observed_order_p: {_format_number(gci_summary.get('observed_order_p'))}")
    by_metric = gci.get("by_metric") if isinstance(gci.get("by_metric"), Mapping) else {}
    if by_metric:
        lines.append("")
        lines.append("| Metric | Role | Type | p | GCI fine % | R_A | Verdict | Reasons |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for name, rec in by_metric.items():
            if not isinstance(rec, Mapping):
                continue
            lines.append(
                "| "
                + " | ".join(
                    (
                        str(name),
                        str(rec.get("role", "")),
                        str(rec.get("convergence_type", "")),
                        _format_number(rec.get("observed_order_p")),
                        _format_number(rec.get("gci_fine_pct")),
                        _format_number(rec.get("asymptotic_ratio")),
                        str(rec.get("verdict", "")),
                        ", ".join(str(x) for x in (rec.get("reasons") or [])),
                    )
                )
                + " |"
            )
    lines.extend(["", "## Conclusion", ""])
    finest_pair = result["finest_pair"]
    finest_relative = result["finest_pair_max_relative_change"]
    tolerance = result["tolerance"]
    converged = result["converged"]
    if finest_pair is None:
        lines.append("- finest_pair: 无（成功档位不足，无法判定）")
    else:
        lines.append(f"- finest_pair: {finest_pair}")
    if finest_relative is None:
        lines.append("- finest_pair_max_relative_change: 无（缺少可比数值指标，无法判定）")
    else:
        lines.append(
            f"- finest_pair_max_relative_change: {_format_number(finest_relative)}"
        )
    lines.append(f"- tolerance: {_format_number(tolerance)}")
    if converged is None:
        lines.append("- converged: None（无法判定）")
    else:
        within = "是" if converged else "否"
        lines.append(
            f"- converged: {converged}"
            f"（finest pair 最大相对变化 ≤ 阈值 {_format_number(tolerance)}: {within}）"
        )
    lines.append(
        "- 说明：本报告仅对所选数值指标做网格敏感性/收敛性检查，"
        "不构成物理模型、边界条件或工程验收结论。"
    )
    if result["error"]:
        lines.append(f"- error: {result['error']}")
    lines.append("")
    return "\n".join(lines)


def run_mesh_convergence(
    case_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path = DEFAULT_RUN_ROOT,
    inventory_path: str | Path | None = None,
    sizes: list[float] | None = None,
    levels: int = DEFAULT_LEVELS,
    factor: float = DEFAULT_FACTOR,
    tolerance: float = DEFAULT_TOLERANCE,
    element_size_mm: float = 2.0,
    timeout_s: int = 1800,
    setup_timeout_s: int = 600,
    decision_mode: str = "legacy",
    p_theory: float | None = None,
    qoi_metrics: Sequence[str] | None = None,
) -> dict[str, Any]:
    """对 ``mesh.decision == "convergence"`` 的 case 执行多档网格收敛研究。"""

    run_id = _validate_run_id(run_id)
    levels = _validate_levels(levels)
    factor = _validate_factor(factor)
    tolerance = _validate_finite_positive(tolerance, "tolerance")
    element_size_mm = _validate_finite_positive(element_size_mm, "element_size_mm")
    if decision_mode not in ("legacy", "gci"):
        raise ValueError(f"decision_mode 必须是 'legacy' 或 'gci'，收到 {decision_mode!r}")
    resolved_sizes = _resolve_sizes(
        sizes,
        levels=levels,
        factor=factor,
        element_size_mm=element_size_mm,
    )

    bundle = load_case_file(case_path)
    case = bundle.case
    resolved_p_theory, p_theory_source = _resolve_p_theory(case, p_theory)
    mesh = case.mesh
    if mesh is None or mesh.decision != "convergence":
        actual = (
            "未声明 mesh 块（等同 default）"
            if mesh is None
            else f"decision={mesh.decision!r}"
        )
        raise ValueError(
            f"mesh.decision 不是 convergence：{actual}；"
            "本命令只用于用户选择网格收敛研究（mesh.decision: convergence）的 case"
        )
    inv_path = _resolve_inventory_path(bundle.source_path, inventory_path)
    levels_requested = len(resolved_sizes) if sizes is not None else levels

    _check_suffixed_run_ids(run_id, len(resolved_sizes))

    run_dir = (Path(run_root).expanduser() / case.case_id / run_id).resolve()
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII: {run_dir}")
    level_cases_dir = run_dir / "level_cases"
    level_cases_dir.mkdir(parents=True, exist_ok=True)

    raw_case_data = yaml.safe_load(
        bundle.source_path.read_text(encoding="utf-8-sig")
    )
    if not isinstance(raw_case_data, dict):
        raise ValueError(f"case YAML 顶层必须是 mapping: {bundle.source_path}")

    runs: list[dict[str, Any]] = []
    error: str | None = None
    status = "succeeded"

    for level, size in enumerate(resolved_sizes, start=1):
        level_run_id = f"{run_id}_L{level}"
        level_data = copy.deepcopy(raw_case_data)
        level_mesh, level_mesh_info = _normalize_inherited_mesh(
            raw_case_data.get("mesh"),
            size_mm=size,
            base_element_size_mm=element_size_mm,
        )
        level_data["mesh"] = level_mesh
        model_section = level_data.get("model")
        if isinstance(model_section, dict):
            model_file = model_section.get("file")
            if isinstance(model_file, str) and not Path(model_file).expanduser().is_absolute():
                # level case 位于 run_dir/level_cases，相对 model.file 会解析到错误目录；
                # 改写为解析后的绝对路径，确保仍指向原 case 的模型文件。
                model_section["file"] = str(bundle.model_path)
        level_case_path = level_cases_dir / f"level_{level}.yaml"
        level_case_path.write_text(
            yaml.safe_dump(level_data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        try:
            outcome = pipeline.run_case(
                level_case_path,
                run_id=level_run_id,
                inventory_path=inv_path,
                run_root=run_root,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
            )
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            runs.append(
                {
                    "level": level,
                    "size_mm": size,
                    "run_id": level_run_id,
                    "status": "failed",
                    "metrics": {},
                    "error": detail,
                    "mesh_settings": level_mesh_info,
                }
            )
            status = "failed"
            error = f"档位 L{level} 运行异常: {detail}"
            break
        runs.append(
            {
                "level": level,
                "size_mm": size,
                "run_id": level_run_id,
                "status": outcome.status,
                "metrics": dict(outcome.metrics),
                "error": outcome.error,
                "mesh_settings": level_mesh_info,
            }
        )
        if outcome.status != "succeeded":
            status = "failed"
            error = f"档位 L{level} 运行失败: status={outcome.status!r}"
            if outcome.error:
                error = f"{error}; {outcome.error}"
            break

    successful_runs = [run for run in runs if run["status"] == "succeeded"]
    metric_names = _common_numeric_metric_names(successful_runs)
    comparisons = _build_comparisons(successful_runs, metric_names)
    finest_pair, finest_relative = _finest_pair_summary(successful_runs, comparisons)
    legacy_converged: bool | None
    if finest_relative is None:
        legacy_converged = None
    else:
        legacy_converged = bool(finest_relative <= tolerance)
    gci = _build_gci_block(
        successful_runs,
        tolerance=tolerance,
        p_theory=resolved_p_theory,
        qoi_metrics=qoi_metrics,
    )
    gci["config"]["p_theory_source"] = p_theory_source
    gci_summary = gci["summary"]
    if decision_mode == "gci":
        if gci_summary.get("grade") == "unknown":
            converged = None
        else:
            converged = bool(gci_summary.get("grade") == "pass")
    else:
        converged = legacy_converged
    if status == "succeeded" and converged is None:
        status = "failed"
        error = "无法判定收敛：成功档位不足、缺少公共有限数值指标或 GCI 无法判定（grade=unknown）"

    result_path = run_dir / "convergence_result.json"
    report_path = run_dir / "convergence_report.md"
    result: dict[str, Any] = {
        "schema_version": "1.0",
        "status": status,
        "case_id": case.case_id,
        "run_id": run_id,
        "run_dir": str(run_dir),
        "sizes_mm": resolved_sizes,
        "tolerance": tolerance,
        "factor": factor,
        "levels_requested": levels_requested,
        "runs": runs,
        "metric_names": metric_names,
        "comparisons": comparisons,
        "finest_pair": finest_pair,
        "finest_pair_max_relative_change": finest_relative,
        "converged": converged,
        "decision_mode": decision_mode,
        "legacy_converged": legacy_converged,
        "gci": gci,
        "gci_converged": gci_summary.get("gci_converged"),
        "gci_grade": gci_summary.get("grade"),
        "observed_order_p": gci_summary.get("observed_order_p"),
        "gci_fine_pct": gci_summary.get("gci_fine_pct"),
        "gci_mid_pct": gci_summary.get("gci_mid_pct"),
        "asymptotic_ratio": gci_summary.get("asymptotic_ratio"),
        "monotonic": gci_summary.get("monotonic"),
        "extrapolated_value": gci_summary.get("extrapolated_value"),
        "level_mesh_settings": {
            "base_element_size_mm": element_size_mm,
            "refinements_rule": "scheme_A: local refinement sizes scale by size_mm / base_element_size_mm",
            "inherited_keys": [
                run["mesh_settings"]["inherited_keys"] for run in runs if isinstance(run.get("mesh_settings"), Mapping)
            ],
        },
        "note": _NOTE,
        "error": error,
        "result_path": str(result_path),
        "report_path": str(report_path),
    }
    report_path.write_text(_render_report(result), encoding="utf-8")
    atomic_write_json(result_path, result)
    return result


__all__ = [
    "DEFAULT_FACTOR",
    "DEFAULT_LEVELS",
    "DEFAULT_TOLERANCE",
    "run_mesh_convergence",
]
