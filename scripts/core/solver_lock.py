"""求解互斥文件锁：防止多子智能体在同一 ANSYS 许可上并发求解（任务书 §8）。

锁文件放 logs/.solver.lock，内容为 JSON 持锁者信息（owner token / pid / holder / 时间）。
超时未获取则抛 TimeoutError（fail-fast，不静默）。

归属安全要点：
- 建锁用 O_EXCL，写入内容失败立即清理自己刚建的文件，不留空锁；
- 只有"超龄（mtime 超过 stale_after_s）"的锁才可回收，回收在独立的 .reclaim 锁内复核后执行，
  避免两个等待者同时回收/误删对方刚建的新锁；
- release 仅当锁内容 owner token 仍等于自己时才删除，避免删掉后继者的锁。
"""
import datetime
import json
import os
import time
import uuid
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[2]
LOCK_PATH = _PACKAGE_ROOT / "logs" / ".solver.lock"
_STALE_AFTER_S = 6 * 3600
_RECLAIM_STALE_AFTER_S = 60.0


def _reclaim_path() -> Path:
    return LOCK_PATH.with_name(LOCK_PATH.name + ".reclaim")


def _read_lock(path: Path) -> dict | None:
    """读取并解析锁内容；文件不存在、损坏或非 JSON 对象时返回 None。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _lock_age_s(path: Path) -> float | None:
    try:
        return time.time() - path.stat().st_mtime
    except OSError:
        return None


class SolverLock:
    def __init__(
        self,
        holder: str,
        timeout_s: float = 600.0,
        poll_s: float = 2.0,
        stale_after_s: float = _STALE_AFTER_S,
    ):
        self.holder = holder
        self.timeout_s = timeout_s
        self.poll_s = poll_s
        self.stale_after_s = stale_after_s
        self._acquired = False
        self._token: str | None = None

    def _payload(self) -> bytes:
        assert self._token is not None
        return json.dumps(
            {
                "owner": self._token,
                "holder": self.holder,
                "pid": os.getpid(),
                "acquired_at": datetime.datetime.now().isoformat(),
            },
            ensure_ascii=False,
        ).encode("utf-8")

    def _try_create(self) -> bool:
        """原子创建一个带完整内容的锁；已存在返回 False。"""
        token = uuid.uuid4().hex
        try:
            fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        self._token = token
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(self._payload())
                f.flush()
                os.fsync(f.fileno())
        except BaseException:
            # 写内容失败：清理自己刚建的空/半截锁，避免遗留 6 小时死锁
            self._token = None
            try:
                LOCK_PATH.unlink()
            except OSError:
                pass
            raise
        self._acquired = True
        return True

    def _release_reclaim(self, fd_path: Path) -> None:
        try:
            fd_path.unlink()
        except OSError:
            pass

    def _try_reclaim_stale(self, observed_token: object, observed_mtime_ns: int) -> bool:
        """在 .reclaim 锁保护下复核并删除仍为同一陈旧锁的文件。"""
        reclaim = _reclaim_path()
        try:
            rfd = os.open(reclaim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            # 回收者崩溃遗留的 .reclaim：足够老才清理，降低永久卡死风险
            age = _lock_age_s(reclaim)
            if age is not None and age > _RECLAIM_STALE_AFTER_S:
                try:
                    reclaim.unlink()
                except OSError:
                    pass
            return False
        try:
            os.write(rfd, json.dumps({"pid": os.getpid(), "at": time.time()}).encode("utf-8"))
        finally:
            os.close(rfd)
        try:
            try:
                st = LOCK_PATH.stat()
            except OSError:
                return True  # 已被别人删掉，交由外层重试创建
            if st.st_mtime_ns != observed_mtime_ns:
                return False  # 复核时已是另一把锁，绝不删除
            data = _read_lock(LOCK_PATH)
            token = data.get("owner") if isinstance(data, dict) else None
            if token != observed_token:
                return False
            if time.time() - st.st_mtime <= self.stale_after_s:
                return False
            try:
                LOCK_PATH.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                return False
            return True
        finally:
            self._release_reclaim(reclaim)

    def _timeout_error(self) -> TimeoutError:
        try:
            raw = LOCK_PATH.read_text(encoding="utf-8")
            data = _read_lock(LOCK_PATH)
            desc = (
                f"holder={data.get('holder')!r} pid={data.get('pid')!r}"
                if data
                else f"锁内容不可解析: {raw[:200]!r}"
            )
        except OSError as exc:
            desc = f"无法读取锁文件: {type(exc).__name__}: {exc}"
        return TimeoutError(
            f"SolverLock: 等待 {self.timeout_s}s 未获得求解锁（{desc}）。另一求解正在进行，串行重试。"
        )

    def acquire(self) -> None:
        deadline = time.monotonic() + self.timeout_s
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        while True:
            if self._try_create():
                return
            # 已存在：仅在超龄且内容归属一致时回收
            try:
                st = LOCK_PATH.stat()
            except FileNotFoundError:
                st = None
            except OSError:
                st = None
            if st is not None and time.time() - st.st_mtime > self.stale_after_s:
                data = _read_lock(LOCK_PATH)
                observed_token = data.get("owner") if isinstance(data, dict) else None
                if self._try_reclaim_stale(observed_token, st.st_mtime_ns):
                    continue
            if time.monotonic() > deadline:
                raise self._timeout_error()
            time.sleep(self.poll_s)

    def release(self) -> None:
        if not self._acquired:
            return
        token = self._token
        self._acquired = False
        self._token = None
        if token is None:
            return
        data = _read_lock(LOCK_PATH)
        if not isinstance(data, dict) or data.get("owner") != token:
            return  # 锁已被他人回收/替换：不删除不属于自己的锁
        try:
            LOCK_PATH.unlink()
        except OSError:
            pass

    def __enter__(self) -> "SolverLock":
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()


if __name__ == "__main__":
    # 最小自测：获取→释放→再次获取
    with SolverLock("selftest", timeout_s=5, poll_s=0.05):
        assert LOCK_PATH.is_file()
    assert not LOCK_PATH.exists()
    print("OK solver_lock selftest")
