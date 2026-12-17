"""MAPDL 冒烟测试（阶段 B §2.3/§2.5）：真实启动 ANSYS252.exe → license checkout → 最小算例求解。

纪律：失败回传具体错误与 feature 名；全文日志落盘 logs/，控制台只回传摘要。
单位制：mm-N-MPa 一致单位（悬臂块端部集中力）。
"""
import shutil
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from logging_setup import setup  # noqa: E402
from solver_lock import SolverLock  # noqa: E402

EXEC = r"G:\Program Files\ANSYS Inc\v252\ansys\bin\winx64\ANSYS252.exe"
JOB = Path(r"G:\ansys_work\smoke_mapdl")
_VERIFICATION_MARKER = "VERIFICATION RUN"


def validate_solver_outputs(output_texts: dict[str, str]) -> None:
    """检查完整求解输出；无有效 stdout 或出现验证模式标记均 fail-fast。"""
    nonempty_out = [
        name for name, text in output_texts.items()
        if name.lower().endswith(".out") and text.strip()
    ]
    if not nonempty_out:
        raise RuntimeError("未找到非空 MAPDL .out 输出，无法确认求解器许可与求解状态，不判定通过")
    bad_files = [
        name for name, text in output_texts.items()
        if _VERIFICATION_MARKER in text.upper()
    ]
    if bad_files:
        raise RuntimeError(
            "MAPDL 处于 VERIFICATION RUN 模式：求解器许可（feature 'ansys'）checkout 失败，"
            f"结果无效；命中完整输出文件: {', '.join(bad_files)}。"
            "请先解决许可问题（详见阶段B报告），不得将验证模式结果当真。"
        )


def main() -> int:
    log = setup("stageB", "smoke_mapdl")
    JOB.mkdir(parents=True, exist_ok=True)
    # 上次异常退出可能遗留 MAPDL 锁文件；确认无 ANSYS 求解进程后再清理
    lock = JOB / "file.lock"
    if lock.exists():
        try:
            lock.unlink()
            log.detail(f"已清理遗留锁文件: {lock}")
        except OSError as e:
            raise RuntimeError(
                f"无法清理 {lock}（{e}）。可能有 MAPDL 进程仍占用该目录，"
                "请确认 ANSYS 求解进程后再运行。") from e
    try:
        with SolverLock("smoke_mapdl", timeout_s=120):
            from ansys.mapdl.core import launch_mapdl  # noqa: E402

            log.detail(f"launch_mapdl: exe={EXEC} job={JOB}")
            mapdl = launch_mapdl(exec_file=EXEC, run_location=str(JOB), nproc=2,
                                 override=True, additional_switches="-smp")
            try:
                log.info(f"OK: MAPDL gRPC 连接成功 version={mapdl.version}")

                # 最小算例：mm/MPa 悬臂块
                mapdl.prep7()
                mapdl.et(1, 186)
                mapdl.block(0, 100, 0, 10, 0, 10)
                mapdl.esize(5)
                mapdl.vmesh("ALL")
                mapdl.mp("EX", 1, 210000.0)
                mapdl.mp("NUXY", 1, 0.3)
                mapdl.nsel("S", "LOC", "Z", 0)
                mapdl.d("ALL", "ALL", 0)
                mapdl.allsel()
                mapdl.nsel("S", "LOC", "Z", 100)
                mapdl.f("ALL", "FY", 10.0)
                mapdl.allsel()
                mapdl.slashsolu()
                solve_out = mapdl.solve()
                log.detail(f"--- SOLVE 返回对象 ---\n{solve_out}")

                # 求解全文输出回拷至 logs/（PyMAPDL 实际输出文件为 .__tmp__.out）。
                # 许可校验必须读取完整 .out/.err：验证模式标记可能在 2000 字符之后。
                output_texts: dict[str, str] = {}
                for name in (".__tmp__.out", ".__tmp__.err", "file.out", "file.err"):
                    src = JOB / name
                    if src.exists():
                        dst = Path(log.path).parent / f"{name.replace('.', '_')}_smoke_mapdl.txt"
                        shutil.copy2(src, dst)
                        text = src.read_text(encoding="utf-8", errors="ignore")
                        output_texts[name] = text
                        lic_lines = [ln.strip() for ln in text.splitlines()
                                     if any(t in ln.upper() for t in ("LICENSE", "VERIFICATION", "PRODUCT"))]
                        log.detail(f"{name} 许可相关行: {lic_lines[:10]}")
                validate_solver_outputs(output_texts)

                mapdl.post1()
                mapdl.set(1, 1)
                umax = float(mapdl.post_processing.nodal_displacement("Y").max())
                smax = float(mapdl.post_processing.nodal_eqv_stress().max())
                log.info(f"OK: 求解收敛 umax={umax:.4f} mm  smax={smax:.1f} MPa")
                log.info(f"OK: 冒烟通过。日志: {log.path}")
                return 0
            finally:
                try:
                    mapdl.exit()
                except Exception as exit_error:  # noqa: BLE001
                    log.detail(f"mapdl.exit 清理失败: {type(exit_error).__name__}: {exit_error}")
    except Exception as e:  # noqa: BLE001 —— fail-fast 前必须落盘
        log.detail(traceback.format_exc())
        log.info(f"FAIL: MAPDL 冒烟失败: {type(e).__name__}: {e}")
        log.detail(f"日志全文: {log.path}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
