"""Single-session multi-level Mechanical mesh study orchestration.

All levels of one study are generated inside ONE Workbench/Mechanical session
(one cold start), each level clearing the previous mesh and re-applying its
controls. Shared backend infrastructure used by both mesh domains; domain
defaults/rules stay in the structural and thermal.solid modules.
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from cae_auto.paths import get_mesh_run_root
from cae_auto.run_manifest import ManifestValidationError

from .mechanical_mesh import (
    MechanicalMeshPlan,
    applied_control_checks,
    normalized_mesh_stats,
    read_mechanical_mesh_study_result,
    run_mechanical_mesh_study_batch,
)
from ..common.case_mesh_export import write_case_mesh_block
from ..common.quality import (
    evaluate_quality_gates,
    mechanical_metric_errors,
    normalize_mechanical_metrics,
)
from ..common.report import render_ansys_quality_stats, render_mesh_report
from ..common.run_support import (
    discard_partial_run_dir,
    failed_manifest_info,
    finalize_manifest,
    manifest_failure_reason,
    new_run_dir,
    snapshot_inputs,
    validate_run_id,
    write_json,
)
from ..common.runner_core import empty_controls as _empty_controls

_STUDY_CONVERGENCE_NOTE = (
    "网格数值收敛（如最大应力/位移/频率/温度）需用求解器对三档网格分别求解后比较；"
    "本命令只生成/校验网格，不求解、不宣称数值收敛。"
)


_DEFAULT_ABSOLUTE_TOLERANCES: dict[tuple[str, str], float] = {
    ("ElementQuality", "minimum"): 0.01,
    ("ElementQuality", "average"): 0.01,
    ("Skewness", "maximum"): 0.02,
    ("AspectRatio", "maximum"): 0.25,
    ("JacobianRatio", "maximum"): 0.25,
}


def _quality_progression(
    runs: Sequence[Mapping[str, Any]],
    *,
    tolerance: float = 0.05,
    absolute_tolerances: Mapping[tuple[str, str], float] | None = None,
) -> dict[str, Any]:
    """L4 diagnostic: quality should not regress as the mesh is refined.

    A pair is flagged only when *both* the relative change exceeds
    ``tolerance`` and the absolute change exceeds the per-metric floor.  Worst
    element maximum metrics (AspectRatio/Skewness) naturally fluctuate by a
    few percent between refinement levels; the absolute floor keeps that noise
    from turning a valid study into ``quality_failed``.
    """
    abs_tolerances = dict(_DEFAULT_ABSOLUTE_TOLERANCES)
    if absolute_tolerances:
        abs_tolerances.update(absolute_tolerances)
    if len(runs) < 2:
        return {
            "enabled": False,
            "tolerance": tolerance,
            "absolute_tolerances": {f"{m}.{f}": v for (m, f), v in abs_tolerances.items()},
            "ok": None,
            "violations": [],
        }
    higher_better = (("ElementQuality", "minimum"), ("ElementQuality", "average"))
    lower_better = (
        ("Skewness", "maximum"),
        ("AspectRatio", "maximum"),
        ("JacobianRatio", "maximum"),
    )
    violations: list[dict[str, Any]] = []
    for previous, current in zip(runs, runs[1:]):
        for metric_name, field in higher_better + lower_better:
            prev_record = (previous.get("metrics") or {}).get(metric_name) or {}
            curr_record = (current.get("metrics") or {}).get(metric_name) or {}
            prev_value = prev_record.get(field)
            curr_value = curr_record.get(field)
            if not isinstance(prev_value, (int, float)) or not isinstance(curr_value, (int, float)):
                continue
            if isinstance(prev_value, bool) or isinstance(curr_value, bool):
                continue
            denom = max(abs(float(prev_value)), 1e-300)
            delta = (float(curr_value) - float(prev_value)) / denom
            absolute_change = abs(float(curr_value) - float(prev_value))
            relative_regressed = (
                delta < -tolerance
                if (metric_name, field) in higher_better
                else delta > tolerance
            )
            abs_tolerance = abs_tolerances.get((metric_name, field), 0.0)
            regressed = bool(relative_regressed and absolute_change > abs_tolerance)
            if regressed:
                violations.append(
                    {
                        "from_level": previous.get("level"),
                        "to_level": current.get("level"),
                        "metric": metric_name,
                        "field": field,
                        "previous": float(prev_value),
                        "current": float(curr_value),
                        "relative_change": delta,
                        "absolute_change": absolute_change,
                        "absolute_tolerance": abs_tolerance,
                    }
                )
    return {
        "enabled": True,
        "tolerance": tolerance,
        "absolute_tolerances": {f"{m}.{f}": v for (m, f), v in abs_tolerances.items()},
        "ok": not violations,
        "violations": violations,
    }


def _display_value(value: Any) -> str:
    """Format a summary-table value; missing/non-finite values render as —."""
    if value is None:
        return "—"
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return "—"
        return f"{value:.6g}"
    if isinstance(value, str):
        return value if value.strip() else "—"
    return str(value)


def _record_error_fields(
    rec_data: Mapping[str, Any] | None,
) -> tuple[list[str], str | None]:
    """Normalize script-level ``errors`` (list) and legacy ``error`` (string).

    The Mechanical study script writes ``errors`` per level; older/alternate
    payloads may carry a single ``error`` field.  Both are read explicitly so
    neither path is dead and both fail closed.
    """
    if not isinstance(rec_data, Mapping):
        return [], None
    raw_errors = rec_data.get("errors")
    errors: list[str] = []
    if isinstance(raw_errors, list):
        errors.extend(str(item) for item in raw_errors)
    elif raw_errors not in (None, ""):
        errors.append(str(raw_errors))
    raw_error = rec_data.get("error")
    error_text: str | None = None
    if raw_error is not None and str(raw_error).strip():
        error_text = str(raw_error)
    return errors, error_text


def run_mechanical_study(
    *,
    spec: Any,
    plans: Sequence[tuple[str, MechanicalMeshPlan]],
    plan_audits: Sequence[Mapping[str, Any]],
    run_id: str,
    run_root: str | Path | None = None,
    timeout_s: int = 900,
    setup_timeout_s: int = 600,
    domain: str,
    stage_name: str,
    title: str,
    assumptions: Sequence[str],
    case_mesh_block: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if run_root is None:
        run_root = get_mesh_run_root()
    validate_run_id(run_id)
    items = list(plans)
    if not items:
        raise ValueError("study plans 不能为空")
    if len(plan_audits) != len(items):
        raise ValueError("plan_audits 数量必须与 plans 一致")
    levels = [level for level, _ in items]

    spec_bytes = Path(spec.source_path).read_bytes()
    inventory_bytes = Path(spec.inventory_path).read_bytes() if spec.inventory_path else None
    run_dir = new_run_dir(run_root, spec.case_id, run_id)
    t0 = time.monotonic()
    try:
        batch = run_mechanical_mesh_study_batch(
            run_dir,
            geometry_file=spec.model_path,
            plans=items,
            timeout_s=timeout_s,
            setup_timeout_s=setup_timeout_s,
        )
    except FileExistsError:
        raise
    except Exception:
        discard_partial_run_dir(run_dir)
        raise
    snapshot_inputs(
        run_dir,
        spec_source=spec.source_path,
        inventory_path=spec.inventory_path,
        spec_bytes=spec_bytes,
        inventory_bytes=inventory_bytes,
    )

    transport_ok = bool(batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker)
    raw: dict[str, Any] = {}
    read_error: str | None = None
    try:
        raw = read_mechanical_mesh_study_result(run_dir)
    except Exception as exc:
        read_error = f"Mechanical 多档结果读取失败: {exc}"
    fatal = raw.get("fatal_error") if isinstance(raw, dict) else None
    raw_by_level: dict[str, Mapping[str, Any]] = {}
    if isinstance(raw.get("plans"), list):
        for rec in raw["plans"]:
            if isinstance(rec, Mapping) and isinstance(rec.get("level"), str):
                raw_by_level[rec["level"]] = rec

    runs: list[dict[str, Any]] = []
    audits: list[dict[str, Any]] = []
    phase_errors: list[str] = []
    for index, (level, plan) in enumerate(items):
        rec = raw_by_level.get(level)
        rec_data: Mapping[str, Any] = rec if isinstance(rec, Mapping) else {}
        has_rec = bool(rec_data)
        mesh_stats = normalized_mesh_stats(rec_data) if rec_data else {}
        raw_metrics = rec_data.get("metrics") if has_rec else None
        metric_errors = mechanical_metric_errors(raw_metrics) if has_rec else {}
        compute_warning = rec_data.get("compute_metrics_warning") if has_rec else None
        metric_error: str | None = None
        if compute_warning:
            metric_error = f"质量指标计算失败 (ComputeMeshQualityMetrics): {compute_warning}"
        elif metric_errors:
            metric_error = "质量指标读取失败: " + "; ".join(
                f"{name}: {message}" for name, message in metric_errors.items()
            )
        metrics = normalize_mechanical_metrics(raw_metrics) if has_rec else {}
        if metric_error:
            metrics = {}
        quality = evaluate_quality_gates(
            spec.quality_gates,
            metrics,
            mesh_stats,
            native_stats=rec_data.get("ansys_quality_stats") if hasattr(rec_data, "get") else None,
            custom_exceedance=rec_data.get("custom_exceedance") if hasattr(rec_data, "get") else None,
            gate_mode=getattr(spec, "gate_mode", "strict"),
        )
        controls = applied_control_checks(plan, rec_data) if rec_data else _empty_controls(plan)
        nodes = mesh_stats.get("nodes")
        elements = mesh_stats.get("elements")
        rec_errors, rec_error = _record_error_fields(rec_data)
        level_record_errors = ([rec_error] if rec_error else []) + rec_errors
        # A record written by the script for an earlier level stays valid even
        # if a later level raised a fatal error; levels without a clean record
        # are failed. Cleanup errors (deleting old sizing controls or clearing
        # the previous mesh) fail closed: stale controls could otherwise
        # contaminate this level's mesh while the readback only sees new ones.
        generated = bool(
            transport_ok
            and rec is not None
            and rec_error is None
            and not rec_errors
            and isinstance(nodes, int)
            and isinstance(elements, int)
            and nodes > 0
            and elements > 0
        )
        budget = {
            "nodes": nodes,
            "node_budget": int(plan.node_budget),
            "within_budget": bool(isinstance(nodes, int) and nodes <= int(plan.node_budget)),
            "budget_exceeded": bool(isinstance(nodes, int) and nodes > int(plan.node_budget)),
            "used_ratio": (float(nodes) / float(plan.node_budget)) if isinstance(nodes, int) else None,
        }
        level_error: str | None = None
        if not transport_ok:
            level_status = "failed"
            level_error = (
                f"Workbench 批处理失败 rc={batch.returncode} timed_out={batch.timed_out} "
                f"failed_marker={batch.failed_marker} done={batch.done}"
            )
        elif not generated:
            level_status = "failed"
            if rec_error or rec_errors:
                parts: list[str] = []
                if rec_error:
                    parts.append(f"脚本错误={rec_error}")
                if rec_errors:
                    parts.append(f"清理/设置控制项错误={'; '.join(rec_errors[:3])}")
                level_error = f"档位 {level} " + "；".join(parts)
            elif fatal:
                level_error = f"Mechanical 脚本致命错误: {fatal}"
            elif read_error:
                level_error = read_error
            else:
                level_error = f"档位 {level} 未生成有效网格或节点/单元为 0"
        elif metric_error:
            level_status = "failed"
            level_error = f"档位 {level} {metric_error}"
        elif not controls["all_ok"]:
            level_status = "failed"
            level_error = f"档位 {level} 实际生效的控制项与计划不一致（见 applied_controls 回读核对）"
        elif not quality["passed"]:
            level_status = "quality_failed"
        else:
            level_status = "succeeded"
        if level_error:
            phase_errors.append(f"{level}: {level_error}")

        preview_path = run_dir / f"mesh_preview_{level}.png"
        preview_ok = preview_path.is_file()
        entry = {
            "level": level,
            "status": level_status,
            "mesh_generated": generated,
            "controls_ok": bool(controls["all_ok"]),
            "quality_gates_passed": bool(quality["passed"]),
            "failed_gate_count": int(quality["failed_count"]),
            "mesh_stats": mesh_stats,
            "metrics": metrics,
            "metric_error": metric_error,
            "node_budget": budget,
            "generate_seconds": rec_data.get("generate_seconds") if rec_data else None,
            "level_total_seconds": rec_data.get("level_total_seconds") if rec_data else None,
            "preview_image_path": str(preview_path) if preview_ok else None,
            "error": level_error,
            "errors": list(level_record_errors),
        }
        runs.append(entry)
        audits.append(
            {
                "level": level,
                "status": level_status,
                "error": level_error,
                "errors": list(level_record_errors),
                "plan_audit": dict(plan_audits[index]),
                "applied_controls": controls,
                "mesh_stats": mesh_stats,
                "metrics_normalized": metrics,
                "metric_error": metric_error,
                "metric_errors": metric_errors,
                "compute_metrics_warning": compute_warning,
                "quality_gates": quality,
                "node_budget": budget,
                "mechanical_raw_readback": {
                    "requested": rec_data.get("requested") if rec_data else None,
                    "applied_global": rec_data.get("applied_global") if rec_data else None,
                    "applied_global_before_mesh": rec_data.get("applied_global_before_mesh") if rec_data else None,
                    "controls": rec_data.get("controls") if rec_data else None,
                    "mesh": rec_data.get("mesh") if rec_data else None,
                    "metrics": rec_data.get("metrics") if rec_data else None,
                    "ansys_quality_stats": rec_data.get("ansys_quality_stats") if rec_data else None,
                    "preview_image": rec_data.get("preview_image") if rec_data else None,
                    "preview_image_error": rec_data.get("preview_image_error") if rec_data else None,
                    "quality_preview_images": rec_data.get("quality_preview_images") if rec_data else None,
                    "quality_preview_error": rec_data.get("quality_preview_error") if rec_data else None,
                    "custom_exceedance": rec_data.get("custom_exceedance") if rec_data else None,
                    "generate_seconds": rec_data.get("generate_seconds") if rec_data else None,
                    "compute_metrics_warning": compute_warning,
                    "errors": rec_data.get("errors") if rec_data else None,
                    "error": rec_data.get("error") if rec_data else None,
                },
            }
        )

    if not transport_ok:
        overall_status = "failed"
    elif all(r["status"] == "succeeded" for r in runs):
        overall_status = "succeeded"
    elif all(r["status"] in ("succeeded", "quality_failed") for r in runs):
        overall_status = "quality_failed"
    else:
        overall_status = "failed"

    quality_progression = _quality_progression(runs, tolerance=0.05)
    l4_downgraded = False
    if getattr(spec, "gate_mode", "strict") == "balanced" and quality_progression.get("ok") is False and overall_status == "succeeded":
        overall_status = "quality_failed"
        l4_downgraded = True
        phase_errors.append("L4 质量单调性回退（balanced 模式）：" + str(quality_progression.get("violations")[:2]))

    error: str | None = None
    if overall_status != "succeeded":
        details: list[str] = list(phase_errors)
        if read_error and read_error not in details:
            details.append(read_error)
        # attach short log hints on failures (never on pure quality_failed)
        if overall_status == "failed":
            for name in ("mesh_error.txt", "FAILED", "journal_log.txt", "mech_status.txt"):
                path = run_dir / name
                if path.is_file():
                    text = path.read_text(encoding="utf-8", errors="replace").strip()
                    if text and text != "OK":
                        hint = f"{name}: {text[:300]}"
                        if hint not in details:
                            details.append(hint)
        error = "; ".join(details) if details else (
            None if overall_status == "quality_failed" else f"study 运行失败 rc={batch.returncode} timed_out={batch.timed_out}"
        )

    nodes_seq = [(r["level"], r["mesh_stats"].get("nodes")) for r in runs]
    elements_seq = [(r["level"], r["mesh_stats"].get("elements")) for r in runs]
    progression_ok: bool | None
    if len(nodes_seq) < 2:
        progression_ok = None
    else:
        nodes_ok = all(isinstance(v, int) and v > 0 for _, v in nodes_seq) and all(r["mesh_generated"] for r in runs)
        values = [v for _, v in nodes_seq] if nodes_ok else []
        progression_ok = bool(
            nodes_ok
            and all(isinstance(v, int) for v in values)
            and all(values[i] < values[i + 1] for i in range(len(values) - 1))
        )

    duration_s = round(time.monotonic() - t0, 3)
    audit_payload = {
        "schema_version": "1.0",
        "domain": domain,
        "backend": "ANSYS Mechanical via Workbench (mesh-only, multi-level single session)",
        "status": overall_status,
        "error": error,
        "case_id": spec.case_id,
        "run_id": run_id,
        "model_path": str(spec.model_path),
        "spec_path": str(spec.source_path),
        "inventory_path": str(spec.inventory_path) if spec.inventory_path else None,
        "levels": levels,
        "plans": audits,
        "quality_progression": quality_progression,
        "assumptions": list(assumptions),
        "transport_ok": transport_ok,
        "transport": json.loads(batch.to_json()),
        "session_timings": {
            "session_total_seconds": raw.get("session_total_seconds") if isinstance(raw, dict) else None,
            "level_seconds": [
                {"level": r["level"], "level_total_seconds": r.get("level_total_seconds")} for r in runs
            ],
        },
        "duration_s": duration_s,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
    }
    write_json(run_dir / "mesh_study_quality.json", audit_payload)

    case_mesh_block_path: Path | None = None
    if case_mesh_block is not None:
        case_mesh_block_path = write_case_mesh_block(
            run_dir / "case_mesh_block.yaml",
            case_mesh_block,
            source=f"{spec.case_id}/{run_id} ({domain}, medium level)",
            level="medium",
        )

    # Combined human-readable report (one report per level + a top summary)
    summary_lines = [
        f"# {title}研究报告 — {spec.case_id} / {run_id}",
        "",
        "> 本次为**单 Workbench/Mechanical 会话多档研究**：一次冷启动，按档位依次清除网格、重新设置控制项并 GenerateMesh；仍只划网不求解。",
        "",
        "| 档位 | 状态 | 节点 | 单元 | EQ min / avg | Skew max | AR max | Jac max | 预览 |",
        "|---|---|---:|---:|---|---:|---:|---:|---|",
    ]
    for r in runs:
        m = r["metrics"]
        eq = m.get("ElementQuality") or {}
        sk = m.get("Skewness") or {}
        ar = m.get("AspectRatio") or {}
        jc = m.get("JacobianRatio") or {}
        summary_lines.append(
            "| {lv} | {st} | {n} | {e} | {eqm} / {eqa} | {skm} | {arm} | {jcm} | {img} |".format(
                lv=r["level"],
                st=r["status"],
                n=_display_value(r["mesh_stats"].get("nodes")),
                e=_display_value(r["mesh_stats"].get("elements")),
                eqm=_display_value(eq.get("minimum")),
                eqa=_display_value(eq.get("average")),
                skm=_display_value(sk.get("maximum")),
                arm=_display_value(ar.get("maximum")),
                jcm=_display_value(jc.get("maximum")),
                img=f"mesh_preview_{r['level']}.png" if r["preview_image_path"] else "—",
            )
        )
    summary_lines += [
        "",
        f"- 总体状态：**{overall_status}**；节点计数随档位严格递增：**{_display_value(progression_ok)}**（仅当全部档位实际生成网格且节点数逐档严格增加时为 true；不代表质量门槛或数值收敛通过）。",
        f"- L4 质量单调性（相对 5% + 绝对下限双阈值）：**{_display_value(quality_progression.get('ok'))}**；violations：{len(quality_progression.get('violations') or [])}。",
        f"- {_STUDY_CONVERGENCE_NOTE}",
        "",
    ]

    report_parts = ["\n".join(summary_lines)]
    for index, (level, plan) in enumerate(items):
        r = runs[index]
        a = audits[index]
        plan_audit = a["plan_audit"]
        run_info = {
            "模块": f"{title} — 单会话多档研究（{level} 档）",
            "case_id": spec.case_id,
            "run_id": run_id,
            "档位 level": level,
            "模型": str(spec.model_path),
            "spec": str(spec.source_path),
            "后端": "ANSYS Mechanical via Workbench，仅划分网格（单会话逐档 ClearGeneratedData 后重划，不求解）",
            "Workbench 模板": plan.template,
            "GenerateMesh 耗时 s": r.get("generate_seconds"),
            "档位总耗时 s": r.get("level_total_seconds"),
            "运行状态": r["status"],
            "运行错误": r["error"] or "—",
            "质量指标错误": r.get("metric_error") or "—",
        }
        sizing_section = {
            "档位": level,
            "基准(medium)全局尺寸 mm": plan_audit.get("base_global_size_mm"),
            "档位倍率": plan_audit.get("level_size_factor"),
            "本档全局尺寸 mm": plan_audit.get("level_global_size_mm"),
            "规则": plan_audit.get("rule"),
            "尺寸推导": plan_audit.get("sizing"),
            "raw_length_unit": plan_audit.get("raw_length_unit"),
            "盘点-模型指纹绑定": plan_audit.get("inventory_model_binding"),
        }
        extra_sections = [
            (
                "节点预算",
                f"- 节点数：{r['node_budget']['nodes'] if r['node_budget']['nodes'] is not None else '未取得'}；预算：{plan.node_budget}；是否在预算内：{'是' if r['node_budget']['within_budget'] else '否'}",
            )
        ]
        if r["preview_image_path"]:
            extra_sections.append((f"网格预览（Mechanical 自动导出，{level}）", f"![mesh preview](mesh_preview_{level}.png)"))
        if r.get("metric_error"):
            extra_sections.append(("质量指标计算/解析错误", f"- {r['metric_error']}"))
        stats_text = render_ansys_quality_stats(a["mechanical_raw_readback"].get("ansys_quality_stats"))
        if stats_text:
            extra_sections.append(("ANSYS 自带网格质量统计（参考，不参与本工具门槛判定）", stats_text))
        report_parts.append(
            render_mesh_report(
                title=f"{title}报告 — {spec.case_id} / {run_id} / {level}",
                run_info=run_info,
                sizing=sizing_section,
                applied_controls=a["applied_controls"],
                mesh_stats=a["mesh_stats"],
                metrics=a["metrics_normalized"],
                quality=a["quality_gates"],
                assumptions=assumptions,
                extra_sections=tuple(extra_sections),
            )
        )
    (run_dir / "mesh_study_report.md").write_text("\n---\n\n".join(report_parts), encoding="utf-8")

    evidence_names = [
        "mesh_study_mechanical.json",
        "mesh_error.txt",
        "mesh_study_quality.json",
        "mesh_study_report.md",
    ] + [f"mesh_preview_{level}.png" for level in levels] + [
        "journal.wbjn",
        "journal_log.txt",
        "mech_setup.py",
        "mech_status.txt",
        "DONE",
        "FAILED",
        "workbench_stdout.log",
        "workbench_stderr.log",
    ]
    if case_mesh_block_path is not None:
        evidence_names.append("case_mesh_block.yaml")
    try:
        manifest_info = finalize_manifest(
            run_dir,
            case_id=spec.case_id,
            run_id=run_id,
            stage_name=stage_name,
            command=("RunWB2.exe", "-B", "-R", str(run_dir / "journal.wbjn")),
            stage_status=overall_status,
            returncode=batch.returncode,
            timed_out=batch.timed_out,
            evidence_names=evidence_names,
        )
    except ManifestValidationError as exc:
        manifest_info = failed_manifest_info(run_dir, exc)
    manifest_error = manifest_failure_reason(manifest_info)
    if manifest_error:
        overall_status = "failed"
        error = f"{error}; {manifest_error}" if error else manifest_error

    outcome_runs = []
    for r in runs:
        outcome_runs.append(
            {
                "level": r["level"],
                "status": r["status"],
                "mesh_generated": r["mesh_generated"],
                "controls_ok": r["controls_ok"],
                "quality_gates_passed": bool(r["quality_gates_passed"]) and not manifest_error and not l4_downgraded,
                "failed_gate_count": r["failed_gate_count"],
                "mesh_stats": r["mesh_stats"],
                "metrics": {} if manifest_error else r["metrics"],
                "metric_error": r.get("metric_error"),
                "node_budget": r["node_budget"],
                "generate_seconds": r["generate_seconds"],
                "preview_image_path": r["preview_image_path"],
                "error": r["error"],
                "errors": list(r.get("errors") or []),
            }
        )
    outcome = {
        "schema_version": "1.0",
        "domain": domain,
        "case_id": spec.case_id,
        "run_id": run_id,
        "levels_requested": levels,
        "status": overall_status,
        "execution_mode": "single_session_multi_level",
        "run_dir": str(run_dir),
        "model_path": str(spec.model_path),
        "duration_s": duration_s,
        "session_total_seconds": raw.get("session_total_seconds") if isinstance(raw, dict) else None,
        "transport_ok": transport_ok,
        "runs": outcome_runs,
        "node_progression": [{"level": lv, "nodes": v} for lv, v in nodes_seq],
        "element_progression": [{"level": lv, "elements": v} for lv, v in elements_seq],
        "monotonic_refinement_observed": progression_ok,
        "quality_progression": quality_progression,
        "convergence_note": _STUDY_CONVERGENCE_NOTE,
        "report_path": str(run_dir / "mesh_study_report.md"),
        "quality_path": str(run_dir / "mesh_study_quality.json"),
        "case_mesh_block_path": str(case_mesh_block_path) if case_mesh_block_path is not None else None,
        "case_mesh_block": dict(case_mesh_block) if case_mesh_block is not None else None,
        **manifest_info,
        "error": error,
    }
    write_json(run_dir / "mesh_study_outcome.json", outcome)
    return outcome
