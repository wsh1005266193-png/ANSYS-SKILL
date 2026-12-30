# 工程合理性检查与容差策略（B-05）

2026-12-30 按实施方案 B-05 定稿。目标：在 `TrustState` 的 `engineering_checks` 中提供统一检查协议（`pass|warn|unverified|fail` + `blocks_adoption`），不以复杂算法冒充自动工程验收。

## 决策

1. **检查协议**：每项输出 `check_id/status/inputs/observed/threshold/evidence/message/blocks_adoption`，schema 见 `schemas/trust_state.schema.json` 的 `EngineeringCheck`。
2. **采用阻断**：
   - `status=fail` 且 `blocks_adoption=true` → fatal `engineering_check_failed`，只允许 `rejected`（不得用 scope 伪装 limited）；
   - `status=warn|unverified` 且 `blocks_adoption=true` → 进入 `unresolved_flags`（`engineering_check_warn:<id>` / `engineering_check_unverified:<id>`），阻止 formal，允许 limited + 必填 scope；
   - `blocks_adoption=false` 仅提示，不阻断 formal。
3. **容差按分析族与单位制各自声明**（`engineering_checks.DEFAULT_TOLERANCES`），不设全局统一百分比：
   - 静力反力平衡：相对偏差 `static_reaction_relative = 0.01`（1%，按用户确认的默认口径）；单位 N；
   - 热能平衡：相对偏差 `thermal_energy_relative = 0.05`（5%，临时值，缺少回读证据时仍标 `unverified`）；
   - 瞬态时间分辨率：至少 10 步（`transient_min_steps=10`）且时间步不大于激励/热源时间表特征间隔；
   - 以上均为**临时保守默认**，真实 v252 探针校准后再在 `docs/VERIFIED_MATRIX.md` 登记；校准前不得宣称“自动工程验收”。
4. **静力最低检查**：
   - 反力平衡：`expected_support_reaction_N` 接入正式检查；外力合力由 `loads[].vector_N` 求和，重力由 `inventory` 活动体质量 × 加速度向量计算；压力/力矩无法离线推导预期合力时标 `unverified`（不伪称已核对）；`metrics.reaction_total_N` 缺失标 `unverified`；偏差超过容差标 `fail`；
   - 约束/载荷面：约束为空、目标缺少规则、规则解析为空 → `fail`；固定面与载荷面重叠 → `warn`（`blocks_adoption=false`，提示人工确认）。
5. **热最低检查**：
   - 热源/热边界存在且选择器可追溯（缺规则/空热源 `fail`）；
   - 温度范围/方向/单位：非有限、低于绝对零度、min > max → `fail`；
   - 能量平衡：无热输入或缺少回读证据 → `unverified`（不得宣称热结果已验证）；有 `heat_balance` 类回读时按容差判定 `pass/fail`。
6. **动态最低检查**：
   - RV：沿用 `modal_plan` 的频带覆盖计算；`sufficient=true`→`pass`，`false`→`warn`（覆盖不足阻断 formal），缺失→`unverified`；
   - SRS/harmonic：激励频带最高频率对比模态提取最高频率，不足 `warn`、缺失模态频率 `unverified`、缺频谱/频率范围 `fail`；与 RV `modal_coverage` 分开命名（`srs.frequency_band` / `harmonic.frequency_band`）；
   - harmonic 输入：频率范围/步数、阻尼、相位、峰值频率回读缺项分别 `unverified/fail`；
   - transient：时间步与总时长、历史/时间表边界、激励特征分辨率。
7. **疲劳**：检查 S-N 曲线、加载类型/均值应力、应力分量与缩放系数是否显式；上游静力 run 绑定由 adoption linked evidence 复核；缺失标 `unverified`，结构缺失标 `fail`。
8. **展示**：`review_summary.json` 顶层与 `trust_state.engineering_checks` 同步输出；Markdown `## 5. trust_state` 列出检查表。

## 后果与遗留

- 默认 `blocks_adoption=true` 会让压力载荷静力、热能量平衡等缺证据场景停在 `limited` 而非 `formal`，这是保守预期；补充相应回读探针后收紧。
- 真机正负例探针（每族至少 1 正例、1 负例、1 边界/单位制）列入 B-05 真机窗口；离线单测覆盖纯函数。
