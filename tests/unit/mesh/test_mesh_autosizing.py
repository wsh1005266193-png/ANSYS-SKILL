from __future__ import annotations

import math

import pytest

from cae_auto.meshing.common.autosizing import suggest_refinements
from cae_auto.meshing.common.selectors import (
    SELECTOR_RULES,
    resolve_face_selectors,
    validate_face_selectors,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _box_area(lx: float, ly: float, lz: float) -> float:
    return 2.0 * (lx * ly + ly * lz + lx * lz)


def _inventory(bodies: list[dict]) -> dict:
    return {"schema_version": "1.0", "bodies": bodies}


def _box_body(
    index: int,
    lx: float,
    ly: float,
    lz: float,
    faces: list[dict],
    *,
    volume: float | None = None,
    name: str | None = None,
) -> dict:
    return {
        "index": index,
        "name": name or f"body_{index}",
        "vertices_raw": [[0.0, 0.0, 0.0], [lx, ly, lz]],
        "volume_raw": lx * ly * lz if volume is None else volume,
        "faces": faces,
    }


def _plane_face(face_id: int, area: float) -> dict:
    return {
        "id": face_id,
        "area_raw": area,
        "centroid_raw": [0.0, 0.0, 0.0],
        "surface_type": "Plane",
    }


def _cylinder_face(
    face_id: int,
    radius: float,
    area: float,
    *,
    centroid: list[float] | None = None,
) -> dict:
    return {
        "id": face_id,
        "area_raw": area,
        "centroid_raw": centroid if centroid is not None else [0.0, 0.0, 0.0],
        "surface_type": "Cylinder",
        "radius_raw": radius,
        "axis_point_raw": [0.0, 0.0, 0.0],
        "axis_direction_raw": [0.0, 0.0, 1.0],
    }


def _torus_face(face_id: int, radius: float, area: float) -> dict:
    return {
        "id": face_id,
        "area_raw": area,
        "centroid_raw": [0.0, 0.0, 0.0],
        "surface_type": "Torus",
        "radius_raw": radius,
    }


def _thin_plate_inventory() -> dict:
    return _inventory(
        [
            _box_body(
                0,
                100.0,
                100.0,
                1.0,
                [_plane_face(1, _box_area(100.0, 100.0, 1.0))],
                name="plate",
            )
        ]
    )


def _selector_inventory() -> dict:
    body = _box_body(
        0,
        20.0,
        20.0,
        20.0,
        [
            _cylinder_face(11, 3.0, 100.0, centroid=[1.0, 2.0, 3.0]),
            _cylinder_face(12, 10.0, 200.0, centroid=[4.0, 5.0, 6.0]),
            {
                "id": 13,
                "area_raw": 50.0,
                "centroid_raw": [0.0, 0.0, 0.0],
                "surface_type": "Plane",
            },
        ],
    )
    return _inventory([body])


# ---------------------------------------------------------------------------
# autosizing: thin body / beam / cube
# ---------------------------------------------------------------------------


def test_thin_plate_100x100x1_emits_body_sizing() -> None:
    result = suggest_refinements(_thin_plate_inventory(), base_global_mm=7.0)
    assert result["geometry_features_available"] is True
    suggestions = result["suggestions"]
    assert len(suggestions) == 1
    item = suggestions[0]
    assert item["target"] == "body"
    assert item["body_indices"] == [0]
    assert item["rule"] == "thin_body"
    assert item["behavior"] == "soft"
    assert item["confidence"] == "high"
    assert item["level"] == "medium"
    t_vol = 2.0 * 10000.0 / 20400.0
    expected = min(7.0, min(1.0, t_vol) / 3.0)
    assert item["size_mm"] == pytest.approx(expected)
    assert item["size_mm"] == pytest.approx(t_vol / 3.0)
    assert "t_box" in item["reason"]
    assert "t_vol" in item["reason"]


def test_slender_beam_100x10x10_not_treated_as_thin() -> None:
    inv = _inventory(
        [
            _box_body(
                0,
                100.0,
                10.0,
                10.0,
                [_plane_face(1, _box_area(100.0, 10.0, 10.0))],
                name="beam",
            )
        ]
    )
    result = suggest_refinements(inv, base_global_mm=7.0)
    assert result["suggestions"] == []
    assert result["geometry_features_available"] is True


def test_cube_not_treated_as_thin() -> None:
    inv = _inventory(
        [
            _box_body(
                0,
                100.0,
                100.0,
                100.0,
                [_plane_face(1, _box_area(100.0, 100.0, 100.0))],
                name="cube",
            )
        ]
    )
    result = suggest_refinements(inv, base_global_mm=7.0)
    assert result["suggestions"] == []
    assert result["skipped_small_faces"] == []


def test_thin_body_skipped_when_base_global_already_smaller() -> None:
    result = suggest_refinements(_thin_plate_inventory(), base_global_mm=0.1)
    assert result["suggestions"] == []
    assert any("薄体" in note for note in result["notes"])


def test_thin_body_without_faces_uses_bbox_only() -> None:
    inv = _inventory([_box_body(0, 100.0, 100.0, 1.0, [], volume=10000.0)])
    result = suggest_refinements(inv, base_global_mm=7.0)
    assert result["geometry_features_available"] is False
    assert len(result["suggestions"]) == 1
    assert result["suggestions"][0]["size_mm"] == pytest.approx(1.0 / 3.0)
    assert any("surface_type" in note for note in result["notes"])


def test_thin_body_in_metres_converted_to_mm() -> None:
    # 0.1 m x 0.1 m x 0.001 m plate == 100 x 100 x 1 mm
    inv = _inventory(
        [
            {
                "index": 0,
                "name": "plate_m",
                "vertices_raw": [[0.0, 0.0, 0.0], [0.1, 0.1, 0.001]],
                "volume_raw": 0.1 * 0.1 * 0.001,
                "faces": [
                    {
                        "id": 1,
                        "area_raw": 0.0204,
                        "centroid_raw": [0.0, 0.0, 0.0],
                        "surface_type": "Plane",
                    }
                ],
            }
        ]
    )
    result = suggest_refinements(
        inv, base_global_mm=7.0, raw_length_unit="m"
    )
    assert len(result["suggestions"]) == 1
    assert result["suggestions"][0]["size_mm"] == pytest.approx(
        (2.0 * 10000.0 / 20400.0) / 3.0
    )


# ---------------------------------------------------------------------------
# autosizing: cylinder / torus faces
# ---------------------------------------------------------------------------


def test_cylinder_face_rule_uses_circumference_divisions() -> None:
    inv = _inventory(
        [_box_body(0, 40.0, 40.0, 40.0, [_cylinder_face(10, 5.0, 628.0)])]
    )
    result = suggest_refinements(inv, base_global_mm=7.0)
    assert result["geometry_features_available"] is True
    face_suggestions = [s for s in result["suggestions"] if s["target"] == "face"]
    assert len(face_suggestions) == 1
    item = face_suggestions[0]
    assert item["face_ids"] == [10]
    assert item["rule"] == "cylinder_face"
    assert item["behavior"] == "soft"
    assert item["confidence"] in ("high", "medium")
    assert item["size_mm"] == pytest.approx(2.0 * math.pi * 5.0 / 12.0)


def test_cylinder_face_policy_overrides_circumference_divisions() -> None:
    inv = _inventory(
        [_box_body(0, 40.0, 40.0, 40.0, [_cylinder_face(10, 5.0, 628.0)])]
    )
    result = suggest_refinements(
        inv,
        base_global_mm=7.0,
        policy={"cylinder_circumference_divisions": 16},
    )
    item = [s for s in result["suggestions"] if s["rule"] == "cylinder_face"][0]
    assert item["size_mm"] == pytest.approx(2.0 * math.pi * 5.0 / 16.0)


def test_cylinder_face_size_clamped_by_base_global() -> None:
    inv = _inventory(
        [_box_body(0, 40.0, 40.0, 40.0, [_cylinder_face(10, 50.0, 628.0)])]
    )
    result = suggest_refinements(inv, base_global_mm=1.0)
    item = [s for s in result["suggestions"] if s["rule"] == "cylinder_face"][0]
    assert item["size_mm"] == pytest.approx(1.0)


def test_cylinder_face_without_radius_is_skipped_and_degrades() -> None:
    face = {
        "id": 10,
        "area_raw": 628.0,
        "centroid_raw": [0.0, 0.0, 0.0],
        "surface_type": "Cylinder",
    }
    inv = _inventory([_box_body(0, 40.0, 40.0, 40.0, [face])])
    result = suggest_refinements(inv, base_global_mm=7.0)
    assert result["suggestions"] == []
    assert result["geometry_features_available"] is False
    assert any("radius_raw" in note for note in result["notes"])


def test_cylinder_faces_capped_at_50_with_note() -> None:
    faces = [_cylinder_face(i, 5.0, 1000.0) for i in range(1, 56)]
    inv = _inventory([_box_body(0, 100.0, 100.0, 100.0, faces)])
    result = suggest_refinements(inv, base_global_mm=10.0)
    cylinder = [s for s in result["suggestions"] if s["rule"] == "cylinder_face"]
    assert len(cylinder) == 50
    assert [s["face_ids"][0] for s in cylinder] == list(range(1, 51))
    assert any("50" in note for note in result["notes"])


def test_torus_face_rule_uses_arc_divisions() -> None:
    inv = _inventory(
        [_box_body(0, 40.0, 40.0, 40.0, [_torus_face(20, 2.0, 200.0)])]
    )
    result = suggest_refinements(inv, base_global_mm=7.0)
    torus = [s for s in result["suggestions"] if s["rule"] == "fillet"]
    assert len(torus) == 1
    item = torus[0]
    assert item["target"] == "face"
    assert item["face_ids"] == [20]
    assert item["size_mm"] == pytest.approx(2.0 * 2.0 * math.sin(math.pi / 6.0))
    assert item["confidence"] == "medium"


def test_torus_face_policy_overrides_arc_divisions() -> None:
    inv = _inventory(
        [_box_body(0, 40.0, 40.0, 40.0, [_torus_face(20, 2.0, 200.0)])]
    )
    result = suggest_refinements(
        inv, base_global_mm=7.0, policy={"fillet_arc_divisions": 4}
    )
    item = [s for s in result["suggestions"] if s["rule"] == "fillet"][0]
    assert item["size_mm"] == pytest.approx(2.0 * 2.0 * math.sin(math.pi / 8.0))


def test_torus_without_radius_is_skipped() -> None:
    face = {
        "id": 20,
        "area_raw": 200.0,
        "centroid_raw": [0.0, 0.0, 0.0],
        "surface_type": "Torus",
    }
    inv = _inventory([_box_body(0, 40.0, 40.0, 40.0, [face])])
    result = suggest_refinements(inv, base_global_mm=7.0)
    assert result["suggestions"] == []
    assert any("radius_raw" in note for note in result["notes"])


def test_tiny_torus_goes_to_skipped_small_faces() -> None:
    inv = _inventory(
        [_box_body(0, 40.0, 40.0, 40.0, [_torus_face(20, 0.01, 200.0)])]
    )
    result = suggest_refinements(inv, base_global_mm=1.0)
    assert result["suggestions"] == []
    assert len(result["skipped_small_faces"]) == 1
    skipped = result["skipped_small_faces"][0]
    assert skipped["face_id"] == 20
    assert skipped["rule"] == "defeature_candidate"
    assert any("face 20" in note for note in result["notes"])


# ---------------------------------------------------------------------------
# autosizing: small-face two-tier gate
# ---------------------------------------------------------------------------


def test_small_face_two_tier_gate() -> None:
    # base_global = 10 mm -> thresholds: 1.0 mm (defeature) and 5.0 mm (skip)
    tiny = _plane_face(1, 0.19635)  # d_eq ~= 0.5 mm < 1.0 mm
    mid = _cylinder_face(2, 5.0, 7.0)  # d_eq ~= 2.99 mm, in [1, 5)
    large = _cylinder_face(3, 5.0, 1000.0)  # d_eq ~= 35.7 mm
    inv = _inventory([_box_body(0, 100.0, 100.0, 100.0, [tiny, mid, large])])
    result = suggest_refinements(inv, base_global_mm=10.0)

    assert len(result["skipped_small_faces"]) == 1
    skipped = result["skipped_small_faces"][0]
    assert skipped["face_id"] == 1
    assert skipped["rule"] == "defeature_candidate"
    assert skipped["d_eq_mm"] == pytest.approx(0.5, rel=1e-3)

    assert any(
        "skip_small_face_sizing" in note and "face 2" in note
        for note in result["notes"]
    )
    face_suggestions = [s for s in result["suggestions"] if s["target"] == "face"]
    assert [s["face_ids"] for s in face_suggestions] == [[3]]


def test_small_face_rule_does_not_emit_sizing_for_tiny_cylinder() -> None:
    inv = _inventory(
        [_box_body(0, 100.0, 100.0, 100.0, [_cylinder_face(4, 0.05, 0.01)])]
    )
    result = suggest_refinements(inv, base_global_mm=10.0)
    assert result["suggestions"] == []
    assert result["skipped_small_faces"][0]["face_id"] == 4
    assert result["skipped_small_faces"][0]["rule"] == "defeature_candidate"


# ---------------------------------------------------------------------------
# autosizing: legacy inventory degradation and validation
# ---------------------------------------------------------------------------


def test_legacy_inventory_without_surface_type_degrades_to_thin_only() -> None:
    inv = _inventory(
        [
            {
                "index": 0,
                "name": "legacy_plate",
                "vertices_raw": [[0.0, 0.0, 0.0], [100.0, 100.0, 1.0]],
                "volume_raw": 10000.0,
                "faces": [
                    {"id": 1, "area_raw": 20400.0},
                    {"id": 2, "area_raw": 100.0, "radius_raw": 5.0},
                ],
            }
        ]
    )
    result = suggest_refinements(inv, base_global_mm=7.0)
    assert result["geometry_features_available"] is False
    assert [s["rule"] for s in result["suggestions"]] == ["thin_body"]
    assert any("surface_type" in note for note in result["notes"])


def test_domain_thermal_solid_is_accepted() -> None:
    result = suggest_refinements(
        _thin_plate_inventory(), base_global_mm=7.0, domain="thermal_solid"
    )
    assert len(result["suggestions"]) == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"base_global_mm": 0.0},
        {"base_global_mm": -1.0},
        {"base_global_mm": float("nan")},
        {"base_global_mm": float("inf")},
        {"base_global_mm": True},
        {"base_global_mm": "7"},
    ],
)
def test_invalid_base_global_rejected(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        suggest_refinements(_thin_plate_inventory(), **kwargs)


def test_invalid_domain_policy_and_unit_rejected() -> None:
    inv = _thin_plate_inventory()
    with pytest.raises(ValueError):
        suggest_refinements(inv, base_global_mm=7.0, domain="thermal")
    with pytest.raises(ValueError):
        suggest_refinements(inv, base_global_mm=7.0, policy="bad")
    with pytest.raises(ValueError):
        suggest_refinements(inv, base_global_mm=7.0, policy=[])
    with pytest.raises(ValueError):
        suggest_refinements(
            inv,
            base_global_mm=7.0,
            policy={"cylinder_circumference_divisions": 0},
        )
    with pytest.raises(ValueError):
        suggest_refinements(
            inv, base_global_mm=7.0, policy={"fillet_arc_divisions": "3"}
        )
    with pytest.raises(ValueError):
        suggest_refinements(inv, base_global_mm=7.0, raw_length_unit="parsec")


@pytest.mark.parametrize(
    "inventory",
    [
        None,
        [],
        {},
        {"bodies": []},
        {"bodies": ["not-a-mapping"]},
        {"bodies": [{"vertices_raw": []}]},
        {"bodies": [{"vertices_raw": [[0.0, 0.0]]}]},
        {"bodies": [{"vertices_raw": [[0.0, 0.0, float("nan")]]}]},
        {"bodies": [{"vertices_raw": [[0.0, 0.0, 0.0]], "faces": "bad"}]},
    ],
)
def test_invalid_inventory_rejected(inventory: object) -> None:
    with pytest.raises(ValueError):
        suggest_refinements(inventory, base_global_mm=7.0)


def test_degenerate_body_rejected() -> None:
    inv = _inventory(
        [{"index": 0, "name": "point", "vertices_raw": [[1.0, 1.0, 1.0]], "faces": []}]
    )
    with pytest.raises(ValueError):
        suggest_refinements(inv, base_global_mm=7.0)


# ---------------------------------------------------------------------------
# selectors: validation
# ---------------------------------------------------------------------------


def test_selector_rules_tuple() -> None:
    assert SELECTOR_RULES == (
        "cylinder_radius_le",
        "cylinder_radius_ge",
        "face_area_le",
        "centroid_axis_le",
        "centroid_axis_ge",
        "surface_type_contains",
    )


def test_validate_face_selectors_none_and_normalization() -> None:
    assert validate_face_selectors(None) == []
    raw = [
        {"rule": "cylinder_radius_le", "value": 5},
        {
            "rule": "face_area_le",
            "value": 10.0,
            "size_mm": 0.5,
            "behavior": "Hard",
        },
        {"rule": "centroid_axis_ge", "value": 2, "axis": "Y"},
        {"rule": "surface_type_contains", "value": " Cylinder "},
    ]
    out = validate_face_selectors(raw)
    assert out[0] == {
        "rule": "cylinder_radius_le",
        "value": 5.0,
        "behavior": "soft",
    }
    assert out[1] == {
        "rule": "face_area_le",
        "value": 10.0,
        "size_mm": 0.5,
        "behavior": "hard",
    }
    assert out[2]["axis"] == "y"
    assert out[2]["behavior"] == "soft"
    assert out[3] == {
        "rule": "surface_type_contains",
        "value": "Cylinder",
        "behavior": "soft",
    }


@pytest.mark.parametrize(
    "raw",
    [
        "not-a-list",
        [1],
        [{"rule": "unknown_rule", "value": 1}],
        [{"rule": "face_area_le", "value": 1, "extra": 2}],
        [{"rule": "face_area_le"}],
        [{"rule": "face_area_le", "value": None}],
        [{"rule": "face_area_le", "value": True}],
        [{"rule": "face_area_le", "value": "1"}],
        [{"rule": "face_area_le", "value": -1}],
        [{"rule": "face_area_le", "value": float("inf")}],
        [{"rule": "cylinder_radius_le", "value": float("nan")}],
        [{"rule": "surface_type_contains", "value": ""}],
        [{"rule": "surface_type_contains", "value": "   "}],
        [{"rule": "surface_type_contains", "value": 123}],
        [{"rule": "face_area_le", "value": 1, "size_mm": 0}],
        [{"rule": "face_area_le", "value": 1, "size_mm": -0.1}],
        [{"rule": "face_area_le", "value": 1, "size_mm": "0.5"}],
        [{"rule": "face_area_le", "value": 1, "behavior": "medium"}],
        [{"rule": "face_area_le", "value": 1, "behavior": 1}],
        [{"rule": "centroid_axis_le", "value": 1}],
        [{"rule": "centroid_axis_le", "value": 1, "axis": "w"}],
        [{"rule": "centroid_axis_ge", "value": 1, "axis": None}],
    ],
)
def test_validate_face_selectors_rejects_invalid(raw: object) -> None:
    with pytest.raises(ValueError):
        validate_face_selectors(raw)


# ---------------------------------------------------------------------------
# selectors: resolution
# ---------------------------------------------------------------------------


def test_resolve_selectors_all_rules_and_aggregation() -> None:
    inv = _selector_inventory()
    selectors = [
        {"rule": "cylinder_radius_le", "value": 5},
        {"rule": "cylinder_radius_ge", "value": 10},
        {"rule": "face_area_le", "value": 100},
        {"rule": "centroid_axis_le", "value": 2, "axis": "x"},
        {"rule": "centroid_axis_ge", "value": 3, "axis": "y"},
        {"rule": "surface_type_contains", "value": "cyl"},
    ]
    result = resolve_face_selectors(inv, selectors)
    assert result["geometry_features_available"] is True
    rules = result["rules"]
    assert [r["index"] for r in rules] == list(range(len(selectors)))
    assert [r["matched_face_ids"] for r in rules] == [
        [11],
        [12],
        [11, 13],
        [11, 13],
        [12],
        [11, 12],
    ]
    assert all(r["error"] is None for r in rules)
    assert result["matched_face_ids"] == [11, 12, 13]


def test_resolve_selectors_unit_conversion() -> None:
    # raw unit cm: radius 0.5 cm = 5 mm, area 4 cm^2 = 400 mm^2,
    # centroid y = 2 cm = 20 mm
    inv = _inventory(
        [
            {
                "index": 0,
                "name": "cm_body",
                "vertices_raw": [[0.0, 0.0, 0.0], [10.0, 10.0, 10.0]],
                "volume_raw": 1000.0,
                "faces": [
                    {
                        "id": 7,
                        "area_raw": 4.0,
                        "centroid_raw": [0.0, 2.0, 0.0],
                        "surface_type": "Cylinder",
                        "radius_raw": 0.5,
                    }
                ],
            }
        ]
    )
    selectors = [
        {"rule": "cylinder_radius_le", "value": 5.0},
        {"rule": "cylinder_radius_le", "value": 4.99},
        {"rule": "face_area_le", "value": 400.0},
        {"rule": "face_area_le", "value": 399.0},
        {"rule": "centroid_axis_ge", "value": 20.0, "axis": "y"},
        {"rule": "centroid_axis_ge", "value": 20.1, "axis": "y"},
    ]
    result = resolve_face_selectors(inv, selectors, raw_length_unit="cm")
    assert [r["matched_face_ids"] for r in result["rules"]] == [
        [7],
        [],
        [7],
        [],
        [7],
        [],
    ]


def test_resolve_surface_type_contains_is_case_insensitive_substring() -> None:
    inv = _inventory(
        [
            _box_body(
                0,
                20.0,
                20.0,
                20.0,
                [
                    _torus_face(1, 1.0, 10.0),
                    {"id": 2, "area_raw": 10.0, "centroid_raw": [0.0, 0.0, 0.0], "surface_type": "Plane"},
                ],
            )
        ]
    )
    result = resolve_face_selectors(
        inv, [{"rule": "surface_type_contains", "value": "TOR"}]
    )
    assert result["rules"][0]["matched_face_ids"] == [1]
    assert result["matched_face_ids"] == [1]


def test_resolve_empty_selectors_returns_empty_matches() -> None:
    result = resolve_face_selectors(_selector_inventory(), [])
    assert result["rules"] == []
    assert result["matched_face_ids"] == []
    assert result["geometry_features_available"] is True
    result_none = resolve_face_selectors(_selector_inventory(), None)
    assert result_none["matched_face_ids"] == []


def test_resolve_legacy_inventory_without_surface_type_degrades() -> None:
    inv = _inventory(
        [
            {
                "index": 0,
                "name": "legacy",
                "vertices_raw": [[0.0, 0.0, 0.0], [20.0, 20.0, 20.0]],
                "volume_raw": 8000.0,
                "faces": [
                    {"id": 1, "area_raw": 100.0, "centroid_raw": [0.0, 0.0, 0.0]},
                    {"id": 2, "area_raw": 50.0, "radius_raw": 3.0},
                ],
            }
        ]
    )
    selectors = [
        {"rule": "cylinder_radius_le", "value": 5},
        {"rule": "face_area_le", "value": 100},
        {"rule": "surface_type_contains", "value": "cyl"},
        {"rule": "centroid_axis_le", "value": 1, "axis": "x"},
    ]
    result = resolve_face_selectors(inv, selectors)
    assert result["geometry_features_available"] is False
    rules = result["rules"]
    assert rules[0]["matched_face_ids"] == []
    assert rules[0]["error"] is not None
    assert rules[1]["matched_face_ids"] == [1, 2]
    assert rules[2]["matched_face_ids"] == []
    assert rules[2]["error"] is not None
    # face 2 lacks centroid_raw -> skipped with an error, face 1 matched
    assert rules[3]["matched_face_ids"] == [1]
    assert rules[3]["error"] is not None
    assert result["matched_face_ids"] == [1, 2]
    assert any("surface_type" in note for note in result["notes"])


def test_resolve_cylinder_face_missing_radius_degrades() -> None:
    inv = _inventory(
        [
            _box_body(
                0,
                20.0,
                20.0,
                20.0,
                [
                    {
                        "id": 5,
                        "area_raw": 100.0,
                        "centroid_raw": [0.0, 0.0, 0.0],
                        "surface_type": "Cylinder",
                    }
                ],
            )
        ]
    )
    result = resolve_face_selectors(
        inv, [{"rule": "cylinder_radius_le", "value": 10}]
    )
    assert result["rules"][0]["matched_face_ids"] == []
    assert result["rules"][0]["error"] is not None
    assert result["geometry_features_available"] is False


def test_resolve_duplicate_and_invalid_face_ids() -> None:
    inv = _inventory(
        [
            _box_body(
                0,
                20.0,
                20.0,
                20.0,
                [_plane_face(5, 10.0), _plane_face(5, 20.0)],
            ),
            _box_body(
                1,
                20.0,
                20.0,
                20.0,
                [_plane_face(3, 10.0), {"id": "x", "area_raw": 1.0, "surface_type": "Plane"}],
            ),
        ]
    )
    result = resolve_face_selectors(inv, [{"rule": "face_area_le", "value": 20}])
    assert result["rules"][0]["matched_face_ids"] == [3, 5]
    assert result["matched_face_ids"] == [3, 5]
    # P1-4: the face without a valid id is reported instead of silently skipped.
    assert result["rules"][0]["error"] is not None
    assert "id" in result["rules"][0]["error"]
    assert result["rules"][0]["skipped_no_valid_id"] == 1
    assert result["skipped_no_valid_id"] == 1


def test_resolve_selectors_faces_without_valid_id_are_counted_and_reported() -> None:
    inv = _inventory(
        [
            _box_body(
                0,
                20.0,
                20.0,
                20.0,
                [
                    _plane_face(4, 10.0),
                    {"id": "x", "area_raw": 1.0, "surface_type": "Plane"},
                    {"id": None, "area_raw": 1.0, "surface_type": "Plane"},
                    {"area_raw": 2.0, "surface_type": "Plane"},
                    {"id": 1.5, "area_raw": 1.0, "surface_type": "Plane"},
                    {"id": True, "area_raw": 1.0, "surface_type": "Plane"},
                ],
            )
        ]
    )
    result = resolve_face_selectors(inv, [{"rule": "face_area_le", "value": 20}])
    rule = result["rules"][0]
    assert rule["matched_face_ids"] == [4]
    assert rule["skipped_no_valid_id"] == 5
    assert rule["error"] is not None and "id×5" in rule["error"]
    assert result["skipped_no_valid_id"] == 5
    assert any("id×5" in note for note in result["notes"])


def test_resolve_selectors_all_faces_without_valid_id_returns_explicit_error() -> None:
    inv = _inventory(
        [
            _box_body(
                0,
                20.0,
                20.0,
                20.0,
                [
                    {"id": "x", "area_raw": 1.0, "surface_type": "Plane"},
                    {"id": None, "area_raw": 2.0, "surface_type": "Plane"},
                    {"area_raw": 3.0, "surface_type": "Plane"},
                ],
            )
        ]
    )
    result = resolve_face_selectors(inv, [{"rule": "face_area_le", "value": 20}])
    rule = result["rules"][0]
    assert rule["matched_face_ids"] == []
    assert result["matched_face_ids"] == []
    assert rule["error"] is not None
    assert rule["skipped_no_valid_id"] == 3
    assert result["skipped_no_valid_id"] == 3


@pytest.mark.parametrize(
    "inventory",
    [
        None,
        "bad",
        {},
        {"bodies": []},
        {"bodies": [None]},
        {"bodies": [{"vertices_raw": []}]},
        {"bodies": [{"vertices_raw": [[0.0, 1.0]]}]},
        {"bodies": [{"vertices_raw": [[0.0, 0.0, 0.0]], "faces": {}}]},
        {"bodies": [{"vertices_raw": [[0.0, 0.0, 0.0]], "faces": ["bad"]}]},
    ],
)
def test_resolve_invalid_inventory_rejected(inventory: object) -> None:
    with pytest.raises(ValueError):
        resolve_face_selectors(inventory, [{"rule": "face_area_le", "value": 1}])


def test_resolve_invalid_selector_raises() -> None:
    with pytest.raises(ValueError):
        resolve_face_selectors(
            _selector_inventory(), [{"rule": "no_such_rule", "value": 1}]
        )
    with pytest.raises(ValueError):
        resolve_face_selectors(
            _selector_inventory(), [{"rule": "centroid_axis_le", "value": 1}]
        )
    with pytest.raises(ValueError):
        resolve_face_selectors(
            _selector_inventory(),
            [{"rule": "face_area_le", "value": 1}],
            raw_length_unit="parsec",
        )
