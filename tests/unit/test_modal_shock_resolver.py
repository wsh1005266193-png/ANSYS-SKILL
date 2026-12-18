from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.contract import load_case_file
from cae_auto.contract.models import MaterialSpec, StructuralProperties
from cae_auto.planning.modal_shock_resolver import (
    UnsupportedModalShockScope,
    build_modal_shock_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "cases" / "_benchmarks" / "shock_srs_case"


def _fixture():
    case = load_case_file(CASE_DIR / "case.yaml").case
    inv = json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))
    return case, inv


def test_srs_contract_maps_to_verified_shock_config() -> None:
    case, inv = _fixture()
    resolved = build_modal_shock_setup_from_case(case, inv, element_size_mm=2.0)
    s = resolved.setup
    assert resolved.active_body_ids == (1,)
    assert s.active_body_indices == (1,)
    assert s.fixed_face_ids == (368,)
    assert s.direction == "Y"
    assert s.damping_ratio == 0.02
    assert s.mode_combination == "CQC"
    assert [(p.frequency_hz, p.acceleration_g) for p in s.srs_points] == [(20.0, 1.0), (20000.0, 1.0)]
    assert any("默认 0.02" in a for a in resolved.assumptions)


def test_srs_accepts_explicit_material_and_rejects_requested_metrics() -> None:
    case, inv = _fixture()
    props = StructuralProperties(
        youngs_modulus_Pa=70e9, poisson_ratio=0.33, density_kg_m3=2700.0
    )
    material = MaterialSpec(target="body:beam", grade="AL", properties=props)
    resolved = build_modal_shock_setup_from_case(
        case.model_copy(update={"materials": [material]}), inv, element_size_mm=2.0
    )
    assert resolved.setup.material is not None
    assert resolved.setup.material.label == "AL"
    assert resolved.setup.material.youngs_modulus_Pa == pytest.approx(70e9)
    with pytest.raises(UnsupportedModalShockScope, match="requested_metrics"):
        build_modal_shock_setup_from_case(
            case.model_copy(update={"requested_metrics": ["max_shock_stress"]}), inv, element_size_mm=2.0
        )
