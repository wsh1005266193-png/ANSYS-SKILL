from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
import yaml

from cae_auto import engineering_data as ed
from cae_auto.cli import main as cli_main
from cae_auto.materials import (
    ENV_LIBRARY_PATH,
    MaterialLibraryError,
    default_material_library,
    load_material_library,
    reset_material_library_cache,
)


def _mini_library(tmp_path: Path) -> Path:
    path = tmp_path / "material_library.yaml"
    path.write_text(
        """schema_version: "1.0"
materials:
  - grade: TEST-ALLOY
    aliases: [TESTALLOY]
    source: "test source"
    properties:
      youngs_modulus_Pa: 70000000000.0
      poisson_ratio: 0.33
      density_kg_m3: 2700.0
      thermal_conductivity_W_mK: 150.0
      specific_heat_J_kgK: 900.0
      yield_strength_Pa: 250000000.0
      ultimate_strength_Pa: 300000000.0
""",
        encoding="utf-8",
    )
    return path


def test_build_library_xml_contains_full_property_card() -> None:
    xml = ed.build_library_xml()
    assert "<EngineeringData" in xml
    assert "<Name>5052-H34</Name>" in xml
    assert "<Name>6061-T651</Name>" in xml
    assert "<Data>70300000000.0</Data>" in xml
    assert "<Data>138.0</Data>" in xml
    assert "<Data>880.0</Data>" in xml
    assert "<Data>214000000.0</Data>" in xml
    assert "<Data>262000000.0</Data>" in xml
    assert 'Units name="Specific Heat Capacity"' in xml
    assert "Thermal Conductivity" in xml
    assert "Tensile Yield Strength" in xml
    assert "Tensile Ultimate Strength" in xml


def test_sync_engineering_data_library_writes_exact_xml(tmp_path: Path) -> None:
    out = tmp_path / "engd" / "lib.xml"
    path = ed.sync_engineering_data_library(output_path=out)
    assert path == out
    assert path.read_text(encoding="utf-8") == ed.build_library_xml()
    first = path.stat().st_mtime_ns
    ed.sync_engineering_data_library(output_path=out)
    assert path.stat().st_mtime_ns >= first


def test_material_xml_for_override_prefers_matching_library_values() -> None:
    assert ed.material_xml_for_override(None) == ""
    matching = SimpleNamespace(
        label="5052-H34",
        youngs_modulus_Pa=70.3e9,
        poisson_ratio=0.33,
        density_kg_m3=2680.0,
    )
    xml = ed.material_xml_for_override(matching)
    assert "<Name>5052-H34</Name>" in xml
    assert "<Data>138.0</Data>" in xml  # library extras attached when E/nu/rho match
    custom = SimpleNamespace(
        label="5052-H34",
        youngs_modulus_Pa=1.0e9,
        poisson_ratio=0.2,
        density_kg_m3=1000.0,
    )
    xml_custom = ed.material_xml_for_override(custom)
    assert "<Name>5052-H34</Name>" in xml_custom
    assert "<Data>1000000000.0</Data>" in xml_custom
    assert "<Data>138.0</Data>" not in xml_custom


def test_append_material_entry_updates_yaml_and_rejects_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _mini_library(tmp_path)
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(path))
    reset_material_library_cache()
    try:
        _run_append_entry_test(path)
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()


def _run_append_entry_test(path: Path) -> None:
    entry = ed.material_library_yaml_entry(
        grade="NEW-ALLOY",
        youngs_modulus_Pa=68e9,
        poisson_ratio=0.34,
        density_kg_m3=2800.0,
        thermal_conductivity_W_mK=160.0,
        aliases=["NEWALLOY"],
        source="added in test",
    )
    ed.append_material_entry_to_library(entry)
    updated = load_material_library(path)
    found = updated.get("NEW-ALLOY")
    assert found is not None
    assert found.properties.youngs_modulus_Pa == pytest.approx(68e9)
    assert updated.get("NEWALLOY") is found
    before = path.read_bytes()
    with pytest.raises(MaterialLibraryError, match="已存在"):
        ed.append_material_entry_to_library(
            ed.material_library_yaml_entry(
                grade="TEST-ALLOY",
                youngs_modulus_Pa=1.0,
                poisson_ratio=0.3,
                density_kg_m3=1.0,
            )
        )
    assert path.read_bytes() == before


def test_cli_material_library_list_sync_and_add(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library_path = _mini_library(tmp_path)
    xml_path = tmp_path / "lib.xml"
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(library_path))
    monkeypatch.setenv(ed.ENV_LIBRARY_XML_PATH, str(xml_path))
    reset_material_library_cache()
    try:
        rc = cli_main(["material-library", "list"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["materials"][0]["grade"] == "TEST-ALLOY"
        assert payload["engineering_data_xml"] == str(xml_path.resolve())

        rc = cli_main(["material-library", "sync"])
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["material_count"] == 1
        assert xml_path.is_file()
        assert "<Name>TEST-ALLOY</Name>" in xml_path.read_text(encoding="utf-8")

        rc = cli_main(
            [
                "material-library",
                "add",
                "--grade",
                "NEW-GRADE",
                "--e",
                "70000000000",
                "--nu",
                "0.33",
                "--rho",
                "2700",
                "--aliases",
                "NEWGRADE, new grade",
                "--source",
                "cli add",
            ]
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["grade"] == "NEW-GRADE"
        assert payload["material_count"] == 2
        assert "<Name>NEW-GRADE</Name>" in xml_path.read_text(encoding="utf-8")
        raw = yaml.safe_load(library_path.read_text(encoding="utf-8"))
        assert [item["grade"] for item in raw["materials"]] == ["TEST-ALLOY", "NEW-GRADE"]
        # 原有注释与文本仍保留
        assert "aliases: [TESTALLOY]" in library_path.read_text(encoding="utf-8")
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        monkeypatch.delenv(ed.ENV_LIBRARY_XML_PATH, raising=False)
        reset_material_library_cache()
        assert default_material_library().get("5052-H34") is not None


def test_cli_material_library_add_rolls_back_on_sync_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    library_path = _mini_library(tmp_path)
    xml_path = tmp_path / "lib.xml"
    before = library_path.read_bytes()
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(library_path))
    monkeypatch.setenv(ed.ENV_LIBRARY_XML_PATH, str(xml_path))
    reset_material_library_cache()

    def boom(*_args, **_kwargs):
        raise MaterialLibraryError("simulated xml sync failure")

    monkeypatch.setattr(ed, "ensure_engineering_data_synced", boom)
    try:
        rc = cli_main(
            [
                "material-library",
                "add",
                "--grade",
                "ROLLBACK-GRADE",
                "--e",
                "70000000000",
                "--nu",
                "0.33",
                "--rho",
                "2700",
            ]
        )
        payload = json.loads(capsys.readouterr().out)
        assert rc == 2
        assert "回滚" in payload["error"]
        assert library_path.read_bytes() == before
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        monkeypatch.delenv(ed.ENV_LIBRARY_XML_PATH, raising=False)
        reset_material_library_cache()


def _material(**overrides):
    values = dict(
        name="TEST-ALLOY",
        description="valid description",
        youngs_modulus_Pa=70.0e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
    )
    values.update(overrides)
    return ed.EngineeringDataMaterial(**values)


def test_build_materials_xml_rejects_control_characters_and_malformed_content() -> None:
    xml = ed.build_materials_xml([_material()])
    import xml.etree.ElementTree as ET

    ET.fromstring(xml)

    with pytest.raises(MaterialLibraryError, match="控制字符"):
        ed.build_materials_xml([_material(description="bad\x01description")])
    with pytest.raises(MaterialLibraryError, match="控制字符"):
        ed.build_materials_xml([_material(name="BAD\x01NAME")])
    with pytest.raises(MaterialLibraryError, match="控制字符"):
        ed.build_materials_xml([_material(description="bad\ufffedescription")])
    # well-formedness 自检直接拦截非闭合/非法 XML
    with pytest.raises(MaterialLibraryError, match="非法"):
        ed._validate_matml_xml("<EngineeringData><unclosed></EngineeringData>")


def test_sync_invalid_library_keeps_registered_xml_and_cleans_temp(
    tmp_path: Path,
) -> None:
    bad_library = tmp_path / "bad_library.yaml"
    raw = {
        "schema_version": "1.0",
        "materials": [
            {
                "grade": "BAD-XML",
                "aliases": [],
                "source": "bad\x01source",
                "properties": {
                    "youngs_modulus_Pa": 70.0e9,
                    "poisson_ratio": 0.33,
                    "density_kg_m3": 2700.0,
                },
            }
        ],
    }
    bad_library.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    registered_xml = tmp_path / "lib.xml"
    previous = b"<?xml version=\"1.0\"?><EngineeringData version=\"registered\"/>\n"
    registered_xml.write_bytes(previous)

    library = load_material_library(bad_library)
    with pytest.raises(MaterialLibraryError, match="控制字符"):
        ed.sync_engineering_data_library(library=library, output_path=registered_xml)

    assert registered_xml.read_bytes() == previous
    assert [p.name for p in tmp_path.iterdir() if ".tmp" in p.name] == []


def test_append_invalid_candidate_keeps_library_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _mini_library(tmp_path)
    before = path.read_bytes()
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(path))
    reset_material_library_cache()
    monkeypatch.setattr(
        ed, "format_library_entry_yaml", lambda _entry: "  - grade: [unclosed\n"
    )
    try:
        with pytest.raises(MaterialLibraryError, match="追加内容校验失败"):
            ed.append_material_entry_to_library(
                ed.material_library_yaml_entry(
                    grade="NEW-ALLOY",
                    youngs_modulus_Pa=68e9,
                    poisson_ratio=0.34,
                    density_kg_m3=2800.0,
                )
            )
        assert path.read_bytes() == before
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()


def test_append_rolls_back_atomically_after_post_replace_reload_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _mini_library(tmp_path)
    original = path.read_bytes()
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(path))
    reset_material_library_cache()
    real_load = ed.load_material_library
    calls = {"n": 0}

    def flaky_load(target):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("simulated reload failure")
        return real_load(target)

    monkeypatch.setattr(ed, "load_material_library", flaky_load)
    try:
        with pytest.raises(MaterialLibraryError, match="已原子回滚"):
            ed.append_material_entry_to_library(
                ed.material_library_yaml_entry(
                    grade="NEW-ALLOY",
                    youngs_modulus_Pa=68e9,
                    poisson_ratio=0.34,
                    density_kg_m3=2800.0,
                )
            )
        assert calls["n"] == 3
        assert path.read_bytes() == original
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()


def test_append_concurrent_threads_preserve_all_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _mini_library(tmp_path)
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(path))
    reset_material_library_cache()
    real_load = ed.load_material_library
    barrier = threading.Barrier(4)

    def slow_load(target):
        loaded = real_load(target)
        time.sleep(0.05)
        return loaded

    monkeypatch.setattr(ed, "load_material_library", slow_load)
    errors: list[BaseException] = []

    def worker(index: int) -> None:
        try:
            barrier.wait(timeout=10)
            ed.append_material_entry_to_library(
                ed.material_library_yaml_entry(
                    grade=f"GRADE-{index}",
                    youngs_modulus_Pa=68e9,
                    poisson_ratio=0.34,
                    density_kg_m3=2800.0,
                )
            )
        except BaseException as exc:  # noqa: BLE001 - collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(4)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            assert not thread.is_alive()
        assert errors == []
        updated = real_load(path)
        for index in range(4):
            assert updated.get(f"GRADE-{index}") is not None
        assert updated.get("TEST-ALLOY") is not None
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()


def test_append_cross_process_file_lock_serializes(tmp_path: Path) -> None:
    path = _mini_library(tmp_path)
    repo_root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env[ENV_LIBRARY_PATH] = str(path)
    src = str(repo_root / "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    script = (
        "import sys, time\n"
        "from cae_auto.engineering_data import append_material_entry_to_library, "
        "material_library_yaml_entry\n"
        "time.sleep(0.2)\n"
        "append_material_entry_to_library(material_library_yaml_entry("
        "grade=sys.argv[1], youngs_modulus_Pa=68e9, poisson_ratio=0.34, density_kg_m3=2800.0))\n"
    )
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", script, f"PROC-{index}"],
            cwd=str(repo_root),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for index in range(2)
    ]
    results = []
    for proc in procs:
        out, err = proc.communicate(timeout=120)
        results.append((proc.returncode, out, err))
    assert all(rc == 0 for rc, _, _ in results), results
    updated = load_material_library(path)
    for index in range(2):
        assert updated.get(f"PROC-{index}") is not None
    assert updated.get("TEST-ALLOY") is not None


def test_validate_material_rejects_uts_below_yield_and_bad_names() -> None:
    with pytest.raises(MaterialLibraryError, match="ultimate_strength_Pa"):
        ed.build_materials_xml(
            [_material(yield_strength_Pa=300e6, ultimate_strength_Pa=200e6)]
        )
    for bad_name in ("_LEAD", "-LEAD", "BAD/NAME", "Bad@Name"):
        with pytest.raises(MaterialLibraryError, match="字母数字开头"):
            ed.build_materials_xml([_material(name=bad_name)])
    with pytest.raises(MaterialLibraryError, match="首尾空白"):
        ed.build_materials_xml([_material(name="TRAILING ")])
    for reserved in ("Structural Steel", "structural steel", "STRUCTURAL STEEL"):
        with pytest.raises(MaterialLibraryError, match="保留名称"):
            ed.build_materials_xml([_material(name=reserved)])
    with pytest.raises(MaterialLibraryError, match="必须为数值"):
        ed.build_materials_xml([_material(youngs_modulus_Pa="70000000000")])


def test_material_class_override_and_name_rules_align_with_materials_import() -> None:
    xml = ed.build_materials_xml([_material(material_class="Polymer")])
    assert "<Name>Polymer</Name>" in xml

    from cae_auto.ansys import materials_import as mi

    assert ed._MATERIAL_NAME_PATTERN.pattern == mi._NAME_PATTERN.pattern
    assert set(ed._RESERVED_MATERIAL_NAMES) == set(mi._RESERVED_NAMES)


def test_material_override_missing_field_and_explicit_strengths() -> None:
    with pytest.raises(MaterialLibraryError, match="youngs_modulus_Pa"):
        ed.material_xml_for_override(SimpleNamespace(label="5052-H34"))

    explicit = SimpleNamespace(
        label="5052-H34",
        youngs_modulus_Pa=70.3e9,
        poisson_ratio=0.33,
        density_kg_m3=2680.0,
        yield_strength_Pa=200e6,
        ultimate_strength_Pa=250e6,
    )
    xml = ed.material_xml_for_override(explicit)
    assert "<Data>200000000.0</Data>" in xml
    assert "<Data>250000000.0</Data>" in xml
    assert "<Data>214000000.0</Data>" not in xml
    assert "<Data>262000000.0</Data>" not in xml
    # 未提供的 k/cp 仍从库回填
    assert "<Data>138.0</Data>" in xml
    assert "<Data>880.0</Data>" in xml

    partial = SimpleNamespace(
        label="5052-H34",
        youngs_modulus_Pa=70.3e9,
        poisson_ratio=0.33,
        density_kg_m3=2680.0,
        thermal_conductivity_W_mK=99.0,
    )
    xml_partial = ed.material_xml_for_override(partial)
    assert "<Data>99.0</Data>" in xml_partial
    assert "<Data>138.0</Data>" not in xml_partial
    assert "<Data>880.0</Data>" in xml_partial


def test_format_library_entry_yaml_uses_yaml_float_scalars() -> None:
    entry = {
        "grade": "EDGE-FLOAT",
        "properties": {
            "youngs_modulus_Pa": 7e10,
            "poisson_ratio": 0.3,
            "density_kg_m3": 2700.0,
            "thermal_conductivity_W_mK": 1e-05,
            "specific_heat_J_kgK": 1e100,
            "yield_strength_Pa": 2.5e-07,
        },
    }
    text = ed.format_library_entry_yaml(entry)
    parsed = yaml.safe_load("schema_version: '1.0'\nmaterials:\n" + text)
    props = parsed["materials"][0]["properties"]
    assert isinstance(props["thermal_conductivity_W_mK"], float)
    assert props["thermal_conductivity_W_mK"] == pytest.approx(1e-05)
    assert isinstance(props["specific_heat_J_kgK"], float)
    assert props["specific_heat_J_kgK"] == pytest.approx(1e100)
    assert isinstance(props["yield_strength_Pa"], float)
    assert props["yield_strength_Pa"] == pytest.approx(2.5e-07)

    negative = {
        "grade": "NEG-FLOAT",
        "properties": {
            "youngs_modulus_Pa": -1e-05,
            "poisson_ratio": -0.3,
            "density_kg_m3": -2700.0,
        },
    }
    parsed_neg = yaml.safe_load(
        "schema_version: '1.0'\nmaterials:\n" + ed.format_library_entry_yaml(negative)
    )
    neg_props = parsed_neg["materials"][0]["properties"]
    assert isinstance(neg_props["youngs_modulus_Pa"], float)
    assert neg_props["youngs_modulus_Pa"] == pytest.approx(-1e-05)

    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(MaterialLibraryError, match="有限数"):
            ed.format_library_entry_yaml(
                {"grade": "BAD", "properties": {"youngs_modulus_Pa": bad}}
            )


def test_append_handles_tiny_scientific_values_and_rejects_inf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _mini_library(tmp_path)
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(path))
    reset_material_library_cache()
    try:
        ed.append_material_entry_to_library(
            ed.material_library_yaml_entry(
                grade="TINY-ALLOY",
                youngs_modulus_Pa=68e9,
                poisson_ratio=0.34,
                density_kg_m3=2800.0,
                thermal_conductivity_W_mK=1e-05,
                specific_heat_J_kgK=1e100,
            )
        )
        loaded = load_material_library(path).get("TINY-ALLOY")
        assert loaded is not None
        assert isinstance(loaded.properties.thermal_conductivity_W_mK, float)
        assert loaded.properties.thermal_conductivity_W_mK == pytest.approx(1e-05)
        assert loaded.properties.specific_heat_J_kgK == pytest.approx(1e100)

        before = path.read_bytes()
        with pytest.raises(MaterialLibraryError, match="有限数"):
            ed.append_material_entry_to_library(
                ed.material_library_yaml_entry(
                    grade="INF-ALLOY",
                    youngs_modulus_Pa=68e9,
                    poisson_ratio=0.34,
                    density_kg_m3=2800.0,
                    thermal_conductivity_W_mK=float("inf"),
                )
            )
        assert path.read_bytes() == before
        assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()


def test_sync_xml_embeds_library_sha256_and_ensure_uses_content_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_path = _mini_library(tmp_path)
    xml_path = tmp_path / "lib.xml"
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(lib_path))
    monkeypatch.setenv(ed.ENV_LIBRARY_XML_PATH, str(xml_path))
    reset_material_library_cache()
    try:
        source_sha = hashlib.sha256(lib_path.read_bytes()).hexdigest()
        path = ed.sync_engineering_data_library()
        text = path.read_text(encoding="utf-8")
        assert f"cae_auto.library_sha256: {source_sha}" in text

        # 源库内容变了但 mtime 被回拨得比 XML 旧：内容哈希必须驱动重建。
        lib_path.write_text(
            lib_path.read_text(encoding="utf-8").replace(
                "70000000000.0", "71000000000.0"
            ),
            encoding="utf-8",
        )
        xml_mtime = path.stat().st_mtime
        os.utime(lib_path, (xml_mtime - 100, xml_mtime - 100))
        reset_material_library_cache()
        assert ed.ensure_engineering_data_synced() == path
        rebuilt = path.read_text(encoding="utf-8")
        assert "<Data>71000000000.0</Data>" in rebuilt
        new_sha = hashlib.sha256(lib_path.read_bytes()).hexdigest()
        assert new_sha != source_sha
        assert f"cae_auto.library_sha256: {new_sha}" in rebuilt

        before_mtime = path.stat().st_mtime_ns
        assert ed.ensure_engineering_data_synced() == path
        assert path.stat().st_mtime_ns == before_mtime
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        monkeypatch.delenv(ed.ENV_LIBRARY_XML_PATH, raising=False)
        reset_material_library_cache()


def test_ensure_engineering_data_rejects_missing_library_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_path = _mini_library(tmp_path)
    library = load_material_library(lib_path)
    xml_path = tmp_path / "lib.xml"
    monkeypatch.setenv(ed.ENV_LIBRARY_XML_PATH, str(xml_path))
    lib_path.unlink()
    with pytest.raises(MaterialLibraryError, match="源文件不存在"):
        ed.ensure_engineering_data_synced(library=library)
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(lib_path))
    with pytest.raises(MaterialLibraryError, match="源文件不存在"):
        ed.ensure_engineering_data_synced()
    monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
    monkeypatch.delenv(ed.ENV_LIBRARY_XML_PATH, raising=False)


def test_ensure_keeps_legacy_xml_without_hash_when_newer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_path = _mini_library(tmp_path)
    xml_path = tmp_path / "legacy.xml"
    legacy = b'<?xml version="1.0" encoding="UTF-8"?><EngineeringData/>\n'
    xml_path.write_bytes(legacy)
    now = time.time()
    os.utime(lib_path, (now - 100, now - 100))
    os.utime(xml_path, (now, now))
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(lib_path))
    monkeypatch.setenv(ed.ENV_LIBRARY_XML_PATH, str(xml_path))
    reset_material_library_cache()
    try:
        assert ed.ensure_engineering_data_synced() == xml_path
        assert xml_path.read_bytes() == legacy
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        monkeypatch.delenv(ed.ENV_LIBRARY_XML_PATH, raising=False)
        reset_material_library_cache()


def test_sync_fsyncs_parent_and_uses_shared_readable_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib_path = _mini_library(tmp_path)
    xml_path = tmp_path / "shared" / "lib.xml"
    monkeypatch.setenv(ENV_LIBRARY_PATH, str(lib_path))
    reset_material_library_cache()
    fsynced: list[Path] = []
    monkeypatch.setattr(ed, "_fsync_directory", lambda directory: fsynced.append(Path(directory)))
    try:
        out = ed.sync_engineering_data_library(output_path=xml_path)
    finally:
        monkeypatch.delenv(ENV_LIBRARY_PATH, raising=False)
        reset_material_library_cache()
    assert fsynced == [xml_path.parent]
    if os.name != "nt":
        assert (out.stat().st_mode & 0o777) == 0o644
