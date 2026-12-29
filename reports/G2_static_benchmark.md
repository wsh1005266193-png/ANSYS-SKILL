# G2 首个真实静力闭环报告

- 日期：2026-12-17（Asia/Shanghai）
- 路线：`RunWB2.exe -B -R journal.wbjn` → Workbench 导入 STEP、共享 Geometry → Mechanical gRPC/ACT 建模求解 → Workbench Update/保存 → 重新打开后回读
- 结论：**通过（受控基准，不是生产通用求解器）**
- 真实运行目录：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/cantilever_static/r02`
- 传输器证据：`G2_static_benchmark_transport.json`

## 1. 本轮实现

- `src/cae_auto/ansys/runtime.py`
  - 从 `AWP_ROOT252` 定位 ANSYS，不硬编码版本根路径；
  - 单机求解互斥租约 `SolverLease`（文件锁 + 持有者/PID/UTC 时间，不自动打破活锁）。
- `src/cae_auto/ansys/workbench_batch.py`
  - 生成 IronPython 2.7 兼容的 Workbench 批处理 journal；
  - 自动把几何复制到 ASCII 运行目录（规避中文路径导入问题）；
  - 创建分析系统、导入几何、`CreateSharesConnection` 共享、发送 Mechanical setup 脚本；
  - Mechanical 状态必须为 `OK` 且 journal 写 `DONE`，失败写 `FAILED`；
  - Workbench `Update` 后发送 readback 脚本并检查回读结果，不把“进程退出 0”当成求解成功。
- `tests/integration/run_static_benchmark.py`
  - 真实调用上述传输器运行受控夹具；
  - 解析数值，检查旧 m0 参考复现和支反力平衡。

受控夹具脚本 `cases/_benchmarks/cantilever_static/mechanical_setup.py` 复用本机既有 m0 悬臂冒烟逻辑（默认材料、X 长轴、端面固定、端面 100 N 横向力、自动网格、总变形/等效应力/支反力结果对象）。它用于验证传输层与真实求解可用性，**不是**按 `case.yaml` 自动生成任意几何边界条件的生产脚本。

## 2. 实际执行结果

命令：

```powershell
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  'G:\杂活儿\CAE-AUTO\tests\integration\run_static_benchmark.py' r02
```

结果：

```text
runner_exit=0
rc=0 timed_out=False done=True failed_marker=False duration_s=100.109
ImportFile new systems=['Geometry']
[OK] geometry shared into SYS
[OK] target Update for geometry import completed
Mechanical setup status=OK
[OK] setup completed in 60.8s
[OK] target Update (solve/persist) completed
[OK] readback sent and model exited
----- journal DONE in 72.0s -----
max_total_deformation_m=8.96704381391e-05
max_equiv_stress_Pa=89603626.8818
load_fy_N=100
reaction_total_N=99.9999991
readback_reaction_y=-99.999999093193409 [N]
```

自动检查：

| 检查 | 结果 |
|---|---|
| 最大总变形相对旧 m0 r14 参考误差 < `1e-5` | 通过 |
| 最大等效应力相对旧 m0 r14 参考误差 < `1e-5` | 通过 |
| 支反力与外载 `100 N` 相对平衡误差 < `1e-6` | 通过（`99.9999991 N`） |
| 重新打开后 `TotalDeformation` 数值存在 | 通过 |
| 重新打开后 `EquivalentStress` 数值存在 | 通过 |
| 结束后遗留 RunWB2/AnsysWBU/Mechanical 进程 | 无 |

完整 stdout/stderr：`G2_static_benchmark_run.log`，运行目录下有 Workbench `journal_log.txt`、`journal.wbjn`、`mech_setup.py`、`results.json`、`results_after_update.json` 与原生 Workbench 工程。

## 3. 结果解释与限制

- 这证明：当前第三方整合 v252 环境下，新传输器能够真实驱动 Workbench/Mechanical 完成一次导入→网格→静力求解→持久化→回读，且没有遗留求解进程。
- 变形/应力与旧 m0 r14 **同环境重复实验**一致到 1e-5，只能说明可重复性；不能把它当成独立解析正确性证明。该夹具几何不是等截面直梁，本轮不声称闭式梁解验证通过。
- 支反力平衡是与模型几何无关的独立数值检查，本轮通过；下一步仍需补等截面梁/简单热传导解析基准。
- 本轮仍未验证：自动把用户 `case.yaml` 的材料/固定面/载荷映射到任意 CAD；热、模态、随机振动、冲击的生产脚本；网格收敛与材料敏感性。
- 既有 `m0/l1_link_modal/r10` 记录过 Modal→Random Vibration 真实求解和非零 1σ 响应；该结果仅作为 G3 参考证据，待新流水线重新生成并通过 PSD 缩放/模态等检查后才能计入验收。

## 4. 通用几何盘点与参数化静力设置脚本（r04）

- 新增只读几何盘点入口 `cae_auto.ansys.mechanical_inventory_script`，在真实 Workbench/Mechanical 会话中导出 `inventory.json`（实体索引/名称/顶点/体积/质量/面 ID/面积/质心/活动单位）。运行目录 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/cantilever_static/inventory01` 成功完成且无遗留进程。
  - 夹具盘点结果：2 个体；体 1 `Base|Cantilever` 66 个面、体积原始值约 `4225`、质量 `0.03316625 kg`、包围盒尺寸 `50 × 10 × 12.5`（原始几何坐标，单位 mm，与活动显示单位 m 不同）；X 最小侧候选面 ID `368`，X 最大侧候选面 ID `362`，面积均为 `125`。
- 新增参数化静力设置生成器 `cae_auto.ansys.mechanical_static`，接收显式：
  - 活动体索引与是否抑制其余体；
  - 固定面 ID 列表；
  - 载荷面 ID 列表与三分量力向量（N）；
  - 全局网格尺寸（mm）。
  - 输出 `results.json`，记录 schema、实际 ID、力向量、网格尺寸、材料模式与结果字符串；只有成功路径写 `mech_status.txt=OK`。
- 新增真实集成测试：用盘点所得 ID（体 1、固定面 368、加载面 362、+Y 100 N、2 mm）运行生成脚本到 `...\r04`。结果与旧 r02 逐值一致；`force_balance_relative_1e-6`、回读结果对象、模式字段等 9 项检查全部通过，退出过程无遗留求解进程。
- 失败与修复证据：首次 r03 运行在真实 Mechanical 中算出了正确数值，但生成脚本把 `status="OK"` 误设为函数局部变量，未写状态文件。传输层按门禁等待后写出 `FAILED`、未生成 `DONE`，没有把缺状态运行误报成功；修复为模块级状态并用单元断言防回归后，r04 通过。该失败运行保留用于审计。
- **限制**：`material_mode=model_default_unmodified`，即当前通用生成器仍使用导入模型默认材料，尚未支持把 `case.yaml` 的牌号/属性写入 Engineering Data；也尚未接入从选择规则到面 ID 的自动选择器、热/模态/PSD 生产脚本。不能把当前夹具集成脚本当作任意模型的完整求解器。

## 5. 材料属性写入与敏感性验证（r05）

- 通过真实 Mechanical 探测确认：
  - 导入工程默认一个 `Structural Steel` 赋给全部体。
  - Engineering Data 物理属性位于 `material.GetEngineeringDataMaterial().MaterialProperties`；`Density` 有独立变量 Density，`Elasticity`（Isotropic）有 Young's Modulus、Poisson's Ratio 等变量。
  - `Material.Duplicate()` / `Name=` 在该第三方 v252 构建中实测出现包装对象互相影响（复制后两个名字相同，修改副本也改到原钢材）。因此**没有采用偷偷重命名或伪造多材料副本的方式**；列入风险并改用明确的单材料就地覆盖路径。
- 已实现 `SingleMaterialOverride(label, E_Pa, nu, rho)`，仅当所有体当前共享同一材料时允许；使用 `Variable.SetDoubleData(0, value)` 修改唯一现有材料，刷新后从 `GetAsDictionary()` 读回验证 E/ν/ρ，再开始网格/求解；写入结果明确记录 `modified_single_material_in_place`、请求标签和真实 Workbench 材料名。
- 真实集成测试 r05：材料改为 `E=70 GPa, nu=0.33, rho=2700 kg/m3`（标签 `AL-LIKE-E70`，仅用于验证），同一夹具与 `+Y 100 N`：
  - 最大总变形 `2.57053421331e-4 m`，相对钢材基线 `8.96704381391e-5 m` 增长 `2.86665×`；与线弹性刚度比 `200/70 = 2.85714×` 接近（差异来自泊松比同时从 0.30 改为 0.33）。
  - 最大等效应力 `9.07665435651e7 Pa`，相对基线略有变化，符合泊松比改变引起局部应力分布变化的预期；支反力 `99.9999998 N`，与 100 N 平衡。
  - `material_values_readback`、变形敏感性、支反力平衡、重开后结果对象回读等 7 项检查全部通过；无遗留求解进程。
- **限制**：当前只支持单材料工程，多材料分配（需可靠的材料导入/独立副本机制）未完成；材料标签是审计元数据，Workbench 中仍显示原默认名 `Structural Steel`，不可误以为已正式建立多牌号材料库。Density 写入已读回，但当前静力冒烟没有验证质量/重力/模态对密度的响应。下一步仍需把 `case.yaml` 的显式物性/牌号库接到该覆盖层，并验证多材料失败或导入路径。

## 6. `case.yaml` → 盘点规则 → 生成脚本 → 真实求解（r06）

- 新增 `planning/static_resolver.py`：把 `case.yaml` 的语义选择器（如 `face:F_fixed`、`face:F_load`、`body:beam`）通过 `selection_rules` 对真实 `inventory.json` 解析成稳定实体/面 ID。支持并测试：
  - `body_ids` / `body_name`；
  - `face_ids`；
  - `body_extreme_centroid`（限定 body、轴、min/max、容差和可选最小面积）。
- 缺规则、规则类型不匹配、ID 不存在、没有候选面、只给牌号而没有显式物性、多材料、重力/热/螺栓/随机振动/冲击/非 force 载荷都会**显式拒绝**，不会静默忽略。离线测试当前 **45 passed**。
- 新夹具 `cases/_benchmarks/cantilever_static/case.yaml` 使用显式 E=70 GPa、ν=0.33、ρ=2700、一条 force、一个 fixed support，并用规则自动解析：
  - `body:beam` → 实体 `1`
  - `face:F_fixed` → `body_extreme_centroid(axis=X, side=min)` → 面 `368`
  - `face:F_load` → `body_extreme_centroid(axis=X, side=max)` → 面 `362`
  - 解析审计落盘 `reports/G2_contract_static_resolution.json`。
- 新集成测试 `tests/integration/run_case_static_benchmark.py r06` 不手工传面 ID 或材料常数，而是从 `case.yaml` + `observed_inventory.json` 生成 Mechanical 脚本并真实运行：
  - 退出 `0`、`DONE`、`Mechanical setup status=OK`，无遗留求解进程；
  - 最大变形 `2.57053421331e-4 m`、最大等效应力 `9.07665435651e7 Pa`、支反力 `99.9999998 N`；
  - 与上一轮手工参数化 r05 的结果在 `1e-9` 相对误差内一致；材料值/标签、解析 ID、回读结果对象等 12 项检查全部通过。
- **这是首个受控的合同驱动静力闭环**：输入 `case.yaml` 与几何盘点结果即可生成并执行真实 ANSYS 求解读数。**仍不是用户完整模型的通用求解器**：目前只覆盖单材料 + 单 force + 单 fixed + 静力；牌号属性库、重力、压力/多载荷、热、螺钉、模态、PSD/冲击尚未接入此解析器。
