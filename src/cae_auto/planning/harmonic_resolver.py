"""Contract-driven mapping from a CaseSpec harmonic-response case to setup.

Only the narrow standalone scope exercised by the live MSUP benchmark is
accepted here: one explicit-property material, one active body, one ``fixed``
support entry, one force/pressure harmonic excitation, and a positive linear
frequency sweep.  Every other contract field is rejected explicitly instead of
being silently dropped.  This module is pure: no solver launch, no file I/O,
no global state.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.harmonic_response import (
    ALLOWED_EXCITATION_TYPES,
    ALLOWED_OUTPUTS,
    DEFAULT_FORCE_DIRECTION_AXIS,
    OUTPUT_EQUIVALENT_STRESS,
    OUTPUT_TOTAL_DEFORMATION,
    HarmonicResponseSetup,
)
from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.contract.models import CaseSpec
from cae_auto.materials import MaterialLibraryError, resolve_structural_material
from cae_auto.planning.static_resolver import (
    SelectionAudit,
    assert_active_bodies_not_suppressed,
    resolve_body_selector,
    resolve_face_selector,
)

DEFAULT_MAXIMUM_MODES = 6
DEFAULT_OUTPUTS: tuple[str, ...] = (
    OUTPUT_TOTAL_DEFORMATION,
    OUTPUT_EQUIVALENT_STRESS,
)


class HarmonicMappingError(ValueError):
    """Base class for contract-to-harmonic-response mapping errors."""


class MissingHarmonicResponseSpec(HarmonicMappingError):
    """Raised when a case has no harmonic_response section."""


class UnsupportedHarmonicScope(HarmonicMappingError):
    """Raised when a contract input is outside the verified narrow scope."""


class MissingHarmonicMaterialProperties(HarmonicMappingError):
    """Raised when the single material has only a grade and no explicit properties."""


@dataclass(frozen=True)
class ResolvedHarmonicCase:
    setup: HarmonicResponseSetup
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
                "excitation_type": setup.excitation_type,
                "excitation_face_ids": list(setup.excitation_face_ids),
                "excitation_amplitude": setup.excitation_amplitude,
                "excitation_phase_deg": setup.excitation_phase_deg,
                "force_direction_axis": setup.force_direction_axis,
                "start_hz": setup.start_hz,
                "end_hz": setup.end_hz,
                "points": setup.points,
                "damping_ratio": setup.damping_ratio,
                "element_size_mm": setup.element_size_mm,
                "maximum_modes": setup.maximum_modes,
                "outputs": list(setup.outputs),
                "result_prefix": setup.result_prefix,
                "material": (
                    asdict(setup.material) if setup.material is not None else None
                ),
            },
        }


def _unsupported_fields(case: CaseSpec) -> list[str]:
    harmonic = case.harmonic_response
    assert harmonic is not None
    unsupported: list[str] = []
    if case.loads:
        unsupported.append(f"loads({len(case.loads)})")
    if case.gravity is not None:
        unsupported.append("gravity")
    if case.thermal is not None:
        unsupported.append("thermal")
    if case.bolts:
        unsupported.append(f"bolts({len(case.bolts)})")
    if case.random_vibration is not None:
        unsupported.append("random_vibration")
    if case.shock is not None:
        unsupported.append("shock")
    if case.coupling is not None:
        unsupported.append("coupling")
    if case.workflow is not None:
        unsupported.append("workflow(链式谐响应请走 workflow resolver)")
    if case.transient_structural is not None:
        unsupported.append("transient_structural")
    if case.fatigue is not None:
        unsupported.append("fatigue")
    if case.topology_optimization is not None:
        unsupported.append("topology_optimization")
    if case.requested_metrics:
        unsupported.append(f"requested_metrics({len(case.requested_metrics)})")
    if harmonic.method != "msup":
        unsupported.append(f"harmonic_response.method={harmonic.method!r}")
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
    return f"harmonic_{cleaned}"[:64]


def _face_owner_indices(inventory: dict[str, Any]) -> dict[int, int]:
    owners: dict[int, int] = {}
    for body in inventory["bodies"]:
        index = body["index"]
        for face in body.get("faces", []):
            owners[int(face["id"])] = int(index)
    return owners


def _require_finite(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise UnsupportedHarmonicScope(f"{label} 必须是有限数，实际为 {value!r}")
    return float(value)


def build_harmonic_response_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float,
    maximum_modes: int = DEFAULT_MAXIMUM_MODES,
    outputs: tuple[str, ...] = DEFAULT_OUTPUTS,
    result_prefix: str | None = None,
    force_direction_axis: str = DEFAULT_FORCE_DIRECTION_AXIS,
) -> ResolvedHarmonicCase:
    """Resolve one standalone Modal -> Harmonic (MSUP) CaseSpec.

    Supported scope: one explicit-property material, one active body, one
    ``fixed`` support entry, one force/pressure harmonic excitation on faces of
    the active body, and a positive linear frequency sweep.  Any other
    top-level analysis field is rejected rather than ignored.
    """
    harmonic = case.harmonic_response
    if harmonic is None:
        raise MissingHarmonicResponseSpec(
            "case 未提供 harmonic_response；本映射只处理 MSUP 谐响应输入"
        )

    unsupported = _unsupported_fields(case)
    if unsupported:
        raise UnsupportedHarmonicScope(
            "当前已验证的谐响应映射不支持这些输入，不能静默忽略: "
            + "; ".join(unsupported)
        )

    if len(case.materials) != 1:
        raise UnsupportedHarmonicScope(
            "当前只支持单材料；收到 "
            f"{len(case.materials)} 个 materials 条目，多材料尚未在本映射验证"
        )
    material = case.materials[0]
    try:
        resolved_material = resolve_structural_material(material)
    except MaterialLibraryError as exc:
        raise MissingHarmonicMaterialProperties(str(exc)) from exc
    props = resolved_material.properties
    e_pa = _require_finite(props.youngs_modulus_Pa, "material.youngs_modulus_Pa")
    nu = _require_finite(props.poisson_ratio, "material.poisson_ratio")
    rho = _require_finite(props.density_kg_m3, "material.density_kg_m3")
    if e_pa <= 0.0 or rho <= 0.0 or not (-1.0 < nu < 0.5):
        raise UnsupportedHarmonicScope(
            f"材料 E/nu/rho 非法：E={e_pa!r}, nu={nu!r}, rho={rho!r}"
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
        raise UnsupportedHarmonicScope(
            "当前谐响应映射只应用 E/nu/rho，不能静默忽略已给材料字段: "
            + ", ".join(unapplied_material_fields)
        )

    if len(case.supports) != 1:
        raise UnsupportedHarmonicScope(
            f"当前只支持单个 fixed support 条目；收到 {len(case.supports)} 个"
        )
    if case.supports[0].type != "fixed":
        raise UnsupportedHarmonicScope(
            f"不支持的 support type: {case.supports[0].type!r}"
        )

    excitation = harmonic.excitation
    if excitation.type not in ALLOWED_EXCITATION_TYPES:
        raise UnsupportedHarmonicScope(
            f"不支持的 excitation.type: {excitation.type!r}，允许 {ALLOWED_EXCITATION_TYPES!r}"
        )
    amplitude = _require_finite(excitation.amplitude, "harmonic_response.excitation.amplitude")
    if amplitude <= 0.0:
        raise UnsupportedHarmonicScope(
            f"harmonic_response.excitation.amplitude 必须为正数，实际为 {amplitude!r}"
        )
    phase_deg = _require_finite(excitation.phase_deg, "harmonic_response.excitation.phase_deg")
    if excitation.type == "pressure" and abs(phase_deg) > 1.0e-12:
        raise UnsupportedHarmonicScope(
            "v252 harmonic Pressure.PhaseAngle/MagnitudeImag 为只读属性"
            "（probe api_probe04 在全部 LoadDefineBy 模式下验证），"
            f"pressure phase_deg={phase_deg!r} 尚未打通，不能静默按 0 处理"
        )

    freq = harmonic.frequency_range
    start_hz = _require_finite(freq.start_Hz, "harmonic_response.frequency_range.start_Hz")
    end_hz = _require_finite(freq.end_Hz, "harmonic_response.frequency_range.end_Hz")
    if start_hz <= 0.0 or end_hz <= 0.0:
        raise UnsupportedHarmonicScope(
            f"频率范围必须为正：start_Hz={start_hz!r}, end_Hz={end_hz!r}"
        )
    if end_hz <= start_hz:
        raise UnsupportedHarmonicScope(
            f"end_Hz 必须大于 start_Hz（零宽扫频未验证）：{end_hz!r} <= {start_hz!r}"
        )
    if isinstance(freq.points, bool) or not isinstance(freq.points, int) or not (2 <= freq.points <= 1000):
        raise UnsupportedHarmonicScope(
            f"frequency_range.points 必须是 2..1000 的整数，实际为 {freq.points!r}"
        )
    damping = _require_finite(harmonic.damping_ratio, "harmonic_response.damping_ratio")
    if not (0.0 < damping < 1.0):
        raise UnsupportedHarmonicScope(
            f"harmonic_response.damping_ratio 必须在 (0, 1) 内，实际为 {damping!r}"
        )

    active_bodies, body_audit = resolve_body_selector(
        case, material.target, inventory
    )
    if len(active_bodies) != 1:
        raise UnsupportedHarmonicScope(
            f"当前只支持单个活动体；selector {material.target!r} 解析到 "
            f"{len(active_bodies)} 个实体 {active_bodies}"
        )
    assert_active_bodies_not_suppressed(inventory, active_bodies, material.target)

    fixed_ids, fixed_audit = resolve_face_selector(
        case, case.supports[0].target, inventory
    )
    if not fixed_ids:
        raise UnsupportedHarmonicScope(
            f"fixed support selector {case.supports[0].target!r} 未解析到任何面"
        )
    excitation_ids, excitation_audit = resolve_face_selector(
        case, excitation.target, inventory
    )
    if not excitation_ids:
        raise UnsupportedHarmonicScope(
            f"harmonic excitation selector {excitation.target!r} 未解析到任何面"
        )
    owners = _face_owner_indices(inventory)
    for label, face_ids in (("fixed support", fixed_ids), ("harmonic excitation", excitation_ids)):
        foreign = [
            face_id
            for face_id in face_ids
            if owners.get(face_id) != active_bodies[0]
        ]
        if foreign:
            raise UnsupportedHarmonicScope(
                f"{label} 面 {foreign} 不属于活动体 {active_bodies[0]}；"
                "抑制体上的约束/激励尚未验证，不能静默接受"
            )

    if force_direction_axis not in ("X", "Y", "Z"):
        raise HarmonicMappingError(
            f"force_direction_axis 必须是 X/Y/Z 之一，实际为 {force_direction_axis!r}"
        )
    if not math.isfinite(float(element_size_mm)) or float(element_size_mm) <= 0.0:
        raise HarmonicMappingError(
            f"element_size_mm 必须是有限正数，实际为 {element_size_mm!r}"
        )
    if isinstance(maximum_modes, bool) or not isinstance(maximum_modes, int) or maximum_modes <= 0:
        raise HarmonicMappingError(
            f"maximum_modes 必须是正整数，实际为 {maximum_modes!r}"
        )
    if not outputs:
        raise HarmonicMappingError("outputs 不能为空")
    if len(set(outputs)) != len(outputs):
        raise HarmonicMappingError("outputs 不能重复")
    unknown_outputs = [name for name in outputs if name not in ALLOWED_OUTPUTS]
    if unknown_outputs:
        raise HarmonicMappingError(
            f"outputs 含不支持项 {unknown_outputs!r}，允许 {list(ALLOWED_OUTPUTS)!r}"
        )

    override = SingleMaterialOverride(
        label=_material_label(case, material.grade),
        youngs_modulus_Pa=e_pa,
        poisson_ratio=nu,
        density_kg_m3=rho,
    )
    override.validate()

    prefix = (
        result_prefix
        if result_prefix is not None
        else _default_result_prefix(case.case_id)
    )
    setup = HarmonicResponseSetup(
        active_body_indices=tuple(active_bodies),
        fixed_face_ids=tuple(fixed_ids),
        excitation_type=excitation.type,
        excitation_face_ids=tuple(excitation_ids),
        excitation_amplitude=amplitude,
        excitation_phase_deg=phase_deg,
        start_hz=start_hz,
        end_hz=end_hz,
        points=int(freq.points),
        damping_ratio=damping,
        element_size_mm=float(element_size_mm),
        maximum_modes=maximum_modes,
        result_prefix=prefix,
        outputs=tuple(outputs),
        force_direction_axis=force_direction_axis,
        material=override,
    )
    assumptions = (
        "method_msup: 模板 Harmonic Response 自身 Harmonic 分析 + "
        "Model.AddModalAnalysis()，经 InitialCondition.ModalEnvironmentHarmonicIC 链接",
        "material: 单个导入模型既有材料原地改为 "
        f"E={e_pa} Pa, nu={nu}, rho={rho} kg/m^3 (label={override.label})",
        "excitation: 单个 " + excitation.type + " 激励作用于活动体面；"
        f"amplitude={amplitude} {'N' if excitation.type == 'force' else 'Pa'}, "
        f"phase={phase_deg} deg；"
        + (
            f"v1 契约无方向字段，力按全局 +{force_direction_axis} 施加；"
            "幅值与相位经 DefineBy=Components 的 X/Y/ZComponent 与对应 PhaseAngle 写入"
            if excitation.type == "force"
            else "压力按面法向施加（Magnitude 可写；PhaseAngle 只读，当前要求 phase_deg=0）"
        ),
        f"frequency: linear sweep {start_hz}..{end_hz} Hz, points={int(freq.points)}；"
        f"Mechanical SolutionIntervals={int(freq.points) - 1}（Interval 数 = 点数 - 1）",
        f"damping: Harmonic AnalysisSettings.DampingRatio={damping}（显式写入并回读）；"
        f"modal_basis: MaximumModesToFind={maximum_modes}，超过该阶数模态未计算",
        "mesh: UseAdaptiveSizing=False 后设 ElementSize="
        f"{float(element_size_mm)} mm 并 GenerateMesh 回读",
        "constraint: FixedSupport 加在上游 Modal 分析，经 MSUP 链接传递；"
        "激励加在 Harmonic 分析",
    )
    return ResolvedHarmonicCase(
        setup=setup,
        active_body_ids=tuple(active_bodies),
        audits=(body_audit, fixed_audit, excitation_audit),
        assumptions=assumptions,
    )
