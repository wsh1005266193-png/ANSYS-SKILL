"""Offline post-processing helpers for ANSYS result files (no solver, no licence)."""

import importlib
from typing import Any

from .rst_reader import (
    STRESS_COMPONENT_LABELS,
    TRANSLATIONAL_DOFS,
    RstFieldError,
    RstFormatError,
    RstReadError,
    displacement_magnitude,
    equivalent_stress,
    extract_equivalent_stress_extrema,
    extract_nodal_displacement_max,
    list_result_sets,
    locate_top_peak_nodes,
    read_model_metadata,
    summarize_displacement,
    summarize_element_stress,
    summarize_nodal_stress,
    summarize_rst,
)

# Heavy/optional helpers are imported lazily: ``peak`` needs PyYAML and
# ``viz_export`` needs numpy/surface extraction, while callers who only inspect
# metadata or list result sets should not pay for them at package import time.
_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "VizExportError": (".viz_export", "VizExportError"),
    "export_run_viz": (".viz_export", "export_run_viz"),
    "locate_stress_peak": (".peak", "locate_stress_peak"),
}

__all__ = [
    "STRESS_COMPONENT_LABELS",
    "TRANSLATIONAL_DOFS",
    "RstFieldError",
    "RstFormatError",
    "RstReadError",
    "VizExportError",
    "displacement_magnitude",
    "equivalent_stress",
    "export_run_viz",
    "extract_equivalent_stress_extrema",
    "extract_nodal_displacement_max",
    "list_result_sets",
    "locate_stress_peak",
    "locate_top_peak_nodes",
    "read_model_metadata",
    "summarize_displacement",
    "summarize_element_stress",
    "summarize_nodal_stress",
    "summarize_rst",
]


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attribute = target
    value = getattr(importlib.import_module(module_name, __name__), attribute)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
