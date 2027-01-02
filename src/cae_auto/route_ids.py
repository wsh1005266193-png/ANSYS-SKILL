"""已实现路由 id 的纯数据清单（无内部依赖的叶子模块）。

``capability._implemented_routes`` 只需要"有哪些已实现路由"这一信息；
若直接 import ``route_registry`` 会把 capability 拖进 route_registry → pipeline →
planning → capability 的条件导入环。本模块只放路由 id 字符串，route_registry
在 import 时校验 ``set(IMPLEMENTED_ROUTES) == set(ROUTE_REGISTRY)`` 防漂移。
"""

from __future__ import annotations

IMPLEMENTED_ROUTES: tuple[str, ...] = (
    "harmonic_response",
    "random_vibration",
    "response_spectrum_srs",
    "shared_model",
    "static_fatigue",
    "static_loads",
    "static_multimaterial",
    "static_prestressed_modal",
    "static_prestressed_modal_harmonic_response",
    "static_prestressed_modal_random_vibration",
    "static_prestressed_modal_response_spectrum_srs",
    "static_prestressed_modal_transient_structural",
    "static_topology_optimization",
    "static_transient_structural",
    "steady_thermal",
    "steady_thermal_transient_thermal",
    "thermal_static_chain",
    "thermal_structural_one_way",
    "transient_structural",
    "transient_thermal",
)

__all__ = ["IMPLEMENTED_ROUTES"]
