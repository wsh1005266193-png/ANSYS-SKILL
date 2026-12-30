"""Face feature grouping from an observed inventory (pure, offline, no I/O).

把盘点里的面按几何特征归成分组，供选择面组的界面与预选建议使用：

- ``outer``：每个实体沿包围盒六个方向（±x / ±y / ±z）的大外表面；
- ``hole``：圆柱面按「整圆面 / 同轴半圆合并」识别为连接孔，再按实体与半径归组；
- ``lap``：不同实体上位置与面积重合的平面（贴合 / 搭接面）；
- ``small``：其余细碎面（圆角、小球面、小平面等）。

旧格式盘点（面没有 ``surface_type``）降级：只按面积与质心方向分大外表面与细碎面，
结果标 ``degraded`` 并给出原因；不做连接孔与搭接面。
"""

from __future__ import annotations

import math
from typing import Any, Mapping

SCHEMA_VERSION = "1.0"

GROUP_CATEGORIES = ("outer", "hole", "lap", "small")

# 外表面：平面面积 >= 该实体最大平面面积的这个比例
_OUTER_AREA_FRACTION = 0.05
# 圆柱面质心距包围盒边界不足该比例（各轴分别算）→ 视为贴在棱/角上的圆角条，不算整圆孔
_BOUNDARY_FRACTION = 0.03
# 轴方向平行判定 |cos|
_PARALLEL_DOT = 0.98
# 同轴半圆柱的半径相对差
_RADIUS_REL_TOL = 0.02
# 同轴互补半圆柱：质心连线在垂直轴向的长度 / 半径 的允许区间
_HALF_HOLE_DISTANCE_RANGE = (1.0, 1.6)
# 搭接面：面积相对差、质心距离相对 sqrt(面积) 的比例
_LAP_AREA_REL_TOL = 0.05
_LAP_CENTROID_FRACTION = 0.05

_AXIS_NAMES = ("x", "y", "z")
_SLOT_ORDER = (("x", "-"), ("x", "+"), ("y", "-"), ("y", "+"), ("z", "-"), ("z", "+"))

DEGRADED_REASON = (
    "盘点缺少 surface_type（旧格式盘点），只能按面积与质心方向分大外表面；"
    "重新盘点后可获得连接孔与搭接面分组"
)


def _vec(value: Any) -> list[float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        vector = [float(value[0]), float(value[1]), float(value[2])]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(item) for item in vector):
        return None
    return vector


def _sub(a: list[float], b: list[float]) -> list[float]:
    return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]


def _dot(a: list[float], b: list[float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(a: list[float]) -> float:
    return math.sqrt(_dot(a, a))


def _unit(a: list[float]) -> list[float] | None:
    n = _norm(a)
    if not math.isfinite(n) or n <= 1e-12:
        return None
    return [a[0] / n, a[1] / n, a[2] / n]


def _bodies(inventory: Mapping[str, Any]) -> list[tuple[int, Mapping[str, Any]]]:
    raw = inventory.get("bodies") if isinstance(inventory, Mapping) else None
    if not isinstance(raw, list):
        return []
    bodies: list[tuple[int, Mapping[str, Any]]] = []
    for position, body in enumerate(raw):
        if not isinstance(body, Mapping):
            continue
        index = body.get("index")
        bodies.append((index if isinstance(index, int) and not isinstance(index, bool) else position, body))
    bodies.sort(key=lambda item: item[0])
    return bodies


def _faces_of(body: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    faces = body.get("faces")
    if not isinstance(faces, list):
        return []
    return [face for face in faces if isinstance(face, Mapping) and _face_id(face) is not None]


def _face_id(face: Mapping[str, Any]) -> int | None:
    value = face.get("id")
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _area(face: Mapping[str, Any]) -> float | None:
    value = face.get("area_raw")
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0.0 else None


def _radius(face: Mapping[str, Any]) -> float | None:
    value = face.get("radius_raw")
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) and result > 0.0 else None


def format_measure(value: float) -> str:
    """稳定的十进制数字文本：最多 3 位小数、去尾零、不使用科学计数法。

    用于 group_id / 建议名：避免 ``:g`` 在极大数值上丢有效数字导致碰撞或出现 ``1e+06``。
    """
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return text or "0"


def _surface_type(face: Mapping[str, Any]) -> str | None:
    value = face.get("surface_type")
    if isinstance(value, str) and value.strip():
        return value
    return None


def _is_plane(face: Mapping[str, Any]) -> bool:
    st = _surface_type(face)
    return st is not None and "surfaceplane" in st.lower()


def _is_cylinder(face: Mapping[str, Any]) -> bool:
    st = _surface_type(face)
    return st is not None and "surfacecylinder" in st.lower()


def _body_bbox(
    body: Mapping[str, Any], faces: list[Mapping[str, Any]]
) -> tuple[list[float], list[float]] | None:
    points: list[list[float]] = []
    vertices = body.get("vertices_raw")
    if isinstance(vertices, list):
        for vertex in vertices:
            vec = _vec(vertex)
            if vec is not None:
                points.append(vec)
    if not points:
        for face in faces:
            vec = _vec(face.get("centroid_raw"))
            if vec is not None:
                points.append(vec)
    if not points:
        return None
    mins = [min(p[i] for p in points) for i in range(3)]
    maxs = [max(p[i] for p in points) for i in range(3)]
    return mins, maxs


def _outer_slot(
    centroid: list[float], bbox: tuple[list[float], list[float]]
) -> tuple[str, str] | None:
    """面质心相对包围盒中心的最大偏移轴与方向 → 外表面槽位（'x'/'y'/'z' × '-'/'+'）。"""
    mins, maxs = bbox
    center = [(mins[i] + maxs[i]) / 2.0 for i in range(3)]
    best_axis: int | None = None
    best_rel = 0.0
    best_delta = 0.0
    for i in range(3):
        extent = maxs[i] - mins[i]
        if extent <= 1e-12:
            continue
        delta = centroid[i] - center[i]
        rel = abs(delta) / extent
        if rel > best_rel:
            best_axis, best_rel, best_delta = i, rel, delta
    if best_axis is None or best_rel <= 1e-9:
        return None
    return _AXIS_NAMES[best_axis], ("+" if best_delta >= 0 else "-")


def _near_boundary(centroid: list[float], bbox: tuple[list[float], list[float]]) -> bool:
    """质心是否贴着包围盒某个面（各轴上距最近端的距离不足该轴尺寸的 3%）。"""
    mins, maxs = bbox
    for i in range(3):
        extent = maxs[i] - mins[i]
        if extent <= 1e-12:
            continue
        tol = extent * _BOUNDARY_FRACTION
        if centroid[i] - mins[i] <= tol or maxs[i] - centroid[i] <= tol:
            return True
    return False


def _group(
    group_id: str,
    category: str,
    label: str,
    body_indices: list[int],
    faces: list[Mapping[str, Any]],
    **extra: Any,
) -> dict[str, Any]:
    face_ids = sorted({_face_id(face) for face in faces if _face_id(face) is not None})
    unique_faces: dict[int, Mapping[str, Any]] = {}
    for face in faces:
        face_id = _face_id(face)
        if face_id is not None and face_id not in unique_faces:
            unique_faces[face_id] = face
    area_total = sum(_area(face) or 0.0 for face in unique_faces.values())
    payload: dict[str, Any] = {
        "group_id": group_id,
        "category": category,
        "label": label,
        "body_indices": list(body_indices),
        "face_ids": face_ids,
        "face_count": len(face_ids),
        "area_raw_total": round(area_total, 6),
    }
    payload.update(extra)
    return payload


def _outer_and_leftover(
    body_label: str,
    body_index: int,
    faces: list[Mapping[str, Any]],
    bbox: tuple[list[float], list[float]] | None,
    *,
    area_threshold: float,
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    """按外表面槽位归组大面，返回 (outer 组列表, 未被任何组收录的面)。"""
    if bbox is None or not faces:
        return [], list(faces)
    slots: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for face in faces:
        centroid = _vec(face.get("centroid_raw"))
        area = _area(face)
        if centroid is None or area is None or area < area_threshold:
            continue
        slot = _outer_slot(centroid, bbox)
        if slot is None:
            continue
        slots.setdefault(slot, []).append(face)
    groups: list[dict[str, Any]] = []
    in_outer: set[int] = set()
    for axis, sign in _SLOT_ORDER:
        faces_in_slot = slots.get((axis, sign))
        if not faces_in_slot:
            continue
        faces_in_slot.sort(key=lambda f: _face_id(f) or 0)
        in_outer.update(_face_id(f) for f in faces_in_slot if _face_id(f) is not None)
        groups.append(
            _group(
                f"outer:b{body_index}:{axis}{sign}",
                "outer",
                f"{body_label} · {axis.upper()}{sign} 端外表面",
                [body_index],
                faces_in_slot,
            )
        )
    leftovers = [face for face in faces if _face_id(face) not in in_outer]
    return groups, leftovers


def _split_face_list(faces: list[Mapping[str, Any]]) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]]]:
    planes = [face for face in faces if _is_plane(face)]
    cylinders = [face for face in faces if _is_cylinder(face)]
    return planes, cylinders


def _cylinder_holes(
    cylinders: list[Mapping[str, Any]],
    bbox: tuple[list[float], list[float]] | None,
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    """识别连接孔：同轴互补半圆柱合并为一处孔，其余整圆圆柱面单独成孔。

    返回 (holes, unassigned_cylinders)；holes 元素为
    ``{"radius_raw", "center_raw", "face_ids", "hole_id"?}``。
    """
    parsed: list[dict[str, Any]] = []
    leftovers: list[Mapping[str, Any]] = []
    for face in cylinders:
        radius = _radius(face)
        centroid = _vec(face.get("centroid_raw"))
        axis = _vec(face.get("axis_direction_raw"))
        if radius is None or centroid is None or axis is None:
            leftovers.append(face)
            continue
        unit_axis = _unit(axis)
        if unit_axis is None:
            leftovers.append(face)
            continue
        parsed.append({"face": face, "radius": radius, "centroid": centroid, "axis": unit_axis})

    used: set[int] = set()
    holes: list[dict[str, Any]] = []

    # 同轴互补半圆柱：轴平行、半径相同、质心垂直轴向距离 ≈ (1.0~1.6)·r
    for i in range(len(parsed)):
        if i in used:
            continue
        cand_i = parsed[i]
        for j in range(i + 1, len(parsed)):
            if j in used:
                continue
            cand_j = parsed[j]
            if abs(_dot(cand_i["axis"], cand_j["axis"])) < _PARALLEL_DOT:
                continue
            r_i, r_j = cand_i["radius"], cand_j["radius"]
            if abs(r_i - r_j) > max(1e-9, _RADIUS_REL_TOL * max(r_i, r_j)):
                continue
            delta = _sub(cand_j["centroid"], cand_i["centroid"])
            along = _dot(delta, cand_i["axis"])
            perp = [delta[k] - along * cand_i["axis"][k] for k in range(3)]
            ratio = _norm(perp) / r_i
            low, high = _HALF_HOLE_DISTANCE_RANGE
            if low <= ratio <= high:
                center = [
                    round((cand_i["centroid"][k] + cand_j["centroid"][k]) / 2.0, 6)
                    for k in range(3)
                ]
                holes.append(
                    {
                        "radius_raw": r_i,
                        "center_raw": center,
                        "face_ids": sorted(
                            [_face_id(cand_i["face"]), _face_id(cand_j["face"])]
                        ),
                    }
                )
                used.update((i, j))
                break

    for k, cand in enumerate(parsed):
        if k in used:
            continue
        # 剩余单面圆柱：质心不贴边 → 整圆孔；贴边 → 圆角条，退回细碎
        if bbox is not None and _near_boundary(cand["centroid"], bbox):
            leftovers.append(cand["face"])
            continue
        holes.append(
            {
                "radius_raw": cand["radius"],
                "center_raw": [round(value, 6) for value in cand["centroid"]],
                "face_ids": [_face_id(cand["face"])],
            }
        )
    return holes, leftovers


def _hole_groups(
    body_index: int,
    body_label: str,
    cylinders: list[Mapping[str, Any]],
    bbox: tuple[list[float], list[float]] | None,
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    holes, leftovers = _cylinder_holes(cylinders, bbox)
    if not holes:
        return [], leftovers
    buckets: dict[float, list[dict[str, Any]]] = {}
    for hole in holes:
        key = round(hole["radius_raw"], 3)
        buckets.setdefault(key, []).append(hole)
    groups: list[dict[str, Any]] = []
    for radius in sorted(buckets):
        bucket = buckets[radius]
        face_ids = sorted({fid for hole in bucket for fid in hole["face_ids"]})
        diameter = 2.0 * radius
        groups.append(
            _group(
                f"hole:b{body_index}:r{format_measure(radius)}",
                "hole",
                f"{body_label} · Ø{format_measure(diameter)} 连接孔（{len(bucket)} 处 / {len(face_ids)} 个面）",
                [body_index],
                [face for face in cylinders if _face_id(face) in face_ids],
                hole_count=len(bucket),
                radius_raw=radius,
                holes=bucket,
            )
        )
    return groups, leftovers


def _lap_groups(
    bodies: list[tuple[int, Mapping[str, Any]]],
) -> tuple[list[dict[str, Any]], set[int]]:
    """不同实体上重合的平面（位置 + 面积吻合）→ 搭接面。"""
    plane_faces: list[tuple[int, Mapping[str, Any]]] = []
    for index, body in bodies:
        for face in _faces_of(body):
            if _is_plane(face) and _area(face) is not None and _vec(face.get("centroid_raw")) is not None:
                plane_faces.append((index, face))
    paired: dict[tuple[int, int], list[Mapping[str, Any]]] = {}
    paired_ids: set[int] = set()
    for i in range(len(plane_faces)):
        body_i, face_i = plane_faces[i]
        area_i = _area(face_i)
        center_i = _vec(face_i.get("centroid_raw"))
        if area_i is None or center_i is None:
            continue
        for j in range(i + 1, len(plane_faces)):
            body_j, face_j = plane_faces[j]
            if body_j == body_i:
                continue
            area_j = _area(face_j)
            center_j = _vec(face_j.get("centroid_raw"))
            if area_j is None or center_j is None:
                continue
            if abs(area_i - area_j) > _LAP_AREA_REL_TOL * max(area_i, area_j):
                continue
            distance = _norm(_sub(center_i, center_j))
            if distance > _LAP_CENTROID_FRACTION * math.sqrt(min(area_i, area_j)):
                continue
            key = (min(body_i, body_j), max(body_i, body_j))
            paired.setdefault(key, []).extend([face_i, face_j])
            paired_ids.update((_face_id(face_i), _face_id(face_j)))
    groups: list[dict[str, Any]] = []
    for low, high in sorted(paired):
        faces = paired[(low, high)]
        unique_ids = sorted({_face_id(face) for face in faces if _face_id(face) is not None})
        groups.append(
            _group(
                f"lap:b{low}-b{high}",
                "lap",
                f"实体 {low + 1} 与 实体 {high + 1} 搭接面（{len(unique_ids)} 个面）",
                [low, high],
                faces,
            )
        )
    return groups, paired_ids


def group_faces(
    inventory: Mapping[str, Any],
    *,
    outer_area_fraction: float = _OUTER_AREA_FRACTION,
) -> dict[str, Any]:
    """把盘点面分成功能分组，返回 ``{"schema_version", "degraded", "degraded_reason", "groups"}``。"""
    if not isinstance(inventory, Mapping):
        raise ValueError("inventory 必须是 JSON 对象")
    if not 0.0 < outer_area_fraction <= 1.0:
        raise ValueError("outer_area_fraction 必须在 (0, 1] 内")
    bodies = _bodies(inventory)
    seen_indices: set[int] = set()
    seen_face_ids: set[int] = set()
    for index, body in bodies:
        if index in seen_indices:
            raise ValueError(f"inventory body.index 重复: {index}")
        seen_indices.add(index)
        raw_faces = body.get("faces")
        if raw_faces is None:
            continue
        if not isinstance(raw_faces, list):
            raise ValueError(f"inventory body.faces 必须是列表: {raw_faces!r}")
        for face in raw_faces:
            if not isinstance(face, Mapping):
                continue
            face_id = _face_id(face)
            if face_id is None or face_id <= 0:
                raise ValueError(f"inventory face.id 必须为正整数: {face.get('id')!r}")
            if face_id in seen_face_ids:
                raise ValueError(f"inventory face.id 重复: {face_id}")
            seen_face_ids.add(face_id)
    has_types = any(
        _surface_type(face) is not None for _, body in bodies for face in _faces_of(body)
    )
    degraded = not has_types

    groups: list[dict[str, Any]] = []
    if degraded:
        for index, body in bodies:
            body_label = f"实体 {index + 1}"
            faces = _faces_of(body)
            bbox = _body_bbox(body, faces)
            max_area = max((_area(face) or 0.0 for face in faces), default=0.0)
            threshold = max_area * outer_area_fraction if max_area > 0 else math.inf
            outer, leftovers = _outer_and_leftover(
                body_label, index, faces, bbox, area_threshold=threshold
            )
            groups.extend(outer)
            if leftovers:
                groups.append(
                    _group(
                        f"small:b{index}",
                        "small",
                        f"{body_label} 细碎面（{len(leftovers)} 个面）",
                        [index],
                        leftovers,
                    )
                )
        return {
            "schema_version": SCHEMA_VERSION,
            "degraded": True,
            "degraded_reason": DEGRADED_REASON,
            "groups": groups,
        }

    lap_groups, lap_face_ids = _lap_groups(bodies)
    lap_ids_by_body: dict[int, set[int]] = {}
    for index, body in bodies:
        lap_ids_by_body[index] = {
            _face_id(face)
            for face in _faces_of(body)
            if _face_id(face) in lap_face_ids
        }

    body_groups: list[dict[str, Any]] = []
    for index, body in bodies:
        body_label = f"实体 {index + 1}"
        faces = _faces_of(body)
        if not faces:
            continue
        bbox = _body_bbox(body, faces)
        planes, cylinders = _split_face_list(faces)
        # 搭接面已归 lap 组，不再参与 outer（否则同一块面会在两组里重复计数）
        lap_ids = lap_ids_by_body.get(index, set())
        outer_planes = [face for face in planes if _face_id(face) not in lap_ids]
        # 混合盘点里没类型的面不进 outer/hole，直接留给 small
        max_plane_area = max((_area(face) or 0.0 for face in outer_planes), default=0.0)
        threshold = max_plane_area * outer_area_fraction if max_plane_area > 0 else math.inf
        outer, _outer_leftover = _outer_and_leftover(
            body_label, index, outer_planes, bbox, area_threshold=threshold
        )
        hole_groups, _hole_leftover = _hole_groups(index, body_label, cylinders, bbox)
        body_groups.extend(outer)
        body_groups.extend(hole_groups)

    covered: set[int] = set()
    for group in body_groups:
        covered.update(group["face_ids"])
    covered.update(lap_face_ids)
    for index, body in bodies:
        faces = _faces_of(body)
        leftovers = [face for face in faces if _face_id(face) not in covered]
        if leftovers:
            body_groups.append(
                _group(
                    f"small:b{index}",
                    "small",
                    f"实体 {index + 1} 细碎面（{len(leftovers)} 个面）",
                    [index],
                    leftovers,
                )
            )
    # outer / hole 来自每个实体循环，再补 lap 与 small：为稳定起见按类别排序
    ordered = (
        [g for g in body_groups if g["category"] == "outer"]
        + [g for g in body_groups if g["category"] == "hole"]
        + lap_groups
        + [g for g in body_groups if g["category"] == "small"]
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "degraded": False,
        "degraded_reason": None,
        "groups": ordered,
    }
