from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    BodyNameRule,
    FaceIdsRule,
    GravitySpec,
    MaterialSpec,
    PressureLoad,
    StructuralProperties,
)
from cae_auto.planning import (
    MissingExplicitMaterialProperties,
    MissingSelectionRule,
    SelectionResolutionError,
    UnsupportedStaticScope,
    build_static_setup_from_case,
)
from cae_auto.planning.static_resolver import resolve_body_selector, resolve_face_selector

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_static"


@pytest.fixture(scope="module")
def case():
    return load_case_file(CASE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def test_case_yaml_resolves_to_real_fixture_ids(case, inventory) -> None:
    resolved = build_static_setup_from_case(case, inventory, element_size_mm=2.0)
    setup = resolved.setup
    assert resolved.active_body_ids == (1,)
    assert setup.active_body_indices == (1,)
    assert setup.fixed_face_ids == (368,)
    assert setup.force_face_ids == (362,)
    assert setup.force_vector_N == (0.0, 100.0, 0.0)
    assert setup.element_size_mm == 2.0
    assert setup.material is not None
    assert setup.material.label == "AL-LIKE-E70"
    assert setup.material.youngs_modulus_Pa == 70.0e9
    by_selector = {a.selector: a for a in resolved.audits}
    assert by_selector["face:F_fixed"].resolved_ids == (368,)
    assert by_selector["face:F_fixed"].detail["axis"] == "X"
    assert by_selector["face:F_load"].resolved_ids == (362,)
    assert by_selector["face:F_load"].detail["extreme_raw"] == pytest.approx(0.0)


def test_explicit_face_ids_and_body_name_rules(case, inventory) -> None:
    case2 = case.model_copy(
        update={
            "selection_rules": {
                **case.selection_rules,
                "face:F_fixed": FaceIdsRule(mode="face_ids", ids=[368]),
                "body:beam": BodyNameRule(mode="body_name", names=["Base|Cantilever"]),
            }
        }
    )
    ids, audit = resolve_face_selector(case2, "face:F_fixed", inventory)
    assert ids == [368]
    assert audit.resolved_ids == (368,)
    body_ids, body_audit = resolve_body_selector(case2, "body:beam", inventory)
    assert body_ids == [1]
    assert body_audit.resolved_ids == (1,)


def test_missing_rule_is_rejected_not_guessed(case, inventory) -> None:
    rules = dict(case.selection_rules)
    rules.pop("face:F_fixed")
    broken = case.model_copy(update={"selection_rules": rules})
    with pytest.raises(MissingSelectionRule, match="face:F_fixed"):
        build_static_setup_from_case(broken, inventory, element_size_mm=2.0)


def test_nonexistent_face_id_and_mismatched_rule_type_rejected(case, inventory) -> None:
    missing_id = case.model_copy(
        update={
            "selection_rules": {
                **case.selection_rules,
                "face:F_fixed": FaceIdsRule(mode="face_ids", ids=[999999]),
            }
        }
    )
    with pytest.raises(SelectionResolutionError, match="不存在"):
        resolve_face_selector(missing_id, "face:F_fixed", inventory)
    mismatched = case.model_copy(
        update={
            "selection_rules": {
                **case.selection_rules,
                "face:F_fixed": BodyNameRule(mode="body_name", names=["Base|Cantilever"]),
            }
        }
    )
    with pytest.raises(SelectionResolutionError, match="不适用于面"):
        resolve_face_selector(mismatched, "face:F_fixed", inventory)


def test_extreme_centroid_no_candidates_rejected(case, inventory) -> None:
    rule = BodyExtremeCentroidRule(
        mode="body_extreme_centroid", bodies=[1], axis="X", side="min", min_area_raw=1e12
    )
    broken = case.model_copy(update={"selection_rules": {**case.selection_rules, "face:F_fixed": rule}})
    with pytest.raises(SelectionResolutionError, match="无候选面"):
        resolve_face_selector(broken, "face:F_fixed", inventory)


def test_grade_only_material_is_not_silently_defaulted(case, inventory) -> None:
    material = MaterialSpec(target="body:beam", grade="AL-LIKE-E70")
    c = case.model_copy(update={"materials": [material]})
    with pytest.raises(MissingExplicitMaterialProperties, match="properties"):
        build_static_setup_from_case(c, inventory, element_size_mm=2.0)


def test_multimaterial_is_explicitly_rejected_for_now(case, inventory) -> None:
    props = StructuralProperties(
        youngs_modulus_Pa=70e9, poisson_ratio=0.33, density_kg_m3=2700.0
    )
    mats = [
        MaterialSpec(target="body:beam", grade="A", properties=props),
        MaterialSpec(target="body:beam", grade="B", properties=props),
    ]
    c = case.model_copy(update={"materials": mats})
    with pytest.raises(UnsupportedStaticScope, match="单材料"):
        build_static_setup_from_case(c, inventory, element_size_mm=2.0)


def test_non_static_inputs_are_explicitly_rejected_not_ignored(case, inventory) -> None:
    c = case.model_copy(update={"gravity": GravitySpec(direction=(0.0, 0.0, -1.0))})
    with pytest.raises(UnsupportedStaticScope, match="gravity"):
        build_static_setup_from_case(c, inventory, element_size_mm=2.0)
    load = PressureLoad(type="pressure", target="face:F_load", value_Pa=1000.0)
    c2 = case.model_copy(update={"loads": [load]})
    with pytest.raises(UnsupportedStaticScope, match="单个 force"):
        build_static_setup_from_case(c2, inventory, element_size_mm=2.0)
