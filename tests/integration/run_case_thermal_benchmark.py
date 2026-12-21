"""Contract-driven real steady-state thermal benchmark.

Loads a case YAML, resolves ``CaseSpec.thermal`` against the observed geometry
inventory into a ``MechanicalThermalSetup``, renders the verified Mechanical
Field.Output scripts, and runs the real Workbench/Mechanical batch through
``cae_auto.ansys.run_workbench_mechanical_batch`` (shared SolverLease).

Current benchmark scope: one uniform body heat source (W -> W/m^3 via the
inventory raw volume + declared model units), fixed-temperature sink faces
coming from ``supports`` at ``thermal.ambient_C``, optional explicit convection
on ``thermal.convection_targets``, and explicit PerfectlyInsulated on every
remaining face.  The material stays the imported model default
(``allow_model_default_material=True``) and the live thermal conductivity is
read back from the solver for the 1-D estimate.

Verification estimates (explicit assumptions):
- conduction only: prismatic bar, uniform q''' = P / V, x=0 at T0, all other
  faces adiabatic -> T_max = T0 + P L / (2 k A), A = V / L.
- with lateral convection: 1-D fin with uniform internal generation, base at
  T0 = ambient, lateral h on perimeter 2*(dy+dz), tip adiabatic -> closed form
  in thermal_resolver; 3-D corner effects on the convecting faces are outside
  the 1-D estimate and the check tolerance allows for them.

Usage:
    python tests/integration/run_case_thermal_benchmark.py TAG [--case YAML]
        [--report-stem STEM] [--element-size-mm 2.0]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.ansys.mechanical_thermal import (  # noqa: E402
    render_mechanical_thermal_readback,
    render_mechanical_thermal_setup,
)
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning.thermal_resolver import (  # noqa: E402
    build_thermal_setup_from_case,
    estimate_1d_prismatic_fin_with_generation_tip_temperature_C,
    estimate_1d_uniform_body_generation_max_temperature_C,
)

CASE_DIR = ROOT / "cases" / "_benchmarks" / "thermal_case"
RUN_ROOT = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases\thermal_case")
REPORT_DIR = ROOT / "reports"

_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_BRACKET_UNIT = re.compile(r"\[\s*([^\[\]]+?)\s*\]\s*$")


def parse_first_number(text: str) -> float | None:
    match = _NUMBER.search(text or "")
    return float(match.group(0)) if match else None


def parse_temperature_celsius(text: str) -> dict:
    match = _NUMBER.search(text)
    if match is None:
        raise ValueError(f"no numeric value in temperature text {text!r}")
    value = float(match.group(0))
    unit_match = _BRACKET_UNIT.search(text.strip())
    unit = unit_match.group(1) if unit_match else "C"
    key = unit.strip().upper()
    if key in ("C", "DEGC", "CELSIUS") or key.startswith("C"):
        celsius = value
    elif key in ("K", "KELVIN") or key.startswith("K"):
        celsius = value - 273.15
    else:
        raise ValueError(f"unsupported temperature unit {unit!r} in {text!r}")
    return {"raw": text, "value": value, "unit": unit, "celsius": celsius}


def rel_err(actual: float, expected: float) -> float:
    return abs(actual - expected) / max(abs(expected), 1e-12)


def geometry_from_inventory(inventory: dict, body_index: int, units: str) -> dict:
    """Derive the 1-D bar geometry from the real observed inventory values."""
    bodies = {body.get("index"): body for body in inventory.get("bodies", [])}
    if body_index not in bodies:
        raise ValueError(f"inventory body index {body_index} not found")
    body = bodies[body_index]
    scale = {"mm": 1.0e-3, "m": 1.0}[units]
    vertices = body.get("vertices_raw")
    if not isinstance(vertices, list) or len(vertices) < 2:
        raise ValueError("inventory body lacks vertices_raw; cannot derive bar length")
    points = []
    for vertex in vertices:
        if not isinstance(vertex, list) or len(vertex) != 3:
            raise ValueError(f"invalid vertex record: {vertex!r}")
        points.append([float(component) for component in vertex])
    spans_raw = [
        max(point[axis] for point in points) - min(point[axis] for point in points) for axis in range(3)
    ]
    if any(span <= 0.0 for span in spans_raw):
        raise ValueError(f"non-positive bounding-box span in inventory: {spans_raw}")
    raw_volume = body.get("volume_raw")
    if isinstance(raw_volume, bool) or not isinstance(raw_volume, (int, float)) or not math.isfinite(float(raw_volume)):
        raise ValueError(f"invalid inventory volume_raw: {raw_volume!r}")
    length_m = spans_raw[0] * scale
    dy_m = spans_raw[1] * scale
    dz_m = spans_raw[2] * scale
    volume_m3 = float(raw_volume) * (scale**3)
    area_extents_m2 = dy_m * dz_m
    area_from_volume_m2 = volume_m3 / length_m
    prismatic_rel_error = abs(volume_m3 - area_extents_m2 * length_m) / volume_m3
    return {
        "body_index": body_index,
        "units": units,
        "length_axis": "X",
        "spans_raw": spans_raw,
        "length_m": length_m,
        "dy_m": dy_m,
        "dz_m": dz_m,
        "raw_volume": float(raw_volume),
        "volume_m3": volume_m3,
        "area_from_extents_m2": area_extents_m2,
        "area_from_volume_m2": area_from_volume_m2,
        "perimeter_m": 2.0 * (dy_m + dz_m),
        "prismatic_rel_error": prismatic_rel_error,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Real steady-state thermal case benchmark")
    parser.add_argument("tag", nargs="?", default="lane_i_thermal_body_r01")
    parser.add_argument("--case", default=str(CASE_DIR / "case.yaml"))
    parser.add_argument("--report-stem", default="G4_case_thermal")
    parser.add_argument("--element-size-mm", type=float, default=2.0)
    args = parser.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_\-]*", args.tag):
        raise SystemExit(f"tag must be ASCII alphanumeric/underscore/dash: {args.tag!r}")
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", args.report_stem):
        raise SystemExit(f"report stem must be ASCII alphanumeric/underscore/dash: {args.report_stem!r}")

    case_path = Path(args.case)
    if not case_path.is_absolute():
        case_path = (ROOT / case_path).resolve()
    bundle = load_case_file(case_path)
    case_dir = bundle.source_path.parent
    inventory_path = case_dir / "observed_inventory.json"
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    resolved = build_thermal_setup_from_case(
        bundle.case,
        inventory,
        element_size_mm=args.element_size_mm,
        result_prefix="thermal",
        allow_model_default_material=True,
    )
    setup = resolved.setup
    if setup.body_heat_power_W is None:
        raise SystemExit("benchmark runner currently verifies body heat source cases only")
    if setup.suppress_inactive_bodies is not True:
        raise SystemExit("benchmark runner expects suppress_inactive_bodies=True")

    resolutions = {
        "schema_version": "1.0",
        "case_id": bundle.case.case_id,
        "case_yaml": str(bundle.source_path),
        "model_path": str(bundle.model_path),
        "model_units": bundle.case.model.units,
        "inventory_path": str(inventory_path),
        **resolved.to_dict(),
    }
    resolution_path = REPORT_DIR / f"{args.report_stem}_resolution.json"
    resolution_path.write_text(json.dumps(resolutions, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"resolution written: {resolution_path}")

    setup_script = render_mechanical_thermal_setup(setup)
    run_dir = RUN_ROOT / args.tag
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Steady-State Thermal",
        geometry_file=bundle.model_path,
        mech_setup_script=setup_script,
        mech_readback_script=render_mechanical_thermal_readback(),
        timeout_s=900,
        setup_timeout_s=420,
        finalize_update=True,
    )
    transport_path = REPORT_DIR / f"{args.report_stem}_transport.json"
    transport_path.write_text(result.to_json(), encoding="utf-8")
    print(
        f"tag={args.tag} case={bundle.case.case_id} rc={result.returncode} timed_out={result.timed_out} "
        f"done={result.done} failed_marker={result.failed_marker} duration_s={result.duration_s}"
    )
    print("round_dir", result.round_dir)
    print("journal_tail:")
    print("\n".join(result.journal_log.splitlines()[-14:]))

    transport_ok = bool(result.done and result.returncode == 0 and not result.timed_out and not result.failed_marker)
    if not transport_ok:
        for name in ("mechanical_error.txt", "mech_status.txt"):
            path = run_dir / name
            if path.is_file():
                print(f"--- {name} ---")
                print(path.read_text(encoding="utf-8", errors="replace")[:4000])
        return 1

    raw_path = run_dir / "results.json"
    after_path = run_dir / "results_after_update.json"
    if not raw_path.is_file() or not after_path.is_file():
        print("missing results.json or results_after_update.json")
        print("files:", sorted(path.name for path in run_dir.iterdir()))
        return 3
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    after = json.loads(after_path.read_text(encoding="utf-8"))

    k = float(raw["material"]["thermal_conductivity_W_mK"])
    t_min = parse_temperature_celsius(raw["min_temperature"])
    t_max = parse_temperature_celsius(raw["max_temperature"])
    t_avg = parse_temperature_celsius(raw["avg_temperature"]) if raw.get("avg_temperature") else None

    geometry = geometry_from_inventory(inventory, resolved.active_body_ids[0], bundle.case.model.units)
    t_base = float(setup.temperature_C)
    power_W = float(setup.body_heat_power_W)
    convection_enabled = bool(setup.convection_face_ids)

    if convection_enabled:
        h = float(setup.film_coefficient_W_m2K)
        ambient = float(setup.ambient_C)
        expected_hot_C = estimate_1d_prismatic_fin_with_generation_tip_temperature_C(
            power_W=power_W,
            thermal_conductivity_W_mK=k,
            length_m=geometry["length_m"],
            area_m2=geometry["area_from_volume_m2"],
            perimeter_m=geometry["perimeter_m"],
            film_coefficient_W_m2K=h,
            base_temperature_C=t_base,
            ambient_C=ambient,
        )
        mode = "body_generation_convection"
        formula = (
            "T_tip = T_inf + theta_p + (T_base - T_inf - theta_p)/cosh(m L); "
            "m = sqrt(h * perimeter / (k * A)); theta_p = P / (h * perimeter * L); A = V / L; perimeter = 2*(dy+dz)"
        )
        max_rel_tol = 2.0e-3
        estimate_assumptions = [
            "1-D prismatic bar along X, rectangular cross-section dy x dz, uniform internal generation q''' = P / V",
            "base face x=0 held at T_base = ambient_C, lateral faces convect with constant h to ambient_C, tip face x=100 mm adiabatic",
            "constant isotropic k read back from the live solver; 3-D end/corner effects on the convecting faces are not in the 1-D estimate",
        ]
    else:
        expected_hot_C = estimate_1d_uniform_body_generation_max_temperature_C(
            power_W=power_W,
            thermal_conductivity_W_mK=k,
            length_m=geometry["length_m"],
            area_m2=geometry["area_from_volume_m2"],
            base_temperature_C=t_base,
        )
        mode = "body_generation_conduction"
        formula = "T_max = T0 + P L / (2 k A); A = V / L"
        max_rel_tol = 1.0e-4
        estimate_assumptions = [
            "1-D prismatic bar along X, uniform cross-section area A = V / L, uniform internal generation q''' = P / V",
            "x=0 face held at T0, all other faces adiabatic (PerfectlyInsulated), no radiation, constant isotropic k read back from the live solver",
        ]
    expected_delta_T = expected_hot_C - t_base
    actual_delta_T = t_max["celsius"] - t_min["celsius"]
    delta_rel = rel_err(actual_delta_T, expected_delta_T)

    load_readback = raw.get("load_readback", {})
    q3_expected = float(setup.heat_generation_W_m3)
    q3_live = parse_first_number(load_readback.get("internal_heat_generation", ""))
    live_volume = parse_first_number(load_readback.get("body_volume_live", ""))
    live_temperature = parse_first_number(load_readback.get("temperature", ""))
    material = raw.get("material", {})
    mesh = raw.get("mesh") or {}

    records = [item for item in after.get("results", []) if item.get("kind") == "TemperatureResult"]
    global_records = [
        item for item in records if item.get("name") == setup.result_prefix + "_Temperature"
    ]

    checks: dict[str, bool] = {
        "transport_done_rc0_not_timed_out": transport_ok,
        "setup_status_ok": (run_dir / "mech_status.txt").read_text(encoding="utf-8").strip() == "OK",
        "material_default_unmodified": material.get("mode") == "model_default_unmodified"
        and material.get("thermal_overridden") is False,
        "material_k_readback_finite_positive": math.isfinite(k) and k > 0.0,
        "material_k_is_expected_default_steel_60_5": abs(k - 60.5) < 1e-9,
        "temperature_is_solved": str(raw.get("temperature_is_solved")) == "True",
        "prismatic_geometry_consistent": geometry["prismatic_rel_error"] < 1e-6,
        "min_temperature_matches_base": abs(t_min["celsius"] - t_base) < 1e-6,
        "max_temperature_matches_1d_estimate": rel_err(t_max["celsius"], expected_hot_C) < max_rel_tol,
        "delta_T_matches_1d_estimate": delta_rel < max_rel_tol,
        "body_power_matches_case": abs(float(raw.get("body_heat_power_W", float("nan"))) - power_W) < 1e-12,
        "body_volume_solver_input_matches_inventory": math.isclose(
            float(raw.get("body_volume_m3", float("nan"))), geometry["volume_m3"], rel_tol=1e-12
        ),
        "heat_generation_input_matches_P_over_V": math.isclose(
            float(raw.get("heat_generation_W_m3", float("nan"))), q3_expected, rel_tol=1e-12
        ),
        "live_heat_generation_matches_W_m3": q3_live is not None
        and abs(q3_live - q3_expected) <= 1e-9 * max(1.0, abs(q3_expected)),
        "live_heat_generation_unit_is_W_per_m3": load_readback.get("internal_heat_generation_unit")
        == "W m^-1 m^-1 m^-1",
        "live_heat_generation_on_body_geo_id": isinstance(load_readback.get("body_geo_id"), int)
        and load_readback.get("internal_heat_generation_location_ids") == [load_readback.get("body_geo_id")],
        "live_body_volume_matches_inventory": live_volume is not None
        and abs(live_volume - geometry["volume_m3"]) <= 1e-7 * geometry["volume_m3"],
        "temperature_boundary_readback": load_readback.get("temperature_location_ids")
        == list(setup.temperature_face_ids)
        and live_temperature is not None
        and abs(live_temperature - t_base) <= 1e-9,
        "temperature_unit_C": load_readback.get("temperature_unit") == "C",
        "insulated_readback_matches_derived": load_readback.get("insulated_location_ids")
        == list(setup.insulated_face_ids),
        "mesh_generated": isinstance(mesh.get("nodes"), int)
        and mesh["nodes"] > 0
        and isinstance(mesh.get("elements"), int)
        and mesh["elements"] > 0,
        "reopen_readback_analysis_count_1": after.get("analysis_count") == 1,
        "reopen_readback_single_temperature_result": len(records) == 1 and len(global_records) == 1,
        "reopen_temperature_result_solved": bool(global_records)
        and str(global_records[0].get("is_solved")) == "True",
        "reopen_max_matches_setup_within_1e-6": bool(global_records)
        and rel_err(parse_temperature_celsius(global_records[0]["maximum"])["celsius"], t_max["celsius"]) < 1e-6,
        "reopen_min_matches_setup_within_1e-6": bool(global_records)
        and rel_err(parse_temperature_celsius(global_records[0]["minimum"])["celsius"], t_min["celsius"]) < 1e-6,
        "reopen_has_no_error": "error" not in after and "analysis_error" not in after,
    }
    if convection_enabled:
        h = float(setup.film_coefficient_W_m2K)
        ambient = float(setup.ambient_C)
        film_live = parse_first_number(load_readback.get("film_coefficient", ""))
        ambient_live = parse_first_number(load_readback.get("ambient_temperature", ""))
        film_unit = load_readback.get("film_coefficient_unit", "")
        checks["convection_readback_matches_case"] = (
            load_readback.get("convection_location_ids") == list(setup.convection_face_ids)
            and film_live is not None
            and abs(film_live - h) <= 1e-9 * max(1.0, abs(h))
            and ambient_live is not None
            and abs(ambient_live - ambient) <= 1e-9
        )
        checks["film_coefficient_unit_is_W_per_m2K"] = "W m^-1 m^-1" in film_unit and (
            "C^-1" in film_unit or "K^-1" in film_unit
        )
    else:
        checks["no_convection_load_applied"] = (
            "convection_location_ids" not in load_readback
            and raw.get("convection_face_ids") == []
            and raw.get("ambient_C") is None
            and raw.get("film_coefficient_W_m2K") is None
        )

    summary = {
        "schema_version": "1.0",
        "mode": mode,
        "tag": args.tag,
        "case_id": bundle.case.case_id,
        "run_dir": str(run_dir),
        "case_yaml": str(bundle.source_path),
        "model_path": str(bundle.model_path),
        "duration_s": result.duration_s,
        "geometry": geometry,
        "inputs": {
            "T_base_C": t_base,
            "power_W": power_W,
            "body_volume_m3": setup.body_volume_m3,
            "heat_generation_W_m3": q3_expected,
            "k_W_mK_live": k,
            "convection_enabled": convection_enabled,
            "ambient_C": setup.ambient_C,
            "film_coefficient_W_m2K": setup.film_coefficient_W_m2K,
            "element_size_mm": setup.element_size_mm,
            "temperature_face_ids": list(setup.temperature_face_ids),
            "convection_face_ids": list(setup.convection_face_ids),
            "insulated_face_ids": list(setup.insulated_face_ids),
        },
        "assumptions": list(resolved.assumptions),
        "mesh": mesh,
        "load_readback": load_readback,
        "setup_results": {
            "max_temperature": t_max,
            "min_temperature": t_min,
            "avg_temperature": t_avg,
        },
        "readback_results": after,
        "estimate": {
            "formula": formula,
            "assumptions": estimate_assumptions,
            "hot_temperature_C": expected_hot_C,
            "delta_T_K": expected_delta_T,
            "max_rel_tolerance": max_rel_tol,
        },
        "errors": {
            "max_vs_estimate_relative": rel_err(t_max["celsius"], expected_hot_C),
            "max_vs_estimate_absolute_K": t_max["celsius"] - expected_hot_C,
            "delta_T_vs_estimate_relative": delta_rel,
            "delta_T_vs_estimate_absolute_K": actual_delta_T - expected_delta_T,
            "min_vs_base_absolute_K": t_min["celsius"] - t_base,
        },
        "checks": checks,
    }
    result_path = REPORT_DIR / f"{args.report_stem}_result.json"
    result_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"k_W_mK_live={k}")
    print(
        f"max={t_max['celsius']:.9f} C min={t_min['celsius']:.9f} C "
        f"avg={t_avg['celsius'] if t_avg else None} C"
    )
    print(f"1d_estimate_hot={expected_hot_C:.9f} C delta_T_expected={expected_delta_T:.9f} K")
    print(
        f"rel_err_max={rel_err(t_max['celsius'], expected_hot_C):.3e} "
        f"abs_err_K={t_max['celsius'] - expected_hot_C:.6e} "
        f"delta_T_rel_err={delta_rel:.3e}"
    )
    print("checks:")
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    print("wrote", result_path)
    return 0 if all(checks.values()) else 4


if __name__ == "__main__":
    raise SystemExit(main())
