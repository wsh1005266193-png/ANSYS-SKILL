"""Unit-system synchronization (StandardNMM = mm, kg, N, s) tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from cae_auto.ansys import modal_shock, thermal_structural
from cae_auto.ansys.workbench_batch import (
    TARGET_UNIT_SYSTEM,
    render_unit_sync_script,
    render_workbench_journal,
)


def test_unit_sync_script_targets_standard_nmm_and_compiles(tmp_path: Path) -> None:
    assert TARGET_UNIT_SYSTEM == "StandardNMM"
    script = render_unit_sync_script(tmp_path / "round")
    assert script.isascii()
    compile(script, "<unit_sync>", "exec")
    assert "UserUnitSystemType.StandardNMM" in script
    assert "unit_system.txt" in script
    assert 'if before != "StandardNMM"' in script
    assert "after=" in script
    with pytest.raises(ValueError, match="ASCII"):
        render_unit_sync_script(tmp_path / "中文")


def test_workbench_journal_sends_unit_sync_before_setup(tmp_path: Path) -> None:
    geom = tmp_path / "model.step"
    geom.write_bytes(b"fake")
    journal = render_workbench_journal(
        tmp_path / "round", template="Static Structural", geometry_file=geom
    )
    assert "unit_sync.py" in journal
    assert "unit_system.txt" in journal
    assert "after=StandardNMM" in journal
    assert journal.index("unit_sync.py") < journal.index("sending Mechanical setup script")
    assert journal.isascii()


def test_linked_chain_journals_include_unit_sync(tmp_path: Path) -> None:
    geom = tmp_path / "model.step"
    geom.write_bytes(b"fake")
    for renderer in (
        modal_shock.render_modal_shock_journal,
        thermal_structural.render_thermal_structural_journal,
    ):
        journal = renderer(tmp_path / "round", geometry_file=geom)
        assert "unit_sync.py" in journal
        assert "after=StandardNMM" in journal
        assert journal.isascii()
