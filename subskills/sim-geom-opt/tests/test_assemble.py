from __future__ import annotations

import json
from pathlib import Path

import pytest

from sim_geom_opt.cli import main
from sim_geom_opt.optimizer import assemble_files, inspect_file


def test_assemble_files_combines_single_solid_parts_in_order(
    models: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "combined.step"
    result = assemble_files(
        [("plate", models["rounded"]), ("box", models["chamfered"])], out
    ).to_dict()
    assert result["status"] == "succeeded"
    assert result["solid_count"] == 2
    assert Path(result["output"]) == out
    assert [item["id"] for item in result["parts"]] == ["plate", "box"]
    assert [item["solid_index"] for item in result["parts"]] == [0, 1]

    after = inspect_file(out)
    assert after["counts"]["solids"] == 2
    before_plate = inspect_file(models["rounded"])["solids"][0]
    before_box = inspect_file(models["chamfered"])["solids"][0]
    assert result["parts"][0]["volume_raw"] == pytest.approx(before_plate["volume"], rel=1e-6)
    assert result["parts"][1]["volume_raw"] == pytest.approx(before_box["volume"], rel=1e-6)
    assert result["parts"][0]["face_count"] == after["solids"][0]["faces"]
    assert result["parts"][1]["face_count"] == after["solids"][1]["faces"]
    assert "min" in result["parts"][0]["bbox_raw"]
    assert "max" in result["parts"][0]["bbox_raw"]


def test_assemble_files_rejects_multi_solid_part(
    models: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "combined.step"
    with pytest.raises(ValueError, match="恰好包含 1 个实体"):
        assemble_files([("assembly", models["assembly"])], out)
    assert not out.exists()


def test_assemble_cli_prints_json_and_rejects_bad_parts(
    models: dict[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "cli_combined.step"
    rc = main(
        [
            "assemble",
            "--output",
            str(out),
            "--part",
            f"plate={models['rounded']}",
            "--part",
            f"box={models['chamfered']}",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "succeeded"
    assert payload["solid_count"] == 2

    dup = tmp_path / "dup.step"
    rc = main(
        [
            "assemble",
            "--output",
            str(dup),
            "--part",
            f"plate={models['rounded']}",
            "--part",
            f"plate={models['chamfered']}",
        ]
    )
    assert rc == 2
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["status"] == "rejected"
    assert "不能重复" in rejected["error"]

    bad_format = main(
        ["assemble", "--output", str(tmp_path / "x.step"), "--part", "missing_separator"]
    )
    assert bad_format == 2
    rejected = json.loads(capsys.readouterr().out)
    assert "ID=PATH" in rejected["error"]
