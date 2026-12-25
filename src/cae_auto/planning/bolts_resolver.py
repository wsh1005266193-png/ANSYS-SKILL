"""Simplified beam bolt connections for linear static assemblies (v0.8.0).

Each screw is one circular cross-section ``Beam`` connection between a hole
cylindrical face on the reference part (for example a cavity) and a coaxial
hole cylindrical face on the mobile part (for example its cover).  The two parts
are *not* bonded at their mating faces: the beam carries the relative
force/moment transfer, avoiding the excessive stiffness of a bonded face-to-face
contact.  This is a linear equivalent connection, not a thread-contact,
friction, preload or nonlinear joint model.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

from cae_auto.ansys.materials_import import LinearElasticMaterial
from cae_auto.ansys.mechanical_bolts import BeamBoltEquivalent
from cae_auto.contract.models import BoltSpec, CaseSpec
from cae_auto.planning.static_resolver import (
    MissingSelectionRule,
    SelectionAudit,
    SelectionResolutionError,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
)

# Default bolt material: 304 stainless steel (typical annealed bar values).
# User may override with ``material_properties`` or name an existing model material.
BOLT_304_MODEL_NAME = "BOLT_304_STAINLESS"
BOLT_304_E_PA = 193.0e9
BOLT_304_NU = 0.30
BOLT_304_RHO = 7930.0
_BOLT_304_ALIASES = frozenset(
    {
        "304不锈钢",
        "304",
        "sus304",
        "304ss",
        "304stainlesssteel",
        "aisi304",
        "sae304",
    }
)

DEFAULT_POSITION_TOLERANCE_MM = 0.5
DEFAULT_AXIS_ANGLE_TOLERANCE_DEG = 3.0
# A nominal screw M4 may pass through a 4.5 mm clearance hole (1.125 x nominal
# radius) and thread into a 3.3 mm tap-drill hole (0.825 x nominal radius);
# keep a conservative band around the nominal diameter.
RADIUS_MATCH_RATIO = (0.55, 1.45)


class BoltsMappingError(ValueError):
    """Base class for contract-to-simplified-bolt-connection mapping errors."""


class UnsupportedBoltsScope(BoltsMappingError):
    """The requested bolt connection is outside the simplified beam scope."""


class BoltHoleMatchError(BoltsMappingError):
    """A bolt position cannot be resolved to one cylindrical hole on each body."""


@dataclass(frozen=True)
class ResolvedBoltMaterial:
    requested_name: str
    model_name: str
    imported: bool
    youngs_modulus_Pa: float | None = None
    poisson_ratio: float | None = None
    density_kg_m3: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_name": self.requested_name,
            "model_name": self.model_name,
            "imported": self.imported,
            "youngs_modulus_Pa": self.youngs_modulus_Pa,
            "poisson_ratio": self.poisson_ratio,
            "density_kg_m3": self.density_kg_m3,
        }


@dataclass(frozen=True)
class ResolvedBoltHole:
    bolt_id: str
    reference_body_index: int
    mobile_body_index: int
    reference_face_id: int
    mobile_face_id: int
    reference_radius_raw: float | None
    mobile_radius_raw: float | None
    reference_axis_point_raw: tuple[float, float, float] | None
    mobile_axis_point_raw: tuple[float, float, float] | None
    effective_radius_mm: float
    material_model_name: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "bolt_id": self.bolt_id,
            "reference_body_index": self.reference_body_index,
            "mobile_body_index": self.mobile_body_index,
            "reference_face_id": self.reference_face_id,
            "mobile_face_id": self.mobile_face_id,
            "reference_radius_raw": self.reference_radius_raw,
            "mobile_radius_raw": self.mobile_radius_raw,
            "reference_axis_point_raw": (
                list(self.reference_axis_point_raw)
                if self.reference_axis_point_raw is not None
                else None
            ),
            "mobile_axis_point_raw": (
                list(self.mobile_axis_point_raw)
                if self.mobile_axis_point_raw is not None
                else None
            ),
            "effective_radius_mm": self.effective_radius_mm,
            "material_model_name": self.material_model_name,
        }


@dataclass(frozen=True)
class ResolvedBoltConnection:
    bolts: tuple[BeamBoltEquivalent, ...]
    materials: tuple[LinearElasticMaterial, ...]
    material_records: tuple[ResolvedBoltMaterial, ...]
    holes: tuple[ResolvedBoltHole, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "bolt_count": len(self.bolts),
            "bolts": [bolt.to_payload() for bolt in self.bolts],
            "holes": [hole.to_dict() for hole in self.holes],
            "materials": [record.to_dict() for record in self.material_records],
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
        }


def _finite_positive(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0.0
    )


def _normalize(vector: tuple[float, float, float] | list[float]) -> tuple[float, float, float]:
    norm = math.sqrt(sum(float(v) * float(v) for v in vector))
    if not math.isfinite(norm) or norm <= 1e-15:
        raise BoltHoleMatchError(f"向量不能为零/非有限: {vector!r}")
    return tuple(float(v) / norm for v in vector)  # type: ignore[return-value]


def _triple(value: object, label: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise BoltHoleMatchError(f"{label} 必须是 3 个有限数，实际 {value!r}")
    result = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)):
            raise BoltHoleMatchError(f"{label} 必须是 3 个有限数，实际 {value!r}")
        result.append(float(item))
    return tuple(result)  # type: ignore[return-value]


def _is_304_material(name: str) -> bool:
    normalized = re.sub(r"[\s_\-]+", "", name.strip()).casefold()
    return normalized in _BOLT_304_ALIASES


def _check_existing_material_name(name: str) -> str:
    text = name.strip()
    if not text:
        raise UnsupportedBoltsScope("螺栓 material 不能为空")
    if not text.isascii() or any(ord(ch) < 32 for ch in text):
        raise UnsupportedBoltsScope(
            f"非内建螺栓材质 {name!r} 若不在 304 不锈钢别名中，需提供 material_properties "
            "或使用可打印 ASCII 的模型中已有材料名"
        )
    return text


def _cylinder_candidates(
    inventory: dict[str, Any], body_index: int
) -> list[dict[str, Any]]:
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list):
        raise UnsupportedBoltsScope("inventory.bodies 缺失或不是列表")
    body = next(
        (item for item in bodies if isinstance(item, dict) and item.get("index") == body_index),
        None,
    )
    if body is None:
        raise SelectionResolutionError(
            f"inventory 中找不到 body index={body_index}；请重新运行 inventory"
        )
    faces = body.get("faces")
    if not isinstance(faces, list):
        raise UnsupportedBoltsScope(
            f"inventory body[{body_index}].faces 缺失；请重新运行 inventory"
        )
    if not any(isinstance(face, dict) and "surface_type" in face for face in faces):
        raise UnsupportedBoltsScope(
            f"inventory body[{body_index}] 缺少 v0.8.0 面几何信息（surface_type/圆柱半径/轴线）；"
            "请用当前版本重新运行 inventory，不能对旧盘点猜孔"
        )
    candidates: list[dict[str, Any]] = []
    for face in faces:
        if not isinstance(face, dict):
            continue
        kind = str(face.get("surface_type", ""))
        if "Cylinder" not in kind:
            continue
        face_id = face.get("id")
        radius = face.get("radius_raw")
        if not isinstance(face_id, int) or isinstance(face_id, bool) or face_id <= 0:
            raise UnsupportedBoltsScope(
                f"inventory body[{body_index}] 圆柱面 id 非法: {face_id!r}"
            )
        if not _finite_positive(radius):
            raise UnsupportedBoltsScope(
                f"inventory body[{body_index}] 面 {face_id} 圆柱半径缺失/非法: {radius!r}；请重新运行 inventory"
            )
        if "axis_point_raw" not in face or "axis_direction_raw" not in face:
            raise UnsupportedBoltsScope(
                f"inventory body[{body_index}] 面 {face_id} 缺少圆柱轴线信息；请重新运行 inventory"
            )
        point = _triple(face["axis_point_raw"], f"face {face_id} axis_point_raw")
        direction = _normalize(
            _triple(face["axis_direction_raw"], f"face {face_id} axis_direction_raw")
        )
        candidates.append(
            {
                "body_index": body_index,
                "face_id": int(face_id),
                "radius_raw": float(radius),
                "axis_point_raw": point,
                "axis_direction_raw": direction,
            }
        )
    return candidates


def _validate_manual_face(
    inventory: dict[str, Any], body_index: int, face_id: int, label: str
) -> dict[str, Any]:
    bodies = inventory.get("bodies")
    if not isinstance(bodies, list):
        raise UnsupportedBoltsScope("inventory.bodies 缺失或不是列表")
    body = next(
        (item for item in bodies if isinstance(item, dict) and item.get("index") == body_index),
        None,
    )
    if body is None:
        raise SelectionResolutionError(
            f"inventory 中找不到 body index={body_index}；请重新运行 inventory"
        )
    faces = [face for face in (body.get("faces") or []) if isinstance(face, dict)]
    face_ids = {face.get("id") for face in faces}
    if face_id not in face_ids:
        raise BoltHoleMatchError(
            f"{label} 手工指定 face_id={face_id} 不属于 body[{body_index}]；"
            f"该实体可用面 ID: {sorted(i for i in face_ids if isinstance(i, int))}"
        )
    return next(face for face in faces if face.get("id") == face_id)


def _manual_hole_from_face(
    bolt: BoltSpec,
    face: dict[str, Any],
    label: str,
    *,
    nominal_radius_raw: float,
    notes: list[str],
) -> dict[str, Any]:
    face_id = int(face["id"])
    surface_type = str(face.get("surface_type") or "")
    is_cylinder = "Cylinder" in surface_type
    if not is_cylinder:
        if not bolt.allow_non_cylindrical_faces:
            raise BoltHoleMatchError(
                f"{label} 手工指定 face_id={face_id} 的 surface_type={surface_type or '未知'}"
                " 不是圆柱面；如确认该面可用，请显式设置 "
                "allow_non_cylindrical_faces: true 并记录确认原因"
            )
        notes.append(
            f"{label}: face_id={face_id} surface_type={surface_type or '未知'} "
            "为非圆柱面，已显式允许（allow_non_cylindrical_faces=true）"
        )
    radius_raw = face.get("radius_raw")
    axis_point_raw = face.get("axis_point_raw")
    hole = {
        "face_id": face_id,
        "radius_raw": None,
        "axis_point_raw": None,
    }
    if is_cylinder:
        if _finite_positive(radius_raw):
            hole["radius_raw"] = float(radius_raw)
            ratio = float(radius_raw) / nominal_radius_raw
            low, high = RADIUS_MATCH_RATIO
            if ratio < low or ratio > high:
                notes.append(
                    f"{label}: face_id={face_id} 手工圆柱半径 raw={float(radius_raw):.6g} "
                    f"与名义半径 raw={nominal_radius_raw:.6g} 比例 {ratio:.4g} 超出 "
                    f"[{low}, {high}]，请复核"
                )
        else:
            notes.append(
                f"{label}: face_id={face_id} 缺少合法 radius_raw（旧盘点？），半径未回填"
            )
        if axis_point_raw is not None:
            try:
                hole["axis_point_raw"] = _triple(axis_point_raw, f"face {face_id} axis_point_raw")
            except Exception:
                notes.append(
                    f"{label}: face_id={face_id} axis_point_raw 非法，未回填"
                )
    return hole


def _match_hole(
    bolt: BoltSpec,
    body_index: int,
    inventory: dict[str, Any],
    *,
    unit_scale_raw_per_mm: float,
    position_raw: tuple[float, float, float],
    axis_direction: tuple[float, float, float],
    nominal_radius_raw: float,
) -> dict[str, Any]:
    candidates = _cylinder_candidates(inventory, body_index)
    cos_limit = math.cos(math.radians(DEFAULT_AXIS_ANGLE_TOLERANCE_DEG))
    position_tol_raw = DEFAULT_POSITION_TOLERANCE_MM * unit_scale_raw_per_mm
    radius_low = nominal_radius_raw * RADIUS_MATCH_RATIO[0]
    radius_high = nominal_radius_raw * RADIUS_MATCH_RATIO[1]
    matches: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for candidate in candidates:
        axis_dot = abs(
            sum(
                axis_direction[i] * candidate["axis_direction_raw"][i]
                for i in range(3)
            )
        )
        if axis_dot < cos_limit:
            rejected.append({**candidate, "reason": f"axis_angle_dot={axis_dot:.6f}"})
            continue
        delta = [
            position_raw[i] - candidate["axis_point_raw"][i] for i in range(3)
        ]
        along = sum(delta[i] * axis_direction[i] for i in range(3))
        perpendicular = [delta[i] - along * axis_direction[i] for i in range(3)]
        distance = math.sqrt(sum(value * value for value in perpendicular))
        if distance > position_tol_raw:
            rejected.append({**candidate, "reason": f"axis_distance={distance:.6f}"})
            continue
        radius = candidate["radius_raw"]
        if radius < radius_low or radius > radius_high:
            rejected.append(
                {
                    **candidate,
                    "reason": f"radius={radius:.6f} outside [{radius_low:.6f}, {radius_high:.6f}]",
                }
            )
            continue
        matches.append(candidate)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        options = ", ".join(
            f"face_id={m['face_id']}(r_raw={m['radius_raw']:.4g})" for m in matches
        )
        raise BoltHoleMatchError(
            f"螺栓 {bolt.id!r} 在 body[{body_index}] 找到多个候选圆柱孔面，不能猜: {options}；"
            "请调整位置/直径或先简化几何"
        )
    if rejected:
        nearest = "; ".join(
            f"face_id={r['face_id']}({r['reason']})" for r in rejected[:6]
        )
        raise BoltHoleMatchError(
            f"螺栓 {bolt.id!r} 在 body[{body_index}] 未找到符合位置/轴线/直径容差的圆柱孔面；"
            f"候选被拒原因: {nearest}"
        )
    raise BoltHoleMatchError(
        f"螺栓 {bolt.id!r} 在 body[{body_index}] 未找到圆柱孔面；"
        "请确认模型含圆柱孔、参考/移动零件选对，或用当前版本重新 inventory"
    )


def _resolve_material(
    bolt: BoltSpec,
    *,
    next_custom_index: list[int],
    imported: dict[str, LinearElasticMaterial],
    records: dict[str, ResolvedBoltMaterial],
) -> str:
    requested = bolt.material.strip()
    props = bolt.material_properties
    if props is None and _is_304_material(requested):
        model_name = BOLT_304_MODEL_NAME
        if model_name not in imported:
            imported[model_name] = LinearElasticMaterial(
                name=model_name,
                youngs_modulus_Pa=BOLT_304_E_PA,
                poisson_ratio=BOLT_304_NU,
                density_kg_m3=BOLT_304_RHO,
            )
            imported[model_name].validate()
        records.setdefault(
            requested,
            ResolvedBoltMaterial(
                requested_name=requested,
                model_name=model_name,
                imported=True,
                youngs_modulus_Pa=BOLT_304_E_PA,
                poisson_ratio=BOLT_304_NU,
                density_kg_m3=BOLT_304_RHO,
            ),
        )
        return model_name
    if props is not None:
        existing = next(
            (
                rec
                for rec in records.values()
                if rec.requested_name == requested
                and rec.imported
                and rec.youngs_modulus_Pa == float(props.youngs_modulus_Pa)
                and rec.poisson_ratio == float(props.poisson_ratio)
                and rec.density_kg_m3 == float(props.density_kg_m3)
            ),
            None,
        )
        if existing is not None:
            return existing.model_name
        next_custom_index[0] += 1
        model_name = f"BOLT_MAT_{next_custom_index[0]:02d}"
        material = LinearElasticMaterial(
            name=model_name,
            youngs_modulus_Pa=float(props.youngs_modulus_Pa),
            poisson_ratio=float(props.poisson_ratio),
            density_kg_m3=float(props.density_kg_m3),
        )
        material.validate()
        imported[model_name] = material
        records[requested + "@" + model_name] = ResolvedBoltMaterial(
            requested_name=requested,
            model_name=model_name,
            imported=True,
            youngs_modulus_Pa=float(props.youngs_modulus_Pa),
            poisson_ratio=float(props.poisson_ratio),
            density_kg_m3=float(props.density_kg_m3),
        )
        return model_name
    model_name = _check_existing_material_name(requested)
    records.setdefault(
        requested,
        ResolvedBoltMaterial(
            requested_name=requested, model_name=model_name, imported=False
        ),
    )
    return model_name


def build_bolt_connection_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
) -> ResolvedBoltConnection:
    """Resolve ``case.bolts`` to simplified beam connectors with auto hole matching."""
    if not case.bolts:
        raise UnsupportedBoltsScope("case.bolts 为空；无需构建螺栓连接")
    unit_scale_raw_per_mm = 1.0 if case.model.units == "mm" else 0.001
    audits: list[SelectionAudit] = []
    used_faces: dict[tuple[int, int], str] = {}
    bolts: list[BeamBoltEquivalent] = []
    holes: list[ResolvedBoltHole] = []
    imported: dict[str, LinearElasticMaterial] = {}
    material_records: dict[str, ResolvedBoltMaterial] = {}
    next_custom_index = [0]
    material_assumptions: list[str] = []
    manual_override_notes: list[str] = []
    for bolt in case.bolts:
        if bolt.connection != "beam":
            raise UnsupportedBoltsScope(
                f"螺栓 {bolt.id!r} 的 connection={bolt.connection!r} 尚未接入统一流水线；"
                "v1 仅支持 connection='beam' 简化等效梁连接"
            )
        missing_beam = bolt.beam_missing_requirements()
        if missing_beam:
            raise UnsupportedBoltsScope(
                f"螺栓 {bolt.id!r} 使用 connection='beam'（默认值）但缺少 "
                + "、".join(missing_beam)
            )
        if bolt.preload_N is not None:
            raise UnsupportedBoltsScope(
                f"螺栓 {bolt.id!r} 给了 preload_N；v1 简化梁等效不模拟预紧，"
                "请留空（预紧需另行真机验证）"
            )
        ref_ids, ref_audit = resolve_body_selector(case, bolt.reference_body, inventory)
        mob_ids, mob_audit = resolve_body_selector(case, bolt.mobile_body, inventory)
        audits.extend((ref_audit, mob_audit))
        if len(ref_ids) != 1:
            raise SelectionResolutionError(
                f"螺栓 {bolt.id!r} reference_body {bolt.reference_body!r} 必须解析为恰好 1 个实体，"
                f"实际 {ref_ids}"
            )
        if len(mob_ids) != 1:
            raise SelectionResolutionError(
                f"螺栓 {bolt.id!r} mobile_body {bolt.mobile_body!r} 必须解析为恰好 1 个实体，"
                f"实际 {mob_ids}"
            )
        ref_body, mob_body = int(ref_ids[0]), int(mob_ids[0])
        if ref_body == mob_body:
            raise UnsupportedBoltsScope(
                f"螺栓 {bolt.id!r} 的 reference_body 与 mobile_body 解析到同一个实体 {ref_body}；"
                "请选择两个不同的被连接零件"
            )
        assert_active_bodies_not_suppressed(inventory, [ref_body], bolt.reference_body)
        assert_active_bodies_not_suppressed(inventory, [mob_body], bolt.mobile_body)

        effective_diameter_mm = bolt.effective_diameter_mm or bolt.diameter_mm
        nominal_diameter_mm = bolt.diameter_mm or bolt.effective_diameter_mm
        if effective_diameter_mm is None or nominal_diameter_mm is None:
            raise UnsupportedBoltsScope(
                f"螺栓 {bolt.id!r} 需要 diameter_mm 或 effective_diameter_mm"
            )
        axis_direction = _normalize(bolt.axis)
        position_raw = tuple(
            float(v) * unit_scale_raw_per_mm for v in bolt.position_mm
        )
        nominal_radius_raw = float(nominal_diameter_mm) / 2.0 * unit_scale_raw_per_mm
        if nominal_radius_raw <= 0.0 or not math.isfinite(nominal_radius_raw):
            raise BoltsMappingError(
                f"螺栓 {bolt.id!r} 名义半径非法: {nominal_radius_raw!r}"
            )
        if bolt.reference_face_ids is not None and bolt.mobile_face_ids is not None:
            ref_face_id = int(bolt.reference_face_ids[0])
            mob_face_id = int(bolt.mobile_face_ids[0])
            ref_face = _validate_manual_face(
                inventory, ref_body, ref_face_id, f"螺栓 {bolt.id!r} reference_face_ids"
            )
            mob_face = _validate_manual_face(
                inventory, mob_body, mob_face_id, f"螺栓 {bolt.id!r} mobile_face_ids"
            )
            ref_hole = _manual_hole_from_face(
                bolt,
                ref_face,
                f"螺栓 {bolt.id!r} reference_face_ids",
                nominal_radius_raw=nominal_radius_raw,
                notes=manual_override_notes,
            )
            mob_hole = _manual_hole_from_face(
                bolt,
                mob_face,
                f"螺栓 {bolt.id!r} mobile_face_ids",
                nominal_radius_raw=nominal_radius_raw,
                notes=manual_override_notes,
            )
            manual_override_notes.append(
                f"螺栓 {bolt.id!r} 使用手工指定面: reference_face_id={ref_face_id}, "
                f"mobile_face_id={mob_face_id}（跳过自动找孔）"
            )
        else:
            ref_hole = _match_hole(
                bolt, ref_body, inventory,
                unit_scale_raw_per_mm=unit_scale_raw_per_mm,
                position_raw=position_raw,
                axis_direction=axis_direction,
                nominal_radius_raw=nominal_radius_raw,
            )
            mob_hole = _match_hole(
                bolt, mob_body, inventory,
                unit_scale_raw_per_mm=unit_scale_raw_per_mm,
                position_raw=position_raw,
                axis_direction=axis_direction,
                nominal_radius_raw=nominal_radius_raw,
            )
        for body_index, hole in ((ref_body, ref_hole), (mob_body, mob_hole)):
            key = (body_index, int(hole["face_id"]))
            if key in used_faces:
                raise BoltHoleMatchError(
                    f"螺栓 {bolt.id!r} 与 {used_faces[key]!r} 选中了同一个孔面 "
                    f"body[{body_index}].face[{key[1]}]；请检查螺栓位置"
                )
            used_faces[key] = bolt.id
        material_model_name = _resolve_material(
            bolt,
            next_custom_index=next_custom_index,
            imported=imported,
            records=material_records,
        )
        effective_radius_mm = float(effective_diameter_mm) / 2.0
        beam = BeamBoltEquivalent(
            bolt_id=bolt.id,
            reference_face_ids=(int(ref_hole["face_id"]),),
            mobile_face_ids=(int(mob_hole["face_id"]),),
            radius_mm=effective_radius_mm,
            material=material_model_name,
            scoping=bolt.scoping,
        )
        beam.validate()
        bolts.append(beam)
        holes.append(
            ResolvedBoltHole(
                bolt_id=bolt.id,
                reference_body_index=ref_body,
                mobile_body_index=mob_body,
                reference_face_id=int(ref_hole["face_id"]),
                mobile_face_id=int(mob_hole["face_id"]),
                reference_radius_raw=(
                    float(ref_hole["radius_raw"])
                    if ref_hole["radius_raw"] is not None
                    else None
                ),
                mobile_radius_raw=(
                    float(mob_hole["radius_raw"])
                    if mob_hole["radius_raw"] is not None
                    else None
                ),
                reference_axis_point_raw=(
                    tuple(ref_hole["axis_point_raw"])
                    if ref_hole["axis_point_raw"] is not None
                    else None
                ),
                mobile_axis_point_raw=(
                    tuple(mob_hole["axis_point_raw"])
                    if mob_hole["axis_point_raw"] is not None
                    else None
                ),
                effective_radius_mm=effective_radius_mm,
                material_model_name=material_model_name,
            )
        )

    for record in material_records.values():
        if record.imported:
            material_assumptions.append(
                f"bolt_material: {record.requested_name!r} -> 模型中材料 "
                f"{record.model_name!r}（E={record.youngs_modulus_Pa:.12g} Pa, "
                f"nu={record.poisson_ratio:.6g}, rho={record.density_kg_m3:.12g} kg/m^3）"
            )
        else:
            material_assumptions.append(
                f"bolt_material: {record.requested_name!r} 使用模型中已有材料 "
                f"{record.model_name!r}（未修改其属性）"
            )
    assumptions = (
        "bolt_connection: 简化等效梁连接（每颗螺栓一根圆截面梁连接参考/移动零件的孔圆柱面）；"
        "这是线性相对关系等效，不是螺纹接触/摩擦/滑移/预紧模型",
        "bolt_bonded_faces: 不给参考零件与移动零件的结合面建立绑定接触；"
        "自动生成的针对螺栓连接两零件的 ContactRegion 会被抑制（Suppressed=True）",
        f"bolt_hole_matching: 位置容差={DEFAULT_POSITION_TOLERANCE_MM} mm，"
        f"轴线容差={DEFAULT_AXIS_ANGLE_TOLERANCE_DEG} deg，"
        f"孔径匹配比率={RADIUS_MATCH_RATIO[0]}..{RADIUS_MATCH_RATIO[1]}×名义半径；"
        f"模型单位={case.model.units!r}",
        "bolt_effective_radius: 梁半径 = (effective_diameter_mm 若给出，否则 diameter_mm) / 2",
    ) + tuple(manual_override_notes) + tuple(material_assumptions)

    return ResolvedBoltConnection(
        bolts=tuple(bolts),
        materials=tuple(imported.values()),
        material_records=tuple(material_records.values()),
        holes=tuple(holes),
        audits=tuple(audits),
        assumptions=assumptions,
    )


def propose_bolt_hole_pairs(
    inventory: dict[str, Any],
    *,
    reference_body_index: int,
    mobile_body_index: int,
    units: str = "mm",
    axis_angle_tolerance_deg: float = DEFAULT_AXIS_ANGLE_TOLERANCE_DEG,
    axis_distance_tolerance_mm: float = DEFAULT_POSITION_TOLERANCE_MM,
    preferred_diameters_mm: tuple[float, ...] = (2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0, 8.0),
) -> list[dict[str, Any]]:
    """Discover coaxial cylindrical hole pairs between two bodies as bolt candidates.

    This is a *suggestion* helper for the Agent/user confirmation step: it never
    creates or applies bolts.  A pair is proposed when the two axis directions are
    parallel within ``axis_angle_tolerance_deg`` and the axes are within
    ``axis_distance_tolerance_mm``; one pair is chosen per reference hole in
    nearest-first order, and suggested diameters stay inside the existing hole
    matching ratio band (``RADIUS_MATCH_RATIO``).
    """
    if units not in ("mm", "m"):
        raise BoltsMappingError(f"units 必须为 'mm' 或 'm'，收到 {units!r}")
    if isinstance(reference_body_index, bool) or not isinstance(reference_body_index, int):
        raise BoltsMappingError(f"reference_body_index 必须为整数，收到 {reference_body_index!r}")
    if isinstance(mobile_body_index, bool) or not isinstance(mobile_body_index, int):
        raise BoltsMappingError(f"mobile_body_index 必须为整数，收到 {mobile_body_index!r}")
    if reference_body_index == mobile_body_index:
        raise BoltsMappingError("reference_body_index 与 mobile_body_index 不能相同")
    if (
        isinstance(axis_angle_tolerance_deg, bool)
        or not isinstance(axis_angle_tolerance_deg, (int, float))
        or not (0.0 < float(axis_angle_tolerance_deg) < 90.0)
    ):
        raise BoltsMappingError("axis_angle_tolerance_deg 必须在 (0, 90) 度内")
    if (
        isinstance(axis_distance_tolerance_mm, bool)
        or not isinstance(axis_distance_tolerance_mm, (int, float))
        or not math.isfinite(float(axis_distance_tolerance_mm))
        or float(axis_distance_tolerance_mm) <= 0.0
    ):
        raise BoltsMappingError("axis_distance_tolerance_mm 必须为有限正数")
    if not preferred_diameters_mm or any(
        isinstance(d, bool) or not isinstance(d, (int, float)) or float(d) <= 0.0
        for d in preferred_diameters_mm
    ):
        raise BoltsMappingError("preferred_diameters_mm 必须为非空正数序列")

    scale = 1.0 if units == "mm" else 0.001
    ref_candidates = _cylinder_candidates(inventory, reference_body_index)
    mob_candidates = _cylinder_candidates(inventory, mobile_body_index)
    if not ref_candidates or not mob_candidates:
        return []
    cos_limit = math.cos(math.radians(float(axis_angle_tolerance_deg)))
    distance_limit_raw = float(axis_distance_tolerance_mm) * scale

    scored: list[dict[str, Any]] = []
    for ref in ref_candidates:
        for mob in mob_candidates:
            ref_dir = ref["axis_direction_raw"]
            mob_dir = mob["axis_direction_raw"]
            dot = abs(
                sum(float(ref_dir[i]) * float(mob_dir[i]) for i in range(3))
            )
            if dot < cos_limit:
                continue
            delta = [
                float(mob["axis_point_raw"][i]) - float(ref["axis_point_raw"][i])
                for i in range(3)
            ]
            along = sum(delta[i] * float(ref_dir[i]) for i in range(3))
            perp = [delta[i] - along * float(ref_dir[i]) for i in range(3)]
            distance_raw = math.sqrt(sum(v * v for v in perp))
            if distance_raw > distance_limit_raw:
                continue
            r_ref_raw = float(ref["radius_raw"])
            r_mob_raw = float(mob["radius_raw"])
            low_raw = max(r_ref_raw, r_mob_raw) / RADIUS_MATCH_RATIO[1]
            high_raw = min(r_ref_raw, r_mob_raw) / RADIUS_MATCH_RATIO[0]
            if low_raw > high_raw:
                continue
            r_ref_mm = r_ref_raw / scale
            r_mob_mm = r_mob_raw / scale
            diameter_low = 2.0 * low_raw / scale
            diameter_high = 2.0 * high_raw / scale
            options = [
                float(d)
                for d in preferred_diameters_mm
                if diameter_low - 1e-12 <= float(d) <= diameter_high + 1e-12
            ]
            if options:
                suggested_diameter = min(
                    options, key=lambda d: abs(0.5 * d - max(r_ref_mm, r_mob_mm))
                )
            else:
                suggested_diameter = round(0.5 * (diameter_low + diameter_high), 3)
            scored.append(
                {
                    "reference_body_index": reference_body_index,
                    "mobile_body_index": mobile_body_index,
                    "reference_face_id": int(ref["face_id"]),
                    "mobile_face_id": int(mob["face_id"]),
                    "reference_radius_mm": round(r_ref_mm, 6),
                    "mobile_radius_mm": round(r_mob_mm, 6),
                    "diameter_mm": round(float(suggested_diameter), 3),
                    "diameter_range_mm": [
                        round(diameter_low, 4),
                        round(diameter_high, 4),
                    ],
                    "position_mm": [
                        round(float(v) / scale, 6) for v in ref["axis_point_raw"]
                    ],
                    "axis": [float(v) for v in ref_dir],
                    "axis_distance_mm": round(distance_raw / scale, 6),
                    "axis_angle_deg": round(
                        math.degrees(math.acos(max(-1.0, min(1.0, dot)))), 4
                    ),
                }
            )

    scored.sort(
        key=lambda item: (
            item["axis_distance_mm"],
            item["reference_face_id"],
            item["mobile_face_id"],
        )
    )
    used_ref: set[int] = set()
    used_mob: set[int] = set()
    selected: list[dict[str, Any]] = []
    for candidate in scored:
        ref_id = candidate["reference_face_id"]
        mob_id = candidate["mobile_face_id"]
        if ref_id in used_ref or mob_id in used_mob:
            continue
        used_ref.add(ref_id)
        used_mob.add(mob_id)
        selected.append(candidate)
    selected.sort(key=lambda item: (item["position_mm"][0], item["position_mm"][1], item["position_mm"][2]))
    for index, item in enumerate(selected, start=1):
        item["index"] = index
    return selected
