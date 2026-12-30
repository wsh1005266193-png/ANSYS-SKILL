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


def read_json_file(path):
    fh = open(path, "rb")
    try:
        payload = fh.read()
    finally:
        fh.close()
    return json.loads(payload.decode("utf-8"))


def ids_of(selection):
    try:
        return [int(x) for x in list(selection.Ids)]
    except Exception as exc:
        return "ERR " + repr(exc)[:120]


def walk_connections(model):
    beams = []
    contacts = []
    stack = list(model.Connections.Children)
    while stack:
        child = stack.pop(0)
        kind = kind_of(child)
        if kind == "Beam":
            beams.append(child)
        elif "Contact" in kind:
            contacts.append(child)
        else:
            try:
                stack.extend(list(child.Children))
            except Exception:
                pass
    return beams, contacts


def verify_bolts(model, out):
    setup_path = os.path.join(RD, "results.json")
    if not os.path.isfile(setup_path):
        return
    setup = read_json_file(setup_path)
    expected = setup.get("bolts") or []
    if not expected:
        return
    beams, contacts = walk_connections(model)
    out["beam_count"] = len(beams)
    beam_rows = []
    by_name = {}
    for beam in beams:
        row = {
            "name": clean(getattr(beam, "Name", "")),
            "type": kind_of(beam),
            "material": clean(getattr(beam, "Material", "")),
            "radius": clean(getattr(beam, "Radius", "")),
            "suppressed": clean(getattr(beam, "Suppressed", "")),
            "reference_body": clean(getattr(beam, "ReferenceBody", "")),
            "mobile_body": clean(getattr(beam, "MobileBody", "")),
        }
        try:
            row["reference_location_ids"] = ids_of(beam.ReferenceLocation)
        except Exception as exc:
            row["reference_location_ids"] = "ERR " + repr(exc)[:120]
        try:
            row["mobile_location_ids"] = ids_of(beam.MobileLocation)
        except Exception as exc:
            row["mobile_location_ids"] = "ERR " + repr(exc)[:120]
        beam_rows.append(row)
        by_name[row["name"]] = row
    out["beams"] = beam_rows
    if len(beams) != len(expected):
        raise RuntimeError(
            "beam count after update is %d, expected %d" % (len(beams), len(expected))
        )
    pairs = []
    for exp in expected:
        name = clean(exp.get("Name", ""))
        if name not in by_name:
            raise RuntimeError("expected beam %r missing after update" % (name,))
        row = by_name[name]
        if row["suppressed"] != "False":
            raise RuntimeError("beam %r Suppressed=%r after update" % (name, row["suppressed"]))
        if clean(exp.get("Material", "")) and row["material"] != clean(exp.get("Material", "")):
            raise RuntimeError(
                "beam %r Material=%r after update, expected %r"
                % (name, row["material"], clean(exp.get("Material", "")))
            )
        if row["reference_body"] != clean(exp.get("ReferenceBody", "")):
            raise RuntimeError(
                "beam %r ReferenceBody=%r after update, expected %r"
                % (name, row["reference_body"], clean(exp.get("ReferenceBody", "")))
            )
        if row["mobile_body"] != clean(exp.get("MobileBody", "")):
            raise RuntimeError(
                "beam %r MobileBody=%r after update, expected %r"
                % (name, row["mobile_body"], clean(exp.get("MobileBody", "")))
            )
        if clean(exp.get("scoping", "")) == "direct":
            try:
                exp_ref_ids = sorted(int(x) for x in exp.get("reference_location_ids", []))
                exp_mob_ids = sorted(int(x) for x in exp.get("mobile_location_ids", []))
            except Exception:
                exp_ref_ids, exp_mob_ids = [], []
            if exp_ref_ids and sorted(row["reference_location_ids"]) != exp_ref_ids:
                raise RuntimeError(
                    "beam %r reference location ids %r != expected %r"
                    % (name, row["reference_location_ids"], exp_ref_ids)
                )
            if exp_mob_ids and sorted(row["mobile_location_ids"]) != exp_mob_ids:
                raise RuntimeError(
                    "beam %r mobile location ids %r != expected %r"
                    % (name, row["mobile_location_ids"], exp_mob_ids)
                )
        pairs.append([row["reference_body"], row["mobile_body"]])
    contact_rows = []
    for contact in contacts:
        try:
            source = clean(getattr(contact, "ContactBodies", ""))
        except Exception:
            source = ""
        try:
            target = clean(getattr(contact, "TargetBodies", ""))
        except Exception:
            target = ""
        suppressed = clean(getattr(contact, "Suppressed", ""))
        contact_rows.append(
            {"name": clean(getattr(contact, "Name", "")), "source": source,
             "target": target, "suppressed": suppressed}
        )
        matched = sorted([source, target]) in [sorted(p) for p in pairs]
        if matched and suppressed != "True":
            raise RuntimeError(
                "bolt interface contact %r between %r/%r is not suppressed after update"
                % (clean(getattr(contact, "Name", "")), source, target)
            )
    out["bolt_interface_contacts"] = contact_rows


def record_contacts(model, out):
    _beams, contacts = walk_connections(model)
    rows = []
    types = {}
    unsuppressed = 0
    for contact in contacts:
        try:
            kind = clean(getattr(contact, "ContactType", "")) or kind_of(contact)
        except Exception:
            kind = "Contact"
        suppressed = clean(getattr(contact, "Suppressed", ""))
        try:
            source = clean(getattr(contact, "ContactBodies", ""))
        except Exception:
            source = ""
        try:
            target = clean(getattr(contact, "TargetBodies", ""))
        except Exception:
            target = ""
        rows.append(
            {
                "name": clean(getattr(contact, "Name", "")),
                "type": kind,
                "source": source,
                "target": target,
                "suppressed": suppressed,
            }
        )
        types[kind] = types.get(kind, 0) + 1
        if suppressed != "True":
            unsuppressed += 1
    out["contacts"] = rows
    out["contact_summary"] = {
        "count": len(rows),
        "types": types,
        "unsuppressed_count": unsuppressed,
    }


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
    out["solution_state"] = clean(getattr(solution, "ObjectState", "Unknown"))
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
    if clean(out.get("error", "")):
        raise RuntimeError(clean(out.get("error", "")))
    verify_bolts(model, out)
    record_contacts(model, out)
    out["result_count"] = len(out["results"])
    if out["analysis_state"] != "Solved":
        raise RuntimeError("analysis ObjectState after update is %r, expected Solved" % (out["analysis_state"],))
    if out["solution_state"] != "Solved":
        raise RuntimeError("solution ObjectState after update is %r, expected Solved" % (out["solution_state"],))
    if not out["results"]:
        raise RuntimeError("no solution result objects after update")
    for row in out["results"]:
        if row["state"] != "Solved":
            raise RuntimeError("result %s state after update is %r, expected Solved" % (row["name"], row["state"]))
    kinds = {}
    for row in out["results"]:
        kinds.setdefault(row["kind"], row)
    for required_kind in ("TotalDeformation", "EquivalentStress"):
        if required_kind not in kinds:
            raise RuntimeError("required result %s missing after update" % (required_kind,))
        if not clean(kinds[required_kind].get("maximum", "")):
            raise RuntimeError("required result %s maximum is empty after update" % (required_kind,))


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
    if not OUT.get("error"):
        OUT["error"] = OUT.get("analysis_error") or "readback validation failed"

fh = open(OUT_PATH, "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True).encode("utf-8"))
finally:
    fh.close()
'''


def render_mechanical_static_readback() -> str:
    return _SCRIPT
