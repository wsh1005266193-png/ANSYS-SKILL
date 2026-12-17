"""Solid-thermal planning: thermal.solid spec + inventory -> Mechanical mesh plan.

Kept separate from the structural planner: different defaults, element order,
template, quality gates and refusal to import structural rules.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any, Mapping

from ...backends.mechanical_mesh import MechanicalMeshPlan
from ...common.geometry import (
    check_inventory_model_binding,
    file_sha256,
    summarize_inventory,
    validate_refinements_against_inventory,
)
from ...common.quality import QUALITY_METRICS, validate_quality_gates
from ...common.sizing import (
    derive_base_global_size_mm,
    explicit_size_rationale,
    size_factor_for_level,
    validate_level,
)
from ..contract import ThermalSolidMeshSpec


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
    validate_level(level)
    cfg = copy.deepcopy(dict(defaults))
    validate_quality_gates(spec.quality_gates)
    summary = None
    binding: dict[str, Any] | None = None
    if inventory is not None:
        validate_refinements_against_inventory(spec.refinements, inventory)
        summary = summarize_inventory(inventory, raw_length_unit=spec.raw_length_unit)
        binding = check_inventory_model_binding(inventory, file_sha256(spec.model_path))
        if not binding["verified"] and not spec.allow_unverified_inventory:
            raise ValueError(
                "inventory 未与模型完成 SHA-256 指纹绑定（inventory 缺少 model_sha256 字段）："
                "请用当前 `inventory` 命令对当前模型重新盘点（输出会写入 model_sha256），"
                "或在 spec 中显式设置 allow_unverified_inventory: true 以接受未绑定风险"
            )
    if spec.global_size_mm is None:
        if summary is None:
            raise ValueError("global_size_mm=auto 需要 inventory；请在 spec 给出 inventory 或显式 global_size_mm")
        base_global, base_rationale = derive_base_global_size_mm(summary, cfg["auto_size"])
    else:
        base_global = spec.global_size_mm
        base_rationale = explicit_size_rationale(base_global)
        if summary is not None:
            base_rationale["geometry"] = summary.to_dict()

    factor = size_factor_for_level(level, spec.refinement_factor)
    level_global = base_global * factor
    scaled_refinements = tuple(replace(item, size_mm=float(item.size_mm) * factor) for item in spec.refinements)
    mechanical = MechanicalMeshPlan(
        domain="thermal-solid",
        template="Steady-State Thermal",
        global_size_mm=level_global,
        growth_rate=spec.growth_rate,
        element_order=spec.element_order,
        capture_curvature=spec.capture_curvature,
        curvature_normal_angle_deg=spec.curvature_normal_angle_deg,
        refinements=scaled_refinements,
        metrics=QUALITY_METRICS,
        node_budget=int(cfg["node_budget"]),
    )
    mechanical.validate()
    audit = {
        "domain": "thermal-solid",
        "level": level,
        "level_size_factor": factor,
        "refinement_factor": spec.refinement_factor,
        "rule": "coarse = base * refinement_factor; medium = base; fine = base / refinement_factor; local refinement sizes scale by the same factor",
        "base_global_size_mm": base_global,
        "level_global_size_mm": level_global,
        "sizing": base_rationale,
        "refinements": [
            {
                "kind": item.kind,
                "body_indices": list(item.body_indices),
                "face_ids": list(item.face_ids),
                "medium_level_size_mm": float(medium_item.size_mm),
                "level_size_mm": float(item.size_mm),
                "behavior": item.behavior,
            }
            for medium_item, item in zip(spec.refinements, scaled_refinements)
        ],
        "quality_gates": dict(spec.quality_gates),
        "node_budget": int(cfg["node_budget"]),
        "raw_length_unit": spec.raw_length_unit,
        "inventory_model_binding": binding,
        "element_order": spec.element_order,
        "growth_rate": spec.growth_rate,
        "capture_curvature": spec.capture_curvature,
        "curvature_normal_angle_deg": spec.curvature_normal_angle_deg,
        "mesh_template": "Steady-State Thermal",
    }
    return ThermalSolidMeshPlan(mechanical=mechanical, audit=audit)
