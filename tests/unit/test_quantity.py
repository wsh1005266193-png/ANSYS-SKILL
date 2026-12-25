"""Unit tests for cae_auto.quantity unit parsing (P2-17 single-source tables)."""

from __future__ import annotations

import math

import pytest

from cae_auto.quantity import (
    UNIT_FACTORS,
    UNIT_FACTORS_SAFE_LOWER,
    parse_quantity,
)


def test_exact_and_lower_unit_tables_share_entries() -> None:
    # Both public views must agree wherever a lowercase key is not explicitly
    # excluded (force "mn" is ambiguous between MN and mN).
    for family, entries in UNIT_FACTORS.items():
        safe_lower = UNIT_FACTORS_SAFE_LOWER[family]
        for key, spec in entries.items():
            lower_key = key.lower()
            if family == "force_n" and lower_key == "mn":
                assert lower_key not in safe_lower
                continue
            assert safe_lower[lower_key] == spec
    # Explicit micro aliases exist in both exact and lower-case views.
    assert UNIT_FACTORS["force_n"]["µN"] == pytest.approx((1e-6, 0.0))
    assert UNIT_FACTORS["force_n"]["μN"] == pytest.approx((1e-6, 0.0))
    assert UNIT_FACTORS_SAFE_LOWER["force_n"]["µn"] == pytest.approx((1e-6, 0.0))
    assert UNIT_FACTORS_SAFE_LOWER["force_n"]["μn"] == pytest.approx((1e-6, 0.0))


@pytest.mark.parametrize(
    "text, family, expected",
    [
        ("1 [µN]", "force_n", 1e-6),
        ("1 [μN]", "force_n", 1e-6),
        ("1 [uN]", "force_n", 1e-6),
        ("1 [µn]", "force_n", 1e-6),
        ("1 [μn]", "force_n", 1e-6),
        ("1 [MN]", "force_n", 1e6),
        ("1 [mN]", "force_n", 1e-3),
        ("1 [kN]", "force_n", 1e3),
        ("1 [N]", "force_n", 1.0),
        ("1 [µPa]", "stress_pa", 1e-6),
        ("1 [μPa]", "stress_pa", 1e-6),
        ("1 [uPa]", "stress_pa", 1e-6),
        ("1.2E-02 [mm]", "length_m", 1.2e-5),
        ("298.15 [K]", "temperature_c", 25.0),
        ("4.225 [m m m]", "volume_m3", 4.225),
        ("4.225 [mm mm mm]", "volume_m3", 4.225e-9),
        ("1 [MPa]", "stress_pa", 1e6),
        ("1 [kpa]", "stress_pa", 1e3),
    ],
)
def test_parse_quantity_conversions_and_micro_aliases(
    text: str, family: str, expected: float
) -> None:
    assert parse_quantity(text, family) == pytest.approx(expected)


@pytest.mark.parametrize(
    "text, family",
    [
        ("1 [mn]", "force_n"),  # ambiguous MN vs mN stays rejected
        ("1 [furlong]", "length_m"),
        ("1 [lbf]", "force_n"),
        ("nan [m]", "length_m"),
        ("inf [m]", "length_m"),
        ("abc", "length_m"),
    ],
)
def test_parse_quantity_rejects_unknown_ambiguous_or_nonfinite(
    text: str, family: str
) -> None:
    assert parse_quantity(text, family) is None


def test_parse_quantity_handles_numeric_bool_and_missing() -> None:
    assert parse_quantity(None, "length_m") is None
    assert parse_quantity(True, "length_m") is None
    assert parse_quantity(2.5, "stress_pa") == pytest.approx(2.5)
    assert parse_quantity(math.inf, "stress_pa") is None
    assert parse_quantity("1 [mm]", "unknown_family") is None
