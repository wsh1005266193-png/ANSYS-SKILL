# G2 契约驱动多材料静力解析器 + 真实端到端基准（Lane H）

- 日期：2026-12-17（Asia/Shanghai）
- 环境：本机第三方整合 ANSYS 2025 R2（v252）；所有真实 ANSYS 启动均经 `cae_auto.ansys.run_workbench_mechanical_batch` → `SolverLease`（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock`），未直接调用 RunWB2，未改许可。
- 结论：**通过**。新增契约驱动解析器 `multimaterial_resolver.py` 把 `two_bar_multimaterial/case.yaml`（2 个显式 E/ν/ρ 材料、各目标为 `selection_rules` 映射的体选择器、单个 force、单个 fixed）经真实盘点 inventory 解析为 `MultiMaterialStaticSetup`（名称 `CAE_AL_E70`/`CAE_MG_E45`，体 0→AL、体 1→MG，固定面 26、加载面 54）；新夹具 STEP 经 gmsh OCC 重新生成、真实盘点与真实求解；最大总变形 `1.899148044168315e-05 m`，相对 1D 串联解析 `1.90476190484e-05 m` 偏 `-0.2947%`，位于全 AL / 全 MG 对照之间；材料按体独立赋值、重开回读、支反力平衡和 74/74 证据检查全部通过。数值与既有 r02 证据逐值一致（相对差 0.0）。
- 写入范围：只新增本 lane 指定文件；未修改 `static_resolver.py`、`materials_import.py`、contract、runner、`planning/__init__.py` 或其他 lane 文件。

## 1. 新增文件与证据位置

| 路径 | 内容 |
|---|---|
| `src/cae_auto/planning/multimaterial_resolver.py` | 新多材料解析器：`build_multimaterial_static_setup_from_case(case, inventory, *, element_size_mm, result_prefix="multi_material_static") -> ResolvedMultiMaterialStaticCase`；纯函数 `derive_material_name(s)`；专用异常 `MultiMaterialMappingError` 及其子类。 |
| `tests/unit/test_multimaterial_resolver.py` | 59 个离线单测（合成 inventory）：正常映射（body_ids/body_name/face_ids/extreme_centroid、多体覆盖、未覆盖体抑制）、重名/保留名/非 ASCII/超长/重复牌号派生、grade-only、可选属性、非法 E/ν/ρ、单材料、gravity/thermal/bolts/random/shock、载荷/支撑形状、缺失规则、未知选择器、重叠材料赋值、边界条件落在未激活体、脚本 ASCII/可编译/载荷映射、参数校验。 |
| `tests/integration/run_case_multimaterial_benchmark.py` | 端到端驱动：`inventory <tag>` / `solve <tag> --inventory-dir DIR` / `verify <tag> --inventory-dir DIR --solve-dir DIR` / `run <tag>`；从 `case.yaml` 经 `load_case_file` → 新 resolver → `render_multi_material_static_setup` / `render_multi_material_readback` → runner 真求解 → 原始证据审计；所有运行目录新建不复用。 |
| `cases/_benchmarks/two_bar_multimaterial/generate_geometry.py` | gmsh OCC 生成两段 10×10 mm 方杆串联夹具：Bar A x∈[0,40] mm、Bar B x∈[40,100] mm，共形界面 x=40 mm。 |
| `cases/_benchmarks/two_bar_multimaterial/input/two_bar_multimaterial.step` | 新生成 STEP 夹具（32581 bytes，2 体，体积 4000/6000 mm³）。 |
| `cases/_benchmarks/two_bar_multimaterial/case.yaml` | 新契约输入：材料 `body:bar_al`（grade `CAE_AL_E70`，E=70 GPa、ν=0.33、ρ=2700）与 `body:bar_mg`（`CAE_MG_E45`，E=45 GPa、ν=0.35、ρ=1800）；`loads` 单个 force `face:bar_mg_tip` +X 1000 N；`supports` 单个 fixed `face:bar_al_root`；`selection_rules` 用 `body_ids [0]/[1]` 与 `body_extreme_centroid` 面规则。 |
| `cases/_benchmarks/two_bar_multimaterial/observed_inventory.json` | 真实盘点原始输出快照（由 h01 inventory 复制）。 |
| `reports/G2_case_multimaterial_inventory_transport_h01.json` | h01 盘点 runner 传输记录。 |
| `reports/G2_case_multimaterial_transport_h01.json` | h01 求解 runner 传输记录。 |
| `reports/G2_case_multimaterial_result_h01.json` | h01 完整审计结果：resolver 映射、解析输入、实测数值、回读、74 项检查。 |
| `reports/G2_case_multimaterial_inventory_h01.log` | h01 盘点命令输出日志。 |
| `reports/G2_case_multimaterial_run_h01.log` | h01 求解命令输出日志。 |
| `reports/G2_case_multimaterial_verify_h01.log` | h01 离线 `verify` 重新审计输出。 |
| `reports/G2_case_multimaterial_unit_tests.log` | 新单测 59 passed 输出。 |

原始证据目录（新建）：
- 盘点：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/h_multimaterial_h01_inv`（`inventory.json`、`journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_status.txt=OK`、`DONE`、`proj\` 等）。
- 求解：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/h_multimaterial_h01_solve`（`mech_setup.py`、`mech_readback.py`、`materials_library.xml`、`materials_state.json`、`results.json`、`results_after_update.json`、`journal.wbjn`、`journal_log.txt`、`mech_status.txt=OK`、`DONE`、`proj\` 等）。

## 2. 解析器行为与名称规则

`build_multimaterial_static_setup_from_case(case, inventory, *, element_size_mm, result_prefix="multi_material_static")`：

1. **范围门禁（全部显式失败，不静默忽略）**
   - 非单力/固定范围：`case.loads` 必须恰为 1 个 `force`，`case.supports` 必须恰为 1 个 fixed，否则 `UnsupportedStaticScope`；
   - `materials` 必须 ≥2 条，否则 `UnsupportedStaticScope`（单材料继续由既有 `static_resolver` 处理）；
   - `thermal / gravity / bolts / random_vibration / shock` 任一存在即 `UnsupportedStaticScope`；
   - 每条材料 `properties is None`（仅牌号）→ `MissingExplicitMaterialProperties`（不使用默认钢或牌号猜测）；
   - 可选字段 `thermal_conductivity_W_mK / specific_heat_J_kgK / yield_strength_Pa / ultimate_strength_Pa` 任一非空 → `UnsupportedMaterialProperties`（只支持常物性各向同性线弹性 E/ν/ρ，不能静默丢弃其他物理字段）；
   - 缺 E/ν/ρ、非有限/非数值/布尔、E≤0、ν∉(-1,0.5)、ρ≤0 → `InvalidMaterialPropertyValue`（解析器独立校验）；
   - `element_size_mm` 与 ASCII `result_prefix` 经显式校验与 `MultiMaterialStaticSetup.validate()` 双重门禁。
2. **材料命名（确定性、ASCII-safe、唯一、非保留）**
   - 有牌号：清洗到 `LinearElasticMaterial` 允许的 ASCII 字符集 `[A-Za-z0-9_. -]`（非法/非 ASCII 字符替换并折叠，首尾去 ` _.-`，截断至 64 字符），合法牌号原样保留（本夹具即 `CAE_AL_E70` / `CAE_MG_E45`）；
   - 无牌号或牌号清洗后为空：回退 `<case_id>_mat<ordinal>`（超长按 64 截断）；
   - 保留名（当前 `Structural Steel`，大小写不敏感）加 `<case_id>_` 前缀；
   - 与已用名称大小写不敏感冲突：追加 `_mat<ordinal>`（若仍冲突再追加 `_<n>`），截断并保持 64 字符内；
   - 最终每个名称均通过 `LinearElasticMaterial.validate()` 与 `MultiMaterialStaticSetup.validate()`；失败抛 `MaterialNameError`；
   - 名称→选择器→体映射保留在 `setup.materials`（按 case 材料顺序）、`setup.body_materials`（按体索引排序）、`material_names_by_selector` 与 `audits`；`to_dict()` 可 JSON 序列化。
3. **选择与冲突**
   - 体选择器复用 `static_resolver.resolve_body_selector`（`body_ids` / `body_name`），面选择器复用 `resolve_face_selector`（`face_ids` / `body_extreme_centroid`）；缺规则 `MissingSelectionRule`、不存在/无候选 `SelectionResolutionError`（均为 `StaticMappingError` 子类）；
   - 两个材料条目解析到同一体（包括同一选择器复用或不同选择器重叠）→ `BodyMaterialConflictError`，不做“后者覆盖”；
   - 所有材料目标体的并集为 `active_body_indices`（按索引排序）；未覆盖的 inventory 体保持非活动，由生成脚本抑制；每条活动体恰有一个材料；
   - 固定面与力加载面必须落在活动体上（否则 `SelectionResolutionError`，防止边界条件落在被抑制体上）。

## 3. 真实盘点 h01（新夹具）

命令：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  'G:\杂活儿\CAE-AUTO\tests\integration\run_case_multimaterial_benchmark.py' inventory h01
```

实际输出（`reports/G2_case_multimaterial_inventory_h01.log`）：

```text
inventory: rc=0 done=True failed=False timed_out=False duration_s=487.516
inventory: run_dir=G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/h_multimaterial_h01_inv transport=...\reports\G2_case_multimaterial_inventory_transport_h01.json
inventory copied to fixture: ...\cases\_benchmarks\two_bar_multimaterial\observed_inventory.json
  body 0: name='Open CASCADE STEP translator 7.8 1.1|Solid' volume_raw=3999.9999998333333 x=[0.0000,40.0000] faces=6
  body 1: name='Open CASCADE STEP translator 7.8 1.2|Solid' volume_raw=5999.999998666666 x=[40.0000,100.0000] faces=6
```

- journal：`Mechanical setup status=OK`、`setup completed in 41.4s`、`journal DONE in 42.5s`；`duration_s=487.516` 包含共享 `SolverLease` 排队等待（其他 lane 先用锁），实际 journal 42.5 s。
- 真实盘点关键面（原始 inventory）：
  - body 0：面 26 面积 100.0、质心 `[0,5,5]`（x=0 固定端）；面 27 面积 100.0、质心 `[40,5,5]`（界面）；侧面质心 x=20、面积 400。
  - body 1：面 53 面积 100.0、质心 `[40,5,5]`（界面）；面 54 面积 100.0、质心 `[100,5,5]`（x=100 加载端）；侧面质心 x=70、面积 600。
  - active units：Length=m、Force=N、Stress=Pa；raw 数值需按 CAD 单位 mm 解释（`observed_inventory.json` 自带 `raw_coordinate_note`）。

## 4. 离线契约解析结果（真实 inventory）

`case.yaml` 经 `load_case_file` 通过 Pydantic 契约校验后由新 resolver 解析，输出：

```text
materials [('CAE_AL_E70', 70000000000.0, 0.33, 2700.0), ('CAE_MG_E45', 45000000000.0, 0.35, 1800.0)]
body_materials ((0, 'CAE_AL_E70'), (1, 'CAE_MG_E45'))
active (0, 1) fixed (26,) force (54,)
names_by_selector (('body:bar_al', 'CAE_AL_E70'), ('body:bar_mg', 'CAE_MG_E45'))
audit face:bar_al_root (26,) extreme_raw=0.0 ; face:bar_mg_tip (54,) extreme_raw=100.0
```

- 生成脚本为纯 ASCII、可编译；`BODY_MATERIALS = [[0, "CAE_AL_E70"], [1, "CAE_MG_E45"]]`、`ACTIVE_BODY_INDICES = [0, 1]`、`FIXED_FACE_IDS = [26]`、`FORCE_FACE_IDS = [54]`、`FORCE_VECTOR_N = [1000.0, 0.0, 0.0]`、`ELEMENT_SIZE_MM = 2.5`、`RESULT_PREFIX = "case_two_bar_multimaterial"`。
- 解析阶段几何自检 16/16 通过：体积/长度求截面 `99.9999999958 mm²`（名义 100）、两段共形连续、面积一致、固定面在 root min-x、加载面在 tip max-x、root 杆为 `CAE_AL_E70`、tip 杆为 `CAE_MG_E45` 等。

## 5. 真实端到端求解 h01

命令：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  'G:\杂活儿\CAE-AUTO\tests\integration\run_case_multimaterial_benchmark.py' solve h01 `
  --inventory-dir 'G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/h_multimaterial_h01_inv'
```

实际输出（`reports/G2_case_multimaterial_run_h01.log`）：

```text
solve: rc=0 done=True failed=False timed_out=False duration_s=540.016
solve: run_dir=G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/h_multimaterial_h01_solve
[OK] target Update for geometry import completed
[..] sending Mechanical setup script, chars=24297
Mechanical setup status=OK
[OK] setup completed in 52.6s
[OK] model.Exit after setup
[OK] target Update (solve/persist) completed in 0.0s
[..] readback script sent, chars=2777
[OK] readback sent and model exited
----- journal DONE in 62.4s -----
max_total_deformation_m=1.89914804417e-05 series_1d_elongation_m=1.90476190484e-05 rel_diff=-2.9473e-03
uniform_controls_m=CAE_AL_E70:1.42857142863e-05, CAE_MG_E45:2.22222222231e-05 reaction_total_N=999.999999 reaction_x_N=-999.999999
readback_deformation_m=1.899148044168315e-05 readback_stress_Pa=13819750.916653862 readback_reaction_x_N=-999.9999987195195
checks passed: 74/74 result=...\reports\G2_case_multimaterial_result_h01.json
failed checks: []
```

- `duration_s=540.016` 含共享 `SolverLease` 排队等待；journal 实际 62.4 s（setup 52.6 s；`results.json` 的 `setup_seconds=12.49` 为 Mechanical 主函数内计时）。
- 求解源证据：`mech_setup.py` 含 resolver 输出的 `BODY_MATERIALS = [[0, "CAE_AL_E70"], [1, "CAE_MG_E45"]]` 与 `ACTIVE_BODY_INDICES = [0, 1]`；`materials_library.xml` 含两材料；`mech_status.txt=OK`，`DONE` 存在，无 `FAILED`、无 `mechanical_error.txt`，`workbench_stderr.log` 空。

### 5.1 解析预期与实测数值

1D 串联等截面杆（由契约材料与真实 inventory 计算）：

- A = 100 mm² = 1.0e-4 m²（原始盘点 volume/length 得 99.9999999958 mm²，偏差 4e-11 相对量级）；F = +1000 N（纯 X）；σ = F/A = `1.000000000042e7 Pa`。
- 体 0：x∈[0,40] mm，L₁=0.04 m，`CAE_AL_E70` E₁=70 GPa → L₁/E₁=`5.71428571429e-13 m/Pa`。
- 体 1：x∈[40,100] mm，L₂=0.06 m，`CAE_MG_E45` E₂=45 GPa → L₂/E₂=`1.33333333333e-12 m/Pa`。
- δ_series = σ·(L₁/E₁ + L₂/E₂) = **`1.90476190484e-05 m`**（名义 A=100 时 `1.90476190476e-05 m`）。
- 全 AL 对照：δ = σ·0.1/70e9 = **`1.42857142863e-05 m`**；全 MG 对照：**`2.22222222231e-05 m`**。

| 项 | 实测（h01，新夹具/新 resolver 路径） | 说明 |
|---|---|---|
| 最大总变形 (m) | `1.899148044168315e-05` | 相对 1D 串联解析 `-2.9473e-03`（`-0.2947%`），验收容差 2% 内 |
| 与全 AL 对照比 | `1.3294×`（+32.94%） | 明显高于全 AL（检查要求 >1.05×） |
| 与全 MG 对照比 | `0.8546×`（−14.54%） | 明显低于全 MG（检查要求 <0.95×） |
| 最大等效应力 (Pa) | `13819750.916653862` | 平均轴向应力约 10 MPa；最大含端部/界面局部效应，仅记录不作通过判据 |
| 最小总变形 / 最小等效应力 | `0 [m]` / `4523423 [Pa]` | 非零有效结果 |
| 支反力合力 (N) | `999.9999987195195` | 相对 1000 N 误差 `1.280e-9` |
| 支反力 X (N) | `-999.9999987195195` | 与 +X 1000 N 平衡，反向 |
| 支反力 Y / Z (N) | `4.895728302756197e-07` / `-2.69247601547562e-07` | 横向近似零 |
| 材料状态检查 | `22/22` 通过，`failed_checks=[]` | `materials_state.json` |
| `results.json all_material_checks_passed` | `true` | 导入/赋值/隔离/不同 E 独立性检查 |
| 端到端审计检查 | `74/74` 通过，`failed_checks=[]` | 新 harness `verify` 重新审计仍 74/74 |

### 5.2 与既有 r02 证据对照

- 新 h01 与既有 `reports/G2_materials_import_two_bar_live_r02.json`（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/materials_import_r02`）：
  - 最大总变形：`1.899148044168315e-05` vs `1.899148044168315e-05`（相对差 `0.0`）；
  - 最大等效应力：`13819750.916653862` vs `13819750.916653862`（相对差 `0.0`）；
  - 支反力合力：`999.9999987195195` vs `999.9999987195195`（一致）。
- 说明新契约→解析器→渲染→runner 路径生成的求解设置与 r02 直接构造的 `MultiMaterialStaticSetup` 数值等价，同时新夹具 STEP 由本 lane 独立重新生成并经真实盘点。

### 5.3 按体材料赋值与重开回读

赋值后（`materials_state.json`，22 项检查全部通过）：

| 阶段/材料 | E (Pa) | ν | ρ (kg/m³) | K (Pa) | G (Pa) | AssignedBodies |
|---|---|---|---|---|---|---|
| 导入前 Structural Steel | 200000000000.0 | 0.30 | 7850.0 | 166666666666.667 | 76923076923.0769 | 2 |
| 赋值后 Structural Steel | 200000000000.0 | 0.30 | 7850.0 | 166666666666.667 | 76923076923.0769 | 0 |
| 赋值后 CAE_AL_E70 | 70000000000.0 | 0.33 | 2700.0 | 68627450980.39216 | 26315789473.684208 | 1 |
| 赋值后 CAE_MG_E45 | 45000000000.0 | 0.35 | 1800.0 | 49999999999.99999 | 16666666666.666666 | 1 |

- `bodies_after_assign`：body0（`Open CASCADE STEP translator 7.8 1.1|Solid`，x∈[0,40]）= `CAE_AL_E70`，未抑制；body1（`1.2|Solid`，x∈[40,100]）= `CAE_MG_E45`，未抑制；`suppressed_body_indices=[]`；模板自带 `Structural Steel` 属性未变、归属由 2 变 0。
- Workbench `Update` + `Save` 后重新打开模型回读（`results_after_update.json`）：
  - `bodies`：body0 `material=CAE_AL_E70, suppressed=false`；body1 `material=CAE_MG_E45, suppressed=false`；
  - `materials`：`CAE_AL_E70` 70 GPa/0.33/2700 AssignedBodies=1；`CAE_MG_E45` 45 GPa/0.35/1800 AssignedBodies=1；`Structural Steel` 200 GPa/0.30/7850 AssignedBodies=0；
  - `solution_results`：`TotalDeformation` 最大 `1.899148044168315E-05 [m]`、`EquivalentStress` 最大 `13819750.916653862 [Pa]`、`ForceReaction` X `-999.99999871951945 [N]`、Y `4.8957283027561971E-07 [N]`、Z `-2.69247601547562E-07 [N]`；`analysis_count=1`，无 `error`。
- 结论：两种导入材料在同一真实静力求解中同时生效；实测变形不仅落在全 AL/全 MG 对照区间内，且与两段各自 E、L 的串联解析在 0.3% 内一致，排除了“名称赋值成功但求解仍用默认钢”的可能。

## 6. 离线验证与测试

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -m pytest tests/unit/test_multimaterial_resolver.py -q
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -m pytest tests/unit -q
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  'G:\杂活儿\CAE-AUTO\tests\integration\run_case_multimaterial_benchmark.py' verify h01 `
  --inventory-dir 'G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/h_multimaterial_h01_inv' `
  --solve-dir 'G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/h_multimaterial_h01_solve'
```

- 新单测：`59 passed in 0.23s`（日志 `reports/G2_case_multimaterial_unit_tests.log`）。
- 全量单测（当时工作区，其他 lane 并行新增测试后）：`692 passed, 2 warnings in 2.15s`；两警告来自既有 `tests/unit/test_rst_reader.py` 的 PyVistaDeprecationWarning，与本 lane 无关。
- 离线 `verify`：`checks passed: 74/74`，`failed_checks: []`，exit 0（日志 `reports/G2_case_multimaterial_verify_h01.log`）。`verify` 不启动求解器，仅重读 `case.yaml`、inventory 与原始运行目录证据并重算解析/检查。

## 7. 限制与集成说明

### 限制

1. **仅常物性各向同性线弹性 E/ν/ρ**：MatML 只写 Density、Isotropic Elasticity（E、ν 及派生 K/G）、Material Unique Id。`StructuralProperties` 的可选字段（thermal_conductivity_W_mK、specific_heat_J_kgK、yield_strength_Pa、ultimate_strength_Pa）当前一律显式拒绝（`UnsupportedMaterialProperties`），不会静默忽略；牌号仅作名称来源，无牌号库查询，grade-only 材料拒绝（`MissingExplicitMaterialProperties`）。
2. **范围窄**：必须 ≥2 材料、恰 1 个 fixed、恰 1 个 force；pressure/moment/多力/重力/热/螺栓/随机振动/冲击未接入，全部显式拒绝。单材料仍走既有 `static_resolver`。
3. **活动体语义**：材料目标体并集即活动体；未被任何材料选中的 inventory 体会被生成脚本抑制（与单材料 resolver 语义一致）；同一体被多个材料条目选中时报 `BodyMaterialConflictError`；固定面/加载面若落在未激活体报 `SelectionResolutionError`。不强制 inventory 所有体都被材料覆盖。
4. **名称与既有工程材料冲突**：解析器保证派生名在本次材料库内唯一、非保留名且符合 `LinearElasticMaterial`；若后续在已有工程里导入，预存同名材料仍由 `materials_import.stage_materials` 运行时显式失败拦截（本夹具仅存在默认 `Structural Steel`，无冲突）。
5. **单位与 1D 对照**：契约输入为 SI；inventory raw 几何按 mm 解释（由夹具/ANSYS 导入 unit 与 raw 几何坐标一致确认）。1D 串联解析假设均匀轴向应力、忽略泊松约束与端部/界面三维效应；实测 `-0.2947%` 偏差包含这些局部效应，验收用 2% 容差并以全 AL/全 MG 对照区间为主判据。最大等效应力受端部/界面局部效应影响，不纳入通过判据。
6. **网格与模型**：仅单档全局网格 2.5 mm，未做网格收敛；夹具为单一直杆串联基准，不代表复杂装配体/接触/螺栓连接。仅在第三方整合 ANSYS 2025 R2（v252）实测，未验证官方安装或其他版本；同环境重复一致不等于独立物理正确性证明。
7. **写入边界**：按 lane 写作用域未修改 `planning/__init__.py`、`static_resolver.py`、`materials_import.py` 或任何共享文件。

### 集成建议（lead）

- 在统一 planner 中按 `len(case.materials) >= 2` 分派到 `cae_auto.planning.multimaterial_resolver.build_multimaterial_static_setup_from_case`，单材料继续走 `build_static_setup_from_case`；两者错误均继承 `StaticMappingError`（新异常 `MultiMaterialMappingError`、`UnsupportedMaterialProperties`、`InvalidMaterialPropertyValue`、`MaterialNameError`、`BodyMaterialConflictError` 可直接从新模块导入，或由 lead 在 `planning/__init__.py` 再导出）。
- 解析结果 `resolved.setup` 直接传入 `render_multi_material_static_setup(setup)`，`render_multi_material_readback()` 作为 readback 脚本；后续沿用现有 `run_workbench_mechanical_batch`。`resolved.material_names_by_selector` 与 `resolved.audits` 可直接进入统一 run manifest 审计；`resolved.to_dict()` 已给出 JSON 摘要。
- `element_size_mm` 与 `result_prefix` 不在 `CaseSpec` 中，和既有 `static_resolver` 一样由调用方显式传入；`result_prefix` 进一步限制 ASCII 字母数字下划线非空（避免生成脚本非 ASCII）。
- 夹具 `cases/_benchmarks/two_bar_multimaterial/case.yaml` 已可由 `cae_auto.contract.load_case_file` 直接加载；`tests/integration/run_case_multimaterial_benchmark.py` 的 `verify` 可在不占用求解锁的情况下复核原始证据。
