from __future__ import annotations

import copy
import json
import math
from pathlib import Path

import pytest

from cae_auto.ansys.mechanical_thermal import render_mechanical_thermal_setup
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BoltSpec,
    FaceIdsRule,
    ForceLoad,
    GravitySpec,
    HeatSource,
    MaterialSpec,
    ModelSpec,
    PsdPoint,
    RandomVibrationSpec,
    ShockSrsSpec,
    SrsPoint,
    StructuralProperties,
    ThermalSpec,
)
from cae_auto.planning.static_resolver import MissingSelectionRule, SelectionResolutionError
from cae_auto.planning.thermal_resolver import (
    MissingThermalInventoryData,
    MissingThermalSpec,
    ThermalBoundaryConflict,
    ThermalMappingError,
    UnsupportedThermalScope,
    build_thermal_setup_from_case,
    estimate_1d_prismatic_fin_with_generation_tip_temperature_C,
    estimate_1d_uniform_body_generation_max_temperature_C,
)

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "cases" / "_benchmarks" / "thermal_case"


@pytest.fixture(scope="module")
def case():
    return load_case_file(CASE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def convection_case():
    return load_case_file(CASE_DIR / "case_convection.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def resolve(case, inventory, **overrides):
    kwargs = dict(element_size_mm=2.0, allow_model_default_material=True)
    kwargs.update(overrides)
    return build_thermal_setup_from_case(case, inventory, **kwargs)


def with_thermal(case, **update):
    return case.model_copy(update={"thermal": case.thermal.model_copy(update=update)})


def with_rules(case, **extra_rules):
    return case.model_copy(update={"selection_rules": {**case.selection_rules, **extra_rules}})


def two_body_inventory(inventory: dict) -> dict:
    data = copy.deepcopy(inventory)
    second = copy.deepcopy(data["bodies"][0])
    second["index"] = 1
    second["name"] = "Second body fixture"
    for face in second["faces"]:
        face["id"] = face["id"] + 100
    data["bodies"].append(second)
    data["body_count"] = len(data["bodies"])
    return data


def face_source_case(
    case, rule: FaceIdsRule | None = None, *, power_W: float = 10.0, target: str = "face:F_heat"
):
    rules = {**case.selection_rules, "face:F_heat": rule or FaceIdsRule(mode="face_ids", ids=[25])}
    thermal = ThermalSpec(sources=[HeatSource(target=target, power_W=power_W)], ambient_C=25.0)
    return case.model_copy(update={"thermal": thermal, "selection_rules": rules})


# ---------------------------------------------------------------------------
# Real fixture mapping: body heat source + fixed-temperature sink + insulation
# ---------------------------------------------------------------------------


def test_body_case_resolves_to_real_fixture_ids_and_volume(case, inventory) -> None:
    resolved = resolve(case, inventory)
    setup = resolved.setup
    assert resolved.active_body_ids == (0,)
    assert setup.active_body_indices == (0,)
    assert setup.temperature_face_ids == (24,)
    assert setup.temperature_C == 25.0
    assert setup.heat_flow_face_ids == ()
    assert setup.heat_flow_W is None
    assert setup.body_heat_power_W == 10.0
    # inventory raw volume 14399.99999976 is in mm^3; converted with (1e-3)^3.
    assert setup.body_volume_m3 == pytest.approx(1.439999999976e-5, rel=1e-15)
    assert resolved.body_volume_m3 == setup.body_volume_m3
    assert setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.439999999976e-5, rel=1e-15)
    assert setup.heat_generation_W_m3 == pytest.approx(694444.4444560185, rel=1e-12)
    assert setup.convection_face_ids == ()
    assert setup.ambient_C is None  # only convection ambient; sink temperature lives in temperature_C
    assert setup.film_coefficient_W_m2K is None
    assert setup.insulated_face_ids == (25, 26, 27, 28, 29)
    assert setup.probe_face_ids == ()
    assert setup.element_size_mm == 2.0
    assert setup.result_prefix == "thermal"
    assert setup.suppress_inactive_bodies is True
    by_selector = {audit.selector: audit for audit in resolved.audits}
    assert by_selector["body:beam"].resolved_ids == (0,)
    assert by_selector["face:F_sink"].resolved_ids == (24,)
    assert by_selector["face:F_sink"].mode == "body_extreme_centroid"
    assert by_selector["face:F_sink"].detail["extreme_raw"] == pytest.approx(0.0)
    assert len(resolved.assumptions) == 4
    assert any("thermal_overridden=False" in item for item in resolved.assumptions)
    assert any("694444.444456" in item and "mm" in item for item in resolved.assumptions)


def test_resolved_dict_is_json_serialisable_and_complete(case, inventory) -> None:
    resolved = resolve(case, inventory)
    data = resolved.to_dict()
    text = json.dumps(data, ensure_ascii=True, sort_keys=True)
    assert "body_volume_m3" in text
    assert data["active_body_ids"] == [0]
    assert data["setup"]["temperature_face_ids"] == [24]
    assert data["setup"]["insulated_face_ids"] == [25, 26, 27, 28, 29]
    assert data["setup"]["body_heat_power_W"] == 10.0
    assert data["heat_generation_W_m3"] == pytest.approx(694444.4444560185)
    assert data["audits"][0]["selector"] == "body:beam"
    assert all(isinstance(item, str) and item for item in data["assumptions"])


def test_mm_raw_volume_scaling_is_cubic(case, inventory) -> None:
    doubled = copy.deepcopy(inventory)
    doubled["bodies"][0]["volume_raw"] = 2.0 * inventory["bodies"][0]["volume_raw"]
    resolved = resolve(case, doubled)
    assert resolved.setup.body_volume_m3 == pytest.approx(2.0 * 1.439999999976e-5, rel=1e-15)
    assert resolved.setup.heat_generation_W_m3 == pytest.approx(694444.4444560185 / 2.0, rel=1e-12)


def test_metre_model_units_use_raw_volume_in_m3(case, inventory) -> None:
    metre_inventory = copy.deepcopy(inventory)
    metre_inventory["bodies"][0]["volume_raw"] = 1.44e-5
    metre_case = case.model_copy(update={"model": ModelSpec(file=case.model.file, units="m")})
    resolved = resolve(metre_case, metre_inventory)
    assert resolved.setup.body_volume_m3 == pytest.approx(1.44e-5, rel=1e-15)
    assert resolved.setup.heat_generation_W_m3 == pytest.approx(10.0 / 1.44e-5, rel=1e-12)
    assert any("模型单位 m" in item for item in resolved.assumptions)


@pytest.mark.parametrize("bad_volume", [None, 0.0, -1.0, float("nan"), float("inf"), "14399.99", True])
def test_missing_or_invalid_raw_volume_is_rejected(case, inventory, bad_volume) -> None:
    broken = copy.deepcopy(inventory)
    broken["bodies"][0]["volume_raw"] = bad_volume
    with pytest.raises(MissingThermalInventoryData, match="volume_raw"):
        resolve(case, broken)


def test_missing_raw_volume_key_is_rejected(case, inventory) -> None:
    broken = copy.deepcopy(inventory)
    broken["bodies"][0].pop("volume_raw")
    with pytest.raises(MissingThermalInventoryData, match="volume_raw"):
        resolve(case, broken)


def test_invalid_inventory_is_rejected(case) -> None:
    with pytest.raises(ThermalMappingError, match="schema_version"):
        resolve(case, {"schema_version": "0.9", "bodies": []})
    with pytest.raises(ThermalMappingError, match="bodies"):
        resolve(case, {"schema_version": "1.0", "bodies": []})
    dup = {
        "schema_version": "1.0",
        "bodies": [
            {"index": 0, "volume_raw": 1.0, "faces": [{"id": 24}, {"id": 24}]},
        ],
    }
    with pytest.raises(ThermalMappingError, match="face.id 重复"):
        resolve(case, dup)


# ---------------------------------------------------------------------------
# Render bridge: contract-resolved setup uses the proven Field.Output API
# ---------------------------------------------------------------------------


def test_rendered_body_script_uses_verified_field_output_api(case, inventory) -> None:
    script = render_mechanical_thermal_setup(resolve(case, inventory).setup)
    assert script.isascii()
    compile(script, "thermal_resolver_body.py", "exec")
    assert "TEMPERATURE_ENABLED = True" in script
    assert "TEMPERATURE_FACE_IDS = [24]" in script
    assert "TEMPERATURE_C = 25.0" in script
    assert "BODY_POWER_ENABLED = True" in script
    assert "BODY_HEAT_POWER_W = 10.0" in script
    assert "BODY_VOLUME_M3 = 1.4399999999760001e-05" in script
    assert "HEAT_GENERATION_W_M3 = 694444.4444560185" in script
    assert "HEAT_FLOW_ENABLED = False" in script
    assert "CONVECTION_ENABLED = False" in script
    assert "INSULATED_FACE_IDS = [25, 26, 27, 28, 29]" in script
    assert "PROBE_FACE_IDS = []" in script
    # Regression: never assign a Quantity directly to Magnitude (Expression Error trap).
    assert "temp.Magnitude =" not in script
    assert "heat_flow.Magnitude =" not in script
    assert "set_field_output(temp.Magnitude, Quantity(" in script
    assert "set_field_output(heat_generation.Magnitude, Quantity(" in script


def test_rendered_convection_script_uses_verified_field_output_api(convection_case, inventory) -> None:
    resolved = resolve(convection_case, inventory)
    script = render_mechanical_thermal_setup(resolved.setup)
    assert script.isascii()
    compile(script, "thermal_resolver_convection.py", "exec")
    assert "BODY_POWER_ENABLED = True" in script
    assert "CONVECTION_ENABLED = True" in script
    assert "CONVECTION_FACE_IDS = [26, 27, 28, 29]" in script
    assert "AMBIENT_C = 25.0" in script
    assert "FILM_COEFFICIENT_W_M2K = 10.0" in script
    assert "INSULATED_FACE_IDS = [25]" in script
    assert "convection.FilmCoefficient =" not in script
    assert "convection.AmbientTemperature =" not in script
    assert "set_field_output(convection.FilmCoefficient, Quantity(" in script
    assert "set_field_output(convection.AmbientTemperature, Quantity(" in script


# ---------------------------------------------------------------------------
# Convection mapping
# ---------------------------------------------------------------------------


def test_convection_fixture_maps_targets_h_and_ambient(convection_case, inventory) -> None:
    resolved = resolve(convection_case, inventory)
    setup = resolved.setup
    assert setup.active_body_indices == (0,)
    assert setup.body_heat_power_W == 10.0
    assert setup.temperature_face_ids == (24,)
    assert setup.temperature_C == 25.0
    assert setup.convection_face_ids == (26, 27, 28, 29)
    assert setup.ambient_C == 25.0
    assert setup.film_coefficient_W_m2K == 10.0
    assert setup.insulated_face_ids == (25,)
    by_selector = {audit.selector: audit for audit in resolved.audits}
    assert by_selector["face:F_sides"].resolved_ids == (26, 27, 28, 29)
    assert any("h=10" in item and "对流" in item for item in resolved.assumptions)


def test_convection_absent_keeps_setup_ambient_none_even_with_sink_ambient(case, inventory) -> None:
    setup = resolve(case, inventory).setup
    assert setup.temperature_C == 25.0
    assert setup.ambient_C is None
    assert setup.film_coefficient_W_m2K is None
    assert setup.convection_face_ids == ()


def test_fixed_temperature_keyword_overrides_sink_but_not_convection_ambient(case, convection_case, inventory) -> None:
    body_setup = resolve(case, inventory, fixed_temperature_C=40.0).setup
    assert body_setup.temperature_C == 40.0
    assert body_setup.ambient_C is None
    conv_setup = resolve(convection_case, inventory, fixed_temperature_C=40.0).setup
    assert conv_setup.temperature_C == 40.0
    assert conv_setup.ambient_C == 25.0


def test_h_without_convection_targets_is_rejected_not_defaulted(case, inventory) -> None:
    broken = with_thermal(case, convection_W_m2K=10.0)
    with pytest.raises(UnsupportedThermalScope, match="convection_targets 为空"):
        resolve(broken, inventory)


def test_convection_targets_without_h_rejected_defensively(case, inventory) -> None:
    broken = with_rules(
        with_thermal(case, convection_W_m2K=None, convection_targets=["face:F_sides"]),
        **{"face:F_sides": FaceIdsRule(mode="face_ids", ids=[26, 27, 28, 29])},
    )
    with pytest.raises(ThermalMappingError, match="convection_W_m2K"):
        resolve(broken, inventory)


def test_convection_without_ambient_is_rejected(convection_case, inventory) -> None:
    broken = with_thermal(convection_case, ambient_C=None)
    with pytest.raises(ThermalMappingError, match="ambient_C"):
        resolve(broken, inventory)
    # Even with an explicit sink override the convection ambient must be explicit.
    with pytest.raises(ThermalMappingError, match="ambient_C"):
        resolve(broken, inventory, fixed_temperature_C=25.0)


def test_nonpositive_or_nonfinite_convection_coefficient_rejected(convection_case, inventory) -> None:
    for bad in (0.0, -5.0, float("nan"), float("inf")):
        broken = with_thermal(convection_case, convection_W_m2K=bad)
        with pytest.raises(ThermalMappingError):
            resolve(broken, inventory)


# ---------------------------------------------------------------------------
# Face heat-flow source mapping
# ---------------------------------------------------------------------------


def test_face_heat_source_maps_total_heat_flow_and_active_body(case, inventory) -> None:
    resolved = resolve(face_source_case(case), inventory)
    setup = resolved.setup
    assert resolved.active_body_ids == (0,)
    assert setup.active_body_indices == (0,)
    assert setup.heat_flow_face_ids == (25,)
    assert setup.heat_flow_W == 10.0
    assert setup.body_heat_power_W is None
    assert setup.body_volume_m3 is None
    assert resolved.body_volume_m3 is None
    assert setup.insulated_face_ids == (26, 27, 28, 29)
    assert setup.temperature_face_ids == (24,)
    assert setup.temperature_C == 25.0
    assert setup.ambient_C is None
    by_selector = {audit.selector: audit for audit in resolved.audits}
    assert by_selector["face:F_heat"].resolved_ids == (25,)
    assert any("总热流 10 W" in item and "[25]" in item for item in resolved.assumptions)


def test_face_heat_source_multiple_faces_on_one_body_are_allowed(case, inventory) -> None:
    resolved = resolve(face_source_case(case, FaceIdsRule(mode="face_ids", ids=[25, 26])), inventory)
    assert resolved.setup.heat_flow_face_ids == (25, 26)
    assert resolved.setup.heat_flow_W == 10.0
    assert resolved.setup.insulated_face_ids == (27, 28, 29)
    assert resolved.setup.active_body_indices == (0,)


def test_face_heat_source_supports_extreme_centroid_rule(case, inventory) -> None:
    from cae_auto.contract.models import BodyExtremeCentroidRule

    rule = BodyExtremeCentroidRule(
        mode="body_extreme_centroid", bodies=[0], axis="X", side="max", tolerance_raw=1e-6, min_area_raw=100.0
    )
    resolved = resolve(face_source_case(case, rule), inventory)
    assert resolved.setup.heat_flow_face_ids == (25,)
    assert resolved.setup.insulated_face_ids == (26, 27, 28, 29)


def test_face_heat_source_with_convection_leaves_no_insulated_faces(case, inventory) -> None:
    rules = {
        "face:F_heat": FaceIdsRule(mode="face_ids", ids=[25]),
        "face:F_sides": FaceIdsRule(mode="face_ids", ids=[26, 27, 28, 29]),
    }
    thermal = ThermalSpec(
        sources=[HeatSource(target="face:F_heat", power_W=10.0)],
        ambient_C=25.0,
        convection_W_m2K=10.0,
        convection_targets=["face:F_sides"],
    )
    c = case.model_copy(update={"thermal": thermal, "selection_rules": {**case.selection_rules, **rules}})
    resolved = resolve(c, inventory)
    setup = resolved.setup
    assert setup.heat_flow_face_ids == (25,)
    assert setup.convection_face_ids == (26, 27, 28, 29)
    assert setup.temperature_face_ids == (24,)
    assert setup.insulated_face_ids == ()
    assert setup.ambient_C == 25.0


def test_face_heat_source_on_second_body_derives_active_body(inventory) -> None:
    case = load_case_file(CASE_DIR / "case.yaml").case
    two = two_body_inventory(inventory)
    # Use a clean case: heat flow on face 125 (second body), sink on face 124.
    thermal = ThermalSpec(sources=[HeatSource(target="face:F_heat", power_W=4.0)], ambient_C=30.0)
    base = case.model_copy(
        update={
            "thermal": thermal,
            "materials": [MaterialSpec(target="body:other", grade="MODEL_DEFAULT_UNMODIFIED")],
            "supports": [case.supports[0].model_copy(update={"target": "face:F_sink"})],
            "selection_rules": {
                "body:other": case.selection_rules["body:beam"].model_copy(update={"ids": [1]}),
                "face:F_sink": FaceIdsRule(mode="face_ids", ids=[124]),
                "face:F_heat": FaceIdsRule(mode="face_ids", ids=[125]),
            },
        }
    )
    resolved = resolve(base, two)
    setup = resolved.setup
    assert resolved.active_body_ids == (1,)
    assert setup.active_body_indices == (1,)
    assert setup.heat_flow_face_ids == (125,)
    assert setup.temperature_face_ids == (124,)
    assert setup.insulated_face_ids == (126, 127, 128, 129)
    assert setup.temperature_C == 30.0


# ---------------------------------------------------------------------------
# Input-scope rejections
# ---------------------------------------------------------------------------


def test_missing_thermal_section_is_rejected(case, inventory) -> None:
    broken = case.model_copy(update={"thermal": None})
    with pytest.raises(MissingThermalSpec, match="thermal"):
        resolve(broken, inventory)


def test_non_thermal_sections_are_explicitly_rejected(case, inventory) -> None:
    variants = [
        {"loads": [ForceLoad(type="force", target="face:F_sink", vector_N=(0.0, 0.0, -1.0))]},
        {"gravity": GravitySpec(direction=(0.0, 0.0, -1.0))},
        {"bolts": [BoltSpec(id="B1", position_mm=(0.0, 0.0, 0.0))]},
        {
            "random_vibration": RandomVibrationSpec(
                direction="Z",
                psd=[
                    PsdPoint(frequency_Hz=10.0, psd_g2_Hz=0.01),
                    PsdPoint(frequency_Hz=100.0, psd_g2_Hz=0.001),
                ],
            )
        },
        {
            "shock": ShockSrsSpec(
                kind="srs",
                direction="Z",
                spectrum=[
                    SrsPoint(frequency_Hz=100.0, acceleration_g=10.0),
                    SrsPoint(frequency_Hz=1000.0, acceleration_g=100.0),
                ],
            )
        },
    ]
    expected_names = ["loads", "gravity", "bolts", "random_vibration", "shock"]
    for update, name in zip(variants, expected_names):
        broken = case.model_copy(update=update)
        with pytest.raises(UnsupportedThermalScope, match=name):
            resolve(broken, inventory)
    combined = case.model_copy(update={"loads": variants[0]["loads"], "gravity": variants[1]["gravity"]})
    with pytest.raises(UnsupportedThermalScope, match="loads, gravity"):
        resolve(combined, inventory)


def test_multiple_sources_are_rejected(case, inventory) -> None:
    broken = with_thermal(
        case,
        sources=[
            HeatSource(target="body:beam", power_W=10.0),
            HeatSource(target="body:beam", power_W=5.0),
        ],
    )
    with pytest.raises(UnsupportedThermalScope, match="恰好一个热源"):
        resolve(broken, inventory)


def test_zero_or_negative_or_nonfinite_power_is_rejected(case, inventory) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="不能为 0"):
        HeatSource(target="body:beam", power_W=0.0)
    for bad in (0.0, -5.0):
        source = HeatSource.model_construct(target="body:beam", power_W=bad)
        broken = case.model_copy(
            update={"thermal": case.thermal.model_copy(update={"sources": [source]})}
        )
        with pytest.raises(UnsupportedThermalScope, match="power_W > 0"):
            resolve(broken, inventory)
    for bad in (float("nan"), float("inf")):
        source = HeatSource.model_construct(target="body:beam", power_W=bad)
        broken = case.model_copy(update={"thermal": case.thermal.model_copy(update={"sources": [source]})})
        with pytest.raises(ThermalMappingError, match="有限数"):
            resolve(broken, inventory)


def test_unknown_selector_prefix_is_rejected(case, inventory) -> None:
    broken = with_thermal(case, sources=[HeatSource(target="region:hot", power_W=10.0)])
    with pytest.raises(ThermalMappingError, match="region"):
        resolve(broken, inventory)


def test_body_target_with_multiple_bodies_rejected(case, inventory) -> None:
    two = two_body_inventory(inventory)
    broken = with_rules(case, **{"body:beam": case.selection_rules["body:beam"].model_copy(update={"ids": [0, 1]})})
    with pytest.raises(UnsupportedThermalScope, match="恰好一个实体"):
        resolve(broken, two)


def test_missing_selection_rule_propagates(case, inventory) -> None:
    rules = dict(case.selection_rules)
    rules.pop("body:beam")
    broken = case.model_copy(update={"selection_rules": rules})
    with pytest.raises(MissingSelectionRule, match="body:beam"):
        resolve(broken, inventory)


def test_nonexistent_source_body_id_propagates_selection_error(case, inventory) -> None:
    broken = with_rules(case, **{"body:beam": case.selection_rules["body:beam"].model_copy(update={"ids": [7]})})
    with pytest.raises(SelectionResolutionError, match="不存在"):
        resolve(broken, inventory)


def test_body_target_with_face_rule_is_rejected(case, inventory) -> None:
    broken = case.model_copy(
        update={"selection_rules": {**case.selection_rules, "body:beam": FaceIdsRule(mode="face_ids", ids=[24])}}
    )
    with pytest.raises(SelectionResolutionError, match="不适用于实体"):
        resolve(broken, inventory)


def test_missing_ambient_and_fixed_temperature_rejected(case, inventory) -> None:
    broken = with_thermal(case, ambient_C=None)
    with pytest.raises(ThermalMappingError, match="ambient_C"):
        resolve(broken, inventory)


def test_invalid_fixed_temperature_override_rejected(case, inventory) -> None:
    for bad in (-273.15, -300.0, float("nan"), float("inf")):
        with pytest.raises(ThermalMappingError):
            resolve(case, inventory, fixed_temperature_C=bad)


def test_empty_supports_rejected(case, inventory) -> None:
    broken = case.model_copy(update={"supports": []})
    with pytest.raises(ThermalMappingError, match="supports 为空"):
        resolve(broken, inventory)


def test_support_target_must_be_face_selector(case, inventory) -> None:
    broken = case.model_copy(
        update={"supports": [case.supports[0].model_copy(update={"target": "body:beam"})]}
    )
    with pytest.raises(ThermalMappingError, match="需要 face"):
        resolve(broken, inventory)


def test_fixed_temperature_face_on_other_body_rejected(case, inventory) -> None:
    two = two_body_inventory(inventory)
    broken = with_rules(case, **{"face:F_sink": FaceIdsRule(mode="face_ids", ids=[124])})
    with pytest.raises(ThermalMappingError, match="必须位于热源活动体"):
        resolve(broken, two)


def test_convection_face_on_other_body_rejected(convection_case, inventory) -> None:
    two = two_body_inventory(inventory)
    broken = with_rules(convection_case, **{"face:F_sides": FaceIdsRule(mode="face_ids", ids=[126, 127])})
    with pytest.raises(ThermalMappingError, match="必须位于热源活动体"):
        resolve(broken, two)


def test_face_heat_source_spanning_bodies_rejected(case, inventory) -> None:
    two = two_body_inventory(inventory)
    broken = face_source_case(case, FaceIdsRule(mode="face_ids", ids=[25, 125]))
    with pytest.raises(UnsupportedThermalScope, match="多个实体"):
        resolve(broken, two)


def test_fixed_temperature_and_convection_overlap_rejected(convection_case, inventory) -> None:
    broken = with_rules(
        convection_case, **{"face:F_sides": FaceIdsRule(mode="face_ids", ids=[24, 26, 27, 28, 29])}
    )
    with pytest.raises(ThermalBoundaryConflict, match=r"24"):
        resolve(broken, inventory)


def test_heat_flow_and_convection_overlap_rejected(case, inventory) -> None:
    thermal = ThermalSpec(
        sources=[HeatSource(target="face:F_heat", power_W=10.0)],
        ambient_C=25.0,
        convection_W_m2K=10.0,
        convection_targets=["face:F_heat"],
    )
    broken = with_rules(case, **{"face:F_heat": FaceIdsRule(mode="face_ids", ids=[25])}).model_copy(
        update={"thermal": thermal}
    )
    with pytest.raises(ThermalBoundaryConflict, match=r"heat_flow.*convection|25"):
        resolve(broken, inventory)


def test_duplicate_supports_on_same_face_are_deduplicated(case, inventory) -> None:
    broken = with_rules(
        case,
        **{"face:F_sink2": FaceIdsRule(mode="face_ids", ids=[24])},
    ).model_copy(
        update={
            "supports": [
                case.supports[0],
                case.supports[0].model_copy(update={"target": "face:F_sink2"}),
            ]
        }
    )
    resolved = resolve(broken, inventory)
    assert resolved.setup.temperature_face_ids == (24,)
    assert resolved.setup.insulated_face_ids == (25, 26, 27, 28, 29)


# ---------------------------------------------------------------------------
# Material policy and setup validation
# ---------------------------------------------------------------------------


def test_model_default_material_requires_explicit_opt_in(case, inventory) -> None:
    with pytest.raises(UnsupportedThermalScope, match="allow_model_default_material"):
        resolve(case, inventory, allow_model_default_material=False)


def test_explicit_thermal_properties_are_lowered_to_verified_override(case, inventory) -> None:
    props = StructuralProperties(
        youngs_modulus_Pa=70.0e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
        thermal_conductivity_W_mK=121.0,
        specific_heat_J_kgK=900.0,
    )
    explicit = case.model_copy(
        update={"materials": [MaterialSpec(target="body:beam", grade="AL", properties=props)]}
    )
    resolved = build_thermal_setup_from_case(
        explicit, inventory, element_size_mm=2.0, allow_model_default_material=False
    )
    assert resolved.thermal_property_override is not None
    assert resolved.thermal_property_override.thermal_conductivity_W_mK == 121.0
    assert resolved.thermal_property_override.specific_heat_J_kgK == 900.0
    text = " ".join(resolved.assumptions)
    assert "thermal_overridden=True" in text and "k=121.0" in text and "cp=900.0" in text
    assert "E/nu" not in text or "不应用" in text


def test_structural_only_properties_are_recorded_as_not_applied(case, inventory) -> None:
    props = StructuralProperties(youngs_modulus_Pa=70.0e9, poisson_ratio=0.33, density_kg_m3=2700.0)
    c = case.model_copy(
        update={"materials": [MaterialSpec(target="body:beam", grade="AL-LIKE", properties=props)]}
    )
    resolved = resolve(c, inventory)
    assert resolved.setup.body_heat_power_W == 10.0
    assert any("AL-LIKE" in item and "默认材料" in item for item in resolved.assumptions)


def test_multiple_material_entries_rejected(case, inventory) -> None:
    mat = case.materials[0]
    broken = case.model_copy(update={"materials": [mat, mat]})
    with pytest.raises(UnsupportedThermalScope, match="一个 materials"):
        resolve(broken, inventory)


def test_material_target_must_match_active_body(case, inventory) -> None:
    two = two_body_inventory(inventory)
    m = case.materials[0].model_copy(update={"target": "body:other"})
    broken = with_rules(case, **{"body:other": case.selection_rules["body:beam"].model_copy(update={"ids": [1]})})
    broken = broken.model_copy(update={"materials": [m]})
    with pytest.raises(UnsupportedThermalScope, match="不一致"):
        resolve(broken, two)


def test_invalid_element_size_and_result_prefix_are_rejected(case, inventory) -> None:
    with pytest.raises(ValueError, match="element_size_mm"):
        resolve(case, inventory, element_size_mm=0.0)
    with pytest.raises(ValueError, match="result_prefix"):
        resolve(case, inventory, result_prefix="热分析")


# ---------------------------------------------------------------------------
# 1-D verification estimates
# ---------------------------------------------------------------------------


def test_1d_body_generation_estimate_matches_g4_reference() -> None:
    value = estimate_1d_uniform_body_generation_max_temperature_C(
        power_W=10.0,
        thermal_conductivity_W_mK=60.5,
        length_m=0.1,
        area_m2=1.44e-4,
        base_temperature_C=25.0,
    )
    expected = 25.0 + 10.0 * 0.1 / (2.0 * 60.5 * 1.44e-4)
    assert expected == pytest.approx(82.3921028466483, rel=1e-12)
    assert value == pytest.approx(expected, rel=1e-15)


def test_1d_body_generation_estimate_scales_linearly_with_power() -> None:
    kwargs = dict(thermal_conductivity_W_mK=60.5, length_m=0.1, area_m2=1.44e-4, base_temperature_C=25.0)
    t1 = estimate_1d_uniform_body_generation_max_temperature_C(power_W=10.0, **kwargs)
    t2 = estimate_1d_uniform_body_generation_max_temperature_C(power_W=20.0, **kwargs)
    assert (t2 - 25.0) == pytest.approx(2.0 * (t1 - 25.0), rel=1e-15)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"power_W": 0.0}, "power_W"),
        ({"power_W": -1.0}, "power_W"),
        ({"power_W": float("nan")}, "power_W"),
        ({"thermal_conductivity_W_mK": 0.0}, "thermal_conductivity_W_mK"),
        ({"thermal_conductivity_W_mK": -1.0}, "thermal_conductivity_W_mK"),
        ({"length_m": 0.0}, "length_m"),
        ({"length_m": -1.0}, "length_m"),
        ({"area_m2": 0.0}, "area_m2"),
        ({"area_m2": float("inf")}, "area_m2"),
        ({"base_temperature_C": -273.15}, "base_temperature_C"),
        ({"base_temperature_C": -300.0}, "base_temperature_C"),
        ({"base_temperature_C": float("nan")}, "base_temperature_C"),
    ],
)
def test_1d_body_generation_estimate_rejects_invalid_inputs(changes, message) -> None:
    kwargs = dict(
        power_W=10.0,
        thermal_conductivity_W_mK=60.5,
        length_m=0.1,
        area_m2=1.44e-4,
        base_temperature_C=25.0,
    )
    kwargs.update(changes)
    with pytest.raises(ThermalMappingError, match=message):
        estimate_1d_uniform_body_generation_max_temperature_C(**kwargs)


def test_1d_fin_generation_estimate_matches_closed_form() -> None:
    kwargs = dict(
        power_W=10.0,
        thermal_conductivity_W_mK=60.5,
        length_m=0.1,
        area_m2=1.44e-4,
        perimeter_m=0.048,
        film_coefficient_W_m2K=10.0,
        base_temperature_C=25.0,
        ambient_C=25.0,
    )
    value = estimate_1d_prismatic_fin_with_generation_tip_temperature_C(**kwargs)
    m = math.sqrt(10.0 * 0.048 / (60.5 * 1.44e-4))
    theta_p = 10.0 / (10.0 * 0.048 * 0.1)
    expected = 25.0 + theta_p * (1.0 - 1.0 / math.cosh(m * 0.1))
    assert value == pytest.approx(expected, rel=1e-15)
    assert value == pytest.approx(71.62968591717657, rel=1e-12)


def test_1d_fin_generation_estimate_limits_and_trends() -> None:
    base_kwargs = dict(
        thermal_conductivity_W_mK=60.5,
        length_m=0.1,
        area_m2=1.44e-4,
        perimeter_m=0.048,
        film_coefficient_W_m2K=10.0,
        base_temperature_C=25.0,
        ambient_C=25.0,
    )
    assert estimate_1d_prismatic_fin_with_generation_tip_temperature_C(power_W=0.0, **base_kwargs) == pytest.approx(
        25.0, abs=1e-12
    )
    hot_10 = estimate_1d_prismatic_fin_with_generation_tip_temperature_C(power_W=10.0, **base_kwargs)
    hot_20 = estimate_1d_prismatic_fin_with_generation_tip_temperature_C(power_W=20.0, **base_kwargs)
    assert (hot_20 - 25.0) == pytest.approx(2.0 * (hot_10 - 25.0), rel=1e-12)
    hot_h20 = estimate_1d_prismatic_fin_with_generation_tip_temperature_C(
        power_W=10.0, **{**base_kwargs, "film_coefficient_W_m2K": 20.0}
    )
    assert hot_h20 < hot_10
    # Base hotter than ambient and zero generation: pure fin decay toward ambient at the tip.
    decay = estimate_1d_prismatic_fin_with_generation_tip_temperature_C(
        power_W=0.0, **{**base_kwargs, "base_temperature_C": 125.0}
    )
    m = math.sqrt(10.0 * 0.048 / (60.5 * 1.44e-4))
    assert decay == pytest.approx(25.0 + 100.0 / math.cosh(m * 0.1), rel=1e-15)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"power_W": -1.0}, "power_W"),
        ({"power_W": float("nan")}, "power_W"),
        ({"thermal_conductivity_W_mK": 0.0}, "thermal_conductivity_W_mK"),
        ({"length_m": -1.0}, "length_m"),
        ({"area_m2": 0.0}, "area_m2"),
        ({"perimeter_m": 0.0}, "perimeter_m"),
        ({"film_coefficient_W_m2K": 0.0}, "film_coefficient_W_m2K"),
        ({"base_temperature_C": -273.15}, "base_temperature_C"),
        ({"ambient_C": -300.0}, "ambient_C"),
        ({"film_coefficient_W_m2K": 1e300, "area_m2": 1e-300}, "溢出"),
    ],
)
def test_1d_fin_generation_estimate_rejects_invalid_inputs(changes, message) -> None:
    kwargs = dict(
        power_W=10.0,
        thermal_conductivity_W_mK=60.5,
        length_m=0.1,
        area_m2=1.44e-4,
        perimeter_m=0.048,
        film_coefficient_W_m2K=10.0,
        base_temperature_C=25.0,
        ambient_C=25.0,
    )
    kwargs.update(changes)
    with pytest.raises(ThermalMappingError, match=message):
        estimate_1d_prismatic_fin_with_generation_tip_temperature_C(**kwargs)
