"""Workflow planning for declarative multi-stage analysis chains.

v0.6.0 accepts one linear chain with an explicit static prestress step:

    static_structural -> modal -> random_vibration

The planner is pure: it performs no I/O and never launches a solver.  Every
unsupported shape or un-routed top-level input is rejected explicitly so that
mixed physics can never be silently dropped.  The physical link semantics are
implemented by the workflow resolver and the Mechanical script generator.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from cae_auto.contract.models import CaseSpec, WorkflowStep

ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION = "static_prestressed_modal_random_vibration"
SUPPORTED_ROUTES = (ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,)

_SUPPORTED_CHAINS: dict[tuple[str, ...], str] = {
    ("static_structural", "modal", "random_vibration"): (
        ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION
    ),
}


class UnsupportedWorkflow(ValueError):
    """The declared workflow is outside the verified v0.6.0 scope."""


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
    """Validate the declared workflow and return a dispatchable plan.

    Scope (v0.6.0):
      * exactly one linear chain static_structural -> modal -> random_vibration;
      * every block depends only on the immediately preceding block;
      * top-level physics must be fully covered by the workflow and must not
        contain thermal, coupling, shock, bolts, moments or requested_metrics;
      * a single material with explicit E/nu/rho properties and one fixed
        support are required (same narrow scope as the existing modal/RV
        prototypes).
    """

    if case.thermal is not None:
        raise UnsupportedWorkflow("workflow 当前不接入 thermal 输入")
    if case.coupling is not None:
        raise UnsupportedWorkflow("workflow 当前不接入 coupling 输入")
    if case.shock is not None:
        raise UnsupportedWorkflow(
            "workflow 当前不接入 shock 输入；random_vibration 是唯一支持的动力学块"
        )
    if case.bolts:
        raise UnsupportedWorkflow("workflow 当前不接入 bolts 输入")
    if case.requested_metrics:
        raise UnsupportedWorkflow("workflow 当前不消费 requested_metrics；请留空")

    ordered = _topological_order(case)
    kinds = tuple(step.kind for step in ordered)
    route = _SUPPORTED_CHAINS.get(kinds)
    if route is None:
        raise UnsupportedWorkflow(
            "当前版本仅支持单链 static_structural -> modal -> random_vibration；"
            f"收到 kinds={list(kinds)}"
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

    if len(case.materials) != 1:
        raise UnsupportedWorkflow(
            f"workflow 当前仅支持单材料；收到 {len(case.materials)} 条 materials"
        )
    if case.materials[0].properties is None:
        raise UnsupportedWorkflow(
            "workflow 当前需要单条 material.properties（E/nu/rho）；"
            "牌号库映射尚未实现，不会静默使用默认钢材"
        )
    if len(case.supports) != 1:
        raise UnsupportedWorkflow(
            f"workflow 当前仅支持单个 fixed support 条目；收到 {len(case.supports)} 个"
        )
    if case.supports[0].type != "fixed":
        raise UnsupportedWorkflow(
            f"workflow 不支持的 support type: {case.supports[0].type!r}"
        )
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

    props = case.materials[0].properties
    assert props is not None
    unapplied_material_fields = [
        name
        for name in (
            "thermal_conductivity_W_mK",
            "specific_heat_J_kgK",
            "yield_strength_Pa",
            "ultimate_strength_Pa",
        )
        if getattr(props, name) is not None
    ]
    if unapplied_material_fields:
        raise UnsupportedWorkflow(
            "workflow 的 static_structural 块只应用 E/nu/rho，不能静默忽略已给材料字段: "
            + ", ".join(unapplied_material_fields)
        )
    for index, load in enumerate(case.loads):
        if load.type == "pressure" and (
            not math.isfinite(float(load.value_Pa)) or float(load.value_Pa) <= 0
        ):
            raise UnsupportedWorkflow(
                f"workflow 的 pressure 载荷索引 {index} value_Pa 必须是有限正数；"
                f"收到 {load.value_Pa!r}"
            )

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

    return WorkflowPlan(route=route, steps=tuple(ordered))
