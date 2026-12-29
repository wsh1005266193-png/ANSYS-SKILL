"""Probe 2 readback (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"C:\\tmp")
OUT = {}


def clean(value):
    try:
        return unicode(value).replace(u"\x00", u"").strip()
    except Exception:
        return repr(value)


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


try:
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analyses"] = " || ".join([kind_of(a) + "|" + clean(getattr(a, "Name", "")) + "|" + clean(getattr(a, "AnalysisType", "")) + "|" + state_of(a) + "|sol=" + state_of(a.Solution) for a in analyses])
    topo = None
    for a in analyses:
        if "topology" in clean(getattr(a, "AnalysisType", "")).lower():
            topo = a
    if topo is None:
        raise RuntimeError("no topology analysis after reopen")
    density = None
    rows = []
    for c in topo.Solution.Children:
        rows.append(kind_of(c) + "|" + clean(getattr(c, "Name", "")) + "|" + state_of(c))
        if kind_of(c) == "TopologyDensity" and "Tracker" not in clean(getattr(c, "Name", "")):
            density = c
    OUT["topo_solution_children"] = " || ".join(rows)
    if density is None:
        raise RuntimeError("no topology density result after reopen")
    props = ["OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass", "PercentVolumeOfOriginal", "PercentMassOfOriginal", "IterationNumber", "Minimum", "Maximum", "ObjectState"]
    rec = {}
    for prop in props:
        try:
            rec[prop] = clean(getattr(density, prop))
        except Exception as exc:
            rec[prop] = "ERR " + repr(exc)
    OUT["density_result"] = json.dumps(rec, sort_keys=True)
    topo_children = []
    for c in topo.Children:
        topo_children.append(kind_of(c) + "|" + clean(getattr(c, "Name", "")) + "|" + state_of(c))
    OUT["topo_children"] = " || ".join(topo_children)
    if state_of(topo) != "Solved" or state_of(topo.Solution) != "Solved":
        OUT["error"] = "topology not solved: %s/%s" % (state_of(topo), state_of(topo.Solution))
    OUT["mesh"] = clean(model.Mesh.ElementSize) + "|" + clean(model.Mesh.UseAdaptiveSizing)
    OUT["readback_status"] = "OK" if "error" not in OUT else "FAIL"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)
write_json("results_after_update.json", OUT)
