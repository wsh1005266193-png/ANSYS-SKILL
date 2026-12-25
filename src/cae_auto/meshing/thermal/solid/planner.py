"""Solid-thermal planning: thermal.solid spec + inventory -> Mechanical mesh plan.

Kept separate from the structural planner: different defaults, element order,
template, quality gates and refusal to import structural rules. The shared
planning skeleton lives in ``common.planner_core``; this module binds
thermal.solid metadata (``Steady-State Thermal`` template, ``thermal_solid``
autosizing domain).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ...backends.mechanical_mesh import MechanicalMeshPlan, RefinementPlan
from ...common.planner_core import PlannerDomainMeta, build_mechanical_plan
from ..contract import ThermalSolidMeshSpec

_DOMAIN_META = PlannerDomainMeta(
    domain="thermal-solid",
    template="Steady-State Thermal",
    autosizing_domain="thermal_solid",
)


@dataclass(frozen=True)
class ThermalSolidMeshPlan:
    mechanical: MechanicalMeshPlan
    audit: dict[str, Any]


def build_thermal_solid_plan(
    spec: ThermalSolidMeshSpec,
    *,
    level: str,
    defaults: Mapping[str, Any],
    inventory: Mapping[str, Any] | None = None,
) -> ThermalSolidMeshPlan:
    """Resolve one thermal-solid level. Pure; no I/O."""
    mechanical, audit = build_mechanical_plan(
        spec,
        level=level,
        defaults=defaults,
        inventory=inventory,
        meta=_DOMAIN_META,
        plan_factory=MechanicalMeshPlan,
        refinement_factory=RefinementPlan,
    )
    return ThermalSolidMeshPlan(mechanical=mechanical, audit=audit)
