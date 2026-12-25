"""Unit tests for cae_auto.post.rst_reader (offline RST reader, no solver)."""

from __future__ import annotations

import json
import math
import os
import stat
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pytest

from cae_auto.post import rst_reader
from cae_auto.post.rst_reader import (
    STRESS_COMPONENT_LABELS,
    RstFieldError,
    RstReadError,
    displacement_magnitude,
    equivalent_stress,
    extract_equivalent_stress_extrema,
    extract_nodal_displacement_max,
    list_result_sets,
    locate_top_peak_nodes,
    read_model_metadata,
    summarize_displacement,
    summarize_element_stress,
    summarize_nodal_stress,
    summarize_rst,
)


def _stress(sx: float, sy: float, sz: float, sxy: float = 0.0, syz: float = 0.0, sxz: float = 0.0) -> list[float]:
    return [sx, sy, sz, sxy, syz, sxz]


# ---------------------------------------------------------------------------
# Pure core: equivalent stress
# ---------------------------------------------------------------------------


def test_equivalent_stress_uniaxial_hydrostatic_and_shear() -> None:
    inputs = np.array(
        [
            _stress(100.0, 0.0, 0.0),
            _stress(10.0, 10.0, 10.0),
            _stress(0.0, 0.0, 0.0, 100.0, 0.0, 0.0),
            _stress(-50.0, 0.0, 0.0),
        ]
    )
    out = equivalent_stress(inputs)
    assert out.shape == (4,)
    np.testing.assert_allclose(out, [100.0, 0.0, 100.0 * math.sqrt(3.0), 50.0], rtol=0, atol=1e-12)


def test_equivalent_stress_general_triaxial_and_input_immutability() -> None:
    raw = _stress(100.0, 50.0, 20.0, 10.0, -5.0, 2.0)
    snapshot = list(raw)
    single = float(equivalent_stress(raw))
    expected = math.sqrt(
        0.5 * ((100 - 50) ** 2 + (50 - 20) ** 2 + (20 - 100) ** 2 + 6.0 * (10**2 + (-5) ** 2 + 2**2))
    )
    assert single == pytest.approx(expected, rel=1e-15)
    assert raw == snapshot


def test_equivalent_stress_empty_nan_and_invalid_shape() -> None:
    assert equivalent_stress(np.empty((0, 6))).shape == (0,)
    assert equivalent_stress(np.zeros((0, 2, 6))).shape == (0, 2)
    with_nan = np.array([_stress(float("nan"), 0.0, 0.0), _stress(1.0, 0.0, 0.0)])
    out = equivalent_stress(with_nan)
    assert np.isnan(out[0])
    assert out[1] == pytest.approx(1.0)
    with pytest.raises(ValueError, match=r"\(\.\.\., 6\)"):
        equivalent_stress(np.zeros((3, 5)))
    with pytest.raises(ValueError, match=r"\(\.\.\., 6\)"):
        equivalent_stress(np.float64(1.0))


# ---------------------------------------------------------------------------
# Pure core: displacement magnitude
# ---------------------------------------------------------------------------


def test_displacement_magnitude_3d_and_nan_propagation() -> None:
    vectors = np.array([[3.0, 4.0, 0.0], [0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [np.nan, 0.0, 0.0]])
    out = displacement_magnitude(vectors, ["UX", "UY", "UZ"])
    assert out.shape == (4,)
    assert out[0] == pytest.approx(5.0)
    assert out[1] == 0.0
    assert out[2] == pytest.approx(math.sqrt(3.0))
    assert np.isnan(out[3])


def test_displacement_magnitude_uses_only_translational_dofs() -> None:
    # Rotational DOFs have different units and must not enter the magnitude.
    vectors = np.array([[3.0, 4.0, 0.0, 1e6, -1e6, 1e6]])
    out = displacement_magnitude(vectors, ["ux", "UY", "UZ", "ROTX", "ROTY", "ROTZ"])
    assert out[0] == pytest.approx(5.0)
    # A subset of translational DOFs is also handled.
    assert displacement_magnitude(np.array([[3.0, 4.0]]), ["UX", "UY"])[0] == pytest.approx(5.0)
    assert displacement_magnitude(np.array([[-2.0]]), ["UY"])[0] == pytest.approx(2.0)


def test_displacement_magnitude_rejects_thermal_dofs_and_bad_inputs() -> None:
    with pytest.raises(RstFieldError, match="none of"):
        displacement_magnitude(np.zeros((4, 1)), ["TEMP"])
    with pytest.raises(RstFieldError, match="none of"):
        displacement_magnitude(np.zeros((4, 3)), ["ROTX", "ROTY", "ROTZ"])
    with pytest.raises(ValueError, match="DOF count mismatch"):
        displacement_magnitude(np.zeros((4, 2)), ["UX", "UY", "UZ"])
    with pytest.raises(ValueError, match="duplicate DOF"):
        displacement_magnitude(np.zeros((4, 2)), ["UX", "UX"])
    with pytest.raises(ValueError, match="2-D"):
        displacement_magnitude(np.zeros((4,)), ["UX"])
    with pytest.raises(ValueError, match="non-empty string"):
        displacement_magnitude(np.zeros((4, 1)), [""])
    with pytest.raises(TypeError, match="sequence"):
        displacement_magnitude(np.zeros((4, 1)), "UX")


def test_dof_normalization_accepts_numpy_arrays_and_rejects_bad_arrays() -> None:
    vectors = np.array([[3.0, 4.0, 0.0], [0.0, 0.0, 0.0]])
    dofs = np.array(["ux", "UY", "UZ"])
    out = displacement_magnitude(vectors, dofs)
    np.testing.assert_allclose(out, [5.0, 0.0])
    assert summarize_displacement(
        np.array([10, 20], dtype=np.int32), vectors, np.array(["UX", "UY", "UZ"])
    )["max_node_id"] == 10
    assert rst_reader._normalize_dofs(np.array(["UX", "UY"])) == ["UX", "UY"]
    with pytest.raises(TypeError, match="sequence"):
        rst_reader._normalize_dofs(np.array(1.0))
    with pytest.raises(TypeError, match="sequence"):
        rst_reader._normalize_dofs(np.array("UX"))
    with pytest.raises(ValueError, match="non-empty string"):
        rst_reader._normalize_dofs(np.array([1, 2]))
    with pytest.raises(ValueError, match="component_order"):
        rst_reader._extended_component_order(np.array([1, 2, 3]))
    assert rst_reader._extended_component_order(
        np.array(list(STRESS_COMPONENT_LABELS))
    ) == list(STRESS_COMPONENT_LABELS)


# ---------------------------------------------------------------------------
# Pure core: array summaries
# ---------------------------------------------------------------------------


def test_summarize_displacement_extrema_and_nan_skipping() -> None:
    nnum = np.array([10, 20, 30, 40], dtype=np.int64)
    vectors = np.array(
        [
            [3.0, 4.0, 0.0],
            [0.0, 0.0, 0.0],
            [6.0, 8.0, 0.0],
            [np.nan, 1.0, 0.0],
        ]
    )
    out = summarize_displacement(nnum, vectors, ["UX", "UY", "UZ"])
    assert out["field"] == "nodal_displacement"
    assert out["translational_dofs"] == ["UX", "UY", "UZ"]
    assert out["max_magnitude"] == pytest.approx(10.0)
    assert out["max_node_id"] == 30
    assert out["max_translation_vector"] == pytest.approx([6.0, 8.0, 0.0])
    assert out["min_magnitude"] == 0.0
    assert out["min_node_id"] == 20
    assert out["valid_nodes"] == 3
    assert out["skipped_nonfinite_nodes"] == 1
    assert out["total_nodes"] == 4


def test_summarize_displacement_rejects_all_nonfinite_and_mismatched_shapes() -> None:
    nnum = np.array([1, 2])
    with pytest.raises(RstFieldError, match="no finite nodal displacement"):
        summarize_displacement(nnum, np.full((2, 3), np.nan), ["UX", "UY", "UZ"])
    with pytest.raises(ValueError, match="array mismatch"):
        summarize_displacement(np.array([1, 2, 3]), np.zeros((2, 3)), ["UX", "UY", "UZ"])
    with pytest.raises(ValueError, match="1-D"):
        summarize_displacement(np.array([[1, 2]]), np.zeros((2, 3)), ["UX", "UY", "UZ"])
    with pytest.raises(ValueError, match="integer dtype"):
        summarize_displacement(np.array([1.0, 2.0]), np.zeros((2, 3)), ["UX", "UY", "UZ"])


def test_summarize_nodal_stress_extrema_and_nan_rows() -> None:
    nnum = np.array([100, 200, 300, 400], dtype=np.int32)
    comps = np.array(
        [
            _stress(100.0, 0.0, 0.0),        # eq = 100
            _stress(0.0, 0.0, 0.0),          # eq = 0
            _stress(np.nan, 0.0, 0.0, 0.0, 0.0, 0.0),  # skipped
            _stress(0.0, 0.0, 0.0, 40.0, 0.0, 0.0),    # eq = 40*sqrt(3)
        ]
    )
    out = summarize_nodal_stress(nnum, comps)
    assert out["field"] == "nodal"
    assert out["component_order"] == list(STRESS_COMPONENT_LABELS)
    assert out["max_equivalent_stress"] == pytest.approx(100.0)
    assert out["max_location"] == {"node_id": 100}
    assert out["min_equivalent_stress"] == 0.0
    assert out["min_location"] == {"node_id": 200}
    assert out["valid_samples"] == 3
    assert out["skipped_nonfinite_samples"] == 1
    assert out["total_samples"] == 4


def test_summarize_nodal_stress_rejects_all_nan_and_bad_shapes() -> None:
    with pytest.raises(RstFieldError, match="no finite nodal stress"):
        summarize_nodal_stress(np.array([1, 2]), np.full((2, 6), np.nan))
    with pytest.raises(ValueError, match=r"shape \(n_nodes, 6\)"):
        summarize_nodal_stress(np.array([1, 2]), np.zeros((2, 5)))
    with pytest.raises(ValueError, match="array mismatch"):
        summarize_nodal_stress(np.array([1, 2, 3]), np.zeros((2, 6)))


def test_summarize_element_stress_extrema_skips_nan_blocks() -> None:
    elem_ids = np.array([11, 22, 33], dtype=np.int32)
    blocks = [
        np.array([_stress(100.0, 0.0, 0.0), _stress(0.0, 0.0, 0.0, 10.0, 0.0, 0.0)]),  # 100, 10*sqrt(3)
        np.full((2, 6), np.nan),  # SURF-like record without stress
        np.array([_stress(np.nan, 0.0, 0.0, 0.0, 0.0, 0.0), _stress(-200.0, 0.0, 0.0)]),
    ]
    nodes = [np.array([101, 102]), np.array([201, 202]), np.array([301, 302])]
    out = summarize_element_stress(elem_ids, blocks, nodes)
    assert out["field"] == "element"
    assert out["component_order"] == list(STRESS_COMPONENT_LABELS)
    assert out["max_equivalent_stress"] == pytest.approx(200.0)
    assert out["max_location"] == {"element_id": 33, "node_id": 302, "stress_node_index": 1}
    assert out["min_equivalent_stress"] == pytest.approx(10.0 * math.sqrt(3.0))
    assert out["min_location"] == {"element_id": 11, "node_id": 102, "stress_node_index": 1}
    assert out["valid_samples"] == 3
    assert out["skipped_nonfinite_samples"] == 3
    assert out["skipped_nonfinite_samples_estimated"] is False
    assert out["total_samples"] == 6
    assert out["elements_total"] == 3
    assert out["elements_with_valid_stress"] == 2


def test_summarize_element_stress_none_block_and_shell_extra_rows() -> None:
    elem_ids = np.array([5, 6], dtype=np.int32)
    # Element 6 has more stress rows (e.g. top/bottom shell layers) than node ids.
    blocks = [None, np.array([_stress(10.0, 0.0, 0.0), _stress(20.0, 0.0, 0.0), _stress(30.0, 0.0, 0.0)])]
    nodes = [np.array([50, 51, 52]), np.array([60, 61])]
    out = summarize_element_stress(elem_ids, blocks, nodes)
    assert out["max_equivalent_stress"] == pytest.approx(30.0)
    assert out["max_location"] == {"element_id": 6, "node_id": None, "stress_node_index": 2}
    assert out["min_equivalent_stress"] == pytest.approx(10.0)
    assert out["min_location"] == {"element_id": 6, "node_id": 60, "stress_node_index": 0}
    assert out["valid_samples"] == 3
    assert out["skipped_nonfinite_samples"] == 3
    assert out["skipped_nonfinite_samples_estimated"] is True
    assert out["elements_with_valid_stress"] == 1


def test_summarize_element_stress_tie_breaking_is_deterministic() -> None:
    elem_ids = np.array([7, 8], dtype=np.int32)
    blocks = [np.array([_stress(50.0, 0.0, 0.0)]), np.array([_stress(50.0, 0.0, 0.0)])]
    nodes = [np.array([70]), np.array([80])]
    out = summarize_element_stress(elem_ids, blocks, nodes)
    assert out["max_location"]["element_id"] == 7
    assert out["min_location"]["element_id"] == 7


def test_summarize_element_stress_rejects_bad_inputs() -> None:
    with pytest.raises(RstFieldError, match="no finite element stress"):
        summarize_element_stress(np.array([1]), [np.full((2, 6), np.nan)], [np.array([1, 2])])
    with pytest.raises(RstFieldError, match="unsupported|shape"):
        summarize_element_stress(np.array([1]), [np.zeros((2, 5))], [np.array([1, 2])])
    with pytest.raises(ValueError, match="length mismatch"):
        summarize_element_stress(np.array([1, 2]), [np.zeros((1, 6))], [np.array([1])])
    with pytest.raises(ValueError, match="1-D"):
        summarize_element_stress(np.array([[1]]), [np.zeros((1, 6))], [np.array([1])])
    with pytest.raises(ValueError, match="integer dtype"):
        summarize_element_stress(np.array([1.0]), [np.zeros((1, 6))], [np.array([1])])


# ---------------------------------------------------------------------------
# Wrapper tests with a fake ansys-mapdl-reader Result (no real RST required)
# ---------------------------------------------------------------------------


class _FakeAvailable:
    def __init__(self, codes: tuple[str, ...]) -> None:
        self.codes = tuple(codes)

    def __iter__(self):
        return iter(self.codes)


class _FakeMesh:
    def __init__(self) -> None:
        self.n_node = 3
        self.n_elem = 2
        self.nodes = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 2.0, 0.0]])
        self.nnum = np.array([10, 20, 30], dtype=np.int32)
        self.enum = np.array([100, 200], dtype=np.int32)
        self.etype = np.array([186, 154], dtype=np.int32)
        self.et_id = np.array([1, 2], dtype=np.int32)
        self.material_type = np.array([1, 2], dtype=np.int32)
        self.node_components = {"FIXED": np.array([10], dtype=np.int32)}
        self.element_components = {}


def _fake_result_factory(
    calls: list[dict[str, object]],
    *,
    available: tuple[str, ...] = ("NSL", "ENS"),
    nsets: int = 1,
    dofs: tuple[str, ...] = ("UX", "UY", "UZ"),
    disp_error: Exception | None = None,
    stress_error: Exception | None = None,
    init_error: Exception | None = None,
    version: object = 25.2,
    materials: object | None = None,
    on_delete: Callable[[], None] | None = None,
):
    class FakeResult:
        def __init__(self, filename: str, read_mesh: bool = True, parse_vtk: bool = True, **kwargs: object) -> None:
            calls.append({"filename": filename, "read_mesh": read_mesh, "parse_vtk": parse_vtk})
            if init_error is not None:
                raise init_error
            self.nsets = nsets
            self.version = version
            self.time_values = np.arange(1, nsets + 1, dtype=np.float64)
            self._resultheader = {
                "verstring": "25.2",
                "title": "fake--Static Structural",
                "subtitle": "",
                "jobname": "file0",
                "product": "FULL",
                "units": "User Defined",
                "nnod": 3,
                "nelm": 2,
                "numdof": len(dofs),
                "nSector": 1,
                "ls_table": np.array([[i + 1, i + 1, i + 1] for i in range(nsets)], dtype=np.int32),
            }
            self.available_results = _FakeAvailable(available)
            self._mesh = _FakeMesh() if read_mesh else None
            self._materials = (
                materials
                if materials is not None
                else {1: {"EX": 7.0e10, "NUXY": 0.33, "DENS": 2700.0, "TABLE": np.array([1.0, 2.0])}}
            )

        def __del__(self) -> None:
            if on_delete is not None:
                on_delete()

        @property
        def mesh(self) -> _FakeMesh:
            if self._mesh is None:
                raise ValueError("Pass ``read_mesh=True`` to store the mesh")
            return self._mesh

        @property
        def materials(self) -> dict[int, dict[str, object]]:
            return self._materials

        def result_dof(self, set_index: int) -> list[str]:
            return list(dofs)

        def solution_info(self, set_index: int) -> dict[str, object]:
            return {
                "timfrq": float(set_index + 1),
                "cptime": 1.5,
                "tref": 22.0,
                "tunif": 22.0,
                "lfactn": 1.0,
                "cgcent": [],
            }

        def nodal_displacement(self, set_index: int):
            if disp_error is not None:
                raise disp_error
            if len(dofs) == 3:
                vectors = np.array([[3.0, 4.0, 0.0], [0.0, 0.0, 0.0], [np.nan, 1.0, 0.0]])
            else:
                vectors = np.arange(1.0, 3 * len(dofs) + 1.0).reshape(3, len(dofs))
            return np.array([10, 20, 30], dtype=np.int32), vectors

        def nodal_stress(self, set_index: int):
            if stress_error is not None:
                raise stress_error
            return (
                np.array([10, 20, 30], dtype=np.int32),
                np.array([_stress(100.0, 0.0, 0.0), _stress(0.0, 0.0, 0.0), np.full(6, np.nan)]),
            )

        def element_stress(self, set_index: int):
            if stress_error is not None:
                raise stress_error
            return (
                np.array([100, 200], dtype=np.int32),
                [
                    np.array([_stress(10.0, 0.0, 0.0), _stress(20.0, 0.0, 0.0)]),
                    np.full((2, 6), np.nan),
                ],
                [np.array([10, 20], dtype=np.int32), np.array([20, 30], dtype=np.int32)],
            )

    return FakeResult


@pytest.fixture()
def rst_file(tmp_path: Path) -> Path:
    p = tmp_path / "file.rst"
    p.write_bytes(b"not parsed by the fake reader")
    return p


def _install_fake(monkeypatch: pytest.MonkeyPatch, calls: list[dict[str, object]], **kwargs: object) -> None:
    monkeypatch.setattr(rst_reader, "_import_result_class", lambda: _fake_result_factory(calls, **kwargs))


def test_path_validation_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="does not exist"):
        list_result_sets(tmp_path / "missing.rst")
    with pytest.raises(ValueError, match="not a regular file"):
        list_result_sets(tmp_path)
    wrong = tmp_path / "file.txt"
    wrong.write_bytes(b"x")
    with pytest.raises(ValueError, match=r"expected a \.rst"):
        list_result_sets(wrong)
    empty = tmp_path / "empty.rst"
    empty.write_bytes(b"")
    with pytest.raises(ValueError, match="empty"):
        list_result_sets(empty)
    with pytest.raises(TypeError, match="path must be"):
        list_result_sets(True)  # type: ignore[arg-type]


def test_readonly_file_is_rejected_cleanly_before_reader_import(tmp_path: Path) -> None:
    # ansys-mapdl-reader 0.56.0 requires a writable file even for reading; the
    # wrapper must reject a read-only file before touching the Cython reader.
    p = tmp_path / "readonly.rst"
    p.write_bytes(b"placeholder")
    os.chmod(p, stat.S_IREAD)
    try:
        if os.access(p, os.W_OK):
            pytest.skip("filesystem still reports the file as writable")
        called = {"imported": False}

        def _unexpected_import():
            called["imported"] = True
            raise AssertionError("reader must not be imported for a read-only file")

        old = rst_reader._import_result_class
        rst_reader._import_result_class = _unexpected_import  # type: ignore[assignment]
        try:
            with pytest.raises(RstReadError, match="read-only / not writable") as info:
                list_result_sets(p)
        finally:
            rst_reader._import_result_class = old
        assert called["imported"] is False
        assert "copy the file to a writable location" in str(info.value)
    finally:
        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)


def test_list_result_sets_uses_minimal_load_and_lists_sets(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls, nsets=2)
    out = list_result_sets(rst_file)
    assert calls == [{"filename": str(rst_file), "read_mesh": False, "parse_vtk": False}]
    assert out["nsets"] == 2
    assert out["reader_version"] == 25.2
    assert out["file_format_version"] == "25.2"
    assert out["title"] == "fake--Static Structural"
    assert out["system_units"] == "User Defined"
    assert out["available_results"] == ["NSL", "ENS"]
    assert out["n_nodes_header"] == 3
    assert out["n_elements_header"] == 2
    assert [s["set_index"] for s in out["result_sets"]] == [0, 1]
    assert out["result_sets"][0]["load_step"] == 1
    assert out["result_sets"][1]["substep"] == 2
    assert out["result_sets"][0]["time_or_frequency"] == 1.0
    assert out["result_sets"][1]["time_or_frequency"] == 2.0
    assert out["result_sets"][0]["dofs"] == ["UX", "UY", "UZ"]
    assert "solution_info" not in out["result_sets"][0]
    json.dumps(out)  # must be JSON-serializable


def test_read_model_metadata_includes_mesh_without_vtk_and_can_skip_mesh(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls)
    out = read_model_metadata(rst_file)
    assert calls == [{"filename": str(rst_file), "read_mesh": True, "parse_vtk": False}]
    assert out["mesh_included"] is True
    mesh = out["mesh"]
    assert mesh["n_nodes"] == 3
    assert mesh["n_elements"] == 2
    assert mesh["node_id_min"] == 10
    assert mesh["node_id_max"] == 30
    assert mesh["element_id_min"] == 100
    assert mesh["element_id_max"] == 200
    assert mesh["ansys_element_types"] == [154, 186]
    assert mesh["element_type_ids"] == [1, 2]
    assert mesh["material_ids_used"] == [1, 2]
    assert mesh["node_components"] == ["FIXED"]
    assert mesh["element_components"] == []
    assert mesh["node_coordinate_min"] == pytest.approx([0.0, 0.0, 0.0])
    assert mesh["node_coordinate_max"] == pytest.approx([1.0, 2.0, 0.0])
    assert out["materials"]["1"]["EX"] == 7.0e10
    assert out["materials"]["1"]["TABLE"] == [1.0, 2.0]
    json.dumps(out)

    calls.clear()
    cheap = read_model_metadata(rst_file, include_mesh=False, include_materials=False)
    assert calls == [{"filename": str(rst_file), "read_mesh": False, "parse_vtk": False}]
    assert cheap["mesh_included"] is False
    assert cheap["materials_included"] is False
    assert "mesh" not in cheap
    assert "materials" not in cheap


def test_extract_nodal_displacement_max_uses_no_vtk(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls)
    out = extract_nodal_displacement_max(rst_file)
    assert calls == [{"filename": str(rst_file), "read_mesh": True, "parse_vtk": False}]
    assert out["result_set"]["set_index"] == 0
    assert out["result_set"]["dofs"] == ["UX", "UY", "UZ"]
    assert out["result_set"]["solution_info"]["timfrq"] == 1.0
    assert out["max_magnitude"] == pytest.approx(5.0)
    assert out["max_node_id"] == 10
    assert out["min_magnitude"] == 0.0
    assert out["min_node_id"] == 20
    assert out["valid_nodes"] == 2
    assert out["skipped_nonfinite_nodes"] == 1
    json.dumps(out)


def test_extract_stress_nodal_uses_vtk_and_element_does_not(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls)

    nodal = extract_equivalent_stress_extrema(rst_file, field="nodal")
    assert calls[-1] == {"filename": str(rst_file), "read_mesh": True, "parse_vtk": True}
    assert nodal["field"] == "nodal"
    assert nodal["max_equivalent_stress"] == pytest.approx(100.0)
    assert nodal["min_equivalent_stress"] == 0.0
    assert nodal["valid_samples"] == 2
    assert nodal["skipped_nonfinite_samples"] == 1

    element = extract_equivalent_stress_extrema(rst_file, field="element")
    assert calls[-1] == {"filename": str(rst_file), "read_mesh": True, "parse_vtk": False}
    assert element["field"] == "element"
    assert element["max_equivalent_stress"] == pytest.approx(20.0)
    assert element["max_location"] == {"element_id": 100, "node_id": 20, "stress_node_index": 1}
    assert element["min_equivalent_stress"] == pytest.approx(10.0)
    assert element["valid_samples"] == 2
    assert element["skipped_nonfinite_samples"] == 2
    json.dumps(nodal)
    json.dumps(element)

    with pytest.raises(ValueError, match="field must be one of"):
        extract_equivalent_stress_extrema(rst_file, field="gauss")
    assert len(calls) == 2  # invalid field rejected before opening


def test_set_index_validation(monkeypatch: pytest.MonkeyPatch, rst_file: Path) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls, nsets=2)
    ok = extract_nodal_displacement_max(rst_file, set_index=np.int64(1))
    assert ok["result_set"]["set_index"] == 1
    assert ok["result_set"]["load_step"] == 2
    for bad, exc_type in ((2, IndexError), (-1, IndexError), (True, TypeError), ("0", TypeError), (0.0, TypeError)):
        with pytest.raises(exc_type):
            extract_nodal_displacement_max(rst_file, set_index=bad)  # type: ignore[arg-type]
        with pytest.raises(exc_type):
            extract_equivalent_stress_extrema(rst_file, set_index=bad, field="element")  # type: ignore[arg-type]
        with pytest.raises(exc_type):
            summarize_rst(rst_file, set_index=bad)  # type: ignore[arg-type]


def test_missing_fields_raise_rst_field_error(monkeypatch: pytest.MonkeyPatch, rst_file: Path) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls, available=("ENS",))
    with pytest.raises(RstFieldError, match="nodal displacement \\(NSL\\) is not present"):
        extract_nodal_displacement_max(rst_file)
    _install_fake(monkeypatch, calls, available=("NSL",))
    with pytest.raises(RstFieldError, match="equivalent stress \\(ENS\\) is not present"):
        extract_equivalent_stress_extrema(rst_file, field="nodal")
    with pytest.raises(RstFieldError, match="equivalent stress \\(ENS\\) is not present"):
        extract_equivalent_stress_extrema(rst_file, field="element")


def test_thermal_nsl_is_rejected_as_displacement(monkeypatch: pytest.MonkeyPatch, rst_file: Path) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls, dofs=("TEMP",))
    with pytest.raises(RstFieldError, match="none of"):
        extract_nodal_displacement_max(rst_file)


def test_reader_exceptions_are_wrapped_with_path_context(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls, init_error=RuntimeError("Unable to read result header"))
    with pytest.raises(RstReadError, match="failed to read ANSYS RST") as info:
        list_result_sets(rst_file)
    assert "Unable to read result header" in str(info.value)
    assert str(rst_file) in str(info.value)

    _install_fake(monkeypatch, calls, disp_error=RuntimeError("missing NSL payload"))
    with pytest.raises(RstFieldError, match="missing NSL payload"):
        extract_nodal_displacement_max(rst_file)

    _install_fake(monkeypatch, calls, stress_error=ValueError("No element solution in result set 1"))
    with pytest.raises(RstFieldError, match="No element solution"):
        extract_equivalent_stress_extrema(rst_file, field="element")


def test_summarize_rst_full_and_excluded_fields(monkeypatch: pytest.MonkeyPatch, rst_file: Path) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls)

    full = summarize_rst(rst_file)
    assert calls[-1] == {"filename": str(rst_file), "read_mesh": True, "parse_vtk": True}
    assert full["set_index"] == 0
    assert full["metadata"]["mesh"]["n_nodes"] == 3
    assert full["metadata"]["materials"]["1"]["DENS"] == 2700.0
    assert full["result_set"]["set_index"] == 0
    assert full["nodal_displacement"]["max_magnitude"] == pytest.approx(5.0)
    assert full["equivalent_stress"]["field"] == "nodal"
    assert full["equivalent_stress"]["max_equivalent_stress"] == pytest.approx(100.0)
    json.dumps(full)

    element = summarize_rst(rst_file, stress_field="element")
    assert calls[-1] == {"filename": str(rst_file), "read_mesh": True, "parse_vtk": False}
    assert element["equivalent_stress"]["field"] == "element"

    excluded = summarize_rst(rst_file, include_displacement=False, include_stress=False)
    assert calls[-1] == {"filename": str(rst_file), "read_mesh": True, "parse_vtk": False}
    assert excluded["nodal_displacement"] is None
    assert excluded["equivalent_stress"] is None


# ---------------------------------------------------------------------------
# P2 robustness fixes
# ---------------------------------------------------------------------------


def test_json_safe_handles_zero_d_ndarray_and_metadata_materials(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    assert rst_reader._json_safe(np.array(1.5)) == 1.5
    assert rst_reader._json_safe(np.array(float("nan"))) == "nan"
    assert rst_reader._json_safe(np.array([[1.0, 2.0]])) == [[1.0, 2.0]]
    calls: list[dict[str, object]] = []
    materials = {1: {"EX": np.array(7.0e10), "TABLE": np.array([[1.0, 2.0]])}}
    _install_fake(monkeypatch, calls, materials=materials)
    out = read_model_metadata(rst_file)
    assert out["materials"]["1"]["EX"] == 7.0e10
    assert out["materials"]["1"]["TABLE"] == [[1.0, 2.0]]
    json.dumps(out)


@pytest.mark.parametrize("bad_version", ["not-a-number", None, float("nan")])
def test_reader_version_parse_failure_is_wrapped_as_rst_read_error(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path, bad_version: object
) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls, version=bad_version)
    with pytest.raises(RstReadError, match="version"):
        list_result_sets(rst_file)
    _install_fake(monkeypatch, calls, version=bad_version)
    with pytest.raises(RstReadError, match="version"):
        read_model_metadata(rst_file)
    _install_fake(monkeypatch, calls, version=bad_version)
    with pytest.raises(RstReadError, match="version"):
        extract_nodal_displacement_max(rst_file)


def test_reader_reference_released_after_successful_calls(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    released: list[str] = []
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls, on_delete=lambda: released.append("released"))
    list_result_sets(rst_file)
    assert released == ["released"]
    released.clear()
    _install_fake(monkeypatch, calls, on_delete=lambda: released.append("released"))
    extract_equivalent_stress_extrema(rst_file, field="element")
    assert released == ["released"]
    released.clear()
    _install_fake(monkeypatch, calls, on_delete=lambda: released.append("released"))
    summarize_rst(rst_file, include_displacement=False, include_stress=False)
    assert released == ["released"]


def test_list_result_sets_isolates_single_set_dof_failure(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    base = _fake_result_factory(calls, nsets=2)

    class PartialDofFailure(base):  # type: ignore[misc, valid-type]
        def result_dof(self, set_index: int) -> list[str]:
            if set_index == 1:
                raise RuntimeError("corrupt set 1 DOF record")
            return ["UX", "UY", "UZ"]

    monkeypatch.setattr(rst_reader, "_import_result_class", lambda: PartialDofFailure)
    out = list_result_sets(rst_file)
    assert out["nsets"] == 2
    assert out["result_sets"][0]["dofs"] == ["UX", "UY", "UZ"]
    assert "error" not in out["result_sets"][0]
    assert out["result_sets"][1]["dofs"] is None
    assert "corrupt set 1 DOF record" in out["result_sets"][1]["error"]
    assert out["result_sets"][1]["set_index"] == 1
    json.dumps(out)


def test_list_result_sets_header_table_error_still_fails(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    base = _fake_result_factory(calls)

    class BadHeader(base):  # type: ignore[misc, valid-type]
        def __init__(
            self, filename: str, read_mesh: bool = True, parse_vtk: bool = True, **kwargs: object
        ) -> None:
            super().__init__(filename, read_mesh=read_mesh, parse_vtk=parse_vtk, **kwargs)
            self._resultheader["ls_table"] = np.zeros((0, 0), dtype=np.int32)

    monkeypatch.setattr(rst_reader, "_import_result_class", lambda: BadHeader)
    with pytest.raises(rst_reader.RstFormatError, match="load-step table"):
        list_result_sets(rst_file)


def test_summarize_rst_read_mesh_false_skips_mesh_and_rejects_nodal_stress(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    _install_fake(monkeypatch, calls)
    out = summarize_rst(
        rst_file, include_displacement=False, include_stress=False, read_mesh=False
    )
    assert calls == [{"filename": str(rst_file), "read_mesh": False, "parse_vtk": False}]
    assert out["metadata"]["mesh_included"] is False
    assert "mesh" not in out["metadata"]
    assert out["nodal_displacement"] is None
    assert out["equivalent_stress"] is None
    assert out["result_set"]["dofs"] == ["UX", "UY", "UZ"]

    calls.clear()
    with pytest.raises(ValueError, match="read_mesh=False"):
        summarize_rst(rst_file, stress_field="nodal", read_mesh=False)
    assert calls == []


def test_locate_top_peak_element_ties_are_deterministic(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    base = _fake_result_factory(calls)

    class TieResult(base):  # type: ignore[misc, valid-type]
        def element_stress(self, set_index: int):
            return (
                np.array([100], dtype=np.int32),
                [np.array([_stress(100.0, 0.0, 0.0) for _ in range(4)])],
                [np.array([90, 10, 50, 20], dtype=np.int32)],
            )

    monkeypatch.setattr(rst_reader, "_import_result_class", lambda: TieResult)
    out = locate_top_peak_nodes(rst_file, kind="element", top_n=2)
    assert [peak["node_id"] for peak in out["peaks"]] == [10, 20]
    assert [peak["value_si"] for peak in out["peaks"]] == pytest.approx([100.0, 100.0])
    assert out["valid_samples"] == 4
    assert out["skipped_nonfinite_samples_estimated"] is False


def test_locate_top_peak_nodes_element_none_block_marks_estimated_skip(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    calls: list[dict[str, object]] = []
    base = _fake_result_factory(calls)

    class NoneBlockResult(base):  # type: ignore[misc, valid-type]
        def element_stress(self, set_index: int):
            return (
                np.array([11, 22], dtype=np.int32),
                [
                    None,
                    np.array([_stress(40.0, 0.0, 0.0), np.full(6, np.nan)]),
                ],
                [
                    np.array([10, 20, 30], dtype=np.int32),
                    np.array([20, 30], dtype=np.int32),
                ],
            )

    monkeypatch.setattr(rst_reader, "_import_result_class", lambda: NoneBlockResult)
    out = locate_top_peak_nodes(rst_file, kind="element", top_n=2)
    assert out["skipped_nonfinite_samples_estimated"] is True
    assert out["skipped_nonfinite_samples"] == 4  # 3 estimated + 1 NaN row
    assert out["valid_samples"] == 1
    assert out["total_samples"] == 5
    assert out["peaks"][0]["node_id"] == 20
    assert out["peaks"][0]["value_si"] == pytest.approx(40.0)


def test_locate_top_peak_nodes_honors_component_order_and_raw_value(
    monkeypatch: pytest.MonkeyPatch, rst_file: Path
) -> None:
    order = ("SXY", "SZ", "SY", "SXZ", "SX", "SYZ")
    canonical_index = {label: i for i, label in enumerate(STRESS_COMPONENT_LABELS)}

    def _permute(rows: np.ndarray) -> np.ndarray:
        arr = np.asarray(rows, dtype=np.float64)
        return arr[:, [canonical_index[label] for label in order]]

    calls: list[dict[str, object]] = []
    base = _fake_result_factory(calls)
    nodal_rows = np.array(
        [_stress(50.0, 0.0, 0.0), _stress(200.0, 0.0, 0.0), np.full(6, np.nan)]
    )
    element_block = np.array([_stress(10.0, 0.0, 0.0), _stress(120.0, 0.0, 0.0)])

    class PermutedResult(base):  # type: ignore[misc, valid-type]
        def nodal_stress(self, set_index: int):
            return (np.array([10, 20, 30], dtype=np.int32), _permute(nodal_rows))

        def element_stress(self, set_index: int):
            return (
                np.array([100, 200], dtype=np.int32),
                [
                    _permute(element_block),
                    _permute(np.full((2, 6), np.nan)),
                ],
                [np.array([10, 20], dtype=np.int32), np.array([20, 30], dtype=np.int32)],
            )

    monkeypatch.setattr(rst_reader, "_import_result_class", lambda: PermutedResult)
    nodal = locate_top_peak_nodes(rst_file, kind="nodal", top_n=2, component_order=order)
    assert nodal["component_order"] == list(order)
    assert nodal["max_value_si"] == pytest.approx(200.0)
    assert nodal["max_node_id"] == 20
    assert nodal["peaks"][0]["value_raw"] == pytest.approx(200.0)
    assert nodal["peaks"][0]["value_units"] == nodal["value_units"]
    assert nodal["peaks"][0]["values_unit"] == nodal["values_unit"]

    element = locate_top_peak_nodes(
        rst_file, kind="element", top_n=2, component_order=order
    )
    assert element["component_order"] == list(order)
    assert element["max_value_si"] == pytest.approx(120.0)
    assert element["max_element_id"] == 100
    assert element["max_node_id"] == 20
    assert element["peaks"][0]["value_raw"] == pytest.approx(120.0)

    with pytest.raises(ValueError, match="unknown"):
        locate_top_peak_nodes(rst_file, kind="nodal", component_order=["SX", "BAD"])


# ---------------------------------------------------------------------------
# Real RST regression tests (skipped automatically off this machine)
# ---------------------------------------------------------------------------

_BENCHMARKS = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks")
_R04_RUN = _BENCHMARKS / "cantilever_static" / "r04"
_R05_RUN = _BENCHMARKS / "cantilever_static" / "r05"
_M1P0_RUN = _BENCHMARKS / "rectangular_cantilever" / "m1p0_r01"


def _rst_in(run_dir: Path) -> Path:
    return run_dir / "proj" / "proj_files" / "dp0" / "SYS" / "MECH" / "file.rst"


@pytest.mark.requires_ansys
@pytest.mark.skipif(not (_rst_in(_R04_RUN).is_file() and (_R04_RUN / "results.json").is_file()), reason="real G2 r04 RST/results.json not present")
def test_real_r04_matches_existing_workbench_readback() -> None:
    pytest.importorskip("ansys.mapdl.reader.rst")
    expected = json.loads((_R04_RUN / "results.json").read_text(encoding="utf-8"))
    exp_defl = float(expected["max_total_deformation"].split()[0])
    exp_max_eqv = float(expected["max_equivalent_stress"].split()[0])
    exp_min_eqv = float(expected["stress_min"].split()[0])

    summary = summarize_rst(_rst_in(_R04_RUN), stress_field="nodal")
    meta = summary["metadata"]
    assert meta["reader_version"] == 25.2
    assert meta["file_format_version"] == "25.2"
    assert meta["title"] == "proj--Static Structural"
    assert meta["system_units"] == "User Defined"
    assert meta["nsets"] == 1
    assert meta["mesh"]["n_nodes"] == 5910
    assert meta["mesh"]["n_elements"] == 885
    assert meta["mesh"]["ansys_element_types"] == [154, 186]
    assert meta["mesh"]["node_id_min"] == 1 and meta["mesh"]["node_id_max"] == 5910
    assert meta["mesh"]["node_coordinate_min"] == pytest.approx([-0.05000000075, -0.009999999776, -1.436527553e-18], rel=1e-9, abs=1e-15)
    assert meta["mesh"]["node_coordinate_max"] == pytest.approx([0.0, 0.0, 0.01250000019], rel=1e-9, abs=1e-15)
    assert meta["materials"]["1"]["EX"] == pytest.approx(200e9, rel=1e-12)
    assert meta["materials"]["1"]["NUXY"] == pytest.approx(0.30, rel=1e-12)
    assert meta["materials"]["1"]["DENS"] == pytest.approx(7850.0, rel=1e-12)
    assert summary["result_set"]["dofs"] == ["UX", "UY", "UZ"]
    assert summary["result_set"]["time_or_frequency"] == 1.0

    disp = summary["nodal_displacement"]
    assert disp["max_node_id"] == 923
    assert disp["max_magnitude"] == pytest.approx(exp_defl, rel=1e-6)
    assert disp["min_magnitude"] == 0.0
    assert disp["skipped_nonfinite_nodes"] == 0

    nodal = summary["equivalent_stress"]
    assert nodal["field"] == "nodal"
    assert nodal["max_equivalent_stress"] == pytest.approx(exp_max_eqv, rel=1e-9)
    assert nodal["max_location"] == {"node_id": 494}
    assert nodal["valid_samples"] == 1728
    assert nodal["skipped_nonfinite_samples"] == 4182
    # Nodal component averaging gives 60935.32 Pa; Mechanical reports a lower
    # minimum (11964.12 Pa) that is not present in the corner-node ENS field.
    assert nodal["min_equivalent_stress"] == pytest.approx(60935.319935404186, rel=1e-9)
    assert nodal["min_location"] == {"node_id": 485}
    assert nodal["min_equivalent_stress"] > exp_min_eqv

    element = extract_equivalent_stress_extrema(_rst_in(_R04_RUN), field="element")
    assert element["field"] == "element"
    assert element["max_equivalent_stress"] == pytest.approx(97009505.24892008, rel=1e-9)
    assert element["max_location"] == {"element_id": 425, "node_id": 529, "stress_node_index": 7}
    assert element["min_equivalent_stress"] == pytest.approx(60935.319935404186, rel=1e-9)
    assert element["min_location"] == {"element_id": 730, "node_id": 485, "stress_node_index": 6}
    assert element["valid_samples"] == 6800
    assert element["skipped_nonfinite_samples"] == 140
    assert element["elements_total"] == 885
    assert element["elements_with_valid_stress"] == 850
    assert element["max_equivalent_stress"] > nodal["max_equivalent_stress"]


@pytest.mark.requires_ansys
@pytest.mark.skipif(not _rst_in(_R05_RUN).is_file(), reason="real G2 r05 RST not present")
def test_real_r05_material_override_is_visible_in_rst_metadata() -> None:
    pytest.importorskip("ansys.mapdl.reader.rst")
    meta = read_model_metadata(_rst_in(_R05_RUN), include_mesh=True)
    mat = meta["materials"]["1"]
    assert mat["EX"] == pytest.approx(70e9, rel=1e-12)
    assert mat["NUXY"] == pytest.approx(0.33, rel=1e-12)
    assert mat["DENS"] == pytest.approx(2700.0, rel=1e-12)
    assert meta["mesh"]["n_nodes"] == 5910
    assert meta["mesh"]["n_elements"] == 885
    disp = extract_nodal_displacement_max(_rst_in(_R05_RUN))
    assert disp["max_node_id"] == 923
    assert disp["max_magnitude"] == pytest.approx(2.5705342133083186e-4, rel=1e-6)
    assert disp["result_set"]["dofs"] == ["UX", "UY", "UZ"]


@pytest.mark.requires_ansys
@pytest.mark.skipif(not (_rst_in(_M1P0_RUN).is_file() and (_M1P0_RUN / "results.json").is_file()), reason="real m1p0 RST/results.json not present")
def test_real_m1p0_fine_mesh_matches_existing_workbench_readback() -> None:
    pytest.importorskip("ansys.mapdl.reader.rst")
    expected = json.loads((_M1P0_RUN / "results.json").read_text(encoding="utf-8"))
    exp_defl = float(expected["max_total_deformation"].split()[0])
    exp_max_eqv = float(expected["max_equivalent_stress"].split()[0])
    exp_min_eqv = float(expected["stress_min"].split()[0])
    summary = summarize_rst(_rst_in(_M1P0_RUN), stress_field="nodal")
    assert summary["metadata"]["mesh"]["n_nodes"] == 65481
    assert summary["metadata"]["mesh"]["n_elements"] == 14544
    disp = summary["nodal_displacement"]
    assert disp["max_magnitude"] == pytest.approx(exp_defl, rel=1e-6)
    assert disp["max_node_id"] == 14664
    nodal = summary["equivalent_stress"]
    assert nodal["max_equivalent_stress"] == pytest.approx(exp_max_eqv, rel=1e-9)
    assert nodal["max_location"] == {"node_id": 14369}
    assert nodal["min_equivalent_stress"] == pytest.approx(exp_min_eqv, rel=1e-9)
    assert nodal["min_location"] == {"node_id": 15284}
    assert nodal["valid_samples"] == 17069
    assert nodal["skipped_nonfinite_samples"] == 48412
