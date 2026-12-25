"""CLI registration and dispatch for ``mesh-structural`` / ``mesh-thermal``.

Kept separate from the existing ``plan / inventory / run-case`` pipeline; the
mesh commands are additive and never touch solver routes.
"""

from __future__ import annotations

import argparse
import json
from typing import Any

from .common.sizing import LEVELS
from cae_auto.ansys.runtime import SolverBusyError
from cae_auto.run_manifest import ManifestValidationError


def _positive_int(value: str) -> int:
    """Argparse type for timeout values: strictly positive integers only."""
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(f"必须是正整数，实际 {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError(f"必须是正整数，实际 {value!r}")
    return number


def _validate_timeout_args(args: argparse.Namespace) -> None:
    for attr, label in (("timeout_s", "--timeout-s"), ("setup_timeout_s", "--setup-timeout-s")):
        value = getattr(args, attr, None)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError(f"{label} 必须是正整数，实际 {value!r}")


def register_mesh_subcommands(sub: argparse._SubParsersAction) -> None:
    p_struct = sub.add_parser(
        "mesh-structural",
        help="structural mesh-only run(s) in ANSYS Mechanical (no solver)",
    )
    p_struct.add_argument("spec_yaml", help="structural mesh spec YAML")
    p_struct.add_argument("--run-id", required=True, help="ASCII run id prefix")
    p_struct.add_argument("--run-root", default=None, help="默认 CAE_AUTO_MESH_RUN_ROOT 或旧 G: 路径")
    p_struct.add_argument("--level", default=None, choices=list(LEVELS))
    p_struct.add_argument("--all-levels", action="store_true", help="run coarse, medium, fine in ONE Workbench/Mechanical session (one cold start)")
    p_struct.add_argument("--timeout-s", type=_positive_int, default=900)
    p_struct.add_argument("--setup-timeout-s", type=_positive_int, default=600)

    p_thermal = sub.add_parser(
        "mesh-thermal",
        help="thermal mesh-only run(s) in ANSYS Mechanical: solid conduction branch (medium: solid); no fluid/CFD",
    )
    p_thermal.add_argument("spec_yaml", help="thermal mesh spec YAML (kind: thermal, medium: solid)")
    p_thermal.add_argument("--run-id", required=True, help="ASCII run id prefix")
    p_thermal.add_argument("--run-root", default=None, help="默认 CAE_AUTO_MESH_RUN_ROOT 或旧 G: 路径")
    p_thermal.add_argument("--level", default=None, choices=list(LEVELS))
    p_thermal.add_argument("--all-levels", action="store_true", help="run coarse, medium, fine in ONE Workbench/Mechanical session (one cold start)")
    p_thermal.add_argument("--timeout-s", type=_positive_int, default=900)
    p_thermal.add_argument("--setup-timeout-s", type=_positive_int, default=600)


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))


def dispatch_mesh_command(args: argparse.Namespace) -> int:
    try:
        if getattr(args, "all_levels", False) and getattr(args, "level", None) is not None:
            raise ValueError("--all-levels 与 --level 不能同时给出（--all-levels 固定运行 coarse/medium/fine）")
        _validate_timeout_args(args)
        level = args.level if getattr(args, "level", None) is not None else "medium"
        if args.command == "mesh-structural":
            from .structural.runner import run_structural_mesh, run_structural_study

            if args.all_levels:
                result = run_structural_study(
                    args.spec_yaml,
                    run_id=args.run_id,
                    run_root=args.run_root,
                    levels=tuple(LEVELS),
                    timeout_s=args.timeout_s,
                    setup_timeout_s=args.setup_timeout_s,
                )
            else:
                result = run_structural_mesh(
                    args.spec_yaml,
                    run_id=args.run_id,
                    run_root=args.run_root,
                    level=level,
                    timeout_s=args.timeout_s,
                    setup_timeout_s=args.setup_timeout_s,
                )
        elif args.command == "mesh-thermal":
            # Validate the spec before any run so an out-of-scope fluid spec is
            # rejected immediately with a clear message.
            from .thermal.contract import ThermalSolidMeshSpec, load_thermal_spec

            spec = load_thermal_spec(args.spec_yaml)
            if not isinstance(spec, ThermalSolidMeshSpec):
                raise ValueError("mesh-thermal 当前只支持 medium: solid（Mechanical 固体导热）")
            from .thermal.solid.runner import run_thermal_solid_mesh, run_thermal_solid_study

            if args.all_levels:
                result = run_thermal_solid_study(
                    args.spec_yaml,
                    run_id=args.run_id,
                    run_root=args.run_root,
                    levels=tuple(LEVELS),
                    timeout_s=args.timeout_s,
                    setup_timeout_s=args.setup_timeout_s,
                )
            else:
                result = run_thermal_solid_mesh(
                    args.spec_yaml,
                    run_id=args.run_id,
                    run_root=args.run_root,
                    level=level,
                    timeout_s=args.timeout_s,
                    setup_timeout_s=args.setup_timeout_s,
                )
        else:  # pragma: no cover - dispatch is only called for mesh commands
            _print_json({"status": "rejected", "error": f"未知 mesh 子命令: {args.command!r}"})
            return 2
    except ManifestValidationError as exc:
        # Post-run manifest validation is a runtime failure, not bad input.
        _print_json({"status": "failed", "error": str(exc)})
        return 1
    except (SolverBusyError, TimeoutError) as exc:
        _print_json({"status": "failed", "error": str(exc)})
        return 1
    except (ValueError, FileNotFoundError, FileExistsError) as exc:
        _print_json({"status": "rejected", "error": str(exc)})
        return 2
    except OSError as exc:
        _print_json({"status": "failed", "error": str(exc)})
        return 1
    _print_json(result)
    return 0 if result.get("status") == "succeeded" else 1
