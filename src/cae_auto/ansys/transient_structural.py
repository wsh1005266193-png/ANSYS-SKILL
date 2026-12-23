"""Project-owned Transient Structural Mechanical scripts for ANSYS v252.

The project's serialized Workbench runner owns the ANSYS launch, project
creation and solve persistence.  This module supplies only the Mechanical-side
setup/readback code and a pure configuration object.

Live v252 probe facts (``phase1_transient_probe`` runs api01, link01, damp01,
directapi01):

* Template ``"Transient Structural"`` already contains one analysis whose
  ``AnalysisType`` is ``"Transient"`` (no ``AddTransientStructuralAnalysis``
  call is required, though the API exists).
* ``Model.AddModalAnalysis()`` creates the upstream Modal analysis; the link is
  ``InitialCondition.ModalEnvironmentTransientMSUPIC`` on the
  ``InitialCondition`` leaf inside the transient ``InitialConditions`` group
  (the group itself is not the condition holder).  Setting the link renames
  the condition to ``"Modal (Modal)"`` and the transient settings show
  ``Expansion=ModalSolution``.
* The MSUP transient analysis must inherit its constraints from the upstream
  Modal analysis: adding a ``FixedSupport`` to the transient analysis (in
  addition to the Modal one) left the transient ``FixedSupport`` UnderDefined
  and the whole transient analysis unsolvable (probes msup01, msup04).  With
  the FixedSupport only on Modal, the transient has only
  ``InitialConditions``/``AnalysisSettings``/``Force`` children and solves.
* The shared runner's ``target.Update()`` after ``model.Exit()`` does not
  trigger a new Mechanical solve (msup04/msup05: 0.0 s, state NotSolved);
  ``model.Solve(True)`` inside the setup script is required (as in
  ``modal_random.py``), after which the readback verifies Solved states.
* Transient ``AnalysisSettings`` exposes writable
  ``StepEndTime/TimeStep/InitialTimeStep/MaximumTimeStep/MinimumTimeStep`` and
  ``ConstantDampingRatio``.  Modal damping properties are read-only
  (parameterized) in this template.
* ``AnalysisSettings.SolutionMethod`` is read-only in the template
  (``ModeSuperposition``); assigning ``HarmonicMethod.Full`` raises
  ``ValueError: This property is parameterized and is read-only.``.  Direct
  integration is therefore NOT exposed by v1 (method=direct is rejected).
* Time-history force: after ``Force.DefineBy = LoadDefineBy.Components`` each
  of ``XComponent/YComponent/ZComponent`` exposes a ``Field`` whose
  ``Inputs[0]`` is Time (s) and whose ``Output`` is Force (N) at the face
  centroid; ``Force.Magnitude`` becomes ``None`` when DefineBy is Components.
* Time-history pressure: ``Pressure.Magnitude`` is a ``Field`` whose
  ``Inputs[0]`` is Time (s) and whose ``Output`` is Pressure (Pa).
* Results: ``Solution.AddTotalDeformation()`` and
  ``Solution.AddEquivalentStress()`` expose ``Maximum``, ``Minimum``,
  ``MaximumOfMaximumOverTime``, ``MinimumOfMinimumOverTime``,
  ``MaximumOccursOn`` and ``CalculateTimeHistory``.
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
import re
from dataclasses import dataclass

from .mechanical_static import SingleMaterialOverride
from .mesh_script import MeshOptions, render_mesh_block

METHOD_MSUP = "msup"
METHOD_DIRECT = "direct"
EXCITATION_FORCE = "force"
EXCITATION_PRESSURE = "pressure"
DEFAULT_MAXIMUM_MODES = 6
DEFAULT_FORCE_DIRECTION = (0.0, 1.0, 0.0)


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class TransientHistoryPoint:
    """One time-history table row: time in s and value in N or Pa."""

    time_s: float
    value: float

    def __post_init__(self) -> None:
        if not _is_finite_number(self.time_s) or float(self.time_s) < 0.0:
            raise ValueError(
                f"TransientHistoryPoint.time_s 必须是有限非负数，实际为 {self.time_s!r}"
            )
        if not _is_finite_number(self.value):
            raise ValueError(
                f"TransientHistoryPoint.value 必须是有限数，实际为 {self.value!r}"
            )


@dataclass(frozen=True)
class TransientExcitationSetup:
    """Resolved face selection plus one time-history excitation."""

    type: str
    face_ids: tuple[int, ...]
    history: tuple[TransientHistoryPoint, ...]

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if self.type not in (EXCITATION_FORCE, EXCITATION_PRESSURE):
            raise ValueError(
                f"excitation.type 必须是 force/pressure，实际为 {self.type!r}"
            )
        if not isinstance(self.face_ids, tuple) or not self.face_ids:
            raise ValueError("excitation.face_ids 必须是非空 tuple")
        if any(not _is_int(face_id) or face_id < 0 for face_id in self.face_ids):
            raise ValueError("excitation.face_ids 必须只含非负整数")
        if len(set(self.face_ids)) != len(self.face_ids):
            raise ValueError("excitation.face_ids 不能重复")

        if not isinstance(self.history, tuple) or len(self.history) < 2:
            raise ValueError("excitation.history 必须是至少含 2 个点的 tuple")
        if any(not isinstance(point, TransientHistoryPoint) for point in self.history):
            raise ValueError("excitation.history 的每个元素都必须是 TransientHistoryPoint")
        if float(self.history[0].time_s) != 0.0:
            raise ValueError(
                "excitation.history 必须从 time_s=0 开始，"
                f"实际首点为 {self.history[0].time_s!r}"
            )
        for previous, current in zip(self.history, self.history[1:]):
            if float(current.time_s) <= float(previous.time_s):
                raise ValueError(
                    "excitation.history.time_s 必须严格递增："
                    f"{previous.time_s!r} -> {current.time_s!r}"
                )
        if self.type == EXCITATION_PRESSURE:
            negative = [
                (index, point.value)
                for index, point in enumerate(self.history)
                if float(point.value) < 0.0
            ]
            if negative:
                raise ValueError(
                    f"pressure 时间历程的 value 不能为负：{negative!r}"
                )


@dataclass(frozen=True)
class TransientStructuralSetup:
    """Explicit inputs for one v252 Transient Structural (MSUP) setup."""

    method: str
    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    excitation: TransientExcitationSetup
    end_time_s: float
    time_step_s: float
    damping_ratio: float | None
    element_size_mm: float
    maximum_modes: int = DEFAULT_MAXIMUM_MODES
    force_direction: tuple[float, float, float] = DEFAULT_FORCE_DIRECTION
    result_prefix: str = "transient_structural"
    material: SingleMaterialOverride | None = None

    def __post_init__(self) -> None:
        self.validate()

    def validate(self) -> None:
        if self.method not in (METHOD_MSUP, METHOD_DIRECT):
            raise ValueError(f"method 必须是 msup/direct，实际为 {self.method!r}")
        if self.method == METHOD_DIRECT:
            raise ValueError(
                "v252 实测：Transient Structural 模板的 AnalysisSettings.SolutionMethod "
                "为只读（ModeSuperposition），直接积分法（method=direct）未验证，不能静默改用其他方法"
            )

        if not isinstance(self.active_body_indices, tuple) or len(self.active_body_indices) != 1:
            raise ValueError(
                "active_body_indices 必须是恰好含 1 个实体索引的 tuple，"
                f"实际为 {self.active_body_indices!r}"
            )
        if any(
            not _is_int(index) or index < 0 for index in self.active_body_indices
        ):
            raise ValueError("active_body_indices 必须只含非负整数")

        if not isinstance(self.fixed_face_ids, tuple) or not self.fixed_face_ids:
            raise ValueError("fixed_face_ids 必须是非空 tuple")
        if any(not _is_int(face_id) or face_id < 0 for face_id in self.fixed_face_ids):
            raise ValueError("fixed_face_ids 必须只含非负整数")
        if len(set(self.fixed_face_ids)) != len(self.fixed_face_ids):
            raise ValueError("fixed_face_ids 不能重复")

        if not isinstance(self.excitation, TransientExcitationSetup):
            raise ValueError("excitation 必须是 TransientExcitationSetup")
        self.excitation.validate()

        if not _is_finite_number(self.end_time_s) or float(self.end_time_s) <= 0.0:
            raise ValueError(f"end_time_s 必须是有限正数，实际为 {self.end_time_s!r}")
        if not _is_finite_number(self.time_step_s) or float(self.time_step_s) <= 0.0:
            raise ValueError(f"time_step_s 必须是有限正数，实际为 {self.time_step_s!r}")
        if float(self.time_step_s) > float(self.end_time_s):
            raise ValueError(
                f"time_step_s={self.time_step_s!r} 不能大于 end_time_s={self.end_time_s!r}"
            )

        if self.method == METHOD_MSUP:
            if self.damping_ratio is None:
                raise ValueError("method=msup 需要显式 damping_ratio")
            if not _is_finite_number(self.damping_ratio) or not (
                0.0 < float(self.damping_ratio) < 1.0
            ):
                raise ValueError(
                    f"damping_ratio 必须在 (0, 1) 内，实际为 {self.damping_ratio!r}"
                )
        elif self.damping_ratio is not None:
            if not _is_finite_number(self.damping_ratio) or not (
                0.0 < float(self.damping_ratio) < 1.0
            ):
                raise ValueError(
                    f"damping_ratio 必须在 (0, 1) 内，实际为 {self.damping_ratio!r}"
                )

        if not _is_finite_number(self.element_size_mm) or float(self.element_size_mm) <= 0.0:
            raise ValueError(
                f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}"
            )
        if not _is_int(self.maximum_modes) or self.maximum_modes <= 0:
            raise ValueError(
                f"maximum_modes 必须是正整数，实际为 {self.maximum_modes!r}"
            )

        if (
            not isinstance(self.force_direction, tuple)
            or len(self.force_direction) != 3
            or any(not _is_finite_number(item) for item in self.force_direction)
        ):
            raise ValueError(
                f"force_direction 必须是 3 个有限数的 tuple，实际为 {self.force_direction!r}"
            )
        if sum(float(item) ** 2 for item in self.force_direction) <= 0.0:
            raise ValueError("force_direction 不能是零向量")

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

    def normalized_force_direction(self) -> tuple[float, float, float]:
        norm = math.sqrt(sum(float(item) ** 2 for item in self.force_direction))
        return tuple(float(item) / norm for item in self.force_direction)  # type: ignore[return-value]


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Transient Structural Mechanical setup (IronPython 2.7).""" 
import json
import math
import os
import re
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
METHOD = @METHOD@
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
MAXIMUM_MODES = @MAXIMUM_MODES@
EXCITATION_TYPE = @EXCITATION_TYPE@
EXCITATION_FACE_IDS = @EXCITATION_FACE_IDS@
HISTORY_TIMES_S = @HISTORY_TIMES_S@
HISTORY_VALUES = @HISTORY_VALUES@
FORCE_DIRECTION = @FORCE_DIRECTION@
END_TIME_S = @END_TIME_S@
TIME_STEP_S = @TIME_STEP_S@
DAMPING_RATIO = @DAMPING_RATIO@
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
RESULT_PREFIX = @RESULT_PREFIX@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
MLOG_PATH = os.path.join(RD, "mech_log.txt")

RES = {}
DATA = {}
MODAL = None
TRANS = None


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


_QUANTITY_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_quantity(text):
    raw = clean(text)
    match = _QUANTITY_RE.match(raw)
    if not match:
        raise Exception("cannot parse Mechanical quantity: %r" % (raw,))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise Exception("non-finite Mechanical quantity: %r" % (raw,))
    unit = (match.group(2) or "").strip().lower()
    return value, unit


def assert_time_close(label, raw, expected):
    actual, unit = parse_quantity(raw)
    if unit not in ("s", "sec", "secs", "second", "seconds"):
        raise Exception("%s unit is %r, expected seconds (raw=%r)" % (label, unit, clean(raw)))
    if abs(actual - float(expected)) > max(1e-12, 1e-9 * abs(float(expected))):
        raise Exception("%s verification failed: requested %r s got %r (raw=%r)" % (
            label, float(expected), actual, clean(raw)))


def assert_plain_close(label, actual, expected, tol=1e-9):
    if abs(float(actual) - float(expected)) > max(1e-12, tol * max(1.0, abs(float(expected)))):
        raise Exception("%s verification failed: requested %r got %r" % (
            label, float(expected), float(actual)))


def assert_numeric_close(label, actual_raw, expected, tol=1e-9):
    actual, unit = parse_quantity(actual_raw)
    if abs(actual - float(expected)) > max(1e-12, tol * max(1.0, abs(float(expected)))):
        raise Exception("%s verification failed: requested %r got %r (raw=%r)" % (
            label, float(expected), actual, clean(actual_raw)))


_LENGTH_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$")


def parse_length_mm(raw):
    text = clean(raw)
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


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(
        SelectionTypeEnum.GeometryEntities
    )
    selection.Ids = [int(item) for item in ids]
    return selection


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
    material_names = sorted(set([clean(bodies[index].Material) for index in ACTIVE_BODY_INDICES]))
    if len(material_names) != 1:
        raise Exception(
            "material scope requires one pre-existing material on active bodies, got %r"
            % material_names
        )
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if clean(m.Name) == material_names[0]]
    if len(matches) != 1:
        raise Exception("cannot uniquely resolve material %r (matches=%d)" % (
            material_names[0], len(matches)))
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
    assert_numeric_close("density", after["density_kg_m3"], float(MATERIAL_DENSITY))
    assert_numeric_close("Young modulus", after["youngs_modulus_Pa"], float(MATERIAL_E_PA))
    assert_plain_close("Poisson ratio", after["poisson_ratio"], float(MATERIAL_NU))
    RES["material_mode"] = "modified_single_material_in_place"
    RES["material_requested_label"] = MATERIAL_LABEL
    RES["material_applied"] = json.dumps(after, ensure_ascii=True, sort_keys=True)


def select_analyses(model):
    global MODAL, TRANS
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    RES["analysis_names_before"] = " | ".join([clean(item.Name) for item in analyses])
    transients = [
        item for item in analyses
        if clean(getattr(item, "AnalysisType", "")).lower() == "transient"
    ]
    if len(transients) == 0:
        added = model.AddTransientStructuralAnalysis()
        RES["transient_creation_mode"] = "Model.AddTransientStructuralAnalysis()"
        RES["transient_add_return_name"] = clean(added.Name)
        transients = [
            item for item in model.GetChildren(DataModelObjectCategory.Analysis, True)
            if clean(getattr(item, "AnalysisType", "")).lower() == "transient"
        ]
    else:
        RES["transient_creation_mode"] = "template_existing"
    if len(transients) != 1:
        raise Exception("expected exactly one Transient analysis, got %d" % len(transients))
    TRANS = transients[0]
    RES["transient_name"] = clean(TRANS.Name)
    RES["transient_analysis_type"] = clean(getattr(TRANS, "AnalysisType", ""))

    if METHOD == "msup":
        modals = [
            item for item in model.GetChildren(DataModelObjectCategory.Analysis, True)
            if clean(getattr(item, "AnalysisType", "")) == "Modal"
        ]
        if len(modals) > 1:
            raise Exception("expected at most one Modal analysis, got %d" % len(modals))
        if len(modals) == 0:
            added = model.AddModalAnalysis()
            RES["modal_creation_mode"] = "Model.AddModalAnalysis()"
            RES["modal_add_return_name"] = clean(added.Name)
            modals = [
                item for item in model.GetChildren(DataModelObjectCategory.Analysis, True)
                if clean(getattr(item, "AnalysisType", "")) == "Modal"
            ]
            if len(modals) != 1:
                raise Exception(
                    "after Model.AddModalAnalysis() expected one Modal analysis, got %d"
                    % len(modals)
                )
        else:
            RES["modal_creation_mode"] = "existing"
        MODAL = modals[0]
        RES["modal_name"] = clean(MODAL.Name)
        RES["modal_analysis_type"] = clean(getattr(MODAL, "AnalysisType", ""))


def find_initial_condition(analysis):
    conditions = []
    for child in analysis.Children:
        child_kind = kind_of(child)
        if child_kind == "InitialConditions":
            for sub in child.Children:
                if kind_of(sub) == "InitialCondition":
                    conditions.append(sub)
        elif child_kind == "InitialCondition":
            conditions.append(child)
    if len(conditions) != 1:
        raise Exception("expected exactly one Transient InitialCondition, got %d" % len(conditions))
    return conditions[0]


def link_modal_to_transient():
    if METHOD != "msup":
        return
    condition = find_initial_condition(TRANS)
    RES["initial_condition_name_before"] = clean(condition.Name)
    before = None
    try:
        before = condition.ModalEnvironmentTransientMSUPIC
    except Exception as exc:
        raise Exception("cannot read ModalEnvironmentTransientMSUPIC: %r" % (exc,))
    if before is not None:
        if clean(getattr(before, "AnalysisType", "")) != "Modal":
            raise Exception("existing InitialCondition target is not Modal")
        if clean(before.Name) != clean(MODAL.Name):
            raise Exception(
                "existing InitialCondition links to %r, not %r"
                % (clean(before.Name), clean(MODAL.Name))
            )
        RES["initial_condition_link_mode"] = "existing"
    else:
        condition.ModalEnvironmentTransientMSUPIC = MODAL
        RES["initial_condition_link_mode"] = "set ModalEnvironmentTransientMSUPIC"
    linked = condition.ModalEnvironmentTransientMSUPIC
    if linked is None:
        raise Exception("InitialCondition.ModalEnvironmentTransientMSUPIC is still None after linking")
    linked_type = clean(getattr(linked, "AnalysisType", ""))
    linked_name = clean(linked.Name)
    if linked_type != "Modal" or linked_name != clean(MODAL.Name):
        raise Exception(
            "InitialCondition link verification failed: name=%r type=%r"
            % (linked_name, linked_type)
        )
    RES["initial_condition_name_after"] = clean(condition.Name)
    RES["initial_condition_link_name"] = linked_name
    RES["initial_condition_link_type"] = linked_type
    RES["initial_condition_state"] = state_of(condition)


def configure_geometry(model):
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

    if MODAL is not None:
        fixed_modal = MODAL.AddFixedSupport()
        fixed_modal.Location = make_selection(FIXED_FACE_IDS)
        modal_fixed_state = state_of(fixed_modal)
        if modal_fixed_state != "FullyDefined":
            raise Exception("Modal FixedSupport state after assignment is %r" % modal_fixed_state)
        DATA["fixed_modal"] = fixed_modal
        DATA["fixed"] = fixed_modal
        RES["modal_fixed_support_state"] = modal_fixed_state
        RES["fixed_support_state"] = modal_fixed_state
        RES["fixed_support_scope"] = "Modal (upstream MSUP environment)"
    else:
        fixed = TRANS.AddFixedSupport()
        fixed.Location = make_selection(FIXED_FACE_IDS)
        fixed_state = state_of(fixed)
        if fixed_state != "FullyDefined":
            raise Exception("Transient FixedSupport state after assignment is %r" % fixed_state)
        DATA["fixed"] = fixed
        RES["fixed_support_state"] = fixed_state
        RES["fixed_support_scope"] = "Transient"
    RES["fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])


def configure_modal_settings():
    if METHOD != "msup":
        return
    settings = MODAL.AnalysisSettings
    settings.MaximumModesToFind = int(MAXIMUM_MODES)
    actual = settings.MaximumModesToFind
    RES["maximum_modes_requested"] = str(int(MAXIMUM_MODES))
    RES["maximum_modes_read"] = clean(actual)
    if int(actual) != int(MAXIMUM_MODES):
        raise Exception(
            "MaximumModesToFind verification failed: requested %s got %s"
            % (MAXIMUM_MODES, actual)
        )
    # Modal damping properties are read-only in the template; the MSUP transient
    # damping ratio is configured on the transient AnalysisSettings below.
    for name in ("ConstantDamping", "DampingDefineBy", "ConstantDampingRatio", "DampingRatio"):
        try:
            RES["modal_readonly_" + name] = clean(getattr(settings, name))
        except Exception:
            pass


def configure_transient_settings():
    if METHOD != "msup":
        raise Exception("v1 only supports METHOD=msup; got %r" % (METHOD,))
    settings = TRANS.AnalysisSettings
    RES["transient_solution_method_readonly"] = clean(getattr(settings, "SolutionMethod", ""))
    if clean(getattr(settings, "SolutionMethod", "")) != "ModeSuperposition":
        raise Exception(
            "Transient AnalysisSettings.SolutionMethod is %r, expected ModeSuperposition"
            % clean(getattr(settings, "SolutionMethod", ""))
        )
    settings.StepEndTime = Quantity(float(END_TIME_S), "s")
    settings.TimeStep = Quantity(float(TIME_STEP_S), "s")
    settings.InitialTimeStep = Quantity(float(TIME_STEP_S), "s")
    settings.MaximumTimeStep = Quantity(float(TIME_STEP_S), "s")
    settings.MinimumTimeStep = Quantity(float(TIME_STEP_S), "s")
    RES["step_end_time_requested_s"] = str(float(END_TIME_S))
    RES["time_step_requested_s"] = str(float(TIME_STEP_S))
    assert_time_close("StepEndTime", settings.StepEndTime, float(END_TIME_S))
    assert_time_close("TimeStep", settings.TimeStep, float(TIME_STEP_S))
    assert_time_close("InitialTimeStep", settings.InitialTimeStep, float(TIME_STEP_S))
    assert_time_close("MaximumTimeStep", settings.MaximumTimeStep, float(TIME_STEP_S))
    assert_time_close("MinimumTimeStep", settings.MinimumTimeStep, float(TIME_STEP_S))
    RES["step_end_time_readback"] = clean(settings.StepEndTime)
    RES["time_step_readback"] = clean(settings.TimeStep)
    RES["initial_time_step_readback"] = clean(settings.InitialTimeStep)
    RES["maximum_time_step_readback"] = clean(settings.MaximumTimeStep)
    RES["minimum_time_step_readback"] = clean(settings.MinimumTimeStep)
    RES["automatic_time_stepping_readback"] = clean(
        getattr(settings, "AutomaticTimeStepping", "")
    )
    RES["store_results_at_readback"] = clean(getattr(settings, "StoreResultsAt", ""))

    settings.ConstantDampingRatio = float(DAMPING_RATIO)
    actual_damping = float(settings.ConstantDampingRatio)
    RES["damping_ratio_requested"] = str(float(DAMPING_RATIO))
    RES["damping_ratio_readback"] = clean(settings.ConstantDampingRatio)
    assert_plain_close("ConstantDampingRatio", actual_damping, float(DAMPING_RATIO))


def set_field_history(field, times, values):
    inputs = list(field.Inputs)
    if len(inputs) != 1:
        raise Exception("expected 1 field input (Time), got %d" % len(inputs))
    inp = inputs[0]
    inp.DefinitionType = VariableDefinitionType.Discrete
    inp.DiscreteValues = times
    out = field.Output
    if out is None:
        raise Exception("field has no output variable")
    out.DefinitionType = VariableDefinitionType.Discrete
    out.DiscreteValues = values


def verify_field_history(label, field, expected_times, expected_values):
    inputs = list(field.Inputs)
    if len(inputs) != 1:
        raise Exception("%s expected 1 field input, got %d" % (label, len(inputs)))
    times_raw = [clean(item) for item in list(inputs[0].DiscreteValues)]
    values_raw = [clean(item) for item in list(field.Output.DiscreteValues)]
    if len(times_raw) != len(expected_times):
        raise Exception("%s time table length %d != requested %d" % (
            label, len(times_raw), len(expected_times)))
    if len(values_raw) != len(expected_values):
        raise Exception("%s value table length %d != requested %d" % (
            label, len(values_raw), len(expected_values)))
    for idx in range(len(expected_times)):
        assert_time_close("%s time[%d]" % (label, idx), times_raw[idx], float(expected_times[idx]))
        actual_value, _unit = parse_quantity(values_raw[idx])
        expected_value = float(expected_values[idx])
        if abs(actual_value - expected_value) > max(1e-9, 1e-9 * abs(expected_value)):
            raise Exception("%s value[%d] mismatch: requested %r got %r (raw=%r)" % (
                label, idx, expected_value, actual_value, values_raw[idx]))
    return times_raw, values_raw


def configure_excitation():
    times = [Quantity(float(item), "s") for item in HISTORY_TIMES_S]
    DATA["load_face_ids"] = list(EXCITATION_FACE_IDS)
    if EXCITATION_TYPE == "force":
        load = TRANS.AddForce()
        load.Location = make_selection(EXCITATION_FACE_IDS)
        load.DefineBy = LoadDefineBy.Components
        direction = [float(item) for item in FORCE_DIRECTION]
        components = ("XComponent", "YComponent", "ZComponent")
        table = {}
        for idx in range(3):
            field = getattr(load, components[idx])
            if field is None:
                raise Exception("Force.%s is None" % components[idx])
            expected = [float(value) * direction[idx] for value in HISTORY_VALUES]
            values = [Quantity(value, "N") for value in expected]
            set_field_history(field, times, values)
            times_raw, values_raw = verify_field_history(
                "Force." + components[idx], field, HISTORY_TIMES_S, expected
            )
            table[components[idx]] = {
                "times": times_raw,
                "values": values_raw,
            }
        RES["force_define_by_readback"] = clean(load.DefineBy)
        RES["excitation_unit"] = "N"
        RES["excitation_direction"] = " | ".join([str(item) for item in direction])
        RES["excitation_tables_json"] = json.dumps(table, ensure_ascii=True, sort_keys=True)
    elif EXCITATION_TYPE == "pressure":
        load = TRANS.AddPressure()
        load.Location = make_selection(EXCITATION_FACE_IDS)
        field = load.Magnitude
        if field is None:
            raise Exception("Pressure.Magnitude is None")
        expected = [float(value) for value in HISTORY_VALUES]
        values = [Quantity(value, "Pa") for value in expected]
        set_field_history(field, times, values)
        times_raw, values_raw = verify_field_history("Pressure.Magnitude", field, HISTORY_TIMES_S, expected)
        RES["excitation_unit"] = "Pa"
        RES["excitation_tables_json"] = json.dumps(
            {"Magnitude": {"times": times_raw, "values": values_raw}},
            ensure_ascii=True, sort_keys=True,
        )
    else:
        raise Exception("unsupported EXCITATION_TYPE %r" % (EXCITATION_TYPE,))
    DATA["load"] = load
    RES["excitation_load_type"] = kind_of(load)
    RES["excitation_load_state"] = state_of(load)
    RES["excitation_face_ids"] = " | ".join([str(item) for item in EXCITATION_FACE_IDS])
    RES["excitation_time_count"] = str(len(HISTORY_TIMES_S))


def configure_mesh(model):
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


def configure_results():
    solution = TRANS.Solution
    DATA["solution"] = solution
    deformation = solution.AddTotalDeformation()
    deformation.CalculateTimeHistory = True
    stress = solution.AddEquivalentStress()
    stress.CalculateTimeHistory = True
    DATA["total_deformation"] = deformation
    DATA["equivalent_stress"] = stress
    RES["total_deformation_type"] = kind_of(deformation)
    RES["equivalent_stress_type"] = kind_of(stress)
    RES["total_deformation_calculate_time_history"] = clean(deformation.CalculateTimeHistory)
    RES["equivalent_stress_calculate_time_history"] = clean(stress.CalculateTimeHistory)


def copy_solver_log_setup(analysis, filename):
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


def read_result_values(obj, key):
    require_solved(obj, key)
    RES[key + "_state"] = state_of(obj)
    for prop in (
        "Maximum",
        "Minimum",
        "MaximumOfMaximumOverTime",
        "MaximumOfMinimumOverTime",
        "MinimumOfMaximumOverTime",
        "MinimumOfMinimumOverTime",
        "MaximumOccursOn",
        "MinimumOccursOn",
    ):
        try:
            RES[key + "_" + prop] = clean(getattr(obj, prop))
        except Exception as exc:
            RES[key + "_" + prop] = "ERR " + repr(exc)


def record_states(prefix):
    RES[prefix + "transient_state"] = state_of(TRANS)
    RES[prefix + "transient_solution_state"] = state_of(TRANS.Solution)
    if MODAL is not None:
        RES[prefix + "modal_state"] = state_of(MODAL)
        RES[prefix + "modal_solution_state"] = state_of(MODAL.Solution)


def solve_model():
    started = time.time()
    model.Solve(True)
    driver = "model.Solve(True)"
    if state_of(TRANS.Solution) != "Solved":
        TRANS.Solution.Solve(True)
        driver = "model.Solve(True)+Transient.Solution.Solve(True)"
    RES["solve_driver"] = driver
    RES["solve_wall_seconds"] = str(round(time.time() - started, 3))
    require_solved(TRANS, "Transient analysis")
    require_solved(TRANS.Solution, "Transient Solution")
    if MODAL is not None:
        require_solved(MODAL, "Modal analysis")
        require_solved(MODAL.Solution, "Modal Solution")
    record_states("final_")


def main():
    global MODAL, TRANS, model
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    mlog("----- transient_structural setup start -----")
    RES["schema_version"] = "1.0"
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via project runner"
    RES["generator"] = "transient_structural"
    RES["result_prefix"] = RESULT_PREFIX
    RES["method"] = METHOD
    RES["requested_end_time_s"] = str(float(END_TIME_S))
    RES["requested_time_step_s"] = str(float(TIME_STEP_S))
    RES["requested_damping_ratio"] = str(float(DAMPING_RATIO))
    RES["requested_excitation_type"] = EXCITATION_TYPE
    RES["requested_excitation_times_s"] = " | ".join([str(float(item)) for item in HISTORY_TIMES_S])
    RES["requested_excitation_values"] = " | ".join([str(float(item)) for item in HISTORY_VALUES])
    RES["material_enabled"] = "1" if MATERIAL_ENABLED else "0"
    RES["material_requested_label"] = MATERIAL_LABEL

    select_analyses(model)
    configure_geometry(model)
    # Live v252: the FixedSupport objects must be assigned before the MSUP
    # InitialCondition link is set; adding the transient support after linking
    # left it UnderDefined (probe msup01).
    link_modal_to_transient()
    configure_material(model)
    configure_modal_settings()
    configure_transient_settings()
    configure_excitation()
    configure_mesh(model)
    configure_results()
    record_states("presolve_")

    solve_model()
    copy_solver_log_setup(TRANS, "solve_out_transient.txt")
    if MODAL is not None:
        copy_solver_log_setup(MODAL, "solve_out_modal.txt")
    read_result_values(DATA["total_deformation"], "total_deformation")
    read_result_values(DATA["equivalent_stress"], "equivalent_stress")
    RES["max_total_deformation"] = RES.get("total_deformation_Maximum", "")
    RES["max_total_deformation_over_time"] = RES.get("total_deformation_MaximumOfMaximumOverTime", "")
    RES["max_equivalent_stress"] = RES.get("equivalent_stress_Maximum", "")
    RES["max_equivalent_stress_over_time"] = RES.get("equivalent_stress_MaximumOfMaximumOverTime", "")
    RES["transient_solver_files_directory"] = clean(TRANS.SolverFilesDirectory)
    if MODAL is not None:
        RES["modal_solver_files_directory"] = clean(MODAL.SolverFilesDirectory)
    RES["setup_complete"] = "1"
    mlog("----- transient_structural setup OK -----")


try:
    main()
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    status = "OK"
except Exception as exc:
    RES["readback_status"] = "FAIL"
    RES["error"] = repr(exc)
    RES["traceback"] = traceback.format_exc()
    try:
        write_json("results.json", RES)
    except Exception:
        pass
    write_text(ERROR_PATH, RES["error"] + "\n" + RES["traceback"])
    try:
        mlog("setup failed: " + repr(exc))
    except Exception:
        pass
    status = "FAIL"

write_text(STATUS_PATH, status)
'''

_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Transient Structural Mechanical readback (IronPython 2.7)."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT = {}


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
    fh = open(os.path.join(RD, name), "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


def read_result(obj, key):
    OUT[key + "_state"] = state_of(obj)
    for prop in (
        "Maximum",
        "Minimum",
        "MaximumOfMaximumOverTime",
        "MaximumOfMinimumOverTime",
        "MinimumOfMaximumOverTime",
        "MinimumOfMinimumOverTime",
        "MaximumOccursOn",
        "MinimumOccursOn",
    ):
        try:
            OUT[key + "_" + prop] = clean(getattr(obj, prop))
        except Exception as exc:
            OUT[key + "_" + prop] = "ERR " + repr(exc)


def read_field_table(field):
    inputs = list(field.Inputs)
    out = field.Output
    times = [clean(item) for item in list(inputs[0].DiscreteValues)]
    values = [clean(item) for item in list(out.DiscreteValues)]
    return {"times": times, "values": values}


def copy_solver_log(analysis, filename):
    folder = clean(analysis.SolverFilesDirectory)
    source = os.path.join(folder, "solve.out")
    if not os.path.isfile(source):
        OUT["solve_log_error_" + filename] = "solver log missing: " + source
        return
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
    OUT["copied_" + filename] = str(len(payload))


def main():
    model = ExtAPI.DataModel.Project.Model
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = str(len(analyses))
    OUT["analysis_list"] = json.dumps(
        [[clean(a.Name), clean(getattr(a, "AnalysisType", "")), kind_of(a), state_of(a)] for a in analyses]
    )
    transients = [a for a in analyses if clean(getattr(a, "AnalysisType", "")).lower() == "transient"]
    modals = [a for a in analyses if clean(getattr(a, "AnalysisType", "")).lower() == "modal"]
    if len(transients) != 1:
        raise Exception("expected exactly one Transient analysis in readback, got %d" % len(transients))
    if len(modals) != 1:
        raise Exception("expected exactly one Modal analysis in readback, got %d" % len(modals))
    trans = transients[0]
    OUT["transient_analysis_name"] = clean(trans.Name)
    OUT["transient_analysis_type"] = clean(getattr(trans, "AnalysisType", ""))
    OUT["transient_children"] = json.dumps(
        [[kind_of(c), clean(c.Name), state_of(c)] for c in trans.Children]
    )
    OUT["transient_state"] = state_of(trans)
    OUT["transient_solution_state"] = state_of(trans.Solution)
    OUT["final_transient_state"] = OUT["transient_state"]
    OUT["final_transient_solution_state"] = OUT["transient_solution_state"]
    try:
        OUT["transient_solver_files_directory"] = clean(trans.SolverFilesDirectory)
    except Exception as exc:
        OUT["transient_solver_files_directory"] = "ERR " + repr(exc)
    copy_solver_log(trans, "solve_out_transient.txt")

    for modal in modals:
        OUT["modal_analysis_name"] = clean(modal.Name)
        OUT["modal_analysis_type"] = clean(getattr(modal, "AnalysisType", ""))
        OUT["modal_state"] = state_of(modal)
        OUT["modal_solution_state"] = state_of(modal.Solution)
        OUT["final_modal_state"] = OUT["modal_state"]
        OUT["final_modal_solution_state"] = OUT["modal_solution_state"]
        try:
            OUT["modal_solver_files_directory"] = clean(modal.SolverFilesDirectory)
        except Exception as exc:
            OUT["modal_solver_files_directory"] = "ERR " + repr(exc)
        copy_solver_log(modal, "solve_out_modal.txt")
        try:
            msettings = modal.AnalysisSettings
            OUT["maximum_modes_readback"] = clean(msettings.MaximumModesToFind)
        except Exception as exc:
            OUT["modal_settings_error"] = repr(exc)
        for mchild in modal.Children:
            if kind_of(mchild) == "FixedSupport":
                OUT["modal_fixed_support_state"] = state_of(mchild)

    try:
        settings = trans.AnalysisSettings
        for prop in (
            "StepEndTime", "TimeStep", "InitialTimeStep", "MaximumTimeStep", "MinimumTimeStep",
            "ConstantDampingRatio", "AutomaticTimeStepping", "SolutionMethod", "StoreResultsAt",
            "Expansion",
        ):
            try:
                OUT["settings_" + prop] = clean(getattr(settings, prop))
            except Exception as exc:
                OUT["settings_" + prop] = "ERR " + repr(exc)
    except Exception as exc:
        OUT["settings_error"] = repr(exc)

    for child in trans.Children:
        child_kind = kind_of(child)
        if child_kind == "FixedSupport":
            OUT["fixed_support_state"] = state_of(child)
        elif child_kind in ("Force", "Pressure"):
            OUT["excitation_load_type"] = child_kind
            OUT["excitation_load_state"] = state_of(child)
            tables = {}
            try:
                if child_kind == "Force":
                    for name in ("XComponent", "YComponent", "ZComponent"):
                        field = getattr(child, name)
                        if field is not None:
                            tables[name] = read_field_table(field)
                else:
                    tables["Magnitude"] = read_field_table(child.Magnitude)
            except Exception as exc:
                OUT["excitation_table_error"] = repr(exc)
            OUT["excitation_tables_json"] = json.dumps(tables, ensure_ascii=True, sort_keys=True)
        elif child_kind == "InitialConditions":
            for sub in child.Children:
                if kind_of(sub) == "InitialCondition":
                    try:
                        linked = sub.ModalEnvironmentTransientMSUPIC
                        OUT["initial_condition_name"] = clean(sub.Name)
                        OUT["initial_condition_link_name"] = clean(linked.Name) if linked is not None else "None"
                        OUT["initial_condition_link_type"] = (
                            clean(getattr(linked, "AnalysisType", "")) if linked is not None else "None"
                        )
                    except Exception as exc:
                        OUT["initial_condition_error"] = repr(exc)

    for rchild in trans.Solution.Children:
        rkind = kind_of(rchild)
        if rkind == "TotalDeformation":
            read_result(rchild, "total_deformation")
        elif rkind == "EquivalentStress":
            read_result(rchild, "equivalent_stress")

    OUT["max_total_deformation"] = OUT.get("total_deformation_Maximum", "")
    OUT["max_total_deformation_over_time"] = OUT.get("total_deformation_MaximumOfMaximumOverTime", "")
    OUT["max_equivalent_stress"] = OUT.get("equivalent_stress_Maximum", "")
    OUT["max_equivalent_stress_over_time"] = OUT.get("equivalent_stress_MaximumOfMaximumOverTime", "")
    OUT["total_deformation_maximum_occurs_on"] = OUT.get("total_deformation_MaximumOccursOn", "")
    OUT["equivalent_stress_maximum_occurs_on"] = OUT.get("equivalent_stress_MaximumOccursOn", "")

    try:
        mesh = model.Mesh
        OUT["mesh_element_size_readback"] = clean(mesh.ElementSize)
        OUT["mesh_use_adaptive_sizing_readback"] = clean(mesh.UseAdaptiveSizing)
    except Exception as exc:
        OUT["mesh_readback_error"] = repr(exc)

    try:
        materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
        records = []
        for material in materials:
            data = material.GetAsDictionary()
            iso = data["Isotropic Elasticity"]
            records.append({
                "name": clean(material.Name),
                "youngs_modulus_Pa": float(iso["Young's Modulus"][1][0]),
                "poisson_ratio": float(iso["Poisson's Ratio"][1][0]),
                "density_kg_m3": float(data["Density"]["Density"][1][0]),
            })
        OUT["materials_json"] = json.dumps(records, ensure_ascii=True, sort_keys=True)
        OUT["material_count"] = str(len(records))
    except Exception as exc:
        OUT["materials_error"] = repr(exc)

    if OUT.get("transient_state") != "Solved":
        raise Exception("Transient analysis state after update is %r, expected Solved" % OUT.get("transient_state"))
    if OUT.get("transient_solution_state") != "Solved":
        raise Exception("Transient Solution state after update is %r, expected Solved" % OUT.get("transient_solution_state"))
    if modals:
        if OUT.get("modal_state") != "Solved" or OUT.get("modal_solution_state") != "Solved":
            raise Exception("Modal analysis/solution state after update is %r/%r, expected Solved/Solved" % (
                OUT.get("modal_state"), OUT.get("modal_solution_state")))
    if "total_deformation_state" not in OUT:
        raise Exception("TotalDeformation result object missing after update")
    if "equivalent_stress_state" not in OUT:
        raise Exception("EquivalentStress result object missing after update")


try:
    main()
    OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)
    OUT["traceback"] = traceback.format_exc()

write_json("results_after_update.json", OUT)
'''


def _iron_number(value: float) -> str:
    return repr(float(value))


def _python_literal(value: object) -> str:
    """Render JSON-compatible value as an IronPython 2.7 literal (no null/true)."""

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
    raise TypeError(f"unsupported literal type: {type(value)!r}")


def render_transient_structural_setup(
    config: TransientStructuralSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render an ASCII IronPython 2.7 Mechanical setup script."""

    config.validate()
    direction = config.normalized_force_direction()
    material = config.material
    replacements = {
        "@METHOD@": json.dumps(config.method),
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": _iron_number(config.element_size_mm),
        "@MAXIMUM_MODES@": str(int(config.maximum_modes)),
        "@EXCITATION_TYPE@": json.dumps(config.excitation.type),
        "@EXCITATION_FACE_IDS@": json.dumps(list(config.excitation.face_ids)),
        "@HISTORY_TIMES_S@": json.dumps(
            [float(point.time_s) for point in config.excitation.history]
        ),
        "@HISTORY_VALUES@": json.dumps(
            [float(point.value) for point in config.excitation.history]
        ),
        "@FORCE_DIRECTION@": json.dumps([float(item) for item in direction]),
        "@END_TIME_S@": _iron_number(config.end_time_s),
        "@TIME_STEP_S@": _iron_number(config.time_step_s),
        "@DAMPING_RATIO@": _python_literal(
            float(config.damping_ratio) if config.damping_ratio is not None else None
        ),
        "@MATERIAL_ENABLED@": "True" if material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(material.label if material is not None else ""),
        "@MATERIAL_E_PA@": _iron_number(
            material.youngs_modulus_Pa if material is not None else 0.0
        ),
        "@MATERIAL_NU@": _iron_number(
            material.poisson_ratio if material is not None else 0.0
        ),
        "@MATERIAL_DENSITY@": _iron_number(
            material.density_kg_m3 if material is not None else 0.0
        ),
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(material)),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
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


def render_transient_structural_readback() -> str:
    """Render the ASCII IronPython 2.7 readback script."""

    script = _READBACK_TEMPLATE
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical readback 不是 ASCII")
    return script
