"""Route Registry 影子注册表：覆盖完整性、目标可解析、static_loads handler 等价。"""

from __future__ import annotations

import ast
import inspect
import json
import textwrap
from pathlib import Path
from typing import Any

from cae_auto import pipeline, route_registry
from cae_auto.contract import load_case_file
from cae_auto.route_registry import (
    ROUTE_REGISTRY,
    LegacyRouteAdapter,
    RouteHandler,
    registered_routes,
    resolve_target,
    route_handler,
    route_metadata,
)

ROOT = Path(__file__).resolve().parents[2]
BENCHMARK = ROOT / "cases" / "_benchmarks" / "cantilever_static"


def _route_names_from_function(func: Any) -> set[str]:
    """从函数 AST 中提取所有 ``route == ...`` / ``route in (...)`` 分支的路由名。"""
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    names: set[str] = set()

    def add(node: ast.AST) -> None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
        elif isinstance(node, ast.Name):
            names.add(getattr(pipeline, node.id))
        elif isinstance(node, (ast.Tuple, ast.List)):
            for element in node.elts:
                add(element)

    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Name)
            and node.left.id == "route"
        ):
            for comparator in node.comparators:
                add(comparator)
    return names


def test_registry_covers_prepare_and_summarize_branches() -> None:
    prepare_routes = _route_names_from_function(pipeline._prepare_route)
    summarize_routes = _route_names_from_function(pipeline._summarize_metrics)
    assert prepare_routes == summarize_routes
    assert set(ROUTE_REGISTRY) == prepare_routes
    assert set(registered_routes()) == prepare_routes


def test_metadata_targets_are_resolvable_and_handlers_are_adapters() -> None:
    for route, metadata in ROUTE_REGISTRY.items():
        assert metadata.route == route
        assert metadata.kind in ("single", "chain", "shared_model")
        assert callable(resolve_target(metadata.prepare))
        assert callable(resolve_target(metadata.summarize))
        assert callable(resolve_target(metadata.evidence))
        if metadata.handler is not None:
            handler_cls = resolve_target(metadata.handler)
            assert issubclass(handler_cls, LegacyRouteAdapter)
            assert handler_cls.route == route
            assert isinstance(route_handler(route), RouteHandler)
        else:
            assert route_handler(route) is None


def test_route_metadata_lookup() -> None:
    assert route_metadata("static_loads").kind == "single"
    assert route_metadata("shared_model").kind == "shared_model"
    try:
        route_metadata("does_not_exist")
    except KeyError as exc:
        assert "未登记的路由" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("未知路由应抛出 KeyError")


def test_static_loads_handler_matches_legacy_pipeline() -> None:
    bundle = load_case_file(BENCHMARK / "case.yaml")
    inventory = json.loads(
        (BENCHMARK / "observed_inventory.json").read_text(encoding="utf-8")
    )
    case = bundle.case
    assert pipeline.classify_case(case, allow_model_default_material=True) == "static_loads"
    handler = route_handler("static_loads")
    assert handler is not None
    assert handler.classify(case, allow_model_default_material=True) == "static_loads"

    prepared = handler.prepare(
        case,
        inventory,
        element_size_mm=2.0,
        allow_model_default_material=True,
    )
    legacy = pipeline._prepare_route(
        case,
        inventory,
        element_size_mm=2.0,
        allow_model_default_material=True,
    )
    assert prepared[:6] == legacy[:6]
    assert prepared[6] == legacy[6]

    raw = {
        "setup_complete": "1",
        "max_total_deformation": "1 [mm]",
        "max_equivalent_stress": "2 [MPa]",
        "reaction_total": "3 [N]",
        "material_mode": "explicit",
    }
    after = {"readback_status": "OK"}
    assert handler.summarize_metrics(raw, after) == pipeline._summarize_metrics(
        "static_loads", raw, after
    )
    assert handler.validate_evidence(raw) == pipeline._validate_route_evidence(
        "static_loads", raw
    )


def test_route_handler_rejects_mismatched_route() -> None:
    bundle = load_case_file(ROOT / "cases" / "_benchmarks" / "cantilever_static" / "case.yaml")
    inventory = json.loads(
        (ROOT / "cases" / "_benchmarks" / "cantilever_static" / "observed_inventory.json").read_text(
            encoding="utf-8"
        )
    )

    class NotStaticLoads(LegacyRouteAdapter):
        route = "steady_thermal"

    handler = NotStaticLoads()
    try:
        handler.prepare(
            bundle.case,
            inventory,
            element_size_mm=2.0,
            allow_model_default_material=True,
        )
    except ValueError as exc:
        assert "不匹配" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("route 不匹配时 handler 必须拒绝")
    assert handler.classify(bundle.case, allow_model_default_material=True) is None
