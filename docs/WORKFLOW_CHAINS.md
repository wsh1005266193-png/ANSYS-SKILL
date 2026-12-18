# 多任务块链路（Workflow Chains）— v0.6.0 引入，v0.6.1 校验加固

## 1. 当前支持的链

v0.6.0 只接通一条线性链，作为多任务块 DAG 编排的第一个落地示例：

```text
static_structural  →  modal (预应力)  →  random_vibration (基础 PSD)
（重力/力/压力+固定）   （Pre-Stress 链接）    （ModalEnvironmentPSDIC 链接）
```

对应的 `run-case` 路由为 `static_prestressed_modal_random_vibration`。旧单族输入（不写 `workflow`）行为不变。

## 2. 输入语法

在现有 `case.yaml` 顶层物理输入之外，加一个 `workflow` 列表：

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
- `kind`：目前仅接受 `static_structural`、`modal`、`random_vibration`（契约还预留了 `response_spectrum_srs`，但本版不接受该链）。
- `depends_on`：v0.6.0 只接受严格线性依赖（每步只依赖紧邻前一步，首步无依赖）。并行分支/跳过中间步骤会由 `plan` 显式拒绝。
- 顶层输入必须与链完全匹配：有 `random_vibration` 字段就必须有对应块；`static_structural` 需要 `loads`（force/pressure）或 `gravity` 至少一项；`thermal`/`coupling`/`shock`/`bolts`/`requested_metrics` 在 workflow 模式下显式拒绝。

完整示例见 `templates/prestressed_modal_rv_case.yaml` 与 `cases/_benchmarks/prestressed_rv_case/case.yaml`；实际真机测试文件在 `G:\测试文件\prestressed_rv_case\`。

## 3. 物理语义与 v252 实测事实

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

## 4. 当前范围/假设（全部写入结果 assumptions）

- 单材料、单活动体、单个 fixed support 条目、显式 E/ν/ρ（`material.properties`）。
- 仅 force / pressure / gravity 静态载荷；不接 moment、bolts、thermal、shock、requested_metrics。
- 模态阶数默认 6（`maximum_modes=6`，当前 `run-case` 不暴露覆写参数）。
- 随机振动阻尼沿用模板默认 **1%**（以求解日志和结果 assumptions 为准；`config/defaults.yaml` 已改为与实现一致的参考表，且不被 pipeline 加载）。
- 网格默认 `--element-size-mm 2.0`，可经 `run-case --element-size-mm` 修改；v0.6.1 起显式关闭自适应尺寸并回读实际值，请求与实际不一致即 setup FAIL。
- 线性随机振动、基础激励、正 X/Y/Z 方向；PSD 幅值必须严格为正。
- 模态频率可从 `solve_out_modal.txt` 用 `cae_auto.ansys.modal_random.extract_modal_frequencies` 解析。
- 多体装配件当前不做接触/绑定自动建模：若腔体+盖板是两个独立 body，需先由 CAD 合并或保证默认接触可用（尚未针对多活动体验证）。

## 5. 缺省条件拟定（agent 侧流程）

用户只给工况描述时，由 agent 按以下顺序拟定 `case.yaml`，不确定项不猜：

1. **拆任务块**：识别是否存在“先静态预应力/预紧，再模态，再做随机振动/SRS”的前后依赖；v0.6.0 只落地 `static → prestressed modal → random vibration`，其余链按当前否定边界说明。
2. **必问/必填项**：CAD 文件、材料（至少 E/ν/ρ）、固定面、静态载荷（或重力）、PSD 表（频率-幅值）、激励方向。
3. **可拟定的默认值**（写入结果 assumptions）：网格尺寸 2.0 mm（强制生效并回读）；模态 6 阶；阻尼 1%；PSD 线性度 4× 标定；`config/defaults.yaml` 是参考表，pipeline 不读取它。
4. **校验**：`plan` 通过 → `inventory` 得到真实 face/body ID（inventory 自动写入 `model_sha256`；旧盘点缺哈希需重新盘点或显式 `--allow-unverified-inventory`，不匹配始终拒绝）→ 把 `selection_rules` 换成真实 ID → `run-case`。
5. **交付解读**：静态段给位移/应力/支反力；RV 段给 1σ 位移/等效应力与 4× 标定值；结果只在该模型/边界/假设下有效。

## 6. v0.7.0 已接通单组与 workflow 链（真机已验证）

- **新单组**：`harmonic_response`（MSUP）、`transient_structural`（v1 仅 MSUP；direct 被 v252 只读接口阻塞）、`static_fatigue`（StressLife+S-N）、`static_topology_optimization`（TopologyDensity/minimize_compliance/volume_fraction；smoothing/export_stl WARN-only）、`thermal_static_chain`（steady_thermal→static_structural，统一材料 E/ν/ρ/k/cp）。
- **workflow 链**：
  - `static_structural → modal`（route `static_prestressed_modal`）
  - `static_structural → modal → random_vibration`（既有）
  - `modal → random_vibration`、`modal → response_spectrum_srs`（包装单路由；SRS 支持显式单材料）
  - `modal → harmonic_response`、`modal → transient_structural`（包装单路由的 MSUP 内部 Modal）
  - `steady_thermal → static_structural`（route `thermal_static_chain`）
  - `static_structural → fatigue`（route `static_fatigue`）
  - `static_structural → topology_optimization`（route `static_topology_optimization`）
- 输入契约：顶层新增 `harmonic_response`、`transient_structural`、`fatigue`、`topology_optimization` 严格模型；`workflow` 顶层输入覆盖校验对未编排字段报错。
- **限制**：未接入 `static→modal→SRS`、预应力 harmonic/transient、热-结构下游动力学链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则链与 Design Validation 下游链；transient direct/harmonic full、多材料动态、接触/非线性等不在本轮。详见 `CHANGELOG.md` `[0.7.0]`。

## 7. 后续扩展点

`planning/workflow.py` 负责图校验与 route 分派；新链只需增加子图规则、`ansys/` 下对应 Mechanical 脚本生成器、resolver 与真实基准。后续可加：

- `static → modal → response_spectrum_srs`（预应力 SRS）；
- 预应力 harmonic/transient 组合；
- 热 → 静力 → 模态/随机振动/谐响应/瞬态；
- 疲劳的 harmonic/transient/random_vibration 上游；
- 拓扑优化的 modal/harmonic/thermal 准则链与 Design Validation 几何/模型下游验证链；
- 多材料/多活动体/接触、螺栓预紧、参数化阻尼、更多模态、输出指标选择；
- 独立网格交接（`mesh-structural/thermal → run-case`）与统一 study 编排，另行处理。
