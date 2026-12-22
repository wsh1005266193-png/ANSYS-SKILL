"""Contract-driven multi-material static resolver.

Maps a ``CaseSpec`` whose ``materials`` list has at least two entries with
explicit constant isotropic linear elastic properties (E, nu, rho) onto the
verified :class:`cae_auto.ansys.materials_import.MultiMaterialStaticSetup`.

Deliberately narrower than the full contract:

* every material target must be a body selector (``body_ids`` or ``body_name``)
  mapped through ``case.selection_rules`` against a real Mechanical geometry
  inventory;
* each material needs explicit E/nu/rho properties; grade-only entries and
  extra unsupported property fields are rejected, never silently ignored;
* exactly one fixed support (one face selector) and exactly one force load
  (one face selector) are accepted;
* the union of material-targeted bodies becomes the active set, every active
  body must be owned by exactly one material entry, and other inventory bodies
  are left inactive (suppressed by the generated Mechanical script);
* fixed/force faces must belong to active bodies.

Material names are derived deterministically from the user grade (or from
``case_id`` when no usable grade exists), sanitized to ASCII and validated with
``LinearElasticMaterial`` / ``MultiMaterialStaticSetup``.  The resulting
name <-> selector <-> body mapping is preserved in the resolved record.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.materials_import import LinearElasticMaterial, MultiMaterialStaticSetup
from cae_auto.ansys.mechanical_static_loads import ForceLoad, GravityLoad, PressureLoad
from cae_auto.contract.models import CaseSpec, MaterialSpec, StructuralProperties
from cae_auto.materials import MaterialLibraryError, resolve_structural_material
from cae_auto.planning.scope_guard import unsupported_top_level_fields
from cae_auto.planning.static_resolver import (
    MissingExplicitMaterialProperties,
    SelectionAudit,
    SelectionResolutionError,
    StaticMappingError,
    UnsupportedStaticScope,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)

# Kept in sync with materials_import.LinearElasticMaterial.validate(); that
# validator remains the final authority and is invoked for every derived name.
_RESERVED_MATERIAL_NAMES = frozenset({"structural steel"})
_MAX_MATERIAL_NAME_LENGTH = 64
_OPTIONAL_UNSUPPORTED_PROPERTIES = (
    "thermal_conductivity_W_mK",
    "specific_heat_J_kgK",
    "yield_strength_Pa",
    "ultimate_strength_Pa",
)


class MultiMaterialMappingError(StaticMappingError):
    """Base class for multi-material resolver mapping errors."""


class UnsupportedMaterialProperties(MultiMaterialMappingError):
    """A material supplies property fields that this linear-elastic path cannot model."""


class InvalidMaterialPropertyValue(MultiMaterialMappingError):
    """E/nu/rho is missing, non-finite, or outside the physical domain."""


class MaterialNameError(MultiMaterialMappingError):
    """A deterministic ASCII material name could not be derived or validated."""


class BodyMaterialConflictError(MultiMaterialMappingError):
    """Two material entries resolve to the same body index."""


@dataclass(frozen=True)
class ResolvedMultiMaterialStaticCase:
    """Resolver output: validated solver setup plus full selection audit trail."""

    setup: MultiMaterialStaticSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    material_names_by_selector: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly summary (does not embed the Mechanical script)."""
        return {
            "case_materials": [
                {
                    "name": material.name,
                    "youngs_modulus_Pa": material.youngs_modulus_Pa,
                    "poisson_ratio": material.poisson_ratio,
                    "density_kg_m3": material.density_kg_m3,
                }
                for material in self.setup.materials
            ],
            "body_materials": [
                {"body_index": index, "material": name} for index, name in self.setup.body_materials
            ],
            "material_names_by_selector": [
                {"selector": selector, "material": name} for selector, name in self.material_names_by_selector
            ],
            "active_body_ids": list(self.active_body_ids),
            "fixed_face_ids": list(self.setup.fixed_face_ids),
            "force_face_ids": list(self.setup.force_face_ids),
            "force_vector_N": list(self.setup.force_vector_N),
            "gravity": (
                None
                if self.setup.gravity is None
                else {
                    "acceleration_m_s2": self.setup.gravity.acceleration_m_s2,
                    "direction": list(self.setup.gravity.direction),
                }
            ),
            "forces": [
                {"face_ids": list(f.face_ids), "vector_N": list(f.vector_N)}
                for f in self.setup.forces
            ],
            "pressures": [
                {"face_ids": list(p.face_ids), "magnitude_Pa": p.magnitude_Pa}
                for p in self.setup.pressures
            ],
            "element_size_mm": self.setup.element_size_mm,
            "result_prefix": self.setup.result_prefix,
            "audits": [asdict(audit) | {"resolved_ids": list(audit.resolved_ids)} for audit in self.audits],
        }


def _sanitize_component(text: str) -> str:
    """ASCII-safe component matching LinearElasticMaterial's alphabet, or ''."""
    chars: list[str] = []
    for ch in text:
        if ch.isascii() and (ch.isalnum() or ch in "_.- "):
            chars.append(ch)
        else:
            chars.append("_")
    slug = "".join(chars)
    slug = re.sub(r"_+", "_", slug)
    slug = re.sub(r" +", " ", slug)
    slug = slug.strip(" _.-").rstrip()
    if len(slug) > _MAX_MATERIAL_NAME_LENGTH:
        slug = slug[:_MAX_MATERIAL_NAME_LENGTH].rstrip(" _.-")
    if not slug or not slug.isascii() or not slug[0].isalnum():
        return ""
    return slug


def _with_suffix(base: str, suffix: str) -> str:
    keep = _MAX_MATERIAL_NAME_LENGTH - len(suffix)
    if keep <= 0:
        raise MaterialNameError(f"材料名后缀过长: {suffix!r}")
    trimmed = base[:keep].rstrip(" _.-")
    if not trimmed:
        raise MaterialNameError(f"材料名基干为空，无法追加后缀: base={base!r} suffix={suffix!r}")
    return trimmed + suffix


def derive_material_name(
    case_id: str,
    grade: str | None,
    ordinal: int,
    used_casefold: set[str] | frozenset[str] = frozenset(),
) -> str:
    """Derive one deterministic ASCII-safe material name.

    ``ordinal`` is the 1-based position in ``case.materials``.  A usable ASCII
    grade is kept verbatim after sanitizing disallowed characters; otherwise a
    fallback ``<case_id>_mat<ordinal>`` is used.  Reserved names, collisions
    with ``used_casefold`` (case-insensitive), and over-length names receive a
    deterministic suffix.  Uniqueness among its own materials is re-checked by
    ``derive_material_names`` and finally by ``MultiMaterialStaticSetup``.
    """
    if isinstance(ordinal, bool) or not isinstance(ordinal, int) or ordinal < 1:
        raise ValueError(f"ordinal 必须是从 1 开始的正整数，实际 {ordinal!r}")
    case_slug = _sanitize_component(case_id) or "case"
    fallback = _with_suffix(case_slug, f"_mat{ordinal}")
    base = _sanitize_component(grade) if isinstance(grade, str) else ""
    if not base:
        base = fallback
    elif base.casefold() in _RESERVED_MATERIAL_NAMES:
        prefixed = _sanitize_component(f"{case_slug}_{base}")
        base = prefixed if prefixed and prefixed.casefold() not in _RESERVED_MATERIAL_NAMES else fallback
    candidate = base
    bump = ordinal
    while candidate.casefold() in used_casefold or candidate.casefold() in _RESERVED_MATERIAL_NAMES:
        suffix = f"_mat{ordinal}" if bump == ordinal else f"_mat{ordinal}_{bump}"
        candidate = _with_suffix(base, suffix)
        bump += 1
        if bump > 10000:  # pragma: no cover - defensive guard
            raise MaterialNameError(f"无法为材料 {grade!r} 生成唯一名称")
    if not _is_valid_material_name(candidate):
        raise MaterialNameError(f"推导出的材料名不符合 LinearElasticMaterial 规则: {candidate!r}")
    return candidate


def _is_valid_material_name(name: str) -> bool:
    try:
        LinearElasticMaterial(name, 1.0, 0.0, 1.0).validate()
    except ValueError:
        return False
    return True


def derive_material_names(case_id: str, materials: list[MaterialSpec] | tuple[MaterialSpec, ...]) -> tuple[str, ...]:
    """Return case-order, case-insensitively unique ASCII-safe material names."""
    if not materials:
        raise ValueError("materials 不能为空")
    used: set[str] = set()
    names: list[str] = []
    for ordinal, material in enumerate(materials, start=1):
        name = derive_material_name(case_id, material.grade, ordinal, used)
        if name.casefold() in used:
            raise MaterialNameError(f"材料名仍然重复: {name!r}")
        used.add(name.casefold())
        names.append(name)
    return tuple(names)


def _finite_number(value: object, *, label: str, selector: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InvalidMaterialPropertyValue(
            f"材料 {selector!r} 的 {label} 必须是数值，实际 {value!r}"
        )
    number = float(value)
    if not math.isfinite(number):
        raise InvalidMaterialPropertyValue(f"材料 {selector!r} 的 {label} 必须是有限数，实际 {value!r}")
    return number


def _validated_properties(
    material: MaterialSpec, name: str
) -> tuple[float, float, float]:
    try:
        resolved = resolve_structural_material(material)
    except MaterialLibraryError as exc:
        raise MissingExplicitMaterialProperties(str(exc)) from exc
    props: StructuralProperties = resolved.properties
    unsupported = [field for field in _OPTIONAL_UNSUPPORTED_PROPERTIES if getattr(props, field, None) is not None]
    if unsupported:
        raise UnsupportedMaterialProperties(
            f"材料 {material.target!r} ({name!r}) 仅支持常物性线弹性 E/nu/rho；"
            f"以下字段不支持且不能静默忽略: {', '.join(unsupported)}"
        )
    missing = [
        field
        for field in ("youngs_modulus_Pa", "poisson_ratio", "density_kg_m3")
        if getattr(props, field, None) is None
    ]
    if missing:
        raise InvalidMaterialPropertyValue(
            f"材料 {material.target!r} ({name!r}) 缺少必填属性: {', '.join(missing)}"
        )
    youngs = _finite_number(props.youngs_modulus_Pa, label="youngs_modulus_Pa", selector=material.target)
    poisson = _finite_number(props.poisson_ratio, label="poisson_ratio", selector=material.target)
    density = _finite_number(props.density_kg_m3, label="density_kg_m3", selector=material.target)
    if youngs <= 0:
        raise InvalidMaterialPropertyValue(f"材料 {material.target!r} 的 youngs_modulus_Pa 必须大于 0，实际 {youngs!r}")
    if not (-1.0 < poisson < 0.5):
        raise InvalidMaterialPropertyValue(f"材料 {material.target!r} 的 poisson_ratio 必须在 (-1, 0.5)，实际 {poisson!r}")
    if density <= 0:
        raise InvalidMaterialPropertyValue(f"材料 {material.target!r} 的 density_kg_m3 必须大于 0，实际 {density!r}")
    return youngs, poisson, density


def _face_body_index(inventory: dict[str, Any]) -> dict[int, int]:
    mapping: dict[int, int] = {}
    for body in inventory.get("bodies", []):
        body_index = body.get("index")
        for face in body.get("faces", []):
            face_id = face.get("id")
            if isinstance(face_id, int) and not isinstance(face_id, bool):
                mapping[face_id] = body_index
    return mapping


def _require_faces_on_active_bodies(
    face_ids: tuple[int, ...] | list[int], *, label: str, active_body_ids: set[int], inventory: dict[str, Any]
) -> None:
    owners = _face_body_index(inventory)
    for face_id in face_ids:
        owner = owners.get(face_id)
        if owner is None:
            raise SelectionResolutionError(f"{label} 面 {face_id} 不在 inventory 中")
        if owner not in active_body_ids:
            raise SelectionResolutionError(
                f"{label} 面 {face_id} 属于未激活实体 {owner}；多材料活动实体为 {sorted(active_body_ids)}，"
                "边界条件不能落在被抑制的体上"
            )


def build_multimaterial_static_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    result_prefix: str = "multi_material_static",
) -> ResolvedMultiMaterialStaticCase:
    """Map a multi-material linear static CaseSpec onto MultiMaterialStaticSetup.

    All inputs outside the verified scope raise explicit subclasses of
    :class:`cae_auto.planning.static_resolver.StaticMappingError`.
    """
    unsupported = unsupported_top_level_fields(case, {"loads", "gravity"})
    if unsupported:
        raise UnsupportedStaticScope(
            "多材料静力映射不支持这些输入，不能静默忽略: " + ", ".join(unsupported)
        )
    if len(case.materials) < 2:
        raise UnsupportedStaticScope(
            f"多材料静力映射需要至少 2 个 materials 条目；收到 {len(case.materials)} 个"
            "（单材料请输入既有 static_resolver）"
        )
    if len(case.supports) != 1:
        raise UnsupportedStaticScope(f"多材料静力映射只支持一个固定支撑条目；收到 {len(case.supports)} 个")
    unsupported_load_types = sorted(
        {load.type for load in case.loads if load.type not in ("force", "pressure")}
    )
    if unsupported_load_types:
        raise UnsupportedStaticScope(
            "多材料静力映射只支持 force/pressure；收到未支持的载荷类型: "
            + ", ".join(unsupported_load_types)
        )
    if case.gravity is None and not case.loads:
        raise UnsupportedStaticScope(
            "至少需要 gravity / force / pressure 之一；当前没有任何机械载荷"
        )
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
            raise UnsupportedStaticScope(f"gravity 非法: {exc}") from exc
    for load in case.loads:
        if load.type == "pressure":
            value = float(load.value_Pa)
            if not math.isfinite(value) or value <= 0:
                raise UnsupportedStaticScope(
                    f"pressure {load.target!r} value_Pa 必须是有限正数（负压/零压未验证）；"
                    f"收到 {load.value_Pa!r}"
                )
    if (
        not isinstance(result_prefix, str)
        or not result_prefix.isascii()
        or re.fullmatch(r"[A-Za-z0-9_]+", result_prefix) is None
    ):
        raise ValueError(f"result_prefix 只能含 ASCII 字母数字下划线且非空，实际 {result_prefix!r}")

    names = derive_material_names(case.case_id, case.materials)
    library: list[LinearElasticMaterial] = []
    selector_material_names: list[tuple[str, str]] = []
    for material, name in zip(case.materials, names):
        youngs, poisson, density = _validated_properties(material, name)
        try:
            model = LinearElasticMaterial(
                name=name,
                youngs_modulus_Pa=youngs,
                poisson_ratio=poisson,
                density_kg_m3=density,
            )
            model.validate()
        except ValueError as exc:
            raise MaterialNameError(
                f"材料 {material.target!r} 推导名 {name!r} 未通过 LinearElasticMaterial 校验: {exc}"
            ) from exc
        library.append(model)
        selector_material_names.append((material.target, name))

    audits: list[SelectionAudit] = []
    body_to_assignment: dict[int, tuple[str, str]] = {}
    body_material_pairs: list[tuple[int, str]] = []
    for material, model in zip(case.materials, library):
        body_ids, audit = resolve_body_selector(case, material.target, inventory)
        audits.append(audit)
        if not body_ids:
            raise SelectionResolutionError(f"材料 {material.target!r} 未选中任何实体")
        for body_id in body_ids:
            previous = body_to_assignment.get(body_id)
            if previous is not None:
                previous_selector, previous_name = previous
                raise BodyMaterialConflictError(
                    f"实体 {body_id} 被多个材料条目同时选中: "
                    f"{previous_selector!r}->{previous_name!r} 与 {material.target!r}->{model.name!r}；"
                    "同一实体不能同时赋两种材料"
                )
            body_to_assignment[body_id] = (material.target, model.name)
            body_material_pairs.append((body_id, model.name))

    active_ids = tuple(sorted(body_to_assignment))
    assert_active_bodies_not_suppressed(
        inventory, active_ids, ", ".join(m.target for m in case.materials)
    )
    active_set = set(active_ids)
    body_materials = tuple(sorted(body_material_pairs, key=lambda pair: pair[0]))

    fixed_ids, fixed_audit = resolve_face_selector(case, case.supports[0].target, inventory)
    audits.append(fixed_audit)
    if not fixed_ids:
        raise SelectionResolutionError(f"固定支撑 {case.supports[0].target!r} 未选中任何面")
    _require_faces_on_active_bodies(fixed_ids, label="固定支撑", active_body_ids=active_set, inventory=inventory)

    forces: list[ForceLoad] = []
    pressures: list[PressureLoad] = []
    for load in case.loads:
        if load.type not in ("force", "pressure"):
            raise UnsupportedStaticScope(
                f"多材料静力映射只支持 force/pressure 载荷；收到 {load.type!r}"
            )
        ids, load_audit = resolve_face_selector(case, load.target, inventory)
        audits.append(load_audit)
        if not ids:
            raise SelectionResolutionError(f"载荷 {load.target!r} 未选中任何面")
        _require_faces_on_active_bodies(
            ids,
            label="力载荷" if load.type == "force" else "压力载荷",
            active_body_ids=active_set,
            inventory=inventory,
        )
        if load.type == "force":
            forces.append(
                ForceLoad(
                    face_ids=tuple(int(i) for i in ids),
                    vector_N=(
                        float(load.vector_N[0]),
                        float(load.vector_N[1]),
                        float(load.vector_N[2]),
                    ),
                )
            )
        else:
            pressures.append(
                PressureLoad(
                    face_ids=tuple(int(i) for i in ids),
                    magnitude_Pa=float(load.value_Pa),
                )
            )
    legacy_force_ids = tuple(forces[0].face_ids) if forces else ()
    legacy_force_vector = (
        tuple(forces[0].vector_N) if forces else (0.0, 0.0, 0.0)
    )

    setup = MultiMaterialStaticSetup(
        materials=tuple(library),
        body_materials=body_materials,
        active_body_indices=active_ids,
        fixed_face_ids=tuple(fixed_ids),
        force_face_ids=legacy_force_ids,
        force_vector_N=legacy_force_vector,  # type: ignore[arg-type]
        gravity=gravity,
        forces=tuple(forces),
        pressures=tuple(pressures),
        element_size_mm=element_size_mm,
        result_prefix=result_prefix,
    )
    setup.validate()
    return ResolvedMultiMaterialStaticCase(
        setup=setup,
        active_body_ids=active_ids,
        audits=tuple(audits),
        material_names_by_selector=tuple(selector_material_names),
    )


__all__ = [
    "BodyMaterialConflictError",
    "InvalidMaterialPropertyValue",
    "MaterialNameError",
    "MultiMaterialMappingError",
    "ResolvedMultiMaterialStaticCase",
    "UnsupportedMaterialProperties",
    "build_multimaterial_static_setup_from_case",
    "derive_material_name",
    "derive_material_names",
]
