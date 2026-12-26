# ANSYS-SKILL ROADMAP

> 长期任务与路线图；未完成项不得在 SKILL/VERIFIED_MATRIX 中宣称已通过。
> 状态快照：2026-12-26（**已发布并推送 ANSYS-SKILL v1.3.9** / **UI 仓库 v0.4.4「许愿池」**：架构治理 §2.5 阶段 1/2 与阶段 3 离线试点完成，WP9 `harmonic_response` 模板片段试点与 M-10 清理通过 v252 真机烟测；UI v0.4.2 中文/容错英文分析链、物性/分力布局修复与文案白话化，UI v0.4.4 分析链链式点选（下一步推导/路径回退/最终确认/共享模型提示）； UI v0.4.3 材质牌号联想/选中自动填物性，核心材质库按机械工程知识库《02_工程材料.md》扩充至 46 个牌号并同步 Engineering Data XML；历史发布基线 ANSYS-SKILL v1.3.7 `eb4d9fb`、UI v0.4.0 `deade42`。2026-12-25/26 评审 P0/P1/P2 整改：v1.3.4–v1.3.5 正确性/安全、v1.3.6 网格 P1-5/P1-6 共用层重构 + v252 3/3 release_check 与 thermal-solid 三档真机、v1.3.7 分模块 P2 清理；UI v0.3.4–v0.4.0 安全/工具链/两栏改版与去版本号；v1.3.8/UI v0.4.1 含 helper 收口、跨仓契约/Schema/结构拆分与真机烟测）。从 v1.3.1 起每个小版本推进一小块；每个小版本推进可验证的一块并在此登记。

## 0. 当前发布状态（已发布 v1.3.9 + UI v0.4.4，2026-12-26）

- **发布状态（2026-12-26）**：`ANSYS-SKILL` `main` 已推送 v1.3.9；`ANSYS-SKILL-UI` `main` 已推送 v0.4.4「许愿池」（含重新构建安装的 NSIS 安装包）；父仓库 MAVIS 子模块指针同步；上一基线为 `1855a5e`（v1.3.9）/ UI v0.4.3（`493bcf9`）。
- **2026-12-25/26 评审整改交付**：v1.3.4 回读校验门/预检一致/证据链/study 并发锁/装配环境隔离/网格后处理收敛 fail-closed/子技能深孔与圆角；v1.3.5 P2 稳定性（暂存命名冲突、SolverLease 原子发布、跨平台进程树、材质库同步回滚）；v1.3.6 网格 P1-5/P1-6 共用层重构（Mechanical 脚本 helper/控制/指标/阈值单一来源、structural/thermal-solid contract/planner/runner 共用核心、移除 `controls_section` 漂移）；v1.3.7 网格/后处理/装配工程数据/收敛复核/子技能剩余 P2 清理。
- **UI 交付**：v0.3.4 路径/IPC 约束/原子写/进程树；v0.3.5 任务跨页重连/设置校验/文件读取保护；v0.3.6 改名「许愿池」+ P2；v0.4.0 两栏工作区、模态与结果页重排、去版本号、doctor 自检状态、项目池筛选胶囊与统一的模态/Toast/骨架样式；v0.4.1 任务运行期有界缓冲 + 日志批量 IPC + 设置 legacy/可移植回退与自动建目录；v0.4.2 中文/容错英文选分析链（多候选点选、共享模型中文写法、保留 JSON 通道）、材料物性/载荷分力/重力单位布局防重叠、全界面文案白话化；v0.4.3 材质牌号联想（输入 6061 列出 T4/T6/T651 等）与选中自动填 E/ν/ρ/k/cp，配合核心材质库 46 牌号并同步 Engineering Data；v0.4.4 分析链改为链式点选（先选第一个分析再按目录合法承接关系出下一步，路径标签可回退重选，命中目录链「最终确认」；不能传结果的组合提示按共享模型分别计算；原「全部链」与「手动指定分析链」保留）。
- **验证基线（离线）**：
  - 已发布基线（v1.3.7 / UI v0.4.0）：Core `pytest tests/unit -q` → `4008 passed, 1 skipped, 2 warnings`（skip 为 Windows 目录符号链接权限）；子技能 `130 passed`；UI `npx tsc --noEmit` 通过、`npx vitest run` 71 passed、`cargo test` 23 passed。
  - 最终版（v1.3.8 / UI v0.4.1）：Core `pytest tests/unit -q` → **4056 passed, 1 skipped, 2 warnings**；`compileall` 通过、`export_schemas.py --check` 最新；UI `npx tsc --noEmit` 通过、`npx vitest run` **82 passed**、`cargo test` **44 passed**、`npm run build` 通过；NSIS `许愿池_0.4.1_x64-setup.exe`（1,835,842 B，SHA-256 `992f6be246ae1e51729d7c07989edae3d02989358f9b543be08460dde82747ee`）已 `/S` 覆盖安装（DisplayVersion/exe 0.4.1、settings.json 哈希保持）并启动响应验证，证据 `G:/AI/04_tests/v041_ui_release_20261226/`（阶段 1 旧构建证据 `v041_ui_stage1_20261226/` 保留）。
  - UI v0.4.2 增量（2026-12-26）：`npx tsc --noEmit` 通过、`npx vitest run` **92 passed**（9 个测试文件，含新增 `chainParser.test.ts` 10 个）、`cargo test` **44 passed**、`npm run build` 通过；NSIS `许愿池_0.4.2_x64-setup.exe`（1,837,899 B，SHA-256 `b42bc93b8b6cfe9708cd0054034ccddb60890cd19ae7c89902890dd392f8db76`）已 `/S` 覆盖安装（DisplayVersion/exe 0.4.2、5,226,496 B、settings.json 哈希保持 `9813564e…21c39`），证据 `G:/AI/04_tests/v042_ui_release_20261226/`。
  - Core v1.3.9 / UI v0.4.3 增量（2026-12-26）：Core 材质库按机械工程知识库《02_工程材料.md》新增 44 个金属牌号（共 46）并同步 `materials/engineering_data/ANSYS-SKILL-Materials.xml`，`pytest tests/unit -q` → **4057 passed, 1 skipped, 2 warnings**（材质库专项 44 passed，新增 `test_default_library_includes_kb_metal_grades`）、`export_schemas.py --check` 最新；UI `npx tsc --noEmit` 通过、`npx vitest run` **97 passed**（10 个测试文件，新增 `materials.test.ts` 5 个）、`cargo test` **44 passed**、`npm run build` 通过；NSIS `许愿池_0.4.3_x64-setup.exe`（1,839,967 B，SHA-256 `3eed962300789394fcc2de336b1128d87e00944208812c0ee1d52cce99c43a58`）已 `/S` 覆盖安装（DisplayVersion/exe 0.4.3、5,227,520 B、settings.json 哈希保持 `9813564e…21c39`），证据 `G:/AI/04_tests/v043_ui_release_20261226/`。
  - UI v0.4.4 增量（2026-12-26）：`npx tsc --noEmit` 通过、`npx vitest run` **102 passed**（11 个测试文件，新增 `chainFlow.test.ts` 5 个）、`npm run build` 通过（Rust 未改，沿用 0.4.3 `cargo test` 44 passed）；NSIS `许愿池_0.4.4_x64-setup.exe`（1,841,533 B，SHA-256 `5129d2a24488c5d10e69fff1165cd3af6dce6ac3130e3a0975e2c86abe984011`）已 `/S` 覆盖安装（DisplayVersion/exe 0.4.4、5,229,056 B、settings.json 哈希保持 `9813564e…21c39`，启动 1–8 秒 `Responding=True`、标题「许愿池」），证据 `G:/AI/04_tests/v044_ui_release_20261226/`。
  - v1.3.6 v252 真机：`doctor` 14/14 ok、`precheck_gate --skip-tests` passed、`release_check --flows static_cantilever,static_bolts,mesh_structural` 3/3 passed（`G:/AI/04_tests/v136_validation_20261225/release_matrix/verified_matrix_2026-12-25_113733.md`）、`mesh-thermal --all-levels` thermal-solid 三档 succeeded（`mesh_runs/mesh_thermal_solid_beam/rel_v136_mesh_thermal/mesh_study_outcome.json`）。v1.3.7 P2 与阶段 1 改动未重跑全量真机。
- **历史已完成项复核（2026-12-26）**：本文件 §1 与 §2.1 中标记已完成/已验证的链门、`export-viz`、UI 阶段 B/C/D（3D、装配、归档/删除、打包/恢复）均在当前代码/仓库中存在，无“标为完成但代码缺失”的遗漏。
- **明确未实施的后续路线（planned，非漏项）**：§2.2 `shared_model` 同类型多工况与复杂动态分析、§2.2 共享组结果汇总/混合编排、§2.3 热应力 3 条 `planned` 链与其它待核实链、§2.4 `case.mesh.use_adaptive_sizing=true` 真机支持及更细粒度回读/更多 benchmark；这些均未在 SKILL/VERIFIED_MATRIX 宣称 supported。M-10（`workbench_batch` 目录创建时序仅 `input_prepared=False` 分支相关）、M-16 `body.Volume` 单位、PSD Direction 写入顺序待 v252 探针/真机确认后处理。

## 1. v1.3.1 交付范围（历史已完成，v252 真机验证通过）

- 链目录 `cae-auto chains`、`analysis_chain` 字段（字符串/`{id}`/自定义 `steps`/`{type: shared_model, analyses: [...]}`）、`plan`/`run-case` 链选择门与 `chain_audit`。
- 链接类型判断：`result_coupled` / `shared_model` / `single`；状态区分 `supported` / `implemented_unverified` / `feasible_not_implemented(planned)` / `infeasible`。
- 新增分析类型 `transient_thermal` 及 5 条结果链：
  - `steady_thermal → transient_thermal`（Workbench `InitialCondition.InitialEnvironment` 真实链接）
  - `static_structural → transient_structural`（MSUP 两步快捷，内部展开三分析）
  - `static_structural → modal → response_spectrum_srs`
  - `static_structural → modal → harmonic_response`
  - `static_structural → modal → transient_structural`
- `shared_model` 共享模型多分析组执行器（v1.3.1 支持 `static_structural`、`steady_thermal`、`transient_thermal`、`modal` 任选 ≥2 个不同类型；共享 Geometry / Engineering Data / Model(Mesh)，无结果传递，独立求解与分块汇总）。真机已覆盖 4 组组合：static+steady、steady+transient、static+modal、modal+transient。
- 热应力相关链保留目录结构与 `planned` 状态（未实现，`plan`/`run-case` 拒绝）：
  - `transient_thermal → static_structural`
  - `transient_thermal → transient_structural`
  - `steady_thermal → static_structural → modal`
- 接链标准流程 `docs/ADDING_CHAIN.md`、术语表 `GLOSSARY.md`、架构决策 `docs/adr/0001`、`0002`、`docs/WORKFLOW_CHAINS.md` §8、`docs/VERIFIED_MATRIX.md` 已更新。
- 真机证据：新流程 11/11、旧流程 9/9（上述两个 release_matrix）；早期手动验证证据保留在 `G:/AI/04_tests/v131_validation/`。

## 2. 后续路线（v1.3.2 起，按小版本推进）

### 2.1 全流程独立仿真 UI（阶段 B/C/D 已验证；已发布 UI v0.4.4「许愿池」）

**目标**：用户从独立桌面界面完成**模型输入到拿到仿真结果**的全流程，不依赖 Agent 对话；内核仍调用 ANSYS-SKILL（`cae_auto` / CLI / runner / 证据链）。界面为独立仓库 `MAVIS/ANSYS-SKILL-UI`（MAVIS 子模块，独立版本与发布），不改变技能是唯一仿真内核维护位置的约束。

**已确认架构（2026-12-24 grill，ADR `docs/adr/0003-standalone-ui-stage-b.md`）**：

- 技术栈：Tauri 壳（Rust）+ React + TypeScript + Vite 前端；Rust 端子进程调用 `python -m cae_auto.cli ...` 并解析 JSON stdout；不监听本地端口、无认证。
- 执行器：双执行器可切换，默认直连 CLI；Agent 执行器按通用命令模板（示例 `zcode.cmd -p {prompt}`）做任务级交接（UI 拼 study 路径/case 路径/链 id 为 prompt），UI 展示日志并轮询产物；未配置模板时置灰。
- 边界：UI 不做仿真/结果解析逻辑；沿用单机 `SolverLease` 单实例，许可被占时展示占用者与原因，不排队不抢占；开发模式运行（本机 `.venv` Python），打包/安装/升级按阶段 D。

**版本切分**：

- **v1.3.2（verified，UI 仓库 v0.1.0，2026-12-24）— 全流程 UI 闭环（不含 3D 与安装包）**：
  - 独立仓库 `ANSYS-SKILL-UI`；左侧 Study 列表 → Study 工作区，顶部步骤条「模型/盘点 → 链选择 → 边界条件 → 网格门 → 运行 → 结果/复核」，可任意跳转与回退重跑。
  - 模型/盘点：单模型 STEP 选择 + `study-id` + 门 1（skip/optimize）调 `start-case`；UI 调 `inventory` 展示面清单并点选面写 `selection_rules`；装配模式（逐件 A/B/C/D）不在本版。
  - 链选择：全量 `chains` 目录展示，`planned`/`implemented_unverified`/`infeasible` 灰显标原因不可选。
  - 边界条件：结构化表单（按链动态）+ 原始 YAML 兜底（保留未识别字段）；`plan` 校验与 `confirm_required` 确认、网格门 `case.mesh.decision` 按契约引导。
  - 运行：`run-case` 启动 / 日志 / 取消 / 超时；双执行器（默认直连 CLI，Agent 模式可选）。
  - 结果/复核：指标表格（`pipeline_result.json`/`results.json`）+ 已有静态图 + 四栏 review 摘要 + `record-adoption` 表单记录。
  - 验收：UI 后端离线单测 + CLI mock；v252 真机以 `cases/_benchmarks/cantilever_static` 的 STEP 从 UI 走完全流程并与 CLI 直跑对照；真机证据入 `G:/AI/04_tests/`，在 UI 仓库独立记录。
  - **状态（2026-12-24）**：已在 UI 仓库实现并通过 v252 真机验收（study `ui_acpt_cantilever_20261224`，证据 `G:/AI/04_tests/v132_ui_acceptance_20261224/`，记录见 UI 仓库 `docs/ACCEPTANCE_v0.1.0.md`）；离线 vitest 38 + Rust 12 通过；真机 `run-case` 81.844 s succeeded，指标与 CLI 直跑一致；Agent 执行器已用 stub 验证通道并以本机 zcode CLI 0.18.4 headless 真实验证任务级交接（plan→run-case→review-run；`agentreal01` succeeded 116.8 s、readback ok），未配置模板时置灰。
- **v1.3.3（verified，UI 仓库未发版；2026-12-24）— 3D 结果查看器 + 内核导出契约**：ANSYS-SKILL 新增导出命令 `export-viz`（读 RST → 外表面三角网/表面节点场/峰值记录，不重开 ANSYS）；UI 消费契约产物并用 three.js 展示网格几何 + 结果云图（字段切换+色标）+ 峰值节点标记。
  - **状态（2026-12-24）**：`export-viz <run_dir>` 已实现（`post/viz_export.py`，默认写 `<run_dir>/viz_export.json`，solver-native 单位 StandardNMM，字段含等效应力/位移幅值/温度与 Top-N 峰值）；UI 结果页新增 3D 视图（`ResultViewer3D.tsx`，three.js：旋转/缩放/平移、字段切换、色标、峰值红球、重置视角）。真机验证：验收 run `r01` 导出 1410 点 / 2816 三角面、等效应力 0.0168–93.057 MPa、位移 0–0.26024 mm，与 `results.json` 指标一致；证据 `G:/AI/04_tests/v132_ui_acceptance_20261224/`（`viz_export.json`、`ui_3d_viewer_*.png`、`pytest_full_after_v133.log`）。离线：pytest 3654 passed / 1 skipped（+7 新增），UI vitest 30 passed，Rust 9 passed。
- **阶段 C（verified，2026-12-24）**：图形界面完整主流程。
  - **装配模式**：新建 Study 装配模式（逐件 A/B/C/D → UI 生成 `assembly.yaml`/`gate1_decisions.yaml` → `start-case --assembly`）；模型/盘点页展示装配子零件与 `body_roles`。真机验证：`ui_asm_acpt_20261224`（plate/block 两件 skip → inventory 36 面，`body_roles={"0":"plate","1":"block"}`）；`ui_asm_bcd_20261224`（plate=B conservative / block=C fine / box=D custom+request，三件 `optimized=true`，`body_roles={"0":"plate","1":"block","2":"box"}`）；证据 `G:/AI/04_tests/v133_ui_assembly_20261224/`。
  - **Study 归档/删除**：`archive_study` 移入 `<study_root>/_archive/<study_id>-<ts>`、`delete_study` 仅限 study_root 下有效 study（真机归档验证 + Rust 单测守卫）；恢复演练见阶段 D。
  - 3D 结果查看器见 §2.1 v1.3.3 条目（同属阶段 C 主流程最后一环）。
- **阶段 D（verified，UI v0.2.0，2026-12-24）**：打包、安装、升级与恢复演练；跨版本数据兼容与离线模式。
  - NSIS 安装包构建（`npm run tauri build -- --bundles nsis`，0.1.0/0.2.0 两个安装包）；安装包仅含 UI 壳（Rust + 内嵌前端，约 1.7 MB），内核/Python 运行时外置；
  - 安装到沙箱 → 0.1.0→0.2.0 覆盖升级（`VersionInfo` 0.1.0→0.2.0、`settings.json` SHA 不变）→ 已安装版启动列出 study；
  - 恢复演练：`_archive` 归档目录移回可被列表识别；损坏 `settings.json` 启动回退默认设置并正常工作（还原备份校验 SHA）；跨版本数据 schema_version 1.0 未变；
  - 边界：未签名（SmartScreen 可能提示）、仅 NSIS x64；静默安装会自动拉起应用；详细步骤与证据见 UI 仓库 `docs/PACKAGING.md` 与 `G:/AI/04_tests/v133_ui_packaging_20261224/`。
- **阶段 D 后续（v0.3.4–v0.4.4 已完成并发布）**：v0.3.4 评审 P0/P1 安全与单一状态源修复；v0.3.5 任务跨页重连、设置校验与文件读取保护；v0.3.6 软件改名「许愿池」+ P2 清理；v0.4.0 两栏工作区、模态/结果页重排、去界面版本号、真实 doctor 状态与统一 Overlay/Toast/骨架样式；v0.4.1 架构治理阶段 1–2（任务缓冲/日志批处理/设置可移植、`--json-out`、`{prompt_file}`、Schema 类型生成与结构拆分，证据 `G:/AI/04_tests/v041_ui_release_20261226/`）；v0.4.2 中文/容错英文分析链解析、物性/分力布局防重叠与全界面文案白话化（证据 `G:/AI/04_tests/v042_ui_release_20261226/`）；v0.4.3 材质牌号联想与选中自动填物性（核心材质库 46 牌号并同步 Engineering Data，证据 `G:/AI/04_tests/v043_ui_release_20261226/`）；v0.4.4 分析链链式点选（证据 `G:/AI/04_tests/v044_ui_release_20261226/`）。

**约束**：每个小版本至少推进一个可验证块并在本文件登记状态；未完成的 UI 能力不得在 README/SKILL/VERIFIED_MATRIX 宣称已支持。

### 2.2 共享模型组扩展（`shared_model`）

- 同类型多载荷工况/多边界条件共享模型（需先设计 case 契约、分析块命名与结果汇总去重规则）。
- 复杂动态分析加入共享组：`random_vibration`、`response_spectrum_srs`、`harmonic_response`、`transient_structural`、`fatigue`、`topology_optimization`（各自模板/链接语义需 v252 探针确认，先按 `ADDING_CHAIN.md` 接入）。
- 共享组结果汇总增强：每分析块独立 review/adoption、与 `study` 索引联动、分组指标与报告输出。
- 共享模型组与结果耦合链混合的图编排（当前保持“线性结果传递链”与“并列共享组”分离，不做隐式混合）。

### 2.3 新分析链扩展

- 热应力相关（当前 `planned`，下一批优先候选）：
  - `transient_thermal → static_structural`
  - `transient_thermal → transient_structural`
  - `steady_thermal → static_structural → modal`
  需先确定瞬态温度场传递机制（逐时间步初温/热载荷映射）、v252 探针与线性/非线性范围，再按 `ADDING_CHAIN.md` 实现与真机验证。
- 其它待核实链：动态结果上游（`harmonic`/`transient`/`SRS`/`random_vibration`）→ `fatigue`（先核实 v252 疲劳工具支持范围）；温度预应力下游动力学链（需探针确认）。
- 任何新链按 `docs/ADDING_CHAIN.md` 接入；离线测试 + v252 真机证据齐全后才能从 `implemented_unverified`/`planned` 升为 `supported`。

### 2.4 工程能力与质量加固（随版本穿插）

- `case.mesh.use_adaptive_sizing=true` 的真实求解支持（目前 `run_case` 显式拒绝；需先解决求解模板对自适应与显式 `ElementSize` 的回读/互斥语义，并补真机证据）或继续维持显式拒绝并在文档中记录。
- 更细粒度的结果验证/回读覆盖：时间表字段、边界对象、载荷幅值（当前已覆盖面归属与时间表持久化；后续可扩展幅值/单位回读与失败路径）。
- 更多 benchmark/template 与 release_check 流程（新增链按 `ADDING_CHAIN.md` 同步 benchmarks 与矩阵）。
- 视用户需要，评估 `release_check` 矩阵并行化/分片与更丰富的失败诊断，但仍保持单机 `SolverLease` 安全边界。

### 2.5 架构与可维护性治理方案（2026-12-26 架构评估；阶段 1/2 离线完成，阶段 3 离线试点 + WP9 v252 真机烟测完成，M-10/M-16/PSD 待真机）

**输入与核对**：基于 2026-12-26 的架构审查（Core v1.3.7 约 72,549 LOC Python；UI v0.4.0 约 16,594 LOC）并对照当前仓库复核。已确认 §1/§2.1 中标注已完成/已验证的交付项均存在，无“标为完成但代码缺失”的遗漏；§2.2–§2.4 为明确未实施的后续产品路线，保持 `planned`，不属于本轮遗漏。审查原文中的 3 处需纠正：① 当前 `docs/` 文件名正常（`阶段A_方案设计.md`、`阶段B_环境实测报告.md`），审查方看到的乱码是解压编码问题，不重命名仓库文件；② `read_json_file` 实际被 `StudyWorkspace.tsx`/`ResultsStep.tsx` 使用，不得按“未使用”删除；③ `workbench_batch.py` 仅在 `input_prepared=False` 分支于 `SolverLease` 前创建目录，`pipeline` 正常传 `input_prepared=True`，M-10 需按独立调用方评估而非简单移动。

治理原则：一次只动一个维度；不改物理求解语义；不弱化 fail-closed 门禁、SHA-256 证据、`SolverLease`、回读与 manifest 校验；新契约保留旧兼容路径；所有阶段以全量离线测试 +（涉及求解侧时）v252 真机回归为验收。**阶段 1/2 与阶段 3 离线试点已完成并发布（Core v1.3.8 / UI v0.4.1，2026-12-26，已提交并推送，见下方结果段）；阶段 3 的 WP9 单模块 v252 真机烟测与 M-10 修复后真机复测已通过；M-16/PSD 探针与其它模板推广仍待 v252 窗口，未完成前不得在 SKILL/VERIFIED_MATRIX 宣称 supported。**

**阶段 1 — 低风险止血与机械去重（已完成离线验证，2026-12-26；Core v1.3.8 / UI v0.4.1）**

1. **Core helper 收口**：新增公共 IronPython 模板/辅助模块（如 `src/cae_auto/ansys/_iron_helpers.py`、`planning/_common.py` 或更底层 `utils`），收口重复的 `_iron_number`（10 份）、`_is_finite_number`（grep 16 份，ansys/planning 为主）、`_render_template`（5）、`_is_int`（5）、`_iron_string`、`_python_literal`、`_history_lists`、`_check_int_ids`、`_check_face_ids`，以及 planning 的 `_material_label`（7）、`_face_owner_indices`（7）、`_unsupported_fields`（6）、`_load_summary`（6）、`_default_result_prefix`（3）、`_face_owner`（3）、`_assert_faces_on_active_bodies`（3）；保留旧私有符号别名以兼容测试 monkeypatch/直接导入。
2. **UI `tasks.rs` 流式缓冲加固**：运行期给 stdout/stderr 缓冲设上限（保留尾部与截断标记，确保 `parse_payload` 仍可解析最终 JSON）；日志事件从逐行 `emit` 改为按时间/行数批量化（如 50–100ms/50 行），保留环形日志与结果 LRU；补纯函数/单测。
3. **设置默认路径可移植**：`settings.rs` 保留 `G:\AI` legacy 路径仅在现有目录存在且未配置时作为优先 fallback，否则回退 `%LOCALAPPDATA%\ANSYS-SKILL\{studies,cases}`；不改变现有用户已保存 `settings.json`；默认 agent 模板为空并在设置页提示。
4. **清理与复核**：仅删除确认无调用的死代码（不删 `read_json_file`）；`docs/` 不做乱码重命名，打包统一 UTF-8；保留 `parse_payload` 兼容 fallback；不纳入 M-10/M-16/PSD 物理时序改动。

验收：Core `pytest tests/unit -q` 全绿（基线 `4008 passed, 1 skipped, 2 warnings`）并新增 helper 等价/旧符号兼容测试；UI `npx tsc --noEmit`、`npx vitest run`（基线 71 passed）、`cargo test`（基线 23 passed）全绿并新增缓冲上限/批处理测试。

**阶段 1 实施与验收结果（2026-12-26，已发布并推送）**：
- Core v1.3.8：新增 `src/cae_auto/_utils.py`、`src/cae_auto/ansys/_iron_helpers.py`、`src/cae_auto/planning/_common.py` 与 `tests/unit/test_shared_helpers.py`；收口 ansys 19 个模块、planning 19 个 resolver 的重复 helper，保留旧私有符号别名/薄包装、错误文案/异常类型/边界/求值顺序与模板长字符串不变。全量 `tests/unit -q` → **4037 passed, 1 skipped, 2 warnings**（阶段 1 新增 19 条 helper 测试；并行会话另新增 10 条 `--json-out` 测试）；`compileall -q src tests/unit` 通过。
- UI v0.4.1：`tasks.rs` stdout 4 MiB / stderr 1 MiB 有界尾部缓冲（截断标记、UTF-8 对齐、`parse_payload` 可解析；运行期已截断时结果展示保留真正末尾与原始总字节说明）+ 64 行/80 ms `log_batch` 批量 IPC + EOF/退出前 flush；`useTask` 兼容旧 `log` 事件并把非当前任务事件缓冲按 4000 行精确裁剪（回放仅截断一次、容忍 null entry）；`settings.rs` legacy 优先 + 可移植回退并自动创建目录、Agent 模板按可执行文件存在性判定。`npx tsc --noEmit` 通过、`npx vitest run` **79 passed**、`cargo test` **39 passed**；NSIS `许愿池_0.4.1_x64-setup.exe`（1,832,865 B，SHA-256 `16a7985e36a0abc13022329740a2ce57a1b97fe96c6a3f91849d22006dcc52a7`）已 `/S` 覆盖安装（DisplayVersion 0.4.1、exe 5,217,792 B、settings 哈希保持）并启动响应检查，证据 `G:/AI/04_tests/v041_ui_stage1_20261226/`。
- 未做：本阶段不涉及物理语义/模板变更，未重跑 v252 真机；M-10/M-16/PSD 保持阶段 3 待核实，未混入本阶段（后续阶段 3 已完成 M-10 修复与 WP9/M-10 真机烟测）。

**阶段 2 — 跨仓契约与 UI 结构拆分（已完成，2026-12-26；已发布并推送，未重跑全量真机矩阵）**

1. **CLI 输出契约**：Core CLI 增加可选 `--json-out <path>`（或等价文件输出），保留 stdout JSON 兼容；UI 优先读输出文件，旧 `parse_payload` fallback 仅在旧 Core 保留；补畸形/大输出/日志混入测试。
2. **Schema 单一来源**：Core 从 Pydantic 契约/响应导出轻量 JSON Schema（`plan/chains/run/export-viz`），UI 生成/维护对应 TS 类型，逐步替换 `types.ts` 的 `any` 和手写链区块映射。
3. **UI 结构拆分**：`studies.rs` 按 `study_paths.rs`/`study_io.rs`/`assembly_inputs.rs` 拆分；`App.css` 拆 `styles/{tokens,layout,components,pages}`；`StudyList.tsx`、`CaseStep.tsx`、`ResultsStep.tsx` 拆容器与分区组件；Agent 长 prompt 增加 `{prompt_file}`/stdin 通道，规避 Windows `cmd.exe` 8191 字符/引号/延迟展开边界。
4. **不做过度重写**：`parse_payload` 倒序扫描暂保留兼容，不将其当作当前 P0；UI v0.4.0 已有行为保持。

验收：`plan`/`run-case`/`export-viz` 在旧/新参数下输出契约一致；Core 全量回归、UI tsc/vitest/cargo test 全绿；拆分前后关键页面/报告输出对比无回归。

**阶段 2 实施与验收结果（2026-12-26，已发布并推送；含 WP9/M-10 v252 真机烟测）**：
- CLI `--json-out`：Core 全子命令支持（含嵌套 `material-library` 与 `mesh-*`）；stdout 不变 + 同目录临时文件/`fsync`/`os.replace` 原子写盘；拒绝/失败路径写合法 JSON，非 JSON 输出写 `{"status":"unparsed","raw":...}`（raw 64 KiB 上限）；写盘失败仅 stderr 警告且清理临时文件、不改变退出码；`tests/unit/test_cli_json_out.py`（10 条）。UI `run_capture`/`spawn_task` 依据 Core `cli.py` 是否声明 `--json-out` 追加临时路径，优先读取落盘 JSON，旧 Core/文件异常回退 `parse_payload` stdout 解析并清理临时文件。
- Schema → TS：`scripts/export_schemas.py` 导出 `schemas/{case_spec,chains_response,plan_result,run_result}.schema.json`（`--check` 校验最新），`tests/unit/test_schema_export.py`（7 条）；UI `scripts/generate-types.mjs` 生成 `src/types/generated.ts`，`types.ts` 保留手写兼容层并将 `ChainEntry`/`ChainsResponse` 切换为生成类型、补齐 `PlanPayload` 字段；`src/types/generated.test.ts` 校验生成同步与链区块映射（`SECTION_LABELS`/`BASIC_SECTIONS` ↔ Core `x-required-inputs`）。
- Agent `{prompt_file}`：`build_agent_command_ex` 把原始 prompt 以 UTF-8 写入每个任务独立临时文件并传路径；成功退出清理，失败/取消/超时保留并在任务日志记录路径；`{prompt}` 与无占位符旧行为、`.cmd` `%` 转义、尾部反斜杠双写、超长 prompt 测试通过；设置页提示同步。
- UI 结构拆分：`studies.rs` → `study_paths.rs`/`study_io.rs`/`assembly_inputs.rs` + `studies.rs` 兼容 re-export；`App.css` → `styles/{tokens,layout,components,overlays,responsive}.css` 与 `styles/pages/{plan,chains,mesh,run,results}.css`（按原顺序 `@import`，拆分拼接内容 SHA-256 与原文件一致、构建产物 CSS hash 不变）；`StudyList.tsx` → `StudyFilters.tsx`+`StudyRowMenu.tsx`+`NewStudyModal.tsx`（装配子零件编辑区 → `AssemblyPartsEditor.tsx`）；`CaseStep.tsx` → `AccordionSection`+`MaterialsSection`+`LoadsSupportsSection`；`ResultsStep.tsx` → `ResultConclusionBar`+`MetricsTable`+`ReviewChecklist`+`AdoptionPanel`+`lib/resultsView.ts`。
- 验收：Core `pytest tests/unit -q` → **4056 passed, 1 skipped, 2 warnings**；`compileall -q src tests/unit` 通过；`export_schemas.py --check` 最新；UI `npx tsc --noEmit` 通过、`npx vitest run` **82 passed**、`cargo test` **44 passed**（无编译警告）、`npm run build` 通过。阶段 2 未升版本号/未打包安装；同批另完成 WP9/M-10 的 v252 真机烟测（见阶段 3 结果）。

**阶段 3 — 核心模板与路由深度重构（离线试点完成，2026-12-26；真机回归待 v252 窗口）**

1. **IronPython 模板试点**：先选 1–2 个中等模块（如 `harmonic_response.py`、`fatigue_static.py`）把巨型模板抽为 `.py.tmpl` + 共享 snippet（state_checks/io_json/logging/units/materials）；硬门槛是渲染结果与原模板字节级/语义级等价 + IronPython 2.7 编译通过 + v252 `release_check` 真机回归；验证后逐模块推广，`shared_model.py` 放最后。
2. **Route Handler Registry**：在 `pipeline.py` 引入轻量 handler 协议（resolve/prepare/validate_evidence/summarize），逐步迁出 `run_case`/`preview_case`/`_summarize_metrics` 的巨型分支；每迁一条路由保留原回归与真机证据，禁止与物理语义修改同批。
3. **M-10/M-16/PSD 核实**：M-10 按 `input_prepared` 调用方边界评估目录创建/租约顺序；M-16 `body.Volume` 回读/单位与 PSD Direction 写入顺序以 v252 探针/真机结果为准，再决定改代码或文档。

验收：每步渲染脚本对比（文本/AST）+ IronPython 编译；Core 全量测试全绿；涉及求解侧改动必须跑 v252 `doctor`、`precheck_gate`、对应 `release_check` 流程并在 `docs/VERIFIED_MATRIX.md` 登记证据；未通过前回退该步，不带入版本。

**阶段 3 结果（2026-12-26，已发布并推送；WP9 与 M-10 已通过 v252 真机烟测，M-16/PSD 未跑真机）**：
- IronPython 模板抽离试点：新增 `src/cae_auto/ansys/templates/template_engine.py` 与 `snippets/{clean,kind_of,prefer_engineering_data_material}.py.tmpl`；`harmonic_response.py` 的 setup/readback 模板改为占位符展开；`tests/unit/test_ironpython_snapshots.py` 固定 5 个代表性渲染输出的 SHA-256（字节级一致）并通过 `ipy.exe` IronPython 2.7 编译检查（2 passed）；仅试点单模块，未推广至其它模板。
- **WP9 真机烟测（2026-12-26 通过）**：独立 `harmonic_response`（MSUP）探针 case（`rv_case` 模型/inventory）`plan` → `next_action=run_once`；`run-case --run-id hr_wp9_01` → `succeeded`、`manifest_verified=true`、`transport_ok=true`、modal/harmonic 均 `Solved`；指标 max total deformation 9.541953591e-4 m、max equivalent stress 3.645874378e8 Pa。轻量证据 `G:/AI/04_tests/v252_wp9_harmonic_20261226/`（`SUMMARY.md`、`run_result.json`、`sha256sum.txt`），完整 run 在 `G:/AI_results/ANSYS-SKILL/probes/harmonic_probe_20261226/runs/harmonic_probe_20261226/hr_wp9_01/`；已在 `docs/VERIFIED_MATRIX.md` 登记。M-10 修复后以 `hr_wp9_02` 及最终代码 `hr_wp9_03` 复测同样 `succeeded` 且指标一致（`run_result_after_m10_fix.json`、`run_result_final.json`）。未跑 `release_check` 全流程矩阵（`static_modal_harmonic` flow 属 `prestressed_modal_harmonic.py`，不覆盖本试点模块），未推广其它模板。
- Route Registry 影子阶段：新增 `src/cae_auto/route_registry.py`（`RouteHandler` 协议、`LegacyRouteAdapter`、20 条路由元数据、`StaticLoadsHandler` 包装）；**未替换** `classify_case`/`_prepare_route`/`_summarize_metrics` 控制流；`tests/unit/test_route_registry.py`（5 条：AST 分支覆盖、目标可解析、`static_loads` prepare/summarize/evidence 与旧路径等价）。
- M-10 / M-16 / PSD Direction：M-10 已完成离线探针并修复（standalone 租约/启动失败清理 scaffold，`input_prepared=True` 不变；新增 `tests/unit/test_workbench_batch_lease_cleanup.py` 5 条；修复后 v252 真机 `hr_wp9_02` 复测 succeeded 且指标一致；证据 `G:/AI/04_tests/v252_wp10_probes_20261226/` 与 `docs/V252_PENDING_PROBES.md` §1）。M-16 `body.Volume` 单位 / EDA 单位与 PSD Direction 写入顺序未改物理代码，探针步骤/判定模板见 `docs/V252_PENDING_PROBES.md`，待 v252 窗口执行后再决定是否改代码。

## 3. 非目标（当前不做）

- v1.3.1 已发布范围不含 GUI/TUI；UI 按 §2.1 阶段 B–D 推进，不能把“已有命令行结构化输出”说成“已有独立界面”。
- 不把 `static_structural → modal → transient_structural → topology_optimization` 作为合法链（用户举例，已从目录删除；拓扑优化不作为瞬态后续）。
- 不在未做 v252 探针/真机验证前把 `planned`/`implemented_unverified` 链、共享组扩展或 UI 能力宣称为 `supported`。
- 不跳过链门、resolver、显式默认材料确认、网格门或回读校验来“简化” UI 路径。

## 4. 更新约定

- 每次版本发布后更新本文件：已交付项移入/标注完成，新增计划写明状态（planned / in_progress / verified）、目标版本与验收方式。
- ROADMAP 不替代 `docs/VERIFIED_MATRIX.md` 与 `CHANGELOG.md`：未在矩阵登记真机证据的条目不得标 `supported`。
- UI 阶段 B 的方向、技术路线与细节已于 2026-12-24 与用户 grill 确认并写入 §2.1（ADR 0003）；后续变更先确认再改本文件。
