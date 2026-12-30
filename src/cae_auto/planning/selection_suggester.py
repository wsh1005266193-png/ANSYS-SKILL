"""候选选面建议（纯离线，只读，不写 case.yaml）。

输入盘点（以及可选的当前分析链、已有选择器），输出：

- ``groups``：:func:`cae_auto.planning.face_grouper.group_faces` 的功能分组；
- ``candidates``：带**建议用途**（``suggested_use`` / ``use_label``）、**置信度**
  （``high`` / ``medium`` / ``low``）与理由的候选**选面规则**。

高置信度 = 依据明确（如每个实体面积最大的外表面 → 固定面候选）；中置信度 = 语义合理
但需要人确认（载荷面候选、连接孔候选、搭接面候选）；旧格式盘点降级时统一降到 low。
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .face_grouper import format_measure, group_faces

SCHEMA_VERSION = "1.0"

CONFIDENCE_LEVELS = ("high", "medium", "low")

_USE_LABELS = {
    "fixed_support": "固定面候选",
    "load": "载荷面候选",
    "bolt_hole": "连接孔候选",
    "contact_lap": "搭接面候选",
}


def _chain_fields(analysis_chain: Any) -> list[str]:
    """提取 id/type/steps/analyses；兼容 Mapping 与 Pydantic 模型（AnalysisChainSpec）。"""
    parts: list[str] = []
    if isinstance(analysis_chain, Mapping):
        for key in ("analyses", "steps"):
            value = analysis_chain.get(key)
            if isinstance(value, (list, tuple)):
                parts.extend(str(item) for item in value)
        chain_id = analysis_chain.get("id")
        chain_type = analysis_chain.get("type")
    else:
        for key in ("analyses", "steps"):
            value = getattr(analysis_chain, key, None)
            if isinstance(value, (list, tuple)):
                parts.extend(str(item) for item in value)
        chain_id = getattr(analysis_chain, "id", None)
        chain_type = getattr(analysis_chain, "type", None)
    if isinstance(chain_id, str):
        parts.append(chain_id)
    if isinstance(chain_type, str):
        parts.append(chain_type)
    return parts


def _chain_text(analysis_chain: Any) -> str:
    """把 analysis_chain 的各种形态（字符串 / steps 或 analyses 对象 / 数组 / 模型）压成小写文本。"""
    if analysis_chain is None:
        return ""
    if isinstance(analysis_chain, str):
        return analysis_chain.strip().lower()
    if isinstance(analysis_chain, (list, tuple)):
        return " ".join(str(item) for item in analysis_chain).lower()
    return " ".join(_chain_fields(analysis_chain)).lower()


def _chain_json(analysis_chain: Any) -> Any:
    """把 analysis_chain 规范化为可 JSON 序列化的形态（保留原有字符串/数组/Mapping）。"""
    if analysis_chain is None:
        return None
    if isinstance(analysis_chain, str):
        return analysis_chain
    if isinstance(analysis_chain, Mapping):
        return dict(analysis_chain)
    if isinstance(analysis_chain, (list, tuple)):
        return list(analysis_chain)
    data: dict[str, Any] = {}
    for key in ("id", "type", "steps", "analyses"):
        value = getattr(analysis_chain, key, None)
        if value is not None:
            data[key] = list(value) if isinstance(value, (list, tuple)) else value
    return data or None


def _unique_name(base: str, taken: set[str]) -> str:
    name = base
    suffix = 2
    while name in taken:
        name = f"{base}_{suffix}"
        suffix += 1
    taken.add(name)
    return name


def _selector_names(selectors: Iterable[str]) -> set[str]:
    names: set[str] = set()
    for selector in selectors or ():
        if not isinstance(selector, str):
            continue
        text = selector.strip()
        if not text:
            continue
        names.add(text)
        if ":" in text:
            names.add(text.split(":", 1)[1])
    return names


def _candidate(
    candidate_id: str,
    suggested_use: str,
    confidence: str,
    reason: str,
    suggested_name: str,
    group: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "candidate_id": candidate_id,
        "suggested_use": suggested_use,
        "use_label": _USE_LABELS.get(suggested_use, suggested_use),
        "confidence": confidence,
        "reason": reason,
        "suggested_name": suggested_name,
        "mode": "face_ids",
        "face_ids": list(group.get("face_ids") or []),
        "group_ids": [str(group.get("group_id"))],
        "body_indices": list(group.get("body_indices") or []),
    }


def suggest_selections(
    inventory: Mapping[str, Any],
    *,
    analysis_chain: Any = None,
    existing_selectors: Iterable[str] = (),
) -> dict[str, Any]:
    """生成功能分组与候选选面规则；不修改任何入参，也不写盘。"""
    if not isinstance(inventory, Mapping):
        raise ValueError("inventory 必须是 JSON 对象")
    grouped = group_faces(inventory)
    groups: list[dict[str, Any]] = list(grouped["groups"])
    degraded: bool = bool(grouped["degraded"])
    taken = _selector_names(existing_selectors)
    chain = _chain_text(analysis_chain)

    fixed_conf = "low" if degraded else "high"
    secondary_conf = "low" if degraded else "medium"

    outer_by_body: dict[int, list[dict[str, Any]]] = {}
    for group in groups:
        if group.get("category") != "outer":
            continue
        bodies = group.get("body_indices") or []
        if len(bodies) == 1:
            outer_by_body.setdefault(int(bodies[0]), []).append(group)
    for body in outer_by_body:
        outer_by_body[body].sort(
            key=lambda g: (-float(g.get("area_raw_total") or 0.0), str(g.get("group_id")))
        )

    candidates: list[dict[str, Any]] = []

    def add(
        suggested_use: str,
        confidence: str,
        reason: str,
        base_name: str,
        group: Mapping[str, Any],
        body: int | None = None,
    ) -> None:
        candidate = _candidate(
            f"c{len(candidates) + 1}",
            suggested_use,
            confidence,
            reason,
            _unique_name(base_name, taken),
            group,
        )
        if body is not None:
            candidate["primary_body"] = body == primary_body
        candidates.append(candidate)

    # 固定面候选 / 载荷面候选：每个实体面积最大的外表面 + 它的同轴对端
    chain_hint_fixed = ""
    if "random_vibration" in chain:
        chain_hint_fixed = "；随机振动的基础激励也施加在固定约束面上"
    elif "steady_thermal" in chain or "transient_thermal" in chain:
        chain_hint_fixed = "；热分析里定温面（固定约束）也常用这类端面"
    body_outer_area = {
        body: sum(float(group.get("area_raw_total") or 0.0) for group in outer_by_body[body])
        for body in outer_by_body
    }
    primary_body = (
        max(sorted(outer_by_body), key=lambda body: (body_outer_area.get(body, 0.0), -body))
        if len(outer_by_body) > 1
        else next(iter(outer_by_body), None)
    )
    for body in sorted(outer_by_body):
        body_outer = outer_by_body[body]
        fixed = body_outer[0]
        if len(outer_by_body) > 1 and body != primary_body:
            body_fixed_conf = "low" if degraded else "medium"
            assembly_hint = "；装配体多实体，非主承载件，建议结合螺栓/接触确认固定面"
        else:
            body_fixed_conf = fixed_conf
            assembly_hint = ""
        add(
            "fixed_support",
            body_fixed_conf,
            f"实体 {body + 1} 面积最大的端部外表面（{fixed.get('label')}）{chain_hint_fixed}{assembly_hint}",
            "固定面候选",
            fixed,
            body,
        )
        fixed_id = str(fixed.get("group_id") or "")
        axis_sign = fixed_id.rsplit(":", 1)[-1]
        if len(axis_sign) == 2 and axis_sign[1] in "+-":
            opposite_id = fixed_id[:-1] + ("+" if axis_sign[1] == "-" else "-")
            opposite = next(
                (g for g in body_outer if str(g.get("group_id")) == opposite_id), None
            )
            if opposite is not None:
                add(
                    "load",
                    secondary_conf,
                    f"与固定面候选相对的端部外表面（{opposite.get('label')}）",
                    "载荷面候选",
                    opposite,
                )

    for group in groups:
        category = group.get("category")
        if category == "hole":
            radius = group.get("radius_raw")
            diameter = None
            if isinstance(radius, (int, float)) and radius > 0:
                diameter = 2.0 * float(radius)
            if diameter is None:
                name = "连接孔"
            else:
                # 建议名要能直接当 UI 面组名用（只允许中文 / 字母 / 数字 / _ / -）：
                # 不用 Ø，小数点换成下划线，避免 UI 规范化后重名或对不上；
                # 不用 :g，避免大直径变成 1e+06（含 +）不符合 UI 名称字符集。
                size = format_measure(diameter).replace(".", "_")
                name = f"连接孔_直径{size}"
            add(
                "bolt_hole",
                secondary_conf,
                f"同轴圆柱面合并的连接孔（{group.get('hole_count', 0)} 处），"
                "可能是螺栓孔或工艺孔",
                name,
                group,
            )
        elif category == "lap":
            add(
                "contact_lap",
                secondary_conf,
                "两个实体的平面位置与面积重合，可能是接触 / 搭接面",
                "搭接面",
                group,
            )

    return {
        "schema_version": SCHEMA_VERSION,
        "analysis_chain": _chain_json(analysis_chain),
        "degraded": degraded,
        "degraded_reason": grouped.get("degraded_reason"),
        "groups": groups,
        "candidates": candidates,
    }
