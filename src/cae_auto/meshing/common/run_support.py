"""Shared run-directory, manifest and artifact helpers for mesh-only runs."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from cae_auto import __version__
from cae_auto.run_manifest import (
    begin_stage,
    capture_solver_environment,
    collect_evidence,
    create_manifest,
    finish_stage,
    make_input_ref,
    verify_evidence_hashes,
    write_manifest_atomic,
)

TOOL_NAME = "cae-auto-mesh"
_NAME_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_GEOMETRY_SUFFIXES = {".step", ".stp", ".x_t", ".x_b", ".parasolid", ".igs", ".iges", ".sat", ".sldprt", ".sldasm"}


def _validate_name(name: Any, label: str) -> str:
    if not isinstance(name, str) or not _NAME_PATTERN.match(name):
        raise ValueError(
            f"{label} 必须匹配 [A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}"
        )
    if ".." in name or name.endswith("."):
        raise ValueError(f"{label} 不得包含连续点 '..' 或以 '.' 结尾: {name!r}")
    stem = name.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"{label} 不得使用 Windows 保留设备名: {name!r}")
    return name


def validate_run_id(run_id: str) -> str:
    return _validate_name(run_id, "run_id")


def validate_case_id(case_id: str) -> str:
    return _validate_name(case_id, "case_id")


def ensure_ascii_path(path: str | Path, label: str) -> Path:
    resolved = Path(path).resolve()
    if not str(resolved).isascii():
        raise ValueError(f"{label} 必须为 ASCII 路径: {resolved}")
    return resolved


def new_run_dir(run_root: str | Path, case_id: str, run_id: str) -> Path:
    validate_case_id(case_id)
    validate_run_id(run_id)
    root = ensure_ascii_path(run_root, "run_root")
    run_dir = root / case_id / run_id
    if not str(run_dir).isascii():
        raise ValueError(f"run dir 必须为 ASCII: {run_dir}")
    if run_dir.exists():
        raise FileExistsError(f"拒绝复用已有运行目录: {run_dir}")
    return run_dir


def atomic_write_bytes(path: str | Path, data: bytes) -> Path:
    """Write bytes atomically: same-directory temp + fsync + ``os.replace``.

    On any failure the temp file is removed and an existing target is left
    untouched, so evidence files never contain half-written content.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, target)
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    return target


def atomic_write_text(path: str | Path, text: str, *, encoding: str = "utf-8") -> Path:
    return atomic_write_bytes(path, text.encode(encoding))


def write_json(path: str | Path, payload: Any) -> Path:
    """Atomically write strict JSON (NaN/Infinity rejected, fsync + replace)."""
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False, allow_nan=False) + "\n"
    return atomic_write_text(path, text, encoding="utf-8")


def snapshot_inputs(
    run_dir: str | Path,
    *,
    spec_source: str | Path,
    inventory_path: str | Path | None = None,
    spec_bytes: bytes | None = None,
    inventory_bytes: bytes | None = None,
) -> None:
    """Write the spec/inventory used for this run into ``run_dir/input`` atomically.

    When ``spec_bytes``/``inventory_bytes`` are supplied (captured before the
    ANSYS launch) the snapshot is exactly the content that was planned on,
    even if the source file changes while Workbench runs.
    """
    input_dir = Path(run_dir) / "input"
    input_dir.mkdir(parents=True, exist_ok=True)
    spec_data = (
        spec_bytes
        if spec_bytes is not None
        else Path(spec_source).resolve().read_bytes()
    )
    atomic_write_bytes(input_dir / "mesh_spec_snapshot.yaml", spec_data)
    if inventory_path is not None:
        inventory_data = (
            inventory_bytes
            if inventory_bytes is not None
            else Path(inventory_path).resolve().read_bytes()
        )
        atomic_write_bytes(input_dir / "inventory_snapshot.json", inventory_data)


def _input_role(name: str) -> str:
    lower = name.lower()
    if lower == "mesh_spec_snapshot.yaml":
        return "mesh_spec"
    if lower == "inventory_snapshot.json":
        return "inventory"
    if Path(lower).suffix in _GEOMETRY_SUFFIXES:
        return "geometry"
    return "aux_input"


def finalize_manifest(
    run_dir: str | Path,
    *,
    case_id: str,
    run_id: str,
    stage_name: str,
    command: Sequence[str] | str | None,
    stage_status: str,
    returncode: int | None,
    timed_out: bool = False,
    evidence_names: Sequence[str] = (),
    operator: str = "cae-auto meshing",
) -> dict[str, Any]:
    """Hash inputs/evidence and write the RunManifest (``run_manifest.json``).

    ``stage_status`` is the mesh outcome status (succeeded / quality_failed /
    failed). Only ``succeeded`` is recorded as a succeeded stage; a mesh that
    generated but failed quality gates or control verification is recorded as
    a failed stage so the manifest can never overstate acceptance.
    """
    run = Path(run_dir).resolve()
    inputs = []
    input_dir = run / "input"
    if input_dir.is_dir():
        for path in sorted(input_dir.iterdir()):
            if path.is_file():
                inputs.append(make_input_ref(run, _input_role(path.name), path))
    existing_evidence = [name for name in evidence_names if (run / name).is_file()]
    evidence_refs = collect_evidence(run, existing_evidence)
    manifest = create_manifest(
        case_id=case_id,
        run_id=run_id,
        operator=operator,
        inputs=inputs,
        solver_environment=capture_solver_environment(),
        stage_names=(stage_name,),
        tool_name=TOOL_NAME,
        tool_version=__version__,
    )
    manifest = begin_stage(manifest, stage_name, command=command)
    if timed_out:
        status = "timed_out"
    elif stage_status == "succeeded":
        status = "succeeded"
    else:
        status = "failed"
    manifest = finish_stage(
        manifest,
        stage_name,
        status=status,
        returncode=returncode,
        evidence=evidence_refs,
    )
    manifest_path = write_manifest_atomic(run, manifest)
    verification = verify_evidence_hashes(manifest, run)
    return {
        "manifest_path": str(manifest_path),
        "manifest_verified": bool(verification.ok),
        "manifest_check_count": len(verification.checks),
        "manifest_failures": [check.to_dict() for check in verification.failures],
        "manifest_stage_status": status,
    }


def manifest_failure_reason(manifest_info: Mapping[str, Any]) -> str | None:
    """Describe why manifest verification failed, or return None when verified."""
    if manifest_info.get("manifest_verified"):
        return None
    failures = manifest_info.get("manifest_failures")
    details: list[str] = []
    if isinstance(failures, Sequence) and not isinstance(failures, (str, bytes)):
        for item in failures:
            if isinstance(item, Mapping):
                details.append(
                    "{kind}:{path} ({issue})".format(
                        kind=item.get("kind", "check"),
                        path=item.get("path", "?"),
                        issue=item.get("issue", "unknown"),
                    )
                )
    if not details:
        details = ["unknown verification failure"]
    return "RunManifest 证据验签失败: " + "; ".join(details[:5])


def failed_manifest_info(run_dir: str | Path, exc: BaseException) -> dict[str, Any]:
    """Manifest summary for a run whose manifest finalization raised."""
    return {
        "manifest_path": str(Path(run_dir) / "run_manifest.json"),
        "manifest_verified": False,
        "manifest_check_count": 0,
        "manifest_failures": [
            {
                "kind": "manifest",
                "owner": "",
                "path": "run_manifest.json",
                "ok": False,
                "issue": f"{type(exc).__name__}: {exc}",
            }
        ],
        "manifest_stage_status": "failed",
    }


def discard_partial_run_dir(run_dir: str | Path) -> bool:
    """Remove a fresh run dir staged before launch when the solver never started.

    Only directories holding this tool's pre-launch scaffolding and no
    post-launch artifacts are removed, so an existing or real evidence run
    directory is never deleted.
    """
    path = Path(run_dir)
    try:
        if not path.is_dir():
            return False
        if any(
            (path / name).exists()
            for name in (
                "proj",
                "DONE",
                "FAILED",
                "journal_log.txt",
                "mesh_mechanical_result.json",
                "mesh_study_mechanical.json",
            )
        ):
            return False
        if not ((path / "mech_setup.py").is_file() and (path / "journal.wbjn").is_file()):
            return False
        shutil.rmtree(path)
        return True
    except OSError:
        return False
