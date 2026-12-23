# Verified Matrix（真机验证矩阵）

> 只登记真实机器（Windows + ANSYS 2025 R2 v252）实际运行并通过的版本/commit/日期/证据路径。
> 未运行的流程保持 `未验证`；离线单测通过不等于真机通过。
> 注：2026-12-23 真机运行记录生成时的 package_version 为改名前的历史值；随后按用户要求将版本号统一为 v1.3.0（线上 v1.2.0 + 0.1.0），除版本字符串与状态文档外代码未变，证据 JSON 保留原运行值。

| 流程 | 最后通过版本 | commit / tag | 日期 | 证据路径 | 备注 |
| --- | --- | --- | --- | --- | --- |
| 静态悬臂（Static） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/cantilever_static/rel_120607_static` | release_check 9/9 passed；succeeded、manifest_verified |
| 静态 + 螺栓（bolt_cover_case） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/bolt_cover_case/rel_120607_bolts` | succeeded、manifest_verified、transport_ok |
| 多材料/多体（two_bar_multimaterial） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/two_bar_multimaterial/rel_120607_multi` | succeeded、manifest_verified |
| 稳态热/热材料（thermal_material） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/thermal_material_case/rel_120607_thermal` | succeeded、manifest_verified |
| 热-结构耦合（coupled_thermal_case） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/coupled_thermal_case/rel_120607_coupled` | succeeded、manifest_verified；带 `--allow-model-default-material` |
| 预应力模态 + 随机振动（prestressed_rv） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/prestressed_rv_case/rel_120607_prv` | succeeded、manifest_verified |
| 随机振动（rv_case） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/cantilever_modal_rv_case/rel_120607_rv` | succeeded、manifest_verified |
| 响应谱 SRS（shock_srs_case） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/runs/cantilever_shock_srs_case/rel_120607_srs` | succeeded、manifest_verified |
| 网格结构（mesh-structural 三档） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/release_20261223_full/mesh_runs/mesh_structural_beam_refined/rel_120607_mesh` | 正例 `structural_beam_refined` 三档 succeeded、quality_gates_passed、单调细化；首次矩阵误用负例 `structural_cantilever`（文档预期 quality_failed）8/9，保留在 `release_20261223`；修正后 9/9 见 `release_matrix/verified_matrix_2026-12-23_120607.json` |
| 热静力链（steady → static，unit_sync/StandardNMM） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/dz097_remediation_20261223/thermal_static_chain/runs/phase2_thermal_chain/thermal_r04` | `succeeded`、manifest_verified、三场 Solved、unit_sync/StandardNMM；见工作区 README |
| N1 balanced/AspectRatio 探针 | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/dz097_remediation_20261223/probes/v252_warning_limit/mesh_runs/n1_warning_limit_probe/n1probe02` | balanced + max_aspect_ratio=5.0 的 applied_limit 回读生效；Skewness 1.0 被夹到 0.9；见工作区 README |
| DZ097 T1 增加模态阶数（maximum_modes 20 / target 3000Hz） | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/dz097_remediation_20261223/T1_modal/runs/dz097_full_pipeline/r_t1` | `succeeded`、manifest_verified、20 阶最高 3975.09 Hz、modal_coverage sufficient=true、RV 1σ 应力较 6 阶 +0.066%（0.066054%）；见 T1 review_summary |
| DZ097 T2 盖板 R1.7 孔面局部加密三档 | v1.3.0（tag 发布；离线+真机） | tag v1.3.0（运行基线 ec58666 + 工作树） | 2026-12-23 | `G:/AI/04_tests/dz097_remediation_20261223/T2_local_refine/runs/dz097_full_pipeline/r_t2_089`（及 r_t2_060/r_t2_042；汇总 `T2_local_refine/summary.json`） | 三档均 `succeeded`、manifest_verified；静力峰值 0.4917/0.5890/0.6706 MPa 未收敛、未追阈值，峰值定位与 `located=false` 见 summary；不覆盖旧证据 |

## 记录格式

`scripts/release_check.py --workspace G:/AI/04_tests/release_<date>` 生成的
`release_matrix/verified_matrix_<date>_<time>.md/json` 为原始记录；把通过行（含
`last_pass_version`、`commit`、`date`、`evidence_path`）手工汇总到本表。失败/跳过不得写入“通过”。
