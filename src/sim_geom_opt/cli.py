"""Command line interface for SIM-GEOM-OPT."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .optimizer import inspect_file, optimize_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sim-geom-opt",
        description="Load-aware CAD geometry pre-processing for ANSYS structural / thermal analyses. "
        "No mesh is generated and no solver is launched.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser(
        "inspect",
        help="列出模型实体/面 ID、面积、包围盒等，用于填写 protected_regions",
    )
    p_inspect.add_argument("model", help="输入 STEP/STP 路径")
    p_inspect.add_argument("--output", default=None, help="可选：写入 JSON 文件；默认打印到 stdout")

    p_opt = sub.add_parser(
        "optimize",
        help="按结构/热模块规则简化几何并导出新的 STEP 副本",
    )
    p_opt.add_argument("model", help="输入 STEP/STP 路径")
    p_opt.add_argument("--output", required=True, help="输出优化后的 STEP/STP 路径，必须不同于输入")
    p_opt.add_argument(
        "--mode",
        default=None,
        help="structural | thermal-steady | thermal-transient | icepak；不填时采用配置文件 mode 或 structural",
    )
    p_opt.add_argument("--config", default=None, help="YAML 配置（规则、阈值、protected_regions）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "inspect":
            payload = inspect_file(args.model)
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            if args.output:
                target = Path(args.output)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text + "\n", encoding="utf-8")
                print(json.dumps({"status": "succeeded", "inventory": str(target)}, ensure_ascii=False))
            else:
                print(text)
            return 0
        if args.command == "optimize":
            result = optimize_file(
                args.model,
                args.output,
                config_path=args.config,
                mode=args.mode,
            )
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            return 0
    except (ValueError, FileNotFoundError, FileExistsError, OSError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())

