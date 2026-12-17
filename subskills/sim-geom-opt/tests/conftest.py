from __future__ import annotations

from pathlib import Path
import sys

import pytest


TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import fixture_factory  # noqa: E402


@pytest.fixture(scope="session")
def models(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    root = tmp_path_factory.mktemp("simgeom_models")
    return {
        "rounded": fixture_factory.make_rounded_plate(root / "rounded_plate.step"),
        "chamfered": fixture_factory.make_chamfered_box(root / "chamfered_box.step"),
        "boss_blind": fixture_factory.make_boss_and_blind_hole_plate(root / "boss_blind.step"),
        "assembly": fixture_factory.make_cavity_cover_assembly(root / "cavity_cover.step"),
        "finned": fixture_factory.make_thermal_finned_plate(root / "finned.step"),
        "high_boss_single": fixture_factory.make_high_boss_with_tall_post(root / "high_boss_single.step"),
        "high_boss_split": fixture_factory.make_high_boss_with_tall_post(
            root / "high_boss_split.step", split_axial=True
        ),
    }


@pytest.fixture(scope="session")
def split_rounded(models: dict[str, Path], tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Rounded plate with closed cylindrical surfaces split into halves by OCC."""
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideClosed
    from sim_geom_opt.geometry import export_step, load_shape

    splitter = ShapeUpgrade_ShapeDivideClosed(load_shape(models["rounded"]))
    splitter.SetNbSplitPoints(1)
    splitter.Perform()
    result = splitter.Result()
    return export_step(result, tmp_path_factory.mktemp("simgeom_split") / "split_rounded.step")
