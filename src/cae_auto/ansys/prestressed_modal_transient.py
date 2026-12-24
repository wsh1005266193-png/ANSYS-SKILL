"""Project-owned Static -> prestressed Modal -> Transient Structural scripts.

The project's serialized Workbench runner owns the ANSYS launch and project
creation.  This module supplies only the Mechanical-side setup/readback code
for a fresh project created from the ``Transient Structural`` template, which
already contains one Transient analysis (``AnalysisType == "transient"``).

v1.3.1 chain:
  * ``Model.AddStaticStructuralAnalysis()`` creates the Static analysis; static
    loads (gravity / force / pressure) and the FixedSupport live on it.
  * ``Model.AddModalAnalysis()`` creates the prestressed Modal analysis linked
    through ``InitialCondition.PreStressEnvironmentModalIC = static``.
  * The transient ``InitialConditions`` leaf condition is linked to the Modal
    analysis through ``ModalEnvironmentTransientMSUPIC = modal``.
  * ``model.Solve(True)`` drives Static -> Modal -> Transient; solver logs are
    copied as ``solve_out_static.txt`` / ``solve_out_modal.txt`` /
    ``solve_out_transient.txt`` and the existing transient result keys
    (``max_total_deformation_over_time`` etc.) plus static keys are kept.

v252 probe risks for this exact combination (Static FixedSupport + prestressed
Modal + MSUP Transient) are recorded in the chain resolver assumptions: the
FixedSupport is assigned on the Static analysis before either link is set,
and the setup/readback probe the resulting states instead of assuming the
standalone Modal->Transient template behaviour.

Only ASCII IronPython 2.7-compatible script text is generated.
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
import re
from dataclasses import dataclass

from .mechanical_static_loads import MechanicalStaticLoadsSetup
from .mesh_script import MeshOptions, render_mesh_block
from .transient_structural import TransientStructuralSetup


@dataclass(frozen=True)
class PrestressedModalTransientSetup:
    """Static prestress + Modal + Transient (MSUP) on one shared Model."""

    static: MechanicalStaticLoadsSetup
    transient: TransientStructuralSetup
    maximum_modes: int | None = None

    def __post_init__(self) -> None:
        if self.maximum_modes is None:
            object.__setattr__(self, "maximum_modes", self.transient.maximum_modes)
        self.validate()

    def validate(self) -> None:
        self.static.validate()
        self.transient.validate()
        if (
            isinstance(self.maximum_modes, bool)
            or not isinstance(self.maximum_modes, int)
            or self.maximum_modes <= 0
        ):
            raise ValueError(
                f"maximum_modes 必须是正整数，实际为 {self.maximum_modes!r}"
            )
        if self.static.active_body_indices != self.transient.active_body_indices:
            raise ValueError("static 与 transient 的 active_body_indices 必须一致")
        if self.static.fixed_face_ids != self.transient.fixed_face_ids:
            raise ValueError("static 与 transient 的 fixed_face_ids 必须一致")
        if float(self.static.element_size_mm) != float(self.transient.element_size_mm):
            raise ValueError("static 与 transient 的 element_size_mm 必须一致")
        if self.static.material is None or self.transient.material is None:
            raise ValueError("static→modal→transient 链要求显式材料覆盖（E/nu/rho）")
        for name in ("youngs_modulus_Pa", "poisson_ratio", "density_kg_m3"):
            if float(getattr(self.static.material, name)) != float(
                getattr(self.transient.material, name)
            ):
                raise ValueError(f"static 与 transient 的材料 {name} 必须一致")


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Static -> Prestressed Modal -> Transient Structural setup (IronPython 2.7)."""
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
GRAVITY_ENABLED = @GRAVITY_ENABLED@
GRAVITY_ACCEL_VECTOR_M_S2 = @GRAVITY_ACCEL_VECTOR_M_S2@
FORCE_LOADS = @FORCE_LOADS@
PRESSURE_LOADS = @PRESSURE_LOADS@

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
STATIC = None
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
    fh = open(MLOG_PATH, "ab")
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
    global STATIC, MODAL, TRANS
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

    statics = [
        item for item in model.GetChildren(DataModelObjectCategory.Analysis, True)
        if clean(getattr(item, "AnalysisType", "")) == "Static"
    ]
    if len(statics) > 1:
        raise Exception("expected at most one Static analysis, got %d" % len(statics))
    if len(statics) == 0:
        added = model.AddStaticStructuralAnalysis()
        RES["static_creation_mode"] = "Model.AddStaticStructuralAnalysis()"
        RES["static_add_return_name"] = clean(added.Name)
        statics = [
            item for item in model.GetChildren(DataModelObjectCategory.Analysis, True)
            if clean(getattr(item, "AnalysisType", "")) == "Static"
        ]
        if len(statics) != 1:
            raise Exception(
                "after Model.AddStaticStructuralAnalysis() expected one Static analysis, got %d"
                % len(statics)
            )
    else:
        RES["static_creation_mode"] = "existing"
    STATIC = statics[0]
    RES["static_name"] = clean(STATIC.Name)
    RES["static_analysis_type"] = clean(getattr(STATIC, "AnalysisType", ""))

    if METHOD == "msup":
        after = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
        RES["analysis_count_after_creation"] = str(len(after))
        RES["analysis_names_after_creation"] = " | ".join(
            [
                clean(getattr(item, "Name", ""))
                + ":"
                + clean(getattr(item, "AnalysisType", ""))
                for item in after
            ]
        )
        if len(after) != 3:
            raise Exception(
                "expected exactly Static+Modal+Transient analyses, got %d" % len(after)
            )
        if clean(getattr(STATIC, "AnalysisType", "")) != "Static":
            raise Exception("static analysis type mismatch: %r" % clean(getattr(STATIC, "AnalysisType", "")))
        if clean(getattr(MODAL, "AnalysisType", "")) != "Modal":
            raise Exception("modal analysis type mismatch: %r" % clean(getattr(MODAL, "AnalysisType", "")))
        if clean(getattr(TRANS, "AnalysisType", "")).lower() != "transient":
            raise Exception("transient analysis type mismatch: %r" % clean(getattr(TRANS, "AnalysisType", "")))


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
        raise Exception("expected exactly one InitialCondition, got %d" % len(conditions))
    return conditions[0]


def link_static_to_modal():
    if METHOD != "msup":
        return
    condition = find_initial_condition(MODAL)
    RES["modal_initial_condition_name_before"] = clean(condition.Name)
    try:
        before = condition.PreStressEnvironmentModalIC
    except Exception as exc:
        raise Exception("cannot read PreStressEnvironmentModalIC: %r" % (exc,))
    if before is not None:
        if clean(getattr(before, "AnalysisType", "")) not in ("Static", "StaticStructural"):
            raise Exception("existing PreStressEnvironmentModalIC target is not Static")
        if clean(before.Name) != clean(STATIC.Name):
            raise Exception(
                "existing PreStressEnvironmentModalIC links to %r, not %r"
                % (clean(before.Name), clean(STATIC.Name))
            )
        RES["modal_prestress_link_mode"] = "existing"
    else:
        condition.PreStressEnvironmentModalIC = STATIC
        RES["modal_prestress_link_mode"] = "set PreStressEnvironmentModalIC"
    linked = condition.PreStressEnvironmentModalIC
    if linked is None:
        raise Exception("PreStressEnvironmentModalIC is still None after linking")
    linked_type = clean(getattr(linked, "AnalysisType", ""))
    if linked_type not in ("Static", "StaticStructural"):
        raise Exception("prestress link target is not Static: type=%r" % linked_type)
    if clean(linked.Name) != clean(STATIC.Name):
        raise Exception(
            "prestress link verification failed: name=%r expected %r"
            % (clean(linked.Name), clean(STATIC.Name))
        )
    RES["modal_prestress_ic_name_after"] = clean(condition.Name)
    RES["modal_prestress_link_name"] = clean(linked.Name)
    RES["modal_prestress_link_type"] = linked_type
    RES["modal_prestress_link_state"] = state_of(condition)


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

    # v252: FixedSupport must live on the Static Structural analysis; adding it
    # to the prestressed Modal or MSUP Transient left it UnderDefined.
    fixed_static = STATIC.AddFixedSupport()
    fixed_static.Location = make_selection(FIXED_FACE_IDS)
    static_fixed_state = state_of(fixed_static)
    if static_fixed_state != "FullyDefined":
        raise Exception("Static FixedSupport state after assignment is %r" % static_fixed_state)
    DATA["static_fixed"] = fixed_static
    DATA["fixed"] = fixed_static
    RES["fixed_owner_analysis"] = clean(STATIC.Name)
    RES["fixed_support_owner"] = "static_structural"
    RES["fixed_support_scope"] = "Static Structural (upstream prestress)"
    RES["fixed_support_state"] = static_fixed_state
    RES["static_fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])
    RES["static_fixed_support_state"] = static_fixed_state
    RES["fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])


def set_field_components(obj, vector):
    try:
        obj.DefineBy = LoadDefineBy.Components
    except Exception:
        pass
    names = ("XComponent", "YComponent", "ZComponent")
    for index in range(3):
        variable = getattr(obj, names[index]).Output
        if variable is None:
            raise RuntimeError("%s has no output variable" % names[index])
        try:
            variable.DefinitionType = VariableDefinitionType.Discrete
        except Exception:
            pass
        variable.DiscreteValues = [Quantity(float(vector[index]), "N")]


def configure_static_loads():
    if GRAVITY_ENABLED:
        gravity = STATIC.AddEarthGravity()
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
        RES["static_gravity_enabled"] = "1"
        RES["static_gravity_requested_physical_m_s2"] = " | ".join([str(x) for x in physical])
        RES["static_gravity_stored_field_m_s2"] = " | ".join([str(x) for x in stored])
        try:
            RES["static_gravity_direction"] = clean(getattr(gravity, "Direction"))
        except Exception:
            pass
    else:
        RES["static_gravity_enabled"] = "0"
    for index in range(len(FORCE_LOADS)):
        item = FORCE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        vector = [float(x) for x in item["vector_N"]]
        force = STATIC.AddForce()
        force.Location = make_selection(face_ids)
        set_field_components(force, vector)
        RES["static_force_%d_face_ids" % index] = " | ".join([str(x) for x in face_ids])
        RES["static_force_%d_vector_N" % index] = " | ".join([str(x) for x in vector])
    RES["static_force_count"] = str(len(FORCE_LOADS))
    for index in range(len(PRESSURE_LOADS)):
        item = PRESSURE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        magnitude = float(item["magnitude_Pa"])
        pressure = STATIC.AddPressure()
        pressure.Location = make_selection(face_ids)
        pressure.Magnitude = Quantity(magnitude, "Pa")
        RES["static_pressure_%d_face_ids" % index] = " | ".join([str(x) for x in face_ids])
        RES["static_pressure_%d_magnitude_Pa" % index] = str(magnitude)
    RES["static_pressure_count"] = str(len(PRESSURE_LOADS))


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
    static_solution = STATIC.Solution
    DATA["static_solution"] = static_solution
    static_deformation = static_solution.AddTotalDeformation()
    static_stress = static_solution.AddEquivalentStress()
    static_reaction = static_solution.AddForceReaction()
    static_reaction.BoundaryConditionSelection = DATA["static_fixed"]
    DATA["static_deformation"] = static_deformation
    DATA["static_stress"] = static_stress
    DATA["static_reaction"] = static_reaction
    RES["static_deformation_type"] = kind_of(static_deformation)
    RES["static_stress_type"] = kind_of(static_stress)
    RES["static_reaction_type"] = kind_of(static_reaction)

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


def read_static_results():
    require_solved(STATIC, "Static")
    require_solved(STATIC.Solution, "Static.Solution")
    deformation = DATA["static_deformation"]
    require_solved(deformation, "Static TotalDeformation")
    RES["static_total_deformation_maximum"] = clean(deformation.Maximum)
    RES["static_total_deformation_minimum"] = clean(deformation.Minimum)
    stress = DATA["static_stress"]
    require_solved(stress, "Static EquivalentStress")
    RES["static_equivalent_stress_maximum"] = clean(stress.Maximum)
    RES["static_equivalent_stress_minimum"] = clean(stress.Minimum)
    reaction = DATA["static_reaction"]
    require_solved(reaction, "Static ForceReaction")
    for attr in ("Total", "XAxis", "YAxis", "ZAxis"):
        try:
            RES["static_reaction_" + attr.lower()] = clean(getattr(reaction, attr))
        except Exception as exc:
            RES["static_reaction_" + attr.lower()] = "ERR " + repr(exc)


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
    if STATIC is not None:
        RES[prefix + "static_state"] = state_of(STATIC)
        RES[prefix + "static_solution_state"] = state_of(STATIC.Solution)


def solve_model():
    started = time.time()
    model.Solve(True)
    driver = "model.Solve(True)"
    if (
        state_of(STATIC.Solution) != "Solved"
        or state_of(MODAL.Solution) != "Solved"
        or state_of(TRANS.Solution) != "Solved"
    ):
        STATIC.Solution.Solve(True)
        MODAL.Solution.Solve(True)
        TRANS.Solution.Solve(True)
        driver = "model.Solve(True)+ordered Solution.Solve(True)"
    RES["solve_driver"] = driver
    RES["solve_wall_seconds"] = str(round(time.time() - started, 3))
    require_solved(STATIC, "Static analysis")
    require_solved(STATIC.Solution, "Static Solution")
    require_solved(MODAL, "Modal analysis")
    require_solved(MODAL.Solution, "Modal Solution")
    require_solved(TRANS, "Transient analysis")
    require_solved(TRANS.Solution, "Transient Solution")
    record_states("final_")


def main():
    global STATIC, MODAL, TRANS, model
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    mlog("----- prestressed modal transient setup start -----")
    RES["schema_version"] = "1.0"
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via project runner"
    RES["generator"] = "prestressed_modal_transient"
    RES["chain"] = "static_structural -> prestressed_modal -> transient_structural"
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
    link_static_to_modal()
    link_modal_to_transient()
    configure_material(model)
    configure_static_loads()
    configure_modal_settings()
    configure_transient_settings()
    configure_excitation()
    configure_mesh(model)
    configure_results()
    record_states("presolve_")

    solve_model()
    copy_solver_log_setup(STATIC, "solve_out_static.txt")
    copy_solver_log_setup(MODAL, "solve_out_modal.txt")
    copy_solver_log_setup(TRANS, "solve_out_transient.txt")
    read_static_results()
    read_result_values(DATA["total_deformation"], "total_deformation")
    read_result_values(DATA["equivalent_stress"], "equivalent_stress")
    RES["max_total_deformation"] = RES.get("total_deformation_Maximum", "")
    RES["max_total_deformation_over_time"] = RES.get("total_deformation_MaximumOfMaximumOverTime", "")
    RES["max_equivalent_stress"] = RES.get("equivalent_stress_Maximum", "")
    RES["max_equivalent_stress_over_time"] = RES.get("equivalent_stress_MaximumOfMaximumOverTime", "")
    RES["static_solver_files_directory"] = clean(STATIC.SolverFilesDirectory)
    RES["modal_solver_files_directory"] = clean(MODAL.SolverFilesDirectory)
    RES["transient_solver_files_directory"] = clean(TRANS.SolverFilesDirectory)
    RES["setup_complete"] = "1"
    mlog("----- prestressed modal transient setup OK -----")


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


_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Static -> Prestressed Modal -> Transient Structural readback (IronPython 2.7)."""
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


def read_static_result_lower(obj, kind):
    key = "static_result_" + kind
    OUT[key + "_state"] = state_of(obj)
    for prop in ("Maximum", "Minimum", "Total", "XAxis", "YAxis", "ZAxis"):
        if hasattr(obj, prop):
            try:
                OUT[key + "_" + prop.lower()] = clean(getattr(obj, prop))
            except Exception as exc:
                OUT[key + "_" + prop.lower()] = "ERR " + repr(exc)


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
    statics = [a for a in analyses if clean(getattr(a, "AnalysisType", "")) == "Static"]
    if len(statics) != 1:
        raise Exception("expected exactly one Static analysis in readback, got %d" % len(statics))
    if len(modals) != 1:
        raise Exception("expected exactly one Modal analysis in readback, got %d" % len(modals))
    if len(transients) != 1:
        raise Exception("expected exactly one Transient analysis in readback, got %d" % len(transients))
    static = statics[0]
    modal = modals[0]
    trans = transients[0]

    OUT["static_analysis_name"] = clean(static.Name)
    OUT["static_analysis_type"] = clean(getattr(static, "AnalysisType", ""))
    OUT["static_state"] = state_of(static)
    OUT["static_solution_state"] = state_of(static.Solution)
    OUT["final_static_state"] = OUT["static_state"]
    OUT["final_static_solution_state"] = OUT["static_solution_state"]
    try:
        OUT["static_solver_files_directory"] = clean(static.SolverFilesDirectory)
    except Exception as exc:
        OUT["static_solver_files_directory"] = "ERR " + repr(exc)
    copy_solver_log(static, "solve_out_static.txt")
    static_result_kinds = {}
    for child in static.Children:
        child_kind = kind_of(child)
        if child_kind == "FixedSupport":
            OUT["static_fixed_support_state"] = state_of(child)
            OUT["fixed_support_state"] = state_of(child)
            OUT["fixed_support_owner"] = "static_structural"
    for child in static.Solution.Children:
        child_kind = kind_of(child)
        if child_kind in ("TotalDeformation", "EquivalentStress", "ForceReaction"):
            static_result_kinds[child_kind] = child
            read_static_result_lower(child, child_kind)
    for required_kind in ("TotalDeformation", "EquivalentStress", "ForceReaction"):
        if required_kind not in static_result_kinds:
            raise Exception("static result %s missing after update" % required_kind)
        if state_of(static_result_kinds[required_kind]) != "Solved":
            raise Exception("static result %s state after update is %s, expected Solved" % (
                required_kind, state_of(static_result_kinds[required_kind])))
    for required_key in (
        "static_result_TotalDeformation_maximum",
        "static_result_EquivalentStress_maximum",
        "static_result_ForceReaction_total",
    ):
        value = clean(OUT.get(required_key, ""))
        if not value or value.startswith("ERR"):
            raise Exception("%s is empty or unreadable after update" % required_key)
    if OUT.get("static_fixed_support_state") != "FullyDefined":
        raise Exception("Static FixedSupport state after update is %r, expected FullyDefined" % OUT.get(
            "static_fixed_support_state"))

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
        mkind = kind_of(mchild)
        if mkind == "FixedSupport":
            OUT["modal_fixed_support_state"] = state_of(mchild)
        elif mkind == "InitialCondition":
            OUT["modal_initial_condition_name"] = clean(mchild.Name)
            for prop in ("PreStressEnvironmentModalIC", "ModalEnvironmentHarmonicIC"):
                if hasattr(mchild, prop):
                    try:
                        linked = getattr(mchild, prop)
                        if linked is not None:
                            OUT["modal_initial_condition_" + prop + "_name"] = clean(linked.Name)
                            OUT["modal_initial_condition_" + prop + "_type"] = clean(
                                getattr(linked, "AnalysisType", "")
                            )
                        else:
                            OUT["modal_initial_condition_" + prop + "_name"] = "None"
                    except Exception as exc:
                        OUT["modal_initial_condition_" + prop + "_error"] = repr(exc)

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

    if OUT.get("static_state") != "Solved" or OUT.get("static_solution_state") != "Solved":
        raise Exception("Static analysis/solution state after update is %r/%r, expected Solved/Solved" % (
            OUT.get("static_state"), OUT.get("static_solution_state")))
    if OUT.get("modal_state") != "Solved" or OUT.get("modal_solution_state") != "Solved":
        raise Exception("Modal analysis/solution state after update is %r/%r, expected Solved/Solved" % (
            OUT.get("modal_state"), OUT.get("modal_solution_state")))
    if OUT.get("transient_state") != "Solved":
        raise Exception("Transient analysis state after update is %r, expected Solved" % OUT.get("transient_state"))
    if OUT.get("transient_solution_state") != "Solved":
        raise Exception("Transient Solution state after update is %r, expected Solved" % OUT.get("transient_solution_state"))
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


def render_prestressed_modal_transient_setup(
    setup: PrestressedModalTransientSetup,
    mesh_options: MeshOptions | None = None,
) -> str:
    """Render an ASCII IronPython 2.7 three-analysis setup script."""

    setup.validate()
    static = setup.static
    transient = setup.transient
    direction = transient.normalized_force_direction()
    material = transient.material
    assert material is not None
    gravity_vector = (
        list(static.gravity.acceleration_vector_m_s2()) if static.gravity is not None else []
    )
    force_payload = [
        {"face_ids": [int(i) for i in force.face_ids], "vector_N": [float(v) for v in force.vector_N]}
        for force in static.forces
    ]
    pressure_payload = [
        {"face_ids": [int(i) for i in p.face_ids], "magnitude_Pa": float(p.magnitude_Pa)}
        for p in static.pressures
    ]
    replacements = {
        "@METHOD@": json.dumps(transient.method),
        "@ACTIVE_BODY_INDICES@": json.dumps(list(static.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(static.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": _iron_number(transient.element_size_mm),
        "@MAXIMUM_MODES@": str(int(setup.maximum_modes)),
        "@EXCITATION_TYPE@": json.dumps(transient.excitation.type),
        "@EXCITATION_FACE_IDS@": json.dumps(list(transient.excitation.face_ids)),
        "@HISTORY_TIMES_S@": json.dumps(
            [float(point.time_s) for point in transient.excitation.history]
        ),
        "@HISTORY_VALUES@": json.dumps(
            [float(point.value) for point in transient.excitation.history]
        ),
        "@FORCE_DIRECTION@": json.dumps([float(item) for item in direction]),
        "@END_TIME_S@": _iron_number(transient.end_time_s),
        "@TIME_STEP_S@": _iron_number(transient.time_step_s),
        "@DAMPING_RATIO@": _python_literal(
            float(transient.damping_ratio) if transient.damping_ratio is not None else None
        ),
        "@MATERIAL_ENABLED@": "True",
        "@MATERIAL_LABEL@": json.dumps(material.label),
        "@MATERIAL_E_PA@": _iron_number(material.youngs_modulus_Pa),
        "@MATERIAL_NU@": _iron_number(material.poisson_ratio),
        "@MATERIAL_DENSITY@": _iron_number(material.density_kg_m3),
        "@GRAVITY_ENABLED@": "True" if static.gravity is not None else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(material)),
        "@RESULT_PREFIX@": json.dumps(transient.result_prefix),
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
        raise RuntimeError(f"生成的预应力模态瞬态 setup 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的预应力模态瞬态 setup 不是 ASCII")
    return script


def render_prestressed_modal_transient_readback() -> str:
    """Render the ASCII IronPython 2.7 readback script."""

    script = _READBACK_TEMPLATE
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的预应力模态瞬态 readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的预应力模态瞬态 readback 不是 ASCII")
    return script
