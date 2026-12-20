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


@dataclass(frozen=True)
class MeshOptions:
    """Case-level mesh controls layered on top of the global element size."""

    growth_rate: float | None = None
    capture_curvature: bool | None = None
    curvature_normal_angle_deg: float | None = None
    element_order: str | None = None  # "linear" | "quadratic" | "program_controlled"
    refinements: tuple[dict, ...] = ()  # {"target": "body"|"face", "ids": [...], "size_mm": ..., "behavior": "soft"|"hard"}
    write_quality: bool = True


def _quality_lines() -> list[str]:
    """Return the relative-indented lines that write ``mesh_extra.json``."""
    return [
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
        "        mesh.ComputeMeshQualityMetrics()",
        "    except Exception as exc:",
        '        _mesh_extra["compute_quality_error"] = repr(exc)',
        "    try:",
        "        for _mesh_metric_name in (",
        '            "ElementQuality",',
        '            "Skewness",',
        '            "AspectRatio",',
        '            "JacobianRatio",',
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


def _options_lines(options: MeshOptions, result_var: str | None) -> list[str]:
    lines: list[str] = [
        "# " + MESH_CONTROLS_MARKER,
        "mesh.UseAdaptiveSizing = False",
    ]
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

    refinements = list(options.refinements)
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
        lines.extend(_quality_lines())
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
