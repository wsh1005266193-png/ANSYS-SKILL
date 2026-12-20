"""v0.9.1 契约：case 级 mesh 块（门 2）与局部加密/质量门槛字段校验。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cae_auto.contract.models import MeshSpec


def test_mesh_defaults_to_ask() -> None:
    spec = MeshSpec()
    assert spec.decision == "ask"
    assert spec.refinements == []
    assert spec.quality_gates == {}
    assert spec.global_size_mm is None


def test_default_decision_without_settings_ok() -> None:
    spec = MeshSpec(decision="default")
    assert spec.decision == "default"


@pytest.mark.parametrize("decision", ["ask", "default", "convergence"])
def test_non_explicit_decision_rejects_settings(decision: str) -> None:
    with pytest.raises(ValidationError):
        MeshSpec(decision=decision, global_size_mm=1.5)
    with pytest.raises(ValidationError):
        MeshSpec(
            decision=decision,
            refinements=[{"target": "body", "body_indices": [0], "size_mm": 1.0}],
        )


def test_explicit_accepts_full_settings() -> None:
    spec = MeshSpec(
        decision="explicit",
        global_size_mm=1.5,
        growth_rate=1.3,
        capture_curvature=True,
        curvature_normal_angle_deg=30.0,
        element_order="quadratic",
        refinements=[
            {"target": "body", "body_indices": [0], "size_mm": 1.0},
            {"target": "face", "face_ids": [3, 4], "size_mm": 0.8, "behavior": "hard"},
        ],
        quality_gates={"min_element_quality": 0.3, "require_mesh_nonempty": True},
    )
    assert len(spec.refinements) == 2
    assert spec.refinements[1].behavior == "hard"


def test_explicit_alone_is_ok() -> None:
    spec = MeshSpec(decision="explicit")
    assert spec.decision == "explicit"


def test_refinement_target_rules() -> None:
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", refinements=[{"target": "body", "size_mm": 1.0}])
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", refinements=[{"target": "face", "size_mm": 1.0}])
    with pytest.raises(ValidationError):
        MeshSpec(
            decision="explicit",
            refinements=[
                {
                    "target": "body",
                    "body_indices": [0],
                    "face_ids": [1],
                    "size_mm": 1.0,
                }
            ],
        )
    with pytest.raises(ValidationError):
        MeshSpec(
            decision="explicit",
            refinements=[{"target": "body", "body_indices": [-1], "size_mm": 1.0}],
        )
    with pytest.raises(ValidationError):
        MeshSpec(
            decision="explicit",
            refinements=[{"target": "face", "face_ids": [0], "size_mm": 1.0}],
        )
    with pytest.raises(ValidationError):
        MeshSpec(
            decision="explicit",
            refinements=[{"target": "body", "body_indices": [0, 0], "size_mm": 1.0}],
        )


def test_quality_gates_keys_and_types_validated() -> None:
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", quality_gates={"bogus": 1.0})
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", quality_gates={"require_mesh_nonempty": 1.0})
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", quality_gates={"min_element_quality": True})


def test_quality_gates_numeric_bounds_checked_by_consumer_not_contract() -> None:
    # 契约只查键与类型（bool/数值）；具体 0..1、>=1 的域限制由 meshing 的
    # validate_quality_gates/merge_quality_gates 在评估时执行。
    spec = MeshSpec(decision="explicit", quality_gates={"max_skewness": 0.85})
    assert spec.quality_gates["max_skewness"] == 0.85


def test_growth_rate_and_angle_bounds() -> None:
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", growth_rate=0.5)
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", growth_rate=6.0)
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", curvature_normal_angle_deg=180.0)
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", global_size_mm=0.0)
