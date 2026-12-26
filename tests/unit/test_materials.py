from __future__ import annotations

import json
import os
from pathlib import Path
import threading
import time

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


def test_default_library_includes_kb_metal_grades() -> None:
    library = load_material_library()
    assert len(library.entries) >= 46
    q235 = library.get("Q235")
    assert q235 is not None
    assert q235.properties.youngs_modulus_Pa == pytest.approx(210e9)
    assert q235.properties.yield_strength_Pa == 235e6
    assert library.get("Q235B") == q235

    states = {library.get(name).grade for name in ("6061-T4", "6061-T6", "6061-T651") if library.get(name)}
    assert states == {"6061-T4", "6061-T6", "6061-T651"}
    al6061_t6 = library.get("6061-T6")
    assert al6061_t6.properties.thermal_conductivity_W_mK == 167.0
    assert al6061_t6.properties.specific_heat_J_kgK == 896.0
    assert library.get("LY12").grade == "2024-T3"
    assert library.get("sus304").grade == "304"
    tc4 = library.get("Ti-6Al-4V")
    assert tc4 is not None
    assert tc4.properties.density_kg_m3 == 4430.0
    assert tc4.properties.youngs_modulus_Pa == pytest.approx(110e9)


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


def _library_with_grade(
    path: Path, grade: str, *, aliases: list[str] | None = None, e_pa: float = 70e9
) -> Path:
    alias_text = (
        "    aliases: [" + ", ".join(json.dumps(a, ensure_ascii=False) for a in aliases) + "]\n"
        if aliases
        else ""
    )
    return _write(
        path,
        f"""schema_version: "1.0"
materials:
  - grade: {json.dumps(grade, ensure_ascii=False)}
{alias_text}    properties:
      youngs_modulus_Pa: {e_pa}
      poisson_ratio: 0.33
      density_kg_m3: 2700.0
""",
    )


@pytest.mark.parametrize(
    "grade, message",
    [
        ("A" * 65, "超过 64 字符"),
        ("铝合金", "ASCII"),
        ("BAD\x01GRADE", "控制字符"),
    ],
)
def test_library_rejects_overlong_or_non_ascii_grade(
    tmp_path: Path, grade: str, message: str
) -> None:
    path = _library_with_grade(tmp_path / "lib.yaml", grade)
    with pytest.raises(MaterialLibraryError, match=message):
        load_material_library(path)


@pytest.mark.parametrize(
    "alias, message",
    [("A" * 65, "超过 64 字符"), ("别名", "ASCII")],
)
def test_library_rejects_bad_alias_labels(
    tmp_path: Path, alias: str, message: str
) -> None:
    path = _library_with_grade(
        tmp_path / "lib.yaml", "GOOD-GRADE", aliases=[alias]
    )
    with pytest.raises(MaterialLibraryError, match=message):
        load_material_library(path)


def test_default_library_cache_key_tracks_path_and_mtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_a = _library_with_grade(tmp_path / "lib_a.yaml", "CUSTOM-A", e_pa=1e9)
    lib_b = _library_with_grade(tmp_path / "lib_b.yaml", "CUSTOM-B", e_pa=2e9)
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(lib_a))
    reset_material_library_cache()
    try:
        first = default_material_library()
        assert first.source_path == lib_a.resolve()
        assert first.get("CUSTOM-A") is not None

        # 环境变量切换路径后无需手动 reset 也能失效缓存
        monkeypatch.setenv(ENV_LIBRARY_PATH, str(lib_b))
        second = default_material_library()
        assert second is not first
        assert second.source_path == lib_b.resolve()
        assert second.get("CUSTOM-B") is not None

        # 同一路径内容/mtime 变化后无需手动 reset
        _library_with_grade(lib_b, "CUSTOM-B", e_pa=3e9)
        stat = lib_b.stat()
        os.utime(lib_b, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
        third = default_material_library()
        assert third is not second
        entry = third.get("CUSTOM-B")
        assert entry is not None
        assert entry.properties.youngs_modulus_Pa == pytest.approx(3e9)
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()


def test_default_library_cache_loads_once_across_threads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _library_with_grade(tmp_path / "lib.yaml", "THREAD-GRADE")
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(path))
    reset_material_library_cache()
    import cae_auto.materials as materials

    real_load = materials.load_material_library
    calls = {"n": 0}
    calls_lock = threading.Lock()

    def slow_load(*args, **kwargs):
        with calls_lock:
            calls["n"] += 1
        time.sleep(0.05)
        return real_load(*args, **kwargs)

    monkeypatch.setattr(materials, "load_material_library", slow_load)
    barrier = threading.Barrier(4)
    results: list[object] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            barrier.wait(timeout=10)
            results.append(default_material_library())
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            assert not thread.is_alive()
        assert errors == []
        assert calls["n"] == 1
        assert len(results) == 4
        assert len({id(item) for item in results}) == 1
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()
