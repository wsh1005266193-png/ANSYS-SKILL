"""planning 层共享的映射错误类型。

这些异常只继承 ``ValueError``，不依赖任何 resolver 模块；``_common`` 与各
resolver 都从这里导入，避免 ``_common`` 反向依赖 ``static_resolver``。
旧路径 ``cae_auto.planning.static_resolver.<Error>`` 继续重导出同一类对象。
"""

from __future__ import annotations


class StaticMappingError(ValueError):
    """Base class for contract-to-static-solver mapping errors."""


class MissingSelectionRule(StaticMappingError):
    pass


class SelectionResolutionError(StaticMappingError):
    pass


class UnsupportedStaticScope(StaticMappingError):
    pass


class MissingExplicitMaterialProperties(StaticMappingError):
    pass


__all__ = [
    "MissingExplicitMaterialProperties",
    "MissingSelectionRule",
    "SelectionResolutionError",
    "StaticMappingError",
    "UnsupportedStaticScope",
]
