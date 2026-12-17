"""Thermal mesh module: independent solid (Mechanical) and fluid (Fluent) branches."""

from .contract import ThermalSolidMeshSpec, load_thermal_spec

__all__ = ["ThermalSolidMeshSpec", "load_thermal_spec"]
