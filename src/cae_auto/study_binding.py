"""Study binding / geometry gate validation for plan and run-case (B-03).

Standalone runs are explicit (``geometry_gate=standalone``); study-bound runs
must pass the geometry gate, final model SHA, inventory SHA/model binding and
record their source/scope so old conclusions cannot be silently reused.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from cae_auto._utils import sha256_file

GATE_PASSED = "passed"
GATE_STANDALONE = "standalone"
GATE_STALE = "stale"
GATE_FAILED = "failed"


def _load_study_json(study_dir: str | Path) -> tuple[Path, dict[str, Any]]:
    directory = Path(study_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"study 目录不存在: {directory}")
    path = directory / "study.json"
    if not path.is_file():
        raise FileNotFoundError(f"study.json 不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"study.json 无法解析: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"study.json 顶层必须是 JSON 对象: {path}")
    return directory, data


def standalone_binding(model_path: str | Path, *, reason: str | None = None) -> dict[str, Any]:
    bypass = (
        reason
        or "未指定 --study：没有 study geometry_gate 验证，按 standalone 探索运行处理"
    )
    return {
        "mode": "standalone",
        "geometry_gate": GATE_STANDALONE,
        "study_id": None,
        "study_dir": None,
        "model_source": str(Path(model_path).expanduser().resolve()),
        "bypass_reason": bypass,
        "scope": "exploratory_only",
        "case_baseline": "unknown",
        "hashes": {},
        "stale_reasons": [],
        "warnings": [
            "standalone 运行只能产生探索级结论；显式确认几何方法/来源/适用范围后最多有限采用，不能正式采用"
        ],
        "required_confirmations": ["standalone_geometry_confirmed"],
    }


def evaluate_study_binding(
    study_dir: str | Path,
    *,
    model_path: str | Path,
    inventory_path: str | Path,
    case_path: str | Path,
    model_sha256: str,
    inventory_sha256: str,
    case_sha256: str,
    inventory_model_sha256: str | None = None,
) -> dict[str, Any]:
    """Validate a study-bound run and return a manifest/plan binding record.

    Raises ValueError for stale/failed geometry gate; callers translate into
    CLI blocker/error output.
    """
    directory, study = _load_study_json(study_dir)
    study_id = study.get("study_id")
    geometry_gate = study.get("geometry_gate")
    stale_reasons: list[str] = []
    failed_reasons: list[str] = []
    warnings: list[str] = []
    if not isinstance(geometry_gate, Mapping) or not geometry_gate:
        failed_reasons.append("geometry_gate_missing")
    else:
        decision = geometry_gate.get("decision")
        if decision not in ("skip", "optimize"):
            failed_reasons.append(f"geometry_gate_decision_invalid:{decision!r}")
        status = geometry_gate.get("status")
        if status in ("failed", "rejected", "error"):
            failed_reasons.append(f"geometry_gate_status:{status}")
        elif decision == "optimize" and status == "partial":
            warnings.append("geometry_optimization_partial：优化几何为 partial 结果，需人工复核残留特征")
        elif decision == "optimize" and status not in (None, "succeeded"):
            failed_reasons.append(f"geometry_gate_status:{status}")
    model_info = study.get("model") if isinstance(study.get("model"), Mapping) else {}
    final = model_info.get("final") if isinstance(model_info.get("final"), Mapping) else {}
    recorded_final = final.get("sha256")
    expected_model_sha = (
        str(recorded_final).strip().lower() if isinstance(recorded_final, str) else None
    )
    if not expected_model_sha:
        failed_reasons.append("study_final_model_sha256_missing")
    current_model = str(model_sha256).strip().lower()
    if expected_model_sha and current_model != expected_model_sha:
        stale_reasons.append("final_model_sha256_mismatch")
    inventory_info = study.get("inventory") if isinstance(study.get("inventory"), Mapping) else {}
    recorded_inventory = inventory_info.get("sha256")
    expected_inventory_sha = (
        str(recorded_inventory).strip().lower()
        if isinstance(recorded_inventory, str) and recorded_inventory.strip()
        else None
    )
    if expected_inventory_sha is None:
        failed_reasons.append("study_inventory_sha256_missing")
    elif str(inventory_sha256).strip().lower() != expected_inventory_sha:
        stale_reasons.append("inventory_sha256_mismatch")
    bound_model = inventory_info.get("model_sha256")
    if isinstance(bound_model, str) and bound_model.strip():
        if bound_model.strip().lower() != current_model:
            stale_reasons.append("inventory_model_sha256_mismatch")
    elif isinstance(inventory_model_sha256, str) and inventory_model_sha256.strip():
        if inventory_model_sha256.strip().lower() != current_model:
            stale_reasons.append("inventory_model_sha256_mismatch")
    case_info = study.get("case") if isinstance(study.get("case"), Mapping) else {}
    baseline_case = case_info.get("confirmed_sha256") or case_info.get("sha256")
    if isinstance(baseline_case, str) and baseline_case.strip():
        case_baseline = (
            "confirmed"
            if baseline_case.strip().lower() == str(case_sha256).strip().lower()
            else "draft"
        )
        if case_baseline == "draft":
            warnings.append("case_changed_vs_study_baseline：case 相对 study 确认基线为草稿状态（允许运行，运行后需重新确认）")
    else:
        case_baseline = "unknown"

    if failed_reasons:
        gate = GATE_FAILED
    elif stale_reasons:
        gate = GATE_STALE
    else:
        gate = GATE_PASSED
    record: dict[str, Any] = {
        "mode": "study",
        "geometry_gate": gate,
        "study_id": study_id,
        "study_dir": str(directory),
        "model_source": str(Path(model_path).expanduser().resolve()),
        "bypass_reason": None,
        "scope": "study_bound",
        "case_baseline": case_baseline,
        "hashes": {
            "model_sha256": current_model,
            "inventory_sha256": str(inventory_sha256).strip().lower(),
            "case_sha256": str(case_sha256).strip().lower(),
            "study_model_sha256": expected_model_sha,
            "study_inventory_sha256": expected_inventory_sha,
            "study_case_sha256": (
                str(baseline_case).strip().lower() if isinstance(baseline_case, str) else None
            ),
        },
        "stale_reasons": stale_reasons,
        "failed_reasons": failed_reasons,
        "warnings": warnings,
        "required_confirmations": [],
    }
    if gate != GATE_PASSED:
        detail = ", ".join([*failed_reasons, *stale_reasons]) or "geometry_gate_unverified"
        prefix = "geometry_gate_failed" if gate == GATE_FAILED else "geometry_gate_stale"
        raise ValueError(f"{prefix}: {detail}（study={directory}）")
    return record


__all__ = [
    "GATE_PASSED",
    "GATE_STANDALONE",
    "GATE_STALE",
    "GATE_FAILED",
    "standalone_binding",
    "evaluate_study_binding",
]
