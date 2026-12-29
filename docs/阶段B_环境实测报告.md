# 阶段 B · 环境实测报告

> 状态：**待确认**。本报告确认前不进入阶段 C。
> 所有结论均为本机实测（命令与全文输出见 `logs/stageB/`），无猜测项。
> 生成脚本：`scripts/core/probe_env.py`（报告/JSON 自动落盘）、`scripts/mapdl/smoke_mapdl.py`、`scripts/core/smoke_mech.py`、`scripts/icepak/probe_aedt.py`。
> 云端脱敏说明：已移除本机主机标识、MAC、许可证条目、席位/到期信息与原始日志大段摘录；原始证据只保留在本地忽略目录 `logs/`，不入库。
> 2026-12-17 迁移复核补记：原 MAPDL 守卫只检查输出前 2000 字符，导致历史 `smoke_mapdl_20261205_011237.log` 将验证模式误报为“冒烟通过”；迁移版已改为读取完整 `.out/.err`、无有效输出即失败，并用该历史输出做离线回归。Mechanical 断言改为要求 ACT 返回 `MECH-SMOKE-OK` 哨兵。迁移时未重新 checkout Mechanical/MAPDL 许可，因此本节 Stage B 结果仍应视为**历史记录**。

---

## 1. §2.1 安装根目录 —— ✅ 已确认

| 项 | 实测值 |
|---|---|
| 安装根 | `G:\Program Files\ANSYS Inc\v252`（来源：系统级环境变量 `AWP_ROOT252`，第三方安装器装在 G 盘） |
| 许可目录 | 本机 ANSYS Licensing 客户端配置目录（具体许可配置不入库） |
| `ANSYSLMD_LICENSE_FILE` | **未设置**；客户端由本机许可客户端配置解析 |
| 注册表 | `HKLM\SOFTWARE\ANSYS, Inc.\v252` 存在，组件子键齐全 |
| v252 组件 | ansys / AnsysEM(仅残留) / aisol / Framework / fluent / CFX / Discovery / Electronics / meshing / dpf / optiSLang 等 |

## 2. §2.2 求解器可执行文件 —— 部分缺失

| 模块 | 路径 | 结果 |
|---|---|---|
| MAPDL | `v252\ansys\bin\winx64\ANSYS252.exe` | ✅ |
| Workbench | `v252\Framework\bin\Win64\RunWB2.exe` | ✅ |
| Mechanical | `v252\aisol\bin\winx64\AnsysWBU.exe` | ✅ |
| Fluent | `v252\fluent\ntbin\win64\fluent.exe` | ✅ |
| Discovery | `v252\Discovery\Discovery.exe` | ✅（路线甲备用可用） |
| **AEDT** | `v252\Win64` / `v252\AnsysEM\Win64` / `ANSYS Inc\AnsysEM\v252\Win64` 下 `ansysedt.exe` | ❌ **三处均不存在，AEDT 未安装** |
| **SpaceClaim** | `v252\scdm\` | ❌ 目录为空（仅 Addins），路线丙不可用 |
| LS-DYNA | `v252\aisol\bin\winx64\ls_dyna3d.exe` | ✅（但许可受 node-lock 影响，见 §3） |

其他盘（C/D/E/F/H）无 ANSYS 安装；`D:\ANSYS-SOURCE1` 为空目录，无 AEDT 安装介质。

## 3. §2.3 许可证实测 —— 🔴 MAPDL 求解器许可失败（P0 硬阻塞）

许可服务已处于运行状态；许可文件的具体主机标识、条目、席位与到期信息不写入版本库。

### 真实 checkout 结果（冒烟测试）

| 产品 | 结果 | 证据 |
|---|---|---|
| **MAPDL** | ⚠️ **部分失败**：gRPC 启动成功、前处理许可（`preppost`）正常 → 网格/加载/建模可用；**求解器许可 `ansys` checkout 失败 → 进入 `*****MAPDL VERIFICATION RUN ONLY*****` 验证模式，求解结果无效（全零）** | 本地 `logs/stageB/`（未入库） |
| **Mechanical** | ✅ 通过：`launch_mechanical(version=252)` grpc 连接成功，`run_python_script` 执行 ACT 代码 OK（`mech_1/mech_2` 正常 checkout） | `smoke_mech_*.log` |
| **Icepak(AEDT)** | ❌ 未通过：`ansysedt.exe` 不存在 + lic 无 `Icepak` feature + `ansys-aedt-core` 包未装成（见 §5） | `probe_aedt_*.log` |

### MAPDL 失败根因（已钉死）

许可文件中的求解器级 feature `ansys` 被 **node-lock 到与本机不匹配的主机标识**；`dyna` 同样受限。主机标识、MAC 与许可条目原文已从云端副本移除，原始报告仅在本机日志保留。

而 `mech_1 / mech_2 / preppost / FLUENT_* / 1spacdes / a_geometry` 等前处理/Mechanical feature 无此主机锁定（与 Mechanical 冒烟通过一致）。

**影响面**：凡依赖 `ansys`（MAPDL 求解）的模块——P0 稳态/瞬态结构与热全部——当前只能跑到验证模式；`dyna`（Explicit）同理。
**处理建议**：这是许可文件与机器不匹配的问题，需由许可提供方按本机实际 hostid 重新签发含 `ansys`/`dyna` feature 的许可（本机 hostid 原值已脱敏，见本地原始报告）。本工具链不做任何绕过许可限制的操作。
**注**：lic 内未发现 `Icepak` feature（与 AEDT 缺失一致，第三方安装器本就未装 AEDT）。

## 4. §2.4 Python 环境 —— ✅

| 项 | 实测值 |
|---|---|
| 本机原有 Python | 无（仅 WindowsApps 商店占位，无 py 启动器）→ 经确认方案后 winget 安装 |
| 已装 | Python 3.12.10（用户级，winget） |
| 虚拟环境 | `G:\ANSYS仿真分析\ansys-automation\.venv`（venv 由 3.12.10 创建） |
| 运行目录 | `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work`（ASCII，已建）——所有求解工作目录固定在此，规避中文路径 |

## 5. §2.5 PyAnsys 实装与真实连接 —— ✅（除 aedt）

| 包 | 版本 | 来源 | 真实连接验证 |
|---|---|---|---|
| ansys-mapdl-core | 0.74.1 | 清华镜像 | ✅ gRPC 连 ANSYS252 成功（冒烟） |
| ansys-mechanical-core | 0.13.5 | 清华镜像 | ✅ grpc 连 Mechanical 成功 + ACT 脚本执行 OK |
| ansys-fluent-core | 0.45.0 | 清华镜像 | 待 P1 最小算例时验证 |
| ansys-aedt-core | **未安装** | — | ❌ 两次安装失败已达重试上限（§7） |
| PyYAML / pandas / matplotlib | 6.0.4 / 2.3.3 / 3.11.2 | 清华镜像 | — |

**ansys-aedt-core 安装失败根因**：清华镜像无该包（`pyaedt` 旧包名可解析至 1.11.0）；默认源（pypi.org，本机无 pip 配置）对 `ansys-aedt-core` 解析为空（pypi.org 根路径实测可达 HTTP 200）。按 §10 纪律 2 次失败即停。备选（需你拍板，暂不执行）：`pip install pyaedt`（旧名，同代码库）。**注**：即使装上也无 AEDT 本体可连，不解决 Icepak 问题。

## 6. 冒烟测试踩坑记录（已固化到脚本）

1. **中文 Windows 控制台 GBK**：`³`/`✅` 等字符打印崩 → `logging_setup.py` 统一 stdout 强制 UTF-8。
2. **PyMAPDL 求解输出文件名**：实际是 `.__tmp__.out/err`，不是 `file.out`（回拷逻辑已修正）。
3. **孤儿 MAPDL 进程**：Python 侧异常退出会遗留 ANSYS.EXE 持 `file.lock`（杀 `ANSYS252.exe` 不够，真求解进程是 `ANSYS.EXE`）→ 冒烟脚本已加锁文件预清理。
4. **Mechanical secure gRPC**：2025 R2 基线版不支持 secure 传输（需 SP03+）→ 必须 `launch_mechanical(..., transport_mode="insecure")`（已固化）。
5. **许可验证模式**：MAPDL 在 solver 许可失败时**不报错而是静默降级**为验证模式 → 迁移版脚本已改为检查完整 `.out/.err`，出现 `VERIFICATION RUN` 或没有非空 `.out` 都返回失败；历史误判不得再作为通过证据。

## 7. 结论与待决策项（请确认）

| # | 事项 | 状态 | 需要你做的 |
|---|---|---|---|
| 1 | MAPDL/Mechanical/Fluent/Discovery 安装与许可（前处理） | ✅ 可用 | — |
| 2 | 🔴 MAPDL 求解器许可 `ansys` node-lock 不匹配 | **阻塞 P0 求解环节** | 联系许可提供方为本机 hostid 重签含 `ansys`（如需 Explicit 则加 `dyna`）的许可 |
| 3 | 🔴 AEDT/Icepak 未安装 + 无许可 feature | **阻塞 Icepak 线**（§7 独立验收无法交付） | 决定：① 补装 AEDT 模块并确认许可后重启该线；或 ② 明确放弃 Icepak 线 |
| 4 | 🟡 ansys-aedt-core 包未装成 | 不阻塞（Icepak 本就阻塞） | 可选：拍板是否改用 `pyaedt` 旧包名安装 |
| 5 | 几何链路（路线乙）前半段 | ✅ Mechanical 启动/许可/ACT 脚本全通过 | — |
| 6 | 阶段 C 准备 | 就绪 | 提供 STP 文件 + 按 §6 参数表填写（收到 STP 后我一次问全） |

**两种推进方式供选择**：
- **甲（推荐）**：先解决 #2 许可，再进阶段 C——保证 P0"端到端跑通"的验收语义完整；
- **乙**：先进阶段 C 但仅推进到"几何导入 → 体检 → 网格 → BC 注入 → solve 前一步"，许可修复后统一补求解与验收。

请确认：推进方式（甲/乙）、#2 许可处理决定、#3 Icepak 线去留、#4 是否换 `pyaedt` 包名。确认后进入阶段 C（顺序：稳态结构 → 瞬态结构 → 稳态热 → 瞬态热）。
