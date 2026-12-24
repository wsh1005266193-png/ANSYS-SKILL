# 链选择门与链接类型分类

用户要求由自己选择分析链，而不是由 agent 根据 case 字段自行拟定并连续执行；因此 v1.3.1 引入链目录（`cae-auto chains`）、`case.yaml` 顶层 `analysis_chain` 与 `plan`/`run-case` 链选择门。旧 `workflow`-only case 仍兼容映射为 legacy chain id 并给出告警。链门在选定链后输出 `chain_audit`，逐边区分：

- `result_coupled`：存在真实结果传递（如预应力、模态基、温度场），要求对应传递实现已验证；
- `shared_model`：该组合无法传递结果，只能共享几何/材料/网格/模型，由共享模型组独立求解；
- `single`：单分析链，无步骤间链接；
- `feasible_not_implemented`：ANSYS 语义上可成链但本技能尚未实现/未验证，报告并回到链门；
- `infeasible`：不能成为合法链，拒绝并回到链门初始位置。

考虑过的选项：自动按 case 字段推断 chain（否决：无法保证用户选择权与可审计性）；把未实现但理论可行链混入 `shared_model`（否决：掩盖真实兼容性）；只做固定链清单不做可行性报告（否决：用户要求遇到未兼容链先报告并判断能否成为链）。
