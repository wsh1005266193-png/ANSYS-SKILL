"""Shared Mechanical readback parsing helpers (P2-21).

Used by both the mesh-only backend (:mod:`cae_auto.meshing.backends.mechanical_mesh`)
and the ``case.mesh`` readback checker (:mod:`cae_auto.meshing.common.case_controls`)
so length/number/boolean parsing and Mechanical display-name tables have one
source of truth.  Pure functions only: no I/O, no ANSYS imports.
"""

from __future__ import annotations

import math
import re
from typing import Any

_QTY = re.compile(
    r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$"
)
LENGTH_FACTORS = {
    "m": 1000.0,
    "mm": 1.0,
    "cm": 10.0,
    "um": 0.001,
    "micron": 0.001,
    "in": 25.4,
    "mil": 0.0254,
    "ft": 304.8,
    "yd": 914.4,
}
ORDER_DISPLAY = {
    "quadratic": "Quadratic",
    "linear": "Linear",
    "program_controlled": "ProgramControlled",
}
SIZING_NAMES = {
    "body": ("Body Sizing", "几何体尺寸调整"),
    "face": ("Face Sizing", "面尺寸调整"),
}


def parse_length_mm(value: Any) -> float | None:
    """Parse a Mechanical Quantity string like ``'0.002 [m]'`` into mm.

    A missing or unrecognized unit fails closed (returns ``None``) instead of
    silently assuming millimetres: Mechanical readbacks without a unit could
    be in the active length unit, so guessing would make size gates unreliable.
    Comma decimals are rejected as ambiguous (``1,234`` vs ``1.234``).
    """
    if not isinstance(value, str):
        return None
    match = _QTY.match(value)
    if not match:
        return None
    unit = (match.group(2) or "").strip().lower().replace("\u00b5", "u").replace("\u03bc", "u")
    if not unit:
        return None
    factor = LENGTH_FACTORS.get(unit)
    if factor is None:
        return None
    number = float(match.group(1))
    if not math.isfinite(number):
        return None
    return number * factor


def parse_number(value: Any) -> float | None:
    """Parse a plain number or the leading token of a Mechanical string."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text.split()[0])
        except (ValueError, IndexError):
            return None
        return number if math.isfinite(number) else None
    return None


def parse_bool_text(value: Any) -> bool | None:
    """Parse a Mechanical boolean readback case-insensitively.

    Accepts real ``bool`` values and strings ``true``/``false`` after
    ``strip().lower()``.  Anything else (missing, numeric, localized enum) is
    returned as ``None`` so callers stay fail-closed.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text == "true":
            return True
        if text == "false":
            return False
    return None


def close_enough(
    actual: float | None,
    expected: float,
    *,
    rel: float = 1e-4,
    abs_floor: float = 1e-9,
) -> bool:
    """Relative tolerance with an absolute floor; missing actual fails closed."""
    return actual is not None and abs(actual - expected) <= max(
        abs_floor, rel * abs(expected)
    )


__all__ = [
    "LENGTH_FACTORS",
    "ORDER_DISPLAY",
    "SIZING_NAMES",
    "close_enough",
    "parse_bool_text",
    "parse_length_mm",
    "parse_number",
]
