"""Probe v252 Transient Structural modal damping + settings API with valid faces (setup only)."""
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
    try:
        names = obj.GetVisiblePropertyNames()
    except Exception as exc:
        return "ERR GetVisiblePropertyNames " + repr(exc)
    for name in names:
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
    added = model.AddModalAnalysis()
    modal = added

    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    for idx in range(len(bodies)):
        bodies[idx].Suppressed = (idx != 1)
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
    fixed_modal.Location = make_selection([368])
    fixed_trans = trans.AddFixedSupport()
    fixed_trans.Location = make_selection([368])
    OUT["fixed_states"] = state_of(fixed_modal) + "/" + state_of(fixed_trans)

    condition = None
    for child in trans.Children:
        if kind_of(child) == "InitialConditions":
            for sub in child.Children:
                if kind_of(sub) == "InitialCondition":
                    condition = sub
    OUT["condition_found"] = str(condition is not None)
    if condition is not None:
        OUT["condition_name_before"] = clean(condition.Name)
        try:
            condition.ModalEnvironmentTransientMSUPIC = modal
            OUT["set_link"] = "OK"
        except Exception as exc:
            OUT["set_link"] = "ERR " + repr(exc)
        OUT["condition_name_after"] = clean(condition.Name)
        for prop in ("ModalEnvironmentTransientMSUPIC", "InitialEnvironment", "PreStressEnvironmentTransientIC"):
            def read_linked(p=prop):
                obj = getattr(condition, p)
                if obj is None:
                    return "None"
                return clean(obj.Name) + "|" + clean(getattr(obj, "AnalysisType", "")) + "|" + state_of(obj)
            attempt("cond_after_" + prop, read_linked)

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
    for prop in ("StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep", "SolutionMethod", "AutomaticTimeStepping", "TransientApplication"):
        attempt("trans_after_" + prop, lambda p=prop: clean(getattr(ts, p)))
    OUT["trans_settings_visible_after"] = visible(ts)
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
