"""Generic post-save readback for a single Mechanical static analysis."""

from __future__ import annotations

_SCRIPT = r'''"""Read back a saved static Mechanical model (IronPython 2.7)."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "results_after_update.json")


def clean(value):
    try:
        return unicode(value).replace(u"\x00", u"").strip()
    except Exception:
        return str(value)


def kind_of(obj):
    try:
        return obj.GetType().Name
    except Exception:
        return "Object"


def main(out):
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    out["analysis_count"] = len(analyses)
    out["results"] = []
    out["children"] = []
    if not analyses:
        raise RuntimeError("no analysis found after Workbench update")
    analysis = analyses[0]
    solution = analysis.Solution
    out["solution_status"] = clean(getattr(solution, "Status", "Unknown"))
    out["analysis_state"] = clean(getattr(analysis, "ObjectState", "Unknown"))
    for child in analysis.Children:
        out["children"].append({"kind": kind_of(child), "name": clean(child.Name),
                                "state": clean(getattr(child, "ObjectState", "Unknown"))})
    for child in solution.Children:
        row = {"kind": kind_of(child), "name": clean(child.Name),
               "state": clean(getattr(child, "ObjectState", "Unknown"))}
        try:
            row["maximum"] = clean(child.Maximum)
            row["minimum"] = clean(child.Minimum)
        except Exception:
            pass
        if row["kind"] == "ForceReaction":
            for attr in ("Total", "XAxis", "YAxis", "ZAxis"):
                try:
                    row[attr] = clean(getattr(child, attr))
                except Exception:
                    pass
        out["results"].append(row)


OUT = {"analysis_count": 0, "results": [], "children": []}


try:
    main(OUT)
    OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)
    try:
        fh = open(os.path.join(RD, "mechanical_readback_error.txt"), "wb")
        try:
            fh.write((repr(exc) + "\n" + traceback.format_exc()).encode("utf-8"))
        finally:
            fh.close()
    except Exception:
        pass

if OUT.get("error") or OUT.get("analysis_error"):
    OUT["readback_status"] = "FAIL"

fh = open(OUT_PATH, "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True).encode("utf-8"))
finally:
    fh.close()
'''


def render_mechanical_static_readback() -> str:
    return _SCRIPT
