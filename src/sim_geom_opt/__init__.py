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
from .optimizer import OptimizationResult, optimize_file

__version__ = "0.1.0"

__all__ = [
    "MODES",
    "FeatureRules",
    "ModeProfile",
    "OptimizationResult",
    "ProtectedRegion",
    "RuntimeConfig",
    "Tolerances",
    "load_config",
    "normalize_mode",
    "optimize_file",
]

