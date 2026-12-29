# G2 静力载荷扩展原型：重力 / 压力 / 多力（LANE B）

- 日期：2026-12-17（Asia/Shanghai）
- 路线：`cae_auto.ansys.run_workbench_mechanical_batch`（共享 `SolverLease`，从未直接调用 RunWB2）→ Workbench 导入 STEP、共享 Geometry → Mechanical `Model.SendCommand`（IronPython 2.7）建模/求解 → Workbench `Update` 持久化 → 重新发送 readback 脚本回读。
- 结论：**通过（受控夹具原型，仅在活动单位制 m-N-Pa-kg 上实测）**。新增生成器支持真实 `AddEarthGravity` 重力、`AddPressure` 面压力与多个 `AddForce` 同时加载；重力支反力与 `m*g`、密度覆盖后的 `rho*V*g`、双力之和、压力 `P*A` 及三类载荷组合均在真实求解中对上。
- 未修改任何既有源码/契约/其他 lane 文件；全部为新增文件。

## 1. 新增文件

| 路径 | 内容 |
|---|---|
| `src/cae_auto/ansys/mechanical_static_loads.py` | 新生成器：`GravityLoad` / `ForceLoad` / `PressureLoad` / `MechanicalStaticLoadsSetup`；`render_mechanical_static_loads_setup()`；纯函数 `gravity_components_for_act` / `expected_gravity_body_force_N` / `sum_force_vectors_N` / `expected_support_reaction_N`。仅从既有 `mechanical_static` 复用 `SingleMaterialOverride`。 |
| `tests/unit/test_mechanical_static_loads.py` | 40 个离线单测：方向归一化、ACT 符号取反、多力/反力聚合、全部非法输入边界、生成脚本 ASCII/可编译/占位符替换/回归状态门。 |
| `reports/G2_static_loads_probe.py` | 真实 ACT API 只读探针驱动（`finalize_update=False`，不求解）；输出 `static_loads_probe.json` 到运行目录。 |
| `reports/G2_static_loads_run.py` | 真实求解验证驱动，场景 `gravity_steel` / `gravity_al` / `multi_force` / `pressure` / `combined`；写 `reports/G2_static_loads_<tag>_transport.json` 与 `reports/G2_static_loads_<tag>_summary.json`。 |
| `reports/G2_static_loads_g01..g05_{transport,summary}.json` | 5 次真实求解的传输记录、配置、原始结果与检查结果。 |

真实运行目录（均新建、互不复用）：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/static_loads_p01`（探针）、`static_loads_g01`、`static_loads_g02`、`static_loads_g03`、`static_loads_g04`、`static_loads_g05`。每个目录保留 `journal.wbjn`、`mech_setup.py`、`mech_readback.py`、`journal_log.txt`、`results.json`、`results_after_update.json`、`mech_status.txt`、`DONE` 与原生工程 `proj\proj.wbpj`。

## 2. 真实 ACT 探针（p01，setup-only）

命令：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 reports\G2_static_loads_probe.py p01
```

结果：`rc=0 timed_out=False done=True failed=False duration_s=67.797`，`Mechanical setup status=OK`，`journal DONE`。活动单位：`Length=m, Force=N, Stress=Pa, Mass=kg, Acceleration=m sec^-1 sec^-1`。原始 JSON：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/static_loads_p01/static_loads_probe.json`。

探针确认的 v252 事实：

1. `analysis.AddEarthGravity()` 存在并可用，返回 `Ansys.ACT.Automation.Mechanical.BoundaryConditions.EarthGravity`；`analysis.AddAcceleration()` 也存在（未用于本原型）。
2. 新建 EarthGravity 默认：`Name="Standard Earth Gravity"`、`Direction="NegativeZAxis"`、`LoadVectorAssignment="LoadVectorAssignment_ProgramControlled"`、`Suppressed=False`；可见属性 `GetPropertyValue("ZComponent") == "[-9.80665 [m sec^-1 sec^-1]]"`，坐标系为全局。
3. **关键符号事实**：EarthGravity 的原始字段 `XComponent.Output.DiscreteValues` 等读回值与物理重力向量相反。默认 `Direction=NegativeZAxis` 时原始字段为 `ZComponent = +9.80665`，而可见属性 `ZComponent = -9.80665`。把 `Direction` 设为 `PositiveYAxis` 后，原始字段 `YComponent` 变为 `-9.80665`（可见值 +9.80665，方向 +Y）。
4. 原始字段可通过 `variable.DefinitionType = VariableDefinitionType.Discrete` + `variable.DiscreteValues = [Quantity(value, "m/s^2")]` 写入；写入 3 个分量后 `Direction` 自动派生为与物理方向一致的枚举（如物理 -Y → `NegativeYAxis`；物理 -Z → `NegativeZAxis`）。`LoadVectorAssignment` 保持 `ProgramControlled`，不影响按分量生效（g01/g02 求解证实）。
5. `analysis.AddPressure()` 可无参创建 `Pressure`；默认 `AppliedBy="SurfaceEffect"`、`DefineBy="NormalToOrTangential"`、`LoadedArea="Deformed"`、`Magnitude=[0 [Pa]]`（`Field`）；`Location.Ids=[362]` 可设；`pressure.Magnitude = Quantity(20000.0, "Pa")` 可设，读回 `[20000 [Pa]]`。
6. `analysis.AddForce()` 可重复创建多个 Force 对象（g03 回读子对象 `child_Force`、`child_Force_2`）；既有 `LoadDefineBy.Components` + 三分量字段写入方式继续有效。

因此 `GravityLoad.direction` 采用**物理重力拉拽方向**（与方案 `gravity.direction: [0,0,-1]` 语义一致），写 ACT 字段时取负：`gravity_components_for_act()` 返回 `-a_vector`；生成脚本把 `GRAVITY_ACCEL_VECTOR_M_S2`（物理向量）再取负写入原始字段，并把原始字段读回与 `GetPropertyValue` 可见值读回同时写入 `results.json` 的 `gravity` 记录，便于审计。

## 3. 真实求解结果（5 次，全部经共享 runner）

夹具：`cases/_benchmarks/cantilever_static/input/Cantilever.stp`；活动体 `1`（`Base|Cantilever`），抑制体 `0`；固定面 `368`（X 最小端）；网格 `ElementSize=2.0 mm`。g01/g03/g04/g05 使用模型默认材料（`Structural Steel`，`material_mode=model_default_unmodified`）；g02 用既有 `SingleMaterialOverride("AL-LIKE-E70", 70e9, 0.33, 2700)` 就地覆盖。

命令（每次分别执行；`<scenario> <tag>` 见下）：

```powershell
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 reports\G2_static_loads_run.py gravity_steel g01
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 reports\G2_static_loads_run.py gravity_al    g02
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 reports\G2_static_loads_run.py multi_force   g03
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 reports\G2_static_loads_run.py pressure      g04
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 reports\G2_static_loads_run.py combined      g05
```

### 3.1 汇总

| tag / 场景 | run_dir | rc / DONE / status | 墙钟时长 | 施加的载荷 | 预期支反力 (N) | 实测支反力 (N) | 支反力相对误差 | 最大总变形 (m) | 最大等效应力 (Pa) | 检查 |
|---|---|---|---|---|---|---|---|---|---|---|
| g01 gravity_steel | `...\probes\static_loads_g01` | 0 / True / OK | 168.922 s | 重力物理向量 `(0,-9.80665,0)` m/s²，钢 | `(0, +0.325249805512, 0)` | `(-1.35e-9, +0.325249822380, +2.00e-9)`；Total `0.325249822380` | `5.186e-8` | `1.2798777389152165e-07` | `156603.955153` | 12/12 |
| g02 gravity_al | `...\probes\static_loads_g02` | 0 / True / OK | 1086.297 s（含等锁） | 重力物理向量 `(0,0,-9.80665)` m/s²，`AL-LIKE-E70` ρ=2700 | `(0, 0, +0.111869359875)` | `(-1.94e-9, -2.62e-9, +0.111869364959)`；Total `0.111869364959` | `4.544e-8` | `6.54223044888437e-07` | `112005.515095` | 13/13 |
| g03 multi_force | `...\probes\static_loads_g03` | 0 / True / OK | 89.140 s | Force#1 面362 `+Y 40 N`；Force#2 面362 `+Y 60 N` | `(0, -100, 0)` | `(1.43e-6, -100.000000499, 1.04e-6)`；Total `100.000000499` | `4.991e-9` | `8.967043813914136e-05` | `89603626.288719` | 12/12 |
| g04 pressure | `...\probes\static_loads_g04` | 0 / True / OK | 152.047 s（含等锁） | Pressure 面361 `20000 Pa`（面积 `500 mm²`，法向 +Z → 压力推 -Z） | `(0, 0, +10.0)` | `(4.25e-8, -4.04e-9, +9.999999839167)`；Total `9.999999839167` | `1.608e-8` | `1.83313427607286e-05` | `9398289.288760` | 10/10 |
| g05 combined | `...\probes\static_loads_g05` | 0 / True / OK | 104.938 s | 重力 -Y 钢 + Force 40 N + Force 60 N + Pressure 20000 Pa（-Z 10 N） | `(0, -99.674750194488, +10.0)`；模 `100.175125786463` | `(8.80e-7, -99.674753192435, +10.000002577417)`；Total `100.175129026725` | y `3.008e-8`；z `2.577e-7`；Total `3.235e-8` | `9.25206439764284e-05` | `95671233.860732` | 11/11 |

5 次运行均：`timed_out=False`、`failed=False`、`Mechanical setup status=OK`、journal 写 `DONE`；`results_after_update.json` 含 `value_TotalDeformation`、`value_EquivalentStress`、支反力回读，并确认载荷对象已持久化在重开的工程中。

### 3.2 分项证据

**g01 — 重力只载（钢，物理 -Y，g=9.80665 m/s²）**

- 体质量现场回读：`0.033166249994815732 [kg]`（与 `observed_inventory.json` 的 `0.033166249994815732 kg` 一致）。理论重力 `m*g = 0.32524980551165966 N`。
- `results.json` 的 `gravity` 记录：`act_constructor="AddEarthGravity"`、`requested_acceleration_vector_m_s2=[0.0,-9.80665,0.0]`、`stored_field_outputs=[-0.0, 9.80665, -0.0]`；原始字段读回 `YComponent="9.80665 [m sec^-1 sec^-1]"`；可见属性读回 `YComponent="[-9.80665 [m sec^-1 sec^-1]]"`；`Direction="NegativeYAxis"`、`LoadVectorAssignment="LoadVectorAssignment_ProgramControlled"`。
- 实测固定面支反力：`reaction_y=+0.3252498223801721 N`（相对 `m*g` 误差 `5.186e-8`），`reaction_x=-1.348e-9 N`、`reaction_z=+2.002e-9 N`，`reaction_total=0.3252498223801721 N`。
- 物理结论：把 `+9.80665` 写入 `YComponent.Output.DiscreteValues` 时，重力实际拉向 **-Y**，支反力为 **+Y**（与 +Y 100 N 外力得到 `reaction_y=-100 N` 的既有符号约定一致）。这同时证实了原始 Field 输出与物理向量反号。
- 非零结果存在且有限：`max_total_deformation=1.2798777389152165e-07 m`，`max_equivalent_stress=156603.955153156 Pa`，`deformation_min=0`，`stress_min=11.5045 Pa`。

**g02 — 重力只载 + 密度覆盖（`AL-LIKE-E70`，ρ=2700 kg/m³，物理 -Z）**

- 材料记录：`material_mode="modified_single_material_in_place"`，读回 `E=70000000000 Pa`、`ν=0.33`、`ρ=2700 kg/m³`，`requested_label="AL-LIKE-E70"`（Workbench 原材料名仍为 `Structural Steel`）。
- 质量回读：`0.011407499998216877 [kg]`（=`4225 mm³ × 2700 kg/m³ = 0.0114075 kg`），证明确实按新密度计算体质量。
- 预期支反力：`ρ·V·g = 0.0114075 × 9.80665 = 0.111869359875 N`（+Z，因为重力物理方向 -Z）。
- 实测：`reaction_z=+0.11186936495881081 N`（相对误差 `4.544e-8`）；`reaction_x=-1.94e-9 N`、`reaction_y=-2.62e-9 N`；Total `0.11186936495881086 N`。`Direction="NegativeZAxis"`，原始字段 `ZComponent="9.80665 [m sec^-1 sec^-1]"`，可见属性 `ZComponent="[-9.80665 [m sec^-1 sec^-1]]"`。
- 结果：`max_total_deformation=6.54223044888437e-07 m`，`max_equivalent_stress=112005.51509513873 Pa`。
- 证明：重力体积力使用被覆盖后的密度；也验证了 -Z 方向与默认方向写法。

**g03 — 两个 Force 对象（面 362，+Y 40 N 与 +Y 60 N）**

- `results.json`：`force_load_count=2`，两条记录分别为 `requested_vector_N=[0.0,40.0,0.0]`、`[0.0,60.0,0.0]`，`define_by="Components"`，字段回读 `YComponent="40 [N]"`、`"60 [N]"`；`results_after_update.json` 可见 `child_Force` 与 `child_Force_2`。
- 实测支反力：`reaction_y=-100.00000049908624 N`（相对 100 N 误差 `4.991e-9`），`reaction_total=100.00000049908627 N`，`reaction_x=+1.425e-6 N`、`reaction_z=+1.045e-6 N`。
- 与既有单力钢基线（`G2_static_benchmark.md` r02/r04：`max_total_deformation=8.96704381391e-05 m`、`max_equiv_stress=89603626.8818 Pa`）比较：
  - 变形 `8.967043813914136e-05 m`，相对误差 `4.611e-13`；
  - 应力 `89603626.28871875 Pa`，相对误差 `6.619e-9`。
- 证明多个 Force 对象可并存并线性叠加，且与单 100 N 结果一致。

**g04 — 单个 Pressure（顶面 361，20000 Pa）**

- 面 361 来自盘点：面积 `500 mm² = 5.0e-4 m²`，质心 `[-25, -5, 12.5]`（+Z 顶面）。理论法向合力 `P·A = 20000 × 5e-4 = 10.0 N`，压力推 -Z、支反力 +Z。
- `results.json` 的 `pressure_loads[0]`：`act_constructor="AddPressure"`、`face_ids=[361]`、`requested_magnitude_Pa=20000.0`、`field_output_readback.Magnitude=["20000 [Pa]"]`、`visible_magnitude_readback="[20000 [Pa]]"`、`AppliedBy="SurfaceEffect"`、`DefineBy="NormalToOrTangential"`、`LoadedArea="Deformed"`；`pressure_load_count=1`；回读含 `child_Pressure`。
- 实测支反力：`reaction_z=+9.999999839167137 N`（相对 10 N 误差 `1.608e-8`），`reaction_total=9.999999839167137 N`，`reaction_x=+4.247e-8 N`、`reaction_y=-4.042e-9 N`。
- 结果：`max_total_deformation=1.83313427607286e-05 m`，`max_equivalent_stress=9398289.288759744 Pa`。
- 证明法向压力已真实施加到指定面，方向与向内法向一致（向外法向的反向），大小等于 `P·A`。

**g05 — 重力 + 两力 + 压力同时作用（综合）**

- 载荷：重力物理 `(0,-9.80665,0)`（钢，`m*g=0.325249805512 N` 向 -Y）→ 支反力 +Y `+0.325249805512 N`；两力 +Y 合计 100 N → 支反力 -Y `-100 N`；压力 +Z 支反力 `+10 N`。
- 预期支反力：`(0, -99.67475019448834, +10.0)` N，模 `100.17512578646284 N`。
- 实测：`reaction_x=+8.7955e-7 N`、`reaction_y=-99.67475319243461 N`、`reaction_z=+10.000002577416549 N`，`reaction_total=100.17512902672544 N`；相对误差 y `3.008e-8`、z `2.577e-7`、Total `3.235e-8`。
- `results_after_update.json` 同时含 `child_EarthGravity`、`child_Force`、`child_Force_2`、`child_Pressure`、`child_FixedSupport`、`child_Solution`。
- 结果：`max_total_deformation=9.25206439764284e-05 m`，`max_equivalent_stress=95671233.86073157 Pa`。

## 4. 离线测试

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
$py='G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe'
& $py -X utf8 -m pytest tests/unit/test_mechanical_static_loads.py -q
# 40 passed in 0.10s
& $py -X utf8 -m pytest tests/unit -q
# 131 passed in 0.47s
```

新单测覆盖：方向归一化（含非单位向量 3-4-5）、物理向量→ACT 取反、`m*g` 与支反力符号、多力向量和与组合反力、Gravity/Force/Pressure/Setup 全部非法边界（空/负/重复/非有限/零向量/零压力/坏前缀/缺载荷/非法材料/误传 bool）、仅重力/仅多力+压力/全组合脚本生成（ASCII、`compile()`、占位符仅剩 `@ROUND_DIR@`、载荷与材料数值嵌入、状态门回归）。

## 5. 局限与未验证项

- **单材料限制延续**：复用既有就地 `SingleMaterialOverride`，只支持全部体共享同一既有材料；多材料分配仍未实现。
- **约束/分析单一**：仅一个 FixedSupport（面 ID 列表）、一个线性静力分析、全局网格尺寸；无远程位移、无摩擦支撑、无接触/螺栓/热/模态/非线性。
- **重力范围**：全局坐标系下的均匀 EarthGravity，按分量施加；未验证自定义局部坐标系、RotationalVelocity/Acceleration、仅对部分体作用（当前 EarthGravity 为 All Bodies；活动体范围由抑制其他体实现）。
- **压力范围**：仅正向法向压力（`magnitude_Pa > 0`，NormalToOrTangential，LoadedArea 保持默认 Deformed），未支持负压/方向压力/流体静压/变载荷；多压力对象生成器支持但实测只做了 1 个压力对象。
- **数值验证性质**：支反力平衡是与网格无关的全局平衡检查；g03 是既有单力基线的重复对照。夹具几何不是等截面直梁（66 面），本轮**不声称**重力/压力下的闭式梁挠度解析验证，也未做重力/压力网格收敛研究。
- **环境**：本机第三方整合 ANSYS 2025 R2 v252；Mechanical 求解许可本轮可用（5 次真实求解成功）；未修改/绕过许可；直接 MAPDL 许可阻塞与本 lane 无关。g02 墙钟 1086 s 主要是在等待共享租约，实际 Mechanical journal 完成 71.9 s。
- 检查结束时唯一在跑的 `RunWB2.exe`（PID 30324，15:12:20 启动）命令行属于另一 lane 的 `thermal_smoke_conv01`；本 lane 的 6 个运行目录均已完成、无遗留进程。

## 6. 给 lead 的集成建议

1. 解析层将 `case.yaml` 的 `gravity: {direction, acceleration_m_s2}` 映射为 `GravityLoad(acceleration_m_s2=..., direction=tuple(direction))`；`loads` 中 `type: force` → `ForceLoad(face_ids=解析后的面 ID 元组, vector_N=tuple(vector_N))`；`type: pressure` → `PressureLoad(face_ids=..., magnitude_Pa=value_Pa)`；与既有 `fixed_face_ids`、`active_body_indices`、`element_size_mm`、`material` 组装为 `MechanicalStaticLoadsSetup`，再 `render_mechanical_static_loads_setup()` 交给共享 runner（配现有 `mechanical_readback.py`）。
2. 结果验证可用模块纯函数：`sum_force_vectors_N(forces)` + `expected_gravity_body_force_N(mass_kg, gravity)` + `expected_support_reaction_N(...)` 得到预期支反力向量，与 `results.json` 的 `reaction_x/y/z/total` 比较；压力的 `pressure_resultant_N` 需由盘点面面积与内法向自行计算（本模块不猜面法向）。
3. 重读 `results.json` 时注意新 schema 字段：`generator="mechanical_static_loads"`、`gravity_enabled`/`gravity`（含 `requested_acceleration_vector_m_s2`、`stored_field_outputs`、`field_output_readback`、`visible_property_readback`、`Direction`）、`force_load_count`/`force_loads`、`pressure_load_count`/`pressure_loads`、`active_body_masses`、`material_mode`/`material`；求解值字段名与既有生成器一致（`max_total_deformation`、`max_equivalent_stress`、`reaction_*` 等）。
4. 集成后先回归本报告 g01/g03/g04 三个对照，再扩展 resolver 支持 `gravity`/`pressure` 类型与多 force 列表（当前 `static_resolver` 对非 force 载荷仍显式拒绝，需由 lead 按其写范围改造）。
5. 若要继续提升物理覆盖：优先做 (a) 压力/重力网格收敛，(b) 等截面梁解析基准校核挠度，(c) 多压力对象与自定义坐标系方向实测，(d) 多材料独立副本机制。
