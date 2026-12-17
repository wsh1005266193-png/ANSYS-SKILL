"""Focused offline tests for the contract-driven gravity/multi-force/pressure resolver."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from cae_auto.ansys import (
    ForceLoad,
    GravityLoad,
    PressureLoad,
    expected_gravity_body_force_N,
    expected_support_reaction_N,
    render_mechanical_static_loads_setup,
    sum_force_vectors_N,
)
from cae_auto.ansys.mechanical_static_loads import gravity_components_for_act
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    BodyIdsRule,
    BodyNameRule,
    BoltSpec,
    FaceIdsRule,
    ForceLoad as ForceSpec,
    GravitySpec,
    HeatSource,
    MaterialSpec,
    MomentLoad as MomentSpec,
    PressureLoad as PressureSpec,
    PsdPoint,
    RandomVibrationSpec,
    ShockSrsSpec,
    SrsPoint,
    StructuralProperties,
    ThermalSpec,
)
from cae_auto.planning import (
    MissingExplicitMaterialProperties,
    MissingSelectionRule,
    SelectionResolutionError,
    UnsupportedStaticScope,
)
from cae_auto.planning.static_loads_resolver import (
    InvalidStaticLoadValue,
    ResolvedStaticLoadsCase,
    build_static_loads_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_loads_case"
PROPS = StructuralProperties(
    youngs_modulus_Pa=200.0e9, poisson_ratio=0.3, density_kg_m3=7850.0
)


@pytest.fixture(scope="module")
def case():
    return load_case_file(CASE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def _resolve(case, inventory, *, element_size_mm: float = 2.0, result_prefix: str = "static_loads"):
    return build_static_loads_setup_from_case(
        case, inventory, element_size_mm=element_size_mm, result_prefix=result_prefix
    )


def _with_loads(case, loads):
    return case.model_copy(update={"loads": list(loads)})


def _with_rules(case, **replacements):
    rules = dict(case.selection_rules)
    for selector, rule in replacements.items():
        if rule is None:
            rules.pop(selector)
        else:
            rules[selector] = rule
    return case.model_copy(update={"selection_rules": rules})


# ---------------------------------------------------------------------------
# Real fixture resolution
# ---------------------------------------------------------------------------


def test_real_fixture_resolves_expected_setup(case, inventory) -> None:
    resolved = _resolve(case, inventory, result_prefix="case_loads")
    assert isinstance(resolved, ResolvedStaticLoadsCase)
    setup = resolved.setup
    assert resolved.active_body_ids == (1,)
    assert setup.active_body_indices == (1,)
    assert setup.fixed_face_ids == (368,)
    assert setup.forces == (
        ForceLoad(face_ids=(362,), vector_N=(0.0, 40.0, 0.0)),
        ForceLoad(face_ids=(362,), vector_N=(0.0, 60.0, 0.0)),
    )
    assert setup.pressures == (PressureLoad(face_ids=(361,), magnitude_Pa=20000.0),)
    assert setup.gravity == GravityLoad(acceleration_m_s2=9.80665, direction=(0.0, -1.0, 0.0))
    assert setup.element_size_mm == 2.0
    assert setup.result_prefix == "case_loads"
    assert setup.suppress_inactive_bodies is True
    assert setup.material is not None
    assert setup.material.label == "STEEL-LIKE-200GPA"
    assert setup.material.youngs_modulus_Pa == 200.0e9
    assert setup.material.poisson_ratio == 0.3
    assert setup.material.density_kg_m3 == 7850.0


def test_default_element_size_required_and_default_prefix(case, inventory) -> None:
    resolved = build_static_loads_setup_from_case(case, inventory, element_size_mm=1.25)
    assert resolved.setup.element_size_mm == 1.25
    assert resolved.setup.result_prefix == "static_loads"


def test_audits_record_material_fixed_two_forces_pressure(case, inventory) -> None:
    resolved = _resolve(case, inventory)
    assert [a.selector for a in resolved.audits] == [
        "body:beam",
        "face:F_fixed",
        "face:F_tip",
        "face:F_tip",
        "face:F_pressure",
    ]
    assert resolved.audits[0].resolved_ids == (1,)
    assert resolved.audits[0].mode == "body_ids"
    fixed = resolved.audits[1]
    assert fixed.resolved_ids == (368,)
    assert fixed.detail["axis"] == "X"
    assert fixed.detail["side"] == "min"
    for tip in resolved.audits[2:4]:
        assert tip.resolved_ids == (362,)
        assert tip.detail["axis"] == "X"
        assert tip.detail["side"] == "max"
        assert tip.detail["extreme_raw"] == pytest.approx(0.0)
    pressure = resolved.audits[4]
    assert pressure.resolved_ids == (361,)
    assert pressure.detail["axis"] == "Z"
    assert pressure.detail["side"] == "max"
    assert pressure.detail["extreme_raw"] == pytest.approx(12.5)
    assert pressure.candidate_count == 66


# ---------------------------------------------------------------------------
# Gravity semantics (physical pull direction; ACT stores negated raw fields)
# ---------------------------------------------------------------------------


def test_gravity_keeps_physical_pull_semantics_and_act_inversion(case, inventory) -> None:
    resolved = _resolve(case, inventory)
    gravity = resolved.setup.gravity
    assert gravity is not None
    assert gravity.direction == (0.0, -1.0, 0.0)  # physical pull direction, not pre-negated
    assert gravity.acceleration_vector_m_s2() == pytest.approx((0.0, -9.80665, 0.0))
    # Live v252 g01/g02/g05: raw EarthGravity fields store the negated physical vector.
    assert gravity_components_for_act(gravity) == pytest.approx((0.0, 9.80665, 0.0))
    body_force = expected_gravity_body_force_N(0.033166249994815732, gravity)
    assert body_force == pytest.approx((0.0, -0.033166249994815732 * 9.80665, 0.0), abs=1e-15)
    script = render_mechanical_static_loads_setup(resolved.setup)
    assert "GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]" in script


def test_gravity_non_unit_direction_is_normalized_by_gravity_load(case, inventory) -> None:
    c = case.model_copy(
        update={"gravity": GravitySpec(direction=(0.0, -3.0, 4.0), acceleration_m_s2=10.0)}
    )
    gravity = _resolve(c, inventory).setup.gravity
    assert gravity is not None
    assert gravity.direction == (0.0, -3.0, 4.0)
    assert gravity.acceleration_vector_m_s2() == pytest.approx((0.0, -6.0, 8.0))
    assert gravity_components_for_act(gravity) == pytest.approx((0.0, 6.0, -8.0))


def test_gravity_scaling_acceleration_magnitude(case, inventory) -> None:
    c = case.model_copy(
        update={"gravity": GravitySpec(direction=(1.0, 2.0, 2.0), acceleration_m_s2=5.0)}
    )
    gravity = _resolve(c, inventory).setup.gravity
    assert gravity is not None
    assert gravity.acceleration_vector_m_s2() == pytest.approx((5.0 / 3.0, 10.0 / 3.0, 10.0 / 3.0))


# ---------------------------------------------------------------------------
# Load-count combinations
# ---------------------------------------------------------------------------


def test_gravity_only_case_supported(case, inventory) -> None:
    resolved = _resolve(_with_loads(case, []), inventory)
    assert resolved.setup.gravity is not None
    assert resolved.setup.forces == ()
    assert resolved.setup.pressures == ()
    assert [a.selector for a in resolved.audits] == ["body:beam", "face:F_fixed"]


def test_zero_forces_with_gravity_and_pressure_supported(case, inventory) -> None:
    resolved = _resolve(_with_loads(case, [case.loads[2]]), inventory)
    assert resolved.setup.gravity is not None
    assert resolved.setup.forces == ()
    assert len(resolved.setup.pressures) == 1
    assert [a.selector for a in resolved.audits] == [
        "body:beam",
        "face:F_fixed",
        "face:F_pressure",
    ]


def test_pressure_only_case_supported_without_gravity(case, inventory) -> None:
    c = _with_loads(case, [case.loads[2]]).model_copy(update={"gravity": None})
    resolved = _resolve(c, inventory)
    assert resolved.setup.gravity is None
    assert resolved.setup.forces == ()
    assert resolved.setup.pressures == (PressureLoad(face_ids=(361,), magnitude_Pa=20000.0),)


def test_multiple_forces_on_different_resolved_targets(case, inventory) -> None:
    loads = [
        ForceSpec(type="force", target="face:F_tip", vector_N=(5.0, 0.0, 0.0)),
        ForceSpec(type="force", target="face:F_pressure", vector_N=(0.0, 0.0, -7.5)),
    ]
    c = _with_loads(case, loads).model_copy(update={"gravity": None})
    resolved = _resolve(c, inventory)
    assert resolved.setup.gravity is None
    assert resolved.setup.forces == (
        ForceLoad(face_ids=(362,), vector_N=(5.0, 0.0, 0.0)),
        ForceLoad(face_ids=(361,), vector_N=(0.0, 0.0, -7.5)),
    )
    assert resolved.setup.pressures == ()
    assert [a.resolved_ids for a in resolved.audits] == [(1,), (368,), (362,), (361,)]


def test_two_forces_on_same_face_are_not_merged(case, inventory) -> None:
    resolved = _resolve(case, inventory)
    assert len(resolved.setup.forces) == 2
    assert [f.face_ids for f in resolved.setup.forces] == [(362,), (362,)]
    assert sum_force_vectors_N(resolved.setup.forces) == (0.0, 100.0, 0.0)


def test_multiple_pressures_preserve_order_and_values(case, inventory) -> None:
    loads = [
        case.loads[2],
        PressureSpec(type="pressure", target="face:F_fixed", value_Pa=12.5),
        PressureSpec(type="pressure", target="face:F_pressure", value_Pa=0.25),
    ]
    c = _with_loads(case, loads).model_copy(update={"gravity": None})
    resolved = _resolve(c, inventory)
    assert resolved.setup.pressures == (
        PressureLoad(face_ids=(361,), magnitude_Pa=20000.0),
        PressureLoad(face_ids=(368,), magnitude_Pa=12.5),
        PressureLoad(face_ids=(361,), magnitude_Pa=0.25),
    )
    assert [a.selector for a in resolved.audits[2:]] == [
        "face:F_pressure",
        "face:F_fixed",
        "face:F_pressure",
    ]


def test_no_loads_and_no_gravity_rejected(case, inventory) -> None:
    c = _with_loads(case, []).model_copy(update={"gravity": None})
    with pytest.raises(UnsupportedStaticScope, match="至少需要 gravity / force / pressure"):
        _resolve(c, inventory)


# ---------------------------------------------------------------------------
# Pressure values and unsupported load types
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_value", [0.0, -1.0e-9, -20000.0])
def test_non_positive_pressure_rejected(case, inventory, bad_value) -> None:
    bad = PressureSpec(type="pressure", target="face:F_pressure", value_Pa=bad_value)
    with pytest.raises(InvalidStaticLoadValue, match="有限正数"):
        _resolve(_with_loads(case, [bad]), inventory)


def test_moment_load_rejected_explicitly(case, inventory) -> None:
    moment = MomentSpec(type="moment", target="face:F_tip", vector_Nm=(0.0, 0.0, 10.0))
    with pytest.raises(UnsupportedStaticScope, match="moment"):
        _resolve(_with_loads(case, [moment]), inventory)


def test_valid_pressure_values_are_float_coerced(case, inventory) -> None:
    p = PressureSpec(type="pressure", target="face:F_pressure", value_Pa=7)
    c = _with_loads(case, [p]).model_copy(update={"gravity": None})
    resolved = _resolve(c, inventory)
    pressure = resolved.setup.pressures[0]
    assert isinstance(pressure.magnitude_Pa, float)
    assert pressure.magnitude_Pa == 7.0


# ---------------------------------------------------------------------------
# Supports and materials
# ---------------------------------------------------------------------------


def test_multiple_supports_rejected(case, inventory) -> None:
    c = case.model_copy(update={"supports": [case.supports[0], case.supports[0]]})
    with pytest.raises(UnsupportedStaticScope, match="一个固定支撑"):
        _resolve(c, inventory)


def test_missing_fixed_support_rejected(case, inventory) -> None:
    c = case.model_copy(update={"supports": []})
    with pytest.raises(UnsupportedStaticScope, match="一个固定支撑"):
        _resolve(c, inventory)


def test_multi_material_rejected(case, inventory) -> None:
    mats = [
        MaterialSpec(target="body:beam", grade="STEEL-A", properties=PROPS),
        MaterialSpec(target="body:beam", grade="STEEL-B", properties=PROPS),
    ]
    c = case.model_copy(update={"materials": mats})
    with pytest.raises(UnsupportedStaticScope, match="单材料"):
        _resolve(c, inventory)


def test_grade_only_material_rejected(case, inventory) -> None:
    c = case.model_copy(
        update={"materials": [MaterialSpec(target="body:beam", grade="STEEL-LIKE-200GPA")]}
    )
    with pytest.raises(MissingExplicitMaterialProperties, match="properties"):
        _resolve(c, inventory)


@pytest.mark.parametrize(
    ("field", "value", "token"),
    [
        (
            "thermal",
            ThermalSpec(sources=[HeatSource(target="body:beam", power_W=10.0)]),
            "thermal",
        ),
        ("bolts", [BoltSpec(id="B1", position_mm=(0.0, 0.0, 0.0))], "bolts"),
        (
            "random_vibration",
            RandomVibrationSpec(
                direction="Z",
                psd=[
                    PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.01),
                    PsdPoint(frequency_Hz=100.0, psd_g2_Hz=0.001),
                ],
            ),
            "random_vibration",
        ),
        (
            "shock",
            ShockSrsSpec(
                kind="srs",
                direction="Z",
                spectrum=[
                    SrsPoint(frequency_Hz=10.0, acceleration_g=1.0),
                    SrsPoint(frequency_Hz=100.0, acceleration_g=10.0),
                ],
            ),
            "shock",
        ),
    ],
)
def test_non_static_scopes_rejected_explicitly(case, inventory, field, value, token) -> None:
    c = case.model_copy(update={field: value})
    with pytest.raises(UnsupportedStaticScope, match=token):
        _resolve(c, inventory)


def test_all_unsupported_scopes_listed_together(case, inventory) -> None:
    c = case.model_copy(
        update={
            "thermal": ThermalSpec(sources=[HeatSource(target="body:beam", power_W=10.0)]),
            "bolts": [BoltSpec(id="B1", position_mm=(0.0, 0.0, 0.0))],
            "random_vibration": RandomVibrationSpec(
                direction="Z",
                psd=[
                    PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.01),
                    PsdPoint(frequency_Hz=100.0, psd_g2_Hz=0.001),
                ],
            ),
        }
    )
    with pytest.raises(UnsupportedStaticScope) as excinfo:
        _resolve(c, inventory)
    message = str(excinfo.value)
    assert "thermal" in message and "bolts" in message and "random_vibration" in message


# ---------------------------------------------------------------------------
# Selection rule failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("selector", ["body:beam", "face:F_fixed", "face:F_tip", "face:F_pressure"])
def test_missing_selection_rule_rejected(case, inventory, selector) -> None:
    c = _with_rules(case, **{selector: None})
    with pytest.raises(MissingSelectionRule, match=selector):
        _resolve(c, inventory)


def test_unknown_face_id_in_pressure_rule_rejected(case, inventory) -> None:
    c = _with_rules(case, **{"face:F_pressure": FaceIdsRule(mode="face_ids", ids=[999999])})
    with pytest.raises(SelectionResolutionError, match="不存在"):
        _resolve(c, inventory)


def test_wrong_rule_type_for_force_target_rejected(case, inventory) -> None:
    c = _with_rules(case, **{"face:F_tip": BodyNameRule(mode="body_name", names=["Base|Cantilever"])})
    with pytest.raises(SelectionResolutionError, match="不适用于面"):
        _resolve(c, inventory)


def test_unknown_body_id_rejected(case, inventory) -> None:
    c = _with_rules(case, **{"body:beam": BodyIdsRule(mode="body_ids", ids=[99])})
    with pytest.raises(SelectionResolutionError, match="不存在"):
        _resolve(c, inventory)


def test_fixed_face_on_inactive_body_rejected(case, inventory) -> None:
    c = _with_rules(case, **{"body:beam": BodyIdsRule(mode="body_ids", ids=[0])})
    with pytest.raises(SelectionResolutionError, match="face:F_fixed.*未激活实体"):
        _resolve(c, inventory)


def test_force_face_on_inactive_body_rejected(case, inventory) -> None:
    c = _with_rules(
        case,
        **{
            "body:beam": BodyIdsRule(mode="body_ids", ids=[0]),
            "face:F_fixed": BodyExtremeCentroidRule(
                mode="body_extreme_centroid", bodies=[0], axis="X", side="min", tolerance_raw=1e-6
            ),
        },
    )
    with pytest.raises(SelectionResolutionError, match="face:F_tip.*未激活实体"):
        _resolve(c, inventory)


def test_pressure_face_on_inactive_body_rejected(case, inventory) -> None:
    c = _with_rules(
        case,
        **{
            "body:beam": BodyIdsRule(mode="body_ids", ids=[0]),
            "face:F_fixed": BodyExtremeCentroidRule(
                mode="body_extreme_centroid", bodies=[0], axis="X", side="min", tolerance_raw=1e-6
            ),
        },
    )
    c = _with_loads(c, [case.loads[2]]).model_copy(update={"gravity": None})
    with pytest.raises(SelectionResolutionError, match="face:F_pressure.*未激活实体"):
        _resolve(c, inventory)


def test_multiple_active_bodies_with_one_material_allowed(case, inventory) -> None:
    c = _with_rules(case, **{"body:beam": BodyIdsRule(mode="body_ids", ids=[0, 1])})
    resolved = _resolve(c, inventory)
    assert resolved.active_body_ids == (0, 1)
    assert resolved.setup.active_body_indices == (0, 1)
    assert resolved.setup.fixed_face_ids == (368,)


# ---------------------------------------------------------------------------
# Labels, prefix, element size
# ---------------------------------------------------------------------------


def test_material_label_fallbacks(case, inventory) -> None:
    non_ascii = case.model_copy(
        update={"materials": [MaterialSpec(target="body:beam", grade="45号钢", properties=PROPS)]}
    )
    label = _resolve(non_ascii, inventory).setup.material.label
    assert label == "cantilever_loads_case_mat1"
    assert label.isascii() and len(label) <= 64

    long_grade = case.model_copy(
        update={"materials": [MaterialSpec(target="body:beam", grade="A" * 65, properties=PROPS)]}
    )
    label = _resolve(long_grade, inventory).setup.material.label
    assert label == "cantilever_loads_case_mat1"

    dotted = case.model_copy(
        update={
            "case_id": "my-case.v1",
            "materials": [MaterialSpec(target="body:beam", grade="钢", properties=PROPS)],
        }
    )
    label = _resolve(dotted, inventory).setup.material.label
    assert label == "my_case_v1_mat1"

    max_ascii = case.model_copy(
        update={"materials": [MaterialSpec(target="body:beam", grade="X" * 64, properties=PROPS)]}
    )
    assert _resolve(max_ascii, inventory).setup.material.label == "X" * 64


def test_result_prefix_passthrough_and_invalid_prefix_rejected(case, inventory) -> None:
    assert _resolve(case, inventory, result_prefix="g2_case_loads").setup.result_prefix == "g2_case_loads"
    with pytest.raises(ValueError, match="result_prefix"):
        _resolve(case, inventory, result_prefix="bad prefix")
    with pytest.raises(ValueError, match="result_prefix"):
        _resolve(case, inventory, result_prefix="")


@pytest.mark.parametrize("bad_size", [0.0, -1.0, float("nan"), float("inf")])
def test_invalid_element_size_rejected(case, inventory, bad_size) -> None:
    with pytest.raises(ValueError, match="element_size_mm"):
        _resolve(case, inventory, element_size_mm=bad_size)


# ---------------------------------------------------------------------------
# Generated setup script and equilibrium arithmetic
# ---------------------------------------------------------------------------


def test_rendered_setup_embeds_all_loads_material_and_gravity(case, inventory) -> None:
    setup = _resolve(case, inventory).setup
    script = render_mechanical_static_loads_setup(setup)
    assert script.isascii()
    compile(script, "mech_setup.py", "exec")
    assert "ACTIVE_BODY_INDICES = [1]" in script
    assert "FIXED_FACE_IDS = [368]" in script
    assert "GRAVITY_ENABLED = True" in script
    assert "GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]" in script
    assert (
        'FORCE_LOADS = [{"face_ids": [362], "vector_N": [0.0, 40.0, 0.0]}, '
        '{"face_ids": [362], "vector_N": [0.0, 60.0, 0.0]}]'
    ) in script
    assert 'PRESSURE_LOADS = [{"face_ids": [361], "magnitude_Pa": 20000.0}]' in script
    assert "MATERIAL_ENABLED = True" in script
    assert "MATERIAL_LABEL = \"STEEL-LIKE-200GPA\"" in script
    assert "MATERIAL_E_PA = 200000000000.0" in script
    assert "MATERIAL_NU = 0.3" in script
    assert "MATERIAL_DENSITY = 7850.0" in script
    assert 'RESULT_PREFIX = "static_loads"' in script


def test_expected_reaction_from_setup_matches_g05_equilibrium(case, inventory) -> None:
    resolved = _resolve(case, inventory)
    setup = resolved.setup
    assert setup.gravity is not None
    assert case.model.units == "mm"
    body = next(b for b in inventory["bodies"] if b["index"] == resolved.active_body_ids[0])
    mass_kg = float(body["volume_raw"]) * 1.0e-9 * setup.material.density_kg_m3
    gravity_body_force = expected_gravity_body_force_N(mass_kg, setup.gravity)
    force_sum = sum_force_vectors_N(setup.forces)
    assert force_sum == (0.0, 100.0, 0.0)
    # Inventory has no face normals: the g05 fixture's pressure face 361 is the
    # unique +Z-extreme top face (area 500 mm^2, centroid z=12.5), so 20000 Pa
    # pushes inward along -Z by P*A = 10 N (verified independently in g04/g05).
    pressure_resultant = (0.0, 0.0, -setup.pressures[0].magnitude_Pa * 500.0e-6)
    expected = expected_support_reaction_N(
        force_sum_N=force_sum,
        gravity_body_force_N=gravity_body_force,
        pressure_resultant_N=pressure_resultant,
    )
    assert expected == pytest.approx((0.0, -(100.0 - mass_kg * 9.80665), 10.0), abs=1e-12)
    assert gravity_body_force == pytest.approx((0.0, -mass_kg * 9.80665, 0.0))
    assert pressure_resultant == (0.0, 0.0, -10.0)
    assert math.isfinite(expected[1])
