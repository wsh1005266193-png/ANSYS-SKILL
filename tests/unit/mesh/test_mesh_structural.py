"""Offline unit tests for the structural mesh module.

Only pure contract/planner code and runner preflight rejection paths are
exercised. ANSYS / Workbench is never launched: every boundary that could call
``run_mechanical_mesh_batch`` is replaced by a probe that raises, or is never
reached because validation fails first.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

import cae_auto
from cae_auto.meshing import structural as structural_pkg
from cae_auto.meshing.backends.mechanical_mesh import RefinementPlan
from cae_auto.meshing.common.defaults import structural_defaults
from cae_auto.meshing.common.geometry import file_sha256, summarize_inventory
from cae_auto.meshing.common.quality import QUALITY_METRICS
from cae_auto.meshing.common.yaml_io import DuplicateKeyError
from cae_auto.meshing.structural import runner as structural_runner
from cae_auto.meshing.structural.contract import StructuralMeshSpec, load_structural_spec
from cae_auto.meshing.structural.planner import StructuralMeshPlan, build_structural_plan

BASE_CASE_ID = "beam_static_01"
PLAN_BMAX = (180.0, 36.0, 36.0)
_MISSING = object()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _base_spec(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "schema_version": "1.0",
        "kind": "structural",
        "case_id": BASE_CASE_ID,
        "model": "model.step",
        "global_size_mm": 2.0,
    }
    raw.update(overrides)
    return raw


def _write_spec(directory: Path, raw: Any, *, model: bool = True, name: str = "mesh_spec.yaml") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if model and not (directory / "model.step").exists():
        (directory / "model.step").write_text("fake step geometry\n", encoding="utf-8")
    target = directory / name
    if isinstance(raw, str):
        target.write_text(raw, encoding="utf-8")
    else:
        target.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return target


def _load_spec(directory: Path, **overrides: Any) -> StructuralMeshSpec:
    return load_structural_spec(_write_spec(directory, _base_spec(**overrides)))


def _box_vertices(bmin: tuple[float, float, float], bmax: tuple[float, float, float]) -> list[list[float]]:
    return [
        [x, y, z]
        for x in (bmin[0], bmax[0])
        for y in (bmin[1], bmax[1])
        for z in (bmin[2], bmax[2])
    ]


def _inventory_body(bmax: tuple[float, float, float] = PLAN_BMAX) -> dict[str, Any]:
    bmin = (0.0, 0.0, 0.0)
    volume = (bmax[0] - bmin[0]) * (bmax[1] - bmin[1]) * (bmax[2] - bmin[2])
    return {
        "name": "Body0",
        "vertices_raw": _box_vertices(bmin, bmax),
        "volume_raw": volume,
        "faces": [{"area_raw": 100.0}],
    }


def _inventory(bmax: tuple[float, float, float] = PLAN_BMAX) -> dict[str, Any]:
    return {"bodies": [_inventory_body(bmax)]}


def _inventory_with_entities(
    *,
    bodies: int = 3,
    face_ids: tuple[int, ...] = tuple(range(0, 205)),
) -> dict[str, Any]:
    """Inventory with several bodies and known face IDs for refinement preflight tests."""
    result_bodies: list[dict[str, Any]] = []
    for index in range(bodies):
        body = _inventory_body()
        body["name"] = f"Body{index}"
        offset = float(index) * 500.0
        body["vertices_raw"] = _box_vertices((offset, 0.0, 0.0), (offset + PLAN_BMAX[0], PLAN_BMAX[1], PLAN_BMAX[2]))
        body["faces"] = (
            [{"id": fid, "area_raw": 100.0} for fid in face_ids] if index == 0 else [{"id": 100000 + index, "area_raw": 100.0}]
        )
        result_bodies.append(body)
    return {"bodies": result_bodies}


def _write_spec_with_inventory(
    directory: Path,
    raw: dict[str, Any],
    *,
    name: str = "ref_spec.yaml",
    bodies: int = 3,
    face_ids: tuple[int, ...] = tuple(range(0, 205)),
) -> Path:
    """Write a spec and, when it has refinements, attach a fingerprint-bound inventory file."""
    if "inventory" not in raw and raw.get("refinements"):
        raw = dict(raw)
        raw["inventory"] = "inv.json"
        spec_path = _write_spec(directory, raw, name=name)
        inventory = _inventory_with_entities(bodies=bodies, face_ids=face_ids)
        inventory["model_sha256"] = file_sha256(directory / "model.step")
        (directory / "inv.json").write_text(json.dumps(inventory), encoding="utf-8")
        return spec_path
    return _write_spec(directory, raw, name=name)


def _auto_spec(
    tmp_path: Path,
    *,
    refinement_factor: float | None = None,
    quality_gates: dict[str, Any] | None = None,
    name: str = "auto_spec.yaml",
) -> tuple[StructuralMeshSpec, dict[str, Any]]:
    raw = _base_spec(global_size_mm="auto", inventory="inv.json")
    if refinement_factor is not None:
        raw["refinement_factor"] = refinement_factor
    if quality_gates is not None:
        raw["quality_gates"] = quality_gates
    spec_path = _write_spec(tmp_path, raw, name=name)
    inventory = _inventory()
    inventory["model_sha256"] = file_sha256(tmp_path / "model.step")
    (tmp_path / "inv.json").write_text(json.dumps(inventory), encoding="utf-8")
    spec = load_structural_spec(spec_path)
    return spec, inventory


def _expected_auto_base(inventory: dict[str, Any], auto_size: dict[str, Any]) -> tuple[float, float, float, float]:
    summary = summarize_inventory(inventory)
    bbox_based = summary.bbox_diagonal_mm / float(auto_size["bbox_diagonal_divisor"])
    thin_based = summary.min_body_extent_mm / float(auto_size["min_extent_cells"])
    raw = min(bbox_based, thin_based)
    clamped = min(max(raw, float(auto_size["lower_bound_mm"])), float(auto_size["upper_bound_mm"]))
    return summary.bbox_diagonal_mm, bbox_based, thin_based, clamped


# ===========================================================================
# structural/contract.py
# ===========================================================================


def test_structural_package_exports_public_api() -> None:
    assert structural_pkg.StructuralMeshSpec is StructuralMeshSpec
    assert structural_pkg.load_structural_spec is load_structural_spec
    assert structural_pkg.StructuralMeshPlan is StructuralMeshPlan
    assert structural_pkg.build_structural_plan is build_structural_plan
    assert structural_pkg.run_structural_mesh is structural_runner.run_structural_mesh
    assert structural_pkg.run_structural_study is structural_runner.run_structural_study


def test_load_structural_spec_minimal_explicit_uses_structural_defaults(tmp_path: Path) -> None:
    spec_path = _write_spec(tmp_path, _base_spec())
    spec = load_structural_spec(spec_path)
    defaults = structural_defaults()
    assert isinstance(spec, StructuralMeshSpec)
    assert spec.schema_version == "1.0"
    assert spec.kind == "structural"
    assert spec.case_id == BASE_CASE_ID
    assert spec.source_path == spec_path.resolve()
    assert spec.model_path == (tmp_path / "model.step").resolve()
    assert spec.inventory_path is None
    assert spec.global_size_mm == pytest.approx(2.0)
    assert spec.global_size_mode == "explicit"
    assert spec.growth_rate == pytest.approx(defaults["growth_rate"])
    assert spec.curvature_normal_angle_deg == pytest.approx(defaults["curvature_normal_angle_deg"])
    assert spec.capture_curvature is True
    assert spec.element_order == defaults["element_order"] == "quadratic"
    assert spec.refinements == ()
    assert spec.quality_gates == defaults["quality_gates"]
    assert spec.refinement_factor == pytest.approx(defaults["refinement_factor"])
    assert spec.raw_length_unit == "mm"


def test_load_structural_spec_resolves_relative_model_and_inventory_against_spec_dir(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    geom_dir = case_dir / "geom"
    geom_dir.mkdir(parents=True)
    model = geom_dir / "beam.step"
    model.write_text("fake step", encoding="utf-8")
    inv = case_dir / "data" / "inv.json"
    inv.parent.mkdir()
    inv.write_text('{"bodies": []}', encoding="utf-8")
    raw = _base_spec(global_size_mm="auto", model="geom/beam.step", inventory="data/inv.json")
    spec_path = _write_spec(case_dir, raw, model=False)
    spec = load_structural_spec(spec_path)
    assert spec.model_path == model.resolve()
    assert spec.inventory_path == inv.resolve()
    assert spec.global_size_mm is None
    assert spec.global_size_mode == "auto"
    assert spec.source_path == spec_path.resolve()


def test_load_structural_spec_accepts_absolute_model_and_inventory_paths(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    model = tmp_path / "abs" / "beam.step"
    model.parent.mkdir()
    model.write_text("fake step", encoding="utf-8")
    inv = tmp_path / "abs_inv.json"
    inv.write_text('{"bodies": []}', encoding="utf-8")
    raw = _base_spec(global_size_mm=None, model=str(model), inventory=str(inv))
    spec = load_structural_spec(_write_spec(case_dir, raw, model=False))
    assert spec.model_path == model.resolve()
    assert spec.inventory_path == inv.resolve()
    assert spec.global_size_mm is None
    assert spec.global_size_mode == "auto"


def test_load_structural_spec_accepts_empty_bodies_inventory_file_at_contract_stage(tmp_path: Path) -> None:
    """The contract only resolves inventory paths; content validation happens in the planner."""
    inv = tmp_path / "inv.json"
    inv.write_text('{"bodies": []}', encoding="utf-8")
    raw = _base_spec(global_size_mm="auto", inventory="inv.json")
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    assert spec.inventory_path == inv.resolve()


@pytest.mark.parametrize("raw_size", ["auto", "AUTO", " auto ", None])
def test_load_structural_spec_auto_spellings_require_and_resolve_inventory(
    tmp_path: Path, raw_size: Any
) -> None:
    inv = tmp_path / "inv.json"
    inv.write_text(json.dumps(_inventory()), encoding="utf-8")
    raw = _base_spec(global_size_mm=raw_size, inventory="inv.json")
    spec = load_structural_spec(_write_spec(tmp_path, raw))
    assert spec.global_size_mm is None
    assert spec.global_size_mode == "auto"
    assert spec.inventory_path == inv.resolve()


@pytest.mark.parametrize("raw_size", ["2.0", "2.5 mm", "explicit", "", "   ", [2.0], {"value": 2.0}])
def test_load_structural_spec_rejects_non_numeric_global_size_strings_or_containers(
    tmp_path: Path, raw_size: Any
) -> None:
    raw = _base_spec(global_size_mm=raw_size, inventory="inv.json")
    (tmp_path / "inv.json").write_text(json.dumps(_inventory()), encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "global_size_mm" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_size", [0, 0.0, -1, -0.1, 1e-10, True, False, float("nan"), float("inf"), float("-inf")]
)
def test_load_structural_spec_rejects_nonpositive_or_nonfinite_global_size(
    tmp_path: Path, bad_size: Any
) -> None:
    raw = _base_spec(global_size_mm=bad_size)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "global_size_mm" in str(exc_info.value)


def test_load_structural_spec_accepts_tiny_positive_size_and_converts_int_to_float(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path, global_size_mm=1e-9)
    assert spec.global_size_mm == pytest.approx(1e-9)
    spec_int = load_structural_spec(_write_spec(tmp_path, _base_spec(global_size_mm=2), name="int_size.yaml"))
    assert spec_int.global_size_mm == 2.0
    assert isinstance(spec_int.global_size_mm, float)


def test_auto_without_inventory_or_sibling_observed_inventory_is_rejected(tmp_path: Path) -> None:
    raw = _base_spec()
    raw.pop("global_size_mm")
    raw.pop("inventory", None)
    spec_path = _write_spec(tmp_path, raw)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(spec_path)
    message = str(exc_info.value)
    assert "auto" in message and "inventory" in message


def test_auto_uses_sibling_observed_inventory_json(tmp_path: Path) -> None:
    sibling = tmp_path / "observed_inventory.json"
    sibling.write_text(json.dumps(_inventory()), encoding="utf-8")
    raw = _base_spec()
    raw.pop("global_size_mm")
    raw.pop("inventory", None)
    spec = load_structural_spec(_write_spec(tmp_path, raw))
    assert spec.global_size_mm is None
    assert spec.global_size_mode == "auto"
    assert spec.inventory_path == sibling.resolve()


def test_explicit_global_size_does_not_auto_pick_sibling_inventory(tmp_path: Path) -> None:
    (tmp_path / "observed_inventory.json").write_text(json.dumps(_inventory()), encoding="utf-8")
    spec = _load_spec(tmp_path)
    assert spec.global_size_mm == pytest.approx(2.0)
    assert spec.inventory_path is None


def test_explicit_global_size_with_explicit_inventory_keeps_inventory_path(tmp_path: Path) -> None:
    inv = tmp_path / "inv.json"
    inv.write_text(json.dumps(_inventory()), encoding="utf-8")
    spec = load_structural_spec(_write_spec(tmp_path, _base_spec(inventory="inv.json")))
    assert spec.inventory_path == inv.resolve()
    assert spec.global_size_mode == "explicit"


def test_explicit_global_size_with_null_inventory_treats_inventory_as_omitted(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path, inventory=None)
    assert spec.inventory_path is None
    assert spec.global_size_mm == pytest.approx(2.0)


def test_auto_with_null_inventory_and_no_sibling_is_rejected(tmp_path: Path) -> None:
    raw = _base_spec(global_size_mm="auto", inventory=None)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    message = str(exc_info.value)
    assert "auto" in message and "inventory" in message


def test_explicit_inventory_missing_file_raises_filenotfound(tmp_path: Path) -> None:
    raw = _base_spec(inventory="missing_inv.json")
    with pytest.raises(FileNotFoundError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "inventory 不存在" in str(exc_info.value)


@pytest.mark.parametrize("bad_inventory", ["", "   ", 123, True, False, ["inv.json"], {"path": "inv.json"}])
def test_invalid_inventory_value_rejected(tmp_path: Path, bad_inventory: Any) -> None:
    raw = _base_spec(inventory=bad_inventory)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "inventory" in str(exc_info.value)


def test_model_missing_file_raises_filenotfound(tmp_path: Path) -> None:
    raw = _base_spec(model="missing.step")
    with pytest.raises(FileNotFoundError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "model 不存在" in str(exc_info.value)


@pytest.mark.parametrize("bad_model", ["", "   ", 123, True, False, ["model.step"], {"path": "model.step"}])
def test_invalid_model_value_rejected(tmp_path: Path, bad_model: Any) -> None:
    raw = _base_spec(model=bad_model)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw, model=False))
    assert "model" in str(exc_info.value)


@pytest.mark.parametrize("key", ["schema_version", "kind", "case_id", "model"])
def test_missing_required_key_rejected(tmp_path: Path, key: str) -> None:
    raw = _base_spec()
    del raw[key]
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    message = str(exc_info.value)
    assert "缺少必需键" in message and key in message


def test_unknown_top_level_key_rejected(tmp_path: Path) -> None:
    raw = _base_spec(unknown_field=1)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    message = str(exc_info.value)
    assert "未知键" in message and "unknown_field" in message


@pytest.mark.parametrize("bad_schema", ["2.0", 1.0, 1, None, "", True, "1"])
def test_bad_schema_version_rejected(tmp_path: Path, bad_schema: Any) -> None:
    raw = _base_spec(schema_version=bad_schema)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "schema_version" in str(exc_info.value)


@pytest.mark.parametrize("bad_kind", ["thermal", "STRUCTURAL", "Structural", "", None, 1, True])
def test_bad_kind_rejected(tmp_path: Path, bad_kind: Any) -> None:
    raw = _base_spec(kind=bad_kind)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "kind" in str(exc_info.value)


@pytest.mark.parametrize("case_id", ["A", "beam_static_01", "a.b-c_9", "a" * 64])
def test_valid_case_id_accepted(tmp_path: Path, case_id: str) -> None:
    spec = _load_spec(tmp_path, case_id=case_id)
    assert spec.case_id == case_id


@pytest.mark.parametrize(
    "bad_case_id",
    ["", "-abc", ".abc", "_abc", "abc def", "abc/def", "abc\\def", "中文", "a" * 65, "a\nb", 123, None, True, ["abc"]],
)
def test_invalid_case_id_rejected(tmp_path: Path, bad_case_id: Any) -> None:
    raw = _base_spec(case_id=bad_case_id)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "case_id" in str(exc_info.value)


def test_case_id_with_trailing_newline_is_rejected(tmp_path: Path) -> None:
    """A trailing newline must not slip through the full-string case_id validation."""
    raw = _base_spec(case_id="abc\n")
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "case_id" in str(exc_info.value)


@pytest.mark.parametrize(
    "field,good_values,bad_values",
    [
        (
            "growth_rate",
            [1.0, 2.5, 5.0],
            [0.99, 5.01, True, False, "1.3", None, float("nan"), float("inf")],
        ),
        (
            "curvature_normal_angle_deg",
            [1.0, 45.0, 179.0],
            [0.99, 179.01, True, False, "30", None, float("nan"), float("inf")],
        ),
        (
            "refinement_factor",
            [1.05, 1.4, 3.0],
            [1.04, 3.01, True, False, "1.4", None, float("nan"), float("inf")],
        ),
    ],
)
def test_numeric_fields_ranges_types_and_bool_rejection(
    tmp_path: Path, field: str, good_values: list[Any], bad_values: list[Any]
) -> None:
    for index, good in enumerate(good_values):
        raw = _base_spec(**{field: good})
        spec = load_structural_spec(_write_spec(tmp_path, raw, name=f"good_{field}_{index}.yaml"))
        assert getattr(spec, field) == pytest.approx(float(good))
    for index, bad in enumerate(bad_values):
        raw = _base_spec(**{field: bad})
        with pytest.raises(ValueError) as exc_info:
            load_structural_spec(_write_spec(tmp_path, raw, name=f"bad_{field}_{index}.yaml"))
        assert field in str(exc_info.value)


@pytest.mark.parametrize("bad_capture", ["true", "false", 1, 0, None, ["true"], {}])
def test_capture_curvature_must_be_bool(tmp_path: Path, bad_capture: Any) -> None:
    raw = _base_spec(capture_curvature=bad_capture)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "capture_curvature" in str(exc_info.value)


@pytest.mark.parametrize("capture", [True, False])
def test_capture_curvature_bool_values_accepted(tmp_path: Path, capture: bool) -> None:
    spec = _load_spec(tmp_path, capture_curvature=capture)
    assert spec.capture_curvature is capture


def test_allow_unverified_inventory_defaults_to_false(tmp_path: Path) -> None:
    assert _load_spec(tmp_path).allow_unverified_inventory is False


@pytest.mark.parametrize("allow", [True, False])
def test_allow_unverified_inventory_bool_values_accepted(tmp_path: Path, allow: bool) -> None:
    spec = _load_spec(tmp_path, allow_unverified_inventory=allow)
    assert spec.allow_unverified_inventory is allow


@pytest.mark.parametrize("bad_allow", ["true", "false", 1, 0, None, [], {}])
def test_allow_unverified_inventory_must_be_bool(tmp_path: Path, bad_allow: Any) -> None:
    raw = _base_spec(allow_unverified_inventory=bad_allow)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "allow_unverified_inventory" in str(exc_info.value)


@pytest.mark.parametrize("order", ["quadratic", "linear", "program_controlled"])
def test_element_order_valid_values_accepted(tmp_path: Path, order: str) -> None:
    spec = _load_spec(tmp_path, element_order=order)
    assert spec.element_order == order


@pytest.mark.parametrize("bad_order", ["cubic", "Quadratic", "LINEAR", "", None, 1, True, ["linear"]])
def test_element_order_invalid_rejected(tmp_path: Path, bad_order: Any) -> None:
    raw = _base_spec(element_order=bad_order)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "element_order" in str(exc_info.value)


def test_spec_fields_override_structural_defaults(tmp_path: Path) -> None:
    raw = _base_spec(
        growth_rate=2.2,
        curvature_normal_angle_deg=45.0,
        capture_curvature=False,
        element_order="linear",
        quality_gates={"max_aspect_ratio": 3.0},
        refinement_factor=1.8,
        refinements=[{"target": "face", "face_ids": [5], "size_mm": 0.3, "behavior": "hard"}],
    )
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    defaults = structural_defaults()
    assert spec.growth_rate == pytest.approx(2.2)
    assert spec.curvature_normal_angle_deg == pytest.approx(45.0)
    assert spec.capture_curvature is False
    assert spec.element_order == "linear"
    assert spec.quality_gates["max_aspect_ratio"] == pytest.approx(3.0)
    assert spec.quality_gates["min_element_quality"] == defaults["quality_gates"]["min_element_quality"]
    assert spec.quality_gates["require_mesh_nonempty"] is defaults["quality_gates"]["require_mesh_nonempty"]
    assert spec.refinement_factor == pytest.approx(1.8)
    assert spec.refinements == (
        RefinementPlan(kind="face", size_mm=0.3, behavior="hard", face_ids=(5,)),
    )


def test_custom_defaults_mapping_is_used_and_not_mutated(tmp_path: Path) -> None:
    custom = copy.deepcopy(structural_defaults())
    custom["growth_rate"] = 2.0
    custom["curvature_normal_angle_deg"] = 40.0
    custom["element_order"] = "program_controlled"
    custom["quality_gates"]["min_element_quality"] = 0.25
    custom["refinement_factor"] = 1.6
    custom["node_budget"] = 777
    snapshot = copy.deepcopy(custom)
    spec = load_structural_spec(_write_spec(tmp_path, _base_spec()), defaults=custom)
    assert spec.growth_rate == pytest.approx(2.0)
    assert spec.curvature_normal_angle_deg == pytest.approx(40.0)
    assert spec.element_order == "program_controlled"
    assert spec.quality_gates["min_element_quality"] == pytest.approx(0.25)
    assert spec.quality_gates["max_aspect_ratio"] == custom["quality_gates"]["max_aspect_ratio"]
    assert spec.refinement_factor == pytest.approx(1.6)
    assert custom == snapshot

    spec2 = load_structural_spec(
        _write_spec(tmp_path, _base_spec(growth_rate=3.0, element_order="quadratic"), name="override.yaml"),
        defaults=custom,
    )
    assert spec2.growth_rate == pytest.approx(3.0)
    assert spec2.element_order == "quadratic"
    assert custom == snapshot


# --- raw_length_unit (new structural spec field) ----------------------------


def test_structural_spec_raw_length_unit_defaults_to_mm(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path)
    assert spec.raw_length_unit == "mm"


@pytest.mark.parametrize("unit", ["mm", "m", "cm", "in", "um", "ft"])
def test_structural_spec_parses_supported_raw_length_unit(tmp_path: Path, unit: str) -> None:
    """Supported raw length units must be parsed and preserved on the spec."""
    spec = load_structural_spec(_write_spec(tmp_path, _base_spec(raw_length_unit=unit)))
    assert spec.raw_length_unit == unit


@pytest.mark.parametrize("bad_unit", ["M", " mm", "", None, 1, True, "mile", ["mm"]])
def test_structural_spec_rejects_invalid_raw_length_unit(tmp_path: Path, bad_unit: Any) -> None:
    raw = _base_spec(raw_length_unit=bad_unit)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "raw_length_unit" in str(exc_info.value)


# --- refinements ------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_refinement,expected",
    [
        (
            {"target": "body", "body_indices": [0], "size_mm": 0.5},
            RefinementPlan(kind="body", size_mm=0.5, behavior="soft", body_indices=(0,)),
        ),
        (
            {"target": "body", "body_indices": [0, 2, 1], "size_mm": 0.25, "behavior": "hard"},
            RefinementPlan(kind="body", size_mm=0.25, behavior="hard", body_indices=(0, 2, 1)),
        ),
        (
            {"target": "face", "face_ids": [10, 7], "size_mm": 1.0},
            RefinementPlan(kind="face", size_mm=1.0, behavior="soft", face_ids=(10, 7)),
        ),
        (
            {"target": "face", "face_ids": [1], "size_mm": 1e-9, "behavior": "hard"},
            RefinementPlan(kind="face", size_mm=1e-9, behavior="hard", face_ids=(1,)),
        ),
        (
            {"target": "body", "body_indices": [0], "size_mm": 5.0, "behavior": "soft"},
            RefinementPlan(kind="body", size_mm=5.0, behavior="soft", body_indices=(0,)),
        ),
    ],
)
def test_refinement_valid_forms(tmp_path: Path, raw_refinement: dict[str, Any], expected: RefinementPlan) -> None:
    raw = _base_spec(refinements=[raw_refinement])
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    assert spec.refinements == (expected,)


def test_refinements_absent_or_none_or_empty_yield_empty_tuple(tmp_path: Path) -> None:
    for index, mode in enumerate(("absent", "none", "empty")):
        raw = _base_spec()
        if mode == "none":
            raw["refinements"] = None
        elif mode == "empty":
            raw["refinements"] = []
        spec = load_structural_spec(_write_spec(tmp_path, raw, name=f"ref_empty_{index}.yaml"))
        assert spec.refinements == ()


def test_refinements_preserve_order_and_mix_body_and_face(tmp_path: Path) -> None:
    raw = _base_spec(
        refinements=[
            {"target": "body", "body_indices": [0, 1], "size_mm": 0.5, "behavior": "soft"},
            {"target": "face", "face_ids": [10, 11], "size_mm": 0.25, "behavior": "hard"},
            {"target": "body", "body_indices": [2], "size_mm": 1.0},
            {"target": "face", "face_ids": [12], "size_mm": 0.125},
        ]
    )
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    assert [r.kind for r in spec.refinements] == ["body", "face", "body", "face"]
    assert spec.refinements[0].body_indices == (0, 1)
    assert spec.refinements[1].face_ids == (10, 11)
    assert spec.refinements[1].behavior == "hard"
    assert spec.refinements[2].body_indices == (2,)
    assert spec.refinements[3].face_ids == (12,)
    assert spec.refinements[3].behavior == "soft"


def test_refinements_length_limit_200_accepted_201_rejected(tmp_path: Path) -> None:
    def make(count: int) -> list[dict[str, Any]]:
        return [{"target": "face", "face_ids": [i + 1], "size_mm": 0.5} for i in range(count)]

    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, _base_spec(refinements=make(200)), name="ok200.yaml"))
    assert len(spec.refinements) == 200
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec_with_inventory(tmp_path, _base_spec(refinements=make(201)), name="bad201.yaml"))
    assert "条目过多" in str(exc_info.value)


@pytest.mark.parametrize("bad_refinements", [{"target": "body", "body_indices": [0], "size_mm": 0.5}, "not-a-list", 5, True])
def test_refinements_must_be_list(tmp_path: Path, bad_refinements: Any) -> None:
    raw = _base_spec(refinements=bad_refinements)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "refinements 必须是列表" in str(exc_info.value)


def test_refinements_require_inventory_in_spec(tmp_path: Path) -> None:
    raw = _base_spec(refinements=[{"target": "body", "body_indices": [0], "size_mm": 0.5}])
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    message = str(exc_info.value)
    assert "refinements" in message and "inventory" in message


@pytest.mark.parametrize("bad_item", [None, "x", 5, [], ["a"]])
def test_refinement_item_must_be_mapping(tmp_path: Path, bad_item: Any) -> None:
    raw = _base_spec(refinements=[bad_item])
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "必须是 mapping" in str(exc_info.value)
    assert "refinements[0]" in str(exc_info.value)


def test_refinement_unknown_key_rejected(tmp_path: Path) -> None:
    item = {"target": "body", "body_indices": [0], "size_mm": 0.5, "extra": 1}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    message = str(exc_info.value)
    assert "未知键" in message and "extra" in message


@pytest.mark.parametrize("bad_target", [None, "edge", "Body", "", 1, True, ["body"]])
def test_refinement_target_must_be_body_or_face(tmp_path: Path, bad_target: Any) -> None:
    item: dict[str, Any] = {"target": bad_target, "body_indices": [0], "size_mm": 0.5}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "target" in str(exc_info.value)


def test_refinement_missing_target_rejected(tmp_path: Path) -> None:
    item = {"body_indices": [0], "size_mm": 0.5}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "target" in str(exc_info.value)


def test_refinement_missing_size_mm_rejected(tmp_path: Path) -> None:
    item = {"target": "body", "body_indices": [0]}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "缺少 size_mm" in str(exc_info.value)


@pytest.mark.parametrize("bad_size", [0, 0.0, -1, -0.25, 1e-10, 5e-10, True, False, "0.5", None, float("nan"), float("inf")])
def test_refinement_size_must_be_finite_and_at_least_1e_9(tmp_path: Path, bad_size: Any) -> None:
    item = {"target": "body", "body_indices": [0], "size_mm": bad_size}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "size_mm" in str(exc_info.value)


@pytest.mark.parametrize("bad_behavior", ["medium", "Soft", "HARD", "", None, 1, True])
def test_refinement_behavior_must_be_soft_or_hard(tmp_path: Path, bad_behavior: Any) -> None:
    item = {"target": "body", "body_indices": [0], "size_mm": 0.5, "behavior": bad_behavior}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "behavior" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_indices",
    [_MISSING, None, [], "0", [0, 0], [-1], [True], [False], [1.0], ["0"], [None], [0, -1], [0, 1.5]],
)
def test_refinement_body_indices_validation(tmp_path: Path, bad_indices: Any) -> None:
    item: dict[str, Any] = {"target": "body", "size_mm": 0.5}
    if bad_indices is not _MISSING:
        item["body_indices"] = bad_indices
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "body_indices" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad_faces",
    [_MISSING, None, [], "10", [10, 10], [-1], [True], [False], [1.0], ["10"], [None], [10, -1]],
)
def test_refinement_face_ids_validation(tmp_path: Path, bad_faces: Any) -> None:
    item: dict[str, Any] = {"target": "face", "size_mm": 0.5}
    if bad_faces is not _MISSING:
        item["face_ids"] = bad_faces
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "face_ids" in str(exc_info.value)


@pytest.mark.parametrize("face_ids_value", [[], [5], [5, 6]])
def test_body_refinement_cannot_carry_face_ids_key(tmp_path: Path, face_ids_value: list[int]) -> None:
    item = {"target": "body", "body_indices": [0], "size_mm": 0.5, "face_ids": face_ids_value}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "face_ids" in str(exc_info.value)


@pytest.mark.parametrize("body_indices_value", [[], [0], [0, 1]])
def test_face_refinement_cannot_carry_body_indices_key(tmp_path: Path, body_indices_value: list[int]) -> None:
    item = {"target": "face", "face_ids": [10], "size_mm": 0.5, "body_indices": body_indices_value}
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, _base_spec(refinements=[item])))
    assert "body_indices" in str(exc_info.value)


def test_refinements_reject_overlapping_body_selection_across_entries(tmp_path: Path) -> None:
    raw = _base_spec(
        refinements=[
            {"target": "body", "body_indices": [0], "size_mm": 0.5},
            {"target": "body", "body_indices": [1, 0], "size_mm": 0.25},
        ]
    )
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    message = str(exc_info.value)
    assert "重复选择 body" in message and "0" in message


def test_refinements_reject_overlapping_face_selection_across_entries(tmp_path: Path) -> None:
    raw = _base_spec(
        refinements=[
            {"target": "face", "face_ids": [10], "size_mm": 0.5},
            {"target": "face", "face_ids": [11, 10], "size_mm": 0.25},
        ]
    )
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    message = str(exc_info.value)
    assert "重复选择 face" in message and "10" in message


def test_refinements_distinct_entities_of_same_kind_across_entries_allowed(tmp_path: Path) -> None:
    raw = _base_spec(
        refinements=[
            {"target": "body", "body_indices": [0], "size_mm": 0.5},
            {"target": "body", "body_indices": [1], "size_mm": 0.25},
            {"target": "face", "face_ids": [10], "size_mm": 0.2},
            {"target": "face", "face_ids": [11], "size_mm": 0.1},
        ]
    )
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    assert len(spec.refinements) == 4


def test_body_and_face_refinements_use_separate_overlap_namespaces(tmp_path: Path) -> None:
    raw = _base_spec(
        refinements=[
            {"target": "body", "body_indices": [0], "size_mm": 0.5},
            {"target": "face", "face_ids": [1], "size_mm": 0.25},
        ]
    )
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    assert spec.refinements[0].body_indices == (0,)
    assert spec.refinements[1].face_ids == (1,)


# --- quality_gates merging --------------------------------------------------


def test_quality_gates_partial_override_merges_over_structural_defaults(tmp_path: Path) -> None:
    raw = _base_spec(quality_gates={"max_aspect_ratio": 3.5, "require_mesh_nonempty": False})
    spec = load_structural_spec(_write_spec(tmp_path, raw))
    expected = dict(structural_defaults()["quality_gates"])
    expected.update({"max_aspect_ratio": 3.5, "require_mesh_nonempty": False})
    assert spec.quality_gates == expected
    assert isinstance(spec.quality_gates["max_aspect_ratio"], float)
    assert spec.quality_gates["require_mesh_nonempty"] is False


def test_quality_gates_null_returns_structural_defaults(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path, quality_gates=None)
    assert spec.quality_gates == structural_defaults()["quality_gates"]


def test_quality_gates_unknown_key_rejected(tmp_path: Path) -> None:
    raw = _base_spec(quality_gates={"unknown_gate": 1})
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    message = str(exc_info.value)
    assert "未知键" in message and "unknown_gate" in message


@pytest.mark.parametrize(
    "bad_gates",
    [
        {"min_element_quality": 1.5},
        {"min_element_quality": -0.1},
        {"min_element_quality": True},
        {"min_average_element_quality": 1.1},
        {"max_skewness": 1.2},
        {"max_aspect_ratio": 0.5},
        {"max_jacobian_ratio": 0.0},
        {"require_mesh_nonempty": "true"},
        {"require_mesh_nonempty": 1},
        {"max_aspect_ratio": "5"},
        {"min_average_element_quality": float("nan")},
    ],
)
def test_quality_gates_invalid_override_values_rejected(tmp_path: Path, bad_gates: dict[str, Any]) -> None:
    raw = _base_spec(quality_gates=bad_gates)
    with pytest.raises(ValueError):
        load_structural_spec(_write_spec(tmp_path, raw))


@pytest.mark.parametrize("bad_gates", [[], "x", 3, True])
def test_quality_gates_non_mapping_override_rejected(tmp_path: Path, bad_gates: Any) -> None:
    raw = _base_spec(quality_gates=bad_gates)
    with pytest.raises(ValueError) as exc_info:
        load_structural_spec(_write_spec(tmp_path, raw))
    assert "quality_gates" in str(exc_info.value)


# --- YAML strictness / file errors ------------------------------------------


def test_spec_duplicate_yaml_key_rejected(tmp_path: Path) -> None:
    (tmp_path / "model.step").write_text("fake", encoding="utf-8")
    text = (
        "schema_version: '1.0'\n"
        "kind: structural\n"
        "case_id: c1\n"
        "case_id: c2\n"
        "model: model.step\n"
        "global_size_mm: 2.0\n"
    )
    target = tmp_path / "dup.yaml"
    target.write_text(text, encoding="utf-8")
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_structural_spec(target)
    assert isinstance(exc_info.value, ValueError)


def test_spec_missing_file_raises_filenotfound(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_structural_spec(tmp_path / "missing_spec.yaml")


# ===========================================================================
# structural/planner.py
# ===========================================================================


def test_build_structural_plan_auto_uses_structural_defaults(tmp_path: Path) -> None:
    spec, inventory = _auto_spec(tmp_path)
    defaults = structural_defaults()
    plan = build_structural_plan(spec, level="medium", defaults=defaults, inventory=inventory)
    assert isinstance(plan, StructuralMeshPlan)
    summary = summarize_inventory(inventory)
    auto = defaults["auto_size"]
    bbox_based = summary.bbox_diagonal_mm / auto["bbox_diagonal_divisor"]
    thin_based = summary.min_body_extent_mm / auto["min_extent_cells"]
    raw_size = min(bbox_based, thin_based)
    base = min(max(raw_size, auto["lower_bound_mm"]), auto["upper_bound_mm"])

    mechanical = plan.mechanical
    assert mechanical.domain == "structural"
    assert mechanical.template == "Static Structural"
    assert mechanical.global_size_mm == pytest.approx(base)
    assert mechanical.growth_rate == pytest.approx(defaults["growth_rate"])
    assert mechanical.element_order == defaults["element_order"]
    assert mechanical.capture_curvature is True
    assert mechanical.curvature_normal_angle_deg == pytest.approx(defaults["curvature_normal_angle_deg"])
    assert mechanical.refinements == ()
    assert mechanical.metrics == QUALITY_METRICS
    assert mechanical.node_budget == defaults["node_budget"]
    assert mechanical.validate() is None

    audit = plan.audit
    assert audit["domain"] == "structural"
    assert audit["level"] == "medium"
    assert audit["level_size_factor"] == pytest.approx(1.0)
    assert audit["refinement_factor"] == pytest.approx(spec.refinement_factor)
    assert audit["base_global_size_mm"] == pytest.approx(base)
    assert audit["level_global_size_mm"] == pytest.approx(base)
    assert "coarse" in audit["rule"] and "fine" in audit["rule"]
    assert audit["sizing"]["mode"] == "auto"
    assert audit["sizing"]["bbox_diagonal_divisor"] == pytest.approx(auto["bbox_diagonal_divisor"])
    assert audit["sizing"]["min_extent_cells"] == pytest.approx(auto["min_extent_cells"])
    assert audit["sizing"]["bbox_based_mm"] == pytest.approx(bbox_based)
    assert audit["sizing"]["thin_based_mm"] == pytest.approx(thin_based)
    assert audit["sizing"]["raw_mm"] == pytest.approx(raw_size)
    assert audit["sizing"]["clamped"] is (base != raw_size)
    assert audit["sizing"]["result_mm"] == pytest.approx(base)
    assert "geometry" not in audit["sizing"]
    assert audit["refinements"] == []
    assert audit["quality_gates"] == spec.quality_gates
    assert audit["node_budget"] == defaults["node_budget"]
    assert audit["raw_length_unit"] == "mm"
    assert audit["inventory_model_binding"]["bound"] is True
    assert audit["inventory_model_binding"]["verified"] is True
    assert audit["inventory_model_binding"]["model_sha256"] == file_sha256(tmp_path / "model.step")
    assert audit["element_order"] == defaults["element_order"]
    assert audit["growth_rate"] == pytest.approx(defaults["growth_rate"])
    assert audit["capture_curvature"] is True
    assert audit["curvature_normal_angle_deg"] == pytest.approx(defaults["curvature_normal_angle_deg"])
    assert audit["mesh_template"] == "Static Structural"


def test_build_structural_plan_auto_uses_passed_defaults_not_hardcoded(tmp_path: Path) -> None:
    spec, inventory = _auto_spec(tmp_path)
    custom = copy.deepcopy(structural_defaults())
    custom["auto_size"].update(
        {"bbox_diagonal_divisor": 6.0, "min_extent_cells": 1.0, "lower_bound_mm": 0.05, "upper_bound_mm": 200.0}
    )
    custom["node_budget"] = 12345
    plan = build_structural_plan(spec, level="medium", defaults=custom, inventory=inventory)
    summary = summarize_inventory(inventory)
    expected = min(summary.bbox_diagonal_mm / 6.0, summary.min_body_extent_mm / 1.0)
    assert plan.audit["base_global_size_mm"] == pytest.approx(expected)
    assert plan.audit["sizing"]["bbox_diagonal_divisor"] == pytest.approx(6.0)
    assert plan.audit["sizing"]["min_extent_cells"] == pytest.approx(1.0)
    assert plan.audit["sizing"]["clamped"] is False
    assert plan.mechanical.global_size_mm == pytest.approx(expected)
    assert plan.mechanical.node_budget == 12345
    assert plan.audit["node_budget"] == 12345
    shipped_auto = structural_defaults()["auto_size"]
    shipped_raw = min(
        summary.bbox_diagonal_mm / shipped_auto["bbox_diagonal_divisor"],
        summary.min_body_extent_mm / shipped_auto["min_extent_cells"],
    )
    shipped_base = min(max(shipped_raw, shipped_auto["lower_bound_mm"]), shipped_auto["upper_bound_mm"])
    assert expected != pytest.approx(shipped_base)


def test_build_structural_plan_auto_clamps_and_marks_rationale(tmp_path: Path) -> None:
    spec, inventory = _auto_spec(tmp_path)
    summary = summarize_inventory(inventory)
    for lower, upper, expected in ((20.0, 30.0, 20.0), (0.05, 5.0, 5.0)):
        custom = copy.deepcopy(structural_defaults())
        custom["auto_size"].update(
            {
                "bbox_diagonal_divisor": 24.0,
                "min_extent_cells": 3.0,
                "lower_bound_mm": lower,
                "upper_bound_mm": upper,
            }
        )
        raw = min(summary.bbox_diagonal_mm / 24.0, summary.min_body_extent_mm / 3.0)
        plan = build_structural_plan(spec, level="medium", defaults=custom, inventory=inventory)
        assert plan.audit["base_global_size_mm"] == pytest.approx(expected)
        assert plan.mechanical.global_size_mm == pytest.approx(expected)
        sizing = plan.audit["sizing"]
        assert sizing["raw_mm"] == pytest.approx(raw)
        assert sizing["result_mm"] == pytest.approx(expected)
        assert sizing["clamped"] is True
        assert sizing["lower_bound_mm"] == pytest.approx(lower)
        assert sizing["upper_bound_mm"] == pytest.approx(upper)


def test_build_structural_plan_auto_requires_inventory(tmp_path: Path) -> None:
    spec, _ = _auto_spec(tmp_path)
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=None)
    assert "inventory" in str(exc_info.value)


def test_build_structural_plan_explicit_size_does_not_need_inventory(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path, global_size_mm=2.5)
    plan = build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=None)
    assert plan.mechanical.global_size_mm == pytest.approx(2.5)
    assert plan.audit["base_global_size_mm"] == pytest.approx(2.5)
    assert plan.audit["level_global_size_mm"] == pytest.approx(2.5)
    assert plan.audit["level_size_factor"] == pytest.approx(1.0)
    sizing = plan.audit["sizing"]
    assert sizing["mode"] == "explicit"
    assert sizing["result_mm"] == pytest.approx(2.5)
    assert sizing["note"]
    assert "geometry" not in sizing
    assert plan.audit["inventory_model_binding"] is None
    assert plan.audit["sizing"] is not spec


def test_build_structural_plan_explicit_size_with_inventory_records_geometry(tmp_path: Path) -> None:
    spec_path = _write_spec(tmp_path, _base_spec(global_size_mm=2.5, inventory="inv.json"))
    inventory = _inventory()
    inventory["model_sha256"] = file_sha256(tmp_path / "model.step")
    (tmp_path / "inv.json").write_text(json.dumps(inventory), encoding="utf-8")
    spec = load_structural_spec(spec_path)
    plan = build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=inventory)
    assert plan.audit["base_global_size_mm"] == pytest.approx(2.5)
    assert plan.mechanical.global_size_mm == pytest.approx(2.5)
    sizing = plan.audit["sizing"]
    assert sizing["mode"] == "explicit"
    assert sizing["result_mm"] == pytest.approx(2.5)
    assert sizing["geometry"] == summarize_inventory(inventory).to_dict()


@pytest.mark.parametrize(
    "level,factor,expected_global,expected_refinements",
    [
        ("coarse", 2.0, 4.0, [1.0, 0.5]),
        ("medium", 1.0, 2.0, [0.5, 0.25]),
        ("fine", 0.5, 1.0, [0.25, 0.125]),
    ],
)
def test_build_structural_plan_levels_and_local_refinements_scale_together(
    tmp_path: Path,
    level: str,
    factor: float,
    expected_global: float,
    expected_refinements: list[float],
) -> None:
    raw = _base_spec(
        global_size_mm=2.0,
        refinement_factor=2.0,
        refinements=[
            {"target": "body", "body_indices": [0, 1], "size_mm": 0.5},
            {"target": "face", "face_ids": [10, 11], "size_mm": 0.25, "behavior": "hard"},
        ],
    )
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    inventory = json.loads((tmp_path / "inv.json").read_text(encoding="utf-8"))
    defaults = structural_defaults()
    plan = build_structural_plan(spec, level=level, defaults=defaults, inventory=inventory)
    mechanical = plan.mechanical
    audit = plan.audit
    assert mechanical.global_size_mm == pytest.approx(expected_global)
    assert [r.size_mm for r in mechanical.refinements] == pytest.approx(expected_refinements)
    assert [r.kind for r in mechanical.refinements] == ["body", "face"]
    assert mechanical.refinements[0].body_indices == (0, 1)
    assert mechanical.refinements[0].face_ids == ()
    assert mechanical.refinements[0].behavior == "soft"
    assert mechanical.refinements[1].face_ids == (10, 11)
    assert mechanical.refinements[1].body_indices == ()
    assert mechanical.refinements[1].behavior == "hard"
    assert mechanical.validate() is None
    assert audit["level"] == level
    assert audit["level_size_factor"] == pytest.approx(factor)
    assert audit["base_global_size_mm"] == pytest.approx(2.0)
    assert audit["level_global_size_mm"] == pytest.approx(expected_global)
    assert audit["refinement_factor"] == pytest.approx(2.0)
    assert audit["sizing"]["mode"] == "explicit"
    assert audit["sizing"]["result_mm"] == pytest.approx(2.0)
    assert audit["sizing"]["note"]
    assert audit["sizing"]["geometry"] == summarize_inventory(inventory).to_dict()
    assert [r["kind"] for r in audit["refinements"]] == ["body", "face"]
    assert [r["body_indices"] for r in audit["refinements"]] == [[0, 1], []]
    assert [r["face_ids"] for r in audit["refinements"]] == [[], [10, 11]]
    assert [r["behavior"] for r in audit["refinements"]] == ["soft", "hard"]
    assert [r["medium_level_size_mm"] for r in audit["refinements"]] == pytest.approx([0.5, 0.25])
    assert [r["level_size_mm"] for r in audit["refinements"]] == pytest.approx(expected_refinements)


def test_build_structural_plan_global_sizes_monotonic_across_levels(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path, global_size_mm=2.0, refinement_factor=1.4)
    defaults = structural_defaults()
    plans = {level: build_structural_plan(spec, level=level, defaults=defaults) for level in ("coarse", "medium", "fine")}
    sizes = [plans[level].mechanical.global_size_mm for level in ("coarse", "medium", "fine")]
    assert sizes[0] == pytest.approx(2.8)
    assert sizes[1] == pytest.approx(2.0)
    assert sizes[2] == pytest.approx(2.0 / 1.4)
    assert sizes[0] > sizes[1] > sizes[2]
    assert [plans[level].audit["level_size_factor"] for level in ("coarse", "medium", "fine")] == pytest.approx(
        [1.4, 1.0, 1.0 / 1.4]
    )


def test_build_structural_plan_refinement_factor_comes_from_spec_not_defaults(tmp_path: Path) -> None:
    raw = _base_spec(global_size_mm=2.0, refinement_factor=1.5)
    spec = load_structural_spec(_write_spec(tmp_path, raw))
    custom = copy.deepcopy(structural_defaults())
    custom["refinement_factor"] = 3.0
    defaults = structural_defaults()
    for level, expected in (("coarse", 3.0), ("medium", 2.0), ("fine", 2.0 / 1.5)):
        plan = build_structural_plan(spec, level=level, defaults=defaults)
        assert plan.mechanical.global_size_mm == pytest.approx(expected)
        assert plan.audit["refinement_factor"] == pytest.approx(1.5)
        assert plan.audit["level_size_factor"] == pytest.approx(expected / 2.0)
    plan_with_custom = build_structural_plan(spec, level="coarse", defaults=custom)
    assert plan_with_custom.mechanical.global_size_mm == pytest.approx(3.0)
    assert plan_with_custom.audit["refinement_factor"] == pytest.approx(1.5)


def test_build_structural_plan_quality_gates_override_and_audit_is_independent_copy(tmp_path: Path) -> None:
    raw = _base_spec(quality_gates={"max_aspect_ratio": 4.0, "require_mesh_nonempty": False})
    spec = load_structural_spec(_write_spec(tmp_path, raw))
    defaults = structural_defaults()
    plan = build_structural_plan(spec, level="medium", defaults=defaults)
    assert plan.audit["quality_gates"] == spec.quality_gates
    assert plan.audit["quality_gates"]["max_aspect_ratio"] == pytest.approx(4.0)
    assert plan.audit["quality_gates"]["min_element_quality"] == pytest.approx(
        defaults["quality_gates"]["min_element_quality"]
    )
    assert plan.audit["quality_gates"] is not spec.quality_gates
    assert plan.audit["quality_gates"] is not defaults["quality_gates"]
    plan.audit["quality_gates"]["max_aspect_ratio"] = 999.0
    assert spec.quality_gates["max_aspect_ratio"] == pytest.approx(4.0)
    assert defaults["quality_gates"]["max_aspect_ratio"] != 999.0


@pytest.mark.parametrize("bad_level", ["ultrafine", "COARSE", "", None, " medium", ["medium"]])
def test_build_structural_plan_rejects_invalid_level_before_inventory_check(
    tmp_path: Path, bad_level: Any
) -> None:
    (tmp_path / "inv.json").write_text(json.dumps(_inventory()), encoding="utf-8")
    spec = load_structural_spec(_write_spec(tmp_path, _base_spec(global_size_mm="auto", inventory="inv.json")))
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(spec, level=bad_level, defaults=structural_defaults(), inventory=None)
    assert "level" in str(exc_info.value)


def test_build_structural_plan_rejects_invalid_spec_quality_gates(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path)
    bad = dict(spec.quality_gates)
    bad["max_skewness"] = 2.0
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(dataclasses.replace(spec, quality_gates=bad), level="medium", defaults=structural_defaults())
    assert "max_skewness" in str(exc_info.value)
    missing = dict(spec.quality_gates)
    missing.pop("max_aspect_ratio")
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(dataclasses.replace(spec, quality_gates=missing), level="medium", defaults=structural_defaults())
    assert "max_aspect_ratio" in str(exc_info.value)


def test_build_structural_plan_rejects_invalid_inventory_even_for_explicit_size(tmp_path: Path) -> None:
    spec = _load_spec(tmp_path)
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(
            spec, level="medium", defaults=structural_defaults(), inventory={"bodies": []}
        )
    assert "bodies" in str(exc_info.value)


def test_build_structural_plan_does_not_mutate_spec_inventory_or_defaults(tmp_path: Path) -> None:
    raw = _base_spec(
        global_size_mm=2.5,
        quality_gates={"max_aspect_ratio": 4.0},
        refinements=[{"target": "body", "body_indices": [0], "size_mm": 0.5}],
    )
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    inventory = json.loads((tmp_path / "inv.json").read_text(encoding="utf-8"))
    defaults = structural_defaults()
    spec_snapshot = copy.deepcopy(spec)
    inventory_snapshot = copy.deepcopy(inventory)
    defaults_snapshot = copy.deepcopy(defaults)
    plan = build_structural_plan(spec, level="fine", defaults=defaults, inventory=inventory)
    assert plan.mechanical.global_size_mm > 0
    assert spec == spec_snapshot
    assert inventory == inventory_snapshot
    assert defaults == defaults_snapshot


def test_build_structural_plan_auto_respects_raw_length_unit(tmp_path: Path) -> None:
    raw = _base_spec(global_size_mm="auto", inventory="inv.json", raw_length_unit="m")
    spec_path = _write_spec(tmp_path, raw)
    inventory = _inventory()
    inventory["model_sha256"] = file_sha256(tmp_path / "model.step")
    (tmp_path / "inv.json").write_text(json.dumps(inventory), encoding="utf-8")
    spec = load_structural_spec(spec_path)
    defaults = structural_defaults()
    plan = build_structural_plan(spec, level="medium", defaults=defaults, inventory=inventory)
    summary = summarize_inventory(inventory, raw_length_unit="m")
    auto = defaults["auto_size"]
    raw_size = min(
        summary.bbox_diagonal_mm / auto["bbox_diagonal_divisor"],
        summary.min_body_extent_mm / auto["min_extent_cells"],
    )
    expected = min(max(raw_size, auto["lower_bound_mm"]), auto["upper_bound_mm"])
    assert summary.raw_to_mm == pytest.approx(1000.0)
    assert raw_size > auto["upper_bound_mm"]
    assert plan.audit["raw_length_unit"] == "m"
    assert plan.audit["base_global_size_mm"] == pytest.approx(expected)
    assert plan.mechanical.global_size_mm == pytest.approx(expected)
    sizing = plan.audit["sizing"]
    assert sizing["mode"] == "auto"
    assert sizing["clamped"] is True
    assert sizing["raw_mm"] == pytest.approx(raw_size)
    assert sizing["result_mm"] == pytest.approx(expected)


def test_build_structural_plan_validates_refinements_against_inventory(tmp_path: Path) -> None:
    raw = _base_spec(refinements=[{"target": "face", "face_ids": [10], "size_mm": 0.5}])
    spec = load_structural_spec(_write_spec_with_inventory(tmp_path, raw))
    mismatched = _inventory_with_entities(bodies=3, face_ids=(20,))
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=mismatched)
    assert "不存在该 face id" in str(exc_info.value)

    raw2 = _base_spec(refinements=[{"target": "body", "body_indices": [2], "size_mm": 0.5}])
    spec2 = load_structural_spec(_write_spec_with_inventory(tmp_path, raw2, name="body_ref.yaml"))
    too_few_bodies = _inventory_with_entities(bodies=2, face_ids=(10,))
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(spec2, level="medium", defaults=structural_defaults(), inventory=too_few_bodies)
    assert "超出" in str(exc_info.value)


def test_build_structural_plan_validates_methods_against_inventory(tmp_path: Path) -> None:
    raw = _base_spec(
        global_size_mm=2.0,
        inventory="inv.json",
        methods=[{"target": "body", "body_indices": [0, 2], "method": "sweep"}],
    )
    spec_path = _write_spec(tmp_path, raw)
    too_few_bodies = _inventory_with_entities(bodies=2, face_ids=(10,))
    too_few_bodies["model_sha256"] = file_sha256(tmp_path / "model.step")
    (tmp_path / "inv.json").write_text(json.dumps(too_few_bodies), encoding="utf-8")
    spec = load_structural_spec(spec_path)
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(
            spec, level="medium", defaults=structural_defaults(), inventory=too_few_bodies
        )
    assert "超出" in str(exc_info.value)
    assert "methods" in str(exc_info.value)


def test_build_structural_plan_records_inventory_body_names(tmp_path: Path) -> None:
    raw = _base_spec(
        global_size_mm=2.0,
        inventory="inv.json",
        methods=[{"target": "body", "body_indices": [1], "method": "sweep"}],
    )
    spec_path = _write_spec(tmp_path, raw)
    inventory = _inventory_with_entities(bodies=2, face_ids=(10,))
    inventory["model_sha256"] = file_sha256(tmp_path / "model.step")
    (tmp_path / "inv.json").write_text(json.dumps(inventory), encoding="utf-8")
    spec = load_structural_spec(spec_path)
    plan = build_structural_plan(
        spec, level="medium", defaults=structural_defaults(), inventory=inventory
    )
    assert plan.mechanical.body_names == ("Body0", "Body1")
    assert plan.mechanical.methods[0].body_indices == (1,)


def test_build_structural_plan_records_and_checks_inventory_model_binding(tmp_path: Path) -> None:
    spec_path = _write_spec(tmp_path, _base_spec(inventory="inv.json"))
    model_hash = file_sha256(tmp_path / "model.step")
    inventory = _inventory()
    inventory["model_sha256"] = model_hash
    (tmp_path / "inv.json").write_text(json.dumps(inventory), encoding="utf-8")
    spec = load_structural_spec(spec_path)
    plan = build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=inventory)
    binding = plan.audit["inventory_model_binding"]
    assert binding["bound"] is True
    assert binding["verified"] is True
    assert binding["model_sha256"] == model_hash

    # Legacy inventory without model_sha256 is rejected unless explicitly allowed.
    legacy = _inventory()
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=legacy)
    assert "未与模型完成 SHA-256 指纹绑定" in str(exc_info.value)

    allow_spec = load_structural_spec(
        _write_spec(
            tmp_path,
            _base_spec(inventory="inv.json", allow_unverified_inventory=True),
            name="allow_unverified.yaml",
        )
    )
    legacy_plan = build_structural_plan(
        allow_spec, level="medium", defaults=structural_defaults(), inventory=legacy
    )
    legacy_binding = legacy_plan.audit["inventory_model_binding"]
    assert legacy_binding["bound"] is False
    assert legacy_binding["verified"] is False
    assert legacy_binding["model_sha256"] == model_hash

    mismatched = copy.deepcopy(inventory)
    mismatched["model_sha256"] = "0" * 64
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=mismatched)
    assert "不一致" in str(exc_info.value)
    # Even explicit opt-in for unverified legacy inventory never lets a wrong hash pass.
    with pytest.raises(ValueError) as exc_info:
        build_structural_plan(
            allow_spec, level="medium", defaults=structural_defaults(), inventory=mismatched
        )
    assert "不一致" in str(exc_info.value)


# ===========================================================================
# structural/runner.py -- preflight only, never a real solver launch
# ===========================================================================


def _ascii_run_root(tmp_path: Path) -> Path:
    if not str(tmp_path.resolve()).isascii():
        pytest.skip("run_root must be an ASCII path on this platform")
    return tmp_path


def _forbid_batch(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    calls: list[tuple[Any, Any]] = []

    def probe(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        raise AssertionError("run_mechanical_mesh_batch must not be called during preflight")

    monkeypatch.setattr(structural_runner, "run_mechanical_mesh_batch", probe)
    return calls


def _forbid_mesh_and_study_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    calls: list[tuple[Any, Any]] = []

    def probe(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        raise AssertionError("mesh/study execution must not be reached during preflight")

    monkeypatch.setattr(structural_runner, "run_structural_mesh", probe)
    monkeypatch.setattr(structural_runner, "run_mechanical_mesh_batch", probe)
    return calls


def _run_import_probe(code: str) -> subprocess.CompletedProcess[str]:
    src_dir = Path(cae_auto.__file__).resolve().parent.parent
    env = dict(os.environ)
    env["PYTHONPATH"] = str(src_dir) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
    )


def test_importing_structural_runner_is_safe_and_does_not_import_ansys_or_thermal() -> None:
    code = "\n".join(
        [
            "import json, sys",
            "import cae_auto.meshing.structural as pkg",
            "import cae_auto.meshing.structural.contract as contract",
            "import cae_auto.meshing.structural.planner as planner",
            "import cae_auto.meshing.structural.runner as runner",
            "ansys_bad = sorted(m for m in sys.modules if m == 'cae_auto.ansys' or m.startswith('cae_auto.ansys.') or m == 'ansys' or m.startswith('ansys.'))",
            "thermal_bad = sorted(m for m in sys.modules if m == 'cae_auto.meshing.thermal' or m.startswith('cae_auto.meshing.thermal.'))",
            "print(json.dumps({'ansys': ansys_bad, 'thermal': thermal_bad, 'exported': sorted(pkg.__all__)}))",
        ]
    )
    proc = _run_import_probe(code)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["ansys"] == []
    assert data["thermal"] == []
    assert "run_structural_mesh" in data["exported"]


@pytest.mark.parametrize(
    "run_id",
    ["../escape", "bad id", "-leading", "", "a/b", "a\\b", "a" * 65, "中文", ".hidden", "run@1", "a.b-c_9".replace(".", "/"), None, 123],
)
def test_run_structural_mesh_rejects_invalid_run_id_before_reading_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_id: Any
) -> None:
    _forbid_batch(monkeypatch)
    root = _ascii_run_root(tmp_path)
    with pytest.raises(ValueError) as exc_info:
        structural_runner.run_structural_mesh(tmp_path / "missing_spec.yaml", run_id=run_id, run_root=root)
    assert "run_id" in str(exc_info.value)


def test_run_id_with_trailing_newline_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A trailing newline must not slip through the full-string run_id validation."""
    _forbid_batch(monkeypatch)
    root = _ascii_run_root(tmp_path)
    with pytest.raises(ValueError) as exc_info:
        structural_runner.run_structural_mesh(tmp_path / "missing_spec.yaml", run_id="run1\n", run_root=root)
    assert "run_id" in str(exc_info.value)


@pytest.mark.parametrize("level", ["ultrafine", "COARSE", "", None, "medium ", ["medium"]])
def test_run_structural_mesh_rejects_invalid_level_before_reading_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: Any
) -> None:
    _forbid_batch(monkeypatch)
    root = _ascii_run_root(tmp_path)
    with pytest.raises(ValueError) as exc_info:
        structural_runner.run_structural_mesh(
            tmp_path / "missing_spec.yaml", run_id="valid_run_1", run_root=root, level=level
        )
    assert "level" in str(exc_info.value)


def test_run_structural_mesh_refuses_existing_run_dir_before_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_run_root(tmp_path)
    calls = _forbid_batch(monkeypatch)
    spec_path = _write_spec(root, _base_spec(case_id="case_existing"))
    run_dir = root / "case_existing" / "run_existing"
    run_dir.mkdir(parents=True)
    marker = run_dir / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError) as exc_info:
        structural_runner.run_structural_mesh(spec_path, run_id="run_existing", run_root=root)
    assert "拒绝复用" in str(exc_info.value)
    assert calls == []
    assert marker.read_text(encoding="utf-8") == "keep"
    assert sorted(p.name for p in run_dir.iterdir()) == ["keep.txt"]


@pytest.mark.parametrize(
    "bad_spec_overrides,keyword",
    [
        ({"kind": "wrong"}, "kind"),
        ({"schema_version": "9.9"}, "schema_version"),
        ({"global_size_mm": -1}, "global_size_mm"),
        ({"global_size_mm": "2.0"}, "global_size_mm"),
        ({"element_order": "cubic"}, "element_order"),
        ({"case_id": "bad id"}, "case_id"),
    ],
)
def test_run_structural_mesh_invalid_spec_fails_before_batch_and_creates_no_run_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_spec_overrides: dict[str, Any], keyword: str
) -> None:
    root = _ascii_run_root(tmp_path)
    calls = _forbid_batch(monkeypatch)
    raw = _base_spec()
    raw["case_id"] = "case_pre"
    raw.update(bad_spec_overrides)
    spec_path = _write_spec(root, raw)
    with pytest.raises(ValueError) as exc_info:
        structural_runner.run_structural_mesh(spec_path, run_id="run_ok", run_root=root)
    assert keyword in str(exc_info.value)
    assert calls == []
    assert not (root / "case_pre").exists()


def test_run_structural_mesh_preflight_rejections_do_not_create_run_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_run_root(tmp_path)
    calls = _forbid_batch(monkeypatch)
    spec_path = _write_spec(root, _base_spec(case_id="case_pre"))
    with pytest.raises(ValueError):
        structural_runner.run_structural_mesh(spec_path, run_id="bad id", run_root=root)
    with pytest.raises(ValueError):
        structural_runner.run_structural_mesh(spec_path, run_id="good_id", run_root=root, level="bad")
    assert calls == []
    assert not (root / "case_pre").exists()


def test_run_structural_mesh_missing_spec_raises_before_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_run_root(tmp_path)
    calls = _forbid_batch(monkeypatch)
    with pytest.raises(FileNotFoundError):
        structural_runner.run_structural_mesh(root / "missing_spec.yaml", run_id="run_ok", run_root=root)
    assert calls == []


def test_run_structural_study_rejects_invalid_run_id_before_loading_spec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_run_root(tmp_path)
    calls = _forbid_mesh_and_study_calls(monkeypatch)
    with pytest.raises(ValueError) as exc_info:
        structural_runner.run_structural_study(
            tmp_path / "missing_spec.yaml", run_id="bad id", run_root=root
        )
    assert "run_id" in str(exc_info.value)
    assert calls == []
    assert not root.joinpath("bad id").exists()


@pytest.mark.parametrize(
    "levels",
    [
        (),
        ("coarse", "coarse"),
        ("medium", "fine", "medium"),
        ("bogus",),
        ("coarse", "bogus"),
        ("fine", "medium", "ultra"),
        ("coarse", None),
    ],
)
def test_run_structural_study_rejects_invalid_levels_before_any_mesh_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, levels: tuple[Any, ...]
) -> None:
    root = _ascii_run_root(tmp_path)
    calls = _forbid_mesh_and_study_calls(monkeypatch)
    with pytest.raises(ValueError) as exc_info:
        structural_runner.run_structural_study(
            tmp_path / "missing_spec.yaml", run_id="study01", run_root=root, levels=levels
        )
    assert "level" in str(exc_info.value)
    assert calls == []
    assert not root.joinpath("study01").exists()

def test_run_structural_study_runs_all_levels_in_one_session_and_single_level_has_no_monotonic_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto.meshing.backends import mechanical_study

    root = _ascii_run_root(tmp_path)
    spec_path = _write_spec(root, _base_spec(case_id="case_study"))
    calls: list[dict[str, Any]] = []
    node_counts = {"coarse": 100, "medium": 300, "fine": 900}
    element_counts = {"coarse": 50, "medium": 150, "fine": 450}

    def fake_study_batch(run_dir: Any, *, geometry_file: Any, plans: Any, timeout_s: int = 900, setup_timeout_s: int = 600) -> Any:
        items = list(plans)
        calls.append({"run_dir": str(run_dir), "levels": [lv for lv, _ in items], "plans": items, "geometry": str(geometry_file)})
        rd = Path(run_dir)
        (rd / "input").mkdir(parents=True)
        import shutil

        shutil.copy2(Path(geometry_file), rd / "input" / Path(geometry_file).name)
        level_results = []
        for lv, plan in items:
            order = {"quadratic": "Quadratic", "linear": "Linear"}.get(plan.element_order, "ProgramControlled")
            metrics = {
                "ElementQuality": {"metric": "ElementQuality", "minimum": "0.9", "maximum": "1.0", "average": "0.95", "standard_deviation": "0.01"},
                "Skewness": {"metric": "Skewness", "minimum": "0.0", "maximum": "0.1", "average": "0.05", "standard_deviation": "0.01"},
                "AspectRatio": {"metric": "AspectRatio", "minimum": "1.0", "maximum": "1.2", "average": "1.1", "standard_deviation": "0.01"},
                "JacobianRatio": {"metric": "JacobianRatio", "minimum": "1.0", "maximum": "1.0", "average": "1.0", "standard_deviation": "0.0"},
            }
            level_results.append(
                {
                    "level": lv,
                    "requested": {},
                    "errors": [],
                    "applied_global": {
                        "element_size": f"{plan.global_size_mm} [mm]",
                        "element_order": order,
                        "use_adaptive_sizing": "False",
                        "capture_curvature": str(bool(plan.capture_curvature)),
                        "curvature_normal_angle": f"{plan.curvature_normal_angle_deg} [deg]",
                        "growth_rate": str(plan.growth_rate),
                    },
                    "controls": [],
                    "mesh": {"nodes": str(node_counts[lv]), "elements": str(element_counts[lv]), "element_order": order, "element_size": f"{plan.global_size_mm} [mm]"},
                    "metrics": metrics,
                    "ansys_quality_stats": {
                        name: {
                            "count_failed": "0",
                            "warning_count": "0",
                            "warning_percentage_failed": "0.0",
                        }
                        for name in ("ElementQuality", "Skewness", "AspectRatio")
                    },
                    "generate_seconds": 0.1,
                    "level_total_seconds": 0.2,
                }
            )
        (rd / "mesh_study_mechanical.json").write_text(json.dumps({"schema_version": "1.0", "plans": level_results}), encoding="utf-8")
        (rd / "mech_status.txt").write_text("OK", encoding="utf-8")
        (rd / "DONE").write_text("ok", encoding="utf-8")
        (rd / "journal.wbjn").write_text("# fake", encoding="utf-8")

        class FakeBatch:
            done = True
            returncode = 0
            timed_out = False
            failed_marker = False

            def to_json(self) -> str:
                return json.dumps({"returncode": 0, "done": True, "timed_out": False, "failed_marker": False, "duration_s": 0.3})

        return FakeBatch()

    monkeypatch.setattr(mechanical_study, "run_mechanical_mesh_study_batch", fake_study_batch)

    study = structural_runner.run_structural_study(
        spec_path, run_id="studyS", run_root=root, levels=("fine", "coarse", "medium")
    )
    assert len(calls) == 1
    assert calls[0]["levels"] == ["coarse", "medium", "fine"]
    assert Path(calls[0]["run_dir"]).name == "studyS"
    assert study["levels_requested"] == ["coarse", "medium", "fine"]
    assert study["execution_mode"] == "single_session_multi_level"
    assert study["monotonic_refinement_observed"] is True
    assert [p["level"] for p in study["node_progression"]] == ["coarse", "medium", "fine"]
    assert [p["nodes"] for p in study["node_progression"]] == [100, 300, 900]
    assert study["status"] == "succeeded"
    assert study["manifest_verified"] is True
    assert [r["level"] for r in study["runs"]] == ["coarse", "medium", "fine"]
    assert all(r["status"] == "succeeded" and r["controls_ok"] and r["quality_gates_passed"] for r in study["runs"])
    assert Path(study["report_path"]).is_file()
    assert Path(study["quality_path"]).is_file()
    assert (Path(study["run_dir"]) / "mesh_study_outcome.json").is_file()

    calls.clear()
    single = structural_runner.run_structural_study(spec_path, run_id="studyOne", run_root=root, levels=("medium",))
    assert len(calls) == 1
    assert calls[0]["levels"] == ["medium"]
    assert single["levels_requested"] == ["medium"]
    assert single["monotonic_refinement_observed"] is None
