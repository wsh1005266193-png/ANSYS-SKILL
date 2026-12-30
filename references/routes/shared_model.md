# 路由 `shared_model`

- kind: `shared_model`
- handler: `未迁移（影子注册表）`
- 选择器用途：materials, supports, loads, thermal_source, thermal_convection, topology_design_region, topology_exclude_region
- 默认 RST 系统：`—`
- 说明：共享几何/材料/网格、无结果传递；至少 2 个不同分析。

## 输入契约

- 统一入口：`case.yaml`（`schemas/case_spec.schema.json`）；必需材料/约束/载荷/分析块按 `CaseSpec` 校验与 resolver 显式拒绝。
- 选择器规则：`selection_rules` 需覆盖本路由所需全部选择器；面级规则支持 `face_ids` / `body_extreme_centroid`（见 `references/selection.md`）。

## 限制与确认

- 能力/限制以 `cae-auto plan <case.yaml>` 的 `capability.status/source_state/limitations` 与 `cae-auto chains --json` 为准；`planned` 或 `blocked` 路由不能执行。
- standard 流程：`plan`（四态）→ `run-case`；若 `case.mesh.decision=convergence` 则先 `mesh-convergence`。
- 采用资格以 `review-run` 的 `trust_state` 为准：fatal → 只能 rejected；非致命未决 → limited（scope 必填）；formal 需 operator + reviewer。

## 验收与证据

- 每个 run 写 `pipeline_result.json`（`trust_state`）、`run_manifest.json`（SHA-256/`study_binding`/`capability_snapshot`）、`capability_snapshot.json`。
- 真机证据只在 `docs/VERIFIED_MATRIX.md` 按 commit 登记；离线单测通过不等于真机 verified。
- 相关文档：`references/workflow.md`、`references/evidence.md`、`references/selection.md`、`docs/WORKFLOW_CHAINS.md`、`docs/VERIFIED_MATRIX.md`。
