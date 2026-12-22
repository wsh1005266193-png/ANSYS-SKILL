"""Contract-driven resolver for the steady_thermal -> static_structural base chain.

Maps a :class:`CaseSpec` that carries *both* ``thermal`` and mechanical loads
(``loads`` / ``gravity``) plus one ``fixed`` support onto
:class:`ThermalStaticChainSetup`.

Because the existing single-physics resolvers each reject the other side's
fields, this resolver validates the shared combination and then calls:

* :func:`cae_auto.planning.thermal_resolver.build_thermal_setup_from_case` on a
  filtered copy with ``loads`` / ``gravity`` removed;
* :func:`cae_auto.planning.static_loads_resolver.build_static_loads_setup_from_case`
  on a filtered copy with ``thermal`` removed and with k/cp stripped from the
  static material view (those are applied once on the shared material by the
  chain template, not by the static-only template).

The two results are checked for the consistency invariants (active body, fixed
faces, element size and material properties) before the combined setup is
built; these are invariant guards over the same case inputs, not an independent
verification of the solver.  In the explicit
model-default-material opt-in mode (``material.properties is None`` and
``allow_model_default_material=True``) the static-side selection logic is
re-applied here with the same shared selector rule engine, since the
static_loads resolver always requires explicit E/nu/rho.

Allowed scope (anything else raises):

* ``thermal`` present: exactly one heat source (one body internal heat source
  or one face total heat flow), ``thermal.ambient_C`` present (it is the fixed
  temperature of the ``supports`` faces and the reference temperature),
  optional explicit ``convection_targets`` + ``convection_W_m2K`` + ambient;
* mechanical side: at least one of gravity / force / pressure; only
  force/pressure load entries; exactly one ``fixed`` support; single material;
* single material card: explicit E/nu/rho + k/cp all present, OR no properties
  with ``allow_model_default_material=True`` opt-in;
* no ``bolts`` / ``random_vibration`` / ``shock`` / ``requested_metrics`` /
  ``coupling`` / ``workflow`` / harmonic / transient / fatigue / topology
  fields; no yield/ultimate strength properties; no moment loads.

Pure module: no I/O and no solver launch.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.mechanical_static_loads import ForceLoad, GravityLoad, PressureLoad
from cae_auto.ansys.thermal_static_chain import (
    ThermalStaticChainSetup,
    UnifiedMaterialOverride,
)
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import (
    MaterialLibraryError,
    material_library_has_grade,
    resolve_structural_material,
)
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import (
    SelectionAudit,
    SelectionResolutionError,
    resolve_face_selector,
)
from cae_auto.planning.thermal_resolver import build_thermal_setup_from_case


class ThermalChainMappingError(ValueError):
    """Base class for chain contract-to-setup mapping errors."""


class MissingThermalChainThermalSpec(ThermalChainMappingError):
    """Raised when the chain case has no thermal section."""


class MissingThermalChainMechanicalLoads(ThermalChainMappingError):
    """Raised when the chain case has no mechanical load (gravity/force/pressure)."""


class UnsupportedThermalChainScope(ThermalChainMappingError):
    """Raised for inputs outside the verified steady_thermal -> static chain."""


@dataclass(frozen=True)
class ResolvedThermalStaticChainCase:
    setup: ThermalStaticChainSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    thermal_source_kind: str
    material_mode: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "thermal_source_kind": self.thermal_source_kind,
            "material_mode": self.material_mode,
            "setup": asdict(self.setup),
        }


_UNSUPPORTED_FIELDS = (
    ("bolts", "bolts"),
    ("random_vibration", "random_vibration"),
    ("shock", "shock"),
    ("requested_metrics", "requested_metrics"),
    ("workflow", "workflow"),
    ("harmonic_response", "harmonic_response"),
    ("transient_structural", "transient_structural"),
    ("fatigue", "fatigue"),
    ("topology_optimization", "topology_optimization"),
)


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _material_label(case: CaseSpec) -> str:
    """ASCII label of at most 64 characters for the unified material override."""
    grade = case.materials[0].grade
    if grade and grade.isascii() and 1 <= len(grade) <= 64:
        return grade
    stem = re.sub(r"[^A-Za-z0-9_]", "_", case.case_id)
    if not stem or not stem[0].isalnum():
        stem = "case_" + stem
    return stem[:59] + "_mat1"


def _face_owner(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory.get("bodies", []):
        for face in body.get("faces", []):
            owners[int(face["id"])] = int(body["index"])
    return owners


def _assert_faces_on_active(
    face_ids: tuple[int, ...] | list[int],
    active_ids: tuple[int, ...],
    inventory: dict[str, Any],
    selector: str,
) -> None:
    owners = _face_owner(inventory)
    active = set(active_ids)
    foreign = [face_id for face_id in face_ids if owners.get(face_id) not in active]
    if foreign:
        raise SelectionResolutionError(
            f"{selector} 选中了未激活实体上的面/不存在的面: {foreign}；active_bodies={sorted(active)}"
        )


def _dedupe_audits(audits: list[SelectionAudit]) -> tuple[SelectionAudit, ...]:
    seen: set[tuple[Any, ...]] = set()
    out: list[SelectionAudit] = []
    for audit in audits:
        key = (audit.selector, audit.mode, audit.resolved_ids)
        if key in seen:
            continue
        seen.add(key)
        out.append(audit)
    return tuple(out)


def _build_static_side_for_default_material(
    case: CaseSpec,
    inventory: dict[str, Any],
    active_ids: tuple[int, ...],
) -> tuple[GravityLoad | None, tuple[ForceLoad, ...], tuple[PressureLoad, ...], list[SelectionAudit]]:
    """Selection logic equivalent to static_loads_resolver, with material=None."""
    audits: list[SelectionAudit] = []
    gravity: GravityLoad | None = None
    if case.gravity is not None:
        gravity = GravityLoad(
            acceleration_m_s2=float(case.gravity.acceleration_m_s2),
            direction=(
                float(case.gravity.direction[0]),
                float(case.gravity.direction[1]),
                float(case.gravity.direction[2]),
            ),
        )
        try:
            gravity.validate()
        except ValueError as exc:
            raise UnsupportedThermalChainScope(f"gravity 非法: {exc}") from exc
    forces: list[ForceLoad] = []
    pressures: list[PressureLoad] = []
    for load in case.loads:
        if load.type == "pressure":
            value = float(load.value_Pa)
            if not _is_finite_number(value) or value <= 0.0:
                raise UnsupportedThermalChainScope(
                    f"pressure {load.target!r} value_Pa 必须是有限正数（负压/零压未验证）；收到 {load.value_Pa!r}"
                )
        ids, audit = resolve_face_selector(case, load.target, inventory)
        _assert_faces_on_active(tuple(ids), active_ids, inventory, load.target)
        audits.append(audit)
        if load.type == "force":
            forces.append(
                ForceLoad(
                    face_ids=tuple(ids),
                    vector_N=(
                        float(load.vector_N[0]),
                        float(load.vector_N[1]),
                        float(load.vector_N[2]),
                    ),
                )
            )
        elif load.type == "pressure":
            pressures.append(PressureLoad(face_ids=tuple(ids), magnitude_Pa=float(load.value_Pa)))
        else:  # pragma: no cover - guarded by caller
            raise UnsupportedThermalChainScope(f"未支持的载荷类型: {load.type!r}")
    return gravity, tuple(forces), tuple(pressures), audits


def build_thermal_static_chain_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
    allow_model_default_material: bool = False,
    result_prefix: str = "thermal_static_chain",
) -> ResolvedThermalStaticChainCase:
    """Validate a combined thermal + mechanical case and build the chain setup."""

    if not _is_finite_number(element_size_mm) or float(element_size_mm) <= 0.0:
        raise UnsupportedThermalChainScope(
            f"element_size_mm 必须是有限正数，实际为 {element_size_mm!r}"
        )

    unsupported: list[str] = []
    for attr, name in _UNSUPPORTED_FIELDS:
        if getattr(case, attr):
            unsupported.append(name)
    if case.coupling is not None:
        unsupported.append("coupling")
    if unsupported:
        raise UnsupportedThermalChainScope(
            "steady_thermal -> static_structural 基础链不支持这些输入，不能静默忽略: "
            + ", ".join(unsupported)
        )

    if case.thermal is None:
        raise MissingThermalChainThermalSpec(
            "case.thermal 未提供：thermal_static_chain 需要同时包含稳态热与机械载荷（loads/gravity）"
        )
    if case.gravity is None and not case.loads:
        raise MissingThermalChainMechanicalLoads(
            "thermal_static_chain 需要至少一个机械载荷：gravity / force / pressure 之一；"
            "纯热工况请使用 steady_thermal"
        )
    if len(case.thermal.sources) != 1:
        raise UnsupportedThermalChainScope(
            f"基础链只支持恰好一个热源；收到 {len(case.thermal.sources)} 个，多热源叠加尚未验证"
        )
    if case.thermal.ambient_C is None:
        raise UnsupportedThermalChainScope(
            "基础链需要显式 thermal.ambient_C：supports 固定面既是热定温面也是结构固定面，"
            "ambient_C 同时作为定温温度、对流环境温度（若启用）与热应变参考温度"
        )
    if len(case.supports) != 1 or case.supports[0].type != "fixed":
        raise UnsupportedThermalChainScope(
            f"基础链要求恰好一个 fixed support（同时作为热定温面与结构固定面）；收到 {len(case.supports)} 个"
        )
    if len(case.materials) != 1:
        raise UnsupportedThermalChainScope(
            f"基础链只支持单材料条目；收到 {len(case.materials)} 个 materials"
        )

    unsupported_load_types = sorted(
        {load.type for load in case.loads if load.type not in ("force", "pressure")}
    )
    if unsupported_load_types:
        raise UnsupportedThermalChainScope(
            "基础链机械载荷只支持 force/pressure；收到未支持的载荷类型: "
            + ", ".join(unsupported_load_types)
        )

    material = case.materials[0]
    props = material.properties
    material_origin = "explicit"
    if props is None and material_library_has_grade(material.grade):
        try:
            resolved_material = resolve_structural_material(
                material,
                applied_fields=(
                    "youngs_modulus_Pa",
                    "poisson_ratio",
                    "density_kg_m3",
                    "thermal_conductivity_W_mK",
                    "specific_heat_J_kgK",
                ),
            )
        except MaterialLibraryError as exc:
            raise UnsupportedThermalChainScope(str(exc)) from exc
        props = resolved_material.properties
        material_origin = "library"
    unified: UnifiedMaterialOverride | None = None
    if props is None:
        if not allow_model_default_material:
            raise UnsupportedThermalChainScope(
                "材料未给显式属性且禁止直接使用导入模型默认材料；"
                "请给出完整 E/nu/rho + k/cp 属性，或显式传入 allow_model_default_material=True"
            )
        material_mode = "model_default_unmodified"
    else:
        strength_fields = [
            name
            for name in ("yield_strength_Pa", "ultimate_strength_Pa")
            if getattr(props, name) is not None
        ]
        if strength_fields:
            raise UnsupportedThermalChainScope(
                "基础链不应用强度字段，不能静默忽略: " + ", ".join(strength_fields)
            )
        missing_kcp = [
            name
            for name in ("thermal_conductivity_W_mK", "specific_heat_J_kgK")
            if getattr(props, name) is None
        ]
        if missing_kcp:
            prefix = (
                f"材质库条目 {material.grade!r} 缺少统一材料卡所需的 k/cp: "
                if material_origin == "library"
                else "统一材料卡需要同时给出 E/nu/rho + k/cp；缺少 "
            )
            raise UnsupportedThermalChainScope(
                prefix + ", ".join(missing_kcp) + "；"
                "缺 k/cp 不允许回退到模型默认材料（也不能与 allow_model_default_material 混用）"
            )
        try:
            unified = UnifiedMaterialOverride(
                label=_material_label(case),
                youngs_modulus_Pa=float(props.youngs_modulus_Pa),
                poisson_ratio=float(props.poisson_ratio),
                density_kg_m3=float(props.density_kg_m3),
                thermal_conductivity_W_mK=float(props.thermal_conductivity_W_mK),
                specific_heat_J_kgK=float(props.specific_heat_J_kgK),
            )
            unified.validate()
        except ValueError as exc:
            raise UnsupportedThermalChainScope(f"统一材料属性非法: {exc}") from exc
        material_mode = "explicit_unified_override"

    # --- Thermal side through the verified thermal resolver (filter others away).
    thermal_case = case.model_copy(update={"loads": [], "gravity": None})
    thermal_resolved = build_thermal_setup_from_case(
        thermal_case,
        inventory,
        element_size_mm=element_size_mm,
        result_prefix=result_prefix,
        allow_model_default_material=(unified is None),
    )
    thermal_setup = thermal_resolved.setup

    # --- Static side.  The comparisons below are invariant guards: both sides
    # are derived from the same validated case, so they document consistency
    # rather than independently verifying solver behaviour.
    if unified is not None:
        assert props is not None
        static_props = props.model_copy(
            update={"thermal_conductivity_W_mK": None, "specific_heat_J_kgK": None}
        )
        static_material = material.model_copy(update={"properties": static_props})
        static_case = case.model_copy(update={"thermal": None, "materials": [static_material]})
        static_resolved = build_static_loads_setup_from_case(
            static_case,
            inventory,
            element_size_mm=element_size_mm,
            result_prefix=result_prefix,
        )
        static_setup = static_resolved.setup
        if tuple(static_resolved.active_body_ids) != tuple(thermal_resolved.active_body_ids):
            raise UnsupportedThermalChainScope(
                f"活动体不一致: thermal={list(thermal_resolved.active_body_ids)} "
                f"static={list(static_resolved.active_body_ids)}"
            )
        if tuple(thermal_setup.temperature_face_ids) != tuple(static_setup.fixed_face_ids):
            raise UnsupportedThermalChainScope(
                f"固定面不一致: thermal.temperature_face_ids={list(thermal_setup.temperature_face_ids)} "
                f"static.fixed_face_ids={list(static_setup.fixed_face_ids)}"
            )
        if float(thermal_setup.element_size_mm) != float(static_setup.element_size_mm):
            raise UnsupportedThermalChainScope(
                f"element_size_mm 不一致: thermal={thermal_setup.element_size_mm} "
                f"static={static_setup.element_size_mm}"
            )
        smat = static_setup.material
        assert smat is not None
        expected_material = (
            float(props.youngs_modulus_Pa),
            float(props.poisson_ratio),
            float(props.density_kg_m3),
        )
        actual_material = (
            float(smat.youngs_modulus_Pa),
            float(smat.poisson_ratio),
            float(smat.density_kg_m3),
        )
        if actual_material != expected_material:
            raise UnsupportedThermalChainScope(
                f"结构侧材料属性与 case 不一致: {actual_material} vs {expected_material}"
            )
        tover = thermal_resolved.thermal_property_override
        if tover is None:
            raise UnsupportedThermalChainScope("显式材料模式下热侧未生成 k/cp 热物性覆盖")
        if (
            float(tover.thermal_conductivity_W_mK) != float(props.thermal_conductivity_W_mK)
            or float(tover.specific_heat_J_kgK) != float(props.specific_heat_J_kgK)
        ):
            raise UnsupportedThermalChainScope(
                f"热侧材料属性与 case 不一致: k={tover.thermal_conductivity_W_mK}, cp={tover.specific_heat_J_kgK}"
            )
        gravity = static_setup.gravity
        forces = tuple(static_setup.forces)
        pressures = tuple(static_setup.pressures)
        audits = _dedupe_audits(
            list(thermal_resolved.audits) + list(static_resolved.audits)
        )
    else:
        gravity, forces, pressures, load_audits = _build_static_side_for_default_material(
            case,
            inventory,
            tuple(thermal_resolved.active_body_ids),
        )
        audits = _dedupe_audits(list(thermal_resolved.audits) + load_audits)

    setup = ThermalStaticChainSetup(
        active_body_indices=tuple(int(x) for x in thermal_resolved.active_body_ids),
        fixed_face_ids=tuple(int(x) for x in thermal_setup.temperature_face_ids),
        element_size_mm=float(element_size_mm),
        temperature_C=float(thermal_setup.temperature_C),
        heat_flow_face_ids=tuple(int(x) for x in thermal_setup.heat_flow_face_ids),
        heat_flow_W=thermal_setup.heat_flow_W,
        body_heat_power_W=thermal_setup.body_heat_power_W,
        body_volume_m3=thermal_setup.body_volume_m3,
        convection_face_ids=tuple(int(x) for x in thermal_setup.convection_face_ids),
        ambient_C=thermal_setup.ambient_C,
        film_coefficient_W_m2K=thermal_setup.film_coefficient_W_m2K,
        insulated_face_ids=tuple(int(x) for x in thermal_setup.insulated_face_ids),
        reference_temperature_C=float(thermal_setup.temperature_C),
        gravity=gravity,
        forces=forces,
        pressures=pressures,
        material=unified,
        suppress_inactive_bodies=True,
        result_prefix=result_prefix,
    )
    setup.validate()

    thermal_source_kind = "body" if setup.body_heat_power_W is not None else "face"
    if unified is not None:
        if material_origin == "library":
            material_assumption = (
                f"材料：由材质库 grade={material.grade!r} 解析统一单材料卡并在原唯一共享 Engineering Data 材料上"
                "原地覆盖 E/ν/ρ/k/cp："
                f"E={unified.youngs_modulus_Pa:.12g} Pa, ν={unified.poisson_ratio:.12g}, "
                f"ρ={unified.density_kg_m3:.12g} kg/m³, k={unified.thermal_conductivity_W_mK:.12g} W/(m·K), "
                f"cp={unified.specific_heat_J_kgK:.12g} J/(kg·K)；来源 config/material_library.yaml。"
                "热膨胀系数 α 不在契约属性中，保持导入模型默认值并在回读中记录；热结构与热分析共用同一材料卡。"
            )
        else:
            material_assumption = (
                "材料：统一单材料卡在原唯一共享 Engineering Data 材料上原地覆盖 E/ν/ρ/k/cp："
                f"E={unified.youngs_modulus_Pa:.12g} Pa, ν={unified.poisson_ratio:.12g}, "
                f"ρ={unified.density_kg_m3:.12g} kg/m³, k={unified.thermal_conductivity_W_mK:.12g} W/(m·K), "
                f"cp={unified.specific_heat_J_kgK:.12g} J/(kg·K)；grade={material.grade!r} 仅作标签。"
                "热膨胀系数 α 不在契约属性中，保持导入模型默认值并在回读中记录；热结构与热分析共用同一材料卡。"
            )
    else:
        material_assumption = (
            "材料：模型默认材料未修改（E/ν/ρ/k/cp/α 均以真实求解回读为准），"
            f"已显式 allow_model_default_material=True；grade={material.grade!r} 仅作标签。"
        )

    # thermal_resolved.assumptions[0] is the single-physics material assumption;
    # replace it with the unified chain material statement.
    boundary_assumptions = list(thermal_resolved.assumptions[1:])
    assumptions: list[str] = [material_assumption]
    assumptions.extend(boundary_assumptions)
    assumptions.append(
        f"固定面 ID {list(setup.fixed_face_ids)} 同时作为热定温面（{setup.temperature_C:.12g} °C）"
        f"与结构 Fixed Support；热应变参考温度/环境温度同为 {setup.reference_temperature_C:.12g} °C。"
    )
    force_summary = ", ".join(
        f"faces={list(force.face_ids)} vector_N={list(force.vector_N)}" for force in setup.forces
    ) or "none"
    pressure_summary = ", ".join(
        f"faces={list(pressure.face_ids)} magnitude_Pa={pressure.magnitude_Pa}" for pressure in setup.pressures
    ) or "none"
    gravity_summary = (
        f"acceleration={setup.gravity.acceleration_m_s2} m/s² direction={list(setup.gravity.direction)}"
        if setup.gravity is not None
        else "none"
    )
    assumptions.append(
        f"机械载荷：gravity={gravity_summary}；forces=[{force_summary}]；pressures=[{pressure_summary}]。"
    )
    assumptions.append(
        "求解顺序：Steady-State Thermal 先求解，再经 Workbench Imported Body Temperature"
        "（Results→Setup 数据传递）把热解温度场传给 Static Structural，静力单向读取；静力不反馈热场。"
    )
    assumptions.append(
        "范围：线性小变形静力 + 稳态热、单材料、单活动体、单热源；无辐射、接触热阻、螺栓、塑性、动态、疲劳、"
        "温度相关材料。"
    )

    return ResolvedThermalStaticChainCase(
        setup=setup,
        active_body_ids=tuple(setup.active_body_indices),
        audits=audits,
        assumptions=tuple(assumptions),
        thermal_source_kind=thermal_source_kind,
        material_mode=material_mode,
    )
