"""Single source for shared IronPython 2.7 Mechanical mesh snippets.

The mesh-only backend (``mechanical_mesh.py`` single-plan and multi-level
study scripts) and the case-level ``mesh_script.py`` block used to carry three
copies of the same Mechanical helpers, control creation, metric readback and
custom warning-threshold code.  This module generates that code once as
IronPython 2.7 compatible ASCII source, so a fix (for example the v252
``CaptureCurvature``/``ElementSize`` ordering or the failure-rollback check for
custom thresholds) only has to be made here.

Generated scripts must stay compatible with IronPython 2.7 (no Python 3-only
syntax) and must be pure ASCII; callers still perform their own placeholder and
ASCII checks after rendering.
"""

from __future__ import annotations

from functools import lru_cache

from ..common.methods import METHOD_ENUMS
from ..common.quality import QUALITY_METRICS

SHARED_LIBRARY_PLACEHOLDER = "@SHARED_IRONPYTHON_LIBRARY@"


def _method_table_literal() -> str:
    rows: list[str] = []
    for name in sorted(METHOD_ENUMS):
        if name == "program_controlled":
            continue
        enum_member, algorithm_member = METHOD_ENUMS[name]
        rows.append(
            "        %s: (%s, %s),"
            % (repr(name), repr(enum_member), repr(algorithm_member))
        )
    return "\n".join(rows)


def render_common_helpers(
    *,
    text_fn: str = "clean",
    limit_fn: str = "limit_number",
    safe_attr_fn: str = "safe_attr",
) -> list[str]:
    """IronPython text/number/attribute cleanup helpers."""
    return [
        "def %s(v):" % text_fn,
        "    try:",
        '        return unicode(v).replace(u"\\x00", u"").strip()',
        "    except Exception:",
        "        try:",
        "            return str(v)",
        "        except Exception:",
        '            return "<unprintable>"',
        "def %s(value):" % limit_fn,
        "    try:",
        "        return float(value)",
        "    except Exception:",
        "        pass",
        "    try:",
        "        text = %s(value)" % text_fn,
        "        if not text:",
        "            return None",
        "        return float(text.split()[0])",
        "    except Exception:",
        "        return None",
        "def %s(obj, name):" % safe_attr_fn,
        "    try:",
        "        return %s(getattr(obj, name))" % text_fn,
        "    except Exception as exc:",
        '        return "ERR " + repr(exc)',
    ]


def render_json_value_fn(func_name: str = "_mesh_json_value", text_fn: str = "_mesh_text") -> list[str]:
    """JSON-friendly value coercion (numeric first, then text)."""
    return [
        "def %s(value):" % func_name,
        "    try:",
        "        return float(value)",
        "    except Exception:",
        "        pass",
        "    try:",
        "        return %s(value)" % text_fn,
        "    except Exception:",
        '        return "<unprintable>"',
    ]


def render_write_text_fn(func_name: str = "write_text") -> list[str]:
    return [
        "def %s(path, text):" % func_name,
        '    fh = open(path, "wb")',
        "    try:",
        '        fh.write(unicode(text).encode("utf-8"))',
        "    finally:",
        "        fh.close()",
    ]


def render_method_helpers(
    *,
    method_enum_fn: str = "method_enum_names",
    read_methods_fn: str = "read_methods",
    safe_attr_fn: str = "safe_attr",
) -> list[str]:
    lines = [
        "def %s(name):" % method_enum_fn,
        "    table = {",
        _method_table_literal(),
        "    }",
        "    return table.get(name, (None, None))",
        "def %s(method_objects, method_specs):" % read_methods_fn,
        "    records = []",
        "    for idx in range(len(method_objects)):",
        "        mobj = method_objects[idx]",
        "        rb = {",
        '            "name": %s(mobj, "Name"),' % safe_attr_fn,
        '            "method": %s(mobj, "Method"),' % safe_attr_fn,
        '            "algorithm": %s(mobj, "Algorithm"),' % safe_attr_fn,
        '            "suppressed": %s(mobj, "Suppressed"),' % safe_attr_fn,
        '            "active": %s(mobj, "Active"),' % safe_attr_fn,
        "        }",
        "        try:",
        '            rb["location_ids"] = [int(mid) for mid in mobj.Location.Ids]',
        "        except Exception as exc:",
        '            rb["location_ids_error"] = repr(exc)',
        "        records.append({",
        '            "method": method_specs[idx]["method"],',
        '            "scope": method_specs[idx]["scope"],',
        '            "body_indices": method_specs[idx]["body_indices"],',
        '            "selected_entity_ids": method_specs[idx]["selected_entity_ids"],',
        '            "readback": rb,',
        "        })",
        "    return records",
    ]
    return lines


def render_global_readback_fn(
    func_name: str = "read_global_readback",
    *,
    text_fn: str = "clean",
    safe_attr_fn: str = "safe_attr",
) -> list[str]:
    return [
        "def %s(mesh, capture_curvature, include_smoothing=False):" % func_name,
        "    rb = {",
        '        "element_size": %s(mesh.ElementSize),' % text_fn,
        '        "element_order": %s(mesh.ElementOrder),' % text_fn,
        '        "use_adaptive_sizing": %s(mesh, "UseAdaptiveSizing"),' % safe_attr_fn,
        '        "capture_curvature": %s(mesh.CaptureCurvature),' % text_fn,
        '        "curvature_normal_angle": %s(mesh.CurvatureNormalAngle) if capture_curvature else None,' % text_fn,
        '        "growth_rate": %s(mesh.GrowthRate),' % text_fn,
        '        "mesh_optimization": %s(mesh, "MeshOptimization"),' % safe_attr_fn,
        '        "target_quality": %s(mesh, "TargetQuality"),' % safe_attr_fn,
        "    }",
        "    if include_smoothing:",
        '        rb["smoothing"] = %s(mesh, "Smoothing")' % safe_attr_fn,
        "    return rb",
    ]


def render_sizing_readback_fn(
    func_name: str = "read_sizing_readback",
    *,
    text_fn: str = "clean",
) -> list[str]:
    return [
        "def %s(sizing):" % func_name,
        "    rb = {",
        '        "name": %s(getattr(sizing, "Name", "")),' % text_fn,
        '        "type": %s(getattr(sizing, "Type", "")),' % text_fn,
        '        "element_size": %s(getattr(sizing, "ElementSize", "")),' % text_fn,
        '        "behavior": %s(getattr(sizing, "Behavior", "")),' % text_fn,
        '        "suppressed": %s(getattr(sizing, "Suppressed", "")),' % text_fn,
        "    }",
        "    try:",
        '        rb["location_ids"] = [int(i) for i in sizing.Location.Ids]',
        "    except Exception as exc:",
        '        rb["location_ids_error"] = repr(exc)',
        "    return rb",
    ]


def render_method_specs_fn(func_name: str = "build_method_specs") -> list[str]:
    return [
        "def %s(bodies, method_name, methods):" % func_name,
        "    method_specs = []",
        '    if method_name != "program_controlled":',
        '        method_specs.append({"method": method_name, "scope": "all", "body_indices": [], "selected_entity_ids": [int(b.GetGeoBody().Id) for b in bodies]})',
        "    for _ms in methods:",
        "        _ids = []",
        '        for _mbi in _ms["body_indices"]:',
        "            _bi = int(_mbi)",
        "            if _bi < 0 or _bi >= len(bodies):",
        '                raise RuntimeError("method body index out of range: %d (body count=%d)" % (_bi, len(bodies)))',
        "            _ids.append(int(bodies[_bi].GetGeoBody().Id))",
        '        method_specs.append({"method": _ms["method"], "scope": "body", "body_indices": [int(x) for x in _ms["body_indices"]], "selected_entity_ids": _ids})',
        "    return method_specs",
    ]


def render_create_method_controls_fn(
    func_name: str = "create_method_controls",
    *,
    method_enum_fn: str = "method_enum_names",
) -> list[str]:
    return [
        "def %s(mesh, method_specs):" % func_name,
        "    method_objects = []",
        "    for _mrec in method_specs:",
        "        mobj = mesh.AddAutomaticMethod()",
        "        method_objects.append(mobj)",
        "        _sel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)",
        '        _sel.Ids = _mrec["selected_entity_ids"]',
        "        mobj.Location = _sel",
        '        _enum_member, _algo_member = %s(_mrec["method"])' % method_enum_fn,
        "        if _enum_member is None:",
        '            raise RuntimeError("unsupported mesh method: " + str(_mrec["method"]))',
        "        mobj.Method = getattr(MethodType, _enum_member)",
        "        if _algo_member is not None:",
        "            mobj.Algorithm = getattr(MeshMethodAlgorithm, _algo_member)",
        "    return method_objects",
    ]


def render_create_sizing_controls_fn(
    func_name: str = "create_sizing_controls",
    *,
    text_fn: str = "clean",
) -> list[str]:
    return [
        "def %s(mesh, bodies, refinements):" % func_name,
        "    control_objects = []",
        "    selected_ids = []",
        "    selected_body_names = []",
        "    for ri in range(len(refinements)):",
        "        spec = refinements[ri]",
        "        sizing = mesh.AddSizing()",
        "        selected_for_control = []",
        '        if spec["kind"] == "body":',
        "            ids = []",
        '            for body_index in spec["body_indices"]:',
        "                bi = int(body_index)",
        "                if bi < 0 or bi >= len(bodies):",
        '                    raise RuntimeError("body index out of range: %d (body count=%d)" % (bi, len(bodies)))',
        "                ids.append(int(bodies[bi].GetGeoBody().Id))",
        '                selected_for_control.append(%s(getattr(bodies[bi], "Name", "")))' % text_fn,
        '        elif spec["kind"] == "face":',
        '            ids = [int(x) for x in spec["face_ids"]]',
        "        else:",
        '            raise RuntimeError("unsupported refinement kind: " + str(spec["kind"]))',
        "        selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)",
        "        selection.Ids = ids",
        "        sizing.Location = selection",
        '        sizing.ElementSize = Quantity(float(spec["size_mm"]), "mm")',
        '        if spec["behavior"] == "hard":',
        "            sizing.Behavior = SizingBehavior.Hard",
        "        else:",
        "            sizing.Behavior = SizingBehavior.Soft",
        "        control_objects.append(sizing)",
        "        selected_ids.append(ids)",
        "        selected_body_names.append(selected_for_control)",
        "    return control_objects, selected_ids, selected_body_names",
    ]


def render_build_control_records_fn(
    func_name: str = "build_control_records",
    *,
    readback_fn: str = "read_sizing_readback",
) -> list[str]:
    return [
        "def %s(specs, selected_ids, selected_body_names, control_objects, before_readbacks=None):" % func_name,
        "    if len(selected_ids) != len(specs) or len(selected_ids) != len(control_objects):",
        '        raise RuntimeError("build_control_records length mismatch: selected=%d specs=%d objects=%d" % (len(selected_ids), len(specs), len(control_objects)))',
        "    records = []",
        "    for ci in range(len(control_objects)):",
        "        if before_readbacks is not None:",
        "            rb = before_readbacks[ci]",
        "        else:",
        "            rb = %s(control_objects[ci])" % readback_fn,
        "        rec = {",
        '            "kind": specs[ci]["kind"],',
        '            "intended_size_mm": float(specs[ci]["size_mm"]),',
        '            "intended_behavior": specs[ci]["behavior"],',
        '            "selected_entity_ids": selected_ids[ci],',
        '            "body_names": selected_body_names[ci],',
        '            "readback": rb,',
        "        }",
        "        if before_readbacks is not None:",
        '            rec["readback_before_mesh"] = before_readbacks[ci]',
        "        records.append(rec)",
        "    return records",
    ]


def render_read_controls_fn(
    func_name: str = "read_controls",
    *,
    build_fn: str = "build_control_records",
) -> list[str]:
    """Backward-compatible wrapper around ``build_control_records``."""
    return [
        "def %s(controls, specs, control_objects, selected_body_names=None):" % func_name,
        "    if len(controls) != len(specs) or len(controls) != len(control_objects):",
        '        raise RuntimeError("read_controls length mismatch: selected=%d specs=%d objects=%d" % (len(controls), len(specs), len(control_objects)))',
        "    if selected_body_names is None:",
        "        selected_body_names = [[] for _ci in range(len(control_objects))]",
        "    return %s(specs, controls, selected_body_names, control_objects)" % build_fn,
    ]


def render_read_quality_metrics_fn(func_name: str = "read_quality_metrics") -> list[str]:
    """Read per-metric min/max/avg/stddev, resetting MeshMetric in a finally."""
    return [
        "def %s(mesh, metric_names, convert, preset_metric_name=False):" % func_name,
        "    metrics = {}",
        "    compute_warning = None",
        "    try:",
        "        try:",
        "            mesh.ComputeMeshQualityMetrics()",
        "        except Exception as exc:",
        "            compute_warning = repr(exc)",
        "        for name in metric_names:",
        '            rec = {"metric": name} if preset_metric_name else {}',
        "            try:",
        "                enum_val = getattr(MeshMetricType, name)",
        "                mesh.MeshMetric = enum_val",
        '                rec["metric"] = convert(mesh.MeshMetric)',
        "                for attr, key in (",
        '                    ("Minimum", "minimum"),',
        '                    ("Maximum", "maximum"),',
        '                    ("Average", "average"),',
        '                    ("StandardDeviation", "standard_deviation"),',
        "                ):",
        "                    rec[key] = convert(getattr(mesh, attr))",
        "            except Exception as exc:",
        '                rec["error"] = repr(exc)',
        "            metrics[name] = rec",
        "    finally:",
        "        try:",
        '            mesh.MeshMetric = getattr(MeshMetricType, "None")',
        "        except Exception:",
        "            pass",
        "    return metrics, compute_warning",
    ]


def render_read_ansys_quality_stats_fn(func_name: str = "read_ansys_quality_stats") -> list[str]:
    """Read ANSYS-native quality counts / limits for each requested metric."""
    return [
        "def %s(mesh, metric_names, convert):" % func_name,
        "    ansys_stats = {}",
        "    for name in metric_names:",
        "        rec = {}",
        "        try:",
        "            enum_val = getattr(MeshMetricType, name)",
        "            for method, key in (",
        '                ("GetVolumeMeshQualityCountFailed", "count_failed"),',
        '                ("GetVolumeMeshQualityPercentageFailed", "percentage_failed"),',
        '                ("GetVolumeMeshQualityWarningCountFailed", "warning_count"),',
        '                ("GetVolumeMeshQualityWarningPercentageFailed", "warning_percentage_failed"),',
        '                ("GetVolumeMeshQualityErrorLimit", "error_limit"),',
        '                ("GetVolumeMeshQualityWarningLimit", "warning_limit"),',
        '                ("GetVolumeMeshQualityErrorLimitIsDefault", "error_limit_is_default"),',
        '                ("GetVolumeMeshQualityWarningLimitIsDefault", "warning_limit_is_default"),',
        "            ):",
        "                try:",
        "                    rec[key] = convert(getattr(mesh, method)(enum_val))",
        "                except Exception as exc:",
        '                    rec[key + "_error"] = repr(exc)',
        "        except Exception as exc:",
        '            rec["error"] = repr(exc)',
        "        ansys_stats[name] = rec",
        "    return ansys_stats",
    ]


def render_read_custom_exceedance_fn(func_name: str = "read_custom_exceedance") -> list[str]:
    """Apply/read/restore custom warning limits and read exceedance counts.

    The applied-limit readback must match the requested threshold; the old
    limit is always restored in ``finally`` and the restore is verified.
    """
    return [
        "def %s(mesh, custom_warning_thresholds, convert, limit_fn):" % func_name,
        "    custom_exceedance = {}",
        "    for _mesh_cm_name, _mesh_cm_limit in custom_warning_thresholds:",
        '        _mesh_cm_rec = {"threshold": float(_mesh_cm_limit)}',
        "        try:",
        "            _mesh_cm_enum = getattr(MeshMetricType, _mesh_cm_name)",
        "            _mesh_cm_old = mesh.GetVolumeMeshQualityWarningLimit(_mesh_cm_enum)",
        "            try:",
        "                mesh.SetVolumeMeshQualityWarningLimit(_mesh_cm_enum, float(_mesh_cm_limit))",
        "                _mesh_cm_applied_raw = mesh.GetVolumeMeshQualityWarningLimit(_mesh_cm_enum)",
        '                _mesh_cm_rec["applied_limit"] = convert(_mesh_cm_applied_raw)',
        "                _mesh_cm_applied = limit_fn(_mesh_cm_applied_raw)",
        "                if _mesh_cm_applied is None or abs(_mesh_cm_applied - float(_mesh_cm_limit)) > max(1e-12, 1e-9 * max(1.0, abs(float(_mesh_cm_limit)))):",
        '                    raise RuntimeError("mesh quality warning limit not applied: " + str(_mesh_cm_name) + " requested=" + repr(float(_mesh_cm_limit)) + " applied=" + repr(_mesh_cm_applied_raw))',
        '                _mesh_cm_rec["warning_count"] = convert(mesh.GetVolumeMeshQualityWarningCountFailed(_mesh_cm_enum))',
        '                _mesh_cm_rec["warning_percentage"] = convert(mesh.GetVolumeMeshQualityWarningPercentageFailed(_mesh_cm_enum))',
        "            finally:",
        "                mesh.SetVolumeMeshQualityWarningLimit(_mesh_cm_enum, _mesh_cm_old)",
        "                try:",
        "                    _mesh_cm_restored = mesh.GetVolumeMeshQualityWarningLimit(_mesh_cm_enum)",
        "                    _mesh_cm_old_num = limit_fn(_mesh_cm_old)",
        "                    _mesh_cm_restored_num = limit_fn(_mesh_cm_restored)",
        "                    if _mesh_cm_old_num is None or _mesh_cm_restored_num is None:",
        '                        _mesh_cm_rec["restore_error"] = "mesh quality warning limit restore unreadable: old=" + repr(_mesh_cm_old) + " restored=" + repr(_mesh_cm_restored)',
        "                    elif abs(_mesh_cm_restored_num - _mesh_cm_old_num) > max(1e-12, 1e-9 * max(1.0, abs(_mesh_cm_old_num))):",
        '                        _mesh_cm_rec["restore_error"] = "mesh quality warning limit restore mismatch: old=" + repr(_mesh_cm_old) + " restored=" + repr(_mesh_cm_restored)',
        "                except Exception as exc:",
        '                    _mesh_cm_rec["restore_error"] = repr(exc)',
        "        except Exception as exc:",
        '            _mesh_cm_rec["error"] = repr(exc)',
        "        custom_exceedance[_mesh_cm_name] = _mesh_cm_rec",
        "    return custom_exceedance",
    ]


@lru_cache(maxsize=1)
def render_ironpython_library() -> str:
    """Return the shared helper/control/metric/threshold library for templates."""
    lines: list[str] = []
    lines.extend(render_common_helpers())
    lines.extend(render_write_text_fn())
    lines.extend(render_method_helpers())
    lines.extend(render_global_readback_fn())
    lines.extend(render_sizing_readback_fn())
    lines.extend(render_method_specs_fn())
    lines.extend(render_create_method_controls_fn())
    lines.extend(render_create_sizing_controls_fn())
    lines.extend(render_build_control_records_fn())
    lines.extend(render_read_controls_fn())
    lines.extend(render_read_quality_metrics_fn())
    lines.extend(render_read_ansys_quality_stats_fn())
    lines.extend(render_read_custom_exceedance_fn())
    return "\n".join(lines) + "\n"


def render_mesh_script_quality_helpers() -> list[str]:
    """Return helper/metric/threshold definitions for mesh_script.py blocks."""
    lines: list[str] = []
    lines.extend(
        render_common_helpers(
            text_fn="_mesh_text",
            limit_fn="_mesh_limit_number",
            safe_attr_fn="_mesh_safe_text",
        )
    )
    lines.extend(render_json_value_fn("_mesh_json_value", "_mesh_text"))
    lines.extend(render_read_quality_metrics_fn("_mesh_read_quality_metrics"))
    lines.extend(render_read_ansys_quality_stats_fn("_mesh_read_ansys_quality_stats"))
    lines.extend(render_read_custom_exceedance_fn("_mesh_read_custom_exceedance"))
    return lines


__all__ = [
    "METHOD_ENUMS",
    "QUALITY_METRICS",
    "SHARED_LIBRARY_PLACEHOLDER",
    "render_build_control_records_fn",
    "render_common_helpers",
    "render_create_method_controls_fn",
    "render_create_sizing_controls_fn",
    "render_global_readback_fn",
    "render_ironpython_library",
    "render_json_value_fn",
    "render_mesh_script_quality_helpers",
    "render_method_helpers",
    "render_method_specs_fn",
    "render_read_ansys_quality_stats_fn",
    "render_read_controls_fn",
    "render_read_custom_exceedance_fn",
    "render_read_quality_metrics_fn",
    "render_sizing_readback_fn",
    "render_write_text_fn",
]
