from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from cae_auto import run_manifest as rm
from cae_auto.run_manifest import (
    SCHEMA_VERSION,
    TOOL_NAME,
    TOOL_VERSION,
    EvidenceRef,
    FinalStatus,
    InputRef,
    InvalidTransitionError,
    ManifestValidationError,
    RunManifest,
    RunScaffold,
    SolverEnvironment,
    StageStatus,
    UnknownStageError,
    atomic_write_json,
    begin_stage,
    build_solver_environment,
    canonical_json,
    capture_solver_environment,
    collect_evidence,
    create_manifest,
    create_run_scaffold,
    evidence_ref,
    finish_stage,
    load_manifest,
    make_input_ref,
    sha256_file,
    update_stage_status,
    utc_now,
    verify_evidence_hashes,
    write_manifest_atomic,
)

T0 = datetime(2026, 12, 17, 8, 0, 0, tzinfo=timezone.utc)
AWP_ROOT = str((Path(__file__).resolve().parent / "fake_ansys_v252").absolute())
SHA_ZERO = "0" * 64


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _new_run(
    tmp_path: Path,
    *,
    run_name: str = "run_lane_m01",
    stages: tuple[str, ...] = ("prepare", "transport", "verify"),
) -> tuple[RunScaffold, RunManifest]:
    run_dir = tmp_path / run_name
    scaffold = create_run_scaffold(run_dir)
    _write(scaffold.input_dir / "case.yaml", "case_id: manifest_demo\n")
    _write(
        scaffold.input_dir / "model.step",
        "ISO-10303-21;\nEND-ISO-10303-21;\n",
    )
    _write(
        scaffold.input_dir / "materials.yaml",
        "materials:\n  - grade: 6061-T6\n",
    )
    inputs = (
        make_input_ref(
            run_dir, rm.INPUT_ROLE_MATERIAL_CONFIG, "input/materials.yaml"
        ),
        make_input_ref(run_dir, rm.INPUT_ROLE_CASE_YAML, "input/case.yaml"),
        make_input_ref(run_dir, rm.INPUT_ROLE_MODEL, "input/model.step"),
    )
    environment = build_solver_environment(
        AWP_ROOT,
        {
            "PyYAML": "6.0.4",
            "ansys-workbench-core": "0.15.0",
            "ansys-mechanical-core": "0.13.5",
        },
    )
    manifest = create_manifest(
        case_id="manifest_demo",
        run_id="r01",
        operator="pytest-offline",
        inputs=inputs,
        solver_environment=environment,
        stage_names=stages,
        now=T0,
    )
    return scaffold, manifest


def _run_success(scaffold: RunScaffold, manifest: RunManifest) -> RunManifest:
    run_dir = scaffold.run_dir
    _write(run_dir / "logs" / "prepare.log", "prepare ok\n")
    current = begin_stage(
        manifest,
        "prepare",
        command=["python", "-m", "cae_auto.prepare"],
        at=_at(1),
    )
    current = finish_stage(
        current,
        "prepare",
        status=StageStatus.SUCCEEDED,
        returncode=0,
        evidence=[evidence_ref(run_dir, "logs/prepare.log")],
        at=_at(2),
    )

    _write(run_dir / "journal_log.txt", "----- journal DONE -----\n")
    _write(run_dir / "results.json", '{"value": 1}\n')
    _write(run_dir / "results_after_update.json", '{"value": 1}\n')
    _write(run_dir / "DONE", "ok")
    _write(run_dir / "mech_status.txt", "OK")
    current = begin_stage(
        current,
        "transport",
        command=["RunWB2.exe", "-B", "-R", str(run_dir / "journal.wbjn")],
        at=_at(3),
    )
    transport_evidence = collect_evidence(
        run_dir,
        [
            "DONE",
            "results_after_update.json",
            "mech_status.txt",
            "journal_log.txt",
            "results.json",
        ],
    )
    current = finish_stage(
        current,
        "transport",
        status="succeeded",
        returncode=0,
        evidence=transport_evidence,
        at=_at(4),
    )

    _write(run_dir / "logs" / "verify.log", "verify ok\n")
    current = begin_stage(
        current,
        "verify",
        command="python -m cae_auto.verify",
        at=_at(5),
    )
    current = finish_stage(
        current,
        "verify",
        status=FinalStatus.SUCCEEDED,
        returncode=0,
        evidence=[evidence_ref(run_dir, "logs/verify.log")],
        at=_at(6),
    )
    return current


def test_scaffold_creates_fresh_ascii_layout_and_refuses_reuse(tmp_path: Path) -> None:
    scaffold = create_run_scaffold(tmp_path / "run_fresh")

    assert scaffold.run_dir == (tmp_path / "run_fresh").resolve()
    for directory in (
        scaffold.run_dir,
        scaffold.input_dir,
        scaffold.logs_dir,
        scaffold.evidence_dir,
    ):
        assert directory.is_dir()
    assert scaffold.manifest_path == scaffold.run_dir / rm.MANIFEST_FILENAME
    assert not scaffold.manifest_path.exists()

    sentinel = scaffold.input_dir / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError, match="拒绝覆盖"):
        create_run_scaffold(scaffold.run_dir)
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_scaffold_rejects_non_ascii_path(tmp_path: Path) -> None:
    with pytest.raises(ManifestValidationError, match="ASCII"):
        create_run_scaffold(tmp_path / "中文run")
    assert not (tmp_path / "中文run").exists()


def test_success_lifecycle_persists_roundtrip_and_verifies_hashes(
    tmp_path: Path,
) -> None:
    scaffold, manifest = _new_run(tmp_path)
    assert manifest.final_status is FinalStatus.PENDING
    assert all(stage.status is StageStatus.PENDING for stage in manifest.stages)
    assert manifest.tool_name == TOOL_NAME == "cae-auto"
    assert manifest.tool_version == TOOL_VERSION
    assert manifest.schema_version == SCHEMA_VERSION

    completed = _run_success(scaffold, manifest)
    assert completed.final_status is FinalStatus.SUCCEEDED
    assert [stage.status for stage in completed.stages] == [
        StageStatus.SUCCEEDED,
        StageStatus.SUCCEEDED,
        StageStatus.SUCCEEDED,
    ]
    assert completed.created_at == "2026-12-17T08:00:00.000000Z"
    assert completed.updated_at == "2026-12-17T08:00:06.000000Z"
    assert completed.stages[0].command == ("python", "-m", "cae_auto.prepare")
    assert completed.stages[2].command == ("python -m cae_auto.verify",)
    transport = completed.stages[1]
    assert transport.returncode == 0
    assert transport.started_at == "2026-12-17T08:00:03.000000Z"
    assert transport.ended_at == "2026-12-17T08:00:04.000000Z"
    assert [item.path for item in transport.evidence] == sorted(
        [
            "DONE",
            "journal_log.txt",
            "mech_status.txt",
            "results.json",
            "results_after_update.json",
        ]
    )
    assert [item.role for item in completed.inputs] == [
        "case_yaml",
        "material_config",
        "model",
    ]
    assert [item.name for item in completed.solver_environment.package_versions] == [
        "ansys-mechanical-core",
        "ansys-workbench-core",
        "PyYAML",
    ]

    path = write_manifest_atomic(scaffold.run_dir, completed)
    assert path == scaffold.manifest_path
    written = path.read_bytes()
    assert written.endswith(b"\n")
    assert load_manifest(scaffold.run_dir) == completed

    verification = verify_evidence_hashes(completed, scaffold.run_dir)
    assert verification.ok is True
    assert verification.failures == ()
    assert len(verification.checks) == 3 + 1 + 5 + 1
    assert {check.kind for check in verification.checks} == {
        "input",
        "stage_evidence",
    }
    assert RunManifest.from_json(completed.to_json()).to_json() == completed.to_json()


def test_failed_stage_finalizes_run_and_blocks_further_progress(
    tmp_path: Path,
) -> None:
    scaffold, manifest = _new_run(tmp_path, stages=("transport", "verify"))
    _write(scaffold.run_dir / "workbench_stderr.log", "boom\n")
    _write(scaffold.run_dir / "FAILED", "boom")
    current = begin_stage(
        manifest,
        "transport",
        command=["RunWB2.exe", "-B", "-R", "journal.wbjn"],
        at=_at(1),
    )
    current = finish_stage(
        current,
        "transport",
        status=StageStatus.FAILED,
        returncode=1,
        evidence=collect_evidence(
            scaffold.run_dir, ["FAILED", "workbench_stderr.log"]
        ),
        at=_at(2),
    )

    assert current.final_status is FinalStatus.FAILED
    assert current.stages[0].status is StageStatus.FAILED
    assert current.stages[0].returncode == 1
    assert current.stages[1].status is StageStatus.PENDING
    assert verify_evidence_hashes(current, scaffold.run_dir).ok is True
    with pytest.raises(InvalidTransitionError, match="终态"):
        begin_stage(current, "verify", at=_at(3))
    with pytest.raises(InvalidTransitionError, match="终态"):
        update_stage_status(
            current,
            "transport",
            StageStatus.SUCCEEDED,
            returncode=0,
            evidence=current.stages[0].evidence,
            at=_at(3),
        )


def test_timed_out_stage_finalizes_run_and_blocks_further_progress(
    tmp_path: Path,
) -> None:
    scaffold, manifest = _new_run(tmp_path, stages=("transport",))
    _write(scaffold.run_dir / "workbench_stdout.log", "waiting for solver...\n")
    current = begin_stage(
        manifest,
        "transport",
        command=["RunWB2.exe", "-B", "-R", "journal.wbjn"],
        at=_at(1),
    )
    current = finish_stage(
        current,
        "transport",
        status=StageStatus.TIMED_OUT,
        returncode=1,
        evidence=[evidence_ref(scaffold.run_dir, "workbench_stdout.log")],
        at=_at(2),
    )

    assert current.final_status is FinalStatus.TIMED_OUT
    assert current.stages[0].status is StageStatus.TIMED_OUT
    assert current.stages[0].ended_at == "2026-12-17T08:00:02.000000Z"
    assert verify_evidence_hashes(current, scaffold.run_dir).ok is True
    with pytest.raises(InvalidTransitionError, match="终态"):
        update_stage_status(
            current,
            "transport",
            StageStatus.SUCCEEDED,
            returncode=0,
            evidence=current.stages[0].evidence,
            at=_at(3),
        )


def test_succeeded_stage_requires_evidence(tmp_path: Path) -> None:
    _, manifest = _new_run(tmp_path)
    running = begin_stage(manifest, "prepare", at=_at(1))
    with pytest.raises(ManifestValidationError, match="evidence"):
        finish_stage(
            running,
            "prepare",
            status=StageStatus.SUCCEEDED,
            returncode=0,
            at=_at(2),
        )
    assert running.stages[0].status is StageStatus.RUNNING
    assert running.final_status is FinalStatus.RUNNING


def test_missing_evidence_is_reported_without_exception(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    completed = _run_success(scaffold, manifest)
    (scaffold.run_dir / "results_after_update.json").unlink()

    verification = verify_evidence_hashes(completed, scaffold.run_dir)
    assert verification.ok is False
    assert len(verification.failures) == 1
    failure = verification.failures[0]
    assert (failure.kind, failure.owner, failure.path, failure.issue) == (
        "stage_evidence",
        "transport",
        "results_after_update.json",
        "missing",
    )
    assert failure.actual_sha256 is None
    assert failure.actual_size_bytes is None
    assert all(
        check.ok
        for check in verification.checks
        if check.path != "results_after_update.json"
    )


def test_missing_input_is_reported_and_can_be_scoped_out(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    completed = _run_success(scaffold, manifest)
    (scaffold.run_dir / "input" / "model.step").unlink()

    verification = verify_evidence_hashes(completed, scaffold.run_dir)
    assert verification.ok is False
    assert len(verification.failures) == 1
    failure = verification.failures[0]
    assert (failure.kind, failure.owner, failure.path, failure.issue) == (
        "input",
        "model",
        "input/model.step",
        "missing",
    )

    stage_only = verify_evidence_hashes(
        completed, scaffold.run_dir, include_inputs=False
    )
    assert stage_only.ok is True
    assert len(stage_only.checks) == 7
    assert all(check.kind == "stage_evidence" for check in stage_only.checks)
    with pytest.raises(ManifestValidationError, match="同时为 False"):
        verify_evidence_hashes(
            completed,
            scaffold.run_dir,
            include_inputs=False,
            include_stage_evidence=False,
        )


def test_hash_tamper_is_detected_for_same_size_evidence(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    completed = _run_success(scaffold, manifest)
    target = scaffold.run_dir / "results.json"
    assert target.read_text(encoding="utf-8") == '{"value": 1}\n'
    tampered = b'{"value": 2}\n'
    assert len(tampered) == len(target.read_bytes())
    target.write_bytes(tampered)

    verification = verify_evidence_hashes(completed, scaffold.run_dir)
    assert verification.ok is False
    assert len(verification.failures) == 1
    failure = verification.failures[0]
    assert (failure.kind, failure.owner, failure.path, failure.issue) == (
        "stage_evidence",
        "transport",
        "results.json",
        "hash_mismatch",
    )
    assert failure.actual_sha256 == hashlib.sha256(tampered).hexdigest()
    assert failure.actual_sha256 != failure.expected_sha256
    assert failure.actual_size_bytes == failure.expected_size_bytes == len(tampered)
    stored = next(
        item
        for item in json.loads(completed.to_json())["stages"][1]["evidence"]
        if item["path"] == "results.json"
    )
    assert stored["sha256"] == failure.expected_sha256


def test_input_hash_tamper_is_detected_and_can_be_scoped_out(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    completed = _run_success(scaffold, manifest)
    target = scaffold.run_dir / "input" / "case.yaml"
    original = "case_id: manifest_demo\n"
    tampered = "case_id: manifest_dem0\n"
    assert len(tampered.encode("utf-8")) == len(original.encode("utf-8"))
    target.write_text(tampered, encoding="utf-8", newline="\n")

    verification = verify_evidence_hashes(completed, scaffold.run_dir)
    assert verification.ok is False
    assert len(verification.failures) == 1
    failure = verification.failures[0]
    assert (failure.kind, failure.owner, failure.path, failure.issue) == (
        "input",
        "case_yaml",
        "input/case.yaml",
        "hash_mismatch",
    )
    assert failure.actual_sha256 == hashlib.sha256(tampered.encode("utf-8")).hexdigest()
    assert verify_evidence_hashes(
        completed, scaffold.run_dir, include_inputs=False
    ).ok is True


def test_pending_to_terminal_is_invalid(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    _write(scaffold.run_dir / "logs" / "prepare.log", "ok\n")
    ref = evidence_ref(scaffold.run_dir, "logs/prepare.log")
    with pytest.raises(InvalidTransitionError, match="pending -> succeeded"):
        update_stage_status(
            manifest,
            "prepare",
            StageStatus.SUCCEEDED,
            returncode=0,
            evidence=[ref],
            at=_at(1),
        )
    with pytest.raises(InvalidTransitionError, match="pending -> failed"):
        finish_stage(
            manifest,
            "prepare",
            status=StageStatus.FAILED,
            returncode=1,
            at=_at(1),
        )
    assert manifest.final_status is FinalStatus.PENDING
    assert manifest.stages[0].status is StageStatus.PENDING


def test_terminal_stage_cannot_transition_again(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    _write(scaffold.run_dir / "logs" / "prepare.log", "ok\n")
    ref = evidence_ref(scaffold.run_dir, "logs/prepare.log")
    current = begin_stage(manifest, "prepare", at=_at(1))
    current = finish_stage(
        current,
        "prepare",
        status=StageStatus.SUCCEEDED,
        returncode=0,
        evidence=[ref],
        at=_at(2),
    )
    assert current.final_status is FinalStatus.RUNNING
    with pytest.raises(InvalidTransitionError, match="succeeded -> running"):
        begin_stage(current, "prepare", at=_at(3))
    with pytest.raises(InvalidTransitionError, match="succeeded -> failed"):
        update_stage_status(
            current, "prepare", StageStatus.FAILED, returncode=1, at=_at(3)
        )
    assert current.stages[0].status is StageStatus.SUCCEEDED


def test_same_status_transition_and_unknown_stage_are_rejected(tmp_path: Path) -> None:
    _, manifest = _new_run(tmp_path)
    running = begin_stage(manifest, "prepare", at=_at(1))
    with pytest.raises(InvalidTransitionError, match="running -> running"):
        update_stage_status(running, "prepare", StageStatus.RUNNING, at=_at(2))
    with pytest.raises(UnknownStageError, match="nope"):
        begin_stage(running, "nope", at=_at(2))
    with pytest.raises(ManifestValidationError, match="匹配"):
        begin_stage(running, "bad/name", at=_at(2))


def test_stages_must_start_in_declared_order(tmp_path: Path) -> None:
    _, manifest = _new_run(tmp_path)
    with pytest.raises(InvalidTransitionError, match="声明顺序"):
        begin_stage(manifest, "verify", at=_at(1))
    running = begin_stage(manifest, "prepare", at=_at(1))
    with pytest.raises(InvalidTransitionError, match="声明顺序"):
        begin_stage(running, "transport", at=_at(2))
    assert running.stages[0].status is StageStatus.RUNNING
    assert running.stages[1].status is StageStatus.PENDING
    assert running.final_status is FinalStatus.RUNNING


def test_finish_stage_rejects_nonterminal_outcome(tmp_path: Path) -> None:
    _, manifest = _new_run(tmp_path)
    running = begin_stage(manifest, "prepare", at=_at(1))
    with pytest.raises(InvalidTransitionError, match="finish_stage"):
        finish_stage(running, "prepare", status="running", at=_at(2))
    with pytest.raises(InvalidTransitionError, match="finish_stage"):
        finish_stage(running, "prepare", status=StageStatus.PENDING, at=_at(2))


def test_begin_and_finish_reject_misplaced_fields(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    _write(scaffold.run_dir / "logs" / "prepare.log", "ok\n")
    ref = evidence_ref(scaffold.run_dir, "logs/prepare.log")
    with pytest.raises(ManifestValidationError, match="returncode"):
        update_stage_status(
            manifest, "prepare", StageStatus.RUNNING, returncode=0, at=_at(1)
        )
    with pytest.raises(ManifestValidationError, match="evidence"):
        update_stage_status(
            manifest,
            "prepare",
            StageStatus.RUNNING,
            evidence=[ref],
            at=_at(1),
        )
    with pytest.raises(ManifestValidationError, match="command"):
        update_stage_status(manifest, "prepare", StageStatus.RUNNING, command=[], at=_at(1))
    running = begin_stage(manifest, "prepare", command=["python", "-V"], at=_at(1))
    with pytest.raises(ManifestValidationError, match="command"):
        update_stage_status(
            running,
            "prepare",
            StageStatus.SUCCEEDED,
            command=["late-command"],
            returncode=0,
            evidence=[ref],
            at=_at(2),
        )
    assert running.stages[0].status is StageStatus.RUNNING
    assert running.stages[0].command == ("python", "-V")


def test_succeeded_stage_rejects_nonzero_and_bool_returncodes(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    _write(scaffold.run_dir / "logs" / "prepare.log", "ok\n")
    ref = evidence_ref(scaffold.run_dir, "logs/prepare.log")
    running = begin_stage(manifest, "prepare", at=_at(1))
    for bad_returncode in (1, -1, True, False):
        with pytest.raises(ManifestValidationError, match="returncode"):
            finish_stage(
                running,
                "prepare",
                status=StageStatus.SUCCEEDED,
                returncode=bad_returncode,
                evidence=[ref],
                at=_at(2),
            )
    assert running.stages[0].status is StageStatus.RUNNING
    assert running.final_status is FinalStatus.RUNNING


def test_create_manifest_validates_ids_stages_and_inputs(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path)
    env = manifest.solver_environment
    inputs = manifest.inputs
    common = dict(
        case_id="manifest_demo",
        run_id="r01",
        operator="pytest-offline",
        inputs=inputs,
        solver_environment=env,
        now=T0,
    )
    with pytest.raises(ManifestValidationError, match="stage_names"):
        create_manifest(stage_names=[], **common)
    with pytest.raises(ManifestValidationError, match="重复"):
        create_manifest(stage_names=["prepare", "prepare"], **common)
    with pytest.raises(ManifestValidationError, match="stage_names"):
        create_manifest(stage_names="prepare", **common)
    with pytest.raises(ManifestValidationError, match="inputs"):
        create_manifest(stage_names=["prepare"], **{**common, "inputs": []})
    with pytest.raises(ManifestValidationError, match="重复"):
        create_manifest(
            stage_names=["prepare"],
            **{**common, "inputs": (inputs[0], inputs[0])},
        )
    with pytest.raises(ManifestValidationError, match="inputs"):
        create_manifest(stage_names=["prepare"], **{**common, "inputs": None})
    with pytest.raises(ManifestValidationError, match="case_id"):
        create_manifest(case_id="bad/id", stage_names=["prepare"], **{k: v for k, v in common.items() if k != "case_id"})
    with pytest.raises(ManifestValidationError, match="run_id"):
        create_manifest(run_id="bad id", stage_names=["prepare"], **{k: v for k, v in common.items() if k != "run_id"})
    with pytest.raises(ManifestValidationError, match="operator"):
        create_manifest(operator="   ", stage_names=["prepare"], **{k: v for k, v in common.items() if k != "operator"})
    with pytest.raises(ManifestValidationError, match="solver_environment"):
        create_manifest(
            stage_names=["prepare"],
            **{**common, "solver_environment": "not-an-environment"},
        )
    assert scaffold.run_dir.is_dir()


def test_timestamp_offsets_are_normalized_to_utc_and_naive_rejected(
    tmp_path: Path,
) -> None:
    scaffold, manifest = _new_run(tmp_path)
    plus_eight = timezone(timedelta(hours=8))
    offset_manifest = create_manifest(
        case_id="manifest_demo",
        run_id="r01",
        operator="pytest-offline",
        inputs=manifest.inputs,
        solver_environment=manifest.solver_environment,
        stage_names=("prepare",),
        now=datetime(2026, 12, 17, 16, 0, 0, tzinfo=plus_eight),
    )
    assert offset_manifest.created_at == "2026-12-17T08:00:00.000000Z"
    running = begin_stage(
        offset_manifest,
        "prepare",
        at="2026-12-17T08:00:01.500000+00:00",
    )
    assert running.updated_at == "2026-12-17T08:00:01.500000Z"
    assert running.stages[0].started_at == "2026-12-17T08:00:01.500000Z"
    with pytest.raises(ManifestValidationError, match="时区"):
        create_manifest(
            case_id="manifest_demo",
            run_id="r01",
            operator="pytest-offline",
            inputs=manifest.inputs,
            solver_environment=manifest.solver_environment,
            stage_names=("prepare",),
            now=datetime(2026, 12, 17, 8, 0, 0),
        )
    with pytest.raises(ManifestValidationError):
        begin_stage(offset_manifest, "prepare", at="not-a-timestamp")
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z", utc_now())
    assert scaffold.run_dir.is_dir()


def test_hash_helpers_and_missing_or_directory_rejections(tmp_path: Path) -> None:
    run_dir = tmp_path / "helper_run"
    run_dir.mkdir()
    payload = b"abc\n"
    file_path = _write(run_dir / "evidence.txt", "abc\n")
    assert sha256_file(file_path) == hashlib.sha256(payload).hexdigest()
    assert make_input_ref(run_dir, "case_yaml", "evidence.txt").sha256 == (
        hashlib.sha256(payload).hexdigest()
    )
    with pytest.raises(FileNotFoundError, match="文件不存在"):
        make_input_ref(run_dir, "case_yaml", "missing.yaml")
    with pytest.raises(FileNotFoundError, match="文件不存在"):
        evidence_ref(run_dir, "missing.log")
    directory = run_dir / "a_directory"
    directory.mkdir()
    with pytest.raises(IsADirectoryError, match="不是常规文件"):
        evidence_ref(run_dir, directory)
    with pytest.raises(IsADirectoryError, match="不是常规文件"):
        make_input_ref(run_dir, "model", directory)
    with pytest.raises(ManifestValidationError, match="role"):
        make_input_ref(run_dir, "bad/role", "evidence.txt")
    with pytest.raises(ManifestValidationError, match="paths"):
        collect_evidence(run_dir, "evidence.txt")
    with pytest.raises(ManifestValidationError, match="重复"):
        collect_evidence(run_dir, ["evidence.txt", file_path])


def test_path_traversal_and_invalid_references_are_rejected(tmp_path: Path) -> None:
    for bad_path in ("../escape.txt", "a/../../escape", ".", "", "C:relative.txt"):
        with pytest.raises(ManifestValidationError):
            InputRef(role="case_yaml", path=bad_path, sha256=SHA_ZERO)
        with pytest.raises(ManifestValidationError):
            EvidenceRef(path=bad_path, sha256=SHA_ZERO)

    normalized = InputRef(
        role="case_yaml", path=r"input\case.yaml", sha256=SHA_ZERO.upper()
    )
    assert normalized.path == "input/case.yaml"
    assert normalized.sha256 == SHA_ZERO
    assert normalized.size_bytes is None
    for bad_sha in ("0" * 63, "g" * 64, "", 123, None):
        with pytest.raises(ManifestValidationError, match="SHA-256"):
            InputRef(role="case_yaml", path="a.yaml", sha256=bad_sha)
        with pytest.raises(ManifestValidationError, match="SHA-256"):
            EvidenceRef(path="a.log", sha256=bad_sha)
    for bad_size in (-1, True, 1.0, "1"):
        with pytest.raises(ManifestValidationError, match="size_bytes"):
            InputRef(role="case_yaml", path="a.yaml", sha256=SHA_ZERO, size_bytes=bad_size)
        with pytest.raises(ManifestValidationError, match="size_bytes"):
            EvidenceRef(path="a.log", sha256=SHA_ZERO, size_bytes=bad_size)
    assert tmp_path.is_dir()


def test_external_input_is_recorded_absolute_and_verified(tmp_path: Path) -> None:
    scaffold = create_run_scaffold(tmp_path / "run_external")
    _write(scaffold.input_dir / "case.yaml", "case_id: external\n")
    external_materials = _write(tmp_path / "external_materials.yaml", "materials: []\n")
    external_ref = make_input_ref(
        scaffold.run_dir, "material_config", external_materials
    )
    assert external_ref.path == external_materials.resolve().as_posix()
    assert Path(external_ref.path).is_absolute()
    case_ref = make_input_ref(scaffold.run_dir, "case_yaml", "input/case.yaml")
    manifest = create_manifest(
        case_id="external_demo",
        run_id="r01",
        operator="pytest-offline",
        inputs=(external_ref, case_ref),
        solver_environment=build_solver_environment(AWP_ROOT, {"PyYAML": "6.0.4"}),
        stage_names=("prepare",),
        now=T0,
    )
    assert verify_evidence_hashes(manifest, scaffold.run_dir).ok is True
    external_materials.write_text("materials: [tampered]\n", encoding="utf-8")
    verification = verify_evidence_hashes(manifest, scaffold.run_dir)
    assert verification.ok is False
    assert verification.failures[0].owner == "material_config"
    assert verification.failures[0].issue == "hash_mismatch"


def test_capture_solver_environment_uses_injected_env_and_sorts_packages() -> None:
    versions = {
        "ansys-workbench-core": "0.15.0",
        "ansys-mechanical-core": "0.13.5",
        "ansys-tools-common": "0.5.4",
    }
    seen: list[str] = []

    def lookup(name: str) -> str:
        seen.append(name)
        return versions[name]

    environment = capture_solver_environment(
        environ={"AWP_ROOT252": AWP_ROOT},
        package_names=(
            "ansys-workbench-core",
            "ansys-mechanical-core",
            "ansys-tools-common",
        ),
        version_lookup=lookup,
    )
    assert environment.awp_root252 == str(Path(AWP_ROOT))
    assert [item.name for item in environment.package_versions] == [
        "ansys-mechanical-core",
        "ansys-tools-common",
        "ansys-workbench-core",
    ]
    assert [item.version for item in environment.package_versions] == [
        "0.13.5",
        "0.5.4",
        "0.15.0",
    ]
    assert sorted(seen) == sorted(versions)
    assert environment.to_dict() == {
        "awp_root252": str(Path(AWP_ROOT)),
        "package_versions": [
            {"name": "ansys-mechanical-core", "version": "0.13.5"},
            {"name": "ansys-tools-common", "version": "0.5.4"},
            {"name": "ansys-workbench-core", "version": "0.15.0"},
        ],
    }


def test_capture_solver_environment_default_marks_missing_package(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_version(name: str) -> str:
        if name == "missing-dist":
            raise rm.importlib.metadata.PackageNotFoundError(name)
        return "1.2.3"

    monkeypatch.setattr(rm.importlib.metadata, "version", fake_version)
    environment = capture_solver_environment(
        environ={"AWP_ROOT252": AWP_ROOT},
        package_names=("missing-dist", "present-dist"),
    )
    assert [(item.name, item.version) for item in environment.package_versions] == [
        ("missing-dist", rm.NOT_INSTALLED),
        ("present-dist", "1.2.3"),
    ]


def test_capture_solver_environment_validates_awp_and_package_names() -> None:
    for environ in ({}, {"AWP_ROOT252": "   "}, {"AWP_ROOT252": None}):
        with pytest.raises(ManifestValidationError, match="AWP_ROOT252"):
            capture_solver_environment(
                environ=environ,  # type: ignore[arg-type]
                version_lookup=lambda name: "1.0",
            )
    with pytest.raises(ManifestValidationError, match="绝对路径"):
        capture_solver_environment(
            environ={"AWP_ROOT252": "relative/v252"},
            version_lookup=lambda name: "1.0",
        )
    with pytest.raises(ManifestValidationError, match="package_names"):
        capture_solver_environment(
            environ={"AWP_ROOT252": AWP_ROOT},
            package_names=(),
            version_lookup=lambda name: "1.0",
        )
    with pytest.raises(ManifestValidationError, match="package_names"):
        capture_solver_environment(
            environ={"AWP_ROOT252": AWP_ROOT},
            package_names="single-name",
            version_lookup=lambda name: "1.0",
        )
    with pytest.raises(ManifestValidationError, match="重复"):
        build_solver_environment(
            AWP_ROOT, {"ansys-workbench-core": "0.15.0", "ANSYS-WORKBENCH-CORE": "0.15.0"}
        )
    with pytest.raises(ManifestValidationError, match="不能为空"):
        build_solver_environment(AWP_ROOT, {})


def test_atomic_write_json_is_canonical_and_keeps_old_file_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "data.json"
    payload = {"b": 1, "a": {"z": True, "y": [2, 1]}}
    atomic_write_json(target, payload)
    text = target.read_text(encoding="utf-8")
    assert text == canonical_json(payload)
    assert text.endswith("\n")
    assert list(json.loads(text).keys()) == ["a", "b"]

    atomic_write_json(target, {"a": "replacement"})
    assert target.read_text(encoding="utf-8") == canonical_json({"a": "replacement"})
    original = target.read_bytes()

    def fail_replace(src: object, dst: object) -> None:
        raise OSError("simulated atomic replace failure")

    monkeypatch.setattr(rm.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated atomic replace failure"):
        atomic_write_json(target, {"a": "must-not-appear"})
    assert target.read_bytes() == original
    assert list(tmp_path.glob(".data.json.*.tmp")) == []
    with pytest.raises(ManifestValidationError, match="JSON 序列化失败"):
        atomic_write_json(target, {"bad": float("nan")})
    assert target.read_bytes() == original


def test_deterministic_serialization_is_independent_of_input_order(
    tmp_path: Path,
) -> None:
    _, manifest = _new_run(tmp_path)
    text = manifest.to_json()
    assert text == manifest.to_json()
    assert text.endswith("\n")
    parsed = json.loads(text)
    assert list(parsed.keys()) == sorted(parsed.keys())
    assert [item["role"] for item in parsed["inputs"]] == [
        "case_yaml",
        "material_config",
        "model",
    ]
    assert [item["name"] for item in parsed["solver_environment"]["package_versions"]] == [
        "ansys-mechanical-core",
        "ansys-workbench-core",
        "PyYAML",
    ]

    reordered = copy.deepcopy(manifest.to_dict())
    reordered["inputs"] = list(reversed(reordered["inputs"]))
    reordered["solver_environment"]["package_versions"] = list(
        reversed(reordered["solver_environment"]["package_versions"])
    )
    same = RunManifest.from_dict(reordered)
    assert same.to_json() == text
    assert RunManifest.from_json(text).to_json() == text


def test_deterministic_serialization_canonicalizes_stage_evidence_order(
    tmp_path: Path,
) -> None:
    scaffold, manifest = _new_run(tmp_path)
    completed = _run_success(scaffold, manifest)
    text = completed.to_json()
    reordered = copy.deepcopy(completed.to_dict())
    reordered["stages"][1]["evidence"] = list(
        reversed(reordered["stages"][1]["evidence"])
    )
    same = RunManifest.from_dict(reordered)
    assert same.to_json() == text
    assert [item.path for item in same.stages[1].evidence] == sorted(
        item.path for item in same.stages[1].evidence
    )


def test_loaded_manifest_can_continue_forward_transitions(tmp_path: Path) -> None:
    scaffold, manifest = _new_run(tmp_path, stages=("prepare", "verify"))
    write_manifest_atomic(scaffold.run_dir, manifest)
    loaded = load_manifest(scaffold.run_dir)

    _write(scaffold.run_dir / "logs" / "prepare.log", "ok\n")
    current = begin_stage(
        loaded,
        "prepare",
        command=["python", "-m", "cae_auto.prepare"],
        at=_at(1),
    )
    write_manifest_atomic(scaffold.run_dir, current)
    reloaded = load_manifest(scaffold.run_dir)
    assert reloaded.final_status is FinalStatus.RUNNING
    assert reloaded.stages[0].status is StageStatus.RUNNING

    current = finish_stage(
        reloaded,
        "prepare",
        status=StageStatus.SUCCEEDED,
        returncode=0,
        evidence=[evidence_ref(scaffold.run_dir, "logs/prepare.log")],
        at=_at(2),
    )
    _write(scaffold.run_dir / "logs" / "verify.log", "ok\n")
    current = begin_stage(current, "verify", at=_at(3))
    current = finish_stage(
        current,
        "verify",
        status=StageStatus.SUCCEEDED,
        returncode=0,
        evidence=[evidence_ref(scaffold.run_dir, "logs/verify.log")],
        at=_at(4),
    )
    write_manifest_atomic(scaffold.run_dir, current)
    final = load_manifest(scaffold.run_dir)
    assert final.final_status is FinalStatus.SUCCEEDED
    assert verify_evidence_hashes(final, scaffold.run_dir).ok is True


def test_from_dict_rejects_unknown_schema_and_inconsistent_states(
    tmp_path: Path,
) -> None:
    scaffold, manifest = _new_run(tmp_path, stages=("prepare",))
    _write(scaffold.run_dir / "logs" / "prepare.log", "ok\n")
    ref = evidence_ref(scaffold.run_dir, "logs/prepare.log")
    completed = finish_stage(
        begin_stage(manifest, "prepare", at=_at(1)),
        "prepare",
        status=StageStatus.SUCCEEDED,
        returncode=0,
        evidence=[ref],
        at=_at(2),
    )
    good = completed.to_dict()

    bad_schema = {**good, "schema_version": 2}
    with pytest.raises(ManifestValidationError, match="schema_version"):
        RunManifest.from_dict(bad_schema)
    with pytest.raises(ManifestValidationError, match="schema_version"):
        RunManifest.from_dict({**good, "schema_version": True})
    with pytest.raises(ManifestValidationError, match="未知字段"):
        RunManifest.from_dict({**good, "extra": 1})
    with pytest.raises(ManifestValidationError, match="缺失字段"):
        RunManifest.from_dict({k: v for k, v in good.items() if k != "operator"})
    with pytest.raises(ManifestValidationError, match="final_status=pending"):
        RunManifest.from_dict({**good, "final_status": "pending"})
    with pytest.raises(ManifestValidationError, match="final_status"):
        RunManifest.from_dict({**good, "final_status": "running"})
    with pytest.raises(ManifestValidationError, match="final_status"):
        RunManifest.from_dict({**good, "final_status": "bogus"})

    bad_returncode = copy.deepcopy(good)
    bad_returncode["stages"][0]["returncode"] = 1
    with pytest.raises(ManifestValidationError, match="returncode"):
        RunManifest.from_dict(bad_returncode)
    pending_as_success = copy.deepcopy(manifest.to_dict())
    pending_as_success["final_status"] = "succeeded"
    with pytest.raises(ManifestValidationError, match="final_status=succeeded"):
        RunManifest.from_dict(pending_as_success)
    failed_without_marker = copy.deepcopy(good)
    failed_without_marker["final_status"] = "failed"
    with pytest.raises(ManifestValidationError, match="final_status=failed"):
        RunManifest.from_dict(failed_without_marker)
    running_with_all_succeeded = copy.deepcopy(good)
    running_with_all_succeeded["stages"][0]["status"] = "succeeded"
    running_with_all_succeeded["final_status"] = "running"
    with pytest.raises(ManifestValidationError, match="final_status"):
        RunManifest.from_dict(running_with_all_succeeded)
    extra_stage_after_success = copy.deepcopy(good)
    extra_stage = copy.deepcopy(good["stages"][0])
    extra_stage["name"] = "late"
    extra_stage["status"] = "pending"
    extra_stage["command"] = None
    extra_stage["returncode"] = None
    extra_stage["evidence"] = []
    extra_stage["started_at"] = None
    extra_stage["ended_at"] = None
    extra_stage_after_success["stages"].append(extra_stage)
    extra_stage_after_success["final_status"] = "succeeded"
    with pytest.raises(ManifestValidationError, match="final_status=succeeded"):
        RunManifest.from_dict(extra_stage_after_success)


def test_from_dict_rejects_malformed_nested_fields(tmp_path: Path) -> None:
    _, manifest = _new_run(tmp_path)
    good = manifest.to_dict()

    cases: list[tuple[dict, str]] = []
    bad = copy.deepcopy(good)
    bad["inputs"] = {}
    cases.append((bad, "inputs 必须是数组"))
    bad = copy.deepcopy(good)
    bad["inputs"][0]["sha256"] = "not-a-sha"
    cases.append((bad, "SHA-256"))
    bad = copy.deepcopy(good)
    del bad["inputs"][0]["path"]
    cases.append((bad, "缺失字段"))
    bad = copy.deepcopy(good)
    bad["solver_environment"]["package_versions"][0]["version"] = None
    cases.append((bad, "version"))
    bad = copy.deepcopy(good)
    bad["stages"][0]["status"] = "sleeping"
    cases.append((bad, "非法阶段状态"))
    bad = copy.deepcopy(good)
    bad["stages"][0]["evidence"] = {}
    cases.append((bad, "evidence 必须是数组"))
    bad = copy.deepcopy(good)
    bad["stages"][0]["command"] = "not-a-list"
    cases.append((bad, "command"))
    bad = copy.deepcopy(good)
    bad["stages"][0]["returncode"] = True
    cases.append((bad, "returncode"))
    bad = copy.deepcopy(good)
    bad["inputs"][0]["size_bytes"] = -1
    cases.append((bad, "size_bytes"))

    for payload, match in cases:
        with pytest.raises(ManifestValidationError, match=match):
            RunManifest.from_dict(payload)
    with pytest.raises(ManifestValidationError, match="语法错误"):
        RunManifest.from_json("{")
    with pytest.raises(ManifestValidationError, match="顶层"):
        RunManifest.from_json("[]")


def test_write_manifest_atomic_requires_existing_run_dir(tmp_path: Path) -> None:
    _, manifest = _new_run(tmp_path)
    with pytest.raises(FileNotFoundError, match="run_dir"):
        write_manifest_atomic(tmp_path / "missing_run", manifest)
    with pytest.raises(FileNotFoundError, match="父目录"):
        atomic_write_json(tmp_path / "missing_dir" / "data.json", {"a": 1})
    assert not (tmp_path / "missing_dir").exists()
