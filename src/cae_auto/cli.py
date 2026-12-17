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

    p_run = sub.add_parser("run-case", help="dispatch one supported case and write RunManifest")
    p_run.add_argument("case_yaml")
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--inventory", default=None)
    p_run.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_run.add_argument("--element-size-mm", type=float, default=2.0)
    p_run.add_argument("--allow-model-default-material", action="store_true")
    p_run.add_argument("--timeout-s", type=int, default=1800)
    p_run.add_argument("--setup-timeout-s", type=int, default=600)
    args = parser.parse_args(argv)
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
            print(json.dumps(preview_case(args.case_yaml, inventory_path=args.inventory), ensure_ascii=False, indent=2))
            return 0
        outcome = run_case(
            args.case_yaml,
            run_id=args.run_id,
            inventory_path=args.inventory,
            run_root=args.run_root,
            element_size_mm=args.element_size_mm,
            allow_model_default_material=args.allow_model_default_material,
            timeout_s=args.timeout_s,
            setup_timeout_s=args.setup_timeout_s,
        )
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0 if outcome.status == "succeeded" else 1
    except (UnsupportedPipelineCase, ValueError, FileNotFoundError, FileExistsError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
