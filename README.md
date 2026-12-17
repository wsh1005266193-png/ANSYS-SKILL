# ANSYS-SKILL

ANSYS 自动仿真技能的独立仓库，作为 [MAVIS](https://github.com/wsh1005266193-png/MAVIS) 的 Git 子模块使用。仓库当前是 **阶段 B 基线**：已沉淀环境/许可探测、PyAnsys 冒烟、CAD 体检、单位换算和求解互斥锁；完整热/结构/振动自动化流程按 `G:\杂活儿\CAE-AUTO\docs\ANSYS_AUTO_SIMULATION_PLAN.md` 继续建设。

## 内容

```text
SKILL.md                              # DSH 技能入口（当前真实能力与边界）
requirements.txt                      # 本机实测的 Python 直接依赖
configs/                              # 各模块 YAML 参数模板
docs/阶段A_方案设计.md                # 架构、单位制、验收门禁
docs/阶段B_环境实测报告.md            # 环境实测与许可阻塞（已脱敏）
scripts/core/                         # 探测、配置、单位、体检、锁、日志
scripts/mapdl/smoke_mapdl.py          # MAPDL 冒烟
scripts/icepak/probe_aedt.py          # AEDT/Icepak 探测（当前不可用）
subskills/ansys-fluent-visualization/ # Fluent 打开、恢复与可视化子技能
```

## 安装与使用

推荐 Windows + Python 3.12；在本仓库根目录创建独立虚拟环境：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
.\.venv\Scripts\python.exe .\scripts\core\units.py
```

随后按 `SKILL.md` 的入口调用。`.venv/`、`logs/`、缓存与本地锁文件被 `.gitignore` 排除，不进入云端仓库。

## 状态与安全边界

- Mechanical gRPC/ACT 冒烟已通过；MAPDL 求解许可在本机存在 node-lock 阻塞，可能静默降级为 `VERIFICATION RUN ONLY`。
- 迁移审计修复：MAPDL 守卫改为扫描完整 `.out/.err`（历史误报已记录在阶段 B 报告）、Mechanical 要求 ACT 返回哨兵、几何体检修复一处 f-string 语法错误；迁移时只跑离线校验，未重新占用 ANSYS 许可做求解冒烟。
- AEDT/Icepak 当前未安装且不可用；P0 稳态/瞬态生产脚本尚未实现。
- 所有求解必须串行并经过互斥锁；验证模式输出、假零结果与过期结果不得作为交付。
- 本仓库为私有仓库；本机原始日志、虚拟环境、许可证明细不提交、不推送。

## 归属

由 `G:\GITHUB\MAVIS` 作为 git submodule 引用；源代码唯一维护位置为本仓库工作树（父仓库中的 `ANSYS-SKILL/`）。本地 DSH 可通过目录联接发现 `ansys-automation` 与 `ansys-fluent-visualization`。
