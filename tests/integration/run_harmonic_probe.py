"""Live harmonic-response probe driver for the controlled cantilever fixture.

All ANSYS launches go through ``run_workbench_mechanical_batch`` so they share
the single-host solver lease.  Run directories must be fresh ASCII paths under
``G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//phase1_harmonic_probe``.

Usage:
    python tests/integration/run_harmonic_probe.py --mode probe --run-id probe01
    python tests/integration/run_harmonic_probe.py --mode solve --run-id solve01
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch  # noqa: E402

FIXTURE_DIR = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase1_harmonic_probe")
GEOMETRY = FIXTURE_DIR / "input" / "Cantilever.stp"
RUN_ROOT = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/phase1_harmonic_probe")


API_PROBE_SCRIPT = r'''"""Setup-only live probe: Harmonic Response template and API surface."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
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


def members(obj, needles):
    rows = []
    try:
        names = dir(obj)
    except Exception as exc:
        return ["DIR_ERR:" + repr(exc)]
    for name in names:
        low = name.lower()
        if not needles or any(needle in low for needle in needles):
            rows.append(name)
    return rows


def safe_value(obj, name):
    try:
        return clean(getattr(obj, name))
    except Exception as exc:
        return "ERR:" + repr(exc)


def analyses():
    return list(ExtAPI.DataModel.Project.Model.GetChildren(DataModelObjectCategory.Analysis, True))


def describe_analysis(prefix, analysis):
    OUT[prefix + "_name"] = clean(analysis.Name)
    OUT[prefix + "_type"] = clean(getattr(analysis, "AnalysisType", ""))
    OUT[prefix + "_kind"] = kind_of(analysis)
    OUT[prefix + "_state"] = safe_value(analysis, "ObjectState")
    OUT[prefix + "_children"] = "|".join(
        kind_of(c) + ":" + clean(getattr(c, "Name", "")) for c in analysis.Children
    )
    OUT[prefix + "_api_members"] = "|".join(
        members(analysis, ["harmonic", "force", "pressure", "initial", "modal", "response", "add"])
    )
    try:
        settings = analysis.AnalysisSettings
        OUT[prefix + "_settings_kind"] = kind_of(settings)
        OUT[prefix + "_settings_members"] = "|".join(members(settings, []))
        for prop in (
            "NumberOfPoints",
            "FrequencyRange",
            "RangeMinimum",
            "RangeMaximum",
            "SolutionIntervals",
            "ClusterResults",
            "StoreResultsAtAllFrequencies",
            "DampingRatio",
            "DampingStiffness",
            "StiffnessCoefficient",
            "MassCoefficient",
            "ConstantDampingValue",
            "DampingRatioValue",
            "MaximumModesToFind",
            "LimitSearchToRange",
            "IncludeResidualVector",
            "CalculateFrequencies",
            "FrequencySpacing",
            "ModalFrequencyRange",
            "ConstantDampingType",
            "ConstantDampingRatio",
            "HarmonicResponseDampingType",
            "HarmonicResponseConstantDampingValue",
            "HarmonicResponseDampingRatio",
        ):
            if hasattr(settings, prop):
                OUT[prefix + "_settings_" + prop] = safe_value(settings, prop)
    except Exception as exc:
        OUT[prefix + "_settings_error"] = repr(exc)
    try:
        solution = analysis.Solution
        OUT[prefix + "_solution_kind"] = kind_of(solution)
        OUT[prefix + "_solution_state"] = safe_value(solution, "ObjectState")
        OUT[prefix + "_solution_children"] = "|".join(
            kind_of(c) + ":" + clean(getattr(c, "Name", "")) for c in solution.Children
        )
        OUT[prefix + "_solution_api_members"] = "|".join(
            members(solution, ["harmonic", "frequency", "response", "deformation", "stress", "add"])
        )
    except Exception as exc:
        OUT[prefix + "_solution_error"] = repr(exc)


def find_initial_condition(analysis):
    for child in analysis.Children:
        if kind_of(child) == "InitialCondition":
            return child
    return None


try:
    model = ExtAPI.DataModel.Project.Model
    initial = analyses()
    OUT["template_analysis_count"] = str(len(initial))
    OUT["template_analyses"] = "|".join(
        kind_of(a) + ":" + clean(a.Name) + ":" + clean(getattr(a, "AnalysisType", "")) for a in initial
    )
    for index, analysis in enumerate(initial):
        describe_analysis("initial_%d" % index, analysis)

    harmonic = None
    for analysis in initial:
        text = (clean(getattr(analysis, "AnalysisType", "")) + " " + kind_of(analysis) + " " + clean(analysis.Name)).lower()
        if "harmonic" in text:
            harmonic = analysis
            break
    if harmonic is None:
        try:
            created = model.AddHarmonicResponseAnalysis()
            OUT["harmonic_create"] = "OK:" + kind_of(created) + ":" + clean(getattr(created, "AnalysisType", "")) + ":" + clean(created.Name)
            harmonic = created
        except Exception as exc:
            OUT["harmonic_create"] = "ERR:" + repr(exc)
    else:
        OUT["harmonic_create"] = "from_template"

    modal = None
    try:
        modal = model.AddModalAnalysis()
        OUT["modal_create"] = "OK:" + kind_of(modal) + ":" + clean(getattr(modal, "AnalysisType", "")) + ":" + clean(modal.Name)
    except Exception as exc:
        OUT["modal_create"] = "ERR:" + repr(exc)
        for analysis in analyses():
            if clean(getattr(analysis, "AnalysisType", "")) == "Modal":
                modal = analysis

    after = analyses()
    OUT["after_analyses"] = "|".join(
        kind_of(a) + ":" + clean(a.Name) + ":" + clean(getattr(a, "AnalysisType", "")) for a in after
    )

    if modal is not None:
        describe_analysis("modal", modal)
        try:
            settings = modal.AnalysisSettings
            for prop in ("MaximumModesToFind", "LimitSearchToRange", "IncludeResidualVector", "DampingRatio"):
                if hasattr(settings, prop):
                    OUT["modal_settings_" + prop] = safe_value(settings, prop)
        except Exception as exc:
            OUT["modal_settings_error"] = repr(exc)

    if harmonic is not None:
        describe_analysis("harmonic", harmonic)
        ic = find_initial_condition(harmonic)
        OUT["harmonic_ic_found"] = "1" if ic is not None else "0"
        if ic is not None:
            OUT["harmonic_ic_name"] = clean(ic.Name)
            OUT["harmonic_ic_kind"] = kind_of(ic)
            OUT["harmonic_ic_members"] = "|".join(
                members(ic, ["modal", "harmonic", "prestress", "environment", "initial"])
            )
            if modal is not None:
                for prop in ("ModalEnvironmentHarmonicIC", "PreStressEnvironmentHarmonicIC"):
                    try:
                        before = getattr(ic, prop)
                        OUT["harmonic_ic_before_" + prop] = (
                            "None" if before is None else kind_of(before) + ":" + clean(getattr(before, "Name", ""))
                        )
                    except Exception as exc:
                        OUT["harmonic_ic_before_" + prop] = "ERR:" + repr(exc)
                try:
                    ic.ModalEnvironmentHarmonicIC = modal
                    linked = ic.ModalEnvironmentHarmonicIC
                    OUT["link_modal_harmonic"] = (
                        "OK:" + kind_of(linked) + ":" + clean(getattr(linked, "Name", ""))
                        + ":" + clean(getattr(linked, "AnalysisType", ""))
                    ) if linked is not None else "OK:None"
                except Exception as exc:
                    OUT["link_modal_harmonic"] = "ERR:" + repr(exc)
                OUT["harmonic_ic_after"] = "|".join(
                    kind_of(c) + ":" + clean(getattr(c, "Name", "")) for c in harmonic.Children
                )

        # Probe force / pressure excitation APIs on the harmonic analysis.
        try:
            force = harmonic.AddForce()
            OUT["force_kind"] = kind_of(force)
            OUT["force_members"] = "|".join(members(force, []))
            for prop in ("Magnitude", "PhaseAngle", "Phase", "DefineBy", "Location", "Orientation", "Frequency"):
                if hasattr(force, prop):
                    OUT["force_default_" + prop] = safe_value(force, prop)
            for prop in ("Magnitude",):
                try:
                    setattr(force, prop, Quantity(100.0, "N"))
                    OUT["force_set_" + prop] = "OK:" + safe_value(force, prop)
                except Exception as exc:
                    OUT["force_set_" + prop] = "ERR:" + repr(exc)
            for prop in ("PhaseAngle", "Phase"):
                try:
                    setattr(force, prop, 30.0)
                    OUT["force_set_" + prop] = "OK:" + safe_value(force, prop)
                except Exception as exc:
                    OUT["force_set_" + prop] = "ERR:" + repr(exc)
            OUT["force_state"] = safe_value(force, "ObjectState")
        except Exception as exc:
            OUT["force_error"] = repr(exc)

        try:
            pressure = harmonic.AddPressure()
            OUT["pressure_kind"] = kind_of(pressure)
            OUT["pressure_members"] = "|".join(members(pressure, []))
            for prop in ("Magnitude", "PhaseAngle", "Phase", "DefineBy", "Location"):
                if hasattr(pressure, prop):
                    OUT["pressure_default_" + prop] = safe_value(pressure, prop)
            try:
                pressure.Magnitude = Quantity(1000.0, "Pa")
                OUT["pressure_set_Magnitude"] = "OK:" + safe_value(pressure, "Magnitude")
            except Exception as exc:
                OUT["pressure_set_Magnitude"] = "ERR:" + repr(exc)
            for prop in ("PhaseAngle", "Phase"):
                try:
                    setattr(pressure, prop, 45.0)
                    OUT["pressure_set_" + prop] = "OK:" + safe_value(pressure, prop)
                except Exception as exc:
                    OUT["pressure_set_" + prop] = "ERR:" + repr(exc)
            OUT["pressure_state"] = safe_value(pressure, "ObjectState")
        except Exception as exc:
            OUT["pressure_error"] = repr(exc)

        # Probe result-object APIs on the harmonic solution.
        try:
            solution = harmonic.Solution
            for label, adder in (
                ("directional_deformation", "AddDirectionalDeformation"),
                ("equivalent_stress", "AddEquivalentStress"),
                ("total_deformation", "AddTotalDeformation"),
            ):
                try:
                    obj = getattr(solution, adder)()
                    OUT["result_" + label + "_kind"] = kind_of(obj)
                    OUT["result_" + label + "_members"] = "|".join(
                        members(obj, ["frequency", "harmonic", "phase", "amplitude", "maximum", "minimum", "scale", "result"])
                    )
                    for prop in ("Maximum", "Minimum", "Frequency", "FrequencyResponse", "PhaseAngle", "Amplitude"):
                        if hasattr(obj, prop):
                            OUT["result_" + label + "_" + prop] = safe_value(obj, prop)
                except Exception as exc:
                    OUT["result_" + label + "_error"] = repr(exc)
        except Exception as exc:
            OUT["result_error"] = repr(exc)

    write_out()
    for marker_name, marker_text in (("probe_status.txt", "OK"), ("mech_status.txt", "OK")):
        fh = open(os.path.join(RD, marker_name), "wb")
        try:
            fh.write(marker_text)
        finally:
            fh.close()
except Exception as exc:
    try:
        OUT["fatal"] = repr(exc)
        OUT["fatal_traceback"] = traceback.format_exc()
        write_out()
    except Exception:
        pass
    for marker_name, marker_text in (
        ("probe_status.txt", "FAIL " + repr(exc)),
        ("mech_status.txt", "FAIL " + repr(exc)),
    ):
        fh = open(os.path.join(RD, marker_name), "wb")
        try:
            fh.write(marker_text)
        finally:
            fh.close()
'''

PROBE2_SCRIPT = r'''"""Setup-only live probe #2: write-path checks for settings/loads/results."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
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


def attempt(label, fn):
    try:
        value = fn()
        OUT[label] = "OK:" + clean(value)
    except Exception as exc:
        OUT[label] = "ERR:" + repr(exc)


def read_prop(obj, label, name):
    try:
        OUT[label + "=" + name] = clean(getattr(obj, name))
    except Exception as exc:
        OUT[label + "=" + name] = "ERR:" + repr(exc)


def find_child(analysis, kind_name):
    for child in analysis.Children:
        if kind_of(child) == kind_name:
            return child
    return None


try:
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    harmonic = None
    for item in analyses:
        if clean(getattr(item, "AnalysisType", "")) == "Harmonic":
            harmonic = item
    if harmonic is None:
        raise Exception("Harmonic Response template has no Harmonic analysis")
    modal = model.AddModalAnalysis()
    ic = find_child(harmonic, "InitialCondition")
    ic.ModalEnvironmentHarmonicIC = modal
    OUT["link_modal_harmonic"] = clean(ic.ModalEnvironmentHarmonicIC.Name)

    settings = harmonic.AnalysisSettings
    for name in (
        "DampingDefineBy",
        "ConstantDamping",
        "ConstantDampingRatio",
        "DampingRatio",
        "StructuralDampingCoefficient",
        "NumericalDamping",
        "NumericalDampingValue",
        "RangeMinimum",
        "RangeMaximum",
        "SolutionIntervals",
        "ClusterResults",
        "FrequencySpacing",
        "UserDefinedFrequencies",
        "MaximumModesToFind",
        "LimitSearchToRange",
        "IncludeResidualVector",
        "StoreResultsAtAllFrequencies",
        "ModalNumberOfPoints",
        "NumLoadVectors",
    ):
        read_prop(settings, "settings_before", name)

    attempt("set_RangeMinimum", lambda: setattr(settings, "RangeMinimum", Quantity(50.0, "Hz")))
    read_prop(settings, "settings_after", "RangeMinimum")
    attempt("set_RangeMaximum", lambda: setattr(settings, "RangeMaximum", Quantity(2000.0, "Hz")))
    read_prop(settings, "settings_after", "RangeMaximum")
    attempt("set_SolutionIntervals", lambda: setattr(settings, "SolutionIntervals", 20))
    read_prop(settings, "settings_after", "SolutionIntervals")
    attempt("set_ClusterResults", lambda: setattr(settings, "ClusterResults", False))
    attempt("set_DampingRatio", lambda: setattr(settings, "DampingRatio", 0.02))
    read_prop(settings, "settings_after", "DampingRatio")
    attempt("set_ConstantDampingRatio", lambda: setattr(settings, "ConstantDampingRatio", 0.02))
    read_prop(settings, "settings_after", "ConstantDampingRatio")
    attempt("set_ConstantDamping", lambda: setattr(settings, "ConstantDamping", 0.02))
    read_prop(settings, "settings_after", "ConstantDamping")
    attempt("set_DampingDefineBy_read", lambda: getattr(settings, "DampingDefineBy"))
    OUT["settings_after_all"] = "|".join(
        name + "=" + clean(getattr(settings, name))
        for name in (
            "DampingDefineBy",
            "ConstantDamping",
            "ConstantDampingRatio",
            "DampingRatio",
            "RangeMinimum",
            "RangeMaximum",
            "SolutionIntervals",
        )
        if hasattr(settings, name)
    )

    try:
        force = harmonic.AddForce()
        OUT["force_defineby_default"] = clean(force.DefineBy)
        for name in ("XComponent", "YComponent", "ZComponent", "Magnitude", "MagnitudeImag", "PhaseAngle", "XPhaseAngle"):
            read_prop(force, "force_default", name)
        try:
            OUT["LoadDefineBy_members"] = "|".join(
                [x for x in dir(LoadDefineBy) if not x.startswith("_")]
            )
        except Exception as exc:
            OUT["LoadDefineBy_members"] = "ERR:" + repr(exc)
        attempt("force_set_XComponent_quantity", lambda: setattr(force, "XComponent", Quantity(10.0, "N")))
        read_prop(force, "force_after", "XComponent")
        attempt(
            "force_set_XComponent_discrete",
            lambda: setattr(force.XComponent.Output, "DiscreteValues", [Quantity(10.0, "N")]),
        )
        read_prop(force, "force_after", "XComponent")
        attempt("force_set_XPhaseAngle_quantity", lambda: setattr(force, "XPhaseAngle", Quantity(30.0, "deg")))
        read_prop(force, "force_after", "XPhaseAngle")
        attempt("force_set_XPhaseAngle_float", lambda: setattr(force, "XPhaseAngle", 30.0))
        read_prop(force, "force_after", "XPhaseAngle")
        attempt("force_set_MagnitudeImag", lambda: setattr(force, "MagnitudeImag", Quantity(5.0, "N")))
        read_prop(force, "force_after", "MagnitudeImag")
        attempt("force_set_PhaseAngle_quantity", lambda: setattr(force, "PhaseAngle", Quantity(30.0, "deg")))
        read_prop(force, "force_after", "PhaseAngle")
        attempt("force_set_DefineBy_components", lambda: setattr(force, "DefineBy", LoadDefineBy.Components))
        read_prop(force, "force_after", "DefineBy")
        attempt("force_set_Magnitude_after_defineby", lambda: setattr(force, "Magnitude", Quantity(12.0, "N")))
        read_prop(force, "force_after", "Magnitude")
        read_prop(force, "force_after", "XComponent")
        read_prop(force, "force_after", "ObjectState")
    except Exception as exc:
        OUT["force_error"] = repr(exc)

    try:
        pressure = harmonic.AddPressure()
        for name in ("Magnitude", "MagnitudeImag", "PhaseAngle", "DefineBy", "ObjectState"):
            read_prop(pressure, "pressure_default", name)
        attempt("pressure_set_Magnitude", lambda: setattr(pressure, "Magnitude", Quantity(1000.0, "Pa")))
        read_prop(pressure, "pressure_after", "Magnitude")
        attempt("pressure_set_PhaseAngle_quantity", lambda: setattr(pressure, "PhaseAngle", Quantity(30.0, "deg")))
        read_prop(pressure, "pressure_after", "PhaseAngle")
        attempt("pressure_set_PhaseAngle_float", lambda: setattr(pressure, "PhaseAngle", 30.0))
        read_prop(pressure, "pressure_after", "PhaseAngle")
        attempt("pressure_set_MagnitudeImag", lambda: setattr(pressure, "MagnitudeImag", Quantity(10.0, "Pa")))
        read_prop(pressure, "pressure_after", "MagnitudeImag")
        read_prop(pressure, "pressure_after", "ObjectState")
    except Exception as exc:
        OUT["pressure_error"] = repr(exc)

    try:
        solution = harmonic.Solution
        directional = solution.AddDirectionalDeformation()
        attempt("result_set_NormalOrientation", lambda: setattr(directional, "NormalOrientation", NormalOrientationType.YAxis))
        read_prop(directional, "result_after", "NormalOrientation")
        for name in ("Amplitude", "Frequency", "ReportedFrequency", "Maximum", "Minimum", "ScaleFactor"):
            read_prop(directional, "directional_default", name)
        attempt("result_set_Amplitude", lambda: setattr(directional, "Amplitude", True))
        read_prop(directional, "result_after", "Amplitude")
        attempt("result_set_Frequency", lambda: setattr(directional, "Frequency", Quantity(500.0, "Hz")))
        read_prop(directional, "result_after", "Frequency")
        stress = solution.AddEquivalentStress()
        attempt("stress_set_Amplitude", lambda: setattr(stress, "Amplitude", True))
        read_prop(stress, "stress_after", "Amplitude")
        for name in ("Frequency", "ReportedFrequency", "Maximum", "Minimum"):
            read_prop(stress, "stress_default", name)
    except Exception as exc:
        OUT["result_error"] = repr(exc)
except Exception as exc:
    OUT["fatal"] = repr(exc)
    OUT["fatal_traceback"] = traceback.format_exc()

write_out()
with open(os.path.join(RD, "probe_status.txt"), "wb") as fh:
    fh.write("OK" if not OUT.get("fatal") else "FAIL")
with open(os.path.join(RD, "mech_status.txt"), "wb") as fh:
    fh.write("OK")
'''

PROBE3_SCRIPT = r'''"""Setup-only live probe #3: excitation direction and phase write paths."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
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


def attempt(label, fn):
    try:
        value = fn()
        OUT[label] = "OK:" + clean(value)
    except Exception as exc:
        OUT[label] = "ERR:" + repr(exc)


def read_prop(obj, label, name):
    try:
        OUT[label + "=" + name] = clean(getattr(obj, name))
    except Exception as exc:
        OUT[label + "=" + name] = "ERR:" + repr(exc)


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(
        SelectionTypeEnum.GeometryEntities
    )
    selection.Ids = [int(item) for item in ids]
    return selection


def find_child(analysis, kind_name):
    for child in analysis.Children:
        if kind_of(child) == kind_name:
            return child
    return None


try:
    model = ExtAPI.DataModel.Project.Model
    harmonic = None
    for item in model.GetChildren(DataModelObjectCategory.Analysis, True):
        if clean(getattr(item, "AnalysisType", "")) == "Harmonic":
            harmonic = item
    if harmonic is None:
        raise Exception("no Harmonic analysis in template")
    modal = model.AddModalAnalysis()
    ic = find_child(harmonic, "InitialCondition")
    ic.ModalEnvironmentHarmonicIC = modal
    OUT["link_modal_harmonic"] = clean(ic.ModalEnvironmentHarmonicIC.Name)

    force = harmonic.AddForce()
    OUT["force_direction_type"] = kind_of(force.Direction)
    force.Location = make_selection([362])
    attempt("force_set_DefineBy_Components", lambda: setattr(force, "DefineBy", LoadDefineBy.Components))
    OUT["force_defineby"] = clean(force.DefineBy)
    for name in (
        "XComponent",
        "YComponent",
        "ZComponent",
        "XPhaseAngle",
        "YPhaseAngle",
        "ZPhaseAngle",
        "Magnitude",
        "MagnitudeImag",
        "PhaseAngle",
        "Direction",
        "ObjectState",
    ):
        read_prop(force, "force_default", name)
    attempt("force_YComponent_discrete", lambda: setattr(force.YComponent.Output, "DiscreteValues", [Quantity(100.0, "N")]))
    read_prop(force, "force_after", "YComponent")
    read_prop(force, "force_after", "Magnitude")
    attempt("force_YPhaseAngle_discrete", lambda: setattr(force.YPhaseAngle.Output, "DiscreteValues", [Quantity(30.0, "deg")]))
    read_prop(force, "force_after", "YPhaseAngle")
    read_prop(force, "force_after", "PhaseAngle")
    attempt("force_YComponent_discrete_2", lambda: setattr(force.YComponent.Output, "DiscreteValues", [Quantity(100.0, "N")]))
    read_prop(force, "force_after", "YComponent")
    read_prop(force, "force_after", "Magnitude")
    attempt("force_PhaseAngle_quantity", lambda: setattr(force, "PhaseAngle", Quantity(30.0, "deg")))
    read_prop(force, "force_after", "PhaseAngle")
    read_prop(force, "force_after", "ObjectState")

    # Inspect the Direction field type on a Vector-defined force.
    try:
        force2 = harmonic.AddForce()
        force2.Location = make_selection([362])
        attempt("force2_set_DefineBy_Vector", lambda: setattr(force2, "DefineBy", LoadDefineBy.Vector))
        for name in ("Magnitude", "PhaseAngle", "Direction", "ObjectState"):
            read_prop(force2, "force2_default", name)
        attempt("force2_set_Direction_Normal", lambda: setattr(force2, "Direction", DirectionType.Normal))
        read_prop(force2, "force2_after", "Direction")
        attempt("force2_set_Magnitude", lambda: setattr(force2, "Magnitude", Quantity(100.0, "N")))
        read_prop(force2, "force2_after", "Magnitude")
        attempt("force2_set_PhaseAngle", lambda: setattr(force2, "PhaseAngle", Quantity(30.0, "deg")))
        read_prop(force2, "force2_after", "PhaseAngle")
        read_prop(force2, "force2_after", "ObjectState")
    except Exception as exc:
        OUT["force2_error"] = repr(exc)

    pressure = harmonic.AddPressure()
    pressure.Location = make_selection([362])
    OUT["pressure_defineby_default"] = clean(pressure.DefineBy)
    for candidate in (
        "NormalToOrTangential",
        "ComplexNormalTo",
        "Components",
        "ComplexComponents",
        "Vector",
        "ComplexVector",
    ):
        def run_candidate(cand=candidate):
            setattr(pressure, "DefineBy", getattr(LoadDefineBy, cand))
            return clean(pressure.DefineBy)
        attempt("pressure_defineby_" + candidate, run_candidate)
        attempt("pressure_phase_" + candidate, lambda: setattr(pressure, "PhaseAngle", Quantity(30.0, "deg")))
        read_prop(pressure, "pressure_after_" + candidate, "PhaseAngle")
        read_prop(pressure, "pressure_after_" + candidate, "Magnitude")
        read_prop(pressure, "pressure_after_" + candidate, "MagnitudeImag")
        attempt("pressure_magimag_set_" + candidate, lambda: setattr(pressure, "MagnitudeImag", Quantity(500.0, "Pa")))
        read_prop(pressure, "pressure_after_" + candidate, "MagnitudeImag")
        attempt("pressure_mag_set_" + candidate, lambda: setattr(pressure, "Magnitude", Quantity(866.0, "Pa")))
        read_prop(pressure, "pressure_after_" + candidate, "Magnitude")
        read_prop(pressure, "pressure_after_" + candidate, "PhaseAngle")
    attempt("pressure_set_Magnitude", lambda: setattr(pressure, "Magnitude", Quantity(1000.0, "Pa")))
    read_prop(pressure, "pressure_final", "Magnitude")
    read_prop(pressure, "pressure_final", "PhaseAngle")
    read_prop(pressure, "pressure_final", "DefineBy")
    read_prop(pressure, "pressure_final", "ObjectState")
except Exception as exc:
    OUT["fatal"] = repr(exc)
    OUT["fatal_traceback"] = traceback.format_exc()

write_out()
with open(os.path.join(RD, "probe_status.txt"), "wb") as fh:
    fh.write("OK" if not OUT.get("fatal") else "FAIL")
with open(os.path.join(RD, "mech_status.txt"), "wb") as fh:
    fh.write("OK")
'''


def run_probe(run_id: str, mode: str) -> int:
    run_dir = RUN_ROOT / run_id
    script = {
        "probe": API_PROBE_SCRIPT,
        "probe2": PROBE2_SCRIPT,
        "probe3": PROBE3_SCRIPT,
    }[mode]
    res = run_workbench_mechanical_batch(
        run_dir,
        template="Harmonic Response",
        geometry_file=GEOMETRY,
        mech_setup_script=script,
        finalize_update=False,
        timeout_s=360,
        setup_timeout_s=180,
    )
    print("returncode", res.returncode, "done", res.done, "failed", res.failed_marker, "duration_s", res.duration_s)
    print("journal_log", res.journal_log[-3000:])
    for name in ("probe_status.txt", "probe_results.json", "FAILED"):
        path = run_dir / name
        if path.is_file():
            print("=====", name, "=====")
            text = path.read_text(encoding="utf-8", errors="replace")
            if name == "probe_results.json":
                try:
                    data = json.loads(text)
                    for key in sorted(data):
                        print(f"{key} = {data[key]}")
                except json.JSONDecodeError:
                    print(text[:8000])
            else:
                print(text[:4000])
    return 0 if res.done and res.returncode == 0 else 1


def run_solve(run_id: str, element_size_mm: float) -> int:
    from cae_auto.ansys.harmonic_response import (
        render_harmonic_response_readback,
        render_harmonic_response_setup,
    )
    from cae_auto.contract import load_case_file
    from cae_auto.planning.harmonic_resolver import build_harmonic_response_setup_from_case

    case = load_case_file(FIXTURE_DIR / "case.yaml").case
    inventory = json.loads((FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_harmonic_response_setup_from_case(
        case, inventory, element_size_mm=element_size_mm
    )
    setup_script = render_harmonic_response_setup(resolved.setup)
    readback_script = render_harmonic_response_readback()
    run_dir = RUN_ROOT / run_id
    res = run_workbench_mechanical_batch(
        run_dir,
        template="Harmonic Response",
        geometry_file=GEOMETRY,
        mech_setup_script=setup_script,
        mech_readback_script=readback_script,
        finalize_update=True,
        timeout_s=1500,
        setup_timeout_s=600,
    )
    print("returncode", res.returncode, "done", res.done, "failed", res.failed_marker, "duration_s", res.duration_s)
    print("journal_log", res.journal_log[-4000:])
    for name in (
        "mech_status.txt",
        "results.json",
        "results_after_update.json",
        "mechanical_error.txt",
        "FAILED",
    ):
        path = run_dir / name
        if path.is_file():
            print("=====", name, "=====")
            print(path.read_text(encoding="utf-8", errors="replace")[:8000])
    return 0 if res.done and res.returncode == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("probe", "probe2", "probe3", "solve"), required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--element-size-mm", type=float, default=2.0)
    args = parser.parse_args()
    if args.mode in ("probe", "probe2", "probe3"):
        return run_probe(args.run_id, args.mode)
    return run_solve(args.run_id, args.element_size_mm)


if __name__ == "__main__":
    raise SystemExit(main())
