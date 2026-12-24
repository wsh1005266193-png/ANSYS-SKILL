"""Contract-driven resolver for standalone ``transient_thermal`` analysis.

Maps a narrow linear transient-thermal ``CaseSpec`` (``thermal`` spatial
boundaries + ``transient_thermal`` time controls) onto
:class:`cae_auto.ansys.transient_thermal.TransientThermalSetup`.

The spatial boundary validation and source volume conversion are delegated to
:func:`cae_auto.planning.thermal_resolver.build_thermal_setup_from_case` on a
copy of the case with ``transient_thermal`` removed, so the already verified
steady-thermal rules (single source, body volume from inventory, fixed
temperature faces from ``supports`` + ``thermal.ambient_C``, explicit
convection targets, boundary disjointness, insulated remainder) are reused
rather than duplicated.

Additional transient-thermal scope enforced here:

* top-level blocks other than ``thermal`` + ``transient_thermal`` are rejected
  (``loads`` / ``gravity`` / ``bolts`` / ``random_vibration`` / ``shock`` /
  ``coupling`` / ``harmonic_response`` / ``transient_structural`` /
  ``fatigue`` / ``topology_optimization`` / ``workflow`` /
  ``requested_metrics``);
* exactly one ``fixed`` support as the fixed-temperature face;
* single active body from a single heat source (body or face);
* ``thermal.ambient_C`` is required (sink temperature);
* single material with explicit/library k/cp/rho (density included), or
  ``allow_model_default_material=True`` opt-in when no properties/grade are
  supplied; partial explicit properties are always rejected, never silently
  ignored;
* standalone analysis requires ``initial_temperature_C``; the chain resolver
  owns the ``None`` case where the steady temperature field supplies it;
* optional time histories (source power in W; sink/convection-ambient in C;
  film coefficient in W/(m^2*K)) must start at t=0, increase strictly, end at
  or before ``end_time_s`` and satisfy physical bounds.

Pure module: no I/O and no solver launch.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.transient_thermal import (
    TransientThermalHistoryPoint,
    TransientThermalMaterialOverride,
    TransientThermalSetup,
    validate_history_series,
)
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import (
    MaterialLibraryError,
    material_library_has_grade,
    resolve_structural_material,
)
from cae_auto.planning.static_resolver import SelectionAudit
from cae_auto.planning.thermal_resolver import (
    ThermalBoundaryConflict,
    ThermalMappingError,
    build_thermal_setup_from_case,
)


class TransientThermalMappingError(ValueError):
    """Base class for transient-thermal contract-to-setup mapping errors."""


class MissingTransientThermalSpec(TransientThermalMappingError):
    """Raised when the case lacks ``transient_thermal`` or ``thermal``."""


class UnsupportedTransientThermalScope(TransientThermalMappingError):
    """Raised for inputs outside the verified transient-thermal mapping scope."""


class MissingTransientThermalMaterialProperties(TransientThermalMappingError):
    """Raised when the single material card lacks k/cp/rho."""


class InvalidTransientThermalHistory(TransientThermalMappingError):
    """Raised when a transient time history is invalid after model_copy."""


class TransientThermalBoundaryConflict(TransientThermalMappingError):
    """Raised when one face is assigned to two incompatible thermal boundaries."""


@dataclass(frozen=True)
class ResolvedTransientThermalCase:
    """Resolved transient-thermal setup plus evidence for auditing."""

    setup: TransientThermalSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]
    material_mode: str
    thermal_source_kind: str
    body_volume_m3: float | None = None
    material_override: TransientThermalMaterialOverride | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "material_mode": self.material_mode,
            "thermal_source_kind": self.thermal_source_kind,
            "body_volume_m3": self.body_volume_m3,
            "material_override": (
                asdict(self.material_override)
                if self.material_override is not None
                else None
            ),
            "setup": self.setup.to_dict(),
        }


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


def _unsupported_fields(case: CaseSpec) -> list[str]:
    unsupported: list[str] = []
    if case.loads:
        unsupported.append(f"loads({len(case.loads)})")
    if case.gravity is not None:
        unsupported.append("gravity")
    if case.bolts:
        unsupported.append(f"bolts({len(case.bolts)})")
    if case.random_vibration is not None:
        unsupported.append("random_vibration")
    if case.shock is not None:
        unsupported.append("shock")
    if case.coupling is not None:
        unsupported.append(f"coupling({case.coupling!r})")
    if case.harmonic_response is not None:
        unsupported.append("harmonic_response")
    if case.transient_structural is not None:
        unsupported.append("transient_structural")
    if case.fatigue is not None:
        unsupported.append("fatigue")
    if case.topology_optimization is not None:
        unsupported.append("topology_optimization")
    if case.workflow is not None:
        unsupported.append("workflow")
    if case.requested_metrics:
        unsupported.append(f"requested_metrics({len(case.requested_metrics)})")
    return unsupported


def _resolve_material_override(
    case: CaseSpec,
    *,
    allow_model_default_material: bool,
) -> tuple[TransientThermalMaterialOverride | None, str]:
    if len(case.materials) != 1:
        raise UnsupportedTransientThermalScope(
            f"瞬态热映射当前只支持一个 materials 条目；收到 {len(case.materials)} 个，"
            "多材料热物性映射尚未验证"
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
            raise MissingTransientThermalMaterialProperties(str(exc)) from exc
        props = resolved_material.properties
        material_origin = "library"
    if props is None:
        if not allow_model_default_material:
            raise MissingTransientThermalMaterialProperties(
                "瞬态热需要单材料提供 k/cp/rho（thermal_conductivity_W_mK/specific_heat_J_kgK/"
                "density_kg_m3），或显式传入 allow_model_default_material=True 使用模型默认材料；"
                f"当前 materials[0] grade={material.grade!r} 没有可解析的显式/材质库属性"
            )
        return None, "model_default_unmodified"

    strength_fields = [
        name
        for name in ("yield_strength_Pa", "ultimate_strength_Pa")
        if getattr(props, name) is not None
    ]
    if strength_fields:
        raise UnsupportedTransientThermalScope(
            "瞬态热映射不应用强度字段，不能静默忽略: " + ", ".join(strength_fields)
        )
    missing = [
        name
        for name in (
            "density_kg_m3",
            "thermal_conductivity_W_mK",
            "specific_heat_J_kgK",
        )
        if getattr(props, name) is None
    ]
    if missing:
        prefix = (
            f"材质库条目 {material.grade!r} 缺少瞬态热所需的 k/cp/rho: "
            if material_origin == "library"
            else "瞬态热统一材料卡需要同时给出 k/cp/rho（density_kg_m3 + thermal_conductivity_W_mK + specific_heat_J_kgK）；缺少 "
        )
        raise MissingTransientThermalMaterialProperties(
            prefix
            + ", ".join(missing)
            + "；缺项不允许回退到模型默认材料（也不能与 allow_model_default_material 混用）"
        )
    for name in ("density_kg_m3", "thermal_conductivity_W_mK", "specific_heat_J_kgK"):
        value = getattr(props, name)
        if not _is_finite_number(value) or float(value) <= 0.0:
            raise MissingTransientThermalMaterialProperties(
                f"material.properties.{name} 必须是有限正数，实际为 {value!r}"
            )
    try:
        override = TransientThermalMaterialOverride(
            label=_material_label(case),
            density_kg_m3=float(props.density_kg_m3),
            thermal_conductivity_W_mK=float(props.thermal_conductivity_W_mK),
            specific_heat_J_kgK=float(props.specific_heat_J_kgK),
        )
        override.validate()
    except ValueError as exc:
        raise MissingTransientThermalMaterialProperties(f"瞬态热材料卡非法: {exc}") from exc
    mode = (
        "library_thermal_override"
        if material_origin == "library"
        else "explicit_thermal_override"
    )
    return override, mode


def _material_assumption(
    mode: str, override: TransientThermalMaterialOverride | None, grade: str | None
) -> str:
    if override is None:
        return (
            "材料：保持导入模型默认材料不变（material_mode=model_default_unmodified，"
            "thermal_overridden=False）；已显式 allow_model_default_material=True，"
            f"grade={grade!r} 仅作标签，density/k/cp 以真实求解回读为准。"
        )
    origin = "材质库解析" if mode == "library_thermal_override" else "显式材料"
    return (
        f"材料：由{origin}（grade={grade!r}）在唯一现有 Engineering Data 材料上原地覆盖 "
        f"density={override.density_kg_m3:.12g} kg/m³, "
        f"k={override.thermal_conductivity_W_mK:.12g} W/(m·K), "
        f"cp={override.specific_heat_J_kgK:.12g} J/(kg·K)"
        f"（label={override.label}，material_mode={mode}）；density 已真实写入并做回读核对，"
        "不导入新命名材料，保留导入材料已有 CTE/弹性属性并回读记录。"
    )


def _history_from_contract(
    label: str,
    raw_history: list[Any] | None,
    *,
    end_time_s: float,
    lower_exclusive: float | None = None,
    reject_all_zero: bool = False,
) -> tuple[TransientThermalHistoryPoint, ...]:
    if raw_history is None:
        return ()
    points = tuple(
        TransientThermalHistoryPoint(time_s=float(point.time_s), value=float(point.value))
        for point in raw_history
    )
    try:
        validate_history_series(
            label,
            points,
            end_time_s=end_time_s,
            lower_exclusive=lower_exclusive,
            reject_all_zero=reject_all_zero,
        )
        if label == "source_history" and any(float(p.value) < 0.0 for p in points):
            raise ValueError("source_history 的 value 不能为负（热源功率需 >= 0）")
    except ValueError as exc:
        raise InvalidTransientThermalHistory(str(exc)) from exc
    return points


def build_transient_thermal_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
    allow_model_default_material: bool = False,
    result_prefix: str = "transient_thermal",
) -> ResolvedTransientThermalCase:
    """Validate a narrow linear transient-thermal case and build its setup."""

    if not _is_finite_number(element_size_mm) or float(element_size_mm) <= 0.0:
        raise UnsupportedTransientThermalScope(
            f"element_size_mm 必须是有限正数，实际为 {element_size_mm!r}"
        )
    spec = case.transient_thermal
    if spec is None:
        raise MissingTransientThermalSpec(
            "case.transient_thermal 未提供；瞬态热 resolver 需要 transient_thermal 输入块"
        )
    if case.thermal is None:
        raise MissingTransientThermalSpec(
            "case.thermal 未提供；瞬态热复用 thermal 的空间热边界（sources/ambient_C/convection_*）"
        )

    unsupported = _unsupported_fields(case)
    if unsupported:
        raise UnsupportedTransientThermalScope(
            "当前已验证的瞬态热映射不支持这些非热输入，不能静默忽略: "
            + ", ".join(unsupported)
        )

    if spec.initial_temperature_C is None:
        raise UnsupportedTransientThermalScope(
            "单分析 transient_thermal 必须显式提供 initial_temperature_C；"
            "若初温由稳态温度场传递请使用 steady_thermal -> transient_thermal 链"
        )
    if (
        not _is_finite_number(spec.initial_temperature_C)
        or float(spec.initial_temperature_C) <= -273.15
    ):
        raise UnsupportedTransientThermalScope(
            f"transient_thermal.initial_temperature_C 必须是高于绝对零度的有限数，"
            f"实际为 {spec.initial_temperature_C!r}"
        )
    if not _is_finite_number(spec.end_time_s) or float(spec.end_time_s) <= 0.0:
        raise UnsupportedTransientThermalScope(
            f"transient_thermal.end_time_s 必须是有限正数，实际为 {spec.end_time_s!r}"
        )
    if not _is_finite_number(spec.time_step_s) or float(spec.time_step_s) <= 0.0:
        raise UnsupportedTransientThermalScope(
            f"transient_thermal.time_step_s 必须是有限正数，实际为 {spec.time_step_s!r}"
        )
    if float(spec.time_step_s) > float(spec.end_time_s):
        raise UnsupportedTransientThermalScope(
            f"transient_thermal.time_step_s={spec.time_step_s!r} 不能大于 "
            f"end_time_s={spec.end_time_s!r}"
        )

    if len(case.supports) != 1 or case.supports[0].type != "fixed":
        raise UnsupportedTransientThermalScope(
            f"瞬态热要求恰好一个 fixed support 作为定温面；收到 {len(case.supports)} 个"
        )

    material_override, material_mode = _resolve_material_override(
        case, allow_model_default_material=allow_model_default_material
    )

    spatial_case = case.model_copy(
        update={"transient_thermal": None, "workflow": None}
    )
    try:
        thermal_resolved = build_thermal_setup_from_case(
            spatial_case,
            inventory,
            element_size_mm=float(element_size_mm),
            result_prefix=result_prefix,
            allow_model_default_material=(material_override is None),
        )
    except ThermalBoundaryConflict as exc:
        raise TransientThermalBoundaryConflict(f"热边界冲突: {exc}") from exc
    except ThermalMappingError as exc:
        raise UnsupportedTransientThermalScope(str(exc)) from exc
    thermal_setup = thermal_resolved.setup
    active_body_ids = tuple(int(item) for item in thermal_resolved.active_body_ids)
    if len(active_body_ids) != 1:
        raise UnsupportedTransientThermalScope(
            f"瞬态热只支持单个活动体；收到活动体 {list(active_body_ids)}"
        )

    end_time_s = float(spec.end_time_s)
    source_history = _history_from_contract(
        "source_history",
        spec.source_history,
        end_time_s=end_time_s,
        reject_all_zero=True,
    )
    sink_temperature_history = _history_from_contract(
        "sink_temperature_history",
        spec.sink_temperature_history,
        end_time_s=end_time_s,
        lower_exclusive=-273.15,
    )
    convection_ambient_history = _history_from_contract(
        "convection_ambient_history",
        spec.convection_ambient_history,
        end_time_s=end_time_s,
        lower_exclusive=-273.15,
    )
    convection_coefficient_history = _history_from_contract(
        "convection_coefficient_history",
        spec.convection_coefficient_history,
        end_time_s=end_time_s,
        lower_exclusive=0.0,
    )
    convection_enabled = (
        bool(thermal_setup.convection_face_ids)
        and thermal_setup.ambient_C is not None
        and thermal_setup.film_coefficient_W_m2K is not None
    )
    if convection_ambient_history and not convection_enabled:
        raise UnsupportedTransientThermalScope(
            "convection_ambient_history 需要启用对流边界（convection_targets + "
            "convection_W_m2K + ambient_C）"
        )
    if convection_coefficient_history and not convection_enabled:
        raise UnsupportedTransientThermalScope(
            "convection_coefficient_history 需要启用对流边界（convection_targets + "
            "convection_W_m2K + ambient_C）"
        )

    setup = TransientThermalSetup(
        active_body_indices=active_body_ids,
        temperature_face_ids=tuple(int(x) for x in thermal_setup.temperature_face_ids),
        temperature_C=float(thermal_setup.temperature_C),
        heat_flow_face_ids=tuple(int(x) for x in thermal_setup.heat_flow_face_ids),
        heat_flow_W=thermal_setup.heat_flow_W,
        body_heat_power_W=thermal_setup.body_heat_power_W,
        body_volume_m3=thermal_setup.body_volume_m3,
        convection_face_ids=tuple(int(x) for x in thermal_setup.convection_face_ids),
        ambient_C=thermal_setup.ambient_C,
        film_coefficient_W_m2K=thermal_setup.film_coefficient_W_m2K,
        insulated_face_ids=tuple(int(x) for x in thermal_setup.insulated_face_ids),
        probe_face_ids=(),
        element_size_mm=float(element_size_mm),
        suppress_inactive_bodies=True,
        result_prefix=result_prefix,
        end_time_s=end_time_s,
        time_step_s=float(spec.time_step_s),
        initial_temperature_C=float(spec.initial_temperature_C),
        source_history=source_history,
        sink_temperature_history=sink_temperature_history,
        convection_ambient_history=convection_ambient_history,
        convection_coefficient_history=convection_coefficient_history,
        material=material_override,
    )
    setup.validate()

    material = case.materials[0]
    material_assumption = _material_assumption(
        material_mode, material_override, material.grade
    )
    time_assumption = (
        f"时间控制：end_time_s={setup.end_time_s:.12g} s，time_step_s={setup.time_step_s:.12g} s，"
        f"initial_temperature_C={setup.initial_temperature_C:.12g} °C；"
        "StepEndTime/TimeStep 按请求写入并回读；InitialTimeStep/MaximumTimeStep/MinimumTimeStep "
        "尝试写入同一步长，若 Mechanical v252 将派生时间步属性暴露为只读参数则记录实际回读值并在证据中保留，"
        "实际时间步以求解器日志/结果为准。"
    )
    history_notes: list[str] = []
    if source_history:
        history_notes.append(
            "source_history 以绝对总热源功率 W 给出时间表；体热源在脚本内按 body_volume_m3 "
            "换算为 W/m³ 后写入 Tabular Field；无时间表时使用常数 power_W。"
        )
    if sink_temperature_history:
        history_notes.append(
            "sink_temperature_history 以 °C 给出 supports 定温面的时间表，优先于常数 ambient_C/sink。"
        )
    if convection_ambient_history:
        history_notes.append(
            "convection_ambient_history 以 °C 对对流环境温度施加时间表，优先于常数 ambient_C。"
        )
    if convection_coefficient_history:
        history_notes.append(
            "convection_coefficient_history 以 W/(m²·K) 对对流膜系数施加时间表，优先于常数 convection_W_m2K。"
        )
    if history_notes:
        time_assumption += " 时间表在相邻点之间按 ANSYS Tabular Field 线性插值；" + " ".join(
            history_notes
        )
    assumptions: list[str] = [material_assumption, time_assumption]
    raw_material_props = case.materials[0].properties if case.materials else None
    unused_structural = [
        name
        for name in ("youngs_modulus_Pa", "poisson_ratio")
        if raw_material_props is not None
        and getattr(raw_material_props, name, None) is not None
    ]
    if unused_structural:
        assumptions.append(
            "material_unused_fields: 纯热分析不使用 "
            + ", ".join(unused_structural)
            + "，这些字段保留在材料卡中但不写入/不参与求解"
        )
    assumptions.extend(thermal_resolved.assumptions[1:])
    assumptions.append(
        "范围：线性瞬态热、单活动体、单热源、单材料；无辐射、相变、温度相关物性、接触热阻、"
        "非线性材料；初始温度按 uniform initial temperature 设置并做回读核对。"
    )

    thermal_source_kind = "body" if setup.body_heat_power_W is not None else "face"
    return ResolvedTransientThermalCase(
        setup=setup,
        active_body_ids=active_body_ids,
        audits=tuple(thermal_resolved.audits),
        assumptions=tuple(assumptions),
        material_mode=material_mode,
        thermal_source_kind=thermal_source_kind,
        body_volume_m3=setup.body_volume_m3,
        material_override=material_override,
    )
