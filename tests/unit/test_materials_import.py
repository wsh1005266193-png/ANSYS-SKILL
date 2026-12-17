from __future__ import annotations

from cae_auto.ansys.materials_import import (
    LinearElasticMaterial,
    MultiMaterialStaticSetup,
    build_matml_library,
    render_multi_material_static_setup,
)


def test_body_material_casefold_validation_is_canonicalized_for_runtime() -> None:
    material = LinearElasticMaterial("CAE_Al_Alloy", 70e9, 0.33, 2700.0)
    config = MultiMaterialStaticSetup(
        materials=(material,),
        body_materials=((0, "cae_al_alloy"),),
        active_body_indices=(0,),
        fixed_face_ids=(24,),
        force_face_ids=(25,),
        force_vector_N=(0.0, 0.0, -10.0),
        element_size_mm=2.0,
    )
    script = render_multi_material_static_setup(config)
    assert script.isascii()
    assert "BODY_MATERIALS = [[0, \"CAE_Al_Alloy\"]]" in script
    assert "cae_al_alloy" not in script


def test_matml_library_contains_unique_materials_and_elastic_constants() -> None:
    xml = build_matml_library(
        (
            LinearElasticMaterial("CAE_Al_Alloy", 70e9, 0.33, 2700.0),
            LinearElasticMaterial("CAE_Mg_Alloy", 45e9, 0.35, 1800.0),
        )
    )
    assert xml.isascii()
    assert xml.count("<Material>") == 2
    assert "CAE_Al_Alloy" in xml and "CAE_Mg_Alloy" in xml
    assert xml.index("CAE_Al_Alloy") < xml.index("CAE_Mg_Alloy")
