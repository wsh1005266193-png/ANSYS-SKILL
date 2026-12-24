# 共享模型组（shared_model）在 v1.3.1 的执行范围

`shared_model` 指分析之间**传不了结果**、只能共享几何/材料/网格/模型的组合，不是“选择不传结果”。v1.3.1 需要真正执行共享模型多分析，而不是只登记：

- 支持基础独立分析类型任选 2 种及以上（不同类型各一个）：`static_structural`、`steady_thermal`、`transient_thermal`、`modal`（无预应力独立模态）；
- 同一 Workbench 项目/Mechanical Model 内共享 Geometry、Engineering Data/材料、Model（含 Mesh），不建立结果传递连接，各分析独立求解并分块汇总结果；
- 同类型多载荷工况、复杂动态分析（RV/SRS/harmonic/transient MSUP/fatigue/topology）加入共享组列入 ROADMAP；
- 链目录不穷举组合，采用共享模型组定义动态组合并由 `plan` 展开/校验。

考虑过的选项：只在目录标 planned 不执行（否决：用户要求 v1.3.1 落实）；v1.3.1 支持所有分析类型任意组合（否决：复杂动态模板需要大量新探针，范围失控）。全流程独立仿真 UI 暂缓，但在 `docs/ROADMAP.md` 中保留，从 v1.3.1 之后逐个小版本推进。
