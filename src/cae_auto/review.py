"""Four-column review summary and adoption records (v1.2.x A3).

This module is offline: it reads files from a run directory and writes
``review_summary.json`` / ``review_summary.md`` and ``adoption.json`` without
starting ANSYS or importing solver/OCP modules.
"""

from __future__ import annotations

import getpass
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

import yaml

from cae_auto.planning.modal_plan import evaluate_modal_coverage, resolve_rv_modal_plan
from cae_auto.verification import compare_initial_and_readback

ADOPTION_DECISIONS = (
    "accepted_for_engineering",
    "accepted_with_limitations",
    "rejected",
)

_QUALITY_REFERENCE = (
    ("min_element_quality", "ElementQuality", "minimum", "min", 0.30),
    ("min_average_element_quality", "ElementQuality", "average", "min", 0.70),
    ("max_skewness", "Skewness", "maximum", "max", 0.85),
    ("max_aspect_ratio", "AspectRatio", "maximum", "max", 5.0),
    ("max_jacobian_ratio", "JacobianRatio", "maximum", "max", 10.0),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _atomic_write_json(path: Path, payload: Any) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _atomic_write_text(path, text)


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _load_case_snapshot(run_dir: Path) -> dict[str, Any]:
    path = run_dir / "input" / "case_snapshot.yaml"
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _structural_reference_gates() -> dict[str, Any]:
    try:
        from cae_auto.meshing.common.defaults import structural_defaults

        return dict(structural_defaults().get("quality_gates") or {})
    except Exception:
        return {
            "min_element_quality": 0.30,
            "min_average_element_quality": 0.70,
            "max_skewness": 0.85,
            "max_aspect_ratio": 5.0,
            "max_jacobian_ratio": 10.0,
            "require_mesh_nonempty": True,
        }


def _quality_checks(
    quality: Mapping[str, Any], gates: Mapping[str, Any]
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for name, metric, field, rule, default_limit in _QUALITY_REFERENCE:
        raw_metric = quality.get(metric)
        value = None
        if isinstance(raw_metric, Mapping):
            value = _as_float(raw_metric.get(field))
        limit = _as_float(gates.get(name))
        if limit is None:
            limit = default_limit
        if value is None:
            checks.append(
                {
                    "name": name,
                    "metric": metric,
                    "field": field,
                    "value": None,
                    "limit": limit,
                    "rule": rule,
                    "passed": None,
                }
            )
            continue
        passed = value >= limit if rule == "min" else value <= limit
        checks.append(
            {
                "name": name,
                "metric": metric,
                "field": field,
                "value": value,
                "limit": limit,
                "rule": rule,
                "passed": bool(passed),
            }
        )
    return checks


def _summarize_mesh_quality(
    run_dir: Path, outcome: Mapping[str, Any], case_snapshot: Mapping[str, Any]
) -> dict[str, Any]:
    extra = _read_json(run_dir / "mesh_extra.json")
    metrics = outcome.get("metrics") if isinstance(outcome.get("metrics"), Mapping) else {}
    mesh_cfg = case_snapshot.get("mesh") if isinstance(case_snapshot.get("mesh"), Mapping) else {}
    reference_gates = _structural_reference_gates()
    gate_mode = (
        str(mesh_cfg.get("gate_mode") or "strict")
        if isinstance(mesh_cfg.get("gate_mode"), str)
        else "strict"
    )
    case_gates = mesh_cfg.get("quality_gates") if isinstance(mesh_cfg.get("quality_gates"), Mapping) else {}
    active_gates = dict(reference_gates)
    active_gates.update(dict(case_gates))
    summary: dict[str, Any] = {
        "status": "not_available",
        "enabled": False,
        "advisory_only": True,
        "gate_mode": gate_mode,
        "case_mesh_decision": mesh_cfg.get("decision"),
        "case_quality_gates": dict(case_gates),
        "mesh_stats": None,
        "quality": None,
        "checks": [],
        "reference_comparison": None,
    }
    if not isinstance(extra, Mapping):
        return summary

    quality = extra.get("quality") if isinstance(extra.get("quality"), Mapping) else {}
    checks_reference = _quality_checks(quality, reference_gates)
    failed_reference = [item["name"] for item in checks_reference if item["passed"] is False]
    reference_comparison = {
        "profile": "structural_defaults",
        "gate_mode_reference": "strict",
        "checks": checks_reference,
        "failed_count": len(failed_reference),
        "failed_names": failed_reference,
    }
    summary.update(
        {
            "mesh_stats": extra.get("mesh_stats"),
            "quality": quality,
            "checks": checks_reference,
            "reference_comparison": reference_comparison,
        }
    )
    gate_result_present = "mesh_quality_gates_passed" in metrics
    gates_enabled = gate_result_present or bool(case_gates)
    if gates_enabled:
        active_checks = _quality_checks(quality, active_gates)
        if gate_result_present:
            passed = bool(metrics.get("mesh_quality_gates_passed"))
        else:
            passed = bool(active_checks) and all(
                item.get("passed") is True for item in active_checks
            )
        summary["status"] = "pass" if passed else "fail"
        summary["enabled"] = True
        summary["advisory_only"] = False
        summary["active_checks"] = active_checks
        summary["checks"] = active_checks
        summary["failed_names"] = [
            item["name"] for item in active_checks if item["passed"] is False
        ]
    else:
        summary["status"] = "not_enabled"
        summary["enabled"] = False
        summary["advisory_only"] = True
        summary["failed_names"] = failed_reference
    return summary


def _modal_coverage_from_snapshot(
    case_snapshot: Mapping[str, Any], outcome: Mapping[str, Any], route: str
) -> dict[str, Any] | None:
    rv = case_snapshot.get("random_vibration")
    if not isinstance(rv, Mapping):
        return None
    psd = rv.get("psd")
    if not isinstance(psd, list) or not psd:
        return None
    points = []
    for item in psd:
        if not isinstance(item, Mapping):
            continue
        frequency = _as_float(item.get("frequency_Hz"))
        if frequency is None:
            continue
        points.append(SimpleNamespace(frequency_Hz=frequency))
    if not points:
        return None
    try:
        rv_spec = SimpleNamespace(
            psd=points,
            coverage_factor=rv.get("coverage_factor", 1.5),
            target_frequency_hz=rv.get("target_frequency_hz"),
            maximum_modes=rv.get("maximum_modes"),
        )
        plan = resolve_rv_modal_plan(rv_spec)
    except ValueError:
        return None
    metrics = outcome.get("metrics") if isinstance(outcome.get("metrics"), Mapping) else {}
    return evaluate_modal_coverage(
        metrics.get("modal_frequencies_hz"),
        required_hz=plan.required_frequency_hz,
        maximum_modes=plan.maximum_modes,
        coverage_factor=plan.coverage_factor,
    )


def _summarize_convergence(convergence_result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "linked": True,
        "run_id": convergence_result.get("run_id"),
        "status": convergence_result.get("status"),
        "completion": convergence_result.get("completion"),
        "converged": convergence_result.get("converged"),
        "decision_mode": convergence_result.get("decision_mode"),
        "sizes_mm": convergence_result.get("sizes_mm"),
        "tolerance": convergence_result.get("tolerance"),
        "completed_levels": convergence_result.get("completed_levels"),
        "finest_pair": convergence_result.get("finest_pair"),
        "finest_pair_max_relative_change": convergence_result.get(
            "finest_pair_max_relative_change"
        ),
        "partial_finest_pair": convergence_result.get("partial_finest_pair"),
        "partial_finest_pair_max_relative_change": convergence_result.get(
            "partial_finest_pair_max_relative_change"
        ),
        "error": convergence_result.get("error"),
    }


def _unresolved_flags(
    *,
    outcome: Mapping[str, Any],
    verification: Mapping[str, Any],
    numerical_checks: Mapping[str, Any],
    mesh_quality: Mapping[str, Any],
) -> list[str]:
    flags: list[str] = []
    status = outcome.get("status")
    if status is not None and status != "succeeded":
        flags.append("solver_execution_failed")
    readback = numerical_checks.get("readback_consistency")
    if isinstance(readback, Mapping) and readback.get("ok") is False:
        flags.append("readback_mismatch")
    linearity = numerical_checks.get("linearity_4x")
    if isinstance(linearity, Mapping) and linearity.get("status") == "review":
        flags.append("linearity_4x_ratio_review")
    coverage = numerical_checks.get("modal_coverage")
    if isinstance(coverage, Mapping) and coverage.get("sufficient") is False:
        flags.append("modal_coverage_insufficient")
    convergence = numerical_checks.get("convergence")
    if isinstance(convergence, Mapping) and convergence.get("linked") is True:
        if convergence.get("status") != "succeeded" or convergence.get("completion") == "partial":
            flags.append("convergence_incomplete")
        elif convergence.get("converged") is False:
            flags.append("convergence_not_converged")
        elif convergence.get("converged") is None:
            flags.append("convergence_unverified")
    if mesh_quality.get("status") == "fail":
        flags.append("mesh_quality_gate_failed")
    # Preserve deterministic ordering while removing possible duplicates.
    return list(dict.fromkeys(flags))


def build_review_summary(
    run_dir: str | Path,
    *,
    convergence_result: Mapping[str, Any] | None = None,
    inventory: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build the four-column offline review summary for one run directory."""

    directory = Path(run_dir).expanduser().resolve()
    outcome_raw = _read_json(directory / "pipeline_result.json")
    outcome: Mapping[str, Any] = outcome_raw if isinstance(outcome_raw, Mapping) else {}
    resolution_raw = _read_json(directory / "pipeline_resolution.json")
    resolution: Mapping[str, Any] = resolution_raw if isinstance(resolution_raw, Mapping) else {}
    raw = _read_json(directory / "results.json")
    raw_map: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    after = _read_json(directory / "results_after_update.json")
    after_map: Mapping[str, Any] = after if isinstance(after, Mapping) else {}
    case_snapshot = _load_case_snapshot(directory)

    route = outcome.get("analysis") or resolution.get("route") or "unknown"
    run_id = outcome.get("run_id") or directory.name
    metrics = outcome.get("metrics") if isinstance(outcome.get("metrics"), Mapping) else {}
    metrics_1x = {
        key: value
        for key, value in metrics.items()
        if not str(key).startswith("scaled_4x_")
    }
    stored_verification = outcome.get("verification")
    if not isinstance(stored_verification, Mapping):
        stored_verification = resolution.get("verification")
    if not isinstance(stored_verification, Mapping):
        stored_verification = {}
    stored_checks = stored_verification.get("numerical_checks")
    if not isinstance(stored_checks, Mapping):
        stored_checks = {}

    solver_execution = {
        "run_id": run_id,
        "route": route,
        "status": outcome.get("status"),
        "transport_ok": outcome.get("transport_ok"),
        "manifest_verified": outcome.get("manifest_verified"),
        "metrics_1x": metrics_1x,
        "all_metrics": dict(metrics),
        "assumptions": list(outcome.get("assumptions") or []),
        "warnings": list(outcome.get("warnings") or []),
        "error": outcome.get("error"),
        "unit_system": resolution.get("unit_system") or {},
        "timing": outcome.get("timing") or resolution.get("timing") or {},
    }

    mesh_quality = _summarize_mesh_quality(directory, outcome, case_snapshot)

    if isinstance(convergence_result, Mapping):
        convergence_summary = _summarize_convergence(convergence_result)
    else:
        local_convergence = _read_json(directory / "convergence_result.json")
        if isinstance(local_convergence, Mapping):
            convergence_summary = _summarize_convergence(local_convergence)
        else:
            convergence_summary = {
                "linked": False,
                "status": "not_linked",
                "converged": None,
            }

    readback_summary = stored_checks.get("readback_consistency")
    if not isinstance(readback_summary, Mapping) and raw_map and after_map:
        try:
            comparison = compare_initial_and_readback(
                raw_map, after_map, route=str(route)
            )
            readback_summary = comparison.to_dict()
        except Exception as exc:  # pragma: no cover - defensive offline summary
            readback_summary = {"ok": None, "error": str(exc), "mismatches": []}
    if not isinstance(readback_summary, Mapping):
        readback_summary = {"ok": None, "status": "not_available", "mismatches": []}

    linearity_summary = stored_checks.get("linearity_4x")
    if not isinstance(linearity_summary, Mapping):
        embedded = readback_summary.get("linearity_4x")
        linearity_summary = embedded if isinstance(embedded, Mapping) else {"applicable": False, "status": "not_applicable"}

    coverage_summary = stored_checks.get("modal_coverage")
    if not isinstance(coverage_summary, Mapping):
        computed = _modal_coverage_from_snapshot(case_snapshot, outcome, str(route))
        if computed is not None:
            coverage_summary = computed
        else:
            coverage_summary = {
                "sufficient": None,
                "severity": "unverified",
                "highest_extracted_hz": None,
                "required_hz": None,
            }

    numerical_checks = {
        "readback_consistency": dict(readback_summary),
        "linearity_4x": dict(linearity_summary),
        "modal_coverage": dict(coverage_summary),
        "convergence": convergence_summary,
    }

    adoption_raw = _read_json(directory / "adoption.json")
    adoption = dict(adoption_raw) if isinstance(adoption_raw, Mapping) else {
        "decision": None,
        "status": "not_recorded",
    }
    if "decision" in adoption and "status" not in adoption:
        adoption["status"] = "recorded"

    # Best-effort convergence link recorded by record-adoption when not passed in.
    if not convergence_summary.get("linked"):
        linked_ref = adoption.get("linked_convergence")
        if isinstance(linked_ref, str) and linked_ref.strip():
            resolved = _find_linked_convergence(directory, linked_ref)
            if resolved is not None:
                convergence_summary = _summarize_convergence(resolved)
                numerical_checks["convergence"] = convergence_summary

    unresolved = _unresolved_flags(
        outcome=outcome,
        verification=stored_verification,
        numerical_checks=numerical_checks,
        mesh_quality=mesh_quality,
    )
    adoption["unresolved_flags"] = unresolved

    summary = {
        "schema_version": "1.0",
        "generated_at": _utc_now(),
        "run_id": run_id,
        "route": route,
        "unresolved_flags": unresolved,
        "solver_execution": solver_execution,
        "mesh_quality": mesh_quality,
        "numerical_checks": numerical_checks,
        "adoption": adoption,
    }
    if isinstance(inventory, Mapping):
        summary["inventory_summary"] = {
            "body_count": inventory.get("body_count"),
            "face_count": inventory.get("face_count"),
            "model_sha256": inventory.get("model_sha256"),
        }
    return summary


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.6g}"
    if isinstance(value, (list, tuple)):
        return ", ".join(_fmt(item) for item in value)
    if isinstance(value, Mapping):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def render_review_markdown(summary: Mapping[str, Any]) -> str:
    lines: list[str] = [
        f"# Review Summary — {summary.get('run_id')}",
        "",
        f"- route: `{summary.get('route')}`",
        f"- generated_at: `{summary.get('generated_at')}`",
        f"- unresolved_flags: {_fmt(summary.get('unresolved_flags'))}",
        "",
        "## 1. solver_execution",
        "",
    ]
    execution = summary.get("solver_execution") or {}
    lines.extend(
        [
            f"- status: `{_fmt(execution.get('status'))}`",
            f"- transport_ok: `{_fmt(execution.get('transport_ok'))}`",
            f"- manifest_verified: `{_fmt(execution.get('manifest_verified'))}`",
            f"- error: {_fmt(execution.get('error'))}",
            "",
            "### metrics_1x（4× 缩放值不混入本表）",
            "",
            "| Metric | Value |",
            "| --- | --- |",
        ]
    )
    metrics = execution.get("metrics_1x") or {}
    if metrics:
        for key in sorted(metrics):
            lines.append(f"| `{key}` | {_fmt(metrics[key])} |")
    else:
        lines.append("| - | - |")
    assumptions = execution.get("assumptions") or []
    warnings = execution.get("warnings") or []
    if assumptions:
        lines.extend(["", "### assumptions", ""])
        lines.extend(f"- {item}" for item in assumptions)
    if warnings:
        lines.extend(["", "### warnings", ""])
        lines.extend(f"- {item}" for item in warnings)

    mesh = summary.get("mesh_quality") or {}
    lines.extend(
        [
            "",
            "## 2. mesh_quality",
            "",
            f"- status: `{_fmt(mesh.get('status'))}`",
            f"- enabled: `{_fmt(mesh.get('enabled'))}`",
            f"- advisory_only: `{_fmt(mesh.get('advisory_only'))}`",
            f"- gate_mode: `{_fmt(mesh.get('gate_mode'))}`",
            f"- mesh_stats: {_fmt(mesh.get('mesh_stats'))}",
            f"- failed_names: {_fmt(mesh.get('failed_names'))}",
        ]
    )
    checks = mesh.get("checks") or []
    if checks:
        lines.extend(
            [
                "",
                "| Check | Value | Rule | Limit | Passed |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for item in checks:
            lines.append(
                f"| `{item.get('name')}` | {_fmt(item.get('value'))} | "
                f"{_fmt(item.get('rule'))} | {_fmt(item.get('limit'))} | "
                f"{_fmt(item.get('passed'))} |"
            )
    else:
        lines.extend(["", "无网格质量数据（not_available）。"])

    numerical = summary.get("numerical_checks") or {}
    lines.extend(["", "## 3. numerical_checks", "", "### readback_consistency", ""])
    readback = numerical.get("readback_consistency") or {}
    lines.extend(
        [
            f"- ok: `{_fmt(readback.get('ok'))}`",
            f"- compared_count: `{_fmt(readback.get('compared_count'))}`",
            f"- allowed_readback_mismatch: `{_fmt(readback.get('allowed_readback_mismatch'))}`",
        ]
    )
    mismatches = readback.get("mismatches") or []
    if mismatches:
        lines.extend(["", "| Metric | Initial | Readback | Rel Diff |", "| --- | --- | --- | --- |"])
        for item in mismatches:
            lines.append(
                f"| `{item.get('metric')}` | {_fmt(item.get('initial_raw'))} | "
                f"{_fmt(item.get('readback_raw'))} | {_fmt(item.get('rel_diff'))} |"
            )
    linearity = numerical.get("linearity_4x") or {}
    lines.extend(
        [
            "",
            "### linearity_4x",
            "",
            f"- status: `{_fmt(linearity.get('status'))}`",
            f"- baseline_group: `{_fmt(linearity.get('baseline_group'))}`",
            f"- scaled_group: `{_fmt(linearity.get('scaled_group'))}`",
            f"- baseline: {_fmt(linearity.get('baseline'))}",
            f"- scaled: {_fmt(linearity.get('scaled'))}",
            f"- expected_amplitude_ratio: `{_fmt(linearity.get('expected_amplitude_ratio'))}`",
            f"- observed_ratios: {_fmt(linearity.get('observed_ratios'))}",
            "",
            "### modal_coverage",
            "",
            f"- sufficient: `{_fmt((numerical.get('modal_coverage') or {}).get('sufficient'))}`",
            f"- severity: `{_fmt((numerical.get('modal_coverage') or {}).get('severity'))}`",
            f"- highest_extracted_hz: `{_fmt((numerical.get('modal_coverage') or {}).get('highest_extracted_hz'))}`",
            f"- required_hz: `{_fmt((numerical.get('modal_coverage') or {}).get('required_hz'))}`",
            "",
            "### convergence",
            "",
        ]
    )
    convergence = numerical.get("convergence") or {}
    lines.extend(
        [
            f"- linked: `{_fmt(convergence.get('linked'))}`",
            f"- status: `{_fmt(convergence.get('status'))}`",
            f"- converged: `{_fmt(convergence.get('converged'))}`",
            f"- finest_pair: `{_fmt(convergence.get('finest_pair'))}`",
            f"- finest_pair_max_relative_change: `{_fmt(convergence.get('finest_pair_max_relative_change'))}`",
            f"- sizes_mm: `{_fmt(convergence.get('sizes_mm'))}`",
            "",
            "## 4. adoption",
            "",
        ]
    )
    adoption = summary.get("adoption") or {}
    lines.extend(
        [
            f"- decision: `{_fmt(adoption.get('decision'))}`",
            f"- status: `{_fmt(adoption.get('status'))}`",
            f"- reason: {_fmt(adoption.get('reason'))}",
            f"- scope: {_fmt(adoption.get('scope'))}",
            f"- operator: {_fmt(adoption.get('operator'))}",
            f"- reviewer: {_fmt(adoption.get('reviewer'))}",
            f"- linked_convergence: {_fmt(adoption.get('linked_convergence'))}",
            f"- unresolved_flags: {_fmt(adoption.get('unresolved_flags'))}",
            "",
        ]
    )
    return "\n".join(lines)


def write_review_summary(
    run_dir: str | Path,
    *,
    convergence_result: Mapping[str, Any] | None = None,
    inventory: Mapping[str, Any] | None = None,
) -> tuple[Path, Path]:
    """Write review_summary.json and review_summary.md; return both paths."""

    directory = Path(run_dir).expanduser().resolve()
    summary = build_review_summary(
        directory, convergence_result=convergence_result, inventory=inventory
    )
    json_path = directory / "review_summary.json"
    md_path = directory / "review_summary.md"
    _atomic_write_json(json_path, summary)
    _atomic_write_text(md_path, render_review_markdown(summary))
    return json_path, md_path


def validate_adoption(
    payload: Mapping[str, Any], *, unresolved_flags: Sequence[str] = ()
) -> list[str]:
    """Return validation errors for an adoption payload (empty means valid)."""

    errors: list[str] = []
    if not isinstance(payload, Mapping):
        return ["adoption payload 必须是 JSON 对象"]
    decision = payload.get("decision")
    if decision not in ADOPTION_DECISIONS:
        errors.append(
            f"decision 必须是 {', '.join(ADOPTION_DECISIONS)} 之一，收到 {decision!r}"
        )
    reason = payload.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        errors.append("reason 必须为非空字符串")
    scope = payload.get("scope")
    operator = payload.get("operator")
    if not isinstance(operator, str) or not operator.strip():
        errors.append("operator 必须为非空字符串")
    flags = [str(item) for item in (unresolved_flags or ()) if str(item).strip()]
    if flags:
        if decision == "accepted_for_engineering":
            errors.append(
                "存在未决项（" + ", ".join(flags) + "）时不能选择 accepted_for_engineering"
            )
        if not isinstance(scope, str) or not scope.strip():
            errors.append("存在未决项时 scope 必须为非空字符串，说明接受范围/限制")
    elif decision == "accepted_with_limitations":
        if not isinstance(scope, str) or not scope.strip():
            errors.append("accepted_with_limitations 必须填写 scope")
    return errors


def _find_linked_convergence(
    run_dir: Path, ref: str
) -> Mapping[str, Any] | None:
    candidate = Path(ref).expanduser()
    candidates: list[Path] = []
    if candidate.is_absolute() or candidate.exists():
        candidates.append(candidate)
    # Sibling run convention: <study>/runs/<case>/<run_id>/<ref> or sibling dir.
    candidates.extend(
        [
            run_dir.parent / ref,
            run_dir.parent / ref / "convergence_result.json",
            run_dir / ref,
            run_dir.parent.parent / ref / "convergence_result.json",
            run_dir.parent / f"{ref}.json",
        ]
    )
    for item in candidates:
        try:
            if item.is_file():
                loaded = _read_json(item)
                if isinstance(loaded, Mapping):
                    return loaded
            elif item.is_dir():
                loaded = _read_json(item / "convergence_result.json")
                if isinstance(loaded, Mapping):
                    return loaded
        except OSError:
            continue
    return None


def _study_dir_for_run(run_dir: Path) -> Path | None:
    for parent in [run_dir, *run_dir.parents]:
        if (parent / "study.json").is_file():
            return parent
    return None


def record_adoption(
    run_dir: str | Path,
    *,
    decision: str,
    reason: str,
    scope: str | None = None,
    operator: str | None = None,
    run_id: str | None = None,
    linked_convergence: str | None = None,
    reviewer: str | None = None,
) -> dict[str, Any]:
    """Validate and persist adoption.json; rebuild the review summary afterwards."""

    directory = Path(run_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"run_dir 不存在: {directory}")
    convergence_result: Mapping[str, Any] | None = None
    linked_ref: str | None = None
    if linked_convergence is not None and str(linked_convergence).strip():
        linked_ref = str(linked_convergence).strip()
        convergence_result = _find_linked_convergence(directory, linked_ref)
        if convergence_result is None:
            raise FileNotFoundError(
                f"找不到 linked convergence 结果: {linked_ref!r}（run_dir={directory}）"
            )
    resolved_operator = operator if operator is not None else (
        os.environ.get("USERNAME") or os.environ.get("USER") or getpass.getuser()
    )
    outcome = _read_json(directory / "pipeline_result.json")
    outcome_map = outcome if isinstance(outcome, Mapping) else {}
    resolved_run_id = run_id or outcome_map.get("run_id") or directory.name

    summary = build_review_summary(
        directory, convergence_result=convergence_result
    )
    unresolved = list(summary.get("unresolved_flags") or [])
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "run_dir": str(directory),
        "run_id": str(resolved_run_id),
        "decision": decision,
        "reason": reason,
        "scope": scope,
        "operator": resolved_operator,
        "reviewer": reviewer,
        "linked_convergence": linked_ref,
        "unresolved_flags": unresolved,
        "recorded_at": _utc_now(),
    }
    errors = validate_adoption(payload, unresolved_flags=unresolved)
    if errors:
        raise ValueError("adoption 校验失败: " + "; ".join(errors))

    adoption_path = directory / "adoption.json"
    _atomic_write_json(adoption_path, payload)
    json_path, md_path = write_review_summary(
        directory, convergence_result=convergence_result
    )

    study_dir = _study_dir_for_run(directory)
    if study_dir is not None:
        try:
            from cae_auto.study import load_study, save_study

            data = load_study(study_dir)
            index = data.get("adoptions")
            if not isinstance(index, list):
                index = []
            entry = {
                "run_id": payload["run_id"],
                "run_dir": payload["run_dir"],
                "decision": payload["decision"],
                "recorded_at": payload["recorded_at"],
                "linked_convergence": payload["linked_convergence"],
            }
            index = [
                item
                for item in index
                if not (
                    isinstance(item, Mapping)
                    and item.get("run_id") == entry["run_id"]
                    and item.get("run_dir") == entry["run_dir"]
                )
            ]
            index.append(entry)
            data["adoptions"] = index
            save_study(study_dir, data)
        except Exception:
            # Study index is a convenience; the authoritative record is adoption.json.
            pass
    return {
        "status": "recorded",
        "adoption": payload,
        "adoption_path": str(adoption_path),
        "review_summary_json": str(json_path),
        "review_summary_md": str(md_path),
    }
