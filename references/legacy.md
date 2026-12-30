# 历史 SKILL 原文归档（默认不加载）

> 本文件保留改造前的 SKILL.md 全文，仅用于旧命令/旧链接可查；当前入口与硬边界以 `SKILL.md` 和 `references/` 下分层文档为准。

---
name: ansys-automation
description: Windows 本机 ANSYS 2025 R2（v252）自动仿真技能。包含统一 run_case CLI（静力多载荷/多材料、稳态热含 k/cp、随机振动 PSD、SRS 响应谱、单向热-结构耦合、简化梁螺栓连接（静态，自动找孔/默认304不锈钢可改）；v0.7.0 新增 harmonic_response 谐响应、transient_structural 瞬态结构、static_fatigue 疲劳、static_topology_optimization 拓扑优化、thermal_static_chain 稳态热→静力链）、v0.7.0 声明式多任务块链 workflow（9 条已验证链：static→modal、static→modal→random_vibration、modal→random_vibration、modal→SRS、modal→harmonic、modal→transient、steady_thermal→static、static→fatigue、static→topology）、独立网格划分命令 mesh-structural 与 mesh-thermal（仅 Mechanical 固体导热；--all-levels 单会话三档；不做 Fluent 流体网格）、真实 Workbench/Mechanical 适配、RunManifest 证据、输入契约与离线 plan 预检，以及阶段 B 的环境/许可探测和冒烟基线。用于请求涉及 ANSYS/Mechanical/Workbench 自动化、网格划分、仿真基准、输入校验或输入模板的任务；热-结构下游动力学链（热应力链保留 planned）、疲劳的 harmonic/transient/RV 上游、拓扑非 static 准则与 Design Validation 下游链、螺栓预紧/多材料动态链螺栓与 Fluent 流体网格未接入（单材料静力简化梁螺栓见 docs/BOLT_CONNECTIONS.md）；v0.13.0 预应力随机振动链多材料+多体+梁螺栓（`static_structural → modal → random_vibration` 链支持 ≥2 材料逐 body 赋材、多活动体、简化梁螺栓与材质库 grade-only；RV 等效应力改用 v252 `AddEquivalentStressPSD()` API）；v0.12.0 多材料静态+螺栓（static_multimaterial 支持 gravity / 任意多个 force / 多个 pressure / 简化梁螺栓（按 body:<role> 参考/移动零件），多材料逐 body 赋材 MatML 导入 + 螺栓材料导入/接触抑制/梁连接；新增 bolt-candidates CLI 从盘点同轴圆柱孔对生成候选螺栓建议）；v0.11.0 材质牌号库（config/material_library.yaml：materials[].properties 省略时按 grade/别名从库解析物性，显式 properties 优先且保持未应用字段拒绝语义；内置 46 个常用金属牌号（5052-H34、6061-T651 与知识库扩充的 44 个牌号，含别名），覆盖 static_loads/多材料/随机振动/谐响应/瞬态/SRS/稳态热/热-结构链/workflow grade-only 解析）；v0.10.0 门 1 装配模式（assembly.yaml + gate1_decisions.yaml：对每个单实体子零件分别提问四选一 A 不优化 / B 优化·保守 / C 优化·精细 / D 自定义，逐件独立优化后 compound 装配、不布尔融合，盘点后用体积+面数+顶点数指纹把 body 绑定回 role，骨架 case 预填 body:<role> selection_rules；单模型 start-case 兼容保留）；两个决策门（门 1 模型级、门 2 case 级 mesh.decision=ask|default|explicit|convergence，ask 时 plan 退出码 3 且 run-case 拒绝，explicit 网格设置与 quality_gates 由 run-case 执行，收敛研究经 mesh-convergence，study-status 查过期、run-case --study 登记运行；v0.9.0 的 geometry_optimization 块与 prepare-case 已移除；见 docs/GEOMETRY_OPTIMIZATION.md 与 docs/MESHING.md）。几何前处理见子技能 sim-geom-opt（subskills/sim-geom-opt/SKILL.md）；Fluent 可视化见子技能 ansys-fluent-visualization。
disable-model-invocation: true
---

# ANSYS Automation（2026-12-22 更新）

当前发布版本：`1.3.10`（2026-12-31 B-00~B-08 可信状态/能力快照/研究绑定/工程检查/文档治理，Workbench 批处理直启 AnsysFW 隐藏控制台；历史 v1.3.9：2026-12-26 材质牌号库扩充：按机械工程知识库《02_工程材料.md》新增 44 个常用金属牌号（碳钢/合金钢/不锈钢/铸铁/铝合金各状态/铜合金/钛镁锌合金，含别名），共 46 个牌号并同步 Engineering Data XML，供 UI 牌号联想自动带出物性；历史 v1.3.8：架构治理阶段 1–3：Core helper 收口（`_utils`/`ansys/_iron_helpers`/`planning/_common`，保留旧私有符号/薄包装）、全子命令 `--json-out` 原子写盘、JSON Schema 导出与 Route Registry 影子、`harmonic_response` 模板片段抽离试点（v252 真机烟测通过）、M-10 standalone 租约失败 scaffold 清理；既有错误文案、异常类型、边界行为与模板/物理语义不变；历史 v1.3.7 评审剩余 P2 分模块清理：网格/后处理/装配工程数据/收敛复核边界加固与子技能 v0.1.5；历史 v1.3.6 网格 P1-5/P1-6 共用层重构：Mechanical 脚本 helper/控制/指标/阈值单一来源；structural 与 thermal-solid 的 contract/planner/runner 抽取共用核心并移除 `controls_section` 漂移；历史 v1.3.5：暂存命名冲突、SolverLease 原子发布、Workbench 跨平台进程树终止、材质库同步失败回滚；历史 v1.3.4 评审 P0/P1 整改：回读校验门、element-size/plan 预检一致、run 暂存失败清理与 evidence 哈希失败回写、study 并发锁、装配环境隔离/配置快照、Engineering Data XML 校验、网格/后处理/收敛复核 fail-closed 与子技能深孔/圆角约束；历史：v1.3.3 `export-viz` 离线 RST→3D 导出；v1.3.1 显式 `analysis_chain` 链选择门、`chains` 目录/可行性、单分析 `transient_thermal`、5 条新结果传递链、`shared_model` 共享模型组、链审计与 `docs/WORKFLOW_CHAINS.md` §8/`docs/ROADMAP.md`；真机证据见 `docs/VERIFIED_MATRIX.md`。历史 v1.3.0：v1.2.0 评审整改 Batch 1–3 + Batch 5 离线代码 + Batch 4 真机验证；Batch 4 真机已通过：热静力链、N1 探针、DZ097 T1/T2、release_check 9/9，见 `docs/VERIFIED_MATRIX.md`）（网格子模块批次 2：方法控制 method/methods、自动加密建议/规则选面 auto_refine/face_selectors、balanced 门禁与 L4 单调性、MeshOptimization/UseAdaptiveSizing opt-in、重试决策纯函数；批次1：能力基线同 V1.0.0 定版：门 1 装配模式逐件优化/装配 + 统一材质牌号库与 Engineering Data + 多材料静态+重力/多力/压力+简化梁螺栓 + **预应力 RV 链多材料/多体/梁螺栓** + `StandardNMM` 单位制同步 + 门 2 网格决策与 `mesh-convergence` 收敛研究；单模型 `start-case` 与两个决策门保持兼容；定版真机验收见 `CHANGELOG.md` `[1.0.0]`；见 `VERSION` / `docs/GEOMETRY_OPTIMIZATION.md` / `docs/MESHING.md` / `docs/BOLT_CONNECTIONS.md` / `docs/AUDIT_REMEDIATION_2026-12-19.md`）。

## 当前定位与真实边界

本仓库是 Windows 本机 ANSYS 自动仿真的**唯一技能源码仓库**。当前已从阶段 B 环境基线扩展到「真实 Workbench/Mechanical 自动仿真流水线」，但仍是受控范围，不得把下面未列出的能力或基准结果宣传为任意用户模型最终结果。

已实测可调用：

| `run_case` 路由/入口 | 当前验证范围 |
|---|---|
| `inventory` | STEP 导入后真实盘点 body/face ID、面积、质心、体积、质量、当前单位；v0.5.0 起输出新增 `model_sha256`（模型文件 SHA-256），供网格模块校验盘点是否为当前模型 |
| `suggest-selections <case.yaml> [--inventory PATH]`（Batch 2，只读） | 离线读盘点 + 工况的 `analysis_chain` / 已有 `selection_rules`：输出面功能分组（外表面 / 连接孔 / 搭接面 / 细碎面；旧盘点缺 `surface_type` 时降级并标 `degraded`）与**预选建议**（候选 `selection_rules`，带建议用途、置信度 high / medium / low 与理由；`suggested_name` 已避开已有选择器重名）。只读、**不写 `case.yaml`**，由用户确认后再建面组；`--json-out` 同其它子命令 |
| `preview-selections <case.yaml> --run-id ID [--study DIR] [--inventory PATH]`（Batch 2，真机） | 真实 Mechanical 里给已绑定面（固定约束=蓝、载荷=红、激励/热源=橙）与**预选建议**候选（绿）上色并导出 PNG：`<study>/04_preview/<run-id>/selection_preview.png` + `preview_result.json`（含 `legend`）；重型临时工程放 `run_root` 下、出图后清理。说明：v252 脚本接口无「逐组自定义颜色」API，实现为逐个命名选择激活高亮导出 + 图像差分按图例色合成；视角里被遮挡的面不会着色，并在 `notes` 里注明 |
| `open-selection-review <case.yaml> --review-id ID [--study DIR] [--inventory PATH] [--no-launch]`（Batch 3，真机） | 生成带 NamedSelection（`PV_<规则名>`，每个被绑定的面选择器一个：固定约束 / 载荷 / 热源 / 对流面 / 谐响应与瞬态激励 / 拓扑设计域与排除区）的 Workbench 复核工程到 `<run_root>/reviews/<study_id>/<review_id>/`，写 `review_manifest.json` 与 `<study>/04_preview/<review_id>/review_manifest.json`，默认拉起 `RunWB2.exe -F` 打开 Workbench 项目页（`--no-launch` 只准备工程）。同一 study 已有打开的 review（工程被 GUI 锁住）时拒绝并提示先关闭；`--json-out` 同其它子命令 |
| `sync-selections-from-project <case.yaml> --review-id ID [--study DIR] [--inventory PATH]`（Batch 3，真机） | 只读批处理重开复核工程，读回 NamedSelection 的 `Location.Ids`；与当前 `selection_rules` 对比生成 diff，有变化的选择器写成 `face_ids` 规则并**原子写回** `case.yaml`（写前 `load_case_file` 校验，面编号必须在当前盘点里）；写 `<study>/04_preview/<review_id>/sync_result.json`（changes / summary / 前后 sha256）；成功后清理重型 review 目录。Workbench 还开着时返回「请先保存并关闭 Workbench 窗口」且不损坏工程；强杀残留 `.lock`（`.wbpj` 可写）自动清锁继续；`--review-dir` 可代替 `--review-id` |
| `static_loads` | 单材料显式 E/ν/ρ；1 个 fixed；重力、任意多个 force、pressure；可选 `bolts` 简化梁连接（v0.8.0：`connection=beam`，自动找孔/抑制面绑定，默认 304 不锈钢可改；单材料静力内有效）；无 thermal/dynamic |
| `static_multimaterial` | ≥2 材料 MatML 导入独立赋给 body（每 body 冲突/覆盖校验）；1 个 fixed + gravity / 任意多个 force / pressure（moment 拒绝）；v0.12.0 支持可选 `bolts` 简化梁连接（参考/移动零件均须在材料活动体内；螺栓材料/接触抑制/梁连接与 static_loads 同款）；支持 grade-only 材质库解析 |
| `steady_thermal` | 恰好 1 个热源（体发热或面热流）、1 个 fixed 温度端；无对流时其余面绝热；支持模型默认材料显式 opt-in 或显式 `k/cp` 原地覆盖 |
| `random_vibration` | 单材料、单活动体、单 fixed、正 X/Y/Z 基础 PSD；默认模板 1% 阻尼、6 阶；`damping_ratio` 非空会拒绝 |
| `response_spectrum_srs` | `shock.kind=srs`，正 X/Y/Z、单活动体；默认材料或显式单材料 E/ν/ρ override（k/cp、强度字段不接受）；CQC/SRSS、默认 2% 阻尼；不接时程/冲击 PSD/预应力 |
| `thermal_structural_one_way` | `coupling: thermal_structural_one_way`；单面总热流 → 结构热膨胀；单活动体、固定端同时定温、其余绝热；无机械载荷/重力/对流，默认材料；`allow_model_default_material=True` 必需或显式参数传递 |
| `static_prestressed_modal_random_vibration`（v0.6.0 引入，v0.6.1 验证，v0.13.0 扩多材料/多体/螺栓，`workflow` 链） | `workflow: static_structural → modal → random_vibration`：Static Structural（重力/多 force/pressure + 固定）→ 预应力 Modal（`PreStressEnvironmentModalIC`）→ 基础 PSD 随机振动（`ModalEnvironmentPSDIC`）；**v0.13.0 支持 ≥2 材料（MatML 逐 body 赋材，grade-only 查材质库）、多活动体、简化梁 `bolts`（与静态模板同款接触抑制/AddBeam）**；单材料旧路径保持；固定约束只加在 Static 并作为 PSD BoundaryCondition；模板默认 1% 阻尼、6 阶、PSD 4×→1× 线性度标定；网格显式生效并回读确认。真机基准：`prestressed_rv_case/chain05`（v0.6.1 单材料）+ `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/dz098_prestressed_rv_20261222/runs/dz098_prestressed_rv/r02`（v0.13.0 双材料+20 螺栓，三分析 Solved、readback OK） |
| `plan`（离线） | 不启动求解，列出分析族、所需选择器、缺失规则、缺模型/盘点与阻塞；输出 `mesh_gate`（`declared/decision/pending/options/note/settings`），`mesh.decision=ask` 待决时 `mesh_gate.pending=true` 并以退出码 3 结束 |
| `optimize-geometry`（可选，v0.4.0 引入；v0.9.1 起由门 1 的 `start-case` 调用） | 经本仓库子技能 `subskills/sim-geom-opt` 对 STEP 做结构/稳态热/瞬态热/Icepak 几何前处理；删小圆角/倒角/碎面/小孔/凸台，不划网格、不求解；在子技能独立 venv 子进程运行，不改现有求解路径。v0.9.1 起由 `start-case --decision optimize` 在用户选择"优化"后调用（直接调优化器，无自动保护区）；`optimize-geometry` 单独命令保留，仍可手动使用 |
| `start-case`（v0.10.0，门 1） | 单模型模式：`start-case <model.step> --decision skip\|optimize --study-id <id> [--mode ...] [--config YAML]`（v0.9.1 行为不变）。**装配模式（v0.10.0）**：`start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <id>`——逐件提问四选一（skip/conservative/fine/custom）、逐件独立优化 `parts/<id>/optimized.step`、按清单顺序 compound 装配为 `final.step`（不融合）、盘点后用体积+面数+顶点数指纹映射 `body_roles`，骨架 `case.yaml` 预填 `body:<role>` selection_rules。两种模式都建 `<study-root>/<study-id>/`（`01_geometry`、`02_inventory/observed_inventory.json`、`03_case/case.yaml`、`study.json`）。详见下文"步骤 0"与 `docs/GEOMETRY_OPTIMIZATION.md` |
| `mesh-convergence`（v1.1.0，门 2 选项 D） | 对 `mesh.decision: convergence` 的 case 按 2–5 档全局尺寸逐档 `run_case`、对比公共数值指标的相邻档相对变化（默认 `legacy`），并始终附加 GCI/Richardson 块（`--criterion gci` 时以 `grade=pass` 判定 `converged`），写出 `convergence_result.json` + `convergence_report.md`；level case 继承 convergence 的模板设置并按档缩放 refinements；只做网格变化下指标敏感性检查，不构成物理验收。详见下文"步骤 1"与 `docs/MESHING.md` |
| `plan` 四态（v1.3.0） | 预检 `next_action` 固定优先级 `fix_input`(exit 2) > `confirm_required`(exit 3) > `run_convergence`(exit 0) > `run_once`(exit 0)；`one_shot_supported` 仅 `run_once` 为 true；`required_confirmations`/`recommended_command`/`issues`/`modal_plan` 输出；`run-case` 同源预检拒绝 `ask`/`convergence`/缺材料确认/非法 face |
| `study-confirm-case`（v1.3.0） | 将当前 `03_case/case.yaml` 哈希确认为 study 基线（仅改载荷/网格时无需重盘点）；`study-status` 分产物 diff 与 `draft_state` |
| `review-run` / `record-adoption`（v1.3.0） | `review-run <run_dir>` 写四栏 `review_summary.json/.md`（solver_execution/mesh_quality/numerical_checks/adoption；4× 值只在 linearity_4x）；`record-adoption <run_dir> --decision accepted_for_engineering|accepted_with_limitations|rejected --reason ... [--scope ... --operator ... --linked-convergence ...]` 校验未决 flags，写 `adoption.json`，不改旧证据 |
| `locate-stress-peak <run_dir>`（v1.3.0） | 离线读静力 RST（`locate_top_peak_nodes` nodal/element）定位峰值 node/坐标/对应 inventory body+圆柱面，输出 JSON 与建议 `refinements` YAML（无 RST/reader 输出 `status=unavailable` + results fallback，不崩） |
| `export-viz <run_dir>`（v1.3.3） | 离线读 run 目录的 RST（不启动 ANSYS）导出 3D 可视化契约：剔除 SURF154 等 2D 单元后抽外表面并三角化，输出表面节点坐标/三角面、表面节点场（等效应力/位移幅值/温度，RST solver-native 单位不转 SI）与等效应力 Top-N 峰值节点坐标，写 `<run_dir>/viz_export.json`（默认，`--output` 可改）并 stdout 返回紧凑摘要；`--set-index/--top-n/--rst` 可选；不写原 RST |
| `doctor`（v1.3.0） | 离线环境检查（python/依赖/AWP_ROOT252/RunWB2/run/study/mesh/lock 路径可写/sim-geom-opt/材质库+Engineering XML），JSON 或 `--format markdown`；无 ANSYS 标 `unverified/unavailable`，不启动求解 |
| `study-status`（v0.9.1） | 重算 study 的 final 模型/inventory/case SHA-256，输出 `status`（`ok` 或 `stale`）、`stale_reasons`（`final_model_changed`/`inventory_changed`/`case_changed`）、runs 的 `stale` 标记与 `next_step` |
| `mesh-structural`（v0.5.0；v0.9.1 起定位为网格预览/评估） | Mechanical mesh-only 预览/评估（不求解，独立 mesh spec、不消费 `case.yaml`）：auto/显式尺寸与三档倍率、二次单元、曲率捕获、body/face 局部 sizing、`UseAdaptiveSizing=False` 回读核对、结构专属质量门槛、ANSYS 原生 Warning/Error 统计、mesh_preview、RunManifest；`--all-levels` 单会话三档。基准梁三档 66 s 全过；Cantilever 支架如实 quality_failed。求解阶段的精细网格设置走 `case.mesh` |
| `mesh-thermal`（v0.5.0，仅 `medium: solid`；v0.9.1 起定位为网格预览/评估） | Mechanical mesh-only 预览/评估（Steady-State Thermal 宿主模板，不求解，独立 mesh spec、不消费 `case.yaml`）：一次单元、热专属尺寸/门槛、face/body 局部加密、`UseAdaptiveSizing=False`；`--all-levels` 单会话三档基准全过；`medium: fluid`（Fluent CFD/共轭传热）显式拒绝为预留/当前范围外 |
| v0.7.0 新增单组与组合链 | `harmonic_response`、`transient_structural`、`static_fatigue`、`static_topology_optimization`、`thermal_static_chain` 及其 workflow 包装（共 9 条链）；范围、限制与真机证据见下文“v0.7.0 新增单组与组合链”与 `CHANGELOG.md` `[0.7.0]` |
| v1.3.1 链选择门与新增链 | `analysis_chain`（字符串/`{id}`/自定义 `steps`/`shared_model` 对象）；`cae-auto chains`（`--json`/`--supported-only`/`--check`/`--check-shared`）；新增单分析 `transient_thermal`、结果链 `steady_thermal→transient_thermal`、`static_structural→transient_structural`（MSUP 快捷）、`static_structural→modal→response_spectrum_srs/harmonic_response/transient_structural`；共享模型组 `shared_model`（4 类基础分析任选 ≥2 不同类，共享几何/材料/网格、无结果传递）；热应力 3 条链保留 `planned` 拒绝执行；详见 `docs/WORKFLOW_CHAINS.md` §8 与 `docs/VERIFIED_MATRIX.md` |

**明确未完成/一律拒绝（不静默忽略）**：
- v0.6.0 基线链为 `static_structural → modal → random_vibration`；v0.7.0 扩展到 9 条线性链；v1.3.1 新增 `analysis_chain` 链选择门、`transient_thermal`、`steady_thermal→transient_thermal`、`static→transient` 快捷、预应力模态→SRS/谐响应/瞬态与 `shared_model`（见 `docs/WORKFLOW_CHAINS.md` §8）。热应力 `transient_thermal→static/transient`、`steady_thermal→static→modal` 保留 `planned`；带机械载荷/重力的热-结构下游动力学链、热+PSD、静力+PSD、随机+冲击、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、并行/分支 DAG 等仍未接入；
- 螺栓：简化梁连接已接入 `static_loads`（单材料）与 `static_multimaterial`（多材料，v0.12.0；支持 gravity/多 force/pressure）静态路由（默认 304 不锈钢可改，自动找孔/手工面兜底，抑制两零件间自动接触）；动态链（RV/modal/harmonic/transient 等）中的螺栓、预紧/螺纹接触/摩擦滑移仍未接入；孔对候选可用 `bolt-candidates` 生成建议；
- 多材料热/动态、体发热与热-结构耦合组合、时程冲击/冲击 PSD；
- 疲劳仅接入 static 上游的 StressLife（v0.7.0）；断裂/塑性、疲劳的 harmonic/transient/RV 上游等未接入；
- `requested_metrics` 非空当前所有 route 都拒绝；
- 网格能力不含 Fluent 流体/共轭传热网格（`medium: fluid` 拒绝）；`MeshOptimization/TargetQuality` 已评估但暂缓、不在默认中；网格模块本身不自动识别热源/接触/螺栓孔（螺栓孔识别属于 static_loads 简化梁连接）、不做壳体/梁、不自动求解；v0.9.1 起 case 级 `case.mesh` 已接入 `run-case`（15 个求解模板的网格段统一由 `ansys/mesh_script.py` 生成，质量门槛仅在显式给出 `quality_gates` 时评估），数值收敛研究经 `mesh-convergence`（只对比指标稳定性，不构成物理验收），`mesh-structural`/`mesh-thermal` 仍是独立的预览/评估命令、不消费 `case.yaml`；不提供按几何特征自动选面的新规则，也无面法向字段；
- 真实用户 CAD/边界/材料未提供时没有最终产品结果。

## 步骤 0：门 1 —— 模型级几何前处理决策与 study（v0.10.0；模型/STEP 到位后、边界条件与求解之前；必须先问用户）

> 单模型入口（下文）与 v0.9.1 完全一致；**多零件装配请直接用本节末尾的"装配模式（v0.10.0）"**。

v0.9.1 把几何前处理决策门前移到**模型级**（门 1），由 `start-case` 建立 study 目录并冻结最终模型、盘点与骨架 case；边界条件补全后还有 **case 级网格决策门（门 2，`case.mesh`）**，见下一步骤。

```text
模型 STEP
  → 门 1（模型级，强制先问用户）：A 不优化 / B 优化·保守（选 mode，用默认规则）/ C 优化·精细（给 SIM-GEOM-OPT YAML）
  → start-case <model.step> --decision skip|optimize --study-id <id> [--mode ...] [--config geom.yaml]
  → study 目录（01_geometry 最终模型、02_inventory 真机盘点一次、03_case 骨架 case.yaml、study.json）
  → 步骤 1 边界条件：在最终几何上手动选面（见下节）→ 门 2（case 级 mesh.decision）→ run-case [--study <study 目录>] → study-status <study 目录>
```

模型到位后**必须停下来让用户选择**做不做几何前处理，Agent 不得替用户决定；`--decision` 必填且必须来自用户。优化会删小圆角 / 倒角 / 碎面 / 小孔 / 凸台，**不划网格、不求解**，另存一份新的 STEP（`01_geometry/final.step`），**原始模型不动**。无 `protected_regions` 时，结构模式（`structural`）子技能自动保守：不删小孔/小凸台，只清理小圆角、小倒角、碎面等。

**问法模板**（按此向用户提问，推荐 mode：静力/螺栓/模态/随机振动/SRS/谐响应/瞬态/疲劳/拓扑为 `structural`，稳态热/热-结构链为 `thermal-steady`）：

```text
模型已就位：<model.file>。下一步是几何前处理：清理小圆角 / 倒角 / 碎面 / 小孔 / 凸台以便划网格，
不划网格、不求解，会另存一份新的 STEP，原始模型不动。

  A. 不优化      —— 用原始模型直接往下走
  B. 优化·保守   —— <recommended_mode> 模式【推荐：本 case 是 <分析族> 工况】，用该模式默认规则
  C. 优化·精细   —— 我来指定规则 / 阈值 / 保护区（给你一份 SIM-GEOM-OPT YAML）
```

**执行用户的选择**（默认 study 根 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/studies`）：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"; $py = "$PWD\ANSYS_cae_wish\Scripts\python.exe"

# A 不优化
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision skip --study-id <study-id>
# B 优化·保守（省略 --mode 时默认 structural）
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision optimize --study-id <study-id> --mode structural
# C 优化·精细（在 B 的基础上加 --config；YAML 里若写了 mode 需与 --mode 一致）
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision optimize --study-id <study-id> --config geom.yaml
```

- 命令签名：`start-case <model> --decision skip|optimize --study-id <id> [--mode structural|thermal-steady|thermal-transient|icepak] [--config YAML] [--study-root DIR] [--timeout-s 300]`。`--study-id` 匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$`；`--timeout-s` 是优化器子进程超时（默认 300 秒）。
- 产物在 `<study-root>/<study-id>/`：`study.json`、`01_geometry/`（skip 为 `source.<ext>`；optimize 另有 `final.step` 与 `optimization_result.json`）、`02_inventory/observed_inventory.json`（对**最终模型**真机盘点一次，含与最终模型一致的 `model_sha256`）、`03_case/case.yaml`（骨架）、`runs/`。
- 骨架 `case.yaml`：`model.file: ../01_geometry/<最终模型>`、`mesh.decision: ask`，`materials`/`loads`/`supports`/`selection_rules` 被注释待用户补全（补全前不满足 CaseSpec 必填项属于正常）。
- `start-case` 退出码：**0** 成功；**2** 拒绝（`--decision` 非法、study-id 非法、**study 目录已存在**、模型/配置不存在、未知 mode、`--config` 的 mode 与 `--mode` 冲突、优化器拒绝等，不创建目录）；**1** 运行失败（优化器超时、优化未成功/输出为空、源模型副本 SHA 不一致、盘点失败或绑定不一致）。**本次新建的 study 目录在任意失败时自动清理**（已存在的 study 目录不会被删除），同一 `study-id` 可直接重试。
- 门 1 不与 case 的 `geometry_optimization` 块耦合：v0.9.0 的 `prepare-case` 命令、`case_preparation.py`、`GeometryOptimizationSpec` 与 case 级 `geometry_optimization` 块已在 v0.9.1 移除（旧 v0.9.0 case 带该块会被契约当未知字段拒绝，删掉该块即可；不带该块的老 case 行为不变）。`optimize-geometry` 单独命令保留，仍可手动使用。
- 选"优化"时不再有自动保护区与选择器重映射：边界条件在**最终几何**上手动选面（下节）。用户要保留某些特征时走 C，在 YAML 里给 `protected_regions`（语法见 `subskills/sim-geom-opt/README.md`）。
- 字段、产物、`study.json` 结构与失败处理详见 `docs/GEOMETRY_OPTIMIZATION.md`；子技能在独立 venv 子进程运行，不改现有 OCP/VTK/PyANSYS 环境。

### 装配模式（v0.10.0，多零件推荐）

适用：腔体+盖板、多盖板、PCB/FR4 等多零件配合装配。**默认每个子零件都优化，但必须逐件问用户**；不要替用户合并成一个整体决策。

```text
assembly.yaml（parts: [{id, file}]，每件单实体 STEP，已按配合坐标导出）
  → 逐件门 1 提问（每件四选一，见下）→ 汇总确认 → gate1_decisions.yaml
  → start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <id>
      逐件复制/独立优化 → 按清单顺序 compound 装配 final.step（不融合）
      → 真机盘点一次 → 体积+面数+顶点数指纹映射 body_roles → 骨架 case.yaml 预填 body:<role> selection_rules
  → 步骤 1 边界条件（用 body:<role> 选体、face id 选面）→ 门 2 → plan → run-case --study → study-status
```

**逐件问法模板**（每个子零件分别问，A/B/C/D 四选一；推荐 B，mode 按分析族 `structural` / `thermal-steady`）：

```text
子零件 <id>（<file>）的几何前处理怎么做？
  A. 不优化       —— 原始几何直接进入装配
  B. 优化·保守    —— <recommended_mode> 默认规则（删小圆角/小倒角/碎面；默认保留小孔/小凸台）【推荐】
  C. 优化·精细    —— 你提供一份 SIM-GEOM-OPT YAML（规则/阈值/保护区）
  D. 自定义       —— 你写要删什么/留什么/保护哪里；我生成 SIM-GEOM-OPT YAML 回显给你确认后再用
```

- 选项 D 的落地：Agent 把用户原话翻成 SIM-GEOM-OPT 配置（`rules`: `fillets`/`chamfers`/`sliver_faces`/`planar_slivers`/`small_holes`/`small_bosses`；`tolerances`；`protected_regions` 按该件原始 face id/box/sphere），保存为 `input/geom/<part>.yaml`，在 `gate1_decisions.yaml` 中填 `choice: custom`、`config: geom/<part>.yaml`、`request: "<用户原话>"`；回显确认后再执行。
- `gate1_decisions.yaml`：`decisions.<part_id>.choice ∈ skip|conservative|fine|custom`；`conservative`/`fine`/`custom` 需 `mode`（省略默认 `structural`）；`fine`/`custom` 必须给 `config`（相对决策文件解析，YAML 里的 `mode` 若写了必须与决策 `mode` 一致）；`skip` 不能带 `mode`/`config`/`request`；`request` 只允许 `custom`。必须覆盖且仅覆盖清单全部子零件。
- 命令：

```powershell
& $py -X utf8 -m cae_auto.cli start-case --assembly <assembly.yaml> --decisions <gate1_decisions.yaml> `
  --study-id <id> [--study-root DIR] [--timeout-s 300]
```

- 产物：`01_geometry/{assembly.yaml, gate1_decisions.yaml, geom/<part>.yaml, parts/<id>/{source.<ext>, optimized.step, optimization_result.json}, final.step, assembly_manifest.json, optimization_summary.json}`；骨架 `case.yaml` 预填 `selection_rules: {"body:<role>": {mode: body_ids, ids: [<body_index>]}}`（`materials`/`loads`/`supports` 仍注释待补）；`study.json` 的 `model.kind = "assembly"`、`model.parts[]`、`geometry_gate.decision = "per_part"` + `geometry_gate.per_part`、`inventory.body_roles`。
- 退出码：**2** 拒绝（清单/决策非法、缺决策/多决策、零件文件缺失/重复、非 STEP、任一子零件不是恰好 1 个 solid、config 缺失或 mode 冲突、`--assembly` 与 `--decision/--mode/--config` 混用等，建目录前拒绝）；**1** 失败（任一子件优化失败/输出非单 solid、装配回读不一致、盘点失败、body↔role 指纹匹配失败或歧义；自动清理新建 study 目录）。**MVP 不做摆放变换**（零件默认已配合；需要平移/旋转以后再加）；同一 `study-id` 不能复用已有目录。

## 步骤 1：边界条件（手动点选面）与门 2（case 级网格决策，v0.10.0）

### 1. 边界条件：选面三段式（预选 → 3D 轻确认 → 必要时 Workbench 人工改面 + 读回）

1. 读 `<study>/02_inventory/observed_inventory.json` 的面清单：每个面给出 `id`、`area_raw`、`centroid_raw`、`surface_type`；圆柱面另有 `radius_raw`、`axis_point_raw`、`axis_direction_raw`。
2. **先跑只读预选**（Batch 2 起）：`cae-auto suggest-selections <case.yaml> [--inventory ...]` 拿到面功能分组与带置信度的候选 `selection_rules`（含建议用途、理由、`suggested_name`）。把候选跟理由一起给用户看，**用户确认后**再把选中的规则写进 `selection_rules`；未经确认不要批量写入或覆盖已有规则。
3. **3D 截图轻确认**：`cae-auto preview-selections <case.yaml> --study <study> --run-id <id>` 在真实 Mechanical 里出 3D 高亮图（固定=蓝、载荷=红、激励/热源=橙、预选候选=绿），产物在 `<study>/04_preview/<id>/selection_preview.png`；被遮挡没画出的面在 `preview_result.json` 的 `groups[].drawn` / `notes` 里注明。
4. **必要时拉起 Workbench 人工改面 + 读回留痕**（Batch 3 起，协议见 `docs/SELECTION_REVIEW.md`）：
   - `cae-auto open-selection-review <case.yaml> --study <study> --review-id <id>`：生成带 NamedSelection（`PV_<规则名>`）的复核工程并拉起 `RunWB2.exe -F` 打开 Workbench 项目页（v252 无脚本 API 自动进 Mechanical；也没有逐组颜色 API，按 NS 名字区分）。
   - 用户在 Workbench 里双击「静态结构」进 Mechanical → 在 Named Selections 里核对 / 修改面组 → `Ctrl+S` 保存并关闭 Workbench。
   - `cae-auto sync-selections-from-project <case.yaml> --study <study> --review-id <id>`：读回 NamedSelection 的面编号 → diff → 原子写回 `selection_rules` → 输出逐项摘要（如「固定约束：保持 1 个面；力载荷：改为 3 个面（+2 / -1）」）→ 写 `<study>/04_preview/<id>/sync_result.json` → 清理重型 review 目录。
   - UI 对应入口：「在 Workbench 中修改」按钮（选面区 / 3D 高亮预览弹窗 / 随机振动固定面入口）→ 引导条 → 「读回我的修改并同步」。
   - 随机振动基础激励面 = 固定约束面（契约 `random_vibration.reference: base` 无独立激励面字段）；随机振动的复核复用固定面流程。
5. 没有候选可用时再回到手动：把清单（或候选面摘要：id / 面积 / 质心 / 类型）给用户，**由用户手动指定 face id**，写进 `selection_rules` 的 `face_ids` 规则；也可沿用 `body_extreme_centroid` / `body_ids` / `body_name` 规则。
6. 补全 `03_case/case.yaml` 的 `materials`、`loads`、`supports`、`selection_rules`（骨架中这些是注释）。

**安全边界（Batch 3）**：Workbench GUI 打开复核工程期间（`.wbpj` 被占用 / `.lock` 存在），禁止对同一工程并发执行 `sync-selections-from-project` 或 `run-case`；`sync` 会先检查并返回「请先保存并关闭 Workbench 窗口」且不改动工程；请等用户保存关闭 Workbench 后再继续。

**盘点没有 `normal_raw` 面法向字段**；`suggest-selections` 的功能分组与预选建议只按盘点现有字段推，不猜面、不编造法向。重新做几何优化或换模型后必须重开 study 重新盘点。

### 2. 门 2：`case.mesh` 契约与门控

`case.mesh` 是可选顶层块（不写等同 `default`）；`decision: ask|default|explicit|convergence` 默认 `ask`——所以 `start-case` 产出的骨架天然带门 2。**除 `decision` 外的网格设置只在 `explicit` 下允许**，其它 decision 带设置会被契约拒绝。

| `decision` | `plan` | `run-case` | 说明 |
|---|---|---|---|
| 未声明 `mesh` | 照旧（`mesh_gate.decision=default`） | 照旧 | 等同 `default`：原生默认网格，全局 `--element-size-mm`（默认 2.0）；老 case 行为不变 |
| `ask` | `mesh_gate.pending=true`、`blockers` 含待决策说明，**退出码 3** | **拒绝**（退出码 2） | 骨架默认；必须先问用户把 `decision` 改掉 |
| `default` | 照旧 | 照旧 | 原生默认网格（`--element-size-mm` 可覆盖全局尺寸） |
| `explicit` | 照旧 | 使用 `case.mesh` 设置（三条链式路由同样生效；落盘 `mech_setup.py` 缺网格控制标记会 fail-closed） | 可选设置：`global_size_mm`、`growth_rate`（1.0..5.0）、`capture_curvature`（bool）、`curvature_normal_angle_deg`（0<角度<180，**必须同时 `capture_curvature: true`**）、`element_order`（`linear` / `quadratic` / `program_controlled`）、`refinements[{target: body/face, body_indices/face_ids, size_mm, behavior: soft/hard}]`（`face_ids` 正整数，启动前按 inventory 预检）、`quality_profile`（`structural` 默认 / `thermal_solid`）、`quality_gates`（可用键 `min_element_quality`、`min_average_element_quality`、`max_skewness`、`max_aspect_ratio`、`max_jacobian_ratio`、`require_mesh_nonempty`；契约校验范围：前三项 0..1，`max_aspect_ratio`/`max_jacobian_ratio` ≥1，`require_mesh_nonempty` 为 bool） |
| `convergence` | 照旧 | **拒绝**并提示用 `mesh-convergence` | 用户选 D 后执行 `mesh-convergence <case.yaml> --run-id <id>` |

- `explicit` 不给 `global_size_mm` 时用 `--element-size-mm`（默认 2.0）；两处都给且不一致会抛 `ValueError`（退出码 2）。
- `quality_gates` **只有显式写出时才评估并强制**（不写不判门槛、只记录网格指标；但 `mesh_controls` 控制回读、`compute_quality_error`、指标/`mesh_stats` 损坏从 v1.1.0 起一律 fail-closed 判 `failed`）；默认阈值按 `quality_profile` 取 `config/mesh_defaults.yaml` 的 `structural` 段（默认：`min_element_quality 0.30` / `min_average_element_quality 0.70` / `max_skewness 0.85` / `max_aspect_ratio 5.0` / `max_jacobian_ratio 10.0` / `require_mesh_nonempty true`）或 `thermal_solid` 段（0.20 / 0.65 / 0.90 / 10.0 / 20.0 / true），显式给出的键覆盖默认后合并判定。越界值在契约加载阶段即拒绝（`plan`/`run-case` 退出码 2，不会等求解跑完才报错）；评估阶段异常由 `_apply_mesh_extras` 返回 error → `run-case` 判 `failed` 并写 manifest。
- `run-case` 成功时（`explicit`）`metrics` 会含 `mesh_nodes`、`mesh_elements`、`mesh_min_element_quality`、`mesh_avg_element_quality`、`mesh_max_skewness`、`mesh_max_aspect_ratio`、`mesh_max_jacobian_ratio`；门槛不过则 `run-case` 判 `failed`（`error` 含「网格质量门槛未通过」）。网格附加结果在运行目录 `mesh_extra.json`（进入 manifest 证据清单）。

**门 2 问法模板**（`mesh.decision: ask` 时按此向用户提问，不得代选）：

```text
网格方案待你决定（当前 case.mesh 还是 ask；不选就不会开跑）：
  A. 原生默认     —— 用 ANSYS 原生默认网格（全局尺寸默认 <element_size_mm> mm，可用 --element-size-mm 改）
  B. 指定全局尺寸 —— 我给一个全局尺寸（mm），其余用默认
  C. 精细设置     —— 指定全局尺寸 + 局部加密（refinements）/ 单元阶次 / 曲率捕获 / 质量门槛（quality_gates）；
                    可先用 mesh-structural 预览（独立网格评估，不求解）
  D. 网格收敛研究 —— 对 2–5 档全局尺寸分别求解并比较指标（mesh-convergence）；只判断网格变化下指标是否稳定，不构成物理验收
```

**按用户选择改写 `<study>/03_case/case.yaml` 的 `mesh` 块**（示例；然后 `plan` / `run-case` / `mesh-convergence`）：

```yaml
# A 原生默认（或删除整个 mesh 块）
mesh:
  decision: default
# B 指定全局尺寸
# mesh:
#   decision: explicit
#   global_size_mm: 2.0
# C 精细（可与 mesh-structural 预览对照；quality_gates 不写则不判门槛）
# mesh:
#   decision: explicit
#   global_size_mm: 2.0
#   growth_rate: 1.3
#   capture_curvature: true
#   curvature_normal_angle_deg: 30.0
#   element_order: quadratic
#   refinements:
#     - {target: body, body_indices: [0], size_mm: 1.0, behavior: soft}
#     - {target: face, face_ids: [12], size_mm: 0.5, behavior: hard}
#   quality_gates: {min_element_quality: 0.30, min_average_element_quality: 0.70, max_skewness: 0.85, max_aspect_ratio: 5.0, max_jacobian_ratio: 10.0, require_mesh_nonempty: true}
# D 网格收敛研究（先把 decision 改为 convergence，再运行 mesh-convergence）
# mesh:
#   decision: convergence
```

- C 的预览：`mesh-structural <mesh_spec.yaml> --run-id m01 --level medium` 是独立网格命令（不消费 `case.yaml`，用 `templates/mesh_structural_template.yaml` 这类独立 spec），定位为预览/评估（不求解）；真正求解的精细网格设置在 `case.mesh` 里给。
- 门 2 选项 D 收敛研究：

```powershell
& $py -X utf8 -m cae_auto.cli mesh-convergence <case.yaml> --run-id c01 `
  [--run-root DIR] [--sizes 2.8,2.0,1.43] [--levels 3] [--factor 1.4] [--tolerance 0.05] `
  [--criterion legacy|gci] [--p-theory P] [--study DIR] [--reuse-from PREV] [--allow-reuse] [--operator WHO] `
  [--element-size-mm 2.0] [--timeout-s 1800] [--setup-timeout-s 600]
```

  - 要求 case 的 `mesh.decision == convergence`（否则拒绝，退出码 2），且能找到 `observed_inventory.json`：`--inventory PATH` 优先；缺省先查 case 同目录；若 case 位于 `<study>/03_case` 且 `<study>/study.json` 存在，则用 `<study>/02_inventory/observed_inventory.json`；都不存在则退出码 2。参数：`--levels` 为 2..5 的整数；`--factor` 满足 `1.0 < factor <= 5.0`；`--sizes` 逗号分隔、coarse→fine、**必须 2..5 档且严格递减**（不给时按 `element_size_mm`/`levels`/`factor` 推导，如 levels=3、factor=1.4、2.0 → 约 2.8 / 2.0 / 1.43 mm）；`--tolerance` 默认 0.05；`run-id` 加 `_L<i>` 后缀后总长不得超过 48；`levels_requested` 记录实际档数。
  - 行为：对每档尺寸写 `<run-root>/<case_id>/<run-id>/level_cases/level_<i>.yaml`（复制原 case，`mesh` 改成 `{decision: explicit, global_size_mm: <该档>}` 并继承 convergence 的 `growth_rate/capture_curvature/curvature_normal_angle_deg/element_order/refinements`（refinements 的 `size_mm` 按 `size_i / element_size_mm` 缩放，不继承 quality_gates），相对 `model.file` 改写为绝对路径），逐档调用 `run_case`（`run_id` 加 `_L<i>` 后缀，运行在 `<run-root>/<case_id>/<run-id>_L<i>/`）；比较各成功档共有的有限数值指标（排除 `mesh_` 前缀的网格统计/质量指标：它们随网格加密必然变化）并报告相邻档相对变化；**最细相邻两档**的最大相对变化 ≤ tolerance 才 `converged=true`（否则 false；成功档不足两档或缺少可比指标时无法判定为 null，且整体 `status: failed`）。任一档失败即停止后续档，结果 `status: failed`。GCI 结果始终写入 `gci` 块；`--criterion gci` 时 `converged=(grade=="pass")`（grade=unknown → converged=null → failed），默认 `--criterion legacy` 保持旧语义；`--p-theory` 可显式指定理论阶。
  - 产物：`<run-root>/<case_id>/<run-id>/convergence_result.json`（含 `sizes_mm`、`runs`、`comparisons`、`finest_pair`、`finest_pair_max_relative_change`、`converged`、`decision_mode`、`legacy_converged`、`gci`、`gci_grade`、`observed_order_p`、`gci_fine_pct`、`asymptotic_ratio`、`extrapolated_value`、`level_mesh_settings`、`note`、`error` 等）与 `convergence_report.md`（含 GCI/Richardson 表）。
  - 退出码：**0** 成功（`status: succeeded`）；**1** 失败（任一档失败/异常、或无法判定收敛 `converged: null`）；**2** 拒绝（decision 非 `convergence`、缺 inventory、参数非法、`--sizes` 非 2..5 档或未严格递减、run_id 超长、契约错误等）。
  - 明确口径：收敛研究只对比网格变化下指标是否稳定，**不构成物理验收**；level case 继承 convergence 模板设置（growth_rate/capture_curvature/curvature_normal_angle_deg/element_order/refinements 同倍率缩放），`quality_gates` 不带入；stress 系默认诊断、无主指标时 `gci_grade=unknown`。双口径字段分开：`decision_mode` 默认 `legacy`，`legacy_converged` 与 `gci_converged`/`gci_grade` 不得混用。`--study DIR` 会登记 `study.json`（`convergence_studies` + `mesh-convergence-level` runs）；`--reuse-from PREV --allow-reuse` 需显式开启，按 fingerprint/manifest/必交文件校验后复用并记录 `reused_from`/`reuse.reason`，否则重算。报告含每档峰值位置表（RST 缺失时回退 metrics 并注明 `pipeline_metrics:*`）；单 run 可用 `locate-stress-peak <run_dir>` 离线定位峰值与建议 `refinements`。
  - `mesh.auto_retry: true` 为显式 opt-in；当前版本尚未接入自动重试循环，`verification.auto_retry`/`warnings` 会如实记录 `attempted=false, result=not_attempted`，不会静默改方法/尺寸。

### 3. `run-case --study` 与 `study-status`

```powershell
# 运行并把结果登记到 study.json：运行根变为 <study>\runs，产物在 <study>\runs\<case_id>\<run_id>\
& $py -X utf8 -m cae_auto.cli run-case <study>\03_case\case.yaml --run-id r01 --study <study> `
  --timeout-s 1800 --setup-timeout-s 600
# 查 study 产物是否过期
& $py -X utf8 -m cae_auto.cli study-status <study>
```

- `run-case --study <study_dir>`：先校验 `<study_dir>/study.json` 可加载（否则拒绝，退出码 2）；运行根变为 `<study>/runs`（忽略 `--run-root`）；**未显式给 `--inventory` 时自动使用 `<study>/02_inventory/observed_inventory.json`**（不带 `--study` 但 case 位于 `<study>/03_case` 且 `study.json` 存在时同样自动识别；`--inventory` 始终优先）；结束后在 `study.json` 的 `runs` 里登记 `run_id` / `kind=run-case` / `run_dir` / `status` / `case_sha256` / `model_sha256` / `metrics` / `error`，并把 `mesh_gate` 更新为 case 的 `mesh.decision`（未声明为 `default`）。**登记失败只打印一条 warning JSON**（`{"status": "warning", "study_record_error": "..."}`），不改变 `run-case` 的判定与退出码。
- `study-status <study_dir>`：重算 final 模型 / inventory / case 的 SHA-256，输出 `status: ok|stale`、`stale_reasons`（`final_model_changed`、`inventory_changed`、`case_changed`）、runs 的 `stale` 标记与 `next_step`。退出码 **0** 成功（即使 `stale` 也返回 0，看 `status` 字段）；**2** 拒绝（study.json 缺失/非法）；**1** 运行失败。人手动改了 `case.yaml` 后 `study-status` 会报 `case_changed` 并把旧 runs 标 `stale`（当前没有自动刷新 `case.sha256` 的命令）。
- `mesh-convergence` 不接 `--study`，不写入 `study.json`。

**退出码速查**：

| 命令 | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| `start-case` | 成功（单模型 `decision: skip/optimize`；装配模式 `decision: per_part` + `body_roles`） | 运行失败（本次新建的 study 目录已自动清理） | 拒绝（参数/模型/study 已存在/优化器拒绝；装配模式清单/决策/配置/solid 预检失败，不建目录） | - |
| `plan` | 正常（`mesh_gate.pending` 为 false） | - | 拒绝 | `mesh.decision=ask` 待用户决策（`mesh_gate.pending=true`） |
| `run-case` | `succeeded` | `failed`（含网格质量门槛未通过） | 拒绝（含 `mesh.decision=ask`/`convergence`、缺 inventory、study.json 非法） | - |
| `mesh-convergence` | 研究成功（`status: succeeded`） | 任档失败/异常、或无法判定收敛（`converged: null` → `status: failed`） | 拒绝（`decision != convergence`、缺 inventory、参数非法含 `--sizes` 非 2..5 档/非严格递减） | - |
| `study-status` | 成功（`status` 可为 `ok` 或 `stale`） | 运行失败 | 拒绝（study.json 缺失/非法） | - |

## 统一入口（优先使用）

以下命令在 ANSYS-SKILL 仓库根目录执行。干净克隆若没有根 `ANSYS_cae_wish`，或用户要求“重建环境 / 重建 ANSYS_cae_wish / 重装依赖”时，**必须**运行安全重建脚本（禁止直接在仓库根执行 `py -3.12 -m venv ANSYS_cae_wish`：本机仓库根继承 Low Mandatory Level ACL，会破坏 .NET/`clr` 加载）：

```powershell
py -3.12 -X utf8 scripts\rebuild_env.py
```

脚本在仓库外同卷父目录创建临时 venv、用 `--no-cache-dir` 安装 `requirements.txt`、校验锁定版本/关键导入（含 `clr`）/`pip check` 后原子替换现有 `ANSYS_cae_wish`，失败会保留旧环境。已有环境更新依赖可直接执行 `.\ANSYS_cae_wish\Scripts\python.exe -m pip install --no-cache-dir -r requirements.txt`。

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH="$PWD\src"
$py = "$PWD\ANSYS_cae_wish\Scripts\python.exe"

# 标准流程（v0.10.0）：步骤 0 门 1 start-case -> 步骤 1 在最终几何盘点清单上手动选面补全 case.yaml
#   并决定门 2 mesh.decision -> plan -> run-case [--study] -> study-status

# 1a. 门 1 单模型（必须先问用户；三选一命令见"步骤 0"）：建 study 目录并产出最终模型、盘点、骨架 03_case\case.yaml
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision skip --study-id <study-id>
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision optimize --study-id <study-id> --mode structural
# 1b. 门 1 装配模式（v0.10.0，多零件）：逐件问用户 A/B/C/D，把决定写进 gate1_decisions.yaml 后执行；
#     产出 01_geometry/parts/<id>/{source,optimized,optimization_result.json}, final.step, assembly_manifest.json,
#     盘点 body_roles 与预填 body:<role> selection_rules 的骨架 case.yaml
& $py -X utf8 -m cae_auto.cli start-case --assembly <assembly.yaml> --decisions <gate1_decisions.yaml> --study-id <study-id>

# 2. 补全 <study>\03_case\case.yaml：按 <study>\02_inventory\observed_inventory.json 的面清单（id / area_raw /
#    centroid_raw / surface_type，圆柱面另有 radius_raw / axis_point_raw / axis_direction_raw）由用户手动点选
#    face id 写进 selection_rules；再按门 2 用户决定写 mesh: {decision: ask|default|explicit|convergence}
#    （骨架已是 ask；不写 mesh 等同 default；网格设置项只在 explicit 下允许）

# 3. 离线输入预检（不启动 ANSYS）；mesh.decision=ask 时输出 mesh_gate.pending=true 并以退出码 3 结束
#    未给 --inventory 时自动用 <study>\02_inventory\observed_inventory.json（也可 --inventory 或 --study 显式指定）
& $py -X utf8 -m cae_auto.cli plan <study>\03_case\case.yaml

# 4. 执行一个当前支持的分析族；每次使用全新 ASCII run-id；--study 把运行落到 <study>\runs\<case_id>\<run_id>
#    并在 study.json 的 runs 登记（去掉 --study 则用 --run-root，默认 G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases）
& $py -X utf8 -m cae_auto.cli run-case <study>\03_case\case.yaml --run-id r01 --study <study> `
  --timeout-s 1800 --setup-timeout-s 600
# steady_thermal / 耦合若只用模型默认材料，显式加：
#   --allow-model-default-material

# 5. 查 study 产物是否过期（status: ok|stale、stale_reasons、runs 的 stale 标记与 next_step）
& $py -X utf8 -m cae_auto.cli study-status <study>

# 可选：门 2 选项 D 网格收敛研究（要求 case.mesh.decision: convergence；--inventory 可选，缺省自动查 case 同目录或 study 的 02_inventory/observed_inventory.json）
& $py -X utf8 -m cae_auto.cli mesh-convergence <case.yaml> --run-id c01 --sizes 2.8,2.0,1.43 --tolerance 0.05

# 可选：单独几何盘点（老流程或自定义模型；start-case 已对最终模型自动盘点一次）
& $py -X utf8 -m cae_auto.cli inventory <case.yaml> --run-id inv01 `
  --run-root G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases [--output observed_inventory.json]
```

### UI 与对话协同约定（独立仿真 UI · 4 步闭环）

独立仿真 UI 与对话 Agent 共用同一份 `<study>\03_case\case.yaml`：人负责「提目标 + 看结果拍板」，Agent 负责「补空缺参数 + 查标准 + 批处理算」，两边不重复追问、不互相覆盖。

**两套「步骤」编号不是一回事**：本节与 `GLOSSARY.md` 里的「步骤 1～4」指 UI 的 4 步闭环（1 模型与分析链、2 前处理工作台、3 预检与求解、4 结果与复核）；本文其余章节的「步骤 0 / 步骤 1」指 Agent 走 CLI 的流程阶段（步骤 0 = 门 1 `start-case`，步骤 1 = 手动选面补全 `case.yaml` 并决定门 2 `mesh.decision`）。对应关系：CLI 步骤 0 ≈ UI 步骤 1；CLI 步骤 1 的选面与补全 ≈ UI 步骤 2，其中门 2 的网格方案在 UI 步骤 3 决定。跟用户对话时先说清用的是哪套编号。

- **接手已有 study 先读工况**：动任何参数前先读 `03_case\case.yaml`（必要时再读 `study.json` 与 `02_inventory\observed_inventory.json`）。凡 UI 已写入的 `analysis_chain`、`materials`、`mesh`、`selection_rules` 及各模块载荷 / 激励参数，一律**沿用**，不要再向用户追问一遍；只补明显缺失的项——先跑 `plan`，按 `missing_selection_rules` / `required_confirmations` / `blockers` 的提示补。
- **术语跟 UI 对齐**（见 `GLOSSARY.md`）：界面上的「面组」= 一条作用于面的 `selection_rules` 规则（`face_ids` / `body_extreme_centroid`）；「作用对象」= 材料 / 约束 / 载荷 / 激励的 `target` 选择器（界面上材料叫「作用实体」、约束与载荷叫「作用面组」）；「定温面」= 纯热链里承载固定约束的面组；「链外配置」= 当前分析链没有任何模块承载、但工况里已填的顶层块。
- **不替用户清链外配置**：UI 切换分析链时**不删**不在新链里的块，预检会因此拒绝——多步链报 `case.X 已提供，但 workflow 未编排 X 步骤`，单步链不走 workflow 计划、由 resolver 报 `…不支持这些输入，不能静默忽略: …`，两种是同一回事。Agent 遇到这类报错先问用户是「选错了链」还是「这项不再需要」，得到明确答复再删；不要自作主张清工况。
- **模块按契约块归属，不发明字段**：UI 的模态页只读、随机振动页没有独立"激励面"——因为契约没有 `modal` 块（`CaseSpec` 是 `extra="forbid"`），`random_vibration.reference` 是字面量 `base`（基础激励施加在 `supports` 面上），模态阶数只能经 `random_vibration.maximum_modes` 设置。Agent 同样不要写 `modal`、`random_vibration.target` 这类契约里没有的字段。
- **UI 写出的工况与手写等价**：UI 保存时重新 dump YAML（键序可能变、注释会丢），语义不变；Agent 读到刚被 UI 保存过的文件时不必怀疑内容被改。

决策记录：`docs/adr/0004-ui-four-step-loop-contract-alignment.md`。

输出契约：
- 所有子命令（含 `material-library`、`mesh-structural`/`mesh-thermal`、`plan`/`run-case`/`doctor`）支持 `--json-out <path>`：stdout 保持原样，同时将最终 JSON 以「同目录临时文件 + fsync + os.replace」原子写入指定文件（拒绝/失败路径同样写合法 JSON；非 JSON 输出写 `{"status":"unparsed","raw":...}`；写盘失败只 stderr 警告、不改变退出码）。未指定 `--json-out` 时行为与旧版完全一致。
- `pipeline_result.json`：状态、路由、指标、假设、manifest 校验；
- `run_manifest.json`：输入/证据 SHA-256、工具版本、求解环境、阶段状态；
- `pipeline_resolution.json`：选择/材料/物理假设审计、transport、回读；
- 原始 `journal.wbjn`、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、`results.json`、`results_after_update.json`、`DONE/FAILED` 与完整 Workbench 项目。

所有真实求解必须经 `cae_auto.ansys.run_workbench_mechanical_batch` / 同 Semaphore 租约包装器（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock`），不得绕过许可或并发抢许可。失败禁止伪造结果。

### 成功判定与输入绑定（v0.6.1）

- `run_case` 仅在以下条件全满足时为 `succeeded`：批处理 `DONE`+返回码 0+无超时/FAILED；`results.json` 与 `results_after_update.json` 可读；`readback_status=="OK"` 且无 `error/analysis_error/materials_error`；所有数值指标非空、有限并已按单位换算为 SI；所有 `*_state=="Solved"`；未编排链路需 `setup_complete=="1"` 且最终三分析/三 solution 为 `Solved`。任何一项失败都会写 `failed` 与 `error`，指标清空，manifest 阶段失败。
- 指标解析是**单位感知**的：`"1.2E-2 [mm]"`→1.2e-5 m，`"95 [MPa]"`→9.5e7 Pa，`"100 [N]"`→100 N，温度支持 C/K；未知单位或非有限值按失败处理。
- **所有** `run_case` 求解模板在设置 `ElementSize` 前设 `mesh.UseAdaptiveSizing=False`，`GenerateMesh()` 后回读 `UseAdaptiveSizing`（须为 False）与 `mesh.ElementSize`（解析 mm 与请求值比对，不等即 setup FAIL）；结果 JSON 记录 `mesh_element_size_requested_mm`、`mesh_element_size_readback`、`mesh_use_adaptive_sizing_readback`，`mesh_element_size_mm` 为实际回读值。v0.9.1 起 15 个求解模板的网格段统一由 `ansys/mesh_script.py` 生成；`case.mesh.decision=explicit` 时附加 element_order / growth_rate / curvature / 局部 refinements，并把 `mesh_extra.json` 的统计与质量指标并入 `metrics`（`mesh_nodes`、`mesh_elements`、`mesh_min_element_quality`、`mesh_avg_element_quality`、`mesh_max_skewness`、`mesh_max_aspect_ratio`、`mesh_max_jacobian_ratio`）；`quality_gates` 只在显式给出时评估并强制，不过则 run-case `failed`（error 含「网格质量门槛未通过」）。
- `observed_inventory.json` 必须含与当前模型匹配的 `model_sha256`。缺失时 `plan`/`run-case` 默认拒绝，需显式 `--allow-unverified-inventory`（记为 unverified）；哈希不匹配无论如何都拒绝，必须重新 `inventory`。
- case/inventory 在求解前冻结字节；运行后快照与 manifest 哈希绑定的是冻结输入；若源文件在运行中被改动，`pipeline_resolution.json` 记录 `input_source_changed_during_run`。
- `plan`/`preview` 的 `one_shot_supported` 要求 `blockers==[]`；workflow 计划额外拒绝显式阻尼、负方向、零 PSD、非正压力、未应用材料附加字段；preview 会调用 workflow resolver 暴露活动体/面归属错误。
- `SolverLease` 带 owner token、释放时核对、可回收同主机已退出 PID 的陈旧锁；`run-case` 的等锁与求解共享同一个 `timeout_s` 总预算。

## 材质牌号库（v0.11.0，统一材质层）

- 牌号库文件：`config/material_library.yaml`（`schema_version: "1.0"`，`CAE_AUTO_MATERIAL_LIBRARY` 环境变量可覆盖路径）；当前内置 `5052-H34`（E=70.3 GPa, ν=0.33, ρ=2680, k=138, cp=880, 屈服 214 MPa, 抗拉 262 MPa）与 `6061-T651`（E=68.9 GPa, ν=0.33, ρ=2700, k=167, cp=896, 屈服 276 MPa, 抗拉 310 MPa），每个条目带 `aliases` 与 `source` 来源注释；新增牌号直接往 YAML 里加。
- `case.yaml` 的 `materials` 可以只写 `target` + `grade`（省略 `properties`）：按 grade/别名（忽略大小写、空格、连字符、下划线）查库，结构路由只取 `E/ν/ρ`，稳态热/热-结构链取 `k/cp`；显式 `properties` 永远优先且保持原有“未应用字段显式拒绝”语义（显式给 `yield_strength_Pa` 等到只应用 E/ν/ρ 的路由仍会被拒绝）。
- 已接入：`static_loads`（含简化梁螺栓）、`static_multimaterial`、`random_vibration`、`harmonic_response`、`transient_structural`、`response_spectrum_srs`（grade 命中库则 override，未命中保持模型默认材料路径）、`steady_thermal`、`thermal_static_chain`、`workflow` 链（含 v0.13.0 多材料 `static_structural → modal → random_vibration`；thermal 链要求库/显式都具备 k/cp）。`thermal_structural_one_way` 原型仍未接材料属性覆盖：grade 命中库会被显式拒绝（避免静默回退模型默认材料）。
- 未知牌号报错过含 `material.properties` 与库路径；牌号库来源注释在 `config/material_library.yaml`，逐 run 材料来源审计（写入 resolution）列入后续 P1。
- **Workbench Engineering Data 集成（v0.12.0）**：`config/material_library.yaml` 自动同步生成 `materials/engineering_data/ANSYS-SKILL-Materials.xml`（完整 `E/ν/ρ + k/cp + 屈服/抗拉` MatML；`material-library sync` 重建，`start-case` 前置按 mtime 懒同步）；本机已把该文件注册为 Workbench Engineering Data 用户库 **ANSYS-SKILL-Materials** 并勾选启用（持久化在 `%APPDATA%\Ansys\v252\UserRegFiles_*/ManagedEngineeringData.XML` 与 `FileManagement.XML`）。
- **门 1 首次出现新牌号**：用 `material-library add --grade <G> --e <Pa> --nu <ν> --rho <kg/m³> [--k --cp --yield --uts --aliases a,b --source "..."]`——保留注释地追加到 `config/material_library.yaml` 并立即重建 Engineering Data XML；`material-library list` 可查看牌号与 XML 路径。
- **求解赋材优先级**：`显式 material.properties` > `项目 Engineering Data 已有同名材料` > `Engineering Data 库 XML / 材质牌号库` > 报错。11 个 Mechanical 求解模板（static_loads/static/modal_random/modal_shock/harmonic/transient/prestressed_modal/prestressed_modal_random/fatigue/topology/thermal_static_chain）生成脚本开头调用 `_prefer_engineering_data_material(model)`：项目已有 `MATERIAL_LABEL` 同名材料则直接用，否则把 `material_xml_for_override(material)` 生成的命名材料 XML 写入运行目录并 `model.Materials.Import(...)`，再把所有 body 的 `Material` 赋为该命名材料并回读校验；随后既有原地 override 代码在该同名材料上复核数值。项目 Mechanical `MatML.xml` 中可见命名材料（如 `6061-T651`）及完整属性。

## 简化梁螺栓连接（v0.8.0；v0.12.0 扩到 `static_multimaterial` + gravity/多力/压力）

用于电源腔体+盖板这类连接：每颗螺钉一根圆截面等效梁连接参考/移动零件的同轴孔圆柱面；两零件贴合面**不绑定**，自动生成的 ContactRegion 会被抑制；梁传递相对力/变形，避免整个面 Bonded 导致整体过刚。

- 输入：`bolts[]` 给 `position_mm/axis/diameter_mm`、`connection: beam`、`reference_body`/`mobile_body`；`materials.target` 需同时覆盖两个 body；可选 `effective_diameter_mm`/`scoping: direct|remote_deformable`；自动找孔失败/歧义时可加 `reference_face_ids`/`mobile_face_ids` 手工兜底。
- 螺钉材料默认 **304 不锈钢**（E=193 GPa, ν=0.30, ρ=7930 kg/m³，导入为 `BOLT_304_STAINLESS`）；可随时改 `material`（304 别名/模型中已有 ASCII 材料名）或同时给 `material` + `material_properties` 自定义（导入为 `BOLT_MAT_nn`）。
- `inventory` 新增圆柱面 `surface_type`/`radius_raw`/`axis_point_raw`/`axis_direction_raw`；自动找孔容差：位置 0.5 mm、轴线 3°、孔径 0.55–1.45×名义半径；找不到/多个候选/重复选同一孔面均明确报错。
- 模板 `templates/bolt_connection_template.yaml`；使用指南/真机基准/边界见 `docs/BOLT_CONNECTIONS.md`（夹具 4×梁螺栓 304 最大位移 `1.7110e-5 m`，面 Bonded 基线仅 `1.1785e-7 m`，约 145 倍过刚）。
- 范围（v0.13.0）：`static_loads`（单材料）、`static_multimaterial`（多材料，支持 gravity / 多个 force / pressure）静态路由，以及 `static_prestressed_modal_random_vibration` 链（v0.13.0：多材料/多体/简化梁螺栓；静态段载荷+固定、Modal 预应力、RV 基础 PSD 共用同一 Model 与材料/螺栓）；材料活动体必须覆盖所有被连接零件（`reference_body`/`mobile_body`，可用门 1 装配模式预填的 `body:<role>` 角色选择器）。不含预紧 `preload_N`、螺纹接触/摩擦/滑移、非线性、其它 workflow 链/独立动态路由（独立 `random_vibration`、`static→modal` 等）中的螺栓；热路由与热-结构链仍不支持。
- **孔对候选发现（v0.12.0）**：`bolt-candidates <inventory.json> --reference-body N --mobile-body M [--units mm|m] [--axis-angle-tol-deg 3.0] [--position-tol-mm 0.5]` 输出同轴圆柱孔对候选（`position_mm`、`axis`、建议 `diameter_mm` 与 `diameter_range_mm`、两侧 face id/半径、轴距/夹角），交用户确认后再写入 `bolts[]`；不自动落盘、不启动求解。
- **加载方式**：`static_multimaterial` 的模板 `materials_import.py` 现支持重力/多 force/多 pressure/螺栓段（MatML 多材料 + 螺栓材料导入 + 接触抑制 + `AddBeam()`），结果 JSON 记录 `gravity`/`force_loads`/`pressure_loads`/`bolts`/`bolt_count`/`bolt_material_import`/`bolt_contact_suppression`；真机 dz098 证据见 `CHANGELOG.md` `[0.12.0]`。

## 多任务块链（workflow）—— v0.6.0 基线链

```yaml
workflow:
  - {id: prestress, kind: static_structural}
  - {id: modal_prestressed, kind: modal, depends_on: [prestress]}
  - {id: base_rv, kind: random_vibration, depends_on: [modal_prestressed]}
```

- 以上是 v0.6.0 基线链 `static_structural → modal → random_vibration` 的语义（v0.6.1 真机基准 `chain05`）：顶层 `loads`/`gravity` 是 Static 段载荷；`random_vibration` 是 RV 段输入；`supports` 的 fixed 约束只施加在 Static，经预应力链传给 Modal，PSD 的 `BoundaryCondition` 引用 Static 的 FixedSupport（v252 实测；Modal/RV 上另加 FixedSupport 会停留在 UnderDefined）。
- 基线链范围：单链且每步只依赖紧邻前一步；单材料（显式 E/ν/ρ）、单活动体、单 fixed；仅 force/pressure/gravity；不接 bolts/thermal/shock/requested_metrics。**v0.13.0 起**这条链扩展为支持多材料（MatML 逐 body）、多活动体、简化梁 `bolts` 与材质库 grade-only（单材料旧路径保持）；其它链仍单材料且不含螺栓。该范围只描述这条基线链；v0.7.0 已扩展的 9 条链见下一节与 `docs/WORKFLOW_CHAINS.md`，未编排的链/顶层字段仍会被 `plan`/`run-case` 显式拒绝。
- 真机夹具：`cases/_benchmarks/prestressed_rv_case/case.yaml`（用户测试副本与证据在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/`）；v0.6.1 正式证据在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/prestressed_rv_case/chain05`；报告 `reports/G6_prestressed_modal_random.md`。
- 设计、物理语义、假设与扩展点：`docs/WORKFLOW_CHAINS.md`；模板 `templates/prestressed_modal_rv_case.yaml` 与 `templates/` 下其余 v0.7.0 链模板。

## v0.7.0 新增单组与组合链（均已真机验证）

新单组：
- `harmonic_response`（MSUP，单谐波 force/pressure + 线性扫频 + 显式 damping；pressure 仅 phase=0，force 默认沿 +Y）
- `transient_structural`（v1 仅 `method=msup`；`direct` 因 v252 `SolutionMethod` 只读被显式拒绝；时程 force/pressure + TimeStep/EndTime/ConstantDampingRatio）
- `static_fatigue`（StressLife；须用户给 S-N 曲线；静态解 + `Solution.AddFatigueTool()` + Life/Damage/SafetyFactor）
- `static_topology_optimization`（TopologyDensity + minimize_compliance + volume_fraction；排除区；member_size；smoothing/export_stl 当前 WARN-only）
- `thermal_static_chain`（`steady_thermal → static_structural`：统一材料卡 E/ν/ρ/k/cp，两系统共享 Model，Workbench Imported Body Temperature 传递；supports 同面定温+结构固定）

已接入 workflow 链（详见 `CHANGELOG.md` `[0.7.0]`）：
- `static_structural → modal` → `static_prestressed_modal`
- `static_structural → modal → random_vibration`（既有）
- `modal → random_vibration`、`modal → response_spectrum_srs`（包装现有单路由；SRS 已支持显式单材料 override）
- `modal → harmonic_response`、`modal → transient_structural`（包装单路由的 MSUP 内部 Modal 路径）
- `steady_thermal → static_structural` → `thermal_static_chain`
- `static_structural → fatigue` → `static_fatigue`
- `static_structural → topology_optimization` → `static_topology_optimization`

仍不支持/未接入（`plan` 显式拒绝）：`static→modal→SRS`、预应力 harmonic/transient、热-结构下游动力学链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、transient direct、harmonic full、多材料动态、接触/非线性等。所有真机证据与限制见 `CHANGELOG.md` `[0.7.0]` 与 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/phase*`。

## 独立网格能力（mesh-structural / mesh-thermal，v0.5.0；v0.9.1 起定位为网格预览/评估）

> v0.9.1 起这两条命令的定位是**网格预览/评估（不求解）**：先看质量、出预览图、三档对比；它们使用独立 mesh spec、**不消费 `case.yaml`**。真正求解时的精细网格设置由门 2 的 `case.mesh`（`explicit`）交给 `run-case`；数值收敛研究用 `mesh-convergence`（见步骤 1）。

```powershell
# 结构网格（静力/瞬态/模态/随机振动/PSD/响应谱/拓扑优化前处理）
& $py -X utf8 -m cae_auto.cli mesh-structural <mesh_spec.yaml> --run-id m01 --level medium
& $py -X utf8 -m cae_auto.cli mesh-structural <mesh_spec.yaml> --run-id study01 --all-levels

# 热网格：仅固体导热（Steady-State Thermal 宿主模板，不求解）；spec 必须 kind: thermal, medium: solid
& $py -X utf8 -m cae_auto.cli mesh-thermal <mesh_spec.yaml> --run-id t01 --level medium
& $py -X utf8 -m cae_auto.cli mesh-thermal <mesh_spec.yaml> --run-id study01 --all-levels
```

- 运行目录：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/mesh/<case_id>\<run_id>\`；退出码 0=全过、1=质量/运行失败、2=输入拒绝。`--all-levels` 在**单次 Workbench/Mechanical 冷启动**内按 coarse→medium→fine 逐档删除旧 sizing、`ClearGeneratedData()`、重设控制项并 GenerateMesh（冷启动只付一次；不再为每档各起一次 Workbench）。
- 单档产物：`mesh_outcome.json`、`mesh_quality.json`、`mesh_report.md`、`mesh_preview.png`、按需 `mesh_preview_quality_<Metric>.png`（`quality_plots` 默认 primary=仅 ElementQuality）、`case_mesh_block.yaml`（v1.1.0，medium 档可直接粘贴 case.yaml 的 mesh 块）、`run_manifest.json`（SHA-256 复验）、`mesh_mechanical_result.json`、原生 Workbench `proj\proj.wbpj`、`mech_setup.py`/`journal.wbjn`。
- 三档产物（同一 run 目录）：`mesh_study_outcome.json`、`mesh_study_quality.json`、`mesh_study_report.md`、`mesh_study_mechanical.json`、每档 `mesh_preview_<level>.png`、按需 `mesh_preview_<level>_quality_<Metric>.png`、`case_mesh_block.yaml`（medium 档）、`run_manifest.json`、`proj\proj.wbpj`（保留最后一档网格）。
- **只划网不求解**：`finalize_update=False`，仅调用 `mesh.GenerateMesh()`；三档只证明网格按档细化且质量达标，数值收敛研究走 `case.mesh.decision: convergence` + `mesh-convergence`（对比各档求解指标），本命令不宣称数值收敛。Manifest 阶段状态与结果一致（quality_failed/failed 不写 succeeded）。
- 质量指标为 v252 Mechanical 原生体积指标 `ElementQuality`/`Skewness`/`AspectRatio`/`JacobianRatio`（无 OrthogonalQuality），并记录 ANSYS 原生 Warning/Error 计数；门槛默认值在 `config/mesh_defaults.yaml` 分 `structural` 与 `thermal.solid` 两段互不共享、可按 spec 覆盖，属工程初值而非产品验收标准；超门槛如实返回，不放宽凑通过。
- **真实件教训（已固化）**：v252 默认 `UseAdaptiveSizing=True` 会忽略显式全局 `ElementSize`（同一真实件 2.0/1.5/1.0 mm 网格逐位相同），脚本固定设 `UseAdaptiveSizing=False` 并在 GenerateMesh 后回读核对；`MeshOptimization=True + TargetQuality=0.30` 的实验虽可改善质量，但按用户要求**暂缓，不在默认中**。
- v1.2.0 新增：`method`（`program_controlled` 默认 | `automatic/sweep/hex_dominant/multi_zone/tetra_patch_conforming/tetra_patch_independent`）与 `methods`（按 body）；`gate_mode: strict|balanced`（balanced=原生 error=0 + 原生 warning≤1% + 工程阈值超限≤1%）；`use_adaptive_sizing`/`mesh_optimization`/`target_quality` 显式 opt-in（默认关）；`auto_refine`（默认 false 只出建议）与 `face_selectors` 规则选面（显式 refinements 优先）；多档研究输出 L4 `quality_progression`（5% 容差，balanced 下回退判 quality_failed）。runner 自动重试循环尚未接入（`common/retry.py` 纯函数已就绪）。
- 输入：`global_size_mm: auto` 或显式 mm；`auto` 或给出 `refinements` 时必须给 `inventory`（含 `model_sha256`；缺失或不匹配当前模型默认拒绝，旧盘点需显式 `allow_unverified_inventory: true` 才接受并标记未验证）；`raw_length_unit` 默认 `mm`；`refinements`: `target: body` + `body_indices`（0-based）或 `target: face` + `face_ids`（正整数），重叠/越界/未知 ID 启动前拒绝；v1.1.0 新增可选 `quality_plots: primary|all|none` 与 `size_strategy: legacy|auto_v2`（默认 legacy；auto_v2 启用 per-body 尺寸 v2，旧 spec 行为不变，审计始终记录 `sizing_v2_suggestion`）。宿主模板固定 `Static Structural` / `Steady-State Thermal`（网格规则适用于同类其他分析，但未在各分析系统自动生成/求解）。这两条命令不消费 `case.yaml`；`run-case` 的精细网格设置在 `case.mesh`（explicit）里给，契约见 `docs/MESHING.md`。
- **你的分析不包含 Fluent 流体网格**：稳态/瞬态热、结构/模态/PSD、导热垫/硅脂/灌封胶都在 Mechanical 固体域里。`medium: fluid` 显式报错；探测记录见 `docs/mesh_fluid_notes.md`。
- 使用指南/证据/边界：`docs/MESHING.md`；报告 `reports/mesh_structural.md`、`reports/mesh_thermal_solid.md`；模板 `templates/mesh_structural_template.yaml`、`templates/mesh_thermal_solid_template.yaml`；真实参考件交付 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/mesh-division-results/`。

## 输入与文档

- 模板：`templates/user_case_full_template.yaml`（全域字段参考，非一键可跑组合）
- 多任务块链：`docs/WORKFLOW_CHAINS.md`、`templates/prestressed_modal_rv_case.yaml`、`templates/harmonic_response_template.yaml`、`templates/transient_structural_template.yaml`、`templates/static_fatigue_template.yaml`、`templates/static_topology_optimization_template.yaml`、`templates/thermal_static_chain_template.yaml`
- v1.3.1 新链/shared_model 模板：`templates/transient_thermal_template.yaml`、`templates/steady_thermal_transient_thermal_template.yaml`、`templates/static_modal_harmonic_response_template.yaml`、`templates/static_modal_response_spectrum_srs_template.yaml`、`templates/static_modal_transient_structural_template.yaml`、`templates/static_transient_structural_template.yaml`、`templates/shared_model_template.yaml`；同名 benchmark 位于 `cases/_benchmarks/`，`scripts/release_check.py` 已登记新 flows。
- 输入指南：`docs/USER_INPUT_GUIDE.md`
- 简化梁螺栓连接：`docs/BOLT_CONNECTIONS.md`、`templates/bolt_connection_template.yaml`、`cases/_benchmarks/bolt_cover_case/`
- 门 1 与 study：`docs/GEOMETRY_OPTIMIZATION.md`（v0.9.1：`start-case`、study 目录、`study-status`、`run-case --study`、单独 `optimize-geometry`；v0.9.0 的 `prepare-case`/`geometry_optimization` 块已移除）
- 简化梁螺栓连接：`docs/BOLT_CONNECTIONS.md`、`templates/bolt_connection_template.yaml`
- 网格能力：`docs/MESHING.md`（v0.9.1 起含 case 级 `case.mesh` 契约与 `mesh-convergence`）、`docs/mesh_fluid_notes.md`、`templates/mesh_*.yaml`、`cases/mesh/`、`reports/mesh_*.md`
- 总体方案/变更记录：`docs/ANSYS_AUTO_SIMULATION_PLAN.md`
- 统一流水线验证与限制：`reports/G5_unified_pipeline.md`
- 解析基准（注意：实际 SOLID186 KEYOPT(2)=0 缩减积分，报告已更正）：`reports/G2_analytic_cantilever.md`
- 其他基准/可行性/复核汇总在 `reports/*.md`；原始运行证据在外部 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto`（不入库）。

## 代码结构

| 路径 | 作用 |
|---|---|
| `src/cae_auto/contract/` | Pydantic 输入契约、严格单位/范围校验、YAML 重复键拒绝 |
| `src/cae_auto/materials.py` + `config/material_library.yaml` | v0.11.0 统一材质层：牌号库加载/校验/别名查表，显式 properties 优先、库字段按路由 applied_fields 过滤，未知/缺字段 fail-closed |
| `src/cae_auto/engineering_data.py` + `materials/engineering_data/ANSYS-SKILL-Materials.xml` | v0.12.0 Workbench Engineering Data 集成：牌号库→完整 MatML 生成与懒同步、`material_xml_for_override`、`material-library list/sync/add` CLI、用户库文件（已注册到本机 Workbench） |
| `src/cae_auto/planning/` | 各分析族契约→求解配置解析；显式拒绝未实现组合；`plan` 预检；`bolts_resolver.py` 简化梁螺栓孔面匹配/默认304材料/`propose_bolt_hole_pairs` 孔对候选；`multimaterial_resolver.py` 多材料静态（gravity/多力/压力/grade-only） |
| `src/cae_auto/ansys/` | 共享 Workbench 批处理/互斥锁、静力/多材料/热/PSD/SRS/耦合生成器与回读、RST 读取 |
| `src/cae_auto/pipeline.py`, `cli.py` | 统一路由、RunManifest、指标摘要、`plan/inventory/run-case` CLI、门 2 `mesh_gate` 与 `_resolve_mesh_options`/`_apply_mesh_extras`；`cli.py` 另含 `optimize-geometry`、`start-case`、`study-status`、`mesh-convergence` 分支（延迟导入）与 `run-case --study`；`plan` 在 `mesh.decision=ask` 待决时输出 `mesh_gate.pending=true` 并以退出码 3 结束，`run-case` 拒绝 `ask`/`convergence` |
| `src/cae_auto/planning/workflow.py` | `workflow` 链的图校验/拓扑排序与路由分派（v0.7.0 已接入 9 条线性链，清单见 `docs/WORKFLOW_CHAINS.md`；路由常量以代码为准） |
| `src/cae_auto/planning/prestressed_modal_random_resolver.py` | 复用静态载荷与随机振动 resolver 生成两个阶段并校验一致性、收集假设/审计 |
| `src/cae_auto/ansys/prestressed_modal_random.py` | 三分析 Mechanical 脚本生成/回读：`AddStaticStructuralAnalysis` + `AddModalAnalysis` + 模板 Spectrum 分析，`PreStressEnvironmentModalIC` / `ModalEnvironmentPSDIC` 链接 |
| `src/cae_auto/geometry_optimization.py` | 可选几何前处理桥接：定位子技能 subskills/sim-geom-opt 与独立 venv，子进程调用 `optimize`/`inspect`/`assemble` 并解析校验 JSON；不导入 OCP |
| `src/cae_auto/assembly_input.py` | v0.10.0 门 1 装配模式契约：`assembly.yaml`（parts/单实体校验）与 `gate1_decisions.yaml`（skip/conservative/fine/custom、逐件覆盖、config 存在性与 mode 一致性）解析校验 |
| `src/cae_auto/case_start.py` | 门 1 `start-case`：单模型路径（复制、优化、盘点、骨架 case、study.json）与 v0.10.0 装配模式 `start_case_assembly`（逐件优化 → compound 装配 → 盘点 → body↔role 指纹映射 → 预填 selection_rules 的骨架 case、assembly_manifest、optimization_summary、study.json） |
| `src/cae_auto/study.py` | study 状态管理（v0.9.1）：`study.json` 读写与校验、`record_run`、`set_mesh_gate`、`study_status`（过期检测）、SHA-256 工具 |
| `src/cae_auto/convergence.py` | 门 2 选项 D `mesh-convergence`：按多档全局尺寸生成 level case、逐档 `run_case`、指标对比与收敛判定、写 `convergence_result.json` 与 `convergence_report.md` |
| `src/cae_auto/ansys/mesh_script.py` | 15 个求解模板共享的 IronPython 网格段生成器（`MeshOptions`、element order / growth / curvature / refinements、`mesh_extra.json` 质量探针） |
| `src/cae_auto/meshing/` | 独立网格能力：`common`（尺寸/质量门槛/报告/Manifest 底座）、`backends/mechanical_mesh.py`（单档脚本与回读）、`backends/mechanical_study.py`（单会话多档）、`structural`（结构）、`thermal`（仅 solid；fluid 显式拒绝） |
| `src/cae_auto/run_manifest.py` | 版本化运行清单、阶段状态机、证据/SHA-256 校验 |
| `tests/unit/` | 离线单测（最新结果与测试基线以 `CHANGELOG.md` / 仓库实际运行为准）；部分测试引用本机真实运行目录 |
| `cases/_benchmarks/` | 受控夹具：解析悬臂、载荷、多材料两段杆、热、随机振动、SRS、热-结构耦合 |
| `scripts/core/` 等 | 保留的阶段 B 旧入口：环境/许可探测、gRPC/ACT 冒烟、单位换算、基础几何体检、MAPDL 验证模式守卫 |

## 旧阶段 B 基线入口（保留）

```powershell
.\ANSYS_cae_wish\Scripts\python.exe .\scripts\core\probe_env.py
.\ANSYS_cae_wish\Scripts\python.exe .\scripts\core\smoke_mech.py
.\ANSYS_cae_wish\Scripts\python.exe .\scripts\mapdl\smoke_mapdl.py
.\ANSYS_cae_wish\Scripts\python.exe .\scripts\core\geo_check.py --help
.\ANSYS_cae_wish\Scripts\python.exe .\scripts\core\units.py
```

- PyMechanical gRPC/ACT 曾实测可用，本机 v252 基础版需 `transport_mode="insecure"`；脚本要求返回 `MECH-SMOKE-OK` 哨兵。
- 直接 PyMAPDL 求解受 node-lock 许可阻塞；`VERIFICATION RUN ONLY` 必须立即失败，扫描完整 `.out/.err`，没有输出也失败。
- AEDT/Icepak 缺本体与许可，不可用。
- 子技能：`subskills/sim-geom-opt/` 几何前处理；`subskills/ansys-fluent-visualization/` Fluent 可视化。

## v1.3.0 评审整改要点（2026-12-23；离线 + Batch 4 真机验证完成）

- **四态与确认**：`plan` 输出 `next_action`（fix_input/confirm_required/run_convergence/run_once）与退出码 2/3/0/0；热静力默认材料需 `--allow-model-default-material`；手工螺栓面默认拒绝平面/未知面，需 `bolt.allow_non_cylindrical_faces: true`；`run-case` 与 `plan` 共享同一预检。
- **回读与数值**：`run-case --readback-rel-tol`（默认 1e-4）；初始/回读共有指标超差默认 fail-closed（`readback_consistency_mismatch`），仅在显式 `--allow-readback-mismatch` 时降级为 warning+assumption 并保留双原值；`verification.numerical_checks` 含 `readback_consistency`、`linearity_4x`（1×/4× 分开）、`modal_coverage`（`maximum_modes`/`target_frequency_hz`/`coverage_factor`；仅 target 默认 20 阶起步、不自动扩阶）。
- **study 与收敛**：`run-case --study` 用 staging 快照哈希登记；`study-confirm-case` 更新基线；`mesh-convergence --study DIR` 登记 `convergence_studies` + `mesh-convergence-level` runs；`--reuse-from PREV --allow-reuse` 按指纹/manifest/必交文件显式复用并记 reason，默认不自动复用；报告增每档峰值位置表。双收敛口径：`decision_mode` 默认 `legacy`，`legacy_converged` 与 `gci_converged/gci_grade` 分开记录。
- **只读/路径/门禁**：`locate-stress-peak` 与 `review-run` 离线不写原 RST/结果；`paths.py` 用 `CAE_AUTO_RUN_ROOT`/`CAE_AUTO_STUDY_ROOT`/`CAE_AUTO_MESH_RUN_ROOT`/`CAE_AUTO_LOCK_FILE`（旧 G: fallback，旧评审包 `portability.patch` 作废）；`doctor` 检查环境；`scripts/precheck_gate.py` 离线门禁；`scripts/release_check.py --workspace ...` 真机矩阵（无 ANSYS 退出 2）；`scripts/build_review_bundle.py` 全引用清单+SHA256SUMS；`RunManifest.source_revision` 记录来源版本。
- **auto_retry**：`mesh.auto_retry: true` 为显式 opt-in；当前未接入重试循环，如实输出 `verification.auto_retry.attempted=false, result=not_attempted`。
- **边界**：本版本真机已验证热静力链、N1 AspectRatio 探针、DZ097 T1/T2 与 release_check 9/9；真实结果与限制以 `docs/VERIFIED_MATRIX.md`/对应运行证据为准。T2 局部加密三档未收敛且未记录 adoption，传输/求解成功不等同于工程采用；不得用离线单测冒充真机通过。

## 操作纪律

1. 每次真实 ANSYS 任务用**全新 ASCII 运行目录**；不得复用已有 `DONE/FAILED` 目录。
2. 输入先 `plan` 再 `run-case`；任何缺规则、缺材料物性、组合不支持或请求指标未实现必须显式拒绝，不猜、不静默忽略。门 1 几何前处理做不做、怎么做（步骤 0 单模型 `start-case --decision`；装配模式必须**逐件**问用户 A/B/C/D，写进 `gate1_decisions.yaml`，不得代选）与门 2 网格方案（步骤 1，`mesh.decision`）都必须由用户选择，Agent 不得代选；`plan` 退出码 3 表示 `mesh.decision=ask` 待用户决策。装配模式下每件一个 `choice`（`skip|conservative|fine|custom`），`custom` 由 Agent 把用户原话翻成 SIM-GEOM-OPT YAML 回显确认，用户原话记入 `request`。
3. 材料/热/几何/单位假设必须出现在结果 JSON 和报告中；不能把默认钢材/默认阻尼/6阶截断隐藏在正文里。v0.14.0 起所有 Mechanical 批处理（`workbench_batch` 及 SRS/热-结构 linked journal）在发送 setup 前将 `ExtAPI.DataModel.Project.UnitSystem` 同步为 `StandardNMM`（mm, kg, N, s, mV, mA），回读记录在运行目录 `unit_system.txt` 并写入 `pipeline_resolution.json["unit_system"]`；结果 JSON 指标单位感知换算为 SI（m/Pa/N）。
4. 数值正确性靠真实求解、基准解析对照、支反力/能量/回读和独立复核；同环境复现不能证明物理真值，缩减积分告警不得称为全积分。
5. 能力更新后在本仓库提交并推送 `wsh1005266193-png/ANSYS-SKILL`；父仓库 `MAVIS/ANSYS-SKILL` 只作发布引用，更新其子模块提交指针即可，不在父仓库维护第二份源码。
6. `ANSYS_cae_wish/`、`logs/`、缓存、凭据、原始许可明细不提交。

## 来源与同步

唯一源码维护位置：`wsh1005266193-png/ANSYS-SKILL`（private）。本机通常 checkout 到 `G:/AI/01_git/MAVIS\ANSYS-SKILL`，它是 MAVIS 的发布引用子模块；本机 DSH 技能目录联接指向该工作树，`~/.dsh/skills/sim-geom-opt` 指向其 `subskills/sim-geom-opt`。同步时先推送本仓库，再更新父仓库 MAVIS 的引用子模块指针。
