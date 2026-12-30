"""Map a narrow coupled steady-thermal -> static case onto the verified prototype."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.thermal_structural import ThermalStructuralSetup
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import (
    classify_material_input,
    material_library_has_grade,
    unknown_grade_message,
)
from cae_auto.planning._common import face_owner
from cae_auto.planning.scope_guard import unsupported_top_level_fields
from cae_auto.planning.static_resolver import (
    SelectionAudit,
    SelectionResolutionError,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)


class CoupledThermalMappingError(ValueError):
    pass


class UnsupportedCoupledThermalScope(CoupledThermalMappingError):
    pass


@dataclass(frozen=True)
class ResolvedCoupledThermalCase:
    setup: ThermalStructuralSetup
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


def _face_owner(inventory: dict[str, Any]) -> dict[int, int]:
    return face_owner(inventory)


def build_coupled_thermal_structural_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
    allow_model_default_material: bool = False,
    result_prefix: str = "thermal_struct",
) -> ResolvedCoupledThermalCase:
    if case.coupling != "thermal_structural_one_way":
        raise UnsupportedCoupledThermalScope(
            "coupled_thermal_resolver 只处理 coupling='thermal_structural_one_way'"
        )
    unsupported = unsupported_top_level_fields(case, {"thermal", "coupling"})
    if unsupported:
        raise UnsupportedCoupledThermalScope(
            "热-结构耦合原型不支持机械载荷/动态/螺栓/指标请求；收到 " + ", ".join(unsupported)
        )
    thermal = case.thermal
    if thermal is None:
        raise UnsupportedCoupledThermalScope("coupling 需要 thermal 输入")
    if len(thermal.sources) != 1:
        raise UnsupportedCoupledThermalScope("热-结构原型当前只支持恰好一个面热流源")
    source = thermal.sources[0]
    if not source.target.startswith("face:"):
        raise UnsupportedCoupledThermalScope(
            "热-结构原型仅验证了面总热流源 heat_flow_face_ids；体发热功率耦合尚未实现"
        )
    if source.power_W <= 0.0:
        raise UnsupportedCoupledThermalScope("热-结构原型只支持正 heat flow W")
    if thermal.ambient_C is None:
        raise UnsupportedCoupledThermalScope("热-结构原型需要显式 thermal.ambient_C 作为定温端温度")
    if thermal.convection_targets or thermal.convection_W_m2K is not None:
        raise UnsupportedCoupledThermalScope("热-结构原型当前只支持侧面绝热，不支持对流边界")
    if len(case.materials) != 1:
        raise UnsupportedCoupledThermalScope("热-结构原型只支持单材料条目")
    material = case.materials[0]
    if material.properties is not None:
        raise UnsupportedCoupledThermalScope(
            "热-结构原型未接材料属性覆盖；请仅给牌号并显式允许模型默认材料，不能静默忽略给定属性"
        )
    if classify_material_input(material) == "unknown":
        raise UnsupportedCoupledThermalScope(
            unknown_grade_message(material.grade, target=str(material.target))
        )
    if material_library_has_grade(material.grade):
        raise UnsupportedCoupledThermalScope(
            f"材质库牌号 {material.grade!r} 已在 config/material_library.yaml 中登记，但热-结构原型未接入"
            "材料属性覆盖；不能静默回退到模型默认材料。请显式使用模型默认材料（grade 写成非库标识）"
            "或等待热-结构链接入材质库覆盖"
        )
    if not allow_model_default_material:
        raise UnsupportedCoupledThermalScope(
            "热-结构原型将使用导入模型默认材料，需显式 allow_model_default_material=True"
        )
    if len(case.supports) != 1 or case.supports[0].type != "fixed":
        raise UnsupportedCoupledThermalScope("热-结构原型要求恰好一个 fixed support")

    active_bodies, body_audit = resolve_body_selector(case, material.target, inventory)
    if len(active_bodies) != 1:
        raise UnsupportedCoupledThermalScope(
            f"热-结构原型只支持单活动体；{material.target!r} -> {active_bodies}"
        )
    assert_active_bodies_not_suppressed(inventory, active_bodies, material.target)
    fixed_ids, sink_audit = resolve_face_selector(case, case.supports[0].target, inventory)
    heat_ids, heat_audit = resolve_face_selector(case, source.target, inventory)
    owners = _face_owner(inventory)
    if any(owners.get(i) != active_bodies[0] for i in list(fixed_ids) + list(heat_ids)):
        raise SelectionResolutionError("热-结构原型边界必须全部位于活动体上")
    overlap = sorted(set(fixed_ids) & set(heat_ids))
    if overlap:
        raise UnsupportedCoupledThermalScope(f"fixed temperature 与 heat flow 面重叠: {overlap}")
    active_faces = sorted(i for i, owner in owners.items() if owner == active_bodies[0])
    insulated = tuple(i for i in active_faces if i not in set(fixed_ids) | set(heat_ids))
    setup = ThermalStructuralSetup(
        active_body_indices=tuple(active_bodies),
        temperature_face_ids=tuple(fixed_ids),
        temperature_C=float(thermal.ambient_C),
        heat_flow_face_ids=tuple(heat_ids),
        heat_flow_W=float(source.power_W),
        fixed_face_ids=tuple(fixed_ids),
        insulated_face_ids=insulated,
        element_size_mm=element_size_mm,
        reference_temperature_C=float(thermal.ambient_C),
        result_prefix=result_prefix,
    )
    assumptions = (
        "热-结构单向稳态耦合：固定温度端同时作为静力固定支撑；热应变参考温度等于该温度。",
        "材料：模型默认材料未覆盖（E/nu/alpha/k 读取默认，grade 仅标签）；未验证自定义材料属性。",
        "边界：只验证一个面定温 + 一个面总热流，其余活动体面绝热；无机械载荷、重力、对流、辐射、接触热阻。",
        "求解顺序：Steady-State Thermal 结果传递为 Static Structural Imported Body Temperature，再由结构求解读取热膨胀位移/应力。",
    )
    return ResolvedCoupledThermalCase(
        setup=setup,
        active_body_ids=tuple(active_bodies),
        audits=(body_audit, sink_audit, heat_audit),
        assumptions=assumptions,
    )
