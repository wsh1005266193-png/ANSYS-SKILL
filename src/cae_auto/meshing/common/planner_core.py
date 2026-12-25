"""Shared mechanical planning skeleton: spec + optional inventory -> mesh plan.

The structural and solid-thermal planners apply the same sizing, inventory
binding, refinement/method preflight, candidate generation and audit schema.
Only domain metadata (domain token, Mechanical template, autosizing domain)
differs; backend plan classes are injected as factories so ``common`` never
imports ``backends``.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, replace
from typing import Any, Callable, Mapping

from .autosizing import suggest_refinements
from .geometry import (
    BBOX_LIMITATION_NOTE,
    check_inventory_model_binding,
    file_sha256,
    summarize_inventory,
    validate_refinements_against_inventory,
)
from .methods import validate_methods_against_inventory
from .quality import QUALITY_METRICS, validate_quality_gates
from .selectors import resolve_face_selectors
from .sizing import (
    derive_base_global_size_mm,
    explicit_size_rationale,
    scale_sizes_for_level,
    validate_level,
)
from .sizing_v2 import derive_base_global_size_mm_v2


@dataclass(frozen=True)
class PlannerDomainMeta:
    domain: str
    template: str
    autosizing_domain: str


def build_mechanical_plan(
    spec: Any,
    *,
    level: str,
    defaults: Mapping[str, Any],
    inventory: Mapping[str, Any] | None = None,
    meta: PlannerDomainMeta,
    plan_factory: Callable[..., Any],
    refinement_factory: Callable[..., Any],
) -> tuple[Any, dict[str, Any]]:
    """Resolve one level of a mechanical mesh study. Pure; no I/O."""
    validate_level(level)
    domain_token = meta.autosizing_domain
    cfg = copy.deepcopy(dict(defaults))
    validate_quality_gates(spec.quality_gates)
    summary = None
    binding: dict[str, Any] | None = None
    if inventory is not None:
        validate_refinements_against_inventory(spec.refinements, inventory)
        validate_methods_against_inventory(spec.methods, inventory)
        summary = summarize_inventory(inventory, raw_length_unit=spec.raw_length_unit)
        binding = check_inventory_model_binding(inventory, file_sha256(spec.model_path))
        if not binding["verified"] and not spec.allow_unverified_inventory:
            raise ValueError(
                "inventory 未与模型完成 SHA-256 指纹绑定（inventory 缺少 model_sha256 字段）："
                "请用当前 `inventory` 命令对当前模型重新盘点（输出会写入 model_sha256），"
                "或在 spec 中显式设置 allow_unverified_inventory: true 以接受未绑定风险"
            )

    if spec.global_size_mm is None:
        if summary is None:
            raise ValueError("global_size_mm=auto 需要 inventory；请在 spec 给出 inventory 或显式 global_size_mm")
        if spec.size_strategy == "auto_v2":
            base_global, base_rationale = derive_base_global_size_mm_v2(
                inventory,
                cfg["auto_size"],
                raw_length_unit=spec.raw_length_unit,
                node_budget=int(cfg["node_budget"]),
            )
        else:
            base_global, base_rationale = derive_base_global_size_mm(summary, cfg["auto_size"])
    else:
        base_global = spec.global_size_mm
        base_rationale = explicit_size_rationale(base_global)
        if summary is not None:
            base_rationale["geometry"] = summary.to_dict()

    sizing_v2_suggestion: dict[str, Any] | None = None
    if inventory is not None:
        try:
            _v2_size, sizing_v2_suggestion = derive_base_global_size_mm_v2(
                inventory,
                cfg["auto_size"],
                raw_length_unit=spec.raw_length_unit,
                node_budget=int(cfg["node_budget"]),
            )
            sizing_v2_suggestion["suggested_medium_size_mm"] = _v2_size
        except Exception as exc:  # suggestion only: never change default behavior
            sizing_v2_suggestion = {"error": f"{type(exc).__name__}: {exc}"}

    auto_refine_suggestions = None
    face_selector_resolution = None
    candidate_refinements: list[Any] = []
    if inventory is not None:
        try:
            auto_refine_suggestions = suggest_refinements(
                inventory,
                base_global_mm=base_global,
                raw_length_unit=spec.raw_length_unit,
                domain=domain_token,
            )
        except Exception as exc:
            auto_refine_suggestions = {"suggestions": [], "error": f"{type(exc).__name__}: {exc}"}
        try:
            face_selector_resolution = resolve_face_selectors(
                inventory, list(spec.face_selectors), raw_length_unit=spec.raw_length_unit
            )
        except Exception as exc:
            face_selector_resolution = {"rules": [], "matched_face_ids": [], "error": f"{type(exc).__name__}: {exc}"}
        used_faces = {int(fid) for item in spec.refinements for fid in item.face_ids}
        used_bodies = {int(bi) for item in spec.refinements for bi in item.body_indices}
        if face_selector_resolution and isinstance(face_selector_resolution.get("rules"), list):
            for rule_index, rule in enumerate(spec.face_selectors):
                rule_match = face_selector_resolution["rules"][rule_index] if rule_index < len(face_selector_resolution["rules"]) else {}
                matched = [int(fid) for fid in (rule_match.get("matched_face_ids") or []) if int(fid) not in used_faces]
                if not matched:
                    continue
                size_mm = rule.get("size_mm")
                size_value = float(size_mm) if size_mm is not None else float(base_global) * 0.5
                if size_value <= 0:
                    continue
                behavior = str(rule.get("behavior", "soft"))
                candidate_refinements.append(
                    refinement_factory(kind="face", size_mm=size_value, behavior=behavior, face_ids=tuple(matched))
                )
                used_faces.update(matched)
        if auto_refine_suggestions and isinstance(auto_refine_suggestions.get("suggestions"), list):
            for suggestion in auto_refine_suggestions["suggestions"]:
                if not isinstance(suggestion, Mapping):
                    continue
                size_value = suggestion.get("size_mm")
                if not isinstance(size_value, (int, float)) or size_value <= 0:
                    continue
                behavior = str(suggestion.get("behavior", "soft"))
                target = suggestion.get("target")
                if target == "body":
                    idxs = tuple(int(x) for x in (suggestion.get("body_indices") or []) if int(x) not in used_bodies)
                    if idxs:
                        candidate_refinements.append(
                            refinement_factory(kind="body", size_mm=float(size_value), behavior=behavior, body_indices=idxs)
                        )
                        used_bodies.update(idxs)
                elif target == "face":
                    fids = tuple(int(x) for x in (suggestion.get("face_ids") or []) if int(x) not in used_faces)
                    if fids:
                        candidate_refinements.append(
                            refinement_factory(kind="face", size_mm=float(size_value), behavior=behavior, face_ids=fids)
                        )
                        used_faces.update(fids)
    effective_medium_refinements = list(spec.refinements)
    if spec.auto_refine:
        effective_medium_refinements.extend(candidate_refinements)
    level_global, scaled_sizes, level_sizing_audit = scale_sizes_for_level(
        base_global,
        [item.size_mm for item in effective_medium_refinements],
        level=level,
        refinement_factor=spec.refinement_factor,
    )
    factor = level_sizing_audit["size_factor"]
    scaled_refinements = tuple(
        replace(item, size_mm=float(size))
        for item, size in zip(effective_medium_refinements, scaled_sizes)
    )
    custom_warning_thresholds: tuple[tuple[str, float], ...] = ()
    if spec.gate_mode == "balanced" and spec.quality_gates:
        custom_warning_thresholds = (
            ("ElementQuality", float(spec.quality_gates["min_element_quality"])),
            ("Skewness", float(spec.quality_gates["max_skewness"])),
            ("AspectRatio", float(spec.quality_gates["max_aspect_ratio"])),
        )
    mechanical = plan_factory(
        domain=meta.domain,
        template=meta.template,
        global_size_mm=level_global,
        growth_rate=spec.growth_rate,
        element_order=spec.element_order,
        capture_curvature=spec.capture_curvature,
        curvature_normal_angle_deg=spec.curvature_normal_angle_deg,
        refinements=scaled_refinements,
        metrics=QUALITY_METRICS,
        node_budget=int(cfg["node_budget"]),
        quality_plots=spec.quality_plots,
        method=spec.method,
        methods=spec.methods,
        body_names=tuple(summary.body_names) if summary is not None else (),
        use_adaptive_sizing=spec.use_adaptive_sizing,
        mesh_optimization=spec.mesh_optimization,
        target_quality=spec.target_quality,
        gate_mode=spec.gate_mode,
        custom_warning_thresholds=custom_warning_thresholds,
    )
    mechanical.validate()
    audit = {
        "domain": meta.domain,
        "level": level,
        "level_size_factor": factor,
        "refinement_factor": spec.refinement_factor,
        "rule": "coarse = base * refinement_factor; medium = base; fine = base / refinement_factor; local refinement sizes scale by the same factor",
        "base_global_size_mm": base_global,
        "level_global_size_mm": level_global,
        "sizing": base_rationale,
        "size_strategy": spec.size_strategy,
        "sizing_v2_suggestion": sizing_v2_suggestion,
        "quality_plots": spec.quality_plots,
        "method": spec.method,
        "methods": [item.to_payload() for item in spec.methods],
        "gate_mode": spec.gate_mode,
        "use_adaptive_sizing": bool(spec.use_adaptive_sizing),
        "mesh_optimization": bool(spec.mesh_optimization),
        "target_quality": spec.target_quality,
        "refinements": [
            {
                "kind": item.kind,
                "body_indices": list(item.body_indices),
                "face_ids": list(item.face_ids),
                "medium_level_size_mm": float(medium_item.size_mm),
                "level_size_mm": float(item.size_mm),
                "behavior": item.behavior,
                "source": "explicit" if index < len(spec.refinements) else "auto",
            }
            for index, (medium_item, item) in enumerate(zip(effective_medium_refinements, scaled_refinements))
        ],
        "auto_refine": bool(spec.auto_refine),
        "candidate_refinements": [item.to_payload() for item in candidate_refinements],
        "auto_refine_suggestions": auto_refine_suggestions,
        "face_selector_resolution": face_selector_resolution,
        "quality_gates": dict(spec.quality_gates),
        "node_budget": int(cfg["node_budget"]),
        "raw_length_unit": spec.raw_length_unit,
        "inventory_model_binding": binding,
        "bbox_limitation": BBOX_LIMITATION_NOTE,
        "element_order": spec.element_order,
        "growth_rate": spec.growth_rate,
        "capture_curvature": spec.capture_curvature,
        "curvature_normal_angle_deg": spec.curvature_normal_angle_deg,
        "mesh_template": meta.template,
    }
    return mechanical, audit


__all__ = ["PlannerDomainMeta", "build_mechanical_plan"]
