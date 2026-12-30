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
                "vertices_raw": [[-50.0, -60.0, 5.0], [0.0, 0.0, 20.0]],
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
            {
                "index": 1,
                "name": "cover",
                "vertices_raw": [[-100.0, -100.0, 12.0], [100.0, 100.0, 26.0]],
                "faces": faces,
            },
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
    assert result["face_location"]["axial_range_verified"] is True
    assert result["face_location"]["axial_within_range"] is True
    assert result["length_unit"] == "mm"
    assert result["length_unit_scale_to_mm"] == 1.0
    # P2-15: value_units/values_unit aliases stay consistent on peaks and parent.
    assert result["top_peak"]["value_units"] == result["value_units"]
    assert result["top_peak"]["values_unit"] == result["value_units"]
    assert result["values_unit"] == result["value_units"]
    assert result["top_peak"]["coord_unit"] == result["coord_units"]
    assert result["top_peak"]["coord_units"] == result["coord_units"]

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


# ---------------------------------------------------------------------------
# P1-1: results.json stress string fallback units (Pa/kPa/MPa/GPa, optional brackets)
# ---------------------------------------------------------------------------


def _make_fallback_dir(
    tmp_path: Path,
    *,
    results: dict[str, Any] | None = None,
    outcome: dict[str, Any] | None = None,
) -> Path:
    run_dir = tmp_path / "fallback_run"
    (run_dir / "input").mkdir(parents=True, exist_ok=True)
    if results is not None:
        (run_dir / "results.json").write_text(json.dumps(results), encoding="utf-8")
    if outcome is not None:
        (run_dir / "pipeline_result.json").write_text(json.dumps(outcome), encoding="utf-8")
    return run_dir


@pytest.mark.parametrize(
    "raw, expected_pa",
    [
        ("12.5 [Pa]", 12.5),
        ("12.5 Pa", 12.5),
        ("0.5[kPa]", 500.0),
        (" 0.46 MPa ", 460000.0),
        ("0.46[ MPa ]", 460000.0),
        ("2 [GPa]", 2e9),
        ("2GPa", 2e9),
    ],
)
def test_peak_fallback_parses_stress_unit_strings(
    tmp_path: Path, raw: str, expected_pa: float
) -> None:
    run_dir = _make_fallback_dir(
        tmp_path, results={"static_equivalent_stress_maximum": raw}
    )
    result = locate_stress_peak(run_dir)
    assert result["status"] == "unavailable"
    assert result["reason"] == "no_rst_found"
    assert result["results_fallback"]["value_Pa"] == pytest.approx(expected_pa)
    assert result["warnings"] == []


@pytest.mark.parametrize(
    "raw",
    ["3 [bar]", "0.46", "abc MPa", "NaN MPa", "inf MPa"],
)
def test_peak_fallback_rejects_unknown_missing_or_nonfinite_units(
    tmp_path: Path, raw: str
) -> None:
    run_dir = _make_fallback_dir(
        tmp_path, results={"static_equivalent_stress_maximum": raw}
    )
    result = locate_stress_peak(run_dir)
    assert result["results_fallback"] is None
    assert result["warnings"], "skipped stress string must be reported"
    assert any("跳过" in warning for warning in result["warnings"])


def test_peak_fallback_skips_nonfinite_numeric_and_keeps_valid_candidate(
    tmp_path: Path,
) -> None:
    run_dir = _make_fallback_dir(
        tmp_path,
        results={"static_equivalent_stress_maximum": "3 [bar]"},
        outcome={
            "metrics": {
                "max_equivalent_stress_Pa": float("nan"),
                "static_equivalent_stress_max_Pa": 123.0,
            }
        },
    )
    result = locate_stress_peak(run_dir)
    assert result["results_fallback"]["value_Pa"] == pytest.approx(123.0)
    assert result["results_fallback"]["source"] == "pipeline_result.json:static_equivalent_stress_max_Pa"
    assert len(result["warnings"]) == 2


# ---------------------------------------------------------------------------
# P1-2: coaxial same-radius cylindrical faces constrained by axial range
# ---------------------------------------------------------------------------


def _write_location_run_dir(
    tmp_path: Path,
    inventory: dict[str, Any],
    *,
    unit_text: str | None = "requested=StandardNMM\nafter=StandardNMM\n",
    with_rst: bool = True,
) -> Path:
    run_dir = tmp_path / "loc_run"
    (run_dir / "input").mkdir(parents=True, exist_ok=True)
    (run_dir / "input" / "inventory_snapshot.json").write_text(
        json.dumps(inventory), encoding="utf-8"
    )
    if unit_text is not None:
        (run_dir / "unit_system.txt").write_text(unit_text, encoding="utf-8")
    solver_dir = run_dir / "proj" / "proj_files" / "dp0" / "SYS-1" / "MECH"
    solver_dir.mkdir(parents=True)
    if with_rst:
        (solver_dir / "file.rst").write_bytes(b"fake-rst")
    return run_dir


def _coaxial_dual_cylinder_inventory(*, scale: float = 1.0) -> dict[str, Any]:
    def s(value: float) -> float:
        return value * scale

    return {
        "schema_version": "1.0",
        "bodies": [
            {
                "index": 0,
                "name": "lower_boss",
                "vertices_raw": [[s(-3.0), s(-3.0), s(4.0)], [s(3.0), s(3.0), s(16.0)]],
                "faces": [
                    {
                        "id": 200,
                        "surface_type": "GeoSurfaceCylinder",
                        "radius_raw": s(2.0),
                        "axis_point_raw": [0.0, 0.0, 0.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                        "centroid_raw": [0.0, 0.0, s(10.0)],
                    }
                ],
            },
            {
                "index": 1,
                "name": "upper_boss",
                "vertices_raw": [[s(-3.0), s(-3.0), s(20.0)], [s(3.0), s(3.0), s(32.0)]],
                "faces": [
                    {
                        "id": 100,  # lower id: radial-only sorting would wrongly pick this
                        "surface_type": "GeoSurfaceCylinder",
                        "radius_raw": s(2.0),
                        "axis_point_raw": [0.0, 0.0, 0.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                        "centroid_raw": [0.0, 0.0, s(26.0)],
                    }
                ],
            },
        ],
    }


def test_locate_face_rejects_coaxial_same_radius_outside_axial_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _write_location_run_dir(tmp_path, _coaxial_dual_cylinder_inventory())
    import cae_auto.post.peak as peak_module

    def fake_peak(rst_path: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "value_units": "raw",
            "coord_units": "raw",
            "peaks": [{"rank": 1, "value_si": 1.0, "coord": [2.0, 0.0, 10.0]}],
        }

    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", fake_peak)
    result = locate_stress_peak(run_dir)
    location = result["face_location"]
    assert location["located"] is True
    assert location["face_id"] == 200
    assert location["body_index"] == 0
    assert location["axial_range_verified"] is True
    assert location["axial_within_range"] is True
    assert location["axial_range_mm"] == pytest.approx([4.0, 16.0])
    by_id = {c["face_id"]: c for c in location["nearest_candidates"]}
    assert by_id[100]["axial_within_range"] is False
    assert by_id[100]["axial_range_mm"] == pytest.approx([20.0, 32.0])

    # Peak outside both cylinders' axial ranges must not claim located=True.
    location_out = peak_module._locate_face(
        [2.0, 0.0, 50.0],
        _coaxial_dual_cylinder_inventory(),
        tol_mm=1e-3,
    )
    assert location_out["located"] is False
    assert location_out["reason"] == "no_cylindrical_face_within_axial_range"


# ---------------------------------------------------------------------------
# P1-3: length units (mm/m supported, unknown unit systems fail closed)
# ---------------------------------------------------------------------------


def test_locate_stress_peak_converts_metre_inventory_and_coordinates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _write_location_run_dir(
        tmp_path,
        _coaxial_dual_cylinder_inventory(scale=1e-3),
        unit_text="requested=StandardMKS\nafter=StandardMKS\n",
    )
    import cae_auto.post.peak as peak_module

    def fake_peak(rst_path: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "value_units": "raw",
            "coord_units": "raw",
            "peaks": [{"rank": 1, "value_si": 1.0, "coord": [0.002, 0.0, 0.010]}],
        }

    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", fake_peak)
    result = locate_stress_peak(run_dir)
    assert result["status"] == "ok"
    assert result["length_unit"] == "m"
    assert result["length_unit_scale_to_mm"] == 1000.0
    location = result["face_location"]
    assert location["located"] is True
    assert location["face_id"] == 200
    assert location["radius_mm"] == pytest.approx(2.0)
    assert location["distance_mm"] < 1e-6
    refinement = result["suggested_refinements"][0]
    expected_base = round(2.0 * math.pi * 2.0 / 12.0, 2)
    assert refinement["size_mm"] == pytest.approx(expected_base)
    assert result["tier_suggestion"]["tier_sizes_mm"] == pytest.approx(
        [
            round(expected_base, 2),
            round(expected_base * 0.674, 2),
            round(expected_base * 0.472, 2),
        ]
    )


def test_locate_stress_peak_fails_closed_for_unsupported_or_missing_unit_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cae_auto.post.peak as peak_module

    called = {"count": 0}

    def fail_if_called(rst_path: Any, **kwargs: Any) -> dict[str, Any]:
        called["count"] += 1
        raise AssertionError("must not locate peaks with unsupported units")

    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", fail_if_called)

    run_bad = _write_location_run_dir(
        tmp_path / "bad",
        _coaxial_dual_cylinder_inventory(),
        unit_text="requested=StandardBIN\nafter=StandardBIN\n",
    )
    result = locate_stress_peak(run_bad)
    assert result["status"] == "unavailable"
    assert "unsupported_unit_system" in result["reason"]
    assert result["length_unit"] is None
    assert result["suggested_refinements"] == []

    run_missing = _write_location_run_dir(
        tmp_path / "missing_units",
        _coaxial_dual_cylinder_inventory(),
        unit_text=None,
    )
    result_missing = locate_stress_peak(run_missing)
    assert result_missing["status"] == "unavailable"
    assert "unit_system_missing" in result_missing["reason"]
    assert called["count"] == 0


# ---------------------------------------------------------------------------
# P2-12: RST discovery path resolution, confinement, multi-system selection
# ---------------------------------------------------------------------------


def test_find_rst_resolves_relative_solver_path_against_run_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto.post import peak as peak_module

    run_dir = tmp_path / "run"
    solver_dir = run_dir / "proj" / "proj_files" / "dp0" / "SYS-1" / "MECH"
    solver_dir.mkdir(parents=True)
    rst = solver_dir / "file.rst"
    rst.write_bytes(b"fake")
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    warnings: list[str] = []
    candidates: list[str] = []
    path, selection = peak_module._find_rst(
        run_dir,
        {"static_solver_files_directory": "proj/proj_files/dp0/SYS-1/MECH"},
        warnings=warnings,
        candidates_out=candidates,
    )
    assert path == rst.resolve()
    assert selection == "results.static_solver_files_directory"
    assert candidates == [str(rst.resolve())]
    assert warnings == []


def test_find_rst_rejects_results_path_outside_run_dir(tmp_path: Path) -> None:
    from cae_auto.post import peak as peak_module

    outside_solver = tmp_path / "outside" / "MECH"
    outside_solver.mkdir(parents=True)
    (outside_solver / "file.rst").write_bytes(b"fake")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    warnings: list[str] = []
    candidates: list[str] = []
    path, selection = peak_module._find_rst(
        run_dir,
        {"static_solver_files_directory": str(outside_solver)},
        warnings=warnings,
        candidates_out=candidates,
    )
    assert path is None
    assert selection == "no_rst_found"
    assert candidates == []
    assert any("run 目录之外" in warning for warning in warnings)


def _make_system_rst(run_dir: Path, system: str) -> Path:
    solver_dir = run_dir / "proj" / "proj_files" / "dp0" / system / "MECH"
    solver_dir.mkdir(parents=True)
    path = solver_dir / "file.rst"
    path.write_bytes(b"fake")
    return path


def test_find_rst_multi_system_selection_is_explicit(tmp_path: Path) -> None:
    from cae_auto.post import peak as peak_module

    run_dir = tmp_path / "run"
    sys2 = _make_system_rst(run_dir, "SYS-2")
    warnings: list[str] = []
    candidates: list[str] = []
    path, selection = peak_module._find_rst(
        run_dir, None, warnings=warnings, candidates_out=candidates
    )
    assert path == sys2.resolve()
    assert selection == "proj_glob"
    assert warnings == []

    sys1 = _make_system_rst(run_dir, "SYS-1")
    warnings.clear()
    candidates.clear()
    path, selection = peak_module._find_rst(
        run_dir, None, warnings=warnings, candidates_out=candidates
    )
    # B-08 P1: multiple RST systems fail closed instead of silently picking SYS-1
    assert path is None
    assert selection == "ambiguous_rst_requires_system"
    assert set(candidates) == {str(sys1.resolve()), str(sys2.resolve())}
    assert any("--system" in warning or "无法唯一确定" in warning for warning in warnings)

    warnings.clear()
    candidates.clear()
    path, selection = peak_module._find_rst(
        run_dir, None, warnings=warnings, candidates_out=candidates, system="SYS-1"
    )
    assert path == sys1.resolve()
    assert selection == "explicit_system:SYS-1"
    assert not warnings
    path_numeric, selection_numeric = peak_module._find_rst(run_dir, None, system="2")
    assert path_numeric == sys2.resolve()
    assert selection_numeric == "explicit_system:SYS-2"
    path_missing, selection_missing = peak_module._find_rst(run_dir, None, system="SYS-3")
    assert path_missing is None
    assert selection_missing == "explicit_system_not_found"


def test_find_rst_without_sys1_multiple_warns_and_picks_sorted_first(
    tmp_path: Path,
) -> None:
    from cae_auto.post import peak as peak_module

    run_dir = tmp_path / "run"
    sys2 = _make_system_rst(run_dir, "SYS-2")
    sys3 = _make_system_rst(run_dir, "SYS-3")
    warnings: list[str] = []
    candidates: list[str] = []
    path, selection = peak_module._find_rst(
        run_dir, None, warnings=warnings, candidates_out=candidates
    )
    assert path is None
    assert selection == "ambiguous_rst_requires_system"
    assert len(candidates) == 2
    assert any("--system" in warning for warning in warnings)
    explicit_path, explicit_selection = peak_module._find_rst(
        run_dir, None, system="SYS-3"
    )
    assert explicit_path == sys3.resolve()
    assert explicit_selection == "explicit_system:SYS-3"


def test_locate_stress_peak_surfaces_candidates_and_selection_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cae_auto.post.peak as peak_module

    run_dir = _write_location_run_dir(tmp_path, _inventory_fixture())
    sys2 = _make_system_rst(run_dir, "SYS-2")
    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", _fake_peak_result)
    ambiguous = locate_stress_peak(run_dir, kind="nodal", top_n=1)
    assert ambiguous["status"] == "unavailable"
    assert ambiguous["reason"] == "ambiguous_rst_requires_system"
    assert len(ambiguous["rst_candidates"]) == 2
    assert str(sys2.resolve()) in ambiguous["rst_candidates"]
    assert any("--system" in warning for warning in ambiguous["warnings"])

    result = locate_stress_peak(run_dir, kind="nodal", top_n=1, system="SYS-1")
    assert result["status"] == "ok"
    assert result["rst_selection"] == "explicit_system:SYS-1"
    assert len(result["rst_candidates"]) == 2
    assert str(sys2.resolve()) in result["rst_candidates"]


# ---------------------------------------------------------------------------
# P2-13: corrupt inputs stay diagnosable; programming errors are not swallowed
# ---------------------------------------------------------------------------


def test_locate_stress_peak_records_corrupt_input_diagnostics(tmp_path: Path) -> None:
    run_dir = tmp_path / "corrupt"
    (run_dir / "input").mkdir(parents=True)
    (run_dir / "results.json").write_text("{not-json", encoding="utf-8")
    (run_dir / "input" / "case_snapshot.yaml").write_text(
        "mesh: [unclosed", encoding="utf-8"
    )
    (run_dir / "input" / "inventory_snapshot.json").write_text(
        "[1, 2, 3]", encoding="utf-8"
    )
    result = locate_stress_peak(run_dir)
    assert result["status"] == "unavailable"
    assert result["reason"] == "no_rst_found"
    assert any("results.json" in warning and "JSONDecodeError" in warning for warning in result["warnings"])
    assert any("case_snapshot.yaml" in warning for warning in result["warnings"])
    assert any(
        "inventory_snapshot.json" in warning and "顶层不是" in warning
        for warning in result["warnings"]
    )


def test_locate_stress_peak_propagates_unexpected_programming_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cae_auto.post.peak as peak_module

    run_dir = _make_peak_run_dir(tmp_path)

    def buggy(rst_path: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("programming bug")

    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", buggy)
    with pytest.raises(RuntimeError, match="programming bug"):
        locate_stress_peak(run_dir)


def test_locate_stress_peak_expected_errors_still_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cae_auto.post.peak as peak_module
    from cae_auto.post.rst_reader import RstReadError

    run_dir = _make_peak_run_dir(tmp_path)

    def rst_fail(rst_path: Any, **kwargs: Any) -> dict[str, Any]:
        raise RstReadError("bad rst")

    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", rst_fail)
    result = locate_stress_peak(run_dir)
    assert result["status"] == "unavailable"
    assert result["reason"].startswith("rst_read_error: RstReadError")
    assert result["results_fallback"]["value_Pa"] == pytest.approx(462324.702569243)

    def value_fail(rst_path: Any, **kwargs: Any) -> dict[str, Any]:
        raise ValueError("bad set index")

    monkeypatch.setattr(peak_module, "locate_top_peak_nodes", value_fail)
    result_value = locate_stress_peak(run_dir)
    assert result_value["status"] == "unavailable"
    assert result_value["reason"].startswith("peak_locate_error: ValueError")


# ---------------------------------------------------------------------------
# P2-14: relative radius tolerance and finite checks
# ---------------------------------------------------------------------------


def test_matching_radius_faces_uses_relative_tolerance_and_finite_checks() -> None:
    from cae_auto.post import peak as peak_module

    inventory = {
        "bodies": [
            {
                "index": 0,
                "faces": [
                    {"id": 1, "surface_type": "GeoSurfaceCylinder", "radius_raw": 1.7},
                    {"id": 2, "surface_type": "GeoSurfaceCylinder", "radius_raw": 1.700005},
                    {"id": 3, "surface_type": "GeoSurfaceCylinder", "radius_raw": 1.70005},
                    {"id": 4, "surface_type": "GeoSurfaceCylinder", "radius_raw": float("nan")},
                ],
            }
        ]
    }
    # 5e-6 relative is inside 1e-5 relative tolerance; 5e-5 is outside.
    assert peak_module._matching_radius_faces(
        inventory, body_index=0, radius_mm=1.7
    ) == [1, 2]
    assert peak_module._matching_radius_faces(
        inventory, body_index=0, radius_mm=float("nan")
    ) == []
    assert peak_module._matching_radius_faces(
        inventory, body_index=0, radius_mm=float("inf")
    ) == []
    with pytest.raises(ValueError, match="coord_scale_mm"):
        peak_module._matching_radius_faces(
            inventory, body_index=0, radius_mm=1.7, coord_scale_mm=float("nan")
        )
    with pytest.raises(ValueError, match="tol_mm"):
        peak_module._matching_radius_faces(
            inventory, body_index=0, radius_mm=1.7, tol_mm=float("inf")
        )
    location = peak_module._locate_face(
        [float("nan"), 0.0, 0.0], inventory, tol_mm=1e-3
    )
    assert location == {"located": False, "reason": "peak_coord_nonfinite"}
    with pytest.raises(ValueError, match="tol_mm"):
        peak_module._locate_face([1.7, 0.0, 0.0], inventory, tol_mm=float("nan"))


# ---------------------------------------------------------------------------
# P2-15: dynamic tier note
# ---------------------------------------------------------------------------


def test_suggest_refinements_note_is_dynamic_for_other_radius() -> None:
    from cae_auto.post import peak as peak_module

    inventory = {
        "bodies": [
            {
                "index": 0,
                "faces": [
                    {"id": 1, "surface_type": "GeoSurfaceCylinder", "radius_raw": 3.0}
                ],
            }
        ]
    }
    result = peak_module._suggest_refinements(
        {"located": True, "face_id": 1, "body_index": 0, "radius_mm": 3.0},
        inventory,
    )
    tier = result["tier_suggestion"]
    assert tier["tier_sizes_mm"] == pytest.approx([1.57, 1.06, 0.74])
    assert "R=3 mm" in tier["note"]
    assert "1.57" in tier["note"]
    assert "0.89" not in tier["note"]
    assert "R=1.7" not in tier["note"]


# ---------------------------------------------------------------------------
# P2-16: package exports and lazy imports
# ---------------------------------------------------------------------------


def test_post_package_exports_locate_top_peak_nodes_and_lazy_helpers() -> None:
    import cae_auto.post as post_pkg
    from cae_auto.post import peak as peak_pkg
    from cae_auto.post import viz_export as viz_pkg

    assert post_pkg.locate_top_peak_nodes is rst_reader.locate_top_peak_nodes
    assert "locate_top_peak_nodes" in post_pkg.__all__
    assert "locate_stress_peak" in post_pkg.__all__
    assert "export_run_viz" in post_pkg.__all__
    assert post_pkg.locate_stress_peak is peak_pkg.locate_stress_peak
    assert post_pkg.export_run_viz is viz_pkg.export_run_viz
    assert post_pkg.VizExportError is viz_pkg.VizExportError
    with pytest.raises(AttributeError):
        getattr(post_pkg, "not_a_real_export")


def test_post_package_import_is_lazy_for_peak_yaml_and_viz() -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
    code = (
        "import sys; import cae_auto.post as post; "
        "assert 'yaml' not in sys.modules, 'yaml imported eagerly'; "
        "assert 'cae_auto.post.peak' not in sys.modules, 'peak imported eagerly'; "
        "assert 'cae_auto.post.viz_export' not in sys.modules; "
        "assert hasattr(post, 'locate_top_peak_nodes'); "
        "assert callable(post.locate_stress_peak); "
        "assert callable(post.export_run_viz)"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
