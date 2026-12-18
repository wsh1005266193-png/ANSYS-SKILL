from __future__ import annotations

import re
from pathlib import Path

import pytest

from cae_auto.ansys.modal_shock import (
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    ModalShockSetup,
    SRSPoint,
    parse_quantity_string,
    render_modal_shock_journal,
    render_modal_shock_readback,
    render_modal_shock_setup,
    run_modal_shock_linked,
)


def make_config(**overrides) -> ModalShockSetup:
    values = {
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "srs_points": (
            SRSPoint(20.0, 0.2),
            SRSPoint(500.0, 1.0),
            SRSPoint(5000.0, 2.5),
        ),
        "direction": "Y",
        "element_size_mm": 2.0,
        "damping_ratio": 0.02,
        "mode_combination": "CQC",
        "outputs": (OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS),
        "maximum_modes": 6,
        "result_prefix": "shock_case_01",
    }
    values.update(overrides)
    return ModalShockSetup(**values)


def test_render_setup_embeds_explicit_inputs_and_output_choices() -> None:
    script = render_modal_shock_setup(make_config())

    assert script.isascii()
    assert "@ROUND_DIR@" in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert 'RS_DIRECTION = "Y"' in script
    assert "SRS_FREQS_HZ = [20.0, 500.0, 5000.0]" in script
    assert "SRS_ACCEL_G = [0.2, 1.0, 2.5]" in script
    assert "DAMPING_RATIO = 0.02" in script
    assert 'MODE_COMBINATION = "CQC"' in script
    assert "ACTIVE_BODY_INDICES = [1]" in script
    assert "FIXED_FACE_IDS = [368]" in script
    assert "ELEMENT_SIZE_MM = 2.0" in script
    assert "MAXIMUM_MODES = 6" in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = True" in script
    assert "INCLUDE_EQUIVALENT_STRESS = True" in script
    assert "model.AddModalAnalysis()" in script
    assert "ModalEnvironmentRSIC = modal" in script
    assert "AddRSAcceleration()" in script
    assert "AddEquivalentStressRS()" in script
    assert "ModesCombinationType" in script
    assert "ConstantDampingRatio" in script
    assert "SpectrumType.SinglePoint" in script
    assert "solve_out_rs.txt" in script
    assert "solve_out_modal.txt" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "def parse_length_mm(raw):" in script
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_element_size_readback" in script
    assert "mesh_use_adaptive_sizing_readback" in script
    assert 'RES["equivalent_stress_type"] = kind_of(obj)' in script


def test_render_setup_respects_srss_damping_and_single_output() -> None:
    script = render_modal_shock_setup(
        make_config(
            direction="Z",
            damping_ratio=0.05,
            mode_combination="SRSS",
            outputs=(OUTPUT_EQUIVALENT_STRESS,),
        )
    )
    assert 'RS_DIRECTION = "Z"' in script
    assert "DAMPING_RATIO = 0.05" in script
    assert 'MODE_COMBINATION = "SRSS"' in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = False" in script
    assert "INCLUDE_EQUIVALENT_STRESS = True" in script

    script = render_modal_shock_setup(
        make_config(
            direction="X",
            outputs=(OUTPUT_DIRECTIONAL_DEFORMATION,),
        )
    )
    assert 'RS_DIRECTION = "X"' in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = True" in script
    assert "INCLUDE_EQUIVALENT_STRESS = False" in script


def test_render_readback_is_ascii_and_uses_expected_properties() -> None:
    script = render_modal_shock_readback()
    assert script.isascii()
    assert "@ROUND_DIR@" in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert "results_after_update.json" in script
    assert "ModalEnvironmentRSIC" in script
    assert "RSAcceleration" in script
    assert "EquivalentStressRS" in script
    assert "ModesCombinationType" in script
    assert "ConstantDampingRatio" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script


def test_generated_scripts_compile_as_python_source() -> None:
    compile(render_modal_shock_setup(make_config()), "<modal_shock_setup>", "exec")
    compile(render_modal_shock_readback(), "<modal_shock_readback>", "exec")


def test_setup_orders_boundary_then_direction_after_load_data() -> None:
    script = render_modal_shock_setup(make_config())
    load_idx = script.index("field = load.LoadData")
    boundary_idx = script.index("load.BoundaryCondition = RSBoundaryConditionSelectionType.AllSupports")
    direction_idx = script.index("load.Direction = direction_member")
    assert load_idx < boundary_idx < direction_idx


def test_render_journal_creates_linked_modal_response_spectrum_systems(tmp_path: Path) -> None:
    run_dir = tmp_path / "linked_run"
    geometry = tmp_path / "model.stp"
    script = render_modal_shock_journal(run_dir, geometry_file=geometry)
    assert script.isascii()
    assert not set(re.findall(r"@[A-Z0-9_]+@", script))
    assert 'GetTemplate(TemplateName="Modal", Solver="ANSYS")' in script
    assert 'GetTemplate(TemplateName="Response Spectrum", Solver="ANSYS")' in script
    assert "CreateSystemFromTemplateAndSystem(Template=rs_tpl, System=modal)" in script
    assert "SolverLease" not in script
    assert "DONE" in script and "FAILED" in script
    compile(script, "<modal_shock_journal>", "exec")


def test_run_linked_refuses_existing_run_dir(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(FileExistsError):
        run_modal_shock_linked(
            existing,
            geometry_file=tmp_path / "missing.stp",
            config=make_config(),
        )


def test_defaults_match_plan_initial_shock_assumption() -> None:
    config = ModalShockSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        srs_points=(SRSPoint(20.0, 1.0), SRSPoint(20000.0, 1.0)),
        direction="Y",
        element_size_mm=2.0,
    )
    assert config.damping_ratio == pytest.approx(0.02)
    assert config.mode_combination == "CQC"
    assert config.maximum_modes == 6
    assert config.outputs == (
        OUTPUT_DIRECTIONAL_DEFORMATION,
        OUTPUT_EQUIVALENT_STRESS,
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"active_body_indices": ()},
        {"active_body_indices": (-1,)},
        {"active_body_indices": (1, 1)},
        {"active_body_indices": (True,)},
        {"active_body_indices": [1]},
        {"fixed_face_ids": ()},
        {"fixed_face_ids": (368, 368)},
        {"fixed_face_ids": (-2,)},
        {"fixed_face_ids": (True,)},
        {"srs_points": (SRSPoint(20.0, 1.0),)},
        {"srs_points": [SRSPoint(20.0, 1.0), SRSPoint(200.0, 2.0)]},
        {"srs_points": (("20", 1.0), ("200", 2.0))},
        {"srs_points": (SRSPoint(200.0, 1.0), SRSPoint(200.0, 2.0))},
        {"srs_points": (SRSPoint(200.0, 1.0), SRSPoint(20.0, 2.0))},
        {"direction": "Q"},
        {"direction": "y"},
        {"element_size_mm": 0.0},
        {"element_size_mm": -2.0},
        {"element_size_mm": float("nan")},
        {"element_size_mm": float("inf")},
        {"damping_ratio": 0.0},
        {"damping_ratio": 1.0},
        {"damping_ratio": -0.02},
        {"damping_ratio": float("nan")},
        {"damping_ratio": float("inf")},
        {"damping_ratio": True},
        {"mode_combination": "ROSE"},
        {"mode_combination": "cqc"},
        {"mode_combination": ""},
        {"maximum_modes": 0},
        {"maximum_modes": -1},
        {"maximum_modes": True},
        {"outputs": ()},
        {"outputs": ("directional_deformation", "directional_deformation")},
        {"outputs": ("total_deformation",)},
        {"result_prefix": ""},
        {"result_prefix": "bad-prefix"},
        {"result_prefix": "中文"},
        {"result_prefix": "a" * 65},
    ],
)
def test_invalid_config_is_rejected(overrides: dict) -> None:
    with pytest.raises(ValueError):
        make_config(**overrides)


@pytest.mark.parametrize(
    ("frequency_hz", "acceleration_g"),
    [
        (0.0, 1.0),
        (-1.0, 1.0),
        (float("nan"), 1.0),
        (float("inf"), 1.0),
        (True, 1.0),
        (20.0, 0.0),
        (20.0, -0.01),
        (20.0, float("nan")),
        (20.0, float("inf")),
        (20.0, True),
    ],
)
def test_invalid_srs_point_is_rejected(
    frequency_hz: float, acceleration_g: float
) -> None:
    with pytest.raises(ValueError):
        SRSPoint(frequency_hz, acceleration_g)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4.826404619961977E-06 [m]", (4.826404619961977e-06, "m")),
        ("5385393.5 [Pa]", (5385393.5, "Pa")),
        (" 0 [m] ", (0.0, "m")),
        ("1.25 [m s^-2]", (1.25, "m s^-2")),
    ],
)
def test_parse_quantity_string(text: str, expected: tuple[float, str]) -> None:
    value, unit = parse_quantity_string(text)
    assert value == pytest.approx(expected[0])
    assert unit == expected[1]


@pytest.mark.parametrize("text", ["4.2", "NaN [m]", "inf [m]", "[m]", ""])
def test_parse_quantity_string_rejects_invalid(text: str) -> None:
    with pytest.raises(ValueError):
        parse_quantity_string(text)
