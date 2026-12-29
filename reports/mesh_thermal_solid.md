# 验证报告：热网格模块-固体分支（mesh-thermal, medium: solid，v0.5.0 最终后端）

日期：2026-12-17~18；环境：ANSYS 2025 R2 v252（第三方整合安装）、仓库 `.venv` Python 3.12。
实现：`src/cae_auto/meshing/thermal/contract.py` + `thermal/solid/` + `backends/mechanical_mesh.py` + `backends/mechanical_study.py` + `common/`；规则/门槛：`config/mesh_defaults.yaml` 的 `thermal.solid` 段（与结构模块独立）。

**范围**：只做 Mechanical 固体导热/瞬态热/热应力前处理的网格（宿主模板 Steady-State Thermal，不求解）；**不做 Fluent 流体/共轭传热网格**，`medium: fluid` 显式拒绝（`docs/mesh_fluid_notes.md`）。**最终后端**只保留 `UseAdaptiveSizing=False` 修复（否则 v252 默认自适应开启时显式全局 `ElementSize` 被忽略）；`MeshOptimization/TargetQuality` 按用户要求暂缓、不在默认中。

## 结论

- **通过**：`mesh-thermal` 三档 `--all-levels`（单 Workbench/Mechanical 会话多档）真实运行全部 `succeeded`；`element_order=linear` 回读一致；face[24,25] 局部尺寸回读一致；控制项全过；热专属门槛全过；Manifest 哈希复验通过；节点/单元随档位单调增长（320→650→1296 节点，171→400→875 单元）。
- 热固体默认门槛（独立于结构）：EQ min ≥0.20、EQ avg ≥0.65、Skew ≤0.90、AR ≤10、Jac ≤20。
- 未做热求解，不宣称温度/热流数值收敛。

## 真实运行摘要（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/mesh/mesh_thermal_solid_beam/fastT`，单会话三档）

规格：`cases/mesh/thermal_solid_beam/mesh_spec.yaml`（同 100×12×12 mm 梁，auto 4.0 mm 基准，face[24,25] 局部加密，linear）。

| 档位 | 全局 / face 局部 mm | 节点 / 单元 | ElementQuality min/avg | Skew max | AR max | Jac max | 状态 |
|---|---|---:|---|---:|---:|---:|---|
| coarse | 5.600 / 4.200 | 320 / 171 | 0.9486 / 0.9486 | 1.31e-10 | 1.316 | 1.000 | succeeded |
| medium | 4.000 / 3.000 | 650 / 400 | 0.9436 / 0.9436 | 1.31e-10 | 1.333 | 1.000 | succeeded |
| fine | 2.857 / 2.143 | 1296 / 875 | 0.9792 / 0.9792 | 1.31e-10 | 1.191 | 1.000 | succeeded |

- 总体 `status=succeeded`、`monotonic_refinement_observed=true`、`manifest_verified=true`、`inventory_model_binding.verified=true`；三档 `controls_ok=true`（全局尺寸、Linear 阶次设置与网格后回读、UseAdaptiveSizing=False、曲率角 30°、GrowthRate 1.3、face[24,25] 位置/尺寸/行为/名称/类型/Suppressed 全一致）。
- 本次三档总耗时 **67.1 s**（Mechanical 会话内三档合计 7.6 s；其余为一次 Workbench+Mechanical 冷启动开销）；旧逻辑需三次独立冷启动。每档预览图 `mesh_preview_{coarse,medium,fine}.png` 均由 Mechanical 自动导出。
- 产物：`mesh_study_outcome.json`、`mesh_study_quality.json`、`mesh_study_report.md`、`mesh_study_mechanical.json`、各档 `mesh_preview_<level>.png`、`run_manifest.json`、`proj\proj.wbpj`（保存最后一次 fine 档网格）。报告内含 ANSYS 原生 Warning/Error 统计作为参考。

## 默认规则（thermal.solid，未变）

- auto 全局尺寸 = `min(bbox_diagonal/20, min_body_extent/3.0)`，夹在 `[0.05, 200]` mm；三档 coarse=×1.4、fine=÷1.4；局部尺寸同倍率缩放。
- 默认一次单元；如用于后续热应力请 `element_order: quadratic` 并复核结构兼容。
- 后端强制关闭自适应尺寸并在生成后回读核对；不启用 MeshOptimization/TargetQuality。

## 未验证 / 边界

- 不自动识别热源/热界面/对流边界；用户须在 `refinements` 中显式指定加密 body/face。
- 不做壳模型/薄层自动分层；薄层（导热垫/硅脂/灌封胶）建议建为独立薄 body 并在 `refinements` 给局部尺寸，使厚度方向达到 2–3 层以上（详见 `docs/MESHING.md` §1）。
- 数值收敛、热-结构耦合求解、瞬态时间步设置不在网格模块内。
- 用户真实热模型尚未验收；原始证据在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/mesh/mesh_thermal_solid_beam/fastT`。
