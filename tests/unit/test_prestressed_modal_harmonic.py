from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from cae_auto.ansys.prestressed_modal_harmonic import (
    PrestressedModalHarmonicSetup,
    render_prestressed_modal_harmonic_readback,
    render_prestressed_modal_harmonic_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyIdsRule,
    CaseSpec,
    HarmonicExcitation,
    HarmonicFrequencyRange,
    HarmonicResponseSpec,
    WorkflowStep,
)
from cae_auto.planning import prestressed_modal_harmonic_resolver as hm_mod
from cae_auto.planning.harmonic_resolver import (
    UnsupportedHarmonicScope,
    build_harmonic_response_setup_from_case,
)
from cae_auto.planning.prestressed_modal_harmonic_resolver import (
    ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE,
    PrestressedModalHarmonicMappingError,
    UnsupportedPrestressedModalHarmonicScope,
    build_prestressed_modal_harmonic_setup_from_case,
)
from cae_auto.planning.static_resolver import UnsupportedStaticScope

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_static"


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


@pytest.fixture(scope="module")
def base_case() -> CaseSpec:
    return load_case_file(FIXTURE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def make_case(base_case: CaseSpec, **updates) -> CaseSpec:
    payload = {
        "harmonic_response": harmonic_spec(),
        "workflow": [
            WorkflowStep(id="prestress", kind="static_structural"),
            WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            WorkflowStep(
                id="harmonic_out", kind="harmonic_response", depends_on=["modal_prestressed"]
            ),
        ],
    }
    payload.update(updates)
    return base_case.model_copy(update=payload)


def build(case: CaseSpec, inventory: dict, **kwargs):
    kwargs.setdefault("element_size_mm", 2.0)
    return build_prestressed_modal_harmonic_setup_from_case(case, inventory, **kwargs)


def test_route_constant() -> None:
    assert (
        ROUTE_PRESTRESSED_MODAL_HARMONIC_RESPONSE
        == "static_prestressed_modal_harmonic_response"
    )


def test_resolver_builds_static_modal_harmonic_stages(base_case, inventory) -> None:
    resolved = build(make_case(base_case), inventory)
    setup = resolved.setup
    assert isinstance(setup, PrestressedModalHarmonicSetup)
    assert setup.maximum_modes == 6
    assert setup.static.result_prefix == "static_prestress"
    assert setup.static.active_body_indices == (1,)
    assert setup.static.fixed_face_ids == (368,)
    assert len(setup.static.forces) == 1
    assert setup.harmonic.active_body_indices == (1,)
    assert setup.harmonic.fixed_face_ids == (368,)
    assert setup.harmonic.excitation_type == "force"
    assert setup.harmonic.excitation_face_ids == (362,)
    assert setup.harmonic.start_hz == 20.0
    assert setup.harmonic.end_hz == 2000.0
    assert setup.harmonic.points == 20
    assert setup.harmonic.damping_ratio == 0.02
    assert setup.harmonic.maximum_modes == 6
    assert resolved.active_body_ids == (1,)
    assert [item["kind"] for item in resolved.workflow] == [
        "static_structural",
        "modal",
        "harmonic_response",
    ]

    selectors = {audit.selector for audit in resolved.audits}
    assert {"body:beam", "face:F_fixed", "face:F_load"} <= selectors
    joined = " ".join(resolved.assumptions)
    assert "PreStressEnvironmentModalIC" in joined
    assert "ModalEnvironmentHarmonicIC" in joined
    assert "PreStressEnvironmentHarmonicIC" in joined
    assert "FixedSupport 仅施加在 Static Structural" in joined
    assert "static_structural -> modal -> harmonic_response" in joined
    assert "workflow_chain:" in joined
    # The standalone harmonic constraint assumption must not leak into the chain.
    assert "FixedSupport 加在上游 Modal 分析" not in joined

    restored = json.loads(json.dumps(resolved.to_dict(), ensure_ascii=False, sort_keys=True))
    assert restored["active_body_ids"] == [1]
    assert set(restored["setup"]) == {"static", "modal", "harmonic"}
    assert restored["setup"]["static"]["result_prefix"] == "static_prestress"
    assert restored["setup"]["static"]["fixed_face_ids"] == [368]
    assert restored["setup"]["modal"]["maximum_modes"] == 6
    assert restored["setup"]["harmonic"]["excitation_face_ids"] == [362]
    assert restored["setup"]["harmonic"]["points"] == 20
    assert restored["audits"]


def test_workflow_is_optional_and_when_given_must_be_the_linear_chain(base_case, inventory) -> None:
    no_workflow = make_case(base_case, workflow=None)
    resolved = build(no_workflow, inventory)
    assert resolved.workflow == ()
    assert "static_structural -> modal -> harmonic_response" in " ".join(resolved.assumptions)

    wrong_kinds = make_case(
        base_case,
        workflow=[
            WorkflowStep(id="modal", kind="modal"),
            WorkflowStep(id="harmonic", kind="harmonic_response", depends_on=["modal"]),
        ],
    )
    with pytest.raises(UnsupportedPrestressedModalHarmonicScope, match="仅处理"):
        build(wrong_kinds, inventory)

    nonlinear = make_case(
        base_case,
        workflow=[
            WorkflowStep(id="prestress", kind="static_structural"),
            WorkflowStep(id="modal_prestressed", kind="modal", depends_on=["prestress"]),
            WorkflowStep(
                id="harmonic_out",
                kind="harmonic_response",
                depends_on=["prestress", "modal_prestressed"],
            ),
        ],
    )
    with pytest.raises(UnsupportedPrestressedModalHarmonicScope, match="线性依赖"):
        build(nonlinear, inventory)


def test_missing_static_loads_rejected(base_case, inventory) -> None:
    case = make_case(base_case, loads=[], gravity=None)
    with pytest.raises(UnsupportedStaticScope, match="至少需要"):
        build(case, inventory)


def test_missing_harmonic_spec_rejected(base_case, inventory) -> None:
    case = make_case(base_case, harmonic_response=None)
    with pytest.raises(UnsupportedPrestressedModalHarmonicScope, match="harmonic_response"):
        build(case, inventory)


def test_downstream_harmonic_scope_rejected(base_case, inventory) -> None:
    spec = harmonic_spec(
        excitation={
            "type": "pressure",
            "target": "face:F_load",
            "amplitude": 1000.0,
            "phase_deg": 30.0,
        }
    )
    with pytest.raises(UnsupportedHarmonicScope, match="只读"):
        build(make_case(base_case, harmonic_response=spec), inventory)


def test_extra_top_level_analysis_block_rejected(base_case, inventory) -> None:
    case = make_case(base_case, random_vibration={})
    with pytest.raises(UnsupportedStaticScope, match="random_vibration"):
        build(case, inventory)


def test_multiple_active_bodies_rejected(base_case, inventory) -> None:
    rules = dict(base_case.selection_rules)
    rules["body:beam"] = BodyIdsRule(mode="body_ids", ids=[0, 1])
    case = make_case(base_case, selection_rules=rules)
    with pytest.raises(UnsupportedPrestressedModalHarmonicScope, match="单个活动体"):
        build(case, inventory)


def test_fixed_face_mismatch_rejected(base_case, inventory, monkeypatch) -> None:
    case = make_case(base_case)

    def fake_downstream(downstream_case, inv, *, element_size_mm):
        real = build_harmonic_response_setup_from_case(
            downstream_case, inv, element_size_mm=element_size_mm
        )
        return SimpleNamespace(
            setup=replace(real.setup, fixed_face_ids=(362,)),
            audits=real.audits,
            assumptions=real.assumptions,
        )

    monkeypatch.setattr(hm_mod, "build_harmonic_response_setup_from_case", fake_downstream)
    with pytest.raises(PrestressedModalHarmonicMappingError, match="fixed_face_ids 不一致"):
        build(case, inventory)


def test_active_body_mismatch_rejected(base_case, inventory, monkeypatch) -> None:
    case = make_case(base_case)

    def fake_downstream(downstream_case, inv, *, element_size_mm):
        real = build_harmonic_response_setup_from_case(
            downstream_case, inv, element_size_mm=element_size_mm
        )
        return SimpleNamespace(
            setup=replace(real.setup, active_body_indices=(0,)),
            audits=real.audits,
            assumptions=real.assumptions,
        )

    monkeypatch.setattr(hm_mod, "build_harmonic_response_setup_from_case", fake_downstream)
    with pytest.raises(PrestressedModalHarmonicMappingError, match="active_body_indices 不一致"):
        build(case, inventory)


def test_setup_validation_rejects_cross_stage_mismatch(base_case, inventory) -> None:
    resolved = build(make_case(base_case), inventory)
    with pytest.raises(ValueError, match="active_body_indices"):
        PrestressedModalHarmonicSetup(
            static=resolved.setup.static,
            harmonic=replace(resolved.setup.harmonic, active_body_indices=(0,)),
        )
    with pytest.raises(ValueError, match="fixed_face_ids"):
        PrestressedModalHarmonicSetup(
            static=resolved.setup.static,
            harmonic=replace(resolved.setup.harmonic, fixed_face_ids=(362,)),
        )


def test_rendered_setup_is_ascii_compilable_and_orders_static_prestress(base_case, inventory) -> None:
    resolved = build(make_case(base_case), inventory)
    script = render_prestressed_modal_harmonic_setup(resolved.setup)
    assert script.isascii()
    compile(script, "prestressed_modal_harmonic_setup.py", "exec")
    for keyword in (
        "Model.AddStaticStructuralAnalysis()",
        "Model.AddModalAnalysis()",
        "PreStressEnvironmentModalIC = static",
        "PreStressEnvironmentModalIC",
        "ModalEnvironmentHarmonicIC = modal",
        "ModalEnvironmentHarmonicIC",
        "PreStressEnvironmentHarmonicIC",
        "_probe_prestress_harmonic_ic",
        "fixed = static.AddFixedSupport()",
        "static.AddEarthGravity()",
        "static.AddForce()",
        "AddModalAnalysis()",
        "MaximumModesToFind",
        "RangeMinimum",
        "RangeMaximum",
        "SolutionIntervals",
        "DampingRatio",
        "solve_out_static.txt",
        "solve_out_modal.txt",
        "solve_out_harmonic.txt",
        "static_total_deformation_maximum",
        "static_equivalent_stress_maximum",
        "static_reaction_",
        'read_result_metrics("harmonic", "TotalDeformation", "total_deformation")',
        'read_result_metrics("harmonic", "EquivalentStress", "equivalent_stress")',
        'RES["chain"] = "static_structural -> prestressed_modal -> harmonic_response"',
        'RES["requested_outputs"]',
        "setup_complete",
        "readback_status",
    ):
        assert keyword in script, keyword
    # Fixed support belongs to Static, never Modal/Harmonic.
    assert "modal.AddFixedSupport" not in script
    assert "harmonic.AddFixedSupport" not in script
    # Geometry/FixedSupport is assigned before the prestress chain links.
    assert script.index("    configure_geometry(static, modal, harmonic)") < script.index(
        "    link_static_to_modal(static, modal)"
    )
    assert script.index("    link_static_to_modal(static, modal)") < script.index(
        "    link_modal_to_harmonic(static, modal, harmonic)"
    )


def test_rendered_pressure_setup_targets_pressure(base_case, inventory) -> None:
    spec = harmonic_spec(
        excitation={
            "type": "pressure",
            "target": "face:F_load",
            "amplitude": 1000.0,
            "phase_deg": 0.0,
        }
    )
    resolved = build(make_case(base_case, harmonic_response=spec), inventory)
    script = render_prestressed_modal_harmonic_setup(resolved.setup)
    assert script.isascii()
    compile(script, "prestressed_modal_harmonic_pressure_setup.py", "exec")
    assert 'EXCITATION_TYPE = "pressure"' in script
    assert "harmonic.AddPressure()" in script
    assert 'EXCITATION_AMPLITUDE = 1000.0' in script


def test_rendered_readback_is_ascii_compilable_and_has_result_keys() -> None:
    script = render_prestressed_modal_harmonic_readback()
    assert script.isascii()
    compile(script, "prestressed_modal_harmonic_readback.py", "exec")
    for keyword in (
        "results_after_update.json",
        "readback_status",
        "static_analysis_count",
        "modal_analysis_count",
        "harmonic_analysis_count",
        "PreStressEnvironmentModalIC",
        "ModalEnvironmentHarmonicIC",
        "PreStressEnvironmentHarmonicIC",
        "static_fixed_support_state",
        "static_result_TotalDeformation_maximum",
        "static_result_EquivalentStress_maximum",
        "static_result_ForceReaction_total",
        "harmonic_result_TotalDeformation",
        "harmonic_result_EquivalentStress",
        "requested_outputs",
        "materials_error",
    ):
        assert keyword in script, keyword
    # Static result keys are emitted through the lowercase static branch.
    assert 'key = prefix + "_result_" + result_kind' in script
    assert 'if prefix == "static":' in script
    assert 'OUT[key + "_state"] = state_of(child)' in script
