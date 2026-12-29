"""Second live probe: reuse the TransferDataFrom-created Objective/constraint.

Avoids the two root causes found in probe01:
  * TransferDataFrom already creates an Objective + MassConstraint; adding a
    second Objective makes the analysis UnderDefined.
  * calling Smoothing.Evaluate after a failed solve hung the Mechanical thread.

No smoothing/export evaluation here; only API discovery via safe reads.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(r"G:\GitHub\MAVIS\ANSYS-SKILL")
sys.path.insert(0, str(REPO / "src"))
from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch  # noqa: E402

GEOM = REPO / "cases" / "_benchmarks" / "cantilever_loads_case" / "input" / "Cantilever.stp"
RUN = Path(r"G:\ansys_work\cae_auto\phase4_topology_probe") / (sys.argv[1] if len(sys.argv) > 1 else "probe02")

MECH_SETUP = r'''"""Probe 2: topology optimize with reused Objective/constraint (IronPython 2.7)."""
import json
import os
import re
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT = {}

ACTIVE_BODY_INDICES = [1]
FIXED_FACE_IDS = [368]
ELEMENT_SIZE_MM = 2.0
MATERIAL_E_PA = 200000000000.0
MATERIAL_NU = 0.3
MATERIAL_DENSITY = 7850.0
GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]
FORCE_LOADS = [{"face_ids": [362], "vector_N": [0.0, 40.0, 0.0]}, {"face_ids": [362], "vector_N": [0.0, 60.0, 0.0]}]
PRESSURE_LOADS = [{"face_ids": [361], "magnitude_Pa": 20000.0}]
DESIGN_BODY_INDEX = 1
EXCLUDE_FACE_IDS = [368, 361]
VOLUME_FRACTION_PERCENT = 40.0
MEMBER_SIZE_MIN_MM = 2.0
MEMBER_SIZE_MAX_MM = 8.0
MAX_ITERATIONS = 15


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


def state_of(obj, attr="ObjectState"):
    try:
        return clean(getattr(obj, attr))
    except Exception:
        return "?"


def save():
    fh = open(os.path.join(RD, "results.json"), "wb")
    try:
        fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def record(key, value):
    OUT[key] = value
    save()


def make_selection(ids, selection_enum):
    sel = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    sel.Ids = [int(i) for i in ids]
    return sel


def children_info(obj, recurse=False, depth=0):
    rows = []
    try:
        children = list(obj.Children)
    except Exception:
        return rows
    for child in children:
        row = ("  " * depth) + kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child)
        for key in ("BoundaryCondition", "OptimizationType", "PercentageToRetain", "MinSize", "MaxSize", "Minimum", "Maximum"):
            try:
                row += "|" + key + "=" + clean(getattr(child, key))
            except Exception:
                pass
        rows.append(row)
        if recurse and depth < 2:
            rows.extend(children_info(child, True, depth + 1))
    return rows


def make_material(model, bodies):
    names = sorted(set([str(b.Material) for b in bodies]))
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    material = [m for m in materials if str(m.Name) == names[0]][0]
    mp = material.GetEngineeringDataMaterial().MaterialProperties
    for i in range(int(mp.Count)):
        prop = mp.Item[i]
        if str(prop.Name) == "Density":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_DENSITY))
        elif str(prop.Name) == "Elasticity":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_E_PA))
            prop.MaterialPropertyDatas.Item[0].Variables.Item[1].SetDoubleData(0, float(MATERIAL_NU))
    model.Materials.RefreshMaterials()


def main():
    model = ExtAPI.DataModel.Project.Model
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    for i in range(len(bodies)):
        if i not in ACTIVE_BODY_INDICES:
            bodies[i].Suppressed = True
    make_material(model, bodies)
    static = None
    for a in list(model.GetChildren(DataModelObjectCategory.Analysis, True)):
        if clean(getattr(a, "AnalysisType", "")) == "Static":
            static = a
    sel_enum = SelectionTypeEnum.GeometryEntities
    fixed = static.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, sel_enum)
    grav = static.AddEarthGravity()
    for name, val in zip(("XComponent", "YComponent", "ZComponent"), [0.0, 9.80665, 0.0]):
        var = getattr(grav, name).Output
        try:
            var.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        var.DiscreteValues = [Quantity(float(val), "m/s^2")]
    for item in FORCE_LOADS:
        f = static.AddForce()
        f.Location = make_selection(item["face_ids"], sel_enum)
        try:
            f.DefineBy = LoadDefineBy.Components
        except Exception:
            pass
        for name, val in zip(("XComponent", "YComponent", "ZComponent"), item["vector_N"]):
            var = getattr(f, name).Output
            try:
                var.DefinitionType = VariableDefinitionType.Discrete
            except Exception:
                pass
            var.DiscreteValues = [Quantity(float(val), "N")]
    for item in PRESSURE_LOADS:
        p = static.AddPressure()
        p.Location = make_selection(item["face_ids"], sel_enum)
        p.Magnitude = Quantity(float(item["magnitude_Pa"]), "Pa")
    mesh = model.Mesh
    mesh.UseAdaptiveSizing = False
    mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")
    mesh.GenerateMesh()
    record("mesh", clean(mesh.UseAdaptiveSizing) + "|" + clean(mesh.ElementSize))
    d = static.Solution.AddTotalDeformation()
    st = static.Solution.AddEquivalentStress()
    t0 = time.time()
    model.Solve(True)
    record("static_solve", state_of(static) + "|" + state_of(static.Solution) + "|s=" + str(round(time.time() - t0, 2)) + "|def=" + clean(d.Maximum) + "|stress=" + clean(st.Maximum))
    if state_of(static) != "Solved" or state_of(static.Solution) != "Solved":
        raise RuntimeError("static stage not Solved: %s/%s" % (state_of(static), state_of(static.Solution)))

    topo = model.AddTopologyOptimizationAnalysis()
    topo.TransferDataFrom(static)
    record("topo_after_transfer", " || ".join(children_info(topo)))
    record("topo_after_transfer_detail", " || ".join(children_info(topo, True)))

    region = [c for c in topo.Children if "OptimizationRegion" in kind_of(c)][0]
    region.BoundaryCondition = BoundaryConditionType.AllLoadsAndSupports
    region.OptimizationType = OptimizationType.TopologyDensity
    body_geo_id = int(bodies[DESIGN_BODY_INDEX].GetGeoBody().Id)
    region.DesignRegionLocation = make_selection([body_geo_id], sel_enum)
    record("design_ids", clean(region.DesignRegionLocation.Ids))
    try:
        region.ExclusionScopingMethod = GeometryDefineByType.Geometry
    except Exception as exc:
        record("exclusion_scoping_err", repr(exc))
    region.ExclusionRegionLocation = make_selection(EXCLUDE_FACE_IDS, sel_enum)
    try:
        record("exclusion_readback", clean(region.ExclusionRegionLocation.Ids) + "|" + clean(region.ExclusionScopingMethod))
    except Exception as exc:
        record("exclusion_readback", "ERR " + repr(exc))

    objectives = [c for c in topo.Children if kind_of(c) == "Objective"]
    record("objective_count_after_transfer", str(len(objectives)))
    obj = objectives[0] if objectives else topo.AddObjective()
    ws = obj.Worksheet
    rc = int(ws.RowCount)
    record("objective_before", "rc=" + str(rc) + "|type=" + (clean(ws.GetObjectiveType(0)) if rc > 0 else "no_row") + "|state=" + state_of(obj))
    if rc == 0:
        ws.AddRow()
        rc = int(ws.RowCount)
    ws.SetObjectiveType(0, ObjectiveType.MinimizeCompliance)
    record("objective_after", "rc=" + str(rc) + "|type=" + clean(ws.GetObjectiveType(0)) + "|state=" + state_of(obj))

    constraints = [c for c in topo.Children if kind_of(c) in ("MassConstraint", "VolumeConstraint")]
    record("constraints_after_transfer", " || ".join([kind_of(c) + ":" + clean(getattr(c, "PercentageToRetain", "?")) + "|" + clean(getattr(c, "DefineBy", "?")) + "|min=" + clean(getattr(c, "PercentageToRetainMin", "?")) + "|max=" + clean(getattr(c, "PercentageToRetainMax", "?")) for c in constraints]))
    for c in constraints:
        if kind_of(c) == "MassConstraint":
            c.Delete()
    vol = topo.AddVolumeConstraint()
    try:
        vol.DefineBy = ResponseConstraintDefineBy.Constant
        record("volume_define_after_constant", clean(vol.DefineBy) + "|pct=" + clean(vol.PercentageToRetain) + "|min=" + clean(vol.PercentageToRetainMin) + "|max=" + clean(vol.PercentageToRetainMax))
    except Exception as exc:
        record("volume_define_err", repr(exc))
    vol.PercentageToRetain = VOLUME_FRACTION_PERCENT
    record("volume_after", "pct=" + clean(vol.PercentageToRetain) + "|define=" + clean(vol.DefineBy) + "|min=" + clean(vol.PercentageToRetainMin) + "|max=" + clean(vol.PercentageToRetainMax) + "|state=" + state_of(vol))
    # Also check what Constant define-by would look like
    try:
        record("response_define_by_enum", clean(ResponseConstraintDefineBy.Constant) + "|" + clean(ResponseConstraintDefineBy.Range))
    except Exception as exc:
        record("response_define_by_enum_err", repr(exc))

    member = topo.AddMemberSizeManufacturingConstraint()
    member.Minimum = ManuMemberSizeControlledType.Manual
    member.Maximum = ManuMemberSizeControlledType.Manual
    member.MinSize = Quantity(float(MEMBER_SIZE_MIN_MM), "mm")
    member.MaxSize = Quantity(float(MEMBER_SIZE_MAX_MM), "mm")
    record("member_after", clean(member.MinSize) + "|" + clean(member.MaxSize) + "|" + clean(member.Minimum) + "|" + clean(member.Maximum) + "|" + state_of(member))

    settings = topo.AnalysisSettings
    record("settings_default_max_iter", clean(getattr(settings, "MaximumNumberOfIterations")))
    settings.MaximumNumberOfIterations = MAX_ITERATIONS
    record("settings_max_iter_readback", clean(getattr(settings, "MaximumNumberOfIterations")) + "|" + clean(settings.GetPropertyValue("MaximumNumberOfIterations")))
    record("children_before_solve", " || ".join(children_info(topo, True)))

    t0 = time.time()
    drivers = []
    errors = []
    try:
        topo.Solution.Solve(True)
        drivers.append("topo.Solution.Solve(True)")
    except Exception as exc:
        errors.append(repr(exc))
    record("after_first_solve_attempt", "topo=" + state_of(topo) + "|sol=" + state_of(topo.Solution) + "|si=" + state_of(topo.Solution.SolutionInformation if hasattr(topo.Solution, "SolutionInformation") else topo) + "|t=" + str(round(time.time() - t0, 2)))
    if state_of(topo.Solution) != "Solved":
        try:
            topo.Solve(True)
            drivers.append("topo.Solve(True)")
        except Exception as exc:
            errors.append(repr(exc))
        record("after_second_solve_attempt", "topo=" + state_of(topo) + "|sol=" + state_of(topo.Solution) + "|t=" + str(round(time.time() - t0, 2)))
    record("solve_result", "|".join(drivers) + "|errors=" + " ; ".join(errors) + "|wall=" + str(round(time.time() - t0, 2)) + "|topo=" + state_of(topo) + "|sol=" + state_of(topo.Solution))
    record("children_after_solve", " || ".join(children_info(topo, True)))

    density = None
    for c in topo.Solution.Children:
        if kind_of(c) == "TopologyDensity" and "Tracker" not in clean(c.Name):
            density = c
    record("density_found", str(density is not None))
    if density is None:
        try:
            density = topo.Solution.AddTopologyDensity()
            record("density_added", kind_of(density))
        except Exception as exc:
            record("density_add_error", repr(exc))
    if density is not None:
        try:
            density.EvaluateAllResults()
            record("density_eval", "OK")
        except Exception as exc:
            record("density_eval", "ERR " + repr(exc))
        props = ["OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass", "PercentVolumeOfOriginal", "PercentMassOfOriginal", "IterationNumber", "Minimum", "Maximum", "RetainedThreshold", "ObjectState"]
        rec = {}
        for prop in props:
            try:
                rec[prop] = clean(getattr(density, prop))
            except Exception as exc:
                rec[prop] = "ERR " + repr(exc)
        record("density_result", json.dumps(rec, sort_keys=True))
        try:
            record("density_has_ExportStl", str(hasattr(density, "ExportStl")))
        except Exception as exc:
            record("density_has_ExportStl", "ERR " + repr(exc))
    # safe discovery of topology export API without calling Evaluate
    try:
        record("solution_ExportTopologyFile", clean(topo.Solution.ExportTopologyFile))
    except Exception as exc:
        record("solution_ExportTopologyFile", "ERR " + repr(exc))
    try:
        tr = topo.Solution.TopologyResult
        record("solution_TopologyResult", kind_of(tr) + "|" + clean(getattr(tr, "Name", tr)))
    except Exception as exc:
        record("solution_TopologyResult", "ERR " + repr(exc))
    record("setup_complete", "1" if state_of(topo.Solution) == "Solved" else "0")
    record("finished", "end")
    save()


try:
    main()
    status = "OK"
except Exception as exc:
    try:
        OUT["fatal"] = repr(exc)
        save()
    except Exception:
        pass
    try:
        fh = open(os.path.join(RD, "mechanical_error.txt"), "wb")
        fh.write((repr(exc) + "\n" + traceback.format_exc()).encode("utf-8"))
        fh.close()
    except Exception:
        pass
    status = "FAIL"
fh = open(os.path.join(RD, "mech_status.txt"), "wb")
fh.write(status.encode("ascii"))
fh.close()
'''

MECH_READBACK = r'''"""Probe 2 readback (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"@ROUND_DIR@")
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
'''


def main() -> int:
    if RUN.exists():
        raise SystemExit(f"run dir exists: {RUN}")
    res = run_workbench_mechanical_batch(
        RUN,
        template="Static Structural",
        geometry_file=GEOM,
        mech_setup_script=MECH_SETUP,
        mech_readback_script=MECH_READBACK,
        timeout_s=1200,
        setup_timeout_s=600,
        finalize_update=True,
    )
    print(res.to_json())
    for name in ("journal_log.txt", "results.json", "results_after_update.json", "mech_status.txt", "mechanical_error.txt", "FAILED"):
        p = RUN / name
        if p.is_file():
            print("=====", name, "=====")
            print(p.read_text(encoding="utf-8", errors="replace")[:14000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
