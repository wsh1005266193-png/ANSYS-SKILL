"""Structural planning: spec + (optional) inventory -> Mechanical mesh plan.

The shared planning skeleton lives in ``common.planner_core``; this module
binds structural defaults/template/domain metadata (``Static Structural``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..backends.mechanical_mesh import MechanicalMeshPlan, RefinementPlan
from ..common.planner_core import PlannerDomainMeta, build_mechanical_plan
from .contract import StructuralMeshSpec

_DOMAIN_META = PlannerDomainMeta(
    domain="structural",
    template="Static Structural",
    autosizing_domain="structural",
)


@dataclass(frozen=True)
class StructuralMeshPlan:
    mechanical: MechanicalMeshPlan
    audit: dict[str, Any]


def build_structural_plan(
    spec: StructuralMeshSpec,
    *,
    level: str,
    defaults: Mapping[str, Any],
    inventory: Mapping[str, Any] | None = None,
) -> StructuralMeshPlan:
    """Resolve one level of a structural mesh study. Pure; no I/O."""
    mechanical, audit = build_mechanical_plan(
        spec,
        level=level,
        defaults=defaults,
        inventory=inventory,
        meta=_DOMAIN_META,
        plan_factory=MechanicalMeshPlan,
        refinement_factory=RefinementPlan,
    )
    return StructuralMeshPlan(mechanical=mechanical, audit=audit)
