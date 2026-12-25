"""Offline tests for simplified beam bolt connections with auto hole matching."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
import yaml

import cae_auto.pipeline as pipeline
from cae_auto.ansys.mechanical_static_loads import render_mechanical_static_loads_setup
from cae_auto.contract.models import BoltSpec, CaseSpec
from cae_auto.planning.bolts_resolver import (
    BOLT_304_MODEL_NAME,
    BoltHoleMatchError,
    UnsupportedBoltsScope,
    build_bolt_connection_from_case,
)
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case


def _inventory(*, include_geometry: bool = True) -> dict:
    base_cylinders = []
    for index, (x, y) in enumerate(((15.0, 15.0), (45.0, 15.0), (15.0, 25.0), (45.0, 25.0))):
        base_cylinders.append(
            {
                "id": 101 + index,
                "area_raw": 103.5,
                "centroid_raw": [x, y, 5.0],
                **(
                    {
                        "surface_type": "GeoSurfaceCylinder",
                        "radius_raw": 1.65,
                        "axis_point_raw": [x, y, 5.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                    }
                    if include_geometry
                    else {}
                ),
            }
        )
    cover_cylinders = []
    for index, (x, y) in enumerate(((15.0, 15.0), (45.0, 15.0), (15.0, 25.0), (45.0, 25.0))):
        cover_cylinders.append(
            {
                "id": 201 + index,
                "area_raw": 56.45,
                "centroid_raw": [x, y, 12.0],
                **(
                    {
                        "surface_type": "GeoSurfaceCylinder",
                        "radius_raw": 2.25,
                        "axis_point_raw": [x, y, 12.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                    }
                    if include_geometry
                    else {}
                ),
            }
        )
    base_faces = base_cylinders + [
        {
            "id": 21,
            "area_raw": 2366.0,
            "centroid_raw": [30.0, 20.0, 0.0],
            **( {"surface_type": "GeoSurfacePlane"} if include_geometry else {} ),
        }
    ]
    cover_faces = cover_cylinders + [
        {
            "id": 11,
            "area_raw": 2336.0,
            "centroid_raw": [30.0, 20.0, 14.0],
            **( {"surface_type": "GeoSurfacePlane"} if include_geometry else {} ),
        }
    ]
    return {
        "schema_version": "1.0",
        "body_count": 2,
        "bodies": [
            {"index": 0, "name": "Base|Solid", "suppressed": False, "faces": base_faces},
            {"index": 1, "name": "Cover|Solid", "suppressed": False, "faces": cover_faces},
        ],
    }


def _case_payload(*, bolts: list | None = None, materials: list | None = None) -> dict:
    if materials is None:
        materials = [
            {
                "target": "body:all",
                "properties": {
                    "youngs_modulus_Pa": 70.0e9,
                    "poisson_ratio": 0.33,
                    "density_kg_m3": 2700.0,
                },
            }
        ]
    if bolts is None:
        bolts = [
            {
                "id": "B1",
                "position_mm": [15.0, 15.0, 10.0],
                "axis": [0.0, 0.0, 1.0],
                "diameter_mm": 4.0,
                "connection": "beam",
                "reference_body": "body:base",
                "mobile_body": "body:cover",
            }
        ]
    return {
        "schema_version": "1.0",
        "case_id": "bolt_cover_unit",
        "model": {"file": "model.step", "units": "mm"},
        "materials": materials,
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0.0, 0.0, -1000.0]}],
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "bolts": bolts,
        "selection_rules": {
            "body:all": {"mode": "body_ids", "ids": [0, 1]},
            "body:base": {"mode": "body_ids", "ids": [0]},
            "body:cover": {"mode": "body_ids", "ids": [1]},
            "face:F_load": {"mode": "face_ids", "ids": [11]},
            "face:F_fixed": {"mode": "face_ids", "ids": [21]},
        },
    }


def _case(**kwargs) -> CaseSpec:
    return CaseSpec.model_validate(_case_payload(**kwargs))


def test_default_bolt_material_is_304_stainless_imported() -> None:
    resolved = build_bolt_connection_from_case(_case(), _inventory())
    assert len(resolved.bolts) == 1
    beam = resolved.bolts[0]
    assert beam.bolt_id == "B1"
    assert beam.reference_face_ids == (101,)
    assert beam.mobile_face_ids == (201,)
    assert beam.radius_mm == pytest.approx(2.0)
    assert beam.scoping == "direct"
    assert beam.material == BOLT_304_MODEL_NAME
    assert [material.name for material in resolved.materials] == [BOLT_304_MODEL_NAME]
    material = resolved.materials[0]
    assert material.youngs_modulus_Pa == pytest.approx(193.0e9)
    assert material.poisson_ratio == pytest.approx(0.30)
    assert material.density_kg_m3 == pytest.approx(7930.0)
    record = resolved.material_records[0]
    assert record.requested_name == "304不锈钢"
    assert record.model_name == BOLT_304_MODEL_NAME
    assert record.imported is True
    assert any("304" in item and "193" in item for item in resolved.assumptions)


def test_bolt_material_can_be_changed_to_custom_properties() -> None:
    bolt = {
        "id": "B1",
        "position_mm": [15.0, 15.0, 10.0],
        "axis": [0.0, 0.0, 1.0],
        "diameter_mm": 4.0,
        "connection": "beam",
        "reference_body": "body:base",
        "mobile_body": "body:cover",
        "material": "钛合金 TC4",
        "material_properties": {
            "youngs_modulus_Pa": 114.0e9,
            "poisson_ratio": 0.34,
            "density_kg_m3": 4430.0,
        },
    }
    resolved = build_bolt_connection_from_case(_case(bolts=[bolt]), _inventory())
    assert resolved.bolts[0].material == "BOLT_MAT_01"
    assert len(resolved.materials) == 1
    assert resolved.materials[0].name == "BOLT_MAT_01"
    assert resolved.materials[0].youngs_modulus_Pa == pytest.approx(114.0e9)
    assert resolved.material_records[0].requested_name == "钛合金 TC4"


def test_bolt_material_can_name_existing_model_material() -> None:
    bolt = {
        "id": "B1",
        "position_mm": [15.0, 15.0, 10.0],
        "axis": [0.0, 0.0, 1.0],
        "diameter_mm": 4.0,
        "connection": "beam",
        "reference_body": "body:base",
        "mobile_body": "body:cover",
        "material": "Structural Steel",
    }
    resolved = build_bolt_connection_from_case(_case(bolts=[bolt]), _inventory())
    assert resolved.bolts[0].material == "Structural Steel"
    assert resolved.materials == ()
    assert resolved.material_records[0].imported is False


def test_effective_diameter_controls_beam_radius_but_holes_use_nominal() -> None:
    bolt = {
        "id": "B1",
        "position_mm": [15.0, 15.0, 10.0],
        "axis": [0.0, 0.0, 1.0],
        "diameter_mm": 4.0,
        "effective_diameter_mm": 3.2,
        "connection": "beam",
        "reference_body": "body:base",
        "mobile_body": "body:cover",
    }
    resolved = build_bolt_connection_from_case(_case(bolts=[bolt]), _inventory())
    assert resolved.bolts[0].radius_mm == pytest.approx(1.6)


def test_multiple_bolts_and_audit_records() -> None:
    bolts = [
        {
            "id": f"B{i + 1}",
            "position_mm": [x, y, 10.0],
            "axis": [0.0, 0.0, 1.0],
            "diameter_mm": 4.0,
            "connection": "beam",
            "reference_body": "body:base",
            "mobile_body": "body:cover",
        }
        for i, (x, y) in enumerate(((15.0, 15.0), (45.0, 15.0), (15.0, 25.0), (45.0, 25.0)))
    ]
    resolved = build_bolt_connection_from_case(_case(bolts=bolts), _inventory())
    assert len(resolved.bolts) == 4
    assert [b.reference_face_ids[0] for b in resolved.bolts] == [101, 102, 103, 104]
    assert [b.mobile_face_ids[0] for b in resolved.bolts] == [201, 202, 203, 204]
    assert {h.reference_body_index for h in resolved.holes} == {0}
    assert {h.mobile_body_index for h in resolved.holes} == {1}
    assert len(resolved.audits) == 8


def test_ambiguous_hole_fails() -> None:
    inv = _inventory()
    inv["bodies"][1]["faces"].append(
        {
            "id": 299,
            "area_raw": 12.0,
            "centroid_raw": [15.0, 15.0, 12.0],
            "surface_type": "GeoSurfaceCylinder",
            "radius_raw": 2.1,
            "axis_point_raw": [15.0, 15.0, 12.0],
            "axis_direction_raw": [0.0, 0.0, 1.0],
        }
    )
    with pytest.raises(BoltHoleMatchError, match="多个候选"):
        build_bolt_connection_from_case(_case(), inv)


def test_missing_hole_fails_with_candidates_hint() -> None:
    case = _case(
        bolts=[
            {
                "id": "B1",
                "position_mm": [20.0, 15.0, 10.0],
                "axis": [0.0, 0.0, 1.0],
                "diameter_mm": 4.0,
                "connection": "beam",
                "reference_body": "body:base",
                "mobile_body": "body:cover",
            }
        ]
    )
    with pytest.raises(BoltHoleMatchError, match="未找到"):
        build_bolt_connection_from_case(case, _inventory())


def test_wrong_axis_and_radius_fail() -> None:
    base = _case_payload()
    tilted = copy.deepcopy(base)
    tilted["bolts"][0]["axis"] = [0.2, 0.0, 1.0]
    with pytest.raises(BoltHoleMatchError, match="未找到"):
        build_bolt_connection_from_case(_case(bolts=tilted["bolts"]), _inventory())
    too_big = copy.deepcopy(base)
    too_big["bolts"][0]["diameter_mm"] = 8.0
    with pytest.raises(BoltHoleMatchError, match="未找到"):
        build_bolt_connection_from_case(_case(bolts=too_big["bolts"]), _inventory())


def test_old_inventory_without_geometry_is_rejected() -> None:
    with pytest.raises(UnsupportedBoltsScope, match="重新运行 inventory"):
        build_bolt_connection_from_case(_case(), _inventory(include_geometry=False))


def test_manual_face_override_works_without_geometry_inventory() -> None:
    base = _case_payload()
    bolt = base["bolts"][0]
    bolt["reference_face_ids"] = [101]
    bolt["mobile_face_ids"] = [201]
    with pytest.raises(BoltHoleMatchError, match="allow_non_cylindrical_faces"):
        build_bolt_connection_from_case(
            _case(bolts=base["bolts"]), _inventory(include_geometry=False)
        )
    bolt["allow_non_cylindrical_faces"] = True
    resolved = build_bolt_connection_from_case(
        _case(bolts=base["bolts"]), _inventory(include_geometry=False)
    )
    assert resolved.bolts[0].reference_face_ids == (101,)
    assert resolved.bolts[0].mobile_face_ids == (201,)
    assert resolved.bolts[0].radius_mm == pytest.approx(2.0)
    assert any("手动指定面" in item or "手工指定面" in item for item in resolved.assumptions)
    # missing/wrong-body face is rejected with available IDs listed
    bad = copy.deepcopy(base)
    bad["bolts"][0]["reference_face_ids"] = [201]
    with pytest.raises(BoltHoleMatchError, match="不属于 body"):
        build_bolt_connection_from_case(_case(bolts=bad["bolts"]), _inventory())


def test_contract_manual_override_requires_both_sides() -> None:
    base = _case_payload()
    base["bolts"][0]["reference_face_ids"] = [101]
    with pytest.raises(Exception):
        CaseSpec.model_validate(base)


def test_preload_and_non_beam_bolt_are_rejected_by_resolver() -> None:
    base = _case_payload()
    preload = copy.deepcopy(base)
    preload["bolts"][0]["preload_N"] = 1000.0
    with pytest.raises(UnsupportedBoltsScope, match="preload_N"):
        build_bolt_connection_from_case(_case(bolts=preload["bolts"]), _inventory())
    bonded = {
        "id": "B1",
        "position_mm": [15.0, 15.0, 10.0],
        "connection": "bonded_equivalent",
    }
    with pytest.raises(UnsupportedBoltsScope, match="connection='beam'"):
        build_bolt_connection_from_case(_case(bolts=[bonded]), _inventory())


def test_duplicate_hole_face_reuse_rejected() -> None:
    bolts = [
        {
            "id": "B1",
            "position_mm": [15.0, 15.0, 10.0],
            "axis": [0.0, 0.0, 1.0],
            "diameter_mm": 4.0,
            "connection": "beam",
            "reference_body": "body:base",
            "mobile_body": "body:cover",
        },
        {
            "id": "B2",
            "position_mm": [15.0, 15.0, 10.0],
            "axis": [0.0, 0.0, 1.0],
            "diameter_mm": 4.0,
            "connection": "beam",
            "reference_body": "body:base",
            "mobile_body": "body:cover",
        },
    ]
    with pytest.raises(BoltHoleMatchError, match="同一"):
        build_bolt_connection_from_case(_case(bolts=bolts), _inventory())


def test_pipeline_classification_and_combined_setup() -> None:
    case = _case()
    assert pipeline.classify_case(case) == "static_loads"
    base, bolt_resolved, combined = pipeline._resolve_static_loads_for_case(
        case, _inventory(), element_size_mm=2.0
    )
    assert base.setup.bolts == ()
    assert len(combined.bolts) == 1
    assert combined.bolt_body_pairs == ((0, 1),)
    assert combined.bolts[0].bolt_id == "B1"
    assert [m.name for m in combined.bolt_materials] == [BOLT_304_MODEL_NAME]
    script = render_mechanical_static_loads_setup(combined)
    assert script.isascii()
    compile(script, "<static_loads_bolts>", "exec")
    assert "BOLT_COUNT = 1" in script
    assert "AddBeam()" in script
    assert "contact.Suppressed = True" in script
    assert "BOLT_304_STAINLESS" in script
    assert "BOLT_MATERIALS_XML" in script
    assert "@BOLT_COUNT@" not in script
    assert "@BOLTS_JSON@" not in script
    assert "@BOLT_MATERIALS_XML@" not in script


def test_direct_static_loads_resolver_still_rejects_bolts() -> None:
    with pytest.raises(ValueError, match="bolts"):
        build_static_loads_setup_from_case(_case(), _inventory(), element_size_mm=2.0)


def test_pipeline_rejects_bolt_outside_static_routes_and_accepts_multimaterial() -> None:
    base = _case_payload()
    # 显式 bonded_equivalent 仍被统一流水线拒绝
    bonded = {
        "id": "B1",
        "position_mm": [15.0, 15.0, 10.0],
        "connection": "bonded_equivalent",
    }
    with pytest.raises(pipeline.UnsupportedPipelineCase, match="螺栓"):
        pipeline.classify_case(_case(bolts=[bonded]))
    # beam bolts + two materials now route to static_multimaterial (P0-2)
    materials = [
        {
            "target": "body:base",
            "properties": {"youngs_modulus_Pa": 70.0e9, "poisson_ratio": 0.33, "density_kg_m3": 2700.0},
        },
        {
            "target": "body:cover",
            "properties": {"youngs_modulus_Pa": 210.0e9, "poisson_ratio": 0.30, "density_kg_m3": 7850.0},
        },
    ]
    assert pipeline.classify_case(_case(materials=materials)) == "static_multimaterial"
    # Bolt on non-static routes (thermal/RV) is still rejected by classification.
    case = _case()
    with_thermal = case.model_copy(update={"thermal": object()})
    with pytest.raises(pipeline.UnsupportedPipelineCase, match="螺栓|thermal"):
        pipeline.classify_case(with_thermal)


def test_preview_case_validates_bolt_holes(tmp_path: Path) -> None:
    model = tmp_path / "model.step"
    model.write_bytes(b"dummy-step")
    payload = _case_payload()
    payload["model"]["file"] = str(model)
    inv = _inventory()
    inv["model_sha256"] = hashlib.sha256(model.read_bytes()).hexdigest()
    (tmp_path / "observed_inventory.json").write_text(json.dumps(inv), encoding="utf-8")
    case_path = tmp_path / "case.yaml"
    case_path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    preview = pipeline.preview_case(case_path)
    assert preview["single_route"] == "static_loads"
    assert preview["one_shot_supported"] is True, preview["blockers"]
    assert preview["blockers"] == []
    assert preview["bolt_resolution"]["bolt_count"] == 1

    bad = copy.deepcopy(payload)
    bad["bolts"][0]["position_mm"] = [20.0, 15.0, 10.0]
    bad_case = tmp_path / "bad.yaml"
    bad_case.write_text(yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8")
    bad_preview = pipeline.preview_case(bad_case)
    assert bad_preview["one_shot_supported"] is False
    assert any("bolts:" in item for item in bad_preview["blockers"])


def test_manual_plane_face_rejected_by_default_and_explicit_override_allowed() -> None:
    base = _case_payload()
    bolt = base["bolts"][0]
    bolt["reference_face_ids"] = [21]
    bolt["mobile_face_ids"] = [11]
    with pytest.raises(BoltHoleMatchError, match="不是圆柱面"):
        build_bolt_connection_from_case(_case(bolts=base["bolts"]), _inventory())
    bolt["allow_non_cylindrical_faces"] = True
    resolved = build_bolt_connection_from_case(_case(bolts=base["bolts"]), _inventory())
    assert resolved.bolts[0].reference_face_ids == (21,)
    assert resolved.bolts[0].mobile_face_ids == (11,)
    assert any("非圆柱面" in item and "allow_non_cylindrical_faces=true" in item for item in resolved.assumptions)


def test_manual_cylinder_faces_backfill_radius_and_axis_and_warn_on_ratio() -> None:
    base = _case_payload()
    bolt = base["bolts"][0]
    bolt["reference_face_ids"] = [101]
    bolt["mobile_face_ids"] = [201]
    resolved = build_bolt_connection_from_case(_case(bolts=base["bolts"]), _inventory())
    hole = resolved.holes[0]
    assert hole.reference_radius_raw == pytest.approx(1.65)
    assert hole.mobile_radius_raw == pytest.approx(2.25)
    assert hole.reference_axis_point_raw == pytest.approx((15.0, 15.0, 5.0))
    assert hole.mobile_axis_point_raw == pytest.approx((15.0, 15.0, 12.0))
    # huge diameter: manual cylinder radius ratio is outside the auto-match band -> warning note
    big = _case_payload()
    big_bolt = big["bolts"][0]
    big_bolt["diameter_mm"] = 8.0
    big_bolt["reference_face_ids"] = [101]
    big_bolt["mobile_face_ids"] = [201]
    warned = build_bolt_connection_from_case(_case(bolts=big["bolts"]), _inventory())
    assert any("超出" in item and "复核" in item for item in warned.assumptions)
