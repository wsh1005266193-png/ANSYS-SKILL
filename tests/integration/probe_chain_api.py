"""One-off live API probe: can Mechanical host Static -> Modal -> Random Vibration?

Setup-only, through the shared serialized Workbench runner (no direct launch).
Writes probe_results.json into the fresh run directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch  # noqa: E402

GEOM = REPO / "cases" / "_benchmarks" / "cantilever_static" / "input" / "Cantilever.stp"
RUN = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\probes\chain_api_probe_r01")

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


def write_out():
    fh = open(os.path.join(RD, "probe_results.json"), "wb")
    try:
        fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def children_info(analysis):
    rows = []
    for child in analysis.Children:
        rows.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")))
    return rows


def find_ic(analysis):
    for child in analysis.Children:
        if kind_of(child) == "InitialCondition":
            return child
    return None


try:
    model = ExtAPI.DataModel.Project.Model
    before = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["before"] = [
        kind_of(a) + "|" + clean(getattr(a, "Name", "")) + "|" + clean(getattr(a, "AnalysisType", ""))
        for a in before
    ]
    rv = None
    for a in before:
        if clean(getattr(a, "AnalysisType", "")) == "Spectrum":
            rv = a
    if rv is None:
        raise Exception("no Spectrum analysis in Random Vibration template")
    OUT["rv_name"] = clean(rv.Name)

    try:
        static = model.AddStaticStructuralAnalysis()
        OUT["static_created"] = kind_of(static) + "|" + clean(getattr(static, "AnalysisType", ""))
    except Exception as exc:
        static = None
        OUT["static_create_error"] = repr(exc)

    try:
        modal = model.AddModalAnalysis()
        OUT["modal_created"] = kind_of(modal) + "|" + clean(getattr(modal, "AnalysisType", ""))
    except Exception as exc:
        modal = None
        OUT["modal_create_error"] = repr(exc)

    after = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["after"] = [
        kind_of(a) + "|" + clean(getattr(a, "Name", "")) + "|" + clean(getattr(a, "AnalysisType", ""))
        for a in after
    ]
    OUT["rv_children"] = children_info(rv)

    for label, obj in (("modal", modal), ("static", static), ("rv", rv)):
        if obj is None:
            continue
        OUT[label + "_children"] = children_info(obj)
        names = []
        for name in dir(obj):
            low = name.lower()
            if ("initial" in low) or ("prestress" in low) or ("prestress" in low):
                names.append(name)
        OUT[label + "_init_api"] = "|".join(names)

    rv_ic = find_ic(rv)
    modal_ic = find_ic(modal) if modal is not None else None
    OUT["rv_ic_found"] = rv_ic is not None
    OUT["modal_ic_found"] = modal_ic is not None
    if modal_ic is not None and static is not None:
        for prop in ("PreStressEnvironmentModalIC", "PreStressICEnvironment", "InitialEnvironment"):
            try:
                setattr(modal_ic, prop, static)
                back = getattr(modal_ic, prop)
                OUT["link_static_modal_" + prop] = (
                    "OK|" + kind_of(back) + "|" + clean(getattr(back, "Name", back))
                )
            except Exception as exc:
                OUT["link_static_modal_" + prop] = "ERR|" + repr(exc)
        OUT["modal_children_after_static_link"] = children_info(modal)
    if rv_ic is not None and modal is not None:
        try:
            rv_ic.ModalEnvironmentPSDIC = modal
            back = rv_ic.ModalEnvironmentPSDIC
            OUT["link_modal_rv"] = "OK|" + kind_of(back) + "|" + clean(getattr(back, "Name", back))
        except Exception as exc:
            OUT["link_modal_rv"] = "ERR|" + repr(exc)

    write_out()
    open(os.path.join(RD, "probe_status.txt"), "w").write("OK")
except Exception as exc:
    try:
        OUT["fatal"] = repr(exc)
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
        print(p.read_text(encoding="utf-8", errors="replace")[:6000])
