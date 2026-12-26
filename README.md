# ANSYS-SKILL

ANSYS 自动仿真技能独立仓库，作为 [MAVIS](https://github.com/wsh1005266193-png/MAVIS) 的私有 Git 子模块做发布引用；**唯一源码维护位置仍是本仓库**（子技能 `sim-geom-opt` 也不再单设仓库/子模块）。仓库从阶段 B 环境基线扩展到带真实求解证据的统一 `run_case` 自动化工具链。当前版本：**v1.3.9**（v1.3.9：材质牌号库扩充——按机械工程知识库《02_工程材料.md》新增 44 个常用金属牌号（碳钢/合金钢/不锈钢/铸铁/铝合金各状态/铜合金/钛镁锌合金，含别名），`config/material_library.yaml` 现共 46 个牌号并同步 `materials/engineering_data/ANSYS-SKILL-Materials.xml`；UI 输入牌号可联想并自动带出物性；物理求解语义不变；历史 v1.3.8：架构治理阶段 1–3——Core 重复 helper 收口到 `_utils`/`ansys/_iron_helpers`/`planning/_common`（保留旧私有符号/错误文案/边界），全部子命令 `--json-out` 原子写盘、`scripts/export_schemas.py` + `schemas/`、Route Registry 影子（20 条路由元数据）、IronPython 模板片段抽离试点（`harmonic_response` 已通过 v252 真机烟测）、M-10 standalone 租约失败 scaffold 清理；物理求解语义不变；历史 v1.3.7：评审剩余 P2 分模块清理——网格/后处理/装配工程数据/收敛复核稳定性与边界加固、子技能 v0.1.5 拒绝覆盖与回读对账；历史 v1.3.6：网格评审 P1-5/P1-6 共用层重构——Mechanical 控制脚本 helper/控制/指标/阈值单一来源，structural 与 thermal-solid 的 contract/planner/runner 抽取共用核心并修复 `controls_section` 漂移；历史 v1.3.5：评审 P2 稳定性整改——暂存文件名冲突防护、SolverLease 原子发布/跨平台进程树终止、材质库同步失败原子回滚；历史 v1.3.4：评审 P0/P1 整改——回读校验门、element-size 预检冲突、run 暂存清理/证据哈希核对、study 并发锁、装配环境隔离与配置快照、Engineering Data XML 校验、网格/后处理/收敛与复核 fail-closed、子技能深孔与圆角约束等；历史 v1.3.3：新增离线 RST→3D 可视化导出命令 `export-viz`，供独立 UI `ANSYS-SKILL-UI` three.js 查看器消费；历史 v1.3.1：显式 `analysis_chain` 链选择门、`cae-auto chains` 链目录/可行性检查、单分析 `transient_thermal`、5 条新结果传递链（`steady_thermal→transient_thermal`、`static_structural→transient_structural` 快捷、`static_structural→modal→response_spectrum_srs`、`static_structural→modal→harmonic_response`、`static_structural→modal→transient_structural`）、`shared_model` 共享模型组执行器与链审计；文档见 `docs/WORKFLOW_CHAINS.md` §8、`docs/ADDING_CHAIN.md`、`docs/ROADMAP.md`、`GLOSSARY.md`、`docs/adr/`；真机证据见 `docs/VERIFIED_MATRIX.md`。历史 v1.3.0：v1.2.0 评审整改 Batch 1–3 + 5 离线代码 + Batch 4 真机验证：热静力 unit_sync/必交文件、收敛安全语义、N1 回读、预检四态、study 基线、staging/manifest、模态覆盖、回读比对、四栏 review/adoption、study 收敛登记复用、峰值定位、convergence study 复用、paths/doctor/门禁脚本/source_revision；**Batch 4 真机已通过：热静力链、N1 探针、DZ097 T1/T2、release_check 9/9，见 `docs/VERIFIED_MATRIX.md`**；历史 v1.2.0 网格子模块批次 2：方法控制、自动加密建议/规则选面、balanced 门禁、优化/自适应 opt-in；批次 1：能力基线同 v1.0.0 定版：门 1 装配模式逐件优化与装配（skip/conservative/fine/custom）+ 统一材质牌号库与 Engineering Data + 多材料静态+重力/多力/压力+简化梁螺栓 + 预应力 RV 链多材料/多体/梁螺栓 + `StandardNMM` 单位制同步 + 两个决策门：模型级 `start-case`/study 目录、case 级 `case.mesh` 与 `mesh-convergence` 收敛研究；定版真机验收 DZ097 腔体+盖板+8×M3 螺栓全流程，见 `CHANGELOG.md` `[1.0.0]`；定版归档快照见 `G:\AI\05_archive\snapshots\ANSYS-SKILL-v1.0.0\`）。

## 内容

```text
SKILL.md                              # 当前技能入口、能力范围与失败边界
pyproject.toml                        # cae_auto 包与依赖
requirements.txt                      # 本机已实测直接依赖
src/cae_auto/                         # 契约、规划、ANSYS 适配器、pipeline、CLI、RunManifest、RST 读取
src/cae_auto/geometry_optimization.py # 可选几何前处理桥接（独立子进程调用子技能 subskills/sim-geom-opt）
src/cae_auto/case_start.py            # 门 1 start-case（v0.10.0）：单模型 + 装配模式（逐件优化→compound 装配→盘点 body↔role→骨架 case/study.json）
src/cae_auto/assembly_input.py        # 门 1 装配模式契约（v0.10.0）：assembly.yaml + gate1_decisions.yaml 解析校验
src/cae_auto/materials.py             # v0.11.0 统一材质层：材质牌号库加载、别名查表、显式优先与按路由字段过滤
src/cae_auto/study.py                 # study.json 读写、run 登记、mesh_gate、study-status 过期检测（v0.9.1）
src/cae_auto/convergence.py           # 门 2 选项 D mesh-convergence：多档尺寸求解与指标对比（v0.9.1）
src/cae_auto/paths.py                 # v1.3.0 路径集中（CAE_AUTO_* 环境变量；旧 G: fallback）与 doctor 环境检查
src/cae_auto/staging.py               # v1.3.0 输入不可变快照（case/inventory/几何副本先写后哈希）
src/cae_auto/quantity.py              # v1.3.0 Mechanical 量纲解析（大小写敏感 MN/mN 等）+ SI 归一
src/cae_auto/verification.py          # v1.3.0 初始指标 vs 回读比对（1x/4x 分组、fail-closed 容差）
src/cae_auto/review.py                # v1.3.0 四栏 review_summary + adoption.json 校验/记录
src/cae_auto/planning/modal_plan.py   # v1.3.0 RV maximum_modes/target 解析与模态覆盖评估
src/cae_auto/planning/chain_catalog.py # v1.3.1 链目录：result_coupled/shared_model/single、状态与可行性判定
src/cae_auto/planning/chain_gate.py    # v1.3.1 链选择门、chain_audit/options、legacy workflow/单族兼容与告警
src/cae_auto/planning/shared_model_resolver.py # v1.3.1 shared_model 共享模型组解析（≥2 不同基础分析、共享材料/网格）
src/cae_auto/ansys/shared_model.py     # v1.3.1 shared_model Mechanical 单模板多分析执行器（无结果传递，独立求解）
src/cae_auto/planning/transient_thermal_resolver.py / ansys/transient_thermal.py # v1.3.1 线性瞬态热单分析
src/cae_auto/planning/thermal_transient_chain_resolver.py / ansys/thermal_transient_chain.py # v1.3.1 稳态热→瞬态热（Workbench 链接系统）
src/cae_auto/planning/prestressed_modal_harmonic_resolver.py / ansys/prestressed_modal_harmonic.py # v1.3.1 静力→模态→谐响应
src/cae_auto/planning/prestressed_modal_transient_resolver.py / ansys/prestressed_modal_transient.py # v1.3.1 静力→模态→瞬态结构（含 static→transient 快捷）
src/cae_auto/planning/prestressed_modal_shock_resolver.py / ansys/prestressed_modal_shock.py # v1.3.1 静力→模态→响应谱 SRS
src/cae_auto/post/peak.py             # v1.3.0 locate-stress-peak 峰值/面匹配/局部加密建议
src/cae_auto/post/viz_export.py       # v1.3.3 export-viz 离线 RST → 3D 可视化 JSON（外表面三角网/节点场/峰值，不重开 ANSYS）
scripts/precheck_gate.py              # v1.3.0 离线门禁（pytest + 预检矩阵 + 四入口 + manifest 校验）
scripts/release_check.py              # v1.3.0 真机门禁与矩阵（无 ANSYS 输出 unavailable 退出 2）
scripts/build_review_bundle.py        # v1.3.0 评审/封版包全引用 included/missing/omitted + SHA256SUMS
src/cae_auto/ansys/mesh_script.py     # 15 个求解模板共享的 IronPython 网格段（case.mesh explicit 时附加控制与质量探针）
src/cae_auto/meshing/                 # 独立网格能力：common / backends / structural / thermal(仅固体)
config/defaults.yaml                  # 已实现默认值参考表（非运行时加载；仅 mesh_defaults.yaml 被网格模块加载）
config/material_library.yaml          # v0.11.0 材质牌号库（5052-H34 / 6061-T651 等；case 只写 grade 时按此查物性）
src/cae_auto/engineering_data.py      # v0.12.0 Workbench Engineering Data 集成：MatML 生成/同步/命名材料 override
materials/engineering_data/ANSYS-SKILL-Materials.xml # v0.12.0 生成物：Workbench Engineering Data 用户库（已在本机注册为 ANSYS-SKILL-Materials）
config/mesh_defaults.yaml             # 结构 / 热固体两套独立网格默认（尺寸、三档倍率、门槛）
templates/user_case_full_template.yaml# 全域字段参考模板（含 mesh 块注释示例；非一键可跑组合，按 plan 选定单一路由/链后启用对应块）
templates/prestressed_modal_rv_case.yaml # v0.6.0 基线链模板（Static→预应力 Modal→随机振动）
templates/harmonic_response_template.yaml, transient_structural_template.yaml,
templates/static_fatigue_template.yaml, static_topology_optimization_template.yaml,
templates/thermal_static_chain_template.yaml # v0.7.0 五条链合法输入模板
templates/transient_thermal_template.yaml # v1.3.1 单瞬态热模板
templates/steady_thermal_transient_thermal_template.yaml, templates/static_modal_harmonic_response_template.yaml,
templates/static_modal_response_spectrum_srs_template.yaml, templates/static_modal_transient_structural_template.yaml,
templates/static_transient_structural_template.yaml, templates/shared_model_template.yaml # v1.3.1 新链与 shared_model 模板
templates/bolt_connection_template.yaml # v0.8.0 简化梁螺栓连接模板（自动找孔/默认304不锈钢可改）
templates/assembly_input.yaml, gate1_decisions.yaml # v0.10.0 门 1 装配模式：装配清单 + 逐件决策（四选一）模板
templates/mesh_structural_template.yaml, mesh_thermal_solid_template.yaml # 网格 spec 模板
LICENSE                               # MIT License（任何人可使用/修改/分发/商用，保留版权与许可声明）
docs/ANSYS_AUTO_SIMULATION_PLAN.md    # 批准方案与逐轮变更
docs/USER_INPUT_GUIDE.md              # 当前路由边界、输入要求、操作步骤
docs/WORKFLOW_CHAINS.md               # v1.3.1 链选择门、14 条结果链、shared_model、transient_thermal 与物理语义
GLOSSARY.md / docs/ADDING_CHAIN.md / docs/ROADMAP.md / docs/adr/ # 术语表、接链标准工作流、路线图与架构决策记录
docs/GEOMETRY_OPTIMIZATION.md         # 门 1 与 study（v0.9.1）：start-case、study 目录、study-status、run-case --study、单独 optimize-geometry
docs/MESHING.md                       # 网格能力使用指南、门槛、证据与边界（v0.9.1 含 case.mesh 契约与 mesh-convergence）
docs/BOLT_CONNECTIONS.md              # v0.8.0 简化螺栓梁连接：原理、字段、默认304材料、找孔规则与真机结果
docs/mesh_fluid_notes.md              # Fluent 流体分支探测记录与“不做”范围结论
docs/阶段A_方案设计.md / 阶段B_环境实测报告.md # 历史基线（保留）
cases/_benchmarks/                    # 真实夹具与契约样例
cases/_benchmarks/prestressed_rv_case/ # v0.6.0 链式基准：Static→预应力 Modal→+Y PSD 随机振动
cases/_benchmarks/{transient_thermal,transient_thermal_hist,steady_transient_thermal,static_modal_harmonic,static_modal_srs,static_modal_transient,static_transient_direct,shared_static_steady,shared_steady_transient,shared_static_modal,shared_modal_transient}/ # v1.3.1 新链/shared_model 基准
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

# 步骤 0 门 1（v0.10.0，必须先问用户）：start-case 建 study 目录（默认 study 根
#   G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\studies；study 目录 <study-root>\<study-id>\）
#   产出最终模型、盘点与骨架 03_case\case.yaml；退出码 0 成功 / 1 运行失败 / 2 拒绝
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision skip --study-id <study-id>                        # A 不优化
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision optimize --study-id <study-id> --mode structural # B 优化·保守
# C 优化·精细：在 B 的基础上加 --config geom.yaml；详见 SKILL.md 步骤 0 与 docs/GEOMETRY_OPTIMIZATION.md
# 装配模式（v0.10.0）：逐件问用户 A/B/C/D 写入 gate1_decisions.yaml（D=自定义，Agent 生成 YAML 回显确认）
& $py -X utf8 -m cae_auto.cli start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <study-id>

# 步骤 1：读 <study>\02_inventory\observed_inventory.json 的面清单（id/area_raw/centroid_raw/surface_type），
#   把清单给用户手动点选 face id 写进 selection_rules；补全 case.yaml 的 materials/loads/supports；
#   再按门 2 用户决定写 mesh: {decision: ask|default|explicit|convergence}（骨架为 ask；不写 mesh 等同 default；
#   网格设置项只在 explicit 下允许；ask 时 plan 退出码 3；convergence 时改跑 mesh-convergence）

# 标准流程：离线预检 -> 求解（--study 把运行落到 <study>\runs\<case_id>\<run_id> 并登记 study.json）-> 查过期
& $py -X utf8 -m cae_auto.cli plan <study>\03_case\case.yaml
& $py -X utf8 -m cae_auto.cli run-case <study>\03_case\case.yaml --run-id r01 --study <study>
& $py -X utf8 -m cae_auto.cli study-status <study>
# 单独盘点（老流程/自定义模型；start-case 已自动对最终模型盘点一次）：
# & $py -X utf8 -m cae_auto.cli inventory <case.yaml> --run-id inv01
# 网格收敛研究（要求 case.mesh.decision: convergence；--inventory 可选，缺省自动查 case 同目录或 study 的 02_inventory/observed_inventory.json）：
# & $py -X utf8 -m cae_auto.cli mesh-convergence <case.yaml> --run-id c01 --sizes 2.8,2.0,1.43 --tolerance 0.05

# 仅划分网格（不求解，预览/评估）：结构 / 固体热；--all-levels 在单次 Workbench/Mechanical 会话内完成三档
# 独立命令（独立 mesh spec、不消费 case.yaml）；求解阶段的精细网格设置走 case.mesh；需要先对当前模型 inventory
& $py -X utf8 -m cae_auto.cli mesh-structural cases\mesh\structural_beam_refined\mesh_spec.yaml --run-id m01 --level medium
& $py -X utf8 -m cae_auto.cli mesh-thermal cases\mesh\thermal_solid_beam\mesh_spec.yaml --run-id t01 --level medium

# v0.6.0 多任务块链：Static Structural → 预应力 Modal → 基础 PSD Random Vibration
& $py -X utf8 -m cae_auto.cli plan      cases\_benchmarks\prestressed_rv_case\case.yaml
& $py -X utf8 -m cae_auto.cli run-case  cases\_benchmarks\prestressed_rv_case\case.yaml --run-id r01

# v0.7.0 新链示例：把 templates\ 下对应模板复制到案件目录（与 input\ 模型同级），
# 按 inventory 结果填好真实 body/face ID 后先 plan 再 run-case：
# & $py -X utf8 -m cae_auto.cli plan      G:\<case>\case.yaml
```

每次 `run-case` 写出 `pipeline_result.json`、`run_manifest.json`（证据/SHA-256）、解析审计和原生 Workbench 运行证据到 ASCII 外部运行目录（默认 `G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases\<case_id>\<run_id>`；`--study <study>` 时为 `<study>\runs\<case_id>\<run_id>` 并在 `study.json` 登记本次运行）。本地 `.venv/`、`logs/`、缓存和原始许可明细不入库。

## 当前能力边界

- **v0.6.x 已真实验证**：几何盘点；静力多载荷/多材料；稳态热（模型默认或显式 k/cp）；单材料基础随机振动 PSD；SRS 响应谱（v0.7.0 起可选显式单材料 E/ν/ρ override，k/cp 与强度字段不接受）；无机械载荷的单向热→结构耦合；RunManifest。
- **多任务块链（v0.6.0 引入，v0.6.1 验证，v0.7.0 扩展为 9 条）**：`workflow` 声明式链。v0.6.0 基线链 `static_structural → modal → random_vibration`（Static Structural 的重力/多 force/pressure 产生预应力 → 预应力 Modal → 基础 PSD 随机振动；单材料/单活动体/显式 E/ν/ρ，固定约束只加在 Static 并通过预应力链传递；`PreStressEnvironmentModalIC` / `ModalEnvironmentPSDIC` 链接与求解日志 `PRESTRESS EFFECTS INCLUDED IF AVAILABLE ... YES` 均有真机证据：`G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases\prestressed_rv_case\chain05`，用户测试副本与关键证据在 `G:\AI\04_tests\`）。v0.7.0 起同一 `workflow` 机制已接入 9 条链：`static→modal`、`static→modal→random_vibration`、`modal→random_vibration`、`modal→response_spectrum_srs`、`modal→harmonic_response`、`modal→transient_structural`、`steady_thermal→static_structural`、`static→fatigue`、`static→topology_optimization`；模板见 `templates/`，语法与限制见 `docs/WORKFLOW_CHAINS.md`。未列出的链/分支 DAG 仍由 `plan`/`run-case` 显式拒绝。
- **v0.6.1 复核加固**：`run_case` 现在强制校验 `readback_status=OK`、状态 `Solved`、指标有限且单位换算为 SI；全部求解模板关闭 `UseAdaptiveSizing` 并回读实际网格尺寸（失败即 FAIL）；`plan`/`preview` 的 `one_shot_supported` 要求无 blockers 并覆盖 workflow 范围校验；`observed_inventory.json` 需带匹配的 `model_sha256`（缺失需显式 `--allow-unverified-inventory`，不匹配始终拒绝）；求解前冻结输入快照/哈希；`SolverLease` 增加 token 与陈旧锁回收、统一总超时预算；默认值参考表 `config/defaults.yaml` 已与实现对齐。详见 `CHANGELOG.md` 的 `[0.6.1]` 与 `reports/G6_prestressed_modal_random.md`。
- **v0.7.0 扩展单组与组合链**：新增 `harmonic_response`（MSUP；`modal→harmonic_response`）、`transient_structural`（v1 仅 MSUP；`modal→transient_structural`；direct 被 v252 只读接口阻塞）、`static_fatigue`（`static_structural→fatigue`，StressLife+S-N 曲线）、`static_topology_optimization`（`static_structural→topology_optimization`，密度基拓扑优化）与 `thermal_static_chain`（`steady_thermal→static_structural`，统一材料卡 E/ν/ρ/k/cp + Imported Body Temperature）。同时新增 `static_prestressed_modal`（`static_structural→modal`）、`modal→random_vibration`、`modal→response_spectrum_srs` workflow 包装。所有上述链均有真机基准（详见 `CHANGELOG.md` `[0.7.0]` 与 `G:\AI\04_tests\phase*` 证据目录）。**尚未接入**：预应力 SRS、预应力 harmonic/transient 组合、热-结构的下游模态/振动/谐响应/瞬态链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链；拓扑 `smoothing/export_stl` 为 WARN-only。详见 `CHANGELOG.md`。
- **v0.8.0 简化梁螺栓连接（`static_loads` + `bolts[].connection=beam`）**：电源腔体 + 盖板这类装配可不用细节螺纹，也不把贴合面 bonded；每颗螺钉用一根圆截面等效梁连接参考/移动零件的同轴孔圆柱面，自动抑制两零件间自动生成的 ContactRegion。`inventory` 新增圆柱面几何（类型/半径/轴线点/轴向），自动找孔（容差与歧义报错）并支持 `reference_face_ids`/`mobile_face_ids` 手工兜底；默认螺钉材料 **304 不锈钢**（E=193 GPa、ν=0.30、ρ=7930 kg/m³，导入为 `BOLT_304_STAINLESS`），`material` / `material_properties` 可随时改。真机基准见 `docs/BOLT_CONNECTIONS.md`：同夹具下 4 根梁螺栓最大位移 `1.7110e-5 m`，而保留面 Bonded 的基线仅 `1.1785e-7 m`（面绑定约 145 倍过刚）。v1 仅单材料 `static_loads`，不含预紧/螺纹接触/多材料/动态链螺栓。
- **门 1 装配模式（v0.10.0）**：多零件装配（腔体+盖板、多盖板、PCB/FR4 等）用 `assembly.yaml` 声明 N 个单实体子零件 + `gate1_decisions.yaml` 逐件记录用户选择（`skip` 不优化 / `conservative` 优化·保守 / `fine` 优化·精细(SIM-GEOM-OPT YAML) / `custom` 自定义：用户写要删什么/留什么/保护哪里，Agent 生成 YAML 回显确认并把原话记入 `request`）；`start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <id>` 逐件独立优化 `01_geometry/parts/<id>/optimized.step` 后按清单顺序 compound 装配为 `final.step`（不融合），真机盘点一次后用体积+面数+顶点数指纹把 body 绑定回 role（`body_roles`），骨架 case 预填 `body:<role>` selection_rules；写 `assembly_manifest.json`/`optimization_summary.json`/`study.json`。建目录前校验清单/决策/单 solid/配置（退出码 2）；失败自动清理新建 study 目录（退出码 1）。MVP 不做摆放变换、不自动保护区/重映射。子技能 `sim-geom-opt` v0.1.3 新增 `assemble` 子命令。
- **统一材质层（v0.11.0）**：`config/material_library.yaml` 牌号库（内置 `5052-H34`、`6061-T651`，含 aliases 与来源注释）；`case.yaml` 的 `materials[]` 可只写 `grade` 省略 `properties`，按库解析 E/ν/ρ（热路由取 k/cp）；显式 `properties` 永远优先且保持未应用字段拒绝语义。已接入 `static_loads`（含螺栓）、`static_multimaterial`、`random_vibration`、`harmonic_response`、`transient_structural`、`response_spectrum_srs`（命中库则 override，未命中保持模型默认）、`steady_thermal`、`thermal_static_chain`、`workflow` 链。真机验证：bolt_cover_case 仅写 `grade: 6061-T651` → static_loads+4 螺栓 `succeeded`（`max_total_deformation_m=1.713145e-5`，与显式 AL-6061 基准一致）。
- **Engineering Data 命名材料（v0.12.0）**：`config/material_library.yaml` 同步生成 Workbench 可导入的 `materials/engineering_data/ANSYS-SKILL-Materials.xml`（含 E/ν/ρ + k/cp + 屈服/抗拉）；`material-library list|sync|add` CLI 管理牌号（`add` 在门 1 首次出现新牌号时原子追加 YAML 并重建 XML）；本机 Workbench 已注册并启用用户库 `ANSYS-SKILL-Materials`。11 个 Mechanical 求解模板优先使用工程/项目 Engineering Data 同名材料（无则导入命名材料 XML），把 body 赋为该命名材料（`workbench_material = grade` 如 `6061-T651`），而不是只改 `Structural Steel` 数值；真机验证见 `CHANGELOG.md` `[0.12.0]`。
- **预应力 RV 链多材料/多体/螺栓（v0.13.0）**：`static_structural → modal → random_vibration` 链支持 ≥2 材料（MatML 逐 body 赋材、grade 材质库）、多活动体、简化梁 `bolts`（参考/移动实体须在材料活动体内；接触抑制 + `AddBeam()`）与 gravity/多 force/pressure；三个分析共享同一 Model 材料/螺栓赋值。真机：`G:\AI\04_tests\dz098_prestressed_rv_20261222`（双材料+20 螺栓+1g 重力+Z 向 16 点 PSD）三分析 Solved、readback OK，静态段与独立静态验证一致；顺带修复 v252 RV 等效应力 API：优先 `AddEquivalentStressPSD()`（`modal_random.py` 同步）。其它动态/独立 RV 链仍单材料且不含螺栓。
- **多材料静态 + 螺栓（v0.12.0）**：`static_multimaterial` 现支持 `gravity`、任意多个 `force`、`pressure` 与简化梁 `bolts`（≥2 材料 MatML 逐 body 赋材 + 螺栓材料导入 + 接触抑制 + `AddBeam()`）；`bolt-candidates <inventory.json> --reference-body N --mobile-body M` 可从真实盘点同轴圆柱孔对给出候选位置/轴线/建议直径（不自动落盘）。真机验证：dz098 双材料（5052-H34 / 6061-T651 仅写 grade）+ 20×M2.5 螺栓 + −Z 1g 重力静态 `succeeded`（`material_mode=imported_engineering_data_matml_per_body`、20 螺栓、接触抑制 1、`readback_status=OK`）。动态链中的螺栓仍不支持。
- **两个决策门（v0.9.1；v0.10.0 增装配模式；子技能 v0.4.0 引入）**：模型到位后先过门 1——单模型由用户选择"不优化 / 优化·保守 / 优化·精细"（多零件装配逐件问，四选一/含自定义），`start-case <model> --decision skip|optimize --study-id <id> [--mode ...] [--config geom.yaml]` 或 `start-case --assembly ... --decisions ...` 建 study 目录（`01_geometry` 最终模型、`02_inventory/observed_inventory.json` 真机盘点一次、`03_case/case.yaml` 骨架、`study.json`）；优化删小圆角/倒角/碎面/小孔/凸台，不划网格不求解，原始模型不动，无保护区时子技能自动保守不删小孔/小凸台；退出码 0/1/2。之后在最终几何盘点清单上由用户**手动点选面**（v0.9.1 无按几何特征自动选面的新规则与面法向字段），再定门 2——`case.mesh` 可选块，`decision: ask|default|explicit|convergence`（默认 `ask`：`plan` 退出码 3、`run-case` 拒绝；不写 `mesh` 等同 `default`；网格设置只在 `explicit` 下允许；`quality_gates` 仅显式给出时评估并强制；`convergence` 走 `mesh-convergence`）；`run-case --study` 把运行落到 `<study>\runs` 并登记，`study-status` 报告过期（`final_model_changed`/`inventory_changed`/`case_changed`）。`optimize-geometry` 单独命令保留，仍可手动使用；v0.9.0 的 `prepare-case` 与 case 级 `geometry_optimization` 块已在 v0.9.1 移除。详见 `docs/GEOMETRY_OPTIMIZATION.md` 与 `docs/MESHING.md`。`inventory` 自 v0.5.0 起输出含 `model_sha256`（模型文件 SHA-256，供网格与流水线绑定核对）。
- **独立网格能力（v0.5.0）**：`mesh-structural` 与 `mesh-thermal`（仅 `medium: solid` 固体导热）为两条独立 Mechanical mesh-only 命令：auto/显式尺寸、body/face 局部 sizing、GenerateMesh 后控制项回读核对（含显式关闭 `UseAdaptiveSizing` 使全局 `ElementSize` 真正生效）、原生体积指标门槛（ElementQuality/Skewness/AspectRatio/JacobianRatio）与 ANSYS 原生 Warning/Error 统计、自动导出 `mesh_preview.png`、RunManifest；`--all-levels` 在**单次 Workbench/Mechanical 会话**内完成三档（结构梁三档 65.9 s、热固体三档 67.1 s，≈单档一次冷启动）。**不做 Fluent 流体/共轭传热网格**（`medium: fluid` 显式拒绝）；`MeshOptimization/TargetQuality` 已评估但暂缓、不在默认中。v0.9.1 起这两条命令定位为**网格预览/评估（不求解，独立 mesh spec、不消费 `case.yaml`）**；求解阶段的精细网格设置经 `case.mesh` 接入 `run-case`（15 个求解模板统一由 `ansys/mesh_script.py` 生成网格段），收敛研究用 `mesh-convergence`。v1.1.0 网格子模块批次 1：refinements 启动前预检与 `face_ids>0`；`case.mesh explicit` 生成后控制回读 `mesh_controls` 与指标损坏 fail-closed；`quality_profile`（structural/thermal_solid）；默认配置补齐 `capture_curvature/use_adaptive_sizing/mesh_method/quality_plots/size_strategy`；`mesh-convergence` 继承模板设置并缩放 refinements、始终输出 GCI/Richardson 块（`--criterion gci` 可选，默认 legacy）；质量云图（默认 ElementQuality，`quality_plots: all|none`）；`case_mesh_block.yaml` 可直接粘贴进 case.yaml；`size_strategy: auto_v2` opt-in。默认行为与旧 spec 不变。详见 `docs/MESHING.md`。
- **尚不支持自动调度**：`static→modal→SRS`、预应力 harmonic/transient 组合、热-结构的下游动力学链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、多材料热/动态、多活动体/接触装配、动态链中的螺栓（静态多材料已支持）、螺栓预紧/螺纹接触/摩擦滑移、瞬态 direct 法、谐响应 full 法、塑性/接触非线性等。`plan`/resolver 会显式拒绝，`templates` 注释了字段状态。
- **默认假设**必须透明：随机振动当前 1% 阻尼/6 阶；SRS 2% 阻尼/CQC；热-结构原型默认材料；显式材料属性在未实现路由会被拒绝而不是忽略。
- ANSYS 2025 R2（v252）为第三方整合安装，Mechanical 当前可用；直接 MAPDL solver 许可 node-lock 阻塞，伪验证模式必须失败。
- `SKILL.md` 是能力与安全边界的主入口，报告 `reports/*.md` 记录真实数值与限制。

## 同步

本仓库为私有 `wsh1005266193-png/ANSYS-SKILL`；`G:\AI\01_projects\agent-tooling\MAVIS` 通过子模块 `ANSYS-SKILL` 引用。**MAVIS 里的子模块仅作发布引用指针，不承载第二份源码**：更新时先推送本仓库 main，再在 MAVIS 更新该子模块指针即可。几何前处理子技能位于本仓库 `subskills/sim-geom-opt/`，不再单独作为子模块维护；本机 DSH `~/.dsh/skills/ansys-automation` 通过目录联接发现本仓库，另有 `~/.dsh/skills/sim-geom-opt` 指向该子技能。详见仓库根 `SKILL.md`。

## 许可证

MIT License：任何人可免费使用、复制、修改、合并、发布、分发、再许可和/或销售本软件副本，仅需保留版权声明与许可声明。全文见根目录 `LICENSE`。
