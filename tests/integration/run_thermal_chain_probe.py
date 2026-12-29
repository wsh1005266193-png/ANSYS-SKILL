"""Run one real steady_thermal -> static_structural chain probe (shared SolverLease).

Example (from the ANSYS-SKILL repo root):

    .\\ANSYS_cae_wish\\Scripts\\python.exe tests\\integration\\run_thermal_chain_probe.py ^
        --case "G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase2_thermal_probe//chain_case//case.yaml" ^
        --inventory "G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase2_thermal_probe//chain_case//observed_inventory.json" ^
        --run-dir "G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//phase2_thermal_probe//chain_r01" ^
        --output "G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase2_thermal_probe//chain_r01_summary.json"

``--preview`` only resolves + renders scripts offline (no ANSYS launch).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

from cae_auto.ansys.thermal_static_chain import (
    render_thermal_static_chain_journal,
    render_thermal_static_chain_readback,
    render_thermal_static_chain_setup,
    run_thermal_static_chain,
)
from cae_auto.contract import load_case_file
from cae_auto.planning.thermal_chain_resolver import build_thermal_static_chain_setup_from_case


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _qty_parts(text: Any) -> tuple[float | None, str | None]:
    if not isinstance(text, str) or "[" not in text or "]" not in text:
        return None, None
    number, rest = text.split("[", 1)
    unit = rest.split("]", 1)[0].strip()
    try:
        value = float(number.strip())
    except ValueError:
        return None, unit
    return (value if math.isfinite(value) else None), unit


def _analytic_reference(setup: Any, inventory: dict[str, Any]) -> dict[str, Any]:
    """1-D beam sanity numbers for the 100x12x12 mm prismatic beam probe."""
    body = inventory["bodies"][0]
    verts = body["vertices_raw"]
    xs = [float(v[0]) for v in verts]
    ys = [float(v[1]) for v in verts]
    zs = [float(v[2]) for v in verts]
    length_m = (max(xs) - min(xs)) * 1e-3
    b_m = (max(ys) - min(ys)) * 1e-3
    h_m = (max(zs) - min(zs)) * 1e-3
    area_m2 = b_m * h_m
    inertia_m4 = b_m * (h_m ** 3) / 12.0
    mat = setup.material
    out: dict[str, Any] = {
        "length_m": length_m,
        "area_m2": area_m2,
        "inertia_m4": inertia_m4,
    }
    if setup.heat_generation_W_m3 is not None and mat is not None:
        rise = setup.heat_generation_W_m3 * length_m ** 2 / (2.0 * mat.thermal_conductivity_W_mK)
        out["tip_temperature_analytic_C"] = setup.temperature_C + rise
    if mat is not None:
        e = mat.youngs_modulus_Pa
        g = e / (2.0 * (1.0 + mat.poisson_ratio))
        p_total = 0.0
        p_forces = 0.0
        moment_at_root = 0.0
        for force in setup.forces:
            fy = float(force.vector_N[1])
            p_total += fy
            p_forces += fy
            moment_at_root += fy * length_m
        out["bending_tip_force_only_m"] = (
            abs(p_forces) * length_m ** 3 / (3.0 * e * inertia_m4)
        )
        out["transverse_shear_tip_force_m"] = (
            abs(p_forces) * length_m / ((5.0 / 6.0) * g * area_m2)
        )
        if setup.gravity is not None:
            w = mat.density_kg_m3 * area_m2 * float(setup.gravity.acceleration_vector_m_s2()[1])
            p_total += w * length_m
            moment_at_root += w * length_m ** 2 / 2.0
            out["distributed_gravity_N_per_m"] = w
            out["distributed_gravity_tip_analytic_m"] = (
                abs(w) * length_m ** 4 / (8.0 * e * inertia_m4)
            )
        out["root_bending_stress_analytic_Pa"] = abs(moment_at_root) * (h_m / 2.0) / inertia_m4
        out["expected_reaction_Y_N"] = -p_total
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True)
    parser.add_argument("--inventory", required=True)
    parser.add_argument("--run-dir", default="")
    parser.add_argument("--output", default="")
    parser.add_argument("--element-size-mm", type=float, default=2.0)
    parser.add_argument("--result-prefix", default="thermal_static_chain")
    parser.add_argument("--allow-model-default-material", action="store_true")
    parser.add_argument("--timeout-s", type=int, default=1800)
    parser.add_argument("--setup-timeout-s", type=int, default=420)
    parser.add_argument("--lease-timeout-s", type=float, default=None)
    parser.add_argument("--version", default="252")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()

    output = Path(args.output) if args.output else None
    bundle = load_case_file(args.case)
    case = bundle.case
    inventory = _read_json(Path(args.inventory))
    model_path = Path(bundle.model_path)
    actual_sha = hashlib.sha256(model_path.read_bytes()).hexdigest().lower()
    recorded_sha = str(inventory.get("model_sha256", "")).lower()
    if actual_sha != recorded_sha:
        raise SystemExit(f"inventory model_sha256 mismatch: {recorded_sha!r} != {actual_sha!r}")
    resolved = build_thermal_static_chain_setup_from_case(
        case,
        inventory,
        element_size_mm=args.element_size_mm,
        allow_model_default_material=args.allow_model_default_material,
        result_prefix=args.result_prefix,
    )
    setup_script = render_thermal_static_chain_setup(resolved.setup)
    readback_script = render_thermal_static_chain_readback(resolved.setup)
    compile(setup_script, "mech_setup.py", "exec")
    compile(readback_script, "mech_readback.py", "exec")
    if not (setup_script.isascii() and readback_script.isascii()):
        raise SystemExit("rendered scripts are not ASCII")

    summary: dict[str, Any] = {
        "case": str(Path(args.case).resolve()),
        "model": str(model_path.resolve()),
        "model_sha256": actual_sha,
        "model_sha256_matches_inventory": True,
        "material_mode": resolved.material_mode,
        "thermal_source_kind": resolved.thermal_source_kind,
        "resolved": resolved.to_dict(),
        "setup_script_chars": len(setup_script),
        "readback_script_chars": len(readback_script),
        "analytic_reference": _analytic_reference(resolved.setup, inventory),
    }
    if args.preview:
        if output:
            _write_json(output, summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if not args.run_dir:
        raise SystemExit("--run-dir is required unless --preview is used")
    run_dir = Path(args.run_dir).resolve()
    batch = run_thermal_static_chain(
        run_dir,
        geometry_file=model_path,
        config=resolved.setup,
        timeout_s=args.timeout_s,
        setup_timeout_s=args.setup_timeout_s,
        lease_timeout_s=args.lease_timeout_s,
        version=args.version,
    )
    results_path = run_dir / "results.json"
    after_path = run_dir / "results_after_update.json"
    results = _read_json(results_path) if results_path.is_file() else {}
    after = _read_json(after_path) if after_path.is_file() else {}
    summary["batch"] = {
        "returncode": batch.returncode,
        "timed_out": batch.timed_out,
        "duration_s": batch.duration_s,
        "done": batch.done,
        "failed_marker": batch.failed_marker,
        "journal_log_tail": batch.journal_log[-2000:],
        "run_dir": str(run_dir),
    }
    summary["run_dir"] = str(run_dir)
    summary["files"] = {
        "results_json": results_path.is_file(),
        "results_after_update_json": after_path.is_file(),
        "done": (run_dir / "DONE").is_file(),
        "failed": (run_dir / "FAILED").is_file(),
        "mechanical_error": (run_dir / "mechanical_error.txt").is_file(),
        "project": (run_dir / "proj" / "proj.wbpj").is_file(),
        "solve_out_thermal": (run_dir / "solve_out_thermal.txt").is_file(),
        "solve_out_structural": (run_dir / "solve_out_structural.txt").is_file(),
    }
    metrics: dict[str, Any] = {}
    if after:
        metrics = {
            "readback_status": after.get("readback_status"),
            "error": after.get("error"),
            "failed_checks": after.get("failed_checks"),
            "thermal_analysis_state": after.get("thermal_analysis_state"),
            "thermal_solution_state": after.get("thermal_solution_state"),
            "structural_analysis_state": after.get("structural_analysis_state"),
            "structural_solution_state": after.get("structural_solution_state"),
            "structural_imported_body_temperature_state": after.get(
                "structural_imported_body_temperature_state"
            ),
            "temperature_max": after.get("thermal_result_TemperatureResult_maximum"),
            "temperature_min": after.get("thermal_result_TemperatureResult_minimum"),
            "temperature_avg": after.get("thermal_result_TemperatureResult_average"),
            "total_deformation_max": after.get("structural_result_TotalDeformation_maximum"),
            "equivalent_stress_max": after.get("structural_result_EquivalentStress_maximum"),
            "reaction_total": after.get("structural_result_ForceReaction_total"),
            "reaction_x": after.get("structural_result_ForceReaction_x_axis"),
            "reaction_y": after.get("structural_result_ForceReaction_y_axis"),
            "reaction_z": after.get("structural_result_ForceReaction_z_axis"),
            "material": after.get("material"),
            "mesh": after.get("mesh"),
            "checks": after.get("checks"),
        }
        tmax_C, tunit = _qty_parts(metrics.get("temperature_max"))
        if tmax_C is not None and tunit and tunit.upper().startswith("K"):
            metrics["temperature_max_C"] = tmax_C - 273.15
        elif tmax_C is not None:
            metrics["temperature_max_C"] = tmax_C
        tmin_C, tunit = _qty_parts(metrics.get("temperature_min"))
        if tmin_C is not None and tunit and tunit.upper().startswith("K"):
            metrics["temperature_min_C"] = tmin_C - 273.15
        elif tmin_C is not None:
            metrics["temperature_min_C"] = tmin_C
        defl_m, _ = _qty_parts(metrics.get("total_deformation_max"))
        stress_Pa, _ = _qty_parts(metrics.get("equivalent_stress_max"))
        reaction_y_N, _ = _qty_parts(metrics.get("reaction_y"))
        metrics["total_deformation_max_m"] = defl_m
        metrics["equivalent_stress_max_Pa"] = stress_Pa
        metrics["reaction_y_N"] = reaction_y_N
    summary["metrics"] = metrics
    checks = {
        "batch_done": batch.done and not batch.failed_marker and batch.returncode == 0 and not batch.timed_out,
        "readback_ok": after.get("readback_status") == "OK",
        "thermal_solved": after.get("thermal_analysis_state") == "Solved"
        and after.get("thermal_solution_state") == "Solved",
        "structural_solved": after.get("structural_analysis_state") == "Solved"
        and after.get("structural_solution_state") == "Solved",
        "temperature_transfer_solved": after.get("structural_imported_body_temperature_state")
        == "Solved",
    }
    summary["verification"] = checks
    summary["verification"]["all_passed"] = all(checks.values())
    if output:
        _write_json(output, summary)
    print(json.dumps({"verification": checks, "metrics": {k: v for k, v in metrics.items() if k not in ("material", "mesh", "checks")}}, ensure_ascii=False, indent=2))
    return 0 if summary["verification"]["all_passed"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
