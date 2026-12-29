# G5 稳态热 → 静力结构顺序耦合原型（Lane N）真实求解与 API 事实

- 日期：2026-12-17（Asia/Shanghai）
- 环境：ANSYS 2025 R2 v252（第三方整合安装，Workbench/Mechanical 实际求解；未改动许可）
- 结论：**打通并实测通过**。通过 `CreateSystemFromTemplateAndSystem` 在 Workbench 工程中建立
  `Steady-State Thermal (SYS)` → `Static Structural (SYS 1)` 链接，由 Workbench 数据传递把热求解的
  节点温度场写入静力分析的 `Imported Body Temperature`，静力求解得到热膨胀变形与局部热应力。
  全新真实运行 `thermal_struct_solve_r02`、`thermal_struct_solve_r03` 的数值逐位一致，
  在“缺失证据不得默认通过”的严格门禁下各 60/60 项离线核验通过（`--mode verify`，exit 0）。
  早期 `r01` 因旧回读脚本未采集 `TransferTemperaturesDuringSolve`，严格复评仅 59/60（已保留原证据，不冒充完全通过）。

## 1. 新增文件（仅 NEW，未改任何既有模块/共享文件）

- `src/cae_auto/ansys/thermal_structural.py`
  - `ThermalStructuralSetup`（冻结 dataclass，构造即校验）。
  - `render_thermal_structural_setup(config, diagnostic_only=False)`：同一共享 Mechanical 模型中
    配置热分析与静力分析两个分析的 IronPython 2.7 ASCII 脚本（只配置，不在 Mechanical 内调用
    `model.Solve`）。
  - `render_thermal_structural_readback()`：Workbench 更新并重开模型后的回读脚本（同时复制两分析
    各自 `SolverFilesDirectory/solve.out` 到运行目录）。
  - `render_thermal_structural_journal(...)`：两系统 Workbench journal 渲染器。
  - `run_thermal_structural_coupled(...)`：与 `run_workbench_mechanical_batch` 等价的**同租约包装器**：
    同一 `SolverLease`（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock`，holder=`cae_auto:<run_dir.name>`）、
    同一 `workbench_executable(version)`/`RunWB2.exe -B -R`、全新 ASCII 运行目录、`journal_log.txt`/
    `DONE`/`FAILED` 证据契约、超时 `taskkill /PID <pid> /T /F`。返回 `WorkbenchBatchResult`。
  - 纯函数：`bar_free_expansion_1d(...)`（解析基准）、`parse_quantity_string`、`relative_error`。
- `tests/unit/test_thermal_structural.py`：**65 passed**（渲染/编译/ASCII/API 回归/参数边界/解析基准/
  租约包装器前置守卫；不启动 ANSYS）。
- `tests/integration/run_thermal_structural_probe.py`：真实运行驱动（`--mode probe|solve|verify`）。
  `verify` 仅离线重评已保存原始证据，不启动 ANSYS。
- 报告：`reports/G5_thermal_structural*.md|json|log`（见第 6 节）。
- 原始证据目录（均含 `journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、
  `results.json`、`results_after_update.json`、`proj\proj.wbpj`、`solve_out_*.txt` 等）：
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_struct_link_r01`：失败探针（保留：API 判别陷阱）。
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_struct_link_r02`：成功诊断探针（仅建链+配置+网格，不求解）。
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_struct_solve_r01`：**真实顺序耦合求解 #1**。
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_struct_solve_r02`：**真实顺序耦合求解 #2（复现）**。

未修改 `src/cae_auto/ansys/__init__.py`（集成时由 lead 导出新类/函数）。

## 2. Workbench / Mechanical 实测 API 事实（v252，全部来自真实租约运行）

### 2.1 建链（Workbench 层）

- 复用了 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/m0/l1_link_modal` 的模板建链模式：先 `ImportFile(FilePath=STEP)` 得到
  `Geometry` 系统，再用 `CreateSharesConnection` 把 Geometry 共享进 `Steady-State Thermal` 模板系统
  （`SYS`），`thermal.Update()` 完成几何导入；然后：

  ```python
  static_tpl = GetTemplate(TemplateName="Static Structural", Solver="ANSYS")
  returned = CreateSystemFromTemplateAndSystem(Template=static_tpl, System=thermal)
  # 实测 returned = '/Schematic/System:SYS 1' -> GetSystem(Name=...rsplit(":",1)[-1].strip())
  ```

- 实测系统列表：`['Geometry', 'SYS', 'SYS 1']`。结构系统共享标志：`Engineering Data=True`、
  `Geometry=True`、`Model=True`（`IsComponentShared(Component=...)`）。
- 共享的 Mechanical 模型内恰好两个分析（`PhysicsType`/`LocalizedAnalysisType`）：
  - `Steady-State Thermal`：`PhysicsType="Thermal"`、`LocalizedAnalysisType="Steady-State"`；
  - `Static Structural`：`PhysicsType="Mechanical"`、`LocalizedAnalysisType="Static Structural"`。

### 2.2 关键陷阱（探针 `thermal_struct_link_r01` 失败证据）

- v252 中每个 `Analysis` 对象都暴露通用 `Add*` 方法：对热分析和静力分析，`hasattr(a,"AddHeatFlow")`、
  `hasattr(a,"AddFixedSupport")`、`hasattr(a,"AddTemperature")` 等**全部为 True**，且两者
  `AnalysisType` 都是 `"Static"`。按 `hasattr` 或 `AnalysisType` 分类都会失败（首次探针报
  `no structural analysis with AddFixedSupport found in shared model`）。
- 正确判别：`PhysicsType`（`"Thermal"`/`"Mechanical"`）结合 `LocalizedAnalysisType`。
  该陷阱已写入生成脚本并由单测防回归。

### 2.3 静力侧的温度链接对象（Workbench 自动生成，非手工施加载荷）

- 诊断探针 `thermal_struct_link_r02`（只配置、未求解）打开共享模型时，`Static Structural` 的子对象：
  - `ANSYSAnalysisSettings` `"Analysis Settings"`：`FullyDefined`
  - `ImportedLoadGroup` `"Imported Load (Solution)"`：`FullyDefined`，实测属性：
    `Source="Solution"`、`SourceDimension="SourceDimension3D"`、`TransferStep="1"`、
    `TransferTemperaturesDuringSolve="True"`、`Suppressed="False"`、
    `ResultFile=""`（求解前）、`DeleteMappedDataFilesAfterImport="True"`
  - `Solution`：`NotSolved`
- 求解后回读（r01/r02 重开模型）：
  - `ImportedLoadGroup` `"Imported Load (Solution)"`：`FullyDefined`，`ObjectState=FullyDefined`，
    `Source=Solution`，`TransferTemperaturesDuringSolve=True`（r02 回读明确含该字段）。
  - 其子对象 `ImportedBodyTemperature` `"Imported Body Temperature"`：**`ObjectState=Solved`**，
    `ApplyAs="BoundaryCondition"`、`Suppressed="False"`、`ApplyToInitialMesh="True"`、
    `MappedData="ToInputFile"`。
- 静力分析参考温度（热应变零应变温度）：`static_analysis.EnvironmentTemperature`
  在加载前实测 `22 [C]`（Mechanical 默认环境温度），赋 `Quantity(25.0, "C")` 后回读 `25 [C]`，
  求解输入卡中为 `tref,25.`。Body 的 `ThermalStrainEffects=True`、
  `UseReferenceTemperatureByBody=False`、`ReferenceTemperatureValue=22 [C]`（未被 body 覆盖）。
- 静力固定约束：`static.AddFixedSupport()` + `Location=Selection(GeometryEntities, [24])`，
  状态 `FullyDefined`。
- 结果对象 API：`Solution.AddDirectionalDeformation()`（`NormalOrientation=NormalOrientationType.XAxis`，
  可再设 `Location=Selection(face 25)` 得到端面域结果）、`AddTotalDeformation()`、
  `AddEquivalentStress()`、`AddForceReaction()`（`BoundaryConditionSelection = fixed`）均实测可用。

### 2.4 求解流程与耗时（r01 / r02）

- setup 脚本（仅配置两分析 + 网格 + 结果对象）通过 `static.GetContainer("Model").SendCommand` 发送，
  `mech_status.txt=OK`；`model.Exit()`、`Save`。
- Workbench 层 `thermal.Update()`：17.5 s / 17.3 s；`static.Update()`（数据传递+求解）：23.9 s / 21.3 s；
  Journal 总耗时 93.7 s / 91.0 s（r02 另等待共享租约约 5 分钟，整个进程 395.9 s）。
- 两次运行后均无本 lane 遗留 `RunWB2/AnsysWBU/Ansys252/MAPDL` 进程（`leftover_processes=[]`），
  `mech_status.txt=OK`、`DONE` 存在、`FAILED` 不存在、`mechanical_error.txt` 不存在。

## 3. 基准设置与解析解

夹具：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_inputs_r01/beam_100x12x12.step`
（100×12×12 mm 单实体矩形杆，材料为模型默认 `Structural Steel`，**未修改任何材料参数**）。

- 尺寸：`L=0.1 m`，`A=0.012×0.012=1.44e-4 m²`，`V=1.44e-5 m³`；X 向长，x∈[0, 0.1] m。
- 面：`24` 为 x=0 根端面；`25` 为 x=100 mm 自由端面；`26..29` 为四个侧面；体索引 `0`。
- 模型实测材料：`k=60.5 W/(m·K)`、`alpha(ALPX)=1.2e-5 K^-1`、`E=2e11 Pa`、`nu=0.3`、`rho=7850 kg/m³`。
- 网格：全局 `ElementSize=2 mm`，`1800` 单元、`9233` 节点（与 G4 热基准相同）。

**热边界**：面 24 定温 `25 °C`；面 25 总热流 `10 W`；面 26–29 `PerfectlyInsulated`。
热求解输入卡 `SYS\MECH\ds.dat` 实测：`d,_CM38,temp,25.`；
`sf,all,hflux,69444.4444444496`（=10 W / 1.44e-4 m² = 69444.4444 W/m²）。

**静力边界**：面 24 `Fixed Support`；`EnvironmentTemperature=25 °C`（=热应变参考温度 Tref）；
**无任何机械载荷/压力/强制位移**；温度只能来自 Workbench 链接。

**一维解析（Tref=T0=25 °C）**：

- `T(x) = T0 + Q·x/(k·A)`；端部温升 `ΔT = Q·L/(k·A) = 114.784205693 K`；
  `T_tip = 139.784205693 °C`。
- 自由端轴向伸长：`u_x(L) = ∫₀ᴸ alpha·(T(x)−Tref) dx = alpha·Q·L²/(2·k·A) = alpha·ΔT·L/2
  = 6.887052341597796e-5 m = 68.870523 µm`。
- 注：若误用 `alpha·ΔT·L`（把整根杆都当成端部最高温）会得到 `1.3774e-4 m`，是线性温度梯度精确积分的
  2 倍；本基准用积分式。自由杆一维等效（von Mises）应力理论为 0；端部夹具/边界角点的三维局部应力
  不由该一维式预测，也不作为本基准通过判据。

## 4. 真实求解数值（r01 与 r02 数值完全一致）

### 4.1 热场（热求解结果，重开模型回读）

| 量 | 实测 | 解析/对照 | 误差 |
|---|---|---|---|
| T_min | `25.000000000 °C` | 25 °C | 0 |
| T_global max | `139.784210205 °C` | 139.784205693 °C | `Δ=4.51e-6 K`，相对 `3.23e-8` |
| T_tip 面域 probe（max=min=avg） | `139.784210205 °C` | 同上 | 同上 |
| T_平均（global Average） | `82.392103032 °C` | 一维体积平均 82.39210 °C | 仅记录，未作判据 |

热结果 `IsSolved=True`，`TemperatureResult` 对象：`thermal_struct_Temperature`、
`thermal_struct_TipTemperature`。

### 4.2 静力结构（同一共享模型、同一网格、热场导入后）

| 量 | 实测（SI） | 对照 | 误差/说明 |
|---|---|---|---|
| UX 全局最大值 | `6.905410555e-5 m`（69.0541 µm） | 解析 6.887052342e-5 m | **+0.26656 %**（三维角点/端部效应） |
| 自由端面（face 25）UX max | `6.905410555e-5 m` | 同上 | 与全局 max 相同 |
| 自由端面（face 25）UX 面积平均 | `6.885257159e-5 m`（68.8526 µm） | 解析 6.887052342e-5 m（一维杆对应量） | **−0.02607 %**（`Δ=−1.795e-7 m`） |
| UX 全局最小值 | `−1.774381388e-7 m` | — | 局部泊松/边界效应 |
| 总变形 max | `6.954736020e-5 m`（69.5474 µm） | — | 含横向收缩分量，不等于轴向伸长 |
| 等效应力 max | `2.450877854e7 Pa`（24.51 MPa） | 一维自由杆 0 | 夹具/边界角点局部三维应力，**未通过解析验证，不作判据** |
| 等效应力 min / avg | `1.021932 Pa` / `3.898368e5 Pa` | — | 仅记录 |
| 固定端支反力合力 Total | `4.173655016e-5 N` | 全约束特征力 `E·A·alpha·ΔT_mean = 19834.71 N` | 比值 `2.1e-9`，净反力≈0，符合自由膨胀 |

- 静力结果状态：`DirectionalDeformation`、`TotalDeformation`、`EquivalentStress`、`ForceReaction`
  均 `Solved`/`IsSolved=True`，单位为 `m`/`Pa`/`N`（SI）。
- 轴向伸长从 `6.887e-5 m`（解析）量级与符号均一致；若温度场未传入静力模型，自由杆变形应为 0，
  若只施加端部最高温，则应为 `1.377e-4 m`。实测 `6.885e-5 m`（端面平均）与线性梯度积分吻合，
  证明传入的是**分布温度场**而非常温/零场。

## 5. 耦合链路直接证据（不是热-only，也不是手工加温度）

1. **结构求解输入卡**（Workbench 数据传递生成，只读解析；两份运行均通过核验）：
   `...\thermal_struct_solve_r01\proj\proj_files\dp0\SYS-1\MECH\ds.dat`
   - 第 12882–12883 行：`/com,*********** Set Reference Temperature ***********`、`tref,25.`
   - 第 12888 行：`MP,ALPX,1,1.2e-05,`
   - 第 12957–12959 行：`/com,*********** Create Imported Load "Imported Body Temperature" ***********`、
     `bfblock,2,temp,9233,9233,0`
   - 其后 9233 行节点温度数据（节点 1..9233，每行 `节点号 温度`），实测数值范围
     **`25.0` – `139.7842102 °C`**，与热求解节点温度场极值一致；节点数=9233=结构网格节点数。
     这是完整的非均匀节点温度场，由 Workbench `Imported Body Temperature` 映射后写入 MAPDL 输入。
2. **结构 `solve.out`**（运行目录快照 `solve_out_structural.txt`）：
   - 第 205 行左右 `*********** Set Reference Temperature ***********`；
   - 第 257 行 `*********** Create Imported Load "Imported Body Temperature" ***********`；
   - 第 637 行 `RUN COMPLETED`；`NUMBER OF ERROR MESSAGES ENCOUNTERED= 0`；
   - 无 `VERIFICATION RUN ONLY` 标记。
3. **热 `solve.out`**（`solve_out_thermal.txt`）：
   - `Define Temperature Constraint`、`Create "Heat Flow"`；第 640 行 `RUN COMPLETED`；无验证模式标记。
4. **重开模型回读**（`results_after_update.json`）：热分析 `Solved`、`Solution Solved`；
   静力分析 `Solved`、`Solution Solved`；`Imported Body Temperature` `ObjectState=Solved`；
   `EnvironmentTemperature=25 [C]`。
5. **r02/r03 复现**：同一驱动、两个全新运行目录，全部数值与 r01 逐位一致；r02、r03 `--mode verify` 均 60/60 通过；r01 旧原始回读缺一个字段，严格复评为 59/60。

## 6. 报告文件

| 文件 | 内容 |
|---|---|
| `reports/G5_thermal_structural_probe_transport_thermal_struct_link_r01.json` | 首次探针失败 transport（API 判别陷阱） |
| `reports/G5_thermal_structural_probe_transport_thermal_struct_link_r02.json` | 成功诊断探针 transport（无求解） |
| `reports/G5_thermal_structural_transport_thermal_struct_solve_r01.json` / `..._r02.json` | 两次真实求解 transport |
| `reports/G5_thermal_structural_metrics_thermal_struct_solve_r01.json` / `..._r02.json` / `..._r03.json` | r01 严格复评 59/60（缺 TransferTemperaturesDuringSolve 旧回读字段）；r02、r03 60/60 全真 |
| `reports/G5_thermal_structural_metrics_thermal_struct_solve_r01_initial_eval.json` | r01 首次自动评估（当时检查集 47 项中 2 项 false，驱动读取 bug；保留原始评估） |
| `reports/G5_thermal_structural_verify_thermal_struct_solve_r02_strict.log` / `..._r03.log` | 严格驱动重评输出（exit 0，60/60）；r01 严格重评为 exit 4（59/60）仅作审计 |
| `reports/G5_thermal_structural_unit_tests.log` | 全量单测输出：`692 passed, 2 warnings in 2.02s`（含其他 lane 新增；本 lane 65 passed） |

说明：r01 首次自动评估曾因驱动读取 `environment_temperature` 字典格式的 bug 失败两项；修复读取并补充回读属性后，r02 全新运行通过。独立复核随后发现探针对缺失的 `TransferTemperaturesDuringSolve` 使用了默认 `"True"`，会让缺字段的 r01 被误判为完整通过。已删除该默认值：r01 原始回读确实缺字段，严格复评为 **59/60、exit 4**；为避免篡改旧证据，另以全新目录 `r03` 用修正后的驱动/回读脚本重跑真实耦合，**60/60、exit 0**，数值与 r02 一致。r01 保留仅作历史审计，不能计入完全通过。

## 7. 复现命令

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
$py = 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe'

# 离线单测（不启动 ANSYS）
& $py -m pytest G:\杂活儿\CAE-AUTO\tests\unit\test_thermal_structural.py -q      # 65 passed
& $py -m pytest G:\杂活儿\CAE-AUTO\tests\unit -q                                   # 692 passed（当前会话快照）

# 真实求解（必须用全新 ASCII tag；经共享 SolverLease；可能等待租约数分钟）
& $py G:\杂活儿\CAE-AUTO\tests\integration\run_thermal_structural_probe.py thermal_struct_solve_r03 --mode solve --timeout-s 1800 --setup-timeout-s 420 --lease-timeout-s 7200

# 仅离线重评已有运行（不启动 ANSYS）
& $py G:\杂活儿\CAE-AUTO\tests\integration\run_thermal_structural_probe.py thermal_struct_solve_r01 --mode verify
```

Python 调用入口：

```python
from cae_auto.ansys.thermal_structural import (
    ThermalStructuralSetup, run_thermal_structural_coupled,
)
config = ThermalStructuralSetup(
    active_body_indices=(0,),
    temperature_face_ids=(24,), temperature_C=25.0,
    heat_flow_face_ids=(25,), heat_flow_W=10.0,
    fixed_face_ids=(24,), insulated_face_ids=(26, 27, 28, 29),
    probe_face_ids=(25,), element_size_mm=2.0,
    reference_temperature_C=25.0, result_prefix="thermal_struct",
)
result = run_thermal_structural_coupled(
    r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/<fresh_ascii_tag>",
    geometry_file=r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_inputs_r01/beam_100x12x12.step",
    config=config, timeout_s=1800, setup_timeout_s=420, lease_timeout_s=7200,
)
```

## 8. 局限与未验证项（不得外推为通用能力）

1. **单向顺序耦合**：仅热→静力；静力变形不反馈热场；未做双向/瞬态热耦合。
2. **仅本机默认 Structural Steel 常数属性**（k=60.5、alpha=1.2e-5、E=2e11、nu=0.3），未验证温度相关
   材料、其他牌号、各向异性热膨胀或材料覆盖组合；未实现任意材料热/力学属性写入。
3. **仅单实体、单材料、均匀 2 mm 网格、线性小变形、无接触/预应力/机械载荷**的 100×12×12 mm 杆；
   未验证多体装配、压力/力/重力与热载荷组合、螺栓/接触、塑性/蠕变、辐射/对流（本基准侧面绝热）、
   瞬态热。结果仅一个热流水平（10 W），未做热流敏感性/网格收敛。
4. **应力场不作验证结论**：端面平均/最大轴向位移与解析吻合，支反力≈0；但 `EquivalentStress max=24.51 MPa`
   位于夹具/边界角点局部三维效应区，无解析对应、未做网格收敛，仅作为真实求解的应力结果记录，
   不宣称应力精度已验证。
5. **未接入 planner/resolver/case.yaml/DAG**，是受控原型；未修改 `__init__.py` 导出，由 lead 集成。
6. Workflow 依赖本机 Workbench/Mechanical 许可与共享租约；r02 曾等待其他 lane 约 5 分钟才获得租约；
   所有真实启动均经 `run_thermal_structural_coupled` 的 `SolverLease`，未直接运行 `RunWB2`。
