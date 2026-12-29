# G3 Modal → Random Vibration 基准报告

- 日期：2026-12-17（Asia/Shanghai）
- 结论：**通过（受控基准，64/64 检查通过）**
- 真实运行目录：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/modal_random/r02`
- 本机环境：第三方整合 ANSYS 2025 R2（v252）；通过项目唯一入口 `cae_auto.ansys.run_workbench_mechanical_batch` 和 `SolverLease` 启动，未直接调用 RunWB2，未修改许可。

## 1. 本轮实现

- `src/cae_auto/ansys/modal_random.py`（新增）
  - 显式输入模型：`PSDPoint(frequency_hz, level_g2_per_hz)`、`ModalRandomSetup(active_body_indices, fixed_face_ids, psd_points, direction, element_size_mm, outputs, maximum_modes, linearity_scale_factor, result_prefix)`；入口做类型/范围/递增/重复/ASCII 校验。
  - `render_modal_random_setup()` 生成 IronPython 2.7 ASCII Mechanical 脚本：抑制非活动体、固定面、模态最大阶数、PSD 表与方向、PSD 绑定固定支撑、显式网格尺寸、结果对象、两轮求解（`4×` 与 `1×`）和求解日志快照。
  - `render_modal_random_readback()` 生成保存后读回脚本，写入 `results_after_update.json`。
  - 纯函数解析器：`extract_modal_frequencies()`、`extract_rv_frequencies()`、`extract_psd_values()`、`parse_quantity_string()`。
- `tests/integration/run_modal_rv_benchmark.py`（新增）
  - 对受控悬臂夹具显式指定输入，只通过项目 runner 启动真实 ANSYS；运行后核对 Workbench 原生工程、求解日志、重新读回、数值非零、PSD 线性缩放和进程清理，输出传输与指标报告。
- `tests/unit/test_modal_random.py`（新增）
  - 覆盖生成脚本显式输入/输出开关/ASCII、铁 Python 脚本可编译性、非法参数、日志解析边界。

### 关键实现适配：链接方式

项目 runner 固定“单模板系统”流程且本轮不允许修改 `workbench_batch.py`。因此本模块：

1. 让 runner 用 `Random Vibration` 模板创建含一个 `Spectrum` 分析的 Mechanical 模型；
2. 在 Mechanical 内向同一个共享 Model 调用 `Model.AddModalAnalysis()` 添加上游 `Modal` 分析；
3. 将随机振动的 `InitialCondition.ModalEnvironmentPSDIC` 设为该模态分析。

实测 `InitialCondition` 名称由 `Modal (None)` 变为 `Modal (Modal)`，链接读回类型为 `Modal`。这在一个 Mechanical Model 内建立了真实的 Modal→Random Vibration 依赖，并保持所有 ANSYS 启动经过 runner 与互斥锁；但它**不是** m0 中 Workbench 层的 `CreateSystemFromTemplateAndSystem`。若输入工程已经有 Workbench 链接的 Modal，现有代码分支可识别并复用该链接。Workbench 层的双系统模板链接在本轮未实现，原因是 runner 接口限制。

## 2. r02 显式输入

| 项目 | 值 |
|---|---|
| 几何夹具 | `cases\_benchmarks\cantilever_static\input\Cantilever.stp`（先按 `observed_inventory.json` 校验） |
| 活动体 | 索引 `1`，`Base|Cantilever`；抑制索引 `0` |
| 固定面 | 面 ID `368` |
| 材料 | 导入模型默认材料（未在本基准中改写 Engineering Data） |
| 网格尺寸 | `2.0 mm` |
| 模态阶数 | 最大 `6` 阶 |
| 基础激励 PSD | `20 Hz → 0.01`，`20000 Hz → 0.01`，单位 `gravity gravity Hz^-1`（g²/Hz） |
| 激励方向 | `Y`（设置到 `YAxis`；PSD 绑定到固定支撑） |
| 输出 | 沿激励方向的 `DirectionalDeformation` + `EquivalentStressPSD` |
| 线性检查 | 所有 PSD 幅值乘 `4.0` 后求解，再恢复 `1.0` 求解；最终工程保存为 `1×` 状态 |

求解器读回进一步确认：PSD 表频率 `20 [Hz] | 20000 [Hz]`，PSD 状态 `FullyDefined`，边界 `Fixed Support`，`MaximumModesToFind=6`，Mesh `ElementSize=2.0 mm`。

## 3. 真实执行与传输证据

命令：

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  tests\integration\run_modal_rv_benchmark.py r02
```

关键输出：

```text
fixture: body[1]=Base|Cantilever face[368] exists
returncode=0, timed_out=False, done=True, failed_marker=False
duration_s=304.281
journal: Mechanical setup status=OK; setup completed in 74.8s;
         target Update (solve/persist) completed in 0.1s;
         readback sent and model exited; journal DONE in 86.0s
setup solve wall seconds: scaled=15.29s, baseline=7.831s
all_checks_passed=True (64 checks)
benchmark_exit=0
```

`duration_s=304.281` 包含 runner 等待共享 ANSYS 租约的时间；Workbench journal 本身实际耗时 `86.0s`。传输回执与完整指标：

- `reports/G3_modal_random_transport.json`
- `reports/G3_modal_random_metrics.json`
- `reports/G3_modal_random_run.log`

`run_workbench_mechanical_batch` 回执显示 `returncode=0`、`done=True`、`failed_marker=False`、`timed_out=False`；`mechanical_error.txt` 不存在，`mech_status.txt=OK`。

## 4. 真实数值结果

### 4.1 模态频率与日志

`solve_out_modal.txt`（来自求解器目录 `...\proj_files\dp0\SYS-1\MECH\solve.out`）：

| 阶次 | 频率 [Hz] |
|---:|---:|
| 1 | 723.7238001822 |
| 2 | 1761.800913656 |
| 3 | 4240.101660487 |
| 4 | 4531.836172286 |
| 5 | 8653.065596150 |
| 6 | 9433.784783346 |

六阶均为正、严格递增；与 m0 `l1_link_modal\r10` 参考值逐项完全一致，最大相对差 `0.0`。随机振动自己的日志也报告了相同的六阶模态（`723.724, 1761.80, 4240.10, 4531.84, 8653.07, 9433.78 Hz`）。

### 4.2 PSD 输入证据

随机振动求解日志实际包含：

- `PSD TYPE FOR TABLE NUMBER  1 IS ACCG`
- `PSD INTEGRATION WILL BE PERFORMED IN CLOSED FORM`
- `USE ALL MODES FROM THE MODAL ANALYSIS`
- `MODAL DAMPING RATIO . . . . . . . . . . . . . . 0.10000E-01`（1%，模板默认值）

两次求解的独立日志快照显示输入确实按倍率变化：

| 求解 | 日志快照 | `PSDFRQ` | `PSDVAL` |
|---|---|---|---|
| `4×` | `solve_out_rv_scaled.txt` | `20.000 20000.` | `0.40000E-01 0.40000E-01`（0.04, 0.04） |
| `1×` | `solve_out_rv_baseline.txt` | `20.000 20000.` | `0.10000E-01 0.10000E-01`（0.01, 0.01） |

最终实际求解器目录 `...\dp0\SYS\MECH\solve.out` 与 `1×` 快照逐字节一致（SHA-256 均为 `d75e72f313724c4eb5fee2cb101329d014456b0c33e8d75748dd471d889a8293`）。

### 4.3 1σ 响应与 PSD 线性缩放

以下均为随机振动结果对象的 `.Maximum`，由 Mechanical 返回并读回：

| 输出 | `1×` PSD | `4×` PSD | 倍率 `4×/1×` | 理论值 `sqrt(4)` |
|---|---:|---:|---:|---:|
| 沿 Y 的 1σ `DirectionalDeformation` [m] | `4.826404619961977e-06` | `9.652809239923954e-06` | `2.0` | `2.0` |
| 1σ `EquivalentStressPSD` [Pa] | `5385393.5` | `10770787` | `2.0` | `2.0` |

位移与应力的 PSD 线性比值误差均为 `0.0`，通过 `2%` 门限；两者也精确复现 m0 r10 的 `1×`/`4×` 参考值（相对差低于检查阈值 `1e-4`）。结果单位分别为 `m`、`Pa`，最大值均为有限正数，无假零。

## 5. 求解完成、重新读回与清理证据

- 三个日志快照（模态、`4×` 随机振动、`1×` 随机振动）以及工作目录中实际 `solve.out` 均含 `RUN COMPLETED`；全部日志中无 `VERIFICATION RUN` / `VERIFICATION RUN ONLY` 标记。
- `results.json` 记录：
  - `4×` 与 `1×` 求解后 Modal、Modal.Solution、Random Vibration、Random Vibration.Solution 均为 `Solved`；
  - 结果对象 `DirectionalDeformation`、`EquivalentStressPSD` 状态均为 `Solved`；
  - 最终保存状态仍是 `1×`，两个分析均为 `Solved`。
- `results_after_update.json` 读回显示：
  - `analysis_count=2`；`Modal` 与 `Spectrum` 的分析状态与 Solution 状态均为 `Solved`；
  - `spectrum_initial_condition_name="Modal (Modal)"`，link name/type 为 `Modal`/`Modal`；
  - PSD 仍为方向 `YAxis`、`FullyDefined`、表值 `[0.01 g²/Hz, 0.01 g²/Hz]`；
  - 结果最大值仍为 `4.826404619961977E-06 [m]` 与 `5385393.5 [Pa]`，与求解时数值一致；
  - 活动/抑制体状态仍为 `0:True | 1:False`。
- 原生项目文件：
  - `...\r02\proj\proj.wbpj`（60,250 字节）
  - `...\r02\proj\proj_files\dp0\global\MECH\SYS.mechdb`（6,883,400 字节）
  - 模态结果 `SYS-1\MECH\file.rst`（4,980,736 字节）、随机振动结果 `SYS\MECH\file.rst`（1,703,936 字节）、`SYS\MECH\file.psd`（65,536 字节）、多阶 `.mode` 文件均落盘。
- 运行结束按命令行匹配本 lane `modal_random\r02` 的 `RunWB2.exe / AnsysWBU.exe / Ansys252.exe / MAPDL.exe` 进程数为 **0**；租约按 runner 的 `with SolverLease` 正常释放。

## 6. 审计说明：r01 验证器误报

首轮真实运行 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/modal_random/r01` 同样由真实 ANSYS 求解成功，求解数值和 r02 完全一致；但首版验证脚本退出码为 `4`，原因是验证器的两个文本匹配缺陷，不是求解失败：

1. 把只适用于模态求解日志的 `*** FREQUENCIES FROM` 解析器误用到随机振动日志的 `FREQUENCIES USED FOR RANDOM VIBRATION SOLUTION` 表；
2. `PSD TYPE` 正则漏掉了实际日志中的 `TABLE NUMBER 1`。

修复为独立解析器、补充单测并在全新 `r02` 重新运行；r01 的原始产物保留用于审计，首版失败输出保留在 `reports/G3_modal_random_run_r01_harness_parser_bug.log`。

## 7. 限制与下一步集成

- **生产范围仍窄**：当前只验证单个悬臂夹具、默认材料、按实体索引抑制/按面 ID 固定、一个基础加速度 PSD、单轴 X/Y/Z 选择、两种输出和固定 `2 mm` 网格；尚未接入 `case.yaml` 任意选择器、多材料/预应力、接触/螺栓、热耦合、冲击分支或网格无关性。
- **阻尼未参数化**：随机振动阻尼采用新模板默认 `1%`，仅从求解日志确认；未实现用户输入阻尼或 `1%/2%/3%/5%` 敏感性。计划中随机振动默认 `2%` 尚未接入。
- **链接层差异**：见第 1 节。必须保留“ANSYS 启动只走 runner”的硬约束；若要在 Workbench 层使用 `CreateSystemFromTemplateAndSystem`，需由 lead 在 `workbench_batch.py` 增加受控多系统模板流程（不在本 lane 写权限内）。
- **独立正确性**：本轮通过与 m0 r10 同环境复现和 PSD 平方根缩放验证；尚未做单自由度/等截面梁的独立闭式 PSD 解析对照，因此不能把同环境精确复现当作独立物理正确性的充分证明。
- **读回边界**：读回在同一 runner Workbench 会话完成保存/更新后重新向 Mechanical 请求；未另起第二个 Workbench 进程做冷重开。原生 `.wbpj/.mechdb` 已保存，可作为后续冷重开的输入。
- **建议下一步**：将 `modal_random.py` 接入 G3 DAG/配置（显式阻尼参数、任意点 PSD 与方向、结果选择），补单自由度 PSD 闭式基准与阻尼敏感性，并扩展 Workbench 模板 runner 或在主集成工程中验证已有 Workbench-level Modal→RV 链接工程。

## 8. 产物清单

- 代码：`src/cae_auto/ansys/modal_random.py`
- 集成脚本：`tests/integration/run_modal_rv_benchmark.py`
- 单测：`tests/unit/test_modal_random.py`（`49 passed`）
- 报告/证据：`reports/G3_modal_random.md`、`reports/G3_modal_random_transport.json`、`reports/G3_modal_random_metrics.json`、`reports/G3_modal_random_run.log`、`reports/G3_modal_random_run_r01_harness_parser_bug.log`、`reports/G3_modal_random_unit_tests.txt`
- 原始运行：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/modal_random/r02`（正式通过）；`r01`（求解成功但验证器首版误报，保留审计）；`probe01`、`probe02`（受锁 API 探针）
