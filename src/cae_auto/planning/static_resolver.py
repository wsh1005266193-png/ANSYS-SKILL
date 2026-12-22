"""Resolve contract selectors against a Mechanical geometry inventory.

Only a deliberately narrow static scope is accepted here. Anything not yet
verified is rejected explicitly rather than silently ignored.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.mechanical_static import MechanicalStaticSetup, SingleMaterialOverride
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    BodyIdsRule,
    BodyNameRule,
    CaseSpec,
    FaceIdsRule,
    SelectionRule,
)
from cae_auto.materials import MaterialLibraryError, resolve_structural_material
from cae_auto.planning.scope_guard import unsupported_top_level_fields


class StaticMappingError(ValueError):
    """Base class for contract-to-static-solver mapping errors."""


class MissingSelectionRule(StaticMappingError):
    pass


class SelectionResolutionError(StaticMappingError):
    pass


class UnsupportedStaticScope(StaticMappingError):
    pass


class MissingExplicitMaterialProperties(StaticMappingError):
    pass


@dataclass(frozen=True)
class SelectionAudit:
    selector: str
    mode: str
    resolved_ids: tuple[int, ...]
    candidate_count: int
    detail: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["resolved_ids"] = list(self.resolved_ids)
        return data


@dataclass(frozen=True)
class ResolvedStaticCase:
    setup: MechanicalStaticSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]


def _static_material_label(case: CaseSpec) -> str:
    """Return an ASCII label of at most 64 characters for the material override."""
    grade = case.materials[0].grade
    if grade and grade.isascii() and 1 <= len(grade) <= 64:
        return grade
    stem = re.sub(r"[^A-Za-z0-9_]", "_", case.case_id)
    if not stem or not stem[0].isalnum():
        stem = "case_" + stem
    return stem[:59] + "_mat1"


def _assert_faces_on_active_bodies(
    face_ids: tuple[int, ...] | list[int],
    active_body_ids: tuple[int, ...] | list[int],
    inventory: dict[str, Any],
    selector: str,
) -> None:
    """Reject selections on suppressed/non-active bodies instead of letting Mechanical drop them."""
    owners: dict[int, int] = {}
    for body in inventory.get("bodies", []) or []:
        if not isinstance(body, dict):
            continue
        for face in body.get("faces", []) or []:
            if isinstance(face, dict) and isinstance(face.get("id"), int):
                owners[face["id"]] = body.get("index")
    active = set(active_body_ids)
    foreign = [face_id for face_id in face_ids if owners.get(face_id) not in active]
    if foreign:
        raise SelectionResolutionError(
            f"{selector} 选中了未激活实体上的面: {foreign}；active_bodies={sorted(active)}"
        )


def assert_active_bodies_not_suppressed(
    inventory: dict[str, Any],
    active_body_ids: tuple[int, ...] | list[int],
    selector: str,
) -> None:
    """Reject an active body that the inventory already marks as suppressed.

    The generated solver scripts suppress the *inactive* bodies and never
    unsuppress a body selected as active; if such a body were already
    suppressed in the imported model, every load/constraint on it could be
    silently ignored by Mechanical.
    """
    by_index: dict[int, dict[str, Any]] = {}
    for body in inventory.get("bodies", []) or []:
        if isinstance(body, dict) and isinstance(body.get("index"), int):
            by_index[body["index"]] = body
    suppressed = [
        int(index)
        for index in active_body_ids
        if bool(by_index.get(index, {}).get("suppressed", False))
    ]
    if suppressed:
        raise SelectionResolutionError(
            f"{selector} 选中的活动体在 inventory 中标记为 suppressed: {sorted(suppressed)}；"
            "抑制体上的载荷/约束会被 Mechanical 忽略，当前不支持直接以抑制体作为活动体"
        )


def _index_inventory(inventory: dict[str, Any]) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    if inventory.get("schema_version") != "1.0" or not isinstance(inventory.get("bodies"), list):
        raise SelectionResolutionError("inventory 必须为 schema_version=1.0 且含 bodies")
    bodies: dict[int, dict[str, Any]] = {}
    faces: dict[int, dict[str, Any]] = {}
    for body in inventory["bodies"]:
        index = body.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            raise SelectionResolutionError(f"inventory body.index 非法: {index!r}")
        if index in bodies:
            raise SelectionResolutionError(f"inventory body.index 重复: {index}")
        bodies[index] = body
        for face in body.get("faces", []):
            face_id = face.get("id")
            if not isinstance(face_id, int) or isinstance(face_id, bool) or face_id <= 0:
                raise SelectionResolutionError(f"inventory face.id 非法: {face_id!r}")
            if face_id in faces:
                raise SelectionResolutionError(f"inventory face.id 重复: {face_id}")
            record = dict(face)
            record["body_index"] = index
            faces[face_id] = record
    if not bodies:
        raise SelectionResolutionError("inventory 没有实体")
    return bodies, faces


def _resolve_body_rule(rule: SelectionRule, inventory: dict[str, Any]) -> tuple[list[int], SelectionAudit]:
    bodies, _faces = _index_inventory(inventory)
    if isinstance(rule, BodyIdsRule):
        missing = [item for item in rule.ids if item not in bodies]
        if missing:
            raise SelectionResolutionError(f"body_ids 不存在: {missing}")
        ids = sorted(rule.ids)
        return ids, SelectionAudit("", rule.mode, tuple(ids), len(bodies), {"requested": rule.ids})
    if isinstance(rule, BodyNameRule):
        wanted = set(rule.names)
        ids = sorted(index for index, body in bodies.items() if body.get("name") in wanted)
        found_names = {bodies[index].get("name") for index in ids}
        missing_names = sorted(wanted - found_names)
        if missing_names:
            raise SelectionResolutionError(f"body_name 未匹配到实体: {missing_names}")
        return ids, SelectionAudit("", rule.mode, tuple(ids), len(bodies), {"requested_names": rule.names})
    raise SelectionResolutionError(f"material/target 选择了不适用于实体的规则: {rule.mode}")


def _resolve_face_rule(rule: SelectionRule, inventory: dict[str, Any]) -> tuple[list[int], SelectionAudit]:
    bodies, faces = _index_inventory(inventory)
    if isinstance(rule, FaceIdsRule):
        missing = [item for item in rule.ids if item not in faces]
        if missing:
            raise SelectionResolutionError(f"face_ids 不存在: {missing}")
        ids = sorted(rule.ids)
        return ids, SelectionAudit("", rule.mode, tuple(ids), len(faces), {"requested": rule.ids})
    if isinstance(rule, BodyExtremeCentroidRule):
        missing_bodies = [item for item in rule.bodies if item not in bodies]
        if missing_bodies:
            raise SelectionResolutionError(f"selector bodies 不存在: {missing_bodies}")
        axis_index = "XYZ".index(rule.axis)
        candidates: list[tuple[int, float, float | None]] = []
        for face_id, face in faces.items():
            if face["body_index"] not in rule.bodies:
                continue
            centroid = face.get("centroid_raw")
            if not isinstance(centroid, list) or len(centroid) != 3 or not all(isinstance(v, (int, float)) for v in centroid):
                continue
            area = face.get("area_raw") if isinstance(face.get("area_raw"), (int, float)) else None
            if rule.min_area_raw is not None and (area is None or area < rule.min_area_raw):
                continue
            candidates.append((face_id, float(centroid[axis_index]), float(area) if area is not None else None))
        if not candidates:
            raise SelectionResolutionError(f"extreme_centroid 无候选面: {rule}")
        extreme = min(value for _, value, _ in candidates) if rule.side == "min" else max(
            value for _, value, _ in candidates
        )
        chosen = sorted(
            [(face_id, value, area) for face_id, value, area in candidates if abs(value - extreme) <= rule.tolerance_raw],
            key=lambda item: item[0],
        )
        if not chosen:
            raise SelectionResolutionError("extreme_centroid 未选中任何面")
        ids = [item[0] for item in chosen]
        detail = {
            "bodies": rule.bodies,
            "axis": rule.axis,
            "side": rule.side,
            "extreme_raw": extreme,
            "tolerance_raw": rule.tolerance_raw,
            "selected": [{"face_id": item[0], "coordinate_raw": item[1], "area_raw": item[2]} for item in chosen],
        }
        return ids, SelectionAudit("", rule.mode, tuple(ids), len(candidates), detail)
    raise SelectionResolutionError(f"face target 选择了不适用于面的规则: {rule.mode}")


def _require_rule(case: CaseSpec, selector: str) -> SelectionRule:
    rule = case.selection_rules.get(selector)
    if rule is None:
        raise MissingSelectionRule(f"未给 {selector} 配置 selection_rules；不能猜测几何")
    return rule


def resolve_body_selector(case: CaseSpec, selector: str, inventory: dict[str, Any]) -> tuple[list[int], SelectionAudit]:
    rule = _require_rule(case, selector)
    ids, audit = _resolve_body_rule(rule, inventory)
    return ids, SelectionAudit(selector, audit.mode, audit.resolved_ids, audit.candidate_count, audit.detail)


def resolve_face_selector(case: CaseSpec, selector: str, inventory: dict[str, Any]) -> tuple[list[int], SelectionAudit]:
    rule = _require_rule(case, selector)
    ids, audit = _resolve_face_rule(rule, inventory)
    return ids, SelectionAudit(selector, audit.mode, audit.resolved_ids, audit.candidate_count, audit.detail)


def build_static_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    result_prefix: str = "static",
) -> ResolvedStaticCase:
    """Map only the verified static scope; fail explicitly on everything else."""
    unsupported = unsupported_top_level_fields(case, {"loads"})
    if unsupported:
        raise UnsupportedStaticScope(
            "当前已验证的静力映射不支持这些输入，不能静默忽略: " + ", ".join(unsupported)
        )
    if len(case.materials) != 1:
        raise UnsupportedStaticScope(
            f"当前只支持单材料；收到 {len(case.materials)} 个 materials 条目，多材料导入尚未验证"
        )
    material = case.materials[0]
    try:
        resolved_material = resolve_structural_material(material)
    except MaterialLibraryError as exc:
        raise MissingExplicitMaterialProperties(str(exc)) from exc
    props = resolved_material.properties
    active_bodies, body_audit = resolve_body_selector(case, material.target, inventory)
    if not active_bodies:
        raise SelectionResolutionError(f"{material.target} 未解析到任何实体")
    assert_active_bodies_not_suppressed(inventory, active_bodies, material.target)

    if len(case.supports) != 1:
        raise UnsupportedStaticScope("当前只支持一个固定支撑条目")
    fixed_ids, fixed_audit = resolve_face_selector(case, case.supports[0].target, inventory)
    _assert_faces_on_active_bodies(fixed_ids, active_bodies, inventory, case.supports[0].target)

    if len(case.loads) != 1 or case.loads[0].type != "force":
        raise UnsupportedStaticScope("当前静力映射只支持单个 force 载荷；pressure/moment/多载荷尚未实现")
    load = case.loads[0]
    assert load.type == "force"
    force_ids, force_audit = resolve_face_selector(case, load.target, inventory)
    _assert_faces_on_active_bodies(force_ids, active_bodies, inventory, load.target)

    label = _static_material_label(case)
    override = SingleMaterialOverride(
        label=label,
        youngs_modulus_Pa=props.youngs_modulus_Pa,
        poisson_ratio=props.poisson_ratio,
        density_kg_m3=props.density_kg_m3,
    )
    override.validate()
    setup = MechanicalStaticSetup(
        active_body_indices=tuple(active_bodies),
        fixed_face_ids=tuple(fixed_ids),
        force_face_ids=tuple(force_ids),
        force_vector_N=load.vector_N,
        element_size_mm=element_size_mm,
        result_prefix=result_prefix,
        material=override,
    )
    setup.validate()
    return ResolvedStaticCase(
        setup=setup,
        active_body_ids=tuple(active_bodies),
        audits=(body_audit, fixed_audit, force_audit),
    )
