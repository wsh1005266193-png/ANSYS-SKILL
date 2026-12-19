"""AEDT/Icepak 独立探测（阶段 B §2.3 / §7）：实测 pyaedt 能否找到并启动本机 AEDT。

已知事实：v252 目录树内未发现 ansysedt.exe，lic 文件无 Icepak feature。
本脚本目的：用 pyaedt 实测确认失败形态并回传具体错误，不做任何绕过。
"""
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from logging_setup import setup  # noqa: E402
from solver_lock import SolverLock  # noqa: E402


def main() -> int:
    log = setup("stageB", "probe_aedt")
    try:
        import ansys.aedt.core  # noqa: E402
        log.detail(f"pyaedt 包版本: {ansys.aedt.core.__version__}")
    except Exception as e:  # noqa: BLE001
        log.detail(traceback.format_exc())
        log.info(f"FAIL: ansys-aedt-core 导入失败: {e}")
        return 1

    # 先做可执行文件存在性静态检查（不启动桌面）
    awp_root = r"G:\Program Files\ANSYS Inc\v252"
    candidates = [rf"{awp_root}\Win64\ansysedt.exe",
                  rf"{awp_root}\AnsysEM\Win64\ansysedt.exe",
                  r"G:\Program Files\ANSYS Inc\AnsysEM\v252\Win64\ansysedt.exe"]
    found = [c for c in candidates if Path(c).is_file()]
    if not found:
        log.info("FAIL: ansysedt.exe 未找到（候选位置全部不存在）：")
        for c in candidates:
            log.detail(f"  - {c}")
        log.info("FAIL: 许可 feature 'Icepak' 亦不在 ansyslmd.lic 中（详见 probe_env_report.md）")
        log.info("结论: AEDT/Icepak 未安装且无许可 feature —— Icepak 线被阻塞，需补装 AEDT 模块并确认许可后重测")
        return 1

    # 找到了才做真实启动 checkout；与其他求解脚本共用互斥锁，release 放 finally
    lock = SolverLock("probe_aedt", timeout_s=120)
    try:
        lock.acquire()
    except Exception as e:  # noqa: BLE001
        log.detail(traceback.format_exc())
        log.info(f"FAIL: 获取求解锁失败: {type(e).__name__}: {e}")
        return 1
    ipk = None
    checkout_error: BaseException | None = None
    release_error: BaseException | None = None
    try:
        try:
            from ansys.aedt.core import Icepak  # noqa: E402
            ipk = Icepak(version="2025.2", non_graphical=True, new_desktop_session=True)
            version = ipk.odesktop.GetVersion()
            log.info(f"OK: AEDT 启动并 checkout 成功 version={version}")
        except Exception as e:  # noqa: BLE001
            checkout_error = e
            log.detail(traceback.format_exc())
            log.info(f"FAIL: AEDT/Icepak 真实 checkout/启动失败: {type(e).__name__}: {e}")
        finally:
            if ipk is not None:
                try:
                    ipk.release_desktop(close_projects=False, close_desktop=True)
                except Exception as e:  # noqa: BLE001
                    release_error = e
                    log.detail(traceback.format_exc())
                    log.info(
                        f"FAIL: release_desktop 释放 AEDT 桌面失败（桌面进程可能残留）: "
                        f"{type(e).__name__}: {e}"
                    )
        if checkout_error is not None or release_error is not None:
            return 1
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
