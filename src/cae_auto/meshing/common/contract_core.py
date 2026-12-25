"""Shared mechanical mesh-spec parsing for structural and thermal.solid.

The structural and solid-thermal contracts have the same fields and validation
rules; only the domain identity (``kind``/``medium``), allowed/required keys,
defaults loader and dataclass wrapper differ. This module keeps the shared
field parsing in one place; domain contracts pass their backend plan factories
(``RefinementPlan`` / ``BodyMethodPlan``) so ``common`` never imports
``backends``.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from .geometry import validate_raw_length_unit
from .methods import parse_methods
from .quality import merge_quality_gates
from .refinements import parse_refinements, require_number
from .selectors import validate_face_selectors


def resolve_defaults(
    defaults: Mapping[str, Any] | None,
    loader: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    """Deep-copy caller overrides or load the domain defaults; never mutate input."""
    return copy.deepcopy(dict(defaults)) if defaults is not None else loader()


def validate_spec_keys(
    raw: Mapping[str, Any],
    *,
    label: str,
    required_keys: set[str] | frozenset[str],
    allowed_keys: set[str] | frozenset[str],
) -> None:
    missing = sorted(set(required_keys) - set(raw))
    extra = sorted(set(raw) - set(allowed_keys))
    if missing:
        raise ValueError(f"{label} 缺少必需键: {missing}")
    if extra:
        raise ValueError(f"{label} 含未知键: {extra}；允许键 {sorted(allowed_keys)}")


def parse_mechanical_spec_fields(
    raw: Mapping[str, Any],
    source: Path,
    cfg: Mapping[str, Any],
    *,
    plan_factory: Callable[..., Any],
    method_plan_factory: Callable[..., Any],
    element_orders: Sequence[str],
) -> dict[str, Any]:
    """Parse and validate the fields shared by structural and thermal.solid specs.

    Raises the same ``ValueError``/``FileNotFoundError`` messages as the two
    former per-domain implementations.
    """
    model_value = raw["model"]
    if not isinstance(model_value, str) or not model_value.strip():
        raise ValueError("model 必须是非空路径字符串")
    model_candidate = Path(model_value).expanduser()
    model_path = (
        (source.parent / model_candidate).resolve()
        if not model_candidate.is_absolute()
        else model_candidate.resolve()
    )
    if not model_path.is_file():
        raise FileNotFoundError(f"model 不存在: {model_path}")

    raw_size = raw.get("global_size_mm", "auto")
    if raw_size is None or (isinstance(raw_size, str) and raw_size.strip().lower() == "auto"):
        global_size_mm: float | None = None
    elif isinstance(raw_size, str):
        raise ValueError(f"global_size_mm 只能是数值或 'auto'，实际 {raw_size!r}")
    else:
        global_size_mm = require_number(raw_size, "global_size_mm", minimum=1e-9)

    inventory_value = raw.get("inventory")
    inventory_path: Path | None
    if inventory_value is None:
        if global_size_mm is None:
            candidate = (source.parent / "observed_inventory.json").resolve()
            if not candidate.is_file():
                raise ValueError(
                    "global_size_mm=auto 需要几何盘点: 请在 spec 中给出 inventory 路径，或在 spec 同目录放置 observed_inventory.json，或直接给出 global_size_mm"
                )
            inventory_path = candidate
        else:
            inventory_path = None
    else:
        if not isinstance(inventory_value, str) or not inventory_value.strip():
            raise ValueError("inventory 必须是非空路径字符串或省略")
        candidate = Path(inventory_value).expanduser()
        inventory_path = (
            (source.parent / candidate).resolve()
            if not candidate.is_absolute()
            else candidate.resolve()
        )
        if not inventory_path.is_file():
            raise FileNotFoundError(f"inventory 不存在: {inventory_path}")

    growth_rate = require_number(
        raw.get("growth_rate", cfg["growth_rate"]),
        "growth_rate",
        minimum=1.0,
        maximum=5.0,
    )
    curvature_angle = require_number(
        raw.get("curvature_normal_angle_deg", cfg["curvature_normal_angle_deg"]),
        "curvature_normal_angle_deg",
        minimum=1.0,
        maximum=179.0,
    )
    capture_curvature = raw.get("capture_curvature", cfg.get("capture_curvature", True))
    if not isinstance(capture_curvature, bool):
        raise ValueError("capture_curvature 必须是布尔值 true/false")
    element_order = raw.get("element_order", cfg["element_order"])
    if element_order not in element_orders:
        raise ValueError(f"element_order 必须是 {list(element_orders)} 之一，实际 {element_order!r}")
    quality_plots = raw.get("quality_plots", cfg.get("quality_plots", "primary"))
    if quality_plots not in ("primary", "all", "none"):
        raise ValueError(f"quality_plots 必须是 'primary' | 'all' | 'none'，实际 {quality_plots!r}")
    size_strategy = raw.get("size_strategy", cfg.get("size_strategy", "legacy"))
    if size_strategy not in ("legacy", "auto_v2"):
        raise ValueError(f"size_strategy 必须是 'legacy' | 'auto_v2'，实际 {size_strategy!r}")
    method = raw.get("method", cfg.get("mesh_method", "program_controlled"))
    if method not in (
        "program_controlled",
        "automatic",
        "sweep",
        "hex_dominant",
        "multi_zone",
        "tetra_patch_conforming",
        "tetra_patch_independent",
    ):
        raise ValueError(f"method 非法: {method!r}")
    raw_methods = parse_methods(raw.get("methods"), label="methods")
    methods = tuple(
        method_plan_factory(method=item["method"], body_indices=tuple(item["body_indices"]))
        for item in raw_methods
    )
    for item in methods:
        item.validate()
    gate_mode = raw.get("gate_mode", cfg.get("gate_mode", "strict"))
    if gate_mode not in ("strict", "balanced"):
        raise ValueError(f"gate_mode 必须是 'strict' | 'balanced'，实际 {gate_mode!r}")
    use_adaptive_sizing = raw.get("use_adaptive_sizing", cfg.get("use_adaptive_sizing", False))
    if not isinstance(use_adaptive_sizing, bool):
        raise ValueError("use_adaptive_sizing 必须是布尔值 true/false")
    mesh_optimization = raw.get("mesh_optimization", False)
    if not isinstance(mesh_optimization, bool):
        raise ValueError("mesh_optimization 必须是布尔值 true/false")
    raw_target_quality = raw.get("target_quality")
    target_quality: float | None = None
    if raw_target_quality is not None:
        target_quality = require_number(raw_target_quality, "target_quality", minimum=1e-9, maximum=1.0)
        if target_quality <= 0.0:
            raise ValueError(f"target_quality 必须 > 0，实际 {raw_target_quality!r}")
    auto_refine = raw.get("auto_refine", False)
    if not isinstance(auto_refine, bool):
        raise ValueError("auto_refine 必须是布尔值 true/false")
    face_selectors = tuple(validate_face_selectors(raw.get("face_selectors")))
    if (auto_refine or face_selectors) and inventory_path is None:
        raise ValueError("给出 auto_refine/face_selectors 时必须同时提供 inventory")
    quality_gates = merge_quality_gates(cfg["quality_gates"], raw.get("quality_gates"))
    refinement_factor = require_number(
        raw.get("refinement_factor", cfg["refinement_factor"]),
        "refinement_factor",
        minimum=1.05,
        maximum=3.0,
    )
    refinements = parse_refinements(raw.get("refinements"), plan_factory=plan_factory)
    if refinements and inventory_path is None:
        raise ValueError("给出 refinements 时必须同时提供 inventory（用于预检 body 范围与 face id 是否属于当前盘点）")
    raw_length_unit = validate_raw_length_unit(raw.get("raw_length_unit", "mm"))
    allow_unverified_inventory = raw.get("allow_unverified_inventory", False)
    if not isinstance(allow_unverified_inventory, bool):
        raise ValueError("allow_unverified_inventory 必须是布尔值 true/false")

    return {
        "model_path": model_path,
        "inventory_path": inventory_path,
        "global_size_mm": global_size_mm,
        "growth_rate": growth_rate,
        "curvature_normal_angle_deg": curvature_angle,
        "capture_curvature": capture_curvature,
        "element_order": str(element_order),
        "refinements": refinements,
        "quality_gates": quality_gates,
        "refinement_factor": refinement_factor,
        "raw_length_unit": raw_length_unit,
        "allow_unverified_inventory": allow_unverified_inventory,
        "quality_plots": str(quality_plots),
        "size_strategy": str(size_strategy),
        "method": str(method),
        "methods": methods,
        "gate_mode": str(gate_mode),
        "use_adaptive_sizing": use_adaptive_sizing,
        "mesh_optimization": mesh_optimization,
        "target_quality": target_quality,
        "auto_refine": auto_refine,
        "face_selectors": face_selectors,
    }


__all__ = [
    "parse_mechanical_spec_fields",
    "resolve_defaults",
    "validate_spec_keys",
]
