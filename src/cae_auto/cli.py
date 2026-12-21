"""Minimal command line entrypoint for the verified unified pipeline."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .pipeline import (
    DEFAULT_RUN_ROOT,
    UnsupportedPipelineCase,
    preview_case,
    run_case,
    run_inventory_for_case,
)


def _study_inventory_path(study_dir: str | Path) -> Path:
    return Path(study_dir) / "02_inventory" / "observed_inventory.json"


def _implicit_study_inventory(case_yaml: str | Path) -> Path | None:
    case_path = Path(case_yaml).expanduser().resolve()
    if case_path.parent.name != "03_case":
        return None
    study_dir = case_path.parent.parent
    if not (study_dir / "study.json").is_file():
        return None
    inventory_path = _study_inventory_path(study_dir)
    if not inventory_path.is_file():
        return None
    return inventory_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cae-auto")
    sub = parser.add_subparsers(dest="command", required=True)
    p_inv = sub.add_parser("inventory", help="real Workbench geometry inventory for a case")
    p_inv.add_argument("case_yaml")
    p_inv.add_argument("--run-id", required=True)
    p_inv.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_inv.add_argument("--output", default=None)

    p_plan = sub.add_parser("plan", help="offline intake preview (no solver launch)")
    p_plan.add_argument("case_yaml")
    p_plan.add_argument("--inventory", default=None)
    p_plan.add_argument("--study", default=None)
    p_plan.add_argument("--element-size-mm", type=float, default=2.0)
    p_plan.add_argument(
        "--allow-unverified-inventory",
        action="store_true",
        help="accept an inventory without model_sha256 (recorded as unverified)",
    )

    p_run = sub.add_parser("run-case", help="dispatch one supported case and write RunManifest")
    p_run.add_argument("case_yaml")
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--inventory", default=None)
    p_run.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_run.add_argument("--element-size-mm", type=float, default=2.0)
    p_run.add_argument("--allow-model-default-material", action="store_true")
    p_run.add_argument(
        "--allow-unverified-inventory",
        action="store_true",
        help="accept an inventory without model_sha256 (recorded as unverified; mismatches still rejected)",
    )
    p_run.add_argument("--timeout-s", type=int, default=1800)
    p_run.add_argument("--setup-timeout-s", type=int, default=600)
    p_run.add_argument(
        "--study",
        default=None,
        help="study directory: place the run under <study>/runs and record it in study.json",
    )

    p_geo = sub.add_parser(
        "optimize-geometry",
        help="optional load-aware geometry preprocessing via embedded subskill subskills/sim-geom-opt (no mesh / no solver)",
    )
    p_geo.add_argument("model", help="input STEP/STP path")
    p_geo.add_argument("--output", required=True, help="optimized STEP/STP path (must differ from input)")
    p_geo.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_geo.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config")
    p_geo.add_argument("--timeout-s", type=int, default=300)

    p_start = sub.add_parser(
        "start-case",
        help="gate 1 (model level): execute user's geometry decision and create a study (final model + inventory + skeleton case)",
    )
    p_start.add_argument("model", help="input model (STEP/STP) path")
    p_start.add_argument("--study-id", required=True)
    p_start.add_argument(
        "--decision",
        required=True,
        choices=("skip", "optimize"),
        help="must come from the user",
    )
    p_start.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_start.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config (fine-grained choice C)")
    p_start.add_argument("--study-root", default=None, help="default: study.DEFAULT_STUDY_ROOT")
    p_start.add_argument("--timeout-s", type=int, default=300)

    p_study = sub.add_parser(
        "study-status",
        help="recompute study artifact hashes and report stale steps",
    )
    p_study.add_argument("study_dir")

    p_conv = sub.add_parser(
        "mesh-convergence",
        help="gate 2 option D: solve the case at 2-5 global mesh sizes and compare metrics",
    )
    p_conv.add_argument("case_yaml")
    p_conv.add_argument("--run-id", required=True)
    p_conv.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_conv.add_argument("--inventory", default=None)
    p_conv.add_argument("--sizes", default=None, help="comma-separated mm sizes, coarse -> fine")
    p_conv.add_argument("--levels", type=int, default=3)
    p_conv.add_argument("--factor", type=float, default=1.4)
    p_conv.add_argument("--tolerance", type=float, default=0.05)
    p_conv.add_argument("--element-size-mm", type=float, default=2.0)
    p_conv.add_argument("--timeout-s", type=int, default=1800)
    p_conv.add_argument("--setup-timeout-s", type=int, default=600)

    # Additive mesh-only commands (structural / thermal-solid, separate modules
    # under cae_auto.meshing); existing routes stay unchanged.
    from .meshing.cli import register_mesh_subcommands

    register_mesh_subcommands(sub)
    args = parser.parse_args(argv)
    if args.command in ("mesh-structural", "mesh-thermal"):
        from .meshing.cli import dispatch_mesh_command

        return dispatch_mesh_command(args)
    if args.command == "optimize-geometry":
        # Lazy import + isolated subprocess: existing plan/inventory/run-case
        # paths never import OCP and keep their original dependencies/behavior.
        from .geometry_optimization import GeometryOptimizationError, optimize_geometry_file

        try:
            outcome = optimize_geometry_file(
                args.model,
                args.output,
                mode=args.mode,
                config_path=args.config,
                timeout_s=args.timeout_s,
            )
        except (GeometryOptimizationError, ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "start-case":
        from .case_start import start_case
        from .geometry_optimization import GeometryOptimizationError

        start_kwargs = {
            "decision": args.decision,
            "study_id": args.study_id,
            "mode": args.mode,
            "config_path": args.config,
            "timeout_s": args.timeout_s,
        }
        if args.study_root is not None:
            start_kwargs["study_root"] = args.study_root
        try:
            payload = start_case(args.model, **start_kwargs)
        except (GeometryOptimizationError, ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (TimeoutError, RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "study-status":
        from .study import study_status

        try:
            payload = study_status(args.study_dir)
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "mesh-convergence":
        from .convergence import run_mesh_convergence

        sizes = None
        if args.sizes is not None:
            try:
                sizes = [float(part.strip()) for part in args.sizes.split(",") if part.strip()]
            except ValueError as exc:
                print(
                    json.dumps(
                        {"status": "rejected", "error": f"--sizes 无法解析: {exc}"},
                        ensure_ascii=False,
                    )
                )
                return 2
            if not sizes:
                print(json.dumps({"status": "rejected", "error": "--sizes 为空"}, ensure_ascii=False))
                return 2
        try:
            payload = run_mesh_convergence(
                args.case_yaml,
                run_id=args.run_id,
                run_root=args.run_root,
                inventory_path=args.inventory,
                sizes=sizes,
                levels=args.levels,
                factor=args.factor,
                tolerance=args.tolerance,
                element_size_mm=args.element_size_mm,
                timeout_s=args.timeout_s,
                setup_timeout_s=args.setup_timeout_s,
            )
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (TimeoutError, RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("status") == "succeeded" else 1
    try:
        if args.command == "inventory":
            output = run_inventory_for_case(
                args.case_yaml,
                run_id=args.run_id,
                output_path=args.output,
                run_root=args.run_root,
            )
            print(json.dumps({"status": "succeeded", "inventory": str(output)}, ensure_ascii=False))
            return 0
        if args.command == "plan":
            plan_inventory: str | Path | None = args.inventory
            if plan_inventory is None:
                if args.study is not None:
                    plan_inventory = _study_inventory_path(
                        Path(args.study).expanduser().resolve()
                    )
                else:
                    plan_inventory = _implicit_study_inventory(args.case_yaml)
            payload = preview_case(
                args.case_yaml,
                inventory_path=(
                    str(plan_inventory) if plan_inventory is not None else None
                ),
                allow_unverified_inventory=args.allow_unverified_inventory,
                element_size_mm=args.element_size_mm,
            )
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            if payload.get("mesh_gate", {}).get("pending"):
                return 3
            return 0
        study_dir = None
        if args.study is not None:
            from . import study as study_module

            study_dir = Path(args.study).expanduser().resolve()
            study_module.load_study(study_dir)
        run_root = (study_dir / "runs") if study_dir is not None else args.run_root
        run_inventory: str | Path | None = args.inventory
        if run_inventory is None:
            if study_dir is not None:
                run_inventory = _study_inventory_path(study_dir)
            else:
                run_inventory = _implicit_study_inventory(args.case_yaml)
        outcome = run_case(
            args.case_yaml,
            run_id=args.run_id,
            inventory_path=run_inventory,
            run_root=run_root,
            element_size_mm=args.element_size_mm,
            allow_model_default_material=args.allow_model_default_material,
            allow_unverified_inventory=args.allow_unverified_inventory,
            timeout_s=args.timeout_s,
            setup_timeout_s=args.setup_timeout_s,
        )
        if study_dir is not None:
            from . import study as study_module
            from .contract.loader import load_case_file

            try:
                bundle = load_case_file(args.case_yaml)
                study_module.record_run(
                    study_dir,
                    run_id=args.run_id,
                    kind="run-case",
                    run_dir=outcome.run_dir,
                    status=outcome.status,
                    case_sha256=study_module.sha256_file(bundle.source_path),
                    model_sha256=study_module.sha256_file(bundle.model_path),
                    metrics=outcome.metrics if outcome.status == "succeeded" else {},
                    error=outcome.error,
                )
                mesh_decision = (
                    bundle.case.mesh.decision
                    if bundle.case.mesh is not None
                    else "default"
                )
                study_module.set_mesh_gate(study_dir, mesh_decision)
            except Exception as exc:  # 运行已完成；登记失败只警告，不改动 outcome 判定
                print(
                    json.dumps(
                        {"status": "warning", "study_record_error": f"{type(exc).__name__}: {exc}"},
                        ensure_ascii=False,
                    )
                )
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0 if outcome.status == "succeeded" else 1
    except (UnsupportedPipelineCase, ValueError, FileNotFoundError, FileExistsError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2
    except (TimeoutError, RuntimeError, OSError) as exc:
        # SolverBusyError, lease timeouts and solver-side RuntimeErrors must not
        # escape as a traceback; callers need a structured failure and non-zero
        # exit status.
        print(
            json.dumps(
                {"status": "failed", "command": args.command, "error": str(exc)},
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
