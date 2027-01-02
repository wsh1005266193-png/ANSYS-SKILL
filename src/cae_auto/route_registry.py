"""统一流水线路由影子注册表（Route Registry 影子阶段）。

本模块只登记路由元数据与可选 handler 包装，不改变 ``pipeline.py`` 现有
``classify_case`` / ``_prepare_route`` / ``_summarize_metrics`` 的控制流与语义。
后续可按路由逐一将 if/elif 分支迁移为 handler，并通过本表校验覆盖完整性。
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Any, ClassVar, Protocol, runtime_checkable

from cae_auto.route_ids import IMPLEMENTED_ROUTES
from cae_auto.planning.prestressed_modal_harmonic_resolver import (
    ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE,
)
from cae_auto.planning.prestressed_modal_shock_resolver import (
    ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS,
)
from cae_auto.planning.prestressed_modal_transient_resolver import (
    ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
)
from cae_auto.planning.workflow import (
    ROUTE_PRESTRESSED_MODAL,
    ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
    ROUTE_STATIC_TRANSIENT_STRUCTURAL,
    ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL,
)

_PREPARE_TARGET = "cae_auto.pipeline:_prepare_route"
_SUMMARIZE_TARGET = "cae_auto.pipeline:_summarize_metrics"
_EVIDENCE_TARGET = "cae_auto.pipeline:_validate_route_evidence"


@runtime_checkable
class RouteHandler(Protocol):
    """单一路由的 handler 协议（影子阶段由 LegacyRouteAdapter 适配现有函数）。"""

    route: ClassVar[str]

    def classify(
        self, case: Any, *, allow_model_default_material: bool = False
    ) -> str | None: ...

    def prepare(
        self,
        case: Any,
        inventory: dict[str, Any],
        *,
        element_size_mm: float,
        allow_model_default_material: bool,
        mesh_options: Any = None,
    ) -> tuple[str, str, str, str, tuple[str, ...], dict[str, Any], Any]: ...

    def validate_evidence(
        self,
        raw: dict[str, Any],
        *,
        case: Any = None,
        resolution: dict[str, Any] | None = None,
    ) -> str | None: ...

    def summarize_metrics(
        self, raw: dict[str, Any], after: dict[str, Any] | None = None
    ) -> dict[str, Any]: ...


class LegacyRouteAdapter:
    """把既有 pipeline 路由分支包装为 RouteHandler，不接管控制流。"""

    route: ClassVar[str] = ""

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.route and not cls.route.strip():
            raise TypeError("RouteHandler 子类的 route 不能为空")

    def classify(
        self, case: Any, *, allow_model_default_material: bool = False
    ) -> str | None:
        from cae_auto import pipeline

        route = pipeline.classify_case(
            case, allow_model_default_material=allow_model_default_material
        )
        return route if route == self.route else None

    def prepare(
        self,
        case: Any,
        inventory: dict[str, Any],
        *,
        element_size_mm: float,
        allow_model_default_material: bool,
        mesh_options: Any = None,
    ) -> tuple[str, str, str, str, tuple[str, ...], dict[str, Any], Any]:
        from cae_auto import pipeline

        prepared = pipeline._prepare_route(
            case,
            inventory,
            element_size_mm=element_size_mm,
            allow_model_default_material=allow_model_default_material,
            mesh_options=mesh_options,
        )
        if prepared[0] != self.route:
            raise ValueError(
                f"case 路由 {prepared[0]!r} 与 handler {self.route!r} 不匹配"
            )
        return prepared

    def validate_evidence(
        self,
        raw: dict[str, Any],
        *,
        case: Any = None,
        resolution: dict[str, Any] | None = None,
    ) -> str | None:
        from cae_auto import pipeline

        return pipeline._validate_route_evidence(
            self.route, raw, case=case, resolution=resolution
        )

    def summarize_metrics(
        self, raw: dict[str, Any], after: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        from cae_auto import pipeline

        return pipeline._summarize_metrics(self.route, raw, after)


class StaticLoadsHandler(LegacyRouteAdapter):
    """低风险迁移试点：static_loads 路由 handler 包装。"""

    route = "static_loads"


@dataclass(frozen=True)
class RouteMetadata:
    route: str
    kind: str  # "single" | "chain" | "shared_model"
    prepare: str = _PREPARE_TARGET
    summarize: str = _SUMMARIZE_TARGET
    evidence: str = _EVIDENCE_TARGET
    handler: str | None = None
    selector_usages: tuple[str, ...] = ()
    default_rst_system: str | None = None
    notes: str = ""


def _meta(
    route: str,
    kind: str,
    handler: str | None = None,
    *,
    selector_usages: tuple[str, ...] = (),
    default_rst_system: str | None = None,
    notes: str = "",
) -> RouteMetadata:
    return RouteMetadata(
        route=route,
        kind=kind,
        handler=handler,
        selector_usages=selector_usages,
        default_rst_system=default_rst_system,
        notes=notes,
    )


# 与 pipeline._prepare_route / _summarize_metrics 的路由分支一一对应；
# 由 tests/unit/test_route_registry.py 的 AST 覆盖测试守卫，新增路由时同步登记。
ROUTE_REGISTRY: dict[str, RouteMetadata] = {
    entry.route: entry
    for entry in (
        _meta(
            "static_loads",
            "single",
            "cae_auto.route_registry:StaticLoadsHandler",
            selector_usages=("supports", "loads", "bolts"),
            default_rst_system="SYS-1",
            notes="单材料静力（重力/多力/压力/简化梁螺栓）；压力合力离线未推导时工程检查标 unverified。",
        ),
        _meta(
            "static_multimaterial",
            "single",
            selector_usages=("materials", "supports", "loads", "bolts"),
            default_rst_system="SYS-1",
            notes="多材料逐 body 赋材；多体需显式 contact 策略才能正式采用。",
        ),
        _meta(
            "steady_thermal",
            "single",
            selector_usages=("supports", "thermal_source", "thermal_convection"),
            notes="稳态热；热物性需显式 k/cp/库牌号或 MODEL_DEFAULT 显式确认。",
        ),
        _meta(
            "random_vibration",
            "single",
            selector_usages=("supports",),
            notes="基础 PSD；模板默认 1% 阻尼/6 阶，频带覆盖不足只允许 limited。",
        ),
        _meta(
            "response_spectrum_srs",
            "single",
            selector_usages=("supports",),
            notes="仅 shock.kind=srs；频带覆盖单独检查 srs.frequency_band。",
        ),
        _meta(
            "harmonic_response",
            "single",
            selector_usages=("supports", "harmonic_excitation"),
            notes="Mode-superposition 谐响应；频率步长/阻尼/相位/峰值检查。",
        ),
        _meta(
            "transient_structural",
            "single",
            selector_usages=("supports", "transient_excitation"),
            notes="MSUP 瞬态结构；时间分辨率/激励历史边界检查。",
        ),
        _meta(
            "static_fatigue",
            "single",
            selector_usages=("supports", "loads"),
            default_rst_system="SYS-1",
            notes="StressLife 疲劳；S-N 曲线/均值应力/循环定义检查。",
        ),
        _meta(
            "static_topology_optimization",
            "single",
            selector_usages=("supports", "loads", "topology_design_region", "topology_exclude_region"),
            notes="拓扑优化；设计域/排除区纳入保护区推导。",
        ),
        _meta(
            "transient_thermal",
            "single",
            selector_usages=("supports", "thermal_source", "thermal_convection"),
            notes="瞬态热；初温必须显式或由稳态热链传递。",
        ),
        _meta(
            "thermal_structural_one_way",
            "chain",
            selector_usages=("supports", "thermal_source", "thermal_convection"),
            notes="单向热-结构原型；默认材料需显式确认。",
        ),
        _meta(
            "thermal_static_chain",
            "chain",
            selector_usages=("supports", "thermal_source", "loads", "bolts"),
            notes="稳态热→静力链；统一材料卡需要 E/nu/rho+k/cp。",
        ),
        _meta(
            ROUTE_PRESTRESSED_MODAL,
            "chain",
            selector_usages=("supports", "loads", "bolts"),
            notes="静力→预应力模态（MSUP）。",
        ),
        _meta(
            ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION,
            "chain",
            selector_usages=("supports", "loads", "bolts"),
            notes="静力→预应力模态→随机振动；支持多材料/多体/梁螺栓。",
        ),
        _meta(
            ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE,
            "chain",
            selector_usages=("supports", "loads", "bolts", "harmonic_excitation"),
            notes="静力→模态→谐响应；需要谐响应激励选择器。",
        ),
        _meta(
            ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL,
            "chain",
            selector_usages=("supports", "loads", "bolts", "transient_excitation"),
            notes="静力→模态→瞬态结构；时间历史边界检查。",
        ),
        _meta(
            ROUTE_STATIC_TRANSIENT_STRUCTURAL,
            "chain",
            selector_usages=("supports", "loads", "bolts", "transient_excitation"),
            notes="静力→瞬态结构快捷链。",
        ),
        _meta(
            ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS,
            "chain",
            selector_usages=("supports", "loads", "bolts"),
            notes="静力→模态→SRS；频带覆盖单独检查。",
        ),
        _meta(
            ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL,
            "chain",
            selector_usages=("supports", "thermal_source", "thermal_convection"),
            notes="稳态热→瞬态热纯热链；readback_only 指标仅部分验证。",
        ),
        _meta(
            "shared_model",
            "shared_model",
            selector_usages=("materials", "supports", "loads", "thermal_source", "thermal_convection", "topology_design_region", "topology_exclude_region"),
            notes="共享几何/材料/网格、无结果传递；至少 2 个不同分析。",
        ),
    )
}


if set(IMPLEMENTED_ROUTES) != set(ROUTE_REGISTRY):
    raise RuntimeError(
        "route_ids.IMPLEMENTED_ROUTES 与 ROUTE_REGISTRY 不一致: "
        f"missing={sorted(set(IMPLEMENTED_ROUTES) - set(ROUTE_REGISTRY))} "
        f"extra={sorted(set(ROUTE_REGISTRY) - set(IMPLEMENTED_ROUTES))}"
    )


def registered_routes() -> tuple[str, ...]:
    return tuple(sorted(ROUTE_REGISTRY))


def route_metadata(route: str) -> RouteMetadata:
    try:
        return ROUTE_REGISTRY[route]
    except KeyError as exc:
        raise KeyError(f"未登记的路由: {route!r}") from exc


def resolve_target(target: str) -> Any:
    """解析 ``module:attr`` 目标；失败抛 ImportError/AttributeError。"""
    module_name, sep, attr_name = target.partition(":")
    if not sep or not module_name or not attr_name:
        raise ValueError(f"非法目标格式（应为 module:attr）: {target!r}")
    module = import_module(module_name)
    return getattr(module, attr_name)


def route_handler(route: str) -> RouteHandler | None:
    """返回路由的 handler 实例；尚未迁移的路由返回 None。"""
    metadata = route_metadata(route)
    if metadata.handler is None:
        return None
    handler_cls = resolve_target(metadata.handler)
    return handler_cls()
