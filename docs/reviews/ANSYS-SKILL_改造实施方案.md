# ANSYS-SKILL 改造实施方案

> 来源：[B 主评审](B_智能仿真助手方案评审.md)、[C 补充建议](C_AI仿真工程师演进建议.md)
>
> 定位：以 B「智能仿真助手」为主线，C「AI 仿真工程师」只做后续增量。
>
> 编制日期：2026-12-30（评审基线：Core `304001e`，工作树有未提交修改）
>
> 适用对象：`ANSYS-SKILL` 核心仓库，以及协同的 `ANSYS-SKILL-UI` 仓库
>
> 本文是实施方案，不是本轮代码变更记录。当前工作树已有未提交改动，实施时必须保留这些改动并先建立可识别的基线。

## 1. 目标与边界

### 1.1 总目标

把当前“能受控地调用 ANSYS 并保存证据”的自动仿真工具，改造成 B 定位的智能仿真助手：

```text
用户提供模型、材料、工况和工程目标
    ↓
系统帮助补齐输入并解释可选方案
    ↓
确定性 plan / gate 放行
    ↓
Workbench / Mechanical 求解
    ↓
回读、证据、网格、收敛和工程合理性检查
    ↓
输出带适用范围的复核结论
    ↓
用户明确记录正式采用、限制采用或拒绝
```

核心判断必须分开：

```text
Solved                  = 求解器完成
readback verified       = 结果字段回读并核对
mesh/convergence valid  = 数值证据达到声明的质量标准
engineering adopted     = 责任人明确接受且范围清楚
```

任何一层都不能替代下一层。

### 1.2 近期范围：B

B 阶段只做以下事情：

- 统一运行可信度状态；
- 阻断不完整回读、执行失败或证据损坏的正式采用；
- 把当前源码身份、能力状态和真机验证证据写入运行产物；
- 绑定 geometry、inventory、selection、case、mesh、convergence 和 run 的来源关系；
- 补静力、热、动态分析的最低工程合理性检查；
- 让 CLI、复核报告和 UI 使用同一份核心状态；
- 降低 Skill 入口和历史内容对 AI 路由的干扰。

### 1.3 后续范围：C

C 阶段只在 B-00～B-07 的批次验收全部通过后启动；其中 C-01 仍先以只读方式试点，不能因 B 的部分批次先完成而提前开放写入或求解权限。

- `EngineeringIntent`：表达用户要回答的工程问题；
- `PlanProposal`：提出可审阅的分析方案和假设；
- provenance：记录输入字段来自用户、文档、AI 推断还是工程师确认；
- 受确认的 `CaseSpec` diff；
- 基于 review flag 的受限迭代建议；
- 带证据引用的结果解释和案例复用。

### 1.4 明确不做

当前方案不包含：

- 立即重写现有 solver adapter；
- 立即让 `Route Registry` 接管生产路由；
- 让 AI 自动猜分析链并连续运行；
- 让 AI 自动修改固定约束、接触类型或材料牌号来“修到通过”；
- 立即引入多求解器插件平台、消息总线、图数据库或通用优化器；
- 把云图视觉效果当作工程可信度；
- 因为未来 C 需求而提前替换现有 `CaseSpec` / `case.yaml` 主契约。

## 2. 已知基线与实施原则

### 2.1 当前基线

- `plan` 已有 `fix_input`、`confirm_required`、`run_convergence`、`run_once` 四态；
- `run-case` 已有暂存、单位同步、SolverLease、回读、manifest 和哈希校验；
- `review-run` 已有网格、回读、线性比例、模态覆盖、收敛和采用摘要；
- `record-adoption` 已有 `accepted_for_engineering`、`accepted_with_limitations`、`rejected` 三种决策；
- UI 已能在 `plan` 未放行时阻断求解；
- `random_vibration` 已有频带覆盖检查，但 SRS、harmonic、transient 等动态路由不应假定已经具备同等检查；
- 网格质量指标已经采集，`quality_gates` 仍是兼容性 opt-in 策略；
- Core 当前工作树含未提交改动，完整 20 条真机矩阵不能直接从旧版本证据推导。

### 2.2 实施原则

1. **先契约，后实现**：先定义 JSON 字段、状态转移和兼容规则，再改核心代码和 UI。
2. **核心单一真相**：trust、adoption、能力状态和来源校验由 Core 计算，UI 只呈现和收集用户输入。
3. **保留旧输入**：第一阶段只新增字段和状态，不强制所有旧 case 立刻迁移；正式采用时逐步提高要求。
4. **失败关闭**：证据缺失或状态不明确时，允许探索性运行的前提是显式标记，不能自动升级为正式采用。
5. **每批独立验收**：每批必须有离线测试；涉及 Workbench、Mechanical 或物理容差的批次必须有真机探针和负例。
6. **不把旧证据冒充新验证**：真机矩阵必须绑定 `git_head`、dirty 状态、tool version、ANSYS 版本和输入哈希。
7. **不覆盖旧产物**：新 run、新 review、新 adoption 均采用新目录或新 schema 版本；旧证据只读保留。

## 3. 目标架构

```mermaid
flowchart TB
    U[用户输入 / CAD / 工况 / 工程目标]
    I[Engineering Intent<br/>C 阶段]
    C[CaseSpec + Schema]
    G[Plan / Chain Gate / Confirmation]
    P[Study Provenance<br/>geometry / inventory / selection / mesh]
    X[Workbench / Mechanical Adapter]
    E[Evidence Bundle<br/>snapshots / readback / manifest]
    T[TrustState + Engineering Checks]
    R[Review + Adoption]
    UI[CLI / Tauri UI]

    U --> I
    U --> C
    I -. 用户确认后生成 .-> C
    C --> G --> P --> X --> E --> T --> R
    UI <--> C
    UI <--> G
    UI <--> R
```

### 3.1 各层职责

| 层 | 负责 | 禁止负责 |
|---|---|---|
| `CaseSpec` | 表达已确认的材料、选择器、载荷、分析链和网格 | 不把 AI 推断当成事实 |
| `plan` / gate | 校验输入、列出缺项、要求确认、生成可执行下一步 | 不宣称结果满足工程限值 |
| Solver adapter | 建模、求解、回读 ANSYS 状态和指标 | 不把 `Solved` 变成“合格” |
| Evidence | 保存快照、版本、模型、网格和结果身份 | 不替用户解释工程意义 |
| `TrustState` | 汇总执行、回读、质量、收敛和采用前提 | 不替代责任人的采用决定 |
| UI | 编辑、呈现、引导、调用 Core | 不复制 Core 规则 |
| C Assistant | 提问、比较方案、解释结果、生成 diff | 不绕过 gate、静默改边界或自动采用 |

## 4. 批次总览

| 批次 | 目标 | 优先级 | 前置 | 主要仓库 | 交付门槛 |
|---|---|---:|---|---|---|
| B-00 | 建立基线和新契约骨架 | P0 | 无 | Core | schema、基线清单、测试夹具 |
| B-01 | 统一 TrustState 与采用阻断 | P0 | B-00 | Core + UI | 正式采用无法绕过致命未决项 |
| B-02 | 能力身份与证据快照 | P0 | B-00 | Core + UI | 每个 run 能解释由哪版能力产生 |
| B-03 | 来源绑定与 stale 防复用 | P1 | B-01、B-02 | Core | 换模型/盘点/网格后旧结论失效 |
| B-04 | 结果与 study 失败恢复 | P1 | B-01、B-02 | Core + UI | 异常失败可追踪、可重试 |
| B-05 | 工程合理性检查包 | P1 | B-01、B-03 | Core | 静力/热/动态各有检查契约和真机证据 |
| B-06 | UI 复核与收敛一等展示 | P1 | B-01、B-03、B-04 | UI | UI 不误导采用状态 |
| B-07 | Skill、文档和路由一致性治理 | P2 | B-01、B-02 | Core 文档 | AI 路由不依赖历史噪声 |
| C-01 | 只读工程方案助手 | C1 | B-00～B-07 | Core + UI/Agent | 只提建议，不写入、不求解 |
| C-02 | 可审阅输入草案 | C2 | C-01 | Core + UI/Agent | 所有 AI 字段可追溯，用户确认后才写入 |
| C-03 | 受限迭代和结果解释 | C3/C4 | C-02 + 真机检查稳定 | Core + UI/Agent | 每轮有 diff、权限和独立证据 |

建议顺序是 `B-00 → B-01/B-02 → B-03/B-04 → B-05 → B-06/B-07 → C-01`。B-05 的物理容差不要阻塞 B-01/B-02 的契约改造，但在 B-05 完成前不能宣传“工程可信度闭环”。

## 5. B-00：基线与契约骨架

### 5.1 目标

建立可追踪的实现基线，先定义新产物格式，避免后续核心和 UI 各自发明一套状态。

### 5.2 工作项

1. **冻结评审基线**
   - 记录当前 Core HEAD、工作树 dirty 状态、UI HEAD、Python/ANSYS 版本；
   - 将当前未提交改动列为外部前置，不在本方案实施中覆盖；
   - 选定一组离线最小回归：静力、热链、RV、mesh、review、adoption、selection sync。

2. **定义 `TrustState` schema v1**

   下列 JSON 是字段与状态值草案，用来讨论契约，不是可直接落盘的 JSON Schema；正式 schema 必须把枚举、必填字段、互斥状态和兼容读取规则编码为校验约束。

   ```json
   {
     "schema_version": "1.0",
     "execution": "not_started|succeeded|failed",
     "numerical": "verified|partial_unverified|mismatch|unavailable",
     "mesh": "passed|unverified|not_enabled|failed|not_applicable",
     "convergence": "passed|unlinked|not_required|failed|unverified",
     "acceptance_basis": "provided|missing|not_applicable",
     "engineering_checks": [],
     "geometry_gate": "passed|standalone|stale|failed|not_applicable",
     "contact_state": "verified|unconfirmed|not_applicable",
     "material_state": "verified|model_default_confirmed|unverified|invalid|not_applicable",
     "adoption_eligibility": "exploratory|formal|limited|reject",
     "fatal_flags": [],
     "unresolved_flags": [],
     "reasons": []
   }
   ```

   `acceptance_basis=missing` 是新增状态，表示用户未提供工程限值；不能由 AI 猜一个默认许用值。

3. **定义状态来源**
   - Core 生成 `trust_state`；
   - `review_summary.json`、`pipeline_result.json` 和 UI 都引用它；
   - `adoption.json` 保存用户决策，同时保存写入时的 `trust_state` 快照；
   - 不允许 UI 自行根据“文件存在”推断正式接受。

4. **定义采用策略**
   - 状态映射必须集中定义并覆盖所有枚举：执行/manifest/transport/readback 失败、`mesh=failed`、`convergence=failed`、`geometry_gate=stale|failed`、`material_state=invalid`、`contact_state=unconfirmed`、非 `Solved` 均为 fatal，只能 `rejected`；
   - `execution=not_started` 只能是 `exploratory`，不得创建可供正式采用的 run 记录；
   - `partial_unverified`、`mesh=unverified|not_enabled`、`convergence=unlinked|unverified`、缺工程限值、standalone geometry、未确认接触/材料、任何 `engineering_checks[].blocks_adoption=true`：不能 `accepted_for_engineering`；
   - 只有显式 `quality_policy: disabled` 可在记录原因和 scope 后 `accepted_with_limitations`；该策略不能覆盖 fatal flags；
   - 所有 `engineering_checks` 必须并入 trust eligibility；`status=fail` 且 `blocks_adoption=true` 时拒绝 formal 和 limited，只允许 `rejected`；`warn/unverified` 按各检查声明的 adoption effect 处理；
   - `accepted_with_limitations` 必须有非空 scope；
   - `accepted_for_engineering` 至少要求显式 operator，是否要求 reviewer 在 B-01 的契约评审中定稿；
   - 失败 run 不能用填写 scope 的方式伪装成“有条件接受”。

### 5.3 交付物

- `schemas/trust_state.schema.json` 或项目约定的等价 schema；
- `docs/adr/` 新 ADR：TrustState 与采用决策边界；
- 失败、partial readback、not_enabled、缺限值的最小 JSON fixture；
- Core/UI 字段映射表。

### 5.4 验收

- schema 能通过 JSON Schema 校验；
- 旧 `review_summary` 仍可读取；
- 新产物不覆盖旧证据；
- 任何状态字段都有唯一生成方和唯一解释。

## 6. B-01：统一信任状态和采用阻断

### 6.1 目标

先修最危险的“结果能算完但采用判断不严密”问题。

### 6.2 Core 改造

#### 6.2.1 修正 partial readback

涉及方向：

- `src/cae_auto/verification.py`；
- `src/cae_auto/pipeline.py`；
- `src/cae_auto/review.py`；
- 对应 `tests/unit` 回归。

规则：

- 只要 `unverified` 非空，不能返回全量 `ok=true`；
- 输出 `complete_verified`、`partial_unverified`、`mismatch`、`unavailable`；
- Markdown 和 JSON 都列出具体缺失指标；
- `readback_only` 指标必须明确不等同于 initial/readback 比较通过。

#### 6.2.2 定义 fatal adoption flags

增加集中式规则，不把判断散落在 UI：

```text
fatal_for_adoption =
  solver_execution_failed
  manifest_not_verified
  transport_not_ok
  readback_mismatch
  readback_unavailable
  solution_not_solved
  mesh_quality_failed
  convergence_failed
  engineering_check_failed (when blocks_adoption=true)
  unsupported_or_unconfirmed_contact
  material_input_invalid
```

`validate_adoption` 在 fatal flag 存在时只接受 `rejected`，并拒绝写入可用的正式采用记录。

#### 6.2.3 材料输入错误分级

热链的 `allow_model_default_material=True` 当前存在跳过 grade 解析的兼容分支，未知牌号可能因此回退到模型默认材料。不能把这类输入错误当成普通“缺少显式物性”。

- `missing_material_properties`：可在明确说明后请求用户确认模型默认材料；
- `unknown_material_grade`：默认 `fix_input`，不能靠允许默认材料选项吞掉拼写错误；
- 若兼容路径仍允许未知 grade 使用模型默认材料，必须标记 `grade_unapplied`、`material_unverified`，并禁止正式采用；用户确认字段只是标签可解除错误歧义，但不能把未验证材料提升为正式采用资格。

**验收：** 对热链分别输入 `MODEL_DEFAULT`、合法 grade、拼错 grade；只有明确确认的模型默认材料路径可继续，拼错 grade 默认阻断；继续运行时结果和 adoption 都明确显示牌号未应用、材料未验证。

#### 6.2.4 统一网格状态

保留当前兼容行为并收紧采用语义：

- `default`：可以求解，但没有质量证据时是 `unverified`；
- `explicit + quality_gates`：按门槛判定；
- `explicit` 无 gates：不能伪装成 pass，应明确 `not_enabled` 并进入采用未决项，或者按 `quality_profile` 生成参考门并写入实际判定；具体保守策略要写 ADR；
- 只有显式 `quality_policy: disabled` 才允许不判质量门，并强制采用决策为 `accepted_with_limitations`，记录 scope 和未验证原因；
- 任何一档收敛质量失败，该档不得进入成功数值集合或用于支持收敛结论。

#### 6.2.5 多体接触与螺栓范围

当前没有通用多体 `contact` 契约。现有静力线性螺栓路径限定 `bolts[].connection=beam`，不能外推为一般接触能力；`bonded_equivalent` / `rigid_spider`、预紧和多种动态链中的螺栓仍有明确边界。B 阶段应补充多体界面的显式策略：`bonded`、`frictionless`、`frictional`、`user_review_required`。未实现的类型必须 `fix_input` 或 `confirm_required`，不能让 Mechanical 自动生成的接触默默决定语义。

**验收：**

- 两个实体无螺栓且无显式接触策略时，不能进入正式采用；
- 已实现的接触策略在回读中记录界面数量、类型、状态和未处理界面；
- 螺栓正例只抑制预期界面，并核实梁存在、未抑制且材料正确；
- 对不支持的 `preload_N`、摩擦/分离接触、多面组合及未验证动态螺栓链，保持明确拒绝；
- 不把 `static_structural → modal → random_vibration` 的已验证预应力螺栓证据扩展到其它动态路由。

#### 6.2.6 采用记录责任人

- operator 不再只靠环境变量静默填充；至少记录 `operator_source`；
- 正式采用要求显式 operator；
- `reviewer` 是否强制由产品使用场景决定，建议正式工程采用要求填写。

### 6.3 UI 改造

涉及方向：

- `AdoptionPanel.tsx`：scope 根据 decision/flags 动态必填；fatal flags 时禁用接受选项；
- `ReviewChecklist.tsx`：按 `decision` 着色，逐条展示 flags；
- `ResultConclusionBar.tsx`：徽标按 `accepted_for_engineering`、`accepted_with_limitations`、`rejected` 分色；
- UI 类型定义和 JSON 解析使用 TrustState，而不是文件存在判断。

### 6.4 验收

必须覆盖：

1. 缺少 `ForceReaction` 的静力回读：不能显示“回读一致”；
2. 每类 fatal 状态（执行失败、manifest/transport 失败、readback mismatch/unavailable、mesh failed、convergence failed、blocking engineering check、非法材料/未确认接触）都只能 `rejected`；
3. `solver_execution_failed + scope` 以及 `engineering_check fail + blocks_adoption=true + scope`：都不能记录 `accepted_with_limitations`；
4. default 网格：可以看数值，但正式采用被挡；
5. explicit 无 gates：与 default 的采用语义按 ADR 统一；显式 `quality_policy: disabled` 只能 limited；
6. partial readback、未验证材料、standalone geometry、缺工程限值、未确认接触均不能 formal；
7. UI、CLI、Markdown 对同一个 fixture 输出同一 eligibility。

## 7. B-02：能力身份与证据快照

### 7.1 目标

让 AI、CLI、UI 和脱离仓库的 run 产物都知道：这次结果由哪份源码、哪种能力状态和哪套 ANSYS 环境产生。

### 7.2 能力状态

统一使用：

```text
verified
implemented_unverified
planned
blocked
```

含义：

- `verified`：有绑定 commit、ANSYS 版本、输入和真机证据；
- `implemented_unverified`：代码存在，但当前能力没有对应真机证据；
- `planned`：目录有规划，不能执行；
- `blocked`：已知不可用或被硬边界拒绝。

### 7.3 `capability_snapshot.json`

建议每个 run 和 study 写入：

```json
{
  "tool_version": "1.3.9",
  "source_revision": {
    "git_head": "...",
    "git_dirty": true
  },
  "solver_environment": {
    "ansys_version": "252",
    "python_version": "3.12"
  },
  "route": "static_loads",
  "status": "implemented_unverified",
  "verified_revision": "...",
  "verified_matrix_ref": "docs/VERIFIED_MATRIX.md#...",
  "limitations": [],
  "required_confirmations": []
}
```

### 7.4 实施策略

1. 先由 Core 生成，不让 UI/Agent 拼装；
2. `run_manifest` 引用 snapshot 的 hash；
3. `plan` 和 `chains --json` 展示 route status；
4. dirty 工作树允许探索性运行，但结果显式写“不能等同发布验证”；
5. release matrix 以 commit+证据更新能力状态，禁止人工只改文档标签。

### 7.5 验收

- clean/tagged 与 dirty 工作树的 source identity 不同；
- 未有真机证据的 route 不会输出 `verified`；
- 删除或移动仓库后，run 仍能从 snapshot 解释自身来源；
- UI 能显示“当前工作树 / 已验证版本 / 未验证”三种状态。

## 8. B-03：来源绑定与 stale 防复用

### 8.1 Geometry gate 与 study 绑定

`--study` 模式下，`plan`/`run-case` 需要验证：

- `study.json.geometry_gate` 存在且状态可接受；
- final model SHA 与 study 记录一致；
- inventory model SHA 与 final model 一致；
- case SHA 与 study draft/confirmed baseline 的规则一致。

standalone 模式允许用于探索，但必须明确写 `geometry_gate=standalone`，并在 manifest 记录 bypass 原因、模型来源和适用范围。standalone run 默认只能产生探索级结论；只有用户显式确认几何方法、来源和适用范围后，才能进入有限采用，仍不得绕过其它信任状态和工程检查。

不能把“没有 study”静默解释成 `skip`，也不能让 standalone 直接生成正式工程采用资格。

### 8.2 两阶段几何简化与保护区

保留 `protected_regions`、面存活、体积和包围盒守卫，不把现有启发式包装成自动判断“对结果无影响”。

1. **初筛几何**：仅对明显与工况无关且通过拓扑/体积/面存活守卫的特征提出候选，输出删除清单和风险等级；未指定保护区时不能声称安全。
2. **工况后复核**：根据 selection rules、support、load、contact、thermal source 推导保护区；检查初筛删除清单是否与安装孔、加载区域、连接区域或关注区域相交。相交时回到人工确认或保守模型。
3. **重新盘点**：几何优化后必须重新映射选择器、生成 inventory 并更新 SHA；旧 face ID 不得直接沿用。

**验收：** 带安装孔、加载面和圆角的模型，在未指定保护区时只输出候选清单；绑定面后若候选与保护区相交，必须阻断或要求确认；优化后选择器重新映射并完成盘点。

### 8.3 选面复核绑定

复核 manifest 当前已有 `original_face_ids`、case 路径和 case SHA；新增：

- model SHA；
- inventory 文件 SHA；
- target 的面积、质心、surface type 等几何签名；
- review 生成时的 case SHA；
- sync 时的当前三类 SHA。

sync 遇到模型、inventory 或选择目标签名变化时：

```text
返回 review_stale
保留 Workbench 复核工程
不写回 case.yaml
要求重新生成或明确重新确认
```

### 8.4 收敛研究与最终 run 绑定

保留现有 level fingerprint 复用保护，再补最终采用检查：

- final run 的 model/case/inventory SHA；
- mesh profile、global size、growth、local refinements；
- quality policy/gates；
- 被关联的 convergence level fingerprint；
- convergence criterion（legacy/gci）及本次实际采用的判据；
- final run 是否等于研究档或由受控 `convergence_to_explicit` 产物派生。

收敛档质量状态必须记录；不能因为 quality gates 不继承就把质量失败档当成完整成功证据。任何质量失败档不得进入成功数值集合。`legacy` 和 `gci` 的采用结论必须明确显示实际判据，不能只写 `converged`。

### 8.5 验收

- 替换几何但复用同一面号时，sync 拒绝写回；
- inventory 变更时，旧 review 变 stale；
- 收敛后修改 2.0 mm、growth rate 或局部细化，再关联旧结果，返回 `mesh_fingerprint_mismatch`；
- 收敛档质量失败时，该档不进入成功数值集合；
- 修改 level mesh 参数、case 或输入来源后，旧 level fingerprint 不能支持采用；
- `legacy` 与 `gci` 的采用结论明确标注本次生效判据；
- 替换 final model 或篡改 inventory 后，`plan` 和 `run-case` 给出 stale/geometry gate 错误；standalone run manifest 记录 bypass 原因且默认只能探索；
- 旧 run 的结论不会在 `study-status` 中显示为当前有效。

## 9. B-04：失败恢复与 study 状态

### 9.1 目标

把“异常退出留下目录但 study 不知道”变成可诊断状态。

### 9.2 区分两类失败

1. **正常返回失败 outcome**
   - `run_case` 返回 `PipelineOutcome(status=failed)`；
   - CLI 当前已经尝试登记 `study.json`；
   - 保持这条路径，并补测试确认。

2. **异常退出**
   - solver busy、lease timeout、Workbench/OS 异常等抛出异常；
   - 如果 run 目录和 manifest 已建立，CLI 应登记 `status=failed`；
   - 如果登记失败，`study-status` 应扫描未登记的 manifest 并报告。

### 9.3 失败记录字段

```text
run_id
kind
status=failed
error
run_dir
case_sha256
model_sha256
inventory_sha256
source_identity
retryable
next_step
```

### 9.4 验收

- 触发 lease timeout 后，`study-status` 能看到失败 run；
- 已占用的 run-id 给出明确“不可复用/可新建 run-id”提示；
- 失败目录不被错误删除；
- 重试不覆盖旧 manifest 和旧日志。

## 10. B-05：工程合理性检查包

这一批不要先追求复杂算法，先建立统一检查协议和每个分析族的最小可用集合。

### 10.1 检查协议

每项检查输出：

```json
{
  "check_id": "static.reaction_balance",
  "status": "pass|warn|unverified|fail",
  "inputs": [],
  "observed": {},
  "threshold": {},
  "evidence": [],
  "message": "",
  "blocks_adoption": true
}
```

容差必须按分析族、载荷类型和单位制校准，不能先写一个全局百分比。

### 10.2 静力最低检查

1. 外力/重力/压力合力与支反力平衡；
2. 必要时检查力矩平衡；
3. fixed/load 面为空、重叠或明显冲突；
4. 刚体运动或约束不足提示；
5. 载荷集中在奇异区域时给 warning；
6. 回读 `reaction_total` 不只作为普通指标，而要进入 numerical checks。

已有 `expected_support_reaction_N` 不能只留在测试辅助函数，需接入正式 pipeline/review。

### 10.3 热分析最低检查

1. 热源、温度边界、对流边界的作用对象存在且可追溯；
2. 热输入与边界散热/热流结果的能量平衡；
3. 温度范围、方向和单位检查；
4. 没有热量平衡证据时标 `unverified`，不宣称热结果已验证。

### 10.4 模态、RV、SRS 最低检查

1. 激励频带与提取最高频率；
2. 阻尼值和组合规则回读；
3. 有效质量参与系数；
4. 频带覆盖不足标 `unverified` 或 `fail`；
5. 区分当前 `random_vibration` 的 `modal_coverage` 与 SRS/harmonic/transient 的新增检查。

### 10.5 谐响应、瞬态和疲劳

- harmonic：频率步长、阻尼、峰值频率和相位输入；
- transient：时步相对激励特征的分辨率、时间表边界和峰值时刻；
- fatigue：S-N 曲线来源、均值应力假设、循环定义和上游静力 run 绑定。

### 10.6 验收方式

每个分析族至少准备：

- 一个正例真机探针；
- 一个缺字段或不平衡负例；
- 一个边界值/单位制案例；
- 一个离线纯函数测试；
- `review_summary` 和 `trust_state` 中的结果展示。

在 B-05 完成前，系统只能声称“结果复核增强”，不能声称“自动工程验收”。

## 11. B-06：UI 与收敛闭环

### 11.1 UI 采用表单

- 从 `review_summary.json.trust_state` 读取可用决策；
- fatal flags 存在时只显示拒绝或禁用接受选项；
- scope 根据决策和 flags 动态必填；
- 逐条显示 unresolved flags、中文解释、建议动作；
- 采用徽标显示真实 decision，而不是 `adoption.json` 是否存在。

### 11.2 收敛展示

- 把 convergence study 作为独立对象展示；
- level run 归入研究分组，不混入普通 run；
- 展示 criterion、levels、quality status、GCI/legacy 结论和 final fingerprint；
- 结果页能够将最终 run 与 `linked_convergence` 关联；
- adoption 记录中显示关联研究和限制。

### 11.3 验收

- `mesh_quality_unverified` 的 run 在 UI 提交前就提示不能正式接受；
- rejected 显示红色“不采用”，limited 显示限制，formal 显示正式采用；
- convergence 完成后能在结果页关联，不要求用户手写 CLI 参数；
- UI 端到端只调用 Core，不新增一套采用判定。

## 12. B-07：Skill 与路由治理

### 12.1 Skill 分层

目标结构：

```text
SKILL.md                         # ≤200 行：定位、硬边界、停止条件、路由入口
references/
  workflow.md                    # B 工作流和确认门
  routes/<route>.md              # 路由输入、限制、验收
  selection.md                   # 选面 SOP
  evidence.md                    # TrustState、review、adoption
  legacy.md                      # 历史阶段，默认不加载
```

第一步不必一次搬完 84 KB 文件，可先：

1. 生成命令/路由索引；
2. 标记历史段落 `deprecated`；
3. 把当前入口和停止条件移到首屏；
4. 再逐节下沉 references；
5. 保证旧链接和旧命令仍能查到。

### 12.2 单一事实源

- README、SKILL、pyproject、CLI 命令表和 JSON Schema 做自动审计；
- README 只写实际可执行的入口；
- `cae-auto` 若未注册 console script，不在文档中当作可直接执行命令；
- Route Registry 继续作为影子元数据，先做覆盖审计，不接管 pipeline 分派；
- 文档中的 `supported` 必须由能力快照/验证矩阵生成或校验。

### 12.3 验收

- 新会话只读入口文档即可完成基本路由；
- 命令、参数、退出码、schema 和版本号同步检查通过；
- shadow registry 对所有生产 route 的 prepare/readback/summarize 覆盖情况可报告；
- 生产 pipeline 仍只有一个执行真相。

## 13. C 阶段实施方案

### C-01：只读工程方案助手

- **输入：** 用户文字、CAD 盘点、材料资料、已有 route capability snapshot。
- **输出：** 对有可行路线的问题比较 1～3 个候选的所需输入、假设、成本、风险和选择依据；没有可行路线就说明阻断原因，不凑数。
- **权限：** 只读，不写 `case.yaml`，不启动求解。

`EngineeringIntent` 最小字段：

```yaml
question: "用户要回答的工程问题"
response_of_interest: []
acceptance: {}
assumptions: []
unknowns: []
source_refs: []
```

验收：

- 候选只能来自当前 capability snapshot；
- `planned` / `blocked` route 不会生成可执行 case；
- 每个字段能追溯到用户资料、文档或 AI 推断；
- 专家能区分事实、假设和建议。

### C-02：可审阅输入草案

引入 `PlanProposal` 和 `CaseSpec diff`：

```text
EngineeringIntent
    ↓
PlanProposal
    ↓ 用户确认
CaseSpec diff
    ↓ plan
用户再次确认
    ↓
case.yaml / study
```

约束：

- AI 不能直接覆盖主 `case.yaml`；
- unknown 不能自动填成默认值；
- 载荷方向、材料牌号、选择器、mesh 和 analysis_chain 改动必须可视化 diff；
- 用户确认记录进入 provenance/assumption ledger。

### C-03：受限迭代与结果解释

采用建议式迭代：

```text
review flag
    ↓
remediation playbook
    ↓
候选修改 + 副作用 + 预计成本
    ↓ 用户确认
新 case diff / 新 run
```

权限分级：

| 等级 | 允许 | 默认策略 |
|---|---|---|
| L0 | 读结果、读文档、解释 | 允许 |
| L1 | 生成方案和 diff | 允许，但不写主 case |
| L2 | 用户确认后写 study/case | 逐项或批次确认 |
| L3 | 执行已确认 run | 需要授权 |
| L4 | 正式采用/发布 | 永远需要责任人确认 |

禁止自动做的修复：

- 增大固定约束；
- 把未定义接触改成 bonded；
- 把未知材料改成钢或模型默认材料；
- 降低激励频带以消除模态覆盖问题；
- 覆盖旧 run 或旧采用结论。

## 14. 版本、测试与发布策略

### 14.1 每个批次的测试层级

| 测试层 | 用途 | 适用批次 |
|---|---|---|
| 纯函数单测 | 状态映射、flags、fingerprint、schema | 全部 |
| 契约/CLI 单测 | exit code、JSON、原子写入、错误路径 | B-01～B-07 |
| UI 单测 | badge、表单、状态分组、失效提示 | B-01、B-06 |
| 集成夹具 | run/review/adoption/study 闭环 | B-01～B-06 |
| ANSYS 真机探针 | Workbench/Mechanical API、物理指标和容差 | B-03、B-05、B-06 |
| release matrix | 当前 commit 的发布级证据 | 阶段收尾 |

### 14.2 发布门

每个涉及求解路径的批次不能只靠离线测试结束。至少要有：

- 当前 commit 和 dirty 状态；
- ANSYS 2025 R2/v252 环境；
- 代表性正例；
- 代表性负例；
- manifest、readback、review、adoption 证据；
- `docs/VERIFIED_MATRIX.md` 登记；
- 未验证 route 保持 `implemented_unverified`，不得写成 `verified`。

### 14.3 回滚原则

- 新 schema 字段采用可选读取、强制生成；
- 旧 run 只读，不重写；
- UI 遇到未知 trust 字段显示 `unverified`，不默认当 pass；
- 新 adoption 策略若发现兼容性问题，可先降级为“阻断正式采用”，不能放宽到静默接受；
- 任何真机失败保留 evidence 和失败原因，不删除以“清理结果”。

## 15. 推荐的实际执行顺序

### 第一阶段：先把安全边界做实

1. B-00 基线与 schema；
2. B-01 TrustState、partial readback、fatal adoption；
3. B-02 capability snapshot；
4. 运行离线回归和最小真实静力/热/RV 探针。

**阶段出口：** 任意 run 都能回答“是否算完、回读是否完整、质量是否有证据、能否正式采用、由哪版代码产生”。

### 第二阶段：阻断 stale 复用

5. B-03 geometry gate、selection review、convergence binding；
6. B-04 异常失败登记和 study-status；
7. 重新跑 selection/review/convergence 相关真机负例。

**阶段出口：** 换模型、换盘点、换网格、改 case 或异常退出后，旧结论不会静默变成当前结论。

### 第三阶段：补工程合理性

8. B-05 先做静力反力平衡；
9. 再做热能平衡；
10. 再做动态模态参与和时间/频率分辨率；
11. 最后接入 fatigue/route-specific 检查。

**阶段出口：** 每个主分析族都有 `pass/warn/unverified/fail` 检查和正负真机证据。

### 第四阶段：对齐 UI 和知识入口

12. B-06 UI 采用与收敛闭环；
13. B-07 Skill 分层、命令审计、Route Registry 覆盖审计；
14. 绑定 release matrix 和版本发布门。

**阶段出口：** 用户在 UI 或 CLI 中看到的采用状态、限制和下一步一致，AI 不需要依赖历史段落猜能力。

### 第五阶段：启动 C

15. C-01 只读方案助手；
16. 经过专家案例集验收后做 C-02 输入草案；
17. 再做 C-03 受限迭代和带证据结果解释。

## 16. 关键决策清单

以下决定在编码前必须写入 ADR 或批次设计记录，不能藏在实现细节里：

1. `TrustState` 的正式枚举和状态优先级；
2. 哪些 flags 是 fatal、哪些只能限制采用；
3. explicit 无 `quality_gates` 的最终策略；
4. `accepted_for_engineering` 是否强制 reviewer；
5. standalone case 是否允许正式采用；
6. geometry gate stale 时是否允许仅重新盘点；
7. convergence 最终 run 的派生关系和 fingerprint 粒度；
8. 静力/热/动态平衡的容差来源和单位制策略；
9. capability snapshot 与 VERIFIED_MATRIX 的自动生成方式；
10. C 阶段 AI proposal 的用户授权粒度。

## 17. 最终验收标准

当以下条件全部满足，B 阶段才算完成：

- `TrustState` 已由 Core 生成，CLI、review 和 UI 共用；
- partial readback 不再显示为全量通过；
- 失败、证据损坏、状态非 `Solved` 的 run 不能被正式接受；
- default、explicit、convergence 的质量状态有一致采用语义；
- run 具有源码、能力、ANSYS 环境和输入来源身份；
- geometry、selection、inventory、case、mesh、convergence 的 stale 能被检测；
- 异常失败 run 可在 study 中追踪和重试；
- 静力、热、动态各有至少一个工程合理性检查及真机正负例；
- UI 不把“有 adoption 文件”显示成“已接受”；
- Skill 入口、CLI、schema、能力矩阵没有关键漂移；
- 当前 commit 的真机验证矩阵已更新，未验证能力仍明确标记；
- 没有引入第二套仿真内核或绕过现有决策门。

C 阶段不以“AI 能自动运行多少次”作为完成标准，而以以下条件为准：输入来源可追溯、方案可审阅、改动有 diff、每轮有独立证据、用户权限明确、AI 不会把不确定性包装成工程结论。
