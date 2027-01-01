"""Numerical consistency checks for initial results vs post-update readback.

Implements the D2 contract: normalize Mechanical quantity strings to SI,
compare metrics that exist in both ``results.json`` and
``results_after_update.json``, and keep 1x baseline / 4x scaled random-vibration
results in separate groups.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from cae_auto.quantity import QUANTITY_RE, parse_quantity

_DEFAULT_REL_TOL = 1e-4
_DEFAULT_ABS_TOL = 1e-12


@dataclass(frozen=True)
class MetricSpec:
    key: str
    unit_family: str
    initial: Callable[[Mapping[str, Any]], Any] | None
    readback: Callable[[Mapping[str, Any]], Any]
    readback_only: bool = False


@dataclass(frozen=True)
class ReadbackComparison:
    route: str
    rel_tol: float
    abs_tol: float
    ok: bool | None
    compared_count: int
    metrics: dict[str, dict[str, Any]]
    mismatches: tuple[dict[str, Any], ...]
    unverified: tuple[dict[str, Any], ...]
    linearity_4x: dict[str, Any]
    readback_only_count: int = 0

    def classification(self) -> str:
        """Classify readback evidence as complete_verified/partial_unverified/mismatch/unavailable."""
        if self.mismatches:
            return "mismatch"
        if self.compared_count == 0 and self.readback_only_count == 0:
            # Setup-only initial readback (e.g. thermal_structural_one_way where the
            # initial results.json is captured before solution): post-solve metrics
            # exist but no initial solution values are available to cross-check.
            # Report partial_unverified (limited adoption), never complete_verified
            # and never a fatal "unavailable" that discards a valid solved run.
            if any(
                isinstance(item, Mapping)
                and item.get("status") == "missing_initial"
                and item.get("readback_value_si") is not None
                for item in self.unverified
            ):
                return "partial_unverified"
            return "unavailable"
        if self.compared_count > 0 and not self.unverified and self.readback_only_count == 0:
            return "complete_verified"
        return "partial_unverified"

    def to_dict(self) -> dict[str, Any]:
        status = self.classification()
        return {
            "status": status,
            "classification": status,
            "route": self.route,
            "rel_tol": self.rel_tol,
            "abs_tol": self.abs_tol,
            "ok": self.ok,
            "complete_verified": status == "complete_verified",
            "compared_count": self.compared_count,
            "readback_only_count": self.readback_only_count,
            "unverified_count": len(self.unverified),
            "unverified_metrics": [
                item.get("metric") for item in self.unverified if isinstance(item, Mapping)
            ],
            "readback_only_metrics": [
                key
                for key, entry in self.metrics.items()
                if entry.get("status") == "readback_only"
            ],
            "metrics": self.metrics,
            "mismatches": list(self.mismatches),
            "unverified": list(self.unverified),
            "linearity_4x": self.linearity_4x,
        }


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None and mapping[key] != "":
            return mapping[key]
    return None


def _flat(*keys: str) -> Callable[[Mapping[str, Any]], Any]:
    return lambda payload: _first(payload, *keys)


def _rows(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows: list[Mapping[str, Any]] = []
    for container in ("results", "solution_results"):
        value = payload.get(container)
        if isinstance(value, list):
            rows.extend(row for row in value if isinstance(row, Mapping))
    return rows


def _row_value(kind: str, *fields: str) -> Callable[[Mapping[str, Any]], Any]:
    wanted = kind.lower()

    def extract(payload: Mapping[str, Any]) -> Any:
        for row in _rows(payload):
            if str(row.get("kind", "")).lower() != wanted:
                continue
            for field in fields:
                if field in row and row[field] not in (None, ""):
                    return row[field]
        return None

    return extract


def _force_total_from_rows(payload: Mapping[str, Any]) -> Any:
    for row in _rows(payload):
        if str(row.get("kind", "")).lower() != "forcereaction":
            continue
        for field in ("Total", "total"):
            if row.get(field) not in (None, ""):
                return row[field]
        components = []
        for names in (
            ("XAxis", "x_axis"),
            ("YAxis", "y_axis"),
            ("ZAxis", "z_axis"),
        ):
            value = _first(row, *names)
            parsed = parse_quantity(value, "force_n")
            if parsed is None:
                components = []
                break
            components.append(parsed)
        if len(components) == 3:
            magnitude = math.sqrt(sum(item * item for item in components))
            return f"{magnitude:.17g} [N]"
    return _first(payload, "static_ForceReaction_total", "structural_result_ForceReaction_total")


def _thermal_row(field: str) -> Callable[[Mapping[str, Any]], Any]:
    def extract(payload: Mapping[str, Any]) -> Any:
        for row in _rows(payload):
            if str(row.get("kind", "")).lower() == "temperatureresult":
                value = row.get(field)
                if value not in (None, ""):
                    return value
        fallback = {
            "maximum": ("max_temperature", "thermal_result_TemperatureResult_maximum"),
            "minimum": ("min_temperature", "thermal_result_TemperatureResult_minimum"),
            "average": ("avg_temperature", "thermal_result_TemperatureResult_average"),
        }[field]
        return _first(payload, *fallback)

    return extract


def _static_rows_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "max_total_deformation_m",
            "length_m",
            _flat("max_total_deformation"),
            _row_value("TotalDeformation", "maximum"),
        ),
        MetricSpec(
            "max_equivalent_stress_Pa",
            "stress_pa",
            _flat("max_equivalent_stress"),
            _row_value("EquivalentStress", "maximum"),
        ),
        MetricSpec(
            "reaction_total_N",
            "force_n",
            _flat("reaction_total"),
            _force_total_from_rows,
        ),
    ]


def _thermal_static_chain_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "temperature_max_C",
            "temperature_c",
            _flat(
                "thermal_result_TemperatureResult_maximum",
                "max_temperature",
                "temperature_max_C",
            ),
            _flat("thermal_result_TemperatureResult_maximum"),
        ),
        MetricSpec(
            "temperature_min_C",
            "temperature_c",
            _flat(
                "thermal_result_TemperatureResult_minimum",
                "min_temperature",
                "temperature_min_C",
            ),
            _flat("thermal_result_TemperatureResult_minimum"),
        ),
        MetricSpec(
            "temperature_avg_C",
            "temperature_c",
            _flat(
                "thermal_result_TemperatureResult_average",
                "avg_temperature",
                "temperature_avg_C",
            ),
            _flat("thermal_result_TemperatureResult_average"),
        ),
        MetricSpec(
            "structural_total_deformation_max_m",
            "length_m",
            _flat(
                "structural_result_TotalDeformation_maximum",
                "structural_total_deformation_max_m",
            ),
            _flat("structural_result_TotalDeformation_maximum"),
        ),
        MetricSpec(
            "structural_equivalent_stress_max_Pa",
            "stress_pa",
            _flat(
                "structural_result_EquivalentStress_maximum",
                "structural_equivalent_stress_max_Pa",
            ),
            _flat("structural_result_EquivalentStress_maximum"),
        ),
        MetricSpec(
            "structural_reaction_total_N",
            "force_n",
            _flat(
                "structural_result_ForceReaction_total",
                "structural_reaction_total_N",
            ),
            _flat("structural_result_ForceReaction_total"),
        ),
    ]


def _thermal_structural_one_way_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "temperature_max_C",
            "temperature_c",
            _flat(
                "thermal_result_TemperatureResult_maximum",
                "temperature_max_C",
                "max_temperature",
            ),
            _flat("thermal_result_TemperatureResult_maximum"),
        ),
        MetricSpec(
            "temperature_min_C",
            "temperature_c",
            _flat(
                "thermal_result_TemperatureResult_minimum",
                "temperature_min_C",
                "min_temperature",
            ),
            _flat("thermal_result_TemperatureResult_minimum"),
        ),
        MetricSpec(
            "structural_directional_deformation_max_m",
            "length_m",
            _flat(
                "structural_result_DirectionalDeformation_maximum",
                "structural_directional_deformation_max_m",
            ),
            _flat("structural_result_DirectionalDeformation_maximum"),
        ),
        MetricSpec(
            "structural_equivalent_stress_max_Pa",
            "stress_pa",
            _flat(
                "structural_result_EquivalentStress_maximum",
                "structural_equivalent_stress_max_Pa",
            ),
            _flat("structural_result_EquivalentStress_maximum"),
        ),
    ]


def _prestressed_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "static_total_deformation_max_m",
            "length_m",
            _flat("static_total_deformation_maximum"),
            _flat("static_result_TotalDeformation_maximum"),
        ),
        MetricSpec(
            "static_equivalent_stress_max_Pa",
            "stress_pa",
            _flat("static_equivalent_stress_maximum"),
            _flat("static_result_EquivalentStress_maximum"),
        ),
        MetricSpec(
            "static_reaction_total_N",
            "force_n",
            _flat("static_reaction_total"),
            _flat("static_result_ForceReaction_total"),
        ),
    ]


def _prestressed_rv_specs() -> list[MetricSpec]:
    return _prestressed_specs() + [
        MetricSpec(
            "random_1sigma_directional_deformation_m",
            "length_m",
            _flat("baseline_rv_directional_deformation_maximum"),
            _flat("spectrum_result_DirectionalDeformation_maximum"),
        ),
        MetricSpec(
            "random_1sigma_equivalent_stress_Pa",
            "stress_pa",
            _flat("baseline_rv_equivalent_stress_maximum"),
            _flat("spectrum_result_EquivalentStressPSD_maximum"),
        ),
    ]


def _random_vibration_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "random_1sigma_directional_deformation_m",
            "length_m",
            _flat("baseline_rv_directional_deformation_maximum"),
            _flat("spectrum_result_DirectionalDeformation_maximum"),
        ),
        MetricSpec(
            "random_1sigma_equivalent_stress_Pa",
            "stress_pa",
            _flat("baseline_rv_equivalent_stress_maximum"),
            _flat("spectrum_result_EquivalentStressPSD_maximum"),
        ),
    ]


def _response_spectrum_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "shock_directional_deformation_max_m",
            "length_m",
            _flat("final_rs_directional_deformation_maximum"),
            _flat("responsespectrum_result_DirectionalDeformation_maximum"),
        ),
        MetricSpec(
            "shock_equivalent_stress_max_Pa",
            "stress_pa",
            _flat("final_rs_equivalent_stress_maximum"),
            _flat("responsespectrum_result_EquivalentStressRS_maximum"),
        ),
    ]


def _harmonic_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "harmonic_total_deformation_max_m",
            "length_m",
            _flat("harmonic_total_deformation_maximum"),
            _flat("harmonic_result_TotalDeformation_Maximum"),
        ),
        MetricSpec(
            "harmonic_equivalent_stress_max_Pa",
            "stress_pa",
            _flat("harmonic_equivalent_stress_maximum"),
            _flat("harmonic_result_EquivalentStress_Maximum"),
        ),
        MetricSpec(
            "harmonic_peak_frequency_Hz",
            "frequency_hz",
            _flat("harmonic_total_deformation_reported_frequency"),
            _flat("harmonic_result_TotalDeformation_ReportedFrequency"),
        ),
        MetricSpec(
            "harmonic_peak_stress_frequency_Hz",
            "frequency_hz",
            _flat("harmonic_equivalent_stress_reported_frequency"),
            _flat("harmonic_result_EquivalentStress_ReportedFrequency"),
        ),
    ]


def _transient_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "transient_max_total_deformation_m",
            "length_m",
            _flat("max_total_deformation_over_time", "max_total_deformation"),
            _flat("max_total_deformation_over_time", "max_total_deformation"),
        ),
        MetricSpec(
            "transient_max_equivalent_stress_Pa",
            "stress_pa",
            _flat("max_equivalent_stress_over_time", "max_equivalent_stress"),
            _flat("max_equivalent_stress_over_time", "max_equivalent_stress"),
        ),
    ]


def _shared_model_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "static_total_deformation_max_m",
            "length_m",
            _flat("static_total_deformation_maximum"),
            _flat("static_result_TotalDeformation_maximum", "static_total_deformation_maximum"),
        ),
        MetricSpec(
            "static_equivalent_stress_max_Pa",
            "stress_pa",
            _flat("static_equivalent_stress_maximum"),
            _flat("static_result_EquivalentStress_maximum", "static_equivalent_stress_maximum"),
        ),
        MetricSpec(
            "static_reaction_total_N",
            "force_n",
            _flat("static_reaction_total"),
            _flat("static_result_ForceReaction_total", "static_reaction_total"),
        ),
        MetricSpec(
            "steady_temperature_max_C",
            "temperature_c",
            _flat("steady_temperature_maximum"),
            _flat("steady_result_TemperatureResult_maximum", "steady_temperature_maximum"),
        ),
        MetricSpec(
            "steady_temperature_min_C",
            "temperature_c",
            _flat("steady_temperature_minimum"),
            _flat("steady_result_TemperatureResult_minimum", "steady_temperature_minimum"),
        ),
        MetricSpec(
            "steady_temperature_avg_C",
            "temperature_c",
            _flat("steady_temperature_average"),
            _flat("steady_result_TemperatureResult_average", "steady_temperature_average"),
        ),
        MetricSpec(
            "transient_temperature_max_C",
            "temperature_c",
            _flat("transient_temperature_maximum"),
            _flat("transient_result_TemperatureResult_maximum", "transient_temperature_maximum"),
        ),
        MetricSpec(
            "transient_temperature_min_C",
            "temperature_c",
            _flat("transient_temperature_minimum"),
            _flat("transient_result_TemperatureResult_minimum", "transient_temperature_minimum"),
        ),
        MetricSpec(
            "transient_temperature_avg_C",
            "temperature_c",
            _flat("transient_temperature_average"),
            _flat("transient_result_TemperatureResult_average", "transient_temperature_average"),
        ),
        MetricSpec(
            "transient_temperature_max_over_time_C",
            "temperature_c",
            _flat("transient_temperature_maximum_over_time"),
            _flat("transient_temperature_maximum_over_time"),
        ),
        MetricSpec(
            "modal_first_frequency_Hz",
            "frequency_hz",
            _flat("modal_first_frequency_Hz"),
            _flat("modal_first_frequency_Hz"),
        ),
        MetricSpec(
            "modal_max_frequency_Hz",
            "frequency_hz",
            _flat("modal_max_frequency_Hz"),
            _flat("modal_max_frequency_Hz"),
        ),
    ]


def _transient_thermal_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "min_temperature_C",
            "temperature_c",
            _flat("min_temperature"),
            _flat("result_TemperatureResult_minimum", "min_temperature"),
        ),
        MetricSpec(
            "max_temperature_C",
            "temperature_c",
            _flat("max_temperature"),
            _flat("result_TemperatureResult_maximum", "max_temperature"),
        ),
        MetricSpec(
            "avg_temperature_C",
            "temperature_c",
            _flat("avg_temperature"),
            _flat("result_TemperatureResult_average", "avg_temperature"),
        ),
    ]


def _thermal_transient_chain_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "steady_temperature_max_C",
            "temperature_c",
            _flat(
                "steady_thermal_result_TemperatureResult_maximum",
                "steady_thermal_max_temperature",
            ),
            _flat("steady_thermal_result_TemperatureResult_maximum"),
            readback_only=True,
        ),
        MetricSpec(
            "steady_temperature_min_C",
            "temperature_c",
            _flat(
                "steady_thermal_result_TemperatureResult_minimum",
                "steady_thermal_min_temperature",
            ),
            _flat("steady_thermal_result_TemperatureResult_minimum"),
            readback_only=True,
        ),
        MetricSpec(
            "steady_temperature_avg_C",
            "temperature_c",
            _flat(
                "steady_thermal_result_TemperatureResult_average",
                "steady_thermal_avg_temperature",
            ),
            _flat("steady_thermal_result_TemperatureResult_average"),
            readback_only=True,
        ),
        MetricSpec(
            "transient_temperature_max_C",
            "temperature_c",
            _flat(
                "transient_thermal_result_TemperatureResult_maximum",
                "transient_thermal_max_temperature",
            ),
            _flat("transient_thermal_result_TemperatureResult_maximum"),
            readback_only=True,
        ),
        MetricSpec(
            "transient_temperature_min_C",
            "temperature_c",
            _flat(
                "transient_thermal_result_TemperatureResult_minimum",
                "transient_thermal_min_temperature",
            ),
            _flat("transient_thermal_result_TemperatureResult_minimum"),
            readback_only=True,
        ),
        MetricSpec(
            "transient_temperature_avg_C",
            "temperature_c",
            _flat(
                "transient_thermal_result_TemperatureResult_average",
                "transient_thermal_avg_temperature",
            ),
            _flat("transient_thermal_result_TemperatureResult_average"),
            readback_only=True,
        ),
    ]


def _fatigue_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "max_total_deformation_m",
            "length_m",
            _flat("max_total_deformation"),
            _row_value("TotalDeformation", "maximum"),
        ),
        MetricSpec(
            "max_equivalent_stress_Pa",
            "stress_pa",
            _flat("max_equivalent_stress"),
            _row_value("EquivalentStress", "maximum"),
        ),
        MetricSpec(
            "reaction_total_N",
            "force_n",
            _flat("reaction_total"),
            _force_total_from_rows,
        ),
        MetricSpec(
            "fatigue_life_max_cycles",
            "number",
            _flat("fatigue_life_maximum_cycles"),
            _row_value("FatigueLife", "maximum"),
        ),
        MetricSpec(
            "fatigue_life_min_cycles",
            "number",
            _flat("fatigue_life_minimum_cycles"),
            _row_value("FatigueLife", "minimum"),
        ),
        MetricSpec(
            "fatigue_damage_max",
            "number",
            _flat("fatigue_damage_maximum"),
            _row_value("FatigueDamage", "maximum"),
        ),
        MetricSpec(
            "fatigue_damage_min",
            "number",
            _flat("fatigue_damage_minimum"),
            _row_value("FatigueDamage", "minimum"),
        ),
        MetricSpec(
            "fatigue_safety_factor_max",
            "number",
            _flat("fatigue_safety_factor_maximum"),
            _row_value("FatigueSafetyFactor", "maximum"),
        ),
        MetricSpec(
            "fatigue_safety_factor_min",
            "number",
            _flat("fatigue_safety_factor_minimum"),
            _row_value("FatigueSafetyFactor", "minimum"),
        ),
    ]


def _topology_specs() -> list[MetricSpec]:
    return [
        MetricSpec(
            "static_equivalent_stress_max_Pa",
            "stress_pa",
            _flat("max_equivalent_stress"),
            _flat("static_EquivalentStress_maximum"),
        ),
        MetricSpec(
            "static_total_deformation_max_m",
            "length_m",
            _flat("max_total_deformation"),
            _flat("static_TotalDeformation_maximum"),
        ),
        MetricSpec(
            "static_reaction_total_N",
            "force_n",
            _flat("reaction_total"),
            _flat("static_ForceReaction_total"),
        ),
    ]


def metric_specs_for_route(route: str) -> list[MetricSpec]:
    from cae_auto.planning import (
        ROUTE_PRESTRESSED_MODAL,
        ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
        ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS,
        ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE,
        ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
        ROUTE_STATIC_TRANSIENT_STRUCTURAL,
        ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL,
    )

    mapping: dict[str, list[MetricSpec]] = {
        "static_loads": _static_rows_specs(),
        "static_multimaterial": _static_rows_specs(),
        "steady_thermal": [
            MetricSpec(
                "min_temperature_C",
                "temperature_c",
                _flat("min_temperature"),
                _thermal_row("minimum"),
            ),
            MetricSpec(
                "max_temperature_C",
                "temperature_c",
                _flat("max_temperature"),
                _thermal_row("maximum"),
            ),
            MetricSpec(
                "avg_temperature_C",
                "temperature_c",
                _flat("avg_temperature"),
                _thermal_row("average"),
            ),
        ],
        "thermal_structural_one_way": _thermal_structural_one_way_specs(),
        "thermal_static_chain": _thermal_static_chain_specs(),
        "static_fatigue": _fatigue_specs(),
        "harmonic_response": _harmonic_specs(),
        "transient_structural": _transient_specs(),
        "static_topology_optimization": _topology_specs(),
        "random_vibration": _random_vibration_specs(),
        "response_spectrum_srs": _response_spectrum_specs(),
        ROUTE_PRESTRESSED_MODAL: _prestressed_specs(),
        ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION: _prestressed_rv_specs(),
        ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE: (
            _prestressed_specs() + _harmonic_specs()
        ),
        ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS: (
            _prestressed_specs() + _response_spectrum_specs()
        ),
        ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL: (
            _prestressed_specs() + _transient_specs()
        ),
        ROUTE_STATIC_TRANSIENT_STRUCTURAL: (
            _prestressed_specs() + _transient_specs()
        ),
        "transient_thermal": _transient_thermal_specs(),
        ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL: _thermal_transient_chain_specs(),
        "shared_model": _shared_model_specs(),
    }
    return list(mapping.get(route, []))


def _parse_value(value: Any, unit_family: str) -> float | None:
    if unit_family == "number":
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            number = float(value)
            return number if math.isfinite(number) else None
        match = QUANTITY_RE.match(str(value))
        if not match:
            return None
        number = float(match.group(1))
        return number if math.isfinite(number) else None
    return parse_quantity(value, unit_family)


def _parse_scale(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0.0 else None


def _is_rv_route(route: str) -> bool:
    from cae_auto.planning import ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION

    return route in ("random_vibration", ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION)


def analyze_linearity_4x(raw: Mapping[str, Any], *, route: str, rel_tol: float) -> dict[str, Any]:
    """Separate baseline 1x and scaled 4x spectrum quantities without mixing them."""

    if not _is_rv_route(route):
        return {"applicable": False, "status": "not_applicable"}

    base_scale = _parse_scale(raw.get("baseline_psd_level_scale"))
    scaled_scale = _parse_scale(raw.get("scaled_psd_level_scale"))
    if scaled_scale is None:
        scaled_scale = _parse_scale(raw.get("linearity_scale_factor"))
    baseline = {
        "directional_deformation_m": _parse_value(
            raw.get("baseline_rv_directional_deformation_maximum"), "length_m"
        ),
        "equivalent_stress_Pa": _parse_value(
            raw.get("baseline_rv_equivalent_stress_maximum"), "stress_pa"
        ),
    }
    scaled = {
        "directional_deformation_m": _parse_value(
            raw.get("scaled_rv_directional_deformation_maximum"), "length_m"
        ),
        "equivalent_stress_Pa": _parse_value(
            raw.get("scaled_rv_equivalent_stress_maximum"), "stress_pa"
        ),
    }
    result: dict[str, Any] = {
        "applicable": True,
        "status": "group_unverified",
        "baseline_group": None,
        "scaled_group": None,
        "level_scale_ratio": None,
        "expected_amplitude_ratio": None,
        "baseline": baseline,
        "scaled": scaled,
        "observed_ratios": {"directional_deformation": None, "equivalent_stress": None},
        "ratio_tolerance": rel_tol,
        "ratio_ok": None,
    }
    if base_scale is None or scaled_scale is None:
        return result
    result["baseline_group"] = "1x" if abs(base_scale - 1.0) <= 1e-12 else f"{base_scale:g}x"
    result["scaled_group"] = f"{scaled_scale:g}x"
    result["level_scale_ratio"] = scaled_scale / base_scale
    expected = math.sqrt(scaled_scale / base_scale)
    result["expected_amplitude_ratio"] = expected
    if result["baseline_group"] != "1x":
        return result

    ratios: dict[str, float | None] = {}
    ratio_ok = True
    for name in ("directional_deformation_m", "equivalent_stress_Pa"):
        base_value = baseline[name]
        scaled_value = scaled[name]
        short = (
            "directional_deformation"
            if name == "directional_deformation_m"
            else "equivalent_stress"
        )
        if (
            base_value is None
            or scaled_value is None
            or base_value == 0.0
        ):
            ratios[short] = None
            ratio_ok = False
            continue
        ratio = scaled_value / base_value
        ratios[short] = ratio
        if abs(ratio - expected) > rel_tol * max(abs(expected), abs(ratio)):
            ratio_ok = False
    result["observed_ratios"] = ratios
    result["ratio_ok"] = ratio_ok
    result["status"] = "ok" if ratio_ok else "review"
    return result


def normalize_readback_metrics(
    raw: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    route: str,
    rel_tol: float = _DEFAULT_REL_TOL,
    abs_tol: float = _DEFAULT_ABS_TOL,
) -> dict[str, dict[str, Any]]:
    """Return canonical metric comparisons for every metric spec of the route."""

    _validate_tolerance(rel_tol, abs_tol)
    normalized: dict[str, dict[str, Any]] = {}
    for spec in metric_specs_for_route(route):
        readback_raw = spec.readback(after)
        readback_si = _parse_value(readback_raw, spec.unit_family)
        if spec.readback_only:
            initial_raw = None
            initial_si = None
        else:
            initial_raw = spec.initial(raw) if spec.initial is not None else None
            initial_si = _parse_value(initial_raw, spec.unit_family)
        entry: dict[str, Any] = {
            "unit_family": spec.unit_family,
            "readback_only": bool(spec.readback_only),
            "initial_raw": initial_raw,
            "initial_value_si": initial_si,
            "readback_raw": readback_raw,
            "readback_value_si": readback_si,
            "abs_diff_si": None,
            "rel_diff": None,
            "tolerance_si": None,
            "status": "unverified",
            "match": None,
        }
        if spec.readback_only:
            if readback_raw is None:
                entry["status"] = "missing_readback"
            elif readback_si is None:
                entry["status"] = "unparsed_readback"
            else:
                entry["status"] = "readback_only"
                # A readback-only metric is evidence of readback presence, not an
                # initial-vs-readback comparison pass.
                entry["verified"] = None
                entry["note"] = "readback_only_not_compared"
            normalized[spec.key] = entry
            continue
        if initial_raw is None and readback_raw is None:
            entry["status"] = "both_missing"
        elif initial_raw is None:
            entry["status"] = "missing_initial"
        elif readback_raw is None:
            entry["status"] = "missing_readback"
        elif initial_si is None:
            entry["status"] = "unparsed_initial"
        elif readback_si is None:
            entry["status"] = "unparsed_readback"
        else:
            abs_diff = abs(initial_si - readback_si)
            scale = max(abs(initial_si), abs(readback_si))
            rel_diff = 0.0 if scale == 0.0 else abs_diff / scale
            tolerance = max(rel_tol * scale, abs_tol)
            matched = abs_diff <= tolerance
            entry.update(
                {
                    "abs_diff_si": abs_diff,
                    "rel_diff": rel_diff,
                    "tolerance_si": tolerance,
                    "status": "match" if matched else "mismatch",
                    "match": matched,
                }
            )
        normalized[spec.key] = entry
    return normalized


def _validate_tolerance(rel_tol: float, abs_tol: float) -> None:
    if (
        isinstance(rel_tol, bool)
        or not isinstance(rel_tol, (int, float))
        or not math.isfinite(float(rel_tol))
        or float(rel_tol) <= 0.0
    ):
        raise ValueError(f"readback_rel_tol 必须为正的有限数: {rel_tol!r}")
    if (
        isinstance(abs_tol, bool)
        or not isinstance(abs_tol, (int, float))
        or not math.isfinite(float(abs_tol))
        or float(abs_tol) < 0.0
    ):
        raise ValueError(f"readback_abs_tol 必须为非负有限数: {abs_tol!r}")


def compare_initial_and_readback(
    raw: Mapping[str, Any],
    after: Mapping[str, Any],
    *,
    route: str,
    rel_tol: float = _DEFAULT_REL_TOL,
    abs_tol: float = _DEFAULT_ABS_TOL,
) -> ReadbackComparison:
    """Compare every shared canonical metric and classify mismatches."""

    rel_tol = float(rel_tol)
    abs_tol = float(abs_tol)
    metrics = normalize_readback_metrics(
        raw, after, route=route, rel_tol=rel_tol, abs_tol=abs_tol
    )
    mismatches: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    compared = 0
    readback_only_count = 0
    for key, entry in metrics.items():
        entry["metric"] = key
        if entry["status"] == "match":
            compared += 1
        elif entry["status"] == "mismatch":
            compared += 1
            mismatches.append(entry)
        elif entry["status"] == "readback_only":
            readback_only_count += 1
        else:
            # both_missing / missing_* / unparsed_* all mean this metric was not verified.
            unverified.append(entry)
    setup_only_initial = any(
        entry["status"] == "missing_initial"
        and entry.get("readback_value_si") is not None
        for entry in metrics.values()
    )
    if mismatches:
        ok: bool | None = False
    elif compared == 0 and readback_only_count == 0:
        ok = None if setup_only_initial else False
    elif compared > 0 and not unverified and readback_only_count == 0:
        ok = True
    else:
        # partial evidence (missing/unparsed metrics or readback-only entries)
        # must never be reported as a full comparison pass.
        ok = None
    linearity = analyze_linearity_4x(raw, route=route, rel_tol=rel_tol)
    return ReadbackComparison(
        route=route,
        rel_tol=rel_tol,
        abs_tol=abs_tol,
        ok=ok,
        compared_count=compared,
        metrics=metrics,
        mismatches=tuple(mismatches),
        unverified=tuple(unverified),
        linearity_4x=linearity,
        readback_only_count=readback_only_count,
    )
