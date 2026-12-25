"""Pure retry-decision policy for mesh generation/quality failures (P1-5).

IMPORTANT (P2-1): this module is NOT wired into any runner yet.  Neither
:func:`plan_retry` nor :func:`summarize_attempt` is called by the structural or
thermal runners; the mesh commands perform a single attempt.  The functions
only decide the next single-variable action so tests can lock the policy
without launching ANSYS.  Hard/explicit user controls are never auto-modified.

The former unused ``gate_mode`` parameter was removed: when retry orchestration
is wired in, strict/balanced-specific policy should be designed together with
the runner gate outcome rather than carried as a dead argument.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

METHOD_FALLBACK_LADDER = (
    "sweep",
    "multi_zone",
    "hex_dominant",
    "tetra_patch_conforming",
    "automatic",
)


def plan_retry(
    *,
    failure_kind: str,
    attempt_index: int,
    max_retries: int = 2,
    auto_mode: bool = False,
    explicit_hard_controls: bool = False,
    current_method: str = "program_controlled",
    mesh_optimization: bool = False,
    tried_actions: Sequence[str] = (),
    global_size_mm: float | None = None,
) -> dict[str, Any] | None:
    """Return the next single-variable retry action, or None to stop.

    ``failure_kind`` is ``"generation"`` or ``"quality"``. Retries only happen
    for automatic/suggestion policies; explicit hard settings or explicit
    methods fail as-is. At most ``max_retries`` attempts are allowed.
    """
    if failure_kind not in ("generation", "quality"):
        raise ValueError(f"failure_kind 必须是 generation 或 quality，实际 {failure_kind!r}")
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or max_retries < 0:
        raise ValueError(f"max_retries 必须是非负整数，实际 {max_retries!r}")
    if isinstance(attempt_index, bool) or not isinstance(attempt_index, int) or attempt_index < 0:
        raise ValueError(f"attempt_index 必须是非负整数，实际 {attempt_index!r}")
    if attempt_index >= max_retries:
        return None
    if not auto_mode or explicit_hard_controls:
        return None
    tried = set(str(item) for item in tried_actions)

    if failure_kind == "generation":
        if current_method in METHOD_FALLBACK_LADDER:
            position = METHOD_FALLBACK_LADDER.index(current_method)
            candidates = METHOD_FALLBACK_LADDER[position + 1 :]
        else:
            candidates = METHOD_FALLBACK_LADDER
        for candidate in candidates:
            action_name = "switch_method:" + candidate
            if action_name not in tried:
                return {
                    "action": "switch_method",
                    "params": {"method": candidate, "previous_method": current_method},
                    "action_key": action_name,
                    "attempt": attempt_index + 1,
                    "reason": f"generation failed with method={current_method!r}; fallback to {candidate}",
                }
        return None

    # quality failure: single-variable retry, never relax thresholds
    if not mesh_optimization and "enable_mesh_optimization" not in tried:
        return {
            "action": "enable_mesh_optimization",
            "params": {"mesh_optimization": True, "target_quality": 0.3},
            "action_key": "enable_mesh_optimization",
            "attempt": attempt_index + 1,
            "reason": "quality gate failed; opt-in MeshOptimization/TargetQuality=0.3 (experimental)",
        }
    if "scale_sizes:0.8" not in tried and global_size_mm is not None:
        return {
            "action": "scale_sizes",
            "params": {"factor": 0.8, "global_size_mm": float(global_size_mm) * 0.8},
            "action_key": "scale_sizes:0.8",
            "attempt": attempt_index + 1,
            "reason": "quality gate failed; refine sizes by 0.8 (original thresholds kept)",
        }
    return None


def summarize_attempt(attempt: Mapping[str, Any]) -> dict[str, Any]:
    """Extract a stable attempt-audit record (no nested result dump)."""
    return {
        "attempt": attempt.get("attempt"),
        "action": attempt.get("action"),
        "params": dict(attempt.get("params") or {}),
        "reason": attempt.get("reason"),
        "result_status": attempt.get("result_status"),
    }


__all__ = ["METHOD_FALLBACK_LADDER", "plan_retry", "summarize_attempt"]
