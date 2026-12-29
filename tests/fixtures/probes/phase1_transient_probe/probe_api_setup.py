"""Probe v252 Transient Structural Mechanical API (IronPython 2.7), setup only."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT = {}


def clean(value):
    try:
        return unicode(value).replace(u"\x00", u"").strip()
    except Exception:
        try:
            return str(value).strip()
        except Exception:
            return "<unprintable>"


def kind_of(obj):
    try:
        return clean(obj.GetType().Name)
    except Exception:
        return "Object"


def state_of(obj):
    try:
        return clean(obj.ObjectState)
    except Exception:
        return "?"


def write_json(name, data):
    fh = open(os.path.join(RD, name), "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def attempt(label, fn):
    try:
        value = fn()
        if value is None:
            OUT[label] = "None"
        else:
            OUT[label] = clean(value)
    except Exception as exc:
        OUT[label] = "ERR " + repr(exc)


def describe_variable(label, variable):
    if variable is None:
        OUT[label] = "None"
        return
    attempt(label + "_name", lambda: variable.Name)
    attempt(label + "_def_type", lambda: variable.DefinitionType)
    attempt(label + "_discrete_count", lambda: variable.DiscreteValueCount)
    attempt(label + "_discrete_values", lambda: " | ".join([clean(v) for v in list(variable.DiscreteValues)]))
    attempt(label + "_minmax", lambda: clean(variable.MinMaxDiscreteValues))
    attempt(label + "_formula", lambda: variable.Formula)


def describe_field(label, field):
    if field is None:
        OUT[label] = "None"
        return
    attempt(label + "_type", lambda: field.GetType().FullName)
    attempt(label + "_field_name", lambda: field.Name)
    attempt(label + "_tostring", lambda: field.ToString())
    try:
        inputs = list(field.Inputs)
    except Exception as exc:
        inputs = []
        OUT[label + "_inputs"] = "ERR " + repr(exc)
    OUT[label + "_input_count"] = str(len(inputs))
    for idx in range(len(inputs)):
        describe_variable("%s_input%d" % (label, idx), inputs[idx])
    try:
        output = field.Output
    except Exception as exc:
        output = None
        OUT[label + "_output"] = "ERR " + repr(exc)
    describe_variable(label + "_output", output)


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
    selection.Ids = [int(item) for item in ids]
    return selection


def main():
    model = ExtAPI.DataModel.Project.Model
    OUT["model_type"] = clean(model.GetType().FullName)
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analyses_before"] = json.dumps(
        [[clean(a.Name), clean(getattr(a, "AnalysisType", "")), kind_of(a)] for a in analyses]
    )
    OUT["has_AddTransientStructuralAnalysis"] = str(hasattr(model, "AddTransientStructuralAnalysis"))
    OUT["has_AddModalAnalysis"] = str(hasattr(model, "AddModalAnalysis"))
    OUT["has_AddStaticStructuralAnalysis"] = str(hasattr(model, "AddStaticStructuralAnalysis"))

    transients = [a for a in analyses if clean(getattr(a, "AnalysisType", "")).lower().find("transient") >= 0]
    OUT["transient_count_before"] = str(len(transients))
    if not transients:
        added = model.AddTransientStructuralAnalysis()
        OUT["added_transient_name"] = clean(added.Name)
        transients = [a for a in model.GetChildren(DataModelObjectCategory.Analysis, True)
                      if clean(getattr(a, "AnalysisType", "")).lower().find("transient") >= 0]
    OUT["transient_count_after"] = str(len(transients))
    if len(transients) != 1:
        raise Exception("expected one transient analysis, got %d" % len(transients))
    trans = transients[0]
    OUT["transient_name"] = clean(trans.Name)
    OUT["transient_analysis_type"] = clean(trans.AnalysisType)
    OUT["transient_state"] = state_of(trans)
    OUT["transient_children_before"] = json.dumps(
        [[kind_of(c), clean(c.Name)] for c in trans.Children]
    )

    modals = [a for a in model.GetChildren(DataModelObjectCategory.Analysis, True)
              if clean(getattr(a, "AnalysisType", "")).lower() == "modal"]
    if not modals:
        added_modal = model.AddModalAnalysis()
        OUT["added_modal_name"] = clean(added_modal.Name)
        modals = [a for a in model.GetChildren(DataModelObjectCategory.Analysis, True)
                  if clean(getattr(a, "AnalysisType", "")).lower() == "modal"]
    OUT["modal_count"] = str(len(modals))
    modal = modals[0]
    OUT["modal_name"] = clean(modal.Name)
    OUT["modal_analysis_type"] = clean(getattr(modal, "AnalysisType", ""))

    # Material override: mirror modal_random.py on the single existing material.
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["body_count"] = str(len(bodies))
    OUT["body_material_names"] = " | ".join([clean(b.Material) for b in bodies])
    for body in bodies:
        body.Suppressed = False
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    OUT["material_count"] = str(len(materials))
    material = materials[0]
    OUT["material_name"] = clean(material.Name)
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    hit = []
    for idx in range(int(mp.Count)):
        prop = mp.Item[idx]
        pname = clean(prop.Name)
        hit.append(pname)
        if pname == "Density":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, 2700.0)
        elif pname == "Elasticity":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, 7.0e10)
            prop.MaterialPropertyDatas.Item[0].Variables.Item[1].SetDoubleData(0, 0.33)
    OUT["material_property_names"] = " | ".join(hit)
    model.Materials.RefreshMaterials()
    as_dict = material.GetAsDictionary()
    OUT["material_after_E"] = clean(as_dict["Isotropic Elasticity"]["Young's Modulus"])
    OUT["material_after_nu"] = clean(as_dict["Isotropic Elasticity"]["Poisson's Ratio"])
    OUT["material_after_rho"] = clean(as_dict["Density"]["Density"])

    # Fixed supports on both analyses.
    fixed_modal = modal.AddFixedSupport()
    fixed_modal.Location = make_selection([26])
    OUT["fixed_modal_state"] = state_of(fixed_modal)
    fixed_trans = trans.AddFixedSupport()
    fixed_trans.Location = make_selection([26])
    OUT["fixed_trans_state"] = state_of(fixed_trans)

    # InitialCondition link facts.
    conditions = [c for c in trans.Children if kind_of(c) == "InitialCondition"]
    OUT["initial_condition_count"] = str(len(conditions))
    if conditions:
        cond = conditions[0]
        OUT["initial_condition_name"] = clean(cond.Name)
        for prop in (
            "InitialEnvironment",
            "ModalEnvironmentTransientMSUPIC",
            "PreStressEnvironmentTransientIC",
            "PreStressEnvironmentTransientMSUPModal",
            "ModalICEnvironment",
            "ModalEnvironmentPSDIC",
        ):
            attempt("cond_before_" + prop, lambda p=prop: clean(getattr(cond, p)))
        try:
            cond.ModalEnvironmentTransientMSUPIC = modal
            OUT["set_ModalEnvironmentTransientMSUPIC"] = "OK"
        except Exception as exc:
            OUT["set_ModalEnvironmentTransientMSUPIC"] = "ERR " + repr(exc)
        for prop in (
            "InitialEnvironment",
            "ModalEnvironmentTransientMSUPIC",
            "PreStressEnvironmentTransientIC",
            "PreStressEnvironmentTransientMSUPModal",
        ):
            attempt("cond_after_" + prop, lambda p=prop: clean(getattr(cond, p)))

    # AnalysisSettings facts on transient.
    settings = trans.AnalysisSettings
    OUT["settings_type"] = clean(settings.GetType().FullName)
    for prop in (
        "StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep",
        "AutomaticTimeStepping", "TimeIntegrationType", "StoreResultsAt", "NumberOfSteps",
        "ConstantDamping", "ConstantDampingRatio", "DampingRatio", "DampingDefineBy",
        "NumericalDamping", "NumericalDampingValue", "IncludeNegativeLoadMultiplier",
        "TransientApplication", "TransientApplicationUserDefined", "LargeDeflection",
        "SolutionMethod", "SkipExpansion", "NumberOfModesToUse", "ModeSelectionMethod",
        "LinearArtificialViscosity", "QuasiStaticSolution",
    ):
        attempt("settings_before_" + prop, lambda p=prop: clean(getattr(settings, p)))
    try:
        settings.StepEndTime = Quantity(0.1, "s")
        settings.TimeStep = Quantity(0.01, "s")
        settings.InitialTimeStep = Quantity(0.01, "s")
        settings.MaximumTimeStep = Quantity(0.01, "s")
        settings.MinimumTimeStep = Quantity(0.01, "s")
        OUT["set_time_settings"] = "OK"
    except Exception as exc:
        OUT["set_time_settings"] = "ERR " + repr(exc)
    for prop in ("StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep", "AutomaticTimeStepping"):
        attempt("settings_after_" + prop, lambda p=prop: clean(getattr(settings, p)))
    modal_settings = modal.AnalysisSettings
    attempt("modal_settings_MaximumModesToFind", lambda: clean(modal_settings.MaximumModesToFind))
    try:
        modal_settings.MaximumModesToFind = 6
        OUT["set_modal_MaximumModesToFind"] = "OK"
    except Exception as exc:
        OUT["set_modal_MaximumModesToFind"] = "ERR " + repr(exc)

    # Force load time-history API.
    force = trans.AddForce()
    force.Location = make_selection([27])
    OUT["force_type"] = clean(force.GetType().FullName)
    attempt("force_define_by_default", lambda: clean(force.DefineBy))
    attempt("force_step_varying", lambda: clean(force.StepVarying))
    attempt("force_applied_by", lambda: clean(force.AppliedBy))
    describe_field("force_magnitude_field", force.Magnitude)
    describe_field("force_x_field", force.XComponent)
    describe_field("force_y_field", force.YComponent)
    describe_field("force_z_field", force.ZComponent)
    attempt("force_visible_props", lambda: " | ".join([clean(p) for p in force.GetVisiblePropertyNames()]))

    # Try setting vector components with time history via Force.Magnitude.
    times = [Quantity(0.0, "s"), Quantity(0.05, "s"), Quantity(0.1, "s")]
    xvals = [Quantity(0.0, "N"), Quantity(100.0, "N"), Quantity(100.0, "N")]
    try:
        force.DefineBy = LoadDefineBy.Components
        OUT["force_define_by_set"] = clean(force.DefineBy)
    except Exception as exc:
        OUT["force_define_by_set"] = "ERR " + repr(exc)
    for fname, vals in (("XComponent", xvals), ("YComponent", [Quantity(0.0, "N")] * 3), ("ZComponent", [Quantity(0.0, "N")] * 3)):
        try:
            field = getattr(force, fname)
            inputs = list(field.Inputs)
            OUT["set_%s_input_count" % fname] = str(len(inputs))
            if inputs:
                inputs[0].DefinitionType = VariableDefinitionType.Discrete
                inputs[0].DiscreteValues = times
            out = field.Output
            out.DefinitionType = VariableDefinitionType.Discrete
            out.DiscreteValues = vals
            OUT["set_%s" % fname] = "OK"
        except Exception as exc:
            OUT["set_%s" % fname] = "ERR " + repr(exc)
    describe_field("force_x_field_after", force.XComponent)
    attempt("force_load_data_after", lambda: clean(force.LoadData) if hasattr(force, "LoadData") else "NO_ATTR")
    attempt("force_visible_props_after", lambda: " | ".join([clean(p) + "=" + clean(force.GetPropertyValue(p)) for p in force.GetVisiblePropertyNames()]))

    # Try direct Magnitude field time history too.
    try:
        magnitude = force.Magnitude
        inputs = list(magnitude.Inputs)
        OUT["force_mag_input_count"] = str(len(inputs))
        if inputs:
            inputs[0].DefinitionType = VariableDefinitionType.Discrete
            inputs[0].DiscreteValues = times
        magnitude.Output.DefinitionType = VariableDefinitionType.Discrete
        magnitude.Output.DiscreteValues = xvals
        OUT["set_force_magnitude_history"] = "OK"
    except Exception as exc:
        OUT["set_force_magnitude_history"] = "ERR " + repr(exc)
    describe_field("force_magnitude_field_after", force.Magnitude)

    # Pressure time-history API.
    pressure = trans.AddPressure()
    pressure.Location = make_selection([27])
    OUT["pressure_type"] = clean(pressure.GetType().FullName)
    attempt("pressure_magnitude_raw", lambda: clean(pressure.Magnitude))
    attempt("pressure_magnitude_class", lambda: pressure.Magnitude.GetType().FullName)
    describe_field("pressure_magnitude_field", pressure.Magnitude)
    attempt("pressure_define_by", lambda: clean(pressure.DefineBy))
    attempt("pressure_visible_props", lambda: " | ".join([clean(p) for p in pressure.GetVisiblePropertyNames()]))
    try:
        field = pressure.Magnitude
        inputs = list(field.Inputs)
        OUT["pressure_input_count"] = str(len(inputs))
        if inputs:
            inputs[0].DefinitionType = VariableDefinitionType.Discrete
            inputs[0].DiscreteValues = times
        field.Output.DefinitionType = VariableDefinitionType.Discrete
        field.Output.DiscreteValues = [Quantity(0.0, "Pa"), Quantity(1000.0, "Pa"), Quantity(1000.0, "Pa")]
        OUT["set_pressure_history"] = "OK"
    except Exception as exc:
        OUT["set_pressure_history"] = "ERR " + repr(exc)
    describe_field("pressure_magnitude_field_after", pressure.Magnitude)

    # Result API names (no solve).
    solution = trans.Solution
    OUT["solution_type"] = clean(solution.GetType().FullName)
    try:
        df = solution.AddTotalDeformation()
        OUT["total_deformation_type"] = clean(df.GetType().FullName)
        for prop in ("Maximum", "Minimum", "MaximumOfMaximumOverTime", "MaximumOccursOn", "CalculateTimeHistory"):
            attempt("df_before_solve_" + prop, lambda p=prop: clean(getattr(df, p)))
        df.CalculateTimeHistory = True
    except Exception as exc:
        OUT["add_total_deformation"] = "ERR " + repr(exc)
    try:
        es = solution.AddEquivalentStress()
        OUT["equivalent_stress_type"] = clean(es.GetType().FullName)
        for prop in ("Maximum", "Minimum", "MaximumOfMaximumOverTime", "MaximumOccursOn", "CalculateTimeHistory"):
            attempt("es_before_solve_" + prop, lambda p=prop: clean(getattr(es, p)))
        es.CalculateTimeHistory = True
    except Exception as exc:
        OUT["add_equivalent_stress"] = "ERR " + repr(exc)

    OUT["analyses_after"] = json.dumps(
        [[clean(a.Name), clean(getattr(a, "AnalysisType", "")), state_of(a)] for a in model.GetChildren(DataModelObjectCategory.Analysis, True)]
    )
    OUT["setup_complete"] = "1"


try:
    main()
    write_json("results_probe.json", OUT)
    status = "OK"
except Exception as exc:
    OUT["error"] = repr(exc)
    OUT["traceback"] = traceback.format_exc()
    write_json("results_probe.json", OUT)
    status = "FAIL"

fh = open(os.path.join(RD, "mech_status.txt"), "wb")
try:
    fh.write(status)
finally:
    fh.close()
