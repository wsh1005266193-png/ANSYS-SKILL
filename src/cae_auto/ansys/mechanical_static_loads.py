"""Mechanical static-structural setup generator with gravity, pressure and multiple forces.

Extends the narrow single-force generator in :mod:`cae_auto.ansys.mechanical_static`
without changing it: same IronPython 2.7 ``Model.SendCommand`` transport, same
single-material in-place override, fixed support, automatic mesh at a global
element size, and total deformation / equivalent stress / reaction force output.

Load coverage (all optional, at least one required):

* ``GravityLoad`` -> ``analysis.AddEarthGravity()`` with X/Y/Z component fields
  in the active unit system (m, N, Pa, kg, s -> ``m/s^2``).
* ``ForceLoad`` (0..N) -> one ``analysis.AddForce()`` object per entry, nodal
  components on the given faces (same ACT pattern as the verified single force).
* ``PressureLoad`` (0..N) -> one ``analysis.AddPressure()`` object per entry,
  normal-to-face magnitude in Pa on the given faces.

EarthGravity sign convention (verified live on ANSYS 2025 R2 v252, unit system
m-N-Pa-kg): the raw component field outputs (``XComponent.Output`` ...
``ZComponent.Output``) read back the NEGATIVE of the physical gravitational
acceleration shown in the details view / applied by the solver.  For example,
fresh ``AddEarthGravity()`` has ``Direction == "NegativeZAxis"``, the visible
``ZComponent`` property is ``-9.80665 [m sec^-1 sec^-1]``, while the raw field
output is ``+9.80665``.  ``GravityLoad.direction`` is the physical direction in
which gravity pulls the body; :func:`gravity_components_for_act` negates that
acceleration vector when writing the component fields.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from cae_auto.engineering_data import material_xml_for_override

from .materials_import import LinearElasticMaterial, build_matml_library
from .mechanical_bolts import BeamBoltEquivalent
from .mechanical_static import SingleMaterialOverride
from .mesh_script import MeshOptions, render_mesh_block

_STANDARD_GRAVITY_M_S2 = 9.80665


@dataclass(frozen=True)
class GravityLoad:
    """Uniform gravitational acceleration (body force = density * acceleration).

    ``direction`` is the physical pull direction (does not need to be a unit
    vector; it is normalized).  ``acceleration_m_s2`` is the magnitude, e.g.
    9.80665 for standard gravity.
    """

    acceleration_m_s2: float
    direction: tuple[float, float, float] = (0.0, 0.0, -1.0)

    def validate(self) -> None:
        if not _finite_number(self.acceleration_m_s2) or self.acceleration_m_s2 <= 0:
            raise ValueError("gravity.acceleration_m_s2 必须是有限正数")
        if len(self.direction) != 3 or not all(_finite_number(v) for v in self.direction):
            raise ValueError("gravity.direction 必须是 3 个有限数")
        if math.sqrt(sum(float(v) * float(v) for v in self.direction)) <= 0:
            raise ValueError("gravity.direction 不能是零向量")

    def acceleration_vector_m_s2(self) -> tuple[float, float, float]:
        """Physical gravitational acceleration vector (pull direction * magnitude)."""
        self.validate()
        dx, dy, dz = (float(v) for v in self.direction)
        norm = math.sqrt(dx * dx + dy * dy + dz * dz)
        a = float(self.acceleration_m_s2)
        return (a * dx / norm, a * dy / norm, a * dz / norm)


@dataclass(frozen=True)
class ForceLoad:
    """One nodal force object on a set of faces with three global components in N."""

    face_ids: tuple[int, ...]
    vector_N: tuple[float, float, float]

    def validate(self) -> None:
        _validate_face_ids(self.face_ids, "force.face_ids")
        if len(self.vector_N) != 3 or not all(_finite_number(v) for v in self.vector_N):
            raise ValueError("force.vector_N 必须是 3 个有限数")
        if all(float(v) == 0 for v in self.vector_N):
            raise ValueError("force.vector_N 不能是零向量")


@dataclass(frozen=True)
class PressureLoad:
    """One normal pressure load on a set of faces, magnitude in Pa (> 0)."""

    face_ids: tuple[int, ...]
    magnitude_Pa: float

    def validate(self) -> None:
        _validate_face_ids(self.face_ids, "pressure.face_ids")
        if not _finite_number(self.magnitude_Pa) or self.magnitude_Pa <= 0:
            raise ValueError("pressure.magnitude_Pa 必须是有限正数")


@dataclass(frozen=True)
class MechanicalStaticLoadsSetup:
    """Declarative input for one generated static-structural Mechanical script."""

    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    element_size_mm: float
    gravity: GravityLoad | None = None
    forces: tuple[ForceLoad, ...] = ()
    pressures: tuple[PressureLoad, ...] = ()
    suppress_inactive_bodies: bool = True
    result_prefix: str = "static_loads"
    material: SingleMaterialOverride | None = None
    bolts: tuple[BeamBoltEquivalent, ...] = ()
    bolt_materials: tuple[LinearElasticMaterial, ...] = ()
    bolt_body_pairs: tuple[tuple[int, int], ...] = ()

    def validate(self) -> None:
        if not self.active_body_indices or any(
            isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in self.active_body_indices
        ):
            raise ValueError("active_body_indices 必须是非空非负整数")
        if len(set(self.active_body_indices)) != len(self.active_body_indices):
            raise ValueError("active_body_indices 不能重复")
        _validate_face_ids(self.fixed_face_ids, "fixed_face_ids")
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
        if not isinstance(self.bolts, tuple):
            raise ValueError("bolts 必须是 BeamBoltEquivalent 元组")
        bolt_ids: list[str] = []
        for bolt in self.bolts:
            if not isinstance(bolt, BeamBoltEquivalent):
                raise ValueError("bolts 元素必须是 BeamBoltEquivalent")
            bolt.validate()
            bolt_ids.append(bolt.bolt_id)
        if len(set(bolt_ids)) != len(bolt_ids):
            raise ValueError("bolts 的 bolt_id 不能重复")
        if not isinstance(self.bolt_materials, tuple):
            raise ValueError("bolt_materials 必须是 LinearElasticMaterial 元组")
        material_names: list[str] = []
        for bolt_material in self.bolt_materials:
            if not isinstance(bolt_material, LinearElasticMaterial):
                raise ValueError("bolt_materials 元素必须是 LinearElasticMaterial")
            bolt_material.validate()
            material_names.append(bolt_material.name)
        if len(set(material_names)) != len(material_names):
            raise ValueError("bolt_materials 的名称不能重复")
        if not isinstance(self.bolt_body_pairs, tuple):
            raise ValueError("bolt_body_pairs 必须是 (reference_body, mobile_body) 元组")
        if self.bolts and len(self.bolt_body_pairs) != len(self.bolts):
            raise ValueError(
                f"bolt_body_pairs 长度 {len(self.bolt_body_pairs)} 必须与 bolts 数 {len(self.bolts)} 一致"
            )
        if self.bolt_body_pairs and not self.bolts:
            raise ValueError("bolt_body_pairs 非空时必须同时给 bolts")
        for pair in self.bolt_body_pairs:
            if (
                not isinstance(pair, tuple)
                or len(pair) != 2
                or any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in pair)
            ):
                raise ValueError(f"bolt_body_pairs 每项必须是非负整数二元组: {pair!r}")
            if pair[0] == pair[1]:
                raise ValueError(f"bolt_body_pairs 的参考/移动实体不能相同: {pair!r}")


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _validate_face_ids(face_ids: tuple[int, ...], label: str) -> None:
    if not face_ids or any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in face_ids):
        raise ValueError(f"{label} 必须非空且为非负整数")
    if len(set(face_ids)) != len(face_ids):
        raise ValueError(f"{label} 不能重复")


def gravity_components_for_act(gravity: GravityLoad) -> tuple[float, float, float]:
    """Return the X/Y/Z triplet to store in EarthGravity raw component fields.

    Live v252 evidence: raw ``Field.Output.DiscreteValues`` of EarthGravity are
    sign-inverted relative to the physical pull direction (see module docstring),
    therefore the physical acceleration vector is negated before writing.
    """
    ax, ay, az = gravity.acceleration_vector_m_s2()
    return (-ax, -ay, -az)


def expected_gravity_body_force_N(mass_kg: float, gravity: GravityLoad) -> tuple[float, float, float]:
    """Expected total gravity body force vector on a mass in kg: m * a_vector."""
    if not _finite_number(mass_kg) or mass_kg <= 0:
        raise ValueError("mass_kg 必须是有限正数")
    ax, ay, az = gravity.acceleration_vector_m_s2()
    m = float(mass_kg)
    return (m * ax, m * ay, m * az)


def sum_force_vectors_N(forces: tuple[ForceLoad, ...]) -> tuple[float, float, float]:
    """Vector sum of all explicit force loads (each validated) in N."""
    sx = sy = sz = 0.0
    for force in forces:
        force.validate()
        sx += float(force.vector_N[0])
        sy += float(force.vector_N[1])
        sz += float(force.vector_N[2])
    return (sx, sy, sz)


def expected_support_reaction_N(
    *,
    force_sum_N: tuple[float, float, float] = (0.0, 0.0, 0.0),
    gravity_body_force_N: tuple[float, float, float] = (0.0, 0.0, 0.0),
    pressure_resultant_N: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> tuple[float, float, float]:
    """Static equilibrium support reaction at the fixed support: -(applied loads).

    Sign convention matches Mechanical ``ForceReaction`` on a fixed support as
    observed in this project: an applied +Y force produces a negative
    ``YAxis`` reaction.  The pressure resultant is not derived here because
    it depends on face area and normal; compute it from inventory geometry
    (pressure * area along the inward normal) and pass it in.
    """
    vectors = (force_sum_N, gravity_body_force_N, pressure_resultant_N)
    total = [0.0, 0.0, 0.0]
    for vector in vectors:
        if len(vector) != 3 or not all(_finite_number(v) for v in vector):
            raise ValueError("载荷向量必须是 3 个有限数")
        for axis in range(3):
            total[axis] += float(vector[axis])
    return (-total[0], -total[1], -total[2])


_TEMPLATE = r'''"""CAE-AUTO generated Mechanical static setup with gravity/pressure/forces (IronPython 2.7)."""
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
GRAVITY_ENABLED = @GRAVITY_ENABLED@
GRAVITY_ACCEL_VECTOR_M_S2 = @GRAVITY_ACCEL_VECTOR_M_S2@
FORCE_LOADS = @FORCE_LOADS@
PRESSURE_LOADS = @PRESSURE_LOADS@
BOLT_COUNT = @BOLT_COUNT@
BOLTS_JSON = @BOLTS_JSON@
BOLTS = json.loads(BOLTS_JSON)
BOLT_MATERIALS_XML = @BOLT_MATERIALS_XML@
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


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def to_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def require_solved(obj, label):
    try:
        state = unicode(obj.ObjectState).strip()
    except Exception as exc:
        raise RuntimeError("%s ObjectState unreadable: %r" % (label, exc))
    if state != "Solved":
        raise RuntimeError("%s ObjectState is %r, expected Solved" % (label, state))


def require_metric(obj, attr, label):
    try:
        text = unicode(getattr(obj, attr)).replace(u"\x00", u"").strip()
    except Exception as exc:
        raise RuntimeError("%s.%s readback failed: %r" % (label, attr, exc))
    if not text:
        raise RuntimeError("%s.%s readback is empty" % (label, attr))
    return text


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
        for expr in ("VariableDefinitionType.Discrete",):
            try:
                variable.DefinitionType = eval(expr)
                break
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
        set_field_components(force, vector)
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


def object_type_name(obj):
    try:
        return to_text(obj.GetType().Name).strip()
    except Exception:
        return ""


def selection_ids(sel):
    try:
        return [int(x) for x in list(sel.Ids)]
    except Exception as exc:
        return "ERR " + repr(exc)[:120]


def body_display_name(body):
    try:
        return to_text(body.Name).strip()
    except Exception as exc:
        return ""


def import_bolt_materials(model):
    if not BOLT_MATERIALS_XML:
        return {"imported": False, "needed_materials": [], "materials_present": []}
    xml_path = os.path.join(RD, "bolt_materials.xml")
    write_text(xml_path, BOLT_MATERIALS_XML)
    import_return = model.Materials.Import(xml_path)
    try:
        model.Materials.RefreshMaterials()
    except Exception:
        pass
    present = [
        to_text(m.Name).strip()
        for m in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    ]
    needed = []
    for item in BOLTS:
        name = item.get("material")
        if name and name not in needed:
            needed.append(name)
    missing = [name for name in needed if name not in present]
    if missing:
        raise RuntimeError(
            "bolt material missing after import: %r (present=%r)" % (missing, present)
        )
    return {
        "imported": True,
        "import_return": to_text(import_return)[:300],
        "needed_materials": needed,
        "materials_present": present,
    }


def suppress_bolt_interface_contacts(model, bodies):
    """Suppress auto ContactRegion objects between each bolt's two parts.

    The simplified connection must transfer load only through the beam
    connectors, not through a bonded face contact between the cavity and cover.
    """
    pairs = []
    for item in BOLTS:
        ri = int(item["reference_body_index"])
        mi = int(item["mobile_body_index"])
        if ri < 0 or ri >= len(bodies) or mi < 0 or mi >= len(bodies):
            raise RuntimeError(
                "bolt body index out of range: reference=%d mobile=%d body_count=%d"
                % (ri, mi, len(bodies))
            )
        pair = sorted([body_display_name(bodies[ri]), body_display_name(bodies[mi])])
        if pair not in pairs:
            pairs.append(pair)

    contacts = []
    stack = list(model.Connections.Children)
    while stack:
        child = stack.pop(0)
        kind = object_type_name(child)
        if "Contact" in kind:
            contacts.append(child)
            continue
        try:
            stack.extend(list(child.Children))
        except Exception:
            pass

    records = []
    suppressed_count = 0
    matched_count = 0
    for contact in contacts:
        kind = object_type_name(contact)
        try:
            source_body = to_text(contact.ContactBodies).strip()
        except Exception:
            source_body = ""
        try:
            target_body = to_text(contact.TargetBodies).strip()
        except Exception:
            target_body = ""
        pair = sorted([source_body, target_body])
        row = {
            "name": to_text(getattr(contact, "Name", "")).strip(),
            "type": kind,
            "object_id": to_text(getattr(contact, "ObjectId", "")).strip(),
            "source_body": source_body,
            "target_body": target_body,
            "matched": pair in pairs,
        }
        try:
            row["contact_type"] = to_text(contact.ContactType).strip()
        except Exception:
            row["contact_type"] = ""
        if pair in pairs:
            matched_count += 1
            try:
                row["suppressed_before"] = to_text(contact.Suppressed).strip()
                contact.Suppressed = True
                row["suppressed_after"] = to_text(contact.Suppressed).strip()
                if row["suppressed_after"] != "True":
                    raise RuntimeError(
                        "Suppressed readback after assignment is %r"
                        % (row["suppressed_after"],)
                    )
                suppressed_count += 1
            except Exception as exc:
                raise RuntimeError(
                    "failed to suppress bolt interface contact %r: %r"
                    % (row.get("name"), exc)
                )
        records.append(row)
    return {
        "bolt_body_pairs": [list(pair) for pair in pairs],
        "matched_contact_count": matched_count,
        "suppressed_count": suppressed_count,
        "contacts": records,
    }


def beam_snapshot(beam, item, rp_ref, rp_mob):
    record = {
        "bolt_id": to_text(item["bolt_id"]),
        "reference_body_index": int(item["reference_body_index"]),
        "mobile_body_index": int(item["mobile_body_index"]),
        "scoping": to_text(item["scoping"]),
        "expected_material": to_text(item.get("material") or ""),
    }
    for attr in (
        "Name", "ObjectId", "Radius", "Material", "CrossSection",
        "ReferenceBehavior", "MobileBehavior", "ReferenceAppliedBy",
        "MobileAppliedBy", "ReferenceBody", "MobileBody", "Suppressed",
    ):
        try:
            record[attr] = to_text(getattr(beam, attr))
        except Exception as exc:
            record[attr] = "ERR " + repr(exc)[:120]
    for label, loc, rp in (
        ("reference", beam.ReferenceLocation, rp_ref),
        ("mobile", beam.MobileLocation, rp_mob),
    ):
        if rp is not None:
            record[label + "_remote_point"] = {
                "name": to_text(getattr(rp, "Name", "")),
                "behavior": to_text(getattr(rp, "Behavior", "")),
                "scoping_method": to_text(getattr(rp, "ScopingMethod", "")),
                "location_ids": selection_ids(rp.Location),
            }
        else:
            record[label + "_location_ids"] = selection_ids(loc)
    return record


def create_bolt_beams(model):
    selection_enum = SelectionTypeEnum.GeometryEntities
    conns = model.Connections
    records = []
    for item in BOLTS:
        bolt_id = to_text(item["bolt_id"])
        scoping = to_text(item["scoping"])
        ref_sel = make_selection(item["reference_face_ids"], selection_enum)
        mob_sel = make_selection(item["mobile_face_ids"], selection_enum)
        beam = conns.AddBeam()
        try:
            beam.Name = "Bolt_" + bolt_id
        except Exception:
            pass
        beam.Radius = Quantity(float(item["radius_mm"]), "mm")
        expected_material = item.get("material")
        if expected_material:
            beam.Material = unicode(expected_material)
        rp_ref = None
        rp_mob = None
        if scoping == "direct":
            beam.ReferenceLocation = ref_sel
            beam.MobileLocation = mob_sel
        else:
            behavior = LoadBehavior.Deformable
            rp_ref = model.RemotePoints.AddRemotePoint()
            rp_ref.Behavior = behavior
            rp_ref.Location = ref_sel
            rp_mob = model.RemotePoints.AddRemotePoint()
            rp_mob.Behavior = behavior
            rp_mob.Location = mob_sel
            beam.ReferenceLocation = rp_ref
            beam.MobileLocation = rp_mob
        record = beam_snapshot(beam, item, rp_ref, rp_mob)
        if expected_material and record.get("Material") != unicode(expected_material):
            raise RuntimeError(
                "beam %s material readback %r != expected %r"
                % (bolt_id, record.get("Material"), expected_material)
            )
        if record.get("Suppressed") != "False":
            raise RuntimeError(
                "beam %s Suppressed readback is %r, expected False"
                % (bolt_id, record.get("Suppressed"))
            )
        records.append(record)
    return records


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

    material_record = {"mode": "model_default_unmodified"}
    if MATERIAL_ENABLED:
        material_record = apply_material_override(model, bodies)

    bolt_material_record = {"imported": False, "needed_materials": [], "materials_present": []}
    bolt_records = []
    contact_suppression = {"suppressed_count": 0, "matched_contact_count": 0, "contacts": []}
    if BOLT_COUNT:
        bolt_material_record = import_bolt_materials(model)
        contact_suppression = suppress_bolt_interface_contacts(model, bodies)
        bolt_records = create_bolt_beams(model)
        if len(bolt_records) != int(BOLT_COUNT):
            raise RuntimeError(
                "bolt record count mismatch: %d vs expected %d"
                % (len(bolt_records), BOLT_COUNT)
            )

    active_masses = []
    for index in ACTIVE_BODY_INDICES:
        entry = {"body_index": index}
        try:
            entry["mass"] = to_text(bodies[index].Mass)
        except Exception as exc:
            entry["mass"] = "ERR " + repr(exc)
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

    model.Solve(True)
    require_solved(analysis, "Static analysis")
    require_solved(analysis.Solution, "Static Solution")
    require_solved(deformation, "TotalDeformation")
    require_solved(stress, "EquivalentStress")
    require_solved(reaction, "ForceReaction")
    max_deformation = require_metric(deformation, "Maximum", "TotalDeformation")
    max_stress = require_metric(stress, "Maximum", "EquivalentStress")
    reaction_total = require_metric(reaction, "Total", "ForceReaction")
    reaction_x = require_metric(reaction, "XAxis", "ForceReaction")
    reaction_y = require_metric(reaction, "YAxis", "ForceReaction")
    reaction_z = require_metric(reaction, "ZAxis", "ForceReaction")
    deformation_min = require_metric(deformation, "Minimum", "TotalDeformation")
    stress_min = require_metric(stress, "Minimum", "EquivalentStress")

    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "generator": "mechanical_static_loads",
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
        "bolt_count": len(bolt_records),
        "bolts": bolt_records,
        "bolt_materials_import": bolt_material_record,
        "contact_suppression": contact_suppression,
        "max_total_deformation": max_deformation,
        "max_equivalent_stress": max_stress,
        "reaction_total": reaction_total,
        "reaction_x": reaction_x,
        "reaction_y": reaction_y,
        "reaction_z": reaction_z,
        "deformation_min": deformation_min,
        "stress_min": stress_min,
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


def render_mechanical_static_loads_setup(
    config: MechanicalStaticLoadsSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render the IronPython 2.7 Mechanical setup script for ``config``."""
    config.validate()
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
    bolt_payload = [
        {
            **bolt.to_payload(),
            "reference_body_index": int(pair[0]),
            "mobile_body_index": int(pair[1]),
        }
        for bolt, pair in zip(config.bolts, config.bolt_body_pairs)
    ]
    bolt_materials_xml = (
        build_matml_library(list(config.bolt_materials)) if config.bolt_materials else ""
    )
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@SUPPRESS_INACTIVE@": "True" if config.suppress_inactive_bodies else "False",
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MATERIAL_ENABLED@": "True" if config.material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(config.material.label if config.material else ""),
        "@MATERIAL_E_PA@": repr(float(config.material.youngs_modulus_Pa) if config.material else 0.0),
        "@MATERIAL_NU@": repr(float(config.material.poisson_ratio) if config.material else 0.0),
        "@MATERIAL_DENSITY@": repr(float(config.material.density_kg_m3) if config.material else 0.0),
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(config.material)),
        "@GRAVITY_ENABLED@": "True" if gravity_enabled else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
        "@BOLT_COUNT@": str(len(bolt_payload)),
        # Double-encode so IronPython json.loads receives a JSON string
        # (null -> None etc.) rather than bare Python literals.
        "@BOLTS_JSON@": json.dumps(json.dumps(bolt_payload)),
        "@BOLT_MATERIALS_XML@": json.dumps(bolt_materials_xml),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    script = _TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    if not script.isascii():
        raise RuntimeError("generated Mechanical script is not ASCII")
    return script
