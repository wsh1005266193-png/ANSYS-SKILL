import json
import math
import os
import re
import time
import traceback

FATIGUE_LOADING_TYPE = "fully_reversed"
FATIGUE_LOADING_RATIO = None
FATIGUE_STRESS_COMPONENT = "signed_von_mises"
FATIGUE_SCALE_FACTOR = 1.0
FATIGUE_INFINITE_LIFE = 1000000000.0
FATIGUE_EXPOSURE_DURATION_S = None
FATIGUE_FREQUENCY_SELECTION = None
FATIGUE_SPECTRAL_METHOD = None
SN_CURVE_POINTS = [[400000000.0, 1000.0], [200000000.0, 10000.0], [100000000.0, 100000.0], [50000000.0, 1000000.0]]

STRESS_UNIT_TO_PA = {"gpa": 1000000000.0, "kpa": 1000.0, "mpa": 1000000.0, "n m^-2": 1.0, "n mm^-2": 1000000.0, "n*m^-2": 1.0, "n/m^2": 1.0, "n/mm^2": 1000000.0, "pa": 1.0}
LOADING_TYPE_ENUMS = {"fully_reversed": ["FatigueLoadType", "FullyReversed"], "history": ["FatigueLoadType", "HistoryData"], "ratio": ["FatigueLoadType", "Ratio"], "zero_based": ["FatigueLoadType", "ZeroBased"]}
STRESS_COMPONENT_ENUMS = {"abs_max_principal": ["FatigueStressComponentType", "FatigueToolAbsMaxPrincipal"], "max_principal": ["FatigueStressComponentType", "FatigueToolMaxPrincipal"], "max_shear": ["FatigueStressComponentType", "FatigueToolMaxShear"], "signed_von_mises": ["FatigueStressComponentType", "FatigueToolSignedVonMises"], "von_mises": ["FatigueStressComponentType", "FatigueToolVon_Mises"]}
FREQUENCY_SELECTION_ENUMS = {"multiple": ["FatigueFrequencySelection", "MultipleFrequency"], "sine_sweep": ["FatigueFrequencySelection", "SineSweep"], "single": ["FatigueFrequencySelection", "SingleFrequency"]}
SPECTRAL_METHOD_ENUMS = {"narrow_band": ["FatigueToolMethod", "NarrowBand"], "steinberg": ["FatigueToolMethod", "Steinberg"], "wirsching": ["FatigueToolMethod", "Wirsching"]}


def to_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def safe_text(obj, name):
    try:
        return to_text(getattr(obj, name))
    except Exception as exc:
        return "ERR " + repr(exc)


def is_finite_number(value):
    return value == value and value != float("inf") and value != float("-inf")


def parse_number(value):
    text = to_text(value)
    match = re.match(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)", text)
    if not match:
        raise RuntimeError("cannot parse numeric value from %r" % (text,))
    number = float(match.group(1))
    if not is_finite_number(number):
        raise RuntimeError("non-finite numeric value %r" % (text,))
    return number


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


def write_sn_curve(model, material, points):
    """Overwrite the active material's Engineering Data S-N Curve table."""
    n = len(points)
    if n < 2:
        raise RuntimeError("at least two S-N points are required")
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    sn_prop = None
    prop_names = []
    for i in range(int(mp.Count)):
        prop = mp.Item[i]
        name = to_text(prop.Name).strip()
        prop_names.append(name)
        tname = safe_text(prop, "TypeName").strip().lower()
        lname = name.lower()
        if lname == "s-n curve" or "s-n" in lname or "sn_curve" in tname:
            sn_prop = prop
            break
    if sn_prop is None:
        raise RuntimeError(
            "Engineering Data material %r has no S-N Curve property; properties=%r"
            % (to_text(material.Name), prop_names)
        )
    try:
        sn_prop.Suppressed = False
    except Exception:
        pass
    coll = sn_prop.MaterialPropertyDatas
    if int(coll.Count) < 1:
        raise RuntimeError("S-N Curve property has no table")
    table = coll.Item[0]
    rows = int(table.RowsCount)
    if rows > 0:
        table.RemoveRows(0, rows - 1, False)
    rows = int(table.RowsCount)
    if rows < n:
        table.AddRows(n - rows)
    rows = int(table.RowsCount)
    if rows > n:
        table.RemoveRows(n, rows - 1, False)
    rows = int(table.RowsCount)
    guard = 0
    while rows > n and guard < 1000:
        table.RemoveRows(rows - 1, rows - 1, False)
        new_rows = int(table.RowsCount)
        if new_rows >= rows:
            raise RuntimeError("cannot trim S-N Curve rows: rows=%d target=%d" % (rows, n))
        rows = new_rows
        guard += 1
    if rows != n:
        raise RuntimeError("S-N Curve row count is %d, expected %d" % (rows, n))

    stress_var = None
    cycles_var = None
    mean_var = None
    variables = []
    for j in range(int(table.Variables.Count)):
        v = table.Variables.Item[j]
        nm = to_text(v.Name).strip()
        lname = nm.lower()
        variables.append({"index": j, "name": nm, "unit": to_text(v.Unit)})
        if stress_var is None and ("alternating stress" in lname or "stress amplitude" in lname or lname == "stress"):
            stress_var = v
        elif cycles_var is None and lname in ("cycles", "cycle", "life"):
            cycles_var = v
        elif mean_var is None and "mean stress" in lname:
            mean_var = v
    if stress_var is None or cycles_var is None:
        raise RuntimeError("S-N Curve table variables not recognized: %r" % (variables,))
    stress_unit = to_text(stress_var.Unit).strip()
    factor = STRESS_UNIT_TO_PA.get(stress_unit.lower())
    if factor is None:
        raise RuntimeError("unsupported S-N Curve stress unit %r" % (stress_unit,))
    cycles_unit = to_text(cycles_var.Unit).strip()
    if cycles_unit.lower() not in ("", "cycles", "cycle", "dimensionless"):
        raise RuntimeError("unsupported S-N Curve cycles unit %r" % (cycles_unit,))

    for row in range(n):
        stress_value = float(points[row][0]) / factor
        cycles_value = float(points[row][1])
        stress_var.SetDoubleData(row, stress_value)
        cycles_var.SetDoubleData(row, cycles_value)
        if mean_var is not None:
            mean_var.SetDoubleData(row, 0.0)
    model.Materials.RefreshMaterials()

    actual_rows = int(table.RowsCount)
    if actual_rows != n:
        raise RuntimeError("S-N Curve row count after write is %d, expected %d" % (actual_rows, n))
    actual_pairs = []
    mean_values = []
    for row in range(n):
        stress_native = float(stress_var.GetAsDouble(row))
        cycles_read = float(cycles_var.GetAsDouble(row))
        actual_pairs.append((cycles_read, stress_native))
        if mean_var is not None:
            mean_values.append(float(mean_var.GetAsDouble(row)))
    expected_pairs = sorted([(float(p[1]), float(p[0]) / factor) for p in points])
    actual_sorted = sorted(actual_pairs)
    for index in range(n):
        exp_cycles, exp_stress = expected_pairs[index]
        got_cycles, got_stress = actual_sorted[index]
        if abs(got_cycles - exp_cycles) > max(1e-9, 1e-9 * abs(exp_cycles)):
            raise RuntimeError("S-N Curve cycles readback mismatch at sorted row %d: expected %r got %r"
                               % (index, exp_cycles, got_cycles))
        if abs(got_stress - exp_stress) > max(1e-9, 1e-9 * abs(exp_stress)):
            raise RuntimeError("S-N Curve stress readback mismatch at sorted row %d: expected %r got %r"
                               % (index, exp_stress, got_stress))
    readback_points = []
    for cycles_read, stress_native in actual_sorted:
        readback_points.append({
            "stress_amplitude_Pa": stress_native * factor,
            "cycles": cycles_read,
            "alternating_stress_value": stress_native,
            "cycles_unit": cycles_unit,
        })
    return {
        "row_count_before": None,
        "row_count_after": actual_rows,
        "stress_unit": stress_unit,
        "stress_unit_to_pa": factor,
        "cycles_unit": cycles_unit,
        "variables": variables,
        "requested_points": [{"stress_amplitude_Pa": float(p[0]), "cycles": float(p[1])} for p in points],
        "readback_points": readback_points,
        "mean_stress_values": mean_values,
    }


def configure_fatigue_tool(solution):
    """Create and configure the Stress Life Fatigue Tool and its 3 result objects."""
    fatigue = solution.AddFatigueTool()
    fatigue.AnalysisType = enum_value("FatigueToolAnalysisType", "StressLife")
    lt_type, lt_member = LOADING_TYPE_ENUMS[FATIGUE_LOADING_TYPE]
    fatigue.LoadingType = enum_value(lt_type, lt_member)
    if FATIGUE_LOADING_RATIO is not None:
        fatigue.LoadingRatio = float(FATIGUE_LOADING_RATIO)
    sc_type, sc_member = STRESS_COMPONENT_ENUMS[FATIGUE_STRESS_COMPONENT]
    fatigue.StressComponent = enum_value(sc_type, sc_member)
    fatigue.ResultsInput = enum_value("FatigueToolResultsInputType", "Stress")
    fatigue.MeanStressTheory = enum_value("MeanStressTheoryType", "NoneStress")
    fatigue.FatigueStrengthFactor = 1.0
    fatigue.ScaleFactor = float(FATIGUE_SCALE_FACTOR)
    if FATIGUE_INFINITE_LIFE is not None:
        fatigue.InfiniteLife = float(FATIGUE_INFINITE_LIFE)
    if FATIGUE_EXPOSURE_DURATION_S is not None:
        fatigue.ExposureDuration = Quantity(float(FATIGUE_EXPOSURE_DURATION_S), "s")
    if FATIGUE_FREQUENCY_SELECTION is not None:
        fs_type, fs_member = FREQUENCY_SELECTION_ENUMS[FATIGUE_FREQUENCY_SELECTION]
        fatigue.FrequencySelection = enum_value(fs_type, fs_member)
    if FATIGUE_SPECTRAL_METHOD is not None:
        sm_type, sm_member = SPECTRAL_METHOD_ENUMS[FATIGUE_SPECTRAL_METHOD]
        fatigue.MethodSelection = enum_value(sm_type, sm_member)
    life = fatigue.AddLife()
    damage = fatigue.AddDamage()
    safety_factor = fatigue.AddSafetyFactor()
    return fatigue, life, damage, safety_factor


def fatigue_tool_properties(fatigue):
    out = {}
    for attr in ("Name", "AnalysisType", "LoadingType", "LoadingRatio", "StressComponent",
                 "MeanStressTheory", "ScaleFactor", "FatigueStrengthFactor", "InfiniteLife",
                 "ResultsInput", "MethodSelection", "FrequencySelection", "ExposureDuration",
                 "Frequency", "HistoryDataLocation", "BinSize", "OneCycleIsEqualTo",
                 "UseQuickRainflowCounting", "ObjectState", "State"):
        out[attr] = safe_text(fatigue, attr)
    return out


def result_state(obj):
    return {
        "name": safe_text(obj, "Name"),
        "object_state": safe_text(obj, "ObjectState"),
        "state": safe_text(obj, "State"),
        "maximum": safe_text(obj, "Maximum"),
        "minimum": safe_text(obj, "Minimum"),
    }


RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = [1]
FIXED_FACE_IDS = [368]
ELEMENT_SIZE_MM = 2.0
SUPPRESS_INACTIVE = True
RESULT_PREFIX = "static_fatigue"
MATERIAL_ENABLED = True
MATERIAL_LABEL = "STEEL-LIKE-200GPA"
MATERIAL_E_PA = 200000000000.0
MATERIAL_NU = 0.3
MATERIAL_DENSITY = 7850.0
GRAVITY_ENABLED = False
GRAVITY_ACCEL_VECTOR_M_S2 = []
FORCE_LOADS = [{"face_ids": [362], "vector_N": [0.0, 100.0, 0.0]}]
PRESSURE_LOADS = []

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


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


def read_load_components(obj, names):
    out = {}
    for name in names:
        try:
            variable = getattr(obj, name).Output
            out[name] = [to_text(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def make_selection(ids, selection_enum):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    selection.Ids = [int(item) for item in ids]
    return selection


def select_analysis(model):
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    if not analyses:
        analyses = [model.AddStaticStructuralAnalysis()]
    if len(analyses) != 1:
        raise RuntimeError("expected exactly one analysis, got %d" % len(analyses))
    return analyses[0]


_LENGTH_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_length_mm(raw):
    text = to_text(raw)
    match = _LENGTH_RE.match(text)
    if not match:
        raise Exception("cannot parse mesh.ElementSize readback: %r" % (text,))
    value = float(match.group(1))
    if not is_finite_number(value):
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
    mesh.UseAdaptiveSizing = False
    mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")
    mesh.GenerateMesh()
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
        "mesh_element_size_readback": to_text(raw),
        "mesh_use_adaptive_sizing_readback": to_text(adaptive),
    }


def find_active_material(model, bodies):
    names = sorted(set([str(b.Material) for b in bodies if not b.Suppressed]))
    if len(names) != 1:
        raise RuntimeError("single-material scope requires one active material, got %r" % names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if str(m.Name) == names[0]]
    if len(matches) != 1:
        raise RuntimeError("cannot uniquely resolve material %r (matches=%d)" % (names[0], len(matches)))
    return matches[0]


def apply_material_override(model, bodies):
    material = find_active_material(model, bodies)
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
        raise RuntimeError("material property objects missing: density=%s elasticity=%s" % (hit_density, hit_elasticity))
    model.Materials.RefreshMaterials()
    as_dict = material.GetAsDictionary()
    rho = float(as_dict["Density"]["Density"][1][0])
    ee = as_dict["Isotropic Elasticity"]
    e_read = float(ee["Young's Modulus"][1][0])
    nu_read = float(ee["Poisson's Ratio"][1][0])
    if abs(rho - MATERIAL_DENSITY) > 1e-9 * max(1.0, abs(MATERIAL_DENSITY)):
        raise RuntimeError("density verification failed: %r vs %r" % (rho, MATERIAL_DENSITY))
    if abs(e_read - MATERIAL_E_PA) > 1e-9 * max(1.0, abs(MATERIAL_E_PA)):
        raise RuntimeError("Young modulus verification failed: %r vs %r" % (e_read, MATERIAL_E_PA))
    if abs(nu_read - MATERIAL_NU) > 1e-9:
        raise RuntimeError("Poisson ratio verification failed: %r vs %r" % (nu_read, MATERIAL_NU))
    return material, {
        "mode": "modified_single_material_in_place",
        "requested_label": MATERIAL_LABEL,
        "workbench_material": str(material.Name),
        "youngs_modulus_Pa": e_read,
        "poisson_ratio": nu_read,
        "density_kg_m3": rho,
    }


def apply_gravity_load(analysis):
    gravity = analysis.AddEarthGravity()
    physical = [float(x) for x in GRAVITY_ACCEL_VECTOR_M_S2]
    # Live v252: raw EarthGravity component outputs are the negation of the physical
    # gravitational acceleration applied by the solver, so store the negated triplet.
    stored = [-physical[0], -physical[1], -physical[2]]
    names = ("XComponent", "YComponent", "ZComponent")
    for index in range(3):
        variable = getattr(gravity, names[index]).Output
        if variable is None:
            raise RuntimeError("%s has no output variable" % names[index])
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(stored[index]), "m/s^2")]
    record = {
        "load_type": "earth_gravity",
        "act_constructor": "AddEarthGravity",
        "requested_acceleration_vector_m_s2": physical,
        "stored_field_outputs": stored,
        "field_output_readback": read_load_components(gravity, names),
    }
    visible = {}
    for name in names:
        try:
            visible[name] = to_text(gravity.GetPropertyValue(name))
        except Exception as exc:
            visible[name] = "ERR " + repr(exc)
    record["visible_property_readback"] = visible
    for prop in ("Direction", "LoadVectorAssignment"):
        record[prop] = safe_text(gravity, prop)
    return record


def apply_force_loads(analysis, selection_enum):
    records = []
    for index in range(len(FORCE_LOADS)):
        item = FORCE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        vector = [float(x) for x in item["vector_N"]]
        force = analysis.AddForce()
        force.Location = make_selection(face_ids, selection_enum)
        set_field_components(force, vector)
        record = {
            "load_index": index,
            "load_type": "force",
            "act_constructor": "AddForce",
            "face_ids": face_ids,
            "requested_vector_N": vector,
            "field_output_readback": read_load_components(force, ("XComponent", "YComponent", "ZComponent")),
        }
        record["define_by"] = safe_text(force, "DefineBy")
        records.append(record)
    return records


def apply_pressure_loads(analysis, selection_enum):
    records = []
    for index in range(len(PRESSURE_LOADS)):
        item = PRESSURE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        magnitude = float(item["magnitude_Pa"])
        pressure = analysis.AddPressure()
        pressure.Location = make_selection(face_ids, selection_enum)
        pressure.Magnitude = Quantity(magnitude, "Pa")
        record = {
            "load_index": index,
            "load_type": "pressure",
            "act_constructor": "AddPressure",
            "face_ids": face_ids,
            "requested_magnitude_Pa": magnitude,
            "field_output_readback": read_load_components(pressure, ("Magnitude",)),
        }
        for prop in ("DefineBy", "AppliedBy", "LoadedArea"):
            record[prop] = safe_text(pressure, prop)
        try:
            record["visible_magnitude_readback"] = to_text(pressure.GetPropertyValue("Magnitude"))
        except Exception as exc:
            record["visible_magnitude_readback"] = "ERR " + repr(exc)
        records.append(record)
    return records


def main():
    model = ExtAPI.DataModel.Project.Model
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported model")
    for index in ACTIVE_BODY_INDICES:
        if index >= len(bodies):
            raise RuntimeError("active body index out of range: %d" % index)

    suppressed = []
    if SUPPRESS_INACTIVE:
        for index in range(len(bodies)):
            if index not in ACTIVE_BODY_INDICES:
                bodies[index].Suppressed = True
                suppressed.append(index)

    if MATERIAL_ENABLED:
        material, material_record = apply_material_override(model, bodies)
    else:
        material = find_active_material(model, bodies)
        material_record = {"mode": "model_default_unmodified"}

    sn_record = write_sn_curve(model, material, SN_CURVE_POINTS)

    active_masses = []
    for index in ACTIVE_BODY_INDICES:
        entry = {"body_index": index}
        entry["mass"] = safe_text(bodies[index], "Mass")
        active_masses.append(entry)

    analysis = select_analysis(model)
    selection_enum = SelectionTypeEnum.GeometryEntities

    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)

    gravity_record = None
    if GRAVITY_ENABLED:
        gravity_record = apply_gravity_load(analysis)
    force_records = apply_force_loads(analysis, selection_enum)
    pressure_records = apply_pressure_loads(analysis, selection_enum)

    mesh = model.Mesh
    mesh_info = apply_mesh(mesh)

    solution = analysis.Solution
    deformation = solution.AddTotalDeformation()
    stress = solution.AddEquivalentStress()
    reaction = solution.AddForceReaction()
    reaction.BoundaryConditionSelection = fixed
    fatigue, life, damage, safety_factor = configure_fatigue_tool(solution)
    fatigue_props_before = fatigue_tool_properties(fatigue)
    fatigue_pre = {
        "fatigue": result_state(fatigue),
        "life": result_state(life),
        "damage": result_state(damage),
        "safety_factor": result_state(safety_factor),
    }

    solve_started = time.time()
    model.Solve(True)
    solve_wall_seconds = time.time() - solve_started

    analysis_state = safe_text(analysis, "ObjectState")
    solution_status = safe_text(solution, "Status")
    solution_state = safe_text(solution, "ObjectState")
    if analysis_state != "Solved":
        raise RuntimeError("analysis ObjectState after solve is %r, expected 'Solved'" % (analysis_state,))
    if solution_state != "Solved":
        raise RuntimeError("solution ObjectState after solve is %r, expected 'Solved'" % (solution_state,))
    fatigue_object_state = safe_text(fatigue, "ObjectState")
    if fatigue_object_state != "Solved":
        raise RuntimeError("FatigueTool ObjectState after solve is %r, expected 'Solved'" % (fatigue_object_state,))

    result_objects = [("life", life), ("damage", damage), ("safety_factor", safety_factor)]
    fatigue_post = {"fatigue": result_state(fatigue)}
    numeric = {}
    for label, obj in result_objects:
        state = safe_text(obj, "ObjectState")
        if state != "Solved":
            raise RuntimeError("fatigue result %s ObjectState after solve is %r, expected 'Solved'" % (label, state))
        rec = result_state(obj)
        fatigue_post[label] = rec
        numeric[label] = {
            "maximum": parse_number(rec["maximum"]),
            "minimum": parse_number(rec["minimum"]),
            "maximum_readback": rec["maximum"],
            "minimum_readback": rec["minimum"],
        }
    if numeric["life"]["maximum"] <= 0 or numeric["life"]["minimum"] <= 0:
        raise RuntimeError("fatigue life must be positive: %r" % (numeric["life"],))
    if numeric["damage"]["maximum"] < 0 or numeric["damage"]["minimum"] < 0:
        raise RuntimeError("fatigue damage must be non-negative: %r" % (numeric["damage"],))
    if numeric["safety_factor"]["maximum"] <= 0 or numeric["safety_factor"]["minimum"] <= 0:
        raise RuntimeError("fatigue safety factor must be positive: %r" % (numeric["safety_factor"],))

    fatigue_rate = fatigue_tool_properties(fatigue)
    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "generator": "mechanical_static_fatigue",
        "result_prefix": RESULT_PREFIX,
        "material_mode": material_record["mode"],
        "material": material_record,
        "active_body_indices": list(ACTIVE_BODY_INDICES),
        "active_body_masses": active_masses,
        "suppressed_body_indices": suppressed,
        "fixed_face_ids": list(FIXED_FACE_IDS),
        "element_size_mm": ELEMENT_SIZE_MM,
        "mesh_element_size_mm": mesh_info["mesh_element_size_mm"],
        "mesh_element_size_requested_mm": mesh_info["mesh_element_size_requested_mm"],
        "mesh_element_size_readback": mesh_info["mesh_element_size_readback"],
        "mesh_use_adaptive_sizing_readback": mesh_info["mesh_use_adaptive_sizing_readback"],
        "gravity_enabled": bool(GRAVITY_ENABLED),
        "gravity": gravity_record,
        "force_load_count": len(force_records),
        "force_loads": force_records,
        "pressure_load_count": len(pressure_records),
        "pressure_loads": pressure_records,
        "max_total_deformation": to_text(deformation.Maximum),
        "max_equivalent_stress": to_text(stress.Maximum),
        "deformation_min": to_text(deformation.Minimum),
        "stress_min": to_text(stress.Minimum),
        "reaction_total": to_text(reaction.Total),
        "reaction_x": to_text(reaction.XAxis),
        "reaction_y": to_text(reaction.YAxis),
        "reaction_z": to_text(reaction.ZAxis),
        "fatigue_method": "stress_life",
        "fatigue_loading_type": FATIGUE_LOADING_TYPE,
        "fatigue_loading_type_readback": fatigue_rate["LoadingType"],
        "fatigue_loading_ratio": FATIGUE_LOADING_RATIO,
        "fatigue_loading_ratio_readback": fatigue_rate["LoadingRatio"],
        "fatigue_stress_component": FATIGUE_STRESS_COMPONENT,
        "fatigue_stress_component_readback": fatigue_rate["StressComponent"],
        "fatigue_scale_factor": float(FATIGUE_SCALE_FACTOR),
        "fatigue_scale_factor_readback": fatigue_rate["ScaleFactor"],
        "fatigue_infinite_life_cycles": FATIGUE_INFINITE_LIFE,
        "fatigue_infinite_life_readback": fatigue_rate["InfiniteLife"],
        "fatigue_fatigue_strength_factor": 1.0,
        "fatigue_fatigue_strength_factor_readback": fatigue_rate["FatigueStrengthFactor"],
        "fatigue_mean_stress_theory": fatigue_rate["MeanStressTheory"],
        "fatigue_results_input": fatigue_rate["ResultsInput"],
        "fatigue_analysis_type_readback": fatigue_rate["AnalysisType"],
        "fatigue_tool_created": True,
        "fatigue_tool_state_before_solve": fatigue_pre["fatigue"]["object_state"],
        "fatigue_tool_state_after_solve": fatigue_post["fatigue"]["object_state"],
        "fatigue_tool_properties_before_solve": fatigue_props_before,
        "fatigue_tool_properties_after_solve": fatigue_rate,
        "fatigue_analysis_state_after_solve": analysis_state,
        "fatigue_solution_status_after_solve": solution_status,
        "fatigue_solution_state_after_solve": solution_state,
        "fatigue_solve_wall_seconds": solve_wall_seconds,
        "fatigue_solve_driver": "model.Solve(True)",
        "sn_curve_row_count": sn_record["row_count_after"],
        "sn_curve_stress_unit": sn_record["stress_unit"],
        "sn_curve_cycles_unit": sn_record["cycles_unit"],
        "sn_curve_points_requested": sn_record["requested_points"],
        "sn_curve_points_readback": sn_record["readback_points"],
        "sn_curve_mean_stress_values": sn_record["mean_stress_values"],
        "fatigue_results_before_solve": fatigue_pre,
        "fatigue_results_after_solve": fatigue_post,
        "fatigue_life_maximum_cycles": numeric["life"]["maximum"],
        "fatigue_life_minimum_cycles": numeric["life"]["minimum"],
        "fatigue_life_maximum_readback": numeric["life"]["maximum_readback"],
        "fatigue_life_minimum_readback": numeric["life"]["minimum_readback"],
        "fatigue_damage_maximum": numeric["damage"]["maximum"],
        "fatigue_damage_minimum": numeric["damage"]["minimum"],
        "fatigue_damage_maximum_readback": numeric["damage"]["maximum_readback"],
        "fatigue_damage_minimum_readback": numeric["damage"]["minimum_readback"],
        "fatigue_safety_factor_maximum": numeric["safety_factor"]["maximum"],
        "fatigue_safety_factor_minimum": numeric["safety_factor"]["minimum"],
        "fatigue_safety_factor_maximum_readback": numeric["safety_factor"]["maximum_readback"],
        "fatigue_safety_factor_minimum_readback": numeric["safety_factor"]["minimum_readback"],
    }
    write_text(RESULT_PATH, json.dumps(result, ensure_ascii=True, sort_keys=True))


try:
    main()
    status = "OK"
except Exception as exc:
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    status = "FAIL"

write_text(STATUS_PATH, status)
