"""ANSYS 适配层共享的 IronPython 脚本/模板辅助函数。

只放不依赖具体求解模块的纯函数，避免 ``ansys`` 各模块重复实现。
需要兼容旧私有名时，由各调用模块通过 import alias 或薄包装保留。
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from cae_auto._utils import is_finite_number, is_int

_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"
_QUANTITY_RE = re.compile(rf"\s*({_NUMBER})\s*\[([^\]]+)\]\s*")


def iron_number(value: float) -> str:
    return repr(float(value))


def iron_string(value: str | Path) -> str:
    """把 ASCII 路径/模板渲染为 JSON 字符串（合法的 IronPython 字符串字面量）。"""
    text = str(value)
    if not text.isascii():
        raise ValueError(f"Workbench 批处理路径/模板必须为 ASCII: {text!r}")
    return json.dumps(text)


def iron_path(value: str | Path) -> str:
    """把 ASCII 路径渲染为 JSON 字符串字面量（报错文案区别于 iron_string）。"""
    text = str(value)
    if not text.isascii():
        raise ValueError(f"Workbench 批处理路径必须为 ASCII: {text!r}")
    return json.dumps(text)


def render_template(
    template: str,
    replacements: dict[str, str],
    allowed_leftover: tuple[str, ...],
    *,
    missing_message: str = "渲染后仍残留未替换占位符",
    ascii_message: str = "生成的 Mechanical 脚本不是 ASCII",
) -> str:
    """替换占位符并做残留占位符 / ASCII 双重 fail-closed 校验。"""
    script = template
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(_TOKEN_PATTERN.findall(script)))
    unexpected = [token for token in leftover if token not in allowed_leftover]
    if unexpected:
        raise RuntimeError(f"{missing_message}: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError(ascii_message)
    return script


def python_literal(value: object, *, allow_dict: bool = False) -> str:
    """把 JSON 兼容值渲染为 IronPython 2.7 字面量（无 null/true）。"""
    if value is None:
        return "None"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return repr(float(value)) if isinstance(value, float) else str(int(value))
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(
            python_literal(item, allow_dict=allow_dict) for item in value
        ) + "]"
    if allow_dict and isinstance(value, dict):
        return (
            "{"
            + ", ".join(
                json.dumps(str(key)) + ": " + python_literal(item, allow_dict=True)
                for key, item in value.items()
            )
            + "}"
        )
    raise TypeError(f"unsupported literal type: {type(value)!r}")


def history_lists(history: tuple[Any, ...]) -> tuple[list[float], list[float]]:
    return (
        [float(point.time_s) for point in history],
        [float(point.value) for point in history],
    )


def history_tuple(points: Any, point_cls: type[Any]) -> tuple[Any, ...]:
    """把历史点输入规范化为 ``point_cls`` 元组（保留旧校验语义）。"""
    if points is None:
        return ()
    out: list[Any] = []
    for point in points:
        if isinstance(point, point_cls):
            out.append(point)
        elif isinstance(point, dict):
            out.append(point_cls(time_s=point["time_s"], value=point["value"]))
        elif hasattr(point, "time_s") and hasattr(point, "value"):
            out.append(
                point_cls(
                    time_s=getattr(point, "time_s"), value=getattr(point, "value")
                )
            )
        else:
            raise ValueError(
                "时间表元素必须是 TransientThermalHistoryPoint 或含 time_s/value 的对象，"
                f"实际为 {point!r}"
            )
    return tuple(out)


def check_ids(
    name: str, ids: tuple[int, ...], *, allow_empty: bool
) -> None:
    """校验整数 ID 列表：类型、非空、非负、整数且不可重复。"""
    if not isinstance(ids, (tuple, list)):
        raise ValueError(f"{name} 必须是整数元组/列表，实际类型 {type(ids).__name__}")
    if not ids:
        if allow_empty:
            return
        raise ValueError(f"{name} 不能为空")
    seen: set[int] = set()
    for item in ids:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError(f"{name} 只能包含整数，实际含 {item!r}")
        if item < 0:
            raise ValueError(f"{name} 不能含负数，实际含 {item}")
        if item in seen:
            raise ValueError(f"{name} 不能重复，重复项 {item}")
        seen.add(item)


# 旧调用点分别使用 int/face 两个名字，共享同一实现。
check_int_ids = check_ids
check_face_ids = check_ids


def validate_face_ids(
    face_ids: tuple[int, ...], label: str, *, require_tuple: bool = False
) -> None:
    """校验面 ID 元组；``require_tuple`` 保留两套历史错误文案/边界。"""
    if require_tuple:
        if not isinstance(face_ids, tuple) or not face_ids:
            raise ValueError(f"{label} 必须是非空整数元组")
    if not face_ids or any(
        isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in face_ids
    ):
        raise ValueError(f"{label} 必须非空且为非负整数")
    if len(set(face_ids)) != len(face_ids):
        raise ValueError(f"{label} 不能重复")


def parse_quantity_string(text: str) -> tuple[float, str]:
    """解析 Mechanical 量字符串，如 ``4.8E-06 [m]`` 或 ``-6.9E-05 [m]``。"""
    if not isinstance(text, str):
        raise TypeError("quantity text 必须是 str")
    match = _QUANTITY_RE.fullmatch(text)
    if match is None:
        raise ValueError(f"无法解析带单位的 Mechanical 量: {text!r}")
    value = float(match.group(1))
    if not math.isfinite(value):
        raise ValueError(f"Mechanical 量不是有限数: {text!r}")
    return value, match.group(2).strip()


def heat_generation_w_m3(
    body_heat_power_W: float | None, body_volume_m3: float | None
) -> float | None:
    """单位体积发热率；功率为空返回 None，体积缺失按既有约定断言失败。"""
    if body_heat_power_W is None:
        return None
    assert body_volume_m3 is not None
    return float(body_heat_power_W) / float(body_volume_m3)



# 直接暴露共享的数值校验，供旧模块 re-export。
__all__ = [
    "check_face_ids",
    "check_ids",
    "check_int_ids",
    "heat_generation_w_m3",
    "history_lists",
    "history_tuple",
    "iron_number",
    "iron_path",
    "iron_string",
    "is_finite_number",
    "is_int",
    "parse_quantity_string",
    "python_literal",
    "render_template",
    "validate_face_ids",
]
