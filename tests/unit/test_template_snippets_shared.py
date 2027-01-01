"""回归：IronPython 共享片段不得再以内联副本回流，且占位符必须可解析。"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from cae_auto.ansys.templates.template_engine import (
    SNIPPET_DIR,
    expand_snippets,
    render_with_snippets,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ANSYS_DIR = REPO_ROOT / "src" / "cae_auto" / "ansys"
_SHARED_SNIPPETS = (
    "all_analyses",
    "apply_material_override",
    "apply_mesh",
    "apply_pressure_loads",
    "check_number",
    "clean",
    "clean_nested",
    "clean_text",
    "configure_material",
    "configure_mesh",
    "configure_modal_settings",
    "copy_solver_log",
    "copy_solver_log_result",
    "field_readback",
    "film_unit_scale",
    "find_ic",
    "heat_generation_unit_scale",
    "kind_of",
    "kind_of_raw",
    "log",
    "log_components",
    "make_selection_enum",
    "make_selection_geometry",
    "make_selection_geometry_inline",
    "material_state",
    "mlog",
    "mlog_binary",
    "parse_first_number",
    "parse_length_mm",
    "prefer_engineering_data_material",
    "probe_props",
    "read_load_components_clean",
    "read_load_components_text",
    "read_text",
    "require_metric",
    "require_solved_object_state",
    "require_solved_state",
    "result_of",
    "select_analysis",
    "selection_ids",
    "selection_ids_safe",
    "set_field_components",
    "set_field_components_eval",
    "set_field_history",
    "set_field_output",
    "state_of",
    "state_of_attr",
    "system_names",
    "to_text",
    "wait_for",
    "write_bytes",
    "write_json_compact",
    "write_json_direct",
    "write_json_multiline",
    "write_text",
    "write_text_clean",
)
_SNIPPET_TOKEN_RE = re.compile(r"@SNIPPET_([A-Z0-9_]+)@")


def _module_string_constants(path: Path) -> list[tuple[str, str]]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    constants: list[tuple[str, str]] = []
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            try:
                value = ast.literal_eval(node.value)
            except Exception:
                continue
            if isinstance(value, str):
                constants.append((node.targets[0].id, value))
    return constants


def test_no_inline_copies_of_shared_snippets_in_ansys_modules() -> None:
    snippets = {
        name: (SNIPPET_DIR / f"{name}.py.tmpl").read_text(encoding="utf-8")
        for name in _SHARED_SNIPPETS
    }
    offenders: list[str] = []
    for path in sorted(ANSYS_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            for name, snippet in snippets.items():
                if snippet in node.value:
                    offenders.append(f"{path.name}: {name}")
    assert offenders == []


def test_all_snippet_placeholders_resolve_to_existing_templates() -> None:
    missing: list[str] = []
    found_tokens = 0
    for path in sorted(ANSYS_DIR.glob("*.py")):
        for const_name, value in _module_string_constants(path):
            for token_name in _SNIPPET_TOKEN_RE.findall(value):
                found_tokens += 1
                snippet_path = SNIPPET_DIR / f"{token_name.lower()}.py.tmpl"
                if not snippet_path.is_file():
                    missing.append(f"{path.name}:{const_name} -> {token_name}")
    assert missing == []
    assert found_tokens > 0


def test_expand_snippets_replaces_known_tokens_verbatim() -> None:
    template = "@SNIPPET_CLEAN@\n\n@SNIPPET_KIND_OF@\nVALUE = @VALUE@\n"
    expanded = expand_snippets(template)
    assert expanded == (
        (SNIPPET_DIR / "clean.py.tmpl").read_text(encoding="utf-8")
        + "\n\n"
        + (SNIPPET_DIR / "kind_of.py.tmpl").read_text(encoding="utf-8")
        + "\nVALUE = @VALUE@\n"
    )
    assert expand_snippets("plain text\n") == "plain text\n"


def test_expand_snippets_and_render_with_snippets_reject_unknown_snippet() -> None:
    unknown = "@SNIPPET_NO_SUCH_SNIPPET@\n"
    with pytest.raises(ValueError, match="@SNIPPET_NO_SUCH_SNIPPET@"):
        expand_snippets(unknown)
    with pytest.raises(ValueError, match="@SNIPPET_NO_SUCH_SNIPPET@"):
        render_with_snippets(unknown, {}, ("@ROUND_DIR@",))


def test_render_with_snippets_expands_and_checks_leftovers() -> None:
    template = "@SNIPPET_KIND_OF@\nVALUE = @VALUE@\nRD = @ROUND_DIR@\n"
    script = render_with_snippets(
        template,
        {"@VALUE@": "1"},
        ("@ROUND_DIR@",),
    )
    assert script == (
        (SNIPPET_DIR / "kind_of.py.tmpl").read_text(encoding="utf-8")
        + "\nVALUE = 1\nRD = @ROUND_DIR@\n"
    )
    with pytest.raises(RuntimeError, match="残留"):
        render_with_snippets(template, {"@VALUE@": "1"}, ())


def test_shared_snippet_files_match_declared_list_and_are_ascii() -> None:
    on_disk = sorted(path.name[: -len(".py.tmpl")] for path in SNIPPET_DIR.glob("*.py.tmpl"))
    assert on_disk == sorted(_SHARED_SNIPPETS)
    for name in _SHARED_SNIPPETS:
        raw = (SNIPPET_DIR / f"{name}.py.tmpl").read_bytes()
        assert raw.decode("utf-8").isascii(), name
        assert raw.endswith(b"\n"), name


def test_every_shared_snippet_is_referenced_by_at_least_one_module() -> None:
    tokens: set[str] = set()
    for path in sorted(ANSYS_DIR.glob("*.py")):
        for _const_name, value in _module_string_constants(path):
            tokens.update(_SNIPPET_TOKEN_RE.findall(value))
    unused = sorted(name for name in _SHARED_SNIPPETS if name.upper() not in tokens)
    assert unused == []
