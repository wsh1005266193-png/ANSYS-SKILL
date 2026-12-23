"""E5/E6: precheck/release gate scripts, manifest source_revision and bundle builder."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from cae_auto import run_manifest as rm
from cae_auto.run_manifest import (
    ManifestValidationError,
    begin_stage,
    capture_source_revision,
    create_manifest,
    evidence_ref,
    finish_stage,
    make_input_ref,
    write_manifest_atomic,
)

REPO = Path(__file__).resolve().parents[2]


def _load_script(name: str):
    path = REPO / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"script_{name}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _solver_env(tmp: Path) -> rm.SolverEnvironment:
    return rm.capture_solver_environment(
        environ={"AWP_ROOT252": str((tmp / "fake_awp").absolute())},
        package_names=("pydantic",),
        version_lookup=lambda name: "0",
    )


def _valid_run_manifest(run_dir: Path, *, run_id: str = "b01") -> rm.RunManifest:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "input_case.yaml").write_text("case_id: bundle\n", encoding="utf-8")
    (run_dir / "results.json").write_text('{"setup_complete": "1"}\n', encoding="utf-8")
    manifest = create_manifest(
        case_id="bundle",
        run_id=run_id,
        operator="tester",
        inputs=[make_input_ref(run_dir, "case_yaml", run_dir / "input_case.yaml")],
        solver_environment=_solver_env(run_dir.parent),
        stage_names=["solve"],
        source_revision={"git_head": "abc123", "git_dirty": True, "status": "test"},
    )
    manifest = begin_stage(manifest, "solve", command=["fake"])
    manifest = finish_stage(
        manifest,
        "solve",
        status="succeeded",
        returncode=0,
        evidence=[evidence_ref(run_dir, "results.json")],
    )
    write_manifest_atomic(run_dir, manifest)
    return manifest


def test_manifest_source_revision_roundtrip_and_validation(tmp_path: Path) -> None:
    captured = capture_source_revision(evidence_origin_version="0.9.9")
    assert captured["package_version"] == rm._PACKAGE_VERSION
    assert captured["tool_version"] == rm.TOOL_VERSION
    assert captured["evidence_origin_version"] == "0.9.9"
    assert captured["status"] in ("captured", "git_unavailable")
    manifest = _valid_run_manifest(tmp_path / "run")
    assert manifest.source_revision["git_head"] == "abc123"
    payload = manifest.to_dict()
    assert payload["source_revision"]["git_head"] == "abc123"
    restored = rm.RunManifest.from_dict(payload)
    assert restored.to_json() == manifest.to_json()

    # Older manifests without source_revision remain readable.
    legacy = dict(payload)
    legacy.pop("source_revision")
    loaded = rm.RunManifest.from_dict(legacy)
    assert loaded.source_revision is None
    with pytest.raises(ManifestValidationError, match="source_revision"):
        rm.RunManifest.from_dict({**payload, "source_revision": "not-a-mapping"})
    with pytest.raises(ManifestValidationError, match="source_revision"):
        rm.RunManifest.from_dict({**payload, "source_revision": {"bad": object()}})


def test_default_create_manifest_captures_source_revision(tmp_path: Path) -> None:
    input_file = tmp_path / "input.yaml"
    input_file.write_text("case_id: gate\n", encoding="utf-8")
    manifest = create_manifest(
        case_id="gate",
        run_id="gate02",
        operator="tester",
        inputs=[make_input_ref(tmp_path, "case_yaml", input_file)],
        solver_environment=_solver_env(tmp_path),
        stage_names=["solve"],
    )
    rev = manifest.source_revision
    assert isinstance(rev, dict)
    assert "git_head" in rev and "git_dirty" in rev
    assert rev["tool_version"] == rm.TOOL_VERSION
    assert rev["status"] in ("captured", "git_unavailable")


def test_precheck_gate_helpers_and_skip_tests_cli(capsys) -> None:
    gate = _load_script("precheck_gate")
    preflight = gate.run_preflight_matrix()
    assert preflight["ok"] is True
    assert all(item["passed"] for item in preflight["checks"])
    entries = gate.run_entry_file_checks()
    assert entries["ok"] is True
    selfcheck = gate.run_manifest_sha_selfcheck()
    assert selfcheck["ok"] is True

    rc = gate.main(["--skip-tests"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "passed"
    assert payload["real_ansys_verified"] is False


def test_release_check_lists_and_rejects_when_ansys_missing(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    release = _load_script("release_check")
    rc = release.main(["--list"])
    assert rc == 0
    listing = json.loads(capsys.readouterr().out)
    assert "static_bolts" in listing["flows"]
    assert listing["ansys_required"] is True

    monkeypatch.delenv("AWP_ROOT252", raising=False)
    workspace = tmp_path / "release_workspace"
    rc = release.main(["--workspace", str(workspace), "--flows", "static_cantilever"])
    payload = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert payload["status"] == "unavailable"
    assert payload["real_ansys_verified"] is False
    assert not workspace.exists()
    assert release.ansys_availability()[0] is False

    rc_bad = release.main(["--flows", "unknown_flow"])
    assert rc_bad == 2
    capsys.readouterr()


def test_release_flows_write_matrix_when_commands_succeed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = _load_script("release_check")
    workspace = tmp_path / "release_ws"

    def fake_run(command, **kwargs):
        assert command[0] == sys.executable
        assert "-m" in command
        run_id = command[command.index("--run-id") + 1]
        payload = {
            "status": "succeeded",
            "run_id": run_id,
            "run_dir": str(workspace / "runs" / "case" / run_id),
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    monkeypatch.setattr(release.subprocess, "run", fake_run)
    payload = release.run_release_flows(
        workspace=workspace,
        flows=("static_cantilever", "static_bolts"),
        repo_root=REPO,
    )
    assert payload["status"] == "succeeded"
    assert payload["real_ansys_verified"] is True
    assert all(row["status"] == "passed" for row in payload["rows"])
    assert Path(payload["matrix_json"]).is_file()
    md = Path(payload["matrix_md"]).read_text(encoding="utf-8")
    assert "static_cantilever" in md
    assert "Last pass version" in md


def test_build_review_bundle_included_missing_omitted_and_tamper(
    tmp_path: Path,
) -> None:
    bundle = _load_script("build_review_bundle")
    repo = tmp_path / "mini_repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.txt").write_text("source a\n", encoding="utf-8")
    (repo / ".hidden").write_text("hidden\n", encoding="utf-8")
    (repo / "drop.log").write_text("omit me\n", encoding="utf-8")

    run_dir = tmp_path / "r01"
    manifest = _valid_run_manifest(run_dir)
    assert manifest.source_revision is not None

    output = tmp_path / "bundle_out"
    result = bundle.build_bundle(
        repo,
        output,
        evidence_run_dirs=[run_dir],
        omit_patterns=["*.log"],
    )
    assert result["ok"] is True
    assert result["status"] == "passed"
    counts = result["counts"]
    assert counts["missing"] == 0
    assert counts["hash_mismatches"] == 0
    assert counts["omitted"] >= 1
    assert (output / "source" / "src" / "a.txt").is_file()
    assert (output / "source" / ".hidden").is_file()
    assert not (output / "source" / "drop.log").exists()
    omitted = json.loads((output / "OMITTED.json").read_text(encoding="utf-8"))
    assert any(item["path"] == "drop.log" for item in omitted)
    data = json.loads((output / "BUNDLE_MANIFEST.json").read_text(encoding="utf-8"))
    assert data["source_revision"]["git_head"] is not None or data["source_revision"]["status"] == "git_unavailable"
    assert any(item["kind"] == "evidence" for item in data["included"])
    assert bundle.verify_bundle(output)["ok"] is True

    # Tampering a bundled file must be detected.
    (output / "source" / "src" / "a.txt").write_text("tampered\n", encoding="utf-8")
    verification = bundle.verify_bundle(output)
    assert verification["ok"] is False
    assert any("hash_mismatch" in item for item in verification["failures"])

    # Missing manifest-referenced file is recorded, not silently dropped.
    missing_run = tmp_path / "r02"
    _valid_run_manifest(missing_run, run_id="b02")
    (missing_run / "results.json").unlink()
    output_missing = tmp_path / "bundle_missing"
    missing_result = bundle.build_bundle(
        repo, output_missing, evidence_run_dirs=[missing_run]
    )
    assert missing_result["ok"] is False
    assert missing_result["status"] == "failed"
    assert any(
        item["kind"] == "evidence" and "missing" in item["reason"]
        for item in missing_result["missing"]
    )
    output_allowed = tmp_path / "bundle_missing_allowed"
    allowed = bundle.build_bundle(
        repo,
        output_allowed,
        evidence_run_dirs=[missing_run],
        allow_missing=True,
    )
    assert allowed["ok"] is True
    assert allowed["counts"]["missing"] >= 1

    summary_doc = (REPO / "docs" / "RELEASE_CHECKLIST.md").read_text(encoding="utf-8")
    assert "precheck_gate.py" in summary_doc
    assert "release_check.py" in summary_doc
    assert "build_review_bundle.py" in summary_doc
