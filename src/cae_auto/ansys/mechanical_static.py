"""Generate an IronPython 2.7 Mechanical static-structural setup script.

Current verified scope is intentionally narrow: linear elastic model-default
material, one or more active bodies, fixed faces by persistent face ID, nodal
force components on faces, automatic mesh at a specified element size, and
total deformation / equivalent stress / reaction force outputs.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass


@dataclass(frozen=True)
class SingleMaterialOverride:
    """Override the sole active material in a fresh Mechanical model.

    Active scope: every body shares the imported model-default material. The
    override edits that existing Engineering Data material in place (naming a
    duplicate was observed to mutate both wrappers in this third-party v252
    build), so multi-material assignment is deliberately rejected for now.
    """

    label: str
    youngs_modulus_Pa: float
    poisson_ratio: float
    density_kg_m3: float

    def validate(self) -> None:
        if not self.label or not self.label.isascii() or len(self.label) > 64:
            raise ValueError("material.label 必须是 1-64 字符 ASCII 标签")
        for name, value in (
            ("youngs_modulus_Pa", self.youngs_modulus_Pa),
            ("poisson_ratio", self.poisson_ratio),
            ("density_kg_m3", self.density_kg_m3),
        ):
            if not math.isfinite(value):
                raise ValueError(f"material.{name} 必须是有限数")
        if self.youngs_modulus_Pa <= 0:
            raise ValueError("material.youngs_modulus_Pa 必须大于 0")
        if not (-1 < self.poisson_ratio < 0.5):
            raise ValueError("material.poisson_ratio 必须在 (-1, 0.5)")
        if self.density_kg_m3 <= 0:
            raise ValueError("material.density_kg_m3 必须大于 0")


@dataclass(frozen=True)
class MechanicalStaticSetup:
    active_body_indices: tuple[int, ...]
    fixed_face_ids: tuple[int, ...]
    force_face_ids: tuple[int, ...]
    force_vector_N: tuple[float, float, float]
    element_size_mm: float
    suppress_inactive_bodies: bool = True
    result_prefix: str = "static"
    material: SingleMaterialOverride | None = None

    def validate(self) -> None:
        if not self.active_body_indices or any(i < 0 for i in self.active_body_indices):
            raise ValueError("active_body_indices 必须是非空非负整数")
        if len(set(self.active_body_indices)) != len(self.active_body_indices):
            raise ValueError("active_body_indices 不能重复")
        if not self.fixed_face_ids or any(i < 0 for i in self.fixed_face_ids):
            raise ValueError("fixed_face_ids 必须非空且为非负整数")
        if not self.force_face_ids or any(i < 0 for i in self.force_face_ids):
            raise ValueError("force_face_ids 必须非空且为非负整数")
        if len(self.force_vector_N) != 3 or not all(math.isfinite(v) for v in self.force_vector_N):
            raise ValueError("force_vector_N 必须是 3 个有限数")
        if all(v == 0 for v in self.force_vector_N):
            raise ValueError("force_vector_N 不能是零向量")
        if not math.isfinite(self.element_size_mm) or self.element_size_mm <= 0:
            raise ValueError("element_size_mm 必须是有限正数")
        if self.material is not None:
            self.material.validate()


_TEMPLATE = r'''"""CAE-AUTO generated Mechanical static setup (IronPython 2.7)."""
import json
import math
import os
import time
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
ACTIVE_BODY_INDICES = @ACTIVE_BODY_INDICES@
FIXED_FACE_IDS = @FIXED_FACE_IDS@
FORCE_FACE_IDS = @FORCE_FACE_IDS@
FORCE_VECTOR_N = @FORCE_VECTOR_N@
ELEMENT_SIZE_MM = @ELEMENT_SIZE_MM@
SUPPRESS_INACTIVE = @SUPPRESS_INACTIVE@
RESULT_PREFIX = @RESULT_PREFIX@
MATERIAL_ENABLED = @MATERIAL_ENABLED@
MATERIAL_LABEL = @MATERIAL_LABEL@
MATERIAL_E_PA = @MATERIAL_E_PA@
MATERIAL_NU = @MATERIAL_NU@
MATERIAL_DENSITY = @MATERIAL_DENSITY@

STATUS_PATH = os.path.join(RD, "mech_status.txt")
RESULT_PATH = os.path.join(RD, "results.json")
ERROR_PATH = os.path.join(RD, "mechanical_error.txt")


def write_text(path, text):
    fh = open(path, "wb")
    try:
        fh.write(unicode(text).encode("utf-8"))
    finally:
        fh.close()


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


def apply_material_override(model, bodies):
    material_names = sorted(set([str(b.Material) for b in bodies]))
    if len(material_names) != 1:
        raise RuntimeError("single-material override requires one pre-existing material, got %r" % material_names)
    materials = list(model.Materials.GetChildren(DataModelObjectCategory.Material, True))
    matches = [m for m in materials if str(m.Name) == material_names[0]]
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
        "workbench_material": str(material.Name),
        "youngs_modulus_Pa": e_read,
        "poisson_ratio": nu_read,
        "density_kg_m3": rho,
    }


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

    material_record = {"mode": "model_default_unmodified"}
    if MATERIAL_ENABLED:
        material_record = apply_material_override(model, bodies)

    analysis = select_analysis(model)
    selection_enum = SelectionTypeEnum.GeometryEntities

    fixed = analysis.AddFixedSupport()
    fixed.Location = make_selection(FIXED_FACE_IDS, selection_enum)

    force = analysis.AddForce()
    force.Location = make_selection(FORCE_FACE_IDS, selection_enum)
    set_field_components(force, FORCE_VECTOR_N)

    mesh = model.Mesh
    mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")
    mesh.GenerateMesh()

    solution = analysis.Solution
    deformation = solution.AddTotalDeformation()
    stress = solution.AddEquivalentStress()
    reaction = solution.AddForceReaction()
    reaction.BoundaryConditionSelection = fixed

    model.Solve(True)

    result = {
        "schema_version": "1.0",
        "solver": "ANSYS Mechanical via Workbench",
        "result_prefix": RESULT_PREFIX,
        "material_mode": material_record["mode"],
        "material": material_record,
        "active_body_indices": list(ACTIVE_BODY_INDICES),
        "suppressed_body_indices": suppressed,
        "fixed_face_ids": list(FIXED_FACE_IDS),
        "force_face_ids": list(FORCE_FACE_IDS),
        "force_vector_N": list(FORCE_VECTOR_N),
        "element_size_mm": ELEMENT_SIZE_MM,
        "max_total_deformation": str(deformation.Maximum),
        "max_equivalent_stress": str(stress.Maximum),
        "reaction_total": str(reaction.Total),
        "reaction_x": str(reaction.XAxis),
        "reaction_y": str(reaction.YAxis),
        "reaction_z": str(reaction.ZAxis),
        "deformation_min": str(deformation.Minimum),
        "stress_min": str(stress.Minimum),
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


def render_mechanical_static_setup(config: MechanicalStaticSetup) -> str:
    config.validate()
    if not config.result_prefix.replace("_", "").isalnum():
        raise ValueError("result_prefix 只能含字母数字下划线")
    replacements = {
        "@ACTIVE_BODY_INDICES@": json.dumps(list(config.active_body_indices)),
        "@FIXED_FACE_IDS@": json.dumps(list(config.fixed_face_ids)),
        "@FORCE_FACE_IDS@": json.dumps(list(config.force_face_ids)),
        "@FORCE_VECTOR_N@": json.dumps(list(config.force_vector_N)),
        "@ELEMENT_SIZE_MM@": repr(float(config.element_size_mm)),
        "@SUPPRESS_INACTIVE@": "True" if config.suppress_inactive_bodies else "False",
        "@RESULT_PREFIX@": json.dumps(config.result_prefix),
        "@MATERIAL_ENABLED@": "True" if config.material is not None else "False",
        "@MATERIAL_LABEL@": json.dumps(config.material.label if config.material else ""),
        "@MATERIAL_E_PA@": repr(float(config.material.youngs_modulus_Pa) if config.material else 0.0),
        "@MATERIAL_NU@": repr(float(config.material.poisson_ratio) if config.material else 0.0),
        "@MATERIAL_DENSITY@": repr(float(config.material.density_kg_m3) if config.material else 0.0),
    }
    script = _TEMPLATE
    for token, value in replacements.items():
        script = script.replace(token, value)
    if not script.isascii():
        raise RuntimeError("generated Mechanical script is not ASCII")
    return script
