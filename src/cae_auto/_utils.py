"""跨层共享的最底层类型/数值校验工具。

这些函数不依赖 ``cae_auto.planning`` 或 ``cae_auto.ansys`` 的其它模块，
放在包根下避免两层互相 import 造成循环依赖。
"""

from __future__ import annotations

import math


def is_finite_number(value: object) -> bool:
    """判断 value 是否为有限的 int/float（显式排除 bool）。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def is_int(value: object) -> bool:
    """判断 value 是否为 int（显式排除 bool）。"""
    return isinstance(value, int) and not isinstance(value, bool)


# 旧模块私有名的等价别名，方便从底层模块直接复用。
_is_finite_number = is_finite_number
_finite_number = is_finite_number
_is_int = is_int
