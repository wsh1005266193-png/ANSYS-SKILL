"""Workflow planning for declarative multi-stage analysis chains.

Supported v0.7.0 topology is a single linear chain selected from the routes in
``_SUPPORTED_CHAINS`` (v0.6.0 baseline: static_structural -> modal ->
random_vibration; v0.7.0 adds modal-only/prestressed combinations, thermal ->
static, static -> fatigue and static -> topology).  Parallel branches, DAG
shapes and un-routed combinations are rejected.

The planner is pure: it performs no I/O and never launches a solver.  Every
unsupported shape or un-routed top-level input is rejected explicitly so that
mixed physics can never be silently dropped.  Field-level scope checks that do
not need the geometry inventory are performed here as well, so an input that is
provably outside a chain's scope is rejected by ``plan``/``preview`` rather
than only after the inventory is loaded.  The physical link semantics are
implemented by the workflow resolver and the Mechanical script generator.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from cae_auto.contract.models import (
    CaseSpec,
    FatigueSpec,
    HarmonicResponseSpec,
    ShockSrsSpec,
    TransientStructuralSpec,
    WorkflowStep,
)
from cae_auto.materials import MaterialLibraryError, resolve_structural_material

ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION = "static_prestressed_modal_random_vibration"
ROUTE_PRESTRESSED_MODAL = "static_prestressed_modal"

_SUPPORTED_CHAINS: dict[tuple[str, ...], str] = {
    ("static_structural", "modal"): ROUTE_PRESTRESSED_MODAL,
    ("static_structural", "modal", "random_vibration"): (
        ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    ),
    ("modal", "random_vibration"): "random_vibration",
    ("modal", "response_spectrum_srs"): "response_spectrum_srs",
    ("steady_thermal", "static_structural"): "thermal_static_chain",
    ("static_structural", "fatigue"): "static_fatigue",
    ("modal", "harmonic_response"): "harmonic_response",
    ("modal", "transient_structural"): "transient_structural",
    ("static_structural", "topology_optimization"): "static_topology_optimization",
}
SUPPORTED_ROUTES = tuple(_SUPPORTED_CHAINS.values())


class UnsupportedWorkflow(ValueError):
    """The declared workflow is outside the verified route set."""


def _validated_block(value: object, model: type, label: str) -> object:
    """Return a typed block, re-validating raw dicts left by ``model_copy(update=...)``."""
    if isinstance(value, model):
        return value
    if isinstance(value, dict):
        try:
            return model.model_validate(value)
        except Exception as exc:
            raise UnsupportedWorkflow(f"{label} 字段非法: {exc}") from exc
    raise UnsupportedWorkflow(f"{label} 类型非法: {type(value).__name__}")


@dataclass(frozen=True)
class WorkflowPlan:
    """Topologically ordered workflow plus its dispatch route."""

    route: str
    steps: tuple[WorkflowStep, ...]

    @property
    def kinds(self) -> tuple[str, ...]:
        return tuple(step.kind for step in self.steps)

    def to_dict(self) -> dict[str, object]:
        return {
            "route": self.route,
            "steps": [
                {
                    "id": step.id,
                    "kind": step.kind,
                    "depends_on": list(step.depends_on),
                }
                for step in self.steps
            ],
        }


def _topological_order(case: CaseSpec) -> list[WorkflowStep]:
    steps = case.workflow
    if steps is None:
        raise UnsupportedWorkflow("case 未提供 workflow")
    by_id = {step.id: step for step in steps}
    remaining = {step.id: set(step.depends_on) for step in steps}
    ordered: list[WorkflowStep] = []
    while remaining:
        ready = [sid for sid, deps in remaining.items() if not deps]
        if not ready:  # contract validator already rejects cycles
            raise UnsupportedWorkflow("workflow 存在循环依赖")
        if len(ready) > 1:
            raise UnsupportedWorkflow(
                "当前版本只支持单链，不支持并行分支；同时就绪的步骤: "
                + ", ".join(sorted(ready))
            )
        sid = ready[0]
        ordered.append(by_id[sid])
        del remaining[sid]
        for deps in remaining.values():
            deps.discard(sid)
    return ordered


def plan_workflow(case: CaseSpec) -> WorkflowPlan:
    """Validate the declared linear workflow and return a dispatchable plan.

    Every top-level physics section must be covered by the workflow and every
    workflow block must have its required top-level input; unused inputs are
    rejected rather than silently ignored.  Physical scope checks that need
    the geometry inventory remain in the per-chain resolvers (and are also
    exercised by ``preview_case`` when an inventory is available).
    """

    if case.requested_metrics:
        raise UnsupportedWorkflow("workflow 当前不消费 requested_metrics；请留空")
    if case.coupling is not None:
        raise UnsupportedWorkflow(
            "workflow 不使用顶层 coupling 字段；热-结构链请用 steady_thermal -> static_structural 步骤表达"
        )

    ordered = _topological_order(case)
    kinds = tuple(step.kind for step in ordered)
    route = _SUPPORTED_CHAINS.get(kinds)
    if route is None:
        raise UnsupportedWorkflow(
            "当前版本不支持该组合链；已支持: "
            + ", ".join(" -> ".join(chain) for chain in _SUPPORTED_CHAINS)
            + "；"
            f"收到 kinds={list(kinds)}"
        )
    if case.bolts and route != ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
        raise UnsupportedWorkflow(
            "workflow 当前只在 "
            f"{ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION!r} 链接入 bolts 输入；"
            f"收到 route={route!r}"
        )

    # v0.6.0 is strictly linear: each step must depend on exactly the previous one.
    if ordered[0].depends_on:
        raise UnsupportedWorkflow(
            f"workflow 首步 {ordered[0].id!r} 不能有依赖；收到 {ordered[0].depends_on!r}"
        )
    for previous, step in zip(ordered, ordered[1:]):
        if set(step.depends_on) != {previous.id}:
            raise UnsupportedWorkflow(
                "当前版本仅支持线性依赖：步骤 "
                f"{step.id!r} 必须且只能依赖 {previous.id!r}；"
                f"收到 {step.depends_on!r}"
            )

    target_rv_chain = route == ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    if len(case.materials) != 1 and not target_rv_chain:
        raise UnsupportedWorkflow(
            "workflow 当前仅支持单材料（仅 "
            f"{ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION} 链支持多材料）；"
            f"收到 {len(case.materials)} 条 materials"
        )
    thermal_chain = "steady_thermal" in kinds
    if thermal_chain and len(case.materials) != 1:
        raise UnsupportedWorkflow("workflow 的 steady_thermal 链只支持单材料")
    # SRS v0.7.0 can run on the imported model's default material (no explicit
    # properties); every other routed chain requires E/nu/rho, either explicit
    # or resolvable from the grade library (thermal chain also needs k/cp).
    requires_explicit_properties = route != "response_spectrum_srs"
    applied_fields = (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
        *(
            ("thermal_conductivity_W_mK", "specific_heat_J_kgK")
            if thermal_chain
            else ()
        ),
    )
    allowed_optional_material = (
        {"thermal_conductivity_W_mK", "specific_heat_J_kgK"} if thermal_chain else set()
    )
    props = None
    for material in case.materials:
        material_props = material.properties
        if material_props is None and requires_explicit_properties:
            try:
                resolved_material = resolve_structural_material(
                    material, applied_fields=applied_fields
                )
            except MaterialLibraryError as exc:
                raise UnsupportedWorkflow(str(exc)) from exc
            material_props = resolved_material.properties
        if material_props is not None:
            unapplied_material_fields = [
                name
                for name in (
                    "thermal_conductivity_W_mK",
                    "specific_heat_J_kgK",
                    "yield_strength_Pa",
                    "ultimate_strength_Pa",
                )
                if getattr(material_props, name) is not None
                and name not in allowed_optional_material
            ]
            if unapplied_material_fields:
                raise UnsupportedWorkflow(
                    "workflow 不能静默忽略已给材料字段: "
                    + ", ".join(unapplied_material_fields)
                )
        if len(case.materials) == 1:
            props = material_props
    if len(case.supports) != 1:
        raise UnsupportedWorkflow(
            f"workflow 当前仅支持单个 fixed support 条目；收到 {len(case.supports)} 个"
        )
    if case.supports[0].type != "fixed":
        raise UnsupportedWorkflow(
            f"workflow 不支持的 support type: {case.supports[0].type!r}"
        )

    if thermal_chain:
        if props is None:
            raise UnsupportedWorkflow(
                "workflow 的 steady_thermal 链需要单材料 E/nu/rho + k/cp"
                "（显式 properties 或材质库 grade）；workflow 入口不支持 allow_model_default_material 回退"
            )
        missing_kcp = [
            name
            for name in ("thermal_conductivity_W_mK", "specific_heat_J_kgK")
            if getattr(props, name) is None
        ]
        if missing_kcp:
            raise UnsupportedWorkflow(
                "workflow 的 steady_thermal 链统一材料卡需要同时给出 k/cp；缺少 "
                + ", ".join(missing_kcp)
            )

    # ---- static inputs ----
    if "static_structural" in kinds:
        if not case.loads and case.gravity is None:
            raise UnsupportedWorkflow(
                "workflow 的 static_structural 块需要至少一个 loads 或 gravity 输入"
            )
        moment_indices = [
            index for index, load in enumerate(case.loads) if load.type == "moment"
        ]
        if moment_indices:
            raise UnsupportedWorkflow(
                f"workflow 的 static_structural 块不支持 moment 载荷（索引 {moment_indices}）"
            )
        for index, load in enumerate(case.loads):
            if load.type == "pressure" and (
                not math.isfinite(float(load.value_Pa)) or float(load.value_Pa) <= 0
            ):
                raise UnsupportedWorkflow(
                    f"workflow 的 pressure 载荷索引 {index} value_Pa 必须是有限正数；"
                    f"收到 {load.value_Pa!r}"
                )
    elif case.loads or case.gravity is not None:
        raise UnsupportedWorkflow(
            "case.loads/gravity 已提供，但 workflow 未编排 static_structural 步骤"
        )

    # ---- thermal inputs ----
    if thermal_chain and case.thermal is None:
        raise UnsupportedWorkflow("workflow 含 steady_thermal 步骤，但 case.thermal 未提供")
    if thermal_chain and case.thermal is not None:
        thermal = case.thermal
        if len(thermal.sources) != 1:
            raise UnsupportedWorkflow(
                f"workflow 的 steady_thermal 链只支持恰好一个热源；收到 {len(thermal.sources)} 个"
            )
        if thermal.ambient_C is None:
            raise UnsupportedWorkflow(
                "workflow 的 steady_thermal 链需要显式 thermal.ambient_C"
                "（supports 定温面温度/对流环境温度）"
            )
        if thermal.convection_W_m2K is not None and not thermal.convection_targets:
            raise UnsupportedWorkflow(
                "thermal.convection_W_m2K 已给出但 convection_targets 为空；"
                "默认全部外表面规则尚未验证，必须显式给出对流面选择器"
            )
    if not thermal_chain and case.thermal is not None:
        raise UnsupportedWorkflow(
            "case.thermal 已提供，但 workflow 未编排 steady_thermal 步骤"
        )

    # ---- random vibration inputs ----
    has_rv_block = "random_vibration" in kinds
    if has_rv_block and case.random_vibration is None:
        raise UnsupportedWorkflow(
            "workflow 含 random_vibration 步骤，但 case.random_vibration 未提供"
        )
    if not has_rv_block and case.random_vibration is not None:
        raise UnsupportedWorkflow(
            "case.random_vibration 已提供，但 workflow 未编排 random_vibration 步骤"
        )
    if case.random_vibration is not None:
        rv = case.random_vibration
        if rv.damping_ratio is not None:
            raise UnsupportedWorkflow(
                f"workflow 暂不支持显式 random_vibration.damping_ratio={rv.damping_ratio!r}"
                "（模板默认 1%，尚未参数化）"
            )
        if rv.direction not in ("X", "Y", "Z"):
            raise UnsupportedWorkflow(
                f"workflow 仅支持正 X/Y/Z 基础激励；收到 random_vibration.direction={rv.direction!r}"
            )
        for index, point in enumerate(rv.psd):
            if point.psd_g2_Hz <= 0.0:
                raise UnsupportedWorkflow(
                    f"workflow 的 random_vibration.psd[{index}].psd_g2_Hz 必须严格大于 0；"
                    f"收到 {point.psd_g2_Hz!r}"
                )

    # ---- response spectrum inputs ----
    has_srs_block = "response_spectrum_srs" in kinds
    if has_srs_block:
        if case.shock is None:
            raise UnsupportedWorkflow("workflow 含 response_spectrum_srs 步骤，但 case.shock 未提供")
        if getattr(case.shock, "kind", None) != "srs":
            raise UnsupportedWorkflow(
                f"workflow 仅支持 shock.kind='srs'；收到 {getattr(case.shock, 'kind', None)!r}"
            )
        shock_srs = _validated_block(case.shock, ShockSrsSpec, "shock")
        if getattr(shock_srs, "direction", None) not in ("X", "Y", "Z"):
            raise UnsupportedWorkflow(
                f"workflow 的 SRS 仅支持正 X/Y/Z 基础激励；收到 direction={getattr(shock_srs, 'direction', None)!r}"
            )
        if any(point.acceleration_g <= 0.0 for point in shock_srs.spectrum):
            raise UnsupportedWorkflow("workflow 的 SRS 谱值 acceleration_g 必须严格大于 0")
    elif case.shock is not None:
        raise UnsupportedWorkflow("case.shock 已提供，但 workflow 未编排 response_spectrum_srs 步骤")

    # ---- harmonic response inputs ----
    has_harmonic_block = "harmonic_response" in kinds
    if has_harmonic_block and case.harmonic_response is None:
        raise UnsupportedWorkflow("workflow 含 harmonic_response 步骤，但 case.harmonic_response 未提供")
    if not has_harmonic_block and case.harmonic_response is not None:
        raise UnsupportedWorkflow("case.harmonic_response 已提供，但 workflow 未编排 harmonic_response 步骤")
    if has_harmonic_block and case.harmonic_response is not None:
        harmonic = _validated_block(
            case.harmonic_response, HarmonicResponseSpec, "harmonic_response"
        )
        if harmonic.excitation.type == "pressure" and abs(harmonic.excitation.phase_deg) > 1.0e-12:
            raise UnsupportedWorkflow(
                "workflow 的 harmonic pressure 激励仅支持 phase_deg=0；"
                f"收到 {harmonic.excitation.phase_deg!r}"
            )

    # ---- transient structural inputs ----
    has_transient_block = "transient_structural" in kinds
    if has_transient_block and case.transient_structural is None:
        raise UnsupportedWorkflow("workflow 含 transient_structural 步骤，但 case.transient_structural 未提供")
    if not has_transient_block and case.transient_structural is not None:
        raise UnsupportedWorkflow("case.transient_structural 已提供，但 workflow 未编排 transient_structural 步骤")
    if has_transient_block and case.transient_structural is not None:
        transient = _validated_block(
            case.transient_structural, TransientStructuralSpec, "transient_structural"
        )
        if transient.method != "msup":
            raise UnsupportedWorkflow(
                f"workflow 的 transient_structural 仅支持 method='msup'；收到 {transient.method!r}"
            )
        if transient.damping_ratio is None:
            raise UnsupportedWorkflow(
                "workflow 的 transient_structural.method='msup' 需要显式 damping_ratio"
            )
        if transient.excitation.history[-1].time_s > transient.end_time_s:
            raise UnsupportedWorkflow(
                "workflow 的 transient excitation.history 末点不能超过 end_time_s："
                f"{transient.excitation.history[-1].time_s!r} > {transient.end_time_s!r}"
            )

    # ---- fatigue inputs ----
    has_fatigue_block = "fatigue" in kinds
    if has_fatigue_block and case.fatigue is None:
        raise UnsupportedWorkflow("workflow 含 fatigue 步骤，但 case.fatigue 未提供")
    if not has_fatigue_block and case.fatigue is not None:
        raise UnsupportedWorkflow("case.fatigue 已提供，但 workflow 未编排 fatigue 步骤")
    if has_fatigue_block and case.fatigue is not None:
        fatigue = _validated_block(case.fatigue, FatigueSpec, "fatigue")
        if fatigue.loading_type == "history":
            raise UnsupportedWorkflow(
                "workflow 的 static -> fatigue 不支持 loading_type=history（无载荷历程输入）"
            )
        for name in ("exposure_duration_s", "frequency_selection", "spectral_method"):
            if getattr(fatigue, name) is not None:
                raise UnsupportedWorkflow(
                    f"workflow 的 static -> fatigue 不消费 fatigue.{name}"
                    f"={getattr(fatigue, name)!r}（仅振动疲劳使用）"
                )

    # ---- topology optimization inputs ----
    has_topology_block = "topology_optimization" in kinds
    if has_topology_block and case.topology_optimization is None:
        raise UnsupportedWorkflow("workflow 含 topology_optimization 步骤，但 case.topology_optimization 未提供")
    if not has_topology_block and case.topology_optimization is not None:
        raise UnsupportedWorkflow(
            "case.topology_optimization 已提供，但 workflow 未编排 topology_optimization 步骤"
        )

    return WorkflowPlan(route=route, steps=tuple(ordered))
