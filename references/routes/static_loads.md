# 路由 `static_loads`

- kind: `single`
- handler: `cae_auto.route_registry:StaticLoadsHandler`
- 选择器用途：supports, loads, bolts
- 默认 RST 系统：`SYS-1`
- 说明：单材料静力（重力/多力/压力/简化梁螺栓）；压力合力离线未推导时工程检查标 unverified。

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
