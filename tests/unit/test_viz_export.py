"""v1.3.3 export-viz: surface mesh + nodal fields + peaks (offline, no ANSYS)."""

from __future__ import annotations

import json
import os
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
    def __init__(
        self,
        *,
        stress_scale: float = 1.0,
        dofs: tuple[str, ...] = ("UX", "UY", "UZ"),
        header_units: str = "mm, kg, N, s, mV, mA",
        stress_error: Exception | None = None,
        dof_error: Exception | None = None,
        displacement_error: Exception | None = None,
        temperature_error: Exception | None = None,
        temperature_values: Any = None,
        available_results: list[str] | None = None,
        grid: Any = None,
    ) -> None:
        self.nsets = 1
        self.available_results = list(available_results or ["NSL", "ENS"])
        self.mesh = _FakeMesh()
        self.grid = grid if grid is not None else _FakeGrid()
        self._resultheader = {"units": header_units}
        self._stress_scale = stress_scale
        self._dofs = list(dofs)
        self._stress_error = stress_error
        self._dof_error = dof_error
        self._displacement_error = displacement_error
        self._temperature_error = temperature_error
        self._temperature_values = temperature_values
        self.nodal_stress_calls = 0
        self.nodal_displacement_calls = 0

    def result_dof(self, rnum: int):
        assert rnum == 0
        if self._dof_error is not None:
            raise self._dof_error
        return list(self._dofs)

    def nodal_stress(self, rnum: int):
        assert rnum == 0
        self.nodal_stress_calls += 1
        if self._stress_error is not None:
            raise self._stress_error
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
        if self._displacement_error is not None:
            raise self._displacement_error
        nnum = np.array([10, 20, 30, 40, 50, 60], dtype=np.int32)
        disp = np.zeros((6, 3), dtype=np.float64)
        disp[0] = [3.0, 4.0, 0.0]  # magnitude 5.0
        disp[1] = [0.0, 0.0, 2.0]  # 2.0
        disp[2] = [0.0, 0.0, 1.0]  # 1.0
        disp[3] = [0.0, 0.0, 0.0]  # 0.0
        disp[4] = [9.0, 0.0, 0.0]  # interior; should not show on surface
        disp[5] = [0.0, 9.0, 0.0]
        return nnum, disp

    def nodal_temperature(self, rnum: int):
        assert rnum == 0
        if self._temperature_error is not None:
            raise self._temperature_error
        if self._temperature_values is not None:
            return self._temperature_values
        nnum = np.array([10, 20, 30, 40, 50, 60], dtype=np.int32)
        return nnum, np.array([20.0, 21.0, 22.0, 23.0, 24.0, 25.0], dtype=np.float64)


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


def test_thermal_temp_only_nsl_is_not_exported_as_displacement() -> None:
    rst = _FakeRst(dofs=("TEMP",))
    payload, _summary = build_viz_payload(
        rst,
        set_index=0,
        top_n=2,
        units=_units(),
        source={"run_dir": "x", "rst": "x.rst", "set_index": 0},
    )
    keys = [field["key"] for field in payload["fields"]]
    assert "displacement_magnitude" not in keys
    assert any("不含平动分量" in item for item in payload["warnings"])
    # Must not even ask the thermal NSL array to masquerade as displacement.
    assert rst.nodal_displacement_calls == 0


# ---------------------------------------------------------------------------
# P1-4: unit_system.txt cross-checked with RST header units
# ---------------------------------------------------------------------------


def test_unit_metadata_verifies_header_and_downgrades_conflicts(tmp_path: Path) -> None:
    run_dir = _write_fake_run(tmp_path / "verified")
    warnings: list[str] = []
    units = viz_export._unit_metadata(
        run_dir,
        _FakeRst(header_units="mm, kg, N, s, mV, mA"),
        warnings,
    )
    assert units["system"] == "StandardNMM"
    assert units["stress"] == "MPa"
    assert units["unit_check"] == "verified"
    assert warnings == []

    warnings_conflict: list[str] = []
    conflict = viz_export._unit_metadata(
        run_dir,
        _FakeRst(header_units="m, kg, N, s, V, A"),
        warnings_conflict,
    )
    assert conflict["system"] == "unknown"
    assert conflict["stress"] == "unknown"
    assert conflict["unit_check"] == "conflict"
    assert any("单位不一致" in item for item in warnings_conflict)

    warnings_unrecognised: list[str] = []
    unknown_header = viz_export._unit_metadata(
        run_dir,
        _FakeRst(header_units="furlong per fortnight"),
        warnings_unrecognised,
    )
    assert unknown_header["system"] == "unknown"
    assert unknown_header["unit_check"] == "conflict_unrecognised"
    assert any("无法识别" in item for item in warnings_unrecognised)


def test_export_run_viz_unit_conflict_downgrades_and_reports_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _write_fake_run(tmp_path)
    monkeypatch.setattr(
        viz_export,
        "_open_result",
        lambda p, read_mesh, parse_vtk: (
            Path(p),
            _FakeRst(header_units="m, kg, N, s, V, A"),
        ),
    )
    summary = export_run_viz(run_dir, top_n=1)
    assert summary["status"] == "succeeded"
    assert summary["units"]["system"] == "unknown"
    assert summary["units"]["stress"] == "unknown"
    assert any("单位不一致" in item for item in summary["warnings"])
    written = json.loads((run_dir / "viz_export.json").read_text(encoding="utf-8"))
    assert written["units"]["stress"] == "unknown"
    assert written["fields"][0]["unit"] == "unknown"
    assert any("单位不一致" in item for item in written["warnings"])


# ---------------------------------------------------------------------------
# P1-5: main-field corruption fails; optional missing fields keep warnings
# ---------------------------------------------------------------------------


def _build_with_rst(rst: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    return build_viz_payload(
        rst,
        set_index=0,
        top_n=1,
        units=_units(),
        source={"run_dir": "x", "rst": "x.rst", "set_index": 0},
    )


def test_main_field_format_error_fails_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cae_auto.post.rst_reader import RstReadError

    corrupt = _FakeRst(stress_error=viz_export.RstFormatError("corrupt ENS record"))
    with pytest.raises(RstReadError, match="corrupt ENS record"):
        _build_with_rst(corrupt)

    dof_corrupt = _FakeRst(dof_error=viz_export.RstFormatError("corrupt NSL DOF"))
    with pytest.raises(RstReadError, match="corrupt NSL DOF"):
        _build_with_rst(dof_corrupt)

    disp_corrupt = _FakeRst(
        displacement_error=viz_export.RstFormatError("corrupt displacement record")
    )
    with pytest.raises(RstReadError, match="corrupt displacement record"):
        _build_with_rst(disp_corrupt)

    run_dir = _write_fake_run(tmp_path)
    monkeypatch.setattr(
        viz_export,
        "_open_result",
        lambda p, read_mesh, parse_vtk: (Path(p), corrupt),
    )
    with pytest.raises(RstReadError, match="corrupt ENS record"):
        export_run_viz(run_dir)
    assert not (run_dir / "viz_export.json").exists()


def test_malformed_main_stress_shape_fails_instead_of_warning() -> None:
    class _BadStressRst(_FakeRst):
        def nodal_stress(self, rnum: int):
            assert rnum == 0
            return np.array([10, 20, 30, 40], dtype=np.int32), np.zeros((4, 3))

    with pytest.raises(viz_export.RstFormatError, match="nodal_stress 分量形状异常"):
        _build_with_rst(_BadStressRst())


def test_cli_export_viz_structural_error_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir = _write_fake_run(tmp_path)
    corrupt = _FakeRst(stress_error=viz_export.RstFormatError("corrupt ENS record"))
    monkeypatch.setattr(
        viz_export,
        "_open_result",
        lambda p, read_mesh, parse_vtk: (Path(p), corrupt),
    )
    code = cli.main(["export-viz", str(run_dir)])
    payload = json.loads(capsys.readouterr().out)
    assert code == 2
    assert payload["status"] == "rejected"
    assert "corrupt ENS record" in payload["error"]
    assert not (run_dir / "viz_export.json").exists()


def test_optional_temperature_field_keeps_warning_only_for_missing_field() -> None:
    from cae_auto.post.rst_reader import RstFieldError

    rst = _FakeRst(
        temperature_error=RstFieldError("temperature not present"),
        available_results=["NSL", "ENS", "TEMP"],
    )
    payload, _summary = _build_with_rst(rst)
    assert payload["status"] == "succeeded"
    assert [field["key"] for field in payload["fields"]] == [
        "equivalent_stress",
        "displacement_magnitude",
    ]
    assert any("temperature 可选字段不可用" in item for item in payload["warnings"])


def test_malformed_or_corrupt_temperature_record_fails() -> None:
    malformed = _FakeRst(
        temperature_values=(
            [10, 20, 30, 40],
            [{"bad": "value"}, {"bad": "value"}, {"bad": "value"}, {"bad": "value"}],
        ),
        available_results=["NSL", "ENS", "TEMP"],
    )
    with pytest.raises(viz_export.RstFormatError):
        _build_with_rst(malformed)

    corrupt = _FakeRst(
        temperature_error=viz_export.RstFormatError("corrupt temperature record"),
        available_results=["NSL", "ENS", "TEMP"],
    )
    with pytest.raises(viz_export.RstFormatError, match="corrupt temperature record"):
        _build_with_rst(corrupt)


# ---------------------------------------------------------------------------
# P2-10: pure 2D/shell meshes are valid surfaces; empty meshes are explicit
# ---------------------------------------------------------------------------


class _Fake2DGrid:
    def __init__(self) -> None:
        self.celltypes = np.array([9, 5], dtype=np.int32)
        self.extract_cells_called = False

    def extract_cells(self, ids: Any) -> Any:
        self.extract_cells_called = True
        raise AssertionError("pure 2D mesh should not filter cells before surface extraction")

    def extract_surface(self, algorithm: str | None = None) -> _FakeTri:
        assert algorithm == "dataset_surface"
        return _FakeTri()


def test_pure_2d_shell_mesh_is_triangulated_as_surface() -> None:
    grid = _Fake2DGrid()
    payload, _summary = _build_with_rst(_FakeRst(grid=grid))
    assert payload["mesh"]["point_count"] == 4
    assert payload["mesh"]["triangle_count"] == 2
    assert payload["mesh"]["node_ids"] == [10, 20, 30, 40]
    assert payload["mesh"]["triangles"] == [[0, 1, 2], [0, 2, 3]]
    assert [field["key"] for field in payload["fields"]] == [
        "equivalent_stress",
        "displacement_magnitude",
    ]
    assert grid.extract_cells_called is False


def test_empty_or_unknown_vtk_cells_report_clear_error() -> None:
    class _EmptyGrid:
        celltypes = np.array([], dtype=np.int32)

    with pytest.raises(viz_export.RstFormatError, match="没有可导出的 2D/3D 单元"):
        _build_with_rst(_FakeRst(grid=_EmptyGrid()))


# ---------------------------------------------------------------------------
# P2-11: bare temperature arrays are never assumed to follow mesh order
# ---------------------------------------------------------------------------


def test_bare_temperature_array_is_skipped_with_explicit_warning() -> None:
    rst = _FakeRst(
        temperature_values=np.array([20.0, 21.0, 22.0, 23.0, 24.0, 25.0]),
        available_results=["NSL", "ENS", "TEMP"],
    )
    payload, _summary = _build_with_rst(rst)
    assert [field["key"] for field in payload["fields"]] == [
        "equivalent_stress",
        "displacement_magnitude",
    ]
    assert any(
        "temperature 跳过" in item and "节点顺序" in item
        for item in payload["warnings"]
    )


# ---------------------------------------------------------------------------
# P2-8: atomic write via same-dir mkstemp + fsync + replace; symlink rejected
# ---------------------------------------------------------------------------


def test_atomic_write_json_streams_compact_json_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "out" / "data.json"
    payload = {"b": [1, 2], "中文": "值", "nested": {"a": True}}
    events: list[str] = []
    real_fsync = viz_export.os.fsync
    real_replace = viz_export.os.replace

    def fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def replace(src: Any, dst: Any) -> None:
        events.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(viz_export.os, "fsync", fsync)
    monkeypatch.setattr(viz_export.os, "replace", replace)
    viz_export._atomic_write_json(target, payload)
    assert events == ["fsync", "replace"]
    assert json.loads(target.read_text(encoding="utf-8")) == payload
    assert target.read_text(encoding="utf-8") == json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")
    )
    assert list(target.parent.glob(f".{target.name}.*.tmp")) == []
    assert not (target.parent / (target.name + ".tmp")).exists()


def test_atomic_write_json_failure_preserves_old_file_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "data.json"
    viz_export._atomic_write_json(target, {"old": 1})
    original = target.read_bytes()

    def fail_replace(src: Any, dst: Any) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(viz_export.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        viz_export._atomic_write_json(target, {"new": 2})
    assert target.read_bytes() == original
    assert list(tmp_path.glob(f".{target.name}.*.tmp")) == []
    assert not (tmp_path / (target.name + ".tmp")).exists()


def _symlink_or_fake(link: Path, target: Path, monkeypatch: pytest.MonkeyPatch) -> bool:
    try:
        os.symlink(target, link)
        return True
    except (OSError, NotImplementedError):
        # Windows privilege restrictions: exercise the same branch with a
        # patched Path.is_symlink so the rejection logic is still tested.
        link.write_text("placeholder", encoding="utf-8")
    original_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == link:
            return True
        return original_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    return False


def test_atomic_write_json_rejects_symlink_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = tmp_path / "real.json"
    real.write_text("keep", encoding="utf-8")
    link = tmp_path / "link.json"
    is_real_link = _symlink_or_fake(link, real, monkeypatch)
    with pytest.raises(viz_export.VizExportError, match="符号链接"):
        viz_export._atomic_write_json(link, {"a": 1})
    assert real.read_text(encoding="utf-8") == "keep"
    assert link.read_text(encoding="utf-8") == ("keep" if is_real_link else "placeholder")
    assert list(tmp_path.glob(".link.json.*.tmp")) == []


def test_export_run_viz_rejects_symlink_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _write_fake_run(tmp_path)
    real = tmp_path / "real.json"
    real.write_text("old", encoding="utf-8")
    link = tmp_path / "link.json"
    is_real_link = _symlink_or_fake(link, real, monkeypatch)
    monkeypatch.setattr(
        viz_export, "_open_result", lambda p, read_mesh, parse_vtk: (Path(p), _FakeRst())
    )
    with pytest.raises(VizExportError, match="符号链接"):
        export_run_viz(run_dir, output=link)
    assert real.read_text(encoding="utf-8") == "old"
    assert link.read_text(encoding="utf-8") == ("old" if is_real_link else "placeholder")
    assert not (run_dir / "viz_export.json").exists()

def test_export_viz_requires_system_when_multiple_rst(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _write_fake_run(tmp_path)
    extra = run_dir / "proj" / "proj_files" / "dp0" / "SYS-2" / "MECH"
    extra.mkdir(parents=True)
    (extra / "file.rst").write_bytes(b"fake-rst-2")
    monkeypatch.setattr(
        viz_export, "_open_result", lambda p, read_mesh, parse_vtk: (Path(p), _FakeRst())
    )
    with pytest.raises(FileNotFoundError, match="--system"):
        export_run_viz(run_dir)
    summary = export_run_viz(run_dir, system="2")
    assert summary["status"] == "succeeded"
    assert "SYS-2" in summary["rst"]
    with pytest.raises(FileNotFoundError, match="未匹配"):
        export_run_viz(run_dir, system="SYS-1")


def test_export_viz_fields_subset_and_soft_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _write_fake_run(tmp_path)
    monkeypatch.setattr(
        viz_export, "_open_result", lambda p, read_mesh, parse_vtk: (Path(p), _FakeRst())
    )
    summary = export_run_viz(
        run_dir,
        fields=["displacement_magnitude"],
        max_nodes=1,
        max_triangles=1,
    )
    assert [field["key"] for field in summary["fields"]] == ["displacement_magnitude"]
    assert summary["limits"]["exceeded"] is True
    assert summary["limits"]["truncated"] is False
    assert any("viz_soft_limit_exceeded" in item for item in summary["warnings"])
    written = json.loads((run_dir / "viz_export.json").read_text(encoding="utf-8"))
    assert [field["key"] for field in written["fields"]] == ["displacement_magnitude"]
    assert written["limits"]["max_nodes"] == 1

