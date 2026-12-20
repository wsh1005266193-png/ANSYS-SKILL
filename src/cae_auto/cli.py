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

    p_geo = sub.add_parser(
        "optimize-geometry",
        help="optional load-aware geometry preprocessing via embedded subskill subskills/sim-geom-opt (no mesh / no solver)",
    )
    p_geo.add_argument("model", help="input STEP/STP path")
    p_geo.add_argument("--output", required=True, help="optimized STEP/STP path (must differ from input)")
    p_geo.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_geo.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config")
    p_geo.add_argument("--timeout-s", type=int, default=300)

    # v0.9.0 几何前处理决策门的执行入口：按用户给出的决定优化或跳过，并产出派生 case。
    p_prep = sub.add_parser(
        "prepare-case",
        help="execute the geometry-preprocessing decision (skip|optimize) and write a derived case for plan/run-case",
    )
    p_prep.add_argument("case_yaml")
    p_prep.add_argument("--run-id", required=True)
    p_prep.add_argument(
        "--decision",
        default=None,
        choices=("skip", "optimize"),
        help="required when the case declares geometry_optimization.decision=ask; must come from the user",
    )
    p_prep.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_prep.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config (fine-grained option C)")
    p_prep.add_argument(
        "--inventory",
        default=None,
        help="source-model inventory to reuse (default: observed_inventory.json next to the case; generated when absent)",
    )
    p_prep.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_prep.add_argument("--timeout-s", type=int, default=300)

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
    if args.command == "prepare-case":
        # Lazy import keeps the plan/inventory/run-case import graph unchanged.
        from .case_preparation import prepare_case
        from .geometry_optimization import GeometryOptimizationError

        try:
            outcome = prepare_case(
                args.case_yaml,
                run_id=args.run_id,
                decision=args.decision,
                mode=args.mode,
                config_path=args.config,
                inventory_path=args.inventory,
                run_root=args.run_root,
                timeout_s=args.timeout_s,
            )
        except (GeometryOptimizationError, ValueError, FileNotFoundError, FileExistsError) as exc:
            # 输入拒绝与优化器拒绝同为退出码 2，任何求解器启动之前返回。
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
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0 if outcome.status == "succeeded" else 1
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
            payload = preview_case(
                args.case_yaml,
                inventory_path=args.inventory,
                allow_unverified_inventory=args.allow_unverified_inventory,
                element_size_mm=args.element_size_mm,
            )
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            # 几何前处理决策门待用户决策时用独立退出码 3 区分：调用方必须先问用户，
            # 再运行 prepare-case；其余情况退出码不变。
            if payload["geometry_optimization_gate"]["pending"]:
                return 3
            return 0
        outcome = run_case(
            args.case_yaml,
            run_id=args.run_id,
            inventory_path=args.inventory,
            run_root=args.run_root,
            element_size_mm=args.element_size_mm,
            allow_model_default_material=args.allow_model_default_material,
            allow_unverified_inventory=args.allow_unverified_inventory,
            timeout_s=args.timeout_s,
            setup_timeout_s=args.setup_timeout_s,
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
