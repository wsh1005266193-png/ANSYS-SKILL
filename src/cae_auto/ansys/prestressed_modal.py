"""Static -> pre-stressed Modal chain (v0.7.0, single-chain dynamics building block)."""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import re
from dataclasses import dataclass

from .mechanical_static_loads import MechanicalStaticLoadsSetup
from .mesh_script import MeshOptions, render_mesh_block
from .templates.template_engine import expand_snippets


@dataclass(frozen=True)
class PrestressedModalSetup:
    """Static Structural prestress feeding a pre-stressed Modal analysis."""

    static: MechanicalStaticLoadsSetup
    maximum_modes: int = 6
    result_prefix: str = "prestressed_modal"

    def validate(self) -> None:
        self.static.validate()
        if self.static.material is None:
            raise ValueError("static→modal 链要求显式单材料覆盖（E/nu/rho）")
        if isinstance(self.maximum_modes, bool) or not isinstance(self.maximum_modes, int) or self.maximum_modes <= 0:
            raise ValueError(f"maximum_modes 必须是正整数，实际为 {self.maximum_modes!r}")
        if not self.result_prefix or not self.result_prefix.isascii():
            raise ValueError("result_prefix 必须是非空 ASCII 字符串")


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Static -> Prestressed Modal setup (IronPython 2.7)."""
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
RESULT_PREFIX = @RESULT_PREFIX@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_LABEL = @MATERIAL_LABEL@
MATERIAL_E_PA = @MATERIAL_E_PA@
MATERIAL_NU = @MATERIAL_NU@
MATERIAL_DENSITY = @MATERIAL_DENSITY@

MATERIAL_XML = @MATERIAL_XML@


@SNIPPET_PREFER_ENGINEERING_DATA_MATERIAL@GRAVITY_ENABLED = @GRAVITY_ENABLED@
GRAVITY_ACCEL_VECTOR_M_S2 = @GRAVITY_ACCEL_VECTOR_M_S2@
FORCE_LOADS = @FORCE_LOADS@
PRESSURE_LOADS = @PRESSURE_LOADS@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")
MLOG_PATH = os.path.join(RD, "mech_log.txt")

RES = {}
DATA = {}


@SNIPPET_CLEAN@

@SNIPPET_KIND_OF@

@SNIPPET_STATE_OF_ATTR@

@SNIPPET_WRITE_TEXT_CLEAN@

@SNIPPET_WRITE_JSON_COMPACT@

@SNIPPET_MLOG_BINARY@

@SNIPPET_REQUIRE_SOLVED_STATE@

@SNIPPET_MATERIAL_STATE@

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
    factors = {"m": 1000.0, "mm": 1.0, "cm": 10.0, "um": 0.001, "micron": 0.001, "in": 25.4, "ft": 304.8}
    if unit not in factors:
        raise Exception("unsupported mesh.ElementSize unit %r in %r" % (unit, text))
    return value * factors[unit]


@SNIPPET_CONFIGURE_MATERIAL@

@SNIPPET_ALL_ANALYSES@

@SNIPPET_FIND_IC@

def select_analyses():
    before = all_analyses()
    RES["analysis_names_before_creation"] = " | ".join([clean(item.Name) for item in before])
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
    if len(after) != 2:
        raise Exception("expected exactly Static+Modal analyses, got %d" % len(after))
    if clean(getattr(static, "AnalysisType", "")) != "Static":
        raise Exception("static analysis type mismatch: %r" % clean(getattr(static, "AnalysisType", "")))
    if clean(getattr(modal, "AnalysisType", "")) != "Modal":
        raise Exception("modal analysis type mismatch: %r" % clean(getattr(modal, "AnalysisType", "")))
    RES["static_name"] = clean(static.Name)
    RES["modal_name"] = clean(modal.Name)
    return static, modal


def link_prestress(static, modal):
    modal_ic = find_ic(modal)
    if modal_ic is None:
        raise Exception("modal analysis has no InitialCondition child for prestress")
    RES["prestress_ic_name_before"] = clean(modal_ic.Name)
    existing = modal_ic.PreStressEnvironmentModalIC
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


@SNIPPET_MAKE_SELECTION_GEOMETRY_INLINE@

def configure_geometry(static):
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
    RES["static_fixed_face_ids"] = " | ".join([str(item) for item in FIXED_FACE_IDS])
    RES["static_fixed_support_state"] = static_fixed_state
    RES["fixed_support_owner"] = "static_structural"


@SNIPPET_SET_FIELD_COMPONENTS@

def configure_static_loads(static):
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


@SNIPPET_CONFIGURE_MODAL_SETTINGS@

def configure_mesh():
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
        raise Exception("mesh.ElementSize readback mismatch: requested %r mm got %r mm (raw=%r)" % (requested, actual, raw))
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


def configure_results(static):
    sol = static.Solution
    DATA["static_solution"] = sol
    deformation = sol.AddTotalDeformation()
    stress = sol.AddEquivalentStress()
    reaction = sol.AddForceReaction()
    reaction.BoundaryConditionSelection = DATA["static_fixed"]
    DATA["static_deformation"] = deformation
    DATA["static_stress"] = stress
    DATA["static_reaction"] = reaction
    RES["static_deformation_type"] = kind_of(deformation)
    RES["static_stress_type"] = kind_of(stress)
    RES["static_reaction_type"] = kind_of(reaction)


@SNIPPET_COPY_SOLVER_LOG@

def record_states(prefix):
    RES[prefix + "_static_state"] = state_of(DATA["static"])
    RES[prefix + "_static_solution_state"] = state_of(DATA["static"].Solution)
    RES[prefix + "_modal_state"] = state_of(DATA["modal"])
    RES[prefix + "_modal_solution_state"] = state_of(DATA["modal"].Solution)


def main():
    global model
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    mlog("----- prestressed modal setup start -----")
    RES["schema_version"] = "1.0"
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via project runner"
    RES["chain"] = "static_structural -> prestressed_modal"
    RES["result_prefix"] = RESULT_PREFIX
    RES["material_enabled"] = "1" if MATERIAL_ENABLED else "0"
    RES["material_requested_label"] = MATERIAL_LABEL

    static, modal = select_analyses()
    DATA["static"] = static
    DATA["modal"] = modal
    link_prestress(static, modal)
    configure_geometry(static)
    configure_material(model)
    configure_static_loads(static)
    configure_modal_settings(modal)
    configure_mesh()
    configure_results(static)
    record_states("initial")

    started = time.time()
    model.Solve(True)
    driver = "model.Solve(True)"
    if state_of(DATA["static"].Solution) != "Solved" or state_of(DATA["modal"].Solution) != "Solved":
        DATA["static"].Solution.Solve(True)
        DATA["modal"].Solution.Solve(True)
        driver = "model.Solve(True)+ordered Solution.Solve(True)"
    RES["solve_driver"] = driver
    RES["solve_wall_seconds"] = str(round(time.time() - started, 3))

    require_solved(DATA["static"], "Static")
    require_solved(DATA["static"].Solution, "Static.Solution")
    require_solved(DATA["modal"], "Modal")
    require_solved(DATA["modal"].Solution, "Modal.Solution")
    record_states("final")

    copy_solver_log(DATA["static"], "solve_out_static.txt")
    copy_solver_log(DATA["modal"], "solve_out_modal.txt")

    deformation = DATA["static_deformation"]
    stress = DATA["static_stress"]
    reaction = DATA["static_reaction"]
    require_solved(deformation, "Static TotalDeformation")
    require_solved(stress, "Static EquivalentStress")
    require_solved(reaction, "Static ForceReaction")
    RES["static_total_deformation_maximum"] = clean(deformation.Maximum)
    RES["static_total_deformation_minimum"] = clean(deformation.Minimum)
    RES["static_equivalent_stress_maximum"] = clean(stress.Maximum)
    RES["static_equivalent_stress_minimum"] = clean(stress.Minimum)
    for attr in ("Total", "XAxis", "YAxis", "ZAxis"):
        try:
            RES["static_reaction_" + attr.lower()] = clean(getattr(reaction, attr))
        except Exception as exc:
            RES["static_reaction_" + attr.lower()] = "ERR " + repr(exc)
    RES["modal_frequencies_note"] = "frequencies extracted from solve_out_modal.txt by pipeline"
    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- prestressed modal setup OK -----")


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


def render_prestressed_modal_setup(
    config: PrestressedModalSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render the ASCII IronPython 2.7 Static -> prestressed Modal setup script."""

    config.validate()
    static = config.static
    material = static.material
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
        "@ACTIVE_BODY_INDICES@": json.dumps(list(static.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(static.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": repr(float(static.element_size_mm)),
        "@MAXIMUM_MODES@": str(int(config.maximum_modes)),
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MATERIAL_ENABLED@": "True",
        "@MATERIAL_LABEL@": json.dumps(material.label),
        "@MATERIAL_E_PA@": repr(float(material.youngs_modulus_Pa)),
        "@MATERIAL_NU@": repr(float(material.poisson_ratio)),
        "@MATERIAL_DENSITY@": repr(float(material.density_kg_m3)),
        "@MATERIAL_XML@": json.dumps(material_xml_for_override(material)),
        "@GRAVITY_ENABLED@": "True" if static.gravity is not None else "False",
        "@GRAVITY_ACCEL_VECTOR_M_S2@": json.dumps(gravity_vector),
        "@FORCE_LOADS@": json.dumps(force_payload),
        "@PRESSURE_LOADS@": json.dumps(pressure_payload),
        "@MESH_GENERATE_BLOCK@": render_mesh_block(
            mesh_options, indent="    ", result_var="result"
        ),
    }
    script = expand_snippets(_SETUP_TEMPLATE)
    for token, value in replacements.items():
        script = script.replace(token, value)
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的预应力模态 setup 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的预应力模态 setup 不是 ASCII")
    return script
