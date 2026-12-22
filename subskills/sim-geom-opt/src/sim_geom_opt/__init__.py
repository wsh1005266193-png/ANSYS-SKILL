"""Load-aware CAD geometry pre-processing for ANSYS structural and thermal analyses."""

from .config import (
    MODES,
    FeatureRules,
    ModeProfile,
    ProtectedRegion,
    RuntimeConfig,
    Tolerances,
    load_config,
    normalize_mode,
)
from .optimizer import AssemblyResult, OptimizationResult, assemble_files, optimize_file

__version__ = "0.1.3"

__all__ = [
    "MODES",
    "AssemblyResult",
    "FeatureRules",
    "ModeProfile",
    "OptimizationResult",
    "ProtectedRegion",
    "RuntimeConfig",
    "Tolerances",
    "assemble_files",
    "load_config",
    "normalize_mode",
    "optimize_file",
]
