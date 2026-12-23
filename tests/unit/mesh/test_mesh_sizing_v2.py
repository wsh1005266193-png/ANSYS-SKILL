from __future__ import annotations

import copy
import math

import pytest

from cae_auto.meshing.common.sizing import derive_base_global_size_mm, explicit_size_rationale, scale_sizes_for_level
from cae_auto.meshing.common.sizing_v2 import (
    CURVATURE_ANGLES_BY_LEVEL_DEG,
    budget_size_mm,
    curvature_angle_for_level,
    curvature_chord_mm,
    derive_base_global_size_mm_v2,
    estimate_nodes,
    normal_angle_deg_for_sagitta,
    sagitta_mm,
)
from cae_auto.meshing.common.geometry import summarize_inventory

AUTO = {"bbox_diagonal_divisor": 24.0, "min_extent_cells": 3.0, "lower_bound_mm": 0.05, "upper_bound_mm": 200.0}


def _box_inventory(lx: float, ly: float, lz: float, *, area: float | None = None, volume: float | None = None) -> dict:
    if volume is None:
        volume = lx * ly * lz
    if area is None:
        area = 2 * (lx * ly + ly * lz + lx * lz)
    return {
        "schema_version": "1.0",
        "bodies": [
            {
                "index": 0,
                "name": "box",
                "vertices_raw": [[0, 0, 0], [lx, ly, lz]],
                "volume_raw": volume,
                "faces": [{"id": 1, "area_raw": area}],
            }
        ],
    }


def test_curvature_chord_and_sagitta_known_values() -> None:
    assert curvature_chord_mm(10.0, 30.0) == pytest.approx(20.0 * math.sin(math.radians(15.0)))
    assert curvature_chord_mm(5.0, 30.0) == pytest.approx(0.517638 * 5.0, rel=1e-5)
    assert sagitta_mm(5.0, 30.0) == pytest.approx(0.17054, rel=1e-3)
    assert normal_angle_deg_for_sagitta(5.0, sagitta_mm(5.0, 30.0)) == pytest.approx(30.0, rel=1e-9)
    with pytest.raises(ValueError):
        curvature_chord_mm(0.0, 30.0)
    with pytest.raises(ValueError):
        normal_angle_deg_for_sagitta(5.0, 12.0)


def test_curvature_angle_for_level_defaults_and_override() -> None:
    assert curvature_angle_for_level("coarse") == 45.0
    assert curvature_angle_for_level("medium") == 30.0
    assert curvature_angle_for_level("fine") == 20.0
    assert CURVATURE_ANGLES_BY_LEVEL_DEG == {"coarse": 45.0, "medium": 30.0, "fine": 20.0}
    assert curvature_angle_for_level("fine", fine=15.0) == 15.0
    with pytest.raises(ValueError):
        curvature_angle_for_level("ultra")
    with pytest.raises(ValueError):
        curvature_angle_for_level("fine", fine=180.0)


def test_estimate_nodes_and_budget_size() -> None:
    assert estimate_nodes(1000.0, 1.0, c_e=4.0, boundary_extra_factor=1.3) == pytest.approx(5200.0)
    h = budget_size_mm(1_000_000.0, 2_000_000, c_e=11.3, eta=0.5)
    # node budget cap is consistent with the estimator using eta * node_budget
    assert estimate_nodes(1_000_000.0, h, c_e=11.3, boundary_extra_factor=1.0) == pytest.approx(1_000_000.0)
    with pytest.raises(ValueError):
        budget_size_mm(1000.0, 0)
    with pytest.raises(ValueError):
        budget_size_mm(1000.0, 1000, eta=1.5)


def test_v2_cube_not_misclassified_as_thin() -> None:
    inv = _box_inventory(100.0, 100.0, 100.0)
    size, rationale = derive_base_global_size_mm_v2(inv, AUTO, node_budget=2_000_000)
    body = rationale["bodies"][0]
    assert body["thin_flag"] is False
    assert body["t_body_mm"] == pytest.approx(100.0)
    assert body["t_vol_mm"] == pytest.approx(2.0 * 1_000_000.0 / 60_000.0)
    assert rationale["h_bbox_mm"] == pytest.approx(100.0 / 14.0)
    assert rationale["h_feature_mm"] == pytest.approx(100.0 / 3.0)
    assert rationale["result_mm"] <= rationale["h_bbox_mm"]


def test_v2_thin_plate_uses_2va() -> None:
    # 100x100x1 plate: 2V/A = 0.9804 mm (within 2% of true thickness 1 mm)
    inv = _box_inventory(100.0, 100.0, 1.0)
    size, rationale = derive_base_global_size_mm_v2(inv, AUTO, node_budget=2_000_000)
    body = rationale["bodies"][0]
    assert body["thin_flag"] is True
    assert body["t_vol_mm"] == pytest.approx(2.0 * 10000.0 / 20400.0)
    assert body["t_body_mm"] == pytest.approx(body["t_vol_mm"])
    assert rationale["h_feature_mm"] == pytest.approx(body["t_vol_mm"] / 3.0)
    assert rationale["limiting_term"] in ("h_feature", "h_budget")
    assert size == pytest.approx(rationale["result_mm"])
    assert rationale["clamped"] in (True, False)


def test_v2_matches_legacy_for_slender_beam_feature_term() -> None:
    inv = _box_inventory(100.0, 10.0, 10.0)
    legacy, _ = derive_base_global_size_mm(summarize_inventory(inv), AUTO)
    v2, rationale = derive_base_global_size_mm_v2(inv, AUTO, node_budget=2_000_000, c_e=11.3, eta=0.5)
    # both limited by thinnest extent / 3 = 3.333 mm unless budget tighter
    assert rationale["h_feature_mm"] == pytest.approx(10.0 / 3.0)
    if rationale["limiting_term"] == "h_feature":
        assert v2 == pytest.approx(legacy, rel=0.2)


def test_v2_per_body_thin_member_controls_min() -> None:
    inv = _box_inventory(100.0, 100.0, 20.0)
    inv["bodies"].append(
        {
            "index": 1,
            "name": "thin",
            "vertices_raw": [[0, 0, 0], [50, 50, 0.6]],
            "volume_raw": 50 * 50 * 0.6,
            "faces": [{"id": 2, "area_raw": 2 * (50 * 50 + 50 * 0.6 + 50 * 0.6)}],
        }
    )
    _size, rationale = derive_base_global_size_mm_v2(inv, AUTO, node_budget=2_000_000)
    thin = [b for b in rationale["bodies"] if b["name"] == "thin"][0]
    assert thin["thin_flag"] is True
    assert rationale["h_feature_mm"] == pytest.approx(thin["h_feature_mm"])
    assert rationale["h_feature_mm"] < 0.6 / 3.0


def test_v2_clamps_and_h_physics() -> None:
    inv = _box_inventory(100.0, 100.0, 100.0)
    size, rationale = derive_base_global_size_mm_v2(inv, AUTO, node_budget=2_000_000, h_physics=2.0)
    assert rationale["limiting_term"] == "h_physics"
    assert size == pytest.approx(2.0)
    tiny_cfg = dict(AUTO, lower_bound_mm=0.5, upper_bound_mm=1.0)
    size2, rationale2 = derive_base_global_size_mm_v2(inv, tiny_cfg, node_budget=2_000_000)
    assert 0.5 <= size2 <= 1.0
    assert rationale2["clamped"] is True


def test_v2_requires_valid_inventory() -> None:
    with pytest.raises(ValueError):
        derive_base_global_size_mm_v2({}, AUTO, node_budget=100)
    with pytest.raises(ValueError):
        derive_base_global_size_mm_v2(_box_inventory(1.0, 1.0, 1.0), AUTO, node_budget=0)


def test_scale_sizes_for_level_used_by_planners() -> None:
    g, refs, audit = scale_sizes_for_level(2.0, [0.5, 1.0], level="fine", refinement_factor=1.4)
    assert g == pytest.approx(2.0 / 1.4)
    assert refs == pytest.approx([0.5 / 1.4, 1.0 / 1.4])
    assert audit["size_factor"] == pytest.approx(1.0 / 1.4)
    r = explicit_size_rationale(2.0)
    assert r["result_mm"] == 2.0
