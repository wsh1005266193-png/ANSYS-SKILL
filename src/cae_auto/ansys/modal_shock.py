"""Project-owned Modal -> Response Spectrum Mechanical scripts.

The project's serialized Workbench runner owns the ANSYS launch and project
creation.  This module supplies the explicit input model and the Mechanical
setup/readback scripts for a fresh project created from the ``Response
Spectrum`` template.

The template contains a Response Spectrum analysis.  An upstream Modal
analysis is added with ``Model.AddModalAnalysis()`` and linked through the
Response Spectrum analysis's ``InitialCondition.ModalEnvironmentRSIC``.  A
base acceleration SRS is applied with ``AddRSAcceleration()`` at the fixed
support defined on the linked Modal analysis.
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .modal_random import (
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    parse_quantity_string,
)
from .mechanical_static import SingleMaterialOverride
from .mesh_script import MeshOptions, render_mesh_block
from .runtime import SolverLease, workbench_executable
from .workbench_batch import WorkbenchBatchResult, render_unit_sync_script
from .run_staging import write_runner_scripts


ALLOWED_OUTPUTS = (OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS)
ALLOWED_MODE_COMBINATIONS = ("CQC", "SRSS")
STANDARD_GRAVITY_M_S2 = 9.80665


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class SRSPoint:
    """One base-acceleration shock response spectrum row.

    ``frequency_hz`` is the oscillator frequency in Hz and ``acceleration_g``
    is the spectral acceleration in multiples of standard gravity (1 g =
    9.80665 m/s^2).
    """

    frequency_hz: float
    acceleration_g: float

    def __post_init__(self) -> None:
        if not _is_finite_number(self.frequency_hz) or float(self.frequency_hz) <= 0.0:
            raise ValueError(
                f"SRSPoint.frequency_hz 必须是有限正数，实际为 {self.frequency_hz!r}"
            )
        if not _is_finite_number(self.acceleration_g) or float(self.acceleration_g) <= 0.0:
            raise ValueError(
                "SRSPoint.acceleration_g 必须是有限正数（g），"
                f"实际为 {self.acceleration_g!r}"
            )


@dataclass(frozen=True)
class ModalShockSetup:
    """Explicit inputs for one Modal -> Response Spectrum benchmark setup.

    ``mode_combination`` accepts ``CQC`` or ``SRSS``.  ``damping_ratio`` is the
    constant modal damping ratio passed to the Response Spectrum analysis
    settings (0 < zeta < 1).  ``outputs`` may request directional deformation
    along ``direction`` and/or equivalent stress.
    """

    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    srs_points: tuple[SRSPoint, ...]
    direction: str
    element_size_mm: float
    damping_ratio: float = 0.02
    mode_combination: str = "CQC"
    outputs: tuple[str, ...] = (
        OUTPUT_DIRECTIONAL_DEFORMATION,
        OUTPUT_EQUIVALENT_STRESS,
    )
    maximum_modes: int = 6
    result_prefix: str = "modal_shock"
    material: SingleMaterialOverride | None = None

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if not isinstance(self.active_body_indices, tuple) or not self.active_body_indices:
            raise ValueError("active_body_indices 必须是非空 tuple")
        if any(not _is_int(index) or index < 0 for index in self.active_body_indices):
            raise ValueError("active_body_indices 必须只含非负整数")
        if len(set(self.active_body_indices)) != len(self.active_body_indices):
            raise ValueError("active_body_indices 不能重复")

        if not isinstance(self.fixed_face_ids, tuple) or not self.fixed_face_ids:
            raise ValueError("fixed_face_ids 必须是非空 tuple")
        if any(not _is_int(face_id) or face_id < 0 for face_id in self.fixed_face_ids):
            raise ValueError("fixed_face_ids 必须只含非负整数")
        if len(set(self.fixed_face_ids)) != len(self.fixed_face_ids):
            raise ValueError("fixed_face_ids 不能重复")

        if not isinstance(self.srs_points, tuple) or len(self.srs_points) < 2:
            raise ValueError("srs_points 必须是至少含 2 个 SRSPoint 的 tuple")
        if any(not isinstance(point, SRSPoint) for point in self.srs_points):
            raise ValueError("srs_points 的每个元素都必须是 SRSPoint")
        for previous, current in zip(self.srs_points, self.srs_points[1:]):
            if current.frequency_hz <= previous.frequency_hz:
                raise ValueError(
                    "srs_points 频率必须严格递增："
                    f"{previous.frequency_hz!r} -> {current.frequency_hz!r}"
                )

        if self.direction not in ("X", "Y", "Z"):
            raise ValueError(f"direction 必须是 X/Y/Z 之一，实际为 {self.direction!r}")
        if not _is_finite_number(self.element_size_mm) or float(self.element_size_mm) <= 0.0:
            raise ValueError(f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}")
        if (
            not _is_finite_number(self.damping_ratio)
            or not 0.0 < float(self.damping_ratio) < 1.0
        ):
            raise ValueError(
                "damping_ratio 必须是 0 与 1 之间的有限数，"
                f"实际为 {self.damping_ratio!r}"
            )
        if self.mode_combination not in ALLOWED_MODE_COMBINATIONS:
            raise ValueError(
                f"mode_combination 必须是 {list(ALLOWED_MODE_COMBINATIONS)!r} 之一，"
                f"实际为 {self.mode_combination!r}"
            )
        if not _is_int(self.maximum_modes) or self.maximum_modes <= 0:
            raise ValueError(f"maximum_modes 必须是正整数，实际为 {self.maximum_modes!r}")

        if not isinstance(self.outputs, tuple) or not self.outputs:
            raise ValueError("outputs 必须是非空 tuple")
        if len(set(self.outputs)) != len(self.outputs):
            raise ValueError("outputs 不能重复")
        unknown_outputs = [name for name in self.outputs if name not in ALLOWED_OUTPUTS]
        if unknown_outputs:
            raise ValueError(
                f"outputs 含不支持项 {unknown_outputs!r}，允许 {list(ALLOWED_OUTPUTS)!r}"
            )

        if not isinstance(self.result_prefix, str) or not self.result_prefix:
            raise ValueError("result_prefix 必须是非空字符串")
        if len(self.result_prefix) > 64 or not self.result_prefix.replace("_", "").isalnum():
            raise ValueError("result_prefix 必须为 1-64 个 ASCII 字母/数字/下划线")
        if not self.result_prefix.isascii():
            raise ValueError("result_prefix 必须为 ASCII")
        if self.material is not None:
            if not isinstance(self.material, SingleMaterialOverride):
                raise ValueError("material 必须是 SingleMaterialOverride 或 None")
            self.material.validate()


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Modal -> Response Spectrum setup (IronPython 2.7)."""
import json
import math
import os
import re
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
MAXIMUM_MODES = @MAXIMUM_MODES@
RS_DIRECTION = @RS_DIRECTION@
SRS_FREQS_HZ = @SRS_FREQS_HZ@
SRS_ACCEL_G = @SRS_ACCEL_G@
DAMPING_RATIO = @DAMPING_RATIO@
MODE_COMBINATION = @MODE_COMBINATION@
INCLUDE_DIRECTIONAL_DEFORMATION = @INCLUDE_DIRECTIONAL_DEFORMATION@
INCLUDE_EQUIVALENT_STRESS = @INCLUDE_EQUIVALENT_STRESS@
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

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
PARTIAL_PATH = os.path.join(RD, "results_partial.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
PROGRESS_PATH = os.path.join(RD, "probe_progress.txt")

RES = {}
DATA = {}


def clean(value):
    try:
        text = unicode(value)
    except Exception:
        try:
            text = repr(value)
        except Exception:
            text = "<unprintable>"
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


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(clean(text).encode("utf-8"))
    finally:
        fh.close()


def write_json(name, data):
    write_text(os.path.join(RD, name), json.dumps(data, ensure_ascii=True, sort_keys=True))


def progress(text):
    fh = open(PROGRESS_PATH, "ab")
    try:
        fh.write((clean(text) + u"\n").encode("utf-8"))
    finally:
        fh.close()


def require_solved(obj, label):
    state = state_of(obj)
    if state != "Solved":
        raise Exception("%s is not Solved: %s" % (label, state))


def material_state(material):
    data = material.GetAsDictionary()
    iso = data["Isotropic Elasticity"]
    return {
        "workbench_material": clean(material.Name),
        "youngs_modulus_Pa": float(iso["Young's Modulus"][1][0]),
        "poisson_ratio": float(iso["Poisson's Ratio"][1][0]),
        "density_kg_m3": float(data["Density"]["Density"][1][0]),
    }


def configure_material(model):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    active_bodies = []
    for index in ACTIVE_BODY_INDICES:
        if index < 0 or index >= len(bodies):
            raise Exception("active body index %d out of range (body count %d)" % (index, len(bodies)))
        active_bodies.append(bodies[index])
    material_names = sorted(set([clean(body.Material) for body in active_bodies]))
    if len(material_names) != 1:
        raise Exception("material scope requires one pre-existing material on active bodies, got %r" % material_names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if clean(m.Name) == material_names[0]]
    if len(matches) != 1:
        raise Exception("cannot uniquely resolve material %r (matches=%d)" % (material_names[0], len(matches)))
    material = matches[0]
    before = material_state(material)
    RES["material_before_override"] = json.dumps(before, ensure_ascii=True, sort_keys=True)
    if not MATERIAL_ENABLED:
        RES["material_mode"] = "model_default_unmodified"
        RES["material_applied"] = json.dumps(before, ensure_ascii=True, sort_keys=True)
        return
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    hit_density = False
    hit_elasticity = False
    for index in range(int(mp.Count)):
        prop = mp.Item[index]
        pname = clean(prop.Name)
        if pname == "Density":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_DENSITY))
            hit_density = True
        elif pname == "Elasticity":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(0, float(MATERIAL_E_PA))
            prop.MaterialPropertyDatas.Item[0].Variables.Item[1].SetDoubleData(0, float(MATERIAL_NU))
            hit_elasticity = True
    if not hit_density or not hit_elasticity:
        raise Exception("material property objects missing: density=%s elasticity=%s" % (hit_density, hit_elasticity))
    model.Materials.RefreshMaterials()
    after = material_state(material)
    if abs(after["density_kg_m3"] - float(MATERIAL_DENSITY)) > 1e-9 * max(1.0, abs(float(MATERIAL_DENSITY))):
        raise Exception("density verification failed: %r vs %r" % (after["density_kg_m3"], MATERIAL_DENSITY))
    if abs(after["youngs_modulus_Pa"] - float(MATERIAL_E_PA)) > 1e-9 * max(1.0, abs(float(MATERIAL_E_PA))):
        raise Exception("Young modulus verification failed: %r vs %r" % (after["youngs_modulus_Pa"], MATERIAL_E_PA))
    if abs(after["poisson_ratio"] - float(MATERIAL_NU)) > 1e-9:
        raise Exception("Poisson ratio verification failed: %r vs %r" % (after["poisson_ratio"], MATERIAL_NU))
    RES["material_mode"] = "modified_single_material_in_place"
    RES["material_requested_label"] = MATERIAL_LABEL
    RES["material_applied"] = json.dumps(after, ensure_ascii=True, sort_keys=True)


def all_analyses():
    return list(model.GetChildren(DataModelObjectCategory.Analysis, True))


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(
        SelectionTypeEnum.GeometryEntities
    )
    selection.Ids = [int(item) for item in ids]
    return selection


def select_analyses():
    before = all_analyses()
    RES["analysis_names_before_modal_creation"] = " | ".join(
        [clean(item.Name) for item in before]
    )
    responses = [
        item for item in before
        if "response" in clean(getattr(item, "Name", "")).lower()
        or "response" in clean(getattr(item, "AnalysisType", "")).lower()
    ]
    if len(responses) == 1:
        rs = responses[0]
    elif len(before) == 1:
        rs = before[0]
    else:
        raise Exception(
            "expected one Response Spectrum analysis from template, got %d analyses"
            % len(before)
        )

    modals = [
        item for item in before
        if clean(getattr(item, "AnalysisType", "")) == "Modal"
    ]
    if len(modals) > 1:
        raise Exception("expected at most one Modal analysis, got %d" % len(modals))
    if len(modals) == 0:
        added = model.AddModalAnalysis()
        RES["modal_creation_mode"] = "Model.AddModalAnalysis()"
        RES["modal_add_return_name"] = clean(added.Name)
        modals = [
            item for item in all_analyses()
            if clean(getattr(item, "AnalysisType", "")) == "Modal"
        ]
        if len(modals) != 1:
            raise Exception(
                "after Model.AddModalAnalysis() expected one Modal analysis, got %d"
                % len(modals)
            )
    else:
        RES["modal_creation_mode"] = "existing"
    modal = modals[0]
    RES["modal_name"] = clean(modal.Name)
    RES["modal_analysis_type"] = clean(getattr(modal, "AnalysisType", ""))
    RES["rs_name"] = clean(rs.Name)
    RES["rs_analysis_type"] = clean(getattr(rs, "AnalysisType", ""))
    DATA["modal"] = modal
    DATA["rs"] = rs
    return modal, rs


def link_modal_to_rs(modal, rs):
    conditions = [
        child for child in rs.Children if kind_of(child) == "InitialCondition"
    ]
    if len(conditions) != 1:
        raise Exception(
            "expected exactly one response-spectrum InitialCondition, got %d"
            % len(conditions)
        )
    condition = conditions[0]
    before = None
    for prop in ("ModalICEnvironment", "ModalEnvironmentRSIC"):
        try:
            candidate = getattr(condition, prop)
        except Exception as exc:
            RES["initial_condition_link_" + prop + "_read_error"] = clean(repr(exc))
            continue
        if candidate is not None:
            before = candidate
            RES["initial_condition_link_property_before"] = prop
            break
    RES["initial_condition_name_before"] = clean(condition.Name)
    if before is not None:
        if clean(getattr(before, "AnalysisType", "")) != "Modal":
            raise Exception("existing InitialCondition target is not Modal")
        if clean(before.Name) != clean(modal.Name):
            raise Exception(
                "existing InitialCondition links to %r, not %r"
                % (clean(before.Name), clean(modal.Name))
            )
        RES["initial_condition_link_mode"] = "existing"
    else:
        assigned = False
        try:
            condition.ModalICEnvironment = modal
            assigned = True
            RES["initial_condition_link_property"] = "ModalICEnvironment"
        except Exception as exc:
            RES["initial_condition_link_ModalICEnvironment_error"] = clean(repr(exc))
        if not assigned:
            condition.ModalEnvironmentRSIC = modal
            RES["initial_condition_link_property"] = "ModalEnvironmentRSIC"
        RES["initial_condition_link_mode"] = "assigned in Mechanical script"

    linked = None
    for prop in ("ModalICEnvironment", "ModalEnvironmentRSIC"):
        try:
            candidate = getattr(condition, prop)
        except Exception as exc:
            RES["initial_condition_link_" + prop + "_read_error_after"] = clean(repr(exc))
            continue
        if candidate is not None:
            linked = candidate
            if "initial_condition_link_property" not in RES:
                RES["initial_condition_link_property"] = prop
            break
    if linked is None:
        raise Exception(
            "InitialCondition ModalICEnvironment/ModalEnvironmentRSIC is still None after linking"
        )
    linked_type = clean(getattr(linked, "AnalysisType", ""))
    linked_name = clean(linked.Name)
    if linked_type != "Modal" or linked_name != clean(modal.Name):
        raise Exception(
            "InitialCondition link verification failed: name=%r type=%r"
            % (linked_name, linked_type)
        )
    RES["initial_condition_name_after"] = clean(condition.Name)
    RES["initial_condition_link_name"] = linked_name
    RES["initial_condition_link_type"] = linked_type
    RES["initial_condition_state"] = state_of(condition)


def configure_geometry(modal):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise Exception("no bodies in imported Mechanical model")
    for index in ACTIVE_BODY_INDICES:
        if index < 0 or index >= len(bodies):
            raise Exception(
                "active body index %d out of range (body count %d)"
                % (index, len(bodies))
            )
    suppressed = []
    for index in range(len(bodies)):
        if index not in ACTIVE_BODY_INDICES:
            bodies[index].Suppressed = True
            suppressed.append(index)
    RES["geometry_body_count"] = str(len(bodies))
    RES["active_body_indices"] = " | ".join([str(item) for item in ACTIVE_BODY_INDICES])
    RES["suppressed_body_indices"] = " | ".join([str(item) for item in suppressed])
    RES["active_body_names"] = " | ".join(
        [clean(bodies[index].Name) for index in ACTIVE_BODY_INDICES]
    )

    fixed = modal.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS)
    fixed_state = state_of(fixed)
    if fixed_state != "FullyDefined":
        raise Exception("FixedSupport state after assignment is %r" % fixed_state)
    DATA["fixed"] = fixed
    RES["fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])
    RES["fixed_support_state"] = fixed_state
    RES["fixed_support_name"] = clean(fixed.Name)


def configure_modal_settings(modal):
    settings = modal.AnalysisSettings
    settings.MaximumModesToFind = int(MAXIMUM_MODES)
    actual = settings.MaximumModesToFind
    RES["maximum_modes_requested"] = str(int(MAXIMUM_MODES))
    RES["maximum_modes_read"] = clean(actual)
    if int(actual) != int(MAXIMUM_MODES):
        raise Exception(
            "MaximumModesToFind verification failed: requested %s got %s"
            % (MAXIMUM_MODES, actual)
        )


def configure_rs_settings(rs):
    settings = rs.AnalysisSettings
    RES["rs_settings_kind"] = kind_of(settings)

    settings.NumberOfModesToUse = int(MAXIMUM_MODES)
    actual_modes = int(settings.NumberOfModesToUse)
    if actual_modes != int(MAXIMUM_MODES):
        raise Exception(
            "NumberOfModesToUse verification failed: requested %s got %s"
            % (MAXIMUM_MODES, actual_modes)
        )
    RES["rs_maximum_modes_requested"] = str(int(MAXIMUM_MODES))
    RES["rs_maximum_modes_read"] = clean(actual_modes)

    settings.SpectrumType = SpectrumType.SinglePoint
    spectrum_type = clean(settings.SpectrumType)
    if spectrum_type != "SinglePoint":
        raise Exception(
            "SpectrumType verification failed: expected SinglePoint got %r"
            % spectrum_type
        )
    RES["rs_spectrum_type"] = spectrum_type

    combination_member = getattr(ModesCombinationType, MODE_COMBINATION)
    settings.ModesCombinationType = combination_member
    combination_read = clean(settings.ModesCombinationType)
    if combination_read != MODE_COMBINATION:
        raise Exception(
            "ModesCombinationType verification failed: requested %r got %r"
            % (MODE_COMBINATION, combination_read)
        )
    RES["rs_mode_combination"] = combination_read

    damping_ok = False
    last = None
    for prop in ("ConstantDampingRatio", "DampingRatio"):
        try:
            setattr(settings, prop, float(DAMPING_RATIO))
            damping_read = float(getattr(settings, prop))
            if abs(damping_read - float(DAMPING_RATIO)) > 1e-12:
                raise Exception(
                    "%s verification failed: requested %s got %s"
                    % (prop, DAMPING_RATIO, damping_read)
                )
            RES["rs_damping_property"] = prop
            RES["rs_damping_ratio_read"] = clean(damping_read)
            damping_ok = True
            break
        except Exception as exc:
            last = exc
            RES["rs_damping_try_" + prop + "_error"] = clean(repr(exc))
    if not damping_ok:
        raise Exception("cannot set response-spectrum damping ratio: %r" % (last,))


def set_discrete(variable, quantities, label):
    last = None
    for expression in (
        "VariableDefinitionType.Discrete",
        "Ansys.ACT.Mechanical.Fields.VariableDefinitionType.Discrete",
    ):
        try:
            variable.DefinitionType = eval(expression)
            last = None
            break
        except Exception as exc:
            last = exc
    if last is not None:
        raise Exception("cannot set %s to Discrete: %r" % (label, last))
    variable.DiscreteValues = list(quantities)
    return list(variable.DiscreteValues)


def set_rs_acceleration(rs, fixed):
    load = rs.AddRSAcceleration()
    DATA["rs_load"] = load
    RES["rs_load_kind"] = kind_of(load)
    RES["rs_load_name"] = clean(load.Name)

    field = load.LoadData
    DATA["rs_field"] = field
    RES["rs_load_data_type"] = kind_of(field)
    variables = list(field.Inputs)
    if len(variables) < 1 or field.Output is None:
        raise Exception(
            "RS LoadData has %d inputs and output=%r"
            % (len(variables), field.Output)
        )
    frequency_quantities = [Quantity(float(freq), "Hz") for freq in SRS_FREQS_HZ]
    input_values = set_discrete(variables[0], frequency_quantities, "frequency")
    if len(input_values) != len(SRS_FREQS_HZ):
        raise Exception(
            "SRS frequency readback length %d != requested %d"
            % (len(input_values), len(SRS_FREQS_HZ))
        )
    RES["rs_frequency_readback"] = " | ".join([clean(item) for item in input_values])
    RES["rs_load_state_after_frequency"] = state_of(load)

    native_unit = ""
    try:
        native_unit = clean(field.Output.Unit)
    except Exception as exc:
        RES["rs_native_output_unit_error"] = clean(repr(exc))
    RES["rs_native_output_unit"] = native_unit
    lower_unit = native_unit.lower()
    gravity = 9.80665
    candidates = []
    if lower_unit in ("m sec^-1 sec^-1", "m sec-1 sec-1"):
        candidates.append(("m sec^-1 sec^-1", gravity))
    elif lower_unit in ("mm sec^-1 sec^-1", "mm sec-1 sec-1"):
        candidates.append(("mm sec^-1 sec^-1", gravity * 1000.0))
    elif lower_unit in ("cm sec^-1 sec^-1", "cm sec-1 sec-1"):
        candidates.append(("cm sec^-1 sec^-1", gravity * 100.0))
    elif lower_unit in ("in sec^-1 sec^-1", "in sec-1 sec-1"):
        candidates.append(("in sec^-1 sec^-1", gravity * 39.37007874015748))
    elif lower_unit in ("ft sec^-1 sec^-1", "ft sec-1 sec-1"):
        candidates.append(("ft sec^-1 sec^-1", gravity * 3.280839895013123))
    elif "mm" in lower_unit and "s^-2" in lower_unit:
        candidates.append(("mm s^-2", gravity * 1000.0))
    elif ("m s^-2" in lower_unit or "m/s^2" in lower_unit) and "mm" not in lower_unit:
        candidates.append(("m s^-2", gravity))
    elif lower_unit in ("in s^-2", "in/s^2"):
        candidates.append(("in s^-2", gravity * 39.37007874015748))
    elif lower_unit in ("ft s^-2", "ft/s^2"):
        candidates.append(("ft s^-2", gravity * 3.280839895013123))
    elif "g" in lower_unit:
        candidates.append(("g", 1.0))
    candidates.extend([
        ("m s^-2", gravity),
        ("m/s^2", gravity),
        ("g", 1.0),
        ("gravity", 1.0),
        ("mm s^-2", gravity * 1000.0),
    ])

    used_unit = None
    used_scale = None
    last = None
    for unit, metres_per_second2_per_g in candidates:
        try:
            level_quantities = [
                Quantity(float(accel) * float(metres_per_second2_per_g), unit)
                for accel in SRS_ACCEL_G
            ]
            output_values = set_discrete(field.Output, level_quantities, "acceleration")
            if len(output_values) != len(SRS_ACCEL_G):
                raise Exception(
                    "SRS acceleration readback length %d != requested %d"
                    % (len(output_values), len(SRS_ACCEL_G))
                )
            used_unit = unit
            used_scale = metres_per_second2_per_g
            RES["rs_output_readback"] = " | ".join([clean(item) for item in output_values])
            break
        except Exception as exc:
            last = exc
    if used_unit is None:
        raise Exception("no usable RS acceleration unit; last error: %r" % (last,))
    RES["rs_acceleration_unit"] = used_unit
    RES["rs_acceleration_unit_is_g"] = (
        "1" if used_scale == 1.0 else "0"
    )
    RES["rs_load_state_after_acceleration"] = state_of(load)
    load_text = clean(load.LoadData)
    RES["rs_load_data"] = load_text
    try:
        RES["rs_boundary_before_assignment"] = clean(load.BoundaryCondition)
    except Exception as exc:
        RES["rs_boundary_before_assignment_error"] = clean(repr(exc))

    # Editing LoadData clears both Direction and BoundaryCondition in v252.
    # Assign BoundaryCondition after LoadData, then Direction last (setting
    # BoundaryCondition clears an earlier Direction; verified in linked r06).
    # With a Workbench-linked upstream Modal, AllSupports resolves the modal
    # fixed support; a direct FixedSupport reference is the fallback.
    boundary_assigned = False
    last_boundary_error = None
    try:
        load.BoundaryCondition = RSBoundaryConditionSelectionType.AllSupports
        boundary_read = clean(load.BoundaryCondition)
        RES["rs_boundary_all_supports_name"] = boundary_read
        RES["rs_load_state_after_all_supports"] = state_of(load)
        if boundary_read:
            RES["rs_boundary_condition_name"] = boundary_read
            RES["rs_boundary_condition_mode"] = (
                "RSBoundaryConditionSelectionType.AllSupports"
            )
            boundary_assigned = True
    except Exception as exc:
        last_boundary_error = exc
        RES["rs_boundary_all_supports_error"] = clean(repr(exc))
    if not boundary_assigned:
        try:
            load.BoundaryCondition = fixed
            bc = load.BoundaryCondition
            boundary_read = clean(getattr(bc, "Name", bc))
            RES["rs_boundary_fixed_name"] = boundary_read
            RES["rs_load_state_after_fixed_support"] = state_of(load)
            if boundary_read:
                RES["rs_boundary_condition_name"] = boundary_read
                RES["rs_boundary_condition_mode"] = "FixedSupport object"
                boundary_assigned = True
        except Exception as exc:
            last_boundary_error = exc
            RES["rs_boundary_fixed_error"] = clean(repr(exc))
    if not boundary_assigned:
        try:
            RES["rs_load_visible_property_names"] = " | ".join(
                [clean(item) for item in list(load.GetVisiblePropertyNames())]
            )
            RES["rs_load_details_view_repr"] = clean(load.GetDetailsView())
        except Exception as exc:
            RES["rs_load_diagnostic_error"] = clean(repr(exc))
        raise Exception(
            "RSAcceleration remains %s after boundary assignment; last error: %r"
            % (state_of(load), last_boundary_error)
        )
    member_name = RS_DIRECTION + "Axis"
    direction_member = getattr(NormalOrientationType, member_name)
    load.Direction = direction_member
    direction_read = clean(load.Direction)
    if direction_read != member_name:
        raise Exception(
            "RSAcceleration direction verification failed: %r != %r"
            % (direction_read, member_name)
        )
    RES["rs_direction"] = direction_read
    RES["rs_load_state_after_direction"] = state_of(load)
    try:
        for prop in list(load.GetAllProperties()):
            if clean(prop.Name) == "Direction":
                RES["rs_direction_prop_after_set"] = clean(prop.Value)
                break
    except Exception as exc:
        RES["rs_direction_prop_error"] = clean(repr(exc))
    RES["rs_load_state"] = state_of(load)
    try:
        prop_rows = []
        for prop in list(load.GetAllProperties()):
            fields = []
            for attr in (
                "Name",
                "APIName",
                "DisplayName",
                "Value",
                "ValueString",
                "InternalValue",
                "IsValid",
                "IsVisible",
                "Visible",
                "IsReadOnly",
                "ReadOnly",
            ):
                try:
                    fields.append("%s=%s" % (attr, clean(getattr(prop, attr))))
                except Exception:
                    pass
            prop_rows.append(";".join(fields))
        RES["rs_load_all_properties"] = " || ".join(prop_rows)
    except Exception as exc:
        RES["rs_load_all_properties_error"] = clean(repr(exc))
    if state_of(load) != "FullyDefined":
        RES["rs_load_state_error"] = (
            "RSAcceleration state after configuration is %s, expected FullyDefined" % state_of(load)
        )
        raise Exception(RES["rs_load_state_error"])


def configure_mesh():
    mesh = model.Mesh
    # v252 defaults UseAdaptiveSizing=True and then ignores an explicit global
    # ElementSize; disable adaptive sizing before assigning ElementSize last.
    DATA["mesh"] = mesh
@MESH_GENERATE_BLOCK@
    RES["mesh_generate_return"] = clean(result) if result is not None else "None"
    adaptive = mesh.UseAdaptiveSizing
    if adaptive is not False:
        raise Exception("mesh.UseAdaptiveSizing readback after GenerateMesh is %r, expected False" % (adaptive,))
    raw = mesh.ElementSize
    requested = float(ELEMENT_SIZE_MM)
    actual = parse_length_mm(raw)
    if abs(actual - requested) > max(1e-9, 1e-6 * abs(requested)):
        raise Exception("mesh.ElementSize readback mismatch: requested %r mm got %r mm (raw=%r)" % (
            requested, actual, raw))
    RES["mesh_element_size_mm"] = actual
    RES["mesh_element_size_requested_mm"] = requested
    RES["mesh_element_size_readback"] = clean(raw)
    RES["mesh_use_adaptive_sizing_readback"] = clean(adaptive)
    info = {}
    for name in ("NumberOfNodes", "NumberOfElements", "NodeCount", "ElementCount"):
        try:
            value = getattr(mesh, name)
            if value is not None:
                info[name] = clean(value)
        except Exception:
            pass
    RES["mesh_statistics"] = json.dumps(info, ensure_ascii=True, sort_keys=True)


def result_of(solution, type_name):
    for child in solution.Children:
        if kind_of(child) == type_name:
            return child
    return None


def configure_results(rs):
    solution = rs.Solution
    DATA["rs_solution"] = solution
    member_name = RS_DIRECTION + "Axis"
    if INCLUDE_DIRECTIONAL_DEFORMATION:
        deformation = solution.AddDirectionalDeformation()
        deformation.NormalOrientation = getattr(NormalOrientationType, member_name)
        actual = clean(deformation.NormalOrientation)
        if actual != member_name:
            raise Exception(
                "directional deformation orientation verification failed: %r != %r"
                % (actual, member_name)
            )
        DATA["directional_deformation"] = deformation
        RES["directional_deformation_type"] = kind_of(deformation)
        RES["directional_deformation_orientation"] = actual
    if INCLUDE_EQUIVALENT_STRESS:
        stress = solution.AddEquivalentStressRS()
        DATA["equivalent_stress"] = stress
        RES["equivalent_stress_type"] = kind_of(stress)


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
    RES["copied_" + filename] = str(len(payload))


def record_states(prefix):
    RES[prefix + "_modal_state"] = state_of(DATA["modal"])
    RES[prefix + "_modal_solution_state"] = state_of(DATA["modal"].Solution)
    RES[prefix + "_rs_state"] = state_of(DATA["rs"])
    RES[prefix + "_rs_solution_state"] = state_of(DATA["rs"].Solution)


def read_results(prefix):
    if INCLUDE_DIRECTIONAL_DEFORMATION:
        obj = DATA.get("directional_deformation")
        if obj is None:
            raise Exception("saved DirectionalDeformation result object missing in setup state")
        if kind_of(obj) != "DirectionalDeformation":
            raise Exception("saved result object for directional_deformation has type %r, expected DirectionalDeformation" % (kind_of(obj),))
        require_solved(obj, prefix + " DirectionalDeformation")
        RES[prefix + "_rs_directional_deformation_maximum"] = clean(obj.Maximum)
        RES[prefix + "_rs_directional_deformation_minimum"] = clean(obj.Minimum)
        RES[prefix + "_rs_directional_deformation_state"] = state_of(obj)
    if INCLUDE_EQUIVALENT_STRESS:
        obj = DATA.get("equivalent_stress")
        if obj is None:
            raise Exception("saved EquivalentStressRS result object missing in setup state")
        if kind_of(obj) != "EquivalentStressRS":
            raise Exception("saved result object for equivalent_stress has type %r, expected EquivalentStressRS" % (kind_of(obj),))
        require_solved(obj, prefix + " EquivalentStressRS")
        RES["equivalent_stress_type"] = kind_of(obj)
        RES[prefix + "_rs_equivalent_stress_maximum"] = clean(obj.Maximum)
        RES[prefix + "_rs_equivalent_stress_minimum"] = clean(obj.Minimum)
        RES[prefix + "_rs_equivalent_stress_state"] = state_of(obj)


def main():
    global model
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    RES["schema_version"] = "1.0"
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via project runner"
    RES["result_prefix"] = RESULT_PREFIX
    RES["requested_direction"] = RS_DIRECTION
    RES["requested_srs_frequencies_hz"] = " | ".join(
        [str(float(item)) for item in SRS_FREQS_HZ]
    )
    RES["requested_srs_acceleration_g"] = " | ".join(
        [str(float(item)) for item in SRS_ACCEL_G]
    )
    RES["requested_damping_ratio"] = str(float(DAMPING_RATIO))
    RES["requested_mode_combination"] = MODE_COMBINATION
    RES["requested_outputs"] = " | ".join(
        [
            name
            for name, enabled in (
                ("directional_deformation", INCLUDE_DIRECTIONAL_DEFORMATION),
                ("equivalent_stress", INCLUDE_EQUIVALENT_STRESS),
            )
            if enabled
        ]
    )

    modal, rs = select_analyses()
    link_modal_to_rs(modal, rs)
    configure_geometry(modal)
    configure_material(model)
    configure_modal_settings(modal)
    configure_rs_settings(rs)
    configure_mesh()
    set_rs_acceleration(rs, DATA["fixed"])
    configure_results(rs)
    record_states("initial")

    started = time.time()
    model.Solve(True)
    driver = "model.Solve(True)"
    RES["rs_solution_state_after_model_solve"] = state_of(DATA["rs"].Solution)
    if state_of(DATA["rs"].Solution) != "Solved":
        DATA["rs"].Solution.Solve(True)
        driver = "model.Solve(True)+rs.Solution.Solve(True)"
    RES["solve_driver"] = driver
    RES["solve_wall_seconds"] = str(round(time.time() - started, 3))

    require_solved(DATA["modal"].Solution, "Modal.Solution")
    require_solved(DATA["rs"].Solution, "ResponseSpectrum.Solution")
    if state_of(DATA["modal"]) != "Solved":
        raise Exception("Modal analysis state is " + state_of(DATA["modal"]))
    if state_of(DATA["rs"]) != "Solved":
        raise Exception("Response Spectrum analysis state is " + state_of(DATA["rs"]))
    record_states("final")

    RES["modal_solver_files_directory"] = clean(DATA["modal"].SolverFilesDirectory)
    RES["rs_solver_files_directory"] = clean(DATA["rs"].SolverFilesDirectory)
    copy_solver_log(DATA["modal"], "solve_out_modal.txt")
    copy_solver_log(DATA["rs"], "solve_out_rs.txt")
    read_results("final")

    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)


try:
    main()
    status = "OK"
except Exception as exc:
    try:
        write_json("results_partial.json", RES)
    except Exception:
        pass
    write_text(
        ERROR_PATH,
        repr(exc) + "\n" + traceback.format_exc(),
    )
    try:
        progress("setup failed: " + repr(exc))
    except Exception:
        pass
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Modal -> Response Spectrum readback (IronPython 2.7)."""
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


def main():
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = str(len(analyses))
    if not analyses:
        raise Exception("no analysis found after update")
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["body_count"] = str(len(bodies))
    OUT["body_suppressed"] = " | ".join(
        [
            "%d:%s" % (index, clean(bodies[index].Suppressed))
            for index in range(len(bodies))
        ]
    )
    modal_count = 0
    rs_count = 0
    modal_prefix = None
    rs_prefix = None
    result_checks = {}
    for analysis in analyses:
        atype = clean(getattr(analysis, "AnalysisType", ""))
        prefix = atype.lower().replace(" ", "_") if atype else kind_of(analysis).lower()
        if clean(getattr(analysis, "AnalysisType", "")) == "Modal":
            modal_count += 1
            modal_prefix = prefix
        elif "response" in atype.lower() or "spectrum" in atype.lower():
            rs_count += 1
            rs_prefix = prefix
        OUT[prefix + "_analysis_name"] = clean(analysis.Name)
        OUT[prefix + "_analysis_type"] = atype
        OUT[prefix + "_analysis_state"] = state_of(analysis)
        OUT[prefix + "_solution_state"] = state_of(analysis.Solution)
        if "response" in atype.lower() or "spectrum" in atype.lower():
            OUT["rs_analysis_state"] = OUT[prefix + "_analysis_state"]
            OUT["rs_solution_state"] = OUT[prefix + "_solution_state"]
        try:
            OUT[prefix + "_solver_files_directory"] = clean(analysis.SolverFilesDirectory)
        except Exception:
            pass
        try:
            settings = analysis.AnalysisSettings
            for prop in (
                "MaximumModesToFind",
                "NumberOfModesToUse",
                "SpectrumType",
                "ModesCombinationType",
                "ConstantDampingRatio",
                "DampingRatio",
            ):
                try:
                    OUT[prefix + "_setting_" + prop] = clean(getattr(settings, prop))
                except Exception:
                    pass
        except Exception:
            pass
        for child in analysis.Children:
            child_kind = kind_of(child)
            if child_kind == "InitialCondition":
                OUT[prefix + "_initial_condition_name"] = clean(child.Name)
                for prop in ("ModalICEnvironment", "ModalEnvironmentRSIC", "ModalEnvironmentPSDIC"):
                    try:
                        linked = getattr(child, prop)
                        if linked is not None:
                            if (
                                prefix + "_initial_condition_link_name" not in OUT
                                or prop == "ModalICEnvironment"
                            ):
                                OUT[prefix + "_initial_condition_link_name"] = clean(linked.Name)
                                OUT[prefix + "_initial_condition_link_type"] = clean(
                                    getattr(linked, "AnalysisType", "")
                                )
                                OUT[prefix + "_initial_condition_link_property"] = prop
                    except Exception:
                        pass
            elif child_kind == "RSAcceleration":
                OUT[prefix + "_rs_direction"] = clean(child.Direction)
                OUT[prefix + "_rs_load_data"] = clean(child.LoadData)
                OUT[prefix + "_rs_state"] = state_of(child)
                try:
                    OUT[prefix + "_rs_boundary_condition"] = clean(
                        child.BoundaryCondition.Name
                    )
                except Exception:
                    try:
                        OUT[prefix + "_rs_boundary_condition"] = clean(
                            child.BoundaryCondition
                        )
                    except Exception:
                        pass
                try:
                    field = child.LoadData
                    OUT[prefix + "_rs_frequency_readback"] = " | ".join(
                        [clean(item) for item in list(field.Inputs[0].DiscreteValues)]
                    )
                    OUT[prefix + "_rs_output_readback"] = " | ".join(
                        [clean(item) for item in list(field.Output.DiscreteValues)]
                    )
                except Exception:
                    pass
            elif child_kind == "FixedSupport":
                OUT[prefix + "_fixed_support_state"] = state_of(child)
        for child in analysis.Solution.Children:
            result_kind = kind_of(child)
            if result_kind in (
                "DirectionalDeformation",
                "EquivalentStressRS",
                "EquivalentStress",
            ):
                if rs_prefix is not None and prefix == rs_prefix:
                    result_checks.setdefault(prefix, []).append({
                        "kind": result_kind,
                        "state": state_of(child),
                        "maximum": clean(getattr(child, "Maximum", "")),
                        "minimum": clean(getattr(child, "Minimum", "")),
                    })
                OUT[prefix + "_result_" + result_kind + "_state"] = state_of(child)
                for attr in ("Maximum", "Minimum", "NormalOrientation"):
                    try:
                        OUT[prefix + "_result_" + result_kind + "_" + attr.lower()] = clean(
                            getattr(child, attr)
                        )
                    except Exception:
                        pass
    if modal_count != 1:
        raise Exception("expected one Modal analysis after update, got %d" % modal_count)
    if rs_count != 1:
        raise Exception("expected one Response Spectrum analysis after update, got %d" % rs_count)
    for label, prefix in (("modal", modal_prefix), ("response_spectrum", rs_prefix)):
        if prefix is None:
            raise Exception("%s analysis prefix missing after update" % label)
        if OUT.get(prefix + "_analysis_state") != "Solved" or OUT.get(prefix + "_solution_state") != "Solved":
            raise Exception("%s state after update is %r/%r, expected Solved/Solved" % (
                label, OUT.get(prefix + "_analysis_state"), OUT.get(prefix + "_solution_state")))
    rs_results = result_checks.get(rs_prefix, [])
    OUT["rs_result_count"] = str(len(rs_results))
    if not rs_results:
        raise Exception("no response spectrum result objects after update")
    for row in rs_results:
        if row["state"] != "Solved":
            raise Exception("response spectrum result %s state after update is %r, expected Solved" % (
                row["kind"], row["state"]))
        for field in ("maximum", "minimum"):
            value = clean(row.get(field, ""))
            if not value or value.startswith("ERR"):
                raise Exception("response spectrum result %s %s is empty or unreadable after update" % (
                    row["kind"], field))


try:
    main()
    OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


def _iron_number(value: float) -> str:
    return repr(float(value))


def render_modal_shock_setup(
    config: ModalShockSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render an ASCII IronPython 2.7 Mechanical setup script."""

    config.validate()
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": _iron_number(config.element_size_mm),
        "@MAXIMUM_MODES@": str(int(config.maximum_modes)),
        "@RS_DIRECTION@": json.dumps(config.direction),
        "@SRS_FREQS_HZ@": json.dumps(
            [float(point.frequency_hz) for point in config.srs_points]
        ),
        "@SRS_ACCEL_G@": json.dumps(
            [float(point.acceleration_g) for point in config.srs_points]
        ),
        "@DAMPING_RATIO@": _iron_number(config.damping_ratio),
        "@MODE_COMBINATION@": json.dumps(config.mode_combination),
        "@INCLUDE_DIRECTIONAL_DEFORMATION@": (
            "True" if OUTPUT_DIRECTIONAL_DEFORMATION in config.outputs else "False"
        ),
        "@INCLUDE_EQUIVALENT_STRESS@": (
            "True" if OUTPUT_EQUIVALENT_STRESS in config.outputs else "False"
        ),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MATERIAL_ENABLED@": "True" if config.material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(config.material.label if config.material is not None else ""),
        "@MATERIAL_E_PA@": repr(float(config.material.youngs_modulus_Pa)) if config.material is not None else "0.0",
        "@MATERIAL_NU@": repr(float(config.material.poisson_ratio)) if config.material is not None else "0.0",
        "@MATERIAL_DENSITY@": repr(float(config.material.density_kg_m3)) if config.material is not None else "0.0",
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(config.material)),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(
            mesh_options, indent="    ", result_var="result"
        ),
    }
    script = _SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    allowed_leftover = ["@ROUND_DIR@"]
    unexpected = [token for token in leftover if token not in allowed_leftover]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical setup 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical setup 不是 ASCII")
    return script


def render_modal_shock_readback() -> str:
    """Render the ASCII IronPython 2.7 readback script."""

    script = _READBACK_TEMPLATE
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical readback 不是 ASCII")
    return script


_JOURNAL_TEMPLATE = r'''# CAE-AUTO Workbench journal: Modal -> Response Spectrum linked systems. ASCII only.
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

    before = system_names()
    ImportFile(FilePath=GEOM_FILE)
    after = system_names()
    created = [name for name in after if name not in before]
    log("ImportFile new systems=" + repr(created))
    if not created:
        raise RuntimeError("ImportFile did not create a geometry system")
    geom_sys = GetSystem(Name=created[0])

    modal_tpl = GetTemplate(TemplateName="Modal", Solver="ANSYS")
    modal = GetSystem(Name=modal_tpl.CreateSystem().Name)
    log("[OK] created modal system " + unicode(modal.Name))
    src = geom_sys.GetComponent(Name="Geometry")
    dst = modal.GetComponent(Name="Geometry")
    CreateSharesConnection(ReplaceComponent=dst, ComponentToShare=src)
    log("[OK] geometry shared into modal system")
    Save(FilePath=PROJ, Overwrite=True)
    modal.Update()
    log("[OK] modal geometry update completed in %.1fs" % (time.time() - t0))
    Save(FilePath=PROJ, Overwrite=True)
    write_text(os.path.join(ROUND_DIR, "workbench_modal_system.txt"), unicode(modal.Name))

    rs_tpl = GetTemplate(TemplateName="Response Spectrum", Solver="ANSYS")
    returned = CreateSystemFromTemplateAndSystem(Template=rs_tpl, System=modal)
    log("CreateSystemFromTemplateAndSystem returned %r" % (returned,))
    rs_name = unicode(returned).rsplit(":", 1)[-1].strip()
    rs = GetSystem(Name=rs_name)
    log("[OK] created linked response spectrum system " + unicode(rs.Name))
    log("systems now=" + repr(system_names()))
    log_components(modal, "modal")
    log_components(rs, "rs")
    write_text(
        os.path.join(ROUND_DIR, "workbench_link.txt"),
        "link_method=CreateSystemFromTemplateAndSystem\nreturned=%s\nmodal=%s\nrs=%s\n"
        % (returned, modal.Name, rs.Name),
    )
    Save(FilePath=PROJ, Overwrite=True)

    model = rs.GetContainer(ComponentName="Model")
    if model is None:
        model = modal.GetContainer(ComponentName="Model")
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

    t1 = time.time()
    modal.Update()
    log("[OK] modal.Update (solve/persist) completed in %.1fs" % (time.time() - t1))
    Save(FilePath=PROJ, Overwrite=True)
    t2 = time.time()
    rs.Update()
    log("[OK] rs.Update (solve/persist) completed in %.1fs" % (time.time() - t2))
    Save(FilePath=PROJ, Overwrite=True)

    readback_code = read_text(os.path.join(ROUND_DIR, READBACK_NAME))
    model.SendCommand(Language="Python", Command=readback_code)
    log("[..] readback script sent, chars=%d" % len(readback_code))
    got = wait_for(os.path.join(ROUND_DIR, "results_after_update.json"), SETUP_TIMEOUT_S)
    log("readback file present=%r" % (got,))
    if not got:
        raise RuntimeError("readback results_after_update.json not written within SETUP_TIMEOUT_S")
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


def _iron_path(value: str | Path) -> str:
    text = str(value)
    if not text.isascii():
        raise ValueError(f"Workbench 批处理路径必须为 ASCII: {text!r}")
    return json.dumps(text)


def render_modal_shock_journal(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    setup_script_name: str = "mech_setup.py",
    readback_script_name: str = "mech_readback.py",
    setup_timeout_s: int = 1200,
) -> str:
    """Render the Workbench-level linked Modal -> Response Spectrum journal."""
    replacements = {
        "@ROUND_DIR@": _iron_path(Path(round_dir).resolve()),
        "@GEOM_FILE@": _iron_path(Path(geometry_file).resolve()),
        "@SETUP_NAME@": _iron_path(setup_script_name),
        "@READBACK_NAME@": _iron_path(readback_script_name),
        "@SETUP_TIMEOUT_S@": str(int(setup_timeout_s)),
    }
    journal = _JOURNAL_TEMPLATE
    for token, value in replacements.items():
        journal = journal.replace(token, value)
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", journal)))
    if leftover:
        raise RuntimeError(f"生成的 Workbench journal 含未替换占位符: {leftover!r}")
    if not journal.isascii():
        raise RuntimeError("生成的 Workbench journal 不是 ASCII")
    return journal


def run_modal_shock_linked(
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    config: ModalShockSetup,
    mesh_options: MeshOptions | None = None,
    timeout_s: int = 2400,
    setup_timeout_s: int = 1200,
    lease_timeout_s: float | None = None,
    version: str = "252",
    input_prepared: bool = False,
) -> WorkbenchBatchResult:
    """Run linked Modal -> Response Spectrum under the shared ``SolverLease``.

    Equivalent to the shared Workbench batch runner but creates two systems in
    Workbench (Modal then linked Response Spectrum) via
    ``CreateSystemFromTemplateAndSystem``.  Fresh ASCII run directory, same
    lease file, stdout/stderr capture, timeout/kill, and DONE/FAILED markers.
    """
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
    if not input_prepared:
        run_dir.mkdir(parents=True)
        input_dir = run_dir / "input"
        input_dir.mkdir()
        staged_name = geometry.name if geometry.name.isascii() else f"model{geometry.suffix.lower()}"
        staged_geometry = input_dir / staged_name
        shutil.copy2(geometry, staged_geometry)

    def substitute(text: str) -> str:
        return text.replace("@ROUND_DIR@", str(run_dir).replace("\\", "\\\\"))

    write_runner_scripts(
        run_dir,
        setup_text=substitute(render_modal_shock_setup(config, mesh_options=mesh_options)),
        readback_text=substitute(render_modal_shock_readback()),
        journal_text=render_modal_shock_journal(
            run_dir,
            geometry_file=staged_geometry,
            setup_timeout_s=setup_timeout_s,
        ),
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
