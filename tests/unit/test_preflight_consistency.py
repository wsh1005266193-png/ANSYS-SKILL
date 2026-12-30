"""B1 preflight consistency matrix (plan vs run-case)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from cae_auto import cli, pipeline
from cae_auto.pipeline import preview_case

BENCH = Path(__file__).resolve().parents[2] / "cases" / "_benchmarks"


def _copy_case(tmp_path: Path, name: str) -> Path:
    dst = tmp_path / name
    shutil.copytree(BENCH / name, dst)
    return dst / "case.yaml"


def _edit_case(case_path: Path, mutator) -> None:
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    mutator(raw)
    case_path.write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def test_thermal_cases_need_explicit_model_default_material_confirmation(tmp_path: Path) -> None:
    for name in ("thermal_case", "coupled_thermal_case"):
        case_path = _copy_case(tmp_path, name)
        by_default = preview_case(
            case_path, inventory_path=case_path.parent / "observed_inventory.json"
        )
        assert by_default["next_action"] == "confirm_required"
        assert by_default["one_shot_supported"] is False
        assert "allow_model_default_material" in by_default["required_confirmations"]
        assert by_default["recommended_command"] is not None
        assert "allow-model-default-material" in by_default["recommended_command"]

        confirmed = preview_case(
            case_path,
            inventory_path=case_path.parent / "observed_inventory.json",
            allow_model_default_material=True,
        )
        assert confirmed["next_action"] == "run_once"
        assert confirmed["one_shot_supported"] is True
        assert confirmed["blockers"] == []


def test_static_invalid_face_and_unknown_grade_are_fix_input(tmp_path: Path, monkeypatch) -> None:
    case_path = _copy_case(tmp_path, "cantilever_static")
    _edit_case(
        case_path,
        lambda raw: raw["selection_rules"].__setitem__(
            "face:F_fixed", {"mode": "face_ids", "ids": [999999]}
        ),
    )
    preview = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert preview["next_action"] == "fix_input"
    assert preview["one_shot_supported"] is False
    assert preview["blockers"]

    _edit_case(
        case_path,
        lambda raw: raw["selection_rules"].__setitem__(
            "face:F_fixed",
            {
                "mode": "body_extreme_centroid",
                "bodies": [1],
                "axis": "X",
                "side": "min",
                "tolerance_raw": 1.0e-6,
            },
        ),
    )
    _edit_case(
        case_path,
        lambda raw: raw.__setitem__(
            "materials", [{"target": "body:beam", "grade": "UNKNOWN-GRADE-X"}]
        ),
    )
    grade_preview = preview_case(
        case_path, inventory_path=case_path.parent / "observed_inventory.json"
    )
    assert grade_preview["next_action"] == "fix_input"
    assert any("UNKNOWN-GRADE-X" in item or "material" in item for item in grade_preview["blockers"])

    # run-case must reject the same invalid input before launching any runner
    called = {"runner": False}

    def unexpected_runner(*args, **kwargs):
        called["runner"] = True
        raise AssertionError("solver must not start for invalid preflight")

    monkeypatch.setattr(pipeline, "run_workbench_mechanical_batch", unexpected_runner)
    with pytest.raises((ValueError, RuntimeError)):
        pipeline.run_case(
            case_path,
            run_id="badgrade01",
            inventory_path=case_path.parent / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )
    assert called["runner"] is False


def test_mesh_size_conflict_ask_and_convergence_states(tmp_path: Path, monkeypatch) -> None:
    case_path = _copy_case(tmp_path, "prestressed_rv_case")

    _edit_case(
        case_path,
        lambda raw: raw.__setitem__("mesh", {"decision": "explicit", "global_size_mm": 1.5}),
    )
    conflict = preview_case(
        case_path,
        inventory_path=case_path.parent / "observed_inventory.json",
        element_size_mm=3.0,
    )
    assert conflict["next_action"] == "fix_input"
    assert any("网格尺寸冲突" in item for item in conflict["blockers"])
    no_conflict = preview_case(
        case_path, inventory_path=case_path.parent / "observed_inventory.json"
    )
    assert no_conflict["next_action"] == "run_once"

    _edit_case(case_path, lambda raw: raw.__setitem__("mesh", {"decision": "ask"}))
    ask = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert ask["next_action"] == "confirm_required"
    assert ask["one_shot_supported"] is False

    _edit_case(case_path, lambda raw: raw.__setitem__("mesh", {"decision": "convergence"}))
    conv = preview_case(case_path, inventory_path=case_path.parent / "observed_inventory.json")
    assert conv["next_action"] == "run_convergence"
    assert conv["one_shot_supported"] is False
    assert conv["blockers"] == []
    assert "mesh-convergence" in conv["recommended_command"]

    monkeypatch.setattr(
        pipeline,
        "run_workbench_mechanical_batch",
        lambda *a, **k: pytest.fail("solver must not start for mesh.decision=convergence"),
    )
    with pytest.raises(pipeline.UnsupportedPipelineCase, match="mesh-convergence"):
        pipeline.run_case(
            case_path,
            run_id="convplan01",
            inventory_path=case_path.parent / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )


def test_plan_cli_exit_codes_follow_next_action(tmp_path: Path, capsys) -> None:
    thermal = _copy_case(tmp_path, "thermal_case")
    rc = cli.main(
        [
            "plan",
            str(thermal),
            "--inventory",
            str(thermal.parent / "observed_inventory.json"),
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert payload["next_action"] == "confirm_required"

    rc_ok = cli.main(
        [
            "plan",
            str(thermal),
            "--inventory",
            str(thermal.parent / "observed_inventory.json"),
            "--allow-model-default-material",
        ]
    )
    payload_ok = json.loads(capsys.readouterr().out)
    assert rc_ok == 0
    assert payload_ok["next_action"] == "run_once"

    static = _copy_case(tmp_path, "cantilever_static")
    _edit_case(
        static,
        lambda raw: raw["selection_rules"].__setitem__(
            "face:F_fixed", {"mode": "face_ids", "ids": [999999]}
        ),
    )
    rc_bad = cli.main(
        [
            "plan",
            str(static),
            "--inventory",
            str(static.parent / "observed_inventory.json"),
        ]
    )
    payload_bad = json.loads(capsys.readouterr().out)
    assert rc_bad == 2
    assert payload_bad["next_action"] == "fix_input"


def test_structured_thermal_chain_needs_model_default_material_confirmation(
    tmp_path: Path,
) -> None:
    case_path = _copy_case(tmp_path, "steady_transient_thermal")

    def drop_properties(raw) -> None:
        raw["materials"] = [
            {"target": raw["materials"][0]["target"], "grade": "MODEL_DEFAULT"}
        ]

    _edit_case(case_path, drop_properties)
    by_default = preview_case(
        case_path, inventory_path=case_path.parent / "observed_inventory.json"
    )
    assert by_default["next_action"] == "confirm_required"
    assert "allow_model_default_material" in by_default["required_confirmations"]
    assert by_default["blockers"] == []
    assert by_default["recommended_command"] is not None
    assert "allow-model-default-material" in by_default["recommended_command"]

    confirmed = preview_case(
        case_path,
        inventory_path=case_path.parent / "observed_inventory.json",
        allow_model_default_material=True,
    )
    assert confirmed["next_action"] == "run_once"
    assert confirmed["blockers"] == []


def test_convergence_with_model_default_material_recommends_mesh_convergence(
    tmp_path: Path,
) -> None:
    case_path = _copy_case(tmp_path, "thermal_case")

    def mutate(raw) -> None:
        raw["materials"] = [
            {"target": raw["materials"][0]["target"], "grade": "MODEL_DEFAULT"}
        ]
        raw["mesh"] = {"decision": "convergence"}

    _edit_case(case_path, mutate)
    plan = preview_case(
        case_path, inventory_path=case_path.parent / "observed_inventory.json"
    )
    assert plan["next_action"] == "confirm_required"
    assert "allow_model_default_material" in plan["required_confirmations"]
    assert "mesh-convergence" in plan["recommended_command"]
    assert "--allow-model-default-material" in plan["recommended_command"]
