"""Structural mesh spec (domain one): strict YAML contract for ``mesh-structural``.

Field parsing lives in ``common.contract_core`` and ``common.refinements``;
this module only binds structural identity/defaults and the backend plan
factories.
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
from ..common.defaults import structural_defaults
from ..common.refinements import parse_refinements, require_number
from ..common.run_support import validate_case_id
from ..common.yaml_io import load_yaml_mapping

_LABEL = "structural mesh spec"
_ALLOWED_KEYS = {
    "schema_version",
    "kind",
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
_REQUIRED_KEYS = {"schema_version", "kind", "case_id", "model"}


@dataclass(frozen=True)
class StructuralMeshSpec:
    schema_version: str
    kind: str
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

    @property
    def global_size_mode(self) -> str:
        return "auto" if self.global_size_mm is None else "explicit"


def _num(value: Any, label: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    """Backward-compatible local alias for the shared numeric parser."""
    return require_number(value, label, minimum=minimum, maximum=maximum)


def _parse_refinements(raw: Any) -> tuple[RefinementPlan, ...]:
    """Backward-compatible wrapper around the shared refinement parser."""
    return parse_refinements(raw, plan_factory=RefinementPlan)


def _parse_structural_spec(
    raw: Mapping[str, Any], source: Path, *, defaults: Mapping[str, Any] | None = None
) -> StructuralMeshSpec:
    validate_spec_keys(
        raw,
        label=_LABEL,
        required_keys=_REQUIRED_KEYS,
        allowed_keys=_ALLOWED_KEYS,
    )
    if raw.get("schema_version") != "1.0":
        raise ValueError(f"schema_version 必须为 '1.0'，实际 {raw.get('schema_version')!r}")
    if raw.get("kind") != "structural":
        raise ValueError(f"kind 必须为 'structural'，实际 {raw.get('kind')!r}")
    case_id = raw["case_id"]
    if not isinstance(case_id, str):
        raise ValueError("case_id 必须是字符串")
    validate_case_id(case_id)
    cfg = resolve_defaults(defaults, structural_defaults)
    fields = parse_mechanical_spec_fields(
        raw,
        source,
        cfg,
        plan_factory=RefinementPlan,
        method_plan_factory=BodyMethodPlan,
        element_orders=ELEMENT_ORDERS,
    )
    return StructuralMeshSpec(
        schema_version="1.0",
        kind="structural",
        case_id=case_id,
        source_path=source,
        **fields,
    )


def load_structural_spec(path: str | Path, *, defaults: Mapping[str, Any] | None = None) -> StructuralMeshSpec:
    source = Path(path).expanduser().resolve()
    raw = load_yaml_mapping(source, label=_LABEL)
    return _parse_structural_spec(raw, source, defaults=defaults)
