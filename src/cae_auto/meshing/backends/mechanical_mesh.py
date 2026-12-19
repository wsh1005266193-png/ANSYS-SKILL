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
                if isinstance(fid, bool) or not isinstance(fid, int) or fid < 0:
                    raise ValueError(f"face_ids 只能含非负整数，实际含 {fid!r}")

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


def clean(v):
    try:
        return unicode(v).replace(u"\x00", u"").strip()
    except Exception:
        return str(v)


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
    mesh.UseAdaptiveSizing = False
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

    controls = []
    control_objects = []
    for idx in range(len(REFINEMENTS)):
        spec = REFINEMENTS[idx]
        sizing = mesh.AddSizing()
        control_objects.append(sizing)
        if spec["kind"] == "body":
            ids = []
            for body_index in spec["body_indices"]:
                bi = int(body_index)
                if bi < 0 or bi >= len(bodies):
                    raise RuntimeError("body index out of range: %d (body count=%d)" % (bi, len(bodies)))
                ids.append(int(bodies[bi].GetGeoBody().Id))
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
    }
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
                    ("GetVolumeMeshQualityErrorLimit", "error_limit"),
                    ("GetVolumeMeshQualityWarningLimit", "warning_limit"),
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


def read_controls(controls, specs, control_objects):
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
    mesh.UseAdaptiveSizing = False
    control_objects = []
    t_session = time.time()

    for pi in range(len(PLANS)):
        spec = PLANS[pi]
        level = spec["level"]
        rec = {"level": level, "requested": spec, "errors": []}
        t_level = time.time()

        # remove previous level's sizing controls, then clear generated mesh
        for old in control_objects:
            try:
                old.Delete()
            except Exception as exc:
                rec["errors"].append("delete_sizing_control: " + repr(exc))
        control_objects = []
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

        selected_ids = []
        for ri in range(len(spec["refinements"])):
            r = spec["refinements"][ri]
            sizing = mesh.AddSizing()
            if r["kind"] == "body":
                ids = []
                for body_index in r["body_indices"]:
                    bi = int(body_index)
                    if bi < 0 or bi >= len(bodies):
                        raise RuntimeError("body index out of range: %d (body count=%d)" % (bi, len(bodies)))
                    ids.append(int(bodies[bi].GetGeoBody().Id))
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

        mesh.ElementSize = Quantity(float(spec["global_size_mm"]), "mm")
        rec["applied_global_before_mesh"] = {
            "element_size": clean(mesh.ElementSize),
            "element_order": clean(mesh.ElementOrder),
            "use_adaptive_sizing": safe_attr(mesh, "UseAdaptiveSizing"),
            "capture_curvature": clean(mesh.CaptureCurvature),
            "curvature_normal_angle": clean(mesh.CurvatureNormalAngle) if spec["capture_curvature"] else None,
            "growth_rate": clean(mesh.GrowthRate),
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
        }
        rec["controls"] = read_controls(selected_ids, spec["refinements"], control_objects)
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
                    ("GetVolumeMeshQualityErrorLimit", "error_limit"),
                    ("GetVolumeMeshQualityWarningLimit", "warning_limit"),
                ):
                    try:
                        astat[key] = clean(getattr(mesh, method)(enum_val))
                    except Exception as exc:
                        astat[key + "_error"] = repr(exc)
            except Exception as exc:
                astat["error"] = repr(exc)
            ansys_stats[name] = astat
        rec["ansys_quality_stats"] = ansys_stats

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
            }
        )
    if len(templates) != 1:
        raise ValueError(f"同一 study 中的 plans 必须使用同一 Workbench 模板: {sorted(templates)}")
    replacements = {
        "@DOMAIN@": json.dumps(str(domain)),
        "@TEMPLATE_NAME@": json.dumps(next(iter(templates))),
        "@PLANS@": repr(payloads),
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


_QTY = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_mechanical_length_mm(text: Any) -> float | None:
    """Parse a Mechanical Quantity readback such as '0.002 [m]' into mm."""
    if not isinstance(text, str):
        return None
    match = _QTY.match(text)
    if not match:
        return None
    value = float(match.group(1))
    unit = (match.group(2) or "mm").strip().lower()
    factors = {
        "m": 1000.0,
        "mm": 1.0,
        "cm": 10.0,
        "um": 0.001,
        "micron": 0.001,
        "in": 25.4,
        "ft": 304.8,
    }
    if unit not in factors:
        return None
    return value * factors[unit]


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
_SIZING_NAME = {"body": "Body Sizing", "face": "Face Sizing"}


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
    # Explicit global ElementSize is only honored when adaptive sizing is off;
    # anything other than a readback of False fails closed.
    adaptive_ok = adaptive_raw is not None and str(adaptive_raw).strip() == "False"
    curvature_ok = str(applied.get("capture_curvature", "")).strip() == str(bool(plan.capture_curvature))
    actual_angle = _as_number(applied.get("curvature_normal_angle")) if plan.capture_curvature else None
    angle_ok = True if not plan.capture_curvature else _close(actual_angle, float(plan.curvature_normal_angle_deg), rel=1e-4, abs_floor=1e-3)
    actual_growth = _as_number(applied.get("growth_rate"))
    growth_ok = _close(actual_growth, float(plan.growth_rate), rel=1e-4, abs_floor=1e-4)

    controls_result = result.get("controls") if isinstance(result.get("controls"), list) else []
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
            name_ok = name_actual == _SIZING_NAME[expected.kind]
            type_ok = str(rb.get("type", "")).strip() == "ElementSize"
            suppressed_ok = str(rb.get("suppressed", "")).strip() == "False"
            location = rb.get("location_ids")
            location_ok = (
                isinstance(location, list)
                and "location_ids_error" not in rb
                and all(isinstance(x, int) and not isinstance(x, bool) for x in location)
                and bool(selected_ids)
                and sorted(int(x) for x in location) == sorted(selected_ids)
            )
            ok = bool(kind_ok and size_ok and behavior_ok and name_ok and type_ok and suppressed_ok and location_ok)
            refinement_details.append(
                {
                    "kind": expected.kind,
                    "kind_and_selection_ok": bool(kind_ok),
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
        "refinements_ok": bool(refinements_ok),
        "refinement_details": refinement_details,
        "all_ok": bool(global_ok and order_ok and adaptive_ok and curvature_ok and angle_ok and growth_ok and refinements_ok),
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
