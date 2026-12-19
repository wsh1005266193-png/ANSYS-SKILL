"""Contract-driven resolver for the v0.6.0 prestressed modal -> random vibration chain.

    static_structural (gravity / forces / pressure + fixed support)
        -> modal (prestressed by the static solution)
        -> random_vibration (base PSD)

The resolver reuses the verified narrow static-loads and modal-random mapping
functions on filtered copies of the case, then checks that both stages resolve
the same active body and fixed faces (element size is the same argument passed
to both stages; material properties are read from the same single material).
It is pure: no solver launch and no file I/O.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.prestressed_modal_random import PrestressedModalRandomSetup
from cae_auto.contract.models import CaseSpec
from cae_auto.planning.modal_random_resolver import build_modal_random_setup_from_case
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import SelectionAudit
from cae_auto.planning.workflow import (
    ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
    plan_workflow,
)


class PrestressedModalRandomMappingError(ValueError):
    """Base class for mapping errors of the prestressed chain."""


class UnsupportedPrestressedChainScope(PrestressedModalRandomMappingError):
    """The case parses but is outside the verified chain scope."""


@dataclass(frozen=True)
class ResolvedPrestressedModalRandomCase:
    setup: PrestressedModalRandomSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    workflow: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        static = self.setup.static
        rv = self.setup.rv
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "workflow": list(self.workflow),
            "setup": {
                "static": {
                    "active_body_indices": list(static.active_body_indices),
                    "fixed_face_ids": list(static.fixed_face_ids),
                    "element_size_mm": static.element_size_mm,
                    "gravity": asdict(static.gravity) if static.gravity is not None else None,
                    "forces": [asdict(item) for item in static.forces],
                    "pressures": [asdict(item) for item in static.pressures],
                    "material": asdict(static.material) if static.material is not None else None,
                },
                "random_vibration": {
                    "psd_points": [
                        {
                            "frequency_hz": point.frequency_hz,
                            "level_g2_per_hz": point.level_g2_per_hz,
                        }
                        for point in rv.psd_points
                    ],
                    "direction": rv.direction,
                    "outputs": list(rv.outputs),
                    "maximum_modes": rv.maximum_modes,
                    "linearity_scale_factor": rv.linearity_scale_factor,
                    "result_prefix": rv.result_prefix,
                },
            },
        }


def build_prestressed_modal_random_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
) -> ResolvedPrestressedModalRandomCase:
    """Map a ``static_structural -> modal -> random_vibration`` workflow."""

    plan = plan_workflow(case)
    if plan.route != ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION:
        raise UnsupportedPrestressedChainScope(
            f"该 resolver 仅处理 {ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION!r}；"
            f"workflow 路由为 {plan.route!r}"
        )
    if case.random_vibration is None:
        raise UnsupportedPrestressedChainScope("workflow 缺 random_vibration 段")

    static_case = case.model_copy(update={"random_vibration": None, "workflow": None})
    rv_case = case.model_copy(update={"loads": [], "gravity": None, "workflow": None})
    static_resolved = build_static_loads_setup_from_case(
        static_case,
        inventory,
        element_size_mm=element_size_mm,
        result_prefix="static_prestress",
    )
    rv_resolved = build_modal_random_setup_from_case(
        rv_case, inventory, element_size_mm=element_size_mm
    )

    static_setup = static_resolved.setup
    rv_setup = rv_resolved.setup
    if static_setup.active_body_indices != rv_setup.active_body_indices:
        raise PrestressedModalRandomMappingError(
            "静态段与随机振动段解析出的 active_body_indices 不一致: "
            f"{static_setup.active_body_indices} vs {rv_setup.active_body_indices}"
        )
    if static_setup.fixed_face_ids != rv_setup.fixed_face_ids:
        raise PrestressedModalRandomMappingError(
            "静态段与随机振动段解析出的 fixed_face_ids 不一致: "
            f"{static_setup.fixed_face_ids} vs {rv_setup.fixed_face_ids}"
        )
    setup = PrestressedModalRandomSetup(static=static_setup, rv=rv_setup)
    setup.validate()

    step_text = " -> ".join(f"{step.id}:{step.kind}" for step in plan.steps)
    extra_assumptions = (
        f"workflow_chain: {step_text}",
        "prestress_link: Static Structural 解通过 Modal 的 InitialCondition."
        "PreStressEnvironmentModalIC 传入；Modal 通过 Random Vibration 的 "
        "InitialCondition.ModalEnvironmentPSDIC 传入",
        "static_stage: 线性小变形静力；固定约束仅施加在 Static Structural，"
        "经预应力链接传递给 Modal；PSD 基础激励的 BoundaryCondition 引用该 "
        "Static Fixed Support（v252 实测 Modal/RV 上新增 FixedSupport 为 "
        "UnderDefined）。Static 载荷为 " + _load_summary(static_setup),
        "modal_basis: 预应力模态，maximum_modes="
        f"{rv_setup.maximum_modes}；超过该阶数的模态未计算",
    )
    # The standalone RV resolver states that static loads are rejected because
    # a lone random-vibration step must not silently stack loads.  In this
    # chain the static loads are explicit inputs of the static_structural step,
    # so replace that wording instead of emitting both statements side by side.
    rv_assumptions = tuple(
        item for item in rv_resolved.assumptions if "静力/工作载荷被显式拒绝" not in item
    )
    chain_assumptions = (
        "random_vibration_stage: 单组 random_vibration 不叠加额外静力/工作载荷；"
        "本链的静力载荷由 static_structural 段显式给出并经 Modal 预应力传递",
    )
    assumptions = rv_assumptions + chain_assumptions + extra_assumptions
    seen_audits: set[tuple[Any, ...]] = set()
    audits: list[SelectionAudit] = []
    for audit in tuple(static_resolved.audits) + tuple(rv_resolved.audits):
        key = (audit.selector, audit.mode, audit.resolved_ids)
        if key in seen_audits:
            continue
        seen_audits.add(key)
        audits.append(audit)
    return ResolvedPrestressedModalRandomCase(
        setup=setup,
        active_body_ids=tuple(rv_resolved.active_body_ids),
        audits=tuple(audits),
        assumptions=assumptions,
        workflow=tuple(
            {"id": step.id, "kind": step.kind, "depends_on": list(step.depends_on)}
            for step in plan.steps
        ),
    )


def _load_summary(static_setup: Any) -> str:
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
