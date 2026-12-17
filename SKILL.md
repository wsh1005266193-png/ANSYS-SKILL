---
name: ansys-automation
description: Windows 本机 ANSYS 2025 R2（v252）自动仿真技能入口，覆盖环境与许可探测、PyMechanical gRPC 冒烟、PyMAPDL 冒烟、CAD 几何体检和求解互斥锁。用于请求涉及 ANSYS/MAPDL/Mechanical 的自动化任务；当前处于阶段 B 已完成、阶段 C 尚未实现的状态。Fluent 结果可视化见子技能 ansys-fluent-visualization。
---

# ANSYS Automation（阶段 B 基线）

## 当前定位

本仓库是本机 ANSYS 自动仿真能力的**源码与知识基线**。阶段 B 已实测自动化控制层，阶段 C 的稳态热、瞬态热、稳态结构、瞬态结构等生产脚本尚未实现；不得把规划中的文件、示例接口或冒烟脚本宣传为已交付的求解器能力。

调用前先读：

- `docs/阶段A_方案设计.md`：总方案、单位制、模块路线和验收门禁；
- `docs/阶段B_环境实测报告.md`：本机安装、许可阻塞、PyAnsys 实装与已知坑（已脱敏）。

Fluent 仅需打开项目、显示网格/云图/流线时，转读 `subskills/ansys-fluent-visualization/SKILL.md`。

## 已实测边界

- **安装根**：ANSYS 2025 R2（`v252`），由本机 `AWP_ROOT252` 定位；不要硬编码到其他机器。
- **PyMechanical**：阶段 B 历史记录显示 gRPC 连接、许可检出与 ACT Python 脚本执行通过；本机基线版本需使用 `transport_mode="insecure"`。迁移后的脚本已收紧为必须收到 `MECH-SMOKE-OK` 哨兵，迁移时未重新启动求解器复测。
- **PyMAPDL**：阶段 B 记录显示 gRPC 连接可用，但本机求解器许可 `ansys` 存在 node-lock 不匹配；求解会静默降级为 `VERIFICATION RUN ONLY`，输出为零/无效。**这是硬阻塞**。历史冒烟脚本曾因只截取前 2000 字符而误报通过；迁移版已改为扫描完整输出，并用捕获输出离线回归。
- **AEDT / Icepak**：AEDT 未安装、许可与 Python 包不可用，Icepak 线不能验收。
- **P0 求解脚本**：`steady_thermal` / `transient_thermal` / `steady_struct` / `transient_struct` 尚未实现。当前脚本只能做探测、体检、单位换算、互斥锁与冒烟检查。

## 当前可调用入口

从仓库根目录运行，使用本机已装依赖的 `.venv\Scripts\python.exe`：

```powershell
# 1. 环境、安装、许可与依赖探测（不把探测结果当求解结果）
.\.venv\Scripts\python.exe .\scripts\core\probe_env.py

# 2. PyMechanical gRPC / ACT 冒烟
.\.venv\Scripts\python.exe .\scripts\core\smoke_mech.py

# 3. PyMAPDL 冒烟（必须检查 VERIFICATION RUN / 许可失败）
.\.venv\Scripts\python.exe .\scripts\mapdl\smoke_mapdl.py

# 4. 几何体检；--help 查看当前 argparse 参数
.\.venv\Scripts\python.exe .\scripts\core\geo_check.py --help

# 5. 单位换算自测（安全，不需要许可证）
.\.venv\Scripts\python.exe .\scripts\core\units.py
```

配置文件在 `configs/`，仅为各模块的**参数模板**，不代表已有对应求解脚本。

## 操作纪律

1. 所有求解/冒烟调用串行执行，并通过 `scripts/core/solver_lock.py` 的互斥锁；不要让多个子智能体同时抢同一 ANSYS 许可。
2. 工作路径含中文，求解运行目录保持在 ASCII 路径（如 `G:\ansys_work`），不要把 ANSYS 工作目录放到本仓库的中文祖先路径下。
3. 见到 `VERIFICATION RUN ONLY`、假零结果、过期结果或缺失结果文件时必须失败上报；严禁伪造、补零或把前处理成功当成求解成功。
4. 单位事实来源是 `scripts/core/units.py` 的 N–mm–t–s–K 换算规则；YAML 使用 SI 输入并在报告中写明换算值。
5. 本机许可证问题只能由许可提供方修复；不得绕过许可、修改校验或切换到非 ANSYS 求解器冒充结果。
6. 任何新求解能力先补真实冒烟/基准与失败门禁，再更新本 `SKILL.md` 的能力声明。

## 目录索引

| 路径 | 内容 |
|---|---|
| `scripts/core/probe_env.py` | 安装、可执行文件、许可服务和已装依赖探测 |
| `scripts/core/smoke_mech.py` | Mechanical gRPC/ACT 最小冒烟 |
| `scripts/mapdl/smoke_mapdl.py` | MAPDL gRPC/求解冒烟及许可守卫 |
| `scripts/core/geo_check.py` | CAD/STEP 几何体检 |
| `scripts/core/config_loader.py` | YAML 配置加载/校验辅助 |
| `scripts/core/units.py` | SI 与 MAPDL 一致单位制换算及自测 |
| `scripts/core/solver_lock.py` | 单机求解互斥锁 |
| `scripts/core/logging_setup.py` | UTF-8 日志初始化 |
| `scripts/icepak/probe_aedt.py` | AEDT/Icepak 可用性探测（当前环境不通过） |
| `configs/` | 阶段 A/C 参数模板（未全部有执行器） |
| `subskills/ansys-fluent-visualization/` | Fluent CFD 项目打开与结果可视化子技能 |

## 来源

该技能由本机既有 `ansys-automation` 工作源码与 `ansys-fluent-visualization` 子技能迁入独立仓库 `wsh1005266193-png/ANSYS-SKILL`，作为 `MAVIS` 的 Git 子模块维护。本机 `.venv`、原始求解日志和机器特有许可细节不入库。
