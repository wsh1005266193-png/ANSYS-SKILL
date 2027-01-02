"""跨层共享的最底层类型/数值校验工具。

这些函数不依赖 ``cae_auto.planning`` 或 ``cae_auto.ansys`` 的其它模块，
放在包根下避免两层互相 import 造成循环依赖。
"""

from __future__ import annotations

import hashlib
import math
import os
from pathlib import Path


def is_finite_number(value: object) -> bool:
    """判断 value 是否为有限的 int/float（显式排除 bool）。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def finite_float(value: object) -> float | None:
    """有限数值转 float；非数值 / bool / 非有限返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None

def is_int(value: object) -> bool:
    """判断 value 是否为 int（显式排除 bool）。"""
    return isinstance(value, int) and not isinstance(value, bool)


def require_finite_number(value: object, label: str) -> float:
    """校验 value 是有限数值（排除 bool）并返回 float；错误文案保留 ``label``。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数，实际 {value!r}")
    return number


def require_positive_number(value: object, label: str) -> float:
    """校验 value 是有限正数（排除 bool）并返回 float；错误文案保留 ``label``。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{label} 必须是有限正数，实际 {value!r}")
    return number


def sha256_file(path: Path) -> str:
    """流式计算文件 SHA-256（1 MiB 分块）。"""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fsync_directory(directory: Path) -> None:
    """Best-effort directory fsync after atomic replace (POSIX only)."""
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(str(directory), flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


# 旧模块私有名的等价别名，方便从底层模块直接复用。
_is_finite_number = is_finite_number
_finite_number = is_finite_number
_is_int = is_int
