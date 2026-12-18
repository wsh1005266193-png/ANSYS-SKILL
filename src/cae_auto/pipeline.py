"""Unified, conservative run_case dispatcher for the verified ANSYS routes."""

from __future__ import annotations

import json
import re
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from cae_auto import __version__
from cae_auto.ansys import (
    mechanical_inventory_script,
    read_inventory,
    render_mechanical_bolts_readback,
    render_mechanical_static_readback,
    render_mechanical_static_loads_setup,
    render_mechanical_thermal_readback,
    render_mechanical_thermal_setup,
    render_thermal_material_readback,
    render_thermal_structural_readback,
    render_thermal_structural_setup,
    render_thermal_setup_with_override,
    render_prestressed_modal_random_readback,
    render_prestressed_modal_random_setup,
    render_modal_random_readback,
    render_modal_random_setup,
    render_modal_shock_readback,
    render_modal_shock_setup,
    render_multi_material_readback,
    render_multi_material_static_setup,
    run_workbench_mechanical_batch,
    run_modal_shock_linked,
    run_thermal_structural_coupled,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import CaseSpec
from cae_auto.planning import (
    ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
    build_modal_random_setup_from_case,
    build_modal_shock_setup_from_case,
    build_coupled_thermal_structural_from_case,
    build_multimaterial_static_setup_from_case,
    build_prestressed_modal_random_setup_from_case,
    build_static_loads_setup_from_case,
    build_thermal_setup_from_case,
    plan_workflow,
)
from cae_auto.run_manifest import (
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

DEFAULT_RUN_ROOT = Path(r"G:\ansys_work\cae_auto\cases")
_RUN_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")


class UnsupportedPipelineCase(ValueError):
    """The contract parses, but this combined scope is not safely dispatched yet."""


def preview_case(case_path: str | Path, *, inventory_path: str | Path | None = None) -> dict[str, Any]:
    """Offline intake plan: list requested analyses, selectors and current blockers."""
    bundle = load_case_file(case_path, check_model_exists=False)
    case = bundle.case
    inv_path = Path(inventory_path) if inventory_path else bundle.source_path.parent / "observed_inventory.json"
    families: list[str] = []
    blockers: list[str] = []
    workflow_dict: dict[str, Any] | None = None
    workflow_error: str | None = None
    if case.workflow is not None:
        try:
            workflow_plan = plan_workflow(case)
            families = [step.kind for step in workflow_plan.steps]
            workflow_dict = workflow_plan.to_dict()
        except Exception as exc:
            workflow_error = str(exc)
            families = [step.kind for step in case.workflow]
    else:
        if case.thermal is not None:
            families.append("steady_thermal")
        if case.loads or case.gravity is not None:
            families.append("static")
        if case.random_vibration is not None:
            families.append("random_vibration")
        if case.shock is not None:
            families.append(f"shock_{getattr(case.shock, 'kind', 'unknown')}")
    if case.bolts:
        families.append("bolt_connections")
    if not bundle.model_path.is_file():
        blockers.append(f"model file missing: {bundle.model_path}")
    if not inv_path.is_file():
        blockers.append(f"inventory missing: {inv_path}; run `inventory` first")
    if workflow_error is not None:
        blockers.append(f"workflow: {workflow_error}")
    if case.bolts:
        blockers.append("bolts.position_mm/axis -> hole/face stable mapping not integrated")
    if case.workflow is None:
        if len(families) > 1 and not (len(families) == 2 and families[0] in ("steady_thermal", "static") and "bolt_connections" in families):
            if any(f.startswith("steady_thermal") for f in families) and "static" in families:
                blockers.append("thermal + static coupled prototype exists but is not exposed through the unified case DAG")
            elif len([f for f in families if f != "bolt_connections"]) > 1:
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
    missing_rules = sorted(set(required) - rules)
    if missing_rules:
        blockers.append("missing selection_rules: " + ", ".join(missing_rules))
    single_route = None
    route_error = None
    try:
        single_route = classify_case(case)
    except Exception as exc:  # plan should return rejection reason, not crash
        route_error = str(exc)
    one_shot = bool(
        route_error is None
        and single_route is not None
        and not case.requested_metrics
        and not case.bolts
        and not missing_rules
        and bundle.model_path.is_file()
        and inv_path.is_file()
    )
    return {
        "case_id": case.case_id,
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
        "route_error": route_error,
        "blockers": blockers,
        "workflow_plan": workflow_dict,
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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_case(case: CaseSpec) -> str:
    """Choose one verified route or reject mixed/unimplemented scopes explicitly."""
    if case.workflow is not None:
        try:
            return plan_workflow(case).route
        except ValueError as exc:
            raise UnsupportedPipelineCase(f"workflow 不受支持: {exc}") from exc
    if case.bolts:
        raise UnsupportedPipelineCase(
            "螺栓连接已有显式面 ID 的原型，但 bolts 位置→孔面映射尚未接入统一流水线"
        )
    if case.shock is not None:
        if getattr(case.shock, "kind", None) != "srs":
            raise UnsupportedPipelineCase(
                f"统一流水线只接入 shock.kind='srs'；收到 {getattr(case.shock, 'kind', None)!r}"
            )
        extra = []
        if case.thermal is not None:
            extra.append("thermal")
        if case.random_vibration is not None:
            extra.append("random_vibration")
        if case.loads or case.gravity is not None:
            extra.append("static")
        if extra:
            raise UnsupportedPipelineCase(
                "SRS 响应谱已接入单族路由，但不能与其它分析族自动叠加；收到 shock + "
                + " + ".join(extra)
            )
        return "response_spectrum_srs"
    if case.coupling is not None:
        if case.thermal is None:
            raise UnsupportedPipelineCase("coupling 需要 thermal 输入")
        extra = []
        if case.loads or case.gravity is not None:
            extra.append("static")
        if case.random_vibration is not None:
            extra.append("random_vibration")
        if extra:
            raise UnsupportedPipelineCase(
                "热-结构单向耦合原型尚不支持叠加机械/动态输入: " + " + ".join(extra)
            )
        return "thermal_structural_one_way"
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
        return "steady_thermal"
    if family == "random_vibration":
        return "random_vibration"
    return "static_multimaterial" if len(case.materials) > 1 else "static_loads"


def _parse_first_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.match(r"\s*([-+0-9.eE]+)", str(value))
    return float(match.group(1)) if match else None


def _summarize_metrics(route: str, raw: dict[str, Any], after: dict[str, Any] | None = None) -> dict[str, Any]:
    if route in ("static_loads", "static_multimaterial"):
        return {
            "max_total_deformation_m": _parse_first_number(raw.get("max_total_deformation")),
            "max_equivalent_stress_Pa": _parse_first_number(raw.get("max_equivalent_stress")),
            "reaction_total_N": _parse_first_number(raw.get("reaction_total")),
            "material_mode": raw.get("material_mode"),
        }
    if route == "steady_thermal":
        return {
            "min_temperature_C": _parse_first_number(raw.get("min_temperature")),
            "max_temperature_C": _parse_first_number(raw.get("max_temperature")),
            "avg_temperature_C": _parse_first_number(raw.get("avg_temperature")),
            "material": raw.get("material"),
        }
    if route == "random_vibration":
        return {
            "random_1sigma_directional_deformation_m": _parse_first_number(
                raw.get("baseline_rv_directional_deformation_maximum")
            ),
            "random_1sigma_equivalent_stress_Pa": _parse_first_number(
                raw.get("baseline_rv_equivalent_stress_maximum")
            ),
            "scaled_4x_directional_deformation_m": _parse_first_number(
                raw.get("scaled_rv_directional_deformation_maximum")
            ),
            "scaled_4x_equivalent_stress_Pa": _parse_first_number(
                raw.get("scaled_rv_equivalent_stress_maximum")
            ),
            "material_mode": raw.get("material_mode"),
        }
    if route == "response_spectrum_srs":
        return {
            "shock_directional_deformation_max_m": _parse_first_number(
                raw.get("final_rs_directional_deformation_maximum")
            ),
            "shock_equivalent_stress_max_Pa": _parse_first_number(
                raw.get("final_rs_equivalent_stress_maximum")
            ),
            "modal_state": raw.get("final_modal_state"),
            "response_spectrum_state": raw.get("final_rs_state"),
        }
    if route == "thermal_structural_one_way":
        readback = after or {}
        return {
            "temperature_max_C": _parse_first_number(readback.get("thermal_result_TemperatureResult_maximum")),
            "temperature_min_C": _parse_first_number(readback.get("thermal_result_TemperatureResult_minimum")),
            "structural_directional_deformation_max_m": _parse_first_number(
                readback.get("structural_result_DirectionalDeformation_maximum")
            ),
            "structural_directional_deformation_global_average_m": _parse_first_number(
                readback.get("structural_result_DirectionalDeformation_average")
            ),
            "structural_equivalent_stress_max_Pa": _parse_first_number(
                readback.get("structural_result_EquivalentStress_maximum")
            ),
            "thermal_state": readback.get("thermal_analysis_state"),
            "structural_state": readback.get("structural_analysis_state"),
        }
    if route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
        return {
            "static_total_deformation_max_m": _parse_first_number(
                raw.get("static_total_deformation_maximum")
            ),
            "static_equivalent_stress_max_Pa": _parse_first_number(
                raw.get("static_equivalent_stress_maximum")
            ),
            "static_reaction_total_N": _parse_first_number(
                raw.get("static_reaction_total")
            ),
            "random_1sigma_directional_deformation_m": _parse_first_number(
                raw.get("baseline_rv_directional_deformation_maximum")
            ),
            "random_1sigma_equivalent_stress_Pa": _parse_first_number(
                raw.get("baseline_rv_equivalent_stress_maximum")
            ),
            "scaled_4x_directional_deformation_m": _parse_first_number(
                raw.get("scaled_rv_directional_deformation_maximum")
            ),
            "scaled_4x_equivalent_stress_Pa": _parse_first_number(
                raw.get("scaled_rv_equivalent_stress_maximum")
            ),
            "material_mode": raw.get("material_mode"),
            "static_state": raw.get("final_static_state"),
            "modal_state": raw.get("final_modal_state"),
            "random_vibration_state": raw.get("final_rv_state"),
        }
    raise UnsupportedPipelineCase(f"no metric summary for route {route!r}")


def _prepare_route(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    allow_model_default_material: bool,
) -> tuple[str, str, str, str, tuple[str, ...], dict[str, Any], Any]:
    route = classify_case(case)
    if element_size_mm <= 0:
        raise ValueError("element_size_mm 必须大于 0")
    if route == "thermal_structural_one_way":
        resolved = build_coupled_thermal_structural_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        setup, readback = (
            render_thermal_structural_setup(resolved.setup),
            render_thermal_structural_readback(),
        )
        template = "Steady-State Thermal -> Static Structural"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "static_loads":
        resolved = build_static_loads_setup_from_case(case, inventory, element_size_mm=element_size_mm)
        setup, readback = (
            render_mechanical_static_loads_setup(resolved.setup),
            render_mechanical_static_readback(),
        )
        template = "Static Structural"
        assumptions: tuple[str, ...] = ()
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "static_multimaterial":
        resolved = build_multimaterial_static_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_multi_material_static_setup(resolved.setup),
            render_multi_material_readback(),
        )
        template = "Static Structural"
        assumptions = ()
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "steady_thermal":
        resolved = build_thermal_setup_from_case(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
        )
        if resolved.thermal_property_override is not None:
            setup = render_thermal_setup_with_override(
                resolved.setup, resolved.thermal_property_override
            )
            readback = render_thermal_material_readback()
        else:
            setup, readback = (
                render_mechanical_thermal_setup(resolved.setup),
                render_mechanical_thermal_readback(),
            )
        template = "Steady-State Thermal"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "random_vibration":
        resolved = build_modal_random_setup_from_case(case, inventory, element_size_mm=element_size_mm)
        setup, readback = render_modal_random_setup(resolved.setup), render_modal_random_readback()
        template = "Random Vibration"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == "response_spectrum_srs":
        resolved = build_modal_shock_setup_from_case(case, inventory, element_size_mm=element_size_mm)
        setup, readback = render_modal_shock_setup(resolved.setup), render_modal_shock_readback()
        template = "Modal+ResponseSpectrum"
        assumptions = tuple(resolved.assumptions)
        resolution = {"active_body_ids": list(resolved.active_body_ids), "audits": [a.to_dict() for a in resolved.audits]}
    elif route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
        resolved = build_prestressed_modal_random_setup_from_case(
            case, inventory, element_size_mm=element_size_mm
        )
        setup, readback = (
            render_prestressed_modal_random_setup(resolved.setup),
            render_prestressed_modal_random_readback(),
        )
        template = "Random Vibration"
        assumptions = tuple(resolved.assumptions)
        resolution = resolved.to_dict()
    else:  # pragma: no cover
        raise UnsupportedPipelineCase(route)
    return route, template, setup, readback, assumptions, resolution, resolved


def run_case(
    case_path: str | Path,
    *,
    run_id: str,
    inventory_path: str | Path | None = None,
    run_root: str | Path = DEFAULT_RUN_ROOT,
    element_size_mm: float = 2.0,
    allow_model_default_material: bool = False,
    timeout_s: int = 1800,
    setup_timeout_s: int = 600,
) -> PipelineOutcome:
    """Run one supported case through the unified route and write a RunManifest.

    Preflight errors (bad schema, missing inventory/rule, unsupported mixed
    physics, existing run dir) raise before any solver launch. Solver-side
    failures return a failed outcome with evidence instead of raising.
    """
    if not _RUN_ID.match(run_id):
        raise ValueError("run_id 必须匹配 [A-Za-z0-9][A-Za-z0-9_.-]{0,47}")
    bundle = load_case_file(case_path)
    case = bundle.case
    inv_path = Path(inventory_path) if inventory_path else bundle.source_path.parent / "observed_inventory.json"
    if not inv_path.is_file():
        raise FileNotFoundError(f"inventory 不存在: {inv_path}；请先生成 inventory")
    inventory = json.loads(inv_path.read_text(encoding="utf-8"))
    route, template, setup_script, readback_script, assumptions, resolution, resolved_obj = _prepare_route(
        case,
        inventory,
        element_size_mm=element_size_mm,
        allow_model_default_material=allow_model_default_material,
    )
    run_dir = Path(run_root) / case.case_id / run_id
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII: {run_dir}")
    if run_dir.exists():
        raise FileExistsError(f"拒绝复用已有运行目录: {run_dir}")
    if route == "response_spectrum_srs":
        batch = run_modal_shock_linked(
            run_dir,
            geometry_file=bundle.model_path,
            config=resolved_obj.setup,
            timeout_s=timeout_s,
            setup_timeout_s=setup_timeout_s,
        )
    elif route == "thermal_structural_one_way":
        batch = run_thermal_structural_coupled(
            run_dir,
            geometry_file=bundle.model_path,
            config=resolved_obj.setup,
            timeout_s=timeout_s,
            setup_timeout_s=setup_timeout_s,
        )
    else:
        batch = run_workbench_mechanical_batch(
            run_dir,
            template=template,
            geometry_file=bundle.model_path,
            mech_setup_script=setup_script,
            mech_readback_script=readback_script,
            timeout_s=timeout_s,
            setup_timeout_s=setup_timeout_s,
            finalize_update=True,
        )
    transport_ok = bool(
        batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker
    )
    raw: dict[str, Any] = {}
    after: dict[str, Any] = {}
    error: str | None = None
    if transport_ok:
        raw_path, after_path = run_dir / "results.json", run_dir / "results_after_update.json"
        if raw_path.is_file() and after_path.is_file():
            raw = json.loads(raw_path.read_text(encoding="utf-8"))
            after = json.loads(after_path.read_text(encoding="utf-8"))
        else:
            transport_ok = False
            error = "results.json or results_after_update.json missing after reported success"
    if not transport_ok and error is None:
        details = []
        for name in ("mechanical_error.txt", "mechanical_readback_error.txt", "mech_status.txt", "FAILED"):
            path = run_dir / name
            if path.is_file():
                details.append(f"{name}: {path.read_text(encoding='utf-8', errors='replace')[:500]}")
        error = "; ".join(details) or f"solver batch failed rc={batch.returncode} timed_out={batch.timed_out}"
    metrics = _summarize_metrics(route, raw, after) if transport_ok else {}

    # Persist immutable snapshots and hash-linked manifest after the run (post-run registration).
    input_dir = run_dir / "input"
    case_snap = input_dir / "case_snapshot.yaml"
    inv_snap = input_dir / "inventory_snapshot.json"
    shutil.copy2(bundle.source_path, case_snap)
    shutil.copy2(inv_path, inv_snap)
    staged_geoms = [p for p in input_dir.iterdir() if p.is_file() and p not in (case_snap, inv_snap)]
    inputs = [
        make_input_ref(run_dir, "case", case_snap),
        make_input_ref(run_dir, "inventory", inv_snap),
    ] + [make_input_ref(run_dir, "geometry", p) for p in staged_geoms]
    manifest = create_manifest(
        case_id=case.case_id,
        run_id=run_id,
        operator="cae-auto pipeline",
        inputs=inputs,
        solver_environment=capture_solver_environment(),
        stage_names=(route,),
        tool_name="cae-auto",
        tool_version=__version__,
    )
    manifest = begin_stage(
        manifest,
        route,
        command=("RunWB2.exe", "-B", "-R", str(run_dir / "journal.wbjn")),
    )
    evidence_candidates = [
        "input/case_snapshot.yaml",
        "input/inventory_snapshot.json",
        "journal.wbjn",
        "journal_log.txt",
        "mech_setup.py",
        "mech_readback.py",
        "mech_status.txt",
        "results.json",
        "results_after_update.json",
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
        "mech_log.txt",
        "solve_out_thermal.txt",
        "solve_out_structural.txt",
        "workbench_thermal_system.txt",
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
    verification = verify_evidence_hashes(manifest, run_dir)

    # Keep resolution and transport alongside the immutable manifest; not included as its own evidence.
    audit_extra = {
        "route": route,
        "resolution": resolution,
        "transport": json.loads(batch.to_json()),
        "readback": after,
    }
    (run_dir / "pipeline_resolution.json").write_text(
        json.dumps(audit_extra, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    outcome = PipelineOutcome(
        case_id=case.case_id,
        run_id=run_id,
        analysis=route,
        status="succeeded" if transport_ok else "failed",
        run_dir=str(run_dir),
        manifest_path=str(manifest_path),
        manifest_verified=bool(verification.ok),
        transport_ok=transport_ok,
        duration_s=batch.duration_s,
        metrics=metrics,
        assumptions=assumptions,
        error=error,
    )
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return outcome


def run_inventory_for_case(
    case_path: str | Path,
    *,
    run_id: str,
    output_path: str | Path | None = None,
    run_root: str | Path = DEFAULT_RUN_ROOT,
) -> Path:
    """Import model in real Workbench and save a portable observed_inventory.json."""
    if not _RUN_ID.match(run_id):
        raise ValueError("run_id 格式非法")
    bundle = load_case_file(case_path)
    run_dir = Path(run_root) / bundle.case.case_id / f"inventory_{run_id}"
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII: {run_dir}")
    batch = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=bundle.model_path,
        mech_setup_script=mechanical_inventory_script(),
        mech_readback_script=None,
        timeout_s=600,
        setup_timeout_s=300,
        finalize_update=False,
    )
    if not (batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker):
        raise RuntimeError(f"geometry inventory failed; see {run_dir / 'journal_log.txt'}")
    data = read_inventory(run_dir)
    # Bind the inventory to the exact model file it was produced from, so the mesh
    # capability can reject a stale inventory paired with a changed CAD file.
    data["model_sha256"] = sha256_file(bundle.model_path)
    target = Path(output_path) if output_path else bundle.source_path.parent / "observed_inventory.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return target
