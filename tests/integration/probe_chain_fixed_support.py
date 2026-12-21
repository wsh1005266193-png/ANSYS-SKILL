"""Probe: where should FixedSupport / PSD BoundaryCondition live in the
Static -> Prestressed Modal -> Random Vibration chain on v252?

Setup-only, through the shared serialized Workbench runner.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch  # noqa: E402

GEOM = REPO / "cases" / "_benchmarks" / "cantilever_static" / "input" / "Cantilever.stp"
RUN = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\chain_fixed_probe_r01")

SCRIPT = r'''# -*- coding: utf-8 -*-
import json
import os

RD = r"@ROUND_DIR@"
OUT = {}


def clean(value):
    try:
        return unicode(value)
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


def write_out():
    fh = open(os.path.join(RD, "probe_results.json"), "wb")
    try:
        fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
    selection.Ids = [int(item) for item in ids]
    return selection


def find_ic(analysis):
    for child in analysis.Children:
        if kind_of(child) == "InitialCondition":
            return child
    return None


def set_discrete(variable, quantities):
    try:
        variable.DefinitionType = VariableDefinitionType.Discrete
    except Exception:
        pass
    variable.DiscreteValues = list(quantities)
    return list(variable.DiscreteValues)


def set_psd_table(psd):
    field = psd.LoadData
    variables = list(field.Inputs)
    freqs = [20.0, 20000.0]
    levels = [0.01, 0.01]
    fq = [Quantity(float(f), "Hz") for f in freqs]
    set_discrete(variables[0], fq)
    used = None
    last = None
    for unit in ("gravity gravity Hz^-1", "gravity^2/Hz", "g^2/Hz", "g*g/Hz"):
        try:
            set_discrete(field.Output, [Quantity(float(l), unit) for l in levels])
            used = unit
            break
        except Exception as exc:
            last = exc
    return used or ("ERR " + repr(last))


def describe(name, analysis):
    rows = []
    for child in analysis.Children:
        rows.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child))
    OUT[name + "_children"] = rows
    OUT[name + "_state"] = state_of(analysis)


try:
    model = ExtAPI.DataModel.Project.Model
    before = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    rv = [a for a in before if clean(getattr(a, "AnalysisType", "")) == "Spectrum"][0]
    static = model.AddStaticStructuralAnalysis()
    modal = model.AddModalAnalysis()
    OUT["analyses"] = [
        clean(getattr(a, "Name", "")) + "|" + clean(getattr(a, "AnalysisType", "")) + "|" + state_of(a)
        for a in model.GetChildren(DataModelObjectCategory.Analysis, True)
    ]

    modal_ic = find_ic(modal)
    modal_ic.PreStressEnvironmentModalIC = static
    rv_ic = find_ic(rv)
    rv_ic.ModalEnvironmentPSDIC = modal

    # suppress non-active bodies
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    for index in range(len(bodies)):
        if index != 1:
            bodies[index].Suppressed = True

    FIXED_IDS = [368]

    fs = static.AddFixedSupport()
    fs.Location = make_selection(FIXED_IDS)
    OUT["static_fixed"] = state_of(fs)

    mf = None
    rf = None
    try:
        mf = modal.AddFixedSupport()
        OUT["modal_fixed_created"] = kind_of(mf) + "|" + clean(mf.Name)
        mf.Location = make_selection(FIXED_IDS)
        OUT["modal_fixed_state"] = state_of(mf)
        try:
            OUT["modal_fixed_location_ids"] = [int(x) for x in mf.Location.Ids]
        except Exception as exc:
            OUT["modal_fixed_location_ids"] = "ERR " + repr(exc)
        try:
            OUT["modal_fixed_location_entities"] = len(list(mf.Location.Entities))
        except Exception as exc:
            OUT["modal_fixed_location_entities"] = "ERR " + repr(exc)
    except Exception as exc:
        OUT["modal_fixed_error"] = repr(exc)

    try:
        rf = rv.AddFixedSupport()
        OUT["rv_fixed_created"] = kind_of(rf) + "|" + clean(rf.Name)
        rf.Location = make_selection(FIXED_IDS)
        OUT["rv_fixed_state"] = state_of(rf)
    except Exception as exc:
        OUT["rv_fixed_error"] = repr(exc)

    psd = rv.AddPSDGAcceleration()
    OUT["psd_created"] = kind_of(psd) + "|" + clean(psd.Name)
    try:
        psd.Direction = NormalOrientationType.YAxis
    except Exception as exc:
        OUT["psd_direction_error"] = repr(exc)
    OUT["psd_unit"] = set_psd_table(psd)
    OUT["psd_state_before_bc"] = state_of(psd)

    # Try each possible fixed support as the PSD BoundaryCondition and record the result.
    candidates = [("static_fixed", fs), ("modal_fixed", mf), ("rv_fixed", rf)]
    for label, obj in candidates:
        if obj is None:
            OUT["psd_bc_" + label] = "NO_OBJECT"
            continue
        try:
            psd.BoundaryCondition = obj
            OUT["psd_bc_" + label + "_state"] = state_of(psd)
            try:
                OUT["psd_bc_" + label + "_name"] = clean(psd.BoundaryCondition.Name)
            except Exception as exc:
                OUT["psd_bc_" + label + "_name"] = "ERR " + repr(exc)
        except Exception as exc:
            OUT["psd_bc_" + label] = "ERR " + repr(exc)

    describe("static", static)
    describe("modal", modal)
    describe("rv", rv)
    write_out()
    open(os.path.join(RD, "probe_status.txt"), "w").write("OK")
except Exception as exc:
    OUT["fatal"] = repr(exc)
    try:
        write_out()
    except Exception:
        pass
    open(os.path.join(RD, "probe_status.txt"), "w").write("FAIL " + repr(exc))
'''

res = run_workbench_mechanical_batch(
    RUN,
    template="Random Vibration",
    geometry_file=GEOM,
    mech_setup_script=SCRIPT,
    finalize_update=False,
    timeout_s=480,
    setup_timeout_s=240,
)
print("returncode", res.returncode, "done", res.done, "failed", res.failed_marker, "duration_s", res.duration_s)
for name in ("probe_status.txt", "probe_results.json", "mechanical_error.txt", "mech_status.txt", "FAILED"):
    p = RUN / name
    if p.is_file():
        print("=====", name, "=====")
        print(p.read_text(encoding="utf-8", errors="replace")[:8000])
