---
name: ansys-automation
description: Windows 本机 ANSYS 2025 R2（v252）自动仿真技能。包含统一 run_case CLI（静力多载荷/多材料、稳态热含 k/cp、随机振动 PSD、SRS 响应谱、单向热-结构耦合）、真实 Workbench/Mechanical 求解适配、RunManifest 证据、输入契约与离线 plan 预检，以及阶段 B 的环境/许可探测和冒烟基线。用于请求涉及 ANSYS/Mechanical/Workbench 自动化、仿真基准或输入校验的任务；完整组合多物理与螺栓孔位自动映射仍未接入。几何前处理见子技能 sim-geom-opt（subskills/sim-geom-opt/SKILL.md）；Fluent 可视化见子技能 ansys-fluent-visualization。
---

# ANSYS Automation（2025-12-17 更新）

当前发布版本：`0.4.1`（见 `VERSION` / `CHANGELOG.md`）。

## 当前定位与真实边界

本仓库是 Windows 本机 ANSYS 自动仿真的**唯一技能源码仓库**。当前已从阶段 B 环境基线扩展到「真实 Workbench/Mechanical 自动仿真流水线」，但仍是受控范围，不得把下面未列出的能力或基准结果宣传为任意用户模型最终结果。

已实测可调用：

| `run_case` 路由/入口 | 当前验证范围 |
|---|---|
| `inventory` | STEP 导入后真实盘点 body/face ID、面积、质心、体积、质量、当前单位 |
| `static_loads` | 单材料显式 E/ν/ρ；1 个 fixed；重力、任意多个 force、pressure；无 thermal/bolt/dynamic |
| `static_multimaterial` | ≥2 材料 MatML 导入独立赋给 body；1 个 fixed、1 个 force；无 gravity/pressure |
| `steady_thermal` | 恰好 1 个热源（体发热或面热流）、1 个 fixed 温度端；无对流时其余面绝热；支持模型默认材料显式 opt-in 或显式 `k/cp` 原地覆盖 |
| `random_vibration` | 单材料、单活动体、单 fixed、正 X/Y/Z 基础 PSD；默认模板 1% 阻尼、6 阶；`damping_ratio` 非空会拒绝 |
| `response_spectrum_srs` | `shock.kind=srs`，正 X/Y/Z、单活动体、默认材料；CQC/SRSS、默认 2% 阻尼；不接时程/冲击 PSD/预应力 |
| `thermal_structural_one_way` | `coupling: thermal_structural_one_way`；单面总热流 → 结构热膨胀；单活动体、固定端同时定温、其余绝热；无机械载荷/重力/对流，默认材料；`allow_model_default_material=True` 必需或显式参数传递 |
| `plan`（离线） | 不启动求解，列出分析族、所需选择器、缺失规则、缺模型/盘点与阻塞 |
| `optimize-geometry`（可选，v0.4.0 引入，当前 v0.4.1） | 经本仓库子技能 `subskills/sim-geom-opt` 对 STEP 做结构/稳态热/瞬态热/Icepak 几何前处理；不划网格、不求解；在子技能独立 venv 子进程运行，不改现有求解路径 |

**明确未完成/一律拒绝（不静默忽略）**：
- 带机械载荷/重力的热-结构组合、热+PSD、静力+PSD、随机+冲击等组合多物理统一 DAG；
- 螺栓位置→孔/接触面自动映射；`mechanical_bolts.py` 仅有显式 face ID 梁等效原型；
- 多材料热/动态、体发热与热-结构耦合组合、时程冲击/冲击 PSD；
- 疲劳/断裂/塑性等未接入分析；
- `requested_metrics` 非空当前所有 route 都拒绝；
- 真实用户 CAD/边界/材料未提供时没有最终产品结果。

## 统一入口（优先使用）

以下命令在 ANSYS-SKILL 仓库根目录执行。干净克隆若没有根 `.venv`，先创建并安装依赖（本机已有可跳过）：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH="$PWD\src"
$py = "$PWD\.venv\Scripts\python.exe"

# 1. 离线输入预检（不启动 ANSYS）
& $py -X utf8 -m cae_auto.cli plan <case.yaml> [--inventory observed_inventory.json]

# 2. 真实 Workbench/Mechanical 几何盘点
& $py -X utf8 -m cae_auto.cli inventory <case.yaml> --run-id inv01 `
  --run-root G:\ansys_work\cae_auto\cases [--output observed_inventory.json]

# 3. 执行一个当前支持的分析族；每次使用全新 ASCII run-id
& $py -X utf8 -m cae_auto.cli run-case <case.yaml> --run-id r01 `
  --run-root G:\ansys_work\cae_auto\cases --timeout-s 1800 --setup-timeout-s 600
# steady_thermal / 耦合若只用模型默认材料，显式加：
#   --allow-model-default-material
```

输出契约：
- `pipeline_result.json`：状态、路由、指标、假设、manifest 校验；
- `run_manifest.json`：输入/证据 SHA-256、工具版本、求解环境、阶段状态；
- `pipeline_resolution.json`：选择/材料/物理假设审计、transport、回读；
- 原始 `journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、`results.json`、`results_after_update.json`、`DONE/FAILED` 与完整 Workbench 项目。

所有真实求解必须经 `cae_auto.ansys.run_workbench_mechanical_batch` / 同 Semaphore 租约包装器（`G:\ansys_work\.cae_auto_solver.lock`），不得绕过许可或并发抢许可。失败禁止伪造结果。

## 可选几何前处理（不进入 `run-case`）

```powershell
& $py -X utf8 -m cae_auto.cli optimize-geometry input.step `
  --mode structural --config geom.yaml --output optimized.step
```

- 仅当需要时由独立命令调用；`plan` / `inventory` / `run-case` 的参数和行为保持不变。
- 几何删除会改变 body/face ID；应在优化后的 STEP 上重新 `inventory` 并更新 case 选择器，再运行 `run-case`。
- 不依赖 ANSYS-SKILL `.venv` 中的新包，不会改动现有 OCP/VTK/PyANSYS 环境；详见 `docs/GEOMETRY_OPTIMIZATION.md`。

## 输入与文档

- 模板：`templates/user_case_full_template.yaml`
- 输入指南：`docs/USER_INPUT_GUIDE.md`
- 可选几何前处理接口：`docs/GEOMETRY_OPTIMIZATION.md`
- 总体方案/变更记录：`docs/ANSYS_AUTO_SIMULATION_PLAN.md`
- 统一流水线验证与限制：`reports/G5_unified_pipeline.md`
- 解析基准（注意：实际 SOLID186 KEYOPT(2)=0 缩减积分，报告已更正）：`reports/G2_analytic_cantilever.md`
- 其他基准/可行性/复核汇总在 `reports/*.md`；原始运行证据在外部 `G:\ansys_work\cae_auto`（不入库）。

## 代码结构

| 路径 | 作用 |
|---|---|
| `src/cae_auto/contract/` | Pydantic 输入契约、严格单位/范围校验、YAML 重复键拒绝 |
| `src/cae_auto/planning/` | 各分析族契约→求解配置解析；显式拒绝未实现组合；`plan` 预检 |
| `src/cae_auto/ansys/` | 共享 Workbench 批处理/互斥锁、静力/多材料/热/PSD/SRS/耦合生成器与回读、RST 读取 |
| `src/cae_auto/pipeline.py`, `cli.py` | 统一路由、RunManifest、指标摘要、`plan/inventory/run-case` CLI；`cli.py` 另含可选 `optimize-geometry` 分支（延迟导入） |
| `src/cae_auto/geometry_optimization.py` | 可选几何前处理桥接：定位子技能 subskills/sim-geom-opt 与独立 venv，子进程调用并解析 JSON；不导入 OCP |
| `src/cae_auto/run_manifest.py` | 版本化运行清单、阶段状态机、证据/SHA-256 校验 |
| `tests/unit/` | 离线单测（当前 719 passed，2 PyVista warnings）；部分测试引用本机真实运行目录 |
| `cases/_benchmarks/` | 受控夹具：解析悬臂、载荷、多材料两段杆、热、随机振动、SRS、热-结构耦合 |
| `scripts/core/` 等 | 保留的阶段 B 旧入口：环境/许可探测、gRPC/ACT 冒烟、单位换算、基础几何体检、MAPDL 验证模式守卫 |

## 旧阶段 B 基线入口（保留）

```powershell
.\.venv\Scripts\python.exe .\scripts\core\probe_env.py
.\.venv\Scripts\python.exe .\scripts\core\smoke_mech.py
.\.venv\Scripts\python.exe .\scripts\mapdl\smoke_mapdl.py
.\.venv\Scripts\python.exe .\scripts\core\geo_check.py --help
.\.venv\Scripts\python.exe .\scripts\core\units.py
```

- PyMechanical gRPC/ACT 曾实测可用，本机 v252 基础版需 `transport_mode="insecure"`；脚本要求返回 `MECH-SMOKE-OK` 哨兵。
- 直接 PyMAPDL 求解受 node-lock 许可阻塞；`VERIFICATION RUN ONLY` 必须立即失败，扫描完整 `.out/.err`，没有输出也失败。
- AEDT/Icepak 缺本体与许可，不可用。
- 子技能：`subskills/sim-geom-opt/` 几何前处理；`subskills/ansys-fluent-visualization/` Fluent 可视化。

## 操作纪律

1. 每次真实 ANSYS 任务用**全新 ASCII 运行目录**；不得复用已有 `DONE/FAILED` 目录。
2. 输入先 `plan` 再 `run-case`；任何缺规则、缺材料物性、组合不支持或请求指标未实现必须显式拒绝，不猜、不静默忽略。
3. 材料/热/几何/单位假设必须出现在结果 JSON 和报告中；不能把默认钢材/默认阻尼/6阶截断隐藏在正文里。
4. 数值正确性靠真实求解、基准解析对照、支反力/能量/回读和独立复核；同环境复现不能证明物理真值，缩减积分告警不得称为全积分。
5. 能力更新后在本仓库提交并推送 `wsh1005266193-png/ANSYS-SKILL`；父仓库 `MAVIS/ANSYS-SKILL` 只作发布引用，更新其子模块提交指针即可，不在父仓库维护第二份源码。
6. `.venv/`、`logs/`、缓存、凭据、原始许可明细不提交。

## 来源与同步

唯一源码维护位置：`wsh1005266193-png/ANSYS-SKILL`（private）。本机通常 checkout 到 `G:\GITHUB\MAVIS\ANSYS-SKILL`，它是 MAVIS 的发布引用子模块；本机 DSH 技能目录联接指向该工作树，`~/.dsh/skills/sim-geom-opt` 指向其 `subskills/sim-geom-opt`。同步时先推送本仓库，再更新父仓库 MAVIS 的引用子模块指针。
