"""CAE-AUTO static -> fatigue readback after Workbench update (IronPython 2.7)."""
import json
import os
import re
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "results_after_update.json")

EXPECTED_LOADING_TYPE_READBACK = "FullyReversed"
EXPECTED_STRESS_COMPONENT_READBACK = "FatigueToolSignedVonMises"
EXPECTED_SCALE_FACTOR = 1.0
EXPECTED_LOADING_RATIO = None
EXPECTED_INFINITE_LIFE = 1000000000.0
EXPECTED_SN_PAIRS = [[1000.0, 400000000.0], [10000.0, 200000000.0], [100000.0, 100000000.0], [1000000.0, 50000000.0]]
EXPECTED_SN_ROW_COUNT = 4
STRESS_UNIT_TO_PA = {"gpa": 1000000000.0, "kpa": 1000.0, "mpa": 1000000.0, "n m^-2": 1.0, "n mm^-2": 1000000.0, "n*m^-2": 1.0, "n/m^2": 1.0, "n/mm^2": 1000000.0, "pa": 1.0}

OUT = {
    "analysis_count": 0,
    "results": [],
    "children": [],
    "materials": [],
    "fatigue_tool": None,
    "sn_curve_readback": None,
    "checks": {},
}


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


def kind_of(obj):
    try:
        return obj.GetType().Name
    except Exception:
        return "Object"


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


def approx(a, b):
    return abs(a - b) <= max(1e-9, 1e-9 * max(abs(a), abs(b)))


def dump_table(table):
    out = {"rows": int(table.RowsCount), "variables": []}
    for j in range(int(table.Variables.Count)):
        v = table.Variables.Item[j]
        item = {"name": to_text(v.Name), "unit": to_text(v.Unit), "values": []}
        for r in range(int(table.RowsCount)):
            try:
                item["values"].append(to_text(v.GetAsDouble(r)))
            except Exception as exc:
                item["values"].append("ERR " + repr(exc))
        out["variables"].append(item)
    return out


def row_of(obj):
    row = {"kind": kind_of(obj), "name": safe_text(obj, "Name"),
           "state": safe_text(obj, "ObjectState"), "status_attr": safe_text(obj, "State")}
    for attr in ("Maximum", "Minimum", "Total", "XAxis", "YAxis", "ZAxis", "DesignLife",
                 "AverageAcrossBodies", "Method"):
        try:
            row[attr.lower()] = to_text(getattr(obj, attr))
        except Exception:
            pass
    return row


def collect_solution_rows(solution, out):
    for child in solution.Children:
        kind = kind_of(child)
        if kind in ("Comment", "Image"):
            continue
        out["results"].append(row_of(child))
        if kind == "FatigueTool":
            properties = {}
            for attr in ("Name", "AnalysisType", "LoadingType", "LoadingRatio", "StressComponent",
                         "MeanStressTheory", "ScaleFactor", "FatigueStrengthFactor", "InfiniteLife",
                         "ResultsInput", "MethodSelection", "FrequencySelection", "ExposureDuration",
                         "Frequency", "HistoryDataLocation", "BinSize", "OneCycleIsEqualTo",
                         "UseQuickRainflowCounting", "ObjectState", "State"):
                properties[attr] = safe_text(child, attr)
            out["fatigue_tool"] = {"kind": kind, "name": safe_text(child, "Name"),
                                    "state": safe_text(child, "ObjectState"),
                                    "properties": properties}
            for fchild in child.Children:
                fkind = kind_of(fchild)
                if fkind in ("Comment", "Image"):
                    continue
                out["results"].append(row_of(fchild))


def read_sn_curve(model, out):
    for material in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
        mrow = {"name": to_text(material.Name), "properties": []}
        eda = material.GetEngineeringDataMaterial()
        mp = eda.MaterialProperties
        for i in range(int(mp.Count)):
            prop = mp.Item[i]
            pname = to_text(prop.Name)
            if pname in ("S-N Curve", "Density", "Elasticity", "Tensile Yield Strength",
                         "Tensile Ultimate Strength"):
                pinfo = {"name": pname, "type_name": safe_text(prop, "TypeName"),
                         "suppressed": safe_text(prop, "Suppressed"), "tables": []}
                try:
                    coll = prop.MaterialPropertyDatas
                    for t in range(int(coll.Count)):
                        pinfo["tables"].append(dump_table(coll.Item[t]))
                except Exception as exc:
                    pinfo["tables_error"] = repr(exc)
                mrow["properties"].append(pinfo)
        out["materials"].append(mrow)
        if out["sn_curve_readback"] is None:
            for prop in mrow["properties"]:
                if prop["name"] != "S-N Curve" or not prop.get("tables"):
                    continue
                table = prop["tables"][0]
                stress_entry = None
                cycles_entry = None
                for var in table["variables"]:
                    lname = var["name"].strip().lower()
                    if stress_entry is None and ("alternating stress" in lname or "stress amplitude" in lname or lname == "stress"):
                        stress_entry = var
                    elif cycles_entry is None and lname in ("cycles", "cycle", "life"):
                        cycles_entry = var
                if stress_entry is None or cycles_entry is None:
                    out["sn_curve_readback"] = {
                        "error": "S-N Curve variables not recognized",
                        "raw": table,
                    }
                    continue
                factor = STRESS_UNIT_TO_PA.get(stress_entry["unit"].strip().lower())
                if factor is None:
                    out["sn_curve_readback"] = {
                        "error": "unsupported stress unit %r" % (stress_entry["unit"],),
                        "raw": table,
                    }
                    continue
                points = []
                rows = min(len(stress_entry["values"]), len(cycles_entry["values"]))
                for r in range(rows):
                    sv = stress_entry["values"][r]
                    cv = cycles_entry["values"][r]
                    try:
                        points.append({
                            "stress_amplitude_Pa": float(sv) * factor,
                            "cycles": float(cv),
                        })
                    except Exception:
                        points.append({"raw_stress": sv, "raw_cycles": cv})
                out["sn_curve_readback"] = {
                    "row_count": table["rows"],
                    "stress_unit": stress_entry["unit"],
                    "cycles_unit": cycles_entry["unit"],
                    "stress_unit_to_pa": factor,
                    "points": points,
                    "raw": table,
                }


def main(out):
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    out["analysis_count"] = len(analyses)
    if not analyses:
        raise RuntimeError("no analysis found after Workbench update")
    analysis = analyses[0]
    solution = analysis.Solution
    out["analysis_name"] = safe_text(analysis, "Name")
    out["analysis_state"] = safe_text(analysis, "ObjectState")
    out["analysis_state_attr"] = safe_text(analysis, "State")
    out["solution_status"] = safe_text(solution, "Status")
    out["solution_state"] = safe_text(solution, "ObjectState")
    for child in analysis.Children:
        kind = kind_of(child)
        if kind in ("Comment", "Image", "Solution"):
            continue
        out["children"].append(row_of(child))
    collect_solution_rows(solution, out)
    read_sn_curve(model, out)

    checks = {}
    checks["analysis_state_solved"] = out.get("analysis_state") == "Solved"
    checks["solution_state_solved"] = out.get("solution_state") == "Solved"
    rows_by_kind = {}
    for row in out["results"]:
        rows_by_kind.setdefault(row["kind"], []).append(row)
    tool = out.get("fatigue_tool")
    checks["fatigue_tool_present"] = tool is not None
    checks["total_deformation_solved"] = any(
        r.get("state") == "Solved" for r in rows_by_kind.get("TotalDeformation", [])
    )
    checks["equivalent_stress_solved"] = any(
        r.get("state") == "Solved" for r in rows_by_kind.get("EquivalentStress", [])
    )
    for kind, key in (("FatigueLife", "life"), ("FatigueDamage", "damage"),
                      ("FatigueSafetyFactor", "safety_factor")):
        row = (rows_by_kind.get(kind) or [None])[0]
        checks[key + "_present"] = row is not None
        checks[key + "_solved"] = bool(row is not None and row.get("state") == "Solved")
        if row is not None:
            try:
                mx = parse_number(row.get("maximum"))
                mn = parse_number(row.get("minimum"))
                checks[key + "_numeric_finite"] = is_finite_number(mx) and is_finite_number(mn)
                if key == "life":
                    checks[key + "_positive"] = mx > 0 and mn > 0
                elif key == "damage":
                    checks[key + "_nonnegative"] = mx >= 0 and mn >= 0
                else:
                    checks[key + "_positive"] = mx > 0 and mn > 0
            except Exception:
                checks[key + "_numeric_finite"] = False
    if tool is not None:
        props = tool["properties"]
        checks["fatigue_analysis_type"] = props.get("AnalysisType") == "StressLife"
        checks["fatigue_loading_type"] = props.get("LoadingType") == EXPECTED_LOADING_TYPE_READBACK
        checks["fatigue_stress_component"] = props.get("StressComponent") == EXPECTED_STRESS_COMPONENT_READBACK
        checks["fatigue_results_input"] = props.get("ResultsInput") == "Stress"
        try:
            checks["fatigue_scale_factor"] = approx(parse_number(props.get("ScaleFactor")), EXPECTED_SCALE_FACTOR)
        except Exception:
            checks["fatigue_scale_factor"] = False
        if EXPECTED_LOADING_RATIO is not None:
            try:
                checks["fatigue_loading_ratio"] = approx(
                    parse_number(props.get("LoadingRatio")), EXPECTED_LOADING_RATIO
                )
            except Exception:
                checks["fatigue_loading_ratio"] = False
        if EXPECTED_INFINITE_LIFE is not None:
            try:
                checks["fatigue_infinite_life"] = approx(
                    parse_number(props.get("InfiniteLife")), EXPECTED_INFINITE_LIFE
                )
            except Exception:
                checks["fatigue_infinite_life"] = False
    sn = out.get("sn_curve_readback")
    checks["sn_curve_present"] = bool(sn and not sn.get("error"))
    if sn and not sn.get("error"):
        checks["sn_curve_row_count"] = sn.get("row_count") == EXPECTED_SN_ROW_COUNT
        expected = EXPECTED_SN_PAIRS
        actual = []
        for point in sn.get("points", []):
            if "cycles" not in point or "stress_amplitude_Pa" not in point:
                actual.append((float("nan"), float("nan")))
            else:
                actual.append((point["cycles"], point["stress_amplitude_Pa"]))
        actual_sorted = sorted(actual)
        match = len(actual_sorted) == len(expected)
        if match:
            for index in range(len(expected)):
                exp_cycles, exp_stress = expected[index]
                got_cycles, got_stress = actual_sorted[index]
                if not (approx(got_cycles, exp_cycles) and approx(got_stress, exp_stress)):
                    match = False
                    break
        checks["sn_curve_values_match"] = match
    out["checks"] = checks
    out["readback_status"] = "OK" if all(checks.values()) else "FAIL"
    if out["readback_status"] != "OK":
        failed = sorted([key for key, value in checks.items() if not value])
        out["error"] = "readback checks failed: " + ", ".join(failed)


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
