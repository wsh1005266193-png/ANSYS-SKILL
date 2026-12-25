"""Command line interface for SIM-GEOM-OPT."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from . import __version__
from .geometry import cleanup_stale_temp_files, suppress_native_stdout
from .optimizer import assemble_files, inspect_file, optimize_file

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
    cleanup_stale_temp_files(target.parent, exclude=(target,))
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


class _JsonArgumentParser(argparse.ArgumentParser):
    """Make argparse errors flow through the JSON rejected contract."""

    def error(self, message: str) -> None:  # type: ignore[override]
        raise ValueError(f"命令行参数错误: {message}")


def build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(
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
    p_inspect.add_argument("--output", default=None, help="可选：写入 .json 文件；默认打印到 stdout")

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

    p_asm = sub.add_parser(
        "assemble",
        help="按声明顺序把多个单实体 STEP 复合为一个多实体装配 STEP（不融合、不改输入）",
    )
    p_asm.add_argument("--output", required=True, help="输出装配 STEP/STP 路径")
    p_asm.add_argument(
        "--part",
        action="append",
        required=True,
        metavar="ID=PATH",
        help="子零件声明，可重复：如 --part cavity=cavity.step --part cover=cover.step",
    )
    return parser


def _parse_part_args(items: list[str]) -> list[tuple[str, str]]:
    parts: list[tuple[str, str]] = []
    for item in items:
        if "=" not in item:
            raise ValueError(f"--part 必须为 ID=PATH 格式: {item!r}")
        label, path = item.split("=", 1)
        label = label.strip()
        path = path.strip()
        if not label or not path:
            raise ValueError(f"--part 的 ID/PATH 不能为空: {item!r}")
        if re.fullmatch(r"[\w.-]+", label) is None:
            raise ValueError(
                f"--part 的 ID 只允许字母/数字/下划线/点/连字符，收到: {label!r}"
            )
        if path.startswith("-"):
            raise ValueError(f"--part 的 PATH 不能以 '-' 开头: {path!r}")
        parts.append((label, path))
    return parts


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        if args.command == "inspect":
            target: Path | None = Path(args.output) if args.output else None
            if target is not None and _same_file(Path(args.model), target):
                raise ValueError(
                    "inspect --output 不能与输入模型相同（会覆盖输入模型）；请选择其它输出路径"
                )
            if target is not None and target.suffix.lower() != ".json":
                raise ValueError(
                    f"inspect --output 必须为 .json 文件（避免覆盖 STEP 等模型数据），收到: {target}"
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
            # Exit code 3 = valid but incomplete optimization (status=partial):
            # output STEP exists and passed write-back verification, yet some
            # candidate features were not attempted (iteration cap / analysis
            # failure).  Callers must not treat this as full success.
            return 3 if result.status == "partial" else 0
        if args.command == "assemble":
            parts = _parse_part_args(args.part)
            with suppress_native_stdout():
                result = assemble_files(parts, args.output)
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            return 0
        raise ValueError(f"未知命令: {args.command!r}")
    except (ValueError, OSError, _OCC_STANDARD_FAILURE) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2
    except Exception as exc:  # noqa: BLE001 —— 保持 stdout 单 JSON 契约，不泄漏 traceback
        print(
            json.dumps(
                {"status": "rejected", "error": f"{type(exc).__name__}: {exc}"},
                ensure_ascii=False,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
