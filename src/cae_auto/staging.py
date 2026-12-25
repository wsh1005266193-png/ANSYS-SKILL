"""Input staging helpers for the unified pipeline (v1.2.x hardening).

The helpers copy/freeze the exact bytes used by a run into the run directory
and verify hashes on the copies themselves, so a source file cannot change
between validation and solver launch.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping


class StagingError(ValueError):
    """Raised when a staged copy cannot be verified against expected inputs."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


@dataclass(frozen=True)
class StagedInputs:
    input_dir: Path
    case_snapshot: Path
    case_sha256: str
    inventory_snapshot: Path | None
    inventory_sha256: str | None
    geometry_snapshot: Path | None
    geometry_sha256: str | None
    source_geometry_sha256: str | None
    geometry_source_changed: bool
    extra_files: Mapping[str, tuple[Path, str]] = field(default_factory=dict)

    def input_hashes(self) -> dict[str, str | None]:
        return {
            "case_sha256": self.case_sha256,
            "inventory_sha256": self.inventory_sha256,
            "model_sha256": self.geometry_sha256,
        }


def stage_run_inputs(
    run_dir: str | Path,
    *,
    case_bytes: bytes,
    inventory_bytes: bytes | None = None,
    geometry_file: str | Path | None = None,
    expected_model_sha256: str | None = None,
    extra_files: Mapping[str, tuple[str, bytes]] | None = None,
) -> StagedInputs:
    """Write immutable input copies into ``run_dir/input`` and verify copies.

    ``expected_model_sha256`` is compared against the SHA-256 of the *staged
    copy* (not the source), eliminating the validate-then-copy race.
    """

    directory = Path(run_dir).resolve()
    input_dir = directory / "input"
    input_dir.mkdir(parents=True, exist_ok=False)
    used_names = {"case_snapshot.yaml"}
    if inventory_bytes is not None:
        used_names.add("inventory_snapshot.json")

    case_snapshot = input_dir / "case_snapshot.yaml"
    case_snapshot.write_bytes(case_bytes)
    case_sha = _sha256_bytes(case_bytes)

    inv_snapshot: Path | None = None
    inv_sha: str | None = None
    if inventory_bytes is not None:
        inv_snapshot = input_dir / "inventory_snapshot.json"
        inv_snapshot.write_bytes(inventory_bytes)
        inv_sha = _sha256_bytes(inventory_bytes)

    geometry_snapshot: Path | None = None
    geometry_sha: str | None = None
    source_geometry_sha: str | None = None
    geometry_source_changed = False
    if geometry_file is not None:
        source = Path(geometry_file).resolve()
        if not source.is_file():
            raise StagingError(f"geometry_file 不存在: {source}")
        source_geometry_sha = _sha256_file(source)
        staged_name = (
            source.name
            if source.name.isascii() and source.name not in used_names
            else f"model{source.suffix.lower()}"
        )
        if staged_name in used_names:
            raise StagingError(f"几何快照文件名与已暂存输入冲突: {staged_name}")
        used_names.add(staged_name)
        geometry_snapshot = input_dir / staged_name
        # copyfile then hash the COPY: a reader that changes the source during
        # copy cannot make the staged bytes silently differ from the inventory.
        shutil.copyfile(source, geometry_snapshot)
        geometry_sha = _sha256_file(geometry_snapshot)
        after_copy_source_sha = _sha256_file(source)
        geometry_source_changed = after_copy_source_sha != source_geometry_sha
        if expected_model_sha256:
            expected = expected_model_sha256.strip().lower()
            if geometry_sha != expected:
                try:
                    (directory / "FAILED").write_text(
                        "staged model SHA-256 mismatch: "
                        f"expected={expected} staged={geometry_sha} source={source_geometry_sha}\n",
                        encoding="utf-8",
                    )
                except OSError:
                    pass
                raise StagingError(
                    "输入模型副本 SHA-256 与盘点不一致: "
                    f"expected={expected} staged={geometry_sha} source={source_geometry_sha}"
                )
            if geometry_source_changed:
                try:
                    (directory / "FAILED").write_text(
                        "source geometry changed during copy: "
                        f"before={source_geometry_sha} after={after_copy_source_sha} staged={geometry_sha}\n",
                        encoding="utf-8",
                    )
                except OSError:
                    pass
                raise StagingError(
                    "复制期间源模型发生变化，副本与盘点不一致: "
                    f"expected={expected} staged={geometry_sha} source_before={source_geometry_sha} "
                    f"source_after={after_copy_source_sha}"
                )

    extra_refs: dict[str, tuple[Path, str]] = {}
    for role, (filename, data) in (extra_files or {}).items():
        if not isinstance(role, str) or not role:
            raise StagingError(f"extra input role 非法: {role!r}")
        if (
            not isinstance(filename, str)
            or not filename.strip()
            or Path(filename).name != filename
            or filename in used_names
        ):
            raise StagingError(f"extra input 文件名非法或冲突: {filename!r}")
        used_names.add(filename)
        target = input_dir / filename
        target.write_bytes(data)
        extra_refs[role] = (target, _sha256_bytes(data))

    return StagedInputs(
        input_dir=input_dir,
        case_snapshot=case_snapshot,
        case_sha256=case_sha,
        inventory_snapshot=inv_snapshot,
        inventory_sha256=inv_sha,
        geometry_snapshot=geometry_snapshot,
        geometry_sha256=geometry_sha,
        source_geometry_sha256=source_geometry_sha,
        geometry_source_changed=geometry_source_changed,
        extra_files=extra_refs,
    )
