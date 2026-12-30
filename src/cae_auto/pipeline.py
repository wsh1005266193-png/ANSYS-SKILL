"""Unified, conservative run_case dispatcher for the verified ANSYS routes."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cae_auto import __version__
from cae_auto.capability import write_capability_snapshot
from cae_auto.engineering_checks import evaluate_engineering_checks
from cae_auto.ansys import (
    extract_modal_frequencies,
    mechanical_inventory_script,
    read_inventory,
    render_mechanical_bolts_readback,
    render_mechanical_static_readback,
    render_mechanical_static_fatigue_readback,
    render_mechanical_static_fatigue_setup,
    render_mechanical_static_loads_setup,
    render_mechanical_thermal_readback,
    render_mechanical_thermal_setup,
    render_thermal_material_readback,
    render_thermal_structural_readback,
    render_thermal_structural_setup,
    render_thermal_setup_with_override,
    render_prestressed_modal_random_readback,
    render_prestressed_modal_random_setup,
    render_prestressed_modal_setup,
    render_thermal_static_chain_readback,
    render_thermal_static_chain_setup,
    render_harmonic_response_readback,
    render_harmonic_response_setup,
    render_transient_structural_readback,
    render_transient_structural_setup,
    render_topology_static_readback,
    render_topology_static_setup,
    render_modal_random_readback,
    render_modal_random_setup,
    render_modal_shock_readback,
    render_modal_shock_setup,
    render_multi_material_readback,
    render_multi_material_static_setup,
    run_workbench_mechanical_batch,
    run_modal_shock_linked,
    run_thermal_static_chain,
    run_thermal_structural_coupled,
)
from cae_auto.ansys.prestressed_modal_harmonic import (
    render_prestressed_modal_harmonic_readback,
    render_prestressed_modal_harmonic_setup,
)
from cae_auto.ansys.prestressed_modal_transient import (
    render_prestressed_modal_transient_readback,
    render_prestressed_modal_transient_setup,
)
from cae_auto.ansys.prestressed_modal_shock import (
    render_prestressed_modal_shock_readback,
    render_prestressed_modal_shock_setup,
    run_prestressed_modal_shock,
)
from cae_auto.ansys.transient_thermal import (
    render_transient_thermal_readback,
    render_transient_thermal_setup,
)
from cae_auto.ansys.thermal_transient_chain import (
    render_thermal_transient_chain_readback,
    render_thermal_transient_chain_setup,
    run_thermal_transient_chain,
)
from cae_auto.ansys.shared_model import (
    render_shared_model_readback,
    render_shared_model_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import MaterialLibraryError, UnknownMaterialGradeError
from cae_auto.trust_state import build_trust_state
from cae_auto.quantity import (
    QUANTITY_RE as _QUANTITY_RE,
    UNIT_FACTORS as _UNIT_FACTORS,
    UNIT_FACTORS_SAFE_LOWER as _UNIT_FACTORS_SAFE_LOWER,
    parse_quantity as _parse_quantity,
)
from cae_auto.planning import (
    ROUTE_PRESTRESSED_MODAL,
    ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
    ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS,
    ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE,
    ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
    ROUTE_STATIC_TRANSIENT_STRUCTURAL,
    ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL,
    build_prestressed_modal_harmonic_setup_from_case,
    build_prestressed_modal_transient_setup_from_case,
    build_modal_random_setup_from_case,
    build_modal_shock_setup_from_case,
    build_coupled_thermal_structural_from_case,
    build_fatigue_static_setup_from_case,
    build_harmonic_response_setup_from_case,
    build_transient_structural_setup_from_case,
    build_topology_static_setup_from_case,
    build_multimaterial_static_setup_from_case,
    build_prestressed_modal_random_setup_from_case,
    build_prestressed_modal_setup_from_case,
    build_static_loads_setup_from_case,
    build_thermal_static_chain_setup_from_case,
    build_thermal_setup_from_case,
    plan_workflow,
)
from cae_auto.planning.bolts_resolver import build_bolt_connection_from_case
from cae_auto.planning.chain_gate import evaluate_chain_gate
from cae_auto.planning.prestressed_modal_shock_resolver import (
    build_prestressed_modal_shock_setup_from_case,
)
from cae_auto.planning.transient_thermal_resolver import (
    build_transient_thermal_setup_from_case,
)
from cae_auto.planning.thermal_transient_chain_resolver import (
    build_thermal_transient_chain_setup_from_case,
)
from cae_auto.planning.shared_model_resolver import (
    build_shared_model_setup_from_case,
)
from cae_auto.run_manifest import (
    FinalStatus,
    StageStatus,
    atomic_write_json,
    begin_stage,
    capture_solver_environment,
    collect_evidence,
    create_manifest,
    finish_stage,
    make_input_ref,
    sha256_file,
    verify_evidence_hashes,
    write_manifest_atomic,
)
from cae_auto.paths import get_run_root
from cae_auto.staging import StagingError, stage_run_inputs
from cae_auto.study_binding import evaluate_study_binding, standalone_binding
from cae_auto.verification import compare_initial_and_readback

# Legacy import-time alias for callers/tests; runtime defaults resolve
# get_run_root() at call time so CAE_AUTO_RUN_ROOT can relocate runs.
DEFAULT_RUN_ROOT = get_run_root()
_RUN_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")


class UnsupportedPipelineCase(ValueError):
    """The contract parses, but this combined scope is not safely dispatched yet."""


def _validate_positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} 必须为正整数，收到 {value!r}")
    return value


def _validate_element_size_mm(value: Any) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or float(value) <= 0
    ):
        raise ValueError(f"element_size_mm 必须为有限正数，收到 {value!r}")
    return float(value)


_MESH_DECISION_OPTIONS = ("default", "explicit", "convergence")
_REQUIRED_DELIVERY_FILES = (
    "journal.wbjn",
    "unit_sync.py",
    "unit_system.txt",
    "mech_setup.py",
    "DONE",
    "results.json",
    "results_after_update.json",
)


def _mesh_settings_summary(spec: Any) -> dict[str, Any]:
    return {
        "global_size_mm": None if spec is None else spec.global_size_mm,
        "growth_rate": None if spec is None else spec.growth_rate,
        "capture_curvature": None if spec is None else spec.capture_curvature,
        "curvature_normal_angle_deg": (
            None if spec is None else spec.curvature_normal_angle_deg
        ),
        "element_order": None if spec is None else spec.element_order,
        "refinement_count": 0 if spec is None else len(spec.refinements),
        "quality_gates": {} if spec is None else dict(spec.quality_gates),
        "quality_profile": None if spec is None else getattr(spec, "quality_profile", None),
        "quality_policy": None if spec is None else getattr(spec, "quality_policy", None),
        "method": None if spec is None else getattr(spec, "method", None),
        "methods": [] if spec is None else [
            {"method": m.method, "body_indices": list(m.body_indices)}
            for m in getattr(spec, "methods", [])
        ],
        "gate_mode": None if spec is None else getattr(spec, "gate_mode", None),
        "use_adaptive_sizing": None if spec is None else getattr(spec, "use_adaptive_sizing", None),
        "mesh_optimization": None if spec is None else getattr(spec, "mesh_optimization", None),
        "target_quality": None if spec is None else getattr(spec, "target_quality", None),
    }


def mesh_gate(case: CaseSpec) -> dict[str, Any]:
    """门 2（网格方案）的当前状态，供 plan 输出与 run-case 门控判断。"""
    spec = case.mesh
    decision = spec.decision if spec is not None else "default"
    pending = decision == "ask"
    if spec is None:
        note = "mesh 未声明，按 default 处理（原生默认网格）"
    elif pending:
        note = (
            "网格方案待用户决策：请先询问用户（default 原生默认 / explicit 精细设置 / convergence 收敛研究），"
            "再把 case.mesh.decision 改为对应值"
        )
    elif decision == "default":
        note = "mesh.decision=default：原生默认网格（全局 --element-size-mm，默认 2.0 mm）"
    elif decision == "explicit":
        note = "mesh.decision=explicit：使用 case.mesh 给出的网格设置"
    else:
        note = "mesh.decision=convergence：请运行 mesh-convergence 做网格收敛研究"
    return {
        "declared": spec is not None,
        "decision": decision,
        "pending": pending,
        "options": list(_MESH_DECISION_OPTIONS),
        "note": note,
        "settings": _mesh_settings_summary(spec),
    }


def _resolve_mesh_options(
    case: CaseSpec, *, element_size_mm: float | None
) -> tuple[Any, float]:
    """Resolve (MeshOptions | None, effective element size mm) for run-case/plan.

    ``element_size_mm=None`` means the caller did not pass ``--element-size-mm``;
    the default 2.0 is only applied when neither CLI nor case.mesh.global_size_mm
    provides a size.  An explicit CLI value that conflicts with
    ``case.mesh.global_size_mm`` is rejected instead of silently ignored.
    """
    explicit_size = (
        None if element_size_mm is None else _validate_element_size_mm(element_size_mm)
    )
    spec = case.mesh
    if spec is None or spec.decision == "default":
        return None, (explicit_size if explicit_size is not None else 2.0)
    if spec.decision == "ask":
        raise UnsupportedPipelineCase(
            "网格方案尚未决策（mesh.decision=ask）：请先询问用户（default / explicit / convergence），"
            "把 case.mesh.decision 改为对应值后再运行"
        )
    if spec.decision == "convergence":
        raise UnsupportedPipelineCase(
            "case.mesh.decision=convergence：请运行 mesh-convergence 做网格收敛研究；run-case 不直接执行"
        )
    if explicit_size is None:
        effective_size = (
            float(spec.global_size_mm) if spec.global_size_mm is not None else 2.0
        )
    elif spec.global_size_mm is not None:
        if abs(explicit_size - float(spec.global_size_mm)) > 1e-12:
            raise ValueError(
                f"网格尺寸冲突：case.mesh.global_size_mm={spec.global_size_mm} 与 "
                f"--element-size-mm={explicit_size} 不一致；只保留一个"
            )
        effective_size = float(spec.global_size_mm)
    else:
        effective_size = explicit_size
    from cae_auto.ansys.mesh_script import MeshOptions

    refinements = tuple(
        {
            "target": item.target,
            "ids": list(item.body_indices if item.target == "body" else item.face_ids),
            "size_mm": float(item.size_mm),
            "behavior": item.behavior,
        }
        for item in spec.refinements
    )
    methods = tuple(
        {"method": item.method, "body_indices": list(item.body_indices)}
        for item in getattr(spec, "methods", [])
    )
    thresholds: tuple[tuple[str, float], ...] = ()
    gate_mode = getattr(spec, "gate_mode", None) or "strict"
    if gate_mode == "balanced" and spec.quality_gates:
        from cae_auto.meshing.common.defaults import structural_defaults, thermal_solid_defaults
        from cae_auto.meshing.common.quality import merge_quality_gates

        profile = getattr(spec, "quality_profile", None)
        defaults = (
            thermal_solid_defaults()["quality_gates"]
            if profile == "thermal_solid"
            else structural_defaults()["quality_gates"]
        )
        merged = merge_quality_gates(defaults, spec.quality_gates)
        thresholds = (
            ("ElementQuality", float(merged["min_element_quality"])),
            ("Skewness", float(merged["max_skewness"])),
            ("AspectRatio", float(merged["max_aspect_ratio"])),
        )
    if bool(getattr(spec, "use_adaptive_sizing", None) or False):
        raise ValueError(
            "case.mesh.use_adaptive_sizing=true 当前求解模板统一要求并回读 "
            "UseAdaptiveSizing=False（v252 自适应尺寸会忽略显式 ElementSize）；"
            "run_case 暂不支持 true，请设为 false 或改用独立 mesh 预览"
        )
    return (
        MeshOptions(
            growth_rate=spec.growth_rate,
            capture_curvature=spec.capture_curvature,
            curvature_normal_angle_deg=spec.curvature_normal_angle_deg,
            element_order=spec.element_order,
            refinements=refinements,
            write_quality=True,
            method=getattr(spec, "method", None) or "program_controlled",
            methods=methods,
            use_adaptive_sizing=bool(getattr(spec, "use_adaptive_sizing", None) or False),
            mesh_optimization=bool(getattr(spec, "mesh_optimization", None) or False),
            target_quality=getattr(spec, "target_quality", None),
            custom_warning_thresholds=thresholds,
            auto_retry=bool(getattr(spec, "auto_retry", False)),
        ),
        effective_size,
    )


def _parse_mesh_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if math.isfinite(value) and value.is_integer() else None
    if isinstance(value, str):
        token = value.strip().split()[0] if value.strip() else ""
        try:
            number = float(token)
        except ValueError:
            return None
        return int(number) if math.isfinite(number) and number.is_integer() else None
    return None


def _validate_case_mesh_refinements(case: CaseSpec, inventory: Mapping[str, Any]) -> None:
    """P0-1: pre-check case.mesh explicit refinements against inventory before launch."""
    spec = case.mesh
    if spec is None or spec.decision != "explicit" or not spec.refinements:
        return
    from cae_auto.meshing.backends.mechanical_mesh import RefinementPlan
    from cae_auto.meshing.common.geometry import validate_refinements_against_inventory

    items = []
    for item in spec.refinements:
        items.append(
            RefinementPlan(
                kind=item.target,
                size_mm=float(item.size_mm),
                behavior=item.behavior,
                body_indices=tuple(int(x) for x in (item.body_indices or ())),
                face_ids=tuple(int(x) for x in (item.face_ids or ())),
            )
        )
    try:
        validate_refinements_against_inventory(items, inventory)
    except ValueError as exc:
        raise ValueError(f"mesh.refinements 预检失败: {exc}") from exc


def _apply_mesh_extras(
    case: CaseSpec, run_dir: Path, metrics: dict[str, Any]
) -> tuple[dict[str, Any], str | None]:
    """Read mesh_extra.json (explicit mesh) and merge stats/quality into metrics.

    Returns (extra_metrics, error_or_None). Fail-closed: missing/corrupted
    stats, quality records, compute error or control readback all return an
    error even when the case did not declare quality_gates. Quality gates are
    evaluated only when the case gives them explicitly; the default gate
    profile is structural unless ``quality_profile: thermal_solid`` is set.
    """
    extra_path = run_dir / "mesh_extra.json"
    if not extra_path.is_file():
        return {}, "缺少网格附加结果 mesh_extra.json（explicit 网格设置未生效或脚本未写出质量指标）"
    try:
        extra = json.loads(extra_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {}, f"mesh_extra.json 无法读取: {exc}"
    if not isinstance(extra, dict):
        return {}, "mesh_extra.json 不是 JSON 对象"

    from cae_auto.meshing.common.case_controls import check_case_mesh_controls
    from cae_auto.meshing.common.defaults import structural_defaults, thermal_solid_defaults
    from cae_auto.meshing.common.quality import (
        evaluate_quality_gates,
        mechanical_metric_errors,
        merge_quality_gates,
        normalize_mechanical_metrics,
    )

    errors: list[str] = []
    control_check = check_case_mesh_controls(extra.get("mesh_controls"))
    if extra.get("mesh_controls_error"):
        errors.append(f"网格控制回读异常: {extra.get('mesh_controls_error')}")
    if not control_check["ok"]:
        details = control_check.get("errors") or ["回读校验失败"]
        errors.append("网格控制回读不一致: " + "; ".join(str(item) for item in details[:6]))

    compute_error = extra.get("compute_quality_error")
    if compute_error:
        errors.append(f"网格质量指标计算失败 (ComputeMeshQualityMetrics): {compute_error}")

    raw_stats_raw = extra.get("mesh_stats")
    if not isinstance(raw_stats_raw, Mapping):
        errors.append("mesh_extra.json 缺少 mesh_stats 对象")
        raw_stats: Mapping[str, Any] = {}
    else:
        raw_stats = raw_stats_raw
        if raw_stats.get("error"):
            errors.append(f"mesh_stats 读取失败: {raw_stats.get('error')}")
    nodes = _parse_mesh_count(raw_stats.get("nodes"))
    elements = _parse_mesh_count(raw_stats.get("elements"))
    if raw_stats_raw is not None and (nodes is None or elements is None or nodes <= 0 or elements <= 0):
        errors.append(f"mesh_stats 缺少有效 nodes/elements（nodes={raw_stats.get('nodes')!r}, elements={raw_stats.get('elements')!r}）")

    raw_quality_raw = extra.get("quality")
    if not isinstance(raw_quality_raw, Mapping) or not raw_quality_raw:
        errors.append("mesh_extra.json 缺少 quality 指标记录")
        raw_quality: Mapping[str, Any] = {}
        normalized: dict[str, dict[str, float | None]] = {}
    else:
        raw_quality = raw_quality_raw
        metric_errors = mechanical_metric_errors(raw_quality)
        if metric_errors:
            errors.append(
                "网格质量指标读取失败: "
                + "; ".join(f"{name}: {message}" for name, message in metric_errors.items())
            )
        normalized = normalize_mechanical_metrics(raw_quality)
        for metric_name, fields in (
            ("ElementQuality", ("minimum", "average", "maximum")),
            ("Skewness", ("minimum", "maximum")),
            ("AspectRatio", ("minimum", "maximum")),
            ("JacobianRatio", ("minimum", "maximum")),
        ):
            record = normalized.get(metric_name) or {}
            missing = [field for field in fields if record.get(field) is None]
            if missing:
                errors.append(f"网格质量指标 {metric_name} 缺失或无法解析: {missing}")

    extra_metrics: dict[str, Any] = {}
    if nodes is not None:
        extra_metrics["mesh_nodes"] = nodes
    if elements is not None:
        extra_metrics["mesh_elements"] = elements
    quality_pairs = (
        ("mesh_min_element_quality", "ElementQuality", "minimum"),
        ("mesh_avg_element_quality", "ElementQuality", "average"),
        ("mesh_max_skewness", "Skewness", "maximum"),
        ("mesh_max_aspect_ratio", "AspectRatio", "maximum"),
        ("mesh_max_jacobian_ratio", "JacobianRatio", "maximum"),
    )
    for key, metric_name, field_name in quality_pairs:
        value = (normalized.get(metric_name) or {}).get(field_name)
        if value is not None:
            extra_metrics[key] = value

    if errors:
        return extra_metrics, "; ".join(errors)

    override_gates = case.mesh.quality_gates if case.mesh is not None else {}
    if not override_gates:
        return extra_metrics, None

    try:
        profile = getattr(case.mesh, "quality_profile", None) if case.mesh is not None else None
        if profile == "thermal_solid":
            defaults = thermal_solid_defaults()["quality_gates"]
        else:
            defaults = structural_defaults()["quality_gates"]
        gates = merge_quality_gates(defaults, override_gates)
        gate_result = evaluate_quality_gates(
            gates,
            normalized,
            raw_stats,
            native_stats=extra.get("ansys_quality_stats"),
            custom_exceedance=extra.get("custom_exceedance"),
            gate_mode=getattr(case.mesh, "gate_mode", None) or "strict",
        )
    except Exception as exc:
        return extra_metrics, "网格质量门槛校验/评估失败: " + str(exc)
    extra_metrics["mesh_quality_gates_passed"] = bool(gate_result["passed"])
    if gate_result["passed"]:
        return extra_metrics, None
    failed = [item["name"] for item in gate_result["checks"] if not item["passed"]]
    return extra_metrics, "网格质量门槛未通过: " + ", ".join(failed)


def _plan_workflow_with_confirm(
    case: CaseSpec, *, allow_model_default_material: bool
) -> tuple[Any | None, bool, str | None]:
    """plan_workflow 调用；缺材料默认物性时需要确认时自动用 True 重试。

    Returns ``(workflow_plan, needs_confirm, error)``：``needs_confirm=True`` 表示
    显式物性缺失但允许模型默认材料后可以继续（应作为 ``confirm_required`` 而非 blocker）。
    """
    try:
        return (
            plan_workflow(
                case, allow_model_default_material=allow_model_default_material
            ),
            False,
            None,
        )
    except Exception as exc:
        detail = str(exc)
        if allow_model_default_material or not _needs_model_default_material(exc):
            return None, False, detail
    try:
        plan = plan_workflow(case, allow_model_default_material=True)
    except Exception as exc2:
        return None, False, str(exc2)
    return plan, True, None


def _needs_model_default_material(exc: Exception) -> bool:
    """判断 workflow 计划错误是否只是缺少材料物性（可用模型默认材料确认）。"""
    cause = getattr(exc, "__cause__", None)
    if isinstance(cause, UnknownMaterialGradeError):
        return False
    detail = str(exc)
    if "unknown_material_grade" in detail:
        return False
    if isinstance(cause, MaterialLibraryError):
        return True
    return (
        "allow_model_default_material" in detail
        or "缺少显式 material.properties" in detail
    )


def preview_case(
    case_path: str | Path,
    *,
    inventory_path: str | Path | None = None,
    allow_unverified_inventory: bool = False,
    allow_model_default_material: bool = False,
    element_size_mm: float | None = None,
    study_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Offline intake plan: list requested analyses, selectors and current blockers."""
    cli_element_size_mm = (
        None if element_size_mm is None else _validate_element_size_mm(element_size_mm)
    )
    element_size_mm = (
        cli_element_size_mm if cli_element_size_mm is not None else 2.0
    )
    bundle = load_case_file(case_path, check_model_exists=False)
    case = bundle.case
    inv_path = Path(inventory_path) if inventory_path else bundle.source_path.parent / "observed_inventory.json"
    families: list[str] = []
    blockers: list[str] = []
    required_confirmations: list[str] = []
    chain_warnings: list[str] = []
    workflow_dict: dict[str, Any] | None = None
    workflow_error: str | None = None
    workflow_route: str | None = None
    chain_gate = None
    workflow_confirm_needed = False
    if case.workflow is not None:
        workflow_plan, workflow_confirm_needed, workflow_error = (
            _plan_workflow_with_confirm(
                case, allow_model_default_material=allow_model_default_material
            )
        )
        if workflow_plan is not None:
            families = [step.kind for step in workflow_plan.steps]
            workflow_dict = workflow_plan.to_dict()
            workflow_route = workflow_plan.route
            chain_gate = evaluate_chain_gate(
                case,
                route=workflow_route,
                workflow_kinds=[step.kind for step in workflow_plan.steps],
            )
        else:
            families = [step.kind for step in case.workflow]
            chain_gate = evaluate_chain_gate(case)
    else:
        if case.thermal is not None:
            families.append("steady_thermal")
        if case.transient_thermal is not None:
            families.append("transient_thermal")
        if case.loads or case.gravity is not None:
            families.append("static")
        if case.random_vibration is not None:
            families.append("random_vibration")
        if case.shock is not None:
            families.append(f"shock_{getattr(case.shock, 'kind', 'unknown')}")
        if case.harmonic_response is not None:
            families.append("harmonic_response")
        if case.transient_structural is not None:
            families.append("transient_structural")
        if case.fatigue is not None:
            families.append("fatigue")
        if case.topology_optimization is not None:
            families.append("topology_optimization")
        chain_gate = evaluate_chain_gate(case)
        if (
            chain_gate is not None
            and case.analysis_chain is not None
            and not chain_gate.selection_required
            and not chain_gate.blocker
            and chain_gate.route not in (None, "shared_model")
            and len(chain_gate.steps) >= 2
        ):
            workflow_plan, workflow_confirm_needed, workflow_error = (
                _plan_workflow_with_confirm(
                    case, allow_model_default_material=allow_model_default_material
                )
            )
            if workflow_plan is not None:
                workflow_dict = workflow_plan.to_dict()
                workflow_route = workflow_plan.route
                families = [step.kind for step in workflow_plan.steps]
    if case.bolts:
        families.append("bolt_connections")
    if not bundle.model_path.is_file():
        blockers.append(f"model file missing: {bundle.model_path}")
    if not inv_path.is_file():
        blockers.append(f"inventory missing: {inv_path}; run `inventory` first")
    inventory_data: dict[str, Any] | None = None
    if bundle.model_path.is_file() and inv_path.is_file():
        try:
            loaded_inventory = json.loads(inv_path.read_text(encoding="utf-8"))
        except Exception as exc:
            blockers.append(f"inventory unreadable: {exc}")
        else:
            if isinstance(loaded_inventory, dict):
                inventory_data = loaded_inventory
                binding_state, binding_error = _inventory_binding_status(
                    inventory_data, bundle.model_path
                )
                if binding_state == "mismatch":
                    blockers.append(binding_error or "inventory model_sha256 mismatch")
                elif binding_state == "missing" and not allow_unverified_inventory:
                    blockers.append(binding_error or _INVENTORY_HASH_MISSING_MSG)
            else:
                blockers.append("inventory 不是 JSON 对象")
    study_binding: dict[str, Any] | None = None
    if study_dir is not None:
        if bundle.model_path.is_file() and inv_path.is_file():
            try:
                study_binding = evaluate_study_binding(
                    study_dir,
                    model_path=bundle.model_path,
                    inventory_path=inv_path,
                    case_path=bundle.source_path,
                    model_sha256=sha256_file(bundle.model_path),
                    inventory_sha256=sha256_file(inv_path),
                    case_sha256=sha256_file(bundle.source_path),
                    inventory_model_sha256=(
                        inventory_data.get("model_sha256")
                        if isinstance(inventory_data, dict)
                        else None
                    ),
                )
            except Exception as exc:
                study_binding = {
                    "mode": "study",
                    "geometry_gate": "failed",
                    "study_id": None,
                    "study_dir": str(Path(study_dir).expanduser().resolve()),
                    "stale_reasons": [str(exc)],
                    "warnings": [],
                    "required_confirmations": ["study_geometry_gate"],
                }
                blockers.append(f"study: {exc}")
            else:
                from cae_auto.geometry_guard import evaluate_study_geometry_review

                geometry_review = evaluate_study_geometry_review(
                    study_dir, case=case, inventory=inventory_data
                )
                if geometry_review is not None:
                    study_binding["geometry_review"] = geometry_review
                    if geometry_review["status"] == "blocked":
                        blockers.append(
                            f"geometry_protected_region_conflict: {geometry_review['message']}"
                        )
                    elif geometry_review["status"] == "needs_review":
                        blockers.append(
                            f"geometry_review_required: {geometry_review['message']}"
                        )
        else:
            study_binding = {
                "mode": "study",
                "geometry_gate": "failed",
                "study_id": None,
                "study_dir": str(Path(study_dir).expanduser().resolve()),
                "stale_reasons": ["model_or_inventory_missing"],
                "warnings": [],
                "required_confirmations": ["study_geometry_gate"],
            }
            blockers.append("study: 模型或盘点缺失，无法验证 study geometry_gate")
    else:
        study_binding = standalone_binding(bundle.model_path)
        chain_warnings.extend(study_binding.get("warnings") or [])
    if workflow_error is not None:
        blockers.append(f"workflow: {workflow_error}")
    if workflow_confirm_needed and "allow_model_default_material" not in required_confirmations:
        required_confirmations.append("allow_model_default_material")
    if chain_gate is not None:
        if chain_gate.blocker:
            blockers.append(chain_gate.blocker)
        if chain_gate.selection_required and "chain_selection" not in required_confirmations:
            required_confirmations.append("chain_selection")
        chain_warnings.extend(chain_gate.warnings)
    non_bolt_families = [f for f in families if f != "bolt_connections"]
    structured_chain = bool(
        chain_gate
        and (
            chain_gate.route == "shared_model"
            or (chain_gate.steps and len(chain_gate.steps) > 1)
        )
    )
    if case.workflow is None and case.analysis_chain is None and not (
        chain_gate and chain_gate.selection_required
    ):
        if len(non_bolt_families) > 1:
            if any(f.startswith("steady_thermal") for f in non_bolt_families) and "static" in non_bolt_families:
                blockers.append("thermal + static coupled prototype exists but is not exposed through the unified case DAG")
            else:
                blockers.append("multi-physics analysis families are not one-shot composable yet")
        if case.thermal is not None and len(case.thermal.sources) != 1:
            blockers.append("steady_thermal resolver currently accepts exactly one heat source")
        if case.shock is not None and getattr(case.shock, "kind", None) != "srs":
            blockers.append("only shock.kind='srs' is routed in run_case; time_history/PSD shock unsupported")
        if case.shock is not None and getattr(case.shock, "direction", None) not in ("X", "Y", "Z"):
            blockers.append("SRS prototype accepts only positive global axes X/Y/Z")
        if case.random_vibration is not None:
            if case.random_vibration.direction not in ("X", "Y", "Z"):
                blockers.append("random-vibration prototype accepts only positive global axes X/Y/Z")
            if case.random_vibration.damping_ratio is not None:
                blockers.append("random-vibration damping is fixed by template default (1%); explicit damping_ratio rejected")
        if len(case.materials) > 1 and ("thermal" in families or "random_vibration" in families or any(f.startswith("shock") for f in families)):
            blockers.append("multi-material routed static only; multi-material thermal/dynamic not verified")
    if (
        workflow_route is not None
        and workflow_error is None
        and inventory_data is not None
        and bundle.model_path.is_file()
        and not (chain_gate and chain_gate.blocker)
    ):
        try:
            if allow_model_default_material or workflow_confirm_needed:
                _build_workflow_resolved(
                    case,
                    inventory_data,
                    workflow_route,
                    element_size_mm,
                    allow_model_default_material=True,
                )
            else:
                _build_workflow_resolved(
                    case, inventory_data, workflow_route, element_size_mm
                )
        except Exception as exc:
            blockers.append(f"workflow resolver scope: {exc}")
    if case.requested_metrics:
        blockers.append("requested_metrics is non-empty but no resolver consumes it; leave empty for now")
    rules = set(case.selection_rules)
    required: list[str] = []
    required += [m.target for m in case.materials]
    required += [s.target for s in case.supports]
    required += [l.target for l in case.loads]
    if case.thermal:
        required += [s.target for s in case.thermal.sources]
        required += list(case.thermal.convection_targets)
    if case.harmonic_response is not None:
        required.append(case.harmonic_response.excitation.target)
    if case.transient_structural is not None:
        required.append(case.transient_structural.excitation.target)
    if case.topology_optimization is not None:
        required.append(case.topology_optimization.design_region)
        required += list(case.topology_optimization.exclude_regions)
    for bolt in case.bolts:
        if bolt.reference_body is not None:
            required.append(bolt.reference_body)
        if bolt.mobile_body is not None:
            required.append(bolt.mobile_body)
    missing_rules = sorted(set(required) - rules)
    if missing_rules:
        blockers.append("missing selection_rules: " + ", ".join(missing_rules))
    single_route = None
    route_error = None
    if not (chain_gate and (chain_gate.selection_required or chain_gate.blocker)):
        try:
            single_route = classify_case(
                case,
                allow_model_default_material=(
                    allow_model_default_material or workflow_confirm_needed
                ),
            )
        except Exception as exc:  # plan should return rejection reason, not crash
            route_error = str(exc)
    bolt_resolution_info: dict[str, Any] | None = None
    if (
        case.bolts
        and route_error is None
        and single_route in ("static_loads", "static_multimaterial")
        and inventory_data is not None
        and bundle.model_path.is_file()
    ):
        try:
            base_resolved, bolt_resolved, _combined = _resolve_static_route_for_case(
                case, inventory_data, element_size_mm=element_size_mm
            )
        except Exception as exc:
            blockers.append(f"bolts: {exc}")
        else:
            bolt_resolution_info = bolt_resolved.to_dict() if bolt_resolved is not None else None
    mesh_gate_info = mesh_gate(case)
    ask_message = (
        "mesh.decision=ask 待用户决策；请先询问用户网格方案（default / explicit / convergence）后修改 case.mesh"
    )
    if mesh_gate_info["pending"]:
        blockers.append(ask_message)
        required_confirmations.append("mesh_decision")
    mesh_decision = mesh_gate_info.get("decision", "default")
    if mesh_decision not in ("ask", "convergence"):
        try:
            _resolve_mesh_options(case, element_size_mm=cli_element_size_mm)
        except ValueError as exc:
            blockers.append(f"mesh: {exc}")
    if isinstance(inventory_data, dict):
        try:
            _validate_case_mesh_refinements(case, inventory_data)
        except ValueError as exc:
            blockers.append(str(exc))
    if (
        route_error is None
        and workflow_error is None
        and case.workflow is None
        and workflow_route is None
        and bundle.model_path.is_file()
        and inv_path.is_file()
        and inventory_data is not None
        and not missing_rules
        and not blockers
        and not (chain_gate and (chain_gate.selection_required or chain_gate.blocker))
    ):
        mesh_options_for_check = None
        if mesh_decision in ("default", "explicit"):
            try:
                mesh_options_for_check, _ = _resolve_mesh_options(
                    case, element_size_mm=cli_element_size_mm
                )
            except ValueError as exc:
                blockers.append(f"mesh: {exc}")
        if not blockers:
            try:
                _prepare_route(
                    case,
                    inventory_data,
                    element_size_mm=element_size_mm,
                    allow_model_default_material=allow_model_default_material,
                    mesh_options=mesh_options_for_check,
                )
            except Exception as exc:
                detail = str(exc)
                if "allow_model_default_material" in detail and not allow_model_default_material:
                    try:
                        _prepare_route(
                            case,
                            inventory_data,
                            element_size_mm=element_size_mm,
                            allow_model_default_material=True,
                            mesh_options=mesh_options_for_check,
                        )
                    except Exception as exc2:
                        blockers.append(f"resolver: {exc2}")
                    else:
                        required_confirmations.append("allow_model_default_material")
                elif "allow_non_cylindrical_faces" in detail:
                    required_confirmations.append("allow_non_cylindrical_faces")
                else:
                    blockers.append(f"resolver: {detail}")
    hard_blockers = [item for item in blockers if item != ask_message]
    if route_error is not None or missing_rules or hard_blockers:
        next_action = "fix_input"
    elif mesh_gate_info["pending"] or required_confirmations:
        next_action = "confirm_required"
    elif mesh_decision == "convergence":
        next_action = "run_convergence"
    else:
        next_action = "run_once"
    next_action_labels = {
        "fix_input": "需修改输入",
        "confirm_required": "待确认",
        "run_convergence": "做收敛研究",
        "run_once": "可单次运行",
    }
    if next_action == "run_convergence":
        recommended_command = (
            f"cae-auto mesh-convergence {case_path} --run-id <run_id>"
        )
    elif (
        next_action == "confirm_required"
        and "allow_model_default_material" in required_confirmations
    ):
        if mesh_decision == "convergence":
            recommended_command = (
                f"cae-auto mesh-convergence {case_path} --run-id <run_id> --allow-model-default-material"
            )
        else:
            recommended_command = (
                f"cae-auto run-case {case_path} --run-id <run_id> --allow-model-default-material"
            )
    elif next_action == "confirm_required":
        recommended_command = None
    elif next_action == "run_once":
        recommended_command = f"cae-auto run-case {case_path} --run-id <run_id>"
    else:
        recommended_command = None
    one_shot = bool(
        next_action == "run_once"
        and route_error is None
        and single_route is not None
        and not case.requested_metrics
        and not missing_rules
        and not blockers
        and bundle.model_path.is_file()
        and inv_path.is_file()
    )
    issues = [
        {"code": "blocker", "severity": "blocker", "message": item}
        for item in blockers
    ] + [
        {
            "code": "confirmation",
            "severity": "confirmation",
            "message": f"需要用户确认: {item}",
        }
        for item in required_confirmations
    ] + [
        {"code": "chain_warning", "severity": "warning", "message": item}
        for item in chain_warnings
    ]
    modal_plan_info: dict[str, Any] | None = None
    if case.random_vibration is not None:
        try:
            from cae_auto.planning.modal_plan import resolve_rv_modal_plan

            modal_plan = resolve_rv_modal_plan(case.random_vibration)
            modal_plan_info = modal_plan.to_dict()
            if modal_plan.source == "legacy_default":
                issues.append(
                    {
                        "code": "modal_coverage_hint",
                        "severity": "warning",
                        "message": "random_vibration 未配置 maximum_modes/target_frequency_hz，"
                        "将沿用 6 阶；若 PSD 上限较高，求解后需复核模态覆盖",
                    }
                )
        except Exception as exc:
            issues.append({"code": "modal_plan", "severity": "warning", "message": str(exc)})
    capability_route = single_route or workflow_route or (
        chain_gate.route if chain_gate is not None else None
    )
    try:
        from cae_auto.capability import capability_for_route

        capability_info = capability_for_route(capability_route)
    except Exception as exc:  # pragma: no cover - defensive
        capability_info = {
            "route": capability_route,
            "status": "blocked",
            "verified_revision": None,
            "verified_matrix_ref": None,
            "limitations": [f"capability 计算失败: {type(exc).__name__}: {exc}"],
            "required_confirmations": [],
        }
    return {
        "case_id": case.case_id,
        "capability": capability_info,
        "study_binding": study_binding,
        "model_path": str(bundle.model_path),
        "model_exists": bundle.model_path.is_file(),
        "inventory_path": str(inv_path),
        "inventory_exists": inv_path.is_file(),
        "requested_families": families,
        "materials_count": len(case.materials),
        "required_selectors": sorted(set(required)),
        "missing_selection_rules": missing_rules,
        "single_route": single_route,
        "one_shot_supported": one_shot,
        "next_action": next_action,
        "next_action_label_zh": next_action_labels[next_action],
        "required_confirmations": required_confirmations,
        "recommended_command": recommended_command,
        "issues": issues,
        "preflight_version": "1.0",
        "route_error": route_error,
        "blockers": blockers,
        "workflow_plan": workflow_dict,
        "analysis_chain": (
            {
                "chain_id": chain_gate.chain_id,
                "steps": list(chain_gate.steps),
                "route": chain_gate.route,
                "link_type": chain_gate.link_type,
                "status": chain_gate.status,
                "feasibility": chain_gate.feasibility,
                "selection_source": chain_gate.selection_source,
                "selection_required": chain_gate.selection_required,
            }
            if chain_gate is not None
            else None
        ),
        "chain_gate": chain_gate.to_dict() if chain_gate is not None else None,
        "chain_options": list(chain_gate.options) if chain_gate is not None else [],
        "chain_audit": chain_gate.audit if chain_gate is not None else {},
        "bolt_resolution": bolt_resolution_info,
        "mesh_gate": mesh_gate_info,
        "modal_plan": modal_plan_info,
    }


@dataclass(frozen=True)
class PipelineOutcome:
    case_id: str
    run_id: str
    analysis: str
    status: str
    run_dir: str
    manifest_path: str | None
    manifest_verified: bool | None
    transport_ok: bool
    duration_s: float | None
    metrics: dict[str, Any] = field(default_factory=dict)
    assumptions: tuple[str, ...] = ()
    error: str | None = None
    warnings: tuple[str, ...] = ()
    input_hashes: dict[str, str | None] = field(default_factory=dict)
    mesh_decision: str | None = None
    timing: dict[str, Any] = field(default_factory=dict)
    verification: dict[str, Any] = field(default_factory=dict)
    trust_state: dict[str, Any] = field(default_factory=dict)
    capability_snapshot: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _validate_contact_policy(case: CaseSpec) -> None:
    """Reject contact policies that are declared but not implemented yet."""
    contacts = getattr(case, "contacts", None)
    if contacts is None:
        return
    if contacts.policy in ("frictionless", "frictional"):
        raise UnsupportedPipelineCase(
            f"contacts.policy={contacts.policy!r} 尚未实现（当前仅支持 bonded / "
            "user_review_required）；不能让 Mechanical 自动生成的接触默默决定语义，"
            "请改为显式 bonded（需回读证据）或 user_review_required（未确认，禁止正式采用）"
        )


def classify_case(
    case: CaseSpec, *, allow_model_default_material: bool = False
) -> str:
    """Choose one verified route or reject mixed/unimplemented scopes explicitly."""
    _validate_contact_policy(case)
    for bolt in case.bolts:
        if bolt.connection != "beam":
            raise UnsupportedPipelineCase(
                f"螺栓 {bolt.id!r} 的 connection={bolt.connection!r} 尚未接入统一流水线；"
                "当前仅支持 connection='beam' 的简化等效梁连接"
            )
        missing_beam = bolt.beam_missing_requirements()
        if missing_beam:
            raise UnsupportedPipelineCase(
                f"螺栓 {bolt.id!r} 使用 connection='beam'（默认值）但缺少 "
                + "、".join(missing_beam)
                + "；请补全 diameter_mm/effective_diameter_mm 与 reference_body/mobile_body"
            )
    if case.requested_metrics:
        raise UnsupportedPipelineCase(
            "requested_metrics 非空但当前没有 resolver 消费；请留空（workflow 请按步骤声明输出）"
        )
    if case.analysis_chain is not None:
        if case.workflow is not None:
            try:
                plan_workflow(
                    case,
                    allow_model_default_material=allow_model_default_material,
                )
            except ValueError as exc:
                raise UnsupportedPipelineCase(
                    f"analysis_chain 与 workflow 不一致或不受支持: {exc}"
                ) from exc
        gate = evaluate_chain_gate(case)
        if gate.blocker:
            raise UnsupportedPipelineCase(gate.blocker)
        if gate.route == "shared_model":
            return "shared_model"
        if gate.chain_id == "static_structural":
            return (
                "static_multimaterial"
                if len(case.materials) > 1
                else "static_loads"
            )
        if gate.route:
            return gate.route
        raise UnsupportedPipelineCase(
            f"analysis_chain 未解析出可执行 route: {case.analysis_chain!r}"
        )
    if case.workflow is not None:
        try:
            return plan_workflow(
                case,
                allow_model_default_material=allow_model_default_material,
            ).route
        except ValueError as exc:
            raise UnsupportedPipelineCase(f"workflow 不受支持: {exc}") from exc
    present: set[str] = set()
    if case.thermal is not None:
        present.add("thermal")
    if case.transient_thermal is not None:
        present.add("transient_thermal")
    if case.loads:
        present.add("loads")
    if case.gravity is not None:
        present.add("gravity")
    if case.random_vibration is not None:
        present.add("random_vibration")
    if case.shock is not None:
        present.add("shock")
    if case.coupling is not None:
        present.add("coupling")
    if case.harmonic_response is not None:
        present.add("harmonic_response")
    if case.transient_structural is not None:
        present.add("transient_structural")
    if case.fatigue is not None:
        present.add("fatigue")
    if case.topology_optimization is not None:
        present.add("topology_optimization")

    consumed: set[str]
    if case.transient_thermal is not None:
        raise UnsupportedPipelineCase(
            "transient_thermal 需要显式 analysis_chain"
            "（transient_thermal 或 steady_thermal_transient_thermal）；见 cae-auto chains"
        )
    if case.harmonic_response is not None:
        route, consumed = "harmonic_response", {"harmonic_response"}
    elif case.transient_structural is not None:
        route, consumed = "transient_structural", {"transient_structural"}
    elif case.shock is not None:
        if getattr(case.shock, "kind", None) != "srs":
            raise UnsupportedPipelineCase(
                f"统一流水线只接入 shock.kind='srs'；收到 {getattr(case.shock, 'kind', None)!r}"
            )
        route, consumed = "response_spectrum_srs", {"shock"}
    elif case.coupling is not None:
        if case.thermal is None:
            raise UnsupportedPipelineCase("coupling 需要 thermal 输入")
        route, consumed = "thermal_structural_one_way", {"coupling", "thermal"}
    else:
        active: list[str] = []
        if case.thermal is not None:
            active.append("thermal")
        if case.random_vibration is not None:
            active.append("random_vibration")
        if case.loads or case.gravity is not None:
            active.append("static")
        if not active:
            raise UnsupportedPipelineCase("case 没有可调度的机械/热/随机振动输入")
        if len(active) > 1:
            raise UnsupportedPipelineCase(
                "一次 run_case 当前只支持单一分析族，不能把组合输入静默拆分或叠加；收到: "
                + " + ".join(active)
                + "。热-结构耦合已有原型但尚无完整组合契约调度，请先运行单一分析或等待集成"
            )
        family = active[0]
        if family == "thermal":
            route, consumed = "steady_thermal", {"thermal"}
        elif family == "random_vibration":
            route, consumed = "random_vibration", {"random_vibration"}
        else:
            route = (
                "static_multimaterial"
                if len(case.materials) > 1
                else "static_loads"
            )
            consumed = {"loads", "gravity"}
    extra = sorted(present - consumed)
    if extra:
        raise UnsupportedPipelineCase(
            f"{route} 单路由不能与其它分析族或顶层分析块叠加；未消费: {', '.join(extra)}"
        )
    if case.bolts and route not in ("static_loads", "static_multimaterial"):
        raise UnsupportedPipelineCase(
            "螺栓简化等效梁连接当前只支持 static_loads / static_multimaterial 静态路由；"
            f"收到路由 {route!r}，尚未支持该组合"
        )
    return route


def _resolve_static_loads_for_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
):
    """Resolve static_loads, optionally adding simplified beam bolt connections."""

    if not case.bolts:
        base = build_static_loads_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        return base, None, base.setup
    base_case = case.model_copy(update={"bolts": []})
    base = build_static_loads_setup_from_case(
        base_case, inventory, element_size_mm=element_size_mm
    )
    bolt_resolved = build_bolt_connection_from_case(case, inventory)
    bolt_bodies = {
        hole.reference_body_index for hole in bolt_resolved.holes
    } | {hole.mobile_body_index for hole in bolt_resolved.holes}
    missing = sorted(bolt_bodies - set(base.active_body_ids))
    if missing:
        raise UnsupportedPipelineCase(
            "螺栓连接的参考/移动实体索引 "
            f"{missing} 不在 static_loads 的材料目标活动体 {list(base.active_body_ids)} 中；"
            "请让 materials.target 同时覆盖腔体与盖板等被连接零件"
        )
    pairs = tuple(
        (hole.reference_body_index, hole.mobile_body_index)
        for hole in bolt_resolved.holes
    )
    combined = replace(
        base.setup,
        bolts=bolt_resolved.bolts,
        bolt_materials=bolt_resolved.materials,
        bolt_body_pairs=pairs,
    )
    combined.validate()
    return base, bolt_resolved, combined


def _resolve_multimaterial_for_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
):
    """Resolve static_multimaterial, optionally adding simplified beam bolt connections."""

    if not case.bolts:
        base = build_multimaterial_static_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        return base, None, base.setup
    base_case = case.model_copy(update={"bolts": []})
    base = build_multimaterial_static_setup_from_case(
        base_case, inventory, element_size_mm=element_size_mm
    )
    bolt_resolved = build_bolt_connection_from_case(case, inventory)
    bolt_bodies = {
        hole.reference_body_index for hole in bolt_resolved.holes
    } | {hole.mobile_body_index for hole in bolt_resolved.holes}
    missing = sorted(bolt_bodies - set(base.active_body_ids))
    if missing:
        raise UnsupportedPipelineCase(
            "螺栓连接的参考/移动实体索引 "
            f"{missing} 不在 static_multimaterial 的材料目标活动体 {list(base.active_body_ids)} 中；"
            "请让 materials.target 覆盖全部被连接零件（每个实体都必须显式绑定材料）"
        )
    pairs = tuple(
        (hole.reference_body_index, hole.mobile_body_index)
        for hole in bolt_resolved.holes
    )
    combined = replace(
        base.setup,
        bolts=bolt_resolved.bolts,
        bolt_materials=bolt_resolved.materials,
        bolt_body_pairs=pairs,
    )
    combined.validate()
    return base, bolt_resolved, combined


def _resolve_static_route_for_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
):
    if len(case.materials) > 1:
        return _resolve_multimaterial_for_case(
            case, inventory, element_size_mm=element_size_mm
        )
    return _resolve_static_loads_for_case(
        case, inventory, element_size_mm=element_size_mm
    )


# Mechanical Quantity strings look like "1.2E-02 [mm]" or "95.0 [Pa]"; bare
# numbers are accepted as already being in the target SI unit family.
_INVENTORY_HASH_MISSING_MSG = (
    "inventory 缺少 model_sha256（旧版盘点）；无法核对盘点与当前模型是否同一文件，"
    "请对当前模型重新运行 inventory；如确需使用未验证盘点，"
    "显式传入 --allow-unverified-inventory"
)


def _inventory_binding_status(
    inventory: dict[str, Any], model_path: Path
) -> tuple[str, str | None]:
    """Compare an inventory's recorded model hash with the current model file."""

    recorded = inventory.get("model_sha256")
    if not isinstance(recorded, str) or not recorded.strip():
        return "missing", _INVENTORY_HASH_MISSING_MSG
    current = sha256_file(model_path).lower()
    if recorded.strip().lower() != current:
        return (
            "mismatch",
            "inventory.model_sha256 与当前模型文件 SHA-256 不一致："
            f"inventory={recorded!r} model={current!r}；请对当前模型重新运行 inventory",
        )
    return "verified", None


def _validate_readback(after: dict[str, Any]) -> str | None:
    if not isinstance(after, dict) or not after:
        return "results_after_update.json 为空或不是 JSON 对象"
    status = after.get("readback_status")
    if status != "OK":
        detail = after.get("error") or "; ".join(
            f"{key}={after[key]!r}"
            for key in ("error", "analysis_error", "materials_error")
            if after.get(key)
        )
        return f"readback_status={status!r}" + (f"; {detail}" if detail else "")
    for key in ("error", "analysis_error", "materials_error"):
        if after.get(key):
            return f"readback 含失败标记 {key}={after[key]!r}"
    state_keys = [
        key
        for key in after
        if key in ("analysis_state", "solution_state")
        or key.endswith(("_analysis_state", "_solution_state"))
    ]
    if not state_keys:
        return "readback 缺少分析/求解状态字段（analysis_state/solution_state）"
    # Every analysis/solution state field present in the readback must be Solved;
    # a readback carrying only readback_status=OK without any state is rejected above.
    for key in state_keys:
        value = after[key]
        if value != "Solved":
            return f"readback 状态 {key}={value!r} 不是 Solved"
    return None


_VALID_MATERIAL_MODES = frozenset(
    {
        "model_default_unmodified",
        "modified_single_material_in_place",
        "imported_engineering_data_matml_per_body",
        "explicit_thermal_override",
        "library_thermal_override",
        "explicit_unified_override",
    }
)


def _validate_metrics(
    metrics: dict[str, Any], *, resolution: dict[str, Any] | None = None
) -> str | None:
    if not isinstance(metrics, dict) or not metrics:
        return "指标摘要为空"
    numeric_count = 0
    for key, value in metrics.items():
        if key.endswith(("_m", "_Pa", "_C", "_N", "_Hz", "_m3", "_kg", "_pct")):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"指标 {key} 缺失或不是数值: {value!r}"
            if not math.isfinite(float(value)):
                return f"指标 {key} 不是有限数: {value!r}"
            numeric_count += 1
        elif key in (
            "fatigue_life_max_cycles",
            "fatigue_life_min_cycles",
            "fatigue_damage_max",
            "fatigue_damage_min",
            "fatigue_safety_factor_max",
            "fatigue_safety_factor_min",
            "topology_iteration_number",
            "topology_density_min",
            "topology_density_max",
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return f"指标 {key} 缺失或不是数值: {value!r}"
            if not math.isfinite(float(value)):
                return f"指标 {key} 不是有限数: {value!r}"
            numeric_count += 1
        elif key.endswith("_state") and value != "Solved":
            return f"指标状态 {key}={value!r} 不是 Solved"
    if numeric_count == 0:
        return "指标摘要中没有数值指标"
    if "material_mode" in metrics:
        mode = metrics["material_mode"]
        if not isinstance(mode, str) or mode not in _VALID_MATERIAL_MODES:
            return f"material_mode 缺失或非法: {mode!r}"
        if (
            isinstance(resolution, dict)
            and isinstance(resolution.get("material_mode"), str)
            and resolution["material_mode"]
            and not _material_modes_compatible(resolution["material_mode"], mode)
        ):
            return (
                f"material_mode={mode!r} 与 resolved setup 不一致: "
                f"{resolution['material_mode']!r}"
            )
    if "material" in metrics and not isinstance(metrics["material"], dict):
        return f"material 摘要缺失或非法: {metrics['material']!r}"
    return None


_SHARED_MODEL_REQUIRED_METRICS: dict[str, tuple[tuple[str, str], ...]] = {
    "static_structural": (
        ("static_total_deformation_maximum", "length_m"),
        ("static_equivalent_stress_maximum", "stress_pa"),
        ("static_reaction_total", "force_n"),
    ),
    "steady_thermal": (
        ("steady_temperature_maximum", "temperature_c"),
        ("steady_temperature_minimum", "temperature_c"),
        ("steady_temperature_average", "temperature_c"),
    ),
    "transient_thermal": (
        ("transient_temperature_maximum", "temperature_c"),
        ("transient_temperature_minimum", "temperature_c"),
        ("transient_temperature_average", "temperature_c"),
        ("transient_temperature_maximum_over_time", "temperature_c"),
    ),
    "modal": (
        ("modal_first_frequency_Hz", "frequency_hz"),
        ("modal_max_frequency_Hz", "frequency_hz"),
    ),
}


def _validate_shared_model_result_keys(
    payload: dict[str, Any], kinds: list[str], label: str
) -> str | None:
    for kind in kinds:
        for key, unit_family in _SHARED_MODEL_REQUIRED_METRICS.get(kind, ()):
            if key not in payload or payload.get(key) is None:
                return f"{label} 缺少 shared_model {kind} 结果键 {key}"
            if _parse_quantity(payload.get(key), unit_family) is None:
                return (
                    f"{label} shared_model {kind} 结果键 {key} 缺失或无法解析: "
                    f"{payload.get(key)!r}"
                )
        if kind == "modal":
            freqs = payload.get("modal_frequencies_hz")
            if not isinstance(freqs, list) or not freqs:
                return f"{label} shared_model modal 缺少 modal_frequencies_hz"
    return None


def _normalize_face_ids(value: Any) -> tuple[int, ...] | None:
    """Normalize raw fixed/load face IDs from list or ' | '/',' separated text."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        parts = [part.strip() for part in re.split(r"[|,;\s]+", value.strip()) if part.strip()]
        items: list[Any] = parts
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        return None
    result: list[int] = []
    for item in items:
        if isinstance(item, bool):
            return None
        if isinstance(item, int):
            if item < 0:
                return None
            result.append(item)
        elif isinstance(item, str):
            try:
                number = int(item)
            except ValueError:
                return None
            if number < 0:
                return None
            result.append(number)
        else:
            return None
    return tuple(result)


def _collect_audits(node: Any, out: dict[str, tuple[int, ...]], depth: int = 0) -> None:
    if depth > 5:
        return
    if isinstance(node, dict):
        audits = node.get("audits")
        if isinstance(audits, list):
            for audit in audits:
                if not isinstance(audit, dict):
                    continue
                selector = audit.get("selector")
                ids = _normalize_face_ids(audit.get("resolved_ids"))
                if isinstance(selector, str) and selector.strip() and ids is not None:
                    out.setdefault(selector, ids)
        for key, value in node.items():
            if key == "audits":
                continue
            if isinstance(value, (dict, list)):
                _collect_audits(value, out, depth + 1)
    elif isinstance(node, list):
        for value in node:
            if isinstance(value, (dict, list)):
                _collect_audits(value, out, depth + 1)


def _material_modes_compatible(expected: str, actual: str) -> bool:
    if expected == actual:
        return True
    # 部分 resolver 用概念模式（explicit_thermal_override 等）描述材料来源，
    # 而 Mechanical 脚本实际记录的是落地方式（modified_single_material_in_place /
    # imported_engineering_data_matml_per_body）；这两类表示同一材料写法。
    override_modes = {
        "explicit_thermal_override",
        "library_thermal_override",
        "explicit_unified_override",
    }
    script_modes = {
        "modified_single_material_in_place",
        "imported_engineering_data_matml_per_body",
    }
    return expected in override_modes and actual in (override_modes | script_modes)


def _validate_resolution_reconciliation(
    route: str,
    raw: dict[str, Any],
    *,
    case: Any = None,
    resolution: dict[str, Any] | None = None,
) -> str | None:
    """Compare solver-reported fixed faces / loads / bolts with resolved setup."""
    audit_map: dict[str, tuple[int, ...]] = {}
    if isinstance(resolution, dict):
        _collect_audits(resolution, audit_map)
    if isinstance(resolution, dict):
        res_mode = resolution.get("material_mode")
        if (
            isinstance(res_mode, str)
            and res_mode
            and "material_mode" in raw
            and not _material_modes_compatible(res_mode, raw.get("material_mode"))
        ):
            return (
                f"results.json material_mode={raw.get('material_mode')!r} "
                f"与 resolved setup={res_mode!r} 不一致"
            )
    if case is None:
        return None

    def audit_ids(selector: Any) -> tuple[int, ...] | None:
        if not isinstance(selector, str):
            return None
        ids = audit_map.get(selector)
        if ids is not None:
            return ids
        rules = getattr(case, "selection_rules", None) or {}
        rule = rules.get(selector) if isinstance(rules, dict) else None
        if rule is not None:
            raw_ids = getattr(rule, "ids", None)
            if raw_ids is None and isinstance(rule, dict):
                raw_ids = rule.get("ids")
            return _normalize_face_ids(raw_ids)
        return None

    supports = getattr(case, "supports", None) or []
    raw_fixed = raw.get("fixed_face_ids")
    if raw_fixed is not None and supports:
        expected = audit_ids(getattr(supports[0], "target", None))
        if expected is not None:
            actual = _normalize_face_ids(raw_fixed)
            if actual is None:
                return f"results.json fixed_face_ids 非法: {raw_fixed!r}"
            if set(actual) != set(expected):
                return (
                    f"results.json fixed_face_ids={sorted(set(actual))} 与 resolved setup "
                    f"{sorted(set(expected))} 不一致"
                )

    loads = getattr(case, "loads", None) or []
    force_specs = [item for item in loads if getattr(item, "type", None) == "force"]
    pressure_specs = [item for item in loads if getattr(item, "type", None) == "pressure"]
    for raw_key, specs, label in (
        ("force_loads", force_specs, "force"),
        ("pressure_loads", pressure_specs, "pressure"),
    ):
        records = raw.get(raw_key)
        if not isinstance(records, list):
            continue
        if len(records) != len(specs):
            return (
                f"results.json {raw_key} 数量 {len(records)} 与 case {label} 载荷数量 "
                f"{len(specs)} 不一致"
            )
        expected_pairs: list[tuple[int, ...]] = []
        computable = True
        for spec in specs:
            expected = audit_ids(getattr(spec, "target", None))
            if expected is None:
                computable = False
                break
            expected_pairs.append(expected)
        if not computable:
            continue
        for index, (record, expected) in enumerate(zip(records, expected_pairs)):
            if not isinstance(record, dict):
                return f"results.json {raw_key}[{index}] 不是对象: {record!r}"
            if "face_ids" not in record:
                continue
            actual = _normalize_face_ids(record.get("face_ids"))
            if actual is None or set(actual) != set(expected):
                return (
                    f"results.json {raw_key}[{index}].face_ids={record.get('face_ids')!r} "
                    f"与 resolved setup {sorted(set(expected))} 不一致"
                )
    for raw_key, expected_count in (
        ("force_load_count", len(force_specs)),
        ("pressure_load_count", len(pressure_specs)),
        ("bolt_count", len(getattr(case, "bolts", None) or ())),
    ):
        if raw_key not in raw:
            continue
        actual_count = raw.get(raw_key)
        if (
            isinstance(actual_count, bool)
            or not isinstance(actual_count, int)
            or actual_count != expected_count
        ):
            return (
                f"results.json {raw_key}={actual_count!r} 与 resolved setup "
                f"期望 {expected_count} 不一致"
            )
    return None


def _validate_route_evidence(
    route: str,
    raw: dict[str, Any],
    *,
    case: Any = None,
    resolution: dict[str, Any] | None = None,
) -> str | None:
    """Route-specific semantic checks that go beyond metric parsing."""

    if not isinstance(raw, dict) or not raw:
        return "results.json 为空或不是 JSON 对象"
    if str(raw.get("setup_complete")) != "1":
        return f"setup_complete={raw.get('setup_complete')!r} 不是 '1'"
    if "bolts" in raw:
        bolts = raw.get("bolts")
        if not isinstance(bolts, list):
            return f"bolts={type(bolts).__name__} 不是列表"
        if raw.get("bolt_count") != len(bolts):
            return (
                f"bolt_count={raw.get('bolt_count')!r} 与 bolts 数量 {len(bolts)} 不一致"
            )
        for bolt in bolts:
            if not isinstance(bolt, dict) or not bolt.get("bolt_id"):
                return f"bolts 记录非法: {bolt!r}"
    reconciliation_error = _validate_resolution_reconciliation(
        route, raw, case=case, resolution=resolution
    )
    if reconciliation_error is not None:
        return reconciliation_error
    if route == "shared_model":
        raw_kinds = raw.get("kinds") or []
        if isinstance(raw_kinds, str):
            raw_kinds = [raw_kinds]
        key_error = _validate_shared_model_result_keys(raw, list(raw_kinds), "results.json")
        if key_error is not None:
            return key_error
        if raw.get("result_transfer_detected") is True:
            return "shared_model 检测到结果传递对象/链接（result_transfer_detected=true）"
        artifacts = raw.get("transfer_artifacts")
        if isinstance(artifacts, list) and artifacts:
            return f"shared_model 出现 transfer_artifacts={artifacts!r}"
        for kind, prefix in (
            ("static_structural", "static"),
            ("steady_thermal", "steady"),
            ("transient_thermal", "transient"),
            ("modal", "modal"),
        ):
            if kind not in (raw.get("kinds") or []):
                continue
            if raw.get(f"{prefix}_analysis_state") != "Solved":
                return f"{prefix}_analysis_state={raw.get(f'{prefix}_analysis_state')!r} 不是 Solved"
            if raw.get(f"{prefix}_solution_state") != "Solved":
                return f"{prefix}_solution_state={raw.get(f'{prefix}_solution_state')!r} 不是 Solved"
        if raw.get("modal_analysis_state") == "Solved" or "modal" in (raw.get("kinds") or []):
            freqs = raw.get("modal_frequencies_hz")
            if not isinstance(freqs, list) or not freqs:
                return "shared_model 含 modal 但 modal_frequencies_hz 缺失或为空"
            if any(
                not isinstance(item, (int, float)) or item != item or item <= 0.0
                for item in freqs
            ):
                return f"shared_model 含 modal 但 modal_frequencies_hz 非法: {freqs!r}"
        return None
    prefixes: tuple[str, ...] | None = None
    if route in (ROUTE_PRESTRESSED_MODAL, ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION):
        prefixes = ("static", "modal")
        if route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
            prefixes = ("static", "modal", "rv")
    elif route == ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE:
        prefixes = ("static", "modal", "harmonic")
    elif route == ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS:
        prefixes = ("static", "modal", "rs")
    elif route in (
        ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
        ROUTE_STATIC_TRANSIENT_STRUCTURAL,
    ):
        prefixes = ("static", "modal", "transient")
    if prefixes is not None:
        for prefix in prefixes:
            for suffix in ("state", "solution_state"):
                key = f"final_{prefix}_{suffix}"
                if raw.get(key) != "Solved":
                    return f"{key}={raw.get(key)!r} 不是 Solved"
    return None


def _build_workflow_resolved(
    case: CaseSpec,
    inventory: dict[str, Any],
    route: str,
    element_size_mm: float,
    *,
    allow_model_default_material: bool = False,
) -> Any:
    if route == ROUTE_PRESTRESSED_MODAL:
        return build_prestressed_modal_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
    if route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
        return build_prestressed_modal_random_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
    if route == "random_vibration":
        return build_modal_random_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
    if route == "response_spectrum_srs":
        return build_modal_shock_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
    if route == "thermal_static_chain":
        return build_thermal_static_chain_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
    if route == "static_fatigue":
        return build_fatigue_static_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
    if route == "harmonic_response":
        return build_harmonic_response_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
    if route == "transient_structural":
        return build_transient_structural_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
    if route == "static_topology_optimization":
        return build_topology_static_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
    if route == ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE:
        return build_prestressed_modal_harmonic_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
    if route in (
        ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
        ROUTE_STATIC_TRANSIENT_STRUCTURAL,
    ):
        return build_prestressed_modal_transient_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
    if route == ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS:
        return build_prestressed_modal_shock_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
    if route == ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL:
        return build_thermal_transient_chain_setup_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
    raise UnsupportedPipelineCase(f"workflow route 尚未接入 resolver: {route!r}")


def _source_file_changed(path: Path, frozen: bytes) -> bool:
    try:
        return path.read_bytes() != frozen
    except OSError:
        return True


def _ensure_source_unchanged(path: Path, frozen: bytes, label: str) -> None:
    """Fail closed if an input changed after its bytes were frozen."""

    try:
        current = path.read_bytes()
    except OSError as exc:
        raise ValueError(f"{label} 输入在准备期间不可读: {path}: {exc}") from exc
    if current != frozen:
        raise ValueError(
            f"{label} 输入在解析/准备期间被修改，拒绝继续执行: {path}"
        )


def _same_file_path(first: Path, second: Path) -> bool:
    try:
        if first.exists() and second.exists():
            return first.samefile(second)
    except OSError:
        pass
    return first.resolve() == second.resolve()


def _summarize_metrics(route: str, raw: dict[str, Any], after: dict[str, Any] | None = None) -> dict[str, Any]:
    if route in ("static_loads", "static_multimaterial"):
        metrics = {
            "max_total_deformation_m": _parse_quantity(raw.get("max_total_deformation"), "length_m"),
            "max_equivalent_stress_Pa": _parse_quantity(raw.get("max_equivalent_stress"), "stress_pa"),
            "reaction_total_N": _parse_quantity(raw.get("reaction_total"), "force_n"),
            "material_mode": raw.get("material_mode"),
        }
        for key in ("analysis_state", "solution_state"):
            if key in raw:
                metrics[key] = raw.get(key)
        if "bolts" in raw or "bolt_count" in raw:
            metrics["bolt_count"] = raw.get(
                "bolt_count", len(raw.get("bolts") or [])
            )
        return metrics
    if route == "steady_thermal":
        metrics = {
            "min_temperature_C": _parse_quantity(raw.get("min_temperature"), "temperature_c"),
            "max_temperature_C": _parse_quantity(raw.get("max_temperature"), "temperature_c"),
            "avg_temperature_C": _parse_quantity(raw.get("avg_temperature"), "temperature_c"),
            "material": raw.get("material"),
        }
        for key in ("analysis_state", "solution_state"):
            if key in raw:
                metrics[key] = raw.get(key)
        return metrics
    if route == "random_vibration":
        metrics = {
            "random_1sigma_directional_deformation_m": _parse_quantity(
                raw.get("baseline_rv_directional_deformation_maximum"), "length_m"
            ),
            "random_1sigma_equivalent_stress_Pa": _parse_quantity(
                raw.get("baseline_rv_equivalent_stress_maximum"), "stress_pa"
            ),
            "scaled_4x_directional_deformation_m": _parse_quantity(
                raw.get("scaled_rv_directional_deformation_maximum"), "length_m"
            ),
            "scaled_4x_equivalent_stress_Pa": _parse_quantity(
                raw.get("scaled_rv_equivalent_stress_maximum"), "stress_pa"
            ),
            "material_mode": raw.get("material_mode"),
        }
        for raw_key, metric_key in (
            ("final_modal_state", "modal_state"),
            ("final_modal_solution_state", "modal_solution_state"),
            ("final_rv_state", "rv_state"),
            ("final_rv_solution_state", "rv_solution_state"),
        ):
            if raw_key in raw:
                metrics[metric_key] = raw.get(raw_key)
        return metrics
    if route == "response_spectrum_srs":
        return {
            "shock_directional_deformation_max_m": _parse_quantity(
                raw.get("final_rs_directional_deformation_maximum"), "length_m"
            ),
            "shock_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("final_rs_equivalent_stress_maximum"), "stress_pa"
            ),
            "modal_state": raw.get("final_modal_state"),
            "response_spectrum_state": raw.get("final_rs_state"),
        }
    if route == "thermal_structural_one_way":
        readback = after or {}
        return {
            "temperature_max_C": _parse_quantity(
                readback.get("thermal_result_TemperatureResult_maximum"), "temperature_c"
            ),
            "temperature_min_C": _parse_quantity(
                readback.get("thermal_result_TemperatureResult_minimum"), "temperature_c"
            ),
            "structural_directional_deformation_max_m": _parse_quantity(
                readback.get("structural_result_DirectionalDeformation_maximum"), "length_m"
            ),
            "structural_directional_deformation_global_average_m": _parse_quantity(
                readback.get("structural_result_DirectionalDeformation_average"), "length_m"
            ),
            "structural_equivalent_stress_max_Pa": _parse_quantity(
                readback.get("structural_result_EquivalentStress_maximum"), "stress_pa"
            ),
            "thermal_state": readback.get("thermal_analysis_state"),
            "structural_state": readback.get("structural_analysis_state"),
        }
    if route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
        return {
            "static_total_deformation_max_m": _parse_quantity(
                raw.get("static_total_deformation_maximum"), "length_m"
            ),
            "static_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("static_equivalent_stress_maximum"), "stress_pa"
            ),
            "static_reaction_total_N": _parse_quantity(
                raw.get("static_reaction_total"), "force_n"
            ),
            "random_1sigma_directional_deformation_m": _parse_quantity(
                raw.get("baseline_rv_directional_deformation_maximum"), "length_m"
            ),
            "random_1sigma_equivalent_stress_Pa": _parse_quantity(
                raw.get("baseline_rv_equivalent_stress_maximum"), "stress_pa"
            ),
            "scaled_4x_directional_deformation_m": _parse_quantity(
                raw.get("scaled_rv_directional_deformation_maximum"), "length_m"
            ),
            "scaled_4x_equivalent_stress_Pa": _parse_quantity(
                raw.get("scaled_rv_equivalent_stress_maximum"), "stress_pa"
            ),
            "material_mode": raw.get("material_mode"),
            "static_state": raw.get("final_static_state"),
            "modal_state": raw.get("final_modal_state"),
            "random_vibration_state": raw.get("final_rv_state"),
        }
    if route == ROUTE_PRESTRESSED_MODAL:
        return {
            "static_total_deformation_max_m": _parse_quantity(
                raw.get("static_total_deformation_maximum"), "length_m"
            ),
            "static_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("static_equivalent_stress_maximum"), "stress_pa"
            ),
            "static_reaction_total_N": _parse_quantity(
                raw.get("static_reaction_total"), "force_n"
            ),
            "material_mode": raw.get("material_mode"),
            "static_state": raw.get("final_static_state"),
            "modal_state": raw.get("final_modal_state"),
        }
    if route == "thermal_static_chain":
        material = raw.get("material") if isinstance(raw.get("material"), dict) else {}
        return {
            "temperature_max_C": _parse_quantity(
                after.get("thermal_result_TemperatureResult_maximum") if after else None,
                "temperature_c",
            ),
            "temperature_min_C": _parse_quantity(
                after.get("thermal_result_TemperatureResult_minimum") if after else None,
                "temperature_c",
            ),
            "temperature_avg_C": _parse_quantity(
                after.get("thermal_result_TemperatureResult_average") if after else None,
                "temperature_c",
            ),
            "structural_total_deformation_max_m": _parse_quantity(
                after.get("structural_result_TotalDeformation_maximum") if after else None,
                "length_m",
            ),
            "structural_equivalent_stress_max_Pa": _parse_quantity(
                after.get("structural_result_EquivalentStress_maximum") if after else None,
                "stress_pa",
            ),
            "structural_reaction_total_N": _parse_quantity(
                after.get("structural_result_ForceReaction_total") if after else None,
                "force_n",
            ),
            "material_mode": (
                raw.get("material_mode") or material.get("mode")
            ),
            "thermal_state": after.get("thermal_analysis_state") if after else None,
            "structural_state": after.get("structural_analysis_state") if after else None,
            "imported_temperature_state": (
                after.get("structural_imported_body_temperature_state") if after else None
            ),
        }
    if route == "static_fatigue":
        return {
            "max_total_deformation_m": _parse_quantity(raw.get("max_total_deformation"), "length_m"),
            "max_equivalent_stress_Pa": _parse_quantity(raw.get("max_equivalent_stress"), "stress_pa"),
            "reaction_total_N": _parse_quantity(raw.get("reaction_total"), "force_n"),
            "fatigue_life_max_cycles": raw.get("fatigue_life_maximum_cycles"),
            "fatigue_life_min_cycles": raw.get("fatigue_life_minimum_cycles"),
            "fatigue_damage_max": raw.get("fatigue_damage_maximum"),
            "fatigue_damage_min": raw.get("fatigue_damage_minimum"),
            "fatigue_safety_factor_max": raw.get("fatigue_safety_factor_maximum"),
            "fatigue_safety_factor_min": raw.get("fatigue_safety_factor_minimum"),
            "material_mode": raw.get("material_mode"),
            "analysis_state": raw.get("fatigue_analysis_state_after_solve"),
            "solution_state": raw.get("fatigue_solution_state_after_solve"),
            "fatigue_state": raw.get("fatigue_tool_state_after_solve"),
        }
    if route == "harmonic_response":
        requested = raw.get("requested_outputs")
        if isinstance(requested, str) and requested.strip():
            requested_names = {
                item.strip() for item in requested.split("|") if item.strip()
            }
            include_deformation = "total_deformation" in requested_names
            include_stress = "equivalent_stress" in requested_names
        else:
            # Older results.json payloads predate requested_outputs; keep the
            # historical both-results summary so they stay readable.
            include_deformation = include_stress = True
        metrics = {}
        if include_deformation:
            metrics["harmonic_total_deformation_max_m"] = _parse_quantity(
                raw.get("harmonic_total_deformation_maximum"), "length_m"
            )
            metrics["harmonic_peak_frequency_Hz"] = _parse_quantity(
                raw.get("harmonic_total_deformation_reported_frequency"), "frequency_hz"
            )
        if include_stress:
            metrics["harmonic_equivalent_stress_max_Pa"] = _parse_quantity(
                raw.get("harmonic_equivalent_stress_maximum"), "stress_pa"
            )
            metrics["harmonic_peak_stress_frequency_Hz"] = _parse_quantity(
                raw.get("harmonic_equivalent_stress_reported_frequency"), "frequency_hz"
            )
        metrics["material_mode"] = raw.get("material_mode")
        metrics["modal_state"] = raw.get("final_modal_state")
        metrics["harmonic_state"] = raw.get("final_harmonic_state")
        for raw_key, metric_key in (
            ("final_modal_solution_state", "modal_solution_state"),
            ("final_harmonic_solution_state", "harmonic_solution_state"),
        ):
            if raw_key in raw:
                metrics[metric_key] = raw.get(raw_key)
        return metrics
    if route == "transient_structural":
        return {
            "transient_max_total_deformation_m": _parse_quantity(
                raw.get("max_total_deformation_over_time"), "length_m"
            ),
            "transient_max_equivalent_stress_Pa": _parse_quantity(
                raw.get("max_equivalent_stress_over_time"), "stress_pa"
            ),
            "material_mode": raw.get("material_mode"),
            "modal_state": raw.get("final_modal_state"),
            "transient_state": raw.get("final_transient_state"),
        }
    if route == "static_topology_optimization":
        readback = after or {}
        return {
            "static_total_deformation_max_m": _parse_quantity(
                raw.get("max_total_deformation"), "length_m"
            ),
            "static_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("max_equivalent_stress"), "stress_pa"
            ),
            "static_reaction_total_N": _parse_quantity(
                raw.get("reaction_total"), "force_n"
            ),
            "topology_original_volume_m3": _parse_quantity(
                raw.get("topology_original_volume"), "volume_m3"
            ),
            "topology_final_volume_m3": _parse_quantity(
                raw.get("topology_final_volume"), "volume_m3"
            ),
            "topology_original_mass_kg": _parse_quantity(
                raw.get("topology_original_mass"), "mass_kg"
            ),
            "topology_final_mass_kg": _parse_quantity(
                raw.get("topology_final_mass"), "mass_kg"
            ),
            "topology_percent_volume_of_original_pct": _parse_quantity(
                raw.get("topology_percent_volume_of_original"), "percent"
            ),
            "topology_percent_mass_of_original_pct": _parse_quantity(
                raw.get("topology_percent_mass_of_original"), "percent"
            ),
            "topology_iteration_number": _parse_quantity(
                raw.get("topology_iteration_number"), "percent"
            ),
            "topology_density_min": _parse_quantity(
                raw.get("topology_density_minimum"), "percent"
            ),
            "topology_density_max": _parse_quantity(
                raw.get("topology_density_maximum"), "percent"
            ),
            "material_mode": raw.get("material_mode"),
            "static_state": raw.get("static_state"),
            "static_solution_state": raw.get("static_solution_state"),
            "topology_state": raw.get("topology_state"),
            "topology_solution_state": raw.get("topology_solution_state"),
            "topology_density_state": raw.get("topology_density_state")
            or readback.get("topology_density_state"),
            "topology_warnings": raw.get("warnings") or [],
        }
    if route == ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE:
        requested = raw.get("requested_outputs")
        if isinstance(requested, str) and requested.strip():
            requested_names = {
                item.strip() for item in requested.split("|") if item.strip()
            }
            include_deformation = "total_deformation" in requested_names
            include_stress = "equivalent_stress" in requested_names
        else:
            include_deformation = include_stress = True
        metrics = {
            "static_total_deformation_max_m": _parse_quantity(
                raw.get("static_total_deformation_maximum"), "length_m"
            ),
            "static_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("static_equivalent_stress_maximum"), "stress_pa"
            ),
            "static_reaction_total_N": _parse_quantity(
                raw.get("static_reaction_total"), "force_n"
            ),
            "material_mode": raw.get("material_mode"),
            "static_state": raw.get("final_static_state"),
            "modal_state": raw.get("final_modal_state"),
            "harmonic_state": raw.get("final_harmonic_state"),
            "static_solution_state": raw.get("final_static_solution_state"),
            "modal_solution_state": raw.get("final_modal_solution_state"),
            "harmonic_solution_state": raw.get("final_harmonic_solution_state"),
        }
        if include_deformation:
            metrics["harmonic_total_deformation_max_m"] = _parse_quantity(
                raw.get("harmonic_total_deformation_maximum"), "length_m"
            )
            metrics["harmonic_peak_frequency_Hz"] = _parse_quantity(
                raw.get("harmonic_total_deformation_reported_frequency"), "frequency_hz"
            )
        if include_stress:
            metrics["harmonic_equivalent_stress_max_Pa"] = _parse_quantity(
                raw.get("harmonic_equivalent_stress_maximum"), "stress_pa"
            )
            metrics["harmonic_peak_stress_frequency_Hz"] = _parse_quantity(
                raw.get("harmonic_equivalent_stress_reported_frequency"), "frequency_hz"
            )
        return metrics
    if route in (
        ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
        ROUTE_STATIC_TRANSIENT_STRUCTURAL,
    ):
        return {
            "static_total_deformation_max_m": _parse_quantity(
                raw.get("static_total_deformation_maximum"), "length_m"
            ),
            "static_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("static_equivalent_stress_maximum"), "stress_pa"
            ),
            "static_reaction_total_N": _parse_quantity(
                raw.get("static_reaction_total"), "force_n"
            ),
            "transient_max_total_deformation_m": _parse_quantity(
                raw.get("max_total_deformation_over_time"), "length_m"
            ),
            "transient_max_equivalent_stress_Pa": _parse_quantity(
                raw.get("max_equivalent_stress_over_time"), "stress_pa"
            ),
            "material_mode": raw.get("material_mode"),
            "static_state": raw.get("final_static_state"),
            "modal_state": raw.get("final_modal_state"),
            "transient_state": raw.get("final_transient_state"),
            "static_solution_state": raw.get("final_static_solution_state"),
            "modal_solution_state": raw.get("final_modal_solution_state"),
            "transient_solution_state": raw.get("final_transient_solution_state"),
        }
    if route == ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS:
        return {
            "static_total_deformation_max_m": _parse_quantity(
                raw.get("static_total_deformation_maximum"), "length_m"
            ),
            "static_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("static_equivalent_stress_maximum"), "stress_pa"
            ),
            "static_reaction_total_N": _parse_quantity(
                raw.get("static_reaction_total"), "force_n"
            ),
            "shock_directional_deformation_max_m": _parse_quantity(
                raw.get("final_rs_directional_deformation_maximum"), "length_m"
            ),
            "shock_equivalent_stress_max_Pa": _parse_quantity(
                raw.get("final_rs_equivalent_stress_maximum"), "stress_pa"
            ),
            "material_mode": raw.get("material_mode"),
            "static_state": raw.get("final_static_state"),
            "modal_state": raw.get("final_modal_state"),
            "response_spectrum_state": raw.get("final_rs_state"),
            "static_solution_state": raw.get("final_static_solution_state"),
            "modal_solution_state": raw.get("final_modal_solution_state"),
            "response_spectrum_solution_state": raw.get("final_rs_solution_state"),
        }
    if route == "transient_thermal":
        metrics = {
            "min_temperature_C": _parse_quantity(
                raw.get("min_temperature"), "temperature_c"
            ),
            "max_temperature_C": _parse_quantity(
                raw.get("max_temperature"), "temperature_c"
            ),
            "avg_temperature_C": _parse_quantity(
                raw.get("avg_temperature"), "temperature_c"
            ),
            "material": raw.get("material"),
        }
        for key in ("analysis_state", "solution_state"):
            if key in raw:
                metrics[key] = raw.get(key)
        return metrics
    if route == ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL:
        readback = after or {}
        material = readback.get("material") if isinstance(readback.get("material"), dict) else {}
        return {
            "steady_temperature_max_C": _parse_quantity(
                readback.get("steady_thermal_result_TemperatureResult_maximum"),
                "temperature_c",
            ),
            "steady_temperature_min_C": _parse_quantity(
                readback.get("steady_thermal_result_TemperatureResult_minimum"),
                "temperature_c",
            ),
            "steady_temperature_avg_C": _parse_quantity(
                readback.get("steady_thermal_result_TemperatureResult_average"),
                "temperature_c",
            ),
            "transient_temperature_max_C": _parse_quantity(
                readback.get("transient_thermal_result_TemperatureResult_maximum"),
                "temperature_c",
            ),
            "transient_temperature_min_C": _parse_quantity(
                readback.get("transient_thermal_result_TemperatureResult_minimum"),
                "temperature_c",
            ),
            "transient_temperature_avg_C": _parse_quantity(
                readback.get("transient_thermal_result_TemperatureResult_average"),
                "temperature_c",
            ),
            "material_mode": (
                raw.get("material_mode") or material.get("mode")
            ),
            "steady_state": readback.get("steady_thermal_analysis_state"),
            "transient_state": readback.get("transient_thermal_analysis_state"),
            "transient_initial_temperature_state": readback.get(
                "transient_thermal_imported_initial_temperature_state"
            ),
        }
    if route == "shared_model":
        kinds = raw.get("kinds") or after.get("analysis_kinds") or []
        if isinstance(kinds, str):
            kinds = [kinds]
        metrics: dict[str, Any] = {
            "material_mode": raw.get("material_mode"),
        }
        def add_metric(name: str, raw_key: str, unit_family: str) -> None:
            value = _parse_quantity(raw.get(raw_key), unit_family)
            if value is not None:
                metrics[name] = value

        if "static_structural" in kinds:
            add_metric("static_total_deformation_max_m", "static_total_deformation_maximum", "length_m")
            add_metric("static_equivalent_stress_max_Pa", "static_equivalent_stress_maximum", "stress_pa")
            add_metric("static_reaction_total_N", "static_reaction_total", "force_n")
            metrics["static_state"] = raw.get("static_analysis_state")
            metrics["static_solution_state"] = raw.get("static_solution_state")
        if "steady_thermal" in kinds:
            add_metric("steady_temperature_max_C", "steady_temperature_maximum", "temperature_c")
            add_metric("steady_temperature_min_C", "steady_temperature_minimum", "temperature_c")
            add_metric("steady_temperature_avg_C", "steady_temperature_average", "temperature_c")
            metrics["steady_state"] = raw.get("steady_analysis_state")
            metrics["steady_solution_state"] = raw.get("steady_solution_state")
        if "transient_thermal" in kinds:
            add_metric("transient_temperature_max_C", "transient_temperature_maximum", "temperature_c")
            add_metric("transient_temperature_min_C", "transient_temperature_minimum", "temperature_c")
            add_metric("transient_temperature_avg_C", "transient_temperature_average", "temperature_c")
            add_metric("transient_temperature_max_over_time_C", "transient_temperature_maximum_over_time", "temperature_c")
            metrics["transient_state"] = raw.get("transient_analysis_state")
            metrics["transient_solution_state"] = raw.get("transient_solution_state")
        if "modal" in kinds:
            add_metric("modal_first_frequency_Hz", "modal_first_frequency_Hz", "frequency_hz")
            add_metric("modal_max_frequency_Hz", "modal_max_frequency_Hz", "frequency_hz")
            metrics["modal_state"] = raw.get("modal_analysis_state")
            metrics["modal_solution_state"] = raw.get("modal_solution_state")
        return metrics
    raise UnsupportedPipelineCase(f"no metric summary for route {route!r}")


def _prepare_route(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    allow_model_default_material: bool,
    mesh_options: Any = None,
) -> tuple[str, str, str, str, tuple[str, ...], dict[str, Any], Any]:
    element_size_mm = _validate_element_size_mm(element_size_mm)
    route = classify_case(case, allow_model_default_material=allow_model_default_material)
    if route == "thermal_structural_one_way":
        resolved = build_coupled_thermal_structural_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        setup, readback = (
            render_thermal_structural_setup(resolved.setup, mesh_options=mesh_options),
            render_thermal_structural_readback(),
        )
        template = "Steady-State Thermal -> Static Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "static_loads":
        resolved, bolt_resolved, setup_config = _resolve_static_loads_for_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_mechanical_static_loads_setup(setup_config, mesh_options=mesh_options),
            render_mechanical_static_readback(),
        )
        template = "Static Structural"
        assumptions: tuple[str, ...] = (
            tuple(bolt_resolved.assumptions) if bolt_resolved is not None else ()
        )
        resolution = {
            "active_body_ids": list(resolved.active_body_ids),
            "audits": [a.to_dict() for a in resolved.audits],
            "bolts": bolt_resolved.to_dict() if bolt_resolved is not None else None,
        }
        if bolt_resolved is not None:
            resolution["audits"] = [
                a.to_dict() for a in (*resolved.audits, *bolt_resolved.audits)
            ]
    elif route == "static_multimaterial":
        resolved, bolt_resolved, setup_config = _resolve_multimaterial_for_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_multi_material_static_setup(
                setup_config, mesh_options=mesh_options
            ),
            render_multi_material_readback(),
        )
        template = "Static Structural"
        assumptions = (
            tuple(bolt_resolved.assumptions) if bolt_resolved is not None else ()
        )
        resolution = {
            "active_body_ids": list(resolved.active_body_ids),
            "audits": [a.to_dict() for a in resolved.audits],
            "bolts": bolt_resolved.to_dict() if bolt_resolved is not None else None,
        }
        if bolt_resolved is not None:
            resolution["audits"] = [
                a.to_dict() for a in (*resolved.audits, *bolt_resolved.audits)
            ]
    elif route == "steady_thermal":
        resolved = build_thermal_setup_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        if resolved.thermal_property_override is not None:
            setup = render_thermal_setup_with_override(
                resolved.setup,
                resolved.thermal_property_override,
                mesh_options=mesh_options,
            )
            readback = render_thermal_material_readback()
        else:
            setup, readback = (
                render_mechanical_thermal_setup(resolved.setup, mesh_options=mesh_options),
                render_mechanical_thermal_readback(),
            )
        template = "Steady-State Thermal"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "random_vibration":
        resolve_case = (
            case.model_copy(update={"workflow": None})
            if case.workflow is not None
            else case
        )
        resolved = build_modal_random_setup_from_case(resolve_case, inventory, element_size_mm=element_size_mm)
        setup, readback = (
            render_modal_random_setup(resolved.setup, mesh_options=mesh_options),
            render_modal_random_readback(),
        )
        template = "Random Vibration"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "response_spectrum_srs":
        resolve_case = (
            case.model_copy(update={"workflow": None})
            if case.workflow is not None
            else case
        )
        resolved = build_modal_shock_setup_from_case(resolve_case, inventory, element_size_mm=element_size_mm)
        setup, readback = (
            render_modal_shock_setup(resolved.setup, mesh_options=mesh_options),
            render_modal_shock_readback(),
        )
        template = "Modal+ResponseSpectrum"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
        resolved = build_prestressed_modal_random_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_prestressed_modal_random_setup(resolved.setup, mesh_options=mesh_options),
            render_prestressed_modal_random_readback(),
        )
        template = "Random Vibration"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
    elif route == ROUTE_PRESTRESSED_MODAL:
        resolved = build_prestressed_modal_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_prestressed_modal_setup(resolved.setup, mesh_options=mesh_options),
            render_prestressed_modal_random_readback(),
        )
        template = "Static Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
    elif route == "thermal_static_chain":
        resolved = build_thermal_static_chain_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        setup, readback = (
            render_thermal_static_chain_setup(resolved.setup, mesh_options=mesh_options),
            render_thermal_static_chain_readback(resolved.setup),
        )
        template = "Steady-State Thermal -> Static Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
        resolved_obj = resolved
    elif route == "static_fatigue":
        resolved = build_fatigue_static_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
        setup, readback = (
            render_mechanical_static_fatigue_setup(resolved.setup, mesh_options=mesh_options),
            render_mechanical_static_fatigue_readback(resolved.setup),
        )
        template = "Static Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
    elif route == "harmonic_response":
        resolve_case = (
            case.model_copy(update={"workflow": None})
            if case.workflow is not None
            else case
        )
        resolved = build_harmonic_response_setup_from_case(
            resolve_case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_harmonic_response_setup(resolved.setup, mesh_options=mesh_options),
            render_harmonic_response_readback(),
        )
        template = "Harmonic Response"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
    elif route == "transient_structural":
        resolve_case = (
            case.model_copy(update={"workflow": None})
            if case.workflow is not None
            else case
        )
        resolved = build_transient_structural_setup_from_case(
            resolve_case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_transient_structural_setup(resolved.setup, mesh_options=mesh_options),
            render_transient_structural_readback(),
        )
        template = "Transient Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
    elif route == "static_topology_optimization":
        resolved = build_topology_static_setup_from_case(
            case.model_copy(update={"workflow": None}),
            inventory,
            element_size_mm=element_size_mm,
        )
        setup, readback = (
            render_topology_static_setup(resolved.setup, mesh_options=mesh_options),
            render_topology_static_readback(),
        )
        template = "Static Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = {
            "active_body_ids": list(resolved.active_body_ids),
            "audits": [audit.to_dict() for audit in resolved.audits],
            "assumptions": list(resolved.assumptions),
            "setup": asdict(resolved.setup),
        }
    elif route == ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE:
        resolved = build_prestressed_modal_harmonic_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_prestressed_modal_harmonic_setup(
                resolved.setup, mesh_options=mesh_options
            ),
            render_prestressed_modal_harmonic_readback(),
        )
        template = "Harmonic Response"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
        resolved_obj = resolved
    elif route in (
        ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
        ROUTE_STATIC_TRANSIENT_STRUCTURAL,
    ):
        resolved = build_prestressed_modal_transient_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_prestressed_modal_transient_setup(
                resolved.setup, mesh_options=mesh_options
            ),
            render_prestressed_modal_transient_readback(),
        )
        template = "Transient Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
        resolved_obj = resolved
    elif route == ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS:
        resolved = build_prestressed_modal_shock_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_prestressed_modal_shock_setup(
                resolved.setup, mesh_options=mesh_options
            ),
            render_prestressed_modal_shock_readback(),
        )
        template = "Static Structural -> Modal -> Response Spectrum"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
        resolved_obj = resolved
    elif route == "transient_thermal":
        resolved = build_transient_thermal_setup_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        setup, readback = (
            render_transient_thermal_setup(
                resolved.setup, mesh_options=mesh_options
            ),
            render_transient_thermal_readback(resolved.setup),
        )
        template = "Transient Thermal"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
        resolved_obj = resolved
    elif route == ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL:
        resolved = build_thermal_transient_chain_setup_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        setup, readback = (
            render_thermal_transient_chain_setup(
                resolved.setup, mesh_options=mesh_options
            ),
            render_thermal_transient_chain_readback(resolved.setup),
        )
        template = "Steady-State Thermal -> Transient Thermal"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
        resolved_obj = resolved
    elif route == "shared_model":
        resolved = build_shared_model_setup_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        setup, readback = (
            render_shared_model_setup(resolved.setup, mesh_options=mesh_options),
            render_shared_model_readback(resolved.setup),
        )
        template = resolved.template_name
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
        resolved_obj = resolved
    else:  # pragma: no cover
        raise UnsupportedPipelineCase(route)
    return route, template, setup, readback, assumptions, resolution, resolved


def run_case(
    case_path: str | Path,
    *,
    run_id: str,
    inventory_path: str | Path | None = None,
    run_root: str | Path | None = None,
    element_size_mm: float | None = None,
    allow_model_default_material: bool = False,
    allow_unverified_inventory: bool = False,
    timeout_s: int = 1800,
    setup_timeout_s: int = 600,
    readback_rel_tol: float = 1e-4,
    allow_readback_mismatch: bool = False,
    study_dir: str | Path | None = None,
) -> PipelineOutcome:
    """Run one supported case through the unified route and write a RunManifest.

    Preflight errors (bad schema, missing inventory/rule, unsupported mixed
    physics, existing run dir) raise before any solver launch. Solver-side
    failures return a failed outcome with evidence instead of raising.
    """
    if not _RUN_ID.match(run_id):
        raise ValueError("run_id 必须匹配 [A-Za-z0-9][A-Za-z0-9_.-]{0,47}")
    if run_root is None:
        run_root = get_run_root()
    timeout_s = _validate_positive_int(timeout_s, "timeout_s")
    setup_timeout_s = _validate_positive_int(setup_timeout_s, "setup_timeout_s")
    if (
        isinstance(readback_rel_tol, bool)
        or not isinstance(readback_rel_tol, (int, float))
        or not math.isfinite(float(readback_rel_tol))
        or float(readback_rel_tol) <= 0.0
    ):
        raise ValueError(f"readback_rel_tol 必须为正的有限数: {readback_rel_tol!r}")
    readback_rel_tol = float(readback_rel_tol)
    cli_element_size_mm = (
        None if element_size_mm is None else _validate_element_size_mm(element_size_mm)
    )
    element_size_mm = (
        cli_element_size_mm if cli_element_size_mm is not None else 2.0
    )
    source_path = Path(case_path).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"case 文件不存在: {source_path}")
    # Freeze the source bytes before parsing so the manifest snapshot and hash
    # cannot silently switch to a later version of the file.
    case_bytes = source_path.read_bytes()
    bundle = load_case_file(source_path)
    case = bundle.case
    _ensure_source_unchanged(bundle.source_path, case_bytes, "case")
    workflow_kinds: list[str] | None = None
    if case.analysis_chain is not None:
        chain_gate = evaluate_chain_gate(case)
        if chain_gate.selection_required:
            raise UnsupportedPipelineCase(
                "chain_selection_required: 需要用户在链选择门明确选择 analysis_chain"
                "（候选见 cae-auto chains 的 chain_options）"
            )
        if chain_gate.blocker:
            raise UnsupportedPipelineCase(chain_gate.blocker)
        if case.workflow is not None:
            try:
                plan_workflow(
                    case,
                    allow_model_default_material=allow_model_default_material,
                )
            except ValueError as exc:
                raise UnsupportedPipelineCase(
                    f"analysis_chain 与 workflow 不一致或 workflow 不受支持: {exc}"
                ) from exc
    elif case.workflow is not None:
        try:
            workflow_plan = plan_workflow(
                case,
                allow_model_default_material=allow_model_default_material,
            )
        except ValueError as exc:
            raise UnsupportedPipelineCase(
                f"workflow 不受支持: {exc}"
            ) from exc
        workflow_kinds = [step.kind for step in workflow_plan.steps]
        chain_gate = evaluate_chain_gate(case, workflow_kinds=workflow_kinds)
        if chain_gate.blocker:
            raise UnsupportedPipelineCase(chain_gate.blocker)
    else:
        chain_gate = evaluate_chain_gate(case)
        if chain_gate.selection_required:
            raise UnsupportedPipelineCase(
                "chain_selection_required: 需要用户在链选择门明确选择 analysis_chain"
                "（候选见 cae-auto chains 的 chain_options）"
            )
        if chain_gate.blocker:
            raise UnsupportedPipelineCase(chain_gate.blocker)
    # 门 2（网格方案）：ask 未决拒绝、convergence 交给 mesh-convergence；
    # explicit 解析出 MeshOptions，并把 global_size_mm 作为有效全局尺寸传给下游。
    mesh_options, element_size_mm = _resolve_mesh_options(
        case, element_size_mm=cli_element_size_mm
    )
    inv_path = (
        Path(inventory_path).expanduser().resolve()
        if inventory_path
        else bundle.source_path.parent / "observed_inventory.json"
    )
    if not inv_path.is_file():
        raise FileNotFoundError(f"inventory 不存在: {inv_path}；请先生成 inventory")
    inv_bytes = inv_path.read_bytes()
    try:
        inventory = json.loads(inv_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"inventory JSON 无法解析: {inv_path}: {exc}") from exc
    if not isinstance(inventory, Mapping):
        raise ValueError(f"inventory 不是 JSON 对象: {inv_path}")
    _validate_case_mesh_refinements(case, inventory)
    case_sha_current = hashlib.sha256(case_bytes).hexdigest()
    inventory_sha_current = hashlib.sha256(inv_bytes).hexdigest()
    model_sha_current = sha256_file(bundle.model_path)
    if study_dir is not None:
        study_binding = evaluate_study_binding(
            study_dir,
            model_path=bundle.model_path,
            inventory_path=inv_path,
            case_path=bundle.source_path,
            model_sha256=model_sha_current,
            inventory_sha256=inventory_sha_current,
            case_sha256=case_sha_current,
            inventory_model_sha256=inventory.get("model_sha256"),
        )
    else:
        study_binding = standalone_binding(bundle.model_path)
    if study_dir is not None:
        from cae_auto.geometry_guard import evaluate_study_geometry_review

        geometry_review = evaluate_study_geometry_review(
            study_dir, case=case, inventory=inventory
        )
        if geometry_review is not None:
            study_binding["geometry_review"] = geometry_review
            if geometry_review["status"] == "blocked":
                raise ValueError(
                    "geometry_protected_region_conflict: " + geometry_review["message"]
                )
            if geometry_review["status"] == "needs_review":
                raise ValueError(
                    "geometry_review_required: " + geometry_review["message"]
                )
    route, template, setup_script, readback_script, assumptions, resolution, resolved_obj = _prepare_route(
        case,
        inventory,
        element_size_mm=element_size_mm,
        allow_model_default_material=allow_model_default_material,
        mesh_options=mesh_options,
    )
    assumptions = tuple(assumptions) + tuple(study_binding.get("warnings") or ())
    if mesh_options is not None:
        from cae_auto.ansys.mesh_script import MESH_CONTROLS_MARKER

        if MESH_CONTROLS_MARKER not in setup_script:
            raise RuntimeError(
                "mesh_options 未生效：生成的 Mechanical 脚本缺少网格控制标记 "
                f"({MESH_CONTROLS_MARKER})"
            )
    _ensure_source_unchanged(bundle.source_path, case_bytes, "case")
    _ensure_source_unchanged(inv_path, inv_bytes, "inventory")
    run_dir = (Path(run_root).expanduser() / case.case_id / run_id).resolve()
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII: {run_dir}")
    if run_dir.exists():
        raise FileExistsError(
            f"拒绝复用已有运行目录: {run_dir}；该 run-id 已占用/已失败，不可复用，请使用新的 --run-id 重试"
        )

    binding_state, binding_error = _inventory_binding_status(inventory, bundle.model_path)
    if binding_state == "mismatch":
        raise ValueError(binding_error or "inventory model_sha256 mismatch")
    if binding_state == "missing" and not allow_unverified_inventory:
        raise ValueError(binding_error or _INVENTORY_HASH_MISSING_MSG)
    inventory_binding = {
        "state": binding_state,
        "verified": binding_state == "verified",
        "reason": binding_error if binding_state == "missing" else None,
    }
    if binding_state == "missing":
        assumptions = tuple(assumptions) + (
            "inventory_model_binding: unverified — inventory 缺少 model_sha256，"
            "已显式允许（--allow-unverified-inventory）；盘点与模型一致性未验证",
        )

    # Re-check immediately before launch; snapshots are written from frozen
    # bytes BEFORE the solver starts, and all hashes are taken from the copies.
    _ensure_source_unchanged(bundle.source_path, case_bytes, "case")
    _ensure_source_unchanged(inv_path, inv_bytes, "inventory")

    run_dir.parent.mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=False, exist_ok=False)
    try:
        repo_root = Path(__file__).resolve().parents[2]
        extra_files: dict[str, tuple[str, bytes]] = {}
        material_library_path = repo_root / "config" / "material_library.yaml"
        try:
            import os as _os

            if _os.environ.get("CAE_AUTO_MATERIAL_LIBRARY"):
                material_library_path = Path(_os.environ["CAE_AUTO_MATERIAL_LIBRARY"]).expanduser()
        except Exception:
            pass
        if material_library_path.is_file():
            extra_files["materials_library"] = (
                "materials_library_snapshot.yaml",
                material_library_path.read_bytes(),
            )
        mesh_defaults_path = repo_root / "config" / "mesh_defaults.yaml"
        if mesh_defaults_path.is_file():
            extra_files["mesh_config"] = (
                "mesh_config_snapshot.yaml",
                mesh_defaults_path.read_bytes(),
            )
        try:
            from cae_auto.engineering_data import engineering_data_xml_path

            engineering_xml_path = Path(engineering_data_xml_path())
            if engineering_xml_path.is_file():
                extra_files["engineering_data"] = (
                    "engineering_data_snapshot.xml",
                    engineering_xml_path.read_bytes(),
                )
        except Exception:
            pass
        expected_model_sha = (
            inventory.get("model_sha256") if binding_state == "verified" else None
        )
        if not isinstance(expected_model_sha, str):
            expected_model_sha = None
        staged = stage_run_inputs(
            run_dir,
            case_bytes=case_bytes,
            inventory_bytes=inv_bytes,
            geometry_file=bundle.model_path,
            expected_model_sha256=expected_model_sha,
            extra_files=extra_files,
        )
        if staged.geometry_source_changed:
            assumptions = tuple(assumptions) + (
                "geometry_source_changed_during_copy: 已按冻结输入副本继续（盘点哈希校验未启用）",
            )
        staged_geometry = staged.geometry_snapshot
        if staged_geometry is None:
            raise StagingError("缺少待求解的几何快照")
        input_refs = [make_input_ref(run_dir, "case", staged.case_snapshot)]
        if staged.inventory_snapshot is not None:
            input_refs.append(
                make_input_ref(run_dir, "inventory", staged.inventory_snapshot)
            )
        input_refs.append(make_input_ref(run_dir, "geometry", staged_geometry))
        for role, (path, _sha) in staged.extra_files.items():
            input_refs.append(make_input_ref(run_dir, role, path))
        capability_snapshot, _capability_path, capability_sha = write_capability_snapshot(
            run_dir, route=route
        )
        capability_ref = {
            "path": "capability_snapshot.json",
            "sha256": capability_sha,
            "route": route,
            "status": capability_snapshot["status"],
        }
        manifest = create_manifest(
            case_id=case.case_id,
            run_id=run_id,
            operator="cae-auto pipeline",
            inputs=input_refs,
            solver_environment=capture_solver_environment(),
            stage_names=(route,),
            tool_name="cae-auto",
            tool_version=__version__,
            capability_snapshot=capability_ref,
            study_binding=study_binding,
        )
        manifest = begin_stage(
            manifest,
            route,
            command=("RunWB2.exe", "-B", "-R", str(run_dir / "journal.wbjn")),
        )
        write_manifest_atomic(run_dir, manifest)
    except BaseException:
        if run_dir.exists():
            shutil.rmtree(run_dir, ignore_errors=True)
        raise
    stage_started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")

    try:
        if route == "response_spectrum_srs":
            batch = run_modal_shock_linked(
                run_dir,
                geometry_file=staged_geometry,
                config=resolved_obj.setup,
                mesh_options=mesh_options,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                input_prepared=True,
            )
        elif route == ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS:
            batch = run_prestressed_modal_shock(
                run_dir,
                geometry_file=staged_geometry,
                config=resolved_obj.setup,
                mesh_options=mesh_options,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                input_prepared=True,
            )
        elif route == ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL:
            batch = run_thermal_transient_chain(
                run_dir,
                geometry_file=staged_geometry,
                config=resolved_obj.setup,
                mesh_options=mesh_options,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                input_prepared=True,
            )
        elif route == "thermal_structural_one_way":
            batch = run_thermal_structural_coupled(
                run_dir,
                geometry_file=staged_geometry,
                config=resolved_obj.setup,
                mesh_options=mesh_options,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                input_prepared=True,
            )
        elif route == "thermal_static_chain":
            batch = run_thermal_static_chain(
                run_dir,
                geometry_file=staged_geometry,
                config=resolved_obj.setup,
                mesh_options=mesh_options,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                input_prepared=True,
            )
        else:
            batch = run_workbench_mechanical_batch(
                run_dir,
                template=template,
                geometry_file=staged_geometry,
                mech_setup_script=setup_script,
                mech_readback_script=readback_script,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                finalize_update=True,
                input_prepared=True,
            )
    except BaseException:
        try:
            failed_manifest = finish_stage(
                manifest, route, status="failed", returncode=None, evidence=()
            )
            write_manifest_atomic(run_dir, failed_manifest)
        except Exception:
            pass
        raise
    stage_ended_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    transport_ok = bool(
        batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker
    )
    raw: dict[str, Any] = {}
    after: dict[str, Any] = {}
    error: str | None = None
    metrics: dict[str, Any] = {}
    outcome_warnings: list[str] = []
    if chain_gate is not None:
        outcome_warnings.extend(chain_gate.warnings)
    readback_comparison: dict[str, Any] | None = None
    if mesh_options is not None:
        from cae_auto.ansys.mesh_script import MESH_CONTROLS_MARKER

        mech_setup_path = run_dir / "mech_setup.py"
        try:
            mech_setup_text = mech_setup_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            mech_setup_text = ""
        if MESH_CONTROLS_MARKER not in mech_setup_text:
            transport_ok = False
            missing_note = "" if mech_setup_path.is_file() else "（文件缺失）"
            error = (
                "mesh_options 未生效：实际 mech_setup.py 缺少网格控制标记 "
                f"({MESH_CONTROLS_MARKER}){missing_note}: {mech_setup_path}"
            )
    if transport_ok:
        missing_delivery = [
            name for name in _REQUIRED_DELIVERY_FILES if not (run_dir / name).is_file()
        ]
        if missing_delivery:
            transport_ok = False
            missing_error = "missing required delivery files: " + ", ".join(missing_delivery)
            error = f"{error}; {missing_error}" if error else missing_error
    if transport_ok:
        raw_path, after_path = run_dir / "results.json", run_dir / "results_after_update.json"
        if raw_path.is_file() and after_path.is_file():
            try:
                raw = json.loads(raw_path.read_text(encoding="utf-8"))
                after = json.loads(after_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                transport_ok = False
                error = f"结果 JSON 无法读取: {exc}"
            else:
                if not isinstance(raw, dict) or not isinstance(after, dict):
                    validation_error: str | None = "results.json / results_after_update.json 不是 JSON 对象"
                else:
                    if route in ("transient_thermal", ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL):
                        time_settings = raw.get("time_settings") or raw.get("transient_thermal_time_settings")
                        if isinstance(time_settings, dict):
                            readonly = [
                                attr
                                for attr in ("InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep")
                                if time_settings.get(attr + "_apply") == "False"
                            ]
                            if readonly:
                                detail = ", ".join(
                                    "%s=%r" % (attr, time_settings.get(attr + "_readback"))
                                    for attr in readonly
                                )
                                outcome_warnings.append(
                                    "transient_time_step_optional_readonly: "
                                    + detail
                                    + " 为只读参数化属性，未写入请求步长，实际求解以 StepEndTime/TimeStep 与求解器日志为准"
                                )
                                assumptions = tuple(assumptions) + (
                                    "time_step_optional_readonly: " + detail
                                    + "；v252 只读派生时间步未被覆盖，已保留实际回读值",
                                )
                    validation_error = _validate_readback(after)
                    if validation_error is None and route == "shared_model":
                        kinds = raw.get("kinds") or after.get("analysis_kinds") or []
                        if isinstance(kinds, str):
                            kinds = [kinds]
                        validation_error = _validate_shared_model_result_keys(
                            after, list(kinds), "results_after_update.json"
                        )
                    if validation_error is None:
                        comparison = compare_initial_and_readback(
                            raw, after, route=route, rel_tol=readback_rel_tol
                        )
                        readback_comparison = comparison.to_dict()
                        readback_classification = comparison.classification()
                        if readback_classification in ("mismatch", "unavailable"):
                            if comparison.mismatches:
                                mismatch_detail = "; ".join(
                                    f"{item['metric']}: initial={item['initial_raw']!r} "
                                    f"readback={item['readback_raw']!r}"
                                    for item in comparison.mismatches
                                )
                                mismatch_kind = "readback_consistency_mismatch"
                            else:
                                mismatch_detail = (
                                    "回读与初始结果没有可比较的共有指标"
                                    f"（compared={comparison.compared_count}, "
                                    f"readback_only={comparison.readback_only_count}）"
                                )
                                mismatch_kind = "readback_consistency_unverified"
                            if allow_readback_mismatch:
                                readback_comparison["allowed_readback_mismatch"] = True
                                outcome_warnings.append(
                                    f"{mismatch_kind}_allowed: {mismatch_detail}"
                                )
                                assumptions = tuple(assumptions) + (
                                    f"{mismatch_kind} 已由显式 --allow-readback-mismatch "
                                    "豁免（保留双值，不等同于数值一致）: " + mismatch_detail,
                                )
                            else:
                                validation_error = (
                                    f"{mismatch_kind}: {mismatch_detail}"
                                )
                        elif readback_classification == "partial_unverified":
                            missing_metrics = [
                                str(item.get("metric"))
                                for item in comparison.unverified
                                if isinstance(item, dict)
                            ]
                            readback_only_metrics = [
                                key
                                for key, entry in comparison.metrics.items()
                                if entry.get("status") == "readback_only"
                            ]
                            partial_detail = (
                                f"unverified={missing_metrics or '-'}; "
                                f"readback_only={readback_only_metrics or '-'}"
                            )
                            outcome_warnings.append(
                                "readback_partial_unverified: " + partial_detail
                            )
                            assumptions = tuple(assumptions) + (
                                "readback_partial_unverified: 回读仅部分指标可验证，"
                                "不等同于 initial/readback 全量比较通过: " + partial_detail,
                            )
                    if validation_error is None:
                        metrics = _summarize_metrics(route, raw, after)
                        validation_error = _validate_metrics(
                            metrics, resolution=resolution
                        ) or _validate_route_evidence(
                            route, raw, case=case, resolution=resolution
                        )
                if validation_error is not None:
                    transport_ok = False
                    if validation_error.startswith("readback_consistency"):
                        error = validation_error
                    else:
                        error = f"结果验证失败: {validation_error}"
                    metrics = {}
                elif mesh_options is not None:
                    extra_metrics, mesh_error = _apply_mesh_extras(case, run_dir, metrics)
                    metrics.update(extra_metrics)
                    if mesh_error is not None:
                        transport_ok = False
                        error = mesh_error
                        metrics = {}
        else:
            transport_ok = False
            error = "results.json or results_after_update.json missing after reported success"
    if transport_ok and route in (ROUTE_PRESTRESSED_MODAL, ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION):
        modal_log = run_dir / "solve_out_modal.txt"
        try:
            frequencies = extract_modal_frequencies(
                modal_log.read_text(encoding="utf-8", errors="replace")
            )
        except Exception as exc:
            if route == ROUTE_PRESTRESSED_MODAL:
                transport_ok = False
                error = f"结果验证失败: 无法解析模态频率: {exc}"
                metrics = {}
        else:
            if route == ROUTE_PRESTRESSED_MODAL and (
                not frequencies
                or any(not math.isfinite(float(f)) or float(f) <= 0.0 for f in frequencies)
            ):
                transport_ok = False
                error = f"结果验证失败: 模态频率非法: {frequencies!r}"
                metrics = {}
            else:
                metrics["modal_frequencies_hz"] = [float(f) for f in frequencies]
    if not transport_ok and error is None:
        details = []
        for name in ("mechanical_error.txt", "mechanical_readback_error.txt", "mech_status.txt", "FAILED"):
            path = run_dir / name
            if path.is_file():
                details.append(f"{name}: {path.read_text(encoding='utf-8', errors='replace')[:500]}")
        error = "; ".join(details) or f"solver batch failed rc={batch.returncode} timed_out={batch.timed_out}"
    source_changed = {
        "case": _source_file_changed(bundle.source_path, case_bytes),
        "inventory": _source_file_changed(inv_path, inv_bytes),
    }
    if any(source_changed.values()):
        assumptions = tuple(assumptions) + (
            "input_source_changed_during_run: "
            + ", ".join(sorted(key for key, changed in source_changed.items() if changed))
            + "（运行使用启动前冻结的输入快照）",
        )
    unit_system_info: dict[str, Any] = {}
    unit_system_path = run_dir / "unit_system.txt"
    if unit_system_path.is_file():
        try:
            unit_lines = unit_system_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            unit_lines = []
        for line in unit_lines:
            if "=" in line:
                key, value = line.split("=", 1)
                unit_system_info[key.strip()] = value.strip()
        if unit_system_info.get("after") == "StandardNMM":
            assumptions = tuple(assumptions) + (
                "units: Mechanical Project.UnitSystem 同步为 StandardNMM（mm, kg, N, s, mV, mA）；"
                "结果 JSON 指标已按单位换算为 SI（m/Pa/N 等）",
            )

    # Pre-run snapshots and the running manifest were written before solver launch.
    evidence_candidates = [
        "capability_snapshot.json",
        "input/case_snapshot.yaml",
        "input/inventory_snapshot.json",
        "journal.wbjn",
        "journal_log.txt",
        "unit_sync.py",
        "unit_system.txt",
        "mech_setup.py",
        "mech_readback.py",
        "mech_status.txt",
        "bolt_materials.xml",
        "results.json",
        "results_after_update.json",
        "mesh_extra.json",
        "DONE",
        "FAILED",
        "workbench_stdout.log",
        "workbench_stderr.log",
        "solve_out_modal.txt",
        "solve_out_rs.txt",
        "solve_out_static.txt",
        "solve_out_rv_scaled.txt",
        "solve_out_rv_baseline.txt",
        "workbench_link.txt",
        "workbench_modal_system.txt",
        "workbench_static_system.txt",
        "workbench_rs_system.txt",
        "mech_log.txt",
        "solve_out_thermal.txt",
        "solve_out_structural.txt",
        "solve_out_harmonic.txt",
        "solve_out_transient.txt",
        "solve_out_fatigue.txt",
        "solve_out_topology.txt",
        "solve_out_static_structural.txt",
        "solve_out_steady_thermal.txt",
        "solve_out_transient_thermal.txt",
        "workbench_thermal_system.txt",
        "workbench_steady_thermal_system.txt",
        "workbench_transient_thermal_system.txt",
    ]
    existing_evidence = [name for name in evidence_candidates if (run_dir / name).is_file()]
    evidence_refs = collect_evidence(run_dir, existing_evidence)
    stage_status = "succeeded" if transport_ok else ("timed_out" if batch.timed_out else "failed")
    manifest = finish_stage(
        manifest,
        route,
        status=stage_status,
        returncode=batch.returncode,
        evidence=evidence_refs,
    )
    manifest_path = write_manifest_atomic(run_dir, manifest)
    manifest_verification = verify_evidence_hashes(manifest, run_dir)
    outcome_status = "succeeded" if transport_ok else "failed"
    if not manifest_verification.ok:
        failures = "; ".join(
            f"{check.kind}:{check.path}:{check.owner}:{check.issue or 'failed'}"
            for check in manifest_verification.failures
        )
        verify_error = f"manifest 校验失败: {failures or 'evidence 校验未通过'}"
        error = f"{error}; {verify_error}" if error else verify_error
        metrics = {}
        outcome_status = "failed"
        # evidence 哈希校验失败说明运行证据不可信：同步把已落盘 manifest 标为 failed，
        # 避免只读 run_manifest.json 的消费者误以为运行成功。
        failed_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        try:
            failed_stages = tuple(
                replace(
                    stage,
                    status=StageStatus.FAILED,
                    ended_at=stage.ended_at or failed_stamp,
                )
                if stage.status is StageStatus.SUCCEEDED
                else stage
                for stage in manifest.stages
            )
            manifest = replace(
                manifest,
                stages=failed_stages,
                final_status=FinalStatus.FAILED,
                updated_at=failed_stamp,
            )
            manifest_path = write_manifest_atomic(run_dir, manifest)
        except Exception:
            pass

    # Keep resolution and transport alongside the immutable manifest; not included as its own evidence.
    try:
        stage_duration_s = (
            datetime.strptime(stage_ended_at, "%Y-%m-%dT%H:%M:%S.%fZ")
            - datetime.strptime(stage_started_at, "%Y-%m-%dT%H:%M:%S.%fZ")
        ).total_seconds()
    except ValueError:
        stage_duration_s = None
    timing = {
        "stage_started_at": stage_started_at,
        "stage_ended_at": stage_ended_at,
        "stage_duration_s": None if stage_duration_s is None else round(stage_duration_s, 3),
        "lease_wait_s": getattr(batch, "lease_wait_s", 0.0),
        "solver_exec_s": getattr(batch, "solver_exec_s", 0.0),
        "total_duration_s": batch.duration_s,
    }
    verification: dict[str, Any] = {}
    numerical_checks: dict[str, Any] = {}
    if readback_comparison is not None:
        numerical_checks["readback_consistency"] = readback_comparison
        linearity_4x = readback_comparison.get("linearity_4x")
        if isinstance(linearity_4x, dict):
            numerical_checks["linearity_4x"] = linearity_4x
    if case.random_vibration is not None:
        from cae_auto.planning.modal_plan import (
            evaluate_modal_coverage,
            resolve_rv_modal_plan,
        )

        modal_plan = resolve_rv_modal_plan(case.random_vibration)
        coverage = evaluate_modal_coverage(
            metrics.get("modal_frequencies_hz"),
            required_hz=modal_plan.required_frequency_hz,
            maximum_modes=modal_plan.maximum_modes,
            coverage_factor=modal_plan.coverage_factor,
        )
        verification["modal_plan"] = modal_plan.to_dict()
        numerical_checks["modal_coverage"] = coverage
        if modal_plan.source == "target_default_20":
            assumptions = tuple(assumptions) + (
                "modal_plan: 给出 target_frequency_hz 但未给 maximum_modes，"
                "按默认起步 20 阶解析（仅为 assumption，不自动扩展）",
            )
        if coverage.get("severity") == "review":
            assumptions = tuple(assumptions) + (
                "modal_coverage: 最高提取频率 "
                f"{coverage.get('highest_extracted_hz')} Hz 低于 required "
                f"{modal_plan.required_frequency_hz} Hz；请同网格增加 maximum_modes 复算并记录限制",
            )
    if numerical_checks:
        verification["numerical_checks"] = numerical_checks
    if chain_gate is not None:
        verification["chain_gate"] = chain_gate.to_dict()
    if mesh_options is not None and bool(getattr(mesh_options, "auto_retry", False)):
        auto_retry_note = (
            "auto_retry 已显式启用，但本版本尚未接入自动重试循环；"
            "未尝试任何重试（attempted=false）"
        )
        verification["auto_retry"] = {
            "requested": True,
            "attempted": False,
            "retries": 0,
            "result": "not_attempted",
            "reason": auto_retry_note,
        }
        outcome_warnings.append("auto_retry_not_attempted: " + auto_retry_note)
    trust_state: dict[str, Any] = {}
    try:
        trust_outcome = {
            "status": outcome_status,
            "transport_ok": transport_ok,
            "manifest_verified": bool(manifest_verification.ok),
            "metrics": metrics,
            "input_hashes": staged.input_hashes(),
        }
        case_snapshot_for_trust = case.model_dump(mode="json")
        engineering_checks = evaluate_engineering_checks(
            case_snapshot=case_snapshot_for_trust,
            outcome=trust_outcome,
            route=route,
            raw=raw,
            after=after,
            inventory=inventory,
        )
        trust_state = build_trust_state(
            case_snapshot=case_snapshot_for_trust,
            outcome=trust_outcome,
            mesh_quality=None,
            readback_summary=readback_comparison,
            convergence_summary=None,
            engineering_checks=engineering_checks,
            run_dir=run_dir,
            geometry_gate=study_binding.get("geometry_gate"),
            raw=raw,
            after=after,
        )
    except Exception as exc:  # pragma: no cover - defensive: never break run output
        trust_state = {
            "schema_version": "1.0",
            "execution": "failed",
            "numerical": "unavailable",
            "mesh": "not_applicable",
            "convergence": "not_required",
            "acceptance_basis": "missing",
            "engineering_checks": [],
            "geometry_gate": "standalone",
            "contact_state": "not_applicable",
            "material_state": "not_applicable",
            "adoption_eligibility": "reject",
            "fatal_flags": ["solver_execution_failed"],
            "unresolved_flags": [],
            "reasons": [f"trust_state 计算异常: {type(exc).__name__}: {exc}"],
        }
    audit_extra = {
        "route": route,
        "chain_gate": chain_gate.to_dict() if chain_gate is not None else None,
        "resolution": resolution,
        "transport": json.loads(batch.to_json()),
        "readback": after,
        "inventory_model_binding": inventory_binding,
        "input_source_changed_during_run": source_changed,
        "unit_system": unit_system_info,
        "timing": timing,
        "input_hashes": staged.input_hashes(),
        "verification": verification,
    }
    atomic_write_json(run_dir / "pipeline_resolution.json", audit_extra)
    outcome = PipelineOutcome(
        case_id=case.case_id,
        run_id=run_id,
        analysis=route,
        status=outcome_status,
        run_dir=str(run_dir),
        manifest_path=str(manifest_path),
        manifest_verified=bool(manifest_verification.ok),
        transport_ok=transport_ok,
        duration_s=batch.duration_s,
        metrics=metrics,
        assumptions=assumptions,
        error=error,
        warnings=tuple(outcome_warnings),
        input_hashes=staged.input_hashes(),
        mesh_decision=(case.mesh.decision if case.mesh is not None else "default"),
        timing=timing,
        verification=verification,
        trust_state=trust_state,
        capability_snapshot=capability_snapshot,
    )
    atomic_write_json(run_dir / "pipeline_result.json", outcome.to_dict())
    return outcome


def run_inventory_for_model(
    model_path: str | Path,
    *,
    case_id: str,
    run_id: str,
    output_path: str | Path | None = None,
    run_root: str | Path | None = None,
) -> Path:
    """Import a model in real Workbench and save a portable observed_inventory.json.

    ``model_path`` is taken directly (no case file needed); ``case_id`` only
    names the run directory ``<run_root>/<case_id>/inventory_<run_id>``.
    """
    if not _RUN_ID.match(run_id):
        raise ValueError("run_id 格式非法")
    if run_root is None:
        run_root = get_run_root()
    source_path = Path(model_path).expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"模型文件不存在: {source_path}")
    target = (
        Path(output_path).expanduser()
        if output_path
        else source_path.parent / "observed_inventory.json"
    ).resolve()
    if _same_file_path(target, source_path):
        raise ValueError(f"inventory --output 不能指向模型文件: {target}")
    if target.exists():
        if target.is_dir():
            raise ValueError(f"inventory --output 是目录: {target}")
        if target.suffix.lower() != ".json":
            raise FileExistsError(f"拒绝覆盖已有非 JSON 文件: {target}")
    run_dir = (
        Path(run_root).expanduser() / case_id / f"inventory_{run_id}"
    ).resolve()
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII: {run_dir}")
    source_hash_before = sha256_file(source_path)
    batch = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=source_path,
        mech_setup_script=mechanical_inventory_script(),
        mech_readback_script=None,
        timeout_s=600,
        setup_timeout_s=300,
        finalize_update=False,
    )
    if not (batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker):
        raise RuntimeError(f"geometry inventory failed; see {run_dir / 'journal_log.txt'}")
    input_dir = run_dir / "input"
    staged = (
        sorted(path for path in input_dir.iterdir() if path.is_file())
        if input_dir.is_dir()
        else []
    )
    if not staged:
        raise RuntimeError(f"inventory 缺少分阶段模型副本: {input_dir}")
    staged_hashes = [sha256_file(path) for path in staged]
    mismatched = [
        str(path)
        for path, digest in zip(staged, staged_hashes)
        if digest != source_hash_before
    ]
    if mismatched:
        raise RuntimeError(
            "inventory 分阶段模型副本与启动前源模型 SHA-256 不一致，拒绝写入盘点绑定: "
            + ", ".join(mismatched)
        )
    source_hash_after = sha256_file(source_path)
    if source_hash_after != source_hash_before:
        raise RuntimeError(
            "源模型在 inventory 运行期间被修改，拒绝写入盘点绑定；请重新运行 inventory"
        )
    data = read_inventory(run_dir)
    # Bind to the hash of the staged copy that actually fed the inventory run.
    data["model_sha256"] = staged_hashes[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(target, data)
    return target


def run_inventory_for_case(
    case_path: str | Path,
    *,
    run_id: str,
    output_path: str | Path | None = None,
    run_root: str | Path | None = None,
) -> Path:
    """Import model in real Workbench and save a portable observed_inventory.json."""
    if not _RUN_ID.match(run_id):
        raise ValueError("run_id 格式非法")
    if run_root is None:
        run_root = get_run_root()
    bundle = load_case_file(case_path)
    target = (
        Path(output_path).expanduser()
        if output_path
        else bundle.source_path.parent / "observed_inventory.json"
    ).resolve()
    if _same_file_path(target, bundle.source_path):
        raise ValueError(f"inventory --output 不能指向case文件: {target}")
    return run_inventory_for_model(
        bundle.model_path,
        case_id=bundle.case.case_id,
        run_id=run_id,
        output_path=target,
        run_root=run_root,
    )
