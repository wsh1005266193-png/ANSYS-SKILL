"""Sequential Steady-State Thermal -> Static Structural coupling prototype (ANSYS v252).

Scope of this module
--------------------
The mechanical-side script configures *both* analyses in the shared Mechanical
model that Workbench creates when a ``Static Structural`` system is generated
from a solved/unsolved ``Steady-State Thermal`` system with
``CreateSystemFromTemplateAndSystem`` (the same Workbench-level linking pattern
proven for Modal -> Random Vibration in ``G:\\ansys_work\\m0\\l1_link_modal``):

* Steady-State Thermal: face Temperature, face Heat Flow, optional Perfectly
  Insulated faces, automatic mesh, global + optional face-scoped Temperature
  results (the verified ``mechanical_thermal`` API).
* Static Structural: Fixed Support, explicit analysis-level Environment
  Temperature (= thermal-strain reference temperature), global Directional
  Deformation (X), optional face-scoped X deformation, Total Deformation,
  Equivalent Stress and a Force Reaction at the fixed support.

The Static Structural analysis receives the temperature field through the
Workbench data-transfer link (``Imported Body Temperature`` in the reopened
Mechanical tree).  This prototype never fabricates a temperature field and
never writes a temperature load by hand: the only temperature source for the
static analysis is the Workbench link.

Transport
---------
``run_workbench_mechanical_batch`` only creates one system from a template, so
this module carries its own Workbench journal renderer and runner.  The runner
is an equivalent same-lease wrapper: it uses the same ``SolverLease`` at
``G:\\ansys_work\\.cae_auto_solver.lock``, the same RunWB2 batch executable,
fresh ASCII run directories and the same journal_log/DONE/FAILED evidence
contract.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .mesh_script import MeshOptions, render_mesh_block
from .runtime import SolverLease, workbench_executable
from .workbench_batch import WorkbenchBatchResult, render_unit_sync_script
from .run_staging import write_runner_scripts


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _check_face_ids(name: str, ids: tuple[int, ...], *, allow_empty: bool) -> None:
    if not isinstance(ids, (tuple, list)):
        raise ValueError(f"{name} 必须是整数元组/列表，实际类型 {type(ids).__name__}")
    if not ids:
        if allow_empty:
            return
        raise ValueError(f"{name} 不能为空")
    seen: set[int] = set()
    for item in ids:
        if isinstance(item, bool) or not isinstance(item, int):
            raise ValueError(f"{name} 只能包含整数，实际含 {item!r}")
        if item < 0:
            raise ValueError(f"{name} 不能含负数，实际含 {item}")
        if item in seen:
            raise ValueError(f"{name} 不能重复，重复项 {item}")
        seen.add(item)


@dataclass(frozen=True)
class ThermalStructuralSetup:
    """Declarative one-way thermal -> static coupling benchmark setup.

    Geometry/face IDs refer to the imported Mechanical model.  Thermal side:
    ``temperature_face_ids`` held at ``temperature_C``; total ``heat_flow_W``
    applied on ``heat_flow_face_ids``; ``insulated_face_ids`` get Perfectly
    Insulated.  Structural side: ``fixed_face_ids`` get a Fixed Support;
    ``reference_temperature_C`` is the stress-free reference temperature set
    on the Static Structural analysis (Environment Temperature), which AINS
    uses for thermal strain ``alpha * (T - T_ref)``.
    """

    active_body_indices: tuple[int, ...]
    temperature_face_ids: tuple[int, ...]
    temperature_C: float
    heat_flow_face_ids: tuple[int, ...]
    heat_flow_W: float
    fixed_face_ids: tuple[int, ...]
    insulated_face_ids: tuple[int, ...] = ()
    probe_face_ids: tuple[int, ...] = ()
    element_size_mm: float = 2.0
    reference_temperature_C: float = 25.0
    result_prefix: str = "thermal_struct"
    suppress_inactive_bodies: bool = True

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not isinstance(self.active_body_indices, (tuple, list)) or not self.active_body_indices:
            raise ValueError("active_body_indices 必须是非空整数元组/列表")
        _check_face_ids("active_body_indices", tuple(self.active_body_indices), allow_empty=False)
        _check_face_ids("temperature_face_ids", tuple(self.temperature_face_ids), allow_empty=False)
        _check_face_ids("heat_flow_face_ids", tuple(self.heat_flow_face_ids), allow_empty=False)
        _check_face_ids("fixed_face_ids", tuple(self.fixed_face_ids), allow_empty=False)
        _check_face_ids("insulated_face_ids", tuple(self.insulated_face_ids), allow_empty=True)
        _check_face_ids("probe_face_ids", tuple(self.probe_face_ids), allow_empty=True)

        if not _is_finite_number(self.temperature_C):
            raise ValueError(f"temperature_C 必须是有限数，实际为 {self.temperature_C!r}")
        if float(self.temperature_C) <= -273.15:
            raise ValueError("temperature_C 必须高于绝对零度 -273.15")
        if not _is_finite_number(self.heat_flow_W):
            raise ValueError(f"heat_flow_W 必须是有限数，实际为 {self.heat_flow_W!r}")
        if float(self.heat_flow_W) == 0.0:
            raise ValueError("heat_flow_W 不能为 0")
        if not _is_finite_number(self.reference_temperature_C):
            raise ValueError(f"reference_temperature_C 必须是有限数，实际为 {self.reference_temperature_C!r}")
        if float(self.reference_temperature_C) <= -273.15:
            raise ValueError("reference_temperature_C 必须高于绝对零度 -273.15")
        if not _is_finite_number(self.element_size_mm) or float(self.element_size_mm) <= 0.0:
            raise ValueError(f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}")

        if not isinstance(self.result_prefix, str) or not self.result_prefix.isascii():
            raise ValueError("result_prefix 必须是 ASCII 字符串")
        if not self.result_prefix or not self.result_prefix.replace("_", "").isalnum():
            raise ValueError("result_prefix 只能含 ASCII 字母数字下划线")

        # The fixed root may coincide with the fixed-temperature face (a clamped
        # bar whose root is held at T0) - that overlap is intentional and legal.
        thermal_groups = {
            "temperature_face_ids": set(self.temperature_face_ids),
            "heat_flow_face_ids": set(self.heat_flow_face_ids),
            "insulated_face_ids": set(self.insulated_face_ids),
        }
        names = list(thermal_groups.keys())
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                overlap = sorted(thermal_groups[names[i]] & thermal_groups[names[j]])
                if overlap:
                    raise ValueError(f"热边界面 ID 冲突: {names[i]} 与 {names[j]} 重叠 {overlap}")


# ---------------------------------------------------------------------------
# Pure helpers (offline-testable)
# ---------------------------------------------------------------------------


def bar_free_expansion_1d(
    *,
    cte_per_K: float,
    heat_flow_W: float,
    length_m: float,
    conductivity_W_mK: float,
    area_m2: float,
    root_temperature_C: float,
    reference_temperature_C: float,
) -> dict[str, float]:
    """Closed-form 1D steady conduction + free thermal expansion of a bar.

    Bar x in [0, L], root x=0 fixed at T0 and structurally clamped, heat flow Q
    leaving at x=L, lateral faces insulated, stress-free reference Tref.

    T(x) = T0 + Q*x/(k*A);  u_x(L) = integral_0^L alpha*(T(x)-Tref) dx
          = alpha * ((T0 - Tref)*L + Q*L^2/(2*k*A)).
    Equivalent (von Mises) stress of the free bar is zero; the root clamp
    produces a small localized 3D stress that this 1D formula does not model.
    """

    for name, value in (
        ("cte_per_K", cte_per_K),
        ("length_m", length_m),
        ("conductivity_W_mK", conductivity_W_mK),
        ("area_m2", area_m2),
    ):
        if not _is_finite_number(value) or float(value) <= 0.0:
            raise ValueError(f"{name} 必须是有限正数，实际为 {value!r}")
    for name, value in (
        ("heat_flow_W", heat_flow_W),
        ("root_temperature_C", root_temperature_C),
        ("reference_temperature_C", reference_temperature_C),
    ):
        if not _is_finite_number(value):
            raise ValueError(f"{name} 必须是有限数，实际为 {value!r}")
    if float(root_temperature_C) <= -273.15 or float(reference_temperature_C) <= -273.15:
        raise ValueError("温度必须高于绝对零度 -273.15")

    temperature_rise_K = float(heat_flow_W) * float(length_m) / (
        float(conductivity_W_mK) * float(area_m2)
    )
    tip_temperature_C = float(root_temperature_C) + temperature_rise_K
    mean_temperature_excess_K = (float(root_temperature_C) - float(reference_temperature_C)) + 0.5 * temperature_rise_K
    free_expansion_m = float(cte_per_K) * mean_temperature_excess_K * float(length_m)
    return {
        "temperature_rise_K": temperature_rise_K,
        "tip_temperature_C": tip_temperature_C,
        "mean_temperature_excess_vs_reference_K": mean_temperature_excess_K,
        "free_end_axial_expansion_m": free_expansion_m,
        "free_bar_equivalent_stress_Pa": 0.0,
    }


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"
_QUANTITY_RE = re.compile(rf"^\s*({_NUMBER})\s*\[([^\]]+)\]\s*$")


def parse_quantity_string(text: str) -> tuple[float, str]:
    """Parse a Mechanical quantity string like ``-6.9E-05 [m]`` or ``0. [Pa]``."""

    if not isinstance(text, str):
        raise TypeError("quantity text 必须是 str")
    match = _QUANTITY_RE.match(text)
    if match is None:
        raise ValueError(f"无法解析带单位的 Mechanical 量: {text!r}")
    value = float(match.group(1))
    if not math.isfinite(value):
        raise ValueError(f"Mechanical 量不是有限数: {text!r}")
    return value, match.group(2).strip()


def relative_error(actual: float, expected: float) -> float:
    """|actual-expected| / max(|expected|, tiny).  Raises on non-finite input."""

    if not _is_finite_number(actual) or not _is_finite_number(expected):
        raise ValueError(f"relative_error 需要有限数: actual={actual!r} expected={expected!r}")
    return abs(float(actual) - float(expected)) / max(abs(float(expected)), 1e-300)


# ---------------------------------------------------------------------------
# Mechanical setup script
# ---------------------------------------------------------------------------

_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Steady-State Thermal -> Static Structural setup (IronPython 2.7)."""
import json
import math
import os
import re
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
TEMPERATURE_FACE_IDS = @TEMPERATURE_FACE_IDS@
TEMPERATURE_C = @TEMPERATURE_C@
HEAT_FLOW_FACE_IDS = @HEAT_FLOW_FACE_IDS@
HEAT_FLOW_W = @HEAT_FLOW_W@
INSULATED_FACE_IDS = @INSULATED_FACE_IDS@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
PROBE_FACE_IDS = @PROBE_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
REFERENCE_TEMPERATURE_C = @REFERENCE_TEMPERATURE_C@
RESULT_PREFIX = @RESULT_PREFIX@
DIAGNOSTIC_ONLY = @DIAGNOSTIC_ONLY@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
MLOG_PATH = os.path.join(RD, "mech_log.txt")

RES = {}
DIAG_ERRORS = []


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


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def write_json(name, data):
    write_text(os.path.join(RD, name), json.dumps(data, ensure_ascii=True, sort_keys=True))


_LENGTH_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_length_mm(raw):
    try:
        text = unicode(raw)
    except Exception:
        text = str(raw)
    match = _LENGTH_RE.match(text)
    if not match:
        raise Exception("cannot parse mesh.ElementSize readback: %r" % (text,))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise Exception("non-finite mesh.ElementSize readback: %r" % (text,))
    unit = (match.group(2) or "mm").strip().lower()
    factors = {
        "m": 1000.0,
        "mm": 1.0,
        "cm": 10.0,
        "um": 0.001,
        "micron": 0.001,
        "in": 25.4,
        "ft": 304.8,
    }
    if unit not in factors:
        raise Exception("unsupported mesh.ElementSize unit %r in %r" % (unit, text))
    return value * factors[unit]


def mlog(text):
    fh = open(MLOG_PATH, "a")
    try:
        fh.write((clean(text) + u"\n").encode("utf-8"))
    finally:
        fh.close()


def diag_step(label, fn):
    """Run one diagnostic step; record failure and continue only in DIAGNOSTIC_ONLY."""
    try:
        return fn()
    except Exception as exc:
        DIAG_ERRORS.append(label + ": " + repr(exc))
        RES.setdefault("diagnostic_errors", []).append(label + ": " + repr(exc))
        mlog("DIAG ERROR %s: %r" % (label, exc))
        if not DIAGNOSTIC_ONLY:
            raise
        return None


def make_selection(ids, selection_enum):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    selection.Ids = [int(item) for item in ids]
    return selection


def selection_ids(selection):
    try:
        return [int(item) for item in selection.Ids]
    except Exception as exc:
        return "ERR " + repr(exc)


def set_field_output(field, quantity):
    if field is None:
        raise RuntimeError("load field is None")
    if field.Output is None:
        raise RuntimeError("load field has no Output variable")
    field.Output.DiscreteValues = [quantity]


def field_readback(field):
    try:
        return clean(field.Output.ToString())
    except Exception as exc:
        return "ERR " + repr(exc)


def parse_first_number(text):
    cleaned = clean(text).replace("[", " ").replace("]", " ").replace(",", " ")
    for token in cleaned.split():
        try:
            return float(token)
        except Exception:
            pass
    return None


def check_number(text, expected, label, rel_tol=1e-6):
    got = parse_first_number(text)
    if got is None:
        raise RuntimeError("%s readback unparseable: %r" % (label, text))
    if abs(got - expected) > rel_tol * max(1.0, abs(expected)):
        raise RuntimeError("%s readback mismatch: got %r expected %r (text=%r)" % (label, got, expected, text))


def input_temperature_expected(unit_text, celsius):
    unit = clean(unit_text).strip()
    if unit.startswith("K"):
        return float(celsius) + 273.15
    if unit.startswith("C") or unit.startswith("degC"):
        return float(celsius)
    raise RuntimeError("unsupported active temperature unit: %r" % unit)


def probe_props(obj, names):
    out = {}
    for name in names:
        try:
            value = getattr(obj, name)
            if value is None:
                out[name] = None
            else:
                out[name] = clean(value)
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def probe_all_properties(obj, limit=60):
    out = {}
    try:
        props = obj.GetAllProperties()
    except Exception as exc:
        return {"__error__": repr(exc)}
    count = 0
    for prop in props:
        if count >= limit:
            out["__truncated__"] = "true"
            break
        count = count + 1
        try:
            nm = clean(prop.Name)
        except Exception:
            nm = "?"
        try:
            val = prop.Value
        except Exception as exc:
            val = "ERR " + repr(exc)
        out[nm] = clean(val)
    return out


def child_snapshot(analysis, include_all_props):
    rows = []
    for child in analysis.Children:
        row = {
            "kind": kind_of(child),
            "name": clean(getattr(child, "Name", "")),
            "state": state_of(child),
        }
        k = row["kind"].lower()
        if ("imported" in k) or ("temperature" in k) or ("thermal" in k) or ("initial" in k):
            row["props"] = probe_props(
                child,
                (
                    "Source", "SourceFile", "SourceProject", "SourceDesign",
                    "SourceSolution", "Environment", "LinkedAnalysis",
                    "ApplyAs", "Algorithm", "Mapping", "MappingControl",
                    "ScopingMethod", "Suppressed", "InputType",
                    "InitialTemperature", "DefineBy", "ObjectState",
                ),
            )
            if include_all_props:
                row["all_properties"] = probe_all_properties(child)
        rows.append(row)
    return rows


def find_analyses(model):
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    thermal = None
    structural = None
    thermal_count = 0
    structural_count = 0
    inventory = []
    for a in analyses:
        info = {
            "name": clean(getattr(a, "Name", "")),
            "kind": kind_of(a),
            "analysis_type": clean(getattr(a, "AnalysisType", "")),
            "localized_analysis_type": clean(getattr(a, "LocalizedAnalysisType", "")),
            "solver_name": clean(getattr(a, "SolverName", "")),
            "physics_type": clean(getattr(a, "PhysicsType", "")),
            "object_state": state_of(a),
            "has_AddHeatFlow": hasattr(a, "AddHeatFlow"),
            "has_AddFixedSupport": hasattr(a, "AddFixedSupport"),
            "has_AddTemperature": hasattr(a, "AddTemperature"),
            "has_AddPressure": hasattr(a, "AddPressure"),
            "has_AddInternalHeatGeneration": hasattr(a, "AddInternalHeatGeneration"),
        }
        inventory.append(info)
        # Live probe thermal_struct_link_r01: every Analysis object exposes the
        # same generic Add* methods (both thermal and structural answered True),
        # and AnalysisType is "Static" for both. PhysicsType is the reliable
        # discriminator: "Thermal" vs "Mechanical".
        physics = info["physics_type"].lower()
        localized = info["localized_analysis_type"].lower()
        is_thermal = (physics == "thermal") or (
            not physics and "thermal" in localized
        )
        is_structural = (physics == "mechanical") or (
            not physics and ("structural" in localized and "thermal" not in localized)
        )
        if is_thermal:
            thermal_count += 1
            if thermal is None:
                thermal = a
        elif is_structural:
            structural_count += 1
            if structural is None:
                structural = a
    RES["analyses_inventory"] = inventory
    if thermal_count > 1:
        raise RuntimeError("expected one thermal analysis, got %d" % thermal_count)
    if structural_count > 1:
        raise RuntimeError("expected one structural analysis, got %d" % structural_count)
    if thermal is None:
        raise RuntimeError("no thermal analysis with AddHeatFlow found in shared model")
    if structural is None:
        raise RuntimeError("no structural analysis with AddFixedSupport found in shared model")
    RES["thermal_analysis_name"] = clean(thermal.Name)
    RES["thermal_analysis_type"] = clean(getattr(thermal, "AnalysisType", ""))
    RES["structural_analysis_name"] = clean(structural.Name)
    RES["structural_analysis_type"] = clean(getattr(structural, "AnalysisType", ""))
    RES["analysis_count"] = str(len(analyses))
    return thermal, structural


def read_material_record(model, active_material_names):
    record = {
        "mode": "model_default_unmodified",
        "active_material_names": active_material_names,
        "thermal_or_structural_overridden": False,
    }
    try:
        materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
        match = None
        for material in materials:
            if clean(material.Name) in active_material_names:
                match = material
                break
        if match is None:
            record["lookup_error"] = "active material not found in model.Materials"
            return record
        record["workbench_material"] = clean(match.Name)
        data = match.GetAsDictionary()
        for key in data.keys():
            skey = str(key)
            entry = data[key]
            if skey == "Isotropic Thermal Conductivity":
                try:
                    record["thermal_conductivity_unit"] = clean(entry["Thermal Conductivity"][0])
                    record["thermal_conductivity_W_mK"] = float(entry["Thermal Conductivity"][1][0])
                    record["thermal_conductivity_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
                except Exception as exc:
                    record["thermal_conductivity_parse_error"] = repr(exc)
            elif "Secant Coefficient of Thermal Expansion" in skey or "Thermal Expansion" in skey:
                try:
                    sub = entry["Coefficient of Thermal Expansion"]
                    record["cte_key"] = skey
                    record["cte_unit"] = clean(sub[0])
                    record["cte_per_K"] = float(sub[1][0])
                    if "Temperature" in entry:
                        record["cte_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
                except Exception as exc:
                    record["cte_parse_error"] = repr(exc)
            elif skey == "Isotropic Elasticity" or skey == "Young's Modulus":
                try:
                    if isinstance(entry, dict) and "Young's Modulus" in entry:
                        record["youngs_modulus_unit"] = clean(entry["Young's Modulus"][0])
                        record["youngs_modulus_Pa"] = float(entry["Young's Modulus"][1][0])
                        if "Poisson's Ratio" in entry:
                            record["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
                except Exception as exc:
                    record["elasticity_parse_error"] = repr(exc)
    except Exception as exc:
        record["lookup_error"] = repr(exc)
    return record


def configure_thermal(thermal, selection_enum):
    record = {}
    temp = thermal.AddTemperature()
    temp.Location = make_selection(TEMPERATURE_FACE_IDS, selection_enum)
    set_field_output(temp.Magnitude, Quantity("%.12g [C]" % float(TEMPERATURE_C)))
    record["temperature"] = field_readback(temp.Magnitude)
    record["temperature_unit"] = clean(temp.Magnitude.Output.Unit)
    record["temperature_location_ids"] = selection_ids(temp.Location)
    expected = input_temperature_expected(record["temperature_unit"], TEMPERATURE_C)
    check_number(record["temperature"], expected, "temperature")

    heat_flow = thermal.AddHeatFlow()
    heat_flow.Location = make_selection(HEAT_FLOW_FACE_IDS, selection_enum)
    try:
        heat_flow.DefineAs = LoadVariationType.ConstantOrHeatFlow
    except Exception as exc:
        record["heat_flow_define_as_error"] = repr(exc)
    set_field_output(heat_flow.Magnitude, Quantity(float(HEAT_FLOW_W), "W"))
    record["heat_flow"] = field_readback(heat_flow.Magnitude)
    record["heat_flow_unit"] = clean(heat_flow.Magnitude.Output.Unit)
    record["heat_flow_define_as"] = clean(heat_flow.DefineAs)
    record["heat_flow_location_ids"] = selection_ids(heat_flow.Location)
    if record["heat_flow_unit"] != "W":
        raise RuntimeError("unexpected active power unit: %r" % record["heat_flow_unit"])
    check_number(record["heat_flow"], float(HEAT_FLOW_W), "heat_flow")

    if INSULATED_FACE_IDS:
        insulated = thermal.AddPerfectlyInsulated()
        insulated.Location = make_selection(INSULATED_FACE_IDS, selection_enum)
        record["insulated_location_ids"] = selection_ids(insulated.Location)
    RES["thermal_setup"] = record
    return record


def configure_structural(structural, model, bodies, selection_enum):
    record = {}
    try:
        env_before = structural.EnvironmentTemperature
        record["environment_temperature_before"] = clean(env_before)
        record["environment_temperature_unit_before"] = clean(env_before.Unit)
    except Exception as exc:
        record["environment_temperature_before_error"] = repr(exc)

    def set_env():
        structural.EnvironmentTemperature = Quantity(float(REFERENCE_TEMPERATURE_C), "C")
        env_after = structural.EnvironmentTemperature
        record["environment_temperature_after"] = clean(env_after)
        record["environment_temperature_unit_after"] = clean(env_after.Unit)
        expected = input_temperature_expected(record["environment_temperature_unit_after"], REFERENCE_TEMPERATURE_C)
        check_number(record["environment_temperature_after"], expected, "environment_temperature")

    diag_step("set EnvironmentTemperature", set_env)

    body_records = []
    for index in ACTIVE_BODY_INDICES:
        body = bodies[index]
        body_records.append({
            "index": int(index),
            "name": clean(getattr(body, "Name", "")),
            "material": clean(getattr(body, "Material", "")),
            "volume": clean(getattr(body, "Volume", "")),
            "thermal_strain_effects": probe_props(body, ("ThermalStrainEffects",)),
            "use_reference_temperature_by_body": probe_props(body, ("UseReferenceTemperatureByBody",)),
            "reference_temperature_value": probe_props(body, ("ReferenceTemperatureValue",)),
        })
    record["bodies"] = body_records

    fixed = structural.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    record["fixed_support_name"] = clean(fixed.Name)
    record["fixed_support_type"] = kind_of(fixed)
    record["fixed_support_state"] = state_of(fixed)
    record["fixed_support_location_ids"] = selection_ids(fixed.Location)

    solution = structural.Solution
    ux = solution.AddDirectionalDeformation()
    try:
        ux.NormalOrientation = NormalOrientationType.XAxis
    except Exception as exc:
        record["directional_orientation_error"] = repr(exc)
    try:
        ux.Name = RESULT_PREFIX + "_UX"
    except Exception:
        pass
    record["ux_type"] = kind_of(ux)
    record["ux_orientation"] = clean(getattr(ux, "NormalOrientation", ""))
    record["ux_state_before_solve"] = state_of(ux)

    if PROBE_FACE_IDS:
        def add_tip_result():
            tip = solution.AddDirectionalDeformation()
            tip.NormalOrientation = NormalOrientationType.XAxis
            tip.Name = RESULT_PREFIX + "_TipUX"
            tip.Location = make_selection(PROBE_FACE_IDS, selection_enum)
            record["tip_ux_type"] = kind_of(tip)
            record["tip_ux_orientation"] = clean(tip.NormalOrientation)
            record["tip_ux_location_ids"] = selection_ids(tip.Location)
            return tip

        diag_step("add tip DirectionalDeformation", add_tip_result)

    total = solution.AddTotalDeformation()
    try:
        total.Name = RESULT_PREFIX + "_Total"
    except Exception:
        pass
    record["total_deformation_type"] = kind_of(total)

    stress = solution.AddEquivalentStress()
    try:
        stress.Name = RESULT_PREFIX + "_EquivalentStress"
    except Exception:
        pass
    record["equivalent_stress_type"] = kind_of(stress)

    def add_reaction():
        reaction = solution.AddForceReaction()
        reaction.BoundaryConditionSelection = fixed
        record["reaction_type"] = kind_of(reaction)
        record["reaction_state_before_solve"] = state_of(reaction)

    diag_step("add ForceReaction", add_reaction)

    RES["structural_setup"] = record
    return record


def configure_solution_results(thermal, structural):
    records = {}
    tsol = thermal.Solution
    temp = tsol.AddTemperature()
    try:
        temp.Name = RESULT_PREFIX + "_Temperature"
    except Exception:
        pass
    records["thermal_temperature_type"] = kind_of(temp)
    if PROBE_FACE_IDS:
        def add_probe():
            probe = tsol.AddTemperature()
            try:
                probe.Name = RESULT_PREFIX + "_TipTemperature"
            except Exception:
                pass
            probe.Location = make_selection(PROBE_FACE_IDS, SelectionTypeEnum.GeometryEntities)
            records["thermal_probe_type"] = kind_of(probe)
            records["thermal_probe_location_ids"] = selection_ids(probe.Location)
        diag_step("add thermal probe Temperature", add_probe)
    RES["result_objects"] = records


def main():
    model = ExtAPI.DataModel.Project.Model
    RES["schema_version"] = "1.0"
    RES["diagnostic_only"] = bool(DIAGNOSTIC_ONLY)
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via license-leased RunWB2 journal"
    RES["result_prefix"] = RESULT_PREFIX
    mlog("----- thermal_structural setup start (diagnostic_only=%s) -----" % DIAGNOSTIC_ONLY)

    thermal, structural = find_analyses(model)
    RES["children_before"] = {
        "thermal": child_snapshot(thermal, True),
        "structural": child_snapshot(structural, True),
    }

    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported model")
    for index in ACTIVE_BODY_INDICES:
        if index < 0 or index >= len(bodies):
            raise RuntimeError("active body index out of range: %d (count=%d)" % (index, len(bodies)))
    suppressed = []
    if SUPPRESS_INACTIVE:
        for index in range(len(bodies)):
            if index not in ACTIVE_BODY_INDICES:
                bodies[index].Suppressed = True
                suppressed.append(index)
    RES["geometry_body_count"] = str(len(bodies))
    RES["active_body_indices"] = [int(x) for x in ACTIVE_BODY_INDICES]
    RES["suppressed_body_indices"] = suppressed
    active_material_names = sorted(set([clean(bodies[index].Material) for index in ACTIVE_BODY_INDICES]))
    RES["material"] = read_material_record(model, active_material_names)

    selection_enum = SelectionTypeEnum.GeometryEntities
    diag_step("configure thermal BCs", lambda: configure_thermal(thermal, selection_enum))
    diag_step("configure structural BCs", lambda: configure_structural(structural, model, bodies, selection_enum))

    def do_mesh():
        mesh = model.Mesh
        # v252 defaults UseAdaptiveSizing=True and then ignores an explicit global
        # ElementSize; disable adaptive sizing before assigning ElementSize last.
@MESH_GENERATE_BLOCK@
        adaptive = mesh.UseAdaptiveSizing
        if adaptive is not False:
            raise Exception("mesh.UseAdaptiveSizing readback after GenerateMesh is %r, expected False" % (adaptive,))
        raw = mesh.ElementSize
        requested = float(ELEMENT_SIZE_MM)
        actual = parse_length_mm(raw)
        if abs(actual - requested) > max(1e-9, 1e-6 * abs(requested)):
            raise Exception("mesh.ElementSize readback mismatch: requested %r mm got %r mm (raw=%r)" % (
                requested, actual, raw))
        stats = {
            "mesh_element_size_mm": actual,
            "mesh_element_size_requested_mm": requested,
            "mesh_element_size_readback": clean(raw),
            "mesh_use_adaptive_sizing_readback": clean(adaptive),
        }
        for key, attr in (("nodes", "Nodes"), ("elements", "Elements"), ("number_of_nodes", "NumberOfNodes"), ("number_of_elements", "NumberOfElements")):
            try:
                stats[key] = clean(getattr(mesh, attr))
            except Exception as exc:
                stats[key] = "ERR " + repr(exc)
        RES["mesh"] = stats

    diag_step("mesh", do_mesh)
    if not isinstance(RES.get("mesh"), dict) or RES["mesh"].get("mesh_use_adaptive_sizing_readback") != "False":
        raise RuntimeError("mesh readback failed or missing; refusing to mark setup OK")
    diag_step("add solution results", lambda: configure_solution_results(thermal, structural))

    if not DIAGNOSTIC_ONLY:
        required = (
            "thermal_setup", "structural_setup", "mesh", "result_objects",
        )
        missing = [key for key in required if key not in RES]
        if missing:
            raise RuntimeError("setup incomplete, missing sections: %r" % (missing,))
        st = RES["structural_setup"]
        for key in ("environment_temperature_after", "fixed_support_state", "ux_orientation"):
            if key not in st:
                raise RuntimeError("structural setup missing %s" % key)
        if st["fixed_support_state"] != "FullyDefined":
            raise RuntimeError("FixedSupport is not FullyDefined: %r" % st["fixed_support_state"])
        if st["ux_orientation"] != "XAxis":
            raise RuntimeError("DirectionalDeformation orientation is %r" % st["ux_orientation"])
        ts = RES["thermal_setup"]
        if ts.get("temperature_location_ids") != [int(x) for x in TEMPERATURE_FACE_IDS]:
            raise RuntimeError("thermal Temperature location mismatch: %r" % ts.get("temperature_location_ids"))
        if ts.get("heat_flow_location_ids") != [int(x) for x in HEAT_FLOW_FACE_IDS]:
            raise RuntimeError("thermal Heat Flow location mismatch: %r" % ts.get("heat_flow_location_ids"))

    RES["children_after"] = {
        "thermal": child_snapshot(thermal, False),
        "structural": child_snapshot(structural, False),
    }
    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- thermal_structural setup OK -----")


try:
    main()
    status = "OK"
except Exception as exc:
    try:
        write_json("results_partial.json", RES)
    except Exception:
        pass
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    try:
        mlog("setup failed: " + repr(exc))
    except Exception:
        pass
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


# ---------------------------------------------------------------------------
# Mechanical readback script (run after Workbench Update, model reopened)
# ---------------------------------------------------------------------------

_READBACK_TEMPLATE = r'''"""CAE-AUTO generated thermal_structural readback (IronPython 2.7)."""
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


def write_bytes(path, payload):
    fh = open(path, "wb")
    try:
        fh.write(payload)
    finally:
        fh.close()


def write_json(name, data):
    write_bytes(os.path.join(RD, name), json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))


def read_text(path):
    fh = open(path, "rb")
    try:
        return fh.read().decode("utf-8", "replace")
    finally:
        fh.close()


def probe_props(obj, names):
    out = {}
    for name in names:
        try:
            value = getattr(obj, name)
            if value is None:
                out[name] = None
            else:
                out[name] = clean(value)
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def all_props(obj, limit=60):
    out = {}
    try:
        props = obj.GetAllProperties()
    except Exception as exc:
        return {"__error__": repr(exc)}
    count = 0
    for prop in props:
        if count >= limit:
            out["__truncated__"] = "true"
            break
        count = count + 1
        try:
            nm = clean(prop.Name)
        except Exception:
            nm = "?"
        try:
            val = prop.Value
        except Exception as exc:
            val = "ERR " + repr(exc)
        out[nm] = clean(val)
    return out


def result_record(child):
    rec = {
        "kind": kind_of(child),
        "name": clean(getattr(child, "Name", "")),
        "state": state_of(child),
    }
    for attr, key in (
        ("Maximum", "maximum"),
        ("Minimum", "minimum"),
        ("Average", "average"),
        ("IsSolved", "is_solved"),
        ("MaximumOccursOn", "maximum_occurs_on"),
        ("MinimumOccursOn", "minimum_occurs_on"),
        ("Total", "total"),
        ("XAxis", "x_axis"),
        ("YAxis", "y_axis"),
        ("ZAxis", "z_axis"),
    ):
        try:
            value = getattr(child, attr)
            if value is not None:
                rec[key] = clean(value)
        except Exception as exc:
            rec[key] = "ERR " + repr(exc)
    k = rec["kind"].lower()
    if "reaction" in k:
        rec["props"] = probe_props(child, ("BoundaryConditionSelection", "Location", "Type", "ScopingMethod"))
    return rec


def snapshot_children(analysis):
    rows = []
    for child in analysis.Children:
        row = {
            "kind": kind_of(child),
            "name": clean(getattr(child, "Name", "")),
            "state": state_of(child),
        }
        k = row["kind"].lower()
        if ("imported" in k) or ("thermal" in k) or ("temperature" in k):
            row["props"] = probe_props(
                child,
                (
                    "Source", "SourceFile", "SourceProject", "SourceDesign",
                    "SourceSolution", "Environment", "LinkedAnalysis",
                    "ApplyAs", "Algorithm", "Mapping", "MappingControl",
                    "ScopingMethod", "Suppressed", "InputType",
                    "InitialTemperature", "DefineBy", "ObjectState",
                    "TransferTemperaturesDuringSolve", "SourceDimension",
                    "TransferStep", "ResultFile", "ResultFileTimestamp",
                    "ResultFileUnitSystem", "DeleteMappedDataFilesAfterImport",
                ),
            )
            row["all_properties"] = all_props(child)
            if "imported" in k:
                nested = []
                try:
                    for sub in child.Children:
                        srow = {
                            "kind": kind_of(sub),
                            "name": clean(getattr(sub, "Name", "")),
                            "state": state_of(sub),
                            "props": probe_props(
                                sub,
                                (
                                    "Source", "SourceFile", "SourceProject", "SourceDesign",
                                    "SourceSolution", "Environment", "LinkedAnalysis",
                                    "ApplyAs", "Algorithm", "Mapping", "MappingControl",
                                    "ScopingMethod", "Suppressed", "InputType",
                                    "InitialTemperature", "DefineBy", "ObjectState",
                                    "Location", "LoadVectorNumber",
                                    "TransferTemperaturesDuringSolve", "SourceDimension",
                                    "TransferStep", "ResultFile", "ResultFileTimestamp",
                                    "ResultFileUnitSystem", "DeleteMappedDataFilesAfterImport",
                                ),
                            ),
                            "all_properties": all_props(sub),
                        }
                        nested.append(srow)
                except Exception as exc:
                    row["nested_error"] = repr(exc)
                row["children"] = nested
        rows.append(row)
    return rows


def copy_solver_log(analysis, filename, res):
    try:
        folder = clean(analysis.SolverFilesDirectory)
        source = os.path.join(folder, "solve.out")
        res["solver_files_directory"] = folder
        if not os.path.isfile(source):
            res["solve_out_missing"] = source
            return
        fh = open(source, "rb")
        try:
            payload = fh.read()
        finally:
            fh.close()
        write_bytes(os.path.join(RD, filename), payload)
        res["solve_out_snapshot"] = filename
        res["solve_out_bytes"] = len(payload)
    except Exception as exc:
        res["solve_out_copy_error"] = repr(exc)


def main():
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = str(len(analyses))
    OUT["diagnostic_only"] = "false"
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["body_count"] = str(len(bodies))
    OUT["body_suppressed"] = " | ".join(
        ["%d:%s" % (index, clean(bodies[index].Suppressed)) for index in range(len(bodies))]
    )
    seen_prefixes = {}
    seen_global = {}
    probe_results = []
    probe_counts = {}
    for analysis in analyses:
        a_kind = clean(getattr(analysis, "AnalysisType", ""))
        physics = clean(getattr(analysis, "PhysicsType", "")).lower()
        localized = clean(getattr(analysis, "LocalizedAnalysisType", "")).lower()
        if physics == "thermal" or (not physics and "thermal" in localized):
            prefix = "thermal"
        elif physics == "mechanical" or "structural" in localized:
            prefix = "structural"
        else:
            prefix = physics or kind_of(analysis).lower()
        if prefix in seen_prefixes:
            raise RuntimeError("duplicate analysis prefix %r after update" % (prefix,))
        seen_prefixes[prefix] = analysis
        seen_global[prefix] = {}
        rec = {
            "prefix": prefix,
            "analysis_name": clean(analysis.Name),
            "analysis_type": a_kind,
            "analysis_kind": kind_of(analysis),
            "analysis_state": state_of(analysis),
            "solution_state": state_of(analysis.Solution),
            "environment_temperature": probe_props(analysis, ("EnvironmentTemperature",)),
            "children": snapshot_children(analysis),
            "results": [],
        }
        for child in analysis.Solution.Children:
            rec["results"].append(result_record(child))
        copy_solver_log(analysis, "solve_out_%s.txt" % prefix, rec)
        OUT[prefix] = rec
        OUT[prefix + "_analysis_name"] = rec["analysis_name"]
        OUT[prefix + "_analysis_type"] = rec["analysis_type"]
        OUT[prefix + "_analysis_state"] = rec["analysis_state"]
        OUT[prefix + "_solution_state"] = rec["solution_state"]
        try:
            OUT[prefix + "_solver_files_directory"] = clean(analysis.SolverFilesDirectory)
        except Exception as exc:
            OUT[prefix + "_solver_files_directory"] = "ERR " + repr(exc)
        try:
            OUT[prefix + "_environment_temperature"] = clean(analysis.EnvironmentTemperature)
        except Exception as exc:
            OUT[prefix + "_environment_temperature"] = "ERR " + repr(exc)
        for child in rec["children"]:
            k = child["kind"].lower()
            if "imported" in k:
                OUT[prefix + "_imported_child_kind"] = child["kind"]
                OUT[prefix + "_imported_child_name"] = child["name"]
                OUT[prefix + "_imported_child_state"] = child["state"]
                if "props" in child:
                    OUT[prefix + "_imported_child_props"] = child["props"]
                if "all_properties" in child:
                    OUT[prefix + "_imported_child_all_properties"] = child["all_properties"]
                for index in range(len(child.get("children", []))):
                    sub = child["children"][index]
                    tag = prefix + "_imported_nested_" + str(index)
                    OUT[tag + "_kind"] = sub.get("kind")
                    OUT[tag + "_name"] = sub.get("name")
                    OUT[tag + "_state"] = sub.get("state")
                    OUT[tag + "_props"] = sub.get("props")
                    OUT[tag + "_all_properties"] = sub.get("all_properties")
        for result in rec["results"]:
            k = result["kind"]
            name = result.get("name", "")
            is_probe = name.endswith("_TipUX") or name.endswith("_TipTemperature")
            if not is_probe and k in seen_global[prefix]:
                is_probe = True
            if is_probe:
                probe_counts[(prefix, k)] = probe_counts.get((prefix, k), 0) + 1
                probe_index = probe_counts[(prefix, k)]
                if probe_index == 1:
                    tag = prefix + "_probe_result_" + k
                else:
                    tag = prefix + "_probe%d_result_" % probe_index + k
                probe_results.append((prefix, k, result))
            else:
                seen_global[prefix][k] = result
                tag = prefix + "_result_" + k
            OUT[tag + "_state"] = result["state"]
            for field in ("maximum", "minimum", "average", "total", "x_axis", "y_axis", "z_axis", "is_solved"):
                if field in result:
                    OUT[tag + "_" + field] = result[field]
            if result.get("name"):
                OUT[tag + "_name"] = result["name"]
    required = {
        "thermal": [("TemperatureResult", ("maximum", "minimum", "average"))],
        "structural": [
            ("DirectionalDeformation", ("maximum", "average")),
            ("EquivalentStress", ("maximum",)),
            ("TotalDeformation", ("maximum",)),
        ],
    }
    for prefix in ("thermal", "structural"):
        if prefix not in seen_prefixes:
            raise RuntimeError("required %s analysis missing after update" % (prefix,))
        if OUT.get(prefix + "_analysis_state") != "Solved":
            raise RuntimeError("%s analysis state after update is %r, expected Solved" % (
                prefix, OUT.get(prefix + "_analysis_state")))
        if OUT.get(prefix + "_solution_state") != "Solved":
            raise RuntimeError("%s solution state after update is %r, expected Solved" % (
                prefix, OUT.get(prefix + "_solution_state")))
        for kind, fields in required[prefix]:
            if kind not in seen_global[prefix]:
                raise RuntimeError("required global result %s missing in %s after update" % (kind, prefix))
            result = seen_global[prefix][kind]
            if result.get("state") != "Solved":
                raise RuntimeError("global result %s state after update is %r, expected Solved" % (
                    kind, result.get("state")))
            for field in fields:
                value = clean(result.get(field, ""))
                if not value or value.startswith("ERR"):
                    raise RuntimeError("global result %s %s is empty or unreadable after update" % (kind, field))
    for prefix, kind, result in probe_results:
        if result.get("state") != "Solved":
            raise RuntimeError("probe result %s state after update is %r, expected Solved" % (
                kind, result.get("state")))
        value = clean(result.get("maximum", ""))
        if not value or value.startswith("ERR"):
            raise RuntimeError("probe result %s maximum is empty or unreadable after update" % (kind,))
    try:
        OUT["temperature_unit"] = clean(ExtAPI.DataModel.CurrentUnitFromQuantityName("Temperature"))
    except Exception as exc:
        OUT["temperature_unit"] = "ERR " + repr(exc)
    OUT["readback_status"] = "OK"


try:
    main()
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


def _render_template(template: str, replacements: dict[str, str], allowed_leftover: tuple[str, ...]) -> str:
    script = template
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(_TOKEN_PATTERN.findall(script)))
    unexpected = [token for token in leftover if token not in allowed_leftover]
    if unexpected:
        raise RuntimeError(f"渲染后仍残留未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical 脚本不是 ASCII")
    return script


def render_thermal_structural_setup(
    config: ThermalStructuralSetup,
    *,
    diagnostic_only: bool = False,
    mesh_options: MeshOptions | None = None,
) -> str:
    """Render the ASCII IronPython 2.7 setup for both analyses in the shared model."""

    config.validate()
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps([int(x) for x in config.active_body_indices]),
        "@SUPPRESS_INACTIVE@": "True" if config.suppress_inactive_bodies else "False",
        "@TEMPERATURE_FACE_IDS@": json.dumps([int(x) for x in config.temperature_face_ids]),
        "@TEMPERATURE_C@": repr(float(config.temperature_C)),
        "@HEAT_FLOW_FACE_IDS@": json.dumps([int(x) for x in config.heat_flow_face_ids]),
        "@HEAT_FLOW_W@": repr(float(config.heat_flow_W)),
        "@INSULATED_FACE_IDS@": json.dumps([int(x) for x in config.insulated_face_ids]),
        "@FIXED_FACE_IDS@": json.dumps([int(x) for x in config.fixed_face_ids]),
        "@PROBE_FACE_IDS@": json.dumps([int(x) for x in config.probe_face_ids]),
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@REFERENCE_TEMPERATURE_C@": repr(float(config.reference_temperature_C)),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@DIAGNOSTIC_ONLY@": "True" if diagnostic_only else "False",
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="        "),
    }
    return _render_template(_SETUP_TEMPLATE, replacements, ("@ROUND_DIR@",))


def render_thermal_structural_readback() -> str:
    return _render_template(_READBACK_TEMPLATE, {}, ("@ROUND_DIR@",))


# ---------------------------------------------------------------------------
# Workbench journal for two linked systems (Steady-State Thermal -> Static Structural)
# ---------------------------------------------------------------------------

_JOURNAL_TEMPLATE = r'''# CAE-AUTO generated Workbench journal: Steady-State Thermal -> Static Structural. ASCII only.
import os
import time
import traceback

ROUND_DIR = @ROUND_DIR@
PROJ_DIR = os.path.join(ROUND_DIR, "proj")
PROJ = os.path.join(PROJ_DIR, "proj.wbpj")
LOG = os.path.join(ROUND_DIR, "journal_log.txt")
GEOM_FILE = @GEOM_FILE@
SETUP_NAME = @SETUP_NAME@
READBACK_NAME = @READBACK_NAME@
SETUP_TIMEOUT_S = @SETUP_TIMEOUT_S@
FINALIZE_UPDATE = @FINALIZE_UPDATE@

THERMAL_TEMPLATE = "Steady-State Thermal"
STRUCTURAL_TEMPLATE = "Static Structural"


def log(text):
    try:
        fh = open(LOG, "a")
        fh.write((unicode(text) + u"\n").encode("utf-8"))
        fh.close()
    except Exception:
        pass


def read_text(path):
    fh = open(path, "r")
    try:
        return fh.read()
    finally:
        fh.close()


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def wait_for(path, timeout_s):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if os.path.isfile(path):
            return True
        time.sleep(0.5)
    return os.path.isfile(path)


def system_names():
    names = []
    for item in GetAllSystems():
        names.append(unicode(getattr(item, "Name", item)))
    return names


def log_components(sys_obj, label):
    for nm in ("Engineering Data", "Geometry", "Model", "Setup", "Solution", "Results", "Parameters"):
        try:
            comp = sys_obj.GetComponent(Name=nm)
            shared = "?"
            try:
                shared = unicode(IsComponentShared(Component=comp))
            except Exception as exc:
                shared = "ERR " + repr(exc)[:120]
            log("component %s / %s found shared=%s" % (label, nm, shared))
        except Exception as exc:
            log("component %s / %s absent: %s" % (label, nm, repr(exc)[:140]))


def main():
    t0 = time.time()
    if os.path.isdir(PROJ_DIR):
        raise RuntimeError("proj directory already exists: " + PROJ_DIR)
    os.makedirs(PROJ_DIR)
    log("----- journal start %s -----" % time.strftime("%Y-%m-%d %H:%M:%S"))
    log("ROUND_DIR=" + ROUND_DIR)

    # 1. Import STEP through Workbench: creates the geometry system.
    before = system_names()
    ImportFile(FilePath=GEOM_FILE)
    after = system_names()
    created = [name for name in after if name not in before]
    log("ImportFile new systems=" + repr(created))
    if not created:
        raise RuntimeError("ImportFile did not create a geometry system")
    geom_sys = GetSystem(Name=created[0])

    # 2. Source system: Steady-State Thermal from its template.
    thermal_tpl = GetTemplate(TemplateName=THERMAL_TEMPLATE, Solver="ANSYS")
    thermal = GetSystem(Name=thermal_tpl.CreateSystem().Name)
    log("[OK] created thermal system " + unicode(thermal.Name))
    src = geom_sys.GetComponent(Name="Geometry")
    dst = thermal.GetComponent(Name="Geometry")
    CreateSharesConnection(ReplaceComponent=dst, ComponentToShare=src)
    log("[OK] geometry shared into thermal system")
    Save(FilePath=PROJ, Overwrite=True)
    log("[OK] saved before thermal geometry update")
    thermal.Update()
    log("[OK] thermal target Update for geometry import completed in %.1fs" % (time.time() - t0))
    Save(FilePath=PROJ, Overwrite=True)
    write_text(os.path.join(ROUND_DIR, "workbench_thermal_system.txt"), unicode(thermal.Name))

    # 3. Linked downstream system: Static Structural created from the thermal
    #    system with the Workbench template+system call (same pattern as m0 l1).
    link_error = None
    static = None
    returned = None
    try:
        static_tpl = GetTemplate(TemplateName=STRUCTURAL_TEMPLATE, Solver="ANSYS")
        returned = CreateSystemFromTemplateAndSystem(Template=static_tpl, System=thermal)
        log("CreateSystemFromTemplateAndSystem returned %r" % (returned,))
        static_name = unicode(returned).rsplit(":", 1)[-1].strip()
        static = GetSystem(Name=static_name)
        log("[OK] created linked structural system " + unicode(static.Name))
    except Exception as exc:
        link_error = repr(exc)
        log("[FAIL] CreateSystemFromTemplateAndSystem: " + link_error + "\n" + traceback.format_exc())
        raise

    log("systems now=" + repr(system_names()))
    log_components(thermal, "thermal")
    log_components(static, "structural")
    write_text(
        os.path.join(ROUND_DIR, "workbench_link.txt"),
        "link_method=CreateSystemFromTemplateAndSystem\nreturned=%s\nthermal=%s\nstructural=%s\n"
        % (returned, thermal.Name, static.Name),
    )
    Save(FilePath=PROJ, Overwrite=True)

    # 4. Send the Mechanical setup through the shared Model container.
    model = static.GetContainer(ComponentName="Model")
    if model is None:
        model = thermal.GetContainer(ComponentName="Model")
    if model is None:
        raise RuntimeError("shared Model container is None")
    unit_code = read_text(os.path.join(ROUND_DIR, "unit_sync.py"))
    model.SendCommand(Language="Python", Command=unit_code)
    unit_path = os.path.join(ROUND_DIR, "unit_system.txt")
    if not wait_for(unit_path, 30):
        raise RuntimeError("unit system sync did not finish within 30s")
    unit_text = read_text(unit_path)
    log("[OK] unit_system " + unit_text.replace("\\n", " | "))
    if "after=StandardNMM" not in unit_text:
        raise RuntimeError("unit system sync failed: " + unit_text)
    setup_code = read_text(os.path.join(ROUND_DIR, SETUP_NAME))
    log("[..] sending Mechanical setup script, chars=%d" % len(setup_code))
    model.SendCommand(Language="Python", Command=setup_code)
    status_path = os.path.join(ROUND_DIR, "mech_status.txt")
    wait_for(status_path, SETUP_TIMEOUT_S)
    setup_status = read_text(status_path).strip() if os.path.isfile(status_path) else "NO_STATUS"
    log("Mechanical setup status=" + setup_status)
    if setup_status != "OK":
        raise RuntimeError("Mechanical setup did not finish OK")
    log("[OK] setup completed in %.1fs" % (time.time() - t0))
    model.Exit()
    log("[OK] model.Exit after setup")
    Save(FilePath=PROJ, Overwrite=True)

    if FINALIZE_UPDATE:
        t1 = time.time()
        thermal.Update()
        log("[OK] thermal.Update (solve/persist) completed in %.1fs" % (time.time() - t1))
        Save(FilePath=PROJ, Overwrite=True)
        t2 = time.time()
        static.Update()
        log("[OK] structural.Update (data transfer + solve/persist) completed in %.1fs" % (time.time() - t2))
        Save(FilePath=PROJ, Overwrite=True)

        if READBACK_NAME:
            readback_code = read_text(os.path.join(ROUND_DIR, READBACK_NAME))
            model.SendCommand(Language="Python", Command=readback_code)
            log("[..] readback script sent, chars=%d" % len(readback_code))
            got = wait_for(os.path.join(ROUND_DIR, "results_after_update.json"), SETUP_TIMEOUT_S)
            log("readback file present=%r" % (got,))
            if not got:
                raise RuntimeError(
                    "readback results_after_update.json not written within SETUP_TIMEOUT_S"
                )
            model.Exit()
            log("[OK] readback sent and model exited")
            Save(FilePath=PROJ, Overwrite=True)

    write_text(os.path.join(ROUND_DIR, "DONE"), "ok")
    log("----- journal DONE in %.1fs -----" % (time.time() - t0))


try:
    main()
except Exception as exc:
    log("[FAIL] " + repr(exc))
    try:
        log(traceback.format_exc())
    except Exception:
        pass
    write_text(os.path.join(ROUND_DIR, "FAILED"), repr(exc))
'''


def _iron_string(value: str | Path) -> str:
    text = str(value)
    if not text.isascii():
        raise ValueError(f"Workbench 批处理路径/模板必须为 ASCII: {text!r}")
    return json.dumps(text)


def render_thermal_structural_journal(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    setup_script_name: str = "mech_setup.py",
    readback_script_name: str | None = "mech_readback.py",
    setup_timeout_s: int = 420,
    finalize_update: bool = True,
) -> str:
    """Return an ASCII IronPython 2.7 Workbench journal linking thermal -> structural."""

    rdir = Path(round_dir).resolve()
    geom = Path(geometry_file).resolve()
    if not str(geom).isascii():
        raise ValueError(f"geometry_file 必须为 ASCII 路径: {geom}")
    if readback_script_name is not None and not finalize_update:
        raise ValueError("finalize_update=False 时不能提供 readback_script_name")
    replacements = {
        "@ROUND_DIR@": _iron_string(rdir),
        "@GEOM_FILE@": _iron_string(geom),
        "@SETUP_NAME@": _iron_string(setup_script_name),
        "@READBACK_NAME@": _iron_string(readback_script_name) if readback_script_name else "None",
        "@SETUP_TIMEOUT_S@": str(int(setup_timeout_s)),
        "@FINALIZE_UPDATE@": "True" if finalize_update else "False",
    }
    return _render_template(_JOURNAL_TEMPLATE, replacements, ())


def run_thermal_structural_coupled(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    config: ThermalStructuralSetup,
    mesh_options: MeshOptions | None = None,
    timeout_s: int = 1800,
    setup_timeout_s: int = 420,
    lease_timeout_s: float | None = None,
    version: str = "252",
    finalize_update: bool = True,
    diagnostic_only: bool = False,
    input_prepared: bool = False,
) -> WorkbenchBatchResult:
    """Run one real two-system Steady-State Thermal -> Static Structural job.

    Same lease/wrapper contract as ``run_workbench_mechanical_batch``: fresh
    ASCII round directory, ``SolverLease`` at the shared lock, RunWB2 ``-B -R``
    with stdout/stderr captured in the run directory, and DONE/FAILED markers.
    """

    if diagnostic_only and finalize_update:
        raise ValueError("diagnostic_only=True 需要 finalize_update=False")
    run_dir = Path(round_dir).resolve()
    if not str(run_dir).isascii():
        raise ValueError(f"run_dir 必须为 ASCII 路径: {run_dir}")
    if not input_prepared and run_dir.exists():
        raise FileExistsError(f"round_dir 已存在，拒绝覆盖旧证据: {run_dir}")
    geometry = Path(geometry_file).resolve()
    if not geometry.is_file():
        raise FileNotFoundError(f"geometry_file 不存在: {geometry}")
    if input_prepared:
        input_dir = run_dir / "input"
        if not run_dir.is_dir() or not input_dir.is_dir():
            raise FileNotFoundError(
                f"input_prepared=True 需要预先存在的 run_dir/input: {run_dir}"
            )
        staged_geometry = geometry
    else:
        pass
    setup_script = render_thermal_structural_setup(
        config, diagnostic_only=diagnostic_only, mesh_options=mesh_options
    )
    readback_script = render_thermal_structural_readback() if finalize_update else None
    if not input_prepared:
        run_dir.mkdir(parents=True)
        input_dir = run_dir / "input"
        input_dir.mkdir()
        staged_name = geometry.name if geometry.name.isascii() else f"model{geometry.suffix.lower()}"
        staged_geometry = input_dir / staged_name
        shutil.copy2(geometry, staged_geometry)

    def _substitute(text: str) -> str:
        return text.replace("@ROUND_DIR@", str(run_dir).replace("\\", "\\\\"))

    journal = render_thermal_structural_journal(
        run_dir,
        geometry_file=staged_geometry,
        readback_script_name="mech_readback.py" if readback_script is not None else None,
        setup_timeout_s=setup_timeout_s,
        finalize_update=finalize_update,
    )
    write_runner_scripts(
        run_dir,
        setup_text=_substitute(setup_script),
        readback_text=_substitute(readback_script) if readback_script is not None else None,
        journal_text=journal,
    )
    stdout_path = run_dir / "workbench_stdout.log"
    stderr_path = run_dir / "workbench_stderr.log"
    exe = workbench_executable(version)
    started = time.monotonic()
    timed_out = False
    deadline = started + float(timeout_s)
    lease_budget = float(timeout_s) if lease_timeout_s is None else float(lease_timeout_s)
    lease_started = time.monotonic()
    with SolverLease(
        f"cae_auto:{run_dir.name}",
        timeout_s=max(0.0, min(lease_budget, deadline - time.monotonic())),
    ):
        lease_acquired = time.monotonic()
        lease_wait_s = round(lease_acquired - lease_started, 3)
        remaining = deadline - time.monotonic()
        if remaining <= 0.0:
            raise TimeoutError("timeout budget exhausted while waiting for solver lease")
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            proc = subprocess.Popen(
                [str(exe), "-B", "-R", str(run_dir / "journal.wbjn")],
                cwd=str(run_dir),
                stdout=stdout,
                stderr=stderr,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                returncode = proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
                try:
                    returncode = proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        returncode = proc.wait(timeout=5)
                    except subprocess.TimeoutExpired as exc:
                        raise RuntimeError(
                            f"RunWB2 pid={proc.pid} did not exit after taskkill/kill"
                        ) from exc
    log_path = run_dir / "journal_log.txt"
    journal_log = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    solver_exec_s = round(time.monotonic() - lease_acquired, 3)
    return WorkbenchBatchResult(
        returncode=returncode,
        timed_out=timed_out,
        duration_s=round(time.monotonic() - started, 3),
        round_dir=str(run_dir),
        done=(run_dir / "DONE").is_file(),
        failed_marker=(run_dir / "FAILED").is_file(),
        journal_log=journal_log,
        stdout_path=str(stdout_path),
        stderr_path=str(stderr_path),
        lease_wait_s=lease_wait_s,
        solver_exec_s=solver_exec_s,
    )
