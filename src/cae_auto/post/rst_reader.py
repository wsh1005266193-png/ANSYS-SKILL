"""Offline, read-only post-processing of ANSYS binary ``.rst`` result files.

This module never starts ANSYS, MAPDL, Workbench or a licence server.  It reads
the bytes of a ``.rst`` file directly with the third-party
``ansys-mapdl-reader`` package (verified against 0.56.0 and ANSYS 2025 R2
v252 result files).  The helper only calls read paths and never modifies the
RST bytes (SHA-256, mtime and size are unchanged across real reads).

Read-only-file caveat
---------------------
``ansys-mapdl-reader`` 0.56.0 opens the RST through a Cython file layer that
requires write permission even though no bytes are changed by the calls used
here.  Observed on a write-protected copy: header parse errors (e.g.
``struct.error`` / empty ``max()``) and in one direct run an access violation
(exit code 0xC0000005).  :func:`_validated_rst_path` therefore checks
writability *before* opening and raises :class:`RstReadError` with a clear
message for read-only files; copy such a file to a writable location and read
the copy.  The source RST is never written by this module.

Conventions and limitations
---------------------------
* No unit conversion is performed.  Values are in the RST's consistent solver
  units.  The benchmark runs checked here use SI (m, Pa, kg/m3, ...), so
  displacement magnitudes are in m and stresses are in Pa for those files.
* ``nodal`` stress means: the six element-nodal stress components are averaged
  across the elements sharing a node, and von Mises is computed *after* that
  averaging.  For higher-order SOLID186 meshes ANSYS writes stresses only at
  corner nodes; mid-side nodes are reported as NaN/skipped.
* ``element`` stress means: von Mises is computed for every element stress-node
  record *before* any cross-element averaging (ANSYS PRESOL-style element
  values).  All-NaN records (for example SURF154 surface elements without
  stresses) are skipped and counted.
* Displacement magnitude uses only translational DOFs (UX, UY, UZ); rotational
  DOFs, if present, never enter the magnitude.  A temperature-only RST (NSL
  holding TEMP) is rejected with :class:`RstFieldError` rather than being
  misreported as displacement.
* Modal/random-vibration RST files can be listed, and nodal solution arrays can
  be read as raw numbers, but their time/frequency column and PSD or mode-shape
  scaling are analysis-specific; this module does not reinterpret them.

Loading strategy (avoid loading large arrays when not needed)
-------------------------------------------------------------
* :func:`list_result_sets` opens with ``read_mesh=False, parse_vtk=False``.
* :func:`read_model_metadata` uses ``parse_vtk=False`` and can skip the mesh
  entirely with ``include_mesh=False``.
* :func:`extract_nodal_displacement_max` and
  :func:`extract_equivalent_stress_extrema` with ``field="element"`` use
  ``read_mesh=True, parse_vtk=False``.
* Nodal stress averaging in ``ansys-mapdl-reader`` needs the VTK cell grid, so
  ``field="nodal"`` and :func:`summarize_rst` with ``stress_field="nodal"`` use
  ``parse_vtk=True``.
"""

from __future__ import annotations

import math
import os
import stat as stat_module
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np


STRESS_COMPONENT_LABELS: tuple[str, ...] = ("SX", "SY", "SZ", "SXY", "SYZ", "SXZ")
TRANSLATIONAL_DOFS: tuple[str, ...] = ("UX", "UY", "UZ")
STRESS_FIELDS: tuple[str, ...] = ("nodal", "element")
TESTED_READER_VERSION = "0.56.0"


class RstReadError(RuntimeError):
    """The RST file could not be opened or read offline."""


class RstFormatError(RstReadError):
    """The RST header/data layout is not what this wrapper expects."""


class RstFieldError(RstReadError):
    """A requested result field is absent or cannot be interpreted safely."""


# ---------------------------------------------------------------------------
# Pure numerical core (no file I/O, unit-testable with plain arrays)
# ---------------------------------------------------------------------------


def equivalent_stress(components: Sequence[Sequence[float]] | np.ndarray) -> np.ndarray:
    """Return von Mises equivalent stress from six stress components.

    ``components`` must have shape ``(..., 6)`` ordered as
    ``(SX, SY, SZ, SXY, SYZ, SXZ)``.  The result has shape ``components.shape[:-1]``.
    NaN/Inf inputs propagate; the input array is never modified.
    """
    arr = np.asarray(components, dtype=np.float64)
    if arr.ndim < 1 or arr.shape[-1] != 6:
        raise ValueError(
            f"stress components must have shape (..., 6) ordered {STRESS_COMPONENT_LABELS}; "
            f"got shape {arr.shape}"
        )
    if arr.size == 0:
        return np.empty(arr.shape[:-1], dtype=np.float64)
    sx, sy, sz, sxy, syz, sxz = (arr[..., i] for i in range(6))
    radicand = 0.5 * (
        (sx - sy) ** 2
        + (sy - sz) ** 2
        + (sz - sx) ** 2
        + 6.0 * (sxy**2 + syz**2 + sxz**2)
    )
    # The exact expression is non-negative; guard tiny negative round-off only.
    return np.sqrt(np.maximum(radicand, 0.0))


def _sequence_items(
    value: Any, *, name: str, error_type: type[Exception], hint: str
) -> list[Any]:
    """Return ``value`` as a list, rejecting strings/bytes and non-iterables.

    NumPy arrays are accepted as array-like even though they are not registered
    with ``collections.abc.Sequence``; 0-d arrays fail with the same error type
    as other non-iterable inputs.
    """
    if isinstance(value, (str, bytes)):
        raise error_type(f"{name} must be a sequence of {hint}; got {value!r}")
    try:
        return list(value)
    except TypeError as exc:
        raise error_type(f"{name} must be a sequence of {hint}; got {value!r}") from exc


def _normalize_dofs(dofs: Sequence[str] | np.ndarray) -> list[str]:
    items = _sequence_items(
        dofs,
        name="dofs",
        error_type=TypeError,
        hint="DOF labels such as ['UX','UY','UZ']",
    )
    labels: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"each DOF label must be a non-empty string; got {item!r}")
        labels.append(item.strip().upper())
    if not labels:
        raise ValueError("dofs must contain at least one DOF label")
    if len(set(labels)) != len(labels):
        raise ValueError(f"duplicate DOF labels are not allowed: {labels}")
    return labels


def displacement_magnitude(
    vectors: Sequence[Sequence[float]] | np.ndarray,
    dofs: Sequence[str] | np.ndarray,
) -> np.ndarray:
    """Return per-row translational displacement magnitude.

    ``vectors`` has shape ``(n_samples, n_dof)`` and ``dofs`` labels its columns.
    Only columns labelled UX/UY/UZ participate, so rotational DOFs are ignored.
    Raises :class:`RstFieldError` if no translational DOF is present (for
    example a thermal NSL field labelled TEMP).  NaN rows propagate as NaN.
    """
    arr = np.asarray(vectors, dtype=np.float64)
    labels = _normalize_dofs(dofs)
    if arr.ndim != 2:
        raise ValueError(f"nodal vectors must be 2-D (n_samples, n_dof); got shape {arr.shape}")
    if arr.shape[1] != len(labels):
        raise ValueError(
            f"DOF count mismatch: vectors have {arr.shape[1]} columns but dofs={labels}"
        )
    trans_indices = [i for i, label in enumerate(labels) if label in TRANSLATIONAL_DOFS]
    if not trans_indices:
        raise RstFieldError(
            f"cannot compute translational displacement magnitude: dofs={labels} contain none of "
            f"{TRANSLATIONAL_DOFS}"
        )
    selected = arr[:, trans_indices]
    if selected.shape[1] == 1:
        return np.abs(selected[:, 0])
    return np.sqrt(np.sum(selected * selected, axis=1))


def _node_ids(nnum: np.ndarray) -> np.ndarray:
    nodes = np.asarray(nnum)
    if nodes.ndim != 1:
        raise ValueError(f"node id array must be 1-D; got shape {nodes.shape}")
    if nodes.size and not np.issubdtype(nodes.dtype, np.integer):
        raise ValueError(f"node id array must have an integer dtype; got {nodes.dtype}")
    return nodes


def _pick_extrema(values: np.ndarray, valid: np.ndarray) -> tuple[int, int]:
    """Indices of first maximum and first minimum among ``valid`` entries."""
    masked_max = np.where(valid, values, -np.inf)
    masked_min = np.where(valid, values, np.inf)
    return int(np.argmax(masked_max)), int(np.argmin(masked_min))


def summarize_displacement(
    nnum: Sequence[int] | np.ndarray,
    vectors: Sequence[Sequence[float]] | np.ndarray,
    dofs: Sequence[str] | np.ndarray,
) -> dict[str, Any]:
    """Summarize nodal displacement extrema from reader arrays.

    Rows with any non-finite translational component are skipped and counted.
    Raises :class:`RstFieldError` if no finite displacement row remains.
    """
    arr = np.asarray(vectors, dtype=np.float64)
    nodes = _node_ids(nnum)
    labels = _normalize_dofs(dofs)
    if arr.ndim != 2 or arr.shape[0] != nodes.shape[0]:
        raise ValueError(
            f"array mismatch: nnum has shape {nodes.shape} but vectors have shape {arr.shape}"
        )
    if arr.shape[1] != len(labels):
        raise ValueError(
            f"DOF count mismatch: vectors have {arr.shape[1]} columns but dofs={labels}"
        )
    mag = displacement_magnitude(arr, labels)
    valid = np.isfinite(mag)
    valid_count = int(valid.sum())
    if valid_count == 0:
        raise RstFieldError("no finite nodal displacement values in result set")
    imax, imin = _pick_extrema(mag, valid)
    trans_indices = [i for i, label in enumerate(labels) if label in TRANSLATIONAL_DOFS]
    return {
        "field": "nodal_displacement",
        "definition": "sqrt(sum(u_i^2)) over translational DOFs (UX, UY, UZ); non-finite rows skipped",
        "dofs": labels,
        "translational_dofs": [labels[i] for i in trans_indices],
        "max_magnitude": float(mag[imax]),
        "max_node_id": int(nodes[imax]),
        "max_translation_vector": [float(v) for v in arr[imax, trans_indices]],
        "min_magnitude": float(mag[imin]),
        "min_node_id": int(nodes[imin]),
        "valid_nodes": valid_count,
        "skipped_nonfinite_nodes": int(nodes.size - valid_count),
        "total_nodes": int(nodes.size),
    }


def _extended_component_order(component_order: Sequence[str] | np.ndarray | None) -> list[str]:
    """Validate a caller-supplied stress component order (canonical default).

    ``component_order`` labels the stress columns.  It must name each of
    :data:`STRESS_COMPONENT_LABELS` exactly once (any permutation); the
    default ``None`` keeps the canonical reader order.
    """
    if component_order is None:
        return list(STRESS_COMPONENT_LABELS)
    raw_items = _sequence_items(
        component_order,
        name="component_order",
        error_type=ValueError,
        hint=f"stress labels such as {list(STRESS_COMPONENT_LABELS)}",
    )
    labels: list[str] = []
    for item in raw_items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"component_order labels must be non-empty strings; got {item!r}")
        label = item.strip().upper()
        if label not in STRESS_COMPONENT_LABELS:
            raise ValueError(
                f"component_order contains unknown stress component {item!r}; "
                f"allowed labels are {STRESS_COMPONENT_LABELS}"
            )
        if label in labels:
            raise ValueError(f"component_order contains duplicate stress component {label!r}")
        labels.append(label)
    missing = [label for label in STRESS_COMPONENT_LABELS if label not in labels]
    if missing:
        raise RstFieldError(
            f"component_order is missing required stress components {missing}; got {labels}"
        )
    return labels


def _canonical_stress_columns(values: np.ndarray, order: Sequence[str]) -> np.ndarray:
    """Return columns ordered as ``(SX, SY, SZ, SXY, SYZ, SXZ)``.

    ``values`` has at least six columns labelled by ``order``; any extra
    columns beyond the six named stress components are ignored.
    """
    positions = [order.index(label) for label in STRESS_COMPONENT_LABELS]
    if positions == list(range(len(STRESS_COMPONENT_LABELS))):
        return values[:, :6]
    return values[:, positions]


def summarize_nodal_stress(
    nnum: Sequence[int] | np.ndarray,
    components: Sequence[Sequence[float]] | np.ndarray,
    component_order: Sequence[str] | np.ndarray | None = None,
) -> dict[str, Any]:
    """Summarize nodal-averaged equivalent stress extrema from reader arrays.

    ``components`` is the six-component array returned by
    ``Result.nodal_stress`` (already averaged across elements at each node).
    ``component_order`` labels those six columns; it must name each of
    ``SX, SY, SZ, SXY, SYZ, SXZ`` exactly once in the array's actual order.
    ``None`` keeps the canonical reader order.  Columns are reordered to the
    canonical order before evaluating von Mises.
    Rows containing any non-finite component (e.g. mid-side nodes without ENS
    output) are skipped and counted.
    """
    comps = np.asarray(components, dtype=np.float64)
    nodes = _node_ids(nnum)
    order = _extended_component_order(component_order)
    if comps.ndim != 2 or comps.shape[1] != 6:
        raise ValueError(
            f"nodal stress components must have shape (n_nodes, 6) ordered {order}; got {comps.shape}"
        )
    if comps.shape[0] != nodes.shape[0]:
        raise ValueError(
            f"array mismatch: nnum has shape {nodes.shape} but stress components have shape {comps.shape}"
        )
    canonical = _canonical_stress_columns(comps, order)
    seqv = equivalent_stress(canonical)
    valid = np.all(np.isfinite(canonical), axis=1) & np.isfinite(seqv)
    valid_count = int(valid.sum())
    if valid_count == 0:
        raise RstFieldError("no finite nodal stress values in result set")
    imax, imin = _pick_extrema(seqv, valid)
    return {
        "field": "nodal",
        "averaging": (
            "six element-nodal stress components averaged across elements at shared nodes; "
            "von Mises computed from the averaged components"
        ),
        "component_order": order,
        "max_equivalent_stress": float(seqv[imax]),
        "max_location": {"node_id": int(nodes[imax])},
        "min_equivalent_stress": float(seqv[imin]),
        "min_location": {"node_id": int(nodes[imin])},
        "valid_samples": valid_count,
        "skipped_nonfinite_samples": int(comps.shape[0] - valid_count),
        "total_samples": int(comps.shape[0]),
    }


def _validate_element_stress_inputs(
    elem_ids: Sequence[int] | np.ndarray,
    stress_blocks: Iterable[Sequence[Sequence[float]] | None],
    node_blocks: Iterable[Sequence[int] | np.ndarray],
    component_order: Sequence[str] | np.ndarray | None,
) -> tuple[np.ndarray, list[Any], list[Any], list[str]]:
    eids = np.asarray(elem_ids)
    if eids.ndim != 1:
        raise ValueError(f"elem_ids must be 1-D; got shape {eids.shape}")
    if eids.size and not np.issubdtype(eids.dtype, np.integer):
        raise ValueError(f"elem_ids must have an integer dtype; got {eids.dtype}")
    blocks = list(stress_blocks)
    node_lists = list(node_blocks)
    if len(blocks) != eids.shape[0] or len(node_lists) != eids.shape[0]:
        raise ValueError(
            "length mismatch: "
            f"elem_ids={eids.shape[0]}, stress_blocks={len(blocks)}, node_blocks={len(node_lists)}"
        )
    order = _extended_component_order(component_order)
    return eids, blocks, node_lists, order


def _iter_element_stress_records(
    eids: np.ndarray,
    blocks: list[Any],
    node_lists: list[Any],
    order: Sequence[str],
) -> Iterable[tuple[int, np.ndarray, np.ndarray | None, np.ndarray | None, int, bool]]:
    """Yield prepared element stress records shared by summary and top-N paths.

    Each record is ``(element_id, node_ids, seqv, valid_mask, skipped_count,
    skipped_is_estimate)``.  ``None`` stress blocks (e.g. SURF154 without
    stress records) yield ``seqv=None`` and an estimated skipped count
    ``max(n_node_ids, 1)``.
    """
    for block_index in range(eids.shape[0]):
        eid = int(eids[block_index])
        nodes = np.asarray(node_lists[block_index]).ravel()
        block = blocks[block_index]
        if block is None:
            yield eid, nodes, None, None, max(int(nodes.size), 1), True
            continue
        arr = np.asarray(block, dtype=np.float64)
        if arr.ndim != 2 or arr.shape[1] < 6:
            raise RstFieldError(
                f"element {eid} stress block has shape {arr.shape}; expected (n_stress_nodes, >=6)"
            )
        comps = _canonical_stress_columns(arr, order)
        seqv = equivalent_stress(comps)
        good = np.all(np.isfinite(comps), axis=1) & np.isfinite(seqv)
        skipped = int(comps.shape[0] - int(good.sum()))
        yield eid, nodes, seqv, good, skipped, False


def summarize_element_stress(
    elem_ids: Sequence[int] | np.ndarray,
    stress_blocks: Iterable[Sequence[Sequence[float]] | None],
    node_blocks: Iterable[Sequence[int] | np.ndarray],
    component_order: Sequence[str] | np.ndarray | None = None,
) -> dict[str, Any]:
    """Summarize unaveraged element stress-node equivalent stress extrema.

    Inputs are the three sequences returned by ``Result.element_stress``:
    ``(elem_ids, stress_blocks, node_blocks)``.  Each block has shape
    ``(n_stress_nodes, n_components)`` with at least six columns labelled by
    ``component_order`` (any permutation of the six canonical stress
    components; ``None`` means the canonical order).  Columns are reordered
    to canonical order before evaluating von Mises.  Rows with non-finite
    components (for example SURF154 blocks that are entirely NaN) are
    skipped.  The stress-node index is
    the row within the element block; ``node_id`` is ``None`` only for blocks
    with more stress rows than listed nodes (e.g. layered shell top/bottom
    output).

    ``skipped_nonfinite_samples_estimated`` is ``True`` when any block was
    ``None``: the reader provides no stress-row count for those records, so
    each contributes ``max(n_node_ids, 1)`` to ``skipped_nonfinite_samples``
    and ``total_samples`` is therefore an estimate as well.
    """
    eids, blocks, node_lists, order = _validate_element_stress_inputs(
        elem_ids, stress_blocks, node_blocks, component_order
    )

    valid_samples = 0
    skipped_samples = 0
    skipped_estimated = False
    elements_with_valid_stress = 0
    max_entry: dict[str, Any] | None = None
    min_entry: dict[str, Any] | None = None

    for eid, nodes, seqv, good, skipped_count, block_estimated in _iter_element_stress_records(
        eids, blocks, node_lists, order
    ):
        skipped_samples += skipped_count
        if block_estimated:
            skipped_estimated = True
        if seqv is None or good is None:
            continue
        good_count = int(good.sum())
        valid_samples += good_count
        if good_count == 0:
            continue
        elements_with_valid_stress += 1
        jmax, jmin = _pick_extrema(seqv, good)

        def _entry(local_index: int) -> dict[str, Any]:
            node_id = int(nodes[local_index]) if local_index < nodes.size else None
            return {
                "value": float(seqv[local_index]),
                "element_id": eid,
                "node_id": node_id,
                "stress_node_index": int(local_index),
            }

        candidate_max = _entry(jmax)
        if max_entry is None or candidate_max["value"] > max_entry["value"]:
            max_entry = candidate_max
        candidate_min = _entry(jmin)
        if min_entry is None or candidate_min["value"] < min_entry["value"]:
            min_entry = candidate_min

    if valid_samples == 0 or max_entry is None or min_entry is None:
        raise RstFieldError("no finite element stress values in result set")

    def _location(entry: dict[str, Any]) -> dict[str, Any]:
        return {
            "element_id": entry["element_id"],
            "node_id": entry["node_id"],
            "stress_node_index": entry["stress_node_index"],
        }

    return {
        "field": "element",
        "averaging": (
            "unaveraged element-nodal stresses (one record per element stress node); "
            "von Mises computed per element-node row before any cross-element averaging"
        ),
        "component_order": order,
        "max_equivalent_stress": max_entry["value"],
        "max_location": _location(max_entry),
        "min_equivalent_stress": min_entry["value"],
        "min_location": _location(min_entry),
        "valid_samples": valid_samples,
        "skipped_nonfinite_samples": skipped_samples,
        "skipped_nonfinite_samples_estimated": skipped_estimated,
        "total_samples": valid_samples + skipped_samples,
        "elements_total": int(eids.shape[0]),
        "elements_with_valid_stress": elements_with_valid_stress,
    }


# ---------------------------------------------------------------------------
# Reader / file wrappers
# ---------------------------------------------------------------------------


def _validated_rst_path(path: str | os.PathLike[str]) -> Path:
    if isinstance(path, bool) or not isinstance(path, (str, os.PathLike)):
        raise TypeError(f"path must be a str or os.PathLike; got {type(path).__name__}")
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"RST file does not exist: {p}")
    if not p.is_file():
        raise ValueError(f"RST path is not a regular file: {p}")
    if p.suffix.lower() != ".rst":
        raise ValueError(f"expected a .rst result file; got {p}")
    stat = p.stat()
    if stat.st_size <= 0:
        raise ValueError(f"RST file is empty: {p}")
    if (stat.st_mode & stat_module.S_IWRITE) == 0 or not os.access(p, os.W_OK):
        # ansys-mapdl-reader 0.56.0 opens the file in a writable mode (its Cython
        # AnsysFile layer) and can raise misleading header errors or access-violate
        # on a read-only file.  This pre-check keeps the third-party reader away
        # from such files; the helper itself never writes RST bytes.
        raise RstReadError(
            f"RST file is read-only / not writable: {p}. ansys-mapdl-reader "
            f"{TESTED_READER_VERSION} requires a writable file even for reading and can fail "
            "with misleading header errors or an access violation on read-only files. "
            "This helper never writes the RST; copy the file to a writable location and read the copy."
        )
    return p


def _import_result_class() -> type[Any]:
    try:
        from ansys.mapdl.reader.rst import Result
    except ImportError as exc:  # pragma: no cover - exercised only without the dependency
        raise RstReadError(
            "ansys-mapdl-reader is not installed; install it "
            f"(tested version {TESTED_READER_VERSION}) to read .rst files offline: {exc}"
        ) from exc
    return Result


def _open_result(path: str | os.PathLike[str], *, read_mesh: bool, parse_vtk: bool) -> tuple[Path, Any]:
    p = _validated_rst_path(path)
    result_class = _import_result_class()
    try:
        rst = result_class(str(p), read_mesh=read_mesh, parse_vtk=parse_vtk)
    except Exception as exc:
        raise RstReadError(
            f"failed to read ANSYS RST '{p}' with ansys-mapdl-reader: {type(exc).__name__}: {exc}"
        ) from exc
    # Do not call rst._cfile.close() here: in ansys-mapdl-reader 0.56.0 an explicit
    # close is followed by a second close in C++ teardown, crashing the process at
    # exit with 0xC0000374 (heap corruption).  Letting Result be released normally
    # closes the read-only handle once.
    return p, rst


@contextmanager
def _result_scope(
    path: str | os.PathLike[str], *, read_mesh: bool, parse_vtk: bool
):
    """Open an RST Result and release the reference deterministically.

    The reader is never closed explicitly (see :func:`_open_result` double-close
    constraint); deleting the local binding here drops the last reference before
    returning or propagating an error, instead of relying on GC/frame teardown.
    """
    p, rst = _open_result(path, read_mesh=read_mesh, parse_vtk=parse_vtk)
    try:
        yield p, rst
    finally:
        # Deliberately no rst._cfile.close(): dropping the reference is the only
        # safe teardown for ansys-mapdl-reader 0.56.0.
        del rst


def _reader_version(rst: Any) -> float:
    raw = getattr(rst, "version", None)
    if isinstance(raw, bool):
        raise RstReadError(f"ansys-mapdl-reader version must be numeric; got {raw!r}")
    try:
        version = float(raw)
    except (TypeError, ValueError) as exc:
        raise RstReadError(
            f"ansys-mapdl-reader version is not numeric: {raw!r}"
        ) from exc
    if not math.isfinite(version):
        raise RstReadError(f"ansys-mapdl-reader version is not finite: {raw!r}")
    return version


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="replace").replace("\x00", "").strip()
    return str(value).replace("\x00", "").strip()


def _json_safe(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        # 0-d arrays have no axes to iterate; ``ndarray.tolist()`` returns a
        # Python scalar for them, so route through the scalar branches instead
        # of iterating over it (which raised TypeError).
        if value.ndim == 0:
            return _json_safe(value.item())
        return _json_safe(value.tolist())
    if isinstance(value, np.generic):
        return _json_safe(value.item())
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    return value


def _check_set_index(set_index: int, nsets: int) -> int:
    if isinstance(set_index, bool) or not isinstance(set_index, (int, np.integer)):
        raise TypeError(f"set_index must be an integer (0-based cumulative result index); got {set_index!r}")
    idx = int(set_index)
    if idx < 0 or idx >= nsets:
        raise IndexError(
            f"set_index {idx} out of range: file has {nsets} result set(s); valid range is 0..{nsets - 1}"
        )
    return idx


def _available_results(rst: Any) -> list[str]:
    return [str(code) for code in rst.available_results]


def _time_values(rst: Any, nsets: int) -> np.ndarray:
    times = np.atleast_1d(np.asarray(rst.time_values, dtype=np.float64)).ravel()
    if times.size < nsets:
        raise RstFormatError(
            f"RST time table has {times.size} entries for {nsets} result set(s)"
        )
    return times[:nsets]


def _ls_table(rst: Any, nsets: int) -> np.ndarray:
    try:
        ls_table = np.asarray(rst._resultheader["ls_table"])
    except (AttributeError, KeyError) as exc:
        raise RstFormatError(f"RST header has no usable load-step table: {exc}") from exc
    if ls_table.ndim != 2 or ls_table.shape[0] < nsets or ls_table.shape[1] < 2:
        raise RstFormatError(
            f"unexpected load-step table shape {ls_table.shape} for {nsets} result set(s)"
        )
    return ls_table


def _result_dofs(rst: Any, set_index: int) -> list[str]:
    try:
        raw = rst.result_dof(set_index)
    except Exception as exc:
        raise RstFieldError(
            f"failed to read result DOFs for set {set_index}: {type(exc).__name__}: {exc}"
        ) from exc
    raw_items = [raw] if isinstance(raw, str) else list(raw)
    return _normalize_dofs(raw_items)


def _solution_info_subset(rst: Any, set_index: int) -> dict[str, float]:
    try:
        info = rst.solution_info(set_index)
    except Exception as exc:
        raise RstReadError(
            f"failed to read solution info for set {set_index}: {type(exc).__name__}: {exc}"
        ) from exc
    out: dict[str, float] = {}
    for key in ("timfrq", "cptime", "tref", "tunif", "lfactn"):
        value = info.get(key) if isinstance(info, dict) else None
        if value is None or isinstance(value, (list, tuple, np.ndarray)):
            continue
        out[key] = float(value)
    return out


def _set_info(rst: Any, set_index: int, nsets: int, *, detailed: bool) -> dict[str, Any]:
    times = _time_values(rst, nsets)
    ls_table = _ls_table(rst, nsets)
    info: dict[str, Any] = {
        "set_index": int(set_index),
        "load_step": int(ls_table[set_index, 0]),
        "substep": int(ls_table[set_index, 1]),
        "time_or_frequency": float(times[set_index]),
        "dofs": _result_dofs(rst, set_index),
    }
    if detailed:
        info["solution_info"] = _solution_info_subset(rst, set_index)
    return info


def _metadata_from_result(
    p: Path, rst: Any, *, include_mesh: bool, include_materials: bool
) -> dict[str, Any]:
    stat = p.stat()
    header = rst._resultheader
    metadata: dict[str, Any] = {
        "path": str(p),
        "file_size_bytes": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "reader_package": "ansys-mapdl-reader",
        "reader_version": _reader_version(rst),
        "file_format_version": _text(header.get("verstring")),
        "title": _text(header.get("title")),
        "subtitle": _text(header.get("subtitle")),
        "jobname": _text(header.get("jobname")),
        "product": _text(header.get("product")),
        "system_units": _text(header.get("units")),
        "nsets": int(rst.nsets),
        "header_n_nodes": int(header.get("nnod", 0)),
        "header_n_elements": int(header.get("nelm", 0)),
        "header_num_dof": int(header.get("numdof", 0)),
        "n_sector": int(header.get("nSector", 1)),
        "available_results": _available_results(rst),
        "mesh_included": bool(include_mesh),
        "materials_included": bool(include_materials),
    }
    if include_mesh:
        mesh = rst.mesh
        nodes = np.asarray(mesh.nodes, dtype=np.float64)
        node_ids = np.asarray(mesh.nnum)
        elem_ids = np.asarray(mesh.enum)
        metadata["mesh"] = {
            "n_nodes": int(mesh.n_node),
            "n_elements": int(mesh.n_elem),
            "node_id_min": int(node_ids.min()) if node_ids.size else None,
            "node_id_max": int(node_ids.max()) if node_ids.size else None,
            "element_id_min": int(elem_ids.min()) if elem_ids.size else None,
            "element_id_max": int(elem_ids.max()) if elem_ids.size else None,
            "ansys_element_types": sorted(int(v) for v in np.unique(mesh.etype)),
            "element_type_ids": sorted(int(v) for v in np.unique(mesh.et_id)),
            "material_ids_used": sorted(int(v) for v in np.unique(mesh.material_type)),
            "node_components": sorted(str(k) for k in mesh.node_components.keys()),
            "element_components": sorted(str(k) for k in mesh.element_components.keys()),
            "node_coordinate_min": [float(v) for v in nodes.min(axis=0)] if nodes.size else None,
            "node_coordinate_max": [float(v) for v in nodes.max(axis=0)] if nodes.size else None,
        }
    if include_materials:
        materials = rst.materials
        metadata["materials"] = (
            {str(key): _json_safe(value) for key, value in materials.items()}
            if isinstance(materials, dict)
            else _json_safe(materials)
        )
    return metadata


def _require_available(rst: Any, code: str, label: str) -> None:
    available = _available_results(rst)
    if code not in available:
        raise RstFieldError(
            f"{label} ({code}) is not present in this RST; available results: {available}"
        )


def _displacement_from_result(rst: Any, set_index: int) -> dict[str, Any]:
    _require_available(rst, "NSL", "nodal displacement")
    dofs = _result_dofs(rst, set_index)
    try:
        nnum, vectors = rst.nodal_displacement(set_index)
    except Exception as exc:
        raise RstFieldError(
            f"failed to read nodal displacement for set {set_index}: {type(exc).__name__}: {exc}"
        ) from exc
    return summarize_displacement(nnum, vectors, dofs)


def _stress_from_result(rst: Any, set_index: int, field: str) -> dict[str, Any]:
    _require_available(rst, "ENS", "equivalent stress")
    try:
        if field == "nodal":
            nnum, components = rst.nodal_stress(set_index)
            return summarize_nodal_stress(nnum, components)
        elem_ids, stress_blocks, node_blocks = rst.element_stress(set_index)
        return summarize_element_stress(elem_ids, stress_blocks, node_blocks)
    except RstFieldError:
        raise
    except Exception as exc:
        raise RstFieldError(
            f"failed to read {field} stress for set {set_index}: {type(exc).__name__}: {exc}"
        ) from exc


def _validate_stress_field(field: str) -> str:
    if field not in STRESS_FIELDS:
        raise ValueError(f"field must be one of {STRESS_FIELDS}; got {field!r}")
    return field


def list_result_sets(path: str | os.PathLike[str]) -> dict[str, Any]:
    """List result sets in an RST using only header tables (no mesh/VTK load).

    ``time_or_frequency`` is the RST time/frequency column verbatim: seconds
    for a static analysis, Hz-style frequency values for modal sets (callers
    must interpret per analysis type).  Result sets are 0-based cumulative.

    Per-set DOF read failures are isolated: the affected entry keeps its
    header fields and gets ``dofs=None`` plus an ``error`` string while other
    sets are still listed.  Shared header-table corruption still fails closed
    with :class:`RstFormatError`.
    """
    with _result_scope(path, read_mesh=False, parse_vtk=False) as (p, rst):
        nsets = int(rst.nsets)
        if nsets <= 0:
            raise RstFormatError(f"RST file reports no result sets: {p}")
        times = _time_values(rst, nsets)
        ls_table = _ls_table(rst, nsets)
        sets: list[dict[str, Any]] = []
        for i in range(nsets):
            entry: dict[str, Any] = {
                "set_index": int(i),
                "load_step": int(ls_table[i, 0]),
                "substep": int(ls_table[i, 1]),
                "time_or_frequency": float(times[i]),
            }
            try:
                entry["dofs"] = _result_dofs(rst, i)
            except RstReadError as exc:
                entry["dofs"] = None
                entry["error"] = f"{type(exc).__name__}: {exc}"
            sets.append(entry)
        stat = p.stat()
        return {
            "path": str(p),
            "file_size_bytes": int(stat.st_size),
            "mtime_ns": int(stat.st_mtime_ns),
            "reader_version": _reader_version(rst),
            "file_format_version": _text(rst._resultheader.get("verstring")),
            "title": _text(rst._resultheader.get("title")),
            "subtitle": _text(rst._resultheader.get("subtitle")),
            "system_units": _text(rst._resultheader.get("units")),
            "nsets": nsets,
            "n_nodes_header": int(rst._resultheader.get("nnod", 0)),
            "n_elements_header": int(rst._resultheader.get("nelm", 0)),
            "available_results": _available_results(rst),
            "result_sets": sets,
        }


def read_model_metadata(
    path: str | os.PathLike[str],
    *,
    include_mesh: bool = True,
    include_materials: bool = True,
) -> dict[str, Any]:
    """Read basic model metadata (mesh summary, materials, components).

    With ``include_mesh=False`` the mesh/VTK arrays are never loaded; with
    ``include_mesh=True`` only the compact mesh arrays are loaded
    (``parse_vtk=False``).  Set ``include_materials=False`` to skip the lazy
    material-table parse.
    """
    with _result_scope(path, read_mesh=include_mesh, parse_vtk=False) as (p, rst):
        return _metadata_from_result(
            p, rst, include_mesh=include_mesh, include_materials=include_materials
        )


def extract_nodal_displacement_max(
    path: str | os.PathLike[str], set_index: int = 0
) -> dict[str, Any]:
    """Extract nodal displacement magnitude extrema for one result set.

    Loads mesh arrays but not the VTK grid.  Only UX/UY/UZ enter the
    magnitude; non-finite rows (e.g. nodes absent from the solution) are
    skipped and counted.  Units are the RST's consistent units (m for the
    benchmark runs).  Raises :class:`RstFieldError` for thermal-only NSL.
    """
    with _result_scope(path, read_mesh=True, parse_vtk=False) as (p, rst):
        nsets = int(rst.nsets)
        idx = _check_set_index(set_index, nsets)
        summary = _displacement_from_result(rst, idx)
        out: dict[str, Any] = {
            "path": str(p),
            "reader_version": _reader_version(rst),
            "result_set": _set_info(rst, idx, nsets, detailed=True),
        }
        out.update(summary)
        return out


def extract_equivalent_stress_extrema(
    path: str | os.PathLike[str], set_index: int = 0, *, field: str = "nodal"
) -> dict[str, Any]:
    """Extract equivalent (von Mises) stress extrema for one result set.

    ``field="nodal"`` averages the six stress components across elements at
    shared nodes and requires the VTK grid (``parse_vtk=True``).
    ``field="element"`` evaluates unaveraged element-nodal records and works
    without the VTK grid (``parse_vtk=False``).  Values are in RST units (Pa
    for the SI benchmark runs).  See module docstring for the averaging
    distinction and SOLID186 corner-node limitation.
    """
    _validate_stress_field(field)
    with _result_scope(path, read_mesh=True, parse_vtk=(field == "nodal")) as (p, rst):
        nsets = int(rst.nsets)
        idx = _check_set_index(set_index, nsets)
        summary = _stress_from_result(rst, idx, field)
        out: dict[str, Any] = {
            "path": str(p),
            "reader_version": _reader_version(rst),
            "result_set": _set_info(rst, idx, nsets, detailed=True),
        }
        out.update(summary)
        return out


def summarize_rst(
    path: str | os.PathLike[str],
    set_index: int = 0,
    *,
    stress_field: str = "nodal",
    include_materials: bool = True,
    include_displacement: bool = True,
    include_stress: bool = True,
    read_mesh: bool = True,
) -> dict[str, Any]:
    """One-open summary: metadata + one result set + displacement + stress.

    VTK parsing is enabled only when nodal stress is actually requested
    (``include_stress and stress_field == "nodal"``).  Fields that are included
    must be extractable; missing/unsupported fields raise rather than being
    silently omitted (they are returned as ``None`` only when explicitly
    excluded with ``include_* = False``).

    ``read_mesh=False`` skips mesh/VTK loading (fast header-only path); the
    metadata mesh summary is then omitted (``mesh_included=False``) and any
    requested field that needs mesh data may fail.  Nodal stress averaging
    always requires ``read_mesh=True``.
    """
    _validate_stress_field(stress_field)
    parse_vtk = bool(include_stress and stress_field == "nodal")
    if parse_vtk and not read_mesh:
        raise ValueError(
            "read_mesh=False is incompatible with nodal stress (stress_field='nodal' requires the VTK grid)"
        )
    with _result_scope(path, read_mesh=read_mesh, parse_vtk=parse_vtk) as (p, rst):
        nsets = int(rst.nsets)
        idx = _check_set_index(set_index, nsets)
        metadata = _metadata_from_result(
            p, rst, include_mesh=read_mesh, include_materials=include_materials
        )
        result_set = _set_info(rst, idx, nsets, detailed=True)
        displacement = _displacement_from_result(rst, idx) if include_displacement else None
        stress = _stress_from_result(rst, idx, stress_field) if include_stress else None
        return {
            "path": str(p),
            "set_index": idx,
            "metadata": metadata,
            "result_set": result_set,
            "nodal_displacement": displacement,
            "equivalent_stress": stress,
        }


def _mesh_lookup(rst: Any) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Return (nodes[:, :3], node_ids) from the loaded mesh, or (None, None)."""

    try:
        mesh = rst.mesh
    except Exception:
        return None, None
    try:
        nodes = np.asarray(mesh.nodes, dtype=np.float64)
        node_ids = np.asarray(mesh.nnum)
    except Exception:
        return None, None
    if nodes.ndim != 2 or nodes.shape[1] < 3 or node_ids.ndim != 1:
        return None, None
    if nodes.shape[0] != node_ids.shape[0] or node_ids.size == 0:
        return None, None
    return nodes[:, :3], node_ids


def _coords_for_node(
    nodes: np.ndarray | None, node_ids: np.ndarray | None, node_id: int | None
) -> list[float] | None:
    if nodes is None or node_ids is None or node_id is None:
        return None
    matches = np.flatnonzero(node_ids == node_id)
    if matches.size == 0:
        return None
    row = nodes[int(matches[0])]
    return [float(row[0]), float(row[1]), float(row[2])]


def _element_top_candidates(
    elem_ids: Sequence[int] | np.ndarray,
    stress_blocks: Iterable[Sequence[Sequence[float]] | None],
    node_blocks: Iterable[Sequence[int] | np.ndarray],
    *,
    top_n: int,
    component_order: Sequence[str] | np.ndarray | None = None,
) -> tuple[list[dict[str, Any]], int, int, int, int, bool]:
    eids, blocks, node_lists, order = _validate_element_stress_inputs(
        elem_ids, stress_blocks, node_blocks, component_order
    )
    valid_samples = 0
    skipped_samples = 0
    skipped_estimated = False
    elements_with_valid_stress = 0
    top: list[dict[str, Any]] = []

    def _rank(entry: dict[str, Any]) -> tuple[Any, ...]:
        node_key = entry["node_id"] if entry["node_id"] is not None else -1
        return (
            -entry["value_si"],
            entry["element_id"],
            node_key,
            entry["stress_node_index"],
        )

    for eid, nodes, seqv, good, skipped_count, block_estimated in _iter_element_stress_records(
        eids, blocks, node_lists, order
    ):
        skipped_samples += skipped_count
        if block_estimated:
            skipped_estimated = True
        if seqv is None or good is None:
            continue
        good_count = int(good.sum())
        valid_samples += good_count
        if good_count == 0:
            continue
        elements_with_valid_stress += 1
        good_indices = np.flatnonzero(good)
        if good_count > top_n:
            # Deterministic tie-break matching _rank (element_id is constant
            # inside one block): value desc, node_id asc, stress_node_index asc.
            # Do not rely on an unstable argsort/cut at the top_n boundary.
            def _local_key(index: int) -> tuple[float, int, int]:
                node_id = int(nodes[index]) if index < nodes.size else None
                return (
                    -float(seqv[index]),
                    node_id if node_id is not None else -1,
                    index,
                )

            selected = sorted(good_indices.tolist(), key=_local_key)[:top_n]
        else:
            selected = good_indices
        for local_index in selected:
            j = int(local_index)
            node_id = int(nodes[j]) if j < nodes.size else None
            candidate = {
                "value_si": float(seqv[j]),
                "element_id": eid,
                "node_id": node_id,
                "stress_node_index": j,
            }
            if len(top) < top_n:
                top.append(candidate)
                top.sort(key=_rank)
            elif _rank(candidate) < _rank(top[-1]):
                top[-1] = candidate
                top.sort(key=_rank)
    return (
        top,
        valid_samples,
        skipped_samples,
        int(eids.shape[0]),
        elements_with_valid_stress,
        skipped_estimated,
    )


def locate_top_peak_nodes(
    path: str | os.PathLike[str],
    *,
    kind: str = "nodal",
    set_index: int = 0,
    top_n: int = 5,
    component_order: Sequence[str] | np.ndarray | None = None,
) -> dict[str, Any]:
    """Locate the top-N equivalent-stress peak nodes/records with coordinates.

    ``kind="nodal"`` uses cross-element nodal-averaged stress (requires VTK);
    ``kind="element"`` uses unaveraged element stress-node records.  Values are
    returned in the RST's consistent solver units without conversion.  The
    ``value_si`` key is kept for API compatibility and carries the same raw
    solver-unit number as ``value_raw``; for StandardNMM files the numeric
    stress unit is N/mm^2 and coordinates are mm.  ``component_order`` labels
    the six stress columns per ``summarize_nodal_stress`` /
    ``summarize_element_stress``.  The RST file is opened read-only; this
    function never writes to it.
    """
    if kind not in STRESS_FIELDS:
        raise ValueError(f"kind must be one of {STRESS_FIELDS}; got {kind!r}")
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n <= 0:
        raise ValueError(f"top_n must be a positive integer; got {top_n!r}")
    order = _extended_component_order(component_order)
    with _result_scope(path, read_mesh=True, parse_vtk=(kind == "nodal")) as (p, rst):
        nsets = int(rst.nsets)
        idx = _check_set_index(set_index, nsets)
        _require_available(rst, "ENS", "equivalent stress")
        nodes, mesh_node_ids = _mesh_lookup(rst)
        peaks: list[dict[str, Any]] = []
        if kind == "nodal":
            try:
                nnum, components = rst.nodal_stress(idx)
            except Exception as exc:
                raise RstFieldError(
                    f"failed to read nodal stress for set {idx}: {type(exc).__name__}: {exc}"
                ) from exc
            node_arr = _node_ids(nnum)
            comps = np.asarray(components, dtype=np.float64)
            if comps.ndim != 2 or comps.shape[1] != 6:
                raise ValueError(
                    f"nodal stress components must have shape (n_nodes, 6); got {comps.shape}"
                )
            if comps.shape[0] != node_arr.shape[0]:
                raise ValueError(
                    f"array mismatch: nnum has shape {node_arr.shape} but stress components have shape {comps.shape}"
                )
            canonical = _canonical_stress_columns(comps, order)
            seqv = equivalent_stress(canonical)
            valid = np.all(np.isfinite(canonical), axis=1) & np.isfinite(seqv)
            valid_count = int(valid.sum())
            if valid_count == 0:
                raise RstFieldError("no finite nodal stress values in result set")
            indices = np.flatnonzero(valid)
            ordered = sorted(
                indices.tolist(),
                key=lambda i: (-float(seqv[i]), int(node_arr[i])),
            )[:top_n]
            for rank, i in enumerate(ordered, start=1):
                node_id = int(node_arr[i])
                value = float(seqv[i])
                peaks.append(
                    {
                        "rank": rank,
                        "value_si": value,
                        "value_raw": value,
                        "node_id": node_id,
                        "element_id": None,
                        "stress_node_index": None,
                        "coord": _coords_for_node(nodes, mesh_node_ids, node_id),
                    }
                )
            valid_samples = valid_count
            skipped_samples = int(comps.shape[0] - valid_count)
            skipped_estimated = False
            total_samples = int(comps.shape[0])
            elements_total = None
            elements_with_valid = None
        else:
            try:
                elem_ids, stress_blocks, node_blocks = rst.element_stress(idx)
            except Exception as exc:
                raise RstFieldError(
                    f"failed to read element stress for set {idx}: {type(exc).__name__}: {exc}"
                ) from exc
            (
                top,
                valid_samples,
                skipped_samples,
                elements_total,
                elements_with_valid,
                skipped_estimated,
            ) = _element_top_candidates(
                elem_ids, stress_blocks, node_blocks, top_n=top_n, component_order=order
            )
            if not top:
                raise RstFieldError("no finite element stress values in result set")
            for rank, entry in enumerate(top, start=1):
                value = entry["value_si"]
                peaks.append(
                    {
                        "rank": rank,
                        "value_si": value,
                        "value_raw": value,
                        "node_id": entry["node_id"],
                        "element_id": entry["element_id"],
                        "stress_node_index": entry["stress_node_index"],
                        "coord": _coords_for_node(nodes, mesh_node_ids, entry["node_id"]),
                    }
                )
            total_samples = valid_samples + skipped_samples

        value_units = "RST consistent solver units (no conversion)"
        coord_units = "RST consistent solver units (no conversion)"
        for peak in peaks:
            peak["value_units"] = value_units
            peak["values_unit"] = value_units
            peak["coord_unit"] = coord_units
            peak["coord_units"] = coord_units

        top_peak = peaks[0] if peaks else None
        return {
            "path": str(p),
            "reader_version": _reader_version(rst),
            "set_index": idx,
            "result_set": _set_info(rst, idx, nsets, detailed=True),
            "kind": kind,
            "top_n": top_n,
            "component_order": order,
            "value_units": value_units,
            "values_unit": value_units,
            "coord_units": coord_units,
            "coord_unit": coord_units,
            "peaks": peaks,
            "max_value_si": top_peak["value_si"] if top_peak else None,
            "max_value_raw": top_peak["value_raw"] if top_peak else None,
            "max_node_id": top_peak["node_id"] if top_peak else None,
            "max_element_id": top_peak["element_id"] if top_peak else None,
            "max_coord": top_peak["coord"] if top_peak else None,
            "valid_samples": valid_samples,
            "skipped_nonfinite_samples": skipped_samples,
            "skipped_nonfinite_samples_estimated": skipped_estimated,
            "total_samples": total_samples,
            "elements_total": elements_total,
            "elements_with_valid_stress": elements_with_valid,
        }
