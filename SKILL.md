---
name: ansys-automation
description: Windows 本机 ANSYS 2025 R2（v252）自动仿真技能。包含统一 run_case CLI（静力多载荷/多材料、稳态热含 k/cp、随机振动 PSD、SRS 响应谱、单向热-结构耦合、简化梁螺栓连接（静态，自动找孔/默认304不锈钢可改）；v0.7.0 新增 harmonic_response 谐响应、transient_structural 瞬态结构、static_fatigue 疲劳、static_topology_optimization 拓扑优化、thermal_static_chain 稳态热→静力链）、v0.7.0 声明式多任务块链 workflow（9 条已验证链：static→modal、static→modal→random_vibration、modal→random_vibration、modal→SRS、modal→harmonic、modal→transient、steady_thermal→static、static→fatigue、static→topology）、独立网格划分命令 mesh-structural 与 mesh-thermal（仅 Mechanical 固体导热；--all-levels 单会话三档；不做 Fluent 流体网格）、真实 Workbench/Mechanical 适配、RunManifest 证据、输入契约与离线 plan 预检，以及阶段 B 的环境/许可探测和冒烟基线。用于请求涉及 ANSYS/Mechanical/Workbench 自动化、网格划分、仿真基准、输入校验或输入模板的任务；预应力 SRS、预应力 harmonic/transient、热-结构下游动力学链、疲劳的 harmonic/transient/RV 上游、拓扑非 static 准则与 Design Validation 下游链、螺栓预紧/多材料动态链螺栓与 Fluent 流体网格未接入（单材料静力简化梁螺栓见 docs/BOLT_CONNECTIONS.md）；v0.9.0 几何前处理决策门（case 的 geometry_optimization.decision=ask 时 plan 以退出码 3 报告待决策、run-case 拒绝启动，必须先让用户选择"不优化 / 优化·保守 / 优化·精细"，再经 prepare-case 固化决定并产出派生 case：载荷/约束/热源/对流/螺栓孔面自动保护区、优化后强制重新盘点、选择器按质心+面积重映射并校验，对不上即失败不猜；见 docs/GEOMETRY_OPTIMIZATION.md）。几何前处理见子技能 sim-geom-opt（subskills/sim-geom-opt/SKILL.md）；Fluent 可视化见子技能 ansys-fluent-visualization。
---

# ANSYS Automation（2026-12-20 更新）

当前发布版本：`0.9.0`（v0.8.x 特性 + 几何前处理决策门 `prepare-case`；见 `VERSION` / `CHANGELOG.md` / `docs/GEOMETRY_OPTIMIZATION.md` / `docs/BOLT_CONNECTIONS.md` / `docs/AUDIT_REMEDIATION_2026-12-19.md`）。

## 当前定位与真实边界

本仓库是 Windows 本机 ANSYS 自动仿真的**唯一技能源码仓库**。当前已从阶段 B 环境基线扩展到「真实 Workbench/Mechanical 自动仿真流水线」，但仍是受控范围，不得把下面未列出的能力或基准结果宣传为任意用户模型最终结果。

已实测可调用：

| `run_case` 路由/入口 | 当前验证范围 |
|---|---|
| `inventory` | STEP 导入后真实盘点 body/face ID、面积、质心、体积、质量、当前单位；v0.5.0 起输出新增 `model_sha256`（模型文件 SHA-256），供网格模块校验盘点是否为当前模型 |
| `static_loads` | 单材料显式 E/ν/ρ；1 个 fixed；重力、任意多个 force、pressure；可选 `bolts` 简化梁连接（v0.8.0：`connection=beam`，自动找孔/抑制面绑定，默认 304 不锈钢可改；单材料静力内有效）；无 thermal/dynamic |
| `static_multimaterial` | ≥2 材料 MatML 导入独立赋给 body；1 个 fixed、1 个 force；无 gravity/pressure |
| `steady_thermal` | 恰好 1 个热源（体发热或面热流）、1 个 fixed 温度端；无对流时其余面绝热；支持模型默认材料显式 opt-in 或显式 `k/cp` 原地覆盖 |
| `random_vibration` | 单材料、单活动体、单 fixed、正 X/Y/Z 基础 PSD；默认模板 1% 阻尼、6 阶；`damping_ratio` 非空会拒绝 |
| `response_spectrum_srs` | `shock.kind=srs`，正 X/Y/Z、单活动体；默认材料或显式单材料 E/ν/ρ override（k/cp、强度字段不接受）；CQC/SRSS、默认 2% 阻尼；不接时程/冲击 PSD/预应力 |
| `thermal_structural_one_way` | `coupling: thermal_structural_one_way`；单面总热流 → 结构热膨胀；单活动体、固定端同时定温、其余绝热；无机械载荷/重力/对流，默认材料；`allow_model_default_material=True` 必需或显式参数传递 |
| `static_prestressed_modal_random_vibration`（v0.6.0 引入，v0.6.1 验证，`workflow` 链） | `workflow: static_structural → modal → random_vibration`：Static Structural（重力/多 force/pressure + 固定）→ 预应力 Modal（`PreStressEnvironmentModalIC`）→ 基础 PSD 随机振动（`ModalEnvironmentPSDIC`）；单材料/单活动体、显式 E/ν/ρ；固定约束只加在 Static 并作为 PSD BoundaryCondition；模板默认 1% 阻尼、6 阶、PSD 4×→1× 线性度标定；网格 2.0 mm 显式生效并回读确认。真机基准 `prestressed_rv_case/chain05`（v0.6.1）三分析 Solved、`readback_status=OK`、RunManifest 校验通过 |
| `plan`（离线） | 不启动求解，列出分析族、所需选择器、缺失规则、缺模型/盘点与阻塞 |
| `optimize-geometry`（可选，v0.4.0 引入；v0.9.0 起纳入步骤 0 决策门） | 经本仓库子技能 `subskills/sim-geom-opt` 对 STEP 做结构/稳态热/瞬态热/Icepak 几何前处理；不划网格、不求解；在子技能独立 venv 子进程运行，不改现有求解路径。v0.9.0 起由 `prepare-case` 在用户选择"优化"后调用（自动关键面保护区 + 强制重盘点 + 选择器重映射校验），单独使用的行为不变 |
| `prepare-case`（v0.9.0） | 执行用户对几何前处理的决定（`--decision skip|optimize`），产出可直接 `plan` / `run-case` 的派生 case；`decision: ask` 未固化时拒绝执行。详见下文"步骤 0"与 `docs/GEOMETRY_OPTIMIZATION.md`；离线单测覆盖，尚未做真机（Workbench + OCP）端到端验证 |
| `mesh-structural`（v0.5.0） | Mechanical mesh-only（不求解）：auto/显式尺寸与三档倍率、二次单元、曲率捕获、body/face 局部 sizing、`UseAdaptiveSizing=False` 回读核对、结构专属质量门槛、ANSYS 原生 Warning/Error 统计、mesh_preview、RunManifest；`--all-levels` 单会话三档。基准梁三档 66 s 全过；Cantilever 支架如实 quality_failed |
| `mesh-thermal`（v0.5.0，仅 `medium: solid`） | Mechanical mesh-only（Steady-State Thermal 宿主模板，不求解）：一次单元、热专属尺寸/门槛、face/body 局部加密、`UseAdaptiveSizing=False`；`--all-levels` 单会话三档基准全过；`medium: fluid`（Fluent CFD/共轭传热）显式拒绝为预留/当前范围外 |
| v0.7.0 新增单组与组合链 | `harmonic_response`、`transient_structural`、`static_fatigue`、`static_topology_optimization`、`thermal_static_chain` 及其 workflow 包装（共 9 条链）；范围、限制与真机证据见下文“v0.7.0 新增单组与组合链”与 `CHANGELOG.md` `[0.7.0]` |

**明确未完成/一律拒绝（不静默忽略）**：
- v0.6.0 基线链为 `static_structural → modal → random_vibration`；v0.7.0 已将 workflow 扩展到 9 条线性链（见下文“v0.7.0 新增单组与组合链”与 `docs/WORKFLOW_CHAINS.md`）。`static→modal→SRS`、预应力 harmonic/transient、带机械载荷/重力的热-结构下游动力学链、热+PSD、静力+PSD、随机+冲击、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、并行/分支 DAG 等仍未接入；
- 螺栓：单材料 `static_loads` 的简化梁连接已接入（v0.8.0，默认 304 不锈钢可改，自动找孔/手工面兜底，抑制两零件间自动接触）；多材料/动态链/预紧/螺纹接触/摩擦滑移未接入；
- 多材料热/动态、体发热与热-结构耦合组合、时程冲击/冲击 PSD；
- 疲劳仅接入 static 上游的 StressLife（v0.7.0）；断裂/塑性、疲劳的 harmonic/transient/RV 上游等未接入；
- `requested_metrics` 非空当前所有 route 都拒绝；
- 网格能力不含 Fluent 流体/共轭传热网格（`medium: fluid` 拒绝）；`MeshOptimization/TargetQuality` 已评估但暂缓、不在默认中；网格模块本身不自动识别热源/接触/螺栓孔（螺栓孔识别属于 static_loads 简化梁连接）、不做壳体/梁、不自动求解或自动评估数值收敛、未把网格回灌 `run-case`；
- 真实用户 CAD/边界/材料未提供时没有最终产品结果。

## 步骤 0：几何前处理决策门（v0.9.0；模型/STEP 到位后、盘点与求解之前；必须先问用户）

仿真流程跑到这一步时**必须停下来让用户选择**做不做几何前处理，Agent 不得替用户决定。用户选定"优化"后由 `prepare-case` 调用几何优化（子技能 `subskills/sim-geom-opt`）并完成收尾校验；选"不优化"则原模型直接进入后续流程。

**门控行为**（由 case 的 `geometry_optimization.decision` 驱动）：

| `decision` | `plan` | `run-case` |
|---|---|---|
| 未声明该块（所有 v0.9.0 之前的 case） | 照旧，输出 `geometry_optimization_gate.decision=skip` 并提示仍须询问用户 | 照旧 |
| `ask`（新模板默认） | 输出待决策门并以**退出码 3** 结束 | **拒绝**（退出码 2） |
| `skip` / `optimize` | 照旧 | 照旧；`optimize` 派生 case 另校验模型指纹 |

**问法模板**（`plan` 输出的 `geometry_optimization_gate.pending=true` 时，按此向用户提问；推荐模式取 `geometry_optimization_gate.recommended_mode`——静力/螺栓/模态/随机振动/SRS/谐响应/瞬态/疲劳/拓扑为 `structural`，稳态热/热-结构链为 `thermal-steady`）：

```text
模型已就位：<model.file>。下一步是几何前处理：清理小圆角 / 倒角 / 碎面 / 小孔 / 凸台以便划网格，
不划网格、不求解，会另存一份新的 STEP，原始模型不动。

  A. 不优化      —— 用原始模型直接往下走
  B. 优化·保守   —— <recommended_mode> 模式【推荐：本 case 是 <分析族> 工况】，用该模式默认规则
  C. 优化·精细   —— 我来指定规则 / 阈值 / 保护区（给你一份 SIM-GEOM-OPT YAML）

选 B / C：我会把载荷面、固定面、热源 / 对流面和螺栓孔面自动划进保护区，优化后重新盘点，
并逐一核对它们和所有选择器都还在；任何一个对不上就停下报告，不会带着错的面往下算。
```

**执行用户的选择**（决定必须来自用户；`--run-root` 默认 `G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases`）：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"; $py = "$PWD\.venv\Scripts\python.exe"

# A 不优化
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision skip
# B 优化·保守（只选模式）
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision optimize --mode structural
# C 优化·精细（在 B 的基础上加 --config；用户 YAML 原样保留，自动保护区追加在后）
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision optimize --config geom.yaml

# 之后一律使用派生 case：<run-root>\<case_id>\prepare_<run-id>\case_prepared.yaml（与新 inventory 同目录）
& $py -X utf8 -m cae_auto.cli plan      <派生 case>
& $py -X utf8 -m cae_auto.cli run-case  <派生 case> --run-id r01
```

- 选"优化"的前提：已有源模型的 inventory 且全部面选择器可解析（`prepare-case` 会自动复用指纹一致的盘点，没有就先自动盘点一次并提示据其填好 `selection_rules` 再重试）。
- `prepare-case` 退出码：**0** 成功；**2** 输入被拒绝（未做任何改动：`ask` 未给 `--decision`、选择器未填、inventory 与模型指纹不一致、模型不是 STEP 等）；**1** 已优化但结果不可用——选择器或螺栓孔面在优化后的模型上对不上，此时派生 case 已被改回 `decision: ask`，`run-case` 会继续拒绝。向用户报告 `preparation_result.json` 的 `selector_remap` / `error` 明细，由用户决定重试（把相关面加入保护区，或关闭 `unify_same_domain`）还是改选不优化。
- 选择器重映射规则：`face_ids` 按"质心 + 面积"在新旧 inventory 之间找回对应面，唯一匹配才改写；`body_extreme_centroid` / `body_ids` / `body_name` 重新解析并与原结果比对。找不到、有歧义或被合并都算失败，不猜。
- 结构模式只要存在任何保护区，子技能的删小孔 / 删小凸台就会启用；自动保护区只覆盖上面列出的关键面。用户若另有必须保留的特征，走 C 并在 YAML 里补 `protected_regions`。
- 原始 `case.yaml` 与原始 STEP 始终不被修改；单独运行 `optimize-geometry` 的行为不变（仍可手工使用，但流程中应走 `prepare-case`）。
- 子技能在独立 venv 子进程运行，不改现有 OCP/VTK/PyANSYS 环境；字段、产物与失败处理详见 `docs/GEOMETRY_OPTIMIZATION.md`。本功能离线单测已覆盖，**尚未做真机端到端验证**。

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

# 步骤 0 的决定经 prepare-case 固化后，下面三条命令一律传它输出的派生 case（未做几何前处理时传原 case）。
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

### 成功判定与输入绑定（v0.6.1）

- `run_case` 仅在以下条件全满足时为 `succeeded`：批处理 `DONE`+返回码 0+无超时/FAILED；`results.json` 与 `results_after_update.json` 可读；`readback_status=="OK"` 且无 `error/analysis_error/materials_error`；所有数值指标非空、有限并已按单位换算为 SI；所有 `*_state=="Solved"`；未编排链路需 `setup_complete=="1"` 且最终三分析/三 solution 为 `Solved`。任何一项失败都会写 `failed` 与 `error`，指标清空，manifest 阶段失败。
- 指标解析是**单位感知**的：`"1.2E-2 [mm]"`→1.2e-5 m，`"95 [MPa]"`→9.5e7 Pa，`"100 [N]"`→100 N，温度支持 C/K；未知单位或非有限值按失败处理。
- **所有** `run_case` 求解模板在设置 `ElementSize` 前设 `mesh.UseAdaptiveSizing=False`，`GenerateMesh()` 后回读 `UseAdaptiveSizing`（须为 False）与 `mesh.ElementSize`（解析 mm 与请求值比对，不等即 setup FAIL）；结果 JSON 记录 `mesh_element_size_requested_mm`、`mesh_element_size_readback`、`mesh_use_adaptive_sizing_readback`，`mesh_element_size_mm` 为实际回读值。
- `observed_inventory.json` 必须含与当前模型匹配的 `model_sha256`。缺失时 `plan`/`run-case` 默认拒绝，需显式 `--allow-unverified-inventory`（记为 unverified）；哈希不匹配无论如何都拒绝，必须重新 `inventory`。
- case/inventory 在求解前冻结字节；运行后快照与 manifest 哈希绑定的是冻结输入；若源文件在运行中被改动，`pipeline_resolution.json` 记录 `input_source_changed_during_run`。
- `plan`/`preview` 的 `one_shot_supported` 要求 `blockers==[]`；workflow 计划额外拒绝显式阻尼、负方向、零 PSD、非正压力、未应用材料附加字段；preview 会调用 workflow resolver 暴露活动体/面归属错误。
- `SolverLease` 带 owner token、释放时核对、可回收同主机已退出 PID 的陈旧锁；`run-case` 的等锁与求解共享同一个 `timeout_s` 总预算。

## 简化梁螺栓连接（v0.8.0，`static_loads` + `bolts[].connection=beam`）

用于电源腔体+盖板这类连接：每颗螺钉一根圆截面等效梁连接参考/移动零件的同轴孔圆柱面；两零件贴合面**不绑定**，自动生成的 ContactRegion 会被抑制；梁传递相对力/变形，避免整个面 Bonded 导致整体过刚。

- 输入：`bolts[]` 给 `position_mm/axis/diameter_mm`、`connection: beam`、`reference_body`/`mobile_body`；`materials.target` 需同时覆盖两个 body；可选 `effective_diameter_mm`/`scoping: direct|remote_deformable`；自动找孔失败/歧义时可加 `reference_face_ids`/`mobile_face_ids` 手工兜底。
- 螺钉材料默认 **304 不锈钢**（E=193 GPa, ν=0.30, ρ=7930 kg/m³，导入为 `BOLT_304_STAINLESS`）；可随时改 `material`（304 别名/模型中已有 ASCII 材料名）或同时给 `material` + `material_properties` 自定义（导入为 `BOLT_MAT_nn`）。
- `inventory` 新增圆柱面 `surface_type`/`radius_raw`/`axis_point_raw`/`axis_direction_raw`；自动找孔容差：位置 0.5 mm、轴线 3°、孔径 0.55–1.45×名义半径；找不到/多个候选/重复选同一孔面均明确报错。
- 模板 `templates/bolt_connection_template.yaml`；使用指南/真机基准/边界见 `docs/BOLT_CONNECTIONS.md`（夹具 4×梁螺栓 304 最大位移 `1.7110e-5 m`，面 Bonded 基线仅 `1.1785e-7 m`，约 145 倍过刚）。
- 范围：仅单材料 `static_loads` 静态；不含预紧 `preload_N`、螺纹接触/摩擦/滑移、非线性、多材料或 workflow/动态链中的螺栓。

## 多任务块链（workflow）—— v0.6.0 基线链

```yaml
workflow:
  - {id: prestress, kind: static_structural}
  - {id: modal_prestressed, kind: modal, depends_on: [prestress]}
  - {id: base_rv, kind: random_vibration, depends_on: [modal_prestressed]}
```

- 以上是 v0.6.0 基线链 `static_structural → modal → random_vibration` 的语义（v0.6.1 真机基准 `chain05`）：顶层 `loads`/`gravity` 是 Static 段载荷；`random_vibration` 是 RV 段输入；`supports` 的 fixed 约束只施加在 Static，经预应力链传给 Modal，PSD 的 `BoundaryCondition` 引用 Static 的 FixedSupport（v252 实测；Modal/RV 上另加 FixedSupport 会停留在 UnderDefined）。
- 基线链范围：单链且每步只依赖紧邻前一步；单材料（显式 E/ν/ρ）、单活动体、单 fixed；仅 force/pressure/gravity；不接 bolts/thermal/shock/requested_metrics。该范围只描述这条基线链；v0.7.0 已扩展的 9 条链见下一节与 `docs/WORKFLOW_CHAINS.md`，未编排的链/顶层字段仍会被 `plan`/`run-case` 显式拒绝。
- 真机夹具：`cases/_benchmarks/prestressed_rv_case/case.yaml`（用户测试副本与证据在 `G:\测试文件\`）；v0.6.1 正式证据在 `G:\ansys_work\cae_auto\cases\prestressed_rv_case\chain05`；报告 `reports/G6_prestressed_modal_random.md`。
- 设计、物理语义、假设与扩展点：`docs/WORKFLOW_CHAINS.md`；模板 `templates/prestressed_modal_rv_case.yaml` 与 `templates/` 下其余 v0.7.0 链模板。

## v0.7.0 新增单组与组合链（均已真机验证）

新单组：
- `harmonic_response`（MSUP，单谐波 force/pressure + 线性扫频 + 显式 damping；pressure 仅 phase=0，force 默认沿 +Y）
- `transient_structural`（v1 仅 `method=msup`；`direct` 因 v252 `SolutionMethod` 只读被显式拒绝；时程 force/pressure + TimeStep/EndTime/ConstantDampingRatio）
- `static_fatigue`（StressLife；须用户给 S-N 曲线；静态解 + `Solution.AddFatigueTool()` + Life/Damage/SafetyFactor）
- `static_topology_optimization`（TopologyDensity + minimize_compliance + volume_fraction；排除区；member_size；smoothing/export_stl 当前 WARN-only）
- `thermal_static_chain`（`steady_thermal → static_structural`：统一材料卡 E/ν/ρ/k/cp，两系统共享 Model，Workbench Imported Body Temperature 传递；supports 同面定温+结构固定）

已接入 workflow 链（详见 `CHANGELOG.md` `[0.7.0]`）：
- `static_structural → modal` → `static_prestressed_modal`
- `static_structural → modal → random_vibration`（既有）
- `modal → random_vibration`、`modal → response_spectrum_srs`（包装现有单路由；SRS 已支持显式单材料 override）
- `modal → harmonic_response`、`modal → transient_structural`（包装单路由的 MSUP 内部 Modal 路径）
- `steady_thermal → static_structural` → `thermal_static_chain`
- `static_structural → fatigue` → `static_fatigue`
- `static_structural → topology_optimization` → `static_topology_optimization`

仍不支持/未接入（`plan` 显式拒绝）：`static→modal→SRS`、预应力 harmonic/transient、热-结构下游动力学链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、transient direct、harmonic full、多材料动态、接触/非线性等。所有真机证据与限制见 `CHANGELOG.md` `[0.7.0]` 与 `G:\测试文件\phase*`。

## 独立网格能力（mesh-structural / mesh-thermal，v0.5.0）

```powershell
# 结构网格（静力/瞬态/模态/随机振动/PSD/响应谱/拓扑优化前处理）
& $py -X utf8 -m cae_auto.cli mesh-structural <mesh_spec.yaml> --run-id m01 --level medium
& $py -X utf8 -m cae_auto.cli mesh-structural <mesh_spec.yaml> --run-id study01 --all-levels

# 热网格：仅固体导热（Steady-State Thermal 宿主模板，不求解）；spec 必须 kind: thermal, medium: solid
& $py -X utf8 -m cae_auto.cli mesh-thermal <mesh_spec.yaml> --run-id t01 --level medium
& $py -X utf8 -m cae_auto.cli mesh-thermal <mesh_spec.yaml> --run-id study01 --all-levels
```

- 运行目录：`G:\ansys_work\cae_auto\mesh\<case_id>\<run_id>\`；退出码 0=全过、1=质量/运行失败、2=输入拒绝。`--all-levels` 在**单次 Workbench/Mechanical 冷启动**内按 coarse→medium→fine 逐档删除旧 sizing、`ClearGeneratedData()`、重设控制项并 GenerateMesh（冷启动只付一次；不再为每档各起一次 Workbench）。
- 单档产物：`mesh_outcome.json`、`mesh_quality.json`、`mesh_report.md`、`mesh_preview.png`、`run_manifest.json`（SHA-256 复验）、`mesh_mechanical_result.json`、原生 Workbench `proj\proj.wbpj`、`mech_setup.py`/`journal.wbjn`。
- 三档产物（同一 run 目录）：`mesh_study_outcome.json`、`mesh_study_quality.json`、`mesh_study_report.md`、`mesh_study_mechanical.json`、每档 `mesh_preview_<level>.png`、`run_manifest.json`、`proj\proj.wbpj`（保留最后一档网格）。
- **只划网不求解**：`finalize_update=False`，仅调用 `mesh.GenerateMesh()`；三档数值收敛需另行求解对照，本命令不宣称。Manifest 阶段状态与结果一致（quality_failed/failed 不写 succeeded）。
- 质量指标为 v252 Mechanical 原生体积指标 `ElementQuality`/`Skewness`/`AspectRatio`/`JacobianRatio`（无 OrthogonalQuality），并记录 ANSYS 原生 Warning/Error 计数；门槛默认值在 `config/mesh_defaults.yaml` 分 `structural` 与 `thermal.solid` 两段互不共享、可按 spec 覆盖，属工程初值而非产品验收标准；超门槛如实返回，不放宽凑通过。
- **真实件教训（已固化）**：v252 默认 `UseAdaptiveSizing=True` 会忽略显式全局 `ElementSize`（同一真实件 2.0/1.5/1.0 mm 网格逐位相同），脚本固定设 `UseAdaptiveSizing=False` 并在 GenerateMesh 后回读核对；`MeshOptimization=True + TargetQuality=0.30` 的实验虽可改善质量，但按用户要求**暂缓，不在默认中**。
- 输入：`global_size_mm: auto` 或显式 mm；`auto` 或给出 `refinements` 时必须给 `inventory`（含 `model_sha256`；缺失或不匹配当前模型默认拒绝，旧盘点需显式 `allow_unverified_inventory: true` 才接受并标记未验证）；`raw_length_unit` 默认 `mm`；`refinements`: `target: body` + `body_indices`（0-based）或 `target: face` + `face_ids`，重叠/越界/未知 ID 启动前拒绝。宿主模板固定 `Static Structural` / `Steady-State Thermal`（网格规则适用于同类其他分析，但未在各分析系统自动生成/求解）。
- **你的分析不包含 Fluent 流体网格**：稳态/瞬态热、结构/模态/PSD、导热垫/硅脂/灌封胶都在 Mechanical 固体域里。`medium: fluid` 显式报错；探测记录见 `docs/mesh_fluid_notes.md`。
- 使用指南/证据/边界：`docs/MESHING.md`；报告 `reports/mesh_structural.md`、`reports/mesh_thermal_solid.md`；模板 `templates/mesh_structural_template.yaml`、`templates/mesh_thermal_solid_template.yaml`；真实参考件交付 `G:\能力\网格划分结果\`。

## 输入与文档

- 模板：`templates/user_case_full_template.yaml`（全域字段参考，非一键可跑组合）
- 多任务块链：`docs/WORKFLOW_CHAINS.md`、`templates/prestressed_modal_rv_case.yaml`、`templates/harmonic_response_template.yaml`、`templates/transient_structural_template.yaml`、`templates/static_fatigue_template.yaml`、`templates/static_topology_optimization_template.yaml`、`templates/thermal_static_chain_template.yaml`
- 输入指南：`docs/USER_INPUT_GUIDE.md`
- 简化梁螺栓连接：`docs/BOLT_CONNECTIONS.md`、`templates/bolt_connection_template.yaml`、`cases/_benchmarks/bolt_cover_case/`
- 几何前处理决策门：`docs/GEOMETRY_OPTIMIZATION.md`（v0.9.0：`geometry_optimization` 块、`prepare-case`、派生 case、选择器重映射与失败处理）
- 简化梁螺栓连接：`docs/BOLT_CONNECTIONS.md`、`templates/bolt_connection_template.yaml`
- 网格能力：`docs/MESHING.md`、`docs/mesh_fluid_notes.md`、`templates/mesh_*.yaml`、`cases/mesh/`、`reports/mesh_*.md`
- 总体方案/变更记录：`docs/ANSYS_AUTO_SIMULATION_PLAN.md`
- 统一流水线验证与限制：`reports/G5_unified_pipeline.md`
- 解析基准（注意：实际 SOLID186 KEYOPT(2)=0 缩减积分，报告已更正）：`reports/G2_analytic_cantilever.md`
- 其他基准/可行性/复核汇总在 `reports/*.md`；原始运行证据在外部 `G:\ansys_work\cae_auto`（不入库）。

## 代码结构

| 路径 | 作用 |
|---|---|
| `src/cae_auto/contract/` | Pydantic 输入契约、严格单位/范围校验、YAML 重复键拒绝 |
| `src/cae_auto/planning/` | 各分析族契约→求解配置解析；显式拒绝未实现组合；`plan` 预检；`bolts_resolver.py` 简化梁螺栓孔面匹配/默认304材料 |
| `src/cae_auto/ansys/` | 共享 Workbench 批处理/互斥锁、静力/多材料/热/PSD/SRS/耦合生成器与回读、RST 读取 |
| `src/cae_auto/pipeline.py`, `cli.py` | 统一路由、RunManifest、指标摘要、`plan/inventory/run-case` CLI；`cli.py` 另含 `optimize-geometry` 与 `prepare-case` 分支（延迟导入）；`plan` 在几何前处理待决策时退出码为 3，`run-case` 拒绝 `decision: ask` 并校验派生 case 的模型指纹 |
| `src/cae_auto/planning/workflow.py` | `workflow` 链的图校验/拓扑排序与路由分派（v0.7.0 已接入 9 条线性链，清单见 `docs/WORKFLOW_CHAINS.md`；路由常量以代码为准） |
| `src/cae_auto/planning/prestressed_modal_random_resolver.py` | 复用静态载荷与随机振动 resolver 生成两个阶段并校验一致性、收集假设/审计 |
| `src/cae_auto/ansys/prestressed_modal_random.py` | 三分析 Mechanical 脚本生成/回读：`AddStaticStructuralAnalysis` + `AddModalAnalysis` + 模板 Spectrum 分析，`PreStressEnvironmentModalIC` / `ModalEnvironmentPSDIC` 链接 |
| `src/cae_auto/geometry_optimization.py` | 可选几何前处理桥接：定位子技能 subskills/sim-geom-opt 与独立 venv，子进程调用并解析 JSON；不导入 OCP |
| `src/cae_auto/case_preparation.py` | 几何前处理决策门的执行（v0.9.0）：`prepare-case`——固化用户决定、关键面自动保护区、调用优化、优化后强制重盘点、选择器按质心+面积重映射并校验、写出派生 case 与结果报告 |
| `src/cae_auto/meshing/` | 独立网格能力：`common`（尺寸/质量门槛/报告/Manifest 底座）、`backends/mechanical_mesh.py`（单档脚本与回读）、`backends/mechanical_study.py`（单会话多档）、`structural`（结构）、`thermal`（仅 solid；fluid 显式拒绝） |
| `src/cae_auto/run_manifest.py` | 版本化运行清单、阶段状态机、证据/SHA-256 校验 |
| `tests/unit/` | 离线单测（最新结果与测试基线以 `CHANGELOG.md` / 仓库实际运行为准）；部分测试引用本机真实运行目录 |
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
2. 输入先 `plan` 再 `run-case`；任何缺规则、缺材料物性、组合不支持或请求指标未实现必须显式拒绝，不猜、不静默忽略。几何前处理做不做、怎么做（步骤 0）必须由用户选择，Agent 不得代选；`plan` 退出码 3 表示先问用户。
3. 材料/热/几何/单位假设必须出现在结果 JSON 和报告中；不能把默认钢材/默认阻尼/6阶截断隐藏在正文里。
4. 数值正确性靠真实求解、基准解析对照、支反力/能量/回读和独立复核；同环境复现不能证明物理真值，缩减积分告警不得称为全积分。
5. 能力更新后在本仓库提交并推送 `wsh1005266193-png/ANSYS-SKILL`；父仓库 `MAVIS/ANSYS-SKILL` 只作发布引用，更新其子模块提交指针即可，不在父仓库维护第二份源码。
6. `.venv/`、`logs/`、缓存、凭据、原始许可明细不提交。

## 来源与同步

唯一源码维护位置：`wsh1005266193-png/ANSYS-SKILL`（private）。本机通常 checkout 到 `G:\GITHUB\MAVIS\ANSYS-SKILL`，它是 MAVIS 的发布引用子模块；本机 DSH 技能目录联接指向该工作树，`~/.dsh/skills/sim-geom-opt` 指向其 `subskills/sim-geom-opt`。同步时先推送本仓库，再更新父仓库 MAVIS 的引用子模块指针。
