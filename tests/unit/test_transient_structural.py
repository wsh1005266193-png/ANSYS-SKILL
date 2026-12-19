from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from cae_auto.ansys.mechanical_static import SingleMaterialOverride
from cae_auto.ansys.transient_structural import (
    EXCITATION_FORCE,
    EXCITATION_PRESSURE,
    METHOD_MSUP,
    TransientExcitationSetup,
    TransientHistoryPoint,
    TransientStructuralSetup,
    render_transient_structural_readback,
    render_transient_structural_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import CaseSpec, TransientStructuralSpec
from cae_auto.planning.static_resolver import (
    MissingSelectionRule,
    SelectionResolutionError,
)
from cae_auto.planning.transient_resolver import (
    InvalidTransientHistory,
    MissingTransientMaterialProperties,
    MissingTransientStructuralSpec,
    UnsupportedTransientScope,
    build_transient_structural_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_static"
PROPS = {
    "youngs_modulus_Pa": 70.0e9,
    "poisson_ratio": 0.33,
    "density_kg_m3": 2700.0,
}
HISTORY = [
    {"time_s": 0.0, "value": 0.0},
    {"time_s": 0.05, "value": 100.0},
    {"time_s": 0.1, "value": 100.0},
]


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def base_payload() -> dict:
    case = load_case_file(FIXTURE_DIR / "case.yaml").case
    payload = copy.deepcopy(case.model_dump(mode="python"))
    payload.pop("loads", None)
    payload.pop("gravity", None)
    return payload


def transient_payload(**overrides) -> dict:
    payload = {
        "method": "msup",
        "end_time_s": 0.1,
        "time_step_s": 0.01,
        "damping_ratio": 0.02,
        "excitation": {
            "type": "force",
            "target": "face:F_load",
            "history": copy.deepcopy(HISTORY),
        },
    }
    payload.update(overrides)
    return payload


def make_case(base_payload: dict, transient: dict | None = None, **top_updates) -> CaseSpec:
    payload = copy.deepcopy(base_payload)
    payload["transient_structural"] = (
        transient_payload() if transient is None else transient
    )
    payload.update(top_updates)
    return CaseSpec.model_validate(payload)


def make_config(**overrides) -> TransientStructuralSetup:
    values = {
        "method": METHOD_MSUP,
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "excitation": TransientExcitationSetup(
            type=EXCITATION_FORCE,
            face_ids=(362,),
            history=tuple(
                TransientHistoryPoint(point["time_s"], point["value"]) for point in HISTORY
            ),
        ),
        "end_time_s": 0.1,
        "time_step_s": 0.01,
        "damping_ratio": 0.02,
        "element_size_mm": 2.0,
        "maximum_modes": 6,
        "result_prefix": "tr_test",
        "material": SingleMaterialOverride(
            label="AL-LIKE-E70",
            youngs_modulus_Pa=70.0e9,
            poisson_ratio=0.33,
            density_kg_m3=2700.0,
        ),
    }
    values.update(overrides)
    return TransientStructuralSetup(**values)


# ---------------------------------------------------------------- contract


def test_contract_accepts_valid_msup_history(base_payload) -> None:
    spec = make_case(base_payload).transient_structural
    assert isinstance(spec, TransientStructuralSpec)
    assert spec.method == "msup"
    assert spec.damping_ratio == 0.02
    assert [p.time_s for p in spec.excitation.history] == [0.0, 0.05, 0.1]


def test_contract_defaults_to_msup(base_payload) -> None:
    payload = transient_payload()
    payload.pop("method")
    spec = make_case(base_payload, transient=payload).transient_structural
    assert spec.method == "msup" and spec.damping_ratio == 0.02


def test_contract_rejects_history_extending_past_end_time(base_payload) -> None:
    payload = transient_payload()
    payload["end_time_s"] = 0.05
    payload["excitation"]["history"] = [
        {"time_s": 0.0, "value": 0.0},
        {"time_s": 0.1, "value": 10.0},
    ]
    with pytest.raises(ValidationError, match="不能超过 end_time_s"):
        make_case(base_payload, transient=payload)


@pytest.mark.parametrize(
    "history, message",
    [
        ([{"time_s": 0.001, "value": 0.0}, {"time_s": 0.1, "value": 1.0}], "必须从 time_s=0 开始"),
        ([{"time_s": 0.0, "value": 0.0}, {"time_s": 0.0, "value": 1.0}], "严格递增"),
        ([{"time_s": 0.0, "value": 0.0}, {"time_s": 0.2, "value": 1.0}, {"time_s": 0.1, "value": 2.0}], "严格递增"),
        ([{"time_s": 0.0, "value": 0.0}], "at least 2"),
    ],
)
def test_contract_rejects_invalid_history(base_payload, history, message) -> None:
    payload = transient_payload()
    payload["excitation"]["history"] = history
    with pytest.raises(ValidationError, match=message):
        make_case(base_payload, transient=payload)


def test_contract_rejects_negative_pressure_history(base_payload) -> None:
    payload = transient_payload()
    payload["excitation"]["type"] = "pressure"
    payload["excitation"]["history"] = [
        {"time_s": 0.0, "value": 0.0},
        {"time_s": 0.05, "value": -1.0},
    ]
    with pytest.raises(ValidationError, match="压力时间历程的 value 不能为负"):
        make_case(base_payload, transient=payload)


def test_contract_rejects_negative_time_and_negative_value_rules(base_payload) -> None:
    with pytest.raises(ValueError):
        TransientHistoryPoint(-0.1, 0.0)
    with pytest.raises(ValueError):
        TransientHistoryPoint(0.0, float("nan"))
    # force may be negative (reversed direction)
    payload = transient_payload()
    payload["excitation"]["history"] = [
        {"time_s": 0.0, "value": 0.0},
        {"time_s": 0.05, "value": -100.0},
    ]
    assert make_case(base_payload, transient=payload).transient_structural is not None


@pytest.mark.parametrize("overrides, message", [
    ({"end_time_s": 0.0}, "greater than 0"),
    ({"time_step_s": 0.0}, "greater than 0"),
    ({"time_step_s": 0.2}, "不能大于 end_time_s"),
    ({"damping_ratio": None}, "需要显式 damping_ratio"),
    ({"damping_ratio": 1.0}, "less than 1"),
    ({"damping_ratio": 0.0}, "greater than 0"),
    ({"method": "explicit"}, "Input should be"),
])
def test_contract_rejects_invalid_msup_settings(base_payload, overrides, message) -> None:
    payload = transient_payload(**overrides)
    with pytest.raises(ValidationError, match=message):
        make_case(base_payload, transient=payload)


# ---------------------------------------------------------------- setup dataclasses


def test_history_point_and_excitation_validation() -> None:
    with pytest.raises(ValueError, match="有限非负数"):
        TransientHistoryPoint(-1.0, 0.0)
    with pytest.raises(ValueError, match="有限数"):
        TransientHistoryPoint(0.0, float("inf"))
    with pytest.raises(ValueError, match="至少含 2 个点"):
        TransientExcitationSetup(EXCITATION_FORCE, (362,), (TransientHistoryPoint(0.0, 0.0),))
    with pytest.raises(ValueError, match="从 time_s=0 开始"):
        TransientExcitationSetup(
            EXCITATION_FORCE,
            (362,),
            (TransientHistoryPoint(0.01, 0.0), TransientHistoryPoint(0.1, 1.0)),
        )
    with pytest.raises(ValueError, match="严格递增"):
        TransientExcitationSetup(
            EXCITATION_FORCE,
            (362,),
            (TransientHistoryPoint(0.0, 0.0), TransientHistoryPoint(0.0, 1.0)),
        )
    pressure = TransientExcitationSetup(
        EXCITATION_PRESSURE,
        (362,),
        (TransientHistoryPoint(0.0, 0.0), TransientHistoryPoint(0.1, 1000.0)),
    )
    pressure.validate()
    with pytest.raises(ValueError, match="不能为负"):
        TransientExcitationSetup(
            EXCITATION_PRESSURE,
            (362,),
            (TransientHistoryPoint(0.0, 0.0), TransientHistoryPoint(0.1, -1.0)),
        )
    with pytest.raises(ValueError, match="force/pressure"):
        TransientExcitationSetup("moment", (362,), pressure.history)
    with pytest.raises(ValueError, match="不能重复"):
        TransientExcitationSetup(EXCITATION_FORCE, (362, 362), pressure.history)
    with pytest.raises(ValueError, match="只含非负整数"):
        TransientExcitationSetup(EXCITATION_FORCE, (-1,), pressure.history)


def test_setup_rejects_direct_method_with_probe_reason() -> None:
    with pytest.raises(ValueError, match="只读"):
        make_config(method="direct", damping_ratio=None)


@pytest.mark.parametrize("overrides", [
    {"damping_ratio": None},
    {"damping_ratio": 1.2},
    {"damping_ratio": 0.0},
    {"end_time_s": 0.0},
    {"time_step_s": -0.01},
    {"time_step_s": 0.2},
    {"element_size_mm": 0.0},
    {"maximum_modes": 0},
    {"active_body_indices": (1, 2)},
    {"fixed_face_ids": ()},
    {"result_prefix": "bad prefix"},
    {"force_direction": (0.0, 0.0, 0.0)},
])
def test_setup_validation_rejects_invalid_values(overrides) -> None:
    with pytest.raises(ValueError):
        make_config(**overrides)


def test_setup_validation_requires_transient_excitation_type() -> None:
    with pytest.raises(ValueError, match="TransientExcitationSetup"):
        make_config(excitation="force")


# ---------------------------------------------------------------- rendering


def test_render_setup_embeds_inputs_and_key_api_strings() -> None:
    script = render_transient_structural_setup(make_config())

    assert script.isascii()
    assert "@ROUND_DIR@" in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert 'METHOD = "msup"' in script
    assert "ACTIVE_BODY_INDICES = [1]" in script
    assert "FIXED_FACE_IDS = [368]" in script
    assert "ELEMENT_SIZE_MM = 2.0" in script
    assert "MAXIMUM_MODES = 6" in script
    assert 'EXCITATION_TYPE = "force"' in script
    assert "EXCITATION_FACE_IDS = [362]" in script
    assert "HISTORY_TIMES_S = [0.0, 0.05, 0.1]" in script
    assert "HISTORY_VALUES = [0.0, 100.0, 100.0]" in script
    assert "FORCE_DIRECTION = [0.0, 1.0, 0.0]" in script
    assert "END_TIME_S = 0.1" in script
    assert "TIME_STEP_S = 0.01" in script
    assert "DAMPING_RATIO = 0.02" in script
    assert "model.AddModalAnalysis()" in script
    assert "global MODAL, TRANS, model" in script
    assert script.index("    configure_geometry(model)") < script.index(
        "    link_modal_to_transient()"
    )
    assert "ModalEnvironmentTransientMSUPIC = MODAL" in script
    assert "condition.ModalEnvironmentTransientMSUPIC" in script
    assert "settings.MaximumModesToFind = int(MAXIMUM_MODES)" in script
    assert "settings.StepEndTime = Quantity(float(END_TIME_S), \"s\")" in script
    assert "settings.TimeStep = Quantity(float(TIME_STEP_S), \"s\")" in script
    assert "settings.InitialTimeStep = Quantity(float(TIME_STEP_S), \"s\")" in script
    assert "settings.MaximumTimeStep = Quantity(float(TIME_STEP_S), \"s\")" in script
    assert "settings.MinimumTimeStep = Quantity(float(TIME_STEP_S), \"s\")" in script
    assert "settings.ConstantDampingRatio = float(DAMPING_RATIO)" in script
    assert "load.DefineBy = LoadDefineBy.Components" in script
    assert "Force.%s is None" in script
    assert "inp.DiscreteValues = times" in script
    assert "out.DiscreteValues = values" in script
    assert 'Quantity(value, "N")' in script
    assert 'Quantity(value, "Pa")' in script
    assert "SolutionMethod" in script and "ModeSuperposition" in script
    assert "mesh.UseAdaptiveSizing = False" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_element_size_readback" in script
    assert "mesh_use_adaptive_sizing_readback" in script
    assert "solution.AddTotalDeformation()" in script
    assert "solution.AddEquivalentStress()" in script
    assert "CalculateTimeHistory = True" in script
    assert "model.Solve(True)" in script
    assert "solve_out_transient.txt" in script
    assert "solve_out_modal.txt" in script
    assert "MaximumOfMaximumOverTime" in script
    assert 'RES["fixed_support_scope"] = "Modal (upstream MSUP environment)"' in script
    assert 'RES["readback_status"] = "OK"' in script
    assert 'RES["readback_status"] = "FAIL"' in script
    assert 'RES["error"] = repr(exc)' in script


def test_render_pressure_setup_uses_pressure_magnitude_field() -> None:
    history = (
        TransientHistoryPoint(0.0, 0.0),
        TransientHistoryPoint(0.05, 1000.0),
        TransientHistoryPoint(0.1, 1000.0),
    )
    config = make_config(
        excitation=TransientExcitationSetup(
            type=EXCITATION_PRESSURE, face_ids=(362,), history=history
        )
    )
    script = render_transient_structural_setup(config)
    assert 'EXCITATION_TYPE = "pressure"' in script
    assert 'TRANS.AddPressure()' in script
    assert 'field = load.Magnitude' in script
    assert 'set_field_history(field, times, values)' in script
    assert "settings.ConstantDampingRatio = float(DAMPING_RATIO)" in script


def test_render_readback_is_ascii_and_contains_key_api_strings() -> None:
    script = render_transient_structural_readback()
    assert script.isascii()
    assert "@ROUND_DIR@" in script
    assert not [
        token
        for token in set(re.findall(r"@[A-Z0-9_]+@", script))
        if token != "@ROUND_DIR@"
    ]
    assert "results_after_update.json" in script
    assert "transient_state" in script
    assert "transient_solution_state" in script
    assert "modal_state" in script
    assert "modal_solution_state" in script
    assert "TotalDeformation" in script
    assert "EquivalentStress" in script
    assert "MaximumOfMaximumOverTime" in script
    assert "solve_out_transient.txt" in script
    assert "solve_out_modal.txt" in script
    assert "copy_solver_log" in script
    assert "excitation_tables_json" in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script


def test_generated_scripts_compile_as_python_source() -> None:
    compile(render_transient_structural_setup(make_config()), "<transient_structural_setup>", "exec")
    compile(render_transient_structural_readback(), "<transient_structural_readback>", "exec")


def test_normalized_force_direction_is_unit_vector() -> None:
    config = make_config(force_direction=(0.0, 2.0, 0.0))
    direction = config.normalized_force_direction()
    assert direction == pytest.approx((0.0, 1.0, 0.0))
    assert math.sqrt(sum(v * v for v in direction)) == pytest.approx(1.0)


# ---------------------------------------------------------------- resolver


def test_fixture_resolves_to_expected_setup(base_payload, inventory) -> None:
    case = make_case(base_payload)
    resolved = build_transient_structural_setup_from_case(case, inventory, element_size_mm=2.0)
    setup = resolved.setup

    assert resolved.active_body_ids == (1,)
    assert setup.method == "msup"
    assert setup.active_body_indices == (1,)
    assert setup.fixed_face_ids == (368,)
    assert setup.excitation.type == "force"
    assert setup.excitation.face_ids == (362,)
    assert [p.time_s for p in setup.excitation.history] == [0.0, 0.05, 0.1]
    assert [p.value for p in setup.excitation.history] == [0.0, 100.0, 100.0]
    assert setup.end_time_s == 0.1
    assert setup.time_step_s == 0.01
    assert setup.damping_ratio == 0.02
    assert setup.element_size_mm == 2.0
    assert setup.maximum_modes == 6
    assert setup.force_direction == (0.0, 1.0, 0.0)
    assert setup.result_prefix == "tr_cantilever_static"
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
    assert "msup" in joined and "ConstantDampingRatio=0.02" in joined
    assert "全局 +Y" in joined and "direct 不可用" in joined


def test_resolved_to_dict_is_json_serializable(base_payload, inventory) -> None:
    resolved = build_transient_structural_setup_from_case(
        make_case(base_payload), inventory, element_size_mm=2.0
    )
    restored = json.loads(json.dumps(resolved.to_dict(), sort_keys=True))
    assert restored["setup"]["method"] == "msup"
    assert restored["setup"]["excitation"]["history"][1] == {"time_s": 0.05, "value": 100.0}
    assert restored["setup"]["material"]["label"] == "AL-LIKE-E70"
    assert restored["audits"][1]["resolved_ids"] == [368]


def test_resolver_json_prefix_and_custom_prefix(base_payload, inventory) -> None:
    case = make_case(base_payload)
    resolved = build_transient_structural_setup_from_case(
        case, inventory, element_size_mm=1.5, maximum_modes=8, result_prefix="custom_tr"
    )
    assert resolved.setup.result_prefix == "custom_tr"
    assert resolved.setup.maximum_modes == 8
    assert resolved.setup.element_size_mm == 1.5


def test_resolver_pressure_case(base_payload, inventory) -> None:
    payload = transient_payload()
    payload["excitation"] = {
        "type": "pressure",
        "target": "face:F_load",
        "history": [
            {"time_s": 0.0, "value": 0.0},
            {"time_s": 0.05, "value": 5000.0},
            {"time_s": 0.1, "value": 5000.0},
        ],
    }
    resolved = build_transient_structural_setup_from_case(
        make_case(base_payload, transient=payload), inventory, element_size_mm=2.0
    )
    assert resolved.setup.excitation.type == "pressure"
    assert resolved.setup.excitation.face_ids == (362,)
    assert "面法向正压力" in " ".join(resolved.assumptions)


def test_resolver_rejects_missing_spec(base_payload, inventory) -> None:
    payload = copy.deepcopy(base_payload)
    payload.pop("transient_structural", None)
    payload.pop("workflow", None)
    case = CaseSpec.model_validate(payload)
    with pytest.raises(MissingTransientStructuralSpec):
        build_transient_structural_setup_from_case(case, inventory, element_size_mm=2.0)


def test_resolver_rejects_direct_and_missing_damping(base_payload, inventory) -> None:
    payload = transient_payload(method="direct", damping_ratio=None)
    case = make_case(base_payload, transient=payload)
    with pytest.raises(UnsupportedTransientScope, match="只读"):
        build_transient_structural_setup_from_case(case, inventory, element_size_mm=2.0)

    good = make_case(base_payload)
    bad = good.model_copy(
        update={
            "transient_structural": good.transient_structural.model_copy(
                update={"damping_ratio": None}
            )
        }
    )
    with pytest.raises(UnsupportedTransientScope, match="需要显式 damping_ratio"):
        build_transient_structural_setup_from_case(bad, inventory, element_size_mm=2.0)


@pytest.mark.parametrize("field, value", [
    ("loads", [{"type": "force", "target": "face:F_load", "vector_N": [0.0, 100.0, 0.0]}]),
    ("gravity", {"direction": [0.0, -1.0, 0.0]}),
    ("bolts", [{"id": "b1", "position_mm": [0.0, 0.0, 0.0]}]),
    ("thermal", {"sources": [{"target": "body:beam", "power_W": 1.0}]}),
    ("requested_metrics", ["max_total_deformation"]),
])
def test_resolver_rejects_unsupported_top_level_fields(
    base_payload, inventory, field, value
) -> None:
    case = make_case(base_payload, **{field: value})
    needle = "requested_metrics" if field == "requested_metrics" else field
    with pytest.raises(UnsupportedTransientScope, match=needle):
        build_transient_structural_setup_from_case(case, inventory, element_size_mm=2.0)


def test_resolver_rejects_other_analysis_sections(base_payload, inventory) -> None:
    case = make_case(base_payload)
    for update, needle in (
        ({"shock": {"kind": "srs"}}, "shock"),
        ({"coupling": "thermal_structural_one_way"}, "coupling"),
        ({"random_vibration": {}}, "random_vibration"),
        ({"fatigue": {}}, "fatigue"),
        ({"topology_optimization": {}}, "topology_optimization"),
    ):
        bad = case.model_copy(update=update)
        with pytest.raises(UnsupportedTransientScope, match=needle):
            build_transient_structural_setup_from_case(bad, inventory, element_size_mm=2.0)
    workflow_case = make_case(
        base_payload,
        workflow=[
            {"id": "tr", "kind": "transient_structural"},
            {"id": "m", "kind": "modal", "depends_on": ["tr"]},
        ],
    )
    with pytest.raises(UnsupportedTransientScope, match="workflow"):
        build_transient_structural_setup_from_case(workflow_case, inventory, element_size_mm=2.0)


def test_resolver_requires_single_explicit_material(base_payload, inventory) -> None:
    payload = copy.deepcopy(base_payload)
    payload["materials"] = [
        {"target": "body:beam", "grade": "AL-LIKE-E70"},
    ]
    case = make_case(payload)
    with pytest.raises(MissingTransientMaterialProperties):
        build_transient_structural_setup_from_case(case, inventory, element_size_mm=2.0)

    multi = copy.deepcopy(base_payload)
    multi["materials"] = [
        {"target": "body:beam", "grade": "A", "properties": PROPS},
        {"target": "body:beam", "grade": "B", "properties": PROPS},
    ]
    with pytest.raises(UnsupportedTransientScope, match="单材料"):
        build_transient_structural_setup_from_case(
            make_case(multi), inventory, element_size_mm=2.0
        )

    extra_prop = copy.deepcopy(base_payload)
    extra_prop["materials"] = [
        {
            "target": "body:beam",
            "grade": "A",
            "properties": {**PROPS, "yield_strength_Pa": 1.0e8},
        }
    ]
    with pytest.raises(UnsupportedTransientScope, match="yield_strength_Pa"):
        build_transient_structural_setup_from_case(
            make_case(extra_prop), inventory, element_size_mm=2.0
        )


def test_resolver_requires_single_active_body(base_payload, inventory) -> None:
    payload = copy.deepcopy(base_payload)
    payload["selection_rules"]["body:beam"] = {"mode": "body_ids", "ids": [0, 1]}
    case = make_case(payload)
    with pytest.raises(UnsupportedTransientScope, match="单个活动体"):
        build_transient_structural_setup_from_case(case, inventory, element_size_mm=2.0)


def test_resolver_rejects_multiple_or_nonfixed_supports(base_payload, inventory) -> None:
    payload = copy.deepcopy(base_payload)
    payload["supports"] = [
        {"type": "fixed", "target": "face:F_fixed"},
        {"type": "fixed", "target": "face:F_load"},
    ]
    with pytest.raises(UnsupportedTransientScope, match="单个 fixed support"):
        build_transient_structural_setup_from_case(
            make_case(payload), inventory, element_size_mm=2.0
        )
    valid = make_case(base_payload)
    bad = valid.model_copy(
        update={
            "supports": [valid.supports[0].model_copy(update={"type": "spring"})]
        }
    )
    with pytest.raises(UnsupportedTransientScope, match="support type"):
        build_transient_structural_setup_from_case(bad, inventory, element_size_mm=2.0)


def test_resolver_rejects_foreign_body_faces(base_payload, inventory) -> None:
    payload = copy.deepcopy(base_payload)
    payload["selection_rules"]["face:F_fixed"] = {"mode": "face_ids", "ids": [26]}
    with pytest.raises(UnsupportedTransientScope, match="不属于活动体"):
        build_transient_structural_setup_from_case(
            make_case(payload), inventory, element_size_mm=2.0
        )

    payload = copy.deepcopy(base_payload)
    payload["selection_rules"]["face:F_load"] = {"mode": "face_ids", "ids": [27]}
    with pytest.raises(UnsupportedTransientScope, match="不属于活动体"):
        build_transient_structural_setup_from_case(
            make_case(payload), inventory, element_size_mm=2.0
        )


def test_resolver_rejects_missing_or_empty_face_selection(base_payload, inventory) -> None:
    payload = copy.deepcopy(base_payload)
    payload["selection_rules"]["face:F_load"] = {"mode": "face_ids", "ids": [999999]}
    with pytest.raises(SelectionResolutionError):
        build_transient_structural_setup_from_case(
            make_case(payload), inventory, element_size_mm=2.0
        )
    payload = copy.deepcopy(base_payload)
    payload["selection_rules"].pop("face:F_fixed")
    with pytest.raises(MissingSelectionRule):
        build_transient_structural_setup_from_case(
            make_case(payload), inventory, element_size_mm=2.0
        )


def test_resolver_rejects_invalid_history_after_model_copy(base_payload, inventory) -> None:
    case = make_case(base_payload)
    spec = case.transient_structural
    bad_history = [
        spec.excitation.history[0].model_copy(update={"time_s": 0.001}),
        spec.excitation.history[1],
    ]
    bad_spec = spec.model_copy(
        update={"excitation": spec.excitation.model_copy(update={"history": bad_history})}
    )
    with pytest.raises(InvalidTransientHistory, match="从 time_s=0 开始"):
        build_transient_structural_setup_from_case(
            case.model_copy(update={"transient_structural": bad_spec}),
            inventory,
            element_size_mm=2.0,
        )

    non_increasing = [
        spec.excitation.history[0],
        spec.excitation.history[1].model_copy(update={"time_s": 0.0}),
    ]
    bad_spec = spec.model_copy(
        update={
            "excitation": spec.excitation.model_copy(update={"history": non_increasing})
        }
    )
    with pytest.raises(InvalidTransientHistory, match="严格递增"):
        build_transient_structural_setup_from_case(
            case.model_copy(update={"transient_structural": bad_spec}),
            inventory,
            element_size_mm=2.0,
        )

    bad_spec = spec.model_copy(
        update={
            "excitation": spec.excitation.model_copy(
                update={
                    "type": "pressure",
                    "history": [
                        spec.excitation.history[0],
                        spec.excitation.history[1].model_copy(update={"value": -1.0}),
                    ],
                }
            )
        }
    )
    with pytest.raises(InvalidTransientHistory, match="不能为负"):
        build_transient_structural_setup_from_case(
            case.model_copy(update={"transient_structural": bad_spec}),
            inventory,
            element_size_mm=2.0,
        )


def test_resolver_rejects_invalid_element_size_and_modes(base_payload, inventory) -> None:
    case = make_case(base_payload)
    for kwargs, match in (
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"element_size_mm": float("nan")}, "element_size_mm"),
        ({"element_size_mm": True}, "element_size_mm"),
        ({"maximum_modes": 0}, "maximum_modes"),
        ({"maximum_modes": 2.5}, "maximum_modes"),
    ):
        call_kwargs = {"element_size_mm": 2.0}
        call_kwargs.update(kwargs)
        with pytest.raises(InvalidTransientHistory, match=match):
            build_transient_structural_setup_from_case(case, inventory, **call_kwargs)
