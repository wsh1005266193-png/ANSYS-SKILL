# 用户输入与统一流水线交接说明（v0.9.0）

## 当前可以一键运行的范围

`python -m cae_auto.cli run-case` 目前接受“单一分析族”输入（含 v0.7.0 新增单组），或 v0.7.0 的 `workflow` 声明式链（9 条，详见下文与 `docs/WORKFLOW_CHAINS.md`）：

| 输入组合 | 路由 | 依赖/边界 |
|---|---|---|
| 单材料 + force/gravity/pressure（可选 `bolts` 简化梁） | `static_loads` | 单 fixed；无 thermal/PSD/shock；可选 `connection=beam` 简化螺栓（v0.8.0：参考/移动零件 + 同轴孔面；默认 304 不锈钢可改；详见 `docs/BOLT_CONNECTIONS.md`） |
| 多材料 + 单个 force + 单 fixed | `static_multimaterial` | MatML 导入；无 gravity/pressure |
| thermal 一个热源 + 单 fixed 温度端 | `steady_thermal` | 默认材料需 `--allow-model-default-material`，或显式 k/cp 覆盖 |
| random_vibration + 单材料 + 单 fixed | `random_vibration` | 正 X/Y/Z PSD；默认 1% 阻尼、6 阶；`damping_ratio` 非空拒绝 |
| shock.kind=srs + 单 fixed | `response_spectrum_srs` | 正 X/Y/Z、单活动体；默认材料或显式单材料 E/ν/ρ override（k/cp、强度字段不接受） |
| thermal（单面总热流）+ `coupling: thermal_structural_one_way` | `thermal_structural_one_way` | 单活动体、无机械载荷/重力/对流、默认材料需显式允许；输出热膨胀应力/位移 |
| `harmonic_response` 单组（或 `workflow: modal → harmonic_response`） | `harmonic_response` | MSUP；单谐波 force（沿 +Y）/pressure（仅 phase=0）；线性扫频 + 显式阻尼；单材料显式 E/ν/ρ、单活动体、单 fixed |
| `transient_structural` 单组（或 `workflow: modal → transient_structural`） | `transient_structural` | v1 仅 `method: msup` + 显式 damping_ratio（direct 被 v252 只读 SolutionMethod 阻塞并拒绝）；时程 force/pressure；单材料显式 E/ν/ρ |
| `workflow: static_structural → fatigue` | `static_fatigue` | StressLife；S-N 曲线由用户提供（≥2 点）；loading_type 仅 fully_reversed/zero_based/ratio；仅 static 上游 |
| `workflow: static_structural → topology_optimization` | `static_topology_optimization` | TopologyDensity；真机仅验证 `minimize_compliance` + `volume_fraction_percent`；排除区仅面选择器；smoothing/export_stl WARN-only |
| `workflow: steady_thermal → static_structural` | `thermal_static_chain` | 统一材料卡 E/ν/ρ/k/cp；1 个热源 + ambient_C + 至少一个机械载荷；单一 fixed 同时为定温面与结构固定面 |

**多任务块链（v0.6.0 引入，v0.6.1 校验加固，v0.7.0 扩展为 9 条）**：`workflow` 字段声明；完整白名单：`static_structural→modal`、`static_structural→modal→random_vibration`、`modal→random_vibration`、`modal→response_spectrum_srs`、`modal→harmonic_response`、`modal→transient_structural`、`steady_thermal→static_structural`、`static_structural→fatigue`、`static_structural→topology_optimization`。v0.6.0 基线链 `static_structural → modal → random_vibration` 的缺省假设：模态 6 阶、模板默认阻尼 1%、PSD 4×→1× 线性度标定、网格 2.0 mm 可经 CLI 改且 v0.6.1 起强制生效并回读。详细语法、物理语义、扩展方式见 `docs/WORKFLOW_CHAINS.md`；模板索引见下文与 `templates/`。

**不能自动一次运行（`classify_case`/resolver 显式拒绝，`plan` 列出 blockers）**：未列出的组合，如 `static→modal→SRS`、预应力 harmonic/transient、热-结构的下游动力学链、热+PSD、静力+PSD、随机+冲击、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、螺栓预紧/多材料或动态链中的螺栓连接、多材料动态、接触/非线性、并行/分支 DAG 等。

**v0.6.1 输入/结果校验**：

- `observed_inventory.json` 必须包含与当前模型文件一致的 `model_sha256`；缺失时 `plan`/`run-case` 默认拒绝，可显式加 `--allow-unverified-inventory`（计入 unverified 假设）；哈希不匹配始终拒绝并需重新 `inventory`。
- `run-case` 只有在 `readback_status=="OK"`、所有阶段/指标为 `Solved`、数值指标有限且（按单位换算后）非空时才返回 `succeeded`；否则返回 `failed` 并在 `error` 中说明。指标解析支持 mm/m、Pa/kPa/MPa、N/kN、C/K 等单位换算。
- 所有求解模板在 `GenerateMesh` 后会回读实际 `ElementSize` 与 `UseAdaptiveSizing=False`；不匹配/读取失败会让 setup 失败。`results.json` 的 `mesh_element_size_mm` 是实际回读值（请求值见 `mesh_element_size_requested_mm`）。
- `config/defaults.yaml` 是已实现默认值的参考表（不被 pipeline 加载）；实际默认值以结果 assumptions 为准。

## 简化梁螺栓连接（v0.8.0）

- 适用：电源腔体+盖板等两零件用螺钉连接的静力装配；仅 `static_loads`（单材料）路由。`bolts[].connection` 当前仅支持 `beam`。
- 建模：每颗螺钉为一根圆截面等效梁，连接 `reference_body`(如腔体) 与 `mobile_body`(如盖板) 的同轴孔圆柱面；两零件贴合面不绑定，自动生成的 `ContactRegion` 会被抑制（只传递相对力/变形，避免面绑定过刚）。
- 默认螺钉材料：**304 不锈钢**（E=193 GPa, ν=0.30, ρ=7930 kg/m³，模型材料名 `BOLT_304_STAINLESS`）。修改方式：① 写 `material: "304"` 等别名；② `material: 任意名称` + `material_properties: {youngs_modulus_Pa, poisson_ratio, density_kg_m3}`（导入为 `BOLT_MAT_nn`）；③ `material` 写模型中已有 ASCII 材料名且不给 properties。
- 必要输入：`position_mm`、`axis`、`diameter_mm`（或 `effective_diameter_mm`）、`connection: beam`、`reference_body`、`mobile_body`；`materials[].target` 必须同时覆盖这两个 body（例如规则 `body:all` 解析到 `[0,1]`）。
- 自动找孔：需要先用当前版本 `inventory` 重新盘点（输出圆柱面 `surface_type/radius_raw/axis_point_raw/axis_direction_raw`）；默认位置容差 0.5 mm、轴线 3°、孔径 0.55–1.45×名义半径；0 个/多个候选都会报出候选原因，不猜孔。手工兜底：`reference_face_ids: [id]` + `mobile_face_ids: [id]`（每侧 1 个面，必须属于对应 body）。
- 模板：`templates/bolt_connection_template.yaml`；完整说明/真机基准/边界：`docs/BOLT_CONNECTIONS.md`。夹具示例：`cases/_benchmarks/bolt_cover_case/case.yaml`。
- 不支持：`preload_N` 预紧、螺纹接触/摩擦/滑移、多材料或 workflow/动态链中的螺栓（会明确拒绝）。

## 几何前处理决策门（v0.9.0）

- 适用：任何模型到位后的 case。流程跑到几何前处理这一步时**必须由用户选择**：A 不优化 / B 优化·保守（只选模式）/ C 优化·精细（给一份 SIM-GEOM-OPT YAML）。Agent 按 `SKILL.md` 步骤 0 的模板提问，不得代选。
- case 字段（可选顶层块）：`geometry_optimization: {decision: ask|skip|optimize, mode: ..., config: ...}`。新模板默认 `ask`；未声明该块的旧 case 行为不变。`ask` 未固化时 `plan` 以退出码 3 报告待决策、`run-case` 拒绝启动。
- 执行：`prepare-case <case.yaml> --run-id p01 --decision skip|optimize [--mode structural] [--config geom.yaml]`，产物在 `<run-root>\<case_id>\prepare_p01\`。之后 `plan` / `run-case` 一律传它输出的 `case_prepared.yaml`。
- 选 B / C 的前提：已有源模型的 inventory，且载荷 / 固定 / 热源 / 对流 / 排除区的面选择器全部填好（螺栓用自动找孔即可）。`prepare-case` 会把这些关键面和螺栓孔面自动划进保护区，优化后重新盘点，并按"质心 + 面积"重映射 `face_ids`；任何一个对不上就失败并把派生 case 标记为不可用，不会带着错的面往下算。
- 退出码：0 成功；2 输入被拒绝（未做改动）；1 已优化但结果不可用（看 `preparation_result.json`，由用户决定重试或改选不优化）。
- 尚未做真机端到端验证；字段、产物与失败处理详见 `docs/GEOMETRY_OPTIMIZATION.md`。

## 建议用户交付的最小输入包

1. `CAD`：STEP（`.step/.stp`）或可在 Workbench 导入的格式，单位声明（通常 mm）。
2. 材料：每个体/体的物理名和目标牌号；显式 `properties`（E/ν/ρ）是 static、随机振动/谐响应/瞬态/疲劳/拓扑及全部 workflow 链的必需项；`steady_thermal` 可显式允许模型默认材料（`--allow-model-default-material`）或给 k/cp；SRS 可选显式单材料 E/ν/ρ override（k/cp、强度字段不接受）；`thermal_static_chain` 需统一材料卡 E/ν/ρ/k/cp。牌号库映射尚未实现，不会静默使用默认钢材。
3. 坐标系：清楚说明重力方向、载荷方向、固定面、发热体/面和功率 W、PSD/SRS 数据、谐响应频率范围/阻尼、瞬态时程、疲劳 S-N 曲线（用户提供）。
4. 如果只有几何位置/面描述：先 `inventory` 导出 body/face ID，再通过 `selection_rules` 指定；当前生产脚本不按“底面/安装孔”猜面。
5. 验收：材料强度/许用值、变形/应力/温度限值、网格收敛/允许偏差；没有这些则只报告数值与假设，不签发合格结论。

## 建议工作流

```powershell
# 以下命令在 ANSYS-SKILL 仓库根目录执行
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
$py="$PWD\.venv\Scripts\python.exe"   # 若根 .venv 尚未创建，按根 README 的说明安装

# 0. 几何前处理决策门（v0.9.0，必须先问用户）：plan 的 geometry_optimization_gate.pending=true 时退出码为 3，
#    按 SKILL.md 步骤 0 的模板询问用户后，三选一执行：
#      A 不优化      prepare-case G:\<case>\case.yaml --run-id p01 --decision skip
#      B 优化·保守   prepare-case G:\<case>\case.yaml --run-id p01 --decision optimize --mode structural
#      C 优化·精细   prepare-case G:\<case>\case.yaml --run-id p01 --decision optimize --config geom.yaml
#    B/C 需先有源模型的 inventory 与填好的 selection_rules；产物在 <run-root>\<case_id>\prepare_p01\，
#    走过决策门后下面三条命令改传其中的 case_prepared.yaml（未声明 decision=ask 的旧 case 可直接照下面跑）

& $py -X utf8 -m cae_auto.cli plan G:\<case>\case.yaml
& $py -X utf8 -m cae_auto.cli inventory G:\<case>\case.yaml --run-id inv01 --run-root G:\ansys_work\cae_auto\cases
# 用 inventory.json 的真实实体/面 ID 填写或修正 case.yaml 的 selection_rules
& $py -X utf8 -m cae_auto.cli run-case G:\<case>\case.yaml --run-id r01 --run-root G:\ansys_work\cae_auto\cases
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
| `templates/bolt_connection_template.yaml` | `static_loads` + `bolts[].connection=beam` | v0.8.0 简化梁螺栓连接（自动找孔/默认 304 不锈钢可改/抑制面绑定接触） |
| `templates/prestressed_modal_rv_case.yaml` | `static_structural → modal → random_vibration` | v0.6.0 基线链模板 |
| `templates/mesh_structural_template.yaml`、`templates/mesh_thermal_solid_template.yaml` | `mesh-structural` / `mesh-thermal` | 独立网格 spec（非 CaseSpec） |

- 新增模板的 `selection_rules` 为占位别名（`REPLACE_WITH_REAL_BODY_NAME` / face ID 1、2），需先 `plan` 预检并 `inventory` 后替换为真实 body/face ID；模板只启用本路由/链允许的字段，其余互斥块保持注释。
