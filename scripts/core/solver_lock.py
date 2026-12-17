"""求解互斥文件锁：防止多子智能体在同一 ANSYS 许可上并发求解（任务书 §8）。

锁文件放 logs/.solver.lock，内容为持锁者信息。超时未获取则抛 TimeoutError（fail-fast，不静默）。
"""
import datetime
import os
import time
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
LOCK_PATH = _PACKAGE_ROOT / "logs" / ".solver.lock"


class SolverLock:
    def __init__(self, holder: str, timeout_s: float = 600.0, poll_s: float = 2.0):
        self.holder = holder
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self._acquired = False

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout_s
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                # O_EXCL 原子创建：文件已存在则失败
                fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(f"holder={self.holder} at={datetime.datetime.now().isoformat()}")
                self._acquired = True
                return
            except FileExistsError:
                # 过期锁自动清理（持锁进程超过 6 小时视为遗留）
                try:
                    age = time.time() - LOCK_PATH.stat().st_mtime
                    if age > 6 * 3600:
                        LOCK_PATH.unlink()
                        continue
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        f"SolverLock: 等待 {self.timeout_s}s 未获得求解锁（被 {LOCK_PATH.read_text(encoding='utf-8')} 占用）。"
                        "另一求解正在进行，串行重试。"
                    )
                time.sleep(self.poll_s)

    def release(self) -> None:
        if self._acquired:
            try:
                LOCK_PATH.unlink()
            except OSError:
                pass
            self._acquired = False

    def __enter__(self) -> "SolverLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()
