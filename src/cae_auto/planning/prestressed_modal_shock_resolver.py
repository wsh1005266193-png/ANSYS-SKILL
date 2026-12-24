"""Contract-driven resolver for the v1.3.1 static -> modal -> SRS chain.

    static_structural (gravity / forces / pressure + fixed support)
        -> modal (prestressed by the static solution)
        -> response_spectrum_srs (base acceleration SRS)

The resolver reuses the verified static-loads and Modal -> Response Spectrum
mapping functions on filtered copies of the case, then checks that both stages
resolve the same active bodies, fixed faces, element size and explicit
material.  It is pure: no solver launch and no file I/O.

The legacy ``planning.workflow.plan_workflow`` does not yet route this chain
when this module is written; therefore the resolver never calls it.  When
``case.workflow`` is present it validates the three-step linear chain by its
kinds and step ids locally, leaving the shared workflow route wiring to the
pipeline planner.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.prestressed_modal_shock import PrestressedModalShockSetup
from cae_auto.contract.models import CaseSpec
from cae_auto.planning.modal_shock_resolver import build_modal_shock_setup_from_case
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import SelectionAudit

EXPECTED_CHAIN_KINDS = ("static_structural", "modal", "response_spectrum_srs")
ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS = (
    "static_prestressed_modal_response_spectrum_srs"
)
STATIC_RESULT_PREFIX = "static_prestress"


class PrestressedModalShockMappingError(ValueError):
    """Base class for mapping errors of the static -> modal -> SRS chain."""


class UnsupportedPrestressedModalShockScope(PrestressedModalShockMappingError):
    """The case parses but is outside the verified static -> modal -> SRS scope."""


@dataclass(frozen=True)
class ResolvedPrestressedModalShockCase:
    setup: PrestressedModalShockSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    workflow: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        static = self.setup.static
        shock = self.setup.shock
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
                    "forces": [
                        {
                            "face_ids": [int(face_id) for face_id in item.face_ids],
                            "vector_N": [float(value) for value in item.vector_N],
                        }
                        for item in static.forces
                    ],
                    "pressures": [
                        {
                            "face_ids": [int(face_id) for face_id in item.face_ids],
                            "magnitude_Pa": float(item.magnitude_Pa),
                        }
                        for item in static.pressures
                    ],
                    "material": asdict(static.material) if static.material is not None else None,
                    "result_prefix": static.result_prefix,
                },
                "modal": {
                    "analysis_type": "Modal",
                    "maximum_modes": shock.maximum_modes,
                    "result_prefix": shock.result_prefix,
                },
                "shock": {
                    "active_body_indices": list(shock.active_body_indices),
                    "fixed_face_ids": list(shock.fixed_face_ids),
                    "srs_points": [
                        {
                            "frequency_hz": point.frequency_hz,
                            "acceleration_g": point.acceleration_g,
                        }
                        for point in shock.srs_points
                    ],
                    "direction": shock.direction,
                    "element_size_mm": shock.element_size_mm,
                    "damping_ratio": shock.damping_ratio,
                    "mode_combination": shock.mode_combination,
                    "outputs": list(shock.outputs),
                    "maximum_modes": shock.maximum_modes,
                    "result_prefix": shock.result_prefix,
                    "material": asdict(shock.material) if shock.material is not None else None,
                },
            },
        }


def _ordered_workflow(case: CaseSpec) -> tuple[dict[str, Any], ...]:
    steps = case.workflow
    if steps is None:
        return ()
    if len(steps) != 3:
        raise UnsupportedPrestressedModalShockScope(
            "当前链仅支持 3 步线性 workflow: "
            + " -> ".join(EXPECTED_CHAIN_KINDS)
            + f"；收到 {len(steps)} 步"
        )
    ids = [step.id for step in steps]
    if len(set(ids)) != len(ids):
        raise UnsupportedPrestressedModalShockScope("workflow 步骤 id 不能重复")
    by_id = {step.id: step for step in steps}
    remaining = {step.id: set(step.depends_on) for step in steps}
    ordered = []
    while remaining:
        ready = [sid for sid, deps in remaining.items() if not deps]
        if not ready:
            raise UnsupportedPrestressedModalShockScope("workflow 存在循环依赖")
        if len(ready) != 1:
            raise UnsupportedPrestressedModalShockScope(
                "当前链仅支持单链线性依赖，不支持并行分支: " + ", ".join(sorted(ready))
            )
        sid = ready[0]
        ordered.append(by_id[sid])
        del remaining[sid]
        for deps in remaining.values():
            deps.discard(sid)
    kinds = tuple(step.kind for step in ordered)
    if kinds != EXPECTED_CHAIN_KINDS:
        raise UnsupportedPrestressedModalShockScope(
            "该 resolver 仅处理 "
            + " -> ".join(EXPECTED_CHAIN_KINDS)
            + f"；workflow kinds 为 {list(kinds)}"
        )
    if ordered[0].depends_on:
        raise UnsupportedPrestressedModalShockScope(
            f"workflow 首步 {ordered[0].id!r} 不能有依赖；收到 {ordered[0].depends_on!r}"
        )
    for previous, step in zip(ordered, ordered[1:]):
        if set(step.depends_on) != {previous.id}:
            raise UnsupportedPrestressedModalShockScope(
                "当前链仅支持线性依赖：步骤 "
                f"{step.id!r} 必须且只能依赖 {previous.id!r}；收到 {step.depends_on!r}"
            )
    return tuple(
        {"id": step.id, "kind": step.kind, "depends_on": list(step.depends_on)}
        for step in ordered
    )


def build_prestressed_modal_shock_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
) -> ResolvedPrestressedModalShockCase:
    """Map a ``static_structural -> modal -> response_spectrum_srs`` case."""

    workflow = _ordered_workflow(case)
    if case.shock is None:
        raise UnsupportedPrestressedModalShockScope(
            "static→modal→response_spectrum_srs 链需要显式 shock（SRS）输入"
        )
    static_case = case.model_copy(update={"shock": None, "workflow": None})
    static_resolved = build_static_loads_setup_from_case(
        static_case,
        inventory,
        element_size_mm=element_size_mm,
        result_prefix=STATIC_RESULT_PREFIX,
    )
    static_setup = static_resolved.setup
    active = tuple(static_resolved.active_body_ids)
    if len(active) != 1:
        raise UnsupportedPrestressedModalShockScope(
            "static→modal→response_spectrum_srs 链当前只支持单个活动体；"
            f"selector 解析到 {list(active)}"
        )
    owners = _face_owner_indices(inventory)
    foreign_fixed = [
        face_id
        for face_id in static_setup.fixed_face_ids
        if owners.get(face_id) != active[0]
    ]
    if foreign_fixed:
        raise UnsupportedPrestressedModalShockScope(
            f"fixed support 面 {foreign_fixed} 不属于活动体 {active[0]}；"
            "抑制体上的约束尚未验证"
        )
    shock_case = case.model_copy(update={"loads": [], "gravity": None, "workflow": None})
    shock_resolved = build_modal_shock_setup_from_case(
        shock_case, inventory, element_size_mm=element_size_mm
    )
    shock_setup = shock_resolved.setup
    if tuple(static_setup.active_body_indices) != tuple(shock_setup.active_body_indices):
        raise PrestressedModalShockMappingError(
            "static 段与 modal/SRS 段解析出的 active_body_indices 不一致: "
            f"{static_setup.active_body_indices} vs {shock_setup.active_body_indices}"
        )
    if tuple(static_setup.fixed_face_ids) != tuple(shock_setup.fixed_face_ids):
        raise PrestressedModalShockMappingError(
            "static 段与 modal/SRS 段解析出的 fixed_face_ids 不一致: "
            f"{static_setup.fixed_face_ids} vs {shock_setup.fixed_face_ids}"
        )
    try:
        setup = PrestressedModalShockSetup(static=static_setup, shock=shock_setup)
        setup.validate()
    except ValueError as exc:
        raise PrestressedModalShockMappingError(f"static→modal→SRS setup 非法: {exc}") from exc

    shock_assumptions = tuple(
        item
        for item in shock_resolved.assumptions
        if "不含静力预应力" not in item and not item.startswith("边界：")
    )
    chain_text = " -> ".join(EXPECTED_CHAIN_KINDS)
    workflow_chain = f"workflow_chain: {chain_text}"
    if workflow:
        step_text = " -> ".join(
            f"{step['id']}:{step['kind']}" for step in workflow
        )
        workflow_chain += f" ({step_text})"
    chain_items = [
        workflow_chain,
        "prestress_link: Static Structural 解通过 Modal 的 InitialCondition."
        "PreStressEnvironmentModalIC 传入；固定约束只加在 Static Structural",
        "modal_rs_link: Modal 通过 Response Spectrum 的 InitialCondition."
        "ModalEnvironmentRSIC 传入；RS 基础激励 BoundaryCondition 优先 "
        "AllSupports，失败或非 FullyDefined 时回退显式 Static FixedSupport",
        "static_stage: 线性小变形静力；Static 载荷为 "
        + _load_summary(static_setup)
        + "；FixedSupport 仅施加在 Static Structural（固定约束只加在 Static Structural）",
        "modal_basis: 预应力模态，maximum_modes="
        f"{shock_setup.maximum_modes}；超过该阶数的模态未计算",
        "response_spectrum_stage: 基础加速度 SRS（正 X/Y/Z、SinglePoint、"
        f"constant damping={shock_setup.damping_ratio}、"
        f"combination={shock_setup.mode_combination}）；"
        "线性响应谱组合，不含冲击时程/疲劳寿命",
    ]
    merged_assumptions: list[str] = []
    seen_assumptions: set[str] = set()
    for item in (*shock_assumptions, *chain_items):
        if item in seen_assumptions:
            continue
        seen_assumptions.add(item)
        merged_assumptions.append(item)

    seen_audits: set[tuple[Any, ...]] = set()
    audits: list[SelectionAudit] = []
    for audit in (*static_resolved.audits, *shock_resolved.audits):
        key = (audit.selector, audit.mode, audit.resolved_ids)
        if key in seen_audits:
            continue
        seen_audits.add(key)
        audits.append(audit)

    return ResolvedPrestressedModalShockCase(
        setup=setup,
        active_body_ids=active,
        audits=tuple(audits),
        assumptions=tuple(merged_assumptions),
        workflow=workflow,
    )


def _face_owner_indices(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory.get("bodies", []):
        index = int(body["index"])
        for face in body.get("faces", []):
            owners[int(face["id"])] = index
    return owners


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
