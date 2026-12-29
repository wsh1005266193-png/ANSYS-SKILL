# G3 `case.yaml` → Modal/Random Vibration 真实基准报告（Lane J）

- 日期：2026-12-17（Asia/Shanghai）
- 结论：**通过（受控范围内 73/73 检查全部通过，真实 ANSYS Mechanical 求解）**
- 真实运行目录：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/j_rv_case/j02`
- 环境：第三方整合 ANSYS 2025 R2（v252）。所有真实启动均经 `cae_auto.ansys.run_workbench_mechanical_batch`（内部 `SolverLease` 单机互斥锁）；未直接调用 RunWB2，未调用 MAPDL，未绕过/修改许可。求解日志无 `VERIFICATION RUN` 标记。
- 范围声明：本轮只证明了“新的 `case.yaml` 经 resolver → renderer → 真实 Workbench/Mechanical 求解 → 读回校验”的窄范围闭环；不把同环境结果当作独立物理正确性证明。

## 1. 本轮实现与改动

| 类别 | 文件 | 说明 |
|---|---|---|
| 新增 resolver | `src/cae_auto/planning/modal_random_resolver.py` | 纯函数 `build_modal_random_setup_from_case(case, inventory, *, element_size_mm, maximum_modes=6, outputs=..., linearity_scale_factor=4.0, result_prefix=None)` → `ResolvedRandomVibrationCase(setup, active_body_ids, audits, assumptions)`；复用 `static_resolver` 的 `resolve_body_selector` / `resolve_face_selector` / `SelectionAudit` |
| 兼容扩展 | `src/cae_auto/ansys/modal_random.py` | `ModalRandomSetup` 新增可选 `material: SingleMaterialOverride \| None = None`（默认 `None` 保持原默认材料行为）；setup 脚本新增 `configure_material(model)` 原地改写唯一既有材料并 `GetAsDictionary()` 校验；readback 增加 `materials_json` / `material_count` |
| 新夹具 | `cases/_benchmarks/rv_case/case.yaml`、`input/Cantilever.stp`、`observed_inventory.json` | 新 `case.yaml`；几何与盘点为 `cantilever_static` 的同哈希副本（SHA-256 一一比对一致） |
| 单测 | `tests/unit/test_modal_random_resolver.py`（新增，36 项）、`tests/unit/test_modal_random.py`（原有 49 项 + 新增 8 项材料测试 = 57 项） | 见第 6 节 |
| 集成基准 | `tests/integration/run_case_rv_benchmark.py`（新增） | 读 YAML → 解析选择器 → 渲染脚本 → `run_workbench_mechanical_batch`（模板 `Random Vibration`）→ 校验 → 写 `G3_case_rv_*` |
| 报告/证据 | `reports/G3_case_rv_benchmark.md`、`G3_case_rv_resolution.json`、`G3_case_rv_transport.json`、`G3_case_rv_metrics.json`、`G3_case_rv_run.log`、`G3_case_rv_unit_tests.txt`、`G3_case_rv_lane_unit_tests.txt` | 本轮产物 |

未修改 `static_resolver.py`、contract models、runner（`workbench_batch.py`）、`planning/__init__.py` 或其他 lane 文件。初始基线单测为 `177 passed`；本轮完成时共享工作区全量单测为 `573 passed`（其他 lane 同期新增了测试/代码）。

## 2. 契约映射规则（case.yaml → ModalRandomSetup）

| 契约输入 | 处理 | 未支持/非法输入时的行为 |
|---|---|---|
| `model.file` / `model.units` | 由 `load_case_file` 解析相对路径并校验 STEP 存在；夹具为 `units: mm` | `units: m` 未另做换算验证；`element_size_mm` 始终按 Mechanical 的 mm 传入 |
| `materials` | 必须恰好 1 条；必须有显式 `properties(E/ν/ρ)`；映射为 `SingleMaterialOverride`（`grade` 作 ASCII 标签，否则回退 `<case_id>_mat1`）；求解脚本将导入模型唯一既有材料原地改写并读回校验 | 多材料 → `UnsupportedRandomVibrationScope("单材料")`；仅 `grade` 无 properties → `MissingRandomMaterialProperties` |
| `materials[0].target` | `resolve_body_selector`（`body_ids` / `body_name` / `body_extreme_centroid` 等既有规则）；解析结果必须恰好 1 个活动体 | 0 个或多个实体 → `UnsupportedRandomVibrationScope("单个活动体")`；缺规则 → `MissingSelectionRule` |
| `supports` | 必须恰好 1 条 `type: fixed`；`resolve_face_selector` 解析固定面；额外交叉检查固定面的 `body_index` 必须属于活动体 | 多/零条 → `UnsupportedRandomVibrationScope`；固定面不属于活动体 → 拒绝；缺规则/不存在 ID/规则类型不匹配 → `MissingSelectionRule` / `SelectionResolutionError` |
| `random_vibration.direction` | `X/Y/Z` 原样映射为模块轴名 `X/Y/Z`（`+Y` 对应 `YAxis`） | `-X/-Y/-Z` 显式拒绝（PSDGAcceleration 只验证了正轴，不能静默去掉负号） |
| `random_vibration.reference` | 契约已限定 `Literal["base"]`；按基础激励处理，PSD 绑定到固定支撑 | 其他取值在契约层即被拒绝 |
| `random_vibration.psd` | 逐点 `frequency_Hz → PSDPoint.frequency_hz`、`psd_g2_Hz → PSDPoint.level_g2_per_hz`；频率递增已由契约校验；`PSDPoint` 要求幅值 > 0 | 0 幅值 → `UnsupportedRandomVibrationScope("psd[i]...严格正")` |
| `random_vibration.damping_ratio` | **任何非空值都拒绝**（包括 0.01）；模板随机振动默认阻尼为求解日志实测 1%，不是由求解 API 参数化设置的，不能假装按用户值生效 | `UnsupportedRandomVibrationScope`，消息含 `damping_ratio` 与“尚未参数化” |
| `shock` | 任意 `kind`（srs / time_history / psd）非空即拒绝 | `UnsupportedRandomVibrationScope`，消息含 `shock` |
| `loads` | 必须为空（基础随机振动不叠加静力/工作载荷） | 非空 → 拒绝（`loads(n)`） |
| `gravity` / `thermal` / `bolts` | 必须为 `None` / 空列表 | 非空 → 拒绝，并在同一条错误中列出所有不支持字段 |
| 未在 `damping_ratio` 等之外的其他求解参数 | `maximum_modes`、`linearity_scale_factor`、`outputs`、`result_prefix` 由调用方传入（基准取 6、4.0、两种输出、`cantilever_case_rv`）；`result_prefix` 缺省由 `case_id` 清洗为 `rv_<sanitized>` | 非法 `outputs` → `ModalRandomMappingError`；其余非法值由 `ModalRandomSetup.validate()` 抛 `ValueError` |
| `requested_metrics` | 作为报告层元数据接收，不映射为求解器设置 | 记录在案，不声称已实现其解释 |

夹具 `case.yaml` 核心内容：

```yaml
schema_version: "1.0"
case_id: cantilever_modal_rv_case
model: {file: input/Cantilever.stp, units: mm}
materials:
  - target: "body:beam"
    grade: "AL-LIKE-E70"
    properties: {youngs_modulus_Pa: 7.0e10, poisson_ratio: 0.33, density_kg_m3: 2700.0}
supports:
  - {type: fixed, target: "face:F_fixed"}
random_vibration:
  direction: Y
  reference: base
  psd:
    - {frequency_Hz: 20.0, psd_g2_Hz: 0.01}
    - {frequency_Hz: 20000.0, psd_g2_Hz: 0.01}
selection_rules:
  "body:beam": {mode: body_name, names: ["Base|Cantilever"]}
  "face:F_fixed":
    {mode: body_extreme_centroid, bodies: [1], axis: X, side: min, tolerance_raw: 1.0e-6, min_area_raw: 100.0}
```

选择器解析证据（`G3_case_rv_resolution.json`）：

- `body:beam`（`body_name`）→ 候选 2 个实体，唯一解析到索引 `1`（`Base|Cantilever`），抑制非活动体 `0`。
- `face:F_fixed`（`body_extreme_centroid`, bodies `[1]`, axis `X`, side `min`, tolerance `1e-6`, `min_area_raw 100`）→ 6 个候选面，最小质心 X=`-50.0`，唯一选中面 ID `368`（面积 `125.0`）。
- 材质 `AL-LIKE-E70`：`E=70 000 000 000 Pa, ν=0.33, ρ=2700 kg/m³`（与 `cantilever_static` 同一夹具铝合金假设属性）。

## 3. 真实运行与传输证据

命令（Python 3.11 venv；PYTHONUTF8=1；PYTHONPATH 指向 `src`）：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  tests\integration\run_case_rv_benchmark.py j02
```

结果：

- `returncode=0, timed_out=False, done=True, failed_marker=False`
- `duration_s=251.954`（包含等待其他 lane 共享 ANSYS 租约的时间）；Workbench journal 本身 `DONE in 75.8s`（`setup completed in 65.9s`）。
- 求解器实际耗时：`scaled` 13.278 s，`baseline` 7.839 s。
- `mechanical_error.txt` 不存在，`mech_status.txt=OK`；`results.json` 中 `setup_complete="1"`；`results_after_update.json` 中 `readback_status="OK"`、`analysis_count="2"`。
- 最终 kernel 日志 `...\j02\proj\proj_files\dp0\SYS\MECH\solve.out` 与 `solve_out_rv_baseline.txt` 逐字节一致（SHA-256 相同）；模态日志快照与 `...\SYS-1\MECH\solve.out` 一致。
- 三个求解日志（模态、4× RV、1× RV）均含 `RUN COMPLETED`，均不含 `VERIFICATION RUN` / `VERIFICATION RUN ONLY`。
- 本 lane 运行进程查询（命令行含 `j_rv_case\j02` 的 `RunWB2.exe / AnsysWBU.exe / Ansys252.exe / MAPDL.exe`）结果为 0 个；租约由 runner 自动释放（之后其他 lane 按序获得租约）。
- 原生工程已保存：`proj\proj.wbpj` 60,242 B；`proj\proj_files\dp0\global\MECH\SYS.mechdb` 6,883,400 B；模态结果 `SYS-1\MECH\file.rst` 4,980,736 B；随机振动结果 `SYS\MECH\file.rst` 1,703,936 B；`SYS\MECH\file.psd` 65,536 B；另有 6 阶 `.mode`/子步 `.rst` 文件。

### 首轮 j01 审计（验证器键名缺陷，不是求解失败）

- `j01` 同样真实求解成功，且数值与 `j02` 完全一致；但首版验证器写了 `readback.get("spectrum_fixed_support_state")`，实际固定支撑挂在 Modal 分析上，readback 对应键为 `modal_fixed_support_state`，而 RV 侧证据是 `spectrum_psd_boundary_condition="Fixed Support"`。因此 `j01` 为 72/73 检查通过、退出码 4。
- 修正验证器该键名后，使用**全新运行目录 j02** 重新真实求解并通过 73/73。j01 的原始日志/指标已保留为 `reports/G3_case_rv_run_j01_support_readback_key_check.log` 与 `reports/G3_case_rv_metrics_j01_support_readback_key_check.json` 供审计。
- 两次真实运行（j01/j02）的 6 阶频率以及 1×/4× 的位移、应力数值完全相同；日志文件哈希不同仅来自时间戳/会话细节。

## 4. 真实数值结果（j02）

### 4.1 与既有 G3 默认材料基准的对照

| 项目 | 旧 G3 r02（导入默认 Structural Steel） | 本轮 j02（YAML 显式 AL-LIKE-E70） |
|---|---:|---:|
| 材料 E [Pa] | 200,000,000,000 | 70,000,000,000 |
| 材料 ν | 0.30 | 0.33 |
| 材料 ρ [kg/m³] | 7,850 | 2,700 |
| 活动体 / 固定面 / 方向 | 1 / 368 / +Y | 1 / 368 / +Y |
| 网格尺寸 [mm] | 2.0 | 2.0 |
| 最大模态数 | 6 | 6 |
| PSD 表 | 20→20000 Hz 平谱 0.01 g²/Hz | 同左 |
| 模态频率首阶 [Hz] | 723.7238001822 | 733.7152680967 |
| 1× 1σ 沿 Y 位移最大值 [m] | 4.826404619961977e-06 | 4.7817311497055925e-06 |
| 4× 1σ 沿 Y 位移最大值 [m] | 9.652809239923954e-06 | 9.563462299411185e-06 |
| 1× 1σ 等效应力最大值 [Pa] | 5385393.5 | 1886568.625 |
| 4× 1σ 等效应力最大值 [Pa] | 10770787.0 | 3773137.25 |

相对旧基准：位移 −0.926%，应力 −64.97%（材料 E 降为 35%，应力随之显著降低是合理的；频率与 E/ρ 的平方根同向微增）。**不能把两者直接相减当作“重复性误差”**：材料输入本身已改变；重复性结论来自 j01 与 j02 两次 AL 材料运行数值完全一致。

### 4.2 材料原地改写与持久化读回

- 改写前从求解 API 读回：`workbench_material="Structural Steel"`, `E=200,000,000,000 Pa`, `ν=0.30`, `ρ=7,850 kg/m³`。
- 改写后 `results.json`：`material_mode="modified_single_material_in_place"`, `material_applied={E: 70,000,000,000, ν: 0.33, ρ: 2700}`，`material_requested_label="AL-LIKE-E70"`。
- 保存/更新后的 `results_after_update.json`：`material_count="1"`，`materials_json` 仍为 `E=70,000,000,000, ν=0.33, ρ=2700`（名称保持导入默认 `Structural Steel`，因为采用原地编辑，不新建材料）。

### 4.3 六阶模态频率与材料缩放检查

| 阶次 | 旧 G3 默认材料 [Hz] | 本轮 AL [Hz] | 新/旧比值 | 相对预测 √((E/ρ)new/(E/ρ)old) 偏差 |
|---:|---:|---:|---:|---:|
| 1 | 723.7238001822 | 733.7152680967 | 1.013806 | 0.5004% |
| 2 | 1761.800913656 | 1774.988333389 | 1.007485 | 0.1262% |
| 3 | 4240.101660487 | 4298.832430144 | 1.013851 | 0.5049% |
| 4 | 4531.836172286 | 4535.865652481 | 1.000889 | 0.7800% |
| 5 | 8653.065596150 | 8796.302878078 | 1.016553 | 0.7728% |
| 6 | 9433.784783346 | 9463.100308535 | 1.003108 | 0.5601% |

- 预测比值 `sqrt((70e9/2700)/(200e9/7850)) = 1.0087579454916786`；六阶比值最大偏差 0.78% < 2% 门限，各阶方向一致（均随材料变化而移动），且模态频率全部为正、严格递增。
- 偏差随阶次不同（0.13%–0.78%）符合 ν 从 0.30→0.33 引起剪切/扭转刚度相对变化对各振型影响不同的预期；这只是材料缩放的一致性强校验，**不是独立解析解验证**。
- 随机振动日志报告的 6 个使用频率与模态日志前 1e-4 相对误差内一致（`[733.715, 1774.99, 4298.83, 4535.87, 8796.3, 9463.1]`）。

### 4.4 1σ 响应与 PSD 线性缩放

| 输出 | 1× PSD（baseline，最终保存状态） | 4× PSD（scaled） | 比值 4×/1× | 理论 √4 | 相对误差 |
|---|---:|---:|---:|---:|---:|
| 沿 Y 1σ `DirectionalDeformation` 最大值 [m] | 4.7817311497055925e-06 | 9.563462299411185e-06 | 2.0 | 2.0 | 0.0 |
| 1σ `EquivalentStressPSD` 最大值 [Pa] | 1886568.625 | 3773137.25 | 2.0 | 2.0 | 0.0 |

- 单位读回完整：`m`、`Pa`；四个最大值均为有限正数，不是假零。
- 读回 `results_after_update.json` 中 `DirectionalDeformation_maximum=4.7817311497055925E-06 [m]`、`EquivalentStressPSD_maximum=1886568.625 [Pa]`，与求解时数值一致到 `1e-6` 相对门限（实际相等）。
- 求解日志独立证明输入被缩放：`PSDVAL = 0.40000E-01 0.40000E-01`（4×）与 `PSDVAL = 0.10000E-01 0.10000E-01`（1×）；`PSDFRQ = 20.000 20000.`。
- 读回 PSD 表仍为 1× 的 `[0.01 [gravity gravity Hz^-1], 0.01 [gravity gravity Hz^-1]]`；最终工程状态为 1×。

### 4.5 求解日志中的模型事实与限制标记

- `PSD TYPE FOR TABLE NUMBER 1 IS ACCG`：基础加速度 PSD。
- `PSD INTEGRATION WILL BE PERFORMED IN CLOSED FORM`。
- `USE ALL MODES FROM THE MODAL ANALYSIS`。
- `DAMPING RATIO = 0.0100` 与 `MODAL DAMPING RATIO . . . . . . . . . . . . 0.10000E-01`：本次实际使用 **1% 模板默认阻尼**。
- 两轮求解后 `Modal.Solution` / `RandomVibration.Solution` / 两个分析状态均为 `Solved`；最终保存状态仍为 `Solved`，方向 `YAxis`，边界 `Fixed Support`。
- 网格尺寸设置为 `2.0 mm`；`mesh_statistics={}`（本次 ACT API 未返回节点/单元计数，不能据此声称网格收敛）。

## 5. 与计划/旧基准的关系

- 旧 `G3_modal_random_metrics.json`（r02，64/64 检查通过）用于：同一夹具/网格下的**材料缩放一致性对照**与 j01/j02 重复性外部参照；没有修改该报告或旧运行目录。
- 计划中的“随机振动默认 2% 阻尼 + 1%/3%/5% 敏感性”**未实现**；本轮模板默认实测为 1%，且任何 `damping_ratio` 输入都会被 resolver 明确拒绝，而不是静默按 2% 或 1% 处理。
- 计划中的统一 DAG/runner 集成不在本 lane 范围；`planning/__init__.py` 未改动（避免超出写权限）。主代理集成时需导出新模块符号；注意本模块异常名为 `MissingRandomMaterialProperties`，避免与 `static_resolver.MissingExplicitMaterialProperties` 重名。

## 6. 单测与回归

- `tests/unit/test_modal_random_resolver.py`：**36 passed**，覆盖：
  - 夹具 YAML 解析到真实 ID（body 1、face 368）、PSD 映射、材料覆盖、审计明细、`to_dict()`；
  - X/Y/Z 正轴映射与 −X/−Y/−Z 显式拒绝；0 PSD 幅值拒绝；damping_ratio（0.01/0.02/0.05）拒绝；
  - shock 三种 kind 拒绝；loads（force/pressure）/gravity/thermal/bolts 拒绝；多不支持字段同时报出；
  - 缺 `random_vibration`、多材料、仅有牌号无 properties、回退标签、多活动体、固定面不属于活动体、support 数量、缺失/类型错误选择器；
  - prefix 清洗、显式参数透传、渲染脚本含材料覆盖与编译通过、非法 outputs 拒绝、夹具几何副本一致。
- `tests/unit/test_modal_random.py`：**57 passed**（原 49 + 8）。新增材料覆盖渲染、默认 `material=None` 向后兼容渲染、readback 材料快照、非法材料覆盖拒绝。
- 本 lane 两文件合计：`93 passed in 0.23s`（日志：`reports/G3_case_rv_lane_unit_tests.txt`）。
- 共享工作区全量：`573 passed in 0.80s`（日志：`reports/G3_case_rv_unit_tests.txt`；快照时间为 2026-12-17 约 15:53，其他 lane 仍在并行改动，数值以实际日志为准）。

## 7. 限制与未验证项（如实）

1. **模态截断 vs PSD 频带**：只请求/计算了 6 阶模态，最高计算频率约 9,463 Hz，而 PSD 频带到 20,000 Hz；日志 “USE ALL MODES FROM THE MODAL ANALYSIS” 指“使用所请求模态分析的全部 6 阶”，不表示覆盖完整频带。6 阶以上的高频贡献缺失，因此 1σ 响应是**截断模态基**结果，未达到全频带收敛，不能宣称工程精确响应。
2. **阻尼**：实际为模板默认 1%；`damping_ratio` 未参数化并一律拒绝；计划中的 2% 默认及 1%/3%/5% 敏感性未实现。
3. **材料**：只支持单材料、线性弹性、常物性，原地改写唯一导入默认材料（`Structural Steel` 名称保留）；不支持多材料分区、温度相关属性、塑性/疲劳；“AL-LIKE-E70” 是夹具假设属性而非标准牌号数据。
4. **网格**：单一 2 mm 尺寸；未做网格收敛/敏感性；本次 `mesh_statistics` 为空（API 未回传计数）。
5. **载荷与边界范围**：仅基础（base）随机振动。任何 shock（SRS/时间历程/PSD）、静力/压力/力矩载荷、重力、热、螺栓、预应力均拒绝；不支持多轴/互谱 PSD、零 PSD 幅值点、负方向；只允许单活动体、单条 fixed support 条目。
6. **单位**：夹具为 mm；未单独验证 `model.units: m` 的几何单位换算路径；`element_size_mm` 按 Mechanical 的 mm 直接设置。
7. **读回会话**：读回在同一 Workbench 会话完成保存/更新后执行，不是第二个冷启动 Workbench 重新打开 `.wbpj`；原生 `.wbpj/.mechdb` 已保存。
8. **旧基准回归**：旧 `run_modal_rv_benchmark.py` 未在本轮重跑真实求解；`ModalRandomSetup(material=None)` 默认路径通过单测与模板差异核对保证向后兼容。旧 `r02` 数值未受影响（文件未改）。
9. **环境**：第三方整合 ANSYS 2025 R2 v252；真实数值仅对本机本版本成立，同环境重复一致不等于独立物理正确性验证。

## 8. 产物索引

- 代码：`src/cae_auto/planning/modal_random_resolver.py`、`src/cae_auto/ansys/modal_random.py`（兼容扩展）
- 夹具：`cases/_benchmarks/rv_case/case.yaml`、`input/Cantilever.stp`、`observed_inventory.json`
- 单测：`tests/unit/test_modal_random_resolver.py`、`tests/unit/test_modal_random.py`
- 集成基准：`tests/integration/run_case_rv_benchmark.py`
- 报告/指标：`reports/G3_case_rv_benchmark.md`、`reports/G3_case_rv_resolution.json`、`reports/G3_case_rv_transport.json`、`reports/G3_case_rv_metrics.json`、`reports/G3_case_rv_run.log`
- 审计留存：`reports/G3_case_rv_run_j01_support_readback_key_check.log`、`reports/G3_case_rv_metrics_j01_support_readback_key_check.json`、`reports/G3_case_rv_unit_tests.txt`、`reports/G3_case_rv_lane_unit_tests.txt`
- 原始运行：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/j_rv_case/j02`（正式通过）、`j01`（首次真实求解，验证器键名修正前，数值相同）
