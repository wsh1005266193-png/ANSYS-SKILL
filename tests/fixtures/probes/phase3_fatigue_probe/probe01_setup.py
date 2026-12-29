"""CAE-AUTO phase3 fatigue API probe setup (IronPython 2.7, ASCII only).

Builds one static cantilever model on the controlled fixture, inspects/writes the
Engineering Data S-N Curve table, creates a Stress Life Fatigue Tool, adds
Life/Damage/SafetyFactor result objects and solves. Every API attempt is logged
into probe_state.json so one Workbench launch yields full evidence.
"""
import json
import math
import os
import re
import traceback

RD = os.path.normpath(r"G:\ansys_work\cae_auto\phase3_fatigue_probe\fatigue_probe01")
ACTIVE_BODY_INDICES = [1]
FIXED_FACE_IDS = [368]
FORCE_FACE_IDS = [362]
FORCE_VECTOR_N = [0.0, 100.0, 0.0]
ELEMENT_SIZE_MM = 2.0
SN_POINTS = [
    [50000000.0, 1000000.0],
    [100000000.0, 100000.0],
    [200000000.0, 10000.0],
    [400000000.0, 1000.0],
]
MATERIAL_E_PA = 200000000000.0
MATERIAL_NU = 0.3
MATERIAL_DENSITY = 7850.0

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
STATE_PATH = os.path.join(RD, "probe_state.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")

PROBE = {"stages": {}}


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def save_probe(key, value):
    PROBE["stages"][key] = value
    write_text(STATE_PATH, json.dumps(PROBE, ensure_ascii=True, sort_keys=True))


def to_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def safe(obj, name, default=None):
    try:
        return getattr(obj, name)
    except Exception as exc:
        return "ERR " + repr(exc)


def enum_value(type_name, member_name):
    t = globals().get(type_name)
    if t is not None:
        try:
            return getattr(t, member_name)
        except Exception:
            pass
    try:
        mod = __import__("Ansys.Mechanical.DataModel.Enums", None, None, [type_name])
        t = getattr(mod, type_name)
        return getattr(t, member_name)
    except Exception as exc:
        raise RuntimeError("cannot resolve enum %s.%s: %r" % (type_name, member_name, exc))


def parse_length_mm(raw):
    text = to_text(raw)
    match = re.match(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$", text)
    if not match:
        raise Exception("cannot parse mesh.ElementSize readback: %r" % (text,))
    value = float(match.group(1))
    unit = (match.group(2) or "mm").strip().lower()
    factors = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "um": 0.001, "in": 25.4}
    return value * factors[unit]


def apply_mesh(mesh):
    mesh.UseAdaptiveSizing = False
    mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")
    mesh.GenerateMesh()
    adaptive = mesh.UseAdaptiveSizing
    raw = mesh.ElementSize
    actual = parse_length_mm(raw)
    return {
        "requested_mm": float(ELEMENT_SIZE_MM),
        "actual_mm": actual,
        "readback": to_text(raw),
        "adaptive": to_text(adaptive),
    }


def apply_material_override(model, bodies):
    material_names = sorted(set([str(b.Material) for b in bodies]))
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if str(m.Name) == material_names[0]]
    if len(matches) != 1:
        raise RuntimeError("cannot resolve material %r matches=%d" % (material_names[0], len(matches)))
    material = matches[0]
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    hit_density = False
    hit_elasticity = False
    for index in range(int(mp.Count)):
        prop = mp.Item[index]
        pname = str(prop.Name)
        if pname == "Density":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_DENSITY))
            hit_density = True
        elif pname == "Elasticity":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_E_PA))
            prop.MaterialPropertyDatas.Item[0].Variables.Item[1].SetDoubleData(0, float(MATERIAL_NU))
            hit_elasticity = True
    if not hit_density or not hit_elasticity:
        raise RuntimeError("material props missing density=%s elasticity=%s" % (hit_density, hit_elasticity))
    model.Materials.RefreshMaterials()
    return material, eda, mp


def dump_table(table):
    out = {}
    try:
        rows = int(table.RowsCount)
    except Exception as exc:
        return {"rows_error": repr(exc)}
    out["rows"] = rows
    try:
        out["table_name"] = to_text(table.Name)
    except Exception as exc:
        out["table_name"] = "ERR " + repr(exc)
    try:
        out["definition_method"] = to_text(table.DefinitionMethod)
    except Exception as exc:
        out["definition_method"] = "ERR " + repr(exc)
    try:
        out["behavior"] = to_text(table.Behavior)
    except Exception as exc:
        out["behavior"] = "ERR " + repr(exc)
    variables = []
    count = 0
    try:
        count = int(table.Variables.Count)
    except Exception as exc:
        out["variables_count_error"] = repr(exc)
    for j in range(count):
        try:
            v = table.Variables.Item[j]
        except Exception as exc:
            variables.append({"index": j, "error": repr(exc)})
            continue
        info = {"index": j}
        for key, attr in (("name", "Name"), ("unit", "Unit"), ("type_name", "TypeName"),
                          ("default_units", "DefaultUnits"), ("quantity_type", "QuantityType"),
                          ("dependent", "Dependent"), ("data_type", "DataType")):
            info[key] = to_text(safe(v, attr))
        vals = []
        for r in range(rows):
            try:
                vals.append(to_text(v.GetAsDouble(r)))
            except Exception as exc:
                vals.append("ERR " + repr(exc))
        info["values"] = vals
        variables.append(info)
    out["variables"] = variables
    return out


def dump_material_properties(mp):
    items = []
    for i in range(int(mp.Count)):
        try:
            prop = mp.Item[i]
        except Exception as exc:
            items.append({"index": i, "error": repr(exc)})
            continue
        row = {"index": i}
        for key, attr in (("name", "Name"), ("type_name", "TypeName"), ("behavior", "Behavior"),
                          ("definition_method", "DefinitionMethod"), ("suppressed", "Suppressed")):
            row[key] = to_text(safe(prop, attr))
        try:
            coll = prop.MaterialPropertyDatas
            row["tables_count"] = int(coll.Count)
            tables = []
            for t in range(int(coll.Count)):
                try:
                    tables.append(dump_table(coll.Item[t]))
                except Exception as exc:
                    tables.append({"error": repr(exc)})
            row["tables"] = tables
        except Exception as exc:
            row["tables_error"] = repr(exc)
        items.append(row)
    return items


STRESS_UNIT_TO_PA = {
    "pa": 1.0,
    "kpa": 1.0e3,
    "mpa": 1.0e6,
    "gpa": 1.0e9,
    "n/m^2": 1.0,
    "n m^-2": 1.0,
    "n*m^-2": 1.0,
    "n/mm^2": 1.0e6,
    "n mm^-2": 1.0e6,
}


def write_sn_curve(model, mp, points):
    report = {"attempts": []}
    sn_index = None
    sn_prop = None
    for i in range(int(mp.Count)):
        prop = mp.Item[i]
        name = to_text(safe(prop, "Name")).strip().lower()
        tname = to_text(safe(prop, "TypeName")).strip().lower()
        if name in ("s-n curve", "sn curve", "s-n_curve") or "s-n" in name or "sn_curve" in tname or "sn curve" in tname or "sncurve" in tname:
            sn_index = i
            sn_prop = prop
            break
    report["sn_index"] = sn_index
    if sn_prop is None:
        report["found"] = False
        return False, report
    report["found"] = True
    report["before"] = {
        "name": to_text(safe(sn_prop, "Name")),
        "type_name": to_text(safe(sn_prop, "TypeName")),
        "suppressed": to_text(safe(sn_prop, "Suppressed")),
        "tables": dump_table(sn_prop.MaterialPropertyDatas.Item[0]),
    }
    try:
        try:
            sn_prop.Suppressed = False
            report["unsuppressed"] = True
        except Exception as exc:
            report["unsuppressed"] = "ERR " + repr(exc)
        coll = sn_prop.MaterialPropertyDatas
        if int(coll.Count) < 1:
            raise RuntimeError("S-N Curve property has no MaterialPropertyDatas table")
        table = coll.Item[0]
        n = len(points)
        rows = int(table.RowsCount)
        if rows < n:
            table.AddRows(n - rows)
            report["attempts"].append("AddRows(%d) rows=%d->%d" % (n - rows, rows, int(table.RowsCount)))
        elif rows > n:
            extra = rows - n
            removed = False
            for args in ((n, extra, True), (n, extra, False)):
                try:
                    table.RemoveRows(*args)
                    report["attempts"].append("RemoveRows%r rows->%d" % (args, int(table.RowsCount)))
                    removed = True
                    break
                except Exception as exc:
                    report["attempts"].append("RemoveRows%r ERR %r" % (args, exc))
            if not removed:
                try:
                    table.RemoveAll()
                    table.AddRows(n)
                    report["attempts"].append("RemoveAll+AddRows rows->%d" % int(table.RowsCount))
                except Exception as exc:
                    report["attempts"].append("RemoveAll+AddRows ERR %r" % (exc,))
        rows_now = int(table.RowsCount)
        report["rows_before_write"] = rows_now
        stress_var = None
        cycles_var = None
        variables = []
        for j in range(int(table.Variables.Count)):
            v = table.Variables.Item[j]
            nm = to_text(safe(v, "Name")).strip().lower()
            variables.append({"index": j, "name": nm, "unit": to_text(safe(v, "Unit"))})
            if stress_var is None and ("stress" in nm or "amplitude" in nm):
                stress_var = v
            if cycles_var is None and ("cycle" in nm or "life" in nm):
                cycles_var = v
        report["variables"] = variables
        if stress_var is None:
            stress_var = table.Variables.Item[0]
        if cycles_var is None:
            cycles_var = table.Variables.Item[1]
        s_unit = to_text(safe(stress_var, "Unit")).strip()
        c_unit = to_text(safe(cycles_var, "Unit")).strip()
        report["stress_unit"] = s_unit
        report["cycles_unit"] = c_unit
        factor = STRESS_UNIT_TO_PA.get(s_unit.lower())
        if factor is None:
            raise RuntimeError("unsupported S-N stress unit %r" % (s_unit,))
        for row in range(n):
            stress_pa = float(points[row][0])
            cycles = float(points[row][1])
            stress_native = stress_pa / factor
            stress_var.SetDoubleData(row, stress_native)
            cycles_var.SetDoubleData(row, cycles)
            report["attempts"].append("SetDoubleData row=%d stress_in_unit=%r cycles=%r" % (row, stress_native, cycles))
        model.Materials.RefreshMaterials()
        report["after"] = dump_table(table)
        report["write_ok"] = True
        return True, report
    except Exception as exc:
        report["write_ok"] = False
        report["write_error"] = repr(exc) + "\n" + traceback.format_exc()
        try:
            report["after"] = dump_table(sn_prop.MaterialPropertyDatas.Item[0])
        except Exception:
            pass
        return False, report


def set_field_components(obj, vector):
    try:
        obj.DefineBy = LoadDefineBy.Components
    except Exception:
        pass
    names = ("XComponent", "YComponent", "ZComponent")
    for index in range(3):
        field = getattr(obj, names[index])
        variable = field.Output
        if variable is None:
            raise RuntimeError("%s has no output variable" % names[index])
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(vector[index]), "N")]


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
    selection.Ids = [int(item) for item in ids]
    return selection


def dump_fatigue_tool(fatigue):
    out = {}
    for attr in ("Name", "AnalysisType", "LoadingType", "LoadingRatio", "StressComponent",
                 "MeanStressTheory", "ScaleFactor", "FatigueStrengthFactor", "InfiniteLife",
                 "ResultsInput", "MethodSelection", "FrequencySelection", "ExposureDuration",
                 "Frequency", "HistoryDataLocation", "BinSize", "OneCycleIsEqualTo",
                 "UseQuickRainflowCounting", "ObjectState", "State", "Suppressed"):
        out[attr] = to_text(safe(fatigue, attr))
    return out


def dump_result_obj(obj):
    out = {}
    for attr in ("Name", "ObjectState", "State", "Maximum", "Minimum", "DesignLife", "Method",
                 "AverageAcrossBodies"):
        out[attr] = to_text(safe(obj, attr))
    return out


def main():
    model = ExtAPI.DataModel.Project.Model
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    PROBE["body_count"] = len(bodies)
    for index in range(len(bodies)):
        if index not in ACTIVE_BODY_INDICES:
            bodies[index].Suppressed = True
    material, eda, mp = apply_material_override(model, bodies)
    save_probe("material", {
        "workbench_material": str(material.Name),
        "properties": [to_text(safe(mp.Item[i], "Name")) for i in range(int(mp.Count))],
        "type_name": to_text(safe(eda, "GetType")),
    })
    PROBE["material_before_sn"] = dump_material_properties(mp)
    save_probe("material_before_sn_tables", PROBE.pop("material_before_sn"))

    sn_ok, sn_report = write_sn_curve(model, mp, SN_POINTS)
    PROBE["sn_curve_write_ok"] = sn_ok
    save_probe("sn_curve", sn_report)

    analysis = list(model.GetChildren(DataModelObjectCategory.Analysis, True))[0]
    selection_enum = SelectionTypeEnum.GeometryEntities
    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS)
    force = analysis.AddForce()
    force.Location = make_selection(FORCE_FACE_IDS)
    set_field_components(force, FORCE_VECTOR_N)
    mesh_info = apply_mesh(model.Mesh)
    PROBE["mesh"] = mesh_info
    save_probe("static_setup", {"fixed_face_ids": FIXED_FACE_IDS, "force_face_ids": FORCE_FACE_IDS,
                                "force_vector_N": FORCE_VECTOR_N, "mesh": mesh_info})

    solution = analysis.Solution
    deformation = solution.AddTotalDeformation()
    stress = solution.AddEquivalentStress()
    PROBE["static_before_solve"] = {
        "deformation": dump_result_obj(deformation),
        "stress": dump_result_obj(stress),
    }

    fatigue = None
    fatigue_report = {"create_ok": False, "props_set": {}, "results_create": {}}
    try:
        fatigue = solution.AddFatigueTool()
        fatigue_report["create_ok"] = True
        fatigue_report["initial"] = dump_fatigue_tool(fatigue)
    except Exception as exc:
        fatigue_report["create_error"] = repr(exc) + "\n" + traceback.format_exc()
    if fatigue is not None:
        prop_specs = [
            ("AnalysisType", ("FatigueToolAnalysisType", "StressLife")),
            ("LoadingType", ("FatigueLoadType", "FullyReversed")),
            ("StressComponent", ("FatigueStressComponentType", "FatigueToolSignedVonMises")),
            ("ResultsInput", ("FatigueToolResultsInputType", "Stress")),
            ("MeanStressTheory", ("MeanStressTheoryType", "NoneStress")),
            ("ScaleFactor", 1.0),
            ("FatigueStrengthFactor", 1.0),
            ("InfiniteLife", 1000000000.0),
        ]
        for prop_name, spec in prop_specs:
            try:
                if isinstance(spec, tuple):
                    value = enum_value(spec[0], spec[1])
                    how = "enum %s.%s" % spec
                else:
                    value = spec
                    how = "literal"
                setattr(fatigue, prop_name, value)
                fatigue_report["props_set"][prop_name] = {"ok": True, "via": how,
                                                          "readback": to_text(safe(fatigue, prop_name))}
            except Exception as exc:
                fatigue_report["props_set"][prop_name] = {"ok": False, "error": repr(exc),
                                                          "readback": to_text(safe(fatigue, prop_name))}
        fatigue_report["after_props"] = dump_fatigue_tool(fatigue)
        for method_name, key in (("AddLife", "life"), ("AddDamage", "damage"),
                                 ("AddSafetyFactor", "safety_factor")):
            try:
                obj = getattr(fatigue, method_name)()
                fatigue_report["results_create"][key] = {"ok": True, "created": dump_result_obj(obj)}
                globals()[key.upper()] = obj
            except Exception as exc:
                fatigue_report["results_create"][key] = {"ok": False, "error": repr(exc) + "\n" + traceback.format_exc()}
    PROBE["fatigue"] = fatigue_report
    save_probe("fatigue_tool", fatigue_report)

    pre_solve = {"analysis_state": to_text(safe(analysis, "ObjectState")),
                 "solution_status": to_text(safe(solution, "Status")),
                 "solution_state": to_text(safe(solution, "ObjectState"))}
    for key in ("LIFE", "DAMAGE", "SAFETY_FACTOR"):
        if key in globals():
            pre_solve[key] = dump_result_obj(globals()[key])
    PROBE["pre_solve"] = pre_solve
    save_probe("pre_solve", pre_solve)

    solve_record = {}
    try:
        model.Solve(True)
        solve_record["solve_call_ok"] = True
    except Exception as exc:
        solve_record["solve_call_ok"] = False
        solve_record["solve_error"] = repr(exc) + "\n" + traceback.format_exc()
    post_solve = {
        "analysis_state": to_text(safe(analysis, "ObjectState")),
        "analysis_state_attr": to_text(safe(analysis, "State")),
        "solution_status": to_text(safe(solution, "Status")),
        "solution_state": to_text(safe(solution, "ObjectState")),
        "deformation": dump_result_obj(deformation),
        "stress": dump_result_obj(stress),
    }
    if fatigue is not None:
        post_solve["fatigue_tool"] = dump_fatigue_tool(fatigue)
    for key in ("LIFE", "DAMAGE", "SAFETY_FACTOR"):
        if key in globals():
            post_solve[key] = dump_result_obj(globals()[key])
    solve_record["post_solve"] = post_solve
    PROBE["solve"] = solve_record
    save_probe("solve", solve_record)

    result = {
        "schema_version": "1.0",
        "probe": "phase3_fatigue_probe01",
        "mesh_element_size_mm": mesh_info["actual_mm"],
        "probe_complete": True,
        "sn_curve_write_ok": sn_ok,
        "fatigue_create_ok": fatigue is not None,
        "solve_call_ok": solve_record.get("solve_call_ok", False),
        "analysis_state": post_solve.get("analysis_state"),
        "solution_status": post_solve.get("solution_status"),
    }
    write_text(RESULT_PATH, json.dumps(result, ensure_ascii=True, sort_keys=True))


try:
    main()
    status = "OK"
except Exception as exc:
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    status = "FAIL"
    try:
        save_probe("fatal_error", repr(exc) + "\n" + traceback.format_exc())
    except Exception:
        pass

write_text(STATUS_PATH, status)
