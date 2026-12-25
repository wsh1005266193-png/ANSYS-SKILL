"""Mesh method names, enum mapping and shared pure parsers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

METHOD_NAMES = (
    "program_controlled",
    "automatic",
    "sweep",
    "hex_dominant",
    "multi_zone",
    "tetra_patch_conforming",
    "tetra_patch_independent",
)
# public name -> (MethodType member, optional MeshMethodAlgorithm member)
METHOD_ENUMS = {
    "program_controlled": (None, None),
    "automatic": ("Automatic", None),
    "sweep": ("Sweep", None),
    "hex_dominant": ("HexDominant", None),
    "multi_zone": ("MultiZone", None),
    "tetra_patch_conforming": ("AllTriAllTet", "PatchConforming"),
    "tetra_patch_independent": ("AllTriAllTet", "PatchIndependent"),
}


def validate_method_name(value: Any, *, label: str = "method", allow_program_controlled: bool = True) -> str:
    if not isinstance(value, str) or value not in METHOD_NAMES:
        raise ValueError(f"{label} 必须是 {list(METHOD_NAMES)} 之一，实际 {value!r}")
    if not allow_program_controlled and value == "program_controlled":
        raise ValueError(f"{label} 不能为 'program_controlled'")
    return value


def parse_methods(raw: Any, *, label: str = "methods") -> list[dict[str, Any]]:
    """Validate optional per-body methods list: [{target: body, body_indices:[...], method: ...}]."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{label} 必须是列表")
    if len(raw) > 200:
        raise ValueError(f"{label} 条目过多（>200）")
    result: list[dict[str, Any]] = []
    seen: set[int] = set()
    for index, item in enumerate(raw):
        item_label = f"{label}[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{item_label} 必须是 mapping")
        allowed = {"target", "body_indices", "method"}
        extra = sorted(set(item) - allowed)
        if extra:
            raise ValueError(f"{item_label} 含未知键: {extra}")
        target = item.get("target", "body")
        if target != "body":
            raise ValueError(f"{item_label}.target 只能为 'body'，实际 {target!r}")
        method = validate_method_name(item.get("method"), label=f"{item_label}.method", allow_program_controlled=False)
        indices_raw = item.get("body_indices")
        if not isinstance(indices_raw, list) or not indices_raw:
            raise ValueError(f"{item_label}.body_indices 必须是非空整数列表")
        indices: list[int] = []
        for value in indices_raw:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{item_label}.body_indices 只能含非负整数，实际含 {value!r}")
            if value in indices:
                raise ValueError(f"{item_label}.body_indices 含重复项")
            if value in seen:
                raise ValueError(f"{item_label} 与之前的 method 重复选择 body {value}；拒绝重叠方法控制")
            seen.add(value)
            indices.append(value)
        result.append({"target": "body", "body_indices": indices, "method": method})
    return result


def validate_methods_against_inventory(
    methods: Sequence[Any] | None,
    inventory: Mapping[str, Any],
    *,
    label: str = "methods",
) -> None:
    """Reject method body indices outside the inventory before any ANSYS launch.

    Accepts ``BodyMethodPlan``-like objects (``.body_indices``) or mappings
    with a ``body_indices`` key so callers keep their existing signatures.
    """
    if not isinstance(inventory, Mapping):
        raise ValueError("inventory 必须是 mapping")
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        raise ValueError("inventory 缺少非空 bodies，无法预检 methods")
    if methods is None:
        return
    if isinstance(methods, (str, bytes)) or not isinstance(methods, Sequence):
        raise ValueError(f"{label} 必须是序列")
    body_count = len(bodies)
    seen: set[int] = set()
    for index, item in enumerate(methods):
        item_label = f"{label}[{index}]"
        if isinstance(item, Mapping):
            indices_raw = item.get("body_indices")
        else:
            indices_raw = getattr(item, "body_indices", None)
        if not isinstance(indices_raw, (list, tuple)) or not indices_raw:
            raise ValueError(f"{item_label}.body_indices 必须是非空整数列表")
        for value in indices_raw:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(
                    f"{item_label}.body_indices 只能含非负整数，实际含 {value!r}"
                )
            if value >= body_count:
                raise ValueError(
                    f"{item_label}.body_indices 含 {value}，超出 inventory body 数量 {body_count}（0-based）"
                )
            if value in seen:
                raise ValueError(
                    f"{item_label} 与之前的 method 重复选择 body {value}；拒绝重叠方法控制"
                )
            seen.add(value)


__all__ = [
    "METHOD_ENUMS",
    "METHOD_NAMES",
    "parse_methods",
    "validate_method_name",
    "validate_methods_against_inventory",
]
