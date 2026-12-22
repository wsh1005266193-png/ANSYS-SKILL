"""P0-2: multi-material static + gravity/pressure/bolt connections and hole proposals."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from cae_auto import pipeline
from cae_auto.ansys.materials_import import (
    LinearElasticMaterial,
    MultiMaterialStaticSetup,
    render_multi_material_static_setup,
)
from cae_auto.ansys.mechanical_bolts import BeamBoltEquivalent
from cae_auto.ansys.mechanical_static_loads import (
    ForceLoad,
    GravityLoad,
    PressureLoad,
)
from cae_auto.cli import main as cli_main
from cae_auto.contract import load_case_file
from cae_auto.contract.models import GravitySpec, MaterialSpec
from cae_auto.planning.bolts_resolver import propose_bolt_hole_pairs

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "cases" / "_benchmarks" / "bolt_cover_case"


def _fixture() -> tuple[object, dict]:
    bundle = load_case_file(FIXTURE / "case.yaml")
    inventory = json.loads(
        (FIXTURE / "observed_inventory.json").read_text(encoding="utf-8")
    )
    return bundle.case, inventory


def _two_material_bolt_case():
    case, inventory = _fixture()
    materials = [
        MaterialSpec(target="body:cavity", grade="5052-H34"),
        MaterialSpec(target="body:cover", grade="6061-T651"),
    ]
    updated = case.model_copy(
        update={
            "materials": materials,
            "gravity": GravitySpec(direction=(0.0, 0.0, -1.0), acceleration_m_s2=9.80665),
        }
    )
    return updated, inventory


def test_multimaterial_resolver_builds_bolts_gravity_script_compile_ready() -> None:
    case, inventory = _two_material_bolt_case()
    route, template, setup, readback, assumptions, resolution, resolved = (
        pipeline._prepare_route(
            case,
            inventory,
            element_size_mm=2.0,
            allow_model_default_material=False,
        )
    )
    assert route == "static_multimaterial"
    assert template == "Static Structural"
    assert setup.isascii()
    compile(setup, "<multimaterial_bolts>", "exec")
    assert readback.isascii()
    compile(readback, "<multimaterial_readback>", "exec")
    for token in (
        "@MATERIALS_XML@",
        "@GRAVITY_ENABLED@",
        "@FORCE_LOADS@",
        "@PRESSURE_LOADS@",
        "@BOLT_COUNT@",
        "@BOLTS_JSON@",
        "@BOLT_MATERIALS_XML@",
    ):
        assert token not in setup, token
    assert "GRAVITY_ENABLED = True" in setup
    assert "AddEarthGravity()" in setup
    assert "BOLT_COUNT = 4" in setup
    assert "conns.AddBeam()" in setup
    assert "contact.Suppressed = True" in setup
    assert "BOLT_304_STAINLESS" in setup
    assert 'BODY_MATERIALS = [[0, "5052-H34"], [1, "6061-T651"]]' in setup

    assert resolution["bolts"]["bolt_count"] == 4
    assert [p["reference_body_index"] for p in resolution["bolts"]["holes"]] == [0, 0, 0, 0]
    assert [p["mobile_body_index"] for p in resolution["bolts"]["holes"]] == [1, 1, 1, 1]
    assert any("bolt_connection" in item for item in assumptions)
    assert [m.name for m in resolved.setup.materials] == ["5052-H34", "6061-T651"]
    assert resolved.setup.gravity is not None
    assert resolved.setup.bolts == ()
    # resolution audits include base + bolt audits; bolts live in resolution["bolts"]
    assert len(resolution["audits"]) > len(resolved.audits)


def test_multimaterial_bolts_combined_setup_validates_and_renders() -> None:
    case, inventory = _two_material_bolt_case()
    base, bolt_resolved, combined = pipeline._resolve_multimaterial_for_case(
        case, inventory, element_size_mm=2.5
    )
    assert base.setup.bolts == ()
    assert bolt_resolved is not None and len(bolt_resolved.bolts) == 4
    assert len(combined.bolts) == 4
    assert combined.bolt_body_pairs == ((0, 1),) * 4
    assert combined.gravity is not None
    assert combined.element_size_mm == 2.5
    script = render_multi_material_static_setup(combined)
    assert script.isascii()
    compile(script, "<combined>", "exec")
    assert "BOLT_COUNT = 4" in script


def test_multimaterial_setup_extended_validation_and_legacy_force_still_works() -> None:
    material = LinearElasticMaterial("AL", 70.0e9, 0.33, 2700.0)
    bolt_material = LinearElasticMaterial("BOLT_304_STAINLESS", 193.0e9, 0.30, 7930.0)
    bolt = BeamBoltEquivalent(
        bolt_id="B1",
        reference_face_ids=(45,),
        mobile_face_ids=(96,),
        radius_mm=2.0,
        material="BOLT_304_STAINLESS",
        scoping="direct",
    )
    cfg = MultiMaterialStaticSetup(
        materials=(material,),
        body_materials=((0, "AL"), (1, "AL")),
        active_body_indices=(0, 1),
        fixed_face_ids=(1,),
        element_size_mm=2.0,
        gravity=GravityLoad(acceleration_m_s2=9.80665, direction=(0.0, 0.0, -1.0)),
        forces=(ForceLoad(face_ids=(2,), vector_N=(0.0, 0.0, -100.0)),),
        pressures=(PressureLoad(face_ids=(3,), magnitude_Pa=1000.0),),
        bolts=(bolt,),
        bolt_materials=(bolt_material,),
        bolt_body_pairs=((0, 1),),
    )
    cfg.validate()
    script = render_multi_material_static_setup(cfg)
    compile(script, "<cfg>", "exec")
    assert "GRAVITY_ENABLED = True" in script
    assert "BOLT_COUNT = 1" in script
    assert "AddEarthGravity()" in script
    assert "conns.AddBeam()" in script

    legacy = MultiMaterialStaticSetup(
        materials=(material,),
        body_materials=((0, "AL"),),
        active_body_indices=(0,),
        fixed_face_ids=(1,),
        force_face_ids=(2,),
        force_vector_N=(0.0, 0.0, -10.0),
        element_size_mm=2.0,
    )
    legacy_script = render_multi_material_static_setup(legacy)
    compile(legacy_script, "<legacy>", "exec")
    assert "FORCE_LOADS = []" in legacy_script
    with pytest.raises(ValueError, match="至少需要 gravity"):
        MultiMaterialStaticSetup(
            materials=(material,),
            body_materials=((0, "AL"),),
            active_body_indices=(0,),
            fixed_face_ids=(1,),
            element_size_mm=2.0,
        ).validate()


def test_propose_bolt_hole_pairs_and_cli(capsys: pytest.CaptureFixture[str]) -> None:
    _, inventory = _fixture()
    candidates = propose_bolt_hole_pairs(
        inventory, reference_body_index=0, mobile_body_index=1
    )
    assert len(candidates) == 4
    assert [c["index"] for c in candidates] == [1, 2, 3, 4]
    positions = sorted(
        (round(c["position_mm"][0], 3), round(c["position_mm"][1], 3)) for c in candidates
    )
    assert positions == [(15.0, 15.0), (15.0, 25.0), (45.0, 15.0), (45.0, 25.0)]
    assert all(c["diameter_mm"] == 4.0 for c in candidates)
    assert all(c["axis_angle_deg"] == pytest.approx(0.0, abs=1e-6) for c in candidates)
    assert all(c["axis_distance_mm"] == pytest.approx(0.0, abs=1e-6) for c in candidates)
    first = candidates[0]
    assert first["reference_face_id"] in {45, 46, 47, 48}
    assert first["mobile_face_id"] in {96, 97, 98, 99}
    assert first["diameter_range_mm"][0] <= 4.0 <= first["diameter_range_mm"][1]

    inv_path = FIXTURE / "observed_inventory.json"
    rc = cli_main(
        [
            "bolt-candidates",
            str(inv_path),
            "--reference-body",
            "0",
            "--mobile-body",
            "1",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "succeeded"
    assert payload["count"] == 4
    rc = cli_main(
        [
            "bolt-candidates",
            str(inv_path),
            "--reference-body",
            "0",
            "--mobile-body",
            "0",
        ]
    )
    assert rc == 2
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["status"] == "rejected"
