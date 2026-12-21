"""Real leased probe/benchmark driver for Steady-State Thermal -> Static Structural.

Modes
-----
``probe``  : API/link discovery only. Creates the linked two-system Workbench
             project, sends a diagnostic-only Mechanical script (no solve, no
             Workbench Update) and copies the readback/transport into reports.
``solve``  : Full benchmark. Configures both analyses, lets Workbench update the
             thermal system and then the linked structural system (data
             transfer + solve), reads back the reopened model and evaluates the
             analytical free-expansion benchmark.

All real ANSYS launches go through
``cae_auto.ansys.thermal_structural.run_thermal_structural_coupled`` which is an
equivalent same-lease wrapper around RunWB2 using the shared SolverLease.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys.thermal_structural import (  # noqa: E402
    ThermalStructuralSetup,
    bar_free_expansion_1d,
    parse_quantity_string,
    relative_error,
    run_thermal_structural_coupled,
)

DEFAULT_RUN_ROOT = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes")
DEFAULT_GEOMETRY = DEFAULT_RUN_ROOT / "thermal_inputs_r01" / "beam_100x12x12.step"

# Controlled 100 x 12 x 12 mm Structural Steel bar (G4 thermal fixture):
# faces 24 (x=0), 25 (x=100 mm), 26..29 lateral; body index 0.
LENGTH_M = 0.1
AREA_M2 = 0.012 * 0.012
ROOT_TEMPERATURE_C = 25.0
HEAT_FLOW_W = 10.0
REFERENCE_TEMPERATURE_C = 25.0
ELEMENT_SIZE_MM = 2.0
FIXED_FACE_ID = 24
HEAT_FLOW_FACE_ID = 25
LATERAL_FACE_IDS = (26, 27, 28, 29)


def benchmark_config(prefix: str = "thermal_struct") -> ThermalStructuralSetup:
    return ThermalStructuralSetup(
        active_body_indices=(0,),
        temperature_face_ids=(FIXED_FACE_ID,),
        temperature_C=ROOT_TEMPERATURE_C,
        heat_flow_face_ids=(HEAT_FLOW_FACE_ID,),
        heat_flow_W=HEAT_FLOW_W,
        fixed_face_ids=(FIXED_FACE_ID,),
        insulated_face_ids=LATERAL_FACE_IDS,
        probe_face_ids=(HEAT_FLOW_FACE_ID,),
        element_size_mm=ELEMENT_SIZE_MM,
        reference_temperature_C=REFERENCE_TEMPERATURE_C,
        result_prefix=prefix,
    )


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def processes_with_run_dir(run_dir: Path) -> list[dict[str, Any]]:
    import subprocess

    command = (
        "$names = @('RunWB2.exe','AnsysWBU.exe','Ansys252.exe','MAPDL.exe','AnsysFW.exe');"
        "$hit = @(Get-CimInstance Win32_Process | Where-Object { "
        f"$names -contains $_.Name -and $_.CommandLine -like '*{str(run_dir)}*' "
        "} | Select-Object ProcessId,Name,CommandLine);"
        "ConvertTo-Json -InputObject $hit -Compress"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    text = completed.stdout.strip()
    if not text:
        return []
    parsed = json.loads(text)
    return parsed if isinstance(parsed, list) else [parsed]


def _first_result(rec: dict[str, Any], predicate) -> dict[str, Any] | None:
    for result in rec.get("results", []):
        if predicate(result):
            return result
    return None


def extract_solver_input_evidence(run_dir: Path) -> dict[str, Any]:
    """Parse the generated MAPDL input decks (ds.dat) for direct transfer evidence.

    The structural deck is produced by the Workbench data transfer; it is read
    only and never modified.  No ANSYS launch happens here.
    """

    evidence: dict[str, Any] = {"thermal": None, "structural": None}
    for path in sorted(run_dir.rglob("ds.dat")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "Imported Body Temperature" in text:
            lines = text.splitlines()
            tref = re.search(r"^\s*tref,\s*([-+0-9.eE]+)", text, re.M | re.I)
            alpx = re.search(r"^\s*MP,ALPX,\d+,\s*([-+0-9.eE]+)", text, re.M | re.I)
            bf_record: dict[str, Any] | None = None
            for idx, line in enumerate(lines):
                match = re.match(r"^\s*bfblock,\s*\d+,\s*temp,\s*(\d+),", line, re.I)
                if not match:
                    continue
                declared = int(match.group(1))
                rows: list[tuple[int, float]] = []
                for following in lines[idx + 1 :]:
                    tokens = following.split()
                    if len(tokens) < 2:
                        continue
                    try:
                        node = int(tokens[0])
                        value = float(tokens[1])
                    except ValueError:
                        continue
                    rows.append((node, value))
                    if len(rows) >= declared:
                        break
                values = [value for _, value in rows]
                bf_record = {
                    "declared_nodes": declared,
                    "parsed_nodes": len(rows),
                    "first_node": rows[0][0] if rows else None,
                    "last_node": rows[-1][0] if rows else None,
                    "temperature_min_C": min(values) if values else None,
                    "temperature_max_C": max(values) if values else None,
                }
                break
            evidence["structural"] = {
                "ds_dat": str(path.relative_to(run_dir)),
                "reference_temperature_tref_C": float(tref.group(1)) if tref else None,
                "alpx_per_K": float(alpx.group(1)) if alpx else None,
                "bfblock": bf_record,
            }
        elif "Define Temperature Constraint" in text:
            temps = re.findall(r"^\s*d,\s*\S+,\s*temp,\s*([-+0-9.eE]+)", text, re.M | re.I)
            fluxes = re.findall(r"^\s*sf,\s*all,\s*hflux,\s*([-+0-9.eE]+)", text, re.M | re.I)
            evidence["thermal"] = {
                "ds_dat": str(path.relative_to(run_dir)),
                "fixed_temperature_C": [float(value) for value in temps],
                "applied_heat_flux_W_m2": [float(value) for value in fluxes],
            }
    return evidence


def evaluate_benchmark(run_dir: Path, transport: dict[str, Any], config: ThermalStructuralSetup) -> dict[str, Any]:
    checks: dict[str, bool] = {}
    metrics: dict[str, Any] = {
        "schema_version": "1.0",
        "run_dir": str(run_dir),
        "transport": transport,
        "setup": {
            "length_m": LENGTH_M,
            "area_m2": AREA_M2,
            "root_temperature_C": config.temperature_C,
            "heat_flow_W": config.heat_flow_W,
            "reference_temperature_C": config.reference_temperature_C,
            "element_size_mm": config.element_size_mm,
        },
    }
    checks["runner_exit_zero"] = transport.get("returncode") == 0
    checks["runner_done_marker"] = bool(transport.get("done"))
    checks["runner_not_timed_out"] = not bool(transport.get("timed_out"))
    checks["runner_no_failed_marker"] = not bool(transport.get("failed_marker"))
    checks["mechanical_error_absent"] = not (run_dir / "mechanical_error.txt").exists()
    checks["mech_status_ok"] = (run_dir / "mech_status.txt").is_file() and (
        (run_dir / "mech_status.txt").read_text(encoding="utf-8", errors="replace").strip() == "OK"
    )

    for name in ("results.json", "results_after_update.json"):
        checks[f"{name}_exists"] = (run_dir / name).is_file()
    if not all(checks[f"{name}_exists"] for name in ("results.json", "results_after_update.json")):
        metrics["checks"] = checks
        metrics["all_checks_passed"] = False
        return metrics

    results = read_json(run_dir / "results.json")
    readback = read_json(run_dir / "results_after_update.json")
    metrics["results"] = results
    metrics["readback"] = readback
    metrics["journal_log"] = transport.get("journal_log", "")

    wbpj_files = [str(p.relative_to(run_dir)) for p in run_dir.rglob("*.wbpj")]
    mechdb_files = [str(p.relative_to(run_dir)) for p in run_dir.rglob("*.mechdb")]
    metrics["native_files"] = {"wbpj": wbpj_files, "mechdb": mechdb_files}
    checks["native_wbpj_saved"] = bool(wbpj_files)
    checks["native_mechdb_saved"] = bool(mechdb_files)

    inventory = results.get("analyses_inventory", [])
    metrics["analyses_inventory"] = inventory
    checks["two_analyses_in_setup"] = results.get("analysis_count") == "2"
    checks["analyses_physics_are_thermal_and_mechanical"] = (
        len(inventory) == 2
        and sorted(str(row.get("physics_type")) for row in inventory) == ["Mechanical", "Thermal"]
    )
    metrics["setup_thermal_physics"] = results.get("thermal_analysis_type")
    checks["thermal_analysis_localized_steady_state"] = any(
        row.get("localized_analysis_type") == "Steady-State" and row.get("physics_type") == "Thermal"
        for row in inventory
    )
    checks["structural_analysis_localized_static_structural"] = any(
        row.get("localized_analysis_type") == "Static Structural" and row.get("physics_type") == "Mechanical"
        for row in inventory
    )
    checks["setup_complete"] = results.get("setup_complete") == "1"
    checks["setup_not_diagnostic"] = results.get("diagnostic_only") is False

    thermal = readback.get("thermal") or {}
    structural = readback.get("structural") or {}
    checks["readback_status_ok"] = readback.get("readback_status") == "OK"
    checks["readback_two_analyses"] = readback.get("analysis_count") == "2" and bool(thermal) and bool(structural)
    checks["readback_both_analyses_solved"] = (
        thermal.get("analysis_state") == "Solved"
        and thermal.get("solution_state") == "Solved"
        and structural.get("analysis_state") == "Solved"
        and structural.get("solution_state") == "Solved"
    )

    # Material facts from the live model (not assumed by this driver).
    material = results.get("material") or {}
    k = material.get("thermal_conductivity_W_mK")
    alpha = material.get("cte_per_K")
    metrics["material"] = material
    checks["material_k_read"] = isinstance(k, (int, float)) and k > 0
    checks["material_cte_read"] = isinstance(alpha, (int, float)) and alpha > 0
    if not (checks["material_k_read"] and checks["material_cte_read"]):
        metrics["checks"] = checks
        metrics["all_checks_passed"] = False
        return metrics

    analytic = bar_free_expansion_1d(
        cte_per_K=alpha,
        heat_flow_W=config.heat_flow_W,
        length_m=LENGTH_M,
        conductivity_W_mK=k,
        area_m2=AREA_M2,
        root_temperature_C=config.temperature_C,
        reference_temperature_C=config.reference_temperature_C,
    )
    metrics["analytic"] = analytic

    # Thermal field.
    ts = results.get("thermal_setup") or {}
    checks["thermal_boundary_readback"] = (
        "\"25" in str(ts.get("temperature", "")) or "25 " in str(ts.get("temperature", "")) or ts.get("temperature", "").startswith("[25")
    ) and ts.get("heat_flow_unit") == "W"
    temp_result = _first_result(thermal, lambda r: r.get("kind") == "TemperatureResult" and "Tip" not in r.get("name", ""))
    probe_result = _first_result(thermal, lambda r: r.get("kind") == "TemperatureResult" and "Tip" in r.get("name", ""))
    if probe_result is None:
        probe_result = _first_result(thermal, lambda r: r.get("kind") == "TemperatureResult" and r is not temp_result)
    metrics["thermal_global_result"] = temp_result
    metrics["thermal_probe_result"] = probe_result
    checks["thermal_temperature_results_solved"] = (
        temp_result is not None and probe_result is not None
        and str(temp_result.get("is_solved")) == "True"
        and str(probe_result.get("is_solved")) == "True"
    )

    t_tip_c = t_tip_avg_c = float("nan")
    if temp_result is not None and probe_result is not None:
        try:
            t_max, t_max_unit = parse_quantity_string(temp_result["maximum"])
            t_min, t_min_unit = parse_quantity_string(temp_result["minimum"])
            t_tip, t_tip_unit = parse_quantity_string(probe_result["maximum"])
            t_tip_avg, t_tip_avg_unit = parse_quantity_string(probe_result["average"])
        except Exception as exc:  # noqa: BLE001
            metrics["thermal_parse_error"] = repr(exc)
            t_max = t_min = t_tip = t_tip_avg = float("nan")
            t_max_unit = t_min_unit = t_tip_unit = t_tip_avg_unit = ""
        def to_celsius(value: float, unit: str) -> float:
            return value - 273.15 if unit.strip().startswith("K") else value

        t_max_c = to_celsius(t_max, t_max_unit)
        t_min_c = to_celsius(t_min, t_min_unit)
        t_tip_c = to_celsius(t_tip, t_tip_unit)
        t_tip_avg_c = to_celsius(t_tip_avg, t_tip_avg_unit)
        metrics["thermal_values_C"] = {
            "max": t_max_c,
            "min": t_min_c,
            "tip_probe_max": t_tip_c,
            "tip_probe_avg": t_tip_avg_c,
            "max_unit_observed": t_max_unit,
        }
        checks["thermal_min_matches_root_25C"] = abs(t_min_c - config.temperature_C) <= 1e-4
        checks["thermal_tip_matches_1d_within_1e-5"] = abs(t_tip_c - analytic["tip_temperature_C"]) <= max(
            1e-5 * abs(analytic["tip_temperature_C"]), 1e-6
        )
        checks["thermal_tip_probe_max_avg_consistent"] = abs(t_tip_c - t_tip_avg_c) <= 1e-4

    # Structural side and the Workbench data-transfer link.
    children = structural.get("children", [])
    imported_groups = [c for c in children if "imported" in c.get("kind", "").lower()]
    nested_imported = [sub for group in imported_groups for sub in group.get("children", [])]
    metrics["structural_children"] = children
    metrics["structural_imported_groups"] = imported_groups
    metrics["structural_imported_nested"] = nested_imported
    checks["structural_has_imported_load_group"] = bool(imported_groups)
    checks["structural_imported_load_group_fully_defined"] = bool(imported_groups) and all(
        group.get("state") == "FullyDefined"
        and group.get("props", {}).get("Source") == "Solution"
        and group.get("props", {}).get("ObjectState") == "FullyDefined"
        and group.get("props", {}).get("Suppressed") == "False"
        and group.get("props", {}).get("TransferTemperaturesDuringSolve") == "True"
        for group in imported_groups
    )
    imported_temp_objects = [
        sub for sub in nested_imported if sub.get("kind") == "ImportedBodyTemperature"
    ]
    checks["structural_has_imported_body_temperature_object"] = bool(imported_temp_objects)
    checks["structural_imported_body_temperature_solved"] = bool(imported_temp_objects) and all(
        sub.get("state") == "Solved" and sub.get("props", {}).get("Suppressed") == "False"
        for sub in imported_temp_objects
    )
    checks["structural_imported_object_state_valid"] = bool(nested_imported) and all(
        sub.get("state") not in ("None", "Unprobed", "?", "", "UnderDefined") for sub in nested_imported
    )
    metrics["structural_environment_temperature"] = structural.get("environment_temperature")
    env_text = readback.get("structural_environment_temperature")
    if not isinstance(env_text, str):
        env_text = (structural.get("environment_temperature") or {}).get("EnvironmentTemperature", "")
    try:
        env_val, env_unit = parse_quantity_string(env_text)
        env_c = env_val - 273.15 if env_unit.startswith("K") else env_val
    except Exception:  # noqa: BLE001
        env_c = float("nan")
    metrics["structural_environment_temperature_readback"] = env_text
    metrics["structural_reference_temperature_C"] = env_c
    checks["reference_temperature_is_requested_25C"] = abs(env_c - config.reference_temperature_C) <= 1e-4

    st = results.get("structural_setup") or {}
    metrics["structural_setup"] = st
    checks["fixed_support_fully_defined"] = st.get("fixed_support_state") == "FullyDefined"

    ux = _first_result(structural, lambda r: r.get("kind") == "DirectionalDeformation" and "Tip" not in r.get("name", ""))
    tip_ux = _first_result(structural, lambda r: r.get("kind") == "DirectionalDeformation" and "Tip" in r.get("name", ""))
    total = _first_result(structural, lambda r: r.get("kind") == "TotalDeformation")
    stress = _first_result(structural, lambda r: r.get("kind") == "EquivalentStress")
    reaction = _first_result(structural, lambda r: "reaction" in r.get("kind", "").lower())
    metrics["structural_results"] = {
        "directional_deformation": ux,
        "tip_directional_deformation": tip_ux,
        "total_deformation": total,
        "equivalent_stress": stress,
        "force_reaction": reaction,
    }

    def parse_result(result: dict[str, Any] | None, key: str) -> tuple[float, str]:
        if result is None or key not in result:
            raise ValueError(f"missing result field {key}")
        return parse_quantity_string(result[key])

    try:
        ux_max, ux_unit = parse_result(ux, "maximum")
        ux_min, _ = parse_result(ux, "minimum")
        tot_max, tot_unit = parse_result(total, "maximum")
        stress_max, stress_unit = parse_result(stress, "maximum")
        stress_min, _ = parse_result(stress, "minimum")
    except Exception as exc:  # noqa: BLE001
        metrics["structural_parse_error"] = repr(exc)
        ux_max = ux_min = tot_max = stress_max = stress_min = float("nan")
        ux_unit = tot_unit = stress_unit = ""
    try:
        tip_max, tip_unit = parse_result(tip_ux, "maximum")
    except Exception:  # noqa: BLE001
        tip_max, tip_unit = float("nan"), ""
    try:
        tip_avg, tip_avg_unit = parse_result(tip_ux, "average")
    except Exception:  # noqa: BLE001
        tip_avg, tip_avg_unit = float("nan"), ""
    try:
        reaction_total, reaction_unit = parse_result(reaction, "total")
    except Exception:  # noqa: BLE001
        reaction_total, reaction_unit = float("nan"), ""

    expected = analytic["free_end_axial_expansion_m"]
    e_pa = material.get("youngs_modulus_Pa")
    characteristic_full_restraint_force_N = (
        e_pa * AREA_M2 * alpha * analytic["mean_temperature_excess_vs_reference_K"]
        if isinstance(e_pa, (int, float))
        else float("nan")
    )
    metrics["structural_values"] = {
        "ux_global_max_m": ux_max,
        "ux_global_min_m": ux_min,
        "ux_global_unit": ux_unit,
        "tip_ux_max_m": tip_max,
        "tip_ux_unit": tip_unit,
        "tip_ux_average_m": tip_avg,
        "tip_ux_average_unit": tip_avg_unit,
        "total_deformation_max_m": tot_max,
        "total_deformation_unit": tot_unit,
        "equivalent_stress_max_Pa": stress_max,
        "equivalent_stress_min_Pa": stress_min,
        "equivalent_stress_unit": stress_unit,
        "reaction_total_N": reaction_total,
        "reaction_unit": reaction_unit,
        "expected_tip_ux_m": expected,
        "characteristic_full_restraint_force_N": characteristic_full_restraint_force_N,
    }
    solved_struct = structural.get("solution_state") == "Solved"
    checks["structural_ux_result_solved"] = ux is not None and ux.get("state") == "Solved"
    checks["structural_stress_result_solved"] = stress is not None and stress.get("state") == "Solved"
    checks["structural_result_units_si"] = ux_unit == "m" and tot_unit == "m" and stress_unit == "Pa"
    checks["structural_ux_positive_finite"] = solved_struct and math.isfinite(ux_max) and ux_max > 0.0
    checks["structural_tip_ux_positive_finite"] = math.isfinite(tip_max) and tip_max > 0.0
    checks["structural_stress_finite_nonnegative"] = math.isfinite(stress_max) and stress_max >= 0.0
    checks["structural_tip_ux_matches_global_ux"] = (
        math.isfinite(tip_max) and math.isfinite(ux_max) and abs(tip_max - ux_max) <= 1e-6 * max(abs(ux_max), 1e-12)
    )

    if math.isfinite(ux_max) and expected > 0.0:
        err_global = relative_error(ux_max, expected)
        metrics["ux_global_relative_error_vs_analytic"] = err_global
        # Mesh/3D clamp effects: allow 2 % relative (documented as benchmark tolerance).
        checks["ux_global_matches_analytic_within_2pct"] = err_global <= 0.02
    else:
        metrics["ux_global_relative_error_vs_analytic"] = None
        checks["ux_global_matches_analytic_within_2pct"] = False
    if math.isfinite(tip_max) and expected > 0.0:
        err_tip = relative_error(tip_max, expected)
        metrics["tip_ux_relative_error_vs_analytic"] = err_tip
        checks["tip_ux_matches_analytic_within_2pct"] = err_tip <= 0.02
    else:
        metrics["tip_ux_relative_error_vs_analytic"] = None
        checks["tip_ux_matches_analytic_within_2pct"] = False
    if math.isfinite(tip_avg) and expected > 0.0:
        err_tip_avg = relative_error(tip_avg, expected)
        metrics["tip_ux_average_relative_error_vs_analytic"] = err_tip_avg
        # Face-average axial displacement is the quantity a 1D bar formula predicts;
        # allow 1 % relative for 3D end effects.
        checks["tip_ux_average_matches_analytic_within_1pct"] = err_tip_avg <= 0.01
    else:
        metrics["tip_ux_average_relative_error_vs_analytic"] = None
        checks["tip_ux_average_matches_analytic_within_1pct"] = False
    # Free expansion should leave negligible net axial reaction at the clamp
    # compared with the force needed to fully restrain the bar.
    checks["net_reaction_negligible_vs_full_restraint"] = (
        math.isfinite(reaction_total)
        and reaction_unit == "N"
        and math.isfinite(characteristic_full_restraint_force_N)
        and abs(reaction_total) <= 1e-3 * abs(characteristic_full_restraint_force_N)
    )

    # Solver logs from both analyses: real completion, no verification-only runs.
    solve_logs = {}
    for key in ("solve_out_thermal.txt", "solve_out_structural.txt"):
        path = run_dir / key
        checks[f"{key}_exists"] = path.is_file()
        if path.is_file():
            solve_logs[key] = path.read_text(encoding="utf-8", errors="replace")
    metrics["solve_log_bytes"] = {k: len(v) for k, v in solve_logs.items()}
    all_logs = "\n".join(solve_logs.values())
    checks["solver_logs_run_completed"] = bool(solve_logs) and all(
        "RUN COMPLETED" in text for text in solve_logs.values()
    )
    checks["no_verification_run_marker"] = bool(solve_logs) and "VERIFICATION RUN ONLY" not in all_logs
    if solve_logs.get("solve_out_thermal.txt"):
        metrics["thermal_solver_log_tail"] = "\n".join(solve_logs["solve_out_thermal.txt"].splitlines()[-25:])
    if solve_logs.get("solve_out_structural.txt"):
        metrics["structural_solver_log_tail"] = "\n".join(solve_logs["solve_out_structural.txt"].splitlines()[-25:])
        checks["structural_log_mentions_imported_temperature"] = (
            "IMPORTED BODY TEMPERATURE" in solve_logs["solve_out_structural.txt"].upper()
            or "IMPORTED TEMPERATURE" in solve_logs["solve_out_structural.txt"].upper()
        )

    # Direct solver-input evidence: temperature values written by the Workbench
    # data transfer into the structural MAPDL deck (bfblock) and the thermal BCs.
    evidence = extract_solver_input_evidence(run_dir)
    metrics["solver_input_evidence"] = evidence
    se = evidence.get("structural")
    te = evidence.get("thermal")
    checks["structural_dsdat_evidence_found"] = se is not None
    if se is not None:
        bf = se.get("bfblock") or {}
        expected_nodes = int(str((results.get("mesh") or {}).get("nodes", "0")))
        checks["structural_dsdat_tref_is_reference_temperature"] = (
            isinstance(se.get("reference_temperature_tref_C"), (int, float))
            and abs(se["reference_temperature_tref_C"] - config.reference_temperature_C) <= 1e-9
        )
        checks["structural_dsdat_alpx_matches_material_cte"] = (
            isinstance(se.get("alpx_per_K"), (int, float))
            and relative_error(se["alpx_per_K"], alpha) <= 1e-12
        )
        checks["structural_dsdat_bfblock_has_all_mesh_nodes"] = (
            expected_nodes > 0 and bf.get("parsed_nodes") == expected_nodes and bf.get("declared_nodes") == expected_nodes
        )
        checks["structural_dsdat_bfblock_is_nonuniform_field"] = (
            bf.get("temperature_min_C") is not None
            and bf.get("temperature_max_C") is not None
            and (bf["temperature_max_C"] - bf["temperature_min_C"]) > 1.0
        )
        checks["structural_dsdat_bfblock_min_matches_root_temperature"] = (
            bf.get("temperature_min_C") is not None
            and abs(bf["temperature_min_C"] - config.temperature_C) <= 1e-4
        )
        checks["structural_dsdat_bfblock_max_matches_thermal_tip"] = (
            bf.get("temperature_max_C") is not None
            and math.isfinite(t_tip_c)
            and abs(bf["temperature_max_C"] - t_tip_c) <= 1e-4
        )
    checks["thermal_dsdat_evidence_found"] = te is not None
    if te is not None:
        expected_flux = config.heat_flow_W / AREA_M2
        fluxes = te.get("applied_heat_flux_W_m2") or []
        checks["thermal_dsdat_fixed_temperature_matches_root"] = any(
            abs(value - config.temperature_C) <= 1e-9 for value in (te.get("fixed_temperature_C") or [])
        )
        checks["thermal_dsdat_heat_flux_matches_heat_flow_over_area"] = (
            len(fluxes) == 1 and relative_error(fluxes[0], expected_flux) <= 1e-9
        )

    left = processes_with_run_dir(run_dir)
    metrics["leftover_processes"] = left
    checks["no_lane_solver_process_remains"] = not left

    metrics["checks"] = checks
    metrics["all_checks_passed"] = all(bool(v) for v in checks.values())
    return metrics


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="fresh ASCII run tag under the run root")
    parser.add_argument("--mode", choices=("probe", "solve", "verify"), default="solve")
    parser.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    parser.add_argument("--geometry", default=str(DEFAULT_GEOMETRY))
    parser.add_argument("--timeout-s", type=int, default=1800)
    parser.add_argument("--setup-timeout-s", type=int, default=420)
    parser.add_argument("--lease-timeout-s", type=float, default=7200.0)
    args = parser.parse_args()

    run_dir = Path(args.run_root) / args.tag
    geometry = Path(args.geometry)
    config = benchmark_config()
    report_prefix = "G5_thermal_structural_probe" if args.mode == "probe" else "G5_thermal_structural"
    transport_report = ROOT / "reports" / f"{report_prefix}_transport_{args.tag}.json"
    metrics_report = ROOT / "reports" / f"{report_prefix}_metrics_{args.tag}.json"

    if args.mode == "verify":
        # Offline re-evaluation of saved raw evidence; never launches ANSYS.
        transport = read_json(transport_report)
        metrics = evaluate_benchmark(run_dir, transport, config)
        write_json(metrics_report, metrics)
        print("checks:")
        print(json.dumps(metrics["checks"], ensure_ascii=False, indent=2))
        print(
            "summary:",
            json.dumps(
                {
                    "analytic": metrics.get("analytic"),
                    "thermal_values_C": metrics.get("thermal_values_C"),
                    "structural_values": metrics.get("structural_values"),
                    "ux_global_relative_error_vs_analytic": metrics.get("ux_global_relative_error_vs_analytic"),
                    "tip_ux_relative_error_vs_analytic": metrics.get("tip_ux_relative_error_vs_analytic"),
                    "tip_ux_average_relative_error_vs_analytic": metrics.get(
                        "tip_ux_average_relative_error_vs_analytic"
                    ),
                    "all_checks_passed": metrics.get("all_checks_passed"),
                    "metrics_report": str(metrics_report),
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        return 0 if metrics.get("all_checks_passed") else 4

    diagnostic_only = args.mode == "probe"
    try:
        result = run_thermal_structural_coupled(
            run_dir,
            geometry_file=geometry,
            config=config,
            timeout_s=args.timeout_s,
            setup_timeout_s=args.setup_timeout_s,
            lease_timeout_s=args.lease_timeout_s,
            finalize_update=not diagnostic_only,
            diagnostic_only=diagnostic_only,
        )
    except Exception as exc:  # noqa: BLE001
        write_json(transport_report, {"launch_error": repr(exc), "run_dir": str(run_dir)})
        print("RUNNER_ERROR", repr(exc))
        return 2

    transport = json.loads(result.to_json())
    write_json(transport_report, transport)
    print(result.to_json())
    print("journal_log_tail:")
    print("\n".join(result.journal_log.splitlines()[-25:]))
    if not (result.returncode == 0 and result.done and not result.timed_out and not result.failed_marker):
        for name in ("mechanical_error.txt", "results_partial.json", "mech_log.txt", "mech_status.txt"):
            path = run_dir / name
            if path.exists():
                print(f"--- {name} ---")
                print(path.read_text(encoding="utf-8", errors="replace")[:6000])
        return 1
    if diagnostic_only:
        for name in ("results.json", "mech_log.txt"):
            path = run_dir / name
            if path.exists():
                data = read_json(path) if name.endswith(".json") else path.read_text(encoding="utf-8", errors="replace")
                if name.endswith(".json"):
                    print("diagnostic keys:", sorted(data.keys()))
                    print("analyses_inventory:", json.dumps(data.get("analyses_inventory"), indent=2))
                    for side in ("thermal", "structural"):
                        print(f"--- children_before[{side}] ---")
                        for row in data.get("children_before", {}).get(side, []):
                            print(json.dumps(row, ensure_ascii=True)[:1500])
                    print("diagnostic_errors:", data.get("diagnostic_errors"))
                else:
                    print(data[:3000])
        return 0

    metrics = evaluate_benchmark(run_dir, transport, config)
    write_json(metrics_report, metrics)
    print("checks:")
    print(json.dumps(metrics["checks"], ensure_ascii=False, indent=2))
    print(
        "summary:",
        json.dumps(
            {
                "analytic": metrics.get("analytic"),
                "thermal_values_C": metrics.get("thermal_values_C"),
                "structural_values": metrics.get("structural_values"),
                "ux_global_relative_error_vs_analytic": metrics.get("ux_global_relative_error_vs_analytic"),
                "tip_ux_relative_error_vs_analytic": metrics.get("tip_ux_relative_error_vs_analytic"),
                "tip_ux_average_relative_error_vs_analytic": metrics.get(
                    "tip_ux_average_relative_error_vs_analytic"
                ),
                "all_checks_passed": metrics.get("all_checks_passed"),
                "metrics_report": str(metrics_report),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return 0 if metrics.get("all_checks_passed") else 4


if __name__ == "__main__":
    raise SystemExit(main())
