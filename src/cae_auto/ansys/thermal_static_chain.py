"""Steady-State Thermal -> Static Structural base chain (ANSYS v252).

Sequential one-way thermal -> structural coupling in one shared Mechanical model
inside a Workbench project with two linked systems:

* ``Steady-State Thermal`` (source system) -> ``Static Structural`` (downstream
  system created with ``CreateSystemFromTemplateAndSystem``, sharing Engineering
  Data / Geometry / Model; proven in ``thermal_structural.py`` / G5 report).
* Workbench creates ``Imported Load (Solution)`` -> ``Imported Body Temperature``
  in the static analysis; the temperature field comes only from this data
  transfer (never a hand-written static temperature load).
* The single fixed face selection is simultaneously the thermal fixed
  temperature face and the structural fixed support.
* Unified single-material card: E / nu / rho / k / cp written in place on the
  unique shared Engineering Data material (same API proven by
  ``mechanical_static_loads.apply_material_override`` for E/nu/rho and
  ``material_thermal_props`` for k/cp) and read back from the saved/reopened
  project.  Thermal expansion coefficient (alpha) is not part of the contract
  properties; the imported material's alpha stays untouched and is read back.
* Thermal side: one heat source (body internal heat generation from a total W
  and explicit volume, or face total heat flow W), optional explicit convection
  faces + film coefficient + ambient, remaining faces perfectly insulated.
* Structural side: gravity, zero or more forces, zero or more pressures.

All real launches go through :func:`run_thermal_static_chain`, a same-lease
wrapper (``G:\\ansys_work\\.cae_auto_solver.lock`` via ``SolverLease``, RunWB2
``-B -R``, fresh ASCII run dir, DONE/FAILED markers).  The Workbench journal is
the verified two-system journal from :mod:`thermal_structural`.
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .mechanical_static_loads import ForceLoad, GravityLoad, PressureLoad
from .mesh_script import MeshOptions, render_mesh_block
from .runtime import SolverLease, workbench_executable
from .thermal_structural import render_thermal_structural_journal
from .workbench_batch import WorkbenchBatchResult, render_unit_sync_script
from .run_staging import write_runner_scripts


def _finite(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _check_int_ids(name: str, ids: tuple[int, ...], *, allow_empty: bool) -> None:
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
class UnifiedMaterialOverride:
    """Explicit single-material card shared by the thermal and static analyses."""

    label: str
    youngs_modulus_Pa: float
    poisson_ratio: float
    density_kg_m3: float
    thermal_conductivity_W_mK: float
    specific_heat_J_kgK: float

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not isinstance(self.label, str) or not self.label.isascii() or not (1 <= len(self.label) <= 64):
            raise ValueError(f"material.label 必须是 1-64 字符 ASCII 标签，实际为 {self.label!r}")
        for name, value in (
            ("youngs_modulus_Pa", self.youngs_modulus_Pa),
            ("poisson_ratio", self.poisson_ratio),
            ("density_kg_m3", self.density_kg_m3),
            ("thermal_conductivity_W_mK", self.thermal_conductivity_W_mK),
            ("specific_heat_J_kgK", self.specific_heat_J_kgK),
        ):
            if not _finite(value):
                raise ValueError(f"material.{name} 必须是有限数，实际为 {value!r}")
        if float(self.youngs_modulus_Pa) <= 0.0:
            raise ValueError("material.youngs_modulus_Pa 必须大于 0")
        if not (-1.0 < float(self.poisson_ratio) < 0.5):
            raise ValueError("material.poisson_ratio 必须在 (-1, 0.5)")
        for name in ("density_kg_m3", "thermal_conductivity_W_mK", "specific_heat_J_kgK"):
            if float(getattr(self, name)) <= 0.0:
                raise ValueError(f"material.{name} 必须大于 0")


@dataclass(frozen=True)
class ThermalStaticChainSetup:
    """Declarative setup for the steady_thermal -> static_structural base chain.

    ``fixed_face_ids`` is one face selection used both as the thermal fixed
    temperature boundary (at ``temperature_C``) and as the structural Fixed
    Support.  ``reference_temperature_C`` is the Static Structural environment
    (stress-free) temperature.  ``material=None`` means the imported model
    default material is left unmodified; the resolver only allows that with an
    explicit ``allow_model_default_material=True`` opt-in.
    """

    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    element_size_mm: float = 2.0
    temperature_C: float = 25.0
    heat_flow_face_ids: tuple[int, ...] = ()
    heat_flow_W: float | None = None
    body_heat_power_W: float | None = None
    body_volume_m3: float | None = None
    convection_face_ids: tuple[int, ...] = ()
    ambient_C: float | None = None
    film_coefficient_W_m2K: float | None = None
    insulated_face_ids: tuple[int, ...] = ()
    reference_temperature_C: float = 25.0
    gravity: GravityLoad | None = None
    forces: tuple[ForceLoad, ...] = ()
    pressures: tuple[PressureLoad, ...] = ()
    material: UnifiedMaterialOverride | None = None
    suppress_inactive_bodies: bool = True
    result_prefix: str = "thermal_static_chain"

    def __post_init__(self) -> None:
        self.validate()

    @property
    def heat_generation_W_m3(self) -> float | None:
        if self.body_heat_power_W is None:
            return None
        assert self.body_volume_m3 is not None
        return float(self.body_heat_power_W) / float(self.body_volume_m3)

    def validate(self) -> None:
        _check_int_ids("active_body_indices", tuple(self.active_body_indices), allow_empty=False)
        _check_int_ids("fixed_face_ids", tuple(self.fixed_face_ids), allow_empty=False)
        _check_int_ids("heat_flow_face_ids", tuple(self.heat_flow_face_ids), allow_empty=True)
        _check_int_ids("convection_face_ids", tuple(self.convection_face_ids), allow_empty=True)
        _check_int_ids("insulated_face_ids", tuple(self.insulated_face_ids), allow_empty=True)

        if not isinstance(self.element_size_mm, (int, float)) or not _finite(self.element_size_mm) or self.element_size_mm <= 0.0:
            raise ValueError(f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}")
        if not _finite(self.temperature_C) or float(self.temperature_C) <= -273.15:
            raise ValueError(f"temperature_C 必须是高于绝对零度的有限数，实际为 {self.temperature_C!r}")
        if not _finite(self.reference_temperature_C) or float(self.reference_temperature_C) <= -273.15:
            raise ValueError(
                f"reference_temperature_C 必须是高于绝对零度的有限数，实际为 {self.reference_temperature_C!r}"
            )
        if not isinstance(self.result_prefix, str) or not re.fullmatch(r"[A-Za-z0-9_]+", self.result_prefix):
            raise ValueError("result_prefix 只能含 ASCII 字母数字下划线且非空")

        has_face_source = bool(self.heat_flow_face_ids) or self.heat_flow_W is not None
        has_body_source = self.body_heat_power_W is not None or self.body_volume_m3 is not None
        if has_face_source and has_body_source:
            raise ValueError("只支持一个热源：面热流(heat_flow_*)与体发热(body_heat_power_*)不能同时给出")
        if not has_face_source and not has_body_source:
            raise ValueError("至少需要一个热源：heat_flow_W 或 body_heat_power_W")
        if has_face_source:
            if not self.heat_flow_face_ids or self.heat_flow_W is None:
                raise ValueError("heat_flow_face_ids 与 heat_flow_W 必须成对给出")
            if not _finite(self.heat_flow_W) or float(self.heat_flow_W) == 0.0:
                raise ValueError(f"heat_flow_W 必须是非零有限数，实际为 {self.heat_flow_W!r}")
        else:
            if self.body_heat_power_W is None or self.body_volume_m3 is None:
                raise ValueError("体热源需要同时给出 body_heat_power_W 与 body_volume_m3")
            if not _finite(self.body_heat_power_W) or float(self.body_heat_power_W) <= 0.0:
                raise ValueError(f"body_heat_power_W 必须是有限正数，实际为 {self.body_heat_power_W!r}")
            if not _finite(self.body_volume_m3) or float(self.body_volume_m3) <= 0.0:
                raise ValueError(f"body_volume_m3 必须是有限正数，实际为 {self.body_volume_m3!r}")
            if len(self.active_body_indices) != 1:
                raise ValueError("体发热只支持恰好一个活动体")

        convection_enabled = (
            bool(self.convection_face_ids)
            or self.ambient_C is not None
            or self.film_coefficient_W_m2K is not None
        )
        if convection_enabled:
            if not self.convection_face_ids or self.ambient_C is None or self.film_coefficient_W_m2K is None:
                raise ValueError("convection_face_ids、ambient_C、film_coefficient_W_m2K 必须同时给出")
            if not _finite(self.ambient_C) or float(self.ambient_C) <= -273.15:
                raise ValueError(f"ambient_C 必须是高于绝对零度的有限数，实际为 {self.ambient_C!r}")
            if not _finite(self.film_coefficient_W_m2K) or float(self.film_coefficient_W_m2K) <= 0.0:
                raise ValueError(f"film_coefficient_W_m2K 必须是有限正数，实际为 {self.film_coefficient_W_m2K!r}")

        boundary_groups = {
            "fixed_temperature/fixed_support": set(self.fixed_face_ids),
            "heat_flow": set(self.heat_flow_face_ids),
            "convection": set(self.convection_face_ids),
            "insulated": set(self.insulated_face_ids),
        }
        names = list(boundary_groups.keys())
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                overlap = sorted(boundary_groups[names[i]] & boundary_groups[names[j]])
                if overlap:
                    raise ValueError(f"热边界面 ID 冲突: {names[i]} 与 {names[j]} 重叠 {overlap}")

        if not isinstance(self.forces, tuple):
            raise ValueError("forces 必须是 ForceLoad 元组")
        if not isinstance(self.pressures, tuple):
            raise ValueError("pressures 必须是 PressureLoad 元组")
        if self.gravity is None and not self.forces and not self.pressures:
            raise ValueError("至少需要 gravity / forces / pressures 之一（机械载荷）")
        if self.gravity is not None:
            self.gravity.validate()
        for force in self.forces:
            force.validate()
        for pressure in self.pressures:
            pressure.validate()
        if self.material is not None:
            self.material.validate()


# ---------------------------------------------------------------------------
# Mechanical setup script (shared model, two analyses, setup only)
# ---------------------------------------------------------------------------

_SETUP_TEMPLATE = r'''"""CAE-AUTO generated steady_thermal -> static_structural chain setup (IronPython 2.7)."""
import json
import math
import os
import re
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
TEMPERATURE_C = @TEMPERATURE_C@
HEAT_FLOW_ENABLED = @HEAT_FLOW_ENABLED@
HEAT_FLOW_FACE_IDS = @HEAT_FLOW_FACE_IDS@
HEAT_FLOW_W = @HEAT_FLOW_W@
BODY_POWER_ENABLED = @BODY_POWER_ENABLED@
BODY_HEAT_POWER_W = @BODY_HEAT_POWER_W@
BODY_VOLUME_M3 = @BODY_VOLUME_M3@
HEAT_GENERATION_W_M3 = @HEAT_GENERATION_W_M3@
CONVECTION_ENABLED = @CONVECTION_ENABLED@
CONVECTION_FACE_IDS = @CONVECTION_FACE_IDS@
AMBIENT_C = @AMBIENT_C@
FILM_COEFFICIENT_W_M2K = @FILM_COEFFICIENT_W_M2K@
INSULATED_FACE_IDS = @INSULATED_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
REFERENCE_TEMPERATURE_C = @REFERENCE_TEMPERATURE_C@
GRAVITY_ENABLED = @GRAVITY_ENABLED@
GRAVITY_ACCEL_VECTOR_M_S2 = @GRAVITY_ACCEL_VECTOR_M_S2@
FORCE_LOADS = @FORCE_LOADS@
PRESSURE_LOADS = @PRESSURE_LOADS@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_LABEL = @MATERIAL_LABEL@
MATERIAL_E_PA = @MATERIAL_E_PA@
MATERIAL_NU = @MATERIAL_NU@
MATERIAL_DENSITY = @MATERIAL_DENSITY@

MATERIAL_XML = @MATERIAL_XML@


def _prefer_engineering_data_material(model):
    if not MATERIAL_ENABLED:
        return
    name = MATERIAL_LABEL
    if not name:
        return
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if unicode(m.Name) == name]
    if len(matches) == 0:
        # thermal_static_chain keeps the imported model default material and its
        # CTE alpha (not present in the case contract); importing a fresh named
        # Engineering Data material would drop alpha and silently remove thermal
        # expansion.  apply_unified_material_override() then updates E/nu/rho/k/cp
        # in place on the existing material.
        return
    if len(matches) != 1:
        raise Exception(
            "cannot resolve Engineering Data named material %r (matches=%d)"
            % (name, len(matches))
        )
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    for body in bodies:
        body.Material = name
    try:
        model.Materials.RefreshMaterials()
    except Exception:
        pass
    assigned = sorted(set([unicode(b.Material) for b in bodies]))
    if assigned != [name]:
        raise Exception(
            "Engineering Data named material assignment mismatch: %r (expected %r)"
            % (assigned, [name])
        )
MATERIAL_K = @MATERIAL_K@
MATERIAL_CP = @MATERIAL_CP@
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


def mlog(text):
    fh = open(MLOG_PATH, "a")
    try:
        fh.write((clean(text) + u"\n").encode("utf-8"))
    finally:
        fh.close()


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


def diag_step(label, fn):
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


def heat_generation_unit_scale(unit_text):
    unit = clean(unit_text)
    if "W mm^-1 mm^-1 mm^-1" in unit or "W/mm^3" in unit:
        return 1e-9
    if "W m^-1 m^-1 m^-1" in unit or "W/m^3" in unit:
        return 1.0
    raise RuntimeError("unexpected heat generation unit: %r" % unit)


def film_unit_scale(unit_text):
    unit = clean(unit_text)
    if not ("C^-1" in unit or "K^-1" in unit):
        raise RuntimeError("unexpected film coefficient unit: %r" % unit)
    if "W mm^-1 mm^-1" in unit or "W mm^-2" in unit:
        return 1e-6
    if "W m^-1 m^-1" in unit or "W m^-2" in unit:
        return 1.0
    raise RuntimeError("unexpected film coefficient unit: %r" % unit)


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
        if ("imported" in k) or ("temperature" in k) or ("thermal" in k):
            row["props"] = probe_props(
                child,
                (
                    "Source", "SourceFile", "SourceProject", "SourceDesign",
                    "SourceSolution", "Environment", "LinkedAnalysis",
                    "ApplyAs", "Algorithm", "Mapping", "MappingControl",
                    "ScopingMethod", "Suppressed", "InputType",
                    "TransferTemperaturesDuringSolve", "SourceDimension",
                    "TransferStep", "ResultFile", "DeleteMappedDataFilesAfterImport",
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
    inventory = []
    for a in analyses:
        info = {
            "name": clean(getattr(a, "Name", "")),
            "kind": kind_of(a),
            "analysis_type": clean(getattr(a, "AnalysisType", "")),
            "localized_analysis_type": clean(getattr(a, "LocalizedAnalysisType", "")),
            "physics_type": clean(getattr(a, "PhysicsType", "")),
            "object_state": state_of(a),
        }
        inventory.append(info)
        # v252: every Analysis exposes generic Add* methods and AnalysisType is
        # "Static" for both; PhysicsType is the verified discriminator.
        physics = info["physics_type"].lower()
        localized = info["localized_analysis_type"].lower()
        is_thermal = (physics == "thermal") or (not physics and "thermal" in localized)
        is_structural = (physics == "mechanical") or (
            not physics and ("structural" in localized and "thermal" not in localized)
        )
        if is_thermal:
            if thermal is not None:
                raise RuntimeError("shared model contains more than one thermal analysis")
            thermal = a
        elif is_structural:
            if structural is not None:
                raise RuntimeError("shared model contains more than one structural analysis")
            structural = a
    RES["analyses_inventory"] = inventory
    if thermal is None:
        raise RuntimeError("no thermal analysis (PhysicsType=Thermal) found in shared model")
    if structural is None:
        raise RuntimeError("no structural analysis (PhysicsType=Mechanical) found in shared model")
    RES["thermal_analysis_name"] = clean(thermal.Name)
    RES["structural_analysis_name"] = clean(structural.Name)
    RES["analysis_count"] = str(len(analyses))
    return thermal, structural


def imported_group_snapshot(structural):
    groups = []
    for child in structural.Children:
        k = kind_of(child)
        if "imported" not in k.lower():
            continue
        row = {
            "kind": k,
            "name": clean(getattr(child, "Name", "")),
            "state": state_of(child),
            "props": probe_props(
                child,
                (
                    "Source", "SourceDimension", "TransferStep",
                    "TransferTemperaturesDuringSolve", "Suppressed",
                    "ResultFile", "DeleteMappedDataFilesAfterImport",
                ),
            ),
        }
        nested = []
        try:
            for sub in child.Children:
                nested.append({
                    "kind": kind_of(sub),
                    "name": clean(getattr(sub, "Name", "")),
                    "state": state_of(sub),
                })
        except Exception as exc:
            row["nested_error"] = repr(exc)
        row["children"] = nested
        groups.append(row)
    return groups


def read_material_values(material):
    out = {}
    d = material.GetAsDictionary()
    for key in d.keys():
        skey = clean(key)
        entry = d[key]
        if skey == "Density":
            try:
                out["density_unit"] = clean(entry["Density"][0])
                out["density_kg_m3"] = float(entry["Density"][1][0])
            except Exception as exc:
                out["density_parse_error"] = repr(exc)
        elif skey == "Isotropic Elasticity":
            try:
                out["youngs_modulus_unit"] = clean(entry["Young's Modulus"][0])
                out["youngs_modulus_Pa"] = float(entry["Young's Modulus"][1][0])
                out["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                out["elasticity_parse_error"] = repr(exc)
        elif skey == "Isotropic Thermal Conductivity":
            try:
                out["thermal_conductivity_unit"] = clean(entry["Thermal Conductivity"][0])
                out["thermal_conductivity_W_mK"] = float(entry["Thermal Conductivity"][1][0])
                out["thermal_conductivity_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
            except Exception as exc:
                out["thermal_conductivity_parse_error"] = repr(exc)
        elif skey == "Specific Heat Constant Pressure":
            try:
                out["specific_heat_unit"] = clean(entry["Specific Heat"][0])
                out["specific_heat_J_kgK"] = float(entry["Specific Heat"][1][0])
            except Exception as exc:
                out["specific_heat_parse_error"] = repr(exc)
        elif ("Secant Coefficient of Thermal Expansion" in skey) or ("Thermal Expansion" in skey):
            try:
                sub = entry["Coefficient of Thermal Expansion"]
                out["cte_key"] = skey
                out["cte_unit"] = clean(sub[0])
                out["cte_per_K"] = float(sub[1][0])
                if "Temperature" in entry:
                    out["cte_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
            except Exception as exc:
                out["cte_parse_error"] = repr(exc)
    return out


def _close(actual, expected, rel=1e-9, abs_tol=1e-12):
    return abs(float(actual) - float(expected)) <= max(abs_tol, rel * max(abs(float(actual)), abs(float(expected))))


def _set_variable(variable, value, label):
    try:
        extra_value = float(variable.GetAsDouble(1))
    except Exception:
        extra_value = None
    if extra_value is not None:
        raise RuntimeError(
            "variable for %s has more than one data point (GetAsDouble(1)=%r); "
            "refusing to overwrite only data point 0 of a multi-point table"
            % (label, extra_value)
        )
    variable.SetDoubleData(0, float(value))
    got = float(variable.GetAsDouble(0))
    if not _close(got, value):
        raise RuntimeError("Engineering Data immediate readback mismatch for %s: got %r requested %r" % (label, got, value))


def _find_variable(prop, names, fallback_index, label):
    datas = prop.MaterialPropertyDatas
    if int(datas.Count) != 1:
        raise RuntimeError("property %s has %d MaterialPropertyDatas rows; only one constant row is supported" % (label, int(datas.Count)))
    variables = datas.Item[0].Variables
    names_clean = [clean(v) for v in names]
    var_names = []
    for k in range(int(variables.Count)):
        v = variables.Item[k]
        vname = clean(v.Name)
        var_names.append(vname)
        if vname in names_clean:
            return v, k, var_names
    if fallback_index < int(variables.Count):
        return variables.Item[fallback_index], fallback_index, var_names
    raise RuntimeError("value variable for property %s not found; names=%r" % (label, var_names))


def apply_unified_material_override(model, bodies):
    record = {
        "mode": "modified_single_material_in_place",
        "requested_label": MATERIAL_LABEL,
        "requested": {
            "youngs_modulus_Pa": float(MATERIAL_E_PA),
            "poisson_ratio": float(MATERIAL_NU),
            "density_kg_m3": float(MATERIAL_DENSITY),
            "thermal_conductivity_W_mK": float(MATERIAL_K),
            "specific_heat_J_kgK": float(MATERIAL_CP),
        },
        "checks": {},
        "failed_checks": [],
        "readback_checks_passed": False,
    }
    material_names = sorted(set([clean(b.Material) for b in bodies]))
    record["body_materials"] = material_names
    if len(material_names) != 1:
        raise RuntimeError("single-material override requires one pre-existing material, got %r" % material_names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if clean(m.Name) == material_names[0]]
    record["material_count"] = len(materials)
    if len(matches) != 1:
        raise RuntimeError("cannot uniquely resolve material %r (matches=%d)" % (material_names[0], len(matches)))
    material = matches[0]
    record["workbench_material"] = material_names[0]
    before = read_material_values(material)
    record["before"] = before

    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    prop_names = []
    for i in range(int(mp.Count)):
        prop_names.append(clean(mp.Item[i].Name))
    record["eda_property_names"] = prop_names

    targets = (
        ("Density", ("Density",), 0, "density_kg_m3", "density", float(MATERIAL_DENSITY)),
        ("Elasticity", ("Young's Modulus",), 0, "youngs_modulus_Pa", "youngs_modulus_Pa", float(MATERIAL_E_PA)),
        ("Thermal Conductivity", ("Thermal Conductivity",), 0, "thermal_conductivity_W_mK", "thermal_conductivity_W_mK", float(MATERIAL_K)),
        ("Specific Heat", ("Specific Heat",), 0, "specific_heat_J_kgK", "specific_heat_J_kgK", float(MATERIAL_CP)),
    )
    ops = []
    hit = {"density": False, "elasticity_e": False, "elasticity_nu": False, "k": False, "cp": False}
    for prop_name, var_names, fallback, label, hit_key, value in targets:
        prop = None
        for i in range(int(mp.Count)):
            if clean(mp.Item[i].Name) == prop_name:
                prop = mp.Item[i]
                break
        if prop is None:
            raise RuntimeError("Engineering Data property %r not found; names=%r" % (prop_name, prop_names))
        variable, var_index, seen = _find_variable(prop, var_names, fallback, prop_name)
        _set_variable(variable, value, label)
        ops.append({
            "property": prop_name,
            "variable_name": clean(variable.Name),
            "variable_index": var_index,
            "variable_names": seen,
            "requested": value,
            "immediate_readback": float(variable.GetAsDouble(0)),
        })
        hit[hit_key] = True
        if prop_name == "Elasticity":
            nu_var, nu_index, nu_seen = _find_variable(prop, ("Poisson's Ratio",), 1, "Elasticity")
            _set_variable(nu_var, float(MATERIAL_NU), "poisson_ratio")
            ops.append({
                "property": prop_name,
                "variable_name": clean(nu_var.Name),
                "variable_index": nu_index,
                "variable_names": nu_seen,
                "requested": float(MATERIAL_NU),
                "immediate_readback": float(nu_var.GetAsDouble(0)),
            })
            hit["elasticity_nu"] = True
    record["property_ops"] = ops

    model.Materials.RefreshMaterials()
    after = read_material_values(material)
    record["after"] = after
    checks = record["checks"]
    checks["density_matches_request"] = _close(after.get("density_kg_m3", -1), float(MATERIAL_DENSITY))
    checks["youngs_modulus_matches_request"] = _close(after.get("youngs_modulus_Pa", -1), float(MATERIAL_E_PA))
    checks["poisson_ratio_matches_request"] = _close(after.get("poisson_ratio", -1), float(MATERIAL_NU), rel=0.0, abs_tol=1e-9)
    checks["k_matches_request"] = _close(after.get("thermal_conductivity_W_mK", -1), float(MATERIAL_K))
    checks["cp_matches_request"] = _close(after.get("specific_heat_J_kgK", -1), float(MATERIAL_CP))
    failed = sorted([k for k in checks.keys() if not checks[k]])
    record["failed_checks"] = failed
    record["readback_checks_passed"] = len(failed) == 0
    if failed:
        raise RuntimeError("unified material readback verification failed: %r (after=%r)" % (failed, after))
    return record


def default_material_record(model, bodies):
    record = {
        "mode": "model_default_unmodified",
        "active_material_names": sorted(set([clean(b.Material) for b in bodies])),
        "thermal_or_structural_overridden": False,
    }
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    record["material_count"] = len(materials)
    if len(materials) == 1:
        record["workbench_material"] = clean(materials[0].Name)
        record["readback"] = read_material_values(materials[0])
    return record


def configure_thermal(thermal, bodies, selection_enum):
    record = {}
    temp = thermal.AddTemperature()
    temp.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    set_field_output(temp.Magnitude, Quantity("%.12g [C]" % float(TEMPERATURE_C)))
    record["temperature"] = field_readback(temp.Magnitude)
    record["temperature_unit"] = clean(temp.Magnitude.Output.Unit)
    record["temperature_location_ids"] = selection_ids(temp.Location)
    expected = input_temperature_expected(record["temperature_unit"], TEMPERATURE_C)
    check_number(record["temperature"], expected, "temperature")

    if HEAT_FLOW_ENABLED:
        heat_flow = thermal.AddHeatFlow()
        heat_flow.Location = make_selection(HEAT_FLOW_FACE_IDS, selection_enum)
        try:
            heat_flow.DefineAs = LoadVariationType.ConstantOrHeatFlow
        except Exception as exc:
            record["heat_flow_define_as_error"] = repr(exc)
        set_field_output(heat_flow.Magnitude, Quantity(float(HEAT_FLOW_W), "W"))
        record["heat_flow"] = field_readback(heat_flow.Magnitude)
        record["heat_flow_unit"] = clean(heat_flow.Magnitude.Output.Unit)
        record["heat_flow_location_ids"] = selection_ids(heat_flow.Location)
        if record["heat_flow_unit"] != "W":
            raise RuntimeError("unexpected active power unit: %r" % record["heat_flow_unit"])
        check_number(record["heat_flow"], float(HEAT_FLOW_W), "heat_flow")

    if BODY_POWER_ENABLED:
        body = bodies[int(ACTIVE_BODY_INDICES[0])]
        body_geo_id = int(body.GetGeoBody().Id)
        heat_generation = thermal.AddInternalHeatGeneration()
        heat_generation.Location = make_selection([body_geo_id], selection_enum)
        hg_unit = clean(heat_generation.Magnitude.Output.Unit)
        hg_scale = heat_generation_unit_scale(hg_unit)
        hg_expected = float(HEAT_GENERATION_W_M3) * hg_scale
        set_field_output(
            heat_generation.Magnitude,
            Quantity(hg_expected, hg_unit),
        )
        record["internal_heat_generation"] = field_readback(heat_generation.Magnitude)
        record["internal_heat_generation_unit"] = clean(heat_generation.Magnitude.Output.Unit)
        record["internal_heat_generation_location_ids"] = selection_ids(heat_generation.Location)
        record["body_geo_id"] = body_geo_id
        record["body_volume_live"] = clean(getattr(body, "Volume", ""))
        if record["internal_heat_generation_unit"] != hg_unit:
            raise RuntimeError("unexpected heat generation unit: %r (expected %r)" % (record["internal_heat_generation_unit"], hg_unit))
        check_number(record["internal_heat_generation"], hg_expected, "internal_heat_generation")

    if CONVECTION_ENABLED:
        convection = thermal.AddConvection()
        convection.Location = make_selection(CONVECTION_FACE_IDS, selection_enum)
        film_unit = clean(convection.FilmCoefficient.Output.Unit)
        film_scale = film_unit_scale(film_unit)
        film_expected = float(FILM_COEFFICIENT_W_M2K) * film_scale
        set_field_output(convection.FilmCoefficient, Quantity(film_expected, film_unit))
        set_field_output(convection.AmbientTemperature, Quantity("%.12g [C]" % float(AMBIENT_C)))
        record["film_coefficient"] = field_readback(convection.FilmCoefficient)
        record["film_coefficient_unit"] = film_unit
        record["ambient_temperature"] = field_readback(convection.AmbientTemperature)
        record["ambient_temperature_unit"] = clean(convection.AmbientTemperature.Output.Unit)
        record["convection_location_ids"] = selection_ids(convection.Location)
        check_number(record["film_coefficient"], film_expected, "film_coefficient")
        expected = input_temperature_expected(record["ambient_temperature_unit"], AMBIENT_C)
        check_number(record["ambient_temperature"], expected, "ambient_temperature")

    if INSULATED_FACE_IDS:
        insulated = thermal.AddPerfectlyInsulated()
        insulated.Location = make_selection(INSULATED_FACE_IDS, selection_enum)
        record["insulated_location_ids"] = selection_ids(insulated.Location)
    RES["thermal_setup"] = record
    return record


def read_load_components(obj, names):
    out = {}
    for name in names:
        try:
            variable = getattr(obj, name).Output
            out[name] = [clean(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def set_force_components(obj, vector):
    try:
        obj.DefineBy = LoadDefineBy.Components
    except Exception:
        pass
    names = ("XComponent", "YComponent", "ZComponent")
    for index in range(3):
        field = getattr(obj, names[index])
        variable = field.Output
        if variable is None:
            raise RuntimeError("%s has no output variable" % names[index])
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(vector[index]), "N")]


def apply_gravity_load(analysis):
    gravity = analysis.AddEarthGravity()
    physical = [float(x) for x in GRAVITY_ACCEL_VECTOR_M_S2]
    # v252: raw EarthGravity component outputs are the negation of the applied
    # physical gravitational acceleration (verified in mechanical_static_loads).
    stored = [-physical[0], -physical[1], -physical[2]]
    names = ("XComponent", "YComponent", "ZComponent")
    for index in range(3):
        variable = getattr(gravity, names[index]).Output
        if variable is None:
            raise RuntimeError("%s has no output variable" % names[index])
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(stored[index]), "m/s^2")]
    record = {
        "load_type": "earth_gravity",
        "requested_acceleration_vector_m_s2": physical,
        "stored_field_outputs": stored,
        "field_output_readback": read_load_components(gravity, names),
    }
    for prop in ("Direction", "LoadVectorAssignment"):
        try:
            record[prop] = clean(getattr(gravity, prop))
        except Exception as exc:
            record[prop] = "ERR " + repr(exc)
    return record


def apply_force_loads(analysis, selection_enum):
    records = []
    for index in range(len(FORCE_LOADS)):
        item = FORCE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        vector = [float(x) for x in item["vector_N"]]
        force = analysis.AddForce()
        force.Location = make_selection(face_ids, selection_enum)
        set_force_components(force, vector)
        records.append({
            "load_index": index,
            "load_type": "force",
            "face_ids": face_ids,
            "requested_vector_N": vector,
            "field_output_readback": read_load_components(force, ("XComponent", "YComponent", "ZComponent")),
        })
    return records


def apply_pressure_loads(analysis, selection_enum):
    records = []
    for index in range(len(PRESSURE_LOADS)):
        item = PRESSURE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        magnitude = float(item["magnitude_Pa"])
        pressure = analysis.AddPressure()
        pressure.Location = make_selection(face_ids, selection_enum)
        pressure.Magnitude = Quantity(magnitude, "Pa")
        records.append({
            "load_index": index,
            "load_type": "pressure",
            "face_ids": face_ids,
            "requested_magnitude_Pa": magnitude,
            "field_output_readback": read_load_components(pressure, ("Magnitude",)),
        })
    return records


def configure_structural(structural, model, bodies, selection_enum):
    record = {}
    try:
        env_before = structural.EnvironmentTemperature
        record["environment_temperature_before"] = clean(env_before)
        record["environment_temperature_unit_before"] = clean(env_before.Unit)
    except Exception as exc:
        record["environment_temperature_before_error"] = repr(exc)

    structural.EnvironmentTemperature = Quantity(float(REFERENCE_TEMPERATURE_C), "C")
    env_after = structural.EnvironmentTemperature
    record["environment_temperature_after"] = clean(env_after)
    record["environment_temperature_unit_after"] = clean(env_after.Unit)
    expected = input_temperature_expected(record["environment_temperature_unit_after"], REFERENCE_TEMPERATURE_C)
    check_number(record["environment_temperature_after"], expected, "environment_temperature")

    body_records = []
    for index in ACTIVE_BODY_INDICES:
        body = bodies[index]
        body_records.append({
            "index": int(index),
            "name": clean(getattr(body, "Name", "")),
            "material": clean(getattr(body, "Material", "")),
            "thermal_strain_effects": probe_props(body, ("ThermalStrainEffects",)),
            "use_reference_temperature_by_body": probe_props(body, ("UseReferenceTemperatureByBody",)),
        })
    record["bodies"] = body_records

    fixed = structural.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    record["fixed_support_name"] = clean(fixed.Name)
    record["fixed_support_type"] = kind_of(fixed)
    record["fixed_support_state"] = state_of(fixed)
    record["fixed_support_location_ids"] = selection_ids(fixed.Location)

    if GRAVITY_ENABLED:
        record["gravity"] = apply_gravity_load(structural)
    record["force_loads"] = apply_force_loads(structural, selection_enum)
    record["pressure_loads"] = apply_pressure_loads(structural, selection_enum)

    solution = structural.Solution
    total = solution.AddTotalDeformation()
    try:
        total.Name = RESULT_PREFIX + "_TotalDeformation"
    except Exception:
        pass
    record["total_deformation_type"] = kind_of(total)

    stress = solution.AddEquivalentStress()
    try:
        stress.Name = RESULT_PREFIX + "_EquivalentStress"
    except Exception:
        pass
    record["equivalent_stress_type"] = kind_of(stress)

    reaction = solution.AddForceReaction()
    reaction.BoundaryConditionSelection = fixed
    try:
        reaction.Name = RESULT_PREFIX + "_ForceReaction"
    except Exception:
        pass
    record["reaction_type"] = kind_of(reaction)
    RES["structural_setup"] = record
    return record


def configure_solution_results(thermal):
    tsol = thermal.Solution
    temp = tsol.AddTemperature()
    try:
        temp.Name = RESULT_PREFIX + "_Temperature"
    except Exception:
        pass
    RES["result_objects"] = {
        "thermal_temperature_type": kind_of(temp),
    }


def do_mesh(model):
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
    for key, attr in (("nodes", "Nodes"), ("elements", "Elements")):
        try:
            stats[key] = clean(getattr(mesh, attr))
        except Exception as exc:
            stats[key] = "ERR " + repr(exc)
    RES["mesh"] = stats


def main():
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    RES["schema_version"] = "1.0"
    RES["generator"] = "thermal_static_chain"
    RES["diagnostic_only"] = bool(DIAGNOSTIC_ONLY)
    RES["wiring"] = "Steady-State Thermal -> Static Structural (Workbench linked systems)"
    RES["result_prefix"] = RESULT_PREFIX
    mlog("----- thermal_static_chain setup start (diagnostic_only=%s) -----" % DIAGNOSTIC_ONLY)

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

    # Material is written once on the unique shared Engineering Data material
    # before any load/mesh configuration so both analyses see the same card.
    if MATERIAL_ENABLED:
        RES["material"] = apply_unified_material_override(model, bodies)
    else:
        RES["material"] = default_material_record(model, bodies)

    thermal, structural = find_analyses(model)
    RES["children_before"] = {
        "thermal": child_snapshot(thermal, True),
        "structural": child_snapshot(structural, True),
    }
    link_groups = imported_group_snapshot(structural)
    RES["thermal_link"] = {
        "method": "CreateSystemFromTemplateAndSystem(Template=Static Structural, System=Steady-State Thermal)",
        "imported_group_count": len(link_groups),
        "imported_groups": link_groups,
    }
    if not DIAGNOSTIC_ONLY and not link_groups:
        raise RuntimeError(
            "structural analysis has no Imported Load (Solution) link from the thermal system; "
            "refusing to configure a static analysis without Workbench temperature transfer"
        )

    selection_enum = SelectionTypeEnum.GeometryEntities
    diag_step("configure thermal BCs", lambda: configure_thermal(thermal, bodies, selection_enum))
    diag_step("configure structural BCs", lambda: configure_structural(structural, model, bodies, selection_enum))
    diag_step("configure thermal results", lambda: configure_solution_results(thermal))
    diag_step("mesh", lambda: do_mesh(model))

    if not DIAGNOSTIC_ONLY:
        required = ("thermal_setup", "structural_setup", "mesh", "result_objects", "material", "thermal_link")
        missing = [key for key in required if key not in RES]
        if missing:
            raise RuntimeError("setup incomplete, missing sections: %r" % (missing,))
        ts = RES["thermal_setup"]
        if ts.get("temperature_location_ids") != [int(x) for x in FIXED_FACE_IDS]:
            raise RuntimeError("thermal Temperature location mismatch: %r" % ts.get("temperature_location_ids"))
        if HEAT_FLOW_ENABLED and ts.get("heat_flow_location_ids") != [int(x) for x in HEAT_FLOW_FACE_IDS]:
            raise RuntimeError("thermal Heat Flow location mismatch: %r" % ts.get("heat_flow_location_ids"))
        if BODY_POWER_ENABLED and "internal_heat_generation" not in ts:
            raise RuntimeError("body internal heat generation readback missing")
        if CONVECTION_ENABLED and ts.get("convection_location_ids") != [int(x) for x in CONVECTION_FACE_IDS]:
            raise RuntimeError("thermal Convection location mismatch: %r" % ts.get("convection_location_ids"))
        st = RES["structural_setup"]
        for key in ("environment_temperature_after", "fixed_support_state"):
            if key not in st:
                raise RuntimeError("structural setup missing %s" % key)
        if st["fixed_support_state"] != "FullyDefined":
            raise RuntimeError("FixedSupport is not FullyDefined: %r" % st["fixed_support_state"])
        if st["fixed_support_location_ids"] != [int(x) for x in FIXED_FACE_IDS]:
            raise RuntimeError("FixedSupport location mismatch: %r" % st["fixed_support_location_ids"])
        if MATERIAL_ENABLED and not RES["material"].get("readback_checks_passed"):
            raise RuntimeError("unified material readback checks did not pass")
        if RES["mesh"].get("mesh_use_adaptive_sizing_readback") != "False":
            raise RuntimeError("mesh adaptive sizing readback is not False")

    RES["children_after"] = {
        "thermal": child_snapshot(thermal, False),
        "structural": child_snapshot(structural, False),
    }
    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- thermal_static_chain setup OK -----")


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

_READBACK_TEMPLATE = r'''"""CAE-AUTO generated thermal_static_chain readback (IronPython 2.7)."""
import json
import os
import re

RD = os.path.normpath(r"@ROUND_DIR@")
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_E_PA = @MATERIAL_E_PA@
MATERIAL_NU = @MATERIAL_NU@
MATERIAL_DENSITY = @MATERIAL_DENSITY@
MATERIAL_K = @MATERIAL_K@
MATERIAL_CP = @MATERIAL_CP@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
RESULT_PREFIX = @RESULT_PREFIX@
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
    write_bytes(os.path.join(RD, name), json.dumps(data, ensure_ascii=True, sort_keys=True, indent=2).encode("utf-8"))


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
    unit = (match.group(2) or "mm").strip().lower()
    factors = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "um": 0.001, "micron": 0.001, "in": 25.4, "ft": 304.8}
    if unit not in factors:
        raise Exception("unsupported mesh.ElementSize unit %r in %r" % (unit, text))
    return value * factors[unit]


def material_record(mat):
    record = {"name": clean(mat.Name)}
    try:
        d = mat.GetAsDictionary()
    except Exception as exc:
        record["dictionary_error"] = repr(exc)
        return record
    for key in d.keys():
        skey = clean(key)
        entry = d[key]
        if skey == "Isotropic Thermal Conductivity":
            try:
                record["thermal_conductivity_unit"] = clean(entry["Thermal Conductivity"][0])
                record["thermal_conductivity_values"] = [float(v) for v in entry["Thermal Conductivity"][1]]
                record["thermal_conductivity_W_mK"] = record["thermal_conductivity_values"][0]
                record["thermal_conductivity_temperature_unit"] = clean(entry["Temperature"][0])
                record["thermal_conductivity_temperatures"] = [float(v) for v in entry["Temperature"][1]]
            except Exception as exc:
                record["thermal_conductivity_error"] = repr(exc)
        elif skey == "Specific Heat Constant Pressure":
            try:
                record["specific_heat_unit"] = clean(entry["Specific Heat"][0])
                record["specific_heat_values"] = [float(v) for v in entry["Specific Heat"][1]]
                record["specific_heat_J_kgK"] = record["specific_heat_values"][0]
            except Exception as exc:
                record["specific_heat_error"] = repr(exc)
        elif skey == "Density":
            try:
                record["density_unit"] = clean(entry["Density"][0])
                record["density_kg_m3"] = float(entry["Density"][1][0])
            except Exception as exc:
                record["density_error"] = repr(exc)
        elif skey == "Isotropic Elasticity":
            try:
                record["youngs_modulus_unit"] = clean(entry["Young's Modulus"][0])
                record["youngs_modulus_Pa"] = float(entry["Young's Modulus"][1][0])
                record["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                record["elasticity_error"] = repr(exc)
        elif ("Secant Coefficient of Thermal Expansion" in skey) or ("Thermal Expansion" in skey):
            try:
                sub = entry["Coefficient of Thermal Expansion"]
                record["cte_key"] = skey
                record["cte_unit"] = clean(sub[0])
                record["cte_per_K"] = float(sub[1][0])
                if "Temperature" in entry:
                    record["cte_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
            except Exception as exc:
                record["cte_error"] = repr(exc)
    return record


def _close(actual, expected, rel=1e-9):
    return abs(float(actual) - float(expected)) <= max(1e-12, rel * max(abs(float(actual)), abs(float(expected))))


def main():
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["schema_version"] = "1.0"
    OUT["generator"] = "thermal_static_chain"
    OUT["analysis_count"] = str(len(analyses))
    OUT["diagnostic_only"] = "false"
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["body_count"] = str(len(bodies))
    OUT["body_suppressed"] = " | ".join(
        ["%d:%s" % (index, clean(bodies[index].Suppressed)) for index in range(len(bodies))]
    )
    active_materials = sorted(set([
        clean(bodies[int(index)].Material)
        for index in ACTIVE_BODY_INDICES
        if int(index) >= 0 and int(index) < len(bodies)
    ]))
    OUT["active_material_names"] = " | ".join(active_materials)
    for analysis in analyses:
        physics = clean(getattr(analysis, "PhysicsType", "")).lower()
        localized = clean(getattr(analysis, "LocalizedAnalysisType", "")).lower()
        if physics == "thermal" or (not physics and "thermal" in localized):
            prefix = "thermal"
        elif physics == "mechanical" or "structural" in localized:
            prefix = "structural"
        else:
            prefix = physics or kind_of(analysis).lower()
        rec = {
            "prefix": prefix,
            "analysis_name": clean(analysis.Name),
            "analysis_type": clean(getattr(analysis, "AnalysisType", "")),
            "analysis_kind": kind_of(analysis),
            "physics_type": clean(getattr(analysis, "PhysicsType", "")),
            "localized_analysis_type": clean(getattr(analysis, "LocalizedAnalysisType", "")),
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
                    if "bodilytemperature" in clean(sub.get("kind", "")).lower() or "bodytemperature" in clean(sub.get("kind", "")).lower():
                        OUT["structural_imported_body_temperature_kind"] = sub.get("kind")
                        OUT["structural_imported_body_temperature_name"] = sub.get("name")
                        OUT["structural_imported_body_temperature_state"] = sub.get("state")
                        OUT["structural_imported_body_temperature_props"] = sub.get("props")
        for result in rec["results"]:
            k = result["kind"]
            tag = prefix + "_result_" + k
            OUT[tag + "_state"] = result["state"]
            for field in ("maximum", "minimum", "average", "total", "x_axis", "y_axis", "z_axis", "is_solved", "name"):
                if field in result:
                    OUT[tag + "_" + field] = result[field]

    # Mesh readback from the reopened shared model.
    mesh = model.Mesh
    mrec = {}
    try:
        adaptive = mesh.UseAdaptiveSizing
        raw = mesh.ElementSize
        mrec["element_size_readback"] = clean(raw)
        mrec["element_size_mm"] = parse_length_mm(raw)
        mrec["use_adaptive_sizing_readback"] = clean(adaptive)
        for key, attr in (("nodes", "Nodes"), ("elements", "Elements")):
            try:
                mrec[key] = clean(getattr(mesh, attr))
            except Exception as exc:
                mrec[key] = "ERR " + repr(exc)
        OUT["mesh"] = mrec
        OUT["mesh_element_size_mm"] = mrec["element_size_mm"]
        OUT["mesh_element_size_requested_mm"] = float(ELEMENT_SIZE_MM)
        OUT["mesh_element_size_readback"] = mrec["element_size_readback"]
        OUT["mesh_use_adaptive_sizing_readback"] = mrec["use_adaptive_sizing_readback"]
    except Exception as exc:
        OUT["mesh"] = {"error": repr(exc)}

    # Materials readback from the reopened project.
    try:
        materials_out = []
        for mat in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
            materials_out.append(material_record(mat))
        OUT["materials"] = materials_out
        OUT["material_count"] = len(materials_out)
        selected_material = {}
        if len(active_materials) == 1:
            for _mat in materials_out:
                if _mat.get("name") == active_materials[0]:
                    selected_material = _mat
                    break
        if not selected_material:
            selected_material = materials_out[0] if materials_out else {}
        OUT["material"] = selected_material
    except Exception as exc:
        OUT["materials_error"] = repr(exc)
        OUT["material"] = {}
    try:
        OUT["temperature_unit"] = clean(ExtAPI.DataModel.CurrentUnitFromQuantityName("Temperature"))
    except Exception as exc:
        OUT["temperature_unit"] = "ERR " + repr(exc)

    checks = {}
    checks["two_analyses"] = len(analyses) == 2
    checks["thermal_analysis_solved"] = OUT.get("thermal_analysis_state") == "Solved"
    checks["structural_analysis_solved"] = OUT.get("structural_analysis_state") == "Solved"
    checks["thermal_solution_solved"] = OUT.get("thermal_solution_state") == "Solved"
    checks["structural_solution_solved"] = OUT.get("structural_solution_state") == "Solved"
    checks["thermal_temperature_result_solved"] = OUT.get("thermal_result_TemperatureResult_state") == "Solved"
    checks["structural_total_deformation_solved"] = OUT.get("structural_result_TotalDeformation_state") == "Solved"
    checks["structural_equivalent_stress_solved"] = OUT.get("structural_result_EquivalentStress_state") == "Solved"
    checks["structural_force_reaction_solved"] = OUT.get("structural_result_ForceReaction_state") == "Solved"
    checks["structural_imported_body_temperature_solved"] = (
        OUT.get("structural_imported_body_temperature_state") == "Solved"
    )
    checks["mesh_adaptive_disabled"] = OUT.get("mesh_use_adaptive_sizing_readback") == "False"
    try:
        actual_size = float(OUT.get("mesh_element_size_mm"))
        checks["mesh_element_size_matches_request"] = abs(actual_size - float(ELEMENT_SIZE_MM)) <= max(1e-9, 1e-6 * abs(float(ELEMENT_SIZE_MM)))
    except Exception:
        checks["mesh_element_size_matches_request"] = False
    if MATERIAL_ENABLED:
        checks["single_material"] = (
            len(active_materials) == 1
            and any(_m.get("name") == active_materials[0] for _m in (OUT.get("materials") or []))
        )
        mat = OUT.get("material", {})
        checks["material_e_matches_request"] = "youngs_modulus_Pa" in mat and _close(mat["youngs_modulus_Pa"], float(MATERIAL_E_PA))
        checks["material_nu_matches_request"] = "poisson_ratio" in mat and _close(mat["poisson_ratio"], float(MATERIAL_NU))
        checks["material_density_matches_request"] = "density_kg_m3" in mat and _close(mat["density_kg_m3"], float(MATERIAL_DENSITY))
        checks["material_k_matches_request"] = "thermal_conductivity_W_mK" in mat and _close(mat["thermal_conductivity_W_mK"], float(MATERIAL_K))
        checks["material_cp_matches_request"] = "specific_heat_J_kgK" in mat and _close(mat["specific_heat_J_kgK"], float(MATERIAL_CP))
        checks["material_k_single_point"] = len(mat.get("thermal_conductivity_values", [])) == 1
        checks["material_cp_single_point"] = len(mat.get("specific_heat_values", [])) == 1
        checks["material_alpha_present"] = "cte_per_K" in mat
    OUT["checks"] = checks
    failed = sorted([k for k in checks.keys() if not checks[k]])
    OUT["failed_checks"] = failed
    error_flags = [OUT.get("error"), OUT.get("analysis_error"), OUT.get("materials_error")]
    if failed or any(error_flags):
        OUT["readback_status"] = "FAIL"
        if not OUT.get("error"):
            if failed:
                OUT["error"] = "readback checks failed: " + ", ".join(failed)
            else:
                OUT["error"] = "readback error flag set: " + repr([f for f in error_flags if f])
    else:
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


def render_thermal_static_chain_setup(
    config: ThermalStaticChainSetup,
    *,
    diagnostic_only: bool = False,
    mesh_options: MeshOptions | None = None,
) -> str:
    """Render the ASCII IronPython 2.7 setup for both analyses in the shared model."""

    config.validate()
    material = config.material
    gravity_enabled = config.gravity is not None
    gravity_vector = list(config.gravity.acceleration_vector_m_s2()) if config.gravity is not None else []
    force_payload = [
        {"face_ids": [int(i) for i in force.face_ids], "vector_N": [float(v) for v in force.vector_N]}
        for force in config.forces
    ]
    pressure_payload = [
        {"face_ids": [int(i) for i in pressure.face_ids], "magnitude_Pa": float(pressure.magnitude_Pa)}
        for pressure in config.pressures
    ]
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps([int(x) for x in config.active_body_indices]),
        "@SUPPRESS_INACTIVE@": "True" if config.suppress_inactive_bodies else "False",
        "@FIXED_FACE_IDS@": json.dumps([int(x) for x in config.fixed_face_ids]),
        "@TEMPERATURE_C@": repr(float(config.temperature_C)),
        "@HEAT_FLOW_ENABLED@": "True" if config.heat_flow_W is not None else "False",
        "@HEAT_FLOW_FACE_IDS@": json.dumps([int(x) for x in config.heat_flow_face_ids]),
        "@HEAT_FLOW_W@": repr(float(config.heat_flow_W)) if config.heat_flow_W is not None else "0.0",
        "@BODY_POWER_ENABLED@": "True" if config.body_heat_power_W is not None else "False",
        "@BODY_HEAT_POWER_W@": repr(float(config.body_heat_power_W)) if config.body_heat_power_W is not None else "0.0",
        "@BODY_VOLUME_M3@": repr(float(config.body_volume_m3)) if config.body_volume_m3 is not None else "0.0",
        "@HEAT_GENERATION_W_M3@": repr(float(config.heat_generation_W_m3)) if config.body_heat_power_W is not None else "0.0",
        "@CONVECTION_ENABLED@": "True" if config.film_coefficient_W_m2K is not None else "False",
        "@CONVECTION_FACE_IDS@": json.dumps([int(x) for x in config.convection_face_ids]),
        "@AMBIENT_C@": repr(float(config.ambient_C)) if config.ambient_C is not None else "0.0",
        "@FILM_COEFFICIENT_W_M2K@": repr(float(config.film_coefficient_W_m2K)) if config.film_coefficient_W_m2K is not None else "0.0",
        "@INSULATED_FACE_IDS@": json.dumps([int(x) for x in config.insulated_face_ids]),
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@REFERENCE_TEMPERATURE_C@": repr(float(config.reference_temperature_C)),
        "@GRAVITY_ENABLED@": "True" if gravity_enabled else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
        "@MATERIAL_ENABLED@": "True" if material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(material.label if material is not None else ""),
        "@MATERIAL_E_PA@": repr(float(material.youngs_modulus_Pa) if material is not None else 0.0),
        "@MATERIAL_NU@": repr(float(material.poisson_ratio) if material is not None else 0.0),
        "@MATERIAL_DENSITY@": repr(float(material.density_kg_m3) if material is not None else 0.0),
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(material)),
        "@MATERIAL_K@": repr(float(material.thermal_conductivity_W_mK) if material is not None else 0.0),
        "@MATERIAL_CP@": repr(float(material.specific_heat_J_kgK) if material is not None else 0.0),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@DIAGNOSTIC_ONLY@": "True" if diagnostic_only else "False",
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    return _render_template(_SETUP_TEMPLATE, replacements, ("@ROUND_DIR@",))


def render_thermal_static_chain_readback(config: ThermalStaticChainSetup) -> str:
    config.validate()
    material = config.material
    replacements = {
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@ACTIVE_BODY_INDICES@": json.dumps([int(x) for x in config.active_body_indices]),
        "@MATERIAL_ENABLED@": "True" if material is not None else "False",
        "@MATERIAL_E_PA@": repr(float(material.youngs_modulus_Pa) if material is not None else 0.0),
        "@MATERIAL_NU@": repr(float(material.poisson_ratio) if material is not None else 0.0),
        "@MATERIAL_DENSITY@": repr(float(material.density_kg_m3) if material is not None else 0.0),
        "@MATERIAL_K@": repr(float(material.thermal_conductivity_W_mK) if material is not None else 0.0),
        "@MATERIAL_CP@": repr(float(material.specific_heat_J_kgK) if material is not None else 0.0),
        "@FIXED_FACE_IDS@": json.dumps([int(x) for x in config.fixed_face_ids]),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
    }
    return _render_template(_READBACK_TEMPLATE, replacements, ("@ROUND_DIR@",))


def render_thermal_static_chain_journal(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    setup_script_name: str = "mech_setup.py",
    readback_script_name: str | None = "mech_readback.py",
    setup_timeout_s: int = 420,
    finalize_update: bool = True,
) -> str:
    """Render the verified two-system Workbench journal (thermal -> static)."""
    return render_thermal_structural_journal(
        round_dir,
        geometry_file=geometry_file,
        setup_script_name=setup_script_name,
        readback_script_name=readback_script_name,
        setup_timeout_s=setup_timeout_s,
        finalize_update=finalize_update,
    )


def run_thermal_static_chain(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    config: ThermalStaticChainSetup,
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

    Same lease/wrapper contract as ``run_thermal_structural_coupled``: fresh
    ASCII round directory, ``SolverLease`` at the shared lock, RunWB2 ``-B -R``
    with stdout/stderr captured in the run directory, DONE/FAILED markers.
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
    setup_script = render_thermal_static_chain_setup(
        config, diagnostic_only=diagnostic_only, mesh_options=mesh_options
    )
    readback_script = render_thermal_static_chain_readback(config) if finalize_update else None
    if not input_prepared:
        run_dir.mkdir(parents=True)
        input_dir = run_dir / "input"
        input_dir.mkdir()
        staged_name = geometry.name if geometry.name.isascii() else f"model{geometry.suffix.lower()}"
        staged_geometry = input_dir / staged_name
        shutil.copy2(geometry, staged_geometry)

    def _substitute(text: str) -> str:
        return text.replace("@ROUND_DIR@", str(run_dir).replace("\\", "\\\\"))

    journal = render_thermal_static_chain_journal(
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
