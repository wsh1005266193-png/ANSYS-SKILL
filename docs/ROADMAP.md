# ANSYS-SKILL ROADMAP

> 只登记**未完成**项。已完成项不在此保留：版本内容进 `CHANGELOG.md`，真机证据进 `docs/VERIFIED_MATRIX.md`，UI 交付进 UI 仓库 `CHANGELOG.md`。历史版本见 git（截至 `4ac1673` 的本文件）。
> 状态快照：2027-01-02 · Core v1.3.11（分支 `auto/self-iter-20270101`，待合并）· UI v0.4.6（同分支，待合并）

## 0. 现状基线

- **离线（2027-01-01 分支 `auto/self-iter-20270101` 最终快照；2027-01-02 独立评审修复后）**：Core `pytest tests/unit -q` 4276 passed / 1 skipped；UI `vitest` 265 passed、`cargo test` 59 passed、`tsc --noEmit` 通过。
- **真机（2027-01-02，HEAD `af491ec`，v1.3.11）**：`release_check` 默认 20 条 flow **20/20 passed**（v252，矩阵 `evidence/selfiter4_release_20270102/release_matrix/verified_matrix_2027-01-02_031356.json`，总求解 1698.58 s，`git_dirty=false`，已登记 `docs/VERIFIED_MATRIX.md`）。
- **2027-01-01 真机基线（历史，HEAD `e7a139b`，v1.3.10）**：`release_check` 默认 20 条 flow **20/20 passed**（v252，矩阵 `evidence/selfiter3_final_20270101/release_matrix/verified_matrix_2027-01-01_233420.json`）。
- **2026-12-27 基线（历史）**：Core 4057 passed / 1 skipped；UI 102 passed、cargo 44 passed。当时真机全量最后一次通过为 v1.3.1（2026-12-24），v1.3.9 零真机记录已被 2027-01-01 的 20/20 覆盖。
- **链目录**：20 条链，17 条 `supported`，3 条 `planned`（均为热应力，见 §2）；`shared_model` 支持 4 种类型。
- **模板去重遗留**：仅剩 2 模块间重复块（≤2 引用，刻意不抽）。
- **tag**：Core 最新 tag 为 `v1.3.1`，v1.3.2–v1.3.11 未打 tag；UI 仓库无 tag。

## 1. 待办

### P0 — 真机回归与探针（下一个 v252 窗口；其余各项的前提）

| # | 项 | 状态 | 验收 |
|---|---|---|---|
| 1.2 | M-16：`body.Volume` 回读量纲 / EDA 变量单位语义探针 | planned | 按 `docs/V252_PENDING_PROBES.md` §2 执行，结论写入 §4；确认后再单独决定是否加 fail-closed 比对 |
| 1.3 | PSD Direction 写入顺序探针 | planned | 按同文件 §3 执行；若确认后续写入会清除 Direction，单独提交顺序调整并复跑 RV 链 |
| 1.4 | M-10 剩余：真实求解占锁时的端到端复核 | optional | 按同文件 §1 记录结论即可 |
| 1.5 | 补打 annotated tag（Core 当前 `v1.3.11`、UI 当前 `v0.4.6`） | blocked：需用户授权 | 此后按 `docs/RELEASE_CHECKLIST.md` §3 执行 |

### P1 — 架构治理阶段 3 收尾（依赖 1.1 通过）

| # | 项 | 现状 | 验收 |
|---|---|---|---|
| 2.2 | Route Registry 接管控制流 | 影子阶段：20 条路由元数据，仅 `StaticLoadsHandler` 包装，未替换 `classify_case`/`_prepare_route`/`_summarize_metrics` | 每迁一条路由保留原回归 + 真机证据 |
| 2.3 | 矩阵外 `supported` 链补 `release_check` flow：`static_fatigue`、`static_topology_optimization`、`static_modal`、`modal_transient_structural` | 目录标 `supported`，但 20 条矩阵与 `VERIFIED_MATRIX` 无对应行 | 按 `docs/ADDING_CHAIN.md` 同步 benchmark 与矩阵并登记 |

### P2 — 产品扩展（不排期，按需启动）

| # | 项 | 前置 |
|---|---|---|
| 3.1 | `shared_model` 扩展：同类型多载荷工况；动态分析入组（`random_vibration`/`response_spectrum_srs`/`harmonic_response`/`transient_structural`/`fatigue`/`topology_optimization`）；每分析块独立 review/adoption 与分组报告 | 先设计 case 契约、分析块命名与结果汇总去重规则；各类型模板语义需 v252 探针 |
| 3.2 | 共享模型组与结果耦合链混合编排 | 保持「线性结果传递链」与「并列共享组」分离，不做隐式混合 |
| 3.3 | 动态结果（`harmonic`/`transient`/`SRS`/`random_vibration`）→ `fatigue` 链 | 先核实 v252 疲劳工具对动态结果的支持范围 |
| 3.4 | 更细粒度回读：载荷幅值/单位回读与失败路径（面归属与时间表持久化已覆盖） | — |

### UI

- v0.4.4 之后本文件无 UI 排期；UI 侧功能不在此登记，进行中/已交付项以 UI 仓库 `CHANGELOG.md` 为准。

## 2. 暂不排期

- 热应力 3 条链（`transient_thermal → static_structural`、`transient_thermal → transient_structural`、`steady_thermal → static_structural → modal`）：目录保留 `planned`，`plan`/`run-case` 继续拒绝；最后再考虑。

## 3. 约束（长期有效，不随完成删除）

- 治理：一次只动一个维度；不改物理求解语义；不弱化 fail-closed 门禁、SHA-256 证据、`SolverLease`、回读与 manifest 校验；新契约保留旧兼容路径。涉及求解侧的改动以全量离线测试 + v252 真机回归为验收。
- 宣称口径：未在 `docs/VERIFIED_MATRIX.md` 登记真机证据的链、共享组或 UI 能力，不得在 SKILL/README 标 `supported`；新链按 `docs/ADDING_CHAIN.md` 接入。
- UI 内核边界：UI 不做仿真/结果解析，内核唯一维护位置是 ANSYS-SKILL；不跳过链门、resolver、显式默认材料确认、网格门、回读校验来简化 UI 路径（架构见 `docs/adr/0003-standalone-ui-stage-b.md`）。
- `topology_optimization` 不作为 `transient_structural` 的后续链。
- `case.mesh.use_adaptive_sizing=true` 维持显式拒绝（`pipeline.py` 已拒绝并在报错中说明原因，SKILL/MESHING 已记录）。
- UI 的 `read_json_file` 在 `StudyWorkspace.tsx`/`ResultsStep.tsx` 使用，不得按「未使用」删除。

## 4. 更新约定

- 完成即删除：交付后从本文件移除，只登记 `CHANGELOG.md` / `docs/VERIFIED_MATRIX.md`（UI 交付登记 UI 仓库 CHANGELOG）。
- 新增待办必须写明状态、前置/阻塞、验收方式；已排期的加目标版本。
- 本文件不替代 `docs/VERIFIED_MATRIX.md` 与 `CHANGELOG.md`。
- UI 方向性变更先确认再改本文件（ADR 0003）。
