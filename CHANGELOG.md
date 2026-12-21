# Changelog

All notable versions of `ANSYS-SKILL` / `cae_auto`.

## [0.9.1] - 2026-12-21

### Removed — 几何前处理决策门改到模型级（v0.9.0 `prepare-case` 与 case 级 `geometry_optimization` 契约块删除）

- **`prepare-case` 命令与 `src/cae_auto/case_preparation.py` 删除**：v0.9.0 的派生 case 流程（关键面自动保护区、优化后强制重盘点、选择器按"质心 + 面积"重映射）整体移除；门 1 前移到模型级 `start-case`（见下）。
- **契约 `GeometryOptimizationSpec` 与 `CaseSpec.geometry_optimization` 字段删除**：旧 v0.9.0 case 若带 `geometry_optimization` 块会被严格契约当作未知字段拒绝（删掉该块即可）；不带该块的老 case 行为不变。
- 旧 v0.9.0 的决策门/保护区/重映射说明全部作废并替换为新文档；`SKILL.md` 步骤 0 改写。`optimize-geometry` 单独命令保留（仍可手动使用）。

### Added — 门 1 `start-case` + study 目录、门 2 `case.mesh` + `mesh-convergence`、`study-status`

- **门 1（模型级）`start-case`（新模块 `src/cae_auto/case_start.py`）**：`start-case <model> --decision skip|optimize --study-id <id> [--mode structural|thermal-steady|thermal-transient|icepak] [--config YAML] [--study-root DIR] [--timeout-s 300]`。`--decision` 必填且必须来自用户；`optimize` 不传 `--mode` 时默认 `structural`。建 study 目录 `<study-root>/<study-id>/`（默认 study 根 `G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\studies`）：`01_geometry/`（skip 为 `source.<ext>`；optimize 为 `final.step` + `optimization_result.json`）、`02_inventory/observed_inventory.json`（对最终模型真机盘点一次并核对 `model_sha256`）、`03_case/case.yaml` 骨架（`mesh.decision: ask`、`model.file: ../01_geometry/...`、materials/loads/supports/selection_rules 注释待补全）、`study.json`、`runs/`。退出码 0 成功 / 2 拒绝（参数、模型、study 目录已存在、优化器拒绝等）/ 1 运行失败；失败时自动清理本次新建的 study 目录，同一 study-id 可直接重试（既有目录不删）。
- **study 状态管理（新模块 `src/cae_auto/study.py`）**：`study.json`（`schema_version: "1.0"`：`study_id`、`created_at/updated_at`、`tool_version`、`model.source/final/optimized`、`geometry_gate`、`inventory`、`case`、`mesh_gate`、`runs`）读写与校验；`record_run`、`set_mesh_gate`、`study_status`。CLI 新命令 `study-status <study_dir>`：重算 final 模型 / inventory / case 的 SHA-256，输出 `status: ok|stale`、`stale_reasons`（`final_model_changed`、`inventory_changed`、`case_changed`）、runs 的 `stale` 标记与 `next_step`；退出码 0 成功（stale 也为 0）/ 2 拒绝 / 1 失败。
- **`run-case --study <study_dir>`**：先校验 `study.json` 可加载；运行根变为 `<study>/runs`（产物 `<study>/runs/<case_id>/<run_id>/`）；结束后在 `study.json` 的 `runs` 登记（`run_id`、`kind=run-case`、`run_dir`、`status`、`case_sha256`、`model_sha256`、`metrics`、`error`）并更新 `mesh_gate`（case 的 `mesh.decision`，未声明为 `default`）。登记失败只打印一条 warning JSON（`{"status": "warning", "study_record_error": ...}`），不改变 run-case 判定。
- **门 2 契约 `CaseSpec.mesh`（`contract/models.py::MeshSpec` + `MeshRefinementSpec`）**：可选顶层块 `mesh`（不写等同 `default`）；`decision: ask|default|explicit|convergence`（默认 `ask`）。`explicit` 允许：`global_size_mm`、`growth_rate`（1.0..5.0）、`capture_curvature`、`curvature_normal_angle_deg`（0<角度<180）、`element_order: linear|quadratic|program_controlled`、`refinements[{target: body|face, body_indices|face_ids, size_mm, behavior: soft|hard}]`、`quality_gates`（可用键 `min_element_quality`、`min_average_element_quality`、`max_skewness`、`max_aspect_ratio`、`max_jacobian_ratio`、`require_mesh_nonempty`）；其它 decision 带任何设置被契约拒绝。
- **门控与质量门槛（`pipeline.py` / `cli.py`）**：`mesh_gate(case)` 输出 `{declared, decision, pending, options, note, settings}`；`plan` 在 `mesh.decision=ask` 时 `mesh_gate.pending=true` 并以**退出码 3** 结束；`run-case` 拒绝 `ask`（退出码 2）与 `convergence`（提示用 `mesh-convergence`）。`_resolve_mesh_options` 将 `explicit` 解析为 `ansys/mesh_script.py::MeshOptions` 与有效全局尺寸（未给 `global_size_mm` 用 `--element-size-mm`，两处都给且不一致抛 `ValueError`）。`_apply_mesh_extras` 读取运行目录 `mesh_extra.json`，把 `mesh_nodes`、`mesh_elements`、`mesh_min_element_quality`、`mesh_avg_element_quality`、`mesh_max_skewness`、`mesh_max_aspect_ratio`、`mesh_max_jacobian_ratio` 并入 metrics；`quality_gates` 只在显式给出时与 `config/mesh_defaults.yaml` 的 `structural` 段默认值合并后评估并强制（不过则 run-case `failed`，error 含「网格质量门槛未通过」）。`mesh_extra.json` 进入 manifest 证据清单。
- **15 个求解模板统一网格段（`ansys/mesh_script.py`）**：新增 IronPython 2.7 兼容的共享 `render_mesh_block` / `MeshOptions`；15 个求解 setup 模板统一引用；无 options 时输出与旧内联网格段一致（`UseAdaptiveSizing=False` + `ElementSize` + `GenerateMesh()`），`explicit` 时附加 element order / growth rate / 曲率捕获 / body·face local sizing 与 `mesh_extra.json` 质量探针。`mesh_options` 经 `render_*_setup(..., mesh_options=...)` 传入。
- **`mesh-convergence`（门 2 选项 D，新模块 `src/cae_auto/convergence.py`）**：`mesh-convergence <case.yaml> --run-id <id> [--run-root DIR] [--inventory PATH] [--sizes 2.8,2.0,1.43] [--levels 3] [--factor 1.4] [--tolerance 0.05] [--element-size-mm 2.0] [--timeout-s 1800] [--setup-timeout-s 600]`。要求 `mesh.decision == convergence` 且能找到 `observed_inventory.json`（`--inventory` 优先，缺省自动查 case 同目录或 study 的 `02_inventory/observed_inventory.json`；否则拒绝退出码 2）。`--sizes` 必须 2..5 档且严格递减。每档尺寸在 `<run-root>/<case_id>/<run-id>/level_cases/level_<i>.yaml` 写 level case（复制原 case；`mesh` 改为 `{decision: explicit, global_size_mm: <该档>}`；相对 `model.file` 改写为绝对路径），逐档调用 `run_case`（run_id 加 `_L<i>` 后缀）；比较各成功档共有的有限数值指标、报告相邻档相对变化，**最细相邻两档**最大相对变化 ≤ tolerance 才 `converged=true`（否则 false；无法判定为 null 且整体 `status: failed`）。产物 `convergence_result.json`（`sizes_mm`、`runs`、`comparisons`、`finest_pair`、`finest_pair_max_relative_change`、`converged`、`note`、`error` 等）与 `convergence_report.md`。退出码 0 成功 / 1 失败（含无法判定）/ 2 拒绝。只对比网格变化下指标是否稳定，**不构成物理验证/验收**。
- **文档**：`docs/GEOMETRY_OPTIMIZATION.md` 整篇重写为门 1 + `start-case` + study 权威说明；`SKILL.md` frontmatter description、版本行、步骤 0 重写并新增步骤 1（手动点选面 + 门 2 + `mesh-convergence` + `--study`/`study-status` + 退出码速查）、能力表/代码结构/操作纪律同步；`docs/MESHING.md` 新增 §9 `case.mesh` 契约与 §10 `mesh-convergence`，修正「未把网格回灌 run-case」旧描述；`docs/USER_INPUT_GUIDE.md` 两个决策门与工作流更新；`docs/WORKFLOW_CHAINS.md` 扩展点同步；`README.md` 版本/目录/命令/边界同步；`templates/user_case_full_template.yaml` 新增 `mesh` 块注释示例（默认 `decision: ask`）。

### Changed — 流程与文档口径

- 流程从「门 1 几何前处理（case 级 `geometry_optimization` + `prepare-case` 派生 case）→ 边界条件 → 求解」改为「**门 1（模型级，`start-case`）→ 边界条件（在最终几何上由用户手动点选面）→ 门 2（case 级 `case.mesh`）→ `run-case` / `mesh-convergence` → `study-status`**」。
- 边界条件不再有 v0.9.0 的自动保护区与选择器重映射：`start-case` 在最终几何上盘点一次，Agent 把 `observed_inventory.json` 的面清单（`id`/`area_raw`/`centroid_raw`/`surface_type`，圆柱面另有 `radius_raw`/`axis_point_raw`/`axis_direction_raw`）给用户，由用户手动指定 face id 写进 `selection_rules` 的 `face_ids`（或沿用 `body_extreme_centroid`/`body_ids`/`body_name`）。**v0.9.1 不提供按几何特征自动选面的新规则，也没有 inventory `normal_raw` 面法向字段。**
- `mesh-structural` / `mesh-thermal` 保留原样，定位改为**预览/评估（不求解）**：不消费 `case.yaml`（独立 mesh spec）；精细网格求值走 `case.mesh`。
- 骨架 `case.yaml` 的 `mesh.decision` 为 `ask`、`model.file` 指最终几何；补全前不满足 CaseSpec 必填项属于正常。

### Live verification

2026-12-21 真机（ANSYS 2025 R2 / v252；运行目录在 `G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\`，不入库）：

- **`start-case`**：`skip`（`cases/_benchmarks/bolt_cover_case/input/bolt_cover_case.step`）与 `optimize --mode structural`（`subskills/sim-geom-opt/examples/models/cavity_cover_assembly.step`）各跑通。optimize 26→22 面（removed 4），`final.step` 与 `02_inventory/observed_inventory.json` 的 `model_sha256` 一致；`study-status` 对两个 study 均报 `ok`、无 stale。
- **`run-case`（explicit + body 局部加密 + quality_gates）**：派生 `bolt_cover_mesh091`（2.0 mm 全局、body 0 尺寸 1.2 mm soft、门槛放宽至 0.05/0.30/0.98/50/100）→ `succeeded`，`mesh_nodes=59793`、`mesh_elements=12636`、`mesh_min_element_quality=0.4897`、`mesh_avg_element_quality=0.9540`、`mesh_max_skewness=0.610`、`mesh_max_aspect_ratio=6.37`、`mesh_max_jacobian_ratio=3.18`、`mesh_quality_gates_passed=true`；力学结果 `max_total_deformation_m=1.7110e-5`、`max_equivalent_stress_Pa=32.12 MPa`、`reaction_total_N=1000.0`（位移与 v0.8.0 螺栓基准一致）；生成的 `mech_setup.py` 含 `CAE_MESH_CONTROLS_APPLIED` + `mesh.AddSizing()`，运行目录有 `mesh_extra.json` 且进入 manifest 证据清单。
- **`mesh-convergence`**：派生 `cantilever_conv091`（`rectangular_cantilever` 基座，`mesh.decision=convergence`），2 档 2.366 / 1.690 mm 均 `succeeded`；排除 `mesh_` 网格统计后比较 `max_equivalent_stress_Pa`（相对变化 10.5%）、`max_total_deformation_m`（0.035%）、`reaction_total_N`（0）；最细相邻档最大相对变化 0.1054 > 0.05 → `converged=false`（如实报未收敛：两档均粗网格、应力未稳）。首次真机暴露出“`mesh_*` 网格统计随加密必然变化却参与收敛比较”的问题，已修复（`mesh_` 前缀不参与判定）并加单测后复跑。

### Fixed — 审查修复（2026-12-21 增量）

- **链式路由 `case.mesh` explicit 生效**：`run_modal_shock_linked` / `run_thermal_structural_coupled` / `run_thermal_static_chain` 增加 `mesh_options` 参数并透传给内部 `render_*_setup`；`run_case` 三条链式分支（`response_spectrum_srs` / `thermal_structural_one_way` / `thermal_static_chain`）传入 `mesh_options`，并在拿到 batch 后校验实际落盘 `mech_setup.py` 含 `CAE_MESH_CONTROLS_APPLIED`（缺失即 fail-closed 判 `failed` 并写 manifest）。修复前三条路由的 explicit 网格设置被丢弃、求解后因缺 `mesh_extra.json` 报错。
- **study 目录 inventory 自动定位**：`run-case --study`/`plan` 在未显式给 `--inventory` 时自动使用 `<study>/02_inventory/observed_inventory.json`（`plan` 新增 `--study`；不带 `--study` 但 case 位于 `<study>/03_case` 且 `study.json` 存在时也自动识别）；`mesh-convergence` 新增 `--inventory` 并同样自动识别 study 布局；`--inventory` 显式路径始终优先。
- **`mesh.quality_gates` 契约校验**：`MeshSpec` 在加载阶段即校验范围/有限性（`min_element_quality`/`min_average_element_quality`/`max_skewness` ∈ [0,1]；`max_aspect_ratio`/`max_jacobian_ratio` ≥1；`require_mesh_nonempty` 为 bool），越界值 `plan`/`run-case` 退出码 2，不再出现求解跑完后才抛 `ValueError` 留下无 manifest 产物；`_apply_mesh_extras` 对门槛合并/评估异常返回 error（「网格质量门槛校验/评估失败…」）而非抛出，`run-case` 判 `failed` 并写 manifest。
- **曲率角度依赖**：`mesh.curvature_normal_angle_deg` 必须同时 `capture_curvature: true`，否则契约拒绝（不再被生成脚本静默忽略）。
- **`mesh-convergence` `--sizes` 与无法判定语义**：`--sizes` 必须 2..5 档、有限正数且严格递减，`levels_requested` 记录实际档数；成功档不足两档或缺少公共有限数值指标时 `converged: null` 且整体 `status: failed`（CLI 退出码 1），不再以 `succeeded` 退出 0。
- **`start-case` 失败清理**：`create_study_dir` 成功后任一步失败（含优化器拒绝/超时、盘点失败、写文件异常）都会先清理本次新建的 study 目录再重抛；已存在的 study 目录保持拒绝且不删除，同一 `study-id` 可直接重试。
- **测试与路径**：新增 `tests/unit/test_bugfix_mesh_contract.py`、`tests/unit/test_bugfix_study_cli.py` 并扩充 `test_mesh_contract.py`/`test_mesh_gate.py`/`test_study.py`/`test_convergence.py`；`test_runner_rejects_existing_or_non_ascii_dir` 改用 `tmp_path` 下中文目录解除对本机 `G:\测试文件` 联接的环境依赖；`config/defaults.yaml`、`tests/unit/test_contract.py`、`cases/_benchmarks/rectangular_cantilever/run_benchmark.py` 的默认运行路径与代码/文档迁移同步。
- **验证**：修复后全量 `tests/unit` **3161 passed, 0 failed**（本轮未启动真实 ANSYS/Workbench，未做真机求解验证；离线证据脚本 `repro_study_inventory.py` / `repro_mesh_routes.py` 已回归）。

### Offline tests

- 全量 `tests/unit`：**3082 passed, 1 failed**（唯一失败为预先存在的环境问题 `tests/unit/test_thermal_static_chain.py::test_runner_rejects_existing_or_non_ascii_dir`：`G:\测试文件` 现为目录联接，`Path.resolve()` 后成纯 ASCII；与本版无关）。
- 新增：`test_mesh_contract.py` 11、`test_mesh_gate.py` 10、`test_mesh_script.py` 10、`test_study.py` 33、`test_convergence.py` 33（32 + `mesh_` 统计排除 1）；删除 v0.9.0 的 `test_case_preparation.py` 26 条。

### Scope limits / 未验证

- 未实现/不在本版范围：`face_query` 选择器（按几何特征自动选面）与 inventory 面法向字段 `normal_raw`；工程验收判据（收敛/门槛只做数值与质量门槛判断，不签发验收结论）；子技能/Workbench 等冷启动复用与常驻服务优化；CAD 面名（模型命名面）选面。
- `mesh-convergence` 的 level case 只保留 `decision: explicit` 与 `global_size_mm`，原 case 的 `refinements` / `quality_gates` 不会带入；它不接 `--study`、不写 `study.json`。
- `run-case --study` 只登记 run 与更新 `mesh_gate`，不刷新 `study.json` 中记录的 `case.sha256`（手动改 `case.yaml` 后 `study-status` 会报 `case_changed`，旧 runs 标 stale，需重建 study 或手动更新哈希记录）。
- `start-case --decision optimize` 不传 `--mode` 时固定传 `structural`；若 `--config` 的 YAML 里写了其它 `mode`，必须同时传匹配的 `--mode`，否则子技能拒绝（退出码 2）。结构模式无 `protected_regions` 时子技能自动保守（不删小孔/小凸台）。
- 质量门槛默认值是 `config/mesh_defaults.yaml` 的 `structural` 段工程初值（0.30 / 0.70 / 0.85 / 5.0 / 10.0 / true），不是产品验收标准；`quality_gates` 只在显式给出时评估。

## [0.9.0] - 2026-12-20

### Added — 几何前处理决策门（`geometry_optimization` 块 + `prepare-case`）

仿真流程跑到几何前处理（`optimize-geometry` / 子技能 `subskills/sim-geom-opt`）这一步时必须停下来让用户选择"不优化 / 优化·保守 / 优化·精细"，不再是可以被悄悄略过的"可选步骤 0"。入口与问法模板见 `SKILL.md` 步骤 0；字段、产物与失败处理见 `docs/GEOMETRY_OPTIMIZATION.md`。

- **契约（`contract/models.py`）**：新增可选顶层块 `CaseSpec.geometry_optimization`（`GeometryOptimizationSpec`）：`decision: ask|skip|optimize`（默认 `ask`）、`mode`、`config`、`source_model_sha256`、`prepared_model_sha256`。未声明该块的 case 行为零变化；`classify_case`、scope guard 与 workflow 规划均不受影响。
- **门控（`pipeline.py` / `cli.py`）**：`plan` 输出新增 `geometry_optimization_gate`（是否声明、当前决定、是否待决策、推荐模式、可选项、提示）；`decision=ask` 时写入 blockers、`one_shot_supported=false`，CLI 以**退出码 3** 结束。`run-case` 对 `decision=ask` 直接拒绝（退出码 2，发生在读取 inventory 与任何求解器启动之前），并校验派生 case 的 `prepared_model_sha256` 与当前模型一致，避免"选了优化却拿原始模型求解"被静默放过。
- **`prepare-case`（新命令，新模块 `src/cae_auto/case_preparation.py`）**：执行用户的决定（`--decision skip|optimize`；case 为 `ask` 时必填且必须来自用户），产出可直接 `plan` / `run-case` 的派生 case；源 case 与原始 STEP 不被修改。
  - `skip`：纯离线固化决定、路径绝对化；已有且指纹一致的 inventory 带到派生目录。
  - `optimize`：源 inventory（复用指纹一致者，否则自动生成一次）→ 解析全部面目标（载荷 / 约束 / 热源 / 对流 / 谐响应与瞬态激励 / 拓扑排除区）与螺栓孔面，任一解析不了即拒绝 → 每个关键面一个球形保护区（半径 `max(50 µm, 1% × √(A/π))`，类型按角色翻译，所有模式通用的 `critical` 兜底），与用户 YAML 合并（用户配置原样保留，同名自动区加序号）→ 调用 `optimize-geometry` → 对优化后的模型强制重新 `inventory` → 选择器重映射：`face_ids` 按"质心 + 面积"（质心 1 µm、面积相对 1e-4，按模型单位换算）唯一匹配才改写；`body_extreme_centroid` / `body_ids` / `body_name` 重新解析并与原结果比对；螺栓手工孔面同步改写并在新 inventory 上重新匹配；`lost` / `ambiguous` / `merged` 一律失败 → 写出派生 case 与 `preparation_result.json`。
  - 失败语义：预检错误退出码 2（未做任何改动）；已优化但结果不可用退出码 1，派生 case 被改回 `decision: ask`（`run-case` 继续拒绝），优化后的 STEP、新 inventory 与结果报告保留在 `<run-root>\<case_id>\prepare_<run_id>\`。
- **文档**：`SKILL.md` 步骤 0 改写为决策门（门控行为表、问法模板、执行命令、失败处理），description 与版本行同步；`docs/GEOMETRY_OPTIMIZATION.md` 重写；`docs/USER_INPUT_GUIDE.md`、`README.md`、`templates/user_case_full_template.yaml`（默认 `decision: ask`）同步。
- **Tests**：新增 `tests/unit/test_case_preparation.py` 26 条，全部离线（假的优化器与盘点器，不启动 Workbench）：契约与门状态、`plan` / CLI 退出码、`run-case` 两道防线、skip 路径、optimize 的重映射 / 用户配置合并 / 源 inventory 自动生成 / 螺栓孔保护与复核、四种匹配状态、全部失败路径、CLI 退出码。主 `tests/unit`：**3011 passed，1 failed**——失败项 `test_thermal_static_chain.py::test_runner_rejects_existing_or_non_ascii_dir` 是环境问题（测试硬编码 `G:\测试文件\...` 期望它为非 ASCII 路径，该路径现在是指向 `G:\AI\04_tests` 的目录联接，`Path.resolve()` 之后变成纯 ASCII），与本版改动无关，本版未处理。
- **Scope limits / 未验证**：**未做真机端到端验证**（Workbench 盘点 + OpenCascade 去特征 + 重映射的完整链路只用假的优化器与盘点器离线覆盖）。重映射依赖两个尚未被真机证实的假设：未受影响的面在优化前后质心 / 面积保持一致；ANSYS inventory 的质心与 OCP 的面包围盒处于同一坐标系与单位。自动保护区只覆盖关键面自身；结构模式只要存在保护区，子技能就会启用删小孔 / 小凸台。子技能 `sim-geom-opt`（v0.1.2）本身未改动；单独运行 `optimize-geometry` 的行为不变。

## [0.8.0] - 2026-12-20

### Added — simplified beam bolt connections (single-material static_loads)

For bolted assemblies such as a power-supply cavity + cover: no thread geometry and **no bonded contact between the mating faces**; each screw is one circular `Beam` connecting a coaxial cylindrical hole face on the reference part to one on the mobile part, representing only the relative force/load-path relationship. Full guide: `docs/BOLT_CONNECTIONS.md`; template: `templates/bolt_connection_template.yaml`; live fixture: `cases/_benchmarks/bolt_cover_case/`.

- **Contract (`contract/models.py`)**: `BoltSpec` extended for `connection=beam` — `effective_diameter_mm`, `material` (default `304不锈钢`), optional `material_properties` (E/nu/rho), `reference_body`/`mobile_body` selectors, optional manual fallback `reference_face_ids`/`mobile_face_ids` (one per side), `scoping: direct|remote_deformable`. `preload_N` is rejected for v1 beam by the resolver.
- **Inventory geometry (`ansys/inventory.py`)**: each face now records `surface_type`; cylindrical faces also record `radius_raw`, `axis_point_raw` and `axis_direction_raw` (seam-vertex difference with point/normal fallback). Existing inventory hashes remain unchanged.
- **Auto hole matching (`planning/bolts_resolver.py`)**: resolve bolt position (mm→model raw units), axis and nominal diameter to exactly one coaxial cylindrical hole on each specified body; tolerances: 0.5 mm perpendicular distance, 3° axis angle, radius 0.55–1.45× nominal radius. Zero/multiple candidates, reused hole faces, missing geometry metadata or old inventory fail with candidate/face details; manual face-ID override works even on old inventory. Bolt bodies must be covered by the material targets.
- **Screw material**: default **304 stainless steel** imports `BOLT_304_STAINLESS` via MatML (E=193 GPa, nu=0.30, rho=7930 kg/m³; aliases 304/SUS304/304SS/etc.). Change anytime by: another alias; `material` + `material_properties` (imported as `BOLT_MAT_nn`); or an existing model material name (printable ASCII) without properties. Beam material is read back and verified.
- **Mechanical template (`ansys/mechanical_static_loads.py`)**: optional bolt block creates the beams after the normal single-material override; imports bolt materials (`bolt_materials.xml`, included in RunManifest); **suppresses auto ContactRegion objects between each bolt's reference/mobile bodies** and records before/after state; `results.json` includes `bolts`, `bolt_count`, `bolt_materials_import`, `contact_suppression`. With no bolts, existing static_loads behavior is unchanged (`bolt_count=0`).
- **Readback (`ansys/static_readback.py`)**: when setup results contain bolts, verifies after Update that each Beam still exists/unsuppressed, material/body/location IDs match, and that contacted bolt-interface faces remain suppressed; otherwise fails closed.
- **Pipeline (`pipeline.py`)**: `classify_case` routes single-material static cases with `bolts[].connection=beam` to `static_loads` (other connections/routes/multi-material explicitly rejected with 螺栓 message); `_resolve_static_loads_for_case` combines base setup + bolt bundle; preview/plan validate bolt holes and report `bolt_resolution`; evidence adds `bolt_materials.xml`; metric summary includes `bolt_count`; route evidence checks bolt count/list consistency.
- **Live verification (ANSYS 2025 R2 v252, fixture 60×40 mm aluminum base 10 mm + cover 4 mm, four coaxial holes, 1000 N down, 2 mm mesh)**:
  - default 4×M4 beam bolts, 304 SS: max total deformation `1.710995e-5 m`, max equivalent stress `3.211707e7 Pa`, reaction `1000.00000004 N`; 4 Beams read back material `BOLT_304_STAINLESS`, radius `0.002 [m]`, one auto Bonded `ContactRegion` suppressed `False→True`; manifest verified, readback OK. Run: `G:\ansys_work\cae_auto\cases\bolt_cover_case\boltlive01`.
  - same bolts changed to TC4 (E=114 GPa, nu=0.34, rho=4430): max deformation `1.842233e-5 m`, stress `3.074652e7 Pa`, beam material readback `BOLT_MAT_01`. Run: `G:\ansys_work\cae_auto\cases\bolt_cover_custom\boltlive01`.
  - bonded-face baseline (no bolts, auto Bonded contact kept, same material/load): max deformation `1.178542e-7 m`, stress `1.201319e6 Pa` — about **145× stiffer** than the beam-bolt model, confirming the motivation for this mode. Run: `G:\ansys_work\cae_auto\cases\bolt_cover_bonded\bonded01`.
- **Tests**: main `tests/unit` **2986 passed** (includes new `test_bolts_resolver.py`); subskill `sim-geom-opt` 83 passed unchanged. Inventory fixture: `cases/_benchmarks/bolt_cover_case/observed_inventory.json` (generated live via run `boltin03`).
- **Scope limits**: v1 only single-material `static_loads` and `connection=beam`; no preload (`preload_N` rejected), no thread contact/friction/slip/nonlinearity, no multi-material or workflow/dynamic-chain bolts, single cylindrical face per side, automatic matching requires full cylindrical hole faces (manual face IDs fallback available).

## [0.7.1] - 2026-12-19

### Fixed — audit remediation (merged from three 2026-12-19 review reports)

Full item-by-item verification, decisions and deferred list: `docs/AUDIT_REMEDIATION_2026-12-19.md`.

- **Scope gates (H-01/H-02)**: `classify_case` now rejects any top-level input block not consumed by the selected route (bolts/requested_metrics uniformly rejected); the seven older resolvers share `planning/scope_guard.py::unsupported_top_level_fields`; `plan_workflow` adds field-level scope checks (transient `method=msup` + damping + history end ≤ `end_time_s`, thermal chain single source/ambient/convection and k+cp pair, SRS positive axis/positive spectrum, harmonic pressure phase=0, static-fatigue rejects vibration-only fields); SRS workflow now accepts grade-only material like its resolver; `preview_case`/`plan` accept `--element-size-mm` (plan exit code unchanged).
- **Contract defaults (H-03/M-22)**: `TransientStructuralSpec.method` now defaults to `msup` (`direct` is still rejected by the resolver with its detailed message); transient history must end at or before `end_time_s`. Harmonic single-frequency range is intentionally kept (existing contract test + no live-solver rejection evidence).
- **Solver/readback fail-closed gates (H-04..H-08, H-15, M-01, M-02, M-13, M-14, M-18, M-19, M-21)**: five setup templates verify analysis/Solution/result `Solved` + non-empty metrics after solve; readbacks for static, thermal, materials, modal/RV/SRS, prestressed, bolts and thermal-structural now require Solved analyses/solutions, result count > 0 and non-empty metrics (probe results get separate keys so they cannot overwrite global results); topology gates exact PercentageToRetain/DefineBy/ObjectiveType/max_iterations and propagates `EvaluateAllResults` failures; harmonic readback validates only requested outputs and requires `Amplitude=True`; dynamic readbacks use the saved DATA objects instead of first-by-type lookup; journal writes `DONE` only when readback status is OK without error markers and kills children in `finally`; fatigue/topology copy solver logs (`solve_out_fatigue.txt`, `solve_out_topology.txt`, topology also `solve_out_static.txt`).
- **State/validation hardening (M-03/M-15/M-16/M-17/M-20)**: all setup results write `setup_complete="1"`/`readback_status`; readback state keys checked by pipeline; fatigue S-N readback limited to the unique active-body material; multi-point temperature-dependent material tables are rejected explicitly instead of silently overwriting only point 0; thermal analysis detection uses `PhysicsType` instead of `hasattr(AddHeatFlow)`. Volume-vs-live and material unit semantics remain deferred for live Mechanical validation.
- **Pipeline, CLI, manifest & inventory (H-10, H-11, M-04..M-09, M-23, L-12)**: relative `--run-root` resolved; case/inventory bytes frozen before parsing with re-checks before solver launch; inventory hash binds pre-run source hash + staged copy + post-run source hash; manifest verification failure downgrades outcome/exit status in pipeline and mesh runners; CLI prints structured errors for solver-busy/timeouts/OS errors and validates positive integer timeouts / finite positive element size; `--output`/existing outputs are protected and all JSON outputs are atomic; mesh multi-level transport failures never report succeeded; mesh CLI separates manifest/runtime errors (exit 1, failed outcome) from input rejection (exit 2); mesh quality metric errors are fail-closed; YAML merge keys work in both contract and mesh loaders; RST reader honors `component_order`; SolverLease reclaims old corrupt locks and releases only its own lock without masking exceptions; legacy `scripts/core/solver_lock.py` rewritten with owner tokens.
- **Geometry subskill & legacy scripts (report-2 M10/M11)**: sim-geom-opt baseline-volume validation, per-group OCC exception isolation, solid deduplication, protected-zone conservative checks, atomic output verification, output-suffix early check, iteration-limit residual reporting, fillet/whole-circle thresholds, config falsy-protection errors, healing reporting, global baseline bbox, stdout suppression fixes; MAPDL smoke picks real end faces and asserts non-zero finite displacement; probe_env honors ANSYS252_DIR and exits non-zero on failures; config_loader/geo_check/logging_setup/units/probe_aedt/smoke_mech/solver_lock fixes; benchmark geometry generators validate volumes and refuse silent overwrite; inspect refuses to overwrite its input.
- **Docs/templates/packaging**: v0.7.0 templates/docs sync plus new 5 CaseSpec templates, MIT `LICENSE`, pyproject extras alignment — see the "Documentation, templates, packaging & license (2026-12-19)" subsection under `[0.7.0]` below (delivered in this same release). Reusable templates parse against the contract; benchmark cases/reports remain in the external evidence folders, not copied/fabricated.
- **Tests**: main repo `tests/unit`: **2969 passed, 7 warnings** (was 2749; new audit regression suites: `test_audit_ansys_gate.py`, `test_audit_mesh_post.py`, `test_audit_pipeline_routing.py`, `test_audit_pipeline_runtime.py`, `test_audit_pipeline_geometry.py`, `test_audit_planning_contract.py`, `test_audit_scripts.py`). sim-geom-opt: **83 passed** (was 61; added `tests/test_audit_regressions.py`). No live ANSYS/Workbench run was executed for this release; live-only checks are explicitly listed as deferred in `docs/AUDIT_REMEDIATION_2026-12-19.md`.

## [0.7.0] - 2026-12-19

### Added — new single blocks and workflow chains (phased plan, partial delivery)

- **Harmonic Response (`harmonic_response`, standalone + `modal → harmonic_response` workflow wrapper)**: new `HarmonicResponseSpec` contract (`method=msup`, single harmonic force/pressure excitation, linear frequency sweep, explicit damping); new `ansys/harmonic_response.py` generator and `planning/harmonic_resolver.py`. v252 facts: template `"Harmonic Response"` has an `AnalysisType="Harmonic"` analysis; `Model.AddModalAnalysis()` + `InitialCondition.ModalEnvironmentHarmonicIC = modal` links MSUP; fixed support lives on Modal; `RangeMinimum/RangeMaximum/SolutionIntervals`, `DampingRatio`, force Components/PhaseAngle and pressure Magnitude are writable; results read `Maximum/ReportedFrequency` with `Amplitude=True`. Pressure non-zero phase and force direction are explicit scope limits (force applied along +Y).
- **Transient Structural (`transient_structural`, standalone + `modal → transient_structural` workflow wrapper)**: new `TransientStructuralSpec` contract (v1 only `method=msup`; direct method explicitly rejected because v252 template's `SolutionMethod` is read-only `ModeSuperposition`); time-history force/pressure excitation via tabular field inputs; `StepEndTime/TimeStep/ConstantDampingRatio` etc. new `ansys/transient_structural.py` + `planning/transient_resolver.py`. FixedSupport must remain only on the linked Modal (adding one to Transient triggers UnderDefined); readback requires `CalculateTimeHistory=True` results.
- **Fatigue (`static_structural → fatigue`, route `static_fatigue`)**: new `FatigueSpec` contract (StressLife, required user S-N curve ≥2 points, loading type, stress component, scale factor), new `ansys/fatigue_static.py` + `planning/fatigue_resolver.py`. True v252 FatigueTool workflow verified: `Solution.AddFatigueTool()`, S-N curve table write via `RemoveRows` (inclusive end row) + `SetDoubleData`, FatigueTool settings readback (StressLife/FullyReversed/SignedVonMises/FatigueStrengthFactor/ScaleFactor/InfiniteLife), Life/Damage/SafetyFactor results. Note v252 result texts carry a misleading `[Pa]` suffix; numeric fields have semantic units cycles/damage/-. `IRONPYTHON_FATIGUE_HELPERS` is available for future upstream harmonic/transient/RV fatigue integration.
- **Topology Optimization (`static_structural → topology_optimization`, route `static_topology_optimization`)**: new `TopologyOptimizationSpec` contract (TopologyDensity/SIMP, design region body selector, exclusion face selectors, objective minimize_compliance/minimize_mass/minimize_volume, volume or mass fraction, member-size min/max, smoothing/export_stl flags, max iterations), new `ansys/topology_static.py` + `planning/topology_resolver.py`. v252 facts: `model.AddTopologyOptimizationAnalysis()` + `topo.TransferDataFrom(static)` auto-creates a default Objective + MassConstraint + OptimizationRegion; must reuse the existing Objective/worksheet and delete default MassConstraint before adding VolumeConstraint; `PercentageToRetain` requires `DefineBy=Constant`; region `BoundaryCondition=AllLoadsAndSupports`, `OptimizationType=TopologyDensity`; `TopologyDensity` readback gives Original/Final Volume/Mass, Percent*, IterationNumber, Min/Max. Member-size maximum must satisfy ANSYS mesh-dependent lower bound (~4.4×max element radius; 2mm mesh required ≥10.18mm in the benchmark). v1 only `minimize_compliance` + volume constraint real-verified; `Smoothing.Evaluate` and `ExportStl` are currently WARN-only (not evaluated / unavailable on TopologyDensity) — no STL/preview is fabricated.
- **Thermal→structure base chain (`steady_thermal → static_structural`, route `thermal_static_chain`)**: new `ansys/thermal_static_chain.py` + `planning/thermal_chain_resolver.py`, generalizing the verified `thermal_structural_one_way` prototype to existing steady-thermal inputs + static force/pressure/gravity. Unified material card overrides E/nu/rho/k/cp in shared Engineering Data and verifies readback (CTE α stays imported model default and is recorded). Two Workbench systems share Geometry/Model/Engineering Data; Workbench `Imported Body Temperature` transfers thermal solution into static (ImportedBodyTemperature Solved); supports fixed faces are both fixed-temperature boundary and structural Fixed Support; thermal source supports body heat / face heat flow / explicit convection targets / adiabatic rest. Unit tests cover more boundary combinations; live benchmark used 10 W body heat + gravity + 20 N tip force.
- **Workflow planner/extensions**: `WorkflowStep.kind` now includes `steady_thermal`, `harmonic_response`, `transient_structural`, `fatigue`, `topology_optimization`; top-level inputs are coverage-checked so unused/missing sections are rejected; new routes wired through `preview_case`/`classify_case`/`_prepare_route`/`_summarize_metrics`/`_validate_route_evidence`. `SRS` now accepts explicit single-material override (same override mechanism) enabling the `modal → response_spectrum_srs` wrapper.

### Live verification (v0.7.0, all under `G:\ansys_work\cae_auto\phase*/...`; evidence copies under `G:\测试文件\` )

| chain | pipeline run | key results (Manifest verified, readback OK, states Solved) |
|---|---|---|
| `static_structural → modal` | `phase1_static_modal/.../r01` | static max disp 9.369746612566844E-05 m, stress 97491749.75439776 Pa, reaction 100.1751253418224 N; 6 modal frequencies 717.5547…8631.0630 Hz |
| `static_structural → modal → random_vibration` | existing chain05 (v0.6.1) kept as baseline | static/RV 1σ etc. unchanged; tests still pass |
| `modal → random_vibration` | `phase1_modal_rv/.../r01` | RV 1σ disp 4.810612153960392E-06 m, stress 1897479.5 Pa; 4× PSD 9.621224307920784E-06 m / 3794959.0 Pa |
| `modal → response_spectrum_srs` | `phase1_modal_srs/.../r01` | SRS max disp 1.2894302869881358E-07 m, stress 45168.44801300805 Pa; explicit material override OK |
| `modal → harmonic_response` | `phase1_harmonic_pipeline/.../r01` | 100 N +Y harmonic force, 20–2000 Hz linear, 20 pts; max total deformation 9.541953152232006E-04 m, max equivalent stress 3.645874187174098E+08 Pa, peak both at 2000 Hz |
| `modal → transient_structural` | `phase1_transient_chain/.../r01` | 0→100 N ramp 0–0.05 s, hold to 0.1 s, dt 0.01 s, ζ=0.02; max deflection 2.546804178759974E-04 m, max stress 101599424.82185549 Pa |
| `steady_thermal → static_structural` | `phase2_thermal_chain/.../r01` | Tmax 53.69605255126953 °C, Tmin 25 °C, Tavg 44.06068327573324 °C; max deformation 6.03955037072637E-05 m; max stress 12485932.429886524 Pa; reaction 20.38128324959076 N |
| `static_structural → fatigue` | `phase3_fatigue_chain/.../r01` | max deformation 9.076288905659517E-05 m, max stress 91770581.07461523 Pa; Life max 1e6 / min 133013.69329213217 cycles; Damage max 7518.022958762175 / min 1000; SafetyFactor max 15 / min 0.5448369119440017 |
| `static_structural → topology_optimization` | `phase4_topology_chain/.../r03` | static distortion 9.369746612566844E-05 m, stress 97491749.75439776 Pa; topology OriginalVolume 4.2250001986E-06 m³, FinalVolume 2.5642999639E-06 m³, OriginalMass 0.0331662516 kg, FinalMass 0.0201297546 kg, PercentVolume 60.6935%, Iteration 8, density 0.001–1.0; volume constraint on design domain (40%) satisfied per `topo.out`; warnings: smoothing/STL export deferred |

### Offline tests

- `tests/unit`: **2749 passed** (2 pre-existing PyVista warnings + 1 benign Pydantic serializer warning in a test) — includes teammate suites `test_harmonic_response.py` (50), `test_transient_structural.py` (54), `test_fatigue_static.py` (69), `test_topology_static.py` (64), `test_thermal_static_chain.py` (37), plus root `test_static_modal_chain.py`, `test_dynamics_workflows.py`, `test_phase2_workflows.py`, `test_phase3_workflows.py`, `test_phase4_workflows.py` and pipeline validation tests.

### Scope limits / not yet delivered from the approved plan

- **Not implemented (explicitly not claimed as supported)**: `static → modal → response_spectrum_srs` (pre-stressed SRS needs Workbench Pre-Stressed Modal link probe); `static → modal → harmonic_response` and `static → modal → transient_structural` (standalone harmonic/transient blocks do not yet accept static prestress); downstream thermal chains `steady_thermal → static → modal → random_vibration/response_spectrum_srs/harmonic/transient`; fatigue from harmonic/transient/random-vibration upstream (helpers exist, combined templates not built); topology criteria chains beyond static (`modal/harmonic/thermal → topology_optimization`) and topology down-stream Design Validation validation chains (not probed); transient `direct` method (blocked by v252 read-only SolutionMethod); harmonic `full` method; pressure harmonic non-zero phase; modal→SRS pre-stress.
- `smoothing`/`export_stl` on topology block currently WARN-only (no smooth geometry/STL generated); topology v1 real-verified objective/constraint only `minimize_compliance` + volume fraction; mass fraction/other objectives only API mapping.
- Independent mesh handoff remains deferred (not touched in v0.7.0); DZ098 formal工况 verification remains deferred.

### Documentation, templates, packaging & license (2026-12-19)

- **Input templates for v0.7.0**: added `templates/harmonic_response_template.yaml`, `templates/transient_structural_template.yaml`, `templates/static_fatigue_template.yaml`, `templates/static_topology_optimization_template.yaml` and `templates/thermal_static_chain_template.yaml` (structurally valid CaseSpec samples aligned with contract/resolvers/tests; placeholder selectors need real inventory IDs). `templates/user_case_full_template.yaml` now carries commented v0.7.0 block examples, clarifies that explicit materials E/nu/rho are required for static/RV/harmonic/transient/fatigue/topology and all workflow chains (steady thermal may opt in to model-default material; SRS accepts optional explicit E/nu/rho; thermal-static chain needs E/nu/rho/k/cp), synchronizes k/cp comments, and splits bolt examples into `bonded_equivalent` (no `preload_N`) vs `beam` (requires `diameter_mm`+`grade`, optional `preload_N`). The earlier audit claim that the bolts sample "simultaneously supplied" `bonded_equivalent` and `preload_N` was a misread: those lines were comments and the YAML value was `bolts: []`.
- **Entry docs brought to v0.7.0**: `SKILL.md` (frontmatter description, scope bullets, baseline-chain section labels, code map, test baseline wording), `README.md`, `docs/USER_INPUT_GUIDE.md`, `docs/WORKFLOW_CHAINS.md` (9 chains, 9 `kind`s, template index, baseline-chain semantics kept as a separate section, SRS explicit-material description corrected) and `docs/MESHING.md` (v0.7.0 doc header; current test baseline points to CHANGELOG; historical 2417 passed kept as dated v0.5.0 baseline). `docs/ANSYS_AUTO_SIMULATION_PLAN.md` gets a v0.7.0 summary entry. Legacy `configs/*.yaml` headers now state they are phase A/B templates for `config_loader.py` self-test, not `run_case`/CaseSpec inputs; `configs/mapdl_steady_thermal.yaml` comment clarifies `heat_gen_w_m3` is volumetric W/m³ while `icepak_steady.yaml` uses total `power_w` W.
- **Packaging & license**: `pyproject.toml` core dependencies stay `pydantic` + `PyYAML`; optional extras now mirror the tested environment — `ansys` (mechanical-core, workbench-core, mapdl-core for the lazy `ansys.mapdl.reader` RST import), `fluent` (ansys-fluent-core, pandas, matplotlib), `test` (pytest) and `dev` (gmsh fixture generator). Added root `LICENSE` (MIT, `Copyright (c) 2026 ANSYS-SKILL contributors`) and SPDX metadata `license = "MIT"` / `license-files = ["LICENSE"]` in `pyproject.toml`. `requirements.txt` remains the pinned full local environment for ANSYS 2025 R2.

## [0.6.1] - 2026-12-18

### Fixed (post-v0.6.0 review findings)

- **Fail-open success gate (`BUG-1`)**: `run_case` now requires `results_after_update.json.readback_status == "OK"`, rejects readback failure markers (`error`/`analysis_error`/`materials_error`), requires all numeric metrics to be present, finite and unit-converted, requires state fields to be `Solved`, and for the prestressed chain requires `setup_complete == "1"` plus final Static/Modal/RV analysis and solution states `Solved`. Invalid/failed evidence produces a `failed` outcome, empty metrics and a failed stage/manifest instead of `succeeded`. `workbench_batch` journal no longer writes `DONE` when the readback result file did not arrive; all readback templates (`static_readback.py`, `materials_import.py`, `mechanical_thermal.py`, `material_thermal_props.py`, `mechanical_bolts.py` plus the existing ones) now emit top-level `readback_status: "OK"|"FAIL"` (with `error` on failure).
- **Explicit mesh size was ignored (`BUG-2`)**: all 9 solver setup templates (`mechanical_static_loads`, `mechanical_static`, `materials_import`, `mechanical_thermal`, `modal_random`, `modal_shock`, `thermal_structural`, `prestressed_modal_random`, `mechanical_bolts`) now set `mesh.UseAdaptiveSizing = False` before assigning `ElementSize`, then re-read `UseAdaptiveSizing` (must be `False`) and `mesh.ElementSize` after `GenerateMesh()` and compare the parsed mm value with the requested mm value (raise on mismatch/unparseable). Results record `mesh_element_size_mm` (actual), `mesh_element_size_requested_mm`, `mesh_element_size_readback` and `mesh_use_adaptive_sizing_readback`. This fixes the previously silent ignore of `--element-size-mm` on v252.
- **Preview/plan mismatch (`BUG-3`)**: `preview_case`'s `one_shot_supported` now requires `blockers == []`; workflow planning rejects explicit `damping_ratio`, non-positive axis directions, non-positive PSD ordinates, non-positive pressure, and unapplied optional material fields (`thermal_conductivity_W_mK`, `specific_heat_J_kgK`, `yield_strength_Pa`, `ultimate_strength_Pa`); preview additionally calls the workflow resolver with the observed inventory so active-body/fixed-face scope errors become blockers instead of false one-shot approval.
- **Unit-dropping metric parser (`BUG-4`)**: metric parsing is unit-aware and converts to SI (length m/mm/cm/um/in→m; stress Pa/kPa/MPa/GPa/N-mm⁻²→Pa; force N/kN/mN→N; temperature C/K→°C) using Mechanical quantity strings such as `"1.2E-2 [mm]"`; unknown units, malformed strings and non-finite values yield `None` and fail run validation instead of being mislabelled. Bare numeric strings remain accepted as already being in the target SI unit.
- **Inventory/model binding (`BUG-5`)**: `run_case` and `preview_case` now check `observed_inventory.json.model_sha256` against the current model file; missing hashes are rejected by default and can only be accepted with the explicit new `--allow-unverified-inventory` CLI flag / `allow_unverified_inventory=True` argument (recorded as unverified), while mismatches are always rejected. All benchmark inventories (and `G:\测试文件\prestressed_rv_case\observed_inventory.json`) were bound to their model SHA-256.
- **Mid-run input mutation (`BUG-6`)**: case and inventory bytes are frozen before any solver starts; post-run `input/case_snapshot.yaml` and `input/inventory_snapshot.json` and their manifest hashes come from those frozen bytes, and `pipeline_resolution.json` records `input_source_changed_during_run` if the source files changed during the run.
- **Lease/timeout/readback robustness (`BUG-7`)**: `SolverLease` now stores a random owner token, releases only a lock it still owns, and recovers stale locks whose same-host recorded PID is no longer alive; `run_workbench_mechanical_batch`, `run_modal_shock_linked` and `run_thermal_structural_coupled` now share one total `timeout_s` budget across lease waiting and process waiting (special-runner `lease_timeout_s` defaults to `None` → capped by `timeout_s`), kill and confirm worker termination, and their journals raise instead of writing `DONE` when the readback result file is missing.
- **Defaults reference alignment (`BUG-8`)**: `config/defaults.yaml` was rewritten as an explicit *reference table* of implemented values (it is **not** loaded by the pipeline; only `config/mesh_defaults.yaml` is loaded by the mesh subsystem): 1% template default damping, 6 modal modes, m/N/Pa/°C active units, no implicit ambient/convection default, and solver facts; `tests/unit/test_contract.py` updated accordingly.
- **Minor**: `modal_random.py` and `prestressed_modal_random.py` material override now inspects only active-body materials (suppressed bodies with other material names no longer cause a false rejection); `equivalent_stress_type` in results is updated after solve to the real kind (`EquivalentStressPSD`).

### Validation (v0.6.1)

- Full offline suite: `tests/unit` **2457 passed**, 2 pre-existing PyVista deprecation warnings (log archived at `G:\测试文件\结果\unit_tests_v061.log`), including new `tests/unit/test_pipeline_validation.py` (fail-open readback/metric fault injection, unit conversion, plan/preview mismatches, inventory binding, pre-run snapshot freeze) and expanded `tests/unit/test_runtime.py` (15 tests).
- Live chain05 (`G:\测试文件\prestressed_rv_case\run_test.py chain05`, run dir `G:\ansys_work\cae_auto\cases\prestressed_rv_case\chain05`): `succeeded`, `manifest_verified=true`, `tool_version=0.6.1`; all three analyses `Solved`; `readback_status=OK`; `mesh_use_adaptive_sizing_readback=False`; `mesh_element_size_readback="0.002 [m]"`; static stage matches live standalone static-loads `audit01` exactly (`9.369746612566844E-05 m`, `97491749.75439776 Pa`, `100.1751253418224 N`). RV 1σ: `4.855186944041634E-06 m` / `5419633.25 Pa`; 4× PSD: `9.710373888083268E-06 m` / `10839266.5 Pa` (2.000× RMS). Modal frequencies (Hz): 717.5547, 1756.1713, 4105.3374, 4546.7123, 8253.5308, 8631.0630; solver log confirms `PRESTRESS EFFECTS INCLUDED ... YES`.
- Live legacy static loads `audit01` (`G:\ansys_work\cae_auto\audit_v061\cantilever_loads_case\audit01`): `succeeded`, `manifest_verified=true`, `tool_version=0.6.1`, same mesh readback (`UseAdaptiveSizing=False`, `0.002 [m]`) and `readback_status=OK`.
- Live legacy random vibration `auditrv01` (`G:\ansys_work\cae_auto\audit_v061\cantilever_modal_rv_case\auditrv01`): `succeeded`, `manifest_verified=true`, `tool_version=0.6.1`, mesh readback (`UseAdaptiveSizing=False`, `0.002 [m]`), `readback_status=OK`, modal/spectrum `Solved`; RV 1σ `4.810612153960392E-06 m` / `1897479.5 Pa`, 4× PSD `9.621224307920784E-06 m` / `3794959.0 Pa`. Evidence copies: `G:\测试文件\结果\audit_static01\`, `audit_rv01\`.
- Important: chain05 supersedes v0.6.0 chain03. In chain03 the explicit 2.0 mm size was silently ignored by adaptive sizing; with the fix actually applied, the chain numbers changed (+1.27% static displacement, +1.90% static stress, +0.59% RV displacement, +0.54% RV stress). Use chain05 as the v0.6.1 benchmark; see `reports/G6_prestressed_modal_random.md`.

### Known limitations

- The chain scope is unchanged: only `static_structural → modal → random_vibration`, single material with explicit E/ν/ρ, single active body, single fixed support, force/pressure/gravity only, positive X/Y/Z base PSD, no bolts/thermal/shock/requested_metrics; other chains/DAGs are rejected by `plan`.
- Damping remains template-default 1% (not parameterised), modal basis 6, mesh default 2.0 mm; no mesh independence/convergence study; multi-body/contact assemblies remain unverified.

## [0.6.0] - 2026-12-18

### Added

- Declarative multi-stage `workflow` input (`WorkflowStep`: `id`, `kind`, `depends_on`) for a linear task chain. v0.6.0 planner (`planning/workflow.py`) accepts only `static_structural -> modal -> random_vibration` and explicitly rejects branches, non-linear dependencies, uncovered top-level inputs and unsupported fields (`thermal`, `coupling`, `shock`, `bolts`, moments, `requested_metrics`, multi-material / no explicit properties).
- New route `static_prestressed_modal_random_vibration` in `plan` / `classify_case` / `run-case`; `plan` now reports `workflow_plan` with ordered steps. Existing single-family routes are unchanged when `workflow` is absent.
- Resolver `planning/prestressed_modal_random_resolver.py`: reuses the verified static-loads and modal-random resolvers on filtered case copies, checks stage consistency (body, fixed faces, element size, E/nu/rho) and records workflow/assumption/audit data.
- Mechanical generator `ansys/prestressed_modal_random.py`: inside the Random Vibration template project creates `AddStaticStructuralAnalysis()` and `AddModalAnalysis()`, links `InitialCondition.PreStressEnvironmentModalIC` (Static -> Modal) and `ModalEnvironmentPSDIC` (Modal -> Spectrum), applies gravity / multiple forces / pressures on Static, solves Static -> Modal -> RV, runs the 4x and 1x PSD linearity stages and writes extended readback evidence.
- Live probe facts: `tests/integration/probe_chain_api.py` (analysis creation + both links succeed on v252) and `probe_chain_fixed_support.py` (a FixedSupport on prestressed Modal or Spectrum stays `UnderDefined`; Static FixedSupport is `FullyDefined` and a PSD BoundaryCondition referencing it is `FullyDefined`). The generator therefore puts constraints on Static only.
- Benchmark `cases/_benchmarks/prestressed_rv_case/` (gravity -Y + 2 tip forces + 20 kPa pressure on a fixed cantilever; +Y base PSD 0.01 g^2/Hz from 20 to 20000 Hz). User-facing test copy and archived evidence live in `G:\测试文件\prestressed_rv_case\` and `G:\测试文件\结果\chain03\`; the full Workbench run is `G:\ansys_work\cae_auto\cases\prestressed_rv_case\chain03`.
- Offline tests `tests/unit/test_prestressed_workflow.py` (9 tests) and integration driver `tests/integration/run_case_prestressed_rv_benchmark.py`. Full `tests/unit`: **2427 passed**, 2 pre-existing PyVista warnings.
- Docs/template: `docs/WORKFLOW_CHAINS.md`, `templates/prestressed_modal_rv_case.yaml`; updated `SKILL.md`, `README.md`, `docs/USER_INPUT_GUIDE.md`, `docs/ANSYS_AUTO_SIMULATION_PLAN.md`, and `templates/user_case_full_template.yaml`.

### Live benchmark evidence (chain03, 2026-12-18, tool_version 0.6.0)

- `run_case` status `succeeded`, `transport_ok=true`, `manifest_verified=true`; Static, Modal and Spectrum analyses all `Solved` both before readback and after Workbench `Update`.
- Static stage matches the standalone static-loads benchmark exactly: max total deformation `9.25206439764284e-05 m`, max equivalent stress `95671233.86073157 Pa`, reaction total `100.17512902672544 N`.
- Solver log `solve_out_modal.txt` contains `PERTURB: Enabling perturbation analysis with prestressed modal solution.` and `PRESTRESS EFFECTS INCLUDED IF AVAILABLE . . . .YES`. Modal frequencies (Hz): `723.7116231041, 1761.769919560, 4239.853195336, 4532.134380473, 8653.053780371, 9433.730068715` — small shifts vs the un-prestressed default-material reference in `reports/G3_shock_feasibility.md` (723.7238, 1761.8009, 4240.1017, 4531.8362, 8653.0656, 9433.7848).
- Random vibration 1σ: directional deformation max `4.826564691029489e-06 m`, equivalent stress max `5390301.5 Pa`; with 4x PSD scale: `9.653129382058978e-06 m` / `10780603.0 Pa` (2.000x RMS, consistent with the existing linearity check).
- Readback after `Update` confirms links persist: Modal's `InitialCondition` = `Pre-Stress (Static Structural)` (type Static), Spectrum's `InitialCondition` = `Modal (Modal)` (type Modal), PSD `FullyDefined`.
- Earlier successful run `chain02` (started before the `__version__` bump, hence manifest tool_version 0.5.0) produced identical numbers; `chain03` under version 0.6.0 is the canonical run.

### Known limitations

- v0.6.0 only routes the single linear chain `static_structural -> modal -> random_vibration`. `static→modal→SRS`, thermal couplings, random+shock, static+PSD, general DAGs and parallel branches are still rejected by `plan`.
- Chain scope inherits the narrow prototypes: one material with explicit E/nu/rho, one active body, one fixed support, only force/pressure/gravity static loads, positive X/Y/Z base PSD with strictly positive ordinates. Bolts/thermal/shock/requested_metrics/moment are rejected explicitly.
- Fixed support lives on Static only (v252 behavior); damping remains the template default 1% (not parameterised), modal basis 6 modes, mesh default 2.0 mm (`--element-size-mm` can change it). Multi-body/contact assemblies (e.g. separate cavity + cover bodies) are not covered yet.
- The failed first live run `chain01` is retained as evidence: a FixedSupport added to the prestressed Modal stayed `UnderDefined`; `chain02`/`chain03` are the fixed implementation.

### Unchanged

- All v0.5.0 single-family routes, mesh commands, geometry optimisation, manifest/hash flows and scope gates; 2418 prior unit tests still pass.

## [0.5.0] - 2026-12-18

### Added

- Independent mesh-only capability under `cae_auto.meshing`, two separate domain modules (no cross-imports of rules; only `common` and `backends` shared):
  - `mesh-structural`: structural mesh in ANSYS Mechanical (`Static Structural` host; default quadratic; auto/explicit sizing; curvature capture; body/face local sizing) for static, transient, modal, random-vibration/PSD, response-spectrum and topology-optimization pre-processing.
  - `mesh-thermal`: solid-conduction branch only (`kind: thermal`, `medium: solid`; `Steady-State Thermal` host; default linear; thermal-specific relaxed gates). `medium: fluid` (Fluent CFD/conjugate heat transfer) is explicitly rejected as reserved/out of current scope; probe notes in `docs/mesh_fluid_notes.md`.
- `config/mesh_defaults.yaml` with independent `structural` and `thermal.solid` sections; templates `templates/mesh_*.yaml`; benchmark cases under `cases/mesh/`; strict YAML contracts (unknown/duplicate keys, bool-as-number, bad refinements rejected).
- Post-`GenerateMesh` control readback verification: global size, element order before/after, `UseAdaptiveSizing=False`, curvature angle, growth rate, per-refinement kinds/entity IDs/size/behavior/name/type/suppressed/location.
- Automatic mesh preview `mesh_preview.png` via Mechanical `ExtAPI.Graphics.ExportImage` (batch mode verified) and ANSYS-native volume quality warning/error counts in reports.
- **Single-session multi-level studies** (`--all-levels`): one Workbench/Mechanical cold start; per level delete old sizing controls, `ClearGeneratedData()`, re-apply controls, `GenerateMesh()`, read back metrics and export `mesh_preview_<level>.png`. Measured: structural beam 3 levels in 65.9 s wall (Mechanical session 8.0 s) vs three separate cold starts; thermal-solid beam 67.1 s wall (session 7.6 s). Results equal per-level single runs (2110/6313/13376 nodes; 348/1200/2695 elements).
- Final-backend real evidence: structural beam 3-level study `fastS` (succeeded, all gates/controls pass), thermal-solid beam 3-level study `fastT` (succeeded), clean beam `fastB`, `program_controlled`+Hard `fastPH`; Cantilever `fastQ` honestly `quality_failed` (EQ min 0.0947, AR max 16.563; 2 gates fail, manifest failed). Reports refreshed: `reports/mesh_structural.md`, `reports/mesh_thermal_solid.md`, `docs/MESHING.md` §7.
- Real-model reference delivery for the SIM-GEOM-OPT optimized DZ097 part: 1.5 mm quadratic mesh (406,024 nodes / 239,555 elements) with screenshot, openable Workbench project and report in `G:\能力\网格划分结果\`; user accepted the appearance as a reference. That delivered run used an experimental `MeshOptimization=True + TargetQuality=0.30` setting which is **deferred by user request and NOT part of the default backend**.
- 1699 new offline unit tests under `tests/unit/mesh/`; full `tests/unit` suite 2418 passed (2 pre-existing PyVista warnings). Includes 32 study-backend tests (template rendering/IronPython 2.7 compile, read result, multi-level success/quality_failed/missing-level/adaptive-readback-failure paths).

### Fixed (independent audits + real-model findings)

- **Mandatory fix #1 (kept, user-requested)**: v252 default `UseAdaptiveSizing=True` ignored an explicit global `ElementSize` (real DZ097 part: 2.0/1.5/1.0 mm produced identical mesh statistics). Backend now sets `mesh.UseAdaptiveSizing=False`, re-reads it after `GenerateMesh`, and fails controls if the readback is not `False`; final benchmarks confirm global size now changes mesh counts (clean beam 225 vs old 80 elements; thermal beam 400 vs old 336 elements at medium).
- Mechanical mesh-only script sets `ElementSize` last (v252 clears it when `CaptureCurvature` is toggled); every control is re-read after `GenerateMesh`.
- Control verification compares readback location IDs, sizing name/type/suppressed, curvature angle, growth rate and element order after mesh; body refinements compare mapped geo-body IDs correctly.
- Metric identity check is fail-closed when `metric` is missing or mismatched; gate evaluation rejects bool/non-finite values and fails closed on missing metrics.
- `inventory` now writes `model_sha256` (additive field; real run `meshinv01` verified against the model); mesh specs enforce the binding by default, mismatch/missing rejected unless `allow_unverified_inventory: true` explicitly. Refinements preflight rejects out-of-range body indices, unknown face IDs and overlapping controls; input bytes captured before launch for snapshots.
- RunManifest stage status aligns with mesh outcome (`quality_failed`/`failed` never recorded as succeeded); study runs reject empty/duplicate levels and execute coarse→medium→fine (single level reports monotonic observation `null`); quality-failure error stays `null` (not `mech_status.txt: OK`); cleanup errors in multi-level runs fail closed; a later level's fatal error no longer wipes earlier completed levels; study setup timeout scales with level count.
- `raw_length_unit` support (default `mm`); atomic strict JSON; strict defaults loader; report rendering rewritten; `pipeline.py` run-id regex anchored (`\A...\Z`) so trailing newlines are rejected; `SolverBusyError` handled by mesh CLI (exit 2 JSON).

### Known limitations

- No fluid/Fluent mesh branch (out of current scope).
- Mesh-only: no solver launch, no automatic numerical convergence study; meshes are not auto-fed back into `run-case`; host templates fixed to Static Structural / Steady-State Thermal (mesh rules apply to other structural/thermal analyses, not auto-generated inside those systems).
- **Deferred**: `MeshOptimization=True + TargetQuality` (improved DZ097 prototype quality but user asked to defer it) is not enabled in the default backend; DZ097 delivered screenshot/project remains a reference and may differ from the default backend output.
- No automatic heat-source/interface/contact detection; no shells/beams; no explicit Meshing method control (Sweep/MultiZone/etc.); quality gates use min/max/average/std of native volume metrics (v252 has no volume OrthogonalQuality); thresholds are engineering starting points, not product acceptance standards.
- Single-level runs still pay one Workbench+Mechanical cold start (~45–65 s here); no persistent service/session reuse across CLI calls. `--all-levels` avoids the extra cold starts. Single-session studies fail fast on a fatal script error in a later level (earlier completed levels are preserved in the outcome).
- This machine's ANSYS is a third-party integrated install whose licensing remains run-by-run evidence.

## [0.4.1] - 2026-12-17

### Fixed

- Documentation follow-up after embedding `subskills/sim-geom-opt`: root README/SKILL now state ANSYS-SKILL is the single source-maintenance repository and MAVIS only holds a release-reference submodule pointer; added clean-clone root `.venv` creation/install steps.
- Subskill README/SKILL/USER_GUIDE now use repo-relative paths, correct bridge invocation (ANSYS-SKILL root `PYTHONPATH` + root `.venv`), and correct example count (5 STEP fixtures).
- CLI help and bridge docstring no longer call SIM-GEOM-OPT a sibling repository; docs/USER_INPUT_GUIDE commands now use current repo root instead of legacy `G:\杂活儿\CAE-AUTO`.
- Tests unchanged at 719 passed (root) / 61 passed (subskill).

## [0.4.0] - 2026-12-17

### Changed

- Moved `SIM-GEOM-OPT` from an independent `MAVIS` submodule into `ANSYS-SKILL` as an ordinary subskill at `subskills/sim-geom-opt/` (history preserved via git subtree).  `MAVIS/SIM-GEOM-OPT` submodule is retired/archived; ANSYS-SKILL is the single maintenance repository.
- `cae_auto.geometry_optimization` now resolves `subskills/sim-geom-opt` relative to the ANSYS-SKILL repository; env overrides `SIM_GEOM_OPT_HOME`/`SIM_GEOM_OPT_PYTHON` remain.  CLI `optimize-geometry` unchanged.
- Isolated subskill `.venv` lives at `subskills/sim-geom-opt/.venv` and is not committed; root ANSYS-SKILL environment remains untouched.
- Docs updated for subskill layout; default resolver regression test added.  Unit tests: 719 passed (2 existing PyVista warnings).

## [0.3.0] - 2026-12-17

### Added

- Optional `cae-auto optimize-geometry` command and
  `cae_auto.geometry_optimization.optimize_geometry_file` bridge for the
  sibling `SIM-GEOM-OPT` submodule: load-aware CAD cleanup for `structural`,
  `thermal-steady`, `thermal-transient` and `icepak` pre-processing.
- Geometry optimization runs in an isolated subprocess with its own sibling
  `.venv`; the existing ANSYS `.venv`, imports, solver routes and RunManifest
  flow receive no new hard dependency.
- `docs/GEOMETRY_OPTIMIZATION.md` and unit tests for command building, lazy CLI
  dispatch, failure surfacing and help/backward compatibility.

### Unchanged

- `plan`, `inventory` and `run-case` keep their existing behavior and arguments.
- The optimizer is intentionally a separate pre-processing command, because
  removing faces changes body/face IDs used by existing selection rules; after
  optimizing a model, refresh `inventory` and re-bind selectors before `run-case`.

## [0.2.0] - 2026-12-17

### Added

- Unified `python -m cae_auto.cli` with `plan`, `inventory` and `run-case`.
- Strict Pydantic input contract with unit/range checks and deterministic selector resolution from real Workbench geometry inventory.
- Six directly runnable ANSYS Workbench/Mechanical routes validated against real solver results:
  - `static_loads`: gravity, multiple forces, pressure;
  - `static_multimaterial`: MatML material import and independent per-body assignment;
  - `steady_thermal`: body heat generation or face heat flow, model-default or explicit `k/cp` override;
  - `random_vibration`: base PSD, 6-mode modal basis, default 1% damping, linearity scaling check;
  - `response_spectrum_srs`: SRS input, CQC/SRSS, default 2% damping;
  - `thermal_structural_one_way`: face heat flow -> imported temperature -> static thermal expansion.
- `RunManifest` JSON with environment metadata, input/evidence SHA-256, stage transitions and tamper/missing-file detection.
- Input template and guide: `templates/user_case_full_template.yaml`, `docs/USER_INPUT_GUIDE.md`.
- Controlled benchmark fixtures, offline unit tests (711 passed; 2 PyVista deprecation warnings) and Markdown validation reports.

### Changed

- Updated `SKILL.md` and README to describe actual validated routes, default assumptions and explicit rejection boundaries.
- Updated dependencies with `pydantic`, `pytest`, `ansys-workbench-core`, and dev-only geometry fixture generator `gmsh`.

### Known limitations

- Full combined multi-physics DAG is not yet one-shot dispatchable (thermal+mechanical loads, prestressed modal, coupled PSD/SRS).
- Bolt position -> hole/contact-face mapping is still manual/face-ID prototype only.
- Thermal-property override is integrated only in steady thermal route; coupled route currently model-default material only.
- Time-history/PSD shock, fatigue/plasticity, and final acceptance on the user's real CAD are not implemented.

## [0.1.0] - 2026-12-17

- Initial imported Stage B environment baseline: AWP_ROOT252/license probing, hardened Mechanical/MAPDL smoke tests, geometry check, units self-test, solver lock, and Fluent visualization subskill.
