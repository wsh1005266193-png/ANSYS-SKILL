# 验证报告：结构网格模块（mesh-structural，v0.5.0 最终后端）

日期：2026-12-17~18；环境：ANSYS 2025 R2 v252（第三方整合安装）、仓库 `.venv` Python 3.12。
实现：`src/cae_auto/meshing/structural/` + `backends/mechanical_mesh.py` + `backends/mechanical_study.py` + `common/`；规则/门槛：`config/mesh_defaults.yaml` 的 `structural` 段（与热模块独立）。

**最终后端行为（用户范围确认后）**：只保留第 1 项修复——显式 `UseAdaptiveSizing = False` 并在 GenerateMesh 后回读为 False（否则 v252 默认开启自适应尺寸时显式全局 `ElementSize` 被忽略）；**`MeshOptimization/TargetQuality` 按用户要求暂缓，不是默认行为**（代码中已移除赋值与回读，仅在实验记录中保留其效果数据）。DZ097 参考件交付的截图/工程来自含该实验开关的原型运行，用户已接受其外观，但该件不作为默认后端指标依据。

## 结论

- **通过**：`mesh-structural` 单档与 `--all-levels`（**单 Workbench/Mechanical 会话多档**）均在真实 Mechanical 中仅生成网格（`finalize_update=False`）、回读核对、写 RunManifest 与预览图。
- **正例三档**（`mesh_structural_beam_refined / fastS`，单会话）：coarse/medium/fine 全部 `succeeded`、控制项与门槛全过、Manifest 哈希复验通过；节点 2110→6313→13376、单元 348→1200→2695 单调增长。
- **负例**（`mesh_structural_cantilever / fastQ`）：严格默认门槛如实判 `quality_failed`（EQ min 0.0947<0.30、AR max 16.563>5；EQ avg 0.957、Skew max 0.772、Jac max 6.32 通过），controls 通过，Manifest `failed`，退出码 1。证明质量门禁有效，未放宽凑通过。

## 真实运行摘要（最终后端，全部 `inventory_model_binding.verified=true`、`manifest_verified=true`）

| 运行（外部 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/mesh/`） | 模式/档位 | 节点 / 单元 | ElementQuality min/avg | Skew max | AR max | Jac max | 状态 |
|---|---|---|---|---|---|---|---|
| `mesh_structural_beam_refined\fastS`（三档，单会话） | coarse（global 5.6 mm；body 3.5 / face 2.8） | 2110 / 348 | 0.9596 / 0.9596 | 1.31e-10 | 1.333 | 1.000 | succeeded |
| 同上 | medium（4.0；2.5 / 2.0） | 6313 / 1200 | 0.9734 / 0.9734 | 1.31e-10 | 1.250 | 1.000 | succeeded |
| 同上 | fine（2.857；1.786 / 1.429） | 13376 / 2695 | 0.9977 / 0.9977 | 1.31e-10 | 1.061 | 1.000 | succeeded |
| `mesh_structural_beam\fastB`（无局部加密，auto 4.0 mm，medium） | single | 1440 / 225（Hex20） | 1.000 / 1.000 | 1.31e-10 | 1.000 | 1.000 | succeeded |
| `probe_struct_prog_hard\fastPH`（program_controlled + body[0] 3.0 mm hard） | single | 3035 / 528 | 0.99993 / 0.99993 | 1.31e-10 | 1.010 | 1.000 | succeeded |
| `mesh_structural_cantilever\fastQ`（auto 3.333 mm；body 2.5 / face 1.5） | single medium | 21764 / 4449 | **0.0947** / 0.9570 | 0.7722 | **16.563** | 6.320 | **quality_failed**（2 项失败） |

- 三档控制项回读（生成后）全 true：全局尺寸、ElementOrder（设置与网格后均 Quadratic）、UseAdaptiveSizing=False、CaptureCurvature、CurvatureNormalAngle、GrowthRate、body/face sizing 的选中/回读位置 ID、尺寸、行为、名称/类型、Suppressed 全部一致。
- 单档 `fastQ` 控制项通过；门槛失败 2 项（element_quality_min、aspect_ratio_max）；`status=quality_failed`、`manifest_stage_status=failed`、退出码 1。
- 预览图均已由 Mechanical 自动导出（`mesh_preview.png` 或 `mesh_preview_<level>.png`）；三档报告 `mesh_study_report.md` 内含各档指标与 ANSYS 原生 Warning/Error 统计（参考）。

## 提速验证（用户关切）

- 旧逻辑：`--all-levels` 依次为每档启一个 Workbench/Mechanical 批处理（每次约 45–65 s 的冷启动/导入/Mechanical 启动固定开销，外加很短的 GenerateMesh）。
- 新逻辑：**一次 Workbench/Mechanical 冷启动**，在同一 Mechanical 会话内按 coarse→medium→fine 循环：删除上一档 sizing → `ClearGeneratedData()` → 重设全部控制项 → GenerateMesh → 回读/预览；每档生成结果与单独运行一致（fastS：2110/6313/13376 节点、348/1200/2695 单元，与单档值相同）。
- 实测：fastS **三档总耗时 65.9 s**（其中 Mechanical 会话执行三档共 8.0 s：GenerateMesh 3.096/1.266/1.819 s；其余约 58 s 为 Workbench+Mechanical 冷启动，只发生一次）；单档 fastB/fastQ/fastPH 耗时 56.8/60.8/63.1 s。三档研究现在≈单档一次运行的时间。
- 单档运行仍主要是 ANSYS 冷启动固定开销；本版未引入常驻服务，未做跨命令复用会话。

## 未验证 / 边界

- 仅生成网格与质量证据，不求解、不做数值收敛对照；三档数值收敛需另行求解比较。
- 自动识别应力集中区/接触对/螺栓孔未实现；局部加密由 `refinements` 显式给出。
- Meshing 方法控制（Sweep/MultiZone 等）与 MeshOptimization/TargetQuality 未纳入默认（后者按用户要求暂缓）。
- 用户真实产品验收：DZ097 为参考样件（使用已暂缓的实验开关运行，用户已接受外观），不代表默认后端输出；其它真实产品尚未验收。原始证据均在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/mesh/...`。
