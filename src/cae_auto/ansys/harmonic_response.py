"""Project-owned Modal -> Harmonic Response (MSUP) Mechanical scripts.

The project's serialized Workbench runner owns the ANSYS launch and project
creation.  This module supplies only the Mechanical-side setup/readback code
for a fresh project created from the ``Harmonic Response`` template.

The template contains a single Harmonic analysis named ``Harmonic Response``
with ``AnalysisType == "Harmonic"`` and an ``InitialCondition`` child.  In the
Mechanical model this module adds the upstream Modal analysis with
``Model.AddModalAnalysis()`` and links it through
``InitialCondition.ModalEnvironmentHarmonicIC``.  Modal order, harmonic
frequency range/solution intervals and the harmonic damping ratio are written
explicitly and read back; the mesh disables adaptive sizing before assigning
``ElementSize`` exactly like the project's random-vibration template.

Only the standalone MSUP chain (fresh Modal -> Harmonic) is implemented here.
Pre-stressed harmonic and workflow chains remain external interface points.
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
import re
from dataclasses import dataclass

from .mechanical_static import SingleMaterialOverride
from .mesh_script import MeshOptions, render_mesh_block


OUTPUT_TOTAL_DEFORMATION = "total_deformation"
OUTPUT_EQUIVALENT_STRESS = "equivalent_stress"
ALLOWED_OUTPUTS = (OUTPUT_TOTAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS)
ALLOWED_EXCITATION_TYPES = ("force", "pressure")
DEFAULT_FORCE_DIRECTION_AXIS = "Y"


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class HarmonicResponseSetup:
    """Explicit inputs for one standalone Modal -> Harmonic (MSUP) setup.

    ``excitation_type`` is ``force`` (amplitude in N on a face selection) or
    ``pressure`` (amplitude in Pa).  The v1 contract's harmonic excitation has
    no direction field; a harmonic ``force`` is therefore applied along the
    global positive ``force_direction_axis`` (default +Y) and the choice is
    recorded in the result JSON.  ``points`` is the number of frequency
    solution points; Mechanical stores ``SolutionIntervals = points - 1`` for
    the linear frequency sweep.
    """

    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    excitation_type: str
    excitation_face_ids: tuple[int, ...]
    excitation_amplitude: float
    excitation_phase_deg: float
    start_hz: float
    end_hz: float
    points: int
    damping_ratio: float
    element_size_mm: float
    maximum_modes: int = 6
    result_prefix: str = "harmonic"
    outputs: tuple[str, ...] = (OUTPUT_TOTAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS)
    force_direction_axis: str = DEFAULT_FORCE_DIRECTION_AXIS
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

        if self.excitation_type not in ALLOWED_EXCITATION_TYPES:
            raise ValueError(
                f"excitation_type 必须是 {ALLOWED_EXCITATION_TYPES!r} 之一，实际为 {self.excitation_type!r}"
            )
        if not isinstance(self.excitation_face_ids, tuple) or not self.excitation_face_ids:
            raise ValueError("excitation_face_ids 必须是非空 tuple")
        if any(not _is_int(face_id) or face_id < 0 for face_id in self.excitation_face_ids):
            raise ValueError("excitation_face_ids 必须只含非负整数")
        if len(set(self.excitation_face_ids)) != len(self.excitation_face_ids):
            raise ValueError("excitation_face_ids 不能重复")
        if not _is_finite_number(self.excitation_amplitude) or float(self.excitation_amplitude) <= 0.0:
            raise ValueError(
                f"excitation_amplitude 必须是有限正数，实际为 {self.excitation_amplitude!r}"
            )
        if not _is_finite_number(self.excitation_phase_deg):
            raise ValueError(
                f"excitation_phase_deg 必须是有限数，实际为 {self.excitation_phase_deg!r}"
            )
        if self.excitation_type == "pressure" and abs(float(self.excitation_phase_deg)) > 1.0e-12:
            raise ValueError(
                "v252 harmonic Pressure.PhaseAngle 为只读属性（probe api_probe04），"
                "当前只支持 pressure phase_deg=0；非零 pressure phase 尚未打通"
            )
        if not _is_finite_number(self.start_hz) or float(self.start_hz) <= 0.0:
            raise ValueError(f"start_hz 必须是有限正数，实际为 {self.start_hz!r}")
        if not _is_finite_number(self.end_hz) or float(self.end_hz) <= 0.0:
            raise ValueError(f"end_hz 必须是有限正数，实际为 {self.end_hz!r}")
        if float(self.end_hz) < float(self.start_hz):
            raise ValueError(
                f"end_hz 不能小于 start_hz：{self.end_hz!r} < {self.start_hz!r}"
            )
        if not _is_int(self.points) or self.points < 2 or self.points > 1000:
            raise ValueError(f"points 必须是 2..1000 的整数，实际为 {self.points!r}")
        if (
            not _is_finite_number(self.damping_ratio)
            or not (0.0 < float(self.damping_ratio) < 1.0)
        ):
            raise ValueError(
                f"damping_ratio 必须在 (0, 1) 内，实际为 {self.damping_ratio!r}"
            )
        if not _is_finite_number(self.element_size_mm) or float(self.element_size_mm) <= 0.0:
            raise ValueError(f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}")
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
        if self.force_direction_axis not in ("X", "Y", "Z"):
            raise ValueError(
                f"force_direction_axis 必须是 X/Y/Z 之一，实际为 {self.force_direction_axis!r}"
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


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Modal -> Harmonic Response (MSUP) setup (IronPython 2.7)."""
import json
import math
import os
import re
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
EXCITATION_TYPE = @EXCITATION_TYPE@
EXCITATION_FACE_IDS = @EXCITATION_FACE_IDS@
EXCITATION_AMPLITUDE = @EXCITATION_AMPLITUDE@
EXCITATION_PHASE_DEG = @EXCITATION_PHASE_DEG@
FORCE_DIRECTION_AXIS = @FORCE_DIRECTION_AXIS@
START_HZ = @START_HZ@
END_HZ = @END_HZ@
POINTS = @POINTS@
SOLUTION_INTERVALS = @SOLUTION_INTERVALS@
DAMPING_RATIO = @DAMPING_RATIO@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
MAXIMUM_MODES = @MAXIMUM_MODES@
INCLUDE_TOTAL_DEFORMATION = @INCLUDE_TOTAL_DEFORMATION@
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
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
MLOG_PATH = os.path.join(RD, "mech_log.txt")

RES = {}
INFO = {}
DATA = {}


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
        fh.write(clean(text).encode("utf-8"))
    finally:
        fh.close()


def write_json(name, data):
    write_text(
        os.path.join(RD, name),
        json.dumps(data, ensure_ascii=True, sort_keys=True),
    )


def mlog(text):
    fh = open(MLOG_PATH, "a")
    try:
        fh.write((clean(text) + u"\n").encode("utf-8"))
    finally:
        fh.close()


def require_solved(obj, label):
    state = state_of(obj)
    if state != "Solved":
        raise Exception("%s is not Solved: %s" % (label, state))


def amplitude_is_true(value):
    if value is True:
        return True
    return clean(value).lower() in ("true", "1")


def first_float(text):
    match = re.search(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?", clean(text))
    if not match:
        raise Exception("cannot parse numeric value from %r" % (clean(text),))
    value = float(match.group(0))
    if value != value or value == float("inf") or value == float("-inf"):
        raise Exception("non-finite numeric value %r" % (clean(text),))
    return value


def close_enough(a, b, rel=1.0e-6, abs_tol=1.0e-9):
    return abs(float(a) - float(b)) <= max(abs_tol, rel * max(abs(float(a)), abs(float(b))))


def material_state(material):
    data = material.GetAsDictionary()
    iso = data["Isotropic Elasticity"]
    return {
        "workbench_material": clean(material.Name),
        "youngs_modulus_Pa": float(iso["Young's Modulus"][1][0]),
        "poisson_ratio": float(iso["Poisson's Ratio"][1][0]),
        "density_kg_m3": float(data["Density"]["Density"][1][0]),
    }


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


def configure_material(model):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    active_bodies = []
    for index in ACTIVE_BODY_INDICES:
        if index < 0 or index >= len(bodies):
            raise Exception("active body index %d out of range (body count %d)" % (index, len(bodies)))
        active_bodies.append(bodies[index])
    material_names = sorted(set([clean(body.Material) for body in active_bodies]))
    if len(material_names) != 1:
        raise Exception(
            "material scope requires one pre-existing material on active bodies, got %r"
            % material_names
        )
    materials = list(
        model.Materials.GetChildren(DataModelObjectCategory.Material, True)
    )
    matches = [m for m in materials if clean(m.Name) == material_names[0]]
    if len(matches) != 1:
        raise Exception(
            "cannot uniquely resolve material %r (matches=%d)"
            % (material_names[0], len(matches))
        )
    material = matches[0]
    before = material_state(material)
    RES["material_before_override"] = json.dumps(
        before, ensure_ascii=True, sort_keys=True
    )
    if not MATERIAL_ENABLED:
        RES["material_mode"] = "model_default_unmodified"
        RES["material_applied"] = json.dumps(
            before, ensure_ascii=True, sort_keys=True
        )
        return
    eda = material.GetEngineeringDataMaterial()
    mp = eda.MaterialProperties
    hit_density = False
    hit_elasticity = False
    for index in range(int(mp.Count)):
        prop = mp.Item[index]
        pname = clean(prop.Name)
        if pname == "Density":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(
                0, float(MATERIAL_DENSITY)
            )
            hit_density = True
        elif pname == "Elasticity":
            prop.MaterialPropertyDatas.Item[0].Variables.Item[0].SetDoubleData(
                0, float(MATERIAL_E_PA)
            )
            prop.MaterialPropertyDatas.Item[0].Variables.Item[1].SetDoubleData(
                0, float(MATERIAL_NU)
            )
            hit_elasticity = True
    if not hit_density or not hit_elasticity:
        raise Exception(
            "material property objects missing: density=%s elasticity=%s"
            % (hit_density, hit_elasticity)
        )
    model.Materials.RefreshMaterials()
    after = material_state(material)
    if not close_enough(after["density_kg_m3"], float(MATERIAL_DENSITY)):
        raise Exception(
            "density verification failed: %r vs %r"
            % (after["density_kg_m3"], MATERIAL_DENSITY)
        )
    if not close_enough(after["youngs_modulus_Pa"], float(MATERIAL_E_PA)):
        raise Exception(
            "Young modulus verification failed: %r vs %r"
            % (after["youngs_modulus_Pa"], MATERIAL_E_PA)
        )
    if abs(after["poisson_ratio"] - float(MATERIAL_NU)) > 1e-9:
        raise Exception(
            "Poisson ratio verification failed: %r vs %r"
            % (after["poisson_ratio"], MATERIAL_NU)
        )
    RES["material_mode"] = "modified_single_material_in_place"
    RES["material_requested_label"] = MATERIAL_LABEL
    RES["material_applied"] = json.dumps(
        after, ensure_ascii=True, sort_keys=True
    )


def all_analyses():
    return list(model.GetChildren(DataModelObjectCategory.Analysis, True))


def select_analyses():
    before = all_analyses()
    RES["analysis_names_before_modal_creation"] = " | ".join(
        [clean(item.Name) for item in before]
    )
    harmonics = [
        item for item in before
        if clean(getattr(item, "AnalysisType", "")) == "Harmonic"
    ]
    if len(harmonics) != 1:
        raise Exception(
            "expected exactly one Harmonic analysis from the Harmonic Response template, got %d"
            % len(harmonics)
        )
    harmonic = harmonics[0]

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
    RES["harmonic_name"] = clean(harmonic.Name)
    RES["harmonic_analysis_type"] = clean(getattr(harmonic, "AnalysisType", ""))
    RES["harmonic_analysis_kind"] = kind_of(harmonic)
    return modal, harmonic


def link_modal_to_harmonic(modal, harmonic):
    conditions = [
        child for child in harmonic.Children if kind_of(child) == "InitialCondition"
    ]
    if len(conditions) != 1:
        raise Exception(
            "expected exactly one harmonic InitialCondition, got %d"
            % len(conditions)
        )
    condition = conditions[0]
    before = None
    try:
        before = condition.ModalEnvironmentHarmonicIC
    except Exception as exc:
        raise Exception("cannot read ModalEnvironmentHarmonicIC: %r" % (exc,))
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
        condition.ModalEnvironmentHarmonicIC = modal
        RES["initial_condition_link_mode"] = "set ModalEnvironmentHarmonicIC"

    linked = condition.ModalEnvironmentHarmonicIC
    if linked is None:
        raise Exception("InitialCondition.ModalEnvironmentHarmonicIC is still None after linking")
    linked_type = clean(getattr(linked, "AnalysisType", ""))
    linked_name = clean(linked.Name)
    if linked_type != "Modal" or linked_name != clean(modal.Name):
        raise Exception(
            "InitialCondition link verification failed: name=%r type=%r"
            % (linked_name, linked_type)
        )
    RES["initial_condition_name_after"] = clean(condition.Name)
    RES["initial_condition_link_property"] = "ModalEnvironmentHarmonicIC"
    RES["initial_condition_link_name"] = linked_name
    RES["initial_condition_link_type"] = linked_type
    RES["initial_condition_state"] = state_of(condition)


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(
        SelectionTypeEnum.GeometryEntities
    )
    selection.Ids = [int(item) for item in ids]
    return selection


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
    RES["fixed_owner_analysis"] = clean(modal.Name)
    RES["fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])
    RES["fixed_support_state"] = fixed_state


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
    # Modal damping is recorded as a best-effort auxiliary setting; the solver
    # damping used by MSUP is the harmonic AnalysisSettings.DampingRatio.
    try:
        settings.DampingRatio = float(DAMPING_RATIO)
        RES["modal_damping_ratio_read"] = clean(settings.DampingRatio)
        RES["modal_damping_ratio_set"] = "1"
    except Exception as exc:
        RES["modal_damping_ratio_set"] = "0"
        RES["modal_damping_ratio_error"] = repr(exc)


def configure_harmonic_settings(harmonic):
    settings = harmonic.AnalysisSettings
    settings.RangeMinimum = Quantity(float(START_HZ), "Hz")
    settings.RangeMaximum = Quantity(float(END_HZ), "Hz")
    settings.SolutionIntervals = int(SOLUTION_INTERVALS)
    actual_min = settings.RangeMinimum
    actual_max = settings.RangeMaximum
    actual_intervals = settings.SolutionIntervals
    RES["harmonic_range_minimum_requested"] = str(float(START_HZ))
    RES["harmonic_range_maximum_requested"] = str(float(END_HZ))
    RES["harmonic_solution_intervals_requested"] = str(int(SOLUTION_INTERVALS))
    RES["harmonic_range_minimum_read"] = clean(actual_min)
    RES["harmonic_range_maximum_read"] = clean(actual_max)
    RES["harmonic_solution_intervals_read"] = clean(actual_intervals)
    if not close_enough(first_float(actual_min), float(START_HZ)):
        raise Exception("RangeMinimum verification failed: requested %r got %r" % (START_HZ, actual_min))
    if not close_enough(first_float(actual_max), float(END_HZ)):
        raise Exception("RangeMaximum verification failed: requested %r got %r" % (END_HZ, actual_max))
    if int(actual_intervals) != int(SOLUTION_INTERVALS):
        raise Exception(
            "SolutionIntervals verification failed: requested %s got %s"
            % (SOLUTION_INTERVALS, actual_intervals)
        )
    try:
        settings.DampingRatio = float(DAMPING_RATIO)
        RES["harmonic_damping_property"] = "AnalysisSettings.DampingRatio"
        RES["harmonic_damping_ratio_requested"] = str(float(DAMPING_RATIO))
        RES["harmonic_damping_ratio_read"] = clean(settings.DampingRatio)
        if not close_enough(first_float(settings.DampingRatio), float(DAMPING_RATIO)):
            raise Exception(
                "DampingRatio verification failed: requested %r got %r"
                % (DAMPING_RATIO, settings.DampingRatio)
            )
    except Exception:
        raise
    try:
        RES["harmonic_damping_define_by_read"] = clean(settings.DampingDefineBy)
    except Exception as exc:
        RES["harmonic_damping_define_by_read"] = "ERR:" + repr(exc)
    try:
        RES["harmonic_damping_ratio_readback_status"] = "OK"
    except Exception:
        pass
    try:
        settings.ClusterResults = False
        RES["harmonic_cluster_results_read"] = clean(settings.ClusterResults)
    except Exception as exc:
        RES["harmonic_cluster_results_error"] = repr(exc)
    for name in ("FrequencySpacing", "StoreResultsAtAllFrequencies"):
        try:
            RES["harmonic_" + name.lower() + "_read"] = clean(getattr(settings, name))
        except Exception as exc:
            RES["harmonic_" + name.lower() + "_read"] = "ERR:" + repr(exc)


def configure_force(harmonic):
    force = harmonic.AddForce()
    force.Location = make_selection(EXCITATION_FACE_IDS)
    force.DefineBy = LoadDefineBy.Components
    components = {"X": 0.0, "Y": 0.0, "Z": 0.0}
    components[FORCE_DIRECTION_AXIS] = float(EXCITATION_AMPLITUDE)
    phase_angle = float(EXCITATION_PHASE_DEG)
    for axis in ("X", "Y", "Z"):
        variable = getattr(force, axis + "Component").Output
        if variable is None:
            raise Exception("%sComponent has no output variable" % axis)
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(components[axis]), "N")]
    # Global force phase is carried by the active component's phase angle.
    if abs(phase_angle) > 1.0e-12:
        phase_variable = getattr(force, FORCE_DIRECTION_AXIS + "PhaseAngle").Output
        if phase_variable is None:
            raise Exception("%sPhaseAngle has no output variable" % FORCE_DIRECTION_AXIS)
        try:
            phase_variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        phase_variable.DiscreteValues = [Quantity(phase_angle, "deg")]
    DATA["excitation"] = force
    RES["excitation_kind"] = kind_of(force)
    RES["excitation_name"] = clean(force.Name)
    RES["excitation_type"] = "force"
    RES["excitation_face_ids"] = " | ".join([str(item) for item in EXCITATION_FACE_IDS])
    RES["excitation_define_by"] = clean(force.DefineBy)
    RES["excitation_direction_axis"] = FORCE_DIRECTION_AXIS
    RES["excitation_amplitude_requested"] = str(float(EXCITATION_AMPLITUDE))
    RES["excitation_phase_deg_requested"] = str(phase_angle)
    RES["excitation_component_X"] = clean(force.XComponent)
    RES["excitation_component_Y"] = clean(force.YComponent)
    RES["excitation_component_Z"] = clean(force.ZComponent)
    RES["excitation_phase_angle_X"] = clean(force.XPhaseAngle)
    RES["excitation_phase_angle_Y"] = clean(force.YPhaseAngle)
    RES["excitation_phase_angle_Z"] = clean(force.ZPhaseAngle)
    active_component = clean(getattr(force, FORCE_DIRECTION_AXIS + "Component"))
    if not close_enough(first_float(active_component), float(EXCITATION_AMPLITUDE)):
        raise Exception(
            "harmonic force component verification failed: requested %r got %r"
            % (EXCITATION_AMPLITUDE, active_component)
        )
    active_phase = clean(getattr(force, FORCE_DIRECTION_AXIS + "PhaseAngle"))
    if not close_enough(first_float(active_phase), phase_angle):
        raise Exception(
            "harmonic force phase verification failed: requested %r got %r"
            % (phase_angle, active_phase)
        )
    RES["excitation_state"] = state_of(force)
    if state_of(force) != "FullyDefined":
        raise Exception(
            "Harmonic Force state after assignment is %r, expected FullyDefined"
            % state_of(force)
        )


def configure_pressure(harmonic):
    pressure = harmonic.AddPressure()
    pressure.Location = make_selection(EXCITATION_FACE_IDS)
    pressure.Magnitude = Quantity(float(EXCITATION_AMPLITUDE), "Pa")
    phase_angle = float(EXCITATION_PHASE_DEG)
    if abs(phase_angle) > 1.0e-12:
        # Live v252 probe (api_probe04): Pressure.PhaseAngle and MagnitudeImag
        # are read-only in every LoadDefineBy mode; nonzero pressure phase is
        # rejected by the resolver/setup validator instead of silently dropped.
        raise Exception("nonzero harmonic Pressure phase is not supported: %r deg" % phase_angle)
    DATA["excitation"] = pressure
    RES["excitation_kind"] = kind_of(pressure)
    RES["excitation_name"] = clean(pressure.Name)
    RES["excitation_type"] = "pressure"
    RES["excitation_face_ids"] = " | ".join([str(item) for item in EXCITATION_FACE_IDS])
    RES["excitation_define_by"] = clean(pressure.DefineBy)
    RES["excitation_amplitude_requested"] = str(float(EXCITATION_AMPLITUDE))
    RES["excitation_phase_deg_requested"] = str(phase_angle)
    RES["excitation_magnitude_read"] = clean(pressure.Magnitude)
    RES["excitation_phase_angle_read"] = clean(getattr(pressure, "PhaseAngle", ""))
    if not close_enough(first_float(pressure.Magnitude), float(EXCITATION_AMPLITUDE)):
        raise Exception(
            "harmonic pressure magnitude verification failed: requested %r got %r"
            % (EXCITATION_AMPLITUDE, pressure.Magnitude)
        )
    if abs(first_float(getattr(pressure, "PhaseAngle", "0")) - phase_angle) > 1.0e-6:
        raise Exception(
            "harmonic pressure phase verification failed: requested %r got %r"
            % (phase_angle, getattr(pressure, "PhaseAngle", None))
        )
    RES["excitation_state"] = state_of(pressure)
    if state_of(pressure) != "FullyDefined":
        raise Exception(
            "Harmonic Pressure state after assignment is %r, expected FullyDefined"
            % state_of(pressure)
        )


def configure_excitation(harmonic):
    if EXCITATION_TYPE == "force":
        configure_force(harmonic)
    elif EXCITATION_TYPE == "pressure":
        configure_pressure(harmonic)
    else:
        raise Exception("unsupported excitation type %r" % (EXCITATION_TYPE,))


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


def configure_results(harmonic):
    solution = harmonic.Solution
    DATA["harmonic_solution"] = solution
    if INCLUDE_TOTAL_DEFORMATION:
        deformation = solution.AddTotalDeformation()
        try:
            deformation.Amplitude = True
        except Exception as exc:
            raise Exception("cannot set TotalDeformation Amplitude=True: %r" % (exc,))
        amplitude_read = getattr(deformation, "Amplitude", None)
        if not amplitude_is_true(amplitude_read):
            raise Exception(
                "TotalDeformation Amplitude readback is %r, expected True" % (clean(amplitude_read),)
            )
        DATA["total_deformation"] = deformation
        RES["total_deformation_type"] = kind_of(deformation)
        RES["total_deformation_amplitude_read"] = clean(amplitude_read)
    if INCLUDE_EQUIVALENT_STRESS:
        stress = solution.AddEquivalentStress()
        try:
            stress.Amplitude = True
        except Exception as exc:
            raise Exception("cannot set EquivalentStress Amplitude=True: %r" % (exc,))
        amplitude_read = getattr(stress, "Amplitude", None)
        if not amplitude_is_true(amplitude_read):
            raise Exception(
                "EquivalentStress Amplitude readback is %r, expected True" % (clean(amplitude_read),)
            )
        DATA["equivalent_stress"] = stress
        RES["equivalent_stress_type"] = kind_of(stress)
        RES["equivalent_stress_amplitude_read"] = clean(amplitude_read)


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
    RES[prefix + "_harmonic_state"] = state_of(DATA["harmonic"])
    RES[prefix + "_harmonic_solution_state"] = state_of(DATA["harmonic"].Solution)


def read_result_metrics(prefix, kind_name, key):
    obj = DATA.get(key)
    if obj is None:
        raise Exception("saved %s result object missing in setup state" % kind_name)
    actual_kind = kind_of(obj)
    if actual_kind != kind_name:
        raise Exception(
            "saved result object for %s has type %r, expected %r" % (key, actual_kind, kind_name)
        )
    require_solved(obj, prefix + " " + kind_name)
    amplitude_read = getattr(obj, "Amplitude", None)
    if not amplitude_is_true(amplitude_read):
        raise Exception(
            "%s Amplitude after solve is %r, expected True; refusing to treat Maximum as amplitude"
            % (kind_name, clean(amplitude_read))
        )
    RES[prefix + "_" + key + "_maximum"] = clean(obj.Maximum)
    RES[prefix + "_" + key + "_minimum"] = clean(obj.Minimum)
    try:
        RES[prefix + "_" + key + "_reported_frequency"] = clean(obj.ReportedFrequency)
    except Exception as exc:
        RES[prefix + "_" + key + "_reported_frequency"] = "ERR:" + repr(exc)
    try:
        RES[prefix + "_" + key + "_frequency"] = clean(obj.Frequency)
    except Exception as exc:
        RES[prefix + "_" + key + "_frequency"] = "ERR:" + repr(exc)
    RES[prefix + "_" + key + "_amplitude"] = clean(amplitude_read)
    RES[prefix + "_" + key + "_state"] = state_of(obj)
    maximum = first_float(obj.Maximum)
    if maximum <= 0.0 or maximum == float("inf") or maximum == float("-inf") or maximum != maximum:
        raise Exception("%s maximum is not positive finite: %r" % (kind_name, clean(obj.Maximum)))
    return maximum


def solve_and_read():
    started = time.time()
    model.Solve(True)
    driver = "model.Solve(True)"
    RES["harmonic_solution_state_after_model_solve"] = state_of(DATA["harmonic"].Solution)
    if state_of(DATA["harmonic"].Solution) != "Solved":
        DATA["harmonic"].Solution.Solve(True)
        driver = "model.Solve(True)+harmonic.Solution.Solve(True)"
    RES["solve_driver"] = driver
    RES["solve_wall_seconds"] = str(round(time.time() - started, 3))
    require_solved(DATA["modal"].Solution, "Modal.Solution")
    require_solved(DATA["harmonic"].Solution, "Harmonic.Solution")
    if state_of(DATA["modal"]) != "Solved":
        raise Exception("Modal analysis state is " + state_of(DATA["modal"]))
    if state_of(DATA["harmonic"]) != "Solved":
        raise Exception("Harmonic analysis state is " + state_of(DATA["harmonic"]))
    record_states("after_solve")
    copy_solver_log(DATA["modal"], "solve_out_modal.txt")
    copy_solver_log(DATA["harmonic"], "solve_out_harmonic.txt")
    if INCLUDE_TOTAL_DEFORMATION:
        read_result_metrics("harmonic", "TotalDeformation", "total_deformation")
    if INCLUDE_EQUIVALENT_STRESS:
        read_result_metrics("harmonic", "EquivalentStress", "equivalent_stress")


def main():
    global model
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    mlog("----- harmonic_response setup start -----")
    RES["schema_version"] = "1.0"
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via project runner"
    RES["method"] = "msup"
    RES["result_prefix"] = RESULT_PREFIX
    RES["requested_excitation_type"] = EXCITATION_TYPE
    RES["requested_excitation_amplitude"] = str(float(EXCITATION_AMPLITUDE))
    RES["requested_excitation_phase_deg"] = str(float(EXCITATION_PHASE_DEG))
    RES["requested_frequency_start_hz"] = str(float(START_HZ))
    RES["requested_frequency_end_hz"] = str(float(END_HZ))
    RES["requested_frequency_points"] = str(int(POINTS))
    RES["requested_solution_intervals"] = str(int(SOLUTION_INTERVALS))
    RES["requested_damping_ratio"] = str(float(DAMPING_RATIO))
    RES["requested_maximum_modes"] = str(int(MAXIMUM_MODES))
    RES["requested_outputs"] = " | ".join([name for name, enabled in (
        ("total_deformation", INCLUDE_TOTAL_DEFORMATION),
        ("equivalent_stress", INCLUDE_EQUIVALENT_STRESS),
    ) if enabled])
    RES["material_enabled"] = "1" if MATERIAL_ENABLED else "0"
    RES["material_requested_label"] = MATERIAL_LABEL

    modal, harmonic = select_analyses()
    DATA["modal"] = modal
    DATA["harmonic"] = harmonic
    link_modal_to_harmonic(modal, harmonic)
    configure_geometry(modal)
    configure_material(model)
    configure_modal_settings(modal)
    configure_harmonic_settings(harmonic)
    configure_excitation(harmonic)
    configure_mesh()
    configure_results(harmonic)
    record_states("initial")

    solve_and_read()

    RES["modal_solver_files_directory"] = clean(modal.SolverFilesDirectory)
    RES["harmonic_solver_files_directory"] = clean(harmonic.SolverFilesDirectory)
    record_states("final")
    if state_of(DATA["harmonic"]) != "Solved" or state_of(DATA["harmonic"].Solution) != "Solved":
        raise Exception("final harmonic state is not Solved")
    if state_of(DATA["modal"]) != "Solved" or state_of(DATA["modal"].Solution) != "Solved":
        raise Exception("final modal state is not Solved")
    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- harmonic_response setup OK -----")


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
        mlog("setup failed: " + repr(exc))
    except Exception:
        pass
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Modal -> Harmonic Response (MSUP) readback (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"@ROUND_DIR@")
OUT = {}
RESULT_KINDS = (
    "TotalDeformation",
    "DirectionalDeformation",
    "EquivalentStress",
    "EquivalentStressPSD",
)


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


def amplitude_is_true(value):
    return clean(value).lower() in ("true", "1")


def write_json(name, data):
    path = os.path.join(RD, name)
    fh = open(path, "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def try_read(prefix, name, getter):
    try:
        value = getter()
        OUT[prefix + "_" + name] = clean(value)
    except Exception as exc:
        OUT[prefix + "_" + name] = "ERR:" + repr(exc)


def main():
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = str(len(analyses))
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["body_count"] = str(len(bodies))
    OUT["body_suppressed"] = " | ".join(
        [
            "%d:%s" % (index, clean(bodies[index].Suppressed))
            for index in range(len(bodies))
        ]
    )
    mesh = model.Mesh
    try_read("mesh", "element_size_readback", lambda: mesh.ElementSize)
    try_read("mesh", "use_adaptive_sizing_readback", lambda: mesh.UseAdaptiveSizing)
    for name in ("NumberOfNodes", "NumberOfElements", "NodeCount", "ElementCount"):
        try_read("mesh", name.lower(), lambda n=name: getattr(mesh, n))

    harmonic_count = 0
    modal_count = 0
    result_counts = {}
    for analysis in analyses:
        analysis_type = clean(getattr(analysis, "AnalysisType", ""))
        if analysis_type == "Harmonic":
            prefix = "harmonic"
            harmonic_count += 1
        elif analysis_type == "Modal":
            prefix = "modal"
            modal_count += 1
        else:
            prefix = (analysis_type.lower() if analysis_type else kind_of(analysis).lower())
        OUT[prefix + "_analysis_name"] = clean(analysis.Name)
        OUT[prefix + "_analysis_type"] = analysis_type
        OUT[prefix + "_analysis_kind"] = kind_of(analysis)
        OUT[prefix + "_analysis_state"] = state_of(analysis)
        OUT[prefix + "_solution_state"] = state_of(analysis.Solution)
        try_read(prefix, "solver_files_directory", lambda a=analysis: a.SolverFilesDirectory)
        try:
            settings = analysis.AnalysisSettings
            OUT[prefix + "_settings_kind"] = kind_of(settings)
            for prop in (
                "MaximumModesToFind",
                "RangeMinimum",
                "RangeMaximum",
                "SolutionIntervals",
                "DampingRatio",
                "ConstantDampingRatio",
                "DampingDefineBy",
                "ConstantDamping",
                "FrequencySpacing",
                "StoreResultsAtAllFrequencies",
                "ClusterResults",
                "LimitSearchToRange",
                "IncludeResidualVector",
                "UserDefinedFrequencies",
            ):
                if hasattr(settings, prop):
                    try_read(prefix, "settings_" + prop, lambda s=settings, p=prop: getattr(s, p))
        except Exception as exc:
            OUT[prefix + "_settings_error"] = repr(exc)
        for child in analysis.Children:
            child_kind = kind_of(child)
            if child_kind == "InitialCondition":
                OUT[prefix + "_initial_condition_name"] = clean(child.Name)
                for prop in ("ModalEnvironmentHarmonicIC", "PreStressEnvironmentHarmonicIC"):
                    if hasattr(child, prop):
                        try:
                            linked = getattr(child, prop)
                            if linked is not None:
                                OUT[prefix + "_initial_condition_" + prop + "_name"] = clean(linked.Name)
                                OUT[prefix + "_initial_condition_" + prop + "_type"] = clean(
                                    getattr(linked, "AnalysisType", "")
                                )
                                OUT[prefix + "_initial_condition_" + prop + "_set"] = "1"
                            else:
                                OUT[prefix + "_initial_condition_" + prop + "_set"] = "0"
                        except Exception as exc:
                            OUT[prefix + "_initial_condition_" + prop + "_error"] = repr(exc)
            elif child_kind == "FixedSupport":
                OUT[prefix + "_fixed_support_state"] = state_of(child)
            elif child_kind == "Force":
                OUT[prefix + "_excitation_kind"] = child_kind
                OUT[prefix + "_excitation_name"] = clean(child.Name)
                OUT[prefix + "_excitation_state"] = state_of(child)
                try_read(prefix, "excitation_define_by", lambda c=child: c.DefineBy)
                for prop in (
                    "Magnitude",
                    "PhaseAngle",
                    "XComponent",
                    "YComponent",
                    "ZComponent",
                    "XPhaseAngle",
                    "YPhaseAngle",
                    "ZPhaseAngle",
                ):
                    if hasattr(child, prop):
                        try_read(prefix, "excitation_" + prop, lambda c=child, p=prop: getattr(c, p))
            elif child_kind == "Pressure":
                OUT[prefix + "_excitation_kind"] = child_kind
                OUT[prefix + "_excitation_name"] = clean(child.Name)
                OUT[prefix + "_excitation_state"] = state_of(child)
                try_read(prefix, "excitation_define_by", lambda c=child: c.DefineBy)
                for prop in ("Magnitude", "MagnitudeImag", "PhaseAngle"):
                    if hasattr(child, prop):
                        try_read(prefix, "excitation_" + prop, lambda c=child, p=prop: getattr(c, p))
        for child in analysis.Solution.Children:
            result_kind = kind_of(child)
            if result_kind in RESULT_KINDS:
                result_counts[prefix] = result_counts.get(prefix, 0) + 1
                key = prefix + "_result_" + result_kind
                OUT[key + "_state"] = state_of(child)
                for prop in ("Maximum", "Minimum", "ReportedFrequency", "Frequency", "Amplitude"):
                    if hasattr(child, prop):
                        try_read(key, prop, lambda c=child, p=prop: getattr(c, p))

    OUT["harmonic_analysis_count"] = str(harmonic_count)
    OUT["modal_analysis_count"] = str(modal_count)
    if harmonic_count != 1:
        OUT.setdefault("analysis_error", "expected one Harmonic analysis, got %d" % harmonic_count)
    if modal_count != 1:
        OUT.setdefault("analysis_error", "expected one Modal analysis, got %d" % modal_count)
    if OUT.get("harmonic_analysis_state") != "Solved":
        OUT.setdefault("analysis_error", "harmonic analysis state is %r" % OUT.get("harmonic_analysis_state"))
    if OUT.get("harmonic_solution_state") != "Solved":
        OUT.setdefault("analysis_error", "harmonic solution state is %r" % OUT.get("harmonic_solution_state"))
    if OUT.get("modal_analysis_state") != "Solved":
        OUT.setdefault("analysis_error", "modal analysis state is %r" % OUT.get("modal_analysis_state"))
    if OUT.get("modal_solution_state") != "Solved":
        OUT.setdefault("analysis_error", "modal solution state is %r" % OUT.get("modal_solution_state"))
    OUT["harmonic_result_count"] = str(result_counts.get("harmonic", 0))
    if result_counts.get("harmonic", 0) < 1:
        OUT.setdefault("analysis_error", "harmonic has no result objects after update")
    setup_path = os.path.join(RD, "results.json")
    requested_outputs = []
    if not os.path.isfile(setup_path):
        OUT.setdefault("analysis_error", "setup results.json missing for requested_outputs check")
    else:
        fh = open(setup_path, "rb")
        try:
            setup_payload = fh.read().decode("utf-8")
        finally:
            fh.close()
        setup_data = json.loads(setup_payload)
        requested_text = clean(setup_data.get("requested_outputs", ""))
        requested_outputs = [item.strip() for item in requested_text.split("|") if item.strip()]
        if not requested_outputs:
            OUT.setdefault("analysis_error", "setup results.json requested_outputs is empty")
        for name in requested_outputs:
            if name not in ("total_deformation", "equivalent_stress"):
                OUT.setdefault("analysis_error", "unsupported requested output %r" % (name,))
    OUT["requested_outputs"] = " | ".join(requested_outputs)
    OUT["harmonic_requested_outputs"] = " | ".join(requested_outputs)
    for output_name, result_kind in (
        ("total_deformation", "TotalDeformation"),
        ("equivalent_stress", "EquivalentStress"),
    ):
        if output_name not in requested_outputs:
            continue
        key = "harmonic_result_" + result_kind
        if OUT.get(key + "_state") != "Solved":
            OUT.setdefault("analysis_error", "%s result is not Solved" % (result_kind,))
            continue
        maximum_text = clean(OUT.get(key + "_Maximum", ""))
        if not maximum_text or maximum_text.startswith("ERR"):
            OUT.setdefault("analysis_error", "%s Maximum is empty or unreadable" % (result_kind,))
        if not amplitude_is_true(OUT.get(key + "_Amplitude", "")):
            OUT.setdefault(
                "analysis_error",
                "%s Amplitude readback is %r, expected True; refusing to treat Maximum as amplitude"
                % (result_kind, clean(OUT.get(key + "_Amplitude", ""))),
            )

    try:
        materials = list(
            model.Materials.GetChildren(DataModelObjectCategory.Material, True)
        )
        records = []
        for material in materials:
            data = material.GetAsDictionary()
            iso = data["Isotropic Elasticity"]
            records.append(
                {
                    "name": clean(material.Name),
                    "youngs_modulus_Pa": float(iso["Young's Modulus"][1][0]),
                    "poisson_ratio": float(iso["Poisson's Ratio"][1][0]),
                    "density_kg_m3": float(data["Density"]["Density"][1][0]),
                }
            )
        OUT["materials_json"] = json.dumps(records, ensure_ascii=True, sort_keys=True)
        OUT["material_count"] = str(len(records))
    except Exception as exc:
        OUT["materials_error"] = repr(exc)


try:
    main()
    if OUT.get("error") or OUT.get("analysis_error") or OUT.get("materials_error"):
        OUT["readback_status"] = "FAIL"
        if not OUT.get("error"):
            OUT["error"] = (
                OUT.get("analysis_error")
                or OUT.get("materials_error")
                or "readback validation failed"
            )
    else:
        OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


def _iron_number(value: float) -> str:
    return repr(float(value))


def render_harmonic_response_setup(
    config: HarmonicResponseSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render an ASCII IronPython 2.7 Mechanical setup script."""

    config.validate()
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@EXCITATION_TYPE@": json.dumps(config.excitation_type),
        "@EXCITATION_FACE_IDS@": json.dumps(list(config.excitation_face_ids)),
        "@EXCITATION_AMPLITUDE@": _iron_number(config.excitation_amplitude),
        "@EXCITATION_PHASE_DEG@": _iron_number(config.excitation_phase_deg),
        "@FORCE_DIRECTION_AXIS@": json.dumps(config.force_direction_axis),
        "@START_HZ@": _iron_number(config.start_hz),
        "@END_HZ@": _iron_number(config.end_hz),
        "@POINTS@": str(int(config.points)),
        "@SOLUTION_INTERVALS@": str(int(config.points) - 1),
        "@DAMPING_RATIO@": _iron_number(config.damping_ratio),
        "@ELEMENT_SIZE_MM@": _iron_number(config.element_size_mm),
        "@MAXIMUM_MODES@": str(int(config.maximum_modes)),
        "@INCLUDE_TOTAL_DEFORMATION@": (
            "True" if OUTPUT_TOTAL_DEFORMATION in config.outputs else "False"
        ),
        "@INCLUDE_EQUIVALENT_STRESS@": (
            "True" if OUTPUT_EQUIVALENT_STRESS in config.outputs else "False"
        ),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MATERIAL_ENABLED@": "True" if config.material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(
            config.material.label if config.material is not None else ""
        ),
        "@MATERIAL_E_PA@": _iron_number(
            config.material.youngs_modulus_Pa if config.material is not None else 0.0
        ),
        "@MATERIAL_NU@": _iron_number(
            config.material.poisson_ratio if config.material is not None else 0.0
        ),
        "@MATERIAL_DENSITY@": _iron_number(
            config.material.density_kg_m3 if config.material is not None else 0.0
        ),
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(config.material)),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(
            mesh_options, indent="    ", result_var="result"
        ),
    }
    script = _SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical setup 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical setup 不是 ASCII")
    return script


def render_harmonic_response_readback() -> str:
    """Render the ASCII IronPython 2.7 readback script."""

    script = _READBACK_TEMPLATE
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical readback 不是 ASCII")
    return script
