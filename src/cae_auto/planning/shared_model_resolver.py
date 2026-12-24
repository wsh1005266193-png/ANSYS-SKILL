"""Contract-driven resolver for the v1.3.1 ``shared_model`` analysis group.

A shared-model group selects at least two distinct basic independent analysis
kinds from ``static_structural``, ``steady_thermal``, ``transient_thermal`` and
``modal``.  All analyses live in one Workbench project / Mechanical ``Model``
and share Geometry, the single Engineering Data material and the Mesh; no
result is transferred between analyses.

Mapping rules (anything outside this scope is rejected explicitly):

* ``analysis_chain`` must be ``AnalysisChainSpec(type="shared_model",
  analyses=[kind, ...])`` with >= 2 distinct allowed kinds; duplicate kinds and
  complex dynamic kinds (random vibration / SRS / harmonic / transient
  structural / fatigue / topology) are rejected for v1.3.1;
* top-level blocks outside the consumed set are rejected (``bolts``,
  ``random_vibration``, ``shock``, ``coupling``, ``harmonic_response``,
  ``transient_structural``, ``fatigue``, ``topology_optimization``,
  ``workflow``, ``requested_metrics``); ``loads`` / ``gravity`` are accepted
  only with ``static_structural``; ``thermal`` is accepted only with a thermal
  kind; ``transient_thermal`` is accepted only with ``transient_thermal`` and
  must carry an explicit ``initial_temperature_C`` (no steady upstream);
* single material card: explicit properties or material-library grade, holding
  the union of properties required by the selected kinds
  (static/modal: E/nu/rho; thermal: k/cp; transient: rho).  Strength fields are
  rejected; partial cards are rejected; ``allow_model_default_material=True``
  leaves the imported model material unmodified and records it explicitly;
* exactly one fixed ``supports`` face selection, used as FixedSupport on
  ``static_structural`` and ``modal`` and as fixed-temperature face on thermal
  analyses; exactly one heat source and explicit ``thermal.ambient_C`` when a
  thermal analysis is present; explicit convection targets when convection is
  enabled;
* each analysis is mapped through the existing verified single-physics
  resolvers on filtered copies of the case, and cross-side invariants (active
  body, fixed faces, element size, material values) are checked.

Pure module: no I/O and no solver launch.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.mechanical_static_loads import MechanicalStaticLoadsSetup
from cae_auto.ansys.shared_model import (
    DEFAULT_SHARED_MODEL_MODAL_MODES,
    MATERIAL_FIELD_ORDER,
    SHARED_MODEL_ALLOWED_KINDS,
    SharedMaterialOverride,
    SharedModalConfig,
    SharedModelSetup,
    required_material_fields,
    shared_model_template_name,
)
from cae_auto.contract.models import AnalysisChainSpec, CaseSpec
from cae_auto.materials import (
    MaterialLibraryError,
    material_library_has_grade,
    resolve_structural_material,
)
from cae_auto.planning.static_loads_resolver import (
    build_static_loads_setup_from_case,
)
from cae_auto.planning.static_resolver import (
    SelectionAudit,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)
from cae_auto.planning.thermal_chain_resolver import (
    _build_static_side_for_default_material,
)
from cae_auto.planning.thermal_resolver import build_thermal_setup_from_case
from cae_auto.planning.transient_thermal_resolver import (
    build_transient_thermal_setup_from_case,
)


class SharedModelMappingError(ValueError):
    """Base class for shared-model contract-to-setup mapping errors."""


class UnsupportedSharedModelScope(SharedModelMappingError):
    """Raised for inputs outside the v1.3.1 shared-model mapping scope."""


class MissingSharedModelChain(UnsupportedSharedModelScope):
    """Raised when the case does not declare a shared_model analysis_chain."""


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


@dataclass(frozen=True)
class ResolvedSharedModelCase:
    """Resolved shared-model setup plus selection/assumption evidence."""

    setup: SharedModelSetup
    template_name: str
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_name": self.template_name,
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "setup": _jsonable(asdict(self.setup)),
        }


_UNSUPPORTED_FIELDS = (
    ("bolts", lambda case: bool(case.bolts)),
    ("random_vibration", lambda case: case.random_vibration is not None),
    ("shock", lambda case: case.shock is not None),
    ("coupling", lambda case: case.coupling is not None),
    ("harmonic_response", lambda case: case.harmonic_response is not None),
    ("transient_structural", lambda case: case.transient_structural is not None),
    ("fatigue", lambda case: case.fatigue is not None),
    ("topology_optimization", lambda case: case.topology_optimization is not None),
    ("workflow", lambda case: case.workflow is not None),
    ("requested_metrics", lambda case: bool(case.requested_metrics)),
)

_THERMAL_KINDS = ("steady_thermal", "transient_thermal")


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _material_label(case: CaseSpec) -> str:
    grade = case.materials[0].grade
    if (
        isinstance(grade, str)
        and grade.isascii()
        and 1 <= len(grade) <= 64
        and grade == grade.strip()
    ):
        return grade
    stem = re.sub(r"[^A-Za-z0-9_]", "_", case.case_id)
    if not stem or not stem[0].isalnum():
        stem = "case_" + stem
    return stem[:59] + "_mat1"


def _face_owner(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory.get("bodies", []) or []:
        if not isinstance(body, dict):
            continue
        for face in body.get("faces", []) or []:
            if not isinstance(face, dict):
                continue
            try:
                owners[int(face["id"])] = int(body["index"])
            except Exception:
                continue
    return owners


def _assert_faces_on_active(
    face_ids: tuple[int, ...] | list[int],
    active_ids: tuple[int, ...],
    inventory: dict[str, Any],
    selector: str,
) -> None:
    owners = _face_owner(inventory)
    active = set(active_ids)
    foreign = [
        face_id for face_id in face_ids if owners.get(face_id) not in active
    ]
    if foreign:
        raise UnsupportedSharedModelScope(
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


def _extract_kinds(case: CaseSpec) -> tuple[str, ...]:
    chain = case.analysis_chain
    if not isinstance(chain, AnalysisChainSpec) or chain.type != "shared_model":
        raise MissingSharedModelChain(
            "shared_model 共享模型组需要 analysis_chain: "
            "{type: shared_model, analyses: [static_structural, steady_thermal, transient_thermal, modal]}"
        )
    if chain.analyses is None:
        raise MissingSharedModelChain(
            "shared_model 共享模型组的 analysis_chain.analyses 不能为空"
        )
    kinds = [str(kind) for kind in chain.analyses]
    if len(kinds) < 2:
        raise UnsupportedSharedModelScope(
            "共享模型组至少需要 2 个不同类型的基础分析；"
            f"收到 {kinds!r}（同类型多工况不在 v1.3.1 范围）"
        )
    if len(kinds) != len(set(kinds)):
        raise UnsupportedSharedModelScope(
            "同类型多分析共享模型在 v1.3.1 尚未实现（已列 ROADMAP）；"
            f"不能重复选择分析类型: {kinds!r}"
        )
    unsupported = [kind for kind in kinds if kind not in SHARED_MODEL_ALLOWED_KINDS]
    if unsupported:
        raise UnsupportedSharedModelScope(
            "v1.3.1 共享模型组只支持 "
            + ", ".join(SHARED_MODEL_ALLOWED_KINDS)
            + "；收到不支持/未实现的类型: "
            + ", ".join(unsupported)
            + "（复杂动态/疲劳/拓扑等共享模型组合已列 ROADMAP）"
        )
    return tuple(kinds)


def _validate_scope(case: CaseSpec, kinds: tuple[str, ...]) -> None:
    unsupported: list[str] = []
    for name, predicate in _UNSUPPORTED_FIELDS:
        if predicate(case):
            unsupported.append(name)
    if unsupported:
        raise UnsupportedSharedModelScope(
            "shared_model 共享模型组不支持这些顶层输入，不能静默忽略: "
            + ", ".join(unsupported)
        )

    has_static = "static_structural" in kinds
    has_steady = "steady_thermal" in kinds
    has_transient = "transient_thermal" in kinds
    has_thermal = has_steady or has_transient

    if not has_static and (case.loads or case.gravity is not None):
        raise UnsupportedSharedModelScope(
            "loads/gravity 只适用于共享组内的 static_structural；"
            "当前分析组不含 static_structural，不能把机械载荷静默丢弃"
        )
    if not has_thermal and case.thermal is not None:
        raise UnsupportedSharedModelScope(
            "thermal 块只被共享组内的 steady_thermal/transient_thermal 消费；"
            "当前分析组不含热分析，不能静默忽略 thermal"
        )
    if not has_transient and case.transient_thermal is not None:
        raise UnsupportedSharedModelScope(
            "transient_thermal 块只被共享组内的 transient_thermal 消费；"
            "当前分析组不含 transient_thermal"
        )

    if len(case.supports) != 1 or case.supports[0].type != "fixed":
        raise UnsupportedSharedModelScope(
            "shared_model 要求恰好一个 fixed support（同时作为结构/模态固定面与热定温面）；"
            f"收到 {len(case.supports)} 个"
        )
    if len(case.materials) != 1:
        raise UnsupportedSharedModelScope(
            f"shared_model 只支持单材料条目；收到 {len(case.materials)} 个 materials"
        )

    if has_static:
        if case.gravity is None and not case.loads:
            raise UnsupportedSharedModelScope(
                "static_structural 需要至少一个机械载荷：gravity / force / pressure 之一"
            )
        unsupported_load_types = sorted(
            {
                load.type
                for load in case.loads
                if load.type not in ("force", "pressure")
            }
        )
        if unsupported_load_types:
            raise UnsupportedSharedModelScope(
                "static_structural 只支持 force/pressure（moment 未验证）；收到: "
                + ", ".join(unsupported_load_types)
            )

    if has_thermal:
        if case.thermal is None:
            raise UnsupportedSharedModelScope(
                "共享模型组含 steady_thermal/transient_thermal 时必须提供 thermal 空间热边界块"
            )
        if len(case.thermal.sources) != 1:
            raise UnsupportedSharedModelScope(
                f"共享模型组只支持恰好一个热源；收到 {len(case.thermal.sources)} 个"
            )
        if case.thermal.ambient_C is None:
            raise UnsupportedSharedModelScope(
                "共享模型组需要显式 thermal.ambient_C（同时作为 supports 定温面温度、"
                "对流环境温度（若启用）与瞬态参考基准）"
            )

    if has_transient:
        spec = case.transient_thermal
        if spec is None:
            raise UnsupportedSharedModelScope(
                "共享模型组含 transient_thermal 时必须提供 transient_thermal 时间控制块"
            )
        if spec.initial_temperature_C is None:
            raise UnsupportedSharedModelScope(
                "共享模型组内 transient_thermal 独立运行、没有稳态上游，"
                "必须显式提供 transient_thermal.initial_temperature_C"
            )
        if (
            not _is_finite_number(spec.initial_temperature_C)
            or float(spec.initial_temperature_C) <= -273.15
        ):
            raise UnsupportedSharedModelScope(
                "transient_thermal.initial_temperature_C 必须是高于绝对零度的有限数，"
                f"实际为 {spec.initial_temperature_C!r}"
            )


def _resolve_material(
    case: CaseSpec,
    kinds: tuple[str, ...],
    *,
    allow_model_default_material: bool,
) -> tuple[SharedMaterialOverride | None, str, str, str | None]:
    material = case.materials[0]
    required = required_material_fields(kinds)
    props = material.properties
    origin = "explicit"
    if props is None and material_library_has_grade(material.grade):
        try:
            resolved = resolve_structural_material(
                material,
                applied_fields=tuple(
                    field for field in MATERIAL_FIELD_ORDER if field in required
                ),
            )
        except MaterialLibraryError as exc:
            raise UnsupportedSharedModelScope(
                f"共享模型材质库解析失败（grade={material.grade!r}）: {exc}"
            ) from exc
        props = resolved.properties
        origin = "library"
    if props is None:
        if not allow_model_default_material:
            raise UnsupportedSharedModelScope(
                "共享模型材料未给显式属性且不在材质库；所需物性: "
                + ", ".join(required)
                + "；请给出完整属性，或显式传入 allow_model_default_material=True"
            )
        return None, "model_default_unmodified", origin, material.grade

    strength_fields = [
        name
        for name in ("yield_strength_Pa", "ultimate_strength_Pa")
        if getattr(props, name) is not None
    ]
    if strength_fields:
        raise UnsupportedSharedModelScope(
            "shared_model 不应用强度字段，不能静默忽略: "
            + ", ".join(strength_fields)
        )
    missing = [
        name for name in required if getattr(props, name) is None
    ]
    if missing:
        prefix = (
            f"材质库条目 {material.grade!r} 缺少共享模型所选分析所需的物性: "
            if origin == "library"
            else "共享材料卡缺少所选分析类型所需物性: "
        )
        raise UnsupportedSharedModelScope(
            prefix
            + ", ".join(missing)
            + "；缺项不允许回退到模型默认材料（也不能与 allow_model_default_material 混用）"
        )
    override = SharedMaterialOverride(
        label=_material_label(case),
        youngs_modulus_Pa=(
            float(props.youngs_modulus_Pa)
            if props.youngs_modulus_Pa is not None
            else None
        ),
        poisson_ratio=(
            float(props.poisson_ratio)
            if props.poisson_ratio is not None
            else None
        ),
        density_kg_m3=(
            float(props.density_kg_m3)
            if props.density_kg_m3 is not None
            else None
        ),
        thermal_conductivity_W_mK=(
            float(props.thermal_conductivity_W_mK)
            if props.thermal_conductivity_W_mK is not None
            else None
        ),
        specific_heat_J_kgK=(
            float(props.specific_heat_J_kgK)
            if props.specific_heat_J_kgK is not None
            else None
        ),
    )
    try:
        override.validate(required)
    except ValueError as exc:
        raise UnsupportedSharedModelScope(f"共享材料卡非法: {exc}") from exc
    mode = (
        "library_material_override"
        if origin == "library"
        else "explicit_material_override"
    )
    return override, mode, origin, material.grade


def _build_static(
    case: CaseSpec,
    inventory: dict[str, Any],
    material_override: SharedMaterialOverride | None,
    element_size_mm: float,
) -> tuple[MechanicalStaticLoadsSetup, tuple[int, ...], tuple[SelectionAudit, ...]]:
    if material_override is not None:
        original = case.materials[0]
        if original.properties is not None:
            static_props = original.properties.model_copy(
                update={
                    "thermal_conductivity_W_mK": None,
                    "specific_heat_J_kgK": None,
                }
            )
            static_material = original.model_copy(
                update={"properties": static_props}
            )
        else:
            static_material = original
        static_case = case.model_copy(
            update={
                "materials": [static_material],
                "thermal": None,
                "transient_thermal": None,
            }
        )
        try:
            resolved = build_static_loads_setup_from_case(
                static_case,
                inventory,
                element_size_mm=float(element_size_mm),
                result_prefix="static",
            )
        except Exception as exc:
            raise UnsupportedSharedModelScope(
                f"static_structural 映射失败: {exc}"
            ) from exc
        return (
            resolved.setup,
            tuple(int(x) for x in resolved.active_body_ids),
            tuple(resolved.audits),
        )

    material = case.materials[0]
    try:
        active_ids, body_audit = resolve_body_selector(
            case, material.target, inventory
        )
        if not active_ids:
            raise UnsupportedSharedModelScope(
                f"{material.target} 未解析到任何实体"
            )
        assert_active_bodies_not_suppressed(inventory, active_ids, material.target)
        fixed_ids, fixed_audit = resolve_face_selector(
            case, case.supports[0].target, inventory
        )
    except UnsupportedSharedModelScope:
        raise
    except Exception as exc:
        raise UnsupportedSharedModelScope(
            f"static_structural 选择器映射失败: {exc}"
        ) from exc
    active = tuple(int(x) for x in active_ids)
    _assert_faces_on_active(
        tuple(int(x) for x in fixed_ids),
        active,
        inventory,
        case.supports[0].target,
    )
    try:
        gravity, forces, pressures, load_audits = (
            _build_static_side_for_default_material(case, inventory, active)
        )
    except Exception as exc:
        raise UnsupportedSharedModelScope(
            f"static_structural 载荷映射失败: {exc}"
        ) from exc
    setup = MechanicalStaticLoadsSetup(
        active_body_indices=active,
        fixed_face_ids=tuple(int(x) for x in fixed_ids),
        element_size_mm=float(element_size_mm),
        gravity=gravity,
        forces=forces,
        pressures=pressures,
        result_prefix="static",
        material=None,
    )
    setup.validate()
    audits = [body_audit, fixed_audit] + list(load_audits)
    return setup, active, tuple(audits)


def _build_steady(
    case: CaseSpec,
    inventory: dict[str, Any],
    material_override: SharedMaterialOverride | None,
    element_size_mm: float,
):
    thermal_case = case.model_copy(
        update={"loads": [], "gravity": None, "transient_thermal": None}
    )
    try:
        resolved = build_thermal_setup_from_case(
            thermal_case,
            inventory,
            element_size_mm=float(element_size_mm),
            result_prefix="steady",
            allow_model_default_material=(material_override is None),
        )
    except Exception as exc:
        raise UnsupportedSharedModelScope(
            f"steady_thermal 映射失败: {exc}"
        ) from exc
    return (
        resolved.setup,
        tuple(int(x) for x in resolved.active_body_ids),
        tuple(resolved.audits),
        resolved,
    )


def _build_transient(
    case: CaseSpec,
    inventory: dict[str, Any],
    material_override: SharedMaterialOverride | None,
    element_size_mm: float,
):
    transient_case = case.model_copy(update={"loads": [], "gravity": None})
    try:
        resolved = build_transient_thermal_setup_from_case(
            transient_case,
            inventory,
            element_size_mm=float(element_size_mm),
            result_prefix="transient",
            allow_model_default_material=(material_override is None),
        )
    except Exception as exc:
        raise UnsupportedSharedModelScope(
            f"transient_thermal 映射失败: {exc}"
        ) from exc
    return (
        resolved.setup,
        tuple(int(x) for x in resolved.active_body_ids),
        tuple(resolved.audits),
        resolved,
    )


def _material_assumption(
    *,
    mode: str,
    origin: str,
    grade: str | None,
    override: SharedMaterialOverride | None,
) -> str:
    if override is None:
        return (
            "材料：保持导入模型默认材料不变（material_mode=model_default_unmodified）；"
            f"已显式 allow_model_default_material=True，grade={grade!r} 仅作标签，"
            "E/nu/rho/k/cp/α 均以真实求解回读为准。"
        )
    values = override.as_dict()
    parts = []
    if "youngs_modulus_Pa" in values:
        parts.append(f"E={values['youngs_modulus_Pa']:.12g} Pa")
    if "poisson_ratio" in values:
        parts.append(f"ν={values['poisson_ratio']:.12g}")
    if "density_kg_m3" in values:
        parts.append(f"ρ={values['density_kg_m3']:.12g} kg/m³")
    if "thermal_conductivity_W_mK" in values:
        parts.append(f"k={values['thermal_conductivity_W_mK']:.12g} W/(m·K)")
    if "specific_heat_J_kgK" in values:
        parts.append(f"cp={values['specific_heat_J_kgK']:.12g} J/(kg·K)")
    source = (
        f"由材质库 grade={grade!r} 解析（config/material_library.yaml）"
        if origin == "library"
        else f"显式材料属性（grade={grade!r} 仅作标签）"
    )
    return (
        f"材料：{source}，在唯一共享 Engineering Data 材料上原地覆盖统一单材料卡 "
        + ", ".join(parts)
        + f"（label={override.label}，material_mode={mode}）；"
        "热膨胀系数 α 不在契约属性中，保持导入模型默认值并在回读中记录；"
        "全部共享分析使用同一材料卡。"
    )


def _load_summary(static: MechanicalStaticLoadsSetup) -> str:
    parts = []
    if static.gravity is not None:
        parts.append(
            "gravity acceleration="
            + str(float(static.gravity.acceleration_m_s2))
            + " m/s² direction="
            + str(list(static.gravity.acceleration_vector_m_s2()))
        )
    if static.forces:
        parts.append(
            "forces=["
            + ", ".join(
                f"faces={list(force.face_ids)} vector_N={list(force.vector_N)}"
                for force in static.forces
            )
            + "]"
        )
    if static.pressures:
        parts.append(
            "pressures=["
            + ", ".join(
                f"faces={list(pressure.face_ids)} magnitude_Pa={pressure.magnitude_Pa}"
                for pressure in static.pressures
            )
            + "]"
        )
    return "；".join(parts) if parts else "none"


def build_shared_model_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
    allow_model_default_material: bool = False,
) -> ResolvedSharedModelCase:
    """Validate a shared-model group case and build its combined setup."""

    if not _is_finite_number(element_size_mm) or float(element_size_mm) <= 0.0:
        raise UnsupportedSharedModelScope(
            f"element_size_mm 必须是有限正数，实际为 {element_size_mm!r}"
        )
    kinds = _extract_kinds(case)
    _validate_scope(case, kinds)
    template_name = shared_model_template_name(kinds)
    has_static = "static_structural" in kinds
    has_steady = "steady_thermal" in kinds
    has_transient = "transient_thermal" in kinds
    has_thermal = has_steady or has_transient
    has_modal = "modal" in kinds

    material_override, material_mode, material_origin, material_grade = (
        _resolve_material(
            case,
            kinds,
            allow_model_default_material=allow_model_default_material,
        )
    )

    static_setup: MechanicalStaticLoadsSetup | None = None
    steady_resolved = None
    transient_resolved = None
    audit_list: list[SelectionAudit] = []
    active_candidates: list[tuple[str, tuple[int, ...]]] = []
    fixed_candidates: list[tuple[str, tuple[int, ...]]] = []

    if has_static:
        static_setup, static_active, static_audits = _build_static(
            case, inventory, material_override, float(element_size_mm)
        )
        audit_list.extend(static_audits)
        active_candidates.append(("static_structural", static_active))
        fixed_candidates.append(
            ("static_structural", tuple(static_setup.fixed_face_ids))
        )

    if has_steady:
        steady_setup, steady_active, steady_audits, steady_resolved = _build_steady(
            case, inventory, material_override, float(element_size_mm)
        )
        audit_list.extend(steady_audits)
        active_candidates.append(("steady_thermal", steady_active))
        fixed_candidates.append(
            ("steady_thermal", tuple(steady_setup.temperature_face_ids))
        )

    if has_transient:
        transient_setup, transient_active, transient_audits, transient_resolved = (
            _build_transient(
                case, inventory, material_override, float(element_size_mm)
            )
        )
        audit_list.extend(transient_audits)
        active_candidates.append(("transient_thermal", transient_active))
        fixed_candidates.append(
            ("transient_thermal", tuple(transient_setup.temperature_face_ids))
        )

    if not active_candidates:
        raise UnsupportedSharedModelScope(
            "shared_model 至少需要一个静态/热分析来确定活动体与边界"
        )
    active_ids = active_candidates[0][1]
    for label, candidate in active_candidates[1:]:
        if tuple(candidate) != tuple(active_ids):
            raise UnsupportedSharedModelScope(
                f"共享模型活动体不一致: {active_candidates[0][0]}={list(active_ids)} "
                f"{label}={list(candidate)}"
            )
    fixed_ids = fixed_candidates[0][1]
    for label, candidate in fixed_candidates[1:]:
        if tuple(candidate) != tuple(fixed_ids):
            raise UnsupportedSharedModelScope(
                f"共享模型固定面不一致: {fixed_candidates[0][0]}={list(fixed_ids)} "
                f"{label}={list(candidate)}"
            )

    # Invariant cross-checks: the sub-resolvers derive these from the same case.
    if material_override is not None:
        if static_setup is not None and static_setup.material is not None:
            smat = static_setup.material
            expected = (
                float(material_override.youngs_modulus_Pa),
                float(material_override.poisson_ratio),
                float(material_override.density_kg_m3),
            )
            actual = (
                float(smat.youngs_modulus_Pa),
                float(smat.poisson_ratio),
                float(smat.density_kg_m3),
            )
            if actual != expected:
                raise UnsupportedSharedModelScope(
                    f"static 材料属性与共享材料卡不一致: {actual} vs {expected}"
                )
        if steady_resolved is not None:
            tover = steady_resolved.thermal_property_override
            if tover is None:
                raise UnsupportedSharedModelScope(
                    "显式材料模式下 steady_thermal 未生成 k/cp 热物性覆盖"
                )
            if (
                float(tover.thermal_conductivity_W_mK)
                != float(material_override.thermal_conductivity_W_mK)
                or float(tover.specific_heat_J_kgK)
                != float(material_override.specific_heat_J_kgK)
            ):
                raise UnsupportedSharedModelScope(
                    "steady_thermal 热物性与共享材料卡不一致: "
                    f"k={tover.thermal_conductivity_W_mK}, cp={tover.specific_heat_J_kgK}"
                )
        if transient_resolved is not None:
            m_override = transient_resolved.material_override
            if m_override is None:
                raise UnsupportedSharedModelScope(
                    "显式材料模式下 transient_thermal 未生成 rho/k/cp 材料覆盖"
                )
            if (
                float(m_override.density_kg_m3)
                != float(material_override.density_kg_m3)
                or float(m_override.thermal_conductivity_W_mK)
                != float(material_override.thermal_conductivity_W_mK)
                or float(m_override.specific_heat_J_kgK)
                != float(material_override.specific_heat_J_kgK)
            ):
                raise UnsupportedSharedModelScope(
                    "transient_thermal 材料属性与共享材料卡不一致: "
                    f"rho={m_override.density_kg_m3}, "
                    f"k={m_override.thermal_conductivity_W_mK}, "
                    f"cp={m_override.specific_heat_J_kgK}"
                )

    modal_config = (
        SharedModalConfig(
            maximum_modes=DEFAULT_SHARED_MODEL_MODAL_MODES,
            result_prefix="modal",
        )
        if has_modal
        else None
    )
    setup = SharedModelSetup(
        kinds=tuple(kinds),
        template_name=template_name,
        active_body_indices=tuple(int(x) for x in active_ids),
        fixed_face_ids=tuple(int(x) for x in fixed_ids),
        element_size_mm=float(element_size_mm),
        suppress_inactive_bodies=True,
        result_prefix="shared_model",
        material=material_override,
        static=static_setup,
        steady_thermal=(
            steady_resolved.setup if steady_resolved is not None else None
        ),
        transient_thermal=(
            transient_resolved.setup if transient_resolved is not None else None
        ),
        modal=modal_config,
    )
    setup.validate()

    assumptions: list[str] = [
        _material_assumption(
            mode=material_mode,
            origin=material_origin,
            grade=material_grade,
            override=material_override,
        ),
        (
            f"共享模型组：kinds={list(kinds)}，Workbench 基础模板 {template_name!r}；"
            "同一 Workbench 项目/Mechanical Model 内共享 Geometry、Engineering Data/材料与 "
            "Model(Mesh)；各分析独立设置边界、独立求解并分块汇总；"
            "不建立任何结果传递链接（无 Imported* 对象；Modal InitialCondition 的 "
            "PreStress/ModalEnvironment 链接保持 None）。"
        ),
    ]
    if has_static or has_modal:
        assumptions.append(
            f"固定支撑：supports 解析出的面 ID {list(fixed_ids)} 分别加到 "
            + "、".join(
                name
                for name, present in (
                    ("static_structural", has_static),
                    ("modal", has_modal),
                )
                if present
            )
            + " 各自的 Analysis 上作为 Fixed Support（各分析独立边界对象）。"
        )
    if has_thermal:
        thermal_setup = (
            steady_resolved.setup
            if steady_resolved is not None
            else transient_resolved.setup
        )
        assert thermal_setup is not None
        source_text = (
            f"体热源 {thermal_setup.body_heat_power_W:.12g} W（体积 {thermal_setup.body_volume_m3:.12g} m³，"
            f"q'''={thermal_setup.heat_generation_W_m3:.12g} W/m³）"
            if thermal_setup.body_heat_power_W is not None
            else f"面热流 {thermal_setup.heat_flow_W:.12g} W 施加于面 {list(thermal_setup.heat_flow_face_ids)}"
        )
        convection_text = (
            f"；对流域面 {list(thermal_setup.convection_face_ids)}，h={thermal_setup.film_coefficient_W_m2K:.12g} W/(m²·K)，"
            f"环境温度 {thermal_setup.ambient_C:.12g} °C"
            if thermal_setup.film_coefficient_W_m2K is not None
            else "；未启用对流"
        )
        assumptions.append(
            f"热边界（稳态/瞬态共用空间边界）：定温面 ID {list(thermal_setup.temperature_face_ids)} 保持 "
            f"{thermal_setup.temperature_C:.12g} °C（来自 thermal.ambient_C）；{source_text}"
            f"{convection_text}；其余活动体面 {list(thermal_setup.insulated_face_ids)} 显式绝热；"
            "无辐射、无接触热阻。"
        )
    if has_static and static_setup is not None:
        assumptions.append(
            "static_structural 载荷：" + _load_summary(static_setup) + "。"
        )
    if has_transient and transient_resolved is not None:
        tsetup = transient_resolved.setup
        history_notes = []
        if tsetup.source_history:
            history_notes.append("source_history 已作为热源时间表写入 Tabular Field")
        if tsetup.sink_temperature_history:
            history_notes.append("sink_temperature_history 已覆盖定温面常数温度")
        if tsetup.convection_ambient_history:
            history_notes.append("convection_ambient_history 已覆盖对流环境温度")
        if tsetup.convection_coefficient_history:
            history_notes.append("convection_coefficient_history 已覆盖对流膜系数")
        assumptions.append(
            f"transient_thermal 独立运行（无稳态上游）：end_time_s={tsetup.end_time_s:.12g} s，"
            f"time_step_s={tsetup.time_step_s:.12g} s，"
            f"initial_temperature_C={tsetup.initial_temperature_C:.12g} °C；"
            + ("；".join(history_notes) if history_notes else "使用常数边界值")
            + "。"
        )
    if has_modal:
        assumptions.append(
            f"modal 独立模态（无预应力）：MaximumModesToFind={DEFAULT_SHARED_MODEL_MODAL_MODES}；"
            "InitialCondition 的 PreStressEnvironmentModalIC 等结果传递链接必须保持 None。"
        )
    if case.mesh is not None:
        assumptions.append(
            f"网格：case.mesh.decision={case.mesh.decision!r}；共享网格设置由调用方解析为 "
            "MeshOptions 传给 render_shared_model_setup，全部共享分析只执行一次 GenerateMesh；"
            f"全局单元尺寸 element_size_mm={float(element_size_mm):.12g} mm。"
        )
    assumptions.append(
        "范围：线性静力 + 稳态热 + 瞬态热 + 独立模态的基础共享模型组；"
        "单材料、单固定面选择、单热源；无结果传递、无接触/螺栓、无塑性/动态/疲劳/拓扑、"
        "无温度相关材料。"
    )

    return ResolvedSharedModelCase(
        setup=setup,
        template_name=template_name,
        active_body_ids=tuple(int(x) for x in active_ids),
        audits=_dedupe_audits(audit_list),
        assumptions=tuple(assumptions),
    )
