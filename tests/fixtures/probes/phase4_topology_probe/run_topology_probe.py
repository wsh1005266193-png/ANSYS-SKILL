"""Live probe for ANSYS v252 static -> topology optimization workflow.

Runs through the shared SolverLease-wrapped run_workbench_mechanical_batch.
Writes probe_results.json / results.json / results_after_update.json in the
fresh ASCII run directory under G:\\ansys_work\\cae_auto\\phase4_topology_probe.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(r"G:\GitHub\MAVIS\ANSYS-SKILL")
sys.path.insert(0, str(REPO / "src"))

from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch  # noqa: E402

GEOM = REPO / "cases" / "_benchmarks" / "cantilever_loads_case" / "input" / "Cantilever.stp"
RUN_ROOT = Path(r"G:\ansys_work\cae_auto\phase4_topology_probe")
RUN_DIR = RUN_ROOT / sys.argv[1] if len(sys.argv) > 1 else RUN_ROOT / "probe01"

MECH_SETUP = r'''"""Topology optimization API probe setup (IronPython 2.7, ASCII)."""
import json
import math
import os
import re
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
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
EXCLUDE_FACE_IDS = [368]
VOLUME_FRACTION_PERCENT = 40
MASS_FRACTION_PROBE_PERCENT = 35
MEMBER_SIZE_MIN_MM = 2.0
MEMBER_SIZE_MAX_MM = 8.0
MAX_ITERATIONS = 15
DO_SMOOTHING = True
DO_EXPORT_STL = True

OUT = {}
RESULT_PATH = os.path.join(RD, "results.json")
PROBE_PATH = os.path.join(RD, "probe_results.json")
STATUS_PATH = os.path.join(RD, "mech_status.txt")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")


def clean(value):
    try:
        text = unicode(value)
    except Exception:
        text = repr(value)
    return text.replace(u"\x00", u"").strip()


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


def write_json(path, data):
    fh = open(path, "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def save():
    try:
        write_json(RESULT_PATH, OUT)
    except Exception:
        pass


def record(key, value):
    OUT[key] = value
    save()


def err_record(key, exc):
    OUT[key] = "ERR " + repr(exc)
    save()


def describe(obj, keys):
    out = {}
    for key in keys:
        try:
            out[key] = clean(getattr(obj, key))
        except Exception as exc:
            out[key] = "ERR " + repr(exc)
    return out


def dir_names(obj, pattern):
    try:
        names = [clean(name) for name in dir(obj)]
    except Exception as exc:
        return "ERR " + repr(exc)
    rx = re.compile(pattern, re.I)
    return "|".join([name for name in names if rx.search(name)])


def make_selection(ids, selection_enum):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    selection.Ids = [int(item) for item in ids]
    return selection


def set_field_components(obj, vector, unit):
    try:
        obj.DefineBy = LoadDefineBy.Components
    except Exception:
        pass
    names = ("XComponent", "YComponent", "ZComponent")
    for index in range(3):
        variable = getattr(obj, names[index]).Output
        if variable is None:
            raise RuntimeError("%s has no output variable" % names[index])
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(vector[index]), unit)]


def read_components(obj, names):
    out = {}
    for name in names:
        try:
            variable = getattr(obj, name).Output
            out[name] = [clean(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def parse_length_mm(raw):
    text = clean(raw)
    match = re.match(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$", text)
    if not match:
        raise Exception("cannot parse length: %r" % (text,))
    value = float(match.group(1))
    unit = (match.group(2) or "mm").strip().lower()
    factors = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "um": 0.001, "micron": 0.001, "in": 25.4, "ft": 304.8}
    return value * factors[unit]


def apply_material_override(model, bodies):
    material_names = sorted(set([str(b.Material) for b in bodies]))
    if len(material_names) != 1:
        raise RuntimeError("single-material override requires one pre-existing material, got %r" % material_names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if str(m.Name) == material_names[0]]
    if len(matches) != 1:
        raise RuntimeError("cannot uniquely resolve material %r" % material_names[0])
    material = matches[0]
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    hit_density = False
    hit_elasticity = False
    for index in range(int(mp.Count)):
        prop = mp.Item[index]
        pname = str(prop.Name)
        if pname == "Density":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_DENSITY))
            hit_density = True
        elif pname == "Elasticity":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_E_PA))
            prop.MaterialPropertyDatas.Item[0].Variables.Item[1].SetDoubleData(0, float(MATERIAL_NU))
            hit_elasticity = True
    if not hit_density or not hit_elasticity:
        raise RuntimeError("material property objects missing")
    model.Materials.RefreshMaterials()
    return {"workbench_material": str(material.Name)}


def children_info(analysis):
    rows = []
    try:
        for child in analysis.Children:
            rows.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child))
    except Exception as exc:
        rows.append("ERR " + repr(exc))
    return rows


def analysis_list(model):
    out = []
    for analysis in list(model.GetChildren(DataModelObjectCategory.Analysis, True)):
        out.append(kind_of(analysis) + "|" + clean(getattr(analysis, "Name", "")) + "|" + clean(getattr(analysis, "AnalysisType", "")) + "|" + state_of(analysis))
    return out


def main():
    model = ExtAPI.DataModel.Project.Model
    save()
    OUT["begin"] = "started"
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    record("body_count", str(len(bodies)))
    record("body_names", "|".join([clean(b.Name) + ":" + clean(getattr(b, "Suppressed", "?")) + ":geo=" + clean(getattr(b.GetGeoBody(), "Id", "?")) for b in bodies]))

    for index in range(len(bodies)):
        if index not in ACTIVE_BODY_INDICES:
            bodies[index].Suppressed = True
    record("material_probe", apply_material_override(model, bodies))

    analysis = None
    for candidate in list(model.GetChildren(DataModelObjectCategory.Analysis, True)):
        if clean(getattr(candidate, "AnalysisType", "")) == "Static":
            analysis = candidate
    if analysis is None:
        analysis = model.AddStaticStructuralAnalysis()
    static = analysis
    record("static_analysis", kind_of(static) + "|" + clean(static.Name) + "|" + clean(getattr(static, "AnalysisType", "")))
    selection_enum = SelectionTypeEnum.GeometryEntities

    fixed = static.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)

    gravity = static.AddEarthGravity()
    physical = [float(x) for x in GRAVITY_ACCEL_VECTOR_M_S2]
    stored = [-physical[0], -physical[1], -physical[2]]
    names = ("XComponent", "YComponent", "ZComponent")
    for index in range(3):
        variable = getattr(gravity, names[index]).Output
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(stored[index]), "m/s^2")]

    for item in FORCE_LOADS:
        force = static.AddForce()
        force.Location = make_selection(item["face_ids"], selection_enum)
        set_field_components(force, item["vector_N"], "N")
    for item in PRESSURE_LOADS:
        pressure = static.AddPressure()
        pressure.Location = make_selection(item["face_ids"], selection_enum)
        pressure.Magnitude = Quantity(float(item["magnitude_Pa"]), "Pa")

    mesh = model.Mesh
    mesh.UseAdaptiveSizing = False
    mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")
    mesh.GenerateMesh()
    record("mesh_readback", clean(mesh.UseAdaptiveSizing) + "|" + clean(mesh.ElementSize) + "|parsed_mm=" + clean(parse_length_mm(mesh.ElementSize)))

    deformation = static.Solution.AddTotalDeformation()
    stress = static.Solution.AddEquivalentStress()
    reaction = static.Solution.AddForceReaction()
    reaction.BoundaryConditionSelection = fixed
    save()

    t0 = time.time()
    model.Solve(True)
    record("static_solve", "wall_s=" + str(round(time.time() - t0, 3)) + "|static_state=" + state_of(static) + "|solution_state=" + state_of(static.Solution))
    record("static_deformation_max", clean(deformation.Maximum))
    try:
        record("static_deformation_max_prop", clean(deformation.GetPropertyValue("Maximum")))
    except Exception as exc:
        record("static_deformation_max_prop_err", repr(exc))
    record("static_results_after_solve", analysis_list(model))
    if state_of(static.Solution) != "Solved":
        record("static_solve_failed", "state=" + state_of(static.Solution))
        return

    # ---------------- topology analysis ----------------
    topo = model.AddTopologyOptimizationAnalysis()
    record("topo_created", kind_of(topo) + "|" + clean(topo.Name) + "|" + clean(getattr(topo, "AnalysisType", "")))
    record("topo_children_before_transfer", " || ".join(children_info(topo)))
    record("analyses_after_topo_created", analysis_list(model))

    try:
        topo.TransferDataFrom(static)
        record("transfer_status", "OK")
    except Exception as exc:
        record("transfer_status", "ERR " + repr(exc))
    record("topo_children_after_transfer", " || ".join(children_info(topo)))
    record("topo_children_after_transfer_detail", " || ".join(children_info_recursive(topo)))
    record("topo_state_after_transfer", state_of(topo) + "|" + state_of(topo.Solution))

    region = None
    for child in topo.Children:
        if "OptimizationRegion" in kind_of(child):
            region = child
    if region is None:
        try:
            region = topo.AddOptimizationRegion()
            record("optimization_region_added", kind_of(region) + "|" + clean(getattr(region, "Name", "")))
        except Exception as exc:
            record("optimization_region_add_error", repr(exc))
    if region is None:
        record("region_missing", "true")
        return
    record("optimization_region_kind", kind_of(region) + "|" + clean(getattr(region, "Name", "")))
    record("region_defaults", json.dumps(describe(region, [
        "BoundaryCondition", "OptimizationType", "ExclusionScopingMethod", "ExclusionExtension",
        "ExclusionRegionLocation", "DesignRegionLocation", "InitialVolumeFraction", "PenaltyFactor",
        "MaxCumulatedDisplacementControl", "ExclusionThickness", "ObjectState"]), sort_keys=True))
    record("region_dir_filtered", dir_names(region, "Exclu|Design|Region|Optimization|Boundary|Location|Scoping"))

    try:
        region.BoundaryCondition = BoundaryConditionType.AllLoadsAndSupports
        region.OptimizationType = OptimizationType.TopologyDensity
        record("region_setting_ok", clean(region.BoundaryCondition) + "|" + clean(region.OptimizationType))
    except Exception as exc:
        record("region_setting_err", repr(exc))

    try:
        body = bodies[DESIGN_BODY_INDEX]
        body_geo_id = int(body.GetGeoBody().Id)
        record("design_body_geo_id", str(body_geo_id))
        design_sel = make_selection([body_geo_id], selection_enum)
        region.DesignRegionLocation = design_sel
        record("design_region_set", "OK")
    except Exception as exc:
        record("design_region_set", "ERR " + repr(exc))
    try:
        loc = region.DesignRegionLocation
        record("design_region_readback", "ids=" + clean(getattr(loc, "Ids", "NO_IDS")) + "|selection_type=" + clean(getattr(loc, "SelectionType", "?")))
    except Exception as exc:
        record("design_region_readback", "ERR " + repr(exc))

    try:
        if EXCLUDE_FACE_IDS:
            try:
                region.ExclusionScopingMethod = GeometryDefineByType.Geometry
            except Exception as exc:
                record("exclusion_scoping_err", repr(exc))
            ex_sel = make_selection(EXCLUDE_FACE_IDS, selection_enum)
            region.ExclusionRegionLocation = ex_sel
            loc = region.ExclusionRegionLocation
            record("exclusion_region_readback", "ids=" + clean(getattr(loc, "Ids", "NO_IDS")) + "|method=" + clean(getattr(region, "ExclusionScopingMethod", "?")))
    except Exception as exc:
        record("exclusion_region_set", "ERR " + repr(exc))

    # objective
    try:
        objective = topo.AddObjective()
        record("objective_kind", kind_of(objective) + "|" + clean(getattr(objective, "Name", "")))
        record("objective_defaults", json.dumps(describe(objective, ["Suppressed", "NormalizedSum", "ObjectState"]), sort_keys=True))
        ws = objective.Worksheet
        row_count = int(ws.RowCount)
        record("objective_row_count", str(row_count))
        if row_count == 0:
            ws.AddRow()
            row_count = int(ws.RowCount)
            record("objective_row_added_count", str(row_count))
        ws.SetObjectiveType(0, ObjectiveType.MinimizeCompliance)
        record("objective_type_readback", clean(ws.GetObjectiveType(0)))
        try:
            record("objective_formulation_readback", clean(ws.GetFormulation(0)))
        except Exception as exc:
            record("objective_formulation_readback", "ERR " + repr(exc))
    except Exception as exc:
        record("objective_probe", "ERR " + repr(exc))

    # volume constraint
    try:
        vol = topo.AddVolumeConstraint()
        record("volume_constraint_kind", kind_of(vol) + "|" + clean(getattr(vol, "Name", "")))
        record("volume_constraint_defaults", json.dumps(describe(vol, [
            "PercentageToRetain", "PercentageToRetainMin", "PercentageToRetainMax",
            "MaximumAbsoluteValue", "MinimumAbsoluteValue", "DefineBy", "ScopingMethod", "EnvironmentSelection", "ObjectState"]), sort_keys=True))
        vol.PercentageToRetain = int(VOLUME_FRACTION_PERCENT)
        record("volume_constraint_readback", json.dumps(describe(vol, [
            "PercentageToRetain", "PercentageToRetainMin", "PercentageToRetainMax",
            "MaximumAbsoluteValue", "MinimumAbsoluteValue", "DefineBy", "ScopingMethod", "EnvironmentSelection", "ObjectState"]), sort_keys=True))
    except Exception as exc:
        record("volume_constraint_probe", "ERR " + repr(exc))

    # mass constraint API probe (create, readback, delete)
    try:
        massc = topo.AddMassConstraint()
        record("mass_constraint_kind", kind_of(massc) + "|" + clean(getattr(massc, "Name", "")))
        record("mass_constraint_defaults", json.dumps(describe(massc, [
            "PercentageToRetain", "PercentageToRetainMin", "PercentageToRetainMax",
            "MaximumAbsoluteValue", "MinimumAbsoluteValue", "DefineBy", "ScopingMethod", "EnvironmentSelection", "ObjectState"]), sort_keys=True))
        massc.PercentageToRetain = int(MASS_FRACTION_PROBE_PERCENT)
        record("mass_constraint_readback", json.dumps(describe(massc, [
            "PercentageToRetain", "PercentageToRetainMin", "PercentageToRetainMax",
            "MaximumAbsoluteValue", "MinimumAbsoluteValue", "DefineBy", "ScopingMethod", "ObjectState"]), sort_keys=True))
        massc.Delete()
        record("mass_constraint_deleted", "OK")
    except Exception as exc:
        record("mass_constraint_probe", "ERR " + repr(exc))

    # member size constraint
    try:
        member = topo.AddMemberSizeManufacturingConstraint()
        record("member_constraint_kind", kind_of(member) + "|" + clean(getattr(member, "Name", "")))
        record("member_constraint_defaults", json.dumps(describe(member, [
            "Minimum", "Maximum", "MinSize", "MaxSize", "GapSize", "GapSizeControlledType",
            "ThicknessMeasureType", "ScopingMethod", "Location", "ObjectState"]), sort_keys=True))
        member.Minimum = ManuMemberSizeControlledType.Manual
        member.Maximum = ManuMemberSizeControlledType.Manual
        member.MinSize = Quantity(float(MEMBER_SIZE_MIN_MM), "mm")
        member.MaxSize = Quantity(float(MEMBER_SIZE_MAX_MM), "mm")
        record("member_constraint_readback", json.dumps(describe(member, [
            "Minimum", "Maximum", "MinSize", "MaxSize", "GapSize", "GapSizeControlledType",
            "ThicknessMeasureType", "ScopingMethod", "ObjectState"]), sort_keys=True))
    except Exception as exc:
        record("member_constraint_probe", "ERR " + repr(exc))

    # Analysis settings iteration property discovery
    try:
        settings = topo.AnalysisSettings
        record("analysis_settings_kind", kind_of(settings))
        try:
            vis = settings.GetVisiblePropertyNames()
            names = [clean(p) for p in vis]
        except Exception:
            names = [clean(getattr(p, "Name", p)) for p in settings.VisibleProperties]
        record("analysis_settings_visible_names", " | ".join(names))
        record("analysis_settings_filtered", " | ".join([n for n in names if re.search(r"iter|optim|topo|density|smooth|converg|volume|mass", n, re.I)]))
        for candidate in ("MaximumNumberOfIterations", "MaxIterations", "MaximumIterations", "NumberOfIterations", "MaxNumIterations", "OptimizationIterations"):
            try:
                value = getattr(settings, candidate)
                record("analysis_settings_attr_" + candidate, clean(value))
            except Exception:
                pass
        for candidate in ("Maximum Number of Iterations", "MaximumNumberOfIterations", "Max Iterations"):
            try:
                record("analysis_settings_prop_" + candidate, clean(settings.GetPropertyValue(candidate)))
            except Exception:
                pass
    except Exception as exc:
        record("analysis_settings_probe", "ERR " + repr(exc))

    record("topo_children_before_solve", " || ".join(children_info(topo)))
    record("topo_children_before_solve_detail", " || ".join(children_info_recursive(topo)))
    save()

    # ---------------- solve topology ----------------
    t0 = time.time()
    solved = False
    driver = ""
    try:
        topo.Solution.Solve(True)
        driver = "topo.Solution.Solve(True)"
    except Exception as exc:
        record("topo_solve_solution_err", repr(exc))
    if state_of(topo.Solution) != "Solved":
        try:
            topo.Solve(True)
            driver = driver + "+topo.Solve(True)"
        except Exception as exc:
            record("topo_solve_topo_err", repr(exc))
    if state_of(topo.Solution) != "Solved":
        try:
            model.Solve(True)
            driver = driver + "+model.Solve(True)"
        except Exception as exc:
            record("topo_solve_model_err", repr(exc))
    record("topo_solve_wall_s", str(round(time.time() - t0, 3)))
    record("topo_solve_driver", driver)
    record("topo_solve_state", "topo=" + state_of(topo) + "|solution=" + state_of(topo.Solution) + "|static=" + state_of(static))
    record("analyses_after_topo_solve", analysis_list(model))
    record("topo_children_after_solve", " || ".join(children_info(topo)))
    record("topo_children_after_solve_detail", " || ".join(children_info_recursive(topo)))
    save()

    # ---------------- topology density result ----------------
    density = None
    try:
        for child in topo.Solution.Children:
            if "TopologyDensity" == kind_of(child):
                density = child
        record("density_existing_before_add", str(density is not None))
        if density is None:
            density = topo.Solution.AddTopologyDensity()
            record("density_added", kind_of(density) + "|" + clean(getattr(density, "Name", "")))
        record("density_dir_filtered", dir_names(density, "Export|Stl|STL|Smooth|Volume|Mass|Density|Iteration|Maximum|Minimum|Threshold|Scoping|Evaluate"))
        try:
            density.EvaluateAllResults()
            record("density_evaluate", "OK")
        except Exception as exc:
            record("density_evaluate", "ERR " + repr(exc))
        density_props = [
            "OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass",
            "PercentVolumeOfOriginal", "PercentMassOfOriginal", "IterationNumber",
            "Minimum", "Maximum", "RetainedThreshold", "ScopingMethod",
            "ShowOptimizedRegion", "ExclusionsParticipation", "ObjectState",
        ]
        record("density_result", json.dumps(describe(density, density_props), sort_keys=True))
        record("topo_children_after_density", " || ".join(children_info(topo)))
        record("topo_children_after_density_detail", " || ".join(children_info_recursive(topo)))
    except Exception as exc:
        record("density_probe", "ERR " + repr(exc))
        save()

    # ---------------- smoothing ----------------
    if DO_SMOOTHING and density is not None:
        try:
            smooth = density.AddSmoothing()
            record("smoothing_kind", kind_of(smooth) + "|" + clean(getattr(smooth, "Name", "")))
            record("smoothing_defaults", json.dumps(describe(smooth, ["MoveLimit", "FileName", "ExportModel", "Suppressed", "ObjectState", "LengthUnits", "Statistics"]), sort_keys=True))
            smooth.ExportModel = True
            smooth.FileName = os.path.join(RD, "topology_smoothing.stl")
            smooth.Evaluate()
            record("smoothing_evaluate", "OK|export_model=" + clean(smooth.ExportModel) + "|file_name=" + clean(smooth.FileName))
            for candidate in ("topology_smoothing.stl",):
                path = os.path.join(RD, candidate)
                record("smoothing_file_exists", candidate + "=" + str(os.path.isfile(path)) + "|size=" + str(os.path.getsize(path) if os.path.isfile(path) else -1))
            record("smoothing_state", state_of(smooth))
        except Exception as exc:
            record("smoothing_probe", "ERR " + repr(exc))
        save()

    # ---------------- STL / export API discovery ----------------
    if DO_EXPORT_STL and density is not None:
        try:
            record("density_has_ExportStl", str(hasattr(density, "ExportStl")))
            if hasattr(density, "ExportStl"):
                density.ExportStl(os.path.join(RD, "topology_density.stl"), None)
                record("density_export_stl", "OK")
        except Exception as exc:
            record("density_export_stl", "ERR " + repr(exc))
        try:
            path = os.path.join(RD, "topology_density.stl")
            record("density_export_exists", str(os.path.isfile(path)) + "|size=" + str(os.path.getsize(path) if os.path.isfile(path) else -1))
        except Exception:
            pass
        try:
            record("solution_ExportTopologyFile", clean(topo.Solution.ExportTopologyFile))
        except Exception as exc:
            record("solution_ExportTopologyFile", "ERR " + repr(exc))
        try:
            record("solution_TopologyResult", clean(topo.Solution.TopologyResult))
        except Exception as exc:
            record("solution_TopologyResult", "ERR " + repr(exc))
        try:
            stl_obj = model.AddSTL()
            record("model_AddSTL", kind_of(stl_obj) + "|" + clean(getattr(stl_obj, "Name", "")))
            stl_obj.Delete()
        except Exception as exc:
            record("model_AddSTL", "ERR " + repr(exc))
        save()

    record("setup_complete", "1" if state_of(topo.Solution) == "Solved" else "0")
    record("finished", "end")
    save()


def children_info_recursive(obj, depth=0):
    rows = []
    if depth > 2:
        return rows
    try:
        children = list(obj.Children)
    except Exception:
        return rows
    for child in children:
        row = ("  " * depth) + kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child)
        for key in ("BoundaryCondition", "OptimizationType", "PercentageToRetain", "MinSize", "MaxSize", "Minimum", "Maximum", "IterationNumber", "OriginalVolume", "FinalVolume"):
            try:
                row += "|" + key + "=" + clean(getattr(child, key))
            except Exception:
                pass
        rows.append(row)
        rows.extend(children_info_recursive(child, depth + 1))
    return rows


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
        fh = open(ERROR_PATH, "wb")
        fh.write((repr(exc) + "\n" + traceback.format_exc()).encode("utf-8"))
        fh.close()
    except Exception:
        pass
    status = "FAIL"

fh = open(STATUS_PATH, "wb")
fh.write(status.encode("ascii"))
fh.close()
'''

MECH_READBACK = r'''"""Topology optimization readback after Workbench update (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"@ROUND_DIR@")
OUT = {}


def clean(value):
    try:
        text = unicode(value)
    except Exception:
        text = repr(value)
    return text.replace(u"\x00", u"").strip()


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
    path = os.path.join(RD, name)
    fh = open(path, "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def describe(obj, keys):
    out = {}
    for key in keys:
        try:
            out[key] = clean(getattr(obj, key))
        except Exception as exc:
            out[key] = "ERR " + repr(exc)
    return out


def main():
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = str(len(analyses))
    static = None
    topo = None
    for analysis in analyses:
        prefix = clean(getattr(analysis, "AnalysisType", "")).lower() or kind_of(analysis).lower()
        OUT[prefix + "_analysis_name"] = clean(analysis.Name)
        OUT[prefix + "_analysis_type"] = clean(getattr(analysis, "AnalysisType", ""))
        OUT[prefix + "_analysis_state"] = state_of(analysis)
        OUT[prefix + "_solution_state"] = state_of(analysis.Solution)
        children = []
        for child in analysis.Children:
            children.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child))
        OUT[prefix + "_children"] = " || ".join(children)
        if clean(getattr(analysis, "AnalysisType", "")) == "Static":
            static = analysis
        if "topology" in prefix or "topology" in clean(analysis.Name).lower() or "topo" in prefix:
            topo = analysis
        # inspect any OptimizationRegion child on any analysis
        for child in analysis.Children:
            if "OptimizationRegion" in kind_of(child):
                OUT[prefix + "_optimization_region"] = json.dumps(describe(child, [
                    "BoundaryCondition", "OptimizationType", "ExclusionScopingMethod",
                    "ObjectState"]), sort_keys=True)

    if static is not None:
        for child in static.Solution.Children:
            if kind_of(child) in ("TotalDeformation", "EquivalentStress", "ForceReaction"):
                OUT["static_result_" + kind_of(child)] = describe(child, ["Maximum", "Minimum", "Total"])
                try:
                    OUT["static_result_" + kind_of(child) + "_prop_max"] = clean(child.GetPropertyValue("Maximum"))
                except Exception:
                    pass

    if topo is None:
        # fallback: find analysis whose Solution has TopologyDensity child
        for analysis in analyses:
            try:
                for child in analysis.Solution.Children:
                    if "TopologyDensity" in kind_of(child):
                        topo = analysis
            except Exception:
                pass
    OUT["topo_found"] = str(topo is not None)
    if topo is not None:
        OUT["topo_analysis_state"] = state_of(topo)
        OUT["topo_solution_state"] = state_of(topo.Solution)
        density = None
        sol_rows = []
        for child in topo.Solution.Children:
            sol_rows.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child))
            if kind_of(child) == "TopologyDensity":
                density = child
        OUT["topo_solution_children"] = " || ".join(sol_rows)
        if density is not None:
            props = [
                "OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass",
                "PercentVolumeOfOriginal", "PercentMassOfOriginal", "IterationNumber",
                "Minimum", "Maximum", "RetainedThreshold", "ScopingMethod",
                "ShowOptimizedRegion", "ExclusionsParticipation", "ObjectState",
            ]
            OUT["topology_density"] = json.dumps(describe(density, props), sort_keys=True)
        else:
            OUT["topology_density"] = "MISSING"
        topo_children = []
        for child in topo.Children:
            topo_children.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child))
        OUT["topo_children"] = " || ".join(topo_children)
        # try adding density after reopen if missing
        if density is None:
            try:
                density = topo.Solution.AddTopologyDensity()
                OUT["topology_density_added_on_readback"] = "OK"
                props = [
                    "OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass",
                    "PercentVolumeOfOriginal", "PercentMassOfOriginal", "IterationNumber",
                    "Minimum", "Maximum", "RetainedThreshold", "ObjectState",
                ]
                OUT["topology_density"] = json.dumps(describe(density, props), sort_keys=True)
            except Exception as exc:
                OUT["topology_density_added_on_readback"] = "ERR " + repr(exc)

    mesh = model.Mesh
    OUT["mesh_element_size"] = clean(mesh.ElementSize)
    OUT["mesh_use_adaptive_sizing"] = clean(mesh.UseAdaptiveSizing)

    if "error" not in OUT:
        if topo is None or state_of(topo) != "Solved" or state_of(topo.Solution) != "Solved":
            OUT["error"] = "topology analysis not Solved"
        elif "MISSING" == OUT.get("topology_density"):
            OUT["error"] = "topology density result missing"


try:
    main()
    if OUT.get("error"):
        OUT["readback_status"] = "FAIL"
    else:
        OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


def main() -> int:
    if RUN_DIR.exists():
        raise SystemExit(f"run dir exists: {RUN_DIR}")
    result = run_workbench_mechanical_batch(
        RUN_DIR,
        template="Static Structural",
        geometry_file=GEOM,
        mech_setup_script=MECH_SETUP,
        mech_readback_script=MECH_READBACK,
        timeout_s=2400,
        setup_timeout_s=1800,
        finalize_update=True,
    )
    print(result.to_json())
    for name in ("journal_log.txt", "results.json", "results_after_update.json", "mech_status.txt", "mechanical_error.txt", "FAILED"):
        p = RUN_DIR / name
        if p.is_file():
            print("=====", name, "=====")
            print(p.read_text(encoding="utf-8", errors="replace")[:12000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
