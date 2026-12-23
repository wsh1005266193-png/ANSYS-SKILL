"""Mechanical-side generator for a single linear prestressed chain.

    Static Structural (prestress / preload / gravity)
        -> Modal (InitialCondition.PreStressEnvironmentModalIC)
        -> Random Vibration (InitialCondition.ModalEnvironmentPSDIC)

Live v252 facts behind this module:
  * ``Model.AddStaticStructuralAnalysis()`` returns an Analysis with
    AnalysisType == "Static"; ``Model.AddModalAnalysis()`` returns one with
    AnalysisType == "Modal" (probe ``chain_api_probe_r01``).
  * The modal analysis owns an ``InitialCondition`` child (initially named
    "Pre-Stress (None)"). Assigning ``PreStressEnvironmentModalIC = static``
    changes it to "Pre-Stress (Static Structural)" and is read back.
  * The Random Vibration template's ``InitialCondition`` links to the modal
    analysis through ``ModalEnvironmentPSDIC`` exactly as in the verified
    Modal -> Random Vibration prototype.
  * The gravity/force/pressure writers reuse the verified conventions from
    ``mechanical_static_loads.py`` (notably the negated raw EarthGravity
    component triplet).
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import re
from dataclasses import dataclass
from typing import Any

from .materials_import import (
    LinearElasticMaterial,
    MultiMaterialStaticSetup,
    build_matml_library,
)
from .mechanical_static_loads import MechanicalStaticLoadsSetup
from .mesh_script import MeshOptions, render_mesh_block
from .modal_random import (
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    ModalRandomSetup,
)


@dataclass(frozen=True)
class PrestressedModalRandomSetup:
    """Static stage + Modal -> Random Vibration stage on one shared Model."""

    static: MechanicalStaticLoadsSetup
    rv: ModalRandomSetup

    def validate(self) -> None:
        self.static.validate()
        self.rv.validate()
        if self.static.active_body_indices != self.rv.active_body_indices:
            raise ValueError("static 与 random_vibration 的 active_body_indices 必须一致")
        if self.static.fixed_face_ids != self.rv.fixed_face_ids:
            raise ValueError("static 与 random_vibration 的 fixed_face_ids 必须一致")
        if float(self.static.element_size_mm) != float(self.rv.element_size_mm):
            raise ValueError("static 与 random_vibration 的 element_size_mm 必须一致")
        if isinstance(self.static, MultiMaterialStaticSetup):
            if self.rv.material is not None:
                raise ValueError(
                    "多材料静态 + 预应力 RV 链路要求 rv.material 为空（材料由 static.materials/body_materials 提供）"
                )
            return
        if self.rv.material is None or self.static.material is None:
            raise ValueError("预应力随机振动链路要求显式材料覆盖（E/nu/rho）")
        left, right = self.static.material, self.rv.material
        for name in ("youngs_modulus_Pa", "poisson_ratio", "density_kg_m3"):
            if float(getattr(left, name)) != float(getattr(right, name)):
                raise ValueError(f"static 与 random_vibration 的材质 {name} 必须一致")


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Static -> Prestressed Modal -> Random Vibration setup (IronPython 2.7)."""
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
PSD_DIRECTION = @PSD_DIRECTION@
PSD_FREQS_HZ = @PSD_FREQS_HZ@
PSD_LEVELS_G2_PER_HZ = @PSD_LEVELS_G2_PER_HZ@
INCLUDE_DIRECTIONAL_DEFORMATION = @INCLUDE_DIRECTIONAL_DEFORMATION@
INCLUDE_EQUIVALENT_STRESS = @INCLUDE_EQUIVALENT_STRESS@
LINEARITY_SCALE_FACTOR = @LINEARITY_SCALE_FACTOR@
RESULT_PREFIX = @RESULT_PREFIX@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_LABEL = @MATERIAL_LABEL@
MATERIAL_E_PA = @MATERIAL_E_PA@
MATERIAL_NU = @MATERIAL_NU@
MATERIAL_DENSITY = @MATERIAL_DENSITY@

MATERIAL_XML = @MATERIAL_XML@
MULTI_MATERIAL_MODE = @MULTI_MATERIAL_MODE@
MULTI_MATERIALS_XML = @MULTI_MATERIALS_XML@
EXPECTED_MATERIALS = @EXPECTED_MATERIALS@
BODY_MATERIALS = @BODY_MATERIALS@
BOLT_COUNT = @BOLT_COUNT@
BOLTS_JSON = @BOLTS_JSON@
BOLTS = json.loads(BOLTS_JSON)
BOLT_MATERIALS_XML = @BOLT_MATERIALS_XML@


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

PSD_UNIT_CANDIDATES = (
    "gravity gravity Hz^-1",
    "gravity^2/Hz",
    "g^2/Hz",
    "g*g/Hz",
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
    write_text(os.path.join(RD, name), json.dumps(data, ensure_ascii=True, sort_keys=True))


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


def material_state(material):
    data = material.GetAsDictionary()
    iso = data["Isotropic Elasticity"]
    return {
        "workbench_material": clean(material.Name),
        "youngs_modulus_Pa": float(iso["Young's Modulus"][1][0]),
        "poisson_ratio": float(iso["Poisson's Ratio"][1][0]),
        "density_kg_m3": float(data["Density"]["Density"][1][0]),
    }


def configure_multi_materials(model):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    xml_path = os.path.join(RD, "materials_library.xml")
    fh = open(xml_path, "wb")
    try:
        fh.write(unicode(MULTI_MATERIALS_XML).encode("utf-8"))
    finally:
        fh.close()
    model.Materials.Import(xml_path)
    try:
        model.Materials.RefreshMaterials()
    except Exception:
        pass
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    checks = {}
    for exp in EXPECTED_MATERIALS:
        name = exp["name"]
        matches = [m for m in materials if clean(m.Name) == name]
        if len(matches) != 1:
            raise Exception("imported material %r must resolve uniquely, matches=%d" % (name, len(matches)))
        st = material_state(matches[0])
        checks["imported_%s_E" % name] = abs(st["youngs_modulus_Pa"] - float(exp["youngs_modulus_Pa"])) <= max(1e-9, 1e-9 * abs(float(exp["youngs_modulus_Pa"])))
        checks["imported_%s_nu" % name] = abs(st["poisson_ratio"] - float(exp["poisson_ratio"])) <= 1e-12
        checks["imported_%s_density" % name] = abs(st["density_kg_m3"] - float(exp["density_kg_m3"])) <= max(1e-9, 1e-9 * abs(float(exp["density_kg_m3"])))
    for pair in BODY_MATERIALS:
        index = int(pair[0])
        name = str(pair[1])
        if index < 0 or index >= len(bodies):
            raise Exception("material body index out of range: %d" % index)
        bodies[index].Material = name
    try:
        model.Materials.RefreshMaterials()
    except Exception:
        pass
    rows = []
    for i in range(len(bodies)):
        b = bodies[i]
        rows.append({"index": i, "name": clean(b.Name), "material": clean(b.Material), "suppressed": bool(b.Suppressed)})
    for pair in BODY_MATERIALS:
        checks["body_%d_material_%s" % (int(pair[0]), str(pair[1]))] = (clean(bodies[int(pair[0])].Material) == str(pair[1]))
    failed = sorted([k for k in checks.keys() if not checks[k]])
    RES["material_mode"] = "imported_engineering_data_matml_per_body"
    RES["material_checks"] = json.dumps(checks, ensure_ascii=True, sort_keys=True)
    RES["all_material_checks_passed"] = "1" if not failed else "0"
    RES["body_materials_after_assign"] = json.dumps(rows, ensure_ascii=True, sort_keys=True)
    if failed:
        raise Exception("multi-material import/assignment verification failed: %r" % (failed,))


def object_type_name(obj):
    try:
        return clean(obj.GetType().Name)
    except Exception:
        return ""


def selection_ids(sel):
    try:
        return [int(x) for x in list(sel.Ids)]
    except Exception as exc:
        return "ERR " + repr(exc)[:120]


def body_display_name(body):
    try:
        return clean(body.Name)
    except Exception:
        return ""


def suppress_bolt_interface_contacts(model, bodies):
    pairs = []
    for item in BOLTS:
        ri = int(item["reference_body_index"])
        mi = int(item["mobile_body_index"])
        if ri < 0 or ri >= len(bodies) or mi < 0 or mi >= len(bodies):
            raise Exception("bolt body index out of range: reference=%d mobile=%d body_count=%d" % (ri, mi, len(bodies)))
        pair = sorted([body_display_name(bodies[ri]), body_display_name(bodies[mi])])
        if pair not in pairs:
            pairs.append(pair)
    contacts = []
    stack = list(model.Connections.Children)
    while stack:
        child = stack.pop(0)
        if "Contact" in object_type_name(child):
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
        try:
            source_body = clean(contact.ContactBodies)
        except Exception:
            source_body = ""
        try:
            target_body = clean(contact.TargetBodies)
        except Exception:
            target_body = ""
        pair = sorted([source_body, target_body])
        row = {
            "name": clean(getattr(contact, "Name", "")),
            "type": object_type_name(contact),
            "object_id": clean(getattr(contact, "ObjectId", "")),
            "source_body": source_body,
            "target_body": target_body,
            "matched": pair in pairs,
        }
        if pair in pairs:
            matched_count += 1
            try:
                contact.Suppressed = True
                row["suppressed_after"] = clean(contact.Suppressed)
                if row["suppressed_after"] != "True":
                    raise Exception("Suppressed readback after assignment is %r" % (row["suppressed_after"],))
                suppressed_count += 1
            except Exception as exc:
                raise Exception("failed to suppress bolt interface contact %r: %r" % (row.get("name"), exc))
        records.append(row)
    return {
        "bolt_body_pairs": [list(pair) for pair in pairs],
        "matched_contact_count": matched_count,
        "suppressed_count": suppressed_count,
        "contacts": records,
    }


def beam_snapshot(beam, item):
    record = {
        "bolt_id": clean(item["bolt_id"]),
        "reference_body_index": int(item["reference_body_index"]),
        "mobile_body_index": int(item["mobile_body_index"]),
        "scoping": clean(item["scoping"]),
        "expected_material": clean(item.get("material") or ""),
    }
    for attr in (
        "Name", "ObjectId", "Radius", "Material", "CrossSection",
        "ReferenceBehavior", "MobileBehavior", "ReferenceAppliedBy",
        "MobileAppliedBy", "ReferenceBody", "MobileBody", "Suppressed",
    ):
        try:
            record[attr] = clean(getattr(beam, attr))
        except Exception as exc:
            record[attr] = "ERR " + repr(exc)[:120]
    for label, loc in (("reference", beam.ReferenceLocation), ("mobile", beam.MobileLocation)):
        record[label + "_location_ids"] = selection_ids(loc)
    return record


def create_bolt_beams(model):
    conns = model.Connections
    records = []
    for item in BOLTS:
        bolt_id = clean(item["bolt_id"])
        scoping = clean(item["scoping"])
        ref_sel = make_selection(item["reference_face_ids"])
        mob_sel = make_selection(item["mobile_face_ids"])
        beam = conns.AddBeam()
        try:
            beam.Name = "Bolt_" + bolt_id
        except Exception:
            pass
        beam.Radius = Quantity(float(item["radius_mm"]), "mm")
        expected_material = item.get("material")
        if expected_material:
            beam.Material = unicode(expected_material)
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
        record = beam_snapshot(beam, item)
        if expected_material and record.get("Material") != unicode(expected_material):
            raise Exception("beam %s material readback %r != expected %r" % (bolt_id, record.get("Material"), expected_material))
        if record.get("Suppressed") != "False":
            raise Exception("beam %s Suppressed readback is %r, expected False" % (bolt_id, record.get("Suppressed")))
        records.append(record)
    return records


def configure_bolts(model):
    if not int(BOLT_COUNT):
        RES["bolt_count"] = 0
        RES["bolts"] = []
        RES["bolt_contact_suppression"] = json.dumps(
            {"suppressed_count": 0, "matched_contact_count": 0, "contacts": []},
            ensure_ascii=True,
            sort_keys=True,
        )
        return
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    xml_path = os.path.join(RD, "bolt_materials.xml")
    fh = open(xml_path, "wb")
    try:
        fh.write(unicode(BOLT_MATERIALS_XML).encode("utf-8"))
    finally:
        fh.close()
    model.Materials.Import(xml_path)
    try:
        model.Materials.RefreshMaterials()
    except Exception:
        pass
    present = [clean(m.Name) for m in list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))]
    needed = []
    for item in BOLTS:
        name = item.get("material")
        if name and name not in needed:
            needed.append(name)
    missing = [name for name in needed if name not in present]
    if missing:
        raise Exception("bolt material missing after import: %r" % (missing,))
    contact_suppression = suppress_bolt_interface_contacts(model, bodies)
    records = create_bolt_beams(model)
    if len(records) != int(BOLT_COUNT):
        raise Exception("bolt record count mismatch: %d vs expected %d" % (len(records), int(BOLT_COUNT)))
    RES["bolt_count"] = len(records)
    RES["bolts"] = records
    RES["bolt_contact_suppression"] = json.dumps(contact_suppression, ensure_ascii=True, sort_keys=True)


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


def select_analyses():
    before = all_analyses()
    RES["analysis_names_before_creation"] = " | ".join([clean(item.Name) for item in before])
    spectra = [item for item in before if clean(getattr(item, "AnalysisType", "")) == "Spectrum"]
    if len(spectra) != 1:
        raise Exception("expected exactly one Spectrum analysis from the Random Vibration template, got %d" % len(spectra))
    rv = spectra[0]

    statics = [item for item in before if clean(getattr(item, "AnalysisType", "")) == "Static"]
    if len(statics) > 1:
        raise Exception("expected at most one Static analysis, got %d" % len(statics))
    if len(statics) == 0:
        static = model.AddStaticStructuralAnalysis()
        RES["static_creation_mode"] = "Model.AddStaticStructuralAnalysis()"
    else:
        static = statics[0]
        RES["static_creation_mode"] = "existing"

    modals = [item for item in before if clean(getattr(item, "AnalysisType", "")) == "Modal"]
    if len(modals) > 1:
        raise Exception("expected at most one Modal analysis, got %d" % len(modals))
    if len(modals) == 0:
        modal = model.AddModalAnalysis()
        RES["modal_creation_mode"] = "Model.AddModalAnalysis()"
    else:
        modal = modals[0]
        RES["modal_creation_mode"] = "existing"

    after = all_analyses()
    RES["analysis_count_after_creation"] = str(len(after))
    RES["analysis_names_after_creation"] = " | ".join(
        [clean(getattr(item, "Name", "")) + ":" + clean(getattr(item, "AnalysisType", "")) for item in after]
    )
    if len(after) != 3:
        raise Exception("expected exactly Static+Modal+Spectrum analyses, got %d" % len(after))
    if clean(getattr(modal, "AnalysisType", "")) != "Modal":
        raise Exception("modal analysis type mismatch: %r" % clean(getattr(modal, "AnalysisType", "")))
    if clean(getattr(static, "AnalysisType", "")) != "Static":
        raise Exception("static analysis type mismatch: %r" % clean(getattr(static, "AnalysisType", "")))
    RES["static_name"] = clean(static.Name)
    RES["modal_name"] = clean(modal.Name)
    RES["rv_name"] = clean(rv.Name)
    return static, modal, rv


def find_ic(analysis):
    for child in analysis.Children:
        if kind_of(child) == "InitialCondition":
            return child
    return None


def link_analyses(static, modal, rv):
    modal_ic = find_ic(modal)
    if modal_ic is None:
        raise Exception("modal analysis has no InitialCondition child for prestress")
    RES["prestress_ic_name_before"] = clean(modal_ic.Name)
    existing = None
    try:
        existing = modal_ic.PreStressEnvironmentModalIC
    except Exception as exc:
        raise Exception("cannot read PreStressEnvironmentModalIC: %r" % (exc,))
    if existing is not None:
        if clean(getattr(existing, "Name", "")) != clean(static.Name):
            raise Exception("existing prestress link points to %r, not %r" % (clean(getattr(existing, "Name", "")), clean(static.Name)))
        RES["prestress_link_mode"] = "existing"
    else:
        modal_ic.PreStressEnvironmentModalIC = static
        RES["prestress_link_mode"] = "set PreStressEnvironmentModalIC"
    linked = modal_ic.PreStressEnvironmentModalIC
    if linked is None:
        raise Exception("PreStressEnvironmentModalIC is still None after linking")
    linked_type = clean(getattr(linked, "AnalysisType", ""))
    if linked_type not in ("Static", "StaticStructural"):
        raise Exception("prestress link target is not Static: type=%r" % linked_type)
    if clean(linked.Name) != clean(static.Name):
        raise Exception("prestress link verification failed: name=%r expected %r" % (clean(linked.Name), clean(static.Name)))
    RES["prestress_ic_name_after"] = clean(modal_ic.Name)
    RES["prestress_link_name"] = clean(linked.Name)
    RES["prestress_link_type"] = linked_type
    RES["prestress_link_state"] = state_of(modal_ic)

    rv_ic = find_ic(rv)
    if rv_ic is None:
        raise Exception("random-vibration analysis has no InitialCondition child")
    existing2 = None
    try:
        existing2 = rv_ic.ModalEnvironmentPSDIC
    except Exception as exc:
        raise Exception("cannot read ModalEnvironmentPSDIC: %r" % (exc,))
    if existing2 is not None:
        if clean(getattr(existing2, "AnalysisType", "")) != "Modal" or clean(existing2.Name) != clean(modal.Name):
            raise Exception("existing RV InitialCondition points to unexpected analysis %r" % clean(getattr(existing2, "Name", "")))
        RES["rv_link_mode"] = "existing"
    else:
        rv_ic.ModalEnvironmentPSDIC = modal
        RES["rv_link_mode"] = "set ModalEnvironmentPSDIC"
    linked2 = rv_ic.ModalEnvironmentPSDIC
    if linked2 is None:
        raise Exception("ModalEnvironmentPSDIC is still None after linking")
    if clean(getattr(linked2, "AnalysisType", "")) != "Modal" or clean(linked2.Name) != clean(modal.Name):
        raise Exception("RV link verification failed: name=%r type=%r" % (clean(getattr(linked2, "Name", "")), clean(getattr(linked2, "AnalysisType", ""))))
    RES["rv_ic_name_after"] = clean(rv_ic.Name)
    RES["rv_link_name"] = clean(linked2.Name)
    RES["rv_link_type"] = clean(getattr(linked2, "AnalysisType", ""))


def make_selection(ids):
    selection = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
    selection.Ids = [int(item) for item in ids]
    return selection


def configure_geometry(static, modal):
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise Exception("no bodies in imported Mechanical model")
    for index in ACTIVE_BODY_INDICES:
        if index < 0 or index >= len(bodies):
            raise Exception("active body index %d out of range (body count %d)" % (index, len(bodies)))
    suppressed = []
    for index in range(len(bodies)):
        if index not in ACTIVE_BODY_INDICES:
            bodies[index].Suppressed = True
            suppressed.append(index)
    RES["geometry_body_count"] = str(len(bodies))
    RES["active_body_indices"] = " | ".join([str(item) for item in ACTIVE_BODY_INDICES])
    RES["suppressed_body_indices"] = " | ".join([str(item) for item in suppressed])
    RES["active_body_names"] = " | ".join([clean(bodies[index].Name) for index in ACTIVE_BODY_INDICES])

    static_fixed = static.AddFixedSupport()
    static_fixed.Location = make_selection(FIXED_FACE_IDS)
    static_fixed_state = state_of(static_fixed)
    if static_fixed_state != "FullyDefined":
        raise Exception("Static fixed support state after assignment is %r" % static_fixed_state)
    DATA["static_fixed"] = static_fixed
    # Live v252 probe (chain_fixed_probe_r01): a FixedSupport added to the
    # prestressed Modal or to the Spectrum analysis stays UnderDefined; the
    # Static Structural FixedSupport is FullyDefined and the PSD base-excitation
    # BoundaryCondition referencing it is FullyDefined.  Constraints therefore
    # live on the Static stage and propagate through the prestress link.
    DATA["fixed"] = static_fixed
    RES["fixed_support_owner"] = "static_structural"
    RES["fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])
    RES["fixed_support_state"] = static_fixed_state
    RES["static_fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])
    RES["static_fixed_support_state"] = static_fixed_state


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


def configure_static_loads(static):
    selection_enum = SelectionTypeEnum.GeometryEntities
    if GRAVITY_ENABLED:
        gravity = static.AddEarthGravity()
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
        force = static.AddForce()
        force.Location = make_selection(face_ids)
        set_field_components(force, vector)
        RES["static_force_%d_face_ids" % index] = " | ".join([str(x) for x in face_ids])
        RES["static_force_%d_vector_N" % index] = " | ".join([str(x) for x in vector])
    RES["static_force_count"] = str(len(FORCE_LOADS))

    for index in range(len(PRESSURE_LOADS)):
        item = PRESSURE_LOADS[index]
        face_ids = [int(x) for x in item["face_ids"]]
        magnitude = float(item["magnitude_Pa"])
        pressure = static.AddPressure()
        pressure.Location = make_selection(face_ids)
        pressure.Magnitude = Quantity(magnitude, "Pa")
        RES["static_pressure_%d_face_ids" % index] = " | ".join([str(x) for x in face_ids])
        RES["static_pressure_%d_magnitude_Pa" % index] = str(magnitude)
    RES["static_pressure_count"] = str(len(PRESSURE_LOADS))


def configure_modal_settings(modal):
    settings = modal.AnalysisSettings
    settings.MaximumModesToFind = int(MAXIMUM_MODES)
    actual = settings.MaximumModesToFind
    RES["maximum_modes_requested"] = str(int(MAXIMUM_MODES))
    RES["maximum_modes_read"] = clean(actual)
    if int(actual) != int(MAXIMUM_MODES):
        raise Exception("MaximumModesToFind verification failed: requested %s got %s" % (MAXIMUM_MODES, actual))


def set_psd_direction(psd):
    member_name = PSD_DIRECTION + "Axis"
    member = getattr(NormalOrientationType, member_name)
    psd.Direction = member
    actual = clean(psd.Direction)
    if actual != member_name:
        raise Exception("PSD direction verification failed: %r != %r" % (actual, member_name))
    RES["psd_direction"] = actual


def set_discrete(variable, quantities):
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
        raise Exception("cannot set variable to Discrete: %r" % (last,))
    variable.DiscreteValues = list(quantities)
    return list(variable.DiscreteValues)


def set_psd_table(level_scale):
    field = DATA["psd"].LoadData
    variables = list(field.Inputs)
    if not variables or field.Output is None:
        raise Exception("PSD LoadData has %d inputs and output=%r" % (len(variables), field.Output))
    frequency_quantities = [Quantity(float(freq), "Hz") for freq in PSD_FREQS_HZ]
    input_values = set_discrete(variables[0], frequency_quantities)
    if len(input_values) != len(PSD_FREQS_HZ):
        raise Exception("PSD frequency readback length %d != requested %d" % (len(input_values), len(PSD_FREQS_HZ)))
    last = None
    used_unit = None
    scale = float(level_scale)
    for unit in PSD_UNIT_CANDIDATES:
        try:
            level_quantities = [Quantity(float(level) * scale, unit) for level in PSD_LEVELS_G2_PER_HZ]
            output_values = set_discrete(field.Output, level_quantities)
            if len(output_values) != len(PSD_LEVELS_G2_PER_HZ):
                raise Exception("PSD level readback length %d != requested %d" % (len(output_values), len(PSD_LEVELS_G2_PER_HZ)))
            used_unit = unit
            last = None
            break
        except Exception as exc:
            last = exc
    if used_unit is None:
        raise Exception("no usable PSD unit; last error: %r" % (last,))
    RES["psd_unit"] = used_unit
    load_text = clean(DATA["psd"].LoadData)
    RES["psd_load_data"] = load_text
    RES["psd_state"] = state_of(DATA["psd"])
    RES["psd_frequency_readback"] = " | ".join([clean(item) for item in input_values])
    RES["psd_output_readback"] = " | ".join([clean(item) for item in output_values])
    return load_text


def configure_psd(rv):
    psd = rv.AddPSDGAcceleration()
    DATA["psd"] = psd
    set_psd_direction(psd)
    set_psd_table(1.0)
    psd.BoundaryCondition = DATA["fixed"]
    try:
        condition_name = clean(psd.BoundaryCondition.Name)
    except Exception:
        condition_name = "?"
    RES["psd_boundary_condition_name"] = condition_name
    RES["psd_boundary_condition_state"] = state_of(psd.BoundaryCondition)
    if state_of(psd) != "FullyDefined":
        raise Exception("PSDGAcceleration state after boundary assignment is %r, expected FullyDefined" % state_of(psd))
    RES["psd_name"] = clean(psd.Name)
    RES["psd_type"] = kind_of(psd)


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


def configure_results(static, rv):
    sol_s = static.Solution
    DATA["static_solution"] = sol_s
    deformation = sol_s.AddTotalDeformation()
    stress = sol_s.AddEquivalentStress()
    reaction = sol_s.AddForceReaction()
    reaction.BoundaryConditionSelection = DATA["static_fixed"]
    DATA["static_deformation"] = deformation
    DATA["static_stress"] = stress
    DATA["static_reaction"] = reaction
    RES["static_deformation_type"] = kind_of(deformation)
    RES["static_stress_type"] = kind_of(stress)
    RES["static_reaction_type"] = kind_of(reaction)

    solution = rv.Solution
    DATA["rv_solution"] = solution
    member_name = PSD_DIRECTION + "Axis"
    if INCLUDE_DIRECTIONAL_DEFORMATION:
        deformation_rv = solution.AddDirectionalDeformation()
        deformation_rv.NormalOrientation = getattr(NormalOrientationType, member_name)
        actual = clean(deformation_rv.NormalOrientation)
        if actual != member_name:
            raise Exception("directional deformation orientation verification failed: %r != %r" % (actual, member_name))
        DATA["directional_deformation"] = deformation_rv
        RES["directional_deformation_type"] = kind_of(deformation_rv)
        RES["directional_deformation_orientation"] = actual
    if INCLUDE_EQUIVALENT_STRESS:
        if hasattr(solution, "AddEquivalentStressPSD"):
            stress_rv = solution.AddEquivalentStressPSD()
        else:
            stress_rv = solution.AddEquivalentStress()
        if stress_rv is None:
            raise Exception("Random Vibration EquivalentStressPSD result creation returned None")
        DATA["equivalent_stress"] = stress_rv
        RES["equivalent_stress_type"] = kind_of(stress_rv)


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
    RES[prefix + "_static_state"] = state_of(DATA["static"])
    RES[prefix + "_static_solution_state"] = state_of(DATA["static"].Solution)
    RES[prefix + "_modal_state"] = state_of(DATA["modal"])
    RES[prefix + "_modal_solution_state"] = state_of(DATA["modal"].Solution)
    RES[prefix + "_rv_state"] = state_of(DATA["rv"])
    RES[prefix + "_rv_solution_state"] = state_of(DATA["rv"].Solution)


def read_static_results():
    require_solved(DATA["static"], "Static")
    require_solved(DATA["static_solution"], "Static.Solution")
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


def read_results(prefix):
    if INCLUDE_DIRECTIONAL_DEFORMATION:
        obj = DATA.get("directional_deformation")
        if obj is None:
            raise Exception("saved DirectionalDeformation result object missing in setup state")
        if kind_of(obj) != "DirectionalDeformation":
            raise Exception("saved result object for directional_deformation has type %r, expected DirectionalDeformation" % (kind_of(obj),))
        require_solved(obj, prefix + " DirectionalDeformation")
        RES[prefix + "_rv_directional_deformation_maximum"] = clean(obj.Maximum)
        RES[prefix + "_rv_directional_deformation_minimum"] = clean(obj.Minimum)
        RES[prefix + "_rv_directional_deformation_state"] = state_of(obj)
    if INCLUDE_EQUIVALENT_STRESS:
        obj = DATA.get("equivalent_stress")
        if obj is None:
            raise Exception("saved EquivalentStressPSD result object missing in setup state")
        if kind_of(obj) != "EquivalentStressPSD":
            raise Exception("saved result object for equivalent_stress has type %r, expected EquivalentStressPSD" % (kind_of(obj),))
        require_solved(obj, prefix + " EquivalentStressPSD")
        RES["equivalent_stress_type"] = kind_of(obj)
        RES[prefix + "_rv_equivalent_stress_maximum"] = clean(obj.Maximum)
        RES[prefix + "_rv_equivalent_stress_minimum"] = clean(obj.Minimum)
        RES[prefix + "_rv_equivalent_stress_state"] = state_of(obj)


def solve_stage(tag, is_scaled):
    scale = LINEARITY_SCALE_FACTOR if is_scaled else 1.0
    RES[tag + "_psd_level_scale"] = str(float(scale))
    RES[tag + "_psd_load_data"] = set_psd_table(scale)
    record_states(tag + "_before_solve")

    started = time.time()
    model.Solve(True)
    driver = "model.Solve(True)"
    if (state_of(DATA["rv"].Solution) != "Solved" or state_of(DATA["modal"].Solution) != "Solved"
            or state_of(DATA["static"].Solution) != "Solved"):
        DATA["static"].Solution.Solve(True)
        DATA["modal"].Solution.Solve(True)
        DATA["rv"].Solution.Solve(True)
        driver = "model.Solve(True)+ordered Solution.Solve(True)"
    RES[tag + "_solve_driver"] = driver
    RES[tag + "_solve_wall_seconds"] = str(round(time.time() - started, 3))

    require_solved(DATA["static"], tag + " Static")
    require_solved(DATA["static"].Solution, tag + " Static.Solution")
    require_solved(DATA["modal"], tag + " Modal")
    require_solved(DATA["modal"].Solution, tag + " Modal.Solution")
    require_solved(DATA["rv"], tag + " RandomVibration")
    require_solved(DATA["rv"].Solution, tag + " RandomVibration.Solution")
    record_states(tag + "_after_solve")

    if is_scaled:
        copy_solver_log(DATA["static"], "solve_out_static.txt")
        copy_solver_log(DATA["modal"], "solve_out_modal.txt")
        copy_solver_log(DATA["rv"], "solve_out_rv_scaled.txt")
    else:
        copy_solver_log(DATA["rv"], "solve_out_rv_baseline.txt")
    read_static_results()
    read_results(tag)


def main():
    global model
    model = ExtAPI.DataModel.Project.Model
    if not MULTI_MATERIAL_MODE:
        _prefer_engineering_data_material(model)
    mlog("----- prestressed modal_random setup start -----")
    RES["schema_version"] = "1.0"
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via project runner"
    RES["chain"] = "static_structural -> prestressed_modal -> random_vibration"
    RES["result_prefix"] = RESULT_PREFIX
    RES["requested_direction"] = PSD_DIRECTION
    RES["requested_psd_frequencies_hz"] = " | ".join([str(float(item)) for item in PSD_FREQS_HZ])
    RES["requested_psd_levels_g2_per_hz"] = " | ".join([str(float(item)) for item in PSD_LEVELS_G2_PER_HZ])
    RES["linearity_scale_factor"] = str(float(LINEARITY_SCALE_FACTOR))
    RES["requested_outputs"] = " | ".join([name for name, enabled in (("directional_deformation", INCLUDE_DIRECTIONAL_DEFORMATION), ("equivalent_stress", INCLUDE_EQUIVALENT_STRESS)) if enabled])
    RES["material_enabled"] = "1" if (MATERIAL_ENABLED or MULTI_MATERIAL_MODE) else "0"
    RES["material_requested_label"] = MATERIAL_LABEL

    static, modal, rv = select_analyses()
    DATA["static"] = static
    DATA["modal"] = modal
    DATA["rv"] = rv
    link_analyses(static, modal, rv)
    configure_geometry(static, modal)
    if MULTI_MATERIAL_MODE:
        configure_multi_materials(model)
    else:
        configure_material(model)
    configure_bolts(model)
    configure_static_loads(static)
    configure_modal_settings(modal)
    configure_psd(rv)
    configure_mesh()
    configure_results(static, rv)
    record_states("initial")

    solve_stage("scaled", True)
    solve_stage("baseline", False)

    RES["static_solver_files_directory"] = clean(static.SolverFilesDirectory)
    RES["modal_solver_files_directory"] = clean(modal.SolverFilesDirectory)
    RES["rv_solver_files_directory"] = clean(rv.SolverFilesDirectory)
    record_states("final")
    if state_of(DATA["static"]) != "Solved" or state_of(DATA["static"].Solution) != "Solved":
        raise Exception("final static state is not Solved")
    if state_of(DATA["modal"]) != "Solved" or state_of(DATA["modal"].Solution) != "Solved":
        raise Exception("final modal state is not Solved")
    if state_of(DATA["rv"]) != "Solved" or state_of(DATA["rv"].Solution) != "Solved":
        raise Exception("final random vibration state is not Solved")
    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- prestressed modal_random setup OK -----")


try:
    main()
    status = "OK"
except Exception as exc:
    try:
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


_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Static -> Prestressed Modal -> Random Vibration readback (IronPython 2.7)."""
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
        raise RuntimeError("no analysis found after update")
    static_analyses = []
    modal_analyses = []
    rv_analyses = []
    for analysis in analyses:
        atype = clean(getattr(analysis, "AnalysisType", ""))
        alower = atype.lower()
        if atype == "Static":
            static_analyses.append(analysis)
        elif alower == "modal":
            modal_analyses.append(analysis)
        elif alower in ("spectrum", "randomvibration", "random_vibration"):
            rv_analyses.append(analysis)
    if len(static_analyses) != 1:
        raise RuntimeError("expected one Static analysis after update, got %d" % len(static_analyses))
    if len(modal_analyses) != 1:
        raise RuntimeError("expected one Modal analysis after update, got %d" % len(modal_analyses))
    if len(rv_analyses) > 1:
        raise RuntimeError("expected at most one Random Vibration analysis after update, got %d" % len(rv_analyses))
    for analysis in static_analyses + modal_analyses + rv_analyses:
        a_state = state_of(analysis)
        s_state = state_of(analysis.Solution)
        if a_state != "Solved" or s_state != "Solved":
            raise RuntimeError("analysis %s state after update is %s/%s, expected Solved/Solved" % (
                clean(analysis.Name), a_state, s_state))
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    OUT["body_count"] = str(len(bodies))
    OUT["body_suppressed"] = " | ".join(["%d:%s" % (index, clean(bodies[index].Suppressed)) for index in range(len(bodies))])
    for analysis in analyses:
        analysis_type = clean(getattr(analysis, "AnalysisType", ""))
        prefix = analysis_type.lower() if analysis_type else kind_of(analysis).lower()
        OUT[prefix + "_analysis_name"] = clean(analysis.Name)
        OUT[prefix + "_analysis_type"] = analysis_type
        OUT[prefix + "_analysis_state"] = state_of(analysis)
        OUT[prefix + "_solution_state"] = state_of(analysis.Solution)
        if prefix in ("spectrum", "randomvibration", "random_vibration"):
            OUT["rv_analysis_state"] = OUT[prefix + "_analysis_state"]
            OUT["rv_solution_state"] = OUT[prefix + "_solution_state"]
        try:
            OUT[prefix + "_solver_files_directory"] = clean(analysis.SolverFilesDirectory)
        except Exception:
            pass
        try:
            settings = analysis.AnalysisSettings
            OUT[prefix + "_maximum_modes_to_find"] = clean(settings.MaximumModesToFind)
        except Exception:
            pass
        for child in analysis.Children:
            child_kind = kind_of(child)
            if child_kind == "InitialCondition":
                OUT[prefix + "_initial_condition_name"] = clean(child.Name)
                for prop in ("ModalEnvironmentPSDIC", "PreStressEnvironmentModalIC"):
                    try:
                        linked = getattr(child, prop)
                        if linked is not None:
                            OUT[prefix + "_initial_condition_" + prop + "_name"] = clean(linked.Name)
                            OUT[prefix + "_initial_condition_" + prop + "_type"] = clean(getattr(linked, "AnalysisType", ""))
                    except Exception:
                        pass
            elif child_kind == "PSDGAcceleration":
                OUT[prefix + "_psd_direction"] = clean(child.Direction)
                OUT[prefix + "_psd_load_data"] = clean(child.LoadData)
                OUT[prefix + "_psd_state"] = state_of(child)
                try:
                    OUT[prefix + "_psd_boundary_condition"] = clean(child.BoundaryCondition.Name)
                except Exception:
                    pass
            elif child_kind == "FixedSupport":
                OUT[prefix + "_fixed_support_state"] = state_of(child)
        for child in analysis.Solution.Children:
            result_kind = kind_of(child)
            if result_kind in ("DirectionalDeformation", "EquivalentStressPSD", "TotalDeformation", "EquivalentStress", "ForceReaction"):
                OUT[prefix + "_result_" + result_kind + "_state"] = state_of(child)
                for attr in ("Maximum", "Minimum", "Total"):
                    try:
                        OUT[prefix + "_result_" + result_kind + "_" + attr.lower()] = clean(getattr(child, attr))
                    except Exception:
                        pass
    static_solution = static_analyses[0].Solution
    static_kinds = {}
    for child in static_solution.Children:
        static_kinds.setdefault(kind_of(child), []).append(child)
    for required_kind in ("TotalDeformation", "EquivalentStress", "ForceReaction"):
        if required_kind not in static_kinds:
            raise RuntimeError("static result %s missing after update" % (required_kind,))
        for child in static_kinds[required_kind]:
            if state_of(child) != "Solved":
                raise RuntimeError("static result %s state after update is %s, expected Solved" % (
                    required_kind, state_of(child)))
    for required_kind in ("TotalDeformation", "EquivalentStress"):
        child = static_kinds[required_kind][0]
        try:
            value = clean(child.Maximum)
        except Exception as exc:
            raise RuntimeError("static result %s Maximum unreadable: %r" % (required_kind, exc))
        if not value:
            raise RuntimeError("static result %s Maximum is empty after update" % (required_kind,))
    if rv_analyses:
        rv_objects = [child for child in rv_analyses[0].Solution.Children
                      if kind_of(child) in ("DirectionalDeformation", "EquivalentStressPSD")]
        if not rv_objects:
            raise RuntimeError("no random vibration result objects after update")
        for child in rv_objects:
            if state_of(child) != "Solved":
                raise RuntimeError("random vibration result %s state after update is %s, expected Solved" % (
                    kind_of(child), state_of(child)))
            try:
                value = clean(child.Maximum)
            except Exception as exc:
                raise RuntimeError("random vibration result %s Maximum unreadable: %r" % (kind_of(child), exc))
            if not value:
                raise RuntimeError("random vibration result %s Maximum is empty after update" % (kind_of(child),))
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
        OUT["error"] = repr(exc)


try:
    main()
    if OUT.get("error") or OUT.get("analysis_error") or OUT.get("materials_error"):
        OUT["readback_status"] = "FAIL"
        if not OUT.get("error"):
            OUT["error"] = OUT.get("analysis_error") or OUT.get("materials_error") or "readback validation failed"
    else:
        OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


def _iron_number(value: float) -> str:
    return repr(float(value))


def render_prestressed_modal_random_setup(
    config: PrestressedModalRandomSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render the ASCII IronPython 2.7 three-analysis setup script."""

    config.validate()
    rv = config.rv
    static = config.static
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
    multi_mode = isinstance(static, MultiMaterialStaticSetup)
    expected_materials: list[dict[str, Any]] = []
    materials_xml = ""
    body_materials: list[list[Any]] = []
    if multi_mode:
        expected_materials = [
            {
                "name": material.name,
                "youngs_modulus_Pa": float(material.youngs_modulus_Pa),
                "poisson_ratio": float(material.poisson_ratio),
                "density_kg_m3": float(material.density_kg_m3),
            }
            for material in static.materials
        ]
        materials_xml = build_matml_library(static.materials)
        canonical_names = {
            material.name.casefold(): material.name for material in static.materials
        }
        body_materials = [
            [int(index), canonical_names[str(name).casefold()]]
            for index, name in static.body_materials
        ]
        material_enabled = False
        material_label = ""
        material_e = 0.0
        material_nu = 0.0
        material_density = 0.0
        material_xml = ""
    else:
        material = rv.material
        assert material is not None
        material_enabled = True
        material_label = material.label
        material_e = material.youngs_modulus_Pa
        material_nu = material.poisson_ratio
        material_density = material.density_kg_m3
        material_xml = material_xml_for_override(material)
    bolt_payload = [
        {
            **bolt.to_payload(),
            "reference_body_index": int(pair[0]),
            "mobile_body_index": int(pair[1]),
        }
        for bolt, pair in zip(static.bolts, static.bolt_body_pairs)
    ]
    bolt_materials_xml = (
        build_matml_library(list(static.bolt_materials))
        if static.bolt_materials
        else ""
    )
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(static.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(static.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": _iron_number(static.element_size_mm),
        "@MAXIMUM_MODES@": str(int(rv.maximum_modes)),
        "@PSD_DIRECTION@": json.dumps(rv.direction),
        "@PSD_FREQS_HZ@": json.dumps([float(p.frequency_hz) for p in rv.psd_points]),
        "@PSD_LEVELS_G2_PER_HZ@": json.dumps([float(p.level_g2_per_hz) for p in rv.psd_points]),
        "@INCLUDE_DIRECTIONAL_DEFORMATION@": (
            "True" if OUTPUT_DIRECTIONAL_DEFORMATION in rv.outputs else "False"
        ),
        "@INCLUDE_EQUIVALENT_STRESS@": (
            "True" if OUTPUT_EQUIVALENT_STRESS in rv.outputs else "False"
        ),
        "@LINEARITY_SCALE_FACTOR@": _iron_number(rv.linearity_scale_factor),
        "@RESULT_PREFIX@": json.dumps(rv.result_prefix),
        "@MATERIAL_ENABLED@": "True" if material_enabled else "False",
        "@MATERIAL_LABEL@": json.dumps(material_label),
        "@MATERIAL_E_PA@": _iron_number(material_e),
        "@MATERIAL_NU@": _iron_number(material_nu),
        "@MATERIAL_DENSITY@": _iron_number(material_density),
        "@MATERIAL_XML@": json.dumps(material_xml),
        "@MULTI_MATERIAL_MODE@": "True" if multi_mode else "False",
        "@MULTI_MATERIALS_XML@": json.dumps(materials_xml),
        "@EXPECTED_MATERIALS@": json.dumps(expected_materials),
        "@BODY_MATERIALS@": json.dumps(body_materials),
        "@BOLT_COUNT@": str(len(bolt_payload)),
        "@BOLTS_JSON@": json.dumps(json.dumps(bolt_payload)),
        "@BOLT_MATERIALS_XML@": json.dumps(bolt_materials_xml),
        "@GRAVITY_ENABLED@": "True" if static.gravity is not None else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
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
        raise RuntimeError(f"生成的预应力链路 setup 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的预应力链路 setup 不是 ASCII")
    return script


def render_prestressed_modal_random_readback() -> str:
    script = _READBACK_TEMPLATE
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的预应力链路 readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的预应力链路 readback 不是 ASCII")
    return script
