from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.contract import load_case_file
from cae_auto.contract.models import MaterialSpec, StructuralProperties
from cae_auto.planning.modal_random_resolver import (
    UnsupportedRandomVibrationScope,
    build_modal_random_setup_from_case,
)
from cae_auto.planning.multimaterial_resolver import (
    build_multimaterial_static_setup_from_case,
)
from cae_auto.planning.static_loads_resolver import (
    UnsupportedStaticScope,
    build_static_loads_setup_from_case,
)
from cae_auto.planning.thermal_resolver import (
    UnsupportedThermalScope,
    build_thermal_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"


def _load(name: str):
    case = load_case_file(BENCH / name / "case.yaml").case
    inventory = json.loads((BENCH / name / "observed_inventory.json").read_text(encoding="utf-8"))
    return case, inventory


def test_all_four_resolvers_reject_nonempty_requested_metrics() -> None:
    load_case, load_inv = _load("cantilever_loads_case")
    bad = load_case.model_copy(update={"requested_metrics": ["von_mises_max"]})
    with pytest.raises(UnsupportedStaticScope, match="requested_metrics"):
        build_static_loads_setup_from_case(bad, load_inv, element_size_mm=2.0)

    mm_case, mm_inv = _load("two_bar_multimaterial")
    bad = mm_case.model_copy(update={"requested_metrics": ["von_mises_max"]})
    with pytest.raises(UnsupportedStaticScope, match="requested_metrics"):
        build_multimaterial_static_setup_from_case(bad, mm_inv, element_size_mm=2.5)

    thermal_case, thermal_inv = _load("thermal_case")
    bad = thermal_case.model_copy(update={"requested_metrics": ["max_temperature"]})
    with pytest.raises(UnsupportedThermalScope, match="requested_metrics"):
        build_thermal_setup_from_case(bad, thermal_inv, element_size_mm=2.0, allow_model_default_material=True)

    rv_case, rv_inv = _load("rv_case")
    bad = rv_case.model_copy(update={"requested_metrics": ["random_1sigma_stress"]})
    with pytest.raises(UnsupportedRandomVibrationScope, match="requested_metrics"):
        build_modal_random_setup_from_case(bad, rv_inv, element_size_mm=2.0)


def test_static_and_rv_reject_unapplied_optional_material_properties() -> None:
    load_case, load_inv = _load("cantilever_loads_case")
    props = load_case.materials[0].properties.model_copy(update={"thermal_conductivity_W_mK": 60.5})
    material = load_case.materials[0].model_copy(update={"properties": props})
    bad = load_case.model_copy(update={"materials": [material]})
    with pytest.raises(UnsupportedStaticScope, match="thermal_conductivity_W_mK"):
        build_static_loads_setup_from_case(bad, load_inv, element_size_mm=2.0)

    rv_case, rv_inv = _load("rv_case")
    props2 = rv_case.materials[0].properties.model_copy(update={"yield_strength_Pa": 250.0e6})
    mat2 = rv_case.materials[0].model_copy(update={"properties": props2})
    bad_rv = rv_case.model_copy(update={"materials": [mat2]})
    with pytest.raises(UnsupportedRandomVibrationScope, match="yield_strength_Pa"):
        build_modal_random_setup_from_case(bad_rv, rv_inv, element_size_mm=2.0)


def test_thermal_structural_only_fields_are_explicitly_recorded_not_applied() -> None:
    thermal_case, thermal_inv = _load("thermal_case")
    props = StructuralProperties(
        youngs_modulus_Pa=70.0e9, poisson_ratio=0.33, density_kg_m3=2700.0
    )
    material = MaterialSpec(target="body:beam", grade="AL-LIKE", properties=props)
    c = thermal_case.model_copy(update={"materials": [material]})
    resolved = build_thermal_setup_from_case(
        c, thermal_inv, element_size_mm=2.0, allow_model_default_material=True
    )
    text = " ".join(resolved.assumptions)
    assert "youngs_modulus_Pa" in text and "density_kg_m3" in text
    assert "不应用" in text
