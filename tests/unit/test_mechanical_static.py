from __future__ import annotations

import pytest

from cae_auto.ansys.mechanical_static import (
    MechanicalStaticSetup,
    SingleMaterialOverride,
    render_mechanical_static_setup,
)
from cae_auto.ansys.static_readback import render_mechanical_static_readback


def good_setup() -> MechanicalStaticSetup:
    return MechanicalStaticSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        force_face_ids=(362,),
        force_vector_N=(0.0, 100.0, 0.0),
        element_size_mm=2.0,
    )


def test_generated_static_script_contains_explicit_ids_force_and_is_ascii_compilable() -> None:
    script = render_mechanical_static_setup(good_setup())
    assert script.isascii()
    compile(script, "mechanical_static_setup.py", "exec")
    assert "FIXED_FACE_IDS = [368]" in script
    assert "FORCE_FACE_IDS = [362]" in script
    assert "FORCE_VECTOR_N = [0.0, 100.0, 0.0]" in script
    assert "ACTIVE_BODY_INDICES = [1]" in script
    assert "material_mode" in script
    assert "@ROUND_DIR@" in script  # transport layer substitutes at run staging
    assert "@ACTIVE_BODY_INDICES@" not in script
    # Regression from live r03: status must be assigned at module scope after main() succeeds.
    assert 'try:\n    main()\n    status = "OK"\nexcept Exception as exc:' in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_element_size_readback" in script
    assert "mesh_use_adaptive_sizing_readback" in script


def test_static_readback_writes_status_ok_and_fail_payload_with_same_file() -> None:
    script = render_mechanical_static_readback()
    assert script.isascii()
    compile(script, "static_readback.py", "exec")
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script
    assert 'results_after_update.json' in script
    # The failure branch still writes results_after_update.json (not only the txt error log).
    assert script.index("def main(out):") < script.index('OUT["readback_status"] = "FAIL"')
    assert script.rindex('OUT["readback_status"] = "FAIL"') < script.rindex("json.dumps(OUT")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"active_body_indices": ()}, "active_body_indices"),
        ({"active_body_indices": (1, 1)}, "不能重复"),
        ({"fixed_face_ids": ()}, "fixed_face_ids"),
        ({"force_face_ids": (-1,)}, "force_face_ids"),
        ({"force_vector_N": (0.0, 0.0, 0.0)}, "零向量"),
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"element_size_mm": float("nan")}, "element_size_mm"),
        ({"result_prefix": "bad-prefix"}, "result_prefix"),
    ],
)
def test_invalid_static_setup_rejected(changes: dict, message: str) -> None:
    kwargs = {
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "force_face_ids": (362,),
        "force_vector_N": (0.0, 100.0, 0.0),
        "element_size_mm": 2.0,
    }
    kwargs.update(changes)
    with pytest.raises(ValueError, match=message):
        render_mechanical_static_setup(MechanicalStaticSetup(**kwargs))


def test_single_material_override_embeds_values_and_compiles() -> None:
    config = MechanicalStaticSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        force_face_ids=(362,),
        force_vector_N=(0.0, 100.0, 0.0),
        element_size_mm=2.0,
        material=SingleMaterialOverride("ADC12_ALUMINUM_LIKE", 70e9, 0.33, 2700.0),
    )
    script = render_mechanical_static_setup(config)
    compile(script, "mechanical_static_material.py", "exec")
    assert 'MATERIAL_LABEL = "ADC12_ALUMINUM_LIKE"' in script
    assert "MATERIAL_E_PA = 70000000000.0" in script
    assert "MATERIAL_NU = 0.33" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert 'material_record["mode"]' in script
    assert 'status = "OK"' in script


@pytest.mark.parametrize(
    ("material", "message"),
    [
        (SingleMaterialOverride("", 70e9, 0.33, 2700), "ASCII"),
        (SingleMaterialOverride("中文", 70e9, 0.33, 2700), "ASCII"),
        (SingleMaterialOverride("x", 0.0, 0.33, 2700), "youngs_modulus_Pa"),
        (SingleMaterialOverride("x", 70e9, 0.5, 2700), "poisson_ratio"),
        (SingleMaterialOverride("x", 70e9, 0.33, 0.0), "density_kg_m3"),
    ],
)
def test_invalid_material_override_rejected(material: SingleMaterialOverride, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        material.validate()
