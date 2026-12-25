"""门 1 装配清单与逐件决策契约（v0.10.0）。

两个用户可读的 YAML 文件：
- ``assembly.yaml``：声明装配由哪些单实体子零件组成（只描述模型，不含优化决定）；
- ``gate1_decisions.yaml``：逐件记录门 1 的用户选择（skip / conservative / fine / custom）。

本模块只做离线解析与校验，不启动 ANSYS / OCP。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Literal

from pydantic import Field, ValidationError, field_validator, model_validator

from cae_auto.contract.loader import load_yaml_strict
from cae_auto.contract.models import StrictModel
from cae_auto.geometry_optimization import OPTIMIZER_MODES

DEFAULT_OPTIMIZER_MODE = "structural"

_PART_ID_PATTERN = r"^[A-Za-z][A-Za-z0-9_-]{0,31}$"
_ASSEMBLY_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
_STEP_SUFFIXES = (".step", ".stp")


class AssemblyInputError(ValueError):
    """装配清单/门 1 决策输入非法（应在创建 study 目录之前拒绝）。"""


class PartTransformSpec(StrictModel):
    """记录进入 start-case 前对零件做过的刚体变换（仅证据元数据，不应用）。

    注意：``start_case_assembly`` 不会对几何执行 ``rotation_deg_xyz`` /
    ``translation_mm``；这些字段只写入 assembly manifest 供审计/复现，实际
    几何变换须由用户在上游 CAD/预处理中完成。
    """

    type: Literal["rigid"] = "rigid"
    rotation_deg_xyz: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3)
    translation_mm: list[float] = Field(default_factory=lambda: [0.0, 0.0, 0.0], min_length=3, max_length=3)
    rationale: str | None = Field(default=None, max_length=1000)

    @field_validator("rotation_deg_xyz", "translation_mm")
    @classmethod
    def validate_finite_vec3(cls, value: list[float]) -> list[float]:
        for item in value:
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError("变换向量必须是有限数值三元组")
            if item != item or item in (float("inf"), float("-inf")):
                raise ValueError("变换向量必须是有限数值")
        return [float(item) for item in value]


class DroppedSolidSpec(StrictModel):
    index: int = Field(ge=0)
    volume_raw: float | None = None
    reason: str = Field(min_length=1, max_length=1000)


class PartProvenanceSpec(StrictModel):
    """记录门 1 前人工几何处理：源文件哈希、取舍实体、变换与确认人。"""

    source_sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")
    source_solid_count: int = Field(ge=1)
    kept_solids: list[int] = Field(min_length=1)
    dropped_solids: list[DroppedSolidSpec] = Field(default_factory=list)
    transform: PartTransformSpec | None = None
    confirmed_by: str = Field(min_length=1, max_length=200)
    confirmed_at: str | None = None

    @model_validator(mode="after")
    def validate_solid_selection(self) -> "PartProvenanceSpec":
        kept = self.kept_solids
        if any(isinstance(i, bool) or i < 0 for i in kept):
            raise ValueError("kept_solids 必须是非负整数列表")
        if len(kept) != len(set(kept)):
            raise ValueError("kept_solids 不能重复")
        dropped = [item.index for item in self.dropped_solids]
        if len(dropped) != len(set(dropped)):
            raise ValueError("dropped_solids.index 不能重复")
        overlap = sorted(set(kept) & set(dropped))
        if overlap:
            raise ValueError(f"kept_solids 与 dropped_solids 重叠: {overlap}")
        out_of_range = sorted(
            i for i in kept + dropped if i < 0 or i >= self.source_solid_count
        )
        if out_of_range:
            raise ValueError(
                f"实体索引超出 source_solid_count={self.source_solid_count}: {out_of_range}"
            )
        accounted = len(set(kept) | set(dropped))
        unaccounted = self.source_solid_count - accounted
        if unaccounted != 0:
            raise ValueError(
                "kept_solids + dropped_solids 必须完整覆盖 source_solid_count="
                f"{self.source_solid_count}（未说明实体数={unaccounted}）；"
                "请把剩余实体显式加入 kept_solids 或 dropped_solids"
            )
        return self


class AssemblyPartSpec(StrictModel):
    id: str = Field(pattern=_PART_ID_PATTERN)
    file: str = Field(min_length=1)
    provenance: PartProvenanceSpec | None = None

    @field_validator("file")
    @classmethod
    def validate_file(cls, value: str) -> str:
        if chr(0) in value or not value.strip():
            raise ValueError("parts[].file 不能为空或包含 NUL")
        return value


class AssemblySpec(StrictModel):
    schema_version: Literal["1.0"]
    units: Literal["mm"]
    assembly_id: str = Field(pattern=_ASSEMBLY_ID_PATTERN)
    parts: list[AssemblyPartSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique_part_ids(self) -> "AssemblySpec":
        ids = [part.id for part in self.parts]
        if len(ids) != len(set(ids)):
            raise ValueError(f"parts[].id 不能重复: {ids}")
        return self


class PartDecisionSpec(StrictModel):
    choice: Literal["skip", "conservative", "fine", "custom"]
    mode: Literal["structural", "thermal-steady", "thermal-transient", "icepak"] | None = None
    config: str | None = Field(default=None, min_length=1)
    request: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_choice_requirements(self) -> "PartDecisionSpec":
        if self.choice == "skip":
            if self.mode is not None:
                raise ValueError("choice=skip 时不能给 mode")
            if self.config is not None:
                raise ValueError("choice=skip 时不能给 config")
            if self.request is not None:
                raise ValueError("choice=skip 时不能给 request")
        elif self.choice == "conservative":
            if self.config is not None:
                raise ValueError("choice=conservative 使用默认规则，不能给 config；需要配置请用 fine/custom")
            if self.request is not None:
                raise ValueError("choice=conservative 不能给 request；自定义内容请用 custom")
        else:  # fine / custom
            if self.config is None:
                raise ValueError(f"choice={self.choice} 必须给 config（SIM-GEOM-OPT YAML）")
            if self.request is not None and self.choice != "custom":
                raise ValueError("request 只允许用于 choice=custom")
        return self


class Gate1DecisionsSpec(StrictModel):
    schema_version: Literal["1.0"]
    decisions: dict[str, PartDecisionSpec] = Field(min_length=1)

    @field_validator("decisions")
    @classmethod
    def validate_decision_keys(cls, value: dict[str, PartDecisionSpec]) -> dict[str, PartDecisionSpec]:
        for key in value:
            if not re.fullmatch(_PART_ID_PATTERN, key):
                raise ValueError(f"decisions 键 {key!r} 不是合法的子零件 id")
        return value


@dataclass(frozen=True)
class LoadedAssemblyPart:
    id: str
    file: Path
    provenance: PartProvenanceSpec | None = None


@dataclass(frozen=True)
class LoadedAssembly:
    manifest_path: Path
    spec: AssemblySpec
    parts: tuple[LoadedAssemblyPart, ...]


@dataclass(frozen=True)
class LoadedPartDecision:
    part_id: str
    choice: str
    mode: str | None
    config_path: Path | None
    request: str | None


@dataclass(frozen=True)
class LoadedDecisions:
    path: Path
    parts: tuple[LoadedPartDecision, ...]


def _resolve_relative(base_dir: Path, raw: str, *, label: str) -> Path:
    """Resolve a manifest/config path strictly under *base_dir*.

    Absolute paths, ``~`` expansion, Windows drive/UNC paths and any ``..``
    component are rejected so manifests remain portable and cannot reference
    files outside their own directory tree.  Symlinks that escape *base_dir*
    are also rejected after ``resolve()``.
    """
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise AssemblyInputError(f"{label} 必须为非空相对路径字符串: {raw!r}")
    if raw.startswith("~"):
        raise AssemblyInputError(f"{label} 不允许使用 ~ 家目录路径: {raw!r}")
    if (
        Path(raw).is_absolute()
        or Path(raw).drive
        or PurePosixPath(raw).is_absolute()
        or PureWindowsPath(raw).is_absolute()
        or PureWindowsPath(raw).drive
    ):
        raise AssemblyInputError(f"{label} 必须是相对路径（禁止绝对路径/盘符/UNC）: {raw!r}")
    parts = Path(raw).parts
    if any(part == ".." for part in parts):
        raise AssemblyInputError(f"{label} 禁止包含 '..' 路径段: {raw!r}")
    base = base_dir.resolve()
    candidate = (base / raw).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise AssemblyInputError(
            f"{label} 解析后逃逸出基准目录 {base}: {raw!r} -> {candidate}"
        ) from exc
    return candidate


def _validate_step_suffix(path: Path, label: str) -> None:
    if path.suffix.lower() not in _STEP_SUFFIXES:
        raise AssemblyInputError(
            f"{label} 必须是 STEP/STP 文件（.step/.stp），收到: {path}"
        )


def load_assembly_file(path: str | Path) -> LoadedAssembly:
    """Parse and validate ``assembly.yaml``; part paths must stay under its dir.

    The manifest path itself is resolved to its real path (symlinked manifests
    resolve relative paths against the real manifest directory); each part
    ``file`` must be relative, free of ``~``/``..`` escapes, and stay inside the
    manifest directory after symlink resolution.
    """
    manifest_path = Path(path).expanduser().resolve()
    if not manifest_path.is_file():
        raise FileNotFoundError(f"装配清单不存在: {manifest_path}")
    raw = load_yaml_strict(manifest_path, label="装配清单")
    if not isinstance(raw, dict):
        raise AssemblyInputError(
            f"装配清单顶层必须是 mapping，实际为 {type(raw).__name__}: {manifest_path}"
        )
    try:
        spec = AssemblySpec.model_validate(raw)
    except ValidationError as exc:
        raise AssemblyInputError(f"装配清单校验失败 ({manifest_path}):\n{exc}") from exc
    parts: list[LoadedAssemblyPart] = []
    seen_files: dict[Path, str] = {}
    for part in spec.parts:
        part_file = _resolve_relative(
            manifest_path.parent, part.file, label=f"子零件 {part.id!r} 的 file"
        )
        if not part_file.is_file():
            raise FileNotFoundError(
                f"子零件 {part.id!r} 模型文件不存在: {part_file}"
            )
        _validate_step_suffix(part_file, f"子零件 {part.id!r}")
        if part_file in seen_files:
            raise AssemblyInputError(
                f"子零件 {part.id!r} 与 {seen_files[part_file]!r} 指向同一个模型文件 "
                f"{part_file}；同一文件不能声明为两个子零件"
            )
        seen_files[part_file] = part.id
        parts.append(LoadedAssemblyPart(id=part.id, file=part_file, provenance=part.provenance))
    return LoadedAssembly(manifest_path=manifest_path, spec=spec, parts=tuple(parts))


def _validate_config_mode(config_path: Path, expected_mode: str, part_id: str) -> None:
    raw = load_yaml_strict(config_path, label=f"子零件 {part_id} 的优化配置")
    if not isinstance(raw, dict):
        raise AssemblyInputError(
            f"子零件 {part_id!r} 的优化配置顶层必须为 mapping: {config_path}"
        )
    config_mode = raw.get("mode")
    if config_mode is not None:
        if not isinstance(config_mode, str) or config_mode not in OPTIMIZER_MODES:
            raise AssemblyInputError(
                f"子零件 {part_id!r} 的优化配置 mode 非法: {config_mode!r}；"
                f"允许值: {', '.join(OPTIMIZER_MODES)}"
            )
        if config_mode != expected_mode:
            raise AssemblyInputError(
                f"子零件 {part_id!r} 的优化配置 mode={config_mode!r} 与决策 mode={expected_mode!r} 不一致"
            )


def load_decisions_file(path: str | Path, assembly: LoadedAssembly) -> LoadedDecisions:
    """Parse ``gate1_decisions.yaml`` and require one decision for every part."""
    decisions_path = Path(path).expanduser().resolve()
    if not decisions_path.is_file():
        raise FileNotFoundError(f"门 1 决策文件不存在: {decisions_path}")
    raw = load_yaml_strict(decisions_path, label="门 1 决策")
    if not isinstance(raw, dict):
        raise AssemblyInputError(
            f"门 1 决策文件顶层必须是 mapping，实际为 {type(raw).__name__}: {decisions_path}"
        )
    try:
        spec = Gate1DecisionsSpec.model_validate(raw)
    except ValidationError as exc:
        raise AssemblyInputError(f"门 1 决策校验失败 ({decisions_path}):\n{exc}") from exc

    expected_ids = [part.id for part in assembly.parts]
    given_ids = list(spec.decisions)
    missing = [pid for pid in expected_ids if pid not in spec.decisions]
    extra = [pid for pid in given_ids if pid not in expected_ids]
    if missing or extra:
        detail = []
        if missing:
            detail.append("缺少子零件决策: " + ", ".join(missing))
        if extra:
            detail.append("未知子零件决策: " + ", ".join(extra))
        raise AssemblyInputError("门 1 决策必须覆盖且仅覆盖装配清单中的子零件；" + "；".join(detail))

    loaded: list[LoadedPartDecision] = []
    for part in assembly.parts:
        decision = spec.decisions[part.id]
        mode = DEFAULT_OPTIMIZER_MODE if decision.mode is None else decision.mode
        if mode not in OPTIMIZER_MODES:
            raise AssemblyInputError(
                f"子零件 {part.id!r} 的 mode={mode!r} 不在允许值 {OPTIMIZER_MODES}"
            )
        config_path: Path | None = None
        if decision.config is not None:
            config_path = _resolve_relative(
                decisions_path.parent,
                decision.config,
                label=f"子零件 {part.id!r} 的 config",
            )
            if not config_path.is_file():
                raise FileNotFoundError(
                    f"子零件 {part.id!r} 的优化配置不存在: {config_path}"
                )
            _validate_config_mode(config_path, mode, part.id)
        loaded.append(
            LoadedPartDecision(
                part_id=part.id,
                choice=decision.choice,
                mode=mode if decision.choice != "skip" else None,
                config_path=config_path,
                request=decision.request,
            )
        )
    return LoadedDecisions(path=decisions_path, parts=tuple(loaded))
