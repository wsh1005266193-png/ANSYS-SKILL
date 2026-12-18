"""Contract-driven single-group resolver: static loads -> stress-life fatigue.

Pure mapping from a :class:`CaseSpec` with top-level ``fatigue`` and an observed
Mechanical geometry inventory to a :class:`StaticFatigueSetup` (reusing the
verified static-loads resolver).  No solver launch, no file I/O, no global state.

Scope: the existing verified static-loads scope (single explicit-property
material E/nu/rho, one fixed support, gravity / force / pressure) plus a
``method: stress_life`` FatigueSpec.  Workflow chains, vibration upstreams,
history loading without history data, spectral/frequency options and every
other analysis family are rejected explicitly instead of being ignored.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from cae_auto.ansys.fatigue_static import (
    DEFAULT_INFINITE_LIFE_CYCLES,
    FatigueSnPoint,
    StaticFatigueSetup,
    StressLifeFatigueConfig,
    loading_type_readback_label,
    stress_component_readback_label,
)
from cae_auto.contract.models import CaseSpec, FatigueSpec
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import SelectionAudit, StaticMappingError


class FatigueMappingError(StaticMappingError):
    """Base class for contract-to-fatigue-solver mapping errors."""


class MissingFatigueSpec(FatigueMappingError):
    """Raised when the case has no top-level ``fatigue`` section."""


class UnsupportedFatigueScope(FatigueMappingError):
    """Raised when a contract input is outside the verified static-fatigue scope."""


@dataclass(frozen=True)
class ResolvedFatigueStaticCase:
    """Resolved static->fatigue setup plus selection evidence and assumptions."""

    setup: StaticFatigueSetup
    active_body_ids: tuple[int, ...]
    audits: tuple[SelectionAudit, ...]
    assumptions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        static = self.setup.static
        fatigue = self.setup.fatigue
        return {
            "active_body_ids": list(self.active_body_ids),
            "audits": [audit.to_dict() for audit in self.audits],
            "assumptions": list(self.assumptions),
            "setup": {
                "static": {
                    "active_body_indices": list(static.active_body_indices),
                    "fixed_face_ids": list(static.fixed_face_ids),
                    "element_size_mm": static.element_size_mm,
                    "gravity": asdict(static.gravity) if static.gravity is not None else None,
                    "forces": [asdict(item) for item in static.forces],
                    "pressures": [asdict(item) for item in static.pressures],
                    "suppress_inactive_bodies": static.suppress_inactive_bodies,
                    "result_prefix": static.result_prefix,
                    "material": asdict(static.material) if static.material is not None else None,
                },
                "fatigue": {
                    "method": "stress_life",
                    "sn_curve": [
                        {
                            "stress_amplitude_Pa": point.stress_amplitude_Pa,
                            "cycles": point.cycles,
                        }
                        for point in fatigue.sn_curve
                    ],
                    "loading_type": fatigue.loading_type,
                    "loading_ratio": fatigue.loading_ratio,
                    "stress_component": fatigue.stress_component,
                    "scale_factor": fatigue.scale_factor,
                    "infinite_life_cycles": fatigue.infinite_life_cycles,
                    "exposure_duration_s": fatigue.exposure_duration_s,
                    "frequency_selection": fatigue.frequency_selection,
                    "spectral_method": fatigue.spectral_method,
                    "loading_type_readback": loading_type_readback_label(fatigue.loading_type),
                    "stress_component_readback": stress_component_readback_label(
                        fatigue.stress_component
                    ),
                },
            },
        }


def _unsupported_fields(case: CaseSpec, fatigue: FatigueSpec) -> list[str]:
    unsupported: list[str] = []
    if case.workflow is not None:
        unsupported.append(f"workflow({len(case.workflow)} steps; 单组 static->fatigue resolver 不解析 workflow)")
    if case.random_vibration is not None:
        unsupported.append("random_vibration")
    if case.shock is not None:
        unsupported.append("shock")
    if case.thermal is not None:
        unsupported.append("thermal")
    if case.bolts:
        unsupported.append(f"bolts({len(case.bolts)})")
    if case.coupling is not None:
        unsupported.append(f"coupling={case.coupling!r}")
    if case.harmonic_response is not None:
        unsupported.append("harmonic_response")
    if case.transient_structural is not None:
        unsupported.append("transient_structural")
    if case.topology_optimization is not None:
        unsupported.append("topology_optimization")
    if case.requested_metrics:
        unsupported.append(f"requested_metrics({len(case.requested_metrics)})")
    if fatigue.loading_type == "history":
        unsupported.append(
            "fatigue.loading_type=history（Static upstream 没有载荷历程/HistoryDataLocation 输入）"
        )
    if fatigue.exposure_duration_s is not None:
        unsupported.append(
            f"fatigue.exposure_duration_s={fatigue.exposure_duration_s!r}"
            "（静态载荷没有频率/暴露时长基准，仅振动疲劳使用）"
        )
    if fatigue.frequency_selection is not None:
        unsupported.append(
            f"fatigue.frequency_selection={fatigue.frequency_selection!r}（仅振动疲劳使用）"
        )
    if fatigue.spectral_method is not None:
        unsupported.append(
            f"fatigue.spectral_method={fatigue.spectral_method!r}（仅振动疲劳使用）"
        )
    return unsupported


def _fatigue_config_from_spec(fatigue: FatigueSpec) -> StressLifeFatigueConfig:
    sn_curve = tuple(
        FatigueSnPoint(
            stress_amplitude_Pa=float(point.stress_amplitude_Pa),
            cycles=float(point.cycles),
        )
        for point in fatigue.sn_curve
    )
    config = StressLifeFatigueConfig(
        sn_curve=sn_curve,
        loading_type=fatigue.loading_type,
        loading_ratio=(float(fatigue.loading_ratio) if fatigue.loading_ratio is not None else None),
        stress_component=fatigue.stress_component,
        scale_factor=float(fatigue.scale_factor),
        infinite_life_cycles=(
            float(fatigue.infinite_life_cycles) if fatigue.infinite_life_cycles is not None else None
        ),
        exposure_duration_s=(
            float(fatigue.exposure_duration_s) if fatigue.exposure_duration_s is not None else None
        ),
        frequency_selection=fatigue.frequency_selection,
        spectral_method=fatigue.spectral_method,
    )
    config.validate()
    return config


def _assumptions(
    fatigue: StressLifeFatigueConfig, *, element_size_mm: float
) -> tuple[str, ...]:
    loading_label = loading_type_readback_label(fatigue.loading_type)
    component_label = stress_component_readback_label(fatigue.stress_component)
    if fatigue.loading_type == "ratio":
        loading_text = (
            f"loading_type=ratio(loading_ratio={fatigue.loading_ratio!r}) 映射为 "
            f"FatigueLoadType.{loading_label}；平均应力修正理论固定 NoneStress"
        )
    else:
        loading_text = (
            f"loading_type={fatigue.loading_type!r} 映射为 FatigueLoadType.{loading_label}；"
            "平均应力修正理论固定 NoneStress"
        )
    if fatigue.infinite_life_cycles is None:
        infinite_text = (
            "infinite_life_cycles 未给出：沿用 FatigueTool 默认 InfiniteLife"
            f"（v252 实测默认 {DEFAULT_INFINITE_LIFE_CYCLES:g} cycles），结果记录回读值"
        )
    else:
        infinite_text = f"InfiniteLife={fatigue.infinite_life_cycles!r} cycles 显式写入"
    return (
        "fatigue_static: 线性弹性静态解作为 Stress Life 的应力输入；"
        f"FatigueStrengthFactor=1.0，ResultsInput=Stress；{loading_text}",
        f"stress_component={fatigue.stress_component!r} 映射为 FatigueStressComponentType.{component_label}",
        f"scale_factor={fatigue.scale_factor!r} 写入 FatigueTool.ScaleFactor（不改变静态载荷/网格）",
        infinite_text,
        "s_n_curve: 用户给定的 "
        f"{len(fatigue.sn_curve)} 个 (stress_amplitude_Pa, cycles) 点写入当前材料 Engineering Data "
        "'S-N Curve' 表（Alternating Stress 单位 Pa，Cycles 无量纲，Mean Stress=0 Pa）；"
        "表行数裁剪为用户点数，插值/外推由 ANSYS 内置规则完成",
        f"mesh: 全局 ElementSize={element_size_mm!r} mm，UseAdaptiveSizing=False；"
        "静态求解与疲劳后处理共用同一网格和 Solution",
        "scope: 单材料显式 E/nu/rho、单 fixed、gravity/force/pressure；"
        "无 thermal/bolt/预应力/动态上游（harmonic/transient/random_vibration 另行接入）",
        "result_units: v252 FatigueLife/FatigueDamage/FatigueSafetyFactor 的原始 Maximum/Minimum "
        "Quantity 文本带 [Pa] 后缀；数值语义分别为 cycles、无量纲损伤、无量纲安全系数，"
        "results.json 同时给出数值字段与原始回读文本",
    )


def build_fatigue_static_setup_from_case(
    case: CaseSpec,
    inventory: dict[str, Any],
    *,
    element_size_mm: float = 2.0,
    result_prefix: str = "static_fatigue",
) -> ResolvedFatigueStaticCase:
    """Map a static-loads CaseSpec + top-level FatigueSpec to StaticFatigueSetup."""
    fatigue = case.fatigue
    if fatigue is None:
        raise MissingFatigueSpec(
            "case 未提供顶层 fatigue；本映射只处理 static -> stress_life fatigue 单组块"
        )
    unsupported = _unsupported_fields(case, fatigue)
    if unsupported:
        raise UnsupportedFatigueScope(
            "当前 static -> fatigue 映射不支持这些输入，不能静默忽略: " + "; ".join(unsupported)
        )

    try:
        fatigue_config = _fatigue_config_from_spec(fatigue)
    except ValueError as exc:
        raise UnsupportedFatigueScope(f"fatigue 映射非法: {exc}") from exc

    static_case = case.model_copy(update={"fatigue": None, "workflow": None})
    static_resolved = build_static_loads_setup_from_case(
        static_case,
        inventory,
        element_size_mm=element_size_mm,
        result_prefix=result_prefix,
    )
    setup = StaticFatigueSetup(static=static_resolved.setup, fatigue=fatigue_config)
    try:
        setup.validate()
    except ValueError as exc:
        raise FatigueMappingError(f"StaticFatigueSetup 校验失败: {exc}") from exc
    assumptions = _assumptions(fatigue_config, element_size_mm=element_size_mm)
    return ResolvedFatigueStaticCase(
        setup=setup,
        active_body_ids=tuple(static_resolved.active_body_ids),
        audits=tuple(static_resolved.audits),
        assumptions=assumptions,
    )


# Convenience alias using the other common word order.
build_static_fatigue_setup_from_case = build_fatigue_static_setup_from_case
