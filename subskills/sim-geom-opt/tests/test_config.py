from __future__ import annotations

import math
from pathlib import Path

import pytest

from sim_geom_opt.config import (
    MODES,
    FeatureRules,
    ModelSize,
    Tolerances,
    config_from_mapping,
    conservative_rules_for,
    load_config,
    normalize_mode,
    resolve_tolerances,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("structural", "structural"),
        ("structure", "structural"),
        ("thermal", "thermal-steady"),
        ("thermal_steady", "thermal-steady"),
        ("thermal-transient", "thermal-transient"),
        ("icepak", "icepak"),
        ("ANSYS-Icepak", "icepak"),
    ],
)
def test_normalize_mode(raw: str, expected: str) -> None:
    assert normalize_mode(raw) == expected


def test_normalize_mode_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="未知 mode"):
        normalize_mode("  not-a-mode  ")


def test_default_profiles_are_independent() -> None:
    structural = config_from_mapping({"mode": "structural"})
    steady = config_from_mapping({"mode": "thermal-steady"})
    transient = config_from_mapping({"mode": "thermal-transient"})
    icepak = config_from_mapping({"mode": "icepak"})
    assert structural.rules.small_holes and structural.rules.small_bosses
    assert structural.rules.planar_slivers
    for cfg in (steady, transient, icepak):
        assert not cfg.rules.small_holes
        assert not cfg.rules.small_bosses
        assert not cfg.rules.planar_slivers
        assert cfg.rules.fillets and cfg.rules.sliver_faces
    assert transient.profile.default_protection_margin_factor > steady.profile.default_protection_margin_factor
    assert icepak.profile.default_protection_margin_factor > 0.0
    assert set(MODES) == {"structural", "thermal-steady", "thermal-transient", "icepak"}


def test_rule_override_and_explicit_tracking() -> None:
    cfg = config_from_mapping(
        {"mode": "thermal-steady", "rules": {"planar_slivers": True, "small_holes": False}}
    )
    assert cfg.rules.planar_slivers is True
    assert cfg.rules.small_holes is False
    assert cfg.explicit_rules == {"planar_slivers", "small_holes"}


def test_mode_mismatch_between_cli_and_config_rejected() -> None:
    with pytest.raises(ValueError, match="不一致"):
        config_from_mapping({"mode": "thermal-steady"}, cli_mode="structural")


@pytest.mark.parametrize(
    "payload",
    [
        {"unknown_key": 1},
        {"rules": {"unknown_rule": True}},
        {"rules": {"fillets": "yes"}},
        {"tolerances": {"unknown": 1.0}},
        {"tolerances": {"small_fillet_radius": -1.0}},
        {"tolerances": {"max_volume_change_percent": 0}},
        {"tolerances": {"max_volume_change_percent": 101}},
        {"tolerances": {"small_hole_radius": True}},
        {"unify_same_domain": "true"},
        {"protected_solids": [1, 0]},
        {"protected_regions": "not-a-list"},
    ],
)
def test_invalid_config_rejected(payload: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        config_from_mapping(payload)


def test_region_validation_and_mode_specific_kinds() -> None:
    cfg = config_from_mapping(
        {
            "mode": "icepak",
            "protected_regions": [
                {"name": "fin", "kind": "heatsink", "box": {"min": [0, 0, 0], "max": [1, 1, 1]}},
                {"name": "fan", "kind": "fan", "sphere": {"center": [0, 0, 0], "radius": 2}},
                {"name": "ids", "kind": "airflow", "face_ids": [1, 2], "margin": 0.5},
            ],
        }
    )
    assert len(cfg.protected_regions) == 3
    assert cfg.protected_regions[0].to_dict()["kind"] == "heatsink"
    with pytest.raises(ValueError, match="不适用于当前模块"):
        config_from_mapping(
            {
                "mode": "thermal-steady",
                "protected_regions": [
                    {"name": "bad", "kind": "load", "box": {"min": [0, 0, 0], "max": [1, 1, 1]}}
                ],
            }
        )
    with pytest.raises(ValueError):
        config_from_mapping({"mode": "structural", "protected_regions": [{"kind": "keep"}]})
    with pytest.raises(ValueError, match="min <= max"):
        config_from_mapping(
            {
                "mode": "structural",
                "protected_regions": [
                    {"kind": "load", "box": {"min": [2, 0, 0], "max": [1, 1, 1]}}
                ],
            }
        )
    with pytest.raises(ValueError, match="radius"):
        config_from_mapping(
            {
                "mode": "structural",
                "protected_regions": [
                    {"kind": "load", "sphere": {"center": [0, 0, 0], "radius": 0}}
                ],
            }
        )
    with pytest.raises(ValueError, match="face_ids"):
        config_from_mapping(
            {"mode": "structural", "protected_regions": [{"kind": "keep", "face_ids": [0]}]}
        )


def test_structural_no_regions_is_conservative_but_explicit_override_honored() -> None:
    default = config_from_mapping({"mode": "structural"})
    rules, warnings = conservative_rules_for(default)
    assert rules.small_holes is False and rules.small_bosses is False
    assert rules.fillets is True
    assert warnings

    explicit = config_from_mapping(
        {"mode": "structural", "rules": {"small_holes": True}}
    )
    rules2, warnings2 = conservative_rules_for(explicit)
    assert rules2.small_holes is True
    assert rules2.small_bosses is False
    assert warnings2

    with_region = config_from_mapping(
        {
            "mode": "structural",
            "protected_regions": [
                {"name": "load", "kind": "load", "box": {"min": [0, 0, 0], "max": [1, 1, 1]}}
            ],
        }
    )
    rules3, warnings3 = conservative_rules_for(with_region)
    assert rules3.small_holes is True and rules3.small_bosses is True
    assert warnings3 == []


def test_resolve_tolerances_auto_and_override() -> None:
    size = ModelSize(bbox_diagonal=100.0, surface_area=10000.0, solid_count=1)
    resolved = resolve_tolerances(Tolerances(), size, "structural")
    assert math.isclose(resolved.small_fillet_radius, 2.0)
    assert math.isclose(resolved.tiny_face_area, 3.0)
    assert math.isclose(resolved.max_volume_change_percent, 2.0)
    assert resolved.protection_margin == 0.0

    custom = resolve_tolerances(
        Tolerances(small_fillet_radius=0.9, protection_margin=1.5), size, "thermal-transient"
    )
    assert custom.small_fillet_radius == 0.9
    assert custom.protection_margin == 1.5
    assert resolve_tolerances(Tolerances(), size, "thermal-transient").protection_margin == pytest.approx(2.0)
    with pytest.raises(ValueError):
        resolve_tolerances(Tolerances(), ModelSize(0.0, 1.0, 1), "structural")
    with pytest.raises(ValueError):
        resolve_tolerances(Tolerances(small_hole_radius=-1.0), size, "structural")


def test_load_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "missing.yaml")
