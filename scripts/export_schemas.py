#!/usr/bin/env python
"""导出 cae_auto 对外 JSON 契约 schema（供 UI 生成 TS 类型与跨仓一致性校验）。

用法::

    python scripts/export_schemas.py            # 写入仓库 schemas/ 目录
    python scripts/export_schemas.py --check    # 仅校验磁盘 schema 是否最新

输出固定为四个 JSON Schema 文件（Draft 2020-12）：

- ``case_spec.schema.json``      由 Pydantic ``CaseSpec`` 直接生成
- ``chains_response.schema.json`` ``cae-auto chains`` 输出（含 ``x-required-inputs``）
- ``plan_result.schema.json``     ``cae-auto plan`` 输出
- ``run_result.schema.json``      ``cae-auto run-case`` 输出（``PipelineOutcome``）
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from cae_auto.contract.models import CaseSpec  # noqa: E402
from cae_auto.pipeline import PipelineOutcome  # noqa: E402
from cae_auto.planning.chain_catalog import list_chains  # noqa: E402

SCHEMA_DIR = ROOT / "schemas"
SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"

_CHAIN_ENTRY_PROPERTIES: dict[str, dict[str, Any]] = {
    "chain_id": {"type": "string"},
    "title_zh": {"type": "string"},
    "steps": {"type": "array", "items": {"type": "string"}},
    "route": {"type": ["string", "null"]},
    "required_inputs": {"type": "array", "items": {"type": "string"}},
    "edges": {"type": "array", "items": {"type": "object"}},
    "implemented": {"type": "boolean"},
    "verified": {"type": "boolean"},
    "notes": {"type": "string"},
    "evidence": {"type": "string"},
    "link_type": {"type": "string"},
    "status": {"type": "string"},
    "feasibility": {"type": "string"},
    "capability_status": {"type": "string"},
    "capability_limitations": {"type": "array", "items": {"type": "string"}},
}

_PLAN_PROPERTIES: dict[str, dict[str, Any]] = {
    "case_id": {"type": "string"},
    "model_path": {"type": "string"},
    "model_exists": {"type": "boolean"},
    "inventory_path": {"type": "string"},
    "inventory_exists": {"type": "boolean"},
    "requested_families": {"type": "array", "items": {"type": "string"}},
    "materials_count": {"type": "integer"},
    "required_selectors": {"type": "array", "items": {"type": "string"}},
    "missing_selection_rules": {"type": "array", "items": {"type": "string"}},
    "single_route": {"type": ["string", "null"]},
    "one_shot_supported": {"type": "boolean"},
    "next_action": {"type": "string"},
    "next_action_label_zh": {"type": "string"},
    "required_confirmations": {"type": "array", "items": {"type": "string"}},
    "recommended_command": {"type": ["string", "null"]},
    "issues": {"type": "array", "items": {"$ref": "#/$defs/PlanIssue"}},
    "preflight_version": {"type": "string"},
    "route_error": {"type": ["string", "null"]},
    "blockers": {"type": "array", "items": {"type": "string"}},
    "workflow_plan": {"type": ["object", "null"]},
    "analysis_chain": {"type": ["object", "null"]},
    "chain_gate": {"type": ["object", "null"]},
    "chain_options": {"type": "array", "items": {}},
    "chain_audit": {"type": "object"},
    "mesh_gate": {"type": ["object", "null"]},
    "modal_plan": {"type": ["object", "null"]},
    "bolt_resolution": {"type": ["object", "null"]},
    "capability": {"type": "object"},
    "study_binding": {"type": ["object", "null"]},
}


def _schema_for_annotation(text: str) -> dict[str, Any]:
    """把 dataclass 字段的字符串注解（from __future__ annotations）映射为 JSON Schema。"""
    # 只有最外层 `| None` 才表示 nullable；`dict[str, str | None]` 的值可为 null 但 dict 本身不可空。
    nullable = text.strip().endswith("None")
    base = text.replace("| None", "").replace("None |", "").strip()
    if base == "str":
        schema: dict[str, Any] = {"type": "string"}
    elif base == "int":
        schema = {"type": "integer"}
    elif base == "float":
        schema = {"type": "number"}
    elif base == "bool":
        schema = {"type": "boolean"}
    elif base.startswith("dict"):
        schema = {"type": "object", "additionalProperties": True}
    elif base.startswith("tuple"):
        item_type = "string" if "str" in base else "object"
        schema = {"type": "array", "items": {"type": item_type}}
    else:
        schema = {}
    if nullable and "type" in schema and isinstance(schema["type"], str):
        schema = {**schema, "type": [schema["type"], "null"]}
    elif nullable and "anyOf" not in schema:
        schema = {"anyOf": [schema, {"type": "null"}]} if schema else {}
    return schema


def build_case_spec_schema() -> dict[str, Any]:
    schema = CaseSpec.model_json_schema()
    schema["$schema"] = SCHEMA_DIALECT
    return schema


def build_chains_response_schema(chains: list[dict[str, Any]]) -> dict[str, Any]:
    tokens = sorted(
        {
            token.strip()
            for entry in chains
            for raw in entry.get("required_inputs", [])
            for token in raw.split("|")
            if token.strip()
        }
    )
    return {
        "$schema": SCHEMA_DIALECT,
        "title": "ChainsResponse",
        "type": "object",
        "x-required-inputs": tokens,
        "required": ["status", "chains"],
        "properties": {
            "status": {"type": "string"},
            "chains": {
                "type": "array",
                "items": {"$ref": "#/$defs/ChainEntry"},
            },
            "shared_model": {"type": "object"},
        },
        "$defs": {
            "ChainEntry": {
                "type": "object",
                "properties": _CHAIN_ENTRY_PROPERTIES,
                "required": [
                    "chain_id",
                    "title_zh",
                    "steps",
                    "status",
                    "feasibility",
                ],
            }
        },
    }


def build_plan_result_schema() -> dict[str, Any]:
    return {
        "$schema": SCHEMA_DIALECT,
        "title": "PlanResult",
        "type": "object",
        "required": [
            "case_id",
            "next_action",
            "one_shot_supported",
            "issues",
            "blockers",
        ],
        "properties": _PLAN_PROPERTIES,
        "$defs": {
            "PlanIssue": {
                "type": "object",
                "required": ["code", "severity", "message"],
                "properties": {
                    "code": {"type": "string"},
                    "severity": {"type": "string"},
                    "message": {"type": "string"},
                },
            }
        },
    }


def build_run_result_schema() -> dict[str, Any]:
    properties: dict[str, dict[str, Any]] = {}
    required: list[str] = []
    for field in dataclasses.fields(PipelineOutcome):
        properties[field.name] = _schema_for_annotation(str(field.type))
        if (
            field.default is dataclasses.MISSING
            and field.default_factory is dataclasses.MISSING  # type: ignore[misc]
        ):
            required.append(field.name)
    return {
        "$schema": SCHEMA_DIALECT,
        "title": "RunResult",
        "type": "object",
        "required": required,
        "properties": properties,
    }


def build_schemas() -> dict[str, dict[str, Any]]:
    chains = list_chains(include_planned=True)
    return {
        "case_spec.schema.json": build_case_spec_schema(),
        "chains_response.schema.json": build_chains_response_schema(chains),
        "plan_result.schema.json": build_plan_result_schema(),
        "run_result.schema.json": build_run_result_schema(),
    }


def render_schema(schema: dict[str, Any]) -> str:
    return json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def export_schemas(out_dir: Path) -> dict[str, str]:
    rendered = {name: render_schema(schema) for name, schema in build_schemas().items()}
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, text in rendered.items():
        path = out_dir / name
        if path.is_file() and path.read_text(encoding="utf-8") == text:
            continue
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        tmp.replace(path)
    return rendered


def check_schemas(out_dir: Path) -> list[str]:
    stale: list[str] = []
    for name, schema in build_schemas().items():
        path = out_dir / name
        expected = render_schema(schema)
        if not path.is_file() or path.read_text(encoding="utf-8") != expected:
            stale.append(name)
    return stale


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出 cae_auto JSON 契约 schema")
    parser.add_argument("--out-dir", default=str(SCHEMA_DIR), help="输出目录（默认 schemas/）")
    parser.add_argument("--check", action="store_true", help="只校验磁盘 schema 是否最新")
    args = parser.parse_args(argv)
    out_dir = Path(args.out_dir)
    if args.check:
        stale = check_schemas(out_dir)
        if stale:
            print(
                f"schemas 需要重新生成: {', '.join(stale)}；"
                "请运行 python scripts/export_schemas.py",
                file=sys.stderr,
            )
            return 1
        print("schemas 最新")
        return 0
    rendered = export_schemas(out_dir)
    print(f"已导出 {len(rendered)} 个 schema 到 {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
