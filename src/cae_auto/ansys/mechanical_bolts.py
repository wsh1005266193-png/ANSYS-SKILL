"""Bolt/screw connection equivalents for Mechanical static models (isolated prototype).

Scope of this module (verified live on ANSYS 2025 R2 v252, unit system m-N-Pa-kg):

* ``BeamBoltEquivalent`` describes one bolt as a circular-cross-section ``Beam``
  connection between two sets of faces (reference/bar A side and mobile/bar B
  side).  Two scoping modes are exposed:
    - ``"direct"``: ``beam.ReferenceLocation`` / ``MobileLocation`` receive
      geometry selections of the facing faces directly (Mechanical default
      ``Rigid`` beam attachment; live probe 02 evidence).
    - ``"remote_deformable"`` / ``"remote_rigid"``: one ``RemotePoint`` is
      attached to each face set and passed to the beam; the RemotePoint
      ``Behavior`` controls whether the attachment is deformable or rigid.
* ``MechanicalBoltStaticSetup`` bundles bolts, active bodies, fixed/load faces,
  force vector, mesh size and result prefix into one declarative setup.
* ``render_mechanical_bolts_static_setup`` emits an IronPython 2.7 script for
  ``Model.SendCommand``; ``render_mechanical_bolts_readback`` emits the
  post-update readback script used by ``run_workbench_mechanical_batch``.

Live verification summary (2026-12-17, two-bar-gap tension fixture, 1000 N
through a 3 mm radius Structural Steel beam, 20 mm gap, 10x10x40 mm bars):

* ``direct`` gave max total deformation 7.491407e-6 m vs series analytic
  7.536777e-6 m (ratio 0.99398), reaction X -999.99999983 N.
* ``remote_deformable`` gave 7.523987e-6 m (ratio 0.99830), reaction X
  -1000.00000428 N.
* Both persisted after Workbench Update and read back with solution status
  ``Done``.

This is a linear-equivalent connection prototype, NOT a threaded-contact or
nonlinear preload model.  Native ``Analysis.AddBoltPretension()`` with
``InternalObject.GeometryDefineBy = 19`` and
``InternalObject.BeamConnectionSelection = beam.ObjectId``, DefineBy=Load,
Preload=1000 N was verified separately live in probe 04 (fixed-fixed two-bar
fixture: reactions -1000.000003 N and +1000.000000 N, persisted after Update),
but pretension is not rendered by this module.  Bolt positions -> face-ID
resolution (CAD hole detection) is also left to a later production layer;
this module starts from explicit face IDs.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass

from .mesh_script import MeshOptions, render_mesh_block

ALLOWED_SCOPING = ("direct", "remote_deformable", "remote_rigid")
_IDENT_RE = re.compile(r"[A-Za-z0-9_]+")
_PREFIX_RE = re.compile(r"[A-Za-z0-9_]+")


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _validate_face_ids(face_ids: tuple[int, ...], label: str) -> None:
    if not isinstance(face_ids, tuple) or not face_ids:
        raise ValueError(f"{label} 必须是非空整数元组")
    if any(isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in face_ids):
        raise ValueError(f"{label} 必须非空且为非负整数")
    if len(set(face_ids)) != len(face_ids):
        raise ValueError(f"{label} 不能重复")


def _validate_material_name(material: str | None, label: str = "material") -> None:
    if material is None:
        return
    if not isinstance(material, str) or not material.strip():
        raise ValueError(f"{label} 必须是非空字符串或 None")
    if not material.isascii() or any(ord(ch) < 32 for ch in material):
        raise ValueError(f"{label} 必须是可打印 ASCII 文本")


@dataclass(frozen=True)
class BeamBoltEquivalent:
    """One bolt equivalent: a circular beam between two face groups.

    ``reference_face_ids`` and ``mobile_face_ids`` are persistent geometry face
    IDs resolved by the caller (for example from a hole/contact region of two
    parts).  ``radius_mm`` is the circular beam radius, not the nominal thread
    diameter.  ``material`` defaults to the Mechanical model default
    (``Structural Steel`` on a fresh Static Structural project).
    """

    bolt_id: str
    reference_face_ids: tuple[int, ...]
    mobile_face_ids: tuple[int, ...]
    radius_mm: float
    material: str | None = None
    scoping: str = "direct"

    def validate(self) -> None:
        if not isinstance(self.bolt_id, str) or not _IDENT_RE.fullmatch(self.bolt_id):
            raise ValueError("bolt_id 只能含 ASCII 字母数字下划线且非空")
        _validate_face_ids(self.reference_face_ids, "reference_face_ids")
        _validate_face_ids(self.mobile_face_ids, "mobile_face_ids")
        overlap = set(self.reference_face_ids) & set(self.mobile_face_ids)
        if overlap:
            raise ValueError(f"reference_face_ids 与 mobile_face_ids 不能共用面: {sorted(overlap)}")
        if not _finite_number(self.radius_mm) or float(self.radius_mm) <= 0:
            raise ValueError("radius_mm 必须是有限正数")
        _validate_material_name(self.material)
        if self.scoping not in ALLOWED_SCOPING:
            raise ValueError(f"scoping 必须是 {ALLOWED_SCOPING} 之一，实际 {self.scoping!r}")

    def to_payload(self) -> dict[str, object]:
        self.validate()
        return {
            "bolt_id": self.bolt_id,
            "reference_face_ids": [int(i) for i in self.reference_face_ids],
            "mobile_face_ids": [int(i) for i in self.mobile_face_ids],
            "radius_mm": float(self.radius_mm),
            "material": self.material,
            "scoping": self.scoping,
        }


@dataclass(frozen=True)
class MechanicalBoltStaticSetup:
    """Declarative input for one generated static analysis with bolt equivalents."""

    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    load_face_ids: tuple[int, ...]
    load_vector_N: tuple[float, float, float]
    element_size_mm: float
    bolts: tuple[BeamBoltEquivalent, ...]
    suppress_inactive_bodies: bool = True
    result_prefix: str = "bolt_beam"

    def validate(self) -> None:
        if not isinstance(self.active_body_indices, tuple) or not self.active_body_indices:
            raise ValueError("active_body_indices 必须是非空整数元组")
        if any(
            isinstance(i, bool) or not isinstance(i, int) or i < 0 for i in self.active_body_indices
        ):
            raise ValueError("active_body_indices 必须是非空非负整数")
        if len(set(self.active_body_indices)) != len(self.active_body_indices):
            raise ValueError("active_body_indices 不能重复")
        _validate_face_ids(self.fixed_face_ids, "fixed_face_ids")
        _validate_face_ids(self.load_face_ids, "load_face_ids")
        if set(self.fixed_face_ids) & set(self.load_face_ids):
            raise ValueError("fixed_face_ids 与 load_face_ids 不能共用面")
        if len(self.load_vector_N) != 3 or not all(_finite_number(v) for v in self.load_vector_N):
            raise ValueError("load_vector_N 必须是 3 个有限数")
        if all(float(v) == 0 for v in self.load_vector_N):
            raise ValueError("load_vector_N 不能是零向量")
        if not _finite_number(self.element_size_mm) or float(self.element_size_mm) <= 0:
            raise ValueError("element_size_mm 必须是有限正数")
        if not isinstance(self.bolts, tuple) or not self.bolts:
            raise ValueError("bolts 必须是非空 BeamBoltEquivalent 元组")
        ids = []
        for bolt in self.bolts:
            if not isinstance(bolt, BeamBoltEquivalent):
                raise ValueError("bolts 元素必须是 BeamBoltEquivalent")
            bolt.validate()
            ids.append(bolt.bolt_id)
        if len(set(ids)) != len(ids):
            raise ValueError("bolts 的 bolt_id 不能重复")
        if not isinstance(self.result_prefix, str) or not _PREFIX_RE.fullmatch(self.result_prefix):
            raise ValueError("result_prefix 只能含 ASCII 字母数字下划线且非空")


def beam_cross_section_area_m2(radius_m: float) -> float:
    """Area of a circular beam cross-section with radius ``radius_m`` in metres."""
    if not _finite_number(radius_m) or float(radius_m) <= 0:
        raise ValueError("radius_m 必须是有限正数")
    r = float(radius_m)
    return math.pi * r * r


def beam_axial_stiffness_N_per_m(
    youngs_modulus_Pa: float, radius_m: float, length_m: float
) -> float:
    """Axial stiffness ``E * A / L`` of a circular beam in N/m.

    Uses the full circular area; the Mechanical ``Beam`` connection default
    cross-section is ``Circular`` with the given ``Radius``.
    """
    if not _finite_number(youngs_modulus_Pa) or float(youngs_modulus_Pa) <= 0:
        raise ValueError("youngs_modulus_Pa 必须是有限正数")
    if not _finite_number(length_m) or float(length_m) <= 0:
        raise ValueError("length_m 必须是有限正数")
    area = beam_cross_section_area_m2(radius_m)
    return float(youngs_modulus_Pa) * area / float(length_m)


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Mechanical static setup with beam bolt equivalents (IronPython 2.7)."""
import json
import math
import os
import re
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
LOAD_FACE_IDS = @LOAD_FACE_IDS@
LOAD_VECTOR_N = @LOAD_VECTOR_N@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
RESULT_PREFIX = @RESULT_PREFIX@
BOLTS_JSON = @BOLTS_JSON@
BOLTS = json.loads(BOLTS_JSON)

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "bolts_results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
LOG_PATH = os.path.join(RD, "bolts_progress.txt")


def logline(text):
    fh = open(LOG_PATH, "ab")
    try:
        fh.write((unicode(text) + "\n").encode("utf-8"))
    finally:
        fh.close()


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


def to_text(value, limit=2000):
    try:
        if value is None:
            return "None"
        text = unicode(value)
    except Exception:
        try:
            text = str(value)
        except Exception:
            text = "<unprintable>"
    text = text.replace(u"\x00", u"")
    if len(text) > limit:
        text = text[:limit] + "...TRUNC"
    return text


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


def obj_type(obj):
    try:
        return obj.GetType().Name
    except Exception:
        return "Object"


def try_attr(obj, name):
    try:
        return to_text(getattr(obj, name))
    except Exception as exc:
        return "ERR " + repr(exc)


def make_selection(ids, selection_enum):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(selection_enum)
    selection.Ids = [int(item) for item in ids]
    return selection


def sel_ids(sel):
    try:
        return [int(x) for x in list(sel.Ids)]
    except Exception:
        return "n/a"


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
            out[name] = [to_text(v) for v in list(variable.DiscreteValues)]
        except Exception as exc:
            out[name] = "ERR " + repr(exc)
    return out


def beam_snapshot(beam, bolt_id, scoping, rp_ref, rp_mob):
    record = {
        "bolt_id": bolt_id,
        "scoping": scoping,
        "object_id": try_attr(beam, "ObjectId"),
        "name": try_attr(beam, "Name"),
        "radius": try_attr(beam, "Radius"),
        "material": try_attr(beam, "Material"),
        "cross_section": try_attr(beam, "CrossSection"),
        "beam_element_apdl_name": try_attr(beam, "BeamElementAPDLName"),
        "reference_behavior": try_attr(beam, "ReferenceBehavior"),
        "mobile_behavior": try_attr(beam, "MobileBehavior"),
        "reference_applied_by": try_attr(beam, "ReferenceAppliedBy"),
        "mobile_applied_by": try_attr(beam, "MobileAppliedBy"),
        "reference_body": try_attr(beam, "ReferenceBody"),
        "mobile_body": try_attr(beam, "MobileBody"),
        "reference_location_type": obj_type(beam.ReferenceLocation),
        "mobile_location_type": obj_type(beam.MobileLocation),
        "reference_x": try_attr(beam, "ReferenceXCoordinate"),
        "reference_y": try_attr(beam, "ReferenceYCoordinate"),
        "reference_z": try_attr(beam, "ReferenceZCoordinate"),
        "mobile_x": try_attr(beam, "MobileXCoordinate"),
        "mobile_y": try_attr(beam, "MobileYCoordinate"),
        "mobile_z": try_attr(beam, "MobileZCoordinate"),
        "suppressed": try_attr(beam, "Suppressed"),
    }
    for label, loc, rp in (("reference", beam.ReferenceLocation, rp_ref), ("mobile", beam.MobileLocation, rp_mob)):
        if rp is not None:
            record[label + "_remote_point"] = {
                "name": try_attr(rp, "Name"),
                "behavior": try_attr(rp, "Behavior"),
                "formulation": try_attr(rp, "Formulation"),
                "scoping_method": try_attr(rp, "ScopingMethod"),
                "location_ids": sel_ids(rp.Location),
                "x": try_attr(rp, "XCoordinate"),
                "y": try_attr(rp, "YCoordinate"),
                "z": try_attr(rp, "ZCoordinate"),
            }
        else:
            record[label + "_location_ids"] = sel_ids(loc)
    return record


def main():
    model = ExtAPI.DataModel.Project.Model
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

    selection_enum = SelectionTypeEnum.GeometryEntities
    conns = model.Connections
    bolt_records = []
    for item in BOLTS:
        bolt_id = str(item["bolt_id"])
        scoping = str(item["scoping"])
        ref_sel = make_selection(item["reference_face_ids"], selection_enum)
        mob_sel = make_selection(item["mobile_face_ids"], selection_enum)
        beam = conns.AddBeam()
        try:
            beam.Name = "Bolt_" + bolt_id
        except Exception:
            pass
        beam.Radius = Quantity(float(item["radius_mm"]), "mm")
        if item.get("material") is not None:
            beam.Material = str(item["material"])
        rp_ref = None
        rp_mob = None
        if scoping == "direct":
            beam.ReferenceLocation = ref_sel
            beam.MobileLocation = mob_sel
        else:
            behavior = LoadBehavior.Deformable if scoping == "remote_deformable" else LoadBehavior.Rigid
            rp_ref = model.RemotePoints.AddRemotePoint()
            rp_ref.Behavior = behavior
            rp_ref.Location = ref_sel
            rp_mob = model.RemotePoints.AddRemotePoint()
            rp_mob.Behavior = behavior
            rp_mob.Location = mob_sel
            beam.ReferenceLocation = rp_ref
            beam.MobileLocation = rp_mob
        bolt_records.append(beam_snapshot(beam, bolt_id, scoping, rp_ref, rp_mob))
        logline("BOLT " + bolt_id + " scoping=" + scoping + " -> " + str(bolt_records[-1].get("object_id")))

    anas = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    if not anas:
        anas = [model.AddStaticStructuralAnalysis()]
    if len(anas) != 1:
        raise RuntimeError("expected exactly one analysis, got %d" % len(anas))
    analysis = anas[0]

    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)
    force = analysis.AddForce()
    force.Location = make_selection(LOAD_FACE_IDS, selection_enum)
    set_field_components(force, LOAD_VECTOR_N)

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
    min_deformation = require_metric(deformation, "Minimum", "TotalDeformation")
    max_stress = require_metric(stress, "Maximum", "EquivalentStress")
    min_stress = require_metric(stress, "Minimum", "EquivalentStress")
    reaction_total = require_metric(reaction, "Total", "ForceReaction")
    reaction_x = require_metric(reaction, "XAxis", "ForceReaction")
    reaction_y = require_metric(reaction, "YAxis", "ForceReaction")
    reaction_z = require_metric(reaction, "ZAxis", "ForceReaction")

    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "generator": "mechanical_bolts",
        "result_prefix": RESULT_PREFIX,
        "active_body_indices": list(ACTIVE_BODY_INDICES),
        "suppressed_body_indices": suppressed,
        "fixed_face_ids": list(FIXED_FACE_IDS),
        "load_face_ids": list(LOAD_FACE_IDS),
        "load_vector_N": [float(x) for x in LOAD_VECTOR_N],
        "force_field_readback": read_load_components(force, ("XComponent", "YComponent", "ZComponent")),
        "element_size_mm": ELEMENT_SIZE_MM,
        "mesh_element_size_mm": mesh_info["mesh_element_size_mm"],
        "mesh_element_size_requested_mm": mesh_info["mesh_element_size_requested_mm"],
        "mesh_element_size_readback": mesh_info["mesh_element_size_readback"],
        "mesh_use_adaptive_sizing_readback": mesh_info["mesh_use_adaptive_sizing_readback"],
        "bolt_count": len(bolt_records),
        "bolts": bolt_records,
        "max_total_deformation": max_deformation,
        "min_total_deformation": min_deformation,
        "max_equivalent_stress": max_stress,
        "min_equivalent_stress": min_stress,
        "reaction_total": reaction_total,
        "reaction_x": reaction_x,
        "reaction_y": reaction_y,
        "reaction_z": reaction_z,
        "setup_complete": "1",
        "readback_status": "OK",
    }
    write_text(RESULT_PATH, json.dumps(result, ensure_ascii=True, sort_keys=True))


try:
    main()
    status = "OK"
except Exception as exc:
    write_text(ERROR_PATH, repr(exc) + "\n" + traceback.format_exc())
    logline("FAIL " + repr(exc))
    status = "FAIL"

write_text(STATUS_PATH, status)
'''


_READBACK_TEMPLATE = r'''"""CAE-AUTO bolt-equivalent model readback after Workbench Update (IronPython 2.7)."""
import json
import os

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "results_after_update.json")
OUT = {}


def clean(text):
    try:
        return unicode(text).replace(u"\x00", "").strip()
    except Exception:
        try:
            return str(text)
        except Exception:
            return "<unprintable>"


def kind_of(obj):
    try:
        return obj.GetType().Name
    except Exception:
        return "Object"


def ids_of(sel):
    try:
        return [int(x) for x in list(sel.Ids)]
    except Exception:
        return "n/a"


try:
    model = ExtAPI.DataModel.Project.Model
    OUT["body_count"] = len(list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True)))
    OUT["connections"] = []
    for ch in model.Connections.Children:
        kind = kind_of(ch)
        row = {"name": clean(ch.Name), "type": kind, "id": clean(getattr(ch, "ObjectId", ""))}
        if kind == "Beam":
            for prop in ("Radius", "Material", "CrossSection", "BeamElementAPDLName",
                         "ReferenceBehavior", "MobileBehavior", "ReferenceAppliedBy",
                         "MobileAppliedBy", "ReferenceBody", "MobileBody", "Suppressed"):
                try:
                    row[prop] = clean(getattr(ch, prop))
                except Exception as exc:
                    row[prop] = "ERR " + repr(exc)[:120]
            for prop in ("ReferenceLocation", "MobileLocation"):
                try:
                    val = getattr(ch, prop)
                    row[prop + "_type"] = kind_of(val)
                    try:
                        row[prop + "_ids"] = [int(x) for x in list(val.Ids)]
                    except Exception:
                        row[prop + "_ids"] = "n/a"
                    try:
                        row[prop + "_name"] = clean(val.Name)
                    except Exception:
                        row[prop + "_name"] = ""
                except Exception as exc:
                    row[prop] = "ERR " + repr(exc)[:120]
        OUT["connections"].append(row)

    anas = list(model.GetChildren(DataModelObjectCategory.Analysis, True))
    OUT["analysis_count"] = len(anas)
    if not anas:
        raise RuntimeError("no analysis found after update")
    an = anas[0]
    children = []
    for ch in an.Children:
        children.append({"name": clean(ch.Name), "type": kind_of(ch)})
    OUT["analysis_children"] = children
    OUT["analysis_state"] = clean(getattr(an, "ObjectState", "Unknown"))
    sol = an.Solution
    OUT["solution_state"] = clean(getattr(sol, "ObjectState", "Unknown"))
    OUT["solution_status"] = clean(getattr(sol, "Status", "?"))
    results = []
    for ch in sol.Children:
        entry = {"name": clean(ch.Name), "type": kind_of(ch),
                 "state": clean(getattr(ch, "ObjectState", "Unknown"))}
        for prop in ("Maximum", "Minimum", "Total", "XAxis", "YAxis", "ZAxis"):
            try:
                entry[prop] = clean(getattr(ch, prop))
            except Exception:
                pass
        results.append(entry)
    OUT["solution_results"] = results
    OUT["result_count"] = len(results)
    if OUT["analysis_state"] != "Solved":
        raise RuntimeError("analysis ObjectState after update is %r, expected Solved" % (OUT["analysis_state"],))
    if OUT["solution_state"] != "Solved":
        raise RuntimeError("solution ObjectState after update is %r, expected Solved" % (OUT["solution_state"],))
    if not results:
        raise RuntimeError("no solution result objects after update")
    for entry in results:
        if entry["state"] != "Solved":
            raise RuntimeError("result %s state after update is %r, expected Solved" % (entry["name"], entry["state"]))
    by_type = {}
    for entry in results:
        by_type.setdefault(entry["type"], entry)
    for required_type in ("TotalDeformation", "EquivalentStress"):
        if required_type not in by_type:
            raise RuntimeError("required result %s missing after update" % (required_type,))
        if not by_type[required_type].get("Maximum", ""):
            raise RuntimeError("required result %s Maximum is empty after update" % (required_type,))
    OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

if OUT.get("error") or OUT.get("analysis_error"):
    OUT["readback_status"] = "FAIL"
    if not OUT.get("error"):
        OUT["error"] = OUT.get("analysis_error") or "readback validation failed"

try:
    payload = json.dumps(OUT, ensure_ascii=True, sort_keys=True, allow_nan=False)
except Exception as exc:
    OUT = {
        "analysis_count": OUT.get("analysis_count", 0),
        "readback_status": "FAIL",
        "error": "JSON encoding failed: " + repr(exc),
    }
    payload = json.dumps(OUT, ensure_ascii=True, sort_keys=True)

fh = open(OUT_PATH, "wb")
try:
    fh.write(payload.encode("utf-8"))
finally:
    fh.close()
'''


def render_mechanical_bolts_static_setup(
    config: MechanicalBoltStaticSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render ASCII IronPython 2.7 setup script for ``config``."""
    config.validate()
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps([int(i) for i in config.active_body_indices]),
        "@FIXED_FACE_IDS@": json.dumps([int(i) for i in config.fixed_face_ids]),
        "@LOAD_FACE_IDS@": json.dumps([int(i) for i in config.load_face_ids]),
        "@LOAD_VECTOR_N@": json.dumps([float(v) for v in config.load_vector_N]),
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@SUPPRESS_INACTIVE@": "True" if config.suppress_inactive_bodies else "False",
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        # Double-encode so the payload is a Python string literal holding JSON;
        # IronPython's json.loads then turns null into None (a bare JSON null
        # inside Python source would be a NameError).
        "@BOLTS_JSON@": json.dumps(json.dumps([bolt.to_payload() for bolt in config.bolts])),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(mesh_options, indent="    "),
    }
    script = _SETUP_TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    if not script.isascii():
        raise RuntimeError("generated Mechanical bolt setup script is not ASCII")
    return script


def render_mechanical_bolts_readback() -> str:
    """Return ASCII readback script; keeps ``@ROUND_DIR@`` for the batch runner."""
    if not _READBACK_TEMPLATE.isascii():
        raise RuntimeError("Mechanical bolt readback template is not ASCII")
    return _READBACK_TEMPLATE
