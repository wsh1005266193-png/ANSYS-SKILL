# ANSYS-SKILL ROADMAP

> 长期任务与路线图；未完成项不得在 SKILL/VERIFIED_MATRIX 中宣称已通过。
> 状态快照：2026-12-24（v1.3.1 已发布；全流程独立仿真 UI 阶段 B 首版已在 `ANSYS-SKILL-UI` 实现并通过 v252 真机验收；v1.3.3 3D 查看器与内核 `export-viz` 已实现并通过真机 RST 验证；阶段 C（装配 A/B/C/D、归档/删除）与阶段 D（NSIS 打包/安装/升级/恢复演练，UI v0.2.0）已完成；均未推送/未发布）。从 v1.3.1 起每个小版本推进一小块；每个小版本推进可验证的一块并在此登记。

## 0. 当前发布状态（v1.3.1，2026-12-24）

- **ANSYS-SKILL**：`main` 已推送，commit `a4e73a0`，tag `v1.3.1` 已推送；版本号统一为 `1.3.1`。
- **父仓库 MAVIS**：commit `9b9bc41`（子模块指针 `a4e73a0` + README）已推送 `main`。
- **交付内容**：显式 `analysis_chain` 链选择门与 `cae-auto chains`；单分析 `transient_thermal`；5 条新结果传递链（`steady_thermal→transient_thermal`、`static_structural→transient_structural` 快捷、`static_structural→modal→response_spectrum_srs`、`static_structural→modal→harmonic_response`、`static_structural→modal→transient_structural`）；`shared_model` 共享模型组执行器；热应力 3 条链保留目录/`planned` 状态；链目录/审计/legacy 兼容；文档/模板/基准/门禁更新。
- **质量尾补**：7 份 v1.3.1 模板、11 个 benchmark、`scripts/release_check.py` 11 个新 flows、`scripts/precheck_gate.py` 22 checks；`shared_model` 边界对象全量回读（gravity/force/pressure/temperature/heat flow/internal heat generation/convection/insulated 面归属）；瞬态热/稳态→瞬态/shared_model 时间表 update 后回读；`run_case` 级 mock 正反例。
- **验证基线**：`pytest tests/unit -q` → `3647 passed, 1 skipped, 2 warnings`；`precheck_gate.py` → `passed`（preflight 22 checks）；`doctor` → `14/14 ok`；v252 真机 `release_check` 新流程 `11/11 passed`（`G:/AI/04_tests/v131_release_20261224/release_matrix/verified_matrix_2026-12-24_030030.md`），旧流程 `9/9 passed`（`G:/AI/04_tests/v131_release_existing_20261224/release_matrix/verified_matrix_2026-12-24_031933.md`）。
- **已知边界（未实现/当前拒绝）**：热应力 3 条链仅登记 `planned`；`shared_model` 暂不支持同类型多工况和复杂动态分析；`run_case` 的 `case.mesh.use_adaptive_sizing=true` 当前显式拒绝（求解模板统一要求回读 `UseAdaptiveSizing=False`）。

## 1. v1.3.1 交付范围（已完成，v252 真机验证通过）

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

### 2.1 全流程独立仿真 UI（优先长期目标；阶段 B 首版已验证，v1.3.3 待实施）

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

## 3. 非目标（当前不做）

- v1.3.1 已发布范围不含 GUI/TUI；UI 按 §2.1 阶段 B–D 推进，不能把“已有命令行结构化输出”说成“已有独立界面”。
- 不把 `static_structural → modal → transient_structural → topology_optimization` 作为合法链（用户举例，已从目录删除；拓扑优化不作为瞬态后续）。
- 不在未做 v252 探针/真机验证前把 `planned`/`implemented_unverified` 链、共享组扩展或 UI 能力宣称为 `supported`。
- 不跳过链门、resolver、显式默认材料确认、网格门或回读校验来“简化” UI 路径。

## 4. 更新约定

- 每次版本发布后更新本文件：已交付项移入/标注完成，新增计划写明状态（planned / in_progress / verified）、目标版本与验收方式。
- ROADMAP 不替代 `docs/VERIFIED_MATRIX.md` 与 `CHANGELOG.md`：未在矩阵登记真机证据的条目不得标 `supported`。
- UI 阶段 B 的方向、技术路线与细节已于 2026-12-24 与用户 grill 确认并写入 §2.1（ADR 0003）；后续变更先确认再改本文件。
