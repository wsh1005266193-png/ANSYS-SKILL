"""Shared single-level and study runner skeleton for Mechanical mesh domains.

The structural and solid-thermal runners differ only in domain metadata
(report/module titles, stage names, assumptions, domain token) and in the
spec/planner/backend callables they bind. Staging, batch invocation, readback,
control/quality gating, report rendering, evidence collection, manifest
finalization and outcome/audit schemas live here so a fix lands in both
domains at once.

Legacy note: the structural runner carried an unused ``controls_section``
local (a shallow copy of ``applied_controls`` with ``refinement_details``
removed) that never reached any report or artifact, while the thermal runner
had no such local. Both domains now share this module; the divergent dead
local is gone and regression tests assert the two domains' single-run
audits/outcomes/reports stay structurally aligned.

Backend functions are injected via :class:`MeshRunBackend` (domain runners bind
their module globals at call time, keeping existing monkeypatch points), so
``common`` never imports ``backends``.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from cae_auto.paths import get_mesh_run_root
from cae_auto.run_manifest import ManifestValidationError

from .case_mesh_export import (
    case_mesh_dict_from_plan,
    format_case_mesh_block_yaml,
    write_case_mesh_block,
)
from .quality import (
    evaluate_quality_gates,
    mechanical_metric_errors,
    normalize_mechanical_metrics,
)
from .report import render_ansys_quality_stats, render_mesh_report
from .run_support import (
    discard_partial_run_dir,
    manifest_failure_reason,
    new_run_dir,
    snapshot_inputs,
    validate_run_id,
    write_json,
)
from .sizing import LEVELS, validate_level

MESH_EVIDENCE_NAMES = (
    "mesh_mechanical_result.json",
    "mesh_error.txt",
    "mech_status.txt",
    "mesh_quality.json",
    "mesh_report.md",
    "mesh_preview.png",
    "case_mesh_block.yaml",
    "journal.wbjn",
    "journal_log.txt",
    "mech_setup.py",
    "DONE",
    "FAILED",
    "workbench_stdout.log",
    "workbench_stderr.log",
)


@dataclass(frozen=True)
class RunnerDomainMeta:
    """Per-domain strings that are the only textual differences between runners."""

    domain: str
    stage_name: str
    study_stage_name: str
    module_title: str
    backend_description: str
    run_info_backend: str
    report_title: str
    block_domain: str
    study_title: str
    assumptions: tuple[str, ...]


@dataclass(frozen=True)
class MeshRunBackend:
    """Backend callables injected by a domain runner (never imported by common)."""

    run_batch: Callable[..., Any]
    read_result: Callable[[Path], dict[str, Any]]
    control_checks: Callable[..., dict[str, Any]]
    normalized_stats: Callable[[Mapping[str, Any]], dict[str, Any]]
    finalize_manifest: Callable[..., Mapping[str, Any]]
    failed_manifest_info: Callable[..., Mapping[str, Any]]


def load_inventory(spec: Any) -> Mapping[str, Any] | None:
    if spec.inventory_path is None:
        return None
    return json.loads(Path(spec.inventory_path).read_text(encoding="utf-8"))


def empty_controls(plan: Any) -> dict[str, Any]:
    """Fail-closed control schema used when no Mechanical result is available.

    Keys mirror :func:`backends.mechanical_mesh.applied_control_checks` so a
    missing result produces the same audit shape as a real readback.
    """
    return {
        "global_size_ok": False,
        "requested_global_size_mm": float(plan.global_size_mm),
        "readback_global_size_mm": None,
        "element_order_ok": False,
        "element_order_setting_ok": False,
        "element_order_mesh_ok": False,
        "requested_element_order": plan.element_order,
        "readback_element_order": None,
        "readback_mesh_element_order": None,
        "use_adaptive_sizing_ok": False,
        "readback_use_adaptive_sizing": None,
        "capture_curvature_ok": False,
        "requested_capture_curvature": bool(plan.capture_curvature),
        "readback_capture_curvature": None,
        "curvature_angle_ok": False,
        "requested_curvature_normal_angle_deg": float(plan.curvature_normal_angle_deg),
        "readback_curvature_normal_angle_deg": None,
        "growth_rate_ok": False,
        "requested_growth_rate": float(plan.growth_rate),
        "readback_growth_rate": None,
        "mesh_optimization_ok": False,
        "requested_mesh_optimization": bool(plan.mesh_optimization),
        "readback_mesh_optimization": None,
        "target_quality_ok": False,
        "requested_target_quality": (
            None if plan.target_quality is None else float(plan.target_quality)
        ),
        "readback_target_quality": None,
        "methods_ok": False,
        "method_details": [],
        "refinements_ok": False,
        "refinement_details": [],
        "all_ok": False,
    }


# Backward-compatible internal alias.
_empty_controls = empty_controls


def build_assumptions(
    meta: RunnerDomainMeta,
    *,
    adaptive_modes: Any,
    mesh_optimization: bool,
) -> list[str]:
    """Domain assumptions plus statements generated from actual plan switches."""
    modes = {bool(item) for item in adaptive_modes}
    assumptions = list(meta.assumptions)
    if modes == {True}:
        assumptions.append(
            "use_adaptive_sizing=true 仅显式 opt-in 实验开关：v252 默认开启自适应尺寸时可能忽略显式全局 ElementSize，"
            "请结合回读/网格指标确认。"
        )
    elif modes == {False}:
        assumptions.append(
            "脚本显式关闭 UseAdaptiveSizing 并在生成后回读核对为 False："
            "v252 默认开启自适应尺寸时，实测全局 ElementSize 会被忽略；关闭后全局尺寸才真正参与控制。"
        )
    elif modes:
        assumptions.append(
            "本组档位的 use_adaptive_sizing 设置不一致（"
            + ", ".join("True" if item else "False" for item in sorted(modes))
            + "）：各档按自身 spec 设置执行并分别回读核对。"
        )
    if mesh_optimization:
        assumptions.append(
            "mesh_optimization=true 仅显式 opt-in 实验开关：网格生成时间可能增加；DZ097 实验记录见 docs/MESHING.md。"
        )
    return assumptions


def run_mesh_core(
    spec_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path | None,
    level: str,
    timeout_s: int,
    setup_timeout_s: int,
    meta: RunnerDomainMeta,
    load_spec: Callable[..., Any],
    load_defaults: Callable[[], Mapping[str, Any]],
    build_plan: Callable[..., Any],
    backend: MeshRunBackend,
    spec_guard: Callable[[Any], None] | None = None,
) -> dict[str, Any]:
    """Generate one mesh level in a fresh ASCII run directory."""
    if run_root is None:
        run_root = get_mesh_run_root()
    validate_run_id(run_id)
    validate_level(level)
    spec = load_spec(spec_path)
    if spec_guard is not None:
        spec_guard(spec)
    defaults = load_defaults()
    inventory = load_inventory(spec)
    resolved = build_plan(spec, level=level, defaults=defaults, inventory=inventory)
    plan = resolved.mechanical
    medium_resolved = build_plan(spec, level="medium", defaults=defaults, inventory=inventory)
    case_mesh_block = case_mesh_dict_from_plan(
        medium_resolved.mechanical, quality_gates=spec.quality_gates
    )

    # Capture exact bytes before launch so the snapshot matches what was planned.
    spec_bytes = Path(spec.source_path).read_bytes()
    inventory_bytes = Path(spec.inventory_path).read_bytes() if spec.inventory_path else None
    run_dir = new_run_dir(run_root, spec.case_id, run_id)
    t0 = time.monotonic()
    try:
        batch = backend.run_batch(
            run_dir,
            geometry_file=spec.model_path,
            plan=plan,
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

    case_mesh_block_path = write_case_mesh_block(
        run_dir / "case_mesh_block.yaml",
        case_mesh_block,
        source=f"{spec.case_id}/{run_id} ({meta.block_domain}, medium level)",
        level="medium",
    )
    transport_ok = bool(batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker)
    result: dict[str, Any] = {}
    error: str | None = None
    if transport_ok:
        try:
            result = backend.read_result(run_dir)
        except Exception as exc:
            transport_ok = False
            error = f"Mechanical 结果文件读取失败: {exc}"
        else:
            if result.get("error"):
                transport_ok = False
                error = f"Mechanical 脚本异常: {result['error']}"
    if not transport_ok and error is None:
        details: list[str] = []
        for name in ("mesh_error.txt", "mech_status.txt", "FAILED", "journal_log.txt"):
            path = run_dir / name
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace").strip()
                details.append(f"{name}: {text[:600]}")
        error = "; ".join(details) or f"solver batch failed rc={batch.returncode} timed_out={batch.timed_out}"

    mesh_stats = backend.normalized_stats(result) if result else {}
    raw_metrics = result.get("metrics") if result else None
    metric_errors = mechanical_metric_errors(raw_metrics) if result else {}
    compute_warning = result.get("compute_metrics_warning") if result else None
    metric_error: str | None = None
    if compute_warning:
        metric_error = f"质量指标计算失败 (ComputeMeshQualityMetrics): {compute_warning}"
    elif metric_errors:
        metric_error = "质量指标读取失败: " + "; ".join(
            f"{name}: {message}" for name, message in metric_errors.items()
        )
    metrics = normalize_mechanical_metrics(raw_metrics) if result else {}
    if metric_error:
        metrics = {}
    quality = evaluate_quality_gates(
        spec.quality_gates,
        metrics,
        mesh_stats,
        native_stats=result.get("ansys_quality_stats") if result else None,
        custom_exceedance=result.get("custom_exceedance") if result else None,
        gate_mode=spec.gate_mode,
    )
    controls = backend.control_checks(plan, result) if result else _empty_controls(plan)
    nodes = mesh_stats.get("nodes")
    elements = mesh_stats.get("elements")
    generated = bool(transport_ok and isinstance(nodes, int) and isinstance(elements, int) and nodes > 0 and elements > 0)
    budget = {
        "nodes": nodes,
        "node_budget": int(plan.node_budget),
        "within_budget": bool(isinstance(nodes, int) and nodes <= int(plan.node_budget)),
        "budget_exceeded": bool(isinstance(nodes, int) and nodes > int(plan.node_budget)),
        "used_ratio": (float(nodes) / float(plan.node_budget)) if isinstance(nodes, int) else None,
    }
    if not generated:
        status = "failed"
        if error is None:
            error = "网格未生成或节点/单元数为 0"
    elif metric_error:
        status = "failed"
        error = f"{error}; {metric_error}" if error else metric_error
    elif not controls["all_ok"]:
        status = "failed"
        error = error or "实际生效的控制项与计划不一致（见 applied_controls 回读核对）"
    elif not quality["passed"]:
        status = "quality_failed"
    else:
        status = "succeeded"

    assumptions = build_assumptions(
        meta,
        adaptive_modes=(plan.use_adaptive_sizing,),
        mesh_optimization=plan.mesh_optimization,
    )
    if not budget["within_budget"] and nodes is not None:
        assumptions.append(
            f"节点数 {nodes} 超过预设预算 {plan.node_budget}；请在使用该网格求解前评估内存/时间或加密策略。"
        )

    audit = {
        "schema_version": "1.0",
        "domain": meta.domain,
        "backend": meta.backend_description,
        "status": status,
        "error": error,
        "case_id": spec.case_id,
        "run_id": run_id,
        "level": level,
        "model_path": str(spec.model_path),
        "spec_path": str(spec.source_path),
        "inventory_path": str(spec.inventory_path) if spec.inventory_path else None,
        "plan_audit": resolved.audit,
        "requested": result.get("requested") if result else None,
        "mechanical_raw_readback": {
            "applied_global": result.get("applied_global") if result else None,
            "controls": result.get("controls") if result else None,
            "mesh": result.get("mesh") if result else None,
            "metrics": result.get("metrics") if result else None,
            "ansys_quality_stats": result.get("ansys_quality_stats") if result else None,
            "preview_image": result.get("preview_image") if result else None,
            "preview_image_error": result.get("preview_image_error") if result else None,
            "generate_seconds": result.get("generate_seconds") if result else None,
            "compute_metrics_warning": compute_warning,
            "quality_preview_images": result.get("quality_preview_images") if result else None,
            "quality_preview_error": result.get("quality_preview_error") if result else None,
            "custom_exceedance": result.get("custom_exceedance") if result else None,
        },
        "applied_controls": controls,
        "mesh_stats": mesh_stats,
        "metrics_normalized": metrics,
        "metric_error": metric_error,
        "metric_errors": metric_errors,
        "compute_metrics_warning": compute_warning,
        "quality_gates": quality,
        "node_budget": budget,
        "assumptions": assumptions,
        "transport": json.loads(batch.to_json()),
        "duration_s": round(time.monotonic() - t0, 3),
    }
    write_json(run_dir / "mesh_quality.json", audit)

    run_info = {
        "模块": meta.module_title,
        "case_id": spec.case_id,
        "run_id": run_id,
        "档位 level": level,
        "模型": str(spec.model_path),
        "spec": str(spec.source_path),
        "后端": meta.run_info_backend,
        "Workbench 模板": plan.template,
        "GenerateMesh 耗时 s": result.get("generate_seconds") if result else None,
        "运行状态": status,
        "运行错误": error or "—",
        "质量指标错误": metric_error or "—",
    }
    sizing_section = {
        "档位": level,
        "基准(medium)全局尺寸 mm": resolved.audit["base_global_size_mm"],
        "档位倍率": resolved.audit["level_size_factor"],
        "本档全局尺寸 mm": resolved.audit["level_global_size_mm"],
        "规则": resolved.audit["rule"],
        "尺寸推导": resolved.audit["sizing"],
        "raw_length_unit": resolved.audit.get("raw_length_unit"),
        "盘点-模型指纹绑定": resolved.audit.get("inventory_model_binding"),
    }
    preview_path = run_dir / "mesh_preview.png"
    extra_sections = [
        (
            "节点预算",
            f"- 节点数：{nodes if nodes is not None else '未取得'}；预算：{plan.node_budget}；是否在预算内：{'是' if budget['within_budget'] else '否'}",
        )
    ]
    if preview_path.is_file():
        extra_sections.append(("网格预览（Mechanical 自动导出）", "![mesh preview](mesh_preview.png)"))
    if metric_error:
        extra_sections.append(("质量指标计算/解析错误", f"- {metric_error}"))
    ansys_stats_text = render_ansys_quality_stats(result.get("ansys_quality_stats")) if result else ""
    if ansys_stats_text:
        extra_sections.append(("ANSYS 自带网格质量统计（参考，不参与本工具门槛判定）", ansys_stats_text))
    extra_sections.append(
        (
            "可直接粘贴进 case.yaml 的 mesh 块（medium 档）",
            "```yaml" + chr(10)
            + format_case_mesh_block_yaml(
                case_mesh_block,
                source=f"{spec.case_id}/{run_id} ({meta.block_domain}, medium level)",
                level="medium",
            )
            + chr(10) + "```",
        )
    )
    _candidates = resolved.audit.get("candidate_refinements") or []
    if _candidates:
        _cand_lines = []
        for _cand in _candidates:
            _tgt = (
                f"body {_cand.get('body_indices')}"
                if _cand.get("kind") == "body"
                else f"face {_cand.get('face_ids')}"
            )
            _cand_lines.append(f"- {_tgt}: size {_cand.get('size_mm')} mm ({_cand.get('behavior')})")
        extra_sections.append(
            (
                "自动加密/规则选面候选（auto_refine=%s；未注入时仅供审阅）" % bool(resolved.audit.get("auto_refine")),
                chr(10).join(_cand_lines),
            )
        )
    report = render_mesh_report(
        title=f"{meta.report_title} — {spec.case_id} / {run_id} ({level})",
        run_info=run_info,
        sizing=sizing_section,
        applied_controls=controls,
        mesh_stats=mesh_stats,
        metrics=metrics,
        quality=quality,
        assumptions=assumptions,
        extra_sections=tuple(extra_sections),
    )
    (run_dir / "mesh_report.md").write_text(report, encoding="utf-8")

    command = ("RunWB2.exe", "-B", "-R", str(run_dir / "journal.wbjn"))
    evidence_names = list(MESH_EVIDENCE_NAMES)
    for _quality_preview_path in (result.get("quality_preview_images") or []) if result else []:
        _name = Path(str(_quality_preview_path)).name
        if _name not in evidence_names:
            evidence_names.append(_name)
    try:
        manifest_info = backend.finalize_manifest(
            run_dir,
            case_id=spec.case_id,
            run_id=run_id,
            stage_name=meta.stage_name,
            command=command,
            stage_status=status,
            returncode=batch.returncode,
            timed_out=batch.timed_out,
            evidence_names=evidence_names,
        )
    except ManifestValidationError as exc:
        manifest_info = backend.failed_manifest_info(run_dir, exc)
    manifest_error = manifest_failure_reason(manifest_info)
    if manifest_error:
        status = "failed"
        error = f"{error}; {manifest_error}" if error else manifest_error
        metrics = {}

    outcome = {
        "schema_version": "1.0",
        "domain": meta.domain,
        "case_id": spec.case_id,
        "run_id": run_id,
        "level": level,
        "status": status,
        "run_dir": str(run_dir),
        "model_path": str(spec.model_path),
        "mesh_generated": generated,
        "transport_ok": transport_ok,
        "controls_ok": bool(controls["all_ok"]),
        "quality_gates_passed": bool(quality["passed"]) and not manifest_error,
        "failed_gate_count": int(quality["failed_count"]),
        "mesh_stats": mesh_stats,
        "metrics": metrics,
        "metric_error": metric_error,
        "node_budget": budget,
        "duration_s": audit["duration_s"],
        "report_path": str(run_dir / "mesh_report.md"),
        "quality_path": str(run_dir / "mesh_quality.json"),
        "preview_image_path": str(preview_path) if preview_path.is_file() else None,
        "quality_preview_images": [
            str(Path(p)) for p in (result.get("quality_preview_images") or []) if Path(str(p)).is_file()
        ] if result else [],
        "case_mesh_block_path": str(case_mesh_block_path),
        "case_mesh_block": dict(case_mesh_block),
        **manifest_info,
        "error": error,
    }
    write_json(run_dir / "mesh_outcome.json", outcome)
    return outcome


def run_study_core(
    spec_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path | None,
    levels: tuple[str, ...],
    timeout_s: int,
    setup_timeout_s: int,
    meta: RunnerDomainMeta,
    load_spec: Callable[..., Any],
    load_defaults: Callable[[], Mapping[str, Any]],
    build_plan: Callable[..., Any],
    run_study: Callable[..., dict[str, Any]],
    spec_guard: Callable[[Any], None] | None = None,
) -> dict[str, Any]:
    """Run requested levels in ONE Workbench/Mechanical session (one cold start)."""
    if run_root is None:
        run_root = get_mesh_run_root()
    validate_run_id(run_id)
    raw_levels = tuple(levels)
    if not raw_levels:
        raise ValueError("levels 不能为空；请至少给出 coarse/medium/fine 之一")
    if len(set(raw_levels)) != len(raw_levels):
        raise ValueError(f"levels 不能重复: {list(raw_levels)}")
    for level in raw_levels:
        validate_level(level)
    ordered = tuple(lv for lv in LEVELS if lv in raw_levels)
    spec = load_spec(spec_path)
    if spec_guard is not None:
        spec_guard(spec)
    defaults = load_defaults()
    inventory = load_inventory(spec)
    plans: list[tuple[str, Any]] = []
    audits: list[dict[str, Any]] = []
    for level in ordered:
        resolved = build_plan(spec, level=level, defaults=defaults, inventory=inventory)
        plans.append((level, resolved.mechanical))
        audits.append(resolved.audit)
    if "medium" in [item[0] for item in plans]:
        medium_plan = dict(plans)["medium"]
    else:
        medium_plan = build_plan(spec, level="medium", defaults=defaults, inventory=inventory).mechanical
    case_mesh_block = case_mesh_dict_from_plan(medium_plan, quality_gates=spec.quality_gates)
    assumptions = build_assumptions(
        meta,
        adaptive_modes=[bool(plan.use_adaptive_sizing) for _, plan in plans],
        mesh_optimization=any(bool(plan.mesh_optimization) for _, plan in plans),
    )
    return run_study(
        spec=spec,
        plans=plans,
        plan_audits=audits,
        run_id=run_id,
        run_root=run_root,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s * len(ordered),
        domain=meta.domain,
        stage_name=meta.study_stage_name,
        title=meta.study_title,
        assumptions=assumptions,
        case_mesh_block=case_mesh_block,
    )


__all__ = [
    "MESH_EVIDENCE_NAMES",
    "MeshRunBackend",
    "RunnerDomainMeta",
    "build_assumptions",
    "empty_controls",
    "load_inventory",
    "run_mesh_core",
    "run_study_core",
]
