from __future__ import annotations

import re

import pytest

from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.modal_random import (
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    ModalRandomSetup,
    PSDPoint,
    extract_modal_frequencies,
    extract_psd_values,
    extract_rv_frequencies,
    parse_quantity_string,
    render_modal_random_readback,
    render_modal_random_setup,
)


def make_config(**overrides) -> ModalRandomSetup:
    values = {
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "psd_points": (
            PSDPoint(20.0, 0.01),
            PSDPoint(200.0, 0.02),
            PSDPoint(2000.0, 0.005),
        ),
        "direction": "Z",
        "element_size_mm": 2.0,
        "outputs": (OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS),
        "maximum_modes": 6,
        "linearity_scale_factor": 4.0,
        "result_prefix": "rv_case_01",
    }
    values.update(overrides)
    return ModalRandomSetup(**values)


def test_render_setup_embeds_explicit_inputs_and_output_choices() -> None:
    script = render_modal_random_setup(make_config())

    assert script.isascii()
    assert '@ROUND_DIR@' in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert "PSD_DIRECTION = \"Z\"" in script
    assert "PSD_FREQS_HZ = [20.0, 200.0, 2000.0]" in script
    assert "PSD_LEVELS_G2_PER_HZ = [0.01, 0.02, 0.005]" in script
    assert "ACTIVE_BODY_INDICES = [1]" in script
    assert "FIXED_FACE_IDS = [368]" in script
    assert "ELEMENT_SIZE_MM = 2.0" in script
    assert "MAXIMUM_MODES = 6" in script
    assert "LINEARITY_SCALE_FACTOR = 4.0" in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = True" in script
    assert "INCLUDE_EQUIVALENT_STRESS = True" in script
    assert "model.AddModalAnalysis()" in script
    assert "ModalEnvironmentPSDIC = modal" in script
    assert "solve_out_rv_scaled.txt" in script
    assert "solve_out_rv_baseline.txt" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "def parse_length_mm(raw):" in script
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_element_size_readback" in script
    assert "mesh_use_adaptive_sizing_readback" in script
    # Only active bodies' material names define the override scope.
    assert "active_bodies.append(bodies[index])" in script
    assert "one pre-existing material on active bodies" in script
    assert 'RES["equivalent_stress_type"] = kind_of(obj)' in script


def test_render_setup_respects_single_output_choice() -> None:
    script = render_modal_random_setup(
        make_config(
            direction="X",
            outputs=(OUTPUT_EQUIVALENT_STRESS,),
        )
    )
    assert "PSD_DIRECTION = \"X\"" in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = False" in script
    assert "INCLUDE_EQUIVALENT_STRESS = True" in script

    script = render_modal_random_setup(
        make_config(
            direction="Y",
            outputs=(OUTPUT_DIRECTIONAL_DEFORMATION,),
        )
    )
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = True" in script
    assert "INCLUDE_EQUIVALENT_STRESS = False" in script


def test_readback_render_is_ascii_and_only_uses_round_dir_token() -> None:
    script = render_modal_random_readback()
    assert script.isascii()
    assert '@ROUND_DIR@' in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert "results_after_update.json" in script
    assert "ModalEnvironmentPSDIC" in script
    assert "EquivalentStressPSD" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script


def test_generated_scripts_compile_as_python_source() -> None:
    compile(render_modal_random_setup(make_config()), "<modal_random_setup>", "exec")
    compile(render_modal_random_readback(), "<modal_random_readback>", "exec")


@pytest.mark.parametrize(
    "overrides",
    [
        {"active_body_indices": ()},
        {"active_body_indices": (-1,)},
        {"active_body_indices": (1, 1)},
        {"active_body_indices": (True,)},
        {"fixed_face_ids": ()},
        {"fixed_face_ids": (368, 368)},
        {"fixed_face_ids": (-2,)},
        {"psd_points": (PSDPoint(20.0, 0.01),)},
        {"psd_points": (PSDPoint(200.0, 0.01), PSDPoint(200.0, 0.02))},
        {"psd_points": (PSDPoint(200.0, 0.01), PSDPoint(20.0, 0.02))},
        {"direction": "Q"},
        {"direction": "y"},
        {"element_size_mm": 0.0},
        {"element_size_mm": float("nan")},
        {"maximum_modes": 0},
        {"maximum_modes": True},
        {"linearity_scale_factor": 1.0},
        {"linearity_scale_factor": float("inf")},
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
    ("frequency_hz", "level_g2_per_hz"),
    [
        (0.0, 0.01),
        (-1.0, 0.01),
        (float("nan"), 0.01),
        (20.0, 0.0),
        (20.0, -0.01),
        (20.0, float("inf")),
    ],
)
def test_invalid_psd_point_is_rejected(
    frequency_hz: float, level_g2_per_hz: float
) -> None:
    with pytest.raises(ValueError):
        PSDPoint(frequency_hz, level_g2_per_hz)


MODAL_SOLVE_SAMPLE = """
 *** FREQUENCIES FROM BLOCK LANCZOS ITERATION ***

  MODE    FREQUENCY (HERTZ)


    1     723.7238001822
    2     1761.800913656
    3     4240.101660487

   *** ELEMENT RESULT CALCULATION TIMES
"""


def test_extract_modal_frequencies_parses_blank_lines_and_stops_at_next_block() -> None:
    assert extract_modal_frequencies(MODAL_SOLVE_SAMPLE) == (
        723.7238001822,
        1761.800913656,
        4240.101660487,
    )


def test_extract_modal_frequencies_rejects_missing_table() -> None:
    with pytest.raises(ValueError):
        extract_modal_frequencies("RUN COMPLETED")


RV_FREQ_SAMPLE = """
 FREQUENCIES USED FOR RANDOM VIBRATION SOLUTION

  MODE   FREQUENCY

     1    723.724
     2    1761.80
     3    4240.10

 PERFORM INTEGRATION FOR DISPLACEMENT-TYPE QUANTITIES
"""


def test_extract_rv_frequencies_parses_used_mode_table() -> None:
    assert extract_rv_frequencies(RV_FREQ_SAMPLE) == pytest.approx(
        (723.724, 1761.80, 4240.10)
    )


def test_extract_rv_frequencies_rejects_modal_table_instead() -> None:
    with pytest.raises(ValueError):
        extract_rv_frequencies(MODAL_SOLVE_SAMPLE)


def test_extract_psd_values_supports_one_or_multiple_psdval_rows() -> None:
    one_row = """
 PSD VALUES (DIAGONAL) FOR TABLE  1
   PSDVAL =   0.10000E-01   0.10000E-01
   PSDVAL =   0.40000E-01   0.40000E-01
"""
    assert extract_psd_values(one_row) == pytest.approx((0.01, 0.01, 0.04, 0.04))
    with pytest.raises(ValueError):
        extract_psd_values("no psd table")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("4.826404619961977E-06 [m]", (4.826404619961977e-06, "m")),
        ("-5.3853935E+06 [Pa]", (-5385393.5, "Pa")),
        (" 0 [m] ", (0.0, "m")),
        ("1.25e-3 [gravity gravity Hz^-1]", (1.25e-3, "gravity gravity Hz^-1")),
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


def test_render_setup_default_material_is_backward_compatible() -> None:
    script = render_modal_random_setup(make_config())
    assert "MATERIAL_ENABLED = False" in script
    assert 'MATERIAL_LABEL = ""' in script
    assert "MATERIAL_E_PA = 0.0" in script
    assert "MATERIAL_NU = 0.0" in script
    assert "MATERIAL_DENSITY = 0.0" in script
    assert "configure_material(model)" in script


def test_render_setup_embeds_material_override() -> None:
    override = SingleMaterialOverride(
        label="AL-LIKE-E70",
        youngs_modulus_Pa=70.0e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
    )
    script = render_modal_random_setup(make_config(material=override))
    assert script.isascii()
    assert "MATERIAL_ENABLED = True" in script
    assert 'MATERIAL_LABEL = "AL-LIKE-E70"' in script
    assert "MATERIAL_E_PA = 70000000000.0" in script
    assert "MATERIAL_NU = 0.33" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert "GetEngineeringDataMaterial()" in script
    assert "material_before_override" in script
    assert "material_applied" in script
    compile(script, "<modal_random_material_setup>", "exec")


def test_readback_records_material_snapshot() -> None:
    script = render_modal_random_readback()
    assert "materials_json" in script
    assert "model.Materials.GetChildren" in script


@pytest.mark.parametrize(
    "material",
    [
        "not-a-material",
        SingleMaterialOverride(
            label="中文标签",
            youngs_modulus_Pa=70.0e9,
            poisson_ratio=0.33,
            density_kg_m3=2700.0,
        ),
        SingleMaterialOverride(
            label="BAD-E",
            youngs_modulus_Pa=0.0,
            poisson_ratio=0.33,
            density_kg_m3=2700.0,
        ),
        SingleMaterialOverride(
            label="BAD-NU",
            youngs_modulus_Pa=70.0e9,
            poisson_ratio=0.5,
            density_kg_m3=2700.0,
        ),
        SingleMaterialOverride(
            label="BAD-RHO",
            youngs_modulus_Pa=70.0e9,
            poisson_ratio=0.33,
            density_kg_m3=0.0,
        ),
    ],
)
def test_invalid_material_override_rejected(material) -> None:
    with pytest.raises(ValueError, match="material"):
        make_config(material=material)


def test_prestressed_templates_cover_mesh_material_scope_and_result_type() -> None:
    import json
    from pathlib import Path

    from cae_auto.ansys.prestressed_modal_random import (
        render_prestressed_modal_random_readback,
        render_prestressed_modal_random_setup,
    )
    from cae_auto.contract import load_case_file
    from cae_auto.planning import build_prestressed_modal_random_setup_from_case

    chain = Path(__file__).resolve().parents[2] / "cases" / "_benchmarks" / "prestressed_rv_case"
    case = load_case_file(chain / "case.yaml").case
    inventory = json.loads((chain / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_prestressed_modal_random_setup_from_case(case, inventory, element_size_mm=2.0)
    setup = render_prestressed_modal_random_setup(resolved.setup)
    readback = render_prestressed_modal_random_readback()
    assert setup.isascii() and readback.isascii()
    compile(setup, "<prestressed_setup_check>", "exec")
    compile(readback, "<prestressed_readback_check>", "exec")
    assert setup.index("mesh.UseAdaptiveSizing = False") < setup.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "def parse_length_mm(raw):" in setup
    assert "mesh_element_size_requested_mm" in setup
    assert "mesh_element_size_readback" in setup
    assert "mesh_use_adaptive_sizing_readback" in setup
    assert "active_bodies.append(bodies[index])" in setup
    assert "one pre-existing material on active bodies" in setup
    # After solve the real result object type replaces the early "Object" readback.
    assert 'RES["equivalent_stress_type"] = kind_of(obj)' in setup
    assert 'OUT["readback_status"] = "OK"' in readback
    assert 'OUT["readback_status"] = "FAIL"' in readback
    assert 'OUT["error"] = repr(exc)' in readback
