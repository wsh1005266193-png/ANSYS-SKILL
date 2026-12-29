"""CAE-AUTO phase3 fatigue API probe readback after Workbench update (IronPython 2.7)."""
import json
import math
import os
import traceback

RD = os.path.normpath(r"G:\ansys_work\cae_auto\phase3_fatigue_probe\fatigue_probe01")
OUT_PATH = os.path.join(RD, "results_after_update.json")

OUT = {"analysis_count": 0, "results": [], "children": [], "materials": [], "fatigue_tools": []}


def clean(value):
    try:
        return unicode(value).replace(u"\x00", u"").strip()
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def safe(obj, name, default="<missing>"):
    try:
        return clean(getattr(obj, name))
    except Exception as exc:
        return "ERR " + repr(exc)


def kind_of(obj):
    try:
        return obj.GetType().Name
    except Exception:
        return "Object"


def row_of(obj):
    row = {"kind": kind_of(obj), "name": safe(obj, "Name"), "state": safe(obj, "ObjectState")}
    for attr in ("Maximum", "Minimum", "Total", "XAxis", "YAxis", "ZAxis", "DesignLife", "Method",
                 "AverageAcrossBodies", "ScopingMethod"):
        val = getattr(obj, attr, None)
        if val is not None:
            row[attr.lower()] = clean(val)
    return row


def dump_table(table):
    out = {"rows": int(table.RowsCount), "variables": []}
    for j in range(int(table.Variables.Count)):
        v = table.Variables.Item[j]
        item = {"name": clean(v.Name), "unit": clean(v.Unit), "values": []}
        for r in range(int(table.RowsCount)):
            try:
                item["values"].append(clean(v.GetAsDouble(r)))
            except Exception as exc:
                item["values"].append("ERR " + repr(exc))
        out["variables"].append(item)
    return out


def walk_fatigue_tool(tool, out):
    tool_row = {"kind": kind_of(tool), "name": safe(tool, "Name"), "state": safe(tool, "ObjectState"),
                "properties": {}}
    for attr in ("AnalysisType", "LoadingType", "LoadingRatio", "StressComponent", "MeanStressTheory",
                 "ScaleFactor", "FatigueStrengthFactor", "InfiniteLife", "ResultsInput",
                 "MethodSelection", "FrequencySelection", "ExposureDuration", "Frequency",
                 "HistoryDataLocation", "BinSize", "OneCycleIsEqualTo", "UseQuickRainflowCounting",
                 "Suppressed"):
        tool_row["properties"][attr] = safe(tool, attr)
    for child in tool.Children:
        kind = kind_of(child)
        if kind in ("Comment", "Image"):
            continue
        tool_row.setdefault("children", []).append(row_of(child))
    out["fatigue_tools"].append(tool_row)


def main(out):
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    out["analysis_count"] = len(analyses)
    if not analyses:
        raise RuntimeError("no analysis found after Workbench update")
    analysis = analyses[0]
    solution = analysis.Solution
    out["analysis_name"] = safe(analysis, "Name")
    out["analysis_state"] = safe(analysis, "ObjectState")
    out["analysis_state_attr"] = safe(analysis, "State")
    out["solution_status"] = safe(solution, "Status")
    out["solution_state"] = safe(solution, "ObjectState")
    for child in analysis.Children:
        kind = kind_of(child)
        if kind in ("Comment", "Image"):
            continue
        out["children"].append(row_of(child))
    for child in solution.Children:
        kind = kind_of(child)
        if kind in ("Comment", "Image"):
            continue
        row = row_of(child)
        out["results"].append(row)
        if kind == "FatigueTool":
            walk_fatigue_tool(child, out)
            for fchild in child.Children:
                fkind = kind_of(fchild)
                if fkind in ("Comment", "Image", "FatigueTool"):
                    continue
                out["results"].append(row_of(fchild))

    for mat in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
        mrow = {"name": clean(mat.Name), "properties": []}
        try:
            eda = mat.GetEngineeringDataMaterial()
            mp = eda.MaterialProperties
            for i in range(int(mp.Count)):
                prop = mp.Item[i]
                pname = clean(prop.Name)
                if pname in ("S-N Curve", "Density", "Elasticity", "Tensile Yield Strength",
                             "Tensile Ultimate Strength"):
                    pinfo = {"name": pname, "type_name": safe(prop, "TypeName"),
                             "suppressed": safe(prop, "Suppressed"), "tables": []}
                    try:
                        coll = prop.MaterialPropertyDatas
                        for t in range(int(coll.Count)):
                            pinfo["tables"].append(dump_table(coll.Item[t]))
                    except Exception as exc:
                        pinfo["tables_error"] = repr(exc)
                    mrow["properties"].append(pinfo)
        except Exception as exc:
            mrow["error"] = repr(exc) + "\n" + traceback.format_exc()
        out["materials"].append(mrow)

    solved_state = out.get("analysis_state") in ("Solved", "UpToDate")
    fatigue_kinds = [r.get("kind") for r in out["results"]]
    found_tool = "FatigueTool" in fatigue_kinds
    out["checks"] = {
        "analysis_solved": solved_state,
        "fatigue_tool_present": found_tool,
        "life_present": "FatigueLife" in fatigue_kinds,
        "damage_present": "FatigueDamage" in fatigue_kinds,
        "safety_factor_present": "FatigueSafetyFactor" in fatigue_kinds,
    }
    out["readback_status"] = "OK" if all(out["checks"].values()) else "FAIL"
    if out["readback_status"] != "OK":
        out["error"] = "readback checks failed: %r" % (out["checks"],)


try:
    main(OUT)
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc) + "\n" + traceback.format_exc()
    try:
        fh = open(os.path.join(RD, "mechanical_readback_error.txt"), "wb")
        try:
            fh.write((OUT["error"]).encode("utf-8"))
        finally:
            fh.close()
    except Exception:
        pass

if OUT.get("error") or OUT.get("analysis_error") or OUT.get("materials_error"):
    OUT["readback_status"] = "FAIL"

fh = open(OUT_PATH, "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True).encode("utf-8"))
finally:
    fh.close()
