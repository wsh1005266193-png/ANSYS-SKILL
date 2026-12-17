"""Mechanical script for G0, sent in through Model.SendCommand (IronPython inside Mechanical).
ASCII only. @ROUND_DIR@ is replaced by the Workbench journal before sending.
Diagnostics go to files, never to print. Every step is wrapped, so one failure is logged and the
next one still runs: fixed end + tip force on the cantilever, mesh, solve, values into results.json.
"""
import math
import os
import re
import time
import clr

RD = os.path.normpath(r"@ROUND_DIR@")
GEOM_FILE = os.path.normpath(r"@GEOM_FILE@")   # substituted by the Workbench journal
FORCE_N = 100.0
MLOG = os.path.join(RD, "mech_log.txt")
RES = {}
INFO = {}
DATA = {}


def mlog(text):
    try:
        fh = open(MLOG, "a")
        fh.write((unicode(text) + u"\n").encode("utf-8"))
        fh.close()
    except Exception:
        pass


def mstep(title, fn):
    t0 = time.time()
    try:
        out = fn()
        mlog("[OK]   %s (%.1fs)" % (title, time.time() - t0))
        return out
    except Exception as exc:
        mlog("[FAIL] %s (%.1fs): %r" % (title, time.time() - t0, exc))
        return None


def js(s):
    s = unicode(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")
    return '"' + s + '"'


def write_json(name, data):
    keys = sorted(data.keys())
    body = "{" + ", ".join(js(k) + ": " + js(data[k]) for k in keys) + "}"
    fh = open(os.path.join(RD, name), "w")
    fh.write(body.encode("utf-8"))
    fh.close()


def write_status(text):
    fh = open(os.path.join(RD, "mech_status.txt"), "w")
    fh.write(text)
    fh.close()


def first_analysis(create=True):
    anas = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    if not anas and create:
        anas = [model.AddStaticStructuralAnalysis()]
    return anas[0] if anas else None


def step_units():
    out = {}
    for name in ("Length", "Force", "Stress"):
        try:
            out[name] = str(ExtAPI.DataModel.CurrentUnitFromQuantityName(name))
        except Exception as exc:
            out[name] = "?"
            mlog("unit %s: %r" % (name, exc))
    INFO["units"] = repr(out)
    RES["length_unit"] = out["Length"]
    return out


def body_info(body, index):
    """Raw numbers of one body, as the geometry interface hands them out (not in the active unit system)."""
    geo = body.GetGeoBody()
    xs = []
    ys = []
    zs = []
    verts = list(geo.Vertices)
    for v in verts:
        xs.append(float(v.X))
        ys.append(float(v.Y))
        zs.append(float(v.Z))
    info = {"index": index, "name": str(body.Name), "vertices": len(verts),
            "dims": [max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)], "volume": None, "mass": None}
    try:
        info["volume"] = geo.Volume
    except Exception as exc:
        mlog("volume of body %d: %r" % (index, exc))
    try:
        info["mass"] = str(body.Mass)
    except Exception as exc:
        mlog("mass of body %d: %r" % (index, exc))
    return info, geo


def step_geometry():
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    RES["body_count"] = str(len(bodies))
    if len(bodies) == 0:
        raise Exception("no body in the model")
    infos = []
    geos = []
    for index in range(len(bodies)):
        info, geo = body_info(bodies[index], index)
        infos.append(info)
        geos.append(geo)
    INFO["bodies"] = repr(infos)
    mlog("bodies: %r" % (infos,))
    # The cantilever part arrives as a beam plus a base. The beam is the most slender body; the others are
    # suppressed so that the analytic cantilever formula applies to what is left.
    slender = [max(info["dims"]) / min(info["dims"]) for info in infos]
    pick = slender.index(max(slender))
    RES["beam_index"] = str(pick)
    RES["beam_mass"] = infos[pick]["mass"] or ""
    suppressed = 0
    for index in range(len(bodies)):
        if index == pick:
            continue
        try:
            bodies[index].Suppressed = True
            suppressed += 1
        except Exception as exc:
            mlog("cannot suppress body %d: %r" % (index, exc))
    RES["suppressed_bodies"] = str(suppressed)
    RES["active_body_count"] = str(len(bodies) - suppressed)
    info = infos[pick]
    geo = geos[pick]
    DATA["geo"] = geo
    dims = info["dims"]
    DATA["dims"] = dims
    RES["bbox_x"] = repr(dims[0])
    RES["bbox_y"] = repr(dims[1])
    RES["bbox_z"] = repr(dims[2])
    RES["long_axis"] = "XYZ"[dims.index(max(dims))]
    others = [ax for ax in "XYZ" if ax != RES["long_axis"]]
    RES["load_dir"] = others[0]
    RES["volume"] = repr(info["volume"]) if info["volume"] is not None else ""
    mlog("beam is body %d: vertices=%d dims=%r long=%s" % (pick, info["vertices"], dims, RES["long_axis"]))
    return dims


STEEL_KG_PER_M3 = 7850.0


def step_geo_unit():
    """The raw geometry numbers are not in the active unit system. The body mass says what they are:
    mass / volume is the density in kg per (geometry unit)^3."""
    match = re.match(r"([-+0-9.eE]+)\s*\[?\s*([A-Za-z]*)", (RES.get("beam_mass") or "").strip())
    if match is None or not RES.get("volume"):
        raise Exception("no mass and volume to compare")
    to_kg = {"kg": 1.0, "t": 1000.0, "g": 1e-3, "lb": 0.453592, "slug": 14.5939}.get((match.group(2) or "kg").lower())
    if to_kg is None:
        raise Exception("unknown mass unit in %r" % RES.get("beam_mass"))
    ratios = {"um": STEEL_KG_PER_M3 * 1e-18, "mm": STEEL_KG_PER_M3 * 1e-9, "cm": STEEL_KG_PER_M3 * 1e-6,
              "m": STEEL_KG_PER_M3, "in": STEEL_KG_PER_M3 * 0.0254 ** 3}
    ratio = (float(match.group(1)) * to_kg) / float(RES["volume"])
    best = min(ratios, key=lambda unit: abs(math.log(ratio / ratios[unit])))
    RES["geo_unit"] = best
    INFO["mass_over_volume_kg_per_unit3"] = repr(ratio)
    mlog("mass/volume=%r -> the raw geometry numbers are in %s" % (ratio, best))
    return best


def step_import():
    """Only reached when Workbench delivered no body. So far this has been refused in every system type."""
    errs = []
    fmt = None
    # v252 stub: GeometryImportPreference.Format has one member only, Automatic = 0 (by file extension).
    for expr in ("Ansys.Mechanical.DataModel.Enums.GeometryImportPreference.Format.Automatic",
                 "GeometryImportPreference.Format.Automatic"):
        try:
            fmt = eval(expr)
            break
        except Exception as exc:
            errs.append(expr + " -> " + repr(exc))
    prefs = None
    for expr in ("Ansys.ACT.Mechanical.Utilities.GeometryImportPreferences()",
                 "Ansys.Mechanical.Utilities.GeometryImportPreferences()"):
        try:
            prefs = eval(expr)
            break
        except Exception as exc:
            errs.append(expr + " -> " + repr(exc))
    INFO["import_tries"] = repr(errs)
    if fmt is None:
        raise Exception("no Format.Automatic: " + repr(errs))
    # v252 stub: Import lives on a GeometryImport object, created through a GeometryImportGroup on the Model.
    group = model.AddGeometryImportGroup()
    DATA["import_group"] = group
    gi = group.AddGeometryImport()
    DATA["import"] = gi
    try:
        mlog("=== dir(gi.InternalObject) ===")
        for n in sorted(dir(gi.InternalObject)):
            if not n.startswith("_"):
                mlog("  " + n)
        mlog("=== dir(gi) setters ===")
        for n in sorted(dir(gi)):
            if n not in ("Import", "GetGeometryURI", "GetFormat", "GetPreferences") and not n.startswith("_"):
                mlog("  " + n)
    except Exception as exc:
        mlog("cannot list the import object: %r" % (exc,))
    fwd = GEOM_FILE.replace("\\", "/")
    variants = ["file:///" + fwd, "file://" + fwd, "file://localhost/" + fwd, "file:/" + fwd, fwd, GEOM_FILE]
    tries = []
    for uri in variants:
        try:
            gi.Import(uri, fmt, prefs)
            INFO["import_uri"] = uri
            break
        except Exception as exc:
            tries.append(uri + " -> " + repr(exc))
    INFO["uri_tries"] = repr(tries)
    if "import_uri" not in INFO:
        raise Exception("Import failed for every URI form")
    INFO["has_valid_geometry"] = str(gi.HasValidGeometry)
    INFO["is_primary_source"] = str(gi.IsPrimarySource)
    mlog("geometry import returned")
    return True


def make_sel(face):
    sel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
    sel.Ids = [face.Id]
    return sel


def step_faces():
    geo = DATA["geo"]
    axis = "XYZ".index(RES["long_axis"])
    items = []
    for f in geo.Faces:
        c = f.Centroid
        # The centroid comes back as an array of three floats, not as an object with X/Y/Z.
        if hasattr(c, "X"):
            items.append((float(c.X), float(c.Y), float(c.Z), f))
        else:
            items.append((float(c[0]), float(c[1]), float(c[2]), f))
    items.sort(key=lambda it: it[axis])
    DATA["fix_face"] = items[0][3]
    DATA["load_face"] = items[-1][3]
    RES["face_count"] = str(len(items))
    RES["fixed_face_area"] = str(items[0][3].Area)
    RES["load_face_area"] = str(items[-1][3].Area)
    mlog("faces=%d fixed area=%s load area=%s" % (len(items), RES["fixed_face_area"], RES["load_face_area"]))
    DATA["analysis"] = first_analysis()
    return True


def set_component(obj, name, val_n):
    """v252 stub: a load component is a Fields.Field. Its Inputs are time or frequency; the value is the Output."""
    field = getattr(obj, name)
    var = field.Output
    if var is None:
        raise Exception("%s has no output variable" % name)
    # v252 stub: VariableDefinitionType is Free = 0, Discrete = 1, Formula = 2.
    for expr in ("VariableDefinitionType.Discrete", "Ansys.ACT.Mechanical.Fields.VariableDefinitionType.Discrete"):
        try:
            var.DefinitionType = eval(expr)
            break
        except Exception as exc:
            mlog("%s: DefinitionType via %s failed: %r" % (name, expr, exc))
    var.DiscreteValues = [Quantity(val_n, "N")]
    values = list(var.DiscreteValues)
    return "%s: %d input(s), %d value(s), %s, type %s, unit %s" % (
        name, len(list(field.Inputs)), len(values), str(values[0]), str(var.DefinitionType), str(var.Unit))


def step_fixed():
    fixed = DATA["analysis"].AddFixedSupport()
    fixed.Location = make_sel(DATA["fix_face"])
    DATA["fixed"] = fixed
    RES["fixed_ok"] = "1"
    return fixed


def step_force():
    force = DATA["analysis"].AddForce()
    force.Location = make_sel(DATA["load_face"])
    try:
        force.DefineBy = LoadDefineBy.Components
    except Exception as exc:
        mlog("DefineBy not set: %r" % (exc,))
    got = {}
    for ax in "XYZ":
        value = FORCE_N if ax == RES["load_dir"] else 0.0
        got[ax] = set_component(force, ax + "Component", value)
        RES["load_f" + ax.lower()] = repr(value)
    INFO["force_components"] = repr(got)
    RES["force_ok"] = "1"
    RES["load_type"] = "force"
    RES["load_magnitude"] = repr(FORCE_N)
    RES["load_unit"] = "N"
    return force


def step_mesh():
    mesh = model.Mesh
    DATA["mesh"] = mesh
    try:
        mesh.ElementSize = Quantity(min(DATA["dims"]) / 5.0, RES.get("geo_unit", "mm"))
    except Exception as exc:
        mlog("ElementSize not set: %r" % (exc,))
    out = mesh.GenerateMesh()
    mlog("GenerateMesh returned %r" % (out,))
    return out


def step_result_objects():
    sol = DATA["analysis"].Solution
    DATA["td"] = sol.AddTotalDeformation()
    DATA["es"] = sol.AddEquivalentStress()
    # The reaction at the fixed support is the check that does not depend on the shape: it must balance the load.
    reaction = sol.AddForceReaction()
    reaction.BoundaryConditionSelection = DATA["fixed"]
    DATA["reaction"] = reaction
    return True


def step_refind():
    an = first_analysis()
    DATA["analysis"] = an
    DATA["mesh"] = model.Mesh
    # Look objects up by .NET type name. Display names follow the interface language (Chinese here).
    for ch in an.Solution.Children:
        try:
            kind = ch.GetType().Name
        except Exception:
            continue
        if kind == "TotalDeformation" and "td" not in DATA:
            DATA["td"] = ch
        if kind == "EquivalentStress" and "es" not in DATA:
            DATA["es"] = ch
        if kind == "ForceReaction" and "reaction" not in DATA:
            DATA["reaction"] = ch
    if "td" not in DATA or "es" not in DATA:
        raise Exception("result objects not found")
    return True


def step_solve():
    return model.Solve(True)


def step_values():
    RES["max_total_deformation"] = str(DATA["td"].Maximum)
    RES["max_equiv_stress"] = str(DATA["es"].Maximum)
    reaction = DATA.get("reaction")
    if reaction is not None:
        RES["reaction_total"] = str(reaction.Total)
        RES["reaction_x"] = str(reaction.XAxis)
        RES["reaction_y"] = str(reaction.YAxis)
        RES["reaction_z"] = str(reaction.ZAxis)
    mlog("td=%s es=%s reaction=%s" % (RES["max_total_deformation"], RES["max_equiv_stress"],
                                     RES.get("reaction_total")))
    return True


def step_counts():
    for name in ("NumberOfNodes", "NumberOfElements", "NodeCount", "ElementCount"):
        try:
            val = getattr(DATA["mesh"], name)
            if val is not None:
                INFO["mesh_" + name] = str(val)
        except Exception:
            pass
    RES["node_count"] = INFO.get("mesh_NumberOfNodes", INFO.get("mesh_NodeCount", ""))
    RES["element_count"] = INFO.get("mesh_NumberOfElements", INFO.get("mesh_ElementCount", ""))
    return True


model = ExtAPI.DataModel.Project.Model

mlog("----- mech main start %s -----" % time.strftime("%Y-%m-%d %H:%M:%S"))
mlog("RD = " + RD)
try:
    fh = open(os.path.join(RD, "results.json"), "r")
    prev_text = fh.read()
    fh.close()
except Exception:
    prev_text = ""
prev_setup = '"setup_done": "1"' in prev_text

mstep("units", step_units)
geo_ok = mstep("geometry info", step_geometry)
if geo_ok is None:
    if mstep("import STEP in Mechanical", step_import) is not None:
        RES["import_path"] = "mechanical"
        geo_ok = mstep("geometry info after import", step_geometry)
    else:
        RES["import_path"] = "none"
else:
    RES["import_path"] = "workbench"
if geo_ok is not None and mstep("geometry unit", step_geo_unit) is None:
    RES["geo_unit"] = RES.get("length_unit", "m")
have_geo = RES.get("body_count", "0") != "0"

if have_geo and not prev_setup:
    mstep("faces", step_faces)
    mstep("fixed support", step_fixed)
    mstep("force", step_force)
    if RES.get("fixed_ok") == "1" and RES.get("force_ok") == "1":
        mstep("mesh", step_mesh)
        mstep("result objects", step_result_objects)
        RES["setup_done"] = "1"
elif have_geo:
    mstep("re-find objects", step_refind)

if RES.get("setup_done") == "1":
    mstep("solve", step_solve)
    mstep("values", step_values)
    mstep("counts", step_counts)

ok = RES.get("max_total_deformation", "") != ""
write_json("results.json", RES)
write_json("mech_info.json", INFO)
write_status("OK" if ok else "PARTIAL")
mlog("----- mech main end: %s -----" % ("OK" if ok else "PARTIAL"))
