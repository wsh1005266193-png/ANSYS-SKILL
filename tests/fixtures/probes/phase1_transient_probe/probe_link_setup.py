"""Probe v252 Transient Structural link + modal damping API (setup only)."""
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
        OUT[label] = "None" if value is None else clean(value)
    except Exception as exc:
        OUT[label] = "ERR " + repr(exc)


def visible(obj):
    result = []
    for name in obj.GetVisiblePropertyNames():
        try:
            result.append(clean(name) + "=" + clean(obj.GetPropertyValue(name)))
        except Exception as exc:
            result.append(clean(name) + "=<ERR " + repr(exc) + ">")
    return " | ".join(result)


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
    selection.Ids = [int(item) for item in ids]
    return selection


def main():
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    trans = [a for a in analyses if clean(getattr(a, "AnalysisType", "")) == "Transient"][0]

    # Inspect children tree of transient analysis two levels deep.
    tree = []
    for child in trans.Children:
        tree.append([kind_of(child), clean(child.Name)])
        try:
            for sub in child.Children:
                tree.append(["  " + kind_of(sub), clean(sub.Name)])
        except Exception:
            tree.append(["  <no children>", ""])
    OUT["transient_child_tree"] = json.dumps(tree)

    modals = [a for a in analyses if clean(getattr(a, "AnalysisType", "")) == "Modal"]
    if not modals:
        added = model.AddModalAnalysis()
        OUT["added_modal"] = clean(added.Name)
        modals = [a for a in model.GetChildren(DataModelObjectCategory.Analysis, True)
                  if clean(getattr(a, "AnalysisType", "")) == "Modal"]
    modal = modals[0]
    OUT["modal_name"] = clean(modal.Name)

    # Geometry: suppress all bodies except index 1 (the benchmark beam); material override.
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["body_count"] = str(len(bodies))
    for idx in range(len(bodies)):
        bodies[idx].Suppressed = (idx != 1)
    OUT["body_suppressed"] = " | ".join(["%d:%s" % (i, clean(bodies[i].Suppressed)) for i in range(len(bodies))])
    material = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))[0]
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    for idx in range(int(mp.Count)):
        prop = mp.Item[idx]
        pname = clean(prop.Name)
        if pname == "Density":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, 2700.0)
        elif pname == "Elasticity":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, 7.0e10)
            prop.MaterialPropertyDatas.Item[0].Variables.Item[1].SetDoubleData(0, 0.33)
    model.Materials.RefreshMaterials()

    fixed_modal = modal.AddFixedSupport()
    fixed_modal.Location = make_selection([26])
    fixed_trans = trans.AddFixedSupport()
    fixed_trans.Location = make_selection([26])
    OUT["fixed_states"] = state_of(fixed_modal) + "/" + state_of(fixed_trans)

    # Traverse to the InitialCondition leaf under the InitialConditions group.
    condition = None
    group = None
    for child in trans.Children:
        if kind_of(child) == "InitialConditions":
            group = child
            for sub in child.Children:
                tree_line = kind_of(sub) + ":" + clean(sub.Name)
                attempt("group_child_" + clean(sub.Name), lambda s=sub: visible(s))
                if kind_of(sub) == "InitialCondition":
                    condition = sub
    if condition is None:
        # Try addressing the group itself as the condition holder.
        for child in trans.Children:
            if kind_of(child) == "InitialCondition":
                condition = child
    OUT["condition_found"] = str(condition is not None)
    if condition is not None:
        OUT["condition_type"] = clean(condition.GetType().FullName)
        OUT["condition_visible_before"] = visible(condition)
        for prop in (
            "InitialEnvironment",
            "ModalEnvironmentTransientMSUPIC",
            "PreStressEnvironmentTransientIC",
            "PreStressEnvironmentTransientMSUPModal",
            "ModalICEnvironment",
            "ModalEnvironmentPSDIC",
            "ModalEnvironmentRSIC",
        ):
            attempt("cond_before_" + prop, lambda p=prop: clean(getattr(condition, p)))
        try:
            condition.ModalEnvironmentTransientMSUPIC = modal
            OUT["set_link"] = "OK"
        except Exception as exc:
            OUT["set_link"] = "ERR " + repr(exc)
        for prop in (
            "InitialEnvironment",
            "ModalEnvironmentTransientMSUPIC",
            "PreStressEnvironmentTransientIC",
            "PreStressEnvironmentTransientMSUPModal",
        ):
            attempt("cond_after_" + prop, lambda p=prop: clean(getattr(condition, p)))
        OUT["condition_visible_after"] = visible(condition)
    if group is not None:
        OUT["group_visible_after"] = visible(group)

    # Modal damping settings.
    ms = modal.AnalysisSettings
    OUT["modal_settings_type"] = clean(ms.GetType().FullName)
    for prop in ("MaximumModesToFind", "DampingDefineBy", "ConstantDamping", "ConstantDampingRatio", "DampingRatio", "StructuralDampingCoefficient"):
        attempt("modal_before_" + prop, lambda p=prop: clean(getattr(ms, p)))
    OUT["modal_settings_visible"] = visible(ms)
    try:
        ms.MaximumModesToFind = 6
        OUT["set_modal_modes"] = "OK"
    except Exception as exc:
        OUT["set_modal_modes"] = "ERR " + repr(exc)
    # Attempt 1: ConstantDamping = Manual then ConstantDampingRatio.
    try:
        ms.ConstantDamping = ConstantDampingType.Manual
        ms.ConstantDampingRatio = 0.02
        OUT["set_modal_damping_manual"] = "OK"
    except Exception as exc:
        OUT["set_modal_damping_manual"] = "ERR " + repr(exc)
    try:
        ms.DampingDefineBy = DampingDefineBy.DampingRatio
        ms.DampingRatio = 0.02
        OUT["set_modal_damping_ratio"] = "OK"
    except Exception as exc:
        OUT["set_modal_damping_ratio"] = "ERR " + repr(exc)
    for prop in ("DampingDefineBy", "ConstantDamping", "ConstantDampingRatio", "DampingRatio"):
        attempt("modal_after_" + prop, lambda p=prop: clean(getattr(ms, p)))
    OUT["modal_settings_visible_after"] = visible(ms)

    # Transient settings.
    ts = trans.AnalysisSettings
    OUT["trans_settings_visible_before"] = visible(ts)
    try:
        ts.StepEndTime = Quantity(0.1, "s")
        ts.TimeStep = Quantity(0.01, "s")
        ts.InitialTimeStep = Quantity(0.01, "s")
        ts.MaximumTimeStep = Quantity(0.01, "s")
        ts.MinimumTimeStep = Quantity(0.01, "s")
        OUT["set_time_settings"] = "OK"
    except Exception as exc:
        OUT["set_time_settings"] = "ERR " + repr(exc)
    for prop in ("StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep", "SolutionMethod", "NumberOfModesToUse", "ModeSelectionMethod", "StoreResultsAt"):
        attempt("trans_after_" + prop, lambda p=prop: clean(getattr(ts, p)))
    OUT["trans_settings_visible_after"] = visible(ts)

    # Force + pressure time history, verify after readding.
    force = trans.AddForce()
    force.Location = make_selection([27])
    force.DefineBy = LoadDefineBy.Components
    times = [Quantity(0.0, "s"), Quantity(0.05, "s"), Quantity(0.1, "s")]
    vals = [Quantity(0.0, "N"), Quantity(100.0, "N"), Quantity(100.0, "N")]
    for idx, fname in enumerate(("XComponent", "YComponent", "ZComponent")):
        field = getattr(force, fname)
        field.Inputs[0].DefinitionType = VariableDefinitionType.Discrete
        field.Inputs[0].DiscreteValues = times
        field.Output.DefinitionType = VariableDefinitionType.Discrete
        field.Output.DiscreteValues = vals if idx == 0 else [Quantity(0.0, "N")] * 3
    OUT["force_visible_after"] = visible(force)
    pressure = trans.AddPressure()
    pressure.Location = make_selection([27])
    pf = pressure.Magnitude
    pf.Inputs[0].DefinitionType = VariableDefinitionType.Discrete
    pf.Inputs[0].DiscreteValues = times
    pf.Output.DefinitionType = VariableDefinitionType.Discrete
    pf.Output.DiscreteValues = [Quantity(0.0, "Pa"), Quantity(1000.0, "Pa"), Quantity(1000.0, "Pa")]
    OUT["pressure_visible_after"] = visible(pressure)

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
