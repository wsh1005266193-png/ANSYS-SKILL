"""Versioned mesh defaults loaded from ``config/mesh_defaults.yaml``.

The structural and thermal sections are independent; this module only reads
and validates them, it never mixes values across domains.
"""

from __future__ import annotations

import copy
import importlib.resources
import math
import os
from pathlib import Path
from typing import Any, Mapping

from .methods import METHOD_NAMES
from .yaml_io import load_yaml_mapping

_CONFIG_RELATIVE_PATH = Path("config") / "mesh_defaults.yaml"
_ENV_DEFAULTS_PATH = "CAE_AUTO_MESH_DEFAULTS"


class MeshDefaultsError(ValueError):
    """The mesh defaults file is missing, malformed or out of range."""


def _resource_candidate() -> Path | None:
    """Locate ``config/mesh_defaults.yaml`` inside an installed package."""
    try:
        resource = importlib.resources.files("cae_auto").joinpath(
            "config", "mesh_defaults.yaml"
        )
        candidate = resource if isinstance(resource, Path) else Path(str(resource))
        if candidate.is_file():
            return candidate
    except Exception:
        pass
    return None


def _candidate_defaults_paths() -> list[Path]:
    env_value = os.environ.get(_ENV_DEFAULTS_PATH)
    if env_value and env_value.strip():
        return [Path(env_value.strip()).expanduser()]
    candidates: list[Path] = []
    pkg_candidate = _resource_candidate()
    if pkg_candidate is not None:
        candidates.append(pkg_candidate)
    here = Path(__file__).resolve()
    for parent in (here.parent, *here.parents):
        candidates.append(parent / _CONFIG_RELATIVE_PATH)
    seen: set[Path] = set()
    unique: list[Path] = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    return unique


def _repo_root() -> Path:
    """Best-effort repository/install root containing ``config/mesh_defaults.yaml``."""
    for parent in (Path(__file__).resolve().parent, *Path(__file__).resolve().parents):
        if (parent / _CONFIG_RELATIVE_PATH).is_file():
            return parent
    return Path.cwd()


def defaults_path() -> Path:
    candidates = _candidate_defaults_paths()
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0] if candidates else _repo_root() / _CONFIG_RELATIVE_PATH


def _require_mapping(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise MeshDefaultsError(f"{label} 必须是 mapping，实际 {type(value).__name__}")
    return dict(value)


def _finite_number(value: Any, label: str, *, minimum: float | None = None, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MeshDefaultsError(f"{label} 必须是数值，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise MeshDefaultsError(f"{label} 必须是有限数，实际 {value!r}")
    if minimum is not None and number < minimum:
        raise MeshDefaultsError(f"{label} 不得小于 {minimum}，实际 {number}")
    if maximum is not None and number > maximum:
        raise MeshDefaultsError(f"{label} 不得大于 {maximum}，实际 {number}")
    return number


def _positive_int(value: Any, label: str, *, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MeshDefaultsError(f"{label} 必须是整数，实际 {value!r}")
    number = float(value)
    if not math.isfinite(number) or not number.is_integer() or int(number) < minimum:
        raise MeshDefaultsError(f"{label} 必须是不小于 {minimum} 的整数，实际 {value!r}")
    return int(number)


def _validate_gates(raw: Any, label: str) -> dict[str, Any]:
    gates = _require_mapping(raw, label)
    expected = {
        "min_element_quality",
        "min_average_element_quality",
        "max_skewness",
        "max_aspect_ratio",
        "max_jacobian_ratio",
        "require_mesh_nonempty",
    }
    missing = sorted(expected - set(gates))
    extra = sorted(set(gates) - expected)
    if missing or extra:
        raise MeshDefaultsError(f"{label} 键不完整: missing={missing} extra={extra}")
    result: dict[str, Any] = {}
    for key in ("min_element_quality", "min_average_element_quality", "max_skewness"):
        result[key] = _finite_number(gates[key], f"{label}.{key}", minimum=0.0, maximum=1.0)
    for key in ("max_aspect_ratio", "max_jacobian_ratio"):
        result[key] = _finite_number(gates[key], f"{label}.{key}", minimum=1.0)
    flag = gates["require_mesh_nonempty"]
    if not isinstance(flag, bool):
        raise MeshDefaultsError(f"{label}.require_mesh_nonempty 必须是 true/false")
    result["require_mesh_nonempty"] = flag
    return result


def _validate_auto_size(raw: Any, label: str) -> dict[str, float]:
    cfg = _require_mapping(raw, label)
    expected = {"bbox_diagonal_divisor", "min_extent_cells", "lower_bound_mm", "upper_bound_mm"}
    if set(cfg) != expected:
        raise MeshDefaultsError(f"{label} 键必须为 {sorted(expected)}，实际 {sorted(cfg)}")
    out = {
        "bbox_diagonal_divisor": _finite_number(cfg["bbox_diagonal_divisor"], f"{label}.bbox_diagonal_divisor", minimum=1.0),
        "min_extent_cells": _finite_number(cfg["min_extent_cells"], f"{label}.min_extent_cells", minimum=0.5),
        "lower_bound_mm": _finite_number(cfg["lower_bound_mm"], f"{label}.lower_bound_mm", minimum=0.0),
        "upper_bound_mm": _finite_number(cfg["upper_bound_mm"], f"{label}.upper_bound_mm", minimum=0.0),
    }
    if out["lower_bound_mm"] <= 0.0:
        raise MeshDefaultsError(f"{label}.lower_bound_mm 必须大于 0")
    if out["lower_bound_mm"] >= out["upper_bound_mm"]:
        raise MeshDefaultsError(f"{label} 下界必须小于上界")
    return out


def _validate_mechanical_section(raw: Any, label: str) -> dict[str, Any]:
    cfg = _require_mapping(raw, label)
    expected = {
        "auto_size",
        "growth_rate",
        "curvature_normal_angle_deg",
        "capture_curvature",
        "element_order",
        "use_adaptive_sizing",
        "mesh_method",
        "quality_plots",
        "size_strategy",
        "gate_mode",
        "refinement_factor",
        "levels",
        "node_budget",
        "quality_gates",
    }
    missing = sorted(expected - set(cfg))
    extra = sorted(set(cfg) - expected)
    if missing or extra:
        raise MeshDefaultsError(f"{label} 键不完整: missing={missing} extra={extra}")
    element_order = cfg["element_order"]
    if element_order not in ("quadratic", "linear", "program_controlled"):
        raise MeshDefaultsError(f"{label}.element_order 非法: {element_order!r}")
    for flag_key in ("capture_curvature", "use_adaptive_sizing"):
        if not isinstance(cfg[flag_key], bool):
            raise MeshDefaultsError(f"{label}.{flag_key} 必须是 true/false")
    if cfg["mesh_method"] not in METHOD_NAMES:
        raise MeshDefaultsError(
            f"{label}.mesh_method 必须是 {list(METHOD_NAMES)} 之一，实际 {cfg['mesh_method']!r}"
        )
    if cfg["quality_plots"] not in ("primary", "all", "none"):
        raise MeshDefaultsError(
            f"{label}.quality_plots 必须是 primary/all/none，实际 {cfg['quality_plots']!r}"
        )
    if cfg["size_strategy"] not in ("legacy", "auto_v2"):
        raise MeshDefaultsError(
            f"{label}.size_strategy 必须是 legacy/auto_v2，实际 {cfg['size_strategy']!r}"
        )
    if cfg["gate_mode"] not in ("strict", "balanced"):
        raise MeshDefaultsError(
            f"{label}.gate_mode 必须是 strict/balanced，实际 {cfg['gate_mode']!r}"
        )
    levels = cfg["levels"]
    if not isinstance(levels, list) or [str(x) for x in levels] != ["coarse", "medium", "fine"]:
        raise MeshDefaultsError(f"{label}.levels 必须为 [coarse, medium, fine]")
    return {
        "auto_size": _validate_auto_size(cfg["auto_size"], f"{label}.auto_size"),
        "growth_rate": _finite_number(cfg["growth_rate"], f"{label}.growth_rate", minimum=1.0, maximum=5.0),
        "curvature_normal_angle_deg": _finite_number(
            cfg["curvature_normal_angle_deg"], f"{label}.curvature_normal_angle_deg", minimum=1.0, maximum=179.0
        ),
        "capture_curvature": bool(cfg["capture_curvature"]),
        "element_order": str(element_order),
        "use_adaptive_sizing": bool(cfg["use_adaptive_sizing"]),
        "mesh_method": str(cfg["mesh_method"]),
        "quality_plots": str(cfg["quality_plots"]),
        "size_strategy": str(cfg["size_strategy"]),
        "gate_mode": str(cfg["gate_mode"]),
        "refinement_factor": _finite_number(cfg["refinement_factor"], f"{label}.refinement_factor", minimum=1.05, maximum=3.0),
        "levels": ["coarse", "medium", "fine"],
        "node_budget": _positive_int(cfg["node_budget"], f"{label}.node_budget"),
        "quality_gates": _validate_gates(cfg["quality_gates"], f"{label}.quality_gates"),
    }


def _validate_fluid_section(raw: Any, label: str) -> dict[str, Any]:
    cfg = _require_mapping(raw, label)
    expected = {
        "auto_size",
        "growth_rate",
        "curvature_normal_angle_deg",
        "boundary_layer",
        "refinement_factor",
        "levels",
        "quality_limits",
        "node_budget",
    }
    missing = sorted(expected - set(cfg))
    extra = sorted(set(cfg) - expected)
    if missing or extra:
        raise MeshDefaultsError(f"{label} 键不完整: missing={missing} extra={extra}")
    auto = _require_mapping(cfg["auto_size"], f"{label}.auto_size")
    expected_auto = {"bbox_diagonal_divisor", "lower_bound_mm", "upper_bound_mm"}
    if set(auto) != expected_auto:
        raise MeshDefaultsError(f"{label}.auto_size 键必须为 {sorted(expected_auto)}")
    auto_out = {
        "bbox_diagonal_divisor": _finite_number(auto["bbox_diagonal_divisor"], f"{label}.auto_size.bbox_diagonal_divisor", minimum=1.0),
        "lower_bound_mm": _finite_number(auto["lower_bound_mm"], f"{label}.auto_size.lower_bound_mm", minimum=0.0),
        "upper_bound_mm": _finite_number(auto["upper_bound_mm"], f"{label}.auto_size.upper_bound_mm", minimum=0.0),
    }
    if auto_out["lower_bound_mm"] <= 0.0 or auto_out["lower_bound_mm"] >= auto_out["upper_bound_mm"]:
        raise MeshDefaultsError(f"{label}.auto_size 上下界非法")
    bl = _require_mapping(cfg["boundary_layer"], f"{label}.boundary_layer")
    expected_bl = {"layers", "first_layer_height_mm", "growth_rate", "y_plus_target"}
    if set(bl) != expected_bl:
        raise MeshDefaultsError(f"{label}.boundary_layer 键必须为 {sorted(expected_bl)}")
    layers = bl["layers"]
    if isinstance(layers, bool) or not isinstance(layers, int) or not 1 <= layers <= 60:
        raise MeshDefaultsError(f"{label}.boundary_layer.layers 必须为 1..60 的整数")
    first_h = bl["first_layer_height_mm"]
    if first_h is not None:
        first_h = _finite_number(first_h, f"{label}.boundary_layer.first_layer_height_mm", minimum=1e-6)
    limits = _require_mapping(cfg["quality_limits"], f"{label}.quality_limits")
    expected_limits = {"max_orthogonal_skewness", "min_orthogonal_quality"}
    if set(limits) != expected_limits:
        raise MeshDefaultsError(f"{label}.quality_limits 键必须为 {sorted(expected_limits)}")
    levels = cfg["levels"]
    if not isinstance(levels, list) or [str(x) for x in levels] != ["coarse", "medium", "fine"]:
        raise MeshDefaultsError(f"{label}.levels 必须为 [coarse, medium, fine]")
    return {
        "auto_size": auto_out,
        "growth_rate": _finite_number(cfg["growth_rate"], f"{label}.growth_rate", minimum=1.0, maximum=5.0),
        "curvature_normal_angle_deg": _finite_number(
            cfg["curvature_normal_angle_deg"], f"{label}.curvature_normal_angle_deg", minimum=1.0, maximum=179.0
        ),
        "boundary_layer": {
            "layers": int(layers),
            "first_layer_height_mm": first_h,
            "growth_rate": _finite_number(bl["growth_rate"], f"{label}.boundary_layer.growth_rate", minimum=1.01, maximum=2.0),
            "y_plus_target": _finite_number(bl["y_plus_target"], f"{label}.boundary_layer.y_plus_target", minimum=0.1),
        },
        "refinement_factor": _finite_number(cfg["refinement_factor"], f"{label}.refinement_factor", minimum=1.05, maximum=3.0),
        "levels": ["coarse", "medium", "fine"],
        "quality_limits": {
            "max_orthogonal_skewness": _finite_number(limits["max_orthogonal_skewness"], f"{label}.quality_limits.max_orthogonal_skewness", minimum=0.0, maximum=1.0),
            "min_orthogonal_quality": _finite_number(limits["min_orthogonal_quality"], f"{label}.quality_limits.min_orthogonal_quality", minimum=0.0, maximum=1.0),
        },
        "node_budget": _positive_int(cfg["node_budget"], f"{label}.node_budget"),
    }


def _load_defaults_document(path: str | Path | None) -> dict[str, Any]:
    """Load the YAML root and validate only root-level metadata."""
    source = Path(path) if path is not None else defaults_path()
    if not source.is_file():
        raise MeshDefaultsError(f"mesh 默认配置文件不存在: {source}")
    try:
        root = load_yaml_mapping(source, label="mesh_defaults")
    except (ValueError, FileNotFoundError) as exc:
        raise MeshDefaultsError(f"mesh 默认配置读取失败 ({source}): {exc}") from exc
    extra_root = sorted(set(root) - {"schema_version", "structural", "thermal"})
    if extra_root:
        raise MeshDefaultsError(f"mesh_defaults 含未知顶层键: {extra_root}")
    if root.get("schema_version") != "1.0":
        raise MeshDefaultsError(f"mesh_defaults.schema_version 必须为 '1.0'，实际 {root.get('schema_version')!r}")
    return root


def _thermal_section(root: Mapping[str, Any]) -> dict[str, Any]:
    if "thermal" not in root:
        raise MeshDefaultsError("mesh_defaults 缺少 thermal 段")
    thermal = _require_mapping(root["thermal"], "thermal")
    extra_thermal = sorted(set(thermal) - {"solid", "fluid"})
    if extra_thermal:
        raise MeshDefaultsError(f"thermal 含未知键: {extra_thermal}")
    return thermal


def load_mesh_defaults(path: str | Path | None = None) -> dict[str, Any]:
    """Load and strictly validate ``config/mesh_defaults.yaml``."""
    root = _load_defaults_document(path)
    if "structural" not in root or "thermal" not in root:
        raise MeshDefaultsError("mesh_defaults 需要 structural 与 thermal 两段")
    thermal = _thermal_section(root)
    if "solid" not in thermal or "fluid" not in thermal:
        raise MeshDefaultsError("thermal 需要 solid 与 fluid 两个分支（fluid 为预留段）")
    return {
        "schema_version": "1.0",
        "structural": _validate_mechanical_section(root["structural"], "structural"),
        "thermal": {
            "solid": _validate_mechanical_section(thermal["solid"], "thermal.solid"),
            "fluid": _validate_fluid_section(thermal["fluid"], "thermal.fluid"),
        },
    }


def structural_defaults(path: str | Path | None = None) -> dict[str, Any]:
    """Load only the structural section; thermal sections are not validated."""
    root = _load_defaults_document(path)
    if "structural" not in root:
        raise MeshDefaultsError("mesh_defaults 缺少 structural 段")
    return copy.deepcopy(_validate_mechanical_section(root["structural"], "structural"))


def thermal_solid_defaults(path: str | Path | None = None) -> dict[str, Any]:
    """Load only thermal.solid; the reserved thermal.fluid is not validated."""
    root = _load_defaults_document(path)
    thermal = _thermal_section(root)
    if "solid" not in thermal:
        raise MeshDefaultsError("thermal 需要 solid 分支")
    return copy.deepcopy(_validate_mechanical_section(thermal["solid"], "thermal.solid"))


def thermal_fluid_defaults(path: str | Path | None = None) -> dict[str, Any]:
    """Load only the reserved thermal.fluid section; other sections are ignored."""
    root = _load_defaults_document(path)
    thermal = _thermal_section(root)
    if "fluid" not in thermal:
        raise MeshDefaultsError("thermal 需要 fluid 分支")
    return copy.deepcopy(_validate_fluid_section(thermal["fluid"], "thermal.fluid"))
