"""B-03 study binding, geometry gate and two-stage geometry protection tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from cae_auto._utils import sha256_file
from cae_auto.contract import load_case_file
from cae_auto.geometry_guard import (
    check_removed_features_against_protection,
    derive_protected_regions,
    evaluate_study_geometry_review,
)
from cae_auto.pipeline import preview_case, run_case
from cae_auto.study_binding import evaluate_study_binding, standalone_binding

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"
STATIC_CASE = BENCH / "cantilever_static" / "case.yaml"
STATIC_INV = STATIC_CASE.parent / "observed_inventory.json"
THERMAL_CASE = BENCH / "thermal_case" / "case.yaml"
THERMAL_INV = THERMAL_CASE.parent / "observed_inventory.json"


def _static_hashes() -> tuple[Path, str, str, str]:
    bundle = load_case_file(STATIC_CASE)
    model_sha = sha256_file(bundle.model_path)
    inv_sha = sha256_file(STATIC_INV)
    case_sha = sha256_file(STATIC_CASE)
    return bundle.model_path, model_sha, inv_sha, case_sha


def _write_study(
    study_dir: Path,
    *,
    model_sha: str,
    inv_sha: str,
    case_sha: str,
    gate: dict[str, Any] | None = None,
    optimization_result: dict[str, Any] | None = None,
) -> None:
    study_dir.mkdir(parents=True, exist_ok=True)
    geometry_gate = gate if gate is not None else {"decision": "skip"}
    if optimization_result is not None:
        geometry_gate = dict(geometry_gate)
        geometry_gate["optimization_result"] = optimization_result
    (study_dir / "study.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "study_id": "study_b03",
                "geometry_gate": geometry_gate,
                "model": {"final": {"sha256": model_sha}},
                "inventory": {"sha256": inv_sha, "model_sha256": model_sha},
                "case": {"sha256": case_sha, "confirmed_sha256": case_sha},
            }
        ),
        encoding="utf-8",
    )


def test_study_binding_passed_stale_and_failed(tmp_path: Path) -> None:
    model_path, model_sha, inv_sha, case_sha = _static_hashes()
    study = tmp_path / "study_ok"
    _write_study(study, model_sha=model_sha, inv_sha=inv_sha, case_sha=case_sha)
    binding = evaluate_study_binding(
        study,
        model_path=model_path,
        inventory_path=STATIC_INV,
        case_path=STATIC_CASE,
        model_sha256=model_sha,
        inventory_sha256=inv_sha,
        case_sha256=case_sha,
    )
    assert binding["mode"] == "study"
    assert binding["geometry_gate"] == "passed"
    assert binding["case_baseline"] == "confirmed"
    assert binding["bypass_reason"] is None
    assert binding["hashes"]["model_sha256"] == model_sha

    # case draft is allowed with a warning
    draft = evaluate_study_binding(
        study,
        model_path=model_path,
        inventory_path=STATIC_INV,
        case_path=STATIC_CASE,
        model_sha256=model_sha,
        inventory_sha256=inv_sha,
        case_sha256="f" * 64,
    )
    assert draft["case_baseline"] == "draft"
    assert any("case_changed" in item for item in draft["warnings"])

    # replaced model / tampered inventory -> stale
    with pytest.raises(ValueError, match="geometry_gate_stale"):
        evaluate_study_binding(
            study,
            model_path=model_path,
            inventory_path=STATIC_INV,
            case_path=STATIC_CASE,
            model_sha256="e" * 64,
            inventory_sha256=inv_sha,
            case_sha256=case_sha,
        )
    with pytest.raises(ValueError, match="geometry_gate_stale"):
        evaluate_study_binding(
            study,
            model_path=model_path,
            inventory_path=STATIC_INV,
            case_path=STATIC_CASE,
            model_sha256=model_sha,
            inventory_sha256="e" * 64,
            case_sha256=case_sha,
        )

    # missing geometry gate -> failed
    bad = tmp_path / "study_bad"
    bad.mkdir()
    (bad / "study.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "study_id": "study_bad",
                "model": {"final": {"sha256": model_sha}},
                "inventory": {"sha256": inv_sha, "model_sha256": model_sha},
                "case": {"sha256": case_sha},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="geometry_gate_failed"):
        evaluate_study_binding(
            bad,
            model_path=model_path,
            inventory_path=STATIC_INV,
            case_path=STATIC_CASE,
            model_sha256=model_sha,
            inventory_sha256=inv_sha,
            case_sha256=case_sha,
        )


def test_standalone_binding_is_explicit_exploratory() -> None:
    binding = standalone_binding("model.step")
    assert binding["mode"] == "standalone"
    assert binding["geometry_gate"] == "standalone"
    assert binding["scope"] == "exploratory_only"
    assert binding["bypass_reason"]
    assert binding["warnings"]


def test_plan_and_run_case_gate_stale_model_or_inventory(tmp_path: Path) -> None:
    _model_path, model_sha, inv_sha, case_sha = _static_hashes()
    study = tmp_path / "study"
    _write_study(
        study,
        model_sha="e" * 64,
        inv_sha=inv_sha,
        case_sha=case_sha,
    )
    plan = preview_case(
        STATIC_CASE,
        inventory_path=STATIC_INV,
        study_dir=study,
    )
    assert plan["study_binding"]["geometry_gate"] == "failed"
    assert plan["next_action"] == "fix_input"
    assert any("geometry_gate_stale" in item for item in plan["blockers"])

    with pytest.raises(ValueError, match="geometry_gate_stale"):
        run_case(
            STATIC_CASE,
            run_id="b03stale",
            inventory_path=STATIC_INV,
            run_root=tmp_path / "runs",
            study_dir=study,
        )
    assert not (tmp_path / "runs" / "cantilever_static" / "b03stale").exists()

    # standalone plan shows explicit standalone binding
    standalone_plan = preview_case(STATIC_CASE, inventory_path=STATIC_INV)
    assert standalone_plan["study_binding"]["geometry_gate"] == "standalone"
    assert standalone_plan["study_binding"]["scope"] == "exploratory_only"


def test_geometry_guard_blocks_protected_intersection_and_requires_review() -> None:
    case = load_case_file(THERMAL_CASE).case
    inventory = json.loads(THERMAL_INV.read_text(encoding="utf-8"))
    protected = derive_protected_regions(case, inventory)
    assert protected["protected_body_ids"] == [0]
    assert 24 in protected["protected_face_ids"]  # face:F_sink support
    assert protected["unresolved"] == []

    removed_hit = [
        {
            "kind": "fillet",
            "solid_id": 0,
            "center": [0.0, 6.0, 6.0],
            "max_radius": 0.5,
            "face_ids": [24],
        }
    ]
    blocked = check_removed_features_against_protection(
        removed_hit, protected, inventory
    )
    assert blocked["status"] == "blocked"
    assert blocked["violations"]
    assert blocked["violations"][0]["overlap_face_ids"] == [24]

    removed_far = [
        {
            "kind": "fillet",
            "solid_id": 0,
            "center": [500.0, 500.0, 500.0],
            "max_radius": 0.5,
            "face_ids": [25],
        }
    ]
    safe = check_removed_features_against_protection(removed_far, protected, inventory)
    assert safe["status"] == "pass"

    # no protection / unresolved rules must never claim safe
    empty_case = case.model_copy(update={"selection_rules": {}})
    empty_protected = derive_protected_regions(empty_case, inventory)
    assert empty_protected["unresolved"]
    review = check_removed_features_against_protection(
        removed_far, empty_protected, inventory
    )
    assert review["status"] == "needs_review"
    assert not review["status"] == "pass"


def test_study_geometry_review_uses_optimization_result(tmp_path: Path) -> None:
    case = load_case_file(THERMAL_CASE).case
    inventory = json.loads(THERMAL_INV.read_text(encoding="utf-8"))
    model_sha = sha256_file(load_case_file(THERMAL_CASE).model_path)
    inv_sha = sha256_file(THERMAL_INV)
    case_sha = sha256_file(THERMAL_CASE)
    study = tmp_path / "study_geom"
    opt_payload = {
        "status": "succeeded",
        "summary": {
            "removed_features": [
                {"kind": "fillet", "solid_id": 0, "center": [0.0, 6.0, 6.0], "max_radius": 0.5, "face_ids": [24]}
            ]
        },
    }
    opt_file = study / "01_geometry" / "optimization_result.json"
    opt_file.parent.mkdir(parents=True)
    opt_file.write_text(json.dumps(opt_payload), encoding="utf-8")
    _write_study(
        study,
        model_sha=model_sha,
        inv_sha=inv_sha,
        case_sha=case_sha,
        gate={"decision": "optimize", "status": "succeeded"},
        optimization_result={
            "path": "01_geometry/optimization_result.json",
            "sha256": hashlib.sha256(opt_file.read_bytes()).hexdigest(),
        },
    )
    review = evaluate_study_geometry_review(study, case=case, inventory=inventory)
    assert review is not None
    assert review["status"] == "blocked"
    assert review["violations"]
