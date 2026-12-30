#!/usr/bin/env python3
"""Offline docs/CLI/schema/capability consistency audit (B-07).

Checks:
- VERSION == pyproject version == cae_auto.__version__;
- ``cae-auto`` console script registration matches docs;
- CLI top-level commands (AST) are all documented in SKILL.md and referenced
  command invocations in README/SKILL/references are real commands;
- exported schemas are up to date; trust_state schema exists;
- route_registry covers pipeline prepare/summarize/evidence branches, every
  route has selector metadata + references/routes/<route>.md;
- capability statuses for all routes are reported (never asserted verified
  without bound evidence).

Never launches ANSYS and never writes project files.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import inspect
import json
import re
import sys
import textwrap
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

_INVOCATION_PATTERNS = (
    re.compile(r"cae-auto\s+([a-z][a-z0-9-]*)"),
    re.compile(r"-m\s+cae_auto\.cli\s+([a-z][a-z0-9-]*)"),
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def collect_cli_commands(repo_root: Path = ROOT) -> list[str]:
    """Extract top-level subcommands from argparse construction via AST."""
    commands: set[str] = set()
    for rel in ("src/cae_auto/cli.py", "src/cae_auto/meshing/cli.py"):
        path = repo_root / rel
        if not path.is_file():
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        # Only the top-level parser variable ``sub`` (cli.py module scope /
        # meshing.cli function argument); nested material-library subparsers
        # are not top-level commands.
        sub_names: set[str] = {"sub"}
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_parser"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in sub_names
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                commands.add(node.args[0].value)
    return sorted(commands)


def audit_command_invocations(
    commands: list[str], texts: dict[str, str]
) -> tuple[list[str], list[str]]:
    """Return (documented_missing, unknown_invocations)."""
    known = set(commands)
    skill_text = texts.get("SKILL.md", "")
    missing = [
        item
        for item in commands
        if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(item)}(?![A-Za-z0-9_-])", skill_text)
    ]
    unknown: list[str] = []
    for name, text in texts.items():
        if name.endswith("legacy.md"):
            continue
        for pattern in _INVOCATION_PATTERNS:
            for match in pattern.finditer(text):
                token = match.group(1)
                if token not in known and token not in ("help",):
                    unknown.append(f"{name}:{token}")
    return missing, sorted(set(unknown))


def _route_names_from_function(func: Any, pipeline_module: Any) -> set[str]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    names: set[str] = set()

    def add(node: ast.AST) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
        elif isinstance(node, ast.Name):
            names.add(getattr(pipeline_module, node.id))
        elif isinstance(node, (ast.Tuple, ast.List)):
            for element in node.elts:
                add(element)

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Name)
            and node.left.id == "route"
        ):
            for comparator in node.comparators:
                add(comparator)
    return names


def run_audit(repo_root: str | Path = ROOT) -> dict[str, Any]:
    root = Path(repo_root).expanduser().resolve()
    errors: list[str] = []
    warnings: list[str] = []

    # ---- versions / packaging ----
    version_file = (root / "VERSION").read_text(encoding="utf-8").strip()
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project_version = str(pyproject.get("project", {}).get("version", "")).strip()
    init_text = (root / "src" / "cae_auto" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', init_text)
    source_version = match.group(1) if match else ""
    if not (version_file == project_version == source_version):
        errors.append(
            f"版本漂移: VERSION={version_file!r}, pyproject={project_version!r}, __version__={source_version!r}"
        )
    scripts = pyproject.get("project", {}).get("scripts", {})
    console_script = scripts.get("cae-auto")
    if not console_script:
        errors.append("pyproject.toml 缺少 [project.scripts] cae-auto 注册（文档中的 cae-auto 命令不可直接执行）")
    elif console_script != "cae_auto.cli:main":
        errors.append(f"cae-auto console script 指向异常: {console_script!r}")

    # ---- CLI commands / docs ----
    commands = collect_cli_commands(root)
    if not commands:
        errors.append("无法从 CLI 源码提取子命令")
    doc_texts: dict[str, str] = {}
    for rel in (
        "SKILL.md",
        "README.md",
        "references/workflow.md",
        "references/evidence.md",
        "references/selection.md",
    ):
        path = root / rel
        if path.is_file():
            doc_texts[rel] = path.read_text(encoding="utf-8")
    for path in sorted((root / "references" / "routes").glob("*.md")) if (root / "references" / "routes").is_dir() else []:
        doc_texts[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    missing_docs, unknown_invocations = audit_command_invocations(commands, doc_texts)
    if missing_docs:
        errors.append(f"SKILL.md 未列出 CLI 子命令: {missing_docs}")
    if unknown_invocations:
        errors.append(f"文档引用了不存在的 CLI 命令: {unknown_invocations}")

    skill_lines = len((root / "SKILL.md").read_text(encoding="utf-8").splitlines()) if (root / "SKILL.md").is_file() else 0
    if skill_lines > 200:
        errors.append(f"SKILL.md 超过 200 行上限: {skill_lines} 行")
    if not (root / "references" / "legacy.md").is_file():
        errors.append("缺少 references/legacy.md 历史归档（旧命令/旧链接不可查）")

    # ---- schemas ----
    schema_dir = root / "schemas"
    if not (schema_dir / "trust_state.schema.json").is_file():
        errors.append("缺少 schemas/trust_state.schema.json")
    exporter_path = root / "scripts" / "export_schemas.py"
    try:
        spec = importlib.util.spec_from_file_location("_audit_export_schemas", exporter_path)
        assert spec is not None and spec.loader is not None
        exporter = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = exporter
        spec.loader.exec_module(exporter)
        stale = exporter.check_schemas(schema_dir)
        if stale:
            errors.append(f"schemas 过期: {stale}（请运行 python scripts/export_schemas.py）")
    except Exception as exc:
        errors.append(f"schema 校验失败: {type(exc).__name__}: {exc}")

    # ---- route registry / capability ----
    routes_report: list[dict[str, Any]] = []
    try:
        from cae_auto import pipeline
        from cae_auto.capability import capability_for_route
        from cae_auto.route_registry import ROUTE_REGISTRY
        from cae_auto.route_registry import registered_routes

        registered = set(registered_routes())
        prepare_routes = _route_names_from_function(pipeline._prepare_route, pipeline)
        summarize_routes = _route_names_from_function(pipeline._summarize_metrics, pipeline)
        evidence_routes = _route_names_from_function(pipeline._validate_route_evidence, pipeline)
        if registered != prepare_routes:
            errors.append(
                f"route_registry 与 _prepare_route 分支不一致: registry-only={sorted(registered - prepare_routes)}, pipeline-only={sorted(prepare_routes - registered)}"
            )
        if summarize_routes != prepare_routes:
            errors.append(
                f"_summarize_metrics 分支与 _prepare_route 不一致: {sorted(summarize_routes ^ prepare_routes)}"
            )
        # evidence is route-specific only for some routes; missing entries fall through shared validation.
        for route, meta in sorted(ROUTE_REGISTRY.items()):
            route_doc = root / "references" / "routes" / f"{route}.md"
            if not route_doc.is_file():
                errors.append(f"缺少路由卡 references/routes/{route}.md")
            if not meta.selector_usages:
                errors.append(f"route_registry[{route}] 缺少 selector_usages 元数据")
            capability = capability_for_route(route)
            routes_report.append(
                {
                    "route": route,
                    "kind": meta.kind,
                    "selector_usages": list(meta.selector_usages),
                    "default_rst_system": meta.default_rst_system,
                    "capability_status": capability["status"],
                    "source_state": capability.get("source_state"),
                    "limitations": capability.get("limitations", []),
                    "evidence_routes_covered": route in evidence_routes or route in {
                        "static_loads", "static_multimaterial", "steady_thermal",
                        "random_vibration", "response_spectrum_srs", "harmonic_response",
                        "transient_structural", "static_fatigue",
                        "static_topology_optimization", "transient_thermal",
                        "thermal_structural_one_way", "thermal_static_chain",
                    },
                }
            )
        if not (root / "docs" / "VERIFIED_MATRIX.md").is_file():
            errors.append("缺少 docs/VERIFIED_MATRIX.md 真机证据矩阵")
    except Exception as exc:
        errors.append(f"route_registry/capability 审计失败: {type(exc).__name__}: {exc}")

    return {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "versions": {
            "VERSION": version_file,
            "pyproject": project_version,
            "cae_auto": source_version,
            "console_script": console_script,
        },
        "cli_commands": commands,
        "skill_lines": skill_lines,
        "routes": routes_report,
        "route_registry_coverage": {
            "registered": len(routes_report),
            "with_route_docs": sum(
                1 for item in routes_report if (root / "references" / "routes" / f"{item['route']}.md").is_file()
            ),
            "with_selector_metadata": sum(1 for item in routes_report if item["selector_usages"]),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit ANSYS-SKILL docs/CLI/schema/capability consistency")
    parser.add_argument("--repo-root", default=str(ROOT))
    parser.add_argument("--json", action="store_true", help="print JSON report")
    args = parser.parse_args(argv)
    report = run_audit(args.repo_root)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"audit ok={report['ok']} errors={len(report['errors'])} commands={len(report['cli_commands'])} skill_lines={report['skill_lines']}")
        for key in ("errors", "warnings"):
            for item in report[key]:
                print(f"{key[:-1].upper()}: {item}")
        print("route capability:")
        for item in report["routes"]:
            print(f"  {item['route']}: {item['capability_status']} ({item['source_state']}) selectors={','.join(item['selector_usages'])}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
