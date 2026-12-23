"""Contract-driven mapping from a CaseSpec random-vibration case to ModalRandomSetup.

Only the narrow scope exercised by a real ANSYS benchmark is accepted here.
Every other contract field is rejected explicitly instead of being silently
dropped.  This module is pure: no solver launch, no file I/O, no global state.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.planning.modal_plan import resolve_rv_modal_plan
from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.modal_random import (
    ALLOWED_OUTPUTS,
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
    ModalRandomSetup,
    PSDPoint,
)
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import MaterialLibraryError, resolve_structural_material
from cae_auto.planning.scope_guard import unsupported_top_level_fields
from cae_auto.planning.static_resolver import (
    SelectionAudit,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)

POSITIVE_AXIS_MAP: dict[str, str] = {"X": "X", "Y": "Y", "Z": "Z"}
TEMPLATE_DEFAULT_DAMPING_RATIO = 0.01
DEFAULT_MAXIMUM_MODES = 6
DEFAULT_LINEARITY_SCALE_FACTOR = 4.0
DEFAULT_OUTPUTS: tuple[str, ...] = (
    OUTPUT_DIRECTIONAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
)


class ModalRandomMappingError(ValueError):
    """Base class for contract-to-random-vibration mapping errors."""


class MissingRandomVibrationSpec(ModalRandomMappingError):
    """Raised when a case has no random_vibration section."""


class UnsupportedRandomVibrationScope(ModalRandomMappingError):
    """Raised when a contract input is outside the verified narrow scope."""


class MissingRandomMaterialProperties(ModalRandomMappingError):
    """Raised when the single material has only a grade and no explicit properties."""


@dataclass(frozen=True)
class ResolvedRandomVibrationCase:
    setup: ModalRandomSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        setup = self.setup
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "setup": {
                "active_body_indices": list(setup.active_body_indices),
                "fixed_face_ids": list(setup.fixed_face_ids),
                "psd_points": [
                    {
                        "frequency_hz": point.frequency_hz,
                        "level_g2_per_hz": point.level_g2_per_hz,
                    }
                    for point in setup.psd_points
                ],
                "direction": setup.direction,
                "element_size_mm": setup.element_size_mm,
                "outputs": list(setup.outputs),
                "maximum_modes": setup.maximum_modes,
                "linearity_scale_factor": setup.linearity_scale_factor,
                "result_prefix": setup.result_prefix,
                "material": (
                    asdict(setup.material) if setup.material is not None else None
                ),
            },
        }


def _unsupported_fields(case: CaseSpec) -> list[str]:
    rv = case.random_vibration
    assert rv is not None
    unsupported: list[str] = unsupported_top_level_fields(case, {"random_vibration"})
    if rv.damping_ratio is not None:
        unsupported.append(
            f"random_vibration.damping_ratio={rv.damping_ratio!r}"
            f"（模板默认 {TEMPLATE_DEFAULT_DAMPING_RATIO}，尚未参数化）"
        )
    return unsupported


def _material_label(case: CaseSpec, grade: str | None) -> str:
    if grade and grade.isascii() and 0 < len(grade) <= 64:
        return grade
    stem = re.sub(r"[^A-Za-z0-9_]", "_", case.case_id)
    if not stem or not stem[0].isalnum():
        stem = "case_" + stem
    return stem[:59] + "_mat1"


def _default_result_prefix(case_id: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", case_id).strip("_")
    if not cleaned:
        cleaned = "case"
    return f"rv_{cleaned}"[:64]


def _face_owner_indices(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory["bodies"]:
        index = body["index"]
        for face in body.get("faces", []):
            owners[int(face["id"])] = int(index)
    return owners


def build_modal_random_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    maximum_modes: int | None = None,
    outputs: tuple[str, ...] = DEFAULT_OUTPUTS,
    linearity_scale_factor: float = DEFAULT_LINEARITY_SCALE_FACTOR,
    result_prefix: str | None = None,
) -> ResolvedRandomVibrationCase:
    """Resolve one base-excitation random-vibration CaseSpec.

    Supported scope: one explicit-property material, one active body, one
    ``fixed`` support entry, positive X/Y/Z direction, positive PSD ordinates,
    base excitation only.  ``loads``, ``gravity``, ``thermal``, ``bolts``,
    ``shock`` and a non-null ``damping_ratio`` are rejected rather than ignored.
    """
    rv = case.random_vibration
    if rv is None:
        raise MissingRandomVibrationSpec(
            "case 未提供 random_vibration；本映射只处理基础随机振动输入"
        )
    if maximum_modes is None:
        modal_plan = resolve_rv_modal_plan(rv, legacy_default=DEFAULT_MAXIMUM_MODES)
        maximum_modes = modal_plan.maximum_modes
    elif isinstance(maximum_modes, bool) or not isinstance(maximum_modes, int) or maximum_modes <= 0:
        raise UnsupportedRandomVibrationScope(
            f"maximum_modes 必须为正整数，收到 {maximum_modes!r}"
        )

    unsupported = _unsupported_fields(case)
    if unsupported:
        raise UnsupportedRandomVibrationScope(
            "当前已验证的随机振动映射不支持这些输入，不能静默忽略: "
            + "; ".join(unsupported)
        )

    if len(case.materials) != 1:
        raise UnsupportedRandomVibrationScope(
            "当前只支持单材料；收到 "
            f"{len(case.materials)} 个 materials 条目，多材料尚未在本映射验证"
        )
    material = case.materials[0]
    try:
        resolved_material = resolve_structural_material(material)
    except MaterialLibraryError as exc:
        raise MissingRandomMaterialProperties(str(exc)) from exc
    props = resolved_material.properties

    if len(case.supports) != 1:
        raise UnsupportedRandomVibrationScope(
            f"当前只支持单个 fixed support 条目；收到 {len(case.supports)} 个"
        )
    if case.supports[0].type != "fixed":
        raise UnsupportedRandomVibrationScope(
            f"不支持的 support type: {case.supports[0].type!r}"
        )

    axis = POSITIVE_AXIS_MAP.get(rv.direction)
    if axis is None:
        raise UnsupportedRandomVibrationScope(
            f"random_vibration.direction={rv.direction!r}："
            "PSDGAcceleration 仅验证了 X/Y/Z 正轴；负方向尚未验证，"
            "不能静默去掉负号"
        )

    psd_points: list[PSDPoint] = []
    for index, point in enumerate(rv.psd):
        if point.psd_g2_Hz <= 0.0:
            raise UnsupportedRandomVibrationScope(
                f"random_vibration.psd[{index}].psd_g2_Hz="
                f"{point.psd_g2_Hz!r}：当前仅支持严格正 PSD 幅值"
            )
        psd_points.append(
            PSDPoint(
                frequency_hz=float(point.frequency_Hz),
                level_g2_per_hz=float(point.psd_g2_Hz),
            )
        )

    active_bodies, body_audit = resolve_body_selector(
        case, material.target, inventory
    )
    if len(active_bodies) != 1:
        raise UnsupportedRandomVibrationScope(
            f"当前只支持单个活动体；selector {material.target!r} 解析到 "
            f"{len(active_bodies)} 个实体 {active_bodies}"
        )
    assert_active_bodies_not_suppressed(inventory, active_bodies, material.target)

    fixed_ids, fixed_audit = resolve_face_selector(
        case, case.supports[0].target, inventory
    )
    if not fixed_ids:
        raise UnsupportedRandomVibrationScope(
            f"fixed support selector {case.supports[0].target!r} 未解析到任何面"
        )
    owners = _face_owner_indices(inventory)
    foreign = [
        face_id
        for face_id in fixed_ids
        if owners.get(face_id) != active_bodies[0]
    ]
    if foreign:
        raise UnsupportedRandomVibrationScope(
            f"fixed support 面 {foreign} 不属于活动体 {active_bodies[0]}；"
            "抑制体上的固定约束尚未验证，不能静默接受"
        )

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
        raise UnsupportedRandomVibrationScope(
            "当前随机振动映射只应用 E/nu/rho，不能静默忽略已给材料字段: "
            + ", ".join(unapplied_material_fields)
        )
    override = SingleMaterialOverride(
        label=_material_label(case, material.grade),
        youngs_modulus_Pa=float(props.youngs_modulus_Pa),
        poisson_ratio=float(props.poisson_ratio),
        density_kg_m3=float(props.density_kg_m3),
    )
    override.validate()

    if not outputs:
        raise ModalRandomMappingError("outputs 不能为空")
    if len(set(outputs)) != len(outputs):
        raise ModalRandomMappingError("outputs 不能重复")
    unknown_outputs = [name for name in outputs if name not in ALLOWED_OUTPUTS]
    if unknown_outputs:
        raise ModalRandomMappingError(
            f"outputs 含不支持项 {unknown_outputs!r}，允许 {list(ALLOWED_OUTPUTS)!r}"
        )

    prefix = (
        result_prefix
        if result_prefix is not None
        else _default_result_prefix(case.case_id)
    )
    setup = ModalRandomSetup(
        active_body_indices=tuple(active_bodies),
        fixed_face_ids=tuple(fixed_ids),
        psd_points=tuple(psd_points),
        direction=axis,
        element_size_mm=element_size_mm,
        outputs=tuple(outputs),
        maximum_modes=maximum_modes,
        linearity_scale_factor=linearity_scale_factor,
        result_prefix=prefix,
        material=override,
    )
    assumptions = (
        "base_excitation_only: loads/gravity/thermal/bolts/shock 必须为空或 None；"
        "静力/工作载荷被显式拒绝，不与基础随机振动叠加",
        "material: 单个导入模型既有材料原地改为 "
        f"E={props.youngs_modulus_Pa} Pa, nu={props.poisson_ratio}, "
        f"rho={props.density_kg_m3} kg/m^3 (label={override.label})",
        f"damping: 模板默认 {TEMPLATE_DEFAULT_DAMPING_RATIO}（1%）来自求解日志；"
        "damping_ratio 输入被拒绝，尚未参数化",
        f"modal_basis: maximum_modes={maximum_modes}；超过该阶数的模态未计算",
        f"linearity_check: PSD 幅值先乘 {linearity_scale_factor} 求解再恢复 1.0，"
        "最终工程状态为 1×",
    )
    return ResolvedRandomVibrationCase(
        setup=setup,
        active_body_ids=tuple(active_bodies),
        audits=(body_audit, fixed_audit),
        assumptions=assumptions,
    )
