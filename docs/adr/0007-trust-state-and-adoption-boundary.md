# TrustState 与采用边界：Core 单一真相、fatal 阻断、失败不可伪装

2026-12-30 按《ANSYS-SKILL 改造实施方案》B-00/B-01 契约评审确认。目标：把「求解完成 / 回读验证 / 质量证据 / 工程采用」四层拆开，Core 统一计算 `TrustState`，CLI、review 与 UI 只消费不重算。

## 决策

1. **`TrustState` v1 枚举与字段按方案草案固化**，schema 见 `schemas/trust_state.schema.json`：
   - `execution`: `not_started|succeeded|failed`
   - `numerical`: `verified|partial_unverified|mismatch|unavailable`
   - `mesh`: `passed|unverified|not_enabled|failed|not_applicable`
   - `convergence`: `passed|unlinked|not_required|failed|unverified`
   - `acceptance_basis`: `provided|missing|not_applicable`
   - `geometry_gate`: `passed|standalone|stale|failed|not_applicable`
   - `contact_state`: `verified|unconfirmed|not_applicable`
   - `material_state`: `verified|model_default_confirmed|unverified|invalid|not_applicable`
   - `adoption_eligibility`: `exploratory|formal|limited|reject`
   唯一生成方为 `cae_auto.trust_state.evaluate_trust_state`；`review_summary.json`、`pipeline_result.json` 写入同一对象，`adoption.json` 保存写入时快照。
2. **fatal flag 清单集中定义**（`trust_state.FATAL_FLAGS`）：`solver_execution_failed`、`manifest_not_verified`、`transport_not_ok`、`readback_mismatch`、`readback_unavailable`、`solution_not_solved`、`mesh_quality_failed`、`convergence_failed`、`engineering_check_failed`（仅当 `blocks_adoption=true`）、`unsupported_or_unconfirmed_contact`、`material_input_invalid`。存在任一 fatal flag 时只允许 `rejected`；不得用填写 scope 的方式记录 `accepted_with_limitations`。
3. **采用资格与决策映射**：
   - `reject` → 只允许 `rejected`；
   - `exploratory` → 只允许 `rejected`（探索性运行不创建可用于正式采用的记录）；
   - `limited` → 允许 `rejected` / `accepted_with_limitations`（scope 必填）；
   - `formal` → 允许三种决策；`accepted_for_engineering` 额外要求显式 `operator` 与非空 `reviewer`。
4. **不能 formal 的非致命未决项**：`numerical=partial_unverified|unavailable`、`mesh=unverified|not_enabled`、`convergence=unlinked|unverified|failed`、`acceptance_basis=missing`、`geometry_gate=standalone|stale|failed|not_applicable`（无 study 绑定）、`contact_state=unconfirmed`、`material_state=unverified|invalid`、任一 `engineering_checks` 的 `blocks_adoption=true` 且状态不是 `pass`。`fail` 且 `blocks_adoption=true` 升为 fatal（`engineering_check_failed`）。
5. **`missing_material_properties` 与 `unknown_material_grade` 分级**：缺显式物性可在用户显式确认后走模型默认材料（`model_default_confirmed`）；拼错/未知牌号默认 `fix_input`。若兼容路径仍允许未知牌号回退模型默认材料，必须记录 `grade_unapplied` / `material_unverified` 并禁止 formal（`material_state=unverified`）。
6. **网格状态统一**：`default`（未启用质量证据）→ `unverified`；`explicit + quality_gates` 按门槛判定 `passed|failed`；`explicit` 无 gates → `not_enabled` 并入采用未决，不自动套参考门；只有显式 `quality_policy: disabled` 才允许不判质量门且强制 `accepted_with_limitations` + 非空 scope（不能覆盖 fatal）。
7. **多体接触**：未声明接触策略且存在多实体/未确认界面 → `contact_state=unconfirmed`，不能 formal；当前已支持的线性螺栓 `connection=beam` 不自动外推为通用接触。显式策略枚举 `bonded|frictionless|frictional|user_review_required`；未实现类型保持 `fix_input`/`confirm_required`。
8. **standalone 与 geometry gate**：无 `--study` 绑定记录 `geometry_gate=standalone`（不能静默 skip），默认只产生探索级结论；只有显式确认几何方法、来源与适用范围后（记录 `standalone_confirmed`）允许有限采用，仍不能绕过其它 fatal/未决项。`geometry_gate=stale|failed` 为 fatal/拒绝；stale 允许重新盘点/重新绑定但不自动恢复旧结论。
9. **`reading` 与 `readback_only`**：`partial_unverified` 不再返回 `ok=true`；`readback_only` 指标不等同于 initial/readback 比较通过。
10. **失败 run 不能伪装有条件接受**：`solver_execution_failed` 等 fatal 存在时 `validate_adoption` 仅接受 `accepted` 之外的 `rejected`；adoption 校验由 Core 统一执行，UI 不复制规则。
11. **operator / reviewer**：`operator` 必须显式提供并记录 `operator_source`（cli/env/user 不静默伪造）；正式采用要求 `reviewer` 非空。
12. **YAML 写回与同步冲突**（第二份评审吸收）：`sync-selections-from-project` 默认 fail-closed 返回 `review_stale`，提供显式 `--force`（在 `sync_result.json` 记录 `force_used`/`force_reason`）；写回前生成 `case.yaml.bak` 并在结果中记录 `backup_path`/`comment_loss_risk`。
13. **`study_status` 语义**：`stale` 包含 `case_changed`；新增 `geometry_stale`/`case_stale`/`result_current`，旧 run 不再显示为当前有效。

## 后果与遗留

- 新产物字段均为可选读取、强制生成；旧 `review_summary` 仍可读；旧 run 只读不重写。
- 后续 capability snapshot、engineering_checks、UI 采用表单均以本 ADR 的枚举与映射为准。
- C 阶段（EngineeringIntent / PlanProposal）不在本轮实施。
