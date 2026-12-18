"""Offline tests for the static -> stress-life fatigue generator and resolver."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from cae_auto.ansys.fatigue_static import (
    DEFAULT_INFINITE_LIFE_CYCLES,
    FATIGUE_FREQUENCY_SELECTION_ENUMS,
    FATIGUE_LOADING_TYPE_ENUMS,
    FATIGUE_SPECTRAL_METHOD_ENUMS,
    FATIGUE_STRESS_COMPONENT_ENUMS,
    IRONPYTHON_FATIGUE_HELPERS,
    FatigueSnPoint,
    StaticFatigueSetup,
    StressLifeFatigueConfig,
    loading_type_readback_label,
    render_mechanical_static_fatigue_readback,
    render_mechanical_static_fatigue_setup,
    stress_component_readback_label,
)
from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.mechanical_static_loads import (
    ForceLoad,
    GravityLoad,
    MechanicalStaticLoadsSetup,
    PressureLoad,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    CaseSpec,
    FatigueSpec,
    SnPoint,
    WorkflowStep,
)
from cae_auto.planning.fatigue_resolver import (
    FatigueMappingError,
    MissingFatigueSpec,
    ResolvedFatigueStaticCase,
    UnsupportedFatigueScope,
    build_fatigue_static_setup_from_case,
    build_static_fatigue_setup_from_case,
)
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case
from cae_auto.planning.static_resolver import UnsupportedStaticScope

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_loads_case"
PROPS = SingleMaterialOverride(
    label="STEEL-LIKE-200GPA",
    youngs_modulus_Pa=200.0e9,
    poisson_ratio=0.3,
    density_kg_m3=7850.0,
)


def sn_points() -> list[SnPoint]:
    return [
        SnPoint(stress_amplitude_Pa=400.0e6, cycles=1.0e3),
        SnPoint(stress_amplitude_Pa=200.0e6, cycles=1.0e4),
        SnPoint(stress_amplitude_Pa=100.0e6, cycles=1.0e5),
        SnPoint(stress_amplitude_Pa=50.0e6, cycles=1.0e6),
    ]


def fatigue_spec(**overrides: object) -> FatigueSpec:
    kwargs: dict[str, object] = {"sn_curve": sn_points()}
    kwargs.update(overrides)
    return FatigueSpec(**kwargs)  # type: ignore[arg-type]


def config_points() -> tuple[FatigueSnPoint, ...]:
    return tuple(
        FatigueSnPoint(stress_amplitude_Pa=p.stress_amplitude_Pa, cycles=p.cycles)
        for p in sn_points()
    )


def fatigue_config(**overrides: object) -> StressLifeFatigueConfig:
    kwargs: dict[str, object] = {"sn_curve": config_points()}
    kwargs.update(overrides)
    return StressLifeFatigueConfig(**kwargs)  # type: ignore[arg-type]


def static_setup(**overrides: object) -> MechanicalStaticLoadsSetup:
    kwargs: dict[str, object] = {
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "element_size_mm": 2.0,
        "forces": (ForceLoad((362,), (0.0, 100.0, 0.0)),),
        "material": PROPS,
    }
    kwargs.update(overrides)
    return MechanicalStaticLoadsSetup(**kwargs)  # type: ignore[arg-type]


def fatigue_setup(**fatigue_overrides: object) -> StaticFatigueSetup:
    return StaticFatigueSetup(static=static_setup(), fatigue=fatigue_config(**fatigue_overrides))


@pytest.fixture(scope="module")
def case_with_fatigue():
    case = load_case_file(CASE_DIR / "case.yaml").case
    return case.model_copy(update={"fatigue": fatigue_spec()})


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Contract FatigueSpec validation (shared model, exercised here for the lane)
# ---------------------------------------------------------------------------


def test_fatigue_spec_defaults_and_accepts_all_contract_labels() -> None:
    spec = fatigue_spec()
    assert spec.method == "stress_life"
    assert spec.loading_type == "fully_reversed"
    assert spec.loading_ratio is None
    assert spec.stress_component == "signed_von_mises"
    assert spec.scale_factor == 1.0
    assert spec.infinite_life_cycles is None
    assert [p.cycles for p in spec.sn_curve] == [1.0e3, 1.0e4, 1.0e5, 1.0e6]

    for loading_type in ("fully_reversed", "zero_based"):
        assert fatigue_spec(loading_type=loading_type).loading_type == loading_type
    ratio = fatigue_spec(loading_type="ratio", loading_ratio=0.25)
    assert ratio.loading_ratio == 0.25
    assert fatigue_spec(loading_type="history").loading_type == "history"
    for component in (
        "signed_von_mises",
        "von_mises",
        "max_principal",
        "abs_max_principal",
        "max_shear",
    ):
        assert fatigue_spec(stress_component=component).stress_component == component


@pytest.mark.parametrize(
    "points",
    [
        [SnPoint(stress_amplitude_Pa=100.0e6, cycles=1.0e5)],
        [
            SnPoint(stress_amplitude_Pa=200.0e6, cycles=1.0e4),
            SnPoint(stress_amplitude_Pa=100.0e6, cycles=1.0e4),
        ],
        [
            SnPoint(stress_amplitude_Pa=200.0e6, cycles=1.0e4),
            SnPoint(stress_amplitude_Pa=100.0e6, cycles=1.0e3),
        ],
    ],
)
def test_fatigue_spec_rejects_short_or_non_increasing_cycles(points) -> None:
    with pytest.raises(ValidationError):
        FatigueSpec(sn_curve=points)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"loading_type": "ratio"},
        {"loading_type": "ratio", "loading_ratio": 1.0},
        {"loading_type": "ratio", "loading_ratio": -1.0},
        {"loading_type": "ratio", "loading_ratio": 1.2},
        {"loading_type": "zero_based", "loading_ratio": 0.2},
        {"loading_type": "fully_reversed", "loading_ratio": 0.0},
    ],
)
def test_fatigue_spec_ratio_rules(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        fatigue_spec(**kwargs)


@pytest.mark.parametrize("value", [0.0, -1.0, math.nan, math.inf])
def test_fatigue_spec_rejects_bad_point_stress(value: float) -> None:
    with pytest.raises(ValidationError):
        FatigueSpec(
            sn_curve=[
                SnPoint(stress_amplitude_Pa=value, cycles=1.0e4),
                SnPoint(stress_amplitude_Pa=50.0e6, cycles=1.0e6),
            ]
        )


@pytest.mark.parametrize("value", [0.0, -1.0, math.nan, math.inf])
def test_fatigue_spec_rejects_bad_point_cycles(value: float) -> None:
    with pytest.raises(ValidationError):
        FatigueSpec(
            sn_curve=[
                SnPoint(stress_amplitude_Pa=100.0e6, cycles=value),
                SnPoint(stress_amplitude_Pa=50.0e6, cycles=1.0e6),
            ]
        )


def test_fatigue_spec_rejects_bad_scalars() -> None:
    with pytest.raises(ValidationError):
        fatigue_spec(scale_factor=0.0)
    with pytest.raises(ValidationError):
        fatigue_spec(infinite_life_cycles=-1.0)


# ---------------------------------------------------------------------------
# ANSYS-side config validation and enum mappings
# ---------------------------------------------------------------------------


def test_stress_life_config_valid_and_maps_all_labels() -> None:
    config = fatigue_config()
    config.validate()
    assert loading_type_readback_label("fully_reversed") == "FullyReversed"
    assert loading_type_readback_label("zero_based") == "ZeroBased"
    assert loading_type_readback_label("ratio") == "Ratio"
    assert loading_type_readback_label("history") == "HistoryData"
    assert stress_component_readback_label("signed_von_mises") == "FatigueToolSignedVonMises"
    assert stress_component_readback_label("von_mises") == "FatigueToolVon_Mises"
    assert stress_component_readback_label("max_principal") == "FatigueToolMaxPrincipal"
    assert stress_component_readback_label("abs_max_principal") == "FatigueToolAbsMaxPrincipal"
    assert stress_component_readback_label("max_shear") == "FatigueToolMaxShear"
    assert set(FATIGUE_LOADING_TYPE_ENUMS) == {
        "fully_reversed",
        "zero_based",
        "ratio",
        "history",
    }
    assert set(FATIGUE_STRESS_COMPONENT_ENUMS) == {
        "signed_von_mises",
        "von_mises",
        "max_principal",
        "abs_max_principal",
        "max_shear",
    }
    assert set(FATIGUE_FREQUENCY_SELECTION_ENUMS) == {"single", "multiple", "sine_sweep"}
    assert set(FATIGUE_SPECTRAL_METHOD_ENUMS) == {"narrow_band", "steinberg", "wirsching"}
    with pytest.raises(ValueError):
        loading_type_readback_label("bogus")
    with pytest.raises(ValueError):
        stress_component_readback_label("bogus")


@pytest.mark.parametrize(
    "overrides",
    [
        {"sn_curve": ()},
        {"sn_curve": (FatigueSnPoint(100.0e6, 1.0e5),)},
        {"sn_curve": [FatigueSnPoint(100.0e6, 1.0e5), FatigueSnPoint(50.0e6, 1.0e6)]},
        {"sn_curve": ("not-a-point", FatigueSnPoint(50.0e6, 1.0e6))},
        {"sn_curve": (FatigueSnPoint(100.0e6, 1.0e5), FatigueSnPoint(50.0e6, 1.0e5))},
        {"sn_curve": (FatigueSnPoint(0.0, 1.0e4), FatigueSnPoint(50.0e6, 1.0e5))},
        {"sn_curve": (FatigueSnPoint(math.nan, 1.0e4), FatigueSnPoint(50.0e6, 1.0e5))},
        {"loading_type": "bogus"},
        {"loading_type": "ratio"},
        {"loading_type": "ratio", "loading_ratio": 1.0},
        {"loading_type": "ratio", "loading_ratio": -1.0},
    ],
)
def test_stress_life_config_rejects_invalid(overrides: dict) -> None:
    with pytest.raises(ValueError):
        fatigue_config(**overrides).validate()


def test_stress_life_config_ratio_and_optional_fields() -> None:
    ratio = fatigue_config(loading_type="ratio", loading_ratio=-0.25)
    ratio.validate()
    assert ratio.loading_ratio == -0.25
    full = fatigue_config(
        loading_type="ratio",
        loading_ratio=0.5,
        stress_component="max_shear",
        scale_factor=0.5,
        infinite_life_cycles=2.0e9,
        exposure_duration_s=3600.0,
        frequency_selection="single",
        spectral_method="steinberg",
    )
    full.validate()
    assert full.requested_infinite_life_cycles() == 2.0e9
    assert DEFAULT_INFINITE_LIFE_CYCLES == 1.0e9


@pytest.mark.parametrize(
    "overrides",
    [
        {"loading_ratio": 0.2},
        {"stress_component": "bogus"},
        {"scale_factor": 0.0},
        {"scale_factor": -1.0},
        {"scale_factor": math.nan},
        {"scale_factor": True},
        {"infinite_life_cycles": 0.0},
        {"infinite_life_cycles": math.inf},
        {"exposure_duration_s": 0.0},
        {"frequency_selection": "bogus"},
        {"spectral_method": "bogus"},
    ],
)
def test_stress_life_config_rejects_scalar_and_option_invalid(overrides: dict) -> None:
    with pytest.raises(ValueError):
        fatigue_config(**overrides).validate()


def test_static_fatigue_setup_validation() -> None:
    fatigue_setup().validate()
    with pytest.raises(ValueError):
        fatigue_setup(scale_factor=0.0).validate()
    with pytest.raises(ValueError):
        StaticFatigueSetup(static=static_setup(element_size_mm=0.0), fatigue=fatigue_config()).validate()
    with pytest.raises(ValueError):
        StaticFatigueSetup(static="not-static", fatigue=fatigue_config()).validate()  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        StaticFatigueSetup(static=static_setup(), fatigue="not-fatigue").validate()  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Script rendering (ASCII + compile + keywords)
# ---------------------------------------------------------------------------


def test_ironpython_helpers_fragment_is_ascii_and_has_reusable_entry_points() -> None:
    assert IRONPYTHON_FATIGUE_HELPERS.isascii()
    for keyword in (
        "def write_sn_curve(",
        "def configure_fatigue_tool(",
        "def fatigue_tool_properties(",
        "def result_state(",
        "def enum_value(",
        "def parse_number(",
    ):
        assert keyword in IRONPYTHON_FATIGUE_HELPERS


def test_render_static_fatigue_setup_is_ascii_compilable_and_complete() -> None:
    setup = StaticFatigueSetup(
        static=static_setup(
            gravity=GravityLoad(9.80665, (0.0, -1.0, 0.0)),
            forces=(
                ForceLoad((362,), (0.0, 40.0, 0.0)),
                ForceLoad((362,), (0.0, 60.0, 0.0)),
            ),
            pressures=(PressureLoad((361,), 20000.0),),
            result_prefix="fat_probe",
        ),
        fatigue=fatigue_config(
            loading_type="ratio",
            loading_ratio=0.25,
            stress_component="max_shear",
            scale_factor=0.8,
            infinite_life_cycles=2.0e9,
        ),
    )
    script = render_mechanical_static_fatigue_setup(setup)
    assert script.isascii()
    compile(script, "<fatigue_static_setup>", "exec")
    assert "@ROUND_DIR@" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    for keyword in (
        "mesh.UseAdaptiveSizing = False",
        "mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), \"mm\")",
        "mesh.GenerateMesh()",
        "mesh_use_adaptive_sizing_readback",
        "write_sn_curve(model, material, SN_CURVE_POINTS)",
        "S-N Curve",
        "SetDoubleData(row, stress_value)",
        "SetDoubleData(row, cycles_value)",
        "RemoveRows(0, rows - 1, False)",
        "AddRows(n - rows)",
        "solution.AddFatigueTool()",
        "FatigueToolAnalysisType",
        "StressLife",
        "FATIGUE_LOADING_TYPE = \"ratio\"",
        "FATIGUE_LOADING_RATIO = 0.25",
        "FATIGUE_STRESS_COMPONENT = \"max_shear\"",
        "FATIGUE_SCALE_FACTOR = 0.8",
        "FATIGUE_INFINITE_LIFE = 2000000000.0",
        "fatigue.LoadingRatio = float(FATIGUE_LOADING_RATIO)",
        "fatigue.StressComponent = enum_value(sc_type, sc_member)",
        "fatigue.ScaleFactor = float(FATIGUE_SCALE_FACTOR)",
        "fatigue.InfiniteLife = float(FATIGUE_INFINITE_LIFE)",
        "FatigueToolResultsInputType",
        "MeanStressTheoryType",
        "NoneStress",
        "fatigue.AddLife()",
        "fatigue.AddDamage()",
        "fatigue.AddSafetyFactor()",
        "model.Solve(True)",
        "results.json",
        "fatigue_life_maximum_cycles",
        "fatigue_damage_maximum",
        "fatigue_safety_factor_minimum",
        "mechanical_error.txt",
        "mech_status.txt",
        "FatigueStrengthFactor",
    ):
        assert keyword in script
    assert "400000000.0" in script and "1000000.0" in script
    assert "FATIGUE_INFINITE_LIFE = None" not in script


def test_render_setup_without_material_still_writes_sn_on_active_material() -> None:
    setup = StaticFatigueSetup(static=static_setup(material=None), fatigue=fatigue_config())
    script = render_mechanical_static_fatigue_setup(setup)
    assert script.isascii()
    compile(script, "<fatigue_static_setup_nomat>", "exec")
    assert "MATERIAL_ENABLED = False" in script
    assert "material = find_active_material(model, bodies)" in script
    assert "write_sn_curve(model, material, SN_CURVE_POINTS)" in script


def test_render_setup_supports_zero_based_and_optional_vibration_fields() -> None:
    zero = StaticFatigueSetup(
        static=static_setup(),
        fatigue=fatigue_config(loading_type="zero_based"),
    )
    script = render_mechanical_static_fatigue_setup(zero)
    assert 'FATIGUE_LOADING_TYPE = "zero_based"' in script
    assert "FATIGUE_LOADING_RATIO = None" in script
    assert "FATIGUE_INFINITE_LIFE = None" in script

    vibration = StaticFatigueSetup(
        static=static_setup(),
        fatigue=fatigue_config(
            exposure_duration_s=600.0,
            frequency_selection="multiple",
            spectral_method="narrow_band",
        ),
    )
    osc = render_mechanical_static_fatigue_setup(vibration)
    assert osc.isascii()
    compile(osc, "<fatigue_static_setup_vibration>", "exec")
    assert "FATIGUE_EXPOSURE_DURATION_S = 600.0" in osc
    assert 'FATIGUE_FREQUENCY_SELECTION = "multiple"' in osc
    assert 'FATIGUE_SPECTRAL_METHOD = "narrow_band"' in osc
    assert "fatigue.ExposureDuration = Quantity(float(FATIGUE_EXPOSURE_DURATION_S), \"s\")" in osc


def test_render_static_fatigue_readback_is_ascii_compilable_and_checks_values() -> None:
    setup = fatigue_setup(
        loading_type="ratio",
        loading_ratio=0.25,
        infinite_life_cycles=2.0e9,
        stress_component="abs_max_principal",
    )
    script = render_mechanical_static_fatigue_readback(setup)
    assert script.isascii()
    compile(script, "<fatigue_static_readback>", "exec")
    assert "@ROUND_DIR@" in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    for keyword in (
        "results_after_update.json",
        "readback_status",
        "\"FAIL\"",
        "\"OK\"",
        "FatigueTool",
        "FatigueLife",
        "FatigueDamage",
        "FatigueSafetyFactor",
        "TotalDeformation",
        "EquivalentStress",
        "S-N Curve",
        "sn_curve_values_match",
        "EXPECTED_LOADING_TYPE_READBACK = \"Ratio\"",
        "EXPECTED_STRESS_COMPONENT_READBACK = \"FatigueToolAbsMaxPrincipal\"",
        "EXPECTED_SCALE_FACTOR = 1.0",
        "EXPECTED_LOADING_RATIO = 0.25",
        "EXPECTED_INFINITE_LIFE = 2000000000.0",
        "EXPECTED_SN_PAIRS = [[1000.0, 400000000.0], [10000.0, 200000000.0], "
        "[100000.0, 100000000.0], [1000000.0, 50000000.0]]",
        "EXPECTED_SN_ROW_COUNT = 4",
        "mechanical_readback_error.txt",
    ):
        assert keyword in script


def test_render_requires_valid_config() -> None:
    bad = StaticFatigueSetup(static=static_setup(), fatigue=fatigue_config(scale_factor=0.0))
    with pytest.raises(ValueError):
        render_mechanical_static_fatigue_setup(bad)
    with pytest.raises(ValueError):
        render_mechanical_static_fatigue_readback(bad)


# ---------------------------------------------------------------------------
# Resolver tests
# ---------------------------------------------------------------------------


def test_resolver_reuses_static_loads_and_builds_fatigue_setup(case_with_fatigue, inventory) -> None:
    resolved = build_fatigue_static_setup_from_case(
        case_with_fatigue, inventory, element_size_mm=2.0
    )
    assert isinstance(resolved, ResolvedFatigueStaticCase)
    assert isinstance(resolved.setup, StaticFatigueSetup)
    static = resolved.setup.static
    fatigue = resolved.setup.fatigue

    direct = build_static_loads_setup_from_case(
        case_with_fatigue.model_copy(update={"fatigue": None}),
        inventory,
        element_size_mm=2.0,
        result_prefix="static_fatigue",
    )
    assert static == direct.setup
    assert resolved.active_body_ids == direct.active_body_ids == (1,)
    assert resolved.audits == direct.audits
    assert static.active_body_indices == (1,)
    assert static.fixed_face_ids == (368,)
    assert static.element_size_mm == 2.0
    assert static.result_prefix == "static_fatigue"
    assert [f.face_ids for f in static.forces] == [(362,), (362,)]
    assert [f.vector_N for f in static.forces] == [(0.0, 40.0, 0.0), (0.0, 60.0, 0.0)]
    assert static.pressures[0].face_ids == (361,)
    assert static.gravity is not None and static.gravity.acceleration_m_s2 == 9.80665
    assert static.material is not None and static.material.label == "STEEL-LIKE-200GPA"

    assert fatigue.loading_type == "fully_reversed"
    assert fatigue.loading_ratio is None
    assert fatigue.stress_component == "signed_von_mises"
    assert fatigue.scale_factor == 1.0
    assert fatigue.infinite_life_cycles is None
    assert [p.cycles for p in fatigue.sn_curve] == [1.0e3, 1.0e4, 1.0e5, 1.0e6]
    assert [p.stress_amplitude_Pa for p in fatigue.sn_curve] == [
        400.0e6,
        200.0e6,
        100.0e6,
        50.0e6,
    ]
    assert len(resolved.assumptions) >= 5
    assert any("NoneStress" in text for text in resolved.assumptions)
    assert any("S-N Curve" in text for text in resolved.assumptions)
    assert any("InfiniteLife" in text for text in resolved.assumptions)


def test_resolver_prefix_ratio_and_to_dict(case_with_fatigue, inventory) -> None:
    ratio_case = case_with_fatigue.model_copy(
        update={
            "fatigue": fatigue_spec(
                loading_type="ratio",
                loading_ratio=0.25,
                stress_component="max_principal",
                scale_factor=0.75,
                infinite_life_cycles=2.0e9,
            )
        }
    )
    resolved = build_static_fatigue_setup_from_case(
        ratio_case, inventory, element_size_mm=1.5, result_prefix="fat_custom"
    )
    assert resolved.setup.static.element_size_mm == 1.5
    assert resolved.setup.static.result_prefix == "fat_custom"
    fatigue = resolved.setup.fatigue
    assert fatigue.loading_type == "ratio"
    assert fatigue.loading_ratio == 0.25
    assert fatigue.stress_component == "max_principal"
    assert fatigue.scale_factor == 0.75
    assert fatigue.infinite_life_cycles == 2.0e9
    assert any("2e+09" in text or "2000000000.0" in text for text in resolved.assumptions)
    data = resolved.to_dict()
    assert data["active_body_ids"] == [1]
    assert data["setup"]["static"]["fixed_face_ids"] == [368]
    assert data["setup"]["static"]["material"]["label"] == "STEEL-LIKE-200GPA"
    assert data["setup"]["fatigue"]["method"] == "stress_life"
    assert data["setup"]["fatigue"]["loading_type"] == "ratio"
    assert data["setup"]["fatigue"]["loading_ratio"] == 0.25
    assert data["setup"]["fatigue"]["loading_type_readback"] == "Ratio"
    assert data["setup"]["fatigue"]["stress_component_readback"] == "FatigueToolMaxPrincipal"
    assert [p["cycles"] for p in data["setup"]["fatigue"]["sn_curve"]] == [
        1.0e3,
        1.0e4,
        1.0e5,
        1.0e6,
    ]
    assert len(data["audits"]) == len(resolved.audits) >= 2


def test_resolver_requires_top_level_fatigue(case_with_fatigue, inventory) -> None:
    no_fatigue = case_with_fatigue.model_copy(update={"fatigue": None})
    with pytest.raises(MissingFatigueSpec):
        build_fatigue_static_setup_from_case(no_fatigue, inventory, element_size_mm=2.0)


@pytest.mark.parametrize(
    "updates",
    [
        {
            "workflow": [
                WorkflowStep(id="static", kind="static_structural"),
                WorkflowStep(id="fatigue", kind="fatigue", depends_on=["static"]),
            ]
        },
        {"random_vibration": object()},
        {"shock": object()},
        {"thermal": object()},
        {"bolts": [object()]},
        {"coupling": "thermal_structural_one_way"},
        {"harmonic_response": object()},
        {"transient_structural": object()},
        {"topology_optimization": object()},
        {"requested_metrics": ["max_equivalent_stress"]},
        {"fatigue": fatigue_spec(loading_type="history")},
        {"fatigue": fatigue_spec(exposure_duration_s=3600.0)},
        {"fatigue": fatigue_spec(frequency_selection="single")},
        {"fatigue": fatigue_spec(spectral_method="steinberg")},
    ],
)
def test_resolver_rejects_unsupported_scope(case_with_fatigue, inventory, updates: dict) -> None:
    bad_case = case_with_fatigue.model_copy(update=updates)
    with pytest.raises(UnsupportedFatigueScope):
        build_fatigue_static_setup_from_case(bad_case, inventory, element_size_mm=2.0)


def test_resolver_propagates_static_scope_errors(case_with_fatigue, inventory) -> None:
    no_loads = case_with_fatigue.model_copy(update={"loads": [], "gravity": None})
    with pytest.raises(UnsupportedStaticScope):
        build_fatigue_static_setup_from_case(no_loads, inventory, element_size_mm=2.0)


def test_resolver_accepts_minimal_valid_fatigue_yaml_roundtrip(tmp_path, inventory) -> None:
    # Contract-level parse of a YAML containing fatigue works with load_case_file;
    # the geometry file must exist next to case.yaml.
    import yaml

    (tmp_path / "input").mkdir()
    for name in ("Cantilever.stp",):
        (tmp_path / "input" / name).write_bytes((CASE_DIR / "input" / name).read_bytes())
    case_text = (CASE_DIR / "case.yaml").read_text(encoding="utf-8")
    data = yaml.safe_load(case_text)
    data["case_id"] = "fatigue_yaml_case"
    data["model"]["file"] = "input/Cantilever.stp"
    data["fatigue"] = {
        "method": "stress_life",
        "sn_curve": [
            {"stress_amplitude_Pa": 400.0e6, "cycles": 1000.0},
            {"stress_amplitude_Pa": 200.0e6, "cycles": 10000.0},
            {"stress_amplitude_Pa": 100.0e6, "cycles": 100000.0},
            {"stress_amplitude_Pa": 50.0e6, "cycles": 1000000.0},
        ],
        "loading_type": "zero_based",
        "stress_component": "von_mises",
        "scale_factor": 1.25,
        "infinite_life_cycles": 5.0e8,
    }
    (tmp_path / "case.yaml").write_text(
        yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    loaded = load_case_file(tmp_path / "case.yaml").case
    assert isinstance(loaded, CaseSpec)
    resolved = build_fatigue_static_setup_from_case(loaded, inventory, element_size_mm=2.0)
    assert resolved.setup.fatigue.loading_type == "zero_based"
    assert resolved.setup.fatigue.stress_component == "von_mises"
    assert resolved.setup.fatigue.scale_factor == 1.25
    assert resolved.setup.fatigue.infinite_life_cycles == 5.0e8
    assert resolved.setup.static.fixed_face_ids == (368,)
    script = render_mechanical_static_fatigue_setup(resolved.setup)
    assert script.isascii()
    compile(script, "<fatigue_yaml_case>", "exec")
