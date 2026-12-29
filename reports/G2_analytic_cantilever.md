# G2 解析基准：矩形截面悬臂梁（LANE A）

- 日期：2026-12-17（Asia/Shanghai）
- 工作区：`G:\杂活儿\CAE-AUTO`
- 运行目录根：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/rectangular_cantilever/`（`inv01`、`m2p0_r01`、`m1p5_r01`、`m1p0_r01`、`probe_m1p0_r01`）
- 路线：Gmsh OCC STEP → `case.yaml` + 真实 Mechanical `inventory.json` → `build_static_setup_from_case` / `render_mechanical_static_setup` → `run_workbench_mechanical_batch`（共享 `SolverLease`）真实 Workbench/Mechanical 求解 → 重开工程回读
- 结论：**通过（受控解析基准；实际采用求解器缩减积分，仅在该设置下验证）**。三档网格（2.0 / 1.5 / 1.0 mm）全部真实求解成功，最大总变形与 Euler–Bernoulli 偏差 `+0.647% / +0.672% / +0.694%`，与 Timoshenko（κ=5/6）偏差 `-0.471% / -0.446% / -0.424%`；1.0 mm 附加 Z 向位移探针给出端面 Z 向位移极值中点（`(max+min)/2`，**不是面积加权平均**）`9.21156 µm`（相对 EB `+0.281%`，相对 Timoshenko `-0.833%`）；支反力与 10 N 外载平衡至 `1.3e-8` 相对误差以内，回读状态 `Done` 且数值与保存前一致到 `<1e-9`。求解器实际采用 `SOLID186` 缩减积分（`KEYOPT(2)=0`，由求解器强制重置），不是全积分；详细更正见下。
- 未修改任何 `src/`、既有 case 或共享文件；未发现共享代码缺陷。所有真实 ANSYS 启动均经 `run_workbench_mechanical_batch`，未绕过或修改许可。

> **独立复核更正（2026-12-17）**：原报告把 `ds.dat` 中回显的 `KEYO,1,2,1` 当成实际全积分。复核实测每个 `solve.out` 明确写明 `ELEMENT TYPE 1 IS SOLID186. KEYOPT(2)=0 IS SUGGESTED AND HAS BEEN RESET.`，并警告正在使用 reduced integration brick elements；因此实际生效为缩减积分。结果 JSON 与脚本扫描器已更正，保留 `ds.dat` 请求与 `solve.out` 实际生效两个独立字段；没有伪称全积分结果。探针的 `(max+min)/2` 也已明确标为极值中点而非真实面积平均。数值结果不变，但物理解释严格按缩减积分记录。

## 1. 基准定义与解析解

几何：`cases/_benchmarks/rectangular_cantilever/generate_geometry.py`（既有脚本）生成 `input/beam_100x12x12.step`（15,429 bytes），Gmsh OCC 长方体，沿 X 长 100 mm、Y 宽 12 mm、Z 高 12 mm，无圆角/倒角。

材料（`case.yaml` 显式属性，SI）：`E = 210 GPa = 2.10e11 Pa`，`ν = 0.3`，`ρ = 7850 kg/m³`，标签 `STEEL-E210-NU030`。导入后通过既有 `SingleMaterialOverride` 就地覆盖唯一默认材料（Workbench 中仍显示 `Structural Steel`，材料属性读回值见第 6 节）。

边界条件：`x=0` 端面全固定；`x=100 mm` 端面施加合力 `F = 10 N`、方向 `-Z`，即 `vector_N = [0, 0, -10]`（Mechanical 面力按面节点等效分布）。

截面与解析估算（`run_benchmark.py analytic`，结果见 `G2_analytic_cantilever_analytic.json`）：

```text
L = 0.100 m,  b = h = 0.012 m
A = b h = 1.44e-4 m²
I = b h³ / 12 = 1.728e-9 m⁴  (= 1728 mm⁴)

Euler-Bernoulli:
  δ_EB = F L³ / (3 E I)
       = 9.185773074661965e-6 m  = 9.185773 µm

G = E / (2(1+ν)) = 80.76923076923077 GPa
κ = 5/6（矩形截面剪切系数）,  A = 144 mm²
Timoshenko 剪切修正:
  δ_s = F L / (κ G A) = 1.0317460317460316e-7 m = 0.103175 µm  (占 δ_EB 的 1.1232%)
  δ_T = δ_EB + δ_s     = 9.288947677836568e-6 m = 9.288948 µm

端部转角（Timoshenko）:
  θ_bend  = F L² / (2 E I) = 1.3778659611992947e-4 rad
  θ_shear = F / (κ G A)     = 1.0317460317460315e-6 rad
  θ_total = 1.388183421516755e-4 rad
  θ_total · h/2 = 8.329100529100531e-7 m = 0.832910 µm（极端纤维轴向位移）
Timoshenko 端部角点总位移估算:
  hypot(δ_T, θ_total·h/2) = 9.326215101413005e-6 m = 9.326215 µm

名义根部弯曲应力:
  σ_nom = M c / I = 6 F L / (b h²) = 3.472222222222222e6 Pa = 3.472 MPa
```

说明：EB/Timoshenko 的 `δ` 是梁轴线（端面形心）竖向挠度；ANSYS 的 `Total Deformation` 输出的是位移矢量模的最大值 `max |u|`。在端部极端纤维处，竖向位移 `u_z` 与面内轴向位移 `u_x ≈ θ·h/2` 正交，因此 `max|u| ≈ hypot(u_z, θ·h/2)`，会比形心竖向挠度大约 `0.41%`。本报告同时给出“标准脚本的 `Total Deformation`”与“探针读出的端面 `u_z`”两组对比，避免把总位移模误当成纯竖向挠度。

## 2. 真实几何盘点与契约解析

盘点命令（真实 Workbench/Mechanical 导入，`finalize_update=False`，运行目录 `...\rectangular_cantilever\inv01`）：

```powershell
& $py $rb inventory inv01
```

结果（`G2_analytic_cantilever_inventory.json`、`observed_inventory.json`，完整 `inventory.json` 在运行目录）：

- `schema_version=1.0`，`body_count=1`
- 实体 index `0`，名称 `Open CASCADE STEP translator 7.8 1|Solid`，`suppressed=false`
- 顶点 8 个，坐标范围 X `[0,100]`、Y `[0,12]`、Z `[0,12]`（几何接口原始坐标，单位 mm）
- `volume_raw = 14399.99999976`（mm³），`mass = 0.113039999998116 kg`
  - 单位/密度自洽检查：`7850 kg/m³ × 14.4e-6 m³ = 0.11304 kg`，一致
- `active_units`: Length=`m`、Force=`N`、Stress=`Pa`（Mechanical 显示单位；原始几何数值为 mm，求解输入通过 `Quantity(..., "mm")` 显式换算）

6 个真实面：

| face id | 质心原始坐标 (mm) | 面积 (mm²) | 含义 | 契约解析 |
|---:|---|---:|---|---|
| 24 | (0, 6, 6) | 144 | `x=0` 根部端面 | `face:F_fixed` → 24 |
| 25 | (100, 6, 6) | 144 | `x=100` 自由端面 | `face:F_load` → 25 |
| 26 | (50, 0, 6) | 1200 | 侧面 `y=0` | 未选 |
| 27 | (50, 12, 6) | 1200 | 侧面 `y=12` | 未选 |
| 28 | (50, 6, 0) | 1200 | 底面 `z=0` | 未选 |
| 29 | (50, 6, 12) | 1200 | 顶面 `z=12` | 未选 |

`case.yaml` 选择规则：
- `body:beam`：`mode: body_ids, ids: [0]`
- `face:F_fixed`：`mode: body_extreme_centroid, bodies: [0], axis: X, side: min, tolerance_raw: 1e-6, min_area_raw: 100.0`
- `face:F_load`：`mode: body_extreme_centroid, bodies: [0], axis: X, side: max, tolerance_raw: 1e-6, min_area_raw: 100.0`

解析审计（`G2_analytic_cantilever_resolution.json`）：`body:beam → [0]`（候选 1）；`face:F_fixed → [24]`（6 个候选面中 X 最小极值 0.0，选中唯一面，面积 144）；`face:F_load → [25]`（X 最大极值 100.0，选中唯一面，面积 144）。`build_static_setup_from_case` 全程成功，无未支持项。

## 3. 真实 ANSYS 求解

每次均调用 `run_workbench_mechanical_batch`，运行目录为全新 ASCII 目录：输入 STEP 复制到 `<run>\input\`，生成 `journal.wbjn`（IronPython 2.7）、`mech_setup.py`（`render_mechanical_static_setup` 直接输出）、`mech_readback.py`，持有 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock` 期间启动 `RunWB2.exe -B -R journal.wbjn`。三次标准求解**未修改生成脚本**；探针运行（第 5 节）是单独一次运行，仅在内存中向生成脚本插入一个 Z 向位移结果对象后照常写出 `mech_setup.py`，原脚本文件不被改动。

求解器侧事实（从每个运行目录的 `proj\proj_files\dp0\SYS\MECH\solve.out`、`ds.dat` 解析，写入各结果 JSON 的 `solver` 字段）：

| 项目 | 2.0 mm | 1.5 mm | 1.0 mm |
|---|---:|---:|---:|
| run tag / run dir | `m2p0_r01` | `m1p5_r01` | `m1p0_r01` |
| 生成脚本/求解批次返回 | rc=0, timed_out=False, done=True, failed_marker=False | 同左 | 同左 |
| journal DONE（不含锁等待/启动） | 63.7 s | 61.7 s | 65.7 s |
| transport `duration_s`（含租约等待） | 108.89 s | 95.859 s | 138.938 s |
| 实体单元类型（`ds.dat` 请求 vs `solve.out` 生效） | 输入回显 `ET,1,186` + `KEYO,1,2,1`；求解器重置为 `SOLID186 KEYOPT(2)=0` **缩减积分** | 同左 | 同左 |
| 实体单元数 / 总节点数（`solve.out`） | 1800 / 9233 | 4288 / 20727 | 14400 / 65481 |
| 方程求解器 | PCG (symmetric)，143 次迭代收敛 | PCG (symmetric)，155 次迭代收敛 | PCG (symmetric)，141 次迭代收敛 |
| `solve.out` 状态 | `RUN COMPLETED`，无 `VERIFICATION RUN ONLY` | 同左 | 同左 |
| 原生结果 `file.rst` | 2,490,368 bytes | 5,373,952 bytes | 16,908,288 bytes |
| `proj\proj.wbpj` / `DONE` / 无 `FAILED` | 存在 / 是 / 是 | 是 / 是 / 是 | 是 / 是 / 是 |
| `mech_status.txt` | `OK` | `OK` | `OK` |
| 重开后 `solution_status`（回读） | `Done` | `Done` | `Done` |

求解日志中存在预检查 warning：单元形状检查未激活、surface effect 单元材料提示，以及 **reduced integration brick + PCG** 的直接告警。`ds.dat` 输入确实回显 `et,1,186` 与 `keyo,1,2,1`，但 `solve.out` 明确将 `KEYOPT(2)` 重置为 `0` 并提示建议值，实际使用缩减积分实体单元。`solve.out` 显示 PCG 收敛且 `RUN COMPLETED`；三个网格结果单调收敛、支反力平衡且重开回读一致，未见许可降级或假零结果。**此基准是在求解器强制缩减积分下取得，未验证全积分结果，也未独立检查 hourglass 能量**，因此只证明该设置下与梁理论的一致性，不构成对所有工程应力/变形场的通用精度保证。

## 4. 数值结果与解析偏差

三次标准求解的 ANSYS 结果（`results.json` 与重开后的 `results_after_update.json` 数值完全一致）：

| 网格 | 实体单元 | 节点 | `max_total_deformation` (m) | vs EB (形心) | vs Timoshenko (形心) | vs Timoshenko 角点总位移估算 | `max_equivalent_stress` (Pa) | `reaction_z` (N) | `reaction_total` (N) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2.0 mm | 1800 | 9233 | 9.24522819929309e-6 | +0.647% | -0.471% | -0.868% | 4.079094429579595e6 | +10.000000121018623 | 10.000000121018626 |
| 1.5 mm | 4288 | 20727 | 9.247489178449846e-6 | +0.672% | -0.446% | -0.844% | 4.49776094312388e6 | +9.9999999558156674 | 9.9999999558156674 |
| 1.0 mm | 14400 | 65481 | 9.249537948852867e-6 | +0.694% | -0.424% | -0.822% | 5.185074888230006e6 | +9.9999999767863876 | 9.9999999767863912 |

- 解析参照：EB `9.185773074661965e-6 m`；Timoshenko 形心 `9.288947677836568e-6 m`；Timoshenko 角点总位移估算 `9.326215101413005e-6 m`。
- 网格收敛（以 `max_total_deformation` 计）：
  - 2.0 → 1.5 mm：`+2.260979 nm`（相对 `+0.02446%`）
  - 1.5 → 1.0 mm：`+2.048770 nm`（相对 `+0.02215%`）
  - 2.0 → 1.0 mm：`+4.309750 nm`（相对 `+0.04662%`）
  - 挠度单调上升且最细两档差仅 `0.022%`，可认为挠度已基本收敛；相对 EB 偏差随加密略增（`+0.647% → +0.694%`），相对 Timoshenko 偏差略减（`-0.471% → -0.424%`）。
- 支反力：Z 向支反力为 `+10 N`（与施加的 `-10 N` 相反），三档相对误差 `1.21e-8 / 4.42e-9 / 2.32e-9`；`reaction_x` 最大 `3.01e-7 N`、`reaction_y` 最大 `1.04e-7 N`（可忽略）。
- 最大等效应力随网格加密显著上升：`4.079 → 4.498 → 5.185 MPa`（相对于名义根部弯曲应力 `3.472 MPa` 为 `1.175× / 1.295× / 1.493×`）。这是全固定锐角根部局部应力集中/奇异性的网格依赖表现，**不是收敛的应力结果**；本基准只把位移作为通过判据，不宣称应力已收敛。

## 5. 1.0 mm 附加探针：端面 Z 向位移与转角自洽

为区分“总位移模最大值”和“梁轴线竖向挠度”，在全新的 `probe_m1p0_r01` 运行中，正常生成标准脚本后仅在 `model.Solve(True)` 前插入：

```python
probe_z = solution.AddDirectionalDeformation()
probe_z.Location = make_selection(FORCE_FACE_IDS, selection_enum)   # face 25, x=100 端面
probe_z.NormalOrientation = NormalOrientationType.ZAxis
```

其余材料/网格/载荷/求解/回读均与标准 1.0 mm 运行相同。结果（`G2_analytic_cantilever_probe_m1p0_r01.json`、运行目录 `probe_m1p0_r01\results_after_update.json`）：

- 重开后 Directional Deformation 读回：`max=-9.2103673523524776E-06 [m]`，`min=-9.21275386644993E-06 [m]`（负号表示沿 `-Z`）。
- 端面 `|u_z|` 范围 `[9.210367, 9.212754] µm`；结果对象极值中点 `(max+min)/2` 为 `9.211560609401204e-6 m`，**该值为极值中点近似，不是节点面积加权平均**；面内极差仅 `2.3865e-9 m`（`0.026%`），数值近似平截面。
- 以该极值中点近似端面竖向挠度的对比：
  - 相对 EB 形心挠度：`+0.2807%`（FEA 比 EB 多 `0.02579 µm`）
  - 相对 Timoshenko 形心挠度：`-0.8331%`
  - 该 `0.02579 µm` 的超出量约为 Timoshenko 剪切修正量 `0.103175 µm` 的 `25.0%`；剩余差异属于三维端部约束/面力分布、`κ=5/6` 近似及 `L/h=8.33` 有限长梁效应（不把全部差异都归因为纯剪切）。
- 同一探针运行的 `max_total_deformation = 9.249537948852867e-6 m`，与标准 1.0 mm 运行逐位一致（相对差 `<1e-12`），说明附加结果对象未改变求解。
- `max_total_deformation` 比极值中点 `|u_z|` 大 `0.03798 µm`（`+0.412%`）；由 `hypot` 关系反推极端纤维轴向位移 `sqrt(max|u|² - u_z_mid²) = 8.373192e-7 m`，与 Timoshenko 转角估算 `θ_total·h/2 = 8.329101e-7 m` 相差 `+0.529%`；若直接用理论轴向位移合成 `hypot(9.211561, 0.832910) = 9.249140 µm`，与 FEA `9.249538 µm` 仅差 `-0.0043%`。这解释了为什么标准脚本的 `Total Deformation` 比纯竖向极值中点位移大 `~0.4%`，且与梁理论自洽。

## 6. 自动检查结果

三次标准求解各 `24/24` 项检查全部通过（详见 `G2_analytic_cantilever_result_<tag>.json` 的 `checks` 与 `G2_analytic_cantilever_solve_<tag>.log`）；探针 `4/4` 通过。检查类别与实测值：

| 检查类别 | 判据 | 实测 |
|---|---|---|
| 批次/状态 | rc=0、非超时、`done=True`、无 `FAILED`、`DONE` 存在、`mech_status.txt=OK` | 三次均通过 |
| 选择解析 | 单实体且为 inventory index `0`；固定面 `[24]`；加载面 `[25]` | 三次均通过 |
| 材料 | 模式 `modified_single_material_in_place`；label `STEEL-E210-NU030`；E/ν/ρ 读回与输入一致 | E=210000000000.0 Pa，ν=0.3，ρ=7850.0 kg/m³（`GetAsDictionary` 读回，脚本内相对容差 1e-9） |
| 载荷/网格 | `force_vector_N == [0,0,-10.0]`；`element_size_mm ==` 请求值；读回 `mesh_element_size` | 2.0→`0.002 [m]`；1.5→`0.0015 [m]`；1.0→`0.001 [m]` |
| 求解器真实完成 | `solve.out` 含 `RUN COMPLETED` 且不含 `VERIFICATION RUN ONLY`；PCG 收敛；`file.rst` 非空 | 三次均通过（迭代 143/155/141；rst 2.49/5.37/16.91 MB） |
| 数值有效 | 变形、应力为有限正数；`max_total_deformation > 0` | 三次均通过 |
| 支反力平衡 | `|R_total - 10|/10 < 1e-6`；`|R_z - 10|/10 < 1e-6`；`|R_x|,|R_y| < 1e-3 N` | 最大相对误差 `1.21e-8`；最大面内分量 `3.01e-7 N` |
| 重开回读 | `solution_status == Done`；`TotalDeformation` / `EquivalentStress` / `ForceReaction` 数值存在；变形/应力与求解保存前相对差 `<1e-9`；支反力差 `<1e-6 N`；无 `error` | 三次均通过（如 1.0 mm 回读 `value_TotalDeformation: max=9.2495379488528666E-06 [m] min=0 [m]`、`value_EquivalentStress: max=5185074.8882300062 [Pa]`、`reaction_z: 9.9999999767863876 [N]`） |

过程记录：首次运行 `m2p0_r01` 时，case 运行的判分脚本里误写死了 `resolved.active_body_ids == (1,)`（本几何真实实体 index 为 `0`），导致 `single_body_resolved=false`、`runner_exit=4`；真实求解与读回本身正常。该缺陷只在自建 `run_benchmark.py` 中，已改为与 `observed_inventory.json` 实体 index 比较，并用 `verify m2p0_r01 --mesh 2.0` 对既有原始产物重新判分（未重跑求解），三次标准运行均 `ALL_CHECKS_PASSED True`。共享代码无改动、未发现共享缺陷。

## 7. 复现命令

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = 'G:\杂活儿\CAE-AUTO\src'
$py = 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe'
$case = 'G:\杂活儿\CAE-AUTO\cases\_benchmarks\rectangular_cantilever'

# 1) 生成 STEP（既有脚本；已生成 input/beam_100x12x12.step）
& $py "$case\generate_geometry.py"

# 2) 仅解析解（不占求解器）
& $py "$case\run_benchmark.py" analytic

# 3) 真实几何盘点（新 tag；会保存 observed_inventory.json）
& $py "$case\run_benchmark.py" inventory inv01

# 4) 真实静力求解（每个 tag 必须是不存在的 ASCII 目录；重跑请换新 tag）
& $py "$case\run_benchmark.py" solve m2p0_r01 --mesh 2.0
& $py "$case\run_benchmark.py" solve m1p5_r01 --mesh 1.5
& $py "$case\run_benchmark.py" solve m1p0_r01 --mesh 1.0

# 5) 1.0 mm 附加端面 Z 向位移探针（真实求解）
& $py "$case\run_benchmark.py" probe probe_m1p0_r01 --mesh 1.0

# 6) 不启动 ANSYS，对已有真实运行目录重新判分
& $py "$case\run_benchmark.py" verify m2p0_r01 --mesh 2.0
& $py "$case\run_benchmark.py" verify m1p5_r01 --mesh 1.5
& $py "$case\run_benchmark.py" verify m1p0_r01 --mesh 1.0
& $py "$case\run_benchmark.py" verify-probe probe_m1p0_r01 --mesh 1.0
```

实际执行输出摘要：
- `inventory inv01`：`runner_exit=0`；transport `rc=0 timed_out=False done=True failed_marker=False duration_s=54.437`；`body_count=1`，faces 24–29。
- `solve m2p0_r01 --mesh 2.0`：`rc=0 ... duration_s=108.89`，`[OK] setup completed in 53.9s`，`journal DONE in 63.7s`，`ALL_CHECKS_PASSED True`。
- `solve m1p5_r01 --mesh 1.5`：`rc=0 ... duration_s=95.859`，`[OK] setup completed in 52.0s`，`journal DONE in 61.7s`，`ALL_CHECKS_PASSED True`。
- `solve m1p0_r01 --mesh 1.0`：`rc=0 ... duration_s=138.938`，`[OK] setup completed in 55.9s`，`journal DONE in 65.7s`，`ALL_CHECKS_PASSED True`。
- `probe probe_m1p0_r01 --mesh 1.0`：`verify-probe_exit=0`，`journal DONE in 66.8s`（transport `duration_s=621.797`，包含共享租约/Workbench 启动等待时间）；`probe checks` 全 True。

## 8. 假设与限制

1. **线性弹性小变形静力**：材料为显式各向同性线弹性 E=210 GPa、ν=0.3、ρ=7850 kg/m³；无重力、热、预应力、接触、塑性；ρ 仅用于质量自洽与材料读回，本静力结果不依赖密度。
2. **理想解析模型**：EB/Timoshenko 假设等截面直梁、端部理想夹持与集中力；实际 FEA 为三维实体，根部整个端面全固定（抑制 Poisson 收缩），端部为面力等效节点载荷而非形心集中力，`L/h=8.333` 非细长梁，`κ=5/6` 为矩形截面近似系数。这些差异量级 `~0.3–0.9%`，与实测偏差一致，不把同环境复现当作超越这些假设的证明。
3. **总变形 vs 竖向位移**：标准生成脚本只输出 `Total Deformation`（位移矢量模最大），包含极端纤维的轴向位移贡献（约 `+0.41%`）；纯竖向挠度由附加 1.0 mm 探针读出。若后续要做自动验收门限，建议明确区分这两类指标（如标准输出对 EB/Timoshenko 容差 `1%`，或端面 Z 向位移对 Timoshenko 容差 `1%`）。
4. **网格**：仅比较 2.0 / 1.5 / 1.0 mm 三档全局单元尺寸，最细网格 14400 个实体单元、65481 节点；挠度最细两档差 `0.022%`，但未做 0.5 mm 或 p 收敛；最大等效应力随网格加密明显上升（锐角全固定根部的局部应力集中/奇异性），**不作为验证通过的定量指标**，本报告不声称应力收敛或强度合格。
5. **探针范围**：探针只读取端面 Z 向位移结果对象的最大/最小值；所列“竖向位移”为 `(max+min)/2` 极值中点近似，**不是节点面积加权平均**（报告/JSON 字段已改用 `midrange`）。FEA 端面力通过 36 个 surface effect 单元（`et,2,154`）分布，存在局部端部效应；中点位移与 Timoshenko 的 `0.83%` 偏差属于三维实体/边界建模细节与梁理论近似之间的正常差异量级，不能据此反推普适剪切系数。
6. **求解器日志 warning 与积分方式**：`solve.out` 直接警告使用 **reduced integration brick（缩减积分）**，并将 `SOLID186 KEYOPT(2)` 重置为 `0`；`ds.dat` 的回显 `KEYO,1,2,1` 未被执行。`file0.err` 还有单元形状检查未激活、surface effect 材料警告。PCG 收敛、`RUN COMPLETED`、重开回读一致且无 `VERIFICATION RUN ONLY`；这些只说明运行有效，不证明缩减积分告警对生产模型无影响。本基准未验证全积分或 hourglass 控制，报告结论限缩在当前实际求解设置。
7. **环境**：第三方整合 ANSYS 2025 R2（v252），Mechanical 求解可用，MAPDL 直接求解许可阻塞与本基准无关；全部求解串行经项目 `SolverLease`。探针 `transport duration_s=621.8s` 包含共享租约及 Workbench 启动等待，非纯求解耗时。

## 9. 产物索引

本 lane 写入（均在授权写范围内）：
- `cases/_benchmarks/rectangular_cantilever/input/beam_100x12x12.step`（既有 `generate_geometry.py` 生成）
- `cases/_benchmarks/rectangular_cantilever/case.yaml`（契约，单材料/单固定面/单力/选择规则）
- `cases/_benchmarks/rectangular_cantilever/observed_inventory.json`（真实 Mechanical 盘点原件）
- `cases/_benchmarks/rectangular_cantilever/run_benchmark.py`（可复现 runner：`analytic` / `inventory` / `solve` / `probe` / `verify` / `verify-probe`）
- `cases/_benchmarks/rectangular_cantilever/mechanical_readback.py`（重开工程回读脚本，IronPython 2.7 / ASCII）
- `reports/G2_analytic_cantilever.md`（本报告）
- `reports/G2_analytic_cantilever_analytic.json|.log`
- `reports/G2_analytic_cantilever_inventory.json|.log`、`G2_analytic_cantilever_inventory_transport.json`
- `reports/G2_analytic_cantilever_resolution.json`（解析审计）
- `reports/G2_analytic_cantilever_result_m2p0_r01.json`、`..._m1p5_r01.json`、`..._m1p0_r01.json`
- `reports/G2_analytic_cantilever_transport_m2p0_r01.json`、`..._m1p5_r01.json`、`..._m1p0_r01.json`
- `reports/G2_analytic_cantilever_probe_m1p0_r01.json`、`G2_analytic_cantilever_transport_probe_m1p0_r01.json`
- `reports/G2_analytic_cantilever_solve_m2p0_r01.log`、`..._solve_m1p5_r01.log`、`..._solve_m1p0_r01.log`、`..._probe_m1p0_r01.log`

原始证据在运行目录（不在工作区、不复制）：每个 tag 下 `journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、`results.json`、`results_after_update.json`、`DONE`、`proj\proj.wbpj`、`proj\proj_files\dp0\SYS\MECH\{solve.out,file.rst,ds.dat,file0.err,...}`。`inv01` 仅有盘点产物（`inventory.json`、`mech_status.txt`、`DONE`、`proj`），不包含求解结果文件，属预期。

## 10. 下一步集成建议

1. 主代理可将本基准作为 G2“合同 → 几何盘点/选择解析 → 共享脚本生成器 → 真实 Workbench/Mechanical 求解 → 重开回读”闭环的解析正确性证据，与 `cantilever_static` 闭环基准并列引用；建议门限：最细网格标准 `max_total_deformation` 相对 EB/Timoshenko `≤1%`、支反力相对误差 `≤1e-6`、重开回读相对差 `≤1e-9`。
2. 报告中明确保留两点区分：`Total Deformation` 是位移模最大（比端面竖向挠度大约 `0.4%`）；最大等效应力未网格收敛，不应作为静力基准的通过判据。
3. 后续若把静力入口推广到任意 CAD/载荷，仍只应宣称本基准验证了单实体、单材料、单固定面、单 force 的当前范围；多材料、压力/力矩、热、模态、PSD/冲击需各自基准。
