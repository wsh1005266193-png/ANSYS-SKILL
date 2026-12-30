"""C5 mesh-convergence study registration and safe level reuse tests."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from cae_auto import cli, pipeline
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult
from cae_auto.convergence import LEVEL_FINGERPRINT_FILE, run_mesh_convergence
from cae_auto.pipeline import PipelineOutcome
from cae_auto.run_manifest import (
    begin_stage,
    capture_solver_environment,
    collect_evidence,
    create_manifest,
    finish_stage,
    make_input_ref,
    sha256_file,
    write_manifest_atomic,
)
from cae_auto.study import (
    STUDY_SCHEMA_VERSION,
    create_study_dir,
    load_study,
    save_study,
    study_status,
)


def _write_case(
    root: Path,
    *,
    with_inventory: bool = True,
    mesh_extra: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    model_path = root / "model.step"
    model_path.write_text("ISO-10303-21;", encoding="utf-8")
    case: dict[str, Any] = {
        "schema_version": "1.0",
        "case_id": "conv_case",
        "model": {"file": "model.step", "units": "mm"},
        "materials": [{"target": "body:beam", "grade": "DEFAULT"}],
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [
            {"type": "force", "target": "face:F_load", "vector_N": [0.0, 1.0, 0.0]}
        ],
        "mesh": {"decision": "convergence"},
    }
    if mesh_extra:
        case["mesh"].update(mesh_extra)
    case_path = root / "case.yaml"
    case_path.write_text(
        yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    inv_path = root / "observed_inventory.json"
    if with_inventory:
        inv_path.write_text(
            json.dumps(
                {
                    "schema_version": "1.0",
                    "model_sha256": sha256_file(model_path),
                    "bodies": [],
                }
            ),
            encoding="utf-8",
        )
    return case_path, inv_path


def _install_realistic_run_case(
    monkeypatch: pytest.MonkeyPatch,
    *,
    metrics_by_scale: dict[str, dict[str, Any]],
    calls: list[str],
) -> None:
    def fake_run_case(
        case_path: Any, *, run_id: str, run_root: Any, **kwargs: Any
    ) -> PipelineOutcome:
        level = int(run_id.rsplit("_L", 1)[1])
        case_data = yaml.safe_load(Path(case_path).read_text(encoding="utf-8"))
        case_id = case_data["case_id"]
        size = float(case_data["mesh"]["global_size_mm"])
        level_dir = (Path(run_root).expanduser() / case_id / run_id).resolve()
        level_dir.mkdir(parents=True, exist_ok=False)
        (level_dir / "results.json").write_text(
            json.dumps({"setup_complete": "1"}), encoding="utf-8"
        )
        (level_dir / "results_after_update.json").write_text(
            json.dumps({"readback_status": "OK"}), encoding="utf-8"
        )
        for name in (
            "journal.wbjn",
            "unit_sync.py",
            "unit_system.txt",
            "mech_setup.py",
            "DONE",
        ):
            (level_dir / name).write_text("ok\n", encoding="utf-8")
        metrics = {
            key: (values.get(f"L{level}") if isinstance(values, dict) else values)
            for key, values in metrics_by_scale.items()
        }
        metrics = {key: float(value) for key, value in metrics.items()}
        manifest = create_manifest(
            case_id=case_id,
            run_id=run_id,
            operator="tester",
            inputs=[make_input_ref(level_dir, "case_yaml", case_path)],
            solver_environment=capture_solver_environment(
                environ={"AWP_ROOT252": "C:/fake-ansys"},
                package_names=("pydantic",),
                version_lookup=lambda name: "0",
            ),
            stage_names=["solve"],
        )
        manifest = begin_stage(manifest, "solve", command=["fake"])
        evidence = collect_evidence(
            level_dir,
            ["results.json", "results_after_update.json", "DONE"],
        )
        manifest = finish_stage(
            manifest, "solve", status="succeeded", returncode=0, evidence=evidence
        )
        manifest_path = write_manifest_atomic(level_dir, manifest)
        outcome = PipelineOutcome(
            case_id=case_id,
            run_id=run_id,
            analysis="static_loads",
            status="succeeded",
            run_dir=str(level_dir),
            manifest_path=str(manifest_path),
            manifest_verified=True,
            transport_ok=True,
            duration_s=0.1,
            metrics=metrics,
            error=None,
        )
        (level_dir / "pipeline_result.json").write_text(
            json.dumps(outcome.to_dict()), encoding="utf-8"
        )
        calls.append(run_id)
        return outcome

    monkeypatch.setattr(pipeline, "run_case", fake_run_case)


def test_reuse_requires_explicit_allow_and_fingerprint_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls: list[str] = []
    _install_realistic_run_case(
        monkeypatch,
        metrics_by_scale={
            "max_equivalent_stress_Pa": {"L1": 100.0, "L2": 102.0, "L3": 102.5}
        },
        calls=calls,
    )
    run_root = tmp_path / "runs"
    first = run_mesh_convergence(
        case_path,
        run_id="convA",
        run_root=run_root,
        levels=3,
        sizes=[2.8, 2.0, 1.43],
    )
    assert first["status"] == "succeeded"
    assert calls == ["convA_L1", "convA_L2", "convA_L3"]
    for run in first["runs"]:
        level_dir = Path(run["run_dir"])
        assert run["reused"] is False
        assert run["fingerprint"] in first["fingerprints"].values()
        marker = json.loads(
            (level_dir / LEVEL_FINGERPRINT_FILE).read_text(encoding="utf-8")
        )
        assert marker["fingerprint"] == run["fingerprint"]
        assert marker["run_id"] == run["run_id"]
        assert marker["pipeline_result_sha256"] == sha256_file(
            level_dir / "pipeline_result.json"
        )

    with pytest.raises(ValueError, match="allow-reuse"):
        run_mesh_convergence(
            case_path,
            run_id="convNoFlag",
            run_root=run_root,
            sizes=[2.8, 2.0, 1.43],
            reuse_from=first["result_path"],
            allow_reuse=False,
        )
    with pytest.raises(ValueError, match="reuse-from"):
        run_mesh_convergence(
            case_path,
            run_id="convNoSource",
            run_root=run_root,
            sizes=[2.8, 2.0, 1.43],
            allow_reuse=True,
        )
    with pytest.raises(FileNotFoundError):
        run_mesh_convergence(
            case_path,
            run_id="convMissing",
            run_root=run_root,
            sizes=[2.8, 2.0, 1.43],
            reuse_from=tmp_path / "does-not-exist",
            allow_reuse=True,
        )

    calls.clear()
    second = run_mesh_convergence(
        case_path,
        run_id="convB",
        run_root=run_root,
        sizes=[2.8, 2.0, 1.43],
        reuse_from=first["result_path"],
        allow_reuse=True,
    )
    assert calls == []
    assert second["status"] == "succeeded"
    assert second["converged"] is True
    assert second["reuse"]["reuse_from"] == str(Path(first["result_path"]).resolve())
    assert len(second["reuse"]["levels"]) == 3
    for old, new in zip(first["runs"], second["runs"]):
        assert new["reused"] is True
        assert new["reused_from"] == old["run_dir"]
        assert new["reuse"]["reason"] == "reused_matching_fingerprint"
        assert new["fingerprint"] == old["fingerprint"]
        assert new["metrics"] == old["metrics"]


def test_reuse_rejects_fingerprint_mismatch_and_tampered_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls: list[str] = []
    _install_realistic_run_case(
        monkeypatch,
        metrics_by_scale={"max_equivalent_stress_Pa": {f"L{i}": 100.0 + i for i in (1, 2)}},
        calls=calls,
    )
    run_root = tmp_path / "runs"
    first = run_mesh_convergence(
        case_path,
        run_id="convA",
        run_root=run_root,
        sizes=[2.8, 1.43],
    )
    # Tamper L1 delivery file and L2 result evidence.
    l1_dir = Path(first["runs"][0]["run_dir"])
    (l1_dir / "unit_sync.py").unlink()
    l2_dir = Path(first["runs"][1]["run_dir"])
    (l2_dir / "results.json").write_text('{"tampered": true}', encoding="utf-8")

    calls.clear()
    second = run_mesh_convergence(
        case_path,
        run_id="convB",
        run_root=run_root,
        sizes=[2.8, 1.43],
        reuse_from=first["result_path"],
        allow_reuse=True,
    )
    assert calls == ["convB_L1", "convB_L2"]
    assert second["runs"][0]["reused"] is False
    assert "missing_delivery_files" in second["runs"][0]["reuse"]["reason"]
    assert second["runs"][1]["reused"] is False
    assert "manifest_verification_failed" in second["runs"][1]["reuse"]["reason"]
    assert all(level["reused"] is False for level in second["reuse"]["levels"])


def test_reuse_rejects_tampered_pipeline_result_and_unhashed_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls: list[str] = []
    _install_realistic_run_case(
        monkeypatch,
        metrics_by_scale={
            "max_equivalent_stress_Pa": {"L1": 100.0, "L2": 101.0},
        },
        calls=calls,
    )
    run_root = tmp_path / "runs"
    first = run_mesh_convergence(
        case_path,
        run_id="convA",
        run_root=run_root,
        sizes=[2.8, 1.43],
    )
    assert first["status"] == "succeeded"

    # Tamper pipeline_result.json only: manifest-evidenced files stay intact,
    # so verification must come from the convergence marker's bound hash.
    l1_dir = Path(first["runs"][0]["run_dir"])
    l1_outcome = json.loads(
        (l1_dir / "pipeline_result.json").read_text(encoding="utf-8")
    )
    l1_outcome["metrics"]["max_equivalent_stress_Pa"] = 9999.0
    (l1_dir / "pipeline_result.json").write_text(
        json.dumps(l1_outcome), encoding="utf-8"
    )

    calls.clear()
    second = run_mesh_convergence(
        case_path,
        run_id="convB",
        run_root=run_root,
        sizes=[2.8, 1.43],
        reuse_from=first["result_path"],
        allow_reuse=True,
    )
    assert calls == ["convB_L1"]
    assert second["runs"][0]["reused"] is False
    assert (
        second["runs"][0]["reuse"]["reason"] == "pipeline_result_sha256_mismatch"
    )
    assert second["runs"][1]["reused"] is True
    assert second["runs"][0]["metrics"]["max_equivalent_stress_Pa"] == 100.0

    # Legacy/tampered marker without a pipeline_result hash must fail closed.
    l2_dir = Path(first["runs"][1]["run_dir"])
    marker_path = l2_dir / LEVEL_FINGERPRINT_FILE
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    marker.pop("pipeline_result_sha256", None)
    marker_path.write_text(json.dumps(marker), encoding="utf-8")

    calls.clear()
    third = run_mesh_convergence(
        case_path,
        run_id="convC",
        run_root=run_root,
        sizes=[2.8, 1.43],
        reuse_from=first["result_path"],
        allow_reuse=True,
    )
    assert calls == ["convC_L1", "convC_L2"]
    assert third["runs"][0]["reuse"]["reason"] == "pipeline_result_sha256_mismatch"
    assert third["runs"][1]["reuse"]["reason"] == "pipeline_result_unhashed"
    assert all(level["reused"] is False for level in third["reuse"]["levels"])


def test_fingerprint_mismatch_when_mesh_setting_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_a = tmp_path / "a"
    root_a.mkdir()
    case_path, _ = _write_case(root_a)
    calls: list[str] = []
    _install_realistic_run_case(
        monkeypatch,
        metrics_by_scale={"max_equivalent_stress_Pa": {"L1": 100.0, "L2": 101.0}},
        calls=calls,
    )
    first = run_mesh_convergence(
        case_path,
        run_id="convA",
        run_root=tmp_path / "runs",
        sizes=[2.8, 1.43],
    )
    # Change a mesh setting (growth_rate) so the fingerprint no longer matches.
    data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    data["mesh"]["growth_rate"] = 1.5
    case_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    calls.clear()
    second = run_mesh_convergence(
        case_path,
        run_id="convB",
        run_root=tmp_path / "runs",
        sizes=[2.8, 1.43],
        reuse_from=first["result_path"],
        allow_reuse=True,
    )
    assert calls == ["convB_L1", "convB_L2"]
    assert all(run["reused"] is False for run in second["runs"])
    assert all(
        run["reuse"]["reason"] == "no_matching_fingerprint"
        for run in second["runs"]
    )


def test_mesh_convergence_study_registration_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_root = tmp_path / "studies"
    study_dir = create_study_dir(study_root, "conv_study")
    (study_dir / "01_geometry").mkdir(exist_ok=True)
    (study_dir / "02_inventory").mkdir(exist_ok=True)
    (study_dir / "03_case").mkdir(exist_ok=True)
    model_path = study_dir / "01_geometry" / "model.step"
    model_path.write_text("ISO-10303-21;", encoding="utf-8")
    inventory_path = study_dir / "02_inventory" / "observed_inventory.json"
    inventory_path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "model_sha256": sha256_file(model_path),
                "bodies": [],
            }
        ),
        encoding="utf-8",
    )
    case_path = study_dir / "03_case" / "case.yaml"
    case_data = {
        "schema_version": "1.0",
        "case_id": "conv_case",
        "model": {"file": "../01_geometry/model.step", "units": "mm"},
        "materials": [{"target": "body:beam", "grade": "DEFAULT"}],
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [
            {"type": "force", "target": "face:F_load", "vector_N": [0.0, 1.0, 0.0]}
        ],
        "mesh": {"decision": "convergence"},
    }
    case_path.write_text(
        yaml.safe_dump(case_data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    save_study(
        study_dir,
        {
            "schema_version": STUDY_SCHEMA_VERSION,
            "study_id": "conv_study",
            "model": {
                "final": {
                    "path": "01_geometry/model.step",
                    "sha256": sha256_file(model_path),
                }
            },
            "inventory": {
                "path": "02_inventory/observed_inventory.json",
                "sha256": sha256_file(inventory_path),
            },
            "case": {
                "path": "03_case/case.yaml",
                "sha256": sha256_file(case_path),
                "confirmed_sha256": sha256_file(case_path),
            },
            "runs": [],
        },
    )
    calls: list[str] = []
    _install_realistic_run_case(
        monkeypatch,
        metrics_by_scale={"max_equivalent_stress_Pa": {"L1": 100.0, "L2": 101.0}},
        calls=calls,
    )
    result = run_mesh_convergence(
        case_path,
        run_id="conv01",
        run_root=study_dir / "runs",
        sizes=[2.8, 1.43],
        study_dir=study_dir,
        operator="tester",
    )
    registration = result["study_registration"]
    assert registration["status"] == "registered"
    assert registration["levels"] == ["conv01_L1", "conv01_L2"]

    data = load_study(study_dir)
    assert len(data["convergence_studies"]) == 1
    study_entry = data["convergence_studies"][0]
    assert study_entry["run_id"] == "conv01"
    assert study_entry["status"] == "succeeded"
    assert study_entry["operator"] == "tester"
    assert study_entry["result_path"].startswith("runs/")
    level_runs = [
        item for item in data["runs"] if item.get("kind") == "mesh-convergence-level"
    ]
    assert [item["run_id"] for item in level_runs] == ["conv01_L1", "conv01_L2"]
    for item in level_runs:
        assert item["case_sha256"] == sha256_file(case_path)
        assert item["model_sha256"] == sha256_file(model_path)
        assert item["inventory_sha256"] == sha256_file(inventory_path)
        assert item["fingerprint"]
        assert item["reused"] is False

    status = study_status(study_dir)
    assert status["stale_reasons"] == []
    assert len(status["convergence_studies"]) == 1
    assert [item["run_id"] for item in status["runs"]] == [
        "conv01_L1",
        "conv01_L2",
    ]
    for item in status["runs"]:
        assert item["stale"] is False
        assert item["model_match"] is True
        assert item["case_match"] is True
        assert item["size_mm"] in (2.8, 1.43)
        assert item["convergence_run_id"] == "conv01"


def test_cli_mesh_convergence_passes_study_and_reuse_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    case_path, _ = _write_case(tmp_path)
    captured: dict[str, Any] = {}

    def fake_run_mesh_convergence(case_yaml: Any, **kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        captured["case_yaml"] = case_yaml
        return {"status": "succeeded", "run_id": kwargs["run_id"]}

    monkeypatch.setattr(
        "cae_auto.convergence.run_mesh_convergence", fake_run_mesh_convergence
    )
    study_dir = tmp_path / "study"
    rc = cli.main(
        [
            "mesh-convergence",
            str(case_path),
            "--run-id",
            "convCli",
            "--study",
            str(study_dir),
            "--reuse-from",
            str(tmp_path / "old"),
            "--allow-reuse",
            "--operator",
            "tester",
        ]
    )
    assert rc == 0
    assert captured["study_dir"] == study_dir.resolve()
    assert Path(captured["run_root"]) == study_dir.resolve() / "runs"
    assert captured["reuse_from"] == str(tmp_path / "old")
    assert captured["allow_reuse"] is True
    assert captured["operator"] == "tester"
    capsys.readouterr()


def test_register_convergence_sets_mesh_gate_convergence(tmp_path: Path) -> None:
    from cae_auto.study import register_convergence

    study = tmp_path / "study"
    study.mkdir()
    (study / "study.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "study_id": "s1",
                "mesh_gate": {"decision": "ask"},
            }
        ),
        encoding="utf-8",
    )
    register_convergence(
        study,
        {"run_id": "c01", "status": "succeeded", "runs": []},
        case_sha256="a" * 64,
        model_sha256="b" * 64,
        inventory_sha256="c" * 64,
    )
    data = json.loads((study / "study.json").read_text(encoding="utf-8"))
    assert data["mesh_gate"] == {"decision": "convergence"}
