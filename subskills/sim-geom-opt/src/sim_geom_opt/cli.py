"""Command line interface for SIM-GEOM-OPT."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from . import __version__
from .geometry import suppress_native_stdout
from .optimizer import inspect_file, optimize_file

try:  # OCP 仅在子技能依赖环境可用；缺失时不影响纯参数/路径校验测试
    from OCP.Standard import Standard_Failure as _OCC_STANDARD_FAILURE
except Exception:  # pragma: no cover
    class _OCC_STANDARD_FAILURE(Exception):
        pass


def _same_file(a: Path, b: Path) -> bool:
    """路径解析相同，或现存文件为同一硬链接/文件。"""
    try:
        if a.resolve() == b.resolve():
            return True
    except OSError:
        pass
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
    except OSError:
        pass
    return False


def _atomic_write_text(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".simgeom_inspect_", suffix=".json.tmp", dir=str(target.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, target)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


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
            target: Path | None = Path(args.output) if args.output else None
            if target is not None and _same_file(Path(args.model), target):
                raise ValueError(
                    "inspect --output 不能与输入模型相同（会覆盖输入模型）；请选择其它输出路径"
                )
            with suppress_native_stdout():
                payload = inspect_file(args.model)
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            if target is not None:
                _atomic_write_text(target, text + "\n")
                print(json.dumps({"status": "succeeded", "inventory": str(target)}, ensure_ascii=False))
            else:
                print(text)
            return 0
        if args.command == "optimize":
            with suppress_native_stdout():
                result = optimize_file(
                    args.model,
                    args.output,
                    config_path=args.config,
                    mode=args.mode,
                )
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            return 0
    except (ValueError, OSError, _OCC_STANDARD_FAILURE) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
