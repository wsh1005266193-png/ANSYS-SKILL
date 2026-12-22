"""Safe YAML loading with duplicate-key rejection and relative model lookup."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .models import CaseSpec


class DuplicateKeyError(ValueError):
    """Raised when a YAML mapping repeats a key (PyYAML otherwise keeps last)."""


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    # Explicit keys must be unique.  Merge keys (``<<: *anchor``) are handled
    # separately: explicit keys may legitimately override merged keys, so the
    # duplicate check runs over explicit keys only, then PyYAML's
    # flatten_mapping applies standard merge precedence.
    explicit_keys: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        if key_node.tag == "tag:yaml.org,2002:merge":
            continue
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in explicit_keys
        except TypeError as exc:
            raise DuplicateKeyError(f"YAML 键不可哈希: {key!r}") from exc
        if duplicate:
            raise DuplicateKeyError(f"YAML 存在重复键: {key!r} (line {key_node.start_mark.line + 1})")
        explicit_keys[key] = value_node
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            hash(key)
        except TypeError as exc:
            raise DuplicateKeyError(f"YAML 键不可哈希: {key!r}") from exc
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


@dataclass(frozen=True)
class CaseBundle:
    case: CaseSpec
    source_path: Path
    model_path: Path


def load_yaml_strict(path: str | Path, *, label: str = "YAML") -> Any:
    """Load a YAML file with duplicate-key rejection (shared strict reader)."""
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"{label} 文件不存在: {source}")
    try:
        return yaml.load(source.read_text(encoding="utf-8-sig"), Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"{label} YAML 语法错误 ({source}): {exc}") from exc


def parse_case_dict(data: dict[str, Any]) -> CaseSpec:
    if not isinstance(data, dict):
        raise ValueError(f"case YAML 顶层必须是 mapping，实际为 {type(data).__name__}")
    return CaseSpec.model_validate(data)


def load_case_file(path: str | Path, *, check_model_exists: bool = True) -> CaseBundle:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"case 文件不存在: {source}")
    try:
        raw = yaml.load(source.read_text(encoding="utf-8-sig"), Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"case YAML 语法错误 ({source}): {exc}") from exc
    try:
        case = parse_case_dict(raw)
    except ValidationError as exc:
        raise ValueError(f"case 输入校验失败 ({source}):\n{exc}") from exc
    model_path = Path(case.model.file).expanduser()
    if not model_path.is_absolute():
        model_path = (source.parent / model_path).resolve()
    if check_model_exists and not model_path.is_file():
        raise FileNotFoundError(f"model.file 不存在: {model_path}")
    return CaseBundle(case=case, source_path=source, model_path=model_path)
