from __future__ import annotations

import math

import pytest

from cae_auto.ansys.thermal_structural import (
    ThermalStructuralSetup,
    bar_free_expansion_1d,
    parse_quantity_string,
    relative_error,
    render_thermal_structural_journal,
    render_thermal_structural_readback,
    render_thermal_structural_setup,
    run_thermal_structural_coupled,
)


def good_setup(**changes) -> ThermalStructuralSetup:
    kwargs = dict(
        active_body_indices=(0,),
        temperature_face_ids=(24,),
        temperature_C=25.0,
        heat_flow_face_ids=(25,),
        heat_flow_W=10.0,
        fixed_face_ids=(24,),
        insulated_face_ids=(26, 27, 28, 29),
        probe_face_ids=(25,),
        element_size_mm=2.0,
        reference_temperature_C=25.0,
        result_prefix="thermal_struct",
    )
    kwargs.update(changes)
    return ThermalStructuralSetup(**kwargs)


# ---------------------------------------------------------------------------
# Mechanical setup script rendering
# ---------------------------------------------------------------------------


def test_setup_script_compiles_ascii_and_contains_both_analyses() -> None:
    script = render_thermal_structural_setup(good_setup())
    assert script.isascii()
    compile(script, "thermal_structural_setup.py", "exec")
    assert "@ROUND_DIR@" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    assert "DIAGNOSTIC_ONLY = False" in script
    assert "TEMPERATURE_FACE_IDS = [24]" in script
    assert "HEAT_FLOW_FACE_IDS = [25]" in script
    assert "HEAT_FLOW_W = 10.0" in script
    assert "FIXED_FACE_IDS = [24]" in script
    assert "INSULATED_FACE_IDS = [26, 27, 28, 29]" in script
    assert "PROBE_FACE_IDS = [25]" in script
    assert "REFERENCE_TEMPERATURE_C = 25.0" in script
    # Both analyses discovered in the shared model, never created ad hoc.
    # Live probe r01: generic Add* exists on every Analysis; PhysicsType is
    # the working discriminator (Thermal vs Mechanical).
    assert 'physics = info["physics_type"].lower()' in script
    assert "physics == \"thermal\"" in script
    assert "physics == \"mechanical\"" in script
    assert "AddSteadyStateThermalAnalysis" not in script
    assert "AddStaticStructuralAnalysis" not in script
    # Setup only; Workbench Update performs the solve and data transfer.
    assert "model.Solve" not in script
    assert ".Update(" not in script
    # Thermal BC API proven in G4 (Field.Output.DiscreteValues, not Magnitude =).
    assert "temp.Magnitude =" not in script
    assert "set_field_output(temp.Magnitude, Quantity(" in script
    assert "set_field_output(heat_flow.Magnitude, Quantity(" in script
    assert "thermal.AddPerfectlyInsulated()" in script
    assert "LoadVariationType.ConstantOrHeatFlow" in script
    # Structural API.
    assert "structural.AddFixedSupport()" in script
    assert "structural.EnvironmentTemperature = Quantity(float(REFERENCE_TEMPERATURE_C), \"C\")" in script
    assert "NormalOrientationType.XAxis" in script
    assert "solution.AddDirectionalDeformation()" in script
    assert "solution.AddTotalDeformation()" in script
    assert "solution.AddEquivalentStress()" in script
    assert "solution.AddForceReaction()" in script
    assert "reaction.BoundaryConditionSelection = fixed" in script
    # No hand-written temperature load on the structural analysis.
    assert "structural.AddTemperature" not in script
    assert "structural.AddThermalCondition" not in script
    assert "structural.AddImported" not in script
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script
    assert "write_text(STATUS_PATH, status)" in script
    assert 'RES["schema_version"] = "1.0"' in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "def parse_length_mm(raw):" in script
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_element_size_readback" in script
    assert "mesh_use_adaptive_sizing_readback" in script
    assert "mesh readback failed or missing" in script


def test_setup_script_diagnostic_flag_renders_true() -> None:
    script = render_thermal_structural_setup(good_setup(), diagnostic_only=True)
    assert "DIAGNOSTIC_ONLY = True" in script
    compile(script, "thermal_structural_setup_diag.py", "exec")


def test_setup_script_rejects_boolean_and_negative_face_ids() -> None:
    with pytest.raises(ValueError):
        render_thermal_structural_setup(good_setup(fixed_face_ids=(True,)))
    with pytest.raises(ValueError):
        render_thermal_structural_setup(good_setup(temperature_face_ids=(-1,)))


@pytest.mark.parametrize(
    "changes, message",
    [
        (dict(active_body_indices=()), "active_body_indices"),
        (dict(temperature_face_ids=()), "temperature_face_ids"),
        (dict(heat_flow_face_ids=()), "heat_flow_face_ids"),
        (dict(fixed_face_ids=()), "fixed_face_ids"),
        (dict(temperature_face_ids=(24, 24)), "重复"),
        (dict(heat_flow_face_ids=(25, 25)), "重复"),
        (dict(fixed_face_ids=(24, 24)), "重复"),
        (dict(insulated_face_ids=(24,)), "冲突"),
        (dict(insulated_face_ids=(25,)), "冲突"),
        (dict(heat_flow_face_ids=(24,)), "冲突"),
        (dict(temperature_C=float("nan")), "temperature_C"),
        (dict(temperature_C=float("inf")), "temperature_C"),
        (dict(temperature_C=-273.15), "绝对零度"),
        (dict(heat_flow_W=0.0), "heat_flow_W"),
        (dict(heat_flow_W=float("nan")), "heat_flow_W"),
        (dict(reference_temperature_C=-300.0), "reference_temperature_C"),
        (dict(reference_temperature_C=float("nan")), "reference_temperature_C"),
        (dict(element_size_mm=0.0), "element_size_mm"),
        (dict(element_size_mm=float("nan")), "element_size_mm"),
        (dict(result_prefix=""), "result_prefix"),
        (dict(result_prefix="温度"), "ASCII"),
        (dict(result_prefix="bad prefix"), "result_prefix"),
        (dict(element_size_mm=True), "element_size_mm"),
    ],
)
def test_setup_validation_rejects_bad_inputs(changes, message) -> None:
    with pytest.raises(ValueError) as excinfo:
        good_setup(**changes)
    assert message in str(excinfo.value)


def test_fixed_face_may_overlap_temperature_face_but_root_need_not_be_thermal() -> None:
    # Root clamped and held at T0: legal.
    script = render_thermal_structural_setup(good_setup())
    assert "FIXED_FACE_IDS = [24]" in script and "TEMPERATURE_FACE_IDS = [24]" in script
    # A support face elsewhere is also legal; overlap with insulated is not checked on purpose.
    config = good_setup(fixed_face_ids=(25,), insulated_face_ids=())
    config.validate()


def test_two_zones_negative_heat_flow_is_allowed_cooling() -> None:
    script = render_thermal_structural_setup(good_setup(heat_flow_W=-5.0))
    assert "HEAT_FLOW_W = -5.0" in script


# ---------------------------------------------------------------------------
# Readback script and Workbench journal rendering
# ---------------------------------------------------------------------------


def test_readback_script_is_ascii_compilable_and_records_link_evidence() -> None:
    script = render_thermal_structural_readback()
    assert script.isascii()
    compile(script, "thermal_structural_readback.py", "exec")
    assert "@" not in script.replace("@ROUND_DIR@", "")
    assert "results_after_update.json" in script
    assert "imported" in script
    assert '"solve_out_%s.txt" % prefix' in script
    assert '"thermal"' in script and '"structural"' in script
    assert "EnvironmentTemperature" in script
    assert 'physics = clean(getattr(analysis, "PhysicsType", "")).lower()' in script
    assert 'prefix = "thermal"' in script and 'prefix = "structural"' in script
    assert "TotalDeformation" not in script or "result_record" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script


def test_journal_is_ascii_compilable_and_uses_workbench_template_link() -> None:
    journal = render_thermal_structural_journal(
        r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\thermal_struct_unit_r01",
        geometry_file=r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\thermal_inputs_r01\beam_100x12x12.step",
    )
    assert journal.isascii()
    compile(journal, "journal.wbjn", "exec")
    assert "CreateSystemFromTemplateAndSystem" in journal
    assert 'THERMAL_TEMPLATE = "Steady-State Thermal"' in journal
    assert 'STRUCTURAL_TEMPLATE = "Static Structural"' in journal
    assert "CreateSharesConnection" in journal
    assert "FINALIZE_UPDATE = True" in journal
    assert "thermal.Update()" in journal
    assert "static.Update()" in journal
    assert "results_after_update.json" in journal
    assert 'write_text(os.path.join(ROUND_DIR, "DONE"), "ok")' in journal
    assert "PROJ_DIR already exists" not in journal
    assert "proj directory already exists" in journal


def test_journal_diagnostic_mode_has_no_update_and_no_readback() -> None:
    journal = render_thermal_structural_journal(
        r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\thermal_struct_unit_r02",
        geometry_file=r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\thermal_inputs_r01\beam_100x12x12.step",
        readback_script_name=None,
        finalize_update=False,
    )
    assert "FINALIZE_UPDATE = False" in journal
    assert "READBACK_NAME = None" in journal
    compile(journal, "journal.wbjn", "exec")


def test_journal_rejects_readback_without_finalize_update() -> None:
    with pytest.raises(ValueError):
        render_thermal_structural_journal(
            r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\thermal_struct_unit_r03",
            geometry_file=r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\thermal_inputs_r01\beam_100x12x12.step",
            finalize_update=False,
        )


def test_journal_rejects_non_ascii_geometry_path() -> None:
    with pytest.raises(ValueError):
        render_thermal_structural_journal(
            r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\thermal_struct_unit_r04",
            geometry_file=r"G:\杂活儿\beam.step",
        )


# ---------------------------------------------------------------------------
# Runner guards (no ANSYS process is started by these tests)
# ---------------------------------------------------------------------------


def test_runner_rejects_existing_round_dir(tmp_path) -> None:
    run_dir = tmp_path / "existing_r01"
    run_dir.mkdir()
    geom = tmp_path / "beam.step"
    geom.write_bytes(b"solid dummy")
    with pytest.raises(FileExistsError):
        run_thermal_structural_coupled(run_dir, geometry_file=geom, config=good_setup())


def test_runner_rejects_non_ascii_round_dir(tmp_path) -> None:
    geom = tmp_path / "beam.step"
    geom.write_bytes(b"solid dummy")
    with pytest.raises(ValueError):
        run_thermal_structural_coupled(tmp_path / "中文目录", geometry_file=geom, config=good_setup())


def test_runner_rejects_missing_geometry(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        run_thermal_structural_coupled(tmp_path / "fresh_r01", geometry_file=tmp_path / "nope.step", config=good_setup())


def test_runner_rejects_diagnostic_with_finalize_update(tmp_path) -> None:
    geom = tmp_path / "beam.step"
    geom.write_bytes(b"solid dummy")
    with pytest.raises(ValueError):
        run_thermal_structural_coupled(
            tmp_path / "fresh_r02",
            geometry_file=geom,
            config=good_setup(),
            diagnostic_only=True,
            finalize_update=True,
        )


def test_runner_rejects_invalid_config_before_creating_run_dir(tmp_path) -> None:
    geom = tmp_path / "beam.step"
    geom.write_bytes(b"solid dummy")
    run_dir = tmp_path / "fresh_r03"
    with pytest.raises(ValueError):
        run_thermal_structural_coupled(run_dir, geometry_file=geom, config=good_setup(heat_flow_W=0.0))
    assert not run_dir.exists()


# ---------------------------------------------------------------------------
# Pure benchmark helpers
# ---------------------------------------------------------------------------


def test_bar_free_expansion_1d_steel_reference_values() -> None:
    result = bar_free_expansion_1d(
        cte_per_K=1.2e-5,
        heat_flow_W=10.0,
        length_m=0.1,
        conductivity_W_mK=60.5,
        area_m2=1.44e-4,
        root_temperature_C=25.0,
        reference_temperature_C=25.0,
    )
    expected_rise = 10.0 * 0.1 / (60.5 * 1.44e-4)
    expected_expansion = 1.2e-5 * (0.5 * expected_rise) * 0.1
    assert result["temperature_rise_K"] == pytest.approx(expected_rise, rel=1e-14)
    assert result["tip_temperature_C"] == pytest.approx(25.0 + expected_rise, rel=1e-14)
    assert result["free_end_axial_expansion_m"] == pytest.approx(expected_expansion, rel=1e-14)
    assert expected_expansion == pytest.approx(6.887052341597796e-05, rel=1e-12)
    assert result["free_bar_equivalent_stress_Pa"] == 0.0


def test_bar_free_expansion_accounts_for_reference_temperature_offset() -> None:
    base = bar_free_expansion_1d(
        cte_per_K=2.0e-5,
        heat_flow_W=10.0,
        length_m=0.1,
        conductivity_W_mK=60.5,
        area_m2=1.44e-4,
        root_temperature_C=25.0,
        reference_temperature_C=25.0,
    )
    # Reference 22 C: whole bar is 3 K above stress-free temperature at the root.
    offset = bar_free_expansion_1d(
        cte_per_K=2.0e-5,
        heat_flow_W=10.0,
        length_m=0.1,
        conductivity_W_mK=60.5,
        area_m2=1.44e-4,
        root_temperature_C=25.0,
        reference_temperature_C=22.0,
    )
    assert offset["free_end_axial_expansion_m"] - base["free_end_axial_expansion_m"] == pytest.approx(
        2.0e-5 * 3.0 * 0.1, rel=1e-12
    )


def test_bar_free_expansion_scales_linearly_with_heat_flow() -> None:
    def run(q: float) -> float:
        return bar_free_expansion_1d(
            cte_per_K=1.2e-5,
            heat_flow_W=q,
            length_m=0.1,
            conductivity_W_mK=60.5,
            area_m2=1.44e-4,
            root_temperature_C=25.0,
            reference_temperature_C=25.0,
        )["free_end_axial_expansion_m"]

    assert run(20.0) == pytest.approx(2.0 * run(10.0), rel=1e-14)
    assert run(-10.0) == pytest.approx(-run(10.0), rel=1e-14)


@pytest.mark.parametrize(
    "changes",
    [
        dict(cte_per_K=0.0),
        dict(length_m=0.0),
        dict(length_m=-0.1),
        dict(conductivity_W_mK=0.0),
        dict(area_m2=0.0),
        dict(heat_flow_W=float("nan")),
        dict(root_temperature_C=-300.0),
        dict(reference_temperature_C=float("inf")),
        dict(cte_per_K=True),
    ],
)
def test_bar_free_expansion_rejects_invalid_inputs(changes) -> None:
    kwargs = dict(
        cte_per_K=1.2e-5,
        heat_flow_W=10.0,
        length_m=0.1,
        conductivity_W_mK=60.5,
        area_m2=1.44e-4,
        root_temperature_C=25.0,
        reference_temperature_C=25.0,
    )
    kwargs.update(changes)
    with pytest.raises(ValueError):
        bar_free_expansion_1d(**kwargs)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("6.887E-05 [m]", (6.887e-05, "m")),
        ("-1.2E-08 [m]", (-1.2e-08, "m")),
        ("0. [Pa]", (0.0, "Pa")),
        ("139.78421020507813 [C]", (139.78421020507813, "C")),
        (" 3.0E+05 [Pa] ", (3.0e5, "Pa")),
        ("-2.5e-11 [N]", (-2.5e-11, "N")),
        ("1.0 [W m^-1 m^-1]", (1.0, "W m^-1 m^-1")),
    ],
)
def test_parse_quantity_string_accepts_mechanical_quantities(text, expected) -> None:
    value, unit = parse_quantity_string(text)
    assert value == pytest.approx(expected[0], rel=0, abs=0)
    assert unit == expected[1]


@pytest.mark.parametrize("text", ["", "abc", "6.9 [m", "nan [m]", "[m]", "1.0"])
def test_parse_quantity_string_rejects_bad_text(text) -> None:
    with pytest.raises(ValueError):
        parse_quantity_string(text)


def test_parse_quantity_string_requires_str() -> None:
    with pytest.raises(TypeError):
        parse_quantity_string(1.0)  # type: ignore[arg-type]


def test_relative_error_basic_and_invalid() -> None:
    assert relative_error(101.0, 100.0) == pytest.approx(0.01)
    assert relative_error(0.0, 0.0) == 0.0
    assert relative_error(-1.0, 1.0) == pytest.approx(2.0)
    with pytest.raises(ValueError):
        relative_error(float("nan"), 1.0)
    with pytest.raises(ValueError):
        relative_error(1.0, float("inf"))
