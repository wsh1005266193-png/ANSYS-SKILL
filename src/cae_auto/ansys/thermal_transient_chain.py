"""Pure-thermal chain ``steady_thermal -> transient_thermal`` (ANSYS v252).

Two linked Workbench thermal systems in one project:

* source system: ``Steady-State Thermal`` (template-created);
* downstream system: ``Transient Thermal`` created with
  ``CreateSystemFromTemplateAndSystem`` so Workbench links the steady thermal
  solution into the transient analysis as its initial temperature field
  (``Imported Load (Solution)`` / ``Imported Body Temperature``).

Both analyses share the same Geometry / Engineering Data / Model and receive
the same spatial thermal boundaries (fixed-temperature faces from ``supports``
at ``thermal.ambient_C``, one heat source, optional explicit convection,
remaining faces perfectly insulated).  The transient analysis additionally
receives time controls and optional time histories; the steady analysis uses
the constant spatial values.  The transient initial temperature is NOT written
by this module: it must come from the Workbench result link, which is verified
at setup/readback (object presence + state).

All real launches must go through :func:`run_thermal_transient_chain` (shared
``SolverLease``, ``RunWB2 -B -R``, fresh ASCII run dir, DONE/FAILED markers and
the mandatory ``unit_sync.py`` delivery file).
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .mesh_script import MeshOptions, render_mesh_block
from .run_staging import write_runner_scripts
from .runtime import SolverLease, workbench_executable
from .transient_thermal import (
    TransientThermalHistoryPoint,
    TransientThermalMaterialOverride,
    validate_history_series,
)
from .workbench_batch import WorkbenchBatchResult


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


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


def _history_tuple(
    points: tuple[TransientThermalHistoryPoint, ...]
    | list[TransientThermalHistoryPoint]
    | list[object]
    | None,
) -> tuple[TransientThermalHistoryPoint, ...]:
    if points is None:
        return ()
    out: list[TransientThermalHistoryPoint] = []
    for point in points:
        if isinstance(point, TransientThermalHistoryPoint):
            out.append(point)
        elif isinstance(point, dict):
            out.append(
                TransientThermalHistoryPoint(
                    time_s=point["time_s"], value=point["value"]
                )
            )
        elif hasattr(point, "time_s") and hasattr(point, "value"):
            out.append(
                TransientThermalHistoryPoint(
                    time_s=getattr(point, "time_s"), value=getattr(point, "value")
                )
            )
        else:
            raise ValueError(
                "时间表元素必须是 TransientThermalHistoryPoint 或含 time_s/value 的对象，"
                f"实际为 {point!r}"
            )
    return tuple(out)


@dataclass(frozen=True)
class ThermalTransientChainSetup:
    """Declarative setup for the steady_thermal -> transient_thermal chain.

    ``initial_temperature_C`` is intentionally absent: the transient analysis
    receives its initial temperature from the steady-state thermal result link
    (Workbench Imported Body Temperature), never from a hand-written constant.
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
    end_time_s: float = 1.0
    time_step_s: float = 0.1
    source_history: tuple[TransientThermalHistoryPoint, ...] = ()
    sink_temperature_history: tuple[TransientThermalHistoryPoint, ...] = ()
    convection_ambient_history: tuple[TransientThermalHistoryPoint, ...] = ()
    convection_coefficient_history: tuple[TransientThermalHistoryPoint, ...] = ()
    material: TransientThermalMaterialOverride | None = None
    suppress_inactive_bodies: bool = True
    result_prefix: str = "thermal_transient_chain"

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_history", _history_tuple(self.source_history))
        object.__setattr__(
            self, "sink_temperature_history", _history_tuple(self.sink_temperature_history)
        )
        object.__setattr__(
            self,
            "convection_ambient_history",
            _history_tuple(self.convection_ambient_history),
        )
        object.__setattr__(
            self,
            "convection_coefficient_history",
            _history_tuple(self.convection_coefficient_history),
        )
        self.validate()

    @property
    def heat_generation_W_m3(self) -> float | None:
        if self.body_heat_power_W is None:
            return None
        assert self.body_volume_m3 is not None
        return float(self.body_heat_power_W) / float(self.body_volume_m3)

    def validate(self) -> None:
        from .mechanical_thermal import MechanicalThermalSetup

        _check_int_ids("active_body_indices", tuple(self.active_body_indices), allow_empty=False)
        _check_int_ids("fixed_face_ids", tuple(self.fixed_face_ids), allow_empty=False)
        _check_int_ids("heat_flow_face_ids", tuple(self.heat_flow_face_ids), allow_empty=True)
        _check_int_ids("convection_face_ids", tuple(self.convection_face_ids), allow_empty=True)
        _check_int_ids("insulated_face_ids", tuple(self.insulated_face_ids), allow_empty=True)
        if len(self.active_body_indices) != 1:
            raise ValueError("纯热链只支持恰好一个活动体")
        if not isinstance(self.temperature_C, (int, float)) or isinstance(self.temperature_C, bool) or not math.isfinite(float(self.temperature_C)):
            raise ValueError(f"temperature_C 必须是有限数，实际为 {self.temperature_C!r}")
        if float(self.temperature_C) <= -273.15:
            raise ValueError("temperature_C 必须高于绝对零度 -273.15")
        if not isinstance(self.element_size_mm, (int, float)) or isinstance(self.element_size_mm, bool) or not math.isfinite(float(self.element_size_mm)) or float(self.element_size_mm) <= 0.0:
            raise ValueError(f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}")
        if not isinstance(self.result_prefix, str) or not re.fullmatch(r"[A-Za-z0-9_]+", self.result_prefix):
            raise ValueError("result_prefix 只能含 ASCII 字母数字下划线且非空")

        has_face_source = bool(self.heat_flow_face_ids) or self.heat_flow_W is not None
        has_body_source = self.body_heat_power_W is not None or self.body_volume_m3 is not None
        if has_face_source and has_body_source:
            raise ValueError("纯热链只支持一个热源：面热流与体发热不能同时给出")
        if not has_face_source and not has_body_source:
            raise ValueError("纯热链至少需要一个热源：heat_flow_W 或 body_heat_power_W")
        if has_face_source:
            if not self.heat_flow_face_ids or self.heat_flow_W is None:
                raise ValueError("heat_flow_face_ids 与 heat_flow_W 必须成对给出")
            if not _is_finite_number(self.heat_flow_W) or float(self.heat_flow_W) == 0.0:
                raise ValueError(f"heat_flow_W 必须是非零有限数，实际为 {self.heat_flow_W!r}")
        else:
            if self.body_heat_power_W is None or self.body_volume_m3 is None:
                raise ValueError("体热源需要同时给出 body_heat_power_W 与 body_volume_m3")
            if not _is_finite_number(self.body_heat_power_W) or float(self.body_heat_power_W) <= 0.0:
                raise ValueError(f"body_heat_power_W 必须是有限正数，实际为 {self.body_heat_power_W!r}")
            if not _is_finite_number(self.body_volume_m3) or float(self.body_volume_m3) <= 0.0:
                raise ValueError(f"body_volume_m3 必须是有限正数，实际为 {self.body_volume_m3!r}")

        convection_enabled = (
            bool(self.convection_face_ids)
            or self.ambient_C is not None
            or self.film_coefficient_W_m2K is not None
        )
        if convection_enabled:
            if not self.convection_face_ids or self.ambient_C is None or self.film_coefficient_W_m2K is None:
                raise ValueError("convection_face_ids、ambient_C、film_coefficient_W_m2K 必须同时给出")
            if not _is_finite_number(self.ambient_C) or float(self.ambient_C) <= -273.15:
                raise ValueError(f"ambient_C 必须是高于绝对零度的有限数，实际为 {self.ambient_C!r}")
            if not _is_finite_number(self.film_coefficient_W_m2K) or float(self.film_coefficient_W_m2K) <= 0.0:
                raise ValueError(f"film_coefficient_W_m2K 必须是有限正数，实际为 {self.film_coefficient_W_m2K!r}")
        boundary_groups = {
            "fixed_temperature": set(self.fixed_face_ids),
            "heat_flow": set(self.heat_flow_face_ids),
            "convection": set(self.convection_face_ids),
            "insulated": set(self.insulated_face_ids),
        }
        names = list(boundary_groups.keys())
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                overlap = sorted(boundary_groups[names[i]] & boundary_groups[names[j]])
                if overlap:
                    raise ValueError(
                        f"热边界面 ID 冲突: {names[i]} 与 {names[j]} 重叠 {overlap}"
                    )

        if not _is_finite_number(self.end_time_s) or float(self.end_time_s) <= 0.0:
            raise ValueError(f"end_time_s 必须是有限正数，实际为 {self.end_time_s!r}")
        if not _is_finite_number(self.time_step_s) or float(self.time_step_s) <= 0.0:
            raise ValueError(f"time_step_s 必须是有限正数，实际为 {self.time_step_s!r}")
        if float(self.time_step_s) > float(self.end_time_s):
            raise ValueError(
                f"time_step_s={self.time_step_s!r} 不能大于 end_time_s={self.end_time_s!r}"
            )
        if self.source_history:
            validate_history_series(
                "source_history",
                tuple(self.source_history),
                end_time_s=float(self.end_time_s),
                reject_all_zero=True,
            )
        if self.sink_temperature_history:
            validate_history_series(
                "sink_temperature_history",
                tuple(self.sink_temperature_history),
                end_time_s=float(self.end_time_s),
                lower_exclusive=-273.15,
            )
        if self.convection_ambient_history:
            if not convection_enabled:
                raise ValueError("convection_ambient_history 需要启用对流边界")
            validate_history_series(
                "convection_ambient_history",
                tuple(self.convection_ambient_history),
                end_time_s=float(self.end_time_s),
                lower_exclusive=-273.15,
            )
        if self.convection_coefficient_history:
            if not convection_enabled:
                raise ValueError("convection_coefficient_history 需要启用对流边界")
            validate_history_series(
                "convection_coefficient_history",
                tuple(self.convection_coefficient_history),
                end_time_s=float(self.end_time_s),
                lower_exclusive=0.0,
            )
        if self.material is not None:
            self.material.validate()

        # Reuse the verified mechanical thermal spatial validation on a
        # constant-boundary projection so face/location pairing is consistent.
        MechanicalThermalSetup(
            active_body_indices=tuple(self.active_body_indices),
            temperature_face_ids=tuple(self.fixed_face_ids),
            temperature_C=float(self.temperature_C),
            heat_flow_face_ids=tuple(self.heat_flow_face_ids),
            heat_flow_W=self.heat_flow_W,
            body_heat_power_W=self.body_heat_power_W,
            body_volume_m3=self.body_volume_m3,
            convection_face_ids=tuple(self.convection_face_ids),
            ambient_C=self.ambient_C,
            film_coefficient_W_m2K=self.film_coefficient_W_m2K,
            insulated_face_ids=tuple(self.insulated_face_ids),
            probe_face_ids=(),
            element_size_mm=float(self.element_size_mm),
            suppress_inactive_bodies=self.suppress_inactive_bodies,
            result_prefix=self.result_prefix,
        ).validate()

    def to_dict(self) -> dict[str, object]:
        return {
            "active_body_indices": list(self.active_body_indices),
            "fixed_face_ids": list(self.fixed_face_ids),
            "element_size_mm": self.element_size_mm,
            "temperature_C": self.temperature_C,
            "heat_flow_face_ids": list(self.heat_flow_face_ids),
            "heat_flow_W": self.heat_flow_W,
            "body_heat_power_W": self.body_heat_power_W,
            "body_volume_m3": self.body_volume_m3,
            "heat_generation_W_m3": self.heat_generation_W_m3,
            "convection_face_ids": list(self.convection_face_ids),
            "ambient_C": self.ambient_C,
            "film_coefficient_W_m2K": self.film_coefficient_W_m2K,
            "insulated_face_ids": list(self.insulated_face_ids),
            "end_time_s": self.end_time_s,
            "time_step_s": self.time_step_s,
            "source_history": [p.to_dict() for p in self.source_history],
            "sink_temperature_history": [p.to_dict() for p in self.sink_temperature_history],
            "convection_ambient_history": [p.to_dict() for p in self.convection_ambient_history],
            "convection_coefficient_history": [
                p.to_dict() for p in self.convection_coefficient_history
            ],
            "material": (
                {
                    "label": self.material.label,
                    "density_kg_m3": self.material.density_kg_m3,
                    "thermal_conductivity_W_mK": self.material.thermal_conductivity_W_mK,
                    "specific_heat_J_kgK": self.material.specific_heat_J_kgK,
                }
                if self.material is not None
                else None
            ),
            "suppress_inactive_bodies": self.suppress_inactive_bodies,
            "result_prefix": self.result_prefix,
        }


# ---------------------------------------------------------------------------
# Mechanical setup script (shared model, two thermal analyses, setup only)
# ---------------------------------------------------------------------------

_SETUP_TEMPLATE = r'''"""CAE-AUTO generated steady_thermal -> transient_thermal chain setup (IronPython 2.7)."""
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
SOURCE_HISTORY_TIMES_S = @SOURCE_HISTORY_TIMES_S@
SOURCE_HISTORY_VALUES_W = @SOURCE_HISTORY_VALUES_W@
CONVECTION_ENABLED = @CONVECTION_ENABLED@
CONVECTION_FACE_IDS = @CONVECTION_FACE_IDS@
AMBIENT_C = @AMBIENT_C@
FILM_COEFFICIENT_W_M2K = @FILM_COEFFICIENT_W_M2K@
SINK_TEMPERATURE_HISTORY_TIMES_S = @SINK_TEMPERATURE_HISTORY_TIMES_S@
SINK_TEMPERATURE_HISTORY_VALUES_C = @SINK_TEMPERATURE_HISTORY_VALUES_C@
CONVECTION_AMBIENT_HISTORY_TIMES_S = @CONVECTION_AMBIENT_HISTORY_TIMES_S@
CONVECTION_AMBIENT_HISTORY_VALUES_C = @CONVECTION_AMBIENT_HISTORY_VALUES_C@
CONVECTION_COEFFICIENT_HISTORY_TIMES_S = @CONVECTION_COEFFICIENT_HISTORY_TIMES_S@
CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K = @CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K@
INSULATED_FACE_IDS = @INSULATED_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
END_TIME_S = @END_TIME_S@
TIME_STEP_S = @TIME_STEP_S@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_LABEL = @MATERIAL_LABEL@
MATERIAL_DENSITY = @MATERIAL_DENSITY@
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


def set_field_history(field, times, values):
    if field is None:
        raise RuntimeError("load field is None")
    inputs = list(field.Inputs)
    if len(inputs) != 1:
        raise RuntimeError("expected 1 field input (Time), got %d" % len(inputs))
    inp = inputs[0]
    inp.DefinitionType = VariableDefinitionType.Discrete
    inp.DiscreteValues = times
    out = field.Output
    if out is None:
        raise RuntimeError("load field has no Output variable")
    out.DefinitionType = VariableDefinitionType.Discrete
    out.DiscreteValues = values


def verify_field_history(label, field, expected_times, expected_values):
    inputs = list(field.Inputs)
    if len(inputs) != 1:
        raise RuntimeError("%s expected 1 field input, got %d" % (label, len(inputs)))
    times_raw = [clean(item) for item in list(inputs[0].DiscreteValues)]
    values_raw = [clean(item) for item in list(field.Output.DiscreteValues)]
    if len(times_raw) != len(expected_times):
        raise RuntimeError("%s time table length %d != requested %d" % (
            label, len(times_raw), len(expected_times)))
    if len(values_raw) != len(expected_values):
        raise RuntimeError("%s value table length %d != requested %d" % (
            label, len(values_raw), len(expected_values)))
    for idx in range(len(expected_times)):
        actual_time, time_unit = parse_quantity(times_raw[idx])
        if time_unit not in ("s", "sec", "secs", "second", "seconds"):
            raise RuntimeError("%s time[%d] unit is %r, expected seconds" % (
                label, idx, time_unit))
        if abs(actual_time - float(expected_times[idx])) > max(1e-12, 1e-9 * abs(float(expected_times[idx]))):
            raise RuntimeError("%s time[%d] mismatch: requested %r got %r" % (
                label, idx, float(expected_times[idx]), actual_time))
        actual_value, _unit = parse_quantity(values_raw[idx])
        expected_value = float(expected_values[idx])
        if abs(actual_value - expected_value) > max(1e-9, 1e-9 * abs(expected_value)):
            raise RuntimeError("%s value[%d] mismatch: requested %r got %r (raw=%r)" % (
                label, idx, expected_value, actual_value, values_raw[idx]))
    return {
        "times": times_raw,
        "values": values_raw,
        "value_unit": clean(field.Output.Unit),
    }


_QUANTITY_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")
_LENGTH_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_quantity(text):
    raw = clean(text)
    match = _QUANTITY_RE.match(raw)
    if not match:
        raise RuntimeError("cannot parse Mechanical quantity: %r" % (raw,))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise RuntimeError("non-finite Mechanical quantity: %r" % (raw,))
    unit = (match.group(2) or "").strip().lower()
    return value, unit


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
        raise RuntimeError("%s readback mismatch: got %r expected %r (text=%r)" % (
            label, got, expected, text))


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
    unit = clean(unit_text).strip().lower()
    if unit.startswith("k"):
        return float(celsius) + 273.15
    if unit.startswith("c") or unit.startswith("degc"):
        return float(celsius)
    raise RuntimeError("unsupported active temperature unit: %r" % unit_text)


def verify_temperature_value(raw, expected_c, label):
    value, unit = parse_quantity(raw)
    if unit.startswith("k"):
        expected = float(expected_c) + 273.15
    elif unit.startswith("c") or unit.startswith("degc"):
        expected = float(expected_c)
    else:
        raise RuntimeError("%s unexpected temperature unit %r (raw=%r)" % (
            label, unit, clean(raw)))
    if abs(value - expected) > max(1e-9, 1e-9 * max(1.0, abs(expected))):
        raise RuntimeError("%s readback mismatch: got %r expected %r (raw=%r)" % (
            label, value, expected, clean(raw)))
    return clean(raw)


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


def classify_thermal_analysis(analysis):
    physics = clean(getattr(analysis, "PhysicsType", "")).lower()
    analysis_type = clean(getattr(analysis, "AnalysisType", "")).lower()
    localized = clean(getattr(analysis, "LocalizedAnalysisType", "")).lower()
    kind = kind_of(analysis).lower()
    name = clean(getattr(analysis, "Name", "")).lower()
    text = " | ".join([analysis_type, localized, kind, name])
    if "transient" in text:
        return "transient"
    if "steady" in text or analysis_type == "static" or analysis_type == "steady-state":
        return "steady"
    if physics and physics != "thermal" and "thermal" not in physics:
        return "non_thermal"
    initial_hint = False
    try:
        for child in analysis.Children:
            ckind = kind_of(child).lower()
            if "initialcondition" in ckind or "initialtemperature" in ckind:
                initial_hint = True
    except Exception:
        pass
    settings_hint = False
    try:
        settings = analysis.AnalysisSettings
        for attr in ("InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep"):
            try:
                if getattr(settings, attr) is not None:
                    settings_hint = True
            except Exception:
                pass
    except Exception:
        pass
    if initial_hint or settings_hint:
        return "transient"
    return "unknown"


def find_analyses(model):
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    inventory = []
    thermal = []
    for a in analyses:
        info = {
            "name": clean(getattr(a, "Name", "")),
            "kind": kind_of(a),
            "analysis_type": clean(getattr(a, "AnalysisType", "")),
            "localized_analysis_type": clean(getattr(a, "LocalizedAnalysisType", "")),
            "physics_type": clean(getattr(a, "PhysicsType", "")),
            "object_state": state_of(a),
            "classification": classify_thermal_analysis(a),
        }
        inventory.append(info)
        physics = info["physics_type"].lower()
        localized = info["localized_analysis_type"].lower()
        if physics == "thermal" or (not physics and "thermal" in localized):
            thermal.append(a)
    RES["analyses_inventory"] = inventory
    if len(thermal) != 2:
        raise RuntimeError(
            "shared model must contain exactly two thermal analyses (steady + transient), got %d; inventory=%r"
            % (len(thermal), inventory))
    steady = None
    transient = None
    for a in thermal:
        cls = classify_thermal_analysis(a)
        if cls == "steady":
            if steady is not None:
                raise RuntimeError("shared model contains more than one steady thermal analysis")
            steady = a
        elif cls == "transient":
            if transient is not None:
                raise RuntimeError("shared model contains more than one transient thermal analysis")
            transient = a
    if steady is None or transient is None:
        raise RuntimeError(
            "could not discriminate the two thermal analyses into steady/transient; inventory=%r"
            % (inventory,))
    RES["steady_thermal_analysis_name"] = clean(getattr(steady, "Name", ""))
    RES["transient_thermal_analysis_name"] = clean(getattr(transient, "Name", ""))
    RES["steady_thermal_analysis_type"] = clean(getattr(steady, "AnalysisType", ""))
    RES["transient_thermal_analysis_type"] = clean(getattr(transient, "AnalysisType", ""))
    RES["analysis_count"] = str(len(analyses))
    return steady, transient


def collect_imported_objects(obj, path, depth, rows):
    if depth > 4:
        return
    try:
        children = list(obj.Children)
    except Exception:
        children = []
    for child in children:
        k = kind_of(child)
        name = clean(getattr(child, "Name", ""))
        kl = k.lower()
        nl = name.lower()
        if ("imported" in kl) or ("imported" in nl) or ("initial" in kl and "temperature" in kl) or ("bodytemperature" in kl):
            rows.append({
                "path": path + "/" + k,
                "kind": k,
                "name": name,
                "state": state_of(child),
                "props": probe_props(child, (
                    "Source", "SourceFile", "SourceProject", "SourceDesign",
                    "SourceSolution", "Environment", "LinkedAnalysis",
                    "ApplyAs", "Algorithm", "Mapping", "MappingControl",
                    "ScopingMethod", "Suppressed", "InputType",
                    "InitialTemperature", "DefineBy", "ObjectState",
                    "TransferTemperaturesDuringSolve", "SourceDimension",
                    "TransferStep", "ResultFile",
                    "DeleteMappedDataFilesAfterImport",
                )),
            })
        collect_imported_objects(child, path + "/" + k, depth + 1, rows)


def imported_initial_temperature_objects(analysis):
    rows = []
    collect_imported_objects(analysis, clean(getattr(analysis, "Name", "")), 0, rows)
    return rows


def collect_initial_conditions(obj, path, depth, rows):
    if depth > 3:
        return
    try:
        children = list(obj.Children)
    except Exception:
        children = []
    for child in children:
        k = kind_of(child)
        kl = k.lower()
        if "initialconditions" in kl and "condition" in kl and kl != "initialcondition":
            collect_initial_conditions(child, path + "/" + k, depth + 1, rows)
        elif "initialcondition" in kl or "initialtemperature" in kl:
            rows.append((child, path + "/" + k))
        else:
            continue


def initial_condition_links(analysis, steady=None):
    rows = []
    steady_name = clean(getattr(steady, "Name", "")) if steady is not None else ""
    transient_name = clean(getattr(analysis, "Name", ""))
    candidates = []
    collect_initial_conditions(analysis, transient_name, 0, candidates)
    for child, path in candidates:
        k = kind_of(child)
        rec = {
            "path": path,
            "kind": k,
            "name": clean(getattr(child, "Name", "")),
            "state": state_of(child),
            "props": probe_props(child, (
                "InitialTemperature", "InitialTemperatureValue", "DefineBy",
                "ObjectState", "ReferenceTemperature",
            )),
            "initial_environment_present": False,
            "initial_environment_name": None,
            "initial_environment_kind": None,
            "initial_environment_analysis_type": None,
            "initial_environment_matches_steady": False,
        }
        try:
            env = getattr(child, "InitialEnvironment", None)
            if env is not None:
                env_name = clean(getattr(env, "Name", ""))
                env_type = clean(getattr(env, "AnalysisType", ""))
                env_localized = clean(getattr(env, "LocalizedAnalysisType", ""))
                env_physics = clean(getattr(env, "PhysicsType", ""))
                rec["initial_environment_present"] = bool(env_name)
                rec["initial_environment_name"] = env_name
                rec["initial_environment_kind"] = kind_of(env)
                rec["initial_environment_analysis_type"] = env_type
                rec["initial_environment_localized_type"] = env_localized
                rec["initial_environment_physics_type"] = env_physics
                matches = False
                if steady_name and env_name == steady_name:
                    matches = True
                elif env_name and env_name != transient_name:
                    env_type_low = env_type.lower()
                    env_loc_low = env_localized.lower()
                    env_phys_low = env_physics.lower()
                    if (
                        env_type_low in ("static", "steady-state", "steady")
                        and (not env_phys_low or "thermal" in env_phys_low)
                    ):
                        matches = True
                    elif "steady" in env_loc_low and "thermal" in env_loc_low:
                        matches = True
                rec["initial_environment_matches_steady"] = matches
        except Exception as exc:
            rec["initial_environment_error"] = repr(exc)
        init_temp = clean(rec.get("props", {}).get("InitialTemperature", ""))
        mode_norm = init_temp.lower().replace("-", "").replace("_", "").replace(" ", "")
        rec["initial_temperature_mode"] = init_temp
        rec["linked"] = bool(
            rec["initial_environment_present"]
            and rec["initial_environment_matches_steady"]
            and mode_norm == "nonuniform"
        )
        rows.append(rec)
    return rows


def linked_initial_condition(rows):
    for row in rows:
        if row.get("linked"):
            return row
    return None


def check_transient_imported_initial_temperature(transient, steady=None):
    rows = imported_initial_temperature_objects(transient)
    ic_rows = initial_condition_links(transient, steady)
    linked_ic = linked_initial_condition(ic_rows)
    RES["transient_thermal_imported_objects"] = rows
    RES["transient_thermal_initial_condition_links"] = ic_rows
    RES["transient_thermal_imported_link_present"] = (len(rows) > 0) or (linked_ic is not None)
    if not rows and linked_ic is None and not DIAGNOSTIC_ONLY:
        raise RuntimeError(
            "Transient Thermal analysis has no imported initial-temperature carrier from "
            "Steady-State Thermal (neither Imported Body Temperature nor a linked "
            "InitialCondition.InitialEnvironment to the steady analysis); refusing to configure "
            "without the Workbench result link")
    has_temperature_object = False
    for row in rows:
        text = (row.get("kind", "") + " " + row.get("name", "")).lower()
        if ("bodytemperature" in text) or ("imported" in text and "temperature" in text):
            has_temperature_object = True
    if rows and not has_temperature_object and linked_ic is None and not DIAGNOSTIC_ONLY:
        raise RuntimeError(
            "imported link objects found but none is an imported body temperature: %r" % (rows,))
    present = has_temperature_object or (linked_ic is not None)
    RES["transient_thermal_imported_initial_temperature_present"] = present
    RES["transient_thermal_imported_initial_temperature_object_present"] = present
    RES["transient_thermal_initial_condition_link_present"] = linked_ic is not None
    if linked_ic is not None:
        RES["transient_thermal_imported_initial_temperature"] = linked_ic
        RES["transient_thermal_imported_initial_temperature_kind"] = linked_ic.get("kind")
        RES["transient_thermal_imported_initial_temperature_name"] = linked_ic.get("name")
        RES["transient_thermal_imported_initial_temperature_state"] = "Linked"
        RES["transient_thermal_imported_initial_temperature_link_mode"] = "initial_condition_environment"
    elif rows:
        RES["transient_thermal_imported_initial_temperature"] = rows[0]
    return rows


def read_material_values(material):
    out = {}
    d = material.GetAsDictionary()
    for key in d.keys():
        skey = clean(key)
        entry = d[key]
        if skey == "Density":
            try:
                out["density_unit"] = clean(entry["Density"][0])
                out["density_values"] = [float(v) for v in entry["Density"][1]]
                out["density_kg_m3"] = out["density_values"][0]
            except Exception as exc:
                out["density_parse_error"] = repr(exc)
        elif skey == "Isotropic Thermal Conductivity":
            try:
                out["thermal_conductivity_unit"] = clean(entry["Thermal Conductivity"][0])
                out["thermal_conductivity_values"] = [float(v) for v in entry["Thermal Conductivity"][1]]
                out["thermal_conductivity_W_mK"] = out["thermal_conductivity_values"][0]
                out["thermal_conductivity_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
            except Exception as exc:
                out["thermal_conductivity_parse_error"] = repr(exc)
        elif skey == "Specific Heat Constant Pressure":
            try:
                out["specific_heat_unit"] = clean(entry["Specific Heat"][0])
                out["specific_heat_values"] = [float(v) for v in entry["Specific Heat"][1]]
                out["specific_heat_J_kgK"] = out["specific_heat_values"][0]
            except Exception as exc:
                out["specific_heat_parse_error"] = repr(exc)
        elif skey == "Isotropic Elasticity":
            try:
                out["youngs_modulus_Pa"] = float(entry["Young's Modulus"][1][0])
                out["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                out["elasticity_parse_error"] = repr(exc)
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
    return abs(float(actual) - float(expected)) <= max(
        abs_tol, rel * max(abs(float(actual)), abs(float(expected))))


_DENSITY_UNITS = ("kgm^-3", "kg/m^3")
_K_UNITS = ("wm^-1k^-1", "wm^-1c^-1", "w/(m*k)", "w/(m*c)")
_CP_UNITS = ("jkg^-1k^-1", "jkg^-1c^-1", "j/(kg*k)", "j/(kg*c)")


def _unit_ok(unit_text, allowed):
    text = clean(unit_text).lower().replace(" ", "")
    return text in allowed


def _require_material_units(values, label):
    if not _unit_ok(values.get("density_unit"), _DENSITY_UNITS):
        raise RuntimeError("%s density unit %r is not supported (kg m^-3 required)" % (
            label, values.get("density_unit")))
    if not _unit_ok(values.get("thermal_conductivity_unit"), _K_UNITS):
        raise RuntimeError("%s thermal conductivity unit %r is not supported (W m^-1 K^-1 required)" % (
            label, values.get("thermal_conductivity_unit")))
    if not _unit_ok(values.get("specific_heat_unit"), _CP_UNITS):
        raise RuntimeError("%s specific heat unit %r is not supported (J kg^-1 K^-1 required)" % (
            label, values.get("specific_heat_unit")))


def _find_variable(prop, names, label):
    datas = prop.MaterialPropertyDatas
    if int(datas.Count) != 1:
        raise RuntimeError("property %s has %d MaterialPropertyDatas rows; only one constant row is supported" % (
            label, int(datas.Count)))
    variables = datas.Item[0].Variables
    names_clean = [clean(v) for v in names]
    var_names = []
    for k in range(int(variables.Count)):
        v = variables.Item[k]
        vname = clean(v.Name)
        var_names.append(vname)
        if vname in names_clean:
            return v, k, var_names
    raise RuntimeError("value variable for property %s not found; names=%r; refusing index fallback" % (label, var_names))


def _set_variable(variable, value, label):
    try:
        extra_value = float(variable.GetAsDouble(1))
    except Exception:
        extra_value = None
    if extra_value is not None:
        raise RuntimeError(
            "variable for %s has more than one data point (GetAsDouble(1)=%r); "
            "refusing to overwrite only point 0 of a multi-point table"
            % (label, extra_value))
    variable.SetDoubleData(0, float(value))
    got = float(variable.GetAsDouble(0))
    if not _close(got, value):
        raise RuntimeError("Engineering Data immediate readback mismatch for %s: got %r requested %r" % (
            label, got, value))


def apply_material_override(model, bodies):
    record = {
        "mode": "modified_single_material_in_place",
        "thermal_overridden": True,
        "requested_label": MATERIAL_LABEL,
        "requested": {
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
        raise RuntimeError("material override requires one pre-existing material, got %r" % material_names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if clean(m.Name) == material_names[0]]
    record["material_count"] = len(materials)
    if len(matches) != 1:
        raise RuntimeError("cannot uniquely resolve material %r (matches=%d)" % (
            material_names[0], len(matches)))
    material = matches[0]
    record["workbench_material"] = material_names[0]
    before = read_material_values(material)
    record["before"] = before
    _require_material_units(before, "before-override")

    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    prop_names = []
    for i in range(int(mp.Count)):
        prop_names.append(clean(mp.Item[i].Name))
    record["eda_property_names"] = prop_names
    targets = (
        ("Density", ("Density",), "density_kg_m3", float(MATERIAL_DENSITY)),
        ("Thermal Conductivity", ("Thermal Conductivity",), "thermal_conductivity_W_mK", float(MATERIAL_K)),
        ("Specific Heat", ("Specific Heat",), "specific_heat_J_kgK", float(MATERIAL_CP)),
    )
    ops = []
    for prop_name, var_names, label, value in targets:
        prop = None
        for i in range(int(mp.Count)):
            if clean(mp.Item[i].Name) == prop_name:
                prop = mp.Item[i]
                break
        if prop is None:
            raise RuntimeError("Engineering Data property %r not found; names=%r" % (prop_name, prop_names))
        variable, var_index, seen = _find_variable(prop, var_names, prop_name)
        _set_variable(variable, value, label)
        ops.append({
            "property": prop_name,
            "variable_name": clean(variable.Name),
            "variable_index": var_index,
            "variable_names": seen,
            "requested": value,
            "immediate_readback": float(variable.GetAsDouble(0)),
        })
    record["property_ops"] = ops

    model.Materials.RefreshMaterials()
    after = read_material_values(material)
    record["after"] = after
    checks = record["checks"]
    checks["density_matches_request"] = _close(after.get("density_kg_m3", -1.0), float(MATERIAL_DENSITY))
    checks["k_matches_request"] = _close(after.get("thermal_conductivity_W_mK", -1.0), float(MATERIAL_K))
    checks["cp_matches_request"] = _close(after.get("specific_heat_J_kgK", -1.0), float(MATERIAL_CP))
    checks["density_single_point"] = len(after.get("density_values", [])) == 1
    checks["k_single_point"] = len(after.get("thermal_conductivity_values", [])) == 1
    checks["cp_single_point"] = len(after.get("specific_heat_values", [])) == 1
    checks["density_unit_supported"] = _unit_ok(after.get("density_unit"), _DENSITY_UNITS)
    checks["k_unit_supported"] = _unit_ok(after.get("thermal_conductivity_unit"), _K_UNITS)
    checks["cp_unit_supported"] = _unit_ok(after.get("specific_heat_unit"), _CP_UNITS)
    record["material_alpha_present"] = "cte_per_K" in after
    if "cte_per_K" in before and "cte_per_K" in after:
        checks["material_alpha_preserved"] = _close(after["cte_per_K"], before["cte_per_K"], rel=1e-12)
    failed = sorted([k for k in checks.keys() if not checks[k]])
    record["failed_checks"] = failed
    record["readback_checks_passed"] = len(failed) == 0
    if failed:
        raise RuntimeError("chain material readback verification failed: %r (after=%r)" % (
            failed, after))
    record["density_kg_m3"] = after.get("density_kg_m3")
    record["thermal_conductivity_W_mK"] = after.get("thermal_conductivity_W_mK")
    record["specific_heat_J_kgK"] = after.get("specific_heat_J_kgK")
    record["cte_per_K"] = after.get("cte_per_K")
    return record


def default_material_record(model, bodies):
    record = {
        "mode": "model_default_unmodified",
        "thermal_overridden": False,
        "active_material_names": sorted(set([clean(b.Material) for b in bodies])),
        "material_count": 0,
    }
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    record["material_count"] = len(materials)
    if len(materials) == 1:
        record["workbench_material"] = clean(materials[0].Name)
        values = read_material_values(materials[0])
        record["readback"] = values
        record["density_kg_m3"] = values.get("density_kg_m3")
        record["thermal_conductivity_W_mK"] = values.get("thermal_conductivity_W_mK")
        record["specific_heat_J_kgK"] = values.get("specific_heat_J_kgK")
    return record


def configure_time_settings(analysis):
    settings = analysis.AnalysisSettings
    record = {
        "settings_type": kind_of(settings),
        "requested": {
            "end_time_s": float(END_TIME_S),
            "time_step_s": float(TIME_STEP_S),
        },
    }
    required_props = (
        ("StepEndTime", float(END_TIME_S)),
        ("TimeStep", float(TIME_STEP_S)),
    )
    optional_props = (
        ("InitialTimeStep", float(TIME_STEP_S)),
        ("MaximumTimeStep", float(TIME_STEP_S)),
        ("MinimumTimeStep", float(TIME_STEP_S)),
    )
    for attr, expected in required_props:
        try:
            setattr(settings, attr, Quantity(expected, "s"))
            record[attr + "_apply"] = "True"
        except Exception as exc:
            record[attr + "_apply"] = "False"
            record[attr + "_apply_error"] = repr(exc)
            raise
        raw = clean(getattr(settings, attr))
        value, unit = parse_quantity(raw)
        if unit not in ("s", "sec", "secs", "second", "seconds"):
            raise RuntimeError("%s unit is %r, expected seconds (raw=%r)" % (attr, unit, raw))
        if abs(value - expected) > max(1e-12, 1e-9 * abs(expected)):
            raise RuntimeError("%s verification failed: requested %r s got %r" % (
                attr, expected, value))
        record[attr] = raw
        record[attr + "_unit"] = clean(getattr(settings, attr).Unit)
    for attr, expected in optional_props:
        applied = True
        try:
            setattr(settings, attr, Quantity(expected, "s"))
        except Exception as exc:
            # v252: some derived time-step properties are parameterized/read-only
            applied = False
            record[attr + "_apply"] = "False"
            record[attr + "_apply_error"] = repr(exc)
        if applied:
            record[attr + "_apply"] = "True"
        try:
            raw = clean(getattr(settings, attr))
            value, unit = parse_quantity(raw)
            if unit not in ("s", "sec", "secs", "second", "seconds"):
                record[attr + "_unit_error"] = "unexpected unit %r (raw=%r)" % (unit, raw)
            else:
                record[attr + "_unit"] = clean(getattr(settings, attr).Unit)
            if applied and abs(value - expected) > max(1e-12, 1e-9 * abs(expected)):
                raise RuntimeError("%s verification failed: requested %r s got %r" % (
                    attr, expected, value))
            if not applied:
                record[attr + "_readback"] = raw
                record[attr + "_readback_value_s"] = value
        except Exception as exc:
            if applied:
                raise
            record[attr + "_readback_error"] = repr(exc)
    for attr in ("AutomaticTimeStepping", "SolutionMethod", "StoreResultsAt"):
        try:
            record[attr] = clean(getattr(settings, attr))
        except Exception as exc:
            record[attr] = "ERR " + repr(exc)
    RES["transient_thermal_time_settings"] = record
    return record


def configure_thermal(analysis, bodies, selection_enum, label, use_histories):
    record = {}
    temp = analysis.AddTemperature()
    temp.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    if use_histories and SINK_TEMPERATURE_HISTORY_TIMES_S:
        field = temp.Magnitude
        unit = clean(field.Output.Unit)
        expected_values = [input_temperature_expected(unit, v) for v in SINK_TEMPERATURE_HISTORY_VALUES_C]
        times = [Quantity(float(t), "s") for t in SINK_TEMPERATURE_HISTORY_TIMES_S]
        values = [Quantity(v, unit) for v in expected_values]
        set_field_history(field, times, values)
        record["temperature_history"] = verify_field_history(
            "temperature", field, SINK_TEMPERATURE_HISTORY_TIMES_S, expected_values
        )
    else:
        set_field_output(temp.Magnitude, Quantity("%.12g [C]" % float(TEMPERATURE_C)))
        record["temperature"] = field_readback(temp.Magnitude)
        record["temperature_unit"] = clean(temp.Magnitude.Output.Unit)
        expected = input_temperature_expected(record["temperature_unit"], TEMPERATURE_C)
        check_number(record["temperature"], expected, "temperature")
    record["temperature_location_ids"] = selection_ids(temp.Location)

    if HEAT_FLOW_ENABLED:
        heat_flow = analysis.AddHeatFlow()
        heat_flow.Location = make_selection(HEAT_FLOW_FACE_IDS, selection_enum)
        try:
            heat_flow.DefineAs = LoadVariationType.ConstantOrHeatFlow
        except Exception as exc:
            record["heat_flow_define_as_error"] = repr(exc)
        if use_histories and SOURCE_HISTORY_TIMES_S:
            field = heat_flow.Magnitude
            unit = clean(field.Output.Unit)
            if unit != "W":
                raise RuntimeError("unexpected active power unit: %r" % unit)
            times = [Quantity(float(t), "s") for t in SOURCE_HISTORY_TIMES_S]
            expected_values = [float(v) for v in SOURCE_HISTORY_VALUES_W]
            values = [Quantity(v, "W") for v in expected_values]
            set_field_history(field, times, values)
            record["heat_flow_history"] = verify_field_history(
                "heat_flow", field, SOURCE_HISTORY_TIMES_S, expected_values
            )
        else:
            set_field_output(heat_flow.Magnitude, Quantity(float(HEAT_FLOW_W), "W"))
            record["heat_flow"] = field_readback(heat_flow.Magnitude)
            record["heat_flow_unit"] = clean(heat_flow.Magnitude.Output.Unit)
            if record["heat_flow_unit"] != "W":
                raise RuntimeError("unexpected active power unit: %r" % record["heat_flow_unit"])
            check_number(record["heat_flow"], float(HEAT_FLOW_W), "heat_flow")
        record["heat_flow_location_ids"] = selection_ids(heat_flow.Location)

    if BODY_POWER_ENABLED:
        body = bodies[int(ACTIVE_BODY_INDICES[0])]
        body_geo_id = int(body.GetGeoBody().Id)
        heat_generation = analysis.AddInternalHeatGeneration()
        heat_generation.Location = make_selection([body_geo_id], selection_enum)
        hg_unit = clean(heat_generation.Magnitude.Output.Unit)
        hg_scale = heat_generation_unit_scale(hg_unit)
        if use_histories and SOURCE_HISTORY_TIMES_S:
            expected_w_m3 = [float(v) / float(BODY_VOLUME_M3) for v in SOURCE_HISTORY_VALUES_W]
            expected_values = [value * hg_scale for value in expected_w_m3]
            times = [Quantity(float(t), "s") for t in SOURCE_HISTORY_TIMES_S]
            values = [Quantity(v, hg_unit) for v in expected_values]
            set_field_history(heat_generation.Magnitude, times, values)
            record["internal_heat_generation_history"] = verify_field_history(
                "internal_heat_generation", heat_generation.Magnitude,
                SOURCE_HISTORY_TIMES_S, expected_values
            )
        else:
            hg_expected = float(HEAT_GENERATION_W_M3) * hg_scale
            set_field_output(heat_generation.Magnitude, Quantity(hg_expected, hg_unit))
            record["internal_heat_generation"] = field_readback(heat_generation.Magnitude)
            record["internal_heat_generation_unit"] = clean(heat_generation.Magnitude.Output.Unit)
            if record["internal_heat_generation_unit"] != hg_unit:
                raise RuntimeError("unexpected heat generation unit: %r (expected %r)" % (
                    record["internal_heat_generation_unit"], hg_unit))
            check_number(record["internal_heat_generation"], hg_expected, "internal_heat_generation")
        record["internal_heat_generation_location_ids"] = selection_ids(heat_generation.Location)
        record["body_geo_id"] = body_geo_id
        record["body_volume_live"] = clean(getattr(body, "Volume", ""))

    if CONVECTION_ENABLED:
        convection = analysis.AddConvection()
        convection.Location = make_selection(CONVECTION_FACE_IDS, selection_enum)
        film_unit = clean(convection.FilmCoefficient.Output.Unit)
        film_scale = film_unit_scale(film_unit)
        if use_histories and CONVECTION_COEFFICIENT_HISTORY_TIMES_S:
            expected_values = [float(v) * film_scale for v in CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K]
            times = [Quantity(float(t), "s") for t in CONVECTION_COEFFICIENT_HISTORY_TIMES_S]
            values = [Quantity(v, film_unit) for v in expected_values]
            set_field_history(convection.FilmCoefficient, times, values)
            record["film_coefficient_history"] = verify_field_history(
                "film_coefficient", convection.FilmCoefficient,
                CONVECTION_COEFFICIENT_HISTORY_TIMES_S, expected_values
            )
        else:
            film_expected = float(FILM_COEFFICIENT_W_M2K) * film_scale
            set_field_output(convection.FilmCoefficient, Quantity(film_expected, film_unit))
            record["film_coefficient"] = field_readback(convection.FilmCoefficient)
            record["film_coefficient_unit"] = film_unit
            check_number(record["film_coefficient"], film_expected, "film_coefficient")
        ambient_unit = clean(convection.AmbientTemperature.Output.Unit)
        if use_histories and CONVECTION_AMBIENT_HISTORY_TIMES_S:
            expected_values = [input_temperature_expected(ambient_unit, v) for v in CONVECTION_AMBIENT_HISTORY_VALUES_C]
            times = [Quantity(float(t), "s") for t in CONVECTION_AMBIENT_HISTORY_TIMES_S]
            values = [Quantity(v, ambient_unit) for v in expected_values]
            set_field_history(convection.AmbientTemperature, times, values)
            record["ambient_temperature_history"] = verify_field_history(
                "ambient_temperature", convection.AmbientTemperature,
                CONVECTION_AMBIENT_HISTORY_TIMES_S, expected_values
            )
        else:
            set_field_output(convection.AmbientTemperature, Quantity("%.12g [C]" % float(AMBIENT_C)))
            record["ambient_temperature"] = field_readback(convection.AmbientTemperature)
            record["ambient_temperature_unit"] = clean(convection.AmbientTemperature.Output.Unit)
            expected = input_temperature_expected(record["ambient_temperature_unit"], AMBIENT_C)
            check_number(record["ambient_temperature"], expected, "ambient_temperature")
        record["convection_location_ids"] = selection_ids(convection.Location)

    if INSULATED_FACE_IDS:
        insulated = analysis.AddPerfectlyInsulated()
        insulated.Location = make_selection(INSULATED_FACE_IDS, selection_enum)
        record["insulated_location_ids"] = selection_ids(insulated.Location)
    RES[label + "_thermal_setup"] = record
    return record


def configure_results(steady, transient):
    steady_temp = steady.Solution.AddTemperature()
    try:
        steady_temp.Name = RESULT_PREFIX + "_SteadyTemperature"
    except Exception:
        pass
    transient_temp = transient.Solution.AddTemperature()
    try:
        transient_temp.Name = RESULT_PREFIX + "_TransientTemperature"
    except Exception:
        pass
    try:
        transient_temp.CalculateTimeHistory = True
        RES["transient_temperature_calculate_time_history"] = clean(transient_temp.CalculateTimeHistory)
    except Exception as exc:
        RES["transient_temperature_calculate_time_history_error"] = repr(exc)
    RES["result_objects"] = {
        "steady_temperature_type": kind_of(steady_temp),
        "transient_temperature_type": kind_of(transient_temp),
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
    RES["schema_version"] = "1.0"
    RES["generator"] = "thermal_transient_chain"
    RES["diagnostic_only"] = bool(DIAGNOSTIC_ONLY)
    RES["wiring"] = "Steady-State Thermal -> Transient Thermal (Workbench linked systems)"
    RES["result_prefix"] = RESULT_PREFIX
    RES["end_time_s"] = float(END_TIME_S)
    RES["time_step_s"] = float(TIME_STEP_S)
    mlog("----- thermal_transient_chain setup start (diagnostic_only=%s) -----" % DIAGNOSTIC_ONLY)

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

    if MATERIAL_ENABLED:
        RES["material"] = apply_material_override(model, bodies)
    else:
        RES["material"] = default_material_record(model, bodies)
    RES["material_mode"] = RES["material"]["mode"]

    steady, transient = find_analyses(model)
    link_rows = check_transient_imported_initial_temperature(transient, steady)
    RES["transient_thermal_link"] = {
        "method": "CreateSystemFromTemplateAndSystem(Template=Transient Thermal, System=Steady-State Thermal)",
        "imported_object_count": len(link_rows),
        "imported_objects": link_rows,
        "initial_condition_link_present": bool(RES.get("transient_thermal_initial_condition_link_present")),
        "initial_condition_links": RES.get("transient_thermal_initial_condition_links", []),
        "imported_initial_temperature_present": bool(
            RES.get("transient_thermal_imported_initial_temperature_present")
        ),
        "link_mode": RES.get("transient_thermal_imported_initial_temperature_link_mode"),
    }

    selection_enum = SelectionTypeEnum.GeometryEntities
    diag_step("configure steady thermal BCs", lambda: configure_thermal(steady, bodies, selection_enum, "steady", False))
    diag_step("configure transient thermal BCs", lambda: configure_thermal(transient, bodies, selection_enum, "transient", True))
    diag_step("configure transient time settings", lambda: configure_time_settings(transient))
    diag_step("configure results", lambda: configure_results(steady, transient))
    diag_step("mesh", lambda: do_mesh(model))

    if not DIAGNOSTIC_ONLY:
        required = (
            "steady_thermal_setup", "transient_thermal_setup",
            "transient_thermal_time_settings", "mesh", "result_objects",
            "material", "transient_thermal_link",
        )
        missing = [key for key in required if key not in RES]
        if missing:
            raise RuntimeError("setup incomplete, missing sections: %r" % (missing,))
        for label in ("steady", "transient"):
            rec = RES[label + "_thermal_setup"]
            if rec.get("temperature_location_ids") != [int(x) for x in FIXED_FACE_IDS]:
                raise RuntimeError("%s Temperature location mismatch: %r" % (
                    label, rec.get("temperature_location_ids")))
            if HEAT_FLOW_ENABLED and rec.get("heat_flow_location_ids") != [int(x) for x in HEAT_FLOW_FACE_IDS]:
                raise RuntimeError("%s Heat Flow location mismatch: %r" % (
                    label, rec.get("heat_flow_location_ids")))
            if BODY_POWER_ENABLED and not (
                "internal_heat_generation" in rec or "internal_heat_generation_history" in rec
            ):
                raise RuntimeError("%s body internal heat generation readback missing" % label)
            if CONVECTION_ENABLED and rec.get("convection_location_ids") != [int(x) for x in CONVECTION_FACE_IDS]:
                raise RuntimeError("%s Convection location mismatch: %r" % (
                    label, rec.get("convection_location_ids")))
        if MATERIAL_ENABLED and not RES["material"].get("readback_checks_passed"):
            raise RuntimeError("chain material readback checks did not pass")
        if RES["mesh"].get("mesh_use_adaptive_sizing_readback") != "False":
            raise RuntimeError("mesh adaptive sizing readback is not False")
        if not RES["transient_thermal_link"].get("imported_initial_temperature_present"):
            raise RuntimeError("transient thermal imported initial temperature object missing")

    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- thermal_transient_chain setup OK -----")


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

_READBACK_TEMPLATE = r'''"""CAE-AUTO generated steady_thermal -> transient_thermal chain readback (IronPython 2.7)."""
import json
import os
import re

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_DENSITY = @MATERIAL_DENSITY@
MATERIAL_K = @MATERIAL_K@
MATERIAL_CP = @MATERIAL_CP@
EXPECTED_ELEMENT_SIZE_MM = @EXPECTED_ELEMENT_SIZE_MM@
EXPECTED_END_TIME_S = @END_TIME_S@
EXPECTED_TIME_STEP_S = @TIME_STEP_S@
RESULT_PREFIX = @RESULT_PREFIX@
OUT = {}

SETUP_RESULTS = {}
try:
    _setup_fh = open(os.path.join(RD, "results.json"), "rb")
    try:
        SETUP_RESULTS = json.loads(_setup_fh.read().decode("utf-8"))
    finally:
        _setup_fh.close()
except Exception:
    SETUP_RESULTS = {}


def _scan_history_field(field):
    try:
        inputs = list(field.Inputs)
        if len(inputs) != 1:
            return {"error": "expected 1 input, got %d" % len(inputs)}
        output = field.Output
        return {
            "times": [clean(item) for item in list(inputs[0].DiscreteValues)],
            "values": [clean(item) for item in list(output.DiscreteValues)],
            "unit": clean(getattr(output, "Unit", "")),
        }
    except Exception as exc:
        return {"error": repr(exc)}


def scan_history_fields(analysis):
    result = {}
    for child in analysis.Children:
        try:
            cl = kind_of(child).lower()
            if cl == "temperature":
                result["temperature"] = _scan_history_field(child.Magnitude)
            elif cl == "heatflow":
                result["heat_flow"] = _scan_history_field(child.Magnitude)
            elif "heatgeneration" in cl or "internalheat" in cl:
                result["internal_heat_generation"] = _scan_history_field(child.Magnitude)
            elif cl == "convection":
                result["film_coefficient"] = _scan_history_field(child.FilmCoefficient)
                result["ambient_temperature"] = _scan_history_field(child.AmbientTemperature)
        except Exception as exc:
            result["error_" + str(len(result))] = repr(exc)
    return result


def history_record_matches(expected, actual):
    try:
        expected_times = list(expected.get("times") or [])
        expected_values = list(expected.get("values") or [])
        actual_times = list(actual.get("times") or [])
        actual_values = list(actual.get("values") or [])
        if not expected_times or len(expected_times) != len(actual_times):
            return False
        if len(expected_values) != len(actual_values):
            return False
        expected_unit = clean(expected.get("value_unit", "")).lower()
        actual_unit = clean(actual.get("unit", "")).lower()
        if expected_unit != actual_unit:
            return False
        for index in range(len(expected_times)):
            expected_time, expected_time_unit = parse_time_quantity(expected_times[index])
            actual_time, actual_time_unit = parse_time_quantity(actual_times[index])
            if expected_time_unit not in ("s", "sec", "secs", "second", "seconds"):
                return False
            if actual_time_unit not in ("s", "sec", "secs", "second", "seconds"):
                return False
            if abs(expected_time - actual_time) > max(1e-12, 1e-9 * abs(expected_time)):
                return False
            expected_value, _ = parse_time_quantity(expected_values[index])
            actual_value, _ = parse_time_quantity(actual_values[index])
            if abs(expected_value - actual_value) > max(1e-9, 1e-9 * abs(expected_value)):
                return False
        return True
    except Exception:
        return False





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


def classify_thermal_analysis(analysis):
    physics = clean(getattr(analysis, "PhysicsType", "")).lower()
    analysis_type = clean(getattr(analysis, "AnalysisType", "")).lower()
    localized = clean(getattr(analysis, "LocalizedAnalysisType", "")).lower()
    kind = kind_of(analysis).lower()
    name = clean(getattr(analysis, "Name", "")).lower()
    text = " | ".join([analysis_type, localized, kind, name])
    if "transient" in text:
        return "transient"
    if "steady" in text or analysis_type == "static" or analysis_type == "steady-state":
        return "steady"
    if physics and physics != "thermal" and "thermal" not in physics:
        return "non_thermal"
    initial_hint = False
    try:
        for child in analysis.Children:
            ckind = kind_of(child).lower()
            if "initialcondition" in ckind or "initialtemperature" in ckind:
                initial_hint = True
    except Exception:
        pass
    settings_hint = False
    try:
        settings = analysis.AnalysisSettings
        for attr in ("InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep"):
            try:
                if getattr(settings, attr) is not None:
                    settings_hint = True
            except Exception:
                pass
    except Exception:
        pass
    if initial_hint or settings_hint:
        return "transient"
    return "unknown"


def collect_imported_objects(obj, path, depth, rows):
    if depth > 4:
        return
    try:
        children = list(obj.Children)
    except Exception:
        children = []
    for child in children:
        k = kind_of(child)
        name = clean(getattr(child, "Name", ""))
        kl = k.lower()
        nl = name.lower()
        if ("imported" in kl) or ("imported" in nl) or ("initial" in kl and "temperature" in kl) or ("bodytemperature" in kl):
            rows.append({
                "path": path + "/" + k,
                "kind": k,
                "name": name,
                "state": state_of(child),
                "props": probe_props(child, (
                    "Source", "SourceFile", "SourceProject", "SourceDesign",
                    "SourceSolution", "Environment", "LinkedAnalysis",
                    "ApplyAs", "Algorithm", "Mapping", "MappingControl",
                    "ScopingMethod", "Suppressed", "InputType",
                    "InitialTemperature", "DefineBy", "ObjectState",
                    "TransferTemperaturesDuringSolve", "SourceDimension",
                    "TransferStep", "ResultFile",
                    "DeleteMappedDataFilesAfterImport",
                )),
            })
        collect_imported_objects(child, path + "/" + k, depth + 1, rows)


def imported_initial_temperature_objects(analysis):
    rows = []
    collect_imported_objects(analysis, clean(getattr(analysis, "Name", "")), 0, rows)
    return rows


def collect_initial_conditions(obj, path, depth, rows):
    if depth > 3:
        return
    try:
        children = list(obj.Children)
    except Exception:
        children = []
    for child in children:
        k = kind_of(child)
        kl = k.lower()
        if "initialconditions" in kl and "condition" in kl and kl != "initialcondition":
            collect_initial_conditions(child, path + "/" + k, depth + 1, rows)
        elif "initialcondition" in kl or "initialtemperature" in kl:
            rows.append((child, path + "/" + k))
        else:
            continue


def initial_condition_links(analysis, steady=None):
    rows = []
    steady_name = clean(getattr(steady, "Name", "")) if steady is not None else ""
    transient_name = clean(getattr(analysis, "Name", ""))
    candidates = []
    collect_initial_conditions(analysis, transient_name, 0, candidates)
    for child, path in candidates:
        k = kind_of(child)
        rec = {
            "path": path,
            "kind": k,
            "name": clean(getattr(child, "Name", "")),
            "state": state_of(child),
            "props": probe_props(child, (
                "InitialTemperature", "InitialTemperatureValue", "DefineBy",
                "ObjectState", "ReferenceTemperature",
            )),
            "initial_environment_present": False,
            "initial_environment_name": None,
            "initial_environment_kind": None,
            "initial_environment_analysis_type": None,
            "initial_environment_matches_steady": False,
        }
        try:
            env = getattr(child, "InitialEnvironment", None)
            if env is not None:
                env_name = clean(getattr(env, "Name", ""))
                env_type = clean(getattr(env, "AnalysisType", ""))
                env_localized = clean(getattr(env, "LocalizedAnalysisType", ""))
                env_physics = clean(getattr(env, "PhysicsType", ""))
                rec["initial_environment_present"] = bool(env_name)
                rec["initial_environment_name"] = env_name
                rec["initial_environment_kind"] = kind_of(env)
                rec["initial_environment_analysis_type"] = env_type
                rec["initial_environment_localized_type"] = env_localized
                rec["initial_environment_physics_type"] = env_physics
                matches = False
                if steady_name and env_name == steady_name:
                    matches = True
                elif env_name and env_name != transient_name:
                    env_type_low = env_type.lower()
                    env_loc_low = env_localized.lower()
                    env_phys_low = env_physics.lower()
                    if (
                        env_type_low in ("static", "steady-state", "steady")
                        and (not env_phys_low or "thermal" in env_phys_low)
                    ):
                        matches = True
                    elif "steady" in env_loc_low and "thermal" in env_loc_low:
                        matches = True
                rec["initial_environment_matches_steady"] = matches
        except Exception as exc:
            rec["initial_environment_error"] = repr(exc)
        init_temp = clean(rec.get("props", {}).get("InitialTemperature", ""))
        mode_norm = init_temp.lower().replace("-", "").replace("_", "").replace(" ", "")
        rec["initial_temperature_mode"] = init_temp
        rec["linked"] = bool(
            rec["initial_environment_present"]
            and rec["initial_environment_matches_steady"]
            and mode_norm == "nonuniform"
        )
        rows.append(rec)
    return rows


def linked_initial_condition(rows):
    for row in rows:
        if row.get("linked"):
            return row
    return None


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
        ("MaximumOfMaximumOverTime", "maximum_over_time"),
        ("MinimumOfMinimumOverTime", "minimum_over_time"),
        ("IsSolved", "is_solved"),
        ("MaximumOccursOn", "maximum_occurs_on"),
        ("MinimumOccursOn", "minimum_occurs_on"),
        ("Total", "total"),
    ):
        try:
            value = getattr(child, attr)
            if value is not None:
                rec[key] = clean(value)
        except Exception as exc:
            rec[key] = "ERR " + repr(exc)
    return rec


def read_material_values(material):
    out = {}
    try:
        d = material.GetAsDictionary()
    except Exception as exc:
        out["dictionary_error"] = repr(exc)
        return out
    for key in d.keys():
        skey = clean(key)
        entry = d[key]
        if skey == "Isotropic Thermal Conductivity":
            try:
                out["thermal_conductivity_unit"] = clean(entry["Thermal Conductivity"][0])
                out["thermal_conductivity_values"] = [float(v) for v in entry["Thermal Conductivity"][1]]
                out["thermal_conductivity_W_mK"] = out["thermal_conductivity_values"][0]
                out["thermal_conductivity_temperature_unit"] = clean(entry["Temperature"][0])
                out["thermal_conductivity_temperatures"] = [float(v) for v in entry["Temperature"][1]]
            except Exception as exc:
                out["thermal_conductivity_error"] = repr(exc)
        elif skey == "Specific Heat Constant Pressure":
            try:
                out["specific_heat_unit"] = clean(entry["Specific Heat"][0])
                out["specific_heat_values"] = [float(v) for v in entry["Specific Heat"][1]]
                out["specific_heat_J_kgK"] = out["specific_heat_values"][0]
            except Exception as exc:
                out["specific_heat_error"] = repr(exc)
        elif skey == "Density":
            try:
                out["density_unit"] = clean(entry["Density"][0])
                out["density_values"] = [float(v) for v in entry["Density"][1]]
                out["density_kg_m3"] = out["density_values"][0]
            except Exception as exc:
                out["density_error"] = repr(exc)
        elif skey == "Isotropic Elasticity":
            try:
                out["youngs_modulus_Pa"] = float(entry["Young's Modulus"][1][0])
                out["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                out["elasticity_error"] = repr(exc)
        elif ("Secant Coefficient of Thermal Expansion" in skey) or ("Thermal Expansion" in skey):
            try:
                out["cte_key"] = skey
                out["cte_per_K"] = float(entry["Coefficient of Thermal Expansion"][1][0])
            except Exception as exc:
                out["cte_error"] = repr(exc)
    return out


def _close(actual, expected, rel=1e-9):
    return abs(float(actual) - float(expected)) <= max(
        1e-12, rel * max(abs(float(actual)), abs(float(expected))))


def _material_value_ok(mat, key, expected):
    if key not in mat:
        return False
    try:
        value = float(mat[key])
    except Exception:
        return False
    if value <= 0.0 or value != value:
        return False
    if expected is None:
        return True
    return _close(value, float(expected))


_READBACK_DENSITY_UNITS = ("kgm^-3", "kg/m^3")
_READBACK_K_UNITS = ("wm^-1k^-1", "wm^-1c^-1", "w/(m*k)", "w/(m*c)")
_READBACK_CP_UNITS = ("jkg^-1k^-1", "jkg^-1c^-1", "j/(kg*k)", "j/(kg*c)")


def _readback_unit_ok(unit_text, allowed):
    text = clean(unit_text).lower().replace(" ", "")
    return text in allowed


def parse_time_quantity(raw):
    text = clean(raw).replace("[", " ").replace("]", " ").split()
    if not text:
        raise Exception("cannot parse quantity: %r" % (raw,))
    value = float(text[0])
    unit = text[1].lower() if len(text) > 1 else ""
    return value, unit


def parse_length_mm(raw):
    text = clean(raw)
    parts = text.replace("[", " ").replace("]", " ").split()
    if not parts:
        raise Exception("cannot parse mesh.ElementSize readback: %r" % (text,))
    value = float(parts[0])
    unit = parts[1].lower() if len(parts) > 1 else "mm"
    factors = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "um": 0.001, "in": 25.4, "ft": 304.8}
    if unit not in factors:
        raise Exception("unsupported mesh.ElementSize unit %r in %r" % (unit, text))
    return value * factors[unit]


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
    OUT["schema_version"] = "1.0"
    OUT["generator"] = "thermal_transient_chain"
    OUT["analysis_count"] = str(len(analyses))
    inventory = []
    thermal = []
    for analysis in analyses:
        physics = clean(getattr(analysis, "PhysicsType", "")).lower()
        localized = clean(getattr(analysis, "LocalizedAnalysisType", "")).lower()
        row = {
            "name": clean(getattr(analysis, "Name", "")),
            "kind": kind_of(analysis),
            "analysis_type": clean(getattr(analysis, "AnalysisType", "")),
            "localized_analysis_type": clean(getattr(analysis, "LocalizedAnalysisType", "")),
            "physics_type": clean(getattr(analysis, "PhysicsType", "")),
            "classification": classify_thermal_analysis(analysis),
            "state": state_of(analysis),
            "solution_state": state_of(analysis.Solution),
        }
        inventory.append(row)
        if physics == "thermal" or (not physics and "thermal" in localized):
            thermal.append(analysis)
    OUT["analyses_inventory"] = inventory
    if len(thermal) != 2:
        raise RuntimeError("expected exactly two thermal analyses after update, got %d; inventory=%r" % (
            len(thermal), inventory))
    steady = None
    transient = None
    for analysis in thermal:
        cls = classify_thermal_analysis(analysis)
        if cls == "steady":
            if steady is not None:
                raise RuntimeError("more than one steady thermal analysis after update")
            steady = analysis
        elif cls == "transient":
            if transient is not None:
                raise RuntimeError("more than one transient thermal analysis after update")
            transient = analysis
    if steady is None or transient is None:
        raise RuntimeError("could not discriminate steady/transient thermal analyses after update; inventory=%r" % (inventory,))

    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if ACTIVE_BODY_INDICES is None:
        active_indices = [i for i in range(len(bodies))]
    else:
        active_indices = [int(i) for i in ACTIVE_BODY_INDICES]
    active_materials = sorted(set([
        clean(bodies[i].Material) for i in active_indices if 0 <= i < len(bodies)
    ]))
    OUT["active_material_names"] = active_materials

    for prefix, analysis in (("steady_thermal", steady), ("transient_thermal", transient)):
        rec = {
            "prefix": prefix,
            "analysis_name": clean(getattr(analysis, "Name", "")),
            "analysis_type": clean(getattr(analysis, "AnalysisType", "")),
            "analysis_kind": kind_of(analysis),
            "physics_type": clean(getattr(analysis, "PhysicsType", "")),
            "localized_analysis_type": clean(getattr(analysis, "LocalizedAnalysisType", "")),
            "classification": classify_thermal_analysis(analysis),
            "analysis_state": state_of(analysis),
            "solution_state": state_of(analysis.Solution),
            "children": [],
            "results": [],
        }
        for child in analysis.Children:
            rec["children"].append({
                "kind": kind_of(child),
                "name": clean(getattr(child, "Name", "")),
                "state": state_of(child),
                "props": probe_props(child, (
                    "Source", "SourceFile", "SourceProject", "SourceDesign",
                    "SourceSolution", "Environment", "LinkedAnalysis",
                    "ApplyAs", "Algorithm", "Mapping", "MappingControl",
                    "ScopingMethod", "Suppressed", "InputType",
                    "InitialTemperature", "DefineBy", "ObjectState",
                    "TransferTemperaturesDuringSolve", "SourceDimension",
                    "TransferStep", "ResultFile",
                    "DeleteMappedDataFilesAfterImport",
                )),
            })
        for child in analysis.Solution.Children:
            rec["results"].append(result_record(child))
        copy_solver_log(analysis, "solve_out_%s.txt" % prefix, rec)
        OUT[prefix] = rec
        OUT[prefix + "_analysis_name"] = rec["analysis_name"]
        OUT[prefix + "_analysis_type"] = rec["analysis_type"]
        OUT[prefix + "_analysis_kind"] = rec["analysis_kind"]
        OUT[prefix + "_physics_type"] = rec["physics_type"]
        OUT[prefix + "_localized_analysis_type"] = rec["localized_analysis_type"]
        OUT[prefix + "_analysis_state"] = rec["analysis_state"]
        OUT[prefix + "_solution_state"] = rec["solution_state"]
        OUT[prefix + "_result_count"] = len(rec["results"])
        temperature_records = []
        for result in rec["results"]:
            k = result["kind"]
            if k == "TemperatureResult":
                temperature_records.append(result)
                tag = prefix + "_result_TemperatureResult_"
                OUT[tag + "state"] = result.get("state")
                for field in ("maximum", "minimum", "average", "maximum_over_time",
                              "minimum_over_time", "is_solved", "name"):
                    if field in result:
                        OUT[tag + field] = result[field]
        if temperature_records:
            first_temp = temperature_records[0]
            OUT[prefix + "_max_temperature"] = first_temp.get("maximum")
            OUT[prefix + "_min_temperature"] = first_temp.get("minimum")
            OUT[prefix + "_avg_temperature"] = first_temp.get("average")
            OUT[prefix + "_max_temperature_over_time"] = first_temp.get("maximum_over_time")
            OUT[prefix + "_min_temperature_over_time"] = first_temp.get("minimum_over_time")

    checks = {}
    try:
        settings = transient.AnalysisSettings
        settings_out = {}
        for prop in (
            "StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep",
            "MinimumTimeStep", "AutomaticTimeStepping", "SolutionMethod", "StoreResultsAt",
        ):
            try:
                settings_out[prop] = clean(getattr(settings, prop))
            except Exception as exc:
                settings_out[prop] = "ERR " + repr(exc)
        OUT["transient_thermal_settings"] = settings_out
    except Exception as exc:
        OUT["transient_thermal_settings_error"] = repr(exc)
        settings_out = {}
    if EXPECTED_END_TIME_S is not None:
        try:
            value, unit = parse_time_quantity(settings_out.get("StepEndTime"))
            checks["transient_step_end_time_matches_request"] = (
                unit in ("s", "sec", "secs", "second", "seconds")
                and abs(value - float(EXPECTED_END_TIME_S))
                <= max(1e-12, 1e-9 * abs(float(EXPECTED_END_TIME_S)))
            )
        except Exception:
            checks["transient_step_end_time_matches_request"] = False
    if EXPECTED_TIME_STEP_S is not None:
        try:
            value, unit = parse_time_quantity(settings_out.get("TimeStep"))
            checks["transient_time_step_matches_request"] = (
                unit in ("s", "sec", "secs", "second", "seconds")
                and abs(value - float(EXPECTED_TIME_STEP_S))
                <= max(1e-12, 1e-9 * abs(float(EXPECTED_TIME_STEP_S)))
            )
        except Exception:
            checks["transient_time_step_matches_request"] = False

    history_fields = scan_history_fields(transient)
    OUT["history_fields"] = history_fields
    setup_thermal = {}
    try:
        setup_thermal = SETUP_RESULTS.get("transient_thermal_setup") or {}
    except Exception:
        setup_thermal = {}
    for expected_key, actual_key in (
        ("temperature_history", "temperature"),
        ("heat_flow_history", "heat_flow"),
        ("internal_heat_generation_history", "internal_heat_generation"),
        ("film_coefficient_history", "film_coefficient"),
        ("ambient_temperature_history", "ambient_temperature"),
    ):
        if expected_key not in setup_thermal:
            continue
        OUT["history_probe_" + expected_key] = history_fields.get(actual_key)
        checks[expected_key + "_persisted"] = history_record_matches(
            setup_thermal.get(expected_key) or {},
            history_fields.get(actual_key) or {},
        )

    imported_rows = imported_initial_temperature_objects(transient)
    ic_rows = initial_condition_links(transient, steady)
    linked_ic = linked_initial_condition(ic_rows)
    OUT["transient_thermal_imported_objects"] = imported_rows
    OUT["transient_thermal_initial_condition_links"] = ic_rows
    OUT["transient_thermal_initial_condition_link_present"] = linked_ic is not None
    OUT["transient_thermal_imported_initial_temperature_present"] = (
        len(imported_rows) > 0 or linked_ic is not None
    )
    OUT["transient_thermal_imported_initial_temperature_object_present"] = False
    selected_imported = None
    for row in imported_rows:
        text = (row.get("kind", "") + " " + row.get("name", "")).lower()
        if ("bodytemperature" in text) or ("imported" in text and "temperature" in text):
            selected_imported = row
            break
    if selected_imported is None and imported_rows:
        selected_imported = imported_rows[0]
    if selected_imported is not None:
        is_temperature_object = (
            "bodytemperature" in (selected_imported.get("kind", "") + " " + selected_imported.get("name", "")).lower()
            or "temperature" in (selected_imported.get("kind", "") + " " + selected_imported.get("name", "")).lower()
        )
        OUT["transient_thermal_imported_initial_temperature_object_present"] = is_temperature_object
        OUT["transient_thermal_imported_initial_temperature_kind"] = selected_imported.get("kind")
        OUT["transient_thermal_imported_initial_temperature_name"] = selected_imported.get("name")
        OUT["transient_thermal_imported_initial_temperature_state"] = selected_imported.get("state")
        OUT["transient_thermal_imported_initial_temperature_props"] = selected_imported.get("props")
        if selected_imported.get("state") == "Solved":
            OUT["transient_thermal_imported_body_temperature_state"] = selected_imported.get("state")
    if linked_ic is not None:
        OUT["transient_thermal_imported_initial_temperature_object_present"] = True
        OUT["transient_thermal_imported_initial_temperature_kind"] = linked_ic.get("kind")
        OUT["transient_thermal_imported_initial_temperature_name"] = linked_ic.get("name")
        OUT["transient_thermal_imported_initial_temperature_props"] = linked_ic.get("props")
        OUT["transient_thermal_imported_initial_temperature_link_mode"] = "initial_condition_environment"
        OUT["transient_thermal_initial_environment_name"] = linked_ic.get("initial_environment_name")
        OUT["transient_thermal_initial_environment_kind"] = linked_ic.get("initial_environment_kind")
        if (
            OUT.get("steady_thermal_analysis_state") == "Solved"
            and OUT.get("transient_thermal_analysis_state") == "Solved"
        ):
            OUT["transient_thermal_imported_initial_temperature_state"] = "Solved"
        else:
            OUT["transient_thermal_imported_initial_temperature_state"] = "Linked"

    OUT["materials"] = []
    for mat in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
        record = {"name": clean(mat.Name)}
        record.update(read_material_values(mat))
        OUT["materials"].append(record)
    OUT["material_count"] = len(OUT["materials"])
    selected_material = {}
    if len(active_materials) == 1:
        for mat in OUT["materials"]:
            if mat.get("name") == active_materials[0]:
                selected_material = mat
                break
    if not selected_material and OUT["materials"]:
        selected_material = OUT["materials"][0]
    OUT["material"] = selected_material

    mesh = model.Mesh
    mrec = {}
    try:
        raw = mesh.ElementSize
        actual_size = parse_length_mm(raw)
        mrec["element_size_readback"] = clean(raw)
        mrec["element_size_mm"] = actual_size
        mrec["use_adaptive_sizing_readback"] = clean(mesh.UseAdaptiveSizing)
        for key, attr in (("nodes", "Nodes"), ("elements", "Elements")):
            try:
                mrec[key] = clean(getattr(mesh, attr))
            except Exception as exc:
                mrec[key] = "ERR " + repr(exc)
        OUT["mesh"] = mrec
        OUT["mesh_element_size_mm"] = actual_size
        OUT["mesh_element_size_readback"] = clean(raw)
        OUT["mesh_use_adaptive_sizing_readback"] = clean(mesh.UseAdaptiveSizing)
    except Exception as exc:
        OUT["mesh"] = {"error": repr(exc)}
    try:
        OUT["temperature_unit"] = clean(ExtAPI.DataModel.CurrentUnitFromQuantityName("Temperature"))
    except Exception as exc:
        OUT["temperature_unit"] = "ERR " + repr(exc)

    checks["two_thermal_analyses"] = len(thermal) == 2
    checks["steady_thermal_identified"] = classify_thermal_analysis(steady) == "steady"
    checks["transient_thermal_identified"] = classify_thermal_analysis(transient) == "transient"
    checks["steady_thermal_analysis_solved"] = OUT.get("steady_thermal_analysis_state") == "Solved"
    checks["steady_thermal_solution_solved"] = OUT.get("steady_thermal_solution_state") == "Solved"
    checks["transient_thermal_analysis_solved"] = OUT.get("transient_thermal_analysis_state") == "Solved"
    checks["transient_thermal_solution_solved"] = OUT.get("transient_thermal_solution_state") == "Solved"
    checks["steady_thermal_results_nonempty"] = len(OUT.get("steady_thermal", {}).get("results", [])) > 0
    checks["transient_thermal_results_nonempty"] = len(OUT.get("transient_thermal", {}).get("results", [])) > 0
    checks["steady_thermal_temperature_result_solved"] = (
        OUT.get("steady_thermal_result_TemperatureResult_state") == "Solved"
    )
    checks["transient_thermal_temperature_result_solved"] = (
        OUT.get("transient_thermal_result_TemperatureResult_state") == "Solved"
    )
    for prefix in ("steady_thermal", "transient_thermal"):
        for field in ("maximum", "minimum", "average"):
            value = clean(OUT.get(prefix + "_result_TemperatureResult_" + field, ""))
            checks[prefix + "_temperature_result_" + field + "_present"] = bool(value) and not value.startswith("ERR")
    checks["transient_thermal_initial_condition_link_present"] = bool(
        OUT.get("transient_thermal_initial_condition_link_present")
    )
    checks["transient_thermal_imported_initial_temperature_present"] = bool(
        OUT.get("transient_thermal_imported_initial_temperature_present")
    )
    checks["transient_thermal_imported_initial_temperature_object_present"] = bool(
        OUT.get("transient_thermal_imported_initial_temperature_object_present")
    )
    checks["transient_thermal_imported_initial_temperature_solved"] = (
        OUT.get("transient_thermal_imported_initial_temperature_state") == "Solved"
    )
    checks["transient_thermal_initial_condition_environment_points_to_steady"] = (
        bool(linked_ic is not None and linked_ic.get("initial_environment_matches_steady"))
        if linked_ic is not None else True
    )
    checks["mesh_adaptive_disabled"] = OUT.get("mesh_use_adaptive_sizing_readback") == "False"
    try:
        actual_size = float(OUT.get("mesh_element_size_mm"))
        if EXPECTED_ELEMENT_SIZE_MM is None:
            checks["mesh_element_size_matches_request"] = actual_size > 0.0
        else:
            checks["mesh_element_size_matches_request"] = abs(
                actual_size - float(EXPECTED_ELEMENT_SIZE_MM)
            ) <= max(1e-9, 1e-6 * abs(float(EXPECTED_ELEMENT_SIZE_MM)))
    except Exception:
        checks["mesh_element_size_matches_request"] = False
    checks["single_material"] = (
        len(active_materials) == 1
        and any(mat.get("name") == active_materials[0] for mat in OUT["materials"])
    )
    checks["material_density_matches_request"] = _material_value_ok(
        selected_material, "density_kg_m3", MATERIAL_DENSITY)
    checks["material_density_single_point"] = len(selected_material.get("density_values", [])) == 1
    checks["material_k_matches_request"] = _material_value_ok(
        selected_material, "thermal_conductivity_W_mK", MATERIAL_K)
    checks["material_k_single_point"] = len(selected_material.get("thermal_conductivity_values", [])) == 1
    checks["material_cp_matches_request"] = _material_value_ok(
        selected_material, "specific_heat_J_kgK", MATERIAL_CP)
    checks["material_cp_single_point"] = len(selected_material.get("specific_heat_values", [])) == 1
    checks["material_density_unit_supported"] = _readback_unit_ok(
        selected_material.get("density_unit"), _READBACK_DENSITY_UNITS)
    checks["material_k_unit_supported"] = _readback_unit_ok(
        selected_material.get("thermal_conductivity_unit"), _READBACK_K_UNITS)
    checks["material_cp_unit_supported"] = _readback_unit_ok(
        selected_material.get("specific_heat_unit"), _READBACK_CP_UNITS)
    OUT["material_alpha_present"] = "cte_per_K" in selected_material
    OUT["checks"] = checks
    failed = sorted([k for k in checks.keys() if not checks[k]])
    OUT["failed_checks"] = failed
    if failed:
        raise RuntimeError("thermal transient chain readback checks failed: " + ", ".join(failed))


try:
    main()
    OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


# ---------------------------------------------------------------------------
# Workbench journal for two linked thermal systems
# ---------------------------------------------------------------------------

_JOURNAL_TEMPLATE = r'''# CAE-AUTO generated Workbench journal: Steady-State Thermal -> Transient Thermal. ASCII only.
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

STEADY_THERMAL_TEMPLATE = "Steady-State Thermal"
TRANSIENT_THERMAL_TEMPLATE = "Transient Thermal"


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
    steady_tpl = GetTemplate(TemplateName=STEADY_THERMAL_TEMPLATE, Solver="ANSYS")
    steady = GetSystem(Name=steady_tpl.CreateSystem().Name)
    log("[OK] created steady thermal system " + unicode(steady.Name))
    src = geom_sys.GetComponent(Name="Geometry")
    dst = steady.GetComponent(Name="Geometry")
    CreateSharesConnection(ReplaceComponent=dst, ComponentToShare=src)
    log("[OK] geometry shared into steady thermal system")
    Save(FilePath=PROJ, Overwrite=True)
    log("[OK] saved before steady thermal geometry update")
    steady.Update()
    log("[OK] steady thermal geometry Update completed in %.1fs" % (time.time() - t0))
    Save(FilePath=PROJ, Overwrite=True)
    write_text(os.path.join(ROUND_DIR, "workbench_steady_thermal_system.txt"), unicode(steady.Name))

    # 3. Linked downstream system: Transient Thermal created from the steady
    #    thermal system with the Workbench template+system call.
    link_error = None
    transient = None
    returned = None
    try:
        transient_tpl = GetTemplate(TemplateName=TRANSIENT_THERMAL_TEMPLATE, Solver="ANSYS")
        returned = CreateSystemFromTemplateAndSystem(Template=transient_tpl, System=steady)
        log("CreateSystemFromTemplateAndSystem returned %r" % (returned,))
        transient_name = unicode(returned).rsplit(":", 1)[-1].strip()
        transient = GetSystem(Name=transient_name)
        log("[OK] created linked transient thermal system " + unicode(transient.Name))
    except Exception as exc:
        link_error = repr(exc)
        log("[FAIL] CreateSystemFromTemplateAndSystem: " + link_error + "\n" + traceback.format_exc())
        raise

    log("systems now=" + repr(system_names()))
    log_components(steady, "steady")
    log_components(transient, "transient")
    write_text(os.path.join(ROUND_DIR, "workbench_transient_thermal_system.txt"), unicode(transient.Name))
    write_text(
        os.path.join(ROUND_DIR, "workbench_link.txt"),
        "link_method=CreateSystemFromTemplateAndSystem\nreturned=%s\nsteady=%s\ntransient=%s\n"
        % (returned, steady.Name, transient.Name),
    )
    Save(FilePath=PROJ, Overwrite=True)

    # 4. Send the Mechanical setup through the shared Model container.
    model = transient.GetContainer(ComponentName="Model")
    if model is None:
        model = steady.GetContainer(ComponentName="Model")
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
        steady.Update()
        log("[OK] steady thermal Update (solve/persist) completed in %.1fs" % (time.time() - t1))
        Save(FilePath=PROJ, Overwrite=True)
        t2 = time.time()
        transient.Update()
        log("[OK] transient thermal Update (initial temperature transfer + solve/persist) completed in %.1fs" % (time.time() - t2))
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


_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


def _render_template(
    template: str, replacements: dict[str, str], allowed_leftover: tuple[str, ...]
) -> str:
    script = template
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(_TOKEN_PATTERN.findall(script)))
    unexpected = [token for token in leftover if token not in allowed_leftover]
    if unexpected:
        raise RuntimeError(f"渲染后仍残留未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的纯热链 Mechanical 脚本不是 ASCII")
    return script


def _history_lists(
    history: tuple[TransientThermalHistoryPoint, ...],
) -> tuple[list[float], list[float]]:
    return (
        [float(point.time_s) for point in history],
        [float(point.value) for point in history],
    )


def render_thermal_transient_chain_setup(
    setup: ThermalTransientChainSetup,
    *,
    mesh_options: MeshOptions | None = None,
    diagnostic_only: bool = False,
) -> str:
    """Render the ASCII IronPython 2.7 setup for both thermal analyses."""
    setup.validate()
    material = setup.material
    sink_t, sink_v = _history_lists(setup.sink_temperature_history)
    source_t, source_v = _history_lists(setup.source_history)
    amb_t, amb_v = _history_lists(setup.convection_ambient_history)
    h_t, h_v = _history_lists(setup.convection_coefficient_history)
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps([int(x) for x in setup.active_body_indices]),
        "@SUPPRESS_INACTIVE@": "True" if setup.suppress_inactive_bodies else "False",
        "@FIXED_FACE_IDS@": json.dumps([int(x) for x in setup.fixed_face_ids]),
        "@TEMPERATURE_C@": repr(float(setup.temperature_C)),
        "@HEAT_FLOW_ENABLED@": "True" if setup.heat_flow_W is not None else "False",
        "@HEAT_FLOW_FACE_IDS@": json.dumps([int(x) for x in setup.heat_flow_face_ids]),
        "@HEAT_FLOW_W@": repr(float(setup.heat_flow_W)) if setup.heat_flow_W is not None else "0.0",
        "@BODY_POWER_ENABLED@": "True" if setup.body_heat_power_W is not None else "False",
        "@BODY_HEAT_POWER_W@": repr(float(setup.body_heat_power_W)) if setup.body_heat_power_W is not None else "0.0",
        "@BODY_VOLUME_M3@": repr(float(setup.body_volume_m3)) if setup.body_volume_m3 is not None else "0.0",
        "@HEAT_GENERATION_W_M3@": repr(float(setup.heat_generation_W_m3)) if setup.body_heat_power_W is not None else "0.0",
        "@SOURCE_HISTORY_TIMES_S@": json.dumps(source_t),
        "@SOURCE_HISTORY_VALUES_W@": json.dumps(source_v),
        "@CONVECTION_ENABLED@": "True" if setup.film_coefficient_W_m2K is not None else "False",
        "@CONVECTION_FACE_IDS@": json.dumps([int(x) for x in setup.convection_face_ids]),
        "@AMBIENT_C@": repr(float(setup.ambient_C)) if setup.ambient_C is not None else "0.0",
        "@FILM_COEFFICIENT_W_M2K@": repr(float(setup.film_coefficient_W_m2K)) if setup.film_coefficient_W_m2K is not None else "0.0",
        "@SINK_TEMPERATURE_HISTORY_TIMES_S@": json.dumps(sink_t),
        "@SINK_TEMPERATURE_HISTORY_VALUES_C@": json.dumps(sink_v),
        "@CONVECTION_AMBIENT_HISTORY_TIMES_S@": json.dumps(amb_t),
        "@CONVECTION_AMBIENT_HISTORY_VALUES_C@": json.dumps(amb_v),
        "@CONVECTION_COEFFICIENT_HISTORY_TIMES_S@": json.dumps(h_t),
        "@CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K@": json.dumps(h_v),
        "@INSULATED_FACE_IDS@": json.dumps([int(x) for x in setup.insulated_face_ids]),
        "@ELEMENT_SIZE_MM@": repr(float(setup.element_size_mm)),
        "@END_TIME_S@": repr(float(setup.end_time_s)),
        "@TIME_STEP_S@": repr(float(setup.time_step_s)),
        "@MATERIAL_ENABLED@": "True" if material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(material.label if material is not None else ""),
        "@MATERIAL_DENSITY@": repr(float(material.density_kg_m3)) if material is not None else "0.0",
        "@MATERIAL_K@": repr(float(material.thermal_conductivity_W_mK)) if material is not None else "0.0",
        "@MATERIAL_CP@": repr(float(material.specific_heat_J_kgK)) if material is not None else "0.0",
        "@RESULT_PREFIX@": json.dumps(setup.result_prefix),
        "@DIAGNOSTIC_ONLY@": "True" if diagnostic_only else "False",
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    return _render_template(_SETUP_TEMPLATE, replacements, ("@ROUND_DIR@",))


def render_thermal_transient_chain_readback(
    setup: ThermalTransientChainSetup | None = None,
) -> str:
    """Render the ASCII IronPython 2.7 post-update readback script."""
    if setup is not None:
        setup.validate()
        active = json.dumps([int(x) for x in setup.active_body_indices])
        material_enabled = "True" if setup.material is not None else "False"
        material = setup.material
        density = repr(float(material.density_kg_m3)) if material is not None else "None"
        k = repr(float(material.thermal_conductivity_W_mK)) if material is not None else "None"
        cp = repr(float(material.specific_heat_J_kgK)) if material is not None else "None"
        expected_size = repr(float(setup.element_size_mm))
        expected_end_time = repr(float(setup.end_time_s))
        expected_time_step = repr(float(setup.time_step_s))
        prefix = json.dumps(setup.result_prefix)
    else:
        active = "None"
        material_enabled = "False"
        density = "None"
        k = "None"
        cp = "None"
        expected_size = "None"
        expected_end_time = "None"
        expected_time_step = "None"
        prefix = '""'
    replacements = {
        "@ACTIVE_BODY_INDICES@": active,
        "@MATERIAL_ENABLED@": material_enabled,
        "@MATERIAL_DENSITY@": density,
        "@MATERIAL_K@": k,
        "@MATERIAL_CP@": cp,
        "@EXPECTED_ELEMENT_SIZE_MM@": expected_size,
        "@END_TIME_S@": expected_end_time,
        "@TIME_STEP_S@": expected_time_step,
        "@RESULT_PREFIX@": prefix,
    }
    return _render_template(_READBACK_TEMPLATE, replacements, ("@ROUND_DIR@",))


def _iron_string(value: str | Path) -> str:
    text = str(value)
    if not text.isascii():
        raise ValueError(f"Workbench 批处理路径/模板必须为 ASCII: {text!r}")
    return json.dumps(text)


def render_thermal_transient_chain_journal(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    setup_script_name: str = "mech_setup.py",
    readback_script_name: str | None = "mech_readback.py",
    setup_timeout_s: int = 420,
    finalize_update: bool = True,
) -> str:
    """Return an ASCII IronPython 2.7 Workbench journal linking steady -> transient thermal."""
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


def run_thermal_transient_chain(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    config: ThermalTransientChainSetup,
    mesh_options: MeshOptions | None = None,
    timeout_s: int = 1800,
    setup_timeout_s: int = 420,
    lease_timeout_s: float | None = None,
    version: str = "252",
    finalize_update: bool = True,
    diagnostic_only: bool = False,
    input_prepared: bool = False,
) -> WorkbenchBatchResult:
    """Run one real two-system Steady-State Thermal -> Transient Thermal job.

    Same lease/wrapper contract as ``run_thermal_static_chain``: fresh ASCII
    round directory, ``SolverLease`` at the shared lock, RunWB2 ``-B -R`` with
    stdout/stderr captured in the run directory, DONE/FAILED markers.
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
    setup_script = render_thermal_transient_chain_setup(
        config, mesh_options=mesh_options, diagnostic_only=diagnostic_only
    )
    readback_script = render_thermal_transient_chain_readback(config) if finalize_update else None
    if not input_prepared:
        run_dir.mkdir(parents=True)
        input_dir = run_dir / "input"
        input_dir.mkdir()
        staged_name = geometry.name if geometry.name.isascii() else f"model{geometry.suffix.lower()}"
        staged_geometry = input_dir / staged_name
        shutil.copy2(geometry, staged_geometry)

    def _substitute(text: str) -> str:
        return text.replace("@ROUND_DIR@", str(run_dir).replace("\\", "\\\\"))

    journal = render_thermal_transient_chain_journal(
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
