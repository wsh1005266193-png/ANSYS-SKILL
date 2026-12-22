"""Map an SRS shock contract onto the verified Modal → Response Spectrum prototype."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.modal_shock import ModalShockSetup, SRSPoint
from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.contract.models import CaseSpec, ShockSrsSpec
from cae_auto.materials import (
    MaterialLibraryError,
    material_library_has_grade,
    resolve_structural_material,
)
from cae_auto.planning.scope_guard import unsupported_top_level_fields
from cae_auto.planning.static_resolver import (
    MissingSelectionRule,
    SelectionAudit,
    SelectionResolutionError,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)


class ModalShockMappingError(ValueError):
    """Base error for SRS contract mapping."""


class MissingShockSpec(ModalShockMappingError):
    pass


class UnsupportedModalShockScope(ModalShockMappingError):
    pass


@dataclass(frozen=True)
class ResolvedModalShockCase:
    setup: ModalShockSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [a.to_dict() for a in self.audits],
            "assumptions": list(self.assumptions),
            "setup": asdict(self.setup),
        }


def _face_owners(inventory: dict[str, Any]) -> dict[int, int]:
    return {
        int(face["id"]): int(body["index"])
        for body in inventory["bodies"]
        for face in body.get("faces", [])
    }


def build_modal_shock_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    maximum_modes: int = 6,
    mode_combination: str = "CQC",
    result_prefix: str = "modal_shock",
) -> ResolvedModalShockCase:
    shock = case.shock
    if shock is None:
        raise MissingShockSpec("case.shock 未提供；本映射只处理 SRS 响应谱输入")
    if not isinstance(shock, ShockSrsSpec) or shock.kind != "srs":
        raise UnsupportedModalShockScope(
            f"当前统一流水线只接入 shock.kind='srs'；收到 kind={getattr(shock, 'kind', None)!r}"
        )
    unsupported = unsupported_top_level_fields(case, {"shock"})
    if unsupported:
        raise UnsupportedModalShockScope(
            "当前 SRS 映射不支持这些输入，不能静默忽略: " + ", ".join(unsupported)
        )
    if len(case.materials) != 1:
        raise UnsupportedModalShockScope("当前 SRS 原型只支持一个 materials 条目")
    material = case.materials[0]
    material_override: SingleMaterialOverride | None = None
    resolved_material = None
    if material.properties is not None or material_library_has_grade(material.grade):
        try:
            resolved_material = resolve_structural_material(material)
        except MaterialLibraryError as exc:
            raise UnsupportedModalShockScope(str(exc)) from exc
    if resolved_material is not None:
        props = resolved_material.properties
        unapplied = [
            name
            for name in (
                "thermal_conductivity_W_mK",
                "specific_heat_J_kgK",
                "yield_strength_Pa",
                "ultimate_strength_Pa",
            )
            if getattr(props, name) is not None
        ]
        if unapplied:
            raise UnsupportedModalShockScope(
                "SRS 只应用 E/nu/rho，不能静默忽略已给材料字段: " + ", ".join(unapplied)
            )
        stem = re.sub(r"[^A-Za-z0-9_]", "_", case.case_id)
        if not stem or not stem[0].isalnum():
            stem = "case_" + stem
        label = (
            material.grade
            if material.grade and material.grade.isascii() and 0 < len(material.grade) <= 64
            else stem[:59] + "_mat1"
        )
        material_override = SingleMaterialOverride(
            label=label,
            youngs_modulus_Pa=float(props.youngs_modulus_Pa),
            poisson_ratio=float(props.poisson_ratio),
            density_kg_m3=float(props.density_kg_m3),
        )
        material_override.validate()
    if len(case.supports) != 1 or case.supports[0].type != "fixed":
        raise UnsupportedModalShockScope("当前 SRS 映射只支持单个 fixed support")
    if shock.direction not in ("X", "Y", "Z"):
        raise UnsupportedModalShockScope(
            f"当前 Response Spectrum 原型仅支持全局正方向 X/Y/Z；收到 {shock.direction!r}"
        )
    if shock.damping_ratio is not None and not (0.0 < shock.damping_ratio < 1.0):
        raise UnsupportedModalShockScope("shock.damping_ratio 必须在 (0,1) 内")
    damping = 0.02 if shock.damping_ratio is None else float(shock.damping_ratio)

    active_bodies, body_audit = resolve_body_selector(case, material.target, inventory)
    if len(active_bodies) != 1:
        raise UnsupportedModalShockScope(
            f"当前 SRS 映射只支持单个活动体；{material.target!r} 解析到 {active_bodies}"
        )
    assert_active_bodies_not_suppressed(inventory, active_bodies, material.target)
    fixed_ids, fixed_audit = resolve_face_selector(case, case.supports[0].target, inventory)
    if not fixed_ids:
        raise SelectionResolutionError("SRS fixed support 未解析到面")
    owners = _face_owners(inventory)
    if any(owners.get(face_id) != active_bodies[0] for face_id in fixed_ids):
        raise SelectionResolutionError(
            f"固定面 {fixed_ids} 不全属于活动体 {active_bodies[0]}；抑制体上的约束尚未验证"
        )
    points: list[SRSPoint] = []
    for index, point in enumerate(shock.spectrum):
        if point.acceleration_g <= 0.0:
            raise UnsupportedModalShockScope(
                f"shock.spectrum[{index}].acceleration_g 必须 >0（当前 SRSPoint 原型要求正谱值）"
            )
        try:
            points.append(SRSPoint(frequency_hz=float(point.frequency_Hz), acceleration_g=float(point.acceleration_g)))
        except ValueError as exc:
            raise ModalShockMappingError(f"shock.spectrum[{index}] 非法: {exc}") from exc
    try:
        setup = ModalShockSetup(
            active_body_indices=tuple(active_bodies),
            fixed_face_ids=tuple(fixed_ids),
            srs_points=tuple(points),
            direction=shock.direction,
            element_size_mm=element_size_mm,
            damping_ratio=damping,
            mode_combination=mode_combination,
            maximum_modes=maximum_modes,
            result_prefix=result_prefix,
            material=material_override,
        )
        setup.validate()
    except ValueError as exc:
        raise ModalShockMappingError(f"SRS setup 非法: {exc}") from exc
    material_note = (
        "材料：保持导入模型默认材料不变；SRS 原型的 grade 仅作标识（未提供显式 E/nu/rho）"
        if material_override is None
        else (
            "材料：单材料原地覆盖 E=%.12g Pa, nu=%.12g, rho=%.12g kg/m^3 (label=%s)"
            % (
                material_override.youngs_modulus_Pa,
                material_override.poisson_ratio,
                material_override.density_kg_m3,
                material_override.label,
            )
        )
    )
    assumptions = (
        material_note,
        (
            f"阻尼：case.shock.damping_ratio={'默认 0.02' if shock.damping_ratio is None else damping}"
            f" -> Response Spectrum constant modal damping {damping}"
        ),
        f"谱：SRS {list((p.frequency_hz, p.acceleration_g) for p in points)}（单位 g），方向 {shock.direction}，组合 {mode_combination}，最大 {maximum_modes} 阶",
        "边界：仅模态基础激励响应谱；不含静力预应力/机械载荷/温度，不是冲击时程或损伤/疲劳寿命计算",
    )
    return ResolvedModalShockCase(
        setup=setup,
        active_body_ids=tuple(active_bodies),
        audits=(body_audit, fixed_audit),
        assumptions=assumptions,
    )
