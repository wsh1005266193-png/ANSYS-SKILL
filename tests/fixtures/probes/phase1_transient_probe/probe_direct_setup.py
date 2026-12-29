"""Probe v252 Transient Structural direct-integration settings API (setup only)."""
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
    OUT["analyses_initial"] = json.dumps([[clean(a.Name), clean(getattr(a, "AnalysisType", ""))] for a in analyses])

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

    fixed = trans.AddFixedSupport()
    fixed.Location = make_selection([368])
    OUT["fixed_state"] = state_of(fixed)

    ts = trans.AnalysisSettings
    for prop in ("SolutionMethod", "Expansion", "ConstantDampingRatio", "EqvDampingRatioFromModal", "MassCoefficient", "StiffnessCoefficient", "TimeIntegration", "NumericalDamping", "TransientApplication", "AutomaticTimeStepping", "StoreResultsAt"):
        attempt("before_" + prop, lambda p=prop: clean(getattr(ts, p)))

    # Attempt to switch solution method to direct (Full) integration.
    try:
        ts.SolutionMethod = HarmonicMethod.Full
        OUT["set_solution_method_full"] = "OK"
    except Exception as exc:
        OUT["set_solution_method_full"] = "ERR " + repr(exc)
    attempt("after_SolutionMethod", lambda: clean(ts.SolutionMethod))
    attempt("after_Expansion", lambda: clean(getattr(ts, "Expansion", "NO_ATTR")))
    try:
        OUT["enum_values"] = " | ".join([clean(x) for x in list(HarmonicMethod)])
    except Exception as exc:
        OUT["enum_values"] = "ERR " + repr(exc)

    for prop, val in (("StepEndTime", Quantity(0.1, "s")), ("TimeStep", Quantity(0.01, "s")), ("InitialTimeStep", Quantity(0.01, "s")), ("MaximumTimeStep", Quantity(0.01, "s")), ("MinimumTimeStep", Quantity(0.01, "s"))):
        try:
            setattr(ts, prop, val)
            OUT["set_" + prop] = "OK"
        except Exception as exc:
            OUT["set_" + prop] = "ERR " + repr(exc)
    for prop in ("StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep"):
        attempt("after_" + prop, lambda p=prop: clean(getattr(ts, p)))
    try:
        ts.ConstantDampingRatio = 0.02
        OUT["set_ConstantDampingRatio"] = "OK"
    except Exception as exc:
        OUT["set_ConstantDampingRatio"] = "ERR " + repr(exc)
    attempt("after_ConstantDampingRatio", lambda: clean(ts.ConstantDampingRatio))
    OUT["trans_settings_visible_after"] = visible(ts)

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
