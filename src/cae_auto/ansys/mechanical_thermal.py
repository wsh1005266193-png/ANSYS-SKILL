"""Generate IronPython 2.7 Mechanical steady-state thermal setup/readback scripts.

Verified scope (ANSYS 2025 R2 v252, Workbench template "Steady-State Thermal"):
- a single existing Steady-State Thermal analysis in the fresh Mechanical model;
- face Temperature constraint (Celsius input), face Heat Flow (W), optional
  face Convection (W/(m^2*K), Celsius ambient), optional PerfectlyInsulated faces;
- optional uniform body Internal Heat Generation derived from a total heating
  power in W and an explicit body volume in m^3 (Mechanical load unit is W/m^3);
- automatic mesh at a global element size, solve, global Temperature result and
  optional extra face-scoped Temperature result ("probe" face);
- material thermal properties are left at the imported model default and only
  read back for audit; thermal conductivity is not overridden by this module.

All real launches must go through cae_auto.ansys.run_workbench_mechanical_batch.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from .mesh_script import MeshOptions, render_mesh_block


def _check_finite(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} 必须是有限数，实际为 {value!r}")


def _check_face_ids(name: str, ids: tuple[int, ...], *, allow_empty: bool) -> None:
    if not isinstance(ids, (tuple, list)):
        raise ValueError(f"{name} 必须是整数元组/列表，实际类型 {type(ids).__name__}")
    if not ids:
        if allow_empty:
            return
        raise ValueError(f"{name} 不能为空")
    seen: set[int] = set()
    for item in ids:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError(f"{name} 只能包含整数，实际含 {item!r}")
        if item < 0:
            raise ValueError(f"{name} 不能含负数，实际含 {item}")
        if item in seen:
            raise ValueError(f"{name} 不能重复，重复项 {item}")
        seen.add(item)


@dataclass(frozen=True)
class MechanicalThermalSetup:
    """Declarative steady-state thermal setup for one Mechanical model.

    ``heat_flow_W`` is a total power in W applied to ``heat_flow_face_ids``.
    ``body_heat_power_W`` is a total heating power in W spread uniformly over
    the sole active body; it is converted to Mechanical's volumetric load
    (W/m^3) using the caller-supplied ``body_volume_m3`` (explicit SI volume,
    e.g. from the geometry inventory / CAD volume, not guessed from units).
    """

    active_body_indices: tuple[int, ...]
    temperature_face_ids: tuple[int, ...] = ()
    temperature_C: float | None = None
    heat_flow_face_ids: tuple[int, ...] = ()
    heat_flow_W: float | None = None
    body_heat_power_W: float | None = None
    body_volume_m3: float | None = None
    convection_face_ids: tuple[int, ...] = ()
    ambient_C: float | None = None
    film_coefficient_W_m2K: float | None = None
    insulated_face_ids: tuple[int, ...] = ()
    probe_face_ids: tuple[int, ...] = ()
    element_size_mm: float = 2.0
    suppress_inactive_bodies: bool = True
    result_prefix: str = "thermal"

    @property
    def heat_generation_W_m3(self) -> float | None:
        if self.body_heat_power_W is None:
            return None
        assert self.body_volume_m3 is not None
        return float(self.body_heat_power_W) / float(self.body_volume_m3)

    def validate(self) -> None:
        _check_face_ids("active_body_indices", tuple(self.active_body_indices), allow_empty=False)
        _check_face_ids("temperature_face_ids", tuple(self.temperature_face_ids), allow_empty=True)
        _check_face_ids("heat_flow_face_ids", tuple(self.heat_flow_face_ids), allow_empty=True)
        _check_face_ids("convection_face_ids", tuple(self.convection_face_ids), allow_empty=True)
        _check_face_ids("insulated_face_ids", tuple(self.insulated_face_ids), allow_empty=True)
        _check_face_ids("probe_face_ids", tuple(self.probe_face_ids), allow_empty=True)

        if isinstance(self.result_prefix, str):
            if not self.result_prefix or not self.result_prefix.isascii():
                raise ValueError("result_prefix 必须是非空 ASCII 字符串")
            if not self.result_prefix.replace("_", "").isalnum():
                raise ValueError("result_prefix 只能含 ASCII 字母数字下划线")
                # Note: isalnum() accepts non-ASCII letters; the isascii() check above closes that gap.
        else:
            raise ValueError("result_prefix 必须是字符串")

        temperature_enabled = bool(self.temperature_face_ids) or self.temperature_C is not None
        if temperature_enabled:
            if not self.temperature_face_ids or self.temperature_C is None:
                raise ValueError("temperature_face_ids 与 temperature_C 必须成对给出")
            _check_finite("temperature_C", self.temperature_C)
            if self.temperature_C <= -273.15:
                raise ValueError("temperature_C 必须高于绝对零度 -273.15")
            _check_face_ids("temperature_face_ids", tuple(self.temperature_face_ids), allow_empty=False)

        heat_flow_enabled = bool(self.heat_flow_face_ids) or self.heat_flow_W is not None
        if heat_flow_enabled:
            if not self.heat_flow_face_ids or self.heat_flow_W is None:
                raise ValueError("heat_flow_face_ids 与 heat_flow_W 必须成对给出")
            _check_finite("heat_flow_W", self.heat_flow_W)
            if self.heat_flow_W == 0:
                raise ValueError("heat_flow_W 不能为 0")
            _check_face_ids("heat_flow_face_ids", tuple(self.heat_flow_face_ids), allow_empty=False)

        if self.body_heat_power_W is not None:
            _check_finite("body_heat_power_W", self.body_heat_power_W)
            if self.body_heat_power_W <= 0:
                raise ValueError("body_heat_power_W 必须大于 0（W）")
            if len(self.active_body_indices) != 1:
                raise ValueError("body_heat_power_W 仅支持恰好一个活动体")
            if self.body_volume_m3 is None:
                raise ValueError("body_heat_power_W 需要显式提供 body_volume_m3（m^3）")
            _check_finite("body_volume_m3", self.body_volume_m3)
            if self.body_volume_m3 <= 0:
                raise ValueError("body_volume_m3 必须大于 0")
        elif self.body_volume_m3 is not None:
            raise ValueError("body_volume_m3 仅在提供 body_heat_power_W 时使用")

        convection_enabled = (
            bool(self.convection_face_ids)
            or self.ambient_C is not None
            or self.film_coefficient_W_m2K is not None
        )
        if convection_enabled:
            if not self.convection_face_ids or self.ambient_C is None or self.film_coefficient_W_m2K is None:
                raise ValueError("convection_face_ids、ambient_C、film_coefficient_W_m2K 必须同时给出")
            _check_face_ids("convection_face_ids", tuple(self.convection_face_ids), allow_empty=False)
            _check_finite("ambient_C", self.ambient_C)
            if self.ambient_C <= -273.15:
                raise ValueError("ambient_C 必须高于绝对零度 -273.15")
            _check_finite("film_coefficient_W_m2K", self.film_coefficient_W_m2K)
            if self.film_coefficient_W_m2K <= 0:
                raise ValueError("film_coefficient_W_m2K 必须大于 0")

        if self.heat_flow_W is None and self.body_heat_power_W is None:
            raise ValueError("至少需要一个热源: heat_flow_W 或 body_heat_power_W")
        if self.temperature_C is None and not convection_enabled:
            raise ValueError("至少需要一个散热/温度边界: temperature_C 或 convection_*")

        _check_finite("element_size_mm", self.element_size_mm)
        if self.element_size_mm <= 0:
            raise ValueError("element_size_mm 必须大于 0")

        boundary_groups = {
            "temperature_face_ids": tuple(self.temperature_face_ids),
            "heat_flow_face_ids": tuple(self.heat_flow_face_ids),
            "convection_face_ids": tuple(self.convection_face_ids),
            "insulated_face_ids": tuple(self.insulated_face_ids),
        }
        names = list(boundary_groups.keys())
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                left = set(boundary_groups[names[i]])
                right = set(boundary_groups[names[j]])
                overlap = sorted(left & right)
                if overlap:
                    raise ValueError(f"面 ID 边界冲突: {names[i]} 与 {names[j]} 重叠 {overlap}")


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Mechanical steady-state thermal setup (IronPython 2.7)."""
import json
import math
import os
import re
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
TEMPERATURE_ENABLED = @TEMPERATURE_ENABLED@
TEMPERATURE_FACE_IDS = @TEMPERATURE_FACE_IDS@
TEMPERATURE_C = @TEMPERATURE_C@
HEAT_FLOW_ENABLED = @HEAT_FLOW_ENABLED@
HEAT_FLOW_FACE_IDS = @HEAT_FLOW_FACE_IDS@
HEAT_FLOW_W = @HEAT_FLOW_W@
BODY_POWER_ENABLED = @BODY_POWER_ENABLED@
BODY_HEAT_POWER_W = @BODY_HEAT_POWER_W@
BODY_VOLUME_M3 = @BODY_VOLUME_M3@
HEAT_GENERATION_W_M3 = @HEAT_GENERATION_W_M3@
CONVECTION_ENABLED = @CONVECTION_ENABLED@
CONVECTION_FACE_IDS = @CONVECTION_FACE_IDS@
AMBIENT_C = @AMBIENT_C@
FILM_COEFFICIENT_W_M2K = @FILM_COEFFICIENT_W_M2K@
INSULATED_FACE_IDS = @INSULATED_FACE_IDS@
PROBE_FACE_IDS = @PROBE_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
RESULT_PREFIX = @RESULT_PREFIX@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def clean_text(text):
    try:
        return unicode(text).replace(u"\x00", u"").strip()
    except Exception:
        return str(text)


def require_solved(obj, label):
    try:
        state = clean_text(obj.ObjectState)
    except Exception as exc:
        raise RuntimeError("%s ObjectState unreadable: %r" % (label, exc))
    if state != "Solved":
        raise RuntimeError("%s ObjectState is %r, expected Solved" % (label, state))


def require_metric(obj, attr, label):
    try:
        text = clean_text(getattr(obj, attr))
    except Exception as exc:
        raise RuntimeError("%s.%s readback failed: %r" % (label, attr, exc))
    if not text:
        raise RuntimeError("%s.%s readback is empty" % (label, attr))
    return text


def make_selection(ids, selection_enum):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    selection.Ids = [int(item) for item in ids]
    return selection


def selection_ids(selection):
    try:
        return [int(item) for item in selection.Ids]
    except Exception as exc:
        return "ERR " + repr(exc)


def set_field_output(field, quantity):
    if field is None:
        raise RuntimeError("load field is None")
    if field.Output is None:
        raise RuntimeError("load field has no Output variable")
    field.Output.DiscreteValues = [quantity]


def field_readback(field):
    try:
        return clean_text(field.Output.ToString())
    except Exception as exc:
        return "ERR " + repr(exc)


def parse_first_number(text):
    cleaned = clean_text(text).replace("[", " ").replace("]", " ").replace(",", " ")
    for token in cleaned.split():
        try:
            return float(token)
        except Exception:
            pass
    return None


def check_number(text, expected, label, rel_tol=1e-6):
    got = parse_first_number(text)
    if got is None:
        raise RuntimeError("%s readback unparseable: %r" % (label, text))
    if abs(got - expected) > rel_tol * max(1.0, abs(expected)):
        raise RuntimeError("%s readback mismatch: got %r expected %r (text=%r)" % (label, got, expected, text))


def heat_generation_unit_scale(unit_text):
    unit = clean_text(unit_text)
    if "W mm^-1 mm^-1 mm^-1" in unit or "W/mm^3" in unit:
        return 1e-9
    if "W m^-1 m^-1 m^-1" in unit or "W/m^3" in unit:
        return 1.0
    raise RuntimeError("unexpected heat generation unit: %r" % unit)


def film_unit_scale(unit_text):
    unit = clean_text(unit_text)
    if not ("C^-1" in unit or "K^-1" in unit):
        raise RuntimeError("unexpected film coefficient unit: %r" % unit)
    if "W mm^-1 mm^-1" in unit or "W mm^-2" in unit:
        return 1e-6
    if "W m^-1 m^-1" in unit or "W m^-2" in unit:
        return 1.0
    raise RuntimeError("unexpected film coefficient unit: %r" % unit)


def input_temperature_expected(unit_text, celsius):
    unit = clean_text(unit_text).strip()
    if unit.startswith("K"):
        return float(celsius) + 273.15
    if unit.startswith("C") or unit.startswith("degC"):
        return float(celsius)
    raise RuntimeError("unsupported active temperature unit: %r" % unit)


def read_result_attr(obj, name):
    try:
        value = getattr(obj, name)
        if value is None:
            return None
        return clean_text(value)
    except Exception as exc:
        return "ERR " + repr(exc)


def select_analysis(model):
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    if not analyses:
        analyses = [model.AddSteadyStateThermalAnalysis()]
    if len(analyses) != 1:
        raise RuntimeError("expected exactly one analysis, got %d" % len(analyses))
    analysis = analyses[0]
    physics = clean_text(getattr(analysis, "PhysicsType", "")).lower()
    localized = clean_text(getattr(analysis, "LocalizedAnalysisType", "")).lower()
    if not (physics == "thermal" or (not physics and "thermal" in localized)):
        raise RuntimeError(
            "selected analysis is not thermal: PhysicsType=%r LocalizedAnalysisType=%r"
            % (clean_text(getattr(analysis, "PhysicsType", "")),
               clean_text(getattr(analysis, "LocalizedAnalysisType", "")))
        )
    return analysis


_LENGTH_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_length_mm(raw):
    try:
        text = unicode(raw)
    except Exception:
        text = str(raw)
    match = _LENGTH_RE.match(text)
    if not match:
        raise Exception("cannot parse mesh.ElementSize readback: %r" % (text,))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise Exception("non-finite mesh.ElementSize readback: %r" % (text,))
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
        raise Exception("unsupported mesh.ElementSize unit %r in %r" % (unit, text))
    return value * factors[unit]


def apply_mesh(mesh):
    # v252 defaults UseAdaptiveSizing=True and then ignores an explicit global
    # ElementSize; disable adaptive sizing before assigning ElementSize last.
@MESH_GENERATE_BLOCK@
    adaptive = mesh.UseAdaptiveSizing
    if adaptive is not False:
        raise Exception("mesh.UseAdaptiveSizing readback after GenerateMesh is %r, expected False" % (adaptive,))
    raw = mesh.ElementSize
    requested = float(ELEMENT_SIZE_MM)
    actual = parse_length_mm(raw)
    if abs(actual - requested) > max(1e-9, 1e-6 * abs(requested)):
        raise Exception("mesh.ElementSize readback mismatch: requested %r mm got %r mm (raw=%r)" % (
            requested, actual, raw))
    return {
        "mesh_element_size_mm": actual,
        "mesh_element_size_requested_mm": requested,
        "mesh_element_size_readback": clean_text(raw),
        "mesh_use_adaptive_sizing_readback": clean_text(adaptive),
    }


def read_material_record(model, active_material_names):
    record = {
        "mode": "model_default_unmodified",
        "active_material_names": active_material_names,
        "thermal_overridden": False,
    }
    try:
        materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
        match = None
        for material in materials:
            if clean_text(material.Name) in active_material_names:
                match = material
                break
        if match is None:
            record["lookup_error"] = "active material not found in model.Materials"
            return record
        record["workbench_material"] = clean_text(match.Name)
        data = match.GetAsDictionary()
        for key in data.keys():
            if str(key) == "Isotropic Thermal Conductivity":
                entry = data[key]
                record["thermal_conductivity_key"] = str(key)
                record["thermal_conductivity_unit"] = clean_text(entry["Thermal Conductivity"][0])
                record["thermal_conductivity_W_mK"] = float(entry["Thermal Conductivity"][1][0])
                record["thermal_conductivity_table_temperature_unit"] = clean_text(entry["Temperature"][0])
                record["thermal_conductivity_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
    except Exception as exc:
        record["lookup_error"] = repr(exc)
    return record


def main():
    model = ExtAPI.DataModel.Project.Model
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported model")
    for index in ACTIVE_BODY_INDICES:
        if index < 0 or index >= len(bodies):
            raise RuntimeError("active body index out of range: %d (count=%d)" % (index, len(bodies)))

    suppressed = []
    if SUPPRESS_INACTIVE:
        for index in range(len(bodies)):
            if index not in ACTIVE_BODY_INDICES:
                bodies[index].Suppressed = True
                suppressed.append(index)

    active_material_names = sorted(set([clean_text(bodies[index].Material) for index in ACTIVE_BODY_INDICES]))
    material_record = read_material_record(model, active_material_names)

    analysis = select_analysis(model)
    analysis_name = clean_text(getattr(analysis, "Name", ""))
    selection_enum = SelectionTypeEnum.GeometryEntities
    load_readback = {}

    if TEMPERATURE_ENABLED:
        temp = analysis.AddTemperature()
        temp.Location = make_selection(TEMPERATURE_FACE_IDS, selection_enum)
        set_field_output(temp.Magnitude, Quantity("%.12g [C]" % float(TEMPERATURE_C)))
        load_readback["temperature"] = field_readback(temp.Magnitude)
        load_readback["temperature_unit"] = clean_text(temp.Magnitude.Output.Unit)
        load_readback["temperature_location_ids"] = selection_ids(temp.Location)
        expected = input_temperature_expected(load_readback["temperature_unit"], TEMPERATURE_C)
        check_number(load_readback["temperature"], expected, "temperature")

    if HEAT_FLOW_ENABLED:
        heat_flow = analysis.AddHeatFlow()
        heat_flow.Location = make_selection(HEAT_FLOW_FACE_IDS, selection_enum)
        try:
            heat_flow.DefineAs = LoadVariationType.ConstantOrHeatFlow
        except Exception as exc:
            load_readback["heat_flow_define_as_error"] = repr(exc)
        set_field_output(heat_flow.Magnitude, Quantity(float(HEAT_FLOW_W), "W"))
        load_readback["heat_flow"] = field_readback(heat_flow.Magnitude)
        load_readback["heat_flow_unit"] = clean_text(heat_flow.Magnitude.Output.Unit)
        load_readback["heat_flow_define_as"] = clean_text(heat_flow.DefineAs)
        load_readback["heat_flow_location_ids"] = selection_ids(heat_flow.Location)
        if load_readback["heat_flow_unit"] != "W":
            raise RuntimeError("unexpected active power unit: %r" % load_readback["heat_flow_unit"])
        check_number(load_readback["heat_flow"], float(HEAT_FLOW_W), "heat_flow")

    if BODY_POWER_ENABLED:
        body = bodies[int(ACTIVE_BODY_INDICES[0])]
        body_geo_id = int(body.GetGeoBody().Id)
        heat_generation = analysis.AddInternalHeatGeneration()
        heat_generation.Location = make_selection([body_geo_id], selection_enum)
        hg_unit = clean_text(heat_generation.Magnitude.Output.Unit)
        hg_scale = heat_generation_unit_scale(hg_unit)
        hg_expected = float(HEAT_GENERATION_W_M3) * hg_scale
        set_field_output(heat_generation.Magnitude, Quantity(hg_expected, hg_unit))
        load_readback["internal_heat_generation"] = field_readback(heat_generation.Magnitude)
        load_readback["internal_heat_generation_unit"] = clean_text(heat_generation.Magnitude.Output.Unit)
        load_readback["internal_heat_generation_location_ids"] = selection_ids(heat_generation.Location)
        load_readback["body_geo_id"] = body_geo_id
        load_readback["body_volume_live"] = clean_text(getattr(body, "Volume", ""))
        if clean_text(load_readback["internal_heat_generation_unit"]) != hg_unit:
            raise RuntimeError("unexpected heat generation unit: %r (expected %r)" % (load_readback["internal_heat_generation_unit"], hg_unit))
        check_number(load_readback["internal_heat_generation"], hg_expected, "internal_heat_generation")

    if CONVECTION_ENABLED:
        convection = analysis.AddConvection()
        convection.Location = make_selection(CONVECTION_FACE_IDS, selection_enum)
        film_unit = clean_text(convection.FilmCoefficient.Output.Unit)
        film_scale = film_unit_scale(film_unit)
        film_expected = float(FILM_COEFFICIENT_W_M2K) * film_scale
        set_field_output(convection.FilmCoefficient, Quantity(film_expected, film_unit))
        set_field_output(convection.AmbientTemperature, Quantity("%.12g [C]" % float(AMBIENT_C)))
        load_readback["film_coefficient"] = field_readback(convection.FilmCoefficient)
        load_readback["film_coefficient_unit"] = clean_text(convection.FilmCoefficient.Output.Unit)
        load_readback["ambient_temperature"] = field_readback(convection.AmbientTemperature)
        load_readback["ambient_temperature_unit"] = clean_text(convection.AmbientTemperature.Output.Unit)
        load_readback["convection_location_ids"] = selection_ids(convection.Location)
        check_number(load_readback["film_coefficient"], film_expected, "film_coefficient")
        expected = input_temperature_expected(load_readback["ambient_temperature_unit"], AMBIENT_C)
        check_number(load_readback["ambient_temperature"], expected, "ambient_temperature")

    if INSULATED_FACE_IDS:
        insulated = analysis.AddPerfectlyInsulated()
        insulated.Location = make_selection(INSULATED_FACE_IDS, selection_enum)
        load_readback["insulated_location_ids"] = selection_ids(insulated.Location)

    mesh = model.Mesh
    mesh_info = apply_mesh(mesh)
    mesh_stats = {}
    for key, attr in (("nodes", "Nodes"), ("elements", "Elements")):
        try:
            mesh_stats[key] = int(getattr(mesh, attr))
        except Exception as exc:
            mesh_stats[key] = None
            mesh_stats[key + "_error"] = repr(exc)

    solution = analysis.Solution
    temperature_result = solution.AddTemperature()
    try:
        temperature_result.Name = RESULT_PREFIX + "_Temperature"
    except Exception:
        pass
    probe_result = None
    if PROBE_FACE_IDS:
        probe_result = solution.AddTemperature()
        try:
            probe_result.Name = RESULT_PREFIX + "_ProbeFace"
        except Exception:
            pass
        probe_result.Location = make_selection(PROBE_FACE_IDS, selection_enum)

    model.Solve(True)
    require_solved(analysis, "Thermal analysis")
    require_solved(analysis.Solution, "Thermal Solution")
    require_solved(temperature_result, "TemperatureResult")
    max_temperature = require_metric(temperature_result, "Maximum", "TemperatureResult")
    min_temperature = require_metric(temperature_result, "Minimum", "TemperatureResult")
    avg_temperature = require_metric(temperature_result, "Average", "TemperatureResult")
    probe_max_temperature = None
    probe_min_temperature = None
    probe_avg_temperature = None
    if probe_result is not None:
        require_solved(probe_result, "Probe TemperatureResult")
        probe_max_temperature = require_metric(probe_result, "Maximum", "ProbeTemperatureResult")
        probe_min_temperature = require_metric(probe_result, "Minimum", "ProbeTemperatureResult")
        probe_avg_temperature = require_metric(probe_result, "Average", "ProbeTemperatureResult")

    first_body = bodies[int(ACTIVE_BODY_INDICES[0])]
    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "result_prefix": RESULT_PREFIX,
        "analysis_name": analysis_name,
        "analysis_type": analysis.GetType().Name,
        "material": material_record,
        "active_body_indices": [int(x) for x in ACTIVE_BODY_INDICES],
        "suppressed_body_indices": suppressed,
        "body_volume_live": clean_text(getattr(first_body, "Volume", "")),
        "temperature_C": float(TEMPERATURE_C) if TEMPERATURE_ENABLED else None,
        "heat_flow_W": float(HEAT_FLOW_W) if HEAT_FLOW_ENABLED else None,
        "body_heat_power_W": float(BODY_HEAT_POWER_W) if BODY_POWER_ENABLED else None,
        "body_volume_m3": float(BODY_VOLUME_M3) if BODY_POWER_ENABLED else None,
        "heat_generation_W_m3": float(HEAT_GENERATION_W_M3) if BODY_POWER_ENABLED else None,
        "ambient_C": float(AMBIENT_C) if CONVECTION_ENABLED else None,
        "film_coefficient_W_m2K": float(FILM_COEFFICIENT_W_M2K) if CONVECTION_ENABLED else None,
        "temperature_face_ids": [int(x) for x in TEMPERATURE_FACE_IDS],
        "heat_flow_face_ids": [int(x) for x in HEAT_FLOW_FACE_IDS],
        "convection_face_ids": [int(x) for x in CONVECTION_FACE_IDS],
        "insulated_face_ids": [int(x) for x in INSULATED_FACE_IDS],
        "probe_face_ids": [int(x) for x in PROBE_FACE_IDS],
        "element_size_mm": float(ELEMENT_SIZE_MM),
        "mesh": mesh_stats,
        "mesh_element_size_mm": mesh_info["mesh_element_size_mm"],
        "mesh_element_size_requested_mm": mesh_info["mesh_element_size_requested_mm"],
        "mesh_element_size_readback": mesh_info["mesh_element_size_readback"],
        "mesh_use_adaptive_sizing_readback": mesh_info["mesh_use_adaptive_sizing_readback"],
        "load_readback": load_readback,
        "analysis_state": clean_text(getattr(analysis, "ObjectState", "Unknown")),
        "solution_state": clean_text(getattr(analysis.Solution, "ObjectState", "Unknown")),
        "max_temperature": max_temperature,
        "min_temperature": min_temperature,
        "avg_temperature": avg_temperature,
        "temperature_is_solved": read_result_attr(temperature_result, "IsSolved"),
        "setup_complete": "1",
        "readback_status": "OK",
    }
    if probe_result is not None:
        result["probe_max_temperature"] = probe_max_temperature
        result["probe_min_temperature"] = probe_min_temperature
        result["probe_avg_temperature"] = probe_avg_temperature
    write_text(RESULT_PATH, json.dumps(result, ensure_ascii=True, sort_keys=True))


try:
    main()
    status = "OK"
except Exception as exc:
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    status = "FAIL"

write_text(STATUS_PATH, status)
'''

_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Mechanical steady-state thermal readback (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "results_after_update.json")
OUT = {
    "schema_version": "1.0",
    "solver": "ANSYS Mechanical via Workbench",
    "results": [],
}


def clean(text):
    try:
        return unicode(text).replace(u"\x00", u"").strip()
    except Exception:
        return str(text)


def result_record(kind, child):
    record = {
        "kind": kind,
        "name": clean(getattr(child, "Name", "")),
        "state": clean(getattr(child, "ObjectState", "Unknown")),
        "maximum": clean(getattr(child, "Maximum", "")),
        "minimum": clean(getattr(child, "Minimum", "")),
    }
    for attr, key in (("Average", "average"), ("IsSolved", "is_solved")):
        try:
            record[key] = clean(getattr(child, attr))
        except Exception as exc:
            record[key] = "ERR " + repr(exc)
    try:
        record["maximum_occurs_on"] = clean(child.MaximumOccursOn)
        record["minimum_occurs_on"] = clean(child.MinimumOccursOn)
    except Exception:
        pass
    return record


try:
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = len(analyses)
    if not analyses:
        raise RuntimeError("no analysis found after update")
    try:
        OUT["temperature_unit"] = clean(ExtAPI.DataModel.CurrentUnitFromQuantityName("Temperature"))
    except Exception as exc:
        OUT["temperature_unit"] = "ERR " + repr(exc)
    for analysis in analyses:
        analysis_state = clean(getattr(analysis, "ObjectState", "Unknown"))
        if OUT.get("analysis_state") is None:
            OUT["analysis_state"] = analysis_state
            OUT["solution_state"] = clean(getattr(analysis.Solution, "ObjectState", "Unknown"))
            OUT["solution_status"] = clean(getattr(analysis.Solution, "Status", "Unknown"))
            OUT["analysis_name"] = clean(getattr(analysis, "Name", ""))
        if analysis_state != "Solved":
            raise RuntimeError("analysis ObjectState after update is %r, expected Solved" % (analysis_state,))
        solution_state = clean(getattr(analysis.Solution, "ObjectState", "Unknown"))
        if solution_state != "Solved":
            raise RuntimeError("solution ObjectState after update is %r, expected Solved" % (solution_state,))
        for child in list(analysis.Solution.Children):
            kind = child.GetType().Name
            if kind in ("TemperatureResult", "ThermalError", "TotalHeatFlux"):
                OUT["results"].append(result_record(kind, child))
    OUT["result_count"] = len(OUT["results"])
    if not OUT["results"]:
        raise RuntimeError("no thermal result objects after update")
    temperature_results = [row for row in OUT["results"] if row["kind"] == "TemperatureResult"]
    if not temperature_results:
        raise RuntimeError("TemperatureResult missing after update")
    for row in OUT["results"]:
        if row.get("state") != "Solved":
            raise RuntimeError("result %s state after update is %r, expected Solved" % (row["name"], row.get("state")))
    for row in temperature_results:
        for key in ("maximum", "minimum", "average"):
            value = clean(row.get(key, ""))
            if not value or value.startswith("ERR"):
                raise RuntimeError("TemperatureResult %s is empty or unreadable after update" % (key,))
except Exception as exc:
    OUT["error"] = repr(exc)

if OUT.get("error") or OUT.get("analysis_error"):
    OUT["readback_status"] = "FAIL"
    if not OUT.get("error"):
        OUT["error"] = OUT.get("analysis_error") or "readback validation failed"
else:
    OUT["readback_status"] = "OK"

fh = open(OUT_PATH, "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True, indent=2).encode("utf-8"))
finally:
    fh.close()
'''

_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


def render_mechanical_thermal_setup(
    config: MechanicalThermalSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    config.validate()
    temperature_enabled = config.temperature_C is not None
    heat_flow_enabled = config.heat_flow_W is not None
    body_power_enabled = config.body_heat_power_W is not None
    convection_enabled = config.film_coefficient_W_m2K is not None
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps([int(x) for x in config.active_body_indices]),
        "@SUPPRESS_INACTIVE@": "True" if config.suppress_inactive_bodies else "False",
        "@TEMPERATURE_ENABLED@": "True" if temperature_enabled else "False",
        "@TEMPERATURE_FACE_IDS@": json.dumps([int(x) for x in config.temperature_face_ids]),
        "@TEMPERATURE_C@": repr(float(config.temperature_C)) if temperature_enabled else "0.0",
        "@HEAT_FLOW_ENABLED@": "True" if heat_flow_enabled else "False",
        "@HEAT_FLOW_FACE_IDS@": json.dumps([int(x) for x in config.heat_flow_face_ids]),
        "@HEAT_FLOW_W@": repr(float(config.heat_flow_W)) if heat_flow_enabled else "0.0",
        "@BODY_POWER_ENABLED@": "True" if body_power_enabled else "False",
        "@BODY_HEAT_POWER_W@": repr(float(config.body_heat_power_W)) if body_power_enabled else "0.0",
        "@BODY_VOLUME_M3@": repr(float(config.body_volume_m3)) if body_power_enabled else "0.0",
        "@HEAT_GENERATION_W_M3@": repr(float(config.heat_generation_W_m3)) if body_power_enabled else "0.0",
        "@CONVECTION_ENABLED@": "True" if convection_enabled else "False",
        "@CONVECTION_FACE_IDS@": json.dumps([int(x) for x in config.convection_face_ids]),
        "@AMBIENT_C@": repr(float(config.ambient_C)) if convection_enabled else "0.0",
        "@FILM_COEFFICIENT_W_M2K@": repr(float(config.film_coefficient_W_m2K)) if convection_enabled else "0.0",
        "@INSULATED_FACE_IDS@": json.dumps([int(x) for x in config.insulated_face_ids]),
        "@PROBE_FACE_IDS@": json.dumps([int(x) for x in config.probe_face_ids]),
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    script = _SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    # @ROUND_DIR@ is intentionally resolved later by workbench_batch at staging time.
    left = [token for token in _TOKEN_PATTERN.findall(script) if token != "@ROUND_DIR@"]
    if left:
        raise RuntimeError(f"渲染后仍残留未替换占位符: {sorted(set(left))}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical 热分析脚本不是 ASCII")
    return script


def render_mechanical_thermal_readback() -> str:
    if not _READBACK_TEMPLATE.isascii():
        raise RuntimeError("生成的 Mechanical 热分析回读脚本不是 ASCII")
    return _READBACK_TEMPLATE
