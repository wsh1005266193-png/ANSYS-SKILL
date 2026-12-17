from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from sim_geom_opt.optimizer import inspect_file, optimize_file


def _write_config(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def _env_with_pythonpath() -> dict[str, str]:
    env = os.environ.copy()
    repo_root = Path(__file__).resolve().parents[1]
    env["PYTHONPATH"] = str(repo_root / "src")
    env["PYTHONUTF8"] = "1"
    return env


def test_cavity_cover_structural_keeps_two_solids_and_contact_zone(
    models: dict[str, Path], tmp_path: Path
) -> None:
    cfg = _write_config(
        tmp_path,
        "assembly_struct.yaml",
        """mode: structural
tolerances: {small_fillet_radius: 1.5, small_hole_radius: 2.0, small_boss_radius: 2.0, small_boss_height: 4.0}
protected_regions:
  - name: flange_contact
    kind: contact
    box: {min: [0, 0, 28], max: [100, 80, 33]}
  - name: cover_mount_zone
    kind: constraint
    box: {min: [7, 0, 30], max: [13, 5, 33]}
""",
    )
    out = tmp_path / "assembly_struct.step"
    before = inspect_file(models["assembly"])
    result = optimize_file(models["assembly"], out, config_path=cfg).to_dict()
    after = inspect_file(out)
    assert before["counts"]["solids"] == 2
    assert after["counts"]["solids"] == 2
    assert result["counts_after"]["solids"] == 2
    assert result["removed_features"]
    assert {item["solid_id"] for item in result["removed_features"]} == {1}
    assert [item["kind"] for item in result["removed_features"]] == ["fillet"] * 4
    # Cover solid (id 2) and its mounting holes remain intact.
    assert sum(1 for f in after["faces"] if f["solid_id"] == 2) == sum(1 for f in before["faces"] if f["solid_id"] == 2)
    assert sum(1 for f in after["faces"] if f["solid_id"] == 2 and f["concave"] is True) == 5


def test_cavity_cover_thermal_keeps_contact_interface(
    models: dict[str, Path], tmp_path: Path
) -> None:
    cfg = _write_config(
        tmp_path,
        "assembly_thermal.yaml",
        """mode: thermal-steady
protected_regions:
  - name: heat_source_cover
    kind: heat_source
    box: {min: [45, 35, 29], max: [55, 45, 34]}
  - name: cavity_contact
    kind: thermal_contact
    box: {min: [0, 0, 28], max: [100, 80, 33]}
""",
    )
    out = tmp_path / "assembly_thermal.step"
    result = optimize_file(models["assembly"], out, config_path=cfg).to_dict()
    after = inspect_file(out)
    assert result["mode"] == "thermal-steady"
    assert after["counts"]["solids"] == 2
    assert result["counts_after"]["faces"] == 22
    assert all(item["kind"] == "fillet" for item in result["removed_features"])
    # All five cover holes survive in steady thermal mode.
    cover_holes = [
        f for f in after["faces"]
        if f["solid_id"] == 2 and f["surface"] == "cylinder" and f["concave"] is True
    ]
    assert len(cover_holes) == 5


def test_protected_solid_skips_optimization(models: dict[str, Path], tmp_path: Path) -> None:
    cfg = _write_config(
        tmp_path,
        "protect_solid.yaml",
        """mode: structural
protected_solids: [1]
protected_regions:
  - name: load
    kind: load
    box: {min: [40, 35, 0], max: [60, 45, 10]}
""",
    )
    out = tmp_path / "protect_solid.step"
    before = inspect_file(models["assembly"])
    result = optimize_file(models["assembly"], out, config_path=cfg).to_dict()
    after = inspect_file(out)
    assert after["counts"]["solids"] == 2
    # Protected solid 1 is byte-for-byte untouched; only the cover (solid 2)
    # is eligible for small-hole cleanup.
    assert result["removed_features"]
    assert {item["solid_id"] for item in result["removed_features"]} == {2}
    assert [item["kind"] for item in result["removed_features"]] == ["hole"] * 4
    assert sum(1 for f in after["faces"] if f["solid_id"] == 1) == sum(
        1 for f in before["faces"] if f["solid_id"] == 1
    )


def test_cli_optimize_and_inspect_stdout_is_pure_json(
    models: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "cli_out.step"
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "sim_geom_opt",
            "optimize",
            str(models["chamfered"]),
            "--mode",
            "structural",
            "--output",
            str(out),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=_env_with_pythonpath(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "succeeded"
    assert payload["counts_after"]["faces"] == 6
    assert out.is_file()

    inspect_proc = subprocess.run(
        [sys.executable, "-X", "utf8", "-m", "sim_geom_opt", "inspect", str(out)],
        cwd=Path(__file__).resolve().parents[1],
        env=_env_with_pythonpath(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert inspect_proc.returncode == 0, inspect_proc.stderr
    inventory = json.loads(inspect_proc.stdout)
    assert inventory["counts"]["faces"] == 6


def test_cli_rejects_mode_mismatch(models: dict[str, Path], tmp_path: Path) -> None:
    cfg = _write_config(tmp_path, "mismatch.yaml", "mode: thermal-steady\n")
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            "-m",
            "sim_geom_opt",
            "optimize",
            str(models["finned"]),
            "--mode",
            "structural",
            "--config",
            str(cfg),
            "--output",
            str(tmp_path / "never.step"),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=_env_with_pythonpath(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 2
    payload = json.loads(proc.stdout)
    assert payload["status"] == "rejected"
    assert "不一致" in payload["error"]
