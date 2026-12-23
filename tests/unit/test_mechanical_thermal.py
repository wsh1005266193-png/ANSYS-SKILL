from __future__ import annotations

import math

import pytest

from cae_auto.ansys.mechanical_thermal import (
    MechanicalThermalSetup,
    render_mechanical_thermal_readback,
    render_mechanical_thermal_setup,
)


def good_setup(**changes) -> MechanicalThermalSetup:
    kwargs = dict(
        active_body_indices=(0,),
        temperature_face_ids=(24,),
        temperature_C=25.0,
        heat_flow_face_ids=(25,),
        heat_flow_W=10.0,
        insulated_face_ids=(26, 27, 28, 29),
        probe_face_ids=(25,),
        element_size_mm=2.0,
        result_prefix="thermal",
    )
    kwargs.update(changes)
    return MechanicalThermalSetup(**kwargs)


def test_generated_thermal_script_compiles_ascii_and_uses_verified_field_api() -> None:
    script = render_mechanical_thermal_setup(good_setup())
    assert script.isascii()
    compile(script, "mechanical_thermal_setup.py", "exec")
    assert "@ROUND_DIR@" in script
    assert "ACTIVE_BODY_INDICES = [0]" in script
    assert "TEMPERATURE_ENABLED = True" in script
    assert "TEMPERATURE_FACE_IDS = [24]" in script
    assert "TEMPERATURE_C = 25.0" in script
    assert "HEAT_FLOW_ENABLED = True" in script
    assert "HEAT_FLOW_FACE_IDS = [25]" in script
    assert "HEAT_FLOW_W = 10.0" in script
    assert "INSULATED_FACE_IDS = [26, 27, 28, 29]" in script
    assert "PROBE_FACE_IDS = [25]" in script
    # Regression against live probe02: assigning a Quantity to Temperature.Magnitude
    # popped a modal "Expression Error" dialog; the verified API is Field.Output.
    assert "temp.Magnitude =" not in script
    assert "set_field_output(temp.Magnitude, Quantity(" in script
    assert "heat_flow.Magnitude.Output.DiscreteValues" not in script
    assert "set_field_output(heat_flow.Magnitude, Quantity(" in script
    assert "LoadVariationType.ConstantOrHeatFlow" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    # Regression from r03: status must be assigned at module scope after main().
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script
    assert "write_text(STATUS_PATH, status)" in script
    assert '"schema_version": "1.0"' in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "def parse_length_mm(raw):" in script
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_use_adaptive_sizing_readback" in script


def test_readback_script_is_ascii_compilable_and_targets_after_update_json() -> None:
    script = render_mechanical_thermal_readback()
    assert script.isascii()
    compile(script, "mechanical_thermal_readback.py", "exec")
    assert "@ROUND_DIR@" in script
    assert 'results_after_update.json' in script
    assert 'TemperatureResult' in script
    assert 'child.Maximum' in script
    assert 'child.Minimum' in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script


def test_body_heat_power_converts_watts_to_volumetric_w_per_m3() -> None:
    config = MechanicalThermalSetup(
        active_body_indices=(0,),
        temperature_face_ids=(24,),
        temperature_C=25.0,
        body_heat_power_W=10.0,
        body_volume_m3=1.44e-5,
        insulated_face_ids=(25, 26, 27, 28, 29),
        element_size_mm=2.0,
    )
    assert math.isclose(config.heat_generation_W_m3, 694444.4444444445, rel_tol=1e-12)
    script = render_mechanical_thermal_setup(config)
    compile(script, "mechanical_thermal_body_power.py", "exec")
    assert "BODY_POWER_ENABLED = True" in script
    assert "BODY_HEAT_POWER_W = 10.0" in script
    assert "BODY_VOLUME_M3 = 1.44e-05" in script
    assert "HEAT_GENERATION_W_M3 = 694444.4444444445" in script
    assert "HEAT_FLOW_ENABLED = False" in script
    assert "AddInternalHeatGeneration" in script
    assert "heat_generation_unit_scale(hg_unit)" in script
    assert "Quantity(hg_expected, hg_unit)" in script
    assert "AddHeatFlow" in script  # helper code exists but is gated by HEAT_FLOW_ENABLED


def test_convection_renders_with_verified_field_outputs() -> None:
    config = good_setup(
        temperature_face_ids=(),
        temperature_C=None,
        heat_flow_face_ids=(),
        heat_flow_W=None,
        body_heat_power_W=10.0,
        body_volume_m3=1.44e-5,
        convection_face_ids=(24, 25, 26, 27, 28, 29),
        ambient_C=25.0,
        film_coefficient_W_m2K=10.0,
        insulated_face_ids=(),
        probe_face_ids=(),
    )
    script = render_mechanical_thermal_setup(config)
    compile(script, "mechanical_thermal_convection.py", "exec")
    assert "CONVECTION_ENABLED = True" in script
    assert "CONVECTION_FACE_IDS = [24, 25, 26, 27, 28, 29]" in script
    assert "AMBIENT_C = 25.0" in script
    assert "FILM_COEFFICIENT_W_M2K = 10.0" in script
    assert "convection.FilmCoefficient" in script
    assert "convection.AmbientTemperature" in script
    assert "convection.FilmCoefficient =" not in script
    assert "convection.AmbientTemperature =" not in script


def test_suppress_inactive_bodies_false_renders_false() -> None:
    script = render_mechanical_thermal_setup(good_setup(suppress_inactive_bodies=False))
    assert "SUPPRESS_INACTIVE = False" in script


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"active_body_indices": ()}, "active_body_indices"),
        ({"active_body_indices": (0, 0)}, "重复"),
        ({"active_body_indices": (-1,)}, "负数"),
        ({"active_body_indices": (True,)}, "整数"),
        ({"temperature_face_ids": ()}, "成对"),
        ({"temperature_C": None}, "成对"),
        ({"temperature_C": -273.15}, "绝对零度"),
        ({"temperature_C": float("nan")}, "有限数"),
        ({"temperature_face_ids": (-2, 24)}, "负数"),
        ({"temperature_face_ids": (24, 24)}, "重复"),
        ({"heat_flow_W": None}, "成对"),
        ({"heat_flow_face_ids": ()}, "成对"),
        ({"heat_flow_W": 0.0}, "不能为 0"),
        ({"heat_flow_W": float("inf")}, "有限数"),
        ({"heat_flow_W": None, "heat_flow_face_ids": (), "body_heat_power_W": None}, "热源"),
        ({"heat_flow_W": None, "heat_flow_face_ids": (), "body_heat_power_W": 10.0}, "body_volume_m3"),
        ({"heat_flow_W": None, "heat_flow_face_ids": (), "body_heat_power_W": 0.0, "body_volume_m3": 1e-5}, "大于 0"),
        ({"heat_flow_W": None, "heat_flow_face_ids": (), "body_heat_power_W": 10.0, "body_volume_m3": 0.0}, "大于 0"),
        ({"body_volume_m3": 1e-5}, "仅在提供"),
        (
            {
                "active_body_indices": (0, 1),
                "heat_flow_W": None,
                "heat_flow_face_ids": (),
                "body_heat_power_W": 10.0,
                "body_volume_m3": 1e-5,
            },
            "恰好一个活动体",
        ),
        ({"temperature_C": None, "temperature_face_ids": ()}, "散热/温度边界"),
        ({"convection_face_ids": (30,)}, "同时给出"),
        ({"convection_face_ids": (30,), "ambient_C": 25.0}, "同时给出"),
        (
            {"convection_face_ids": (30,), "ambient_C": 25.0, "film_coefficient_W_m2K": 0.0},
            "大于 0",
        ),
        (
            {"convection_face_ids": (30,), "ambient_C": -300.0, "film_coefficient_W_m2K": 10.0},
            "绝对零度",
        ),
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"element_size_mm": float("nan")}, "element_size_mm"),
        ({"element_size_mm": float("inf")}, "element_size_mm"),
        ({"result_prefix": ""}, "result_prefix"),
        ({"result_prefix": "hot-case"}, "result_prefix"),
        ({"result_prefix": "热分析"}, "result_prefix"),
        ({"insulated_face_ids": (24, 26)}, "重叠"),
        ({"insulated_face_ids": (25, 26)}, "重叠"),
        ({"probe_face_ids": (-1,)}, "probe_face_ids"),
    ],
)
def test_invalid_thermal_setup_rejected(changes: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        render_mechanical_thermal_setup(good_setup(**changes))


def test_convection_faces_overlapping_temperature_or_heat_flow_rejected() -> None:
    with pytest.raises(ValueError, match="重叠"):
        render_mechanical_thermal_setup(
            good_setup(
                convection_face_ids=(24,),
                ambient_C=25.0,
                film_coefficient_W_m2K=10.0,
            )
        )
    with pytest.raises(ValueError, match="重叠"):
        render_mechanical_thermal_setup(
            good_setup(
                convection_face_ids=(25,),
                ambient_C=25.0,
                film_coefficient_W_m2K=10.0,
            )
        )


def test_body_power_and_face_heat_flow_can_coexist() -> None:
    config = good_setup(body_heat_power_W=5.0, body_volume_m3=1.44e-5)
    script = render_mechanical_thermal_setup(config)
    assert "HEAT_FLOW_ENABLED = True" in script
    assert "BODY_POWER_ENABLED = True" in script
    assert "HEAT_GENERATION_W_M3 = 347222.22222222225" in script
