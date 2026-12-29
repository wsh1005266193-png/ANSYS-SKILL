# G4 机械材料热物性写入/回读与稳态热验证报告（Lane P）

- 日期：2026-12-17（Asia/Shanghai）
- 环境：本机 ANSYS 2025 R2 v252（第三方整合安装），Windows；全部真实 ANSYS 启动均经
  `cae_auto.ansys.run_workbench_mechanical_batch` 与共享租约
  `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock` 串行执行；未绕过许可，未调用直接 MAPDL 求解器。
- 结论：**通过**。
  1. 全新项目中唯一默认材料 `Structural Steel` 的 `Thermal Conductivity`（工程数据
     `Thermal Conductivity` 属性）由 60.5 改写为 120.5 / 121.0 W/(m·K)，
     `Specific Heat`（工程数据 `Specific Heat` 属性）由 434 改写为 900 J/(kg·K)；
     立即 `GetAsDouble(0)` 回读与 `model.Materials.RefreshMaterials()` 之后的
     `GetAsDictionary()` 回读均为新值，Density / Young's Modulus / Poisson's Ratio 未被改动。
  2. 在真实稳态热求解（100×12×12 mm 单实体杆，x=0 面定温 25 °C、x=100 端面热流 10 W、
     四个侧面 PerfectlyInsulated、网格 1800 单元 / 9233 节点）中，k=121.0 使温升由
     `114.784210205 K` 降至 `57.392105103 K`，实际 ΔT 比值
     `0.500000000000`，与 `k_default/k_override = 60.5/121.0 = 0.5` 一致；
     两端极值与一维解析解 `ΔT = Q L/(k A)` 相对误差 `2.738e-08`。
  3. Workbench `target.Update()` 求解/保存并重新打开模型后，回读脚本从
     `GetAsDictionary()` 再次读到 k=`[121.0] W m^-1 K^-1`、cp=`[900.0] J kg^-1 K^-1`、
     density=7850 kg/m^3、E=200 GPa、ν=0.3，两个 TemperatureResult 均为 `IsSolved=True`。

## 1. 新增文件（仅 Lane P 写范围）

- `src/cae_auto/ansys/material_thermal_props.py`
  - `ThermalPropertyOverride`（冻结 dataclass：`thermal_conductivity_W_mK`、
    `specific_heat_J_kgK`、可选 `material_name`；正有限数/ASCII 名称校验，至少给一个属性）。
  - `render_thermal_property_probe_script(override)`：只写/回读材料热物性、不加载/不求解的
    ASCII IronPython 2.7 探针脚本。
  - `render_thermal_setup_with_override(config, override)`：组合现有
    `mechanical_thermal.render_mechanical_thermal_setup(config)` 生成的稳态热脚本，在载荷/
    网格/求解之前注入并执行热物性覆盖与回读校验（不改 `mechanical_thermal.py` 本身；
    上游模板锚点缺失会显式报错，不会静默跳过覆盖）。
  - `render_thermal_material_readback()`：Workbench Update 重开模型后的回读脚本，输出
     `results_after_update.json`（温度结果与 `render_mechanical_thermal_readback` 同形，
     `results` 列表外新增 `materials` 回读列表）。
  - `predicted_conduction_delta_T_K(...)`：一维稳态导热温升纯函数
    `ΔT = Q L / (k A)`（含输入校验）。
- `tests/unit/test_material_thermal_props.py`：41 条离线单测（渲染 ASCII/可编译/占位符、
  组合锚点、参数边界、`duplicate` 防回归、解析温升公式等）。
- `reports/G4_material_thermal_probe.py`：原始 Mechanical API 探针驱动（无求解，
  `finalize_update=False`），产出 `G4_material_thermal_probe_raw.json`。
- `reports/G4_material_thermal_run.py`：真实运行驱动，`probe` / `default` / `override`
  三模式；租约忙时自动换新 run tag 重试；`--parse-existing` 可离线重解析已完成运行目录。
- `reports/G4_material_thermal_verify.py`：离线汇总 default/override 两次真实求解并写
  `G4_material_thermal_benchmark.json`。
- 报告/证据：`reports/G4_material_thermal_*.md|json|log`（见 §5）。
- 未修改 `__init__.py`、`mechanical_thermal.py`、`materials_import.py` 或其他 lane 文件。

## 2. 实测 API 事实（ANSYS 2025 R2 v252）

### 2.1 Engineering Data 变量布局（`material_thermal_probe01` + `material_thermal_props_probe01`）

- `mat = model.Materials.GetChildren(DataModelObjectCategory.Material, True)[0]`
  为 `Ansys.ACT.Automation.Mechanical.Material`；`mat.GetEngineeringDataMaterial()` 类型
  `Ansys.EngineeringData.Material.MaterialClass`；`eda.MaterialProperties` 类型
  `Ansys.EngineeringData.Material.MaterialPropertyCollClass`。
- `MaterialProperties` 属性名共 16 个：`Appearance, Compressive Ultimate Strength,
  Compressive Yield Strength, Density, Tensile Yield Strength, Tensile Ultimate Strength,
  Coefficient of Thermal Expansion, Specific Heat, Thermal Conductivity, S-N Curve,
  Strain-Life Parameters, Resistivity, Elasticity, Relative Permeability,
  Material Unique Id, Field Variable`。
- `Thermal Conductivity` 属性（`MaterialPropertyClass`）：
  - `MaterialPropertyDatas.Count = 1`；`MaterialPropertyDatas.Item[0].Variables.Count = 2`；
  - `Variables.Item[0]`：Name `Thermal Conductivity`，类型
    `Ansys.EngineeringData.Material.MaterialVariableClass`，Unit `W m^-1 C^-1`，
    `Dependent = True`，`GetAsDouble(0)` 默认 60.5；`GetAsDouble(1)` 抛
    `ValueError('Specified argument was out of the range of valid values.')`（单点数据）；
  - `Variables.Item[1]`：Name `Temperature`，类型 `FieldVariableClass`，Unit `C`，
    `Dependent = False`。
- `Specific Heat` 属性：同样 `Count = 1`、2 个变量；
  `Variables.Item[0]`：Name `Specific Heat`，类型 `MaterialVariableClass`，
  Unit `J kg^-1 C^-1`，`Dependent = True`，`GetAsDouble(0)` 默认 434.0；
  `Variables.Item[1]`：Name `Temperature`，类型 `FieldVariableClass`，Unit `C`。
- 历史探针的 `GetDoubleData` 不存在；正确读取方法是 `GetAsDouble(index)`。
- 写入签名：`SetDoubleData(self: Variable, index: UInt32, data: float)`；调用
  `Variables.Item[0].SetDoubleData(0, value)` 返回 `None`，立即
  `GetAsDouble(0)` 即为新值（k 60.5→120.5、cp 434→900）。实测调用
  `GetAsDouble(1)` 越界异常被用作“仅单点”守卫；多行或多点表会显式 FAIL，不会静默截断。

### 2.2 `GetAsDictionary()` 键与单位

- `"Isotropic Thermal Conductivity"` →
  `{'Thermal Conductivity': ('W m^-1 K^-1', [60.5]), 'Temperature': ('K', [294.15]),
  'Definition': '', 'Behavior': 'Isotropic'}`；写入后为 `[120.5]` / `[121.0]`。
- `"Specific Heat Constant Pressure"` →
  `{'Specific Heat': ('J kg^-1 K^-1', [434.0]), 'Definition': 'Constant Pressure',
  'Behavior': ''}`；写入后为 `[900.0]`。
- 写入 k=120.5、cp=900 后，在 `RefreshMaterials()` 之前与之后 `GetAsDictionary()` 均读到新值；
  `RefreshMaterials()` 返回 `None`。
- 未改动属性：Density `7850.0 kg m^-3`、Isotropic Elasticity 的
  `Young's Modulus = 200000000000.0 Pa`、`Poisson's Ratio = 0.3` 在写入前后完全一致
  （`material_thermal_state.json` 中 `untouched_*` 检查全 true）；原始探针完整
  `dict_after_refresh` 中 Bulk/Shear Modulus 与默认值一致（166666666666.667 Pa /
  76923076923.0769 Pa）。

### 2.3 实时探针记录（写入/回读，无求解）

| 运行目录（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/`） | 路径 | 实测 |
|---|---|---|
| `material_thermal_probe01` | 原始 API 探针 `G4_material_thermal_probe.py`（临时脚本，非模块代码），rc=0, done=true, 54.25 s | k `60.5 → 120.5`；cp `434 → 900`；SetDoubleData 返回 None；GetAsDouble(0) 立即回读 120.5/900；刷新前后 GetAsDictionary 一致；原始记录 `reports/G4_material_thermal_probe_raw.json` |
| `material_thermal_props_probe01` | 模块 `render_thermal_property_probe_script(120.5, 900)`，rc=0, done=true, 92.281 s（journal 42.5 s，setup 41.7 s） | 19/19 检查通过；`material_thermal_state.json` 记录 before/after、变量布局、GetAsDouble 前后值、未改动守卫；`results.json` 材料记录 `mode=modified_single_material_in_place`、`thermal_overridden=true`、k=120.5、cp=900.0 |

说明：`G4_material_thermal_probe_transport.json` 与 `G4_material_thermal_probe.log` 由模块
probe 运行（`material_thermal_props_probe01`）覆盖写入；原始 API 探针的传输日志保留在
`material_thermal_probe01\journal_log.txt`，其结构化 API 原始事实保留在
`G4_material_thermal_probe_raw.json`。

## 3. 真实稳态热求解验证

### 3.1 公共算例设置（两次求解完全一致）

- 夹具：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/thermal_inputs_r01/beam_100x12x12.step`
  （由既有 `G4_thermal_generate_fixture.py` 生成），L=0.1 m，截面积 A=0.012×0.012=1.44e-4 m²，
  V=1.44e-5 m³。
- 模板 `Steady-State Thermal`；活动单位 m/N/Pa/C/W；全局网格 2.0 mm（两次均为 1800 单元、9233 节点）。
- 边界：面 24（x=0）Temperature = 25 °C；面 25（x=100）Heat Flow = 10 W；面 26–29
  PerfectlyInsulated；面 25 额外 scoped Temperature probe 结果。
- 载荷回读（求解前校验，两次一致）：`temperature=[25 [C]]` @[24]；
  `heat_flow=[10 [W]]`（`DefineAs=ConstantOrHeatFlow`）@[25]；insulated @[26,27,28,29]。
- 解析式：`ΔT = Q L/(k A) = 10×0.1/(k×1.44e-4)`。

### 3.2 实测结果

| 运行目录（probes\） | 材料路径与实测材料值 | T_min (°C) | T_max (°C) | 探针面 avg (°C) | 解析热端 (°C) | 相对误差(max) | ΔT_model (K) |
|---|---|---:|---:|---:|---:|---:|---:|
| `material_thermal_default01` | 原生 `mechanical_thermal`，default unmodified；k=60.5（旧记录不含 cp；探针 before 实测 cp=434.0） | 25.000000000 | 139.78421020507813 | 139.78421020507813 | 139.7842056932966 | 3.228e-08 | 114.78421020507813 |
| `material_thermal_k12101` | `render_thermal_setup_with_override`；`modified_single_material_in_place`；先 60.5/434 → 后 k=121.0、cp=900.0 | 25.000000000 | 82.392105102539063 | 82.392105102539063 | 82.3921028466483 | 2.738e-08 | 57.39210510253906 |

- 实际温升比：`ΔT_override / ΔT_default = 57.39210510253906 / 114.78421020507813 = 0.500000000000`；
  理论比 `k_default / k_override = 60.5 / 121.0 = 0.5`；相对误差 `0.0`（双精度输出），
  `G4_material_thermal_benchmark.json` 中 11 项交叉检查全部通过。k 加倍（60.5→121.0）
  使 ΔT 减半，实测成立。
- 传输与求解：default `rc=0, timed_out=False, done=True, failed_marker=False`，
  driver duration 343.891 s（含约 5 min 租约等待；journal 15:52:07→DONE 63.6 s，
  setup 53.8 s，`target Update (solve/persist)` 0.0 s）；override `rc=0, timed_out=False,
  done=True, failed_marker=False`，driver duration 391.343 s（含约 5.5 min 租约等待；
  journal 15:59:42→DONE 69.8 s，setup 58.5 s，`target Update (solve/persist)` 0.1 s）。
- 通过检查数：default 16/16，override 28/28（含材料 before/after、刷新后回读、
  未改动 E/ν/ρ、温度解析误差、重开温度一致性）。
- 重新打开后的回读（`results_after_update.json`）：
  - default：两个 TemperatureResult `mt_default_Temperature` / `mt_default_ProbeFace`，
    `IsSolved=True`，max=139.78421020507813 °C、min=25 °C，与 setup 阶段相对差 <1e-6。
  - override：`materials` 列表内含 `Structural Steel`，`thermal_conductivity_values=[121.0]`、
    `thermal_conductivity_unit="W m^-1 K^-1"`、`specific_heat_values=[900.0]`、
    `specific_heat_unit="J kg^-1 K^-1"`、`density_kg_m3=7850.0`、
    `youngs_modulus_Pa=200000000000.0`、`poisson_ratio=0.3`；两个 TemperatureResult
    `mt_override_Temperature` / `mt_override_ProbeFace` 均 `IsSolved=True`，
    max=82.392105102539063 °C、min=25 °C；`target.Update()` 重开项目后材料新值仍持久化。

## 4. 单元测试

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -m pytest tests/unit/test_material_thermal_props.py -q
# 41 passed in 0.08s   （reports\G4_material_thermal_unit_tests.log）
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -m pytest tests/unit -q
# 692 passed, 2 warnings in 2.24s  （reports\G4_material_thermal_full_unit.log；
#   该总数为本次运行时点各 lane 合计，含其他 lane 并行新增测试）
```

离线交叉验证：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' reports\G4_material_thermal_verify.py
# checks 全 true；all_checks_passed=True；写入 reports\G4_material_thermal_benchmark.json
```

## 5. 证据文件索引

- 报告/汇总：
  - `reports\G4_material_thermal.md`（本文件）
  - `reports\G4_material_thermal_probe_result.json`、`reports\G4_material_thermal_probe_transport.json`
  - `reports\G4_material_thermal_probe_raw.json`
  - `reports\G4_material_thermal_default_result.json`、`reports\G4_material_thermal_default_transport.json`
  - `reports\G4_material_thermal_override_result.json`、`reports\G4_material_thermal_override_transport.json`
  - `reports\G4_material_thermal_benchmark.json`
  - 日志：`reports\G4_material_thermal_probe.log`、`...\G4_material_thermal_default.log`、
    `...\G4_material_thermal_default_summary.log`、`...\G4_material_thermal_override.log`、
    `...\G4_material_thermal_unit_tests.log`、`...\G4_material_thermal_full_unit.log`、
    `...\G4_material_thermal_verify.log`
- 原始 ANSYS 证据（各自含 `journal.wbjn`、`journal_log.txt`、`mech_setup.py`、
  `mech_readback.py`、`results.json`、原生 `proj\proj.wbpj` 等）：
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/material_thermal_probe01/`（原始 API 探针：
    `material_thermal_probe.json`、`probe_progress.txt`）
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/material_thermal_props_probe01/`
    （`material_thermal_state.json`、`results.json`、`mech_status.txt`）
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/material_thermal_default01/`
    （`results.json`、`results_after_update.json`、`mech_status.txt`）
  - `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/material_thermal_k12101/`
    （`material_thermal_state.json`、`results.json`、`results_after_update.json`、`mech_status.txt`）

## 6. 局限与未验证项

1. **仅支持全新项目中所有体共享的单一现有材料**（本夹具为默认 `Structural Steel`），
   原位修改，不创建/重命名材料，不使用 `Material.Duplicate()`（历史探针已见其别名串改问题）；
   多材料/指定牌号库导入不在本模块范围（可由 `materials_import.py` 另行处理，但该模块当前
   不生成热物性）。
2. **仅支持常量单点属性**（`MaterialPropertyDatas.Count=1` 且值变量 `GetAsDouble(1)` 越界）；
   温度相关表被显式拒绝，不做插值/截断。
3. **单位系统限定**：按实测默认 SI 活动单位校验 EDA 变量单位为
   `W m^-1 C^-1`/`J kg^-1 C^-1`（`GetAsDictionary` 为 `W m^-1 K^-1`/`J kg^-1 K^-1`）；
   其他单位制未做换算，遇到不支持单位会显式 FAIL。
4. **比热 cp 与 k 在同一次 override 运行中同时写入**（434→900），其写入与
   `Update` 重开后的回读均已验证；稳态导热温度场在物理上只受 k 控制，故本次未单独隔离
   验证 cp 的瞬态（热容）效应，瞬态热分析未测试。
5. 仅验证线性、各向同性、常物性稳态导热；未涉及辐射/接触热阻/非线性/多体。
   网格沿用 2 mm（1800 单元/9233 节点）固定网格，未另做网格收敛研究（属数值基准的
   其他门禁；本 lane 目标是 k 改写前后的同网格对照与解析核对）。
6. `default` 模式沿用现有 `mechanical_thermal.read_material_record`，该函数只登记 k，
   不含 cp 字段；因此 default 运行记录中 `cp_J_kgK` 为 null，默认 cp=434.0 的证据来自
   原始探针与模块探针的 before 回读。首次汇总 default 时驱动的解析代码误假设该字段存在而
   抛 `KeyError('specific_heat_J_kgK')`（发生在 ANSYS 真实求解完成之后，属驱动解析 bug，
   不是求解失败）；已修正驱动并用 `--parse-existing` 离线重解析同一已完成的
   `material_thermal_default01` 运行目录，未重跑、未改写原始运行证据。
7. 原始 API 探针（`material_thermal_probe01`）使用临时内联脚本而非最终模块；最终模块代码
   已分别由 `material_thermal_props_probe01`（仅物性）与 `material_thermal_k12101`
   （真实稳态热）两次独立真实运行验证。

## 7. 给 lead 的集成说明

- 未改 `src\cae_auto\ansys\__init__.py`。建议导出：
  `ThermalPropertyOverride`、`render_thermal_property_probe_script`、
  `render_thermal_setup_with_override`、`render_thermal_material_readback`、
  `predicted_conduction_delta_T_K`（均位于 `cae_auto.ansys.material_thermal_props`）。
- 调用形态：
  ```python
  from cae_auto.ansys.material_thermal_props import (
      ThermalPropertyOverride,
      render_thermal_setup_with_override,
      render_thermal_material_readback,
  )
  override = ThermalPropertyOverride(
      thermal_conductivity_W_mK=121.0,
      specific_heat_J_kgK=900.0,
      material_name="Structural Steel",  # 可选：断言唯一材料名
  )
  setup = render_thermal_setup_with_override(thermal_setup_config, override)
  readback = render_thermal_material_readback()
  # 仍通过 run_workbench_mechanical_batch(..., template="Steady-State Thermal",
  # mech_setup_script=setup, mech_readback_script=readback) 启动
  ```
  `results.json["material"]` 给出实际回读的 k/cp 与改写前后值，`thermal_overridden=true`；
  运行目录内 `material_thermal_state.json` 保存完整 before/after、变量名/类型/单位、
  `GetAsDouble` 前后值与全部检查。
- 后续若要按牌号自动赋热物性，可在 `materials_import.py` 的 MatML 中加入
  `Thermal Conductivity` / `Specific Heat` 属性并扩展 `LinearElasticMaterial`，再复用本模块
  的回读校验；本 lane 未修改该共享模块。
