"""Contract-driven resolver for the static -> pre-stressed Modal chain."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.prestressed_modal import PrestressedModalSetup
from cae_auto.contract.models import CaseSpec
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import SelectionAudit
from cae_auto.planning.workflow import ROUTE_PRESTRESSED_MODAL, plan_workflow


class PrestressedModalMappingError(ValueError):
    """Base class for mapping errors of the static→modal chain."""


class UnsupportedPrestressedModalScope(PrestressedModalMappingError):
    """The case parses but is outside the verified static→modal scope."""


@dataclass(frozen=True)
class ResolvedPrestressedModalCase:
    setup: PrestressedModalSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    workflow: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        static = self.setup.static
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
                "modal": {"maximum_modes": self.setup.maximum_modes, "result_prefix": self.setup.result_prefix},
            },
        }


def _face_owner_indices(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory["bodies"]:
        index = int(body["index"])
        for face in body.get("faces", []):
            owners[int(face["id"])] = index
    return owners


def build_prestressed_modal_setup_from_case(
    case: CaseSpec, inventory: dict[str, Any], *, element_size_mm: float = 2.0
) -> ResolvedPrestressedModalCase:
    plan = plan_workflow(case)
    if plan.route != ROUTE_PRESTRESSED_MODAL:
        raise UnsupportedPrestressedModalScope(
            f"该 resolver 仅处理 {ROUTE_PRESTRESSED_MODAL!r}；workflow 路由为 {plan.route!r}"
        )
    static_case = case.model_copy(update={"random_vibration": None, "workflow": None})
    static_resolved = build_static_loads_setup_from_case(
        static_case, inventory, element_size_mm=element_size_mm, result_prefix="static_prestress"
    )
    static_setup = static_resolved.setup
    active = tuple(static_resolved.active_body_ids)
    if len(active) != 1:
        raise UnsupportedPrestressedModalScope(
            f"static→modal 链当前只支持单个活动体；selector 解析到 {list(active)}"
        )
    owners = _face_owner_indices(inventory)
    foreign = [face_id for face_id in static_setup.fixed_face_ids if owners.get(face_id) != active[0]]
    if foreign:
        raise UnsupportedPrestressedModalScope(
            f"fixed support 面 {foreign} 不属于活动体 {active[0]}；抑制体上的约束尚未验证"
        )
    setup = PrestressedModalSetup(static=static_setup, maximum_modes=6, result_prefix="prestressed_modal")
    setup.validate()
    step_text = " -> ".join(f"{step.id}:{step.kind}" for step in plan.steps)
    assumptions = (
        f"workflow_chain: {step_text}",
        "prestress_link: Static Structural 解通过 Modal 的 InitialCondition."
        "PreStressEnvironmentModalIC 传入；固定约束只加在 Static Structural",
        "static_stage: 线性小变形静力；Static 载荷为 "
        + _load_summary(static_setup)
        + "；PSD/随机振动未启用",
        "modal_basis: 预应力模态，maximum_modes=6；超过该阶数的模态未计算",
    )
    return ResolvedPrestressedModalCase(
        setup=setup,
        active_body_ids=active,
        audits=tuple(static_resolved.audits),
        assumptions=assumptions,
        workflow=tuple(
            {"id": step.id, "kind": step.kind, "depends_on": list(step.depends_on)} for step in plan.steps
        ),
    )


def _load_summary(static_setup: Any) -> str:
    parts: list[str] = []
    if static_setup.gravity is not None:
        parts.append("gravity=" + str(list(static_setup.gravity.acceleration_vector_m_s2())) + " m/s^2")
    if static_setup.forces:
        parts.append(f"forces={len(static_setup.forces)}")
    if static_setup.pressures:
        parts.append(f"pressures={len(static_setup.pressures)}")
    return ", ".join(parts) if parts else "none"
