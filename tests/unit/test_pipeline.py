from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.contract import load_case_file
from cae_auto.contract.models import ForceLoad
from cae_auto.pipeline import (
    UnsupportedPipelineCase,
    _summarize_metrics,
    classify_case,
    preview_case,
    run_case,
)

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"


@pytest.mark.parametrize(
    ("fixture", "route"),
    [
        ("cantilever_static", "static_loads"),
        ("cantilever_loads_case", "static_loads"),
        ("two_bar_multimaterial", "static_multimaterial"),
        ("thermal_case", "steady_thermal"),
        ("rv_case", "random_vibration"),
        ("coupled_thermal_case", "thermal_structural_one_way"),
    ],
)
def test_route_classification_for_real_fixtures(fixture: str, route: str) -> None:
    case = load_case_file(BENCH / fixture / "case.yaml").case
    assert classify_case(case) == route


def test_combined_thermal_static_is_explicitly_not_one_shot() -> None:
    case = load_case_file(BENCH / "thermal_case" / "case.yaml").case
    mixed = case.model_copy(
        update={
            "loads": [ForceLoad(type="force", target="face:F_sink", vector_N=(1.0, 0.0, 0.0))]
        }
    )
    with pytest.raises(UnsupportedPipelineCase, match="thermal \\+ static"):
        classify_case(mixed)


def test_srs_routes_to_dedicated_prototype_but_other_modes_and_bolts_reject() -> None:
    case = load_case_file(BENCH / "cantilever_static" / "case.yaml").case
    from cae_auto.contract.models import BoltSpec
    from cae_auto.contract.models import ShockTimeHistorySpec, TimeHistoryPoint

    bolted = case.model_copy(update={"bolts": [BoltSpec(id="B1", position_mm=(1.0, 2.0, 3.0))]})
    with pytest.raises(UnsupportedPipelineCase, match="螺栓"):
        classify_case(bolted)
    srs_case = load_case_file(BENCH / "shock_srs_case" / "case.yaml").case
    assert classify_case(srs_case) == "response_spectrum_srs"
    time_history = case.model_copy(
        update={
            "shock": ShockTimeHistorySpec(
                kind="time_history",
                direction="Z",
                samples=[
                    TimeHistoryPoint(time_s=0.0, acceleration_g=0.0),
                    TimeHistoryPoint(time_s=0.001, acceleration_g=5.0),
                    TimeHistoryPoint(time_s=0.002, acceleration_g=0.0),
                ],
            )
        }
    )
    with pytest.raises(UnsupportedPipelineCase, match="shock.kind='srs'"):
        classify_case(time_history)


def test_metric_summaries_parse_real_schema_examples() -> None:
    static = _summarize_metrics(
        "static_loads",
        {
            "max_total_deformation": "9.25206439764284E-05 [m]",
            "max_equivalent_stress": "95671233.860731572 [Pa]",
            "reaction_total": "100.17512902672544 [N]",
            "material_mode": "modified_single_material_in_place",
        },
    )
    assert static["max_total_deformation_m"] == pytest.approx(9.25206439764284e-5)
    assert static["reaction_total_N"] == pytest.approx(100.17512902672544)
    thermal = _summarize_metrics(
        "steady_thermal",
        {"min_temperature": "25 [C]", "max_temperature": "82.392105102539063 [C]", "material": {"k": 60.5}},
    )
    assert thermal["max_temperature_C"] == pytest.approx(82.392105102539063)
    rv = _summarize_metrics(
        "random_vibration",
        {
            "baseline_rv_directional_deformation_maximum": "4.7817311497055925E-06 [m]",
            "baseline_rv_equivalent_stress_maximum": "1886568.625 [Pa]",
            "scaled_rv_directional_deformation_maximum": "9.5634622994111851E-06 [m]",
            "scaled_rv_equivalent_stress_maximum": "3773137.25 [Pa]",
        },
    )
    assert rv["random_1sigma_directional_deformation_m"] == pytest.approx(4.7817311497055925e-6)
    assert rv["scaled_4x_equivalent_stress_Pa"] == pytest.approx(3773137.25)
    srs = _summarize_metrics(
        "response_spectrum_srs",
        {
            "final_rs_directional_deformation_maximum": "1.295830145409127E-07 [m]",
            "final_rs_equivalent_stress_maximum": "137421.03434144659",
            "final_modal_state": "Solved",
            "final_rs_state": "Solved",
        },
    )
    assert srs["shock_directional_deformation_max_m"] == pytest.approx(1.295830145409127e-7)
    assert srs["shock_equivalent_stress_max_Pa"] == pytest.approx(137421.03434144659)
    coupled = _summarize_metrics(
        "thermal_structural_one_way",
        {},
        {
            "thermal_result_TemperatureResult_maximum": "139.784210205078 [C]",
            "thermal_result_TemperatureResult_minimum": "25 [C]",
            "structural_result_DirectionalDeformation_maximum": "6.905410555E-05 [m]",
            "structural_result_DirectionalDeformation_average": "2.310206310818507E-05 [m]",
            "structural_result_EquivalentStress_maximum": "24508778.5 [Pa]",
            "thermal_analysis_state": "Solved",
            "structural_analysis_state": "Solved",
        },
    )
    assert coupled["temperature_max_C"] == pytest.approx(139.784210205078)
    assert coupled["structural_directional_deformation_global_average_m"] == pytest.approx(2.310206310818507e-5)


def test_run_case_rejects_existing_dir_before_solver(tmp_path: Path) -> None:
    fixture = BENCH / "cantilever_static"
    existing = tmp_path / "cantilever_static" / "r_existing"
    existing.mkdir(parents=True)
    with pytest.raises(FileExistsError, match="拒绝复用"):
        run_case(
            fixture / "case.yaml",
            run_id="r_existing",
            inventory_path=fixture / "observed_inventory.json",
            run_root=tmp_path,
        )


def test_offline_preview_supported_single_route_and_mixed_blocker(tmp_path: Path) -> None:
    single = preview_case(BENCH / "cantilever_loads_case" / "case.yaml")
    assert single["single_route"] == "static_loads"
    assert single["one_shot_supported"] is True
    assert single["blockers"] == []

    mixed_case = {
        "schema_version": "1.0",
        "case_id": "mixed_preview",
        "model": {"file": "missing.step"},
        "materials": [{"target": "body:b", "grade": "DEFAULT"}],
        "supports": [{"type": "fixed", "target": "face:f"}],
        "loads": [{"type": "force", "target": "face:l", "vector_N": [0, 0, 1]}],
        "thermal": {"sources": [{"target": "body:b", "power_W": 1.0}], "ambient_C": 25.0},
        "selection_rules": {},
    }
    p = tmp_path / "mixed.yaml"
    p.write_text(__import__("yaml").safe_dump(mixed_case), encoding="utf-8")
    preview = preview_case(p)
    assert preview["one_shot_supported"] is False
    assert "chain_selection" in preview["required_confirmations"]
    assert preview["chain_gate"]["selection_required"] is True
    assert any(
        item["chain_id"] == "steady_thermal_static_structural"
        for item in preview["chain_options"]
    )
    assert any(item["chain_id"] == "shared_model" for item in preview["chain_options"])
    assert preview["missing_selection_rules"] == ["body:b", "face:f", "face:l"]
