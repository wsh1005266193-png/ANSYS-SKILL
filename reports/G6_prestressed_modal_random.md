# G6 — Static → 预应力 Modal → Random Vibration 真机基准（v0.6.0）

- 日期：2026-12-18（Asia/Shanghai）
- 结论：**通过**。在 ANSYS 2025 R2（v252）Mechanical 中用同一个 shared Model 建成并求解三个分析：Static Structural（重力 + 2 个 tip force + 20 kPa pressure + 固定约束）→ 预应力 Modal → 基础 +Y PSD Random Vibration。`run_case` 返回 `succeeded`，`transport_ok=true`，`manifest_verified=true`。
- 输入契约：`cases/_benchmarks/prestressed_rv_case/case.yaml`；用户测试副本在 `G:\测试文件\prestressed_rv_case\`（含 `run_test.py`、夹具、inventory）。
- 原始运行：`G:\ansys_work\cae_auto\cases\prestressed_rv_case\chain03`（含完整 Workbench 项目 `proj\proj.wbpj`）。
- 关键证据副本：`G:\测试文件\结果\chain03\`。
- 运行时长：`duration_s=93.609`；setup 72.5 s；journal DONE 82.4 s；`baseline_solve_driver=model.Solve(True)`、`baseline_solve_wall_seconds=5.835`；`scaled_solve_wall_seconds=21.245`。
- manifest：`tool_version=0.6.0`，`final_status=succeeded`；离线 `load_manifest` + `verify_evidence_hashes` 返回 `verify_ok=True, failures=()`。

## 1. 链路实现（v252 实测事实）

| 项 | 实测结果 | 证据 |
|---|---|---|
| 三分析并存 | `Random Vibration:Spectrum \| Static Structural:Static \| Modal:Modal` | `chain03/results.json`；探针 `chain_api_probe_r01` |
| Static→Modal 链接 | `modal` 的 `InitialCondition` 设置 `PreStressEnvironmentModalIC = static` 成功；名称由 `Pre-Stress (None)` 变为 `Pre-Stress (Static Structural)`，状态 `FullyDefined` | `chain_api_probe_r01`、`chain03/results.json`、`results_after_update.json` |
| Modal→RV 链接 | `rv` 的 `InitialCondition.ModalEnvironmentPSDIC = modal` 成功；名称 `Modal (Modal)` | 同上 |
| 固定约束位置 | 只在 Static 上 `AddFixedSupport()` 得到 `FullyDefined`；在预应力 Modal 或 Spectrum 上 `AddFixedSupport()` 停在 `UnderDefined`；PSD `BoundaryCondition` 指向 Static FixedSupport 时 `PSD` 为 `FullyDefined` | `chain_fixed_probe_r01/probe_results.json`（复制于 `G:\测试文件\结果\chain03\probe_chain_fixed_support_r01.json`） |
| 求解顺序与驱动 | `model.Solve(True)` 一次解完三分析；最终三分析 `Solved` | `chain03/results.json`、`results_after_update.json` |
| 预应力生效证据 | `solve_out_modal.txt` 含 `PERTURB: Enabling perturbation analysis with prestressed modal solution.` 与 `PRESTRESS EFFECTS INCLUDED IF AVAILABLE . . . .YES` | `chain03/solve_out_modal.txt` |
| Update 后持久化 | Workbench `Update` 后 readback：static/modal/spectrum 均 `Solved`，链接名称保持，PSD `FullyDefined`，结果与 setup 阶段一致 | `chain03/results_after_update.json`、`journal_log.txt` |

失败保留：第一次真机 `chain01`（`G:\ansys_work\cae_auto\cases\prestressed_rv_case\chain01`）因把 FixedSupport 加到预应力 Modal 上而失败（`Modal fixed support state after assignment is 'UnderDefined'`）；保留为证据，修复见上表。

## 2. 数值结果（chain03）

### 2.1 静态段（与独立 static_loads 基准对照）

| 指标 | chain03 | 独立 static loads 基准（`test_pipeline.py` real schema example / `cantilever_loads_case`） | 说明 |
|---|---:|---:|---|
| max total deformation [m] | `9.25206439764284E-05` | `9.25206439764284E-05` | 完全一致 |
| max equivalent stress [Pa] | `95671233.86073157` | `95671233.860731572` | 完全一致 |
| reaction total [N] | `100.17512902672544` | `100.17512902672544` | 完全一致 |

说明：Static 阶段的载荷/固定面/材料与 `cantilever_loads_case` 相同（STEEL-LIKE-200GPA：E=200 GPa, ν=0.3, ρ=7850 kg/m³；重力 -Y 9.80665 m/s²；+Y 力 40 N 与 60 N 在 F_tip；Z 面 20 kPa）。这证明链式 Static 阶段复现了已验证的静力基准。

### 2.2 模态段（预应力生效）

`solve_out_modal.txt` 的 6 阶频率（Hz）：

| 阶次 | chain03（Static 预应力 + Modal） | 无预应力参考（`reports/G3_shock_feasibility.md`，默认 Structural Steel） | 差值 [Hz] |
|---:|---:|---:|---:|
| 1 | 723.7116231041 | 723.7238001822 | -0.01218 |
| 2 | 1761.769919560 | 1761.800913656 | -0.0310 |
| 3 | 4239.853195336 | 4240.101660487 | -0.2485 |
| 4 | 4532.134380473 | 4531.836172286 | +0.2982 |
| 5 | 8653.053780371 | 8653.065596150 | -0.0118 |
| 6 | 9433.730068715 | 9433.784783346 | -0.0547 |

说明：差值很小符合本夹具静态载荷相对弹性刚度较小的预期（重力 + 100 N + 20 kPa）；方向与幅度合理，且求解器日志明确输出已包含预应力。参考值为无预应力悬臂 benchmark，不是同一运行里的对照，因此只作为量级/变化方向的合理性检查，不当作严格的预应力灵敏度试验。

### 2.3 随机振动段（+Y 基础 PSD 20→20000 Hz，0.01 g²/Hz 平谱；1% 模板阻尼；6 阶）

| 量 | baseline（1× PSD） | scaled（4× PSD） | 比值 |
|---|---:|---:|---:|
| DirectionalDeformation max [m] | `4.826564691029489E-06` | `9.653129382058978E-06` | 2.0000 |
| EquivalentStressPSD max [Pa] | `5390301.5` | `10780603.0` | 2.0000 |

1σ 位移/等效应力取 baseline；4× 输入 PSD 得到 2× RMS 幅值，与现有 RV 线性度检查（平方根关系）一致。`results_after_update.json` 中 `DirectionalDeformation` 重开读回同样为 `4.826564691029489E-06 [m]`。

## 3. 输入/假设（自动写入结果）

- `workflow`: `prestress:static_structural -> modal_prestressed:modal -> base_rv:random_vibration`。
- 材料：单条显式 E/ν/ρ；原地修改导入模型的既有材料，读回核对；结果 `modified_single_material_in_place`。
- 模态：6 阶（`MaximumModesToFind=6` 读回）；超过未计算。预应力 Modal 通过与 Static 的 Pre-Stress 链接得到约束与刚度。
- 随机振动：模板默认 1% 阻尼（求解日志回读；`damping_ratio` 输入仍拒绝）；基础激励 +Y 正方向；PSD 幅值严格正；先 4× 再 1× 求解，最终工程状态为 1×。
- 网格：`--element-size-mm` 默认 2.0 mm；单活动体（body index 1）单 fixed（face 368）。
- 边界：固定约束只在 Static；PSD 的 `BoundaryCondition` 引用 Static 的 FixedSupport；Modal/RV 不额外加固定约束。
- 工具版本 `cae_auto 0.6.0`。

## 4. 离线验证

- 新增单测 `tests/unit/test_prestressed_workflow.py`：9 passed（契约/图校验、plan、resolver、脚本 ASCII+compile、指标摘要、旧 resolver 拒绝 workflow）。
- 全量 `tests/unit`：**2427 passed, 2 warnings in 13.99s**（2 个为既有 PyVista deprecation warnings；日志在 `G:\测试文件\结果\unit_tests_v060.log`）。
- 离线 `plan`：`single_route=static_prestressed_modal_random_vibration`，`one_shot_supported=true`，`blockers=[]`，`workflow_plan` 列出三步。

## 5. 限制

- 只支持这一条链：`static_structural → modal → random_vibration`；不支持 `static→modal→SRS`、热耦合、多材料、多活动体/接触装配、螺栓、时程冲击、分支/并行 DAG、`requested_metrics`；这些会显式拒绝。
- 多活动体/默认接触（例如两个独立 body 的腔体+盖板）尚未真机验证；当前 resolver 继承单活动体限制。
- 模态频率参考对照来自不同运行（不同时间、无预应力），仅作合理性检查；本报告不宣称网格收敛或工程验收。
- ANSYS 为第三方整合安装，许可/稳定性以每次 manifest 为准。
