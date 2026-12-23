"""Static Structural -> Stress-Life fatigue Mechanical generator (ANSYS v252).

This module extends the verified static-loads setup generator with a Stress Life
Fatigue Tool.  It renders two ASCII IronPython 2.7 scripts:

* setup script (``render_mechanical_static_fatigue_setup``): static loads,
  fixed support, mesh (``UseAdaptiveSizing=False`` with readback), Engineering
  Data S-N curve overwrite on the active material, Fatigue Tool configuration,
  Life / Damage / Safety Factor result objects and ``model.Solve(True)``;
* readback script (``render_mechanical_static_fatigue_readback``): reopens the
  saved model and writes ``results_after_update.json`` with
  ``readback_status`` OK/FAIL, Material S-N table values, Fatigue Tool
  properties and result Maximum/Minimum.

Live v252 facts this implementation relies on (measured by
``tests/integration/run_fatigue_probe.py`` evidence, 2026-12-19):

* ``analysis.Solution.AddFatigueTool()`` works on a fresh Static Structural
  template and the default material has an unsuppressed Engineering Data
  ``S-N Curve`` property with 11 default rows.
* The S-N table variables are ``Alternating Stress`` (unit Pa, dependent),
  ``Cycles`` (unit empty, independent) and ``Mean Stress`` (unit Pa).
  ``MaterialPropertyDatas.Item[0].Variables.Item[j].SetDoubleData(row, value)``
  writes raw row values; ``RemoveRows(begin, end, sortedIndex)`` trims rows.
* ``FatigueTool`` properties accept the DataModel enums
  ``FatigueToolAnalysisType.StressLife``,
  ``FatigueLoadType.FullyReversed`` / ``ZeroBased`` / ``Ratio`` / ``HistoryData``,
  ``FatigueStressComponentType.FatigueToolSignedVonMises`` (mapping below),
  ``FatigueToolResultsInputType.Stress``, ``MeanStressTheoryType.NoneStress``.
  ``AddLife()`` / ``AddDamage()`` / ``AddSafetyFactor()`` return
  ``FatigueLife`` / ``FatigueDamage`` / ``FatigueSafetyFactor``.
* After solve, those objects are ``ObjectState == 'Solved'`` and their
  ``Maximum`` / ``Minimum`` Quantity text carries the numeric life (cycles),
  damage and safety factor.  The Mesh at 2 mm uses the same readback contract
  as the static generator.

Scope is intentionally the same narrow static-loads scope (single explicit
material E/nu/rho, one fixed support, gravity / force / pressure) plus
stress-life fatigue.  Other upstreams (harmonic / transient / random vibration)
can embed ``IRONPYTHON_FATIGUE_HELPERS`` and supply the constants documented in
that string; only the static upstream is verified by a real solve here.
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
from dataclasses import dataclass

from .mechanical_static import SingleMaterialOverride
from .mechanical_static_loads import MechanicalStaticLoadsSetup
from .mesh_script import MeshOptions, render_mesh_block

STRESS_UNIT_TO_PA: dict[str, float] = {
    "pa": 1.0,
    "kpa": 1.0e3,
    "mpa": 1.0e6,
    "gpa": 1.0e9,
    "n/m^2": 1.0,
    "n m^-2": 1.0,
    "n*m^-2": 1.0,
    "n/mm^2": 1.0e6,
    "n mm^-2": 1.0e6,
}

FATIGUE_LOADING_TYPE_ENUMS: dict[str, tuple[str, str]] = {
    "fully_reversed": ("FatigueLoadType", "FullyReversed"),
    "zero_based": ("FatigueLoadType", "ZeroBased"),
    "ratio": ("FatigueLoadType", "Ratio"),
    "history": ("FatigueLoadType", "HistoryData"),
}

FATIGUE_STRESS_COMPONENT_ENUMS: dict[str, tuple[str, str]] = {
    "signed_von_mises": ("FatigueStressComponentType", "FatigueToolSignedVonMises"),
    "von_mises": ("FatigueStressComponentType", "FatigueToolVon_Mises"),
    "max_principal": ("FatigueStressComponentType", "FatigueToolMaxPrincipal"),
    "abs_max_principal": ("FatigueStressComponentType", "FatigueToolAbsMaxPrincipal"),
    "max_shear": ("FatigueStressComponentType", "FatigueToolMaxShear"),
}

FATIGUE_FREQUENCY_SELECTION_ENUMS: dict[str, tuple[str, str]] = {
    "single": ("FatigueFrequencySelection", "SingleFrequency"),
    "multiple": ("FatigueFrequencySelection", "MultipleFrequency"),
    "sine_sweep": ("FatigueFrequencySelection", "SineSweep"),
}

FATIGUE_SPECTRAL_METHOD_ENUMS: dict[str, tuple[str, str]] = {
    "narrow_band": ("FatigueToolMethod", "NarrowBand"),
    "steinberg": ("FatigueToolMethod", "Steinberg"),
    "wirsching": ("FatigueToolMethod", "Wirsching"),
}

DEFAULT_INFINITE_LIFE_CYCLES = 1.0e9


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def loading_type_readback_label(loading_type: str) -> str:
    """Enum member name v252 reports back for a contract loading_type."""
    if loading_type not in FATIGUE_LOADING_TYPE_ENUMS:
        raise ValueError(f"不支持的 fatigue.loading_type: {loading_type!r}")
    return FATIGUE_LOADING_TYPE_ENUMS[loading_type][1]


def stress_component_readback_label(stress_component: str) -> str:
    """Enum member name v252 reports back for a contract stress_component."""
    if stress_component not in FATIGUE_STRESS_COMPONENT_ENUMS:
        raise ValueError(f"不支持的 fatigue.stress_component: {stress_component!r}")
    return FATIGUE_STRESS_COMPONENT_ENUMS[stress_component][1]


@dataclass(frozen=True)
class FatigueSnPoint:
    """One (alternating stress amplitude, cycles) point in Pa / cycles."""

    stress_amplitude_Pa: float
    cycles: float

    def validate(self) -> None:
        if not _finite_number(self.stress_amplitude_Pa) or self.stress_amplitude_Pa <= 0:
            raise ValueError(
                f"sn_curve.stress_amplitude_Pa 必须是有限正数；收到 {self.stress_amplitude_Pa!r}"
            )
        if not _finite_number(self.cycles) or self.cycles <= 0:
            raise ValueError(f"sn_curve.cycles 必须是有限正数；收到 {self.cycles!r}")


@dataclass(frozen=True)
class StressLifeFatigueConfig:
    """Normalized Stress-Life fatigue configuration rendered into Mechanical.

    ``sn_curve`` must contain at least two points with strictly increasing
    cycles (matching the contract ``FatigueSpec``).  Vibration/spectral fields
    are carried for later upstream reuse; the static resolver rejects them
    explicitly because a static load has no frequency/time exposure basis.
    """

    sn_curve: tuple[FatigueSnPoint, ...]
    loading_type: str = "fully_reversed"
    loading_ratio: float | None = None
    stress_component: str = "signed_von_mises"
    scale_factor: float = 1.0
    infinite_life_cycles: float | None = None
    exposure_duration_s: float | None = None
    frequency_selection: str | None = None
    spectral_method: str | None = None

    def validate(self) -> None:
        if not isinstance(self.sn_curve, tuple) or len(self.sn_curve) < 2:
            raise ValueError("fatigue.sn_curve 必须是至少 2 个点的元组")
        for index, point in enumerate(self.sn_curve):
            if not isinstance(point, FatigueSnPoint):
                raise ValueError(f"fatigue.sn_curve[{index}] 必须是 FatigueSnPoint")
            point.validate()
        cycles = [float(point.cycles) for point in self.sn_curve]
        if any(b <= a for a, b in zip(cycles, cycles[1:])):
            raise ValueError(f"fatigue.sn_curve.cycles 必须严格递增；收到 {cycles!r}")

        if self.loading_type not in FATIGUE_LOADING_TYPE_ENUMS:
            raise ValueError(
                f"不支持的 fatigue.loading_type: {self.loading_type!r}; "
                f"允许 {sorted(FATIGUE_LOADING_TYPE_ENUMS)}"
            )
        if self.loading_type == "ratio":
            if self.loading_ratio is None:
                raise ValueError("loading_type=ratio 需要 loading_ratio")
            if not _finite_number(self.loading_ratio) or not (-1.0 < float(self.loading_ratio) < 1.0):
                raise ValueError(f"loading_ratio 必须在 (-1, 1) 内；收到 {self.loading_ratio!r}")
        elif self.loading_ratio is not None:
            raise ValueError("loading_ratio 只允许用于 loading_type=ratio")

        if self.stress_component not in FATIGUE_STRESS_COMPONENT_ENUMS:
            raise ValueError(
                f"不支持的 fatigue.stress_component: {self.stress_component!r}; "
                f"允许 {sorted(FATIGUE_STRESS_COMPONENT_ENUMS)}"
            )
        if not _finite_number(self.scale_factor) or self.scale_factor <= 0:
            raise ValueError(f"fatigue.scale_factor 必须是有限正数；收到 {self.scale_factor!r}")
        if self.infinite_life_cycles is not None and (
            not _finite_number(self.infinite_life_cycles) or self.infinite_life_cycles <= 0
        ):
            raise ValueError(
                f"fatigue.infinite_life_cycles 必须是有限正数；收到 {self.infinite_life_cycles!r}"
            )
        if self.exposure_duration_s is not None and (
            not _finite_number(self.exposure_duration_s) or self.exposure_duration_s <= 0
        ):
            raise ValueError(
                f"fatigue.exposure_duration_s 必须是有限正数；收到 {self.exposure_duration_s!r}"
            )
        if self.frequency_selection is not None and self.frequency_selection not in FATIGUE_FREQUENCY_SELECTION_ENUMS:
            raise ValueError(
                f"不支持的 fatigue.frequency_selection: {self.frequency_selection!r}"
            )
        if self.spectral_method is not None and self.spectral_method not in FATIGUE_SPECTRAL_METHOD_ENUMS:
            raise ValueError(f"不支持的 fatigue.spectral_method: {self.spectral_method!r}")

    def requested_infinite_life_cycles(self) -> float | None:
        if self.infinite_life_cycles is None:
            return None
        return float(self.infinite_life_cycles)


@dataclass(frozen=True)
class StaticFatigueSetup:
    """Declarative input for one generated static -> stress-life script."""

    static: MechanicalStaticLoadsSetup
    fatigue: StressLifeFatigueConfig

    def validate(self) -> None:
        if not isinstance(self.static, MechanicalStaticLoadsSetup):
            raise ValueError("static 必须是 MechanicalStaticLoadsSetup")
        self.static.validate()
        if not isinstance(self.fatigue, StressLifeFatigueConfig):
            raise ValueError("fatigue 必须是 StressLifeFatigueConfig")
        self.fatigue.validate()


# Reusable IronPython helper fragment for fatigue attachment on other upstream
# solutions (harmonic / transient / random vibration).  The embedding script
# must define these globals BEFORE calling the helpers:
#   SN_CURVE_POINTS: [[stress_amplitude_Pa, cycles], ...]
#   FATIGUE_LOADING_TYPE: contract loading_type string
#   FATIGUE_LOADING_RATIO: float or None
#   FATIGUE_STRESS_COMPONENT: contract stress_component string
#   FATIGUE_SCALE_FACTOR: float
#   FATIGUE_INFINITE_LIFE: float or None
#   FATIGUE_EXPOSURE_DURATION_S: float or None
#   FATIGUE_FREQUENCY_SELECTION: string or None
#   FATIGUE_SPECTRAL_METHOD: string or None
IRONPYTHON_FATIGUE_HELPERS = r'''STRESS_UNIT_TO_PA = @STRESS_UNIT_TO_PA@
LOADING_TYPE_ENUMS = @LOADING_TYPE_ENUMS@
STRESS_COMPONENT_ENUMS = @STRESS_COMPONENT_ENUMS@
FREQUENCY_SELECTION_ENUMS = @FREQUENCY_SELECTION_ENUMS@
SPECTRAL_METHOD_ENUMS = @SPECTRAL_METHOD_ENUMS@


def to_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def safe_text(obj, name):
    try:
        return to_text(getattr(obj, name))
    except Exception as exc:
        return "ERR " + repr(exc)


def is_finite_number(value):
    return value == value and value != float("inf") and value != float("-inf")


def parse_number(value):
    text = to_text(value)
    match = re.match(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)", text)
    if not match:
        raise RuntimeError("cannot parse numeric value from %r" % (text,))
    number = float(match.group(1))
    if not is_finite_number(number):
        raise RuntimeError("non-finite numeric value %r" % (text,))
    return number


def enum_value(type_name, member_name):
    t = globals().get(type_name)
    if t is not None:
        try:
            return getattr(t, member_name)
        except Exception:
            pass
    try:
        mod = __import__("Ansys.Mechanical.DataModel.Enums", None, None, [type_name])
        t = getattr(mod, type_name)
        return getattr(t, member_name)
    except Exception as exc:
        raise RuntimeError("cannot resolve enum %s.%s: %r" % (type_name, member_name, exc))


def write_sn_curve(model, material, points):
    """Overwrite the active material's Engineering Data S-N Curve table."""
    n = len(points)
    if n < 2:
        raise RuntimeError("at least two S-N points are required")
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    sn_prop = None
    prop_names = []
    for i in range(int(mp.Count)):
        prop = mp.Item[i]
        name = to_text(prop.Name).strip()
        prop_names.append(name)
        tname = safe_text(prop, "TypeName").strip().lower()
        lname = name.lower()
        if lname == "s-n curve" or "s-n" in lname or "sn_curve" in tname:
            sn_prop = prop
            break
    if sn_prop is None:
        raise RuntimeError(
            "Engineering Data material %r has no S-N Curve property; properties=%r"
            % (to_text(material.Name), prop_names)
        )
    try:
        sn_prop.Suppressed = False
    except Exception:
        pass
    coll = sn_prop.MaterialPropertyDatas
    if int(coll.Count) < 1:
        raise RuntimeError("S-N Curve property has no table")
    table = coll.Item[0]
    rows = int(table.RowsCount)
    if rows > 0:
        table.RemoveRows(0, rows - 1, False)
    rows = int(table.RowsCount)
    if rows < n:
        table.AddRows(n - rows)
    rows = int(table.RowsCount)
    if rows > n:
        table.RemoveRows(n, rows - 1, False)
    rows = int(table.RowsCount)
    guard = 0
    while rows > n and guard < 1000:
        table.RemoveRows(rows - 1, rows - 1, False)
        new_rows = int(table.RowsCount)
        if new_rows >= rows:
            raise RuntimeError("cannot trim S-N Curve rows: rows=%d target=%d" % (rows, n))
        rows = new_rows
        guard += 1
    if rows != n:
        raise RuntimeError("S-N Curve row count is %d, expected %d" % (rows, n))

    stress_var = None
    cycles_var = None
    mean_var = None
    variables = []
    for j in range(int(table.Variables.Count)):
        v = table.Variables.Item[j]
        nm = to_text(v.Name).strip()
        lname = nm.lower()
        variables.append({"index": j, "name": nm, "unit": to_text(v.Unit)})
        if stress_var is None and ("alternating stress" in lname or "stress amplitude" in lname or lname == "stress"):
            stress_var = v
        elif cycles_var is None and lname in ("cycles", "cycle", "life"):
            cycles_var = v
        elif mean_var is None and "mean stress" in lname:
            mean_var = v
    if stress_var is None or cycles_var is None:
        raise RuntimeError("S-N Curve table variables not recognized: %r" % (variables,))
    stress_unit = to_text(stress_var.Unit).strip()
    factor = STRESS_UNIT_TO_PA.get(stress_unit.lower())
    if factor is None:
        raise RuntimeError("unsupported S-N Curve stress unit %r" % (stress_unit,))
    cycles_unit = to_text(cycles_var.Unit).strip()
    if cycles_unit.lower() not in ("", "cycles", "cycle", "dimensionless"):
        raise RuntimeError("unsupported S-N Curve cycles unit %r" % (cycles_unit,))

    for row in range(n):
        stress_value = float(points[row][0]) / factor
        cycles_value = float(points[row][1])
        stress_var.SetDoubleData(row, stress_value)
        cycles_var.SetDoubleData(row, cycles_value)
        if mean_var is not None:
            mean_var.SetDoubleData(row, 0.0)
    model.Materials.RefreshMaterials()

    actual_rows = int(table.RowsCount)
    if actual_rows != n:
        raise RuntimeError("S-N Curve row count after write is %d, expected %d" % (actual_rows, n))
    actual_pairs = []
    mean_values = []
    for row in range(n):
        stress_native = float(stress_var.GetAsDouble(row))
        cycles_read = float(cycles_var.GetAsDouble(row))
        actual_pairs.append((cycles_read, stress_native))
        if mean_var is not None:
            mean_values.append(float(mean_var.GetAsDouble(row)))
    expected_pairs = sorted([(float(p[1]), float(p[0]) / factor) for p in points])
    actual_sorted = sorted(actual_pairs)
    for index in range(n):
        exp_cycles, exp_stress = expected_pairs[index]
        got_cycles, got_stress = actual_sorted[index]
        if abs(got_cycles - exp_cycles) > max(1e-9, 1e-9 * abs(exp_cycles)):
            raise RuntimeError("S-N Curve cycles readback mismatch at sorted row %d: expected %r got %r"
                               % (index, exp_cycles, got_cycles))
        if abs(got_stress - exp_stress) > max(1e-9, 1e-9 * abs(exp_stress)):
            raise RuntimeError("S-N Curve stress readback mismatch at sorted row %d: expected %r got %r"
                               % (index, exp_stress, got_stress))
    readback_points = []
    for cycles_read, stress_native in actual_sorted:
        readback_points.append({
            "stress_amplitude_Pa": stress_native * factor,
            "cycles": cycles_read,
            "alternating_stress_value": stress_native,
            "cycles_unit": cycles_unit,
        })
    return {
        "row_count_before": None,
        "row_count_after": actual_rows,
        "stress_unit": stress_unit,
        "stress_unit_to_pa": factor,
        "cycles_unit": cycles_unit,
        "variables": variables,
        "requested_points": [{"stress_amplitude_Pa": float(p[0]), "cycles": float(p[1])} for p in points],
        "readback_points": readback_points,
        "mean_stress_values": mean_values,
    }


def configure_fatigue_tool(solution):
    """Create and configure the Stress Life Fatigue Tool and its 3 result objects."""
    fatigue = solution.AddFatigueTool()
    fatigue.AnalysisType = enum_value("FatigueToolAnalysisType", "StressLife")
    lt_type, lt_member = LOADING_TYPE_ENUMS[FATIGUE_LOADING_TYPE]
    fatigue.LoadingType = enum_value(lt_type, lt_member)
    if FATIGUE_LOADING_RATIO is not None:
        fatigue.LoadingRatio = float(FATIGUE_LOADING_RATIO)
    sc_type, sc_member = STRESS_COMPONENT_ENUMS[FATIGUE_STRESS_COMPONENT]
    fatigue.StressComponent = enum_value(sc_type, sc_member)
    fatigue.ResultsInput = enum_value("FatigueToolResultsInputType", "Stress")
    fatigue.MeanStressTheory = enum_value("MeanStressTheoryType", "NoneStress")
    fatigue.FatigueStrengthFactor = 1.0
    fatigue.ScaleFactor = float(FATIGUE_SCALE_FACTOR)
    if FATIGUE_INFINITE_LIFE is not None:
        fatigue.InfiniteLife = float(FATIGUE_INFINITE_LIFE)
    if FATIGUE_EXPOSURE_DURATION_S is not None:
        fatigue.ExposureDuration = Quantity(float(FATIGUE_EXPOSURE_DURATION_S), "s")
    if FATIGUE_FREQUENCY_SELECTION is not None:
        fs_type, fs_member = FREQUENCY_SELECTION_ENUMS[FATIGUE_FREQUENCY_SELECTION]
        fatigue.FrequencySelection = enum_value(fs_type, fs_member)
    if FATIGUE_SPECTRAL_METHOD is not None:
        sm_type, sm_member = SPECTRAL_METHOD_ENUMS[FATIGUE_SPECTRAL_METHOD]
        fatigue.MethodSelection = enum_value(sm_type, sm_member)
    life = fatigue.AddLife()
    damage = fatigue.AddDamage()
    safety_factor = fatigue.AddSafetyFactor()
    return fatigue, life, damage, safety_factor


def fatigue_tool_properties(fatigue):
    out = {}
    for attr in ("Name", "AnalysisType", "LoadingType", "LoadingRatio", "StressComponent",
                 "MeanStressTheory", "ScaleFactor", "FatigueStrengthFactor", "InfiniteLife",
                 "ResultsInput", "MethodSelection", "FrequencySelection", "ExposureDuration",
                 "Frequency", "HistoryDataLocation", "BinSize", "OneCycleIsEqualTo",
                 "UseQuickRainflowCounting", "ObjectState", "State"):
        out[attr] = safe_text(fatigue, attr)
    return out


def result_state(obj):
    return {
        "name": safe_text(obj, "Name"),
        "object_state": safe_text(obj, "ObjectState"),
        "state": safe_text(obj, "State"),
        "maximum": safe_text(obj, "Maximum"),
        "minimum": safe_text(obj, "Minimum"),
    }
'''


def _render_template_payload(config: StaticFatigueSetup) -> dict[str, str]:
    fatigue = config.fatigue
    enums = {
        "@STRESS_UNIT_TO_PA@": json.dumps(STRESS_UNIT_TO_PA, sort_keys=True),
        "@LOADING_TYPE_ENUMS@": json.dumps(
            {k: list(v) for k, v in FATIGUE_LOADING_TYPE_ENUMS.items()}, sort_keys=True
        ),
        "@STRESS_COMPONENT_ENUMS@": json.dumps(
            {k: list(v) for k, v in FATIGUE_STRESS_COMPONENT_ENUMS.items()}, sort_keys=True
        ),
        "@FREQUENCY_SELECTION_ENUMS@": json.dumps(
            {k: list(v) for k, v in FATIGUE_FREQUENCY_SELECTION_ENUMS.items()}, sort_keys=True
        ),
        "@SPECTRAL_METHOD_ENUMS@": json.dumps(
            {k: list(v) for k, v in FATIGUE_SPECTRAL_METHOD_ENUMS.items()}, sort_keys=True
        ),
    }
    helpers = IRONPYTHON_FATIGUE_HELPERS
    for token, value in enums.items():
        helpers = helpers.replace(token, value)
    return {"helpers": helpers}


def _fatigue_constants_script(config: StaticFatigueSetup) -> str:
    fatigue = config.fatigue
    sn_points = [
        [float(point.stress_amplitude_Pa), float(point.cycles)] for point in fatigue.sn_curve
    ]
    loading_ratio = fatigue.loading_ratio
    infinite_life = fatigue.requested_infinite_life_cycles()
    exposure = (
        float(fatigue.exposure_duration_s) if fatigue.exposure_duration_s is not None else None
    )
    lines = [
        "FATIGUE_LOADING_TYPE = " + json.dumps(fatigue.loading_type),
        "FATIGUE_LOADING_RATIO = "
        + (repr(float(loading_ratio)) if loading_ratio is not None else "None"),
        "FATIGUE_STRESS_COMPONENT = " + json.dumps(fatigue.stress_component),
        "FATIGUE_SCALE_FACTOR = " + repr(float(fatigue.scale_factor)),
        "FATIGUE_INFINITE_LIFE = " + (repr(float(infinite_life)) if infinite_life is not None else "None"),
        "FATIGUE_EXPOSURE_DURATION_S = " + (repr(float(exposure)) if exposure is not None else "None"),
        "FATIGUE_FREQUENCY_SELECTION = "
        + (json.dumps(fatigue.frequency_selection) if fatigue.frequency_selection is not None else "None"),
        "FATIGUE_SPECTRAL_METHOD = "
        + (json.dumps(fatigue.spectral_method) if fatigue.spectral_method is not None else "None"),
        "SN_CURVE_POINTS = " + json.dumps(sn_points),
    ]
    return "\n".join(lines)


_SETUP_MAIN_TEMPLATE = r'''RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
RESULT_PREFIX = @RESULT_PREFIX@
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
        xml_path = os.path.join(RD, "engineering_data_material.xml")
        fh = open(xml_path, "wb")
        try:
            fh.write(unicode(MATERIAL_XML).encode("utf-8"))
        finally:
            fh.close()
        model.Materials.Import(xml_path)
        try:
            model.Materials.RefreshMaterials()
        except Exception:
            pass
        materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
        matches = [m for m in materials if unicode(m.Name) == name]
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
GRAVITY_ENABLED = @GRAVITY_ENABLED@
GRAVITY_ACCEL_VECTOR_M_S2 = @GRAVITY_ACCEL_VECTOR_M_S2@
FORCE_LOADS = @FORCE_LOADS@
PRESSURE_LOADS = @PRESSURE_LOADS@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def set_field_components(obj, vector):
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


def read_load_components(obj, names):
    out = {}
    for name in names:
        try:
            variable = getattr(obj, name).Output
            out[name] = [to_text(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def make_selection(ids, selection_enum):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    selection.Ids = [int(item) for item in ids]
    return selection


def select_analysis(model):
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    if not analyses:
        analyses = [model.AddStaticStructuralAnalysis()]
    if len(analyses) != 1:
        raise RuntimeError("expected exactly one analysis, got %d" % len(analyses))
    return analyses[0]


_LENGTH_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_length_mm(raw):
    text = to_text(raw)
    match = _LENGTH_RE.match(text)
    if not match:
        raise Exception("cannot parse mesh.ElementSize readback: %r" % (text,))
    value = float(match.group(1))
    if not is_finite_number(value):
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


def apply_mesh(mesh):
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
    return {
        "mesh_element_size_mm": actual,
        "mesh_element_size_requested_mm": requested,
        "mesh_element_size_readback": to_text(raw),
        "mesh_use_adaptive_sizing_readback": to_text(adaptive),
    }


def find_active_material(model, bodies):
    names = sorted(set([unicode(b.Material) for b in bodies if not b.Suppressed]))
    if len(names) != 1:
        raise RuntimeError("single-material scope requires one active material, got %r" % names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if unicode(m.Name) == names[0]]
    if len(matches) != 1:
        raise RuntimeError("cannot uniquely resolve material %r (matches=%d)" % (names[0], len(matches)))
    return matches[0]


def apply_material_override(model, bodies):
    material = find_active_material(model, bodies)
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
        raise RuntimeError("material property objects missing: density=%s elasticity=%s" % (hit_density, hit_elasticity))
    model.Materials.RefreshMaterials()
    as_dict = material.GetAsDictionary()
    rho = float(as_dict["Density"]["Density"][1][0])
    ee = as_dict["Isotropic Elasticity"]
    e_read = float(ee["Young's Modulus"][1][0])
    nu_read = float(ee["Poisson's Ratio"][1][0])
    if abs(rho - MATERIAL_DENSITY) > 1e-9 * max(1.0, abs(MATERIAL_DENSITY)):
        raise RuntimeError("density verification failed: %r vs %r" % (rho, MATERIAL_DENSITY))
    if abs(e_read - MATERIAL_E_PA) > 1e-9 * max(1.0, abs(MATERIAL_E_PA)):
        raise RuntimeError("Young modulus verification failed: %r vs %r" % (e_read, MATERIAL_E_PA))
    if abs(nu_read - MATERIAL_NU) > 1e-9:
        raise RuntimeError("Poisson ratio verification failed: %r vs %r" % (nu_read, MATERIAL_NU))
    return material, {
        "mode": "modified_single_material_in_place",
        "requested_label": MATERIAL_LABEL,
        "workbench_material": unicode(material.Name),
        "youngs_modulus_Pa": e_read,
        "poisson_ratio": nu_read,
        "density_kg_m3": rho,
    }


def apply_gravity_load(analysis):
    gravity = analysis.AddEarthGravity()
    physical = [float(x) for x in GRAVITY_ACCEL_VECTOR_M_S2]
    # Live v252: raw EarthGravity component outputs are the negation of the physical
    # gravitational acceleration applied by the solver, so store the negated triplet.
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
        "act_constructor": "AddEarthGravity",
        "requested_acceleration_vector_m_s2": physical,
        "stored_field_outputs": stored,
        "field_output_readback": read_load_components(gravity, names),
    }
    visible = {}
    for name in names:
        try:
            visible[name] = to_text(gravity.GetPropertyValue(name))
        except Exception as exc:
            visible[name] = "ERR " + repr(exc)
    record["visible_property_readback"] = visible
    for prop in ("Direction", "LoadVectorAssignment"):
        record[prop] = safe_text(gravity, prop)
    return record


def apply_force_loads(analysis, selection_enum):
    records = []
    for index in range(len(FORCE_LOADS)):
        item = FORCE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        vector = [float(x) for x in item["vector_N"]]
        force = analysis.AddForce()
        force.Location = make_selection(face_ids, selection_enum)
        set_field_components(force, vector)
        record = {
            "load_index": index,
            "load_type": "force",
            "act_constructor": "AddForce",
            "face_ids": face_ids,
            "requested_vector_N": vector,
            "field_output_readback": read_load_components(force, ("XComponent", "YComponent", "ZComponent")),
        }
        record["define_by"] = safe_text(force, "DefineBy")
        records.append(record)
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
        record = {
            "load_index": index,
            "load_type": "pressure",
            "act_constructor": "AddPressure",
            "face_ids": face_ids,
            "requested_magnitude_Pa": magnitude,
            "field_output_readback": read_load_components(pressure, ("Magnitude",)),
        }
        for prop in ("DefineBy", "AppliedBy", "LoadedArea"):
            record[prop] = safe_text(pressure, prop)
        try:
            record["visible_magnitude_readback"] = to_text(pressure.GetPropertyValue("Magnitude"))
        except Exception as exc:
            record["visible_magnitude_readback"] = "ERR " + repr(exc)
        records.append(record)
    return records


def copy_solver_log(analysis, filename):
    folder = clean(analysis.SolverFilesDirectory)
    source = os.path.join(folder, "solve.out")
    if not os.path.isfile(source):
        raise Exception("solver log missing: %s" % source)
    fin = open(source, "rb")
    try:
        payload = fin.read()
    finally:
        fin.close()
    target = os.path.join(RD, filename)
    fout = open(target, "wb")
    try:
        fout.write(payload)
    finally:
        fout.close()
    return str(len(payload))


def main():
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported model")
    for index in ACTIVE_BODY_INDICES:
        if index >= len(bodies):
            raise RuntimeError("active body index out of range: %d" % index)

    suppressed = []
    if SUPPRESS_INACTIVE:
        for index in range(len(bodies)):
            if index not in ACTIVE_BODY_INDICES:
                bodies[index].Suppressed = True
                suppressed.append(index)

    if MATERIAL_ENABLED:
        material, material_record = apply_material_override(model, bodies)
    else:
        material = find_active_material(model, bodies)
        material_record = {"mode": "model_default_unmodified"}

    sn_record = write_sn_curve(model, material, SN_CURVE_POINTS)

    active_masses = []
    for index in ACTIVE_BODY_INDICES:
        entry = {"body_index": index}
        entry["mass"] = safe_text(bodies[index], "Mass")
        active_masses.append(entry)

    analysis = select_analysis(model)
    selection_enum = SelectionTypeEnum.GeometryEntities

    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)

    gravity_record = None
    if GRAVITY_ENABLED:
        gravity_record = apply_gravity_load(analysis)
    force_records = apply_force_loads(analysis, selection_enum)
    pressure_records = apply_pressure_loads(analysis, selection_enum)

    mesh = model.Mesh
    mesh_info = apply_mesh(mesh)

    solution = analysis.Solution
    deformation = solution.AddTotalDeformation()
    stress = solution.AddEquivalentStress()
    reaction = solution.AddForceReaction()
    reaction.BoundaryConditionSelection = fixed
    fatigue, life, damage, safety_factor = configure_fatigue_tool(solution)
    fatigue_props_before = fatigue_tool_properties(fatigue)
    fatigue_pre = {
        "fatigue": result_state(fatigue),
        "life": result_state(life),
        "damage": result_state(damage),
        "safety_factor": result_state(safety_factor),
    }

    solve_started = time.time()
    model.Solve(True)
    solve_wall_seconds = time.time() - solve_started

    analysis_state = safe_text(analysis, "ObjectState")
    solution_status = safe_text(solution, "Status")
    solution_state = safe_text(solution, "ObjectState")
    if analysis_state != "Solved":
        raise RuntimeError("analysis ObjectState after solve is %r, expected 'Solved'" % (analysis_state,))
    if solution_state != "Solved":
        raise RuntimeError("solution ObjectState after solve is %r, expected 'Solved'" % (solution_state,))
    fatigue_object_state = safe_text(fatigue, "ObjectState")
    if fatigue_object_state != "Solved":
        raise RuntimeError("FatigueTool ObjectState after solve is %r, expected 'Solved'" % (fatigue_object_state,))

    result_objects = [("life", life), ("damage", damage), ("safety_factor", safety_factor)]
    fatigue_post = {"fatigue": result_state(fatigue)}
    numeric = {}
    for label, obj in result_objects:
        state = safe_text(obj, "ObjectState")
        if state != "Solved":
            raise RuntimeError("fatigue result %s ObjectState after solve is %r, expected 'Solved'" % (label, state))
        rec = result_state(obj)
        fatigue_post[label] = rec
        numeric[label] = {
            "maximum": parse_number(rec["maximum"]),
            "minimum": parse_number(rec["minimum"]),
            "maximum_readback": rec["maximum"],
            "minimum_readback": rec["minimum"],
        }
    if numeric["life"]["maximum"] <= 0 or numeric["life"]["minimum"] <= 0:
        raise RuntimeError("fatigue life must be positive: %r" % (numeric["life"],))
    if numeric["damage"]["maximum"] < 0 or numeric["damage"]["minimum"] < 0:
        raise RuntimeError("fatigue damage must be non-negative: %r" % (numeric["damage"],))
    if numeric["safety_factor"]["maximum"] <= 0 or numeric["safety_factor"]["minimum"] <= 0:
        raise RuntimeError("fatigue safety factor must be positive: %r" % (numeric["safety_factor"],))

    log_bytes = copy_solver_log(analysis, "solve_out_fatigue.txt")
    fatigue_rate = fatigue_tool_properties(fatigue)
    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "generator": "mechanical_static_fatigue",
        "result_prefix": RESULT_PREFIX,
        "material_mode": material_record["mode"],
        "material": material_record,
        "active_body_indices": list(ACTIVE_BODY_INDICES),
        "active_body_masses": active_masses,
        "suppressed_body_indices": suppressed,
        "fixed_face_ids": list(FIXED_FACE_IDS),
        "element_size_mm": ELEMENT_SIZE_MM,
        "mesh_element_size_mm": mesh_info["mesh_element_size_mm"],
        "mesh_element_size_requested_mm": mesh_info["mesh_element_size_requested_mm"],
        "mesh_element_size_readback": mesh_info["mesh_element_size_readback"],
        "mesh_use_adaptive_sizing_readback": mesh_info["mesh_use_adaptive_sizing_readback"],
        "gravity_enabled": bool(GRAVITY_ENABLED),
        "gravity": gravity_record,
        "force_load_count": len(force_records),
        "force_loads": force_records,
        "pressure_load_count": len(pressure_records),
        "pressure_loads": pressure_records,
        "max_total_deformation": to_text(deformation.Maximum),
        "max_equivalent_stress": to_text(stress.Maximum),
        "deformation_min": to_text(deformation.Minimum),
        "stress_min": to_text(stress.Minimum),
        "reaction_total": to_text(reaction.Total),
        "reaction_x": to_text(reaction.XAxis),
        "reaction_y": to_text(reaction.YAxis),
        "reaction_z": to_text(reaction.ZAxis),
        "fatigue_method": "stress_life",
        "fatigue_loading_type": FATIGUE_LOADING_TYPE,
        "fatigue_loading_type_readback": fatigue_rate["LoadingType"],
        "fatigue_loading_ratio": FATIGUE_LOADING_RATIO,
        "fatigue_loading_ratio_readback": fatigue_rate["LoadingRatio"],
        "fatigue_stress_component": FATIGUE_STRESS_COMPONENT,
        "fatigue_stress_component_readback": fatigue_rate["StressComponent"],
        "fatigue_scale_factor": float(FATIGUE_SCALE_FACTOR),
        "fatigue_scale_factor_readback": fatigue_rate["ScaleFactor"],
        "fatigue_infinite_life_cycles": FATIGUE_INFINITE_LIFE,
        "fatigue_infinite_life_readback": fatigue_rate["InfiniteLife"],
        "fatigue_fatigue_strength_factor": 1.0,
        "fatigue_fatigue_strength_factor_readback": fatigue_rate["FatigueStrengthFactor"],
        "fatigue_mean_stress_theory": fatigue_rate["MeanStressTheory"],
        "fatigue_results_input": fatigue_rate["ResultsInput"],
        "fatigue_analysis_type_readback": fatigue_rate["AnalysisType"],
        "fatigue_tool_created": True,
        "fatigue_tool_state_before_solve": fatigue_pre["fatigue"]["object_state"],
        "fatigue_tool_state_after_solve": fatigue_post["fatigue"]["object_state"],
        "fatigue_tool_properties_before_solve": fatigue_props_before,
        "fatigue_tool_properties_after_solve": fatigue_rate,
        "fatigue_analysis_state_after_solve": analysis_state,
        "fatigue_solution_status_after_solve": solution_status,
        "fatigue_solution_state_after_solve": solution_state,
        "fatigue_solve_wall_seconds": solve_wall_seconds,
        "fatigue_solve_driver": "model.Solve(True)",
        "sn_curve_row_count": sn_record["row_count_after"],
        "sn_curve_stress_unit": sn_record["stress_unit"],
        "sn_curve_cycles_unit": sn_record["cycles_unit"],
        "sn_curve_points_requested": sn_record["requested_points"],
        "sn_curve_points_readback": sn_record["readback_points"],
        "sn_curve_mean_stress_values": sn_record["mean_stress_values"],
        "fatigue_results_before_solve": fatigue_pre,
        "fatigue_results_after_solve": fatigue_post,
        "fatigue_life_maximum_cycles": numeric["life"]["maximum"],
        "fatigue_life_minimum_cycles": numeric["life"]["minimum"],
        "fatigue_life_maximum_readback": numeric["life"]["maximum_readback"],
        "fatigue_life_minimum_readback": numeric["life"]["minimum_readback"],
        "fatigue_damage_maximum": numeric["damage"]["maximum"],
        "fatigue_damage_minimum": numeric["damage"]["minimum"],
        "fatigue_damage_maximum_readback": numeric["damage"]["maximum_readback"],
        "fatigue_damage_minimum_readback": numeric["damage"]["minimum_readback"],
        "fatigue_safety_factor_maximum": numeric["safety_factor"]["maximum"],
        "fatigue_safety_factor_minimum": numeric["safety_factor"]["minimum"],
        "fatigue_safety_factor_maximum_readback": numeric["safety_factor"]["maximum_readback"],
        "fatigue_safety_factor_minimum_readback": numeric["safety_factor"]["minimum_readback"],
        "copied_solve_out_fatigue.txt": log_bytes,
        "setup_complete": "1",
        "readback_status": "OK",
    }
    write_text(RESULT_PATH, json.dumps(result, ensure_ascii=True, sort_keys=True))


try:
    main()
    status = "OK"
except Exception as exc:
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


_READBACK_TEMPLATE = r'''"""CAE-AUTO static -> fatigue readback after Workbench update (IronPython 2.7)."""
import json
import os
import re
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "results_after_update.json")

EXPECTED_LOADING_TYPE_READBACK = @EXPECTED_LOADING_TYPE_READBACK@
EXPECTED_STRESS_COMPONENT_READBACK = @EXPECTED_STRESS_COMPONENT_READBACK@
EXPECTED_SCALE_FACTOR = @EXPECTED_SCALE_FACTOR@
EXPECTED_LOADING_RATIO = @EXPECTED_LOADING_RATIO@
EXPECTED_INFINITE_LIFE = @EXPECTED_INFINITE_LIFE@
EXPECTED_SN_PAIRS = @EXPECTED_SN_PAIRS@
EXPECTED_SN_ROW_COUNT = @EXPECTED_SN_ROW_COUNT@
STRESS_UNIT_TO_PA = @STRESS_UNIT_TO_PA@

OUT = {
    "analysis_count": 0,
    "results": [],
    "children": [],
    "materials": [],
    "fatigue_tool": None,
    "sn_curve_readback": None,
    "checks": {},
}


def to_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def safe_text(obj, name):
    try:
        return to_text(getattr(obj, name))
    except Exception as exc:
        return "ERR " + repr(exc)


def kind_of(obj):
    try:
        return obj.GetType().Name
    except Exception:
        return "Object"


def is_finite_number(value):
    return value == value and value != float("inf") and value != float("-inf")


def parse_number(value):
    text = to_text(value)
    match = re.match(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)", text)
    if not match:
        raise RuntimeError("cannot parse numeric value from %r" % (text,))
    number = float(match.group(1))
    if not is_finite_number(number):
        raise RuntimeError("non-finite numeric value %r" % (text,))
    return number


def approx(a, b):
    return abs(a - b) <= max(1e-9, 1e-9 * max(abs(a), abs(b)))


def dump_table(table):
    out = {"rows": int(table.RowsCount), "variables": []}
    for j in range(int(table.Variables.Count)):
        v = table.Variables.Item[j]
        item = {"name": to_text(v.Name), "unit": to_text(v.Unit), "values": []}
        for r in range(int(table.RowsCount)):
            try:
                item["values"].append(to_text(v.GetAsDouble(r)))
            except Exception as exc:
                item["values"].append("ERR " + repr(exc))
        out["variables"].append(item)
    return out


def row_of(obj):
    row = {"kind": kind_of(obj), "name": safe_text(obj, "Name"),
           "state": safe_text(obj, "ObjectState"), "status_attr": safe_text(obj, "State")}
    for attr in ("Maximum", "Minimum", "Total", "XAxis", "YAxis", "ZAxis", "DesignLife",
                 "AverageAcrossBodies", "Method"):
        try:
            row[attr.lower()] = to_text(getattr(obj, attr))
        except Exception:
            pass
    return row


def collect_solution_rows(solution, out):
    for child in solution.Children:
        kind = kind_of(child)
        if kind in ("Comment", "Image"):
            continue
        out["results"].append(row_of(child))
        if kind == "FatigueTool":
            properties = {}
            for attr in ("Name", "AnalysisType", "LoadingType", "LoadingRatio", "StressComponent",
                         "MeanStressTheory", "ScaleFactor", "FatigueStrengthFactor", "InfiniteLife",
                         "ResultsInput", "MethodSelection", "FrequencySelection", "ExposureDuration",
                         "Frequency", "HistoryDataLocation", "BinSize", "OneCycleIsEqualTo",
                         "UseQuickRainflowCounting", "ObjectState", "State"):
                properties[attr] = safe_text(child, attr)
            out["fatigue_tool"] = {"kind": kind, "name": safe_text(child, "Name"),
                                    "state": safe_text(child, "ObjectState"),
                                    "properties": properties}
            for fchild in child.Children:
                fkind = kind_of(fchild)
                if fkind in ("Comment", "Image"):
                    continue
                out["results"].append(row_of(fchild))


def read_sn_curve(model, out):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    active_names = sorted(set([to_text(b.Material).strip() for b in bodies if not b.Suppressed]))
    out["active_material_names"] = " | ".join(active_names)
    if len(active_names) != 1:
        raise RuntimeError("active material scope expected exactly one material, got %r" % (active_names,))
    active_name = active_names[0]
    for material in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
        material_name = to_text(material.Name).strip()
        mrow = {"name": material_name, "is_active": material_name == active_name, "properties": []}
        eda = material.GetEngineeringDataMaterial()
        mp = eda.MaterialProperties
        for i in range(int(mp.Count)):
            prop = mp.Item[i]
            pname = to_text(prop.Name)
            if pname in ("S-N Curve", "Density", "Elasticity", "Tensile Yield Strength",
                         "Tensile Ultimate Strength"):
                pinfo = {"name": pname, "type_name": safe_text(prop, "TypeName"),
                         "suppressed": safe_text(prop, "Suppressed"), "tables": []}
                try:
                    coll = prop.MaterialPropertyDatas
                    for t in range(int(coll.Count)):
                        pinfo["tables"].append(dump_table(coll.Item[t]))
                except Exception as exc:
                    pinfo["tables_error"] = repr(exc)
                mrow["properties"].append(pinfo)
        out["materials"].append(mrow)
        if material_name == active_name and out["sn_curve_readback"] is None:
            for prop in mrow["properties"]:
                if prop["name"] != "S-N Curve" or not prop.get("tables"):
                    continue
                table = prop["tables"][0]
                stress_entry = None
                cycles_entry = None
                for var in table["variables"]:
                    lname = var["name"].strip().lower()
                    if stress_entry is None and ("alternating stress" in lname or "stress amplitude" in lname or lname == "stress"):
                        stress_entry = var
                    elif cycles_entry is None and lname in ("cycles", "cycle", "life"):
                        cycles_entry = var
                if stress_entry is None or cycles_entry is None:
                    out["sn_curve_readback"] = {
                        "error": "S-N Curve variables not recognized",
                        "raw": table,
                    }
                    continue
                factor = STRESS_UNIT_TO_PA.get(stress_entry["unit"].strip().lower())
                if factor is None:
                    out["sn_curve_readback"] = {
                        "error": "unsupported stress unit %r" % (stress_entry["unit"],),
                        "raw": table,
                    }
                    continue
                points = []
                rows = min(len(stress_entry["values"]), len(cycles_entry["values"]))
                for r in range(rows):
                    sv = stress_entry["values"][r]
                    cv = cycles_entry["values"][r]
                    try:
                        points.append({
                            "stress_amplitude_Pa": float(sv) * factor,
                            "cycles": float(cv),
                        })
                    except Exception:
                        points.append({"raw_stress": sv, "raw_cycles": cv})
                out["sn_curve_readback"] = {
                    "row_count": table["rows"],
                    "material_name": material_name,
                    "stress_unit": stress_entry["unit"],
                    "cycles_unit": cycles_entry["unit"],
                    "stress_unit_to_pa": factor,
                    "points": points,
                    "raw": table,
                }
    if out["sn_curve_readback"] is None:
        out["sn_curve_readback"] = {
            "error": "active material %r has no S-N Curve table" % (active_name,),
            "material_name": active_name,
        }


def main(out):
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    out["analysis_count"] = len(analyses)
    if not analyses:
        raise RuntimeError("no analysis found after Workbench update")
    analysis = analyses[0]
    solution = analysis.Solution
    out["analysis_name"] = safe_text(analysis, "Name")
    out["analysis_state"] = safe_text(analysis, "ObjectState")
    out["analysis_state_attr"] = safe_text(analysis, "State")
    out["solution_status"] = safe_text(solution, "Status")
    out["solution_state"] = safe_text(solution, "ObjectState")
    for child in analysis.Children:
        kind = kind_of(child)
        if kind in ("Comment", "Image", "Solution"):
            continue
        out["children"].append(row_of(child))
    collect_solution_rows(solution, out)
    read_sn_curve(model, out)

    checks = {}
    checks["analysis_state_solved"] = out.get("analysis_state") == "Solved"
    checks["solution_state_solved"] = out.get("solution_state") == "Solved"
    rows_by_kind = {}
    for row in out["results"]:
        rows_by_kind.setdefault(row["kind"], []).append(row)
    tool = out.get("fatigue_tool")
    checks["fatigue_tool_present"] = tool is not None
    checks["total_deformation_solved"] = any(
        r.get("state") == "Solved" for r in rows_by_kind.get("TotalDeformation", [])
    )
    checks["equivalent_stress_solved"] = any(
        r.get("state") == "Solved" for r in rows_by_kind.get("EquivalentStress", [])
    )
    for kind, key in (("FatigueLife", "life"), ("FatigueDamage", "damage"),
                      ("FatigueSafetyFactor", "safety_factor")):
        row = (rows_by_kind.get(kind) or [None])[0]
        checks[key + "_present"] = row is not None
        checks[key + "_solved"] = bool(row is not None and row.get("state") == "Solved")
        if row is not None:
            try:
                mx = parse_number(row.get("maximum"))
                mn = parse_number(row.get("minimum"))
                checks[key + "_numeric_finite"] = is_finite_number(mx) and is_finite_number(mn)
                if key == "life":
                    checks[key + "_positive"] = mx > 0 and mn > 0
                elif key == "damage":
                    checks[key + "_nonnegative"] = mx >= 0 and mn >= 0
                else:
                    checks[key + "_positive"] = mx > 0 and mn > 0
            except Exception:
                checks[key + "_numeric_finite"] = False
    if tool is not None:
        props = tool["properties"]
        checks["fatigue_analysis_type"] = props.get("AnalysisType") == "StressLife"
        checks["fatigue_loading_type"] = props.get("LoadingType") == EXPECTED_LOADING_TYPE_READBACK
        checks["fatigue_stress_component"] = props.get("StressComponent") == EXPECTED_STRESS_COMPONENT_READBACK
        checks["fatigue_results_input"] = props.get("ResultsInput") == "Stress"
        try:
            checks["fatigue_scale_factor"] = approx(parse_number(props.get("ScaleFactor")), EXPECTED_SCALE_FACTOR)
        except Exception:
            checks["fatigue_scale_factor"] = False
        if EXPECTED_LOADING_RATIO is not None:
            try:
                checks["fatigue_loading_ratio"] = approx(
                    parse_number(props.get("LoadingRatio")), EXPECTED_LOADING_RATIO
                )
            except Exception:
                checks["fatigue_loading_ratio"] = False
        if EXPECTED_INFINITE_LIFE is not None:
            try:
                checks["fatigue_infinite_life"] = approx(
                    parse_number(props.get("InfiniteLife")), EXPECTED_INFINITE_LIFE
                )
            except Exception:
                checks["fatigue_infinite_life"] = False
    sn = out.get("sn_curve_readback")
    checks["sn_curve_present"] = bool(sn and not sn.get("error"))
    if sn and not sn.get("error"):
        checks["sn_curve_row_count"] = sn.get("row_count") == EXPECTED_SN_ROW_COUNT
        expected = EXPECTED_SN_PAIRS
        actual = []
        for point in sn.get("points", []):
            if "cycles" not in point or "stress_amplitude_Pa" not in point:
                actual.append((float("nan"), float("nan")))
            else:
                actual.append((point["cycles"], point["stress_amplitude_Pa"]))
        actual_sorted = sorted(actual)
        match = len(actual_sorted) == len(expected)
        if match:
            for index in range(len(expected)):
                exp_cycles, exp_stress = expected[index]
                got_cycles, got_stress = actual_sorted[index]
                if not (approx(got_cycles, exp_cycles) and approx(got_stress, exp_stress)):
                    match = False
                    break
        checks["sn_curve_values_match"] = match
    out["checks"] = checks
    out["readback_status"] = "OK" if all(checks.values()) else "FAIL"
    if out["readback_status"] != "OK":
        failed = sorted([key for key, value in checks.items() if not value])
        out["error"] = "readback checks failed: " + ", ".join(failed)


try:
    main(OUT)
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc) + "\n" + traceback.format_exc()
    try:
        fh = open(os.path.join(RD, "mechanical_readback_error.txt"), "wb")
        try:
            fh.write((OUT["error"]).encode("utf-8"))
        finally:
            fh.close()
    except Exception:
        pass

if OUT.get("error") or OUT.get("analysis_error") or OUT.get("materials_error"):
    OUT["readback_status"] = "FAIL"

fh = open(OUT_PATH, "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True).encode("utf-8"))
finally:
    fh.close()
'''


def render_mechanical_static_fatigue_setup(
    config: StaticFatigueSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render the ASCII IronPython 2.7 static -> stress-life fatigue setup."""
    config.validate()
    static = config.static
    helpers = _render_template_payload(config)["helpers"]
    fatigue_script = _fatigue_constants_script(config)
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(static.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(static.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": repr(float(static.element_size_mm)),
        "@SUPPRESS_INACTIVE@": "True" if static.suppress_inactive_bodies else "False",
        "@RESULT_PREFIX@": json.dumps(static.result_prefix),
        "@MATERIAL_ENABLED@": "True" if static.material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(static.material.label if static.material else ""),
        "@MATERIAL_E_PA@": repr(float(static.material.youngs_modulus_Pa) if static.material else 0.0),
        "@MATERIAL_NU@": repr(float(static.material.poisson_ratio) if static.material else 0.0),
        "@MATERIAL_DENSITY@": repr(float(static.material.density_kg_m3) if static.material else 0.0),
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(static.material)),
        "@GRAVITY_ENABLED@": "True" if static.gravity is not None else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(
            list(static.gravity.acceleration_vector_m_s2()) if static.gravity is not None else []
        ),
        "@FORCE_LOADS@": json.dumps(
            [
                {"face_ids": [int(i) for i in load.face_ids], "vector_N": [float(v) for v in load.vector_N]}
                for load in static.forces
            ]
        ),
        "@PRESSURE_LOADS@": json.dumps(
            [
                {"face_ids": [int(i) for i in load.face_ids], "magnitude_Pa": float(load.magnitude_Pa)}
                for load in static.pressures
            ]
        ),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    main_script = _SETUP_MAIN_TEMPLATE
    for token, value in replacements.items():
        main_script = main_script.replace(token, value)
    script = (
        "import json\nimport math\nimport os\nimport re\nimport time\nimport traceback\n\n"
        + fatigue_script
        + "\n\n"
        + helpers
        + "\n\n"
        + main_script
    )
    remaining = _remaining_tokens(script)
    if remaining:
        raise RuntimeError(f"unresolved template tokens in fatigue setup script: {remaining}")
    if not script.isascii():
        raise RuntimeError("generated fatigue setup script is not ASCII")
    return script


def render_mechanical_static_fatigue_readback(config: StaticFatigueSetup) -> str:
    """Render the ASCII IronPython 2.7 readback script for the fatigue model."""
    config.validate()
    fatigue = config.fatigue
    sn_pairs = sorted(
        [(float(point.cycles), float(point.stress_amplitude_Pa)) for point in fatigue.sn_curve]
    )
    replacements = {
        "@EXPECTED_LOADING_TYPE_READBACK@": json.dumps(loading_type_readback_label(fatigue.loading_type)),
        "@EXPECTED_STRESS_COMPONENT_READBACK@": json.dumps(
            stress_component_readback_label(fatigue.stress_component)
        ),
        "@EXPECTED_SCALE_FACTOR@": repr(float(fatigue.scale_factor)),
        "@EXPECTED_LOADING_RATIO@": (
            repr(float(fatigue.loading_ratio)) if fatigue.loading_ratio is not None else "None"
        ),
        "@EXPECTED_INFINITE_LIFE@": (
            repr(float(fatigue.infinite_life_cycles))
            if fatigue.infinite_life_cycles is not None
            else "None"
        ),
        "@EXPECTED_SN_PAIRS@": json.dumps(sn_pairs),
        "@EXPECTED_SN_ROW_COUNT@": str(len(sn_pairs)),
        "@STRESS_UNIT_TO_PA@": json.dumps(STRESS_UNIT_TO_PA, sort_keys=True),
    }
    script = _READBACK_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    remaining = _remaining_tokens(script)
    if remaining:
        raise RuntimeError(f"unresolved template tokens in fatigue readback script: {remaining}")
    if not script.isascii():
        raise RuntimeError("generated fatigue readback script is not ASCII")
    return script


def _remaining_tokens(script: str) -> list[str]:
    """Return unresolved @UPPER_TOKEN@ placeholders.

    ``@ROUND_DIR@`` / ``@GEOM_FILE@`` are deliberately left for the shared
    Workbench batch transport to substitute when it stages the script.
    """
    import re

    batch_tokens = {"@ROUND_DIR@", "@GEOM_FILE@"}
    tokens: list[str] = []
    for match in re.finditer(r"@([A-Z][A-Z0-9_]*)@", script):
        token = "@" + match.group(1) + "@"
        if token not in batch_tokens and token not in tokens:
            tokens.append(token)
    return tokens
