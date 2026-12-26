"""IronPython 模板片段加载与渲染辅助（WP9 试点）。

模板中的 ``@SNIPPET_<NAME>@`` 占位符会按 ``snippets/<name>.py.tmpl`` 加载片段内容
并交给 ``_iron_helpers.render_template`` 统一完成占位符替换、残留校验和 ASCII 校验。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping

from .._iron_helpers import render_template

SNIPPET_DIR = Path(__file__).resolve().parent / "snippets"
_SNIPPET_TOKEN_RE = re.compile(r"@SNIPPET_([A-Z0-9_]+)@")


def load_snippet(name: str) -> str:
    """读取 ``snippets/<name>.py.tmpl``（按字节解码 UTF-8，保留原始换行）。"""
    path = SNIPPET_DIR / f"{name}.py.tmpl"
    return path.read_bytes().decode("utf-8")


def snippet_replacements(template: str) -> dict[str, str]:
    """按模板中出现的 ``@SNIPPET_XXX@`` 占位符加载对应片段（小写文件名）。"""
    names = sorted(set(_SNIPPET_TOKEN_RE.findall(template)))
    return {f"@SNIPPET_{name}@": load_snippet(name.lower()) for name in names}


def render_with_snippets(
    template: str,
    replacements: Mapping[str, str],
    allowed_leftover: tuple[str, ...],
    *,
    missing_message: str = "渲染后仍残留未替换占位符",
    ascii_message: str = "生成的 Mechanical 脚本不是 ASCII",
) -> str:
    """展开模板片段后执行与 ``_iron_helpers.render_template`` 相同的 fail-closed 渲染。"""
    combined = {**snippet_replacements(template), **dict(replacements)}
    return render_template(
        template,
        combined,
        allowed_leftover,
        missing_message=missing_message,
        ascii_message=ascii_message,
    )
