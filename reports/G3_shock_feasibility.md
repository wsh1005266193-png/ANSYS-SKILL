# G3 Modal → Shock Response Spectrum 可行性/原型报告（Lane O）

- 日期：2026-12-17（Asia/Shanghai）
- 结论：**可行，已在真实 ANSYS 2025 R2 v252 Mechanical 中完成 1 次 Modal → Response Spectrum 求解**，离线核验 **65/65 项检查通过**。
- 真实运行目录：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/modal_shock_linked_r07`
- 启动方式：`reports\G3_shock_linked_probe.py`，自建等价同租约 Workbench journal（`SolverLease` 路径 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock`，RunWB2 `-B -R`，全新 ASCII 目录，DONE/FAILED 证据契约）。**未直接无租约调用 RunWB2，未修改/绕过许可，未修改任何共享文件。**
- 物理结果：非零且有限；DirectionalDeformation 最大值 `1.295830145409127e-07 m`，EquivalentStressRS 最大值 `137421.03434144659`（当前 N-m-Pa 单位制下 Pa），详见第 4 节。

## 1. 新增文件

- `src/cae_auto/ansys/modal_shock.py`
  - `SRSPoint(frequency_hz, acceleration_g)`、`ModalShockSetup(...)` 冻结 dataclass，入口校验类型/范围/频率严格递增/阻尼 `0<ζ<1`/组合 `CQC|SRSS`/ASCII 前缀。
  - `render_modal_shock_setup()`、`render_modal_shock_readback()`：ASCII IronPython 2.7 Mechanical 脚本。
  - `render_modal_shock_journal()`、`run_modal_shock_linked()`：Workbench 层 `Modal` + `Response Spectrum` 双系统建链（`CreateSystemFromTemplateAndSystem`）与同租约包装器。
- `tests/unit/test_modal_shock.py`：**66 passed**，覆盖显式输入/边界/脚本编译/ASCII/journal 建链/顺序回归/包装器目录守卫。
- `tests/integration/run_modal_shock_probe.py`：真实运行驱动 + `--verify-only <run_dir>` 离线核验；对已有 r07 证据离线核验 **65/65**。
- 报告/证据：`reports/G3_shock_feasibility.md`、`reports/G3_shock_metrics.json`、`reports/G3_shock_transport.json`、`reports/G3_shock_linked_transport.json`、`reports/G3_shock_unit_tests.log`、`reports/G3_shock_verify.log`。
- 探针脚本（保留失败/诊断证据）：`reports/G3_shock_probe.py`、`reports/G3_shock_linked_probe.py`。
- 原始运行目录（均按 lane 独有标签新建）：成功 `modal_shock_linked_r07`；失败/诊断 `modal_shock_laneo_r01..r06`、`modal_shock_linked_r01..r06`。

## 2. 真实 API 事实与关键陷阱（v252，来自租约运行）

1. **模板/对象**：Workbench 模板 `Modal` 与 `Response Spectrum` 均可用。Workbench 层 `CreateSystemFromTemplateAndSystem(Template=rs_tpl, System=modal)` 返回 `/Schematic/System:SYS 1`；共享 Model 内两分析为 `Modal` 与 `Response Spectrum`（`AnalysisType="ResponseSpectrum"`）。`InitialCondition.ModalICEnvironment` 自动指向 Modal，名称 `Modal (Modal)`；`ModalEnvironmentRSIC` 是旧别名，二者实际读到同一 Analysis。
2. **求解设置**：`rs.AnalysisSettings` 为 `ANSYSAnalysisSettings`，实测可读回：
   - `NumberOfModesToUse = 6`
   - `SpectrumType = SinglePoint`
   - `ModesCombinationType = CQC`（枚举另有 `SRSS`/`ROSE`；本轮仅真实求解 CQC）
   - `ConstantDampingRatio = 0.02`（`DampingRatio` 仍为 0.0，实际求解用 ConstantDampingRatio）
3. **RSAcceleration 输入**：
   - `rs.AddRSAcceleration()` 返回 `RSAcceleration`；`LoadData` 为 `Field`，1 个 Frequency 输入（默认 `1 [Hz]`）与 Acceleration 输出，输出原生单位为 `m sec^-1 sec^-1`。
   - 20 Hz 与 20000 Hz 表点写入后读回 `20 [Hz] | 20000 [Hz]`；两行加速度输出均读回 `9.80665 [m sec^-1 sec^-1]`（1 g）。
   - **关键顺序陷阱（多次失败探针定位）**：编辑 `LoadData`/`Field` 会清空已设置的 `Direction` 与 `BoundaryCondition`；而设置 `BoundaryCondition` 会再次清空 `Direction`。最终可用顺序必须为：**写 LoadData → 设 BoundaryCondition（AllSupports）→ 最后设 Direction（YAxis）**。顺序错误时 `RSAcceleration.ObjectState` 一直为 `UnderDefined`，`GetAllProperties()` 可见 `Direction Value=None`。
   - 最终 `rs_load_state = FullyDefined`；Details 属性 wrapper：`BoundaryCondition=AllSupports`、`LoadData=[9.80665, 9.80665] m sec^-1 sec^-1`、`ScaleFactor=1.0`、`Direction=YAxis`，均 `IsValid=True`。
   - `BoundaryCondition` 在 Workbench 链接工程中设为 `RSBoundaryConditionSelectionType.AllSupports`；`BoundaryConditionSelection/Location/SelectedBoundaryCondition` 并非 v252 包装器属性。
4. **结果对象**：`rs.Solution.AddDirectionalDeformation()` 返回 `DirectionalDeformation`，`NormalOrientation=YAxis`；`rs.Solution.AddEquivalentStressRS()` 返回 `EquivalentStressRS`。二者求解后状态均 `Solved`。
5. **同为 Mechanical 内 `AddModalAnalysis/AddResponseSpectrumAnalysis` 的尝试**：r01–r06 虽能建立 Modal 链接、写入全部设置/载荷/结果对象并使 Modal 求解，但 RSAcceleration 始终 `UnderDefined`，RS 未求解（保留原始证据，不宣称成功）。改用 Workbench 层双系统建链后求解成功。

## 3. 显式输入与求解证据

- 夹具：`cases\_benchmarks\cantilever_static\input\Cantilever.stp`；活动体索引 `1` = `Base|Cantilever`，抑制体 `0`；固定面 ID `368`（`observed_inventory.json` 校验存在）；默认材料未改写；网格 `2.0 mm`；模态最大 `6` 阶。
- SRS：Y 向；20 Hz → 1.0 g，20000 Hz → 1.0 g（常值谱表，2 行）；阻尼比 `0.02`；模态组合 `CQC`；输出 Y 向 `DirectionalDeformation` 与 `EquivalentStressRS`。
- 命令与传输：
```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  reports\G3_shock_linked_probe.py modal_shock_linked_r07
# returncode=0, done=true, failed_marker=false, timed_out=false, duration_s=82.031
# Mechanical setup status=OK；setup 60.7s；target updates 0.0s；journal DONE 70.6s
# solve_driver=model.Solve(True), solve_wall_seconds=11.16
```
- 原始证据：`results.json`、`results_after_update.json`、`solve_out_modal.txt`、`solve_out_rs.txt`、`journal.wbjn`、`journal_log.txt`、`workbench_link.txt`、`proj\proj.wbpj`、`proj\proj_files\dp0\global\MECH\SYS.mechdb`、`dp0\SYS\MECH`（模态结果）与 `dp0\SYS-1\MECH`（响应谱结果）均在 r07 运行目录内；本 lane 无残留 RunWB2/AnsysWBU/MAPDL 进程。
- 两日志均 `RUN COMPLETED`，无 `VERIFICATION RUN`；`solve_out_modal.txt` 与最终实际 `SYS\MECH\solve.out` 字节一致，`solve_out_rs.txt` 与 `SYS-1\MECH\solve.out` 字节一致。

## 4. 真实数值结果

### 4.1 模态频率

`solve_out_modal.txt` / 实际 `SYS\MECH\solve.out` 与 `solve_out_rs.txt` 选用的 6 阶一致：

| 阶次 | 频率 [Hz] |
|---:|---:|
| 1 | 723.7238001822 |
| 2 | 1761.800913656 |
| 3 | 4240.101660487 |
| 4 | 4531.836172286 |
| 5 | 8653.065596150 |
| 6 | 9433.784783346 |

与已通过的 `modal_random\r02` 参考值逐项相对差 `0.0`。

### 4.2 求解器输入回执（`solve_out_rs.txt`）

- `PERFORM A SPECTRUM ANALYSIS`
- `USE SINGLE POINT EXCITATION RESPONSE SPECTRUM`
- `SPECTRUM LOADING TYPE . . . .ACCELERATION`
- `MODE COMBINATION TYPE . . . . CQC` / `COMBINE MODES USING THE CQC METHOD`
- `MODAL DAMPING RATIO . . . 0.20000E-01` / `DAMPING RATIO = 0.0200`
- `FREQ= 20.0 0.200E+05`，`NUMBER OF FREQUENCIES IN TABLE = 2`
- `DAMPING= 0.0000 SV= 9.8067 9.8067`
- 求解耗时 `Elapsed Time (sec) = 2.000`

### 4.3 响应结果（Mechanical API 最大值/最小值，求解后与重开后读回一致）

| 输出 | 求解后 `.Maximum` / `.Minimum` | 重开读回 `.Maximum` | 状态 |
|---|---|---|---|
| 沿 Y `DirectionalDeformation` | `1.295830145409127E-07 [m]` / `0 [m]` | `1.295830145409127E-07 [m]` | Solved |
| `EquivalentStressRS` | `137421.03434144659` / `22.60530769785213` | `137421.03434144659` | Solved |

- 位移沿激励方向非零；等效应力最大值/最小值均有限为正。重开后 Modal、Response Spectrum 两分析及其 Solution 均 `Solved`；`rs_load` 仍 `FullyDefined`、方向和 SRS 表保持；`analysis_count=2`，体抑制状态保持。
- **单位说明**：方向变形 API 带 `[m]`；`EquivalentStressRS` 的 Maximum/Minimum 在本机 v252 API 返回纯数值字符串、不带 `[Pa]` 后缀；按工程当前 N-m-Pa 单位制其量纲为 Pa。该事实原样保留于 JSON，未改写为带单位字符串。

## 5. 测试与核验

```powershell
# 单元测试
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -m pytest tests\unit\test_modal_shock.py -q
# 66 passed in 0.09s

# 离线核验已有 r07 原始证据（不启动 ANSYS）
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  tests\integration\run_modal_shock_probe.py --verify-only `
  G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/modal_shock_linked_r07
# all_checks_passed=True checks=65
```

核验涵盖传输回执、原生工程/结果文件、全部机械设置读回、SRS 表、载荷全定义、模态/响应谱 Solved、求解日志标记、6 阶频率、CQC/2% 阻尼/单点加速度谱回执、结果非零有限、重开读回一致、无残留进程。

## 6. 限制与集成说明

1. **执行路径**：r07 由 `reports\G3_shock_linked_probe.py` 的自建同租约 journal 运行；该 journal/包装器已整理进 `modal_shock.run_modal_shock_linked`。按 lead 收尾指示，未在整理后再追加新的 ANSYS 探针；集成 runner 的 `--verify-only` 已真实离线核验 r07 全部 65 项。生产接入时可直接调用 `run_modal_shock_linked`（同一 SolverLease/RunWB2/DONE/FAILED 契约）。
2. **范围窄**：仅单悬臂夹具、默认材料、单轴 Y、常值 1 g SRS、CQC、2% 阻尼、2 mm 网格、无预应力；未做 SRSS 实解、谱形变化、阻尼敏感性、网格收敛、随机/热/静力耦合或任意工程模型选择器。
3. **独立正确性**：与 r02 同环境模态频率完全复现且 RS 求解回执/非零响应自洽；尚未完成单自由度/梁闭式 SRS 解析对照，不能把同环境复现当作独立物理正确性证明。
4. **载荷顺序/链接层**：最终成功依赖 Workbench 层 `CreateSystemFromTemplateAndSystem` 链接及 LoadData→BoundaryCondition→Direction 顺序；仅 Mechanical 内 AddModalAnalysis/AddResponseSpectrumAnalysis 路径未解出，失败证据保留在 `modal_shock_laneo_r01..r06` 与 `modal_shock_linked_r01..r06`。
5. **单位/API 表示**：`EquivalentStressRS` 纯数值字符串按当前 N-m-Pa 单位制解释为 Pa；后续后处理应显式绑定当前单位制或从结果数量对象取值。读回在同一 Workbench 会话内重开，未另起第二进程冷重开。
