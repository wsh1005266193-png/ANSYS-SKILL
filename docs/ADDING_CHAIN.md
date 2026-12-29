# 接入新分析链的标准工作流

> 适用于在 ANSYS-SKILL 中新增一条 `analysis_chain`（结果耦合链、单分析或共享模型组扩展）。
> 原则：先登记语义与可行性，再实现契约/模板/链路，最后用离线测试 + v252 真机证据升级状态；不得只加目录名就宣称支持。

## 1. 先定义链（链目录条目）

在链目录（`src/cae_auto/planning/chain_catalog.py`）中增加条目并明确：

- `id`：稳定 ASCII 标识；
- `steps`：分析类型顺序，如 `static_structural -> modal -> harmonic_response`；
- `link_type`：每条边是 `result_coupled` 还是 `shared_model`（或单分析 `single`）；
- 每条 `result_coupled` 边的传递内容与 Workbench 机制（prestress / modal_basis / temperature / initial_condition…），以及是否已实现/已验证；
- 所需输入块（顶层 `loads`/`gravity`/`thermal`/`transient_thermal` 等）；
- 初始状态：`planned`（可成链未实现）、`implemented_unverified`（代码完成但未真机验证）、`supported`（离线+真机证据齐全）；
- `feasible_not_implemented` 与 `infeasible` 的判定理由必须明确，不能把未实现的可行链混入 `shared_model`。

## 2. 契约（`src/cae_auto/contract/models.py`）

- 若新增分析类型：新增严格 Pydantic Spec（未知字段拒绝、数值范围校验）并在 `CaseSpec` 增加顶层字段；
- 若新增链复用现有块：确认现有顶层块与 `workflow` 校验不产生未消费字段；
- 若共享模型组：按共享组定义格式扩展 `analysis_chain`，校验分析类型组合、重复/未知类型与所需顶层块。

## 3. Planner / Resolver（`planning/`、`pipeline.py`）

- `planning/workflow.py`/链目录解析新链的 route；`classify_case`/`_build_workflow_resolved`/`_prepare_route` 分派到 resolver；
- `planning/<chain>_resolver.py`：把 case + inventory + mesh 选项解析为明确 setup；越界/缺输入/不支持组合 fail-closed；
- 共享模型组：解析每个分析的 setup，验证共享 Geometry/材料/网格与无结果传递；
- 更新 `verification.py` 的 readback 指标映射与 `linearity`/模态覆盖等检查（如适用）。

## 4. Mechanical / Workbench 模板（`ansys/`）

- 生成 Workbench journal：导入几何、创建系统/共享 Model、设置结果传递或共享资源；
- 生成 Mechanical setup/readback 脚本：设置边界/载荷/网格/单位同步，求解后逐项回读状态与指标；
- 结果传递链必须核对真实链接对象/名称（如 `PreStressEnvironmentModalIC`、`ModalEnvironmentPSDIC`、`Imported Load (Solution)`），不写手工假负载；
- 共享模型组必须确认没有结果传递连接（仅共享 Geometry/ED/Model(Mesh)），各分析独立 setup/solve；
- 所有 runner 走 `SolverLease`、run staging、`RunManifest` 与 required delivery files。

## 5. 测试

- 契约测试：合法/非法输入、字段边界、workflow/`analysis_chain` 组合；
- 链目录/链门测试：状态、link_type、`chain_audit`、`feasible_not_implemented`/`infeasible`/未选链退出码；
- resolver/template 单元测试：生成的 setup/journal/readback 关键 API 与回读字段；失败路径（缺 inventory、未知面、冲突字段）；
- pipeline 指标/回读测试：`results.json`/`results_after_update.json` 一致性、数值指标；
- 更新受影响旧测试，不得删除失败断言来“变绿”。

## 6. v252 真机验证

1. 用全新 ASCII run 目录（`G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/...`，不覆盖旧证据）；
2. 运行 `plan` → `run-case`（必要时 `mesh-convergence` 等），核对 `status=succeeded`、`manifest_verified=true`、`readback`/状态 `Solved`；
3. 记录证据路径与指标到 `docs/VERIFIED_MATRIX.md`；
4. 真机通过后才把目录状态改为 `supported`；失败/超时/未跑保持 `implemented_unverified`/`planned` 并如实记录；
5. 新链可能影响已有发布矩阵时，重跑相关 `scripts/release_check.py` 回归。

## 7. 文档与版本

- 更新 `docs/WORKFLOW_CHAINS.md`、`SKILL.md`、模板、`README.md`、`CHANGELOG.md`（版本号按发布规则更新）+ `docs/ROADMAP.md` 状态；
- 为新链/新分析增加 `templates/` 占位模板与 `cases/_benchmarks/` 可运行基准（case.yaml + input + observed_inventory.json），并加入 `tests/unit/test_v131_artifacts.py` 契约/预检覆盖；
- 如影响验收口径，更新 `docs/VERIFIED_MATRIX.md` 与 `scripts/precheck_gate.py` / `scripts/release_check.py`（新 flow + benchmark 路径），再用 `release_check.py --flows <new flows>` 做真机回归；
- 最终运行 `pytest tests/unit -q`、`scripts/precheck_gate.py`、`doctor`。

## 8. 快速检查表

- [ ] 链目录条目（id/steps/link_type/status/required blocks）
- [ ] 契约与校验
- [ ] planner/resolver + route 分派
- [ ] Mechanical journal/setup/readback 与共享/结果传递语义
- [ ] pipeline 指标、回读一致性、manifest
- [ ] 离线测试（正例 + 反例）
- [ ] v252 真机证据 + VERIFIED_MATRIX
- [ ] 文档/CHANGELOG/版本
