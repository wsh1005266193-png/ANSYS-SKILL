"""Contract-driven static loads resolver: gravity, multiple forces and pressure.

Pure mapping from :class:`CaseSpec` plus an observed Mechanical geometry
inventory to :class:`MechanicalStaticLoadsSetup`.  Selection-rule resolution is
reused from :mod:`cae_auto.planning.static_resolver`; the verified narrow scope
is widened only along the paths measured live in ``G2_static_loads`` (g01-g05):

* exactly one fixed support;
* one explicit-property material (E/nu/rho) applied to its resolved bodies;
* zero or more ``force`` loads (each target resolved through ``selection_rules``);
* zero or more ``pressure`` loads with strictly positive ``value_Pa``;
* optional ``gravity`` with a finite positive acceleration and non-zero
  physical pull direction.

Gravity semantics: ``case.gravity.direction`` is the physical direction in
which gravity pulls the body.  :class:`GravityLoad` normalises it and
:func:`cae_auto.ansys.mechanical_static_loads.render_mechanical_static_loads_setup`
hands the physical vector to the generated script, which stores the negated
triplet in EarthGravity's raw component fields because v252 raw field outputs
read back the negative of the applied physical acceleration (verified live in
g01/g02/g05).  This resolver therefore keeps ``direction`` verbatim and never
pre-negates it.

Anything outside this scope (thermal, bolts, random vibration, shock, moment
loads, multiple materials, missing property data) raises explicitly; nothing
is silently ignored.  This module performs no I/O and no solver launch.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.mechanical_static_loads import (
    ForceLoad,
    GravityLoad,
    MechanicalStaticLoadsSetup,
    PressureLoad,
)
from cae_auto.contract.models import CaseSpec

from .static_resolver import (
    MissingExplicitMaterialProperties,
    SelectionAudit,
    SelectionResolutionError,
    StaticMappingError,
    UnsupportedStaticScope,
    resolve_body_selector,
    resolve_face_selector,
)


class InvalidStaticLoadValue(StaticMappingError):
    """A load value is outside the physically verified static-loads scope."""


@dataclass(frozen=True)
class ResolvedStaticLoadsCase:
    """Resolved setup plus selection evidence.

    ``audits`` order: material target bodies, fixed support target, then one
    audit per entry of ``case.loads`` in input order (force and pressure).
    """

    setup: MechanicalStaticLoadsSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]


def _material_label(case: CaseSpec) -> str:
    """Return an ASCII label of at most 64 characters for the material override."""
    grade = case.materials[0].grade
    if grade and grade.isascii() and 1 <= len(grade) <= 64:
        return grade
    stem = re.sub(r"[^A-Za-z0-9_]", "_", case.case_id)
    if not stem or not stem[0].isalnum():
        stem = "case_" + stem
    return stem[:59] + "_mat1"


def _assert_faces_on_active_bodies(
    face_ids: tuple[int, ...],
    active_body_ids: tuple[int, ...],
    inventory: dict[str, Any],
    selector: str,
) -> None:
    """Reject selections on suppressed bodies instead of letting Mechanical drop them."""
    owners: dict[int, int] = {}
    for body in inventory["bodies"]:
        for face in body.get("faces", []):
            owners[face["id"]] = body["index"]
    active = set(active_body_ids)
    foreign = [face_id for face_id in face_ids if owners.get(face_id) not in active]
    if foreign:
        raise SelectionResolutionError(
            f"{selector} 选中了未激活实体上的面: {foreign}；active_bodies={sorted(active)}"
        )


def build_static_loads_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    result_prefix: str = "static_loads",
) -> ResolvedStaticLoadsCase:
    """Map gravity / force / pressure scope; fail explicitly on everything else."""
    unsupported: list[str] = []
    if case.requested_metrics:
        unsupported.append("requested_metrics")
    if case.thermal is not None:
        unsupported.append("thermal")
    if case.bolts:
        unsupported.append("bolts")
    if case.random_vibration is not None:
        unsupported.append("random_vibration")
    if case.shock is not None:
        unsupported.append("shock")
    if unsupported:
        raise UnsupportedStaticScope(
            "当前静力载荷映射不支持这些输入，不能静默忽略: " + ", ".join(unsupported)
        )

    if len(case.materials) != 1:
        raise UnsupportedStaticScope(
            f"当前只支持单材料；收到 {len(case.materials)} 个 materials 条目，多材料分配尚未验证"
        )
    material = case.materials[0]
    if material.properties is None:
        raise MissingExplicitMaterialProperties(
            "当前需要显式 material.properties(E/nu/rho)；牌号库映射尚未实现，不能静默用默认钢材"
        )
    props = material.properties
    unapplied_material_fields = [
        name
        for name in (
            "thermal_conductivity_W_mK",
            "specific_heat_J_kgK",
            "yield_strength_Pa",
            "ultimate_strength_Pa",
        )
        if getattr(props, name) is not None
    ]
    if unapplied_material_fields:
        raise UnsupportedStaticScope(
            "当前静力载荷映射只应用 E/nu/rho，不能静默忽略已给材料字段: "
            + ", ".join(unapplied_material_fields)
        )

    unsupported_load_types = sorted(
        {load.type for load in case.loads if load.type not in ("force", "pressure")}
    )
    if unsupported_load_types:
        raise UnsupportedStaticScope(
            "当前静力载荷映射只支持 force/pressure；收到未支持的载荷类型: "
            + ", ".join(unsupported_load_types)
        )

    if len(case.supports) != 1:
        raise UnsupportedStaticScope(
            f"当前只支持一个固定支撑条目；收到 {len(case.supports)} 个"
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
            raise InvalidStaticLoadValue(f"gravity 非法: {exc}") from exc

    for load in case.loads:
        if load.type == "pressure":
            value = float(load.value_Pa)
            if not math.isfinite(value) or value <= 0:
                raise InvalidStaticLoadValue(
                    f"pressure {load.target!r} value_Pa 必须是有限正数（负压/零压未验证）；"
                    f"收到 {load.value_Pa!r}"
                )

    active_bodies, body_audit = resolve_body_selector(case, material.target, inventory)
    if not active_bodies:
        raise SelectionResolutionError(f"{material.target} 未解析到任何实体")
    active_ids = tuple(active_bodies)

    fixed_ids, fixed_audit = resolve_face_selector(case, case.supports[0].target, inventory)
    _assert_faces_on_active_bodies(
        tuple(fixed_ids), active_ids, inventory, case.supports[0].target
    )

    forces: list[ForceLoad] = []
    pressures: list[PressureLoad] = []
    audits: list[SelectionAudit] = [body_audit, fixed_audit]
    for load in case.loads:
        if load.type == "force":
            ids, audit = resolve_face_selector(case, load.target, inventory)
            _assert_faces_on_active_bodies(tuple(ids), active_ids, inventory, load.target)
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
            audits.append(audit)
        elif load.type == "pressure":
            ids, audit = resolve_face_selector(case, load.target, inventory)
            _assert_faces_on_active_bodies(tuple(ids), active_ids, inventory, load.target)
            pressures.append(
                PressureLoad(face_ids=tuple(ids), magnitude_Pa=float(load.value_Pa))
            )
            audits.append(audit)
        else:  # pragma: no cover - guarded by unsupported_load_types above
            raise UnsupportedStaticScope(f"未支持的载荷类型: {load.type!r}")

    override = SingleMaterialOverride(
        label=_material_label(case),
        youngs_modulus_Pa=float(props.youngs_modulus_Pa),
        poisson_ratio=float(props.poisson_ratio),
        density_kg_m3=float(props.density_kg_m3),
    )
    setup = MechanicalStaticLoadsSetup(
        active_body_indices=active_ids,
        fixed_face_ids=tuple(fixed_ids),
        element_size_mm=element_size_mm,
        gravity=gravity,
        forces=tuple(forces),
        pressures=tuple(pressures),
        result_prefix=result_prefix,
        material=override,
    )
    setup.validate()
    return ResolvedStaticLoadsCase(setup=setup, active_body_ids=active_ids, audits=tuple(audits))
