"""Mechanical setup generator for Static Structural -> Topology Optimization.

Scope (v1):
  * one active body, one fixed support, explicit E/nu/rho material override;
  * optional gravity / multiple force / pressure loads (same conventions as
    :mod:`cae_auto.ansys.mechanical_static_loads`);
  * density-based topology optimization (``OptimizationType.TopologyDensity``)
    with ``BoundaryConditionType.AllLoadsAndSupports`` fed by
    ``TopologyOptimizationAnalysis.TransferDataFrom(static)``;
  * one design body selection plus optional surface exclusion regions;
  * one objective (MinimizeCompliance / MinimizeMass / MinimizeVolume),
    exactly one of volume or mass retained-percentage constraint, and optional
    member-size manufacturing constraint;
  * optional smoothing / STL export attempted through the v252 API and
    reported honestly as OK or WARNING (never fabricated).

Live facts that shaped this generator are recorded in
``G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase4_topology_probe`` (probe run directory under
``G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//phase4_topology_probe``).
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
import re
from dataclasses import dataclass

from ._iron_helpers import iron_number as _iron_number
from .mechanical_static import SingleMaterialOverride
from .mechanical_static_loads import ForceLoad, GravityLoad, PressureLoad, _finite_number, _validate_face_ids
from .mesh_script import MeshOptions, render_mesh_block

_TOPOLOGY_OBJECTIVES = ("minimize_compliance", "minimize_mass", "minimize_volume")
_OBJECTIVE_ENUM = {
    "minimize_compliance": "ObjectiveType.MinimizeCompliance",
    "minimize_mass": "ObjectiveType.MinimizeMass",
    "minimize_volume": "ObjectiveType.MinimizeVolume",
}


@dataclass(frozen=True)
class TopologyOptimizationSetup:
    """Declarative input for one generated static -> topology Mechanical script."""

    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    element_size_mm: float
    design_body_indices: tuple[int, ...]
    exclude_face_ids: tuple[int, ...] = ()
    gravity: GravityLoad | None = None
    forces: tuple[ForceLoad, ...] = ()
    pressures: tuple[PressureLoad, ...] = ()
    suppress_inactive_bodies: bool = True
    result_prefix: str = "topology"
    material: SingleMaterialOverride | None = None
    optimization_type: str = "topology_density"
    objective: str = "minimize_compliance"
    volume_fraction_percent: float | None = None
    mass_fraction_percent: float | None = None
    member_size_min_mm: float | None = None
    member_size_max_mm: float | None = None
    smoothing: bool = True
    export_stl: bool = True
    max_iterations: int | None = None

    def validate(self) -> None:
        if not self.active_body_indices or any(
            isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in self.active_body_indices
        ):
            raise ValueError("active_body_indices 必须是非空非负整数")
        if len(set(self.active_body_indices)) != len(self.active_body_indices):
            raise ValueError("active_body_indices 不能重复")
        if len(self.active_body_indices) != 1:
            raise ValueError(
                f"拓扑优化 v1 只支持单活动体；收到 active_body_indices={self.active_body_indices!r}"
            )
        if len(self.design_body_indices) != 1 or any(
            isinstance(i, bool) or not isinstance(i, int) or i < 0
            for i in self.design_body_indices
        ):
            raise ValueError("design_body_indices 必须且只能包含一个非负整数实体索引")
        if tuple(self.design_body_indices) != tuple(self.active_body_indices):
            raise ValueError(
                "拓扑优化 v1 设计域必须等于唯一活动体："
                f"design_body_indices={self.design_body_indices!r}, "
                f"active_body_indices={self.active_body_indices!r}"
            )
        _validate_face_ids(self.fixed_face_ids, "fixed_face_ids")
        if self.exclude_face_ids:
            _validate_face_ids(self.exclude_face_ids, "exclude_face_ids")
        if not _finite_number(self.element_size_mm) or self.element_size_mm <= 0:
            raise ValueError("element_size_mm 必须是有限正数")
        if not re.fullmatch(r"[A-Za-z0-9_]+", self.result_prefix):
            raise ValueError("result_prefix 只能含 ASCII 字母数字下划线且非空")
        if not isinstance(self.forces, tuple):
            raise ValueError("forces 必须是 ForceLoad 元组")
        if not isinstance(self.pressures, tuple):
            raise ValueError("pressures 必须是 PressureLoad 元组")
        if self.gravity is None and not self.forces and not self.pressures:
            raise ValueError("至少需要 gravity / forces / pressures 之一")
        if self.gravity is not None:
            self.gravity.validate()
        for force in self.forces:
            force.validate()
        for pressure in self.pressures:
            pressure.validate()
        if self.material is not None:
            self.material.validate()
        if self.optimization_type != "topology_density":
            raise ValueError(
                f"optimization_type 只支持 topology_density；收到 {self.optimization_type!r}"
            )
        if self.objective not in _TOPOLOGY_OBJECTIVES:
            raise ValueError(
                f"objective 必须是 {_TOPOLOGY_OBJECTIVES!r} 之一；收到 {self.objective!r}"
            )
        has_volume = self.volume_fraction_percent is not None
        has_mass = self.mass_fraction_percent is not None
        if has_volume == has_mass:
            raise ValueError(
                "volume_fraction_percent 与 mass_fraction_percent 必须且只能给一个"
            )
        for label, value in (
            ("volume_fraction_percent", self.volume_fraction_percent),
            ("mass_fraction_percent", self.mass_fraction_percent),
        ):
            if value is not None and (not _finite_number(value) or not (0.0 < float(value) < 100.0)):
                raise ValueError(f"{label} 必须是 (0, 100) 内的有限数；收到 {value!r}")
        for label, value in (
            ("member_size_min_mm", self.member_size_min_mm),
            ("member_size_max_mm", self.member_size_max_mm),
        ):
            if value is not None and (not _finite_number(value) or float(value) <= 0):
                raise ValueError(f"{label} 必须是有限正数；收到 {value!r}")
        if (
            self.member_size_min_mm is not None
            and self.member_size_max_mm is not None
            and float(self.member_size_max_mm) < float(self.member_size_min_mm)
        ):
            raise ValueError("member_size_max_mm 不能小于 member_size_min_mm")
        if not isinstance(self.smoothing, bool):
            raise ValueError("smoothing 必须是 bool")
        if not isinstance(self.export_stl, bool):
            raise ValueError("export_stl 必须是 bool")
        if self.max_iterations is not None:
            if (
                isinstance(self.max_iterations, bool)
                or not isinstance(self.max_iterations, int)
                or self.max_iterations < 1
            ):
                raise ValueError(f"max_iterations 必须是 >=1 的整数；收到 {self.max_iterations!r}")


_TOPOLOGY_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Static Structural -> Topology Optimization setup (IronPython 2.7, ASCII)."""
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
DESIGN_BODY_INDICES = @DESIGN_BODY_INDICES@
EXCLUDE_FACE_IDS = @EXCLUDE_FACE_IDS@
OBJECTIVE = @OBJECTIVE@
OBJECTIVE_ENUM_EXPR = @OBJECTIVE_ENUM_EXPR@
VOLUME_FRACTION_PERCENT = @VOLUME_FRACTION_PERCENT@
MASS_FRACTION_PERCENT = @MASS_FRACTION_PERCENT@
MEMBER_SIZE_MIN_MM = @MEMBER_SIZE_MIN_MM@
MEMBER_SIZE_MAX_MM = @MEMBER_SIZE_MAX_MM@
SMOOTHING_ENABLED = @SMOOTHING_ENABLED@
EXPORT_STL_ENABLED = @EXPORT_STL_ENABLED@
MAX_ITERATIONS = @MAX_ITERATIONS@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
PARTIAL_PATH = os.path.join(RD, "results_partial.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
WARNINGS = []


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=True, sort_keys=True))


def to_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def clean(value):
    return to_text(value).replace(u"\x00", u"").strip()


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


def numeric_prefix(raw):
    match = re.match(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", to_text(raw))
    if not match:
        raise RuntimeError("no numeric prefix in %r" % (to_text(raw),))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise RuntimeError("non-finite number %r" % (to_text(raw),))
    return value


def make_selection(ids, selection_enum):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    selection.Ids = [int(item) for item in ids]
    return selection


def set_field_components(obj, vector, unit):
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
        variable.DiscreteValues = [Quantity(float(vector[index]), unit)]


def read_load_components(obj, names):
    out = {}
    for name in names:
        try:
            variable = getattr(obj, name).Output
            out[name] = [clean(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def select_static_analysis(model):
    candidates = []
    for analysis in list(model.GetChildren(DataModelObjectCategory.Analysis, True)):
        if clean(getattr(analysis, "AnalysisType", "")) == "Static":
            candidates.append(analysis)
    if not candidates:
        return model.AddStaticStructuralAnalysis()
    if len(candidates) != 1:
        raise RuntimeError("expected exactly one static analysis, got %d" % len(candidates))
    return candidates[0]


def parse_length_mm(raw):
    text = to_text(raw)
    match = re.match(r"^\s*([-+]?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)\s*(?:\[([^\]]+)\])?\s*$", text)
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


def apply_mesh(mesh):
    # v252 defaults UseAdaptiveSizing=True and ignores an explicit ElementSize.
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


def apply_material_override(model, bodies):
    material_names = sorted(set([unicode(b.Material) for b in bodies]))
    if len(material_names) != 1:
        raise RuntimeError("single-material override requires one pre-existing material, got %r" % material_names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if unicode(m.Name) == material_names[0]]
    if len(matches) != 1:
        raise RuntimeError("cannot uniquely resolve material %r (matches=%d)" % (material_names[0], len(matches)))
    material = matches[0]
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
    return {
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
    # Live v252: raw EarthGravity component outputs are the negation of the
    # physical gravitational acceleration applied by the solver.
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
        try:
            record[prop] = to_text(getattr(gravity, prop))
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
        set_field_components(force, vector, "N")
        record = {
            "load_index": index,
            "load_type": "force",
            "act_constructor": "AddForce",
            "face_ids": face_ids,
            "requested_vector_N": vector,
            "field_output_readback": read_load_components(force, ("XComponent", "YComponent", "ZComponent")),
        }
        try:
            record["define_by"] = to_text(force.DefineBy)
        except Exception as exc:
            record["define_by"] = "ERR " + repr(exc)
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
            try:
                record[prop] = to_text(getattr(pressure, prop))
            except Exception as exc:
                record[prop] = "ERR " + repr(exc)
        try:
            record["visible_magnitude_readback"] = to_text(pressure.GetPropertyValue("Magnitude"))
        except Exception as exc:
            record["visible_magnitude_readback"] = "ERR " + repr(exc)
        records.append(record)
    return records


def find_or_add_optimization_region(topo):
    region = None
    for child in topo.Children:
        if "OptimizationRegion" in kind_of(child):
            region = child
    if region is None:
        region = topo.AddOptimizationRegion()
    if region is None:
        raise RuntimeError("topology analysis has no OptimizationRegion")
    return region


def apply_objective(topo):
    # v252 TransferDataFrom already creates one Objective; adding a second one
    # leaves both UnderDefined and blocks the solve (probe01).
    existing = [child for child in topo.Children if kind_of(child) == "Objective"]
    if existing:
        objective = existing[0]
        for extra in existing[1:]:
            extra.Delete()
    else:
        objective = topo.AddObjective()
    worksheet = objective.Worksheet
    row_count = int(worksheet.RowCount)
    if row_count == 0:
        worksheet.AddRow()
        row_count = int(worksheet.RowCount)
    if row_count < 1:
        raise RuntimeError("ObjectiveWorksheet has no row after AddRow")
    objective_type = eval(OBJECTIVE_ENUM_EXPR)
    worksheet.SetObjectiveType(0, objective_type)
    readback = worksheet.GetObjectiveType(0)
    readback_text = clean(readback)
    expected_text = clean(objective_type)
    expected_tail = expected_text.split(".")[-1]
    if not (
        readback == objective_type
        or readback_text == expected_text
        or readback_text == expected_tail
        or readback_text.endswith("." + expected_tail)
        or expected_tail in readback_text
    ):
        raise RuntimeError(
            "ObjectiveType readback mismatch: expected %r got %r"
            % (OBJECTIVE_ENUM_EXPR, readback_text)
        )
    return {
        "objective_name": OBJECTIVE,
        "requested_objective": OBJECTIVE,
        "requested_objective_enum": OBJECTIVE_ENUM_EXPR,
        "objective_kind": kind_of(objective),
        "objective_reused_existing": len(existing) > 0,
        "objective_row_count": row_count,
        "objective_type_readback": readback_text,
        "objective_type_matches_request": True,
        "objective_state": state_of(objective),
    }


def apply_cover_constraint(topo):
    record = {"mode": None}
    if VOLUME_FRACTION_PERCENT is not None:
        remove_constraints(topo)
        constraint = topo.AddVolumeConstraint()
        constraint_kind = "VolumeConstraint"
        record["mode"] = "volume_fraction_percent"
        requested = float(VOLUME_FRACTION_PERCENT)
    else:
        remove_constraints(topo)
        constraint = topo.AddMassConstraint()
        constraint_kind = "MassConstraint"
        record["mode"] = "mass_fraction_percent"
        requested = float(MASS_FRACTION_PERCENT)
    record["constraint_kind"] = constraint_kind
    record["requested_percent"] = requested
    record["requested_define_by"] = "Constant"
    define_by_set_error = None
    try:
        constraint.DefineBy = ResponseConstraintDefineBy.Constant
    except Exception as exc:
        define_by_set_error = repr(exc)
    try:
        constraint.PercentageToRetain = requested
    except Exception as exc:
        fallback = int(round(requested))
        if float(fallback) != float(requested):
            raise RuntimeError(
                "constraint.PercentageToRetain rejected float %r and integer fallback %d would change the requested value"
                % (requested, fallback)
            )
        WARNINGS.append("constraint.PercentageToRetain float rejected (%r); exact int %d accepted" % (exc, fallback))
        constraint.PercentageToRetain = fallback
    percentage_text = clean(constraint.PercentageToRetain)
    record["percentage_to_retain"] = percentage_text
    percentage_readback = numeric_prefix(percentage_text)
    if abs(percentage_readback - requested) > max(1e-9, 1e-6 * abs(requested)):
        raise RuntimeError(
            "constraint.PercentageToRetain readback mismatch: requested %r got %r"
            % (requested, percentage_text)
        )
    record["percentage_matches_request"] = True
    define_by_text = clean(constraint.DefineBy)
    define_by_lower = define_by_text.lower()
    if not (
        define_by_lower == "constant"
        or define_by_lower.endswith(".constant")
        or "constant" in define_by_lower
    ):
        raise RuntimeError(
            "constraint.DefineBy readback mismatch: expected Constant got %r (set_error=%r)"
            % (define_by_text, define_by_set_error)
        )
    if define_by_set_error is not None:
        WARNINGS.append(
            "constraint.DefineBy assignment raised but readback is Constant: %s" % define_by_set_error
        )
    record["define_by_matches_request"] = True
    for prop in ("PercentageToRetainMin", "PercentageToRetainMax", "DefineBy", "ScopingMethod", "ObjectState"):
        try:
            record[prop] = clean(getattr(constraint, prop))
        except Exception as exc:
            record[prop] = "ERR " + repr(exc)
    return record


def remove_constraints(topo):
    # TransferDataFrom creates a default MassConstraint (50%). Keeping it while
    # adding a VolumeConstraint silently imposes both (observed in probe01).
    removed = []
    for child in list(topo.Children):
        if kind_of(child) in ("MassConstraint", "VolumeConstraint"):
            removed.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")))
            child.Delete()
    return removed


def apply_member_size_constraint(topo):
    if MEMBER_SIZE_MIN_MM is None and MEMBER_SIZE_MAX_MM is None:
        return None
    member = topo.AddMemberSizeManufacturingConstraint()
    record = {"constraint_kind": "MemberSizeManufacturingConstraint"}
    if MEMBER_SIZE_MIN_MM is not None:
        member.Minimum = ManuMemberSizeControlledType.Manual
        member.MinSize = Quantity(float(MEMBER_SIZE_MIN_MM), "mm")
    if MEMBER_SIZE_MAX_MM is not None:
        member.Maximum = ManuMemberSizeControlledType.Manual
        member.MaxSize = Quantity(float(MEMBER_SIZE_MAX_MM), "mm")
    for prop in ("Minimum", "Maximum", "MinSize", "MaxSize", "GapSize", "ThicknessMeasureType", "ScopingMethod", "ObjectState"):
        try:
            record[prop] = clean(getattr(member, prop))
        except Exception as exc:
            record[prop] = "ERR " + repr(exc)
    return record


def apply_max_iterations(topo, value):
    if value is None:
        return "not_requested"
    settings = topo.AnalysisSettings
    for name in ("MaximumNumberOfIterations", "MaxIterations", "MaximumIterations", "NumberOfIterations", "MaxNumIterations"):
        try:
            setattr(settings, name, int(value))
            back = getattr(settings, name)
            if int(back) == int(value):
                return "OK:%s=%s" % (name, clean(back))
        except Exception:
            pass
    for display in ("Maximum Number of Iterations", "Max Iterations", "Maximum Iterations"):
        try:
            current = settings.GetPropertyValue(display)
            # Generic PropertyValue assignment path does not exist on all builds.
            prop = settings.PropertyByName(display)
            setattr(settings, prop.APIName, int(value))
            back = settings.GetPropertyValue(display)
            if int(back) == int(value):
                return "OK:%s=%s" % (display, clean(back))
        except Exception:
            pass
    message = "max_iterations=%d could not be applied through v252 AnalysisSettings API" % int(value)
    raise RuntimeError(message)


def solve_topology(topo):
    last_error = None
    driver = ""
    try:
        topo.Solution.Solve(True)
        driver = "topo.Solution.Solve(True)"
    except Exception as exc:
        last_error = repr(exc)
    if state_of(topo.Solution) != "Solved":
        try:
            topo.Solve(True)
            driver = driver + "+topo.Solve(True)"
        except Exception as exc:
            last_error = repr(exc)
    if state_of(topo.Solution) != "Solved":
        try:
            topo.Solution.Solve(True)
            driver = driver + "+retry topo.Solution.Solve(True)"
        except Exception as exc:
            last_error = repr(exc)
    return driver, last_error


def read_density_result(topo):
    density = None
    for child in topo.Solution.Children:
        if kind_of(child) == "TopologyDensity":
            density = child
    added = False
    if density is None:
        density = topo.Solution.AddTopologyDensity()
        added = True
    evaluate_error = None
    try:
        density.EvaluateAllResults()
    except Exception as exc:
        evaluate_error = repr(exc)
    props = [
        "OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass",
        "PercentVolumeOfOriginal", "PercentMassOfOriginal", "IterationNumber",
        "Minimum", "Maximum",
    ]
    raw = {}
    errors = {}
    parsed = {}
    for prop in props:
        try:
            text = clean(getattr(density, prop))
            raw[prop] = text
            parsed[prop] = numeric_prefix(text)
        except Exception as exc:
            raw[prop] = None
            errors[prop] = repr(exc)
    record = {
        "density_result_added_after_solve": added,
        "evaluate_error": evaluate_error,
        "raw": raw,
        "parsed": parsed,
        "errors": errors,
        "object_state": state_of(density),
    }
    for prop in ("OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass"):
        if prop in parsed and parsed[prop] <= 0:
            errors[prop] = "non-positive %s=%r" % (prop, raw[prop])
    if evaluate_error is not None:
        errors["EvaluateAllResults"] = evaluate_error
    if errors:
        raise RuntimeError("TopologyDensity result incomplete: %r" % errors)
    return record, density


def attempt_smoothing(density):
    if not SMOOTHING_ENABLED:
        return {"status": "skipped", "requested": False}
    try:
        smooth = density.AddSmoothing()
        record = {"requested": True, "kind": kind_of(smooth)}
        # v252 exposes AddSmoothing and the Smoothing object, but
        # Smoothing.Evaluate() hung the Mechanical thread in probe01 on a
        # failed topology solve.  It is deliberately not invoked here until a
        # valid-solve probe confirms it; report honestly instead of faking.
        try:
            record["default_move_limit"] = clean(getattr(smooth, "MoveLimit", ""))
            record["default_export_model"] = clean(getattr(smooth, "ExportModel", ""))
            record["default_file_name"] = clean(getattr(smooth, "FileName", ""))
            record["object_state"] = state_of(smooth)
        except Exception as exc:
            record["readback_error"] = repr(exc)
        record["status"] = "WARN"
        record["error"] = "Smoothing.Evaluate deferred: not live-verified on a solved model"
        WARNINGS.append(record["error"])
        return record
    except Exception as exc:
        WARNINGS.append("smoothing requested but AddSmoothing failed: %r" % exc)
        return {"requested": True, "status": "WARN", "error": repr(exc)}


def attempt_export_stl(density):
    if not EXPORT_STL_ENABLED:
        return {"status": "skipped", "requested": False}
    out_path = os.path.join(RD, "topology_density.stl")
    record = {"requested": True, "path": out_path}
    try:
        if hasattr(density, "ExportStl"):
            try:
                density.ExportStl(out_path, None)
            except TypeError:
                density.ExportStl(out_path)
            record["api"] = "TopologyDensity.ExportStl"
        else:
            record["api"] = "none"
            WARNINGS.append("export_stl requested but v252 TopologyDensity has no ExportStl method")
            record["status"] = "WARN"
            record["error"] = "TopologyDensity.ExportStl unavailable"
            record["file_exists"] = os.path.isfile(out_path)
            return record
        record["file_exists"] = os.path.isfile(out_path)
        record["file_size"] = os.path.getsize(out_path) if os.path.isfile(out_path) else -1
        record["status"] = "OK" if record["file_exists"] and record["file_size"] > 0 else "WARN"
        if record["status"] != "OK":
            WARNINGS.append("export_stl call returned but no non-empty STL was written: %r" % out_path)
        return record
    except Exception as exc:
        WARNINGS.append("export_stl requested but failed: %r" % exc)
        record["status"] = "WARN"
        record["error"] = repr(exc)
        record["file_exists"] = os.path.isfile(out_path)
        return record


SOLVE_LOGS = {}


def copy_solver_log(analysis, filename):
    try:
        folder = clean(analysis.SolverFilesDirectory)
        source = os.path.join(folder, "solve.out")
        if not os.path.isfile(source):
            raise RuntimeError("solver log missing: %s" % source)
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
        SOLVE_LOGS["copied_" + filename] = str(len(payload))
    except Exception as exc:
        SOLVE_LOGS["solve_log_" + filename + "_error"] = repr(exc)
        raise


def main():
    global model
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

    material_record = {"mode": "model_default_unmodified"}
    if MATERIAL_ENABLED:
        material_record = apply_material_override(model, bodies)

    active_masses = []
    for index in ACTIVE_BODY_INDICES:
        entry = {"body_index": index}
        try:
            entry["mass"] = to_text(bodies[index].Mass)
        except Exception as exc:
            entry["mass"] = "ERR " + repr(exc)
        active_masses.append(entry)

    static = select_static_analysis(model)
    selection_enum = SelectionTypeEnum.GeometryEntities

    fixed = static.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    gravity_record = None
    if GRAVITY_ENABLED:
        gravity_record = apply_gravity_load(static)
    force_records = apply_force_loads(static, selection_enum)
    pressure_records = apply_pressure_loads(static, selection_enum)

    mesh_info = apply_mesh(model.Mesh)
    deformation = static.Solution.AddTotalDeformation()
    stress = static.Solution.AddEquivalentStress()
    reaction = static.Solution.AddForceReaction()
    reaction.BoundaryConditionSelection = fixed

    static_t0 = time.time()
    model.Solve(True)
    if state_of(static) != "Solved" or state_of(static.Solution) != "Solved":
        raise RuntimeError("static stage not Solved after model.Solve(True): %s/%s" % (
            state_of(static), state_of(static.Solution)))
    static_solve_seconds = round(time.time() - static_t0, 3)
    copy_solver_log(static, "solve_out_static.txt")

    topo = model.AddTopologyOptimizationAnalysis()
    try:
        topo.TransferDataFrom(static)
    except Exception as exc:
        raise RuntimeError("TransferDataFrom(static) failed: %r" % exc)
    region = find_or_add_optimization_region(topo)
    region.BoundaryCondition = BoundaryConditionType.AllLoadsAndSupports
    region.OptimizationType = OptimizationType.TopologyDensity
    design_geo_ids = [int(bodies[index].GetGeoBody().Id) for index in DESIGN_BODY_INDICES]
    region.DesignRegionLocation = make_selection(design_geo_ids, selection_enum)
    region_record = {
        "BoundaryCondition": clean(getattr(region, "BoundaryCondition", "")),
        "OptimizationType": clean(getattr(region, "OptimizationType", "")),
        "design_body_geometry_ids": design_geo_ids,
        "exclude_face_ids": [int(x) for x in EXCLUDE_FACE_IDS],
    }
    if EXCLUDE_FACE_IDS:
        try:
            region.ExclusionScopingMethod = GeometryDefineByType.Geometry
        except Exception as exc:
            WARNINGS.append("ExclusionScopingMethod could not be set to Geometry: %r" % exc)
        region.ExclusionRegionLocation = make_selection(EXCLUDE_FACE_IDS, selection_enum)
        try:
            region_record["exclusion_location_ids"] = [int(x) for x in list(region.ExclusionRegionLocation.Ids)]
        except Exception as exc:
            region_record["exclusion_location_ids_error"] = repr(exc)
        try:
            region_record["ExclusionScopingMethod"] = clean(region.ExclusionScopingMethod)
        except Exception as exc:
            region_record["ExclusionScopingMethod_error"] = repr(exc)

    objective_record = apply_objective(topo)
    cover_record = apply_cover_constraint(topo)
    member_record = apply_member_size_constraint(topo)
    max_iter_status = apply_max_iterations(topo, MAX_ITERATIONS)

    topo_t0 = time.time()
    driver, last_error = solve_topology(topo)
    topo_solve_seconds = round(time.time() - topo_t0, 3)
    if state_of(topo) != "Solved" or state_of(topo.Solution) != "Solved":
        raise RuntimeError("topology stage not Solved: topo=%s solution=%s driver=%s error=%s" % (
            state_of(topo), state_of(topo.Solution), driver, last_error))
    copy_solver_log(topo, "solve_out_topology.txt")

    density_record, density = read_density_result(topo)
    smoothing_record = attempt_smoothing(density)
    export_record = attempt_export_stl(density)

    # density may have been updated by smoothing; re-read metrics before writing.
    density_record, density = read_density_result(topo)

    flat = {
        "topology_original_volume": density_record["raw"].get("OriginalVolume"),
        "topology_final_volume": density_record["raw"].get("FinalVolume"),
        "topology_original_mass": density_record["raw"].get("OriginalMass"),
        "topology_final_mass": density_record["raw"].get("FinalMass"),
        "topology_percent_volume_of_original": density_record["raw"].get("PercentVolumeOfOriginal"),
        "topology_percent_mass_of_original": density_record["raw"].get("PercentMassOfOriginal"),
        "topology_iteration_number": density_record["raw"].get("IterationNumber"),
        "topology_density_minimum": density_record["raw"].get("Minimum"),
        "topology_density_maximum": density_record["raw"].get("Maximum"),
    }
    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "generator": "topology_static",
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
        "reaction_total": to_text(reaction.Total),
        "reaction_x": to_text(reaction.XAxis),
        "reaction_y": to_text(reaction.YAxis),
        "reaction_z": to_text(reaction.ZAxis),
        "deformation_min": to_text(deformation.Minimum),
        "stress_min": to_text(stress.Minimum),
        "static_state": state_of(static),
        "static_solution_state": state_of(static.Solution),
        "static_solve_seconds": static_solve_seconds,
        "topology_analysis_name": clean(topo.Name),
        "topology_analysis_type": clean(getattr(topo, "AnalysisType", "")),
        "topology_state": state_of(topo),
        "topology_solution_state": state_of(topo.Solution),
        "topology_solve_driver": driver,
        "topology_solve_seconds": topo_solve_seconds,
        "topology_link_transfer": "TransferDataFrom(static)",
        "topology_region": region_record,
        "topology_objective": objective_record,
        "topology_cover_constraint": cover_record,
        "topology_member_size_constraint": member_record,
        "topology_max_iterations_status": max_iter_status,
        "topology_requested_max_iterations": MAX_ITERATIONS,
        "topology_requested_objective_enum": OBJECTIVE_ENUM_EXPR,
        "topology_requested_percentage_to_retain": cover_record["requested_percent"],
        "topology_requested_define_by": "Constant",
        "topology_smoothing": smoothing_record,
        "topology_export_stl": export_record,
        "topology_density_result": density_record,
        "warnings": list(WARNINGS),
        "setup_complete": "1",
        "readback_status": "OK",
    }
    result.update(SOLVE_LOGS)
    result.update(flat)
    write_json(RESULT_PATH, result)


try:
    main()
    status = "OK"
except Exception as exc:
    try:
        write_text(PARTIAL_PATH, json.dumps({"error": repr(exc), "warnings": WARNINGS}, ensure_ascii=True, sort_keys=True))
    except Exception:
        pass
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


_TOPOLOGY_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Static Structural -> Topology Optimization readback (IronPython 2.7, ASCII)."""
import json
import os
import re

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


def numeric_prefix(raw):
    match = re.match(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", clean(raw))
    if not match:
        raise RuntimeError("no numeric prefix in %r" % (clean(raw),))
    value = float(match.group(1))
    if value != value or value == float("inf") or value == float("-inf"):
        raise RuntimeError("non-finite number %r" % (clean(raw),))
    return value


def write_json(name, data):
    path = os.path.join(RD, name)
    fh = open(path, "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


try:
    model = ExtAPI.DataModel.Project.Model
    OUT["schema_version"] = "1.0"
    OUT["solver"] = "ANSYS Mechanical via Workbench"
    OUT["generator"] = "topology_static"
    analyses = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = str(len(analyses))
    static = None
    topo = None
    for analysis in analyses:
        analysis_type = clean(getattr(analysis, "AnalysisType", ""))
        name = clean(getattr(analysis, "Name", ""))
        lower = (analysis_type + " " + name).lower()
        prefix = "static" if analysis_type == "Static" else ("topology" if "topology" in lower else kind_of(analysis).lower())
        OUT[prefix + "_analysis_name"] = name
        OUT[prefix + "_analysis_type"] = analysis_type
        OUT[prefix + "_analysis_state"] = state_of(analysis)
        OUT[prefix + "_solution_state"] = state_of(analysis.Solution)
        children = []
        for child in analysis.Children:
            children.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child))
        OUT[prefix + "_children"] = " || ".join(children)
        if analysis_type == "Static":
            static = analysis
        if "topology" in lower:
            topo = analysis
        for child in analysis.Children:
            if "OptimizationRegion" in kind_of(child):
                OUT[prefix + "_optimization_region_boundary"] = clean(getattr(child, "BoundaryCondition", ""))
                OUT[prefix + "_optimization_region_type"] = clean(getattr(child, "OptimizationType", ""))

    if static is not None:
        for child in static.Solution.Children:
            child_kind = kind_of(child)
            if child_kind in ("TotalDeformation", "EquivalentStress", "ForceReaction"):
                for prop in ("Maximum", "Minimum", "Total", "XAxis", "YAxis", "ZAxis"):
                    try:
                        OUT["static_" + child_kind + "_" + prop.lower()] = clean(getattr(child, prop))
                    except Exception:
                        pass

    if topo is None:
        for analysis in analyses:
            try:
                for child in analysis.Solution.Children:
                    if kind_of(child) == "TopologyDensity":
                        topo = analysis
            except Exception:
                pass
    if topo is None:
        raise RuntimeError("topology analysis not found after reopen")
    OUT["topology_found"] = "1"
    OUT["topology_analysis_name"] = clean(topo.Name)
    OUT["topology_analysis_type"] = clean(getattr(topo, "AnalysisType", ""))
    OUT["topology_state"] = state_of(topo)
    OUT["topology_solution_state"] = state_of(topo.Solution)
    if state_of(topo) != "Solved" or state_of(topo.Solution) != "Solved":
        raise RuntimeError("topology state after reopen is %s/%s, expected Solved/Solved" % (
            state_of(topo), state_of(topo.Solution)))
    if static is None or state_of(static) != "Solved" or state_of(static.Solution) != "Solved":
        raise RuntimeError("static state after reopen is not Solved/Solved")

    density = None
    solution_children = []
    for child in topo.Solution.Children:
        solution_children.append(kind_of(child) + "|" + clean(getattr(child, "Name", "")) + "|" + state_of(child))
        if kind_of(child) == "TopologyDensity":
            density = child
    OUT["topology_solution_children"] = " || ".join(solution_children)
    if density is None:
        raise RuntimeError("TopologyDensity result missing after reopen")
    props = [
        "OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass",
        "PercentVolumeOfOriginal", "PercentMassOfOriginal", "IterationNumber",
        "Minimum", "Maximum",
    ]
    raw = {}
    parsed = {}
    errors = {}
    for prop in props:
        try:
            text = clean(getattr(density, prop))
            raw[prop] = text
            parsed[prop] = numeric_prefix(text)
        except Exception as exc:
            raw[prop] = None
            errors[prop] = repr(exc)
    for prop in ("OriginalVolume", "FinalVolume", "OriginalMass", "FinalMass"):
        if prop in parsed and parsed[prop] <= 0:
            errors[prop] = "non-positive %s=%r" % (prop, raw[prop])
    for prop in ("PercentVolumeOfOriginal", "PercentMassOfOriginal"):
        if prop in parsed and (parsed[prop] < 0 or parsed[prop] > 1000):
            errors[prop] = "implausible %s=%r" % (prop, raw[prop])
    if errors:
        OUT["topology_density_errors"] = json.dumps(errors, ensure_ascii=True, sort_keys=True)
        raise RuntimeError("TopologyDensity readback invalid: %r" % errors)
    OUT["topology_density_state"] = state_of(density)
    if OUT["topology_density_state"] != "Solved":
        raise RuntimeError("TopologyDensity state after reopen is %r, expected Solved" % (
            OUT["topology_density_state"],))
    OUT["topology_density_result"] = json.dumps({"raw": raw, "parsed": parsed}, ensure_ascii=True, sort_keys=True)
    OUT["topology_original_volume"] = raw["OriginalVolume"]
    OUT["topology_final_volume"] = raw["FinalVolume"]
    OUT["topology_original_mass"] = raw["OriginalMass"]
    OUT["topology_final_mass"] = raw["FinalMass"]
    OUT["topology_percent_volume_of_original"] = raw["PercentVolumeOfOriginal"]
    OUT["topology_percent_mass_of_original"] = raw["PercentMassOfOriginal"]
    OUT["topology_iteration_number"] = raw["IterationNumber"]
    OUT["topology_density_minimum"] = raw["Minimum"]
    OUT["topology_density_maximum"] = raw["Maximum"]
    setup_path = os.path.join(RD, "results.json")
    if not os.path.isfile(setup_path):
        raise RuntimeError("setup results.json missing for topology request verification")
    setup_fh = open(setup_path, "rb")
    try:
        setup_payload = setup_fh.read().decode("utf-8")
    finally:
        setup_fh.close()
    setup = json.loads(setup_payload)
    if not isinstance(setup, dict):
        raise RuntimeError("setup results.json is not a JSON object")
    cover = setup.get("topology_cover_constraint")
    objective_setup = setup.get("topology_objective")
    if not isinstance(cover, dict) or not isinstance(objective_setup, dict):
        raise RuntimeError("setup results.json lacks topology request records")
    requested_percent = float(cover["requested_percent"])
    constraint_kind = clean(cover.get("constraint_kind", ""))
    requested_objective_enum = clean(objective_setup.get("requested_objective_enum", ""))
    requested_max_iterations = setup.get("topology_requested_max_iterations")

    constraint = None
    matching_constraints = [child for child in topo.Children if kind_of(child) == constraint_kind]
    if len(matching_constraints) != 1:
        raise RuntimeError("expected one %s in topology analysis, got %d" % (
            constraint_kind, len(matching_constraints)))
    constraint = matching_constraints[0]
    percent_got = numeric_prefix(clean(constraint.PercentageToRetain))
    if abs(percent_got - requested_percent) > max(1e-9, 1e-6 * abs(requested_percent)):
        raise RuntimeError("topology PercentageToRetain mismatch: requested %r got %r" % (
            requested_percent, clean(constraint.PercentageToRetain)))
    OUT["topology_requested_percentage_to_retain"] = percent_got
    OUT["topology_requested_percentage_matches"] = True
    define_by_text = clean(constraint.DefineBy).lower()
    if not (
        define_by_text == "constant"
        or define_by_text.endswith(".constant")
        or "constant" in define_by_text
    ):
        raise RuntimeError("topology constraint DefineBy mismatch: expected Constant got %r" % (
            clean(constraint.DefineBy),))
    OUT["topology_requested_define_by"] = "Constant"
    OUT["topology_define_by_matches"] = True

    objectives = [child for child in topo.Children if kind_of(child) == "Objective"]
    if len(objectives) < 1:
        raise RuntimeError("no Objective child in topology analysis after reopen")
    objective_text = clean(objectives[0].Worksheet.GetObjectiveType(0))
    objective_tail = requested_objective_enum.split(".")[-1]
    if not (
        requested_objective_enum
        and (
            objective_text == requested_objective_enum
            or objective_text == objective_tail
            or objective_text.endswith("." + objective_tail)
            or objective_tail in objective_text
        )
    ):
        raise RuntimeError("topology ObjectiveType mismatch: requested %r got %r" % (
            requested_objective_enum, objective_text))
    OUT["topology_requested_objective_enum"] = requested_objective_enum
    OUT["topology_objective_type_matches"] = True

    if requested_max_iterations is not None:
        settings = topo.AnalysisSettings
        found_max_iter = False
        readback_max_iter = None
        for name in ("MaximumNumberOfIterations", "MaxIterations", "MaximumIterations", "NumberOfIterations", "MaxNumIterations"):
            try:
                candidate = getattr(settings, name)
                candidate_num = numeric_prefix(clean(candidate))
                if abs(candidate_num - float(int(requested_max_iterations))) <= 1e-9:
                    found_max_iter = True
                    readback_max_iter = clean(candidate)
                    break
            except Exception:
                pass
        if not found_max_iter:
            for display in ("Maximum Number of Iterations", "Max Iterations", "Maximum Iterations"):
                try:
                    candidate = settings.GetPropertyValue(display)
                    candidate_num = numeric_prefix(clean(candidate))
                    if abs(candidate_num - float(int(requested_max_iterations))) <= 1e-9:
                        found_max_iter = True
                        readback_max_iter = clean(candidate)
                        break
                except Exception:
                    pass
        if not found_max_iter:
            raise RuntimeError("topology max_iterations requested %r not readable from AnalysisSettings" % (
                requested_max_iterations,))
        OUT["topology_requested_max_iterations"] = requested_max_iterations
        OUT["topology_max_iterations_readback"] = readback_max_iter
        OUT["topology_max_iterations_matches"] = True
    else:
        OUT["topology_requested_max_iterations"] = None
        OUT["topology_max_iterations_matches"] = "not_requested"
    OUT["mesh_element_size"] = clean(model.Mesh.ElementSize)
    OUT["mesh_use_adaptive_sizing"] = clean(model.Mesh.UseAdaptiveSizing)
    OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


def _iron_optional_number(value: float | None) -> str:
    return "None" if value is None else repr(float(value))


def _iron_optional_int(value: int | None) -> str:
    return "None" if value is None else str(int(value))


def render_topology_static_setup(
    config: TopologyOptimizationSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render the ASCII IronPython 2.7 static -> topology setup script."""
    config.validate()
    gravity_vector = (
        list(config.gravity.acceleration_vector_m_s2()) if config.gravity is not None else []
    )
    force_payload = [
        {"face_ids": [int(i) for i in force.face_ids], "vector_N": [float(v) for v in force.vector_N]}
        for force in config.forces
    ]
    pressure_payload = [
        {"face_ids": [int(i) for i in pressure.face_ids], "magnitude_Pa": float(pressure.magnitude_Pa)}
        for pressure in config.pressures
    ]
    material = config.material
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": _iron_number(config.element_size_mm),
        "@SUPPRESS_INACTIVE@": "True" if config.suppress_inactive_bodies else "False",
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MATERIAL_ENABLED@": "True" if material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(material.label if material else ""),
        "@MATERIAL_E_PA@": _iron_number(material.youngs_modulus_Pa) if material else "0.0",
        "@MATERIAL_NU@": _iron_number(material.poisson_ratio) if material else "0.0",
        "@MATERIAL_DENSITY@": _iron_number(material.density_kg_m3) if material else "0.0",
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(material)),
        "@GRAVITY_ENABLED@": "True" if config.gravity is not None else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
        "@DESIGN_BODY_INDICES@": json.dumps(list(config.design_body_indices)),
        "@EXCLUDE_FACE_IDS@": json.dumps(list(config.exclude_face_ids)),
        "@OBJECTIVE@": json.dumps(config.objective),
        "@OBJECTIVE_ENUM_EXPR@": json.dumps(_OBJECTIVE_ENUM[config.objective]),
        "@VOLUME_FRACTION_PERCENT@": _iron_optional_number(config.volume_fraction_percent),
        "@MASS_FRACTION_PERCENT@": _iron_optional_number(config.mass_fraction_percent),
        "@MEMBER_SIZE_MIN_MM@": _iron_optional_number(config.member_size_min_mm),
        "@MEMBER_SIZE_MAX_MM@": _iron_optional_number(config.member_size_max_mm),
        "@SMOOTHING_ENABLED@": "True" if config.smoothing else "False",
        "@EXPORT_STL_ENABLED@": "True" if config.export_stl else "False",
        "@MAX_ITERATIONS@": _iron_optional_int(config.max_iterations),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    script = _TOPOLOGY_SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 topology setup 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 topology setup 不是 ASCII")
    return script


def render_topology_static_readback() -> str:
    script = _TOPOLOGY_READBACK_TEMPLATE
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 topology readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 topology readback 不是 ASCII")
    return script
