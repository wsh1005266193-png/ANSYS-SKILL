"""Real Modal -> Random Vibration benchmark for the controlled Cantilever fixture.

Launch route: only ``cae_auto.ansys.run_workbench_mechanical_batch``.  The
script creates a fresh project from the Random Vibration template, adds and
links the upstream Modal analysis in the shared Mechanical model, solves at
4x and 1x PSD, verifies solver logs/readback, and writes only G3 reports.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.ansys.modal_random import (  # noqa: E402
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    ModalRandomSetup,
    PSDPoint,
    extract_modal_frequencies,
    extract_psd_values,
    extract_rv_frequencies,
    parse_quantity_string,
    render_modal_random_readback,
    render_modal_random_setup,
)


RUN_ROOT = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\modal_random")
GEOMETRY = ROOT / "cases" / "_benchmarks" / "cantilever_static" / "input" / "Cantilever.stp"
INVENTORY = ROOT / "cases" / "_benchmarks" / "cantilever_static" / "observed_inventory.json"
TRANSPORT_REPORT = ROOT / "reports" / "G3_modal_random_transport.json"
METRICS_REPORT = ROOT / "reports" / "G3_modal_random_metrics.json"

PSD_POINTS = (
    PSDPoint(20.0, 0.01),
    PSDPoint(20000.0, 0.01),
)
SCALE_FACTOR = 4.0

# Historical m0/l1_link_modal/r10 values from the same fixture and host.
M0_R10_FREQUENCIES_HZ = (
    723.7238001822,
    1761.800913656,
    4240.101660487,
    4531.836172286,
    8653.06559615,
    9433.784783346,
)
M0_R10_BASELINE_DISPLACEMENT_M = 4.826404619961977e-06
M0_R10_SCALED_DISPLACEMENT_M = 9.652809239923954e-06
M0_R10_BASELINE_STRESS_PA = 5385393.5
M0_R10_SCALED_STRESS_PA = 10770787.0


def rel_error(actual: float, expected: float) -> float:
    return abs(actual - expected) / max(abs(expected), 1e-300)


def within(actual: float, expected: float, tolerance: float) -> bool:
    return math.isfinite(actual) and math.isfinite(expected) and rel_error(actual, expected) <= tolerance


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def solver_processes_for(run_dir: Path) -> tuple[bool, list[dict[str, Any]], str]:
    command = (
        "$names = @('RunWB2.exe','AnsysWBU.exe','Ansys252.exe','MAPDL.exe');"
        "$hit = @(Get-CimInstance Win32_Process | Where-Object { "
        f"$names -contains $_.Name -and $_.CommandLine -like '*{str(run_dir)}*' "
        "} | Select-Object ProcessId,Name,CommandLine);"
        "ConvertTo-Json -InputObject $hit -Compress"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    if completed.returncode != 0:
        return False, [], completed.stderr.strip()
    text = completed.stdout.strip()
    if not text:
        return True, [], ""
    parsed = json.loads(text)
    if isinstance(parsed, dict):
        parsed = [parsed]
    return True, parsed, ""


def validate_fixture_selection() -> None:
    inventory = load_json(INVENTORY)
    bodies = inventory["bodies"]
    assert len(bodies) == 2
    body = bodies[1]
    assert body["name"] == "Base|Cantilever"
    face_ids = {face["id"] for face in body["faces"]}
    assert 368 in face_ids
    # Document why the explicit indices are valid for this controlled fixture.
    print(
        "fixture: body[1]=Base|Cantilever face[368] exists; "
        f"geometry={GEOMETRY}"
    )


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "r01"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", tag) or not tag.isascii():
        print(f"invalid ASCII tag: {tag!r}")
        return 2
    validate_fixture_selection()
    run_dir = RUN_ROOT / tag
    config = ModalRandomSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        psd_points=PSD_POINTS,
        direction="Y",
        element_size_mm=2.0,
        outputs=(OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS),
        maximum_modes=6,
        linearity_scale_factor=SCALE_FACTOR,
        result_prefix="cantilever_modal_rv",
    )
    setup_script = render_modal_random_setup(config)
    readback_script = render_modal_random_readback()

    try:
        result = run_workbench_mechanical_batch(
            run_dir,
            template="Random Vibration",
            geometry_file=GEOMETRY,
            mech_setup_script=setup_script,
            mech_readback_script=readback_script,
            timeout_s=720,
            setup_timeout_s=360,
            finalize_update=True,
        )
    except Exception as exc:
        error_payload = {"launch_error": repr(exc), "run_dir": str(run_dir)}
        write_json(TRANSPORT_REPORT, error_payload)
        print("RUNNER_ERROR", repr(exc))
        return 2

    write_json(TRANSPORT_REPORT, json.loads(result.to_json()))
    print(result.to_json())
    print("journal_log_tail:")
    print("\n".join(result.journal_log.splitlines()[-15:]))
    if not (result.returncode == 0 and result.done and not result.timed_out and not result.failed_marker):
        for name in ("mechanical_error.txt", "mech_status.txt", "results_partial.json"):
            path = run_dir / name
            if path.exists():
                print(f"--- {name} ---")
                print(path.read_text(encoding="utf-8", errors="replace")[:8000])
        return 1

    checks: dict[str, bool] = {}
    metrics: dict[str, Any] = {
        "schema_version": "1.0",
        "run_dir": str(run_dir),
        "tag": tag,
        "duration_s": result.duration_s,
        "transport": json.loads(result.to_json()),
    }

    checks["runner_exit_zero"] = result.returncode == 0
    checks["runner_done_marker"] = result.done
    checks["runner_not_timed_out"] = not result.timed_out
    checks["runner_no_failed_marker"] = not result.failed_marker
    checks["mechanical_error_absent"] = not (run_dir / "mechanical_error.txt").exists()

    results = load_json(run_dir / "results.json")
    readback = load_json(run_dir / "results_after_update.json")
    metrics["results"] = results
    metrics["readback"] = readback

    wbpj_files = list(run_dir.rglob("*.wbpj"))
    mechdb_files = list(run_dir.rglob("*.mechdb"))
    checks["native_wbpj_saved"] = bool(wbpj_files)
    checks["native_mechdb_saved"] = bool(mechdb_files)
    metrics["native_files"] = {
        "wbpj": [str(path.relative_to(run_dir)) for path in wbpj_files],
        "mechdb": [str(path.relative_to(run_dir)) for path in mechdb_files],
    }

    checks["setup_complete"] = results.get("setup_complete") == "1"
    checks["readback_status_ok"] = readback.get("readback_status") == "OK"
    checks["modal_created_by_mechanical_api"] = (
        results.get("modal_creation_mode") == "Model.AddModalAnalysis()"
    )
    checks["modal_linked_to_rv"] = (
        results.get("initial_condition_link_type") == "Modal"
        and results.get("initial_condition_link_name") == results.get("modal_name")
        and "Modal (Modal)" == results.get("initial_condition_name_after")
    )
    checks["requested_direction_y"] = (
        results.get("requested_direction") == "Y"
        and results.get("psd_direction") == "YAxis"
        and readback.get("spectrum_psd_direction") == "YAxis"
    )
    checks["psd_unit_verified"] = results.get("psd_unit") == "gravity gravity Hz^-1"
    checks["maximum_modes_read_6"] = (
        results.get("maximum_modes_requested") == "6"
        and results.get("maximum_modes_read") == "6"
        and readback.get("modal_maximum_modes_to_find") == "6"
    )
    checks["active_body_is_cantilever"] = (
        results.get("active_body_names") == "Base|Cantilever"
        and results.get("suppressed_body_indices") == "0"
    )
    checks["psd_boundary_condition_assigned"] = bool(
        results.get("psd_boundary_condition_name")
    ) and results.get("psd_boundary_condition_state") == "FullyDefined"
    checks["psd_state_fully_defined"] = results.get("psd_state") == "FullyDefined"

    for stage in ("scaled", "baseline"):
        checks[f"{stage}_modal_solved"] = (
            results.get(f"{stage}_after_solve_modal_state") == "Solved"
            and results.get(f"{stage}_after_solve_modal_solution_state") == "Solved"
        )
        checks[f"{stage}_rv_solved"] = (
            results.get(f"{stage}_after_solve_rv_state") == "Solved"
            and results.get(f"{stage}_after_solve_rv_solution_state") == "Solved"
        )
    checks["final_modal_still_solved"] = (
        results.get("final_modal_state") == "Solved"
        and results.get("final_modal_solution_state") == "Solved"
    )
    checks["final_rv_still_solved"] = (
        results.get("final_rv_state") == "Solved"
        and results.get("final_rv_solution_state") == "Solved"
    )

    modal_dir = Path(results["modal_solver_files_directory"]).resolve()
    rv_dir = Path(results["rv_solver_files_directory"]).resolve()
    resolved_run_dir = run_dir.resolve()
    checks["modal_solver_dir_inside_run"] = modal_dir.is_relative_to(resolved_run_dir)
    checks["rv_solver_dir_inside_run"] = rv_dir.is_relative_to(resolved_run_dir)
    modal_solve_path = modal_dir / "solve.out"
    rv_solve_path = rv_dir / "solve.out"
    modal_snapshot_path = run_dir / "solve_out_modal.txt"
    rv_scaled_path = run_dir / "solve_out_rv_scaled.txt"
    rv_baseline_path = run_dir / "solve_out_rv_baseline.txt"
    checks["actual_modal_solve_out_exists"] = modal_solve_path.is_file()
    checks["actual_rv_solve_out_exists"] = rv_solve_path.is_file()
    checks["all_log_snapshots_exist"] = all(
        path.is_file()
        for path in (modal_snapshot_path, rv_scaled_path, rv_baseline_path)
    )
    if not checks["all_log_snapshots_exist"]:
        write_json(METRICS_REPORT, {"checks": checks, "metrics": metrics})
        print(json.dumps(checks, ensure_ascii=False, indent=2))
        return 4

    modal_actual = modal_solve_path.read_text(encoding="utf-8", errors="replace")
    rv_actual = rv_solve_path.read_text(encoding="utf-8", errors="replace")
    modal_snapshot = modal_snapshot_path.read_text(encoding="utf-8", errors="replace")
    rv_scaled_text = rv_scaled_path.read_text(encoding="utf-8", errors="replace")
    rv_baseline_text = rv_baseline_path.read_text(encoding="utf-8", errors="replace")

    checks["all_solver_logs_run_completed"] = all(
        "RUN COMPLETED" in text
        for text in (modal_actual, rv_actual, modal_snapshot, rv_scaled_text, rv_baseline_text)
    )
    checks["no_verification_run_marker"] = not any(
        "VERIFICATION RUN ONLY" in text or "VERIFICATION RUN" in text
        for text in (modal_actual, rv_actual, modal_snapshot, rv_scaled_text, rv_baseline_text)
    )
    checks["rv_baseline_snapshot_equals_final_actual_log"] = (
        hashlib.sha256(rv_baseline_path.read_bytes()).hexdigest()
        == hashlib.sha256(rv_solve_path.read_bytes()).hexdigest()
    )
    checks["rv_scaled_log_has_psd_table"] = "PSD VALUES (DIAGONAL) FOR TABLE" in rv_scaled_text
    checks["rv_baseline_log_has_psd_table"] = "PSD VALUES (DIAGONAL) FOR TABLE" in rv_baseline_text
    checks["rv_log_reports_acceleration_psd"] = bool(
        re.search(
            r"PSD\s+TYPE\s+FOR\s+TABLE\s+(?:NUMBER\s+)?1\s+IS\s+ACCG",
            rv_actual,
        )
    )
    checks["rv_log_reports_closed_form_integration"] = (
        "PSD INTEGRATION WILL BE PERFORMED IN CLOSED FORM" in rv_actual
    )
    checks["modal_damping_1pct_observed"] = bool(
        re.search(r"MODAL DAMPING RATIO[ .]*0\.10000E-01", rv_actual)
    )

    try:
        modal_freqs = extract_modal_frequencies(modal_snapshot)
        modal_freqs_actual = extract_modal_frequencies(modal_actual)
        rv_freqs = extract_rv_frequencies(rv_actual)
    except ValueError as exc:
        modal_freqs = ()
        modal_freqs_actual = ()
        rv_freqs = ()
        print("frequency_parse_error:", exc)
    checks["six_modal_frequencies_parsed"] = len(modal_freqs) == 6
    checks["six_modal_frequencies_in_actual_log"] = len(modal_freqs_actual) == 6
    checks["modal_frequencies_strictly_increasing_positive"] = (
        len(modal_freqs) == 6
        and all(value > 0.0 and math.isfinite(value) for value in modal_freqs)
        and all(a < b for a, b in zip(modal_freqs, modal_freqs[1:]))
    )
    checks["rv_log_uses_six_frequencies"] = len(rv_freqs) == 6
    checks["rv_frequencies_match_modal_within_1e-4"] = (
        len(rv_freqs) == len(modal_freqs)
        and all(within(a, b, 1e-4) for a, b in zip(rv_freqs, modal_freqs))
    )
    checks["modal_frequencies_match_snapshot"] = bool(
        modal_freqs
        and len(modal_freqs) == len(modal_freqs_actual)
        and all(within(a, b, 1e-9) for a, b in zip(modal_freqs, modal_freqs_actual))
    )
    frequency_errors = (
        [rel_error(actual, expected) for actual, expected in zip(modal_freqs, M0_R10_FREQUENCIES_HZ)]
        if len(modal_freqs) == len(M0_R10_FREQUENCIES_HZ)
        else []
    )
    checks["modal_frequencies_reproduce_m0_r10_within_1e-4"] = bool(
        frequency_errors and max(frequency_errors) <= 1e-4
    )

    expected_baseline_psd = [point.level_g2_per_hz for point in PSD_POINTS]
    expected_scaled_psd = [point.level_g2_per_hz * SCALE_FACTOR for point in PSD_POINTS]
    try:
        scaled_psd_values = extract_psd_values(rv_scaled_text)
        baseline_psd_values = extract_psd_values(rv_baseline_text)
        actual_psd_values = extract_psd_values(rv_actual)
    except ValueError as exc:
        scaled_psd_values = ()
        baseline_psd_values = ()
        actual_psd_values = ()
        print("psd_parse_error:", exc)
    checks["scaled_solver_input_is_4x_psd"] = (
        len(scaled_psd_values) == len(expected_scaled_psd)
        and all(within(a, b, 1e-6) for a, b in zip(scaled_psd_values, expected_scaled_psd))
    )
    checks["baseline_solver_input_is_1x_psd"] = (
        len(baseline_psd_values) == len(expected_baseline_psd)
        and all(within(a, b, 1e-6) for a, b in zip(baseline_psd_values, expected_baseline_psd))
    )
    checks["actual_final_solver_input_is_1x_psd"] = (
        len(actual_psd_values) == len(expected_baseline_psd)
        and all(within(a, b, 1e-6) for a, b in zip(actual_psd_values, expected_baseline_psd))
    )

    def parse_result(stage: str, kind: str) -> tuple[float, str]:
        key = f"{stage}_rv_{kind}_maximum"
        raw = results.get(key)
        if not isinstance(raw, str):
            raise ValueError(f"missing {key}")
        return parse_quantity_string(raw)

    numeric_values: dict[str, float] = {}
    try:
        base_disp, base_disp_unit = parse_result("baseline", "directional_deformation")
        scaled_disp, scaled_disp_unit = parse_result("scaled", "directional_deformation")
        base_stress, base_stress_unit = parse_result("baseline", "equivalent_stress")
        scaled_stress, scaled_stress_unit = parse_result("scaled", "equivalent_stress")
        numeric_values.update(
            base_displacement_m=base_disp,
            scaled_displacement_m=scaled_disp,
            base_stress_Pa=base_stress,
            scaled_stress_Pa=scaled_stress,
        )
    except ValueError as exc:
        print("result_parse_error:", exc)
        base_disp = scaled_disp = base_stress = scaled_stress = float("nan")
        base_disp_unit = scaled_disp_unit = base_stress_unit = scaled_stress_unit = ""

    checks["result_units_are_si_m_and_pa"] = (
        base_disp_unit == scaled_disp_unit == "m"
        and base_stress_unit == scaled_stress_unit == "Pa"
    )
    checks["all_result_maxima_finite_and_positive"] = all(
        math.isfinite(value) and value > 0.0
        for value in (base_disp, scaled_disp, base_stress, scaled_stress)
    )
    deformation_ratio = scaled_disp / base_disp if base_disp > 0.0 else float("nan")
    stress_ratio = scaled_stress / base_stress if base_stress > 0.0 else float("nan")
    target_ratio = math.sqrt(SCALE_FACTOR)
    checks["deformation_psd_linearity_ratio_2_within_2pct"] = within(
        deformation_ratio, target_ratio, 0.02
    )
    checks["stress_psd_linearity_ratio_2_within_2pct"] = within(
        stress_ratio, target_ratio, 0.02
    )
    checks["baseline_displacement_reproduces_m0_r10_within_1e-4"] = within(
        base_disp, M0_R10_BASELINE_DISPLACEMENT_M, 1e-4
    )
    checks["scaled_displacement_reproduces_m0_r10_within_1e-4"] = within(
        scaled_disp, M0_R10_SCALED_DISPLACEMENT_M, 1e-4
    )
    checks["baseline_stress_reproduces_m0_r10_within_1e-4"] = within(
        base_stress, M0_R10_BASELINE_STRESS_PA, 1e-4
    )
    checks["scaled_stress_reproduces_m0_r10_within_1e-4"] = within(
        scaled_stress, M0_R10_SCALED_STRESS_PA, 1e-4
    )

    # Reopened/readback states and values.
    checks["readback_two_analyses"] = (
        readback.get("analysis_count") == "2"
        and readback.get("modal_analysis_type") == "Modal"
        and readback.get("spectrum_analysis_type") == "Spectrum"
    )
    checks["readback_analyses_and_solutions_solved"] = all(
        readback.get(key) == "Solved"
        for key in (
            "modal_analysis_state",
            "modal_solution_state",
            "spectrum_analysis_state",
            "spectrum_solution_state",
        )
    )
    checks["readback_modal_link_preserved"] = (
        readback.get("spectrum_initial_condition_link_type") == "Modal"
        and readback.get("spectrum_initial_condition_link_name") == "Modal"
        and readback.get("spectrum_initial_condition_name") == "Modal (Modal)"
    )
    checks["readback_psd_direction_and_table_preserved"] = (
        readback.get("spectrum_psd_direction") == "YAxis"
        and readback.get("spectrum_psd_state") == "FullyDefined"
        and "0.01" in str(readback.get("spectrum_psd_load_data", ""))
    )
    checks["readback_results_solved"] = (
        readback.get("spectrum_result_DirectionalDeformation_state") == "Solved"
        and readback.get("spectrum_result_EquivalentStressPSD_state") == "Solved"
    )

    readback_disp = float("nan")
    readback_stress = float("nan")
    try:
        readback_disp, readback_disp_unit = parse_quantity_string(
            readback["spectrum_result_DirectionalDeformation_maximum"]
        )
        readback_stress, readback_stress_unit = parse_quantity_string(
            readback["spectrum_result_EquivalentStressPSD_maximum"]
        )
        checks["readback_units_are_si_m_and_pa"] = (
            readback_disp_unit == "m" and readback_stress_unit == "Pa"
        )
    except Exception as exc:
        print("readback_parse_error:", repr(exc))
        checks["readback_units_are_si_m_and_pa"] = False
    checks["readback_displacement_matches_solve_value"] = within(
        readback_disp, base_disp, 1e-6
    )
    checks["readback_stress_matches_solve_value"] = within(
        readback_stress, base_stress, 1e-6
    )

    proc_query_ok, processes, proc_error = solver_processes_for(run_dir)
    checks["solver_process_query_ok"] = proc_query_ok
    checks["no_lane_solver_process_remains"] = proc_query_ok and not processes

    metrics.update(
        {
            "modal_frequencies_hz": list(modal_freqs),
            "m0_r10_reference_frequencies_hz": list(M0_R10_FREQUENCIES_HZ),
            "max_modal_frequency_relative_difference_vs_m0_r10": (
                max(frequency_errors) if frequency_errors else None
            ),
            "psd_unit": results.get("psd_unit"),
            "psd_values_from_solver_scaled": list(scaled_psd_values),
            "psd_values_from_solver_baseline": list(baseline_psd_values),
            "baseline_result": {
                "directional_deformation_maximum": results.get(
                    "baseline_rv_directional_deformation_maximum"
                ),
                "equivalent_stress_maximum": results.get(
                    "baseline_rv_equivalent_stress_maximum"
                ),
                "directional_deformation_m": base_disp,
                "equivalent_stress_Pa": base_stress,
            },
            "scaled_result": {
                "directional_deformation_maximum": results.get(
                    "scaled_rv_directional_deformation_maximum"
                ),
                "equivalent_stress_maximum": results.get(
                    "scaled_rv_equivalent_stress_maximum"
                ),
                "directional_deformation_m": scaled_disp,
                "equivalent_stress_Pa": scaled_stress,
            },
            "linearity": {
                "scale_factor": SCALE_FACTOR,
                "expected_ratio": target_ratio,
                "directional_deformation_ratio": deformation_ratio,
                "equivalent_stress_ratio": stress_ratio,
                "directional_deformation_relative_error": rel_error(
                    deformation_ratio, target_ratio
                )
                if math.isfinite(deformation_ratio)
                else None,
                "equivalent_stress_relative_error": rel_error(
                    stress_ratio, target_ratio
                )
                if math.isfinite(stress_ratio)
                else None,
            },
            "readback": {
                "directional_deformation_m": readback_disp,
                "equivalent_stress_Pa": readback_stress,
                "analysis_count": readback.get("analysis_count"),
                "spectrum_psd_load_data": readback.get("spectrum_psd_load_data"),
            },
            "process_check": {
                "command_ok": proc_query_ok,
                "error": proc_error,
                "matching_processes": processes,
            },
            "checks": checks,
            "all_checks_passed": all(checks.values()),
        }
    )
    write_json(METRICS_REPORT, metrics)
    print("checks:")
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    print(
        "summary:",
        json.dumps(
            {
                "frequencies_hz": list(modal_freqs),
                "baseline_displacement_m": base_disp,
                "scaled_displacement_m": scaled_disp,
                "displacement_ratio": deformation_ratio,
                "baseline_stress_Pa": base_stress,
                "scaled_stress_Pa": scaled_stress,
                "stress_ratio": stress_ratio,
                "psd_scaled_log_values": list(scaled_psd_values),
                "psd_baseline_log_values": list(baseline_psd_values),
                "all_checks_passed": all(checks.values()),
                "metrics_report": str(METRICS_REPORT),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return 0 if all(checks.values()) else 4


if __name__ == "__main__":
    raise SystemExit(main())
