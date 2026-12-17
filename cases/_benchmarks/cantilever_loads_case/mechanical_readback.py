"""Read the model back after it was handed to Workbench and saved. Sent in through Model.SendCommand.
ASCII only. @ROUND_DIR@ is substituted by the Workbench journal before sending.
Writes results_after_update.json: every object under the analysis, and max/min of every result.
If this shows the same values as the solve did, the settings and results really live in the project.
"""
import os

RD = os.path.normpath(r"@ROUND_DIR@")
model = ExtAPI.DataModel.Project.Model
OUT = {}


def clean(text):
    """Names come back as .NET strings that str() chokes on; keep unicode and drop NUL characters."""
    return unicode(text).replace(u"\x00", u"").strip()


def kind_of(obj):
    """The .NET type name. It is English whatever the interface language; the display name is not."""
    try:
        return obj.GetType().Name
    except Exception:
        return "Object"


def unique_key(prefix, kind, used):
    key = prefix + kind
    n = 2
    while key in used:
        key = "%s%s_%d" % (prefix, kind, n)
        n += 1
    used.add(key)
    return key


try:
    anas = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = str(len(anas))
    an = anas[0]
    OUT["body_count"] = str(len(list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))))
    used = set()
    for ch in an.Children:
        key = unique_key("child_", kind_of(ch), used)
        OUT[key] = clean(ch.Name)
    for ch in an.Solution.Children:
        kind = kind_of(ch)
        OUT[unique_key("result_", kind, used)] = clean(ch.Name)
        try:
            OUT[unique_key("value_", kind, used)] = "max=" + clean(ch.Maximum) + " min=" + clean(ch.Minimum)
        except Exception:
            OUT[unique_key("value_", kind, used)] = "no max/min"
        if kind == "ForceReaction":
            try:
                OUT["reaction_x"] = clean(ch.XAxis)
                OUT["reaction_y"] = clean(ch.YAxis)
                OUT["reaction_z"] = clean(ch.ZAxis)
            except Exception as exc:
                OUT["reaction_error"] = repr(exc)[:120]
except Exception as exc:
    OUT["error"] = repr(exc)


def esc(s):
    return unicode(s).replace(u"\x00", u"").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


keys = sorted(OUT.keys())
parts = []
for k in keys:
    parts.append('"' + esc(k) + '": "' + esc(OUT[k]) + '"')
fh = open(os.path.join(RD, "results_after_update.json"), "w")
fh.write(("{" + ", ".join(parts) + "}").encode("utf-8"))
fh.close()
