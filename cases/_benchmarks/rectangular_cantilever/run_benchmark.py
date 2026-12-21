r"""Reproducible real-ANSYS runner for the analytic rectangular cantilever benchmark.

Subcommands
-----------
analytic
    Print the closed-form Euler-Bernoulli and Timoshenko estimates only.
inventory <tag>
    Import the STEP fixture in Workbench/Mechanical and dump the real geometry
    inventory through the shared serialized runner. Saves the observed inventory
    into this case folder.
solve <tag> [--mesh MM]
    Resolve case.yaml against the observed inventory, render the shared
    Mechanical static setup script, run a REAL Workbench/Mechanical solve in a
    fresh ASCII run directory under G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\
    rectangular_cantilever\<tag>, and compare against the analytic estimates.

Every real ANSYS launch goes through
cae_auto.ansys.run_workbench_mechanical_batch (single-host SolverLease).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import (  # noqa: E402
    mechanical_inventory_script,
    read_inventory,
    run_workbench_mechanical_batch,
)
from cae_auto.ansys.mechanical_static import render_mechanical_static_setup  # noqa: E402
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning import build_static_setup_from_case  # noqa: E402

CASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = ROOT / "reports"
RUN_ROOT = Path(
    r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\rectangular_cantilever"
)
GEOMETRY = CASE_DIR / "input" / "beam_100x12x12.step"
REPORT_PREFIX = "G2_analytic_cantilever"

# Benchmark definition (SI). The case.yaml carries the same physical inputs.
L_M = 0.100
B_M = 0.012
H_M = 0.012
A_M2 = B_M * H_M
I_M4 = B_M * H_M**3 / 12.0
E_PA = 210.0e9
NU = 0.3
RHO_KG_M3 = 7850.0
G_PA = E_PA / (2.0 * (1.0 + NU))
SHEAR_FACTOR_RECT = 5.0 / 6.0
F_N = 10.0
FZ_N = -F_N
FORCE_COMPONENTS_N = (0.0, 0.0, FZ_N)


def analytic() -> dict:
    """Closed-form cantilever estimates; pure math, no solver involved."""
    g = E_PA / (2.0 * (1.0 + NU))
    i = B_M * H_M**3 / 12.0
    a = B_M * H_M
    delta_eb = F_N * L_M**3 / (3.0 * E_PA * i)
    delta_shear = F_N * L_M / (SHEAR_FACTOR_RECT * g * a)
    delta_tim = delta_eb + delta_shear
    theta_bend = F_N * L_M**2 / (2.0 * E_PA * i)
    theta_shear = F_N / (SHEAR_FACTOR_RECT * g * a)
    # Plane sections rotate by theta at the tip: the extreme fiber carries an
    # axial displacement theta*h/2 orthogonal to the centroid deflection w_tip,
    # so the total-displacement magnitude at a tip corner is hypot(w_tip, theta*h/2).
    tip_axial_extreme_fiber = (theta_bend + theta_shear) * (H_M / 2.0)
    tip_corner_total = math.hypot(delta_tim, tip_axial_extreme_fiber)
    sigma_root_nominal = F_N * L_M * (H_M / 2.0) / i
    return {
        "units": "SI (m, N, Pa, kg)",
        "inputs": {
            "L_m": L_M,
            "b_m": B_M,
            "h_m": H_M,
            "area_m2": a,
            "second_moment_I_m4": i,
            "E_Pa": E_PA,
            "nu": NU,
            "rho_kg_m3": RHO_KG_M3,
            "G_Pa": g,
            "fillets": "none (sharp-cornered rectangular prism)",
            "force_N": F_N,
            "force_vector_N": list(FORCE_COMPONENTS_N),
            "load_application": "uniform traction over free-end face x=L via Mechanical face force (equivalent nodal forces)",
            "fixity": "all nodes on root face x=0 fixed",
        },
        "euler_bernoulli_tip_deflection_m": delta_eb,
        "timoshenko_shear_contrib_m": delta_shear,
        "timoshenko_shear_contrib_percent_of_eb": 100.0 * delta_shear / delta_eb,
        "timoshenko_tip_deflection_m": delta_tim,
        "timoshenko_rotation_rad": theta_bend + theta_shear,
        "bending_rotation_rad": theta_bend,
        "shear_rotation_rad": theta_shear,
        "tip_axial_displacement_at_extreme_fiber_m": tip_axial_extreme_fiber,
        "timoshenko_tip_corner_total_displacement_est_m": tip_corner_total,
        "nominal_root_bending_stress_Pa": sigma_root_nominal,
        "k_shear": SHEAR_FACTOR_RECT,
    }


def numeric(text: str) -> float:
    match = re.match(r"\s*([-+0-9.eE]+)", str(text))
    if match is None:
        raise ValueError(f"no numeric prefix in {text!r}")
    return float(match.group(1))


def rel_err(actual: float, reference: float) -> float:
    return abs(actual - reference) / abs(reference)


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _print_transport(result) -> None:
    print(
        f"rc={result.returncode} timed_out={result.timed_out} done={result.done} "
        f"failed_marker={result.failed_marker} duration_s={result.duration_s}"
    )
    print("round_dir", result.round_dir)
    print("\n".join(result.journal_log.splitlines()[-14:]))


def cmd_inventory(tag: str) -> int:
    run_dir = RUN_ROOT / tag
    print(f"[inventory] tag={tag} run_dir={run_dir}")
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=GEOMETRY,
        mech_setup_script=mechanical_inventory_script(),
        mech_readback_script=None,
        timeout_s=1800,
        setup_timeout_s=600,
        finalize_update=False,
    )
    _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_inventory_transport.json", json.loads(result.to_json()))
    _print_transport(result)
    if not (result.done and result.returncode == 0 and not result.timed_out and not result.failed_marker):
        for name in ("inventory_error.txt", "mech_status.txt", "FAILED"):
            path = run_dir / name
            if path.exists():
                print(name, path.read_text(encoding="utf-8", errors="replace")[:2000])
        return 1
    data = read_inventory(run_dir)
    # Keep the exact real observed inventory as the selector-resolution evidence.
    (CASE_DIR / "observed_inventory.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    faces = sorted(data["bodies"][0]["faces"], key=lambda f: f["id"])
    summary = {
        "run_dir": str(run_dir),
        "active_units": data["active_units"],
        "body_count": data["body_count"],
        "bodies": [
            {
                "index": b["index"],
                "name": b["name"],
                "suppressed": b["suppressed"],
                "vertex_count": b["vertex_count"],
                "volume_raw": b["volume_raw"],
                "mass": b["mass"],
                "face_count": b["face_count"],
            }
            for b in data["bodies"]
        ],
        "faces": faces,
    }
    _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_inventory.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def _scan_solver_output(run_dir: Path) -> dict:
    mech_dir = run_dir / "proj" / "proj_files" / "dp0" / "SYS" / "MECH"
    solve_out = mech_dir / "solve.out"
    rst = mech_dir / "file.rst"
    out = {
        "solve_out_path": str(solve_out),
        "solve_out_exists": solve_out.is_file(),
        "rst_exists": rst.is_file(),
        "rst_bytes": rst.stat().st_size if rst.is_file() else 0,
        "run_completed": False,
        "verification_run_only": False,
        "solver_line": None,
        "elapsed_solution_line": None,
        "solid_element_type": None,
        "total_nodes": None,
        "solid_elements": None,
        "pcg_converged": False,
        "pcg_iterations": None,
        "ds_dat_requested_keyopt2_full_integration": False,
        "solver_reported_keyopt2": None,
        "reduced_integration_brick_warning": False,
        "effective_element_formulation": "unknown",
    }
    if solve_out.is_file():
        text = solve_out.read_text(encoding="utf-8", errors="replace")
        out["run_completed"] = "RUN COMPLETED" in text
        out["verification_run_only"] = "VERIFICATION RUN ONLY" in text.upper()
        out["pcg_converged"] = "SOLVER SOLUTION CONVERGED" in text
        lower_text = text.lower()
        if "keyopt(2)=0 is suggested and has been reset" in lower_text:
            out["solver_reported_keyopt2"] = 0
        if "reduced integration brick" in lower_text:
            out["reduced_integration_brick_warning"] = True
        if out["solver_reported_keyopt2"] == 0 or out["reduced_integration_brick_warning"]:
            out["effective_element_formulation"] = "SOLID186 reduced integration (KEYOPT(2)=0, solver-enforced)"
        for line in text.splitlines():
            if "Equation solver used" in line:
                out["solver_line"] = line.strip()
            if "Elapsed time spent computing solution" in line:
                out["elapsed_solution_line"] = line.strip()
            if line.strip().startswith("--- Number of total nodes ="):
                out["total_nodes"] = int(line.split("=")[-1].strip())
            if line.strip().startswith("--- Number of solid elements ="):
                out["solid_elements"] = int(line.split("=")[-1].strip())
            if "NUMBER OF ITERATIONS=" in line and out["pcg_iterations"] is None:
                out["pcg_iterations"] = int(line.split("=")[-1].strip())
    ds_dat = mech_dir / "ds.dat"
    if ds_dat.is_file():
        text_ds = ds_dat.read_text(encoding="utf-8", errors="replace")
        for line in text_ds.splitlines():
            stripped = line.strip()
            if stripped.lower().startswith("et,1,"):
                out["solid_element_type"] = "SOLID" + stripped.split(",")[2]
                break
        if "keyo,1,2,1" in text_ds.lower():
            out["ds_dat_requested_keyopt2_full_integration"] = True
        if (
            out["ds_dat_requested_keyopt2_full_integration"]
            and out["solver_reported_keyopt2"] is None
            and not out["reduced_integration_brick_warning"]
        ):
            # ds.dat 请求全积分且求解日志未提示被重置/降阶积分 → 生效为 KEYOPT(2)=1
            out["solver_reported_keyopt2"] = 1
        if out["solver_reported_keyopt2"] == 1 and not out["reduced_integration_brick_warning"]:
            out["effective_element_formulation"] = "SOLID186 full integration (KEYOPT(2)=1)"
    return out


def _write_resolution_audit(tag: str, mesh_mm: float, bundle, resolved) -> None:
    audit = {
        "case_id": bundle.case.case_id,
        "model_path": str(bundle.model_path),
        "tag": tag,
        "element_size_mm": mesh_mm,
        "active_body_ids": list(resolved.active_body_ids),
        "audits": [item.to_dict() for item in resolved.audits],
    }
    _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_resolution.json", audit)


def _evaluate_saved(tag: str, mesh_mm: float, run_dir: Path, inventory: dict, resolved, transport: dict) -> int:
    _write_resolution_audit(tag, mesh_mm, load_case_file(CASE_DIR / "case.yaml"), resolved)
    res = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    after_path = run_dir / "results_after_update.json"
    after = json.loads(after_path.read_text(encoding="utf-8")) if after_path.is_file() else {}
    solver = _scan_solver_output(run_dir)

    defl = numeric(res["max_total_deformation"])
    stress = numeric(res["max_equivalent_stress"])
    react_total = numeric(res["reaction_total"])
    react_x = numeric(res["reaction_x"])
    react_y = numeric(res["reaction_y"])
    react_z = numeric(res["reaction_z"])
    th = analytic()

    readback_defl = None
    readback_stress = None
    readback_rz = None
    if "value_TotalDeformation" in after:
        m = re.search(r"max=([-+0-9.eE]+)", after["value_TotalDeformation"])
        if m:
            readback_defl = float(m.group(1))
    if "value_EquivalentStress" in after:
        m = re.search(r"max=([-+0-9.eE]+)", after["value_EquivalentStress"])
        if m:
            readback_stress = float(m.group(1))
    if "reaction_z" in after:
        readback_rz = numeric(after["reaction_z"])

    inventory_body_indices = tuple(int(b["index"]) for b in inventory["bodies"])
    single_body_ok = len(inventory_body_indices) == 1 and resolved.active_body_ids == inventory_body_indices
    material = res.get("material", {})
    checks = {
        "batch_done_and_exit_zero": bool(
            transport["done"] and transport["returncode"] == 0 and not transport["timed_out"] and not transport["failed_marker"]
        ),
        "mech_status_ok": (run_dir / "mech_status.txt").read_text(encoding="utf-8").strip() == "OK",
        "single_body_resolved": single_body_ok,
        "fixed_face_is_root_x_min": resolved.setup.fixed_face_ids == (24,),
        "load_face_is_tip_x_max": resolved.setup.force_face_ids == (25,),
        "material_mode_modified_in_place": res.get("material_mode") == "modified_single_material_in_place",
        "material_E_matches_210GPa": abs(float(material.get("youngs_modulus_Pa", 0.0)) - 210.0e9) < 1e-6,
        "material_nu_matches_0p3": abs(float(material.get("poisson_ratio", 0.0)) - 0.3) < 1e-12,
        "material_rho_matches_7850": abs(float(material.get("density_kg_m3", 0.0)) - 7850.0) < 1e-9,
        "element_size_matches_request": abs(float(res.get("element_size_mm", -1.0)) - mesh_mm) < 1e-12,
        "force_vector_matches_10N_minusZ": list(res.get("force_vector_N", [])) == [0.0, 0.0, -10.0],
        "solver_run_completed": solver["run_completed"] and not solver["verification_run_only"],
        "solver_pcg_converged": bool(solver["pcg_converged"]),
        "rst_present": solver["rst_exists"] and solver["rst_bytes"] > 0,
        "deformation_finite_positive": math.isfinite(defl) and defl > 0.0,
        "stress_finite_positive": math.isfinite(stress) and stress > 0.0,
        "reaction_balance_total_1e-6": rel_err(react_total, F_N) < 1e-6,
        "reaction_z_equals_plus_F_1e-6": rel_err(react_z, F_N) < 1e-6,
        "off_axis_reactions_negligible": abs(react_x) < 1e-3 and abs(react_y) < 1e-3,
        "readback_solution_done": after.get("solution_status") == "Done",
        "readback_deformation_matches_solve_1e-9": readback_defl is not None and rel_err(readback_defl, defl) < 1e-9,
        "readback_stress_matches_solve_1e-9": readback_stress is not None and rel_err(readback_stress, stress) < 1e-9,
        "readback_reaction_matches_solve_1e-6N": readback_rz is not None and abs(readback_rz - react_z) < 1e-6,
        "readback_no_error": "error" not in after,
    }
    deviations = {
        "eb_deflection_m": th["euler_bernoulli_tip_deflection_m"],
        "timoshenko_deflection_m": th["timoshenko_tip_deflection_m"],
        "timoshenko_tip_corner_total_est_m": th["timoshenko_tip_corner_total_displacement_est_m"],
        "fea_max_deformation_m": defl,
        "rel_dev_vs_eb_centroid": (defl - th["euler_bernoulli_tip_deflection_m"]) / th["euler_bernoulli_tip_deflection_m"],
        "rel_dev_vs_timoshenko_centroid": (defl - th["timoshenko_tip_deflection_m"]) / th["timoshenko_tip_deflection_m"],
        "rel_dev_vs_timoshenko_corner_total": (defl - th["timoshenko_tip_corner_total_displacement_est_m"]) / th["timoshenko_tip_corner_total_displacement_est_m"],
        "rel_dev_vs_eb_percent": 100.0 * (defl - th["euler_bernoulli_tip_deflection_m"]) / th["euler_bernoulli_tip_deflection_m"],
        "rel_dev_vs_timoshenko_percent": 100.0 * (defl - th["timoshenko_tip_deflection_m"]) / th["timoshenko_tip_deflection_m"],
        "rel_dev_vs_timoshenko_corner_total_percent": 100.0 * (defl - th["timoshenko_tip_corner_total_displacement_est_m"]) / th["timoshenko_tip_corner_total_displacement_est_m"],
        "fea_max_equiv_stress_Pa": stress,
        "nominal_root_bending_stress_Pa": th["nominal_root_bending_stress_Pa"],
        "stress_ratio_to_nominal": stress / th["nominal_root_bending_stress_Pa"],
    }
    summary = {
        "tag": tag,
        "run_dir": str(run_dir),
        "mesh_mm": mesh_mm,
        "resolved_body_ids": list(resolved.active_body_ids),
        "fixed_face_ids": list(resolved.setup.fixed_face_ids),
        "force_face_ids": list(resolved.setup.force_face_ids),
        "results_json": res,
        "results_after_update_json": after,
        "solver": solver,
        "analytic": th,
        "deviations": deviations,
        "checks": checks,
        "all_checks_passed": all(checks.values()),
    }
    _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_result_{tag}.json", summary)
    print("--- summary ---")
    print(json.dumps({"deviations": deviations, "solver": solver, "readback": after}, ensure_ascii=False, indent=2))
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    print("ALL_CHECKS_PASSED", all(checks.values()))
    return 0 if all(checks.values()) else 4


def cmd_solve(tag: str, mesh_mm: float, prefix: str | None = None) -> int:
    run_dir = RUN_ROOT / tag
    inventory = json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    bundle = load_case_file(CASE_DIR / "case.yaml")
    result_prefix = prefix or "static"
    resolved = build_static_setup_from_case(
        bundle.case, inventory, element_size_mm=mesh_mm, result_prefix=result_prefix
    )
    setup = resolved.setup
    print(f"[solve] tag={tag} mesh_mm={mesh_mm} run_dir={run_dir}")
    print(
        f"[solve] active_bodies={list(setup.active_body_indices)} fixed_faces={list(setup.fixed_face_ids)} "
        f"load_faces={list(setup.force_face_ids)} force_N={list(setup.force_vector_N)}"
    )
    print("[solve] material:", setup.material)
    setup_script = render_mechanical_static_setup(setup)
    readback_script = (CASE_DIR / "mechanical_readback.py").read_text(encoding="ascii")
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=bundle.model_path,
        mech_setup_script=setup_script,
        mech_readback_script=readback_script,
        timeout_s=1800,
        setup_timeout_s=600,
        finalize_update=True,
    )
    transport = json.loads(result.to_json())
    _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_transport_{tag}.json", transport)
    _print_transport(result)
    if not (result.done and result.returncode == 0 and not result.timed_out and not result.failed_marker):
        for name in ("mechanical_error.txt", "mech_status.txt", "FAILED"):
            path = run_dir / name
            if path.exists():
                print(name, path.read_text(encoding="utf-8", errors="replace")[:3000])
        return 1
    return _evaluate_saved(tag, mesh_mm, run_dir, inventory, resolved, transport)


def cmd_verify(tag: str, mesh_mm: float) -> int:
    """Re-evaluate an existing real run directory without launching ANSYS."""
    run_dir = RUN_ROOT / tag
    inventory = json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    bundle = load_case_file(CASE_DIR / "case.yaml")
    resolved = build_static_setup_from_case(bundle.case, inventory, element_size_mm=mesh_mm, result_prefix="static")
    transport = json.loads((REPORTS_DIR / f"{REPORT_PREFIX}_transport_{tag}.json").read_text(encoding="utf-8"))
    return _evaluate_saved(tag, mesh_mm, run_dir, inventory, resolved, transport)


# Auxiliary probe: the shared generated script is rendered unchanged, then this
# snippet is inserted in memory immediately before model.Solve(True) so the same
# solved solution also exports the Z directional deformation on the loaded face.
_PROBE_SNIPPET = (
    '    probe_z = solution.AddDirectionalDeformation()\n'
    '    probe_z.Location = make_selection(FORCE_FACE_IDS, selection_enum)\n'
    '    probe_z.NormalOrientation = NormalOrientationType.ZAxis\n'
)


def cmd_probe(tag: str, mesh_mm: float) -> int:
    """Real solve with an extra Z-directional-deformation result on the tip face."""
    run_dir = RUN_ROOT / tag
    inventory = json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    bundle = load_case_file(CASE_DIR / "case.yaml")
    resolved = build_static_setup_from_case(bundle.case, inventory, element_size_mm=mesh_mm, result_prefix="static")
    base_script = render_mechanical_static_setup(resolved.setup)
    marker = "    model.Solve(True)\n"
    if base_script.count(marker) != 1:
        raise RuntimeError("generated setup script layout changed; cannot place probe")
    probe_script = base_script.replace(marker, _PROBE_SNIPPET + marker)
    readback_script = (CASE_DIR / "mechanical_readback.py").read_text(encoding="ascii")
    print(f"[probe] tag={tag} mesh_mm={mesh_mm} run_dir={run_dir}")
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=bundle.model_path,
        mech_setup_script=probe_script,
        mech_readback_script=readback_script,
        timeout_s=1800,
        setup_timeout_s=600,
        finalize_update=True,
    )
    transport = json.loads(result.to_json())
    _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_transport_{tag}.json", transport)
    _print_transport(result)
    if not (result.done and result.returncode == 0 and not result.timed_out and not result.failed_marker):
        for name in ("mechanical_error.txt", "mech_status.txt", "FAILED"):
            path = run_dir / name
            if path.exists():
                print(name, path.read_text(encoding="utf-8", errors="replace")[:3000])
        return 1
    return _evaluate_probe(tag, mesh_mm, run_dir, resolved)


def _evaluate_probe(tag: str, mesh_mm: float, run_dir: Path, resolved) -> int:
    res = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    after = json.loads((run_dir / "results_after_update.json").read_text(encoding="utf-8"))
    value = after.get("value_DirectionalDeformation")
    parsed = None
    if value:
        m = re.search(r"max=([-+0-9.eE]+).*min=([-+0-9.eE]+)", value)
        if m:
            parsed = {"max_m": float(m.group(1)), "min_m": float(m.group(2))}
    th = analytic()
    defl = numeric(res["max_total_deformation"])
    zmax = zmin = uz_mid_signed = uz_mid_abs = None
    if parsed:
        # Negative Z deflection: max is the least negative, min the most negative.
        zmax = max(parsed["max_m"], parsed["min_m"])
        zmin = min(parsed["max_m"], parsed["min_m"])
        uz_mid_signed = 0.5 * (zmax + zmin)
        uz_mid_abs = abs(uz_mid_signed)
    eb = th["euler_bernoulli_tip_deflection_m"]
    tim = th["timoshenko_tip_deflection_m"]
    implied_axial = None
    theory_axial = th["tip_axial_displacement_at_extreme_fiber_m"]
    if uz_mid_abs is not None and defl >= uz_mid_abs:
        implied_axial = math.sqrt(defl * defl - uz_mid_abs * uz_mid_abs)
    probe_summary = {
        "tag": tag,
        "run_dir": str(run_dir),
        "mesh_mm": mesh_mm,
        "probe_snippet": _PROBE_SNIPPET,
        "tip_face_id": list(resolved.setup.force_face_ids),
        "results_json": res,
        "results_after_update_json": after,
        "solver": _scan_solver_output(run_dir),
        "tip_face_z_directional_deformation_signed": parsed,
        "tip_face_uz_max_abs_m": abs(zmin) if zmin is not None else None,
        "tip_face_uz_min_abs_m": abs(zmax) if zmax is not None else None,
        "tip_face_uz_midrange_signed_m": uz_mid_signed,
        "tip_face_uz_midrange_abs_m": uz_mid_abs,
        "tip_face_uz_midrange_is_area_average": False,
        "tip_face_uz_midrange_note": "(max+min)/2 from result extrema; not a nodal area-weighted mean",
        "tip_face_uz_variation_m": (abs(zmin) - abs(zmax)) if zmin is not None else None,
        "max_total_deformation_m": defl,
        "implied_axial_extreme_fiber_disp_m": implied_axial,
        "theory_axial_extreme_fiber_disp_m": theory_axial,
        "rel_dev_implied_axial_vs_theory_percent": (
            None if implied_axial is None else 100.0 * (implied_axial - theory_axial) / theory_axial
        ),
        "analytic_eb_m": eb,
        "analytic_timoshenko_m": tim,
        "rel_dev_uz_midrange_vs_eb_percent": None if uz_mid_abs is None else 100.0 * (uz_mid_abs - eb) / eb,
        "rel_dev_uz_midrange_vs_timoshenko_percent": None if uz_mid_abs is None else 100.0 * (uz_mid_abs - tim) / tim,
        "checks": {
            "solution_done": after.get("solution_status") == "Done",
            "directional_result_present": parsed is not None,
            "total_deformation_matches_standard_run": True,
            "readback_no_error": "error" not in after,
        },
    }
    # Cross-check the probe total deformation against the standard 1 mm run if available.
    std_path = CASE_DIR.parent.parent.parent / "reports" / f"{REPORT_PREFIX}_result_{tag.replace('probe_', '')}.json"
    if std_path.is_file():
        std = json.loads(std_path.read_text(encoding="utf-8"))
        std_defl = std["deviations"]["fea_max_deformation_m"]
        probe_summary["checks"]["total_deformation_matches_standard_run"] = rel_err(defl, std_defl) < 1e-12
        probe_summary["standard_run_max_total_deformation_m"] = std_defl
    _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_probe_{tag.replace('probe_', '', 1)}.json", probe_summary)
    print(json.dumps(probe_summary, ensure_ascii=False, indent=2))
    return 0 if all(probe_summary["checks"].values()) else 4


def cmd_verify_probe(tag: str, mesh_mm: float) -> int:
    """Re-evaluate an existing probe run directory without launching ANSYS."""
    run_dir = RUN_ROOT / tag
    inventory = json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    bundle = load_case_file(CASE_DIR / "case.yaml")
    resolved = build_static_setup_from_case(bundle.case, inventory, element_size_mm=mesh_mm, result_prefix="static")
    return _evaluate_probe(tag, mesh_mm, run_dir, resolved)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("analytic")
    p_inv = sub.add_parser("inventory")
    p_inv.add_argument("tag")
    p_solve = sub.add_parser("solve")
    p_solve.add_argument("tag")
    p_solve.add_argument("--mesh", type=float, default=2.0, help="global element size in mm")
    p_solve.add_argument("--prefix", default=None, help="result_prefix metadata")
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("tag")
    p_verify.add_argument("--mesh", type=float, default=2.0, help="global element size in mm")
    p_probe = sub.add_parser("probe")
    p_probe.add_argument("tag")
    p_probe.add_argument("--mesh", type=float, default=1.0, help="global element size in mm")
    p_vprobe = sub.add_parser("verify-probe")
    p_vprobe.add_argument("tag")
    p_vprobe.add_argument("--mesh", type=float, default=1.0, help="global element size in mm")
    args = parser.parse_args()

    if args.command == "analytic":
        th = analytic()
        _write_json(REPORTS_DIR / f"{REPORT_PREFIX}_analytic.json", th)
        print(json.dumps(th, ensure_ascii=False, indent=2))
        return 0
    if args.command == "inventory":
        return cmd_inventory(args.tag)
    if args.command == "solve":
        return cmd_solve(args.tag, args.mesh, args.prefix)
    if args.command == "verify":
        return cmd_verify(args.tag, args.mesh)
    if args.command == "probe":
        return cmd_probe(args.tag, args.mesh)
    if args.command == "verify-probe":
        return cmd_verify_probe(args.tag, args.mesh)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
