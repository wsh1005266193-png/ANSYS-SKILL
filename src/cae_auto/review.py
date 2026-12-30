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

from cae_auto._utils import fsync_directory as _fsync_directory
from cae_auto.engineering_checks import evaluate_engineering_checks
from cae_auto.mesh_fingerprint import mesh_settings_fingerprint
from cae_auto.planning.modal_plan import evaluate_modal_coverage, resolve_rv_modal_plan
from cae_auto.trust_state import (
    build_trust_state,
    normalize_readback_classification,
    solution_state_flags,
    validate_adoption as _validate_adoption_impl,
)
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


_MAX_JSON_BYTES = 64 * 1024 * 1024


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        if path.stat().st_size > _MAX_JSON_BYTES:
            # P2-16: refuse oversized evidence files instead of loading them
            # into memory; callers treat the result as missing/corrupt.
            return None
    except OSError:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _read_pipeline_outcome(directory: Path) -> tuple[dict[str, Any], str | None]:
    """Read pipeline_result.json strictly and classify missing/corrupt evidence."""
    path = directory / "pipeline_result.json"
    if not path.is_file():
        return {}, "pipeline_result_missing"
    raw = _read_json(path)
    if not isinstance(raw, Mapping):
        return {}, "pipeline_result_invalid"
    result = dict(raw)
    status = result.get("status")
    if not isinstance(status, str) or not status.strip():
        return result, "solver_status_unknown"
    return result, None


def _stage_temp_file(path: Path, data: bytes) -> Path:
    if not path.parent.is_dir():
        raise FileNotFoundError(f"目标目录不存在（拒绝创建）: {path.parent}")
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            # mkstemp defaults to 0600; artifacts should use regular file perms.
            os.chmod(temp_path, 0o644)
        except OSError:
            pass
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


def _atomic_write_text(path: Path, text: str) -> None:
    temp_path = _stage_temp_file(path, text.encode("utf-8"))
    try:
        os.replace(temp_path, path)
        _fsync_directory(path.parent)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    temp_path = _stage_temp_file(path, data)
    try:
        os.replace(temp_path, path)
        _fsync_directory(path.parent)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _write_files_transactionally(entries: Sequence[tuple[Path, str]]) -> None:
    """Write multiple files with all-or-nothing replace semantics (P2-18).

    Every temp file is fsynced before any target is replaced.  If a later
    replace fails, already-replaced targets are restored to their previous
    bytes (or removed when they did not exist) and remaining temps are cleaned.
    """
    staged: list[tuple[Path, Path]] = []
    replaced: list[tuple[Path, bytes | None]] = []
    try:
        for path, text in entries:
            staged.append((_stage_temp_file(path, text.encode("utf-8")), path))
        try:
            for temp_path, path in staged:
                previous = path.read_bytes() if path.is_file() else None
                os.replace(temp_path, path)
                replaced.append((path, previous))
        except BaseException:
            for path, previous in reversed(replaced):
                try:
                    if previous is None:
                        path.unlink(missing_ok=True)
                    else:
                        _atomic_write_bytes(path, previous)
                except OSError:
                    pass
            raise
        for directory in {path.parent for _, path in staged}:
            _fsync_directory(directory)
    finally:
        for temp_path, _ in staged:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass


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


def _reference_gates_for_profile(profile: str) -> tuple[dict[str, Any], str]:
    """P2-19: pick the reference gate defaults for the actual mesh profile."""
    if profile == "thermal_solid":
        try:
            from cae_auto.meshing.common.defaults import thermal_solid_defaults

            gates = dict(thermal_solid_defaults().get("quality_gates") or {})
            if gates:
                return gates, "thermal_solid_defaults"
        except Exception:
            pass
    return _structural_reference_gates(), "structural_defaults"


def _normalized_quality_metrics(quality: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    normalized: dict[str, dict[str, float]] = {}
    for metric in ("ElementQuality", "Skewness", "AspectRatio", "JacobianRatio"):
        record = quality.get(metric)
        if not isinstance(record, Mapping):
            continue
        fields: dict[str, float] = {}
        for field in ("minimum", "average", "maximum"):
            value = _as_float(record.get(field))
            if value is not None:
                fields[field] = value
        normalized[metric] = fields
    return normalized


def _balanced_quality_checks(
    extra: Mapping[str, Any],
    quality: Mapping[str, Any],
    gates: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Evaluate balanced-mode gates with the same engine as pipeline mesh gates.

    P2-19: balanced mode replaces the worst-element checks with native error=0
    + native warning fraction + custom-threshold exceedance.  Missing native
    stats fail closed exactly like the pipeline.
    """
    try:
        from cae_auto.meshing.common.quality import evaluate_quality_gates
    except Exception as exc:  # pragma: no cover - defensive offline summary
        return [
            {
                "name": "balanced_gate_engine_unavailable",
                "metric": "quality_gates",
                "field": "",
                "value": None,
                "limit": None,
                "rule": "balanced",
                "passed": False,
                "detail": f"{type(exc).__name__}: {exc}",
            }
        ]
    mesh_stats = extra.get("mesh_stats")
    if not isinstance(mesh_stats, Mapping):
        mesh_stats = {}
    try:
        result = evaluate_quality_gates(
            gates,
            _normalized_quality_metrics(quality),
            mesh_stats,
            native_stats=extra.get("ansys_quality_stats"),
            custom_exceedance=extra.get("custom_exceedance"),
            gate_mode="balanced",
        )
    except Exception as exc:
        return [
            {
                "name": "balanced_gate_evaluation",
                "metric": "quality_gates",
                "field": "",
                "value": None,
                "limit": None,
                "rule": "balanced",
                "passed": False,
                "detail": f"{type(exc).__name__}: {exc}",
            }
        ]
    checks: list[dict[str, Any]] = []
    for item in result.get("checks") or []:
        if not isinstance(item, Mapping):
            checks.append(
                {
                    "name": "invalid_check",
                    "metric": "quality_gates",
                    "field": "",
                    "value": None,
                    "limit": None,
                    "rule": "balanced",
                    "passed": None,
                }
            )
            continue
        passed = item.get("passed")
        checks.append(
            {
                "name": item.get("name"),
                "metric": "quality_gates",
                "field": item.get("name"),
                "value": item.get("actual"),
                "limit": item.get("threshold"),
                "rule": item.get("comparator"),
                "passed": passed if isinstance(passed, bool) else None,
                "detail": item.get("detail", ""),
            }
        )
    return checks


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
    raw_profile = mesh_cfg.get("quality_profile")
    profile = (
        raw_profile
        if isinstance(raw_profile, str) and raw_profile in ("structural", "thermal_solid")
        else "structural"
    )
    reference_gates, reference_profile_label = _reference_gates_for_profile(profile)
    raw_gate_mode = mesh_cfg.get("gate_mode")
    gate_mode = (
        raw_gate_mode
        if isinstance(raw_gate_mode, str) and raw_gate_mode in ("strict", "balanced")
        else "strict"
    )
    case_gates = mesh_cfg.get("quality_gates") if isinstance(mesh_cfg.get("quality_gates"), Mapping) else {}
    raw_decision = mesh_cfg.get("decision")
    mesh_decision = raw_decision if isinstance(raw_decision, str) and raw_decision else "default"
    quality_policy = mesh_cfg.get("quality_policy")
    if quality_policy != "disabled":
        quality_policy = None
    active_gates = dict(reference_gates)
    active_gates.update(dict(case_gates))
    summary: dict[str, Any] = {
        "status": "unverified",
        "enabled": False,
        "advisory_only": True,
        "gate_mode": gate_mode,
        "quality_profile": profile,
        "quality_policy": quality_policy,
        "mesh_decision": mesh_decision,
        "case_mesh_decision": mesh_cfg.get("decision"),
        "case_quality_gates": dict(case_gates),
        "mesh_stats": None,
        "quality": None,
        "checks": [],
        "reference_comparison": None,
    }
    extra_map = extra if isinstance(extra, Mapping) else {}
    quality = extra_map.get("quality") if isinstance(extra_map.get("quality"), Mapping) else {}
    if isinstance(extra, Mapping):
        checks_reference = _quality_checks(quality, reference_gates)
        failed_reference = [item["name"] for item in checks_reference if item["passed"] is False]
        reference_comparison = {
            "profile": reference_profile_label,
            "gate_mode_reference": "strict",
            "gate_mode_active": gate_mode,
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
    gates_declared = bool(case_gates)
    if mesh_decision != "explicit":
        # default/convergence review: quality evidence (if any) is advisory only.
        summary["status"] = "unverified"
        summary["enabled"] = False
        summary["advisory_only"] = True
        summary["failed_names"] = (
            [item["name"] for item in summary.get("checks", []) if item.get("passed") is False]
            if isinstance(extra, Mapping)
            else []
        )
        return summary
    if quality_policy == "disabled":
        summary["status"] = "not_enabled"
        summary["enabled"] = False
        summary["advisory_only"] = True
        summary["quality_policy_disabled"] = True
        summary["failed_names"] = (
            [item["name"] for item in summary.get("checks", []) if item.get("passed") is False]
            if isinstance(extra, Mapping)
            else []
        )
        return summary
    if gates_declared or gate_result_present:
        if gate_mode == "balanced":
            active_checks = _balanced_quality_checks(extra_map, quality, active_gates)
        else:
            active_checks = _quality_checks(quality, active_gates)
        if gate_result_present:
            # A stored boolean is not enough evidence by itself: require an
            # actual bool True plus quality data and every active gate True.
            # Strings such as "false" must never be coerced by bool().
            passed = (
                metrics.get("mesh_quality_gates_passed") is True
                and bool(quality)
                and bool(active_checks)
                and all(item.get("passed") is True for item in active_checks)
            )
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
            item["name"] for item in active_checks if item.get("passed") is not True
        ]
        return summary
    # explicit without quality_gates: never pretend pass.
    summary["status"] = "not_enabled"
    summary["enabled"] = False
    summary["advisory_only"] = True
    summary["failed_names"] = (
        [item["name"] for item in summary.get("checks", []) if item.get("passed") is False]
        if isinstance(extra, Mapping)
        else []
    )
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
    # P2-15: snapshot values are untrusted input; explicit null / non-numeric
    # coverage_factor, target or modes must yield unverified (None), never a
    # raw TypeError from float(None)/int("bad").
    raw_coverage_factor = rv.get("coverage_factor", 1.5)
    try:
        coverage_factor = float(raw_coverage_factor)
    except (TypeError, ValueError):
        return None
    if (
        not math.isfinite(coverage_factor)
        or coverage_factor <= 1.0
        or coverage_factor > 5.0
    ):
        return None
    try:
        rv_spec = SimpleNamespace(
            psd=points,
            coverage_factor=coverage_factor,
            target_frequency_hz=rv.get("target_frequency_hz"),
            maximum_modes=rv.get("maximum_modes"),
        )
        plan = resolve_rv_modal_plan(rv_spec)
    except (TypeError, ValueError, OverflowError):
        return None
    metrics = outcome.get("metrics") if isinstance(outcome.get("metrics"), Mapping) else {}
    return evaluate_modal_coverage(
        metrics.get("modal_frequencies_hz"),
        required_hz=plan.required_frequency_hz,
        maximum_modes=plan.maximum_modes,
        coverage_factor=plan.coverage_factor,
    )


def _normalize_readback_status(summary: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize readback evidence to the v1 classification contract.

    Legacy stored statuses (compared / readback_only / not_available) are mapped
    to complete_verified / partial_unverified / unavailable / mismatch.
    """
    normalized = dict(summary)
    mismatches = normalized.get("mismatches")
    has_mismatches = isinstance(mismatches, list) and bool(mismatches)
    raw_status = normalized.get("classification") or normalized.get("status")
    if isinstance(raw_status, str) and raw_status.strip():
        classification = normalize_readback_classification(
            raw_status, has_mismatches=has_mismatches
        )
    else:
        ok = normalized.get("ok")
        compared = normalized.get("compared_count")
        readback_only = normalized.get("readback_only_count")
        compared_count = compared if isinstance(compared, int) and not isinstance(compared, bool) else 0
        readback_only_count = (
            readback_only if isinstance(readback_only, int) and not isinstance(readback_only, bool) else 0
        )
        unverified = normalized.get("unverified")
        has_unverified = isinstance(unverified, list) and bool(unverified)
        if has_mismatches:
            classification = "mismatch"
        elif compared_count == 0 and readback_only_count == 0:
            classification = "unavailable"
        elif (
            ok is True
            and compared_count > 0
            and not has_unverified
            and readback_only_count == 0
        ):
            classification = "complete_verified"
        else:
            classification = "partial_unverified"
    normalized["status"] = classification
    normalized["classification"] = classification
    normalized["complete_verified"] = classification == "complete_verified"
    return normalized


def _readback_allowed_mismatch(
    readback: Mapping[str, Any], outcome: Mapping[str, Any]
) -> bool:
    """P2-17: materialize allowed_readback_mismatch in the review contract.

    Prefer the stored verification flag (set by pipeline when
    --allow-readback-mismatch was used); fall back to the outcome warnings /
    assumptions for older or partial records that only kept the text notes.
    """
    if readback.get("allowed_readback_mismatch") is True:
        return True
    for key in ("warnings", "assumptions"):
        values = outcome.get(key)
        if not isinstance(values, (list, tuple)):
            continue
        for item in values:
            text = str(item)
            if (
                "readback_consistency_mismatch_allowed" in text
                or "readback_consistency_unverified_allowed" in text
                or "--allow-readback-mismatch" in text
            ):
                return True
    return False


def _normalized_sha256(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    return None


def _read_mapping_file(path: Path) -> Mapping[str, Any]:
    loaded = _read_json(path)
    return loaded if isinstance(loaded, Mapping) else {}


def _model_sha256_for_run(run_dir: Path) -> str | None:
    outcome = _read_mapping_file(run_dir / "pipeline_result.json")
    input_hashes = outcome.get("input_hashes")
    if isinstance(input_hashes, Mapping):
        digest = _normalized_sha256(input_hashes.get("model_sha256"))
        if digest:
            return digest
    manifest = _read_mapping_file(run_dir / "run_manifest.json")
    inputs = manifest.get("inputs")
    if isinstance(inputs, list):
        for item in inputs:
            if not isinstance(item, Mapping):
                continue
            role = str(item.get("role", "")).lower()
            if role in ("model", "geometry"):
                digest = _normalized_sha256(item.get("sha256"))
                if digest:
                    return digest
    inventory = _read_mapping_file(run_dir / "input" / "inventory_snapshot.json")
    digest = _normalized_sha256(inventory.get("model_sha256"))
    return digest


def _run_input_hash(
    run_dir: Path,
    outcome: Mapping[str, Any],
    *,
    keys: Sequence[str],
    roles: Sequence[str],
) -> str | None:
    input_hashes = outcome.get("input_hashes")
    if isinstance(input_hashes, Mapping):
        for key in keys:
            digest = _normalized_sha256(input_hashes.get(key))
            if digest:
                return digest
    manifest = _read_mapping_file(run_dir / "run_manifest.json")
    inputs = manifest.get("inputs")
    if isinstance(inputs, list):
        for item in inputs:
            if not isinstance(item, Mapping):
                continue
            role = str(item.get("role", "")).lower()
            if role in roles:
                digest = _normalized_sha256(item.get("sha256"))
                if digest:
                    return digest
    return None


def _load_study_for_run(run_dir: Path) -> tuple[Path | None, Mapping[str, Any]]:
    for parent in [run_dir, *run_dir.parents]:
        study_file = parent / "study.json"
        if study_file.is_file():
            data = _read_mapping_file(study_file)
            if data:
                return parent, data
    return None, {}


def _convergence_linkage_issues(
    run_dir: Path, convergence_result: Mapping[str, Any]
) -> list[str]:
    """Validate that a convergence result belongs to the current run evidence.

    Checks case_id, run_id relation and model_sha256 against pipeline_result /
    manifest / study evidence available for ``run_dir``. Any missing or
    mismatching evidence reports an issue (fail-closed), except a self-contained
    local convergence_result.json in its own convergence directory.
    """
    directory = run_dir.expanduser().resolve()
    issues: list[str] = []
    outcome = _read_mapping_file(directory / "pipeline_result.json")
    manifest = _read_mapping_file(directory / "run_manifest.json")
    snapshot = _load_case_snapshot(directory)
    _, study_data = _load_study_for_run(directory)

    conv_run_id_raw = convergence_result.get("run_id")
    conv_run_id = (
        conv_run_id_raw.strip()
        if isinstance(conv_run_id_raw, str) and conv_run_id_raw.strip()
        else None
    )
    if conv_run_id is None:
        issues.append("run_id_missing")

    # Self-owned local result in a convergence directory (no per-run solver
    # evidence to compare against) is not a cross-run link; accept only when
    # its run_id matches the directory name and its recorded run_dir is local.
    has_current_evidence = bool(outcome or manifest or snapshot)
    result_run_dir_raw = convergence_result.get("run_dir")
    result_run_dir: Path | None = None
    if isinstance(result_run_dir_raw, str) and result_run_dir_raw.strip():
        try:
            result_run_dir = Path(result_run_dir_raw).expanduser().resolve()
        except OSError:
            result_run_dir = None
    if (
        not has_current_evidence
        and conv_run_id is not None
        and conv_run_id == directory.name
        and (result_run_dir is None or result_run_dir == directory)
    ):
        return []

    case_candidates: list[str] = []
    for source in (outcome, manifest, snapshot):
        value = source.get("case_id")
        if isinstance(value, str) and value.strip():
            case_candidates.append(value.strip())
    expected_case_id = case_candidates[0] if case_candidates else None
    actual_case_id_raw = convergence_result.get("case_id")
    actual_case_id = (
        actual_case_id_raw.strip()
        if isinstance(actual_case_id_raw, str) and actual_case_id_raw.strip()
        else None
    )
    if actual_case_id is None:
        issues.append("case_id_missing")
    elif expected_case_id is None:
        issues.append("case_id_unverified")
    elif actual_case_id != expected_case_id:
        issues.append(f"case_id_mismatch:{expected_case_id}!={actual_case_id}")

    current_run_ids: set[str] = {directory.name}
    for source in (outcome, manifest):
        value = source.get("run_id")
        if isinstance(value, str) and value.strip():
            current_run_ids.add(value.strip())

    linked_run_ids: set[str] = set()
    linked_run_dirs: list[Path] = []
    runs = convergence_result.get("runs")
    if isinstance(runs, list):
        for entry in runs:
            if not isinstance(entry, Mapping):
                continue
            raw_id = entry.get("run_id")
            if isinstance(raw_id, str) and raw_id.strip():
                linked_run_ids.add(raw_id.strip())
            raw_dir = entry.get("run_dir")
            if isinstance(raw_dir, str) and raw_dir.strip():
                try:
                    linked_run_dirs.append(Path(raw_dir).expanduser().resolve())
                except OSError:
                    continue

    study_convergence_ids: set[str] = set()
    study_runs = study_data.get("runs")
    if isinstance(study_runs, list):
        for entry in study_runs:
            if not isinstance(entry, Mapping):
                continue
            entry_conv_id = entry.get("convergence_run_id")
            if isinstance(entry_conv_id, str):
                study_convergence_ids.add(entry_conv_id)

    run_related = False
    if conv_run_id is not None:
        if conv_run_id in current_run_ids or current_run_ids & linked_run_ids:
            run_related = True
        elif any(
            current_id == f"{conv_run_id}_L{index}"
            for index in range(1, 10)
            for current_id in current_run_ids
        ):
            run_related = True
        elif conv_run_id in study_convergence_ids and any(
            isinstance(entry, Mapping)
            and entry.get("run_id") in current_run_ids
            and entry.get("convergence_run_id") == conv_run_id
            for entry in (study_runs if isinstance(study_runs, list) else [])
        ):
            # level run registered in study.json with this convergence run id
            run_related = True
        if directory in linked_run_dirs:
            run_related = True
        if not run_related:
            issues.append(f"run_id_mismatch:{conv_run_id}")

    expected_model = _model_sha256_for_run(directory)
    if expected_model is None:
        study_model = study_data.get("model")
        if isinstance(study_model, Mapping):
            final = study_model.get("final")
            if isinstance(final, Mapping):
                expected_model = _normalized_sha256(final.get("sha256"))
    if expected_model is None:
        for entry in study_runs if isinstance(study_runs, list) else []:
            if (
                isinstance(entry, Mapping)
                and entry.get("run_id") in current_run_ids
            ):
                candidate = _normalized_sha256(entry.get("model_sha256"))
                if candidate:
                    expected_model = candidate
                    break

    candidate_models: set[str] = set()
    direct_model = _normalized_sha256(convergence_result.get("model_sha256"))
    if direct_model:
        candidate_models.add(direct_model)
    for linked_run_dir in linked_run_dirs:
        digest = _model_sha256_for_run(linked_run_dir)
        if digest:
            candidate_models.add(digest)
    if isinstance(study_data.get("convergence_studies"), list):
        for entry in study_data["convergence_studies"]:
            if (
                isinstance(entry, Mapping)
                and conv_run_id is not None
                and entry.get("run_id") == conv_run_id
            ):
                digest = _normalized_sha256(entry.get("model_sha256"))
                if digest:
                    candidate_models.add(digest)
    if isinstance(study_runs, list):
        for entry in study_runs:
            if (
                isinstance(entry, Mapping)
                and entry.get("convergence_run_id") == conv_run_id
            ):
                digest = _normalized_sha256(entry.get("model_sha256"))
                if digest:
                    candidate_models.add(digest)

    if expected_model is None:
        issues.append("model_sha256_unverified")
    elif not candidate_models:
        issues.append("model_sha256_missing")
    elif any(digest != expected_model for digest in candidate_models):
        issues.append("model_sha256_mismatch")
    for label, keys, roles in (
        ("case_sha256", ("case_sha256",), ("case", "case_yaml")),
        ("inventory_sha256", ("inventory_sha256",), ("inventory",)),
    ):
        conv_value = _normalized_sha256(convergence_result.get(label))
        run_value = _run_input_hash(directory, outcome, keys=keys, roles=roles)
        if conv_value is None:
            issues.append(f"{label}_missing")
        elif run_value is None:
            issues.append(f"{label}_unverified")
        elif conv_value != run_value:
            issues.append(f"{label}_mismatch")
    mesh_fps = convergence_result.get("mesh_fingerprints")
    if isinstance(mesh_fps, Mapping) and mesh_fps:
        final_mesh = snapshot.get("mesh") if isinstance(snapshot, Mapping) else None
        final_fp = mesh_settings_fingerprint(final_mesh if isinstance(final_mesh, Mapping) else None)
        expected_fp: str | None = None
        for run_id in current_run_ids:
            candidate = mesh_fps.get(run_id)
            if isinstance(candidate, str) and candidate:
                expected_fp = candidate
                break
        if expected_fp is None:
            sizes = convergence_result.get("sizes_mm") or []
            runs = convergence_result.get("runs") or []
            raw_size = (
                final_mesh.get("global_size_mm")
                if isinstance(final_mesh, Mapping)
                else None
            )
            if isinstance(raw_size, (int, float)) and not isinstance(raw_size, bool):
                for idx, size in enumerate(sizes):
                    if (
                        isinstance(size, (int, float))
                        and not isinstance(size, bool)
                        and abs(float(raw_size) - float(size)) <= 1e-9
                    ):
                        if idx < len(runs) and isinstance(runs[idx], Mapping):
                            candidate = runs[idx].get("mesh_fingerprint")
                            if isinstance(candidate, str) and candidate:
                                expected_fp = candidate
                                break
                        for key, value in mesh_fps.items():
                            if (
                                isinstance(value, str)
                                and str(key).endswith(f"_L{idx + 1}")
                            ):
                                expected_fp = value
                                break
                    if expected_fp:
                        break
        if expected_fp is None:
            issues.append("mesh_fingerprint_mismatch:no_matching_level")
        elif expected_fp != final_fp:
            issues.append("mesh_fingerprint_mismatch")
    return issues


def _summarize_convergence(
    convergence_result: Mapping[str, Any], *, run_dir: Path | None = None
) -> dict[str, Any]:
    linkage_issues = (
        _convergence_linkage_issues(run_dir, convergence_result)
        if run_dir is not None
        else []
    )
    summary: dict[str, Any] = {
        "linked": True,
        "run_id": convergence_result.get("run_id"),
        "status": convergence_result.get("status"),
        "completion": convergence_result.get("completion"),
        "converged": convergence_result.get("converged"),
        "decision_mode": convergence_result.get("decision_mode"),
        "effective_criterion": convergence_result.get(
            "effective_criterion", convergence_result.get("decision_mode")
        ),
        "criterion": convergence_result.get("criterion"),
        "legacy_converged": convergence_result.get("legacy_converged"),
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
        "gci_grade": convergence_result.get("gci_grade"),
        "gci_converged": convergence_result.get("gci_converged"),
        "gci_complete": convergence_result.get("gci_complete"),
        "observed_order_p": convergence_result.get("observed_order_p"),
        "gci_fine_pct": convergence_result.get("gci_fine_pct"),
        "gci_mid_pct": convergence_result.get("gci_mid_pct"),
        "asymptotic_ratio": convergence_result.get("asymptotic_ratio"),
        "monotonic": convergence_result.get("monotonic"),
        "extrapolated_value": convergence_result.get("extrapolated_value"),
        "linkage_verified": None if run_dir is None else not linkage_issues,
        "linkage_issues": linkage_issues,
        "error": convergence_result.get("error"),
    }
    if linkage_issues:
        # Fail closed: a mismatched link must not attach another case/run's
        # convergence conclusion to the current run.
        summary.update(
            {
                "linked": False,
                "status": "linkage_mismatch",
                "converged": None,
                "effective_criterion": None,
                "criterion": None,
                "finest_pair": None,
                "finest_pair_max_relative_change": None,
                "gci_grade": None,
                "gci_converged": None,
                "gci_complete": None,
                "observed_order_p": None,
                "gci_fine_pct": None,
                "gci_mid_pct": None,
                "asymptotic_ratio": None,
                "monotonic": None,
                "extrapolated_value": None,
                "error": "convergence linkage mismatch: " + "; ".join(linkage_issues),
            }
        )
    return summary


def _unresolved_flags(
    *,
    outcome: Mapping[str, Any],
    numerical_checks: Mapping[str, Any],
    mesh_quality: Mapping[str, Any],
    outcome_error: str | None = None,
) -> list[str]:
    flags: list[str] = []
    if outcome_error:
        flags.append(outcome_error)
    status = outcome.get("status")
    if not isinstance(status, str) or not status.strip():
        if "pipeline_result_missing" not in flags and "pipeline_result_invalid" not in flags:
            flags.append("solver_status_unknown")
    elif status != "succeeded":
        flags.append("solver_execution_failed")
    # Evidence-chain verification must be explicitly True, not merely "not False".
    if outcome.get("manifest_verified") is not True:
        flags.append("manifest_not_verified")
    if outcome.get("transport_ok") is not True:
        flags.append("transport_not_ok")
    readback = numerical_checks.get("readback_consistency")
    if isinstance(readback, Mapping):
        mismatches = readback.get("mismatches")
        classification = normalize_readback_classification(
            readback.get("classification", readback.get("status")),
            has_mismatches=isinstance(mismatches, list) and bool(mismatches),
        )
        if classification == "mismatch":
            flags.append("readback_mismatch")
        elif classification == "unavailable":
            flags.append("readback_unavailable")
        elif classification == "partial_unverified":
            flags.append("readback_unverified")
    else:
        flags.append("readback_unavailable")
    linearity = numerical_checks.get("linearity_4x")
    if isinstance(linearity, Mapping):
        linearity_status = linearity.get("status")
        if linearity_status == "review":
            flags.append("linearity_4x_ratio_review")
        elif linearity_status not in ("ok", "not_applicable"):
            flags.append("linearity_unverified")
    else:
        flags.append("linearity_unverified")
    coverage = numerical_checks.get("modal_coverage")
    if isinstance(coverage, Mapping):
        if coverage.get("sufficient") is False:
            flags.append("modal_coverage_insufficient")
        elif coverage.get("sufficient") is not True and coverage.get("required_hz") is not None:
            flags.append("modal_coverage_unverified")
    else:
        coverage = {}
    convergence = numerical_checks.get("convergence")
    if isinstance(convergence, Mapping) and convergence.get("linkage_verified") is False:
        flags.append("convergence_failed")
    elif isinstance(convergence, Mapping) and convergence.get("linked") is True:
        if convergence.get("status") != "succeeded" or convergence.get("completion") == "partial":
            flags.append("convergence_failed")
        elif convergence.get("converged") is False:
            flags.append("convergence_failed")
        elif convergence.get("converged") is None:
            flags.append("convergence_unverified")
    mesh_status = mesh_quality.get("status")
    if mesh_status == "fail":
        flags.append("mesh_quality_failed")
    elif mesh_status != "pass":
        flags.append("mesh_quality_unverified")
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
    if not directory.is_dir():
        raise FileNotFoundError(f"run_dir 不存在: {directory}")
    outcome, outcome_error = _read_pipeline_outcome(directory)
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
        convergence_summary = _summarize_convergence(
            convergence_result, run_dir=directory
        )
    else:
        local_convergence = _read_json(directory / "convergence_result.json")
        if isinstance(local_convergence, Mapping):
            convergence_summary = _summarize_convergence(
                local_convergence, run_dir=directory
            )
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
    readback_summary = _normalize_readback_status(readback_summary)
    readback_summary["allowed_readback_mismatch"] = _readback_allowed_mismatch(
        readback_summary, outcome
    )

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
                convergence_summary = _summarize_convergence(
                    resolved, run_dir=directory
                )
                numerical_checks["convergence"] = convergence_summary

    unresolved = _unresolved_flags(
        outcome=outcome,
        numerical_checks=numerical_checks,
        mesh_quality=mesh_quality,
        outcome_error=outcome_error,
    )
    for extra_flag in solution_state_flags(raw_map, after_map):
        if extra_flag not in unresolved:
            unresolved.append(extra_flag)
    mesh_cfg = case_snapshot.get("mesh") if isinstance(case_snapshot.get("mesh"), Mapping) else {}
    convergence_expected = mesh_cfg.get("decision") == "convergence"
    if isinstance(inventory, Mapping):
        inventory_for_checks: Mapping[str, Any] | None = inventory
    else:
        loaded_inventory = _read_json(directory / "input" / "inventory_snapshot.json")
        inventory_for_checks = (
            loaded_inventory if isinstance(loaded_inventory, Mapping) else None
        )
    engineering_checks = evaluate_engineering_checks(
        case_snapshot=case_snapshot,
        outcome=outcome,
        route=str(route),
        raw=raw_map,
        after=after_map,
        inventory=inventory_for_checks,
    )
    trust_state = build_trust_state(
        case_snapshot=case_snapshot,
        outcome=outcome,
        mesh_quality=mesh_quality,
        readback_summary=readback_summary,
        convergence_summary=convergence_summary,
        engineering_checks=engineering_checks,
        run_dir=directory,
        outcome_error=outcome_error,
        extra_flags=unresolved,
        convergence_expected=convergence_expected,
        raw=raw_map,
        after=after_map,
    )
    for extra_flag in [*trust_state["fatal_flags"], *trust_state["unresolved_flags"]]:
        if extra_flag not in unresolved:
            unresolved.append(extra_flag)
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
        "engineering_checks": trust_state["engineering_checks"],
        "trust_state": trust_state,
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


def _mapping_or_empty(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _sequence_or_empty(value: Any) -> list[Any]:
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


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
    execution = _mapping_or_empty(summary.get("solver_execution"))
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
    metrics = _mapping_or_empty(execution.get("metrics_1x"))
    if metrics:
        for key in sorted(metrics):
            lines.append(f"| `{key}` | {_fmt(metrics[key])} |")
    else:
        lines.append("| - | - |")
    assumptions = _sequence_or_empty(execution.get("assumptions"))
    warnings = _sequence_or_empty(execution.get("warnings"))
    if assumptions:
        lines.extend(["", "### assumptions", ""])
        lines.extend(f"- {item}" for item in assumptions)
    if warnings:
        lines.extend(["", "### warnings", ""])
        lines.extend(f"- {item}" for item in warnings)

    mesh = _mapping_or_empty(summary.get("mesh_quality"))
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
    checks = _sequence_or_empty(mesh.get("checks"))
    if checks:
        lines.extend(
            [
                "",
                "| Check | Value | Rule | Limit | Passed |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        for item in checks:
            if not isinstance(item, Mapping):
                # P2-20: corrupt/legacy stored check entries must not crash rendering.
                lines.append("| `-` | - | - | - | unverified（无效项已跳过） |")
                continue
            lines.append(
                f"| `{item.get('name')}` | {_fmt(item.get('value'))} | "
                f"{_fmt(item.get('rule'))} | {_fmt(item.get('limit'))} | "
                f"{_fmt(item.get('passed'))} |"
            )
    else:
        lines.extend(["", "无网格质量数据（not_available）。"])

    numerical = _mapping_or_empty(summary.get("numerical_checks"))
    lines.extend(["", "## 3. numerical_checks", "", "### readback_consistency", ""])
    readback = _mapping_or_empty(numerical.get("readback_consistency"))
    lines.extend(
        [
            f"- status: `{_fmt(readback.get('status'))}`",
            f"- ok: `{_fmt(readback.get('ok'))}`",
            f"- compared_count: `{_fmt(readback.get('compared_count'))}`",
            f"- allowed_readback_mismatch: `{_fmt(readback.get('allowed_readback_mismatch'))}`",
        ]
    )
    lines.append(
        f"- classification: `{_fmt(readback.get('classification', readback.get('status')))}`"
    )
    lines.append(
        "- 注：`readback_only` 指标只证明回读字段存在，不等同于 initial/readback 比较通过。"
    )
    mismatches = _sequence_or_empty(readback.get("mismatches"))
    if mismatches:
        lines.extend(["", "| Metric | Initial | Readback | Rel Diff |", "| --- | --- | --- | --- |"])
        for item in mismatches:
            if not isinstance(item, Mapping):
                lines.append("| `-` | - | - | unverified（无效项已跳过） |")
                continue
            lines.append(
                f"| `{item.get('metric')}` | {_fmt(item.get('initial_raw'))} | "
                f"{_fmt(item.get('readback_raw'))} | {_fmt(item.get('rel_diff'))} |"
            )
    unverified_entries = _sequence_or_empty(readback.get("unverified"))
    if unverified_entries:
        missing_names = []
        for item in unverified_entries:
            if isinstance(item, Mapping):
                missing_names.append(str(item.get("metric") or item.get("status") or "-"))
            else:
                missing_names.append("invalid")
        lines.extend(["", f"- unverified_metrics ({len(missing_names)}): {', '.join(missing_names)}"])
    linearity = _mapping_or_empty(numerical.get("linearity_4x"))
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
        ]
    )
    modal = _mapping_or_empty(numerical.get("modal_coverage"))
    lines.extend(
        [
            f"- sufficient: `{_fmt(modal.get('sufficient'))}`",
            f"- severity: `{_fmt(modal.get('severity'))}`",
            f"- highest_extracted_hz: `{_fmt(modal.get('highest_extracted_hz'))}`",
            f"- required_hz: `{_fmt(modal.get('required_hz'))}`",
            "",
            "### convergence",
            "",
        ]
    )
    convergence = _mapping_or_empty(numerical.get("convergence"))
    lines.extend(
        [
            f"- linked: `{_fmt(convergence.get('linked'))}`",
            f"- status: `{_fmt(convergence.get('status'))}`",
            f"- completion: `{_fmt(convergence.get('completion'))}`",
            f"- converged: `{_fmt(convergence.get('converged'))}`",
            f"- effective_criterion: `{_fmt(convergence.get('effective_criterion', convergence.get('decision_mode')))}`",
            f"- legacy_converged: `{_fmt(convergence.get('legacy_converged'))}`",
            f"- criterion: {_fmt(convergence.get('criterion'))}",
            f"- finest_pair: `{_fmt(convergence.get('finest_pair'))}`",
            f"- finest_pair_max_relative_change: `{_fmt(convergence.get('finest_pair_max_relative_change'))}`",
            f"- sizes_mm: `{_fmt(convergence.get('sizes_mm'))}`",
            f"- gci_grade: `{_fmt(convergence.get('gci_grade'))}`",
            f"- gci_converged: `{_fmt(convergence.get('gci_converged'))}`",
            f"- observed_order_p: `{_fmt(convergence.get('observed_order_p'))}`",
            f"- gci_fine_pct: `{_fmt(convergence.get('gci_fine_pct'))}`",
            f"- gci_mid_pct: `{_fmt(convergence.get('gci_mid_pct'))}`",
            f"- asymptotic_ratio: `{_fmt(convergence.get('asymptotic_ratio'))}`",
            f"- monotonic: `{_fmt(convergence.get('monotonic'))}`",
            f"- extrapolated_value: `{_fmt(convergence.get('extrapolated_value'))}`",
            f"- linkage_verified: `{_fmt(convergence.get('linkage_verified'))}`",
            f"- linkage_issues: {_fmt(convergence.get('linkage_issues'))}",
            "",
            "## 4. adoption",
            "",
        ]
    )
    adoption = _mapping_or_empty(summary.get("adoption"))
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
            "## 5. trust_state",
            "",
        ]
    )
    trust = _mapping_or_empty(summary.get("trust_state"))
    if not trust:
        lines.append("无 trust_state（旧摘要或未计算）。")
        lines.append("")
        return "\n".join(lines)
    for key in (
        "schema_version",
        "execution",
        "numerical",
        "mesh",
        "convergence",
        "acceptance_basis",
        "geometry_gate",
        "contact_state",
        "material_state",
        "adoption_eligibility",
        "fatal_flags",
        "unresolved_flags",
    ):
        lines.append(f"- {key}: `{_fmt(trust.get(key))}`")
    reasons = _sequence_or_empty(trust.get("reasons"))
    if reasons:
        lines.extend(["", "### trust reasons", ""])
        lines.extend(f"- {item}" for item in reasons)
    checks = _sequence_or_empty(trust.get("engineering_checks"))
    if checks:
        lines.extend(
            [
                "",
                "### engineering_checks",
                "",
                "| Check | Status | Blocks Adoption | Message |",
                "| --- | --- | --- | --- |",
            ]
        )
        for item in checks:
            if not isinstance(item, Mapping):
                continue
            lines.append(
                f"| `{item.get('check_id')}` | {_fmt(item.get('status'))} | "
                f"{_fmt(item.get('blocks_adoption'))} | {_fmt(item.get('message'))} |"
            )
    lines.append("")
    return "\n".join(lines)


def write_review_summary(
    run_dir: str | Path,
    *,
    convergence_result: Mapping[str, Any] | None = None,
    inventory: Mapping[str, Any] | None = None,
) -> tuple[Path, Path]:
    """Write review_summary.json and review_summary.md; return both paths."""

    directory = Path(run_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"run_dir 不存在: {directory}")
    _, outcome_error = _read_pipeline_outcome(directory)
    if outcome_error is not None:
        raise ValueError(
            f"无法生成复核摘要：{outcome_error}（缺少或损坏的 pipeline_result.json，dir={directory}）"
        )
    summary = build_review_summary(
        directory, convergence_result=convergence_result, inventory=inventory
    )
    json_path = directory / "review_summary.json"
    md_path = directory / "review_summary.md"
    json_text = json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    md_text = render_review_markdown(summary)
    _write_files_transactionally([(json_path, json_text), (md_path, md_text)])
    return json_path, md_path


def validate_adoption(
    payload: Mapping[str, Any],
    *,
    unresolved_flags: Sequence[str] = (),
    trust_state: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return validation errors for an adoption payload (empty means valid).

    Delegates to ``cae_auto.trust_state.validate_adoption`` so Core keeps a
    single adoption rule set (fatal flags / eligibility / reviewer / scope).
    """
    return _validate_adoption_impl(
        payload, unresolved_flags=unresolved_flags, trust_state=trust_state
    )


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
    standalone_confirmed: bool = False,
    operator_source: str | None = None,
) -> dict[str, Any]:
    """Validate and persist adoption.json; rebuild the review summary afterwards."""

    directory = Path(run_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"run_dir 不存在: {directory}")
    _, outcome_error = _read_pipeline_outcome(directory)
    if outcome_error is not None:
        raise ValueError(
            f"无法记录采用结论：{outcome_error}（缺少或损坏的 pipeline_result.json，dir={directory}）"
        )
    convergence_result: Mapping[str, Any] | None = None
    linked_ref: str | None = None
    if linked_convergence is not None and str(linked_convergence).strip():
        linked_ref = str(linked_convergence).strip()
        convergence_result = _find_linked_convergence(directory, linked_ref)
        if convergence_result is None:
            raise FileNotFoundError(
                f"找不到 linked convergence 结果: {linked_ref!r}（run_dir={directory}）"
            )
    if operator is None or not str(operator).strip():
        raise ValueError(
            "operator 必须显式提供（不再用环境变量静默填充）；请显式传入 --operator/operator"
        )
    resolved_operator = str(operator).strip()
    resolved_operator_source = str(operator_source or "explicit")
    outcome = _read_json(directory / "pipeline_result.json")
    outcome_map = outcome if isinstance(outcome, Mapping) else {}
    resolved_run_id = run_id or outcome_map.get("run_id") or directory.name

    summary = build_review_summary(
        directory, convergence_result=convergence_result
    )
    unresolved = list(summary.get("unresolved_flags") or [])
    trust_state = summary.get("trust_state")
    if not isinstance(trust_state, Mapping):
        trust_state = {}
    payload: dict[str, Any] = {
        "schema_version": "1.0",
        "run_dir": str(directory),
        "run_id": str(resolved_run_id),
        "decision": decision,
        "reason": reason,
        "scope": scope,
        "operator": resolved_operator,
        "operator_source": resolved_operator_source,
        "reviewer": reviewer,
        "linked_convergence": linked_ref,
        "unresolved_flags": unresolved,
        "trust_state": dict(trust_state),
        "standalone_confirmed": bool(standalone_confirmed),
        "recorded_at": _utc_now(),
    }
    errors = validate_adoption(
        payload, unresolved_flags=unresolved, trust_state=trust_state or None
    )
    if errors:
        raise ValueError("adoption 校验失败: " + "; ".join(errors))

    adoption_path = directory / "adoption.json"
    previous_adoption = (
        adoption_path.read_bytes() if adoption_path.is_file() else None
    )
    _atomic_write_json(adoption_path, payload)
    try:
        json_path, md_path = write_review_summary(
            directory, convergence_result=convergence_result
        )
    except BaseException:
        # P2-18: never leave adoption recorded while the summary is stale;
        # restore the previous adoption record (or remove the new one).
        try:
            if previous_adoption is None:
                adoption_path.unlink(missing_ok=True)
            else:
                _atomic_write_bytes(adoption_path, previous_adoption)
        except OSError:
            pass
        raise

    study_dir = _study_dir_for_run(directory)
    study_update: dict[str, Any] = {"status": "not_applicable", "study_dir": None}
    if study_dir is not None:
        study_update["study_dir"] = str(study_dir)
        try:
            from cae_auto.study import update_study

            entry = {
                "run_id": payload["run_id"],
                "run_dir": payload["run_dir"],
                "decision": payload["decision"],
                "recorded_at": payload["recorded_at"],
                "linked_convergence": payload["linked_convergence"],
            }

            def _apply(data: dict[str, Any]) -> None:
                index = data.get("adoptions")
                if not isinstance(index, list):
                    index = []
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

            update_study(study_dir, _apply)
            study_update["status"] = "updated"
        except Exception as exc:
            # Study index is a convenience (adoption.json is authoritative), but
            # a failed index update is surfaced explicitly rather than swallowed.
            study_update["status"] = "failed"
            study_update["error"] = f"{type(exc).__name__}: {exc}"
    return {
        "status": "recorded",
        "adoption": payload,
        "adoption_path": str(adoption_path),
        "review_summary_json": str(json_path),
        "review_summary_md": str(md_path),
        "study_index": study_update,
    }
