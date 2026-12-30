"""Shared staging helpers for mechanical/Workbench runner scripts.

All execution entry points write the same mandatory files (unit sync, setup,
optional readback, journal) through :func:`write_runner_scripts` so a route
cannot silently omit ``unit_sync.py`` or leave an unresolved ``@TOKEN@``.
"""

from __future__ import annotations

import re
from pathlib import Path

from ._iron_helpers import iron_string as _iron_string

_UNRESOLVED_PLACEHOLDER = re.compile(r"@[A-Z][A-Z0-9_]*@")
_JOURNAL_REQUIRED_SCRIPT = re.compile(
    r'read_text\(os\.path\.join\(ROUND_DIR,\s*"([A-Za-z0-9_.\-]+)"\)\)'
)

REQUIRED_DELIVERY_FILES = (
    "journal.wbjn",
    "unit_sync.py",
    "unit_system.txt",
    "mech_setup.py",
    "DONE",
    "results.json",
    "results_after_update.json",
)

UNIT_SYNC_MARKER = "CAE-AUTO unit-system sync"
TARGET_UNIT_SYSTEM = "StandardNMM"  # mm, kg, N, s, mV, mA (user-preferred mm/kg/s UMS)


class RunnerStagingError(RuntimeError):
    """Raised when a runner's script set is incomplete or malformed."""


def render_unit_sync_script(round_dir: str | Path, *, iron_string_fn=_iron_string) -> str:
    """Return the Mechanical script that synchronizes the project unit system.

    v252 exposes ``ExtAPI.DataModel.Project.UnitSystem`` as a
    ``UserUnitSystemType`` enum; plain string assignment raises TypeError, so the
    enum member ``UserUnitSystemType.StandardNMM`` must be used.  The readback is
    written to ``<round_dir>/unit_system.txt`` for the journal/pipeline evidence.
    """
    path = Path(round_dir).resolve()
    if not str(path).isascii():
        raise ValueError(f"unit sync 路径必须为 ASCII: {path}")
    script = '''"""CAE-AUTO unit-system sync (IronPython 2.7)."""
import os

ROUND_DIR = @ROUND_DIR@
OUT_PATH = os.path.join(ROUND_DIR, "unit_system.txt")
try:
    proj = ExtAPI.DataModel.Project
    before = unicode(proj.UnitSystem)
    if before != "StandardNMM":
        proj.UnitSystem = UserUnitSystemType.StandardNMM
    after = unicode(proj.UnitSystem)
    text = "requested=StandardNMM\\nbefore=" + before + "\\nafter=" + after + "\\n"
except Exception as exc:
    text = "requested=StandardNMM\\nerror=" + repr(exc) + "\\n"
fh = open(OUT_PATH, "wb")
try:
    fh.write(text.encode("utf-8"))
finally:
    fh.close()
'''
    return script.replace("@ROUND_DIR@", iron_string_fn(path))


def substitute_runner_tokens(
    text: str,
    *,
    run_dir: str | Path,
    geometry_file: str | Path | None = None,
) -> str:
    """Replace the standard ``@ROUND_DIR@`` / ``@GEOM_FILE@`` tokens."""
    substituted = text.replace("@ROUND_DIR@", str(run_dir).replace("\\", "\\\\"))
    if geometry_file is not None:
        substituted = substituted.replace(
            "@GEOM_FILE@", str(geometry_file).replace("\\", "\\\\")
        )
    return substituted


def write_runner_scripts(
    run_dir: str | Path,
    *,
    setup_text: str,
    readback_text: str | None,
    journal_text: str,
) -> tuple[str, ...]:
    """Write the common runner file set and verify script references.

    ``setup_text``/``readback_text`` must already be token-substituted by the
    caller; ``unit_sync.py`` is always generated here.  Unresolved ``@TOKEN@``
    placeholders or missing journal-referenced scripts fail before launch.
    """
    directory = Path(run_dir)
    scripts: dict[str, str] = {
        "unit_sync.py": render_unit_sync_script(directory),
        "mech_setup.py": setup_text,
        "journal.wbjn": journal_text,
    }
    if readback_text is not None:
        scripts["mech_readback.py"] = readback_text

    for name, text in scripts.items():
        weird = _UNRESOLVED_PLACEHOLDER.findall(text)
        if weird:
            raise RunnerStagingError(
                f"{name} 含未替换占位符: {sorted(set(weird))}（run_dir={directory}）"
            )
        (directory / name).write_text(text, encoding="ascii", newline="\n")

    referenced = set(_JOURNAL_REQUIRED_SCRIPT.findall(journal_text))
    missing = sorted(referenced - set(scripts))
    if missing:
        raise RunnerStagingError(
            f"journal.wbjn 引用的脚本未生成: {missing}（run_dir={directory}）"
        )
    return tuple(scripts)
