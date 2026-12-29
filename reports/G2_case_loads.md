# G2 合同驱动静力载荷解析与真实基准（LANE G：重力 + 双力 + 压力）

- 日期：2026-12-17（Asia/Shanghai）
- 范围：仅新增文件；未修改 `static_resolver.py`、`mechanical_static_loads.py`、`workbench_batch.py`、契约或任何其他 lane/共享文件。
- 结论：**通过**。新增纯解析器把 `CaseSpec` + 真实 inventory 映射为 `MechanicalStaticLoadsSetup`（单固定支撑、单显式材料、重力、任意 ≥0 个 force、可选正整数 Pa pressure），新增夹具 `cantilever_loads_case` 通过共享 `run_workbench_mechanical_batch`（共享 `SolverLease`，无直接 RunWB2 调用）完成 1 次真实求解：`rc=0 / DONE / failed=False`，**40/40 项检查通过**，支反力与 `expected_support_reaction_N` 对上，最大变形/应力与既有 g05 原型证据逐位一致。

## 1. 新增文件

| 路径 | 内容 |
|---|---|
| `src/cae_auto/planning/static_loads_resolver.py` | 纯解析器：`ResolvedStaticLoadsCase`、`InvalidStaticLoadValue`、`build_static_loads_setup_from_case()`；复用 `static_resolver` 的 `resolve_body_selector` / `resolve_face_selector` 及错误类型，不触碰 I/O、不启动求解器。 |
| `tests/unit/test_static_loads_resolver.py` | 46 个离线单测（参数化展开后）。 |
| `tests/integration/run_case_loads_benchmark.py` | 夹具驱动的真实求解与验收脚本；每次用全新 `lane_g_case_loads_<tag>` 运行目录，写 resolution/transport/summary 证据。 |
| `cases/_benchmarks/cantilever_loads_case/case.yaml` | 新合同夹具：重力 + 两个 force + 一个 pressure，全部经 `selection_rules` 绑定。 |
| `cases/_benchmarks/cantilever_loads_case/input/Cantilever.stp`、`observed_inventory.json`、`mechanical_readback.py`、`PROVENANCE.md` | 自包含夹具：前三个文件逐字节复制自 `cantilever_static`（SHA-256 与来源见 PROVENANCE）；未新造几何或盘点数字。 |
| `reports/G2_case_loads_resolution.json` | 解析审计、setup 配置、启动前由合同/inventory 计算的预期值。 |
| `reports/G2_case_loads_transport.json` | 共享 runner 返回的传输结果（含 journal log）。 |
| `reports/G2_case_loads_summary.json` | 本次真实运行预期/实测/40 项检查/原始 `results.json`/g05 对照。 |
| `reports/G2_case_loads_run.log` | 真实运行完整 stdout/stderr。 |
| `reports/G2_case_loads_unit_lane_g.log`、`G2_case_loads_unit_baseline_plus_lane_g.log`、`G2_case_loads_unit_full.log`、`G2_case_loads_unit.log` | 离线测试日志（见第 3 节）。 |

原始运行证据目录（全新、未复用）：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/lane_g_case_loads_g01`，保留 `journal.wbjn`、`mech_setup.py`、`mech_readback.py`、`journal_log.txt`、`results.json`、`results_after_update.json`、`mech_status.txt`、`DONE` 与原生工程 `proj\proj.wbpj`。

## 2. 解析器合同

```python
resolved = build_static_loads_setup_from_case(
    case,                 # CaseSpec
    inventory,            # 真实 Mechanical 1.0 inventory
    element_size_mm=2.0,
    result_prefix="static_loads",
)
# resolved.setup     -> MechanicalStaticLoadsSetup（已调用 validate()）
# resolved.active_body_ids -> tuple[int, ...]
# resolved.audits    -> 材料实体、固定支撑、随后按 case.loads 顺序每个载荷一条 SelectionAudit
```

支持与显式失败：

- **固定支撑**：必须恰好 1 个 `fixed` 条目，target 经 `selection_rules` 解析为面 ID。
- **材料**：必须恰好 1 个 material 且 `properties` 显式给出 E/nu/rho；按 `material.target` 解析出活动实体（单材料可覆盖多个实体），生成 `SingleMaterialOverride`，`label` 优先用 ASCII ≤64 的 `grade`，否则回退为 `case_id` 清洗后的 ASCII `<stem>_mat1`。缺 properties 抛 `MissingExplicitMaterialProperties`，多材料抛 `UnsupportedStaticScope`。
- **force**：0..N 个，每个 target 独立经 `selection_rules` 解析；不合并同面载荷（g03 两力叠加语义保留），向量原样传给 `ForceLoad`。
- **pressure**：0..N 个，`value_Pa` 必须有限且 **> 0**，映射为 `PressureLoad(face_ids, magnitude_Pa=value_Pa)`；`<= 0` 抛 `InvalidStaticLoadValue`（负压/吸力未验证）。
- **gravity**：可选；`direction` 为**物理拉拽方向**，本解析器原样传给 `GravityLoad`，由 `GravityLoad.acceleration_vector_m_s2()` 归一化并乘 `acceleration_m_s2`；未做任何预先取反。至少需要 gravity/force/pressure 之一，否则抛 `UnsupportedStaticScope`。
- **作用域失败**：`thermal` / `bolts` / `random_vibration` / `shock` 一起列名抛 `UnsupportedStaticScope`；`moment` 等非 force/pressure 载荷在解析前显式拒绝；支撑数 ≠1 显式拒绝；缺 `selection_rules` 抛 `MissingSelectionRule`；不存在的面/实体或规则类型不匹配抛 `SelectionResolutionError`。
- **新增交叉校验**：所有 fixed/force/pressure 选中的面必须属于解析出的活动实体，否则抛 `SelectionResolutionError`（避免选到后续被抑制的实体上而静默丢失载荷）。
- `MechanicalStaticLoadsSetup.validate()` 校验非法 `element_size_mm` / `result_prefix` / 载荷对象。

### 重力语义核对（实测证据）

- 模块文档与 g01/g02/g05 实测：v252 的 EarthGravity 原始字段 `X/Y/ZComponent.Output` 读回值是实际物理加速度向量的**相反数**；生成脚本在写 ACT 字段时取负。例如物理 `-Y` 9.80665 时 `requested_acceleration_vector_m_s2=[0,-9.80665,0]`、`stored_field_outputs=[0,+9.80665,0]`、`Direction="NegativeYAxis"`、可见属性 `YComponent="-9.80665 [m sec^-1 sec^-1]"`，支反力 `+0.3252498223801721 N`（g01，理论 `m*g=0.32524980551165966 N`，相对误差 5.186e-8）。
- g03 两 Force（40 N + 60 N，+Y）实测 `reaction_y=-100.000000499 N`；g04 面 361 20000 Pa 实测 `reaction_z=+9.999999839 N`（理论 +10 N）；g05 组合实测 `(8.80e-7, -99.674753192, +10.000002577) N`，对理论 `(0, -99.674750194, +10.0) N` y 相对误差 3.008e-8。
- 因此解析器保持物理方向语义，脚本生成保持 `GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]`；单测同时断言非单位方向 `(0,-3,4)` 被 `GravityLoad` 归一化为 `(0,-6,8)`（a=10）且 ACT 存储值反号 `(0,6,-8)`。

## 3. 离线测试

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
$py='G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe'
& $py -X utf8 -m pytest tests/unit/test_static_loads_resolver.py -q
# 46 passed in 0.18s
& $py -X utf8 -m pytest tests/unit/test_contract.py tests/unit/test_materials_import.py tests/unit/test_mechanical_static.py tests/unit/test_mechanical_static_loads.py tests/unit/test_mechanical_thermal.py tests/unit/test_modal_random.py tests/unit/test_runtime.py tests/unit/test_static_resolver.py tests/unit/test_static_loads_resolver.py -q
# 231 passed in 0.40s
& $py -X utf8 -m pytest tests/unit -q
# 505 passed, 3 failed in 0.71s
```

- 新单测覆盖：真实夹具解析（active body 1、fixed 368、两 force 362 向量 40/60 N、pressure 361/20000 Pa、gravity、材料覆盖参数、prefix）；审计顺序与越界规则；重力物理方向/非单位方向归一化/ACT 取反/生成脚本物理向量；仅有重力、仅有压力、无重力多力、多压力顺序、零 force；无载荷+无重力拒绝；压力 0/负值拒绝；moment/thermal/bolts/random_vibration/shock 显式拒绝；多支撑/缺支撑、多材料、仅牌号缺 properties 拒绝；四类 selector 缺规则、未知面/实体、规则类型不匹配拒绝；面落在未激活实体拒绝（fixed/force/pressure 三路）；单材料多活动实体允许；label 回退（非 ASCII、超长、含 `-`/`.` 的 case_id、64 字符 ASCII 保持）；非法 prefix/element_size；生成脚本 ASCII/可编译/数值嵌入；基于 setup 的 `sum_force_vectors_N` + `expected_gravity_body_force_N` + `expected_support_reaction_N` 平衡算术。
- **全量套件说明**：`tests/unit` 当前由并行 lane 持续增补；本次采集时 `test_multimaterial_resolver.py` 的 3 个失败已消失，剩 `tests/unit/test_thermal_resolver.py` 3 个失败（`test_rendered_body_script_uses_verified_field_output_api`、`test_face_heat_source_multiple_faces_on_one_body_are_allowed`、`test_zero_or_negative_or_nonfinite_power_is_rejected`），属其他 lane 写入范围，未修改；日志为 `reports/G2_case_loads_unit_full.log`。Lane G 新测试与原始 8 个单测文件合计 231 全部通过（`G2_case_loads_unit_baseline_plus_lane_g.log`）。

## 4. 夹具与真实求解结果

### 4.1 新夹具 `cantilever_loads_case`

- 模型：`input/Cantilever.stp`（mm），inventory 与 `cantilever_static` 相同（复制，SHA-256 `5520eac0…`）；活动体 `body:beam` → `[1]`。
- 材料：`STEEL-LIKE-200GPA`，显式 `E=200000000000 Pa`、`nu=0.3`、`rho=7850 kg/m³`（与模型默认 Structural Steel 数值一致，用于与 g05 对照）。
- 固定：`face:F_fixed` → `body_extreme_centroid` body 1 / X min → 面 **368**。
- 力：两个 `force` 都选 `face:F_tip` → X max → 面 **362**，`vector_N` 分别为 `[0,40,0]`、`[0,60,0]`。
- 压力：`face:F_pressure` → Z max → 面 **361**，`value_Pa: 20000.0`（正压）。
- 重力：`direction: [0,-1,0]`、`acceleration_m_s2: 9.80665`。
- 元素尺寸 `2.0 mm`，`result_prefix="case_loads"`。

### 4.2 命令与传输

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 tests\integration\run_case_loads_benchmark.py g01 2>&1 | Tee-Object -FilePath reports\G2_case_loads_run.log
```

- 运行目录：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/lane_g_case_loads_g01`（全新）。
- `rc=0 timed_out=False done=True failed=False duration_s=162.984`；journal：setup 60.6 s、总 `DONE in 71.3s`；`mech_status.txt=OK`；`results.json` 与 `results_after_update.json` 均生成；原生 `proj\proj.wbpj` 已保存。退出后未遗留本 lane 进程。

### 4.3 预期值（启动求解前由合同 + inventory 计算）

| 项目 | 数值 |
|---|---|
| 活动体体积（inventory `volume_raw`，mm 模型） | `4224.999999339584 mm³` → `4.224999999339584e-6 m³` |
| 质量 `rho*V` | `0.03316624999481574 kg` |
| 重力体力 `m*a` | `(0, -0.3252498055116597, 0) N` |
| 两力之和 | `(0, 100.0, 0) N` |
| 压力合力 | `(0, 0, -10.0) N` |
| 预期支反力 `-sum(applied)` | `(0, -99.67475019448834, +10.0) N`，模 `100.17512578646284 N` |

压力合力依据（inventory schema 1.0 **没有面法向**，因此只做经断言的夹具级推导，而非通用法向计算）：面 361 是体 1 唯一位于最大 Z 平面的面（体顶点最大 `z=12.500000186264499`，该面质心 `z=12.5`，容差 1e-6 内唯一）；`area_raw=500 mm² = 5e-4 m²`，顶面 4 个顶点包围面积 `499.999996 mm²` 与面面积一致；封闭实体顶面外法向为 `+Z`，正压向内推 `-Z`，故合力 `(0,0,-P*A)=(0,0,-10.0) N`。压力推 -Z 的符号另有 g04/g05 真实求解证据（支反力 +Z ≈ +10 N）。完整依据见 `reports/G2_case_loads_resolution.json` 与 `summary.json` 的 `expected.pressure_resultant_basis`。

### 4.4 实测值（`results.json`，重开工程回读一致）

| 项目 | 实测 | 对照 |
|---|---|---|
| `reaction_x` | `+8.795527293159466e-07 N` | 预期 0；绝对误差 `8.796e-7 N` |
| `reaction_y` | `-99.67475319243461 N` | 预期 `-99.67475019448834 N`；相对误差 `3.0077e-8` |
| `reaction_z` | `+10.000002577416549 N` | 预期 `+10.0 N`；相对误差 `2.5774e-7` |
| `reaction_total` | `100.17512902672544 N` | 预期模 `100.17512578646284 N`；相对误差 `3.2346e-8` |
| `max_total_deformation` | `9.25206439764284e-05 m` | 非零有限；与 g05 相对差 `0.0` |
| `max_equivalent_stress` | `95671233.86073157 Pa` | 非零有限；与 g05 相对差 `0.0` |
| 质量回读 `active_body_masses[0]` | `0.03316624999481573 kg` | 与 `rho*V` 相对误差 <1e-15 |

载荷/材料/持久化回读：

- `material_mode="modified_single_material_in_place"`；`requested_label="STEEL-LIKE-200GPA"`；`workbench_material="Structural Steel"`；读回 `E=200000000000.0 Pa`、`nu=0.3`、`rho=7850.0 kg/m³`。
- `gravity`：`act_constructor="AddEarthGravity"`、`requested_acceleration_vector_m_s2=[0.0,-9.80665,0.0]`、`stored_field_outputs=[-0.0,9.80665,-0.0]`、`Direction="NegativeYAxis"`、可见 `YComponent="[-9.80665 [m sec^-1 sec^-1]]"`；重开工程含 `child_EarthGravity`。
- `force_load_count=2`：两条均 `face_ids=[362]`，`requested_vector_N` 为 `[0,40,0]`/`[0,60,0]`，字段回读 `"40 [N]"`/`"60 [N]"`；重开工程含 `child_Force`、`child_Force_2`。
- `pressure_load_count=1`：`face_ids=[361]`、`requested_magnitude_Pa=20000.0`、`field_output_readback.Magnitude=["20000 [Pa]"]`、`visible_magnitude_readback="[20000 [Pa]]"`；重开工程含 `child_Pressure`。
- 重开回读 `results_after_update.json` 含 `value_TotalDeformation`、`value_EquivalentStress`、`reaction_x/y/z`（`8.7955272931594664E-07 [N]`、`-99.674753192434608 [N]`、`10.000002577416549 [N]`）以及 `child_FixedSupport`、`child_Solution`；与 `results.json` 一致。
- `checks`：**40/40 全部为 True**（选择/材料/质量/重力符号/两力记录/压力记录/支反力分量/支反力模/有限非零/重开工程持久化/g05 对照）。见 `reports/G2_case_loads_summary.json` 的 `checks`。

## 5. 局限与未验证项

- **面法向缺失**：inventory schema 1.0 只记录 `id/area_raw/centroid_raw`，无单位法向；解析器只负责把 pressure 映射到面 ID 与正压值，不计算压力合力。本基准只对“单个 pressure 作用于闭实体唯一最大 Z 平面顶面”做夹具级断言推导；任意曲面/多面/带符号压力的解析合力需要 inventory 增补法向或由调用方显式提供，当前未实现也未验证。
- **单材料就地覆盖**：`SingleMaterialOverride` 只支持所有活动体共享同一既有材料；不能给不同实体分配不同材料。显式 E/nu/rho 必须齐全，牌号库/温度相关属性未实现。
- **约束与载荷范围**：恰好一个 FixedSupport（面 ID 列表）；全局均匀 EarthGravity 作用于全部活动体（不支持按体选择或局部坐标系/旋转加速度）；仅正向法向压力（负压/吸力拒绝）；moment/thermal/bolts/random_vibration/shock 全部拒绝。生成器支持任意多个 force/pressure，但真实证据覆盖 2 个 force + 1 个 pressure（g03/g04/g05 及本次 g01）；未单独实测 >1 个 pressure 对象或零 force 组合的真求解。
- **验证性质**：支反力是全局静力平衡检查（网格无关的守恒量），不是闭式挠度/应力解析解验证；变形/应力与 g05 原型同值只说明可重复性与材料覆盖一致（g05 为模型默认钢，本次为等值显式覆盖），不构成独立物理正确性证明，也未做网格收敛。
- **环境**：第三方整合 ANSYS 2025 R2 v252；Mechanical 求解许可本次可用，未绕过许可；直接 MAPDL 许可问题与本 lane 无关。所有 ANSYS 启动均经共享 `run_workbench_mechanical_batch` 的 `SolverLease`。
- **并行 lane 状态**：全量单测当前 505 passed / 3 failed，3 个失败在 `tests/unit/test_thermal_resolver.py`（其他 lane 文件/实现，不在 Lane G 写范围，未改动）。Lane G 自身 46/46 及原始 8 个单测文件 + Lane G 的 231 项全绿。

## 6. 给 lead 的集成说明

1. 集成时直接从模块导入（本次未改 `planning/__init__.py`）：
   ```python
   from cae_auto.planning.static_loads_resolver import (
       ResolvedStaticLoadsCase, InvalidStaticLoadValue, build_static_loads_setup_from_case,
   )
   resolved = build_static_loads_setup_from_case(case, inventory, element_size_mm=2.0, result_prefix="case_loads")
   script = render_mechanical_static_loads_setup(resolved.setup)
   ```
   随后把 `script` 与夹具 `mechanical_readback.py` 交给 `run_workbench_mechanical_batch` 即可；异常均继承现有 `StaticMappingError(ValueError)` / `UnsupportedStaticScope` / `MissingExplicitMaterialProperties` / `MissingSelectionRule` / `SelectionResolutionError`，便于统一捕获。`InvalidStaticLoadValue` 是本模块新增的 `StaticMappingError` 子类。
2. 预期支反力用既有纯函数链：`sum_force_vectors_N(setup.forces)` + `expected_gravity_body_force_N(mass_kg, setup.gravity)` + `expected_support_reaction_N(..., pressure_resultant_N=...)`。质量需按 `case.model.units` 换算 `volume_raw`（mm→m³ 乘 1e-9）后乘 `setup.material.density_kg_m3`；**压力合力需由调用方/增补后的 inventory 法向提供**，本解析器不猜法向。
3. 回归入口：`pytest tests/unit/test_static_loads_resolver.py -q`（46 项离线）与 `python tests/integration/run_case_loads_benchmark.py <fresh_tag>`（真实基准；每次新 tag，绝不复用运行目录）。
4. 后续若要覆盖更一般压力：优先扩展 inventory 记录每个面的单位法向与面积，解析层再实现 `pressure_resultant = -sum(P_i * A_i * n_i)`；本轮未改共享 inventory/生成器，只在基准脚本中做了夹具级几何断言。
