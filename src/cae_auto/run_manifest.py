"""Versioned run manifest and evidence hashing for CAE-AUTO.

This module is offline infrastructure: it records run identity, input hashes,
solver environment identity, forward-only stage transitions and SHA-256
evidence references. It never launches Workbench or Mechanical and never
interprets solver numerics.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path, PureWindowsPath
from types import MappingProxyType
from typing import Any

from . import __version__ as _PACKAGE_VERSION

SCHEMA_VERSION = 1
MANIFEST_FILENAME = "run_manifest.json"
TOOL_NAME = "cae-auto"
TOOL_VERSION = _PACKAGE_VERSION
NOT_INSTALLED = "NOT_INSTALLED"
HASH_CHUNK_SIZE = 1024 * 1024


_SOURCE_REVISION_CACHE: dict[str, Any] | None = None


def capture_source_revision(
    *, evidence_origin_version: str | None = None
) -> dict[str, Any]:
    """Capture git/source provenance once per process for RunManifest.source_revision.

    Missing git or a non-git checkout is recorded as ``status="git_unavailable"``
    instead of failing the run; package/tool versions are always included.
    """
    global _SOURCE_REVISION_CACHE
    if _SOURCE_REVISION_CACHE is None:
        repo_root = Path(__file__).resolve().parents[2]
        head: str | None = None
        tag: str | None = None
        dirty: bool | None = None
        try:
            head_proc = subprocess.run(
                ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            if head_proc.returncode == 0 and head_proc.stdout.strip():
                head = head_proc.stdout.strip()
            status_proc = subprocess.run(
                ["git", "-C", str(repo_root), "status", "--porcelain"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            if status_proc.returncode == 0:
                dirty = bool(status_proc.stdout.strip())
            tag_proc = subprocess.run(
                ["git", "-C", str(repo_root), "describe", "--tags", "--exact-match", "HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            if tag_proc.returncode == 0 and tag_proc.stdout.strip():
                tag = tag_proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            head = None
        _SOURCE_REVISION_CACHE = {
            "git_head": head,
            "git_tag": tag,
            "git_dirty": dirty,
            "package_version": _PACKAGE_VERSION,
            "tool_name": TOOL_NAME,
            "tool_version": TOOL_VERSION,
            "status": "captured" if head else "git_unavailable",
        }
    result = dict(_SOURCE_REVISION_CACHE)
    if evidence_origin_version is not None:
        result["evidence_origin_version"] = str(evidence_origin_version)
    return result

INPUT_ROLE_CASE_YAML = "case_yaml"
INPUT_ROLE_MODEL = "model"
INPUT_ROLE_MATERIAL_CONFIG = "material_config"
RECOMMENDED_INPUT_ROLES = (
    INPUT_ROLE_CASE_YAML,
    INPUT_ROLE_MODEL,
    INPUT_ROLE_MATERIAL_CONFIG,
)

DEFAULT_PACKAGE_NAMES = (
    "ansys-mechanical-core",
    "ansys-workbench-core",
    "ansys-tools-common",
    "ansys-tools-path",
)

_CASE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ManifestValidationError(ValueError):
    """Raised when manifest input, state, or serialized data is invalid."""


class InvalidTransitionError(ManifestValidationError):
    """Raised when a stage status change is not a permitted forward step."""


class UnknownStageError(ManifestValidationError):
    """Raised when a stage name is not declared in the manifest."""


class FinalStatus(str, Enum):
    """Overall run state; the last three values are terminal."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


class StageStatus(str, Enum):
    """Per-stage state."""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"


TERMINAL_STAGE_STATUSES = frozenset(
    {StageStatus.SUCCEEDED, StageStatus.FAILED, StageStatus.TIMED_OUT}
)
TERMINAL_FINAL_STATUSES = frozenset(
    {FinalStatus.SUCCEEDED, FinalStatus.FAILED, FinalStatus.TIMED_OUT}
)

STAGE_TRANSITIONS: Mapping[StageStatus, frozenset[StageStatus]] = MappingProxyType(
    {
        StageStatus.PENDING: frozenset({StageStatus.RUNNING}),
        StageStatus.RUNNING: frozenset(
            {StageStatus.SUCCEEDED, StageStatus.FAILED, StageStatus.TIMED_OUT}
        ),
        StageStatus.SUCCEEDED: frozenset(),
        StageStatus.FAILED: frozenset(),
        StageStatus.TIMED_OUT: frozenset(),
    }
)


def _enum_text(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _require_text(value: Any, field: str, *, max_len: int = 256) -> str:
    if not isinstance(value, str):
        raise ManifestValidationError(
            f"{field} 必须是字符串，实际为 {type(value).__name__}"
        )
    text = value.strip()
    if not text:
        raise ManifestValidationError(f"{field} 不能为空，实际为 {value!r}")
    if "\x00" in text:
        raise ManifestValidationError(f"{field} 不能包含 NUL 字符")
    if len(text) > max_len:
        raise ManifestValidationError(
            f"{field} 长度必须 <= {max_len}，实际为 {len(text)}"
        )
    return text


def _require_pattern(value: Any, field: str, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ManifestValidationError(
            f"{field} 必须匹配 {pattern.pattern}，实际为 {value!r}"
        )
    return value


def _require_case_id(value: Any) -> str:
    return _require_pattern(value, "case_id", _CASE_ID_RE)


def _require_run_id(value: Any) -> str:
    return _require_pattern(value, "run_id", _RUN_ID_RE)


def _require_stage_name(value: Any, field: str = "stage_name") -> str:
    return _require_pattern(value, field, _NAME_RE)


def _require_role(value: Any) -> str:
    return _require_pattern(value, "inputs.role", _NAME_RE)


def _require_sha256(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ManifestValidationError(
            f"{field} 必须是 64 位十六进制 SHA-256 字符串，实际为 {type(value).__name__}"
        )
    text = value.strip().lower()
    if not _SHA256_RE.fullmatch(text):
        raise ManifestValidationError(
            f"{field} 必须是 64 位十六进制 SHA-256 字符串，实际为 {value!r}"
        )
    return text


def _require_optional_int(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ManifestValidationError(
            f"{field} 必须是 int 或 None，实际为 {type(value).__name__}: {value!r}"
        )
    return value


def _require_optional_size(value: Any, field: str) -> int | None:
    size = _require_optional_int(value, field)
    if size is not None and size < 0:
        raise ManifestValidationError(f"{field} 必须 >= 0，实际为 {size}")
    return size


def _format_utc(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ManifestValidationError(
            f"时间戳必须为带时区的 UTC/offset-aware datetime，实际为 {moment!r}"
        )
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _coerce_utc(value: Any, field: str) -> str:
    if isinstance(value, datetime):
        return _format_utc(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ManifestValidationError(f"{field} 不能为空时间戳")
        normalized = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ManifestValidationError(
                f"{field} 不是合法 ISO-8601 时间戳: {value!r}"
            ) from exc
        return _format_utc(parsed)
    raise ManifestValidationError(
        f"{field} 必须是 UTC ISO-8601 字符串或 datetime，实际为 {type(value).__name__}"
    )


def _stamp(value: datetime | str | None, field: str) -> str:
    return utc_now() if value is None else _coerce_utc(value, field)


def utc_now() -> str:
    """Return the current UTC time in the canonical manifest format."""

    return _format_utc(datetime.now(timezone.utc))


def _coerce_stage_status(value: Any) -> StageStatus:
    raw = _enum_text(value)
    if isinstance(raw, str):
        raw = raw.strip()
    try:
        return StageStatus(raw)
    except ValueError as exc:
        allowed = ", ".join(status.value for status in StageStatus)
        raise ManifestValidationError(
            f"非法阶段状态 {value!r}；允许值: {allowed}"
        ) from exc


def _coerce_final_status(value: Any) -> FinalStatus:
    raw = _enum_text(value)
    if isinstance(raw, str):
        raw = raw.strip()
    try:
        return FinalStatus(raw)
    except ValueError as exc:
        allowed = ", ".join(status.value for status in FinalStatus)
        raise ManifestValidationError(
            f"非法 final_status {value!r}；允许值: {allowed}"
        ) from exc


def _normalize_ref_path(value: Any, field: str = "path") -> str:
    if not isinstance(value, (str, Path)):
        raise ManifestValidationError(
            f"{field} 必须是路径字符串或 Path，实际为 {type(value).__name__}"
        )
    raw = str(value).strip()
    if not raw:
        raise ManifestValidationError(f"{field} 不能为空路径")
    if "\x00" in raw:
        raise ManifestValidationError(f"{field} 不能包含 NUL 字符")
    path = Path(raw)
    win_path = PureWindowsPath(raw)
    if (path.anchor and not path.is_absolute()) or (
        win_path.drive and not win_path.is_absolute()
    ):
        raise ManifestValidationError(
            f"{field} 不允许盘符相对/根相对路径，必须是绝对路径或普通相对路径: {value!r}"
        )
    if any(part in (".", "..") for part in path.parts):
        raise ManifestValidationError(f"{field} 不允许 '.' 或 '..' 路径分量: {value!r}")
    if not path.parts:
        raise ManifestValidationError(f"{field} 不能指向空路径: {value!r}")
    return path.as_posix()


def _resolve_ref_path(run_dir: str | Path, stored_path: str) -> Path:
    path = Path(stored_path)
    return path if path.is_absolute() else Path(run_dir) / path


def _display_path(run_dir: str | Path, target: Path) -> str:
    base = Path(run_dir).resolve()
    resolved = target.resolve()
    try:
        relative = resolved.relative_to(base)
    except ValueError:
        return resolved.as_posix()
    return relative.as_posix()


def _hash_existing_file(path: Path) -> tuple[str, int]:
    if not path.exists():
        raise FileNotFoundError(f"文件不存在: {path}")
    if not path.is_file():
        raise IsADirectoryError(f"路径不是常规文件: {path}")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def sha256_file(path: str | Path) -> str:
    """Return lowercase SHA-256 of an existing regular file."""

    digest, _ = _hash_existing_file(Path(path))
    return digest


def _normalize_command(command: Any, field: str = "command") -> tuple[str, ...] | None:
    if command is None:
        return None
    if isinstance(command, str):
        items: Sequence[Any] = (command,)
    elif isinstance(command, (bytes, bytearray, Mapping)):
        raise ManifestValidationError(
            f"{field} 必须是字符串、字符串序列或 None，实际为 {type(command).__name__}"
        )
    else:
        try:
            items = tuple(command)
        except TypeError as exc:
            raise ManifestValidationError(
                f"{field} 必须是字符串、字符串序列或 None，实际为 {type(command).__name__}"
            ) from exc
    if not items:
        raise ManifestValidationError(f"{field} 不能为空序列；无命令请使用 None")
    normalized: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ManifestValidationError(
                f"{field} 的每个参数必须是非空字符串，实际元素为 {item!r}"
            )
        if "\x00" in item:
            raise ManifestValidationError(f"{field} 参数不能包含 NUL 字符")
        normalized.append(item)
    return tuple(normalized)


@dataclass(frozen=True)
class InputRef:
    """Content hash for one run input. Relative paths resolve under run_dir."""

    role: str
    path: str
    sha256: str
    size_bytes: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "role", _require_role(self.role))
        object.__setattr__(self, "path", _normalize_ref_path(self.path, "inputs.path"))
        object.__setattr__(self, "sha256", _require_sha256(self.sha256, "inputs.sha256"))
        object.__setattr__(
            self, "size_bytes", _require_optional_size(self.size_bytes, "inputs.size_bytes")
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


@dataclass(frozen=True)
class EvidenceRef:
    """Content hash for one stage evidence file."""

    path: str
    sha256: str
    size_bytes: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", _normalize_ref_path(self.path, "evidence.path"))
        object.__setattr__(
            self, "sha256", _require_sha256(self.sha256, "evidence.sha256")
        )
        object.__setattr__(
            self,
            "size_bytes",
            _require_optional_size(self.size_bytes, "evidence.size_bytes"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }


def make_input_ref(run_dir: str | Path, role: str, path: str | Path) -> InputRef:
    """Hash an input file and store it relative to run_dir when it lives inside."""

    role = _require_role(role)
    base = Path(run_dir)
    candidate = Path(path)
    target = candidate if candidate.is_absolute() else base / candidate
    digest, size = _hash_existing_file(target)
    return InputRef(
        role=role,
        path=_display_path(base, target),
        sha256=digest,
        size_bytes=size,
    )


def evidence_ref(run_dir: str | Path, path: str | Path) -> EvidenceRef:
    """Hash one evidence file and store it relative to run_dir when possible."""

    base = Path(run_dir)
    candidate = Path(path)
    target = candidate if candidate.is_absolute() else base / candidate
    digest, size = _hash_existing_file(target)
    return EvidenceRef(
        path=_display_path(base, target),
        sha256=digest,
        size_bytes=size,
    )


def _canonical_evidence(evidence: Any) -> tuple[EvidenceRef, ...]:
    if isinstance(evidence, (str, bytes, bytearray, Path, Mapping)):
        raise ManifestValidationError(
            "evidence 必须是 EvidenceRef 的可迭代序列，不能是字符串/映射/单个路径"
        )
    try:
        items = list(evidence)
    except TypeError as exc:
        raise ManifestValidationError(
            f"evidence 必须是 EvidenceRef 的可迭代序列，实际为 {type(evidence).__name__}"
        ) from exc
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, EvidenceRef):
            raise ManifestValidationError(
                f"evidence 元素必须是 EvidenceRef，实际为 {type(item).__name__}"
            )
        if item.path in seen:
            raise ManifestValidationError(f"evidence 路径重复: {item.path}")
        seen.add(item.path)
    items.sort(key=lambda item: item.path)
    return tuple(items)


def collect_evidence(
    run_dir: str | Path, paths: Iterable[str | Path]
) -> tuple[EvidenceRef, ...]:
    """Hash several evidence files; result is canonically sorted and de-duplicated."""

    if isinstance(paths, (str, bytes, bytearray, Path, Mapping)):
        raise ManifestValidationError("paths 必须是路径的可迭代序列，不能是单个路径")
    try:
        path_items = list(paths)
    except TypeError as exc:
        raise ManifestValidationError(
            f"paths 必须是路径的可迭代序列，实际为 {type(paths).__name__}"
        ) from exc
    refs = [evidence_ref(run_dir, path) for path in path_items]
    return _canonical_evidence(refs)


def _canonical_inputs(inputs: Any) -> tuple[InputRef, ...]:
    if isinstance(inputs, (str, bytes, bytearray, Path, Mapping)):
        raise ManifestValidationError("inputs 必须是 InputRef 的可迭代序列")
    try:
        items = list(inputs)
    except TypeError as exc:
        raise ManifestValidationError(
            f"inputs 必须是 InputRef 的可迭代序列，实际为 {type(inputs).__name__}"
        ) from exc
    if not items:
        raise ManifestValidationError("inputs 不能为空，至少记录一个输入哈希")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, InputRef):
            raise ManifestValidationError(
                f"inputs 元素必须是 InputRef，实际为 {type(item).__name__}"
            )
        if item.role in seen:
            raise ManifestValidationError(f"inputs.role 重复: {item.role}")
        seen.add(item.role)
    items.sort(key=lambda item: item.role)
    return tuple(items)


@dataclass(frozen=True)
class PackageVersion:
    """Name/version identity of one Python distribution."""

    name: str
    version: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _require_text(self.name, "package.name", max_len=128))
        object.__setattr__(
            self, "version", _require_text(self.version, "package.version", max_len=128)
        )

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "version": self.version}


def _canonical_packages(packages: Any) -> tuple[PackageVersion, ...]:
    if isinstance(packages, (str, bytes, bytearray, Mapping)):
        raise ManifestValidationError("package_versions 必须是 PackageVersion 的可迭代序列")
    try:
        items = list(packages)
    except TypeError as exc:
        raise ManifestValidationError(
            f"package_versions 必须是 PackageVersion 的可迭代序列，实际为 {type(packages).__name__}"
        ) from exc
    if not items:
        raise ManifestValidationError("package_versions 不能为空，至少记录一个包版本")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, PackageVersion):
            raise ManifestValidationError(
                f"package_versions 元素必须是 PackageVersion，实际为 {type(item).__name__}"
            )
        folded = item.name.casefold()
        if folded in seen:
            raise ManifestValidationError(f"package_versions 包名重复（大小写不敏感）: {item.name}")
        seen.add(folded)
    items.sort(key=lambda item: (item.name.casefold(), item.name))
    return tuple(items)


@dataclass(frozen=True)
class SolverEnvironment:
    """Captured solver location and Python package versions."""

    awp_root252: str
    package_versions: tuple[PackageVersion, ...]

    def __post_init__(self) -> None:
        raw_root = _require_text(
            self.awp_root252, "solver_environment.awp_root252", max_len=1024
        )
        root = Path(raw_root)
        if not root.is_absolute():
            raise ManifestValidationError(
                f"solver_environment.awp_root252 必须是绝对路径，实际为 {self.awp_root252!r}"
            )
        object.__setattr__(self, "awp_root252", str(root))
        object.__setattr__(
            self, "package_versions", _canonical_packages(self.package_versions)
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "awp_root252": self.awp_root252,
            "package_versions": [item.to_dict() for item in self.package_versions],
        }


def build_solver_environment(
    awp_root252: str | Path, package_versions: Mapping[str, str]
) -> SolverEnvironment:
    """Build a deterministic environment record from an AWP root and version map."""

    if not isinstance(package_versions, Mapping):
        raise ManifestValidationError(
            f"package_versions 必须是映射，实际为 {type(package_versions).__name__}"
        )
    packages = tuple(
        PackageVersion(name=name, version=version)
        for name, version in package_versions.items()
    )
    return SolverEnvironment(awp_root252=str(awp_root252), package_versions=packages)


def _default_version_lookup(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return NOT_INSTALLED


def capture_solver_environment(
    *,
    environ: Mapping[str, str] | None = None,
    package_names: Sequence[str] = DEFAULT_PACKAGE_NAMES,
    version_lookup: Callable[[str], str] | None = None,
) -> SolverEnvironment:
    """Capture AWP_ROOT252 and installed package versions without touching ANSYS."""

    env = os.environ if environ is None else environ
    if not isinstance(env, Mapping):
        raise ManifestValidationError(
            f"environ 必须是映射，实际为 {type(env).__name__}"
        )
    awp_root = env.get("AWP_ROOT252")
    if not isinstance(awp_root, str) or not awp_root.strip():
        raise ManifestValidationError(
            f"环境变量 AWP_ROOT252 未设置或为空，实际为 {awp_root!r}"
        )
    if isinstance(package_names, (str, bytes, bytearray, Mapping)):
        raise ManifestValidationError("package_names 必须是包名序列，不能是单个字符串/映射")
    try:
        names = tuple(package_names)
    except TypeError as exc:
        raise ManifestValidationError(
            f"package_names 必须是包名序列，实际为 {type(package_names).__name__}"
        ) from exc
    if not names:
        raise ManifestValidationError("package_names 不能为空")
    lookup = _default_version_lookup if version_lookup is None else version_lookup
    if not callable(lookup):
        raise ManifestValidationError("version_lookup 必须可调用或为 None")
    packages = tuple(
        PackageVersion(
            name=_require_text(name, "package.name", max_len=128),
            version=lookup(name),
        )
        for name in names
    )
    return SolverEnvironment(awp_root252=awp_root, package_versions=packages)


@dataclass(frozen=True)
class StageRecord:
    """One sequential pipeline stage and its evidence."""

    name: str
    status: StageStatus
    command: tuple[str, ...] | None = None
    returncode: int | None = None
    evidence: tuple[EvidenceRef, ...] = ()
    started_at: str | None = None
    ended_at: str | None = None

    def __post_init__(self) -> None:
        name = _require_stage_name(self.name, "stage.name")
        status = _coerce_stage_status(self.status)
        command = _normalize_command(self.command)
        returncode = _require_optional_int(self.returncode, f"stage[{name}].returncode")
        evidence = _canonical_evidence(self.evidence)
        started_at = (
            None if self.started_at is None else _coerce_utc(self.started_at, "stage.started_at")
        )
        ended_at = (
            None if self.ended_at is None else _coerce_utc(self.ended_at, "stage.ended_at")
        )
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "command", command)
        object.__setattr__(self, "returncode", returncode)
        object.__setattr__(self, "evidence", evidence)
        object.__setattr__(self, "started_at", started_at)
        object.__setattr__(self, "ended_at", ended_at)

        if status is StageStatus.PENDING:
            if (
                command is not None
                or returncode is not None
                or evidence
                or started_at is not None
                or ended_at is not None
            ):
                raise ManifestValidationError(
                    f"pending 阶段 {name!r} 不能带 command/returncode/evidence/时间戳"
                )
        elif status is StageStatus.RUNNING:
            if started_at is None:
                raise ManifestValidationError(f"running 阶段 {name!r} 必须有 started_at")
            if ended_at is not None or returncode is not None or evidence:
                raise ManifestValidationError(
                    f"running 阶段 {name!r} 不能带 ended_at/returncode/evidence"
                )
        else:
            if started_at is None or ended_at is None:
                raise ManifestValidationError(
                    f"终态阶段 {name!r} 必须同时有 started_at 和 ended_at"
                )
            if status is StageStatus.SUCCEEDED:
                if not evidence:
                    raise ManifestValidationError(
                        f"succeeded 阶段 {name!r} 至少需要一条已哈希 evidence"
                    )
                if returncode not in (None, 0):
                    raise ManifestValidationError(
                        f"succeeded 阶段 {name!r} 的 returncode 必须为 0 或 None，实际为 {returncode}"
                    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status.value,
            "command": list(self.command) if self.command is not None else None,
            "returncode": self.returncode,
            "evidence": [item.to_dict() for item in self.evidence],
            "started_at": self.started_at,
            "ended_at": self.ended_at,
        }


def _canonical_stages(stages: Any) -> tuple[StageRecord, ...]:
    if isinstance(stages, (str, bytes, bytearray, Mapping)):
        raise ManifestValidationError("stages 必须是 StageRecord 的可迭代序列")
    try:
        items = list(stages)
    except TypeError as exc:
        raise ManifestValidationError(
            f"stages 必须是 StageRecord 的可迭代序列，实际为 {type(stages).__name__}"
        ) from exc
    if not items:
        raise ManifestValidationError("stages 不能为空，至少声明一个阶段")
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, StageRecord):
            raise ManifestValidationError(
                f"stages 元素必须是 StageRecord，实际为 {type(item).__name__}"
            )
        if item.name in seen:
            raise ManifestValidationError(f"stages 名称重复: {item.name}")
        seen.add(item.name)
    return tuple(items)


def _validate_lifecycle(
    stages: tuple[StageRecord, ...], final_status: FinalStatus
) -> None:
    statuses = [stage.status for stage in stages]
    sequence = "[" + ", ".join(status.value for status in statuses) + "]"

    if final_status is FinalStatus.PENDING:
        if any(status is not StageStatus.PENDING for status in statuses):
            raise ManifestValidationError(
                f"final_status=pending 时所有阶段必须为 pending，实际序列 {sequence}"
            )
        return

    if final_status is FinalStatus.SUCCEEDED:
        if any(status is not StageStatus.SUCCEEDED for status in statuses):
            raise ManifestValidationError(
                f"final_status=succeeded 要求所有阶段 succeeded，实际序列 {sequence}"
            )
        return

    failed_status = (
        StageStatus.FAILED if final_status is FinalStatus.FAILED else StageStatus.TIMED_OUT
    )
    if final_status not in (FinalStatus.FAILED, FinalStatus.TIMED_OUT, FinalStatus.RUNNING):
        raise ManifestValidationError(f"未知 final_status: {final_status!r}")

    prefix = 0
    while prefix < len(statuses) and statuses[prefix] is StageStatus.SUCCEEDED:
        prefix += 1

    if final_status in (FinalStatus.FAILED, FinalStatus.TIMED_OUT):
        if prefix >= len(statuses) or statuses[prefix] is not failed_status:
            raise ManifestValidationError(
                f"final_status={final_status.value} 要求状态序列为 "
                f"succeeded* -> {failed_status.value} -> pending*，实际 {sequence}"
            )
        if any(status is not StageStatus.PENDING for status in statuses[prefix + 1 :]):
            raise ManifestValidationError(
                f"final_status={final_status.value} 要求 {failed_status.value} 之后全部 pending，"
                f"实际序列 {sequence}"
            )
        return

    # RUNNING: either S+ P* (between stages) or S* R P* (one stage active).
    if prefix == len(statuses):
        raise ManifestValidationError(
            f"所有阶段已 succeeded，final_status 应为 succeeded 而非 running；实际序列 {sequence}"
        )
    remainder = statuses[prefix:]
    if remainder[0] is StageStatus.RUNNING:
        if any(status is not StageStatus.PENDING for status in remainder[1:]):
            raise ManifestValidationError(
                f"final_status=running 只允许 succeeded* -> running -> pending*，实际序列 {sequence}"
            )
        return
    if prefix >= 1 and all(status is StageStatus.PENDING for status in remainder):
        return
    raise ManifestValidationError(
        f"final_status=running 要求已至少开始一个阶段且不存在失败/超时阶段，"
        f"允许 succeeded* -> running -> pending* 或 succeeded+ -> pending*；实际序列 {sequence}"
    )


@dataclass(frozen=True)
class RunManifest:
    """Immutable, versioned manifest for one offline- or solver-backed run."""

    case_id: str
    run_id: str
    created_at: str
    updated_at: str
    operator: str
    tool_name: str
    tool_version: str
    inputs: tuple[InputRef, ...]
    solver_environment: SolverEnvironment
    stages: tuple[StageRecord, ...]
    final_status: FinalStatus = FinalStatus.PENDING
    schema_version: int = SCHEMA_VERSION
    source_revision: dict[str, Any] | None = None
    capability_snapshot: dict[str, Any] | None = None
    study_binding: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.schema_version, bool)
            or not isinstance(self.schema_version, int)
            or self.schema_version != SCHEMA_VERSION
        ):
            raise ManifestValidationError(
                f"schema_version 期望 {SCHEMA_VERSION}，实际为 {self.schema_version!r}"
            )
        case_id = _require_case_id(self.case_id)
        run_id = _require_run_id(self.run_id)
        created_at = _coerce_utc(self.created_at, "created_at")
        updated_at = _coerce_utc(self.updated_at, "updated_at")
        operator = _require_text(self.operator, "operator")
        tool_name = _require_text(self.tool_name, "tool_name", max_len=128)
        tool_version = _require_text(self.tool_version, "tool_version", max_len=128)
        inputs = _canonical_inputs(self.inputs)
        if not isinstance(self.solver_environment, SolverEnvironment):
            raise ManifestValidationError(
                "solver_environment 必须是 SolverEnvironment，"
                f"实际为 {type(self.solver_environment).__name__}"
            )
        stages = _canonical_stages(self.stages)
        final_status = _coerce_final_status(self.final_status)
        _validate_lifecycle(stages, final_status)
        source_revision = self.source_revision
        if source_revision is not None:
            if not isinstance(source_revision, Mapping):
                raise ManifestValidationError(
                    "source_revision 必须是 JSON object/mapping 或 None，"
                    f"实际为 {type(source_revision).__name__}"
                )
            try:
                source_revision = json.loads(
                    json.dumps(dict(source_revision), ensure_ascii=False, allow_nan=False)
                )
            except (TypeError, ValueError) as exc:
                raise ManifestValidationError(
                    f"source_revision 必须是可 JSON 序列化 mapping: {exc}"
                ) from exc

        capability_snapshot = self.capability_snapshot
        if capability_snapshot is not None:
            if not isinstance(capability_snapshot, Mapping):
                raise ManifestValidationError(
                    "capability_snapshot 必须是 JSON object/mapping 或 None，"
                    f"实际为 {type(capability_snapshot).__name__}"
                )
            try:
                capability_snapshot = json.loads(
                    json.dumps(
                        dict(capability_snapshot), ensure_ascii=False, allow_nan=False
                    )
                )
            except (TypeError, ValueError) as exc:
                raise ManifestValidationError(
                    f"capability_snapshot 必须是可 JSON 序列化 mapping: {exc}"
                ) from exc
        object.__setattr__(self, "capability_snapshot", capability_snapshot)
        study_binding = self.study_binding
        if study_binding is not None:
            if not isinstance(study_binding, Mapping):
                raise ManifestValidationError(
                    "study_binding 必须是 JSON object/mapping 或 None，"
                    f"实际为 {type(study_binding).__name__}"
                )
            try:
                study_binding = json.loads(
                    json.dumps(dict(study_binding), ensure_ascii=False, allow_nan=False)
                )
            except (TypeError, ValueError) as exc:
                raise ManifestValidationError(
                    f"study_binding 必须是可 JSON 序列化 mapping: {exc}"
                ) from exc
        object.__setattr__(self, "study_binding", study_binding)

        object.__setattr__(self, "case_id", case_id)
        object.__setattr__(self, "run_id", run_id)
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(self, "updated_at", updated_at)
        object.__setattr__(self, "operator", operator)
        object.__setattr__(self, "tool_name", tool_name)
        object.__setattr__(self, "tool_version", tool_version)
        object.__setattr__(self, "inputs", inputs)
        object.__setattr__(self, "stages", stages)
        object.__setattr__(self, "final_status", final_status)
        object.__setattr__(self, "source_revision", source_revision)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "case_id": self.case_id,
            "run_id": self.run_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "operator": self.operator,
            "tool_name": self.tool_name,
            "tool_version": self.tool_version,
            "inputs": [item.to_dict() for item in self.inputs],
            "solver_environment": self.solver_environment.to_dict(),
            "stages": [stage.to_dict() for stage in self.stages],
            "final_status": self.final_status.value,
        }
        if self.source_revision is not None:
            payload["source_revision"] = dict(self.source_revision)
        if self.capability_snapshot is not None:
            payload["capability_snapshot"] = dict(self.capability_snapshot)
        if self.study_binding is not None:
            payload["study_binding"] = dict(self.study_binding)
        return payload

    def to_json(self) -> str:
        """Return canonical deterministic JSON text with a trailing newline."""

        return canonical_json(self.to_dict())

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RunManifest":
        if not isinstance(data, Mapping):
            raise ManifestValidationError(
                f"manifest 顶层必须是 JSON object/mapping，实际为 {type(data).__name__}"
            )
        _check_keys(
            data,
            required={
                "schema_version",
                "case_id",
                "run_id",
                "created_at",
                "updated_at",
                "operator",
                "tool_name",
                "tool_version",
                "inputs",
                "solver_environment",
                "stages",
                "final_status",
            },
            optional={"source_revision", "capability_snapshot", "study_binding"},
            context="manifest",
        )
        schema_version = data["schema_version"]
        if (
            isinstance(schema_version, bool)
            or not isinstance(schema_version, int)
            or schema_version != SCHEMA_VERSION
        ):
            raise ManifestValidationError(
                f"schema_version 期望 {SCHEMA_VERSION}，实际为 {schema_version!r}"
            )

        raw_inputs = data["inputs"]
        if not isinstance(raw_inputs, list):
            raise ManifestValidationError(
                f"inputs 必须是数组，实际为 {type(raw_inputs).__name__}"
            )
        inputs: list[InputRef] = []
        for index, raw in enumerate(raw_inputs):
            item = _expect_mapping(raw, f"inputs[{index}]")
            _check_keys(
                item,
                required={"role", "path", "sha256", "size_bytes"},
                context=f"inputs[{index}]",
            )
            inputs.append(
                InputRef(
                    role=item["role"],
                    path=item["path"],
                    sha256=item["sha256"],
                    size_bytes=item["size_bytes"],
                )
            )

        env_raw = _expect_mapping(data["solver_environment"], "solver_environment")
        _check_keys(
            env_raw,
            required={"awp_root252", "package_versions"},
            context="solver_environment",
        )
        raw_packages = env_raw["package_versions"]
        if not isinstance(raw_packages, list):
            raise ManifestValidationError(
                f"solver_environment.package_versions 必须是数组，实际为 {type(raw_packages).__name__}"
            )
        packages: list[PackageVersion] = []
        for index, raw in enumerate(raw_packages):
            item = _expect_mapping(raw, f"solver_environment.package_versions[{index}]")
            _check_keys(
                item,
                required={"name", "version"},
                context=f"solver_environment.package_versions[{index}]",
            )
            packages.append(PackageVersion(name=item["name"], version=item["version"]))
        environment = SolverEnvironment(
            awp_root252=env_raw["awp_root252"], package_versions=tuple(packages)
        )

        raw_stages = data["stages"]
        if not isinstance(raw_stages, list):
            raise ManifestValidationError(
                f"stages 必须是数组，实际为 {type(raw_stages).__name__}"
            )
        stages: list[StageRecord] = []
        for index, raw in enumerate(raw_stages):
            item = _expect_mapping(raw, f"stages[{index}]")
            _check_keys(
                item,
                required={
                    "name",
                    "status",
                    "command",
                    "returncode",
                    "evidence",
                    "started_at",
                    "ended_at",
                },
                context=f"stages[{index}]",
            )
            raw_evidence = item["evidence"]
            if not isinstance(raw_evidence, list):
                raise ManifestValidationError(
                    f"stages[{index}].evidence 必须是数组，实际为 {type(raw_evidence).__name__}"
                )
            evidence: list[EvidenceRef] = []
            for evidence_index, evidence_raw in enumerate(raw_evidence):
                evidence_item = _expect_mapping(
                    evidence_raw, f"stages[{index}].evidence[{evidence_index}]"
                )
                _check_keys(
                    evidence_item,
                    required={"path", "sha256", "size_bytes"},
                    context=f"stages[{index}].evidence[{evidence_index}]",
                )
                evidence.append(
                    EvidenceRef(
                        path=evidence_item["path"],
                        sha256=evidence_item["sha256"],
                        size_bytes=evidence_item["size_bytes"],
                    )
                )
            raw_command = item["command"]
            if raw_command is not None and not isinstance(raw_command, list):
                raise ManifestValidationError(
                    f"stages[{index}].command 必须是字符串数组或 null，"
                    f"实际为 {type(raw_command).__name__}"
                )
            stages.append(
                StageRecord(
                    name=item["name"],
                    status=item["status"],
                    command=raw_command,
                    returncode=item["returncode"],
                    evidence=tuple(evidence),
                    started_at=item["started_at"],
                    ended_at=item["ended_at"],
                )
            )

        return cls(
            case_id=data["case_id"],
            run_id=data["run_id"],
            created_at=data["created_at"],
            updated_at=data["updated_at"],
            operator=data["operator"],
            tool_name=data["tool_name"],
            tool_version=data["tool_version"],
            inputs=tuple(inputs),
            solver_environment=environment,
            stages=tuple(stages),
            final_status=data["final_status"],
            schema_version=schema_version,
            source_revision=data.get("source_revision"),
            capability_snapshot=data.get("capability_snapshot"),
            study_binding=data.get("study_binding"),
        )

    @classmethod
    def from_json(cls, text: str) -> "RunManifest":
        if not isinstance(text, str):
            raise ManifestValidationError(
                f"manifest JSON 必须是字符串，实际为 {type(text).__name__}"
            )
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ManifestValidationError(f"manifest JSON 语法错误: {exc}") from exc
        return cls.from_dict(data)


def _expect_mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ManifestValidationError(
            f"{field} 必须是 JSON object/mapping，实际为 {type(value).__name__}"
        )
    return value


def _check_keys(
    data: Mapping[str, Any],
    *,
    required: set[str],
    optional: set[str] | None = None,
    context: str,
) -> None:
    allowed = required | (optional or set())
    missing = sorted(key for key in required if key not in data)
    extra = sorted((repr(key) for key in data.keys() if key not in allowed))
    problems: list[str] = []
    if missing:
        problems.append(f"缺失字段 {missing}")
    if extra:
        problems.append(f"未知字段 {extra}")
    if problems:
        raise ManifestValidationError(f"{context} 字段错误: {'; '.join(problems)}")


def create_manifest(
    *,
    case_id: str,
    run_id: str,
    operator: str,
    inputs: Iterable[InputRef],
    solver_environment: SolverEnvironment,
    stage_names: Sequence[str],
    tool_name: str = TOOL_NAME,
    tool_version: str = TOOL_VERSION,
    now: datetime | str | None = None,
    source_revision: Mapping[str, Any] | None = None,
    evidence_origin_version: str | None = None,
    capability_snapshot: Mapping[str, Any] | None = None,
    study_binding: Mapping[str, Any] | None = None,
) -> RunManifest:
    """Create a pending manifest with the stages listed in execution order."""

    if isinstance(stage_names, (str, bytes, bytearray, Mapping)):
        raise ManifestValidationError("stage_names 必须是阶段名序列，不能是单个字符串/映射")
    try:
        raw_names = tuple(stage_names)
    except TypeError as exc:
        raise ManifestValidationError(
            f"stage_names 必须是阶段名序列，实际为 {type(stage_names).__name__}"
        ) from exc
    if not raw_names:
        raise ManifestValidationError("stage_names 不能为空，至少声明一个阶段")
    names: list[str] = []
    seen: set[str] = set()
    for raw_name in raw_names:
        name = _require_stage_name(raw_name, "stage_names[]")
        if name in seen:
            raise ManifestValidationError(f"stage_names 名称重复: {name}")
        seen.add(name)
        names.append(name)
    stamp = _stamp(now, "created_at")
    stages = tuple(StageRecord(name=name, status=StageStatus.PENDING) for name in names)
    canonical_inputs = _canonical_inputs(inputs)
    if source_revision is None:
        captured_revision: Mapping[str, Any] = capture_source_revision(
            evidence_origin_version=evidence_origin_version
        )
    else:
        if not isinstance(source_revision, Mapping):
            raise ManifestValidationError(
                "source_revision 必须是 JSON object/mapping 或 None，"
                f"实际为 {type(source_revision).__name__}"
            )
        captured_revision = dict(source_revision)
        if evidence_origin_version is not None:
            captured_revision["evidence_origin_version"] = str(evidence_origin_version)
    return RunManifest(
        case_id=case_id,
        run_id=run_id,
        created_at=stamp,
        updated_at=stamp,
        operator=operator,
        tool_name=tool_name,
        tool_version=tool_version,
        inputs=canonical_inputs,
        solver_environment=solver_environment,
        stages=stages,
        final_status=FinalStatus.PENDING,
        schema_version=SCHEMA_VERSION,
        source_revision=dict(captured_revision),
        capability_snapshot=(
            dict(capability_snapshot) if capability_snapshot is not None else None
        ),
        study_binding=dict(study_binding) if study_binding is not None else None,
    )


def _find_stage_index(manifest: RunManifest, stage_name: str) -> int:
    if not isinstance(manifest, RunManifest):
        raise ManifestValidationError(
            f"manifest 必须是 RunManifest，实际为 {type(manifest).__name__}"
        )
    name = _require_stage_name(stage_name)
    for index, stage in enumerate(manifest.stages):
        if stage.name == name:
            return index
    available = [stage.name for stage in manifest.stages]
    raise UnknownStageError(f"未知阶段 {name!r}；已声明阶段: {available}")


def update_stage_status(
    manifest: RunManifest,
    stage_name: str,
    new_status: StageStatus | FinalStatus | str,
    *,
    command: str | Sequence[str] | None = None,
    returncode: int | None = None,
    evidence: Iterable[EvidenceRef] = (),
    at: datetime | str | None = None,
) -> RunManifest:
    """Apply one legal forward stage transition, returning a new manifest.

    Stages must be started in declared order. ``pending -> running`` records the
    command and start time; ``running -> succeeded|failed|timed_out`` records
    the end time, return code and stage evidence. No terminal state can leave
    its state, and a final run state cannot be reopened.
    """

    index = _find_stage_index(manifest, stage_name)
    stage = manifest.stages[index]
    target_status = _coerce_stage_status(new_status)

    if manifest.final_status in TERMINAL_FINAL_STATUSES:
        raise InvalidTransitionError(
            f"运行已处于终态 {manifest.final_status.value}，"
            f"禁止阶段 {stage.name!r} 从 {stage.status.value} 变为 {target_status.value}"
        )

    allowed = STAGE_TRANSITIONS[stage.status]
    if target_status not in allowed:
        allowed_text = ", ".join(sorted(item.value for item in allowed)) or "<无，终态>"
        raise InvalidTransitionError(
            f"阶段 {stage.name!r} 非法状态迁移: {stage.status.value} -> "
            f"{target_status.value}；允许: {allowed_text}"
        )

    if stage.status is StageStatus.PENDING and target_status is StageStatus.RUNNING:
        next_index = next(
            (
                position
                for position, candidate in enumerate(manifest.stages)
                if candidate.status is not StageStatus.SUCCEEDED
            ),
            None,
        )
        if next_index is None or index != next_index:
            expected = (
                manifest.stages[next_index].name if next_index is not None else "<无>"
            )
            raise InvalidTransitionError(
                f"阶段必须按声明顺序推进；当前只能开始 {expected!r}，"
                f"不能开始 {stage.name!r}"
            )

    stamp = _stamp(at, "updated_at")
    if target_status is StageStatus.RUNNING:
        if returncode is not None:
            raise ManifestValidationError(
                f"开始阶段 {stage.name!r} 时不能设置 returncode，实际为 {returncode!r}"
            )
        normalized_evidence = _canonical_evidence(evidence)
        if normalized_evidence:
            raise ManifestValidationError(
                f"开始阶段 {stage.name!r} 时不能登记 evidence；请在完成阶段时登记"
            )
        new_stage = StageRecord(
            name=stage.name,
            status=StageStatus.RUNNING,
            command=command,
            started_at=stamp,
        )
        new_final_status = FinalStatus.RUNNING
    else:
        if command is not None:
            raise ManifestValidationError(
                f"完成阶段 {stage.name!r} 时不能修改 command；command 必须在开始时记录"
            )
        normalized_evidence = _canonical_evidence(evidence)
        new_stage = StageRecord(
            name=stage.name,
            status=target_status,
            command=stage.command,
            returncode=returncode,
            evidence=normalized_evidence,
            started_at=stage.started_at,
            ended_at=stamp,
        )
        if target_status is StageStatus.FAILED:
            new_final_status = FinalStatus.FAILED
        elif target_status is StageStatus.TIMED_OUT:
            new_final_status = FinalStatus.TIMED_OUT
        else:
            remaining = tuple(
                new_stage if position == index else candidate
                for position, candidate in enumerate(manifest.stages)
            )
            new_final_status = (
                FinalStatus.SUCCEEDED
                if all(candidate.status is StageStatus.SUCCEEDED for candidate in remaining)
                else FinalStatus.RUNNING
            )

    new_stages = tuple(
        new_stage if position == index else candidate
        for position, candidate in enumerate(manifest.stages)
    )
    return replace(
        manifest,
        stages=new_stages,
        updated_at=stamp,
        final_status=new_final_status,
    )


def begin_stage(
    manifest: RunManifest,
    stage_name: str,
    *,
    command: str | Sequence[str] | None = None,
    at: datetime | str | None = None,
) -> RunManifest:
    """Start the next pending stage and optionally record its command."""

    return update_stage_status(
        manifest,
        stage_name,
        StageStatus.RUNNING,
        command=command,
        at=at,
    )


def finish_stage(
    manifest: RunManifest,
    stage_name: str,
    *,
    status: StageStatus | FinalStatus | str,
    returncode: int | None = None,
    evidence: Iterable[EvidenceRef] = (),
    at: datetime | str | None = None,
) -> RunManifest:
    """Finish a running stage with a terminal outcome and hashed evidence."""

    target_status = _coerce_stage_status(status)
    if target_status not in TERMINAL_STAGE_STATUSES:
        raise InvalidTransitionError(
            f"finish_stage 仅接受 succeeded/failed/timed_out，实际为 {target_status.value}"
        )
    return update_stage_status(
        manifest,
        stage_name,
        target_status,
        returncode=returncode,
        evidence=evidence,
        at=at,
    )


@dataclass(frozen=True)
class EvidenceCheck:
    """One input or stage-evidence file verification result."""

    kind: str
    owner: str
    path: str
    expected_sha256: str
    actual_sha256: str | None
    expected_size_bytes: int | None
    actual_size_bytes: int | None
    ok: bool
    issue: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "owner": self.owner,
            "path": self.path,
            "expected_sha256": self.expected_sha256,
            "actual_sha256": self.actual_sha256,
            "expected_size_bytes": self.expected_size_bytes,
            "actual_size_bytes": self.actual_size_bytes,
            "ok": self.ok,
            "issue": self.issue,
        }


@dataclass(frozen=True)
class EvidenceVerification:
    """Structured, non-throwing result of verify_evidence_hashes()."""

    checks: tuple[EvidenceCheck, ...]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)

    @property
    def failures(self) -> tuple[EvidenceCheck, ...]:
        return tuple(check for check in self.checks if not check.ok)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "check_count": len(self.checks),
            "failure_count": len(self.failures),
            "checks": [check.to_dict() for check in self.checks],
        }


def _verify_one(
    *,
    kind: str,
    owner: str,
    run_dir: Path,
    ref: InputRef | EvidenceRef,
) -> EvidenceCheck:
    target = _resolve_ref_path(run_dir, ref.path)
    actual_sha: str | None = None
    actual_size: int | None = None
    issue: str | None = None
    try:
        if not target.exists():
            issue = "missing"
        elif not target.is_file():
            issue = "not_a_file"
        else:
            actual_sha, actual_size = _hash_existing_file(target)
            if actual_sha != ref.sha256:
                issue = "hash_mismatch"
            elif ref.size_bytes is not None and actual_size != ref.size_bytes:
                issue = "size_mismatch"
    except FileNotFoundError:
        issue = "missing"
    except IsADirectoryError:
        issue = "not_a_file"
    except OSError as exc:
        issue = f"unreadable:{type(exc).__name__}"
    return EvidenceCheck(
        kind=kind,
        owner=owner,
        path=ref.path,
        expected_sha256=ref.sha256,
        actual_sha256=actual_sha,
        expected_size_bytes=ref.size_bytes,
        actual_size_bytes=actual_size,
        ok=issue is None,
        issue=issue,
    )


def verify_evidence_hashes(
    manifest: RunManifest,
    run_dir: str | Path,
    *,
    include_inputs: bool = True,
    include_stage_evidence: bool = True,
) -> EvidenceVerification:
    """Verify listed input and stage evidence against recorded SHA-256 hashes.

    Missing, non-file, unreadable, size-mismatched, and content-tampered files
    are reported in ``EvidenceVerification.checks``; this function does not
    raise for filesystem problems. At least one scope must be selected.
    """

    if not isinstance(manifest, RunManifest):
        raise ManifestValidationError(
            f"manifest 必须是 RunManifest，实际为 {type(manifest).__name__}"
        )
    if not isinstance(include_inputs, bool) or not isinstance(
        include_stage_evidence, bool
    ):
        raise ManifestValidationError("include_inputs/include_stage_evidence 必须是 bool")
    if not include_inputs and not include_stage_evidence:
        raise ManifestValidationError("include_inputs 与 include_stage_evidence 不能同时为 False")
    base = Path(run_dir)
    checks: list[EvidenceCheck] = []
    if include_inputs:
        for ref in manifest.inputs:
            checks.append(
                _verify_one(
                    kind="input",
                    owner=ref.role,
                    run_dir=base,
                    ref=ref,
                )
            )
    if include_stage_evidence:
        for stage in manifest.stages:
            for ref in stage.evidence:
                checks.append(
                    _verify_one(
                        kind="stage_evidence",
                        owner=stage.name,
                        run_dir=base,
                        ref=ref,
                    )
                )
    return EvidenceVerification(checks=tuple(checks))


def canonical_json(payload: Any) -> str:
    """Serialize JSON with sorted keys, fixed indentation and a final newline."""

    try:
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ManifestValidationError(f"JSON 序列化失败: {exc}") from exc
    return encoded + "\n"


def atomic_write_json(path: str | Path, payload: Any) -> Path:
    """Atomically replace ``path`` with canonical UTF-8 JSON in the same directory."""

    target = Path(path)
    parent = target.parent
    if not parent.is_dir():
        raise FileNotFoundError(f"目标父目录不存在: {parent}")
    text = canonical_json(payload)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return target


def write_manifest_atomic(run_dir: str | Path, manifest: RunManifest) -> Path:
    """Atomically write ``run_manifest.json`` inside an existing run directory."""

    if not isinstance(manifest, RunManifest):
        raise ManifestValidationError(
            f"manifest 必须是 RunManifest，实际为 {type(manifest).__name__}"
        )
    directory = Path(run_dir)
    if not directory.is_dir():
        raise FileNotFoundError(f"run_dir 不存在或不是目录: {directory}")
    return atomic_write_json(directory / MANIFEST_FILENAME, manifest.to_dict())


def load_manifest(run_dir: str | Path) -> RunManifest:
    """Load and validate ``run_manifest.json`` from a run directory."""

    path = Path(run_dir) / MANIFEST_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"manifest 不存在: {path}")
    return RunManifest.from_json(path.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class RunScaffold:
    """Fresh run-directory layout returned by create_run_scaffold()."""

    run_dir: Path
    input_dir: Path
    logs_dir: Path
    evidence_dir: Path
    manifest_path: Path


def create_run_scaffold(run_dir: str | Path) -> RunScaffold:
    """Create a fresh ASCII run directory with input/logs/evidence subdirectories.

    Existing directories are never adopted or overwritten. The manifest itself
    is written separately after inputs have been staged and hashed.
    """

    if not isinstance(run_dir, (str, Path)):
        raise ManifestValidationError(
            f"run_dir 必须是路径字符串或 Path，实际为 {type(run_dir).__name__}"
        )
    path = Path(run_dir).expanduser().resolve()
    if not str(path).isascii():
        raise ManifestValidationError(f"run_dir 必须为 ASCII 路径: {path}")
    if path.exists():
        raise FileExistsError(f"run_dir 已存在，拒绝覆盖或复用旧证据: {path}")
    path.mkdir(parents=True, exist_ok=False)
    input_dir = path / "input"
    logs_dir = path / "logs"
    evidence_dir = path / "evidence"
    input_dir.mkdir()
    logs_dir.mkdir()
    evidence_dir.mkdir()
    return RunScaffold(
        run_dir=path,
        input_dir=input_dir,
        logs_dir=logs_dir,
        evidence_dir=evidence_dir,
        manifest_path=path / MANIFEST_FILENAME,
    )


__all__ = [
    "SCHEMA_VERSION",
    "MANIFEST_FILENAME",
    "TOOL_NAME",
    "TOOL_VERSION",
    "NOT_INSTALLED",
    "INPUT_ROLE_CASE_YAML",
    "INPUT_ROLE_MODEL",
    "INPUT_ROLE_MATERIAL_CONFIG",
    "RECOMMENDED_INPUT_ROLES",
    "DEFAULT_PACKAGE_NAMES",
    "ManifestValidationError",
    "InvalidTransitionError",
    "UnknownStageError",
    "FinalStatus",
    "StageStatus",
    "TERMINAL_STAGE_STATUSES",
    "TERMINAL_FINAL_STATUSES",
    "STAGE_TRANSITIONS",
    "InputRef",
    "EvidenceRef",
    "PackageVersion",
    "SolverEnvironment",
    "StageRecord",
    "RunManifest",
    "EvidenceCheck",
    "EvidenceVerification",
    "RunScaffold",
    "utc_now",
    "sha256_file",
    "make_input_ref",
    "evidence_ref",
    "collect_evidence",
    "build_solver_environment",
    "capture_solver_environment",
    "capture_source_revision",
    "create_manifest",
    "update_stage_status",
    "begin_stage",
    "finish_stage",
    "verify_evidence_hashes",
    "canonical_json",
    "atomic_write_json",
    "write_manifest_atomic",
    "load_manifest",
    "create_run_scaffold",
]
