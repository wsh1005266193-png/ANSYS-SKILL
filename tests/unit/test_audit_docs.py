"""B-07 docs/CLI/schema/route-registry audit tests."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_audit():
    path = ROOT / "scripts" / "audit_docs.py"
    spec = importlib.util.spec_from_file_location("audit_docs_module", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_audit_docs_passes_on_repo() -> None:
    audit = _load_audit()
    report = audit.run_audit(ROOT)
    assert report["errors"] == [], report["errors"]
    assert report["ok"] is True
    assert report["versions"]["VERSION"] == report["versions"]["pyproject"] == report["versions"]["cae_auto"]
    assert report["versions"]["console_script"] == "cae_auto.cli:main"
    assert report["skill_lines"] <= 200
    assert report["route_registry_coverage"]["registered"] == report["route_registry_coverage"]["with_route_docs"]
    assert report["route_registry_coverage"]["registered"] == report["route_registry_coverage"]["with_selector_metadata"]


def test_cli_commands_exclude_nested_material_actions() -> None:
    audit = _load_audit()
    commands = audit.collect_cli_commands(ROOT)
    assert "clean-selection-review" in commands
    assert "mesh-structural" in commands
    assert "mesh-thermal" in commands
    assert "material-library" in commands
    # nested material-library subactions are not top-level commands
    assert "list" not in commands
    assert "add" not in commands


def test_command_audit_detects_missing_and_unknown_commands() -> None:
    audit = _load_audit()
    missing, unknown = audit.audit_command_invocations(
        ["plan", "run-case"],
        {
            "SKILL.md": "只写了 runs-case 和 plan",
            "README.md": "cae-auto plan; cae-auto bogus-command",
        },
    )
    assert "run-case" in missing
    assert any("bogus-command" in item for item in unknown)
    assert not any("plan" in item for item in unknown)


def test_route_docs_cover_all_registered_routes() -> None:
    from cae_auto.route_registry import ROUTE_REGISTRY

    routes_dir = ROOT / "references" / "routes"
    assert (routes_dir / "index.md").is_file()
    for route in ROUTE_REGISTRY:
        doc = routes_dir / f"{route}.md"
        assert doc.is_file(), route
        text = doc.read_text(encoding="utf-8")
        assert f"`{route}`" in text or route in text
        assert "selector_usages" in text or "选择器用途" in text
