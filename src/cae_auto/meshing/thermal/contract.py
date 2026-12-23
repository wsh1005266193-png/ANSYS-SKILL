"""Thermal mesh specs: one command, two independent branches (solid / fluid).

``kind: thermal`` plus explicit ``medium`` selects the branch. Only the solid
branch is in scope for this version: a Mechanical thermal mesh contract with
its own defaults and quality gates (thermal.solid); it does not import
anything from the structural module. ``medium: fluid`` (Fluent Meshing for
CFD / conjugate heat transfer) is explicitly rejected as reserved/out of scope.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ..backends.mechanical_mesh import BodyMethodPlan, ELEMENT_ORDERS, RefinementPlan
from ..common.defaults import thermal_solid_defaults
from ..common.geometry import validate_raw_length_unit
from ..common.methods import parse_methods
from ..common.selectors import validate_face_selectors
from ..common.quality import merge_quality_gates
from ..common.run_support import validate_case_id
from ..common.yaml_io import load_yaml_mapping

_SOLID_ALLOWED_KEYS = {
    "schema_version",
    "kind",
    "medium",
    "case_id",
    "model",
    "inventory",
    "global_size_mm",
    "growth_rate",
    "curvature_normal_angle_deg",
    "capture_curvature",
    "element_order",
    "quality_plots",
    "size_strategy",
    "method",
    "methods",
    "gate_mode",
    "use_adaptive_sizing",
    "mesh_optimization",
    "target_quality",
    "auto_refine",
    "face_selectors",
    "refinements",
    "quality_gates",
    "refinement_factor",
    "raw_length_unit",
    "allow_unverified_inventory",
}
_SOLID_REQUIRED_KEYS = {"schema_version", "kind", "medium", "case_id", "model"}


@dataclass(frozen=True)
class ThermalSolidMeshSpec:
    schema_version: str
    kind: str
    medium: str
    case_id: str
    source_path: Path
    model_path: Path
    inventory_path: Path | None
    global_size_mm: float | None
    growth_rate: float
    curvature_normal_angle_deg: float
    capture_curvature: bool
    element_order: str
    refinements: tuple[RefinementPlan, ...]
    quality_gates: dict[str, Any]
    refinement_factor: float
    raw_length_unit: str = "mm"
    allow_unverified_inventory: bool = False
    quality_plots: str = "primary"
    size_strategy: str = "legacy"
    method: str = "program_controlled"
    methods: tuple[BodyMethodPlan, ...] = ()
    gate_mode: str = "strict"
    use_adaptive_sizing: bool = False
    mesh_optimization: bool = False
    target_quality: float | None = None
    auto_refine: bool = False
    face_selectors: tuple[dict, ...] = ()


def _num(value: Any, label: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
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


def _parse_refinements(raw: Any) -> tuple[RefinementPlan, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError("refinements 必须是列表")
    if len(raw) > 200:
        raise ValueError("refinements 条目过多（>200）")
    result: list[RefinementPlan] = []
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
        size = _num(item["size_mm"], f"{label}.size_mm", minimum=1e-9)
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
            plan = RefinementPlan(kind="body", size_mm=size, behavior=behavior, body_indices=tuple(indices))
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
            plan = RefinementPlan(kind="face", size_mm=size, behavior=behavior, face_ids=tuple(faces))
        plan.validate()
        result.append(plan)
    return tuple(result)


def _load_thermal_solid(path: str | Path, *, defaults: Mapping[str, Any] | None = None) -> ThermalSolidMeshSpec:
    source = Path(path).expanduser().resolve()
    raw = load_yaml_mapping(source, label="thermal mesh spec")
    return _parse_thermal_solid(raw, source, defaults=defaults)


def _parse_thermal_solid(
    raw: Mapping[str, Any], source: Path, *, defaults: Mapping[str, Any] | None = None
) -> ThermalSolidMeshSpec:
    missing = sorted(_SOLID_REQUIRED_KEYS - set(raw))
    extra = sorted(set(raw) - _SOLID_ALLOWED_KEYS)
    if missing:
        raise ValueError(f"thermal mesh spec 缺少必需键: {missing}")
    if extra:
        raise ValueError(f"thermal mesh spec 含未知键: {extra}；允许键 {sorted(_SOLID_ALLOWED_KEYS)}")
    if raw.get("kind") != "thermal":
        raise ValueError(f"kind 必须为 'thermal'，实际 {raw.get('kind')!r}")
    if raw.get("medium") != "solid":
        raise ValueError(f"internal: _parse_thermal_solid 收到 medium={raw.get('medium')!r}")
    if raw.get("schema_version") != "1.0":
        raise ValueError(f"schema_version 必须为 '1.0'，实际 {raw.get('schema_version')!r}")
    case_id = raw["case_id"]
    if not isinstance(case_id, str):
        raise ValueError("case_id 必须是字符串")
    validate_case_id(case_id)
    cfg = copy.deepcopy(dict(defaults)) if defaults is not None else thermal_solid_defaults()
    model_value = raw["model"]
    if not isinstance(model_value, str) or not model_value.strip():
        raise ValueError("model 必须是非空路径字符串")
    model_candidate = Path(model_value).expanduser()
    model_path = (source.parent / model_candidate).resolve() if not model_candidate.is_absolute() else model_candidate.resolve()
    if not model_path.is_file():
        raise FileNotFoundError(f"model 不存在: {model_path}")

    raw_size = raw.get("global_size_mm", "auto")
    if raw_size is None or (isinstance(raw_size, str) and raw_size.strip().lower() == "auto"):
        global_size_mm: float | None = None
    elif isinstance(raw_size, str):
        raise ValueError(f"global_size_mm 只能是数值或 'auto'，实际 {raw_size!r}")
    else:
        global_size_mm = _num(raw_size, "global_size_mm", minimum=1e-9)

    inventory_value = raw.get("inventory")
    inventory_path: Path | None
    if inventory_value is None:
        if global_size_mm is None:
            candidate = (source.parent / "observed_inventory.json").resolve()
            if not candidate.is_file():
                raise ValueError(
                    "global_size_mm=auto 需要几何盘点: 请在 spec 中给出 inventory 路径，或在 spec 同目录放置 observed_inventory.json，或直接给出 global_size_mm"
                )
            inventory_path = candidate
        else:
            inventory_path = None
    else:
        if not isinstance(inventory_value, str) or not inventory_value.strip():
            raise ValueError("inventory 必须是非空路径字符串或省略")
        candidate = Path(inventory_value).expanduser()
        inventory_path = (source.parent / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
        if not inventory_path.is_file():
            raise FileNotFoundError(f"inventory 不存在: {inventory_path}")

    growth_rate = _num(raw.get("growth_rate", cfg["growth_rate"]), "growth_rate", minimum=1.0, maximum=5.0)
    curvature_angle = _num(
        raw.get("curvature_normal_angle_deg", cfg["curvature_normal_angle_deg"]),
        "curvature_normal_angle_deg",
        minimum=1.0,
        maximum=179.0,
    )
    capture_curvature = raw.get("capture_curvature", cfg.get("capture_curvature", True))
    if not isinstance(capture_curvature, bool):
        raise ValueError("capture_curvature 必须是布尔值 true/false")
    element_order = raw.get("element_order", cfg["element_order"])
    if element_order not in ELEMENT_ORDERS:
        raise ValueError(f"element_order 必须是 {list(ELEMENT_ORDERS)} 之一，实际 {element_order!r}")
    quality_plots = raw.get("quality_plots", cfg.get("quality_plots", "primary"))
    if quality_plots not in ("primary", "all", "none"):
        raise ValueError(f"quality_plots 必须是 'primary' | 'all' | 'none'，实际 {quality_plots!r}")
    size_strategy = raw.get("size_strategy", cfg.get("size_strategy", "legacy"))
    if size_strategy not in ("legacy", "auto_v2"):
        raise ValueError(f"size_strategy 必须是 'legacy' | 'auto_v2'，实际 {size_strategy!r}")
    method = raw.get("method", cfg.get("mesh_method", "program_controlled"))
    if method not in ("program_controlled", "automatic", "sweep", "hex_dominant", "multi_zone", "tetra_patch_conforming", "tetra_patch_independent"):
        raise ValueError(f"method 非法: {method!r}")
    raw_methods = parse_methods(raw.get("methods"), label="methods")
    methods = tuple(BodyMethodPlan(method=item["method"], body_indices=tuple(item["body_indices"])) for item in raw_methods)
    for item in methods:
        item.validate()
    gate_mode = raw.get("gate_mode", cfg.get("gate_mode", "strict"))
    if gate_mode not in ("strict", "balanced"):
        raise ValueError(f"gate_mode 必须是 'strict' | 'balanced'，实际 {gate_mode!r}")
    use_adaptive_sizing = raw.get("use_adaptive_sizing", cfg.get("use_adaptive_sizing", False))
    if not isinstance(use_adaptive_sizing, bool):
        raise ValueError("use_adaptive_sizing 必须是布尔值 true/false")
    mesh_optimization = raw.get("mesh_optimization", False)
    if not isinstance(mesh_optimization, bool):
        raise ValueError("mesh_optimization 必须是布尔值 true/false")
    raw_target_quality = raw.get("target_quality")
    target_quality = None
    if raw_target_quality is not None:
        target_quality = _num(raw_target_quality, "target_quality", minimum=1e-9, maximum=1.0)
        if target_quality <= 0.0:
            raise ValueError(f"target_quality 必须 > 0，实际 {raw_target_quality!r}")
    auto_refine = raw.get("auto_refine", False)
    if not isinstance(auto_refine, bool):
        raise ValueError("auto_refine 必须是布尔值 true/false")
    face_selectors = tuple(validate_face_selectors(raw.get("face_selectors")))
    if (auto_refine or face_selectors) and inventory_path is None:
        raise ValueError("给出 auto_refine/face_selectors 时必须同时提供 inventory")
    quality_gates = merge_quality_gates(cfg["quality_gates"], raw.get("quality_gates"))
    refinement_factor = _num(
        raw.get("refinement_factor", cfg["refinement_factor"]),
        "refinement_factor",
        minimum=1.05,
        maximum=3.0,
    )
    refinements = _parse_refinements(raw.get("refinements"))
    if refinements and inventory_path is None:
        raise ValueError("给出 refinements 时必须同时提供 inventory（用于预检 body 范围与 face id 是否属于当前盘点）")
    raw_length_unit = validate_raw_length_unit(raw.get("raw_length_unit", "mm"))
    allow_unverified_inventory = raw.get("allow_unverified_inventory", False)
    if not isinstance(allow_unverified_inventory, bool):
        raise ValueError("allow_unverified_inventory 必须是布尔值 true/false")

    return ThermalSolidMeshSpec(
        schema_version="1.0",
        kind="thermal",
        medium="solid",
        case_id=case_id,
        source_path=source,
        model_path=model_path,
        inventory_path=inventory_path,
        global_size_mm=global_size_mm,
        growth_rate=growth_rate,
        curvature_normal_angle_deg=curvature_angle,
        capture_curvature=capture_curvature,
        element_order=str(element_order),
        refinements=refinements,
        quality_gates=quality_gates,
        refinement_factor=refinement_factor,
        raw_length_unit=raw_length_unit,
        allow_unverified_inventory=allow_unverified_inventory,
        quality_plots=str(quality_plots),
        size_strategy=str(size_strategy),
        method=str(method),
        methods=methods,
        gate_mode=str(gate_mode),
        use_adaptive_sizing=use_adaptive_sizing,
        mesh_optimization=mesh_optimization,
        target_quality=target_quality,
        auto_refine=auto_refine,
        face_selectors=face_selectors,
    )


def load_thermal_spec(path: str | Path, *, defaults: Mapping[str, Any] | None = None) -> ThermalSolidMeshSpec:
    """Load a thermal mesh spec. Only the solid-conduction branch is in scope.

    ``medium: fluid`` (Fluent Meshing for CFD / conjugate heat transfer) is a
    reserved value: the user's current scope is steady/transient thermal and
    structural work on solid parts (thin thermal pads/greases/potting modeled
    as solid layers or contact resistance), which does not need a fluid mesh.
    """
    source = Path(path).expanduser().resolve()
    raw = load_yaml_mapping(source, label="thermal mesh spec")
    medium = raw.get("medium")
    if medium == "solid":
        return _parse_thermal_solid(raw, source, defaults=defaults)
    if medium == "fluid":
        raise ValueError(
            "medium: fluid（Fluent 流体/共轭传热网格）是预留值，当前网格能力不包含该分支；"
            "本版 mesh-thermal 只支持 medium: solid（Mechanical 固体导热/热应力前处理）。"
        )
    raise ValueError(f"thermal mesh spec 必须显式给出 medium: 'solid'（当前仅支持固体分支），实际 {medium!r}")
