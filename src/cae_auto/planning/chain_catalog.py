"""User-selectable analysis chain catalog and link-type/feasibility rules.

v1.3.1: the user explicitly picks an analysis chain; the agent must not
silently infer and run a chain.  Each catalog entry records its steps, the
link type of every edge (result transfer vs shared-model-only vs single
analysis), and whether it is implemented/verified on the real v252 machine.

``status`` values:
- ``supported``: implemented and verified with v252 real-machine evidence;
- ``implemented_unverified``: implemented, awaiting real-machine validation;
- ``planned``: feasible in ANSYS semantics but not implemented yet.

Feasibility classification used by the chain gate:
- ``result_coupled``: real result transfer between steps;
- ``shared_model``: analyses cannot transfer results; they only share
  geometry/Engineering Data/mesh/model and solve independently;
- ``feasible_not_implemented``: feasible chain, not implemented/verified yet;
- ``infeasible``: cannot form a legal chain (unknown edge/combination).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping, Sequence

LINK_SINGLE = "single"
LINK_RESULT_COUPLED = "result_coupled"
LINK_SHARED_MODEL = "shared_model"

STATUS_SUPPORTED = "supported"
STATUS_IMPLEMENTED_UNVERIFIED = "implemented_unverified"
STATUS_PLANNED = "planned"

FEASIBILITY_SUPPORTED = "supported"
FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED = "feasible_not_implemented"
FEASIBILITY_INFEASIBLE = "infeasible"

# Toggled to True only after the corresponding v252 real-machine evidence
# exists and is recorded in docs/VERIFIED_MATRIX.md.
NEW_CHAINS_VERIFIED = True
TRANSIENT_THERMAL_VERIFIED = True
SHARED_MODEL_VERIFIED = True

KIND_LABELS_ZH: dict[str, str] = {
    "static_structural": "静态结构",
    "steady_thermal": "稳态热",
    "transient_thermal": "瞬态热",
    "modal": "模态",
    "random_vibration": "随机振动（PSD）",
    "response_spectrum_srs": "响应谱（SRS）",
    "harmonic_response": "谐响应",
    "transient_structural": "瞬态结构",
    "fatigue": "疲劳",
    "topology_optimization": "拓扑优化",
}


@dataclass(frozen=True)
class ChainEdge:
    from_kind: str
    to_kind: str
    link_type: str = LINK_RESULT_COUPLED
    transfer: str = ""
    mechanism: str = ""
    implemented: bool = True
    verified: bool = True
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ChainEntry:
    chain_id: str
    title_zh: str
    steps: tuple[str, ...]
    route: str
    required_inputs: tuple[str, ...]
    edges: tuple[ChainEdge, ...] = ()
    implemented: bool = True
    verified: bool = True
    notes: str = ""
    evidence: str = ""

    @property
    def link_type(self) -> str:
        if len(self.steps) == 1 and not self.edges:
            return LINK_SINGLE
        return LINK_RESULT_COUPLED

    @property
    def status(self) -> str:
        if not self.implemented:
            return STATUS_PLANNED
        if not self.verified:
            return STATUS_IMPLEMENTED_UNVERIFIED
        return STATUS_SUPPORTED

    @property
    def feasibility(self) -> str:
        if self.implemented:
            return FEASIBILITY_SUPPORTED
        return FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED

    def _capability(self) -> dict[str, Any]:
        if not self.implemented:
            return {"status": "planned", "limitations": ["规划能力，不能执行"]}
        try:
            from cae_auto.capability import capability_for_route

            return capability_for_route(self.route)
        except Exception:
            return {
                "status": "implemented_unverified",
                "limitations": ["capability 状态暂不可用"],
            }

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["steps"] = list(self.steps)
        data["required_inputs"] = list(self.required_inputs)
        data["edges"] = [edge.to_dict() for edge in self.edges]
        data["link_type"] = self.link_type
        data["status"] = self.status
        data["feasibility"] = self.feasibility
        capability = self._capability()
        data["capability_status"] = capability.get("status")
        data["capability_limitations"] = list(capability.get("limitations") or [])
        return data

    def to_option(self) -> dict[str, Any]:
        capability = self._capability()
        return {
            "chain_id": self.chain_id,
            "title_zh": self.title_zh,
            "steps": list(self.steps),
            "link_type": self.link_type,
            "status": self.status,
            "feasibility": self.feasibility,
            "capability_status": capability.get("status"),
            "required_inputs": list(self.required_inputs),
            "notes": self.notes,
        }


def _edge(
    src: str,
    dst: str,
    transfer: str,
    mechanism: str,
    *,
    implemented: bool = True,
    verified: bool = True,
    note: str = "",
) -> ChainEdge:
    return ChainEdge(
        from_kind=src,
        to_kind=dst,
        link_type=LINK_RESULT_COUPLED,
        transfer=transfer,
        mechanism=mechanism,
        implemented=implemented,
        verified=verified,
        note=note,
    )


def _entry(
    chain_id: str,
    title_zh: str,
    steps: Sequence[str],
    route: str,
    required_inputs: Sequence[str],
    *,
    edges: Sequence[ChainEdge] = (),
    implemented: bool = True,
    verified: bool = True,
    notes: str = "",
    evidence: str = "",
) -> ChainEntry:
    return ChainEntry(
        chain_id=chain_id,
        title_zh=title_zh,
        steps=tuple(steps),
        route=route,
        required_inputs=tuple(required_inputs),
        edges=tuple(edges),
        implemented=implemented,
        verified=verified,
        notes=notes,
        evidence=evidence,
    )


_STATIC_INPUTS = ("loads|gravity", "supports", "materials")
_THERMAL_INPUTS = ("thermal", "supports", "materials")

CHAIN_CATALOG: tuple[ChainEntry, ...] = (
    # ------------------------------------------------------------------
    # Single-analysis chains
    # ------------------------------------------------------------------
    _entry(
        "static_structural",
        "静态结构（单分析）",
        ("static_structural",),
        "static_structural",
        _STATIC_INPUTS,
        notes="单材料走 static_loads；多材料走 static_multimaterial；支持简化梁螺栓 static 路由",
    ),
    _entry(
        "steady_thermal",
        "稳态热（单分析）",
        ("steady_thermal",),
        "steady_thermal",
        _THERMAL_INPUTS,
        notes="热源必填；固定约束面作为定温面；单材料材料卡/默认材料需显式 allow_model_default_material",
    ),
    _entry(
        "transient_thermal",
        "瞬态热（单分析）",
        ("transient_thermal",),
        "transient_thermal",
        ("transient_thermal", "thermal", "supports", "materials"),
        implemented=True,
        verified=TRANSIENT_THERMAL_VERIFIED,
        notes="线性瞬态热：end_time_s/time_step_s/初始温度/时间表热边界；不含辐射/相变/非线性",
    ),
    # ------------------------------------------------------------------
    # Existing result-coupled chains (v0.6/v0.7/v0.13, already verified)
    # ------------------------------------------------------------------
    _entry(
        "static_modal",
        "静力预应力 → 模态",
        ("static_structural", "modal"),
        "static_prestressed_modal",
        _STATIC_INPUTS,
        edges=(_edge("static_structural", "modal", "prestress", "PreStressEnvironmentModalIC"),),
    ),
    _entry(
        "static_modal_random_vibration",
        "静力预应力 → 模态 → 随机振动（PSD）",
        ("static_structural", "modal", "random_vibration"),
        "static_prestressed_modal_random_vibration",
        _STATIC_INPUTS + ("random_vibration",),
        edges=(
            _edge("static_structural", "modal", "prestress", "PreStressEnvironmentModalIC"),
            _edge("modal", "random_vibration", "modal_basis", "ModalEnvironmentPSDIC"),
        ),
        notes="支持多材料/多活动体/简化梁螺栓（v0.13.0 已验证）",
    ),
    _entry(
        "modal_random_vibration",
        "模态 → 随机振动（PSD）",
        ("modal", "random_vibration"),
        "random_vibration",
        ("random_vibration", "supports", "materials"),
        edges=(_edge("modal", "random_vibration", "modal_basis", "Model.AddModalAnalysis + ModalEnvironmentPSDIC"),),
        notes="单组输入随机振动路由内部创建 Modal 分析并链接",
    ),
    _entry(
        "modal_response_spectrum_srs",
        "模态 → 响应谱（SRS）",
        ("modal", "response_spectrum_srs"),
        "response_spectrum_srs",
        ("shock", "supports", "materials"),
        edges=(_edge("modal", "response_spectrum_srs", "modal_basis", "ModalEnvironmentRSIC"),),
    ),
    _entry(
        "modal_harmonic_response",
        "模态 → 谐响应",
        ("modal", "harmonic_response"),
        "harmonic_response",
        ("harmonic_response", "supports", "materials"),
        edges=(_edge("modal", "harmonic_response", "modal_basis", "MSUP modal basis"),),
    ),
    _entry(
        "modal_transient_structural",
        "模态 → 瞬态结构（MSUP）",
        ("modal", "transient_structural"),
        "transient_structural",
        ("transient_structural", "supports", "materials"),
        edges=(_edge("modal", "transient_structural", "modal_basis", "MSUP modal basis"),),
    ),
    _entry(
        "steady_thermal_static_structural",
        "稳态热 → 静态结构（热应力）",
        ("steady_thermal", "static_structural"),
        "thermal_static_chain",
        ("thermal", "loads|gravity", "supports", "materials"),
        edges=(_edge("steady_thermal", "static_structural", "temperature", "Imported Load (Solution) -> Imported Body Temperature"),),
    ),
    _entry(
        "static_fatigue",
        "静态结构 → 疲劳",
        ("static_structural", "fatigue"),
        "static_fatigue",
        _STATIC_INPUTS + ("fatigue",),
        edges=(_edge("static_structural", "fatigue", "stress_strain_history", "Static stress/strain results -> Fatigue Tool"),),
    ),
    _entry(
        "static_topology_optimization",
        "静态结构 → 拓扑优化",
        ("static_structural", "topology_optimization"),
        "static_topology_optimization",
        _STATIC_INPUTS + ("topology_optimization",),
        edges=(_edge("static_structural", "topology_optimization", "static_load_case", "Topology optimization design response"),),
    ),
    # ------------------------------------------------------------------
    # v1.3.1 new implemented chains (subject to v252 real validation)
    # ------------------------------------------------------------------
    _entry(
        "steady_thermal_transient_thermal",
        "稳态热 → 瞬态热（初始温度）",
        ("steady_thermal", "transient_thermal"),
        "steady_thermal_transient_thermal",
        ("thermal", "transient_thermal", "supports", "materials"),
        edges=(_edge("steady_thermal", "transient_thermal", "initial_temperature", "Workbench linked system: Transient Thermal InitialCondition.InitialEnvironment (NonUniform initial temperature)", implemented=True, verified=NEW_CHAINS_VERIFIED),),
        implemented=True,
        verified=NEW_CHAINS_VERIFIED,
    ),
    _entry(
        "static_transient_structural",
        "静力预应力 → 瞬态结构",
        ("static_structural", "transient_structural"),
        "static_transient_structural",
        _STATIC_INPUTS + ("transient_structural",),
        edges=(_edge("static_structural", "transient_structural", "prestress", "v252 MSUP shortcut expands to static -> prestressed Modal -> transient (PreStressEnvironmentModalIC + ModalEnvironmentTransientMSUPIC)", implemented=True, verified=NEW_CHAINS_VERIFIED),),
        implemented=True,
        verified=NEW_CHAINS_VERIFIED,
    ),
    _entry(
        "static_modal_response_spectrum_srs",
        "静力预应力 → 模态 → 响应谱（SRS）",
        ("static_structural", "modal", "response_spectrum_srs"),
        "static_prestressed_modal_response_spectrum_srs",
        _STATIC_INPUTS + ("shock",),
        edges=(
            _edge("static_structural", "modal", "prestress", "PreStressEnvironmentModalIC", implemented=True, verified=NEW_CHAINS_VERIFIED),
            _edge("modal", "response_spectrum_srs", "modal_basis", "ModalEnvironmentRSIC", implemented=True, verified=NEW_CHAINS_VERIFIED),
        ),
        implemented=True,
        verified=NEW_CHAINS_VERIFIED,
    ),
    _entry(
        "static_modal_harmonic_response",
        "静力预应力 → 模态 → 谐响应",
        ("static_structural", "modal", "harmonic_response"),
        "static_prestressed_modal_harmonic_response",
        _STATIC_INPUTS + ("harmonic_response",),
        edges=(
            _edge("static_structural", "modal", "prestress", "PreStressEnvironmentModalIC", implemented=True, verified=NEW_CHAINS_VERIFIED),
            _edge("modal", "harmonic_response", "modal_basis", "MSUP modal basis", implemented=True, verified=NEW_CHAINS_VERIFIED),
        ),
        implemented=True,
        verified=NEW_CHAINS_VERIFIED,
    ),
    _entry(
        "static_modal_transient_structural",
        "静力预应力 → 模态 → 瞬态结构（MSUP）",
        ("static_structural", "modal", "transient_structural"),
        "static_prestressed_modal_transient_structural",
        _STATIC_INPUTS + ("transient_structural",),
        edges=(
            _edge("static_structural", "modal", "prestress", "PreStressEnvironmentModalIC", implemented=True, verified=NEW_CHAINS_VERIFIED),
            _edge("modal", "transient_structural", "modal_basis", "MSUP modal basis", implemented=True, verified=NEW_CHAINS_VERIFIED),
        ),
        implemented=True,
        verified=NEW_CHAINS_VERIFIED,
    ),
    # ------------------------------------------------------------------
    # Reserved thermal-stress chains (feasible, planned for a later release)
    # ------------------------------------------------------------------
    _entry(
        "transient_thermal_static_structural",
        "瞬态热 → 静态结构（瞬态温度场热应力）",
        ("transient_thermal", "static_structural"),
        "",
        ("transient_thermal", "loads|gravity", "supports", "materials"),
        edges=(_edge("transient_thermal", "static_structural", "temperature", "Transient temperature field -> Static Structural (planned)", implemented=False, verified=False),),
        implemented=False,
        verified=False,
        notes="热应力相关链：保留目录结构与 feasibility 判断，v1.3.1 不执行",
    ),
    _entry(
        "transient_thermal_transient_structural",
        "瞬态热 → 瞬态结构（热应力）",
        ("transient_thermal", "transient_structural"),
        "",
        ("transient_thermal", "transient_structural", "supports", "materials"),
        edges=(_edge("transient_thermal", "transient_structural", "temperature", "Transient temperature field -> Transient Structural (planned)", implemented=False, verified=False),),
        implemented=False,
        verified=False,
        notes="热应力相关链：保留目录结构与 feasibility 判断，v1.3.1 不执行",
    ),
    _entry(
        "steady_thermal_static_structural_modal",
        "稳态热 → 静态结构 → 模态（热应力预应力）",
        ("steady_thermal", "static_structural", "modal"),
        "",
        ("thermal", "loads|gravity", "supports", "materials"),
        edges=(
            _edge("steady_thermal", "static_structural", "temperature", "Imported Body Temperature (planned)", implemented=False, verified=False),
            _edge("static_structural", "modal", "prestress", "PreStressEnvironmentModalIC (planned)", implemented=False, verified=False),
        ),
        implemented=False,
        verified=False,
        notes="热应力相关链：保留目录结构与 feasibility 判断，v1.3.1 不执行",
    ),
)

CHAIN_BY_ID: dict[str, ChainEntry] = {entry.chain_id: entry for entry in CHAIN_CATALOG}
CHAIN_BY_STEPS: dict[tuple[str, ...], ChainEntry] = {
    entry.steps: entry for entry in CHAIN_CATALOG if len(entry.steps) >= 2
}

# Known directed result-transfer capabilities.  Used to classify custom
# step sequences: all edges known but sequence not registered => feasible but
# not implemented; any unknown edge => infeasible.
KNOWN_RESULT_EDGES: dict[tuple[str, str], str] = {}
for _chain in CHAIN_CATALOG:
    for _e in _chain.edges:
        KNOWN_RESULT_EDGES.setdefault((_e.from_kind, _e.to_kind), _e.transfer)


@dataclass(frozen=True)
class SharedModelAnalysisInfo:
    kind: str
    title_zh: str
    required_inputs: tuple[str, ...]
    implemented: bool = True
    verified: bool = False

    @property
    def status(self) -> str:
        if not self.implemented:
            return STATUS_PLANNED
        if not self.verified:
            return STATUS_IMPLEMENTED_UNVERIFIED
        return STATUS_SUPPORTED

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["required_inputs"] = list(self.required_inputs)
        data["status"] = self.status
        return data


SHARED_MODEL_ANALYSES: tuple[SharedModelAnalysisInfo, ...] = (
    SharedModelAnalysisInfo("static_structural", "静态结构", _STATIC_INPUTS, implemented=True, verified=SHARED_MODEL_VERIFIED),
    SharedModelAnalysisInfo("steady_thermal", "稳态热", _THERMAL_INPUTS, implemented=True, verified=SHARED_MODEL_VERIFIED),
    SharedModelAnalysisInfo(
        "transient_thermal",
        "瞬态热",
        ("transient_thermal", "thermal", "supports", "materials"),
        implemented=True,
        verified=SHARED_MODEL_VERIFIED and TRANSIENT_THERMAL_VERIFIED,
    ),
    SharedModelAnalysisInfo("modal", "独立模态（无预应力）", ("supports", "materials"), implemented=True, verified=SHARED_MODEL_VERIFIED),
)
SHARED_MODEL_ALLOWED_KINDS: tuple[str, ...] = tuple(info.kind for info in SHARED_MODEL_ANALYSES)
SHARED_MODEL_BY_KIND: dict[str, SharedModelAnalysisInfo] = {info.kind: info for info in SHARED_MODEL_ANALYSES}
SHARED_MODEL_MIN_ANALYSES = 2
SHARED_MODEL_LINK_TYPE = LINK_SHARED_MODEL


def list_chains(*, include_planned: bool = True) -> list[dict[str, Any]]:
    entries: Iterable[ChainEntry] = CHAIN_CATALOG
    if not include_planned:
        entries = [entry for entry in entries if entry.implemented]
    return [entry.to_dict() for entry in entries]


def list_chain_options(*, include_planned: bool = True) -> list[dict[str, Any]]:
    entries: Iterable[ChainEntry] = CHAIN_CATALOG
    if not include_planned:
        entries = [entry for entry in entries if entry.implemented]
    return [entry.to_option() for entry in entries]


def shared_model_spec() -> dict[str, Any]:
    overall_status = STATUS_SUPPORTED if SHARED_MODEL_VERIFIED else STATUS_IMPLEMENTED_UNVERIFIED
    return {
        "type": SHARED_MODEL_LINK_TYPE,
        "min_analyses": SHARED_MODEL_MIN_ANALYSES,
        "allowed_analyses": [info.to_dict() for info in SHARED_MODEL_ANALYSES],
        "status": overall_status,
        "feasibility": FEASIBILITY_SUPPORTED,
        "link_type": LINK_SHARED_MODEL,
        "result_transfer": "none",
        "shared_resources": ["geometry", "materials", "mesh", "model"],
        "notes": "各分析独立求解、不传递求解结果；传不了结果的组合只能共享模型/材料/网格",
    }


def find_chain_by_steps(steps: Sequence[str]) -> ChainEntry | None:
    return CHAIN_BY_STEPS.get(tuple(steps))


def classify_result_chain_kinds(steps: Sequence[str]) -> dict[str, Any]:
    """Classify a custom linear kind sequence as feasible/infeasible.

    Returns a dict with ``feasibility``, ``status``, ``reason``, ``link_type``,
    ``steps`` and ``edges``.  This never launches a solver.
    """
    kinds = [str(kind) for kind in steps]
    entry = CHAIN_BY_STEPS.get(tuple(kinds))
    if entry is not None:
        return {
            "chain_id": entry.chain_id,
            "steps": list(entry.steps),
            "link_type": entry.link_type,
            "feasibility": entry.feasibility,
            "status": entry.status,
            "reason": "" if entry.implemented else (entry.notes or "未实现/未验证"),
            "edges": [edge.to_dict() for edge in entry.edges],
        }
    if len(kinds) < 2:
        return {
            "chain_id": None,
            "steps": kinds,
            "link_type": LINK_SINGLE,
            "feasibility": FEASIBILITY_INFEASIBLE,
            "status": "infeasible",
            "reason": "结果耦合链至少需要 2 个步骤；单分析请直接使用单分析链 ID",
            "edges": [],
        }
    edges: list[dict[str, Any]] = []
    unknown_edges: list[str] = []
    for src, dst in zip(kinds, kinds[1:]):
        transfer = KNOWN_RESULT_EDGES.get((src, dst))
        if transfer is None:
            unknown_edges.append(f"{src} -> {dst}")
        else:
            edges.append(
                {
                    "from_kind": src,
                    "to_kind": dst,
                    "link_type": LINK_RESULT_COUPLED,
                    "transfer": transfer,
                    "implemented": False,
                    "verified": False,
                }
            )
    if unknown_edges:
        return {
            "chain_id": None,
            "steps": kinds,
            "link_type": LINK_RESULT_COUPLED,
            "feasibility": FEASIBILITY_INFEASIBLE,
            "status": "infeasible",
            "reason": "未登记或物理上不能成立的结果传递边: " + ", ".join(unknown_edges),
            "edges": edges,
        }
    return {
        "chain_id": None,
        "steps": kinds,
        "link_type": LINK_RESULT_COUPLED,
        "feasibility": FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED,
        "status": STATUS_PLANNED,
        "reason": "各相邻边均有 ANSYS 结果传递能力，但该组合尚未注册实现为链",
        "edges": edges,
    }


def classify_shared_model_kinds(kinds: Sequence[str]) -> dict[str, Any]:
    """Classify a shared-model group of analysis kinds (no result transfer)."""
    values = [str(kind) for kind in kinds]
    info: dict[str, Any] = {
        "type": SHARED_MODEL_LINK_TYPE,
        "analyses": values,
        "link_type": LINK_SHARED_MODEL,
        "result_transfer": "none",
        "shared_resources": ["geometry", "materials", "mesh", "model"],
        "required_inputs": [],
        "edges": [],
    }
    if len(values) < SHARED_MODEL_MIN_ANALYSES:
        info.update(
            {
                "feasibility": FEASIBILITY_INFEASIBLE,
                "status": "infeasible",
                "reason": f"共享模型组至少需要 {SHARED_MODEL_MIN_ANALYSES} 个分析类型",
            }
        )
        return info
    unknown = [kind for kind in values if kind not in SHARED_MODEL_BY_KIND]
    if unknown:
        # Other known analysis kinds can share a model in general (feasible),
        # but only the v1.3.1 basic set is implemented.
        known_other = [kind for kind in unknown if kind in KIND_LABELS_ZH]
        if len(known_other) == len(unknown):
            info.update(
                {
                    "feasibility": FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED,
                    "status": STATUS_PLANNED,
                    "reason": "共享模型可包含这些分析类型，但 v1.3.1 仅实现 "
                    + ", ".join(SHARED_MODEL_ALLOWED_KINDS)
                    + "；其余列 ROADMAP",
                }
            )
        else:
            info.update(
                {
                    "feasibility": FEASIBILITY_INFEASIBLE,
                    "status": "infeasible",
                    "reason": "未知分析类型: " + ", ".join(unknown),
                }
            )
        return info
    if len(values) != len(set(values)):
        info.update(
            {
                "feasibility": FEASIBILITY_FEASIBLE_NOT_IMPLEMENTED,
                "status": STATUS_PLANNED,
                "reason": "同类型多分析共享模型在 v1.3.1 尚未实现（已列 ROADMAP）",
            }
        )
        return info
    all_verified = all(SHARED_MODEL_BY_KIND[kind].verified for kind in values)
    status = STATUS_SUPPORTED if all_verified else STATUS_IMPLEMENTED_UNVERIFIED
    required: list[str] = []
    for kind in values:
        for item in SHARED_MODEL_BY_KIND[kind].required_inputs:
            if item not in required:
                required.append(item)
    info.update(
        {
            "feasibility": FEASIBILITY_SUPPORTED,
            "status": status,
            "reason": "",
            "required_inputs": required,
        }
    )
    return info
