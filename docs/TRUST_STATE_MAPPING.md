# TrustState 字段映射表（B-00 契约）

> 单一生成方：`cae_auto.trust_state.evaluate_trust_state`（Core）。
> Core/CLI 写盘与 UI 展示都引用同一对象；UI 与 Markdown 不自行推导 eligibility。

## 1. TrustState → 产物位置

| TrustState 字段 | pipeline_result.json | review_summary.json | adoption.json | UI |
|---|---|---|---|---|
| `schema_version` | `trust_state.schema_version` | `trust_state.schema_version` | `trust_state.schema_version` | `TrustState.schema_version` |
| `execution` | `trust_state.execution`（由 status/transport/manifest 得出） | `trust_state.execution` | 快照 | 复核检查项 |
| `numerical` | `trust_state.numerical`（readback 分类） | `trust_state.numerical` + `numerical_checks.readback_consistency.classification` | 快照 | 回读一致/部分未验证/不一致/不可用 |
| `mesh` | `trust_state.mesh`（由 metrics/verification） | `trust_state.mesh` + `mesh_quality.status` | 快照 | 网格质量徽标/未决项 |
| `convergence` | `trust_state.convergence` | `trust_state.convergence` + `numerical_checks.convergence.linked/converged` | 快照 + `linked_convergence` | 收敛研究关联 |
| `acceptance_basis` | `trust_state.acceptance_basis` | `trust_state.acceptance_basis` | 快照 | 缺许用值时禁止 formal |
| `engineering_checks` | `trust_state.engineering_checks` | `trust_state.engineering_checks` | 快照 | 逐条检查与中文解释 |
| `geometry_gate` | `trust_state.geometry_gate` | `trust_state.geometry_gate` | 快照 | standalone/stale 提示 |
| `contact_state` | `trust_state.contact_state` | `trust_state.contact_state` | 快照 | 未确认接触阻断 |
| `material_state` | `trust_state.material_state` | `trust_state.material_state` | 快照 | 材料未验证/未知牌号 |
| `adoption_eligibility` | `trust_state.adoption_eligibility` | `trust_state.adoption_eligibility` | 快照 | 可用决策集合来源 |
| `fatal_flags` | `trust_state.fatal_flags` | `trust_state.fatal_flags` + `unresolved_flags` | 「快照」+ `unresolved_flags` | 禁用接受选项 |
| `unresolved_flags` | `trust_state.unresolved_flags` | `unresolved_flags`（顶层兼容字段） | `unresolved_flags` | 逐条列出 |
| `reasons` | `trust_state.reasons` | `trust_state.reasons` | 快照 | 中文解释/建议动作 |

## 2. Core 输入来源

| TrustState | 来源字段 |
|---|---|
| `execution` | `pipeline_result.status`、`transport_ok`、`manifest_verified`、`solver_status_unknown` |
| `numerical` | `verification.numerical_checks.readback_consistency.classification`（`complete_verified|partial_unverified|mismatch|unavailable`） |
| `mesh` | `mesh_quality.status`（`pass|fail|not_enabled|not_available`）与 `case.mesh.decision` / `quality_policy` |
| `convergence` | `numerical_checks.convergence`（linked/status/converged/linkage_verified） |
| `acceptance_basis` | `case.acceptance` 或等价限值字段存在→`provided`，缺省→`missing`（不适用路由→`not_applicable`） |
| `engineering_checks` | `engineering_checks.evaluate_all(...)`（B-05） |
| `geometry_gate` | study 绑定校验（passed/stale/failed）或 standalone（无 `--study`） |
| `contact_state` | 多实体/接触策略：`verified|unconfirmed|not_applicable` |
| `material_state` | 材料解析结果：`verified|model_default_confirmed|unverified|invalid|not_applicable` |

## 3. 采用校验（`validate_adoption`）

- `fatal_flags` 非空 → 只接受 `rejected`；
- `adoption_eligibility`：
  - `reject` / `exploratory` → 只接受 `rejected`；
  - `limited` → `rejected` 或 `accepted_with_limitations`（scope 必填）；
  - `formal` → 三种均可；`accepted_for_engineering` 要求 `operator` 且 `reviewer` 非空；
- `operator_source`：`cli`（显式参数）/ `user`（显式环境）/ 缺省报错，不再静默用环境变量冒充本人；
- adoption.json 保存 `trust_state` 快照（写入时），以及 `decision/reason/scope/operator/reviewer/linked_convergence`。

## 4. 兼容规则

- 旧 `review_summary` 无 `trust_state` 时仍可读取；新 `review-run` 重新生成时补齐。
- 旧 `readback_consistency.status`（`compared` / `readback_only` / `not_available`）在读取时映射到新 classification：`compared→complete_verified`、`readback_only→partial_unverified`、`not_available→unavailable`、`mismatch→mismatch`。
- 旧 `adoption.json` 无 `trust_state`/`operator_source` 时保持只读兼容；新记录强制写入。
