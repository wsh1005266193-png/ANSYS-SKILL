"""case 级网格收敛研究（v0.9.1）。

当用户 case 顶层声明 ``mesh.decision: convergence`` 时，由本模块对同一 case
生成若干档全局网格尺寸的显式网格 level case，逐档调用
:func:`cae_auto.pipeline.run_case`，对比各档 ``metrics`` 中公共的有限数值指标，
输出收敛判定与报告。

本模块只做数值指标敏感性检查，不宣称物理模型或工程验收结论。
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from cae_auto import pipeline
from cae_auto.mesh_fingerprint import mesh_settings_fingerprint
from cae_auto._utils import (
    fsync_directory as _fsync_directory,
    is_finite_number as _is_finite_number,
)
from cae_auto.ansys.run_staging import REQUIRED_DELIVERY_FILES
from cae_auto.contract import load_case_file
from cae_auto.gci import evaluate_metric_gci, metric_role, summarize_gci
from cae_auto.paths import get_run_root
from cae_auto.run_manifest import (
    atomic_write_json,
    load_manifest,
    sha256_file,
    verify_evidence_hashes,
)

DEFAULT_TOLERANCE = 0.05
DEFAULT_FACTOR = 1.4
DEFAULT_LEVELS = 3

_RUN_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")
_MAX_RUN_ID_LENGTH = 48

_NOTE = (
    "网格收敛研究只对比各档成功运行中公共的有限数值指标"
    "（mesh_ 前缀的网格统计/质量指标不参与对比）："
    "相对变化定义为 |b-a| / max(|a|,|b|,1e-300)（对称最大绝对值基准，"
    "相对细档/粗档的直觉略有不同）；"
    "以最细相邻两档的最大相对变化是否不超过 tolerance 作为 converged 判定；"
    "不构成物理模型、边界条件或工程验收结论。"
)


def _atomic_write_text(path: Path, text: str) -> None:
    """Same-directory temp + fsync + os.replace; clean temp on any failure."""
    parent = path.parent
    if not parent.is_dir():
        raise FileNotFoundError(f"目标目录不存在（拒绝创建）: {parent}")
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_path, 0o644)
        except OSError:
            pass
        os.replace(temp_path, path)
        _fsync_directory(parent)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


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
    case_source_path: Path,
    inventory_path: str | Path | None,
    *,
    study_dir: Path | None = None,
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
    if study_dir is not None:
        candidate = Path(study_dir).expanduser().resolve() / "02_inventory" / "observed_inventory.json"
        if candidate.is_file():
            return candidate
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


LEVEL_FINGERPRINT_FILE = "level_fingerprint.json"


def _canonical_hash(payload: Any) -> str:
    text = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _solver_tool_identity() -> dict[str, Any]:
    import cae_auto

    return {
        "tool": "cae-auto",
        "tool_version": getattr(cae_auto, "__version__", ""),
        "solver_family": "ANSYS Workbench Mechanical",
        "ansys_awp_root252": os.environ.get("AWP_ROOT252", ""),
    }


def _route_identity(
    case: Any, raw_case_data: Mapping[str, Any], *, allow_model_default_material: bool = False
) -> dict[str, Any]:
    route: str | None = None
    route_error: str | None = None
    try:
        if allow_model_default_material:
            route = pipeline.classify_case(case, allow_model_default_material=True)
        else:
            route = pipeline.classify_case(case)
    except Exception as exc:
        # P2-8: never swallow the failure silently; surface it in the audit
        # record.  The fingerprint only hashes route/workflow so adding the
        # error text does not change reuse matching.
        route = None
        route_error = f"{type(exc).__name__}: {exc}"
    workflow = raw_case_data.get("workflow")
    identity: dict[str, Any] = {"route": route, "workflow": workflow}
    if route_error is not None:
        identity["route_error"] = route_error
    return identity


def _level_fingerprint(
    *,
    level_data: Mapping[str, Any],
    level_mesh: Mapping[str, Any],
    level_mesh_info: Mapping[str, Any],
    base_mesh: Any,
    route_identity: Mapping[str, Any],
    model_sha256: str,
    inventory_sha256: str,
) -> str:
    base_mesh_map = base_mesh if isinstance(base_mesh, Mapping) else {}
    mesh_settings = {
        "level_mesh": dict(level_mesh),
        "level_mesh_info": dict(level_mesh_info),
        "base_quality_gates": base_mesh_map.get("quality_gates"),
        "base_gate_mode": base_mesh_map.get("gate_mode"),
        "base_decision": base_mesh_map.get("decision"),
        "base_quality_policy": base_mesh_map.get("quality_policy"),
        "base_quality_profile": base_mesh_map.get("quality_profile"),
        "base_refinements": base_mesh_map.get("refinements"),
    }
    return _canonical_hash(
        {
            "case_normalized": level_data,
            "model_sha256": model_sha256,
            "inventory_sha256": inventory_sha256,
            "route": route_identity.get("route"),
            "workflow": route_identity.get("workflow"),
            "solver_tool": _solver_tool_identity(),
            "mesh_settings": mesh_settings,
        }
    )


def _file_sha256_or_none(path: Path) -> str | None:
    if not path.is_file():
        return None
    try:
        return sha256_file(path)
    except OSError:
        return None


def _manifest_covers_file(manifest: Any, relative_path: str) -> bool:
    for stage in getattr(manifest, "stages", ()) or ():
        for ref in getattr(stage, "evidence", ()) or ():
            raw = getattr(ref, "path", None)
            if isinstance(raw, str) and Path(raw).as_posix() == relative_path:
                return True
    return False


def _write_level_fingerprint_marker(
    level_run_dir: str | Path,
    *,
    fingerprint: str,
    run_id: str,
    level: int,
    size_mm: float,
    case_id: str,
) -> str | None:
    """Write the reuse marker; return a failure reason instead of swallowing it."""
    directory = Path(level_run_dir)
    if not directory.is_dir():
        return f"level_run_dir_missing:{directory}"
    try:
        atomic_write_json(
            directory / LEVEL_FINGERPRINT_FILE,
            {
                "schema_version": "1.0",
                "fingerprint": fingerprint,
                "run_id": run_id,
                "level": level,
                "size_mm": float(size_mm),
                "case_id": case_id,
                # pipeline_result.json is written after run_manifest.json, so it is
                # not covered by manifest evidence hashes; bind its hash in the
                # convergence fingerprint marker checked before any reuse.
                "pipeline_result_sha256": _file_sha256_or_none(
                    directory / "pipeline_result.json"
                ),
            },
        )
    except OSError as exc:
        # Marker is an optimization for reuse; the run result remains
        # authoritative, but the write failure is recorded by the caller.
        return f"{type(exc).__name__}: {exc}"
    return None


def _trust_state_of_run_dir(run_dir: Any) -> dict[str, Any]:
    if not isinstance(run_dir, (str, Path)):
        return {}
    path = Path(run_dir) / "pipeline_result.json"
    loaded = _read_json_mapping(path)
    if not isinstance(loaded, Mapping):
        return {}
    trust = loaded.get("trust_state")
    return dict(trust) if isinstance(trust, Mapping) else {}


def _read_json_mapping(path: Path) -> Mapping[str, Any] | None:
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, Mapping) else None


def _dirs_from_convergence_result(
    result_path: Path, result: Mapping[str, Any]
) -> list[Path]:
    base = result_path.parent
    dirs: list[Path] = []
    runs = result.get("runs")
    if isinstance(runs, list):
        for run in runs:
            if not isinstance(run, Mapping):
                continue
            raw_dir = run.get("run_dir")
            if isinstance(raw_dir, str) and raw_dir.strip():
                candidate = Path(raw_dir).expanduser()
                if not candidate.is_absolute():
                    candidate = base / candidate
                dirs.append(candidate.resolve())
            raw_id = run.get("run_id")
            if isinstance(raw_id, str) and raw_id.strip():
                dirs.append((base.parent / raw_id).resolve())
            reused = run.get("reused_from")
            if isinstance(reused, str) and reused.strip():
                dirs.append(Path(reused).expanduser().resolve())
    return dirs


def _candidate_level_dirs(reuse_from: Path) -> list[Path]:
    dirs: list[Path] = []
    if reuse_from.is_file():
        data = _read_json_mapping(reuse_from)
        if data is not None:
            dirs.extend(_dirs_from_convergence_result(reuse_from, data))
    elif reuse_from.is_dir():
        if (reuse_from / LEVEL_FINGERPRINT_FILE).is_file():
            dirs.append(reuse_from.resolve())
        local_result = reuse_from / "convergence_result.json"
        local_data = _read_json_mapping(local_result)
        if local_data is not None:
            dirs.extend(_dirs_from_convergence_result(local_result, local_data))
        study_file = reuse_from / "study.json"
        study_data = _read_json_mapping(study_file)
        if study_data is not None:
            studies = study_data.get("convergence_studies")
            if isinstance(studies, list):
                for entry in reversed(studies):
                    if not isinstance(entry, Mapping):
                        continue
                    result_path_raw = entry.get("result_path")
                    if not isinstance(result_path_raw, str) or not result_path_raw.strip():
                        continue
                    result_path = Path(result_path_raw).expanduser()
                    if not result_path.is_absolute():
                        result_path = reuse_from / result_path
                    result_data = _read_json_mapping(result_path)
                    if result_data is not None:
                        dirs.extend(_dirs_from_convergence_result(result_path, result_data))
            runs = study_data.get("runs")
            if isinstance(runs, list):
                for entry in reversed(runs):
                    if not isinstance(entry, Mapping):
                        continue
                    if entry.get("kind") != "mesh-convergence-level":
                        continue
                    raw_dir = entry.get("run_dir")
                    if isinstance(raw_dir, str) and raw_dir.strip():
                        candidate = Path(raw_dir).expanduser()
                        if not candidate.is_absolute():
                            candidate = reuse_from / candidate
                        dirs.append(candidate.resolve())
    deduped: list[Path] = []
    seen: set[str] = set()
    for item in dirs:
        key = str(item).lower() if os.name == "nt" else str(item)
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped


def _validate_reuse_candidate(
    candidate: Path, fingerprint: str
) -> tuple[dict[str, Any] | None, str]:
    if not candidate.is_dir():
        return None, "candidate_dir_missing"
    marker = _read_json_mapping(candidate / LEVEL_FINGERPRINT_FILE)
    if marker is None:
        return None, "fingerprint_missing"
    if marker.get("fingerprint") != fingerprint:
        return None, "fingerprint_mismatch"
    outcome = _read_json_mapping(candidate / "pipeline_result.json")
    if outcome is None:
        return None, "pipeline_result_missing"
    if outcome.get("status") != "succeeded":
        return None, f"candidate_not_succeeded:{outcome.get('status')!r}"
    metrics = outcome.get("metrics")
    if not isinstance(metrics, Mapping) or not metrics:
        return None, "metrics_missing"
    if (candidate / "FAILED").exists():
        return None, "failed_marker_present"
    missing = [name for name in REQUIRED_DELIVERY_FILES if not (candidate / name).is_file()]
    if missing:
        return None, "missing_delivery_files:" + ",".join(missing)
    try:
        manifest = load_manifest(candidate)
    except Exception as exc:
        return None, f"manifest_invalid:{type(exc).__name__}"
    final_status = getattr(manifest.final_status, "value", manifest.final_status)
    if final_status != "succeeded":
        return None, f"manifest_final_status:{final_status}"
    try:
        verification = verify_evidence_hashes(manifest, candidate)
    except Exception as exc:
        return None, f"manifest_verification_error:{type(exc).__name__}"
    if not verification.ok:
        issues = sorted({check.issue or check.kind for check in verification.failures})
        return None, "manifest_verification_failed:" + ",".join(issues[:4])
    expected_pr_hash = marker.get("pipeline_result_sha256")
    if expected_pr_hash is None:
        # Older markers may not carry the hash; allow only if the manifest
        # itself already lists pipeline_result.json as verified evidence.
        if not _manifest_covers_file(manifest, "pipeline_result.json"):
            return None, "pipeline_result_unhashed"
    elif not isinstance(expected_pr_hash, str) or not expected_pr_hash.strip():
        return None, "pipeline_result_hash_invalid"
    else:
        actual_pr_hash = _file_sha256_or_none(candidate / "pipeline_result.json")
        if actual_pr_hash != expected_pr_hash.strip().lower():
            return None, "pipeline_result_sha256_mismatch"
    return (
        {
            "metrics": dict(metrics),
            "source_run_id": outcome.get("run_id") or marker.get("run_id") or candidate.name,
            "run_dir": str(candidate),
            "manifest_verified": True,
            "pipeline_result_verified": True,
        },
        "reused_matching_fingerprint",
    )


def _find_reusable_level(
    reuse_from: Path, fingerprint: str
) -> tuple[dict[str, Any] | None, str]:
    candidates = _candidate_level_dirs(reuse_from)
    if not candidates:
        return None, "no_candidate_levels_found"
    matching_errors: list[str] = []
    other_reasons: list[str] = []
    for candidate in candidates:
        marker = _read_json_mapping(candidate / LEVEL_FINGERPRINT_FILE) if candidate.is_dir() else None
        if marker is None:
            other_reasons.append("fingerprint_missing")
            continue
        if marker.get("fingerprint") != fingerprint:
            other_reasons.append("fingerprint_mismatch")
            continue
        payload, reason = _validate_reuse_candidate(candidate, fingerprint)
        if payload is not None:
            return payload, reason
        matching_errors.append(reason)
    if matching_errors:
        return None, matching_errors[0]
    if other_reasons and all(reason == "fingerprint_mismatch" for reason in other_reasons):
        return None, "no_matching_fingerprint"
    if other_reasons:
        # Prefer a concrete failure over a pure mismatch summary.
        for reason in other_reasons:
            if reason != "fingerprint_mismatch":
                return None, reason
        return None, other_reasons[0]
    return None, "no_candidate_levels_found"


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


def _ordered_runs_coarse_to_fine(
    runs: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Sort runs by level and assert strictly decreasing size_mm.

    P2-6: the finest-pair/comparison logic must not silently depend on the
    caller's input order.  ``level`` is assigned coarse->fine and sizes must
    strictly decrease; a corrupt/reordered sequence fails explicitly.
    """
    ordered = sorted(
        runs,
        key=lambda run: (int(run.get("level", 0)), -float(run.get("size_mm", 0.0))),
    )
    for previous, current in zip(ordered, ordered[1:]):
        previous_level = previous.get("level")
        current_level = current.get("level")
        if (
            isinstance(previous_level, bool)
            or not isinstance(previous_level, int)
            or isinstance(current_level, bool)
            or not isinstance(current_level, int)
            or current_level <= previous_level
        ):
            raise ValueError(
                f"runs level 必须为严格递增整数（coarse -> fine）："
                f"{previous_level!r} -> {current_level!r}"
            )
        previous_size = float(previous.get("size_mm", 0.0))
        current_size = float(current.get("size_mm", 0.0))
        if not current_size < previous_size:
            raise ValueError(
                "runs size_mm 必须随 level 严格递减（coarse -> fine）："
                f"L{previous_level}={previous_size!r}, L{current_level}={current_size!r}"
            )
    return ordered


def _build_comparisons(
    runs: list[dict[str, Any]], metric_names: list[str]
) -> list[dict[str, Any]]:
    comparisons: list[dict[str, Any]] = []
    ordered = _ordered_runs_coarse_to_fine(runs)
    for previous, current in zip(ordered, ordered[1:]):
        between = f"L{previous['level']}-L{current['level']}"
        for name in metric_names:
            a = float(previous["metrics"][name])
            b = float(current["metrics"][name])
            # P2-5: fixed legacy semantics — denominator is the symmetric
            # maximum |a|/|b| with a tiny floor, NOT relative to fine/coarse
            # alone (existing docs/tests rely on this boundary behavior).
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
    ordered = _ordered_runs_coarse_to_fine(runs)
    finest_pair = f"L{ordered[-2]['level']}-L{ordered[-1]['level']}"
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


def _effective_refinement_status(
    runs: Sequence[Mapping[str, Any]],
) -> tuple[bool, str | None]:
    """Check mesh_elements evidence for all levels (coarse -> fine).

    Valid r_eff requires strictly increasing positive element counts from every
    level; missing/invalid/non-increasing counts cannot be silently replaced by
    nominal sizes.
    """
    if len(runs) < 2:
        return False, "insufficient_levels"
    counts: list[float] = []
    for run in runs:
        metrics = run.get("metrics") if isinstance(run.get("metrics"), Mapping) else {}
        raw = metrics.get("mesh_elements") if isinstance(metrics, Mapping) else None
        if raw is None:
            return False, "mesh_elements_missing"
        if (
            isinstance(raw, bool)
            or not isinstance(raw, (int, float))
            or not math.isfinite(float(raw))
            or float(raw) <= 0.0
        ):
            return False, "mesh_elements_invalid"
        counts.append(float(raw))
    for previous, current in zip(counts, counts[1:]):
        if not current > previous:
            return False, "mesh_elements_not_strictly_increasing"
    return True, None


def _apply_effective_refinement_gate(
    record: Mapping[str, Any], reason: str | None
) -> dict[str, Any]:
    """Fail closed when effective refinement ratio cannot be verified."""
    gated = dict(record)
    reasons = list(gated.get("reasons") or [])
    if "effective_refinement_unavailable" not in reasons:
        reasons.append("effective_refinement_unavailable")
    gated.update(
        {
            "r_source": gated.get("r_source") or "nominal",
            "r_source_verified": False,
            "r_source_reason": reason or "effective_refinement_unavailable",
            "effective_refinement_available": False,
            "gci_fine_pct": None,
            "gci_mid_pct": None,
            "asymptotic_ratio": None,
            "extrapolated_value": None,
            "verdict": "fail",
            "reasons": reasons,
        }
    )
    return gated


def _select_multilevel_fs(
    record: Mapping[str, Any],
    values: Sequence[Any],
    sizes: Sequence[float],
    n_elements: Sequence[Any],
    *,
    p_theory: float,
    tolerance: float,
    role: str,
) -> dict[str, Any]:
    """Apply Celik Fs selection for >=3 levels when asymptoticity is not shown.

    Two conservative-amplification layers, kept mutually exclusive so the
    safety factor is never applied twice (research review §1):

    - Layer 1 (gci.evaluate_metric_gci): when the observed order p leaves the
      reasonable band around p_theory, the Oberkampf & Roy recipe escalates
      ``fs`` to 3.0 directly and the record carries ``fs_escalated=True``.
      This layer must not recompute (it would be a no-op) nor report the
      escalation as an additional step.
    - Layer 2 (here): only when p stays inside the reasonable band but the
      grids are not demonstrably asymptotic (Celik recommends Fs=3 for
      non-asymptotic grid sets), recompute the GCI with ``fs_multi=3.0``.
      The heavier GCI only changes magnitude, not the fail/warn verdict gate
      (reasons already include ``asymptotic_ratio_out_of_band``).
    """
    if (
        record.get("gci_fine_pct") is None
        or record.get("convergence_type") == "zero_change"
    ):
        return dict(record)
    in_asym = record.get("in_asymptotic_range") is True
    if in_asym:
        compiled = dict(record)
        compiled["fs_selected"] = compiled.get("fs", 1.25)
        compiled["fs_selection_reason"] = "asymptotic_ratio_in_band"
        return compiled
    if record.get("fs_escalated") is True:
        # Layer 1 already applied the conservative Fs>=3 (p out of reasonable
        # band, Oberkampf & Roy); recompute would change nothing and must not
        # be reported as a second amplification.
        compiled = dict(record)
        compiled["fs_selected"] = compiled.get("fs", 3.0)
        compiled["fs_selection_reason"] = "p_out_of_reasonable_band_fs_three"
        return compiled
    recomputed = evaluate_metric_gci(
        values,
        sizes,
        n_elements,
        p_theory=p_theory,
        tolerance=tolerance,
        fs_multi=3.0,
        role=role,
    )
    if recomputed.get("gci_fine_pct") is None:
        compiled = dict(record)
        compiled["fs_selected"] = compiled.get("fs", 1.25)
        compiled["fs_selection_reason"] = "non_asymptotic_recompute_failed"
        compiled["fs_selection_unverified"] = True
        return compiled
    recomputed["fs_selected"] = 3.0
    recomputed["fs_selection_reason"] = (
        "asymptotic_ratio_unverified"
        if record.get("asymptotic_ratio") is None
        else "asymptotic_ratio_out_of_band"
    )
    return recomputed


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
    elements_ok, elements_reason = _effective_refinement_status(successful_runs)
    by_metric: dict[str, Any] = {}
    for name in metric_names:
        values = [run["metrics"][name] for run in successful_runs]
        role = "primary" if qoi_metrics and name in qoi_metrics else metric_role(name)
        record = evaluate_metric_gci(
            values,
            sizes,
            n_elements,
            p_theory=p_theory,
            tolerance=tolerance,
            role=role,
        )
        if not elements_ok:
            record = _apply_effective_refinement_gate(record, elements_reason)
        elif len(successful_runs) >= 3:
            record = _select_multilevel_fs(
                record,
                values,
                sizes,
                n_elements,
                p_theory=p_theory,
                tolerance=tolerance,
                role=role,
            )
        by_metric[name] = record
    summary = summarize_gci(by_metric, qoi_metrics=qoi_metrics)
    by_metric_out = summary.pop("by_metric", by_metric)
    return {
        "enabled": True,
        "config": {
            "tolerance": tolerance,
            "fs_multi": 1.25,
            # Non-asymptotic recompute (layer 2, this module) and the
            # p-out-of-band escalation (layer 1, gci.evaluate_metric_gci /
            # Oberkampf & Roy) both land on 3.0; the two layers are mutually
            # exclusive in _select_multilevel_fs.
            "fs_multi_non_asymptotic": 3.0,
            "fs_multi_p_out_of_band": 3.0,
            "fs_two": 3.0,
            "min_r": 1.3,
            "asym_band": [0.9, 1.1],
            "p_theory": p_theory,
        },
        "elements_verified": elements_ok,
        "elements_reason": elements_reason,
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


def _read_unit_system_after(run_dir: Path) -> str | None:
    path = run_dir / "unit_system.txt"
    if not path.is_file():
        return None
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    values: dict[str, str] = {}
    for line in lines:
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values.get("after")


def _find_level_static_rst(
    run_dir: Path, results: Mapping[str, Any] | None
) -> tuple[Path | None, str | None]:
    """Locate the static RST for this run; never guess among multiple systems.

    P2-9: results.json solver-directory keys bind the RST to the current run's
    recorded static/structural system.  The project glob is only accepted when
    it resolves to exactly one file; multiple residual/stale system RSTs fail
    explicitly instead of silently preferring SYS-1/first.
    """
    if isinstance(results, Mapping):
        for key in (
            "static_solver_files_directory",
            "structural_solver_files_directory",
            "solver_files_directory",
        ):
            raw = results.get(key)
            if isinstance(raw, str) and raw.strip():
                candidate = Path(raw) / "file.rst"
                if candidate.is_file():
                    return candidate, f"results.{key}"
    try:
        candidates = sorted(run_dir.glob("proj/proj_files/dp0/*/MECH/file.rst"))
    except OSError as exc:
        return None, f"proj_glob_error:{type(exc).__name__}"
    candidates = [path for path in candidates if path.is_file()]
    if len(candidates) == 1:
        return candidates[0], "proj_glob_unique"
    if len(candidates) > 1:
        systems = ",".join(sorted({path.parent.parent.name for path in candidates}))
        return None, f"ambiguous_multiple_rst_systems:{systems}"
    return None, "no_rst_found"


def _peak_for_run(
    run: Mapping[str, Any], *, level: int, size_mm: float
) -> dict[str, Any]:
    run_dir = Path(str(run.get("run_dir") or ""))
    metrics = run.get("metrics") if isinstance(run.get("metrics"), Mapping) else {}
    unit_after = _read_unit_system_after(run_dir) if str(run.get("run_dir") or "") else None
    if unit_after == "StandardNMM":
        value_unit = "N/mm^2 (MPa)"
        value_from_pa_factor = 1e-6
        coord_unit = "mm"
    else:
        value_unit = "RST units (Pa for SI files)" if unit_after else "Pa"
        value_from_pa_factor = 1.0
        coord_unit = "RST consistent units"
    result: dict[str, Any] = {
        "level": level,
        "size_mm": float(size_mm),
        "value": None,
        "value_unit": value_unit,
        "node_id": None,
        "element_id": None,
        "coord": None,
        "coord_unit": coord_unit,
        "source": "unavailable",
        "rst_path": None,
        "reason": None,
        "distance_to_previous": None,
        "distance_to_previous_level": None,
        "distance_unit": coord_unit,
        "informational": True,
        "gate_affected": False,
    }
    if run.get("status") != "succeeded":
        result["reason"] = f"level_status={run.get('status')!r}"
        return result
    results_json = _read_json_mapping(run_dir / "results.json") if run_dir.is_dir() else None
    rst_path: Path | None = None
    rst_selection: str | None = "run_dir_missing"
    if run_dir.is_dir():
        rst_path, rst_selection = _find_level_static_rst(run_dir, results_json)
    result["rst_selection"] = rst_selection
    if rst_path is not None:
        try:
            from cae_auto.post.rst_reader import locate_top_peak_nodes

            peak_result = locate_top_peak_nodes(rst_path, kind="nodal", top_n=1)
        except Exception as exc:
            result["reason"] = f"rst_unavailable: {type(exc).__name__}: {exc}"
            result["rst_path"] = str(rst_path)
        else:
            peaks = peak_result.get("peaks") or []
            if peaks:
                top = peaks[0]
                raw_value = top.get("value_si")
                result.update(
                    {
                        "value": raw_value,
                        "node_id": top.get("node_id"),
                        "element_id": top.get("element_id"),
                        "coord": top.get("coord"),
                        "source": "rst_nodal",
                        "rst_path": str(rst_path),
                    }
                )
                return result
            result["reason"] = "rst_no_peaks"
            result["rst_path"] = str(rst_path)
    elif rst_selection and rst_selection.startswith("ambiguous"):
        # P2-9: make the ambiguity explicit even when we fall back to metrics.
        result["reason"] = f"rst_selection_failed:{rst_selection}"
    # Fallback: read the reported stress maximum from pipeline metrics.
    seen_keys: set[str] = set()
    for key in (
        "static_equivalent_stress_max_Pa",
        "max_equivalent_stress_Pa",
        "structural_equivalent_stress_max_Pa",
    ):
        if key in seen_keys:
            continue
        seen_keys.add(key)
        value = metrics.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result.update(
                {
                    "value": float(value) * value_from_pa_factor,
                    "source": f"pipeline_metrics:{key}",
                }
            )
            if result["reason"] is None:
                result["reason"] = "rst_not_available_used_results_metric"
            return result
    if result["reason"] is None:
        result["reason"] = "rst_not_available_and_no_stress_metric"
    return result


def _peak_coord(peak: Mapping[str, Any]) -> list[float] | None:
    coord = peak.get("coord")
    if not isinstance(coord, (list, tuple)) or len(coord) < 3:
        return None
    try:
        values = [float(v) for v in coord[:3]]
    except (TypeError, ValueError):
        return None
    return values if all(math.isfinite(v) for v in values) else None


def _attach_peak_distances(peaks: list[dict[str, Any]]) -> None:
    """Attach informational only peak-to-peak distances (never gates convergence).

    P2-7: missing coordinates on an intermediate level are not skipped over —
    a distance is only computed between immediately adjacent levels that both
    have valid coordinates; otherwise ``distance_note`` records why it was
    omitted.  All peaks are marked ``informational=True``/``gate_affected=False``.
    """
    previous: dict[str, Any] | None = None
    for peak in peaks:
        peak["informational"] = True
        peak["gate_affected"] = False
        peak.setdefault("distance_to_previous", None)
        peak.setdefault("distance_to_previous_level", None)
        current_coord = _peak_coord(peak)
        if previous is not None:
            prev_coord = _peak_coord(previous)
            prev_level = previous.get("level")
            level = peak.get("level")
            adjacent = (
                isinstance(prev_level, int)
                and not isinstance(prev_level, bool)
                and isinstance(level, int)
                and not isinstance(level, bool)
                and level == prev_level + 1
            )
            if current_coord is not None and prev_coord is not None and adjacent:
                distance = math.sqrt(
                    sum(
                        (current_coord[i] - prev_coord[i]) ** 2
                        for i in range(3)
                    )
                )
                peak["distance_to_previous"] = distance
                peak["distance_to_previous_level"] = prev_level
            elif current_coord is not None:
                if prev_coord is None:
                    peak["distance_note"] = (
                        f"skipped_previous_level_coordinate_missing:L{prev_level}"
                    )
                elif not adjacent:
                    peak["distance_note"] = (
                        f"skipped_non_adjacent_levels:L{prev_level}->L{level}"
                    )
        previous = peak


def _render_report(result: dict[str, Any]) -> str:
    metric_names = result["metric_names"]
    factor_text = _format_number(result["factor"])
    if result.get("factor_used") is False:
        factor_text += "（explicit sizes 模式：factor 未参与尺寸推导）"
    lines = [
        "# Mesh Convergence Report",
        "",
        f"- case_id: `{result['case_id']}`",
        f"- run_id: `{result['run_id']}`",
        f"- status: `{result['status']}`",
        f"- completion: `{result.get('completion', 'complete')}`",
        "- sizes_mm (coarse -> fine): "
        + ", ".join(_format_number(size) for size in result["sizes_mm"]),
        f"- sizes_source: `{result.get('sizes_source', 'unknown')}`",
        f"- tolerance: {_format_number(result['tolerance'])}",
        f"- factor: {factor_text}",
        f"- factor_used: `{result.get('factor_used')}`",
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

    peaks = result.get("peaks") if isinstance(result.get("peaks"), list) else []
    lines.extend(["", "## Peak locations (static equivalent stress, nodal)", ""])
    lines.append(
        "信息性数据：峰值位置/距离不参与 convergence 判定（gate_affected=false）；"
        "缺失坐标或非相邻档位不计算距离（见 distance_note）。"
    )
    lines.append("")
    if peaks:
        lines.append(
            "| Level | Size (mm) | Value | Unit | Node | Element | Coord | Distance to previous | Source |"
        )
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- |")
        for peak in peaks:
            coord = peak.get("coord")
            coord_text = (
                "[" + ", ".join(_format_number(v) for v in coord) + "]"
                if isinstance(coord, (list, tuple)) and coord
                else "-"
            )
            distance = peak.get("distance_to_previous")
            if distance is not None:
                distance_text = (
                    f"{_format_number(distance)} {peak.get('distance_unit') or ''}".strip()
                    + (
                        f" (from L{peak.get('distance_to_previous_level')})"
                        if peak.get("distance_to_previous_level") is not None
                        else ""
                    )
                )
            elif peak.get("distance_note"):
                distance_text = f"-（{peak.get('distance_note')}）"
            else:
                distance_text = "-"
            node_text = (
                str(peak.get("node_id")) if peak.get("node_id") is not None else "-"
            )
            element_text = (
                str(peak.get("element_id"))
                if peak.get("element_id") is not None
                else "-"
            )
            lines.append(
                "| "
                + " | ".join(
                    (
                        f"L{peak.get('level')}",
                        _format_number(peak.get("size_mm")),
                        _format_number(peak.get("value")),
                        str(peak.get("value_unit") or "-"),
                        node_text,
                        element_text,
                        coord_text,
                        distance_text,
                        str(peak.get("source") or "unavailable"),
                    )
                )
                + " |"
            )
    else:
        lines.append("- unavailable: no peak-location data for any level")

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
    is_complete = result.get("completion", "complete") == "complete"
    gci_grade = (
        result.get("gci_grade")
        if "gci_grade" in result
        else (gci_summary.get("grade", "unknown") if is_complete else "incomplete")
    )
    gci_converged = result.get("gci_converged")
    lines.append(f"- decision_mode: `{result.get('decision_mode', 'legacy')}`")
    lines.append(f"- gci_grade: `{gci_grade}`")
    lines.append(f"- gci_converged: `{gci_converged}`")
    if not is_complete:
        lines.append(
            "- GCI：收敛研究未完成（completion=partial），不作 GCI 判定；"
            "不展示局部档位的 GCI 数值/逐指标结论。"
        )
    else:
        lines.append(
            f"- primary_metrics: {', '.join(gci_summary.get('primary_metrics') or []) or '无（无主指标，grade=unknown）'}"
        )
        if gci_summary.get("worst_primary_metric"):
            lines.append(f"- worst_primary_metric: `{gci_summary['worst_primary_metric']}`")
        gated_fine = result.get("gci_fine_pct")
        gated_order = result.get("observed_order_p")
        if gated_fine is not None:
            lines.append(f"- gci_fine_pct: {_format_number(gated_fine)}")
        if gated_order is not None:
            lines.append(f"- observed_order_p: {_format_number(gated_order)}")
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
    if result.get("completion") == "partial":
        lines.append(
            "- 注意：收敛研究未完成（仅完成档位 "
            + ", ".join(f"L{level}" for level in result.get("completed_levels", []))
            + "）；以下仅为局部比较，不作收敛判定。"
        )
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
    warnings = (
        result.get("warnings") if isinstance(result.get("warnings"), list) else []
    )
    if warnings:
        lines.extend(["", "## Warnings", ""])
        lines.extend(f"- {item}" for item in warnings)
    lines.append("")
    return "\n".join(lines)


def run_mesh_convergence(
    case_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path | None = None,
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
    study_dir: str | Path | None = None,
    reuse_from: str | Path | None = None,
    allow_reuse: bool = False,
    allow_model_default_material: bool = False,
    operator: str | None = None,
) -> dict[str, Any]:
    """对 ``mesh.decision == "convergence"`` 的 case 执行多档网格收敛研究。"""

    if run_root is None:
        run_root = get_run_root()
    run_id = _validate_run_id(run_id)
    levels = _validate_levels(levels)
    factor = _validate_factor(factor)
    tolerance = _validate_finite_positive(tolerance, "tolerance")
    element_size_mm = _validate_finite_positive(element_size_mm, "element_size_mm")
    if decision_mode not in ("legacy", "gci"):
        raise ValueError(f"decision_mode 必须是 'legacy' 或 'gci'，收到 {decision_mode!r}")
    if allow_reuse and reuse_from is None:
        raise ValueError("--allow-reuse 需要同时指定 --reuse-from（不自动启用复用）")
    if reuse_from is not None and not allow_reuse:
        raise ValueError(
            "指定 --reuse-from 时必须同时显式传入 --allow-reuse；默认不自动复用旧档位结果"
        )
    reuse_from_path: Path | None = None
    if reuse_from is not None:
        reuse_from_path = Path(reuse_from).expanduser().resolve()
        if not reuse_from_path.exists():
            raise FileNotFoundError(f"--reuse-from 路径不存在: {reuse_from_path}")
    study_path: Path | None = None
    if study_dir is not None:
        from cae_auto.study import load_study

        study_path = Path(study_dir).expanduser().resolve()
        load_study(study_path)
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
    inv_path = _resolve_inventory_path(
        bundle.source_path, inventory_path, study_dir=study_path
    )
    sizes_source = "explicit" if sizes is not None else "derived_from_factor"
    factor_used = sizes is None
    levels_requested = len(resolved_sizes) if sizes is not None else levels

    _check_suffixed_run_ids(run_id, len(resolved_sizes))

    run_dir = (Path(run_root).expanduser() / case.case_id / run_id).resolve()
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII: {run_dir}")
    if run_dir.exists():
        raise FileExistsError(
            f"收敛研究目录已存在，拒绝覆盖旧证据: {run_dir}；请更换 run_id"
        )
    for level_index in range(1, len(resolved_sizes) + 1):
        existing_level_dir = (Path(run_root).expanduser() / case.case_id / f"{run_id}_L{level_index}").resolve()
        if existing_level_dir.exists():
            raise FileExistsError(
                f"收敛档位目录已存在，拒绝覆盖旧证据: {existing_level_dir}；请更换 run_id"
            )
    run_dir.parent.mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=False, exist_ok=False)
    level_cases_dir = run_dir / "level_cases"
    level_cases_dir.mkdir(parents=False, exist_ok=False)

    raw_case_data = yaml.safe_load(
        bundle.source_path.read_text(encoding="utf-8-sig")
    )
    if not isinstance(raw_case_data, dict):
        raise ValueError(f"case YAML 顶层必须是 mapping: {bundle.source_path}")

    case_sha256 = sha256_file(bundle.source_path)
    model_sha256 = sha256_file(bundle.model_path)
    inventory_sha256 = sha256_file(inv_path)
    route_identity = _route_identity(
        case, raw_case_data, allow_model_default_material=allow_model_default_material
    )
    warnings: list[str] = []
    if route_identity.get("route_error"):
        warnings.append(
            "route_identity_failed: " + str(route_identity.get("route_error"))
        )

    runs: list[dict[str, Any]] = []
    error: str | None = None
    status = "succeeded"

    for level, size in enumerate(resolved_sizes, start=1):
        level_run_id = f"{run_id}_L{level}"
        expected_level_dir = (
            Path(run_root).expanduser() / case.case_id / level_run_id
        ).resolve()
        level_data = copy.deepcopy(raw_case_data)
        level_mesh, level_mesh_info = _normalize_inherited_mesh(
            raw_case_data.get("mesh"),
            size_mm=size,
            base_element_size_mm=element_size_mm,
        )
        level_data["mesh"] = level_mesh
        level_mesh_fp = mesh_settings_fingerprint(level_mesh)
        model_section = level_data.get("model")
        if isinstance(model_section, dict):
            model_file = model_section.get("file")
            if isinstance(model_file, str) and not Path(model_file).expanduser().is_absolute():
                # level case 位于 run_dir/level_cases，相对 model.file 会解析到错误目录；
                # 改写为解析后的绝对路径，确保仍指向原 case 的模型文件。
                model_section["file"] = str(bundle.model_path)
        level_case_path = level_cases_dir / f"level_{level}.yaml"
        _atomic_write_text(
            level_case_path,
            yaml.safe_dump(level_data, allow_unicode=True, sort_keys=False),
        )
        fingerprint = _level_fingerprint(
            level_data=level_data,
            level_mesh=level_mesh,
            level_mesh_info=level_mesh_info,
            base_mesh=raw_case_data.get("mesh"),
            route_identity=route_identity,
            model_sha256=model_sha256,
            inventory_sha256=inventory_sha256,
        )
        reuse_attempt: dict[str, Any] | None = None
        if reuse_from_path is not None:
            reusable, reuse_reason = _find_reusable_level(
                reuse_from_path, fingerprint
            )
            if reusable is not None:
                reused_trust = _trust_state_of_run_dir(reusable.get("run_dir"))
                runs.append(
                    {
                        "level": level,
                        "size_mm": size,
                        "run_id": level_run_id,
                        "status": "succeeded",
                        "metrics": dict(reusable["metrics"]),
                        "error": None,
                        "mesh_settings": level_mesh_info,
                        "mesh_fingerprint": level_mesh_fp,
                        "quality_status": reused_trust.get("mesh", "unverified"),
                        "numerical_status": reused_trust.get("numerical", "unverified"),
                        "fingerprint": fingerprint,
                        "run_dir": reusable["run_dir"],
                        "reused": True,
                        "reused_from": reusable["run_dir"],
                        "source_run_id": reusable["source_run_id"],
                        "reuse": {
                            "requested": True,
                            "reused": True,
                            "reason": reuse_reason,
                        },
                    }
                )
                continue
            reuse_attempt = {
                "requested": True,
                "reused": False,
                "reason": reuse_reason,
            }
        try:
            outcome = pipeline.run_case(
                level_case_path,
                run_id=level_run_id,
                inventory_path=inv_path,
                run_root=run_root,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                allow_model_default_material=allow_model_default_material,
            )
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            failed_entry: dict[str, Any] = {
                "level": level,
                "size_mm": size,
                "run_id": level_run_id,
                "status": "failed",
                "metrics": {},
                "error": detail,
                "mesh_settings": level_mesh_info,
                "mesh_fingerprint": level_mesh_fp,
                "quality_status": "not_applicable",
                "numerical_status": "unavailable",
                "fingerprint": fingerprint,
                "run_dir": str(expected_level_dir),
                "reused": False,
            }
            if reuse_attempt is not None:
                failed_entry["reuse"] = reuse_attempt
            runs.append(failed_entry)
            status = "failed"
            error = f"档位 L{level} 运行异常: {detail}"
            break
        outcome_run_dir = getattr(outcome, "run_dir", None)
        level_dir_value = (
            str(Path(outcome_run_dir).resolve())
            if outcome_run_dir
            else str(expected_level_dir)
        )
        outcome_trust = getattr(outcome, "trust_state", None)
        if not isinstance(outcome_trust, Mapping):
            outcome_trust = {}
        entry: dict[str, Any] = {
            "level": level,
            "size_mm": size,
            "run_id": level_run_id,
            "status": outcome.status,
            "metrics": dict(outcome.metrics),
            "error": outcome.error,
            "mesh_settings": level_mesh_info,
            "mesh_fingerprint": level_mesh_fp,
            "quality_status": outcome_trust.get("mesh", "unknown"),
            "numerical_status": outcome_trust.get("numerical", "unknown"),
            "fingerprint": fingerprint,
            "run_dir": level_dir_value,
            "reused": False,
        }
        if reuse_attempt is not None:
            entry["reuse"] = reuse_attempt
        runs.append(entry)
        if outcome.status != "succeeded":
            status = "failed"
            error = f"档位 L{level} 运行失败: status={outcome.status!r}"
            if outcome.error:
                error = f"{error}; {outcome.error}"
            break
        marker_error = _write_level_fingerprint_marker(
            outcome_run_dir or expected_level_dir,
            fingerprint=fingerprint,
            run_id=level_run_id,
            level=level,
            size_mm=size,
            case_id=case.case_id,
        )
        if marker_error is not None:
            entry["fingerprint_marker_error"] = marker_error
            warnings.append(
                f"L{level} level_fingerprint_marker_write_failed: {marker_error}"
            )

    expected_level_count = len(resolved_sizes)

    def _level_quality_ok(run: Mapping[str, Any]) -> bool:
        if run.get("status") != "succeeded":
            return False
        if run.get("quality_status") == "failed":
            return False
        if run.get("numerical_status") in ("mismatch", "unavailable"):
            return False
        return True

    quality_failed_runs = [
        run
        for run in runs
        if run.get("status") == "succeeded" and not _level_quality_ok(run)
    ]
    complete = (
        len(runs) == expected_level_count
        and all(run["status"] == "succeeded" for run in runs)
        and not quality_failed_runs
    )
    successful_runs = [run for run in runs if _level_quality_ok(run)]
    completed_levels = [run["level"] for run in successful_runs]
    if quality_failed_runs and not error:
        error = "档位质量/证据状态未通过，不能作为成功数值证据: " + ", ".join(
            f"L{run.get('level')}(mesh={run.get('quality_status')},numerical={run.get('numerical_status')})"
            for run in quality_failed_runs
        )
    metric_names = _common_numeric_metric_names(successful_runs)
    comparisons = _build_comparisons(successful_runs, metric_names)
    partial_pair, partial_relative = _finest_pair_summary(successful_runs, comparisons)
    if complete:
        finest_pair, finest_relative = partial_pair, partial_relative
    else:
        finest_pair, finest_relative = None, None
    legacy_converged: bool | None
    if not complete or finest_relative is None:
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
    if not complete:
        status = "failed"
        converged = None
        error = error or (
            f"收敛研究未完成：仅完成档位 {completed_levels} / 共 {expected_level_count} 档；"
            "以下仅为局部比较，不作收敛判定"
        )
    elif decision_mode == "gci":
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
    peaks = [
        _peak_for_run(run, level=int(run.get("level", index)), size_mm=float(run.get("size_mm", 0.0)))
        for index, run in enumerate(runs, start=1)
    ]
    _attach_peak_distances(peaks)
    result: dict[str, Any] = {
        "schema_version": "1.0",
        "status": status,
        "completion": "complete" if complete else "partial",
        "completed_levels": completed_levels,
        "case_id": case.case_id,
        "run_id": run_id,
        "run_dir": str(run_dir),
        "sizes_mm": resolved_sizes,
        "sizes_source": sizes_source,
        "tolerance": tolerance,
        "factor": factor,
        "factor_used": factor_used,
        "levels_requested": levels_requested,
        "runs": runs,
        "peaks": peaks,
        "peaks_informational": True,
        "metric_names": metric_names,
        "comparisons": comparisons if complete else [],
        "partial_comparisons": [] if complete else comparisons,
        "partial_finest_pair": None if complete else partial_pair,
        "partial_finest_pair_max_relative_change": None if complete else partial_relative,
        "finest_pair": finest_pair,
        "finest_pair_max_relative_change": finest_relative,
        "converged": converged,
        "decision_mode": decision_mode,
        "effective_criterion": decision_mode,
        "criterion": {
            "mode": decision_mode,
            "definition": (
                "gci.grade == pass (Richardson/GCI)"
                if decision_mode == "gci"
                else "finest_pair_max_relative_change <= tolerance"
            ),
            "converged": converged,
            "legacy_converged": legacy_converged,
            "gci_converged": gci_summary.get("gci_converged") if complete else None,
        },
        "legacy_converged": legacy_converged,
        "gci": gci,
        "gci_complete": complete,
        "gci_converged": gci_summary.get("gci_converged") if complete else None,
        "gci_grade": gci_summary.get("grade") if complete else "incomplete",
        # Partial studies only contain local comparisons; top-level GCI summary
        # fields stay None so consumers cannot mistake them for final values.
        "observed_order_p": gci_summary.get("observed_order_p") if complete else None,
        "gci_fine_pct": gci_summary.get("gci_fine_pct") if complete else None,
        "gci_mid_pct": gci_summary.get("gci_mid_pct") if complete else None,
        "asymptotic_ratio": gci_summary.get("asymptotic_ratio") if complete else None,
        "monotonic": gci_summary.get("monotonic") if complete else None,
        "extrapolated_value": gci_summary.get("extrapolated_value") if complete else None,
        "case_sha256": case_sha256,
        "model_sha256": model_sha256,
        "inventory_sha256": inventory_sha256,
        "route_identity": route_identity,
        "warnings": warnings,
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
        "fingerprints": {
            run["run_id"]: run["fingerprint"]
            for run in runs
            if isinstance(run.get("fingerprint"), str)
        },
        "mesh_fingerprints": {
            run["run_id"]: run["mesh_fingerprint"]
            for run in runs
            if isinstance(run.get("mesh_fingerprint"), str)
        },
    }
    if reuse_from_path is not None:
        result["reuse"] = {
            "reuse_from": str(reuse_from_path),
            "allow_reuse": bool(allow_reuse),
            "levels": [
                {
                    "level": run.get("level"),
                    "run_id": run.get("run_id"),
                    "reused": bool(run.get("reused", False)),
                    "reused_from": run.get("reused_from"),
                    "reason": (run.get("reuse") or {}).get("reason"),
                }
                for run in runs
            ],
        }
    _atomic_write_text(report_path, _render_report(result))
    atomic_write_json(result_path, result)
    if study_path is not None:
        from cae_auto.study import register_convergence

        resolved_operator = (
            operator
            or os.environ.get("USERNAME")
            or os.environ.get("USER")
            or "operator"
        )
        registration = register_convergence(
            study_path,
            result,
            case_sha256=case_sha256,
            model_sha256=model_sha256,
            inventory_sha256=inventory_sha256,
            operator=resolved_operator,
        )
        result["study_registration"] = registration
        atomic_write_json(result_path, result)
    return result


__all__ = [
    "DEFAULT_FACTOR",
    "DEFAULT_LEVELS",
    "DEFAULT_TOLERANCE",
    "run_mesh_convergence",
]
