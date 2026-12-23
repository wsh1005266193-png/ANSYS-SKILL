"""Shared IronPython 2.7 mesh-generation block for Mechanical setup scripts.

All 15 ANSYS Mechanical setup templates used to inline the same three-line
mesh block (``UseAdaptiveSizing=False`` / global ``ElementSize`` /
``GenerateMesh()``).  This module is the single source of that block and can
optionally emit case-level mesh controls (element order, curvature capture,
growth rate, body/face local refinements and a ``mesh_extra.json`` quality
probe) while preserving the exact legacy output when no options are given.

The generated code is pure ASCII and IronPython 2.7 compatible.  It assumes
the surrounding setup script already defines the ANSYS globals (``ExtAPI``,
``Quantity``, ``DataModelObjectCategory``, ``SelectionTypeEnum``,
``SizingBehavior``, ``ElementOrder``, ``MeshMetricType``) plus module globals
``ELEMENT_SIZE_MM``, ``RD``, ``os`` and ``json``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

MESH_CONTROLS_MARKER = "CAE_MESH_CONTROLS_APPLIED"

_ELEMENT_ORDER_ENUM = {
    "linear": "ElementOrder.Linear",
    "quadratic": "ElementOrder.Quadratic",
    "program_controlled": "ElementOrder.ProgramControlled",
}
_QUALITY_METRICS = ("ElementQuality", "Skewness", "AspectRatio", "JacobianRatio")
_METHOD_ENUMS = {
    "automatic": ("Automatic", None),
    "sweep": ("Sweep", None),
    "hex_dominant": ("HexDominant", None),
    "multi_zone": ("MultiZone", None),
    "tetra_patch_conforming": ("AllTriAllTet", "PatchConforming"),
    "tetra_patch_independent": ("AllTriAllTet", "PatchIndependent"),
}


@dataclass(frozen=True)
class MeshOptions:
    """Case-level mesh controls layered on top of the global element size."""

    growth_rate: float | None = None
    capture_curvature: bool | None = None
    curvature_normal_angle_deg: float | None = None
    element_order: str | None = None  # "linear" | "quadratic" | "program_controlled"
    refinements: tuple[dict, ...] = ()  # {"target": "body"|"face", "ids": [...], "size_mm": ..., "behavior": "soft"|"hard"}
    write_quality: bool = True
    method: str = "program_controlled"
    methods: tuple[dict, ...] = ()  # {"method": ..., "body_indices": [...]}
    use_adaptive_sizing: bool = False
    mesh_optimization: bool = False
    target_quality: float | None = None
    custom_warning_thresholds: tuple[tuple[str, float], ...] = ()
    auto_retry: bool = False


def _quality_lines(options: MeshOptions | None = None) -> list[str]:
    """Return the relative-indented lines that write ``mesh_extra.json``."""
    opts = options if isinstance(options, MeshOptions) else MeshOptions()
    expected = {
        "element_order": opts.element_order,
        "capture_curvature": opts.capture_curvature,
        "curvature_normal_angle_deg": (
            float(opts.curvature_normal_angle_deg)
            if opts.capture_curvature and opts.curvature_normal_angle_deg is not None
            else None
        ),
        "growth_rate": float(opts.growth_rate) if opts.growth_rate is not None else None,
        "method": str(opts.method),
        "methods": (
            ([{"method": str(opts.method), "body_indices": [], "scope": "all"}]
             if opts.method and opts.method != "program_controlled" else [])
            + [
                {"method": str(item.get("method")), "body_indices": [int(x) for x in item.get("body_indices", [])], "scope": "body"}
                for item in opts.methods
            ]
        ),
        "use_adaptive_sizing": bool(opts.use_adaptive_sizing),
        "mesh_optimization": bool(opts.mesh_optimization),
        "target_quality": None if opts.target_quality is None else float(opts.target_quality),
        "refinements": [
            {
                "target": ref.get("target"),
                "ids": [int(x) for x in ref.get("ids", [])],
                "size_mm": float(ref.get("size_mm")),
                "behavior": str(ref.get("behavior", "soft")),
            }
            for ref in opts.refinements
        ],
    }
    lines: list[str] = [
        "def _mesh_json_value(value):",
        "    try:",
        "        return float(value)",
        "    except Exception:",
        "        pass",
        "    try:",
        '        return unicode(value).replace(u"\\x00", u"").strip()',
        "    except Exception:",
        "        try:",
        "            return str(value)",
        "        except Exception:",
        '            return "<unprintable>"',
        "def _mesh_limit_number(value):",
        "    try:",
        "        return float(value)",
        "    except Exception:",
        "        pass",
        "    try:",
        '        _ln_text = unicode(value).replace(u"\\x00", u"").strip()',
        "        if not _ln_text:",
        "            return None",
        "        return float(_ln_text.split()[0])",
        "    except Exception:",
        "        return None",
        "def _mesh_text(value):",
        "    try:",
        '        return unicode(value).replace(u"\\x00", u"").strip()',
        "    except Exception:",
        "        try:",
        "            return str(value)",
        "        except Exception:",
        '            return "<unprintable>"',
        "def _mesh_safe_text(obj, name):",
        "    try:",
        "        return _mesh_text(getattr(obj, name))",
        "    except Exception as exc:",
        '        return "ERR " + repr(exc)',
        "_MESH_EXPECTED = " + repr(expected),
        '_MESH_EXPECTED["global_size_mm"] = _mesh_json_value(ELEMENT_SIZE_MM)',
        "try:",
        '    _mesh_extra = {"mesh_stats": {}, "quality": {}}',
        "    try:",
        '        _mesh_extra["mesh_stats"] = {',
        '            "nodes": _mesh_json_value(mesh.Nodes),',
        '            "elements": _mesh_json_value(mesh.Elements),',
        "        }",
        "    except Exception as exc:",
        '        _mesh_extra["mesh_stats"] = {"error": repr(exc)}',
        "    try:",
        "        _mesh_controls_rb = {",
        '            "global_size": _mesh_safe_text(mesh, "ElementSize"),',
        '            "element_order": _mesh_safe_text(mesh, "ElementOrder"),',
        '            "use_adaptive_sizing": _mesh_safe_text(mesh, "UseAdaptiveSizing"),',
        '            "capture_curvature": _mesh_safe_text(mesh, "CaptureCurvature"),',
        '            "curvature_normal_angle": _mesh_safe_text(mesh, "CurvatureNormalAngle"),',
        '            "growth_rate": _mesh_safe_text(mesh, "GrowthRate"),',
        '            "mesh_optimization": _mesh_safe_text(mesh, "MeshOptimization"),',
        '            "target_quality": _mesh_safe_text(mesh, "TargetQuality"),',
        '            "sizings": [],',
        '            "methods": [],',
        "        }",
        "        for _mesh_idx in range(len(_mesh_control_objects)):",
        "            _mesh_obj = _mesh_control_objects[_mesh_idx]",
        "            _mesh_rb = {",
        '                "name": _mesh_safe_text(_mesh_obj, "Name"),',
        '                "type": _mesh_safe_text(_mesh_obj, "Type"),',
        '                "element_size": _mesh_safe_text(_mesh_obj, "ElementSize"),',
        '                "behavior": _mesh_safe_text(_mesh_obj, "Behavior"),',
        '                "suppressed": _mesh_safe_text(_mesh_obj, "Suppressed"),',
        "            }",
        "            try:",
        '                _mesh_rb["location_ids"] = [int(_mesh_lid) for _mesh_lid in _mesh_obj.Location.Ids]',
        "            except Exception as exc:",
        '                _mesh_rb["location_ids_error"] = repr(exc)',
        '            _mesh_rb["location_ids_before_mesh"] = _mesh_location_before_ids[_mesh_idx]',
        "            _mesh_controls_rb[\"sizings\"].append({",
        '                "target": _MESH_EXPECTED["refinements"][_mesh_idx]["target"],',
        '                "selected_entity_ids": _mesh_selected_ids[_mesh_idx],',
        '                "readback": _mesh_rb,',
        "            })",
        "        for _mesh_midx in range(len(_mesh_method_objects)):",
        "            _mesh_mobj = _mesh_method_objects[_mesh_midx]",
        "            _mesh_mrb = {",
        '                "name": _mesh_safe_text(_mesh_mobj, "Name"),',
        '                "method": _mesh_safe_text(_mesh_mobj, "Method"),',
        '                "algorithm": _mesh_safe_text(_mesh_mobj, "Algorithm"),',
        '                "suppressed": _mesh_safe_text(_mesh_mobj, "Suppressed"),',
        '                "active": _mesh_safe_text(_mesh_mobj, "Active"),',
        "            }",
        "            try:",
        '                _mesh_mrb["location_ids"] = [int(_mesh_mlid) for _mesh_mlid in _mesh_mobj.Location.Ids]',
        "            except Exception as exc:",
        '                _mesh_mrb["location_ids_error"] = repr(exc)',
        '            _mesh_controls_rb["methods"].append({',
        '                "method": _mesh_method_specs[_mesh_midx]["method"],',
        '                "scope": _mesh_method_specs[_mesh_midx]["scope"],',
        '                "body_indices": _mesh_method_specs[_mesh_midx]["body_indices"],',
        '                "selected_entity_ids": _mesh_method_specs[_mesh_midx]["selected_entity_ids"],',
        '                "readback": _mesh_mrb,',
        "            })",
        '        _mesh_extra["mesh_controls"] = {"expected": _MESH_EXPECTED, "readback": _mesh_controls_rb}',
        "    except Exception as exc:",
        '        _mesh_extra["mesh_controls_error"] = repr(exc)',
        "    try:",
        "        mesh.ComputeMeshQualityMetrics()",
        "    except Exception as exc:",
        '        _mesh_extra["compute_quality_error"] = repr(exc)',
        "    try:",
        "        for _mesh_metric_name in (",
    ]
    for name in _QUALITY_METRICS:
        lines.append('            "%s",' % name)
    lines.extend(
        [
        "        ):",
        '            _mesh_record = {"metric": _mesh_metric_name}',
        "            try:",
        "                mesh.MeshMetric = getattr(MeshMetricType, _mesh_metric_name)",
        '                _mesh_record["metric"] = _mesh_json_value(mesh.MeshMetric)',
        "                for _mesh_attr, _mesh_key in (",
        '                    ("Minimum", "minimum"),',
        '                    ("Maximum", "maximum"),',
        '                    ("Average", "average"),',
        '                    ("StandardDeviation", "standard_deviation"),',
        "                ):",
        "                    _mesh_record[_mesh_key] = _mesh_json_value(getattr(mesh, _mesh_attr))",
        "            except Exception as exc:",
        '                _mesh_record["error"] = repr(exc)',
        '            _mesh_extra["quality"][_mesh_metric_name] = _mesh_record',
        "    finally:",
        "        try:",
        '            mesh.MeshMetric = getattr(MeshMetricType, "None")',
        "        except Exception:",
        "            pass",
        "    try:",
        "        _mesh_native = {}",
        "        for _mesh_native_name in (",
        '            "ElementQuality",',
        '            "Skewness",',
        '            "AspectRatio",',
        '            "JacobianRatio",',
        "        ):",
        "            _mesh_native_rec = {}",
        "            try:",
        "                _mesh_native_enum = getattr(MeshMetricType, _mesh_native_name)",
        "                for _mesh_native_method, _mesh_native_key in (",
        '                    ("GetVolumeMeshQualityCountFailed", "count_failed"),',
        '                    ("GetVolumeMeshQualityPercentageFailed", "percentage_failed"),',
        '                    ("GetVolumeMeshQualityWarningCountFailed", "warning_count"),',
        '                    ("GetVolumeMeshQualityWarningPercentageFailed", "warning_percentage_failed"),',
        '                    ("GetVolumeMeshQualityErrorLimit", "error_limit"),',
        '                    ("GetVolumeMeshQualityWarningLimit", "warning_limit"),',
        '                    ("GetVolumeMeshQualityErrorLimitIsDefault", "error_limit_is_default"),',
        '                    ("GetVolumeMeshQualityWarningLimitIsDefault", "warning_limit_is_default"),',
        "                ):",
        "                    try:",
        "                        _mesh_native_rec[_mesh_native_key] = _mesh_json_value(getattr(mesh, _mesh_native_method)(_mesh_native_enum))",
        "                    except Exception as exc:",
        '                        _mesh_native_rec[_mesh_native_key + "_error"] = repr(exc)',
        "            except Exception as exc:",
        '                _mesh_native_rec["error"] = repr(exc)',
        "            _mesh_native[_mesh_native_name] = _mesh_native_rec",
        '        _mesh_extra["ansys_quality_stats"] = _mesh_native',
        "    except Exception as exc:",
        '        _mesh_extra["ansys_quality_stats_error"] = repr(exc)',
        "    _mesh_custom_thresholds = " + repr([(str(k), float(v)) for k, v in opts.custom_warning_thresholds]),
        "    if _mesh_custom_thresholds:",
        "        _mesh_custom = {}",
        "        for _mesh_cm_name, _mesh_cm_limit in _mesh_custom_thresholds:",
        '            _mesh_cm_rec = {"threshold": float(_mesh_cm_limit)}',
        "            try:",
        "                _mesh_cm_enum = getattr(MeshMetricType, _mesh_cm_name)",
        "                _mesh_cm_old = mesh.GetVolumeMeshQualityWarningLimit(_mesh_cm_enum)",
        "                try:",
        "                    mesh.SetVolumeMeshQualityWarningLimit(_mesh_cm_enum, float(_mesh_cm_limit))",
        "                    _mesh_cm_applied_raw = mesh.GetVolumeMeshQualityWarningLimit(_mesh_cm_enum)",
        '                    _mesh_cm_rec["applied_limit"] = _mesh_json_value(_mesh_cm_applied_raw)',
        "                    _mesh_cm_applied = _mesh_limit_number(_mesh_cm_applied_raw)",
        "                    if _mesh_cm_applied is None or abs(_mesh_cm_applied - float(_mesh_cm_limit)) > max(1e-12, 1e-9 * max(1.0, abs(float(_mesh_cm_limit)))):",
        '                        raise RuntimeError("mesh quality warning limit not applied: " + str(_mesh_cm_name) + " requested=" + repr(float(_mesh_cm_limit)) + " applied=" + repr(_mesh_cm_applied_raw))',
        '                    _mesh_cm_rec["warning_count"] = _mesh_json_value(mesh.GetVolumeMeshQualityWarningCountFailed(_mesh_cm_enum))',
        '                    _mesh_cm_rec["warning_percentage"] = _mesh_json_value(mesh.GetVolumeMeshQualityWarningPercentageFailed(_mesh_cm_enum))',
        "                finally:",
        "                    mesh.SetVolumeMeshQualityWarningLimit(_mesh_cm_enum, _mesh_cm_old)",
        "                    try:",
        "                        _mesh_cm_restored = mesh.GetVolumeMeshQualityWarningLimit(_mesh_cm_enum)",
        "                        _mesh_cm_old_num = _mesh_limit_number(_mesh_cm_old)",
        "                        _mesh_cm_restored_num = _mesh_limit_number(_mesh_cm_restored)",
        "                        if _mesh_cm_old_num is None or _mesh_cm_restored_num is None:",
        '                            _mesh_cm_rec["restore_error"] = "mesh quality warning limit restore unreadable: old=" + repr(_mesh_cm_old) + " restored=" + repr(_mesh_cm_restored)',
        "                        elif abs(_mesh_cm_restored_num - _mesh_cm_old_num) > max(1e-12, 1e-9 * max(1.0, abs(_mesh_cm_old_num))):",
        '                            _mesh_cm_rec["restore_error"] = "mesh quality warning limit restore mismatch: old=" + repr(_mesh_cm_old) + " restored=" + repr(_mesh_cm_restored)',
        "                    except Exception as exc:",
        '                        _mesh_cm_rec["restore_error"] = repr(exc)',
        "            except Exception as exc:",
        '                _mesh_cm_rec["error"] = repr(exc)',
        "            _mesh_custom[_mesh_cm_name] = _mesh_cm_rec",
        '        _mesh_extra["custom_exceedance"] = _mesh_custom',
        "    try:",
        '        _mesh_extra_file = open(os.path.join(RD, "mesh_extra.json"), "wb")',
        "        try:",
        '            _mesh_extra_file.write(json.dumps(_mesh_extra, ensure_ascii=True, sort_keys=True).encode("utf-8"))',
        "        finally:",
        "            _mesh_extra_file.close()",
        "    except Exception:",
        "        pass",
        "except Exception:",
        "    pass",
        ]
    )
    return lines


def _options_lines(options: MeshOptions, result_var: str | None) -> list[str]:
    lines: list[str] = [
        "# " + MESH_CONTROLS_MARKER,
        "mesh.UseAdaptiveSizing = " + ("True" if options.use_adaptive_sizing else "False"),
    ]
    if options.mesh_optimization:
        lines.append("mesh.MeshOptimization = True")
        if options.target_quality is not None:
            lines.append("mesh.TargetQuality = " + repr(float(options.target_quality)))
    if options.element_order is not None:
        enum_expr = _ELEMENT_ORDER_ENUM.get(options.element_order)
        if enum_expr is None:
            raise ValueError(
                "element_order 必须是 'linear' | 'quadratic' | 'program_controlled'，实际 %r"
                % (options.element_order,)
            )
        lines.append("mesh.ElementOrder = " + enum_expr)
    if options.capture_curvature is not None:
        lines.append(
            "mesh.CaptureCurvature = " + ("True" if options.capture_curvature else "False")
        )
        if options.capture_curvature and options.curvature_normal_angle_deg is not None:
            lines.append(
                'mesh.CurvatureNormalAngle = Quantity(%s, "deg")'
                % repr(float(options.curvature_normal_angle_deg))
            )
    if options.growth_rate is not None:
        lines.append("mesh.GrowthRate = " + repr(float(options.growth_rate)))

    method_specs = []
    if options.method and options.method != "program_controlled":
        enum_member, algo_member = _METHOD_ENUMS.get(options.method, (None, None))
        if enum_member is None:
            raise ValueError("unsupported mesh method: %r" % (options.method,))
        method_specs.append({"method": options.method, "scope": "all", "body_indices": [], "method_enum": enum_member, "algorithm": algo_member})
    for item in options.methods:
        name = str(item.get("method"))
        enum_member, algo_member = _METHOD_ENUMS.get(name, (None, None))
        if enum_member is None:
            raise ValueError("unsupported mesh method: %r" % (name,))
        method_specs.append({"method": name, "scope": "body", "body_indices": [int(x) for x in item.get("body_indices", [])], "method_enum": enum_member, "algorithm": algo_member})
    lines.append("_mesh_method_objects = []")
    lines.append("_mesh_method_specs = " + repr(method_specs))
    if method_specs:
        lines.append("bodies = list(ExtAPI.DataModel.Project.Model.Geometry.GetChildren(DataModelObjectCategory.Body, True))")
        lines.extend([
            "for _ms in _mesh_method_specs:",
            "    mobj = mesh.AddAutomaticMethod()",
            "    _mesh_method_objects.append(mobj)",
            '    if _ms["scope"] == "all":',
            "        _mids = [int(b.GetGeoBody().Id) for b in bodies]",
            "    else:",
            "        _mids = []",
            '        for _mbi in _ms["body_indices"]:',
            "            _bi = int(_mbi)",
            "            if _bi < 0 or _bi >= len(bodies):",
            '                raise Exception("method body index out of range: %d (body count=%d)" % (_bi, len(bodies)))',
            "            _mids.append(int(bodies[_bi].GetGeoBody().Id))",
            "    _msel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)",
            "    _msel.Ids = _mids",
            "    mobj.Location = _msel",
            '    mobj.Method = getattr(MethodType, _ms["method_enum"])',
            '    if _ms["algorithm"] is not None:',
            '        mobj.Algorithm = getattr(MeshMethodAlgorithm, _ms["algorithm"])',
            '    _ms["selected_entity_ids"] = [int(x) for x in _mids]',
        ])

    refinements = list(options.refinements)
    lines.append("_mesh_control_objects = []")
    lines.append("_mesh_selected_ids = []")
    lines.append("_mesh_location_before_ids = []")
    if refinements:
        lines.append("_MESH_REFINEMENTS = " + json.dumps(refinements, ensure_ascii=True))
        if any(ref.get("target") == "body" for ref in refinements):
            lines.append(
                "bodies = list(ExtAPI.DataModel.Project.Model.Geometry.GetChildren("
                "DataModelObjectCategory.Body, True))"
            )
        lines.extend(
            [
                "for _mesh_spec in _MESH_REFINEMENTS:",
                "    sizing = mesh.AddSizing()",
                '    if _mesh_spec["target"] == "body":',
                "        ids = []",
                "        for _mesh_bi in _mesh_spec[\"ids\"]:",
                "            bi = int(_mesh_bi)",
                "            if bi < 0 or bi >= len(bodies):",
                '                raise Exception("mesh refinement body index out of range: %d (body count=%d)" % (bi, len(bodies)))',
                "            ids.append(int(bodies[bi].GetGeoBody().Id))",
                '    elif _mesh_spec["target"] == "face":',
                '        ids = [int(_mesh_id) for _mesh_id in _mesh_spec["ids"]]',
                "    else:",
                '        raise Exception("unsupported mesh refinement target: " + str(_mesh_spec["target"]))',
                "    selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)",
                "    selection.Ids = ids",
                "    sizing.Location = selection",
                '    sizing.ElementSize = Quantity(float(_mesh_spec["size_mm"]), "mm")',
                '    if _mesh_spec["behavior"] == "hard":',
                "        sizing.Behavior = SizingBehavior.Hard",
                "    else:",
                "        sizing.Behavior = SizingBehavior.Soft",
                "    _mesh_control_objects.append(sizing)",
                "    _mesh_selected_ids.append([int(_mesh_id) for _mesh_id in ids])",
                "    try:",
                "        _mesh_location_before_ids.append([int(_mesh_lid) for _mesh_lid in sizing.Location.Ids])",
                "    except Exception as exc:",
                "        _mesh_location_before_ids.append('ERR ' + repr(exc))",
            ]
        )

    # Global ElementSize must be assigned last: v252 CaptureCurvature clears an
    # earlier ElementSize, and adaptive sizing ignores it when enabled.
    lines.append('mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")')
    if result_var:
        lines.append(result_var + " = mesh.GenerateMesh()")
    else:
        lines.append("mesh.GenerateMesh()")
    if options.write_quality:
        lines.extend(_quality_lines(options))
    return lines


def render_mesh_block(
    options: MeshOptions | None,
    *,
    indent: str = "    ",
    result_var: str | None = None,
) -> str:
    """Render an indented IronPython 2.7 mesh block.

    ``options is None`` reproduces the original three-line block exactly.
    ``result_var`` is an optional adaptation for callers that capture the
    ``GenerateMesh()`` return value (for example ``result = mesh.GenerateMesh()``).
    """
    if not isinstance(indent, str) or not indent.isascii():
        raise ValueError("indent 必须是 ASCII 字符串")
    if result_var is not None and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", result_var):
        raise ValueError("result_var 必须是 ASCII 标识符，实际 %r" % (result_var,))

    if options is None:
        lines = [
            "mesh.UseAdaptiveSizing = False",
            'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")',
            (result_var + " = mesh.GenerateMesh()") if result_var else "mesh.GenerateMesh()",
        ]
    else:
        lines = _options_lines(options, result_var)
    text = "".join(indent + line + "\n" for line in lines)
    if not text.isascii():
        raise RuntimeError("generated mesh block is not ASCII")
    return text
