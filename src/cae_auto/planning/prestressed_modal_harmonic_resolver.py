"""Contract-driven resolver for the static -> prestressed Modal -> Harmonic chain.

    static_structural (gravity / forces / pressure + fixed support)
        -> modal (prestressed by the static solution)
        -> harmonic_response (MSUP, linked to the prestressed Modal)

The resolver reuses the verified narrow static-loads and harmonic-response
mapping functions on filtered copies of the case, then checks that both stages
resolve the same single active body and fixed faces.  It is pure: no solver
launch and no file I/O.

Route
-----
``ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE`` is declared locally because the
v1.3.1 route is not yet registered in :mod:`cae_auto.planning.workflow`; the
resolver therefore validates ``case.workflow`` kinds/dependencies itself and
does not depend on ``plan_workflow`` accepting the route yet.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.prestressed_modal_harmonic import PrestressedModalHarmonicSetup
from cae_auto.contract.models import CaseSpec, WorkflowStep
from cae_auto.planning.harmonic_resolver import build_harmonic_response_setup_from_case
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import SelectionAudit

ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE = "static_prestressed_modal_harmonic_response"
_EXPECTED_KINDS = ("static_structural", "modal", "harmonic_response")
STATIC_RESULT_PREFIX = "static_prestress"


class PrestressedModalHarmonicMappingError(ValueError):
    """Base class for mapping errors of the static→modal→harmonic chain."""


class UnsupportedPrestressedModalHarmonicScope(PrestressedModalHarmonicMappingError):
    """The case parses but is outside the verified static→modal→harmonic scope."""


@dataclass(frozen=True)
class ResolvedPrestressedModalHarmonicCase:
    setup: PrestressedModalHarmonicSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    workflow: tuple[dict[str, Any], ...]

    def to_dict(self) -> dict[str, Any]:
        static = self.setup.static
        harmonic = self.setup.harmonic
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
                    "result_prefix": harmonic.result_prefix,
                },
                "harmonic": {
                    "active_body_indices": list(harmonic.active_body_indices),
                    "fixed_face_ids": list(harmonic.fixed_face_ids),
                    "excitation_type": harmonic.excitation_type,
                    "excitation_face_ids": list(harmonic.excitation_face_ids),
                    "excitation_amplitude": harmonic.excitation_amplitude,
                    "excitation_phase_deg": harmonic.excitation_phase_deg,
                    "force_direction_axis": harmonic.force_direction_axis,
                    "start_hz": harmonic.start_hz,
                    "end_hz": harmonic.end_hz,
                    "points": harmonic.points,
                    "damping_ratio": harmonic.damping_ratio,
                    "element_size_mm": harmonic.element_size_mm,
                    "maximum_modes": harmonic.maximum_modes,
                    "outputs": list(harmonic.outputs),
                    "result_prefix": harmonic.result_prefix,
                    "material": (
                        asdict(harmonic.material) if harmonic.material is not None else None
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
    """Validate an optional workflow declaration and return its linear order.

    The new routes are not registered in ``plan_workflow`` yet, so the same
    single-linear-chain rules are checked locally here.
    """

    steps = case.workflow
    if steps is None:
        return ()
    by_id = {step.id: step for step in steps}
    remaining = {step.id: set(step.depends_on) for step in steps}
    ordered: list[WorkflowStep] = []
    while remaining:
        ready = [sid for sid, deps in remaining.items() if not deps]
        if not ready:
            raise UnsupportedPrestressedModalHarmonicScope("workflow 存在循环依赖")
        if len(ready) > 1:
            raise UnsupportedPrestressedModalHarmonicScope(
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
            raise UnsupportedPrestressedModalHarmonicScope(
                "workflow 仅支持线性依赖：步骤 "
                f"{step.id!r} 必须且只能依赖 {previous.id!r}；收到 {step.depends_on!r}"
            )
    kinds = tuple(step.kind for step in ordered)
    if kinds != _EXPECTED_KINDS:
        raise UnsupportedPrestressedModalHarmonicScope(
            f"该 resolver 仅处理 {' -> '.join(_EXPECTED_KINDS)}；"
            f"workflow kinds={list(kinds)}"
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


def build_prestressed_modal_harmonic_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
) -> ResolvedPrestressedModalHarmonicCase:
    """Map a ``static_structural -> modal -> harmonic_response`` workflow."""

    ordered = _ordered_workflow_steps(case)
    if case.harmonic_response is None:
        raise UnsupportedPrestressedModalHarmonicScope(
            "workflow 缺 harmonic_response 段：static→modal→harmonic 链需要显式谐响应输入"
        )

    static_case = case.model_copy(
        update={"harmonic_response": None, "workflow": None}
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
        raise UnsupportedPrestressedModalHarmonicScope(
            "static→modal→harmonic 链当前只支持单个活动体；"
            f"selector 解析到 {list(active)}"
        )
    owners = _face_owner_indices(inventory)
    foreign_fixed = [
        face_id
        for face_id in static_setup.fixed_face_ids
        if owners.get(face_id) != active[0]
    ]
    if foreign_fixed:
        raise UnsupportedPrestressedModalHarmonicScope(
            f"fixed support 面 {foreign_fixed} 不属于活动体 {active[0]}；"
            "抑制体上的约束尚未验证"
        )

    downstream_case = case.model_copy(
        update={"loads": [], "gravity": None, "workflow": None}
    )
    harmonic_resolved = build_harmonic_response_setup_from_case(
        downstream_case, inventory, element_size_mm=element_size_mm
    )
    harmonic_setup = harmonic_resolved.setup

    if static_setup.active_body_indices != harmonic_setup.active_body_indices:
        raise PrestressedModalHarmonicMappingError(
            "静态段与谐响应段解析出的 active_body_indices 不一致: "
            f"{static_setup.active_body_indices} vs {harmonic_setup.active_body_indices}"
        )
    if static_setup.fixed_face_ids != harmonic_setup.fixed_face_ids:
        raise PrestressedModalHarmonicMappingError(
            "静态段与谐响应段解析出的 fixed_face_ids 不一致: "
            f"{static_setup.fixed_face_ids} vs {harmonic_setup.fixed_face_ids}"
        )

    setup = PrestressedModalHarmonicSetup(
        static=static_setup,
        harmonic=harmonic_setup,
        maximum_modes=harmonic_setup.maximum_modes,
    )
    setup.validate()

    kept_assumptions = tuple(
        item
        for item in harmonic_resolved.assumptions
        if not item.startswith("method_msup:") and not item.startswith("constraint:")
    )
    if ordered:
        step_text = " -> ".join(f"{step.id}:{step.kind}" for step in ordered)
    else:
        step_text = "static_structural -> modal -> harmonic_response"
    chain_assumptions = (
        f"workflow_chain: {'static_structural -> modal -> harmonic_response'}"
        f" ({step_text})",
        "prestress_link: Static Structural 解通过 Modal 的 InitialCondition."
        "PreStressEnvironmentModalIC 传入；固定约束只加在 Static Structural，"
        "Modal/Harmonic 不重复添加",
        "static_stage: 线性小变形静力；Static 载荷为 "
        + _load_summary(static_setup)
        + "；FixedSupport 仅施加在 Static Structural",
        "harmonic_stage: 模板 Harmonic 分析（AnalysisType=Harmonic）由 "
        "Model.AddModalAnalysis() 提供上游预应力 Modal，经 "
        "InitialCondition.ModalEnvironmentHarmonicIC 链接；setup 同时探测并"
        "按需尝试 PreStressEnvironmentHarmonicIC（不能假设一定需要）",
        f"modal_basis: 预应力模态，MaximumModesToFind={setup.maximum_modes}；"
        "超过该阶数的模态未计算",
        "v252_probe: PreStressEnvironmentModalIC 已验证；"
        "PreStressEnvironmentHarmonicIC 的属性存在性/可写性需在 v252 探测，"
        "探测失败不阻断主链路",
    )
    assumptions = chain_assumptions + kept_assumptions

    seen_audits: set[tuple[Any, ...]] = set()
    audits: list[SelectionAudit] = []
    for audit in tuple(static_resolved.audits) + tuple(harmonic_resolved.audits):
        key = (audit.selector, audit.mode, audit.resolved_ids)
        if key in seen_audits:
            continue
        seen_audits.add(key)
        audits.append(audit)

    return ResolvedPrestressedModalHarmonicCase(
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
