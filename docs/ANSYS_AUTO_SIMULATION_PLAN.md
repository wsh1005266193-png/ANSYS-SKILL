# ANSYS 自动仿真流水线方案

- 状态：**已由用户确认（2026-12-17）**
- 适用工作区：`G:\杂活儿\CAE-AUTO`
- 当前阶段：方案已冻结；后续按阶段 G0 起实施，任何求解结果都必须来自真实 ANSYS 运行

## 一、结论与主路线

采用 **“Workbench/Mechanical 负责求解 + 外部 Python 负责编排、校验和报告”** 的混合架构，不做 GUI 坐标点击自动化。

原因：输入包含 CAD 装配体、固定面、螺钉位置、重力、随机振动 PSD、冲击谱和发热功率，最终要串起热、静力、模态和动力学。纯写 APDL 重建装配体、接触和多个分析系统会丢失前端几何信息且工作量大；纯 PyWorkbench 又无法覆盖面选择、网格、连接和边界条件细节。

| 层 | 技术职责 |
|---|---|
| 外部 Python | 输入契约、单位校验、分析 DAG、任务加锁、日志、结果提取、验收和报告 |
| Workbench 层 | 工程创建、分析系统连接、参数与原生工程文件管理 |
| Mechanical 层 | 几何识别、材料、网格、接触、螺钉等效、载荷约束、求解设置、结果导出 |
| MAPDL | 基准算例验证和独立交叉检查，不作为复杂 CAD 装配体的主入口 |

### 环境前提与风险

- 本机安装根为 `G:\Program Files\ANSYS Inc\v252`（ANSYS 2025 R2）；已看到 `runwb2.exe`、`ANSYS252.exe`、`MAPDL.exe`、`fluent.exe`、`aisol\bin\winx64\AnsysWBU.exe`。
- 本机为 16 线程 i5、约 16GB 内存；大型装配体或多网格级别随机振动分析需要求解资源和规模门禁。
- 历史阶段 B 记录显示 Mechanical gRPC 冒烟通过，但 MAPDL 求解器许可 `ansys` 存在主机锁定不匹配、可能进入 VERIFICATION RUN 的风险；实施时须在 G0 重新真实验证，禁止把验证模式或零结果当真结果。
- G 盘 `GITHUB\MAVIS` 原先只有 SolidWorks 和 AutoCAD 自动化技能，没有 ANSYS 原生技能。可复用其产物账本、证据新鲜度、独立评审、结构化 FEA 输入原则；其 CalculiX FEA 代码不能替代 ANSYS。

## 二、仿真主线

默认按以下依赖关系建立分析 DAG；各步进入条件和载荷组合由 `case.yaml` 驱动。

```text
CAD + case.yaml
  → 几何导入与实体盘点 → 输入校验、单位归一化、选择器解析
  → 材料属性、接触/螺钉连接等效、网格与局部加密
  → 稳态热分析：发热功率 → 温度场
  → 静力结构：热膨胀 + 机械载荷 + 重力 + 固定面 + 螺栓预紧（可选）
  → 预应力模态
      ├─ 随机振动：PSD → 1σ/3σ 位移、应力、加速度等
      └─ 冲击分支：冲击响应谱 / 时间历程 / 冲击 PSD
  → 结果提取 → 自动检查 → 独立复核 → 交付报告
```

### 由工具链补齐的部分

- **几何与对象识别**：识别实体、装配关系、孔、面、连接区域；把固定面、加载面和螺钉位置映射到稳定几何 ID。若只有坐标或“底面”等描述，自动生成候选面清单、面积、法向和截图；异常时不猜。
- **材料属性**：按牌号匹配有来源的属性卡，统一换算 SI。仅给牌号但无温度相关曲线时，默认线性弹性常温属性并显式列为假设；不捏造塑性、疲劳或温度相关数据。
- **螺钉连接**：根据给定位置结合 CAD 孔位自动找连接面。默认采用适合线性模态/随机振动的等效连接（粘结或梁/刚性 Spider）；提供直径、材料、预紧力时加预紧并做连接刚度敏感性；无对应孔或位置冲突即报错。
- **网格**：按包围盒、壁厚、孔和热源生成基础尺寸，螺钉区、约束区、热源附近局部加密；默认二阶单元，记录节点/单元数、正交质量、偏斜度和网格收敛。
- **默认假设**：统一放入版本化 `defaults.yaml`。基线示例：环境温度 25°C、自然对流 10 W/(m²·K)、随机振动模态阻尼 2%，并做阻尼 1%/3%/5% 和散热条件敏感性；全部在报告中明示。
- **荷载工况**：区分预紧/静力工作载荷与动态基础激励，避免不相关载荷盲目叠加；静力结果是否作为预应力传给模态由工况配置决定。
- **后处理**：提取温度、变形、应力、安全系数、模态频率与参与质量、随机振动 1σ/3σ、冲击响应、支反力及必要的螺栓连接力。

### 边界条件

- 稳态热必须有散热或温度边界；用户未给散热条件时采用显式默认假设并做敏感性，不把假设结果包装为无条件准确。
- “冲击的功率频谱”需按实际输入区分随机振动 PSD、冲击响应谱 SRS、冲击时间历程或冲击 PSD，分别建模，不混用。
- 无验收阈值或材料疲劳数据时，交付数值结果、对比基准与假设，不擅自宣布工程合格。

## 三、输入契约

用户提供业务输入，不管理求解器设置。建议格式：

```yaml
case_id: housing_001
model: {file: model.step, units: mm}

materials:
  - {target: "body:base", grade: ADC12, source: auto_or_supplied}
  - {target: "body:cover", grade: 6061-T6}

loads:
  - {type: force, target: "face:F_load", vector_N: [0, 0, -500]}
  - {type: pressure, target: "face:F_pressure", value_Pa: 20000}

gravity: {direction: [0, 0, -1], acceleration_m_s2: 9.80665}
supports:
  - {type: fixed, target: "face:F_fixed"}

bolts:
  - {id: B1, position_mm: [x, y, z], axis: [0, 0, 1], diameter_mm: M5, grade: "8.8"}

thermal:
  sources: [{target: "body:chip", power_W: 35}]
  ambient_C: 25
  convection_W_m2K: 10

random_vibration:
  direction: Z
  psd: [{f_Hz: 10, g2_Hz: 0.01}, {f_Hz: 2000, g2_Hz: 0.001}]
  damping_ratio: 0.02

shock:
  kind: SRS              # SRS / time_history / PSD
  direction: Z
  spectrum: [{f_Hz: 100, accel_g: 20}, {f_Hz: 2000, accel_g: 500}]
  damping_ratio: 0.02
```

模型到位后先生成只读盘点及预填模板；面选择优先用 CAD 名称选择集或持久几何 ID。仅凭“底面”文字不可靠，选择证据须在求解前审计。

## 四、交付物与验收门禁

每次真实运行交付：原生 Workbench 工程、结果文件、输入快照、求解日志；`metrics.json` 与 CSV；结果截图/曲线；含输入、假设、版本、网格统计、收敛结果、工况、风险与结论的报告；选择、支反力平衡、有限值、模态有效质量、结果新鲜度等校验记录。

1. **环境门禁**：最小 Workbench/Mechanical 脚本能启动、建工程、求解并取回结果。
2. **数值基准**：悬臂梁变形/应力、自由模态、单自由度 PSD 响应、稳态热传导等对照解析解。
3. **模型有效性**：网格质量、关键结果网格收敛、热端温度敏感性、螺钉等效方式敏感性。
4. **独立复核**：复核代理不参与实现，只检查单位、边界、结果合理性和证据链。
5. **失败即停**：许可证失败、选择歧义、不收敛、结果过期均输出失败诊断，不生成假成功结果。

## 五、多智能体组织

- **主代理**：架构、输入契约、求解器调用锁、集成和最终验收；所有 ANSYS 求解串行通过主代理，避免抢同一许可证。
- **环境/API 代理**：只读探测 v252、许可证、PyWorkbench/PyMechanical 可运行性并产出最小样机。
- **结构动力学代理**：静力、模态、PSD、冲击、螺钉等效和网格策略，可再拆下层实现任务。
- **热/多物理场代理**：稳态热、热结构顺序耦合、散热默认假设与敏感性。
- **验证与后处理代理**：独立基准、结果提取、证据审计和报告。
- **独立审核代理**：只对照规格和求解结果找正确性缺口，不写同一段实现。

代码与测试并行，真实求解串行；子代理只回摘要与关键证据，完整日志落盘。

## 六、建议目录与实施顺序

```text
G:\杂活儿\CAE-AUTO\
├─ docs\ANSYS_AUTO_SIMULATION_PLAN.md   # 本方案
├─ README.md
├─ pyproject.toml
├─ config\                              # env.v252 / defaults / materials
├─ src\cae_auto\                        # contract/geometry/planning/ansys/post/verify/report
├─ templates\                           # 验证过的 Workbench 模板与脚本
├─ tests\{unit,benchmarks,integration}\
├─ cases\{_benchmarks,<case_id>}\       # input / work / runs / deliverable
└─ skills\ansys-automation\             # 实测通过后沉淀技能
```

实施门禁：

- **G0 环境门禁**：验证 Mechanical、许可证、PyAnsys 兼容性及最小热/静力样例；失败先报阻塞。
- **G1 输入契约与基准**：固化 `case.yaml`、默认值和证据格式，跑解析基准。
- **G2 静力与热耦合闭环**：几何→材料→连接→网格→稳态热→静力→结果。
- **G3 动力学闭环**：预应力模态→随机振动 PSD→冲击分支，含阻尼、连接等效和网格敏感性。
- **G4 真实模型交付**：完整运行、独立审核、结果包。
- **G5 技能沉淀**：经真实模型验证后将命令、坑与验收标准写入 `ansys-automation` 技能；是否同步 MAVIS 单独确认。

## 变更记录

- 2026-12-17：记录用户已确认的初始主方案。后续实施变更应追加理由、影响范围和验证证据，不静默改写已批准边界。
- 2026-12-17：按用户后续指示整理既有资产——现有 `ansys-automation` 阶段 B 源码基线迁入独立私有仓库 `wsh1005266193-png/ANSYS-SKILL`（`G:\GITHUB\MAVIS\ANSYS-SKILL`），既有 `ansys-fluent-visualization` 作为其 `subskills/` 子技能；本地 DSH 通过目录联接发现两者。因此后文目录草案中的本地技能源码统一以该子仓库为唯一维护位置；`G:\杂活儿\CAE-AUTO` 继续承载总体方案、后续 G0–G4 实现、测试与真实运行交付。迁移审计同时收紧了 Mechanical/MAPDL 假通过守卫并修正 `geo_check.py` 一处 f-string 语法错误；未重新占用许可证执行求解冒烟，阶段 B 的真实许可阻塞仍未解除。
- 2026-12-17：用户补充本机 ANSYS 来自软件管家第三方整合安装包。新增环境风险边界：组件裁剪（已见 AEDT/SpaceClaim 缺失）、许可 feature 不稳定（MAPDL `ansys` node-lock 失败、Mechanical 当前可用）、不自动升级不重装不改许可；每阶段以真实探测/真实求解和验证门禁为准，报告注明环境来源限制，不把同环境重复一致当作独立物理正确性证明。
- 2026-12-17：阶段推进快照——G0 门禁、合约/默认配置、解析基准（缩减积分下）、静力多载荷/多材料、稳态热、随机振动、热-结构耦合、SRS 原型、材料热物性、RST 离线读取均有真实证据；统一 `run_case` 已支持 `static_loads / static_multimaterial / steady_thermal / random_vibration` 单族路由并写 RunManifest/结果摘要。组合多物理 DAG、螺栓孔位映射、用户真实模型验收仍未完成，总目标保持 active。
- 2026-12-17（Round 7）：`steady_thermal` 路由已接入显式 `thermal_conductivity_W_mK` / `specific_heat_J_kgK` 覆盖，真实求解 `thermal_material_case` k=121/cp=900 回读保持、Tmax=53.696053°C 对解析 53.696051°C；未给热物性时仍要求显式 `--allow-model-default-material`。离线 707 passed。
- 2026-12-17（Round 8）：新增 `response_spectrum_srs` 路由（`planning/modal_shock_resolver.py`），统一 CLI 真实求解 `shock_srs_case` 通过：Y 向 1g 常值 SRS、20–20000Hz、CQC、默认2%阻尼，max 位移 `1.29583e-7 m`、应力 `137421.034 Pa`，manifest verified，709 passed。仅支持 SRS 正轴/单活动体/默认材料；组合多物理、热-结构统一路由、螺栓孔位映射、用户真实模型仍待完成。
- 2026-12-17（Round 9）：新增离线 `cli plan` 输入预检与 `templates/user_case_full_template.yaml` / `docs/USER_INPUT_GUIDE.md`，可显式列出一个或多个分析族、选择规则缺口与阻塞；全域模板不冒充可一键运行。离线测试 710 passed；下一步需要真实用户 CAD/材料/边界数据并接组合安全 DAG。
- 2026-12-17（Round 10）：新增 `coupling: thermal_structural_one_way` 契约与 `thermal_structural_one_way` 路由，通过统一 `run-case` 真实跑通面热流 10W→静力热膨胀：Tmax=139.784210°C、max direction deformation=6.905411e-5 m、max eqv stress=24.508779 MPa、热/结构均 Solved、manifest verified；仅限无机械载荷/对流/自定义材料的单活动体耦合。离线 711 passed。
- 2026-12-18（v0.5.0，独立网格能力）：新增 `cae_auto.meshing` 与 `mesh-structural`、`mesh-thermal`（仅 `medium: solid`；不做 Fluent 流体网格，`medium: fluid` 显式拒绝）；真实件 DZ097 暴露 v252 默认 `UseAdaptiveSizing=True` 忽略显式 `ElementSize`，后端固定关闭并回读核对（保留修复），`MeshOptimization/TargetQuality` 实验按用户要求暂缓、不在默认中；`--all-levels` 改为单 Workbench/Mechanical 会话多档（结构梁三档 65.9 s、热固体三档 67.1 s，对比三次独立冷启动约 187 s）。最终后端基准：fastS/fastT 三档 succeeded、fastB/fastPH succeeded、fastQ 如实 quality_failed；单测 2418 passed（网格 1699）。DZ097 参考件交付于 G:\能力\网格划分结果\。
- 2026-12-18（v0.6.0）：新增声明式 `workflow` 多任务块链输入与首条真机通路 `static_structural → modal → random_vibration`（`static_prestressed_modal_random_vibration` 路由）。Mechanical 内三分析共享同一模型：Static Structural 固定+重力/多 force/pressure → Modal（`InitialCondition.PreStressEnvironmentModalIC`）→ 模板 Spectrum（`ModalEnvironmentPSDIC`）；v252 探针确认固定约束只加在 Static、PSD BoundaryCondition 引用 Static FixedSupport 才 FullyDefined。真机基准 `prestressed_rv_case/chain03` 三分析 Solved、RunManifest 校验通过、模态求解日志确认 `PRESTRESS EFFECTS INCLUDED ... YES`；详见 `docs/WORKFLOW_CHAINS.md` 与 `reports/G6_prestressed_modal_random.md`。其它链（static→SRS、热耦合、多材料/多活动体、分支 DAG）仍显式拒绝。
- 2026-12-18（v0.6.1，复核修复）：修复假成功门禁（`run_case` 强制 `readback_status=OK`、状态 Solved、指标有限且非空；readback 缺失 journal 不再写 DONE）；9 个求解模板强制 `UseAdaptiveSizing=False` 并回读实际 `ElementSize`，修复 `--element-size-mm` 被静默忽略（v0.6.0 chain03 的 2.0 mm 实际未生效；v0.6.1 chain05 已确认 `0.002 [m]`、`UseAdaptiveSizing=False`，数值随之小幅变化，以 chain05 为准）；修复 `preview` 的 `one_shot_supported` 忽略 blockers 与 workflow 范围校验缺失；指标解析单位感知并转 SI；`observed_inventory.json` 强制 `model_sha256` 绑定（缺失可 `--allow-unverified-inventory`，不匹配拒绝）；求解前冻结 case/inventory 快照；`SolverLease` 增加 token/陈旧锁回收与统一总超时预算；`config/defaults.yaml` 改为与实现一致的参考表。离线 2457 passed；真机 chain05 + 单族静态 audit01 + 单族随机振动 auditrv01 均 succeeded/manifest verified。详见 CHANGELOG [0.6.1] 与 `reports/G6_prestressed_modal_random.md`。
- 2026-12-19（v0.7.0）：新增五个单组/链能力——`harmonic_response`（MSUP 谐响应）、`transient_structural`（v1 仅 MSUP；direct 被 v252 只读 SolutionMethod 阻塞）、`static_fatigue`（StressLife + 用户 S-N 曲线）、`static_topology_optimization`（TopologyDensity；真机仅验证 minimize_compliance + volume_fraction；smoothing/export_stl WARN-only）、`thermal_static_chain`（steady_thermal→static_structural 统一材料卡 E/ν/ρ/k/cp + Imported Body Temperature）；`workflow` 扩展为 9 条线性链（新增 static→modal、modal→random_vibration、modal→SRS、modal→harmonic、modal→transient、steady_thermal→static、static→fatigue、static→topology；SRS 支持显式单材料 override）；补齐 5 个合法输入模板并清理入口文档过期 v0.6.0 表述；打包元数据对齐 extras、新增 MIT `LICENSE`。真机证据与限制详见 `CHANGELOG.md` `[0.7.0]`、`docs/WORKFLOW_CHAINS.md`、`docs/USER_INPUT_GUIDE.md`。
