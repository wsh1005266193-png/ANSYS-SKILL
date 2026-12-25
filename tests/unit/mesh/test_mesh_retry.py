from __future__ import annotations

import pytest

from cae_auto.meshing.common.retry import METHOD_FALLBACK_LADDER, plan_retry, summarize_attempt


def test_no_retry_by_default_or_when_explicit_hard() -> None:
    assert plan_retry(failure_kind="quality", attempt_index=0, max_retries=2) is None
    assert (
        plan_retry(
            failure_kind="quality",
            attempt_index=0,
            auto_mode=True,
            explicit_hard_controls=True,
        )
        is None
    )
    assert plan_retry(failure_kind="quality", attempt_index=2, max_retries=2, auto_mode=True) is None


def test_generation_failure_follows_method_ladder() -> None:
    action = plan_retry(
        failure_kind="generation",
        attempt_index=0,
        auto_mode=True,
        current_method="sweep",
    )
    assert action is not None
    assert action["action"] == "switch_method"
    assert action["params"]["method"] == "multi_zone"
    assert action["action_key"] == "switch_method:multi_zone"

    action2 = plan_retry(
        failure_kind="generation",
        attempt_index=1,
        auto_mode=True,
        current_method="multi_zone",
    )
    assert action2["params"]["method"] == "hex_dominant"
    no_more = plan_retry(
        failure_kind="generation",
        attempt_index=0,
        auto_mode=True,
        current_method="automatic",
    )
    assert no_more is None
    assert METHOD_FALLBACK_LADDER[0] == "sweep" and METHOD_FALLBACK_LADDER[-1] == "automatic"


def test_quality_failure_single_variable_and_respects_tried_actions() -> None:
    action = plan_retry(failure_kind="quality", attempt_index=0, auto_mode=True)
    assert action["action"] == "enable_mesh_optimization"
    assert action["params"]["target_quality"] == 0.3
    nxt = plan_retry(
        failure_kind="quality",
        attempt_index=1,
        auto_mode=True,
        global_size_mm=2.0,
        tried_actions=("enable_mesh_optimization",),
    )
    assert nxt["action"] == "scale_sizes"
    assert nxt["params"]["factor"] == 0.8
    assert nxt["params"]["global_size_mm"] == pytest.approx(1.6)
    none = plan_retry(
        failure_kind="quality",
        attempt_index=2,
        auto_mode=True,
        global_size_mm=2.0,
        tried_actions=("enable_mesh_optimization", "scale_sizes:0.8"),
    )
    assert none is None


def test_invalid_inputs_and_summary() -> None:
    with pytest.raises(ValueError):
        plan_retry(failure_kind="boom", attempt_index=0)
    with pytest.raises(ValueError):
        plan_retry(failure_kind="quality", attempt_index=-1, max_retries=2)
    attempt = {
        "attempt": 1,
        "action": "scale_sizes",
        "params": {"factor": 0.8},
        "reason": "x",
        "result_status": "quality_failed",
        "extra": "ignored",
    }
    summary = summarize_attempt(attempt)
    assert summary == {
        "attempt": 1,
        "action": "scale_sizes",
        "params": {"factor": 0.8},
        "reason": "x",
        "result_status": "quality_failed",
    }


def test_unused_gate_mode_parameter_removed_and_policy_stays_unwired() -> None:
    import inspect

    from cae_auto.meshing.common import retry

    assert "gate_mode" not in inspect.signature(plan_retry).parameters
    with pytest.raises(TypeError):
        plan_retry(  # type: ignore[call-arg]
            failure_kind="quality", attempt_index=0, auto_mode=True, gate_mode="strict"
        )
    assert "NOT wired" in (retry.__doc__ or "")
