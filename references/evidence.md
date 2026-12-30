# 证据、TrustState 与采用

## Core 单一真相

- `TrustState` v1 由 `cae_auto.trust_state.evaluate_trust_state` 生成；schema：`schemas/trust_state.schema.json`；决策记录：`docs/adr/0007-trust-state-and-adoption-boundary.md`、`docs/adr/0008-engineering-checks-and-tolerances.md`。
- 写入位置：`pipeline_result.json.trust_state`、`review_summary.json.trust_state`、`adoption.json.trust_state`（写入时快照）。UI 只消费 `review_summary.trust_state`，不自行推导资格。

## 字段与枚举

| 字段 | 值 |
|---|---|
| `execution` | `not_started` / `succeeded` / `failed` |
| `numerical` | `verified` / `partial_unverified` / `mismatch` / `unavailable` |
| `mesh` | `passed` / `unverified` / `not_enabled` / `failed` / `not_applicable` |
| `convergence` | `passed` / `unlinked` / `not_required` / `failed` / `unverified` |
| `acceptance_basis` | `provided` / `missing` / `not_applicable` |
| `geometry_gate` | `passed` / `standalone` / `stale` / `failed` / `not_applicable` |
| `contact_state` | `verified` / `unconfirmed` / `not_applicable` |
| `material_state` | `verified` / `model_default_confirmed` / `unverified` / `invalid` / `not_applicable` |
| `adoption_eligibility` | `formal` / `limited` / `exploratory` / `reject` |

- `engineering_checks` 每项：`check_id/status(pass|warn|unverified|fail)/inputs/observed/threshold/evidence/message/blocks_adoption`。
- `acceptance_basis=missing` 表示用户未提供工程限值（如 `acceptance.limits`），不能由 AI 猜默认许用值；缺限值不能 formal。

## fatal flags 与采用阻断

- fatal：`solver_execution_failed`、`manifest_not_verified`、`transport_not_ok`、`readback_mismatch`、`readback_unavailable`、`solution_not_solved`、`mesh_quality_failed`、`convergence_failed`、`engineering_check_failed`（仅 `blocks_adoption=true`）、`unsupported_or_unconfirmed_contact`、`material_input_invalid`、`geometry_gate_stale`、`geometry_gate_failed`。
- 任一 fatal → 只能 `rejected`；`accepted_with_limitations` 不能覆盖 fatal。
- 不能 formal 的非致命未决：`numerical=partial_unverified|unavailable`、`mesh=unverified|not_enabled`、`convergence=unlinked|unverified`、`acceptance_basis=missing`、`geometry_gate=standalone`、`material_state=unverified|model_default_confirmed`、任何 `engineering_checks` 的 `blocks_adoption=true` 且非 pass。
- `rejected`：只需 reason；`accepted_with_limitations`：必须非空 scope；`accepted_for_engineering`：必须显式 operator + 非空 reviewer；`standalone` 有限采用必须 `standalone_confirmed=true`/`--accept-standalone`。

## readback 分类

- `complete_verified`：存在实际 initial/readback 比较且全部通过（`ok=true`）。
- `partial_unverified`：仅部分指标可验证或仅有 `readback_only`（`ok!=true`，不等同于比较通过）。
- `mismatch`：任一比较不一致（fatal）。
- `unavailable`：无可用比较指标（fatal）。

## 能力与来源证据

- `capability_snapshot.json`（每个 run；CLI `--study` 也写 study 根）：`tool_version`、`source_revision`（git head/tag/dirty/package/tool）、`solver_environment`（ansys_version/awp_root252/python_version）、`route`、`status`（`verified|implemented_unverified|planned|blocked`）、`verified_revision`、`verified_matrix_ref`、`limitations`、`required_confirmations`、`source_state`。
- `run_manifest.json`：inputs SHA-256、stage evidence SHA-256、`source_revision`、`capability_snapshot{path,sha256,route,status}`、`study_binding{mode,geometry_gate,...}`。
- 只有当前 commit clean 且在 `VERIFIED_ROUTES` 登记真机证据才会 `verified`；dirty 工作树限制含“不能等同发布验证”。

## 选取与交付

- `review_summary.md` 含 `## 5. trust_state` 与工程检查表；readback 段列出未验证指标与 `readback_only` 说明。
- `engineering_checks` 容差临时默认见 `docs/adr/0008-engineering-checks-and-tolerances.md`；真机校准前不宣称“自动工程验收”。
- 旧 `review_summary`（无 `trust_state`）仍可读，但 UI 视为未验证、只能拒绝或重新生成摘要；旧 `adoption.json` 只读兼容。
