from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from pydantic import ValidationError

from cae_auto.ansys.harmonic_response import (
    ALLOWED_OUTPUTS,
    HarmonicResponseSetup,
    render_harmonic_response_readback,
    render_harmonic_response_setup,
)
from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    BodyIdsRule,
    CaseSpec,
    FaceIdsRule,
    FixedSupport,
    ForceLoad,
    GravitySpec,
    HarmonicExcitation,
    HarmonicFrequencyRange,
    HarmonicResponseSpec,
    MaterialSpec,
    PsdPoint,
    RandomVibrationSpec,
    StructuralProperties,
    WorkflowStep,
)
from cae_auto.planning.harmonic_resolver import (
    HarmonicMappingError,
    MissingHarmonicMaterialProperties,
    MissingHarmonicResponseSpec,
    UnsupportedHarmonicScope,
    build_harmonic_response_setup_from_case,
)
from cae_auto.planning.static_resolver import MissingSelectionRule

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "rv_case"


@pytest.fixture(scope="module")
def base_case() -> CaseSpec:
    return load_case_file(FIXTURE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads(
        (FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8")
    )


def harmonic_spec(**updates) -> HarmonicResponseSpec:
    data = {
        "method": "msup",
        "excitation": {
            "type": "force",
            "target": "face:F_load",
            "amplitude": 100.0,
            "phase_deg": 0.0,
        },
        "frequency_range": {"start_Hz": 20.0, "end_Hz": 2000.0, "points": 20},
        "damping_ratio": 0.02,
    }
    data.update(updates)
    return HarmonicResponseSpec(**data)


def make_case(base_case: CaseSpec, **updates) -> CaseSpec:
    selection_rules = {
        **base_case.selection_rules,
        "face:F_load": BodyExtremeCentroidRule(
            mode="body_extreme_centroid",
            bodies=[1],
            axis="X",
            side="max",
            tolerance_raw=1.0e-6,
            min_area_raw=100.0,
        ),
    }
    payload = {
        "random_vibration": None,
        "harmonic_response": harmonic_spec(),
        "selection_rules": selection_rules,
    }
    payload.update(updates)
    return base_case.model_copy(update=payload)


def build(case: CaseSpec, inventory: dict, **kwargs):
    kwargs.setdefault("element_size_mm", 2.0)
    return build_harmonic_response_setup_from_case(case, inventory, **kwargs)


# ---------------------------------------------------------------------------
# Contract validation (reusing the lead-provided pydantic models)
# ---------------------------------------------------------------------------


def test_contract_defaults_and_valid_spec() -> None:
    spec = HarmonicResponseSpec(
        excitation={"type": "force", "target": "face:F_load", "amplitude": 100.0},
        frequency_range={"start_Hz": 20.0, "end_Hz": 2000.0, "points": 20},
        damping_ratio=0.02,
    )
    assert spec.method == "msup"
    assert spec.excitation.phase_deg == 0.0
    assert spec.frequency_range.points == 20


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("points", 1),
        ("points", 1001),
        ("points", 2.5),
        ("points", True),
        ("start_Hz", 0.0),
        ("start_Hz", -5.0),
        ("end_Hz", 0.0),
    ],
)
def test_contract_rejects_bad_frequency_range(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        HarmonicFrequencyRange(**{"start_Hz": 20.0, "end_Hz": 2000.0, "points": 20, field: value})


def test_contract_rejects_decreasing_range() -> None:
    with pytest.raises(ValidationError, match="end_Hz"):
        HarmonicFrequencyRange(start_Hz=2000.0, end_Hz=20.0, points=20)


def test_contract_allows_single_frequency() -> None:
    spec = harmonic_spec(frequency_range={"start_Hz": 100.0, "end_Hz": 100.0, "points": 2})
    assert spec.frequency_range.start_Hz == spec.frequency_range.end_Hz == 100.0


@pytest.mark.parametrize("amplitude", [0.0, -1.0, math.inf, math.nan])
def test_contract_rejects_bad_amplitude(amplitude: float) -> None:
    with pytest.raises(ValidationError):
        HarmonicExcitation(type="force", target="face:F_load", amplitude=amplitude)


@pytest.mark.parametrize("phase", [math.inf, math.nan])
def test_contract_rejects_nonfinite_phase(phase: float) -> None:
    with pytest.raises(ValidationError):
        HarmonicExcitation(type="force", target="face:F_load", amplitude=1.0, phase_deg=phase)


@pytest.mark.parametrize("damping", [0.0, 1.0, -0.1, 1.5, math.nan])
def test_contract_rejects_bad_damping(damping: float) -> None:
    with pytest.raises(ValidationError):
        harmonic_spec(damping_ratio=damping)


def test_contract_rejects_unsupported_method_and_extra_field() -> None:
    with pytest.raises(ValidationError):
        harmonic_spec(method="direct")
    with pytest.raises(ValidationError):
        harmonic_spec(extra_field=1)


# ---------------------------------------------------------------------------
# Resolver: valid paths
# ---------------------------------------------------------------------------


def test_fixture_resolves_force_to_setup(base_case: CaseSpec, inventory: dict) -> None:
    resolved = build(make_case(base_case), inventory)
    setup = resolved.setup
    assert resolved.active_body_ids == (1,)
    assert setup.active_body_indices == (1,)
    assert setup.fixed_face_ids == (368,)
    assert setup.excitation_type == "force"
    assert setup.excitation_face_ids == (362,)
    assert setup.excitation_amplitude == 100.0
    assert setup.excitation_phase_deg == 0.0
    assert setup.start_hz == 20.0
    assert setup.end_hz == 2000.0
    assert setup.points == 20
    assert setup.damping_ratio == 0.02
    assert setup.element_size_mm == 2.0
    assert setup.maximum_modes == 6
    assert setup.outputs == ALLOWED_OUTPUTS
    assert setup.force_direction_axis == "Y"
    assert setup.result_prefix == "harmonic_cantilever_modal_rv_case"
    assert setup.material == SingleMaterialOverride(
        label="AL-LIKE-E70",
        youngs_modulus_Pa=70.0e9,
        poisson_ratio=0.33,
        density_kg_m3=2700.0,
    )
    audits = {audit.selector: audit for audit in resolved.audits}
    assert set(audits) == {"body:beam", "face:F_fixed", "face:F_load"}
    assert audits["body:beam"].resolved_ids == (1,)
    assert audits["face:F_fixed"].resolved_ids == (368,)
    assert audits["face:F_load"].resolved_ids == (362,)
    joined = " ".join(resolved.assumptions)
    assert "ModalEnvironmentHarmonicIC" in joined
    assert "DampingRatio=0.02" in joined
    assert "SolutionIntervals=19" in joined
    assert "Y" in joined


def test_pressure_excitation_resolves_with_zero_phase(base_case: CaseSpec, inventory: dict) -> None:
    spec = harmonic_spec(
        excitation={"type": "pressure", "target": "face:F_load", "amplitude": 1000.0, "phase_deg": 0.0},
        damping_ratio=0.05,
    )
    resolved = build(make_case(base_case, harmonic_response=spec), inventory)
    assert resolved.setup.excitation_type == "pressure"
    assert resolved.setup.excitation_amplitude == 1000.0
    assert resolved.setup.excitation_phase_deg == 0.0
    assert resolved.setup.damping_ratio == 0.05
    assert "Pa" in " ".join(resolved.assumptions)


def test_pressure_nonzero_phase_rejected_with_api_fact(base_case: CaseSpec, inventory: dict) -> None:
    spec = harmonic_spec(
        excitation={"type": "pressure", "target": "face:F_load", "amplitude": 1000.0, "phase_deg": 30.0}
    )
    with pytest.raises(UnsupportedHarmonicScope, match="只读"):
        build(make_case(base_case, harmonic_response=spec), inventory)


def test_force_nonzero_phase_resolves(base_case: CaseSpec, inventory: dict) -> None:
    spec = harmonic_spec(
        excitation={"type": "force", "target": "face:F_load", "amplitude": 100.0, "phase_deg": 30.0}
    )
    resolved = build(make_case(base_case, harmonic_response=spec), inventory)
    assert resolved.setup.excitation_type == "force"
    assert resolved.setup.excitation_phase_deg == 30.0


def test_resolved_to_dict_is_json_serializable(base_case: CaseSpec, inventory: dict) -> None:
    resolved = build(make_case(base_case), inventory)
    restored = json.loads(json.dumps(resolved.to_dict(), ensure_ascii=False, sort_keys=True))
    assert restored["active_body_ids"] == [1]
    assert restored["setup"]["fixed_face_ids"] == [368]
    assert restored["setup"]["excitation_face_ids"] == [362]
    assert restored["setup"]["excitation_type"] == "force"
    assert restored["setup"]["points"] == 20
    assert restored["setup"]["material"]["label"] == "AL-LIKE-E70"
    assert len(restored["audits"]) == 3
    assert restored["assumptions"]


def test_overrides_prefix_and_outputs(base_case: CaseSpec, inventory: dict) -> None:
    resolved = build(
        make_case(base_case),
        inventory,
        element_size_mm=1.5,
        maximum_modes=10,
        outputs=("total_deformation",),
        result_prefix="custom_prefix",
        force_direction_axis="X",
    )
    assert resolved.setup.element_size_mm == 1.5
    assert resolved.setup.maximum_modes == 10
    assert resolved.setup.outputs == ("total_deformation",)
    assert resolved.setup.result_prefix == "custom_prefix"
    assert resolved.setup.force_direction_axis == "X"
    assert "MaximumModesToFind=10" in " ".join(resolved.assumptions)


# ---------------------------------------------------------------------------
# Resolver: invalid inputs
# ---------------------------------------------------------------------------


def test_missing_harmonic_spec_rejected(base_case: CaseSpec, inventory: dict) -> None:
    case = make_case(base_case, harmonic_response=None)
    with pytest.raises(MissingHarmonicResponseSpec):
        build(case, inventory)


def test_missing_explicit_material_properties_rejected(base_case: CaseSpec, inventory: dict) -> None:
    case = make_case(
        base_case,
        materials=[MaterialSpec(target="body:beam", grade="AL-LIKE-E70")],
    )
    with pytest.raises(MissingHarmonicMaterialProperties):
        build(case, inventory)


@pytest.mark.parametrize(
    "updates",
    [
        {"loads": [ForceLoad(type="force", target="face:F_load", vector_N=(0.0, 10.0, 0.0))]},
        {"gravity": GravitySpec(direction=(0.0, -1.0, 0.0), acceleration_m_s2=9.81)},
        {
            "random_vibration": RandomVibrationSpec(
                direction="Y",
                psd=[PsdPoint(frequency_Hz=20.0, psd_g2_Hz=0.01), PsdPoint(frequency_Hz=200.0, psd_g2_Hz=0.01)],
            )
        },
        {"requested_metrics": ["max_total_deformation"]},
        {
            "workflow": [
                WorkflowStep(id="modal_up", kind="modal"),
                WorkflowStep(id="harmonic_down", kind="harmonic_response", depends_on=["modal_up"]),
            ]
        },
    ],
)
def test_unsupported_top_level_fields_rejected(
    base_case: CaseSpec, inventory: dict, updates: dict
) -> None:
    case = make_case(base_case, **updates)
    with pytest.raises(UnsupportedHarmonicScope, match="不能静默忽略"):
        build(case, inventory)


def test_multiple_materials_rejected(base_case: CaseSpec, inventory: dict) -> None:
    extra = MaterialSpec(
        target="body:beam",
        properties=StructuralProperties(youngs_modulus_Pa=1.0e11, poisson_ratio=0.3, density_kg_m3=7800.0),
    )
    case = make_case(base_case, materials=[*base_case.materials, extra])
    with pytest.raises(UnsupportedHarmonicScope, match="单材料"):
        build(case, inventory)


def test_unapplied_material_fields_rejected(base_case: CaseSpec, inventory: dict) -> None:
    material = base_case.materials[0]
    props = material.properties.model_copy(update={"yield_strength_Pa": 2.0e8})
    case = make_case(base_case, materials=[material.model_copy(update={"properties": props})])
    with pytest.raises(UnsupportedHarmonicScope, match="只应用 E/nu/rho"):
        build(case, inventory)


def test_multiple_supports_rejected(base_case: CaseSpec, inventory: dict) -> None:
    case = make_case(
        base_case,
        supports=[base_case.supports[0], FixedSupport(type="fixed", target="face:F_load")],
    )
    with pytest.raises(UnsupportedHarmonicScope, match="单个 fixed"):
        build(case, inventory)


def test_multiple_active_bodies_rejected(base_case: CaseSpec, inventory: dict) -> None:
    case = make_case(
        base_case,
        selection_rules={
            **make_case(base_case).selection_rules,
            "body:beam": BodyIdsRule(mode="body_ids", ids=[0, 1]),
        },
    )
    with pytest.raises(UnsupportedHarmonicScope, match="单个活动体"):
        build(case, inventory)


def test_excitation_on_foreign_body_face_rejected(base_case: CaseSpec, inventory: dict) -> None:
    case = make_case(
        base_case,
        selection_rules={
            **make_case(base_case).selection_rules,
            "face:F_foreign": FaceIdsRule(mode="face_ids", ids=[26]),
        },
    )
    spec = harmonic_spec(
        excitation={"type": "force", "target": "face:F_foreign", "amplitude": 100.0, "phase_deg": 0.0}
    )
    case = case.model_copy(update={"harmonic_response": spec})
    with pytest.raises(UnsupportedHarmonicScope, match="不属于活动体"):
        build(case, inventory)


def test_fixed_on_foreign_body_face_rejected(base_case: CaseSpec, inventory: dict) -> None:
    case = make_case(
        base_case,
        selection_rules={
            **make_case(base_case).selection_rules,
            "face:F_foreign": FaceIdsRule(mode="face_ids", ids=[26]),
        },
        supports=[FixedSupport(type="fixed", target="face:F_foreign")],
    )
    with pytest.raises(UnsupportedHarmonicScope, match="不属于活动体"):
        build(case, inventory)


def test_missing_excitation_selection_rule_rejected(base_case: CaseSpec, inventory: dict) -> None:
    rules = dict(make_case(base_case).selection_rules)
    rules.pop("face:F_load")
    case = make_case(base_case, selection_rules=rules)
    with pytest.raises(MissingSelectionRule):
        build(case, inventory)


@pytest.mark.parametrize("field", ["element_size_mm", "maximum_modes", "force_direction_axis", "outputs"])
def test_invalid_resolver_options_rejected(
    base_case: CaseSpec, inventory: dict, field: str
) -> None:
    bad = {
        "element_size_mm": 0.0,
        "maximum_modes": 0,
        "force_direction_axis": "-Y",
        "outputs": ("unknown",),
    }
    kwargs = {"element_size_mm": 2.0, field: bad[field]}
    with pytest.raises(HarmonicMappingError):
        build_harmonic_response_setup_from_case(make_case(base_case), inventory, **kwargs)


# ---------------------------------------------------------------------------
# Config dataclass and script rendering
# ---------------------------------------------------------------------------


def test_setup_dataclass_rejects_bad_values() -> None:
    kwargs = {
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "excitation_type": "force",
        "excitation_face_ids": (362,),
        "excitation_amplitude": 100.0,
        "excitation_phase_deg": 0.0,
        "start_hz": 20.0,
        "end_hz": 2000.0,
        "points": 20,
        "damping_ratio": 0.02,
        "element_size_mm": 2.0,
    }
    assert HarmonicResponseSetup(**kwargs).points == 20
    for field, value in (
        ("points", 1),
        ("damping_ratio", 0.0),
        ("damping_ratio", 1.0),
        ("excitation_amplitude", -1.0),
        ("end_hz", 10.0),
        ("element_size_mm", 0.0),
        ("maximum_modes", 0),
        ("outputs", ("bad",)),
        ("excitation_type", "moment"),
    ):
        with pytest.raises(ValueError):
            HarmonicResponseSetup(**{**kwargs, field: value})
    with pytest.raises(ValueError, match="PhaseAngle"):
        HarmonicResponseSetup(**{**kwargs, "excitation_type": "pressure", "excitation_phase_deg": 30.0})


def test_rendered_setup_is_ascii_compilable_and_contains_keywords(
    base_case: CaseSpec, inventory: dict
) -> None:
    resolved = build(make_case(base_case), inventory)
    script = render_harmonic_response_setup(resolved.setup)
    assert script.isascii()
    compile(script, "harmonic_setup.py", "exec")
    for keyword in (
        "Model.AddModalAnalysis()",
        "ModalEnvironmentHarmonicIC",
        "AddFixedSupport",
        "MaximumModesToFind",
        "RangeMinimum",
        "RangeMaximum",
        "SolutionIntervals",
        "DampingRatio",
        "AddForce",
        "LoadDefineBy.Components",
        "YComponent",
        "YPhaseAngle",
        "mesh.UseAdaptiveSizing = False",
        "mesh.ElementSize = Quantity",
        "GenerateMesh()",
        "solve.out",
        "solve_out_harmonic.txt",
        "results.json",
        "mech_status.txt",
        "setup_complete",
    ):
        assert keyword in script, keyword
    assert "SOLUTION_INTERVALS = 19" in script
    assert "EXCITATION_TYPE = \"force\"" in script
    assert "FORCE_DIRECTION_AXIS = \"Y\"" in script
    assert "@ROUND_DIR@" in script


def test_rendered_pressure_setup_targets_pressure(
    base_case: CaseSpec, inventory: dict
) -> None:
    spec = harmonic_spec(
        excitation={"type": "pressure", "target": "face:F_load", "amplitude": 1000.0, "phase_deg": 0.0}
    )
    resolved = build(make_case(base_case, harmonic_response=spec), inventory)
    script = render_harmonic_response_setup(resolved.setup)
    assert script.isascii()
    compile(script, "harmonic_pressure_setup.py", "exec")
    assert "EXCITATION_TYPE = \"pressure\"" in script
    assert "AddPressure" in script
    assert "EXCITATION_AMPLITUDE = 1000.0" in script
    assert "EXCITATION_PHASE_DEG = 0.0" in script


def test_rendered_readback_is_ascii_compilable_and_contains_keywords() -> None:
    script = render_harmonic_response_readback()
    assert script.isascii()
    compile(script, "harmonic_readback.py", "exec")
    for keyword in (
        "results_after_update.json",
        "readback_status",
        "ModalEnvironmentHarmonicIC",
        "PreStressEnvironmentHarmonicIC",
        "DampingRatio",
        "RangeMinimum",
        "TotalDeformation",
        "EquivalentStress",
        "Maximum",
        "ReportedFrequency",
        "materials_error",
    ):
        assert keyword in script, keyword
