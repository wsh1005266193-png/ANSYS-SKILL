"""MAPDL 冒烟测试（阶段 B §2.3/§2.5）：真实启动 ANSYS252.exe → license checkout → 最小算例求解。

纪律：失败回传具体错误与 feature 名；全文日志落盘 logs/，控制台只回传摘要。
单位制：mm-N-MPa 一致单位（悬臂块端部集中力）。
"""
import math
import os
import shutil
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core"))
from logging_setup import setup  # noqa: E402
from solver_lock import SolverLock  # noqa: E402

JOB = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\smoke_mapdl")
DEFAULT_AWP_ROOT = Path(r"G:\Program Files\ANSYS Inc\v252")
_VERIFICATION_MARKER = "VERIFICATION RUN"


def resolve_mapdl_executable(env: dict[str, str] | None = None) -> Path:
    """按 AWP_ROOT252 / ANSYS252_DIR 发现 ANSYS252.exe；均未命中时回退到默认安装根。"""
    environ = os.environ if env is None else env
    candidates: list[Path] = []
    for name in ("AWP_ROOT252", "ANSYS252_DIR"):
        root = environ.get(name)
        if root:
            candidates.append(Path(root) / "ansys" / "bin" / "winx64" / "ANSYS252.exe")
    candidates.append(DEFAULT_AWP_ROOT / "ansys" / "bin" / "winx64" / "ANSYS252.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RuntimeError(
        "未找到 MAPDL 可执行文件 ANSYS252.exe；已检查: "
        + ", ".join(str(c) for c in candidates)
        + "。请设置 AWP_ROOT252 或 ANSYS252_DIR。"
    )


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


def _require_selected_nodes(mapdl, label: str) -> int:
    """校验当前选择集确有节点，避免对空集施加载荷造成假通过。"""
    count = int(mapdl.get_value("NODE", 0, "COUNT"))
    if count <= 0:
        raise RuntimeError(f"{label}选择集为空（节点数={count}），拒绝继续求解")
    return count


def validate_smoke_result(umax: float, smax: float) -> None:
    """位移/应力必须为有限值，且载荷确实产生非零变形。"""
    if not math.isfinite(umax) or not math.isfinite(smax):
        raise RuntimeError(f"位移/应力结果非有限值: umax={umax!r} smax={smax!r}")
    if umax <= 0.0:
        raise RuntimeError(
            f"最大位移 umax={umax!r} 非正：载荷未作用到实体（检查选择集/载荷方向）"
        )


def main() -> int:
    log = setup("stageB", "smoke_mapdl")
    try:
        with SolverLock("smoke_mapdl", timeout_s=120):
            # 先取得跨进程求解锁，再清理可能遗留的 MAPDL 锁文件，避免误删他人运行中的任务锁
            JOB.mkdir(parents=True, exist_ok=True)
            lock = JOB / "file.lock"
            if lock.exists():
                try:
                    lock.unlink()
                    log.detail(f"已清理遗留锁文件: {lock}")
                except OSError as e:
                    raise RuntimeError(
                        f"无法清理 {lock}（{e}）。可能有 MAPDL 进程仍占用该目录，"
                        "请确认 ANSYS 求解进程后再运行。") from e
            exec_path = resolve_mapdl_executable()
            from ansys.mapdl.core import launch_mapdl  # noqa: E402

            log.detail(f"launch_mapdl: exe={exec_path} job={JOB}")
            mapdl = launch_mapdl(exec_file=str(exec_path), run_location=str(JOB), nproc=2,
                                 override=True, additional_switches="-smp")
            try:
                log.info(f"OK: MAPDL gRPC 连接成功 version={mapdl.version}")

                # 最小算例：mm/MPa 悬臂块。X∈[0,100] 为长度方向：X=0 固定，X=100 端面施加 FY 载荷
                mapdl.prep7()
                mapdl.et(1, 186)
                mapdl.block(0, 100, 0, 10, 0, 10)
                mapdl.esize(5)
                mapdl.vmesh("ALL")
                mapdl.mp("EX", 1, 210000.0)
                mapdl.mp("NUXY", 1, 0.3)
                mapdl.nsel("S", "LOC", "X", 0)
                fixed_nodes = _require_selected_nodes(mapdl, "固定面 X=0 ")
                mapdl.d("ALL", "ALL", 0)
                mapdl.allsel()
                mapdl.nsel("S", "LOC", "X", 100)
                load_nodes = _require_selected_nodes(mapdl, "加载面 X=100 ")
                mapdl.f("ALL", "FY", 10.0)
                mapdl.allsel()
                log.detail(f"选择集校验: 固定节点 {fixed_nodes} 个，加载节点 {load_nodes} 个")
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
                validate_smoke_result(umax, smax)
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
