"""A2-code stress peak location, suggestions, CLI and convergence report peaks."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import yaml

from cae_auto import cli, pipeline
from cae_auto.convergence import run_mesh_convergence
from cae_auto.pipeline import PipelineOutcome
from cae_auto.post import rst_reader
from cae_auto.post.peak import locate_stress_peak
from cae_auto.post.rst_reader import locate_top_peak_nodes


def _stress(sx: float, sy: float = 0.0, sz: float = 0.0, sxy: float = 0.0, syz: float = 0.0, sxz: float = 0.0) -> list[float]:
    return [sx, sy, sz, sxy, syz, sxz]


class _FakeMesh:
    def __init__(self) -> None:
        self.n_node = 4
        self.n_elem = 2
        self.nodes = np.array(
            [
                [0.0, 0.0, 0.0],
                [1.0, 2.0, 3.0],
                [4.0, 5.0, 6.0],
                [7.0, 8.0, 9.0],
            ]
        )
        self.nnum = np.array([10, 20, 30, 40], dtype=np.int32)
        self.enum = np.array([100, 200], dtype=np.int32)
        self.etype = np.array([186, 186], dtype=np.int32)
        self.et_id = np.array([1, 1], dtype=np.int32)
        self.material_type = np.array([1, 1], dtype=np.int32)
        self.node_components: dict[str, np.ndarray] = {}
        self.element_components: dict[str, np.ndarray] = {}


def _fake_result_class(calls: list[dict[str, Any]]):
    class FakeResult:
        def __init__(self, filename: str, read_mesh: bool = True, parse_vtk: bool = True, **kwargs: Any) -> None:
            calls.append({"filename": filename, "read_mesh": read_mesh, "parse_vtk": parse_vtk})
            self.nsets = 1
            self.version = 25.2
            self.time_values = np.array([1.0])
            self._resultheader = {
                "verstring": "25.2",
                "title": "fake--Static Structural",
                "subtitle": "",
                "jobname": "file0",
                "product": "FULL",
                "units": "User Defined",
                "nnod": 4,
                "nelm": 2,
                "numdof": 3,
                "nSector": 1,
                "ls_table": np.array([[1, 1, 1]], dtype=np.int32),
            }
            self.available_results = ["NSL", "ENS"]
            self._mesh = _FakeMesh()

        @property
        def mesh(self) -> _FakeMesh:
            return self._mesh

        def result_dof(self, set_index: int) -> list[str]:
            return ["UX", "UY", "UZ"]

        def solution_info(self, set_index: int) -> dict[str, Any]:
            return {"timfrq": 1.0, "cptime": 0.5, "tref": 22.0, "tunif": 22.0, "lfactn": 1.0}

        def nodal_stress(self, set_index: int):
            return (
                np.array([10, 20, 30, 40], dtype=np.int32),
                np.array(
                    [
                        _stress(50.0),
                        _stress(200.0),
                        np.full(6, np.nan),
                        _stress(100.0),
                    ]
                ),
            )

        def element_stress(self, set_index: int):
            return (
                np.array([100, 200], dtype=np.int32),
                [
                    np.array([_stress(10.0), _stress(120.0)]),
                    np.array([_stress(300.0), np.full(6, np.nan)]),
                ],
                [np.array([10, 20], dtype=np.int32), np.array([30, 40], dtype=np.int32)],
            )

    return FakeResult


def test_locate_top_peak_nodes_nodal_and_element_with_coords(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rst_path = tmp_path / "file.rst"
    original_bytes = b"fake-rst-bytes"
    rst_path.write_bytes(original_bytes)
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(rst_reader, "_import_result_class", lambda: _fake_result_class(calls))

    nodal = locate_top_peak_nodes(rst_path, kind="nodal", top_n=2)
    assert nodal["kind"] == "nodal"
    assert nodal["max_value_si"] == pytest.approx(200.0)
    assert nodal["max_node_id"] == 20
    assert nodal["max_coord"] == [1.0, 2.0, 3.0]
    assert [peak["node_id"] for peak in nodal["peaks"]] == [20, 40]
    assert nodal["peaks"][1]["coord"] == [7.0, 8.0, 9.0]
    assert nodal["valid_samples"] == 3
    assert nodal["skipped_nonfinite_samples"] == 1
    assert calls[-1]["parse_vtk"] is True

    element = locate_top_peak_nodes(rst_path, kind="element", top_n=2)
    assert element["kind"] == "element"
    assert element["max_value_si"] == pytest.approx(300.0)
    assert element["max_element_id"] == 200
    assert element["max_node_id"] == 30
    assert element["max_coord"] == [4.0, 5.0, 6.0]
    assert element["peaks"][0]["rank"] == 1
    assert element["peaks"][1]["value_si"] == pytest.approx(120.0)
    assert element["peaks"][1]["coord"] == [1.0, 2.0, 3.0]
    assert calls[-1]["parse_vtk"] is False
    # Read-only contract: RST bytes are unchanged.
    assert rst_path.read_bytes() == original_bytes


def test_locate_top_peak_nodes_validates_arguments(tmp_path: Path) -> None:
    rst_path = tmp_path / "file.rst"
    rst_path.write_bytes(b"x")
    with pytest.raises(ValueError, match="kind"):
        locate_top_peak_nodes(rst_path, kind="bad")
    with pytest.raises(ValueError, match="top_n"):
        locate_top_peak_nodes(rst_path, kind="nodal", top_n=0)


def _inventory_fixture() -> dict[str, Any]:
    faces = []
    axes = {
        1197: (85.0, 46.0),
        1199: (44.0, 53.0),
        1200: (-44.0, 53.0),
        1201: (-85.0, 46.0),
        1206: (85.0, -46.5),
        1207: (44.0, -53.0),
        1208: (-44.0, -53.0),
        1209: (-85.0, -46.5),
    }
    for face_id, (x, y) in axes.items():
        faces.append(
            {
                "id": face_id,
                "surface_type": "GeoSurfaceCylinder",
                "radius_raw": 1.7,
                "axis_point_raw": [x, y, 19.25],
                "axis_direction_raw": [0.0, 0.0, 1.0],
                "centroid_raw": [x, y, 19.25],
            }
        )
    return {
        "schema_version": "1.0",
        "model_sha256": "a" * 64,
        "bodies": [
            {
                "index": 0,
                "name": "cavity",
                "faces": [
                    {
                        "id": 877,
                        "surface_type": "GeoSurfaceCylinder",
                        "radius_raw": 1.25,
                        "axis_point_raw": [-44.0, -53.0, 12.75],
                        "axis_direction_raw": [0.0, 0.0, -1.0],
                        "centroid_raw": [-44.0, -53.0, 12.75],
                    }
                ],
            },
            {"index": 1, "name": "cover", "faces": faces},
        ],
    }


def _make_peak_run_dir(tmp_path: Path, *, with_rst: bool = True) -> Path:
    run_dir = tmp_path / "run"
    (run_dir / "input").mkdir(parents=True)
    (run_dir / "input" / "inventory_snapshot.json").write_text(
        json.dumps(_inventory_fixture()), encoding="utf-8"
    )
    (run_dir / "input" / "case_snapshot.yaml").write_text(
        yaml.safe_dump(
            {
                "case_id": "dz097",
                "mesh": {"decision": "explicit", "global_size_mm": 1.4285714285714286},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (run_dir / "unit_system.txt").write_text(
        "requested=StandardNMM\nafter=StandardNMM\n", encoding="utf-8"
    )
    solver_dir = run_dir / "proj" / "proj_files" / "dp0" / "SYS-1" / "MECH"
    solver_dir.mkdir(parents=True)
    if with_rst:
        (solver_dir / "file.rst").write_bytes(b"fake-rst")
    (run_dir / "results.json").write_text(
        json.dumps(
            {
                "static_solver_files_directory": str(solver_dir) + "\\",
                "static_equivalent_stress_maximum": "0.46232470256924296 [MPa]",
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "pipeline_result.json").write_text(
        json.dumps(
            {
                "run_id": "r01",
                "status": "succeeded",
                "metrics": {"static_equivalent_stress_max_Pa": 462324.702569243},
            }
        ),
        encoding="utf-8",
    )
    return run_dir


def _fake_peak_result(rst_path: Path | str, **kwargs: Any) -> dict[str, Any]:
    return {
        "path": str(rst_path),
        "reader_version": 25.2,
        "result_set": {"set_index": 0},
        "value_units": "RST consistent solver units (no conversion)",
        "coord_units": "RST consistent solver units (no conversion)",
        "peaks": [
            {
                "rank": 1,
                "value_si": 0.46232470256924335,
                "node_id": 339080,
                "element_id": None,
                "stress_node_index": None,
                "coord": [-42.94006734, -51.67088648, 18.5],
            }
        ],
        "valid_samples": 100,
        "skipped_nonfinite_samples": 10,
        "total_samples": 110,
        "elements_total": None,
        "elements_with_valid_stress": None,
    }


def test_locate_stress_peak_matches_face_and_suggests_refinements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _make_peak_run_dir(tmp_path)
    import cae_auto.post.peak as peak_module

    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", _fake_peak_result)
    result = locate_stress_peak(run_dir, kind="nodal", top_n=1)
    assert result["status"] == "ok"
    assert result["top_peak"]["node_id"] == 339080
    assert result["top_peak"]["coord"] == [-42.94006734, -51.67088648, 18.5]
    assert result["face_location"]["located"] is True
    assert result["face_location"]["face_id"] == 1208
    assert result["face_location"]["body_index"] == 1
    assert result["face_location"]["radius_mm"] == pytest.approx(1.7)
    assert result["face_location"]["distance_mm"] < 1e-6

    refinement = result["suggested_refinements"][0]
    assert refinement["target"] == "face"
    assert refinement["face_ids"] == [1197, 1199, 1200, 1201, 1206, 1207, 1208, 1209]
    assert refinement["size_mm"] == pytest.approx(0.89)
    assert refinement["behavior"] == "soft"
    assert result["tier_suggestion"]["tier_sizes_mm"] == pytest.approx([0.89, 0.60, 0.42])
    assert "face_ids" in result["suggested_refinements_yaml"]
    assert "size_mm: 0.89" in result["suggested_refinements_yaml"]
    assert result["unit_system"]["after"] == "StandardNMM"


def test_locate_stress_peak_without_rst_marks_unavailable_with_fallback(
    tmp_path: Path,
) -> None:
    run_dir = _make_peak_run_dir(tmp_path, with_rst=False)
    result = locate_stress_peak(run_dir)
    assert result["status"] == "unavailable"
    assert result["reason"] == "no_rst_found"
    assert result["results_fallback"] is not None
    assert result["results_fallback"]["value_Pa"] == pytest.approx(462324.702569243)
    assert result["suggested_refinements"] == []
    assert result["peaks"] == []


def test_cli_locate_stress_peak_outputs_json(tmp_path: Path, capsys) -> None:
    run_dir = _make_peak_run_dir(tmp_path, with_rst=False)
    rc = cli.main(["locate-stress-peak", str(run_dir)])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert payload["status"] == "unavailable"
    assert payload["results_fallback"]["value_Pa"] == pytest.approx(462324.702569243)

    rc_bad = cli.main(["locate-stress-peak", str(tmp_path / "missing")])
    rejected = json.loads(capsys.readouterr().out)
    assert rc_bad == 2
    assert rejected["status"] == "rejected"


def test_convergence_report_peak_table_and_distance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path = tmp_path / "model.step"
    model_path.write_text("ISO-10303-21;", encoding="utf-8")
    case_path = tmp_path / "case.yaml"
    case_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "1.0",
                "case_id": "conv_case",
                "model": {"file": "model.step", "units": "mm"},
                "materials": [{"target": "body:beam", "grade": "DEFAULT"}],
                "supports": [{"type": "fixed", "target": "face:F_fixed"}],
                "loads": [
                    {"type": "force", "target": "face:F_load", "vector_N": [0.0, 1.0, 0.0]}
                ],
                "mesh": {"decision": "convergence"},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (tmp_path / "observed_inventory.json").write_text(
        json.dumps({"schema_version": "1.0", "bodies": []}), encoding="utf-8"
    )
    peaks_by_run = {
        "convPeak_L1": {
            "value_si": 0.493530482828872,
            "node_id": 152062,
            "coord": [-43.47467111, -51.38320392, 18.5],
        },
        "convPeak_L2": {
            "value_si": 0.46232470256924335,
            "node_id": 339080,
            "coord": [-42.94006734, -51.67088648, 18.5],
        },
    }

    def fake_run_case(case_path: Any, *, run_id: str, run_root: Any, **kwargs: Any) -> PipelineOutcome:
        data = yaml.safe_load(Path(case_path).read_text(encoding="utf-8"))
        level_dir = (Path(run_root).expanduser() / data["case_id"] / run_id).resolve()
        solver_dir = level_dir / "proj" / "proj_files" / "dp0" / "SYS-1" / "MECH"
        solver_dir.mkdir(parents=True)
        (solver_dir / "file.rst").write_bytes(b"fake-rst")
        (level_dir / "results.json").write_text(
            json.dumps({"static_solver_files_directory": str(solver_dir) + "\\"}),
            encoding="utf-8",
        )
        (level_dir / "unit_system.txt").write_text(
            "requested=StandardNMM\nafter=StandardNMM\n", encoding="utf-8"
        )
        return PipelineOutcome(
            case_id="conv_case",
            run_id=run_id,
            analysis="static_loads",
            status="succeeded",
            run_dir=str(level_dir),
            manifest_path=None,
            manifest_verified=True,
            transport_ok=True,
            duration_s=0.1,
            metrics={"max_equivalent_stress_Pa": 462324.702569243},
        )

    monkeypatch.setattr(pipeline, "run_case", fake_run_case)

    def fake_locate(rst_path: Any, *, kind: str = "nodal", set_index: int = 0, top_n: int = 5):
        text = str(rst_path)
        run_id = text.split("convPeak_")[1].split("\\")[0].split("/")[0]
        run_key = f"convPeak_{run_id}"
        peak = peaks_by_run[run_key]
        return {
            "path": text,
            "reader_version": 25.2,
            "result_set": {"set_index": set_index},
            "value_units": "RST consistent solver units (no conversion)",
            "coord_units": "RST consistent solver units (no conversion)",
            "peaks": [
                {
                    "rank": 1,
                    "value_si": peak["value_si"],
                    "node_id": peak["node_id"],
                    "element_id": None,
                    "stress_node_index": None,
                    "coord": peak["coord"],
                }
            ],
            "valid_samples": 100,
            "skipped_nonfinite_samples": 0,
            "total_samples": 100,
            "elements_total": None,
            "elements_with_valid_stress": None,
        }

    monkeypatch.setattr(rst_reader, "locate_top_peak_nodes", fake_locate)
    result = run_mesh_convergence(
        case_path,
        run_id="convPeak",
        run_root=tmp_path / "runs",
        sizes=[2.8, 1.43],
    )
    assert result["status"] == "succeeded"
    peaks = result["peaks"]
    assert [peak["level"] for peak in peaks] == [1, 2]
    assert peaks[0]["source"] == "rst_nodal"
    assert peaks[0]["value"] == pytest.approx(0.493530482828872)
    assert peaks[1]["node_id"] == 339080
    assert peaks[1]["coord"] == [-42.94006734, -51.67088648, 18.5]
    expected_distance = math.sqrt(
        (-42.94006734 + 43.47467111) ** 2
        + (-51.67088648 + 51.38320392) ** 2
    )
    assert peaks[1]["distance_to_previous"] == pytest.approx(expected_distance, rel=1e-6)
    assert peaks[1]["distance_to_previous_level"] == 1
    report = Path(result["report_path"]).read_text(encoding="utf-8")
    assert "## Peak locations (static equivalent stress, nodal)" in report
    assert "339080" in report
    assert "Distance to previous" in report
