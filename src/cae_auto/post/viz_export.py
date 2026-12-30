"""Offline 3D visualization export for a solved run (v1.3.3).

Reads the run's RST with ``ansys-mapdl-reader`` (no ANSYS launch) and writes a
self-contained ``viz_export.json`` containing the exterior surface triangles,
nodal fields (equivalent stress / displacement magnitude / temperature when
present) and the top equivalent-stress peak nodes.  The standalone UI consumes
this contract artifact with three.js.

The RST is only read; solver-native units (StandardNMM: mm, MPa, mm, °C) are
kept as stored and reported in ``units``.  No SI conversion is applied.

Large-mesh memory (P2-9): the payload arrays (points, triangles, field values)
are still materialized as Python lists in memory; the atomic writer streams
JSON to the temp file to avoid an extra full-size string copy.  Very large
models should use a smaller ``top_n``/field subset or a streaming exporter.
"""

from __future__ import annotations

import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import numpy as np

from .peak import _find_rst, _read_unit_system
from .rst_reader import (
    RstFieldError,
    RstFormatError,
    RstReadError,
    STRESS_COMPONENT_LABELS,
    _available_results,
    _canonical_stress_columns,
    _check_set_index,
    _open_result,
    _result_dofs,
    _text,
    displacement_magnitude,
    equivalent_stress,
)

SCHEMA_VERSION = "1.0"
DEFAULT_OUTPUT_NAME = "viz_export.json"
DEFAULT_MAX_NODES = 500_000
DEFAULT_MAX_TRIANGLES = 1_000_000
# VTK 2-D / shell-like cells (SURF154=quad, triangle, polygon): not part of the
# solid exterior surface and would duplicate solid faces if kept.
_NON_SOLID_VTK_TYPES = (5, 7, 8, 9)


class VizExportError(ValueError):
    """Invalid export request (bad run dir / set index / options)."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_optional_json(path: Path) -> Mapping[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _rst_header_units(rst: Any) -> str:
    if rst is None:
        return ""
    header = getattr(rst, "_resultheader", None)
    if not isinstance(header, Mapping):
        return ""
    return _text(header.get("units"))


def _classify_rst_units(text: str) -> str | None:
    """Classify RST header ``units`` text as StandardNMM / StandardMKS / generic.

    Returns None for an unrecognised non-empty label (conservative conflict).
    """
    raw = text.strip()
    if not raw:
        return "generic"
    lowered = raw.lower()
    compact = re.sub(r"[\s_\-]+", "", lowered)
    if lowered in {"user defined", "user-defined", "userdefined", "user", "unknown", "n/a", "none"}:
        return "generic"
    if compact in {"userdefined", "user", "unknown", "na", "none"}:
        return "generic"
    if "standardnmm" in compact:
        return "StandardNMM"
    if "standardmks" in compact or "standardsi" in compact:
        return "StandardMKS"
    tokens = [token for token in re.split(r"[,;/\s]+", lowered) if token]
    if "mm" in tokens:
        return "StandardNMM"
    if tokens and tokens[0] == "m":
        return "StandardMKS"
    if "mks" in tokens or "si" in tokens:
        return "StandardMKS"
    return None


def _expected_unit_class(system: str) -> str | None:
    key = system.strip().lower()
    if key == "standardnmm":
        return "StandardNMM"
    if key in {"standardmks", "standardsi", "mks", "si"}:
        return "StandardMKS"
    return None


def _unknown_unit_metadata(
    system: str, header_units: str, unit_check: str, note: str
) -> dict[str, str]:
    return {
        "system": "unknown",
        "length": "unknown",
        "stress": "unknown",
        "displacement": "unknown",
        "temperature": "unknown",
        "note": note,
        "unit_system_file": system,
        "rst_header_units": header_units,
        "unit_check": unit_check,
    }


def _unit_metadata(
    run_dir: Path, rst: Any = None, warnings: list[str] | None = None
) -> dict[str, str]:
    if warnings is None:
        warnings = []
    info = _read_unit_system(run_dir, warnings)
    system = info.get("after") or info.get("requested") or "unknown"
    header_units = _rst_header_units(rst)
    expected = _expected_unit_class(system)
    unit_check = "unverified"
    if header_units.strip():
        classified = _classify_rst_units(header_units)
        if classified is None:
            warnings.append(
                f"RST 头 units={header_units!r} 无法识别，无法与 unit_system.txt "
                f"({system!r}) 对账；单位标签降级为 unknown"
            )
            return _unknown_unit_metadata(
                system, header_units, "conflict_unrecognised", "RST header units unrecognised"
            )
        if classified == "generic":
            unit_check = "unverified_generic"
        elif expected is None:
            warnings.append(
                f"unit_system.txt 记录的系统 {system!r} 无法与 RST 头 units={header_units!r} 对账；"
                "单位标签保持 unknown"
            )
            return _unknown_unit_metadata(
                system, header_units, "file_system_unknown", "unit_system.txt system not recognised"
            )
        elif classified != expected:
            warnings.append(
                f"单位不一致: unit_system.txt={system!r} 但 RST 头 units={header_units!r}"
                f"（判别为 {classified}）；单位标签降级为 unknown"
            )
            return _unknown_unit_metadata(
                system, header_units, "conflict", "unit_system.txt conflicts with RST header units"
            )
        else:
            unit_check = "verified"
    elif rst is not None:
        warnings.append("RST 头未提供 units 字段，单位体系未与 unit_system.txt 对账")
        unit_check = "unverified_missing"

    if system == "StandardNMM" and unit_check != "conflict":
        return {
            "system": "StandardNMM",
            "length": "mm",
            "stress": "MPa",
            "displacement": "mm",
            "temperature": "°C",
            "note": "RST solver-native units as stored by ANSYS (no SI conversion)",
            "rst_header_units": header_units,
            "unit_check": unit_check,
        }
    return {
        "system": system,
        "length": "unknown",
        "stress": "unknown",
        "displacement": "unknown",
        "temperature": "unknown",
        "note": "unit system not recorded as StandardNMM; values are raw RST solver units",
        "rst_header_units": header_units,
        "unit_check": unit_check,
    }


def _mesh_arrays(rst: Any) -> tuple[np.ndarray, np.ndarray]:
    try:
        mesh = rst.mesh
        nodes = np.asarray(mesh.nodes, dtype=np.float64)
        node_ids = np.asarray(mesh.nnum, dtype=np.int64)
    except Exception as exc:  # pragma: no cover - defensive
        raise RstFormatError(f"无法读取 RST 网格节点: {type(exc).__name__}: {exc}") from exc
    if nodes.ndim != 2 or nodes.shape[1] < 3 or node_ids.ndim != 1:
        raise RstFormatError(f"RST 节点数组形状异常: nodes={nodes.shape}, nnum={node_ids.shape}")
    if nodes.shape[0] != node_ids.shape[0] or node_ids.size == 0:
        raise RstFormatError("RST 节点数量与节点号数量不一致或为空")
    return nodes[:, :3].copy(), node_ids.copy()


def _celltypes_summary(celltypes: np.ndarray) -> str:
    if celltypes.size == 0:
        return "empty"
    unique, counts = np.unique(celltypes, return_counts=True)
    return ", ".join(f"{int(kind)}x{int(count)}" for kind, count in zip(unique, counts))


def _extract_surface(source: Any) -> Any:
    try:
        return source.extract_surface(algorithm="dataset_surface")
    except TypeError:  # older/newer pyvista signature
        return source.extract_surface()


def _surface_triangles(rst: Any) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (points [n,3], triangles [m,3], node_ids [n]) for the surface.

    Solid meshes keep 3D cells and drop 2D shell/SURF cells before surface
    extraction (avoids duplicate faces).  Pure 2D/shell meshes have no 3D cells,
    so their 2D cells are themselves the surface and are triangulated directly
    instead of being dropped into a misleading "empty surface" error.
    """
    try:
        grid = rst.grid  # type: ignore[attr-defined]
    except Exception as exc:
        raise RstReadError(f"RST 无可用网格对象（parse_vtk=True 必需）: {exc}") from exc
    if grid is None:
        raise RstReadError("RST 无可用网格对象")
    try:
        celltypes = np.asarray(grid.celltypes)
        if celltypes.ndim != 1:
            raise RstFormatError(f"RST 网格 celltypes 形状异常: {celltypes.shape}")
        solid_mask = ~np.isin(celltypes, _NON_SOLID_VTK_TYPES)
        shell_mask = np.isin(celltypes, _NON_SOLID_VTK_TYPES)
        if bool(solid_mask.any()):
            if bool(solid_mask.all()) and hasattr(grid, "extract_surface"):
                source = grid
            else:
                source = grid.extract_cells(np.flatnonzero(solid_mask))
            mesh_kind = "solid_exterior"
        elif bool(shell_mask.any()):
            # Pure 2D (plane stress/strain) or shell model: the 2D cells are
            # already the surface.
            if bool(shell_mask.all()) and hasattr(grid, "extract_surface"):
                source = grid
            else:
                source = grid.extract_cells(np.flatnonzero(shell_mask))
            mesh_kind = "2d_shell_surface"
        else:
            raise RstFormatError(
                "RST 网格没有可导出的 2D/3D 单元"
                f"（celltypes: {_celltypes_summary(celltypes)}）"
            )
        surface = _extract_surface(source)
        tri = surface.triangulate()
        raw_faces = np.asarray(tri.faces, dtype=np.int64)
        points = np.asarray(tri.points, dtype=np.float64)[:, :3]
    except RstReadError:
        raise
    except Exception as exc:
        raise RstReadError(
            f"抽取 RST 外表面三角网格失败: {type(exc).__name__}: {exc}"
        ) from exc
    if raw_faces.size == 0 or points.shape[0] == 0:
        raise RstFormatError(
            "RST 表面网格为空（没有可导出的三角面；"
            f"mesh_kind={mesh_kind}, celltypes: {_celltypes_summary(celltypes)}）"
        )
    if raw_faces.size % 4 != 0:
        raise RstFormatError(f"三角网格 faces 数组长度异常: {raw_faces.shape}")
    faces = raw_faces.reshape(-1, 4)
    if not np.all(faces[:, 0] == 3):
        raise RstFormatError("triangulate() 输出包含非三角形单元")
    triangles = faces[:, 1:4].copy()
    if int(triangles.min()) < 0 or int(triangles.max()) >= points.shape[0]:
        raise RstFormatError("三角网格索引越界")

    node_ids: np.ndarray | None = None
    point_data = getattr(tri, "point_data", None)
    if point_data is not None and "ansys_node_num" in point_data:
        node_ids = np.asarray(point_data["ansys_node_num"], dtype=np.int64).copy()
    elif (
        point_data is not None
        and "vtkOriginalPointIds" in point_data
        and "ansys_node_num" in getattr(grid, "point_data", {})
    ):
        original = np.asarray(point_data["vtkOriginalPointIds"], dtype=np.int64)
        node_ids = np.asarray(grid.point_data["ansys_node_num"], dtype=np.int64)[original]
    if node_ids is None:
        raise RstFormatError("表面网格缺少 ansys_node_num 点数据，无法映射节点结果")
    if node_ids.shape[0] != points.shape[0]:
        raise RstFormatError("表面网格节点号数量与点数不一致")
    return points, triangles, node_ids


def _lookup_mesh_indices(surface_node_ids: np.ndarray, mesh_node_ids: np.ndarray) -> np.ndarray:
    """Map surface node ids to indices in the full mesh node array (-1 when absent)."""
    order = np.argsort(mesh_node_ids, kind="stable")
    sorted_ids = mesh_node_ids[order]
    if sorted_ids.size == 0:
        return np.full(surface_node_ids.shape, -1, dtype=np.int64)
    pos = np.searchsorted(sorted_ids, surface_node_ids)
    pos_clipped = np.minimum(pos, sorted_ids.size - 1)
    matched = sorted_ids[pos_clipped] == surface_node_ids
    result = np.full(surface_node_ids.shape, -1, dtype=np.int64)
    result[matched] = order[pos_clipped[matched]]
    return result


def _align_to_mesh(
    result_node_ids: np.ndarray, values: np.ndarray, mesh_node_ids: np.ndarray
) -> np.ndarray:
    """Align a per-node result array (indexed by result_node_ids) to mesh order."""
    values = np.asarray(values, dtype=np.float64)
    if values.ndim != 1 or values.shape[0] != result_node_ids.shape[0]:
        raise RstFormatError("节点结果数组形状与节点号数量不一致")
    aligned = np.full(mesh_node_ids.shape, np.nan, dtype=np.float64)
    if result_node_ids.shape == mesh_node_ids.shape and np.array_equal(
        result_node_ids, mesh_node_ids
    ):
        return values.copy()
    order = np.argsort(mesh_node_ids, kind="stable")
    sorted_ids = mesh_node_ids[order]
    if sorted_ids.size == 0:
        return aligned
    pos = np.searchsorted(sorted_ids, result_node_ids)
    pos_clipped = np.minimum(pos, sorted_ids.size - 1)
    matched = sorted_ids[pos_clipped] == result_node_ids
    aligned[order[pos_clipped[matched]]] = values[matched]
    return aligned


def _field_payloads(
    rst: Any,
    *,
    set_index: int,
    mesh_node_ids: np.ndarray,
    surface_node_ids: np.ndarray,
    units: Mapping[str, str],
    warnings: list[str],
) -> tuple[list[dict[str, Any]], np.ndarray | None]:
    """Build field entries (after mapping to surface points) and aligned equivalent stress."""
    available = _available_results(rst)
    entries: list[dict[str, Any]] = []
    seqv_mesh: np.ndarray | None = None

    if "ENS" in available:
        # Main field: any read/format error must fail the export, not degrade to
        # a warning and still report "succeeded" with missing equivalent stress.
        try:
            nnum, components = rst.nodal_stress(set_index)
            nnum_arr = np.asarray(nnum, dtype=np.int64)
            comps = np.asarray(components, dtype=np.float64)
            if comps.ndim != 2 or comps.shape[1] < 6:
                raise RstFormatError(f"nodal_stress 分量形状异常: {comps.shape}")
            canonical = _canonical_stress_columns(comps, list(STRESS_COMPONENT_LABELS))
            seqv = equivalent_stress(canonical)
            seqv_mesh = _align_to_mesh(nnum_arr, seqv, mesh_node_ids)
        except RstReadError:
            raise
        except Exception as exc:
            raise RstFormatError(
                f"读取等效应力主字段失败: {type(exc).__name__}: {exc}"
            ) from exc
        entries.append(
            {
                "key": "equivalent_stress",
                "label": "等效应力 (von Mises)",
                "unit": units.get("stress", "unknown"),
                "mesh_values": seqv_mesh,
            }
        )

    if "NSL" in available:
        try:
            dofs = _result_dofs(rst, set_index)
        except RstReadError:
            raise
        except Exception as exc:
            raise RstFormatError(
                f"读取 NSL 结果 DOF 失败: {type(exc).__name__}: {exc}"
            ) from exc
        if not any(label in ("UX", "UY", "UZ") for label in dofs):
            warnings.append(
                "displacement_magnitude 跳过：NSL 结果 DOF 不含平动分量（"
                + ",".join(dofs)
                + "）"
            )
        else:
            try:
                nnum, vectors = rst.nodal_displacement(set_index)
                nnum_arr = np.asarray(nnum, dtype=np.int64)
                disp = np.asarray(vectors, dtype=np.float64)
                if disp.ndim == 1:
                    disp = disp.reshape(-1, 1)
                magnitude = displacement_magnitude(disp, dofs)
                aligned = _align_to_mesh(nnum_arr, magnitude, mesh_node_ids)
            except RstReadError:
                raise
            except Exception as exc:
                raise RstFormatError(
                    f"读取位移主字段失败: {type(exc).__name__}: {exc}"
                ) from exc
            entries.append(
                {
                    "key": "displacement_magnitude",
                    "label": "位移幅值 |u|",
                    "unit": units.get("displacement", "unknown"),
                    "mesh_values": aligned,
                }
            )

    if "EPT" in available or "TEMP" in available:
        try:
            raw = rst.nodal_temperature(set_index)
            if not (isinstance(raw, tuple) and len(raw) == 2):
                # Never guess that a bare array follows mesh_node_ids order: an
                # unverified order would silently shift the whole temperature
                # field.  Skip with an explicit diagnostic instead.
                warnings.append(
                    "temperature 跳过：nodal_temperature 未返回 (node_ids, values) 二元组"
                    f"（got {type(raw).__name__}），无法确认节点顺序"
                )
            else:
                tnum, tvals = raw
                tnum_arr = np.asarray(tnum, dtype=np.int64)
                try:
                    temp = np.asarray(tvals, dtype=np.float64)
                except (TypeError, ValueError) as exc:
                    raise RstFormatError(
                        f"nodal_temperature 数据无法解析为数值: {type(exc).__name__}: {exc}"
                    ) from exc
                if temp.ndim == 2:
                    if temp.shape[1] < 1:
                        raise RstFormatError("nodal_temperature 形状异常")
                    temp = temp[:, 0]
                if temp.ndim != 1 or temp.shape[0] != tnum_arr.shape[0]:
                    raise RstFormatError(f"nodal_temperature 形状异常: {temp.shape}")
                aligned = _align_to_mesh(tnum_arr, temp, mesh_node_ids)
                entries.append(
                    {
                        "key": "temperature",
                        "label": "温度",
                        "unit": units.get("temperature", "unknown"),
                        "mesh_values": aligned,
                    }
                )
        except RstFieldError as exc:
            warnings.append(f"temperature 可选字段不可用: {exc}")
        except (RstFormatError, RstReadError, ValueError, TypeError):
            raise
        except Exception as exc:  # optional reader API varies across versions
            warnings.append(f"temperature 不可用: {type(exc).__name__}: {exc}")

    surface_index = _lookup_mesh_indices(surface_node_ids, mesh_node_ids)
    missing = surface_index < 0
    if bool(missing.any()):
        warnings.append(
            f"{int(missing.sum())} 个表面节点在结果节点集中找不到，对应值为空"
        )

    public_fields: list[dict[str, Any]] = []
    for entry in entries:
        mesh_values = entry["mesh_values"]
        surf_values = np.full(surface_node_ids.shape, np.nan, dtype=np.float64)
        valid_index = ~missing
        surf_values[valid_index] = mesh_values[surface_index[valid_index]]
        finite = np.isfinite(surf_values)
        if not bool(finite.any()):
            warnings.append(f"{entry['key']} 在表面节点上没有有效值，已跳过")
            continue
        public_fields.append(
            {
                "key": entry["key"],
                "label": entry["label"],
                "unit": entry["unit"],
                "min": float(np.min(surf_values[finite])),
                "max": float(np.max(surf_values[finite])),
                "valid_count": int(finite.sum()),
                "values": [
                    float(value) if math.isfinite(float(value)) else None
                    for value in surf_values
                ],
            }
        )
    return public_fields, seqv_mesh


def _peak_entries(
    nodes: np.ndarray, mesh_node_ids: np.ndarray, seqv_mesh: np.ndarray | None, top_n: int
) -> list[dict[str, Any]]:
    if seqv_mesh is None or top_n <= 0:
        return []
    finite = np.isfinite(seqv_mesh)
    if not bool(finite.any()):
        return []
    indices = np.flatnonzero(finite)
    ordered = sorted(
        indices.tolist(),
        key=lambda i: (-float(seqv_mesh[i]), int(mesh_node_ids[i])),
    )[:top_n]
    peaks: list[dict[str, Any]] = []
    for rank, index in enumerate(ordered, start=1):
        peaks.append(
            {
                "rank": rank,
                "field": "equivalent_stress",
                "node_id": int(mesh_node_ids[index]),
                "value": float(seqv_mesh[index]),
                "coord": [float(nodes[index, 0]), float(nodes[index, 1]), float(nodes[index, 2])],
            }
        )
    return peaks


def build_viz_payload(
    rst: Any,
    *,
    set_index: int = 0,
    top_n: int = 5,
    units: Mapping[str, str],
    source: Mapping[str, Any],
    field_keys: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Build the full viz payload from an opened RST result and a summary list."""
    try:
        nsets = int(rst.nsets)
    except Exception as exc:  # pragma: no cover - defensive
        raise RstFormatError(f"RST 结果集数量不可读: {exc}") from exc
    idx = _check_set_index(set_index, nsets)
    nodes, mesh_node_ids = _mesh_arrays(rst)
    points, triangles, surface_node_ids = _surface_triangles(rst)

    warnings: list[str] = []
    fields, seqv_mesh = _field_payloads(
        rst,
        set_index=idx,
        mesh_node_ids=mesh_node_ids,
        surface_node_ids=surface_node_ids,
        units=units,
        warnings=warnings,
    )
    if field_keys is not None:
        available = {str(field.get("key")) for field in fields}
        missing_fields = sorted(set(field_keys) - available)
        if missing_fields:
            warnings.append(
                "请求的 fields 子集在 RST 中不可用: " + ", ".join(missing_fields)
            )
        fields = [field for field in fields if str(field.get("key")) in field_keys]
    peaks = _peak_entries(nodes, mesh_node_ids, seqv_mesh, top_n)

    summary_fields = [
        {
            "key": field["key"],
            "label": field["label"],
            "unit": field["unit"],
            "min": field["min"],
            "max": field["max"],
            "valid_count": field["valid_count"],
        }
        for field in fields
    ]
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "status": "succeeded",
        "generated_at": _now(),
        "source": dict(source),
        "units": dict(units),
        "mesh": {
            "point_count": int(points.shape[0]),
            "triangle_count": int(triangles.shape[0]),
            "points": points.tolist(),
            "triangles": triangles.tolist(),
            "node_ids": surface_node_ids.tolist(),
        },
        "fields": fields,
        "peaks": peaks,
        "warnings": warnings,
        "summary": {
            "point_count": int(points.shape[0]),
            "triangle_count": int(triangles.shape[0]),
            "fields": summary_fields,
            "peaks": peaks,
        },
    }
    return payload, summary_fields


def _atomic_write_json(path: Path, data: Mapping[str, Any]) -> None:
    """Write JSON atomically via a same-directory unique temp file + fsync.

    Uses ``tempfile.mkstemp`` (O_EXCL) so concurrent exports never share a
    predictable ``*.tmp`` name, streams JSON directly to the temp file to avoid
    a second full-size string copy, fsyncs before ``os.replace`` and removes
    the temp file on any failure.  Symlink output paths are rejected so a
    pre-planted link cannot redirect the write.
    """
    path = Path(path)
    if path.is_symlink():
        raise VizExportError(f"拒绝写入符号链接输出路径: {path}")
    if path.exists() and not path.is_file():
        raise VizExportError(f"输出路径已存在但不是普通文件: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd: int | None = None
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
        )
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except BaseException:
            os.close(fd)
            fd = None
            raise
        fd = None
        with handle:
            json.dump(data, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def export_run_viz(
    run_dir: str | os.PathLike[str],
    *,
    output: str | os.PathLike[str] | None = None,
    set_index: int = 0,
    top_n: int = 5,
    rst_path: str | os.PathLike[str] | None = None,
    system: str | None = None,
    fields: list[str] | tuple[str, ...] | None = None,
    max_nodes: int | None = None,
    max_triangles: int | None = None,
) -> dict[str, Any]:
    """Export 3D viz data for a run directory; returns a compact summary payload."""
    directory = Path(run_dir).expanduser()
    if not directory.is_dir():
        raise FileNotFoundError(f"run 目录不存在: {run_dir}")
    directory = directory.resolve()
    if isinstance(top_n, bool) or not isinstance(top_n, int) or top_n < 0:
        raise VizExportError(f"top_n 必须是非负整数，收到 {top_n!r}")
    for label, value in (("max_nodes", max_nodes), ("max_triangles", max_triangles)):
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value < 0
        ):
            raise VizExportError(f"{label} 必须是非负整数或 None，收到 {value!r}")

    selection_warnings: list[str] = []
    if rst_path is not None:
        candidate = Path(rst_path).expanduser()
        if not candidate.is_file():
            raise FileNotFoundError(f"指定的 RST 文件不存在: {rst_path}")
        rst = candidate.resolve()
        rst_source = "cli --rst"
    else:
        results = _read_optional_json(directory / "results.json")
        rst, rst_source = _find_rst(
            directory,
            results,
            warnings=selection_warnings,
            system=system,
        )
        if rst is None:
            if rst_source == "ambiguous_rst_requires_system":
                raise FileNotFoundError(
                    "发现多个系统 RST 候选，无法唯一确定；请用 --system <SYS-n> 或 --rst <path> 指定: "
                    + "; ".join(selection_warnings)
                )
            if rst_source == "explicit_system_not_found":
                raise FileNotFoundError(
                    f"指定系统 {system!r} 未匹配到 RST: " + "; ".join(selection_warnings)
                )
            raise FileNotFoundError(
                f"run 目录内未找到 RST（已检查 results.json 路径与 proj/proj_files/dp0/*/MECH/file.rst）: {directory}"
            )

    raw_output_path = (
        Path(output).expanduser()
        if output is not None
        else directory / DEFAULT_OUTPUT_NAME
    )
    if raw_output_path.is_symlink():
        raise VizExportError(f"拒绝写入符号链接输出路径: {raw_output_path}")
    if not raw_output_path.suffix:
        raise VizExportError(f"输出路径需要文件名后缀（例如 .json）: {raw_output_path}")
    output_path = raw_output_path.resolve()

    _p, rst_obj = _open_result(rst, read_mesh=True, parse_vtk=True)
    try:
        unit_warnings: list[str] = []
        units = _unit_metadata(directory, rst_obj, unit_warnings)
        payload, summary_fields = build_viz_payload(
            rst_obj,
            set_index=set_index,
            top_n=top_n,
            units=units,
            source={
                "run_dir": str(directory),
                "rst": str(rst),
                "rst_source": rst_source,
                "set_index": int(set_index),
            },
            field_keys=set(fields) if fields is not None else None,
        )
        node_limit = DEFAULT_MAX_NODES if max_nodes is None else max_nodes
        triangle_limit = (
            DEFAULT_MAX_TRIANGLES if max_triangles is None else max_triangles
        )
        point_count = int(payload["summary"]["point_count"])
        triangle_count = int(payload["summary"]["triangle_count"])
        exceeded = point_count > node_limit or triangle_count > triangle_limit
        limits = {
            "max_nodes": node_limit,
            "max_triangles": triangle_limit,
            "exceeded": exceeded,
            "truncated": False,
        }
        payload["limits"] = limits
        if exceeded:
            payload["warnings"].append(
                f"viz_soft_limit_exceeded: points={point_count} (max_nodes={node_limit}), "
                f"triangles={triangle_count} (max_triangles={triangle_limit}); "
                "数据未截断，但前端渲染可能卡顿；建议用 --fields/--max-nodes/--max-triangles 控制"
            )
        if selection_warnings or unit_warnings:
            payload["warnings"] = (
                selection_warnings + unit_warnings + payload["warnings"]
            )
    finally:
        # Never call rst._cfile.close() explicitly (reader 0.56 double-close crash);
        # releasing the reference is the documented safe path.
        del rst_obj
    _atomic_write_json(output_path, payload)

    summary = payload["summary"]
    return {
        "status": "succeeded",
        "viz_export_path": str(output_path),
        "run_dir": str(directory),
        "rst": str(rst),
        "rst_source": rst_source,
        "set_index": int(set_index),
        "point_count": summary["point_count"],
        "triangle_count": summary["triangle_count"],
        "units": units,
        "fields": summary_fields,
        "peaks": summary["peaks"],
        "limits": payload["limits"],
        "warnings": payload["warnings"],
        "output_bytes": int(output_path.stat().st_size),
    }
