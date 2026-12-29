# 用户输入与统一流水线交接说明（v1.3.1）

## 当前可以一键运行的范围

`python -m cae_auto.cli run-case` 目前接受“单一分析族”输入（含 v0.7.0 新增单组），或 v0.7.0 的 `workflow` 声明式链（9 条，详见下文与 `docs/WORKFLOW_CHAINS.md`）：

| 输入组合 | 路由 | 依赖/边界 |
|---|---|---|
| 单材料 + force/gravity/pressure（可选 `bolts` 简化梁） | `static_loads` | 单 fixed；无 thermal/PSD/shock；可选 `connection=beam` 简化螺栓（v0.8.0：参考/移动零件 + 同轴孔面；默认 304 不锈钢可改；详见 `docs/BOLT_CONNECTIONS.md`） |
| 多材料 + 1 fixed + gravity / 任意多个 force / pressure + 可选 `bolts` | `static_multimaterial` | MatML 逐 body 赋材（每 body 冲突仍拒绝）；v0.12.0 支持重力/多力/压力/简化梁螺栓（螺栓参考/移动 body 须在材料活动体内）；支持 grade-only 材质库；moment 拒绝 |
| thermal 一个热源 + 单 fixed 温度端 | `steady_thermal` | 默认材料需 `--allow-model-default-material`，或显式 k/cp 覆盖 |
| random_vibration + 单材料 + 单 fixed | `random_vibration` | 正 X/Y/Z PSD；默认 1% 阻尼、6 阶；`damping_ratio` 非空拒绝 |
| shock.kind=srs + 单 fixed | `response_spectrum_srs` | 正 X/Y/Z、单活动体；默认材料或显式单材料 E/ν/ρ override（k/cp、强度字段不接受） |
| thermal（单面总热流）+ `coupling: thermal_structural_one_way` | `thermal_structural_one_way` | 单活动体、无机械载荷/重力/对流、默认材料需显式允许；输出热膨胀应力/位移 |
| `harmonic_response` 单组（或 `workflow: modal → harmonic_response`） | `harmonic_response` | MSUP；单谐波 force（沿 +Y）/pressure（仅 phase=0）；线性扫频 + 显式阻尼；单材料显式 E/ν/ρ、单活动体、单 fixed |
| `transient_structural` 单组（或 `workflow: modal → transient_structural`） | `transient_structural` | v1 仅 `method: msup` + 显式 damping_ratio（direct 被 v252 只读 SolutionMethod 阻塞并拒绝）；时程 force/pressure；单材料显式 E/ν/ρ |
| `workflow: static_structural → fatigue` | `static_fatigue` | StressLife；S-N 曲线由用户提供（≥2 点）；loading_type 仅 fully_reversed/zero_based/ratio；仅 static 上游 |
| `workflow: static_structural → topology_optimization` | `static_topology_optimization` | TopologyDensity；真机仅验证 `minimize_compliance` + `volume_fraction_percent`；排除区仅面选择器；smoothing/export_stl WARN-only |
| `workflow: steady_thermal → static_structural` | `thermal_static_chain` | 统一材料卡 E/ν/ρ/k/cp；1 个热源 + ambient_C + 至少一个机械载荷；单一 fixed 同时为定温面与结构固定面 |

**v1.3.1 新增（显式链选择门）**：推荐用顶层 `analysis_chain` 显式选链（字符串 id / `{id: ...}` / 自定义 `{steps: [...]}` / 共享模型组 `{type: shared_model, analyses: [...]}`）；链目录与可行性用 `cae-auto chains` 查看/校验。未选链且输入含歧义多块（或 `transient_thermal`）时 `plan` 返回 `confirm_required` + `chain_selection`，`run-case` 在任何求解器启动前拒绝。v1.3.1 新增可运行项：单分析 `transient_thermal`；结果链 `steady_thermal → transient_thermal`、`static_structural → transient_structural`（MSUP 快捷）、`static_structural → modal → response_spectrum_srs`、`static_structural → modal → harmonic_response`、`static_structural → modal → transient_structural`；共享模型组 `shared_model`（基础独立类型 `static_structural`/`steady_thermal`/`transient_thermal`/`modal` 任选 ≥2 个不同类型，共享几何/材料/网格，不传结果）。热应力相关 `transient_thermal → static_structural`、`transient_thermal → transient_structural`、`steady_thermal → static_structural → modal` 仅登记为 `planned`，当前拒绝执行。完整输入/限制见 `docs/WORKFLOW_CHAINS.md` §8。

**多任务块链（v0.6.0 引入，v0.6.1 校验加固，v0.7.0 扩展为 9 条）**：`workflow` 字段声明；完整白名单：`static_structural→modal`、`static_structural→modal→random_vibration`、`modal→random_vibration`、`modal→response_spectrum_srs`、`modal→harmonic_response`、`modal→transient_structural`、`steady_thermal→static_structural`、`static_structural→fatigue`、`static_structural→topology_optimization`。v0.6.0 基线链 `static_structural → modal → random_vibration` 的缺省假设：模态 6 阶、模板默认阻尼 1%、PSD 4×→1× 线性度标定、网格 2.0 mm 可经 CLI 改且 v0.6.1 起强制生效并回读。**v0.13.0 起该链支持多材料（MatML 逐 body 赋材，显式或 grade 材质库）、多活动体与简化梁 `bolts`**；其它链仍单材料且不含螺栓。详细语法、物理语义、扩展方式见 `docs/WORKFLOW_CHAINS.md`；模板索引见下文与 `templates/`。

**不能自动一次运行（`classify_case`/resolver 显式拒绝，`plan` 列出 blockers）**：未选链的歧义组合、目录中标为 `planned`/`infeasible` 的链（含热应力预留链 `transient_thermal→static/transient` 等）、热+PSD、静力+PSD、随机+冲击、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、螺栓预紧/其它动态链中的螺栓连接（仅 `static_structural→modal→random_vibration` 链支持简化梁螺栓）、多材料动态（仅上述链支持多材料）、接触/非线性、并行/分支 DAG 等。`static→modal→SRS`、预应力 harmonic/transient 已在 v1.3.1 接入（见 `docs/WORKFLOW_CHAINS.md` §8）。

**v0.6.1 输入/结果校验**：

- `observed_inventory.json` 必须包含与当前模型文件一致的 `model_sha256`；缺失时 `plan`/`run-case` 默认拒绝，可显式加 `--allow-unverified-inventory`（计入 unverified 假设）；哈希不匹配始终拒绝并需重新 `inventory`。
- `run-case` 只有在 `readback_status=="OK"`、所有阶段/指标为 `Solved`、数值指标有限且（按单位换算后）非空时才返回 `succeeded`；否则返回 `failed` 并在 `error` 中说明。指标解析支持 mm/m/cm/um/in、Pa/kPa/MPa/GPa、MN/mN/kN/uN/N（大小写敏感；歧义小写 `mn` 拒绝）、C/°C/degC/K、Hz/kHz、`[m m m]`(=m^3)/`mmmmmm`(=mm^3) 等精确换算；`[mm]` 等显式未知单位拒绝。
- 所有求解模板在 `GenerateMesh` 后会回读实际 `ElementSize` 与 `UseAdaptiveSizing=False`；不匹配/读取失败会让 setup 失败。`results.json` 的 `mesh_element_size_mm` 是实际回读值（请求值见 `mesh_element_size_requested_mm`）。
- `config/defaults.yaml` 是已实现默认值的参考表（不被 pipeline 加载）；实际默认值以结果 assumptions 为准。

## 单位制（v0.14.0 起；v1.0.0 定版）

- 所有 Mechanical 批处理运行（`workbench_batch` 及 SRS/热-结构链 journal）在发送 setup 脚本前把 `ExtAPI.DataModel.Project.UnitSystem` 同步为 **StandardNMM（mm, kg, N, s, mV, mA）**；回读写入 `unit_system.txt`（`requested=StandardNMM` / `before=` / `after=StandardNMM`），失败 fail-closed。
- 结果 JSON 中的原始字符串按当前单位制回读（如 `2 [mm]`、`32.1 [MPa]`、`1000 [N]`）；`pipeline_result.json` / `metrics` 仍按单位感知换算为 SI（m/Pa/N）。
- v1.3.0 起结果读取与回读比对共用 `quantity.py` 精确大小写敏感单位表（`MN`=1e6 N、`mN`=1e-3 N，不接受大小写混用 `mn`）；初始 `results.json` 与 `results_after_update.json` 共有指标默认按相对容差 1e-4 比对，超差默认判失败，显式 `--allow-readback-mismatch` 才降级为警告并保留双原值。

## 材质牌号库（v0.11.0）

- `config/material_library.yaml` 保存牌号 → 物性（`properties` 必填 E/nu/rho，可选 k/cp/屈服/抗拉）与 `source` 来源注释；`CAE_AUTO_MATERIAL_LIBRARY` 可换路径。内置 `5052-H34`、`6061-T651`（含 aliases）。
- `materials[]` 可只写 `{target: body:cavity, grade: 5052-H34}`（不写 properties）：结构路由只取 E/nu/rho，热路由取 k/cp；显式 `properties` 永远优先，且显式多写未应用字段仍按原规则拒绝。
- 未知牌号：报错含 `material.properties` 与库路径；往 YAML 加一条即扩展。已接入 static_loads（含螺栓）、static_multimaterial、random_vibration、harmonic、transient、SRS（命中库则 override，未命中走模型默认）、steady_thermal、thermal_static_chain、workflow；`thermal_structural_one_way` 命中库的 grade 会被显式拒绝（原型未接材料覆盖）。
- **Engineering Data 库（v0.12.0）**：牌号库同步生成 `materials/engineering_data/ANSYS-SKILL-Materials.xml`（Workbench Engineering Data MatML，含 k/cp/屈服/抗拉）；`material-library list|sync|add` 管理；本机 Workbench 已把该文件注册为库 `ANSYS-SKILL-Materials` 并启用。新牌号在门 1 首次出现时用 `material-library add --grade ... --e ... --nu ... --rho ...` 写入 YAML 并重建 XML。求解时赋材优先级：显式 properties > 项目 Engineering Data 同名材料 > Engineering Data 库 XML；模板把 body 赋为命名材料（如 `6061-T651`）而非只改默认材料数值。

## 简化梁螺栓连接（v0.8.0）

- 适用：电源腔体+盖板等两零件用螺钉连接的静力装配；v0.12.0 支持 `static_loads`（单材料）与 `static_multimaterial`（多材料 + gravity/多 force/pressure）静态路由。`bolts[].connection` 当前仅支持 `beam`。
- 孔对候选（v0.12.0）：`bolt-candidates <inventory.json> --reference-body N --mobile-body M` 输出同轴孔对建议（位置/轴线/建议直径范围），确认后写入 `bolts[]`；只建议不自动落盘。
- 建模：每颗螺钉为一根圆截面等效梁，连接 `reference_body`(如腔体) 与 `mobile_body`(如盖板) 的同轴孔圆柱面；两零件贴合面不绑定，自动生成的 `ContactRegion` 会被抑制（只传递相对力/变形，避免面绑定过刚）。
- 默认螺钉材料：**304 不锈钢**（E=193 GPa, ν=0.30, ρ=7930 kg/m³，模型材料名 `BOLT_304_STAINLESS`）。修改方式：① 写 `material: "304"` 等别名；② `material: 任意名称` + `material_properties: {youngs_modulus_Pa, poisson_ratio, density_kg_m3}`（导入为 `BOLT_MAT_nn`）；③ `material` 写模型中已有 ASCII 材料名且不给 properties。
- 必要输入：`position_mm`、`axis`、`diameter_mm`（或 `effective_diameter_mm`）、`connection: beam`、`reference_body`、`mobile_body`；`materials[].target` 必须同时覆盖这两个 body（例如规则 `body:all` 解析到 `[0,1]`）。
- 自动找孔：需要先用当前版本 `inventory` 重新盘点（输出圆柱面 `surface_type/radius_raw/axis_point_raw/axis_direction_raw`）；默认位置容差 0.5 mm、轴线 3°、孔径 0.55–1.45×名义半径；0 个/多个候选都会报出候选原因，不猜孔。手工兜底：`reference_face_ids: [id]` + `mobile_face_ids: [id]`（每侧 1 个面，必须属于对应 body）。
- 模板：`templates/bolt_connection_template.yaml`；完整说明/真机基准/边界：`docs/BOLT_CONNECTIONS.md`。夹具示例：`cases/_benchmarks/bolt_cover_case/case.yaml`。
- 不支持：`preload_N` 预紧、螺纹接触/摩擦/滑移、workflow/动态链中的螺栓（会明确拒绝）；多材料静态已支持（v0.12.0）。

## 两个决策门与 study（v0.9.1）

v0.9.1 把流程改成「**门 1（模型级，`start-case`）→ 边界条件（手动点选面）→ 门 2（case 级 `mesh.decision`）→ 仿真**」。v0.9.0 的 `prepare-case`、`case_preparation.py`、`GeometryOptimizationSpec` 与 case 级 `geometry_optimization` 块已全部移除（旧 v0.9.0 case 带该块会被契约当未知字段拒绝，删掉即可；不带该块的老 case 行为不变）。

**门 1（模型级几何前处理，必须由用户选择）**

- **单模型**：模型到位后**必须由用户三选一**：A 不优化 / B 优化·保守（选 mode，用默认规则）/ C 优化·精细（给一份 SIM-GEOM-OPT YAML）。Agent 按 `SKILL.md` 步骤 0 的模板提问，不得代选；`start-case --decision` 必填。
- **装配模式（v0.10.0，多零件推荐）**：输入 `assembly.yaml`（`parts: [{id, file}]`，每件单实体、已按配合坐标导出）与 `gate1_decisions.yaml`；对**每个子零件**分别问 A 不优化（`skip`）/ B 优化·保守（`conservative`）/ C 优化·精细（`fine`，SIM-GEOM-OPT YAML）/ D 自定义（`custom`：用户写删什么/留什么/保护哪里，Agent 生成 YAML 回显确认，原话记 `request`）。命令 `start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <id>`：逐件独立优化 → 按清单顺序 compound 装配（不融合）→ 盘点 → 体积+面数+顶点数指纹映射 `body_roles` → 骨架 case 预填 `body:<role>` selection_rules。MVP 不做摆放变换；详见 `docs/GEOMETRY_OPTIMIZATION.md` §2.1。
- 优化会删小圆角 / 倒角 / 碎面 / 小孔 / 凸台，不划网格、不求解，另存新 STEP，原始模型不动；无保护区时子技能自动保守不删小孔/小凸台。
- 命令：`start-case <model.step> --decision skip|optimize --study-id <id> [--mode structural|thermal-steady|thermal-transient|icepak] [--config geom.yaml] [--study-root DIR] [--timeout-s 300]`。`optimize` 不传 `--mode` 时默认 `structural`；`--config` 的 `mode` 与 `--mode` 必须一致。默认 study 根 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/studies`。
- study 目录 `<study-root>/<study-id>/` 含：`study.json`、`01_geometry/`（最终模型：skip 为 `source.<ext>`；optimize 为 `final.step` 并附 `optimization_result.json`）、`02_inventory/observed_inventory.json`（对最终模型真机盘点一次）、`03_case/case.yaml`（骨架：`mesh.decision: ask`、`model.file` 指最终几何、materials/loads/supports/selection_rules 注释待补全）、`runs/`。
- 退出码：0 成功；2 拒绝（参数/模型/study 已存在/优化器拒绝）；1 运行失败。本次新建的 study 目录在任意失败时自动清理；已存在的 study 目录不会被删除，同一 study-id 可直接重试。
- 详情：`docs/GEOMETRY_OPTIMIZATION.md`。

**边界条件：在最终几何上手动点选面**

- 读 `02_inventory/observed_inventory.json` 的面清单：`id` / `area_raw` / `centroid_raw` / `surface_type`，圆柱面另有 `radius_raw` / `axis_point_raw` / `axis_direction_raw`。把清单给用户，由用户手动指定 face id，写进 `selection_rules` 的 `face_ids`；也可沿用 `body_extreme_centroid` / `body_ids` / `body_name`。
- v0.9.1 **不提供按几何特征自动选面的新规则**，inventory **没有面法向字段**；换模型或重新优化后必须重开 study 重新盘点。

**门 2（case 级网格决策，`case.mesh`）**

- `case.mesh` 为可选顶层块（不写等同 `default`）：`decision: ask|default|explicit|convergence`，默认 `ask`（骨架即 `ask`）。`ask` 时 `plan` 退出码 3（`mesh_gate.pending=true`）、`run-case` 拒绝；`convergence` 时 `run-case` 拒绝并提示用 `mesh-convergence`。
- 除 `decision` 外的设置只在 `explicit` 下允许：`global_size_mm`、`growth_rate`（1.0..5.0）、`capture_curvature`、`curvature_normal_angle_deg`（0<角度<180，**必须同时 `capture_curvature: true`**，否则契约拒绝）、`element_order: linear|quadratic|program_controlled`、`refinements[{target: body|face, body_indices|face_ids, size_mm, behavior: soft|hard}]`、`quality_gates`（键：`min_element_quality`、`min_average_element_quality`、`max_skewness`、`max_aspect_ratio`、`max_jacobian_ratio`、`require_mesh_nonempty`；前三项须有限且在 [0,1]，`max_aspect_ratio`/`max_jacobian_ratio` 须有限且 ≥1，`require_mesh_nonempty` 为 bool）。其它 decision 带设置、越界值或错类型在契约加载阶段即被拒绝（`plan`/`run-case` 退出码 2）。
- `explicit` 不给 `global_size_mm` 时用 `--element-size-mm`（默认 2.0）；两处都给且不一致抛 `ValueError`。`quality_gates` 只有显式写出时才评估并强制（不写只记录指标）；默认阈值取 `config/mesh_defaults.yaml` 的 `structural` 段（0.30 / 0.70 / 0.85 / 5.0 / 10.0 / true）。门槛不过 `run-case` 判 `failed`（error 含「网格质量门槛未通过」）；门槛合并/评估异常由 `_apply_mesh_extras` 返回 error（「网格质量门槛校验/评估失败…」），同样判 `failed` 并写 manifest。三条链式路由（SRS / 热-结构 / 热-静力链）同样应用 explicit 网格并校验落盘脚本含网格控制标记。
- `explicit` 成功时 `metrics` 含 `mesh_nodes`、`mesh_elements`、`mesh_min_element_quality`、`mesh_avg_element_quality`、`mesh_max_skewness`、`mesh_max_aspect_ratio`、`mesh_max_jacobian_ratio`；网格附加结果在运行目录 `mesh_extra.json`（进 manifest 证据清单）。15 个求解模板的网格段统一由 `ansys/mesh_script.py` 生成。
- 用户选项：A 原生默认→`decision: default`；B 指定全局尺寸→`explicit` + `global_size_mm`；C 精细→`explicit` + `refinements` + `quality_gates`（可先 `mesh-structural` 预览，独立 spec、不消费 case.yaml）；D 收敛研究→`decision: convergence` 后运行 `mesh-convergence <case.yaml> --run-id <id> [--inventory PATH] [--sizes 2.8,2.0,1.43] [--levels 3] [--factor 1.4] [--tolerance 0.05] [--element-size-mm 2.0]`。
- `mesh-convergence`：要求 case 的 `mesh.decision == convergence`；inventory 定位 `--inventory` 优先，缺省先查 case 同目录，若 case 位于 `<study>/03_case` 且 `<study>/study.json` 存在则自动用 `<study>/02_inventory/observed_inventory.json`，否则退出码 2；`--sizes` 必须 2..5 档且严格递减（否则退出码 2），`levels_requested` 记录实际档数；逐档写 `level_cases/level_<i>.yaml`（`mesh` 改为 `{decision: explicit, global_size_mm: <该档>}`、相对 model.file 改绝对路径）、逐档 `run_case`（run_id 加 `_L<i>` 后缀）；最细相邻两档最大相对变化 ≤ tolerance 才 `converged=true`，否则 false；无法判定（成功档不足两档或缺公共数值指标）为 null 且整体 `status: failed`；产物 `<run-root>/<case_id>/<run-id>/convergence_result.json` 与 `convergence_report.md`；退出码 0 成功 / 1 失败（含无法判定）/ 2 拒绝。**只对比网格变化下指标是否稳定，不构成物理验收。** v1.3.0 起可用 `--study DIR` 登记 `study.json`（`convergence_studies` + `mesh-convergence-level` runs），`--reuse-from PREV --allow-reuse` 显式安全复用；默认 `--criterion legacy`（`decision_mode=legacy`，`legacy_converged` 与 `gci_converged/gci_grade` 分开），`--p-theory` 可指定理论阶。`auto_retry: true` 仅 explicit 可声明，当前如实报告 `not_attempted`。

**study 状态与运行登记**

- `run-case ... --study <study_dir>`：运行根变为 `<study>/runs`（产物 `<study>/runs/<case_id>/<run_id>/`），结束后在 `study.json` 的 `runs` 中登记（`run_id`/`kind=run-case`/`run_dir`/`status`/`case_sha256`/`model_sha256`/`metrics`/`error`）并更新 `mesh_gate`；登记失败只打印一条 warning JSON，不改变 run-case 判定。
- `study-status <study_dir>`：重算 final 模型 / inventory / case 的 SHA-256，输出 `status: ok|stale`、`stale_reasons`（`final_model_changed`、`inventory_changed`、`case_changed`）、runs 的 `stale` 标记与 `next_step`；退出码 0 成功（stale 也为 0）、2 拒绝、1 失败。人改了 `case.yaml` 后报 `case_changed`，旧 runs 标 stale（没有自动刷新 `case.sha256` 的命令）。
- 网格字段细节与验证状态见 `docs/MESHING.md`；门 1 与 study 细节见 `docs/GEOMETRY_OPTIMIZATION.md`。

## 建议用户交付的最小输入包

1. `CAD`：STEP（`.step/.stp`）或可在 Workbench 导入的格式，单位声明（通常 mm）。
2. 材料：每个体/体的物理名和目标牌号；已接入材质牌号库的路由（见下文「材质牌号库（v0.11.0）」）可只写 `grade` 由 `config/material_library.yaml` 解析，也可写显式 `properties`（E/ν/ρ，显式优先；未知牌号或缺路由所需字段会报错，不会静默使用默认钢材）；未接入的路由仍要求显式 `properties`。`steady_thermal` 可显式允许模型默认材料（`--allow-model-default-material`）或给 k/cp；SRS 可选显式单材料 E/ν/ρ override（k/cp、强度字段不接受）；`thermal_static_chain` 需统一材料卡 E/ν/ρ/k/cp；`thermal_structural_one_way` 命中库的 grade 会被显式拒绝。
3. 坐标系：清楚说明重力方向、载荷方向、固定面、发热体/面和功率 W、PSD/SRS 数据、谐响应频率范围/阻尼、瞬态时程、疲劳 S-N 曲线（用户提供）。
4. 如果只有几何位置/面描述：先 `inventory`（或 `start-case` 的 `02_inventory`）导出 body/face ID 与面清单，把清单给用户手动指定 face id，再通过 `selection_rules` 指定；当前生产脚本不按“底面/安装孔”猜面，v0.9.1 也没有按几何特征自动选面的新规则与面法向字段。
5. 验收：材料强度/许用值、变形/应力/温度限值、网格收敛/允许偏差；没有这些则只报告数值与假设，不签发合格结论。

## 建议工作流

```powershell
# 以下命令在 ANSYS-SKILL 仓库根目录执行
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
$py="$PWD\ANSYS_cae_wish\Scripts\python.exe"   # 若根 ANSYS_cae_wish 尚未创建，按根 README 的说明安装

# 0. 门 1（v0.9.1，必须先问用户）：按 SKILL.md 步骤 0 的模板询问后三选一执行，建 study 目录
#      A 不优化      start-case G:\<model.step> --decision skip --study-id <study-id>
#      B 优化·保守   start-case G:\<model.step> --decision optimize --study-id <study-id> --mode structural
#      C 优化·精细   start-case G:\<model.step> --decision optimize --study-id <study-id> --config geom.yaml
#    产物 <study> = <study-root>\<study-id>\：01_geometry 最终模型、02_inventory\observed_inventory.json、
#    03_case\case.yaml 骨架（mesh.decision: ask，其余待补全）、study.json、runs\（默认 study-root 见上文）

# 1. 读 <study>\02_inventory\observed_inventory.json 的面清单（id/area_raw/centroid_raw/surface_type），
#    把清单给用户手动指定 face id 写进 selection_rules 的 face_ids，并补全 materials/loads/supports；
#    再按门 2 用户决定把 <study>\03_case\case.yaml 的 mesh.decision 改为 default/explicit/convergence
#    （设置项只在 explicit 下允许；不写 mesh 等同 default）

# 2. 离线预检（mesh.decision: ask 时退出码 3，先问用户；不写 mesh 等同 default 照旧）
& $py -X utf8 -m cae_auto.cli plan <study>\03_case\case.yaml

# 3. 求解并把运行登记到 study.json（产物 <study>\runs\<case_id>\<run_id>\）
& $py -X utf8 -m cae_auto.cli run-case <study>\03_case\case.yaml --run-id r01 --study <study>

# 4. 查 study 过期（status: ok|stale、stale_reasons、runs stale、next_step）
& $py -X utf8 -m cae_auto.cli study-status <study>

# 门 2 选项 D（mesh.decision: convergence）：
# & $py -X utf8 -m cae_auto.cli mesh-convergence <study>\03_case\case.yaml --run-id c01 --sizes 2.8,2.0,1.43 --tolerance 0.05
# （mesh-convergence 不接 --study、不写 study.json；自动识别 study 的 02_inventory/observed_inventory.json，也可 --inventory 指定）
```

模板：`templates/user_case_full_template.yaml`（全域字段参考，不是一键可跑组合；按 `plan` 选定单一路由/链后只启用对应块，互斥块保持注释）；各路由/链的合法模板索引见下文 §v0.7.0 与 `docs/WORKFLOW_CHAINS.md`。

## 已核实的用户模型阻断

- 当前工程目录里没有用户提供的 `STEP`/CAD 和实际边界/材料/热源/谱数据；所有真实结果来自受控夹具/基准，不等于用户模型最终结果。
- 完整产品通常同时包含重力/静力+热+模态/PSD/冲击+螺钉，必须等统一多阶段 DAG 和真实模型数据后再执行，不应拆分后把孤立分析冒充耦合结果。
- 第三方整合 v252 的 Mechanical 当前可用，但许可/组件不稳定；以每次真实求解及 manifest 为证据。

## v0.7.0 新增单组与组合链输入

- 单组/链顶层字段：`harmonic_response`（`method: msup`；单个 force/pressure 激励；线性频率区间 `start_Hz`/`end_Hz`/`points` + 显式 `damping_ratio`；pressure 仅 `phase_deg=0`，force 沿 +Y）、`transient_structural`（显式 `method: msup` + `damping_ratio`、`end_time_s`/`time_step_s`、force/pressure 时间历程 `history` ≥2 点且从 `time_s=0` 起严格递增；`direct` 被 v252 只读 `SolutionMethod` 阻塞并拒绝）、`fatigue`（StressLife、用户 S-N 曲线 ≥2 点、loading_type 仅 fully_reversed/zero_based/ratio〔history 被 static 上游拒绝〕、stress_component/scale_factor、可选 infinite_life_cycles）、`topology_optimization`（TopologyDensity、design_region、exclude_regions、`volume_fraction_percent` 或 `mass_fraction_percent` 二选一、`member_size_min_mm/max_mm`、`max_iterations`；真机仅验证 `minimize_compliance` + `volume_fraction_percent`）。
- workflow 链（plan 白名单，9 条）：`static_structural→modal`、`static_structural→modal→random_vibration`、`modal→random_vibration`、`modal→response_spectrum_srs`、`modal→harmonic_response`、`modal→transient_structural`、`steady_thermal→static_structural`、`static_structural→fatigue`、`static_structural→topology_optimization`。全部为线性依赖（每步只依赖紧邻前一步，首步无依赖），并行/分支 DAG 被拒绝；top-level 输入必须与链完全匹配（未编排字段与缺输入都会拒绝），`bolts`/`requested_metrics`/`coupling` 在全部 workflow 模式下显式拒绝（简化梁螺栓只走单材料 `static_loads`，不进 workflow）。
- 范围限制：harmonic 仅 `msup`（`full` 未接入）、pressure 仅 `phase_deg=0`、force 默认 +Y；transient 仅 `msup`（`direct` 被 v252 只读 SolutionMethod 阻塞）；fatigue 当前只接 static 上游（harmonic/transient/RV 上游未接入，`exposure_duration_s`/`frequency_selection`/`spectral_method` 仅振动疲劳使用、static 上游给即拒绝）；topology 仅 static 上游 + `minimize_compliance`/volume fraction 已真机验证，`minimize_mass`/`minimize_volume` 与 `mass_fraction_percent` 仅 API 映射未真机验证，`smoothing`/`export_stl` WARN-only；thermal 链仅 `steady_thermal→static_structural`；未列出的组合被 `plan`/resolver 显式拒绝。详见 `CHANGELOG.md` `[0.7.0]`。

### 模板索引

| 模板 | 路由 / 链 | 说明 |
|---|---|---|
| `templates/user_case_full_template.yaml` | 全域字段参考 | 含新字段注释示例；**非一键可跑组合**，选定单一路由/链后只启用对应块 |
| `templates/harmonic_response_template.yaml` | `modal → harmonic_response`（删去 `workflow` 可作单组） | force 沿 +Y；pressure 仅 phase=0；显式 `damping_ratio` |
| `templates/transient_structural_template.yaml` | `modal → transient_structural`（删去 `workflow` 可作单组） | 显式 `method: msup` + `damping_ratio`；history 从 0 起递增 |
| `templates/static_fatigue_template.yaml` | `static_structural → fatigue` | 用户 S-N 曲线；loading_type 仅 fully_reversed/zero_based/ratio |
| `templates/static_topology_optimization_template.yaml` | `static_structural → topology_optimization` | 真机验证目标 `minimize_compliance` + `volume_fraction_percent`；smoothing/export_stl WARN-only |
| `templates/thermal_static_chain_template.yaml` | `steady_thermal → static_structural` | 统一材料卡 E/ν/ρ/k/cp；1 热源 + `ambient_C` + 机械载荷；单一 fixed 同面定温/固定 |
| `templates/transient_thermal_template.yaml` | `transient_thermal` | 单分析瞬态热（时间步/初温/时间表边界注释示例） |
| `templates/steady_thermal_transient_thermal_template.yaml` | `steady_thermal → transient_thermal` | 稳态→瞬态初温链接；链内初温必须缺省 |
| `templates/static_modal_harmonic_response_template.yaml` | `static_structural → modal → harmonic_response` | 预应力模态→谐响应 |
| `templates/static_modal_response_spectrum_srs_template.yaml` | `static_structural → modal → response_spectrum_srs` | 预应力模态→响应谱 SRS |
| `templates/static_modal_transient_structural_template.yaml` | `static_structural → modal → transient_structural` | 预应力模态→瞬态结构（MSUP） |
| `templates/static_transient_structural_template.yaml` | `static_structural → transient_structural` | 两步快捷，内部展开三分析 |
| `templates/shared_model_template.yaml` | `shared_model` | 共享模型组；注释列 4 类基础分析对应顶层块与组合限制 |
| `templates/bolt_connection_template.yaml` | `static_loads` + `bolts[].connection=beam` | v0.8.0 简化梁螺栓连接（自动找孔/默认 304 不锈钢可改/抑制面绑定接触） |
| `templates/prestressed_modal_rv_case.yaml` | `static_structural → modal → random_vibration` | v0.6.0 基线链模板 |
| `templates/mesh_structural_template.yaml`、`templates/mesh_thermal_solid_template.yaml` | `mesh-structural` / `mesh-thermal` | 独立网格 spec（非 CaseSpec） |

- 新增模板的 `selection_rules` 为占位别名（`REPLACE_WITH_REAL_BODY_NAME` / face ID 1、2），需先 `plan` 预检并 `inventory` 后替换为真实 body/face ID；模板只启用本路由/链允许的字段，其余互斥块保持注释。

## v1.3.0 新增命令与口径（2026-12-23）

- `plan`：四态 `next_action` + 退出码（fix_input 2 / confirm_required 3 / run_convergence 0 / run_once 0）；`--allow-model-default-material` 用于热静力默认材料确认；`study-confirm-case <study>` 仅改载荷/网格时确认 case 基线。
- `run-case`：`--readback-rel-tol`、`--allow-readback-mismatch`；`verification` 记录 readback_consistency/linearity_4x/modal_coverage/auto_retry；`--study` 用快照哈希登记。
- `review-run <run_dir>`、`record-adoption <run_dir> --decision ... --reason ... [--scope ... --operator ...]`：生成四栏 `review_summary.json/.md` 与 `adoption.json`，不改原结果/证据。
- `locate-stress-peak <run_dir>`：离线定位静力峰值节点/坐标、匹配 inventory 圆柱面并给建议 `refinements` YAML（无 RST 标 unavailable + results fallback）。
- `doctor`：离线环境/路径/ANSYS 自检（JSON 或 Markdown）；无 ANSYS 时只标 unverified，不失败。
- `scripts/precheck_gate.py`（离线门）、`scripts/release_check.py --workspace ...`（真机门，无 ANSYS 退出 2）、`scripts/build_review_bundle.py`（全引用清单+SHA256SUMS+source_revision）。
- 路径：`CAE_AUTO_RUN_ROOT` / `CAE_AUTO_STUDY_ROOT` / `CAE_AUTO_MESH_RUN_ROOT` / `CAE_AUTO_LOCK_FILE`（旧 G: fallback）；旧评审包 `portability.patch` 不适用于 v1.2.0+。


## v1.3.1 新增输入、字段与链选择（2026-12-24）

- `analysis_chain` 顶层字段：
  - `analysis_chain: transient_thermal`（单分析；需 `thermal` 空间边界 + `transient_thermal` 时间控制与 `initial_temperature_C`）；
  - `analysis_chain: steady_thermal_transient_thermal`（共享 `thermal` 边界；`transient_thermal.initial_temperature_C` 必须缺省，由稳态温度场传递）；
  - `analysis_chain: static_modal_harmonic_response` / `static_modal_transient_structural` / `static_modal_response_spectrum_srs` / `static_transient_structural`（可按需配合 `workflow` 或省略 `workflow` 由目录步骤自动派生）；
  - `analysis_chain: {type: shared_model, analyses: [static_structural, steady_thermal]}`（同组至少 2 个不同类型，允许 4 类基础分析任选；共享几何/材料/网格，无结果传递）。
- `transient_thermal` 顶层块字段：`end_time_s`、`time_step_s`、`initial_temperature_C`（单分析必填、稳态→瞬态链禁止）、可选 `source_history`/`sink_temperature_history`/`convection_ambient_history`/`convection_coefficient_history`（点 `{time_s, value}`，从 0 起严格递增、末点 ≤ `end_time_s`；source 非负且不能全 0）。
- CLI：`cae-auto chains`（`--json`、`--supported-only`、`--check static_structural,modal`、`--check-shared static_structural,steady_thermal`）输出链目录/可行性；`plan` 输出 `analysis_chain`/`chain_gate`/`chain_options`/`chain_audit`，未选链歧义 case 返回 `confirm_required` + `required_confirmations: [chain_selection]`。
- 链状态与证据：`supported` 仅用于离线测试 + v252 真机均通过的链（见 `docs/VERIFIED_MATRIX.md`）；`implemented_unverified` 为已实现但未真机通过；`planned` 为可成链未实现；`infeasible` 为物理/语义不可成立。旧 `workflow`-only 输入仍兼容（warnings 含 `legacy_chain_compat`）。
- 共享模型组使用顶层分析块给各分析独立输入；不能把有结果传递的组合（如 static→modal 预应力、steady→transient 初温）配成 `shared_model`；共享组 setup/readback 会检查 `result_transfer_detected=false`。
- 新增模板/示例：`docs/WORKFLOW_CHAINS.md` §8、`GLOSSARY.md`、`docs/ADDING_CHAIN.md`、`docs/ROADMAP.md`；验证矩阵见 `docs/VERIFIED_MATRIX.md`。

## CLI 通用参数与跨仓契约（v1.3.8 阶段 2，2026-12-26）

- `--json-out <path>`：所有 `cae_auto` 子命令（含 `material-library list/sync/add`、`mesh-structural`/`mesh-thermal`、`plan`/`run-case`/`doctor` 等）可用。stdout 输出保持原样（默认行为不变）；最终 JSON 通过「同目录临时文件 + fsync + os.replace」原子写入指定文件。拒绝/失败路径同样写合法 JSON（`{"status":"rejected"|"failed",...}`）；非 JSON 输出（如 `doctor --format markdown`）写 `{"status":"unparsed","raw":...}`（raw 上限 64 KiB 字节）。写盘失败（目录不存在、目标不是普通文件、replace 失败）只在 stderr 打印 `json_out_error: ...`，不改变原退出码与 stdout，且不会留下临时文件。独立 UI 对支持该选项的 Core 自动追加 `--json-out` 并优先读取落盘 JSON；旧 Core 或文件缺失/非法时回退 stdout 解析。
- Agent 执行器模板：保留 `{prompt}` 单参数替换（未含占位符时仍自动追加 prompt）；新增 `{prompt_file}`：把原始 prompt 以 UTF-8 写入每个任务独立临时文件并传路径（适合长 prompt 与 `.cmd`/`.bat` 模板）。任务成功退出后清理该临时文件；失败/取消/超时保留并在任务日志中记录路径。
- JSON Schema 单一来源：`scripts/export_schemas.py` 导出 `schemas/case_spec.schema.json`、`chains_response.schema.json`、`plan_result.schema.json`、`run_result.schema.json`（`--check` 校验是否最新）；UI 用 `scripts/generate-types.mjs` 生成 `src/types/generated.ts` 并用测试校验物理域区块映射与 Core 链目录不漂移。
