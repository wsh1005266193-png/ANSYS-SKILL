"""Thermal mesh specs: one command, two independent branches (solid / fluid).

``kind: thermal`` plus explicit ``medium`` selects the branch. Only the solid
branch is in scope for this version: a Mechanical thermal mesh contract with
its own defaults and quality gates (thermal.solid); it does not import
anything from the structural module. ``medium: fluid`` (Fluent Meshing for
CFD / conjugate heat transfer) is explicitly rejected as reserved/out of scope.

Shared field parsing lives in ``common.contract_core`` / ``common.refinements``;
this module only binds thermal identity/defaults and the backend plan factories.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ..backends.mechanical_mesh import BodyMethodPlan, ELEMENT_ORDERS, RefinementPlan
from ..common.contract_core import (
    parse_mechanical_spec_fields,
    resolve_defaults,
    validate_spec_keys,
)
from ..common.defaults import thermal_solid_defaults
from ..common.refinements import parse_refinements, require_number
from ..common.run_support import validate_case_id
from ..common.yaml_io import load_yaml_mapping

_LABEL = "thermal mesh spec"
_SOLID_ALLOWED_KEYS = {
    "schema_version",
    "kind",
    "medium",
    "case_id",
    "model",
    "inventory",
    "global_size_mm",
    "growth_rate",
    "curvature_normal_angle_deg",
    "capture_curvature",
    "element_order",
    "quality_plots",
    "size_strategy",
    "method",
    "methods",
    "gate_mode",
    "use_adaptive_sizing",
    "mesh_optimization",
    "target_quality",
    "auto_refine",
    "face_selectors",
    "refinements",
    "quality_gates",
    "refinement_factor",
    "raw_length_unit",
    "allow_unverified_inventory",
}
_SOLID_REQUIRED_KEYS = {"schema_version", "kind", "medium", "case_id", "model"}


@dataclass(frozen=True)
class ThermalSolidMeshSpec:
    schema_version: str
    kind: str
    medium: str
    case_id: str
    source_path: Path
    model_path: Path
    inventory_path: Path | None
    global_size_mm: float | None
    growth_rate: float
    curvature_normal_angle_deg: float
    capture_curvature: bool
    element_order: str
    refinements: tuple[RefinementPlan, ...]
    quality_gates: dict[str, Any]
    refinement_factor: float
    raw_length_unit: str = "mm"
    allow_unverified_inventory: bool = False
    quality_plots: str = "primary"
    size_strategy: str = "legacy"
    method: str = "program_controlled"
    methods: tuple[BodyMethodPlan, ...] = ()
    gate_mode: str = "strict"
    use_adaptive_sizing: bool = False
    mesh_optimization: bool = False
    target_quality: float | None = None
    auto_refine: bool = False
    face_selectors: tuple[dict, ...] = ()


def _num(value: Any, label: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    """Backward-compatible local alias for the shared numeric parser."""
    return require_number(value, label, minimum=minimum, maximum=maximum)


def _parse_refinements(raw: Any) -> tuple[RefinementPlan, ...]:
    """Backward-compatible wrapper around the shared refinement parser."""
    return parse_refinements(raw, plan_factory=RefinementPlan)


def _load_thermal_solid(path: str | Path, *, defaults: Mapping[str, Any] | None = None) -> ThermalSolidMeshSpec:
    source = Path(path).expanduser().resolve()
    raw = load_yaml_mapping(source, label=_LABEL)
    return _parse_thermal_solid(raw, source, defaults=defaults)


def _parse_thermal_solid(
    raw: Mapping[str, Any], source: Path, *, defaults: Mapping[str, Any] | None = None
) -> ThermalSolidMeshSpec:
    validate_spec_keys(
        raw,
        label=_LABEL,
        required_keys=_SOLID_REQUIRED_KEYS,
        allowed_keys=_SOLID_ALLOWED_KEYS,
    )
    if raw.get("kind") != "thermal":
        raise ValueError(f"kind 必须为 'thermal'，实际 {raw.get('kind')!r}")
    if raw.get("medium") != "solid":
        raise ValueError(f"internal: _parse_thermal_solid 收到 medium={raw.get('medium')!r}")
    if raw.get("schema_version") != "1.0":
        raise ValueError(f"schema_version 必须为 '1.0'，实际 {raw.get('schema_version')!r}")
    case_id = raw["case_id"]
    if not isinstance(case_id, str):
        raise ValueError("case_id 必须是字符串")
    validate_case_id(case_id)
    cfg = resolve_defaults(defaults, thermal_solid_defaults)
    fields = parse_mechanical_spec_fields(
        raw,
        source,
        cfg,
        plan_factory=RefinementPlan,
        method_plan_factory=BodyMethodPlan,
        element_orders=ELEMENT_ORDERS,
    )
    return ThermalSolidMeshSpec(
        schema_version="1.0",
        kind="thermal",
        medium="solid",
        case_id=case_id,
        source_path=source,
        **fields,
    )


def load_thermal_spec(path: str | Path, *, defaults: Mapping[str, Any] | None = None) -> ThermalSolidMeshSpec:
    """Load a thermal mesh spec. Only the solid-conduction branch is in scope.

    ``medium: fluid`` (Fluent Meshing for CFD / conjugate heat transfer) is a
    reserved value: the user's current scope is steady/transient thermal and
    structural work on solid parts (thin thermal pads/greases/potting modeled
    as solid layers or contact resistance), which does not need a fluid mesh.
    """
    source = Path(path).expanduser().resolve()
    raw = load_yaml_mapping(source, label=_LABEL)
    medium = raw.get("medium")
    if medium == "solid":
        return _parse_thermal_solid(raw, source, defaults=defaults)
    if medium == "fluid":
        raise ValueError(
            "medium: fluid（Fluent 流体/共轭传热网格）是预留值，当前网格能力不包含该分支；"
            "本版 mesh-thermal 只支持 medium: solid（Mechanical 固体导热/热应力前处理）。"
        )
    raise ValueError(f"thermal mesh spec 必须显式给出 medium: 'solid'（当前仅支持固体分支），实际 {medium!r}")
