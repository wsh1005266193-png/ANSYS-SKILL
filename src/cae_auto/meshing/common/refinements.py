"""Shared numeric/refinement parsing for Mechanical mesh specs.

Pure helpers only: no domain or backend imports. Domain contracts inject their
``RefinementPlan`` class as ``plan_factory`` so the structural and solid-thermal
specs share one parser (identical error semantics) without ``common`` depending
on ``backends``.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Mapping


def require_number(
    value: Any,
    label: str,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    """Require a finite real number (bool is rejected) within optional bounds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{label} 必须是有限数，实际 {value!r}")
    if minimum is not None and number < minimum:
        raise ValueError(f"{label} 不得小于 {minimum}，实际 {number}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{label} 不得大于 {maximum}，实际 {number}")
    return number


def parse_refinements(
    raw: Any,
    *,
    plan_factory: Callable[..., Any],
    max_items: int = 200,
) -> tuple[Any, ...]:
    """Parse the ``refinements`` spec list into validated plan objects.

    ``plan_factory`` must accept the keyword arguments ``kind``, ``size_mm``,
    ``behavior``, ``body_indices`` and ``face_ids`` and expose ``validate()``.
    """
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError("refinements 必须是列表")
    if len(raw) > max_items:
        raise ValueError(f"refinements 条目过多（>{max_items}）")
    result: list[Any] = []
    seen_bodies: set[int] = set()
    seen_faces: set[int] = set()
    for index, item in enumerate(raw):
        label = f"refinements[{index}]"
        if not isinstance(item, Mapping):
            raise ValueError(f"{label} 必须是 mapping")
        allowed = {"target", "size_mm", "behavior", "body_indices", "face_ids"}
        extra = sorted(set(item) - allowed)
        if extra:
            raise ValueError(f"{label} 含未知键: {extra}")
        target = item.get("target")
        if target not in ("body", "face"):
            raise ValueError(f"{label}.target 必须为 'body' 或 'face'，实际 {target!r}")
        if "size_mm" not in item:
            raise ValueError(f"{label} 缺少 size_mm")
        size = require_number(item["size_mm"], f"{label}.size_mm", minimum=1e-9)
        behavior = item.get("behavior", "soft")
        if behavior not in ("soft", "hard"):
            raise ValueError(f"{label}.behavior 必须为 soft 或 hard，实际 {behavior!r}")
        if target == "body":
            raw_indices = item.get("body_indices")
            if not isinstance(raw_indices, list) or not raw_indices:
                raise ValueError(f"{label}.body_indices 必须是非空整数列表")
            if "face_ids" in item:
                raise ValueError(f"{label} 为 body 目标时不能给 face_ids")
            indices: list[int] = []
            for value in raw_indices:
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"{label}.body_indices 只能含非负整数，实际含 {value!r}")
                indices.append(value)
            if len(set(indices)) != len(indices):
                raise ValueError(f"{label}.body_indices 含重复项")
            for bi in indices:
                if bi in seen_bodies:
                    raise ValueError(f"{label} 与之前的局部控制重复选择 body {bi}；拒绝重叠 sizing 控制")
                seen_bodies.add(bi)
            plan = plan_factory(
                kind="body",
                size_mm=size,
                behavior=behavior,
                body_indices=tuple(indices),
            )
        else:
            raw_faces = item.get("face_ids")
            if not isinstance(raw_faces, list) or not raw_faces:
                raise ValueError(f"{label}.face_ids 必须是非空整数列表")
            if "body_indices" in item:
                raise ValueError(f"{label} 为 face 目标时不能给 body_indices")
            faces: list[int] = []
            for value in raw_faces:
                if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                    raise ValueError(f"{label}.face_ids 只能含正整数，实际含 {value!r}")
                faces.append(value)
            if len(set(faces)) != len(faces):
                raise ValueError(f"{label}.face_ids 含重复项")
            for fid in faces:
                if fid in seen_faces:
                    raise ValueError(f"{label} 与之前的局部控制重复选择 face {fid}；拒绝重叠 sizing 控制")
                seen_faces.add(fid)
            plan = plan_factory(
                kind="face",
                size_mm=size,
                behavior=behavior,
                face_ids=tuple(faces),
            )
        plan.validate()
        result.append(plan)
    return tuple(result)


__all__ = ["parse_refinements", "require_number"]
