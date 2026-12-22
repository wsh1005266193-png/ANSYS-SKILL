from __future__ import annotations

import json
from pathlib import Path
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
