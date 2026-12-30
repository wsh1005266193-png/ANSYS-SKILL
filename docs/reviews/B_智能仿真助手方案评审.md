# ANSYS-SKILL「智能仿真助手」方案评审（B 方向）

> 评审定位：B 为主——用户提供 CAD、材料、边界条件和工程目标，系统帮助其制定可执行的 ANSYS 方案、执行求解、检查结果并记录采用结论。
>
> C 方向只作为补充，不把自主规划和自动迭代当成当前 B 版本的前置条件。
>
> 评审日期：2026-12-30  
> 评审对象：`ANSYS-SKILL` 当前工作树；协同参考 `ANSYS-SKILL-UI` 当前工作树  
> 评审方式：源码、契约、文档、单元测试、已有真机矩阵和当前本机运行摘要的只读交叉核对；未启动新的 ANSYS 求解，未修改既有源码。

## 1. 结论先行

### 1.1 总体判断

这套方案已经超过“把几个 Mechanical 脚本包成 CLI”的水平，形成了一个**受控的 CAE 执行内核**：

- `CaseSpec`、resolver、链门和 `plan` 把输入合法性与路由选择分开；
- Workbench/Mechanical 适配、暂存、单位同步、回读和 `RunManifest` 形成了可追溯执行链；
- `start-case`、`case.mesh`、收敛研究、选面复核和 `record-adoption` 已经把用户确认点显式化；
- `ANSYS-SKILL-UI` 没有另做一套仿真内核，而是通过白名单命令和 JSON 产物调用核心；
- 已有文档明确区分离线测试、真机验证和未验证能力，这个纪律应保留。

但当前系统的准确定位仍是：

> **有较强安全边界和证据链的自动仿真工具，正在向智能仿真助手过渡。**

它还没有稳定地完成 B 的完整闭环：**理解用户工程目标 → 形成方案并解释假设 → 执行 → 判断数值与物理可信度 → 给出带适用范围的采用结论**。现在最需要补的是“结果能不能被采用”的判定层和“当前运行到底由哪一版能力验证过”的身份层，而不是再增加更多分析路由。

### 1.2 最重要的判断

| 判断 | 结论 |
|---|---|
| 当前技术路线是否合理 | 合理。Windows + ANSYS 2025 R2 + Workbench/Mechanical 适配适合当前单机目标，不建议现在改成多求解器平台。 |
| 当前是否应该继续堆分析链 | 不建议作为第一优先级。先把可信度、收敛、采用和版本证据闭环。 |
| 两个决策门是否应该取消 | 不应该。它们是当前系统中少数真正把高风险决定留给人的边界。 |
| `Route Registry` 是否应该立即接管生产分派 | 不应该。当前仍是影子注册表，强行接管会制造第三处路由真相。 |
| AI 是否应该自动选择分析链并连续运行 | B 阶段不应该。AI 可以提出方案和解释差异，但链选择、几何简化、网格收敛和正式采用仍要有明确确认。 |
| 当前最大产品风险 | `Solved`、`readback OK`、`review 可生成` 和“结果可用于工程”之间仍存在未完全统一的信任等级。 |

### 1.3 评审结论分级

- **应立即处理（P0）**：工程采用不能被未经质量证据的结果轻易放行；运行必须绑定真实源码/能力验证身份。
- **近期处理（P1）**：几何门与复核同步的来源绑定、收敛研究与最终采用的网格绑定、UI 采用状态与核心契约对齐、物理检查分层。
- **可以延后（P2）**：Skill 拆分、命令入口统一、Route Registry 生产化、UI 收敛展示、报告生成体验。
- **C 增量**：工程问题理解、方案比较、受限迭代和知识复用，放到补充报告，不提前把 B 改造成自主 Agent 平台。

## 2. 评审边界与证据口径

本报告没有把所有“尚未实现”都算成缺陷。判断使用以下四种标签：

- **已核实缺口**：源码路径和行为直接支持，当前流程确实存在缺口。
- **已有防护但覆盖不完整**：机制存在，某些入口、路由或 UI 状态没有完全接上。
- **待真机验证的风险**：静态代码无法证明物理或 ANSYS 版本行为，必须用真机探针或实际模型验证。
- **建议能力**：为了 B/C 目标值得增加，但不是当前实现错误。

已有版本证据必须按版本和 commit 看。`docs/ROADMAP.md:3-11` 是 2026-12-27、基于 `4ac1673` 的状态快照：当时 Core v1.3.9 离线单测通过，默认 20 条 `release_check` 全量真机矩阵最后一次通过是 v1.3.1。当前评审时 HEAD 为 `304001e` 且工作树 dirty；不能把 ROADMAP 快照直接等同当前 HEAD 的测试结果，也没有发现当前 HEAD 对应的完整 20 条真机矩阵登记。`docs/VERIFIED_MATRIX.md:3-6` 明确规定“离线单测通过不等于真机通过”。因此，本报告把文档快照、当前工作树状态、已登记真机能力和本次本机摘要分开。

本次本机摘要能证明 DZ097 盖板静力链在当前工作树执行过两次并得到 `succeeded`、manifest 验证和回读一致，但它不能替代全量 release matrix。两次运行的 case、inventory、model SHA 相同，网格设置均回读为 2 mm；求解日志的节点数为 64,362 和 56,679，峰值等效应力为 6,847.88 Pa 和 7,262.67 Pa，差异约 6.06%。两次运行的 `source_revision.git_dirty` 也分别为 `false` 与 `true`。这不是“结果错误”的证据，但足以证明**当前证据链还不能把“同一网格尺寸”直接当成“数值可比”**。

## 3. 现状架构与应该保留的部分

### 3.1 现有主链

```mermaid
flowchart LR
    A[CAD / 用户工况] --> B[start-case 门1]
    B --> C[几何产物 + inventory + study]
    C --> D[case.yaml / selection_rules]
    D --> E[plan 四态预检]
    E --> F[run-case]
    F --> G[Workbench / Mechanical]
    G --> H[results + readback + manifest]
    H --> I[review-run]
    I --> J[record-adoption]
    C -. 人工复核 .-> K[preview / Workbench review / sync]
    K --> D
```

这个主链的方向是对的：输入、决策、执行、回读和采用不是一个函数里一次完成。`src/cae_auto/pipeline.py:761-918` 已把 `fix_input`、`confirm_required`、`run_convergence`、`run_once` 四态固定下来；`src/cae_auto/pipeline.py:1241-1269` 会拒绝缺少状态或非 `Solved` 的回读；`src/cae_auto/review.py:849-911` 会聚合 manifest、传输、回读、模态覆盖、收敛和网格状态；`src/cae_auto/review.py:1294-1423` 又对采用记录做二次校验。

### 3.2 应保留的设计

1. **链由用户显式确认**。ADR 0001 规定不让 Agent 根据字段自行猜链并连续运行。B 阶段这不是保守过度，而是对分析语义的必要约束。
2. **`plan` 与 `run-case` 同源门禁**。UI 只在 `run_once` 时解锁求解，核心仍需再次校验，避免“界面显示可运行但 CLI 直接绕过”。
3. **选择建议只读、人工确认后写入**。`selection_suggester.py` 给出置信度和候选规则，但不自动写 `case.yaml`；这比把几何启发式伪装成工程判断可靠。
4. **证据链和失败关闭**。模型/盘点/case 哈希、单位、结果状态、manifest SHA-256、`SolverLease`、原子写回和残留清理是当前系统的骨架，不能为了“更智能”而削弱。
5. **UI 作为外壳，不复制核心**。ADR 0003/0004 的边界是对的：UI 负责四步流程和呈现，仿真真相仍在 `ANSYS-SKILL`。
6. **明确写出边界**。`docs/USER_INPUT_GUIDE.md:92-98` 要求用户提供验收阈值；没有阈值时只报告数值和假设，不签发合格结论。这条应升格为全系统的“工程结论门”。

## 4. P0：必须优先补齐的方案问题

### P0-1：执行成功、结果可信和工程采用尚无统一状态契约，且有一条质量状态漏标

**现状。** 系统已经有多个检查，但它们分布在不同产物里：

- `pipeline_result.status=succeeded` 表示执行过程完成；
- `manifest_verified`、`transport_ok` 表示证据和传输链可核对；
- `readback_status=OK` 与 `Solved` 表示 Mechanical 回读满足当前模板的状态要求；
- `review_summary.unresolved_flags` 表示部分尚未完成的检查；
- `adoption.json` 记录用户决策。

**已核实缺口。** 这些状态还没有统一成一个能被 CLI 与 UI 共同消费的分层契约。默认网格的 DZ097 run 会进入 `mesh_quality_unverified`，因此核心目前确实会拦截无 scope 的正式接受；但 `explicit` 且未声明 quality gates 时，pipeline 不执行质量门，review 得到 `not_enabled`，而 `src/cae_auto/review.py:905-909` 明确不把 `not_enabled` 加入 unresolved flags。此路径可能在没有质量门证据时允许 `accepted_for_engineering`。同时，UI 又按“采用记录是否存在/状态是否 recorded”表现采用状态，和核心约束不是同一组条件（见 P1-6）。

**影响。** 用户可能看到“求解成功”和指标，却难以知道它到底是：

1. 仅执行成功；
2. 数值回读自洽；
3. 具有网格质量证据；
4. 经过收敛研究；
5. 满足工程验收阈值并被采用。

这五件事不能用一个绿色状态代替。

**推荐方案。** 增加统一 `trust_state` 或等价的分层契约，保留现有 `unresolved_flags` 作为细节原因，至少包含：

```text
execution: succeeded | failed
numerical: verified | mismatch | unverified
mesh: passed | unverified | failed
convergence: passed | unlinked | not_required | failed
engineering: accepted | accepted_with_limitations | rejected | not_adopted
```

`record-adoption` 只负责工程决策，不替代前四层；UI、CLI 和 Markdown 都读取同一份状态。默认网格可以允许求解，但如果没有质量证据，`accepted_for_engineering` 必须被核心拦截或强制要求明确 scope。不要只在 UI 禁按钮，CLI 必须同样执行。

**验收。** 构造四个离线 case：回读失败、网格未启用质量门、收敛未关联、带限制采用。要求 CLI JSON、`review_summary`、UI badge 对同一 case 输出同一等级；`accepted_for_engineering` 在前三类任一未决时不能成功写入。

**成本：中。优先级：P0。**

### P0-2：能力声明没有和“当前源码身份 + 真机验证状态”绑定

**现状。** `SKILL.md` 和 README 宣传的能力很多，`docs/VERIFIED_MATRIX.md` 又维护真机证据。`docs/ROADMAP.md:8-11` 明确指出 v1.3.9 当前工作树没有 20 条 flow 的全量真机记录。与此同时，当前工作树有大量未提交改动，包含 `pipeline.py`、`study.py`、规划器、网格模块和测试。

**问题。** AI、CLI、UI 可以知道“某链在目录里 supported”，却不一定知道“当前这份工作树是否就是登记证据对应的 commit”。这会把“代码存在”“离线测试通过”“某个旧版本真机通过”混成一个能力标签。

**推荐方案。** 由程序生成一份能力清单，而不是让 AI 从 84 KB 的 `SKILL.md` 里推断：

```json
{
  "tool_version": "1.3.9",
  "source_revision": "304001e...",
  "dirty": true,
  "route": "static_loads",
  "status": "implemented_unverified | verified | planned | blocked",
  "verified_revision": "...",
  "verified_matrix_ref": "docs/VERIFIED_MATRIX.md#...",
  "required_confirmation": ["mesh", "selection", "engineering_limits"]
}
```

`doctor`、`chains --json`、`plan` 和 `run_manifest` 都引用这份能力身份。`dirty=true` 不必阻止用户做离线或探索运行，但必须在结果和 UI 中显著标为“当前工作树，不能等同发布验证”。工程验收状态另加 `acceptance_basis: provided | missing | not_applicable`；`missing`（用户未提供工程限值）是建议新增状态，不是当前已有字段，不能由 AI 伪造默认阈值。

**验收。** 在同一个 case 上切换 clean/tagged 和 dirty 工作树，`plan`/`run_manifest` 的 source identity 必须不同；未登记真机的 route 不能被输出为 `verified`。生成 release matrix 后，能力标签只能由矩阵中的 commit/证据自动更新。

**成本：中。优先级：P0。**

### P0-3：部分回读仍可能被标成一致，失败 run 也可能进入“有条件接受”

**已核实缺口。** `src/cae_auto/verification.py:929-935` 在存在部分 `compared` 指标且没有 mismatch 时可令 `ok=True`，但 `unverified` 指标没有同步把结果降级为 `ok=false` 或独立的 partial 状态。`src/cae_auto/pipeline.py:2942` 和 `src/cae_auto/review.py:872-877` 主要看 `ok`，因此缺一项关键回读时，复核摘要的语义可能过于乐观。这个问题和“ANSYS 是否 Solved”无关：求解可以完成，回读证据仍然不完整。

另一个边界在 `src/cae_auto/review.py:1314-1325`：未决项只硬拦 `accepted_for_engineering`；如果 flag 是 `solver_execution_failed`、`manifest_not_verified` 或 `transport_not_ok`，`accepted_with_limitations` 只要填写 scope 仍可能通过。失败结果应该只能是拒绝或无效记录，不能靠 scope 把执行失败包装成“有条件接受”。

**推荐方案。** 把回读结果拆成 `complete_verified / partial_unverified / mismatch / unavailable`，`unverified` 非空时不得输出 `ok=true`。对致命 flag 建立 `fatal_for_adoption` 集合：执行失败、证据哈希失败、传输失败、回读 mismatch、状态非 `Solved` 只能 `rejected`；`accepted_with_limitations` 只用于已完成且明确知道限制的结果。正式接受再要求显式 operator，必要时要求 reviewer，不用环境变量静默补齐责任人。

**验收。** 构造缺少 `reaction_total_N` 的 readback，必须出现 `readback_partial_unverified`，不能写成回读一致；对失败 run 执行 `record-adoption --decision accepted_with_limitations` 必须退出 2，且不生成有效采用记录。

**成本：中。优先级：P0。**

## 5. P1：B 方向的关键改进

### P1-1：`run-case` 可以脱离 `start-case` 形成一个没有几何门记录的有效入口

**现状。** `start-case` 会生成 `geometry_gate`、最终模型哈希、inventory 和 study 清单，见 `src/cae_auto/case_start.py:278-340`。但 `run-case` 的主要预检路径从 case、inventory 和 mesh 开始，`src/cae_auto/pipeline.py:761-828` 没有强制检查对应 `study.json` 的 `geometry_gate`。

**判断。** 这不是“CLI 可自由使用”的错误，因为独立 case 仍然有合理用途；但它破坏了 B 产品中“项目从门 1 开始”的单一用户心智模型。用户可以手写 case 指向原始 STEP，绕过几何简化决策、模型来源和 study 绑定。

**推荐方案。** 分开两个明确模式：

- `--study` 模式：强制检查 `study.json.geometry_gate`、final model SHA、inventory SHA、case SHA；
- standalone 模式：允许运行，但 `plan` 明确输出 `geometry_gate=not_applicable/standalone`，工程采用默认只能是探索级，除非用户显式确认几何方法和适用范围。

不要静默推断“没有 study 就等价于 skip”。

**验收。** study case 指向原始模型、替换 final.step 或篡改 inventory 时，`plan` 和 `run-case` 给出明确 stale/geometry gate 错误；standalone case 的 manifest 明确记录 bypass 原因。

**成本：中。优先级：P1。**

### P1-2：选面复核的 manifest 没有把模型版本和 inventory 版本锁死

**已有防护。** 复核工程会记录 `case_path`、`case_sha256`、`inventory_path` 和 targets，`selection_review.py:895-915`；同步会检查 case 路径和 face id 合法性、原子写回并记录前后 case SHA，`selection_review.py:990-1084`。

**缺口。** manifest 没有记录 `model_sha256` 与 `inventory_sha256`，sync 也没有用 manifest 中的哈希确认当前盘点就是生成复核工程时的那一份。复核期间若换了模型但面号范围仍重合，当前逻辑可能把读回的 ID 当成同一几何语义。

**推荐方案。** 复核 manifest 和 `sync_result` 增加并校验：

- model SHA；
- inventory 文件 SHA；
- 每个 target 的面积/质心/类型签名（manifest 已保存 `original_face_ids`，不重复添加该字段）；
- review 生成时的 case SHA；
- sync 时的当前 case/inventory/model SHA。

任何变化都应返回 `review_stale`，保留复核工程，不写回；只有用户明确重新确认后才能继续。

**验收。** 复核打开后替换为面号相同但几何不同的新 STEP，再 sync 必须拒绝；更改 case 中无关字段可继续，但应记录 case 版本变化和选择器冲突检查。

**成本：中。优先级：P1。**

### P1-3：几何简化早于工况和选面，载荷感知保护区还依赖人工提供

**已有防护。** `sim-geom-opt` 已支持 `protected_regions`，并有面存活、体积和包围盒守卫；structural 模式无保护区时会关闭部分小孔/小凸台处理。`start-case` 也会对最终模型做盘点并记录 SHA。这些设计应保留。

**缺口。** 门 1 在边界条件、连接关系和关注区域还没有确定时完成。所谓“载荷感知”保护区只有用户先写入 YAML 才存在；默认优化不能知道某个孔是螺栓孔、施力面还是应力关注区域。与此同时，`run-case` 不要求重新确认几何 gate，见 P1-1。

**推荐方案。** 采用两阶段策略：

1. **初筛几何**：只删除明显与工况无关、且满足拓扑/体积/面存活守卫的特征，输出删除清单和风险等级；
2. **工况确定后复核**：由 selection rules、support/load/contact/thermal source 推导保护区，检查初筛删除清单是否触及保护区；若触及，必须回到人工确认或保守模型。

不要把所有几何优化推迟到用户手动完成边界条件之后，那会损失现有门 1 的效率；也不要把当前启发式包装成“自动判断几何对结果无影响”。

**验收。** 一个带安装孔、加载面和圆角的模型：未指定保护区时输出候选删除清单但不得声称安全；绑定面后若候选与保护区相交，必须阻断或要求确认；优化后选择器必须重新映射并重新盘点。

**成本：中到高。优先级：P1。**

### P1-4：质量评估策略与工程采用门不一致，收敛 level 与最终 run 也没有完全绑定

**现状。** 质量采集已经落到 `mesh_extra.json` 和 run metrics；显式 `quality_gates` 会按 `quality_profile` 默认门槛合并并强制评估，见 `pipeline.py:375-500`。`docs/MESHING.md:244,247` 已明确规定：未声明 gates 时只采集、不判定；这是兼容策略，不是质量指标缺失。

**已核实缺口。** `explicit` 且不声明 gates 时，`review.py:408-438` 把状态标成 `not_enabled`；`review.py:905-909` 不将其列为 unresolved flag，故核心采用检查无法区分“质量已按阈值通过”和“质量有采集但用户没有选择评估阈值”。相比之下，default 因没有 `mesh_extra` 会标 `not_available` 并成为 `mesh_quality_unverified`。两种“没有质量门决策”的入口采用语义不一致。

收敛模块虽然有 GCI、等级指纹和 level 运行登记，但 `convergence.py:615-624` 的 level case 明确不继承质量门；默认 `decision_mode` 还是 `legacy`，GCI 可能只作为诊断。现有 fingerprint 用于 level 复用保护；这里需要补的是最终采用 run 是否与已关联研究的 mesh 设置和判据一致，不能把“缺完整绑定”写成“没有指纹机制”。

**推荐方案。** 分两步改，兼顾兼容性：

- **保守改法**：保留 default 网格当前“可求解、质量未验证、正式接受被挡”的行为；explicit 若未给 gates，按 `quality_profile` 生成参考门并将实际判定状态写入 review，或者明确标为 `not_enabled` 并纳入 unresolved flags；只有显式 `quality_policy: disabled` 才允许不判门，并强制 `accepted_with_limitations`。
- **激进改法**：所有用于工程采用的 run 默认强制质量门；收敛每一档都记录质量结果，研究完成后生成唯一的 `convergence_to_explicit` 产物，最终 run 只能从该产物派生。

最终采用必须验证：model/case/inventory SHA、mesh profile、global size、local sizing、growth、quality gates、level fingerprint 和 convergence criterion 一致。

**验收。**

1. 不写 quality gates 的默认网格仍可生成数值，但采用时显示并阻断 `accepted_for_engineering`；
2. 某收敛档质量失败，研究不得把该档当成功数值纳入；
3. 收敛后修改 2.0 mm、growth rate 或局部细化，再用旧 `linked_convergence` 采用必须返回 `mesh_fingerprint_mismatch`；
4. `legacy` 和 `gci` 的采用结论必须明确写出判据，不能只显示“converged”。

**成本：中。优先级：P0/P1 之间；建议按 P0 处理采用阻断，按 P1 完成收敛重构。**

### P1-5：目前更像“结果复核”，还不是完整的工程合理性复核

**已有能力。** 静力回读已有反力、应力、变形和状态；`random_vibration` 路由已有基于 PSD 需求频率与最高提取频率的 `modal_coverage`（`pipeline.py:3162-3184`、`planning/modal_plan.py:63-108`），review 会把它列入复核摘要。这个检查不覆盖 SRS、harmonic、transient 等所有动态路由，也不检查有效质量参与系数。热链已有温度和状态回读；review 还会汇总读回、线性比例、模态覆盖和收敛。这些是底座，不应描述成全分析族物理验收已经具备。

**仍需补的层次。** “有数值”与“数值符合物理和工程目的”之间还缺少统一、按分析族定义的检查包：

| 分析族 | B 阶段建议的最低检查 |
|---|---|
| 静力 | 外载荷合力/力矩与约束反力平衡；约束自由度和刚体运动提示；载荷面/固定面重叠、空选择和极端集中载荷检查。 |
| 稳态热 | 热输入与边界散热的能量平衡；温度边界与热源是否作用在预期实体/面；热流方向和单位检查。 |
| 模态/RV/SRS | 激励频带与最高提取频率；有效质量参与；阻尼和组合规则；模态不足时必须进入未决项。 |
| 谐响应/瞬态 | 频率/时间步对激励和最高关注频率的分辨率；输入时间表边界；峰值是否发生在可解释的频段/时刻。 |
| 疲劳 | S-N 曲线、均值应力假设、循环定义、热点应力与静力上游版本绑定。 |

这些检查不是要求程序替用户签发工程结论。程序应给出 `pass / warn / unverified / fail` 和证据，AI 用自然语言解释，用户决定采用。

**待真机验证。** 反力平衡和热能平衡的具体容差要用不同路由、载荷类型和单位制探针校准，不能先写死一个通用百分比。

**成本：中。优先级：P1。**

### P1-6：UI 预检闭环做对了，但采用和收敛展示还没有完全跟上核心契约

**已实现。** UI 的 `RunStep` 只有在 `exitCode===0 && next_action===run_once` 时解锁开始求解；改 case 会让旧预检失效；Agent 执行器也先经过 `planReady`。这说明 UI 没有绕过核心门禁。

**已核实缺口。**

1. `ANSYS-SKILL-UI/src/steps/AdoptionPanel.tsx:149-166` 把“适用范围”标为可选，但核心 `review.py:1314-1325` 在存在 unresolved flags 时要求 scope，并禁止 `accepted_for_engineering`。用户会在 UI 提交后才看到核心错误。
2. `ReviewChecklist.tsx:77-82` 主要按 adoption `status=recorded/ok` 着色，`ReviewChecklist.tsx:205` 只显示未决项数量；不列具体 flags，用户很难知道为何不能正式采用。
3. `ResultConclusionBar.tsx:34,112-114` 用是否存在 `adoption.json` 给“采用记录”徽标着色，没有按 `decision` 区分接受、有条件接受和拒绝；容易把“已记录”误看成“已接受”。
4. UI 命令层已具备 `--convergence-result`/`--linked-convergence` 参数，但结果页没有把收敛研究作为一等对象展示和关联；level run 容易混入普通运行列表，`mesh-convergence-level` 也缺少友好标签。

**推荐方案。** 让核心 `review_summary.json` 成为 UI 的唯一状态源：动态必填 scope、根据 flags 禁用不合法决策、逐条展示 flag 的中文解释和建议动作；运行列表分组显示普通 run、收敛研究、level run；采用记录强制显示 `rejected / accepted_with_limitations / accepted_for_engineering`。

**验收。** 用带 `mesh_quality_unverified` 的 DZ097 类 run：UI 在提交前就禁用正式采用，要求填写 scope；拒绝记录显示红色“不采用”；完成 convergence 后能在同一复核页关联结果并显示 criterion、final mesh fingerprint 和 unresolved flags。

**成本：中。优先级：P1。**

### P1-7：材料、接触和失败恢复还存在“能执行但语义不够明确”的入口

#### 未知材料牌号与默认材料确认应分开

`src/cae_auto/pipeline.py:505-540` 会把一部分材料解析失败路径转成 `allow_model_default_material` 确认；而材料库本身在 `src/cae_auto/materials.py:317-329` 已区分 `MaterialNotFoundError`。方案问题是 workflow 层没有把“缺少显式物性、可由用户确认使用模型默认材料”和“grade 不存在/拼写错误、必须修正输入”稳定地区分到不同的错误契约，热链还存在 `allow_model_default_material` 下跳过 grade 解析的路径（`planning/workflow.py:273-283`）。这会让某些错误看起来像可确认的默认材料选择。

建议把错误分类显式拆成 `missing_material_properties` 与 `unknown_material_grade`：前者可在明确提示下进入 `confirm_required`，后者默认应为 `fix_input`；如果产品保留“允许模型默认材料”的兼容路径，也必须把 grade 明确标为未应用、未验证，不能显示成已解析牌号。验收是：`thermal_static_chain` 在未授权默认材料时对未知 grade 阻断；若用户明确选择模型默认材料，结果必须标记“grade 仅作标签、未应用”，并在正式采用前提示该牌号没有得到验证。当前内存复现显示：`MODEL_DEFAULT` 与 `TYPO-6061-INVALID` 在 `allow_model_default_material=True` 下均解析到 `model_default_unmodified`，这正是需要收紧的行为。

#### 多体模型需要显式接触策略

当前契约主要描述 `bolts[].connection=beam`，螺栓相关接触可以抑制和回读；但非螺栓多体界面没有通用 `contact` 契约，不能让 Workbench 自动生成的接触状态替代用户的工程决策。`src/cae_auto/contract/models.py:214-245`、`src/cae_auto/ansys/mechanical_static_loads.py:590-751` 和静力回读路径支持的是简化梁螺栓场景，不是一般装配接触。

建议 B 阶段对多体 case 增加明确策略：`bonded / frictionless / frictional / user_review_required`，暂未实现的策略直接 `fix_input` 或 `confirm_required`；回读要记录界面数量、类型、状态和是否有未处理界面。验收是：两个实体无螺栓、无显式接触策略时不能进入正式采用；螺栓场景要能证明只抑制了预期界面。

#### 失败 run 应进入 study 状态

`src/cae_auto/cli.py:1169-1198` 在 `run_case` 返回 `PipelineOutcome(status=failed)` 时会正常登记失败 run；缺口只在抛异常的路径：`cli.py:1213-1226` 输出结构化失败但不调用 `record_run`，异常发生在 `pipeline.py:2850-2858` 时可能留下失败目录/manifest。此时 `study_status`（`study.py:551-707`）只按 `study.json` 已登记的 runs 汇总，目录已占 run-id 而 study 可能仍显示 `ok`。建议异常分支在 run 目录已建立时登记失败记录，或由 `study_status` 报出未登记 manifest；不要把正常返回的 failed outcome 也说成未登记。

建议异常分支在已知 run 目录和 manifest 存在时登记 `status=failed`、错误摘要、source identity 和 hashes；或者让 `study_status` 扫描未登记的 `run_manifest.json` 并明确报告。验收是：故意触发租约超时后，`study-status` 必须列出失败 run、原因和可重试动作，不能只显示干净 study。

**成本：低到中。优先级：P1。**

## 6. P2：架构与知识组织优化

### P2-1：`SKILL.md` 过重且存在版本/入口漂移

`SKILL.md` 约 84 KB，混合了当前操作纪律、命令说明、历史版本变更和旧阶段 B 入口。已核实的漂移包括：README 当前写 v1.3.9（`README.md:3`），SKILL 顶部更新日期仍是 2026-12-22（`SKILL.md:7`）；README 介绍 `cae-auto`，但 `pyproject.toml` 没有 `[project.scripts]`，实际可靠入口是 `python -m cae_auto.cli`。

这不是仿真物理缺陷，却直接影响 AI 是否选到正确命令。建议：

```text
SKILL.md                         # ≤200 行：定位、硬边界、停止条件、命令路由
references/
  workflow.md                    # B 主流程与确认点
  routes/<route>.md              # 每个分析族的输入、限制、验收
  selection.md                  # 选面 SOP
  evidence.md                   # review/adoption/trust state
  legacy.md                     # 旧阶段说明，默认不加载
```

同时增加 `docs`/CLI/Schema/版本号同步审计。若暂时不拆文件，至少把历史内容移动到 `docs/legacy`，入口只引用“何时读取”。

**验收。** 新会话仅读入口即可完成命令路由；审计脚本检查命令、关键参数、退出码、schema 和版本号；README 不再把未注册的 `cae-auto` 当成可执行命令。

### P2-2：不要让 Route Registry 过早成为生产真相

`src/cae_auto/route_registry.py:1-5,154-158` 已明确是影子阶段，当前只有一个 handler；生产分派仍在 `pipeline.py` 多处分支。把 registry 立即升级为生产分派会形成目录、registry、pipeline 三处真相。

建议先做**生成式一致性**而不是重构：从现有 resolver/chain catalog 生成 registry 元数据，审计 route 是否覆盖 `prepare/readback/summarize`，但保留 pipeline 为唯一执行分派。等每条 route 都有统一 handler 协议、真机证据和迁移回归后再逐条迁移。

### P2-3：版本和证据应成为运行产物，不应只靠文档约定

每次 `run_manifest` 已记录 source revision，但能力标签、UI 展示和验证矩阵仍需要人工维护。建议把 `capability_snapshot.json` 写入 run/study，包含 route status、tool version、git identity、验证证据引用和输入契约版本。这样 review 结果在脱离仓库后仍能解释。

## 7. B 方向推荐目标架构

```mermaid
flowchart TB
    U[用户：模型/工况/工程目标/验收阈值]
    A[Assistant Orchestrator<br/>只做提问、解释、建议、状态汇总]
    C[Case Contract + Schema<br/>唯一输入契约]
    P[Plan / Chain Gate / Confirmation<br/>确定性预检]
    S[Study Provenance<br/>geometry + inventory + selection + mesh]
    X[Solver Adapter<br/>Workbench / Mechanical / future adapters]
    E[Evidence Bundle<br/>snapshots + readback + manifest + hashes]
    T[Trust / Engineering Checks<br/>execution / numerical / mesh / convergence / limits]
    R[Review + Adoption<br/>带限制结论和人工记录]
    UI[CLI / Tauri UI]

    U --> A --> C --> P
    P --> S
    S --> X --> E --> T --> R
    UI <--> A
    UI <--> C
    UI <--> P
    UI <--> R
```

各层职责要固定：

| 层 | 负责 | 不负责 |
|---|---|---|
| Assistant Orchestrator | 把自然语言补成问题清单、解释候选方案、展示状态 | 不绕过 gate，不直接写 solver 脚本，不代替采用决策 |
| Case Contract | 材料、选择器、载荷、分析链和 mesh 的结构化输入 | 不推断用户没有提供的工程事实 |
| Plan/Gate | 合法性、缺项、确认项、可执行命令 | 不判断结果是否满足产品许用值 |
| Solver Adapter | 创建、执行、回读 ANSYS 工程 | 不把 `Solved` 宣称为合格 |
| Evidence | 保存输入/环境/模型/网格/结果身份 | 不解释工程意义 |
| Trust/Checks | 确定性数值和物理检查 | 不替用户接受未决假设 |
| Assistant | 用自然语言比较、解释、提出下一步 | 不静默变更边界条件并重跑 |

## 8. B 阶段实施路线

### Batch B0：先把信任边界做成契约

1. `trust_state` 统一 JSON schema；
2. `mesh_quality_unverified`、收敛未关联、模态未覆盖都能阻止正式采用；
3. UI 与 CLI 同读同一份状态；
4. run/study 写入 capability snapshot；
5. 用现有 DZ097、9+11 release flow 和一个网格负例做离线回归。

**完成标准：** 任意 run 都能回答“算没算完、数值是否回读、网格是否有证据、是否收敛、能否正式采用、限制是什么”。

### Batch B1：来源和复核绑定

1. `geometry_gate` 与 `study` 绑定；
2. selection review 增加 model/inventory/selector signatures；
3. stale review 拒绝写回；
4. 收敛 level 质量门和 final mesh fingerprint 接入；
5. UI 处理 adoption 和 convergence 一等状态。

**完成标准：** 换模型、换盘点、换网格或改工况后，旧结论不能静默复用。

### Batch B2：工程合理性检查包

1. 静力平衡和约束/载荷冲突；
2. 热能平衡；
3. 动态频带/模态参与；
4. 时间步/频率分辨率；
5. 用户限值和单位统一。

**完成标准：** 每条 route 都有 `pass/warn/unverified/fail` 的检查契约和真机探针；没有工程限值时只给数值与假设。

### Batch B3：减轻 AI 上下文和用户操作负担

1. 拆 Skill 入口；
2. 由 `chains --json`、schema 和 capability snapshot 驱动 AI；
3. UI 直接展示可执行下一步；
4. 将复核和采用状态转成可读的原因/动作，而不是只显示退出码。

### 暂不做

- 不为未来多求解器提前抽象完整 plugin 平台；
- 不让 AI 自动猜分析链并连续运行；
- 不把所有几何简化自动化；
- 不把结果云图质量当成工程可信度；
- 不先做通用优化器、参数搜索或全自主修复。

## 9. 最终评价

这套方案最值得保留的是**显式决策、确定性门禁、证据追溯和用户复核**；最需要改变的是**信任等级的统一、来源身份的绑定和工程检查的分层**。

如果现在继续增加更多链，系统会变得“能算更多”，但 B 用户仍然不知道“这个结果能不能用”。先把采用闭环补齐，才是从自动化工具变成智能仿真助手的关键一步。
