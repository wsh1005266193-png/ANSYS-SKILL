"""Real static -> stress-life fatigue probe/verifier for the controlled cantilever.

Fresh run (shared Workbench batch + SolverLease, no direct RunWB2):

    ANSYS_cae_wish\\Scripts\\python.exe tests\\integration\\run_fatigue_probe.py --run-id case01

Offline re-verification of an existing run directory (no ANSYS launch):

    ANSYS_cae_wish\\Scripts\\python.exe tests\\integration\\run_fatigue_probe.py --verify-only <run_dir>

The controlled case lives under ``G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase3_fatigue_probe`` and run
artifacts under ``G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//phase3_fatigue_probe``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.ansys.fatigue_static import (  # noqa: E402
    StaticFatigueSetup,
    loading_type_readback_label,
    render_mechanical_static_fatigue_readback,
    render_mechanical_static_fatigue_setup,
    stress_component_readback_label,
)
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning.fatigue_resolver import (  # noqa: E402
    build_fatigue_static_setup_from_case,
)

CASE_DIR = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase3_fatigue_probe")
RUN_ROOT = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/phase3_fatigue_probe")
DEFAULT_CASE = CASE_DIR / "case.yaml"
DEFAULT_INVENTORY = CASE_DIR / "observed_inventory.json"
DEFAULT_OUTPUT = CASE_DIR / "phase3_fatigue_probe_verification.json"
DEFAULT_PLAN = CASE_DIR / "phase3_fatigue_probe_plan.json"
NUMBER_RE = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)")


def parse_number(text: Any) -> float:
    match = NUMBER_RE.match(str(text))
    if match is None:
        raise ValueError(f"cannot parse numeric prefix from {text!r}")
    value = float(match.group(1))
    if not math.isfinite(value):
        raise ValueError(f"non-finite numeric value {text!r}")
    return value


def approx(a: float, b: float, rel: float = 1e-6, abs_tol: float = 1e-9) -> bool:
    return abs(a - b) <= max(abs_tol, rel * max(abs(a), abs(b)))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _rel(path: Path, base: Path) -> str:
    try:
        return str(path.resolve().relative_to(base.resolve()))
    except ValueError:
        return str(path.resolve())


def verify_run(
    case_path: Path,
    inventory_path: Path,
    run_dir: Path,
    setup: StaticFatigueSetup,
    *,
    transport: dict[str, Any] | None = None,
    element_size_mm: float,
) -> dict[str, Any]:
    fatigue = setup.fatigue
    expected_points = sorted(
        [(float(p.cycles), float(p.stress_amplitude_Pa)) for p in fatigue.sn_curve]
    )
    checks: dict[str, bool] = {}
    errors: list[str] = []

    results_path = run_dir / "results.json"
    readback_path = run_dir / "results_after_update.json"
    raw: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    if results_path.is_file():
        try:
            raw = load_json(results_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"results.json unreadable: {exc!r}")
    else:
        errors.append("results.json missing")
    if readback_path.is_file():
        try:
            after = load_json(readback_path)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"results_after_update.json unreadable: {exc!r}")
    else:
        errors.append("results_after_update.json missing")

    checks["done_marker"] = (run_dir / "DONE").is_file()
    checks["failed_marker_absent"] = not (run_dir / "FAILED").is_file()
    checks["journal_log_present"] = (run_dir / "journal_log.txt").is_file()
    checks["mech_setup_present"] = (run_dir / "mech_setup.py").is_file()
    checks["mech_readback_present"] = (run_dir / "mech_readback.py").is_file()
    checks["proj_wbpj_present"] = (run_dir / "proj" / "proj.wbpj").is_file()
    if transport is not None:
        checks["transport_returncode_zero"] = transport.get("returncode") == 0
        checks["transport_not_timed_out"] = transport.get("timed_out") is False
        checks["transport_done"] = transport.get("done") is True
        checks["transport_failed_marker_absent"] = transport.get("failed_marker") is False

    metrics: dict[str, Any] = {}
    if raw is not None:
        checks["setup_schema"] = raw.get("schema_version") == "1.0"
        checks["generator"] = raw.get("generator") == "mechanical_static_fatigue"
        checks["mesh_element_size_mm"] = approx(
            float(raw.get("mesh_element_size_mm", float("nan"))), float(element_size_mm)
        )
        checks["mesh_use_adaptive_sizing_false"] = raw.get("mesh_use_adaptive_sizing_readback") == "False"
        checks["fatigue_tool_created"] = raw.get("fatigue_tool_created") is True
        checks["fatigue_tool_state_solved"] = raw.get("fatigue_tool_state_after_solve") == "Solved"
        checks["fatigue_analysis_state_solved"] = raw.get("fatigue_analysis_state_after_solve") == "Solved"
        checks["fatigue_solution_state_solved"] = raw.get("fatigue_solution_state_after_solve") == "Solved"
        checks["fatigue_analysis_type_stress_life"] = raw.get("fatigue_analysis_type_readback") == "StressLife"
        checks["fatigue_loading_type_readback"] = raw.get("fatigue_loading_type_readback") == (
            loading_type_readback_label(fatigue.loading_type)
        )
        checks["fatigue_stress_component_readback"] = raw.get(
            "fatigue_stress_component_readback"
        ) == stress_component_readback_label(fatigue.stress_component)
        checks["fatigue_scale_factor_readback"] = approx(
            parse_number(raw.get("fatigue_scale_factor_readback")), fatigue.scale_factor
        )
        checks["fatigue_fatigue_strength_factor_one"] = approx(
            parse_number(raw.get("fatigue_fatigue_strength_factor_readback")), 1.0
        )
        checks["fatigue_results_input_stress"] = raw.get("fatigue_results_input") == "Stress"
        checks["sn_curve_row_count"] = raw.get("sn_curve_row_count") == len(expected_points)
        raw_points = raw.get("sn_curve_points_readback", [])
        actual_points = sorted(
            [(float(p["cycles"]), float(p["stress_amplitude_Pa"])) for p in raw_points]
        )
        checks["sn_curve_points_match"] = len(actual_points) == len(expected_points) and all(
            approx(got[0], exp[0]) and approx(got[1], exp[1])
            for got, exp in zip(actual_points, expected_points)
        )
        checks["sn_curve_mean_stress_zero"] = all(
            approx(float(v), 0.0) for v in raw.get("sn_curve_mean_stress_values", [0.0])
        )
        if fatigue.infinite_life_cycles is not None:
            checks["infinite_life_readback"] = approx(
                parse_number(raw.get("fatigue_infinite_life_readback")),
                float(fatigue.infinite_life_cycles),
            )
        if fatigue.loading_type == "ratio":
            checks["loading_ratio_readback"] = approx(
                parse_number(raw.get("fatigue_loading_ratio_readback")),
                float(fatigue.loading_ratio),
            )
        numeric_fields = (
            "max_total_deformation",
            "max_equivalent_stress",
            "fatigue_life_maximum_cycles",
            "fatigue_life_minimum_cycles",
            "fatigue_damage_maximum",
            "fatigue_damage_minimum",
            "fatigue_safety_factor_maximum",
            "fatigue_safety_factor_minimum",
        )
        for key in numeric_fields:
            try:
                value = parse_number(raw.get(key))
                metrics[key] = value
                checks[f"{key}_finite"] = math.isfinite(value)
            except Exception as exc:  # noqa: BLE001
                checks[f"{key}_finite"] = False
                errors.append(f"{key}: {exc!r}")
        if all(k in metrics for k in numeric_fields):
            checks["deformation_positive"] = metrics["max_total_deformation"] > 0
            checks["stress_positive"] = metrics["max_equivalent_stress"] > 0
            checks["life_positive"] = (
                metrics["fatigue_life_maximum_cycles"] > 0
                and metrics["fatigue_life_minimum_cycles"] > 0
            )
            checks["life_ordered"] = (
                metrics["fatigue_life_maximum_cycles"] >= metrics["fatigue_life_minimum_cycles"]
            )
            checks["damage_nonnegative"] = (
                metrics["fatigue_damage_maximum"] >= 0
                and metrics["fatigue_damage_minimum"] >= 0
            )
            checks["safety_factor_positive"] = (
                metrics["fatigue_safety_factor_maximum"] > 0
                and metrics["fatigue_safety_factor_minimum"] > 0
            )
            min_cycles = expected_points[0][0]
            max_cycles = expected_points[-1][0]
            checks["life_within_finite_sn_range"] = (
                min_cycles * 0.999999 <= metrics["fatigue_life_minimum_cycles"] <= max_cycles * 1.000001
                and min_cycles * 0.999999 <= metrics["fatigue_life_maximum_cycles"] <= max_cycles * 1.000001
            )
            checks["damage_ordered"] = (
                metrics["fatigue_damage_maximum"] >= metrics["fatigue_damage_minimum"]
            )
            checks["safety_factor_ordered"] = (
                metrics["fatigue_safety_factor_maximum"] >= metrics["fatigue_safety_factor_minimum"]
            )
        metrics["fatigue_solve_wall_seconds"] = raw.get("fatigue_solve_wall_seconds")
        metrics["fatigue_loading_type_readback"] = raw.get("fatigue_loading_type_readback")
        metrics["fatigue_stress_component_readback"] = raw.get("fatigue_stress_component_readback")
        metrics["fatigue_scale_factor_readback"] = raw.get("fatigue_scale_factor_readback")
        metrics["fatigue_life_maximum_readback"] = raw.get("fatigue_life_maximum_readback")
        metrics["fatigue_life_minimum_readback"] = raw.get("fatigue_life_minimum_readback")
        metrics["fatigue_damage_maximum_readback"] = raw.get("fatigue_damage_maximum_readback")
        metrics["fatigue_safety_factor_minimum_readback"] = raw.get("fatigue_safety_factor_minimum_readback")
        metrics["sn_curve_row_count"] = raw.get("sn_curve_row_count")
        metrics["fatigue_tool_state_after_solve"] = raw.get("fatigue_tool_state_after_solve")

    if after is not None:
        checks["readback_status_ok"] = after.get("readback_status") == "OK"
        checks["readback_no_error"] = not after.get("error") and not after.get("analysis_error")
        checks["readback_analysis_state_solved"] = after.get("analysis_state") == "Solved"
        checks["readback_solution_status_done"] = after.get("solution_status") == "Done"
        checks["readback_solution_state_solved"] = after.get("solution_state") == "Solved"
        readback_checks = after.get("checks", {})
        checks["readback_all_checks_true"] = bool(readback_checks) and all(readback_checks.values())
        for failed_key in sorted(k for k, v in readback_checks.items() if not v):
            errors.append(f"readback check failed: {failed_key}")
        rows_by_kind: dict[str, list[dict[str, Any]]] = {}
        for row in after.get("results", []):
            rows_by_kind.setdefault(row.get("kind", ""), []).append(row)
        for kind in ("TotalDeformation", "EquivalentStress", "FatigueLife", "FatigueDamage", "FatigueSafetyFactor"):
            row = (rows_by_kind.get(kind) or [None])[0]
            checks[f"readback_{kind}_present"] = row is not None
            checks[f"readback_{kind}_solved"] = bool(row is not None and row.get("state") == "Solved")
        fatigue_tool = after.get("fatigue_tool") or {}
        checks["readback_fatigue_tool_solved"] = fatigue_tool.get("state") == "Solved"
        checks["readback_fatigue_tool_loading_type"] = (
            fatigue_tool.get("properties", {}).get("LoadingType")
            == loading_type_readback_label(fatigue.loading_type)
        )
        checks["readback_fatigue_tool_stress_component"] = (
            fatigue_tool.get("properties", {}).get("StressComponent")
            == stress_component_readback_label(fatigue.stress_component)
        )
        sn = after.get("sn_curve_readback") or {}
        checks["readback_sn_curve_row_count"] = sn.get("row_count") == len(expected_points)
        readback_points = sorted(
            [
                (float(p["cycles"]), float(p["stress_amplitude_Pa"]))
                for p in sn.get("points", [])
                if "cycles" in p and "stress_amplitude_Pa" in p
            ]
        )
        checks["readback_sn_curve_points_match"] = len(readback_points) == len(expected_points) and all(
            approx(got[0], exp[0]) and approx(got[1], exp[1])
            for got, exp in zip(readback_points, expected_points)
        )

    errors.extend(sorted(k for k, v in checks.items() if not v and not k.startswith("readback_check")))
    passed = bool(checks) and all(checks.values()) and not errors
    return {
        "schema_version": "1.0",
        "probe": "phase3_fatigue_static_probe",
        "status": "passed" if passed else "failed",
        "run_dir": str(run_dir),
        "case_path": str(case_path),
        "inventory_path": str(inventory_path),
        "element_size_mm": element_size_mm,
        "transport": transport,
        "checks": checks,
        "errors": errors,
        "metrics": metrics,
        "results_file": str(results_path),
        "readback_file": str(readback_path) if readback_path.is_file() else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=Path, default=DEFAULT_CASE)
    parser.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
    parser.add_argument("--run-id", default="case01")
    parser.add_argument("--run-root", type=Path, default=RUN_ROOT)
    parser.add_argument("--element-size-mm", type=float, default=2.0)
    parser.add_argument("--timeout-s", type=int, default=600)
    parser.add_argument("--setup-timeout-s", type=int, default=300)
    parser.add_argument("--verify-only", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--plan-output", type=Path, default=DEFAULT_PLAN)
    args = parser.parse_args(argv)

    case_path = args.case.resolve()
    inventory_path = args.inventory.resolve()
    bundle = load_case_file(case_path)
    case = bundle.case
    inventory = load_json(inventory_path)
    model_file = (case_path.parent / case.model.file).resolve()
    if not model_file.is_file():
        raise SystemExit(f"model file missing: {model_file}")
    model_sha = sha256_file(model_file)
    inventory_sha = inventory.get("model_sha256")
    if inventory_sha != model_sha:
        raise SystemExit(
            f"inventory model_sha256 mismatch: inventory={inventory_sha!r} model={model_sha!r}"
        )
    if case.fatigue is None:
        raise SystemExit("case has no top-level fatigue section")
    resolved = build_fatigue_static_setup_from_case(
        case, inventory, element_size_mm=args.element_size_mm, result_prefix="static_fatigue"
    )
    setup = resolved.setup
    if args.plan_output is not None:
        plan = {
            "schema_version": "1.0",
            "case_path": str(case_path),
            "inventory_path": str(inventory_path),
            "model_sha256": model_sha,
            "case_sha256": sha256_file(case_path),
            "inventory_sha256": sha256_file(inventory_path),
            "resolved": resolved.to_dict(),
        }
        write_json(args.plan_output, plan)

    transport_dict: dict[str, Any] | None = None
    if args.verify_only is not None:
        run_dir = args.verify_only.resolve()
        if not run_dir.is_dir():
            raise SystemExit(f"verify-only run dir missing: {run_dir}")
    else:
        run_dir = (args.run_root / args.run_id).resolve()
        if run_dir.exists():
            raise SystemExit(f"run directory already exists (fresh ASCII run dir required): {run_dir}")
        setup_script = render_mechanical_static_fatigue_setup(setup)
        readback_script = render_mechanical_static_fatigue_readback(setup)
        if not setup_script.isascii() or not readback_script.isascii():
            raise SystemExit("generated Mechanical scripts must be ASCII")
        compile(setup_script, "<fatigue_static_setup>", "exec")
        compile(readback_script, "<fatigue_static_fatigue_readback>", "exec")
        (CASE_DIR / "generated_setup_preview.py").write_text(setup_script, encoding="ascii")
        (CASE_DIR / "generated_readback_preview.py").write_text(readback_script, encoding="ascii")
        result = run_workbench_mechanical_batch(
            run_dir,
            template="Static Structural",
            geometry_file=model_file,
            mech_setup_script=setup_script,
            mech_readback_script=readback_script,
            timeout_s=args.timeout_s,
            setup_timeout_s=args.setup_timeout_s,
        )
        transport_dict = json.loads(result.to_json())
        (CASE_DIR / f"{args.run_id}_transport.json").write_text(
            result.to_json() + "\n", encoding="utf-8"
        )
        print(
            "transport rc=%r timed_out=%r done=%r failed_marker=%r duration_s=%r"
            % (result.returncode, result.timed_out, result.done, result.failed_marker, result.duration_s)
        )
        print("\n".join(result.journal_log.splitlines()[-14:]))

    verification = verify_run(
        case_path,
        inventory_path,
        run_dir,
        setup,
        transport=transport_dict,
        element_size_mm=args.element_size_mm,
    )
    verification["model_sha256"] = model_sha
    verification["case_sha256"] = sha256_file(case_path)
    verification["inventory_sha256"] = sha256_file(inventory_path)
    verification["run_files"] = sorted(p.name for p in run_dir.iterdir()) if run_dir.is_dir() else []
    write_json(args.output, verification)
    print("status:", verification["status"])
    print("checks:", len(verification["checks"]), "failed:", [k for k, v in verification["checks"].items() if not v])
    print("errors:", verification["errors"])
    print("metrics:", json.dumps(verification["metrics"], ensure_ascii=False, indent=2, sort_keys=True))
    if verification["status"] != "passed":
        for name in ("mechanical_error.txt", "mechanical_readback_error.txt"):
            path = run_dir / name
            if path.is_file():
                print(f"--- {name} ---")
                print(path.read_text(encoding="utf-8", errors="replace"))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
