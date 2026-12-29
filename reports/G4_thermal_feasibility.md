# G4 稳态热 / 发热功率真实求解可行性报告（Lane D）

- 日期：2026-12-17（Asia/Shanghai）
- 范围：稳态热，用户给定发热功率（W）施加在体或端面上；不涉及许可修改/绕过。
- 结论：**通过**。在本机 ANSYS 2025 R2 v252（第三方整合安装）上，已通过共享串行传输器
  `cae_auto.ansys.run_workbench_mechanical_batch` 真实完成 3 个稳态热求解闭环：
  1. 端面热流 `Heat Flow = 10 W` + 另一端面定温 25 °C；
  2. 体内部发热 `Internal Heat Generation` 总功率 `10 W`（由 `W/m³ = P / V` 换算）+ 端面定温 25 °C；
  3. 端面热流 `10 W` + 四侧面对流 `h = 10 W/(m²·K)`、环境 25 °C + 端面定温 25 °C。
  三个工况均在 Workbench `Update` 重新打开模型后回读温度极值，且与一维解析解吻合到
  `3.2e-8`（导热）、`2.7e-8`（体发热）、`2.9e-4`（对流，3D 端部角点效应）相对误差。

## 1. 新增文件

- `src/cae_auto/ansys/mechanical_thermal.py`
  - `MechanicalThermalSetup`（冻结 dataclass，参数校验，含 `heat_generation_W_m3` 换算属性）。
  - `render_mechanical_thermal_setup(config)`：生成 IronPython 2.7 兼容的 Mechanical 设置脚本。
  - `render_mechanical_thermal_readback()`：生成 Workbench Update 之后重新打开模型的回读脚本。
- `tests/unit/test_mechanical_thermal.py`：41 条离线单测（渲染/编译/参数边界/单位换算回归）。
- `reports/G4_thermal_generate_fixture.py`：gmsh OCC 生成 100×12×12 mm 单实体矩形梁 STEP 夹具。
- `reports/G4_thermal_probe_api.py`：真实 Mechanical API 探针驱动（通过共享传输器）。
- `reports/G4_thermal_smoke.py`：真实稳态热求解驱动（`face` / `body` / `convection` 三模式）。
- 证据 JSON/MD：`reports/G4_thermal_*_result.json`、`reports/G4_thermal_*_transport.json`、`reports/G4_thermal_unit_tests.md`。
- 未改动任何共享文件；未改动 `src/cae_auto/ansys/__init__.py`（集成时由 lead 导出新类）。

夹具几何由 `reports/G4_thermal_generate_fixture.py` 生成到
`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_inputs_r01/beam_100x12x12.step`：
X 向长 100 mm、Y/Z 各 12 mm；截面积 `A = 1.44e-4 m²`、`L = 0.1 m`、体积 `1.44e-5 m³`。

## 2. 真实 API 事实（v252 实测，非仅 stubs）

参考的已装 stubs 路径：
`G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Lib\site-packages\ansys\mechanical\stubs\v252\Ansys\ACT\Automation\Mechanical\...`
（`Analysis.AddHeatFlow/AddTemperature/AddConvection/AddInternalHeatGeneration/AddPerfectlyInsulated/AddHeatFlux/AddRadiation`；`BoundaryConditions.HeatFlow/InternalHeatGeneration/Temperature/Convection/PerfectlyInsulated`；`Results.ThermalResults.TemperatureResult`）。

### 2.1 Workbench / 分析对象

- `GetTemplate(TemplateName="Steady-State Thermal", Solver="ANSYS")` 可用；新建系统后 Mechanical 模型自带 **1 个**分析：
  - `analysis.Name = "Steady-State Thermal"`，`analysis.GetType().Name = "Analysis"`；
  - 初始子对象：`Initial Temperature`（`InitialCondition`）、`Analysis Settings`（`ANSYSAnalysisSettings`）、`Solution`。
- 应直接使用已有分析，不要再 `AddSteadyStateThermalAnalysis()`（否则会得到两个分析）。
- 活动单位：`Length=m`、`Force=N`、`Stress=Pa`、`Temperature=C`、`Energy=J`。
  （`CurrentUnitFromQuantityName("Heat Transfer Rate")` 返回空串，不是有效查询名。）

### 2.2 夹具实体/面 ID（本夹具，供复核）

- 体 0：`Open CASCADE STEP translator 7.8 1|Solid`，材料 `Structural Steel`，`GeoBody.Id = 30`，
  `body.Volume` 为 Quantity：`1.4399999999760001E-05 [m m m]`（`.Value = 1.43999999998e-05`），质量 `0.11304 kg`。
- 6 个面（`body.GetGeoBody().Faces`，`f.Id` 为稳定面 ID；`f.Centroid` 是 `Array[float]`，不是 `.X/.Y/.Z` 对象）：
  - `24`：x=0 端面，面积 144 mm²，质心 `[0, 6, 6]`（固定温度面）；
  - `25`：x=100 端面，面积 144 mm²，质心 `[100, 6, 6]`（热流/发热出口 + probe 面）；
  - `26/27/28/29`：y=0、y=12、z=0、z=12 四个侧面，面积各 1200 mm²。

### 2.3 材料热物性

- 默认 `Structural Steel` 的 `GetAsDictionary()` 实测：
  - `Isotropic Thermal Conductivity`: `{'Thermal Conductivity': ('W m^-1 K^-1', [60.5]), 'Temperature': ('K', [294.15]), 'Definition': '', 'Behavior': 'Isotropic'}` → **k = 60.5 W/(m·K)**，单点常数表。
  - `Specific Heat Constant Pressure`: `Specific Heat = 434 J kg^-1 K^-1`；`Density = 7850 kg m^-3`。
- 本模块**不覆盖**热物性，`material.mode="model_default_unmodified"`，只在结果 JSON 中回读记录 k=60.5。
  现有 `SingleMaterialOverride` 只改 E/ν/ρ，不能用于设置热导率；任意真实材料的热物性写入/校验仍待后续实现。

### 2.4 载荷与边界（实测关键：所有标量载荷都是 Field.Output 接口）

| 载荷 | 创建 | 位置 | 数值设置（已验证） | 实测单位/默认值 |
|---|---|---|---|---|
| Temperature | `analysis.AddTemperature()` | `.Location = SelectionInfo(GeometryEntities, Ids=[面ID])` | `temp.Magnitude.Output.DiscreteValues = [Quantity("25[C]")]` | 单位 `C`；默认 `[22 [C]]`；回读 `[25 [C]]` |
| Heat Flow | `analysis.AddHeatFlow()` | 同上 | `hf.Magnitude.Output.DiscreteValues = [Quantity(10.0, "W")]`；`hf.DefineAs = LoadVariationType.ConstantOrHeatFlow` | 单位 `W`，QuantityName `Power`；默认已是 ConstantOrHeatFlow；回读 `[10 [W]]` |
| Internal Heat Generation | `analysis.AddInternalHeatGeneration()` | `.Location = SelectionInfo(GeometryEntities, Ids=[GeoBody.Id])`，本例体 ID 30 | `ihg.Magnitude.Output.DiscreteValues = [Quantity(69444.4444444, "W m^-1 m^-1 m^-1")]` | **体发热率 W/m³**；单位 `W m^-1 m^-1 m^-1`；默认 `[0 [W m^-1 m^-1 m^-1]]`；无 `.DefineAs` 属性 |
| Convection | `analysis.AddConvection()` | 同上（侧面 ID） | `conv.FilmCoefficient.Output.DiscreteValues = [Quantity(10.0, "W m^-1 m^-1 C^-1")]`；`conv.AmbientTemperature.Output.DiscreteValues = [Quantity("25[C]")]` | 默认膜系数 `0`、环境温度 `[22 [C]]`；`CoefficientType=AverageFilmTemperature`，`EditDataFor=FilmCoefficient`；回读 `[10 [W m^-1 m^-1 C^-1]]`、`[25 [C]]` |
| Perfectly Insulated | `analysis.AddPerfectlyInsulated()` | `.Location = SelectionInfo(GeometryEntities, Ids=[面ID...])` | 无需数值 | 实测可设置多面 ID 位置 |
| Heat Flux | `analysis.AddHeatFlux()` | — | 可设置，单位 `W m^-1 m^-1`（W/m²） | 本模块未暴露该载荷 |
| Radiation | `analysis.AddRadiation()` | — | 可创建（Emissivity/AmbientTemperature 等） | 未使用 |

**关键坑（保留失败证据）**：

- `probes\thermal_probe01`：模板 `"Steady-State Thermal"` 实测可用；探针因 `face.Centroid.X` 抛
  `AttributeError("'Array[float]' object has no attribute 'X'")` 失败（改用索引/兼容访问后通过）。
- `probes\thermal_probe02`：对 `Temperature.Magnitude` **直接赋值 Quantity**（`temp.Magnitude = Quantity(...)`）
  会在 Mechanical 内弹出阻塞式 **"Expression Error"** 模态对话框，脚本挂起、状态文件不写出。
  正确做法是按官方 Scripting 模式逐标量 Field 设置
  `load.Magnitude.Output.DiscreteValues = [Quantity(...)]`（Convection 用 `.FilmCoefficient.Output`、
  `.AmbientTemperature.Output`）。模块单测已加入防回归断言。
- 正确探针 `probes\thermal_probe03` 完成并写出 `thermal_probe.json`（rc=0, done=true, status OK）。

### 2.5 结果与回读

- `solution.AddTemperature()` 创建设置内全局温度结果（`TemperatureResult`）；`.Name` 可设；
  `.Maximum`、`.Minimum`、`.Average`、`.IsSolved` 可读，`str()` 形如 `"139.78421020507813 [C]"`。
- 将结果对象的 `.Location` 设为面选择集，可创建**面域 scoped Temperature 结果**（本模块的 `probe_face_ids`），
  实测返回该端面上的 max/min/avg，与全局极值一致（1D 等温端面）。
- Workbench `Update` 后重新发送的回读脚本能从重新打开的模型 `analysis.Solution.Children` 中
  读出两个 `TemperatureResult`，`IsSolved="True"`，数值与设置阶段写出的 `results.json` 一致（相对差 <1e-6）。

## 3. 真实求解数值证据

所有运行命令均使用：
`$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'; & 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' <脚本> <参数>`
（真实 ANSYS 启动全部经 `run_workbench_mechanical_batch` 与 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock` 租约）。

### 3.1 生成夹具与离线单测

```powershell
# 生成夹具
...\python.exe G:\杂活儿\CAE-AUTO\reports\G4_thermal_generate_fixture.py G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_inputs_r01
# 输出：G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_inputs_r01/beam_100x12x12.step 15429

# 单元测试
...\python.exe -m pytest G:\杂活儿\CAE-AUTO\tests\unit\test_mechanical_thermal.py -q
# 输出：41 passed in 0.06s（reports/G4_thermal_unit_tests.md）
```

### 3.2 三个真实闭环（每例网格：1800 单元、9233 节点，全局尺寸 2 mm）

| 运行目录（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/`） | 工况 | 实测 T_min (°C) | 实测 T_max (°C) | 实测端面 probe avg (°C) | 一维解析热端 (°C) | 相对误差(max) | 绝对误差(K) |
|---|---|---|---|---|---|---|---|
| `thermal_smoke_face01` | 端面 24 定温 25 °C；端面 25 热流 10 W；侧面 26–29 PerfectlyInsulated | 25.000000000 | 139.784210205 | 139.784210205 | 139.784205693（ΔT=114.784205693 K） | 3.228e-08 | 4.51e-06 |
| `thermal_smoke_body01` | 端面 24 定温 25 °C；体 0 内部发热 10 W → 694444.444444 W/m³；其余面 25–29 PerfectlyInsulated | 25.000000000 | 82.392105103 | 82.392105103 | 82.392102847（ΔT=57.392102847 K） | 2.738e-08 | 2.26e-06 |
| `thermal_smoke_conv01` | 端面 24 定温 25 °C；端面 25 热流 10 W；侧面 26–29 对流 h=10 W/(m²·K)、T∞=25 °C | 25.000000000 | 122.538558960 | 122.500160504 | 122.502442408（ΔT=97.502442408 K） | 2.948e-04（max）；1.863e-05（probe avg） | 3.61e-02（max）；1.86e-05 rel（probe avg） |

解析公式（k=60.5 W/(m·K)、A=1.44e-4 m²、L=0.1 m、P=10 W）：

- face：`ΔT = Q L / (k A)` = 114.784205693 K；
- body：均匀体发热、x=0 定温、x=L 绝热的一维解 `T(x)=T0+q'''/(2k)(2Lx−x²)`，
  故 `ΔT_max = P L / (2 k A)` = 57.392102847 K；
- convection：一维等截面肋（基温=环境，端部热流 Q，侧面 h，周长 `P_perim=4×12 mm=0.048 m`）：
  `m = sqrt(h P_perim/(k A)) = 7.422696 1/m`，`ΔT_tip = Q/(k A m)·tanh(m L)` = 97.502442408 K；
  3D 全局 max 比一维端面平均高 0.036 K（端面角点/侧面对流的三维效应），
  probe 面平均 122.500160504 °C 与一维解相对差 1.86e-5。

各次运行结果要点：

- 三次运行均为 `rc=0, timed_out=False, done=True, failed_marker=False`，日志：
  `Mechanical setup status=OK` → `target Update (solve/persist) completed` → `readback sent` → `journal DONE`。
- 三个工况全部 11 项自动检查通过（setup 状态、k=60.5、材料未修改、`IsSolved=True`、T_min=T0、
  T_max 与解析误差、probe max/avg 与解析误差、重开后结果对象数量、重开后数值与 setup 阶段一致）；
  详见 `G4_thermal_face_result.json`、`G4_thermal_body_result.json`、`G4_thermal_convection_result.json`。
- 载荷回读验证（脚本在求解前检查，不一致即 FAIL）：
  - face/conv：`temperature=[25 [C]]` 位置 `[24]`；`heat_flow=[10 [W]]`、`DefineAs=ConstantOrHeatFlow`、位置 `[25]`；
  - body：`internal_heat_generation=[694444.4444444445 [W m^-1 m^-1 m^-1]]`、位置 `[30]`（体 GeoBody ID）、
    `body_volume_live=1.4399999999760001E-05 [m m m]`；其余面 25–29 绝热；
  - conv：`film_coefficient=[10 [W m^-1 m^-1 C^-1]]`、`ambient_temperature=[25 [C]]`、位置 `[26,27,28,29]`。
- 每次运行后检查无遗留 `RunWB2/AnsysWBU/Mechanical` 进程。

结果 JSON 路径：

- `reports\G4_thermal_face_result.json`、`reports\G4_thermal_face_transport.json`
- `reports\G4_thermal_body_result.json`、`reports\G4_thermal_body_transport.json`
- `reports\G4_thermal_convection_result.json`、`reports\G4_thermal_convection_transport.json`
- `reports\G4_thermal_probe_transport.json`（对应 `thermal_probe03`）
- 原始证据在各自 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_smoke_*/` 与 `thermal_probe0*\` 运行目录
  （`journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、`results.json`、
  `results_after_update.json`、原生 `proj\proj.wbpj`）。

## 4. 生成模块用法（集成入口）

```python
from cae_auto.ansys import run_workbench_mechanical_batch
from cae_auto.ansys.mechanical_thermal import (
    MechanicalThermalSetup,
    render_mechanical_thermal_setup,
    render_mechanical_thermal_readback,
)

config = MechanicalThermalSetup(
    active_body_indices=(0,),
    temperature_face_ids=(24,), temperature_C=25.0,
    # 二选一或同时：
    # heat_flow_face_ids=(25,), heat_flow_W=10.0,
    body_heat_power_W=10.0, body_volume_m3=1.44e-5,
    # 可选对流：
    # convection_face_ids=(26, 27, 28, 29), ambient_C=25.0, film_coefficient_W_m2K=10.0,
    insulated_face_ids=(25, 26, 27, 28, 29),
    probe_face_ids=(25,), element_size_mm=2.0, result_prefix="thermal_body",
)
result = run_workbench_mechanical_batch(
    r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/<fresh_ascii_tag>",
    template="Steady-State Thermal",
    geometry_file=r"...\beam_100x12x12.step",
    mech_setup_script=render_mechanical_thermal_setup(config),
    mech_readback_script=render_mechanical_thermal_readback(),
    timeout_s=720, setup_timeout_s=300, finalize_update=True,
)
```

参数规则（均有单测）：

- 至少一个热源（`heat_flow_W` 非零，或 `body_heat_power_W > 0`），至少一个温度/散热边界
  （`temperature_C` 或对流三件套）；温度面、热流面、对流面、绝热面四类面 ID 互不允许重叠；
- `body_heat_power_W` 仅支持恰好一个活动体，必须显式给 `body_volume_m3`（m³）；内部换算
  `q'''[W/m³] = P[W] / V[m³]`；
- 温度面、热流面、对流的“面 ID 列表 + 数值”必须成对给出；`probe_face_ids` 仅用于额外结果域，允许与载荷面重叠；
- 渲染结果为纯 ASCII IronPython 2.7 脚本；`@ROUND_DIR@` 交由传输器在 staging 时替换；
  setup 脚本内先做载荷回读数值校验再网格/求解，失败写 `mechanical_error.txt` 与 `mech_status.txt=FAIL`，
  不产生假成功结果。

## 5. 局限与未验证项

1. **仅验证默认 Structural Steel 热物性**（k=60.5 W/(m·K)，单点常数表）。未实现按牌号写入热导率/比热，
   也未与 `SingleMaterialOverride`（只改 E/ν/ρ）组合；真实材料需另行导入/写入并回读验证。
2. **单位系统假设**：已验证的活动单位为 `m, N, Pa, C, W`；体发热率按 `W m^-1 m^-1 m^-1`（W/m³）写入，
   脚本对温度单位（C/K）与功率/膜系数/体发热显示单位做了校验，遇到不支持的单位会显式失败；
   其他单位制（如 mm-t-s）下 `body_volume_m3` 仍要求 m³，需由调用方换算。
3. **体发热仅支持单活动体、均匀体发热**；非均匀发热分布/多热源体未支持。热流施加在面上，为总功率 W；
   未暴露 Heat Flux（W/m²）接口给契约层。
4. **稳态、线性、各向同性、k 不随温度变化**；无辐射、无接触热阻/界面热导、无多体、无初始温度敏感性、
   无热应力/热变形顺序耦合（尚未接入 Static Structural）。每一步只允许模型中恰好一个分析。
5. **网格**：三个工况均用 2 mm 全局尺寸（1800 单元/9233 节点）；未做独立网格收敛研究；
   当前解析误差已经很小，但任意 CAD 的网格无关性仍需按项目门禁另做。
6. `body` 模式全局 `Average` 为 63.121 °C，而一维体积平均理论值约为 63.261 °C（差约 0.22%），
   该字段未用作通过判据；极值与 probe 面 avg 已足够校验。
7. 探针 `thermal_probe02` 因模态 "Expression Error" 挂起，最终在工具超时后终止；之后确认无遗留
   RunWB2/AnsysWBU 进程。其运行目录保留作为失败证据，未产出有效结果；`thermal_probe03` 才是有效探针证据。

## 6. 下一步集成建议（给 lead）

1. 在 `src/cae_auto/ansys/__init__.py` 导出 `MechanicalThermalSetup`、`render_mechanical_thermal_setup`、
   `render_mechanical_thermal_readback`，并把 `reports/G4_thermal_smoke.py` 的逻辑迁入正式
   `tests/integration/` 基准（或 contract/planning 调用层）。
2. `thermal.sources: [{target: body:..., power_W: ...}]` 解析：从 inventory 的体体积（换算 m³）计算
   `body_heat_power_W` + `body_volume_m3`，或把功率映射到热流面；`ambient_C`/`convection_W_m2K`
   映射到 `ambient_C`/`film_coefficient_W_m2K`，并指定对流面（默认规则要写入 `defaults.yaml` 并明示假设）。
3. 补材料热导率（及比热）写入/回读能力后，才能对非钢材料给出可信温度场；再考虑热-结构顺序耦合
   （把稳态温度场作为静力分析的温度载荷/热膨胀输入）。
