"""Write/read back thermal properties on the sole model material (Mechanical).

Live-verified facts (ANSYS 2025 R2 v252, third-party integrated build,
probed 2026-12-17 in ``material_thermal_probe01``):

- ``material.GetAsDictionary()`` exposes thermal properties under the keys
  ``"Isotropic Thermal Conductivity"`` (``Thermal Conductivity`` in
  ``W m^-1 K^-1``, single value 60.5 for default Structural Steel) and
  ``"Specific Heat Constant Pressure"`` (``Specific Heat`` in
  ``J kg^-1 K^-1``, single value 434.0).  ``Density`` = 7850 kg/m^3 and
  ``Isotropic Elasticity`` remain separate keys.
- Engineering Data API: ``material.GetEngineeringDataMaterial().MaterialProperties``
  contains properties named ``"Thermal Conductivity"`` and ``"Specific Heat"``.
  Each has exactly one ``MaterialPropertyDatas.Item[0]`` whose
  ``Variables.Item[0]`` is the value variable (``MaterialVariableClass``, unit
  ``W m^-1 C^-1`` / ``J kg^-1 C^-1`` in the default SI project) and
  ``Variables.Item[1]`` is ``Temperature`` (``FieldVariableClass``).
- ``Variables.Item[0].SetDoubleData(0, value)`` updates the constant value.
  Immediate ``GetAsDouble(0)``, pre-refresh and post-
  ``model.Materials.RefreshMaterials()`` ``GetAsDictionary()`` all returned
  the new value (k 60.5 -> 120.5 W/(m*K), cp 434 -> 900 J/(kg*K)); Density,
  Young's Modulus and Poisson's Ratio were unchanged.  Material.Duplicate()
  is NOT used: this module edits the unique existing material in place.

Scope and limits:
- exactly one material shared by every body in a fresh project; the value
  variable must be a single constant point (temperature-dependent tables are
  rejected, not silently truncated);
- isotropic conductivity and constant-pressure specific heat only;
- all real launches must go through
  ``cae_auto.ansys.run_workbench_mechanical_batch`` (shared solver lease).
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from .mechanical_thermal import MechanicalThermalSetup, render_mechanical_thermal_setup
from .mesh_script import MeshOptions


@dataclass(frozen=True)
class ThermalPropertyOverride:
    """Constant thermal properties to write onto the unique existing material.

    ``thermal_conductivity_W_mK`` -> isotropic thermal conductivity k (W/(m*K)).
    ``specific_heat_J_kgK`` -> constant-pressure specific heat cp (J/(kg*K)).
    At least one must be given.  ``material_name`` optionally pins the expected
    Workbench material name (for example ``"Structural Steel"``); when omitted
    the unique model material is used.
    """

    thermal_conductivity_W_mK: float | None = None
    specific_heat_J_kgK: float | None = None
    material_name: str | None = None

    def validate(self) -> None:
        if self.thermal_conductivity_W_mK is None and self.specific_heat_J_kgK is None:
            raise ValueError("至少需要提供 thermal_conductivity_W_mK 或 specific_heat_J_kgK 之一")
        for label, value in (
            ("thermal_conductivity_W_mK", self.thermal_conductivity_W_mK),
            ("specific_heat_J_kgK", self.specific_heat_J_kgK),
        ):
            if value is None:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{label} 必须是有限正数，实际类型 {type(value).__name__}")
            if not math.isfinite(float(value)):
                raise ValueError(f"{label} 必须是有限正数，实际为 {value!r}")
            if float(value) <= 0:
                raise ValueError(f"{label} 必须大于 0，实际为 {value!r}")
        if self.material_name is not None:
            name = self.material_name
            if (
                not isinstance(name, str)
                or not name
                or not name.isascii()
                or len(name) > 64
                or name != name.strip()
            ):
                raise ValueError(f"material_name 必须是 1-64 字符 ASCII 名称（无首尾空白），实际为 {name!r}")


def predicted_conduction_delta_T_K(
    *,
    power_W: float,
    length_m: float,
    area_m2: float,
    conductivity_W_mK: float,
) -> float:
    """1-D steady conduction rise dT = Q L / (k A).

    Prismatic bar, fixed temperature at one end, total heat flow Q at the other
    end, perfectly insulated lateral faces, constant isotropic k.  For a fixed
    Q, L and A, dT is inversely proportional to k.
    """
    for label, value in (
        ("power_W", power_W),
        ("length_m", length_m),
        ("area_m2", area_m2),
        ("conductivity_W_mK", conductivity_W_mK),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{label} 必须是有限正数，实际类型 {type(value).__name__}")
        if not math.isfinite(float(value)):
            raise ValueError(f"{label} 必须是有限正数，实际为 {value!r}")
        if float(value) <= 0:
            raise ValueError(f"{label} 必须大于 0，实际为 {value!r}")
    delta = float(power_W) * float(length_m) / (float(conductivity_W_mK) * float(area_m2))
    if not math.isfinite(delta) or delta <= 0:
        raise ValueError(f"推导的温升非物理: {delta!r}")
    return delta


_OVERRIDE_HELPER_TEMPLATE = r'''# ---- CAE-AUTO material thermal property override helpers (IronPython 2.7) ----
MTP_K_REQUESTED = @MTP_K_REQUESTED@
MTP_CP_REQUESTED = @MTP_CP_REQUESTED@
MTP_EXPECTED_MATERIAL = @MTP_EXPECTED_MATERIAL@
MTP_STATE_PATH = os.path.join(RD, "material_thermal_state.json")


def _mtp_clean(text):
    try:
        return unicode(text).replace(u"\x00", u"").strip()
    except Exception:
        return str(text)


def _mtp_write_json(path, data):
    fh = open(path, "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True, indent=1).encode("utf-8"))
    finally:
        fh.close()


def _mtp_close(actual, expected, rel=1e-9, abs_tol=1e-12):
    return abs(actual - expected) <= max(abs_tol, rel * max(abs(actual), abs(expected)))


def _mtp_unit_ok(unit, base, delta_suffixes):
    text = _mtp_clean(unit)
    if base not in text:
        return False
    for suffix in delta_suffixes:
        if suffix in text:
            return True
    return False


def _mtp_single_float(values, label):
    seq = [float(v) for v in values]
    if len(seq) != 1:
        raise RuntimeError("%s must contain exactly one constant value, got %r" % (label, seq))
    return seq


def _mtp_dict_view(material):
    out = {}
    d = material.GetAsDictionary()
    k_entry = None
    cp_entry = None
    for key in d.keys():
        name = _mtp_clean(key)
        if name == "Isotropic Thermal Conductivity":
            k_entry = d[key]
        elif name == "Specific Heat Constant Pressure":
            cp_entry = d[key]
    if k_entry is None:
        raise RuntimeError("GetAsDictionary missing 'Isotropic Thermal Conductivity'")
    if cp_entry is None:
        raise RuntimeError("GetAsDictionary missing 'Specific Heat Constant Pressure'")
    out["thermal_conductivity"] = {
        "key": "Isotropic Thermal Conductivity",
        "unit": _mtp_clean(k_entry["Thermal Conductivity"][0]),
        "values": [float(v) for v in k_entry["Thermal Conductivity"][1]],
        "temperature_unit": _mtp_clean(k_entry["Temperature"][0]),
        "temperature_values": [float(v) for v in k_entry["Temperature"][1]],
    }
    for optional in ("Behavior", "Definition"):
        try:
            out["thermal_conductivity"][optional.lower()] = _mtp_clean(k_entry[optional])
        except Exception:
            pass
    out["specific_heat"] = {
        "key": "Specific Heat Constant Pressure",
        "unit": _mtp_clean(cp_entry["Specific Heat"][0]),
        "values": [float(v) for v in cp_entry["Specific Heat"][1]],
    }
    for optional in ("Behavior", "Definition"):
        try:
            out["specific_heat"][optional.lower()] = _mtp_clean(cp_entry[optional])
        except Exception:
            pass
    guards = {}
    try:
        guards["density_kg_m3"] = float(d["Density"]["Density"][1][0])
        guards["density_unit"] = _mtp_clean(d["Density"]["Density"][0])
    except Exception as exc:
        guards["density_error"] = repr(exc)
    try:
        iso = d["Isotropic Elasticity"]
        guards["youngs_modulus_Pa"] = float(iso["Young's Modulus"][1][0])
        guards["poisson_ratio"] = float(iso["Poisson's Ratio"][1][0])
    except Exception as exc:
        guards["elasticity_error"] = repr(exc)
    out["untouched"] = guards
    return out


def _mtp_apply(model, bodies, active_material_names):
    state = {
        "schema_version": "1.0",
        "module": "cae_auto.ansys.material_thermal_props",
        "requested": {
            "thermal_conductivity_W_mK": MTP_K_REQUESTED,
            "specific_heat_J_kgK": MTP_CP_REQUESTED,
            "material_name": MTP_EXPECTED_MATERIAL,
        },
        "checks": {},
        "failed_checks": [],
        "ok": False,
    }
    all_body_materials = sorted(set([_mtp_clean(b.Material) for b in bodies]))
    state["body_materials"] = all_body_materials
    if len(all_body_materials) != 1:
        raise RuntimeError("thermal property override requires one shared material across all bodies, got %r" % all_body_materials)
    material_name = all_body_materials[0]
    active_names = [_mtp_clean(n) for n in active_material_names]
    if len(active_names) != 1 or active_names[0] != material_name:
        raise RuntimeError("active material names %r do not match unique model material %r" % (active_names, material_name))
    if MTP_EXPECTED_MATERIAL is not None and material_name != MTP_EXPECTED_MATERIAL:
        raise RuntimeError("unique material is %r, expected %r" % (material_name, MTP_EXPECTED_MATERIAL))
    mats = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in mats if _mtp_clean(m.Name) == material_name]
    if len(matches) != 1:
        raise RuntimeError("material %r must resolve uniquely in model.Materials, matches=%d names=%r" % (
            material_name, len(matches), [_mtp_clean(m.Name) for m in mats]))
    material = matches[0]
    state["material_name"] = material_name
    state["material_count"] = len(mats)
    state["material_type"] = material.GetType().FullName
    before = _mtp_dict_view(material)
    _mtp_single_float(before["thermal_conductivity"]["values"], "before thermal conductivity")
    _mtp_single_float(before["specific_heat"]["values"], "before specific heat")
    state["before"] = before

    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    state["eda_type"] = eda.GetType().FullName
    prop_names = []
    for i in range(int(mp.Count)):
        prop_names.append(_mtp_clean(mp.Item[i].Name))
    state["material_property_names"] = prop_names

    targets = []
    if MTP_K_REQUESTED is not None:
        targets.append(("Thermal Conductivity", "Thermal Conductivity", "thermal_conductivity", float(MTP_K_REQUESTED)))
    if MTP_CP_REQUESTED is not None:
        targets.append(("Specific Heat", "Specific Heat", "specific_heat", float(MTP_CP_REQUESTED)))
    state["property_ops"] = []
    for prop_name, var_name, dict_key, value in targets:
        op = {"property": prop_name, "variable_name": var_name, "requested": value}
        prop = None
        for i in range(int(mp.Count)):
            candidate = mp.Item[i]
            if _mtp_clean(candidate.Name) == prop_name:
                prop = candidate
                break
        if prop is None:
            raise RuntimeError("Engineering Data property %r not found; names=%r" % (prop_name, prop_names))
        datas = prop.MaterialPropertyDatas
        op["datas_count"] = int(datas.Count)
        if op["datas_count"] != 1:
            raise RuntimeError("property %r has %d MaterialPropertyDatas rows; only one constant row is supported" % (
                prop_name, op["datas_count"]))
        variables = datas.Item[0].Variables
        op["variables_count"] = int(variables.Count)
        variable = None
        var_names = []
        for k in range(int(variables.Count)):
            v = variables.Item[k]
            vname = _mtp_clean(v.Name)
            var_names.append(vname)
            if vname == var_name:
                variable = v
                op["variable_index"] = k
                op["variable_type"] = v.GetType().FullName
                op["variable_unit"] = _mtp_clean(v.Unit)
                op["dependent"] = bool(v.Dependent)
        op["variable_names"] = var_names
        if variable is None:
            raise RuntimeError("variable %r not found on property %r; names=%r" % (var_name, prop_name, var_names))
        unit = op["variable_unit"]
        if dict_key == "thermal_conductivity":
            if not _mtp_unit_ok(unit, "W m^-1", ("K^-1", "C^-1")):
                raise RuntimeError("unsupported thermal conductivity unit %r" % unit)
        else:
            if not _mtp_unit_ok(unit, "J kg^-1", ("K^-1", "C^-1")):
                raise RuntimeError("unsupported specific heat unit %r" % unit)
        if not op["dependent"]:
            raise RuntimeError("variable %r on property %r is not a dependent value variable" % (var_name, prop_name))
        op["get_before"] = float(variable.GetAsDouble(0))
        second_rejected = False
        try:
            extra = float(variable.GetAsDouble(1))
            op["second_value"] = extra
        except Exception:
            second_rejected = True
        op["single_value_confirmed"] = second_rejected
        if not second_rejected:
            raise RuntimeError("variable %r on property %r has more than one data point; only constant single-point properties are supported" % (
                var_name, prop_name))
        variable.SetDoubleData(0, value)
        op["get_after_set"] = float(variable.GetAsDouble(0))
        if not _mtp_close(op["get_after_set"], value):
            raise RuntimeError("Engineering Data immediate readback mismatch for %r: got %r requested %r" % (
                var_name, op["get_after_set"], value))
        state["property_ops"].append(op)

    model.Materials.RefreshMaterials()
    after = _mtp_dict_view(material)
    state["after"] = after
    after_k = _mtp_single_float(after["thermal_conductivity"]["values"], "after thermal conductivity")
    after_cp = _mtp_single_float(after["specific_heat"]["values"], "after specific heat")
    checks = state["checks"]
    changed = {}
    if MTP_K_REQUESTED is not None:
        req_k = float(MTP_K_REQUESTED)
        old_k = before["thermal_conductivity"]["values"][0]
        checks["k_unit_ok"] = _mtp_unit_ok(after["thermal_conductivity"]["unit"], "W m^-1", ("K^-1", "C^-1"))
        checks["k_matches_request"] = _mtp_close(after_k[0], req_k)
        changed["k"] = not _mtp_close(old_k, req_k)
        if changed["k"]:
            checks["k_changed_from_before"] = not _mtp_close(after_k[0], old_k)
    else:
        checks["k_unchanged"] = _mtp_close(after_k[0], before["thermal_conductivity"]["values"][0], rel=1e-12)
    if MTP_CP_REQUESTED is not None:
        req_cp = float(MTP_CP_REQUESTED)
        old_cp = before["specific_heat"]["values"][0]
        checks["cp_unit_ok"] = _mtp_unit_ok(after["specific_heat"]["unit"], "J kg^-1", ("K^-1", "C^-1"))
        checks["cp_matches_request"] = _mtp_close(after_cp[0], req_cp)
        changed["cp"] = not _mtp_close(old_cp, req_cp)
        if changed["cp"]:
            checks["cp_changed_from_before"] = not _mtp_close(after_cp[0], old_cp)
    else:
        checks["cp_unchanged"] = _mtp_close(after_cp[0], before["specific_heat"]["values"][0], rel=1e-12)
    for guard_key in ("density_kg_m3", "youngs_modulus_Pa", "poisson_ratio"):
        if guard_key in before["untouched"] and guard_key in after["untouched"]:
            checks["untouched_" + guard_key] = _mtp_close(
                before["untouched"][guard_key], after["untouched"][guard_key], rel=1e-12, abs_tol=1e-12)
    state["changed"] = changed
    failed = sorted([k for k in checks.keys() if not checks[k]])
    state["failed_checks"] = failed
    state["ok"] = len(failed) == 0
    _mtp_write_json(MTP_STATE_PATH, state)
    if failed:
        raise RuntimeError("thermal property readback verification failed: %r" % failed)

    record = {
        "mode": "modified_single_material_in_place",
        "thermal_overridden": True,
        "active_material_names": active_names,
        "workbench_material": material_name,
        "thermal_conductivity_key": "Isotropic Thermal Conductivity",
        "thermal_conductivity_unit": after["thermal_conductivity"]["unit"],
        "thermal_conductivity_W_mK": after_k[0],
        "thermal_conductivity_table_temperature_unit": after["thermal_conductivity"]["temperature_unit"],
        "thermal_conductivity_table_temperature_raw": after["thermal_conductivity"]["temperature_values"],
        "specific_heat_key": "Specific Heat Constant Pressure",
        "specific_heat_unit": after["specific_heat"]["unit"],
        "specific_heat_J_kgK": after_cp[0],
        "requested_thermal_conductivity_W_mK": MTP_K_REQUESTED,
        "requested_specific_heat_J_kgK": MTP_CP_REQUESTED,
        "before_thermal_conductivity_W_mK": before["thermal_conductivity"]["values"][0],
        "before_specific_heat_J_kgK": before["specific_heat"]["values"][0],
        "state_file": "material_thermal_state.json",
        "readback_checks_passed": True,
    }
    return record
# ---- end CAE-AUTO material thermal property override helpers ----
'''

_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


def _render_helper_block(override: ThermalPropertyOverride) -> str:
    override.validate()
    replacements = {
        "@MTP_K_REQUESTED@": "None"
        if override.thermal_conductivity_W_mK is None
        else repr(float(override.thermal_conductivity_W_mK)),
        "@MTP_CP_REQUESTED@": "None"
        if override.specific_heat_J_kgK is None
        else repr(float(override.specific_heat_J_kgK)),
        "@MTP_EXPECTED_MATERIAL@": "None"
        if override.material_name is None
        else json.dumps(override.material_name),
    }
    block = _OVERRIDE_HELPER_TEMPLATE
    for token, value in replacements.items():
        block = block.replace(token, value)
    left = _TOKEN_PATTERN.findall(block)
    if left:
        raise RuntimeError(f"热物性覆盖辅助块残留未替换占位符: {sorted(set(left))}")
    if not block.isascii():
        raise RuntimeError("生成的热物性覆盖辅助块不是 ASCII")
    return block


_PROBE_TEMPLATE = r'''"""CAE-AUTO generated material thermal property probe without solve (IronPython 2.7)."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
RESULT_PATH = os.path.join(RD, "results.json")
STATUS_PATH = os.path.join(RD, "mech_status.txt")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


@MTP_HELPERS@


def main():
    model = ExtAPI.DataModel.Project.Model
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported model")
    active_material_names = sorted(set([_mtp_clean(b.Material) for b in bodies]))
    record = _mtp_apply(model, bodies, active_material_names)
    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "analysis": "material_property_probe_no_solve",
        "material": record,
    }
    write_text(RESULT_PATH, json.dumps(result, ensure_ascii=True, sort_keys=True))


try:
    main()
    status = "OK"
except Exception as exc:
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


def render_thermal_property_probe_script(override: ThermalPropertyOverride) -> str:
    """Render an ASCII IronPython 2.7 script that only writes and reads back
    the material thermal properties (no mesh, no loads, no solve)."""
    helpers = _render_helper_block(override)
    script = _PROBE_TEMPLATE.replace("@MTP_HELPERS@", helpers)
    left = [token for token in _TOKEN_PATTERN.findall(script) if token != "@ROUND_DIR@"]
    if left:
        raise RuntimeError(f"生成的热物性探针脚本残留未替换占位符: {sorted(set(left))}")
    if not script.isascii():
        raise RuntimeError("生成的热物性探针脚本不是 ASCII")
    return script


_THERMAL_SETUP_ANCHOR = (
    "    active_material_names = sorted(set([clean_text(bodies[index].Material) for index in ACTIVE_BODY_INDICES]))\n"
    "    material_record = read_material_record(model, active_material_names)\n"
)
_THERMAL_SETUP_ANCHOR_OVERRIDE = (
    "    active_material_names = sorted(set([clean_text(bodies[index].Material) for index in ACTIVE_BODY_INDICES]))\n"
    "    material_record = _mtp_apply(model, bodies, active_material_names)\n"
)
_MAIN_ANCHOR = "\ndef main():\n"


def render_thermal_setup_with_override(
    config: MechanicalThermalSetup,
    override: ThermalPropertyOverride,
    *,
    mesh_options: MeshOptions | None = None,
) -> str:
    """Compose the verified mechanical_thermal setup script with a thermal
    material property override applied before loads/mesh/solve.

    The override helper block is inserted before ``main()`` and the
    ``material_record = read_material_record(...)`` line is replaced by
    ``_mtp_apply(...)`` so the subsequent audit/readback in ``results.json``
    reflects the modified material.  Raises if the upstream template anchors
    are missing, rather than emitting a silently un-overridden script.
    """
    helpers = _render_helper_block(override)
    if mesh_options is None:
        script = render_mechanical_thermal_setup(config)
    else:
        script = render_mechanical_thermal_setup(config, mesh_options=mesh_options)
    if script.count(_THERMAL_SETUP_ANCHOR) != 1:
        raise RuntimeError("mechanical_thermal setup 模板锚点已变化，无法安全注入热物性覆盖")
    if script.count(_MAIN_ANCHOR) != 1:
        raise RuntimeError("mechanical_thermal setup 模板 main() 锚点已变化，无法安全注入热物性覆盖")
    script = script.replace(_MAIN_ANCHOR, "\n" + helpers + "\n\ndef main():\n")
    script = script.replace(_THERMAL_SETUP_ANCHOR, _THERMAL_SETUP_ANCHOR_OVERRIDE)
    left = [token for token in _TOKEN_PATTERN.findall(script) if token != "@ROUND_DIR@"]
    if left:
        raise RuntimeError(f"生成的热物性覆盖热分析脚本残留未替换占位符: {sorted(set(left))}")
    if not script.isascii():
        raise RuntimeError("生成的热物性覆盖热分析脚本不是 ASCII")
    return script


_READBACK_TEMPLATE = r'''"""CAE-AUTO generated thermal + material readback after Workbench update (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "results_after_update.json")
OUT = {
    "schema_version": "1.0",
    "solver": "ANSYS Mechanical via Workbench",
    "results": [],
    "materials": [],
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
    return record


def material_record(mat):
    record = {"name": clean(mat.Name)}
    try:
        d = mat.GetAsDictionary()
    except Exception as exc:
        record["dictionary_error"] = repr(exc)
        return record
    try:
        k = d["Isotropic Thermal Conductivity"]
        record["thermal_conductivity_unit"] = clean(k["Thermal Conductivity"][0])
        record["thermal_conductivity_values"] = [float(v) for v in k["Thermal Conductivity"][1]]
        record["thermal_conductivity_temperature_unit"] = clean(k["Temperature"][0])
        record["thermal_conductivity_temperatures"] = [float(v) for v in k["Temperature"][1]]
    except Exception as exc:
        record["thermal_conductivity_error"] = repr(exc)
    try:
        cp = d["Specific Heat Constant Pressure"]
        record["specific_heat_unit"] = clean(cp["Specific Heat"][0])
        record["specific_heat_values"] = [float(v) for v in cp["Specific Heat"][1]]
    except Exception as exc:
        record["specific_heat_error"] = repr(exc)
    try:
        record["density_kg_m3"] = float(d["Density"]["Density"][1][0])
    except Exception as exc:
        record["density_error"] = repr(exc)
    try:
        iso = d["Isotropic Elasticity"]
        record["youngs_modulus_Pa"] = float(iso["Young's Modulus"][1][0])
        record["poisson_ratio"] = float(iso["Poisson's Ratio"][1][0])
    except Exception as exc:
        record["elasticity_error"] = repr(exc)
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
        a_state = clean(getattr(analysis, "ObjectState", "Unknown"))
        s_state = clean(getattr(analysis.Solution, "ObjectState", "Unknown"))
        if OUT.get("analysis_state") is None:
            OUT["analysis_state"] = a_state
            OUT["solution_state"] = s_state
            OUT["solution_status"] = clean(getattr(analysis.Solution, "Status", "Unknown"))
        if a_state != "Solved" or s_state != "Solved":
            raise RuntimeError("analysis %s state after update is %r/%r, expected Solved/Solved" % (
                clean(getattr(analysis, "Name", "")), a_state, s_state))
        try:
            solution = analysis.Solution
            for child in list(solution.Children):
                kind = child.GetType().Name
                if kind in ("TemperatureResult", "ThermalError", "TotalHeatFlux"):
                    OUT["results"].append(result_record(kind, child))
        except Exception as exc:
            OUT["analysis_error"] = repr(exc)
            OUT["error"] = repr(exc)
            raise
    OUT["result_count"] = len(OUT["results"])
    if not OUT["results"]:
        raise RuntimeError("no thermal result objects after update")
    temperature_results = [row for row in OUT["results"] if row["kind"] == "TemperatureResult"]
    if not temperature_results:
        raise RuntimeError("TemperatureResult missing after update")
    for row in OUT["results"]:
        if row.get("state") != "Solved":
            raise RuntimeError("result %s state after update is %r, expected Solved" % (
                row.get("name"), row.get("state")))
    for row in temperature_results:
        for key in ("maximum", "minimum", "average"):
            value = clean(row.get(key, ""))
            if not value or value.startswith("ERR"):
                raise RuntimeError("TemperatureResult %s is empty or unreadable after update" % (key,))
    for mat in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
        OUT["materials"].append(material_record(mat))
except Exception as exc:
    OUT["error"] = repr(exc)

if OUT.get("error") or OUT.get("analysis_error"):
    OUT["readback_status"] = "FAIL"
else:
    OUT["readback_status"] = "OK"

fh = open(OUT_PATH, "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True, indent=2).encode("utf-8"))
finally:
    fh.close()
'''


def render_thermal_material_readback() -> str:
    """Render the post-Update readback script: temperature result records in
    the same shape as ``render_mechanical_thermal_readback`` plus a
    ``materials`` list read from ``GetAsDictionary()`` after the project has
    been saved, updated (solved) and reopened."""
    if not _READBACK_TEMPLATE.isascii():
        raise RuntimeError("生成的热物性热分析回读脚本不是 ASCII")
    return _READBACK_TEMPLATE
