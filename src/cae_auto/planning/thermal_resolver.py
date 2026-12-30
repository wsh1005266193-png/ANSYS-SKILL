"""Contract-driven steady-state thermal resolver.

Maps ``CaseSpec.thermal`` onto the verified ``MechanicalThermalSetup`` adapter
(ANSYS 2025 R2 v252, Workbench template ``Steady-State Thermal``).  The accepted
scope is deliberately narrow and every unsupported combination is rejected
explicitly instead of being ignored:

- thermal-only case: ``loads`` / ``gravity`` / ``bolts`` /
  ``random_vibration`` / ``shock`` must be absent;
- exactly one heat source with a positive power:
  * body target -> uniform Internal Heat Generation, ``q''' = P / V`` with the
    real inventory ``volume_raw`` converted from the declared ``model.units``
    (mm or m) to m^3; the source body must resolve to exactly one body;
  * face target -> total Heat Flow (W) on the resolved faces, all on one body;
- the mandatory ``supports`` fixed selectors are the fixed-temperature sink
  faces held at ``thermal.ambient_C`` (or an explicit ``fixed_temperature_C``
  override);
- optional convection requires explicit ``convection_targets`` and
  ``convection_W_m2K`` plus ``ambient_C``; the "all external free surfaces"
  default is not guessed here;
- every remaining face of the active body is explicitly set PerfectlyInsulated;
- the adapter cannot write thermal properties: material thermal-property
  overrides are rejected, and using the imported model's default material
  requires an explicit ``allow_model_default_material=True`` opt-in.  The live
  conductivity is read back from the real solve and audited by the caller.

No real ANSYS launch happens in this module; callers must send the rendered
setup through ``cae_auto.ansys.run_workbench_mechanical_batch``.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.mechanical_thermal import MechanicalThermalSetup
from cae_auto.ansys.material_thermal_props import ThermalPropertyOverride
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import (
    MaterialLibraryError,
    classify_material_input,
    material_library_has_grade,
    resolve_structural_material,
    unknown_grade_message,
)
from cae_auto.planning._common import (
    is_finite_number as _is_finite_number,
    is_int as _is_int,
)
from cae_auto.planning.scope_guard import unsupported_top_level_fields
from cae_auto.planning.static_resolver import (
    SelectionAudit,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)


class ThermalMappingError(ValueError):
    """Base class for contract-to-steady-thermal mapping errors."""


class MissingThermalSpec(ThermalMappingError):
    """Raised when the case has no thermal section."""


class UnsupportedThermalScope(ThermalMappingError):
    """Raised for inputs outside the verified steady-thermal mapping scope."""


class MissingThermalInventoryData(ThermalMappingError):
    """Raised when the inventory lacks data required for a thermal conversion."""


class ThermalBoundaryConflict(ThermalMappingError):
    """Raised when one face is assigned to two incompatible thermal boundaries."""


_LENGTH_SCALE_M: dict[str, float] = {"mm": 1.0e-3, "m": 1.0}
_SELECTOR_KINDS = ("body", "face")


@dataclass(frozen=True)
class ResolvedThermalCase:
    """Resolved steady-thermal setup plus the evidence needed to audit it."""

    setup: MechanicalThermalSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    body_volume_m3: float | None
    assumptions: tuple[str, ...]
    thermal_property_override: ThermalPropertyOverride | None = None

    def to_dict(self) -> dict[str, Any]:
        setup = self.setup
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "body_volume_m3": self.body_volume_m3,
            "thermal_property_override": (
                asdict(self.thermal_property_override)
                if self.thermal_property_override is not None
                else None
            ),
            "heat_generation_W_m3": setup.heat_generation_W_m3,
            "setup": {
                "active_body_indices": list(setup.active_body_indices),
                "temperature_face_ids": list(setup.temperature_face_ids),
                "temperature_C": setup.temperature_C,
                "heat_flow_face_ids": list(setup.heat_flow_face_ids),
                "heat_flow_W": setup.heat_flow_W,
                "body_heat_power_W": setup.body_heat_power_W,
                "body_volume_m3": setup.body_volume_m3,
                "convection_face_ids": list(setup.convection_face_ids),
                "ambient_C": setup.ambient_C,
                "film_coefficient_W_m2K": setup.film_coefficient_W_m2K,
                "insulated_face_ids": list(setup.insulated_face_ids),
                "probe_face_ids": list(setup.probe_face_ids),
                "element_size_mm": setup.element_size_mm,
                "suppress_inactive_bodies": setup.suppress_inactive_bodies,
                "result_prefix": setup.result_prefix,
            },
        }


def _require_finite(name: str, value: object) -> float:
    if not _is_finite_number(value):
        raise ThermalMappingError(f"{name} 必须是有限数，实际为 {value!r}")
    return float(value)  # type: ignore[arg-type]


def _require_temperature(name: str, value: object) -> float:
    temperature = _require_finite(name, value)
    if temperature <= -273.15:
        raise ThermalMappingError(f"{name} 必须高于绝对零度 -273.15 °C，实际为 {temperature!r}")
    return temperature


def _index_inventory(inventory: dict[str, Any]) -> tuple[dict[int, dict[str, Any]], dict[int, int]]:
    """Index bodies by inventory index and faces by stable Mechanical face ID."""
    if not isinstance(inventory, dict) or inventory.get("schema_version") != "1.0":
        raise ThermalMappingError("inventory 必须为 schema_version=1.0 的 mapping")
    raw_bodies = inventory.get("bodies")
    if not isinstance(raw_bodies, list) or not raw_bodies:
        raise ThermalMappingError("inventory.bodies 必须是非空列表")
    bodies: dict[int, dict[str, Any]] = {}
    face_owner: dict[int, int] = {}
    for body in raw_bodies:
        if not isinstance(body, dict):
            raise ThermalMappingError(f"inventory body 记录必须是 mapping，实际为 {body!r}")
        index = body.get("index")
        if not _is_int(index) or index < 0:
            raise ThermalMappingError(f"inventory body.index 必须是非负整数，实际为 {index!r}")
        if index in bodies:
            raise ThermalMappingError(f"inventory body.index 重复: {index}")
        bodies[index] = body
        raw_faces = body.get("faces", [])
        if not isinstance(raw_faces, list):
            raise ThermalMappingError(f"inventory body[{index}].faces 必须是列表")
        for face in raw_faces:
            if not isinstance(face, dict):
                raise ThermalMappingError(f"inventory body[{index}].faces 元素必须是 mapping")
            face_id = face.get("id")
            if not _is_int(face_id) or face_id <= 0:
                raise ThermalMappingError(f"inventory face.id 必须是正整数，实际为 {face_id!r}")
            if face_id in face_owner:
                raise ThermalMappingError(f"inventory face.id 重复: {face_id}")
            face_owner[face_id] = index
    return bodies, face_owner


def _resolve_selector(
    case: CaseSpec,
    selector: str,
    inventory: dict[str, Any],
    *,
    expected_kind: str | None = None,
) -> tuple[str, list[int], SelectionAudit]:
    """Resolve one selector with the shared body/face rule engine."""
    if not isinstance(selector, str) or ":" not in selector:
        raise ThermalMappingError(f"selector 必须形如 'body:name' 或 'face:name'，实际为 {selector!r}")
    prefix = selector.split(":", 1)[0]
    if prefix not in _SELECTOR_KINDS:
        raise ThermalMappingError(
            f"selector 前缀 {prefix!r} 不受支持（只接受 body:/face:）: {selector!r}"
        )
    if expected_kind is not None and prefix != expected_kind:
        raise ThermalMappingError(
            f"{selector!r} 是 {prefix}: 选择器，此位置需要 {expected_kind}: 选择器"
        )
    # MissingSelectionRule / SelectionResolutionError from the shared rule engine
    # propagate as-is so callers can distinguish missing rules and bad IDs.
    if prefix == "body":
        ids, audit = resolve_body_selector(case, selector, inventory)
    else:
        ids, audit = resolve_face_selector(case, selector, inventory)
    return prefix, list(ids), audit


def _require_faces_on_active_body(
    face_ids: list[int] | tuple[int, ...],
    face_owner: dict[int, int],
    active_body_ids: tuple[int, ...],
    label: str,
) -> None:
    missing = [face_id for face_id in face_ids if face_id not in face_owner]
    if missing:
        raise ThermalMappingError(f"{label} 引用了 inventory 中不存在的面 ID: {missing}")
    foreign = sorted({face_owner[face_id] for face_id in face_ids if face_owner[face_id] not in active_body_ids})
    if foreign:
        detail = ", ".join(
            f"face {face_id} 属于 body {face_owner[face_id]}"
            for face_id in face_ids
            if face_owner[face_id] not in active_body_ids
        )
        raise ThermalMappingError(
            f"{label} 必须位于热源活动体 {list(active_body_ids)} 上；非活动体将被抑制，不能施加边界（{detail}）"
        )


def _validate_material_request(
    case: CaseSpec,
    inventory: dict[str, Any],
    active_body_ids: tuple[int, ...],
    *,
    allow_model_default_material: bool,
) -> tuple[SelectionAudit, str, ThermalPropertyOverride | None]:
    if len(case.materials) != 1:
        raise UnsupportedThermalScope(
            f"稳态热映射当前只支持一个 materials 条目；收到 {len(case.materials)} 个，多材料热物性映射尚未验证"
        )
    material = case.materials[0]
    _kind, ids, audit = _resolve_selector(case, material.target, inventory, expected_kind="body")
    if tuple(ids) != active_body_ids:
        raise UnsupportedThermalScope(
            f"材料 target {material.target!r} 解析到实体 {ids}，与热源活动体 {list(active_body_ids)} 不一致；"
            "多体/多材料稳态热尚未验证"
        )
    unapplied_fields: list[str] = []
    thermal_override: ThermalPropertyOverride | None = None
    material_origin = "explicit"
    props = material.properties
    material_input_kind = classify_material_input(material, has_grade=material_library_has_grade)
    if material_input_kind == "unknown":
        raise UnsupportedThermalScope(
            unknown_grade_message(material.grade, target=str(material.target))
        )
    if props is None and material_input_kind == "library":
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
            raise UnsupportedThermalScope(str(exc)) from exc
        props = resolved_material.properties
        material_origin = "library"
    if props is not None:
        if (
            props.thermal_conductivity_W_mK is not None
            or props.specific_heat_J_kgK is not None
        ):
            try:
                thermal_override = ThermalPropertyOverride(
                    thermal_conductivity_W_mK=props.thermal_conductivity_W_mK,
                    specific_heat_J_kgK=props.specific_heat_J_kgK,
                )
                thermal_override.validate()
            except ValueError as exc:
                raise ThermalMappingError(f"材料热物性非法: {exc}") from exc
        if material_origin == "explicit":
            unapplied_fields = [
                name
                for name in (
                    "youngs_modulus_Pa",
                    "poisson_ratio",
                    "density_kg_m3",
                    "yield_strength_Pa",
                    "ultimate_strength_Pa",
                )
                if getattr(props, name) is not None
            ]
    if thermal_override is None and material_origin == "library":
        raise UnsupportedThermalScope(
            f"材质库条目 {material.grade!r} 缺少热物性 k/cp，无法为稳态热路由提供热物性；"
            "请在材质库补充 k/cp、显式给 thermal_conductivity_W_mK/specific_heat_J_kgK，"
            "或显式传入 allow_model_default_material=True 使用模型默认材料"
        )
    if thermal_override is None and not allow_model_default_material:
        raise UnsupportedThermalScope(
            "未提供显式 thermal_conductivity_W_mK/specific_heat_J_kgK，且禁止直接使用导入模型默认热物性；"
            "请给热物性或显式传入 allow_model_default_material=True"
        )
    if thermal_override is None:
        assumption = (
            f"材料：保持导入模型默认材料不变（thermal_overridden=False）；case.materials 的 grade={material.grade!r} "
            "不写入求解器，热导率等热物性以真实求解回读为准。"
            + (
                " [model_default_material grade_unapplied material_unverified]"
                if material_input_kind == "model_default"
                else ""
            )
        )
    else:
        parts = []
        if thermal_override.thermal_conductivity_W_mK is not None:
            parts.append(f"k={thermal_override.thermal_conductivity_W_mK} W/(m*K)")
        if thermal_override.specific_heat_J_kgK is not None:
            parts.append(f"cp={thermal_override.specific_heat_J_kgK} J/(kg*K)")
        if material_origin == "library":
            assumption = (
                f"材料：由材质库 grade={material.grade!r} 解析并在唯一现有默认材料上原地覆盖热物性 "
                + ", ".join(parts)
                + "（thermal_overridden=True，重开回读审计）；牌号库来源见 config/material_library.yaml。"
            )
        else:
            assumption = (
                "材料：在唯一现有默认材料上原地覆盖显式热物性 "
                + ", ".join(parts)
                + "（thermal_overridden=True，重开回读审计）；grade 标签 "
                + repr(material.grade)
                + " 仅作标识，不用于牌号库查询。"
            )
    if unapplied_fields:
        assumption += " 显式提供但稳态热不应用的结构属性（仅记录，不当作热物性）: " + ", ".join(unapplied_fields) + "。"
    return audit, assumption, thermal_override


def _build_assumptions(
    *,
    material_assumption: str,
    power_W: float,
    units: str,
    raw_volume: float | None,
    volume_m3: float | None,
    temperature_face_ids: tuple[int, ...],
    sink_C: float,
    heat_flow_face_ids: tuple[int, ...],
    convection_face_ids: tuple[int, ...],
    convection_ambient_C: float | None,
    film_coefficient_W_m2K: float | None,
    insulated_face_ids: tuple[int, ...],
) -> tuple[str, ...]:
    items = [material_assumption]
    if volume_m3 is not None:
        assert raw_volume is not None
        items.append(
            f"体热源：均匀体发热 q''' = P/V = {power_W:.12g} W / {volume_m3:.12g} m³ = "
            f"{power_W / volume_m3:.12g} W/m³；V 由 inventory.volume_raw={raw_volume!r}（模型单位 {units}）换算为 m³。"
        )
    else:
        items.append(
            f"面热源：总热流 {power_W:.12g} W 施加在解析后的面 ID {list(heat_flow_face_ids)}。"
        )
    items.append(
        f"温度边界：supports 解析出的面 ID {list(temperature_face_ids)} 设为定温 {sink_C:.12g} °C。"
    )
    if convection_face_ids:
        items.append(
            f"对流边界：面 ID {list(convection_face_ids)} 上膜系数 h={film_coefficient_W_m2K:.12g} W/(m²·K)、"
            f"环境温度 {convection_ambient_C:.12g} °C。"
        )
    items.append(
        f"未显式指定边界的其余活动体面 ID {list(insulated_face_ids)} 全部显式设为 PerfectlyInsulated（绝热）；"
        "无辐射、无接触热阻、稳态、各向同性常数热导率。"
    )
    return tuple(items)


def build_thermal_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    result_prefix: str = "thermal",
    allow_model_default_material: bool = False,
    fixed_temperature_C: float | None = None,
) -> ResolvedThermalCase:
    """Map a narrow, verified steady-thermal case onto ``MechanicalThermalSetup``.

    ``thermal.ambient_C`` is the temperature of the fixed-temperature faces
    resolved from ``case.supports`` (the contract has no separate fixed
    temperature field); ``fixed_temperature_C`` may override it explicitly.
    When convection is enabled, ``thermal.ambient_C`` is also the convection
    ambient temperature.
    """
    thermal = case.thermal
    if thermal is None:
        raise MissingThermalSpec("case.thermal 未提供；稳态热 resolver 只处理包含 thermal 的工况")

    unsupported = unsupported_top_level_fields(case, {"thermal"})
    if unsupported:
        raise UnsupportedThermalScope(
            "当前已验证的稳态热映射不支持这些非热输入，不能静默忽略: " + ", ".join(unsupported)
        )

    bodies, face_owner = _index_inventory(inventory)

    if len(thermal.sources) != 1:
        raise UnsupportedThermalScope(
            f"当前稳态热映射只支持恰好一个热源；收到 {len(thermal.sources)} 个，多热源叠加/多面热流尚未验证"
        )
    source = thermal.sources[0]
    source_power_W = _require_finite("thermal.sources[0].power_W", source.power_W)
    if source_power_W <= 0.0:
        raise UnsupportedThermalScope(
            f"当前稳态热映射只支持 power_W > 0 的发热源；负功率/热沉尚未验证，实际为 {source.power_W!r}"
        )

    source_kind, source_ids, source_audit = _resolve_selector(case, source.target, inventory)
    audits: list[SelectionAudit] = [source_audit]

    body_heat_power_W: float | None = None
    body_volume_m3: float | None = None
    raw_volume: float | None = None
    heat_flow_face_ids: tuple[int, ...] = ()
    heat_flow_W: float | None = None

    if source_kind == "body":
        if len(source_ids) != 1:
            raise UnsupportedThermalScope(
                f"体热源 target {source.target!r} 必须解析为恰好一个实体，实际解析到 {source_ids}；"
                "多体热源/多体稳态热尚未验证"
            )
        active_body_ids = (source_ids[0],)
        body = bodies.get(active_body_ids[0])
        if body is None:
            raise ThermalMappingError(f"inventory 中找不到 body.index={active_body_ids[0]}")
        raw_volume_value = body.get("volume_raw")
        if not _is_finite_number(raw_volume_value) or float(raw_volume_value) <= 0.0:
            raise MissingThermalInventoryData(
                f"inventory body[{active_body_ids[0]}].volume_raw 缺失或非法（{raw_volume_value!r}），"
                "无法把体发热功率换算为 W/m³；不能猜测体积"
            )
        raw_volume = float(raw_volume_value)
        scale_m = _LENGTH_SCALE_M.get(case.model.units)
        if scale_m is None:
            raise UnsupportedThermalScope(f"不支持的模型单位 {case.model.units!r}；只支持 mm 或 m")
        volume_m3 = raw_volume * (scale_m**3)
        if not math.isfinite(volume_m3) or volume_m3 <= 0.0:
            raise MissingThermalInventoryData(f"由 volume_raw 换算得到的体积非法: {volume_m3!r} m³")
        body_heat_power_W = source_power_W
        body_volume_m3 = volume_m3
    else:
        # Face heat source: total Heat Flow (W) on all resolved faces of one body.
        if not source_ids:
            raise ThermalMappingError(f"面热源 {source.target!r} 未解析到任何面")
        owners = sorted({face_owner[face_id] for face_id in source_ids})
        if len(owners) != 1:
            raise UnsupportedThermalScope(
                f"面热源 target {source.target!r} 解析到多个实体 {owners} 的面 {source_ids}；"
                "跨体热流/多体稳态热尚未验证"
            )
        active_body_ids = (owners[0],)
        heat_flow_face_ids = tuple(sorted(source_ids))
        heat_flow_W = source_power_W

    assert active_body_ids is not None
    assert_active_bodies_not_suppressed(inventory, active_body_ids, source.target)

    # --- Fixed-temperature boundary: the mandatory supports act as isothermal sinks.
    sink_C = fixed_temperature_C if fixed_temperature_C is not None else thermal.ambient_C
    if sink_C is None:
        raise ThermalMappingError(
            "thermal.ambient_C 未给出：当前契约把 supports 固定面映射为定温边界，其温度取自 thermal.ambient_C；"
            "未显式给 ambient_C 或 fixed_temperature_C 时不猜测温度"
        )
    sink_C = _require_temperature("fixed temperature", sink_C)
    if not case.supports:
        raise ThermalMappingError("至少需要一个固定温度边界（case.supports 为空）")

    temperature_ids_set: set[int] = set()
    for support in case.supports:
        _k, support_ids, support_audit = _resolve_selector(
            case, support.target, inventory, expected_kind="face"
        )
        _require_faces_on_active_body(support_ids, face_owner, active_body_ids, f"固定温度面 {support.target!r}")
        temperature_ids_set.update(support_ids)
        audits.append(support_audit)
    temperature_face_ids = tuple(sorted(temperature_ids_set))

    # --- Optional convection: explicit targets required; no implicit "all free surfaces".
    convection_face_ids: tuple[int, ...] = ()
    convection_ambient_C: float | None = None
    film_coefficient_W_m2K: float | None = None
    film = thermal.convection_W_m2K
    conv_targets = list(thermal.convection_targets)
    if film is not None and not conv_targets:
        raise UnsupportedThermalScope(
            "thermal.convection_W_m2K 已给出但 convection_targets 为空：默认全部外表面规则尚未验证，必须显式给出对流面选择器"
        )
    if conv_targets:
        if film is None:
            raise ThermalMappingError("convection_targets 需要同时给出 convection_W_m2K")
        film_value = _require_finite("thermal.convection_W_m2K", film)
        if film_value <= 0.0:
            raise ThermalMappingError(f"thermal.convection_W_m2K 必须大于 0，实际为 {film!r}")
        if thermal.ambient_C is None:
            raise ThermalMappingError("启用对流时必须显式给出 thermal.ambient_C 作为对流环境温度")
        convection_ambient_C = _require_temperature("thermal.ambient_C", thermal.ambient_C)
        conv_ids_set: set[int] = set()
        for selector in conv_targets:
            _k, conv_ids, conv_audit = _resolve_selector(
                case, selector, inventory, expected_kind="face"
            )
            _require_faces_on_active_body(conv_ids, face_owner, active_body_ids, f"对流面 {selector!r}")
            conv_ids_set.update(conv_ids)
            audits.append(conv_audit)
        convection_face_ids = tuple(sorted(conv_ids_set))
        film_coefficient_W_m2K = film_value

    # --- Pairwise boundary disjointness with explicit diagnostics.
    boundary_groups = {
        "fixed_temperature(supports)": set(temperature_face_ids),
        "heat_flow(source)": set(heat_flow_face_ids),
        "convection(convection_targets)": set(convection_face_ids),
    }
    group_names = list(boundary_groups)
    for i in range(len(group_names)):
        for j in range(i + 1, len(group_names)):
            overlap = sorted(boundary_groups[group_names[i]] & boundary_groups[group_names[j]])
            if overlap:
                raise ThermalBoundaryConflict(
                    f"面边界冲突：{group_names[i]} 与 {group_names[j]} 同时包含面 ID {overlap}，不能施加两个热边界"
                )

    active_face_ids = sorted(face_id for face_id, owner in face_owner.items() if owner in active_body_ids)
    if not active_face_ids:
        raise MissingThermalInventoryData(
            f"inventory 活动体 {list(active_body_ids)} 没有记录任何面 ID，无法推导绝热面/执行选择审计"
        )
    assigned_faces = set(temperature_face_ids) | set(heat_flow_face_ids) | set(convection_face_ids)
    insulated_face_ids = tuple(face_id for face_id in active_face_ids if face_id not in assigned_faces)

    # --- Material policy: no silent material substitution or property override.
    material_audit, material_assumption, thermal_property_override = _validate_material_request(
        case,
        inventory,
        active_body_ids,
        allow_model_default_material=allow_model_default_material,
    )
    if material_audit.selector != source.target or material_audit.resolved_ids != tuple(source_ids):
        audits.append(material_audit)

    assumptions = _build_assumptions(
        material_assumption=material_assumption,
        power_W=source_power_W,
        units=case.model.units,
        raw_volume=raw_volume,
        volume_m3=body_volume_m3,
        temperature_face_ids=temperature_face_ids,
        sink_C=sink_C,
        heat_flow_face_ids=heat_flow_face_ids,
        convection_face_ids=convection_face_ids,
        convection_ambient_C=convection_ambient_C,
        film_coefficient_W_m2K=film_coefficient_W_m2K,
        insulated_face_ids=insulated_face_ids,
    )

    setup = MechanicalThermalSetup(
        active_body_indices=active_body_ids,
        temperature_face_ids=temperature_face_ids,
        temperature_C=sink_C,
        heat_flow_face_ids=heat_flow_face_ids,
        heat_flow_W=heat_flow_W,
        body_heat_power_W=body_heat_power_W,
        body_volume_m3=body_volume_m3,
        convection_face_ids=convection_face_ids,
        # MechanicalThermalSetup.ambient_C is only the convection ambient; when
        # convection is absent it must stay None even though sink_C derives from ambient_C.
        ambient_C=convection_ambient_C,
        film_coefficient_W_m2K=film_coefficient_W_m2K,
        insulated_face_ids=insulated_face_ids,
        probe_face_ids=(),
        element_size_mm=element_size_mm,
        suppress_inactive_bodies=True,
        result_prefix=result_prefix,
    )
    setup.validate()
    return ResolvedThermalCase(
        setup=setup,
        active_body_ids=active_body_ids,
        audits=tuple(audits),
        body_volume_m3=body_volume_m3,
        assumptions=assumptions,
        thermal_property_override=thermal_property_override,
    )


def _require_positive_finite(name: str, value: object, *, allow_zero: bool = False) -> float:
    number = _require_finite(name, value)
    if allow_zero:
        if number < 0.0:
            raise ThermalMappingError(f"{name} 必须大于等于 0，实际为 {value!r}")
    elif number <= 0.0:
        raise ThermalMappingError(f"{name} 必须大于 0，实际为 {value!r}")
    return number


def estimate_1d_uniform_body_generation_max_temperature_C(
    *,
    power_W: float,
    thermal_conductivity_W_mK: float,
    length_m: float,
    area_m2: float,
    base_temperature_C: float,
) -> float:
    """1-D steady estimate for a prismatic bar heated by uniform body generation.

    Assumptions: prismatic bar of constant cross-section ``area_m2`` and length
    ``length_m`` along x; constant isotropic conductivity ``k``; uniform
    volumetric generation ``q''' = P / (A L)``; x=0 face held at
    ``base_temperature_C``; every other boundary adiabatic (no convection,
    no radiation).  ``T(x) = T_base + q'''/(2k) (2 L x - x^2)``, so the
    maximum at x=L is ``T_base + P L / (2 k A)``.
    """
    power = _require_positive_finite("power_W", power_W)
    k = _require_positive_finite("thermal_conductivity_W_mK", thermal_conductivity_W_mK)
    length = _require_positive_finite("length_m", length_m)
    area = _require_positive_finite("area_m2", area_m2)
    base = _require_temperature("base_temperature_C", base_temperature_C)
    delta_T = power * length / (2.0 * k * area)
    result = base + delta_T
    if not math.isfinite(result):
        raise ThermalMappingError(f"1-D 体发热解析估算溢出: {result!r}")
    return result


def estimate_1d_prismatic_fin_with_generation_tip_temperature_C(
    *,
    power_W: float,
    thermal_conductivity_W_mK: float,
    length_m: float,
    area_m2: float,
    perimeter_m: float,
    film_coefficient_W_m2K: float,
    base_temperature_C: float,
    ambient_C: float,
) -> float:
    """1-D steady fin estimate for uniform internal generation + lateral convection.

    Assumptions: prismatic bar of constant cross-section ``area_m2``, perimeter
    ``perimeter_m``, length ``length_m``; uniform volumetric generation
    ``q''' = P / (A L)``; base x=0 fixed at ``base_temperature_C``; tip x=L
    adiabatic; lateral surface loses heat by convection ``h`` to ``ambient_C``
    with constant ``h`` and ``k``.  With ``theta = T - T_inf``,
    ``m = sqrt(h * perimeter / (k * A))``, particular solution
    ``theta_p = q''' A / (h perimeter) = P / (h perimeter L)`` and zero tip
    flux, the tip temperature is
    ``T_tip = T_inf + theta_p + (T_base - T_inf - theta_p) / cosh(m L)``.
    This is a 1-D cross-section-averaged estimate; 3-D corner effects on the
    convecting lateral faces are not included.
    """
    power = _require_positive_finite("power_W", power_W, allow_zero=True)
    k = _require_positive_finite("thermal_conductivity_W_mK", thermal_conductivity_W_mK)
    length = _require_positive_finite("length_m", length_m)
    area = _require_positive_finite("area_m2", area_m2)
    perimeter = _require_positive_finite("perimeter_m", perimeter_m)
    film = _require_positive_finite("film_coefficient_W_m2K", film_coefficient_W_m2K)
    base = _require_temperature("base_temperature_C", base_temperature_C)
    ambient = _require_temperature("ambient_C", ambient_C)
    exponent = math.sqrt(film * perimeter / (k * area)) * length
    if exponent > 700.0:
        raise ThermalMappingError(f"1-D 肋片解析估算的 m*L 过大导致 cosh 溢出: {exponent!r}")
    theta_p = power / (film * perimeter * length)
    theta_base = base - ambient
    theta_tip = theta_p + (theta_base - theta_p) / math.cosh(exponent)
    result = ambient + theta_tip
    if not math.isfinite(result):
        raise ThermalMappingError(f"1-D 肋片体发热解析估算溢出: {result!r}")
    return result
