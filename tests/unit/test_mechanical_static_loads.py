from __future__ import annotations

import math
import re

import pytest

from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.mechanical_static_loads import (
    ForceLoad,
    GravityLoad,
    MechanicalStaticLoadsSetup,
    PressureLoad,
    expected_gravity_body_force_N,
    expected_support_reaction_N,
    gravity_components_for_act,
    render_mechanical_static_loads_setup,
    sum_force_vectors_N,
)

G0 = 9.80665
STEEL_MASS_KG = 0.033166249994815732
STEEL_WEIGHT_N = STEEL_MASS_KG * G0


def gravity_setup(**overrides: object) -> MechanicalStaticLoadsSetup:
    kwargs: dict[str, object] = {
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "element_size_mm": 2.0,
        "gravity": GravityLoad(G0, (0.0, -1.0, 0.0)),
    }
    kwargs.update(overrides)
    return MechanicalStaticLoadsSetup(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Pure numerical helpers
# ---------------------------------------------------------------------------


def test_gravity_vector_normalizes_direction_and_scales_by_magnitude() -> None:
    assert GravityLoad(G0, (0.0, 0.0, -1.0)).acceleration_vector_m_s2() == (0.0, 0.0, -G0)
    ax, ay, az = GravityLoad(9.8, (3.0, 4.0, 0.0)).acceleration_vector_m_s2()
    assert ax == pytest.approx(9.8 * 0.6, rel=1e-15)
    assert ay == pytest.approx(9.8 * 0.8, rel=1e-15)
    assert az == 0.0
    # A scaled direction must yield the same unit acceleration as the unit direction.
    assert GravityLoad(G0, (0.0, -5.0, 0.0)).acceleration_vector_m_s2() == (0.0, -G0, 0.0)


def test_gravity_act_components_negate_physical_vector() -> None:
    # Live v252 evidence: raw EarthGravity Field.Output values are sign-inverted
    # relative to the physical pull direction. For physical -Y gravity the raw
    # component stored is +9.80665.
    assert gravity_components_for_act(GravityLoad(G0, (0.0, -1.0, 0.0))) == (0.0, G0, 0.0)
    assert gravity_components_for_act(GravityLoad(G0, (0.0, 0.0, -1.0))) == (0.0, 0.0, G0)
    ax, ay, az = gravity_components_for_act(GravityLoad(10.0, (1.0, 0.0, 0.0)))
    assert (ax, ay, az) == (-10.0, 0.0, 0.0)


def test_expected_gravity_body_force_and_support_reaction() -> None:
    gravity = GravityLoad(G0, (0.0, -1.0, 0.0))
    body_force = expected_gravity_body_force_N(STEEL_MASS_KG, gravity)
    assert body_force[0] == 0.0
    assert body_force[1] == pytest.approx(-STEEL_WEIGHT_N, rel=1e-15)
    assert body_force[2] == 0.0
    reaction = expected_support_reaction_N(gravity_body_force_N=body_force)
    assert reaction[1] == pytest.approx(+STEEL_WEIGHT_N, rel=1e-15)
    assert reaction[0] == 0.0 and reaction[2] == 0.0


def test_sum_force_vectors_and_combined_reaction() -> None:
    forces = (
        ForceLoad((362,), (10.0, 40.0, -5.0)),
        ForceLoad((361,), (-10.0, 60.0, -5.0)),
    )
    force_sum = sum_force_vectors_N(forces)
    assert force_sum == (0.0, 100.0, -10.0)
    gravity_force = (0.0, -STEEL_WEIGHT_N, 0.0)
    pressure_resultant = (0.0, 0.0, -10.0)
    reaction = expected_support_reaction_N(
        force_sum_N=force_sum,
        gravity_body_force_N=gravity_force,
        pressure_resultant_N=pressure_resultant,
    )
    assert reaction[0] == 0.0
    assert reaction[1] == pytest.approx(-(100.0 - STEEL_WEIGHT_N), rel=1e-15)
    assert reaction[2] == pytest.approx(+20.0, rel=1e-15)
    assert sum_force_vectors_N(()) == (0.0, 0.0, 0.0)


# ---------------------------------------------------------------------------
# Validation: pure dataclasses
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("gravity", "message"),
    [
        (GravityLoad(0.0, (0.0, 0.0, -1.0)), "acceleration_m_s2"),
        (GravityLoad(-1.0, (0.0, 0.0, -1.0)), "acceleration_m_s2"),
        (GravityLoad(float("nan"), (0.0, 0.0, -1.0)), "acceleration_m_s2"),
        (GravityLoad(float("inf"), (0.0, 0.0, -1.0)), "acceleration_m_s2"),
        (GravityLoad(G0, (0.0, 0.0, 0.0)), "零向量"),
        (GravityLoad(G0, (1.0, 2.0)), "3 个有限数"),
        (GravityLoad(G0, (0.0, float("nan"), 0.0)), "3 个有限数"),
    ],
)
def test_invalid_gravity_rejected(gravity: GravityLoad, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        gravity.validate()
    with pytest.raises(ValueError, match=message):
        gravity.acceleration_vector_m_s2()


@pytest.mark.parametrize(
    ("force", "message"),
    [
        (ForceLoad((), (0.0, 1.0, 0.0)), "force.face_ids"),
        (ForceLoad((-1,), (0.0, 1.0, 0.0)), "force.face_ids"),
        (ForceLoad((362, 362), (0.0, 1.0, 0.0)), "不能重复"),
        (ForceLoad((362,), (0.0, 0.0, 0.0)), "零向量"),
        (ForceLoad((362,), (0.0, float("nan"), 0.0)), "vector_N"),
        (ForceLoad((362,), (0.0, 1.0)), "vector_N"),
    ],
)
def test_invalid_force_load_rejected(force: ForceLoad, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        force.validate()


@pytest.mark.parametrize(
    ("pressure", "message"),
    [
        (PressureLoad((), 1000.0), "pressure.face_ids"),
        (PressureLoad((-3,), 1000.0), "pressure.face_ids"),
        (PressureLoad((361, 361), 1000.0), "不能重复"),
        (PressureLoad((361,), 0.0), "magnitude_Pa"),
        (PressureLoad((361,), -100.0), "magnitude_Pa"),
        (PressureLoad((361,), float("inf")), "magnitude_Pa"),
    ],
)
def test_invalid_pressure_load_rejected(pressure: PressureLoad, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        pressure.validate()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"active_body_indices": ()}, "active_body_indices"),
        ({"active_body_indices": (1, 1)}, "不能重复"),
        ({"active_body_indices": (-1,)}, "active_body_indices"),
        ({"fixed_face_ids": ()}, "fixed_face_ids"),
        ({"fixed_face_ids": (368, 368)}, "不能重复"),
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"element_size_mm": float("nan")}, "element_size_mm"),
        ({"result_prefix": "bad-prefix"}, "result_prefix"),
        ({"result_prefix": ""}, "result_prefix"),
        ({"gravity": None}, "至少需要"),
        ({"gravity": None, "forces": (ForceLoad((362,), (0.0, 1.0, 0.0)),), "pressures": (PressureLoad((361,), 0.0),)}, "magnitude_Pa"),
        ({"material": SingleMaterialOverride("x", 0.0, 0.33, 2700.0)}, "youngs_modulus_Pa"),
    ],
)
def test_invalid_setup_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        render_mechanical_static_loads_setup(gravity_setup(**overrides))


def test_bool_is_not_accepted_as_integer_id() -> None:
    with pytest.raises(ValueError, match="active_body_indices"):
        gravity_setup(active_body_indices=(True,)).validate()
    with pytest.raises(ValueError, match="force.face_ids"):
        ForceLoad((True,), (0.0, 1.0, 0.0)).validate()


# ---------------------------------------------------------------------------
# Script rendering
# ---------------------------------------------------------------------------


def _unreplaced_tokens(script: str) -> list[str]:
    return sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))


def test_gravity_only_script_is_ascii_compilable_and_embeds_negated_components() -> None:
    script = render_mechanical_static_loads_setup(gravity_setup())
    assert script.isascii()
    compile(script, "mechanical_static_loads_gravity.py", "exec")
    assert _unreplaced_tokens(script) == ["@ROUND_DIR@"]
    assert "ACTIVE_BODY_INDICES = [1]" in script
    assert "FIXED_FACE_IDS = [368]" in script
    assert "ELEMENT_SIZE_MM = 2.0" in script
    assert "MATERIAL_ENABLED = False" in script
    assert "GRAVITY_ENABLED = True" in script
    assert "GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]" in script
    assert "FORCE_LOADS = []" in script
    assert "PRESSURE_LOADS = []" in script
    assert "AddEarthGravity()" in script
    assert "variable.DiscreteValues = [Quantity(float(stored[index]), \"m/s^2\")]" in script
    assert "apply_pressure_loads" in script
    # Module-scope status regression carried over from the verified generator.
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script
    # v252 adaptive sizing must be disabled before the explicit global size and
    # the post-mesh readback must verify the requested size in mm.
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "def parse_length_mm(raw):" in script
    assert "mesh.ElementSize readback mismatch" in script
    assert "mesh_use_adaptive_sizing_readback" in script
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_element_size_readback" in script


def test_combined_script_embeds_all_loads_and_material_override() -> None:
    config = MechanicalStaticLoadsSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        element_size_mm=2.0,
        gravity=GravityLoad(G0, (0.0, -1.0, 0.0)),
        forces=(
            ForceLoad((362,), (0.0, 40.0, 0.0)),
            ForceLoad((361, 362), (5.0, 0.0, -12.5)),
        ),
        pressures=(
            PressureLoad((361,), 20000.0),
            PressureLoad((364,), 500.0),
        ),
        material=SingleMaterialOverride("AL-LIKE-E70", 70.0e9, 0.33, 2700.0),
    )
    script = render_mechanical_static_loads_setup(config)
    assert script.isascii()
    compile(script, "mechanical_static_loads_combined.py", "exec")
    assert _unreplaced_tokens(script) == ["@ROUND_DIR@"]
    assert "GRAVITY_ENABLED = True" in script
    assert "GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]" in script
    assert (
        'FORCE_LOADS = [{"face_ids": [362], "vector_N": [0.0, 40.0, 0.0]}, '
        '{"face_ids": [361, 362], "vector_N": [5.0, 0.0, -12.5]}]'
    ) in script
    assert (
        'PRESSURE_LOADS = [{"face_ids": [361], "magnitude_Pa": 20000.0}, '
        '{"face_ids": [364], "magnitude_Pa": 500.0}]'
    ) in script
    assert "MATERIAL_ENABLED = True" in script
    assert 'MATERIAL_LABEL = "AL-LIKE-E70"' in script
    assert "MATERIAL_E_PA = 70000000000.0" in script
    assert "MATERIAL_NU = 0.33" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert 'RESULT_PREFIX = "static_loads"' in script


def test_forces_and_pressure_without_gravity_emit_empty_gravity_vector() -> None:
    config = MechanicalStaticLoadsSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        element_size_mm=1.5,
        forces=(ForceLoad((362,), (0.0, 40.0, 0.0)), ForceLoad((362,), (0.0, 60.0, 0.0))),
        pressures=(PressureLoad((361,), 20000.0),),
        result_prefix="multi_f",
    )
    script = render_mechanical_static_loads_setup(config)
    compile(script, "mechanical_static_loads_multif.py", "exec")
    assert "GRAVITY_ENABLED = False" in script
    assert "GRAVITY_ACCEL_VECTOR_M_S2 = []" in script
    assert 'RESULT_PREFIX = "multi_f"' in script
    assert "MATERIAL_ENABLED = False" in script
    assert 'FORCE_LOADS = [{"face_ids": [362], "vector_N": [0.0, 40.0, 0.0]}, {"face_ids": [362], "vector_N": [0.0, 60.0, 0.0]}]' in script
    assert "PRESSURE_LOADS = [{\"face_ids\": [361], \"magnitude_Pa\": 20000.0}]" in script


def test_material_override_dataclass_is_reused_from_existing_generator() -> None:
    from cae_auto.ansys import mechanical_static

    assert SingleMaterialOverride is mechanical_static.SingleMaterialOverride
    assert math.isclose(STEEL_WEIGHT_N, 0.32524980551165966, rel_tol=1e-15)
