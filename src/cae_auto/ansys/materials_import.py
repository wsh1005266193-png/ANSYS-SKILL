"""Reliable multi-material import/assignment for Mechanical (IronPython 2.7).

Why this module exists
----------------------
In the third-party integrated ANSYS 2025 R2 (v252) build on this host,
``Material.Duplicate()`` returned a wrapper that aliased the existing
Engineering Data material: renaming or editing the duplicate also changed the
original ``Structural Steel``.  ``Model.Materials.Import(path)`` is the
documented Mechanical scripting entry point for MatML/Engineering Data XML and
creates genuinely independent materials.  This module builds that XML and
renders a Mechanical script that imports the library, assigns materials per
body, verifies names and property dictionaries do not cross-contaminate, and
runs the same linear static setup as ``mechanical_static``.

Only linear elastic isotropic materials (constant E, nu, rho) are represented;
no temperature-dependent, plastic, or thermal property data is invented.
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape

from .mechanical_bolts import BeamBoltEquivalent
from .mesh_script import MeshOptions, render_mesh_block

_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,63}$")
_RESERVED_NAMES = {"structural steel"}


@dataclass(frozen=True)
class LinearElasticMaterial:
    """One constant-property isotropic linear elastic material in SI units."""

    name: str
    youngs_modulus_Pa: float
    poisson_ratio: float
    density_kg_m3: float

    def validate(self) -> None:
        if not isinstance(self.name, str) or not self.name or not self.name.isascii():
            raise ValueError("material.name 必须是 1-64 字符 ASCII 名称")
        if self.name != self.name.strip() or not _NAME_PATTERN.match(self.name):
            raise ValueError(
                f"material.name 只允许字母数字开头，后续字母数字/下划线/点/空格/连字符: {self.name!r}"
            )
        if self.name.casefold() in _RESERVED_NAMES:
            raise ValueError(
                f"material.name 不能使用模板自带的保留名称（避免与模型默认材料冲突）: {self.name!r}"
            )
        for label, value in (
            ("youngs_modulus_Pa", self.youngs_modulus_Pa),
            ("poisson_ratio", self.poisson_ratio),
            ("density_kg_m3", self.density_kg_m3),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"material.{label} 必须是数值，实际 {type(value).__name__}")
            if not math.isfinite(value):
                raise ValueError(f"material.{label} 必须是有限数")
        if self.youngs_modulus_Pa <= 0:
            raise ValueError("material.youngs_modulus_Pa 必须大于 0")
        if not (-1 < self.poisson_ratio < 0.5):
            raise ValueError("material.poisson_ratio 必须在 (-1, 0.5)")
        if self.density_kg_m3 <= 0:
            raise ValueError("material.density_kg_m3 必须大于 0")


def _num(value: float) -> str:
    """Round-trippable ASCII float text for XML <Data> elements."""
    if not math.isfinite(value):
        raise ValueError(f"非有限数值不能写入 MatML: {value!r}")
    return format(float(value), ".17g")


def linear_elastic_constants(material: LinearElasticMaterial) -> dict[str, float]:
    """Return isotropic engineering constants derived from (E, nu).

    Bulk modulus K = E / (3 (1 - 2 nu)); shear modulus G = E / (2 (1 + nu)).
    ANSYS stores K and G alongside E and nu in the MatML Elasticity block; they
    are derived from the user-supplied E and nu, not independent data.
    """
    material.validate()
    e = float(material.youngs_modulus_Pa)
    nu = float(material.poisson_ratio)
    bulk = e / (3.0 * (1.0 - 2.0 * nu))
    shear = e / (2.0 * (1.0 + nu))
    if not (math.isfinite(bulk) and math.isfinite(shear) and bulk > 0 and shear > 0):
        raise ValueError(f"material {material.name!r} 推导的 K/G 非物理: K={bulk!r} G={shear!r}")
    return {"youngs_modulus_Pa": e, "poisson_ratio": nu, "bulk_modulus_Pa": bulk, "shear_modulus_Pa": shear}


_MATML_METADATA = """      <Metadata>
        <ParameterDetails id="pa0">
          <Name>Options Variable</Name>
          <Unitless />
        </ParameterDetails>
        <ParameterDetails id="pa1">
          <Name>Density</Name>
          <Units name="Density">
            <Unit>
              <Name>kg</Name>
            </Unit>
            <Unit power="-3">
              <Name>m</Name>
            </Unit>
          </Units>
        </ParameterDetails>
        <ParameterDetails id="pa2">
          <Name>Temperature</Name>
          <Units name="Temperature">
            <Unit>
              <Name>C</Name>
            </Unit>
          </Units>
        </ParameterDetails>
        <ParameterDetails id="pa3">
          <Name>Young's Modulus</Name>
          <Units name="Stress">
            <Unit>
              <Name>Pa</Name>
            </Unit>
          </Units>
        </ParameterDetails>
        <ParameterDetails id="pa4">
          <Name>Poisson's Ratio</Name>
          <Unitless />
        </ParameterDetails>
        <ParameterDetails id="pa5">
          <Name>Bulk Modulus</Name>
          <Units name="Stress">
            <Unit>
              <Name>Pa</Name>
            </Unit>
          </Units>
        </ParameterDetails>
        <ParameterDetails id="pa6">
          <Name>Shear Modulus</Name>
          <Units name="Stress">
            <Unit>
              <Name>Pa</Name>
            </Unit>
          </Units>
        </ParameterDetails>
        <PropertyDetails id="pr0">
          <Unitless />
          <Name>Density</Name>
        </PropertyDetails>
        <PropertyDetails id="pr1">
          <Unitless />
          <Name>Elasticity</Name>
        </PropertyDetails>
        <PropertyDetails id="pr2">
          <Unitless />
          <Name>Material Unique Id</Name>
        </PropertyDetails>
      </Metadata>"""

_TEMPERATURE_PARAMETER = """            <ParameterValue parameter="pa2" format="float">
              <Data>7.88860905221012e-31</Data>
              <Qualifier name="Variable Type">Independent</Qualifier>
              <Qualifier name="Field Variable">Temperature</Qualifier>
              <Qualifier name="Default Data">22</Qualifier>
              <Qualifier name="Field Units">C</Qualifier>
              <Qualifier name="Upper Limit">Program Controlled</Qualifier>
              <Qualifier name="Lower Limit">Program Controlled</Qualifier>
            </ParameterValue>"""

_INTERPOLATION_PARAMETER = """            <ParameterValue parameter="pa0" format="string">
              <Data>Interpolation Options</Data>
              <Qualifier name="AlgorithmType">Linear Multivariate</Qualifier>
              <Qualifier name="Normalized">True</Qualifier>
              <Qualifier name="Cached">True</Qualifier>
            </ParameterValue>"""


def _render_material_block(material: LinearElasticMaterial) -> str:
    c = linear_elastic_constants(material)
    name = escape(material.name)
    guid = str(uuid.uuid5(uuid.NAMESPACE_URL, "cae-auto-material/" + material.name))
    return f"""      <Material>
        <BulkDetails>
          <Name>{name}</Name>
          <Description>CAE-AUTO linear elastic isotropic material (constant properties, SI input)</Description>
          <Class>
            <Name>Alloy</Name>
          </Class>
          <PropertyData property="pr0">
            <Data format="string">-</Data>
            <Qualifier name="Field Variable Compatible">Temperature</Qualifier>
{_INTERPOLATION_PARAMETER}
            <ParameterValue parameter="pa1" format="float">
              <Data>{_num(material.density_kg_m3)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
{_TEMPERATURE_PARAMETER}
          </PropertyData>
          <PropertyData property="pr1">
            <Data format="string">-</Data>
            <Qualifier name="Behavior">Isotropic</Qualifier>
            <Qualifier name="Derive from">Young's Modulus and Poisson's Ratio</Qualifier>
            <Qualifier name="Field Variable Compatible">Temperature</Qualifier>
{_INTERPOLATION_PARAMETER}
            <ParameterValue parameter="pa3" format="float">
              <Data>{_num(c["youngs_modulus_Pa"])}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
            <ParameterValue parameter="pa4" format="float">
              <Data>{_num(c["poisson_ratio"])}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
            <ParameterValue parameter="pa5" format="float">
              <Data>{_num(c["bulk_modulus_Pa"])}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
            <ParameterValue parameter="pa6" format="float">
              <Data>{_num(c["shear_modulus_Pa"])}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
{_TEMPERATURE_PARAMETER}
          </PropertyData>
          <PropertyData property="pr2">
            <Data format="string">-</Data>
            <Qualifier name="guid">{guid}</Qualifier>
            <Qualifier name="Display">False</Qualifier>
          </PropertyData>
        </BulkDetails>
      </Material>"""


def build_matml_library(materials: Sequence[LinearElasticMaterial]) -> str:
    """Build an Engineering Data MatML XML document with one or more materials.

    The document mirrors the structure written by ANSYS 2025 R2 for its own
    project MatML (shared Metadata; one Material block per material).  Material
    names must be unique (case-insensitive) and must not be ``Structural Steel``.
    """
    if not materials:
        raise ValueError("materials 不能为空")
    seen: set[str] = set()
    for material in materials:
        material.validate()
        key = material.name.casefold()
        if key in seen:
            raise ValueError(f"material.name 重复（不区分大小写）: {material.name!r}")
        seen.add(key)

    blocks = "\n".join(_render_material_block(m) for m in materials)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<EngineeringData version="25.2.0.233" versiondate="2025/6/12 11:41:00">
  <Notes>
  </Notes>
  <Materials>
    <MatML_Doc>
{blocks}
{_MATML_METADATA}
    </MatML_Doc>
  </Materials>
</EngineeringData>
"""
    if not xml.isascii():
        raise ValueError("生成的 MatML 不是纯 ASCII")
    return xml


@dataclass(frozen=True)
class MultiMaterialStaticSetup:
    """Linear static setup with independent per-body linear elastic materials.

    ``materials`` is the imported material library.  ``body_materials`` maps
    body indices (in ``Model.Geometry.GetChildren(Body, True)`` order) to
    material names from that library.  Every active body must be assigned a
    material; suppressed bodies may also be assigned (and are verified too).
    """

    materials: tuple[LinearElasticMaterial, ...]
    body_materials: tuple[tuple[int, str], ...]
    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    element_size_mm: float
    # Legacy single-force convenience fields (kept for v0.9.x callers/tests);
    # the generalized load model uses gravity / forces / pressures below.
    force_face_ids: tuple[int, ...] = ()
    force_vector_N: tuple[float, float, float] = (0.0, 0.0, 0.0)
    gravity: Any = None
    forces: tuple[Any, ...] = ()
    pressures: tuple[Any, ...] = ()
    bolts: tuple[BeamBoltEquivalent, ...] = ()
    bolt_materials: tuple[LinearElasticMaterial, ...] = ()
    bolt_body_pairs: tuple[tuple[int, int], ...] = ()
    result_prefix: str = "multi_material_static"

    def validate(self) -> None:
        if not self.materials:
            raise ValueError("materials 不能为空")
        names: list[str] = []
        for material in self.materials:
            material.validate()
            names.append(material.name.casefold())
        if len(set(names)) != len(names):
            raise ValueError("materials 中材料名称重复")
        if not self.body_materials:
            raise ValueError("body_materials 不能为空")
        assigned_indices: list[int] = []
        for pair in self.body_materials:
            if not isinstance(pair, tuple) or len(pair) != 2:
                raise ValueError(f"body_materials 每项必须是 (body_index, material_name): {pair!r}")
            index, material_name = pair
            if isinstance(index, bool) or not isinstance(index, int) or index < 0:
                raise ValueError(f"body_materials 索引必须是非负整数: {pair!r}")
            if material_name.casefold() not in names:
                raise ValueError(f"body {index} 指定的材料 {material_name!r} 不在导入库中")
            assigned_indices.append(index)
        if len(set(assigned_indices)) != len(assigned_indices):
            raise ValueError("body_materials 中 body 索引不能重复")
        if not self.active_body_indices or any(
            isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in self.active_body_indices
        ):
            raise ValueError("active_body_indices 必须是非空非负整数")
        if len(set(self.active_body_indices)) != len(self.active_body_indices):
            raise ValueError("active_body_indices 不能重复")
        missing = [i for i in self.active_body_indices if i not in assigned_indices]
        if missing:
            raise ValueError(f"active bodies 未指定材料: {missing}")
        if not self.fixed_face_ids or any(
            isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in self.fixed_face_ids
        ):
            raise ValueError("fixed_face_ids 必须非空且为非负整数")
        if len(set(self.fixed_face_ids)) != len(self.fixed_face_ids):
            raise ValueError("fixed_face_ids 不能重复")
        if self.force_face_ids:
            if any(
                isinstance(i, bool) or not isinstance(i, int) or i < 0
                for i in self.force_face_ids
            ):
                raise ValueError("force_face_ids 必须为非负整数")
            if len(set(self.force_face_ids)) != len(self.force_face_ids):
                raise ValueError("force_face_ids 不能重复")
            if len(self.force_vector_N) != 3 or not all(
                isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
                for v in self.force_vector_N
            ):
                raise ValueError("force_vector_N 必须是 3 个有限数")
            if all(v == 0 for v in self.force_vector_N):
                raise ValueError("force_vector_N 不能是零向量")
        if not self.force_face_ids and self.gravity is None and not self.forces and not self.pressures:
            raise ValueError("至少需要 gravity / forces / pressures 或 legacy force 之一")
        if (
            isinstance(self.element_size_mm, bool)
            or not isinstance(self.element_size_mm, (int, float))
            or not math.isfinite(self.element_size_mm)
            or self.element_size_mm <= 0
        ):
            raise ValueError("element_size_mm 必须是有限正数")
        if not self.result_prefix.replace("_", "").isalnum():
            raise ValueError("result_prefix 只能含字母数字下划线")
        # Local import avoids a module-level cycle (mechanical_static_loads
        # imports this module for LinearElasticMaterial/build_matml_library).
        from .mechanical_static_loads import ForceLoad, GravityLoad, PressureLoad

        if self.gravity is not None:
            if not isinstance(self.gravity, GravityLoad):
                raise ValueError("gravity 必须是 GravityLoad")
            self.gravity.validate()
        if not isinstance(self.forces, tuple):
            raise ValueError("forces 必须是 ForceLoad 元组")
        for force in self.forces:
            if not isinstance(force, ForceLoad):
                raise ValueError("forces 元素必须是 ForceLoad")
            force.validate()
        if not isinstance(self.pressures, tuple):
            raise ValueError("pressures 必须是 PressureLoad 元组")
        for pressure in self.pressures:
            if not isinstance(pressure, PressureLoad):
                raise ValueError("pressures 元素必须是 PressureLoad")
            pressure.validate()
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
        bolt_material_names: list[str] = []
        for bolt_material in self.bolt_materials:
            if not isinstance(bolt_material, LinearElasticMaterial):
                raise ValueError("bolt_materials 元素必须是 LinearElasticMaterial")
            bolt_material.validate()
            bolt_material_names.append(bolt_material.name)
        if len(set(bolt_material_names)) != len(bolt_material_names):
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


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated multi-material static setup (IronPython 2.7)."""
import json
import math
import os
import re
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
MATERIALS_XML = @MATERIALS_XML@
EXPECTED_MATERIALS = @EXPECTED_MATERIALS@
BODY_MATERIALS = @BODY_MATERIALS@
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
FORCE_FACE_IDS = @FORCE_FACE_IDS@
FORCE_VECTOR_N = @FORCE_VECTOR_N@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
RESULT_PREFIX = @RESULT_PREFIX@
GRAVITY_ENABLED = @GRAVITY_ENABLED@
GRAVITY_ACCEL_VECTOR_M_S2 = @GRAVITY_ACCEL_VECTOR_M_S2@
FORCE_LOADS = @FORCE_LOADS@
PRESSURE_LOADS = @PRESSURE_LOADS@
BOLT_COUNT = @BOLT_COUNT@
BOLTS_JSON = @BOLTS_JSON@
BOLTS = json.loads(BOLTS_JSON)
BOLT_MATERIALS_XML = @BOLT_MATERIALS_XML@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
STATE_PATH = os.path.join(RD, "materials_state.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
XML_PATH = os.path.join(RD, "materials_library.xml")


def clean(text):
    try:
        return unicode(text).replace(u"\x00", u"").strip()
    except Exception:
        return str(text)


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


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


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=True, sort_keys=True, indent=1))


def close(actual, expected, rel=1e-9, abs_tol=1e-12):
    return abs(actual - expected) <= max(abs_tol, rel * max(abs(actual), abs(expected)))


def key_state(mat):
    d = mat.GetAsDictionary()
    state = {"name": clean(mat.Name)}
    try:
        state["assigned_bodies"] = str(mat.AssignedBodies)
    except Exception as exc:
        state["assigned_bodies_error"] = repr(exc)
    try:
        state["density_kg_m3"] = float(d["Density"]["Density"][1][0])
    except Exception as exc:
        state["density_error"] = repr(exc)
    try:
        iso = d["Isotropic Elasticity"]
        state["youngs_modulus_Pa"] = float(iso["Young's Modulus"][1][0])
        state["poisson_ratio"] = float(iso["Poisson's Ratio"][1][0])
        state["bulk_modulus_Pa"] = float(iso["Bulk Modulus"][1][0])
        state["shear_modulus_Pa"] = float(iso["Shear Modulus"][1][0])
    except Exception as exc:
        state["elasticity_error"] = repr(exc)
    return state


def material_children(model):
    return list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))


def snapshot_materials(model, include_full=False):
    rows = []
    for mat in material_children(model):
        row = key_state(mat)
        try:
            row["type"] = str(mat.GetType().FullName)
        except Exception:
            pass
        if include_full and row["name"] in [e["name"] for e in EXPECTED_MATERIALS]:
            try:
                row["as_dictionary"] = mat.GetAsDictionary()
            except Exception as exc:
                row["as_dictionary_error"] = repr(exc)
        rows.append(row)
    return rows


def find_unique(rows, name):
    hits = [r for r in rows if r["name"] == name]
    if len(hits) != 1:
        raise RuntimeError("material %r must resolve uniquely, matches=%d, names=%r" % (
            name, len(hits), [r["name"] for r in rows]))
    return hits[0]


def body_rows(model):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    rows = []
    for index in range(len(bodies)):
        b = bodies[index]
        rows.append({
            "index": index,
            "name": clean(b.Name),
            "material": clean(b.Material),
            "suppressed": bool(b.Suppressed),
        })
    return rows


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
        "mesh_element_size_readback": clean(raw),
        "mesh_use_adaptive_sizing_readback": clean(adaptive),
    }


def to_text(value):
    try:
        return unicode(value)
    except Exception:
        try:
            return str(value)
        except Exception:
            return "<unprintable>"


def read_load_components(obj, names):
    out = {}
    for name in names:
        try:
            variable = getattr(obj, name).Output
            out[name] = [to_text(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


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
    """Suppress auto ContactRegion objects between each bolt's two parts."""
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


def stage_materials(model):
    """Import the MatML library, assign per-body materials, verify isolation."""
    state = {"schema_version": "1.0"}
    state["materials_api_type"] = str(model.Materials.GetType().FullName)
    try:
        state["materials_api_members"] = sorted(
            [str(n) for n in dir(model.Materials) if not str(n).startswith("_")])
    except Exception as exc:
        state["materials_api_members_error"] = repr(exc)

    write_text(XML_PATH, MATERIALS_XML)
    state["xml_path"] = XML_PATH
    state["xml_sha_note"] = "materials_library.xml is kept next to this state file"
    state["materials_before"] = snapshot_materials(model, include_full=True)
    state["bodies_before"] = body_rows(model)

    import_return = model.Materials.Import(XML_PATH)
    state["import_return"] = clean(import_return)
    refresh_after_import = None
    try:
        model.Materials.RefreshMaterials()
        refresh_after_import = "OK"
    except Exception as exc:
        refresh_after_import = "ERR " + repr(exc)
    state["refresh_after_import"] = refresh_after_import
    state["materials_after_import"] = snapshot_materials(model, include_full=True)

    checks = {}
    for exp in EXPECTED_MATERIALS:
        row = find_unique(state["materials_after_import"], exp["name"])
        checks["imported_%s_present_once" % exp["name"]] = True
        checks["imported_%s_E" % exp["name"]] = close(
            row.get("youngs_modulus_Pa", float("nan")), exp["youngs_modulus_Pa"], rel=1e-9)
        checks["imported_%s_nu" % exp["name"]] = close(
            row.get("poisson_ratio", float("nan")), exp["poisson_ratio"], rel=1e-9, abs_tol=1e-12)
        checks["imported_%s_density" % exp["name"]] = close(
            row.get("density_kg_m3", float("nan")), exp["density_kg_m3"], rel=1e-9)

    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    for pair in BODY_MATERIALS:
        index = int(pair[0])
        name = str(pair[1])
        if index < 0 or index >= len(bodies):
            raise RuntimeError("material body index out of range: %d (body_count=%d)" % (index, len(bodies)))
        bodies[index].Material = name
    refresh_after_assign = None
    try:
        model.Materials.RefreshMaterials()
        refresh_after_assign = "OK"
    except Exception as exc:
        refresh_after_assign = "ERR " + repr(exc)
    state["refresh_after_assign"] = refresh_after_assign
    state["materials_after_assign"] = snapshot_materials(model, include_full=True)
    state["bodies_after_assign"] = body_rows(model)

    for pair in BODY_MATERIALS:
        index = int(pair[0])
        name = str(pair[1])
        checks["body_%d_material_%s" % (index, name)] = (
            state["bodies_after_assign"][index]["material"] == name)
    for exp in EXPECTED_MATERIALS:
        row = find_unique(state["materials_after_assign"], exp["name"])
        checks["assigned_%s_E_still_stable" % exp["name"]] = close(
            row.get("youngs_modulus_Pa", float("nan")), exp["youngs_modulus_Pa"], rel=1e-9)
        checks["assigned_%s_nu_still_stable" % exp["name"]] = close(
            row.get("poisson_ratio", float("nan")), exp["poisson_ratio"], rel=1e-9, abs_tol=1e-12)
        checks["assigned_%s_density_still_stable" % exp["name"]] = close(
            row.get("density_kg_m3", float("nan")), exp["density_kg_m3"], rel=1e-9)
    for exp in EXPECTED_MATERIALS:
        row = find_unique(state["materials_after_assign"], exp["name"])
        checks["assigned_%s_has_bodies" % exp["name"]] = int(row.get("assigned_bodies", "0")) >= 1

    # Every pre-existing material (not created by this script) must be unchanged.
    expected_names = [e["name"] for e in EXPECTED_MATERIALS]
    for before_row in state["materials_before"]:
        if before_row["name"] in expected_names:
            raise RuntimeError("pre-existing material collides with imported name: %s" % before_row["name"])
        after_row = find_unique(state["materials_after_assign"], before_row["name"])
        checks["preexisting_%s_E_unchanged" % before_row["name"]] = close(
            after_row.get("youngs_modulus_Pa", float("nan")), before_row["youngs_modulus_Pa"], rel=1e-12)
        checks["preexisting_%s_nu_unchanged" % before_row["name"]] = close(
            after_row.get("poisson_ratio", float("nan")), before_row["poisson_ratio"], rel=1e-12, abs_tol=1e-12)
        checks["preexisting_%s_density_unchanged" % before_row["name"]] = close(
            after_row.get("density_kg_m3", float("nan")), before_row["density_kg_m3"], rel=1e-12)

    # Imported materials must differ from each other where the library differs.
    for i in range(len(EXPECTED_MATERIALS)):
        for j in range(i + 1, len(EXPECTED_MATERIALS)):
            a = EXPECTED_MATERIALS[i]
            b = EXPECTED_MATERIALS[j]
            if a["youngs_modulus_Pa"] != b["youngs_modulus_Pa"]:
                ra = find_unique(state["materials_after_assign"], a["name"])
                rb = find_unique(state["materials_after_assign"], b["name"])
                checks["imported_%s_vs_%s_E_distinct" % (a["name"], b["name"])] = (
                    not close(ra["youngs_modulus_Pa"], rb["youngs_modulus_Pa"], rel=1e-12, abs_tol=0.0))

    state["checks"] = checks
    failed = sorted([k for k in checks.keys() if not checks[k]])
    state["failed_checks"] = failed
    write_json(STATE_PATH, state)
    if failed:
        raise RuntimeError("material import/assignment verification failed: %r" % (failed,))
    return state


def main():
    t0 = time.time()
    model = ExtAPI.DataModel.Project.Model
    state = stage_materials(model)
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported model")
    for index in ACTIVE_BODY_INDICES:
        if index >= len(bodies):
            raise RuntimeError("active body index out of range: %d" % index)

    suppressed = []
    for index in range(len(bodies)):
        if index not in ACTIVE_BODY_INDICES:
            bodies[index].Suppressed = True
            suppressed.append(index)
    state["suppressed_body_indices"] = suppressed
    state["active_body_indices"] = list(ACTIVE_BODY_INDICES)
    write_json(STATE_PATH, state)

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

    analysis = select_analysis(model)
    selection_enum = SelectionTypeEnum.GeometryEntities

    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)

    gravity_record = None
    if GRAVITY_ENABLED:
        gravity_record = apply_gravity_load(analysis)
    if FORCE_FACE_IDS and not FORCE_LOADS:
        force = analysis.AddForce()
        force.Location = make_selection(FORCE_FACE_IDS, selection_enum)
        set_field_components(force, FORCE_VECTOR_N)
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

    imported_records = []
    for exp in EXPECTED_MATERIALS:
        row = find_unique(state["materials_after_assign"], exp["name"])
        imported_records.append({
            "name": exp["name"],
            "expected": {
                "youngs_modulus_Pa": exp["youngs_modulus_Pa"],
                "poisson_ratio": exp["poisson_ratio"],
                "density_kg_m3": exp["density_kg_m3"],
            },
            "verified": {
                "youngs_modulus_Pa": row["youngs_modulus_Pa"],
                "poisson_ratio": row["poisson_ratio"],
                "density_kg_m3": row["density_kg_m3"],
                "bulk_modulus_Pa": row.get("bulk_modulus_Pa"),
                "shear_modulus_Pa": row.get("shear_modulus_Pa"),
                "assigned_bodies": row.get("assigned_bodies"),
            },
        })
    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "result_prefix": RESULT_PREFIX,
        "material_mode": "imported_engineering_data_matml_per_body",
        "imported_materials": imported_records,
        "preexisting_materials_before": state["materials_before"],
        "body_materials_after_assign": state["bodies_after_assign"],
        "all_material_checks_passed": len(state["failed_checks"]) == 0,
        "material_checks": state["checks"],
        "active_body_indices": list(ACTIVE_BODY_INDICES),
        "suppressed_body_indices": suppressed,
        "fixed_face_ids": list(FIXED_FACE_IDS),
        "force_face_ids": list(FORCE_FACE_IDS),
        "force_vector_N": list(FORCE_VECTOR_N),
        "gravity": gravity_record,
        "force_loads": force_records,
        "pressure_loads": pressure_records,
        "bolts": bolt_records,
        "bolt_count": len(bolt_records),
        "bolt_material_import": bolt_material_record,
        "bolt_contact_suppression": contact_suppression,
        "element_size_mm": ELEMENT_SIZE_MM,
        "mesh_element_size_mm": mesh_info["mesh_element_size_mm"],
        "mesh_element_size_requested_mm": mesh_info["mesh_element_size_requested_mm"],
        "mesh_element_size_readback": mesh_info["mesh_element_size_readback"],
        "mesh_use_adaptive_sizing_readback": mesh_info["mesh_use_adaptive_sizing_readback"],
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
        "setup_seconds": time.time() - t0,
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


def render_multi_material_static_setup(
    config: MultiMaterialStaticSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Return an ASCII IronPython 2.7 Mechanical script for the setup."""
    config.validate()
    expected = [
        {
            "name": m.name,
            "youngs_modulus_Pa": float(m.youngs_modulus_Pa),
            "poisson_ratio": float(m.poisson_ratio),
            "density_kg_m3": float(m.density_kg_m3),
        }
        for m in config.materials
    ]
    xml = build_matml_library(config.materials)
    canonical_names = {m.name.casefold(): m.name for m in config.materials}
    body_materials = [
        [int(index), canonical_names[str(name).casefold()]] for index, name in config.body_materials
    ]
    gravity_enabled = config.gravity is not None
    gravity_vector = (
        list(config.gravity.acceleration_vector_m_s2()) if gravity_enabled else []
    )
    force_payload = [
        {
            "face_ids": [int(i) for i in force.face_ids],
            "vector_N": [float(v) for v in force.vector_N],
        }
        for force in config.forces
    ]
    pressure_payload = [
        {
            "face_ids": [int(i) for i in pressure.face_ids],
            "magnitude_Pa": float(pressure.magnitude_Pa),
        }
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
        build_matml_library(list(config.bolt_materials))
        if config.bolt_materials
        else ""
    )
    replacements = {
        "@MATERIALS_XML@": json.dumps(xml),
        "@EXPECTED_MATERIALS@": json.dumps(expected),
        "@BODY_MATERIALS@": json.dumps(body_materials),
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@FORCE_FACE_IDS@": json.dumps(list(config.force_face_ids)),
        "@FORCE_VECTOR_N@": json.dumps(list(config.force_vector_N)),
        "@GRAVITY_ENABLED@": "True" if gravity_enabled else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
        "@BOLT_COUNT@": str(len(bolt_payload)),
        "@BOLTS_JSON@": json.dumps(json.dumps(bolt_payload)),
        "@BOLT_MATERIALS_XML@": json.dumps(bolt_materials_xml),
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    script = _SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    if not script.isascii():
        raise RuntimeError("generated multi-material Mechanical script is not ASCII")
    return script


_READBACK_TEMPLATE = r'''"""CAE-AUTO multi-material readback after Workbench save/reopen (IronPython 2.7)."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT = {}


def clean(text):
    try:
        return unicode(text).replace(u"\x00", u"").strip()
    except Exception:
        return str(text)


def key_state(mat):
    d = mat.GetAsDictionary()
    state = {"name": clean(mat.Name)}
    try:
        state["assigned_bodies"] = str(mat.AssignedBodies)
    except Exception as exc:
        state["assigned_bodies_error"] = repr(exc)
    try:
        state["density_kg_m3"] = float(d["Density"]["Density"][1][0])
    except Exception as exc:
        state["density_error"] = repr(exc)
    try:
        iso = d["Isotropic Elasticity"]
        state["youngs_modulus_Pa"] = float(iso["Young's Modulus"][1][0])
        state["poisson_ratio"] = float(iso["Poisson's Ratio"][1][0])
    except Exception as exc:
        state["elasticity_error"] = repr(exc)
    return state


try:
    model = ExtAPI.DataModel.Project.Model
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["bodies"] = []
    for index in range(len(bodies)):
        b = bodies[index]
        OUT["bodies"].append({
            "index": index,
            "name": clean(b.Name),
            "material": clean(b.Material),
            "suppressed": bool(b.Suppressed),
        })
    OUT["materials"] = []
    for mat in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True)):
        OUT["materials"].append(key_state(mat))
    anas = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = len(anas)
    if not anas:
        raise RuntimeError("no analysis found after update")
    an = anas[0]
    OUT["analysis_state"] = clean(getattr(an, "ObjectState", "Unknown"))
    OUT["solution_state"] = clean(getattr(an.Solution, "ObjectState", "Unknown"))
    OUT["solution_status"] = clean(getattr(an.Solution, "Status", "Unknown"))
    OUT["solution_results"] = []
    for ch in an.Solution.Children:
        try:
            kind = ch.GetType().Name
        except Exception:
            kind = "Object"
        rec = {"kind": clean(kind), "name": clean(ch.Name),
               "state": clean(getattr(ch, "ObjectState", "Unknown"))}
        try:
            rec["maximum"] = clean(ch.Maximum)
            rec["minimum"] = clean(ch.Minimum)
        except Exception:
            rec["maximum"] = None
            rec["minimum"] = None
        if kind == "ForceReaction":
            try:
                rec["x_axis"] = clean(ch.XAxis)
                rec["y_axis"] = clean(ch.YAxis)
                rec["z_axis"] = clean(ch.ZAxis)
            except Exception as exc:
                rec["reaction_error"] = repr(exc)
        OUT["solution_results"].append(rec)
    if OUT["analysis_state"] != "Solved":
        raise RuntimeError("analysis ObjectState after update is %r, expected Solved" % (OUT["analysis_state"],))
    if OUT["solution_state"] != "Solved":
        raise RuntimeError("solution ObjectState after update is %r, expected Solved" % (OUT["solution_state"],))
    if not OUT["solution_results"]:
        raise RuntimeError("no solution result objects after update")
    by_kind = {}
    for rec in OUT["solution_results"]:
        if rec["state"] != "Solved":
            raise RuntimeError("result %s state after update is %r, expected Solved" % (rec["name"], rec["state"]))
        by_kind.setdefault(rec["kind"], rec)
    for required_kind in ("TotalDeformation", "EquivalentStress"):
        if required_kind not in by_kind:
            raise RuntimeError("required result %s missing after update" % (required_kind,))
        if not clean(by_kind[required_kind].get("maximum", "")):
            raise RuntimeError("required result %s maximum is empty after update" % (required_kind,))
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)
    OUT["traceback"] = traceback.format_exc()
else:
    if OUT.get("error") or OUT.get("analysis_error"):
        OUT["readback_status"] = "FAIL"
    else:
        OUT["readback_status"] = "OK"

fh = open(os.path.join(RD, "results_after_update.json"), "wb")
try:
    fh.write(json.dumps(OUT, ensure_ascii=True, sort_keys=True, indent=1).encode("utf-8"))
finally:
    fh.close()
'''


def render_multi_material_readback() -> str:
    """Return the Mechanical readback script; runner substitutes @ROUND_DIR@."""
    return _READBACK_TEMPLATE
