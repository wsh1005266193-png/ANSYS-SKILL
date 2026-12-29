# G2 多材料导入与按体分配调查报告（Lane E）

- 日期：2026-12-17（Asia/Shanghai）
- 环境：本机第三方整合 ANSYS 2025 R2（v252）；Workbench/Mechanical 真实求解，全程通过 `cae_auto.ansys.run_workbench_mechanical_batch` 与 `SolverLease`
- 结论：**找到可靠路径并通过真实运行验证**——用 Engineering Data MatML XML 经 `Model.Materials.Import(path)` 导入独立材料，再按名称 `body.Material = <material name>` 逐体赋值。两个新材料 `CAE_AL_E70`、`CAE_MG_E45` 与原有 `Structural Steel` 三者属性互不串改，按体分配后写入并保存、重开回读均保持；活动梁体使用导入的 `CAE_AL_E70` 求解，最大变形/应力与 r05（同 E/ν/ρ 就地改唯一材料）逐值一致，支反力平衡。

## 1. 已知问题与根因证据

- 历史探针 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/material_probe8_r01`（非本 lane 运行）：`mat.Duplicate()` 后材料列表中两个名字都变为 `Structural Steel 2`；对副本 `dup.GetEngineeringDataMaterial()` 写入 `E=70 GPa, ν=0.33, ρ=2700` 后，原 `Structural Steel` 的 `GetAsDictionary()` 读回同样变为 `70 GPa / 0.33 / 2700`；赋值后 `mat.AssignedBodies=2`、`dup.AssignedBodies=0`。
- `material_probe7_r02`：把副本改名 `CAE_TEST_AL` 后原对象与副本同名，`model.Materials` 列表两个都是 `CAE_TEST_AL`，`job` 无法区分独立对象。
- 结论：本整合构建中 `Material.Duplicate()` 返回的包装对象与原材料共享同一份 Engineering Data 数据（至少在本 API 调用序列下），因此**不要用 Duplicate/Rename 作为多材料机制**。

## 2. 修复方案（已验证）

### 2.1 MatML/XML 工程数据导入

- 官方 Mechanical 脚本接口及 pymechanical 示例使用 `Model.Materials.Import(<MatML XML 路径>)` 导入材料，再用 `body.Material = "<材料名>"` 按体赋值（见 [pymechanical 示例 example_09_tracemapping.py](https://github.com/ansys/pymechanical-examples/blob/main/examples/basic/example_09_tracemapping.py)、[官方示例数据 example_09_mat_copper_alloy.xml](https://github.com/ansys/example-data/blob/main/pymechanical/00_basic/example_09_mat_copper_alloy.xml)）。
- 本地 v252 实测：`model.Materials` 的 .NET 类型为 `Ansys.ACT.Automation.Mechanical.Materials`，公开成员含 `Import`、`RefreshMaterials`、`MaterialCount`、`AddMaterialAssignment`、`MaterialAssignments` 等。`Import(XML_PATH)` 单参数调用成功，返回 `List[Material]`，包含本次导入的 2 个 `Material` 包装对象。
- 本 lane 生成的 MatML 结构与 ANSYS 2025 R2 项目实际写出的 `MatML.xml` / 官方 `General_Materials.xml` 对齐：`<EngineeringData version="25.2.0.233">` → `<Materials><MatML_Doc>` → 每个材料一个 `<Material><BulkDetails>`，`Metadata` 共享定义 `Density`、`Elasticity`、`Material Unique Id` 及其参数单位。每个材料写入：
  - Density：`pa1`（`kg m^-3`，用户值）
  - Elasticity：`pa3`=E（`Pa`）、`pa4`=ν（无量纲）、`pa5`=K、`pa6`=G；`Behavior=Isotropic`、`Derive from=Young's Modulus and Poisson's Ratio`；K、G 仅由用户 E、ν 推导（`K=E/(3(1-2ν))`，`G=E/(2(1+ν))`），不引入额外本构数据
  - Material Unique Id：按材料名 uuid5 生成独立 guid
- 只支持**常物性各向同性线弹性**（E、ν、ρ）；不包含温度相关、塑性、热膨胀等数据，也不伪造牌号库。

### 2.2 新增模块 `src/cae_auto/ansys/materials_import.py`

- `LinearElasticMaterial(name, youngs_modulus_Pa, poisson_ratio, density_kg_m3)`：入口校验 ASCII 名称（`^[A-Za-z0-9][A-Za-z0-9_. -]{0,63}$`）、拒绝模板自带 `Structural Steel`、拒绝非有限/非数值/越界 E、ν、ρ。
- `build_matml_library(materials)`：纯函数生成 MatML XML；拒绝空库与大小写不敏感重名；输出 ASCII。
- `MultiMaterialStaticSetup(materials, body_materials, active_body_indices, fixed_face_ids, force_face_ids, force_vector_N, element_size_mm, result_prefix)`：要求活动体均已指定库内材料、body 索引不重复等。
- `render_multi_material_static_setup(config)`：生成 IronPython 2.7 兼容 Mechanical 脚本。脚本流程：
  1. 把配置内的 XML 写到运行目录 `materials_library.xml`；
  2. 快照导入前全部材料（名称、AssignedBodies、Density/E/ν/K/G 字典值）；
  3. `model.Materials.Import(XML_PATH)` → `RefreshMaterials()` → 要求每个预期材料**恰好匹配一次**并校验 E/ν/ρ；
  4. 按 `BODY_MATERIALS` 逐体 `body.Material = name` → `RefreshMaterials()` → 重新 `GetChildren` 盘点 `body.Material`、各材料 `AssignedBodies` 与属性值；
  5. 校验：逐体材料名正确、各导入材料值与期望一致且分属不同 AssignedBodies、导入材料间 E 不同值仍独立、导入前已有材料（Structural Steel）E/ν/ρ 不变；
  6. 任何校验失败 → `materials_state.json` 记录失败项、`mech_status.txt=FAIL`、写 `mechanical_error.txt`，**不进入求解**；
  7. 通过后写 `results.json`，其它体抑制，按给定面 ID 施加固定与力、网格、`model.Solve(True)`，收集 TotalDeformation / EquivalentStress / ForceReaction。
- `render_multi_material_readback()`：由 runner 在 Workbench `Save` 后发送、重新打开模型回读 `bodies`（material/suppressed）、`materials`（AssignedBodies 与 E/ν/ρ）、`solution_results` 到 `results_after_update.json`。
- 未修改 `mechanical_static.py`、`workbench_batch.py` 或任何共享文件/锁；未绕过许可。

### 2.3 探测/验证脚本与报告文件

- `reports/G2_materials_import_selftest.py` → `G2_materials_import_selftest.json`：离线自检（XML 结构、元数据引用、数值、校验拒绝非法输入、脚本 ASCII/编译、模板生成）。
- `reports/G2_materials_import_live.py` → `G2_materials_import_transport_r01.json`、`G2_materials_import_live_r01.json`：r01 真实运行与分析。
- 原始证据在运行目录：`journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、`materials_library.xml`、`materials_state.json`、`results.json`、`results_after_update.json`、`proj/`。

## 3. 真实验证 r01（双材料导入 + 两体分别赋值 + 单活动梁静力求解 + 重开回读）

### 3.1 配置与命令

- 几何：`cases/_benchmarks/cantilever_static/input/Cantilever.stp`（盘点 2 体：body0 `Base|Base`，body1 `Base|Cantilever`；r04 盘点得到面 368 固定、面 362 加载）。
- 导入材料：
  - `CAE_AL_E70`：E=70 GPa，ν=0.33，ρ=2700 kg/m³（与 r05 就地覆盖值相同）
  - `CAE_MG_E45`：E=45 GPa，ν=0.35，ρ=1800 kg/m³（独立第二材料）
- 按体分配：body0 → `CAE_MG_E45`；body1 → `CAE_AL_E70`。
- 求解设置：仅 body1 活动（body0 抑制），固定面 368，加载面 362，+Y 100 N，全局网格 2 mm。

```powershell
$env:PYTHONUTF8 = "1"; $env:PYTHONPATH = "G:\杂活儿\CAE-AUTO\src"
& "G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe" `
  "G:\杂活儿\CAE-AUTO\reports\G2_materials_import_live.py" r01
```

### 3.2 实际输出

```text
rc=0 timed_out=False done=True failed=False duration_s=80.796
[OK] target Update for geometry import completed
[..] sending Mechanical setup script, chars=24287
Mechanical setup status=OK
[OK] setup completed in 53.9s
[OK] model.Exit after setup
[OK] target Update (solve/persist) completed in 0.0s
[..] readback script sent, chars=2773
[OK] readback sent and model exited
----- journal DONE in 63.7s -----
max_total_deformation_m=0.000257053421331 max_equiv_stress_Pa=90766543.5651 reaction_total_N=99.9999998
r05_deformation_m=0.000257053421331 rel_diff=0.000e+00 stress_rel_diff=0.000e+00 ratio_vs_steel=2.8666
body materials after assign: [(0, 'CAE_MG_E45'), (1, 'CAE_AL_E70')]
materials after assign: [('Structural Steel', 200000000000.0, 0.3, 7850.0, '0'), ('CAE_AL_E70', 70000000000.0, 0.33, 2700.0, '1'), ('CAE_MG_E45', 45000000000.0, 0.35, 1800.0, '1')]
failed checks: []
```

- 运行目录：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/materials_import_r01`；`mech_status.txt=OK`，`DONE` 存在，无 `FAILED`。
- `materials_state.json` 导入/赋值检查 22/22 通过；`G2_materials_import_live_r01.json` 分析检查 26/26 通过。

### 3.3 材料独立性与赋值证据（`GetAsDictionary()` / 对象读回）

| 阶段 | 材料 | E (Pa) | ν | ρ (kg/m³) | AssignedBodies |
|---|---|---|---|---|---|
| 导入前 | Structural Steel | 200000000000.0 | 0.30 | 7850.0 | 2 |
| 导入后（赋值前） | Structural Steel | 200000000000.0 | 0.30 | 7850.0 | 2 |
| 导入后（赋值前） | CAE_AL_E70 | 70000000000.0 | 0.33 | 2700.0 | 0 |
| 导入后（赋值前） | CAE_MG_E45 | 45000000000.0 | 0.35 | 1800.0 | 0 |
| 赋值后 | Structural Steel | 200000000000.0 | 0.30 | 7850.0 | 0 |
| 赋值后 | CAE_AL_E70 | 70000000000.0 | 0.33 | 2700.0 | 1 |
| 赋值后 | CAE_MG_E45 | 45000000000.0 | 0.35 | 1800.0 | 1 |

- 导入材料完整 `GetAsDictionary()` 仅含 `Density`（2700.0 kg m^-3）、`Isotropic Elasticity`、`Material Unique Id`（guid），无额外伪造属性；`Bulk Modulus`/`Shear Modulus` 与 E/ν 一致（AL: K=6.862745098039216e10 Pa，G=2.631578947368421e10 Pa）。
- 赋值后 `body.Material`：body0（`Base|Base`）= `CAE_MG_E45`，body1（`Base|Cantilever`）= `CAE_AL_E70`；三者属性值互不串改，`Structural Steel` 仅 AssignedBodies 从 2 变 0，E/ν/ρ 完全不变。
- Workbench `target.Update()` + `Save` 后重新打开模型回读（`results_after_update.json`）：body0 `material=CAE_MG_E45, suppressed=true`；body1 `material=CAE_AL_E70, suppressed=false`；三材料 E/ν/ρ 与 AssignedBodies 仍为 0/1/1 与上表赋值后一致；说明导入材料与按体赋值随工程持久化。

### 3.4 静力求解数值与对照

| 项 | r01（导入 CAE_AL_E70 赋给活动体 1） | r05（就地修改唯一材料为 E=70 GPa） | r04（默认钢 E=200 GPa 基线） |
|---|---|---|---|
| 最大总变形 (m) | `2.5705342133083186e-4` | `2.5705342133083186e-4` | `8.9670438139141355e-5` |
| 最大等效应力 (Pa) | `9.0766543565123454e7` | `9.0766543565123454e7` | `8.9603626881840527e7` |
| 最大支反力 (N) | `99.9999998`（约） | `99.9999997500401` | `99.9999990931934` |

- r01 与 r05 变形、应力相对差均为 `0.0`（逐值一致）；r01 变形为 r04 钢基线的 `2.8666×`，与刚度变化 `200/70=2.857×` 及 ν 变化的预期一致。
- 重新打开后回读：`TotalDeformation` 最大 `0.00025705342133083186 [m]`、`EquivalentStress` 最大 `90766543.565123454 [Pa]`、`ForceReaction` 的 Y 轴 `-99.999999750040089 [N]`，与 setup 求解值一致。
- 这不只是“名字赋值成功”：活动 body1 的求解结果等于 E=70 GPa 材料的结果而非默认钢结果，证明导入的 `CAE_AL_E70` 真正被求解器采用。

## 4. 限制与集成建议

- 本次 r01 中 body0 被抑制，`CAE_MG_E45` 的独立性和按体归属由导入/赋值/重开回读验证；r01 本身只求解活动体 1。**双体同时活动、各自使用不同导入材料**的求解检查见第 5 节（r02 已通过）。
- MatML 导入只处理常物性线弹性（E、ν、ρ）；热膨胀、导热、塑性、温度相关曲线未实现，不应把本模块当作完整牌号材料库。后续若需传热/热结构，可扩展 XML 属性块（需单独真实读回验证）。
- 导入的 XML 路径由运行目录绝对路径给出；`materials_import.py` 在脚本里直接写 XML 到 `@ROUND_DIR@/materials_library.xml`，不依赖工作区中文路径。
- `LinearElasticMaterial` 拒绝名称 `Structural Steel` 以避免覆盖模板默认材料；如需“用自定义钢材替换默认钢”，应先以独立名称导入并显式给体赋值，或移除/忽略默认未分配材料。
- 建议集成：`MultiMaterialStaticSetup` 已提供与 `mechanical_static.MechanicalStaticSetup` 同风格的面 ID/力向量/体索引接口，lead 可在 `planning/static_resolver.py` 的多材料分支中把每个体的材料映射到此 dataclass，用 `render_multi_material_static_setup` 渲染并继续走同一 runner；`mechanical_static.py` 的单材料就地覆盖可保留给单材料场景或迁到此路径。
- 适用版本声明：以上 API 行为仅在**本机第三方整合 ANSYS 2025 R2（v252）**实测；未验证官方安装或其他版本的行为。

## 5. 双体同时活动验证 r02（两段串联等截面杆，两种导入材料同场求解）

### 5.1 夹具与解析预期

- 用 gmsh OCC 生成 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/materials_import_fixture/two_bar.step`（脚本 `reports/G2_materials_import_two_bar_step.py`）：沿 X 串联的两段 10×10 mm 方杆：
  - body0：x∈[0,40] mm（体积 4000 mm³），赋 `CAE_AL_E70`（E=70 GPa，ν=0.33，ρ=2700）
  - body1：x∈[40,100] mm（体积 6000 mm³），赋 `CAE_MG_E45`（E=45 GPa，ν=0.35，ρ=1800）
- 原始夹具盘点（`reports/G2_materials_import_two_bar_live.py inventory`，运行目录 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/materials_import_r02_inv`，传输记录 `G2_materials_import_inventory_transport.json`）：Workbench 导入为 **2 体**，body0 面 26 位于 x=0（面积 100，质心 `[0,5,5]`），body1 面 54 位于 x=100（面积 100，质心 `[100,5,5]`）；两体在 x=40 相接（body0 面 27、body1 面 53，面积 100）。
- 载荷工况：面 26 固定，面 54 施加 +X 1000 N，两种材料均激活，网格 2.5 mm。
- 1D 串联杆理论伸长（A=100 mm²，F/A=10 MPa）：
  - δ = F/A·(L₁/E₁ + L₂/E₂) = 10·(40/70000 + 60/45000) mm = `1.90476190476e-5 m`
  - 若两段全为 AL 对照：`1.42857142857e-5 m`；若两段全为 MG 对照：`2.22222222222e-5 m`；若两段全为默认钢：`5.0e-6 m`

### 5.2 命令与实际输出

```powershell
& "G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe" `
  "G:\杂活儿\CAE-AUTO\reports\G2_materials_import_two_bar_live.py" inventory
& "G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe" `
  "G:\杂活儿\CAE-AUTO\reports\G2_materials_import_two_bar_live.py" solve r02
```

```text
inventory: rc=0 done=True failed=False duration_s=715.703 (含等待共享求解租约约 11 分钟；实际 journal 42.7s)
al_idx=0 mg_idx=1 fix_face=26 load_face=54
solve: rc=0 timed_out=False done=True failed=False duration_s=140.89 (含排队；setup 56.8s，journal DONE in 69.9s)
Mechanical setup status=OK
max_total_deformation_m=1.89914804417e-05 expected_1d_m=1.90476190476e-05 rel_diff=2.9473e-03
all_AL_control=1.42857142857e-05 all_MG_control=2.22222222222e-05 reaction_total_N=999.999999
failed checks: []
```

- 运行目录 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/materials_import_r02`；传输记录 `G2_materials_import_two_bar_transport_r02.json`；分析结果 `G2_materials_import_two_bar_live_r02.json`。
- `materials_state.json` 22/22 项通过；r02 分析检查 14/14 项通过。

### 5.3 数值与重开回读

| 项 | r02 实测 | 说明 |
|---|---|---|
| 最大总变形 | `1.899148044168315e-5 m` | 较 1D 解析 `1.90476190476e-5 m` 低 `0.2947%`（<2% 容差；端部三维约束/泊松效应局部影响），且明显高于全 AL 对照（+32.9%）并低于全 MG 对照（−14.5%） |
| 最大等效应力 | `13819750.916653862 Pa` | 平均轴向应力 10 MPa；最大值含端部/界面局部效应 |
| 最大支反力 | `999.99999871951945 N`（X=−1000 N 附近） | `force_balance` 相对误差约 `1.28e-9` |
| 重开后 body0 | `CAE_AL_E70`，未抑制 | `results_after_update.json` |
| 重开后 body1 | `CAE_MG_E45`，未抑制 | 同上 |
| 重开后材料 | Structural Steel 仍 200 GPa/0.30/7850 且 AssignedBodies=0；AL 70 GPa/0.33/2700、MG 45 GPa/0.35/1800 各 AssignedBodies=1 | 导入材料属性与归属持久化 |
| 重开后结果 | TotalDeformation 最大 `1.899148044168315E-05 [m]`；EquivalentStress 最大 `13819750.916653862 [Pa]`；ForceReaction X `-999.99999871951945 [N]` | 与 setup 求解一致 |

- 结论：两个导入材料在**同一个真实静力求解**中同时生效，且结果落在两段各自 E 所决定的串联解析范围内；不是只做了名称赋值。

## 6. 最终检查汇总与后续集成

- 离线：`G2_materials_import_selftest.py` 17/17 通过；工作区既有单元测试 `pytest tests/unit -q` → **45 passed**。
- 真实运行：r01（80.796 s，22/22 状态检查 + 26/26 分析检查）与 r02（140.89 s，22/22 状态检查 + 14/14 分析检查）均 `DONE`、`rc=0`、无 `FAILED`、无遗留时间超限。
- 所有真实运行均通过 `run_workbench_mechanical_batch` 排队取得 `SolverLease`；未直接调用 RunWB2，未改许可。
- 遗留限制：
  - 只验证了常量 E/ν/ρ 线弹性材料；温度相关、塑性、热膨胀等未写未验。
  - MatML XML 采用固定 `EngineeringData version="25.2.0.233"`，其他 ANSYS 版本需重新验证导入兼容性。
  - r02 的 1D 解析对照假设均匀轴向应力；实测偏差 0.2947% 包含三维端部效应，因此验收容差设为 2% 并以全 AL/全 MG 对照区间作为主判据。
- 集成下一步（建议 lead）：在 `planning/static_resolver.py` 的多材料分支输出 `MultiMaterialStaticSetup`，由 `render_multi_material_static_setup` 生成脚本并继续通过同一 runner 执行；将 `materials_import.py` 在 `cae_auto.ansys.__init__` 导出（本 lane 未触碰共享文件）。
