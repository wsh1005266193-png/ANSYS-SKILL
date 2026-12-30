"""planning 层共享的纯函数辅助实现。

这些函数只依赖契约对象属性或普通 dict/list，不导入任何 ansys 重模块，
避免与 resolver 之间产生循环导入。
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from cae_auto._utils import is_finite_number, is_int
from cae_auto.planning.errors import SelectionResolutionError


def material_label(
    case_id: str, grade: object, *, reject_unstripped: bool = False
) -> str:
    """生成不超过 64 字符的 ASCII 材料标签。

    ``reject_unstripped`` 保留 shared_model / transient_thermal 对首尾空白的
    更严格拒绝语义。
    """
    if reject_unstripped:
        valid = (
            isinstance(grade, str)
            and grade.isascii()
            and 1 <= len(grade) <= 64
            and grade == grade.strip()
        )
    else:
        valid = bool(grade) and grade.isascii() and 0 < len(grade) <= 64
    if valid:
        return grade  # type: ignore[return-value]
    stem = re.sub(r"[^A-Za-z0-9_]", "_", case_id)
    if not stem or not stem[0].isalnum():
        stem = "case_" + stem
    return stem[:59] + "_mat1"


def default_result_prefix(case_id: str, prefix: str) -> str:
    """按前缀生成清洗后的结果前缀（最多 64 字符）。"""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", case_id).strip("_")
    if not cleaned:
        cleaned = "case"
    return f"{prefix}_{cleaned}"[:64]


def face_owner_indices(
    inventory: dict[str, Any],
    *,
    missing_bodies_ok: bool = False,
    coerce_index_first: bool = True,
) -> dict[int, int]:
    """把面 ID 映射到所属 body index。

    两个开关保留历史模块在缺失 ``bodies`` 键及 ``index`` 转换时机上的差异。
    """
    owners: dict[int, int] = {}
    bodies = (
        inventory.get("bodies", [])
        if missing_bodies_ok
        else inventory["bodies"]
    )
    for body in bodies:
        if coerce_index_first:
            index = int(body["index"])
            for face in body.get("faces", []):
                owners[int(face["id"])] = index
        else:
            raw_index = body["index"]
            for face in body.get("faces", []):
                owners[int(face["id"])] = int(raw_index)
    return owners


def face_owner(
    inventory: dict[str, Any],
    *,
    missing_bodies_ok: bool = False,
    tolerant: bool = False,
) -> dict[int, int]:
    """严格/容错两套语义的面归属映射（保留 shared_model 的容错路径）。"""
    owners: dict[int, int] = {}
    if tolerant:
        for body in inventory.get("bodies", []) or []:
            if not isinstance(body, dict):
                continue
            for face in body.get("faces", []) or []:
                if not isinstance(face, dict):
                    continue
                try:
                    owners[int(face["id"])] = int(body["index"])
                except Exception:
                    continue
        return owners
    bodies = (
        inventory.get("bodies", [])
        if missing_bodies_ok
        else inventory["bodies"]
    )
    for body in bodies:
        for face in body.get("faces", []):
            if missing_bodies_ok:
                owners[int(face["id"])] = int(body["index"])
            else:
                # 保留 coupled_thermal 旧 dict comprehension 的 key-first 求值顺序。
                face_id = int(face["id"])
                owners[face_id] = int(body["index"])
    return owners


def assert_faces_on_active_bodies(
    face_ids: tuple[int, ...] | list[int],
    active_body_ids: tuple[int, ...] | list[int],
    inventory: dict[str, Any],
    selector: str,
    *,
    missing_bodies_ok: bool = False,
    tolerant: bool = False,
    reject_bool_ids: bool = False,
) -> None:
    """拒绝选中未激活/不存在实体上的面（保留三种历史遍历边界）。"""
    owners: dict[Any, Any] = {}
    if tolerant:
        for body in inventory.get("bodies", []) or []:
            if not isinstance(body, dict):
                continue
            for face in body.get("faces", []) or []:
                if not isinstance(face, dict):
                    continue
                face_id = face.get("id")
                if isinstance(face_id, int) and not (
                    reject_bool_ids and isinstance(face_id, bool)
                ):
                    owners[face_id] = body.get("index")
    elif missing_bodies_ok:
        for body in inventory.get("bodies", []):
            for face in body.get("faces", []):
                face_id = face.get("id")
                if isinstance(face_id, int) and not (
                    reject_bool_ids and isinstance(face_id, bool)
                ):
                    owners[face_id] = body.get("index")
    else:
        for body in inventory["bodies"]:
            for face in body.get("faces", []):
                owners[face["id"]] = body["index"]
    active = set(active_body_ids)
    foreign = [face_id for face_id in face_ids if owners.get(face_id) not in active]
    if foreign:
        raise SelectionResolutionError(
            f"{selector} 选中了未激活实体上的面: {foreign}；active_bodies={sorted(active)}"
        )


def assert_faces_on_active(
    face_ids: tuple[int, ...] | list[int],
    active_ids: tuple[int, ...],
    inventory: dict[str, Any],
    selector: str,
    *,
    error_cls: type[Exception],
    owners: dict[int, int] | None = None,
    missing_bodies_ok: bool = False,
    tolerant: bool = False,
) -> None:
    """按给定归属表校验面均属于活动体；异常类型由调用方保留。"""
    if owners is None:
        owners = face_owner(
            inventory,
            missing_bodies_ok=missing_bodies_ok,
            tolerant=tolerant,
        )
    active = set(active_ids)
    foreign = [face_id for face_id in face_ids if owners.get(face_id) not in active]
    if foreign:
        raise error_cls(
            f"{selector} 选中了未激活实体上的面/不存在的面: {foreign}；active_bodies={sorted(active)}"
        )


def load_summary(static_setup: Any) -> str:
    """Pre-stressed 系列共享的 static setup 载荷摘要。"""
    parts: list[str] = []
    if static_setup.gravity is not None:
        parts.append(
            "gravity="
            f"{list(static_setup.gravity.acceleration_vector_m_s2())} m/s^2"
        )
    if static_setup.forces:
        parts.append(f"forces={len(static_setup.forces)}")
    if static_setup.pressures:
        parts.append(f"pressures={len(static_setup.pressures)}")
    return ", ".join(parts) if parts else "none"


def unsupported_case_fields(
    case: Any,
    *,
    order: Iterable[str],
    coupling: str = "plain",
    workflow_text: str = "workflow",
) -> list[str]:
    """按调用方给定顺序生成未消费顶层字段列表（保留各 resolver 文案）。

    ``coupling`` 保留历史三种写法：``plain`` -> ``coupling``、
    ``equals`` -> ``coupling=...``、``parens`` -> ``coupling(...)``。
    """
    unsupported: list[str] = []
    for field in order:
        if field == "loads":
            if case.loads:
                unsupported.append(f"loads({len(case.loads)})")
        elif field == "gravity":
            if case.gravity is not None:
                unsupported.append("gravity")
        elif field == "bolts":
            if case.bolts:
                unsupported.append(f"bolts({len(case.bolts)})")
        elif field in (
            "thermal",
            "transient_thermal",
            "random_vibration",
            "shock",
            "harmonic_response",
            "transient_structural",
            "fatigue",
            "topology_optimization",
        ):
            if getattr(case, field) is not None:
                unsupported.append(field)
        elif field == "coupling":
            if case.coupling is not None:
                if coupling == "plain":
                    unsupported.append("coupling")
                elif coupling == "equals":
                    unsupported.append(f"coupling={case.coupling!r}")
                elif coupling == "parens":
                    unsupported.append(f"coupling({case.coupling!r})")
                else:
                    raise ValueError(f"unknown coupling format: {coupling!r}")
        elif field == "workflow":
            if case.workflow is not None:
                unsupported.append(workflow_text)
        elif field == "requested_metrics":
            if case.requested_metrics:
                unsupported.append(f"requested_metrics({len(case.requested_metrics)})")
        else:
            raise ValueError(f"unknown unsupported field key: {field!r}")
    return unsupported


def dedupe_audits(audits: list[Any]) -> tuple[Any, ...]:
    """按 (selector, mode, resolved_ids) 去重 SelectionAudit，保留首次出现顺序。"""
    seen: set[tuple[Any, ...]] = set()
    out: list[Any] = []
    for audit in audits:
        key = (audit.selector, audit.mode, audit.resolved_ids)
        if key in seen:
            continue
        seen.add(key)
        out.append(audit)
    return tuple(out)


# 直接暴露共享的数值校验，供 planning 旧模块 re-export。
__all__ = [
    "assert_faces_on_active",
    "assert_faces_on_active_bodies",
    "dedupe_audits",
    "default_result_prefix",
    "face_owner",
    "face_owner_indices",
    "is_finite_number",
    "is_int",
    "load_summary",
    "material_label",
    "unsupported_case_fields",
]
