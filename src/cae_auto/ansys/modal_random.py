"""Project-owned Modal -> Random Vibration Mechanical scripts.

The project's serialized Workbench runner owns the ANSYS launch and project
creation.  This module supplies only the Mechanical-side setup/readback code
for a fresh project created from the ``Random Vibration`` template.

The template contains a single Spectrum (random vibration) analysis.  In the
Mechanical model this module adds the upstream Modal analysis with
``Model.AddModalAnalysis()`` and links it through
``InitialCondition.ModalEnvironmentPSDIC``.  That produces the same two
linked analyses in one shared Mechanical Model that the earlier separate
Workbench-system experiment used, while keeping every launch behind
``run_workbench_mechanical_batch`` and its single-host ``SolverLease``.

The generated setup script solves twice: once with every PSD ordinate
multiplied by ``linearity_scale_factor`` and once at the requested level.
The final project state is the requested level.  Solver logs from both solves
are copied into the run directory before ANSYS can overwrite them.

``material`` is optional and backward compatible: when omitted the imported
model-default material is used, exactly as in the earlier benchmark.  When a
``SingleMaterialOverride`` is supplied the single pre-existing Engineering
Data material is edited in place and verified through ``GetAsDictionary()``
before the mesh and solve, matching the verified static-structural override.
"""

from __future__ import annotations

from cae_auto.engineering_data import material_xml_for_override

import json
import math
import re
from dataclasses import dataclass

from .mechanical_static import SingleMaterialOverride
from .mesh_script import MeshOptions, render_mesh_block


OUTPUT_DIRECTIONAL_DEFORMATION = "directional_deformation"
OUTPUT_EQUIVALENT_STRESS = "equivalent_stress"
ALLOWED_OUTPUTS = (OUTPUT_DIRECTIONAL_DEFORMATION, OUTPUT_EQUIVALENT_STRESS)


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class PSDPoint:
    """One acceleration PSD table row in g^2/Hz at frequency in Hz."""

    frequency_hz: float
    level_g2_per_hz: float

    def __post_init__(self) -> None:
        if not _is_finite_number(self.frequency_hz) or float(self.frequency_hz) <= 0.0:
            raise ValueError(
                f"PSDPoint.frequency_hz 必须是有限正数，实际为 {self.frequency_hz!r}"
            )
        if not _is_finite_number(self.level_g2_per_hz) or float(self.level_g2_per_hz) <= 0.0:
            raise ValueError(
                "PSDPoint.level_g2_per_hz 必须是有限正数（g^2/Hz），"
                f"实际为 {self.level_g2_per_hz!r}"
            )


@dataclass(frozen=True)
class ModalRandomSetup:
    """Explicit inputs for one Modal -> Random Vibration benchmark setup.

    ``outputs`` is a tuple containing one or both of
    ``directional_deformation`` and ``equivalent_stress``.  Directional
    deformation is read along the base-excitation direction.  The random
    vibration damping currently comes from the fresh Mechanical template
    (observed as 1 % in the solver input) rather than from a user input here.
    ``material`` optionally overrides the single imported model-default
    material in place; it does not change damping or any other template value.
    """

    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    psd_points: tuple[PSDPoint, ...]
    direction: str
    element_size_mm: float
    outputs: tuple[str, ...] = (
        OUTPUT_DIRECTIONAL_DEFORMATION,
        OUTPUT_EQUIVALENT_STRESS,
    )
    maximum_modes: int = 6
    linearity_scale_factor: float = 4.0
    result_prefix: str = "modal_rv"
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

        if not isinstance(self.psd_points, tuple) or len(self.psd_points) < 2:
            raise ValueError("psd_points 必须是至少含 2 个 PSDPoint 的 tuple")
        if any(not isinstance(point, PSDPoint) for point in self.psd_points):
            raise ValueError("psd_points 的每个元素都必须是 PSDPoint")
        for previous, current in zip(self.psd_points, self.psd_points[1:]):
            if current.frequency_hz <= previous.frequency_hz:
                raise ValueError(
                    "psd_points 频率必须严格递增："
                    f"{previous.frequency_hz!r} -> {current.frequency_hz!r}"
                )

        if self.direction not in ("X", "Y", "Z"):
            raise ValueError(f"direction 必须是 X/Y/Z 之一，实际为 {self.direction!r}")
        if not _is_finite_number(self.element_size_mm) or float(self.element_size_mm) <= 0.0:
            raise ValueError(f"element_size_mm 必须是有限正数，实际为 {self.element_size_mm!r}")
        if not _is_int(self.maximum_modes) or self.maximum_modes <= 0:
            raise ValueError(f"maximum_modes 必须是正整数，实际为 {self.maximum_modes!r}")
        if (
            not _is_finite_number(self.linearity_scale_factor)
            or float(self.linearity_scale_factor) <= 1.0
        ):
            raise ValueError(
                "linearity_scale_factor 必须是大于 1 的有限数，"
                f"实际为 {self.linearity_scale_factor!r}"
            )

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


_SETUP_TEMPLATE = r'''"""CAE-AUTO generated Modal -> Random Vibration Mechanical setup (IronPython 2.7)."""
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
    if abs(after["density_kg_m3"] - float(MATERIAL_DENSITY)) > 1e-9 * max(
        1.0, abs(float(MATERIAL_DENSITY))
    ):
        raise Exception(
            "density verification failed: %r vs %r"
            % (after["density_kg_m3"], MATERIAL_DENSITY)
        )
    if abs(after["youngs_modulus_Pa"] - float(MATERIAL_E_PA)) > 1e-9 * max(
        1.0, abs(float(MATERIAL_E_PA))
    ):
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
    spectra = [
        item for item in before
        if clean(getattr(item, "AnalysisType", "")) == "Spectrum"
    ]
    if len(spectra) != 1:
        raise Exception(
            "expected exactly one Spectrum analysis from the Random Vibration template, got %d"
            % len(spectra)
        )
    rv = spectra[0]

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
    RES["rv_name"] = clean(rv.Name)
    RES["rv_analysis_type"] = clean(getattr(rv, "AnalysisType", ""))
    return modal, rv


def link_modal_to_rv(modal, rv):
    conditions = [
        child for child in rv.Children if kind_of(child) == "InitialCondition"
    ]
    if len(conditions) != 1:
        raise Exception(
            "expected exactly one random-vibration InitialCondition, got %d"
            % len(conditions)
        )
    condition = conditions[0]
    before = None
    try:
        before = condition.ModalEnvironmentPSDIC
    except Exception as exc:
        raise Exception("cannot read ModalEnvironmentPSDIC: %r" % (exc,))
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
        condition.ModalEnvironmentPSDIC = modal
        RES["initial_condition_link_mode"] = "set ModalEnvironmentPSDIC"

    linked = condition.ModalEnvironmentPSDIC
    if linked is None:
        raise Exception("InitialCondition.ModalEnvironmentPSDIC is still None after linking")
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
        raise Exception(
            "PSD LoadData has %d inputs and output=%r"
            % (len(variables), field.Output)
        )
    frequency_quantities = [Quantity(float(freq), "Hz") for freq in PSD_FREQS_HZ]
    input_values = set_discrete(variables[0], frequency_quantities)
    if len(input_values) != len(PSD_FREQS_HZ):
        raise Exception(
            "PSD frequency readback length %d != requested %d"
            % (len(input_values), len(PSD_FREQS_HZ))
        )

    last = None
    used_unit = None
    scale = float(level_scale)
    for unit in PSD_UNIT_CANDIDATES:
        try:
            level_quantities = [
                Quantity(float(level) * scale, unit) for level in PSD_LEVELS_G2_PER_HZ
            ]
            output_values = set_discrete(field.Output, level_quantities)
            if len(output_values) != len(PSD_LEVELS_G2_PER_HZ):
                raise Exception(
                    "PSD level readback length %d != requested %d"
                    % (len(output_values), len(PSD_LEVELS_G2_PER_HZ))
                )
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
        raise Exception(
            "PSDGAcceleration state after boundary assignment is %r, expected FullyDefined"
            % state_of(psd)
        )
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
    for name in (
        "NumberOfNodes",
        "NumberOfElements",
        "NodeCount",
        "ElementCount",
    ):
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


def configure_results(rv):
    solution = rv.Solution
    DATA["rv_solution"] = solution
    member_name = PSD_DIRECTION + "Axis"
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
        if hasattr(solution, "AddEquivalentStressPSD"):
            stress = solution.AddEquivalentStressPSD()
        else:
            stress = solution.AddEquivalentStress()
        if stress is None:
            raise Exception("Random Vibration EquivalentStressPSD result creation returned None")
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
    RES[prefix + "_rv_state"] = state_of(DATA["rv"])
    RES[prefix + "_rv_solution_state"] = state_of(DATA["rv"].Solution)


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
    RES[tag + "_rv_solution_state_after_model_solve"] = state_of(DATA["rv"].Solution)
    if state_of(DATA["rv"].Solution) != "Solved":
        DATA["rv"].Solution.Solve(True)
        driver = "model.Solve(True)+rv.Solution.Solve(True)"
    RES[tag + "_solve_driver"] = driver
    RES[tag + "_solve_wall_seconds"] = str(round(time.time() - started, 3))

    require_solved(DATA["modal"].Solution, tag + " Modal.Solution")
    require_solved(DATA["rv"].Solution, tag + " RandomVibration.Solution")
    if state_of(DATA["modal"]) != "Solved":
        raise Exception(tag + " Modal analysis state is " + state_of(DATA["modal"]))
    if state_of(DATA["rv"]) != "Solved":
        raise Exception(tag + " Random Vibration analysis state is " + state_of(DATA["rv"]))
    record_states(tag + "_after_solve")

    if is_scaled:
        copy_solver_log(DATA["modal"], "solve_out_modal.txt")
        copy_solver_log(DATA["rv"], "solve_out_rv_scaled.txt")
    else:
        copy_solver_log(DATA["rv"], "solve_out_rv_baseline.txt")
    read_results(tag)


def main():
    global model
    model = ExtAPI.DataModel.Project.Model
    _prefer_engineering_data_material(model)
    mlog("----- modal_random setup start -----")
    RES["schema_version"] = "1.0"
    RES["solver_transport"] = "ANSYS Workbench/Mechanical via project runner"
    RES["result_prefix"] = RESULT_PREFIX
    RES["requested_direction"] = PSD_DIRECTION
    RES["requested_psd_frequencies_hz"] = " | ".join(
        [str(float(item)) for item in PSD_FREQS_HZ]
    )
    RES["requested_psd_levels_g2_per_hz"] = " | ".join(
        [str(float(item)) for item in PSD_LEVELS_G2_PER_HZ]
    )
    RES["linearity_scale_factor"] = str(float(LINEARITY_SCALE_FACTOR))
    RES["requested_outputs"] = " | ".join(
        [name for name, enabled in (
            ("directional_deformation", INCLUDE_DIRECTIONAL_DEFORMATION),
            ("equivalent_stress", INCLUDE_EQUIVALENT_STRESS),
        ) if enabled]
    )
    RES["material_enabled"] = "1" if MATERIAL_ENABLED else "0"
    RES["material_requested_label"] = MATERIAL_LABEL

    modal, rv = select_analyses()
    DATA["modal"] = modal
    DATA["rv"] = rv
    link_modal_to_rv(modal, rv)
    configure_geometry(modal)
    configure_material(model)
    configure_modal_settings(modal)
    configure_psd(rv)
    configure_mesh()
    configure_results(rv)
    record_states("initial")

    solve_stage("scaled", True)
    solve_stage("baseline", False)

    RES["modal_solver_files_directory"] = clean(modal.SolverFilesDirectory)
    RES["rv_solver_files_directory"] = clean(rv.SolverFilesDirectory)
    record_states("final")
    if state_of(DATA["rv"]) != "Solved" or state_of(DATA["rv"].Solution) != "Solved":
        raise Exception("final random vibration state is not Solved")
    if state_of(DATA["modal"]) != "Solved" or state_of(DATA["modal"].Solution) != "Solved":
        raise Exception("final modal state is not Solved")
    RES["setup_complete"] = "1"
    RES["readback_status"] = "OK"
    write_json("results.json", RES)
    mlog("----- modal_random setup OK -----")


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


_READBACK_TEMPLATE = r'''"""CAE-AUTO generated Modal -> Random Vibration readback (IronPython 2.7)."""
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
    rv_count = 0
    result_checks = {}
    for analysis in analyses:
        analysis_type = clean(getattr(analysis, "AnalysisType", ""))
        prefix = analysis_type.lower() if analysis_type else kind_of(analysis).lower()
        if analysis_type == "Modal":
            modal_count += 1
        elif prefix in ("spectrum", "randomvibration", "random_vibration"):
            rv_count += 1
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
            OUT[prefix + "_maximum_modes_to_find"] = clean(
                settings.MaximumModesToFind
            )
        except Exception:
            pass
        for child in analysis.Children:
            child_kind = kind_of(child)
            if child_kind == "InitialCondition":
                OUT[prefix + "_initial_condition_name"] = clean(child.Name)
                try:
                    linked = child.ModalEnvironmentPSDIC
                    if linked is not None:
                        OUT[prefix + "_initial_condition_link_name"] = clean(linked.Name)
                        OUT[prefix + "_initial_condition_link_type"] = clean(
                            getattr(linked, "AnalysisType", "")
                        )
                except Exception:
                    pass
            elif child_kind == "PSDGAcceleration":
                OUT[prefix + "_psd_direction"] = clean(child.Direction)
                OUT[prefix + "_psd_load_data"] = clean(child.LoadData)
                OUT[prefix + "_psd_state"] = state_of(child)
                try:
                    OUT[prefix + "_psd_boundary_condition"] = clean(
                        child.BoundaryCondition.Name
                    )
                except Exception:
                    pass
            elif child_kind == "FixedSupport":
                OUT[prefix + "_fixed_support_state"] = state_of(child)
        for child in analysis.Solution.Children:
            result_kind = kind_of(child)
            if result_kind in ("DirectionalDeformation", "EquivalentStressPSD"):
                result_checks.setdefault(prefix, []).append({
                    "kind": result_kind,
                    "state": state_of(child),
                    "maximum": clean(getattr(child, "Maximum", "")),
                    "minimum": clean(getattr(child, "Minimum", "")),
                })
                OUT[prefix + "_result_" + result_kind + "_state"] = state_of(child)
                try:
                    OUT[prefix + "_result_" + result_kind + "_maximum"] = clean(
                        child.Maximum
                    )
                except Exception:
                    pass
                try:
                    OUT[prefix + "_result_" + result_kind + "_minimum"] = clean(
                        child.Minimum
                    )
                except Exception:
                    pass
    if modal_count != 1:
        raise Exception("expected one Modal analysis after update, got %d" % modal_count)
    if rv_count != 1:
        raise Exception("expected one Random Vibration analysis after update, got %d" % rv_count)
    if OUT.get("modal_analysis_state") != "Solved" or OUT.get("modal_solution_state") != "Solved":
        raise Exception("modal state after update is %r/%r, expected Solved/Solved" % (
            OUT.get("modal_analysis_state"), OUT.get("modal_solution_state")))
    rv_prefix = None
    for key in result_checks.keys():
        if key in ("spectrum", "randomvibration", "random_vibration"):
            rv_prefix = key
    if rv_prefix is None:
        for analysis in analyses:
            analysis_type = clean(getattr(analysis, "AnalysisType", ""))
            candidate = analysis_type.lower() if analysis_type else kind_of(analysis).lower()
            if candidate in ("spectrum", "randomvibration", "random_vibration"):
                rv_prefix = candidate
                break
    if rv_prefix is None:
        raise Exception("Random Vibration analysis prefix not found after update")
    if OUT.get(rv_prefix + "_analysis_state") != "Solved" or OUT.get(rv_prefix + "_solution_state") != "Solved":
        raise Exception("random vibration state after update is %r/%r, expected Solved/Solved" % (
            OUT.get(rv_prefix + "_analysis_state"), OUT.get(rv_prefix + "_solution_state")))
    rv_results = result_checks.get(rv_prefix, [])
    OUT["rv_result_count"] = str(len(rv_results))
    if not rv_results:
        raise Exception("no random vibration result objects after update")
    for row in rv_results:
        if row["state"] != "Solved":
            raise Exception("random vibration result %s state after update is %r, expected Solved" % (
                row["kind"], row["state"]))
        for field in ("maximum", "minimum"):
            value = clean(row.get(field, ""))
            if not value or value.startswith("ERR"):
                raise Exception("random vibration result %s %s is empty or unreadable after update" % (
                    row["kind"], field))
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
        OUT["materials_json"] = json.dumps(
            records, ensure_ascii=True, sort_keys=True
        )
        OUT["material_count"] = str(len(records))
    except Exception as exc:
        OUT["materials_error"] = repr(exc)
        OUT["error"] = repr(exc)


try:
    main()
    if OUT.get("error") or OUT.get("analysis_error") or OUT.get("materials_error"):
        OUT["readback_status"] = "FAIL"
    else:
        OUT["readback_status"] = "OK"
except Exception as exc:
    OUT["readback_status"] = "FAIL"
    OUT["error"] = repr(exc)

write_json("results_after_update.json", OUT)
'''


def _iron_number(value: float) -> str:
    return repr(float(value))


def render_modal_random_setup(
    config: ModalRandomSetup, *, mesh_options: MeshOptions | None = None
) -> str:
    """Render an ASCII IronPython 2.7 Mechanical setup script."""

    config.validate()
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@ELEMENT_SIZE_MM@": _iron_number(config.element_size_mm),
        "@MAXIMUM_MODES@": str(int(config.maximum_modes)),
        "@PSD_DIRECTION@": json.dumps(config.direction),
        "@PSD_FREQS_HZ@": json.dumps(
            [float(point.frequency_hz) for point in config.psd_points]
        ),
        "@PSD_LEVELS_G2_PER_HZ@": json.dumps(
            [float(point.level_g2_per_hz) for point in config.psd_points]
        ),
        "@INCLUDE_DIRECTIONAL_DEFORMATION@": (
            "True" if OUTPUT_DIRECTIONAL_DEFORMATION in config.outputs else "False"
        ),
        "@INCLUDE_EQUIVALENT_STRESS@": (
            "True" if OUTPUT_EQUIVALENT_STRESS in config.outputs else "False"
        ),
        "@LINEARITY_SCALE_FACTOR@": _iron_number(config.linearity_scale_factor),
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
    allowed_leftover = ["@ROUND_DIR@"]
    unexpected = [token for token in leftover if token not in allowed_leftover]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical setup 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical setup 不是 ASCII")
    return script


def render_modal_random_readback() -> str:
    """Render the ASCII IronPython 2.7 readback script."""

    script = _READBACK_TEMPLATE
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical readback 不是 ASCII")
    return script


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?"


def _extract_frequency_table(
    solve_out: str, marker: str, label: str
) -> tuple[float, ...]:
    if not isinstance(solve_out, str):
        raise TypeError("solve_out 必须是 str")
    lines = solve_out.splitlines()
    for index, line in enumerate(lines):
        if marker not in line:
            continue
        cursor = index + 1
        while cursor < len(lines) and not re.search(r"\bMODE\s+FREQUENCY\b", lines[cursor]):
            if (
                cursor > index + 1
                and lines[cursor].strip()
                and "FREQUENCY" in lines[cursor]
            ):
                break
            cursor += 1
        if cursor >= len(lines) or "MODE" not in lines[cursor]:
            continue
        cursor += 1
        values: list[float] = []
        while cursor < len(lines):
            text = lines[cursor].strip()
            cursor += 1
            if not text:
                if values:
                    break
                continue
            match = re.fullmatch(rf"(\d+)\s+({_NUMBER})", text)
            if match is None:
                break
            values.append(float(match.group(2)))
        if values:
            return tuple(values)
    raise ValueError(f"solve.out 中未找到可解析的 {label} 频率表")


def extract_modal_frequencies(solve_out: str) -> tuple[float, ...]:
    """Extract the modal solver's FREQUENCIES FROM table (Hz) from solve.out."""

    return _extract_frequency_table(
        solve_out, "*** FREQUENCIES FROM", "modal FREQUENCIES FROM"
    )


def extract_rv_frequencies(solve_out: str) -> tuple[float, ...]:
    """Extract the random-vibration log's modes used by the PSD solve (Hz)."""

    return _extract_frequency_table(
        solve_out,
        "FREQUENCIES USED FOR RANDOM VIBRATION SOLUTION",
        "random-vibration FREQUENCIES USED",
    )


def extract_psd_values(solve_out: str) -> tuple[float, ...]:
    """Extract all numeric entries from PSDVAL rows in solve.out."""

    if not isinstance(solve_out, str):
        raise TypeError("solve_out 必须是 str")
    values: list[float] = []
    for line in solve_out.splitlines():
        match = re.match(r"^\s*PSDVAL\s*=\s*(.+?)\s*$", line)
        if match is None:
            continue
        tokens = match.group(1).split()
        for token in tokens:
            if re.fullmatch(_NUMBER, token) is None:
                raise ValueError(f"PSDVAL 行含非数值 token: {token!r} in {line!r}")
            values.append(float(token))
    if not values:
        raise ValueError("solve.out 中未找到 PSDVAL 数据行")
    return tuple(values)


def parse_quantity_string(text: str) -> tuple[float, str]:
    """Parse a Mechanical Quantity rendered like ``4.8E-06 [m]``."""

    if not isinstance(text, str):
        raise TypeError("quantity text 必须是 str")
    match = re.fullmatch(rf"\s*({_NUMBER})\s*\[([^\]]+)\]\s*", text)
    if match is None:
        raise ValueError(f"无法解析带单位的 Mechanical 量: {text!r}")
    value = float(match.group(1))
    if not math.isfinite(value):
        raise ValueError(f"Mechanical 量不是有限数: {text!r}")
    return value, match.group(2).strip()
