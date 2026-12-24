"""Shared-model multi-analysis group scripts (ANSYS v252, v1.3.1).

One Workbench project / one Mechanical ``Model`` hosts several independent
Analyses that share the same Geometry, Engineering Data material and Mesh
(``Model.Mesh``).  No result is transferred between analyses: the mechanical
model contains no ``Imported*`` load objects and the Modal analysis (when
present) keeps its ``InitialCondition`` prestress link unset (``None``).

Supported analysis kinds (v1.3.1 basic set, at least two distinct kinds):

* ``static_structural`` - fixed support + gravity/force/pressure, results:
  total deformation / equivalent stress / force reaction;
* ``steady_thermal`` - fixed temperature face + one heat source + optional
  convection + insulated remainder, results: temperature min/max/avg;
* ``transient_thermal`` - the same spatial heat boundaries plus time steps,
  required uniform initial temperature and optional tabular time histories;
* ``modal`` - fixed support + ``MaximumModesToFind`` (default 6, no prestress).

The base Workbench template is chosen by priority:
``static_structural`` -> ``"Static Structural"``;
else ``steady_thermal`` -> ``"Steady-State Thermal"``;
else ``transient_thermal`` -> ``"Transient Thermal"``;
else ``modal`` -> ``"Modal"``.

The Mechanical setup script identifies the analysis already present in the
template and adds every missing analysis with ``Model.Add*Analysis()``
(``AddStaticStructuralAnalysis`` / ``AddSteadyStateThermalAnalysis`` /
``AddTransientThermalAnalysis`` / ``AddModalAnalysis``).  It then builds the
boundaries on each analysis independently, overrides the single shared
Engineering Data material in place once, generates the shared mesh once,
solves with ``model.Solve(True)`` (plus a per-analysis ``Solution.Solve(True)``
fallback) and requires every analysis, solution and key result to be
``Solved``.

Everything rendered here is pure ASCII IronPython 2.7 code.  No real ANSYS
launch happens in this module.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Iterable

from .mechanical_static_loads import MechanicalStaticLoadsSetup
from .mechanical_thermal import MechanicalThermalSetup
from .mesh_script import MeshOptions, render_mesh_block
from .transient_thermal import TransientThermalSetup

SHARED_MODEL_ALLOWED_KINDS: tuple[str, ...] = (
    "static_structural",
    "steady_thermal",
    "transient_thermal",
    "modal",
)

MATERIAL_FIELD_ORDER: tuple[str, ...] = (
    "youngs_modulus_Pa",
    "poisson_ratio",
    "density_kg_m3",
    "thermal_conductivity_W_mK",
    "specific_heat_J_kgK",
)

_SHARED_MODEL_TEMPLATE_PRIORITY: tuple[tuple[str, str], ...] = (
    ("static_structural", "Static Structural"),
    ("steady_thermal", "Steady-State Thermal"),
    ("transient_thermal", "Transient Thermal"),
    ("modal", "Modal"),
)

DEFAULT_SHARED_MODEL_MODAL_MODES = 6


def shared_model_template_name(kinds: Iterable[str]) -> str:
    """Return the base Workbench template for the requested analysis kinds."""

    values = [str(kind) for kind in kinds]
    for kind, template in _SHARED_MODEL_TEMPLATE_PRIORITY:
        if kind in values:
            return template
    raise ValueError(
        "shared_model 模板选择需要至少一个受支持分析类型: " + ", ".join(values)
    )


def required_material_fields(kinds: Iterable[str]) -> tuple[str, ...]:
    """Union of material properties needed by the selected analysis kinds.

    * static_structural / modal: E, nu, rho
    * steady_thermal / transient_thermal: k, cp
    * transient_thermal: rho (transient energy storage)
    """

    values = set(str(kind) for kind in kinds)
    needed: set[str] = set()
    if "static_structural" in values or "modal" in values:
        needed.update(("youngs_modulus_Pa", "poisson_ratio", "density_kg_m3"))
    if "steady_thermal" in values or "transient_thermal" in values:
        needed.update(("thermal_conductivity_W_mK", "specific_heat_J_kgK"))
    if "transient_thermal" in values:
        needed.add("density_kg_m3")
    return tuple(field for field in MATERIAL_FIELD_ORDER if field in needed)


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


def _validate_prefix(name: str, value: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须是非空字符串")
    if not value.isascii() or not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"{name} 只能含 ASCII 字母数字下划线且非空，实际为 {value!r}")


@dataclass(frozen=True)
class SharedMaterialOverride:
    """Unified single-material card shared by every analysis in the group.

    Only the properties required by the selected kinds need to be present;
    extra provided properties are applied as well (never silently dropped,
    never inferred).  ``None`` for the whole ``SharedModelSetup.material``
    means the imported model default material is left unmodified.
    """

    label: str
    youngs_modulus_Pa: float | None = None
    poisson_ratio: float | None = None
    density_kg_m3: float | None = None
    thermal_conductivity_W_mK: float | None = None
    specific_heat_J_kgK: float | None = None

    def __post_init__(self) -> None:
        self.validate()

    def applied_fields(self) -> tuple[str, ...]:
        return tuple(
            field
            for field in MATERIAL_FIELD_ORDER
            if getattr(self, field) is not None
        )

    def as_dict(self) -> dict[str, float]:
        return {
            field: float(getattr(self, field))
            for field in self.applied_fields()
        }

    def validate(self, required_fields: Iterable[str] = ()) -> None:
        if (
            not isinstance(self.label, str)
            or not self.label
            or not self.label.isascii()
            or len(self.label) > 64
        ):
            raise ValueError(
                f"material.label 必须是 1-64 字符 ASCII 标签，实际为 {self.label!r}"
            )
        required = tuple(str(field) for field in required_fields)
        missing = [
            field
            for field in required
            if field not in MATERIAL_FIELD_ORDER or getattr(self, field) is None
        ]
        if missing:
            raise ValueError(
                "共享材料卡缺少所选分析类型所需物性: " + ", ".join(missing)
            )
        for field in self.applied_fields():
            value = getattr(self, field)
            if not _is_finite_number(value):
                raise ValueError(f"material.{field} 必须是有限数，实际为 {value!r}")
            if field == "poisson_ratio":
                if not (-1.0 < float(value) < 0.5):
                    raise ValueError(
                        f"material.poisson_ratio 必须在 (-1, 0.5)，实际为 {value!r}"
                    )
            elif float(value) <= 0.0:
                raise ValueError(f"material.{field} 必须大于 0，实际为 {value!r}")


@dataclass(frozen=True)
class SharedModalConfig:
    """Modal analysis configuration in a shared-model group (no prestress)."""

    maximum_modes: int = DEFAULT_SHARED_MODEL_MODAL_MODES
    result_prefix: str = "modal"

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if (
            isinstance(self.maximum_modes, bool)
            or not isinstance(self.maximum_modes, int)
            or self.maximum_modes <= 0
        ):
            raise ValueError(
                f"modal.maximum_modes 必须是正整数，实际为 {self.maximum_modes!r}"
            )
        _validate_prefix("modal.result_prefix", self.result_prefix)


@dataclass(frozen=True)
class SharedModelSetup:
    """Declarative setup for one shared-model multi-analysis group.

    ``static`` / ``steady_thermal`` / ``transient_thermal`` reuse the existing
    validated setup dataclasses; each analysis keeps its own boundary objects
    while Geometry, Engineering Data and Mesh are shared.
    """

    kinds: tuple[str, ...]
    template_name: str
    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    element_size_mm: float = 2.0
    suppress_inactive_bodies: bool = True
    result_prefix: str = "shared_model"
    material: SharedMaterialOverride | None = None
    static: MechanicalStaticLoadsSetup | None = None
    steady_thermal: MechanicalThermalSetup | None = None
    transient_thermal: TransientThermalSetup | None = None
    modal: SharedModalConfig | None = None

    def __post_init__(self) -> None:
        self.validate()

    def required_material_fields(self) -> tuple[str, ...]:
        return required_material_fields(self.kinds)

    def has_kind(self, kind: str) -> bool:
        return kind in self.kinds

    def validate(self) -> None:
        if not isinstance(self.kinds, tuple):
            raise ValueError("kinds 必须是 tuple")
        if len(self.kinds) < 2:
            raise ValueError("shared_model 共享模型组至少需要 2 个分析类型")
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("shared_model 共享模型组不能包含重复分析类型")
        unknown = [kind for kind in self.kinds if kind not in SHARED_MODEL_ALLOWED_KINDS]
        if unknown:
            raise ValueError(
                "shared_model v1.3.1 只支持 "
                + ", ".join(SHARED_MODEL_ALLOWED_KINDS)
                + "；收到不支持的类型: "
                + ", ".join(unknown)
            )
        expected_template = shared_model_template_name(self.kinds)
        if self.template_name != expected_template:
            raise ValueError(
                f"template_name 不一致: 收到 {self.template_name!r}，按 kinds={list(self.kinds)} 应为 {expected_template!r}"
            )

        _check_int_ids("active_body_indices", tuple(self.active_body_indices), allow_empty=False)
        _check_int_ids("fixed_face_ids", tuple(self.fixed_face_ids), allow_empty=False)
        if not _is_finite_number(self.element_size_mm) or float(self.element_size_mm) <= 0.0:
            raise ValueError(
                f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}"
            )
        _validate_prefix("result_prefix", self.result_prefix)

        if self.material is not None:
            self.material.validate(self.required_material_fields())

        present = {
            "static_structural": self.static,
            "steady_thermal": self.steady_thermal,
            "transient_thermal": self.transient_thermal,
            "modal": self.modal,
        }
        for kind, config in present.items():
            if kind in self.kinds and config is None:
                raise ValueError(f"kinds 含 {kind} 但对应配置为 None")
            if kind not in self.kinds and config is not None:
                raise ValueError(f"kinds 不含 {kind} 但给出了对应配置，拒绝静默忽略")

        if self.static is not None:
            self.static.validate()
            if tuple(self.static.active_body_indices) != tuple(self.active_body_indices):
                raise ValueError("static.active_body_indices 与共享活动体不一致")
            if tuple(self.static.fixed_face_ids) != tuple(self.fixed_face_ids):
                raise ValueError("static.fixed_face_ids 与共享固定面不一致")
            if float(self.static.element_size_mm) != float(self.element_size_mm):
                raise ValueError("static.element_size_mm 与共享网格尺寸不一致")
        if self.steady_thermal is not None:
            self.steady_thermal.validate()
            if tuple(self.steady_thermal.active_body_indices) != tuple(self.active_body_indices):
                raise ValueError("steady_thermal.active_body_indices 与共享活动体不一致")
            if tuple(self.steady_thermal.temperature_face_ids) != tuple(self.fixed_face_ids):
                raise ValueError("steady_thermal.temperature_face_ids 与共享固定面不一致")
            if float(self.steady_thermal.element_size_mm) != float(self.element_size_mm):
                raise ValueError("steady_thermal.element_size_mm 与共享网格尺寸不一致")
        if self.transient_thermal is not None:
            self.transient_thermal.validate()
            if tuple(self.transient_thermal.active_body_indices) != tuple(self.active_body_indices):
                raise ValueError("transient_thermal.active_body_indices 与共享活动体不一致")
            if tuple(self.transient_thermal.temperature_face_ids) != tuple(self.fixed_face_ids):
                raise ValueError("transient_thermal.temperature_face_ids 与共享固定面不一致")
            if float(self.transient_thermal.element_size_mm) != float(self.element_size_mm):
                raise ValueError("transient_thermal.element_size_mm 与共享网格尺寸不一致")
            if self.transient_thermal.initial_temperature_C is None:
                raise ValueError("transient_thermal.initial_temperature_C 必须显式给出")
        if self.modal is not None:
            self.modal.validate()
        if self.static is None and self.steady_thermal is None and self.transient_thermal is None and self.modal is None:
            raise ValueError("shared_model 至少需要一个分析配置")

        if self.steady_thermal is not None and self.transient_thermal is not None:
            shared_spatial_fields = (
                "temperature_C",
                "heat_flow_face_ids",
                "heat_flow_W",
                "body_heat_power_W",
                "body_volume_m3",
                "convection_face_ids",
                "ambient_C",
                "film_coefficient_W_m2K",
                "insulated_face_ids",
            )
            for field in shared_spatial_fields:
                left = getattr(self.steady_thermal, field)
                right = getattr(self.transient_thermal, field)
                if left != right:
                    raise ValueError(
                        "shared_model 内 steady_thermal 与 transient_thermal 的空间热边界不一致: "
                        f"{field} steady={left!r} transient={right!r}"
                    )

        def _material_values(material):
            if material is None:
                return None
            return {
                "youngs_modulus_Pa": getattr(material, "youngs_modulus_Pa", None),
                "poisson_ratio": getattr(material, "poisson_ratio", None),
                "density_kg_m3": getattr(material, "density_kg_m3", None),
                "thermal_conductivity_W_mK": getattr(material, "thermal_conductivity_W_mK", None),
                "specific_heat_J_kgK": getattr(material, "specific_heat_J_kgK", None),
            }

        shared_material = _material_values(self.material)
        for label, config in (
            ("static_structural", self.static),
            ("transient_thermal", self.transient_thermal),
        ):
            if config is None:
                continue
            other = _material_values(getattr(config, "material", None))
            if other is None:
                continue
            if shared_material is None:
                raise ValueError(
                    f"{label}.material 已给出，但共享 setup.material 为 None；"
                    "共享脚本只应用统一材料卡，拒绝不一致声明"
                )
            for field, value in other.items():
                shared_value = shared_material.get(field)
                if value is None or shared_value is None:
                    continue
                try:
                    if abs(float(value) - float(shared_value)) > max(
                        1e-9, 1e-9 * max(abs(float(value)), abs(float(shared_value)))
                    ):
                        raise ValueError(
                            f"{label}.material.{field}={value!r} 与共享材料卡 {shared_value!r} 不一致"
                        )
                except (TypeError, ValueError) as exc:
                    if isinstance(exc, ValueError) and "不一致" in str(exc):
                        raise
                    raise ValueError(
                        f"{label}.material.{field} 非数值或与共享材料卡不一致"
                    ) from exc


# ---------------------------------------------------------------------------
# Mechanical setup script (single Model, multiple independent analyses)
# ---------------------------------------------------------------------------

_SETUP_TEMPLATE = r'''"""CAE-AUTO generated shared_model Mechanical setup (IronPython 2.7)."""
import json
import math
import os
import re
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
KINDS = @KINDS@
TEMPLATE_NAME = @TEMPLATE_NAME@
EXPECTED_ANALYSIS_COUNT = @EXPECTED_ANALYSIS_COUNT@
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
RESULT_PREFIX = @RESULT_PREFIX@

MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_LABEL = @MATERIAL_LABEL@
MATERIAL_E_PA = @MATERIAL_E_PA@
MATERIAL_NU = @MATERIAL_NU@
MATERIAL_DENSITY = @MATERIAL_DENSITY@
MATERIAL_K = @MATERIAL_K@
MATERIAL_CP = @MATERIAL_CP@
MATERIAL_VALUES = {
    "youngs_modulus_Pa": MATERIAL_E_PA,
    "poisson_ratio": MATERIAL_NU,
    "density_kg_m3": MATERIAL_DENSITY,
    "thermal_conductivity_W_mK": MATERIAL_K,
    "specific_heat_J_kgK": MATERIAL_CP,
}

STATIC_ENABLED = @STATIC_ENABLED@
GRAVITY_ENABLED = @GRAVITY_ENABLED@
GRAVITY_ACCEL_VECTOR_M_S2 = @GRAVITY_ACCEL_VECTOR_M_S2@
FORCE_LOADS = @FORCE_LOADS@
PRESSURE_LOADS = @PRESSURE_LOADS@

STEADY_ENABLED = @STEADY_ENABLED@
TRANSIENT_ENABLED = @TRANSIENT_ENABLED@
MODAL_ENABLED = @MODAL_ENABLED@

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

END_TIME_S = @END_TIME_S@
TIME_STEP_S = @TIME_STEP_S@
INITIAL_TEMPERATURE_C = @INITIAL_TEMPERATURE_C@
SINK_TEMPERATURE_HISTORY_TIMES_S = @SINK_TEMPERATURE_HISTORY_TIMES_S@
SINK_TEMPERATURE_HISTORY_VALUES_C = @SINK_TEMPERATURE_HISTORY_VALUES_C@
SOURCE_HISTORY_TIMES_S = @SOURCE_HISTORY_TIMES_S@
SOURCE_HISTORY_VALUES_W = @SOURCE_HISTORY_VALUES_W@
CONVECTION_AMBIENT_HISTORY_TIMES_S = @CONVECTION_AMBIENT_HISTORY_TIMES_S@
CONVECTION_AMBIENT_HISTORY_VALUES_C = @CONVECTION_AMBIENT_HISTORY_VALUES_C@
CONVECTION_COEFFICIENT_HISTORY_TIMES_S = @CONVECTION_COEFFICIENT_HISTORY_TIMES_S@
CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K = @CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K@

MAXIMUM_MODES = @MAXIMUM_MODES@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
MLOG_PATH = os.path.join(RD, "mech_log.txt")

RES = {}
DATA = {}
ANALYSES = {}


def clean(value):
    try:
        text = unicode(value)
    except Exception:
        try:
            text = str(value)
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


def require_solved(obj, label):
    state = state_of(obj)
    if state != "Solved":
        raise RuntimeError("%s ObjectState is %r, expected Solved" % (label, state))


def require_metric(obj, attr, label):
    try:
        text = clean(getattr(obj, attr))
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
        return clean(value)
    except Exception as exc:
        return "ERR " + repr(exc)


_QUANTITY_RE = re.compile(
    r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$"
)
_LENGTH_RE = re.compile(
    r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$"
)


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
        raise RuntimeError(
            "%s readback mismatch: got %r expected %r (text=%r)"
            % (label, got, expected, text)
        )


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
        raise RuntimeError(
            "%s unexpected temperature unit %r (raw=%r)"
            % (label, unit, clean(raw))
        )
    if abs(value - expected) > max(1e-9, 1e-9 * max(1.0, abs(expected))):
        raise RuntimeError(
            "%s readback mismatch: got %r expected %r (raw=%r)"
            % (label, value, expected, clean(raw))
        )
    return clean(raw)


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
        raise RuntimeError(
            "%s time table length %d != requested %d"
            % (label, len(times_raw), len(expected_times))
        )
    if len(values_raw) != len(expected_values):
        raise RuntimeError(
            "%s value table length %d != requested %d"
            % (label, len(values_raw), len(expected_values))
        )
    for idx in range(len(expected_times)):
        actual_time, time_unit = parse_quantity(times_raw[idx])
        if time_unit not in ("s", "sec", "secs", "second", "seconds"):
            raise RuntimeError(
                "%s time[%d] unit is %r, expected seconds" % (label, idx, time_unit)
            )
        if abs(actual_time - float(expected_times[idx])) > max(
            1e-12, 1e-9 * abs(float(expected_times[idx]))
        ):
            raise RuntimeError(
                "%s time[%d] mismatch: requested %r got %r"
                % (label, idx, float(expected_times[idx]), actual_time)
            )
        actual_value, _unit = parse_quantity(values_raw[idx])
        expected_value = float(expected_values[idx])
        if abs(actual_value - expected_value) > max(1e-9, 1e-9 * abs(expected_value)):
            raise RuntimeError(
                "%s value[%d] mismatch: requested %r got %r (raw=%r)"
                % (label, idx, expected_value, actual_value, values_raw[idx])
            )
    return {
        "times": times_raw,
        "values": values_raw,
        "value_unit": clean(field.Output.Unit),
    }


def classify_analysis(analysis):
    physics = clean(getattr(analysis, "PhysicsType", "")).lower()
    localized = clean(getattr(analysis, "LocalizedAnalysisType", "")).lower()
    analysis_type = clean(getattr(analysis, "AnalysisType", "")).lower()
    class_kind = kind_of(analysis).lower()
    name = clean(getattr(analysis, "Name", "")).lower()
    text = " | ".join([physics, localized, analysis_type, class_kind, name])
    if "modal" in text:
        return "modal"
    if (
        physics == "thermal"
        or (not physics and "thermal" in localized)
        or "thermal" in class_kind
        or "thermal" in analysis_type
    ):
        if "transient" in text:
            return "transient_thermal"
        return "steady_thermal"
    if (
        physics == "mechanical"
        or physics == "structural"
        or "structural" in localized
        or "structural" in class_kind
    ):
        if "transient" in text:
            return "unknown"
        return "static_structural"
    if "transient thermal" in text:
        return "transient_thermal"
    if "steady" in text and "thermal" in text:
        return "steady_thermal"
    if "static structural" in text:
        return "static_structural"
    return "unknown"


def inventory_row(analysis):
    return {
        "name": clean(getattr(analysis, "Name", "")),
        "kind": classify_analysis(analysis),
        "type": clean(getattr(analysis, "AnalysisType", "")),
        "physics": clean(getattr(analysis, "PhysicsType", "")),
        "localized": clean(getattr(analysis, "LocalizedAnalysisType", "")),
        "analysis_kind": kind_of(analysis),
        "state": state_of(analysis),
        "solution_state": state_of(analysis.Solution),
    }


def add_analysis(model, kind):
    if kind == "static_structural":
        if hasattr(model, "AddStaticStructuralAnalysis"):
            return "model.AddStaticStructuralAnalysis()", model.AddStaticStructuralAnalysis()
        raise RuntimeError("Model.AddStaticStructuralAnalysis() unavailable; v252 probe required")
    if kind == "steady_thermal":
        if hasattr(model, "AddSteadyStateThermalAnalysis"):
            return "model.AddSteadyStateThermalAnalysis()", model.AddSteadyStateThermalAnalysis()
        raise RuntimeError("Model.AddSteadyStateThermalAnalysis() unavailable; v252 probe required")
    if kind == "transient_thermal":
        for method_name in ("AddTransientThermalAnalysis", "AddTransientThermal"):
            if hasattr(model, method_name):
                method = getattr(model, method_name)
                return "model." + method_name + "()", method()
        raise RuntimeError("Model.AddTransientThermalAnalysis() unavailable; v252 probe required")
    if kind == "modal":
        if hasattr(model, "AddModalAnalysis"):
            return "model.AddModalAnalysis()", model.AddModalAnalysis()
        raise RuntimeError("Model.AddModalAnalysis() unavailable; v252 probe required")
    raise RuntimeError("unsupported shared_model analysis kind: " + str(kind))


def ensure_analyses(model):
    global ANALYSES
    before = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    RES["analyses_before_creation"] = [inventory_row(a) for a in before]
    existing = {}
    for analysis in before:
        kind = classify_analysis(analysis)
        if kind not in KINDS:
            raise RuntimeError(
                "unexpected pre-existing analysis in template/model: kind=%r name=%r"
                % (kind, clean(getattr(analysis, "Name", "")))
            )
        if kind in existing:
            raise RuntimeError("duplicate pre-existing analysis for kind %r" % (kind,))
        existing[kind] = analysis
    creation_modes = {}
    for kind in KINDS:
        if kind in existing:
            creation_modes[kind] = "existing"
            continue
        api, created = add_analysis(model, kind)
        if created is None:
            raise RuntimeError("analysis creation returned None: %s" % (api,))
        creation_modes[kind] = api
    after = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    if len(after) != len(KINDS):
        raise RuntimeError(
            "expected exactly %d analyses after creation, got %d (kinds=%r)"
            % (len(KINDS), len(after), KINDS)
        )
    result = {}
    inventory = []
    for analysis in after:
        kind = classify_analysis(analysis)
        if kind not in KINDS:
            raise RuntimeError(
                "unexpected analysis after creation: kind=%r name=%r"
                % (kind, clean(getattr(analysis, "Name", "")))
            )
        if kind in result:
            raise RuntimeError("duplicate analysis after creation for kind %r" % (kind,))
        result[kind] = analysis
        inventory.append(inventory_row(analysis))
    for kind in KINDS:
        if kind not in result:
            raise RuntimeError("missing expected analysis after creation: %r" % (kind,))
    RES["analyses_inventory"] = inventory
    RES["analysis_creation_modes"] = creation_modes
    RES["analysis_count"] = len(after)
    RES["expected_analysis_count"] = len(KINDS)
    ANALYSES = result
    for kind in KINDS:
        RES[kind + "_analysis_name"] = clean(getattr(result[kind], "Name", ""))
    return result


def _walk_children(obj, depth):
    rows = []
    try:
        children = list(obj.Children)
    except Exception:
        return rows
    for child in children:
        rows.append(child)
        if depth > 0:
            rows.extend(_walk_children(child, depth - 1))
    return rows


def collect_transfer_artifacts(analyses):
    artifacts = []
    for kind in sorted(analyses.keys()):
        analysis = analyses[kind]
        for child in _walk_children(analysis, 2):
            ckind = kind_of(child)
            cname = clean(getattr(child, "Name", ""))
            lower = (ckind + " " + cname).lower()
            if "imported" in lower:
                artifacts.append({
                    "analysis_kind": kind,
                    "kind": ckind,
                    "name": cname,
                    "state": state_of(child),
                })
    return artifacts


def modal_link_probe(analyses):
    record = {
        "initial_condition_found": False,
        "prestress_link": "None",
        "links": {},
        "unexpected_links": [],
    }
    if "modal" not in analyses:
        return record
    analysis = analyses["modal"]
    conditions = []
    for child in analysis.Children:
        ck = kind_of(child)
        if ck == "InitialCondition":
            conditions.append(child)
        elif ck == "InitialConditions":
            for sub in child.Children:
                if kind_of(sub) == "InitialCondition":
                    conditions.append(sub)
    for condition in conditions:
        record["initial_condition_found"] = True
        for attr in (
            "PreStressEnvironmentModalIC",
            "ModalEnvironmentPSDIC",
            "ModalEnvironmentTransientMSUPIC",
            "ModalEnvironmentHarmonicIC",
            "ModalEnvironmentBaseExcitedIC",
            "ModalEnvironmentRandomIC",
        ):
            try:
                linked = getattr(condition, attr)
            except Exception:
                continue
            if linked is not None:
                value = clean(getattr(linked, "Name", linked))
                record["links"][attr] = value
                record["unexpected_links"].append(attr + "=" + value)
                if attr == "PreStressEnvironmentModalIC":
                    record["prestress_link"] = value
    return record


def check_no_transfer(analyses):
    artifacts = collect_transfer_artifacts(analyses)
    probe = modal_link_probe(analyses)
    RES["transfer_artifacts"] = artifacts
    RES["imported_loads"] = [
        item
        for item in artifacts
        if "imported" in clean(item.get("kind", "")).lower()
    ]
    RES["modal_initial_condition"] = probe
    RES["modal_prestress_link"] = probe["prestress_link"]
    RES["result_transfer_detected"] = bool(artifacts or probe["unexpected_links"])
    if artifacts:
        raise RuntimeError(
            "result-transfer artifacts found in shared model (forbidden): %r"
            % (artifacts,)
        )
    if probe["unexpected_links"]:
        raise RuntimeError(
            "modal InitialCondition result-transfer links found (forbidden): %r"
            % (probe["unexpected_links"],)
        )
    return artifacts


def configure_geometry(model):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported model")
    for index in ACTIVE_BODY_INDICES:
        if index < 0 or index >= len(bodies):
            raise RuntimeError(
                "active body index out of range: %d (count=%d)"
                % (index, len(bodies))
            )
    suppressed = []
    if SUPPRESS_INACTIVE:
        for index in range(len(bodies)):
            if index not in ACTIVE_BODY_INDICES:
                bodies[index].Suppressed = True
                suppressed.append(index)
    RES["geometry_body_count"] = len(bodies)
    RES["active_body_indices"] = [int(x) for x in ACTIVE_BODY_INDICES]
    RES["suppressed_body_indices"] = suppressed
    RES["active_body_names"] = [
        clean(getattr(bodies[int(index)], "Name", ""))
        for index in ACTIVE_BODY_INDICES
    ]
    return bodies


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
        elif skey == "Isotropic Elasticity":
            try:
                out["youngs_modulus_unit"] = clean(entry["Young's Modulus"][0])
                out["youngs_modulus_values"] = [
                    float(v) for v in entry["Young's Modulus"][1]
                ]
                out["youngs_modulus_Pa"] = out["youngs_modulus_values"][0]
                out["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                out["elasticity_parse_error"] = repr(exc)
        elif skey == "Isotropic Thermal Conductivity":
            try:
                out["thermal_conductivity_unit"] = clean(
                    entry["Thermal Conductivity"][0]
                )
                out["thermal_conductivity_values"] = [
                    float(v) for v in entry["Thermal Conductivity"][1]
                ]
                out["thermal_conductivity_W_mK"] = out[
                    "thermal_conductivity_values"
                ][0]
                out["thermal_conductivity_table_temperature_raw"] = [
                    float(v) for v in entry["Temperature"][1]
                ]
            except Exception as exc:
                out["thermal_conductivity_parse_error"] = repr(exc)
        elif skey == "Specific Heat Constant Pressure":
            try:
                out["specific_heat_unit"] = clean(entry["Specific Heat"][0])
                out["specific_heat_values"] = [
                    float(v) for v in entry["Specific Heat"][1]
                ]
                out["specific_heat_J_kgK"] = out["specific_heat_values"][0]
            except Exception as exc:
                out["specific_heat_parse_error"] = repr(exc)
        elif (
            "Secant Coefficient of Thermal Expansion" in skey
            or "Thermal Expansion" in skey
        ):
            try:
                sub = entry["Coefficient of Thermal Expansion"]
                out["cte_key"] = skey
                out["cte_unit"] = clean(sub[0])
                out["cte_per_K"] = float(sub[1][0])
                if "Temperature" in entry:
                    out["cte_table_temperature_raw"] = [
                        float(v) for v in entry["Temperature"][1]
                    ]
            except Exception as exc:
                out["cte_parse_error"] = repr(exc)
    return out


def _close(actual, expected, rel=1e-9, abs_tol=1e-12):
    return abs(float(actual) - float(expected)) <= max(
        abs_tol, rel * max(abs(float(actual)), abs(float(expected)))
    )


def _find_variable(prop, names, label):
    datas = prop.MaterialPropertyDatas
    if int(datas.Count) != 1:
        raise RuntimeError(
            "property %s has %d MaterialPropertyDatas rows; only one constant row is supported"
            % (label, int(datas.Count))
        )
    variables = datas.Item[0].Variables
    names_clean = [clean(v) for v in names]
    var_names = []
    for k in range(int(variables.Count)):
        v = variables.Item[k]
        vname = clean(v.Name)
        var_names.append(vname)
        if vname in names_clean:
            return v, k, var_names
    raise RuntimeError(
        "value variable for property %s not found; names=%r; refusing index fallback"
        % (label, var_names)
    )


_DENSITY_UNITS = ("kgm^-3", "kg/m^3")
_K_UNITS = ("wm^-1k^-1", "wm^-1c^-1", "w/(m*k)", "w/(m*c)")
_CP_UNITS = ("jkg^-1k^-1", "jkg^-1c^-1", "j/(kg*k)", "j/(kg*c)")


def _unit_ok(unit_text, allowed):
    return clean(unit_text).lower().replace(" ", "") in allowed


def _require_material_units(values, requested):
    if "density_kg_m3" in requested and not _unit_ok(
        values.get("density_unit"), _DENSITY_UNITS
    ):
        raise RuntimeError(
            "density unit %r is not supported (kg m^-3 required)"
            % (values.get("density_unit"),)
        )
    if "thermal_conductivity_W_mK" in requested and not _unit_ok(
        values.get("thermal_conductivity_unit"), _K_UNITS
    ):
        raise RuntimeError(
            "thermal conductivity unit %r is not supported (W m^-1 K^-1 required)"
            % (values.get("thermal_conductivity_unit"),)
        )
    if "specific_heat_J_kgK" in requested and not _unit_ok(
        values.get("specific_heat_unit"), _CP_UNITS
    ):
        raise RuntimeError(
            "specific heat unit %r is not supported (J kg^-1 K^-1 required)"
            % (values.get("specific_heat_unit"),)
        )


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
        raise RuntimeError(
            "Engineering Data immediate readback mismatch for %s: got %r requested %r"
            % (label, got, value)
        )


def material_request():
    requested = {}
    for field in (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
    ):
        value = MATERIAL_VALUES.get(field)
        if value is not None:
            requested[field] = float(value)
    return requested


def apply_material_override(model, bodies):
    record = {
        "mode": "modified_single_material_in_place",
        "requested_label": MATERIAL_LABEL,
        "requested": material_request(),
        "checks": {},
        "failed_checks": [],
        "readback_checks_passed": False,
    }
    active_material_names = sorted(
        set(
            [
                clean(bodies[int(index)].Material)
                for index in ACTIVE_BODY_INDICES
            ]
        )
    )
    record["active_material_names"] = active_material_names
    if len(active_material_names) != 1:
        raise RuntimeError(
            "single-material shared model requires one material on active bodies, got %r"
            % (active_material_names,)
        )
    material_names = sorted(set([clean(b.Material) for b in bodies]))
    record["body_materials"] = material_names
    materials = list(
        model.Materials.GetChildren(DataModelObjectCategory.Material, True)
    )
    record["material_count"] = len(materials)
    matches = [
        m for m in materials if clean(m.Name) == active_material_names[0]
    ]
    if len(matches) != 1:
        raise RuntimeError(
            "cannot uniquely resolve material %r (matches=%d)"
            % (active_material_names[0], len(matches))
        )
    material = matches[0]
    record["workbench_material"] = clean(material.Name)
    before = read_material_values(material)
    record["before"] = before
    _require_material_units(before, material_request())
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    prop_names = []
    for i in range(int(mp.Count)):
        prop_names.append(clean(mp.Item[i].Name))
    record["eda_property_names"] = prop_names
    requested = material_request()
    targets = []
    if "density_kg_m3" in requested:
        targets.append(
            (
                "Density",
                ("Density",),
                "density_kg_m3",
                float(requested["density_kg_m3"]),
            )
        )
    if (
        "youngs_modulus_Pa" in requested
        or "poisson_ratio" in requested
    ):
        targets.append(
            (
                "Elasticity",
                ("Young's Modulus",),
                "youngs_modulus_Pa",
                requested.get("youngs_modulus_Pa"),
            )
        )
    if "thermal_conductivity_W_mK" in requested:
        targets.append(
            (
                "Thermal Conductivity",
                ("Thermal Conductivity",),
                "thermal_conductivity_W_mK",
                float(requested["thermal_conductivity_W_mK"]),
            )
        )
    if "specific_heat_J_kgK" in requested:
        targets.append(
            (
                "Specific Heat",
                ("Specific Heat",),
                "specific_heat_J_kgK",
                float(requested["specific_heat_J_kgK"]),
            )
        )
    ops = []
    for prop_name, var_names, label, value in targets:
        prop = None
        for i in range(int(mp.Count)):
            if clean(mp.Item[i].Name) == prop_name:
                prop = mp.Item[i]
                break
        if prop is None:
            raise RuntimeError(
                "Engineering Data property %r not found; names=%r"
                % (prop_name, prop_names)
            )
        if prop_name == "Elasticity":
            if value is not None:
                e_var, e_index, e_seen = _find_variable(
                    prop, ("Young's Modulus",), "Elasticity"
                )
                _set_variable(e_var, float(value), "youngs_modulus_Pa")
                ops.append(
                    {
                        "property": prop_name,
                        "variable_name": clean(e_var.Name),
                        "variable_index": e_index,
                        "variable_names": e_seen,
                        "requested": float(value),
                        "immediate_readback": float(e_var.GetAsDouble(0)),
                    }
                )
            if "poisson_ratio" in requested:
                nu_var, nu_index, nu_seen = _find_variable(
                    prop, ("Poisson's Ratio",), "Elasticity"
                )
                _set_variable(
                    nu_var, float(requested["poisson_ratio"]), "poisson_ratio"
                )
                ops.append(
                    {
                        "property": prop_name,
                        "variable_name": clean(nu_var.Name),
                        "variable_index": nu_index,
                        "variable_names": nu_seen,
                        "requested": float(requested["poisson_ratio"]),
                        "immediate_readback": float(nu_var.GetAsDouble(0)),
                    }
                )
        else:
            variable, var_index, seen = _find_variable(
                prop, var_names, prop_name
            )
            _set_variable(variable, float(value), label)
            ops.append(
                {
                    "property": prop_name,
                    "variable_name": clean(variable.Name),
                    "variable_index": var_index,
                    "variable_names": seen,
                    "requested": float(value),
                    "immediate_readback": float(variable.GetAsDouble(0)),
                }
            )
    record["property_ops"] = ops
    model.Materials.RefreshMaterials()
    after = read_material_values(material)
    record["after"] = after
    checks = record["checks"]
    mapping = (
        ("youngs_modulus_Pa", "youngs_modulus_Pa"),
        ("poisson_ratio", "poisson_ratio"),
        ("density_kg_m3", "density_kg_m3"),
        ("thermal_conductivity_W_mK", "thermal_conductivity_W_mK"),
        ("specific_heat_J_kgK", "specific_heat_J_kgK"),
    )
    for field, key in mapping:
        if field in requested:
            expected = float(requested[field])
            if field == "poisson_ratio":
                checks[field + "_matches_request"] = (
                    key in after
                    and _close(after[key], expected, rel=0.0, abs_tol=1e-9)
                )
            else:
                checks[field + "_matches_request"] = (
                    key in after and _close(after[key], expected)
                )
    if "density_kg_m3" in requested:
        checks["density_unit_supported"] = _unit_ok(after.get("density_unit"), _DENSITY_UNITS)
    if "thermal_conductivity_W_mK" in requested:
        checks["k_unit_supported"] = _unit_ok(after.get("thermal_conductivity_unit"), _K_UNITS)
    if "specific_heat_J_kgK" in requested:
        checks["cp_unit_supported"] = _unit_ok(after.get("specific_heat_unit"), _CP_UNITS)
    failed = sorted([k for k in checks.keys() if not checks[k]])
    record["failed_checks"] = failed
    record["readback_checks_passed"] = len(failed) == 0
    if failed:
        raise RuntimeError(
            "shared material readback verification failed: %r (after=%r)"
            % (failed, after)
        )
    return record


def default_material_record(model, bodies):
    active_names = sorted(
        set(
            [
                clean(bodies[int(index)].Material)
                for index in ACTIVE_BODY_INDICES
            ]
        )
    )
    if len(active_names) != 1:
        raise RuntimeError(
            "single-material shared model requires one material on active bodies, got %r"
            % (active_names,)
        )
    record = {
        "mode": "model_default_unmodified",
        "active_material_names": active_names,
        "requested": {},
        "checks": {},
        "failed_checks": [],
        "readback_checks_passed": True,
    }
    materials = list(
        model.Materials.GetChildren(DataModelObjectCategory.Material, True)
    )
    record["material_count"] = len(materials)
    selected = None
    if len(materials) == 1:
        selected = materials[0]
    elif materials and len(active_names) == 1:
        for material in materials:
            if clean(material.Name) == active_names[0]:
                selected = material
                break
    if selected is not None:
        record["workbench_material"] = clean(selected.Name)
        record["readback"] = read_material_values(selected)
    return record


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


def read_load_components(obj, names):
    out = {}
    for name in names:
        try:
            variable = getattr(obj, name).Output
            out[name] = [clean(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def apply_gravity_load(analysis):
    gravity = analysis.AddEarthGravity()
    physical = [float(x) for x in GRAVITY_ACCEL_VECTOR_M_S2]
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
            "field_output_readback": read_load_components(
                force, ("XComponent", "YComponent", "ZComponent")
            ),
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
            "field_output_readback": read_load_components(
                pressure, ("Magnitude",)
            ),
        })
    return records


def configure_static(analysis, bodies, selection_enum):
    record = {"analysis_kind": "static_structural"}
    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    fixed_state = state_of(fixed)
    if fixed_state != "FullyDefined":
        raise RuntimeError(
            "static FixedSupport state after assignment is %r" % (fixed_state,)
        )
    if selection_ids(fixed.Location) != [int(x) for x in FIXED_FACE_IDS]:
        raise RuntimeError(
            "static FixedSupport location mismatch: %r"
            % (selection_ids(fixed.Location),)
        )
    DATA["static_fixed"] = fixed
    record["fixed_support_name"] = clean(fixed.Name)
    record["fixed_support_type"] = kind_of(fixed)
    record["fixed_support_state"] = fixed_state
    record["fixed_support_location_ids"] = selection_ids(fixed.Location)
    record["fixed_face_ids"] = [int(x) for x in FIXED_FACE_IDS]
    if GRAVITY_ENABLED:
        record["gravity"] = apply_gravity_load(analysis)
    record["force_loads"] = apply_force_loads(analysis, selection_enum)
    record["pressure_loads"] = apply_pressure_loads(analysis, selection_enum)
    solution = analysis.Solution
    deformation = solution.AddTotalDeformation()
    try:
        deformation.Name = RESULT_PREFIX + "_static_TotalDeformation"
    except Exception:
        pass
    stress = solution.AddEquivalentStress()
    try:
        stress.Name = RESULT_PREFIX + "_static_EquivalentStress"
    except Exception:
        pass
    reaction = solution.AddForceReaction()
    reaction.BoundaryConditionSelection = fixed
    try:
        reaction.Name = RESULT_PREFIX + "_static_ForceReaction"
    except Exception:
        pass
    DATA["static_deformation"] = deformation
    DATA["static_stress"] = stress
    DATA["static_reaction"] = reaction
    record["total_deformation_type"] = kind_of(deformation)
    record["equivalent_stress_type"] = kind_of(stress)
    record["force_reaction_type"] = kind_of(reaction)
    RES["static_setup"] = record
    return record


def configure_thermal_boundaries(
    analysis, label, bodies, selection_enum, use_histories
):
    record = {}
    temp = analysis.AddTemperature()
    temp.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    if use_histories and SINK_TEMPERATURE_HISTORY_TIMES_S:
        field = temp.Magnitude
        unit = clean(field.Output.Unit)
        expected_values = [
            input_temperature_expected(unit, v)
            for v in SINK_TEMPERATURE_HISTORY_VALUES_C
        ]
        times = [Quantity(float(t), "s") for t in SINK_TEMPERATURE_HISTORY_TIMES_S]
        values = [Quantity(v, unit) for v in expected_values]
        set_field_history(field, times, values)
        record["temperature_history"] = verify_field_history(
            label + ".temperature", field, SINK_TEMPERATURE_HISTORY_TIMES_S, expected_values
        )
        record["temperature_history_unit"] = unit
    else:
        set_field_output(
            temp.Magnitude, Quantity("%.12g [C]" % float(TEMPERATURE_C))
        )
        record["temperature"] = field_readback(temp.Magnitude)
        record["temperature_unit"] = clean(temp.Magnitude.Output.Unit)
        expected = input_temperature_expected(
            record["temperature_unit"], TEMPERATURE_C
        )
        check_number(record["temperature"], expected, "temperature")
    record["temperature_location_ids"] = selection_ids(temp.Location)
    if record["temperature_location_ids"] != [int(x) for x in FIXED_FACE_IDS]:
        raise RuntimeError(
            "Temperature location mismatch: %r"
            % (record["temperature_location_ids"],)
        )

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
                label + ".heat_flow", field, SOURCE_HISTORY_TIMES_S, expected_values
            )
        else:
            set_field_output(
                heat_flow.Magnitude, Quantity(float(HEAT_FLOW_W), "W")
            )
            record["heat_flow"] = field_readback(heat_flow.Magnitude)
            record["heat_flow_unit"] = clean(heat_flow.Magnitude.Output.Unit)
            if record["heat_flow_unit"] != "W":
                raise RuntimeError(
                    "unexpected active power unit: %r" % record["heat_flow_unit"]
                )
            check_number(record["heat_flow"], float(HEAT_FLOW_W), "heat_flow")
        record["heat_flow_location_ids"] = selection_ids(heat_flow.Location)
        if record["heat_flow_location_ids"] != [
            int(x) for x in HEAT_FLOW_FACE_IDS
        ]:
            raise RuntimeError(
                "HeatFlow location mismatch: %r"
                % (record["heat_flow_location_ids"],)
            )

    if BODY_POWER_ENABLED:
        body = bodies[int(ACTIVE_BODY_INDICES[0])]
        body_geo_id = int(body.GetGeoBody().Id)
        heat_generation = analysis.AddInternalHeatGeneration()
        heat_generation.Location = make_selection(
            [body_geo_id], selection_enum
        )
        hg_unit = clean(heat_generation.Magnitude.Output.Unit)
        hg_scale = heat_generation_unit_scale(hg_unit)
        if use_histories and SOURCE_HISTORY_TIMES_S:
            expected_w_m3 = [
                float(v) / float(BODY_VOLUME_M3)
                for v in SOURCE_HISTORY_VALUES_W
            ]
            expected_values = [value * hg_scale for value in expected_w_m3]
            times = [Quantity(float(t), "s") for t in SOURCE_HISTORY_TIMES_S]
            values = [Quantity(v, hg_unit) for v in expected_values]
            set_field_history(heat_generation.Magnitude, times, values)
            record["internal_heat_generation_history"] = verify_field_history(
                label + ".internal_heat_generation",
                heat_generation.Magnitude,
                SOURCE_HISTORY_TIMES_S,
                expected_values,
            )
            record["internal_heat_generation_history_times_s"] = [
                float(t) for t in SOURCE_HISTORY_TIMES_S
            ]
            record["internal_heat_generation_history_values_W_m3"] = expected_w_m3
        else:
            hg_expected = float(HEAT_GENERATION_W_M3) * hg_scale
            set_field_output(
                heat_generation.Magnitude, Quantity(hg_expected, hg_unit)
            )
            record["internal_heat_generation"] = field_readback(
                heat_generation.Magnitude
            )
            record["internal_heat_generation_unit"] = clean(
                heat_generation.Magnitude.Output.Unit
            )
            if record["internal_heat_generation_unit"] != hg_unit:
                raise RuntimeError(
                    "unexpected heat generation unit: %r (expected %r)"
                    % (record["internal_heat_generation_unit"], hg_unit)
                )
            check_number(
                record["internal_heat_generation"],
                hg_expected,
                "internal_heat_generation",
            )
        record["internal_heat_generation_location_ids"] = selection_ids(
            heat_generation.Location
        )
        record["body_geo_id"] = body_geo_id
        record["body_volume_live"] = clean(getattr(body, "Volume", ""))

    if CONVECTION_ENABLED:
        convection = analysis.AddConvection()
        convection.Location = make_selection(
            CONVECTION_FACE_IDS, selection_enum
        )
        film_unit = clean(convection.FilmCoefficient.Output.Unit)
        film_scale = film_unit_scale(film_unit)
        if use_histories and CONVECTION_COEFFICIENT_HISTORY_TIMES_S:
            expected_values = [
                float(v) * film_scale
                for v in CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K
            ]
            times = [
                Quantity(float(t), "s")
                for t in CONVECTION_COEFFICIENT_HISTORY_TIMES_S
            ]
            values = [Quantity(v, film_unit) for v in expected_values]
            set_field_history(convection.FilmCoefficient, times, values)
            record["film_coefficient_history"] = verify_field_history(
                label + ".film_coefficient",
                convection.FilmCoefficient,
                CONVECTION_COEFFICIENT_HISTORY_TIMES_S,
                expected_values,
            )
        else:
            film_expected = float(FILM_COEFFICIENT_W_M2K) * film_scale
            set_field_output(
                convection.FilmCoefficient, Quantity(film_expected, film_unit)
            )
            record["film_coefficient"] = field_readback(
                convection.FilmCoefficient
            )
            record["film_coefficient_unit"] = film_unit
            check_number(
                record["film_coefficient"], film_expected, "film_coefficient"
            )
        ambient_unit = clean(convection.AmbientTemperature.Output.Unit)
        if use_histories and CONVECTION_AMBIENT_HISTORY_TIMES_S:
            expected_values = [
                input_temperature_expected(ambient_unit, v)
                for v in CONVECTION_AMBIENT_HISTORY_VALUES_C
            ]
            times = [
                Quantity(float(t), "s")
                for t in CONVECTION_AMBIENT_HISTORY_TIMES_S
            ]
            values = [Quantity(v, ambient_unit) for v in expected_values]
            set_field_history(convection.AmbientTemperature, times, values)
            record["ambient_temperature_history"] = verify_field_history(
                label + ".ambient_temperature",
                convection.AmbientTemperature,
                CONVECTION_AMBIENT_HISTORY_TIMES_S,
                expected_values,
            )
        else:
            set_field_output(
                convection.AmbientTemperature,
                Quantity("%.12g [C]" % float(AMBIENT_C)),
            )
            record["ambient_temperature"] = field_readback(
                convection.AmbientTemperature
            )
            record["ambient_temperature_unit"] = clean(
                convection.AmbientTemperature.Output.Unit
            )
            expected = input_temperature_expected(
                record["ambient_temperature_unit"], AMBIENT_C
            )
            check_number(
                record["ambient_temperature"], expected, "ambient_temperature"
            )
        record["convection_location_ids"] = selection_ids(convection.Location)
        if record["convection_location_ids"] != [
            int(x) for x in CONVECTION_FACE_IDS
        ]:
            raise RuntimeError(
                "Convection location mismatch: %r"
                % (record["convection_location_ids"],)
            )

    if INSULATED_FACE_IDS:
        insulated = analysis.AddPerfectlyInsulated()
        insulated.Location = make_selection(
            INSULATED_FACE_IDS, selection_enum
        )
        record["insulated_location_ids"] = selection_ids(insulated.Location)
    return record


def configure_steady_thermal(analysis, bodies, selection_enum):
    record = {"analysis_kind": "steady_thermal"}
    record["boundaries"] = configure_thermal_boundaries(
        analysis, "steady", bodies, selection_enum, False
    )
    solution = analysis.Solution
    temperature_result = solution.AddTemperature()
    try:
        temperature_result.Name = RESULT_PREFIX + "_steady_Temperature"
    except Exception:
        pass
    DATA["steady_temperature"] = temperature_result
    record["temperature_result_type"] = kind_of(temperature_result)
    RES["steady_setup"] = record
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
            raise RuntimeError(
                "%s unit is %r, expected seconds (raw=%r)" % (attr, unit, raw)
            )
        if abs(value - expected) > max(1e-12, 1e-9 * abs(expected)):
            raise RuntimeError(
                "%s verification failed: requested %r s got %r"
                % (attr, expected, value)
            )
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
            record[attr] = raw
            if unit not in ("s", "sec", "secs", "second", "seconds"):
                record[attr + "_unit_error"] = "unexpected unit %r (raw=%r)" % (unit, raw)
            else:
                record[attr + "_unit"] = clean(getattr(settings, attr).Unit)
            if applied and abs(value - expected) > max(1e-12, 1e-9 * abs(expected)):
                raise RuntimeError(
                    "%s verification failed: requested %r s got %r"
                    % (attr, expected, value)
                )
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
    RES["transient_time_settings"] = record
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
                    set_field_output(
                        current, Quantity("%.12g [C]" % expected_c)
                    )
                    raw = field_readback(current)
                    unit = clean(output.Unit)
                    item["via"] = "Field.Output.DiscreteValues"
                else:
                    setattr(obj, attr, Quantity("%.12g [C]" % expected_c))
                    raw = clean(getattr(obj, attr))
                    try:
                        unit = clean(getattr(obj, attr).Unit)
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

    try:
        if hasattr(analysis, "AddInitialTemperature"):
            obj = analysis.AddInitialTemperature()
            if obj is not None and attempt_object(
                obj, "analysis.AddInitialTemperature()"
            ):
                RES["transient_initial_temperature"] = record
                return record
        else:
            attempts.append(
                {
                    "method": "analysis.AddInitialTemperature()",
                    "error": "method missing",
                }
            )
    except Exception as exc:
        attempts.append(
            {
                "method": "analysis.AddInitialTemperature()",
                "error": repr(exc),
            }
        )

    try:
        for child in analysis.Children:
            ckind = kind_of(child).lower()
            if ckind in ("initialtemperature", "initialcondition"):
                label = "analysis.Children." + kind_of(child)
                if ckind == "initialcondition":
                    try:
                        itype = clean(getattr(child, "InitialTemperature"))
                        record["initial_condition_type"] = itype
                        if itype and itype.lower() != "uniform":
                            raise RuntimeError(
                                "unsupported InitialCondition.InitialTemperature=%r; only Uniform is supported"
                                % (itype,)
                            )
                    except Exception as exc:
                        attempts.append(
                            {"method": label + ".InitialTemperature", "error": repr(exc)}
                        )
                if attempt_object(child, label):
                    RES["transient_initial_temperature"] = record
                    return record
            elif ckind == "initialconditions":
                for sub in child.Children:
                    if kind_of(sub).lower() in ("initialtemperature", "initialcondition"):
                        label = "InitialConditions." + kind_of(sub)
                        if attempt_object(sub, label):
                            RES["transient_initial_temperature"] = record
                            return record
    except Exception as exc:
        attempts.append(
            {"method": "analysis.Children scan", "error": repr(exc)}
        )

    for label, obj in (
        ("analysis.AnalysisSettings", analysis.AnalysisSettings),
        ("analysis", analysis),
    ):
        try:
            if attempt_object(obj, label):
                RES["transient_initial_temperature"] = record
                return record
        except Exception as exc:
            attempts.append({"method": label, "error": repr(exc)})

    RES["transient_initial_temperature"] = record
    raise RuntimeError(
        "unable to set/verify initial temperature on Transient Thermal analysis; attempts=%r"
        % (attempts,)
    )


def configure_transient_thermal(analysis, bodies, selection_enum):
    record = {"analysis_kind": "transient_thermal"}
    record["time_settings"] = configure_time_settings(analysis)
    record["initial_temperature"] = configure_initial_temperature(
        analysis, selection_enum
    )
    record["boundaries"] = configure_thermal_boundaries(
        analysis, "transient", bodies, selection_enum, True
    )
    solution = analysis.Solution
    temperature_result = solution.AddTemperature()
    try:
        temperature_result.Name = RESULT_PREFIX + "_transient_Temperature"
    except Exception:
        pass
    try:
        temperature_result.CalculateTimeHistory = True
        record["temperature_calculate_time_history"] = clean(
            temperature_result.CalculateTimeHistory
        )
    except Exception as exc:
        record["temperature_calculate_time_history_error"] = repr(exc)
    DATA["transient_temperature"] = temperature_result
    record["temperature_result_type"] = kind_of(temperature_result)
    tables = {}
    b = record["boundaries"]
    if "temperature_history" in b:
        tables["Temperature.Magnitude"] = b["temperature_history"]
    if "heat_flow_history" in b:
        tables["HeatFlow.Magnitude"] = b["heat_flow_history"]
    if "internal_heat_generation_history" in b:
        tables["InternalHeatGeneration.Magnitude"] = b[
            "internal_heat_generation_history"
        ]
    if "film_coefficient_history" in b:
        tables["Convection.FilmCoefficient"] = b[
            "film_coefficient_history"
        ]
    if "ambient_temperature_history" in b:
        tables["Convection.AmbientTemperature"] = b[
            "ambient_temperature_history"
        ]
    RES["transient_time_history_tables_json"] = json.dumps(
        tables, ensure_ascii=True, sort_keys=True
    )
    RES["transient_setup"] = record
    return record


def configure_modal(analysis):
    record = {"analysis_kind": "modal"}
    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(
        FIXED_FACE_IDS, SelectionTypeEnum.GeometryEntities
    )
    fixed_state = state_of(fixed)
    if fixed_state != "FullyDefined":
        raise RuntimeError(
            "modal FixedSupport state after assignment is %r" % (fixed_state,)
        )
    if selection_ids(fixed.Location) != [int(x) for x in FIXED_FACE_IDS]:
        raise RuntimeError(
            "modal FixedSupport location mismatch: %r"
            % (selection_ids(fixed.Location),)
        )
    DATA["modal_fixed"] = fixed
    record["fixed_support_state"] = fixed_state
    record["fixed_support_location_ids"] = selection_ids(fixed.Location)
    settings = analysis.AnalysisSettings
    settings.MaximumModesToFind = int(MAXIMUM_MODES)
    actual = settings.MaximumModesToFind
    record["maximum_modes_requested"] = int(MAXIMUM_MODES)
    record["maximum_modes_read"] = clean(actual)
    if int(actual) != int(MAXIMUM_MODES):
        raise RuntimeError(
            "MaximumModesToFind verification failed: requested %s got %s"
            % (MAXIMUM_MODES, actual)
        )
    RES["modal_setup"] = record
    return record


def do_mesh(model):
    mesh = model.Mesh
@MESH_GENERATE_BLOCK@
    adaptive = mesh.UseAdaptiveSizing
    if adaptive is not False:
        raise RuntimeError(
            "mesh.UseAdaptiveSizing readback after GenerateMesh is %r, expected False"
            % (adaptive,)
        )
    raw = mesh.ElementSize
    requested = float(ELEMENT_SIZE_MM)
    actual = parse_length_mm(raw)
    if abs(actual - requested) > max(1e-9, 1e-6 * abs(requested)):
        raise RuntimeError(
            "mesh.ElementSize readback mismatch: requested %r mm got %r mm (raw=%r)"
            % (requested, actual, raw)
        )
    stats = {
        "mesh_element_size_mm": actual,
        "mesh_element_size_requested_mm": requested,
        "mesh_element_size_readback": clean(raw),
        "mesh_use_adaptive_sizing_readback": clean(adaptive),
        "nodes": None,
        "elements": None,
    }
    for key, attr in (("nodes", "Nodes"), ("elements", "Elements")):
        try:
            stats[key] = clean(getattr(mesh, attr))
        except Exception as exc:
            stats[key] = "ERR " + repr(exc)
    RES["mesh"] = stats
    RES["mesh_element_size_mm"] = actual
    RES["mesh_element_size_requested_mm"] = requested
    RES["mesh_element_size_readback"] = clean(raw)
    RES["mesh_use_adaptive_sizing_readback"] = clean(adaptive)
    RES["mesh_nodes"] = stats["nodes"]
    RES["mesh_elements"] = stats["elements"]
    return stats


def solve_all():
    started = time.time()
    model.Solve(True)
    driver = "model.Solve(True)"
    pending = []
    for kind in KINDS:
        analysis = ANALYSES[kind]
        if (
            state_of(analysis) != "Solved"
            or state_of(analysis.Solution) != "Solved"
        ):
            pending.append(kind)
    if pending:
        for kind in KINDS:
            analysis = ANALYSES[kind]
            if (
                state_of(analysis) != "Solved"
                or state_of(analysis.Solution) != "Solved"
            ):
                try:
                    analysis.Solution.Solve(True)
                except Exception as exc:
                    RES.setdefault("solution_solve_errors", []).append(
                        kind + ": " + repr(exc)
                    )
        driver = "model.Solve(True)+per-analysis Solution.Solve(True)"
    for kind in KINDS:
        require_solved(ANALYSES[kind], kind + " analysis")
        require_solved(ANALYSES[kind].Solution, kind + " solution")
    RES["solve_driver"] = driver
    RES["solve_wall_seconds"] = str(round(time.time() - started, 3))


def copy_solver_log(analysis, filename):
    try:
        folder = clean(analysis.SolverFilesDirectory)
        source = os.path.join(folder, "solve.out")
        if not os.path.isfile(source):
            RES["solve_out_missing_" + filename] = source
            return
        fh = open(source, "rb")
        try:
            payload = fh.read()
        finally:
            fh.close()
        target = os.path.join(RD, filename)
        out = open(target, "wb")
        try:
            out.write(payload)
        finally:
            out.close()
        RES["solve_out_bytes_" + filename] = len(payload)
    except Exception as exc:
        RES["solve_out_copy_error_" + filename] = repr(exc)


_NUMBER_RE = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"


def extract_modal_frequencies(text):
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if "*** FREQUENCIES FROM" not in line:
            continue
        cursor = index + 1
        while cursor < len(lines) and not re.search(
            r"\bMODE\s+FREQUENCY\b", lines[cursor]
        ):
            if (
                cursor > index + 1
                and lines[cursor].strip()
                and "FREQUENCY" in lines[cursor]
            ):
                break
            cursor += 1
        if cursor >= len(lines) or "MODE" not in lines[cursor]:
            continue
        cursor += 1
        values = []
        while cursor < len(lines):
            row = lines[cursor].strip()
            cursor += 1
            if not row:
                if values:
                    break
                continue
            match = re.match(
                r"^(\d+)\s+(" + _NUMBER_RE + r")$", row
            )
            if match is None:
                break
            values.append(float(match.group(2)))
        if values:
            return values
    return []


def read_modal_frequencies(analysis):
    result = {"frequencies_hz": [], "source": "", "error": None}
    try:
        folder = clean(analysis.SolverFilesDirectory)
        source = os.path.join(folder, "solve.out")
        text = None
        if os.path.isfile(source):
            fh = open(source, "rb")
            try:
                payload = fh.read()
            finally:
                fh.close()
            text = payload.decode("utf-8", "replace")
            result["source"] = "solver_solve_out"
        else:
            fallback = os.path.join(RD, "solve_out_modal.txt")
            if os.path.isfile(fallback):
                fh = open(fallback, "rb")
                try:
                    payload = fh.read()
                finally:
                    fh.close()
                text = payload.decode("utf-8", "replace")
                result["source"] = "round_solve_out_modal_txt"
        if text is None:
            result["error"] = "modal solve.out not found"
            return result
        values = extract_modal_frequencies(text)
        result["frequencies_hz"] = values
        if not values:
            result["error"] = "modal FREQUENCIES FROM table not found in solve.out"
    except Exception as exc:
        result["error"] = repr(exc)
    return result


def write_state_keys(prefix, aliases, analysis):
    analysis_state = state_of(analysis)
    solution_state = state_of(analysis.Solution)
    RES[prefix + "_analysis_state"] = analysis_state
    RES[prefix + "_solution_state"] = solution_state
    for alias in aliases:
        RES[alias + "_analysis_state"] = analysis_state
        RES[alias + "_solution_state"] = solution_state
    return analysis_state, solution_state


def read_static_results():
    analysis = ANALYSES["static_structural"]
    write_state_keys("static", ["static_structural"], analysis)
    deformation = DATA["static_deformation"]
    stress = DATA["static_stress"]
    reaction = DATA["static_reaction"]
    require_solved(deformation, "Static TotalDeformation")
    require_solved(stress, "Static EquivalentStress")
    require_solved(reaction, "Static ForceReaction")
    RES["static_total_deformation_maximum"] = require_metric(
        deformation, "Maximum", "Static TotalDeformation"
    )
    RES["static_total_deformation_minimum"] = require_metric(
        deformation, "Minimum", "Static TotalDeformation"
    )
    RES["static_equivalent_stress_maximum"] = require_metric(
        stress, "Maximum", "Static EquivalentStress"
    )
    RES["static_equivalent_stress_minimum"] = require_metric(
        stress, "Minimum", "Static EquivalentStress"
    )
    for attr, suffix in (
        ("Total", "total"),
        ("XAxis", "x_axis"),
        ("YAxis", "y_axis"),
        ("ZAxis", "z_axis"),
    ):
        try:
            RES["static_reaction_" + suffix] = clean(getattr(reaction, attr))
        except Exception as exc:
            raise RuntimeError(
                "ForceReaction.%s readback failed: %r" % (attr, exc)
            )
    if not RES["static_reaction_total"]:
        raise RuntimeError("ForceReaction.Total is empty")
    RES["static_result_TotalDeformation_state"] = state_of(deformation)
    RES["static_result_TotalDeformation_maximum"] = RES[
        "static_total_deformation_maximum"
    ]
    RES["static_result_TotalDeformation_minimum"] = RES[
        "static_total_deformation_minimum"
    ]
    RES["static_result_EquivalentStress_state"] = state_of(stress)
    RES["static_result_EquivalentStress_maximum"] = RES[
        "static_equivalent_stress_maximum"
    ]
    RES["static_result_EquivalentStress_minimum"] = RES[
        "static_equivalent_stress_minimum"
    ]
    RES["static_result_ForceReaction_state"] = state_of(reaction)
    RES["static_result_ForceReaction_total"] = RES["static_reaction_total"]


def read_steady_results():
    analysis = ANALYSES["steady_thermal"]
    write_state_keys("steady", ["steady_thermal"], analysis)
    result = DATA["steady_temperature"]
    require_solved(result, "Steady TemperatureResult")
    max_t = require_metric(result, "Maximum", "Steady TemperatureResult")
    min_t = require_metric(result, "Minimum", "Steady TemperatureResult")
    avg_t = require_metric(result, "Average", "Steady TemperatureResult")
    RES["steady_temperature_maximum"] = max_t
    RES["steady_temperature_minimum"] = min_t
    RES["steady_temperature_average"] = avg_t
    RES["steady_result_TemperatureResult_state"] = state_of(result)
    RES["steady_result_TemperatureResult_maximum"] = max_t
    RES["steady_result_TemperatureResult_minimum"] = min_t
    RES["steady_result_TemperatureResult_average"] = avg_t
    RES["steady_temperature_is_solved"] = clean(
        getattr(result, "IsSolved", "")
    )


def read_transient_results():
    analysis = ANALYSES["transient_thermal"]
    write_state_keys("transient", ["transient_thermal"], analysis)
    result = DATA["transient_temperature"]
    require_solved(result, "Transient TemperatureResult")
    max_t = require_metric(result, "Maximum", "Transient TemperatureResult")
    min_t = require_metric(result, "Minimum", "Transient TemperatureResult")
    avg_t = require_metric(result, "Average", "Transient TemperatureResult")
    RES["transient_temperature_maximum"] = max_t
    RES["transient_temperature_minimum"] = min_t
    RES["transient_temperature_average"] = avg_t
    RES["transient_temperature_maximum_over_time"] = optional_metric(
        result, "MaximumOfMaximumOverTime"
    )
    RES["transient_temperature_minimum_over_time"] = optional_metric(
        result, "MinimumOfMinimumOverTime"
    )
    RES["transient_result_TemperatureResult_state"] = state_of(result)
    RES["transient_result_TemperatureResult_maximum"] = max_t
    RES["transient_result_TemperatureResult_minimum"] = min_t
    RES["transient_result_TemperatureResult_average"] = avg_t
    RES["transient_temperature_is_solved"] = clean(
        getattr(result, "IsSolved", "")
    )
    setup = RES["transient_setup"]
    time_settings = setup["time_settings"]
    init = setup["initial_temperature"]
    RES["transient_step_end_time_requested_s"] = float(END_TIME_S)
    RES["transient_time_step_requested_s"] = float(TIME_STEP_S)
    RES["transient_initial_temperature_requested_C"] = float(
        INITIAL_TEMPERATURE_C
    )
    RES["transient_step_end_time_readback"] = time_settings.get("StepEndTime")
    RES["transient_time_step_readback"] = time_settings.get("TimeStep")
    RES["transient_initial_time_step_readback"] = time_settings.get(
        "InitialTimeStep"
    )
    RES["transient_maximum_time_step_readback"] = time_settings.get(
        "MaximumTimeStep"
    )
    RES["transient_minimum_time_step_readback"] = time_settings.get(
        "MinimumTimeStep"
    )
    RES["transient_initial_temperature_readback"] = init.get("readback")
    RES["transient_initial_temperature_verified"] = bool(
        init.get("verified", False)
    )


def read_modal_results():
    analysis = ANALYSES["modal"]
    write_state_keys("modal", [], analysis)
    settings = analysis.AnalysisSettings
    RES["modal_maximum_modes_requested"] = int(MAXIMUM_MODES)
    RES["modal_maximum_modes_read"] = clean(settings.MaximumModesToFind)
    if int(settings.MaximumModesToFind) != int(MAXIMUM_MODES):
        raise RuntimeError(
            "modal MaximumModesToFind readback mismatch: requested %s got %s"
            % (MAXIMUM_MODES, settings.MaximumModesToFind)
        )
    freq = read_modal_frequencies(analysis)
    values = freq.get("frequencies_hz", [])
    RES["modal_frequencies_hz"] = values
    RES["modal_frequency_count"] = len(values)
    RES["modal_first_frequency_Hz"] = values[0] if values else None
    RES["modal_max_frequency_Hz"] = max(values) if values else None
    RES["modal_frequency_source"] = freq.get("source")
    RES["modal_frequency_readback_error"] = freq.get("error")
    if not values or any(
        not isinstance(item, (int, float)) or item != item or item <= 0.0
        for item in values
    ):
        raise RuntimeError(
            "modal shared-model analysis produced no valid frequencies: %r (error=%r)"
            % (values, freq.get("error"))
        )


def main():
    global model, ANALYSES
    model = ExtAPI.DataModel.Project.Model
    RES["schema_version"] = "1.0"
    RES["solver"] = "ANSYS Mechanical via Workbench"
    RES["generator"] = "shared_model"
    RES["result_prefix"] = RESULT_PREFIX
    RES["template_name"] = TEMPLATE_NAME
    RES["kinds"] = list(KINDS)
    RES["expected_analysis_count"] = len(KINDS)
    mlog(
        "----- shared_model setup start template=%s kinds=%s -----"
        % (TEMPLATE_NAME, KINDS)
    )

    bodies = configure_geometry(model)
    if MATERIAL_ENABLED:
        RES["material"] = apply_material_override(model, bodies)
    else:
        RES["material"] = default_material_record(model, bodies)
    RES["material_mode"] = RES["material"]["mode"]
    RES["active_material_names"] = RES["material"].get(
        "active_material_names"
    )

    analyses = ensure_analyses(model)
    check_no_transfer(analyses)

    selection_enum = SelectionTypeEnum.GeometryEntities
    if STATIC_ENABLED:
        configure_static(analyses["static_structural"], bodies, selection_enum)
    if STEADY_ENABLED:
        configure_steady_thermal(
            analyses["steady_thermal"], bodies, selection_enum
        )
    if TRANSIENT_ENABLED:
        configure_transient_thermal(
            analyses["transient_thermal"], bodies, selection_enum
        )
    if MODAL_ENABLED:
        configure_modal(analyses["modal"])

    do_mesh(model)
    solve_all()
    check_no_transfer(ANALYSES)

    for kind in KINDS:
        copy_solver_log(ANALYSES[kind], "solve_out_%s.txt" % (kind,))
    if STATIC_ENABLED:
        read_static_results()
    if STEADY_ENABLED:
        read_steady_results()
    if TRANSIENT_ENABLED:
        read_transient_results()
    if MODAL_ENABLED:
        read_modal_results()

    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- shared_model setup OK -----")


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

_READBACK_TEMPLATE = r'''"""CAE-AUTO generated shared_model readback (IronPython 2.7)."""
import json
import os
import re

RD = os.path.normpath(r"@ROUND_DIR@")
EXPECTED_KINDS = @EXPECTED_KINDS@
EXPECTED_ANALYSIS_COUNT = @EXPECTED_ANALYSIS_COUNT@
EXPECTED_TEMPLATE_NAME = @EXPECTED_TEMPLATE_NAME@
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
EXPECTED_FIXED_FACE_IDS = @EXPECTED_FIXED_FACE_IDS@
EXPECTED_STATIC_SIGNATURE = @EXPECTED_STATIC_SIGNATURE@
EXPECTED_THERMAL_SIGNATURE = @EXPECTED_THERMAL_SIGNATURE@
EXPECTED_ELEMENT_SIZE_MM = @EXPECTED_ELEMENT_SIZE_MM@
EXPECTED_MATERIAL_MODE = @EXPECTED_MATERIAL_MODE@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_FIELDS = @MATERIAL_FIELDS@
MATERIAL_EXPECTED = @MATERIAL_EXPECTED@
EXPECTED_TRANSIENT_END_TIME_S = @EXPECTED_TRANSIENT_END_TIME_S@
EXPECTED_TRANSIENT_TIME_STEP_S = @EXPECTED_TRANSIENT_TIME_STEP_S@
EXPECTED_TRANSIENT_INITIAL_TEMPERATURE_C = @EXPECTED_TRANSIENT_INITIAL_TEMPERATURE_C@
EXPECTED_MODAL_MAXIMUM_MODES = @EXPECTED_MODAL_MAXIMUM_MODES@
RESULT_PREFIX = @RESULT_PREFIX@

KIND_PREFIX = {
    "static_structural": "static",
    "steady_thermal": "steady",
    "transient_thermal": "transient",
    "modal": "modal",
}
KIND_ALIASES = {
    "static_structural": ["static_structural"],
    "steady_thermal": ["steady_thermal"],
    "transient_thermal": ["transient_thermal"],
    "modal": [],
}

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
_QUANTITY_RE = re.compile(
    r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$"
)
_LENGTH_RE = re.compile(
    r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$"
)


def clean(value):
    try:
        text = unicode(value)
    except Exception:
        try:
            text = str(value)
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
        fh.write(
            json.dumps(data, ensure_ascii=True, sort_keys=True, indent=2).encode(
                "utf-8"
            )
        )
    finally:
        fh.close()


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


def parse_length_mm(raw):
    text = clean(raw)
    match = _LENGTH_RE.match(text)
    if not match:
        raise RuntimeError("cannot parse mesh.ElementSize readback: %r" % (text,))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise RuntimeError("non-finite mesh.ElementSize readback: %r" % (text,))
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
        raise RuntimeError(
            "unsupported mesh.ElementSize unit %r in %r" % (unit, text)
        )
    return value * factors[unit]


def field_readback(field):
    try:
        return clean(field.Output.ToString())
    except Exception as exc:
        return "ERR " + repr(exc)


def classify_analysis(analysis):
    physics = clean(getattr(analysis, "PhysicsType", "")).lower()
    localized = clean(getattr(analysis, "LocalizedAnalysisType", "")).lower()
    analysis_type = clean(getattr(analysis, "AnalysisType", "")).lower()
    class_kind = kind_of(analysis).lower()
    name = clean(getattr(analysis, "Name", "")).lower()
    text = " | ".join([physics, localized, analysis_type, class_kind, name])
    if "modal" in text:
        return "modal"
    if (
        physics == "thermal"
        or (not physics and "thermal" in localized)
        or "thermal" in class_kind
        or "thermal" in analysis_type
    ):
        if "transient" in text:
            return "transient_thermal"
        return "steady_thermal"
    if (
        physics == "mechanical"
        or physics == "structural"
        or "structural" in localized
        or "structural" in class_kind
    ):
        if "transient" in text:
            return "unknown"
        return "static_structural"
    if "transient thermal" in text:
        return "transient_thermal"
    if "steady" in text and "thermal" in text:
        return "steady_thermal"
    if "static structural" in text:
        return "static_structural"
    return "unknown"


def inventory_row(analysis):
    return {
        "name": clean(getattr(analysis, "Name", "")),
        "kind": classify_analysis(analysis),
        "type": clean(getattr(analysis, "AnalysisType", "")),
        "physics": clean(getattr(analysis, "PhysicsType", "")),
        "localized": clean(getattr(analysis, "LocalizedAnalysisType", "")),
        "analysis_kind": kind_of(analysis),
        "state": state_of(analysis),
        "solution_state": state_of(analysis.Solution),
    }


def _walk_children(obj, depth):
    rows = []
    try:
        children = list(obj.Children)
    except Exception:
        return rows
    for child in children:
        rows.append(child)
        if depth > 0:
            rows.extend(_walk_children(child, depth - 1))
    return rows


def collect_transfer_artifacts(analyses):
    artifacts = []
    for kind in sorted(analyses.keys()):
        analysis = analyses[kind]
        for child in _walk_children(analysis, 2):
            ckind = kind_of(child)
            cname = clean(getattr(child, "Name", ""))
            lower = (ckind + " " + cname).lower()
            if "imported" in lower:
                artifacts.append({
                    "analysis_kind": kind,
                    "kind": ckind,
                    "name": cname,
                    "state": state_of(child),
                })
    return artifacts


def modal_link_probe(analyses):
    record = {
        "initial_condition_found": False,
        "prestress_link": "None",
        "links": {},
        "unexpected_links": [],
    }
    if "modal" not in analyses:
        return record
    analysis = analyses["modal"]
    conditions = []
    for child in analysis.Children:
        ck = kind_of(child)
        if ck == "InitialCondition":
            conditions.append(child)
        elif ck == "InitialConditions":
            for sub in child.Children:
                if kind_of(sub) == "InitialCondition":
                    conditions.append(sub)
    for condition in conditions:
        record["initial_condition_found"] = True
        for attr in (
            "PreStressEnvironmentModalIC",
            "ModalEnvironmentPSDIC",
            "ModalEnvironmentTransientMSUPIC",
            "ModalEnvironmentHarmonicIC",
            "ModalEnvironmentBaseExcitedIC",
            "ModalEnvironmentRandomIC",
        ):
            try:
                linked = getattr(condition, attr)
            except Exception:
                continue
            if linked is not None:
                value = clean(getattr(linked, "Name", linked))
                record["links"][attr] = value
                record["unexpected_links"].append(attr + "=" + value)
                if attr == "PreStressEnvironmentModalIC":
                    record["prestress_link"] = value
    return record


def read_material_values(material):
    out = {}
    try:
        d = material.GetAsDictionary()
    except Exception as exc:
        return {"dictionary_error": repr(exc)}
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
        elif skey == "Isotropic Elasticity":
            try:
                out["youngs_modulus_unit"] = clean(entry["Young's Modulus"][0])
                out["youngs_modulus_values"] = [
                    float(v) for v in entry["Young's Modulus"][1]
                ]
                out["youngs_modulus_Pa"] = out["youngs_modulus_values"][0]
                out["poisson_ratio"] = float(entry["Poisson's Ratio"][1][0])
            except Exception as exc:
                out["elasticity_parse_error"] = repr(exc)
        elif skey == "Isotropic Thermal Conductivity":
            try:
                out["thermal_conductivity_unit"] = clean(
                    entry["Thermal Conductivity"][0]
                )
                out["thermal_conductivity_values"] = [
                    float(v) for v in entry["Thermal Conductivity"][1]
                ]
                out["thermal_conductivity_W_mK"] = out[
                    "thermal_conductivity_values"
                ][0]
                out["thermal_conductivity_table_temperature_raw"] = [
                    float(v) for v in entry["Temperature"][1]
                ]
            except Exception as exc:
                out["thermal_conductivity_parse_error"] = repr(exc)
        elif skey == "Specific Heat Constant Pressure":
            try:
                out["specific_heat_unit"] = clean(entry["Specific Heat"][0])
                out["specific_heat_values"] = [
                    float(v) for v in entry["Specific Heat"][1]
                ]
                out["specific_heat_J_kgK"] = out["specific_heat_values"][0]
            except Exception as exc:
                out["specific_heat_parse_error"] = repr(exc)
        elif (
            "Secant Coefficient of Thermal Expansion" in skey
            or "Thermal Expansion" in skey
        ):
            try:
                sub = entry["Coefficient of Thermal Expansion"]
                out["cte_key"] = skey
                out["cte_unit"] = clean(sub[0])
                out["cte_per_K"] = float(sub[1][0])
                if "Temperature" in entry:
                    out["cte_table_temperature_raw"] = [
                        float(v) for v in entry["Temperature"][1]
                    ]
            except Exception as exc:
                out["cte_parse_error"] = repr(exc)
    return out


def material_record(mat):
    rec = {"name": clean(mat.Name)}
    rec.update(read_material_values(mat))
    return rec


def _close(actual, expected, rel=1e-9, abs_tol=1e-12):
    return abs(float(actual) - float(expected)) <= max(
        abs_tol, rel * max(abs(float(actual)), abs(float(expected)))
    )


def _rb_unit_ok(unit_text, allowed):
    return clean(unit_text).lower().replace(" ", "") in allowed


_RB_DENSITY_UNITS = ("kgm^-3", "kg/m^3")
_RB_K_UNITS = ("wm^-1k^-1", "wm^-1c^-1", "w/(m*k)", "w/(m*c)")
_RB_CP_UNITS = ("jkg^-1k^-1", "jkg^-1c^-1", "j/(kg*k)", "j/(kg*c)")


def time_matches(raw, expected_s):
    try:
        value, unit = parse_quantity(raw)
    except Exception:
        return False
    if unit not in ("s", "sec", "secs", "second", "seconds"):
        return False
    return abs(value - float(expected_s)) <= max(
        1e-12, 1e-9 * abs(float(expected_s))
    )


def find_initial_temperature(analysis):
    candidates = []
    for child in _walk_children(analysis, 2):
        ck = kind_of(child).lower()
        if ("initialtemperature" in ck) or ("initialcondition" in ck):
            candidates.append(("child:" + kind_of(child), child))
    candidates.append(("analysis_settings", analysis.AnalysisSettings))
    candidates.append(("analysis", analysis))
    attempts = []
    for label, obj in candidates:
        for attr in (
            "Magnitude",
            "InitialTemperatureValue",
            "Temperature",
            "InitialTemperature",
            "Value",
        ):
            try:
                if not hasattr(obj, attr):
                    continue
                value = getattr(obj, attr)
                if value is None:
                    continue
                output = getattr(value, "Output", None)
                if output is not None:
                    raw = field_readback(value)
                else:
                    raw = clean(value)
                attempts.append(label + "." + attr + "=" + raw)
                number, unit = parse_quantity(raw)
                if unit.startswith("k"):
                    celsius = number - 273.15
                elif unit.startswith("c") or unit.startswith("degc"):
                    celsius = number
                elif not unit:
                    celsius = number
                else:
                    raise RuntimeError("unexpected temperature unit %r" % unit)
                return {
                    "readback": raw,
                    "celsius": celsius,
                    "method": label,
                    "attribute": attr,
                    "attempts": attempts,
                }
            except Exception as exc:
                attempts.append(label + "." + attr + " error=" + repr(exc))
    return {
        "readback": None,
        "celsius": None,
        "error": "initial temperature not found",
        "attempts": attempts,
    }


_NUMBER_RE = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"


def extract_modal_frequencies(text):
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if "*** FREQUENCIES FROM" not in line:
            continue
        cursor = index + 1
        while cursor < len(lines) and not re.search(
            r"\bMODE\s+FREQUENCY\b", lines[cursor]
        ):
            if (
                cursor > index + 1
                and lines[cursor].strip()
                and "FREQUENCY" in lines[cursor]
            ):
                break
            cursor += 1
        if cursor >= len(lines) or "MODE" not in lines[cursor]:
            continue
        cursor += 1
        values = []
        while cursor < len(lines):
            row = lines[cursor].strip()
            cursor += 1
            if not row:
                if values:
                    break
                continue
            match = re.match(r"^(\d+)\s+(" + _NUMBER_RE + r")$", row)
            if match is None:
                break
            values.append(float(match.group(2)))
        if values:
            return values
    return []


def read_modal_frequencies(analysis):
    result = {"frequencies_hz": [], "source": "", "error": None}
    try:
        folder = clean(analysis.SolverFilesDirectory)
        source = os.path.join(folder, "solve.out")
        text = None
        if os.path.isfile(source):
            fh = open(source, "rb")
            try:
                payload = fh.read()
            finally:
                fh.close()
            text = payload.decode("utf-8", "replace")
            result["source"] = "solver_solve_out"
        else:
            fallback = os.path.join(RD, "solve_out_modal.txt")
            if os.path.isfile(fallback):
                fh = open(fallback, "rb")
                try:
                    payload = fh.read()
                finally:
                    fh.close()
                text = payload.decode("utf-8", "replace")
                result["source"] = "round_solve_out_modal_txt"
        if text is None:
            result["error"] = "modal solve.out not found"
            return result
        values = extract_modal_frequencies(text)
        result["frequencies_hz"] = values
        if not values:
            result["error"] = "modal FREQUENCIES FROM table not found in solve.out"
    except Exception as exc:
        result["error"] = repr(exc)
    return result


def scan_transient_load_fields(analysis):
    tables = {}
    for child in analysis.Children:
        ck = kind_of(child)
        if ck not in (
            "Temperature",
            "HeatFlow",
            "InternalHeatGeneration",
            "Convection",
        ):
            continue
        entry = {
            "kind": ck,
            "name": clean(getattr(child, "Name", "")),
            "state": state_of(child),
            "fields": {},
        }
        if ck == "Convection":
            field_names = ["FilmCoefficient", "AmbientTemperature"]
        else:
            field_names = ["Magnitude"]
        for fname in field_names:
            try:
                field = getattr(child, fname)
                if field is None:
                    continue
                inputs = list(field.Inputs)
                if len(inputs) != 1:
                    continue
                times = [clean(item) for item in list(inputs[0].DiscreteValues)]
                values = [
                    clean(item)
                    for item in list(field.Output.DiscreteValues)
                ]
                entry["fields"][fname] = {
                    "times": times,
                    "values": values,
                    "unit": clean(getattr(field.Output, "Unit", "")),
                }
            except Exception as exc:
                entry["fields"][fname] = {"error": repr(exc)}
        tables[ck] = entry
    return tables


def require_metric(obj, attr, label):
    try:
        text = clean(getattr(obj, attr))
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
        return clean(value)
    except Exception as exc:
        return "ERR " + repr(exc)


def _location_ids(obj):
    try:
        location = getattr(obj, "Location", None)
        if location is None:
            return None
        return sorted(int(x) for x in location.Ids)
    except Exception:
        return None


def _kind_location_rows(children, predicate):
    rows = []
    for child in children:
        kind = kind_of(child)
        if predicate(kind, child):
            rows.append({
                "kind": kind,
                "name": clean(getattr(child, "Name", "")),
                "location_ids": _location_ids(child),
            })
    return rows


def _single_ids_or_none(rows):
    if not rows:
        return []
    return [row.get("location_ids") for row in rows]


def history_record_matches(expected, actual):
    try:
        expected_times = list(expected.get("times") or [])
        expected_values = list(expected.get("values") or [])
        actual_times = list(actual.get("times") or [])
        actual_values = list(actual.get("values") or [])
        if len(expected_times) != len(actual_times):
            return False
        if len(expected_values) != len(actual_values):
            return False
        if not expected_times:
            return False
        for index in range(len(expected_times)):
            expected_time, expected_time_unit = parse_quantity(expected_times[index])
            actual_time, actual_time_unit = parse_quantity(actual_times[index])
            if expected_time_unit not in ("s", "sec", "secs", "second", "seconds"):
                return False
            if actual_time_unit not in ("s", "sec", "secs", "second", "seconds"):
                return False
            if abs(expected_time - actual_time) > max(
                1e-12, 1e-9 * abs(expected_time)
            ):
                return False
            expected_value, expected_unit = parse_quantity(expected_values[index])
            actual_value, actual_unit = parse_quantity(actual_values[index])
            if expected_unit != actual_unit:
                return False
            if abs(expected_value - actual_value) > max(
                1e-9, 1e-9 * abs(expected_value)
            ):
                return False
        return True
    except Exception:
        return False


def main():
    model = ExtAPI.DataModel.Project.Model
    OUT["schema_version"] = "1.0"
    OUT["solver"] = "ANSYS Mechanical via Workbench"
    OUT["generator"] = "shared_model"
    OUT["result_prefix"] = RESULT_PREFIX
    OUT["expected_template_name"] = EXPECTED_TEMPLATE_NAME
    checks = {}

    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    inventory = []
    classified = {}
    for analysis in analyses:
        kind = classify_analysis(analysis)
        inventory.append(inventory_row(analysis))
        if kind in classified:
            raise RuntimeError(
                "duplicate analysis kind %r after update; inventory=%r"
                % (kind, inventory)
            )
        classified[kind] = analysis
    OUT["analyses_inventory"] = inventory
    OUT["analysis_count"] = len(analyses)

    expected_kinds = EXPECTED_KINDS
    if expected_kinds is None:
        expected_kinds = sorted(classified.keys())
        OUT["expected_analysis_count"] = len(analyses)
    else:
        OUT["expected_analysis_count"] = EXPECTED_ANALYSIS_COUNT
        if EXPECTED_ANALYSIS_COUNT is not None and len(analyses) != int(
            EXPECTED_ANALYSIS_COUNT
        ):
            raise RuntimeError(
                "expected %d analyses after update, got %d (inventory=%r)"
                % (int(EXPECTED_ANALYSIS_COUNT), len(analyses), inventory)
            )
    if len(analyses) != len(expected_kinds):
        raise RuntimeError(
            "analysis count mismatch after update: expected kinds %r got %d"
            % (expected_kinds, len(analyses))
        )
    for kind in expected_kinds:
        if kind not in classified:
            raise RuntimeError(
                "missing expected analysis %r after update; inventory=%r"
                % (kind, inventory)
            )
    for kind in classified.keys():
        if kind not in expected_kinds:
            raise RuntimeError(
                "unexpected extra analysis kind %r after update" % (kind,)
            )
    OUT["analysis_kinds"] = sorted(classified.keys())
    checks["analysis_count_matches"] = len(analyses) == len(expected_kinds)

    for kind in expected_kinds:
        analysis = classified[kind]
        analysis_state = state_of(analysis)
        solution_state = state_of(analysis.Solution)
        prefix = KIND_PREFIX[kind]
        OUT[prefix + "_analysis_state"] = analysis_state
        OUT[prefix + "_solution_state"] = solution_state
        for alias in KIND_ALIASES.get(kind, []):
            OUT[alias + "_analysis_state"] = analysis_state
            OUT[alias + "_solution_state"] = solution_state
        checks[kind + "_analysis_solved"] = analysis_state == "Solved"
        checks[kind + "_solution_solved"] = solution_state == "Solved"

    artifacts = collect_transfer_artifacts(classified)
    probe = modal_link_probe(classified)
    OUT["transfer_artifacts"] = artifacts
    OUT["imported_loads"] = [
        item
        for item in artifacts
        if "imported" in clean(item.get("kind", "")).lower()
    ]
    OUT["modal_initial_condition"] = probe
    OUT["modal_prestress_link"] = probe["prestress_link"]
    OUT["result_transfer_detected"] = bool(
        artifacts or probe["unexpected_links"]
    )
    checks["no_transfer_artifacts"] = len(artifacts) == 0
    checks["no_modal_result_transfer_links"] = (
        len(probe["unexpected_links"]) == 0
    )

    if "static_structural" in classified:
        solution = classified["static_structural"].Solution
        found = {}
        for child in list(solution.Children):
            ck = kind_of(child)
            if ck in (
                "TotalDeformation",
                "EquivalentStress",
                "ForceReaction",
            ) and ck not in found:
                found[ck] = child
        for ck in ("TotalDeformation", "EquivalentStress", "ForceReaction"):
            if ck not in found:
                raise RuntimeError(
                    "static result %s missing after update" % ck
                )
            child = found[ck]
            OUT["static_result_" + ck + "_state"] = state_of(child)
            if state_of(child) != "Solved":
                raise RuntimeError(
                    "static result %s state after update is %r, expected Solved"
                    % (ck, state_of(child))
                )
        deformation = found["TotalDeformation"]
        stress = found["EquivalentStress"]
        reaction = found["ForceReaction"]
        OUT["static_total_deformation_maximum"] = require_metric(
            deformation, "Maximum", "Static TotalDeformation"
        )
        OUT["static_total_deformation_minimum"] = require_metric(
            deformation, "Minimum", "Static TotalDeformation"
        )
        OUT["static_equivalent_stress_maximum"] = require_metric(
            stress, "Maximum", "Static EquivalentStress"
        )
        OUT["static_equivalent_stress_minimum"] = require_metric(
            stress, "Minimum", "Static EquivalentStress"
        )
        for attr, suffix in (
            ("Total", "total"),
            ("XAxis", "x_axis"),
            ("YAxis", "y_axis"),
            ("ZAxis", "z_axis"),
        ):
            OUT["static_reaction_" + suffix] = require_metric(
                reaction, attr, "Static ForceReaction"
            )
        OUT["static_result_TotalDeformation_maximum"] = OUT[
            "static_total_deformation_maximum"
        ]
        OUT["static_result_TotalDeformation_minimum"] = OUT[
            "static_total_deformation_minimum"
        ]
        OUT["static_result_EquivalentStress_maximum"] = OUT[
            "static_equivalent_stress_maximum"
        ]
        OUT["static_result_EquivalentStress_minimum"] = OUT[
            "static_equivalent_stress_minimum"
        ]
        OUT["static_result_ForceReaction_total"] = OUT[
            "static_reaction_total"
        ]

    if "steady_thermal" in classified:
        analysis = classified["steady_thermal"]
        temperature_results = [
            child
            for child in list(analysis.Solution.Children)
            if kind_of(child) == "TemperatureResult"
        ]
        if not temperature_results:
            raise RuntimeError("steady TemperatureResult missing after update")
        result = temperature_results[0]
        OUT["steady_result_TemperatureResult_state"] = state_of(result)
        if state_of(result) != "Solved":
            raise RuntimeError(
                "steady TemperatureResult state after update is %r, expected Solved"
                % state_of(result)
            )
        OUT["steady_temperature_maximum"] = require_metric(
            result, "Maximum", "Steady TemperatureResult"
        )
        OUT["steady_temperature_minimum"] = require_metric(
            result, "Minimum", "Steady TemperatureResult"
        )
        OUT["steady_temperature_average"] = require_metric(
            result, "Average", "Steady TemperatureResult"
        )
        OUT["steady_result_TemperatureResult_maximum"] = OUT[
            "steady_temperature_maximum"
        ]
        OUT["steady_result_TemperatureResult_minimum"] = OUT[
            "steady_temperature_minimum"
        ]
        OUT["steady_result_TemperatureResult_average"] = OUT[
            "steady_temperature_average"
        ]
        OUT["steady_temperature_is_solved"] = clean(
            getattr(result, "IsSolved", "")
        )

    if "transient_thermal" in classified:
        analysis = classified["transient_thermal"]
        temperature_results = [
            child
            for child in list(analysis.Solution.Children)
            if kind_of(child) == "TemperatureResult"
        ]
        if not temperature_results:
            raise RuntimeError(
                "transient TemperatureResult missing after update"
            )
        result = temperature_results[0]
        OUT["transient_result_TemperatureResult_state"] = state_of(result)
        if state_of(result) != "Solved":
            raise RuntimeError(
                "transient TemperatureResult state after update is %r, expected Solved"
                % state_of(result)
            )
        OUT["transient_temperature_maximum"] = require_metric(
            result, "Maximum", "Transient TemperatureResult"
        )
        OUT["transient_temperature_minimum"] = require_metric(
            result, "Minimum", "Transient TemperatureResult"
        )
        OUT["transient_temperature_average"] = require_metric(
            result, "Average", "Transient TemperatureResult"
        )
        OUT["transient_temperature_maximum_over_time"] = optional_metric(
            result, "MaximumOfMaximumOverTime"
        )
        OUT["transient_temperature_minimum_over_time"] = optional_metric(
            result, "MinimumOfMinimumOverTime"
        )
        OUT["transient_result_TemperatureResult_maximum"] = OUT[
            "transient_temperature_maximum"
        ]
        OUT["transient_result_TemperatureResult_minimum"] = OUT[
            "transient_temperature_minimum"
        ]
        OUT["transient_result_TemperatureResult_average"] = OUT[
            "transient_temperature_average"
        ]
        OUT["transient_temperature_is_solved"] = clean(
            getattr(result, "IsSolved", "")
        )
        settings = analysis.AnalysisSettings
        settings_values = {}
        for prop in (
            "StepEndTime",
            "TimeStep",
            "InitialTimeStep",
            "MaximumTimeStep",
            "MinimumTimeStep",
            "AutomaticTimeStepping",
            "SolutionMethod",
            "StoreResultsAt",
        ):
            try:
                settings_values[prop] = clean(getattr(settings, prop))
            except Exception as exc:
                settings_values[prop] = "ERR " + repr(exc)
            OUT["transient_settings_" + prop] = settings_values[prop]
        OUT["transient_step_end_time_readback"] = settings_values.get(
            "StepEndTime"
        )
        OUT["transient_time_step_readback"] = settings_values.get("TimeStep")
        OUT["transient_initial_time_step_readback"] = settings_values.get(
            "InitialTimeStep"
        )
        OUT["transient_maximum_time_step_readback"] = settings_values.get(
            "MaximumTimeStep"
        )
        OUT["transient_minimum_time_step_readback"] = settings_values.get(
            "MinimumTimeStep"
        )
        if EXPECTED_TRANSIENT_END_TIME_S is not None:
            OUT["transient_step_end_time_requested_s"] = float(
                EXPECTED_TRANSIENT_END_TIME_S
            )
            checks["transient_step_end_time_matches_request"] = time_matches(
                OUT["transient_step_end_time_readback"],
                EXPECTED_TRANSIENT_END_TIME_S,
            )
        if EXPECTED_TRANSIENT_TIME_STEP_S is not None:
            OUT["transient_time_step_requested_s"] = float(
                EXPECTED_TRANSIENT_TIME_STEP_S
            )
            checks["transient_time_step_matches_request"] = time_matches(
                OUT["transient_time_step_readback"],
                EXPECTED_TRANSIENT_TIME_STEP_S,
            )
        init = find_initial_temperature(analysis)
        OUT["transient_initial_temperature_readback"] = init.get("readback")
        OUT["transient_initial_temperature_C_readback"] = init.get("celsius")
        OUT["transient_initial_temperature_probe"] = init
        init_verified = False
        if EXPECTED_TRANSIENT_INITIAL_TEMPERATURE_C is not None:
            actual_c = init.get("celsius")
            expected_c = float(EXPECTED_TRANSIENT_INITIAL_TEMPERATURE_C)
            OUT["transient_initial_temperature_requested_C"] = expected_c
            init_verified = (
                actual_c is not None
                and abs(float(actual_c) - expected_c)
                <= max(1e-9, 1e-9 * max(1.0, abs(expected_c)))
            )
            checks["transient_initial_temperature_matches_request"] = (
                init_verified
            )
        OUT["transient_initial_temperature_verified"] = bool(init_verified)
        history_tables = scan_transient_load_fields(analysis)
        OUT["transient_time_history_tables_json"] = json.dumps(
            history_tables,
            ensure_ascii=True,
            sort_keys=True,
        )
        expected_boundaries = (
            (SETUP_RESULTS.get("transient_setup") or {}).get("boundaries") or {}
        )
        history_expectations = (
            ("temperature_history", "Temperature", "Magnitude"),
            ("heat_flow_history", "HeatFlow", "Magnitude"),
            ("internal_heat_generation_history", "InternalHeatGeneration", "Magnitude"),
            ("film_coefficient_history", "Convection", "FilmCoefficient"),
            ("ambient_temperature_history", "Convection", "AmbientTemperature"),
        )
        for expected_key, table_kind, field_name in history_expectations:
            if expected_key not in expected_boundaries:
                continue
            expected_record = expected_boundaries.get(expected_key) or {}
            actual_entry = (
                (history_tables.get(table_kind) or {})
                .get("fields", {})
                .get(field_name, {})
            )
            OUT["history_probe_" + expected_key] = actual_entry
            checks["transient_" + expected_key + "_persisted"] = history_record_matches(
                expected_record, actual_entry
            )

    if "modal" in classified:
        analysis = classified["modal"]
        settings = analysis.AnalysisSettings
        OUT["modal_maximum_modes_read"] = clean(settings.MaximumModesToFind)
        if EXPECTED_MODAL_MAXIMUM_MODES is not None:
            try:
                parsed_modes = int(settings.MaximumModesToFind)
            except Exception:
                parsed_modes = None
            checks["modal_maximum_modes_matches_request"] = (
                parsed_modes == int(EXPECTED_MODAL_MAXIMUM_MODES)
            )
            OUT["modal_maximum_modes_requested"] = int(
                EXPECTED_MODAL_MAXIMUM_MODES
            )
        freq = read_modal_frequencies(analysis)
        values = freq.get("frequencies_hz", [])
        OUT["modal_frequencies_hz"] = values
        OUT["modal_frequency_count"] = len(values)
        OUT["modal_first_frequency_Hz"] = values[0] if values else None
        OUT["modal_max_frequency_Hz"] = max(values) if values else None
        OUT["modal_frequency_source"] = freq.get("source")
        OUT["modal_frequency_readback_error"] = freq.get("error")
        checks["modal_frequencies_present"] = bool(values) and all(
            isinstance(item, (int, float)) and item == item and item > 0.0
            for item in values
        )

    materials = list(
        model.Materials.GetChildren(DataModelObjectCategory.Material, True)
    )
    records = [material_record(mat) for mat in materials]
    bodies = list(
        model.Geometry.GetChildren(DataModelObjectCategory.Body, True)
    )
    if ACTIVE_BODY_INDICES is None:
        active_indices = list(range(len(bodies)))
    else:
        active_indices = [int(i) for i in ACTIVE_BODY_INDICES]
    active_names = sorted(
        set(
            [
                clean(bodies[i].Material)
                for i in active_indices
                if 0 <= i < len(bodies)
            ]
        )
    )
    selected_material = {}
    if len(active_names) == 1:
        for rec in records:
            if rec.get("name") == active_names[0]:
                selected_material = rec
                break
    if not selected_material and records:
        selected_material = records[0]
    OUT["materials"] = records
    OUT["material_count"] = len(records)
    OUT["active_material_names"] = active_names
    OUT["material"] = selected_material
    if EXPECTED_MATERIAL_MODE is not None:
        OUT["material_mode"] = EXPECTED_MATERIAL_MODE
    elif MATERIAL_ENABLED:
        OUT["material_mode"] = "modified_single_material_in_place"
    else:
        OUT["material_mode"] = "model_default_unmodified"
    checks["single_active_material"] = len(active_names) == 1 and any(
        rec.get("name") == active_names[0] for rec in records
    )
    if MATERIAL_ENABLED:
        if "density_kg_m3" in MATERIAL_FIELDS:
            checks["material_density_unit_supported"] = _rb_unit_ok(
                selected_material.get("density_unit"), _RB_DENSITY_UNITS
            )
        if "thermal_conductivity_W_mK" in MATERIAL_FIELDS:
            checks["material_k_unit_supported"] = _rb_unit_ok(
                selected_material.get("thermal_conductivity_unit"), _RB_K_UNITS
            )
        if "specific_heat_J_kgK" in MATERIAL_FIELDS:
            checks["material_cp_unit_supported"] = _rb_unit_ok(
                selected_material.get("specific_heat_unit"), _RB_CP_UNITS
            )
        for field in MATERIAL_FIELDS:
            expected = float(MATERIAL_EXPECTED[field])
            actual = selected_material.get(field)
            ok = False
            if actual is not None:
                try:
                    if field == "poisson_ratio":
                        ok = _close(
                            float(actual), expected, rel=0.0, abs_tol=1e-9
                        )
                    else:
                        ok = _close(float(actual), expected)
                except Exception:
                    ok = False
            checks["material_" + field + "_matches_request"] = ok
        for field, list_key in (
            ("density_kg_m3", "density_values"),
            ("thermal_conductivity_W_mK", "thermal_conductivity_values"),
            ("specific_heat_J_kgK", "specific_heat_values"),
        ):
            if field in MATERIAL_FIELDS:
                checks["material_" + list_key + "_single_point"] = (
                    len(selected_material.get(list_key, [])) == 1
                )
        OUT["material_alpha_present"] = "cte_per_K" in selected_material

    mesh = model.Mesh
    raw = mesh.ElementSize
    actual_size = parse_length_mm(raw)
    mesh_record = {
        "mesh_element_size_mm": actual_size,
        "mesh_element_size_readback": clean(raw),
        "mesh_use_adaptive_sizing_readback": clean(mesh.UseAdaptiveSizing),
        "nodes": None,
        "elements": None,
    }
    for key, attr in (("nodes", "Nodes"), ("elements", "Elements")):
        try:
            mesh_record[key] = clean(getattr(mesh, attr))
        except Exception as exc:
            mesh_record[key] = "ERR " + repr(exc)
    OUT["mesh"] = mesh_record
    OUT["mesh_element_size_mm"] = actual_size
    OUT["mesh_element_size_readback"] = clean(raw)
    OUT["mesh_use_adaptive_sizing_readback"] = clean(mesh.UseAdaptiveSizing)
    OUT["mesh_nodes"] = mesh_record["nodes"]
    OUT["mesh_elements"] = mesh_record["elements"]
    if EXPECTED_ELEMENT_SIZE_MM is not None:
        OUT["mesh_element_size_requested_mm"] = float(
            EXPECTED_ELEMENT_SIZE_MM
        )
        checks["mesh_element_size_matches_request"] = abs(
            actual_size - float(EXPECTED_ELEMENT_SIZE_MM)
        ) <= max(1e-9, 1e-6 * abs(float(EXPECTED_ELEMENT_SIZE_MM)))
    else:
        OUT["mesh_element_size_requested_mm"] = None
    checks["mesh_adaptive_disabled"] = (
        OUT["mesh_use_adaptive_sizing_readback"] == "False"
    )

    if EXPECTED_FIXED_FACE_IDS is not None:
        expected_faces = [int(x) for x in EXPECTED_FIXED_FACE_IDS]
        fixed_ok = True
        for kind in expected_kinds:
            if kind not in (
                "static_structural",
                "steady_thermal",
                "transient_thermal",
                "modal",
            ):
                continue
            analysis = classified.get(kind)
            if analysis is None:
                fixed_ok = False
                continue
            found_fixed = False
            for child in _walk_children(analysis, 1):
                if kind_of(child) == "FixedSupport":
                    try:
                        ids = [int(x) for x in child.Location.Ids]
                    except Exception:
                        ids = []
                    if ids == expected_faces:
                        found_fixed = True
            if kind in ("steady_thermal", "transient_thermal"):
                found_temp = False
                for child in _walk_children(analysis, 1):
                    if kind_of(child) == "Temperature":
                        try:
                            ids = [int(x) for x in child.Location.Ids]
                        except Exception:
                            ids = []
                        if ids == expected_faces:
                            found_temp = True
                if not found_temp:
                    fixed_ok = False
            elif not found_fixed:
                fixed_ok = False
        checks["fixed_face_bindings_match"] = fixed_ok

    boundary_snapshot = {}
    if EXPECTED_STATIC_SIGNATURE is not None and "static_structural" in classified:
        analysis = classified["static_structural"]
        children = list(_walk_children(analysis, 1))
        gravity_rows = _kind_location_rows(
            children,
            lambda kind, child: ("gravity" in kind.lower()) or ("acceleration" in kind.lower()),
        )
        force_rows = _kind_location_rows(
            children, lambda kind, child: kind.lower() == "force"
        )
        pressure_rows = _kind_location_rows(
            children, lambda kind, child: kind.lower() == "pressure"
        )
        boundary_snapshot["static_structural"] = {
            "gravity": gravity_rows,
            "forces": force_rows,
            "pressures": pressure_rows,
        }
        actual_force_ids = sorted(
            [row["location_ids"] for row in force_rows if row.get("location_ids") is not None]
        )
        actual_pressure_ids = sorted(
            [row["location_ids"] for row in pressure_rows if row.get("location_ids") is not None]
        )
        checks["static_gravity_binding_matches"] = (
            bool(gravity_rows) == bool(EXPECTED_STATIC_SIGNATURE.get("gravity"))
        )
        checks["static_force_bindings_match"] = (
            actual_force_ids
            == sorted(EXPECTED_STATIC_SIGNATURE.get("force_face_ids") or [])
        )
        checks["static_pressure_bindings_match"] = (
            actual_pressure_ids
            == sorted(EXPECTED_STATIC_SIGNATURE.get("pressure_face_ids") or [])
        )

    if EXPECTED_THERMAL_SIGNATURE is not None:
        for kind in expected_kinds:
            if kind not in ("steady_thermal", "transient_thermal"):
                continue
            analysis = classified.get(kind)
            if analysis is None:
                continue
            children = list(_walk_children(analysis, 1))
            temp_rows = _kind_location_rows(
                children, lambda ckind, child: ckind.lower() == "temperature"
            )
            heat_flow_rows = _kind_location_rows(
                children, lambda ckind, child: ckind.lower() == "heatflow"
            )
            body_power_rows = _kind_location_rows(
                children,
                lambda ckind, child: ("heatgeneration" in ckind.lower())
                or ("internalheat" in ckind.lower()),
            )
            convection_rows = _kind_location_rows(
                children, lambda ckind, child: ckind.lower() == "convection"
            )
            insulated_rows = _kind_location_rows(
                children,
                lambda ckind, child: "insulated" in ckind.lower(),
            )
            boundary_snapshot[kind] = {
                "temperature": temp_rows,
                "heat_flow": heat_flow_rows,
                "body_heat_generation": body_power_rows,
                "convection": convection_rows,
                "insulated": insulated_rows,
            }
            expected_temp = sorted(
                EXPECTED_THERMAL_SIGNATURE.get("temperature_face_ids") or []
            )
            expected_hf = sorted(
                EXPECTED_THERMAL_SIGNATURE.get("heat_flow_face_ids") or []
            )
            expected_conv = sorted(
                EXPECTED_THERMAL_SIGNATURE.get("convection_face_ids") or []
            )
            expected_ins = sorted(
                EXPECTED_THERMAL_SIGNATURE.get("insulated_face_ids") or []
            )
            checks[kind + "_temperature_bindings_match"] = (
                len(temp_rows) == 1
                and temp_rows[0].get("location_ids") == expected_temp
            )
            actual_hf = _single_ids_or_none(heat_flow_rows)
            checks[kind + "_heat_flow_bindings_match"] = (
                (actual_hf == [expected_hf]) if expected_hf else (len(actual_hf) == 0)
            )
            checks[kind + "_body_heat_generation_matches"] = (
                bool(body_power_rows)
                == bool(EXPECTED_THERMAL_SIGNATURE.get("body_power"))
            )
            actual_conv = _single_ids_or_none(convection_rows)
            checks[kind + "_convection_bindings_match"] = (
                (actual_conv == [expected_conv]) if expected_conv else (len(actual_conv) == 0)
            )
            actual_ins = _single_ids_or_none(insulated_rows)
            checks[kind + "_insulated_bindings_match"] = (
                (actual_ins == [expected_ins]) if expected_ins else (len(actual_ins) == 0)
            )

    OUT["boundary_snapshot"] = boundary_snapshot
    OUT["checks"] = checks
    failed = sorted([k for k in checks.keys() if not checks[k]])
    OUT["failed_checks"] = failed
    if failed:
        raise RuntimeError(
            "shared_model readback checks failed: " + ", ".join(failed)
        )


try:
    main()
    if OUT.get("result_transfer_detected"):
        OUT["readback_status"] = "FAIL"
        if not OUT.get("error"):
            OUT["error"] = "result-transfer artifacts/links detected in shared model"
    else:
        OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


_TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


def _iron_number(value: float) -> str:
    return repr(float(value))


def _iron_number_or_none(value: float | None) -> str:
    return "None" if value is None else repr(float(value))


def _python_literal(value: object) -> str:
    """Render a JSON-compatible value as an IronPython 2.7 literal."""

    if value is None:
        return "None"
    if isinstance(value, bool):
        return "True" if value else "False"
    if isinstance(value, (int, float)):
        return repr(float(value)) if isinstance(value, float) else str(int(value))
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_python_literal(item) for item in value) + "]"
    if isinstance(value, dict):
        return (
            "{"
            + ", ".join(
                json.dumps(str(key)) + ": " + _python_literal(item)
                for key, item in value.items()
            )
            + "}"
        )
    raise TypeError(f"unsupported literal type: {type(value)!r}")


def _history_lists(history: tuple[Any, ...]) -> tuple[list[float], list[float]]:
    return (
        [float(point.time_s) for point in history],
        [float(point.value) for point in history],
    )


def _render_template(
    template: str,
    replacements: dict[str, str],
    allowed_leftover: tuple[str, ...] = ("@ROUND_DIR@",),
) -> str:
    script = template
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(_TOKEN_PATTERN.findall(script)))
    unexpected = [token for token in leftover if token not in allowed_leftover]
    if unexpected:
        raise RuntimeError(f"渲染后仍残留未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 shared_model Mechanical 脚本不是 ASCII")
    return script


def render_shared_model_setup(
    setup: SharedModelSetup,
    *,
    mesh_options: MeshOptions | None = None,
) -> str:
    """Render the ASCII IronPython 2.7 setup script for the shared group."""

    setup.validate()
    kinds = list(setup.kinds)
    material = setup.material
    static = setup.static
    steady = setup.steady_thermal
    transient = setup.transient_thermal
    modal = setup.modal

    thermal_config = steady if steady is not None else transient
    if thermal_config is not None:
        temperature_C = float(thermal_config.temperature_C)
        heat_flow_enabled = thermal_config.heat_flow_W is not None
        heat_flow_face_ids = [int(x) for x in thermal_config.heat_flow_face_ids]
        heat_flow_W = (
            float(thermal_config.heat_flow_W)
            if thermal_config.heat_flow_W is not None
            else 0.0
        )
        body_power_enabled = thermal_config.body_heat_power_W is not None
        body_heat_power_W = (
            float(thermal_config.body_heat_power_W)
            if thermal_config.body_heat_power_W is not None
            else 0.0
        )
        body_volume_m3 = (
            float(thermal_config.body_volume_m3)
            if thermal_config.body_volume_m3 is not None
            else 0.0
        )
        heat_generation_W_m3 = (
            float(thermal_config.heat_generation_W_m3)
            if thermal_config.body_heat_power_W is not None
            else 0.0
        )
        convection_enabled = thermal_config.film_coefficient_W_m2K is not None
        convection_face_ids = [int(x) for x in thermal_config.convection_face_ids]
        ambient_C = (
            float(thermal_config.ambient_C)
            if thermal_config.ambient_C is not None
            else 0.0
        )
        film_coefficient = (
            float(thermal_config.film_coefficient_W_m2K)
            if thermal_config.film_coefficient_W_m2K is not None
            else 0.0
        )
        insulated_face_ids = [int(x) for x in thermal_config.insulated_face_ids]
    else:
        temperature_C = 0.0
        heat_flow_enabled = False
        heat_flow_face_ids = []
        heat_flow_W = 0.0
        body_power_enabled = False
        body_heat_power_W = 0.0
        body_volume_m3 = 0.0
        heat_generation_W_m3 = 0.0
        convection_enabled = False
        convection_face_ids = []
        ambient_C = 0.0
        film_coefficient = 0.0
        insulated_face_ids = []

    if transient is not None:
        sink_t, sink_v = _history_lists(transient.sink_temperature_history)
        source_t, source_v = _history_lists(transient.source_history)
        amb_t, amb_v = _history_lists(transient.convection_ambient_history)
        coeff_t, coeff_v = _history_lists(
            transient.convection_coefficient_history
        )
        end_time_s = float(transient.end_time_s)
        time_step_s = float(transient.time_step_s)
        initial_temperature_C = (
            float(transient.initial_temperature_C)
            if transient.initial_temperature_C is not None
            else 0.0
        )
    else:
        sink_t, sink_v = [], []
        source_t, source_v = [], []
        amb_t, amb_v = [], []
        coeff_t, coeff_v = [], []
        end_time_s = 0.0
        time_step_s = 0.0
        initial_temperature_C = 0.0

    if static is not None:
        gravity_enabled = static.gravity is not None
        gravity_vector = (
            list(static.gravity.acceleration_vector_m_s2())
            if static.gravity is not None
            else []
        )
        force_payload = [
            {
                "face_ids": [int(i) for i in force.face_ids],
                "vector_N": [float(v) for v in force.vector_N],
            }
            for force in static.forces
        ]
        pressure_payload = [
            {
                "face_ids": [int(i) for i in pressure.face_ids],
                "magnitude_Pa": float(pressure.magnitude_Pa),
            }
            for pressure in static.pressures
        ]
    else:
        gravity_enabled = False
        gravity_vector = []
        force_payload = []
        pressure_payload = []

    replacements = {
        "@KINDS@": json.dumps(kinds),
        "@TEMPLATE_NAME@": json.dumps(setup.template_name),
        "@EXPECTED_ANALYSIS_COUNT@": str(len(kinds)),
        "@ACTIVE_BODY_INDICES@": json.dumps(
            [int(x) for x in setup.active_body_indices]
        ),
        "@SUPPRESS_INACTIVE@": "True" if setup.suppress_inactive_bodies else "False",
        "@FIXED_FACE_IDS@": json.dumps([int(x) for x in setup.fixed_face_ids]),
        "@ELEMENT_SIZE_MM@": _iron_number(setup.element_size_mm),
        "@RESULT_PREFIX@": json.dumps(setup.result_prefix),
        "@MATERIAL_ENABLED@": "True" if material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(
            material.label if material is not None else ""
        ),
        "@MATERIAL_E_PA@": _iron_number_or_none(
            material.youngs_modulus_Pa if material is not None else None
        ),
        "@MATERIAL_NU@": _iron_number_or_none(
            material.poisson_ratio if material is not None else None
        ),
        "@MATERIAL_DENSITY@": _iron_number_or_none(
            material.density_kg_m3 if material is not None else None
        ),
        "@MATERIAL_K@": _iron_number_or_none(
            material.thermal_conductivity_W_mK if material is not None else None
        ),
        "@MATERIAL_CP@": _iron_number_or_none(
            material.specific_heat_J_kgK if material is not None else None
        ),
        "@STATIC_ENABLED@": "True" if static is not None else "False",
        "@GRAVITY_ENABLED@": "True" if gravity_enabled else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
        "@STEADY_ENABLED@": "True" if steady is not None else "False",
        "@TRANSIENT_ENABLED@": "True" if transient is not None else "False",
        "@MODAL_ENABLED@": "True" if modal is not None else "False",
        "@TEMPERATURE_C@": repr(temperature_C),
        "@HEAT_FLOW_ENABLED@": "True" if heat_flow_enabled else "False",
        "@HEAT_FLOW_FACE_IDS@": json.dumps(heat_flow_face_ids),
        "@HEAT_FLOW_W@": repr(heat_flow_W),
        "@BODY_POWER_ENABLED@": "True" if body_power_enabled else "False",
        "@BODY_HEAT_POWER_W@": repr(body_heat_power_W),
        "@BODY_VOLUME_M3@": repr(body_volume_m3),
        "@HEAT_GENERATION_W_M3@": repr(heat_generation_W_m3),
        "@CONVECTION_ENABLED@": "True" if convection_enabled else "False",
        "@CONVECTION_FACE_IDS@": json.dumps(convection_face_ids),
        "@AMBIENT_C@": repr(ambient_C),
        "@FILM_COEFFICIENT_W_M2K@": repr(film_coefficient),
        "@INSULATED_FACE_IDS@": json.dumps(insulated_face_ids),
        "@END_TIME_S@": repr(end_time_s),
        "@TIME_STEP_S@": repr(time_step_s),
        "@INITIAL_TEMPERATURE_C@": repr(initial_temperature_C),
        "@SINK_TEMPERATURE_HISTORY_TIMES_S@": json.dumps(sink_t),
        "@SINK_TEMPERATURE_HISTORY_VALUES_C@": json.dumps(sink_v),
        "@SOURCE_HISTORY_TIMES_S@": json.dumps(source_t),
        "@SOURCE_HISTORY_VALUES_W@": json.dumps(source_v),
        "@CONVECTION_AMBIENT_HISTORY_TIMES_S@": json.dumps(amb_t),
        "@CONVECTION_AMBIENT_HISTORY_VALUES_C@": json.dumps(amb_v),
        "@CONVECTION_COEFFICIENT_HISTORY_TIMES_S@": json.dumps(coeff_t),
        "@CONVECTION_COEFFICIENT_HISTORY_VALUES_W_M2K@": json.dumps(coeff_v),
        "@MAXIMUM_MODES@": str(
            int(modal.maximum_modes)
            if modal is not None
            else DEFAULT_SHARED_MODEL_MODAL_MODES
        ),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    return _render_template(_SETUP_TEMPLATE, replacements)


def render_shared_model_readback(setup: SharedModelSetup | None = None) -> str:
    """Render the ASCII IronPython 2.7 post-update readback script.

    When ``setup`` is supplied the script verifies the exact expected analysis
    set, shared material values, mesh size, transient time/initial-temperature
    controls and Modal mode count.  With ``setup=None`` it still verifies all
    analyses/solutions are Solved and that no result-transfer artifact exists.
    """

    if setup is not None:
        setup.validate()
        expected_kinds = list(setup.kinds)
        expected_count: int | None = len(expected_kinds)
        material = setup.material
        material_fields = (
            list(material.applied_fields()) if material is not None else []
        )
        material_expected = (
            {field: float(getattr(material, field)) for field in material_fields}
            if material is not None
            else {}
        )
        expected_material_mode = (
            "modified_single_material_in_place"
            if material is not None
            else "model_default_unmodified"
        )
        if setup.transient_thermal is not None:
            expected_end_time: float | None = float(
                setup.transient_thermal.end_time_s
            )
            expected_time_step: float | None = float(
                setup.transient_thermal.time_step_s
            )
            expected_initial_temp: float | None = float(
                setup.transient_thermal.initial_temperature_C
            )
        else:
            expected_end_time = None
            expected_time_step = None
            expected_initial_temp = None
        expected_modal_modes: int | None = (
            int(setup.modal.maximum_modes) if setup.modal is not None else None
        )
        expected_static_signature = None
        if setup.static is not None:
            expected_static_signature = {
                "gravity": setup.static.gravity is not None,
                "force_face_ids": sorted(
                    [
                        sorted(int(face) for face in force.face_ids)
                        for force in setup.static.forces
                    ]
                ),
                "pressure_face_ids": sorted(
                    [
                        sorted(int(face) for face in pressure.face_ids)
                        for pressure in setup.static.pressures
                    ]
                ),
            }
        expected_thermal_signature = None
        thermal_config = setup.steady_thermal or setup.transient_thermal
        if thermal_config is not None:
            expected_thermal_signature = {
                "temperature_face_ids": sorted(int(x) for x in setup.fixed_face_ids),
                "heat_flow_face_ids": (
                    sorted(int(x) for x in thermal_config.heat_flow_face_ids)
                    if thermal_config.heat_flow_W is not None
                    else []
                ),
                "body_power": thermal_config.body_heat_power_W is not None,
                "convection_face_ids": (
                    sorted(int(x) for x in thermal_config.convection_face_ids)
                    if thermal_config.film_coefficient_W_m2K is not None
                    else []
                ),
                "insulated_face_ids": sorted(
                    int(x) for x in thermal_config.insulated_face_ids
                ),
            }
        replacements = {
            "@EXPECTED_KINDS@": json.dumps(expected_kinds),
            "@EXPECTED_ANALYSIS_COUNT@": str(expected_count),
            "@EXPECTED_TEMPLATE_NAME@": json.dumps(setup.template_name),
            "@ACTIVE_BODY_INDICES@": json.dumps(
                [int(x) for x in setup.active_body_indices]
            ),
            "@EXPECTED_FIXED_FACE_IDS@": json.dumps(
                [int(x) for x in setup.fixed_face_ids]
            ),
            "@EXPECTED_STATIC_SIGNATURE@": _python_literal(expected_static_signature),
            "@EXPECTED_THERMAL_SIGNATURE@": _python_literal(expected_thermal_signature),
            "@EXPECTED_ELEMENT_SIZE_MM@": _iron_number(setup.element_size_mm),
            "@EXPECTED_MATERIAL_MODE@": json.dumps(expected_material_mode),
            "@MATERIAL_ENABLED@": "True" if material is not None else "False",
            "@MATERIAL_FIELDS@": json.dumps(material_fields),
            "@MATERIAL_EXPECTED@": _python_literal(material_expected),
            "@EXPECTED_TRANSIENT_END_TIME_S@": _iron_number_or_none(
                expected_end_time
            ),
            "@EXPECTED_TRANSIENT_TIME_STEP_S@": _iron_number_or_none(
                expected_time_step
            ),
            "@EXPECTED_TRANSIENT_INITIAL_TEMPERATURE_C@": _iron_number_or_none(
                expected_initial_temp
            ),
            "@EXPECTED_MODAL_MAXIMUM_MODES@": (
                str(expected_modal_modes)
                if expected_modal_modes is not None
                else "None"
            ),
            "@RESULT_PREFIX@": json.dumps(setup.result_prefix),
        }
    else:
        replacements = {
            "@EXPECTED_KINDS@": "None",
            "@EXPECTED_ANALYSIS_COUNT@": "None",
            "@EXPECTED_TEMPLATE_NAME@": "None",
            "@ACTIVE_BODY_INDICES@": "None",
            "@EXPECTED_FIXED_FACE_IDS@": "None",
            "@EXPECTED_STATIC_SIGNATURE@": "None",
            "@EXPECTED_THERMAL_SIGNATURE@": "None",
            "@EXPECTED_ELEMENT_SIZE_MM@": "None",
            "@EXPECTED_MATERIAL_MODE@": "None",
            "@MATERIAL_ENABLED@": "False",
            "@MATERIAL_FIELDS@": "[]",
            "@MATERIAL_EXPECTED@": "{}",
            "@EXPECTED_TRANSIENT_END_TIME_S@": "None",
            "@EXPECTED_TRANSIENT_TIME_STEP_S@": "None",
            "@EXPECTED_TRANSIENT_INITIAL_TEMPERATURE_C@": "None",
            "@EXPECTED_MODAL_MAXIMUM_MODES@": "None",
            "@RESULT_PREFIX@": json.dumps("shared_model"),
        }
    return _render_template(_READBACK_TEMPLATE, replacements)
