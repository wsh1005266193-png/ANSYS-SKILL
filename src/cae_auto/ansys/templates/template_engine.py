"""IronPython 模板片段加载与渲染辅助（WP9 试点）。

模板中的 ``@SNIPPET_<NAME>@`` 占位符会按 ``snippets/<name>.py.tmpl`` 加载片段内容
并交给 ``_iron_helpers.render_template`` 统一完成占位符替换、残留校验和 ASCII 校验。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Mapping

from .._iron_helpers import iron_string, render_template

SNIPPET_DIR = Path(__file__).resolve().parent / "snippets"
_SNIPPET_TOKEN_RE = re.compile(r"@SNIPPET_([A-Z0-9_]+)@")


def load_snippet(name: str) -> str:
    """读取 ``snippets/<name>.py.tmpl``（按字节解码 UTF-8，保留原始换行）。"""
    path = SNIPPET_DIR / f"{name}.py.tmpl"
    return path.read_bytes().decode("utf-8")


def expand_snippets(template: str) -> str:
    """把模板中的 ``@SNIPPET_<NAME>@`` 占位符展开为对应片段内容。

    未知片段名（缺少 ``snippets/<name>.py.tmpl``）直接抛 ``ValueError``，
    并列出当前可用片段，便于定位拼写错误。
    """

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        name = match.group(1).lower()
        path = SNIPPET_DIR / f"{name}.py.tmpl"
        if not path.is_file():
            available = sorted(
                item.name[: -len(".py.tmpl")]
                for item in SNIPPET_DIR.glob("*.py.tmpl")
            )
            raise ValueError(
                f"未知的 IronPython 模板片段占位符 {token}：缺少 snippets/{name}.py.tmpl"
                f"（可用片段: {available!r}）"
            )
        return load_snippet(name)

    return _SNIPPET_TOKEN_RE.sub(_replace, template)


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
    return render_template(
        expand_snippets(template),
        dict(replacements),
        allowed_leftover,
        missing_message=missing_message,
        ascii_message=ascii_message,
    )

def render_readback_script(template: str) -> str:
    """展开片段并校验 Mechanical readback 脚本。

    仅允许 ``@ROUND_DIR@`` 这一运行时占位符残留；其它残留或非 ASCII 直接报错。
    """
    script = expand_snippets(template)
    leftover = sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))
    unexpected = [token for token in leftover if token != "@ROUND_DIR@"]
    if unexpected:
        raise RuntimeError(f"生成的 Mechanical readback 含未替换占位符: {unexpected!r}")
    if not script.isascii():
        raise RuntimeError("生成的 Mechanical readback 不是 ASCII")
    return script


def render_thermal_chain_journal(
    template: str,
    round_dir: str | Path,
    *,
    geometry_file: str | Path,
    setup_script_name: str = "mech_setup.py",
    readback_script_name: str | None = "mech_readback.py",
    setup_timeout_s: int = 420,
    finalize_update: bool = True,
    ascii_message: str = "生成的 Mechanical 脚本不是 ASCII",
) -> str:
    """渲染 thermal 链 Workbench journal（展开片段 + 校验，各模块共用流程）。"""
    rdir = Path(round_dir).resolve()
    geom = Path(geometry_file).resolve()
    if not str(geom).isascii():
        raise ValueError(f"geometry_file 必须为 ASCII 路径: {geom}")
    if readback_script_name is not None and not finalize_update:
        raise ValueError("finalize_update=False 时不能提供 readback_script_name")
    replacements = {
        "@ROUND_DIR@": iron_string(rdir),
        "@GEOM_FILE@": iron_string(geom),
        "@SETUP_NAME@": iron_string(setup_script_name),
        "@READBACK_NAME@": iron_string(readback_script_name) if readback_script_name else "None",
        "@SETUP_TIMEOUT_S@": str(int(setup_timeout_s)),
        "@FINALIZE_UPDATE@": "True" if finalize_update else "False",
    }
    return render_with_snippets(
        template, replacements, (), ascii_message=ascii_message
    )
