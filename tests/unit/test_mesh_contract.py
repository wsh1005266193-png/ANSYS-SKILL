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


@pytest.mark.parametrize("decision", ["ask", "default"])
def test_non_explicit_decision_rejects_settings(decision: str) -> None:
    with pytest.raises(ValidationError):
        MeshSpec(decision=decision, global_size_mm=1.5)
    with pytest.raises(ValidationError):
        MeshSpec(
            decision=decision,
            refinements=[{"target": "body", "body_indices": [0], "size_mm": 1.0}],
        )


def test_convergence_accepts_template_settings_but_rejects_size_and_gates() -> None:
    spec = MeshSpec(
        decision="convergence",
        growth_rate=1.2,
        capture_curvature=True,
        curvature_normal_angle_deg=30.0,
        element_order="quadratic",
        refinements=[{"target": "body", "body_indices": [0], "size_mm": 1.0}],
    )
    assert spec.decision == "convergence"
    assert len(spec.refinements) == 1
    with pytest.raises(ValidationError):
        MeshSpec(decision="convergence", global_size_mm=1.5)
    with pytest.raises(ValidationError):
        MeshSpec(decision="convergence", quality_gates={"min_element_quality": 0.3})
    with pytest.raises(ValidationError):
        MeshSpec(decision="convergence", quality_profile="thermal_solid")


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


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("min_element_quality", 1.5),
        ("min_element_quality", -0.1),
        ("min_average_element_quality", 1.01),
        ("min_average_element_quality", -0.01),
        ("max_skewness", 1.5),
        ("max_skewness", -0.01),
        ("max_aspect_ratio", 0.99),
        ("max_jacobian_ratio", 0.0),
    ],
)
def test_quality_gates_out_of_range_rejected(key: str, bad: float) -> None:
    with pytest.raises(ValidationError) as exc_info:
        MeshSpec(decision="explicit", quality_gates={key: bad})
    message = str(exc_info.value)
    assert key in message
    assert "范围" in message
    assert repr(bad) in message


@pytest.mark.parametrize("key", [
    "min_element_quality",
    "min_average_element_quality",
    "max_skewness",
    "max_aspect_ratio",
    "max_jacobian_ratio",
])
@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_quality_gates_non_finite_rejected(key: str, bad: float) -> None:
    with pytest.raises(ValidationError) as exc_info:
        MeshSpec(decision="explicit", quality_gates={key: bad})
    message = str(exc_info.value)
    assert key in message
    assert "finite" in message or "有限" in message


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("min_element_quality", True),
        ("max_skewness", "0.5"),
        ("max_aspect_ratio", "2.0"),
        ("max_jacobian_ratio", None),
    ],
)
def test_quality_gates_wrong_type_rejected(key: str, bad: object) -> None:
    with pytest.raises(ValidationError) as exc_info:
        MeshSpec(decision="explicit", quality_gates={key: bad})
    assert key in str(exc_info.value)


@pytest.mark.parametrize("key", ["min_element_quality", "min_average_element_quality", "max_skewness"])
@pytest.mark.parametrize("value", [0.0, 1.0, 0, 1])
def test_quality_gates_unit_interval_boundaries_accepted(key: str, value: float) -> None:
    spec = MeshSpec(decision="explicit", quality_gates={key: value})
    assert spec.quality_gates[key] == value


@pytest.mark.parametrize("key", ["max_aspect_ratio", "max_jacobian_ratio"])
@pytest.mark.parametrize("value", [1.0, 1, 2.5])
def test_quality_gates_lower_bound_and_above_accepted(key: str, value: float) -> None:
    spec = MeshSpec(decision="explicit", quality_gates={key: value})
    assert spec.quality_gates[key] == value


def test_quality_gates_nonempty_flag_requires_bool() -> None:
    assert MeshSpec(
        decision="explicit", quality_gates={"require_mesh_nonempty": True}
    ).quality_gates["require_mesh_nonempty"] is True
    assert MeshSpec(
        decision="explicit", quality_gates={"require_mesh_nonempty": False}
    ).quality_gates["require_mesh_nonempty"] is False
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", quality_gates={"require_mesh_nonempty": "true"})


@pytest.mark.parametrize(
    "kwargs",
    [
        {"curvature_normal_angle_deg": 30.0},
        {"capture_curvature": False, "curvature_normal_angle_deg": 30.0},
    ],
)
def test_curvature_angle_requires_capture_curvature(kwargs: dict) -> None:
    with pytest.raises(ValidationError) as exc_info:
        MeshSpec(decision="explicit", **kwargs)
    message = str(exc_info.value)
    assert "curvature_normal_angle_deg" in message
    assert "capture_curvature: true" in message


def test_curvature_capture_true_with_angle_accepted() -> None:
    spec = MeshSpec(
        decision="explicit", capture_curvature=True, curvature_normal_angle_deg=30.0
    )
    assert spec.capture_curvature is True
    assert spec.curvature_normal_angle_deg == 30.0


def test_capture_curvature_false_without_angle_accepted() -> None:
    spec = MeshSpec(decision="explicit", capture_curvature=False)
    assert spec.capture_curvature is False
    assert spec.curvature_normal_angle_deg is None


def test_growth_rate_and_angle_bounds() -> None:
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", growth_rate=0.5)
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", growth_rate=6.0)
    with pytest.raises(ValidationError):
        MeshSpec(
            decision="explicit", capture_curvature=True, curvature_normal_angle_deg=180.0
        )
    with pytest.raises(ValidationError):
        MeshSpec(
            decision="explicit", capture_curvature=True, curvature_normal_angle_deg=0.0
        )
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", global_size_mm=0.0)


def test_quality_profile_explicit_only() -> None:
    spec = MeshSpec(decision="explicit", quality_profile="thermal_solid")
    assert spec.quality_profile == "thermal_solid"
    spec2 = MeshSpec(decision="explicit", quality_profile="structural")
    assert spec2.quality_profile == "structural"
    with pytest.raises(ValidationError):
        MeshSpec(decision="explicit", quality_profile="fluid")
    for decision in ("ask", "default"):
        with pytest.raises(ValidationError):
            MeshSpec(decision=decision, quality_profile="thermal_solid")
