"""Offline stress-peak location and local-refinement suggestion (A2).

Reads a run directory's RST (if present), inventory snapshot and case snapshot
without launching ANSYS.  When the RST or reader is unavailable the result is
marked ``unavailable`` and a results.json numeric fallback is kept instead.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping

import yaml

from cae_auto.post.rst_reader import RstReadError, locate_top_peak_nodes


def _read_json_mapping(path: Path) -> Mapping[str, Any] | None:
    if not path.is_file():
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return loaded if isinstance(loaded, Mapping) else None


def _read_case_snapshot(run_dir: Path) -> Mapping[str, Any]:
    path = run_dir / "input" / "case_snapshot.yaml"
    if not path.is_file():
        return {}
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    return loaded if isinstance(loaded, Mapping) else {}


def _read_inventory(run_dir: Path) -> Mapping[str, Any] | None:
    for relative in (
        Path("input") / "inventory_snapshot.json",
        Path("input") / "observed_inventory.json",
        Path("observed_inventory.json"),
    ):
        loaded = _read_json_mapping(run_dir / relative)
        if loaded is not None:
            return loaded
    return None


def _read_unit_system(run_dir: Path) -> dict[str, str]:
    path = run_dir / "unit_system.txt"
    info: dict[str, str] = {}
    if not path.is_file():
        return info
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                info[key.strip()] = value.strip()
    except OSError:
        return {}
    return info


def _find_rst(run_dir: Path, results: Mapping[str, Any] | None) -> tuple[Path | None, str]:
    if isinstance(results, Mapping):
        for key in (
            "static_solver_files_directory",
            "structural_solver_files_directory",
            "solver_files_directory",
        ):
            raw = results.get(key)
            if isinstance(raw, str) and raw.strip():
                candidate = Path(raw) / "file.rst"
                if candidate.is_file():
                    return candidate.resolve(), f"results.{key}"
    candidates = sorted(
        path
        for path in run_dir.glob("proj/proj_files/dp0/*/MECH/file.rst")
        if path.is_file()
    )
    if len(candidates) == 1:
        return candidates[0].resolve(), "proj_glob"
    if len(candidates) > 1:
        for path in candidates:
            if "SYS-1" in path.parts:
                return path.resolve(), "proj_glob_prefer_SYS-1"
        return candidates[0].resolve(), "proj_glob_first_of_multiple"
    return None, "no_rst_found"


def _result_peak_fallback(
    run_dir: Path, results: Mapping[str, Any] | None, outcome: Mapping[str, Any] | None
) -> dict[str, Any] | None:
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
                    candidates.append((f"{source_name}:{key}", float(value)))
        for key in (
            "static_equivalent_stress_maximum",
            "max_equivalent_stress",
            "structural_result_EquivalentStress_maximum",
        ):
            raw = source.get(key)
            if isinstance(raw, str) and raw.strip():
                number = raw.strip().split()[0]
                try:
                    value = float(number)
                except ValueError:
                    continue
                unit = raw.strip()[len(number):].strip()
                if "[MPa]" in unit:
                    value *= 1e6
                candidates.append((f"{source_name}:{key}", value))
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


def _locate_face(
    coord: Any, inventory: Mapping[str, Any] | None, *, tol_mm: float = 1e-3
) -> dict[str, Any]:
    peak_coord = _triple(coord)
    if peak_coord is None:
        return {"located": False, "reason": "peak_coord_unavailable"}
    if not isinstance(inventory, Mapping):
        return {"located": False, "reason": "inventory_unavailable"}
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list):
        return {"located": False, "reason": "inventory_bodies_unavailable"}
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
                or axis_point is None
                or axis_dir is None
            ):
                continue
            axis_len = _norm(axis_dir)
            if axis_len <= 0.0:
                continue
            unit_axis = (
                axis_dir[0] / axis_len,
                axis_dir[1] / axis_len,
                axis_dir[2] / axis_len,
            )
            delta = _sub(peak_coord, axis_point)
            axial = _dot(delta, unit_axis)
            perp = (
                delta[0] - axial * unit_axis[0],
                delta[1] - axial * unit_axis[1],
                delta[2] - axial * unit_axis[2],
            )
            radial_distance = _norm(perp)
            distance_mm = abs(radial_distance - float(radius))
            candidates.append(
                {
                    "face_id": face.get("id"),
                    "body_index": body_index,
                    "body_name": body_name,
                    "surface_type": surface_type,
                    "radius_mm": float(radius),
                    "distance_mm": distance_mm,
                    "radial_distance_mm": radial_distance,
                    "axis_axial_offset_raw": axial,
                    "axis_point_raw": list(axis_point),
                    "axis_direction_raw": list(unit_axis),
                }
            )
    if not candidates:
        return {"located": False, "reason": "no_cylindrical_faces_in_inventory"}
    candidates.sort(
        key=lambda item: (
            float(item["distance_mm"]),
            int(item["face_id"]) if isinstance(item["face_id"], int) else 1 << 30,
        )
    )
    nearest = candidates[0]
    located = float(nearest["distance_mm"]) <= float(tol_mm)
    result: dict[str, Any] = {
        "located": located,
        "peak_coord": list(peak_coord),
        "tol_mm": float(tol_mm),
        "nearest_cylindrical_face": nearest,
        "nearest_candidates": candidates[:5],
    }
    if not located:
        result["reason"] = "no_cylindrical_face_within_tolerance"
        return result
    result.update(
        {
            "face_id": nearest["face_id"],
            "body_index": nearest["body_index"],
            "body_name": nearest["body_name"],
            "surface_type": nearest["surface_type"],
            "radius_mm": nearest["radius_mm"],
            "distance_mm": nearest["distance_mm"],
            "radial_distance_mm": nearest["radial_distance_mm"],
        }
    )
    return result


def _matching_radius_faces(
    inventory: Mapping[str, Any] | None,
    *,
    body_index: Any,
    radius_mm: float,
    tol_mm: float = 1e-6,
) -> list[int]:
    if not isinstance(inventory, Mapping):
        return []
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list):
        return []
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
                and isinstance(face_id, int)
                and abs(float(radius) - float(radius_mm)) <= tol_mm
            ):
                face_ids.append(int(face_id))
    return sorted(set(face_ids))


def _suggest_refinements(
    face_location: Mapping[str, Any], inventory: Mapping[str, Any] | None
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
    )
    if isinstance(face_id, int) and face_id not in face_ids:
        face_ids = sorted(set(face_ids + [face_id]))
    if radius_mm <= 0.0 or not face_ids:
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
    yaml_text = yaml.safe_dump(
        {"mesh": {"refinements": [refinement]}},
        allow_unicode=True,
        sort_keys=False,
    )
    return {
        "suggested_refinements": [refinement],
        "suggested_refinements_yaml": yaml_text,
        "tier_suggestion": {
            "base_size_mm": base_size_mm,
            "formula": "2*pi*radius/12",
            "tier_sizes_mm": tier_sizes,
            "note": "按方案建议 ~0.67x 递减三档（0.89/0.60/0.42 对应 R=1.7 mm）",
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
) -> dict[str, Any]:
    """Locate stress peaks for one run directory and suggest local refinements."""

    directory = Path(run_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"run_dir 不存在: {directory}")
    if face_tol_mm <= 0.0 or not math.isfinite(float(face_tol_mm)):
        raise ValueError("face_tol_mm 必须为正的有限数")
    results = _read_json_mapping(directory / "results.json")
    outcome = _read_json_mapping(directory / "pipeline_result.json")
    case_snapshot = _read_case_snapshot(directory)
    inventory = _read_inventory(directory)
    unit_system = _read_unit_system(directory)
    rst_path, rst_selection = _find_rst(directory, results)

    base: dict[str, Any] = {
        "status": "unavailable",
        "run_dir": str(directory),
        "kind": kind,
        "top_n": int(top_n),
        "set_index": int(set_index),
        "rst_path": str(rst_path) if rst_path is not None else None,
        "rst_selection": rst_selection,
        "unit_system": unit_system,
        "unit_note": (
            "RST/结果数值按求解器一致单位输出（StandardNMM 下应力为 N/mm^2、坐标为 mm）；"
            "不做隐式单位换算"
        ),
        "peaks": [],
        "top_peak": None,
        "face_location": {"located": False, "reason": "peak_unavailable"},
        "suggested_refinements": [],
        "suggested_refinements_yaml": "",
        "tier_suggestion": None,
        "case_mesh": (
            dict(case_snapshot.get("mesh"))
            if isinstance(case_snapshot.get("mesh"), Mapping)
            else {}
        ),
    }
    if rst_path is None:
        fallback = _result_peak_fallback(directory, results, outcome)
        base["reason"] = "no_rst_found"
        base["results_fallback"] = fallback
        return base
    try:
        peak_result = locate_top_peak_nodes(
            rst_path, kind=kind, set_index=set_index, top_n=top_n
        )
    except RstReadError as exc:
        fallback = _result_peak_fallback(directory, results, outcome)
        base["reason"] = f"rst_read_error: {type(exc).__name__}: {exc}"
        base["results_fallback"] = fallback
        return base
    except Exception as exc:
        fallback = _result_peak_fallback(directory, results, outcome)
        base["reason"] = f"peak_locate_error: {type(exc).__name__}: {exc}"
        base["results_fallback"] = fallback
        return base

    final_peaks = []
    for entry in peak_result.get("peaks") or []:
        item = dict(entry)
        item.setdefault("values_unit", peak_result.get("value_units"))
        item.setdefault("coord_unit", peak_result.get("coord_units"))
        final_peaks.append(item)
    top_peak = final_peaks[0] if final_peaks else None
    face_location = _locate_face(
        top_peak.get("coord") if top_peak else None,
        inventory,
        tol_mm=face_tol_mm,
    )
    suggestions = _suggest_refinements(face_location, inventory)
    base.update(
        {
            "status": "ok",
            "reason": None,
            "reader_version": peak_result.get("reader_version"),
            "result_set": peak_result.get("result_set"),
            "value_units": peak_result.get("value_units"),
            "coord_units": peak_result.get("coord_units"),
            "peaks": final_peaks,
            "top_peak": top_peak,
            "valid_samples": peak_result.get("valid_samples"),
            "skipped_nonfinite_samples": peak_result.get(
                "skipped_nonfinite_samples"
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
