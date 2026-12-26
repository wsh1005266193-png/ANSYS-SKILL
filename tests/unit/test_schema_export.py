"""``scripts/export_schemas.py`` 契约导出：可重复、覆盖实际输出、仓库内 schema 最新。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

from cae_auto.pipeline import PipelineOutcome, preview_case
from cae_auto.planning.chain_catalog import list_chains

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_DIR = ROOT / "schemas"
BENCHMARK_CASE = ROOT / "cases" / "_benchmarks" / "bolt_cover_case"


def _load_exporter():
    spec = importlib.util.spec_from_file_location(
        "cae_auto_export_schemas", ROOT / "scripts" / "export_schemas.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_repo_schemas_are_up_to_date() -> None:
    exporter = _load_exporter()
    assert exporter.check_schemas(SCHEMA_DIR) == []
    assert exporter.main(["--check"]) == 0


def test_export_is_deterministic_and_atomic(tmp_path: Path) -> None:
    exporter = _load_exporter()
    assert exporter.main(["--out-dir", str(tmp_path)]) == 0
    first = {path.name: path.read_bytes() for path in sorted(tmp_path.iterdir())}
    assert set(first) == {
        "case_spec.schema.json",
        "chains_response.schema.json",
        "plan_result.schema.json",
        "run_result.schema.json",
    }
    assert exporter.main(["--out-dir", str(tmp_path)]) == 0
    second = {path.name: path.read_bytes() for path in sorted(tmp_path.iterdir())}
    assert first == second
    assert not list(tmp_path.glob("*.tmp"))


def test_check_reports_stale_schema(tmp_path: Path) -> None:
    exporter = _load_exporter()
    (tmp_path / "case_spec.schema.json").write_text("{}", encoding="utf-8")
    assert exporter.main(["--out-dir", str(tmp_path), "--check"]) == 1
    assert exporter.check_schemas(tmp_path) == [
        "case_spec.schema.json",
        "chains_response.schema.json",
        "plan_result.schema.json",
        "run_result.schema.json",
    ]


def test_case_spec_schema_contains_core_fields() -> None:
    schema = json.loads((SCHEMA_DIR / "case_spec.schema.json").read_text(encoding="utf-8"))
    assert schema["$schema"].endswith("2020-12/schema")
    properties = schema["properties"]
    for field in (
        "case_id",
        "analysis_chain",
        "mesh",
        "materials",
        "loads",
        "supports",
        "bolts",
        "thermal",
        "random_vibration",
        "workflow",
    ):
        assert field in properties, f"case_spec.schema.json 缺少字段 {field}"
    assert "definitions" in schema or "$defs" in schema


def test_chains_schema_covers_catalog_entries() -> None:
    schema = json.loads(
        (SCHEMA_DIR / "chains_response.schema.json").read_text(encoding="utf-8")
    )
    chains = list_chains(include_planned=True)
    actual_keys = {key for entry in chains for key in entry}
    declared = set(schema["$defs"]["ChainEntry"]["properties"])
    assert actual_keys <= declared, f"schema 缺少链字段: {sorted(actual_keys - declared)}"
    expected_tokens = sorted(
        {
            token.strip()
            for entry in chains
            for raw in entry.get("required_inputs", [])
            for token in raw.split("|")
            if token.strip()
        }
    )
    assert schema["x-required-inputs"] == expected_tokens


def test_plan_schema_covers_preview_case_output() -> None:
    schema = json.loads(
        (SCHEMA_DIR / "plan_result.schema.json").read_text(encoding="utf-8")
    )
    preview = preview_case(
        BENCHMARK_CASE / "case.yaml",
        inventory_path=BENCHMARK_CASE / "observed_inventory.json",
    )
    missing = sorted(set(preview) - set(schema["properties"]))
    assert not missing, f"plan_result.schema.json 缺少 plan 输出字段: {missing}"


def test_run_schema_covers_pipeline_outcome_fields() -> None:
    schema = json.loads((SCHEMA_DIR / "run_result.schema.json").read_text(encoding="utf-8"))
    fields = {field.name for field in __import__("dataclasses").fields(PipelineOutcome)}
    assert fields <= set(schema["properties"])
    for required in ("case_id", "run_id", "analysis", "status", "run_dir", "transport_ok"):
        assert required in schema["required"]
    # 内层 None 不应把 dict 本身标成 nullable。
    input_hashes: dict[str, Any] = schema["properties"]["input_hashes"]
    assert input_hashes["type"] == "object"
    assert schema["properties"]["metrics"]["type"] == "object"
