"""统一流水线路由影子注册表（Route Registry 影子阶段）。

本模块只登记路由元数据与可选 handler 包装，不改变 ``pipeline.py`` 现有
``classify_case`` / ``_prepare_route`` / ``_summarize_metrics`` 的控制流与语义。
后续可按路由逐一将 if/elif 分支迁移为 handler，并通过本表校验覆盖完整性。
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from typing import Any, ClassVar, Protocol, runtime_checkable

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


def _meta(route: str, kind: str, handler: str | None = None) -> RouteMetadata:
    return RouteMetadata(route=route, kind=kind, handler=handler)


# 与 pipeline._prepare_route / _summarize_metrics 的路由分支一一对应；
# 由 tests/unit/test_route_registry.py 的 AST 覆盖测试守卫，新增路由时同步登记。
ROUTE_REGISTRY: dict[str, RouteMetadata] = {
    entry.route: entry
    for entry in (
        _meta("static_loads", "single", "cae_auto.route_registry:StaticLoadsHandler"),
        _meta("static_multimaterial", "single"),
        _meta("steady_thermal", "single"),
        _meta("random_vibration", "single"),
        _meta("response_spectrum_srs", "single"),
        _meta("harmonic_response", "single"),
        _meta("transient_structural", "single"),
        _meta("static_fatigue", "single"),
        _meta("static_topology_optimization", "single"),
        _meta("transient_thermal", "single"),
        _meta("thermal_structural_one_way", "chain"),
        _meta("thermal_static_chain", "chain"),
        _meta(ROUTE_PRESTRESSED_MODAL, "chain"),
        _meta(ROUTE_PRESTRESSED_MODAL_RANDOM_VIBRATION, "chain"),
        _meta(ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE, "chain"),
        _meta(ROUTE_PRESTRESSED_MODAL_TRANSIENT_STRUCTURAL, "chain"),
        _meta(ROUTE_STATIC_TRANSIENT_STRUCTURAL, "chain"),
        _meta(ROUTE_PRESTRESSED_MODAL_RESPONSE_SPECTRUM_SRS, "chain"),
        _meta(ROUTE_STEADY_THERMAL_TRANSIENT_THERMAL, "chain"),
        _meta("shared_model", "shared_model"),
    )
}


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
