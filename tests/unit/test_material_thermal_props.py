from __future__ import annotations

import math

import pytest

from cae_auto.ansys import material_thermal_props as mtp
from cae_auto.ansys.material_thermal_props import (
    ThermalPropertyOverride,
    predicted_conduction_delta_T_K,
    render_thermal_material_readback,
    render_thermal_property_probe_script,
    render_thermal_setup_with_override,
)
from cae_auto.ansys.mechanical_thermal import MechanicalThermalSetup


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
        result_prefix="mt_thermal",
    )
    kwargs.update(changes)
    return MechanicalThermalSetup(**kwargs)


def test_override_accepts_k_cp_or_both_and_validates() -> None:
    k_only = ThermalPropertyOverride(thermal_conductivity_W_mK=121.0)
    k_only.validate()
    cp_only = ThermalPropertyOverride(specific_heat_J_kgK=900)
    cp_only.validate()
    both = ThermalPropertyOverride(
        thermal_conductivity_W_mK=120.5,
        specific_heat_J_kgK=900.0,
        material_name="Structural Steel",
    )
    both.validate()


def test_override_requires_at_least_one_property() -> None:
    with pytest.raises(ValueError, match="至少需要"):
        ThermalPropertyOverride().validate()
    with pytest.raises(ValueError, match="至少需要"):
        render_thermal_property_probe_script(ThermalPropertyOverride())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("thermal_conductivity_W_mK", 0.0),
        ("thermal_conductivity_W_mK", -1.0),
        ("thermal_conductivity_W_mK", float("nan")),
        ("thermal_conductivity_W_mK", float("inf")),
        ("thermal_conductivity_W_mK", True),
        ("thermal_conductivity_W_mK", "121"),
        ("specific_heat_J_kgK", 0.0),
        ("specific_heat_J_kgK", -5.0),
        ("specific_heat_J_kgK", float("-inf")),
        ("specific_heat_J_kgK", False),
        ("specific_heat_J_kgK", None),
    ],
)
def test_override_rejects_non_positive_or_non_numeric_heat_properties(field: str, value) -> None:
    with pytest.raises(ValueError):
        ThermalPropertyOverride(**{field: value}).validate()


@pytest.mark.parametrize(
    "name",
    ["", " Structural Steel", "Steel ", "结构钢", "A" * 65, 123, True],
)
def test_override_rejects_bad_material_name(name) -> None:
    with pytest.raises(ValueError, match="material_name"):
        ThermalPropertyOverride(thermal_conductivity_W_mK=121.0, material_name=name).validate()


def test_probe_script_is_ascii_compilable_and_uses_live_verified_api() -> None:
    override = ThermalPropertyOverride(thermal_conductivity_W_mK=120.5, specific_heat_J_kgK=900.0)
    script = render_thermal_property_probe_script(override)
    assert script.isascii()
    compile(script, "material_thermal_probe.py", "exec")
    assert "@ROUND_DIR@" in script
    assert script.replace("@ROUND_DIR@", "").count("@") == 0
    assert "MTP_K_REQUESTED = 120.5" in script
    assert "MTP_CP_REQUESTED = 900.0" in script
    assert "MTP_EXPECTED_MATERIAL = None" in script
    # Live-verified v252 API: MaterialProperties -> MaterialPropertyDatas.Item[0].Variables
    assert "material.GetEngineeringDataMaterial()" in script
    assert "mp = eda.MaterialProperties" in script
    assert "datas = prop.MaterialPropertyDatas" in script
    assert '("Thermal Conductivity", "Thermal Conductivity"' in script
    assert '("Specific Heat", "Specific Heat"' in script
    assert "variable.SetDoubleData(0, value)" in script
    assert "variable.GetAsDouble(0)" in script
    assert "variable.GetAsDouble(1)" in script
    assert "model.Materials.RefreshMaterials()" in script
    assert 'k_entry["Thermal Conductivity"][1]' in script
    assert 'cp_entry["Specific Heat"][1]' in script
    assert "material_thermal_state.json" in script
    assert 'write_text(RESULT_PATH, json.dumps(result' in script
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script
    assert "write_text(STATUS_PATH, status)" in script
    # The duplicate-material alias bug is avoided by editing the unique material in place.
    assert "Duplicate(" not in script
    assert "MaterialPropertyDatas.Item[0]" not in script  # rows must be validated as exactly one first


def test_probe_script_optional_properties_render_none() -> None:
    script = render_thermal_property_probe_script(
        ThermalPropertyOverride(specific_heat_J_kgK=500, material_name="Structural Steel")
    )
    compile(script, "material_thermal_probe_cp.py", "exec")
    assert "MTP_K_REQUESTED = None" in script
    assert "MTP_CP_REQUESTED = 500.0" in script
    assert 'MTP_EXPECTED_MATERIAL = "Structural Steel"' in script


def test_composed_thermal_setup_is_ascii_compilable_and_overrides_before_solve() -> None:
    setup = good_setup(result_prefix="mt_override")
    override = ThermalPropertyOverride(
        thermal_conductivity_W_mK=121.0,
        specific_heat_J_kgK=900.0,
        material_name="Structural Steel",
    )
    script = render_thermal_setup_with_override(setup, override)
    assert script.isascii()
    compile(script, "material_thermal_setup.py", "exec")
    assert "@ROUND_DIR@" in script
    assert script.replace("@ROUND_DIR@", "").count("@") == 0
    # Override applied exactly once, replacing the unmodified-material readback.
    assert script.count("material_record = _mtp_apply(model, bodies, active_material_names)") == 1
    assert "material_record = read_material_record(model, active_material_names)" not in script
    assert script.count("def _mtp_apply(") == 1
    assert script.index("def _mtp_apply(") < script.index("\ndef main():")
    assert "MTP_K_REQUESTED = 121.0" in script
    assert "MTP_CP_REQUESTED = 900.0" in script
    assert 'MTP_EXPECTED_MATERIAL = "Structural Steel"' in script
    # The verified steady-state thermal setup from mechanical_thermal is preserved.
    assert "HEAT_FLOW_ENABLED = True" in script
    assert "HEAT_FLOW_W = 10.0" in script
    assert "INSULATED_FACE_IDS = [26, 27, 28, 29]" in script
    assert "RESULT_PREFIX = \"mt_override\"" in script
    assert "set_field_output(temp.Magnitude, Quantity(" in script
    assert "set_field_output(heat_flow.Magnitude, Quantity(" in script
    assert "model.Solve(True)" in script
    assert '"material": material_record' in script
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script


def test_composed_setup_k_only_keeps_specific_heat_untouched() -> None:
    script = render_thermal_setup_with_override(
        good_setup(), ThermalPropertyOverride(thermal_conductivity_W_mK=80.0)
    )
    compile(script, "material_thermal_setup_k.py", "exec")
    assert "MTP_K_REQUESTED = 80.0" in script
    assert "MTP_CP_REQUESTED = None" in script
    assert 'checks["k_matches_request"]' in script
    assert 'checks["cp_unchanged"]' in script


def test_composed_setup_validates_thermal_config_first() -> None:
    with pytest.raises(ValueError, match="成对"):
        render_thermal_setup_with_override(
            good_setup(temperature_C=None), ThermalPropertyOverride(thermal_conductivity_W_mK=121.0)
        )
    with pytest.raises(ValueError, match="重叠"):
        render_thermal_setup_with_override(
            good_setup(insulated_face_ids=(24, 26)),
            ThermalPropertyOverride(thermal_conductivity_W_mK=121.0),
        )


def test_composed_setup_fails_loudly_if_upstream_template_anchor_changes(monkeypatch) -> None:
    monkeypatch.setattr(mtp, "render_mechanical_thermal_setup", lambda config: "def main():\n    pass\n")
    with pytest.raises(RuntimeError, match="锚点"):
        render_thermal_setup_with_override(
            good_setup(), ThermalPropertyOverride(thermal_conductivity_W_mK=121.0)
        )


def test_readback_script_is_ascii_compilable_and_reads_temperature_and_materials() -> None:
    script = render_thermal_material_readback()
    assert script.isascii()
    compile(script, "material_thermal_readback.py", "exec")
    assert "@ROUND_DIR@" in script
    assert "results_after_update.json" in script
    assert "TemperatureResult" in script
    assert 'OUT["materials"].append(material_record(mat))' in script
    assert 'd["Isotropic Thermal Conductivity"]' in script
    assert 'd["Specific Heat Constant Pressure"]' in script
    assert 'getattr(child, "Maximum", "")' in script
    assert 'getattr(child, "Minimum", "")' in script
    assert '("IsSolved", "is_solved")' in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["analysis_error"] = repr(exc)' in script
    assert 'OUT["error"] = repr(exc)' in script


def test_predicted_conduction_delta_T_matches_one_dimensional_bar() -> None:
    default_k = 60.5
    new_k = 121.0
    base = predicted_conduction_delta_T_K(
        power_W=10.0, length_m=0.1, area_m2=1.44e-4, conductivity_W_mK=default_k
    )
    doubled = predicted_conduction_delta_T_K(
        power_W=10.0, length_m=0.1, area_m2=1.44e-4, conductivity_W_mK=new_k
    )
    assert math.isclose(base, 10.0 * 0.1 / (60.5 * 1.44e-4), rel_tol=1e-15)
    assert math.isclose(base, 114.7842056932966, rel_tol=1e-13)
    assert math.isclose(doubled, 57.3921028466483, rel_tol=1e-13)
    # doubling k halves dT at fixed Q, L, A
    assert math.isclose(doubled / base, 0.5, rel_tol=1e-15)
    ratio_120p5 = predicted_conduction_delta_T_K(
        power_W=10.0, length_m=0.1, area_m2=1.44e-4, conductivity_W_mK=120.5
    ) / base
    assert math.isclose(ratio_120p5, 60.5 / 120.5, rel_tol=1e-14)


@pytest.mark.parametrize(
    "changes",
    [
        {"power_W": 0.0},
        {"power_W": -10.0},
        {"power_W": float("nan")},
        {"power_W": True},
        {"length_m": 0.0},
        {"length_m": float("inf")},
        {"area_m2": -1.0},
        {"area_m2": "1.44e-4"},
        {"conductivity_W_mK": 0.0},
        {"conductivity_W_mK": -60.5},
        {"conductivity_W_mK": float("nan")},
        {"conductivity_W_mK": False},
    ],
)
def test_predicted_conduction_delta_T_rejects_invalid_inputs(changes: dict) -> None:
    kwargs = dict(power_W=10.0, length_m=0.1, area_m2=1.44e-4, conductivity_W_mK=60.5)
    kwargs.update(changes)
    with pytest.raises(ValueError):
        predicted_conduction_delta_T_K(**kwargs)


def test_override_script_has_single_row_and_single_point_guards() -> None:
    script = render_thermal_property_probe_script(ThermalPropertyOverride(thermal_conductivity_W_mK=121.0))
    assert 'if op["datas_count"] != 1:' in script
    assert "only one constant row is supported" in script
    assert "only constant single-point properties are supported" in script
    assert 'if not op["dependent"]:' in script
    assert 'if not second_rejected:' in script
    assert "thermal property readback verification failed" in script
    assert 'checks["untouched_" + guard_key]' in script
