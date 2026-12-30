"""Chain-selection gate: explicit user choice, link types and feasibility audit.

The gate never launches a solver.  ``preview_case`` and ``run_case`` call this
module so a run cannot silently pick a chain on the user's behalf.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Sequence

from cae_auto.contract.models import AnalysisChainSpec, CaseSpec

from .chain_catalog import (
    CHAIN_BY_ID,
    CHAIN_CATALOG,
    FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED,
    FEASIBILITY_INFEASIBLE,
    FEASIBILITY_SUPPORTED,
    LINK_RESULT_COUPLED,
    LINK_SHARED_MODEL,
    LINK_SINGLE,
    SHARED_MODEL_ALLOWED_KINDS,
    STATUS_IMPLEMENTED_UNVERIFIED,
    STATUS_PLANNED,
    STATUS_SUPPORTED,
    ChainEntry,
    classify_result_chain_kinds,
    classify_shared_model_kinds,
    find_chain_by_steps,
    list_chain_options,
    shared_model_spec,
)

# legacy single-route -> catalog chain id
_ROUTE_TO_CHAIN_ID: dict[str, str] = {
    "static_loads": "static_structural",
    "static_multimaterial": "static_structural",
    "steady_thermal": "steady_thermal",
    "transient_thermal": "transient_thermal",
    "random_vibration": "modal_random_vibration",
    "response_spectrum_srs": "modal_response_spectrum_srs",
    "harmonic_response": "modal_harmonic_response",
    "transient_structural": "modal_transient_structural",
    "static_prestressed_modal": "static_modal",
    "static_prestressed_modal_random_vibration": "static_modal_random_vibration",
    "thermal_static_chain": "steady_thermal_static_structural",
    "static_fatigue": "static_fatigue",
    "static_topology_optimization": "static_topology_optimization",
    "steady_thermal_transient_thermal": "steady_thermal_transient_thermal",
    "static_transient_structural": "static_transient_structural",
    "static_prestressed_modal_response_spectrum_srs": "static_modal_response_spectrum_srs",
    "static_prestressed_modal_harmonic_response": "static_modal_harmonic_response",
    "static_prestressed_modal_transient_structural": "static_modal_transient_structural",
    "shared_model": "shared_model",
}


@dataclass(frozen=True)
class ChainGateResult:
    selection_required: bool = False
    selection_source: str | None = None  # analysis_chain / legacy_workflow / legacy_single
    chain_id: str | None = None
    title_zh: str | None = None
    steps: tuple[str, ...] = ()
    route: str | None = None
    link_type: str | None = None
    status: str | None = None
    feasibility: str | None = None
    audit: dict[str, Any] = field(default_factory=dict)
    options: tuple[dict[str, Any], ...] = ()
    shared_model: dict[str, Any] | None = None
    blocker: str | None = None
    warnings: tuple[str, ...] = ()
    legacy: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "selection_required": self.selection_required,
            "selection_source": self.selection_source,
            "chain_id": self.chain_id,
            "title_zh": self.title_zh,
            "steps": list(self.steps),
            "route": self.route,
            "link_type": self.link_type,
            "status": self.status,
            "feasibility": self.feasibility,
            "audit": self.audit,
            "chain_options": list(self.options),
            "shared_model": self.shared_model,
            "blocker": self.blocker,
            "warnings": list(self.warnings),
            "legacy": self.legacy,
        }


def _entry_audit(
    entry: ChainEntry,
    *,
    selection_source: str,
) -> dict[str, Any]:
    return {
        "chain_id": entry.chain_id,
        "title_zh": entry.title_zh,
        "steps": list(entry.steps),
        "route": entry.route,
        "link_type": entry.link_type,
        "status": entry.status,
        "feasibility": entry.feasibility,
        "required_inputs": list(entry.required_inputs),
        "edges": [edge.to_dict() for edge in entry.edges],
        "shared_resources": [],
        "result_transfer": "none" if entry.link_type == LINK_SINGLE else "see_edges",
        "selection_source": selection_source,
        "notes": entry.notes,
        "evidence": entry.evidence,
    }


def _gate_from_entry(
    entry: ChainEntry,
    *,
    selection_source: str,
    options: tuple[dict[str, Any], ...],
) -> ChainGateResult:
    warnings: tuple[str, ...] = ()
    blocker: str | None = None
    if selection_source.startswith("legacy_"):
        warnings = warnings + (
            "legacy_chain_compat: 未显式设置 analysis_chain，按旧路径 "
            f"{selection_source} 兼容映射为 {entry.chain_id}；新输入请显式选择 analysis_chain",
        )
    if entry.status == STATUS_PLANNED or not entry.implemented:
        blocker = (
            f"chain_not_implemented: {entry.chain_id} 可成为链但当前未实现/未验证"
            + (f"（{entry.notes}）" if entry.notes else "")
        )
    elif entry.status == STATUS_IMPLEMENTED_UNVERIFIED:
        warnings = warnings + (
            f"chain_unverified: {entry.chain_id} 已实现但尚无 v252 真机成功证据",
        )
    return ChainGateResult(
        selection_required=False,
        selection_source=selection_source,
        chain_id=entry.chain_id,
        title_zh=entry.title_zh,
        steps=entry.steps,
        route=entry.route or None,
        link_type=entry.link_type,
        status=entry.status,
        feasibility=entry.feasibility,
        audit=_entry_audit(entry, selection_source=selection_source),
        options=options,
        shared_model=shared_model_spec(),
        blocker=blocker,
        warnings=warnings,
        legacy=selection_source.startswith("legacy_"),
    )


def _chain_options() -> tuple[dict[str, Any], ...]:
    options: list[dict[str, Any]] = list_chain_options(include_planned=True)
    sm = shared_model_spec()
    options.append(
        {
            "chain_id": "shared_model",
            "title_zh": "共享模型组（多个独立分析共享模型/材料/网格，无结果传递）",
            "steps": list(SHARED_MODEL_ALLOWED_KINDS),
            "link_type": LINK_SHARED_MODEL,
            "status": sm["status"],
            "feasibility": sm["feasibility"],
            "required_inputs": [],
            "notes": sm["notes"],
        }
    )
    return tuple(options)


def _legacy_single_chain(case: CaseSpec) -> tuple[str | None, bool]:
    """Return (legacy chain_id, ambiguous) when analysis_chain is absent."""
    blocks = {
        "thermal": case.thermal is not None,
        "transient_thermal": case.transient_thermal is not None,
        "random_vibration": case.random_vibration is not None,
        "shock": case.shock is not None,
        "harmonic_response": case.harmonic_response is not None,
        "transient_structural": case.transient_structural is not None,
        "fatigue": case.fatigue is not None,
        "topology_optimization": case.topology_optimization is not None,
        "coupling": case.coupling is not None,
        "static": bool(case.loads) or case.gravity is not None,
    }
    # transient_thermal shares the thermal spatial block; still ambiguous
    # between the single analysis and the steady->transient chain.
    if blocks["transient_thermal"]:
        return None, True
    active = [name for name, present in blocks.items() if present and name != "thermal"]
    if blocks["coupling"]:
        others = [name for name in active if name != "coupling"]
        if not others:
            return "thermal_structural_one_way", False
    if blocks["thermal"] and not active:
        return "steady_thermal", False
    if len(active) > 1 or (blocks["thermal"] and any(name != "thermal" for name in active)):
        return None, True
    if len(active) == 0:
        return None, False
    only = active[0]
    if only == "static":
        return "static_structural", False
    if only == "random_vibration":
        return "modal_random_vibration", False
    if only == "shock":
        return "modal_response_spectrum_srs", False
    if only == "harmonic_response":
        return "modal_harmonic_response", False
    if only == "transient_structural":
        return "modal_transient_structural", False
    if only == "coupling":
        return "thermal_structural_one_way", False
    # fatigue/topology need static load input as well -> ambiguous/invalid
    return None, True


def _legacy_coupling_gate(options: tuple[dict[str, Any], ...]) -> ChainGateResult:
    audit = {
        "chain_id": "thermal_structural_one_way",
        "title_zh": "旧 coupling 热-结构原型",
        "steps": ["steady_thermal", "static_structural"],
        "route": "thermal_structural_one_way",
        "link_type": LINK_RESULT_COUPLED,
        "status": STATUS_SUPPORTED,
        "feasibility": FEASIBILITY_SUPPORTED,
        "edges": [
            {
                "from_kind": "steady_thermal",
                "to_kind": "static_structural",
                "link_type": LINK_RESULT_COUPLED,
                "transfer": "temperature",
                "mechanism": "Imported Body Temperature (legacy coupling)",
                "implemented": True,
                "verified": True,
            }
        ],
        "selection_source": "legacy_single",
        "notes": "旧 coupling 字段兼容路径；新输入请选 steady_thermal_static_structural",
    }
    return ChainGateResult(
        selection_source="legacy_single",
        chain_id="thermal_structural_one_way",
        title_zh=audit["title_zh"],
        steps=("steady_thermal", "static_structural"),
        route="thermal_structural_one_way",
        link_type=LINK_RESULT_COUPLED,
        status=STATUS_SUPPORTED,
        feasibility=FEASIBILITY_SUPPORTED,
        audit=audit,
        options=options,
        shared_model=shared_model_spec(),
        warnings=(
            "legacy_chain_compat: 未显式设置 analysis_chain，按旧路径 legacy_single 兼容映射为 "
            "thermal_structural_one_way；新输入请显式选择 analysis_chain",
        ),
        legacy=True,
    )


def evaluate_chain_gate(
    case: CaseSpec,
    *,
    route: str | None = None,
    workflow_kinds: Sequence[str] | None = None,
) -> ChainGateResult:
    """Resolve the user's chain choice and report link/feasibility audit."""
    options = _chain_options()
    chain = case.analysis_chain

    if chain is None:
        # Legacy compatibility: workflow-only or unambiguous single route.
        if workflow_kinds is not None and len(workflow_kinds) >= 2:
            entry = find_chain_by_steps(workflow_kinds)
            if entry is not None:
                return _gate_from_entry(
                    entry,
                    selection_source="legacy_workflow",
                    options=options,
                )
            classified = classify_result_chain_kinds(workflow_kinds)
            if classified.get("feasibility") == FEASIBILITY_INFEASIBLE:
                return ChainGateResult(
                    options=options,
                    shared_model=shared_model_spec(),
                    feasibility=FEASIBILITY_INFEASIBLE,
                    status="infeasible",
                    link_type=LINK_RESULT_COUPLED,
                    steps=tuple(workflow_kinds),
                    blocker=f"chain_infeasible: {classified.get('reason')}",
                )
            return ChainGateResult(
                options=options,
                shared_model=shared_model_spec(),
                feasibility=FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED,
                status=STATUS_PLANNED,
                link_type=LINK_RESULT_COUPLED,
                steps=tuple(workflow_kinds),
                blocker=f"chain_not_implemented: {classified.get('reason')}",
            )
        if route is not None:
            legacy_id = _ROUTE_TO_CHAIN_ID.get(route)
            if legacy_id and legacy_id in CHAIN_BY_ID:
                return _gate_from_entry(
                    CHAIN_BY_ID[legacy_id],
                    selection_source="legacy_single",
                    options=options,
                )
            if route == "thermal_structural_one_way":
                return _legacy_coupling_gate(options)
        # No workflow/route yet: inspect top-level blocks for legacy ambiguity.
        legacy_id, ambiguous = _legacy_single_chain(case)
        if legacy_id == "thermal_structural_one_way" and not ambiguous:
            return _legacy_coupling_gate(options)
        if legacy_id is not None and not ambiguous and legacy_id in CHAIN_BY_ID:
            return _gate_from_entry(
                CHAIN_BY_ID[legacy_id],
                selection_source="legacy_single",
                options=options,
            )
        if ambiguous or chain is None:
            # Chain selection gate: user must pick a chain before running.
            # Only require selection when the case actually contains blocks
            # that could describe multiple chains (or explicitly wants chain
            # mode).  Completely empty cases are left to existing route errors.
            has_any_block = any(
                (
                    case.thermal is not None,
                    case.transient_thermal is not None,
                    case.random_vibration is not None,
                    case.shock is not None,
                    case.harmonic_response is not None,
                    case.transient_structural is not None,
                    case.fatigue is not None,
                    case.topology_optimization is not None,
                    case.coupling is not None,
                    bool(case.loads),
                    case.gravity is not None,
                    case.workflow is not None,
                )
            )
            if has_any_block:
                return ChainGateResult(
                    selection_required=True,
                    options=options,
                    shared_model=shared_model_spec(),
                )
        return ChainGateResult(options=options, shared_model=shared_model_spec())

    # Explicit user selection (string or structured object)
    if isinstance(chain, str):
        entry = CHAIN_BY_ID.get(chain)
        if entry is None:
            return ChainGateResult(
                options=options,
                shared_model=shared_model_spec(),
                chain_id=chain,
                feasibility=FEASIBILITY_INFEASIBLE,
                status="infeasible",
                link_type=None,
                blocker=(
                    f"chain_unknown: 未注册的 analysis_chain={chain!r}；"
                    "可用项见 chain_options"
                ),
            )
        return _gate_from_entry(
            entry,
            selection_source="analysis_chain",
            options=options,
        )

    assert isinstance(chain, AnalysisChainSpec)
    if chain.id is not None:
        entry = CHAIN_BY_ID.get(chain.id)
        if entry is None:
            return ChainGateResult(
                options=options,
                shared_model=shared_model_spec(),
                chain_id=chain.id,
                feasibility=FEASIBILITY_INFEASIBLE,
                status="infeasible",
                blocker=f"chain_unknown: 未注册的 analysis_chain={chain.id!r}",
            )
        return _gate_from_entry(
            entry,
            selection_source="analysis_chain",
            options=options,
        )
    if chain.type == "shared_model" or chain.analyses is not None:
        analyses = list(chain.analyses or [])
        classified = classify_shared_model_kinds(analyses)
        feasibility = classified.get("feasibility", FEASIBILITY_INFEASIBLE)
        status = classified.get("status", "infeasible")
        result = ChainGateResult(
            selection_source="analysis_chain",
            chain_id="shared_model:" + "+".join(analyses),
            title_zh="共享模型组：" + ", ".join(analyses),
            steps=tuple(analyses),
            route="shared_model",
            link_type=LINK_SHARED_MODEL,
            status=status,
            feasibility=feasibility,
            audit={
                **classified,
                "chain_id": "shared_model:" + "+".join(analyses),
                "selection_source": "analysis_chain",
            },
            options=options,
            shared_model=shared_model_spec(),
        )
        if feasibility == FEASIBILITY_INFEASIBLE:
            return ChainGateResult(
                **{
                    **asdict(result),
                    "blocker": f"chain_infeasible: {classified.get('reason', '')}",
                    "warnings": tuple(result.warnings),
                    "options": tuple(result.options),
                    "steps": tuple(result.steps),
                }
            )
        if feasibility == FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED:
            return ChainGateResult(
                **{
                    **asdict(result),
                    "blocker": f"chain_not_implemented: {classified.get('reason', '')}",
                    "warnings": tuple(result.warnings),
                    "options": tuple(result.options),
                    "steps": tuple(result.steps),
                }
            )
        warnings = tuple(result.warnings)
        if status == STATUS_IMPLEMENTED_UNVERIFIED:
            warnings = warnings + (
                "chain_unverified: 共享模型组已实现但尚无 v252 真机成功证据",
            )
        return ChainGateResult(
            selection_required=False,
            selection_source="analysis_chain",
            chain_id=result.chain_id,
            title_zh=result.title_zh,
            steps=tuple(result.steps),
            route=result.route,
            link_type=result.link_type,
            status=result.status,
            feasibility=result.feasibility,
            audit=result.audit,
            options=options,
            shared_model=result.shared_model,
            blocker=None,
            warnings=warnings,
        )
    # Custom result-coupled sequence
    assert chain.steps is not None
    classified = classify_result_chain_kinds(chain.steps)
    feasibility = classified.get("feasibility")
    entry = find_chain_by_steps(chain.steps)
    if entry is not None:
        return _gate_from_entry(
            entry,
            selection_source="analysis_chain",
            options=options,
        )
    blocker = None
    if feasibility == FEASIBILITY_INFEASIBLE:
        blocker = f"chain_infeasible: {classified.get('reason', '')}"
    elif feasibility == FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED:
        blocker = f"chain_not_implemented: {classified.get('reason', '')}"
    return ChainGateResult(
        selection_source="analysis_chain",
        chain_id=None,
        steps=tuple(chain.steps),
        route=None,
        link_type=LINK_RESULT_COUPLED,
        status=classified.get("status", "infeasible"),
        feasibility=feasibility,
        audit={
            **classified,
            "selection_source": "analysis_chain",
        },
        options=options,
        shared_model=shared_model_spec(),
        blocker=blocker,
    )
