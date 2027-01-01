"""B-01 TrustState contract, fatal adoption matrix and material grading tests."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Mapping

import pytest

from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    CaseSpec,
    ContactSpec,
    MaterialSpec,
    StructuralProperties,
    WorkflowStep,
)
from cae_auto.planning.thermal_resolver import (
    UnsupportedThermalScope,
    build_thermal_setup_from_case,
)
from cae_auto.planning.transient_thermal_resolver import (
    build_transient_thermal_setup_from_case,
)
from cae_auto.trust_state import (
    FATAL_FLAGS,
    SCHEMA_VERSION,
    build_trust_state,
    evaluate_trust_state,
    validate_adoption,
    validate_trust_state_payload,
)

ROOT = Path(__file__).resolve().parents[2]
SCHEMA_PATH = ROOT / "schemas" / "trust_state.schema.json"
FIXTURES_DIR = ROOT / "schemas" / "fixtures"
THERMAL_DIR = ROOT / "cases" / "_benchmarks" / "thermal_case"


def _check_schema(instance: Any, schema: Mapping[str, Any], root: Mapping[str, Any], path: str = "$") -> None:
    """Minimal Draft 2020-12 validator for the subset used by trust_state schema."""
    if "$ref" in schema:
        ref = schema["$ref"]
        assert ref.startswith("#/$defs/"), ref
        _check_schema(instance, root["$defs"][ref.rsplit("/", 1)[-1]], root, path)
        return
    if "const" in schema:
        assert instance == schema["const"], f"{path}: const {schema['const']!r} != {instance!r}"
    if "enum" in schema:
        assert instance in schema["enum"], f"{path}: {instance!r} not in {schema['enum']!r}"
    expected_type = schema.get("type")
    if expected_type == "object":
        assert isinstance(instance, Mapping), f"{path}: not object"
        required = schema.get("required", [])
        for key in required:
            assert key in instance, f"{path}: missing {key}"
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = sorted(set(instance) - set(properties))
            assert not extra, f"{path}: unexpected keys {extra}"
        for key, subschema in properties.items():
            if key in instance:
                _check_schema(instance[key], subschema, root, f"{path}.{key}")
    elif expected_type == "array":
        assert isinstance(instance, list), f"{path}: not array"
        if schema.get("uniqueItems"):
            assert len(instance) == len(set(map(str, instance))), f"{path}: not unique"
        if "items" in schema:
            for index, item in enumerate(instance):
                _check_schema(item, schema["items"], root, f"{path}[{index}]")
    elif expected_type == "string":
        assert isinstance(instance, str), f"{path}: not string"
        if "minLength" in schema:
            assert len(instance) >= schema["minLength"], f"{path}: too short"
    elif expected_type == "boolean":
        assert isinstance(instance, bool), f"{path}: not bool"


def _schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def test_trust_state_schema_is_valid_and_fixtures_conform() -> None:
    schema = _schema()
    assert schema["title"] == "TrustState"
    assert schema["properties"]["schema_version"]["const"] == SCHEMA_VERSION
    fixtures = sorted(FIXTURES_DIR.glob("trust_state_*.json"))
    assert len(fixtures) >= 4
    seen_adoption = set()
    for path in fixtures:
        payload = json.loads(path.read_text(encoding="utf-8"))
        _check_schema(payload, schema, schema)
        assert validate_trust_state_payload(payload) == []
        seen_adoption.add(payload["adoption_eligibility"])
    assert {"reject", "limited"} <= seen_adoption


def test_evaluate_good_state_is_formal() -> None:
    state = evaluate_trust_state(
        execution="succeeded",
        numerical="verified",
        mesh="passed",
        convergence="passed",
        acceptance_basis="provided",
        geometry_gate="passed",
        contact_state="verified",
        material_state="verified",
    )
    assert validate_trust_state_payload(state) == []
    assert state["adoption_eligibility"] == "formal"
    assert state["fatal_flags"] == []
    assert state["unresolved_flags"] == []
    payload = {
        "decision": "accepted_for_engineering",
        "reason": "all checks pass",
        "scope": "test scope",
        "operator": "tester",
        "reviewer": "reviewer-a",
    }
    assert validate_adoption(payload, unresolved_flags=[], trust_state=state) == []
    without_reviewer = {**payload, "reviewer": None}
    assert any(
        "reviewer" in item
        for item in validate_adoption(without_reviewer, unresolved_flags=[], trust_state=state)
    )
    without_operator = {**payload, "operator": ""}
    assert any(
        "operator" in item
        for item in validate_adoption(without_operator, unresolved_flags=[], trust_state=state)
    )


@pytest.mark.parametrize(
    ("kwargs", "fatal"),
    [
        ({"execution": "failed"}, "solver_execution_failed"),
        ({"extra_flags": ["manifest_not_verified"]}, "manifest_not_verified"),
        ({"extra_flags": ["transport_not_ok"]}, "transport_not_ok"),
        ({"numerical": "mismatch"}, "readback_mismatch"),
        ({"numerical": "unavailable"}, "readback_unavailable"),
        ({"extra_flags": ["solution_not_solved"]}, "solution_not_solved"),
        ({"mesh": "failed"}, "mesh_quality_failed"),
        ({"convergence": "failed"}, "convergence_failed"),
        (
            {
                "engineering_checks": [
                    {
                        "check_id": "static.reaction_balance",
                        "status": "fail",
                        "inputs": [],
                        "observed": {},
                        "threshold": {},
                        "evidence": [],
                        "message": "unbalanced",
                        "blocks_adoption": True,
                    }
                ]
            },
            "engineering_check_failed",
        ),
        ({"contact_state": "unconfirmed"}, "unsupported_or_unconfirmed_contact"),
        ({"material_state": "invalid"}, "material_input_invalid"),
        ({"geometry_gate": "stale"}, "geometry_gate_stale"),
        ({"geometry_gate": "failed"}, "geometry_gate_failed"),
    ],
)
def test_every_fatal_state_only_allows_rejected(kwargs: dict[str, Any], fatal: str) -> None:
    base = dict(
        execution="succeeded",
        numerical="verified",
        mesh="passed",
        convergence="passed",
        acceptance_basis="provided",
        geometry_gate="passed",
        contact_state="verified",
        material_state="verified",
    )
    base.update(kwargs)
    state = evaluate_trust_state(**base)
    assert fatal in state["fatal_flags"]
    assert state["adoption_eligibility"] == "reject"
    assert set(state["fatal_flags"]) <= set(FATAL_FLAGS)
    for decision in ("accepted_for_engineering", "accepted_with_limitations"):
        errors = validate_adoption(
            {
                "decision": decision,
                "reason": "try to accept",
                "scope": "some scope",
                "operator": "tester",
                "reviewer": "reviewer-a",
                "standalone_confirmed": True,
            },
            unresolved_flags=state["unresolved_flags"],
            trust_state=state,
        )
        assert errors, (decision, state["fatal_flags"])
    ok = validate_adoption(
        {
            "decision": "rejected",
            "reason": "fatal exists",
            "scope": None,
            "operator": "tester",
        },
        unresolved_flags=state["unresolved_flags"],
        trust_state=state,
    )
    assert ok == []


@pytest.mark.parametrize(
    ("kwargs", "blocker"),
    [
        ({"numerical": "partial_unverified"}, "readback_unverified"),
        ({"mesh": "unverified"}, "mesh_quality_unverified"),
        ({"mesh": "not_enabled"}, "mesh_quality_unverified"),
        ({"convergence": "unlinked"}, "convergence_unlinked"),
        ({"convergence": "unverified"}, "convergence_unlinked"),
        ({"acceptance_basis": "missing"}, "acceptance_basis_missing"),
        ({"geometry_gate": "standalone"}, "standalone_geometry"),
        ({"material_state": "unverified"}, "material_unverified"),
        ({"material_state": "model_default_confirmed"}, "grade_unapplied"),
    ],
)
def test_nonfatal_blockers_limit_formal_adoption(kwargs: dict[str, Any], blocker: str) -> None:
    base = dict(
        execution="succeeded",
        numerical="verified",
        mesh="passed",
        convergence="passed",
        acceptance_basis="provided",
        geometry_gate="passed",
        contact_state="not_applicable",
        material_state="verified",
    )
    base.update(kwargs)
    state = evaluate_trust_state(**base)
    assert state["fatal_flags"] == []
    assert blocker in state["unresolved_flags"]
    assert state["adoption_eligibility"] == "limited"
    formal = validate_adoption(
        {
            "decision": "accepted_for_engineering",
            "reason": "try formal",
            "scope": "scope",
            "operator": "tester",
            "reviewer": "reviewer-a",
        },
        unresolved_flags=state["unresolved_flags"],
        trust_state=state,
    )
    assert formal
    limited_payload = {
        "decision": "accepted_with_limitations",
        "reason": "limitation recorded",
        "scope": "limited scope",
        "operator": "tester",
    }
    if kwargs.get("geometry_gate") == "standalone":
        assert validate_adoption(
            limited_payload,
            unresolved_flags=state["unresolved_flags"],
            trust_state=state,
        )
        assert validate_adoption(
            {**limited_payload, "standalone_confirmed": True},
            unresolved_flags=state["unresolved_flags"],
            trust_state=state,
        ) == []
    else:
        assert validate_adoption(
            limited_payload,
            unresolved_flags=state["unresolved_flags"],
            trust_state=state,
        ) == []
        assert validate_adoption(
            {**limited_payload, "scope": "  "},
            unresolved_flags=state["unresolved_flags"],
            trust_state=state,
        )


def test_not_started_execution_is_exploratory_only() -> None:
    state = evaluate_trust_state(
        execution="not_started",
        numerical="unavailable",
        mesh="not_applicable",
        convergence="not_required",
        acceptance_basis="missing",
        geometry_gate="not_applicable",
        contact_state="not_applicable",
        material_state="not_applicable",
    )
    # unavailable readback is fatal; check exploratory separately with a clean state
    state = evaluate_trust_state(
        execution="not_started",
        numerical="verified",
        mesh="passed",
        convergence="passed",
        acceptance_basis="provided",
        geometry_gate="passed",
        contact_state="verified",
        material_state="verified",
    )
    assert state["adoption_eligibility"] == "exploratory"
    errors = validate_adoption(
        {
            "decision": "accepted_with_limitations",
            "reason": "try",
            "scope": "scope",
            "operator": "tester",
            "standalone_confirmed": True,
        },
        unresolved_flags=state["unresolved_flags"],
        trust_state=state,
    )
    assert errors


def test_solver_execution_failed_with_scope_cannot_be_limited() -> None:
    state = evaluate_trust_state(
        execution="failed",
        numerical="unavailable",
        mesh="not_applicable",
        convergence="not_required",
        acceptance_basis="provided",
        geometry_gate="passed",
        contact_state="not_applicable",
        material_state="verified",
    )
    errors = validate_adoption(
        {
            "decision": "accepted_with_limitations",
            "reason": "try limited",
            "scope": "some scope",
            "operator": "tester",
            "standalone_confirmed": True,
        },
        unresolved_flags=state["unresolved_flags"],
        trust_state=state,
    )
    assert any("rejected" in item for item in errors)


def test_engineering_check_fail_with_scope_cannot_be_limited() -> None:
    check = {
        "check_id": "static.reaction_balance",
        "status": "fail",
        "inputs": ["metrics.reaction_total_N"],
        "observed": {"relative_deviation": 0.5},
        "threshold": {"relative_tolerance": 0.01},
        "evidence": ["pipeline_result.json"],
        "message": "反力不平衡",
        "blocks_adoption": True,
    }
    state = evaluate_trust_state(
        execution="succeeded",
        numerical="verified",
        mesh="passed",
        convergence="passed",
        acceptance_basis="provided",
        engineering_checks=[check],
        geometry_gate="passed",
        contact_state="not_applicable",
        material_state="verified",
    )
    errors = validate_adoption(
        {
            "decision": "accepted_with_limitations",
            "reason": "try limited",
            "scope": "some scope",
            "operator": "tester",
            "standalone_confirmed": True,
        },
        unresolved_flags=state["unresolved_flags"],
        trust_state=state,
    )
    assert any("rejected" in item for item in errors)


def test_engineering_check_reasons_declare_sanity_check_not_validation() -> None:
    """V&V wording (research review §2): engineering checks are sanity checks,
    never V&V validation — the reasons must carry that scope statement for the
    fatal reason and for every per-check warn/unverified flag."""

    def _check(check_id: str, status: str) -> dict[str, Any]:
        return {
            "check_id": check_id,
            "status": status,
            "inputs": ["case.x"],
            "observed": {},
            "threshold": {},
            "evidence": [],
            "message": "test",
            "blocks_adoption": True,
        }

    state = evaluate_trust_state(
        execution="succeeded",
        numerical="verified",
        mesh="passed",
        convergence="passed",
        acceptance_basis="provided",
        engineering_checks=[
            _check("static.reaction_balance", "fail"),
            _check("modal.mass_participation", "warn"),
            _check("transient.resolution", "unverified"),
        ],
        geometry_gate="passed",
        contact_state="not_applicable",
        material_state="verified",
    )
    assert "engineering_check_failed" in state["fatal_flags"]
    assert "engineering_check_failed:static.reaction_balance" in state["unresolved_flags"]
    assert "engineering_check_warn:modal.mass_participation" in state["unresolved_flags"]
    assert "engineering_check_unverified:transient.resolution" in state["unresolved_flags"]
    declared = [r for r in state["reasons"] if "不构成 V&V validation" in r]
    assert len(declared) >= 3, state["reasons"]
    for reason in declared:
        assert "合理性检查" in reason
        assert "sanity check" in reason
    # The fatal reason itself must not read like a validation statement.
    assert any(
        "工程合理性检查（sanity check，不构成 V&V validation）失败且阻断采用" == r
        for r in state["reasons"]
    )


# ---- material grading (B-01 acceptance) ----

@pytest.fixture(scope="module")
def thermal_base() -> CaseSpec:
    return load_case_file(THERMAL_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def thermal_inventory() -> dict[str, Any]:
    return json.loads(
        (THERMAL_DIR / "observed_inventory.json").read_text(encoding="utf-8")
    )


def _with_material(case: CaseSpec, material: MaterialSpec) -> CaseSpec:
    return case.model_copy(update={"materials": [material]})


def test_thermal_model_default_confirmed_path_runs_and_marks_unverified(
    thermal_base: CaseSpec, thermal_inventory: dict[str, Any]
) -> None:
    case = _with_material(
        thermal_base, MaterialSpec(target="body:beam", grade="MODEL_DEFAULT")
    )
    with pytest.raises(UnsupportedThermalScope, match="allow_model_default_material"):
        build_thermal_setup_from_case(case, thermal_inventory, element_size_mm=2.0)
    resolved = build_thermal_setup_from_case(
        case, thermal_inventory, element_size_mm=2.0, allow_model_default_material=True
    )
    assert any("grade_unapplied" in item for item in resolved.assumptions)
    state = build_trust_state(
        case_snapshot=case.model_dump(mode="json"),
        outcome={
            "status": "succeeded",
            "transport_ok": True,
            "manifest_verified": True,
            "metrics": {},
            "assumptions": list(resolved.assumptions),
            "warnings": [],
            "error": None,
        },
        mesh_quality={"status": "pass", "enabled": True},
        readback_summary={"status": "complete_verified", "mismatches": []},
        convergence_summary={"linked": False, "status": "not_linked"},
        geometry_gate="passed",
    )
    assert state["material_state"] == "model_default_confirmed"
    assert "grade_unapplied" in state["unresolved_flags"]
    assert state["adoption_eligibility"] == "limited"
    assert "material_input_invalid" not in state["fatal_flags"]


def test_thermal_valid_library_grade_runs(
    thermal_base: CaseSpec, thermal_inventory: dict[str, Any]
) -> None:
    case = _with_material(
        thermal_base, MaterialSpec(target="body:beam", grade="6061-T651")
    )
    resolved = build_thermal_setup_from_case(case, thermal_inventory, element_size_mm=2.0)
    assert resolved.thermal_property_override is not None
    state = build_trust_state(
        case_snapshot=case.model_dump(mode="json"),
        outcome={"status": "succeeded", "transport_ok": True, "manifest_verified": True},
        mesh_quality={"status": "pass", "enabled": True},
        readback_summary={"status": "complete_verified", "mismatches": []},
        convergence_summary={"linked": False, "status": "not_linked"},
        geometry_gate="passed",
    )
    assert state["material_state"] == "verified"
    assert state["fatal_flags"] == []


def test_thermal_typo_grade_blocks_even_with_model_default_flag(
    thermal_base: CaseSpec, thermal_inventory: dict[str, Any]
) -> None:
    case = _with_material(
        thermal_base, MaterialSpec(target="body:beam", grade="6061-T65I")
    )
    for allow in (False, True):
        with pytest.raises(UnsupportedThermalScope, match="unknown_material_grade"):
            build_thermal_setup_from_case(
                case,
                thermal_inventory,
                element_size_mm=2.0,
                allow_model_default_material=allow,
            )
    state = build_trust_state(
        case_snapshot=case.model_dump(mode="json"),
        outcome={"status": "failed", "transport_ok": False, "manifest_verified": False},
        mesh_quality=None,
        readback_summary=None,
        convergence_summary=None,
        geometry_gate="standalone",
        extra_flags=["unknown_material_grade"],
    )
    assert "material_input_invalid" in state["fatal_flags"]
    assert state["adoption_eligibility"] == "reject"


def test_transient_thermal_default_and_typo_grades(
    thermal_base: CaseSpec, thermal_inventory: dict[str, Any]
) -> None:
    payload = thermal_base.model_dump(mode="python")
    payload["transient_thermal"] = {
        "end_time_s": 10.0,
        "time_step_s": 1.0,
        "initial_temperature_C": 25.0,
    }
    payload["materials"] = [{"target": "body:beam", "grade": "MODEL_DEFAULT"}]
    case = CaseSpec.model_validate(payload)
    with pytest.raises(ValueError, match="allow_model_default_material"):
        build_transient_thermal_setup_from_case(
            case, thermal_inventory, element_size_mm=2.0
        )
    resolved = build_transient_thermal_setup_from_case(
        case, thermal_inventory, element_size_mm=2.0, allow_model_default_material=True
    )
    assert resolved.setup is not None
    payload["materials"] = [{"target": "body:beam", "grade": "Q355X"}]
    typo_case = CaseSpec.model_validate(payload)
    with pytest.raises(ValueError, match="unknown_material_grade"):
        build_transient_thermal_setup_from_case(
            typo_case,
            thermal_inventory,
            element_size_mm=2.0,
            allow_model_default_material=True,
        )


# ---- contact policy contract ----

def test_contact_policy_unimplemented_types_rejected() -> None:
    from cae_auto.pipeline import UnsupportedPipelineCase, classify_case

    base = load_case_file(
        ROOT / "cases" / "_benchmarks" / "two_bar_multimaterial" / "case.yaml"
    ).case
    for policy in ("frictionless", "frictional"):
        case = base.model_copy(update={"contacts": ContactSpec(policy=policy)})
        with pytest.raises(UnsupportedPipelineCase, match="尚未实现"):
            classify_case(case)
    allowed = base.model_copy(update={"contacts": ContactSpec(policy="user_review_required")})
    assert classify_case(allowed) == "static_multimaterial"


def test_multi_body_contact_state_fatal_and_bolt_readback_verified() -> None:
    snapshot = {
        "materials": [
            {"target": "body:a", "properties": {"youngs_modulus_Pa": 1e9}},
            {"target": "body:b", "properties": {"youngs_modulus_Pa": 1e9}},
        ],
        "selection_rules": {
            "body:a": {"mode": "body_ids", "ids": [0]},
            "body:b": {"mode": "body_ids", "ids": [1]},
        },
    }
    state = evaluate_trust_state(
        execution="succeeded",
        numerical="verified",
        mesh="passed",
        convergence="not_required",
        acceptance_basis="provided",
        geometry_gate="passed",
        contact_state=build_trust_state(
            case_snapshot=snapshot,
            outcome={"status": "succeeded", "transport_ok": True, "manifest_verified": True},
            mesh_quality={"status": "pass", "enabled": True},
            readback_summary={"status": "complete_verified", "mismatches": []},
            convergence_summary={"linked": False, "status": "not_linked"},
            geometry_gate="passed",
        )["contact_state"],
        material_state="verified",
    )
    assert state["contact_state"] == "unconfirmed"
    assert "unsupported_or_unconfirmed_contact" in state["fatal_flags"]
    assert state["adoption_eligibility"] == "reject"

    bolt_snapshot = {
        "materials": [{"target": "body:a", "properties": {"youngs_modulus_Pa": 1e9}}],
        "bolts": [{"id": "B1"}],
        "selection_rules": {"body:a": {"mode": "body_ids", "ids": [0]}},
    }
    bolted = build_trust_state(
        case_snapshot=bolt_snapshot,
        outcome={"status": "succeeded", "transport_ok": True, "manifest_verified": True},
        mesh_quality={"status": "pass", "enabled": True},
        readback_summary={"status": "complete_verified", "mismatches": []},
        convergence_summary={"linked": False, "status": "not_linked"},
        geometry_gate="passed",
        after={
            "beams": [{"name": "B1", "suppressed": "False"}],
            "bolt_interface_contacts": [{"name": "C1", "suppressed": "True"}],
        },
    )
    assert bolted["contact_state"] == "verified"

def test_transient_chain_model_default_and_typo_grades(
    thermal_base: CaseSpec, thermal_inventory: dict[str, Any]
) -> None:
    from cae_auto.planning.thermal_transient_chain_resolver import (
        build_thermal_transient_chain_setup_from_case,
    )

    payload = thermal_base.model_dump(mode="python")
    payload["materials"] = [{"target": "body:beam", "grade": "MODEL_DEFAULT"}]
    payload["transient_thermal"] = {"end_time_s": 10.0, "time_step_s": 1.0}
    payload["workflow"] = [
        {"id": "steady", "kind": "steady_thermal"},
        {"id": "transient", "kind": "transient_thermal", "depends_on": ["steady"]},
    ]
    case = CaseSpec.model_validate(payload)
    with pytest.raises(ValueError, match="allow_model_default_material"):
        build_thermal_transient_chain_setup_from_case(
            case, thermal_inventory, element_size_mm=2.0
        )
    resolved = build_thermal_transient_chain_setup_from_case(
        case, thermal_inventory, element_size_mm=2.0, allow_model_default_material=True
    )
    assert resolved.setup is not None
    assert any("grade_unapplied" in item for item in resolved.assumptions)

    payload["materials"] = [{"target": "body:beam", "grade": "Q355X"}]
    typo_case = CaseSpec.model_validate(payload)
    with pytest.raises(ValueError, match="unknown_material_grade"):
        build_thermal_transient_chain_setup_from_case(
            typo_case,
            thermal_inventory,
            element_size_mm=2.0,
            allow_model_default_material=True,
        )



def test_bonded_contact_readback_requires_unsuppressed_contacts() -> None:
    """bonded policy: verified needs ACTIVE contacts; all-suppressed must stay unconfirmed.

    static_readback.record_contacts counts unsuppressed_count as contacts with
    suppressed != "True" (i.e. active).  A bonded multi-body model is only
    connected when at least one bonded contact is active; an all-suppressed
    set means a disconnected model and must never read as verified.
    """
    from cae_auto.trust_state import infer_contact_state

    snapshot = {
        "materials": [
            {"target": "body:a", "properties": {"youngs_modulus_Pa": 1e9}},
            {"target": "body:b", "properties": {"youngs_modulus_Pa": 1e9}},
        ],
        "contacts": {"policy": "bonded"},
    }
    verified = infer_contact_state(
        snapshot, after={"contact_summary": {"count": 2, "unsuppressed_count": 2}}
    )
    assert verified == "verified"
    suppressed = infer_contact_state(
        snapshot, after={"contact_summary": {"count": 2, "unsuppressed_count": 0}}
    )
    assert suppressed == "unconfirmed"
    missing_summary = infer_contact_state(snapshot, after={})
    assert missing_summary == "unconfirmed"
