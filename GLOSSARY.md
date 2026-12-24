# ANSYS-SKILL 术语表

本技能用于描述 ANSYS Mechanical 分析链、结果衔接与共享模型多分析执行；以下为链选择门相关术语。

## 链与门控

**分析链（analysis chain）**：
用户在链选择门中选定的一组分析步骤，可以是单分析、结果传递链或**共享模型组**。
_Avoid_: 流程模板、任务链、workflow（仅指旧字段）

**链选择门（chain gate）**：
在 `plan`/`run-case` 前要求显式 `analysis_chain`，并报告链状态、链接类型与可行性检查结果的门控。
_Avoid_: 路由选择、自动选链

**链接类型（link type）**：
分析链相邻步骤之间的关系类型，取值 `result_coupled`、`shared_model` 或 `single`。
_Avoid_: 连接方式、耦合模式

**结果传递（result_coupled）**：
上游分析的结果作为下游分析的输入（如预应力、模态基、温度场），在 Workbench 中对应专属数据传递链接。
_Avoid_: 耦合链、数据共享

**共享模型组（shared_model）**：
多个彼此**无法传递结果**的分析在同一 Mechanical Model 内共享几何、材料、网格/模型的组合；各分析独立求解。
_Avoid_: 共享结果、并行链、仅共享（缺少模型语义）

**共享资源（shared resources）**：
共享模型组中由全部分析共用的 Geometry、Engineering Data/材料与 Model（含 Mesh）。

**可成链未实现（feasible_not_implemented）**：
ANSYS/Workbench 语义上可以形成结果传递链，但本技能当前尚未实现或未通过真机验证的链。
_Avoid_: 不支持链

**非法链（infeasible）**：
物理上或 ANSYS/Workbench 语义上不能成立的链，链门拒绝并回到选择入口。

**链审计（chain audit）**：
`plan` 输出中的结构化检查结果，列出所选链的步骤、每条边的链接类型、传递内容、实现/验证状态与共享资源。

**单分析链（single-step chain）**：
只包含一个分析步骤的链（如 `steady_thermal`、`transient_thermal`），链目录中同样需要显式选择。
