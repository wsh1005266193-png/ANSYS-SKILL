"""Real contract-driven Modal -> Random Vibration benchmark for the rv_case fixture.

Loads ``cases/_benchmarks/rv_case/case.yaml``, resolves it through
``cae_auto.planning.modal_random_resolver``, renders the Mechanical setup and
readback scripts, and launches a fresh Workbench project only through
``cae_auto.ansys.run_workbench_mechanical_batch`` (single-host SolverLease).
The fixture exercises an explicit single-material override (AL-LIKE-E70), a
``body_name`` selector and a ``body_extreme_centroid`` fixed-face selector.
The run verifies solved states, modal frequencies, 1-sigma responses, PSD 1x/4x
linearity and readback persistence.  The earlier G3 default-material benchmark
is used only as a same-fixture repeatability / material-scaling consistency
reference, not as independent physical validation.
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
    extract_modal_frequencies,
    extract_psd_values,
    extract_rv_frequencies,
    parse_quantity_string,
    render_modal_random_readback,
    render_modal_random_setup,
)
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning.modal_random_resolver import (  # noqa: E402
    build_modal_random_setup_from_case,
)

RUN_ROOT = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases\j_rv_case")
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "rv_case"
CASE_YAML = FIXTURE_DIR / "case.yaml"
INVENTORY = FIXTURE_DIR / "observed_inventory.json"
GEOMETRY = FIXTURE_DIR / "input" / "Cantilever.stp"
PRIOR_FIXTURE_GEOMETRY = (
    ROOT / "cases" / "_benchmarks" / "cantilever_static" / "input" / "Cantilever.stp"
)
PRIOR_FIXTURE_INVENTORY = (
    ROOT / "cases" / "_benchmarks" / "cantilever_static" / "observed_inventory.json"
)
PRIOR_METRICS = ROOT / "reports" / "G3_modal_random_metrics.json"
RESOLUTION_REPORT = ROOT / "reports" / "G3_case_rv_resolution.json"
TRANSPORT_REPORT = ROOT / "reports" / "G3_case_rv_transport.json"
METRICS_REPORT = ROOT / "reports" / "G3_case_rv_metrics.json"

ELEMENT_SIZE_MM = 2.0
MAXIMUM_MODES = 6
SCALE_FACTOR = 4.0
RESULT_PREFIX = "cantilever_case_rv"
EXPECTED_PSD_HZ = (20.0, 20000.0)
EXPECTED_PSD_LEVEL = 0.01
EXPECTED_MATERIAL_E_PA = 70.0e9
EXPECTED_MATERIAL_NU = 0.33
EXPECTED_MATERIAL_RHO = 2700.0
EXPECTED_FIXED_FACE_ID = 368
EXPECTED_ACTIVE_BODY_ID = 1
EXPECTED_ACTIVE_BODY_NAME = "Base|Cantilever"
DEFAULT_STEEL_E_PA = 200.0e9
DEFAULT_STEEL_NU = 0.3
DEFAULT_STEEL_RHO = 7850.0


def rel_error(actual: float, expected: float) -> float:
    return abs(actual - expected) / max(abs(expected), 1e-300)


def within(actual: float, expected: float, tolerance: float) -> bool:
    return (
        math.isfinite(actual)
        and math.isfinite(expected)
        and rel_error(actual, expected) <= tolerance
    )


def write_json(path: Path, data: Any) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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


def parse_json_text(raw: Any, label: str) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw:
        raise ValueError(f"missing JSON text for {label}")
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"{label} is not a JSON object")
    return parsed


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "j01"
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", tag) or not tag.isascii():
        print(f"invalid ASCII tag: {tag!r}")
        return 2
    run_dir = RUN_ROOT / tag
    if run_dir.exists():
        print(f"run dir already exists, refusing to reuse: {run_dir}")
        return 2

    bundle = load_case_file(CASE_YAML)
    inventory = load_json(INVENTORY)
    resolved = build_modal_random_setup_from_case(
        bundle.case,
        inventory,
        element_size_mm=ELEMENT_SIZE_MM,
        maximum_modes=MAXIMUM_MODES,
        outputs=(OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS),
        linearity_scale_factor=SCALE_FACTOR,
        result_prefix=RESULT_PREFIX,
    )
    geometry_sha = sha256_file(GEOMETRY)
    prior_geometry_sha = sha256_file(PRIOR_FIXTURE_GEOMETRY)
    inventory_sha = sha256_file(INVENTORY)
    prior_inventory_sha = sha256_file(PRIOR_FIXTURE_INVENTORY)
    resolution_payload = {
        "schema_version": "1.0",
        "case_id": bundle.case.case_id,
        "case_yaml": str(CASE_YAML),
        "model_path": str(bundle.model_path),
        "geometry_sha256": geometry_sha,
        "prior_fixture_geometry_sha256": prior_geometry_sha,
        "geometry_matches_prior_fixture": geometry_sha == prior_geometry_sha,
        "inventory_sha256": inventory_sha,
        "prior_fixture_inventory_sha256": prior_inventory_sha,
        "inventory_matches_prior_fixture": inventory_sha == prior_inventory_sha,
        "resolved": resolved.to_dict(),
    }
    write_json(RESOLUTION_REPORT, resolution_payload)
    print(
        "resolved:"
        f" body={resolved.setup.active_body_indices}"
        f" fixed_faces={resolved.setup.fixed_face_ids}"
        f" direction={resolved.setup.direction}"
        f" psd={[(p.frequency_hz, p.level_g2_per_hz) for p in resolved.setup.psd_points]}"
        f" material={resolved.setup.material}"
        f" prefix={resolved.setup.result_prefix}"
    )

    setup_script = render_modal_random_setup(resolved.setup)
    readback_script = render_modal_random_readback()

    try:
        result = run_workbench_mechanical_batch(
            run_dir,
            template="Random Vibration",
            geometry_file=bundle.model_path,
            mech_setup_script=setup_script,
            mech_readback_script=readback_script,
            timeout_s=900,
            setup_timeout_s=360,
            finalize_update=True,
        )
    except Exception as exc:
        error_payload = {"launch_error": repr(exc), "run_dir": str(run_dir)}
        write_json(TRANSPORT_REPORT, error_payload)
        write_json(METRICS_REPORT, {"schema_version": "1.0", "launched": False, **error_payload})
        print("RUNNER_ERROR", repr(exc))
        return 2

    write_json(TRANSPORT_REPORT, json.loads(result.to_json()))
    print(result.to_json())
    print("journal_log_tail:")
    print("\n".join(result.journal_log.splitlines()[-15:]))
    if not (
        result.returncode == 0
        and result.done
        and not result.timed_out
        and not result.failed_marker
    ):
        diagnostics: dict[str, str] = {}
        for name in ("mechanical_error.txt", "mech_status.txt", "results_partial.json"):
            path = run_dir / name
            if path.exists():
                text = path.read_text(encoding="utf-8", errors="replace")
                diagnostics[name] = text[:8000]
                print(f"--- {name} ---")
                print(text[:8000])
        write_json(
            METRICS_REPORT,
            {
                "schema_version": "1.0",
                "launched": True,
                "transport_ok": False,
                "run_dir": str(run_dir),
                "transport": json.loads(result.to_json()),
                "diagnostics": diagnostics,
            },
        )
        return 1

    checks: dict[str, bool] = {}
    metrics: dict[str, Any] = {
        "schema_version": "1.0",
        "run_dir": str(run_dir),
        "tag": tag,
        "duration_s": result.duration_s,
        "transport": json.loads(result.to_json()),
        "resolution": resolution_payload,
    }

    checks["runner_exit_zero"] = result.returncode == 0
    checks["runner_done_marker"] = result.done
    checks["runner_not_timed_out"] = not result.timed_out
    checks["runner_no_failed_marker"] = not result.failed_marker
    checks["mechanical_error_absent"] = not (run_dir / "mechanical_error.txt").exists()
    checks["geometry_matches_prior_fixture"] = geometry_sha == prior_geometry_sha
    checks["inventory_matches_prior_fixture"] = inventory_sha == prior_inventory_sha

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
        and results.get("directional_deformation_orientation") == "YAxis"
    )
    checks["psd_unit_verified"] = results.get("psd_unit") == "gravity gravity Hz^-1"
    checks["psd_frequency_readback_20_20000_hz"] = (
        "20 [Hz]" in str(results.get("psd_frequency_readback", ""))
        and "20000 [Hz]" in str(results.get("psd_frequency_readback", ""))
    )
    checks["psd_ordinates_readback_0p01"] = (
        str(results.get("psd_output_readback", "")).count("0.01 [gravity gravity Hz^-1]") == 2
        and str(results.get("psd_load_data", "")).count("0.01 [gravity gravity Hz^-1]") == 2
    )
    checks["maximum_modes_read_6"] = (
        results.get("maximum_modes_requested") == "6"
        and results.get("maximum_modes_read") == "6"
        and readback.get("modal_maximum_modes_to_find") == "6"
    )
    checks["active_body_is_cantilever"] = (
        results.get("active_body_names") == EXPECTED_ACTIVE_BODY_NAME
        and results.get("suppressed_body_indices") == "0"
        and readback.get("body_suppressed") == "0:True | 1:False"
    )
    checks["fixed_face_id_368_selected_and_defined"] = (
        results.get("fixed_face_ids") == str(EXPECTED_FIXED_FACE_ID)
        and results.get("fixed_support_state") == "FullyDefined"
        and readback.get("modal_fixed_support_state") == "FullyDefined"
        and readback.get("spectrum_psd_boundary_condition") == "Fixed Support"
    )
    checks["psd_boundary_condition_assigned"] = bool(
        results.get("psd_boundary_condition_name")
    ) and results.get("psd_boundary_condition_state") == "FullyDefined"
    checks["psd_state_fully_defined"] = results.get("psd_state") == "FullyDefined"

    # Material override actually applied by the Mechanical script.
    try:
        applied = parse_json_text(results.get("material_applied"), "material_applied")
    except ValueError:
        applied = {}
    try:
        before = parse_json_text(
            results.get("material_before_override"), "material_before_override"
        )
    except ValueError:
        before = {}
    checks["material_mode_modified_in_place"] = (
        results.get("material_mode") == "modified_single_material_in_place"
        and results.get("material_enabled") == "1"
        and results.get("material_requested_label") == "AL-LIKE-E70"
    )
    checks["material_applied_matches_case"] = (
        within(float(applied.get("youngs_modulus_Pa", float("nan"))), EXPECTED_MATERIAL_E_PA, 1e-9)
        and abs(float(applied.get("poisson_ratio", float("nan"))) - EXPECTED_MATERIAL_NU) <= 1e-9
        and within(float(applied.get("density_kg_m3", float("nan"))), EXPECTED_MATERIAL_RHO, 1e-9)
    )
    checks["material_default_before_override_is_structural_steel"] = (
        within(float(before.get("youngs_modulus_Pa", float("nan"))), DEFAULT_STEEL_E_PA, 1e-6)
        and abs(float(before.get("poisson_ratio", float("nan"))) - DEFAULT_STEEL_NU) <= 1e-9
        and within(float(before.get("density_kg_m3", float("nan"))), DEFAULT_STEEL_RHO, 1e-6)
        and str(before.get("workbench_material", "")) == str(
            applied.get("workbench_material", "<missing>")
        )
    )

    try:
        readback_materials = json.loads(str(readback.get("materials_json", "[]")))
        if not isinstance(readback_materials, list):
            readback_materials = []
    except ValueError:
        readback_materials = []
    persisted = [
        record
        for record in readback_materials
        if isinstance(record, dict)
        and within(
            float(record.get("youngs_modulus_Pa", float("nan"))),
            EXPECTED_MATERIAL_E_PA,
            1e-9,
        )
        and abs(float(record.get("poisson_ratio", float("nan"))) - EXPECTED_MATERIAL_NU) <= 1e-9
        and within(
            float(record.get("density_kg_m3", float("nan"))),
            EXPECTED_MATERIAL_RHO,
            1e-9,
        )
    ]
    checks["readback_material_persisted"] = (
        readback.get("material_count") == "1"
        and len(persisted) == 1
        and "materials_error" not in readback
    )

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
        metrics["checks"] = checks
        metrics["all_checks_passed"] = False
        write_json(METRICS_REPORT, metrics)
        print(json.dumps(checks, ensure_ascii=False, indent=2))
        return 4

    modal_actual = modal_solve_path.read_text(encoding="utf-8", errors="replace")
    rv_actual = rv_solve_path.read_text(encoding="utf-8", errors="replace")
    modal_snapshot = modal_snapshot_path.read_text(encoding="utf-8", errors="replace")
    rv_scaled_text = rv_scaled_path.read_text(encoding="utf-8", errors="replace")
    rv_baseline_text = rv_baseline_path.read_text(encoding="utf-8", errors="replace")

    checks["all_solver_logs_run_completed"] = all(
        "RUN COMPLETED" in text
        for text in (
            modal_actual,
            rv_actual,
            modal_snapshot,
            rv_scaled_text,
            rv_baseline_text,
        )
    )
    checks["no_verification_run_marker"] = not any(
        "VERIFICATION RUN ONLY" in text or "VERIFICATION RUN" in text
        for text in (
            modal_actual,
            rv_actual,
            modal_snapshot,
            rv_scaled_text,
            rv_baseline_text,
        )
    )
    checks["rv_baseline_snapshot_equals_final_actual_log"] = (
        hashlib.sha256(rv_baseline_path.read_bytes()).hexdigest()
        == hashlib.sha256(rv_solve_path.read_bytes()).hexdigest()
    )
    checks["rv_scaled_log_has_psd_table"] = (
        "PSD VALUES (DIAGONAL) FOR TABLE" in rv_scaled_text
    )
    checks["rv_baseline_log_has_psd_table"] = (
        "PSD VALUES (DIAGONAL) FOR TABLE" in rv_baseline_text
    )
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
    checks["rv_log_uses_all_modal_modes"] = (
        "USE ALL MODES FROM THE MODAL ANALYSIS" in rv_actual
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

    expected_baseline_psd = [EXPECTED_PSD_LEVEL] * len(EXPECTED_PSD_HZ)
    expected_scaled_psd = [EXPECTED_PSD_LEVEL * SCALE_FACTOR] * len(EXPECTED_PSD_HZ)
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

    base_disp = scaled_disp = base_stress = scaled_stress = float("nan")
    base_disp_unit = scaled_disp_unit = base_stress_unit = scaled_stress_unit = ""
    try:
        base_disp, base_disp_unit = parse_result("baseline", "directional_deformation")
        scaled_disp, scaled_disp_unit = parse_result("scaled", "directional_deformation")
        base_stress, base_stress_unit = parse_result("baseline", "equivalent_stress")
        scaled_stress, scaled_stress_unit = parse_result("scaled", "equivalent_stress")
    except ValueError as exc:
        print("result_parse_error:", exc)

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
        and str(readback.get("spectrum_psd_load_data", "")).count(
            "0.01 [gravity gravity Hz^-1]"
        )
        == 2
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

    # Same-fixture comparison to the earlier G3 default-material benchmark.
    prior = load_json(PRIOR_METRICS) if PRIOR_METRICS.is_file() else {}
    prior_freqs = [float(item) for item in prior.get("modal_frequencies_hz", [])]
    checks["prior_g3_metrics_available_and_passed"] = (
        bool(prior)
        and prior.get("all_checks_passed") is True
        and len(prior_freqs) == 6
    )
    prior_ratios = (
        [new / old for new, old in zip(modal_freqs, prior_freqs)]
        if len(modal_freqs) == len(prior_freqs) == 6
        else []
    )
    applied_e = float(applied.get("youngs_modulus_Pa", float("nan")))
    applied_rho = float(applied.get("density_kg_m3", float("nan")))
    before_e = float(before.get("youngs_modulus_Pa", float("nan")))
    before_rho = float(before.get("density_kg_m3", float("nan")))
    predicted_ratio = (
        math.sqrt((applied_e / applied_rho) / (before_e / before_rho))
        if all(
            math.isfinite(value) and value > 0.0
            for value in (applied_e, applied_rho, before_e, before_rho)
        )
        else float("nan")
    )
    ratio_deviations = (
        [
            abs(ratio - predicted_ratio) / predicted_ratio
            for ratio in prior_ratios
        ]
        if prior_ratios and math.isfinite(predicted_ratio) and predicted_ratio > 0.0
        else []
    )
    checks["frequency_ratios_positive_finite"] = (
        len(prior_ratios) == 6
        and all(math.isfinite(ratio) and ratio > 0.0 for ratio in prior_ratios)
    )
    checks["material_scaling_ratio_matches_sqrt_E_over_rho_within_2pct"] = bool(
        ratio_deviations and max(ratio_deviations) <= 0.02
    )
    checks["material_override_changes_frequencies_vs_prior"] = bool(
        prior_ratios and any(abs(ratio - 1.0) > 1e-4 for ratio in prior_ratios)
    )

    proc_query_ok, processes, proc_error = solver_processes_for(run_dir)
    checks["solver_process_query_ok"] = proc_query_ok
    checks["no_lane_solver_process_remains"] = proc_query_ok and not processes

    metrics.update(
        {
            "modal_frequencies_hz": list(modal_freqs),
            "rv_log_frequencies_hz": list(rv_freqs),
            "psd_unit": results.get("psd_unit"),
            "psd_values_from_solver_scaled": list(scaled_psd_values),
            "psd_values_from_solver_baseline": list(baseline_psd_values),
            "analysis_band_hz": [min(EXPECTED_PSD_HZ), max(EXPECTED_PSD_HZ)],
            "maximum_modes_requested": MAXIMUM_MODES,
            "observed_damping_ratio_in_solver_log": 0.01,
            "material": {
                "before_override": before,
                "applied": applied,
                "readback_materials": readback_materials,
            },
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
                "directional_deformation_relative_error": (
                    rel_error(deformation_ratio, target_ratio)
                    if math.isfinite(deformation_ratio)
                    else None
                ),
                "equivalent_stress_relative_error": (
                    rel_error(stress_ratio, target_ratio)
                    if math.isfinite(stress_ratio)
                    else None
                ),
            },
            "readback": {
                "directional_deformation_m": readback_disp,
                "equivalent_stress_Pa": readback_stress,
                "analysis_count": readback.get("analysis_count"),
                "spectrum_psd_load_data": readback.get("spectrum_psd_load_data"),
                "materials": readback_materials,
            },
            "prior_comparison": {
                "note": (
                    "same host/geometry/mesh; prior G3 run used the imported default "
                    "Structural Steel, this run overrides the material in place to "
                    "AL-LIKE-E70; the frequency ratio check is a material-scaling "
                    "consistency check, not independent physical validation"
                ),
                "prior_metrics_report": str(PRIOR_METRICS),
                "prior_run_dir": prior.get("run_dir"),
                "prior_frequencies_hz": prior_freqs,
                "frequency_ratio_new_over_prior": prior_ratios,
                "predicted_sqrt_E_over_rho_ratio": predicted_ratio,
                "ratio_relative_deviations_from_predicted": ratio_deviations,
                "max_ratio_relative_deviation_from_predicted": (
                    max(ratio_deviations) if ratio_deviations else None
                ),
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
                "material_before": before,
                "material_applied": applied,
                "prior_frequency_ratios": prior_ratios,
                "predicted_material_ratio": predicted_ratio,
                "all_checks_passed": all(checks.values()),
                "checks_total": len(checks),
                "metrics_report": str(METRICS_REPORT),
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return 0 if all(checks.values()) else 4


if __name__ == "__main__":
    raise SystemExit(main())
