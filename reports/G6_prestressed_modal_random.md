# G6 — Static → 预应力 Modal → Random Vibration 真机基准（v0.6.1，chain05）

- 日期：2026-12-18（Asia/Shanghai）
- 结论：**通过**。在 ANSYS 2025 R2（v252）Mechanical 中用同一个 shared Model 建成并求解三个分析：Static Structural（重力 + 2 个 tip force + 20 kPa pressure + 固定约束）→ 预应力 Modal → 基础 +Y PSD Random Vibration。`run_case` 返回 `succeeded`，`transport_ok=true`，`manifest_verified=true`。
- 输入契约：`cases/_benchmarks/prestressed_rv_case/case.yaml`；用户测试副本在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/prestressed_rv_case/`（含 `run_test.py`、夹具、带 `model_sha256` 的 inventory）。
- 原始运行：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/prestressed_rv_case/chain05`（含完整 Workbench 项目 `proj\proj.wbpj`）。
- 关键证据副本：`G:\测试文件\结果\chain05\`。
- 运行时长：`duration_s=102.032`。
- manifest：`tool_version=0.6.1`，`final_status=succeeded`；离线 `load_manifest` + `verify_evidence_hashes` 返回 `verify_ok=True, failures=()`。
- 交叉对照（单族静力）：`cases/_benchmarks/cantilever_loads_case` → `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/audit_v061/cantilever_loads_case/audit01`（v0.6.1）得到与 chain05 Static 段**完全一致**的三项指标与相同网格回读，副本在 `G:\测试文件\结果\audit_static01\`。

## 1. 链路实现（v252 实测事实）

| 项 | 实测结果 | 证据 |
|---|---|---|
| 三分析并存 | `Random Vibration:Spectrum \| Static Structural:Static \| Modal:Modal` | `chain05/results.json`；探针 `chain_api_probe_r01` |
| Static→Modal 链接 | `modal` 的 `InitialCondition` 设置 `PreStressEnvironmentModalIC = static` 成功；名称由 `Pre-Stress (None)` 变为 `Pre-Stress (Static Structural)`，状态 `FullyDefined` | `chain_api_probe_r01`、`chain05/results.json`、`results_after_update.json` |
| Modal→RV 链接 | `rv` 的 `InitialCondition.ModalEnvironmentPSDIC = modal` 成功；名称 `Modal (Modal)` | 同上 |
| 固定约束位置 | 只在 Static 上 `AddFixedSupport()` 得到 `FullyDefined`；在预应力 Modal 或 Spectrum 上 `AddFixedSupport()` 停在 `UnderDefined`；PSD `BoundaryCondition` 指向 Static FixedSupport 时 `PSD` 为 `FullyDefined` | `chain_fixed_probe_r01/probe_results.json`（复制于 `G:\测试文件\结果\chain05\probe_chain_fixed_support_r01.json`） |
| 求解顺序与驱动 | `model.Solve(True)` 一次解完三分析；最终三分析 `Solved` | `chain05/results.json`、`results_after_update.json` |
| 预应力生效证据 | `solve_out_modal.txt` 含 `PERTURB: Enabling perturbation analysis with prestressed modal solution.` 与 `PRESTRESS EFFECTS INCLUDED IF AVAILABLE . . . .YES` | `chain05/solve_out_modal.txt` |
| Update 后持久化 | Workbench `Update` 后 readback：`readback_status=OK`，static/modal/spectrum 均 `Solved`，链接名称保持，PSD `FullyDefined`，结果与 setup 阶段一致 | `chain05/results_after_update.json`、`journal_log.txt` |
| 网格控制回读（v0.6.1 修复） | `mesh_use_adaptive_sizing_readback=False`；`mesh_element_size_requested_mm=2.0`；`mesh_element_size_readback="0.002 [m]"`（解析为 2.0 mm，setup 内已校验） | `chain05/results.json` |

失败保留：`chain01`（在预应力 Modal 上加 FixedSupport 导致 `UnderDefined`）；`chain02`/`chain03`/`chain04` 为早期实现与修复过程运行（详见 CHANGELOG）。旧 v0.6.0 的 chain03 中 `ElementSize` 被 `UseAdaptiveSizing=True` 覆盖而未真正生效；v0.6.1 修复后以 chain05 为正式证据。

## 2. 数值结果（chain05，显式 2.0 mm 网格）

### 2.1 静态段（与独立 static loads 基准对照）

| 指标 | chain05 | 独立 static loads v0.6.1（audit01，同一载荷/材料） | 说明 |
|---|---:|---:|---|
| max total deformation [m] | `9.369746612566844E-05` | `9.369746612566844E-05` | 完全一致 |
| max equivalent stress [Pa] | `97491749.75439776` | `97491749.75439776` | 完全一致 |
| reaction total [N] | `100.1751253418224` | `100.1751253418224` | 完全一致 |

说明：STEEL-LIKE-200GPA：E=200 GPa, ν=0.3, ρ=7850 kg/m³；重力 -Y 9.80665 m/s²；+Y 力 40 N 与 60 N 在 F_tip；Z 面 20 kPa；固定面 368；显式 2.0 mm 网格（UseAdaptiveSizing=False）。

### 2.2 模态段（预应力生效）

`solve_out_modal.txt` 的 6 阶频率（Hz）：`717.5546738133, 1756.171275134, 4105.337417879, 4546.712252485, 8253.530754545, 8631.063010686`。求解器日志明确输出已包含预应力；非零频率与约束设置一致。与旧 chain03（自适应网格）或其他网格下的参考频率不再直接对比（网格已从被忽略的默认自适应变为显式 2.0 mm）。

### 2.3 随机振动段（+Y 基础 PSD 20→20000 Hz，0.01 g²/Hz 平谱；1% 模板阻尼；6 阶）

| 量 | baseline（1× PSD） | scaled（4× PSD） | 比值 |
|---|---:|---:|---:|
| DirectionalDeformation max [m] | `4.855186944041634E-06` | `9.710373888083268E-06` | 2.0000 |
| EquivalentStressPSD max [Pa] | `5419633.25` | `10839266.5` | 2.0000 |

1σ 位移/等效应力取 baseline；4× 输入 PSD 得到 2× RMS 幅值，与现有 RV 线性度检查一致。

相对旧 chain03（v0.6.0，2.0 mm 被自适应尺寸忽略）的变化：静力位移 +1.27%、静力应力 +1.90%、RV 1σ 位移 +0.59%、RV 1σ 应力 +0.54%。这是网格真正按 2.0 mm 生成后的结果变化，v0.6.0 的旧数值不再作为当前版本基准。

## 3. 输入/假设（自动写入结果）

- `workflow`: `prestress:static_structural -> modal_prestressed:modal -> base_rv:random_vibration`。
- 材料：单条显式 E/ν/ρ；原地修改导入模型的活动材料，读回核对；结果 `modified_single_material_in_place`。
- 模态：6 阶（`MaximumModesToFind=6` 读回）；超过未计算。
- 随机振动：模板默认 1% 阻尼（求解日志回读；`damping_ratio` 输入仍拒绝）；基础激励 +Y；PSD 幅值严格正；先 4× 再 1× 求解，最终工程状态为 1×。
- 网格：`--element-size-mm` 默认 2.0 mm；v0.6.1 起强制 `UseAdaptiveSizing=False` 并在 GenerateMesh 后回读实际 `ElementSize`，不一致即失败。
- 边界：固定约束只在 Static；PSD 的 `BoundaryCondition` 引用 Static 的 FixedSupport；Modal/RV 不额外加固定约束。
- 工具版本 `cae_auto 0.6.1`；inventory 已绑定 `model_sha256`。

## 4. 离线验证（v0.6.1）

- 新增/扩展单测：`tests/unit/test_prestressed_workflow.py`（9）、`tests/unit/test_pipeline_validation.py`（管线校验/单位/绑定/快照/故障注入）、`tests/unit/test_runtime.py`（租约/超时/readback 缺失，15）、`tests/unit/test_contract.py`（17）、各模板网格/回读断言等。
- 全量 `tests/unit`：见 `G:\测试文件\结果\unit_tests_v061.log`（最终运行 2457 passed，2 个既有 PyVista deprecation warnings）。
- 离线 `plan`（`G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/prestressed_rv_case/case.yaml`）：`single_route=static_prestressed_modal_random_vibration`，`one_shot_supported=true`，`blockers=[]`，`workflow_plan` 列出三步。

## 5. 限制

- 只支持 `static_structural → modal → random_vibration` 单链；不支持 `static→modal→SRS`、热耦合、多材料、多活动体/接触装配、螺栓、时程冲击、分支/并行 DAG、`requested_metrics`；这些会显式拒绝。
- 多活动体/默认接触（例如两个独立 body 的腔体+盖板）尚未真机验证；当前 resolver 仍是单活动体限制。
- 未做网格无关性/收敛研究；本报告只证明显式 2.0 mm 网格控制真实生效且链路求解成功。
- ANSYS 为第三方整合安装，许可/稳定性以每次 manifest 为准。
