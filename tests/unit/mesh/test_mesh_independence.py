"""Static and runtime independence checks for the mesh domain packages.

Scope (deliberately excluding ``thermal/contract.py``'s reserved fluid branch
and the shared backend's lazy solver import):
- ``src/cae_auto/meshing/structural/**`` must not import ``thermal`` or any
  other domain package; inside ``cae_auto.meshing`` it may only depend on
  ``structural``, ``common`` and ``backends``.
- ``src/cae_auto/meshing/thermal/solid/**`` must not import ``structural``;
  inside ``cae_auto.meshing`` it may only depend on ``thermal.solid``, the
  solid-thermal contract module ``thermal.contract``, ``common`` and
  ``backends``. The reserved ``thermal.fluid`` branch is never imported.
- ``src/cae_auto/meshing/common/**`` must not import ``structural`` or
  ``thermal`` (nor ``backends``); it is shared infrastructure.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import cae_auto
import cae_auto.meshing as meshing

MESH_SRC = Path(meshing.__file__).resolve().parent
STRUCTURAL_DIR = MESH_SRC / "structural"
THERMAL_SOLID_DIR = MESH_SRC / "thermal" / "solid"
COMMON_DIR = MESH_SRC / "common"

STRUCTURAL_PREFIXES = (
    "cae_auto.meshing.structural",
    "cae_auto.meshing.common",
    "cae_auto.meshing.backends",
)
THERMAL_SOLID_PREFIXES = (
    "cae_auto.meshing.thermal.solid",
    "cae_auto.meshing.thermal.contract",
    "cae_auto.meshing.common",
    "cae_auto.meshing.backends",
)
COMMON_PREFIXES = ("cae_auto.meshing.common",)

ANSYS_PREFIXES = ("ansys", "cae_auto.ansys")
_IMPORT_LINE_RE = re.compile(r"^\s*(?:from|import)\s+")


def _py_files(directory: Path) -> list[Path]:
    return sorted(path for path in directory.rglob("*.py") if "__pycache__" not in path.parts)


def _module_name(path: Path) -> str:
    rel = path.resolve().relative_to(MESH_SRC.parent)
    parts = list(rel.with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return "cae_auto." + ".".join(parts)


def _resolved_imports(path: Path) -> set[str]:
    """Return absolute module targets for every import in ``path`` (relative imports resolved)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    module = _module_name(path)
    package = module if path.name == "__init__.py" else module.rsplit(".", 1)[0]
    targets: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                targets.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module:
                    targets.add(node.module)
                else:
                    for alias in node.names:
                        targets.add(alias.name)
                continue
            package_parts = package.split(".")
            up = node.level - 1
            if up > 0:
                package_parts = package_parts[:-up]
            base = ".".join(package_parts)
            if node.module is not None:
                targets.add(f"{base}.{node.module}" if base else node.module)
            else:
                for alias in node.names:
                    targets.add(f"{base}.{alias.name}" if base else alias.name)
    return targets


def _dynamic_import_calls(path: Path) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name: str | None = None
        if isinstance(func, ast.Name):
            name = func.id
        elif isinstance(func, ast.Attribute):
            name = func.attr
        if name in {"__import__", "import_module"}:
            calls.append(node)
    return calls


def _matches_prefix(target: str, prefixes: tuple[str, ...]) -> bool:
    return any(target == prefix or target.startswith(prefix + ".") for prefix in prefixes)


def _is_under_meshing(target: str) -> bool:
    return target == "cae_auto.meshing" or target.startswith("cae_auto.meshing.")


def _violations(files: list[Path], allowed: tuple[str, ...], forbidden_prefixes: tuple[str, ...]) -> list[str]:
    problems: list[str] = []
    for path in files:
        targets = _resolved_imports(path)
        for target in sorted(targets):
            relative = str(path.relative_to(MESH_SRC))
            if _matches_prefix(target, forbidden_prefixes):
                problems.append(f"{relative}: forbidden import {target}")
            elif _is_under_meshing(target) and not _matches_prefix(target, allowed):
                problems.append(f"{relative}: dependency outside allowed set {allowed}: {target}")
            elif _matches_prefix(target, ANSYS_PREFIXES):
                problems.append(f"{relative}: eager ANSYS solver import {target}")
    return problems


# ---------------------------------------------------------------------------
# Discovery / resolver self-checks
# ---------------------------------------------------------------------------


def test_independence_scan_targets_are_present_and_non_vacuous() -> None:
    structural_names = {p.name for p in _py_files(STRUCTURAL_DIR)}
    solid_names = {p.name for p in _py_files(THERMAL_SOLID_DIR)}
    common_names = {p.name for p in _py_files(COMMON_DIR)}
    assert {"__init__.py", "contract.py", "planner.py", "runner.py"} <= structural_names
    assert {"__init__.py", "planner.py", "runner.py"} <= solid_names
    assert {
        "__init__.py",
        "defaults.py",
        "geometry.py",
        "sizing.py",
        "quality.py",
        "yaml_io.py",
        "run_support.py",
    } <= common_names
    assert not (MESH_SRC / "thermal" / "fluid").exists()


def test_ast_import_resolver_sees_known_internal_dependencies() -> None:
    contract_targets = _resolved_imports(STRUCTURAL_DIR / "contract.py")
    assert "cae_auto.meshing.common.yaml_io" in contract_targets
    assert "cae_auto.meshing.backends.mechanical_mesh" in contract_targets
    assert "cae_auto.meshing.common.run_support" in contract_targets
    planner_targets = _resolved_imports(THERMAL_SOLID_DIR / "planner.py")
    assert "cae_auto.meshing.thermal.contract" in planner_targets
    assert "cae_auto.meshing.common.planner_core" in planner_targets
    assert "cae_auto.meshing.backends.mechanical_mesh" in planner_targets
    planner_core_targets = _resolved_imports(COMMON_DIR / "planner_core.py")
    assert "cae_auto.meshing.common.geometry" in planner_core_targets
    assert "cae_auto.meshing.common.sizing_v2" in planner_core_targets
    sizing_targets = _resolved_imports(COMMON_DIR / "sizing.py")
    assert "cae_auto.meshing.common.geometry" in sizing_targets


# ---------------------------------------------------------------------------
# Static dependency isolation
# ---------------------------------------------------------------------------


def test_structural_package_does_not_import_thermal_or_other_domains() -> None:
    problems = _violations(
        _py_files(STRUCTURAL_DIR),
        allowed=STRUCTURAL_PREFIXES,
        forbidden_prefixes=("cae_auto.meshing.thermal",),
    )
    assert problems == []


def test_thermal_solid_package_does_not_import_structural_or_fluid() -> None:
    problems = _violations(
        _py_files(THERMAL_SOLID_DIR),
        allowed=THERMAL_SOLID_PREFIXES,
        forbidden_prefixes=(
            "cae_auto.meshing.structural",
            "cae_auto.meshing.thermal.fluid",
        ),
    )
    assert problems == []


def test_thermal_solid_only_touches_thermal_contract_not_other_thermal_modules() -> None:
    for path in _py_files(THERMAL_SOLID_DIR):
        thermal_targets = {
            target
            for target in _resolved_imports(path)
            if target == "cae_auto.meshing.thermal" or target.startswith("cae_auto.meshing.thermal.")
        }
        for target in thermal_targets:
            assert target == "cae_auto.meshing.thermal.contract" or target.startswith(
                "cae_auto.meshing.thermal.solid"
            ), f"{path.relative_to(MESH_SRC)} imports unexpected thermal module {target}"


def test_common_package_does_not_import_structural_thermal_or_backends() -> None:
    problems = _violations(
        _py_files(COMMON_DIR),
        allowed=COMMON_PREFIXES,
        forbidden_prefixes=(
            "cae_auto.meshing.structural",
            "cae_auto.meshing.thermal",
            "cae_auto.meshing.backends",
        ),
    )
    assert problems == []


def test_scoped_packages_do_not_eagerly_import_ansys_solver_modules() -> None:
    for path in _py_files(STRUCTURAL_DIR) + _py_files(THERMAL_SOLID_DIR) + _py_files(COMMON_DIR):
        for target in _resolved_imports(path):
            assert not _matches_prefix(target, ANSYS_PREFIXES), (
                f"{path.relative_to(MESH_SRC)} eagerly imports solver module {target}"
            )


def test_scoped_packages_use_no_dynamic_import_calls() -> None:
    """Dynamic imports would defeat the static isolation proofs above."""
    for path in _py_files(STRUCTURAL_DIR) + _py_files(THERMAL_SOLID_DIR) + _py_files(COMMON_DIR):
        calls = _dynamic_import_calls(path)
        assert calls == [], f"{path.relative_to(MESH_SRC)} contains dynamic import calls"


def test_source_text_import_lines_do_not_name_the_other_domain() -> None:
    def import_lines(path: Path) -> list[str]:
        return [
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if _IMPORT_LINE_RE.match(line)
        ]

    for path in _py_files(STRUCTURAL_DIR):
        for line in import_lines(path):
            assert not re.search(r"\bthermal\b", line), f"{path.relative_to(MESH_SRC)}: {line}"
    for path in _py_files(THERMAL_SOLID_DIR):
        for line in import_lines(path):
            assert not re.search(r"\bstructural\b", line), f"{path.relative_to(MESH_SRC)}: {line}"
            assert not re.search(r"\bthermal\.fluid\b|\bfluid\.contract\b", line), (
                f"{path.relative_to(MESH_SRC)}: {line}"
            )
    for path in _py_files(COMMON_DIR):
        for line in import_lines(path):
            assert not re.search(r"\b(structural|thermal)\b", line), f"{path.relative_to(MESH_SRC)}: {line}"


# ---------------------------------------------------------------------------
# Runtime proof in fresh interpreters (imports only, no ANSYS launch)
# ---------------------------------------------------------------------------


def _run_import_probe(import_statements: list[str], extra_assert_code: list[str] | None = None) -> dict[str, Any]:
    code_lines = ["import json, sys"] + import_statements + [
        "ansys_bad = sorted(m for m in sys.modules if m == 'ansys' or m.startswith('ansys.') or m == 'cae_auto.ansys' or m.startswith('cae_auto.ansys.'))",
        "structural_bad = sorted(m for m in sys.modules if m == 'cae_auto.meshing.structural' or m.startswith('cae_auto.meshing.structural.'))",
        "thermal_bad = sorted(m for m in sys.modules if m == 'cae_auto.meshing.thermal' or m.startswith('cae_auto.meshing.thermal.'))",
        "print(json.dumps({'ansys': ansys_bad, 'structural': structural_bad, 'thermal': thermal_bad}))",
    ]
    src_dir = Path(cae_auto.__file__).resolve().parent.parent
    env = dict(os.environ)
    env["PYTHONPATH"] = str(src_dir) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", "\n".join(code_lines)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_fresh_import_of_structural_does_not_load_thermal_or_ansys() -> None:
    result = _run_import_probe(
        [
            "import cae_auto.meshing.structural",
            "import cae_auto.meshing.structural.contract",
            "import cae_auto.meshing.structural.planner",
            "import cae_auto.meshing.structural.runner",
        ]
    )
    assert result["ansys"] == []
    assert result["thermal"] == []


def test_fresh_import_of_thermal_solid_does_not_load_structural_or_ansys() -> None:
    result = _run_import_probe(
        [
            "import cae_auto.meshing.thermal",
            "import cae_auto.meshing.thermal.contract",
            "import cae_auto.meshing.thermal.solid",
            "import cae_auto.meshing.thermal.solid.planner",
            "import cae_auto.meshing.thermal.solid.runner",
        ]
    )
    assert result["ansys"] == []
    assert result["structural"] == []
    # Thermal itself is of course loaded by this probe; no fluid submodule may be.
    assert not [m for m in result["thermal"] if m.startswith("cae_auto.meshing.thermal.fluid")]


def test_fresh_import_of_common_does_not_load_domain_packages_or_ansys() -> None:
    result = _run_import_probe(
        [
            "import cae_auto.meshing.common.defaults",
            "import cae_auto.meshing.common.geometry",
            "import cae_auto.meshing.common.sizing",
            "import cae_auto.meshing.common.quality",
            "import cae_auto.meshing.common.yaml_io",
            "import cae_auto.meshing.common.run_support",
        ]
    )
    assert result["ansys"] == []
    assert result["structural"] == []
    assert result["thermal"] == []
