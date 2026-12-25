"""Geometry summary, inventory validation and model-binding helpers.

``observed_inventory.json`` stores raw geometry-interface numbers (vertices /
face areas / volume) in the CAD's raw length unit. The STEP benchmarks in this
repository use millimetres. Specs may declare ``raw_length_unit`` explicitly
(default ``mm``); all derived/requested mesh sizes stay in millimetres. The
assumption used for each run is recorded in the sizing rationale.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

RAW_LENGTH_UNITS_TO_MM: dict[str, float] = {
    "mm": 1.0,
    "m": 1000.0,
    "cm": 10.0,
    "in": 25.4,
    "um": 0.001,
    "ft": 304.8,
}

BBOX_SOURCE = "topology_vertices_raw"
BBOX_LIMITATION_NOTE = (
    "包围盒仅由拓扑顶点 vertices_raw 计算；球/圆锥/旋转体等曲面的极值点未必是拓扑顶点，"
    "这类几何的 bbox 可能偏小或退化（本工具不记录 Mechanical 精确 BBox 或曲面采样点）。"
    "若模型含此类曲面，请在解读自动尺寸/最小特征尺寸时保留该限制。"
)


def validate_raw_length_unit(unit: Any) -> str:
    if not isinstance(unit, str) or unit not in RAW_LENGTH_UNITS_TO_MM:
        raise ValueError(
            f"raw_length_unit 必须是 {sorted(RAW_LENGTH_UNITS_TO_MM)} 之一，实际 {unit!r}"
        )
    return unit


@dataclass(frozen=True)
class GeometrySummary:
    body_count: int
    body_names: tuple[str, ...]
    bbox_min_mm: tuple[float, float, float]
    bbox_max_mm: tuple[float, float, float]
    bbox_extent_mm: tuple[float, float, float]
    bbox_diagonal_mm: float
    min_body_extent_mm: float
    total_volume_mm3: float | None
    total_surface_area_mm2: float | None
    raw_length_unit: str = "mm"
    raw_to_mm: float = 1.0
    bbox_source: str = BBOX_SOURCE
    bbox_limitation: str = BBOX_LIMITATION_NOTE

    def to_dict(self) -> dict[str, Any]:
        return {
            "body_count": self.body_count,
            "body_names": list(self.body_names),
            "bbox_min_mm": list(self.bbox_min_mm),
            "bbox_max_mm": list(self.bbox_max_mm),
            "bbox_extent_mm": list(self.bbox_extent_mm),
            "bbox_diagonal_mm": self.bbox_diagonal_mm,
            "min_body_extent_mm": self.min_body_extent_mm,
            "total_volume_mm3": self.total_volume_mm3,
            "total_surface_area_mm2": self.total_surface_area_mm2,
            "raw_length_unit": self.raw_length_unit,
            "raw_to_mm": self.raw_to_mm,
            "bbox_source": self.bbox_source,
            "bbox_limitation": self.bbox_limitation,
        }


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数，实际 {value!r}")
    return number


def _point3(value: Any, label: str) -> tuple[float, float, float]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)) or len(value) != 3:
        raise ValueError(f"{label} 必须是长度为 3 的坐标，实际 {value!r}")
    return (
        _finite_number(value[0], f"{label}[0]"),
        _finite_number(value[1], f"{label}[1]"),
        _finite_number(value[2], f"{label}[2]"),
    )


def summarize_inventory(
    inventory: Mapping[str, Any], *, raw_length_unit: str = "mm"
) -> GeometrySummary:
    """Validate a Workbench inventory mapping and return solid-geometry stats in mm."""
    unit = validate_raw_length_unit(raw_length_unit)
    factor = RAW_LENGTH_UNITS_TO_MM[unit]
    if not isinstance(inventory, Mapping):
        raise ValueError(f"inventory 必须是 mapping，实际 {type(inventory).__name__}")
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        raise ValueError("inventory 缺少非空 bodies 列表")

    gmin = [math.inf, math.inf, math.inf]
    gmax = [-math.inf, -math.inf, -math.inf]
    names: list[str] = []
    min_body_extent_raw = math.inf
    total_volume_raw = 0.0
    volume_seen = True
    total_area_raw = 0.0
    area_seen = True

    for index, body in enumerate(bodies):
        if not isinstance(body, Mapping):
            raise ValueError(f"inventory.bodies[{index}] 必须是 mapping")
        label = f"inventory.bodies[{index}]"
        names.append(str(body.get("name", f"body_{index}")))
        vertices = body.get("vertices_raw")
        if not isinstance(vertices, list) or not vertices:
            raise ValueError(f"{label}.vertices_raw 必须是非空列表")
        bmin = [math.inf, math.inf, math.inf]
        bmax = [-math.inf, -math.inf, -math.inf]
        for v_index, raw_point in enumerate(vertices):
            point = _point3(raw_point, f"{label}.vertices_raw[{v_index}]")
            for axis in range(3):
                bmin[axis] = min(bmin[axis], point[axis])
                bmax[axis] = max(bmax[axis], point[axis])
                gmin[axis] = min(gmin[axis], point[axis])
                gmax[axis] = max(gmax[axis], point[axis])
        extents = [bmax[a] - bmin[a] for a in range(3)]
        if max(extents) <= 0.0:
            raise ValueError(f"{label} 包围盒退化（所有方向尺寸为 0）")
        positive = [e for e in extents if e > 1e-12]
        if not positive:
            raise ValueError(f"{label} 的包围盒尺寸均不大于 1e-12（退化几何），无法得到有效最小特征尺寸")
        min_body_extent_raw = min(min_body_extent_raw, min(positive))

        volume = body.get("volume_raw")
        if (
            volume is None
            or isinstance(volume, bool)
            or not isinstance(volume, (int, float))
            or not math.isfinite(float(volume))
            or float(volume) <= 0
        ):
            volume_seen = False
        else:
            total_volume_raw += float(volume)

        faces = body.get("faces")
        if isinstance(faces, list) and faces:
            for face in faces:
                if not isinstance(face, Mapping):
                    area_seen = False
                    break
                area = face.get("area_raw")
                if (
                    area is None
                    or isinstance(area, bool)
                    or not isinstance(area, (int, float))
                    or not math.isfinite(float(area))
                    or float(area) < 0
                ):
                    area_seen = False
                else:
                    total_area_raw += float(area)
        else:
            area_seen = False

    if not (math.isfinite(min_body_extent_raw) and min_body_extent_raw > 0):
        raise ValueError("无法从 inventory 得到有效的正的最小 body 特征尺寸")
    extent = tuple(gmax[a] - gmin[a] for a in range(3))
    diagonal_raw = math.sqrt(sum(e * e for e in extent))
    if not (math.isfinite(diagonal_raw) and diagonal_raw > 0):
        raise ValueError("inventory 包围盒对角线非正")
    return GeometrySummary(
        body_count=len(bodies),
        body_names=tuple(names),
        bbox_min_mm=tuple(gmin[a] * factor for a in range(3)),
        bbox_max_mm=tuple(gmax[a] * factor for a in range(3)),
        bbox_extent_mm=tuple(extent[a] * factor for a in range(3)),
        bbox_diagonal_mm=diagonal_raw * factor,
        min_body_extent_mm=min_body_extent_raw * factor,
        total_volume_mm3=(total_volume_raw * factor**3) if volume_seen else None,
        total_surface_area_mm2=(total_area_raw * factor**2) if area_seen else None,
        raw_length_unit=unit,
        raw_to_mm=factor,
    )


def validate_refinements_against_inventory(
    refinements: Sequence[Any], inventory: Mapping[str, Any]
) -> None:
    """Reject out-of-range body indices, unknown face ids and overlapping sizing.

    Must run before any ANSYS launch so a stale or mismatched inventory fails
    fast instead of silently binding sizing controls to the wrong entities.
    """
    if not isinstance(inventory, Mapping):
        raise ValueError("inventory 必须是 mapping")
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        raise ValueError("inventory 缺少非空 bodies，无法预检 refinements")
    body_count = len(bodies)
    known_face_ids: set[int] = set()
    for body in bodies:
        faces = body.get("faces") if isinstance(body, Mapping) else None
        if isinstance(faces, list):
            for face in faces:
                if isinstance(face, Mapping):
                    fid = face.get("id")
                    if not isinstance(fid, bool) and isinstance(fid, int):
                        known_face_ids.add(fid)
    seen_bodies: set[int] = set()
    seen_faces: set[int] = set()
    for index, refinement in enumerate(refinements):
        label = f"refinements[{index}]"
        if refinement.kind == "body":
            for bi in refinement.body_indices:
                if bi < 0 or bi >= body_count:
                    raise ValueError(
                        f"{label}.body_indices 含 {bi}，超出 inventory body 数量 {body_count}（0-based）"
                    )
                if bi in seen_bodies:
                    raise ValueError(f"{label} 与之前的局部控制重复选择 body {bi}；拒绝重叠 sizing 控制")
                seen_bodies.add(bi)
        elif refinement.kind == "face":
            for fid in refinement.face_ids:
                if fid not in known_face_ids:
                    raise ValueError(
                        f"{label}.face_ids 含 {fid}，但 inventory 中不存在该 face id（inventory 与模型不匹配或 ID 错误）"
                    )
                if fid in seen_faces:
                    raise ValueError(f"{label} 与之前的局部控制重复选择 face {fid}；拒绝重叠 sizing 控制")
                seen_faces.add(fid)
        else:  # pragma: no cover - RefinementPlan already validates
            raise ValueError(f"{label}.kind 非法: {refinement.kind!r}")


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_inventory_model_binding(inventory: Mapping[str, Any], model_sha256: str) -> dict[str, Any]:
    """Verify inventory-to-model integrity when the inventory carries a hash.

    Legacy inventories produced before this feature have no hash field; they
    are accepted but explicitly marked as unverified in the audit.  The
    provided model hash is normalized (strip/lower) as well, so surrounding
    whitespace or uppercase hex never causes a false mismatch.
    """
    if not isinstance(model_sha256, str) or not model_sha256.strip():
        raise ValueError(f"model_sha256 必须是非空字符串，实际 {model_sha256!r}")
    actual_hash = model_sha256.strip().lower()
    expected = None
    for key in ("model_sha256", "source_model_sha256"):
        value = inventory.get(key) if isinstance(inventory, Mapping) else None
        if isinstance(value, str) and value.strip():
            expected = value.strip().lower()
            break
    if expected is None:
        return {
            "bound": False,
            "verified": False,
            "model_sha256": actual_hash,
            "reason": "inventory 没有 model_sha256 字段（旧版盘点）；无法核对盘点与当前模型是否同一文件，请模型变更后重新盘点",
        }
    if expected != actual_hash:
        raise ValueError(
            "inventory.model_sha256 与当前模型文件 SHA-256 不一致："
            f"inventory={expected} model={actual_hash}；请对当前模型重新运行 inventory 后再生成网格"
        )
    return {"bound": True, "verified": True, "model_sha256": actual_hash, "reason": "inventory.model_sha256 与模型一致"}
