"""Mechanical quantity parsing shared by the pipeline and verification modules."""

from __future__ import annotations

import math
import re
from typing import Any

# Mechanical Quantity strings look like "1.2E-02 [mm]" or "95.0 [Pa]"; bare
# numbers are accepted as already being in the target SI unit family.
QUANTITY_RE = re.compile(
    r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?)\s*"
    r"(?:\[\s*([^\]]+?)\s*\])?\s*$"
)
# Single source of truth for unit conversion.  Case-sensitive exact table
# (Mechanical convention: MN = mega-newton, mN = milli-newton; both would
# collide after .lower()).  Keys are matched against the unit text with spaces
# removed, preserving case.  Micro aliases accept ASCII "u", U+00B5 (MICRO SIGN)
# and U+03BC (GREEK SMALL LETTER MU).
_UNIT_FACTORS_EXACT: dict[str, dict[str, tuple[float, float]]] = {
    "length_m": {
        "m": (1.0, 0.0),
        "mm": (1e-3, 0.0),
        "cm": (1e-2, 0.0),
        "um": (1e-6, 0.0),
        "µm": (1e-6, 0.0),
        "μm": (1e-6, 0.0),
        "in": (0.0254, 0.0),
    },
    "stress_pa": {
        "Pa": (1.0, 0.0),
        "kPa": (1e3, 0.0),
        "MPa": (1e6, 0.0),
        "GPa": (1e9, 0.0),
        "uPa": (1e-6, 0.0),
        "µPa": (1e-6, 0.0),
        "μPa": (1e-6, 0.0),
        "N/m^2": (1.0, 0.0),
        "N/mm^2": (1e6, 0.0),
        "Nmm^-2": (1e6, 0.0),
    },
    "force_n": {
        "N": (1.0, 0.0),
        "kN": (1e3, 0.0),
        "MN": (1e6, 0.0),
        "mN": (1e-3, 0.0),
        "uN": (1e-6, 0.0),
        "µN": (1e-6, 0.0),
        "μN": (1e-6, 0.0),
    },
    "temperature_c": {
        "C": (1.0, 0.0),
        "°C": (1.0, 0.0),
        "degC": (1.0, 0.0),
        "K": (1.0, -273.15),
    },
    "frequency_hz": {
        "Hz": (1.0, 0.0),
        "kHz": (1e3, 0.0),
    },
    "volume_m3": {
        # Mechanical volume quantity renders as "[m m m]" (m^3); spaces are
        # removed before lookup, so "mmm" is intentional, not a typo.
        "mmm": (1.0, 0.0),
        "mmmmmm": (1e-9, 0.0),
        "m^3": (1.0, 0.0),
        "mm^3": (1e-9, 0.0),
        "mm3": (1e-9, 0.0),
        "cm^3": (1e-6, 0.0),
        "cm3": (1e-6, 0.0),
    },
    "mass_kg": {
        "kg": (1.0, 0.0),
        "g": (1e-3, 0.0),
        "mg": (1e-6, 0.0),
    },
    "percent": {
        "%": (1.0, 0.0),
        "percent": (1.0, 0.0),
    },
}

# Lowercased keys that are ambiguous between distinct exact-case units.  Force
# "mn" is excluded from the fallback because it could mean either MN or mN;
# callers must write the exact case.  Any other unexpected lowercase collision
# fails fast at import time instead of silently picking one factor.
_SAFE_LOWER_EXCLUDED: dict[str, frozenset[str]] = {
    "force_n": frozenset({"mn"}),
}


def _build_safe_lower_table() -> dict[str, dict[str, tuple[float, float]]]:
    safe: dict[str, dict[str, tuple[float, float]]] = {}
    for family, entries in _UNIT_FACTORS_EXACT.items():
        excluded = _SAFE_LOWER_EXCLUDED.get(family, frozenset())
        lowered: dict[str, tuple[float, float]] = {}
        for key, spec in entries.items():
            lower_key = key.lower()
            if lower_key in excluded:
                continue
            previous = lowered.get(lower_key)
            if previous is not None and previous != spec:
                raise RuntimeError(
                    f"ambiguous case-insensitive unit {key!r} in family {family!r}"
                )
            lowered[lower_key] = spec
        safe[family] = lowered
    return safe


# Exact-case table and case-insensitive fallback view are both derived from
# the single table above so they cannot drift apart.
UNIT_FACTORS: dict[str, dict[str, tuple[float, float]]] = {
    family: dict(entries) for family, entries in _UNIT_FACTORS_EXACT.items()
}
UNIT_FACTORS_SAFE_LOWER: dict[str, dict[str, tuple[float, float]]] = (
    _build_safe_lower_table()
)


def parse_quantity(value: Any, unit_family: str) -> float | None:
    """Parse a Mechanical quantity string and convert it to the target SI unit.

    Returns None for missing values, non-finite numbers, malformed text or an
    unknown unit. Silent unit mismatches (e.g. treating [mm] as [m]) are
    forbidden: unitless strings are kept as already being in the target unit,
    but any explicit unit outside the known table is rejected.
    """

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    match = QUANTITY_RE.match(str(value))
    if not match:
        return None
    number = float(match.group(1))
    if not math.isfinite(number):
        return None
    unit = match.group(2)
    if unit is None:
        return number
    unit_key = unit.strip().replace(" ", "")
    family = UNIT_FACTORS.get(unit_family, {})
    spec = family.get(unit_key)
    if spec is None:
        spec = UNIT_FACTORS_SAFE_LOWER.get(unit_family, {}).get(unit_key.lower())
    if spec is None:
        return None
    factor, offset = spec
    result = number * factor + offset
    return result if math.isfinite(result) else None
