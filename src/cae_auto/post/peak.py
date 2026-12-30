"""Offline stress-peak location and local-refinement suggestion (A2).

Reads a run directory's RST (if present), inventory snapshot and case snapshot
without launching ANSYS.  When the RST or reader is unavailable the result is
marked ``unavailable`` and a results.json numeric fallback is kept instead.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Mapping

from cae_auto.post.rst_reader import RstReadError, locate_top_peak_nodes
from cae_auto.quantity import parse_quantity

# Stress text fallback: "0.46 MPa", "0.46[MPa]", "0.46 [ MPa ]".
# Brackets are optional, but an explicit recognised unit is mandatory
# (fail-closed: a bare number could be Pa or MPa, so it is skipped).
_STRESS_TEXT_RE = re.compile(
    r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?)\s*"
    r"(?:\[\s*([^\]]+?)\s*\]|([A-Za-z][A-Za-z0-9_^/\-]*))?\s*$"
)

# Supported unit-system names -> (length label, scale factor to mm).
# Only mm and m systems are accepted; anything else fails closed instead of
# silently treating raw coordinates as millimetres.
_LENGTH_UNIT_SYSTEMS: dict[str, tuple[str, float]] = {
    "standardnmm": ("mm", 1.0),
    "standardmks": ("m", 1000.0),
    "standardsi": ("m", 1000.0),
    "mks": ("m", 1000.0),
    "si": ("m", 1000.0),
}


def _note_error(errors: list[str] | None, message: str) -> None:
    if errors is not None:
        errors.append(message)


def _read_json_mapping(
    path: Path, errors: list[str] | None = None
) -> Mapping[str, Any] | None:
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        # UnicodeDecodeError/JSONDecodeError are ValueError subclasses; keep the
        # explicit JSONDecodeError for readability.  Programming errors from
        # other code paths are not caught here.
        _note_error(errors, f"{path.name} 读取/解析失败: {type(exc).__name__}: {exc}")
        return None
    if not isinstance(loaded, Mapping):
        _note_error(
            errors,
            f"{path.name} 顶层不是 JSON 对象（got {type(loaded).__name__}），已忽略",
        )
        return None
    return loaded


def _read_case_snapshot(
    run_dir: Path, errors: list[str] | None = None
) -> Mapping[str, Any]:
    path = run_dir / "input" / "case_snapshot.yaml"
    if not path.is_file():
        return {}
    import yaml

    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        _note_error(
            errors, f"case_snapshot.yaml 读取/解析失败: {type(exc).__name__}: {exc}"
        )
        return {}
    if not isinstance(loaded, Mapping):
        _note_error(
            errors,
            f"case_snapshot.yaml 顶层不是映射（got {type(loaded).__name__}），已忽略",
        )
        return {}
    return loaded


def _read_inventory(
    run_dir: Path, errors: list[str] | None = None
) -> Mapping[str, Any] | None:
    for relative in (
        Path("input") / "inventory_snapshot.json",
        Path("input") / "observed_inventory.json",
        Path("observed_inventory.json"),
    ):
        loaded = _read_json_mapping(run_dir / relative, errors)
        if loaded is not None:
            return loaded
    return None


def _read_unit_system(
    run_dir: Path, errors: list[str] | None = None
) -> dict[str, str]:
    path = run_dir / "unit_system.txt"
    info: dict[str, str] = {}
    if not path.is_file():
        return info
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _note_error(errors, f"unit_system.txt 读取失败: {type(exc).__name__}: {exc}")
        return {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            info[key.strip()] = value.strip()
    return info


def _is_within_path(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _normalize_system_token(value: str) -> str:
    text = str(value).strip().upper()
    if text.isdigit():
        return f"SYS-{text}"
    if not text.startswith("SYS-"):
        return f"SYS-{text}"
    return text


def _find_rst(
    run_dir: Path,
    results: Mapping[str, Any] | None,
    *,
    warnings: list[str] | None = None,
    candidates_out: list[str] | None = None,
    system: str | None = None,
    explicit_rst: str | Path | None = None,
) -> tuple[Path | None, str]:
    """Locate the run's RST under ``run_dir`` (fail-closed on ambiguity).

    Relative ``results.json`` solver directories are resolved against
    ``run_dir`` (never the process CWD), and every candidate must resolve
    inside ``run_dir``; out-of-tree paths are ignored with a warning.
    Multiple systems require an explicit ``system`` (e.g. SYS-1) or
    ``explicit_rst`` — otherwise returns ``ambiguous_rst_requires_system``
    instead of silently guessing SYS-1.
    """
    root = Path(run_dir).expanduser().resolve()
    if candidates_out is not None:
        candidates_out.clear()
    if explicit_rst is not None:
        candidate = Path(explicit_rst).expanduser()
        if not candidate.is_file():
            if warnings is not None:
                warnings.append(f"显式指定的 RST 文件不存在: {explicit_rst}")
            return None, "explicit_rst_missing"
        resolved = candidate.resolve()
        if candidates_out is not None:
            candidates_out.append(str(resolved))
        return resolved, "cli --rst"
    if isinstance(results, Mapping):
        for key in (
            "static_solver_files_directory",
            "structural_solver_files_directory",
            "solver_files_directory",
        ):
            raw = results.get(key)
            if not (isinstance(raw, str) and raw.strip()):
                continue
            raw_path = Path(raw.strip())
            base = raw_path if raw_path.is_absolute() else root / raw_path
            candidate = (base / "file.rst").resolve()
            if not _is_within_path(candidate, root):
                if warnings is not None:
                    warnings.append(
                        f"results.json {key}={raw!r} 解析到 run 目录之外，已忽略: {candidate}"
                    )
                continue
            if candidate.is_file():
                if candidates_out is not None:
                    candidates_out.append(str(candidate))
                return candidate, f"results.{key}"
    raw_candidates = sorted(
        path
        for path in root.glob("proj/proj_files/dp0/*/MECH/file.rst")
        if path.is_file()
    )
    candidates: list[Path] = []
    for path in raw_candidates:
        resolved = path.resolve()
        if not _is_within_path(resolved, root):
            if warnings is not None:
                warnings.append(f"run 目录之外的 RST 候选已忽略: {path}")
            continue
        if resolved not in candidates:
            candidates.append(resolved)
    if candidates_out is not None:
        candidates_out.extend(str(path) for path in candidates)
    if len(candidates) == 1:
        return candidates[0], "proj_glob"
    if len(candidates) > 1:
        resolved_system = system
        if not isinstance(resolved_system, str) or not resolved_system.strip():
            # Prefer an explicit per-run mapping if recorded by the pipeline;
            # otherwise fail closed and require --system/--rst.
            pipeline_result = _read_json_mapping(root / "pipeline_result.json")
            if isinstance(pipeline_result, Mapping):
                for key in ("rst_system", "default_rst_system", "target_rst_system"):
                    value = pipeline_result.get(key)
                    if isinstance(value, str) and value.strip():
                        resolved_system = value.strip()
                        break
        if isinstance(resolved_system, str) and resolved_system.strip():
            token = _normalize_system_token(resolved_system)
            matches = [
                path
                for path in candidates
                if token in {part.upper() for part in path.parts}
            ]
            if not matches:
                if warnings is not None:
                    warnings.append(
                        f"指定系统 {resolved_system!r}（归一化 {token}）在 {len(candidates)} 个 RST 候选中不存在；"
                        f"全部候选: {', '.join(str(path) for path in candidates)}"
                    )
                return None, "explicit_system_not_found"
            if len(matches) > 1 and warnings is not None:
                warnings.append(
                    f"指定系统 {token} 匹配到 {len(matches)} 个 RST，按路径排序选择第一个: {matches[0]}"
                )
            return matches[0], f"explicit_system:{token}"
        if warnings is not None:
            warnings.append(
                f"发现 {len(candidates)} 个系统 RST 候选，无法唯一确定；"
                "请用 --system <SYS-n> 或 --rst <path> 指定；"
                f"全部候选: {', '.join(str(path) for path in candidates)}"
            )
        return None, "ambiguous_rst_requires_system"
    return None, "no_rst_found"


def _parse_stress_text(raw: str, label: str, warnings: list[str]) -> float | None:
    """Parse a stress quantity string into Pa; skip unknown/missing units conservatively."""
    match = _STRESS_TEXT_RE.match(raw)
    if not match:
        warnings.append(
            f"{label} 无法解析应力数量文本 {raw!r}（需要数值+[Pa|kPa|MPa|GPa]），已跳过"
        )
        return None
    number_text = match.group(1)
    unit = (match.group(2) or match.group(3) or "").strip()
    try:
        number = float(number_text)
    except ValueError:
        warnings.append(f"{label} 应力数值非法 {raw!r}，已跳过")
        return None
    if not math.isfinite(number):
        warnings.append(f"{label} 应力数值非有限 {raw!r}，已跳过")
        return None
    if not unit:
        warnings.append(
            f"{label} 应力数量缺少单位 {raw!r}（不假定为 Pa 或 MPa），已跳过"
        )
        return None
    value = parse_quantity(f"{number_text} [{unit}]", "stress_pa")
    if value is None or not math.isfinite(value):
        warnings.append(f"{label} 无法识别应力单位 {unit!r}（来自 {raw!r}），已跳过")
        return None
    return float(value)


def _result_peak_fallback(
    run_dir: Path,
    results: Mapping[str, Any] | None,
    outcome: Mapping[str, Any] | None,
    warnings: list[str] | None = None,
) -> dict[str, Any] | None:
    if warnings is None:
        warnings = []
    candidates: list[tuple[str, float]] = []
    for source_name, source in (("results.json", results), ("pipeline_result.json", outcome)):
        if not isinstance(source, Mapping):
            continue
        metrics = source.get("metrics") if source_name == "pipeline_result.json" else None
        if isinstance(metrics, Mapping):
            for key in (
                "static_equivalent_stress_max_Pa",
                "structural_equivalent_stress_max_Pa",
                "max_equivalent_stress_Pa",
            ):
                value = metrics.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    numeric = float(value)
                    if math.isfinite(numeric):
                        candidates.append((f"{source_name}:{key}", numeric))
                    else:
                        warnings.append(
                            f"{source_name}:{key} 数值非有限 ({value!r})，已跳过"
                        )
        for key in (
            "static_equivalent_stress_maximum",
            "max_equivalent_stress",
            "structural_result_EquivalentStress_maximum",
        ):
            raw = source.get(key)
            if isinstance(raw, str) and raw.strip():
                label = f"{source_name}:{key}"
                value = _parse_stress_text(raw, label, warnings)
                if value is not None:
                    candidates.append((label, value))
    if not candidates:
        return None
    source_key, value = candidates[0]
    return {
        "value_Pa": value,
        "source": source_key,
        "node_id": None,
        "coord": None,
    }


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _norm(a: tuple[float, float, float]) -> float:
    return math.sqrt(_dot(a, a))


def _triple(value: Any) -> tuple[float, float, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) < 3:
        return None
    try:
        return (float(value[0]), float(value[1]), float(value[2]))
    except (TypeError, ValueError):
        return None


def _resolve_length_unit(
    unit_system: Mapping[str, str], warnings: list[str]
) -> tuple[str | None, float | None, str | None]:
    """Return (length_label, scale_to_mm, error_reason); fail closed on unknown systems."""
    after = (unit_system.get("after") or "").strip()
    requested = (unit_system.get("requested") or "").strip()
    if after and requested and after != requested:
        warnings.append(
            f"unit_system.txt requested={requested!r} 与 after={after!r} 不一致，按 after 处理"
        )
    system = after or requested
    if not system:
        return None, None, "unit_system_missing: unit_system.txt 未记录 after/requested"
    spec = _LENGTH_UNIT_SYSTEMS.get(system.strip().lower())
    if spec is None:
        return (
            None,
            None,
            f"unsupported_unit_system: {system!r}（仅支持 mm/m 体系，不静默按 mm 处理）",
        )
    label, scale = spec
    return label, scale, None


def _axial_interval_from_points(
    points: Any, axis_point: tuple[float, float, float], unit_axis: tuple[float, float, float]
) -> tuple[float, float] | None:
    if not isinstance(points, (list, tuple)) or not points:
        return None
    values: list[float] = []
    for point in points:
        p = _triple(point)
        if p is None:
            continue
        values.append(_dot(_sub(p, axis_point), unit_axis))
    if not values:
        return None
    return (min(values), max(values))


def _axial_interval_from_bbox(
    bbox: Any, axis_point: tuple[float, float, float], unit_axis: tuple[float, float, float]
) -> tuple[float, float] | None:
    if not isinstance(bbox, Mapping):
        return None
    bmin = _triple(bbox.get("min"))
    bmax = _triple(bbox.get("max"))
    if bmin is None or bmax is None:
        return None
    corners = [
        (x, y, z)
        for x in (bmin[0], bmax[0])
        for y in (bmin[1], bmax[1])
        for z in (bmin[2], bmax[2])
    ]
    return _axial_interval_from_points(corners, axis_point, unit_axis)


def _face_axial_range_raw(
    face: Mapping[str, Any],
    body: Mapping[str, Any],
    axis_point: tuple[float, float, float],
    unit_axis: tuple[float, float, float],
) -> tuple[float, float] | None:
    """Axial interval (relative to axis_point, raw units) for a cylindrical face.

    Priority: explicit face axial range -> face bbox -> face vertices ->
    body bbox -> body vertices.  Returns None when no extent evidence exists.
    """
    for key in ("axis_range_raw", "axial_range_raw", "axial_bounds_raw"):
        raw = face.get(key)
        if isinstance(raw, (list, tuple)) and len(raw) == 2:
            try:
                lo, hi = float(raw[0]), float(raw[1])
            except (TypeError, ValueError):
                continue
            if math.isfinite(lo) and math.isfinite(hi):
                return (min(lo, hi), max(lo, hi))
        if isinstance(raw, Mapping):
            lo = raw.get("min")
            hi = raw.get("max")
            if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                flo, fhi = float(lo), float(hi)
                if math.isfinite(flo) and math.isfinite(fhi):
                    return (min(flo, fhi), max(flo, fhi))
    for source in (face, body):
        interval = _axial_interval_from_bbox(
            source.get("bbox_raw"), axis_point, unit_axis
        )
        if interval is not None:
            return interval
        interval = _axial_interval_from_points(
            source.get("vertices_raw"), axis_point, unit_axis
        )
        if interval is not None:
            return interval
    return None


def _locate_face(
    coord: Any,
    inventory: Mapping[str, Any] | None,
    *,
    tol_mm: float = 1e-3,
    coord_scale_mm: float = 1.0,
) -> dict[str, Any]:
    peak_coord = _triple(coord)
    if peak_coord is None:
        return {"located": False, "reason": "peak_coord_unavailable"}
    if not all(math.isfinite(value) for value in peak_coord):
        return {"located": False, "reason": "peak_coord_nonfinite"}
    if not isinstance(inventory, Mapping):
        return {"located": False, "reason": "inventory_unavailable"}
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list):
        return {"located": False, "reason": "inventory_bodies_unavailable"}
    raw_tol_mm = float(tol_mm)
    if not math.isfinite(raw_tol_mm) or raw_tol_mm <= 0.0:
        raise ValueError(f"tol_mm 必须为正的有限数: {tol_mm!r}")
    if not math.isfinite(float(coord_scale_mm)) or float(coord_scale_mm) <= 0.0:
        raise ValueError(f"coord_scale_mm 必须为正的有限数: {coord_scale_mm!r}")
    scale = float(coord_scale_mm)
    peak_coord_mm = (
        peak_coord[0] * scale,
        peak_coord[1] * scale,
        peak_coord[2] * scale,
    )
    candidates: list[dict[str, Any]] = []
    for body_pos, body in enumerate(bodies):
        if not isinstance(body, Mapping):
            continue
        body_index = body.get("index", body_pos)
        body_name = body.get("name")
        faces = body.get("faces")
        if not isinstance(faces, list):
            continue
        for face in faces:
            if not isinstance(face, Mapping):
                continue
            surface_type = str(face.get("surface_type", ""))
            if "Cylinder" not in surface_type:
                continue
            radius = face.get("radius_raw")
            axis_point = _triple(face.get("axis_point_raw") or face.get("centroid_raw"))
            axis_dir = _triple(face.get("axis_direction_raw"))
            if (
                not isinstance(radius, (int, float))
                or isinstance(radius, bool)
                or not math.isfinite(float(radius))
                or axis_point is None
                or axis_dir is None
                or not all(math.isfinite(value) for value in axis_point)
                or not all(math.isfinite(value) for value in axis_dir)
            ):
                continue
            axis_len = _norm(axis_dir)
            if not math.isfinite(axis_len) or axis_len <= 0.0:
                continue
            unit_axis = (
                axis_dir[0] / axis_len,
                axis_dir[1] / axis_len,
                axis_dir[2] / axis_len,
            )
            radius_mm = float(radius) * scale
            axis_point_mm = (
                axis_point[0] * scale,
                axis_point[1] * scale,
                axis_point[2] * scale,
            )
            delta = _sub(peak_coord_mm, axis_point_mm)
            raw_delta = _sub(peak_coord, axis_point)
            raw_axial = _dot(raw_delta, unit_axis)
            axial_mm = _dot(delta, unit_axis)
            perp = (
                delta[0] - axial_mm * unit_axis[0],
                delta[1] - axial_mm * unit_axis[1],
                delta[2] - axial_mm * unit_axis[2],
            )
            radial_distance_mm = _norm(perp)
            distance_mm = abs(radial_distance_mm - radius_mm)
            axial_range_raw = _face_axial_range_raw(
                face, body, axis_point, unit_axis
            )
            axial_within_range: bool | None
            axial_range_mm: list[float] | None
            if axial_range_raw is not None:
                lo_mm = axial_range_raw[0] * scale
                hi_mm = axial_range_raw[1] * scale
                axial_range_mm = [lo_mm, hi_mm]
                axial_tol = max(
                    raw_tol_mm,
                    1e-6 * max(abs(lo_mm), abs(hi_mm), 1.0),
                )
                axial_within_range = bool(
                    lo_mm - axial_tol <= axial_mm <= hi_mm + axial_tol
                )
            else:
                axial_range_mm = None
                axial_within_range = None
            centroid = _triple(face.get("centroid_raw"))
            if centroid is not None:
                centroid_mm = (
                    centroid[0] * scale,
                    centroid[1] * scale,
                    centroid[2] * scale,
                )
                axial_centroid_mm = _dot(_sub(centroid_mm, axis_point_mm), unit_axis)
            else:
                axial_centroid_mm = None
            candidates.append(
                {
                    "face_id": face.get("id"),
                    "body_index": body_index,
                    "body_name": body_name,
                    "surface_type": surface_type,
                    "radius_raw": float(radius),
                    "radius_mm": radius_mm,
                    "distance_mm": distance_mm,
                    "radial_distance_mm": radial_distance_mm,
                    "axis_axial_offset_raw": raw_axial,
                    "axis_axial_offset_mm": axial_mm,
                    "axial_range_raw": (
                        [axial_range_raw[0], axial_range_raw[1]]
                        if axial_range_raw is not None
                        else None
                    ),
                    "axial_range_mm": axial_range_mm,
                    "axial_range_known": axial_range_raw is not None,
                    "axial_within_range": axial_within_range,
                    "axial_centroid_offset_mm": axial_centroid_mm,
                    "axis_point_raw": list(axis_point),
                    "axis_direction_raw": list(unit_axis),
                }
            )
    if not candidates:
        return {"located": False, "reason": "no_cylindrical_faces_in_inventory"}

    def _sort_key(item: Mapping[str, Any]) -> tuple[Any, ...]:
        within = item.get("axial_within_range")
        range_rank = 0 if within is True else (1 if within is None else 2)
        centroid_offset = item.get("axial_centroid_offset_mm")
        centroid_dist = (
            abs(float(centroid_offset))
            if isinstance(centroid_offset, (int, float))
            and math.isfinite(float(centroid_offset))
            else math.inf
        )
        face_id = item.get("face_id")
        return (
            range_rank,
            float(item["distance_mm"]),
            centroid_dist,
            int(face_id) if isinstance(face_id, int) else 1 << 30,
        )

    candidates.sort(key=_sort_key)
    nearest = candidates[0]
    located = (
        float(nearest["distance_mm"]) <= raw_tol_mm
        and nearest.get("axial_within_range") is not False
    )
    result: dict[str, Any] = {
        "located": located,
        "peak_coord": list(peak_coord),
        "peak_coord_mm": list(peak_coord_mm),
        "length_unit_scale_to_mm": scale,
        "tol_mm": raw_tol_mm,
        "nearest_cylindrical_face": nearest,
        "nearest_candidates": candidates[:5],
    }
    if not located:
        if nearest.get("axial_within_range") is False:
            result["reason"] = "no_cylindrical_face_within_axial_range"
        else:
            result["reason"] = "no_cylindrical_face_within_tolerance"
        return result
    result["axial_range_verified"] = bool(nearest.get("axial_range_known"))
    if not nearest.get("axial_range_known"):
        result["warning"] = (
            "inventory 缺少该圆柱面的轴向范围/包围盒信息，轴向约束未校验"
        )
    result.update(
        {
            "face_id": nearest["face_id"],
            "body_index": nearest["body_index"],
            "body_name": nearest["body_name"],
            "surface_type": nearest["surface_type"],
            "radius_mm": nearest["radius_mm"],
            "distance_mm": nearest["distance_mm"],
            "radial_distance_mm": nearest["radial_distance_mm"],
            "axial_range_mm": nearest["axial_range_mm"],
            "axial_within_range": nearest["axial_within_range"],
        }
    )
    return result


def _matching_radius_faces(
    inventory: Mapping[str, Any] | None,
    *,
    body_index: Any,
    radius_mm: float,
    tol_mm: float = 1e-6,
    coord_scale_mm: float = 1.0,
) -> list[int]:
    if not isinstance(inventory, Mapping):
        return []
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list):
        return []
    scale = float(coord_scale_mm)
    if not math.isfinite(scale) or scale <= 0.0:
        raise ValueError(f"coord_scale_mm 必须为正的有限数: {coord_scale_mm!r}")
    target_radius = float(radius_mm)
    if not math.isfinite(target_radius) or target_radius <= 0.0:
        return []
    raw_tol = float(tol_mm)
    if not math.isfinite(raw_tol) or raw_tol < 0.0:
        raise ValueError(f"tol_mm 必须为非负有限数: {tol_mm!r}")
    # Relative tolerance: serialized geometry radii can differ by ~1e-5 relative
    # from the RST coordinate radius; an absolute 1e-6 mm was too tight.
    tol = max(raw_tol, 1e-5 * max(abs(target_radius), 1.0))
    face_ids: list[int] = []
    for body_pos, body in enumerate(bodies):
        if not isinstance(body, Mapping):
            continue
        current_index = body.get("index", body_pos)
        if current_index != body_index:
            continue
        faces = body.get("faces")
        if not isinstance(faces, list):
            continue
        for face in faces:
            if not isinstance(face, Mapping):
                continue
            if "Cylinder" not in str(face.get("surface_type", "")):
                continue
            radius = face.get("radius_raw")
            face_id = face.get("id")
            if (
                isinstance(radius, (int, float))
                and not isinstance(radius, bool)
                and math.isfinite(float(radius))
                and isinstance(face_id, int)
                and not isinstance(face_id, bool)
                and abs(float(radius) * scale - target_radius) <= tol
            ):
                face_ids.append(int(face_id))
    return sorted(set(face_ids))


def _suggest_refinements(
    face_location: Mapping[str, Any],
    inventory: Mapping[str, Any] | None,
    *,
    coord_scale_mm: float = 1.0,
) -> dict[str, Any]:
    if not face_location.get("located"):
        return {
            "suggested_refinements": [],
            "suggested_refinements_yaml": "",
            "tier_suggestion": None,
            "reason": "face_not_located",
        }
    face_id = face_location.get("face_id")
    body_index = face_location.get("body_index")
    radius_mm = float(face_location.get("radius_mm") or 0.0)
    face_ids = _matching_radius_faces(
        inventory,
        body_index=body_index,
        radius_mm=radius_mm,
        coord_scale_mm=coord_scale_mm,
    )
    if isinstance(face_id, int) and face_id not in face_ids:
        face_ids = sorted(set(face_ids + [face_id]))
    if not math.isfinite(radius_mm) or radius_mm <= 0.0 or not face_ids:
        return {
            "suggested_refinements": [],
            "suggested_refinements_yaml": "",
            "tier_suggestion": None,
            "reason": "face_radius_or_ids_unavailable",
        }
    base_size_mm = round(2.0 * math.pi * radius_mm / 12.0, 2)
    tier_sizes = [
        round(base_size_mm, 2),
        round(base_size_mm * 0.674, 2),
        round(base_size_mm * 0.472, 2),
    ]
    refinement = {
        "target": "face",
        "face_ids": face_ids,
        "size_mm": base_size_mm,
        "behavior": "soft",
    }
    import yaml

    yaml_text = yaml.safe_dump(
        {"mesh": {"refinements": [refinement]}},
        allow_unicode=True,
        sort_keys=False,
    )
    tier_note = (
        f"按方案建议 ~0.67x 递减三档（R={radius_mm:g} mm 基准 {tier_sizes[0]:g} mm，"
        f"三档 {tier_sizes[0]:g}/{tier_sizes[1]:g}/{tier_sizes[2]:g} mm）"
    )
    return {
        "suggested_refinements": [refinement],
        "suggested_refinements_yaml": yaml_text,
        "tier_suggestion": {
            "base_size_mm": base_size_mm,
            "formula": "2*pi*radius/12",
            "tier_sizes_mm": tier_sizes,
            "note": tier_note,
        },
        "reason": None,
    }


def locate_stress_peak(
    run_dir: str | Path,
    *,
    kind: str = "nodal",
    top_n: int = 5,
    set_index: int = 0,
    face_tol_mm: float = 1e-3,
    system: str | None = None,
    rst: str | Path | None = None,
) -> dict[str, Any]:
    """Locate stress peaks for one run directory and suggest local refinements."""

    directory = Path(run_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"run_dir 不存在: {directory}")
    try:
        face_tol_value = float(face_tol_mm)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"face_tol_mm 必须为正的有限数: {face_tol_mm!r}") from exc
    if face_tol_value <= 0.0 or not math.isfinite(face_tol_value):
        raise ValueError("face_tol_mm 必须为正的有限数")

    warnings: list[str] = []
    results = _read_json_mapping(directory / "results.json", warnings)
    outcome = _read_json_mapping(directory / "pipeline_result.json", warnings)
    case_snapshot = _read_case_snapshot(directory, warnings)
    inventory = _read_inventory(directory, warnings)
    unit_system = _read_unit_system(directory, warnings)
    rst_candidates: list[str] = []
    rst_path, rst_selection = _find_rst(
        directory,
        results,
        warnings=warnings,
        candidates_out=rst_candidates,
        system=system,
        explicit_rst=rst,
    )

    base: dict[str, Any] = {
        "status": "unavailable",
        "run_dir": str(directory),
        "kind": kind,
        "top_n": int(top_n),
        "set_index": int(set_index),
        "rst_path": str(rst_path) if rst_path is not None else None,
        "rst_selection": rst_selection,
        "rst_candidates": rst_candidates,
        "unit_system": unit_system,
        "length_unit": None,
        "length_unit_scale_to_mm": None,
        "unit_note": (
            "RST/结果数值按求解器一致单位输出（StandardNMM 下应力为 N/mm^2、坐标为 mm）；"
            "不做隐式单位换算；仅几何定位内部按单位换算到 mm 并输出 mm 尺寸"
        ),
        "peaks": [],
        "top_peak": None,
        "face_location": {"located": False, "reason": "peak_unavailable"},
        "suggested_refinements": [],
        "suggested_refinements_yaml": "",
        "tier_suggestion": None,
        "warnings": warnings,
        "case_mesh": (
            dict(case_snapshot.get("mesh"))
            if isinstance(case_snapshot.get("mesh"), Mapping)
            else {}
        ),
    }
    if rst_path is None:
        fallback = _result_peak_fallback(directory, results, outcome, warnings)
        base["reason"] = (
            rst_selection
            if rst_selection
            in (
                "ambiguous_rst_requires_system",
                "explicit_rst_missing",
                "explicit_system_not_found",
            )
            else "no_rst_found"
        )
        base["results_fallback"] = fallback
        return base
    length_unit, scale_to_mm, unit_error = _resolve_length_unit(unit_system, warnings)
    if unit_error is not None or scale_to_mm is None:
        base["reason"] = unit_error or "unsupported_unit_system"
        return base
    base["length_unit"] = length_unit
    base["length_unit_scale_to_mm"] = scale_to_mm
    try:
        peak_result = locate_top_peak_nodes(
            rst_path, kind=kind, set_index=set_index, top_n=top_n
        )
    except RstReadError as exc:
        fallback = _result_peak_fallback(directory, results, outcome, warnings)
        base["reason"] = f"rst_read_error: {type(exc).__name__}: {exc}"
        base["results_fallback"] = fallback
        return base
    except (OSError, ValueError, IndexError) as exc:
        # Expected reader/input failures fall back to results.json.  Do not
        # catch bare Exception/TypeError/AttributeError: programming errors must
        # surface instead of masquerading as "unavailable".
        fallback = _result_peak_fallback(directory, results, outcome, warnings)
        base["reason"] = f"peak_locate_error: {type(exc).__name__}: {exc}"
        base["results_fallback"] = fallback
        return base

    value_units = peak_result.get("value_units")
    coord_units = peak_result.get("coord_units")
    final_peaks = []
    for entry in peak_result.get("peaks") or []:
        item = dict(entry)
        item.setdefault("value_units", value_units)
        item.setdefault("values_unit", value_units)
        item.setdefault("coord_units", coord_units)
        item.setdefault("coord_unit", coord_units)
        final_peaks.append(item)
    top_peak = final_peaks[0] if final_peaks else None
    face_location = _locate_face(
        top_peak.get("coord") if top_peak else None,
        inventory,
        tol_mm=face_tol_value,
        coord_scale_mm=scale_to_mm,
    )
    if face_location.get("located") and face_location.get("warning"):
        warnings.append(str(face_location["warning"]))
    suggestions = _suggest_refinements(
        face_location, inventory, coord_scale_mm=scale_to_mm
    )
    base.update(
        {
            "status": "ok",
            "reason": None,
            "reader_version": peak_result.get("reader_version"),
            "result_set": peak_result.get("result_set"),
            "component_order": peak_result.get("component_order"),
            "value_units": value_units,
            "values_unit": value_units,
            "coord_units": coord_units,
            "coord_unit": coord_units,
            "peaks": final_peaks,
            "top_peak": top_peak,
            "valid_samples": peak_result.get("valid_samples"),
            "skipped_nonfinite_samples": peak_result.get(
                "skipped_nonfinite_samples"
            ),
            "skipped_nonfinite_samples_estimated": peak_result.get(
                "skipped_nonfinite_samples_estimated"
            ),
            "total_samples": peak_result.get("total_samples"),
            "elements_total": peak_result.get("elements_total"),
            "elements_with_valid_stress": peak_result.get(
                "elements_with_valid_stress"
            ),
            "face_location": face_location,
            **suggestions,
        }
    )
    return base
