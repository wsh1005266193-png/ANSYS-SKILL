# G4 契约驱动稳态热 resolver 与真实 case 基准（Lane I）

- 日期：2026-12-17（Asia/Shanghai）
- 环境：本机第三方整合 ANSYS 2025 R2（v252，`AWP_ROOT252`）；Workbench/Mechanical 真实求解；未使用或绕过直接 MAPDL 许可。
- 结论：**通过**。新增契约驱动稳态热 resolver，把 `case.yaml` 的 `thermal` / `supports` / `materials` / `selection_rules` 映射到已实测的 `MechanicalThermalSetup`，并经共享传输器 `cae_auto.ansys.run_workbench_mechanical_batch`（`SolverLease`，`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock`）完成 2 个真实稳态热闭环：
  1. **体发热 + 定温端面 + 其余面绝热**：10 W 均匀体发热 → `T_max = 82.3921051025 °C`，一维解析估算 `82.3921028476 °C`，相对误差 `2.737e-8`（绝对 `2.255e-6 K`）；28/28 项检查通过。
  2. **体发热 + 定温端面 + 四侧面对流 + 端面绝热**：同样 10 W 体发热，`h = 10 W/(m²·K)`、`T∞ = 25 °C` → `T_max = 71.6479873657 °C`，一维肋片解析估算 `71.6296859178 °C`，相对误差 `2.555e-4`（绝对 `+0.01830 K`，3D 角点效应在 1D 估算之外）；29/29 项检查通过。
- 真实数值全部来自运行目录中的 `results.json`（设置阶段求解结果）与 `results_after_update.json`（Workbench `Update` 重新打开模型后回读）；无任何伪造或补零。

## 1. 交付文件

| 路径 | 说明 |
|---|---|
| `src/cae_auto/planning/thermal_resolver.py` | 新增：契约到 `MechanicalThermalSetup` 的窄范围映射、选择审计、假设清单、1D 校核估算纯函数 |
| `tests/unit/test_thermal_resolver.py` | 新增：78 条单测（映射、单位换算、边界拒绝、材质策略、脚本桥接、解析估算） |
| `tests/integration/run_case_thermal_benchmark.py` | 新增：`case.yaml` → resolver → Mechanical 真实基准驱动与检查 |
| `cases/_benchmarks/thermal_case/case.yaml` | 新增夹具：体发热 + 定温面 + 绝热 |
| `cases/_benchmarks/thermal_case/case_convection.yaml` | 新增夹具：体发热 + 定温面 + 四侧面对流 |
| `cases/_benchmarks/thermal_case/input/beam_100x12x12.step` | 新增夹具几何（复制自 `rectangular_cantilever` 的真实 100×12×12 mm STEP，同文件同 SHA256） |
| `cases/_benchmarks/thermal_case/observed_inventory.json` | 新增夹具真实盘点（同几何的真实 Mechanical inventory：body 0，面 ID 24–29，`volume_raw=14399.99999976`） |
| `reports/G4_case_thermal*.md\|json\|log` | 本报告与真实运行摘要/审计/日志 |

**未修改任何共享文件**：`src/cae_auto/ansys/mechanical_thermal.py`、`tests/unit/test_mechanical_thermal.py`、`src/cae_auto/planning/static_resolver.py`、契约模型、传输器、`ansys/__init__.py`、`planning/__init__.py` 均保持原样（本轨道未做导出集成，见第 6 节）。

## 2. 契约映射规则（已实现范围）

入口：

```python
from cae_auto.planning.thermal_resolver import build_thermal_setup_from_case
resolved = build_thermal_setup_from_case(
    bundle.case,
    inventory,
    element_size_mm=2.0,
    result_prefix="thermal",
    allow_model_default_material=True,   # 使用导入模型默认材料的显式开关
)
setup = resolved.setup
```

窄范围且失败即停：

1. **仅热工况**：`case.thermal` 必须存在；`loads` / `gravity` / `bolts` / `random_vibration` / `shock` 任一非空即 `UnsupportedThermalScope`，不静默忽略（与 `static_resolver` 反向互斥）。
2. **热源**：只接受恰好 1 个 `thermal.sources` 条目，`power_W` 必须为有限正数；负功率/热沉、零功率、多热源叠加、多面独立热流均显式拒绝（契约本身已拒绝 0 与 NaN）。
   - `target: "body:..."`：用 `selection_rules` 的 body 规则解析，必须恰好命中 1 个体；`body_heat_power_W = power_W`，`body_volume_m3 = inventory.body.volume_raw × scale³`，其中 `scale = 1e-3`（`model.units: mm`）或 `1.0`（`m`）；`q''' = P / V` 由 `MechanicalThermalSetup.heat_generation_W_m3` 换算并写入 `Internal Heat Generation`，单位 `W m^-1 m^-1 m^-1`。`volume_raw` 缺失/非有限/非正立即 `MissingThermalInventoryData`，不猜体积。
   - `target: "face:..."`：用 face 规则解析，所有面必须位于同一活动体；映射为 `heat_flow_face_ids = 解析后的面 ID`、`heat_flow_W = power_W`（总热流 W，`DefineAs=ConstantOrHeatFlow`）。支持单个选择器解析出同体多面；跨体面显式拒绝。该面热流分支已离线单测映射与渲染，本轨道真实求解跑的是体发热分支（面热流真实求解见既有 `G4_thermal_face_result.json`）。
3. **定温边界**：契约没有独立定温字段，本 resolver 将必填的 `case.supports[*].target`（`type: fixed`）解析为固定温度面，温度取 `thermal.ambient_C`；也可用关键字 `fixed_temperature_C` 显式覆盖。`ambient_C` 与 `fixed_temperature_C` 都缺失即报错，不默认 25 °C。多个 support 解析到同一面时按面 ID 去重；固定面必须属于热源活动体。
4. **对流（可选）**：仅当 `thermal.convection_targets` 非空且 `thermal.convection_W_m2K` 给出时启用；要求 `thermal.ambient_C` 显式给出（同时作为对流环境温度与 supports 定温温度，除非另给 `fixed_temperature_C`）。只给 `convection_W_m2K` 而不给 `convection_targets` 时显式拒绝：`defaults.yaml` 的“全部外表面”默认规则尚未接入，不猜测。映射为 `convection_face_ids`、`ambient_C`、`film_coefficient_W_m2K`。
5. **绝热面自动推导**：活动体的全部 inventory 面 ID 减去定温面、热流面、对流面后，剩余面全部显式写入 `insulated_face_ids`（`PerfectlyInsulated`），与既有 G4 三个真实工况的边界写法一致；不依赖 Mechanical 未指定面的默认行为。面边界两两重叠（如定温面同时作为对流面/热流面）立即 `ThermalBoundaryConflict`。
6. **材料策略（关键诚实边界）**：`MechanicalThermalSetup` 只能读取模型默认热物性，不能写入热导率。因此：
   - `allow_model_default_material=False`（默认）一律拒绝，避免静默把其他牌号按默认钢材求解；
   - 即使 `allow_model_default_material=True`，只要 `materials[0].properties` 给了 `thermal_conductivity_W_mK` 或 `specific_heat_J_kgK` 就拒绝（不能应用的热物性覆盖不能假装生效）；只有 E/ν/ρ 等结构属性时允许通过，并在 assumptions 明示未应用；
   - 只支持 1 个 `materials` 条目且其 `target` 必须解析到同一活动体；
   - 真实热导率 `k` 在求解结果 `results.json → material.thermal_conductivity_W_mK` 中回读，并由基准脚本用于 1D 校核（本次 `k = 60.5 W/(m·K)`，`material.mode = model_default_unmodified`，`thermal_overridden = False`）。
7. **输出**：`ResolvedThermalCase(setup, active_body_ids, audits, body_volume_m3, assumptions)`；`to_dict()` 给出选择审计（选择器、模式、候选数、解析 ID、坐标/面积细节）与全部假设，直接落盘为 `G4_case_thermal*_resolution.json`。`setup.probe_face_ids` 当前固定为空（全局温度极值足以校核；不额外引入未验证探针组合）。

## 3. 真实运行结果

两个运行目录均为新鲜 ASCII 路径，均由 `run_workbench_mechanical_batch` 在共享 `SolverLease` 下启动，模板 `"Steady-State Thermal"`，`finalize_update=True`，2 mm 全局网格，未修改任何共享代码或绕过许可。

| 项目 | 工况 1：体发热 + 绝热 | 工况 2：体发热 + 四侧面对流 |
|---|---|---|
| case YAML | `cases/_benchmarks/thermal_case/case.yaml` | `cases/_benchmarks/thermal_case/case_convection.yaml` |
| case_id | `thermal_case_body` | `thermal_case_convection` |
| 运行 tag / 目录 | `lane_i_thermal_body_r01`（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/thermal_case/lane_i_thermal_body_r01`） | `lane_i_thermal_conv_r01`（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/thermal_case/lane_i_thermal_conv_r01`） |
| 体 / 面解析 | `body:beam → [0]`；`face:F_sink → [24]`（X 最小、面积 144 mm²，质心 0） | 同左；`face:F_sides → [26,27,28,29]` |
| 体发热输入 | P=10 W，V=1.439999999976e-05 m³（raw 14399.99999976 mm³），q'''=694444.4444560185 W/m³ | 同左 |
| 温度边界 | 面 24 定温 25 °C | 面 24 定温 25 °C |
| 对流边界 | 无（`CONVECTION_ENABLED=False`；`setup.ambient_C=None`） | 面 26–29：h=10 W/(m²·K)，T∞=25 °C |
| 绝热面（自动推导） | `[25,26,27,28,29]` | `[25]` |
| 材料回读 | `Structural Steel`，`k=60.5 W/(m·K)`，`model_default_unmodified`，`thermal_overridden=False` | 同左 |
| 网格（实测） | 1800 elements / 9233 nodes | 1800 elements / 9233 nodes |
| 求解器结果 T_min / T_max / T_avg | `25.0 °C` / `82.392105102539063 °C` / `63.121366526883513 °C` | `25.0 °C` / `71.647987365722656 °C` / `56.247788743570979 °C` |
| 一维校核估算 T_hot | `82.39210284760483 °C`（ΔT 理论 `57.3921028476 K`） | `71.62968591780722 °C`（ΔT 理论 `46.6296859178 K`） |
| 相对误差（T_max 对估算） | `2.7368e-08`（绝对 `+2.2549e-06 K`） | `2.5550e-04`（绝对 `+0.018301 K`） |
| ΔT 相对误差 | `3.9290e-08` | `3.9248e-04` |
| 传输结果 | `rc=0, timed_out=False, done=True, failed_marker=False`，`journal DONE in 61.3s`（整条批处理含等锁 501.953 s） | `rc=0, timed_out=False, done=True, failed_marker=False`，`journal DONE in 61.6s`（整条批处理含等锁 732.078 s） |
| 自动检查 | **28/28 全部 true** | **29/29 全部 true** |
| 结果/证据 JSON | `reports/G4_case_thermal_resolution.json`、`_transport.json`、`_result.json`、`_run.log` | `reports/G4_case_thermal_convection_resolution.json`、`_transport.json`、`_result.json`、`_run.log` |

原始证据在两个运行目录内均保留：`journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、`results.json`、`results_after_update.json`、`mech_status.txt=OK`、`DONE`、原生 `proj\proj.wbpj` 及 `proj\proj_files\`。

### 3.1 求解前载荷回读（脚本自检，来自真实 `results.json`）

- 两个工况：
  - `internal_heat_generation = [694444.44445601851 [W m^-1 m^-1 m^-1]]`，位置 `[30]`（`body_geo_id=30`，即体 0 的 GeoBody ID）；`body_volume_live = 1.4399999999760001E-05 [m m m]`，与 inventory `volume_raw × (1e-3)^3 = 1.439999999976e-05 m³` 一致（相对差 <1e-12）；`internal_heat_generation_unit = W m^-1 m^-1 m^-1`。
  - `temperature = [25 [C]]`，位置 `[24]`，`temperature_unit = C`。
  - `insulated_location_ids` 分别为 `[25,26,27,28,29]` 与 `[25]`，与 resolver 推导一致。
- 工况 2 额外回读：`convection_location_ids = [26,27,28,29]`，`film_coefficient = [10 [W m^-1 m^-1 C^-1]]`，`ambient_temperature = [25 [C]]`，`ambient_temperature_unit = C`。工况 1 的 `load_readback` 无对流键，`results.json` 中 `convection_face_ids=[]`、`ambient_C=null`、`film_coefficient_W_m2K=null`。

### 3.2 Workbench Update 重开后回读（`results_after_update.json`）

- 两个工况均为 `analysis_count=1`，仅 1 个 `TemperatureResult`（`thermal_Temperature`），`IsSolved=True`，`temperature_unit=C`。
- 工况 1：`maximum=82.392105102539063 [C]`、`minimum=25 [C]`、`average=63.121366526883513 [C]`；与设置阶段写出的 `results.json` 相对差 <1e-6（脚本检查通过）。
- 工况 2：`maximum=71.647987365722656 [C]`、`minimum=25 [C]`、`average=56.247788743570979 [C]`；与设置阶段数值一致。
- 两个运行目录均无遗留 `RunWB2/AnsysWBU/Mechanical` 进程；批处理正常释放共享租约。

## 4. 一维校核公式与显式假设

几何取自真实 `observed_inventory.json`：8 个顶点包围盒跨度 raw `[100, 12, 12]` mm，`L = 0.1 m`、`dy = dz = 0.012 m`、截面积 `dy·dz = 1.44e-4 m²`、`V = 1.439999999976e-05 m³`；棱柱一致性 `|V − (dy·dz)·L| / V = 1.67e-11 < 1e-6`。`A = V / L = 1.439999999976e-04 m²` 用于估算。

1. **体发热 + 绝热端面（工况 1）**：
   - 假设：沿 X 的等截面棱柱杆、均匀体发热 `q''' = P/V`、常物性各向同性 `k`、x=0 面定温 `T0`、其余面绝热、无辐射/接触热阻。
   - 解：`T(x) = T0 + q'''/(2k)(2Lx − x²)`，故 `T_max = T(0.1 m) = T0 + P L / (2 k A) = 25 + 10×0.1/(2×60.5×1.439999999976e-4) = 82.3921028476 °C`。
   - 实测 `82.3921051025 °C`，`rel_err = 2.737e-8`，`abs_err = 2.255e-6 K`。
2. **体发热 + 四侧面对流 + 端面绝热（工况 2）**：
   - 假设：1D 棱柱肋（截面平均）、矩形截面周长 `P_per = 2(dy+dz) = 0.048 m`、均匀体发热、x=0 定温 `T_base = T∞ = 25 °C`、x=L 端面绝热、侧面常 `h=10` 对流的 1D 近似；**不含** 3D 角点/端部效应。
   - 解：`m = sqrt(h P_per/(k A))`，`θ_p = q''' A/(h P_per) = P/(h P_per L)`，`θ_tip = θ_p + (θ_base − θ_p)/cosh(m L)`，`T_max,1D = T∞ + θ_tip = 71.6296859178 °C`。
   - 实测全局最大 `71.6479873657 °C`，`rel_err = 2.555e-4`，`abs_err = +0.01830 K`；通过容差为相对 `2e-3`（用于覆盖 3D 对流角点效应；工况 1 容差 `1e-4`）。实测全局最大值高于 1D 截面平均估算 0.018 K，与 G4 对流探针观察到的同类 3D 端部/角点效应方向一致；未把 3D 角点效应误称为 1D 解析精确一致。

## 5. 离线测试与真实基准命令

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
$py='G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe'

# 本轨道单测：78 passed
& $py -m pytest tests/unit/test_thermal_resolver.py -q
# 热适配器既有单测：41 passed
& $py -m pytest tests/unit/test_mechanical_thermal.py -q
# 本轨道 + 热适配器 + 契约/静态 resolver 联合：144 passed
& $py -m pytest tests/unit/test_thermal_resolver.py tests/unit/test_mechanical_thermal.py tests/unit/test_contract.py tests/unit/test_static_resolver.py -q

# 真实基准 1（体发热 + 定温 + 绝热）：exit 0，28/28 checks true
& $py tests/integration/run_case_thermal_benchmark.py lane_i_thermal_body_r01 --report-stem G4_case_thermal *> reports/G4_case_thermal_run.log
# 真实基准 2（体发热 + 定温 + 四侧面对流）：exit 0，29/29 checks true
& $py tests/integration/run_case_thermal_benchmark.py lane_i_thermal_conv_r01 --case cases/_benchmarks/thermal_case/case_convection.yaml --report-stem G4_case_thermal_convection *> reports/G4_case_thermal_convection_run.log
```

- 本轨道开始时的原始基线：`177 passed`（14:xx 基线快照，当时尚无其他轨道新增测试文件）。
- 整合期间并发其他轨道新增的 `tests/unit/test_thermal_structural.py` 等文件属于其他轨道，不在本轨道写范围；运行整个 `tests/unit` 时该轨道测试失败（其新模块尚未同步），与本轨道文件无关。本轨道 78 条单测、既有热适配器 41 条单测、以及契约/静态解析器合并 144 条均通过。

## 6. 局限与未验证项（必须随结果一同交付）

1. **材料热物性未覆盖**：适配器不写入 `k` / `cp` / 牌号库；两个真实工况均使用导入模型默认 `Structural Steel`（回读 `k=60.5 W/(m·K)`）。`case.materials.grade` 不参与物性计算；若真实模型默认材料不是目标材料，或用户给出 `thermal_conductivity_W_mK`/`specific_heat_J_kgK`，本 resolver 直接拒绝。对铝、铜等真实材料的稳态热可信结果尚需材料热物性写入/回读能力。
2. **无热-结构耦合**：本轨道只做稳态温度场，不把温度场传给 Static Structural，不计算热应力/热变形；热-结构顺序耦合由其他轨道单独处理，不能把本报告结果解读为耦合已实现。
3. **单热源、单活动体、单材料条目**：多体发热（不同体多热源）、同体多热源显式叠加尚未支持（当前恰好 1 个 source）；多材料/多体稳态热尚未验证；面热流只支持同一活动体上的一个总功率选择器，不支持多个不同面独立热流/热流密度分布。
4. **定温边界的契约语义**：契约没有独立 fixed temperature 字段，本层用必填 `supports` 的目标面并按 `thermal.ambient_C`（或显式 `fixed_temperature_C` 关键字）定温；这与静力 `supports` 语义不同，集成 DAG 时应显式记录该映射，不能把同一 `case.yaml` 同时交给静力/热 resolver 而不说明 `supports` 的双重含义。
5. **默认值未自动注入**：`config/defaults.yaml` 的 `ambient_C=25`、`natural_convection_W_m2K=10`、`all_external_free_surfaces` 未自动应用；本 resolver 要求用例显式给 `ambient_C` 与 `convection_targets`。未做默认 25 °C/h=10 的假设注入与敏感性分析；现有两个基准把 25 °C/h=10 写进用例本身。
6. **只支持 mm/m 模型单位且依赖 inventory 的 raw 数值是模型 CAD 单位**：`observed_inventory.json` 的 `active_units.Length` 实测为 `m` 但 raw 顶点/体积是 mm 数值（raw 体积 14399.99999976 是 mm³），因此必须用 `case.model.units`（而非 inventory.active_units）换算；本次通过真实 `body_volume_live` 回读交叉确认。若上游改变 inventory 的 raw 单位约定，需要同步复核。
7. **稳态线性常物性、无辐射/接触热阻/温度相关物性**：`MechanicalThermalSetup` 既有边界；不适用于有辐射、接触热阻、温度相关导热或瞬态场景。
8. **网格固定 2 mm，未做本轨道独立网格收敛研究**：两例均为 1800 单元/9233 节点（沿用既有 G4 验证尺寸）。工况 1 与该网格下的 1D 解吻合到 1e-8；工况 2 通过 2e-3 容差容纳 3D 角点效应；任意真实 CAD 仍需另做网格无关性。
9. **面热流分支未在本轨道再跑真求解**：`target: face:...` 的 resolver 映射已单测（含多面/跨体拒绝/对流组合），但本轨道两次真实运行都是 `body` 分支；面热流 + 定温的真求解证据仍是既有 G4 `thermal_smoke_face01`（直接配置 `MechanicalThermalSetup`，非经本契约 resolver）。集成验收时建议用本 runner 或等价契约用例补一次面热流真跑。
10. **未做负功率/热沉与热流方向验证**：当前只接受 `power_W > 0`，负功率显式拒绝。

## 7. 集成说明（给 lead）

- 本轨道按写范围未编辑 `src/cae_auto/planning/__init__.py` 与 `src/cae_auto/ansys/__init__.py`。集成时建议从 `cae_auto.planning` 导出：
  `build_thermal_setup_from_case`、`ResolvedThermalCase`、`ThermalMappingError`、`MissingThermalSpec`、`UnsupportedThermalScope`、`MissingThermalInventoryData`、`ThermalBoundaryConflict`，以及两个纯校核函数 `estimate_1d_uniform_body_generation_max_temperature_C`、`estimate_1d_prismatic_fin_with_generation_tip_temperature_C`。
- 调用方必须显式传 `allow_model_default_material=True` 才能用模型默认材料求解；如果未来实现材料热物性写入，应将该开关替换为实际牌号/属性映射，并在真实运行中回读验证。
- 真实运行命令与报告命名固定为 `--report-stem G4_case_thermal`（体发热绝热）或 `G4_case_thermal_convection`（体发热对流）；`tag` 必须 ASCII 且运行目录不得复用（`run_workbench_mechanical_batch` 会拒绝已存在目录）。
- 建议后续主线：材料热导率/比热写入与回读 → 多热源/多材料扩展 → 热-结构顺序耦合；本轨道已把“契约 → 选择审计 → 真实稳态热 → 1D 校核 → 重开回读 → 失败门禁”的稳态热链路打通，但不得据此宣称任意用户模型全自动可解或热-结构耦合已完成。
