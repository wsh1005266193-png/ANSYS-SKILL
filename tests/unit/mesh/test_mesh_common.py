"""Offline unit tests for the shared meshing helpers and the Mechanical backend.

No ANSYS / Workbench / Fluent process is started and no licence is touched by
this module: every test is pure Python, with temporary files created only under
pytest's ``tmp_path``.
"""

from __future__ import annotations

import ast
import copy
import json
import math
import re
from pathlib import Path
from typing import Any, Callable

import pytest
import yaml

from cae_auto.meshing.backends.mechanical_mesh import (
    ELEMENT_ORDERS,
    REFINEMENT_BEHAVIORS,
    REFINEMENT_KINDS,
    BodyMethodPlan,
    MechanicalMeshPlan,
    RefinementPlan,
    applied_control_checks,
    normalized_mesh_stats,
    parse_mechanical_length_mm,
    render_mechanical_mesh_setup,
)
from cae_auto.meshing.common.defaults import (
    MeshDefaultsError,
    defaults_path,
    load_mesh_defaults,
    structural_defaults,
    thermal_fluid_defaults,
    thermal_solid_defaults,
)
from cae_auto.meshing.common.geometry import (
    GeometrySummary,
    RAW_LENGTH_UNITS_TO_MM,
    check_inventory_model_binding,
    file_sha256,
    summarize_inventory,
    validate_raw_length_unit,
    validate_refinements_against_inventory,
)
from cae_auto.meshing.common.quality import (
    GATE_KEYS,
    QUALITY_METRICS,
    evaluate_quality_gates,
    merge_quality_gates,
    normalize_mechanical_metrics,
    parse_metric_value,
    validate_quality_gates,
)
from cae_auto.meshing.common.methods import validate_methods_against_inventory
from cae_auto.meshing.common.sizing import (
    LEVELS,
    derive_base_global_size_mm,
    explicit_size_rationale,
    scale_sizes_for_level,
    size_factor_for_level,
    validate_level,
)
from cae_auto.meshing.common.yaml_io import DuplicateKeyError, load_yaml_mapping

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

MECH_SECTION_KEYS = {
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
MECH_AUTO_KEYS = {"bbox_diagonal_divisor", "min_extent_cells", "lower_bound_mm", "upper_bound_mm"}
FLUID_SECTION_KEYS = {
    "auto_size",
    "growth_rate",
    "curvature_normal_angle_deg",
    "boundary_layer",
    "refinement_factor",
    "levels",
    "quality_limits",
    "node_budget",
}
FLUID_AUTO_KEYS = {"bbox_diagonal_divisor", "lower_bound_mm", "upper_bound_mm"}
FLUID_BL_KEYS = {"layers", "first_layer_height_mm", "growth_rate", "y_plus_target"}
FLUID_LIMIT_KEYS = {"max_orthogonal_skewness", "min_orthogonal_quality"}

_MISSING = object()


@pytest.fixture
def raw_defaults() -> dict[str, Any]:
    return copy.deepcopy(yaml.safe_load(defaults_path().read_text(encoding="utf-8-sig")))


def _dump_defaults(path: Path, raw: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


def _section(raw: dict[str, Any], section_path: tuple[str, ...]) -> dict[str, Any]:
    node: Any = raw
    for key in section_path:
        node = node[key]
    return node


SECTION_PATHS = [pytest.param(("structural",), id="structural"), pytest.param(("thermal", "solid"), id="thermal_solid")]


def _assert_mechanical_section_shape(section: dict[str, Any], *, element_order: str) -> None:
    assert set(section) == MECH_SECTION_KEYS
    assert set(section["auto_size"]) == MECH_AUTO_KEYS
    assert set(section["quality_gates"]) == set(GATE_KEYS)
    assert section["element_order"] == element_order
    assert section["levels"] == ["coarse", "medium", "fine"]
    assert 1.0 <= section["growth_rate"] <= 5.0
    assert 1.0 <= section["curvature_normal_angle_deg"] <= 179.0
    assert 1.05 <= section["refinement_factor"] <= 3.0
    assert isinstance(section["node_budget"], int) and not isinstance(section["node_budget"], bool)
    assert section["node_budget"] >= 1
    auto = section["auto_size"]
    assert auto["bbox_diagonal_divisor"] >= 1.0
    assert auto["min_extent_cells"] >= 0.5
    assert 0.0 < auto["lower_bound_mm"] < auto["upper_bound_mm"]
    gates = section["quality_gates"]
    for key in ("min_element_quality", "min_average_element_quality", "max_skewness"):
        assert 0.0 <= gates[key] <= 1.0
    for key in ("max_aspect_ratio", "max_jacobian_ratio"):
        assert gates[key] >= 1.0
    assert isinstance(gates["require_mesh_nonempty"], bool)


# ===========================================================================
# common/defaults.py
# ===========================================================================


def test_shipped_defaults_schema_and_top_level_keys() -> None:
    cfg = load_mesh_defaults()
    assert set(cfg) == {"schema_version", "structural", "thermal"}
    assert cfg["schema_version"] == "1.0"
    assert set(cfg["thermal"]) == {"solid", "fluid"}


def test_shipped_structural_defaults_shape(raw_defaults: dict[str, Any]) -> None:
    section = structural_defaults()
    raw_section = raw_defaults["structural"]
    _assert_mechanical_section_shape(section, element_order="quadratic")
    # Defaults are versioned in config/mesh_defaults.yaml and may be tuned:
    # compare against the YAML source of truth instead of hard-coding numbers.
    assert section["element_order"] == raw_section["element_order"] == "quadratic"
    assert section["levels"] == raw_section["levels"] == ["coarse", "medium", "fine"]
    assert section["auto_size"] == raw_section["auto_size"]
    assert section["growth_rate"] == pytest.approx(raw_section["growth_rate"])
    assert section["curvature_normal_angle_deg"] == pytest.approx(raw_section["curvature_normal_angle_deg"])
    assert section["refinement_factor"] == pytest.approx(raw_section["refinement_factor"])
    assert section["node_budget"] == int(raw_section["node_budget"])
    assert section["quality_gates"] == raw_section["quality_gates"]
    for key in ("min_element_quality", "min_average_element_quality", "max_skewness", "max_aspect_ratio", "max_jacobian_ratio"):
        assert isinstance(section["quality_gates"][key], float)


def test_shipped_thermal_solid_defaults_shape_and_domain_differences(raw_defaults: dict[str, Any]) -> None:
    solid = thermal_solid_defaults()
    structural = structural_defaults()
    raw_solid = raw_defaults["thermal"]["solid"]
    _assert_mechanical_section_shape(solid, element_order="linear")
    assert solid["element_order"] == raw_solid["element_order"] == "linear"
    assert solid["levels"] == raw_solid["levels"] == ["coarse", "medium", "fine"]
    assert solid["auto_size"] == raw_solid["auto_size"]
    assert solid["growth_rate"] == pytest.approx(raw_solid["growth_rate"])
    assert solid["curvature_normal_angle_deg"] == pytest.approx(raw_solid["curvature_normal_angle_deg"])
    assert solid["refinement_factor"] == pytest.approx(raw_solid["refinement_factor"])
    assert solid["node_budget"] == int(raw_solid["node_budget"])
    assert solid["quality_gates"] == raw_solid["quality_gates"]
    # The two domains are deliberately independent: none of the numeric gates
    # or the element order / node budget may be copied across by mistake.
    assert solid["element_order"] != structural["element_order"]
    assert solid["node_budget"] != structural["node_budget"]
    assert solid["auto_size"] != structural["auto_size"]
    assert solid["quality_gates"] != structural["quality_gates"]


def test_shipped_thermal_fluid_defaults_shape() -> None:
    fluid = thermal_fluid_defaults()
    assert set(fluid) == FLUID_SECTION_KEYS
    assert set(fluid["auto_size"]) == FLUID_AUTO_KEYS
    assert set(fluid["boundary_layer"]) == FLUID_BL_KEYS
    assert set(fluid["quality_limits"]) == FLUID_LIMIT_KEYS
    assert fluid["levels"] == ["coarse", "medium", "fine"]
    assert 1.0 <= fluid["growth_rate"] <= 5.0
    assert 1.0 <= fluid["curvature_normal_angle_deg"] <= 179.0
    assert 1.05 <= fluid["refinement_factor"] <= 3.0
    assert isinstance(fluid["node_budget"], int) and fluid["node_budget"] >= 1
    auto = fluid["auto_size"]
    assert auto["bbox_diagonal_divisor"] >= 1.0
    assert 0.0 < auto["lower_bound_mm"] < auto["upper_bound_mm"]
    bl = fluid["boundary_layer"]
    assert isinstance(bl["layers"], int) and 1 <= bl["layers"] <= 60
    assert bl["first_layer_height_mm"] is None or bl["first_layer_height_mm"] > 0.0
    assert 1.01 <= bl["growth_rate"] <= 2.0
    assert bl["y_plus_target"] >= 0.1
    limits = fluid["quality_limits"]
    for key in FLUID_LIMIT_KEYS:
        assert 0.0 <= limits[key] <= 1.0


def test_defaults_path_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "custom_mesh_defaults.yaml"
    custom.write_text(defaults_path().read_text(encoding="utf-8-sig"), encoding="utf-8")
    monkeypatch.setenv("CAE_AUTO_MESH_DEFAULTS", str(custom))
    assert defaults_path() == custom
    cfg = structural_defaults()
    assert cfg["element_order"] == "quadratic"


def test_defaults_path_searches_ancestors_not_fixed_four_level_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto.meshing.common import defaults as defaults_module

    fake_file = tmp_path / "pkg" / "nested" / "deep" / "defaults.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.write_text("", encoding="utf-8")
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    expected = config_dir / "mesh_defaults.yaml"
    expected.write_text(defaults_path().read_text(encoding="utf-8-sig"), encoding="utf-8")
    monkeypatch.delenv("CAE_AUTO_MESH_DEFAULTS", raising=False)
    monkeypatch.setattr(defaults_module, "__file__", str(fake_file))
    assert defaults_path() == expected


def test_defaults_path_uses_importlib_resources_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto.meshing.common import defaults as defaults_module

    fake_pkg = tmp_path / "installed_pkg"
    resource_dir = fake_pkg / "config"
    resource_dir.mkdir(parents=True)
    expected = resource_dir / "mesh_defaults.yaml"
    expected.write_text(defaults_path().read_text(encoding="utf-8-sig"), encoding="utf-8")
    fake_file = tmp_path / "elsewhere" / "defaults.py"
    fake_file.parent.mkdir(parents=True)
    fake_file.write_text("", encoding="utf-8")
    monkeypatch.delenv("CAE_AUTO_MESH_DEFAULTS", raising=False)
    monkeypatch.setattr(defaults_module, "__file__", str(fake_file))
    monkeypatch.setattr(
        defaults_module.importlib.resources, "files", lambda _package: fake_pkg
    )
    assert defaults_path() == expected


def test_defaults_accessors_return_independent_copies() -> None:
    baseline = structural_defaults()
    first = structural_defaults()
    first["quality_gates"]["min_element_quality"] = 0.01
    first["auto_size"]["lower_bound_mm"] = 0.0
    second = structural_defaults()
    assert second["quality_gates"]["min_element_quality"] == baseline["quality_gates"]["min_element_quality"]
    assert second["auto_size"]["lower_bound_mm"] == baseline["auto_size"]["lower_bound_mm"]
    assert second is not first
    assert second["quality_gates"] is not first["quality_gates"]

    fluid_baseline = thermal_fluid_defaults()
    fluid_first = thermal_fluid_defaults()
    fluid_first["boundary_layer"]["layers"] = 1
    assert thermal_fluid_defaults()["boundary_layer"]["layers"] == fluid_baseline["boundary_layer"]["layers"]

    solid_baseline = thermal_solid_defaults()
    solid_first = thermal_solid_defaults()
    solid_first["quality_gates"]["max_aspect_ratio"] = 99.0
    assert thermal_solid_defaults()["quality_gates"]["max_aspect_ratio"] == solid_baseline["quality_gates"]["max_aspect_ratio"]


def test_load_defaults_from_custom_path_with_bom(tmp_path: Path, raw_defaults: dict[str, Any]) -> None:
    before = structural_defaults()
    raw_defaults["structural"]["growth_rate"] = 1.6
    raw_defaults["structural"]["node_budget"] = 1234
    raw_defaults["thermal"]["fluid"]["boundary_layer"]["layers"] = 7
    target = tmp_path / "custom_defaults.yaml"
    target.write_text(yaml.safe_dump(raw_defaults, sort_keys=False, allow_unicode=True), encoding="utf-8-sig")
    cfg = load_mesh_defaults(target)
    assert cfg["schema_version"] == "1.0"
    assert cfg["structural"]["growth_rate"] == 1.6
    assert cfg["structural"]["node_budget"] == 1234
    assert cfg["thermal"]["fluid"]["boundary_layer"]["layers"] == 7
    assert structural_defaults(target)["growth_rate"] == 1.6
    assert thermal_solid_defaults(target)["element_order"] == "linear"
    assert thermal_fluid_defaults(target)["boundary_layer"]["layers"] == 7
    # The shipped repository configuration is unaffected.
    assert structural_defaults() == before


def test_load_defaults_accepts_str_path(tmp_path: Path, raw_defaults: dict[str, Any]) -> None:
    target = _dump_defaults(tmp_path / "ok.yaml", raw_defaults)
    assert load_mesh_defaults(str(target))["schema_version"] == "1.0"


def test_load_defaults_missing_file_raises(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.yaml"
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(missing)
    assert "不存在" in str(exc_info.value)


def test_load_defaults_yaml_syntax_error_is_wrapped(tmp_path: Path) -> None:
    target = tmp_path / "broken.yaml"
    target.write_text("schema_version: '1.0'\nstructural: [1, 2\n", encoding="utf-8")
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "语法错误" in str(exc_info.value)
    cause = exc_info.value.__cause__
    assert isinstance(cause, ValueError)
    assert isinstance(cause.__cause__, yaml.YAMLError)


@pytest.mark.parametrize("text", ["- a\n- b\n", "just a string\n", "42\n", "[]\n", ""])
def test_load_defaults_rejects_non_mapping_root(tmp_path: Path, text: str) -> None:
    target = tmp_path / "root.yaml"
    target.write_text(text, encoding="utf-8")
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "mapping" in str(exc_info.value)


@pytest.mark.parametrize("bad", ["2.0", 1.0, 1, None, "", "1.0.0", True])
def test_load_defaults_rejects_bad_schema_version(
    tmp_path: Path, raw_defaults: dict[str, Any], bad: Any
) -> None:
    raw_defaults["schema_version"] = bad
    target = _dump_defaults(tmp_path / "bad_schema.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "schema_version" in str(exc_info.value)


@pytest.mark.parametrize("section", ["structural", "thermal"])
def test_load_defaults_requires_both_domains(
    tmp_path: Path, raw_defaults: dict[str, Any], section: str
) -> None:
    del raw_defaults[section]
    target = _dump_defaults(tmp_path / "missing_domain.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "structural 与 thermal" in str(exc_info.value)


def test_load_defaults_rejects_unknown_top_level_key(
    tmp_path: Path, raw_defaults: dict[str, Any]
) -> None:
    raw_defaults["unknown_top"] = 1
    target = _dump_defaults(tmp_path / "extra_top.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "unknown_top" in str(exc_info.value)


def test_load_defaults_rejects_unknown_thermal_branch_key(
    tmp_path: Path, raw_defaults: dict[str, Any]
) -> None:
    raw_defaults["thermal"]["unknown_branch"] = {}
    target = _dump_defaults(tmp_path / "extra_branch.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "unknown_branch" in str(exc_info.value)


@pytest.mark.parametrize("branch", ["solid", "fluid"])
def test_load_defaults_requires_thermal_solid_and_fluid_branches(
    tmp_path: Path, raw_defaults: dict[str, Any], branch: str
) -> None:
    del raw_defaults["thermal"][branch]
    target = _dump_defaults(tmp_path / "missing_branch.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "solid 与 fluid" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize("key", sorted(MECH_SECTION_KEYS))
def test_mechanical_sections_require_all_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...], key: str
) -> None:
    del _section(raw_defaults, section_path)[key]
    target = _dump_defaults(tmp_path / "missing_key.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert key in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
def test_mechanical_sections_reject_unknown_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...]
) -> None:
    _section(raw_defaults, section_path)["unknown_knob"] = 1
    target = _dump_defaults(tmp_path / "unknown_key.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "unknown_knob" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize("key", sorted(MECH_AUTO_KEYS))
def test_mechanical_auto_size_requires_all_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...], key: str
) -> None:
    del _section(raw_defaults, section_path)["auto_size"][key]
    target = _dump_defaults(tmp_path / "missing_auto_key.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "auto_size" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
def test_mechanical_auto_size_rejects_unknown_key(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...]
) -> None:
    _section(raw_defaults, section_path)["auto_size"]["stray"] = 1.0
    target = _dump_defaults(tmp_path / "auto_unknown.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "auto_size" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize("bad_order", ["cubic", "Quadratic", "LINEAR", "", None, 1, ["quadratic"]])
def test_mechanical_sections_reject_bad_element_order(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...], bad_order: Any
) -> None:
    _section(raw_defaults, section_path)["element_order"] = bad_order
    target = _dump_defaults(tmp_path / "bad_order.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "element_order" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize(
    "bad_levels",
    [
        ["coarse", "medium"],
        ["coarse", "medium", "fine", "ultra"],
        ["fine", "medium", "coarse"],
        ["medium", "coarse", "fine"],
        ["coarse", "medium", "very_fine"],
        "coarse,medium,fine",
        None,
        123,
        [1, 2, 3],
    ],
)
def test_mechanical_sections_reject_bad_levels(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...], bad_levels: Any
) -> None:
    _section(raw_defaults, section_path)["levels"] = bad_levels
    target = _dump_defaults(tmp_path / "bad_levels.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "levels" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize(
    "field,minimum,maximum",
    [
        ("growth_rate", 1.0, 5.0),
        ("curvature_normal_angle_deg", 1.0, 179.0),
        ("refinement_factor", 1.05, 3.0),
    ],
)
@pytest.mark.parametrize("bound", ["below", "above", "min_ok", "max_ok"])
def test_mechanical_numeric_bounds(
    tmp_path: Path,
    raw_defaults: dict[str, Any],
    section_path: tuple[str, ...],
    field: str,
    minimum: float,
    maximum: float,
    bound: str,
) -> None:
    if bound == "min_ok":
        value, should_fail = minimum, False
    elif bound == "max_ok":
        value, should_fail = maximum, False
    elif bound == "below":
        value, should_fail = minimum - 0.01, True
    else:
        value, should_fail = maximum + 0.01, True
    _section(raw_defaults, section_path)[field] = value
    target = _dump_defaults(tmp_path / f"{bound}.yaml", raw_defaults)
    if should_fail:
        with pytest.raises(MeshDefaultsError) as exc_info:
            load_mesh_defaults(target)
        assert field in str(exc_info.value)
    else:
        loaded = load_mesh_defaults(target)
        assert _section(loaded, section_path)[field] == pytest.approx(value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize(
    "field,bad_values",
    [
        ("growth_rate", [True, False, "1.3", None, float("nan"), float("inf"), float("-inf")]),
        ("curvature_normal_angle_deg", [True, False, "30", None, float("nan"), float("inf")]),
        ("refinement_factor", [True, False, "1.4", None, float("nan"), float("inf")]),
    ],
)
def test_mechanical_numeric_fields_reject_non_numeric_bool_and_nonfinite(
    tmp_path: Path,
    raw_defaults: dict[str, Any],
    section_path: tuple[str, ...],
    field: str,
    bad_values: list[Any],
) -> None:
    for index, bad in enumerate(bad_values):
        candidate = copy.deepcopy(raw_defaults)
        _section(candidate, section_path)[field] = bad
        target = _dump_defaults(tmp_path / f"bad_{field}_{index}.yaml", candidate)
        with pytest.raises(MeshDefaultsError) as exc_info:
            load_mesh_defaults(target)
        assert field in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize(
    "bad_budget",
    [0, -1, -100, True, False, "100", None, [], float("nan"), float("inf")],
)
def test_mechanical_node_budget_rejects_invalid_values(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...], bad_budget: Any
) -> None:
    _section(raw_defaults, section_path)["node_budget"] = bad_budget
    target = _dump_defaults(tmp_path / "bad_budget.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "node_budget" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
def test_mechanical_node_budget_accepts_positive_int(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...]
) -> None:
    _section(raw_defaults, section_path)["node_budget"] = 4321
    target = _dump_defaults(tmp_path / "ok_budget.yaml", raw_defaults)
    loaded = load_mesh_defaults(target)
    value = _section(loaded, section_path)["node_budget"]
    assert value == 4321
    assert isinstance(value, int)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
def test_node_budget_non_integer_float_is_rejected_not_truncated(
    tmp_path: Path, raw_defaults: dict[str, Any], section_path: tuple[str, ...]
) -> None:
    """Fractional node budgets must be rejected rather than silently truncated by int()."""
    _section(raw_defaults, section_path)["node_budget"] = 100.5
    target = _dump_defaults(tmp_path / "fractional_budget.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError):
        load_mesh_defaults(target)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize(
    "auto_key,bad",
    [
        ("bbox_diagonal_divisor", 0.5),
        ("bbox_diagonal_divisor", 0),
        ("bbox_diagonal_divisor", -1),
        ("bbox_diagonal_divisor", True),
        ("bbox_diagonal_divisor", "24"),
        ("bbox_diagonal_divisor", None),
        ("bbox_diagonal_divisor", float("nan")),
        ("bbox_diagonal_divisor", float("inf")),
        ("min_extent_cells", 0.49),
        ("min_extent_cells", 0),
        ("min_extent_cells", -1),
        ("min_extent_cells", True),
        ("min_extent_cells", "2.5"),
        ("min_extent_cells", None),
        ("min_extent_cells", float("nan")),
        ("lower_bound_mm", 0),
        ("lower_bound_mm", -0.1),
        ("lower_bound_mm", True),
        ("lower_bound_mm", "0.05"),
        ("lower_bound_mm", None),
        ("upper_bound_mm", 0),
        ("upper_bound_mm", -1),
        ("upper_bound_mm", True),
        ("upper_bound_mm", "200"),
        ("upper_bound_mm", None),
    ],
)
def test_mechanical_auto_size_rejects_invalid_numbers(
    tmp_path: Path,
    raw_defaults: dict[str, Any],
    section_path: tuple[str, ...],
    auto_key: str,
    bad: Any,
) -> None:
    _section(raw_defaults, section_path)["auto_size"][auto_key] = bad
    target = _dump_defaults(tmp_path / "auto_bad.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "auto_size" in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize("lower,upper", [(1.0, 1.0), (2.0, 1.0), (200.0, 200.0), (300.0, 200.0)])
def test_mechanical_auto_size_requires_lower_below_upper(
    tmp_path: Path,
    raw_defaults: dict[str, Any],
    section_path: tuple[str, ...],
    lower: float,
    upper: float,
) -> None:
    auto = _section(raw_defaults, section_path)["auto_size"]
    auto["lower_bound_mm"] = lower
    auto["upper_bound_mm"] = upper
    target = _dump_defaults(tmp_path / "auto_bounds.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "auto_size" in str(exc_info.value)


# --- quality_gates inside defaults (structural validates the shared path) ----

@pytest.mark.parametrize("key", sorted(GATE_KEYS))
def test_defaults_quality_gates_require_all_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], key: str
) -> None:
    del raw_defaults["structural"]["quality_gates"][key]
    target = _dump_defaults(tmp_path / "gate_missing.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert key in str(exc_info.value)


@pytest.mark.parametrize(
    "bad,should_fail",
    [("extra_gate", True), (None, True), ([], True), ("not-a-mapping", True)],
)
def test_defaults_quality_gates_reject_unknown_keys_and_non_mapping(
    tmp_path: Path, raw_defaults: dict[str, Any], bad: Any, should_fail: bool
) -> None:
    if isinstance(bad, str) and bad == "extra_gate":
        raw_defaults["structural"]["quality_gates"]["extra_gate"] = 1
    else:
        raw_defaults["structural"]["quality_gates"] = bad
    target = _dump_defaults(tmp_path / "gate_bad_shape.yaml", raw_defaults)
    assert should_fail
    with pytest.raises(MeshDefaultsError):
        load_mesh_defaults(target)


@pytest.mark.parametrize(
    "key,bad",
    [
        ("min_element_quality", -0.01),
        ("min_element_quality", 1.01),
        ("min_element_quality", True),
        ("min_element_quality", "0.5"),
        ("min_element_quality", None),
        ("min_element_quality", float("nan")),
        ("min_element_quality", float("inf")),
        ("min_average_element_quality", -0.01),
        ("min_average_element_quality", 1.01),
        ("min_average_element_quality", False),
        ("max_skewness", -0.1),
        ("max_skewness", 1.1),
        ("max_skewness", True),
        ("max_aspect_ratio", 0.999),
        ("max_aspect_ratio", 0),
        ("max_aspect_ratio", -1),
        ("max_aspect_ratio", True),
        ("max_aspect_ratio", "5"),
        ("max_aspect_ratio", float("inf")),
        ("max_jacobian_ratio", 0.999),
        ("max_jacobian_ratio", 0),
        ("max_jacobian_ratio", False),
        ("max_jacobian_ratio", float("nan")),
        ("require_mesh_nonempty", 0),
        ("require_mesh_nonempty", 1),
        ("require_mesh_nonempty", "true"),
        ("require_mesh_nonempty", None),
        ("require_mesh_nonempty", [True]),
    ],
)
def test_defaults_quality_gates_reject_out_of_range_or_wrong_type(
    tmp_path: Path, raw_defaults: dict[str, Any], key: str, bad: Any
) -> None:
    raw_defaults["structural"]["quality_gates"][key] = bad
    target = _dump_defaults(tmp_path / "gate_bad_value.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert key in str(exc_info.value)


@pytest.mark.parametrize("section_path", SECTION_PATHS)
@pytest.mark.parametrize(
    "field,value",
    [
        ("element_order", "cubic"),
        ("levels", ["coarse", "medium"]),
        ("growth_rate", 5.5),
        ("node_budget", 0),
        ("growth_rate", True),
    ],
)
def test_thermal_solid_and_structural_share_strict_section_validation(
    tmp_path: Path,
    raw_defaults: dict[str, Any],
    section_path: tuple[str, ...],
    field: str,
    value: Any,
) -> None:
    _section(raw_defaults, section_path)[field] = value
    target = _dump_defaults(tmp_path / "solid_bad.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert field in str(exc_info.value)


# --- thermal.fluid (reserved defaults still load and validate strictly) -----


@pytest.mark.parametrize("key", sorted(FLUID_SECTION_KEYS))
def test_fluid_section_requires_all_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], key: str
) -> None:
    del raw_defaults["thermal"]["fluid"][key]
    target = _dump_defaults(tmp_path / "fluid_missing.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert key in str(exc_info.value)


def test_fluid_section_rejects_unknown_key(tmp_path: Path, raw_defaults: dict[str, Any]) -> None:
    raw_defaults["thermal"]["fluid"]["stray"] = 1
    target = _dump_defaults(tmp_path / "fluid_unknown.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "stray" in str(exc_info.value)


@pytest.mark.parametrize("key", sorted(FLUID_AUTO_KEYS))
def test_fluid_auto_size_requires_all_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], key: str
) -> None:
    del raw_defaults["thermal"]["fluid"]["auto_size"][key]
    target = _dump_defaults(tmp_path / "fluid_auto_missing.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "thermal.fluid.auto_size" in str(exc_info.value)


def test_fluid_auto_size_rejects_unknown_key(tmp_path: Path, raw_defaults: dict[str, Any]) -> None:
    raw_defaults["thermal"]["fluid"]["auto_size"]["min_extent_cells"] = 2.0
    target = _dump_defaults(tmp_path / "fluid_auto_unknown.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "thermal.fluid.auto_size" in str(exc_info.value)


@pytest.mark.parametrize(
    "auto_key,bad",
    [
        ("bbox_diagonal_divisor", 0.5),
        ("bbox_diagonal_divisor", True),
        ("bbox_diagonal_divisor", "24"),
        ("lower_bound_mm", 0),
        ("lower_bound_mm", -1),
        ("lower_bound_mm", True),
        ("upper_bound_mm", 0),
        ("upper_bound_mm", -1),
        ("upper_bound_mm", None),
        ("lower_bound_mm", 200.0),
    ],
)
def test_fluid_auto_size_bounds_and_numbers(
    tmp_path: Path, raw_defaults: dict[str, Any], auto_key: str, bad: Any
) -> None:
    raw_defaults["thermal"]["fluid"]["auto_size"][auto_key] = bad
    target = _dump_defaults(tmp_path / "fluid_auto_bad.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "thermal.fluid.auto_size" in str(exc_info.value)


@pytest.mark.parametrize("key", sorted(FLUID_BL_KEYS))
def test_fluid_boundary_layer_requires_all_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], key: str
) -> None:
    del raw_defaults["thermal"]["fluid"]["boundary_layer"][key]
    target = _dump_defaults(tmp_path / "bl_missing.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "boundary_layer" in str(exc_info.value)


def test_fluid_boundary_layer_rejects_unknown_key(
    tmp_path: Path, raw_defaults: dict[str, Any]
) -> None:
    raw_defaults["thermal"]["fluid"]["boundary_layer"]["stray"] = 1
    target = _dump_defaults(tmp_path / "bl_unknown.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "boundary_layer" in str(exc_info.value)


@pytest.mark.parametrize("bad_layers", [0, -1, 61, 100, True, 2.5, "5", None])
def test_fluid_boundary_layer_layers_validation(
    tmp_path: Path, raw_defaults: dict[str, Any], bad_layers: Any
) -> None:
    raw_defaults["thermal"]["fluid"]["boundary_layer"]["layers"] = bad_layers
    target = _dump_defaults(tmp_path / "bl_layers.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "layers" in str(exc_info.value)


@pytest.mark.parametrize("layers", [1, 5, 60])
def test_fluid_boundary_layer_layers_accepts_range(
    tmp_path: Path, raw_defaults: dict[str, Any], layers: int
) -> None:
    raw_defaults["thermal"]["fluid"]["boundary_layer"]["layers"] = layers
    target = _dump_defaults(tmp_path / "bl_layers_ok.yaml", raw_defaults)
    assert load_mesh_defaults(target)["thermal"]["fluid"]["boundary_layer"]["layers"] == layers


@pytest.mark.parametrize("bad_height", [0, 0.0, -1, -1e-9, True, "0.1", float("nan"), float("inf")])
def test_fluid_boundary_layer_first_layer_height_validation(
    tmp_path: Path, raw_defaults: dict[str, Any], bad_height: Any
) -> None:
    raw_defaults["thermal"]["fluid"]["boundary_layer"]["first_layer_height_mm"] = bad_height
    target = _dump_defaults(tmp_path / "bl_height.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "first_layer_height_mm" in str(exc_info.value)


@pytest.mark.parametrize("height", [None, 0.001, 1e-6, 5.0])
def test_fluid_boundary_layer_first_layer_height_accepts_none_or_positive(
    tmp_path: Path, raw_defaults: dict[str, Any], height: Any
) -> None:
    raw_defaults["thermal"]["fluid"]["boundary_layer"]["first_layer_height_mm"] = height
    target = _dump_defaults(tmp_path / "bl_height_ok.yaml", raw_defaults)
    loaded = load_mesh_defaults(target)["thermal"]["fluid"]["boundary_layer"]["first_layer_height_mm"]
    if height is None:
        assert loaded is None
    else:
        assert loaded == pytest.approx(height)


@pytest.mark.parametrize(
    "bl_key,bad_values",
    [
        ("growth_rate", [1.0, 2.01, 0.5, True, "1.2", None, float("nan")]),
        ("y_plus_target", [0.0, 0.05, -1, True, "30", None, float("inf")]),
    ],
)
def test_fluid_boundary_layer_numeric_ranges(
    tmp_path: Path, raw_defaults: dict[str, Any], bl_key: str, bad_values: list[Any]
) -> None:
    for index, bad in enumerate(bad_values):
        candidate = copy.deepcopy(raw_defaults)
        candidate["thermal"]["fluid"]["boundary_layer"][bl_key] = bad
        target = _dump_defaults(tmp_path / f"bl_{bl_key}_{index}.yaml", candidate)
        with pytest.raises(MeshDefaultsError) as exc_info:
            load_mesh_defaults(target)
        assert bl_key in str(exc_info.value)


@pytest.mark.parametrize("key", sorted(FLUID_LIMIT_KEYS))
def test_fluid_quality_limits_require_all_keys(
    tmp_path: Path, raw_defaults: dict[str, Any], key: str
) -> None:
    del raw_defaults["thermal"]["fluid"]["quality_limits"][key]
    target = _dump_defaults(tmp_path / "limits_missing.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "quality_limits" in str(exc_info.value)


@pytest.mark.parametrize("key", sorted(FLUID_LIMIT_KEYS))
@pytest.mark.parametrize("bad", [-0.01, 1.01, True, "0.5", None, float("nan")])
def test_fluid_quality_limits_range(
    tmp_path: Path, raw_defaults: dict[str, Any], key: str, bad: Any
) -> None:
    raw_defaults["thermal"]["fluid"]["quality_limits"][key] = bad
    target = _dump_defaults(tmp_path / "limits_bad.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert key in str(exc_info.value)


@pytest.mark.parametrize(
    "field,good_values,bad_values",
    [
        ("growth_rate", [1.0, 1.2, 5.0], [0.99, 5.01, True, "1.2", None, float("nan")]),
        ("curvature_normal_angle_deg", [1.0, 18.0, 179.0], [0.99, 179.01, True, "18", None, float("inf")]),
        ("refinement_factor", [1.05, 1.4, 3.0], [1.04, 3.01, True, "1.4", None, float("nan")]),
        ("node_budget", [1, 3000000], [0, -1, True, "100", None, float("inf")]),
    ],
)
def test_fluid_root_numeric_field_bounds(
    tmp_path: Path,
    raw_defaults: dict[str, Any],
    field: str,
    good_values: list[Any],
    bad_values: list[Any],
) -> None:
    for index, good in enumerate(good_values):
        candidate = copy.deepcopy(raw_defaults)
        candidate["thermal"]["fluid"][field] = good
        target = _dump_defaults(tmp_path / f"fluid_good_{field}_{index}.yaml", candidate)
        loaded = load_mesh_defaults(target)["thermal"]["fluid"][field]
        assert loaded == pytest.approx(float(good)) if isinstance(good, float) else loaded == good
    for index, bad in enumerate(bad_values):
        candidate = copy.deepcopy(raw_defaults)
        candidate["thermal"]["fluid"][field] = bad
        target = _dump_defaults(tmp_path / f"fluid_bad_{field}_{index}.yaml", candidate)
        with pytest.raises(MeshDefaultsError) as exc_info:
            load_mesh_defaults(target)
        assert field in str(exc_info.value)


def test_fluid_node_budget_non_integer_float_is_rejected_not_truncated(
    tmp_path: Path, raw_defaults: dict[str, Any]
) -> None:
    raw_defaults["thermal"]["fluid"]["node_budget"] = 3000000.5
    target = _dump_defaults(tmp_path / "fluid_fractional_budget.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError):
        load_mesh_defaults(target)


@pytest.mark.parametrize(
    "bad_levels",
    [
        ["coarse", "medium"],
        ["fine", "medium", "coarse"],
        ["coarse", "medium", "very_fine"],
        "coarse,medium,fine",
        None,
    ],
)
def test_fluid_levels_validation(tmp_path: Path, raw_defaults: dict[str, Any], bad_levels: Any) -> None:
    raw_defaults["thermal"]["fluid"]["levels"] = bad_levels
    target = _dump_defaults(tmp_path / "fluid_levels.yaml", raw_defaults)
    with pytest.raises(MeshDefaultsError) as exc_info:
        load_mesh_defaults(target)
    assert "levels" in str(exc_info.value)


# ===========================================================================
# common/geometry.py
# ===========================================================================


def _box_vertices(bmin: tuple[float, float, float], bmax: tuple[float, float, float]) -> list[list[float]]:
    return [
        [x, y, z]
        for x in (bmin[0], bmax[0])
        for y in (bmin[1], bmax[1])
        for z in (bmin[2], bmax[2])
    ]


def _body(
    name: str = "beam",
    bmin: tuple[float, float, float] = (0.0, 0.0, 0.0),
    bmax: tuple[float, float, float] = (100.0, 12.0, 12.0),
    *,
    volume_raw: Any = 14400.0,
    areas: tuple[float, ...] = (6848.0,),
) -> dict[str, Any]:
    return {
        "name": name,
        "vertices_raw": _box_vertices(bmin, bmax),
        "volume_raw": volume_raw,
        "faces": [{"area_raw": area} for area in areas],
    }


def _inventory(*bodies: dict[str, Any]) -> dict[str, Any]:
    return {"bodies": list(bodies)}


def test_summarize_single_box_inventory() -> None:
    summary = summarize_inventory(_inventory(_body("Beam", volume_raw=14400, areas=(6848.0, 1.0))))
    assert isinstance(summary, GeometrySummary)
    assert summary.body_count == 1
    assert summary.body_names == ("Beam",)
    assert summary.bbox_min_mm == (0.0, 0.0, 0.0)
    assert summary.bbox_max_mm == (100.0, 12.0, 12.0)
    assert summary.bbox_extent_mm == (100.0, 12.0, 12.0)
    assert summary.bbox_diagonal_mm == pytest.approx(math.sqrt(100.0**2 + 12.0**2 + 12.0**2))
    assert summary.min_body_extent_mm == pytest.approx(12.0)
    assert summary.total_volume_mm3 == pytest.approx(14400.0)
    assert summary.total_surface_area_mm2 == pytest.approx(6849.0)


def test_summarize_multiple_bodies_union_bbox_min_extent_and_totals() -> None:
    first = _body("A", (0.0, 0.0, 0.0), (100.0, 12.0, 12.0), volume_raw=14400.0, areas=(100.0, 200.0))
    second = _body("B", (200.0, -5.0, 3.0), (250.0, 20.0, 10.0), volume_raw=8750.0, areas=(12.5, 0.0))
    summary = summarize_inventory(_inventory(first, second))
    assert summary.body_count == 2
    assert summary.body_names == ("A", "B")
    assert summary.bbox_min_mm == (0.0, -5.0, 0.0)
    assert summary.bbox_max_mm == (250.0, 20.0, 12.0)
    assert summary.bbox_extent_mm == (250.0, 25.0, 12.0)
    assert summary.bbox_diagonal_mm == pytest.approx(math.sqrt(250.0**2 + 25.0**2 + 12.0**2))
    assert summary.min_body_extent_mm == pytest.approx(7.0)
    assert summary.total_volume_mm3 == pytest.approx(23150.0)
    assert summary.total_surface_area_mm2 == pytest.approx(312.5)


def test_summarize_body_without_name_gets_positional_default() -> None:
    raw = _inventory(_body("placeholder"))
    del raw["bodies"][0]["name"]
    summary = summarize_inventory(raw)
    assert summary.body_names == ("body_0",)


def test_summarize_flat_body_ignores_zero_extent_for_min_feature_size() -> None:
    body = {
        "name": "sheet",
        "vertices_raw": [[0.0, 0.0, 0.0], [10.0, 0.0, 5.0]],
        "volume_raw": None,
        "faces": [],
    }
    summary = summarize_inventory({"bodies": [body]})
    assert summary.bbox_extent_mm == (10.0, 0.0, 5.0)
    assert summary.bbox_diagonal_mm == pytest.approx(math.sqrt(125.0))
    assert summary.min_body_extent_mm == pytest.approx(5.0)
    assert summary.total_volume_mm3 is None
    assert summary.total_surface_area_mm2 is None


def test_to_dict_is_json_serializable_with_documented_keys() -> None:
    summary = summarize_inventory(_inventory(_body("Beam")))
    d = summary.to_dict()
    assert set(d) == {
        "body_count",
        "body_names",
        "bbox_min_mm",
        "bbox_max_mm",
        "bbox_extent_mm",
        "bbox_diagonal_mm",
        "min_body_extent_mm",
        "total_volume_mm3",
        "total_surface_area_mm2",
        "raw_length_unit",
        "raw_to_mm",
        "bbox_source",
        "bbox_limitation",
    }
    assert d["raw_length_unit"] == "mm"
    assert d["raw_to_mm"] == 1.0
    assert d["body_names"] == ["Beam"]
    assert isinstance(d["bbox_min_mm"], list) and isinstance(d["bbox_extent_mm"], list)
    json.dumps(d)


@pytest.mark.parametrize(
    "bad_volume", [None, 0, 0.0, -1, -0.5, True, False, float("nan"), float("inf"), "14400", [], {}]
)
def test_summarize_invalid_volume_yields_none_total(bad_volume: Any) -> None:
    body = _body("b", volume_raw=bad_volume, areas=(100.0,))
    summary = summarize_inventory(_inventory(body))
    assert summary.total_volume_mm3 is None
    assert summary.total_surface_area_mm2 == pytest.approx(100.0)


def test_summarize_missing_volume_key_yields_none_total() -> None:
    body = _body("b")
    del body["volume_raw"]
    summary = summarize_inventory(_inventory(body))
    assert summary.total_volume_mm3 is None


def test_summarize_any_missing_volume_makes_total_none() -> None:
    good = _body("good", volume_raw=100.0)
    bad = _body("bad", volume_raw=None)
    assert summarize_inventory(_inventory(good, bad)).total_volume_mm3 is None
    assert summarize_inventory(_inventory(good, _body("good2", volume_raw=200.0))).total_volume_mm3 == pytest.approx(300.0)


@pytest.mark.parametrize(
    "faces",
    [
        _MISSING,
        None,
        [],
        {},
        "faces",
        [{"area_raw": None}],
        [{"area_raw": -0.1}],
        [{"area_raw": True}],
        [{"area_raw": False}],
        [{"area_raw": float("nan")}],
        [{"area_raw": float("inf")}],
        [{"area_raw": "100"}],
        [{"area_raw": 100.0}, None],
        [{"other": 1}],
    ],
)
def test_summarize_invalid_or_missing_faces_yields_none_total(faces: Any) -> None:
    body = _body("b")
    if faces is _MISSING:
        body.pop("faces", None)
    else:
        body["faces"] = faces
    summary = summarize_inventory(_inventory(body))
    assert summary.total_surface_area_mm2 is None
    assert summary.total_volume_mm3 == pytest.approx(14400.0)


def test_summarize_zero_face_area_is_valid() -> None:
    summary = summarize_inventory(_inventory(_body(areas=(0.0, 2.5))))
    assert summary.total_surface_area_mm2 == pytest.approx(2.5)


@pytest.mark.parametrize("bad_inventory", [[], None, "{}", 42])
def test_summarize_rejects_non_mapping_inventory(bad_inventory: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        summarize_inventory(bad_inventory)  # type: ignore[arg-type]
    assert "mapping" in str(exc_info.value)


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"bodies": []},
        {"bodies": None},
        {"bodies": {}},
        {"bodies": "x"},
        {"bodies": 5},
        {"bodies": (1, 2)},
    ],
)
def test_summarize_requires_nonempty_bodies_list(raw: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as exc_info:
        summarize_inventory(raw)
    assert "bodies" in str(exc_info.value)


@pytest.mark.parametrize("bad_body", [None, "x", 10, [], ["a"]])
def test_summarize_rejects_non_mapping_body(bad_body: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        summarize_inventory({"bodies": [bad_body]})
    assert "mapping" in str(exc_info.value)


@pytest.mark.parametrize(
    "vertices",
    [
        _MISSING,
        None,
        [],
        {},
        "abc",
        ([[0, 0, 0]],),
        [[]],
        [[0, 0]],
        [[0, 0, 0, 0]],
        [[0, 0, "1"]],
        [[0, 0, None]],
        [[0, 0, True]],
        [[0, 0, float("nan")]],
        [[0, 0, float("inf")]],
        ["abc"],
        [{"x": 1}],
        [None],
        [[1, 2, 3], [4, 5, "x"]],
        [[1, 2, 3], [4, 5]],
    ],
)
def test_summarize_rejects_invalid_vertices(vertices: Any) -> None:
    body = _body("b")
    if vertices is _MISSING:
        body.pop("vertices_raw", None)
    else:
        body["vertices_raw"] = vertices
    with pytest.raises(ValueError) as exc_info:
        summarize_inventory(_inventory(body))
    assert "vertices_raw" in str(exc_info.value)


@pytest.mark.parametrize(
    "vertices",
    [
        [[1.0, 2.0, 3.0]],
        [[1.0, 2.0, 3.0], [1.0, 2.0, 3.0]],
        [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]],
    ],
)
def test_summarize_rejects_degenerate_bbox(vertices: list[list[float]]) -> None:
    body = _body("b")
    body["vertices_raw"] = vertices
    with pytest.raises(ValueError) as exc_info:
        summarize_inventory(_inventory(body))
    assert "退化" in str(exc_info.value)


def test_summarize_rejects_effectively_zero_extent_body() -> None:
    body = _body("tiny")
    body["vertices_raw"] = [[0.0, 0.0, 0.0], [1e-13, 1e-13, 1e-13]]
    with pytest.raises(ValueError):
        summarize_inventory(_inventory(body))


@pytest.mark.parametrize("unit,factor", sorted(RAW_LENGTH_UNITS_TO_MM.items()))
def test_summarize_scales_raw_units_to_mm(unit: str, factor: float) -> None:
    summary = summarize_inventory(
        _inventory(_body("Beam", volume_raw=14400.0, areas=(6848.0,))),
        raw_length_unit=unit,
    )
    assert summary.raw_length_unit == unit
    assert summary.raw_to_mm == pytest.approx(factor)
    assert summary.bbox_extent_mm == pytest.approx((100.0 * factor, 12.0 * factor, 12.0 * factor))
    assert summary.bbox_diagonal_mm == pytest.approx(
        math.sqrt(100.0**2 + 12.0**2 + 12.0**2) * factor
    )
    assert summary.min_body_extent_mm == pytest.approx(12.0 * factor)
    assert summary.total_volume_mm3 == pytest.approx(14400.0 * factor**3)
    assert summary.total_surface_area_mm2 == pytest.approx(6848.0 * factor**2)
    d = summary.to_dict()
    assert d["raw_length_unit"] == unit
    assert d["raw_to_mm"] == pytest.approx(factor)


def test_summarize_default_raw_length_unit_is_mm() -> None:
    summary = summarize_inventory(_inventory(_body()))
    assert summary.raw_length_unit == "mm"
    assert summary.raw_to_mm == 1.0


@pytest.mark.parametrize("good", sorted(RAW_LENGTH_UNITS_TO_MM))
def test_validate_raw_length_unit_accepts_supported_units(good: str) -> None:
    assert validate_raw_length_unit(good) == good


@pytest.mark.parametrize("bad", ["M", " mm", "m ", "", None, 1, True, "mile", ["mm"]])
def test_validate_raw_length_unit_rejects_invalid_units(bad: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_raw_length_unit(bad)
    assert "raw_length_unit" in str(exc_info.value)


@pytest.mark.parametrize("bad", ["M", " mm", "", None, 1, True, "mile"])
def test_summarize_rejects_invalid_raw_length_unit(bad: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        summarize_inventory(_inventory(_body()), raw_length_unit=bad)
    assert "raw_length_unit" in str(exc_info.value)


def _inventory_with_face_ids() -> dict[str, Any]:
    first = _body("b0", (0.0, 0.0, 0.0), (10.0, 5.0, 4.0))
    first["faces"] = [{"id": 10, "area_raw": 10.0}, {"id": 11, "area_raw": 12.0}]
    second = _body("b1", (100.0, 0.0, 0.0), (110.0, 5.0, 4.0))
    second["faces"] = [{"id": 20, "area_raw": 10.0}]
    return {"bodies": [first, second]}


def test_validate_refinements_against_inventory_accepts_known_distinct_entities() -> None:
    refinements = [
        RefinementPlan(kind="body", size_mm=0.5, body_indices=(0,)),
        RefinementPlan(kind="face", size_mm=0.5, face_ids=(10, 11)),
        RefinementPlan(kind="body", size_mm=0.5, body_indices=(1,)),
        RefinementPlan(kind="face", size_mm=0.5, face_ids=(20,)),
    ]
    assert validate_refinements_against_inventory(refinements, _inventory_with_face_ids()) is None
    assert validate_refinements_against_inventory([], _inventory_with_face_ids()) is None


@pytest.mark.parametrize(
    "refinements,keyword",
    [
        ([RefinementPlan(kind="body", size_mm=0.5, body_indices=(2,))], "超出"),
        ([RefinementPlan(kind="body", size_mm=0.5, body_indices=(0, 3))], "超出"),
        ([RefinementPlan(kind="body", size_mm=0.5, body_indices=(-1,))], "超出"),
        ([RefinementPlan(kind="face", size_mm=0.5, face_ids=(99,))], "不存在该 face id"),
        ([RefinementPlan(kind="face", size_mm=0.5, face_ids=(10, 0))], "不存在该 face id"),
        (
            [
                RefinementPlan(kind="body", size_mm=0.5, body_indices=(0,)),
                RefinementPlan(kind="body", size_mm=0.25, body_indices=(0,)),
            ],
            "重复选择 body",
        ),
        (
            [
                RefinementPlan(kind="face", size_mm=0.5, face_ids=(10,)),
                RefinementPlan(kind="face", size_mm=0.25, face_ids=(10,)),
            ],
            "重复选择 face",
        ),
    ],
)
def test_validate_refinements_against_inventory_rejects_bad_targets(
    refinements: list[RefinementPlan], keyword: str
) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_refinements_against_inventory(refinements, _inventory_with_face_ids())
    assert keyword in str(exc_info.value)


@pytest.mark.parametrize("bad_inventory", [[], None, "x", 1])
def test_validate_refinements_requires_mapping_inventory(bad_inventory: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_refinements_against_inventory([], bad_inventory)
    assert "mapping" in str(exc_info.value)


@pytest.mark.parametrize("bad_inventory", [{}, {"bodies": []}, {"bodies": None}, {"bodies": {}}])
def test_validate_refinements_requires_nonempty_bodies(bad_inventory: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_refinements_against_inventory([], bad_inventory)
    assert "bodies" in str(exc_info.value)


def test_validate_refinements_legacy_inventory_without_face_ids_rejects_face_refinement() -> None:
    legacy = _inventory(_body("legacy"))
    refinements = [RefinementPlan(kind="face", size_mm=0.5, face_ids=(10,))]
    with pytest.raises(ValueError) as exc_info:
        validate_refinements_against_inventory(refinements, legacy)
    assert "不存在该 face id" in str(exc_info.value)


def test_validate_methods_against_inventory_accepts_known_indices() -> None:
    methods = [BodyMethodPlan(method="sweep", body_indices=(0, 1))]
    assert validate_methods_against_inventory(methods, _inventory_with_face_ids()) is None
    assert validate_methods_against_inventory([], _inventory_with_face_ids()) is None
    assert validate_methods_against_inventory(None, _inventory_with_face_ids()) is None
    assert (
        validate_methods_against_inventory(
            [{"body_indices": [1], "method": "sweep"}], _inventory_with_face_ids()
        )
        is None
    )


@pytest.mark.parametrize(
    "methods,keyword",
    [
        ([BodyMethodPlan(method="sweep", body_indices=(2,))], "超出"),
        ([BodyMethodPlan(method="sweep", body_indices=(0, 9))], "超出"),
        ([BodyMethodPlan(method="sweep", body_indices=(-1,))], "非负整数"),
        (
            [
                BodyMethodPlan(method="sweep", body_indices=(0,)),
                BodyMethodPlan(method="multi_zone", body_indices=(0,)),
            ],
            "重复选择 body",
        ),
        ([{"body_indices": [], "method": "sweep"}], "非空"),
    ],
)
def test_validate_methods_against_inventory_rejects_bad_indices(
    methods: list[Any], keyword: str
) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_methods_against_inventory(methods, _inventory_with_face_ids())
    assert keyword in str(exc_info.value)


@pytest.mark.parametrize("bad_inventory", [[], None, "x", 1])
def test_validate_methods_requires_mapping_inventory(bad_inventory: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_methods_against_inventory([], bad_inventory)
    assert "mapping" in str(exc_info.value)


@pytest.mark.parametrize("bad_inventory", [{}, {"bodies": []}, {"bodies": None}])
def test_validate_methods_requires_nonempty_bodies(bad_inventory: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_methods_against_inventory([], bad_inventory)
    assert "bodies" in str(exc_info.value)


@pytest.mark.parametrize(
    "payload,expected",
    [
        (b"", "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"),
        (b"abc", "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"),
    ],
)
def test_file_sha256_matches_known_digest(tmp_path: Path, payload: bytes, expected: str) -> None:
    target = tmp_path / "payload.bin"
    target.write_bytes(payload)
    assert file_sha256(target) == expected
    assert file_sha256(str(target)) == expected


_HASH_A = "a" * 64
_HASH_B = "b" * 64


def test_check_inventory_model_binding_legacy_inventory_is_unverified() -> None:
    result = check_inventory_model_binding({"bodies": []}, _HASH_A)
    assert result["bound"] is False
    assert result["verified"] is False
    assert result["model_sha256"] == _HASH_A
    assert "旧版盘点" in result["reason"]


@pytest.mark.parametrize("key", ["model_sha256", "source_model_sha256"])
def test_check_inventory_model_binding_accepts_matching_hash(key: str) -> None:
    for stored in (_HASH_A, _HASH_A.upper(), f"  {_HASH_A}  "):
        result = check_inventory_model_binding({key: stored}, _HASH_A)
        assert result["bound"] is True
        assert result["verified"] is True
        assert result["model_sha256"] == _HASH_A
    assert check_inventory_model_binding({key: _HASH_A}, _HASH_A.upper())["verified"] is True


def test_check_inventory_model_binding_mismatch_raises() -> None:
    with pytest.raises(ValueError) as exc_info:
        check_inventory_model_binding({"model_sha256": _HASH_B}, _HASH_A)
    message = str(exc_info.value)
    assert "不一致" in message
    assert _HASH_B in message and _HASH_A in message


@pytest.mark.parametrize("value", [None, "", "   ", 123, [_HASH_A], True])
def test_check_inventory_model_binding_blank_or_nonstring_hash_is_legacy(value: Any) -> None:
    result = check_inventory_model_binding({"model_sha256": value}, _HASH_A)
    assert result["bound"] is False
    assert result["verified"] is False


def test_check_inventory_model_binding_prefers_model_sha_and_falls_back_to_source() -> None:
    both = {"model_sha256": _HASH_A, "source_model_sha256": _HASH_B}
    assert check_inventory_model_binding(both, _HASH_A)["verified"] is True
    with pytest.raises(ValueError):
        check_inventory_model_binding(both, _HASH_B)
    fallback = {"model_sha256": "  ", "source_model_sha256": _HASH_A}
    assert check_inventory_model_binding(fallback, _HASH_A)["verified"] is True


# ===========================================================================
# common/sizing.py
# ===========================================================================


def _summary(diagonal: float = 120.0, min_extent: float = 30.0) -> GeometrySummary:
    return GeometrySummary(
        body_count=1,
        body_names=("b",),
        bbox_min_mm=(0.0, 0.0, 0.0),
        bbox_max_mm=(diagonal, 0.0, 0.0),
        bbox_extent_mm=(diagonal, 0.0, 0.0),
        bbox_diagonal_mm=diagonal,
        min_body_extent_mm=min_extent,
        total_volume_mm3=1.0,
        total_surface_area_mm2=1.0,
    )


def _auto_cfg(**overrides: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {
        "bbox_diagonal_divisor": 24.0,
        "min_extent_cells": 2.5,
        "lower_bound_mm": 0.05,
        "upper_bound_mm": 200.0,
    }
    cfg.update(overrides)
    return cfg


@pytest.mark.parametrize("level", ["coarse", "medium", "fine"])
def test_validate_level_accepts_documented_levels(level: str) -> None:
    assert validate_level(level) == level


@pytest.mark.parametrize("bad", ["", "COARSE", "medium ", " ultrafine", "ultra", None, 1, ["fine"]])
def test_validate_level_rejects_invalid_values(bad: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_level(bad)  # type: ignore[arg-type]
    assert "level" in str(exc_info.value)


def test_levels_constant() -> None:
    assert LEVELS == ("coarse", "medium", "fine")


@pytest.mark.parametrize(
    "level,expected",
    [("coarse", 1.4), ("medium", 1.0), ("fine", 1.0 / 1.4)],
)
def test_size_factor_for_level(level: str, expected: float) -> None:
    assert size_factor_for_level(level, 1.4) == pytest.approx(expected)


def test_size_factor_for_level_with_exact_factor() -> None:
    assert size_factor_for_level("coarse", 2.0) == 2.0
    assert size_factor_for_level("medium", 2.0) == 1.0
    assert size_factor_for_level("fine", 2.0) == 0.5
    assert size_factor_for_level("coarse", 2) == 2.0


@pytest.mark.parametrize("bad_factor", [1.0, 0.0, -1.0, 0.5, float("nan"), float("inf"), True, False, "1.4", None])
def test_size_factor_for_level_rejects_invalid_refinement_factor(bad_factor: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        size_factor_for_level("coarse", bad_factor)  # type: ignore[arg-type]
    assert "refinement_factor" in str(exc_info.value)


@pytest.mark.parametrize("level", ["ultra", "", "Fine"])
def test_size_factor_for_level_checks_level(level: str) -> None:
    with pytest.raises(ValueError) as exc_info:
        size_factor_for_level(level, 1.4)
    assert "level" in str(exc_info.value)


def test_derive_base_size_uses_bbox_branch_when_smaller() -> None:
    size, rationale = derive_base_global_size_mm(_summary(diagonal=120.0, min_extent=30.0), _auto_cfg())
    assert size == pytest.approx(5.0)
    assert rationale["mode"] == "auto"
    assert rationale["bbox_diagonal_mm"] == pytest.approx(120.0)
    assert rationale["bbox_diagonal_divisor"] == pytest.approx(24.0)
    assert rationale["bbox_based_mm"] == pytest.approx(5.0)
    assert rationale["min_body_extent_mm"] == pytest.approx(30.0)
    assert rationale["min_extent_cells"] == pytest.approx(2.5)
    assert rationale["thin_based_mm"] == pytest.approx(12.0)
    assert rationale["raw_mm"] == pytest.approx(5.0)
    assert rationale["lower_bound_mm"] == pytest.approx(0.05)
    assert rationale["upper_bound_mm"] == pytest.approx(200.0)
    assert rationale["clamped"] is False
    assert rationale["result_mm"] == pytest.approx(5.0)
    assert "bbox_diagonal_mm / bbox_diagonal_divisor" in rationale["formula"]
    assert "min_body_extent_mm / min_extent_cells" in rationale["formula"]


def test_derive_base_size_uses_thin_body_branch_when_smaller() -> None:
    size, rationale = derive_base_global_size_mm(_summary(diagonal=1200.0, min_extent=12.0), _auto_cfg())
    assert rationale["bbox_based_mm"] == pytest.approx(50.0)
    assert rationale["thin_based_mm"] == pytest.approx(4.8)
    assert rationale["raw_mm"] == pytest.approx(4.8)
    assert size == pytest.approx(4.8)
    assert rationale["clamped"] is False
    assert rationale["result_mm"] == pytest.approx(4.8)


def test_derive_base_size_clamps_to_lower_bound_and_marks_clamped() -> None:
    size, rationale = derive_base_global_size_mm(_summary(diagonal=1.0, min_extent=2.0), _auto_cfg())
    raw = 1.0 / 24.0
    assert rationale["raw_mm"] == pytest.approx(raw)
    assert raw < 0.05
    assert size == pytest.approx(0.05)
    assert rationale["result_mm"] == pytest.approx(0.05)
    assert rationale["clamped"] is True


def test_derive_base_size_clamps_to_upper_bound_and_marks_clamped() -> None:
    size, rationale = derive_base_global_size_mm(_summary(diagonal=10000.0, min_extent=1000.0), _auto_cfg())
    raw = min(10000.0 / 24.0, 1000.0 / 2.5)
    assert rationale["raw_mm"] == pytest.approx(raw)
    assert raw > 200.0
    assert size == pytest.approx(200.0)
    assert rationale["result_mm"] == pytest.approx(200.0)
    assert rationale["clamped"] is True


@pytest.mark.parametrize(
    "summary,cfg,expected",
    [
        (_summary(diagonal=120.0, min_extent=30.0), _auto_cfg(lower_bound_mm=5.0), 5.0),
        (_summary(diagonal=120.0, min_extent=30.0), _auto_cfg(upper_bound_mm=5.0), 5.0),
    ],
)
def test_derive_base_size_exact_bounds_not_altered(
    summary: GeometrySummary, cfg: dict[str, Any], expected: float
) -> None:
    size, rationale = derive_base_global_size_mm(summary, cfg)
    assert size == pytest.approx(expected)
    assert rationale["result_mm"] == pytest.approx(expected)
    assert rationale["raw_mm"] == pytest.approx(expected)


def test_derive_base_size_with_structural_default_auto_config() -> None:
    auto = structural_defaults()["auto_size"]
    summary = _summary(diagonal=240.0, min_extent=45.0)
    size, rationale = derive_base_global_size_mm(summary, auto)
    bbox_based = summary.bbox_diagonal_mm / auto["bbox_diagonal_divisor"]
    thin_based = summary.min_body_extent_mm / auto["min_extent_cells"]
    raw = min(bbox_based, thin_based)
    expected = min(max(raw, auto["lower_bound_mm"]), auto["upper_bound_mm"])
    assert rationale["bbox_based_mm"] == pytest.approx(bbox_based)
    assert rationale["thin_based_mm"] == pytest.approx(thin_based)
    assert rationale["raw_mm"] == pytest.approx(raw)
    assert rationale["result_mm"] == pytest.approx(expected)
    assert size == pytest.approx(expected)
    assert rationale["clamped"] is (expected != raw)
    assert rationale["bbox_diagonal_divisor"] == pytest.approx(auto["bbox_diagonal_divisor"])
    assert rationale["min_extent_cells"] == pytest.approx(auto["min_extent_cells"])


@pytest.mark.parametrize(
    "field,bad",
    [
        ("bbox_diagonal_divisor", 0),
        ("bbox_diagonal_divisor", -1),
        ("bbox_diagonal_divisor", True),
        ("bbox_diagonal_divisor", "24"),
        ("bbox_diagonal_divisor", None),
        ("bbox_diagonal_divisor", float("nan")),
        ("bbox_diagonal_divisor", float("inf")),
        ("min_extent_cells", 0),
        ("min_extent_cells", -2),
        ("min_extent_cells", True),
        ("min_extent_cells", "2.5"),
        ("min_extent_cells", None),
        ("min_extent_cells", float("nan")),
        ("lower_bound_mm", 0),
        ("lower_bound_mm", -0.1),
        ("lower_bound_mm", True),
        ("lower_bound_mm", "0.05"),
        ("lower_bound_mm", None),
        ("upper_bound_mm", 0),
        ("upper_bound_mm", -1),
        ("upper_bound_mm", True),
        ("upper_bound_mm", "200"),
        ("upper_bound_mm", None),
    ],
)
def test_derive_base_size_rejects_invalid_auto_config_values(field: str, bad: Any) -> None:
    cfg = _auto_cfg()
    cfg[field] = bad
    with pytest.raises(ValueError) as exc_info:
        derive_base_global_size_mm(_summary(), cfg)
    assert field in str(exc_info.value)


@pytest.mark.parametrize("lower,upper", [(1.0, 1.0), (2.0, 1.0), (200.0, 200.0), (300.0, 200.0)])
def test_derive_base_size_rejects_lower_not_below_upper(lower: float, upper: float) -> None:
    with pytest.raises(ValueError) as exc_info:
        derive_base_global_size_mm(_summary(), _auto_cfg(lower_bound_mm=lower, upper_bound_mm=upper))
    assert "下界" in str(exc_info.value)


def test_explicit_size_rationale() -> None:
    rationale = explicit_size_rationale(2.5)
    assert rationale["mode"] == "explicit"
    assert rationale["result_mm"] == pytest.approx(2.5)
    assert rationale["note"]


@pytest.mark.parametrize("bad", [0, 0.0, -1, True, False, float("nan"), float("inf"), "2.5", None])
def test_explicit_size_rationale_rejects_invalid_size(bad: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        explicit_size_rationale(bad)  # type: ignore[arg-type]
    assert "global_size_mm" in str(exc_info.value)


@pytest.mark.parametrize(
    "level,factor,expected_global,expected_refinements",
    [
        ("coarse", 2.0, 8.0, [2.0, 0.5]),
        ("medium", 2.0, 4.0, [1.0, 0.25]),
        ("fine", 2.0, 2.0, [0.5, 0.125]),
    ],
)
def test_scale_sizes_for_level_scales_global_and_all_refinements(
    level: str,
    factor: float,
    expected_global: float,
    expected_refinements: list[float],
) -> None:
    scaled_global, scaled_refinements, audit = scale_sizes_for_level(
        4.0, [1.0, 0.25], level=level, refinement_factor=factor
    )
    assert scaled_global == pytest.approx(expected_global)
    assert scaled_refinements == pytest.approx(expected_refinements)
    assert audit["level"] == level
    assert audit["refinement_factor"] == pytest.approx(factor)
    assert audit["size_factor"] == pytest.approx({"coarse": 2.0, "medium": 1.0, "fine": 0.5}[level])
    assert audit["base_global_size_mm"] == pytest.approx(4.0)
    assert audit["level_global_size_mm"] == pytest.approx(expected_global)
    assert "coarse" in audit["rule"] and "fine" in audit["rule"]


def test_scale_sizes_for_level_accepts_mapping_and_preserves_keys() -> None:
    sizes = {"face": 1.5, "body": 0.75}
    scaled_global, scaled_refinements, audit = scale_sizes_for_level(
        2.0, sizes, level="coarse", refinement_factor=1.4
    )
    assert scaled_global == pytest.approx(2.8)
    assert list(scaled_refinements) == ["face", "body"]
    assert scaled_refinements == {
        "face": pytest.approx(1.5 * 1.4),
        "body": pytest.approx(0.75 * 1.4),
    }
    assert audit["size_factor"] == pytest.approx(1.4)


def test_scale_sizes_for_level_empty_refinements() -> None:
    scaled_global, scaled_refinements, audit = scale_sizes_for_level(
        3.0, [], level="fine", refinement_factor=1.5
    )
    assert scaled_global == pytest.approx(2.0)
    assert scaled_refinements == []
    assert audit["size_factor"] == pytest.approx(1.0 / 1.5)


@pytest.mark.parametrize("level", ["ultra", "", "MEDIUM"])
def test_scale_sizes_for_level_rejects_invalid_level(level: str) -> None:
    with pytest.raises(ValueError) as exc_info:
        scale_sizes_for_level(4.0, [1.0], level=level, refinement_factor=1.4)
    assert "level" in str(exc_info.value)


@pytest.mark.parametrize("bad_factor", [1.0, 0.5, 0, -1, True, "1.4", None, float("nan"), float("inf")])
def test_scale_sizes_for_level_rejects_invalid_factor(bad_factor: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        scale_sizes_for_level(4.0, [1.0], level="coarse", refinement_factor=bad_factor)  # type: ignore[arg-type]
    assert "refinement_factor" in str(exc_info.value)


# ===========================================================================
# common/quality.py
# ===========================================================================


def _gates(**overrides: Any) -> dict[str, Any]:
    gates: dict[str, Any] = {
        "min_element_quality": 0.30,
        "min_average_element_quality": 0.70,
        "max_skewness": 0.85,
        "max_aspect_ratio": 5.0,
        "max_jacobian_ratio": 10.0,
        "require_mesh_nonempty": True,
    }
    gates.update(overrides)
    return gates


def _good_metrics() -> dict[str, dict[str, Any]]:
    return {
        "ElementQuality": {
            "minimum": 0.50,
            "maximum": 0.99,
            "average": 0.80,
            "standard_deviation": 0.05,
        },
        "Skewness": {"minimum": 0.01, "maximum": 0.30, "average": 0.10, "standard_deviation": 0.02},
        "AspectRatio": {"minimum": 1.0, "maximum": 2.0, "average": 1.4, "standard_deviation": 0.1},
        "JacobianRatio": {"minimum": 1.0, "maximum": 3.0, "average": 1.5, "standard_deviation": 0.2},
    }


def _stats(nodes: Any = 1000, elements: Any = 500) -> dict[str, Any]:
    return {"nodes": nodes, "elements": elements}


def _good_native() -> dict[str, Any]:
    """Passing L1 native stats for strict/balanced gate tests."""
    return {
        name: {
            "count_failed": 0,
            "warning_count": 0,
            "warning_percentage_failed": 0.0,
        }
        for name in ("ElementQuality", "Skewness", "AspectRatio")
    }


def test_quality_constants() -> None:
    assert GATE_KEYS == (
        "min_element_quality",
        "min_average_element_quality",
        "max_skewness",
        "max_aspect_ratio",
        "max_jacobian_ratio",
        "require_mesh_nonempty",
    )
    assert QUALITY_METRICS == ("ElementQuality", "Skewness", "AspectRatio", "JacobianRatio")


def test_validate_quality_gates_returns_normalized_copy() -> None:
    gates = {
        "min_element_quality": 0,
        "min_average_element_quality": 1,
        "max_skewness": 0.5,
        "max_aspect_ratio": 5,
        "max_jacobian_ratio": 10,
        "require_mesh_nonempty": False,
    }
    result = validate_quality_gates(gates)
    assert result == {
        "min_element_quality": 0.0,
        "min_average_element_quality": 1.0,
        "max_skewness": 0.5,
        "max_aspect_ratio": 5.0,
        "max_jacobian_ratio": 10.0,
        "require_mesh_nonempty": False,
    }
    assert result is not gates
    for key in ("min_element_quality", "min_average_element_quality", "max_skewness", "max_aspect_ratio", "max_jacobian_ratio"):
        assert isinstance(result[key], float)
    result["max_aspect_ratio"] = 99.0
    assert gates["max_aspect_ratio"] == 5


@pytest.mark.parametrize("bad", [None, [], "gates", 5, True])
def test_validate_quality_gates_rejects_non_mapping(bad: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        validate_quality_gates(bad)
    assert "mapping" in str(exc_info.value)


@pytest.mark.parametrize("key", GATE_KEYS)
def test_validate_quality_gates_requires_every_key(key: str) -> None:
    gates = _gates()
    del gates[key]
    with pytest.raises(ValueError) as exc_info:
        validate_quality_gates(gates, label="custom_gates")
    message = str(exc_info.value)
    assert key in message
    assert "custom_gates" in message


def test_validate_quality_gates_rejects_unknown_key() -> None:
    gates = _gates(unknown_gate=0.5)
    with pytest.raises(ValueError) as exc_info:
        validate_quality_gates(gates, label="custom_gates")
    message = str(exc_info.value)
    assert "unknown_gate" in message
    assert "custom_gates" in message


@pytest.mark.parametrize(
    "key,bad",
    [
        ("min_element_quality", -0.01),
        ("min_element_quality", 1.01),
        ("min_element_quality", True),
        ("min_element_quality", False),
        ("min_element_quality", "0.5"),
        ("min_element_quality", None),
        ("min_element_quality", float("nan")),
        ("min_element_quality", float("inf")),
        ("min_average_element_quality", -0.01),
        ("min_average_element_quality", 1.01),
        ("min_average_element_quality", True),
        ("min_average_element_quality", "0.7"),
        ("max_skewness", -0.1),
        ("max_skewness", 1.1),
        ("max_skewness", True),
        ("max_skewness", None),
        ("max_aspect_ratio", 0.99),
        ("max_aspect_ratio", 0),
        ("max_aspect_ratio", -5),
        ("max_aspect_ratio", True),
        ("max_aspect_ratio", "5"),
        ("max_aspect_ratio", None),
        ("max_aspect_ratio", float("nan")),
        ("max_aspect_ratio", float("inf")),
        ("max_jacobian_ratio", 0.99),
        ("max_jacobian_ratio", 0),
        ("max_jacobian_ratio", False),
        ("max_jacobian_ratio", "10"),
        ("max_jacobian_ratio", float("nan")),
        ("require_mesh_nonempty", 0),
        ("require_mesh_nonempty", 1),
        ("require_mesh_nonempty", "true"),
        ("require_mesh_nonempty", None),
        ("require_mesh_nonempty", [True]),
    ],
)
def test_validate_quality_gates_rejects_out_of_range_and_wrong_types(key: str, bad: Any) -> None:
    gates = _gates()
    gates[key] = bad
    with pytest.raises(ValueError) as exc_info:
        validate_quality_gates(gates)
    assert key in str(exc_info.value)


@pytest.mark.parametrize(
    "key,value",
    [
        ("min_element_quality", 0.0),
        ("min_element_quality", 1.0),
        ("min_average_element_quality", 0.0),
        ("min_average_element_quality", 1.0),
        ("max_skewness", 0.0),
        ("max_skewness", 1.0),
        ("max_aspect_ratio", 1.0),
        ("max_aspect_ratio", 1e6),
        ("max_jacobian_ratio", 1.0),
        ("max_jacobian_ratio", 1e6),
        ("require_mesh_nonempty", True),
        ("require_mesh_nonempty", False),
    ],
)
def test_validate_quality_gates_accepts_boundary_values(key: str, value: Any) -> None:
    gates = _gates()
    gates[key] = value
    result = validate_quality_gates(gates)
    assert result[key] == value


def test_merge_quality_gates_none_returns_independent_copy_of_defaults() -> None:
    defaults = _gates()
    merged = merge_quality_gates(defaults, None)
    assert merged == validate_quality_gates(defaults)
    assert merged is not defaults
    merged["max_aspect_ratio"] = 99.0
    assert defaults["max_aspect_ratio"] == 5.0


def test_merge_quality_gates_partial_override_keeps_other_defaults() -> None:
    defaults = _gates()
    merged = merge_quality_gates(defaults, {"max_aspect_ratio": 3.5, "require_mesh_nonempty": False})
    assert merged == _gates(max_aspect_ratio=3.5, require_mesh_nonempty=False)
    assert defaults == _gates()


def test_merge_quality_gates_full_and_empty_overrides() -> None:
    defaults = _gates()
    assert merge_quality_gates(defaults, {}) == _gates()
    target = _gates(
        min_element_quality=0.1,
        min_average_element_quality=0.2,
        max_skewness=0.3,
        max_aspect_ratio=4,
        max_jacobian_ratio=5,
        require_mesh_nonempty=False,
    )
    merged = merge_quality_gates(defaults, target)
    assert merged == validate_quality_gates(target)
    assert isinstance(merged["max_aspect_ratio"], float)


def test_merge_quality_gates_validates_defaults_and_override_shapes() -> None:
    bad_defaults = _gates()
    del bad_defaults["max_skewness"]
    with pytest.raises(ValueError) as exc_info:
        merge_quality_gates(bad_defaults, None, label="custom")
    assert "defaults" in str(exc_info.value)
    assert "custom" in str(exc_info.value)

    extra_defaults = _gates(extra=True)
    with pytest.raises(ValueError) as exc_info:
        merge_quality_gates(extra_defaults, None)
    assert "extra" in str(exc_info.value)


@pytest.mark.parametrize("bad_overrides", [[], "x", 5, True, ["max_aspect_ratio"]])
def test_merge_quality_gates_rejects_non_mapping_override(bad_overrides: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        merge_quality_gates(_gates(), bad_overrides)
    assert "mapping" in str(exc_info.value)


def test_merge_quality_gates_rejects_unknown_override_key() -> None:
    with pytest.raises(ValueError) as exc_info:
        merge_quality_gates(_gates(), {"unknown_knob": 1.0}, label="custom")
    message = str(exc_info.value)
    assert "unknown_knob" in message
    assert "custom" in message
    assert "未知键" in message


@pytest.mark.parametrize(
    "bad_override",
    [
        {"max_aspect_ratio": 0.5},
        {"max_aspect_ratio": -1},
        {"min_element_quality": 1.5},
        {"min_element_quality": -0.1},
        {"min_element_quality": True},
        {"max_skewness": 1.1},
        {"max_jacobian_ratio": 0.5},
        {"require_mesh_nonempty": 1},
        {"require_mesh_nonempty": "false"},
        {"max_aspect_ratio": "8"},
        {"max_aspect_ratio": float("nan")},
    ],
)
def test_merge_quality_gates_rejects_invalid_override_values(bad_override: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        merge_quality_gates(_gates(), bad_override)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0.98", 0.98),
        (" 0.98 ", 0.98),
        ("90 [deg]", 90.0),
        ("90.5 [deg]", 90.5),
        ("-2.5 [Pa]", -2.5),
        ("1.5 mm", 1.5),
        ("2.5 [mm]", 2.5),
        ("1e-3", 0.001),
        ("1E+2 [mm]", 100.0),
        ("0", 0.0),
        ("+3.25", 3.25),
        ("-0 [mm]", 0.0),
        (0, 0.0),
        (42, 42.0),
        (-1.25, -1.25),
        (3.5e-2, 0.035),
    ],
)
def test_parse_metric_value_valid(raw: Any, expected: float) -> None:
    parsed = parse_metric_value(raw)
    assert parsed is not None
    assert isinstance(parsed, float)
    assert parsed == pytest.approx(expected)


@pytest.mark.parametrize(
    "raw",
    [
        True,
        False,
        None,
        [],
        {},
        (),
        float("nan"),
        float("inf"),
        float("-inf"),
        "nan",
        "NaN",
        "inf",
        "-inf",
        "infinity",
        "",
        "   ",
        "abc",
        "N/A",
        "0.98.1",
        "1,234",
        "--1",
        "None",
        "null",
        "0.98abc",
        "1e",
        "[mm]",
    ],
)
def test_parse_metric_value_invalid_returns_none(raw: Any) -> None:
    assert parse_metric_value(raw) is None


@pytest.mark.parametrize("raw", [None, [], "x", 42, True])
def test_normalize_mechanical_metrics_non_mapping_returns_empty(raw: Any) -> None:
    assert normalize_mechanical_metrics(raw) == {}


def test_normalize_mechanical_metrics_mixed_records() -> None:
    raw = {
        "ElementQuality": {
            "metric": "ElementQuality",
            "minimum": "0.45",
            "maximum": "0.99",
            "average": 0.80,
            "standard_deviation": "0.05",
        },
        "Skewness": {
            "metric": "Skewness",
            "minimum": 0.01,
            "maximum": "0.30 [x]",
            "average": None,
            "standard_deviation": "bad",
        },
        "AspectRatio": {"metric": "AspectRatio", "minimum": 1.0, "maximum": 2.5},
        "Broken": "not a mapping",
    }
    normalized = normalize_mechanical_metrics(raw)
    assert set(normalized) == {"ElementQuality", "Skewness", "AspectRatio", "Broken"}
    assert normalized["ElementQuality"] == {
        "minimum": 0.45,
        "maximum": 0.99,
        "average": 0.80,
        "standard_deviation": 0.05,
    }
    assert normalized["Skewness"] == {
        "minimum": 0.01,
        "maximum": 0.30,
        "average": None,
        "standard_deviation": None,
    }
    assert normalized["AspectRatio"] == {
        "minimum": 1.0,
        "maximum": 2.5,
        "average": None,
        "standard_deviation": None,
    }
    assert normalized["Broken"] == {
        "minimum": None,
        "maximum": None,
        "average": None,
        "standard_deviation": None,
    }
    for record in normalized.values():
        assert set(record) == {"minimum", "maximum", "average", "standard_deviation"}


@pytest.mark.parametrize("record", [None, [], "bad", 5, True])
def test_normalize_mechanical_metrics_non_mapping_record_becomes_all_none(record: Any) -> None:
    normalized = normalize_mechanical_metrics({"ElementQuality": record})
    assert normalized == {
        "ElementQuality": {
            "minimum": None,
            "maximum": None,
            "average": None,
            "standard_deviation": None,
        }
    }


def test_normalize_mechanical_metrics_empty_mapping_and_stringified_keys() -> None:
    assert normalize_mechanical_metrics({}) == {}
    normalized = normalize_mechanical_metrics({1: {"metric": 1, "minimum": "0.5"}})
    assert normalized == {
        "1": {"minimum": 0.5, "maximum": None, "average": None, "standard_deviation": None}
    }
    assert isinstance(normalized["1"]["minimum"], float)


@pytest.mark.parametrize("reported", ["ElementQuality", " ElementQuality "])
def test_normalize_mechanical_metrics_accepts_matching_reported_metric(reported: str) -> None:
    raw = {
        "ElementQuality": {
            "metric": reported,
            "minimum": "0.5",
            "maximum": "0.99",
            "average": "0.8",
            "standard_deviation": "0.05",
        }
    }
    normalized = normalize_mechanical_metrics(raw)
    assert normalized["ElementQuality"] == {
        "minimum": 0.5,
        "maximum": 0.99,
        "average": 0.8,
        "standard_deviation": 0.05,
    }


@pytest.mark.parametrize("reported", ["Skewness", "skewness", "", "ElementQualityX", 0, ["ElementQuality"]])
def test_normalize_mechanical_metrics_discards_values_for_mismatched_reported_metric(
    reported: Any,
) -> None:
    """A silently un-switched MeshMetric must never satisfy a gate under another name."""
    raw = {
        "ElementQuality": {
            "metric": reported,
            "minimum": "0.9",
            "maximum": "0.99",
            "average": "0.95",
            "standard_deviation": "0.01",
        }
    }
    normalized = normalize_mechanical_metrics(raw)
    assert normalized["ElementQuality"] == {
        "minimum": None,
        "maximum": None,
        "average": None,
        "standard_deviation": None,
    }


def test_normalize_mechanical_metrics_absent_or_null_metric_field_is_all_none() -> None:
    """Missing or null metric identity is fail-closed: numbers are never trusted under a guessed name."""
    records = [
        {"minimum": "0.9", "maximum": "0.99", "average": "0.95", "standard_deviation": "0.01"},
        {"metric": None, "minimum": "0.9", "maximum": "0.99", "average": "0.95", "standard_deviation": "0.01"},
    ]
    for record in records:
        normalized = normalize_mechanical_metrics({"ElementQuality": record})
        assert normalized["ElementQuality"] == {
            "minimum": None,
            "maximum": None,
            "average": None,
            "standard_deviation": None,
        }


def test_evaluate_quality_gates_all_pass_shape_and_json() -> None:
    gates = _gates()
    result = evaluate_quality_gates(gates, _good_metrics(), _stats(), native_stats=_good_native())
    assert result["passed"] is True
    assert result["failed_count"] == 0
    assert [check["name"] for check in result["checks"]] == [
        "mesh_nonempty",
        "element_quality_min",
        "element_quality_average",
        "skewness_max",
        "aspect_ratio_max",
        "jacobian_ratio_max",
        "native_error_count",
    ]
    for check in result["checks"]:
        assert set(check) == {"name", "actual", "comparator", "threshold", "passed", "detail"}
        assert check["passed"] is True
        assert isinstance(check["passed"], bool)
        assert isinstance(check["detail"], str)
    by_name = {check["name"]: check for check in result["checks"]}
    assert by_name["mesh_nonempty"]["comparator"] == ">"
    assert by_name["mesh_nonempty"]["threshold"] == 0
    assert by_name["mesh_nonempty"]["actual"] == {"nodes": 1000, "elements": 500}
    assert by_name["element_quality_min"]["comparator"] == ">="
    assert by_name["element_quality_min"]["threshold"] == pytest.approx(0.30)
    assert by_name["element_quality_min"]["actual"] == pytest.approx(0.50)
    assert by_name["element_quality_average"]["comparator"] == ">="
    assert by_name["element_quality_average"]["threshold"] == pytest.approx(0.70)
    assert by_name["element_quality_average"]["actual"] == pytest.approx(0.80)
    assert by_name["skewness_max"]["comparator"] == "<="
    assert by_name["skewness_max"]["threshold"] == pytest.approx(0.85)
    assert by_name["skewness_max"]["actual"] == pytest.approx(0.30)
    assert by_name["aspect_ratio_max"]["comparator"] == "<="
    assert by_name["aspect_ratio_max"]["threshold"] == pytest.approx(5.0)
    assert by_name["aspect_ratio_max"]["actual"] == pytest.approx(2.0)
    assert by_name["jacobian_ratio_max"]["comparator"] == "<="
    assert by_name["jacobian_ratio_max"]["threshold"] == pytest.approx(10.0)
    assert by_name["jacobian_ratio_max"]["actual"] == pytest.approx(3.0)
    json.dumps(result)


@pytest.mark.parametrize(
    "metric,field,threshold,passing,failing,check_name",
    [
        ("ElementQuality", "minimum", 0.30, 0.30, 0.2999, "element_quality_min"),
        ("ElementQuality", "average", 0.70, 0.70, 0.6999, "element_quality_average"),
        ("Skewness", "maximum", 0.85, 0.85, 0.8501, "skewness_max"),
        ("AspectRatio", "maximum", 5.0, 5.0, 5.0001, "aspect_ratio_max"),
        ("JacobianRatio", "maximum", 10.0, 10.0, 10.0001, "jacobian_ratio_max"),
    ],
)
def test_each_quality_gate_at_threshold_passes_and_just_outside_fails(
    metric: str,
    field: str,
    threshold: float,
    passing: float,
    failing: float,
    check_name: str,
) -> None:
    gates = _gates()
    passing_metrics = _good_metrics()
    passing_metrics[metric][field] = passing
    ok = evaluate_quality_gates(gates, passing_metrics, _stats(), native_stats=_good_native())
    assert ok["passed"] is True
    assert ok["failed_count"] == 0
    ok_check = next(check for check in ok["checks"] if check["name"] == check_name)
    assert ok_check["passed"] is True
    assert ok_check["threshold"] == pytest.approx(threshold)
    assert ok_check["actual"] == pytest.approx(passing)

    failing_metrics = _good_metrics()
    failing_metrics[metric][field] = failing
    bad = evaluate_quality_gates(gates, failing_metrics, _stats(), native_stats=_good_native())
    assert bad["passed"] is False
    assert bad["failed_count"] == 1
    failed = [check for check in bad["checks"] if not check["passed"]]
    assert [check["name"] for check in failed] == [check_name]
    failed_check = failed[0]
    assert failed_check["passed"] is False
    assert failed_check["threshold"] == pytest.approx(threshold)
    assert failed_check["actual"] == pytest.approx(failing)


def test_each_quality_gate_failure_alone_fails_overall() -> None:
    gates = _gates()
    cases = [
        ("ElementQuality", "minimum", 0.10, "element_quality_min"),
        ("ElementQuality", "average", 0.10, "element_quality_average"),
        ("Skewness", "maximum", 0.99, "skewness_max"),
        ("AspectRatio", "maximum", 9.0, "aspect_ratio_max"),
        ("JacobianRatio", "maximum", 99.0, "jacobian_ratio_max"),
    ]
    for metric, field, value, check_name in cases:
        metrics = _good_metrics()
        metrics[metric][field] = value
        result = evaluate_quality_gates(gates, metrics, _stats(), native_stats=_good_native())
        assert result["passed"] is False
        assert result["failed_count"] == 1
        assert [check["name"] for check in result["checks"] if not check["passed"]] == [check_name]


@pytest.mark.parametrize(
    "removed_metric,failed_names",
    [
        ("ElementQuality", ["element_quality_min", "element_quality_average"]),
        ("Skewness", ["skewness_max"]),
        ("AspectRatio", ["aspect_ratio_max"]),
        ("JacobianRatio", ["jacobian_ratio_max"]),
    ],
)
def test_missing_metric_fails_associated_checks(removed_metric: str, failed_names: list[str]) -> None:
    metrics = _good_metrics()
    del metrics[removed_metric]
    result = evaluate_quality_gates(_gates(), metrics, _stats(), native_stats=_good_native())
    assert result["passed"] is False
    assert result["failed_count"] == len(failed_names)
    failed = [check for check in result["checks"] if not check["passed"]]
    assert [check["name"] for check in failed] == failed_names
    for check in failed:
        assert check["actual"] is None
        assert check["passed"] is False
        assert check["detail"]


def test_empty_metrics_mapping_fails_all_metric_checks_but_not_mesh_check() -> None:
    result = evaluate_quality_gates(_gates(), {}, _stats(), native_stats=_good_native())
    assert result["passed"] is False
    assert result["failed_count"] == 5
    failed = {check["name"] for check in result["checks"] if not check["passed"]}
    assert failed == {
        "element_quality_min",
        "element_quality_average",
        "skewness_max",
        "aspect_ratio_max",
        "jacobian_ratio_max",
    }
    mesh_check = next(check for check in result["checks"] if check["name"] == "mesh_nonempty")
    assert mesh_check["passed"] is True


@pytest.mark.parametrize(
    "metric,record,failed_name",
    [
        ("ElementQuality", {"minimum": 0.5}, "element_quality_average"),
        ("ElementQuality", {"average": 0.8}, "element_quality_min"),
        ("Skewness", {"minimum": 0.1}, "skewness_max"),
        ("AspectRatio", {"minimum": 1.2}, "aspect_ratio_max"),
        ("JacobianRatio", {}, "jacobian_ratio_max"),
    ],
)
def test_metric_record_missing_required_field_fails(
    metric: str, record: dict[str, Any], failed_name: str
) -> None:
    metrics = _good_metrics()
    metrics[metric] = record
    result = evaluate_quality_gates(_gates(), metrics, _stats(), native_stats=_good_native())
    assert result["passed"] is False
    assert result["failed_count"] == 1
    failed = [check for check in result["checks"] if not check["passed"]]
    assert [check["name"] for check in failed] == [failed_name]
    assert failed[0]["actual"] is None
    assert "缺失或无法解析" in failed[0]["detail"]


def test_normalize_then_evaluate_unparsable_metrics_fail_never_pass() -> None:
    raw_metrics = {
        "ElementQuality": {
            "metric": "ElementQuality",
            "minimum": "bad",
            "maximum": "0.9",
            "average": "junk",
            "standard_deviation": "0.1",
        },
        "Skewness": {"metric": "Skewness", "maximum": "not-a-number"},
        "AspectRatio": {"metric": "AspectRatio", "maximum": None},
        "JacobianRatio": {"metric": "JacobianRatio"},
    }
    normalized = normalize_mechanical_metrics(raw_metrics)
    result = evaluate_quality_gates(_gates(), normalized, _stats(), native_stats=_good_native())
    assert result["passed"] is False
    assert result["failed_count"] == 5
    failed = [check for check in result["checks"] if not check["passed"]]
    assert [check["name"] for check in failed] == [
        "element_quality_min",
        "element_quality_average",
        "skewness_max",
        "aspect_ratio_max",
        "jacobian_ratio_max",
    ]
    for check in failed:
        assert check["actual"] is None
        assert "缺失或无法解析" in check["detail"]


def test_normalize_then_evaluate_missing_metric_identity_fails_closed() -> None:
    """Valid-looking numbers without `metric` identity must fail every gate."""
    raw_metrics = {
        "ElementQuality": {"minimum": "0.9", "maximum": "0.99", "average": "0.95", "standard_deviation": "0.01"},
        "Skewness": {"maximum": "0.01"},
        "AspectRatio": {"maximum": "1.0"},
        "JacobianRatio": {"maximum": "1.0"},
    }
    normalized = normalize_mechanical_metrics(raw_metrics)
    for record in normalized.values():
        assert record == {"minimum": None, "maximum": None, "average": None, "standard_deviation": None}
    result = evaluate_quality_gates(_gates(), normalized, _stats(), native_stats=_good_native())
    assert result["passed"] is False
    assert result["failed_count"] == 5
    failed_names = [check["name"] for check in result["checks"] if not check["passed"]]
    assert failed_names == [
        "element_quality_min",
        "element_quality_average",
        "skewness_max",
        "aspect_ratio_max",
        "jacobian_ratio_max",
    ]


def test_evaluate_quality_gates_unparsable_raw_metric_fails_not_crashes() -> None:
    """Unparsable raw metric values must fail closed (never TypeError or pass)."""
    metrics = _good_metrics()
    metrics["ElementQuality"]["minimum"] = "not-a-number"
    result = evaluate_quality_gates(_gates(), metrics, _stats(), native_stats=_good_native())
    assert result["passed"] is False
    failed = [check for check in result["checks"] if not check["passed"]]
    assert [check["name"] for check in failed] == ["element_quality_min"]
    assert failed[0]["actual"] is None
    assert failed[0]["detail"]


def test_evaluate_quality_gates_uses_only_the_documented_fields() -> None:
    metrics = _good_metrics()
    metrics["ElementQuality"]["maximum"] = 0.0
    metrics["Skewness"]["minimum"] = 0.99
    metrics["Skewness"]["average"] = 0.99
    metrics["Skewness"]["standard_deviation"] = 0.5
    metrics["AspectRatio"]["minimum"] = 99.0
    metrics["AspectRatio"]["average"] = 99.0
    metrics["JacobianRatio"]["minimum"] = 99.0
    metrics["JacobianRatio"]["average"] = 99.0
    result = evaluate_quality_gates(_gates(), metrics, _stats(), native_stats=_good_native())
    assert result["passed"] is True
    assert result["failed_count"] == 0


@pytest.mark.parametrize(
    "bad_stats",
    [
        {"nodes": 0, "elements": 0},
        {"nodes": 10, "elements": 0},
        {"nodes": 0, "elements": 10},
        {},
        {"nodes": None, "elements": 10},
        {"nodes": 10, "elements": None},
        {"nodes": "abc", "elements": 10},
        {"nodes": 10, "elements": "abc"},
        {"nodes": "", "elements": 10},
        {"nodes": True, "elements": 10},
        {"nodes": 10, "elements": False},
        {"nodes": 10, "elements": 5.5},
        {"nodes": "12.5 [nodes]", "elements": 10},
        {"nodes": 10, "elements": "12.5 [elements]"},
        {"nodes": "nan [nodes]", "elements": 10},
        {"nodes": "inf [nodes]", "elements": 10},
        {"nodes": -1, "elements": 10},
        {"nodes": 10, "elements": -1},
        {"nodes": [], "elements": 10},
        {"nodes": 10, "elements": {}},
    ],
)
def test_empty_or_unparsable_mesh_stats_fail_nonempty_gate(bad_stats: dict[str, Any]) -> None:
    result = evaluate_quality_gates(_gates(), _good_metrics(), bad_stats, native_stats=_good_native())
    assert result["passed"] is False
    assert result["failed_count"] == 1
    failed = [check for check in result["checks"] if not check["passed"]]
    assert [check["name"] for check in failed] == ["mesh_nonempty"]
    assert failed[0]["detail"]
    assert failed[0]["passed"] is False


@pytest.mark.parametrize(
    "stats,expected_nodes,expected_elements",
    [
        ({"nodes": 1, "elements": 1}, 1, 1),
        ({"nodes": "100 [nodes]", "elements": "50 [elements]"}, 100, 50),
        ({"nodes": " 100 ", "elements": " 50 "}, 100, 50),
        ({"nodes": 100.0, "elements": 50.0}, 100, 50),
        ({"nodes": "1000.0 [nodes]", "elements": "500.0 [elements]"}, 1000, 500),
        ({"nodes": "1000.0", "elements": "500.0"}, 1000, 500),
        ({"nodes": " +1000 ", "elements": " 500 "}, 1000, 500),
        ({"nodes": 100, "elements": 50, "extra": "ignored"}, 100, 50),
    ],
)
def test_parsable_nonempty_mesh_stats_pass(
    stats: dict[str, Any], expected_nodes: int, expected_elements: int
) -> None:
    result = evaluate_quality_gates(_gates(), _good_metrics(), stats, native_stats=_good_native())
    assert result["passed"] is True
    assert result["failed_count"] == 0
    mesh_check = next(check for check in result["checks"] if check["name"] == "mesh_nonempty")
    assert mesh_check["actual"] == {"nodes": expected_nodes, "elements": expected_elements}
    assert mesh_check["passed"] is True


@pytest.mark.parametrize(
    "empty_stats",
    [{}, {"nodes": 0, "elements": 0}, {"nodes": 0, "elements": 10}, {"nodes": "abc", "elements": None}],
)
def test_require_mesh_nonempty_false_disables_mesh_failure(empty_stats: dict[str, Any]) -> None:
    gates = _gates(require_mesh_nonempty=False)
    result = evaluate_quality_gates(gates, _good_metrics(), empty_stats, native_stats=_good_native())
    assert result["passed"] is True
    assert result["failed_count"] == 0
    mesh_check = next(check for check in result["checks"] if check["name"] == "mesh_nonempty")
    assert mesh_check["passed"] is True
    assert mesh_check["detail"] == "gate disabled"


def test_require_mesh_nonempty_false_still_fails_quality_metric() -> None:
    gates = _gates(require_mesh_nonempty=False)
    metrics = _good_metrics()
    metrics["Skewness"]["maximum"] = 0.99
    result = evaluate_quality_gates(gates, metrics, {}, native_stats=_good_native())
    assert result["passed"] is False
    assert result["failed_count"] == 1
    assert [check["name"] for check in result["checks"] if not check["passed"]] == ["skewness_max"]


@pytest.mark.parametrize(
    "bad_gates",
    [
        {k: v for k, v in _gates().items() if k != "max_aspect_ratio"},
        {**_gates(), "unknown_gate": 1.0},
        _gates(min_element_quality=1.5),
        _gates(max_aspect_ratio=0.5),
        _gates(require_mesh_nonempty="yes"),
        _gates(max_skewness=True),
    ],
)
def test_evaluate_quality_gates_validates_gates_first(bad_gates: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        evaluate_quality_gates(bad_gates, _good_metrics(), _stats(), native_stats=_good_native())


# ===========================================================================
# common/yaml_io.py
# ===========================================================================


def test_load_yaml_mapping_reads_nested_mapping(tmp_path: Path) -> None:
    target = tmp_path / "ok.yaml"
    target.write_text("a: 1\nb:\n  c: two\n  d: [1, 2]\n", encoding="utf-8-sig")
    loaded = load_yaml_mapping(target)
    assert loaded == {"a": 1, "b": {"c": "two", "d": [1, 2]}}
    assert load_yaml_mapping(str(target)) == loaded


def test_load_yaml_mapping_missing_file(tmp_path: Path) -> None:
    missing = tmp_path / "missing.yaml"
    with pytest.raises(FileNotFoundError) as exc_info:
        load_yaml_mapping(missing, label="mesh spec")
    assert "mesh spec" in str(exc_info.value)


def test_load_yaml_mapping_duplicate_top_level_key_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "dup.yaml"
    target.write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_yaml_mapping(target)
    assert isinstance(exc_info.value, ValueError)
    message = str(exc_info.value)
    assert "a" in message
    assert "重复" in message
    assert "line 2" in message


def test_load_yaml_mapping_duplicate_nested_key_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "dup_nested.yaml"
    target.write_text("outer:\n  inner: 1\n  inner: 2\n", encoding="utf-8")
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_yaml_mapping(target)
    assert "inner" in str(exc_info.value)


def test_load_yaml_mapping_duplicate_key_in_list_item_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "dup_item.yaml"
    target.write_text("items:\n  - name: a\n    value: 1\n    value: 2\n", encoding="utf-8")
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_yaml_mapping(target)
    assert "value" in str(exc_info.value)


def test_load_yaml_mapping_duplicate_key_even_with_same_value_is_rejected(tmp_path: Path) -> None:
    target = tmp_path / "dup_same.yaml"
    target.write_text("case_id: same\ncase_id: same\n", encoding="utf-8")
    with pytest.raises(DuplicateKeyError):
        load_yaml_mapping(target)


def test_load_yaml_mapping_duplicate_with_custom_label_still_raises(tmp_path: Path) -> None:
    target = tmp_path / "dup_label.yaml"
    target.write_text("a: 1\na: 2\n", encoding="utf-8")
    with pytest.raises(DuplicateKeyError):
        load_yaml_mapping(target, label="mesh spec")


@pytest.mark.parametrize("text", ["- a\n- b\n", "just text\n", "42\n", "[]\n", "null\n", ""])
def test_load_yaml_mapping_rejects_non_mapping_root(tmp_path: Path, text: str) -> None:
    target = tmp_path / "non_mapping.yaml"
    target.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        load_yaml_mapping(target)
    assert "顶层必须是 mapping" in str(exc_info.value)


def test_load_yaml_mapping_syntax_error_wraps_yaml_error(tmp_path: Path) -> None:
    target = tmp_path / "syntax.yaml"
    target.write_text("a: [1, 2\n", encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        load_yaml_mapping(target)
    assert "语法错误" in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, yaml.YAMLError)


# ===========================================================================
# backends/mechanical_mesh.py
# ===========================================================================


def _refinement_body(**overrides: Any) -> RefinementPlan:
    kwargs: dict[str, Any] = {
        "kind": "body",
        "size_mm": 0.5,
        "behavior": "soft",
        "body_indices": (0, 1),
        "face_ids": (),
    }
    kwargs.update(overrides)
    return RefinementPlan(**kwargs)


def _refinement_face(**overrides: Any) -> RefinementPlan:
    kwargs: dict[str, Any] = {
        "kind": "face",
        "size_mm": 0.25,
        "behavior": "hard",
        "body_indices": (),
        "face_ids": (10, 11),
    }
    kwargs.update(overrides)
    return RefinementPlan(**kwargs)


def _plan(**overrides: Any) -> MechanicalMeshPlan:
    kwargs: dict[str, Any] = {
        "domain": "structural",
        "template": "Static Structural",
        "global_size_mm": 2.0,
        "growth_rate": 1.3,
        "element_order": "quadratic",
        "capture_curvature": True,
        "curvature_normal_angle_deg": 30.0,
        "refinements": (),
        "metrics": QUALITY_METRICS,
        "node_budget": 1000,
    }
    kwargs.update(overrides)
    return MechanicalMeshPlan(**kwargs)


def test_backend_constants() -> None:
    assert ELEMENT_ORDERS == ("quadratic", "linear", "program_controlled")
    assert REFINEMENT_KINDS == ("body", "face")
    assert REFINEMENT_BEHAVIORS == ("soft", "hard")


@pytest.mark.parametrize(
    "refinement",
    [
        RefinementPlan(kind="body", size_mm=0.5, body_indices=(0,)),
        RefinementPlan(kind="body", size_mm=2, behavior="hard", body_indices=(0, 3, 1)),
        RefinementPlan(kind="face", size_mm=1.5, behavior="soft", face_ids=(1,)),
        RefinementPlan(kind="face", size_mm=1e-9, behavior="hard", face_ids=(5, 9)),
    ],
)
def test_refinement_plan_validate_accepts_valid(refinement: RefinementPlan) -> None:
    assert refinement.validate() is None


@pytest.mark.parametrize("bad_kind", ["edge", "Body", "", None, 1, True])
def test_refinement_plan_rejects_invalid_kind(bad_kind: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        RefinementPlan(kind=bad_kind, size_mm=0.5, body_indices=(0,)).validate()
    assert "kind" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_size",
    [0, 0.0, -0.1, -5, True, False, float("nan"), float("inf"), float("-inf"), "0.5", None],
)
def test_refinement_plan_rejects_invalid_size(bad_size: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        _refinement_body(size_mm=bad_size).validate()
    assert "size_mm" in str(exc_info.value)


@pytest.mark.parametrize("bad_behavior", ["medium", "Soft", "HARD", "", None, 1, True])
def test_refinement_plan_rejects_invalid_behavior(bad_behavior: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        _refinement_body(behavior=bad_behavior).validate()
    assert "behavior" in str(exc_info.value)


@pytest.mark.parametrize(
    "refinement",
    [
        RefinementPlan(kind="body", size_mm=0.5, body_indices=()),
        RefinementPlan(kind="body", size_mm=0.5, body_indices=(), face_ids=(5,)),
        RefinementPlan(kind="body", size_mm=0.5, body_indices=(0,), face_ids=(5,)),
        RefinementPlan(kind="body", size_mm=0.5, body_indices=(0,), face_ids=(5, 6)),
    ],
)
def test_refinement_plan_body_requires_indices_and_forbids_face_ids(refinement: RefinementPlan) -> None:
    with pytest.raises(ValueError) as exc_info:
        refinement.validate()
    assert "body refinement" in str(exc_info.value)


@pytest.mark.parametrize(
    "refinement",
    [
        RefinementPlan(kind="face", size_mm=0.5, face_ids=()),
        RefinementPlan(kind="face", size_mm=0.5, face_ids=(), body_indices=(0,)),
        RefinementPlan(kind="face", size_mm=0.5, face_ids=(5,), body_indices=(0,)),
        RefinementPlan(kind="face", size_mm=0.5, face_ids=(5,), body_indices=(0, 1)),
    ],
)
def test_refinement_plan_face_requires_ids_and_forbids_body_indices(refinement: RefinementPlan) -> None:
    with pytest.raises(ValueError) as exc_info:
        refinement.validate()
    assert "face refinement" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_indices",
    [(True,), (False,), (-1,), (1.0,), ("0",), (None,), (0, -1), (0, True), (0, 1.5)],
)
def test_refinement_plan_body_indices_must_be_nonnegative_ints(bad_indices: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        RefinementPlan(kind="body", size_mm=0.5, body_indices=bad_indices).validate()
    assert "body_indices" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_ids",
    [(True,), (False,), (0,), (-1,), (1.0,), ("10",), (None,), (5, -1), (5, 0), (5, True), (5, 10.5)],
)
def test_refinement_plan_face_ids_must_be_positive_ints(bad_ids: Any) -> None:
    with pytest.raises(ValueError) as exc_info:
        RefinementPlan(kind="face", size_mm=0.5, face_ids=bad_ids).validate()
    assert "face_ids" in str(exc_info.value)


def test_refinement_plan_to_payload_uses_json_friendly_lists() -> None:
    body_payload = _refinement_body(body_indices=(0, 3)).to_payload()
    assert body_payload == {
        "kind": "body",
        "size_mm": 0.5,
        "behavior": "soft",
        "body_indices": [0, 3],
        "face_ids": [],
    }
    assert isinstance(body_payload["size_mm"], float)
    face_payload = RefinementPlan(kind="face", size_mm=0.25, behavior="hard", face_ids=(10, 11)).to_payload()
    assert face_payload == {
        "kind": "face",
        "size_mm": 0.25,
        "behavior": "hard",
        "body_indices": [],
        "face_ids": [10, 11],
    }
    json.dumps(body_payload)
    json.dumps(face_payload)


def test_refinement_plan_to_payload_validates_first() -> None:
    with pytest.raises(ValueError):
        _refinement_body(size_mm=0.0).to_payload()


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"growth_rate": 1.0},
        {"growth_rate": 5.0},
        {"curvature_normal_angle_deg": 1.0},
        {"curvature_normal_angle_deg": 179.0},
        {"element_order": "linear"},
        {"element_order": "program_controlled"},
        {"capture_curvature": False},
        {"metrics": ("ElementQuality",)},
        {"metrics": ("ElementQuality", "Skewness", "AspectRatio", "JacobianRatio")},
        {"node_budget": 1},
        {"refinements": (_refinement_body(), _refinement_face())},
    ],
)
def test_mechanical_mesh_plan_validate_accepts_valid(overrides: dict[str, Any]) -> None:
    assert _plan(**overrides).validate() is None


@pytest.mark.parametrize(
    "field,bad_values,keyword",
    [
        ("domain", ["", "   ", None, 123, ["structural"]], "domain"),
        ("template", ["", "  ", None, 5, ["Static"]], "template"),
        (
            "global_size_mm",
            [0, 0.0, -1, True, False, float("nan"), float("inf"), "2", None],
            "global_size_mm",
        ),
        (
            "growth_rate",
            [0.99, 5.01, 0, -1, True, "1.3", None, float("nan"), float("inf")],
            "growth_rate",
        ),
        ("element_order", ["cubic", "Quadratic", "LINEAR", "", None, 1, True], "element_order"),
        ("capture_curvature", ["true", "false", 1, 0, None, ["true"], {}], "capture_curvature"),
        (
            "curvature_normal_angle_deg",
            [0.99, 179.01, 0, -1, True, "30", None, float("nan"), float("inf")],
            "curvature_normal_angle_deg",
        ),
        (
            "node_budget",
            [0, -1, 1.0, 1.5, 100.0, True, False, "1000", None, float("nan")],
            "node_budget",
        ),
        ("metrics", [[], (), ("Bogus",), ("ElementQuality", "Bogus"), "ElementQuality", None, [123]], "metrics"),
    ],
)
def test_mechanical_mesh_plan_validate_rejects_invalid_fields(
    field: str, bad_values: list[Any], keyword: str
) -> None:
    for bad in bad_values:
        with pytest.raises(ValueError) as exc_info:
            _plan(**{field: bad}).validate()
        assert keyword in str(exc_info.value), f"field={field} bad={bad!r}: {exc_info.value}"


def test_mechanical_mesh_plan_validate_checks_refinements() -> None:
    bad_refinement = RefinementPlan(kind="edge", size_mm=0.5, body_indices=(0,))
    with pytest.raises(ValueError) as exc_info:
        _plan(refinements=(bad_refinement,)).validate()
    assert "kind" in str(exc_info.value)
    with pytest.raises(ValueError) as exc_info:
        _plan(refinements=(_refinement_body(size_mm=-1.0),)).validate()
    assert "size_mm" in str(exc_info.value)


_TOKEN_RE = re.compile(r"@[A-Z0-9_]+@")


_INJECTED_NAMES = (
    "DOMAIN",
    "TEMPLATE_NAME",
    "GLOBAL_SIZE_MM",
    "GROWTH_RATE",
    "ELEMENT_ORDER",
    "CAPTURE_CURVATURE",
    "CURVATURE_NORMAL_ANGLE_DEG",
    "REFINEMENTS",
    "METRICS",
    "NODE_BUDGET",
)


def _top_level_assignments(script: str) -> dict[str, ast.expr]:
    """Parse only the injected header assignments (single-line Python literals).

    Parsing just the injected RHS expressions keeps the literal-form assertions
    independent from the rest of the Mechanical template body.
    """
    assignments: dict[str, ast.expr] = {}
    pattern = re.compile(r"^(" + "|".join(_INJECTED_NAMES) + r") = (.+)$", re.MULTILINE)
    for match in pattern.finditer(script):
        assignments[match.group(1)] = ast.parse(match.group(2), mode="eval").body
    return assignments


def test_render_mechanical_mesh_setup_ascii_and_placeholders_replaced() -> None:
    plan = _plan(refinements=(_refinement_body(), _refinement_face()))
    script = render_mechanical_mesh_setup(plan)
    assert isinstance(script, str)
    assert script.isascii()
    assert "@ROUND_DIR@" in script
    assert script.count("@ROUND_DIR@") == 1
    leftover = sorted({token for token in _TOKEN_RE.findall(script) if token != "@ROUND_DIR@"})
    assert leftover == []
    assert 'RD = os.path.normpath(r"@ROUND_DIR@")' in script


def test_render_mechanical_mesh_setup_injects_python_literals() -> None:
    plan = _plan(
        domain='struct "A" \\ test',
        template='Static Structural (v252) "mesh"',
        global_size_mm=1.25,
        growth_rate=1.4,
        element_order="linear",
        capture_curvature=False,
        curvature_normal_angle_deg=45.5,
        refinements=(
            RefinementPlan(kind="body", size_mm=0.5, behavior="soft", body_indices=(0, 2)),
            RefinementPlan(kind="face", size_mm=0.25, behavior="hard", face_ids=(10,)),
        ),
        metrics=("ElementQuality", "Skewness"),
        node_budget=123456,
    )
    script = render_mechanical_mesh_setup(plan)
    assert script.isascii()
    assignments = _top_level_assignments(script)
    expected_names = set(_INJECTED_NAMES)
    assert expected_names <= set(assignments)
    assert isinstance(assignments["DOMAIN"], ast.Constant) and isinstance(assignments["DOMAIN"].value, str)
    assert isinstance(assignments["TEMPLATE_NAME"], ast.Constant) and isinstance(assignments["TEMPLATE_NAME"].value, str)
    assert isinstance(assignments["GLOBAL_SIZE_MM"], ast.Constant) and isinstance(assignments["GLOBAL_SIZE_MM"].value, float)
    assert isinstance(assignments["GROWTH_RATE"], ast.Constant) and isinstance(assignments["GROWTH_RATE"].value, float)
    assert isinstance(assignments["ELEMENT_ORDER"], ast.Constant) and isinstance(assignments["ELEMENT_ORDER"].value, str)
    assert isinstance(assignments["CAPTURE_CURVATURE"], ast.Constant) and assignments["CAPTURE_CURVATURE"].value is False
    assert isinstance(assignments["CURVATURE_NORMAL_ANGLE_DEG"], ast.Constant) and isinstance(assignments["CURVATURE_NORMAL_ANGLE_DEG"].value, float)
    assert isinstance(assignments["REFINEMENTS"], ast.List)
    assert isinstance(assignments["METRICS"], ast.List)
    assert isinstance(assignments["NODE_BUDGET"], ast.Constant) and assignments["NODE_BUDGET"].value == 123456
    values = {name: ast.literal_eval(assignments[name]) for name in expected_names}
    assert values["DOMAIN"] == 'struct "A" \\ test'
    assert values["TEMPLATE_NAME"] == 'Static Structural (v252) "mesh"'
    assert values["GLOBAL_SIZE_MM"] == pytest.approx(1.25)
    assert values["GROWTH_RATE"] == pytest.approx(1.4)
    assert values["ELEMENT_ORDER"] == "linear"
    assert values["CAPTURE_CURVATURE"] is False
    assert values["CURVATURE_NORMAL_ANGLE_DEG"] == pytest.approx(45.5)
    assert values["REFINEMENTS"] == [
        {"kind": "body", "size_mm": 0.5, "behavior": "soft", "body_indices": [0, 2], "face_ids": []},
        {"kind": "face", "size_mm": 0.25, "behavior": "hard", "body_indices": [], "face_ids": [10]},
    ]
    assert values["METRICS"] == ["ElementQuality", "Skewness"]
    assert values["NODE_BUDGET"] == 123456
    json.dumps(values)


def test_render_mechanical_mesh_setup_escapes_non_ascii_string_values() -> None:
    plan = _plan(domain="结构网格", template="热 模板", element_order="program_controlled", capture_curvature=True)
    script = render_mechanical_mesh_setup(plan)
    assert script.isascii()
    assignments = _top_level_assignments(script)
    values = {
        name: ast.literal_eval(assignments[name])
        for name in ("DOMAIN", "TEMPLATE_NAME", "CAPTURE_CURVATURE", "ELEMENT_ORDER")
    }
    assert values == {
        "DOMAIN": "结构网格",
        "TEMPLATE_NAME": "热 模板",
        "ELEMENT_ORDER": "program_controlled",
        "CAPTURE_CURVATURE": True,
    }


@pytest.mark.parametrize("capture", [True, False])
def test_render_mechanical_mesh_setup_capture_curvature_literal_matches_bool(capture: bool) -> None:
    script = render_mechanical_mesh_setup(_plan(capture_curvature=capture))
    assignments = _top_level_assignments(script)
    assert isinstance(assignments["CAPTURE_CURVATURE"], ast.Constant)
    assert assignments["CAPTURE_CURVATURE"].value is capture
    expected_line = "CAPTURE_CURVATURE = " + ("True" if capture else "False")
    assert expected_line in script


def test_render_mechanical_mesh_setup_validates_plan_before_rendering() -> None:
    with pytest.raises(ValueError) as exc_info:
        render_mechanical_mesh_setup(_plan(growth_rate=0.5))
    assert "growth_rate" in str(exc_info.value)


def test_render_mechanical_mesh_setup_is_parseable_python_syntax() -> None:
    """Generated script must be parseable Python syntax (regression for ``MeshMetricType.None``)."""
    script = render_mechanical_mesh_setup(_plan(refinements=(_refinement_body(), _refinement_face())))
    ast.parse(script)


def test_render_mechanical_mesh_setup_no_obvious_python3_only_syntax() -> None:
    script = render_mechanical_mesh_setup(_plan(refinements=(_refinement_body(), _refinement_face())))
    assert not re.search(r"(?m)^\s*f[\"']", script)
    assert "nonlocal " not in script
    assert "yield from" not in script
    assert "async " not in script
    # PEP 3110 ``except Exception as exc`` is valid in IronPython 2.7.
    assert "except Exception as exc:" in script
    assert "print(" not in script


def test_render_mechanical_mesh_setup_control_application_order() -> None:
    script = render_mechanical_mesh_setup(_plan())
    idx_curvature = script.index("mesh.CaptureCurvature = bool(CAPTURE_CURVATURE)")
    idx_size = script.index('mesh.ElementSize = Quantity(float(GLOBAL_SIZE_MM), "mm")')
    idx_generate = script.index("mesh.GenerateMesh()")
    assert idx_curvature < idx_size < idx_generate


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0.002 [m]", 2.0),
        ("1.5 [mm]", 1.5),
        ("2.5[mm]", 2.5),
        (" 3.0 [cm] ", 30.0),
        ("1000 [um]", 1.0),
        ("2 [micron]", 0.002),
        ("1000 [µm]", 1.0),
        ("2 [μm]", 0.002),
        ("1 [mil]", 0.0254),
        ("1 [yd]", 914.4),
        ("1 [in]", 25.4),
        ("2 [ft]", 609.6),
        ("-2 [mm]", -2.0),
        ("1e-3 [m]", 1.0),
        ("1.5E2 [mm]", 150.0),
        ("0 [mm]", 0.0),
        ("+0.5 [m]", 500.0),
        ("1 [MM]", 1.0),
        ("1 [M]", 1000.0),
        ("1.5[mm]", 1.5),
    ],
)
def test_parse_mechanical_length_mm_valid(raw: str, expected: float) -> None:
    parsed = parse_mechanical_length_mm(raw)
    assert parsed is not None
    assert parsed == pytest.approx(expected)


@pytest.mark.parametrize(
    "raw",
    [
        "1 [kg]",
        "1 [s]",
        "1 [m/s]",
        "1 [mm] extra",
        "abc [mm]",
        "[mm]",
        "",
        "   ",
        "nan [mm]",
        "inf [mm]",
        "1.2.3 [mm]",
        "1 [micrometer]",
        "0x10 [mm]",
        "1 [mm",
        "1 mm]",
        # Missing units and ambiguous comma decimals fail closed (P1-10).
        "1.25",
        "0.002",
        "1,5 [mm]",
        "1,234 [mm]",
        "1,234",
        None,
        1.5,
        0.002,
        True,
        False,
        ["1 [mm]"],
        {"value": 1.0},
    ],
)
def test_parse_mechanical_length_mm_invalid_returns_none(raw: Any) -> None:
    assert parse_mechanical_length_mm(raw) is None


def _controlled_plan() -> MechanicalMeshPlan:
    return _plan(
        body_names=("Body0", "Body1", "Body2"),
        refinements=(
            RefinementPlan(kind="body", size_mm=0.5, behavior="soft", body_indices=(0, 2)),
            RefinementPlan(kind="face", size_mm=0.25, behavior="hard", face_ids=(10, 11)),
        ),
    )


_ORDER_DISPLAY = {"quadratic": "Quadratic", "linear": "Linear", "program_controlled": "ProgramControlled"}
_SIZING_NAME = {"body": "Body Sizing", "face": "Face Sizing"}


def _good_mechanical_result(plan: MechanicalMeshPlan | None = None) -> dict[str, Any]:
    """Synthetic result shaped like the script's post-mesh readback.

    Body ``selected_entity_ids`` / ``location_ids`` use the planned body
    indices here for readability; the generated script emits live ANSYS
    geometry body IDs instead (covered by the dedicated regression test below).
    """
    plan = plan or _controlled_plan()
    order_display = _ORDER_DISPLAY[plan.element_order]
    body_names = list(plan.body_names)
    if not body_names:
        max_index = max(
            (bi for refinement in plan.refinements for bi in refinement.body_indices),
            default=-1,
        )
        body_names = [f"Body{index}" for index in range(max_index + 1)]
    controls: list[dict[str, Any]] = []
    for refinement in plan.refinements:
        if refinement.kind == "body":
            ids = list(refinement.body_indices)
        else:
            ids = list(refinement.face_ids)
        readback = {
            "name": _SIZING_NAME[refinement.kind],
            "type": "ElementSize",
            "element_size": f"{refinement.size_mm} [mm]",
            "behavior": refinement.behavior.capitalize(),
            "suppressed": "False",
            "location_ids": list(ids),
        }
        controls.append(
            {
                "kind": refinement.kind,
                "intended_size_mm": refinement.size_mm,
                "intended_behavior": refinement.behavior,
                "selected_entity_ids": list(ids),
                "body_names": (
                    [body_names[bi] for bi in refinement.body_indices]
                    if refinement.kind == "body"
                    else []
                ),
                "readback_before_mesh": copy.deepcopy(readback),
                "readback": readback,
            }
        )
    return {
        "body_names": body_names,
        "applied_global": {
            "element_size": f"{plan.global_size_mm} [mm]",
            "element_order": order_display,
            "use_adaptive_sizing": "False",
            "capture_curvature": str(bool(plan.capture_curvature)),
            "curvature_normal_angle": f"{plan.curvature_normal_angle_deg} [deg]",
            "growth_rate": str(plan.growth_rate),
            "smoothing": "Medium",
        },
        "mesh": {
            "nodes": "1000 [nodes]",
            "elements": "500 [elements]",
            "element_order": order_display,
            "element_size": f"{plan.global_size_mm} [mm]",
        },
        "controls": controls,
    }


def test_applied_control_checks_require_adaptive_sizing_off() -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    checks = applied_control_checks(plan, result)
    assert checks["use_adaptive_sizing_ok"] is True
    result["applied_global"]["use_adaptive_sizing"] = "True"
    checks = applied_control_checks(plan, result)
    assert checks["use_adaptive_sizing_ok"] is False
    assert checks["readback_use_adaptive_sizing"] == "True"
    assert checks["all_ok"] is False
    del result["applied_global"]["use_adaptive_sizing"]
    checks = applied_control_checks(plan, result)
    assert checks["use_adaptive_sizing_ok"] is False
    assert checks["all_ok"] is False


def test_applied_control_checks_all_ok_for_synthetic_readback() -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    checks = applied_control_checks(plan, result)
    assert checks["all_ok"] is True
    for key in (
        "global_size_ok",
        "element_order_ok",
        "capture_curvature_ok",
        "curvature_angle_ok",
        "growth_rate_ok",
        "refinements_ok",
    ):
        assert checks[key] is True, key
    assert checks["requested_global_size_mm"] == pytest.approx(2.0)
    assert checks["readback_global_size_mm"] == pytest.approx(2.0)
    assert checks["requested_element_order"] == "quadratic"
    assert checks["readback_element_order"] == "Quadratic"
    assert checks["readback_mesh_element_order"] == "Quadratic"
    assert checks["requested_capture_curvature"] is True
    assert checks["readback_capture_curvature"] == "True"
    assert checks["requested_curvature_normal_angle_deg"] == pytest.approx(30.0)
    assert checks["readback_curvature_normal_angle_deg"] == pytest.approx(30.0)
    assert checks["requested_growth_rate"] == pytest.approx(1.3)
    assert checks["readback_growth_rate"] == pytest.approx(1.3)
    details = checks["refinement_details"]
    assert [d["kind"] for d in details] == ["body", "face"]
    expected_detail_keys = {
        "kind",
        "kind_and_selection_ok",
        "body_names_ok",
        "expected_body_names",
        "selected_body_names",
        "requested_size_mm",
        "readback_size_mm",
        "size_ok",
        "requested_behavior",
        "readback_behavior",
        "behavior_ok",
        "readback_name",
        "name_ok",
        "readback_type",
        "type_ok",
        "readback_suppressed",
        "suppressed_ok",
        "selected_entity_ids",
        "readback_location_ids",
        "readback_before_mesh_location_ids",
        "location_fallback_used",
        "location_ok",
        "ok",
    }
    for detail in details:
        assert set(detail) == expected_detail_keys
        for flag in (
            "ok",
            "kind_and_selection_ok",
            "body_names_ok",
            "size_ok",
            "behavior_ok",
            "name_ok",
            "type_ok",
            "suppressed_ok",
            "location_ok",
        ):
            assert detail[flag] is True, (detail["kind"], flag)
        assert detail["readback_size_mm"] == pytest.approx(detail["requested_size_mm"])
        assert detail["readback_type"] == "ElementSize"
        assert detail["readback_suppressed"] == "False"
    assert details[0]["requested_size_mm"] == pytest.approx(0.5)
    assert details[0]["requested_behavior"] == "soft"
    assert details[0]["readback_behavior"] == "Soft"
    assert details[0]["readback_name"] == "Body Sizing"
    assert details[0]["selected_entity_ids"] == [0, 2]
    assert details[0]["selected_body_names"] == ["Body0", "Body2"]
    assert details[0]["expected_body_names"] == ["Body0", "Body2"]
    assert details[0]["readback_location_ids"] == [0, 2]
    assert details[1]["requested_size_mm"] == pytest.approx(0.25)
    assert details[1]["requested_behavior"] == "hard"
    assert details[1]["readback_behavior"] == "Hard"
    assert details[1]["readback_name"] == "Face Sizing"
    assert details[1]["selected_entity_ids"] == [10, 11]
    assert details[1]["readback_location_ids"] == [10, 11]
    json.dumps(checks)


def test_applied_control_checks_all_ok_without_refinements() -> None:
    plan = _plan(refinements=())
    checks = applied_control_checks(plan, _good_mechanical_result(plan))
    assert checks["all_ok"] is True
    assert checks["refinements_ok"] is True
    assert checks["refinement_details"] == []


def test_applied_control_checks_parses_units_and_uses_relative_tolerance() -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["applied_global"]["element_size"] = "0.002 [m]"
    result["controls"][0]["readback"]["element_size"] = "0.0005 [m]"
    result["controls"][1]["readback"]["element_size"] = "0.25 [mm]"
    checks = applied_control_checks(plan, result)
    assert checks["all_ok"] is True
    assert checks["readback_global_size_mm"] == pytest.approx(2.0)
    assert checks["refinement_details"][0]["readback_size_mm"] == pytest.approx(0.5)

    within = copy.deepcopy(_good_mechanical_result(plan))
    within["applied_global"]["element_size"] = "2.00015 [mm]"
    assert applied_control_checks(plan, within)["global_size_ok"] is True

    outside = copy.deepcopy(_good_mechanical_result(plan))
    outside["applied_global"]["element_size"] = "2.001 [mm]"
    outside_checks = applied_control_checks(plan, outside)
    assert outside_checks["global_size_ok"] is False
    assert outside_checks["all_ok"] is False


@pytest.mark.parametrize("bad_readback", ["2.1 [mm]", "0.0021 [m]", "", None, "bad [mm]", "2.1 [kg]"])
def test_applied_control_checks_global_size_mismatch_fails(bad_readback: Any) -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["applied_global"]["element_size"] = bad_readback
    checks = applied_control_checks(plan, result)
    assert checks["global_size_ok"] is False
    assert checks["all_ok"] is False
    for key in ("element_order_ok", "capture_curvature_ok", "curvature_angle_ok", "growth_rate_ok", "refinements_ok"):
        assert checks[key] is True, key
    if bad_readback in ("2.1 [mm]", "0.0021 [m]"):
        expected = 2.1
        assert checks["readback_global_size_mm"] == pytest.approx(expected)
    else:
        assert checks["readback_global_size_mm"] is None


@pytest.mark.parametrize(
    "plan_order,bad_readback",
    [
        ("quadratic", "Linear"),
        ("quadratic", "ProgramControlled"),
        ("quadratic", ""),
        ("quadratic", None),
        ("linear", "Quadratic"),
        ("program_controlled", "Linear"),
    ],
)
def test_applied_control_checks_element_order_mismatch_fails(plan_order: str, bad_readback: Any) -> None:
    plan = _plan(element_order=plan_order, refinements=())
    result = _good_mechanical_result(plan)
    result["applied_global"]["element_order"] = bad_readback
    checks = applied_control_checks(plan, result)
    assert checks["element_order_ok"] is False
    assert checks["all_ok"] is False
    for key in ("global_size_ok", "capture_curvature_ok", "curvature_angle_ok", "growth_rate_ok", "refinements_ok"):
        assert checks[key] is True, key
    assert checks["readback_element_order"] == str(bad_readback if bad_readback is not None else "None").strip()


@pytest.mark.parametrize(
    "plan_order,readback,mesh_order,expected_ok",
    [
        ("quadratic", "Quadratic", "Quadratic", True),
        ("linear", "Linear", "Linear", True),
        ("program_controlled", "ProgramControlled", "ProgramControlled", True),
        ("program_controlled", "ProgramControlled", "Quadratic", True),
        ("program_controlled", "ProgramControlled", "Linear", True),
        ("quadratic", "Quadratic", "Linear", False),
        ("quadratic", "Quadratic", "", False),
        ("quadratic", "Quadratic", None, False),
        ("linear", "Linear", "Quadratic", False),
        ("linear", "Linear", "ProgramControlled", False),
        ("program_controlled", "ProgramControlled", "ProgramControlledX", False),
        ("program_controlled", "ProgramControlled", "", False),
        ("program_controlled", "Linear", "Linear", False),
    ],
)
def test_applied_control_checks_element_order_checks_before_and_after_generate_mesh(
    plan_order: str, readback: str, mesh_order: Any, expected_ok: bool
) -> None:
    plan = _plan(element_order=plan_order, refinements=())
    result = _good_mechanical_result(plan)
    result["applied_global"]["element_order"] = readback
    result["mesh"]["element_order"] = mesh_order
    checks = applied_control_checks(plan, result)
    assert checks["element_order_ok"] is expected_ok
    assert checks["all_ok"] is expected_ok
    assert checks["readback_element_order"] == readback
    assert checks["readback_mesh_element_order"] == str(mesh_order if mesh_order is not None else "None").strip()


@pytest.mark.parametrize("missing_mesh_variant", ["missing", None, "bad", []])
def test_applied_control_checks_missing_or_invalid_mesh_readback_fails_order(
    missing_mesh_variant: Any,
) -> None:
    plan = _plan(refinements=())
    result = _good_mechanical_result(plan)
    if missing_mesh_variant == "missing":
        del result["mesh"]
    else:
        result["mesh"] = missing_mesh_variant
    checks = applied_control_checks(plan, result)
    assert checks["element_order_ok"] is False
    assert checks["readback_mesh_element_order"] == ""
    assert checks["all_ok"] is False


@pytest.mark.parametrize("plan_capture,wrong_readback", [(True, "False"), (False, "True")])
def test_applied_control_checks_capture_curvature_mismatch_fails(
    plan_capture: bool, wrong_readback: str
) -> None:
    plan = _plan(capture_curvature=plan_capture, refinements=())
    result = _good_mechanical_result(plan)
    result["applied_global"]["capture_curvature"] = wrong_readback
    checks = applied_control_checks(plan, result)
    assert checks["capture_curvature_ok"] is False
    assert checks["all_ok"] is False
    assert checks["global_size_ok"] is True
    assert checks["element_order_ok"] is True
    assert checks["curvature_angle_ok"] is True
    assert checks["growth_rate_ok"] is True
    assert checks["refinements_ok"] is True
    assert checks["readback_capture_curvature"] == wrong_readback


@pytest.mark.parametrize("plan_capture", [True, False])
def test_applied_control_checks_capture_curvature_matches_bool_string(plan_capture: bool) -> None:
    plan = _plan(capture_curvature=plan_capture, refinements=())
    checks = applied_control_checks(plan, _good_mechanical_result(plan))
    assert checks["capture_curvature_ok"] is True
    assert checks["all_ok"] is True
    if plan_capture:
        assert checks["readback_curvature_normal_angle_deg"] == pytest.approx(30.0)
    else:
        assert checks["readback_curvature_normal_angle_deg"] is None


@pytest.mark.parametrize("bad_angle", ["15 [deg]", "29 [deg]", "", None, "abc", True])
def test_applied_control_checks_curvature_angle_mismatch_fails(bad_angle: Any) -> None:
    plan = _plan(refinements=())
    result = _good_mechanical_result(plan)
    result["applied_global"]["curvature_normal_angle"] = bad_angle
    checks = applied_control_checks(plan, result)
    assert checks["curvature_angle_ok"] is False
    assert checks["all_ok"] is False
    assert checks["global_size_ok"] is True
    assert checks["element_order_ok"] is True
    assert checks["capture_curvature_ok"] is True
    assert checks["growth_rate_ok"] is True
    assert checks["refinements_ok"] is True
    if bad_angle is not True and bad_angle not in ("", None, "abc"):
        assert checks["readback_curvature_normal_angle_deg"] == pytest.approx(float(str(bad_angle).split()[0]))
    else:
        assert checks["readback_curvature_normal_angle_deg"] is None


def test_applied_control_checks_capture_curvature_false_ignores_angle_readback() -> None:
    plan = _plan(capture_curvature=False, refinements=())
    result = _good_mechanical_result(plan)
    result["applied_global"]["curvature_normal_angle"] = None
    checks = applied_control_checks(plan, result)
    assert checks["curvature_angle_ok"] is True
    assert checks["all_ok"] is True
    assert checks["readback_curvature_normal_angle_deg"] is None


@pytest.mark.parametrize("bad_growth", ["1.4", "0", "", None, "abc", True, float("nan")])
def test_applied_control_checks_growth_rate_mismatch_fails(bad_growth: Any) -> None:
    plan = _plan(refinements=())
    result = _good_mechanical_result(plan)
    result["applied_global"]["growth_rate"] = bad_growth
    checks = applied_control_checks(plan, result)
    assert checks["growth_rate_ok"] is False
    assert checks["all_ok"] is False
    assert checks["global_size_ok"] is True
    assert checks["element_order_ok"] is True
    assert checks["capture_curvature_ok"] is True
    assert checks["curvature_angle_ok"] is True
    assert checks["refinements_ok"] is True


def test_applied_control_checks_growth_rate_and_angle_tolerance() -> None:
    plan = _plan(refinements=())
    result = _good_mechanical_result(plan)
    result["applied_global"]["growth_rate"] = "1.3001"
    result["applied_global"]["curvature_normal_angle"] = "30.0005 [deg]"
    checks = applied_control_checks(plan, result)
    assert checks["growth_rate_ok"] is True
    assert checks["curvature_angle_ok"] is True
    assert checks["all_ok"] is True


def test_applied_control_checks_missing_or_bad_applied_global_fails_global_checks() -> None:
    plan = _plan(refinements=())
    for result in ({}, {"applied_global": None, "controls": []}, {"applied_global": "bad", "controls": []}):
        checks = applied_control_checks(plan, result)
        assert checks["global_size_ok"] is False
        assert checks["element_order_ok"] is False
        assert checks["capture_curvature_ok"] is False
        assert checks["curvature_angle_ok"] is False
        assert checks["growth_rate_ok"] is False
        assert checks["readback_global_size_mm"] is None
        assert checks["readback_element_order"] == ""
        assert checks["readback_mesh_element_order"] == ""
        assert checks["readback_capture_curvature"] is None
        assert checks["readback_curvature_normal_angle_deg"] is None
        assert checks["readback_growth_rate"] is None
        assert checks["refinements_ok"] is True
        assert checks["all_ok"] is False


@pytest.mark.parametrize(
    "controls_variant",
    [
        lambda result: result["controls"].pop(),
        lambda result: result["controls"].append(copy.deepcopy(result["controls"][0])),
    ],
    ids=["too_few_controls", "too_many_controls"],
)
def test_applied_control_checks_refinement_count_mismatch_fails(controls_variant: Callable[[dict[str, Any]], Any]) -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    controls_variant(result)
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False
    assert checks["refinement_details"] == []
    assert checks["global_size_ok"] is True
    assert checks["element_order_ok"] is True
    assert checks["capture_curvature_ok"] is True
    assert checks["curvature_angle_ok"] is True
    assert checks["growth_rate_ok"] is True


@pytest.mark.parametrize("controls", [None, "bad", 5, {}])
def test_applied_control_checks_missing_or_nonlist_controls_fails(controls: Any) -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    result["controls"] = controls
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False
    assert checks["refinement_details"] == []


def test_applied_control_checks_missing_controls_key_with_expected_refinements_fails() -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    del result["controls"]
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False


@pytest.mark.parametrize("bad_size", ["0.6 [mm]", "0.0006 [m]", "", None, "bad [mm]", "0.6 [kg]"])
def test_applied_control_checks_refinement_size_mismatch_fails(bad_size: Any) -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["controls"][0]["readback"]["element_size"] = bad_size
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False
    detail0 = checks["refinement_details"][0]
    assert detail0["ok"] is False
    assert detail0["size_ok"] is False
    assert detail0["kind_and_selection_ok"] is True
    assert detail0["behavior_ok"] is True
    assert detail0["name_ok"] is True
    assert detail0["type_ok"] is True
    assert detail0["suppressed_ok"] is True
    assert detail0["location_ok"] is True
    assert detail0["requested_size_mm"] == pytest.approx(0.5)
    assert checks["refinement_details"][1]["ok"] is True
    if bad_size in ("0.6 [mm]", "0.0006 [m]"):
        assert detail0["readback_size_mm"] == pytest.approx(0.6)
    else:
        assert detail0["readback_size_mm"] is None


@pytest.mark.parametrize("bad_behavior", ["Hard", "hard", "", None, "softy"])
def test_applied_control_checks_refinement_behavior_mismatch_fails(bad_behavior: Any) -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["controls"][0]["readback"]["behavior"] = bad_behavior
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False
    detail = checks["refinement_details"][0]
    assert detail["ok"] is False
    assert detail["behavior_ok"] is False
    assert detail["size_ok"] is True
    assert detail["requested_behavior"] == "soft"
    assert detail["readback_behavior"] == bad_behavior
    assert checks["refinement_details"][1]["ok"] is True


def test_applied_control_checks_accepts_case_variant_behavior_readback() -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["controls"][0]["readback"]["behavior"] = "soft"
    result["controls"][1]["readback"]["behavior"] = "HARD"
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is True
    assert checks["all_ok"] is True


@pytest.mark.parametrize(
    "field,bad,flag",
    [
        ("name", "Sizing", "name_ok"),
        ("name", "Body Sizing X", "name_ok"),
        ("name", "", "name_ok"),
        ("name", None, "name_ok"),
        ("type", "Sizing", "type_ok"),
        ("type", "Element Size", "type_ok"),
        ("type", "", "type_ok"),
        ("type", None, "type_ok"),
        ("suppressed", "True", "suppressed_ok"),
        ("suppressed", "0", "suppressed_ok"),
        ("suppressed", "", "suppressed_ok"),
        ("suppressed", None, "suppressed_ok"),
    ],
)
def test_applied_control_checks_refinement_name_type_suppressed_mismatch_fails(
    field: str, bad: Any, flag: str
) -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["controls"][0]["readback"][field] = bad
    checks = applied_control_checks(plan, result)
    detail0 = checks["refinement_details"][0]
    assert detail0["ok"] is False
    assert detail0[flag] is False
    assert detail0["kind_and_selection_ok"] is True
    assert detail0["size_ok"] is True
    assert detail0["behavior_ok"] is True
    assert detail0["location_ok"] is True
    assert checks["refinement_details"][1]["ok"] is True
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False


@pytest.mark.parametrize(
    "mutator",
    [
        lambda rb: rb.__setitem__("location_ids", [0, 3]),
        lambda rb: rb.__setitem__("location_ids", [0]),
        lambda rb: rb.__setitem__("location_ids", [0, 2, 5]),
        lambda rb: rb.__setitem__("location_ids", None),
        lambda rb: rb.__setitem__("location_ids", [True, False]),
        lambda rb: rb.pop("location_ids"),
        lambda rb: rb.__setitem__("location_ids_error", "repr"),
        lambda rb: (rb.pop("location_ids", None), rb.__setitem__("location_ids_error", "repr")),
    ],
    ids=[
        "wrong_last_id",
        "too_few_ids",
        "too_many_ids",
        "none_ids",
        "bool_ids",
        "missing_ids",
        "error_key_with_matching_ids",
        "error_key_without_ids",
    ],
)
def test_applied_control_checks_refinement_location_mismatch_fails(
    mutator: Callable[[dict[str, Any]], Any]
) -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    mutator(result["controls"][0]["readback"])
    checks = applied_control_checks(plan, result)
    detail0 = checks["refinement_details"][0]
    assert detail0["location_ok"] is False
    assert detail0["ok"] is False
    assert detail0["size_ok"] is True
    assert detail0["behavior_ok"] is True
    assert checks["refinement_details"][1]["ok"] is True
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False


def test_applied_control_checks_location_id_order_is_ignored() -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["controls"][0]["readback"]["location_ids"] = [2, 0]
    checks = applied_control_checks(plan, result)
    assert checks["refinement_details"][0]["location_ok"] is True
    assert checks["all_ok"] is True


@pytest.mark.parametrize("bad_readback", [None, "bad", [], 5, _MISSING])
def test_applied_control_checks_missing_or_nonmapping_refinement_readback_fails(bad_readback: Any) -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    if bad_readback is _MISSING:
        result["controls"][0].pop("readback", None)
    else:
        result["controls"][0]["readback"] = bad_readback
    checks = applied_control_checks(plan, result)
    detail0 = checks["refinement_details"][0]
    assert detail0["ok"] is False
    for flag in ("size_ok", "behavior_ok", "name_ok", "type_ok", "suppressed_ok", "location_ok"):
        assert detail0[flag] is False, flag
    assert detail0["readback_size_mm"] is None
    assert checks["refinement_details"][1]["ok"] is True
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False


@pytest.mark.parametrize("bad_observed", [None, "bad", [], 5])
def test_applied_control_checks_nonmapping_observed_control_fails(bad_observed: Any) -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    result["controls"][0] = bad_observed
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False
    details = checks["refinement_details"]
    assert len(details) == 2
    assert details[0] == {
        "kind": "body",
        "ok": False,
        "detail": "observed control is not a mapping",
    }
    assert details[1]["ok"] is True


@pytest.mark.parametrize(
    "controls_mutator",
    [
        lambda controls: controls[0].__setitem__("selected_entity_ids", [0]),
        lambda controls: controls[1].__setitem__("selected_entity_ids", [10]),
        lambda controls: controls[0].__setitem__("selected_entity_ids", "not-a-list"),
        lambda controls: controls[1].__setitem__("selected_entity_ids", None),
        lambda controls: controls[1].__setitem__("selected_entity_ids", [10, 11, 12]),
    ],
    ids=[
        "body_too_few_ids",
        "face_too_few_ids",
        "body_not_list",
        "face_none",
        "face_too_many_ids",
    ],
)
def test_applied_control_checks_selected_id_count_or_type_mismatch_fails(
    controls_mutator: Callable[[list[dict[str, Any]]], Any]
) -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    controls_mutator(result["controls"])
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False
    failed_details = [d for d in checks["refinement_details"] if not d.get("ok")]
    assert len(failed_details) == 1
    assert failed_details[0]["kind_and_selection_ok"] is False


def test_applied_control_checks_selected_ids_not_a_list_are_reported_as_empty() -> None:
    plan = _controlled_plan()
    result = copy.deepcopy(_good_mechanical_result(plan))
    result["controls"][0]["selected_entity_ids"] = "not-a-list"
    checks = applied_control_checks(plan, result)
    detail0 = checks["refinement_details"][0]
    assert detail0["kind_and_selection_ok"] is False
    assert detail0["selected_entity_ids"] == []
    assert detail0["ok"] is False


def test_applied_control_checks_face_selected_ids_content_mismatch_fails() -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    result["controls"][1]["selected_entity_ids"] = [99, 98]
    result["controls"][1]["readback"]["location_ids"] = [99, 98]
    checks = applied_control_checks(plan, result)
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False
    detail1 = checks["refinement_details"][1]
    assert detail1["kind_and_selection_ok"] is False
    assert detail1["location_ok"] is False
    assert detail1["ok"] is False


def test_applied_control_checks_observed_kind_mismatch_fails() -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    result["controls"][1]["kind"] = "body"
    checks = applied_control_checks(plan, result)
    detail1 = checks["refinement_details"][1]
    assert detail1["kind_and_selection_ok"] is False
    assert detail1["ok"] is False
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False


def test_applied_control_checks_body_refinement_accepts_geometry_ids_from_script() -> None:
    """The script records live geometry body IDs for body sizing; these need not
    equal the 0-based body indices, but selected and location readbacks must
    still agree with each other and have the planned count."""
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    result["controls"][0]["selected_entity_ids"] = [501, 502]
    result["controls"][0]["readback"]["location_ids"] = [501, 502]
    checks = applied_control_checks(plan, result)
    assert checks["refinement_details"][0]["kind_and_selection_ok"] is True
    assert checks["refinement_details"][0]["location_ok"] is True
    assert checks["refinement_details"][0]["ok"] is True
    assert checks["all_ok"] is True


def test_applied_control_checks_body_refinement_rejects_inventory_order_mismatch() -> None:
    """P1-3: body_names must match the inventory order; a reordered Mechanical
    geometry list must fail closed instead of silently sizing the wrong body."""
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    result["body_names"] = ["Body2", "Body1", "Body0"]
    checks = applied_control_checks(plan, result)
    detail0 = checks["refinement_details"][0]
    assert detail0["body_names_ok"] is False
    assert detail0["ok"] is False
    assert checks["refinements_ok"] is False
    assert checks["all_ok"] is False


@pytest.mark.parametrize(
    "bad_selected_names",
    [
        ["Body0", "Body1"],
        ["Body2", "Body0"],
        None,
        "Body0",
        ["Body0", ""],
    ],
)
def test_applied_control_checks_body_refinement_rejects_selected_body_name_mismatch(
    bad_selected_names: Any,
) -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    result["controls"][0]["body_names"] = bad_selected_names
    checks = applied_control_checks(plan, result)
    detail0 = checks["refinement_details"][0]
    assert detail0["body_names_ok"] is False
    assert detail0["ok"] is False
    assert checks["all_ok"] is False


@pytest.mark.parametrize("missing_where", ["result", "control"])
def test_applied_control_checks_body_refinement_missing_body_names_fails_closed(
    missing_where: str,
) -> None:
    plan = _controlled_plan()
    result = _good_mechanical_result(plan)
    if missing_where == "result":
        del result["body_names"]
    else:
        result["controls"][0].pop("body_names", None)
    checks = applied_control_checks(plan, result)
    detail0 = checks["refinement_details"][0]
    assert detail0["body_names_ok"] is False
    assert detail0["ok"] is False
    assert checks["all_ok"] is False


@pytest.mark.parametrize(
    "mesh,expected_nodes,expected_elements",
    [
        ({"nodes": "1234 [nodes]", "elements": "5678 [elements]"}, 1234, 5678),
        ({"nodes": " 1234 ", "elements": " 5678 "}, 1234, 5678),
        ({"nodes": "1234", "elements": "5678"}, 1234, 5678),
        ({"nodes": 1234, "elements": 5678}, 1234, 5678),
        ({"nodes": 1234.0, "elements": 5678.0}, 1234, 5678),
        ({"nodes": 0, "elements": 0}, 0, 0),
        ({"nodes": "0 [nodes]", "elements": "0 [elements]"}, 0, 0),
        ({"nodes": "abc [nodes]", "elements": "5678"}, None, 5678),
        ({"nodes": "", "elements": "5678"}, None, 5678),
        ({"nodes": "12.5 [nodes]", "elements": "5678"}, None, 5678),
        ({"nodes": 12.5, "elements": "5678"}, None, 5678),
        ({"nodes": None, "elements": "5678"}, None, 5678),
        ({"nodes": True, "elements": "5678"}, None, 5678),
        ({"nodes": False, "elements": "5678"}, None, 5678),
        ("not-a-mapping", None, None),
    ],
)
def test_normalized_mesh_stats_parses_counts(mesh: Any, expected_nodes: Any, expected_elements: Any) -> None:
    stats = normalized_mesh_stats({"mesh": mesh})
    assert set(stats) == {
        "nodes",
        "elements",
        "element_order",
        "element_size",
        "solid_elements",
        "shell_elements",
    }
    assert stats["nodes"] == expected_nodes
    assert stats["elements"] == expected_elements
    assert stats["element_order"] is None
    assert stats["element_size"] is None
    assert stats["solid_elements"] is None
    assert stats["shell_elements"] is None


def test_normalized_mesh_stats_preserves_simple_fields_and_ignores_extras() -> None:
    result = {
        "mesh": {
            "nodes": "1234 [nodes]",
            "elements": "5678 [elements]",
            "element_order": "Quadratic",
            "element_size": "2 [mm]",
            "solid_elements": "5000 [elements]",
            "shell_elements": "0",
            "solid_nodes": "6000",
            "body_count": 2,
        }
    }
    stats = normalized_mesh_stats(result)
    assert stats == {
        "nodes": 1234,
        "elements": 5678,
        "element_order": "Quadratic",
        "element_size": "2 [mm]",
        "solid_elements": "5000 [elements]",
        "shell_elements": "0",
    }


@pytest.mark.parametrize("result", [{}, {"mesh": None}, {"mesh": []}, {"mesh": "bad"}, {"mesh": {}}])
def test_normalized_mesh_stats_handles_missing_or_invalid_mesh(result: dict[str, Any]) -> None:
    stats = normalized_mesh_stats(result)
    assert stats == {
        "nodes": None,
        "elements": None,
        "element_order": None,
        "element_size": None,
        "solid_elements": None,
        "shell_elements": None,
    }


# ===========================================================================
# P2 regression tests (2026-12-25 review cleanup)
# ===========================================================================


def test_scale_sizes_for_level_mapping_rejects_invalid_value_with_key() -> None:
    with pytest.raises(ValueError) as exc_info:
        scale_sizes_for_level(4.0, {"face": 0.0}, level="coarse", refinement_factor=1.4)
    assert "face" in str(exc_info.value)
    assert "refinement_sizes_mm" in str(exc_info.value)


@pytest.mark.parametrize("raw", ["0,98", "1,5", "1,234"])
def test_parse_metric_value_rejects_comma_decimals_fail_closed(raw: str) -> None:
    assert parse_metric_value(raw) is None


@pytest.mark.parametrize("key", ["model_sha256", "source_model_sha256"])
def test_check_inventory_model_binding_normalizes_provided_hash(key: str) -> None:
    result = check_inventory_model_binding({key: _HASH_A}, f"  {_HASH_A.upper()}  ")
    assert result["bound"] is True
    assert result["verified"] is True
    assert result["model_sha256"] == _HASH_A
    legacy = check_inventory_model_binding({"bodies": []}, f"\t{_HASH_A.upper()}\n")
    assert legacy["model_sha256"] == _HASH_A
    with pytest.raises(ValueError, match="model_sha256"):
        check_inventory_model_binding({key: _HASH_A}, "   ")


def test_summarize_bbox_limitation_annotation() -> None:
    from cae_auto.meshing.common.geometry import BBOX_LIMITATION_NOTE

    d = summarize_inventory(_inventory(_body("Beam"))).to_dict()
    assert d["bbox_source"] == "topology_vertices_raw"
    assert d["bbox_limitation"] == BBOX_LIMITATION_NOTE
    assert "vertices_raw" in d["bbox_limitation"]
    assert "极值点" in d["bbox_limitation"]


def test_defaults_gate_validation_reuses_shared_quality_validator(
    monkeypatch: pytest.MonkeyPatch, raw_defaults: dict[str, Any]
) -> None:
    from cae_auto.meshing.common import defaults as defaults_module
    from cae_auto.meshing.common import quality as quality_module

    calls: list[str] = []
    real = quality_module.validate_quality_gates

    def spy(gates: Any, *, label: str = "quality_gates") -> dict[str, Any]:
        calls.append(label)
        return real(gates, label=label)

    monkeypatch.setattr(defaults_module, "validate_quality_gates", spy)
    validated = defaults_module._validate_gates(
        raw_defaults["structural"]["quality_gates"], "structural.quality_gates"
    )
    assert calls == ["structural.quality_gates"]
    assert set(validated) == set(GATE_KEYS)
    with pytest.raises(MeshDefaultsError) as exc_info:
        defaults_module._validate_gates({}, "structural.quality_gates")
    assert "键不完整" in str(exc_info.value)


def test_mechanical_parse_helpers_shared_between_backend_and_case_controls() -> None:
    from cae_auto.meshing.backends import mechanical_mesh
    from cae_auto.meshing.common import case_controls, mechanical_parse

    assert case_controls.parse_length_mm is mechanical_parse.parse_length_mm
    assert case_controls.parse_number is mechanical_parse.parse_number
    assert case_controls._close is mechanical_parse.close_enough
    assert case_controls._ORDER_DISPLAY is mechanical_parse.ORDER_DISPLAY
    assert case_controls._SIZING_NAMES is mechanical_parse.SIZING_NAMES
    assert mechanical_mesh._as_number is mechanical_parse.parse_number
    assert mechanical_mesh._close is mechanical_parse.close_enough
    assert mechanical_mesh._ORDER_DISPLAY is mechanical_parse.ORDER_DISPLAY
    assert mechanical_mesh._SIZING_NAMES is mechanical_parse.SIZING_NAMES


def test_empty_controls_schema_matches_applied_control_checks() -> None:
    from cae_auto.meshing.common.runner_core import empty_controls

    plan = _controlled_plan()
    checks = applied_control_checks(plan, _good_mechanical_result(plan))
    empty = empty_controls(plan)
    assert set(empty) == set(checks)
    for key in (
        "mesh_optimization_ok",
        "target_quality_ok",
        "methods_ok",
        "method_details",
    ):
        assert key in empty
    assert empty["all_ok"] is False
    assert empty["refinement_details"] == []
    assert empty["method_details"] == []


def test_applied_control_checks_bool_readbacks_are_case_insensitive() -> None:
    plan = _plan(
        mesh_optimization=True,
        target_quality=0.5,
        refinements=(
            RefinementPlan(kind="face", size_mm=0.25, behavior="hard", face_ids=(10, 11)),
        ),
    )
    result = _good_mechanical_result(plan)
    result["applied_global"]["use_adaptive_sizing"] = "false"
    result["applied_global"]["capture_curvature"] = "true"
    result["applied_global"]["mesh_optimization"] = "true"
    result["applied_global"]["target_quality"] = "0.5"
    result["controls"][0]["readback"]["suppressed"] = "false"
    checks = applied_control_checks(plan, result)
    assert checks["use_adaptive_sizing_ok"] is True
    assert checks["capture_curvature_ok"] is True
    assert checks["mesh_optimization_ok"] is True
    assert checks["target_quality_ok"] is True
    assert checks["refinements_ok"] is True
    assert checks["all_ok"] is True
