"""Run trust state v1: single source of truth for execution / evidence / adoption.

Core computes ``TrustState`` (schema in ``schemas/trust_state.schema.json``);
``pipeline_result.json``, ``review_summary.json`` and ``adoption.json`` all
reference it.  UI and Markdown must not re-derive adoption eligibility.

This module is offline and dependency-free (stdlib only).
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

SCHEMA_VERSION = "1.0"

EXECUTION_STATES = ("not_started", "succeeded", "failed")
NUMERICAL_STATES = ("verified", "partial_unverified", "mismatch", "unavailable")
MESH_STATES = ("passed", "unverified", "not_enabled", "failed", "not_applicable")
CONVERGENCE_STATES = ("passed", "unlinked", "not_required", "failed", "unverified")
ACCEPTANCE_BASIS_STATES = ("provided", "missing", "not_applicable")
GEOMETRY_GATE_STATES = ("passed", "standalone", "stale", "failed", "not_applicable")
CONTACT_STATES = ("verified", "unconfirmed", "not_applicable")
MATERIAL_STATES = (
    "verified",
    "model_default_confirmed",
    "unverified",
    "invalid",
    "not_applicable",
)
ADOPTION_ELIGIBILITIES = ("exploratory", "formal", "limited", "reject")
ENGINEERING_CHECK_STATUSES = ("pass", "warn", "unverified", "fail")

# Canonical fatal flags (plan 6.2.2 + geometry gate stale/failed from 5.2).
FATAL_FLAGS = frozenset(
    {
        "solver_execution_failed",
        "manifest_not_verified",
        "transport_not_ok",
        "readback_mismatch",
        "readback_unavailable",
        "solution_not_solved",
        "mesh_quality_failed",
        "convergence_failed",
        "engineering_check_failed",
        "unsupported_or_unconfirmed_contact",
        "material_input_invalid",
        "geometry_gate_stale",
        "geometry_gate_failed",
    }
)

# Review-level flag names -> canonical fatal flags.
FLAG_TO_FATAL: dict[str, str] = {
    "pipeline_result_missing": "solver_execution_failed",
    "pipeline_result_invalid": "solver_execution_failed",
    "solver_status_unknown": "solver_execution_failed",
    "mesh_quality_gate_failed": "mesh_quality_failed",
    "convergence_linkage_mismatch": "convergence_failed",
    "convergence_incomplete": "convergence_failed",
    "convergence_not_converged": "convergence_failed",
    "convergence_failed": "convergence_failed",
    "geometry_gate_stale": "geometry_gate_stale",
    "geometry_gate_failed": "geometry_gate_failed",
}

# Readback classifications (verification.py) and legacy review statuses.
READBACK_CLASSIFICATIONS = (
    "complete_verified",
    "partial_unverified",
    "mismatch",
    "unavailable",
)
_LEGACY_READBACK_STATUS = {
    "compared": "complete_verified",
    "readback_only": "partial_unverified",
    "not_available": "unavailable",
    "mismatch": "mismatch",
}

_FLAG_REASONS: dict[str, str] = {
    "solver_execution_failed": "求解执行失败，结果不可作为工程结论",
    "manifest_not_verified": "manifest/证据哈希未通过校验",
    "transport_not_ok": "求解传输或交付文件不完整",
    "readback_mismatch": "initial/readback 指标不一致",
    "readback_unavailable": "缺少可用的回读核对证据",
    "solution_not_solved": "分析/求解状态不是 Solved",
    "mesh_quality_failed": "网格质量门未通过",
    "convergence_failed": "关联的网格收敛研究未通过",
    # Engineering-check wording (research review §2): these are engineering
    # plausibility/sanity checks over declared inputs and read-back evidence;
    # they never constitute V&V validation (no experimental comparison, no
    # model-form accuracy estimate).
    "engineering_check_failed": "工程合理性检查（sanity check，不构成 V&V validation）失败且阻断采用",
    "engineering_check_warn": "工程合理性检查（sanity check，不构成 V&V validation）告警",
    "engineering_check_unverified": "工程合理性检查（sanity check，不构成 V&V validation）未验证，不视为已合格",
    "unsupported_or_unconfirmed_contact": "存在未确认或不支持的接触界面",
    "material_input_invalid": "材料输入非法（如未知牌号/错误物性）",
    "geometry_gate_stale": "几何与 study 绑定已过期（模型/盘点/工况变化）",
    "geometry_gate_failed": "几何 gate 校验失败",
    "readback_unverified": "回读仅部分指标可验证，不等同于全量比较通过",
    "mesh_quality_unverified": "缺少网格质量证据（default/未启用质量门）",
    "convergence_unverified": "收敛研究未关联或结论未验证",
    "convergence_unlinked": "收敛研究未关联",
    "acceptance_basis_missing": "未提供工程限值/许用值，不能由 AI 猜测默认值",
    "standalone_geometry": "standalone 模式未绑定 study 几何 gate，不能正式采用",
    "geometry_gate_unverified": "几何来源未经 study 绑定校验",
    "material_unverified": "材料状态未验证",
    "grade_unapplied": "材料牌号未应用（仅标签/模型默认材料）",
    "model_default_material": "使用导入模型默认材料（已确认，但物性未逐项验证）",
    "linearity_unverified": "4x 线性度未验证",
    "linearity_4x_ratio_review": "4x 线性度比例需要复核",
    "modal_coverage_unverified": "模态覆盖未验证",
    "modal_coverage_insufficient": "模态提取频带不足",
}


def normalize_readback_classification(status: Any, *, has_mismatches: bool = False) -> str:
    """Map new/legacy readback status values to the v1 classification."""
    if isinstance(status, str):
        text = status.strip()
        if text in READBACK_CLASSIFICATIONS:
            return text
        if text in _LEGACY_READBACK_STATUS:
            mapped = _LEGACY_READBACK_STATUS[text]
            if has_mismatches and mapped != "mismatch":
                return "mismatch"
            return mapped
    return "mismatch" if has_mismatches else "unavailable"


def canonical_fatal_flags(flags: Sequence[str]) -> list[str]:
    """Return canonical fatal flags for any review/trust flag list (order-preserving)."""
    canonical: list[str] = []
    for raw in flags:
        if not isinstance(raw, str) or not raw.strip():
            continue
        flag = raw.strip()
        target: str | None = None
        if flag in FLAG_TO_FATAL:
            target = FLAG_TO_FATAL[flag]
        elif flag in FATAL_FLAGS:
            target = flag
        if target and target not in canonical:
            canonical.append(target)
    return canonical


def _validate_checks(checks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    validated: list[dict[str, Any]] = []
    for index, item in enumerate(checks):
        if not isinstance(item, Mapping):
            raise ValueError(f"engineering_checks[{index}] 必须是对象")
        check_id = item.get("check_id")
        status = item.get("status")
        if not isinstance(check_id, str) or not check_id.strip():
            raise ValueError(f"engineering_checks[{index}].check_id 必须为非空字符串")
        if status not in ENGINEERING_CHECK_STATUSES:
            raise ValueError(
                f"engineering_checks[{index}].status 非法: {status!r} "
                f"（允许 {ENGINEERING_CHECK_STATUSES}）"
            )
        blocks = item.get("blocks_adoption")
        if not isinstance(blocks, bool):
            raise ValueError(
                f"engineering_checks[{index}].blocks_adoption 必须为 bool"
            )
        normalized = {
            "check_id": check_id.strip(),
            "status": status,
            "inputs": list(item.get("inputs") or []),
            "observed": dict(item.get("observed") or {}),
            "threshold": dict(item.get("threshold") or {}),
            "evidence": list(item.get("evidence") or []),
            "message": str(item.get("message") or ""),
            "blocks_adoption": blocks,
        }
        validated.append(normalized)
    return validated


def _append_unique(items: list[str], value: str) -> None:
    if value and value not in items:
        items.append(value)


def _check_state(value: str, allowed: Sequence[str], field: str) -> str:
    if value not in allowed:
        raise ValueError(f"TrustState.{field} 非法: {value!r}（允许 {tuple(allowed)}）")
    return value


def evaluate_trust_state(
    *,
    execution: str,
    numerical: str,
    mesh: str,
    convergence: str,
    acceptance_basis: str,
    engineering_checks: Sequence[Mapping[str, Any]] = (),
    geometry_gate: str = "not_applicable",
    contact_state: str = "not_applicable",
    material_state: str = "not_applicable",
    extra_flags: Sequence[str] = (),
) -> dict[str, Any]:
    """Compute the canonical TrustState v1 object.

    All inputs are closed enums; invalid values raise ``ValueError`` instead of
    silently defaulting to a passing state.
    """
    execution = _check_state(execution, EXECUTION_STATES, "execution")
    numerical = _check_state(numerical, NUMERICAL_STATES, "numerical")
    mesh = _check_state(mesh, MESH_STATES, "mesh")
    convergence = _check_state(convergence, CONVERGENCE_STATES, "convergence")
    acceptance_basis = _check_state(
        acceptance_basis, ACCEPTANCE_BASIS_STATES, "acceptance_basis"
    )
    geometry_gate = _check_state(geometry_gate, GEOMETRY_GATE_STATES, "geometry_gate")
    contact_state = _check_state(contact_state, CONTACT_STATES, "contact_state")
    material_state = _check_state(material_state, MATERIAL_STATES, "material_state")
    checks = _validate_checks(engineering_checks)

    fatal: list[str] = []
    unresolved: list[str] = []

    # Extra flags from review/pipeline: fatal ones canonicalised, others kept
    # as non-fatal unresolved flags (they still block formal eligibility).
    for raw in extra_flags:
        if not isinstance(raw, str) or not raw.strip():
            continue
        flag = raw.strip()
        canonical = canonical_fatal_flags([flag])
        if canonical:
            _append_unique(fatal, canonical[0])
        else:
            _append_unique(unresolved, flag)

    if execution == "failed":
        _append_unique(fatal, "solver_execution_failed")
    if numerical == "mismatch":
        _append_unique(fatal, "readback_mismatch")
    elif numerical == "unavailable":
        _append_unique(fatal, "readback_unavailable")
    elif numerical == "partial_unverified":
        _append_unique(unresolved, "readback_unverified")
    if mesh == "failed":
        _append_unique(fatal, "mesh_quality_failed")
    elif mesh in ("unverified", "not_enabled", "not_applicable"):
        _append_unique(unresolved, "mesh_quality_unverified")
    if convergence == "failed":
        _append_unique(fatal, "convergence_failed")
    elif convergence in ("unlinked", "unverified"):
        _append_unique(unresolved, "convergence_unlinked")
    if acceptance_basis == "missing":
        _append_unique(unresolved, "acceptance_basis_missing")
    if geometry_gate == "stale":
        _append_unique(fatal, "geometry_gate_stale")
    elif geometry_gate == "failed":
        _append_unique(fatal, "geometry_gate_failed")
    elif geometry_gate == "standalone":
        _append_unique(unresolved, "standalone_geometry")
    elif geometry_gate == "not_applicable":
        _append_unique(unresolved, "geometry_gate_unverified")
    if contact_state == "unconfirmed":
        _append_unique(fatal, "unsupported_or_unconfirmed_contact")
    if material_state == "invalid":
        _append_unique(fatal, "material_input_invalid")
    elif material_state == "model_default_confirmed":
        _append_unique(unresolved, "grade_unapplied")
        _append_unique(unresolved, "material_unverified")
    elif material_state == "unverified":
        _append_unique(unresolved, "material_unverified")

    for check in checks:
        status = check["status"]
        check_id = check["check_id"]
        if status == "fail" and check["blocks_adoption"]:
            _append_unique(fatal, "engineering_check_failed")
            _append_unique(unresolved, f"engineering_check_failed:{check_id}")
        elif check["blocks_adoption"] and status in ("warn", "unverified"):
            _append_unique(unresolved, f"engineering_check_{status}:{check_id}")
        elif status in ("warn", "unverified", "fail"):
            _append_unique(unresolved, f"engineering_check_{status}:{check_id}")

    if fatal:
        eligibility = "reject"
    elif execution == "not_started":
        eligibility = "exploratory"
    elif unresolved:
        eligibility = "limited"
    else:
        eligibility = "formal"

    reasons: list[str] = []
    for flag in [*fatal, *unresolved]:
        reason = _FLAG_REASONS.get(flag)
        if reason is None and ":" in flag:
            prefix, check_id = flag.split(":", 1)
            reason = _FLAG_REASONS.get(prefix, prefix) + f"（{check_id}）"
        _append_unique(reasons, reason or flag)

    return {
        "schema_version": SCHEMA_VERSION,
        "execution": execution,
        "numerical": numerical,
        "mesh": mesh,
        "convergence": convergence,
        "acceptance_basis": acceptance_basis,
        "engineering_checks": checks,
        "geometry_gate": geometry_gate,
        "contact_state": contact_state,
        "material_state": material_state,
        "adoption_eligibility": eligibility,
        "fatal_flags": fatal,
        "unresolved_flags": unresolved,
        "reasons": reasons,
    }



def _rule_for_selector(snapshot: Mapping[str, Any], selector: Any) -> Mapping[str, Any] | None:
    if not isinstance(selector, str):
        return None
    rules = snapshot.get("selection_rules")
    if not isinstance(rules, Mapping):
        return None
    rule = rules.get(selector)
    return rule if isinstance(rule, Mapping) else None


def _material_targets_multiple_bodies(snapshot: Mapping[str, Any], material: Mapping[str, Any]) -> bool:
    rule = _rule_for_selector(snapshot, material.get("target"))
    if not rule:
        return False
    mode = rule.get("mode")
    if mode == "body_ids":
        ids = rule.get("ids")
        return isinstance(ids, list) and len(ids) > 1
    if mode == "body_name":
        names = rule.get("names")
        return isinstance(names, list) and len(names) > 1
    return False


def infer_acceptance_basis(case_snapshot: Mapping[str, Any] | None) -> str:
    """provided only when user declared at least one positive acceptance limit."""
    snapshot = case_snapshot if isinstance(case_snapshot, Mapping) else {}
    acceptance = snapshot.get("acceptance")
    if isinstance(acceptance, Mapping):
        limits = acceptance.get("limits")
        if isinstance(limits, Mapping) and any(
            isinstance(value, (int, float)) and not isinstance(value, bool)
            for value in limits.values()
        ):
            return "provided"
    return "missing"


def infer_material_state(
    case_snapshot: Mapping[str, Any] | None,
    outcome: Mapping[str, Any] | None = None,
) -> str:
    snapshot = case_snapshot if isinstance(case_snapshot, Mapping) else {}
    materials = snapshot.get("materials")
    if not isinstance(materials, list) or not materials:
        return "not_applicable"
    outcome_map = outcome if isinstance(outcome, Mapping) else {}
    text_parts: list[str] = []
    for key in ("assumptions", "warnings", "error"):
        value = outcome_map.get(key)
        if isinstance(value, (list, tuple)):
            text_parts.extend(str(item) for item in value)
        elif isinstance(value, str):
            text_parts.append(value)
    text = " ".join(text_parts)
    if "unknown_material_grade" in text or "material_input_invalid" in text:
        return "invalid"
    states: list[str] = []
    for material in materials:
        if not isinstance(material, Mapping):
            continue
        props = material.get("properties")
        if isinstance(props, Mapping) and props:
            states.append("verified")
            continue
        grade = material.get("grade")
        if not isinstance(grade, str) or not grade.strip():
            states.append("invalid")
            continue
        if grade.strip().upper() == "MODEL_DEFAULT":
            states.append("model_default_confirmed")
            continue
        try:
            from cae_auto.materials import material_library_has_grade

            known = material_library_has_grade(grade)
        except Exception:
            known = False
        if known:
            states.append("verified")
        else:
            states.append("unverified")
    if "invalid" in states:
        return "invalid"
    if "unverified" in states:
        return "unverified"
    if "model_default_confirmed" in states:
        return "model_default_confirmed"
    return "verified"


def infer_contact_state(
    case_snapshot: Mapping[str, Any] | None,
    *,
    raw: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
) -> str:
    snapshot = case_snapshot if isinstance(case_snapshot, Mapping) else {}
    materials = snapshot.get("materials")
    if not isinstance(materials, list) or not materials:
        return "not_applicable"
    contacts_cfg = snapshot.get("contacts")
    policy = contacts_cfg.get("policy") if isinstance(contacts_cfg, Mapping) else None
    bolts = snapshot.get("bolts")
    has_bolts = isinstance(bolts, list) and bool(bolts)
    multi_body = len(materials) > 1 or has_bolts or any(
        isinstance(material, Mapping) and _material_targets_multiple_bodies(snapshot, material)
        for material in materials
    )
    if not multi_body:
        return "not_applicable"
    after_map = after if isinstance(after, Mapping) else {}
    if has_bolts:
        contacts_rows = after_map.get("bolt_interface_contacts")
        beams = after_map.get("beams")
        if isinstance(contacts_rows, list) and isinstance(beams, list) and beams:
            return "verified"
        return "unconfirmed"
    if policy == "bonded":
        summary = after_map.get("contact_summary")
        if isinstance(summary, Mapping):
            count = summary.get("count")
            unsuppressed = summary.get("unsuppressed_count")
            if (
                isinstance(count, int)
                and count > 0
                and isinstance(unsuppressed, int)
                and unsuppressed > 0
            ):
                return "verified"
        return "unconfirmed"
    return "unconfirmed"


def infer_numerical_state(readback_summary: Mapping[str, Any] | None) -> str:
    if not isinstance(readback_summary, Mapping):
        return "unavailable"
    mismatches = readback_summary.get("mismatches")
    has_mismatches = isinstance(mismatches, list) and bool(mismatches)
    classification = normalize_readback_classification(
        readback_summary.get("classification", readback_summary.get("status")),
        has_mismatches=has_mismatches,
    )
    mapping = {
        "complete_verified": "verified",
        "partial_unverified": "partial_unverified",
        "mismatch": "mismatch",
        "unavailable": "unavailable",
    }
    state = mapping[classification]
    if readback_summary.get("ok") is True and classification != "complete_verified":
        state = "partial_unverified"
    return state


def infer_mesh_state_from_config(
    mesh_cfg: Mapping[str, Any] | None,
    metrics: Mapping[str, Any] | None = None,
) -> str:
    cfg = mesh_cfg if isinstance(mesh_cfg, Mapping) else {}
    decision = cfg.get("decision") or "default"
    if decision != "explicit":
        return "unverified"
    if cfg.get("quality_policy") == "disabled":
        return "not_enabled"
    if not cfg.get("quality_gates"):
        return "not_enabled"
    passed = (metrics or {}).get("mesh_quality_gates_passed")
    if passed is True:
        return "passed"
    return "failed" if passed is False else "not_enabled"


def infer_mesh_state(
    mesh_quality: Mapping[str, Any] | None,
    *,
    case_snapshot: Mapping[str, Any] | None = None,
) -> str:
    summary = mesh_quality if isinstance(mesh_quality, Mapping) else {}
    status = summary.get("status")
    if status == "pass":
        return "passed"
    if status == "fail":
        return "failed"
    if status == "not_enabled":
        return "not_enabled"
    return "unverified"


def infer_convergence_state(
    convergence_summary: Mapping[str, Any] | None,
    *,
    convergence_expected: bool = False,
) -> str:
    summary = convergence_summary if isinstance(convergence_summary, Mapping) else {}
    linked = summary.get("linked")
    if linked is True:
        if summary.get("linkage_verified") is False:
            return "failed"
        if summary.get("status") != "succeeded" or summary.get("completion") == "partial":
            return "failed"
        converged = summary.get("converged")
        if converged is True:
            return "passed"
        if converged is False:
            return "failed"
        return "unverified"
    if summary.get("status") == "linkage_mismatch" or summary.get("linkage_issues"):
        return "failed"
    return "unlinked" if convergence_expected else "not_required"


def infer_geometry_gate(
    run_dir: str | Path | None,
    *,
    outcome: Mapping[str, Any] | None = None,
) -> str:
    """Infer geometry gate state from an enclosing study.json (no study => standalone)."""
    if run_dir is None:
        return "standalone"
    from pathlib import Path

    directory = Path(run_dir).expanduser().resolve()
    study_file = None
    for parent in [directory, *directory.parents]:
        candidate = parent / "study.json"
        if candidate.is_file():
            study_file = candidate
            break
    if study_file is None:
        return "standalone"
    try:
        import json

        study = json.loads(study_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "failed"
    if not isinstance(study, Mapping):
        return "failed"
    geometry_gate = study.get("geometry_gate")
    if not isinstance(geometry_gate, Mapping) or not geometry_gate:
        return "failed"
    if geometry_gate.get("status") in ("failed", "rejected", "error"):
        return "failed"
    model_info = study.get("model") if isinstance(study.get("model"), Mapping) else {}
    final = model_info.get("final") if isinstance(model_info.get("final"), Mapping) else {}
    recorded_final = final.get("sha256")
    if not isinstance(recorded_final, str) or not recorded_final.strip():
        return "failed"
    recorded_final = recorded_final.strip().lower()
    outcome_map = outcome if isinstance(outcome, Mapping) else {}
    hashes = outcome_map.get("input_hashes") if isinstance(outcome_map.get("input_hashes"), Mapping) else {}
    run_model = hashes.get("model_sha256")
    run_inventory = hashes.get("inventory_sha256")
    if isinstance(run_model, str) and run_model.strip().lower() != recorded_final:
        return "stale"
    inventory_info = study.get("inventory") if isinstance(study.get("inventory"), Mapping) else {}
    recorded_inventory = inventory_info.get("sha256")
    if (
        isinstance(run_inventory, str)
        and isinstance(recorded_inventory, str)
        and run_inventory.strip().lower() != recorded_inventory.strip().lower()
    ):
        return "stale"
    bound_model = inventory_info.get("model_sha256")
    if isinstance(bound_model, str) and bound_model.strip().lower() != recorded_final:
        return "stale"
    return "passed"


def solution_state_flags(
    raw: Mapping[str, Any] | None, after: Mapping[str, Any] | None
) -> list[str]:
    for payload in (after, raw):
        if not isinstance(payload, Mapping):
            continue
        for key, value in payload.items():
            if key in ("analysis_state", "solution_state") or key.endswith(
                ("_analysis_state", "_solution_state")
            ):
                if isinstance(value, str) and value.strip() and value != "Solved":
                    return ["solution_not_solved"]
    return []


def build_trust_state(
    *,
    case_snapshot: Mapping[str, Any] | None = None,
    outcome: Mapping[str, Any] | None = None,
    mesh_quality: Mapping[str, Any] | None = None,
    readback_summary: Mapping[str, Any] | None = None,
    convergence_summary: Mapping[str, Any] | None = None,
    engineering_checks: Sequence[Mapping[str, Any]] = (),
    geometry_gate: str | None = None,
    run_dir: str | Path | None = None,
    outcome_error: str | None = None,
    extra_flags: Sequence[str] = (),
    convergence_expected: bool = False,
    raw: Mapping[str, Any] | None = None,
    after: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build TrustState v1 from review-level evidence (shared by pipeline/review)."""
    outcome_map = outcome if isinstance(outcome, Mapping) else {}
    flags: list[str] = [str(item) for item in extra_flags if str(item).strip()]
    status = outcome_map.get("status")
    transport_ok = outcome_map.get("transport_ok")
    manifest_verified = outcome_map.get("manifest_verified")
    if outcome_error:
        flags.append(outcome_error)
    if not isinstance(status, str) or not status.strip():
        if "pipeline_result_missing" not in flags and "pipeline_result_invalid" not in flags:
            flags.append("solver_status_unknown")
    elif status != "succeeded":
        flags.append("solver_execution_failed")
    if manifest_verified is not True:
        flags.append("manifest_not_verified")
    if transport_ok is not True:
        flags.append("transport_not_ok")
    for flag in solution_state_flags(raw, after):
        flags.append(flag)

    if (
        not outcome_error
        and status == "succeeded"
        and transport_ok is True
        and manifest_verified is True
    ):
        execution = "succeeded"
    else:
        execution = "failed"

    numerical = infer_numerical_state(readback_summary)
    if mesh_quality is None:
        if execution == "failed":
            mesh = "not_applicable"
        else:
            scenario = infer_mesh_state_from_config(
                (case_snapshot or {}).get("mesh") if isinstance(case_snapshot, Mapping) else None,
                outcome_map.get("metrics") if isinstance(outcome_map.get("metrics"), Mapping) else {},
            )
            mesh = scenario
    else:
        mesh = infer_mesh_state(mesh_quality, case_snapshot=case_snapshot)
        if mesh == "unverified" and execution == "failed" and not mesh_quality.get("enabled"):
            mesh = "not_applicable"
    convergence = infer_convergence_state(
        convergence_summary, convergence_expected=convergence_expected
    )
    acceptance_basis = infer_acceptance_basis(case_snapshot)
    material_state = infer_material_state(case_snapshot, outcome_map)
    if any(
        "unknown_material_grade" in flag or "material_input_invalid" in flag
        for flag in flags
    ):
        material_state = "invalid"
    contact_state = infer_contact_state(case_snapshot, raw=raw, after=after)
    if geometry_gate is None:
        geometry_gate = infer_geometry_gate(run_dir, outcome=outcome_map)
    else:
        geometry_gate = _check_state(geometry_gate, GEOMETRY_GATE_STATES, "geometry_gate")

    checks = list(engineering_checks or ())
    return evaluate_trust_state(
        execution=execution,
        numerical=numerical,
        mesh=mesh,
        convergence=convergence,
        acceptance_basis=acceptance_basis,
        engineering_checks=checks,
        geometry_gate=geometry_gate,
        contact_state=contact_state,
        material_state=material_state,
        extra_flags=flags,
    )


def validate_trust_state_payload(payload: Mapping[str, Any]) -> list[str]:
    """Return validation errors for a TrustState object (empty means valid)."""
    errors: list[str] = []
    if not isinstance(payload, Mapping):
        return ["trust_state 必须是 JSON 对象"]
    required = (
        "schema_version",
        "execution",
        "numerical",
        "mesh",
        "convergence",
        "acceptance_basis",
        "engineering_checks",
        "geometry_gate",
        "contact_state",
        "material_state",
        "adoption_eligibility",
        "fatal_flags",
        "unresolved_flags",
        "reasons",
    )
    for key in required:
        if key not in payload:
            errors.append(f"缺少字段 {key}")
    if payload.get("schema_version") != SCHEMA_VERSION:
        errors.append(
            f"schema_version 必须为 {SCHEMA_VERSION!r}，收到 {payload.get('schema_version')!r}"
        )
    enum_fields = (
        ("execution", EXECUTION_STATES),
        ("numerical", NUMERICAL_STATES),
        ("mesh", MESH_STATES),
        ("convergence", CONVERGENCE_STATES),
        ("acceptance_basis", ACCEPTANCE_BASIS_STATES),
        ("geometry_gate", GEOMETRY_GATE_STATES),
        ("contact_state", CONTACT_STATES),
        ("material_state", MATERIAL_STATES),
        ("adoption_eligibility", ADOPTION_ELIGIBILITIES),
    )
    for key, allowed in enum_fields:
        if key in payload and payload[key] not in allowed:
            errors.append(f"{key} 非法: {payload[key]!r}")
    for key in ("fatal_flags", "unresolved_flags", "reasons"):
        value = payload.get(key)
        if not isinstance(value, list) or any(
            not isinstance(item, str) or not item for item in value
        ):
            errors.append(f"{key} 必须为非空字符串数组")
    if isinstance(payload.get("fatal_flags"), list):
        unknown_fatal = [
            item for item in payload["fatal_flags"] if item not in FATAL_FLAGS
        ]
        if unknown_fatal:
            errors.append(f"fatal_flags 含非规范项: {unknown_fatal}")
    checks = payload.get("engineering_checks")
    if isinstance(checks, list):
        for index, item in enumerate(checks):
            if not isinstance(item, Mapping):
                errors.append(f"engineering_checks[{index}] 必须是对象")
                continue
            for key in (
                "check_id",
                "status",
                "inputs",
                "observed",
                "threshold",
                "evidence",
                "message",
                "blocks_adoption",
            ):
                if key not in item:
                    errors.append(f"engineering_checks[{index}] 缺少 {key}")
            if item.get("status") not in ENGINEERING_CHECK_STATUSES:
                errors.append(f"engineering_checks[{index}].status 非法")
            if not isinstance(item.get("blocks_adoption"), bool):
                errors.append(f"engineering_checks[{index}].blocks_adoption 必须为 bool")
    else:
        errors.append("engineering_checks 必须为数组")
    return errors


def validate_adoption(
    payload: Mapping[str, Any],
    *,
    unresolved_flags: Sequence[str] = (),
    trust_state: Mapping[str, Any] | None = None,
) -> list[str]:
    """Validate an adoption payload against the TrustState contract.

    Retained ``unresolved_flags``-only mode for backward compatibility with
    older callers; ``record_adoption`` always passes ``trust_state``.
    """
    errors: list[str] = []
    if not isinstance(payload, Mapping):
        return ["adoption payload 必须是 JSON 对象"]
    decision = payload.get("decision")
    if decision not in (
        "accepted_for_engineering",
        "accepted_with_limitations",
        "rejected",
    ):
        errors.append(
            "decision 必须是 accepted_for_engineering, accepted_with_limitations, "
            f"rejected 之一，收到 {decision!r}"
        )
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        errors.append("reason 必须为非空字符串")
    scope = payload.get("scope")
    operator = payload.get("operator")
    if not isinstance(operator, str) or not operator.strip():
        errors.append("operator 必须为非空字符串")
    reviewer = payload.get("reviewer")

    flags = [str(item) for item in (unresolved_flags or ()) if str(item).strip()]
    if trust_state is not None:
        if isinstance(trust_state, Mapping):
            state_fatal = [
                str(item)
                for item in (trust_state.get("fatal_flags") or [])
                if str(item).strip()
            ]
            eligibility = trust_state.get("adoption_eligibility")
            geometry_gate = trust_state.get("geometry_gate")
        else:
            state_fatal = []
            eligibility = None
            geometry_gate = None
            errors.append("trust_state 必须是 JSON 对象")
    else:
        state_fatal = canonical_fatal_flags(flags)
        if state_fatal:
            eligibility = "reject"
        elif flags:
            eligibility = "limited"
        else:
            eligibility = "formal"
        geometry_gate = payload.get("geometry_gate")

    fatal = canonical_fatal_flags([*state_fatal, *flags])
    if fatal:
        if decision != "rejected":
            errors.append(
                "存在 fatal 项（" + ", ".join(fatal) + "）时只能选择 rejected"
            )
    elif decision in ("accepted_for_engineering", "accepted_with_limitations"):
        if not isinstance(scope, str) or not scope.strip():
            errors.append(f"{decision} 必须填写非空 scope")
    if not fatal and decision == "accepted_for_engineering":
        # Any unresolved flag (fatal excluded, already handled above) blocks formal.
        if flags:
            errors.append(
                "存在未决项（" + ", ".join(flags) + "）时不能选择 accepted_for_engineering"
            )
        if eligibility != "formal":
            errors.append(
                f"adoption_eligibility={eligibility!r} 时不能选择 accepted_for_engineering"
            )
        if not isinstance(reviewer, str) or not reviewer.strip():
            errors.append("accepted_for_engineering 必须填写非空 reviewer")
    if not fatal and decision == "accepted_with_limitations":
        if eligibility in ("reject", "exploratory"):
            errors.append(
                f"adoption_eligibility={eligibility!r} 时不能选择 accepted_with_limitations"
            )
        if geometry_gate == "standalone" and payload.get("standalone_confirmed") is not True:
            errors.append(
                "geometry_gate=standalone 只能产生探索级结论；"
                "需显式确认几何方法/来源/适用范围（--accept-standalone）后才能有限采用"
            )
    return errors


__all__ = [
    "SCHEMA_VERSION",
    "EXECUTION_STATES",
    "NUMERICAL_STATES",
    "MESH_STATES",
    "CONVERGENCE_STATES",
    "ACCEPTANCE_BASIS_STATES",
    "GEOMETRY_GATE_STATES",
    "CONTACT_STATES",
    "MATERIAL_STATES",
    "ADOPTION_ELIGIBILITIES",
    "ENGINEERING_CHECK_STATUSES",
    "FATAL_FLAGS",
    "FLAG_TO_FATAL",
    "READBACK_CLASSIFICATIONS",
    "normalize_readback_classification",
    "canonical_fatal_flags",
    "evaluate_trust_state",
    "infer_acceptance_basis",
    "infer_material_state",
    "infer_contact_state",
    "infer_numerical_state",
    "infer_mesh_state",
    "infer_mesh_state_from_config",
    "infer_convergence_state",
    "infer_geometry_gate",
    "solution_state_flags",
    "build_trust_state",
    "validate_trust_state_payload",
    "validate_adoption",
]
