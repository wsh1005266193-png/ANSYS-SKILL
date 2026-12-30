"""E7 misc: auto_retry opt-in contract/reporting + dual-criteria docs/help."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from cae_auto import cli, pipeline
from cae_auto.ansys.mesh_script import MESH_CONTROLS_MARKER, MeshOptions
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult
from cae_auto.contract.models import MeshSpec

BENCH = Path(__file__).resolve().parents[2] / "cases" / "_benchmarks"
REPO = Path(__file__).resolve().parents[2]


def test_mesh_spec_auto_retry_contract_opt_in_only() -> None:
    default = MeshSpec.model_validate({"decision": "explicit", "global_size_mm": 2.0})
    assert default.auto_retry is False
    enabled = MeshSpec.model_validate(
        {"decision": "explicit", "global_size_mm": 2.0, "auto_retry": True}
    )
    assert enabled.auto_retry is True
    with pytest.raises(ValidationError, match="auto_retry"):
        MeshSpec.model_validate({"decision": "convergence", "auto_retry": True})
    with pytest.raises(ValidationError):
        MeshSpec.model_validate({"decision": "ask", "auto_retry": True})
    with pytest.raises(ValidationError):
        MeshSpec.model_validate({"decision": "explicit", "global_size_mm": 2.0, "auto_retry": "yes"})


def test_resolve_mesh_options_propagates_auto_retry() -> None:
    case_path = BENCH / "shock_srs_case" / "case.yaml"
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    raw["mesh"] = {"decision": "explicit", "global_size_mm": 1.75, "auto_retry": True}
    from cae_auto.contract.models import CaseSpec

    case = CaseSpec.model_validate(raw)
    mesh_options, size = pipeline._resolve_mesh_options(case, element_size_mm=None)
    assert isinstance(mesh_options, MeshOptions)
    assert mesh_options.auto_retry is True
    assert size == pytest.approx(1.75)


def test_run_case_auto_retry_reports_not_attempted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_dir = tmp_path / "shock_srs_case"
    shutil.copytree(BENCH / "shock_srs_case", case_dir)
    case_path = case_dir / "case.yaml"
    raw_case = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    raw_case["mesh"] = {
        "decision": "explicit",
        "global_size_mm": 1.75,
        "auto_retry": True,
    }
    case_path.write_text(
        yaml.safe_dump(raw_case, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    raw = {
        "setup_complete": "1",
        "final_rs_directional_deformation_maximum": "1.0E-07 [m]",
        "final_rs_equivalent_stress_maximum": "1.0E5 [Pa]",
        "final_modal_state": "Solved",
        "final_rs_state": "Solved",
    }
    after = {"readback_status": "OK", "analysis_state": "Solved", "solution_state": "Solved", "responsespectrum_result_DirectionalDeformation_maximum": "1.0E-07 [m]", "responsespectrum_result_EquivalentStressRS_maximum": "1.0E5 [Pa]"}
    extra = {
        "mesh_controls": {
            "expected": {
                "global_size_mm": 1.75,
                "element_order": None,
                "capture_curvature": None,
                "curvature_normal_angle_deg": None,
                "growth_rate": None,
                "refinements": [],
                "methods": [],
                "use_adaptive_sizing": False,
                "mesh_optimization": False,
                "target_quality": None,
            },
            "readback": {
                "global_size": "1.75 [mm]",
                "element_order": "ProgramControlled",
                "use_adaptive_sizing": "False",
                "capture_curvature": "True",
                "curvature_normal_angle": "30 [deg]",
                "growth_rate": "1.3",
                "mesh_optimization": "False",
                "target_quality": "0",
                "methods": [],
                "sizings": [],
            },
        },
        "mesh_stats": {"nodes": 100, "elements": 200},
        "quality": {
            "ElementQuality": {
                "metric": "ElementQuality",
                "minimum": "0.5",
                "maximum": "0.99",
                "average": "0.85",
            },
            "Skewness": {"metric": "Skewness", "minimum": "0.01", "maximum": "0.2"},
            "AspectRatio": {"metric": "AspectRatio", "minimum": "1.0", "maximum": "2.0"},
            "JacobianRatio": {"metric": "JacobianRatio", "minimum": "1.0", "maximum": "1.5"},
        },
    }

    def fake_runner(run_dir, **kwargs):
        directory = Path(run_dir)
        directory.mkdir(parents=True, exist_ok=True)
        input_dir = directory / "input"
        input_dir.mkdir(exist_ok=True)
        shutil.copy2(kwargs["geometry_file"], input_dir / "model.stp")
        (directory / "mech_setup.py").write_text(
            "# " + MESH_CONTROLS_MARKER + "\n", encoding="ascii"
        )
        files: dict[str, Any] = {
            "journal.wbjn": "# fake journal",
            "unit_sync.py": "# fake unit sync",
            "unit_system.txt": "requested=StandardNMM\nafter=StandardNMM\n",
            "DONE": "ok",
            "mech_status.txt": "OK",
            "results.json": raw,
            "results_after_update.json": after,
            "mesh_extra.json": extra,
        }
        for name, payload in files.items():
            target = directory / name
            if isinstance(payload, str):
                target.write_text(payload, encoding="utf-8")
            else:
                target.write_text(json.dumps(payload), encoding="utf-8")
        return WorkbenchBatchResult(
            returncode=0,
            timed_out=False,
            duration_s=0.1,
            round_dir=str(directory),
            done=True,
            failed_marker=False,
            journal_log="",
            stdout_path="",
            stderr_path="",
        )

    monkeypatch.setattr(pipeline, "run_modal_shock_linked", fake_runner)
    outcome = pipeline.run_case(
        case_path,
        run_id="autoretry01",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    assert outcome.transport_ok is True
    auto_retry = outcome.verification["auto_retry"]
    assert auto_retry["requested"] is True
    assert auto_retry["attempted"] is False
    assert auto_retry["retries"] == 0
    assert auto_retry["result"] == "not_attempted"
    assert any("auto_retry_not_attempted" in item for item in outcome.warnings)
    resolution = json.loads(
        (Path(outcome.run_dir) / "pipeline_resolution.json").read_text(encoding="utf-8")
    )
    assert resolution["verification"]["auto_retry"]["attempted"] is False


def test_dual_convergence_criteria_help_and_docs(capsys) -> None:
    with pytest.raises(SystemExit) as info:
        cli.main(["mesh-convergence", "--help"])
    assert info.value.code == 0
    help_text = capsys.readouterr().out
    assert "decision_mode defaults to legacy" in help_text
    assert "gci_converged/gci_grade" in help_text
    assert "legacy" in help_text and "default" in help_text

    meshing_doc = (REPO / "docs" / "MESHING.md").read_text(encoding="utf-8")
    # B-07: SKILL.md is a concise entry; details live in references/ (legacy archived).
    skill_parts = [(REPO / "SKILL.md").read_text(encoding="utf-8")]
    references_dir = REPO / "references"
    if references_dir.is_dir():
        skill_parts.extend(
            path.read_text(encoding="utf-8")
            for path in sorted(references_dir.glob("*.md"))
        )
    skill_doc = "\n".join(skill_parts)
    for text in (meshing_doc, skill_doc):
        assert "legacy_converged" in text
        assert "gci_converged" in text
        assert "auto_retry" in text
    assert "--allow-reuse" in meshing_doc
    assert "convergence_studies" in meshing_doc
    assert "locate-stress-peak" in meshing_doc
