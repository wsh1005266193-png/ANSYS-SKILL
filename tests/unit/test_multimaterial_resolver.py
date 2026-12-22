"""Unit tests for the contract-driven multi-material static resolver.

All inventories here are synthetic; the real two-bar benchmark is exercised by
tests/integration/run_case_multimaterial_benchmark.py.
"""

from __future__ import annotations

import copy
import math

import pytest

from cae_auto.ansys.materials_import import (
    LinearElasticMaterial,
    MultiMaterialStaticSetup,
    render_multi_material_readback,
    render_multi_material_static_setup,
)
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    BodyIdsRule,
    BodyNameRule,
    BoltSpec,
    CaseSpec,
    FaceIdsRule,
    FixedSupport,
    ForceLoad,
    GravitySpec,
    HeatSource,
    MaterialSpec,
    ModelSpec,
    MomentLoad,
    PressureLoad,
    PsdPoint,
    RandomVibrationSpec,
    ShockSrsSpec,
    SrsPoint,
    StructuralProperties,
    ThermalSpec,
)
from cae_auto.planning.multimaterial_resolver import (
    BodyMaterialConflictError,
    InvalidMaterialPropertyValue,
    MaterialNameError,
    ResolvedMultiMaterialStaticCase,
    UnsupportedMaterialProperties,
    build_multimaterial_static_setup_from_case,
    derive_material_name,
    derive_material_names,
)
from cae_auto.planning.static_resolver import (
    MissingExplicitMaterialProperties,
    MissingSelectionRule,
    SelectionResolutionError,
    UnsupportedStaticScope,
)


def _body(index: int, name: str, faces: list[tuple[int, float, list[float]]]) -> dict:
    return {
        "index": index,
        "name": name,
        "suppressed": False,
        "vertex_count": 8,
        "vertices_raw": [],
        "volume_raw": 4000.0,
        "mass": "1 [kg]",
        "face_count": len(faces),
        "faces": [
            {"id": face_id, "area_raw": area, "centroid_raw": centroid}
            for face_id, area, centroid in faces
        ],
    }


def _inventory() -> dict:
    return {
        "schema_version": "1.0",
        "active_units": {"Length": "m", "Force": "N", "Stress": "Pa"},
        "body_count": 3,
        "bodies": [
            _body(
                0,
                "Bar_A",
                [
                    (11, 100.0, [0.0, 5.0, 5.0]),
                    (12, 100.0, [40.0, 5.0, 5.0]),
                    (13, 400.0, [20.0, 0.0, 5.0]),
                ],
            ),
            _body(
                1,
                "Bar_B",
                [
                    (21, 100.0, [40.0, 5.0, 5.0]),
                    (22, 100.0, [100.0, 5.0, 5.0]),
                    (23, 600.0, [70.0, 0.0, 5.0]),
                ],
            ),
            _body(
                2,
                "Bracket",
                [
                    (31, 50.0, [10.0, 10.0, 10.0]),
                    (32, 50.0, [20.0, 10.0, 10.0]),
                ],
            ),
        ],
    }


def _props(e: float = 70.0e9, nu: float = 0.33, rho: float = 2700.0, **extra: float) -> StructuralProperties:
    return StructuralProperties(youngs_modulus_Pa=e, poisson_ratio=nu, density_kg_m3=rho, **extra)


def _materials() -> list[MaterialSpec]:
    return [
        MaterialSpec(target="body:A", grade="AL-6061", properties=_props(70.0e9, 0.33, 2700.0)),
        MaterialSpec(target="body:B", grade="MG-AZ31", properties=_props(45.0e9, 0.35, 1800.0)),
    ]


def _selection_rules() -> dict:
    return {
        "body:A": BodyIdsRule(mode="body_ids", ids=[0]),
        "body:B": BodyNameRule(mode="body_name", names=["Bar_B"]),
        "face:root": BodyExtremeCentroidRule(
            mode="body_extreme_centroid", bodies=[0], axis="X", side="min", tolerance_raw=1e-6, min_area_raw=50.0
        ),
        "face:tip": BodyExtremeCentroidRule(
            mode="body_extreme_centroid", bodies=[1], axis="X", side="max"
        ),
    }


def _case(**updates: object) -> CaseSpec:
    data: dict[str, object] = {
        "case_id": "two_bar_unit",
        "model": ModelSpec(file="model.step", units="mm"),
        "materials": _materials(),
        "loads": [ForceLoad(type="force", target="face:tip", vector_N=(1000.0, 0.0, 0.0))],
        "supports": [FixedSupport(type="fixed", target="face:root")],
        "selection_rules": _selection_rules(),
    }
    data.update(updates)
    return CaseSpec(**data)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Happy paths and mapping fidelity
# ---------------------------------------------------------------------------


def test_happy_path_maps_two_materials_and_extreme_centroid_faces() -> None:
    resolved = build_multimaterial_static_setup_from_case(
        _case(), _inventory(), element_size_mm=2.5, result_prefix="case_two_bar"
    )
    assert isinstance(resolved, ResolvedMultiMaterialStaticCase)
    setup = resolved.setup
    assert isinstance(setup, MultiMaterialStaticSetup)
    setup.validate()

    assert [m.name for m in setup.materials] == ["AL-6061", "MG-AZ31"]
    assert [m.youngs_modulus_Pa for m in setup.materials] == [70.0e9, 45.0e9]
    assert [m.poisson_ratio for m in setup.materials] == [0.33, 0.35]
    assert [m.density_kg_m3 for m in setup.materials] == [2700.0, 1800.0]

    assert resolved.active_body_ids == (0, 1)
    assert setup.active_body_indices == (0, 1)
    assert setup.body_materials == ((0, "AL-6061"), (1, "MG-AZ31"))
    assert setup.fixed_face_ids == (11,)
    assert setup.force_face_ids == (22,)
    assert setup.force_vector_N == (1000.0, 0.0, 0.0)
    assert setup.element_size_mm == 2.5
    assert setup.result_prefix == "case_two_bar"

    # Untargeted inventory body 2 is inactive and carries no material assignment.
    assert 2 not in resolved.active_body_ids
    assert all(index != 2 for index, _ in setup.body_materials)

    assert resolved.material_names_by_selector == (("body:A", "AL-6061"), ("body:B", "MG-AZ31"))
    assert [audit.selector for audit in resolved.audits] == ["body:A", "body:B", "face:root", "face:tip"]
    assert resolved.audits[0].resolved_ids == (0,)
    assert resolved.audits[1].resolved_ids == (1,)
    assert resolved.audits[2].resolved_ids == (11,)
    assert resolved.audits[2].detail["extreme_raw"] == pytest.approx(0.0)
    assert resolved.audits[3].resolved_ids == (22,)
    assert resolved.audits[3].detail["extreme_raw"] == pytest.approx(100.0)


def test_rendered_setup_script_is_ascii_compilable_and_preserves_body_mapping() -> None:
    resolved = build_multimaterial_static_setup_from_case(
        _case(), _inventory(), element_size_mm=2.5, result_prefix="case_two_bar"
    )
    script = render_multi_material_static_setup(resolved.setup)
    assert script.isascii()
    compile(script, "mech_setup.py", "exec")
    assert 'BODY_MATERIALS = [[0, "AL-6061"], [1, "MG-AZ31"]]' in script
    assert "ACTIVE_BODY_INDICES = [0, 1]" in script
    assert "FIXED_FACE_IDS = [11]" in script
    assert "FORCE_FACE_IDS = [22]" in script
    assert "FORCE_VECTOR_N = [1000.0, 0.0, 0.0]" in script
    assert "ELEMENT_SIZE_MM = 2.5" in script
    assert 'RESULT_PREFIX = "case_two_bar"' in script
    assert render_multi_material_readback().isascii()


def test_one_material_selector_may_cover_multiple_bodies_and_union_is_sorted() -> None:
    inv = _inventory()
    materials = [
        MaterialSpec(target="body:pair", grade="STEEL-GRADE", properties=_props(200.0e9, 0.30, 7850.0)),
        MaterialSpec(target="body:B", grade="MG-AZ31", properties=_props(45.0e9, 0.35, 1800.0)),
    ]
    rules = {
        "body:pair": BodyIdsRule(mode="body_ids", ids=[2, 0]),
        "body:B": BodyNameRule(mode="body_name", names=["Bar_B"]),
        "face:root": FaceIdsRule(mode="face_ids", ids=[11]),
        "face:tip": FaceIdsRule(mode="face_ids", ids=[22]),
    }
    case = _case(materials=materials, selection_rules=rules)
    resolved = build_multimaterial_static_setup_from_case(case, inv, element_size_mm=1.0)
    assert resolved.active_body_ids == (0, 1, 2)
    assert resolved.setup.body_materials == ((0, "STEEL-GRADE"), (1, "MG-AZ31"), (2, "STEEL-GRADE"))
    assert [m.name for m in resolved.setup.materials] == ["STEEL-GRADE", "MG-AZ31"]
    assert resolved.audits[0].resolved_ids == (0, 2)
    assert resolved.audits[1].resolved_ids == (1,)


def test_to_dict_contains_compile_ready_mapping_audit() -> None:
    resolved = build_multimaterial_static_setup_from_case(
        _case(), _inventory(), element_size_mm=2.5, result_prefix="case_two_bar"
    )
    summary = resolved.to_dict()
    assert summary["active_body_ids"] == [0, 1]
    assert summary["body_materials"] == [
        {"body_index": 0, "material": "AL-6061"},
        {"body_index": 1, "material": "MG-AZ31"},
    ]
    assert summary["material_names_by_selector"] == [
        {"selector": "body:A", "material": "AL-6061"},
        {"selector": "body:B", "material": "MG-AZ31"},
    ]
    assert [audit["selector"] for audit in summary["audits"]] == [
        "body:A",
        "body:B",
        "face:root",
        "face:tip",
    ]


# ---------------------------------------------------------------------------
# Material property contract
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("index", [0, 1])
def test_grade_only_material_is_rejected_without_defaulting(index: int) -> None:
    materials = _materials()
    selector = materials[index].target
    materials[index] = MaterialSpec(target=selector, grade="AL-6061")
    with pytest.raises(MissingExplicitMaterialProperties, match="properties") as excinfo:
        build_multimaterial_static_setup_from_case(_case(materials=materials), _inventory(), element_size_mm=2.0)
    assert selector in str(excinfo.value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("thermal_conductivity_W_mK", 200.0),
        ("specific_heat_J_kgK", 900.0),
        ("yield_strength_Pa", 2.75e8),
        ("ultimate_strength_Pa", 3.1e8),
    ],
)
def test_optional_properties_outside_e_nu_rho_are_rejected_not_ignored(field: str, value: float) -> None:
    materials = _materials()
    bad_selector = materials[0].target
    materials[0] = MaterialSpec(target=bad_selector, grade="AL-6061", properties=_props(**{field: value}))
    with pytest.raises(UnsupportedMaterialProperties, match=field) as excinfo:
        build_multimaterial_static_setup_from_case(_case(materials=materials), _inventory(), element_size_mm=2.0)
    assert bad_selector in str(excinfo.value)


def test_grade_on_material_is_only_a_name_source_and_not_required() -> None:
    materials = [
        MaterialSpec(target="body:A", properties=_props(70.0e9, 0.33, 2700.0)),
        MaterialSpec(target="body:B", grade="镁合金", properties=_props(45.0e9, 0.35, 1800.0)),
    ]
    resolved = build_multimaterial_static_setup_from_case(
        _case(case_id="two_bar_unit", materials=materials), _inventory(), element_size_mm=2.0
    )
    assert [m.name for m in resolved.setup.materials] == ["two_bar_unit_mat1", "two_bar_unit_mat2"]
    assert resolved.setup.body_materials == ((0, "two_bar_unit_mat1"), (1, "two_bar_unit_mat2"))
    assert resolved.material_names_by_selector == (
        ("body:A", "two_bar_unit_mat1"),
        ("body:B", "two_bar_unit_mat2"),
    )


def _good_mat() -> MaterialSpec:
    return MaterialSpec(target="body:B", grade="MG-AZ31", properties=_props(45.0e9, 0.35, 1800.0))


def _constructed_props(**overrides: object) -> StructuralProperties:
    fields: dict[str, object] = {
        "youngs_modulus_Pa": 70.0e9,
        "poisson_ratio": 0.33,
        "density_kg_m3": 2700.0,
    }
    fields.update(overrides)
    props = StructuralProperties.model_construct()  # type: ignore[arg-type]
    for key, value in fields.items():
        object.__setattr__(props, key, value)
    return props


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"youngs_modulus_Pa": 0.0}, "youngs_modulus_Pa"),
        ({"youngs_modulus_Pa": -1.0}, "youngs_modulus_Pa"),
        ({"youngs_modulus_Pa": math.nan}, "youngs_modulus_Pa"),
        ({"youngs_modulus_Pa": math.inf}, "youngs_modulus_Pa"),
        ({"youngs_modulus_Pa": True}, "youngs_modulus_Pa"),
        ({"youngs_modulus_Pa": "70e9"}, "youngs_modulus_Pa"),
        ({"poisson_ratio": 0.5}, "poisson_ratio"),
        ({"poisson_ratio": -1.0}, "poisson_ratio"),
        ({"density_kg_m3": 0.0}, "density_kg_m3"),
        ({"density_kg_m3": -3.0}, "density_kg_m3"),
        ({"density_kg_m3": None}, "缺少必填属性"),
    ],
)
def test_resolver_independently_rejects_invalid_e_nu_rho(overrides: dict[str, object], message: str) -> None:
    bad = MaterialSpec.model_construct(target="body:A", grade="BAD", properties=_constructed_props(**overrides))
    case = _case().model_copy(update={"materials": [bad, _good_mat()]})
    with pytest.raises(InvalidMaterialPropertyValue, match=message):
        build_multimaterial_static_setup_from_case(case, _inventory(), element_size_mm=2.0)


# ---------------------------------------------------------------------------
# Scope: >=2 materials, exactly one force, exactly one fixed support
# ---------------------------------------------------------------------------


def test_single_material_is_rejected_by_multimaterial_resolver() -> None:
    case = _case(materials=[_materials()[0]])
    with pytest.raises(UnsupportedStaticScope, match="至少 2"):
        build_multimaterial_static_setup_from_case(case, _inventory(), element_size_mm=2.0)


@pytest.mark.parametrize(
    "field,value",
    [
        ("thermal", ThermalSpec(sources=[HeatSource(target="body:A", power_W=1.0)])),
        ("bolts", [BoltSpec(id="B1", position_mm=(0.0, 0.0, 0.0))]),
        (
            "random_vibration",
            RandomVibrationSpec(
                direction="Z",
                psd=[PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.01), PsdPoint(frequency_Hz=100.0, psd_g2_Hz=0.001)],
            ),
        ),
        (
            "shock",
            ShockSrsSpec(
                kind="srs",
                direction="Z",
                spectrum=[SrsPoint(frequency_Hz=10.0, acceleration_g=1.0), SrsPoint(frequency_Hz=100.0, acceleration_g=10.0)],
            ),
        ),
    ],
)
def test_unsupported_physics_is_rejected_not_ignored(field: str, value: object) -> None:
    with pytest.raises(UnsupportedStaticScope, match=field):
        build_multimaterial_static_setup_from_case(_case(**{field: value}), _inventory(), element_size_mm=2.0)


def test_gravity_is_accepted_in_multimaterial_resolver() -> None:
    resolved = build_multimaterial_static_setup_from_case(
        _case(loads=[], gravity=GravitySpec(direction=(0.0, 0.0, -1.0), acceleration_m_s2=9.80665)),
        _inventory(),
        element_size_mm=2.0,
    )
    setup = resolved.setup
    assert setup.gravity is not None
    assert setup.gravity.acceleration_vector_m_s2() == pytest.approx((0.0, 0.0, -9.80665))
    assert setup.forces == () and setup.pressures == ()
    assert setup.force_face_ids == ()


def test_multimaterial_accepts_multiple_forces_and_pressure_and_rejects_moment_and_empty() -> None:
    loads = [
        ForceLoad(type="force", target="face:tip", vector_N=(1000.0, 0.0, 0.0)),
        ForceLoad(type="force", target="face:tip", vector_N=(0.0, 10.0, 0.0)),
        PressureLoad(type="pressure", target="face:tip", value_Pa=1000.0),
    ]
    resolved = build_multimaterial_static_setup_from_case(
        _case(loads=loads), _inventory(), element_size_mm=2.0
    )
    setup = resolved.setup
    assert len(setup.forces) == 2
    assert len(setup.pressures) == 1
    assert setup.pressures[0].magnitude_Pa == 1000.0
    # 兼容旧字段：单力场景沿用第一个 force
    assert setup.force_face_ids == setup.forces[0].face_ids
    assert setup.force_vector_N == (1000.0, 0.0, 0.0)

    with pytest.raises(UnsupportedStaticScope, match="至少需要 gravity"):
        build_multimaterial_static_setup_from_case(
            _case(loads=[]), _inventory(), element_size_mm=2.0
        )
    with pytest.raises(UnsupportedStaticScope, match="只支持 force/pressure"):
        build_multimaterial_static_setup_from_case(
            _case(loads=[MomentLoad(type="moment", target="face:tip", vector_Nm=(0.0, 0.0, 1.0))]),
            _inventory(),
            element_size_mm=2.0,
        )


def test_multiple_fixed_supports_rejected() -> None:
    supports = [
        FixedSupport(type="fixed", target="face:root"),
        FixedSupport(type="fixed", target="face:tip"),
    ]
    with pytest.raises(UnsupportedStaticScope, match="一个固定支撑"):
        build_multimaterial_static_setup_from_case(_case(supports=supports), _inventory(), element_size_mm=2.0)


# ---------------------------------------------------------------------------
# Selector resolution and conflicts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("selector", ["body:A", "body:B", "face:root", "face:tip"])
def test_missing_selection_rule_rejected_not_guessed(selector: str) -> None:
    rules = _selection_rules()
    rules.pop(selector)
    with pytest.raises(MissingSelectionRule, match=selector):
        build_multimaterial_static_setup_from_case(_case(selection_rules=rules), _inventory(), element_size_mm=2.0)


def test_unknown_body_and_face_selectors_are_rejected() -> None:
    inv = _inventory()
    missing_body = _case().model_copy(
        update={"selection_rules": {**_selection_rules(), "body:A": BodyIdsRule(mode="body_ids", ids=[99])}}
    )
    with pytest.raises(SelectionResolutionError, match="不存在"):
        build_multimaterial_static_setup_from_case(missing_body, inv, element_size_mm=2.0)

    missing_name = _case().model_copy(
        update={
            "selection_rules": {
                **_selection_rules(),
                "body:B": BodyNameRule(mode="body_name", names=["NoSuchBody"]),
            }
        }
    )
    with pytest.raises(SelectionResolutionError, match="未匹配"):
        build_multimaterial_static_setup_from_case(missing_name, inv, element_size_mm=2.0)

    missing_face = _case().model_copy(
        update={"selection_rules": {**_selection_rules(), "face:root": FaceIdsRule(mode="face_ids", ids=[999])}}
    )
    with pytest.raises(SelectionResolutionError, match="不存在"):
        build_multimaterial_static_setup_from_case(missing_face, inv, element_size_mm=2.0)

    no_candidate = _case().model_copy(
        update={
            "selection_rules": {
                **_selection_rules(),
                "face:tip": BodyExtremeCentroidRule(
                    mode="body_extreme_centroid", bodies=[1], axis="X", side="max", min_area_raw=1e9
                ),
            }
        }
    )
    with pytest.raises(SelectionResolutionError, match="无候选面"):
        build_multimaterial_static_setup_from_case(no_candidate, inv, element_size_mm=2.0)


def test_body_rule_pointing_at_face_target_or_face_rule_at_body_target_rejected() -> None:
    inv = _inventory()
    rules = _selection_rules()
    rules["body:A"] = BodyExtremeCentroidRule(mode="body_extreme_centroid", bodies=[0], axis="X", side="min")
    with pytest.raises(SelectionResolutionError, match="不适用于实体"):
        build_multimaterial_static_setup_from_case(_case(selection_rules=rules), inv, element_size_mm=2.0)

    rules2 = _selection_rules()
    rules2["face:root"] = BodyIdsRule(mode="body_ids", ids=[0])
    with pytest.raises(SelectionResolutionError, match="不适用于面"):
        build_multimaterial_static_setup_from_case(_case(selection_rules=rules2), inv, element_size_mm=2.0)


def test_two_materials_overlapping_on_a_body_are_rejected() -> None:
    materials = [
        MaterialSpec(target="body:A", grade="AL-6061", properties=_props(70.0e9, 0.33, 2700.0)),
        MaterialSpec(target="body:AB", grade="MG-AZ31", properties=_props(45.0e9, 0.35, 1800.0)),
    ]
    rules = {
        **_selection_rules(),
        "body:AB": BodyIdsRule(mode="body_ids", ids=[0, 1]),
    }
    with pytest.raises(BodyMaterialConflictError, match="实体 0") as excinfo:
        build_multimaterial_static_setup_from_case(
            _case(materials=materials, selection_rules=rules), _inventory(), element_size_mm=2.0
        )
    message = str(excinfo.value)
    assert "body:A" in message and "body:AB" in message and "AL-6061" in message and "MG-AZ31" in message


def test_same_selector_used_by_two_materials_is_a_conflict() -> None:
    materials = [
        MaterialSpec(target="body:A", grade="AL-6061", properties=_props(70.0e9, 0.33, 2700.0)),
        MaterialSpec(target="body:A", grade="AL-6063", properties=_props(69.0e9, 0.33, 2700.0)),
    ]
    with pytest.raises(BodyMaterialConflictError, match="实体 0"):
        build_multimaterial_static_setup_from_case(_case(materials=materials), _inventory(), element_size_mm=2.0)


@pytest.mark.parametrize(
    "selector,rule_key",
    [
        ("face:root", "固定支撑"),
        ("face:tip", "力载荷"),
    ],
)
def test_boundary_face_on_inactive_body_is_rejected(selector: str, rule_key: str) -> None:
    rules = {**_selection_rules(), selector: FaceIdsRule(mode="face_ids", ids=[31])}
    with pytest.raises(SelectionResolutionError, match="未激活实体 2") as excinfo:
        build_multimaterial_static_setup_from_case(_case(selection_rules=rules), _inventory(), element_size_mm=2.0)
    assert rule_key in str(excinfo.value)


# ---------------------------------------------------------------------------
# Deterministic ASCII-safe naming
# ---------------------------------------------------------------------------


def test_derive_material_names_sanitizes_ascii_reserved_and_collisions() -> None:
    long_a = "A" * 80
    long_b = "A" * 70
    materials = [
        MaterialSpec(target=f"body:x{i}", grade=grade, properties=_props())
        for i, grade in enumerate(
            [
                "AL/6061-T6",
                "AL_6061-T6",
                "铝合金",
                "Structural Steel",
                "   ",
                long_a,
                long_b,
                "structural steel",
            ]
        )
    ]
    names = derive_material_names("case_x", materials)
    assert names == (
        "AL_6061-T6",
        "AL_6061-T6_mat2",
        "case_x_mat3",
        "case_x_Structural Steel",
        "case_x_mat5",
        "A" * 64,
        "A" * 59 + "_mat7",
        "case_x_structural steel_mat8",
    )
    assert len(names) == len({name.casefold() for name in names})
    for name in names:
        assert name.isascii()
        assert len(name) <= 64
        assert name.casefold() != "structural steel"
        LinearElasticMaterial(name, 1.0, 0.0, 1.0).validate()
    # Deterministic across repeated invocations.
    assert derive_material_names("case_x", materials) == names


def test_derive_material_names_fallback_for_missing_or_overlong_case_id() -> None:
    materials = [
        MaterialSpec(target="body:A", properties=_props()),
        MaterialSpec(target="body:B", grade="---", properties=_props()),
    ]
    assert derive_material_names("beam_01", materials) == ("beam_01_mat1", "beam_01_mat2")
    long_case = "c" * 64
    names = derive_material_names(long_case, materials)
    assert names == ("c" * 59 + "_mat1", "c" * 59 + "_mat2")
    for name in names:
        LinearElasticMaterial(name, 1.0, 0.0, 1.0).validate()


def test_derive_material_name_validates_ordinal() -> None:
    with pytest.raises(ValueError, match="ordinal"):
        derive_material_name("case", "AL", 0)
    with pytest.raises(ValueError, match="ordinal"):
        derive_material_name("case", "AL", True)  # type: ignore[arg-type]


def test_duplicate_grades_with_distinct_properties_stay_distinct_and_preserve_mapping() -> None:
    materials = [
        MaterialSpec(target="body:A", grade="ALLOY", properties=_props(70.0e9, 0.33, 2700.0)),
        MaterialSpec(target="body:B", grade="alloy", properties=_props(45.0e9, 0.35, 1800.0)),
    ]
    resolved = build_multimaterial_static_setup_from_case(
        _case(materials=materials), _inventory(), element_size_mm=2.0
    )
    assert [m.name for m in resolved.setup.materials] == ["ALLOY", "alloy_mat2"]
    assert resolved.setup.body_materials == ((0, "ALLOY"), (1, "alloy_mat2"))
    assert [m.youngs_modulus_Pa for m in resolved.setup.materials] == [70.0e9, 45.0e9]
    assert render_multi_material_static_setup(resolved.setup).isascii()


def test_material_named_with_reserved_grade_still_resolves_and_renders() -> None:
    materials = [
        MaterialSpec(target="body:A", grade="Structural Steel", properties=_props(200.0e9, 0.30, 7850.0)),
        MaterialSpec(target="body:B", grade="CAE_MG_E45", properties=_props(45.0e9, 0.35, 1800.0)),
    ]
    resolved = build_multimaterial_static_setup_from_case(
        _case(materials=materials), _inventory(), element_size_mm=2.0
    )
    names = [m.name for m in resolved.setup.materials]
    assert names == ["two_bar_unit_Structural Steel", "CAE_MG_E45"]
    assert all(name.casefold() != "structural steel" for name in names)
    assert resolved.setup.body_materials == ((0, names[0]), (1, names[1]))
    script = render_multi_material_static_setup(resolved.setup)
    assert script.isascii()
    assert 'BODY_MATERIALS = [[0, "two_bar_unit_Structural Steel"], [1, "CAE_MG_E45"]]' in script


def test_name_validation_failure_is_wrapped_as_material_name_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import cae_auto.planning.multimaterial_resolver as resolver_module

    monkeypatch.setattr(resolver_module, "_is_valid_material_name", lambda name: False)
    with pytest.raises(MaterialNameError, match="LinearElasticMaterial"):
        derive_material_name("case", "AL-6061", 1)


# ---------------------------------------------------------------------------
# Solver parameter validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("element_size_mm", [0.0, -1.0, True, math.nan, math.inf])
def test_invalid_element_size_rejected(element_size_mm: float) -> None:
    with pytest.raises(ValueError, match="element_size_mm"):
        build_multimaterial_static_setup_from_case(_case(), _inventory(), element_size_mm=element_size_mm)


@pytest.mark.parametrize("result_prefix", ["", "bad prefix", "dash-prefix", "非ASCII"])
def test_invalid_result_prefix_rejected(result_prefix: str) -> None:
    with pytest.raises(ValueError, match="result_prefix"):
        build_multimaterial_static_setup_from_case(
            _case(), _inventory(), element_size_mm=2.0, result_prefix=result_prefix
        )


def test_inputs_are_not_mutated() -> None:
    case = _case()
    inv = _inventory()
    case_before = case.model_dump()
    inv_before = copy.deepcopy(inv)
    build_multimaterial_static_setup_from_case(case, inv, element_size_mm=2.0)
    assert case.model_dump() == case_before
    assert inv == inv_before
