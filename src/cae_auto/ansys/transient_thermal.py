"""Single-analysis Transient Thermal setup/readback scripts (ANSYS v252).

This module owns the declarative ``TransientThermalSetup`` object and the
IronPython 2.7 Mechanical scripts for a standalone linear transient thermal
analysis (Workbench template ``Transient Thermal``).

Verified/borrowed Mechanical thermal API patterns come from
``mechanical_thermal.py`` (steady-state thermal loads/Field.Output API) and
``transient_structural.py`` (transient time controls and tabular Field
histories).  Transient Thermal specific points still require a real v252 probe:
the exact initial-temperature setter/readback attribute, transient-time-table
Field semantics and over-time result property names are handled with explicit
candidate attempts and fail-closed readback (see the module report / probe
checklist).

Material policy: the unique existing shared Engineering Data material is edited
in place (Density + Thermal Conductivity + Specific Heat) so the imported
material's CTE (alpha) and other properties are preserved.  Density is written
and read back explicitly because transient thermal energy storage requires
rho*cp; silently ignoring density is not allowed.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from .mesh_script import MeshOptions, render_mesh_block


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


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
class TransientThermalHistoryPoint:
    """One time-history point for a transient-thermal boundary value."""

    time_s: float
    value: float

    def __post_init__(self) -> None:
        if not _is_finite_number(self.time_s) or float(self.time_s) < 0.0:
            raise ValueError(
                f"TransientThermalHistoryPoint.time_s 必须是有限非负数，实际为 {self.time_s!r}"
            )
        if not _is_finite_number(self.value):
            raise ValueError(
                f"TransientThermalHistoryPoint.value 必须是有限数，实际为 {self.value!r}"
            )

    def to_dict(self) -> dict[str, float]:
        return {"time_s": float(self.time_s), "value": float(self.value)}


@dataclass(frozen=True)
class TransientThermalMaterialOverride:
    """Density / k / cp written in place on the unique existing material."""

    label: str
    density_kg_m3: float
    thermal_conductivity_W_mK: float
    specific_heat_J_kgK: float

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if (
            not isinstance(self.label, str)
            or not self.label
            or not self.label.isascii()
            or len(self.label) > 64
            or self.label != self.label.strip()
        ):
            raise ValueError(
                f"material.label 必须是 1-64 字符 ASCII 名称（无首尾空白），实际为 {self.label!r}"
            )
        for name, value in (
            ("density_kg_m3", self.density_kg_m3),
            ("thermal_conductivity_W_mK", self.thermal_conductivity_W_mK),
            ("specific_heat_J_kgK", self.specific_heat_J_kgK),
        ):
            if not _is_finite_number(value):
                raise ValueError(f"material.{name} 必须是有限数，实际为 {value!r}")
            if float(value) <= 0.0:
                raise ValueError(f"material.{name} 必须大于 0，实际为 {value!r}")


def validate_history_series(
    label: str,
    history: tuple[TransientThermalHistoryPoint, ...],
    *,
    end_time_s: float,
    lower_exclusive: float | None = None,
    reject_all_zero: bool = False,
) -> None:
    """Re-validate a history tuple after ``model_copy`` mutations."""
    if not isinstance(history, tuple):
        raise ValueError(f"{label} 必须是 TransientThermalHistoryPoint 元组")
    if not history:
        raise ValueError(f"{label} 不能为空（缺失时请传空元组）")
    if len(history) < 2:
        raise ValueError(f"{label} 至少需要 2 个时间点")
    if any(not isinstance(point, TransientThermalHistoryPoint) for point in history):
        raise ValueError(f"{label} 的每个元素都必须是 TransientThermalHistoryPoint")
    if float(history[0].time_s) != 0.0:
        raise ValueError(f"{label} 必须从 time_s=0 开始，实际为 {history[0].time_s!r}")
    for previous, current in zip(history, history[1:]):
        if float(current.time_s) <= float(previous.time_s):
            raise ValueError(
                f"{label}.time_s 必须严格递增：{previous.time_s!r} -> {current.time_s!r}"
            )
    if float(history[-1].time_s) > float(end_time_s):
        raise ValueError(
            f"{label} 末点 time_s={history[-1].time_s!r} 超过 end_time_s={end_time_s!r}"
        )
    if lower_exclusive is not None:
        bad = [p.value for p in history if float(p.value) <= lower_exclusive]
        if bad:
            raise ValueError(f"{label} 的 value 必须大于 {lower_exclusive}，实际含 {bad!r}")
    if reject_all_zero and all(float(point.value) == 0.0 for point in history):
        raise ValueError(f"{label} 不能全为 0")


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
class TransientThermalSetup:
    """Declarative setup for one standalone linear transient-thermal analysis.

    ``source_history`` values are absolute total source power in W (for a body
    source they are converted to W/m^3 using ``body_volume_m3``); when omitted
    the constant ``body_heat_power_W``/``heat_flow_W`` is used.  The other
    histories are absolute boundary values in C or W/(m^2*K).  All history
    tables are written to the Mechanical load Field as time/value pairs.
    """

    active_body_indices: tuple[int, ...]
    temperature_face_ids: tuple[int, ...] = ()
    temperature_C: float | None = None
    heat_flow_face_ids: tuple[int, ...] = ()
    heat_flow_W: float | None = None
    body_heat_power_W: float | None = None
    body_volume_m3: float | None = None
    convection_face_ids: tuple[int, ...] = ()
    ambient_C: float | None = None
    film_coefficient_W_m2K: float | None = None
    insulated_face_ids: tuple[int, ...] = ()
    probe_face_ids: tuple[int, ...] = ()
    element_size_mm: float = 2.0
    suppress_inactive_bodies: bool = True
    result_prefix: str = "transient_thermal"
    end_time_s: float = 1.0
    time_step_s: float = 0.1
    initial_temperature_C: float | None = None
    source_history: tuple[TransientThermalHistoryPoint, ...] = ()
    sink_temperature_history: tuple[TransientThermalHistoryPoint, ...] = ()
    convection_ambient_history: tuple[TransientThermalHistoryPoint, ...] = ()
    convection_coefficient_history: tuple[TransientThermalHistoryPoint, ...] = ()
    material: TransientThermalMaterialOverride | None = None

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

    @property
    def heat_generation_W_m3(self) -> float | None:
        if self.body_heat_power_W is None:
            return None
        assert self.body_volume_m3 is not None
        return float(self.body_heat_power_W) / float(self.body_volume_m3)

    def validate(self) -> None:
        _check_face_ids("active_body_indices", tuple(self.active_body_indices), allow_empty=False)
        if len(self.active_body_indices) != 1:
            raise ValueError("transient_thermal 只支持恰好一个活动体")
        has_face_source = bool(self.heat_flow_face_ids) or self.heat_flow_W is not None
        has_body_source = (
            self.body_heat_power_W is not None or self.body_volume_m3 is not None
        )
        if has_face_source and has_body_source:
            raise ValueError("transient_thermal 只支持一个热源：面热流与体发热不能同时给出")
        if not has_face_source and not has_body_source:
            raise ValueError("transient_thermal 至少需要一个热源")

        # Reuse the verified steady-thermal spatial validation (face ids,
        # temperature/convection pairings, boundary conflicts, prefix, mesh).
        from .mechanical_thermal import MechanicalThermalSetup

        MechanicalThermalSetup(
            active_body_indices=tuple(self.active_body_indices),
            temperature_face_ids=tuple(self.temperature_face_ids),
            temperature_C=self.temperature_C,
            heat_flow_face_ids=tuple(self.heat_flow_face_ids),
            heat_flow_W=self.heat_flow_W,
            body_heat_power_W=self.body_heat_power_W,
            body_volume_m3=self.body_volume_m3,
            convection_face_ids=tuple(self.convection_face_ids),
            ambient_C=self.ambient_C,
            film_coefficient_W_m2K=self.film_coefficient_W_m2K,
            insulated_face_ids=tuple(self.insulated_face_ids),
            probe_face_ids=tuple(self.probe_face_ids),
            element_size_mm=self.element_size_mm,
            suppress_inactive_bodies=self.suppress_inactive_bodies,
            result_prefix=self.result_prefix,
        ).validate()

        if not self.temperature_face_ids or self.temperature_C is None:
            raise ValueError(
                "transient_thermal 需要 fixed support 定温面与 temperature_C 温度边界"
            )
        _check_face_ids("temperature_face_ids", tuple(self.temperature_face_ids), allow_empty=False)
        if not _is_finite_number(self.temperature_C):
            raise ValueError(f"temperature_C 必须是有限数，实际为 {self.temperature_C!r}")
        if float(self.temperature_C) <= -273.15:
            raise ValueError("temperature_C 必须高于绝对零度 -273.15")

        if not _is_finite_number(self.end_time_s) or float(self.end_time_s) <= 0.0:
            raise ValueError(f"end_time_s 必须是有限正数，实际为 {self.end_time_s!r}")
        if not _is_finite_number(self.time_step_s) or float(self.time_step_s) <= 0.0:
            raise ValueError(f"time_step_s 必须是有限正数，实际为 {self.time_step_s!r}")
        if float(self.time_step_s) > float(self.end_time_s):
            raise ValueError(
                f"time_step_s={self.time_step_s!r} 不能大于 end_time_s={self.end_time_s!r}"
            )
        if self.initial_temperature_C is None:
            raise ValueError(
                "单分析 transient_thermal 必须提供 initial_temperature_C"
                "（steady_thermal -> transient_thermal 链由稳态温度场提供初温）"
            )
        if not _is_finite_number(self.initial_temperature_C):
            raise ValueError(
                f"initial_temperature_C 必须是有限数，实际为 {self.initial_temperature_C!r}"
            )
        if float(self.initial_temperature_C) <= -273.15:
            raise ValueError("initial_temperature_C 必须高于绝对零度 -273.15")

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
        convection_enabled = (
            bool(self.convection_face_ids)
            and self.ambient_C is not None
            and self.film_coefficient_W_m2K is not None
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

    def to_dict(self) -> dict[str, object]:
        return {
            "active_body_indices": list(self.active_body_indices),
            "temperature_face_ids": list(self.temperature_face_ids),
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
            "probe_face_ids": list(self.probe_face_ids),
            "element_size_mm": self.element_size_mm,
            "suppress_inactive_bodies": self.suppress_inactive_bodies,
            "result_prefix": self.result_prefix,
            "end_time_s": self.end_time_s,
            "time_step_s": self.time_step_s,
            "initial_temperature_C": self.initial_temperature_C,
            "source_history": [p.to_dict() for p in self.source_history],
            "sink_temperature_history": [p.to_dict() for p in self.sink_temperature_history],
            "convection_ambient_history": [
                p.to_dict() for p in self.convection_ambient_history
            ],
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
        }


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Mechanical transient thermal setup (IronPython 2.7)."""
import json
import math
import os
import re
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
TEMPERATURE_ENABLED = @TEMPERATURE_ENABLED@
TEMPERATURE_FACE_IDS = @TEMPERATURE_FACE_IDS@
TEMPERATURE_C = @TEMPERATURE_C@
SINK_TEMPERATURE_HISTORY_TIMES_S = @SINK_TEMPERATURE_HISTORY_TIMES_S@
SINK_TEMPERATURE_HISTORY_VALUES_C = @SINK_TEMPERATURE_HISTORY_VALUES_C@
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
CONVECTION_AMBIENT_HISTORY_TIMES_S = @CONVECTION_AMBIENT_HISTORY_TIMES_S@
CONVECTION_AMBIENT_HISTORY_VALUES_C = @CONVECTION_AMBIENT_HISTORY_VALUES_C@
CONVECTION_COEFFICIENT_HISTORY_TIMES_S = @CONVECTION_COEFFICIENT_HISTORY_TIMES_S@
CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K = @CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K@
INSULATED_FACE_IDS = @INSULATED_FACE_IDS@
PROBE_FACE_IDS = @PROBE_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
RESULT_PREFIX = @RESULT_PREFIX@
END_TIME_S = @END_TIME_S@
TIME_STEP_S = @TIME_STEP_S@
INITIAL_TEMPERATURE_C = @INITIAL_TEMPERATURE_C@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_LABEL = @MATERIAL_LABEL@
MATERIAL_DENSITY = @MATERIAL_DENSITY@
MATERIAL_K = @MATERIAL_K@
MATERIAL_CP = @MATERIAL_CP@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
RES = {}


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def write_json(name, data):
    write_text(os.path.join(RD, name), json.dumps(data, ensure_ascii=True, sort_keys=True))


def clean_text(value):
    try:
        return unicode(value).replace(u"\x00", u"").strip()
    except Exception:
        return str(value)


def kind_of(obj):
    try:
        return clean_text(obj.GetType().Name)
    except Exception:
        return "Object"


def state_of(obj, attr="ObjectState"):
    try:
        return clean_text(getattr(obj, attr))
    except Exception:
        return "?"


def require_solved(obj, label):
    state = state_of(obj)
    if state != "Solved":
        raise RuntimeError("%s ObjectState is %r, expected Solved" % (label, state))


def require_metric(obj, attr, label):
    try:
        text = clean_text(getattr(obj, attr))
    except Exception as exc:
        raise RuntimeError("%s.%s readback failed: %r" % (label, attr, exc))
    if not text:
        raise RuntimeError("%s.%s readback is empty" % (label, attr))
    return text


def optional_metric(obj, attr):
    try:
        value = getattr(obj, attr)
        if value is None:
            return None
        return clean_text(value)
    except Exception as exc:
        return "ERR " + repr(exc)


def parse_quantity(text):
    raw = clean_text(text)
    match = _QUANTITY_RE.match(raw)
    if not match:
        raise RuntimeError("cannot parse Mechanical quantity: %r" % (raw,))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise RuntimeError("non-finite Mechanical quantity: %r" % (raw,))
    unit = (match.group(2) or "").strip().lower()
    return value, unit


def parse_first_number(text):
    cleaned = clean_text(text).replace("[", " ").replace("]", " ").replace(",", " ")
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
    unit = clean_text(unit_text)
    if "W mm^-1 mm^-1 mm^-1" in unit or "W/mm^3" in unit:
        return 1e-9
    if "W m^-1 m^-1 m^-1" in unit or "W/m^3" in unit:
        return 1.0
    raise RuntimeError("unexpected heat generation unit: %r" % unit)


def film_unit_scale(unit_text):
    unit = clean_text(unit_text)
    if not ("C^-1" in unit or "K^-1" in unit):
        raise RuntimeError("unexpected film coefficient unit: %r" % unit)
    if "W mm^-1 mm^-1" in unit or "W mm^-2" in unit:
        return 1e-6
    if "W m^-1 m^-1" in unit or "W m^-2" in unit:
        return 1.0
    raise RuntimeError("unexpected film coefficient unit: %r" % unit)


def input_temperature_expected(unit_text, celsius):
    unit = clean_text(unit_text).strip().lower()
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
            label, unit, clean_text(raw)))
    if abs(value - expected) > max(1e-9, 1e-9 * max(1.0, abs(expected))):
        raise RuntimeError("%s readback mismatch: got %r expected %r (raw=%r)" % (
            label, value, expected, clean_text(raw)))
    return clean_text(raw)


_QUANTITY_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")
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
        return clean_text(field.Output.ToString())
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
    times_raw = [clean_text(item) for item in list(inputs[0].DiscreteValues)]
    values_raw = [clean_text(item) for item in list(field.Output.DiscreteValues)]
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
        "value_unit": clean_text(field.Output.Unit),
    }


def classify_thermal_analysis(analysis):
    physics = clean_text(getattr(analysis, "PhysicsType", "")).lower()
    analysis_type = clean_text(getattr(analysis, "AnalysisType", "")).lower()
    localized = clean_text(getattr(analysis, "LocalizedAnalysisType", "")).lower()
    kind = kind_of(analysis).lower()
    name = clean_text(getattr(analysis, "Name", "")).lower()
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


def select_analysis(model):
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    info = []
    thermal = []
    for a in analyses:
        row = {
            "name": clean_text(getattr(a, "Name", "")),
            "kind": kind_of(a),
            "analysis_type": clean_text(getattr(a, "AnalysisType", "")),
            "localized_analysis_type": clean_text(getattr(a, "LocalizedAnalysisType", "")),
            "physics_type": clean_text(getattr(a, "PhysicsType", "")),
            "object_state": state_of(a),
            "classification": classify_thermal_analysis(a),
        }
        info.append(row)
        physics = row["physics_type"].lower()
        localized = row["localized_analysis_type"].lower()
        if physics == "thermal" or (not physics and "thermal" in localized):
            thermal.append(a)
    RES["analyses_inventory"] = info
    if len(thermal) != 1:
        raise RuntimeError("expected exactly one thermal analysis, got %d" % len(thermal))
    analysis = thermal[0]
    classification = classify_thermal_analysis(analysis)
    RES["analysis_classification"] = classification
    if classification != "transient":
        raise RuntimeError(
            "selected thermal analysis is not transient: classification=%r inventory=%r"
            % (classification, info))
    return analysis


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
        raw = clean_text(getattr(settings, attr))
        value, unit = parse_quantity(raw)
        if unit not in ("s", "sec", "secs", "second", "seconds"):
            raise RuntimeError("%s unit is %r, expected seconds (raw=%r)" % (attr, unit, raw))
        if abs(value - expected) > max(1e-12, 1e-9 * abs(expected)):
            raise RuntimeError("%s verification failed: requested %r s got %r" % (
                attr, expected, value))
        record[attr] = raw
        record[attr + "_unit"] = clean_text(getattr(settings, attr).Unit)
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
            raw = clean_text(getattr(settings, attr))
            value, unit = parse_quantity(raw)
            if unit not in ("s", "sec", "secs", "second", "seconds"):
                record[attr + "_unit_error"] = "unexpected unit %r (raw=%r)" % (unit, raw)
            else:
                record[attr + "_unit"] = clean_text(getattr(settings, attr).Unit)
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
            record[attr] = clean_text(getattr(settings, attr))
        except Exception as exc:
            record[attr] = "ERR " + repr(exc)
    RES["time_settings"] = record
    return record


def configure_initial_temperature(analysis, selection_enum):
    expected_c = float(INITIAL_TEMPERATURE_C)
    attempts = []
    record = {
        "requested_C": expected_c,
        "attempts": attempts,
        "verified": False,
    }

    def attempt_object(obj, label):
        for attr in ("Magnitude", "InitialTemperatureValue", "Temperature", "Value"):
            item = {"method": label, "attribute": attr}
            try:
                if not hasattr(obj, attr):
                    item["error"] = "attribute missing"
                    attempts.append(item)
                    continue
                current = getattr(obj, attr)
                if current is None:
                    item["error"] = "attribute is None"
                    attempts.append(item)
                    continue
                output = getattr(current, "Output", None)
                if output is not None:
                    set_field_output(current, Quantity("%.12g [C]" % expected_c))
                    raw = field_readback(current)
                    unit = clean_text(output.Unit)
                    item["via"] = "Field.Output.DiscreteValues"
                else:
                    setattr(obj, attr, Quantity("%.12g [C]" % expected_c))
                    raw = clean_text(getattr(obj, attr))
                    try:
                        unit = clean_text(getattr(obj, attr).Unit)
                    except Exception:
                        unit = ""
                    item["via"] = "Quantity assignment"
                item["readback"] = raw
                item["unit"] = unit
                verify_temperature_value(raw, expected_c, label + "." + attr)
                item["verified"] = True
                attempts.append(item)
                record["verified"] = True
                record["verified_method"] = label
                record["verified_attribute"] = attr
                record["readback"] = raw
                record["unit"] = unit
                return True
            except Exception as exc:
                item["error"] = repr(exc)
                attempts.append(item)
        return False

    # Candidate 1: dedicated InitialTemperature object created by the API.
    try:
        if hasattr(analysis, "AddInitialTemperature"):
            obj = analysis.AddInitialTemperature()
            if obj is not None and attempt_object(obj, "analysis.AddInitialTemperature()"):
                RES["initial_temperature"] = record
                return record
        else:
            attempts.append({"method": "analysis.AddInitialTemperature()", "error": "method missing"})
    except Exception as exc:
        attempts.append({"method": "analysis.AddInitialTemperature()", "error": repr(exc)})

    # Candidate 2: an existing InitialCondition / InitialTemperature child.
    # v252 Transient Thermal exposes kind "InitialCondition" (initial temperature)
    # with InitialTemperature (Uniform enum) + InitialTemperatureValue (Quantity).
    blocked_condition = {"reason": None}

    def attempt_condition(candidate, label):
        ckind = kind_of(candidate).lower()
        if ckind == "initialcondition":
            try:
                itype = clean_text(getattr(candidate, "InitialTemperature"))
            except Exception as exc:
                blocked_condition["reason"] = (
                    "%s.InitialTemperature read failed: %r" % (label, exc)
                )
                attempts.append({"method": label + ".InitialTemperature", "error": repr(exc)})
                return False
            record["initial_condition_type"] = itype
            if not itype or itype.lower() != "uniform":
                blocked_condition["reason"] = (
                    "%s.InitialTemperature=%r; only Uniform is supported"
                    % (label, itype)
                )
                attempts.append(
                    {"method": label + ".InitialTemperature", "error": blocked_condition["reason"]}
                )
                return False
        if not attempt_object(candidate, label):
            return False
        if ckind == "initialcondition":
            try:
                final_mode = clean_text(getattr(candidate, "InitialTemperature"))
            except Exception:
                final_mode = ""
            record["initial_condition_type_after_write"] = final_mode
            if not final_mode or final_mode.lower() != "uniform":
                blocked_condition["reason"] = (
                    "%s.InitialTemperature after write=%r; expected Uniform"
                    % (label, final_mode)
                )
                return False
        return True

    def scan_conditions(obj, depth, prefix):
        if depth > 2:
            return None
        try:
            children = list(obj.Children)
        except Exception:
            children = []
        for child in children:
            ckind = kind_of(child).lower()
            if ckind in ("initialtemperature", "initialcondition"):
                label = prefix + kind_of(child)
                if attempt_condition(child, label):
                    return True
                if blocked_condition["reason"]:
                    return False
            elif ckind == "initialconditions":
                nested = scan_conditions(
                    child, depth + 1, prefix + kind_of(child) + "."
                )
                if nested is True:
                    return True
                if blocked_condition["reason"]:
                    return False
        return None

    try:
        scan_result = scan_conditions(analysis, 0, "analysis.Children.")
    except Exception as exc:
        scan_result = None
        attempts.append({"method": "analysis.Children scan", "error": repr(exc)})
    if scan_result is True:
        RES["initial_temperature"] = record
        return record
    if blocked_condition["reason"]:
        RES["initial_temperature"] = record
        raise RuntimeError(blocked_condition["reason"])

    # Candidate 3: analysis settings / analysis scalar attributes.
    for label, obj in (("analysis.AnalysisSettings", analysis.AnalysisSettings), ("analysis", analysis)):
        try:
            if attempt_object(obj, label):
                RES["initial_temperature"] = record
                return record
        except Exception as exc:
            attempts.append({"method": label, "error": repr(exc)})

    RES["initial_temperature"] = record
    raise RuntimeError(
        "unable to set/verify initial temperature on Transient Thermal analysis; attempts=%r"
        % (attempts,))


def read_material_values(material):
    out = {}
    d = material.GetAsDictionary()
    for key in d.keys():
        skey = clean_text(key)
        entry = d[key]
        if skey == "Density":
            try:
                out["density_unit"] = clean_text(entry["Density"][0])
                out["density_values"] = [float(v) for v in entry["Density"][1]]
                out["density_kg_m3"] = out["density_values"][0]
            except Exception as exc:
                out["density_parse_error"] = repr(exc)
        elif skey == "Isotropic Thermal Conductivity":
            try:
                out["thermal_conductivity_unit"] = clean_text(entry["Thermal Conductivity"][0])
                out["thermal_conductivity_values"] = [float(v) for v in entry["Thermal Conductivity"][1]]
                out["thermal_conductivity_W_mK"] = out["thermal_conductivity_values"][0]
                out["thermal_conductivity_table_temperature_raw"] = [float(v) for v in entry["Temperature"][1]]
            except Exception as exc:
                out["thermal_conductivity_parse_error"] = repr(exc)
        elif skey == "Specific Heat Constant Pressure":
            try:
                out["specific_heat_unit"] = clean_text(entry["Specific Heat"][0])
                out["specific_heat_values"] = [float(v) for v in entry["Specific Heat"][1]]
                out["specific_heat_J_kgK"] = out["specific_heat_values"][0]
            except Exception as exc:
                out["specific_heat_parse_error"] = repr(exc)
        elif skey == "Isotropic Elasticity":
            try:
                out["youngs_modulus_unit"] = clean_text(entry["Young's Modulus"][0])
                out["youngs_modulus_Pa"] = float(entry["Young's Modulus"][1][0])
                out["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                out["elasticity_parse_error"] = repr(exc)
        elif ("Secant Coefficient of Thermal Expansion" in skey) or ("Thermal Expansion" in skey):
            try:
                sub = entry["Coefficient of Thermal Expansion"]
                out["cte_key"] = skey
                out["cte_unit"] = clean_text(sub[0])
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
    text = clean_text(unit_text).lower().replace(" ", "")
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
    names_clean = [clean_text(v) for v in names]
    var_names = []
    for k in range(int(variables.Count)):
        v = variables.Item[k]
        vname = clean_text(v.Name)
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
    material_names = sorted(set([clean_text(b.Material) for b in bodies]))
    record["body_materials"] = material_names
    if len(material_names) != 1:
        raise RuntimeError("material override requires one pre-existing material, got %r" % material_names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if clean_text(m.Name) == material_names[0]]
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
    state = {"eda_type": eda.GetType().FullName, "operations": []}
    prop_names = []
    for i in range(int(mp.Count)):
        prop_names.append(clean_text(mp.Item[i].Name))
    state["material_property_names"] = prop_names

    targets = (
        ("Density", ("Density",), "density_kg_m3", float(MATERIAL_DENSITY)),
        ("Thermal Conductivity", ("Thermal Conductivity",), "thermal_conductivity_W_mK", float(MATERIAL_K)),
        ("Specific Heat", ("Specific Heat",), "specific_heat_J_kgK", float(MATERIAL_CP)),
    )
    for prop_name, var_names, label, value in targets:
        prop = None
        for i in range(int(mp.Count)):
            if clean_text(mp.Item[i].Name) == prop_name:
                prop = mp.Item[i]
                break
        if prop is None:
            raise RuntimeError("Engineering Data property %r not found; names=%r" % (prop_name, prop_names))
        variable, var_index, seen = _find_variable(prop, var_names, prop_name)
        _set_variable(variable, value, label)
        state["operations"].append({
            "property": prop_name,
            "variable_name": clean_text(variable.Name),
            "variable_index": var_index,
            "variable_names": seen,
            "requested": value,
            "immediate_readback": float(variable.GetAsDouble(0)),
        })
    record["eda_state"] = state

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
        raise RuntimeError("transient thermal material readback verification failed: %r (after=%r)" % (
            failed, after))
    record["density_kg_m3"] = after.get("density_kg_m3")
    record["thermal_conductivity_W_mK"] = after.get("thermal_conductivity_W_mK")
    record["specific_heat_J_kgK"] = after.get("specific_heat_J_kgK")
    record["density_unit"] = after.get("density_unit")
    record["thermal_conductivity_unit"] = after.get("thermal_conductivity_unit")
    record["specific_heat_unit"] = after.get("specific_heat_unit")
    record["cte_per_K"] = after.get("cte_per_K")
    return record


def default_material_record(model, bodies):
    record = {
        "mode": "model_default_unmodified",
        "thermal_overridden": False,
        "active_material_names": sorted(set([clean_text(b.Material) for b in bodies])),
        "material_count": 0,
    }
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    record["material_count"] = len(materials)
    if len(materials) == 1:
        record["workbench_material"] = clean_text(materials[0].Name)
        values = read_material_values(materials[0])
        record["readback"] = values
        record["density_kg_m3"] = values.get("density_kg_m3")
        record["thermal_conductivity_W_mK"] = values.get("thermal_conductivity_W_mK")
        record["specific_heat_J_kgK"] = values.get("specific_heat_J_kgK")
    return record


def configure_thermal(analysis, bodies, selection_enum):
    record = {}
    temp = analysis.AddTemperature()
    temp.Location = make_selection(TEMPERATURE_FACE_IDS, selection_enum)
    if SINK_TEMPERATURE_HISTORY_TIMES_S:
        field = temp.Magnitude
        unit = clean_text(field.Output.Unit)
        expected_values = [input_temperature_expected(unit, v) for v in SINK_TEMPERATURE_HISTORY_VALUES_C]
        times = [Quantity(float(t), "s") for t in SINK_TEMPERATURE_HISTORY_TIMES_S]
        values = [Quantity(v, unit) for v in expected_values]
        set_field_history(field, times, values)
        history = verify_field_history(
            "temperature", field, SINK_TEMPERATURE_HISTORY_TIMES_S, expected_values
        )
        record["temperature_history"] = history
    else:
        set_field_output(temp.Magnitude, Quantity("%.12g [C]" % float(TEMPERATURE_C)))
        record["temperature"] = field_readback(temp.Magnitude)
        record["temperature_unit"] = clean_text(temp.Magnitude.Output.Unit)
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
        if SOURCE_HISTORY_TIMES_S:
            field = heat_flow.Magnitude
            unit = clean_text(field.Output.Unit)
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
            record["heat_flow_unit"] = clean_text(heat_flow.Magnitude.Output.Unit)
            if record["heat_flow_unit"] != "W":
                raise RuntimeError("unexpected active power unit: %r" % record["heat_flow_unit"])
            check_number(record["heat_flow"], float(HEAT_FLOW_W), "heat_flow")
        record["heat_flow_location_ids"] = selection_ids(heat_flow.Location)

    if BODY_POWER_ENABLED:
        body = bodies[int(ACTIVE_BODY_INDICES[0])]
        body_geo_id = int(body.GetGeoBody().Id)
        heat_generation = analysis.AddInternalHeatGeneration()
        heat_generation.Location = make_selection([body_geo_id], selection_enum)
        hg_unit = clean_text(heat_generation.Magnitude.Output.Unit)
        hg_scale = heat_generation_unit_scale(hg_unit)
        if SOURCE_HISTORY_TIMES_S:
            expected_w_m3 = [float(v) / float(BODY_VOLUME_M3) for v in SOURCE_HISTORY_VALUES_W]
            expected_values = [value * hg_scale for value in expected_w_m3]
            times = [Quantity(float(t), "s") for t in SOURCE_HISTORY_TIMES_S]
            values = [Quantity(v, hg_unit) for v in expected_values]
            set_field_history(heat_generation.Magnitude, times, values)
            record["internal_heat_generation_history"] = verify_field_history(
                "internal_heat_generation", heat_generation.Magnitude,
                SOURCE_HISTORY_TIMES_S, expected_values
            )
            record["internal_heat_generation_history_times_s"] = list(SOURCE_HISTORY_TIMES_S)
            record["internal_heat_generation_history_values_W_m3"] = expected_w_m3
        else:
            hg_expected = float(HEAT_GENERATION_W_M3) * hg_scale
            set_field_output(heat_generation.Magnitude, Quantity(hg_expected, hg_unit))
            record["internal_heat_generation"] = field_readback(heat_generation.Magnitude)
            record["internal_heat_generation_unit"] = clean_text(heat_generation.Magnitude.Output.Unit)
            if record["internal_heat_generation_unit"] != hg_unit:
                raise RuntimeError("unexpected heat generation unit: %r (expected %r)" % (
                    record["internal_heat_generation_unit"], hg_unit))
            check_number(record["internal_heat_generation"], hg_expected, "internal_heat_generation")
        record["internal_heat_generation_location_ids"] = selection_ids(heat_generation.Location)
        record["body_geo_id"] = body_geo_id
        record["body_volume_live"] = clean_text(getattr(body, "Volume", ""))

    if CONVECTION_ENABLED:
        convection = analysis.AddConvection()
        convection.Location = make_selection(CONVECTION_FACE_IDS, selection_enum)
        film_unit = clean_text(convection.FilmCoefficient.Output.Unit)
        film_scale = film_unit_scale(film_unit)
        if CONVECTION_COEFFICIENT_HISTORY_TIMES_S:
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
        ambient_unit = clean_text(convection.AmbientTemperature.Output.Unit)
        if CONVECTION_AMBIENT_HISTORY_TIMES_S:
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
            record["ambient_temperature_unit"] = clean_text(convection.AmbientTemperature.Output.Unit)
            expected = input_temperature_expected(record["ambient_temperature_unit"], AMBIENT_C)
            check_number(record["ambient_temperature"], expected, "ambient_temperature")
        record["convection_location_ids"] = selection_ids(convection.Location)

    if INSULATED_FACE_IDS:
        insulated = analysis.AddPerfectlyInsulated()
        insulated.Location = make_selection(INSULATED_FACE_IDS, selection_enum)
        record["insulated_location_ids"] = selection_ids(insulated.Location)
    RES["thermal_setup"] = record
    return record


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
        "mesh_element_size_readback": clean_text(raw),
        "mesh_use_adaptive_sizing_readback": clean_text(adaptive),
    }


def main():
    model = ExtAPI.DataModel.Project.Model
    RES["schema_version"] = "1.0"
    RES["solver"] = "ANSYS Mechanical via Workbench"
    RES["generator"] = "transient_thermal"
    RES["result_prefix"] = RESULT_PREFIX
    RES["end_time_s"] = float(END_TIME_S)
    RES["time_step_s"] = float(TIME_STEP_S)
    RES["initial_temperature_C"] = float(INITIAL_TEMPERATURE_C)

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
    RES["active_body_indices"] = [int(x) for x in ACTIVE_BODY_INDICES]
    RES["suppressed_body_indices"] = suppressed

    if MATERIAL_ENABLED:
        RES["material"] = apply_material_override(model, bodies)
    else:
        RES["material"] = default_material_record(model, bodies)
    RES["material_mode"] = RES["material"]["mode"]

    analysis = select_analysis(model)
    RES["analysis_name"] = clean_text(getattr(analysis, "Name", ""))
    RES["analysis_type"] = clean_text(getattr(analysis, "AnalysisType", ""))
    RES["analysis_kind"] = kind_of(analysis)
    RES["physics_type"] = clean_text(getattr(analysis, "PhysicsType", ""))
    RES["localized_analysis_type"] = clean_text(getattr(analysis, "LocalizedAnalysisType", ""))

    selection_enum = SelectionTypeEnum.GeometryEntities
    configure_time_settings(analysis)
    configure_initial_temperature(analysis, selection_enum)
    configure_thermal(analysis, bodies, selection_enum)
    RES["mesh"] = apply_mesh(model.Mesh)

    solution = analysis.Solution
    temperature_result = solution.AddTemperature()
    try:
        temperature_result.Name = RESULT_PREFIX + "_Temperature"
    except Exception:
        pass
    try:
        temperature_result.CalculateTimeHistory = True
        RES["temperature_calculate_time_history"] = clean_text(temperature_result.CalculateTimeHistory)
    except Exception as exc:
        RES["temperature_calculate_time_history_error"] = repr(exc)

    model.Solve(True)
    require_solved(analysis, "Transient thermal analysis")
    require_solved(analysis.Solution, "Transient thermal solution")
    require_solved(temperature_result, "TemperatureResult")
    max_temperature = require_metric(temperature_result, "Maximum", "TemperatureResult")
    min_temperature = require_metric(temperature_result, "Minimum", "TemperatureResult")
    avg_temperature = require_metric(temperature_result, "Average", "TemperatureResult")
    max_temp_over_time = optional_metric(temperature_result, "MaximumOfMaximumOverTime")
    min_temp_over_time = optional_metric(temperature_result, "MinimumOfMinimumOverTime")

    first_body = bodies[int(ACTIVE_BODY_INDICES[0])]
    tmp = RES["thermal_setup"]
    if TEMPERATURE_ENABLED and tmp.get("temperature_location_ids") != [int(x) for x in TEMPERATURE_FACE_IDS]:
        raise RuntimeError("Temperature location mismatch: %r" % tmp.get("temperature_location_ids"))
    if HEAT_FLOW_ENABLED and tmp.get("heat_flow_location_ids") != [int(x) for x in HEAT_FLOW_FACE_IDS]:
        raise RuntimeError("HeatFlow location mismatch: %r" % tmp.get("heat_flow_location_ids"))
    if CONVECTION_ENABLED and tmp.get("convection_location_ids") != [int(x) for x in CONVECTION_FACE_IDS]:
        raise RuntimeError("Convection location mismatch: %r" % tmp.get("convection_location_ids"))
    if MATERIAL_ENABLED and not RES["material"].get("readback_checks_passed"):
        raise RuntimeError("material readback checks did not pass")

    RES.update({
        "analysis_name": RES["analysis_name"],
        "analysis_type": RES["analysis_type"],
        "analysis_state": clean_text(getattr(analysis, "ObjectState", "Unknown")),
        "solution_state": clean_text(getattr(analysis.Solution, "ObjectState", "Unknown")),
        "body_volume_live": clean_text(getattr(first_body, "Volume", "")),
        "temperature_face_ids": [int(x) for x in TEMPERATURE_FACE_IDS],
        "heat_flow_face_ids": [int(x) for x in HEAT_FLOW_FACE_IDS],
        "convection_face_ids": [int(x) for x in CONVECTION_FACE_IDS],
        "insulated_face_ids": [int(x) for x in INSULATED_FACE_IDS],
        "probe_face_ids": [int(x) for x in PROBE_FACE_IDS],
        "element_size_mm": float(ELEMENT_SIZE_MM),
        "mesh_element_size_mm": RES["mesh"]["mesh_element_size_mm"],
        "mesh_element_size_requested_mm": RES["mesh"]["mesh_element_size_requested_mm"],
        "mesh_element_size_readback": RES["mesh"]["mesh_element_size_readback"],
        "mesh_use_adaptive_sizing_readback": RES["mesh"]["mesh_use_adaptive_sizing_readback"],
        "heat_flow_W": float(HEAT_FLOW_W) if HEAT_FLOW_ENABLED else None,
        "body_heat_power_W": float(BODY_HEAT_POWER_W) if BODY_POWER_ENABLED else None,
        "body_volume_m3": float(BODY_VOLUME_M3) if BODY_POWER_ENABLED else None,
        "heat_generation_W_m3": float(HEAT_GENERATION_W_M3) if BODY_POWER_ENABLED else None,
        "ambient_C": float(AMBIENT_C) if CONVECTION_ENABLED else None,
        "film_coefficient_W_m2K": float(FILM_COEFFICIENT_W_M2K) if CONVECTION_ENABLED else None,
        "max_temperature": max_temperature,
        "min_temperature": min_temperature,
        "avg_temperature": avg_temperature,
        "max_temperature_over_time": max_temp_over_time,
        "min_temperature_over_time": min_temp_over_time,
        "temperature_is_solved": clean_text(getattr(temperature_result, "IsSolved", "")),
        "setup_complete": "1",
        "readback_status": "OK",
    })
    write_json("results.json", RES)


try:
    main()
    status = "OK"
except Exception as exc:
    try:
        RES["readback_status"] = "FAIL"
        RES["error"] = repr(exc)
        write_json("results_partial.json", RES)
    except Exception:
        pass
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Mechanical transient thermal readback (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "results_after_update.json")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_DENSITY = @MATERIAL_DENSITY@
MATERIAL_K = @MATERIAL_K@
MATERIAL_CP = @MATERIAL_CP@
EXPECTED_ELEMENT_SIZE_MM = @EXPECTED_ELEMENT_SIZE_MM@
EXPECTED_END_TIME_S = @END_TIME_S@
EXPECTED_TIME_STEP_S = @TIME_STEP_S@
EXPECTED_INITIAL_TEMPERATURE_C = @INITIAL_TEMPERATURE_C@
OUT = {
    "schema_version": "1.0",
    "solver": "ANSYS Mechanical via Workbench",
    "generator": "transient_thermal",
    "results": [],
    "materials": [],
}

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





def clean(text):
    try:
        return unicode(text).replace(u"\x00", u"").strip()
    except Exception:
        return str(text)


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


def result_record(kind, child):
    record = {
        "kind": kind,
        "name": clean(getattr(child, "Name", "")),
        "state": clean(getattr(child, "ObjectState", "Unknown")),
        "maximum": clean(getattr(child, "Maximum", "")),
        "minimum": clean(getattr(child, "Minimum", "")),
    }
    for attr, key in (
        ("Average", "average"),
        ("MaximumOfMaximumOverTime", "maximum_over_time"),
        ("MinimumOfMinimumOverTime", "minimum_over_time"),
        ("IsSolved", "is_solved"),
    ):
        try:
            record[key] = clean(getattr(child, attr))
        except Exception as exc:
            record[key] = "ERR " + repr(exc)
    try:
        record["maximum_occurs_on"] = clean(child.MaximumOccursOn)
        record["minimum_occurs_on"] = clean(child.MinimumOccursOn)
    except Exception:
        pass
    return record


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
        if skey == "Density":
            try:
                record["density_unit"] = clean(entry["Density"][0])
                record["density_values"] = [float(v) for v in entry["Density"][1]]
                record["density_kg_m3"] = record["density_values"][0]
            except Exception as exc:
                record["density_error"] = repr(exc)
        elif skey == "Isotropic Thermal Conductivity":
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
        elif skey == "Isotropic Elasticity":
            try:
                record["youngs_modulus_Pa"] = float(entry["Young's Modulus"][1][0])
                record["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                record["elasticity_error"] = repr(exc)
        elif ("Secant Coefficient of Thermal Expansion" in skey) or ("Thermal Expansion" in skey):
            try:
                record["cte_key"] = skey
                record["cte_per_K"] = float(entry["Coefficient of Thermal Expansion"][1][0])
            except Exception as exc:
                record["cte_error"] = repr(exc)
    return record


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


def parse_temperature_quantity(raw):
    value, unit = parse_time_quantity(raw)
    if unit.startswith("k"):
        return value - 273.15
    if unit.startswith("c") or unit.startswith("degc") or not unit:
        return value
    raise Exception("unsupported temperature unit %r in %r" % (unit, raw))


def collect_initial_conditions(obj, depth, rows):
    if depth > 3:
        return
    try:
        children = list(obj.Children)
    except Exception:
        children = []
    for child in children:
        ck = kind_of(child).lower()
        if "initialconditions" in ck and ck != "initialcondition":
            collect_initial_conditions(child, depth + 1, rows)
        elif "initialcondition" in ck or "initialtemperature" in ck:
            rows.append(child)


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


try:
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = len(analyses)
    inventory = []
    for analysis in analyses:
        inventory.append({
            "name": clean(getattr(analysis, "Name", "")),
            "kind": kind_of(analysis),
            "analysis_type": clean(getattr(analysis, "AnalysisType", "")),
            "localized_analysis_type": clean(getattr(analysis, "LocalizedAnalysisType", "")),
            "physics_type": clean(getattr(analysis, "PhysicsType", "")),
            "classification": classify_thermal_analysis(analysis),
            "state": state_of(analysis),
        })
    OUT["analyses_inventory"] = inventory
    if len(analyses) != 1:
        raise RuntimeError("expected exactly one analysis after update, got %d" % len(analyses))
    analysis = analyses[0]
    analysis_class = classify_thermal_analysis(analysis)
    OUT["analysis_classification"] = analysis_class
    if analysis_class != "transient":
        raise RuntimeError("analysis classification is %r, expected transient" % analysis_class)
    analysis_state = state_of(analysis)
    solution_state = state_of(analysis.Solution)
    OUT["analysis_name"] = clean(getattr(analysis, "Name", ""))
    OUT["analysis_type"] = clean(getattr(analysis, "AnalysisType", ""))
    OUT["analysis_kind"] = kind_of(analysis)
    OUT["physics_type"] = clean(getattr(analysis, "PhysicsType", ""))
    OUT["localized_analysis_type"] = clean(getattr(analysis, "LocalizedAnalysisType", ""))
    OUT["analysis_state"] = analysis_state
    OUT["solution_state"] = solution_state
    if analysis_state != "Solved":
        raise RuntimeError("analysis ObjectState after update is %r, expected Solved" % analysis_state)
    if solution_state != "Solved":
        raise RuntimeError("solution ObjectState after update is %r, expected Solved" % solution_state)
    try:
        OUT["temperature_unit"] = clean(ExtAPI.DataModel.CurrentUnitFromQuantityName("Temperature"))
    except Exception as exc:
        OUT["temperature_unit"] = "ERR " + repr(exc)
    checks = {}
    try:
        settings = analysis.AnalysisSettings
        settings_out = {}
        for prop in (
            "StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep",
            "MinimumTimeStep", "AutomaticTimeStepping", "SolutionMethod", "StoreResultsAt",
        ):
            try:
                settings_out[prop] = clean(getattr(settings, prop))
            except Exception as exc:
                settings_out[prop] = "ERR " + repr(exc)
        OUT["settings"] = settings_out
    except Exception as exc:
        OUT["settings_error"] = repr(exc)
        settings_out = {}

    if EXPECTED_END_TIME_S is not None:
        try:
            value, unit = parse_time_quantity(settings_out.get("StepEndTime"))
            checks["time_step_end_matches_request"] = (
                unit in ("s", "sec", "secs", "second", "seconds")
                and abs(value - float(EXPECTED_END_TIME_S))
                <= max(1e-12, 1e-9 * abs(float(EXPECTED_END_TIME_S)))
            )
        except Exception:
            checks["time_step_end_matches_request"] = False
    if EXPECTED_TIME_STEP_S is not None:
        try:
            value, unit = parse_time_quantity(settings_out.get("TimeStep"))
            checks["time_step_matches_request"] = (
                unit in ("s", "sec", "secs", "second", "seconds")
                and abs(value - float(EXPECTED_TIME_STEP_S))
                <= max(1e-12, 1e-9 * abs(float(EXPECTED_TIME_STEP_S)))
            )
        except Exception:
            checks["time_step_matches_request"] = False

    initial_rows = []
    collect_initial_conditions(analysis, 0, initial_rows)
    OUT["initial_conditions"] = []
    initial_mode = None
    initial_raw = None
    for condition in initial_rows:
        rec = {"kind": kind_of(condition), "name": clean(getattr(condition, "Name", ""))}
        try:
            rec["mode"] = clean(getattr(condition, "InitialTemperature"))
        except Exception as exc:
            rec["mode_error"] = repr(exc)
        try:
            rec["value"] = clean(getattr(condition, "InitialTemperatureValue"))
        except Exception as exc:
            rec["value_error"] = repr(exc)
        OUT["initial_conditions"].append(rec)
        if initial_raw is None and rec.get("value"):
            initial_raw = rec.get("value")
            initial_mode = rec.get("mode")
    OUT["initial_temperature_mode"] = initial_mode
    OUT["initial_temperature_readback"] = initial_raw
    if EXPECTED_INITIAL_TEMPERATURE_C is not None:
        checks["initial_temperature_uniform"] = (
            bool(initial_mode) and str(initial_mode).lower() == "uniform"
        )
        try:
            actual_c = parse_temperature_quantity(initial_raw)
            expected_c = float(EXPECTED_INITIAL_TEMPERATURE_C)
            checks["initial_temperature_matches_request"] = (
                abs(actual_c - expected_c)
                <= max(1e-9, 1e-9 * max(1.0, abs(expected_c)))
            )
        except Exception:
            checks["initial_temperature_matches_request"] = False

    history_fields = scan_history_fields(analysis)
    OUT["history_fields"] = history_fields
    setup_thermal = {}
    try:
        setup_thermal = SETUP_RESULTS.get("thermal_setup") or {}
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

    for child in list(analysis.Solution.Children):
        kind = child.GetType().Name
        if kind in ("TemperatureResult", "ThermalError", "TotalHeatFlux"):
            OUT["results"].append(result_record(kind, child))
    OUT["result_count"] = len(OUT["results"])
    if not OUT["results"]:
        raise RuntimeError("no thermal result objects after update")
    temperature_results = [row for row in OUT["results"] if row["kind"] == "TemperatureResult"]
    if not temperature_results:
        raise RuntimeError("TemperatureResult missing after update")
    for row in OUT["results"]:
        if row.get("state") != "Solved":
            raise RuntimeError("result %s state after update is %r, expected Solved" % (
                row["name"], row.get("state")))
    for row in temperature_results:
        for key in ("maximum", "minimum", "average"):
            value = clean(row.get(key, ""))
            if not value or value.startswith("ERR"):
                raise RuntimeError("TemperatureResult %s is empty or unreadable after update" % key)
    first = temperature_results[0]
    OUT["max_temperature"] = first.get("maximum")
    OUT["min_temperature"] = first.get("minimum")
    OUT["avg_temperature"] = first.get("average")
    OUT["max_temperature_over_time"] = first.get("maximum_over_time")
    OUT["min_temperature_over_time"] = first.get("minimum_over_time")
    OUT["result_TemperatureResult_maximum"] = OUT["max_temperature"]
    OUT["result_TemperatureResult_minimum"] = OUT["min_temperature"]
    OUT["result_TemperatureResult_average"] = OUT["avg_temperature"]

    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if ACTIVE_BODY_INDICES is None:
        active_indices = [i for i in range(len(bodies))]
    else:
        active_indices = [int(i) for i in ACTIVE_BODY_INDICES]
    active_materials = sorted(set([
        clean(bodies[i].Material) for i in active_indices if 0 <= i < len(bodies)
    ]))
    OUT["active_material_names"] = active_materials
    for mat in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
        OUT["materials"].append(material_record(mat))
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

    checks["analysis_is_transient"] = analysis_class == "transient"
    checks["analysis_solved"] = analysis_state == "Solved"
    checks["solution_solved"] = solution_state == "Solved"
    checks["temperature_result_present"] = len(temperature_results) > 0
    checks["temperature_result_solved"] = bool(temperature_results) and temperature_results[0].get("state") == "Solved"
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
    if MATERIAL_ENABLED:
        checks["material_mode_modified"] = (
            selected_material.get("density_kg_m3") is not None
            and selected_material.get("thermal_conductivity_W_mK") is not None
            and selected_material.get("specific_heat_J_kgK") is not None
        )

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
        checks["mesh_adaptive_disabled"] = clean(mesh.UseAdaptiveSizing) == "False"
        if EXPECTED_ELEMENT_SIZE_MM is None:
            checks["mesh_element_size_matches_request"] = actual_size > 0.0
        else:
            checks["mesh_element_size_matches_request"] = abs(
                actual_size - float(EXPECTED_ELEMENT_SIZE_MM)
            ) <= max(1e-9, 1e-6 * abs(float(EXPECTED_ELEMENT_SIZE_MM)))
    except Exception as exc:
        OUT["mesh"] = {"error": repr(exc)}
        checks["mesh_adaptive_disabled"] = False
        checks["mesh_element_size_matches_request"] = False

    OUT["checks"] = checks
    failed = sorted([k for k in checks.keys() if not checks[k]])
    OUT["failed_checks"] = failed
    if failed:
        raise RuntimeError("transient thermal readback checks failed: " + ", ".join(failed))
except Exception as exc:
    OUT["error"] = repr(exc)

if OUT.get("error"):
    OUT["readback_status"] = "FAIL"
else:
    OUT["readback_status"] = "OK"

fh = open(OUT_PATH, "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True, indent=2).encode("utf-8"))
finally:
    fh.close()
'''


_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


def _history_lists(
    history: tuple[TransientThermalHistoryPoint, ...],
) -> tuple[list[float], list[float]]:
    return (
        [float(point.time_s) for point in history],
        [float(point.value) for point in history],
    )


def render_transient_thermal_setup(
    setup: TransientThermalSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render the ASCII IronPython 2.7 standalone transient-thermal setup."""
    setup.validate()
    sink_t, sink_v = _history_lists(setup.sink_temperature_history)
    source_t, source_v = _history_lists(setup.source_history)
    amb_t, amb_v = _history_lists(setup.convection_ambient_history)
    h_t, h_v = _history_lists(setup.convection_coefficient_history)
    material = setup.material
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps([int(x) for x in setup.active_body_indices]),
        "@SUPPRESS_INACTIVE@": "True" if setup.suppress_inactive_bodies else "False",
        "@TEMPERATURE_ENABLED@": "True" if setup.temperature_C is not None else "False",
        "@TEMPERATURE_FACE_IDS@": json.dumps([int(x) for x in setup.temperature_face_ids]),
        "@TEMPERATURE_C@": repr(float(setup.temperature_C)) if setup.temperature_C is not None else "0.0",
        "@SINK_TEMPERATURE_HISTORY_TIMES_S@": json.dumps(sink_t),
        "@SINK_TEMPERATURE_HISTORY_VALUES_C@": json.dumps(sink_v),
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
        "@CONVECTION_AMBIENT_HISTORY_TIMES_S@": json.dumps(amb_t),
        "@CONVECTION_AMBIENT_HISTORY_VALUES_C@": json.dumps(amb_v),
        "@CONVECTION_COEFFICIENT_HISTORY_TIMES_S@": json.dumps(h_t),
        "@CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K@": json.dumps(h_v),
        "@INSULATED_FACE_IDS@": json.dumps([int(x) for x in setup.insulated_face_ids]),
        "@PROBE_FACE_IDS@": json.dumps([int(x) for x in setup.probe_face_ids]),
        "@ELEMENT_SIZE_MM@": repr(float(setup.element_size_mm)),
        "@RESULT_PREFIX@": json.dumps(setup.result_prefix),
        "@END_TIME_S@": repr(float(setup.end_time_s)),
        "@TIME_STEP_S@": repr(float(setup.time_step_s)),
        "@INITIAL_TEMPERATURE_C@": repr(float(setup.initial_temperature_C)),
        "@MATERIAL_ENABLED@": "True" if material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(material.label if material is not None else ""),
        "@MATERIAL_DENSITY@": repr(float(material.density_kg_m3)) if material is not None else "0.0",
        "@MATERIAL_K@": repr(float(material.thermal_conductivity_W_mK)) if material is not None else "0.0",
        "@MATERIAL_CP@": repr(float(material.specific_heat_J_kgK)) if material is not None else "0.0",
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    script = _SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    left = [token for token in _TOKEN_PATTERN.findall(script) if token != "@ROUND_DIR@"]
    if left:
        raise RuntimeError(f"渲染后仍残留未替换占位符: {sorted(set(left))}")
    if not script.isascii():
        raise RuntimeError("生成的瞬态热 Mechanical 脚本不是 ASCII")
    return script


def render_transient_thermal_readback(
    setup: TransientThermalSetup | None = None,
) -> str:
    """Render the ASCII IronPython 2.7 post-update readback script.

    When ``setup`` is supplied the readback additionally compares the
    reopened material properties, mesh size and active bodies against it.
    """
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
        expected_initial_temperature = repr(float(setup.initial_temperature_C))
    else:
        active = "None"
        material_enabled = "False"
        density = "None"
        k = "None"
        cp = "None"
        expected_size = "None"
        expected_end_time = "None"
        expected_time_step = "None"
        expected_initial_temperature = "None"
    replacements = {
        "@ACTIVE_BODY_INDICES@": active,
        "@MATERIAL_ENABLED@": material_enabled,
        "@MATERIAL_DENSITY@": density,
        "@MATERIAL_K@": k,
        "@MATERIAL_CP@": cp,
        "@EXPECTED_ELEMENT_SIZE_MM@": expected_size,
        "@END_TIME_S@": expected_end_time,
        "@TIME_STEP_S@": expected_time_step,
        "@INITIAL_TEMPERATURE_C@": expected_initial_temperature,
    }
    script = _READBACK_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    left = [token for token in _TOKEN_PATTERN.findall(script) if token != "@ROUND_DIR@"]
    if left:
        raise RuntimeError(f"瞬态热回读脚本残留未替换占位符: {sorted(set(left))}")
    if not script.isascii():
        raise RuntimeError("生成的瞬态热回读脚本不是 ASCII")
    return script
