# 多任务块链路（Workflow Chains）— v0.7.0（9 条已接入链）

> v0.6.0 引入、v0.6.1 校验加固、v0.7.0 扩展为 9 条线性链（均已真机验证，证据见 `CHANGELOG.md` `[0.7.0]` 与 `[0.6.1]`）。旧单族输入（不写 `workflow`）行为不变。

## 1. 当前支持的链（v0.7.0）

v0.6.0 首次落地的基线链（物理语义详见 §3）：

```text
static_structural  →  modal (预应力)  →  random_vibration (基础 PSD)
（重力/力/压力+固定）   （Pre-Stress 链接）    （ModalEnvironmentPSDIC 链接）
```

v0.7.0 已接入的 9 条线性链（`workflow` 中 `kind` 的排列必须与下表一致）：

| # | workflow kinds | `run-case` 路由 | 说明 |
|---|---|---|---|
| 1 | `static_structural → modal` | `static_prestressed_modal` | 静力预应力 → 预应力 Modal |
| 2 | `static_structural → modal → random_vibration` | `static_prestressed_modal_random_vibration` | v0.6.0 基线链（v0.6.1 真机 `chain05`） |
| 3 | `modal → random_vibration` | `random_vibration` | 包装既有随机振动单路由 |
| 4 | `modal → response_spectrum_srs` | `response_spectrum_srs` | 包装既有 SRS 单路由；SRS v0.7.0 起支持显式单材料 E/ν/ρ override |
| 5 | `modal → harmonic_response` | `harmonic_response` | MSUP 谐响应（单谐波 force/pressure + 线性扫频 + 显式阻尼） |
| 6 | `modal → transient_structural` | `transient_structural` | v1 仅 MSUP；`direct` 被 v252 只读 `SolutionMethod` 阻塞并拒绝 |
| 7 | `steady_thermal → static_structural` | `thermal_static_chain` | 稳态热 → 静力；统一材料卡 E/ν/ρ/k/cp + Workbench Imported Body Temperature；单材料保持模型已有材料（CTE α 沿用导入默认并回读记录，不导入丢 α 的新命名材料）；StandardNMM 下热生成/膜系数按活动单位自动换算回读 |
| 8 | `static_structural → fatigue` | `static_fatigue` | StressLife 疲劳；S-N 曲线由用户提供 |
| 9 | `static_structural → topology_optimization` | `static_topology_optimization` | TopologyDensity/SIMP 拓扑优化 |

对应的 `run-case` 路由名见上表；`harmonic_response`、`transient_structural` 亦可作为单组顶层块（不写 `workflow`）由同一路由运行。每条链的具体字段与限制见 §2、§6 与 `templates/` 下对应模板。

## 2. 输入语法

在现有 `case.yaml` 顶层物理输入之外，加一个 `workflow` 列表（以 v0.6.0 基线链为例）：

```yaml
workflow:
  - id: prestress
    kind: static_structural
  - id: modal_prestressed
    kind: modal
    depends_on: [prestress]
  - id: base_rv
    kind: random_vibration
    depends_on: [modal_prestressed]
```

- `id`：字母开头，字母/数字/下划线/连字符，最长 32，链内唯一。
- `kind`：契约 `WorkflowStep.kind`（`contract/models.py`）允许 9 种：`static_structural`、`steady_thermal`、`modal`、`random_vibration`、`response_spectrum_srs`、`harmonic_response`、`transient_structural`、`fatigue`、`topology_optimization`。是否可路由取决于 `workflow` kinds 是否在上表/规划白名单中；未列出的组合由 `plan` 显式拒绝。
- `depends_on`：仅接受严格线性依赖（每步必须且只能依赖紧邻前一步，首步无依赖）。并行分支/跳过中间步骤会由 `plan` 显式拒绝。
- 顶层输入必须与链完全匹配：**未编排**的顶层物理段会被拒绝，**已编排步骤缺少**对应顶层输入同样会被拒绝（例如 `modal`/`steady_thermal` 步骤分别需要顶层分析块/`thermal`）；`requested_metrics`、`coupling` 在全部 workflow 模式下显式拒绝；**v0.13.0** 起 `bolts` 仅在 `static_structural → modal → random_vibration` 链开放，其它链仍拒绝（见 `docs/BOLT_CONNECTIONS.md`）（热-结构用 `steady_thermal → static_structural` 步骤表达，不再用 `coupling`）。
- 基线段 `static_structural` 需要 `loads`（仅 force/pressure，pressure 必须为正）或 `gravity` 至少一项；`moment` 拒绝；材料需显式 `properties`（E/ν/ρ）或可由 `config/material_library.yaml` 的 grade 解析；**v0.13.0** 起 `static_structural → modal → random_vibration` 链支持多材料（≥2 条，逐 body MatML 赋材）与多活动体，其它链仍单材料。
- 新的单组契约字段（`harmonic_response`、`transient_structural`、`fatigue`、`topology_optimization`）仍是严格模型，未知字段/重复键报错；每个字段的取值约束由契约校验，scope 约束由对应 resolver 校验。

### 2.1 输入模板索引

| 模板 | 适用路由 / 链 | 说明 |
|---|---|---|
| `templates/user_case_full_template.yaml` | 全域字段参考 | 含全部新旧字段的注释示例；**不是一键可跑组合**，按 `plan` 选定单一路由/链后只启用对应块，互斥块保持注释 |
| `templates/prestressed_modal_rv_case.yaml` | #2 `static_structural → modal → random_vibration` | v0.6.0 基线链模板（单材料/单活动体/显式 E/ν/ρ；模态 6 阶、模板阻尼 1%、默认网格 2.0 mm） |
| `templates/harmonic_response_template.yaml` | #5 `modal → harmonic_response` | MSUP；单谐波激励；线性扫频 + 显式 `damping_ratio`；pressure 仅 phase=0、force 沿 +Y；删去 `workflow` 可作单组输入 |
| `templates/transient_structural_template.yaml` | #6 `modal → transient_structural` | 显式 `method: msup` + `damping_ratio`；时程 `history` ≥2 点且从 `time_s=0` 起严格递增；删去 `workflow` 可作单组输入 |
| `templates/static_fatigue_template.yaml` | #8 `static_structural → fatigue` | StressLife；用户 S-N 曲线 ≥2 点；`loading_type` 仅 `fully_reversed`/`zero_based`/`ratio`（`history` 被 static 上游拒绝） |
| `templates/static_topology_optimization_template.yaml` | #9 `static_structural → topology_optimization` | 真机仅验证 `minimize_compliance` + `volume_fraction_percent`；`design_region` 必须为唯一活动体；`exclude_regions` 仅面选择器；`smoothing`/`export_stl` 当前 WARN-only |
| `templates/thermal_static_chain_template.yaml` | #7 `steady_thermal → static_structural` | 统一材料卡 E/ν/ρ/k/cp；恰好 1 个热源 + `ambient_C` + 至少一个机械载荷；单一 fixed 同时为热定温面与结构固定面 |
| `templates/mesh_structural_template.yaml`、`templates/mesh_thermal_solid_template.yaml` | `mesh-structural` / `mesh-thermal` | 独立网格 spec（非 CaseSpec，不走 `run_case`） |

- 新增模板的 `selection_rules` 均为占位别名（`REPLACE_WITH_REAL_BODY_NAME` / face ID 1、2 等），运行前必须 `inventory` 并用真实 body/face ID 替换；`plan` 可先把缺失规则/范围问题列出来。
- 完整示例还可见 `cases/_benchmarks/prestressed_rv_case/case.yaml`；真机测试文件在 `G:\AI\04_tests\prestressed_rv_case\`（外部证据，不入库）。

## 3. 基线链（v0.6.0：`static_structural → modal → random_vibration`）的物理语义与 v252 实测事实

- 新建的是同一个 Mechanical Model 里的三个 Analysis：
  - `Model.AddStaticStructuralAnalysis()`（AnalysisType = `Static`）
  - `Model.AddModalAnalysis()`（AnalysisType = `Modal`，自带 `InitialCondition`，名称 `Pre-Stress (None)`）
  - 模板自带的 Spectrum 分析（`Random Vibration` 模板）
- 链接：
  - `modal 的 InitialCondition.PreStressEnvironmentModalIC = static`；读回后名称为 `Pre-Stress (Static Structural)`。
  - `rv 的 InitialCondition.ModalEnvironmentPSDIC = modal`；读回名称为 `Modal (Modal)`。
- **固定约束只在 Static Structural 上施加**。v252 探针 `chain_fixed_probe_r01` 显示：给预应力 Modal 或 Spectrum 分析再加 `FixedSupport` 会停留在 `UnderDefined`；Static 上的 `FixedSupport` 为 `FullyDefined`，且 PSD 的 `BoundaryCondition` 指向这个 Static FixedSupport 时为 `FullyDefined`。
- 静态阶段沿用已真实验证的载荷写法：`AddEarthGravity`（原始分量存负向物理加速度）、`AddForce`、`AddPressure`。
- 求解顺序：`model.Solve(True)` 一次求解三分析；任一未 `Solved` 时按 Static → Modal → RV 逐个 `Solution.Solve(True)` 兜底并记录 driver。
- 线性度标定：PSD 幅值先乘 4 求解（scaled），再恢复 1× 求解（baseline）；结果 JSON 同时保存两轮 RV 指标与静态指标。
- 结果与证据：`results.json` 含 `static_total_deformation_maximum`、`static_equivalent_stress_maximum`、`static_reaction_total`、`baseline_rv_*`、`scaled_rv_*`、三分析状态；求解日志存为 `solve_out_static.txt`、`solve_out_modal.txt`、`solve_out_rv_scaled.txt`、`solve_out_rv_baseline.txt`；`run_manifest.json` 由现有 RunManifest 链路校验。
- v0.6.1 起：`run_case` 强制 `readback_status=="OK"`、状态 `Solved`、数值指标有限且完成单位换算；setup 模板在 `GenerateMesh` 后回读 `UseAdaptiveSizing=False` 与实际 `ElementSize`（mm 比对，不一致即 FAIL），并记录 `mesh_element_size_requested_mm` / `mesh_element_size_readback` / `mesh_use_adaptive_sizing_readback`。inventory 必须带匹配的 `model_sha256`（缺失需 `--allow-unverified-inventory`，不匹配始终拒绝）；case/inventory 在求解前冻结字节并据此写快照/哈希。

## 4. 基线链范围/假设（仅适用于 #2 `static_structural → modal → random_vibration`；v0.13.0 已扩多材料/多体/螺栓；v0.7.0 新链见 §6）

- **v0.13.0 更新**：支持 ≥2 材料（MatML 逐 body 赋材，显式或 grade 材质库解析）、多个活动体、简化梁 `bolts`（`reference_body`/`mobile_body` 角色选择器；自动找孔/手工 face id、接触抑制、默认 304 不锈钢）；静态段载荷+固定、Modal 预应力、RV 基础 PSD 共用同一 Model 与材料/螺栓。单材料/单活动体旧路径保持。
- 单材料旧范围（v0.6.1 基线）：单活动体、单个 fixed support 条目、显式 E/ν/ρ（`material.properties`）。
- 仅 force / pressure / gravity 静态载荷；不接 moment、thermal、shock、requested_metrics。
- 模态阶数默认 6（`maximum_modes=6`，当前 `run-case` 不暴露覆写参数）。
- 随机振动阻尼沿用模板默认 **1%**（以求解日志和结果 assumptions 为准；`config/defaults.yaml` 已改为与实现一致的参考表，且不被 pipeline 加载）。
- 网格默认 `--element-size-mm 2.0`，可经 `run-case --element-size-mm` 修改；v0.6.1 起显式关闭自适应尺寸并回读实际值，请求与实际不一致即 setup FAIL。
- 线性随机振动、基础激励、正 X/Y/Z 方向；PSD 幅值必须严格为正。
- 模态频率可从 `solve_out_modal.txt` 用 `cae_auto.ansys.modal_random.extract_modal_frequencies` 解析。
- v0.13.0 起多体装配件可用简化梁 `bolts` 连接（自动抑制两零件间自动 ContactRegion，不做螺纹/摩擦/预紧非线性）；不用螺栓的多体默认接触行为仍未做专门验证。v0.13.0 真机证据：`G:\AI\04_tests\dz098_prestressed_rv_20261222\runs\dz098_prestressed_rv\r02`（双材料 5052-H34/6061-T651 + 20×M2.5 梁螺栓 + −Z 1g → 预应力模态 → Z 向 PSD，三分析 Solved、readback OK）。

## 5. 缺省条件拟定（agent 侧流程）

用户只给工况描述时，由 agent 按以下顺序拟定 `case.yaml`，不确定项不猜：

1. **拆任务块**：识别是否存在“先静态预应力/预紧，再模态，再做随机振动/SRS”或热→静力、静力→疲劳/拓扑、模态→谐响应/瞬态等前后依赖；v0.7.0 已落地的 9 条链见 §1/§6（全部要求严格线性依赖），其余组合按当前否定边界说明。
2. **必问/必填项**：CAD 文件、材料（显式 E/ν/ρ 或已接入路由的 grade 牌号库；热链还需 k/cp；疲劳需用户 S-N 曲线；谐响应/瞬态需阻尼与频率范围/时程）、固定面、静态载荷（或重力）、PSD 表（频率-幅值）、激励方向等按所选路由/链给全。
3. **可拟定的默认值**（写入结果 assumptions；适用于 v0.6.0 基线链）：网格尺寸 2.0 mm（强制生效并回读）；模态 6 阶；阻尼 1%；PSD 线性度 4× 标定；`config/defaults.yaml` 是参考表，pipeline 不读取它。v0.7.0 新链的阻尼、时程、S-N 曲线、拓扑约束等均为显式输入，不设隐式默认。
4. **校验**：`plan` 通过 → `inventory` 得到真实 face/body ID（inventory 自动写入 `model_sha256`；旧盘点缺哈希需重新盘点或显式 `--allow-unverified-inventory`，不匹配始终拒绝）→ 把 `selection_rules` 换成真实 ID → `run-case`。
5. **交付解读**：静态段给位移/应力/支反力；RV 段给 1σ 位移/等效应力与 4× 标定值；新链的指标/限制见 `CHANGELOG.md` `[0.7.0]` 与 `results.json` assumptions；结果只在该模型/边界/假设下有效。

## 6. v0.7.0 已接通单组与 workflow 链（真机已验证；v0.13.0 的 bolts/多材料/多体扩展见 §4）

- **新单组 / 新链能力**：
  - `harmonic_response`（MSUP，`modal → harmonic_response` 包装或单组；单谐波 force/pressure 激励 + 线性扫频 + 显式 `damping_ratio`；pressure 仅 `phase_deg=0`，force 沿 +Y）；
  - `transient_structural`（v1 仅 MSUP，`modal → transient_structural` 包装或单组；`direct` 被 v252 只读 `SolutionMethod` 阻塞并拒绝；时程 force/pressure + `end_time_s`/`time_step_s`/`damping_ratio`，`history` 从 `time_s=0` 起递增）；
  - `static_fatigue`（`static_structural → fatigue`；StressLife + 用户 S-N 曲线；`loading_type` 仅 `fully_reversed`/`zero_based`/`ratio`；仅 static 上游）；
  - `static_topology_optimization`（`static_structural → topology_optimization`；TopologyDensity + `minimize_compliance` + `volume_fraction_percent` 真机已验证；`minimize_mass`/`minimize_volume`/`mass_fraction_percent` 仅 API 映射；`smoothing`/`export_stl` WARN-only）；
  - `thermal_static_chain`（`steady_thermal → static_structural`；统一材料 E/ν/ρ/k/cp + Workbench Imported Body Temperature；单一 fixed 同面定温/固定）。
- **workflow 链**（9 条，路由与模板见 §1、§2.1）：
  - `static_structural → modal`（route `static_prestressed_modal`）
  - `static_structural → modal → random_vibration`（route `static_prestressed_modal_random_vibration`，既有基线）
  - `modal → random_vibration`、`modal → response_spectrum_srs`（包装单路由；SRS 支持显式单材料 E/ν/ρ override）
  - `modal → harmonic_response`、`modal → transient_structural`（包装单路由的 MSUP 内部 Modal）
  - `steady_thermal → static_structural`（route `thermal_static_chain`）
  - `static_structural → fatigue`（route `static_fatigue`）
  - `static_structural → topology_optimization`（route `static_topology_optimization`）
- **输入契约**：顶层新增 `harmonic_response`、`transient_structural`、`fatigue`、`topology_optimization` 严格模型；`workflow` 顶层输入覆盖校验对未编排字段报错；v0.13.0 起 `bolts` 仅在 `static_structural → modal → random_vibration` 链开放，其它 workflow 链显式拒绝；`requested_metrics`/`coupling` 在 workflow 模式显式拒绝。
- **限制**：未接入 `static→modal→SRS`、预应力 harmonic/transient、热-结构下游动力学链（`steady_thermal→static→modal/RV/SRS/harmonic/transient`）、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则链与 Design Validation 下游链；transient `direct`、harmonic `full`、压力谐波非零相位、多材料动态、接触/非线性等不在本轮。详见 `CHANGELOG.md` `[0.7.0]`。

## 7. 后续扩展点

`planning/workflow.py` 负责图校验与 route 分派；新链只需增加子图规则、`ansys/` 下对应 Mechanical 脚本生成器、resolver 与真实基准。后续可加：

- `static → modal → response_spectrum_srs`（预应力 SRS）；
- 预应力 harmonic/transient 组合；
- 热 → 静力 → 模态/随机振动/谐响应/瞬态；
- 疲劳的 harmonic/transient/random_vibration 上游；
- 拓扑优化的 modal/harmonic/thermal 准则链与 Design Validation 几何/模型下游验证链；
- 多材料/多活动体/接触、螺栓预紧、参数化阻尼、更多模态、输出指标选择；
- 独立网格交接与统一 study 编排：v0.9.1 已落地——求解阶段的网格设置经门 2 的 `case.mesh`（`explicit`）交给 `run-case`（15 个求解模板网格段统一由 `ansys/mesh_script.py` 生成），网格收敛研究用 `mesh-convergence`；study 目录由 `start-case` 建立，`run-case --study` 登记运行、`study-status` 查过期（见 `docs/GEOMETRY_OPTIMIZATION.md`、`docs/MESHING.md`）。`mesh-structural` / `mesh-thermal` 保留为独立预览/评估命令（不消费 `case.yaml`）。
