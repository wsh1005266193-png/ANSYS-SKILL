"""几何前处理决策门的执行（v0.9.0）。

``prepare-case`` 是 ``optimize-geometry`` 与统一流水线之间的唯一衔接，按用户给出的决定
产出一份可直接 ``plan`` / ``run-case`` 的派生 case，源 case 始终不被修改：

- ``skip``：纯离线，只把决定固化进派生 case；
- ``optimize``：用源模型的 inventory 给关键面（载荷 / 约束 / 热源 / 对流 / 排除区 / 螺栓孔面）
  生成保护区，调用子技能去特征，再对优化后的模型强制重新 ``inventory``，并按"质心 + 面积"
  给每个选择器找回对应的面。任一被引用的面找不到唯一对应即失败，不猜。

预检错误（输入不合法、选择器未填、inventory 与模型不匹配）抛 ``ValueError`` /
``FileNotFoundError`` / ``FileExistsError``，发生在任何求解器启动之前；优化已经执行但结果
不可用（选择器无法重映射、螺栓孔消失）时返回 ``status="failed"`` 的 outcome 并保留证据，
派生 case 会被改回 ``decision: ask`` 以免被误用。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable

import yaml

from cae_auto import __version__
from cae_auto.contract import load_case_file
from cae_auto.contract.models import BodyExtremeCentroidRule, CaseSpec, FaceIdsRule
from cae_auto.geometry_optimization import optimize_geometry_file
from cae_auto.pipeline import (
    DEFAULT_RUN_ROOT,
    GEOMETRY_MODES,
    recommended_geometry_mode,
    run_inventory_for_case,
)
from cae_auto.planning import (
    build_bolt_connection_from_case,
    resolve_body_selector,
    resolve_face_selector,
)
from cae_auto.run_manifest import atomic_write_json, sha256_file

DECISIONS: tuple[str, ...] = ("skip", "optimize")
_STEP_SUFFIXES = (".step", ".stp")
# 留出余量给内部派生的 inventory run-id（inventory_<run-id>_prepared，总长 ≤ 48）
_PREPARE_RUN_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,31}\Z")
_NAME_SAFE = re.compile(r"[^A-Za-z0-9_-]+")
# 面匹配容差：质心绝对容差 1 µm（按模型单位换算），面积相对容差 1e-4。
# 远大于 STEP 往返的数值噪声，又远小于任何真实特征之间的间距。
_MATCH_TOLERANCE_UM = 1.0e-3
_AREA_TOLERANCE_REL = 1.0e-4
# 自动保护区球半径只用于命中关键面自身：下限 50 µm，并随面的尺寸微增，
# 以容纳 ANSYS 与 OpenCascade 两次计算质心的数值差异。
_PROTECT_RADIUS_FLOOR_UM = 50.0e-3
_PROTECT_RADIUS_AREA_FACTOR = 0.01

PREPARED_CASE_NAME = "case_prepared.yaml"
INVENTORY_NAME = "observed_inventory.json"
RESULT_NAME = "preparation_result.json"
CONFIG_NAME = "geom_config.yaml"
OPTIMIZED_STEM = "optimized"

InventoryRunner = Callable[..., Path]
Optimizer = Callable[..., Any]

# 只用于给自动保护区挑类型；未知别名一律落到各模式都接受的 critical。
_MODE_ALIASES = {
    "structural": "structural",
    "structure": "structural",
    "static": "structural",
    "thermal-steady": "thermal-steady",
    "steady-thermal": "thermal-steady",
    "steady_thermal": "thermal-steady",
    "thermal-transient": "thermal-transient",
    "transient-thermal": "thermal-transient",
    "transient_thermal": "thermal-transient",
    "icepak": "icepak",
}


@dataclass(frozen=True)
class CasePreparationOutcome:
    """一次 ``prepare-case`` 的完整结果；``status`` 只有 succeeded / failed。"""

    status: str
    decision: str
    declared_decision: str
    case_id: str
    source_case: str
    source_model: str
    source_model_sha256: str
    model_used: str
    model_used_sha256: str
    prepared_case: str
    run_dir: str
    recommended_mode: str
    mode: str | None = None
    config: str | None = None
    effective_config: str | None = None
    inventory_path: str | None = None
    source_inventory_generated: bool = False
    protected_regions: tuple[dict[str, Any], ...] = ()
    unprotected_body_targets: tuple[str, ...] = ()
    optimization: dict[str, Any] | None = None
    selector_remap: tuple[dict[str, Any], ...] = ()
    failed_selectors: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _KeyFace:
    selector: str
    role: str
    face_id: int
    centroid: tuple[float, float, float]
    area: float


def _unit_scale(case: CaseSpec) -> float:
    """模型原生长度单位相对毫米的比例；inventory 的 raw 坐标与面积都按此单位。"""
    return 1.0 if case.model.units == "mm" else 0.001


def _resolve_decision(case: CaseSpec, decision: str | None) -> tuple[str, list[str]]:
    """返回实际执行的决定与假设说明；ask 必须由显式参数覆盖。"""
    spec = case.geometry_optimization
    declared = spec.decision if spec is not None else "skip"
    if decision is None:
        if declared == "ask":
            raise ValueError(
                "geometry_optimization.decision=ask 待用户决策：必须显式给 --decision skip|optimize，"
                "且该决定必须来自用户（见 SKILL.md 步骤 0 的问法）"
            )
        return declared, []
    if decision not in DECISIONS:
        raise ValueError(f"decision 必须为 skip 或 optimize，收到 {decision!r}")
    assumptions: list[str] = []
    if declared not in ("ask", decision):
        assumptions.append(
            f"geometry_decision_override: case 声明 decision={declared!r}，按显式参数执行 {decision!r}"
        )
    return decision, assumptions


def _resolve_mode_and_config(
    source_dir: Path, case: CaseSpec, mode: str | None, config_path: str | None
) -> tuple[str | None, Path | None]:
    if mode is not None and mode not in GEOMETRY_MODES:
        raise ValueError(f"未知几何优化 mode={mode!r}；可用值: {', '.join(GEOMETRY_MODES)}")
    spec = case.geometry_optimization
    resolved_mode = mode or (spec.mode if spec is not None else None)
    raw_config = config_path or (spec.config if spec is not None else None)
    resolved_config: Path | None = None
    if raw_config is not None:
        candidate = Path(raw_config).expanduser()
        resolved_config = (candidate if candidate.is_absolute() else source_dir / candidate).resolve()
        if not resolved_config.is_file():
            raise FileNotFoundError(f"几何前处理配置文件不存在: {resolved_config}")
    if resolved_mode is None and resolved_config is None:
        raise ValueError(
            "decision=optimize 需要给出 mode 或 config 之一（--mode / --config，"
            "或 case 的 geometry_optimization 块）；保守做法只给 --mode"
        )
    return resolved_mode, resolved_config


def _load_user_config(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise ValueError(f"几何前处理配置无法读取: {path}: {exc}") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"几何前处理配置 YAML 解析失败 ({path}): {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"几何前处理配置顶层必须是映射: {path}")
    return dict(data)


def _read_inventory(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"inventory JSON 无法解析: {path}: {exc}") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != "1.0"
        or not isinstance(data.get("bodies"), list)
        or not data["bodies"]
    ):
        raise ValueError(f"inventory 必须为 schema_version=1.0 且含非空 bodies: {path}")
    return data


def _face_records(inventory: dict[str, Any], label: str) -> dict[int, dict[str, Any]]:
    """face_id -> {body_index, centroid, area}；缺质心或面积的面无法保护也无法重映射。"""
    faces: dict[int, dict[str, Any]] = {}
    for body in inventory["bodies"]:
        if not isinstance(body, dict):
            raise ValueError(f"{label} 的 body 记录必须是 mapping")
        index = body.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValueError(f"{label} 的 body.index 非法: {index!r}")
        for face in body.get("faces") or []:
            if not isinstance(face, dict):
                raise ValueError(f"{label} 的面记录必须是 mapping")
            face_id = face.get("id")
            if isinstance(face_id, bool) or not isinstance(face_id, int) or face_id <= 0:
                raise ValueError(f"{label} 的 face.id 非法: {face_id!r}")
            if face_id in faces:
                raise ValueError(f"{label} 的 face.id 重复: {face_id}")
            centroid = face.get("centroid_raw")
            area = face.get("area_raw")
            centroid_ok = (
                isinstance(centroid, list)
                and len(centroid) == 3
                and all(
                    not isinstance(v, bool) and isinstance(v, (int, float)) and math.isfinite(v)
                    for v in centroid
                )
            )
            area_ok = (
                not isinstance(area, bool)
                and isinstance(area, (int, float))
                and math.isfinite(area)
                and area > 0.0
            )
            if not centroid_ok or not area_ok:
                raise ValueError(
                    f"{label} 面 {face_id} 缺少质心 / 面积信息；请用当前版本重新运行 inventory"
                )
            faces[face_id] = {
                "body_index": index,
                "centroid": (float(centroid[0]), float(centroid[1]), float(centroid[2])),
                "area": float(area),
            }
    if not faces:
        raise ValueError(f"{label} 没有任何面记录")
    return faces


def _body_volumes(inventory: dict[str, Any]) -> dict[Any, float | None]:
    volumes: dict[Any, float | None] = {}
    for body in inventory["bodies"]:
        if not isinstance(body, dict):
            continue
        raw = body.get("volume_raw")
        volumes[body.get("index")] = (
            float(raw)
            if not isinstance(raw, bool) and isinstance(raw, (int, float)) and math.isfinite(raw)
            else None
        )
    return volumes


def _face_targets(case: CaseSpec) -> list[tuple[str, str]]:
    """case 各字段里按语义必须保护的面目标 (selector, role)，去重并保持声明顺序。"""
    targets: list[tuple[str, str]] = []
    for support in case.supports:
        targets.append((support.target, "support"))
    for load in case.loads:
        targets.append((load.target, "load"))
    if case.thermal is not None:
        for source in case.thermal.sources:
            targets.append((source.target, "heat_source"))
        for target in case.thermal.convection_targets:
            targets.append((target, "convection"))
    if case.harmonic_response is not None:
        targets.append((case.harmonic_response.excitation.target, "load"))
    if case.transient_structural is not None:
        targets.append((case.transient_structural.excitation.target, "load"))
    if case.topology_optimization is not None:
        for region in case.topology_optimization.exclude_regions:
            targets.append((region, "exclusion"))
    seen: set[str] = set()
    ordered: list[tuple[str, str]] = []
    for selector, role in targets:
        if selector not in seen:
            seen.add(selector)
            ordered.append((selector, role))
    return ordered


def _referenced_selectors(case: CaseSpec) -> set[str]:
    referenced = {material.target for material in case.materials}
    referenced.update(support.target for support in case.supports)
    referenced.update(load.target for load in case.loads)
    if case.thermal is not None:
        referenced.update(source.target for source in case.thermal.sources)
        referenced.update(case.thermal.convection_targets)
    if case.harmonic_response is not None:
        referenced.add(case.harmonic_response.excitation.target)
    if case.transient_structural is not None:
        referenced.add(case.transient_structural.excitation.target)
    if case.topology_optimization is not None:
        referenced.add(case.topology_optimization.design_region)
        referenced.update(case.topology_optimization.exclude_regions)
    for bolt in case.bolts:
        referenced.update(name for name in (bolt.reference_body, bolt.mobile_body) if name)
    return referenced


def _collect_key_faces(
    case: CaseSpec, inventory: dict[str, Any], faces: dict[int, dict[str, Any]]
) -> tuple[list[_KeyFace], tuple[str, ...]]:
    """解析全部面目标与螺栓孔面；任何面目标解析不了都拒绝，不带着未保护的关键面去优化。"""
    key_faces: list[_KeyFace] = []
    body_targets: list[str] = []
    for selector, role in _face_targets(case):
        rule = case.selection_rules.get(selector)
        if rule is None:
            raise ValueError(f"未给 {selector} 配置 selection_rules；不能猜测几何")
        if isinstance(rule, (FaceIdsRule, BodyExtremeCentroidRule)):
            ids, _audit = resolve_face_selector(case, selector, inventory)
            for face_id in ids:
                record = faces[face_id]
                key_faces.append(_KeyFace(selector, role, face_id, record["centroid"], record["area"]))
        else:
            body_targets.append(selector)
    if case.bolts:
        try:
            resolved = build_bolt_connection_from_case(case, inventory)
        except ValueError as exc:
            raise ValueError(f"螺栓孔面无法解析，不能为几何前处理生成保护区: {exc}") from exc
        for hole in resolved.holes:
            for side, face_id in (
                ("reference", hole.reference_face_id),
                ("mobile", hole.mobile_face_id),
            ):
                record = faces[face_id]
                key_faces.append(
                    _KeyFace(
                        f"bolt:{hole.bolt_id}:{side}",
                        "bolt_hole",
                        face_id,
                        record["centroid"],
                        record["area"],
                    )
                )
    return key_faces, tuple(body_targets)


def _region_kind(role: str, mode: str | None) -> str:
    """把面目标的角色翻译成当前模式允许的保护区类型；critical 所有模式都接受。"""
    if mode == "structural":
        return {"support": "constraint", "load": "load", "bolt_hole": "contact"}.get(role, "critical")
    if mode in ("thermal-steady", "thermal-transient", "icepak"):
        return {"heat_source": "heat_source", "convection": "cooling"}.get(role, "critical")
    return "critical"


def _protected_regions(
    key_faces: list[_KeyFace], mode: str | None, unit_scale: float
) -> list[dict[str, Any]]:
    """每个关键面一个球形保护区。子技能把"包围盒包含球心"的面视为受保护，所以小球只命中关键面自身。"""
    regions: list[dict[str, Any]] = []
    seen: set[int] = set()
    for face in key_faces:
        if face.face_id in seen:
            continue
        seen.add(face.face_id)
        radius = max(
            _PROTECT_RADIUS_FLOOR_UM * unit_scale,
            _PROTECT_RADIUS_AREA_FACTOR * math.sqrt(face.area / math.pi),
        )
        regions.append(
            {
                "name": f"auto_{face.role}_{_NAME_SAFE.sub('_', face.selector)}_{face.face_id}",
                "kind": _region_kind(face.role, mode),
                "sphere": {
                    "center": [face.centroid[0], face.centroid[1], face.centroid[2]],
                    "radius": radius,
                },
            }
        )
    return regions


def _merged_config(
    user_config: dict[str, Any], regions: list[dict[str, Any]]
) -> tuple[dict[str, Any], list[str]]:
    """用户配置原样保留，自动保护区追加在后；同名时给自动区加序号而不是覆盖用户区。"""
    merged = dict(user_config)
    if "protected_regions" in merged and not isinstance(merged["protected_regions"], list):
        raise ValueError("几何前处理配置的 protected_regions 必须是数组")
    existing = list(merged.get("protected_regions") or [])
    names = {str(region["name"]) for region in existing if isinstance(region, dict) and "name" in region}
    warnings: list[str] = []
    appended: list[dict[str, Any]] = []
    for region in regions:
        final_name = region["name"]
        suffix = 2
        while final_name in names:
            final_name = f"{region['name']}_{suffix}"
            suffix += 1
        if final_name != region["name"]:
            warnings.append(
                f"自动保护区 {region['name']!r} 与配置中已有保护区同名，已改名为 {final_name!r}"
            )
        names.add(final_name)
        appended.append({**region, "name": final_name})
    merged["protected_regions"] = existing + appended
    return merged, warnings


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}_", suffix=".tmp", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass


def _distance(first: tuple[float, float, float], second: tuple[float, float, float]) -> float:
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(first, second)))


def _bucket(centroid: tuple[float, float, float], scale: float) -> tuple[int, int, int]:
    return (
        int(math.floor(centroid[0] / scale)),
        int(math.floor(centroid[1] / scale)),
        int(math.floor(centroid[2] / scale)),
    )


def _face_mapping(
    old: dict[int, dict[str, Any]],
    new: dict[int, dict[str, Any]],
    *,
    tolerance: float,
) -> dict[int, tuple[str, int | None]]:
    """按"质心 + 面积"给每个旧面找新面：unique / lost / ambiguous / merged。"""
    scale = max(tolerance, 1e-12)
    buckets: dict[tuple[int, int, int], list[int]] = {}
    for new_id, record in new.items():
        buckets.setdefault(_bucket(record["centroid"], scale), []).append(new_id)
    candidates: dict[int, list[int]] = {}
    for old_id, record in old.items():
        bx, by, bz = _bucket(record["centroid"], scale)
        found: list[int] = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for new_id in buckets.get((bx + dx, by + dy, bz + dz), ()):
                        candidate = new[new_id]
                        if (
                            _distance(candidate["centroid"], record["centroid"]) <= tolerance
                            and abs(candidate["area"] - record["area"])
                            <= _AREA_TOLERANCE_REL * record["area"]
                        ):
                            found.append(new_id)
        candidates[old_id] = sorted(found)
    claimed: dict[int, int] = {}
    for found in candidates.values():
        if len(found) == 1:
            claimed[found[0]] = claimed.get(found[0], 0) + 1
    mapping: dict[int, tuple[str, int | None]] = {}
    for old_id, found in candidates.items():
        if len(found) == 1:
            mapping[old_id] = ("merged", None) if claimed[found[0]] > 1 else ("unique", found[0])
        else:
            mapping[old_id] = ("lost", None) if not found else ("ambiguous", None)
    return mapping


_STATUS_TEXT = {
    "lost": "在优化后的模型里找不到质心 / 面积一致的面（被删除或被改变）",
    "ambiguous": "在优化后的模型里有多个面同时匹配，不能确定对应关系",
    "merged": "与其它旧面共同对应到同一个新面（被合并）",
}


def _remap_selectors(
    case: CaseSpec,
    old_inventory: dict[str, Any],
    new_inventory: dict[str, Any],
    mapping: dict[int, tuple[str, int | None]],
    referenced: set[str],
) -> tuple[dict[str, list[int]], list[dict[str, Any]], list[str], list[str]]:
    """返回 (face_ids 规则的新 ID, 逐选择器报告, 失败的被引用选择器, 警告)。"""
    updated: dict[str, list[int]] = {}
    report: list[dict[str, Any]] = []
    failed: list[str] = []
    warnings: list[str] = []
    volumes_before = _body_volumes(old_inventory)
    volumes_after = _body_volumes(new_inventory)

    def settle(entry: dict[str, Any], status: str) -> None:
        entry["status"] = status
        if status == "failed":
            failed.append(entry["selector"])
        elif status == "kept_unreferenced":
            warnings.append(
                f"未被任何字段引用的 selection_rules {entry['selector']!r} 在优化后无法对应，已原样保留；"
                "如需使用请重新确认面 ID"
            )

    for selector, rule in case.selection_rules.items():
        is_referenced = selector in referenced
        entry: dict[str, Any] = {
            "selector": selector,
            "mode": rule.mode,
            "referenced": is_referenced,
            "old_face_ids": None,
            "new_face_ids": None,
        }
        if isinstance(rule, FaceIdsRule):
            entry["old_face_ids"] = list(rule.ids)
            broken = [old_id for old_id in rule.ids if mapping[old_id][0] != "unique"]
            if broken:
                entry["detail"] = "; ".join(
                    f"face {old_id}: {_STATUS_TEXT[mapping[old_id][0]]}" for old_id in broken
                )
                settle(entry, "failed" if is_referenced else "kept_unreferenced")
            else:
                new_ids = [int(mapping[old_id][1]) for old_id in rule.ids]
                entry["new_face_ids"] = list(new_ids)
                if new_ids == list(rule.ids):
                    entry["status"] = "verified"
                else:
                    entry["status"] = "remapped"
                    updated[selector] = new_ids
            report.append(entry)
            continue

        is_face_rule = isinstance(rule, BodyExtremeCentroidRule)
        resolver = resolve_face_selector if is_face_rule else resolve_body_selector
        try:
            old_ids, _audit = resolver(case, selector, old_inventory)
            new_ids, _audit = resolver(case, selector, new_inventory)
        except ValueError as exc:
            entry["detail"] = f"规则在优化后的模型上无法重新解析: {exc}"
            settle(entry, "failed" if is_referenced else "kept_unreferenced")
            report.append(entry)
            continue
        if is_face_rule:
            entry["old_face_ids"] = sorted(old_ids)
            entry["new_face_ids"] = sorted(new_ids)
            broken = [old_id for old_id in old_ids if mapping[old_id][0] != "unique"]
            expected = {mapping[old_id][1] for old_id in old_ids if mapping[old_id][0] == "unique"}
            if broken:
                entry["detail"] = "; ".join(
                    f"face {old_id}: {_STATUS_TEXT[mapping[old_id][0]]}" for old_id in broken
                )
                settle(entry, "failed" if is_referenced else "kept_unreferenced")
            elif set(new_ids) != expected:
                entry["detail"] = (
                    f"规则在优化后的模型上选出了不同的面: 原面对应 {sorted(expected)}，现在选出 {sorted(new_ids)}"
                )
                settle(entry, "failed" if is_referenced else "kept_unreferenced")
            else:
                entry["status"] = "verified"
        else:
            entry["new_face_ids"] = sorted(new_ids)
            if sorted(old_ids) != sorted(new_ids):
                entry["detail"] = f"规则解析到的实体发生变化: {sorted(old_ids)} -> {sorted(new_ids)}"
                settle(entry, "failed" if is_referenced else "kept_unreferenced")
            else:
                entry["status"] = "verified"
                changes = []
                for body_index in sorted(new_ids):
                    before = volumes_before.get(body_index)
                    after = volumes_after.get(body_index)
                    if before and after is not None and before > 0.0:
                        changes.append(f"body {body_index} 体积变化 {(after - before) / before:+.3%}")
                if changes:
                    entry["detail"] = "；".join(changes)
        report.append(entry)
    return updated, report, failed, warnings


def _remap_bolt_faces(
    case: CaseSpec, mapping: dict[int, tuple[str, int | None]]
) -> tuple[dict[int, tuple[list[int], list[int]]], list[str]]:
    """螺栓手工指定的孔面按同一映射改写；任一侧对应不上就报告该螺栓。"""
    updates: dict[int, tuple[list[int], list[int]]] = {}
    failed: list[str] = []
    for index, bolt in enumerate(case.bolts):
        if bolt.reference_face_ids is None or bolt.mobile_face_ids is None:
            continue
        sides = {
            "reference_face_ids": int(bolt.reference_face_ids[0]),
            "mobile_face_ids": int(bolt.mobile_face_ids[0]),
        }
        broken = [
            f"{label} face {face_id}: {_STATUS_TEXT[mapping[face_id][0]]}"
            for label, face_id in sides.items()
            if mapping[face_id][0] != "unique"
        ]
        if broken:
            failed.append(f"螺栓 {bolt.id!r} 手工指定孔面无法对应（{'；'.join(broken)}）")
            continue
        updates[index] = (
            [int(mapping[sides["reference_face_ids"]][1])],
            [int(mapping[sides["mobile_face_ids"]][1])],
        )
    return updates, failed


def _derived_case_data(
    case: CaseSpec,
    *,
    model_file: str,
    geometry_block: dict[str, Any],
    face_id_updates: dict[str, list[int]] | None = None,
    bolt_face_updates: dict[int, tuple[list[int], list[int]]] | None = None,
) -> dict[str, Any]:
    data = case.model_dump(mode="json")
    data["model"]["file"] = model_file
    data["geometry_optimization"] = dict(geometry_block)
    for selector, ids in (face_id_updates or {}).items():
        data["selection_rules"][selector]["ids"] = list(ids)
    for index, (reference_ids, mobile_ids) in (bolt_face_updates or {}).items():
        data["bolts"][index]["reference_face_ids"] = reference_ids
        data["bolts"][index]["mobile_face_ids"] = mobile_ids
    return data


def _write_derived_case(path: Path, data: dict[str, Any], source_case: Path) -> CaseSpec:
    """写出派生 case 并重新按契约校验；契约不通过说明重映射结果本身不合法。"""
    try:
        derived = CaseSpec.model_validate(data)
    except ValueError as exc:
        raise ValueError(f"派生 case 未通过契约校验: {exc}") from exc
    body = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False, width=120)
    header = (
        f"# 由 cae_auto.cli prepare-case 生成（cae_auto {__version__}），请勿手工修改；"
        f"源 case: {source_case}\n"
    )
    _write_text_atomic(path, header + body)
    return derived


def _mark_derived_case_unusable(path: Path, data: dict[str, Any], source_case: Path) -> None:
    """失败时把派生 case 的决定改回 ask，让 run-case 继续拒绝它，避免被误用。"""
    if not path.is_file():
        return
    unusable = json.loads(json.dumps(data))
    unusable["geometry_optimization"]["decision"] = "ask"
    try:
        _write_derived_case(path, unusable, source_case)
    except (ValueError, OSError):
        pass


def _source_inventory(
    source_case: Path,
    source_model: Path,
    inventory_path: Path | None,
    *,
    run_id: str,
    run_root: Path,
    source_sha: str,
    inventory_runner: InventoryRunner,
) -> tuple[dict[str, Any], Path, bool]:
    """复用与源模型指纹一致的 inventory；没有就自动生成一份。"""
    target = inventory_path or (source_case.parent / INVENTORY_NAME)
    generated = False
    if not target.is_file():
        inventory_runner(
            source_case,
            run_id=f"{run_id}_source",
            output_path=inventory_path,
            run_root=run_root,
        )
        generated = True
    data = _read_inventory(target)
    if data.get("model_sha256") != source_sha:
        raise ValueError(
            f"源模型的 inventory 与模型指纹不一致（{target}）；请先对源模型重新运行 inventory。"
            "几何前处理需要与当前模型一致的盘点来定位关键面"
        )
    return data, target, generated


def prepare_case(
    case_path: str | Path,
    *,
    run_id: str,
    decision: str | None = None,
    mode: str | None = None,
    config_path: str | Path | None = None,
    inventory_path: str | Path | None = None,
    run_root: str | Path = DEFAULT_RUN_ROOT,
    timeout_s: int = 300,
    inventory_runner: InventoryRunner | None = None,
    optimizer: Optimizer | None = None,
    match_tolerance: float | None = None,
) -> CasePreparationOutcome:
    """执行几何前处理决定并写出派生 case；详见模块文档。"""
    if not _PREPARE_RUN_ID.match(run_id):
        raise ValueError("run_id 必须匹配 [A-Za-z0-9][A-Za-z0-9_.-]{0,31}")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
        raise ValueError(f"timeout_s 必须为正整数，收到 {timeout_s!r}")
    source_case = Path(case_path).expanduser().resolve()
    if not source_case.is_file():
        raise FileNotFoundError(f"case 文件不存在: {source_case}")
    case_bytes = source_case.read_bytes()
    bundle = load_case_file(source_case)
    case = bundle.case
    if source_case.read_bytes() != case_bytes:
        raise RuntimeError("case 文件在读取期间被修改；请重新运行")
    source_model = bundle.model_path.resolve()
    source_sha = sha256_file(source_model)

    effective_decision, assumptions = _resolve_decision(case, decision)
    declared = case.geometry_optimization.decision if case.geometry_optimization is not None else "skip"
    run_root_path = Path(run_root).expanduser().resolve()
    run_dir = (run_root_path / case.case_id / f"prepare_{run_id}").resolve()
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII 路径: {run_dir}")
    if run_dir.exists():
        raise FileExistsError(f"拒绝复用已有运行目录: {run_dir}")
    warnings: list[str] = []
    common: dict[str, Any] = {
        "decision": effective_decision,
        "declared_decision": declared,
        "case_id": case.case_id,
        "source_case": str(source_case),
        "source_model": str(source_model),
        "source_model_sha256": source_sha,
        "run_dir": str(run_dir),
        "recommended_mode": recommended_geometry_mode(case),
        "assumptions": tuple(assumptions),
    }
    prepared_case_path = run_dir / PREPARED_CASE_NAME
    explicit_inventory = Path(inventory_path).expanduser().resolve() if inventory_path else None

    if effective_decision == "skip":
        # 不优化：只固化决定、把模型与配置路径绝对化；已有且指纹一致的 inventory 一并带到派生目录。
        block: dict[str, Any] = {
            "decision": "skip",
            "mode": case.geometry_optimization.mode if case.geometry_optimization is not None else None,
            "config": None,
            "source_model_sha256": source_sha,
            "prepared_model_sha256": source_sha,
        }
        if case.geometry_optimization is not None and case.geometry_optimization.config:
            raw = Path(case.geometry_optimization.config).expanduser()
            block["config"] = str(raw if raw.is_absolute() else (source_case.parent / raw).resolve())
        run_dir.mkdir(parents=True, exist_ok=False)
        inventory_copied: str | None = None
        existing = explicit_inventory or (source_case.parent / INVENTORY_NAME)
        if existing.is_file():
            data: dict[str, Any] | None
            try:
                data = _read_inventory(existing)
            except ValueError:
                data = None
            if data is not None and data.get("model_sha256") == source_sha:
                atomic_write_json(run_dir / INVENTORY_NAME, data)
                inventory_copied = str(run_dir / INVENTORY_NAME)
            else:
                warnings.append(f"已有 inventory 与源模型指纹不一致或无法读取，未带入派生目录: {existing}")
        _write_derived_case(
            prepared_case_path,
            _derived_case_data(case, model_file=str(source_model), geometry_block=block),
            source_case,
        )
        return CasePreparationOutcome(
            status="succeeded",
            model_used=str(source_model),
            model_used_sha256=source_sha,
            prepared_case=str(prepared_case_path),
            inventory_path=inventory_copied,
            config=block["config"],
            warnings=tuple(warnings),
            **common,
        )

    # ---- optimize：先做完所有离线预检，再创建运行目录 ----
    runner: InventoryRunner = inventory_runner or run_inventory_for_case
    run_optimizer: Optimizer = optimizer or optimize_geometry_file
    if source_model.suffix.lower() not in _STEP_SUFFIXES:
        raise ValueError(
            f"几何前处理只支持 STEP 模型（.step/.stp），收到 {source_model.name}；请先导出 STEP"
        )
    resolved_mode, resolved_config = _resolve_mode_and_config(
        source_case.parent, case, mode, config_path
    )
    tolerance = match_tolerance if match_tolerance is not None else _MATCH_TOLERANCE_UM * _unit_scale(case)
    if (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or not math.isfinite(tolerance)
        or tolerance <= 0.0
    ):
        raise ValueError(f"match_tolerance 必须为有限正数，收到 {match_tolerance!r}")
    tolerance = float(tolerance)

    source_inv, source_inv_path, generated = _source_inventory(
        source_case,
        source_model,
        explicit_inventory,
        run_id=run_id,
        run_root=run_root_path,
        source_sha=source_sha,
        inventory_runner=runner,
    )
    faces_before = _face_records(source_inv, "源模型 inventory")
    try:
        key_faces, body_targets = _collect_key_faces(case, source_inv, faces_before)
    except ValueError as exc:
        raise ValueError(
            f"{exc}。源模型的 inventory 位于 {source_inv_path}；请据其填好全部面选择器后重试"
        ) from exc

    user_config = _load_user_config(resolved_config)
    mode_name = resolved_mode
    if mode_name is None:
        raw_mode = user_config.get("mode")
        mode_name = (
            _MODE_ALIASES.get(str(raw_mode).strip().lower().replace(" ", "-")) if raw_mode else "structural"
        )
    regions = _protected_regions(key_faces, mode_name, _unit_scale(case))
    merged, merge_warnings = _merged_config(user_config, regions)
    warnings.extend(merge_warnings)
    if mode_name == "structural" and regions:
        warnings.append(
            "structural 模式存在保护区，子技能的 small_holes / small_bosses 删除已启用；"
            "仅自动保护区覆盖的关键面保证不被删除"
        )

    run_dir.mkdir(parents=True, exist_ok=False)
    effective_config_path = run_dir / CONFIG_NAME
    _write_text_atomic(
        effective_config_path,
        "# prepare-case 合并后的几何前处理配置：用户配置 + 自动生成的关键面保护区\n"
        + yaml.safe_dump(merged, allow_unicode=True, sort_keys=False, default_flow_style=False, width=120),
    )
    optimized_model = run_dir / f"{OPTIMIZED_STEM}{source_model.suffix.lower()}"
    optimization = run_optimizer(
        source_model,
        optimized_model,
        mode=resolved_mode,
        config_path=effective_config_path,
        timeout_s=timeout_s,
    )
    optimized_sha = sha256_file(optimized_model)

    def geometry_block() -> dict[str, Any]:
        return {
            "decision": "optimize",
            "mode": optimization.mode,
            "config": str(effective_config_path),
            "source_model_sha256": source_sha,
            "prepared_model_sha256": optimized_sha,
        }

    # 先写出只换了模型的派生 case，以便对优化后的模型重新盘点；此后任何失败都要把它标记为不可用。
    staging = _derived_case_data(
        case, model_file=str(optimized_model), geometry_block=geometry_block()
    )
    _write_derived_case(prepared_case_path, staging, source_case)
    try:
        new_inventory_path = runner(
            prepared_case_path,
            run_id=f"{run_id}_prepared",
            output_path=run_dir / INVENTORY_NAME,
            run_root=run_root_path,
        )
        new_inventory = _read_inventory(new_inventory_path)
        if new_inventory.get("model_sha256") != optimized_sha:
            raise RuntimeError(
                "优化后模型的 inventory 指纹与优化模型不一致；拒绝继续，请重新运行 prepare-case"
            )
        faces_after = _face_records(new_inventory, "优化后模型 inventory")
        mapping = _face_mapping(faces_before, faces_after, tolerance=tolerance)
        face_updates, remap_report, failed_selectors, remap_warnings = _remap_selectors(
            case, source_inv, new_inventory, mapping, _referenced_selectors(case)
        )
        warnings.extend(remap_warnings)
        bolt_updates, bolt_failures = _remap_bolt_faces(case, mapping)

        problems: list[str] = []
        if failed_selectors:
            details = "; ".join(
                f"{entry['selector']}: {entry.get('detail', '')}"
                for entry in remap_report
                if entry.get("status") == "failed"
            )
            problems.append(f"选择器在优化后的模型上失效: {details}")
        problems.extend(bolt_failures)
        derived_case: CaseSpec | None = None
        if not problems:
            try:
                derived_case = _write_derived_case(
                    prepared_case_path,
                    _derived_case_data(
                        case,
                        model_file=str(optimized_model),
                        geometry_block=geometry_block(),
                        face_id_updates=face_updates,
                        bolt_face_updates=bolt_updates,
                    ),
                    source_case,
                )
            except ValueError as exc:
                problems.append(str(exc))
        if derived_case is not None and case.bolts:
            try:
                build_bolt_connection_from_case(derived_case, new_inventory)
            except ValueError as exc:
                problems.append(f"优化后螺栓孔面无法匹配: {exc}")

        payload: dict[str, Any] = {
            **common,
            "model_used": str(optimized_model),
            "model_used_sha256": optimized_sha,
            "prepared_case": str(prepared_case_path),
            "mode": optimization.mode,
            "config": str(resolved_config) if resolved_config else None,
            "effective_config": str(effective_config_path),
            "inventory_path": str(new_inventory_path),
            "source_inventory_generated": generated,
            "protected_regions": tuple(regions),
            "unprotected_body_targets": body_targets,
            "optimization": (
                optimization.to_dict() if hasattr(optimization, "to_dict") else dict(optimization)
            ),
            "selector_remap": tuple(remap_report),
            "failed_selectors": tuple(failed_selectors),
            "warnings": tuple(warnings),
        }
        if problems:
            _mark_derived_case_unusable(prepared_case_path, staging, source_case)
            payload["status"] = "failed"
            payload["error"] = (
                "几何前处理已执行，但结果不能用于后续求解（派生 case 已标记为不可用）: "
                + "；".join(problems)
            )
        else:
            payload["status"] = "succeeded"
        outcome = CasePreparationOutcome(**payload)
        atomic_write_json(run_dir / RESULT_NAME, outcome.to_dict())
        return outcome
    except BaseException:
        _mark_derived_case_unusable(prepared_case_path, staging, source_case)
        raise
