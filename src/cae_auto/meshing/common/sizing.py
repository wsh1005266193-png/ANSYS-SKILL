"""Pure sizing rules: auto global size from geometry and the 3-level size ladder."""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any, Mapping

from .geometry import GeometrySummary

LEVELS = ("coarse", "medium", "fine")


def _finite_positive(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{label} 必须是有限正数，实际 {value!r}")
    return number


def validate_level(level: str) -> str:
    if level not in LEVELS:
        raise ValueError(f"level 必须是 {list(LEVELS)} 之一，实际 {level!r}")
    return level


def size_factor_for_level(level: str, refinement_factor: float) -> float:
    """Coarse is larger than medium; fine is smaller. Factor must be > 1."""
    validate_level(level)
    factor = _finite_positive(refinement_factor, "refinement_factor")
    if factor <= 1.0:
        raise ValueError(f"refinement_factor 必须大于 1，实际 {factor}")
    if level == "coarse":
        return factor
    if level == "medium":
        return 1.0
    return 1.0 / factor


def derive_base_global_size_mm(summary: GeometrySummary, auto_cfg: Mapping[str, Any]) -> tuple[float, dict[str, Any]]:
    """Derive the medium-level global size from bbox diagonal and thinnest body extent.

    ``min(bbox_diagonal / divisor, thinnest_extent / cells)`` clamped to the
    configured bounds. Returns (size_mm, rationale).
    """
    divisor = _finite_positive(auto_cfg["bbox_diagonal_divisor"], "auto_size.bbox_diagonal_divisor")
    cells = _finite_positive(auto_cfg["min_extent_cells"], "auto_size.min_extent_cells")
    lower = _finite_positive(auto_cfg["lower_bound_mm"], "auto_size.lower_bound_mm")
    upper = _finite_positive(auto_cfg["upper_bound_mm"], "auto_size.upper_bound_mm")
    if lower >= upper:
        raise ValueError(f"auto_size 下界必须小于上界: {lower} >= {upper}")

    bbox_based = summary.bbox_diagonal_mm / divisor
    thin_based = summary.min_body_extent_mm / cells
    raw = min(bbox_based, thin_based)
    clamped = min(max(raw, lower), upper)
    rationale: dict[str, Any] = {
        "mode": "auto",
        "formula": "min(bbox_diagonal_mm / bbox_diagonal_divisor, min_body_extent_mm / min_extent_cells), clamped to [lower_bound_mm, upper_bound_mm]",
        "bbox_diagonal_mm": summary.bbox_diagonal_mm,
        "bbox_diagonal_divisor": divisor,
        "bbox_based_mm": bbox_based,
        "min_body_extent_mm": summary.min_body_extent_mm,
        "min_extent_cells": cells,
        "thin_based_mm": thin_based,
        "raw_mm": raw,
        "lower_bound_mm": lower,
        "upper_bound_mm": upper,
        "clamped": clamped != raw,
        "result_mm": clamped,
    }
    return clamped, rationale


def explicit_size_rationale(size_mm: float) -> dict[str, Any]:
    size = _finite_positive(size_mm, "global_size_mm")
    return {"mode": "explicit", "result_mm": size, "note": "全局尺寸由 spec 显式给出（视为 medium 档基础尺寸）"}


def scale_sizes_for_level(
    base_global_size_mm: float,
    refinement_sizes_mm: Mapping[str, float] | list[float],
    *,
    level: str,
    refinement_factor: float,
) -> tuple[float, Mapping[str, float] | list[float], dict[str, Any]]:
    """Scale base sizes to a study level; records the factor actually applied.

    Mapping inputs keep their keys (returned mapping has the same insertion
    order and keys); sequence inputs return a list in input order.  Callers
    that need the refinement-to-size correspondence can therefore pass a
    mapping without losing audit identity.
    """
    factor = size_factor_for_level(level, refinement_factor)
    base = _finite_positive(base_global_size_mm, "base_global_size_mm")
    if isinstance(refinement_sizes_mm, (str, bytes)) or not isinstance(refinement_sizes_mm, Iterable):
        raise ValueError(
            "refinement_sizes_mm 必须是 mapping 或尺寸序列，实际 "
            f"{type(refinement_sizes_mm).__name__}"
        )
    is_mapping = isinstance(refinement_sizes_mm, Mapping)
    scaled_refinements: Mapping[str, float] | list[float]
    if is_mapping:
        scaled_map: dict[str, float] = {}
        for key, value in refinement_sizes_mm.items():
            size = _finite_positive(value, f"refinement_sizes_mm[{key!r}]")
            scaled_map[key] = size * factor
        scaled_refinements = scaled_map
    else:
        sizes = [
            _finite_positive(value, f"refinement_sizes_mm[{index}]")
            for index, value in enumerate(refinement_sizes_mm)
        ]
        scaled_refinements = [s * factor for s in sizes]
    scaled_global = base * factor
    audit = {
        "level": level,
        "refinement_factor": float(refinement_factor),
        "size_factor": factor,
        "base_global_size_mm": base,
        "level_global_size_mm": scaled_global,
        "rule": "coarse=h*r, medium=h, fine=h/r; all explicit refinements scale by the same factor",
    }
    return scaled_global, scaled_refinements, audit
