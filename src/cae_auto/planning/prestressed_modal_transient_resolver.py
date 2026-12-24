"""Contract-driven resolver for the static -> prestressed Modal -> Transient chain.

    static_structural (gravity / forces / pressure + fixed support)
        -> modal (prestressed by the static solution)
        -> transient_structural (MSUP, linked to the prestressed Modal)

The resolver reuses the verified narrow static-loads and transient mapping
functions on filtered copies of the case, then checks that both stages resolve
the same single active body and fixed faces.  It is pure: no solver launch and
no file I/O.

The same building block covers a ``static_structural -> transient_structural``
request: v252 Transient Structural is MSUP-only and internally needs the
upstream Modal analysis, so the transient stage always carries the
static-prestressed Modal stage.

Route
-----
``ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL`` is declared locally because
the v1.3.1 route is not yet registered in :mod:`cae_auto.planning.workflow`;
the resolver validates ``case.workflow`` kinds/dependencies itself and does not
depend on ``plan_workflow`` accepting the route yet.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.prestressed_modal_transient import (
    PrestressedModalTransientSetup,
)
from cae_auto.contract.models import CaseSpec, WorkflowStep
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import SelectionAudit
from cae_auto.planning.transient_resolver import (
    build_transient_structural_setup_from_case,
)

ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL = (
    "static_prestressed_modal_transient_structural"
)
_EXPECTED_KINDS = ("static_structural", "modal", "transient_structural")
_SHORTCUT_KINDS = ("static_structural", "transient_structural")
_ALLOWED_KIND_CHAINS = (_EXPECTED_KINDS, _SHORTCUT_KINDS)
STATIC_RESULT_PREFIX = "static_prestress"


class PrestressedModalTransientMappingError(ValueError):
    """Base class for mapping errors of the static→modal→transient chain."""


class UnsupportedPrestressedModalTransientScope(
    PrestressedModalTransientMappingError
):
    """The case parses but is outside the verified static→modal→transient scope."""


@dataclass(frozen=True)
class ResolvedPrestressedModalTransientCase:
    setup: PrestressedModalTransientSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    workflow: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        static = self.setup.static
        transient = self.setup.transient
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
                    "result_prefix": static.result_prefix,
                },
                "modal": {
                    "analysis_type": "Modal",
                    "maximum_modes": self.setup.maximum_modes,
                    "result_prefix": transient.result_prefix,
                },
                "transient": {
                    "method": transient.method,
                    "active_body_indices": list(transient.active_body_indices),
                    "fixed_face_ids": list(transient.fixed_face_ids),
                    "excitation": {
                        "type": transient.excitation.type,
                        "face_ids": list(transient.excitation.face_ids),
                        "history": [
                            {"time_s": point.time_s, "value": point.value}
                            for point in transient.excitation.history
                        ],
                    },
                    "end_time_s": transient.end_time_s,
                    "time_step_s": transient.time_step_s,
                    "damping_ratio": transient.damping_ratio,
                    "element_size_mm": transient.element_size_mm,
                    "maximum_modes": transient.maximum_modes,
                    "force_direction": list(transient.force_direction),
                    "result_prefix": transient.result_prefix,
                    "material": (
                        asdict(transient.material)
                        if transient.material is not None
                        else None
                    ),
                },
            },
        }


def _face_owner_indices(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory["bodies"]:
        index = int(body["index"])
        for face in body.get("faces", []):
            owners[int(face["id"])] = index
    return owners


def _ordered_workflow_steps(case: CaseSpec) -> tuple[WorkflowStep, ...]:
    steps = case.workflow
    if steps is None:
        return ()
    by_id = {step.id: step for step in steps}
    remaining = {step.id: set(step.depends_on) for step in steps}
    ordered: list[WorkflowStep] = []
    while remaining:
        ready = [sid for sid, deps in remaining.items() if not deps]
        if not ready:
            raise UnsupportedPrestressedModalTransientScope("workflow 存在循环依赖")
        if len(ready) > 1:
            raise UnsupportedPrestressedModalTransientScope(
                "workflow 仅支持单链，不支持并行分支；同时就绪的步骤: "
                + ", ".join(sorted(ready))
            )
        sid = ready[0]
        ordered.append(by_id[sid])
        del remaining[sid]
        for deps in remaining.values():
            deps.discard(sid)
    for previous, step in zip(ordered, ordered[1:]):
        if set(step.depends_on) != {previous.id}:
            raise UnsupportedPrestressedModalTransientScope(
                "workflow 仅支持线性依赖：步骤 "
                f"{step.id!r} 必须且只能依赖 {previous.id!r}；收到 {step.depends_on!r}"
            )
    kinds = tuple(step.kind for step in ordered)
    if kinds not in _ALLOWED_KIND_CHAINS:
        raise UnsupportedPrestressedModalTransientScope(
            f"该 resolver 仅处理 {' -> '.join(_EXPECTED_KINDS)} 或 "
            f"{' -> '.join(_SHORTCUT_KINDS)}；workflow kinds={list(kinds)}"
        )
    return tuple(ordered)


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


def build_prestressed_modal_transient_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
) -> ResolvedPrestressedModalTransientCase:
    """Map a ``static_structural -> modal -> transient_structural`` workflow."""

    ordered = _ordered_workflow_steps(case)
    if case.transient_structural is None:
        raise UnsupportedPrestressedModalTransientScope(
            "workflow 缺 transient_structural 段：static→modal→transient 链"
            "需要显式瞬态输入"
        )

    static_case = case.model_copy(
        update={"transient_structural": None, "workflow": None}
    )
    static_resolved = build_static_loads_setup_from_case(
        static_case,
        inventory,
        element_size_mm=element_size_mm,
        result_prefix=STATIC_RESULT_PREFIX,
    )
    static_setup = static_resolved.setup
    active = tuple(static_resolved.active_body_ids)
    if len(active) != 1:
        raise UnsupportedPrestressedModalTransientScope(
            "static→modal→transient 链当前只支持单个活动体；"
            f"selector 解析到 {list(active)}"
        )
    owners = _face_owner_indices(inventory)
    foreign_fixed = [
        face_id
        for face_id in static_setup.fixed_face_ids
        if owners.get(face_id) != active[0]
    ]
    if foreign_fixed:
        raise UnsupportedPrestressedModalTransientScope(
            f"fixed support 面 {foreign_fixed} 不属于活动体 {active[0]}；"
            "抑制体上的约束尚未验证"
        )

    downstream_case = case.model_copy(
        update={"loads": [], "gravity": None, "workflow": None}
    )
    transient_resolved = build_transient_structural_setup_from_case(
        downstream_case, inventory, element_size_mm=element_size_mm
    )
    transient_setup = transient_resolved.setup

    if static_setup.active_body_indices != transient_setup.active_body_indices:
        raise PrestressedModalTransientMappingError(
            "静态段与瞬态段解析出的 active_body_indices 不一致: "
            f"{static_setup.active_body_indices} vs {transient_setup.active_body_indices}"
        )
    if static_setup.fixed_face_ids != transient_setup.fixed_face_ids:
        raise PrestressedModalTransientMappingError(
            "静态段与瞬态段解析出的 fixed_face_ids 不一致: "
            f"{static_setup.fixed_face_ids} vs {transient_setup.fixed_face_ids}"
        )

    setup = PrestressedModalTransientSetup(
        static=static_setup,
        transient=transient_setup,
        maximum_modes=transient_setup.maximum_modes,
    )
    setup.validate()

    if ordered:
        step_text = " -> ".join(f"{step.id}:{step.kind}" for step in ordered)
    else:
        step_text = "static_structural -> modal -> transient_structural"
    chain_assumptions = (
        f"workflow_chain: {'static_structural -> modal -> transient_structural'}"
        f" ({step_text})",
        "prestress_link: Static Structural 解通过 Modal 的 InitialCondition."
        "PreStressEnvironmentModalIC 传入；固定约束只加在 Static Structural；"
        "Modal 通过 Transient 的 InitialCondition.ModalEnvironmentTransientMSUPIC "
        "传入",
        "static_stage: 线性小变形静力；Static 载荷为 "
        + _load_summary(static_setup)
        + "；FixedSupport 仅施加在 Static Structural",
        "v252_probe: Static FixedSupport + 预应力 Modal + MSUP Transient 组合的"
        "约束归属与链接顺序需在 v252 探测；FixedSupport 不放 Modal/Transient",
    )
    chain = case.analysis_chain
    explicit_shortcut = False
    if isinstance(chain, str):
        explicit_shortcut = chain == "static_transient_structural"
    elif chain is not None:
        if getattr(chain, "id", None) == "static_transient_structural":
            explicit_shortcut = True
        steps = getattr(chain, "steps", None)
        if steps is not None and tuple(steps) == _SHORTCUT_KINDS:
            explicit_shortcut = True
    if explicit_shortcut or (ordered and tuple(step.kind for step in ordered) == _SHORTCUT_KINDS):
        chain_assumptions = chain_assumptions + (
            "static_to_transient_shortcut: v252 Transient Structural 为 MSUP "
            "内部需要 Modal；两步 static→transient 输入仍展开为 "
            "static_structural -> modal -> transient_structural 三个分析",
        )
    assumptions = chain_assumptions + tuple(transient_resolved.assumptions)

    seen_audits: set[tuple[Any, ...]] = set()
    audits: list[SelectionAudit] = []
    for audit in tuple(static_resolved.audits) + tuple(transient_resolved.audits):
        key = (audit.selector, audit.mode, audit.resolved_ids)
        if key in seen_audits:
            continue
        seen_audits.add(key)
        audits.append(audit)

    return ResolvedPrestressedModalTransientCase(
        setup=setup,
        active_body_ids=active,
        audits=tuple(audits),
        assumptions=assumptions,
        workflow=tuple(
            {
                "id": step.id,
                "kind": step.kind,
                "depends_on": list(step.depends_on),
            }
            for step in ordered
        ),
    )
