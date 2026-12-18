"""Contract-driven static -> topology optimization resolver (v1).

Pure mapping from :class:`CaseSpec.topology_optimization` plus an observed
Mechanical inventory to :class:`TopologyOptimizationSetup`.

v1 scope (explicit, no silent ignoring):
  * the static stage is delegated unchanged to
    :func:`cae_auto.planning.static_loads_resolver.build_static_loads_setup_from_case`
    (single explicit-property material, one fixed support, gravity / multiple
    forces / pressure, selection_rules);
  * exactly one active body and exactly one fixed support;
  * ``design_region`` resolves through a body selector and must equal the
    single active body;
  * every ``exclude_regions`` entry resolves through a face selector whose
    faces all lie on the active body;
  * volume/mass retained percentage is mutually exclusive and in (0, 100);
  * optional member-size range is positive with max >= min;
  * optional max_iterations is a positive integer.

This module performs no I/O and never launches a solver.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from cae_auto.ansys.topology_static import TopologyOptimizationSetup
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    BodyIdsRule,
    BodyNameRule,
    CaseSpec,
    FaceIdsRule,
    TopologyOptimizationSpec,
)

from .static_loads_resolver import build_static_loads_setup_from_case
from .static_resolver import (
    MissingSelectionRule,
    SelectionAudit,
    SelectionResolutionError,
    StaticMappingError,
    UnsupportedStaticScope,
    resolve_body_selector,
    resolve_face_selector,
)

_TOPOLOGY_ASSUMPTIONS: tuple[str, ...] = (
    "v1 拓扑优化范围：单活动体、单 fixed 支撑、显式 E/nu/rho 单材料；静态载荷沿用 static_loads resolver（gravity/force/pressure）。",
    "design_region 解析为唯一活动体（体选择）；exclude_regions 解析为该活动体上的面选择，作为优化排除区（例如固定面/承载面）。",
    "静态阶段先求解，随后在同一 Model 内 AddTopologyOptimizationAnalysis 并 TransferDataFrom(static)，优化区 BoundaryCondition=AllLoadsAndSupports、OptimizationType=TopologyDensity。",
    "volume_fraction_percent / mass_fraction_percent 直接作为 Mechanical 约束的 PercentageToRetain（保留百分比，0<值<100）。",
    "member_size_min_mm / member_size_max_mm 映射到 MemberSizeManufacturingConstraint 的 MinSize/MaxSize（mm，Manual 控制）。",
    "minimize_compliance 已真机验证；minimize_mass / minimize_volume 仅做枚举映射（ObjectiveType.MinimizeMass / MinimizeVolume），未经真机验证。",
    "smoothing / export_stl 为尽力而为的可选后处理；若 v252 API 不可用或未写出文件，结果中以 warning 如实记录，不伪造产物。",
)


class TopologyMappingError(StaticMappingError):
    """Base class for contract-to-topology-solver mapping errors."""


class MissingTopologyOptimizationSpec(TopologyMappingError):
    """The case has no ``topology_optimization`` block."""


class UnsupportedTopologyScope(TopologyMappingError):
    """Input outside the verified v1 static -> topology scope."""


class InvalidTopologyParameter(TopologyMappingError):
    """A topology parameter is outside its valid range."""


@dataclass(frozen=True)
class ResolvedTopologyStaticCase:
    """Resolved topology setup plus selection evidence and assumptions.

    ``audits`` order: static-stage audits (material body, fixed support, loads
    in input order), then the design-region body audit, then one audit per
    ``exclude_regions`` entry in input order.
    """

    setup: TopologyOptimizationSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...] = _TOPOLOGY_ASSUMPTIONS


def _assert_faces_on_active_bodies(
    face_ids: tuple[int, ...],
    active_body_ids: tuple[int, ...],
    inventory: dict[str, Any],
    selector: str,
) -> None:
    owners: dict[int, int] = {}
    for body in inventory.get("bodies", []):
        for face in body.get("faces", []):
            face_id = face.get("id")
            if isinstance(face_id, int) and not isinstance(face_id, bool):
                owners[face_id] = body.get("index")
    active = set(active_body_ids)
    foreign = [face_id for face_id in face_ids if owners.get(face_id) not in active]
    if foreign:
        raise SelectionResolutionError(
            f"{selector} 选中了未激活实体上的面: {foreign}；active_bodies={sorted(active)}"
        )


def build_topology_static_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    result_prefix: str = "topology",
) -> ResolvedTopologyStaticCase:
    """Map a ``topology_optimization`` case to a single-body setup; reject the rest."""
    unsupported: list[str] = []
    if case.workflow:
        unsupported.append("workflow")
    if case.coupling is not None:
        unsupported.append("coupling")
    if case.harmonic_response is not None:
        unsupported.append("harmonic_response")
    if case.transient_structural is not None:
        unsupported.append("transient_structural")
    if case.fatigue is not None:
        unsupported.append("fatigue")
    if unsupported:
        raise UnsupportedTopologyScope(
            "static -> topology_optimization 单组块不支持这些输入，不能静默忽略: "
            + ", ".join(unsupported)
        )

    topology = case.topology_optimization
    if topology is None:
        raise MissingTopologyOptimizationSpec(
            "需要顶层 topology_optimization 配置；未提供时不能执行拓扑优化"
        )
    try:
        spec = TopologyOptimizationSpec.model_validate(topology.model_dump())
    except ValidationError as exc:
        raise InvalidTopologyParameter(f"topology_optimization 参数非法: {exc}") from exc
    except AttributeError as exc:
        raise InvalidTopologyParameter(
            f"topology_optimization 必须是 TopologyOptimizationSpec，收到 {type(topology).__name__}"
        ) from exc

    if len(case.supports) != 1:
        raise UnsupportedTopologyScope(
            f"拓扑优化 v1 只支持一个固定支撑；收到 {len(case.supports)} 个"
        )

    static_case = case.model_copy(update={"topology_optimization": None})
    try:
        resolved_static = build_static_loads_setup_from_case(
            static_case,
            inventory,
            element_size_mm=element_size_mm,
            result_prefix=result_prefix,
        )
    except UnsupportedStaticScope as exc:
        raise UnsupportedTopologyScope(str(exc)) from exc
    static = resolved_static.setup
    active_ids = tuple(resolved_static.active_body_ids)
    if len(active_ids) != 1:
        raise UnsupportedTopologyScope(
            f"拓扑优化 v1 只支持单活动体；当前解析到 active_body_ids={active_ids}"
        )

    design_ids, design_audit = resolve_body_selector(case, spec.design_region, inventory)
    if not design_ids:
        raise SelectionResolutionError(f"design_region {spec.design_region!r} 未解析到任何实体")
    if tuple(design_ids) != active_ids:
        raise SelectionResolutionError(
            f"design_region {spec.design_region!r} 解析到实体 {tuple(design_ids)}，"
            f"v1 要求设计域等于唯一活动体 {active_ids}"
        )

    audits: list[SelectionAudit] = list(resolved_static.audits)
    audits.append(design_audit)
    exclude_face_ids: list[int] = []
    for selector in spec.exclude_regions:
        rule = case.selection_rules.get(selector)
        if rule is None:
            raise MissingSelectionRule(f"未给 exclude_regions 的 {selector} 配置 selection_rules；不能猜测几何")
        if isinstance(rule, (BodyIdsRule, BodyNameRule)):
            raise UnsupportedTopologyScope(
                f"exclude_regions 的 {selector!r} 是体选择规则（{rule.mode}）；v1 排除区仅支持面选择器"
            )
        if not isinstance(rule, (FaceIdsRule, BodyExtremeCentroidRule)):
            raise UnsupportedTopologyScope(
                f"exclude_regions 的 {selector!r} 规则类型 {type(rule).__name__} 不是面选择器"
            )
        face_ids, face_audit = resolve_face_selector(case, selector, inventory)
        if not face_ids:
            raise SelectionResolutionError(f"exclude_regions {selector!r} 未解析到任何面")
        raw_ids = tuple(face_ids)
        _assert_faces_on_active_bodies(raw_ids, active_ids, inventory, selector)
        exclude_face_ids.extend(raw_ids)
        audits.append(face_audit)
    exclude_ids = tuple(sorted(set(exclude_face_ids)))

    if spec.volume_fraction_percent is None and spec.mass_fraction_percent is None:
        raise InvalidTopologyParameter("volume_fraction_percent 与 mass_fraction_percent 必须给一个")
    if spec.volume_fraction_percent is not None and spec.mass_fraction_percent is not None:
        raise InvalidTopologyParameter("volume_fraction_percent 与 mass_fraction_percent 不能同时给")

    setup = TopologyOptimizationSetup(
        active_body_indices=static.active_body_indices,
        fixed_face_ids=static.fixed_face_ids,
        element_size_mm=static.element_size_mm,
        design_body_indices=tuple(design_ids),
        exclude_face_ids=exclude_ids,
        gravity=static.gravity,
        forces=static.forces,
        pressures=static.pressures,
        suppress_inactive_bodies=static.suppress_inactive_bodies,
        result_prefix=result_prefix,
        material=static.material,
        optimization_type=spec.optimization_type,
        objective=spec.objective,
        volume_fraction_percent=spec.volume_fraction_percent,
        mass_fraction_percent=spec.mass_fraction_percent,
        member_size_min_mm=spec.member_size_min_mm,
        member_size_max_mm=spec.member_size_max_mm,
        smoothing=spec.smoothing,
        export_stl=spec.export_stl,
        max_iterations=spec.max_iterations,
    )
    setup.validate()
    return ResolvedTopologyStaticCase(
        setup=setup,
        active_body_ids=active_ids,
        audits=tuple(audits),
        assumptions=_TOPOLOGY_ASSUMPTIONS,
    )
