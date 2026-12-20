# ANSYS-SKILL

ANSYS 自动仿真技能独立仓库，作为 [MAVIS](https://github.com/wsh1005266193-png/MAVIS) 的私有 Git 子模块做发布引用；**唯一源码维护位置仍是本仓库**（子技能 `sim-geom-opt` 也不再单设仓库/子模块）。仓库从阶段 B 环境基线扩展到带真实求解证据的统一 `run_case` 自动化工具链。当前版本：**v0.9.0**（v0.8.x 特性 + 几何前处理决策门 `prepare-case`；见 `VERSION`、`CHANGELOG.md`、`docs/GEOMETRY_OPTIMIZATION.md`、`docs/BOLT_CONNECTIONS.md`）。

## 内容

```text
SKILL.md                              # 当前技能入口、能力范围与失败边界
pyproject.toml                        # cae_auto 包与依赖
requirements.txt                      # 本机已实测直接依赖
src/cae_auto/                         # 契约、规划、ANSYS 适配器、pipeline、CLI、RunManifest、RST 读取
src/cae_auto/geometry_optimization.py # 可选几何前处理桥接（独立子进程调用子技能 subskills/sim-geom-opt）
src/cae_auto/case_preparation.py      # 几何前处理决策门的执行 prepare-case（v0.9.0：自动保护区、强制重盘点、选择器重映射、派生 case）
src/cae_auto/meshing/                 # 独立网格能力：common / backends / structural / thermal(仅固体)
config/defaults.yaml                  # 已实现默认值参考表（非运行时加载；仅 mesh_defaults.yaml 被网格模块加载）
config/mesh_defaults.yaml             # 结构 / 热固体两套独立网格默认（尺寸、三档倍率、门槛）
templates/user_case_full_template.yaml# 全域字段参考模板（非一键可跑组合，按 plan 选定单一路由/链后启用对应块）
templates/prestressed_modal_rv_case.yaml # v0.6.0 基线链模板（Static→预应力 Modal→随机振动）
templates/harmonic_response_template.yaml, transient_structural_template.yaml,
templates/static_fatigue_template.yaml, static_topology_optimization_template.yaml,
templates/thermal_static_chain_template.yaml # v0.7.0 五条链合法输入模板
templates/bolt_connection_template.yaml # v0.8.0 简化梁螺栓连接模板（自动找孔/默认304不锈钢可改）
templates/mesh_structural_template.yaml, mesh_thermal_solid_template.yaml # 网格 spec 模板
LICENSE                               # MIT License（任何人可使用/修改/分发/商用，保留版权与许可声明）
docs/ANSYS_AUTO_SIMULATION_PLAN.md    # 批准方案与逐轮变更
docs/USER_INPUT_GUIDE.md              # 当前路由边界、输入要求、操作步骤
docs/WORKFLOW_CHAINS.md               # v0.7.0 九条 workflow 链：语法、物理语义、假设、扩展点与模板索引
docs/GEOMETRY_OPTIMIZATION.md         # 几何前处理决策门（v0.9.0）：prepare-case、自动保护区、选择器重映射与失败处理
docs/MESHING.md                       # 网格能力使用指南、门槛、证据与边界
docs/BOLT_CONNECTIONS.md              # v0.8.0 简化螺栓梁连接：原理、字段、默认304材料、找孔规则与真机结果
docs/mesh_fluid_notes.md              # Fluent 流体分支探测记录与“不做”范围结论
docs/阶段A_方案设计.md / 阶段B_环境实测报告.md # 历史基线（保留）
cases/_benchmarks/                    # 真实夹具与契约样例
cases/_benchmarks/prestressed_rv_case/ # v0.6.0 链式基准：Static→预应力 Modal→+Y PSD 随机振动
cases/mesh/                           # 结构/热固体网格基准 spec 与真实件 DZ097 参考件
tests/unit/, tests/integration/       # 离线单测（最新基线见 CHANGELOG.md）与真实求解驱动
reports/*.md                          # 验证报告/复核记录（Markdown 摘要）
subskills/sim-geom-opt/               # 几何前处理子技能（独立 venv，可选 optimize-geometry 桥接调用）
subskills/ansys-fluent-visualization/ # Fluent 可视化子技能
scripts/, configs/                    # 旧阶段 B 入口与旧参数模板（configs/ 非 CaseSpec/run_case 输入）
```

## 快速使用

推荐 Windows + Python 3.12。若仓库根目录没有 `.venv`，先创建并安装依赖；已有可跳过：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

依赖分层：`pyproject.toml` 核心依赖仅 `pydantic` + `PyYAML`；PyAnsys/可视化/测试/夹具生成放在 extras（`ansys`、`fluent`、`test`、`dev`）。`requirements.txt` 是本机 ANSYS 2025 R2 实测的完整环境锁定（含 PyAnsys 包与仅用于夹具生成的 gmsh），可直接整份安装；按需安装示例：`.\.venv\Scripts\python.exe -m pip install -e ".[ansys,test]"`（Fluent 可视化/环境基线用 `fluent`，夹具生成用 `dev`）。

以下命令均在 ANSYS-SKILL 仓库根目录执行：


```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH="$PWD\src"
$py = "$PWD\.venv\Scripts\python.exe"
& $py -m pytest -q tests\unit        # 离线单测；部分测试依赖本机真实运行目录

# 步骤 0（v0.9.0 决策门，必须先问用户）：plan 的 geometry_optimization_gate.pending=true 时退出码为 3；
# 让用户选择后执行下面之一，产物 <run-root>\<case_id>\prepare_p01\case_prepared.yaml 交给下面三条命令
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision skip                            # A 不优化
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision optimize --mode structural    # B 优化·保守
# C 优化·精细：在 B 的基础上加 --config geom.yaml；详见 SKILL.md 步骤 0 与 docs/GEOMETRY_OPTIMIZATION.md

# 标准流程：离线预检 -> 真实几何盘点（导入 STEP 后拿 body/face ID）-> 求解
& $py -X utf8 -m cae_auto.cli plan <case.yaml>
& $py -X utf8 -m cae_auto.cli inventory <case.yaml> --run-id inv01
& $py -X utf8 -m cae_auto.cli run-case <case.yaml> --run-id r01

# 仅划分网格（不求解）：结构 / 固体热；--all-levels 在单次 Workbench/Mechanical 会话内完成三档
# 独立命令，不接入 run-case；需要先对当前模型 inventory
& $py -X utf8 -m cae_auto.cli mesh-structural cases\mesh\structural_beam_refined\mesh_spec.yaml --run-id m01 --level medium
& $py -X utf8 -m cae_auto.cli mesh-thermal cases\mesh\thermal_solid_beam\mesh_spec.yaml --run-id t01 --level medium

# v0.6.0 多任务块链：Static Structural → 预应力 Modal → 基础 PSD Random Vibration
& $py -X utf8 -m cae_auto.cli plan      cases\_benchmarks\prestressed_rv_case\case.yaml
& $py -X utf8 -m cae_auto.cli run-case  cases\_benchmarks\prestressed_rv_case\case.yaml --run-id r01

# v0.7.0 新链示例：把 templates\ 下对应模板复制到案件目录（与 input\ 模型同级），
# 按 inventory 结果填好真实 body/face ID 后先 plan 再 run-case：
# & $py -X utf8 -m cae_auto.cli plan      G:\<case>\case.yaml
```

每次 `run-case` 写出 `pipeline_result.json`、`run_manifest.json`（证据/SHA-256）、解析审计和原生 Workbench 运行证据到 ASCII 外部运行目录（默认 `G:\ansys_work\cae_auto\cases\<case_id>\<run_id>`）。本地 `.venv/`、`logs/`、缓存和原始许可明细不入库。

## 当前能力边界

- **v0.6.x 已真实验证**：几何盘点；静力多载荷/多材料；稳态热（模型默认或显式 k/cp）；单材料基础随机振动 PSD；SRS 响应谱（v0.7.0 起可选显式单材料 E/ν/ρ override，k/cp 与强度字段不接受）；无机械载荷的单向热→结构耦合；RunManifest。
- **多任务块链（v0.6.0 引入，v0.6.1 验证，v0.7.0 扩展为 9 条）**：`workflow` 声明式链。v0.6.0 基线链 `static_structural → modal → random_vibration`（Static Structural 的重力/多 force/pressure 产生预应力 → 预应力 Modal → 基础 PSD 随机振动；单材料/单活动体/显式 E/ν/ρ，固定约束只加在 Static 并通过预应力链传递；`PreStressEnvironmentModalIC` / `ModalEnvironmentPSDIC` 链接与求解日志 `PRESTRESS EFFECTS INCLUDED IF AVAILABLE ... YES` 均有真机证据：`G:\ansys_work\cae_auto\cases\prestressed_rv_case\chain05`，用户测试副本与关键证据在 `G:\测试文件\`）。v0.7.0 起同一 `workflow` 机制已接入 9 条链：`static→modal`、`static→modal→random_vibration`、`modal→random_vibration`、`modal→response_spectrum_srs`、`modal→harmonic_response`、`modal→transient_structural`、`steady_thermal→static_structural`、`static→fatigue`、`static→topology_optimization`；模板见 `templates/`，语法与限制见 `docs/WORKFLOW_CHAINS.md`。未列出的链/分支 DAG 仍由 `plan`/`run-case` 显式拒绝。
- **v0.6.1 复核加固**：`run_case` 现在强制校验 `readback_status=OK`、状态 `Solved`、指标有限且单位换算为 SI；全部求解模板关闭 `UseAdaptiveSizing` 并回读实际网格尺寸（失败即 FAIL）；`plan`/`preview` 的 `one_shot_supported` 要求无 blockers 并覆盖 workflow 范围校验；`observed_inventory.json` 需带匹配的 `model_sha256`（缺失需显式 `--allow-unverified-inventory`，不匹配始终拒绝）；求解前冻结输入快照/哈希；`SolverLease` 增加 token 与陈旧锁回收、统一总超时预算；默认值参考表 `config/defaults.yaml` 已与实现对齐。详见 `CHANGELOG.md` 的 `[0.6.1]` 与 `reports/G6_prestressed_modal_random.md`。
- **v0.7.0 扩展单组与组合链**：新增 `harmonic_response`（MSUP；`modal→harmonic_response`）、`transient_structural`（v1 仅 MSUP；`modal→transient_structural`；direct 被 v252 只读接口阻塞）、`static_fatigue`（`static_structural→fatigue`，StressLife+S-N 曲线）、`static_topology_optimization`（`static_structural→topology_optimization`，密度基拓扑优化）与 `thermal_static_chain`（`steady_thermal→static_structural`，统一材料卡 E/ν/ρ/k/cp + Imported Body Temperature）。同时新增 `static_prestressed_modal`（`static_structural→modal`）、`modal→random_vibration`、`modal→response_spectrum_srs` workflow 包装。所有上述链均有真机基准（详见 `CHANGELOG.md` `[0.7.0]` 与 `G:\测试文件\phase*` 证据目录）。**尚未接入**：预应力 SRS、预应力 harmonic/transient 组合、热-结构的下游模态/振动/谐响应/瞬态链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链；拓扑 `smoothing/export_stl` 为 WARN-only。详见 `CHANGELOG.md`。
- **v0.8.0 简化梁螺栓连接（`static_loads` + `bolts[].connection=beam`）**：电源腔体 + 盖板这类装配可不用细节螺纹，也不把贴合面 bonded；每颗螺钉用一根圆截面等效梁连接参考/移动零件的同轴孔圆柱面，自动抑制两零件间自动生成的 ContactRegion。`inventory` 新增圆柱面几何（类型/半径/轴线点/轴向），自动找孔（容差与歧义报错）并支持 `reference_face_ids`/`mobile_face_ids` 手工兜底；默认螺钉材料 **304 不锈钢**（E=193 GPa、ν=0.30、ρ=7930 kg/m³，导入为 `BOLT_304_STAINLESS`），`material` / `material_properties` 可随时改。真机基准见 `docs/BOLT_CONNECTIONS.md`：同夹具下 4 根梁螺栓最大位移 `1.7110e-5 m`，而保留面 Bonded 的基线仅 `1.1785e-7 m`（面绑定约 145 倍过刚）。v1 仅单材料 `static_loads`，不含预紧/螺纹接触/多材料/动态链螺栓。
- **几何前处理决策门（v0.9.0；子技能 v0.4.0 引入）**：流程跑到几何前处理这一步必须由用户选择"不优化 / 优化·保守 / 优化·精细"（case 的 `geometry_optimization.decision`，新模板默认 `ask`：`plan` 以退出码 3 报告待决策、`run-case` 拒绝启动）。用户的选择由 `prepare-case` 执行：载荷 / 约束 / 热源 / 对流 / 螺栓孔面自动保护区 → 调用 `optimize-geometry`（独立子进程调用 `subskills/sim-geom-opt`，支持结构、稳态热、瞬态热、Icepak 四类清理；不划网格、不启动求解）→ 优化后强制重新 `inventory` → 选择器按"质心 + 面积"重映射并校验，对不上即失败并把派生 case 标记为不可用。未声明该块的旧 case 与单独使用 `optimize-geometry` 的行为不变。离线单测覆盖，**尚未做真机端到端验证**；详见 `docs/GEOMETRY_OPTIMIZATION.md`。`inventory` 自 v0.5.0 起输出含 `model_sha256`（模型文件 SHA-256，供网格与流水线绑定核对）。
- **独立网格能力（v0.5.0）**：`mesh-structural` 与 `mesh-thermal`（仅 `medium: solid` 固体导热）为两条独立 Mechanical mesh-only 命令：auto/显式尺寸、body/face 局部 sizing、GenerateMesh 后控制项回读核对（含显式关闭 `UseAdaptiveSizing` 使全局 `ElementSize` 真正生效）、原生体积指标门槛（ElementQuality/Skewness/AspectRatio/JacobianRatio）与 ANSYS 原生 Warning/Error 统计、自动导出 `mesh_preview.png`、RunManifest；`--all-levels` 在**单次 Workbench/Mechanical 会话**内完成三档（结构梁三档 65.9 s、热固体三档 67.1 s，≈单档一次冷启动）。**不做 Fluent 流体/共轭传热网格**（`medium: fluid` 显式拒绝）；`MeshOptimization/TargetQuality` 已评估但暂缓、不在默认中。详见 `docs/MESHING.md`。
- **尚不支持自动调度**：`static→modal→SRS`、预应力 harmonic/transient 组合、热-结构的下游动力学链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、多材料热/动态、多活动体/接触装配、多材料或动态链中的螺栓、螺栓预紧/螺纹接触/摩擦滑移、瞬态 direct 法、谐响应 full 法、塑性/接触非线性等。`plan`/resolver 会显式拒绝，`templates` 注释了字段状态。
- **默认假设**必须透明：随机振动当前 1% 阻尼/6 阶；SRS 2% 阻尼/CQC；热-结构原型默认材料；显式材料属性在未实现路由会被拒绝而不是忽略。
- ANSYS 2025 R2（v252）为第三方整合安装，Mechanical 当前可用；直接 MAPDL solver 许可 node-lock 阻塞，伪验证模式必须失败。
- `SKILL.md` 是能力与安全边界的主入口，报告 `reports/*.md` 记录真实数值与限制。

## 同步

本仓库为私有 `wsh1005266193-png/ANSYS-SKILL`；`G:\GITHUB\MAVIS` 通过子模块 `ANSYS-SKILL` 引用。**MAVIS 里的子模块仅作发布引用指针，不承载第二份源码**：更新时先推送本仓库 main，再在 MAVIS 更新该子模块指针即可。几何前处理子技能位于本仓库 `subskills/sim-geom-opt/`，不再单独作为子模块维护；本机 DSH `~/.dsh/skills/ansys-automation` 通过目录联接发现本仓库，另有 `~/.dsh/skills/sim-geom-opt` 指向该子技能。详见仓库根 `SKILL.md`。

## 许可证

MIT License：任何人可免费使用、复制、修改、合并、发布、分发、再许可和/或销售本软件副本，仅需保留版权声明与许可声明。全文见根目录 `LICENSE`。
