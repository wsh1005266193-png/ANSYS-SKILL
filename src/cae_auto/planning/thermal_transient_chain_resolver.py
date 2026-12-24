"""Contract-driven resolver for the pure-thermal ``steady_thermal -> transient_thermal`` chain.

The chain reuses the spatial boundary resolution of
:func:`cae_auto.planning.thermal_resolver.build_thermal_setup_from_case` on a
copy of the case with ``transient_thermal`` removed, then adds the transient
time controls/histories and builds :class:`ThermalTransientChainSetup`.

Scope enforced:

* workflow (when present) must be the linear ``steady_thermal -> transient_thermal``
  chain; a missing workflow is tolerated for direct/analysis_chain dispatch;
* ``transient_thermal.initial_temperature_C`` must be ``None`` because the
  steady-state thermal result supplies the transient initial temperature
  through the Workbench result link;
* exactly one fixed support, one active body, one heat source, one material
  with explicit/library k/cp/rho (or explicit model-default opt-in);
* spatial convection needs explicit targets/coefficient; remaining faces are
  insulated; boundary groups must be disjoint;
* the same spatial boundaries are applied to both analyses; time histories
  apply only to the transient analysis (the steady analysis uses the constant
  values).

Pure module: no I/O and no solver launch.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from cae_auto.ansys.thermal_transient_chain import ThermalTransientChainSetup
from cae_auto.ansys.transient_thermal import (
    TransientThermalHistoryPoint,
    TransientThermalMaterialOverride,
)
from cae_auto.contract.models import CaseSpec
from cae_auto.planning.static_resolver import SelectionAudit
from cae_auto.planning.thermal_resolver import (
    ThermalBoundaryConflict,
    ThermalMappingError,
    build_thermal_setup_from_case,
)
from cae_auto.planning.transient_thermal_resolver import (
    InvalidTransientThermalHistory,
    MissingTransientThermalMaterialProperties,
    UnsupportedTransientThermalScope,
    _history_from_contract,
    _material_assumption,
    _resolve_material_override,
)


class ThermalTransientChainMappingError(ValueError):
    """Base class for pure-thermal chain mapping errors."""


class MissingThermalTransientChainSpec(ThermalTransientChainMappingError):
    """Raised when the chain case lacks thermal / transient_thermal blocks."""


class MissingThermalTransientChainMaterialProperties(ThermalTransientChainMappingError):
    """Raised when the single chain material card lacks k/cp/rho."""


class UnsupportedThermalTransientChainScope(ThermalTransientChainMappingError):
    """Raised for inputs outside the verified pure-thermal chain scope."""


class ThermalTransientChainInitialTemperatureConflict(
    UnsupportedThermalTransientChainScope
):
    """Raised when initial_temperature_C is set for the chain (must be None)."""


class InvalidThermalTransientChainHistory(ThermalTransientChainMappingError):
    """Raised when a chain time history is invalid after model_copy."""


class ThermalTransientChainBoundaryConflict(UnsupportedThermalTransientChainScope):
    """Raised when one face receives two incompatible thermal boundaries."""


@dataclass(frozen=True)
class ResolvedThermalTransientChainCase:
    setup: ThermalTransientChainSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    thermal_source_kind: str
    material_mode: str
    body_volume_m3: float | None = None
    material_override: TransientThermalMaterialOverride | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "thermal_source_kind": self.thermal_source_kind,
            "material_mode": self.material_mode,
            "body_volume_m3": self.body_volume_m3,
            "material_override": (
                {
                    "label": self.material_override.label,
                    "density_kg_m3": self.material_override.density_kg_m3,
                    "thermal_conductivity_W_mK": self.material_override.thermal_conductivity_W_mK,
                    "specific_heat_J_kgK": self.material_override.specific_heat_J_kgK,
                }
                if self.material_override is not None
                else None
            ),
            "setup": self.setup.to_dict(),
        }


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _unsupported_fields(case: CaseSpec) -> list[str]:
    unsupported: list[str] = []
    if case.loads:
        unsupported.append(f"loads({len(case.loads)})")
    if case.gravity is not None:
        unsupported.append("gravity")
    if case.bolts:
        unsupported.append(f"bolts({len(case.bolts)})")
    if case.random_vibration is not None:
        unsupported.append("random_vibration")
    if case.shock is not None:
        unsupported.append("shock")
    if case.coupling is not None:
        unsupported.append(f"coupling({case.coupling!r})")
    if case.harmonic_response is not None:
        unsupported.append("harmonic_response")
    if case.transient_structural is not None:
        unsupported.append("transient_structural")
    if case.fatigue is not None:
        unsupported.append("fatigue")
    if case.topology_optimization is not None:
        unsupported.append("topology_optimization")
    if case.requested_metrics:
        unsupported.append(f"requested_metrics({len(case.requested_metrics)})")
    return unsupported


def _validate_workflow(case: CaseSpec, *, allow_model_default_material: bool = False) -> None:
    if case.workflow is None:
        return
    try:
        from cae_auto.planning.workflow import plan_workflow

        plan = plan_workflow(case, allow_model_default_material=allow_model_default_material)
    except Exception as exc:
        raise UnsupportedThermalTransientChainScope(
            f"workflow 不受支持: {exc}"
        ) from exc
    if tuple(plan.kinds) != ("steady_thermal", "transient_thermal") or plan.route != "steady_thermal_transient_thermal":
        raise UnsupportedThermalTransientChainScope(
            "纯热链只接受 workflow = steady_thermal -> transient_thermal；"
            f"收到 kinds={list(plan.kinds)!r} route={plan.route!r}"
        )


def build_thermal_transient_chain_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
    allow_model_default_material: bool = False,
    result_prefix: str = "thermal_transient_chain",
) -> ResolvedThermalTransientChainCase:
    """Validate a steady_thermal -> transient_thermal case and build the setup."""

    if not _is_finite_number(element_size_mm) or float(element_size_mm) <= 0.0:
        raise UnsupportedThermalTransientChainScope(
            f"element_size_mm 必须是有限正数，实际为 {element_size_mm!r}"
        )
    spec = case.transient_thermal
    if spec is None:
        raise MissingThermalTransientChainSpec(
            "case.transient_thermal 未提供；steady_thermal -> transient_thermal 链需要该时间控制块"
        )
    if case.thermal is None:
        raise MissingThermalTransientChainSpec(
            "case.thermal 未提供；纯热链需要共享的空间热边界（sources/ambient_C/convection_*）"
        )
    if spec.initial_temperature_C is not None:
        raise ThermalTransientChainInitialTemperatureConflict(
            "steady_thermal -> transient_thermal 链要求 transient_thermal.initial_temperature_C "
            "为 None（初始温度由稳态温度场经 Workbench 结果链传递）；"
            f"收到 {spec.initial_temperature_C!r}"
        )

    unsupported = _unsupported_fields(case)
    if unsupported:
        raise UnsupportedThermalTransientChainScope(
            "steady_thermal -> transient_thermal 纯热链不支持这些输入，不能静默忽略: "
            + ", ".join(unsupported)
        )
    if len(case.supports) != 1 or case.supports[0].type != "fixed":
        raise UnsupportedThermalTransientChainScope(
            f"纯热链要求恰好一个 fixed support 作为定温面；收到 {len(case.supports)} 个"
        )

    if not _is_finite_number(spec.end_time_s) or float(spec.end_time_s) <= 0.0:
        raise UnsupportedThermalTransientChainScope(
            f"transient_thermal.end_time_s 必须是有限正数，实际为 {spec.end_time_s!r}"
        )
    if not _is_finite_number(spec.time_step_s) or float(spec.time_step_s) <= 0.0:
        raise UnsupportedThermalTransientChainScope(
            f"transient_thermal.time_step_s 必须是有限正数，实际为 {spec.time_step_s!r}"
        )
    if float(spec.time_step_s) > float(spec.end_time_s):
        raise UnsupportedThermalTransientChainScope(
            f"transient_thermal.time_step_s={spec.time_step_s!r} 不能大于 "
            f"end_time_s={spec.end_time_s!r}"
        )

    try:
        material_override, material_mode = _resolve_material_override(
            case, allow_model_default_material=allow_model_default_material
        )
    except MissingTransientThermalMaterialProperties as exc:
        raise MissingThermalTransientChainMaterialProperties(str(exc)) from exc
    except UnsupportedTransientThermalScope as exc:
        raise UnsupportedThermalTransientChainScope(str(exc)) from exc

    _validate_workflow(case, allow_model_default_material=allow_model_default_material)

    spatial_case = case.model_copy(
        update={"transient_thermal": None, "workflow": None}
    )
    try:
        thermal_resolved = build_thermal_setup_from_case(
            spatial_case,
            inventory,
            element_size_mm=float(element_size_mm),
            result_prefix=result_prefix,
            allow_model_default_material=(material_override is None),
        )
    except ThermalBoundaryConflict as exc:
        raise ThermalTransientChainBoundaryConflict(f"热边界冲突: {exc}") from exc
    except ThermalMappingError as exc:
        raise UnsupportedThermalTransientChainScope(str(exc)) from exc
    thermal_setup = thermal_resolved.setup
    active_body_ids = tuple(int(item) for item in thermal_resolved.active_body_ids)
    if len(active_body_ids) != 1:
        raise UnsupportedThermalTransientChainScope(
            f"纯热链只支持单个活动体；收到活动体 {list(active_body_ids)}"
        )

    end_time_s = float(spec.end_time_s)
    try:
        source_history: tuple[TransientThermalHistoryPoint, ...] = _history_from_contract(
            "source_history",
            spec.source_history,
            end_time_s=end_time_s,
            reject_all_zero=True,
        )
        sink_temperature_history = _history_from_contract(
            "sink_temperature_history",
            spec.sink_temperature_history,
            end_time_s=end_time_s,
            lower_exclusive=-273.15,
        )
        convection_ambient_history = _history_from_contract(
            "convection_ambient_history",
            spec.convection_ambient_history,
            end_time_s=end_time_s,
            lower_exclusive=-273.15,
        )
        convection_coefficient_history = _history_from_contract(
            "convection_coefficient_history",
            spec.convection_coefficient_history,
            end_time_s=end_time_s,
            lower_exclusive=0.0,
        )
    except InvalidTransientThermalHistory as exc:
        raise InvalidThermalTransientChainHistory(str(exc)) from exc

    convection_enabled = (
        bool(thermal_setup.convection_face_ids)
        and thermal_setup.ambient_C is not None
        and thermal_setup.film_coefficient_W_m2K is not None
    )
    if convection_ambient_history and not convection_enabled:
        raise UnsupportedThermalTransientChainScope(
            "convection_ambient_history 需要启用对流边界（convection_targets + "
            "convection_W_m2K + ambient_C）"
        )
    if convection_coefficient_history and not convection_enabled:
        raise UnsupportedThermalTransientChainScope(
            "convection_coefficient_history 需要启用对流边界（convection_targets + "
            "convection_W_m2K + ambient_C）"
        )

    try:
        setup = ThermalTransientChainSetup(
            active_body_indices=active_body_ids,
            fixed_face_ids=tuple(int(x) for x in thermal_setup.temperature_face_ids),
            element_size_mm=float(element_size_mm),
            temperature_C=float(thermal_setup.temperature_C),
            heat_flow_face_ids=tuple(int(x) for x in thermal_setup.heat_flow_face_ids),
            heat_flow_W=thermal_setup.heat_flow_W,
            body_heat_power_W=thermal_setup.body_heat_power_W,
            body_volume_m3=thermal_setup.body_volume_m3,
            convection_face_ids=tuple(int(x) for x in thermal_setup.convection_face_ids),
            ambient_C=thermal_setup.ambient_C,
            film_coefficient_W_m2K=thermal_setup.film_coefficient_W_m2K,
            insulated_face_ids=tuple(int(x) for x in thermal_setup.insulated_face_ids),
            end_time_s=end_time_s,
            time_step_s=float(spec.time_step_s),
            source_history=source_history,
            sink_temperature_history=sink_temperature_history,
            convection_ambient_history=convection_ambient_history,
            convection_coefficient_history=convection_coefficient_history,
            material=material_override,
            suppress_inactive_bodies=True,
            result_prefix=result_prefix,
        )
        setup.validate()
    except ValueError as exc:
        raise UnsupportedThermalTransientChainScope(f"纯热链 setup 非法: {exc}") from exc

    material = case.materials[0]
    material_assumption = _material_assumption(
        material_mode, material_override, material.grade
    )
    time_assumption = (
        f"时间控制（仅 Transient Thermal）：end_time_s={setup.end_time_s:.12g} s，"
        f"time_step_s={setup.time_step_s:.12g} s；稳态分析使用常数空间边界值，"
        "瞬态分析冷却/加热时程可选，时间表按 Tabular Field 线性插值。"
    )
    notes: list[str] = []
    if source_history:
        notes.append("source_history（绝对总功率 W）仅施加于瞬态分析。")
    if sink_temperature_history:
        notes.append("sink_temperature_history（°C）仅施加于瞬态分析的定温面。")
    if convection_ambient_history:
        notes.append("convection_ambient_history（°C）仅施加于瞬态分析的对流环境。")
    if convection_coefficient_history:
        notes.append("convection_coefficient_history（W/(m²·K)）仅施加于瞬态分析的膜系数。")
    if notes:
        time_assumption += " " + " ".join(notes)

    assumptions: list[str] = [material_assumption, time_assumption]
    raw_material_props = case.materials[0].properties if case.materials else None
    unused_structural = [
        name
        for name in ("youngs_modulus_Pa", "poisson_ratio")
        if raw_material_props is not None
        and getattr(raw_material_props, name, None) is not None
    ]
    if unused_structural:
        assumptions.append(
            "material_unused_fields: 纯热分析不使用 "
            + ", ".join(unused_structural)
            + "，这些字段保留在材料卡中但不写入/不参与求解"
        )
    assumptions.extend(thermal_resolved.assumptions[1:])
    assumptions.append(
        "初始温度：Transient Thermal 不手写常数初始温度；由 Steady-State Thermal 结果经 "
        "Workbench 链接系统的 Transient Thermal InitialCondition.InitialEnvironment "
        "（NonUniform 初始温度）传入；setup/readback 校验该链接指向稳态分析且初温模式为 NonUniform。"
    )
    assumptions.append(
        "求解顺序：Steady-State Thermal 先求解并持久化，再经链接的 Transient Thermal "
        "读取稳态温度场作为初始温度并求解；两分析共享 Geometry/Engineering Data/Model/Mesh，"
        "瞬态不反馈稳态。"
    )
    assumptions.append(
        "范围：纯热链（稳态 → 瞬态），单活动体、单 fixed 定温面、单热源、单材料 k/cp/rho；"
        "无辐射、相变、温度相关物性、接触热阻、非线性材料、结构载荷。"
    )

    thermal_source_kind = "body" if setup.body_heat_power_W is not None else "face"
    return ResolvedThermalTransientChainCase(
        setup=setup,
        active_body_ids=active_body_ids,
        audits=tuple(thermal_resolved.audits),
        assumptions=tuple(assumptions),
        thermal_source_kind=thermal_source_kind,
        material_mode=material_mode,
        body_volume_m3=setup.body_volume_m3,
        material_override=material_override,
    )
