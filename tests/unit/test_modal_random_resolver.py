from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.modal_random import (
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    PSDPoint,
    render_modal_random_readback,
    render_modal_random_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BoltSpec,
    BodyIdsRule,
    BodyNameRule,
    FaceIdsRule,
    ForceLoad,
    GravitySpec,
    HeatSource,
    MaterialSpec,
    PressureLoad,
    PsdPoint,
    ShockPsdSpec,
    ShockSrsSpec,
    ShockTimeHistorySpec,
    SrsPoint,
    StructuralProperties,
    ThermalSpec,
    TimeHistoryPoint,
)
from cae_auto.planning.modal_random_resolver import (
    MissingRandomMaterialProperties,
    MissingRandomVibrationSpec,
    ModalRandomMappingError,
    UnsupportedRandomVibrationScope,
    build_modal_random_setup_from_case,
)
from cae_auto.planning.static_resolver import (
    MissingSelectionRule,
    SelectionResolutionError,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "rv_case"
PROPS = StructuralProperties(
    youngs_modulus_Pa=70.0e9, poisson_ratio=0.33, density_kg_m3=2700.0
)


@pytest.fixture(scope="module")
def case():
    return load_case_file(FIXTURE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads(
        (FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8")
    )


def build(case, inventory, **overrides):
    kwargs = {"element_size_mm": 2.0}
    kwargs.update(overrides)
    return build_modal_random_setup_from_case(case, inventory, **kwargs)


def with_rv(case, **updates):
    return case.model_copy(
        update={"random_vibration": case.random_vibration.model_copy(update=updates)}
    )


def with_rules(case, **updates):
    return case.model_copy(update={"selection_rules": {**case.selection_rules, **updates}})


def test_fixture_yaml_resolves_to_expected_setup(case, inventory) -> None:
    resolved = build(case, inventory)
    setup = resolved.setup

    assert resolved.active_body_ids == (1,)
    assert setup.active_body_indices == (1,)
    assert setup.fixed_face_ids == (368,)
    assert setup.direction == "Y"
    assert setup.psd_points == (PSDPoint(20.0, 0.01), PSDPoint(20000.0, 0.01))
    assert setup.element_size_mm == 2.0
    assert setup.outputs == (OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS)
    assert setup.maximum_modes == 6
    assert setup.linearity_scale_factor == 4.0
    assert setup.result_prefix == "rv_cantilever_modal_rv_case"
    assert setup.material == SingleMaterialOverride(
        label="AL-LIKE-E70",
        youngs_modulus_Pa=70.0e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
    )

    audits = {audit.selector: audit for audit in resolved.audits}
    assert set(audits) == {"body:beam", "face:F_fixed"}
    body_audit = audits["body:beam"]
    assert body_audit.mode == "body_name"
    assert body_audit.resolved_ids == (1,)
    assert body_audit.candidate_count == 2
    assert body_audit.detail == {"requested_names": ["Base|Cantilever"]}
    face_audit = audits["face:F_fixed"]
    assert face_audit.mode == "body_extreme_centroid"
    assert face_audit.resolved_ids == (368,)
    assert face_audit.detail["extreme_raw"] == pytest.approx(-50.0)
    assert face_audit.detail["tolerance_raw"] == pytest.approx(1.0e-6)
    assert face_audit.detail["selected"] == [
        {"face_id": 368, "coordinate_raw": -50.0, "area_raw": 125.0}
    ]

    assert len(resolved.assumptions) == 5
    joined = " ".join(resolved.assumptions)
    assert "0.01" in joined and "1%" in joined and "AL-LIKE-E70" in joined


def test_resolved_case_to_dict_is_json_serializable(case, inventory) -> None:
    resolved = build(case, inventory)
    payload = resolved.to_dict()
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    restored = json.loads(text)
    assert restored["active_body_ids"] == [1]
    assert restored["setup"]["fixed_face_ids"] == [368]
    assert restored["setup"]["psd_points"] == [
        {"frequency_hz": 20.0, "level_g2_per_hz": 0.01},
        {"frequency_hz": 20000.0, "level_g2_per_hz": 0.01},
    ]
    assert restored["setup"]["material"]["label"] == "AL-LIKE-E70"
    assert restored["audits"][0]["resolved_ids"] == [1]


@pytest.mark.parametrize("axis", ["X", "Y", "Z"])
def test_positive_directions_map_to_module_axes(case, inventory, axis: str) -> None:
    resolved = build(with_rv(case, direction=axis), inventory)
    assert resolved.setup.direction == axis


@pytest.mark.parametrize("axis", ["-X", "-Y", "-Z"])
def test_negative_directions_are_rejected_not_sign_stripped(
    case, inventory, axis: str
) -> None:
    with pytest.raises(UnsupportedRandomVibrationScope, match="负方向"):
        build(with_rv(case, direction=axis), inventory)


def test_psd_points_are_converted_field_by_field(case, inventory) -> None:
    rv = case.random_vibration.model_copy(
        update={
            "psd": [
                PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.001),
                PsdPoint(frequency_Hz=100.0, psd_g2_Hz=0.02),
                PsdPoint(frequency_Hz=1000.0, psd_g2_Hz=0.005),
            ]
        }
    )
    resolved = build(case.model_copy(update={"random_vibration": rv}), inventory)
    assert resolved.setup.psd_points == (
        PSDPoint(10.0, 0.001),
        PSDPoint(100.0, 0.02),
        PSDPoint(1000.0, 0.005),
    )


def test_zero_psd_ordinate_rejected(case, inventory) -> None:
    rv = case.random_vibration.model_copy(
        update={
            "psd": [
                PsdPoint(frequency_Hz=20.0, psd_g2_Hz=0.0),
                PsdPoint(frequency_Hz=20000.0, psd_g2_Hz=0.01),
            ]
        }
    )
    with pytest.raises(UnsupportedRandomVibrationScope, match=r"psd\[0\]"):
        build(case.model_copy(update={"random_vibration": rv}), inventory)


@pytest.mark.parametrize("damping", [0.01, 0.02, 0.05])
def test_damping_ratio_rejected_not_silently_ignored(
    case, inventory, damping: float
) -> None:
    with pytest.raises(UnsupportedRandomVibrationScope, match="damping_ratio") as info:
        build(with_rv(case, damping_ratio=damping), inventory)
    assert "尚未参数化" in str(info.value)
    assert "0.01" in str(info.value)


def _shock_specs():
    return [
        pytest.param(
            ShockSrsSpec(
                kind="srs",
                direction="Y",
                damping_ratio=0.02,
                spectrum=[
                    SrsPoint(frequency_Hz=100.0, acceleration_g=20.0),
                    SrsPoint(frequency_Hz=2000.0, acceleration_g=500.0),
                ],
            ),
            id="srs",
        ),
        pytest.param(
            ShockTimeHistorySpec(
                kind="time_history",
                direction="Y",
                samples=[
                    TimeHistoryPoint(time_s=0.0, acceleration_g=0.0),
                    TimeHistoryPoint(time_s=0.001, acceleration_g=1.0),
                    TimeHistoryPoint(time_s=0.002, acceleration_g=0.0),
                ],
            ),
            id="time_history",
        ),
        pytest.param(
            ShockPsdSpec(
                kind="psd",
                direction="Z",
                psd=[
                    PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.1),
                    PsdPoint(frequency_Hz=1000.0, psd_g2_Hz=0.01),
                ],
            ),
            id="psd",
        ),
    ]


@pytest.mark.parametrize("shock", _shock_specs())
def test_any_non_null_shock_is_rejected(case, inventory, shock) -> None:
    with pytest.raises(UnsupportedRandomVibrationScope, match="shock"):
        build(case.model_copy(update={"shock": shock}), inventory)


@pytest.mark.parametrize(
    ("updates", "token"),
    [
        ({"gravity": GravitySpec(direction=(0.0, 0.0, -1.0))}, "gravity"),
        (
            {
                "thermal": ThermalSpec(
                    sources=[HeatSource(target="body:beam", power_W=10.0)]
                )
            },
            "thermal",
        ),
        ({"bolts": [BoltSpec(id="B1", position_mm=(10.0, 0.0, 0.0))]}, "bolts"),
        (
            {
                "loads": [
                    ForceLoad(
                        type="force",
                        target="face:F_fixed",
                        vector_N=(0.0, 0.0, -10.0),
                    )
                ]
            },
            "loads",
        ),
        (
            {
                "loads": [
                    PressureLoad(type="pressure", target="face:F_fixed", value_Pa=1000.0)
                ]
            },
            "loads",
        ),
    ],
)
def test_extra_physics_and_static_loads_are_rejected(
    case, inventory, updates: dict, token: str
) -> None:
    with pytest.raises(UnsupportedRandomVibrationScope, match=token):
        build(case.model_copy(update=updates), inventory)


def test_multiple_unsupported_fields_are_all_reported(case, inventory) -> None:
    broken = case.model_copy(
        update={
            "gravity": GravitySpec(direction=(0.0, 0.0, -1.0)),
            "bolts": [BoltSpec(id="B1", position_mm=(10.0, 0.0, 0.0))],
            "loads": [
                ForceLoad(
                    type="force", target="face:F_fixed", vector_N=(0.0, 0.0, -10.0)
                )
            ],
        }
    )
    broken = broken.model_copy(
        update={
            "random_vibration": broken.random_vibration.model_copy(
                update={"damping_ratio": 0.02}
            )
        }
    )
    with pytest.raises(UnsupportedRandomVibrationScope) as info:
        build(broken, inventory)
    message = str(info.value)
    for token in ("loads", "gravity", "bolts", "damping_ratio"):
        assert token in message


def test_missing_random_vibration_spec_rejected(case, inventory) -> None:
    with pytest.raises(MissingRandomVibrationSpec, match="random_vibration"):
        build(case.model_copy(update={"random_vibration": None}), inventory)


def test_multimaterial_and_grade_only_material_rejected(case, inventory) -> None:
    second = MaterialSpec(target="body:beam", grade="A", properties=PROPS)
    multi = case.model_copy(update={"materials": [*case.materials, second]})
    with pytest.raises(UnsupportedRandomVibrationScope, match="单材料"):
        build(multi, inventory)

    grade_only = case.model_copy(
        update={"materials": [MaterialSpec(target="body:beam", grade="AL-LIKE-E70")]}
    )
    with pytest.raises(MissingRandomMaterialProperties, match="properties"):
        build(grade_only, inventory)


def test_properties_only_material_uses_fallback_label(case, inventory) -> None:
    material = MaterialSpec(target="body:beam", properties=PROPS)
    resolved = build(case.model_copy(update={"materials": [material]}), inventory)
    assert resolved.setup.material is not None
    assert resolved.setup.material.label == "cantilever_modal_rv_case_mat1"
    assert resolved.setup.material.youngs_modulus_Pa == 70.0e9


def test_non_ascii_grade_uses_fallback_label(case, inventory) -> None:
    material = MaterialSpec(target="body:beam", grade="铝-E70", properties=PROPS)
    resolved = build(case.model_copy(update={"materials": [material]}), inventory)
    assert resolved.setup.material is not None
    assert resolved.setup.material.label == "cantilever_modal_rv_case_mat1"


def test_multiple_resolved_bodies_are_rejected(case, inventory) -> None:
    two_bodies = with_rules(
        case, **{"body:beam": BodyIdsRule(mode="body_ids", ids=[0, 1])}
    )
    with pytest.raises(UnsupportedRandomVibrationScope, match="单个活动体") as info:
        build(two_bodies, inventory)
    assert "2 个实体" in str(info.value)


def test_fixed_face_on_non_active_body_is_rejected(case, inventory) -> None:
    base_only = with_rules(
        case, **{"body:beam": BodyNameRule(mode="body_name", names=["Base|Base"])}
    )
    with pytest.raises(UnsupportedRandomVibrationScope, match="不属于活动体") as info:
        build(base_only, inventory)
    assert "[368]" in str(info.value)


def test_supports_scope_is_limited_to_single_fixed_entry(case, inventory) -> None:
    one = case.supports[0]
    two = case.model_copy(update={"supports": [one, one]})
    with pytest.raises(UnsupportedRandomVibrationScope, match="单个 fixed support"):
        build(two, inventory)
    zero = case.model_copy(update={"supports": []})
    with pytest.raises(UnsupportedRandomVibrationScope, match="收到 0 个"):
        build(zero, inventory)


def test_missing_or_invalid_selection_rules_are_reported(case, inventory) -> None:
    no_face_rule = case.model_copy(
        update={
            "selection_rules": {
                key: value
                for key, value in case.selection_rules.items()
                if key != "face:F_fixed"
            }
        }
    )
    with pytest.raises(MissingSelectionRule, match="face:F_fixed"):
        build(no_face_rule, inventory)

    no_body_rule = case.model_copy(
        update={
            "selection_rules": {
                key: value
                for key, value in case.selection_rules.items()
                if key != "body:beam"
            }
        }
    )
    with pytest.raises(MissingSelectionRule, match="body:beam"):
        build(no_body_rule, inventory)

    missing_face = with_rules(
        case, **{"face:F_fixed": FaceIdsRule(mode="face_ids", ids=[999999])}
    )
    with pytest.raises(SelectionResolutionError, match="不存在"):
        build(missing_face, inventory)

    wrong_face_rule = with_rules(
        case,
        **{"face:F_fixed": BodyNameRule(mode="body_name", names=["Base|Cantilever"])},
    )
    with pytest.raises(SelectionResolutionError, match="不适用于面"):
        build(wrong_face_rule, inventory)

    wrong_body_rule = with_rules(
        case, **{"body:beam": FaceIdsRule(mode="face_ids", ids=[368])}
    )
    with pytest.raises(SelectionResolutionError, match="不适用于实体"):
        build(wrong_body_rule, inventory)


def test_default_result_prefix_sanitizes_case_id(case, inventory) -> None:
    renamed = case.model_copy(update={"case_id": "rv-case.01"})
    resolved = build(renamed, inventory)
    assert resolved.setup.result_prefix == "rv_rv_case_01"


def test_explicit_overrides_are_passed_through_and_rendered(case, inventory) -> None:
    resolved = build(
        case,
        inventory,
        element_size_mm=1.5,
        maximum_modes=8,
        outputs=(OUTPUT_EQUIVALENT_STRESS,),
        linearity_scale_factor=2.0,
        result_prefix="explicit_prefix",
    )
    setup = resolved.setup
    assert setup.element_size_mm == 1.5
    assert setup.maximum_modes == 8
    assert setup.outputs == (OUTPUT_EQUIVALENT_STRESS,)
    assert setup.linearity_scale_factor == 2.0
    assert setup.result_prefix == "explicit_prefix"
    assert setup.material is not None

    script = render_modal_random_setup(setup)
    assert script.isascii()
    assert 'MATERIAL_ENABLED = True' in script
    assert 'MATERIAL_LABEL = "AL-LIKE-E70"' in script
    assert "MATERIAL_E_PA = 70000000000.0" in script
    assert "MATERIAL_NU = 0.33" in script
    assert "MATERIAL_DENSITY = 2700.0" in script
    assert "INCLUDE_DIRECTIONAL_DEFORMATION = False" in script
    assert "INCLUDE_EQUIVALENT_STRESS = True" in script
    assert "MAXIMUM_MODES = 8" in script
    assert "ELEMENT_SIZE_MM = 1.5" in script
    assert "LINEARITY_SCALE_FACTOR = 2.0" in script
    assert 'RESULT_PREFIX = "explicit_prefix"' in script
    assert "configure_material(model)" in script
    assert "GetEngineeringDataMaterial()" in script
    assert "model.Materials.RefreshMaterials()" in script
    assert "material_before_override" in script
    assert "material_applied" in script
    compile(script, "<resolved_rv_setup>", "exec")

    readback = render_modal_random_readback()
    assert "materials_json" in readback
    assert "material_count" in readback
    compile(readback, "<resolved_rv_readback>", "exec")


@pytest.mark.parametrize(
    ("outputs", "match"),
    [
        ((), "不能为空"),
        ((OUTPUT_EQUIVALENT_STRESS, OUTPUT_EQUIVALENT_STRESS), "不能重复"),
        (("total_deformation",), "不支持项"),
    ],
)
def test_invalid_outputs_rejected(case, inventory, outputs, match: str) -> None:
    with pytest.raises(ModalRandomMappingError, match=match):
        build(case, inventory, outputs=outputs)


def test_fixture_matches_copied_solver_geometry() -> None:
    geometry = FIXTURE_DIR / "input" / "Cantilever.stp"
    original = (
        ROOT / "cases" / "_benchmarks" / "cantilever_static" / "input" / "Cantilever.stp"
    )
    assert geometry.is_file()
    assert geometry.read_bytes() == original.read_bytes()
    assert case_has_expected_selectors()


def case_has_expected_selectors() -> bool:
    case = load_case_file(FIXTURE_DIR / "case.yaml").case
    fixed = case.selection_rules["face:F_fixed"]
    return (
        case.case_id == "cantilever_modal_rv_case"
        and fixed.mode == "body_extreme_centroid"
        and fixed.bodies == [1]
        and fixed.axis == "X"
        and fixed.side == "min"
        and fixed.min_area_raw == 100.0
    )
