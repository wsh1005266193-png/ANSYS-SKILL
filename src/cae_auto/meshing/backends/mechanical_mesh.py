"""ANSYS Mechanical mesh-only backend (Workbench batch -> Mechanical script).

This is the shared transport/rendering layer for the structural and solid
thermal modules. It contains no domain rules: callers hand it a fully resolved
``MechanicalMeshPlan`` and receive parsed readbacks plus a manifest-ready run.
All real launches go through ``run_workbench_mechanical_batch`` and therefore
the single-host solver lease.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..common.quality import QUALITY_METRICS

from ..common.case_controls import parse_length_mm as _parse_length_mm
from ..common.methods import METHOD_ENUMS, METHOD_NAMES

ELEMENT_ORDERS = ("quadratic", "linear", "program_controlled")
REFINEMENT_KINDS = ("body", "face")
REFINEMENT_BEHAVIORS = ("soft", "hard")


@dataclass(frozen=True)
class RefinementPlan:
    kind: str
    size_mm: float
    behavior: str = "soft"
    body_indices: tuple[int, ...] = ()
    face_ids: tuple[int, ...] = ()

    def validate(self) -> None:
        if self.kind not in REFINEMENT_KINDS:
            raise ValueError(f"refinement kind 必须是 {REFINEMENT_KINDS}，实际 {self.kind!r}")
        if not _is_finite_number(self.size_mm) or float(self.size_mm) <= 0:
            raise ValueError(f"refinement size_mm 必须是有限正数，实际 {self.size_mm!r}")
        if self.behavior not in REFINEMENT_BEHAVIORS:
            raise ValueError(f"refinement behavior 必须是 {REFINEMENT_BEHAVIORS}，实际 {self.behavior!r}")
        if self.kind == "body":
            if not self.body_indices or self.face_ids:
                raise ValueError("body refinement 需要非空 body_indices 且不能带 face_ids")
            for idx in self.body_indices:
                if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0:
                    raise ValueError(f"body_indices 只能含非负整数，实际含 {idx!r}")
        else:
            if not self.face_ids or self.body_indices:
                raise ValueError("face refinement 需要非空 face_ids 且不能带 body_indices")
            for fid in self.face_ids:
                if isinstance(fid, bool) or not isinstance(fid, int) or fid <= 0:
                    raise ValueError(f"face_ids 只能含正整数，实际含 {fid!r}")

    def to_payload(self) -> dict[str, Any]:
        self.validate()
        return {
            "kind": self.kind,
            "size_mm": float(self.size_mm),
            "behavior": self.behavior,
            "body_indices": [int(x) for x in self.body_indices],
            "face_ids": [int(x) for x in self.face_ids],
        }


@dataclass(frozen=True)
class BodyMethodPlan:
    """Per-body meshing method control (scope: body_indices, 0-based)."""

    method: str
    body_indices: tuple[int, ...]

    def validate(self) -> None:
        if self.method not in METHOD_NAMES or self.method == "program_controlled":
            raise ValueError(f"body method 必须是 {[m for m in METHOD_NAMES if m != 'program_controlled']} 之一，实际 {self.method!r}")
        if not self.body_indices:
            raise ValueError("body method 需要非空 body_indices")
        for idx in self.body_indices:
            if isinstance(idx, bool) or not isinstance(idx, int) or idx < 0:
                raise ValueError(f"body method body_indices 只能含非负整数，实际含 {idx!r}")

    def to_payload(self) -> dict[str, Any]:
        self.validate()
        return {"method": self.method, "body_indices": [int(x) for x in self.body_indices]}


@dataclass(frozen=True)
class MechanicalMeshPlan:
    domain: str
    template: str
    global_size_mm: float
    growth_rate: float
    element_order: str
    capture_curvature: bool
    curvature_normal_angle_deg: float
    refinements: tuple[RefinementPlan, ...] = ()
    metrics: tuple[str, ...] = QUALITY_METRICS
    node_budget: int = 2_000_000
    quality_plots: str = "primary"
    method: str = "program_controlled"
    methods: tuple[BodyMethodPlan, ...] = ()
    # Optional inventory-ordered body names for fail-closed identity checks of
    # body refinements after the Mechanical readback (Mechanical's geometry
    # order need not match the inventory order).
    body_names: tuple[str, ...] = ()
    use_adaptive_sizing: bool = False
    mesh_optimization: bool = False
    target_quality: float | None = None
    gate_mode: str = "strict"
    custom_warning_thresholds: tuple[tuple[str, float], ...] = ()

    def validate(self) -> None:
        if not isinstance(self.domain, str) or not self.domain.strip():
            raise ValueError("domain 必须是非空字符串")
        if not isinstance(self.template, str) or not self.template.strip():
            raise ValueError("template 必须是非空字符串")
        if not _is_finite_number(self.global_size_mm) or float(self.global_size_mm) <= 0:
            raise ValueError(f"global_size_mm 必须是有限正数，实际 {self.global_size_mm!r}")
        if not _is_finite_number(self.growth_rate) or not 1.0 <= float(self.growth_rate) <= 5.0:
            raise ValueError(f"growth_rate 必须在 1.0..5.0，实际 {self.growth_rate!r}")
        if self.element_order not in ELEMENT_ORDERS:
            raise ValueError(f"element_order 必须是 {ELEMENT_ORDERS}，实际 {self.element_order!r}")
        if not isinstance(self.capture_curvature, bool):
            raise ValueError("capture_curvature 必须是布尔值")
        if not _is_finite_number(self.curvature_normal_angle_deg) or not 1.0 <= float(self.curvature_normal_angle_deg) <= 179.0:
            raise ValueError(f"curvature_normal_angle_deg 必须在 1..179，实际 {self.curvature_normal_angle_deg!r}")
        for refinement in self.refinements:
            refinement.validate()
        if not self.metrics or any(m not in QUALITY_METRICS for m in self.metrics):
            raise ValueError(f"metrics 只能取 {QUALITY_METRICS} 的非空子集")
        if isinstance(self.node_budget, bool) or not isinstance(self.node_budget, int) or self.node_budget <= 0:
            raise ValueError("node_budget 必须是正整数")
        if self.quality_plots not in ("primary", "all", "none"):
            raise ValueError("quality_plots 必须是 primary/all/none")
        if self.method not in METHOD_NAMES:
            raise ValueError(f"method 必须是 {list(METHOD_NAMES)} 之一，实际 {self.method!r}")
        seen_bodies: set[int] = set()
        for item in self.methods:
            item.validate()
            for idx in item.body_indices:
                if idx in seen_bodies:
                    raise ValueError(f"methods 重复选择 body {idx}；拒绝重叠方法控制")
                seen_bodies.add(idx)
        if self.body_names:
            if not isinstance(self.body_names, (tuple, list)):
                raise ValueError("body_names 必须是字符串 tuple")
            for name in self.body_names:
                if not isinstance(name, str) or not name.strip():
                    raise ValueError(f"body_names 只能含非空字符串，实际含 {name!r}")
        if not isinstance(self.use_adaptive_sizing, bool):
            raise ValueError("use_adaptive_sizing 必须是布尔值")
        if not isinstance(self.mesh_optimization, bool):
            raise ValueError("mesh_optimization 必须是布尔值")
        if self.target_quality is not None:
            if not _is_finite_number(self.target_quality) or not 0.0 < float(self.target_quality) <= 1.0:
                raise ValueError("target_quality 必须在 (0, 1]，实际 %r" % (self.target_quality,))
        if self.gate_mode not in ("strict", "balanced"):
            raise ValueError("gate_mode 必须是 strict 或 balanced")
        for metric_name, threshold in self.custom_warning_thresholds:
            if metric_name not in ("ElementQuality", "Skewness", "AspectRatio"):
                raise ValueError(f"custom_warning_thresholds metric 非法: {metric_name!r}")
            if not _is_finite_number(threshold) or float(threshold) <= 0.0:
                raise ValueError(f"custom_warning_thresholds threshold 必须为正数: {threshold!r}")


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Mechanical mesh-only script (IronPython 2.7 compatible)."""
import json
import os
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
RESULT_PATH = os.path.join(RD, "mesh_mechanical_result.json")
ERROR_PATH = os.path.join(RD, "mesh_error.txt")
STATUS_PATH = os.path.join(RD, "mech_status.txt")

DOMAIN = @DOMAIN@
TEMPLATE_NAME = @TEMPLATE_NAME@
GLOBAL_SIZE_MM = @GLOBAL_SIZE_MM@
GROWTH_RATE = @GROWTH_RATE@
ELEMENT_ORDER = @ELEMENT_ORDER@
CAPTURE_CURVATURE = @CAPTURE_CURVATURE@
CURVATURE_NORMAL_ANGLE_DEG = @CURVATURE_NORMAL_ANGLE_DEG@
REFINEMENTS = @REFINEMENTS@
METRICS = @METRICS@
NODE_BUDGET = @NODE_BUDGET@
QUALITY_PLOTS = @QUALITY_PLOTS@
USE_ADAPTIVE_SIZING = @USE_ADAPTIVE_SIZING@
MESH_OPTIMIZATION = @MESH_OPTIMIZATION@
TARGET_QUALITY = @TARGET_QUALITY@
METHOD = @METHOD@
METHODS = @METHODS@
CUSTOM_WARNING_THRESHOLDS = @CUSTOM_WARNING_THRESHOLDS@


def clean(v):
    try:
        return unicode(v).replace(u"\x00", u"").strip()
    except Exception:
        return str(v)


def limit_number(value):
    try:
        return float(value)
    except Exception:
        pass
    try:
        text = clean(value)
        if not text:
            return None
        return float(text.split()[0])
    except Exception:
        return None


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def safe_attr(obj, name):
    try:
        return clean(getattr(obj, name))
    except Exception as exc:
        return "ERR " + repr(exc)


def method_enum_names(name):
    table = {
        "automatic": ("Automatic", None),
        "sweep": ("Sweep", None),
        "hex_dominant": ("HexDominant", None),
        "multi_zone": ("MultiZone", None),
        "tetra_patch_conforming": ("AllTriAllTet", "PatchConforming"),
        "tetra_patch_independent": ("AllTriAllTet", "PatchIndependent"),
    }
    return table.get(name, (None, None))


def read_methods(method_objects, method_specs):
    records = []
    for idx in range(len(method_objects)):
        mobj = method_objects[idx]
        rb = {
            "name": safe_attr(mobj, "Name"),
            "method": safe_attr(mobj, "Method"),
            "algorithm": safe_attr(mobj, "Algorithm"),
            "suppressed": safe_attr(mobj, "Suppressed"),
            "active": safe_attr(mobj, "Active"),
        }
        try:
            rb["location_ids"] = [int(mid) for mid in mobj.Location.Ids]
        except Exception as exc:
            rb["location_ids_error"] = repr(exc)
        records.append({
            "method": method_specs[idx]["method"],
            "scope": method_specs[idx]["scope"],
            "body_indices": method_specs[idx]["body_indices"],
            "selected_entity_ids": method_specs[idx]["selected_entity_ids"],
            "readback": rb,
        })
    return records


def main(out):
    model = ExtAPI.DataModel.Project.Model
    mesh = model.Mesh
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    out["body_count"] = len(bodies)
    out["body_names"] = [clean(getattr(b, "Name", "")) for b in bodies]

    # Apply every non-size global control first.  Live v252 probe showed that
    # toggling CaptureCurvature clears a previously assigned ElementSize, so
    # ElementSize must be assigned last and then read back.
    # Also disable adaptive sizing: while it is True (v252 default) Mechanical
    # ignores an explicit global ElementSize (observed on the DZ097 part: 2.0 vs
    # 1.5 vs 1.0 mm produced byte-identical mesh statistics until this was set).
    mesh.UseAdaptiveSizing = @USE_ADAPTIVE_SIZING@
    if MESH_OPTIMIZATION:
        mesh.MeshOptimization = True
        if TARGET_QUALITY is not None:
            mesh.TargetQuality = float(TARGET_QUALITY)
    if ELEMENT_ORDER == "quadratic":
        mesh.ElementOrder = ElementOrder.Quadratic
    elif ELEMENT_ORDER == "linear":
        mesh.ElementOrder = ElementOrder.Linear
    elif ELEMENT_ORDER == "program_controlled":
        mesh.ElementOrder = ElementOrder.ProgramControlled
    else:
        raise RuntimeError("unsupported element_order: " + str(ELEMENT_ORDER))
    mesh.CaptureCurvature = bool(CAPTURE_CURVATURE)
    if CAPTURE_CURVATURE:
        mesh.CurvatureNormalAngle = Quantity(float(CURVATURE_NORMAL_ANGLE_DEG), "deg")
    mesh.GrowthRate = float(GROWTH_RATE)

    method_specs = []
    if METHOD != "program_controlled":
        method_specs.append({"method": METHOD, "scope": "all", "body_indices": [], "selected_entity_ids": [int(b.GetGeoBody().Id) for b in bodies]})
    for _ms in METHODS:
        _ids = []
        for _mbi in _ms["body_indices"]:
            _bi = int(_mbi)
            if _bi < 0 or _bi >= len(bodies):
                raise RuntimeError("method body index out of range: %d (body count=%d)" % (_bi, len(bodies)))
            _ids.append(int(bodies[_bi].GetGeoBody().Id))
        method_specs.append({"method": _ms["method"], "scope": "body", "body_indices": [int(x) for x in _ms["body_indices"]], "selected_entity_ids": _ids})
    method_objects = []
    for _mrec in method_specs:
        mobj = mesh.AddAutomaticMethod()
        method_objects.append(mobj)
        _sel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
        _sel.Ids = _mrec["selected_entity_ids"]
        mobj.Location = _sel
        _enum_member, _algo_member = method_enum_names(_mrec["method"])
        if _enum_member is None:
            raise RuntimeError("unsupported mesh method: " + str(_mrec["method"]))
        mobj.Method = getattr(MethodType, _enum_member)
        if _algo_member is not None:
            mobj.Algorithm = getattr(MeshMethodAlgorithm, _algo_member)
    out["methods_before_mesh"] = read_methods(method_objects, method_specs)

    controls = []
    control_objects = []
    for idx in range(len(REFINEMENTS)):
        spec = REFINEMENTS[idx]
        sizing = mesh.AddSizing()
        control_objects.append(sizing)
        selected_body_names = []
        if spec["kind"] == "body":
            ids = []
            for body_index in spec["body_indices"]:
                bi = int(body_index)
                if bi < 0 or bi >= len(bodies):
                    raise RuntimeError("body index out of range: %d (body count=%d)" % (bi, len(bodies)))
                ids.append(int(bodies[bi].GetGeoBody().Id))
                selected_body_names.append(clean(getattr(bodies[bi], "Name", "")))
        elif spec["kind"] == "face":
            ids = [int(x) for x in spec["face_ids"]]
        else:
            raise RuntimeError("unsupported refinement kind: " + str(spec["kind"]))
        selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
        selection.Ids = ids
        sizing.Location = selection
        sizing.ElementSize = Quantity(float(spec["size_mm"]), "mm")
        if spec["behavior"] == "hard":
            sizing.Behavior = SizingBehavior.Hard
        else:
            sizing.Behavior = SizingBehavior.Soft
        readback = {
            "name": clean(getattr(sizing, "Name", "")),
            "type": clean(getattr(sizing, "Type", "")),
            "element_size": clean(getattr(sizing, "ElementSize", "")),
            "behavior": clean(getattr(sizing, "Behavior", "")),
            "suppressed": clean(getattr(sizing, "Suppressed", "")),
        }
        try:
            readback["location_ids"] = [int(i) for i in sizing.Location.Ids]
        except Exception as exc:
            readback["location_ids_error"] = repr(exc)
        controls.append({
            "kind": spec["kind"],
            "intended_size_mm": float(spec["size_mm"]),
            "intended_behavior": spec["behavior"],
            "selected_entity_ids": ids,
            "body_names": selected_body_names,
            "readback_before_mesh": readback,
            "readback": readback,
        })

    mesh.ElementSize = Quantity(float(GLOBAL_SIZE_MM), "mm")
    out["applied_global_before_mesh"] = {
        "element_size": clean(mesh.ElementSize),
        "element_order": clean(mesh.ElementOrder),
        "use_adaptive_sizing": safe_attr(mesh, "UseAdaptiveSizing"),
        "capture_curvature": clean(mesh.CaptureCurvature),
        "curvature_normal_angle": clean(mesh.CurvatureNormalAngle) if CAPTURE_CURVATURE else None,
        "growth_rate": clean(mesh.GrowthRate),
        "smoothing": safe_attr(mesh, "Smoothing"),
        "mesh_optimization": safe_attr(mesh, "MeshOptimization"),
        "target_quality": safe_attr(mesh, "TargetQuality"),
    }

    t0 = time.time()
    mesh.GenerateMesh()
    out["generate_seconds"] = round(time.time() - t0, 3)

    # Re-read every control AFTER mesh generation: the authoritative evidence
    # is what the mesh actually used, not what was set before GenerateMesh.
    # (Probe api03 showed toggling CaptureCurvature can clear ElementSize.)
    out["applied_global"] = {
        "element_size": clean(mesh.ElementSize),
        "element_order": clean(mesh.ElementOrder),
        "use_adaptive_sizing": safe_attr(mesh, "UseAdaptiveSizing"),
        "capture_curvature": clean(mesh.CaptureCurvature),
        "curvature_normal_angle": clean(mesh.CurvatureNormalAngle) if CAPTURE_CURVATURE else None,
        "growth_rate": clean(mesh.GrowthRate),
        "smoothing": safe_attr(mesh, "Smoothing"),
        "mesh_optimization": safe_attr(mesh, "MeshOptimization"),
        "target_quality": safe_attr(mesh, "TargetQuality"),
    }
    out["methods"] = read_methods(method_objects, method_specs)
    for idx in range(len(control_objects)):
        sizing = control_objects[idx]
        readback = {
            "name": clean(getattr(sizing, "Name", "")),
            "type": clean(getattr(sizing, "Type", "")),
            "element_size": clean(getattr(sizing, "ElementSize", "")),
            "behavior": clean(getattr(sizing, "Behavior", "")),
            "suppressed": clean(getattr(sizing, "Suppressed", "")),
        }
        try:
            readback["location_ids"] = [int(i) for i in sizing.Location.Ids]
        except Exception as exc:
            readback["location_ids_error"] = repr(exc)
        controls[idx]["readback"] = readback
    out["controls"] = controls

    out["mesh"] = {
        "nodes": clean(mesh.Nodes),
        "elements": clean(mesh.Elements),
        "element_order": clean(mesh.ElementOrder),
        "element_size": clean(mesh.ElementSize),
        "solid_elements": safe_attr(mesh, "SolidElements"),
        "shell_elements": safe_attr(mesh, "ShellElements"),
        "body_count": len(bodies),
    }
    try:
        metrics = {}
        compute_warning = None
        try:
            mesh.ComputeMeshQualityMetrics()
        except Exception as exc:
            compute_warning = repr(exc)
        for name in METRICS:
            rec = {}
            try:
                enum_val = getattr(MeshMetricType, name)
                mesh.MeshMetric = enum_val
                rec["metric"] = clean(mesh.MeshMetric)
                for attr, key in (("Minimum", "minimum"), ("Maximum", "maximum"),
                                  ("Average", "average"), ("StandardDeviation", "standard_deviation")):
                    rec[key] = clean(getattr(mesh, attr))
            except Exception as exc:
                rec["error"] = repr(exc)
            metrics[name] = rec
        out["metrics"] = metrics
        if compute_warning is not None:
            out["compute_metrics_warning"] = compute_warning
    finally:
        try:
            mesh.MeshMetric = getattr(MeshMetricType, "None")
        except Exception:
            pass

    # ANSYS-native mesh quality counts / limits (informational: how many
    # elements exceed ANSYS warning/error limits for each metric).
    try:
        ansys_stats = {}
        for name in METRICS:
            rec = {}
            try:
                enum_val = getattr(MeshMetricType, name)
                for method, key in (
                    ("GetVolumeMeshQualityCountFailed", "count_failed"),
                    ("GetVolumeMeshQualityPercentageFailed", "percentage_failed"),
                    ("GetVolumeMeshQualityWarningCountFailed", "warning_count"),
                    ("GetVolumeMeshQualityWarningPercentageFailed", "warning_percentage_failed"),
                    ("GetVolumeMeshQualityErrorLimit", "error_limit"),
                    ("GetVolumeMeshQualityWarningLimit", "warning_limit"),
                    ("GetVolumeMeshQualityErrorLimitIsDefault", "error_limit_is_default"),
                    ("GetVolumeMeshQualityWarningLimitIsDefault", "warning_limit_is_default"),
                ):
                    try:
                        rec[key] = clean(getattr(mesh, method)(enum_val))
                    except Exception as exc:
                        rec[key + "_error"] = repr(exc)
            except Exception as exc:
                rec["error"] = repr(exc)
            ansys_stats[name] = rec
        out["ansys_quality_stats"] = ansys_stats
    except Exception as exc:
        out["ansys_quality_stats_error"] = repr(exc)

    if CUSTOM_WARNING_THRESHOLDS:
        custom_exceedance = {}
        for custom_metric_name, custom_limit in CUSTOM_WARNING_THRESHOLDS:
            crec = {"threshold": float(custom_limit)}
            try:
                c_enum = getattr(MeshMetricType, custom_metric_name)
                c_old = mesh.GetVolumeMeshQualityWarningLimit(c_enum)
                try:
                    mesh.SetVolumeMeshQualityWarningLimit(c_enum, float(custom_limit))
                    c_applied_raw = mesh.GetVolumeMeshQualityWarningLimit(c_enum)
                    crec["applied_limit"] = clean(c_applied_raw)
                    c_applied = limit_number(c_applied_raw)
                    if c_applied is None or abs(c_applied - float(custom_limit)) > max(1e-12, 1e-9 * max(1.0, abs(float(custom_limit)))):
                        raise RuntimeError("mesh quality warning limit not applied: " + str(custom_metric_name) + " requested=" + repr(float(custom_limit)) + " applied=" + repr(c_applied_raw))
                    crec["warning_count"] = clean(mesh.GetVolumeMeshQualityWarningCountFailed(c_enum))
                    crec["warning_percentage"] = clean(mesh.GetVolumeMeshQualityWarningPercentageFailed(c_enum))
                finally:
                    mesh.SetVolumeMeshQualityWarningLimit(c_enum, c_old)
                    try:
                        c_restored = mesh.GetVolumeMeshQualityWarningLimit(c_enum)
                        c_old_num = limit_number(c_old)
                        c_restored_num = limit_number(c_restored)
                        if c_old_num is None or c_restored_num is None:
                            crec["restore_error"] = "mesh quality warning limit restore unreadable: old=" + repr(c_old) + " restored=" + repr(c_restored)
                        elif abs(c_restored_num - c_old_num) > max(1e-12, 1e-9 * max(1.0, abs(c_old_num))):
                            crec["restore_error"] = "mesh quality warning limit restore mismatch: old=" + repr(c_old) + " restored=" + repr(c_restored)
                    except Exception as exc:
                        crec["restore_error"] = repr(exc)
            except Exception as exc:
                crec["error"] = repr(exc)
            custom_exceedance[custom_metric_name] = crec
        out["custom_exceedance"] = custom_exceedance

    # Best-effort mesh preview image (verified to work in v252 batch mode).
    preview_path = os.path.join(RD, "mesh_preview.png")
    try:
        try:
            mesh.Activate()
        except Exception:
            pass
        try:
            ExtAPI.Graphics.Camera.SetFit()
        except Exception:
            pass
        ExtAPI.Graphics.ExportImage(preview_path)
        out["preview_image"] = preview_path if os.path.isfile(preview_path) else None
        if out["preview_image"] is None:
            out["preview_image_error"] = "ExportImage returned but file is missing"
    except Exception as exc:
        out["preview_image"] = None
        out["preview_image_error"] = repr(exc)

    # G1: optional quality contour preview(s). Primary (default) exports one
    # ElementQuality plot; "all" exports every requested metric; "none" skips.
    try:
        quality_preview_images = []
        if QUALITY_PLOTS != "none":
            quality_metric_names = ["ElementQuality"] if QUALITY_PLOTS == "primary" else list(METRICS)
            for quality_metric_name in quality_metric_names:
                try:
                    mesh.MeshMetric = getattr(MeshMetricType, quality_metric_name)
                    try:
                        mesh.Activate()
                    except Exception:
                        pass
                    try:
                        ExtAPI.Graphics.Camera.SetFit()
                    except Exception:
                        pass
                    quality_preview_path = os.path.join(RD, "mesh_preview_quality_%s.png" % quality_metric_name)
                    ExtAPI.Graphics.ExportImage(quality_preview_path)
                    if os.path.isfile(quality_preview_path):
                        quality_preview_images.append(quality_preview_path)
                except Exception as exc:
                    out["quality_preview_error"] = repr(exc)
        out["quality_preview_images"] = quality_preview_images
    except Exception as exc:
        out["quality_preview_images"] = []
        out["quality_preview_error"] = repr(exc)
    finally:
        try:
            mesh.MeshMetric = getattr(MeshMetricType, "None")
        except Exception:
            pass
    out["volume_metric_options"] = "unreported"


out = {
    "schema_version": "1.0",
    "backend": "ANSYS Mechanical via Workbench (mesh-only)",
    "domain": DOMAIN,
    "template_name": TEMPLATE_NAME,
    "requested": {
        "global_size_mm": float(GLOBAL_SIZE_MM),
        "growth_rate": float(GROWTH_RATE),
        "element_order": ELEMENT_ORDER,
        "capture_curvature": bool(CAPTURE_CURVATURE),
        "curvature_normal_angle_deg": float(CURVATURE_NORMAL_ANGLE_DEG),
        "refinements": REFINEMENTS,
        "metrics": METRICS,
        "node_budget": int(NODE_BUDGET),
    },
}

try:
    main(out)
    status = "OK"
except Exception as exc:
    out["error"] = clean(repr(exc))
    out["traceback"] = traceback.format_exc()
    try:
        write_text(ERROR_PATH, clean(repr(exc)) + "\n" + traceback.format_exc())
    except Exception:
        pass
    status = "FAIL"

try:
    write_text(RESULT_PATH, json.dumps(out, ensure_ascii=True, sort_keys=True, indent=1))
except Exception:
    pass
write_text(STATUS_PATH, status)
'''

_STUDY_TEMPLATE = r'''"""CAE-AUTO generated Mechanical multi-level mesh study script (IronPython 2.7).

Runs all requested levels inside ONE Workbench/Mechanical session: clears the
previous generated mesh, re-applies controls, meshes, records metrics and a
per-level preview image. This removes repeated 40-60 s Mechanical cold starts.
"""
import json
import os
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "mesh_study_mechanical.json")
ERROR_PATH = os.path.join(RD, "mesh_error.txt")
STATUS_PATH = os.path.join(RD, "mech_status.txt")

DOMAIN = @DOMAIN@
TEMPLATE_NAME = @TEMPLATE_NAME@
PLANS = @PLANS@


def clean(v):
    try:
        return unicode(v).replace(u"\x00", u"").strip()
    except Exception:
        return str(v)


def limit_number(value):
    try:
        return float(value)
    except Exception:
        pass
    try:
        text = clean(value)
        if not text:
            return None
        return float(text.split()[0])
    except Exception:
        return None


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def safe_attr(obj, name):
    try:
        return clean(getattr(obj, name))
    except Exception as exc:
        return "ERR " + repr(exc)


def method_enum_names(name):
    table = {
        "automatic": ("Automatic", None),
        "sweep": ("Sweep", None),
        "hex_dominant": ("HexDominant", None),
        "multi_zone": ("MultiZone", None),
        "tetra_patch_conforming": ("AllTriAllTet", "PatchConforming"),
        "tetra_patch_independent": ("AllTriAllTet", "PatchIndependent"),
    }
    return table.get(name, (None, None))


def read_methods(method_objects, method_specs):
    records = []
    for idx in range(len(method_objects)):
        mobj = method_objects[idx]
        rb = {
            "name": safe_attr(mobj, "Name"),
            "method": safe_attr(mobj, "Method"),
            "algorithm": safe_attr(mobj, "Algorithm"),
            "suppressed": safe_attr(mobj, "Suppressed"),
            "active": safe_attr(mobj, "Active"),
        }
        try:
            rb["location_ids"] = [int(mid) for mid in mobj.Location.Ids]
        except Exception as exc:
            rb["location_ids_error"] = repr(exc)
        records.append({
            "method": method_specs[idx]["method"],
            "scope": method_specs[idx]["scope"],
            "body_indices": method_specs[idx]["body_indices"],
            "selected_entity_ids": method_specs[idx]["selected_entity_ids"],
            "readback": rb,
        })
    return records


def read_controls(controls, specs, control_objects, selected_body_names=None):
    if len(controls) != len(specs) or len(controls) != len(control_objects):
        raise RuntimeError("read_controls length mismatch: selected=%d specs=%d objects=%d" % (len(controls), len(specs), len(control_objects)))
    records = []
    for ci in range(len(control_objects)):
        sizing = control_objects[ci]
        rb = {
            "name": clean(getattr(sizing, "Name", "")),
            "type": clean(getattr(sizing, "Type", "")),
            "element_size": clean(getattr(sizing, "ElementSize", "")),
            "behavior": clean(getattr(sizing, "Behavior", "")),
            "suppressed": clean(getattr(sizing, "Suppressed", "")),
        }
        try:
            rb["location_ids"] = [int(i) for i in sizing.Location.Ids]
        except Exception as exc:
            rb["location_ids_error"] = repr(exc)
        records.append({
            "kind": specs[ci]["kind"],
            "intended_size_mm": float(specs[ci]["size_mm"]),
            "intended_behavior": specs[ci]["behavior"],
            "selected_entity_ids": controls[ci],
            "body_names": selected_body_names[ci] if selected_body_names is not None else [],
            "readback": rb,
        })
    return records


out = {
    "schema_version": "1.0",
    "backend": "ANSYS Mechanical via Workbench (mesh-only, multi-level single session)",
    "domain": DOMAIN,
    "template_name": TEMPLATE_NAME,
    "plans": [],
}
status = "OK"
try:
    model = ExtAPI.DataModel.Project.Model
    mesh = model.Mesh
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    out["body_count"] = len(bodies)
    out["body_names"] = [clean(getattr(b, "Name", "")) for b in bodies]

    # Disable adaptive sizing once for the session: with it on, v252 ignores
    # the explicit global ElementSize (verified on the DZ097 part).
    mesh.UseAdaptiveSizing = @USE_ADAPTIVE_SIZING@
    control_objects = []
    method_objects = []
    t_session = time.time()

    for pi in range(len(PLANS)):
        spec = PLANS[pi]
        level = spec["level"]
        rec = {"level": level, "requested": spec, "errors": [], "body_names": out["body_names"]}
        t_level = time.time()

        # remove previous level's sizing controls, then clear generated mesh
        for old in control_objects:
            try:
                old.Delete()
            except Exception as exc:
                rec["errors"].append("delete_sizing_control: " + repr(exc))
        control_objects = []
        for old_method in method_objects:
            try:
                old_method.Delete()
            except Exception as exc:
                rec["errors"].append("delete_method_control: " + repr(exc))
        method_objects = []
        if pi > 0:
            try:
                mesh.ClearGeneratedData()
            except Exception as exc:
                rec["errors"].append("clear_generated_data: " + repr(exc))

        order = spec["element_order"]
        if order == "quadratic":
            mesh.ElementOrder = ElementOrder.Quadratic
        elif order == "linear":
            mesh.ElementOrder = ElementOrder.Linear
        elif order == "program_controlled":
            mesh.ElementOrder = ElementOrder.ProgramControlled
        else:
            raise RuntimeError("unsupported element_order: " + str(order))
        mesh.CaptureCurvature = bool(spec["capture_curvature"])
        if spec["capture_curvature"]:
            mesh.CurvatureNormalAngle = Quantity(float(spec["curvature_normal_angle_deg"]), "deg")
        mesh.GrowthRate = float(spec["growth_rate"])
        mesh.MeshOptimization = bool(spec.get("mesh_optimization", False))
        _target_quality = spec.get("target_quality")
        if _target_quality is not None:
            mesh.TargetQuality = float(_target_quality)

        method_specs = []
        _method_name = spec.get("method", "program_controlled")
        if _method_name != "program_controlled":
            method_specs.append({"method": _method_name, "scope": "all", "body_indices": [], "selected_entity_ids": [int(b.GetGeoBody().Id) for b in bodies]})
        for _ms in spec.get("methods", []):
            _ids = []
            for _mbi in _ms["body_indices"]:
                _bi = int(_mbi)
                if _bi < 0 or _bi >= len(bodies):
                    raise RuntimeError("method body index out of range: %d (body count=%d)" % (_bi, len(bodies)))
                _ids.append(int(bodies[_bi].GetGeoBody().Id))
            method_specs.append({"method": _ms["method"], "scope": "body", "body_indices": [int(x) for x in _ms["body_indices"]], "selected_entity_ids": _ids})
        for _mrec in method_specs:
            mobj = mesh.AddAutomaticMethod()
            method_objects.append(mobj)
            _msel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
            _msel.Ids = _mrec["selected_entity_ids"]
            mobj.Location = _msel
            _enum_member, _algo_member = method_enum_names(_mrec["method"])
            if _enum_member is None:
                raise RuntimeError("unsupported mesh method: " + str(_mrec["method"]))
            mobj.Method = getattr(MethodType, _enum_member)
            if _algo_member is not None:
                mobj.Algorithm = getattr(MeshMethodAlgorithm, _algo_member)
        rec["methods_before_mesh"] = read_methods(method_objects, method_specs)

        selected_ids = []
        selected_body_names = []
        for ri in range(len(spec["refinements"])):
            r = spec["refinements"][ri]
            sizing = mesh.AddSizing()
            selected_for_control = []
            if r["kind"] == "body":
                ids = []
                for body_index in r["body_indices"]:
                    bi = int(body_index)
                    if bi < 0 or bi >= len(bodies):
                        raise RuntimeError("body index out of range: %d (body count=%d)" % (bi, len(bodies)))
                    ids.append(int(bodies[bi].GetGeoBody().Id))
                    selected_for_control.append(clean(getattr(bodies[bi], "Name", "")))
            elif r["kind"] == "face":
                ids = [int(x) for x in r["face_ids"]]
            else:
                raise RuntimeError("unsupported refinement kind: " + str(r["kind"]))
            selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
            selection.Ids = ids
            sizing.Location = selection
            sizing.ElementSize = Quantity(float(r["size_mm"]), "mm")
            if r["behavior"] == "hard":
                sizing.Behavior = SizingBehavior.Hard
            else:
                sizing.Behavior = SizingBehavior.Soft
            control_objects.append(sizing)
            selected_ids.append(ids)
            selected_body_names.append(selected_for_control)

        mesh.ElementSize = Quantity(float(spec["global_size_mm"]), "mm")
        rec["applied_global_before_mesh"] = {
            "element_size": clean(mesh.ElementSize),
            "element_order": clean(mesh.ElementOrder),
            "use_adaptive_sizing": safe_attr(mesh, "UseAdaptiveSizing"),
            "capture_curvature": clean(mesh.CaptureCurvature),
            "curvature_normal_angle": clean(mesh.CurvatureNormalAngle) if spec["capture_curvature"] else None,
            "growth_rate": clean(mesh.GrowthRate),
            "mesh_optimization": safe_attr(mesh, "MeshOptimization"),
            "target_quality": safe_attr(mesh, "TargetQuality"),
        }

        t0 = time.time()
        mesh.GenerateMesh()
        rec["generate_seconds"] = round(time.time() - t0, 3)

        rec["applied_global"] = {
            "element_size": clean(mesh.ElementSize),
            "element_order": clean(mesh.ElementOrder),
            "use_adaptive_sizing": safe_attr(mesh, "UseAdaptiveSizing"),
            "capture_curvature": clean(mesh.CaptureCurvature),
            "curvature_normal_angle": clean(mesh.CurvatureNormalAngle) if spec["capture_curvature"] else None,
            "growth_rate": clean(mesh.GrowthRate),
            "mesh_optimization": safe_attr(mesh, "MeshOptimization"),
            "target_quality": safe_attr(mesh, "TargetQuality"),
        }
        rec["methods"] = read_methods(method_objects, method_specs)
        rec["controls"] = read_controls(selected_ids, spec["refinements"], control_objects, selected_body_names)
        rec["mesh"] = {
            "nodes": clean(mesh.Nodes),
            "elements": clean(mesh.Elements),
            "element_order": clean(mesh.ElementOrder),
            "element_size": clean(mesh.ElementSize),
            "solid_elements": safe_attr(mesh, "SolidElements"),
            "shell_elements": safe_attr(mesh, "ShellElements"),
            "body_count": len(bodies),
        }

        metrics = {}
        try:
            compute_warning = None
            try:
                mesh.ComputeMeshQualityMetrics()
            except Exception as exc:
                compute_warning = repr(exc)
            for name in spec["metrics"]:
                mrec = {}
                try:
                    enum_val = getattr(MeshMetricType, name)
                    mesh.MeshMetric = enum_val
                    mrec["metric"] = clean(mesh.MeshMetric)
                    for attr, key in (("Minimum", "minimum"), ("Maximum", "maximum"),
                                      ("Average", "average"), ("StandardDeviation", "standard_deviation")):
                        mrec[key] = clean(getattr(mesh, attr))
                except Exception as exc:
                    mrec["error"] = repr(exc)
                metrics[name] = mrec
            if compute_warning is not None:
                rec["compute_metrics_warning"] = compute_warning
        finally:
            try:
                mesh.MeshMetric = getattr(MeshMetricType, "None")
            except Exception:
                pass
        rec["metrics"] = metrics

        ansys_stats = {}
        for name in spec["metrics"]:
            astat = {}
            try:
                enum_val = getattr(MeshMetricType, name)
                for method, key in (
                    ("GetVolumeMeshQualityCountFailed", "count_failed"),
                    ("GetVolumeMeshQualityPercentageFailed", "percentage_failed"),
                    ("GetVolumeMeshQualityWarningCountFailed", "warning_count"),
                    ("GetVolumeMeshQualityWarningPercentageFailed", "warning_percentage_failed"),
                    ("GetVolumeMeshQualityErrorLimit", "error_limit"),
                    ("GetVolumeMeshQualityWarningLimit", "warning_limit"),
                    ("GetVolumeMeshQualityErrorLimitIsDefault", "error_limit_is_default"),
                    ("GetVolumeMeshQualityWarningLimitIsDefault", "warning_limit_is_default"),
                ):
                    try:
                        astat[key] = clean(getattr(mesh, method)(enum_val))
                    except Exception as exc:
                        astat[key + "_error"] = repr(exc)
            except Exception as exc:
                astat["error"] = repr(exc)
            ansys_stats[name] = astat
        rec["ansys_quality_stats"] = ansys_stats
        if spec.get("custom_warning_thresholds"):
            custom_exceedance = {}
            for custom_metric_name, custom_limit in spec["custom_warning_thresholds"]:
                crec = {"threshold": float(custom_limit)}
                try:
                    c_enum = getattr(MeshMetricType, custom_metric_name)
                    c_old = mesh.GetVolumeMeshQualityWarningLimit(c_enum)
                    try:
                        mesh.SetVolumeMeshQualityWarningLimit(c_enum, float(custom_limit))
                        c_applied_raw = mesh.GetVolumeMeshQualityWarningLimit(c_enum)
                        crec["applied_limit"] = clean(c_applied_raw)
                        c_applied = limit_number(c_applied_raw)
                        if c_applied is None or abs(c_applied - float(custom_limit)) > max(1e-12, 1e-9 * max(1.0, abs(float(custom_limit)))):
                            raise RuntimeError("mesh quality warning limit not applied: " + str(custom_metric_name) + " requested=" + repr(float(custom_limit)) + " applied=" + repr(c_applied_raw))
                        crec["warning_count"] = clean(mesh.GetVolumeMeshQualityWarningCountFailed(c_enum))
                        crec["warning_percentage"] = clean(mesh.GetVolumeMeshQualityWarningPercentageFailed(c_enum))
                    finally:
                        mesh.SetVolumeMeshQualityWarningLimit(c_enum, c_old)
                        try:
                            c_restored = mesh.GetVolumeMeshQualityWarningLimit(c_enum)
                            c_old_num = limit_number(c_old)
                            c_restored_num = limit_number(c_restored)
                            if c_old_num is None or c_restored_num is None:
                                crec["restore_error"] = "mesh quality warning limit restore unreadable: old=" + repr(c_old) + " restored=" + repr(c_restored)
                            elif abs(c_restored_num - c_old_num) > max(1e-12, 1e-9 * max(1.0, abs(c_old_num))):
                                crec["restore_error"] = "mesh quality warning limit restore mismatch: old=" + repr(c_old) + " restored=" + repr(c_restored)
                        except Exception as exc:
                            crec["restore_error"] = repr(exc)
                except Exception as exc:
                    crec["error"] = repr(exc)
                custom_exceedance[custom_metric_name] = crec
            rec["custom_exceedance"] = custom_exceedance

        preview_path = os.path.join(RD, "mesh_preview_%s.png" % level)
        try:
            try:
                mesh.Activate()
            except Exception:
                pass
            try:
                ExtAPI.Graphics.Camera.SetFit()
            except Exception:
                pass
            ExtAPI.Graphics.ExportImage(preview_path)
            rec["preview_image"] = preview_path if os.path.isfile(preview_path) else None
            if rec["preview_image"] is None:
                rec["preview_image_error"] = "ExportImage returned but file is missing"
        except Exception as exc:
            rec["preview_image"] = None
            rec["preview_image_error"] = repr(exc)

        # G1: optional quality contour previews for this level.
        try:
            quality_preview_images = []
            quality_plots_mode = spec.get("quality_plots", "primary")
            if quality_plots_mode != "none":
                quality_metric_names = ["ElementQuality"] if quality_plots_mode == "primary" else list(spec["metrics"])
                for quality_metric_name in quality_metric_names:
                    try:
                        mesh.MeshMetric = getattr(MeshMetricType, quality_metric_name)
                        try:
                            mesh.Activate()
                        except Exception:
                            pass
                        try:
                            ExtAPI.Graphics.Camera.SetFit()
                        except Exception:
                            pass
                        quality_preview_path = os.path.join(RD, "mesh_preview_%s_quality_%s.png" % (level, quality_metric_name))
                        ExtAPI.Graphics.ExportImage(quality_preview_path)
                        if os.path.isfile(quality_preview_path):
                            quality_preview_images.append(quality_preview_path)
                    except Exception as exc:
                        rec["quality_preview_error"] = repr(exc)
            rec["quality_preview_images"] = quality_preview_images
        except Exception as exc:
            rec["quality_preview_images"] = []
            rec["quality_preview_error"] = repr(exc)
        finally:
            try:
                mesh.MeshMetric = getattr(MeshMetricType, "None")
            except Exception:
                pass

        rec["level_total_seconds"] = round(time.time() - t_level, 3)
        out["plans"].append(rec)

    out["session_total_seconds"] = round(time.time() - t_session, 3)
except Exception as exc:
    out["fatal_error"] = clean(repr(exc))
    out["traceback"] = traceback.format_exc()
    try:
        write_text(ERROR_PATH, clean(repr(exc)) + "\n" + traceback.format_exc())
    except Exception:
        pass
    status = "FAIL"

try:
    write_text(OUT_PATH, json.dumps(out, ensure_ascii=True, sort_keys=True, indent=1))
except Exception:
    pass
write_text(STATUS_PATH, status)
'''

_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


def render_mechanical_mesh_setup(plan: MechanicalMeshPlan) -> str:
    """Render the ASCII-only IronPython 2.7 Mechanical script for one plan."""
    plan.validate()
    replacements = {
        "@DOMAIN@": json.dumps(plan.domain),
        "@TEMPLATE_NAME@": json.dumps(plan.template),
        "@GLOBAL_SIZE_MM@": repr(float(plan.global_size_mm)),
        "@GROWTH_RATE@": repr(float(plan.growth_rate)),
        "@ELEMENT_ORDER@": json.dumps(plan.element_order),
        "@CAPTURE_CURVATURE@": "True" if plan.capture_curvature else "False",
        "@CURVATURE_NORMAL_ANGLE_DEG@": repr(float(plan.curvature_normal_angle_deg)),
        "@REFINEMENTS@": repr([r.to_payload() for r in plan.refinements]),
        "@METRICS@": repr(list(plan.metrics)),
        "@NODE_BUDGET@": repr(int(plan.node_budget)),
        "@QUALITY_PLOTS@": json.dumps(plan.quality_plots),
        "@USE_ADAPTIVE_SIZING@": "True" if plan.use_adaptive_sizing else "False",
        "@MESH_OPTIMIZATION@": "True" if plan.mesh_optimization else "False",
        "@TARGET_QUALITY@": repr(None if plan.target_quality is None else float(plan.target_quality)),
        "@METHOD@": json.dumps(plan.method),
        "@METHODS@": repr([m.to_payload() for m in plan.methods]),
        "@CUSTOM_WARNING_THRESHOLDS@": repr(
            [[str(k), float(v)] for k, v in plan.custom_warning_thresholds]
        ),
    }
    script = _SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = [token for token in _TOKEN_PATTERN.findall(script) if token != "@ROUND_DIR@"]
    if leftover:
        raise RuntimeError(f"渲染后仍残留未替换占位符: {sorted(set(leftover))}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical 网格脚本不是 ASCII")
    return script


def render_mechanical_mesh_study_setup(plans: Sequence[tuple[str, MechanicalMeshPlan]]) -> str:
    """Render one IronPython script that meshes all levels in a single session."""
    items = list(plans)
    if not items:
        raise ValueError("study plans 不能为空")
    seen: set[str] = set()
    payloads: list[dict[str, Any]] = []
    templates: set[str] = set()
    domain: str | None = None
    for level, plan in items:
        if not isinstance(level, str) or not level or not level.isascii() or not level.replace("_", "").isalnum():
            raise ValueError(f"level 名必须是非空 ASCII 字母数字下划线: {level!r}")
        if level in seen:
            raise ValueError(f"level 重复: {level!r}")
        seen.add(level)
        plan.validate()
        templates.add(plan.template)
        if domain is None:
            domain = plan.domain
        elif plan.domain != domain:
            raise ValueError("同一 study 中的 plans 必须属于同一 domain")
        payloads.append(
            {
                "level": level,
                "global_size_mm": float(plan.global_size_mm),
                "growth_rate": float(plan.growth_rate),
                "element_order": plan.element_order,
                "capture_curvature": bool(plan.capture_curvature),
                "curvature_normal_angle_deg": float(plan.curvature_normal_angle_deg),
                "refinements": [r.to_payload() for r in plan.refinements],
                "metrics": list(plan.metrics),
                "node_budget": int(plan.node_budget),
                "quality_plots": plan.quality_plots,
                "method": plan.method,
                "methods": [m.to_payload() for m in plan.methods],
                "use_adaptive_sizing": bool(plan.use_adaptive_sizing),
                "mesh_optimization": bool(plan.mesh_optimization),
                "target_quality": None if plan.target_quality is None else float(plan.target_quality),
                "gate_mode": plan.gate_mode,
                "custom_warning_thresholds": [[str(k), float(v)] for k, v in plan.custom_warning_thresholds],
            }
        )
    if len(templates) != 1:
        raise ValueError(f"同一 study 中的 plans 必须使用同一 Workbench 模板: {sorted(templates)}")
    replacements = {
        "@DOMAIN@": json.dumps(str(domain)),
        "@TEMPLATE_NAME@": json.dumps(next(iter(templates))),
        "@PLANS@": repr(payloads),
        "@USE_ADAPTIVE_SIZING@": "True" if any(p.get("use_adaptive_sizing") for p in payloads) else "False",
    }
    script = _STUDY_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = [token for token in _TOKEN_PATTERN.findall(script) if token != "@ROUND_DIR@"]
    if leftover:
        raise RuntimeError(f"研究脚本渲染后仍残留未替换占位符: {sorted(set(leftover))}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical 多档网格脚本不是 ASCII")
    return script


def run_mechanical_mesh_study_batch(
    run_dir: str | Path,
    *,
    geometry_file: str | Path,
    plans: Sequence[tuple[str, MechanicalMeshPlan]],
    timeout_s: int = 1800,
    setup_timeout_s: int = 1200,
) -> Any:
    """Launch one Workbench/Mechanical session for all study levels."""
    from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch

    items = list(plans)
    script = render_mechanical_mesh_study_setup(items)
    return run_workbench_mechanical_batch(
        run_dir,
        template=items[0][1].template,
        geometry_file=geometry_file,
        mech_setup_script=script,
        mech_readback_script=None,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s,
        finalize_update=False,
    )


def read_mechanical_mesh_study_result(run_dir: str | Path) -> dict[str, Any]:
    path = Path(run_dir) / "mesh_study_mechanical.json"
    if not path.is_file():
        raise FileNotFoundError(f"Mechanical 多档网格结果不存在: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != "1.0" or not isinstance(data.get("plans"), list):
        raise ValueError(f"Mechanical 多档网格结果 schema 不符合 1.0: {path}")
    return data


def run_mechanical_mesh_batch(
    run_dir: str | Path,
    *,
    geometry_file: str | Path,
    plan: MechanicalMeshPlan,
    timeout_s: int = 900,
    setup_timeout_s: int = 600,
) -> Any:
    """Launch a real mesh-only Workbench batch under the shared solver lease."""
    from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch

    script = render_mechanical_mesh_setup(plan)
    return run_workbench_mechanical_batch(
        run_dir,
        template=plan.template,
        geometry_file=geometry_file,
        mech_setup_script=script,
        mech_readback_script=None,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s,
        finalize_update=False,
    )


def read_mechanical_mesh_result(run_dir: str | Path) -> dict[str, Any]:
    path = Path(run_dir) / "mesh_mechanical_result.json"
    if not path.is_file():
        raise FileNotFoundError(f"Mechanical 网格结果不存在: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != "1.0":
        raise ValueError(f"Mechanical 网格结果 schema 不符合 1.0: {path}")
    return data


def parse_mechanical_length_mm(text: Any) -> float | None:
    """Parse a Mechanical Quantity readback such as '0.002 [m]' into mm.

    Delegates to :func:`common.case_controls.parse_length_mm` so the mesh-only
    backend and ``case.mesh explicit`` share one fail-closed parser (missing
    units, comma decimals and unknown units return ``None``).
    """
    return _parse_length_mm(text)


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text.split()[0])
        except (ValueError, IndexError):
            return None
        return number if math.isfinite(number) else None
    return None


def _as_int(value: Any) -> int | None:
    number = _as_number(value)
    if number is None or not number.is_integer():
        return None
    return int(number)


def _close(actual: float | None, expected: float, *, rel: float = 1e-4, abs_floor: float = 1e-9) -> bool:
    return actual is not None and abs(actual - expected) <= max(abs_floor, rel * abs(expected))


_ORDER_DISPLAY = {"quadratic": "Quadratic", "linear": "Linear", "program_controlled": "ProgramControlled"}
_SIZING_NAMES = {
    "body": ("Body Sizing", "几何体尺寸调整"),
    "face": ("Face Sizing", "面尺寸调整"),
}


def applied_control_checks(plan: MechanicalMeshPlan, result: Mapping[str, Any]) -> dict[str, Any]:
    """Compare planned values against post-mesh readbacks saved by the script.

    Checks global size, element order (before and after GenerateMesh),
    CaptureCurvature, curvature angle, growth rate and for every local sizing:
    kind, name, type, suppressed flag, size, behavior and the readback location
    IDs against the planned entity IDs. Any missing/ERR readback fails closed.
    """
    applied = result.get("applied_global") if isinstance(result.get("applied_global"), Mapping) else {}
    mesh = result.get("mesh") if isinstance(result.get("mesh"), Mapping) else {}
    actual_global = parse_mechanical_length_mm(applied.get("element_size"))
    global_ok = _close(actual_global, float(plan.global_size_mm))

    expected_order = _ORDER_DISPLAY[plan.element_order]
    readback_order = str(applied.get("element_order", "")).strip()
    mesh_order_after = str(mesh.get("element_order", "")).strip()
    if plan.element_order == "program_controlled":
        # The program is allowed to choose the actual order; the setting must
        # still read back as ProgramControlled and the mesh must report an order.
        setting_ok = readback_order == "ProgramControlled"
        mesh_ok = mesh_order_after in ("ProgramControlled", "Quadratic", "Linear")
    else:
        setting_ok = readback_order == expected_order
        mesh_ok = mesh_order_after == expected_order
    order_ok = setting_ok and mesh_ok

    adaptive_raw = applied.get("use_adaptive_sizing")
    adaptive_expected = "True" if plan.use_adaptive_sizing else "False"
    adaptive_ok = adaptive_raw is not None and str(adaptive_raw).strip() == adaptive_expected
    curvature_ok = str(applied.get("capture_curvature", "")).strip() == str(bool(plan.capture_curvature))
    actual_angle = _as_number(applied.get("curvature_normal_angle")) if plan.capture_curvature else None
    angle_ok = True if not plan.capture_curvature else _close(actual_angle, float(plan.curvature_normal_angle_deg), rel=1e-4, abs_floor=1e-3)
    actual_growth = _as_number(applied.get("growth_rate"))
    growth_ok = _close(actual_growth, float(plan.growth_rate), rel=1e-4, abs_floor=1e-4)

    mesh_optimization_ok = True
    readback_mesh_optimization = applied.get("mesh_optimization")
    if plan.mesh_optimization:
        mesh_optimization_ok = str(readback_mesh_optimization).strip() == "True"
    elif readback_mesh_optimization is not None and str(readback_mesh_optimization).strip() == "True":
        mesh_optimization_ok = False
    target_quality_ok = True
    actual_target_quality = _as_number(applied.get("target_quality"))
    if plan.target_quality is not None:
        target_quality_ok = _close(actual_target_quality, float(plan.target_quality), rel=1e-4, abs_floor=1e-6)
    elif plan.mesh_optimization and readback_mesh_optimization is not None:
        # When optimization is on without an explicit target, readback only has to exist / be parseable or default.
        target_quality_ok = True

    expected_methods: list[dict[str, Any]] = []
    if plan.method != "program_controlled":
        expected_methods.append({"method": plan.method, "scope": "all", "body_indices": []})
    for item in plan.methods:
        expected_methods.append(
            {"method": item.method, "scope": "body", "body_indices": [int(x) for x in item.body_indices]}
        )
    observed_methods = result.get("methods") if isinstance(result.get("methods"), list) else []
    methods_ok = len(observed_methods) == len(expected_methods)
    method_details: list[dict[str, Any]] = []
    if expected_methods:
        for expected_m, observed_m in zip(expected_methods, observed_methods):
            rb = observed_m.get("readback", {}) if isinstance(observed_m, Mapping) else {}
            if not isinstance(observed_m, Mapping) or not isinstance(rb, Mapping):
                methods_ok = False
                method_details.append({"expected_method": expected_m["method"], "ok": False, "detail": "observed method is not a mapping"})
                continue
            enum_member, algorithm_member = METHOD_ENUMS[expected_m["method"]]
            actual_method = str(rb.get("method", "")).strip()
            method_readback_ok = actual_method == enum_member or actual_method.endswith("." + str(enum_member))
            if algorithm_member is not None:
                actual_algorithm = str(rb.get("algorithm", "")).strip()
                algorithm_ok = actual_algorithm == algorithm_member or actual_algorithm.endswith("." + str(algorithm_member))
            else:
                algorithm_ok = True
            suppressed_ok = str(rb.get("suppressed", "")).strip() == "False"
            active_ok = str(rb.get("active", "")).strip() == "True"
            selected = observed_m.get("selected_entity_ids")
            location = rb.get("location_ids")
            selected_valid = (
                isinstance(selected, list)
                and bool(selected)
                and all(isinstance(x, int) and not isinstance(x, bool) for x in selected)
            )
            location_valid = (
                selected_valid
                and isinstance(location, list)
                and "location_ids_error" not in rb
                and all(isinstance(x, int) and not isinstance(x, bool) for x in location)
                and bool(location)
            )
            if expected_m["scope"] == "all":
                location_ok = bool(location_valid and set(int(x) for x in location).issubset(set(int(x) for x in selected)))
            else:
                location_ok = bool(
                    location_valid
                    and sorted(int(x) for x in location) == sorted(int(x) for x in selected)
                )
            scope_ok = (
                observed_m.get("scope") == expected_m["scope"]
                and [int(x) for x in (observed_m.get("body_indices") or [])] == expected_m["body_indices"]
            )
            ok = bool(method_readback_ok and algorithm_ok and suppressed_ok and active_ok and location_ok and scope_ok)
            method_details.append(
                {
                    "expected_method": expected_m["method"],
                    "expected_scope": expected_m["scope"],
                    "expected_body_indices": expected_m["body_indices"],
                    "readback_method": actual_method,
                    "readback_name": rb.get("name"),
                    "readback_algorithm": rb.get("algorithm"),
                    "method_ok": bool(method_readback_ok),
                    "algorithm_ok": bool(algorithm_ok),
                    "suppressed_ok": bool(suppressed_ok),
                    "active_ok": bool(active_ok),
                    "scope_ok": bool(scope_ok),
                    "location_ok": bool(location_ok),
                    "selected_entity_ids": selected,
                    "readback_location_ids": location,
                    "ok": ok,
                }
            )
            methods_ok = methods_ok and ok
    elif observed_methods:
        methods_ok = False

    controls_result = result.get("controls") if isinstance(result.get("controls"), list) else []
    raw_body_names = result.get("body_names")
    result_body_names_valid = (
        isinstance(raw_body_names, list)
        and all(isinstance(name, str) and bool(name.strip()) for name in raw_body_names)
    )
    result_body_names = list(raw_body_names) if result_body_names_valid else []
    refinements_ok = len(controls_result) == len(plan.refinements)
    refinement_details: list[dict[str, Any]] = []
    if refinements_ok:
        for expected, observed in zip(plan.refinements, controls_result):
            if not isinstance(observed, Mapping):
                refinements_ok = False
                refinement_details.append({"kind": expected.kind, "ok": False, "detail": "observed control is not a mapping"})
                continue
            rb = observed.get("readback", {}) if isinstance(observed.get("readback"), Mapping) else {}
            selected = observed.get("selected_entity_ids")
            selected_body_names = observed.get("body_names")
            body_names_ok = True
            expected_body_names: list[str] = []
            if expected.kind == "body":
                # body_indices are mapped by the script to live geo body IDs;
                # the readback location IDs must equal those mapped IDs.
                selected_valid = (
                    isinstance(selected, list)
                    and len(selected) == len(expected.body_indices)
                    and all(isinstance(x, int) and not isinstance(x, bool) for x in selected)
                )
                selected_ids = [int(x) for x in selected] if selected_valid else []
                kind_ok = observed.get("kind") == "body" and selected_valid
                observed_names_valid = (
                    isinstance(selected_body_names, list)
                    and len(selected_body_names) == len(expected.body_indices)
                    and all(
                        isinstance(name, str) and bool(name.strip())
                        for name in selected_body_names
                    )
                )
                if not observed_names_valid:
                    body_names_ok = False
                else:
                    body_names_ok = bool(
                        result_body_names_valid
                        and all(
                            bi >= 0
                            and bi < len(result_body_names)
                            and result_body_names[bi] == selected_body_names[position]
                            for position, bi in enumerate(expected.body_indices)
                        )
                    )
                if plan.body_names:
                    if len(plan.body_names) <= max(expected.body_indices, default=-1):
                        expected_body_names = []
                        body_names_ok = False
                    else:
                        expected_body_names = [
                            plan.body_names[bi] for bi in expected.body_indices
                        ]
                        body_names_ok = bool(
                            body_names_ok
                            and result_body_names_valid
                            and result_body_names == list(plan.body_names)
                            and observed_names_valid
                            and list(selected_body_names) == expected_body_names
                        )
            else:
                selected_valid = (
                    isinstance(selected, list)
                    and all(isinstance(x, int) and not isinstance(x, bool) for x in selected)
                    and list(selected) == list(expected.face_ids)
                )
                selected_ids = [int(x) for x in selected] if selected_valid else []
                kind_ok = observed.get("kind") == "face" and selected_valid
            actual_size = parse_mechanical_length_mm(rb.get("element_size"))
            size_ok = _close(actual_size, float(expected.size_mm))
            behavior_ok = str(rb.get("behavior", "")).strip().lower() == expected.behavior
            name_actual = str(rb.get("name", "")).strip()
            # Mechanical may localize object names (observed zh-CN: 几何体尺寸调整/面尺寸调整).
            name_ok = name_actual in _SIZING_NAMES[expected.kind]
            type_ok = str(rb.get("type", "")).strip() == "ElementSize"
            suppressed_ok = str(rb.get("suppressed", "")).strip() == "False"
            before_rb = (
                observed.get("readback_before_mesh")
                if isinstance(observed.get("readback_before_mesh"), Mapping)
                else {}
            )
            location = rb.get("location_ids")
            location_after_ok = (
                isinstance(location, list)
                and "location_ids_error" not in rb
                and all(isinstance(x, int) and not isinstance(x, bool) for x in location)
                and bool(selected_ids)
                and sorted(int(x) for x in location) == sorted(selected_ids)
            )
            before_location = before_rb.get("location_ids")
            location_before_ok = (
                isinstance(before_location, list)
                and "location_ids_error" not in before_rb
                and all(isinstance(x, int) and not isinstance(x, bool) for x in before_location)
                and bool(selected_ids)
                and sorted(int(x) for x in before_location) == sorted(selected_ids)
            )
            # v252 quirk: after GenerateMesh a face sizing may read back Location.Ids
            # as an empty list.  Accept the pre-mesh binding in that specific case
            # (same rule as case_controls.py for the case.mesh path).
            location_fallback_used = bool(
                not location_after_ok
                and isinstance(location, list)
                and len(location) == 0
                and location_before_ok
            )
            location_ok = bool(location_after_ok or location_fallback_used)
            ok = bool(kind_ok and body_names_ok and size_ok and behavior_ok and name_ok and type_ok and suppressed_ok and location_ok)
            refinement_details.append(
                {
                    "kind": expected.kind,
                    "kind_and_selection_ok": bool(kind_ok),
                    "body_names_ok": bool(body_names_ok),
                    "expected_body_names": expected_body_names,
                    "selected_body_names": selected_body_names if isinstance(selected_body_names, list) else [],
                    "requested_size_mm": float(expected.size_mm),
                    "readback_size_mm": actual_size,
                    "size_ok": bool(size_ok),
                    "requested_behavior": expected.behavior,
                    "readback_behavior": rb.get("behavior"),
                    "behavior_ok": bool(behavior_ok),
                    "readback_name": name_actual,
                    "name_ok": bool(name_ok),
                    "readback_type": rb.get("type"),
                    "type_ok": bool(type_ok),
                    "readback_suppressed": rb.get("suppressed"),
                    "suppressed_ok": bool(suppressed_ok),
                    "selected_entity_ids": selected_ids,
                    "readback_location_ids": location,
                    "readback_before_mesh_location_ids": before_location,
                    "location_fallback_used": location_fallback_used,
                    "location_ok": bool(location_ok),
                    "ok": ok,
                }
            )
            refinements_ok = refinements_ok and ok

    return {
        "global_size_ok": bool(global_ok),
        "requested_global_size_mm": float(plan.global_size_mm),
        "readback_global_size_mm": actual_global,
        "element_order_ok": bool(order_ok),
        "element_order_setting_ok": bool(setting_ok),
        "element_order_mesh_ok": bool(mesh_ok),
        "requested_element_order": plan.element_order,
        "readback_element_order": readback_order,
        "readback_mesh_element_order": mesh_order_after,
        "use_adaptive_sizing_ok": bool(adaptive_ok),
        "readback_use_adaptive_sizing": adaptive_raw,
        "capture_curvature_ok": bool(curvature_ok),
        "requested_capture_curvature": bool(plan.capture_curvature),
        "readback_capture_curvature": applied.get("capture_curvature"),
        "curvature_angle_ok": bool(angle_ok),
        "requested_curvature_normal_angle_deg": float(plan.curvature_normal_angle_deg),
        "readback_curvature_normal_angle_deg": actual_angle,
        "growth_rate_ok": bool(growth_ok),
        "requested_growth_rate": float(plan.growth_rate),
        "readback_growth_rate": actual_growth,
        "mesh_optimization_ok": bool(mesh_optimization_ok),
        "requested_mesh_optimization": bool(plan.mesh_optimization),
        "readback_mesh_optimization": readback_mesh_optimization,
        "target_quality_ok": bool(target_quality_ok),
        "requested_target_quality": None if plan.target_quality is None else float(plan.target_quality),
        "readback_target_quality": actual_target_quality,
        "methods_ok": bool(methods_ok),
        "method_details": method_details,
        "refinements_ok": bool(refinements_ok),
        "refinement_details": refinement_details,
        "all_ok": bool(global_ok and order_ok and adaptive_ok and curvature_ok and angle_ok and growth_ok and mesh_optimization_ok and target_quality_ok and methods_ok and refinements_ok),
    }


def normalized_mesh_stats(result: Mapping[str, Any]) -> dict[str, Any]:
    mesh = result.get("mesh") if isinstance(result.get("mesh"), Mapping) else {}
    return {
        "nodes": _as_int(mesh.get("nodes")),
        "elements": _as_int(mesh.get("elements")),
        "element_order": mesh.get("element_order"),
        "element_size": mesh.get("element_size"),
        "solid_elements": mesh.get("solid_elements"),
        "shell_elements": mesh.get("shell_elements"),
    }
