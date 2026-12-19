"""Mechanical 冒烟测试（阶段 B §2.3/§2.5）：headless 控制台/grpc 模式启动 + license checkout。

不使用 embedded/pythonnet（避免与本机 Python 版本强耦合，方案 §10 风险 9）。
启动成功 = 真实 checkout 了 Mechanical 许可；再回读版本作为连接证据。
"""
import sys
import traceback
import re
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from logging_setup import setup  # noqa: E402
from solver_lock import SolverLock  # noqa: E402


def is_valid_sentinel(value: object) -> bool:
    """ACT 脚本返回必须是 ``MECH-SMOKE-OK <版本号>``（整串精确匹配），
    避免异常/回显文本里恰好包含哨兵子串时误判通过。"""
    return isinstance(value, str) and re.fullmatch(r"MECH-SMOKE-OK \d+(?:\.\d+)+", value.strip()) is not None


def main() -> int:
    log = setup("stageB", "smoke_mech")
    try:
        with SolverLock("smoke_mech", timeout_s=120):
            from ansys.mechanical.core import launch_mechanical  # noqa: E402

            log.detail("launch_mechanical(version=252, transport_mode='insecure') 控制台/grpc 模式启动中（约1-3分钟）")
            # 本机 2025 R2 为基线版（无 SP），不支持 secure gRPC，必须用 insecure 传输模式
            mech = launch_mechanical(version=252, transport_mode="insecure")
            try:
                log.info("OK: Mechanical 进程启动并建立 grpc 连接")

                # 连接证据：ACT 脚本必须真实执行并返回哨兵；仅连上 gRPC 不算通过。
                probe_results = {}
                try:
                    probe_results["version"] = getattr(mech, "version", None)
                except Exception as e:  # noqa: BLE001
                    probe_results["version"] = f"不可读: {e}"
                if not hasattr(mech, "run_python_script"):
                    raise RuntimeError("Mechanical gRPC 对象缺少 run_python_script，无法验证 ACT 通道")
                probe_results["script_channel"] = "run_python_script"
                try:
                    script_return = mech.run_python_script(
                        "'MECH-SMOKE-OK ' + __import__('sys').version.split()[0]"
                    )
                except Exception as e:
                    probe_results["script_result"] = f"FAIL: {e}"
                    log.detail(f"探测结果: {probe_results}")
                    raise RuntimeError(f"Mechanical ACT 脚本通道执行失败: {e}") from e
                probe_results["script_return"] = str(script_return)
                probe_results["script_result"] = (
                    "OK" if is_valid_sentinel(script_return) else "FAIL"
                )
                log.detail(f"探测结果: {probe_results}")
                if probe_results["script_result"] != "OK":
                    raise RuntimeError(
                        f"Mechanical ACT 脚本未返回预期哨兵，不判定通过: {script_return!r}"
                    )
                log.info(f"OK: Mechanical 冒烟通过 version={probe_results.get('version')} "
                         f"script_channel=run_python_script script_return={script_return}")
            finally:
                try:
                    mech.exit()
                except Exception as exit_error:  # noqa: BLE001
                    log.detail(f"mech.exit 清理失败: {type(exit_error).__name__}: {exit_error}")

            log.info(f"日志全文: {log.path}")
            return 0
    except Exception as e:  # noqa: BLE001
        log.detail(traceback.format_exc())
        log.info(f"FAIL: Mechanical 冒烟失败: {type(e).__name__}: {e}")
        log.detail(f"日志全文: {log.path}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
