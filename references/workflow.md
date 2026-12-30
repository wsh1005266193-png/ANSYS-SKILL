# 工作流、决策门与退出码

## 1. 门 1（模型级，必须问用户）

```text
start-case <model.step> --decision skip|optimize --study-id <id> [--mode structural|thermal-steady|thermal-transient|icepak] [--config geom.yaml]
start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <id>
```

- 生成 `<study-root>/<study-id>/`：`01_geometry`（最终模型/sha）、`02_inventory/observed_inventory.json`、`03_case/case.yaml` 骨架、`study.json`（`geometry_gate`/`inventory`/`case`）。
- `decision=optimize` 记录 `geometry_gate.optimization_result`；后续 `plan`/`run-case` 会基于 case 选择器推导保护区，检查 `removed_features` 是否与支撑/载荷/接触/热源/拓扑域相交；相交 `blocked`、无法解析/无保护区 `needs_review`，均阻断。

## 2. 门 2（case 级网格）

- `mesh.decision`: `ask`（待决，plan 退出 3，run-case 拒绝）/ `default`（mesh=`unverified`）/ `explicit`（给设置；有 `quality_gates` 按门槛判定 pass/fail，无 gates 为 `not_enabled`；显式 `quality_policy: disabled` 也仅 `limited`）/ `convergence`（只允许 `mesh-convergence`）。
- `explicit` 设置冲突或非法尺寸在 `plan` 阶段 `fix_input`。

## 3. 预检与求解

```text
plan <case.yaml> [--inventory PATH] [--study DIR]   # 退出码 0 run_once/run_convergence, 2 fix_input, 3 confirm_required
run-case <case.yaml> --run-id <ASCII> [--study DIR] [--allow-model-default-material] [--allow-unverified-inventory] [--readback-rel-tol X] [--allow-readback-mismatch]
```

- `study` 模式：校验 `study.json.geometry_gate` 可接受、final model SHA、inventory SHA 与 `inventory.model_sha256`；不一致返回 `geometry_gate_stale` / `geometry_gate_failed`，不创建 run 目录。
- standalone 模式：`study_binding.mode=standalone`、`geometry_gate=standalone`、`bypass_reason/model_source/scope=exploratory_only` 写入 `run_manifest.json`；结果只能探索级/显式确认 limited。
- run 产物：`pipeline_result.json`（含 `trust_state`、`capability_snapshot` 摘要）、`run_manifest.json`（inputs hash、evidence hash、`source_revision`、`capability_snapshot` sha、`study_binding`）、`capability_snapshot.json`、`input/*`、solver logs。
- 输出验证：`readback_status=OK`/`Solved`、指标有限并换算 SI；readback 分类 `complete_verified/partial_unverified/mismatch/unavailable`；partial 不再视为全量比较通过。

## 4. study 状态与失败恢复

```text
study-status <study_dir>
study-confirm-case <study_dir> [--operator NAME]
```

- `study-status` 输出 `stale_reasons`（`final_model_changed`/`inventory_changed`/`case_changed`）、顶层 `geometry_stale`/`case_stale`、每个 run 的 `stale`（含 case_changed）/`geometry_stale`/`case_stale`/`result_current`、`unregistered_runs`（runs/ 下存在 manifest 但 study.json 无记录）。
- 异常退出（lease timeout / solver busy / OS 异常）若 run 目录与 manifest 已建立，CLI 会登记 `status=failed`，字段含 `source_identity/retryable/next_step`；登记失败时 `study-status` 的 `unregistered_runs` 可见。
- run-id 已占用时拒绝复用：错误包含“新的 --run-id 重试”；失败目录与旧证据不被删除。

## 5. 收敛研究

```text
mesh-convergence <case.yaml> --run-id <c> --study <study> [--sizes 2.8,2.0,1.43] [--levels 3] [--factor 1.4] [--tolerance 0.05] [--criterion legacy|gci]
```

- 每档记录 `mesh_fingerprint`、`quality_status`、`numerical_status`、`fingerprint`；质量/证据失败档不进入成功数值集合，研究 `status=failed`。
- 结果 `convergence_result.json` 含 `effective_criterion`、`criterion{mode,definition,converged,legacy_converged,gci_converged}`、`mesh_fingerprints`。
- 复核关联时校验 case/inventory/model SHA 与 mesh 指纹（最终 run 与收敛档设置不一致返回 `mesh_fingerprint_mismatch` 并阻断采用）。

## 6. 复核与采用

```text
review-run <run_dir> [--convergence-result PATH]
record-adoption <run_dir> --decision accepted_for_engineering|accepted_with_limitations|rejected --reason TEXT --operator NAME [--scope TEXT] [--reviewer NAME] [--linked-convergence PATH] [--accept-standalone]
```

- `review-run` 生成 `review_summary.json/.md`，包含 `trust_state`、`engineering_checks`、`unresolved_flags`。
- `record-adoption` 在 Core 校验 fatal/eligibility/scope/reviewer/standalone 确认；`adoption.json` 保存 `trust_state` 快照、`operator_source`、`standalone_confirmed`。

## 7. 选面复核

见 `references/selection.md`。
