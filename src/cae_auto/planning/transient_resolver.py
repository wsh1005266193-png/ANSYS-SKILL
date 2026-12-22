"""Contract-driven mapping from a CaseSpec transient case to TransientStructuralSetup.

Only the narrow v1 scope verified on ANSYS v252 is accepted here: one explicit
E/nu/rho material on one active body, one ``fixed`` support, one time-history
force/pressure excitation on that active body, ``method=msup`` with an explicit
damping ratio.  ``method=direct`` is rejected because the v252 Transient
Structural template exposes ``AnalysisSettings.SolutionMethod`` as read-only
(``ModeSuperposition``); the probe failure is recorded in the module docstring
of :mod:`cae_auto.ansys.transient_structural`.

This module is pure: no solver launch, no file I/O, no global state.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.transient_structural import (
    DEFAULT_FORCE_DIRECTION,
    DEFAULT_MAXIMUM_MODES,
    EXCITATION_FORCE,
    EXCITATION_PRESSURE,
    METHOD_DIRECT,
    METHOD_MSUP,
    TransientExcitationSetup,
    TransientHistoryPoint,
    TransientStructuralSetup,
)
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import MaterialLibraryError, resolve_structural_material
from cae_auto.planning.static_resolver import (
    SelectionAudit,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)


class TransientMappingError(ValueError):
    """Base class for contract-to-transient mapping errors."""


class MissingTransientStructuralSpec(TransientMappingError):
    """Raised when a case has no transient_structural section."""


class UnsupportedTransientScope(TransientMappingError):
    """Raised when an input is outside the verified v1 transient scope."""


class MissingTransientMaterialProperties(TransientMappingError):
    """Raised when the single material has only a grade and no explicit properties."""


class InvalidTransientHistory(TransientMappingError):
    """Raised when a time-history excitation is outside the verified scope."""


@dataclass(frozen=True)
class ResolvedTransientStructuralCase:
    setup: TransientStructuralSetup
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
                "method": setup.method,
                "active_body_indices": list(setup.active_body_indices),
                "fixed_face_ids": list(setup.fixed_face_ids),
                "excitation": {
                    "type": setup.excitation.type,
                    "face_ids": list(setup.excitation.face_ids),
                    "history": [
                        {"time_s": point.time_s, "value": point.value}
                        for point in setup.excitation.history
                    ],
                },
                "end_time_s": setup.end_time_s,
                "time_step_s": setup.time_step_s,
                "damping_ratio": setup.damping_ratio,
                "element_size_mm": setup.element_size_mm,
                "maximum_modes": setup.maximum_modes,
                "force_direction": list(setup.force_direction),
                "result_prefix": setup.result_prefix,
                "material": (
                    asdict(setup.material) if setup.material is not None else None
                ),
            },
        }


def _unsupported_fields(case: CaseSpec) -> list[str]:
    unsupported: list[str] = []
    if case.loads:
        unsupported.append(f"loads({len(case.loads)})")
    if case.gravity is not None:
        unsupported.append("gravity")
    if case.bolts:
        unsupported.append(f"bolts({len(case.bolts)})")
    if case.thermal is not None:
        unsupported.append("thermal")
    if case.random_vibration is not None:
        unsupported.append("random_vibration")
    if case.shock is not None:
        unsupported.append("shock")
    if case.coupling is not None:
        unsupported.append(f"coupling({case.coupling!r})")
    if case.harmonic_response is not None:
        unsupported.append("harmonic_response")
    if case.fatigue is not None:
        unsupported.append("fatigue")
    if case.topology_optimization is not None:
        unsupported.append("topology_optimization")
    if case.workflow is not None:
        unsupported.append("workflow")
    if case.requested_metrics:
        unsupported.append(f"requested_metrics({len(case.requested_metrics)})")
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
    return f"tr_{cleaned}"[:64]


def _face_owner_indices(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory["bodies"]:
        index = body["index"]
        for face in body.get("faces", []):
            owners[int(face["id"])] = int(index)
    return owners


def _require_faces_on_active_body(
    face_ids: tuple[int, ...],
    active_body_id: int,
    owners: dict[int, int],
    label: str,
) -> None:
    foreign = [face_id for face_id in face_ids if owners.get(face_id) != active_body_id]
    if foreign:
        raise UnsupportedTransientScope(
            f"{label} 面 {foreign} 不属于活动体 {active_body_id}；"
            "抑制体上的约束/载荷尚未验证，不能静默接受"
        )


def build_transient_structural_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    maximum_modes: int = DEFAULT_MAXIMUM_MODES,
    result_prefix: str | None = None,
) -> ResolvedTransientStructuralCase:
    """Resolve one v1 MSUP time-history transient CaseSpec.

    Supported scope: one explicit-property material (E/nu/rho), one active body,
    one ``fixed`` support, one force/pressure excitation with a strictly
    increasing history starting at t=0, ``method=msup`` with explicit
    ``damping_ratio`` in (0, 1) and ``time_step_s <= end_time_s``.  Top-level
    ``loads/gravity/bolts/thermal/random_vibration/shock/coupling/
    harmonic_response/fatigue/topology_optimization/workflow/requested_metrics``
    are rejected rather than ignored.
    """
    spec = case.transient_structural
    if spec is None:
        raise MissingTransientStructuralSpec(
            "case 未提供 transient_structural；本映射只处理瞬态结构时程输入"
        )

    unsupported = _unsupported_fields(case)
    if unsupported:
        raise UnsupportedTransientScope(
            "当前已验证的瞬态结构映射不支持这些输入，不能静默忽略: "
            + "; ".join(unsupported)
        )

    if spec.method == METHOD_DIRECT:
        raise UnsupportedTransientScope(
            "transient_structural.method='direct'：v252 probe directapi01 实测 "
            "Transient Structural 模板的 AnalysisSettings.SolutionMethod 为只读 "
            "(ModeSuperposition)，赋 HarmonicMethod.Full 抛 ValueError(read-only)；"
            "直接积分法尚未验证，v1 仅支持 method='msup'"
        )
    if spec.method != METHOD_MSUP:
        raise UnsupportedTransientScope(
            f"transient_structural.method={spec.method!r} 不受支持；v1 仅支持 'msup'"
        )
    if spec.damping_ratio is None:
        raise UnsupportedTransientScope("method='msup' 需要显式 damping_ratio")
    if not math.isfinite(float(spec.damping_ratio)) or not (
        0.0 < float(spec.damping_ratio) < 1.0
    ):
        raise UnsupportedTransientScope(
            f"transient_structural.damping_ratio={spec.damping_ratio!r} 必须在 (0, 1) 内"
        )
    if not math.isfinite(float(spec.end_time_s)) or float(spec.end_time_s) <= 0.0:
        raise UnsupportedTransientScope(
            f"transient_structural.end_time_s={spec.end_time_s!r} 必须是有限正数"
        )
    if not math.isfinite(float(spec.time_step_s)) or float(spec.time_step_s) <= 0.0:
        raise UnsupportedTransientScope(
            f"transient_structural.time_step_s={spec.time_step_s!r} 必须是有限正数"
        )
    if float(spec.time_step_s) > float(spec.end_time_s):
        raise UnsupportedTransientScope(
            f"transient_structural.time_step_s={spec.time_step_s!r} 不能大于 "
            f"end_time_s={spec.end_time_s!r}"
        )

    if not isinstance(element_size_mm, (int, float)) or isinstance(element_size_mm, bool):
        raise InvalidTransientHistory(
            f"element_size_mm 必须是有限正数，实际为 {element_size_mm!r}"
        )
    if not math.isfinite(float(element_size_mm)) or float(element_size_mm) <= 0.0:
        raise InvalidTransientHistory(
            f"element_size_mm 必须是有限正数，实际为 {element_size_mm!r}"
        )
    if (
        not isinstance(maximum_modes, int)
        or isinstance(maximum_modes, bool)
        or maximum_modes <= 0
    ):
        raise InvalidTransientHistory(
            f"maximum_modes 必须是正整数，实际为 {maximum_modes!r}"
        )

    if len(case.materials) != 1:
        raise UnsupportedTransientScope(
            "当前只支持单材料；收到 "
            f"{len(case.materials)} 个 materials 条目，多材料尚未在本映射验证"
        )
    material = case.materials[0]
    try:
        resolved_material = resolve_structural_material(material)
    except MaterialLibraryError as exc:
        raise MissingTransientMaterialProperties(str(exc)) from exc
    props = resolved_material.properties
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
        raise UnsupportedTransientScope(
            "当前瞬态结构映射只应用 E/nu/rho，不能静默忽略已给材料字段: "
            + ", ".join(unapplied_material_fields)
        )
    for name in ("youngs_modulus_Pa", "poisson_ratio", "density_kg_m3"):
        value = getattr(props, name)
        if not math.isfinite(float(value)):
            raise MissingTransientMaterialProperties(
                f"material.properties.{name} 必须是有限显式值，实际为 {value!r}"
            )

    if len(case.supports) != 1:
        raise UnsupportedTransientScope(
            f"当前只支持单个 fixed support 条目；收到 {len(case.supports)} 个"
        )
    if case.supports[0].type != "fixed":
        raise UnsupportedTransientScope(
            f"不支持的 support type: {case.supports[0].type!r}"
        )

    excitation = spec.excitation
    if excitation.type not in (EXCITATION_FORCE, EXCITATION_PRESSURE):
        raise UnsupportedTransientScope(
            f"excitation.type={excitation.type!r} 不受支持；仅支持 force/pressure"
        )
    history_points: list[TransientHistoryPoint] = []
    for index, point in enumerate(excitation.history):
        if not math.isfinite(float(point.time_s)) or float(point.time_s) < 0.0:
            raise InvalidTransientHistory(
                f"history[{index}].time_s={point.time_s!r} 必须是有限非负数"
            )
        if not math.isfinite(float(point.value)):
            raise InvalidTransientHistory(
                f"history[{index}].value={point.value!r} 必须是有限数"
            )
        if excitation.type == EXCITATION_PRESSURE and float(point.value) < 0.0:
            raise InvalidTransientHistory(
                f"history[{index}].value={point.value!r}：pressure 时间历程不能为负"
            )
        history_points.append(
            TransientHistoryPoint(time_s=float(point.time_s), value=float(point.value))
        )
    if len(history_points) < 2:
        raise InvalidTransientHistory("excitation.history 至少需要 2 个时间点")
    if history_points[0].time_s != 0.0:
        raise InvalidTransientHistory(
            f"excitation.history 必须从 time_s=0 开始，实际首点为 {history_points[0].time_s!r}"
        )
    for previous, current in zip(history_points, history_points[1:]):
        if current.time_s <= previous.time_s:
            raise InvalidTransientHistory(
                "excitation.history.time_s 必须严格递增："
                f"{previous.time_s!r} -> {current.time_s!r}"
            )
    if history_points[-1].time_s > float(spec.end_time_s):
        raise InvalidTransientHistory(
            f"excitation.history 末点 time_s={history_points[-1].time_s!r} 超过 "
            f"end_time_s={spec.end_time_s!r}；载荷历程超出求解时长的截断/外推语义未验证"
        )

    active_bodies, body_audit = resolve_body_selector(
        case, material.target, inventory
    )
    if len(active_bodies) != 1:
        raise UnsupportedTransientScope(
            f"当前只支持单个活动体；selector {material.target!r} 解析到 "
            f"{len(active_bodies)} 个实体 {active_bodies}"
        )
    assert_active_bodies_not_suppressed(inventory, active_bodies, material.target)
    active_body_id = int(active_bodies[0])

    fixed_ids, fixed_audit = resolve_face_selector(
        case, case.supports[0].target, inventory
    )
    if not fixed_ids:
        raise UnsupportedTransientScope(
            f"fixed support selector {case.supports[0].target!r} 未解析到任何面"
        )
    excitation_ids, excitation_audit = resolve_face_selector(
        case, excitation.target, inventory
    )
    if not excitation_ids:
        raise UnsupportedTransientScope(
            f"excitation selector {excitation.target!r} 未解析到任何面"
        )
    owners = _face_owner_indices(inventory)
    _require_faces_on_active_body(
        tuple(fixed_ids), active_body_id, owners, "fixed support"
    )
    _require_faces_on_active_body(
        tuple(excitation_ids), active_body_id, owners, "excitation"
    )

    override = SingleMaterialOverride(
        label=_material_label(case, material.grade),
        youngs_modulus_Pa=float(props.youngs_modulus_Pa),
        poisson_ratio=float(props.poisson_ratio),
        density_kg_m3=float(props.density_kg_m3),
    )
    override.validate()

    prefix = (
        result_prefix if result_prefix is not None else _default_result_prefix(case.case_id)
    )
    setup = TransientStructuralSetup(
        method=spec.method,
        active_body_indices=(active_body_id,),
        fixed_face_ids=tuple(int(item) for item in fixed_ids),
        excitation=TransientExcitationSetup(
            type=excitation.type,
            face_ids=tuple(int(item) for item in excitation_ids),
            history=tuple(history_points),
        ),
        end_time_s=float(spec.end_time_s),
        time_step_s=float(spec.time_step_s),
        damping_ratio=float(spec.damping_ratio),
        element_size_mm=float(element_size_mm),
        maximum_modes=int(maximum_modes),
        force_direction=DEFAULT_FORCE_DIRECTION,
        result_prefix=prefix,
        material=override,
    )

    last_history_time = history_points[-1].time_s
    assumptions = (
        "linear_elastic_small_deformation: 线弹性小变形；无接触/塑性/大变形选项，"
        "MSUP 线性叠加",
        f"method: {setup.method}；内部 Model.AddModalAnalysis() 建 Modal，"
        f"最大 {setup.maximum_modes} 阶；InitialCondition.ModalEnvironmentTransientMSUPIC 链接；"
        "超过该阶数的模态未计入",
        f"damping: ConstantDampingRatio={setup.damping_ratio} 施加在 Transient "
        "AnalysisSettings（v252 模板 Modal 阻尼属性只读）；模态分析阻尼来自模板",
        f"time: StepEndTime={setup.end_time_s} s, TimeStep/Initial/Min/Max="
        f"{setup.time_step_s} s；Ansys Tabular Data 在相邻点之间线性插值；"
        f"history 末点 t={last_history_time} s",
        (
            f"excitation: {setup.excitation.type} 作用于面 {list(setup.excitation.face_ids)}；"
            + (
                "force 标量时间历程沿全局 +Y (direction=(0.0, 1.0, 0.0)) 施加到 "
                "YComponent，X/Z 为 0；负值允许反向"
                if setup.excitation.type == EXCITATION_FORCE
                else "pressure 为面法向正压力，时间历程值非负 (Pa)"
            )
        ),
        f"material: 单个既有材料原地覆盖 E={props.youngs_modulus_Pa} Pa, "
        f"nu={props.poisson_ratio}, rho={props.density_kg_m3} kg/m^3 "
        f"(label={override.label})",
        "mesh: UseAdaptiveSizing=False + 显式 ElementSize，GenerateMesh 后回读核对",
        "direct 不可用: v252 Transient Structural 模板 SolutionMethod 只读 "
        "ModeSuperposition（probe directapi01），v1 仅接受 method=msup",
    )
    return ResolvedTransientStructuralCase(
        setup=setup,
        active_body_ids=(active_body_id,),
        audits=(body_audit, fixed_audit, excitation_audit),
        assumptions=assumptions,
    )
