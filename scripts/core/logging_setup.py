"""统一日志：全文落盘 logs/，控制台只回传摘要（任务书 §10 纪律）。

用法::

    from logging_setup import setup
    log = setup("stageB", "smoke_mapdl")      # log.info=摘要(控制台+文件), log.detail=全文(仅文件)
    log.detail("超长求解输出 ...")
    log.info("求解收敛: OK")
"""
import datetime
import logging
import sys
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]  # ansys-automation/


def setup(stage: str, name: str, logs_root: Path | None = None) -> logging.Logger:
    """创建阶段/模块命名的 logger；返回的 logger 附加属性 .path 为日志文件路径。"""
    # 中文 Windows 控制台默认 GBK，打印 ³/✅ 等字符会 UnicodeEncodeError，强制 UTF-8
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    root = Path(logs_root) if logs_root else _PACKAGE_ROOT / "logs"
    d = root / stage
    d.mkdir(parents=True, exist_ok=True)
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    path = d / f"{name}_{ts}.log"

    lg = logging.getLogger(f"{stage}.{name}")
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    if lg.handlers:  # 防重复初始化
        for h in list(lg.handlers):
            lg.removeHandler(h)

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    lg.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setLevel(logging.INFO)
    sh.setFormatter(logging.Formatter("%(message)s"))
    lg.addHandler(sh)

    lg.path = str(path)  # type: ignore[attr-defined]
    lg.detail = lg.debug  # type: ignore[attr-defined]
    return lg
