"""Real Modal -> Response Spectrum probe/verifier for the Cantilever fixture.

Live launch route: ``cae_auto.ansys.modal_shock.run_modal_shock_linked``, an
equivalent same-lease Workbench journal wrapper that creates linked Modal and
Response Spectrum systems via ``CreateSystemFromTemplateAndSystem`` and owns
``SolverLease`` at G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock.

Offline re-verification: ``--verify-only <run_dir>`` reads existing raw
evidence without launching ANSYS.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys.modal_random import extract_modal_frequencies  # noqa: E402
from cae_auto.ansys.modal_shock import (  # noqa: E402
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    ModalShockSetup,
    SRSPoint,
    parse_quantity_string,
    run_modal_shock_linked,
)

RUN_ROOT = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes")
GEOMETRY = ROOT / "cases" / "_benchmarks" / "cantilever_static" / "input" / "Cantilever.stp"
INVENTORY = ROOT / "cases" / "_benchmarks" / "cantilever_static" / "observed_inventory.json"
TRANSPORT_REPORT = ROOT / "reports" / "G3_shock_transport.json"
LINKED_TRANSPORT_REPORT = ROOT / "reports" / "G3_shock_linked_transport.json"
METRICS_REPORT = ROOT / "reports" / "G3_shock_metrics.json"

SRS_POINTS = (SRSPoint(20.0, 1.0), SRSPoint(20000.0, 1.0))
DAMPING_RATIO = 0.02
MODE_COMBINATION = "CQC"
DIRECTION = "Y"
MAXIMUM_MODES = 6
ELEMENT_SIZE_MM = 2.0
R02_MODAL_FREQUENCIES_HZ = (
    723.7238001822,
    1761.800913656,
    4240.101660487,
    4531.836172286,
    8653.06559615,
    9433.784783346,
)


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
    print(f"fixture: body[1]=Base|Cantilever face[368] exists; geometry={GEOMETRY}")


def find_analysis_prefix(data: dict[str, Any], analysis_type: str) -> str:
    suffix = "_analysis_type"
    prefixes = [
        key[: -len(suffix)]
        for key, value in data.items()
        if key.endswith(suffix) and value == analysis_type
    ]
    if len(prefixes) != 1:
        raise ValueError(f"expected one readback analysis of type {analysis_type!r}, got {prefixes!r}")
    return prefixes[0]


def token_number(text: str) -> float:
    match = re.match(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?)\s*\[", text)
    if match is None:
        raise ValueError(f"cannot parse numeric token: {text!r}")
    return float(match.group(1))


def parse_unit_or_raw(text: str) -> tuple[float, str | None]:
    try:
        return parse_quantity_string(text)
    except ValueError:
        value = float(str(text).strip())
        if not math.isfinite(value):
            raise ValueError(f"non-finite raw numeric result: {text!r}")
        return value, None


def validate_run(run_dir: Path, tag: str, transport: dict[str, Any]) -> int:
    checks: dict[str, bool] = {}
    metrics: dict[str, Any] = {
        "schema_version": "1.0",
        "run_dir": str(run_dir),
        "tag": tag,
        "duration_s": transport.get("duration_s"),
        "transport": transport,
    }
    checks["runner_exit_zero"] = transport.get("returncode") == 0
    checks["runner_done_marker"] = bool(transport.get("done"))
    checks["runner_not_timed_out"] = not bool(transport.get("timed_out"))
    checks["runner_no_failed_marker"] = not bool(transport.get("failed_marker"))
    checks["mechanical_error_absent"] = not (run_dir / "mechanical_error.txt").exists()
    status_path = run_dir / "mech_status.txt"
    checks["mech_status_ok"] = status_path.is_file() and status_path.read_text(encoding="utf-8").strip() == "OK"

    results = load_json(run_dir / "results.json")
    readback = load_json(run_dir / "results_after_update.json")
    metrics["results"] = results
    metrics["readback"] = readback
    try:
        rs_prefix = find_analysis_prefix(readback, results.get("rs_analysis_type", "ResponseSpectrum"))
        modal_prefix = find_analysis_prefix(readback, "Modal")
    except ValueError as exc:
        rs_prefix = ""
        modal_prefix = ""
        metrics["readback_prefix_error"] = repr(exc)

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
    checks["modal_available_from_workbench_modal_system"] = results.get("modal_creation_mode") in (
        "existing",
        "Model.AddModalAnalysis()",
    )
    checks["rs_template_is_response_spectrum"] = (
        results.get("rs_analysis_type") == "ResponseSpectrum"
        and "response" in str(results.get("rs_name", "")).lower()
    )
    checks["modal_linked_to_rs_through_initial_condition"] = (
        results.get("initial_condition_link_type") == "Modal"
        and results.get("initial_condition_link_name") == results.get("modal_name")
        and results.get("initial_condition_link_property") in ("ModalICEnvironment", "ModalEnvironmentRSIC")
        and results.get("initial_condition_name_after") == "Modal (Modal)"
    )
    checks["requested_direction_y"] = (
        results.get("requested_direction") == "Y"
        and results.get("rs_direction") == "YAxis"
        and readback.get(f"{rs_prefix}_rs_direction") == "YAxis"
    )
    checks["maximum_modes_read_6"] = (
        results.get("maximum_modes_requested") == "6"
        and results.get("maximum_modes_read") == "6"
        and results.get("rs_maximum_modes_read") == "6"
        and readback.get(f"{modal_prefix}_setting_MaximumModesToFind") == "6"
        and readback.get(f"{rs_prefix}_setting_NumberOfModesToUse") == "6"
    )
    checks["spectrum_type_single_point"] = (
        results.get("rs_spectrum_type") == "SinglePoint"
        and readback.get(f"{rs_prefix}_setting_SpectrumType") == "SinglePoint"
    )
    checks["mode_combination_cqc"] = (
        results.get("rs_mode_combination") == MODE_COMBINATION
        and readback.get(f"{rs_prefix}_setting_ModesCombinationType") == MODE_COMBINATION
    )
    checks["damping_ratio_0p02"] = (
        results.get("rs_damping_ratio_read") == "0.02"
        and results.get("rs_damping_property") in ("ConstantDampingRatio", "DampingRatio")
        and abs(float(readback.get(f"{rs_prefix}_setting_ConstantDampingRatio", "nan")) - DAMPING_RATIO) <= 1e-12
    )
    checks["active_body_is_cantilever"] = (
        results.get("active_body_names") == "Base|Cantilever"
        and results.get("suppressed_body_indices") == "0"
        and readback.get("body_suppressed") == "0:True | 1:False"
    )
    checks["fixed_support_fully_defined"] = (
        results.get("fixed_support_state") == "FullyDefined"
        and readback.get(f"{modal_prefix}_fixed_support_state") == "FullyDefined"
    )
    checks["rs_load_fully_defined"] = (
        results.get("rs_load_state") == "FullyDefined"
        and readback.get(f"{rs_prefix}_rs_state") == "FullyDefined"
    )
    checks["rs_boundary_condition_all_supports"] = (
        results.get("rs_boundary_condition_name") == "AllSupports"
        and readback.get(f"{rs_prefix}_rs_boundary_condition") == "AllSupports"
    )
    try:
        readback_freqs = [
            token.strip()
            for token in str(readback.get(f"{rs_prefix}_rs_frequency_readback", "")).split("|")
        ]
        readback_outputs = [
            token.strip()
            for token in str(readback.get(f"{rs_prefix}_rs_output_readback", "")).split("|")
        ]
    except Exception:
        readback_freqs = []
        readback_outputs = []
    checks["rs_load_table_has_two_rows"] = len(readback_freqs) == 2 and len(readback_outputs) == 2
    try:
        freq_values = [token_number(token) for token in readback_freqs]
        output_values = [token_number(token) for token in readback_outputs]
    except ValueError:
        freq_values = []
        output_values = []
    checks["rs_load_table_frequencies_20_20000_hz"] = (
        len(freq_values) == 2
        and within(freq_values[0], 20.0, 1e-9)
        and within(freq_values[1], 20000.0, 1e-9)
    )
    checks["rs_load_table_acceleration_is_1g"] = (
        len(output_values) == 2
        and all(within(value, 9.80665, 1e-5) for value in output_values)
    )
    props = str(results.get("rs_load_all_properties", ""))
    checks["details_view_properties_valid_and_defined"] = all(
        token in props
        for token in (
            "Name=BoundaryCondition;Value=AllSupports",
            "Name=LoadData;Value=[9.80665 [m sec^-1 sec^-1],9.80665 [m sec^-1 sec^-1]]",
            "Name=ScaleFactor;Value=1.0",
            "Name=Direction;Value=YAxis",
        )
    ) and "IsValid=False" not in props

    checks["final_modal_solved"] = (
        results.get("final_modal_state") == "Solved"
        and results.get("final_modal_solution_state") == "Solved"
    )
    checks["final_rs_solved"] = (
        results.get("final_rs_state") == "Solved"
        and results.get("final_rs_solution_state") == "Solved"
    )
    checks["final_deformation_solved"] = results.get("final_rs_directional_deformation_state") == "Solved"
    checks["final_stress_solved"] = results.get("final_rs_equivalent_stress_state") == "Solved"
    checks["readback_analysis_count_two"] = readback.get("analysis_count") == "2"
    checks["readback_modal_and_rs_solved"] = all(
        readback.get(f"{prefix}_{state}") == "Solved"
        for prefix in (modal_prefix, rs_prefix)
        for state in ("analysis_state", "solution_state")
    )
    checks["readback_modal_link_preserved"] = (
        readback.get(f"{rs_prefix}_initial_condition_link_type") == "Modal"
        and readback.get(f"{rs_prefix}_initial_condition_link_name") == results.get("modal_name")
        and readback.get(f"{rs_prefix}_initial_condition_link_property") in ("ModalICEnvironment", "ModalEnvironmentRSIC")
        and readback.get(f"{rs_prefix}_initial_condition_name") == "Modal (Modal)"
    )
    checks["readback_rs_load_preserved"] = (
        readback.get(f"{rs_prefix}_rs_direction") == "YAxis"
        and readback.get(f"{rs_prefix}_rs_state") == "FullyDefined"
        and "9.80665" in str(readback.get(f"{rs_prefix}_rs_load_data", ""))
        and len(str(readback.get(f"{rs_prefix}_rs_frequency_readback", "")).split("|")) == 2
    )
    checks["readback_results_solved"] = (
        readback.get(f"{rs_prefix}_result_DirectionalDeformation_state") == "Solved"
        and readback.get(f"{rs_prefix}_result_EquivalentStressRS_state") == "Solved"
    )

    modal_dir = Path(results["modal_solver_files_directory"]).resolve()
    rs_dir = Path(results["rs_solver_files_directory"]).resolve()
    resolved_run_dir = run_dir.resolve()
    checks["modal_solver_dir_inside_run"] = modal_dir.is_relative_to(resolved_run_dir)
    checks["rs_solver_dir_inside_run"] = rs_dir.is_relative_to(resolved_run_dir)
    modal_solve_path = modal_dir / "solve.out"
    rs_solve_path = rs_dir / "solve.out"
    modal_snapshot_path = run_dir / "solve_out_modal.txt"
    rs_snapshot_path = run_dir / "solve_out_rs.txt"
    checks["actual_modal_solve_out_exists"] = modal_solve_path.is_file()
    checks["actual_rs_solve_out_exists"] = rs_solve_path.is_file()
    checks["all_log_snapshots_exist"] = all(
        path.is_file() for path in (modal_snapshot_path, rs_snapshot_path)
    )
    if not checks["all_log_snapshots_exist"]:
        write_json(METRICS_REPORT, {"checks": checks, "metrics": metrics})
        print(json.dumps(checks, ensure_ascii=False, indent=2))
        return 4

    modal_actual = modal_solve_path.read_text(encoding="utf-8", errors="replace")
    rs_actual = rs_solve_path.read_text(encoding="utf-8", errors="replace")
    modal_snapshot = modal_snapshot_path.read_text(encoding="utf-8", errors="replace")
    rs_snapshot = rs_snapshot_path.read_text(encoding="utf-8", errors="replace")
    logs = (modal_actual, rs_actual, modal_snapshot, rs_snapshot)
    checks["all_solver_logs_run_completed"] = all("RUN COMPLETED" in text for text in logs)
    checks["no_verification_run_marker"] = not any(
        "VERIFICATION RUN ONLY" in text or "VERIFICATION RUN" in text for text in logs
    )
    checks["modal_snapshot_equals_final_actual_log"] = modal_snapshot_path.read_bytes() == modal_solve_path.read_bytes()
    checks["rs_snapshot_equals_final_actual_log"] = rs_snapshot_path.read_bytes() == rs_solve_path.read_bytes()

    checks["rs_log_is_response_spectrum_analysis"] = "PERFORM A SPECTRUM ANALYSIS" in rs_snapshot
    checks["rs_log_single_point_excitation"] = "USE SINGLE POINT EXCITATION RESPONSE SPECTRUM" in rs_snapshot
    checks["rs_log_acceleration_loading"] = bool(
        re.search(r"SPECTRUM LOADING TYPE[ .]*ACCELERATION", rs_snapshot)
    )
    checks["rs_log_cqc_combination"] = (
        "COMBINE MODES USING THE CQC METHOD" in rs_snapshot
        and bool(re.search(r"MODE COMBINATION TYPE[ .]*CQC", rs_snapshot))
    )
    checks["rs_log_damping_0p02"] = bool(
        re.search(r"MODAL DAMPING RATIO[ .]*0\.20000E-01", rs_snapshot)
    ) and bool(re.search(r"DAMPING RATIO =\s+0\.0200", rs_snapshot))
    checks["rs_log_frequency_table_20_20000hz"] = bool(
        re.search(r"FREQ=\s+20\.0\s+0\.200E\+05", rs_snapshot)
    ) and "NUMBER OF FREQUENCIES IN TABLE =  2" in rs_snapshot
    checks["rs_log_spectral_acceleration_9p8067_2pts"] = bool(
        re.search(r"SV=\s+9\.8067\s+9\.8067", rs_snapshot)
    )

    try:
        modal_freqs = extract_modal_frequencies(modal_snapshot)
        modal_freqs_actual = extract_modal_frequencies(modal_actual)
    except ValueError as exc:
        modal_freqs = ()
        modal_freqs_actual = ()
        print("frequency_parse_error:", exc)
    checks["six_modal_frequencies_parsed"] = len(modal_freqs) == 6
    checks["six_modal_frequencies_in_actual_log"] = len(modal_freqs_actual) == 6
    checks["modal_frequencies_strictly_increasing_positive"] = (
        len(modal_freqs) == 6
        and all(value > 0.0 and math.isfinite(value) for value in modal_freqs)
        and all(a < b for a, b in zip(modal_freqs, modal_freqs[1:]))
    )
    checks["modal_frequencies_match_snapshot"] = bool(
        modal_freqs
        and len(modal_freqs) == len(modal_freqs_actual)
        and all(within(a, b, 1e-9) for a, b in zip(modal_freqs, modal_freqs_actual))
    )
    frequency_errors = (
        [rel_error(actual, expected) for actual, expected in zip(modal_freqs, R02_MODAL_FREQUENCIES_HZ)]
        if len(modal_freqs) == len(R02_MODAL_FREQUENCIES_HZ)
        else []
    )
    checks["modal_frequencies_reproduce_r02_within_1e-4"] = bool(
        frequency_errors and max(frequency_errors) <= 1e-4
    )

    numeric_values: dict[str, float] = {}
    try:
        disp_max, disp_max_unit = parse_quantity_string(results["final_rs_directional_deformation_maximum"])
        disp_min, disp_min_unit = parse_quantity_string(results["final_rs_directional_deformation_minimum"])
        stress_max, stress_max_unit = parse_unit_or_raw(results["final_rs_equivalent_stress_maximum"])
        stress_min, stress_min_unit = parse_unit_or_raw(results["final_rs_equivalent_stress_minimum"])
        numeric_values.update(
            directional_deformation_maximum_m=disp_max,
            directional_deformation_minimum_m=disp_min,
            equivalent_stress_maximum=stress_max,
            equivalent_stress_minimum=stress_min,
        )
    except Exception as exc:
        print("result_parse_error:", repr(exc))
        disp_max = disp_min = stress_max = stress_min = float("nan")
        disp_max_unit = disp_min_unit = ""
        stress_max_unit = stress_min_unit = None
    checks["deformation_units_m"] = disp_max_unit == disp_min_unit == "m"
    checks["stress_numeric_in_active_Pa_unit_system"] = (
        stress_max_unit is None
        and stress_min_unit is None
        and math.isfinite(float(results["final_rs_equivalent_stress_maximum"]))
        and math.isfinite(float(results["final_rs_equivalent_stress_minimum"]))
    )
    checks["directional_deformation_nonzero_finite"] = (
        math.isfinite(disp_max)
        and math.isfinite(disp_min)
        and disp_max > 0.0
    )
    checks["equivalent_stress_nonzero_finite"] = (
        math.isfinite(stress_max)
        and math.isfinite(stress_min)
        and stress_max > 0.0
        and stress_min > 0.0
    )

    readback_disp = float("nan")
    readback_stress = float("nan")
    try:
        readback_disp, readback_disp_unit = parse_quantity_string(
            readback[f"{rs_prefix}_result_DirectionalDeformation_maximum"]
        )
        readback_stress, _ = parse_unit_or_raw(
            readback[f"{rs_prefix}_result_EquivalentStressRS_maximum"]
        )
        checks["readback_deformation_unit_m"] = readback_disp_unit == "m"
    except Exception as exc:
        print("readback_parse_error:", repr(exc))
        checks["readback_deformation_unit_m"] = False
    checks["readback_displacement_matches_solve_value"] = within(readback_disp, disp_max, 1e-6)
    checks["readback_stress_matches_solve_value"] = within(readback_stress, stress_max, 1e-6)

    proc_query_ok, processes, proc_error = solver_processes_for(run_dir)
    checks["solver_process_query_ok"] = proc_query_ok
    checks["no_lane_solver_process_remains"] = proc_query_ok and not processes
    if proc_error:
        metrics["process_query_error"] = proc_error

    metrics.update(
        {
            "modal_frequencies_hz": list(modal_freqs),
            "r02_modal_frequencies_hz": list(R02_MODAL_FREQUENCIES_HZ),
            "max_modal_frequency_relative_difference_vs_r02": (
                max(frequency_errors) if frequency_errors else None
            ),
            "spectrum": {
                "direction": DIRECTION,
                "points": [
                    {"frequency_hz": point.frequency_hz, "acceleration_g": point.acceleration_g}
                    for point in SRS_POINTS
                ],
                "damping_ratio": DAMPING_RATIO,
                "mode_combination": MODE_COMBINATION,
            },
            "result": {
                "directional_deformation_maximum": results.get(
                    "final_rs_directional_deformation_maximum"
                ),
                "directional_deformation_minimum": results.get(
                    "final_rs_directional_deformation_minimum"
                ),
                "equivalent_stress_maximum": results.get(
                    "final_rs_equivalent_stress_maximum"
                ),
                "equivalent_stress_minimum": results.get(
                    "final_rs_equivalent_stress_minimum"
                ),
                **numeric_values,
            },
            "checks": checks,
        }
    )
    metrics["all_checks_passed"] = all(checks.values())
    metrics["failed_checks"] = sorted(key for key, value in checks.items() if not value)
    write_json(METRICS_REPORT, metrics)
    print(f"all_checks_passed={metrics['all_checks_passed']} checks={len(checks)}")
    if not metrics["all_checks_passed"]:
        print("failed_checks=", metrics["failed_checks"])
    print(
        "deformation_max_min=",
        results.get("final_rs_directional_deformation_maximum"),
        results.get("final_rs_directional_deformation_minimum"),
    )
    print(
        "equivalent_stress_max_min=",
        results.get("final_rs_equivalent_stress_maximum"),
        results.get("final_rs_equivalent_stress_minimum"),
    )
    return 0 if metrics["all_checks_passed"] else 4


def main() -> int:
    verify_only = len(sys.argv) > 1 and sys.argv[1] == "--verify-only"
    if verify_only:
        if len(sys.argv) < 3:
            print("usage: run_modal_shock_probe.py --verify-only <run_dir>")
            return 2
        run_dir = Path(sys.argv[2]).resolve()
        tag = run_dir.name
        candidate = None
        for path in (TRANSPORT_REPORT, LINKED_TRANSPORT_REPORT):
            if path.is_file():
                data = load_json(path)
                if Path(str(data.get("round_dir", ""))).resolve() == run_dir:
                    candidate = data
                    break
        if candidate is None:
            candidate = load_json(LINKED_TRANSPORT_REPORT) if LINKED_TRANSPORT_REPORT.is_file() else {}
        write_json(TRANSPORT_REPORT, candidate)
        return validate_run(run_dir, tag, candidate)

    tag = sys.argv[1] if len(sys.argv) > 1 else "modal_shock_linked_r01"
    if not re.fullmatch(r"modal_shock_[A-Za-z0-9_]{1,32}", tag) or not tag.isascii():
        print(f"invalid ASCII tag (must start with modal_shock_): {tag!r}")
        return 2
    validate_fixture_selection()
    run_dir = RUN_ROOT / tag
    config = ModalShockSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        srs_points=SRS_POINTS,
        direction=DIRECTION,
        element_size_mm=ELEMENT_SIZE_MM,
        damping_ratio=DAMPING_RATIO,
        mode_combination=MODE_COMBINATION,
        outputs=(OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS),
        maximum_modes=MAXIMUM_MODES,
        result_prefix="cantilever_modal_shock",
    )
    try:
        result = run_modal_shock_linked(
            run_dir,
            geometry_file=GEOMETRY,
            config=config,
            timeout_s=2400,
            setup_timeout_s=1200,
            lease_timeout_s=3600.0,
        )
    except Exception as exc:
        write_json(TRANSPORT_REPORT, {"launch_error": repr(exc), "run_dir": str(run_dir)})
        print("RUNNER_ERROR", repr(exc))
        return 2
    transport = json.loads(result.to_json())
    write_json(TRANSPORT_REPORT, transport)
    print(result.to_json())
    if not (result.returncode == 0 and result.done and not result.failed_marker and not result.timed_out):
        for name in ("mechanical_error.txt", "mech_status.txt", "results_partial.json"):
            path = run_dir / name
            if path.exists():
                print(f"--- {name} ---")
                print(path.read_text(encoding="utf-8", errors="replace")[-8000:])
        return 1
    return validate_run(run_dir, tag, transport)


if __name__ == "__main__":
    raise SystemExit(main())
