"""v1.3.3 export-viz: surface mesh + nodal fields + peaks (offline, no ANSYS)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from cae_auto import cli
from cae_auto.post import viz_export
from cae_auto.post.viz_export import (
    VizExportError,
    build_viz_payload,
    export_run_viz,
)


class _FakeMesh:
    def __init__(self) -> None:
        # 6 mesh nodes: ids 10..60; surface uses 10,20,30,40 (50,60 are interior)
        self.nodes = np.array(
            [
                [0.0, 0.0, 0.0],  # id 10
                [10.0, 0.0, 0.0],  # id 20
                [10.0, 10.0, 0.0],  # id 30
                [0.0, 10.0, 0.0],  # id 40
                [5.0, 5.0, 0.0],  # id 50
                [5.0, 5.0, 5.0],  # id 60
            ],
            dtype=np.float64,
        )
        self.nnum = np.array([10, 20, 30, 40, 50, 60], dtype=np.int32)


class _FakeTri:
    def __init__(self) -> None:
        self.points = np.array(
            [
                [0.0, 0.0, 0.0],
                [10.0, 0.0, 0.0],
                [10.0, 10.0, 0.0],
                [0.0, 10.0, 0.0],
            ],
            dtype=np.float64,
        )
        # two triangles as pyvista flat faces array: [3,i,j,k, 3,i,j,k]
        self.faces = np.array([3, 0, 1, 2, 3, 0, 2, 3], dtype=np.int64)
        self.point_data = {"ansys_node_num": np.array([10, 20, 30, 40], dtype=np.int64)}

    def triangulate(self) -> "_FakeTri":
        return self


class _FakeSolid:
    def __init__(self) -> None:
        self._tri = _FakeTri()

    def extract_surface(self, algorithm: str | None = None) -> _FakeTri:
        assert algorithm == "dataset_surface"
        return self._tri


class _FakeGrid:
    def __init__(self) -> None:
        # one solid hex (12) + one surface-effect quad (9) to be dropped
        self.celltypes = np.array([12, 9], dtype=np.int32)
        self.kept: list[int] | None = None

    def extract_cells(self, ids: np.ndarray) -> _FakeSolid:
        self.kept = [int(i) for i in np.asarray(ids)]
        return _FakeSolid()


class _FakeRst:
    def __init__(self, *, stress_scale: float = 1.0) -> None:
        self.nsets = 1
        self.available_results = ["NSL", "ENS"]
        self.mesh = _FakeMesh()
        self.grid = _FakeGrid()
        self._stress_scale = stress_scale
        self.nodal_stress_calls = 0
        self.nodal_displacement_calls = 0

    def nodal_stress(self, rnum: int):
        assert rnum == 0
        self.nodal_stress_calls += 1
        nnum = np.array([10, 20, 30, 40, 50, 60], dtype=np.int32)
        # row 0 (node 10): uniaxial 100 -> seqv=100
        # row 2 (node 30): uniaxial 50 -> 50; interior nodes 50/60 have 80 (not on surface)
        comps = np.zeros((6, 6), dtype=np.float64)
        comps[0, 0] = 100.0 * self._stress_scale
        comps[1, 0] = 20.0 * self._stress_scale
        comps[2, 0] = 50.0 * self._stress_scale
        comps[3, 0] = 30.0 * self._stress_scale
        comps[4, 0] = 80.0 * self._stress_scale
        comps[5, 0] = 60.0 * self._stress_scale
        return nnum, comps

    def nodal_displacement(self, rnum: int):
        assert rnum == 0
        self.nodal_displacement_calls += 1
        nnum = np.array([10, 20, 30, 40, 50, 60], dtype=np.int32)
        disp = np.zeros((6, 3), dtype=np.float64)
        disp[0] = [3.0, 4.0, 0.0]  # magnitude 5.0
        disp[1] = [0.0, 0.0, 2.0]  # 2.0
        disp[2] = [0.0, 0.0, 1.0]  # 1.0
        disp[3] = [0.0, 0.0, 0.0]  # 0.0
        disp[4] = [9.0, 0.0, 0.0]  # interior; should not show on surface
        disp[5] = [0.0, 9.0, 0.0]
        return nnum, disp


def _units() -> dict[str, str]:
    return {
        "system": "StandardNMM",
        "length": "mm",
        "stress": "MPa",
        "displacement": "mm",
        "temperature": "°C",
        "note": "test",
    }


def test_surface_mesh_and_fields_map_to_surface_points_only() -> None:
    rst = _FakeRst()
    payload, summary = build_viz_payload(
        rst,
        set_index=0,
        top_n=2,
        units=_units(),
        source={"run_dir": "x", "rst": "x.rst", "set_index": 0},
    )
    assert payload["mesh"]["point_count"] == 4
    assert payload["mesh"]["triangle_count"] == 2
    assert payload["mesh"]["node_ids"] == [10, 20, 30, 40]
    assert payload["mesh"]["triangles"] == [[0, 1, 2], [0, 2, 3]]
    # SURF154-like quad cells were dropped before surface extraction
    assert rst.grid.kept == [0]

    keys = [field["key"] for field in payload["fields"]]
    assert keys == ["equivalent_stress", "displacement_magnitude"]
    stress = payload["fields"][0]
    assert stress["unit"] == "MPa"
    assert stress["max"] == pytest.approx(100.0)
    assert stress["min"] == pytest.approx(20.0)
    assert stress["values"] == pytest.approx([100.0, 20.0, 50.0, 30.0])
    disp = payload["fields"][1]
    assert disp["unit"] == "mm"
    assert disp["max"] == pytest.approx(5.0)
    assert disp["values"] == pytest.approx([5.0, 2.0, 1.0, 0.0])

    # peaks use the full mesh (interior node 50 value 80 < 100 still ranks below 100,
    # but node 60 at 60 > 50 shows interior nodes participate in peak ranking)
    assert [p["node_id"] for p in payload["peaks"]] == [10, 50]
    assert payload["peaks"][0]["value"] == pytest.approx(100.0)
    assert payload["peaks"][0]["coord"] == [0.0, 0.0, 0.0]
    assert summary[0]["key"] == "equivalent_stress"
    # stress read exactly once during build
    assert rst.nodal_stress_calls == 1
    assert rst.nodal_displacement_calls == 1


def test_build_payload_rejects_out_of_range_set_index() -> None:
    rst = _FakeRst()
    with pytest.raises(IndexError):
        build_viz_payload(
            rst,
            set_index=1,
            top_n=1,
            units=_units(),
            source={},
        )


def test_align_and_lookup_handle_reordered_node_ids() -> None:
    mesh_ids = np.array([30, 10, 20], dtype=np.int64)
    result_ids = np.array([10, 20, 30], dtype=np.int64)
    aligned = viz_export._align_to_mesh(result_ids, np.array([1.0, 2.0, 3.0]), mesh_ids)
    assert aligned.tolist() == [3.0, 1.0, 2.0]
    surface_ids = np.array([20, 99, 30], dtype=np.int64)
    pos = viz_export._lookup_mesh_indices(surface_ids, mesh_ids)
    assert pos.tolist() == [2, -1, 0]


def _write_fake_run(tmp_path: Path, *, standard_units: bool = True) -> Path:
    run_dir = tmp_path / "r01"
    rst = run_dir / "proj" / "proj_files" / "dp0" / "SYS" / "MECH" / "file.rst"
    rst.parent.mkdir(parents=True)
    rst.write_bytes(b"fake-rst")
    (run_dir / "results.json").write_text("{}", encoding="utf-8")
    if standard_units:
        (run_dir / "unit_system.txt").write_text(
            "requested=StandardNMM\nbefore=StandardNMM\nafter=StandardNMM\n", encoding="utf-8"
        )
    return run_dir


def test_export_run_viz_writes_file_and_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = _write_fake_run(tmp_path)
    monkeypatch.setattr(viz_export, "_open_result", lambda p, read_mesh, parse_vtk: (Path(p), _FakeRst()))
    summary = export_run_viz(run_dir, top_n=1)
    out_path = run_dir / "viz_export.json"
    assert summary["status"] == "succeeded"
    assert summary["viz_export_path"] == str(out_path.resolve())
    assert summary["point_count"] == 4
    assert summary["triangle_count"] == 2
    assert summary["units"]["system"] == "StandardNMM"
    assert summary["units"]["stress"] == "MPa"
    assert summary["peaks"][0]["node_id"] == 10
    assert out_path.is_file()
    written = json.loads(out_path.read_text(encoding="utf-8"))
    assert written["schema_version"] == "1.0"
    assert written["source"]["rst_source"] == "proj_glob"
    assert written["fields"][0]["key"] == "equivalent_stress"
    assert len(written["fields"][0]["values"]) == 4


def test_export_run_viz_custom_output_and_unknown_units(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _write_fake_run(tmp_path, standard_units=False)
    monkeypatch.setattr(viz_export, "_open_result", lambda p, read_mesh, parse_vtk: (Path(p), _FakeRst()))
    out = tmp_path / "custom" / "view.json"
    summary = export_run_viz(run_dir, output=out)
    assert summary["units"]["system"] == "unknown"
    assert summary["units"]["stress"] == "unknown"
    assert summary["fields"][0]["unit"] == "unknown"
    assert out.is_file()
    assert not (run_dir / "viz_export.json").exists()
    with pytest.raises(VizExportError):
        export_run_viz(run_dir, output=tmp_path / "noext")


def test_export_run_viz_missing_run_or_rst(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        export_run_viz(tmp_path / "missing")
    run_dir = tmp_path / "empty_run"
    run_dir.mkdir()
    with pytest.raises(FileNotFoundError):
        export_run_viz(run_dir)
    with pytest.raises(FileNotFoundError):
        export_run_viz(run_dir, rst_path=tmp_path / "nope.rst")


def test_cli_export_viz_success_and_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir = _write_fake_run(tmp_path)
    monkeypatch.setattr(viz_export, "_open_result", lambda p, read_mesh, parse_vtk: (Path(p), _FakeRst()))
    code = cli.main(["export-viz", str(run_dir), "--top-n", "1"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "succeeded"
    assert payload["viz_export_path"].endswith("viz_export.json")

    code = cli.main(["export-viz", str(tmp_path / "missing")])
    assert code == 2
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["status"] == "rejected"
