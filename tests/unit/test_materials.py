from __future__ import annotations

from pathlib import Path

import pytest

from cae_auto.contract import load_case_file
from cae_auto.contract.models import MaterialSpec, StructuralProperties
from cae_auto.materials import (
    ENV_LIBRARY_PATH,
    MaterialIncompleteError,
    MaterialLibraryError,
    MaterialNotFoundError,
    default_material_library,
    load_material_library,
    reset_material_library_cache,
    resolve_structural_material,
)
from cae_auto.planning.modal_random_resolver import build_modal_random_setup_from_case
from cae_auto.planning.multimaterial_resolver import build_multimaterial_static_setup_from_case
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.workflow import plan_workflow

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_default_library_resolves_5052_and_6061_with_aliases() -> None:
    library = load_material_library()
    al5052 = library.get("5052-H34")
    assert al5052 is not None
    assert al5052.properties.youngs_modulus_Pa == pytest.approx(70.3e9)
    assert al5052.properties.poisson_ratio == 0.33
    assert al5052.properties.density_kg_m3 == 2680.0
    assert al5052.properties.yield_strength_Pa == 214e6
    assert al5052.properties.ultimate_strength_Pa == 262e6
    assert library.get("5052H34") == al5052
    assert library.get("5052 h34") == al5052
    assert library.get("al5052-h34") == al5052
    al6061 = library.get("6061-T651")
    assert al6061 is not None
    assert al6061.properties.youngs_modulus_Pa == pytest.approx(68.9e9)
    assert al6061.properties.density_kg_m3 == 2700.0
    assert library.get("6061T651") == al6061
    assert library.get("6061-t651") == al6061
    assert library.get("not-a-grade") is None


def test_resolve_library_filters_unapplied_fields_and_explicit_wins() -> None:
    grade_only = MaterialSpec(target="body:cavity", grade="5052-H34")
    resolved = resolve_structural_material(grade_only)
    assert resolved.source == "library"
    assert resolved.grade == "5052-H34"
    assert resolved.library_source
    props = resolved.properties
    assert props.youngs_modulus_Pa == pytest.approx(70.3e9)
    assert props.poisson_ratio == 0.33
    assert props.density_kg_m3 == 2680.0
    # 结构路由只应用 E/nu/rho，库里的 k/cp/强度元数据不泄漏到 properties
    assert props.thermal_conductivity_W_mK is None
    assert props.specific_heat_J_kgK is None
    assert props.yield_strength_Pa is None
    assert props.ultimate_strength_Pa is None

    explicit_props = StructuralProperties(
        youngs_modulus_Pa=1.0e9,
        poisson_ratio=0.25,
        density_kg_m3=1000.0,
        yield_strength_Pa=5.0e6,
    )
    explicit = MaterialSpec(
        target="body:cavity", grade="5052-H34", properties=explicit_props
    )
    resolved_explicit = resolve_structural_material(explicit)
    assert resolved_explicit.source == "explicit"
    assert resolved_explicit.properties == explicit_props
    assert resolved_explicit.properties.youngs_modulus_Pa == 1.0e9


def test_resolve_unknown_grade_mentions_properties() -> None:
    with pytest.raises(MaterialNotFoundError, match="material.properties") as excinfo:
        resolve_structural_material(MaterialSpec(target="body:x", grade="UNKNOWN-ALLOY"))
    assert "UNKNOWN-ALLOY" in str(excinfo.value)


def test_library_incomplete_when_required_thermal_field_missing(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "lib.yaml",
        """schema_version: "1.0"
materials:
  - grade: TEST-ONLY
    properties:
      youngs_modulus_Pa: 70000000000.0
      poisson_ratio: 0.33
      density_kg_m3: 2700.0
""",
    )
    library = load_material_library(path)
    with pytest.raises(MaterialIncompleteError, match="thermal_conductivity_W_mK"):
        resolve_structural_material(
            MaterialSpec(target="body:x", grade="TEST-ONLY"),
            applied_fields=(
                "youngs_modulus_Pa",
                "poisson_ratio",
                "density_kg_m3",
                "thermal_conductivity_W_mK",
            ),
            library=library,
        )


@pytest.mark.parametrize(
    "content, message",
    [
        ("schema_version: '9.9'\nmaterials: []\n", "schema_version"),
        (
            "schema_version: '1.0'\nmaterials:\n"
            "  - {grade: A, properties: {youngs_modulus_Pa: 1.0}}\n",
            "缺少必填结构物性",
        ),
        (
            "schema_version: '1.0'\nmaterials:\n"
            "  - {grade: A, properties: {youngs_modulus_Pa: 1.0, poisson_ratio: 0.3, density_kg_m3: 1.0}}\n"
            "  - {grade: A, properties: {youngs_modulus_Pa: 1.0, poisson_ratio: 0.3, density_kg_m3: 1.0}}\n",
            "重复牌号",
        ),
        (
            "schema_version: '1.0'\nmaterials:\n"
            "  - {grade: A, aliases: [X], properties: {youngs_modulus_Pa: 1.0, poisson_ratio: 0.3, density_kg_m3: 1.0}}\n"
            "  - {grade: B, aliases: [X], properties: {youngs_modulus_Pa: 1.0, poisson_ratio: 0.3, density_kg_m3: 1.0}}\n",
            "冲突",
        ),
        (
            "schema_version: '1.0'\nmaterials:\n"
            "  - {grade: A, properties: {youngs_modulus_Pa: 1.0, poisson_ratio: 0.3, density_kg_m3: 1.0, bogus: 2.0}}\n",
            "未知字段",
        ),
        (
            "schema_version: '1.0'\nmaterials:\n"
            "  - {grade: A, properties: {youngs_modulus_Pa: -1.0, poisson_ratio: 0.3, density_kg_m3: 1.0}}\n",
            "物性非法",
        ),
    ],
)
def test_library_validation_errors(tmp_path: Path, content: str, message: str) -> None:
    path = _write(tmp_path / "lib.yaml", content)
    with pytest.raises(MaterialLibraryError, match=message):
        load_material_library(path)


def test_env_override_and_cache_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = _write(
        tmp_path / "lib.yaml",
        """schema_version: "1.0"
materials:
  - grade: CUSTOM-1
    properties:
      youngs_modulus_Pa: 123000000000.0
      poisson_ratio: 0.31
      density_kg_m3: 4321.0
""",
    )
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(custom))
    reset_material_library_cache()
    try:
        library = default_material_library()
        assert library.source_path == custom.resolve()
        assert library.get("CUSTOM-1") is not None
        assert library.get("5052-H34") is None
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()
        assert default_material_library().get("5052-H34") is not None


def test_static_loads_resolver_accepts_library_grade_only() -> None:
    fixture = BENCH / "cantilever_loads_case"
    case = load_case_file(fixture / "case.yaml").case
    inventory = __import__("json").loads(
        (fixture / "observed_inventory.json").read_text(encoding="utf-8")
    )
    old = case.materials[0]
    case = case.model_copy(
        update={"materials": [MaterialSpec(target=old.target, grade="5052-H34")]}
    )
    resolved = build_static_loads_setup_from_case(case, inventory, element_size_mm=2.0)
    material = resolved.setup.material
    assert material is not None
    assert material.youngs_modulus_Pa == pytest.approx(70.3e9)
    assert material.poisson_ratio == 0.33
    assert material.density_kg_m3 == 2680.0


def test_random_vibration_resolver_accepts_library_grade_only() -> None:
    fixture = BENCH / "rv_case"
    case = load_case_file(fixture / "case.yaml").case
    inventory = __import__("json").loads(
        (fixture / "observed_inventory.json").read_text(encoding="utf-8")
    )
    old = case.materials[0]
    case = case.model_copy(
        update={"materials": [MaterialSpec(target=old.target, grade="6061-T651")]}
    )
    resolved = build_modal_random_setup_from_case(case, inventory, element_size_mm=2.0)
    material = resolved.setup.material
    assert material.youngs_modulus_Pa == pytest.approx(68.9e9)
    assert material.poisson_ratio == 0.33
    assert material.density_kg_m3 == 2700.0


def test_multimaterial_resolver_accepts_two_library_grades() -> None:
    fixture = BENCH / "two_bar_multimaterial"
    case = load_case_file(fixture / "case.yaml").case
    inventory = __import__("json").loads(
        (fixture / "observed_inventory.json").read_text(encoding="utf-8")
    )
    materials = [
        MaterialSpec(target="body:bar_al", grade="5052-H34"),
        MaterialSpec(target="body:bar_mg", grade="6061-T651"),
    ]
    case = case.model_copy(update={"materials": materials})
    resolved = build_multimaterial_static_setup_from_case(
        case, inventory, element_size_mm=2.0
    )
    moduli = sorted(
        round(m.youngs_modulus_Pa / 1.0e9, 1) for m in resolved.setup.materials
    )
    assert moduli == [68.9, 70.3]
    densities = sorted(round(m.density_kg_m3, 1) for m in resolved.setup.materials)
    assert densities == [2680.0, 2700.0]
    assert {pair[0] for pair in resolved.setup.body_materials} == {0, 1}
    # 同 body 被两个材料选中仍须冲突拒绝
    duplicate = case.model_copy(
        update={
            "materials": [
                MaterialSpec(target="body:bar_al", grade="5052-H34"),
                MaterialSpec(target="body:bar_al", grade="6061-T651"),
            ],
            "loads": case.loads,
        }
    )
    from cae_auto.planning.multimaterial_resolver import BodyMaterialConflictError

    with pytest.raises(BodyMaterialConflictError, match="同时选中"):
        build_multimaterial_static_setup_from_case(
            duplicate, inventory, element_size_mm=2.0
        )


def test_workflow_planner_accepts_library_grade_only_chain() -> None:
    case = load_case_file(BENCH / "prestressed_rv_case" / "case.yaml").case
    old = case.materials[0]
    case = case.model_copy(
        update={"materials": [MaterialSpec(target=old.target, grade="5052-H34")]}
    )
    plan = plan_workflow(case)
    assert plan.route == "static_prestressed_modal_random_vibration"
