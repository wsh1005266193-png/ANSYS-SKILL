"""Strict YAML loading for mesh spec files (duplicate keys are rejected)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


class DuplicateKeyError(ValueError):
    """A YAML mapping repeats a key; PyYAML would otherwise keep the last one."""


class _UniqueKeyLoader(yaml.SafeLoader):
    pass


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError as exc:
            raise DuplicateKeyError(f"YAML 键不可哈希: {key!r}") from exc
        if duplicate:
            raise DuplicateKeyError(f"YAML 存在重复键: {key!r} (line {key_node.start_mark.line + 1})")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load_yaml_mapping(path: str | Path, *, label: str = "YAML") -> dict[str, Any]:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"{label} 文件不存在: {source}")
    try:
        raw = yaml.load(source.read_text(encoding="utf-8-sig"), Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"{label} YAML 语法错误 ({source}): {exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{label} 顶层必须是 mapping，实际 {type(raw).__name__}")
    return raw
