# ANSYS-SKILL

ANSYS 自动仿真技能独立仓库，作为 [MAVIS](https://github.com/wsh1005266193-png/MAVIS) 的私有 Git 子模块做发布引用；**唯一源码维护位置仍是本仓库**（子技能 `sim-geom-opt` 也不再单设仓库/子模块）。仓库提供带真实求解证据的统一 `cae_auto` 自动化工具链（Windows + ANSYS 2025 R2 / v252）。当前版本：**v1.3.11**。

能力与安全边界的主入口是 [`SKILL.md`](SKILL.md)；术语见 [`GLOSSARY.md`](GLOSSARY.md)，架构决策见 `docs/adr/`。

## 功能

- **统一 CLI `cae-auto`**（`python -m cae_auto.cli`）：围绕 `case.yaml`（`CaseSpec` 契约）做离线预检、真实 Workbench/Mechanical 求解与证据留存；不绕过链门、预检、网格门与回读校验。
- **求解路由与分析链**：`static_loads`（重力 / 多力 / 压力）、`static_multimaterial`、`steady_thermal`、`transient_thermal`、`thermal_structural_one_way`、`random_vibration`（基础 PSD）、`response_spectrum_srs`、`harmonic_response`、`transient_structural`、`static_fatigue`、`static_topology_optimization`、`thermal_static_chain`；`static→modal→random_vibration` 等预应力链；`workflow` 声明式多任务块链与 `shared_model` 共享模型组；`chains` 列出链目录与可行性。
- **两个决策门**：门 1 `start-case`（单模型 `skip` / `optimize`；`--assembly` 装配模式逐件 `skip` / `conservative` / `fine` / `custom` → compound 装配 + 真机盘点 + 骨架 case）；门 2 `case.mesh`（`ask` / `default` / `explicit` / `convergence`），配 `mesh-convergence` 收敛研究与独立的 `mesh-structural` / `mesh-thermal` 网格预览评估。
- **预检与求解**：`plan` 四态预检（`fix_input` 退出 2 / `confirm_required` 退出 3 / `run_convergence` / `run_once`）；`run-case` 执行并写 `pipeline_result.json`、`run_manifest.json`（证据与 SHA-256），回读校验 `readback_status=OK` / `Solved` / 指标有限并换算 SI；`--study` 落盘到 `<study>/runs/<case_id>/<run_id>` 并登记 `study.json`。
- **下一步向导与只读 AI 顾问**：`next <study|case.yaml>` 离线只读回答「现在卡在哪、下一步做什么」（`stage/headline/next_action/blocking`，过期运行先重跑、不引导对过期结果复核/采用）；`ai status|models|ask|diagnose` 为只读顾问（`ai models` 调 `{base_url}/models` 拉取模型列表；OpenAI 兼容接口 + 离线规则兜底，`advisory_only=true`，不写 `case.yaml`、不参与采用资格；`api_key` 只走环境变量 `CAE_AUTO_AI_API_KEY`）。AI 顾问**默认关闭**（`config/ai.yaml` `enabled: false`，环境变量 `CAE_AUTO_AI_ENABLED` 覆盖）：关闭时 `ai ask/diagnose/models` 拒绝且不联网，主流程与 `next` 向导不受影响；UI 设置页有对应总开关（默认关）。见 `references/ai.md`、`docs/adr/0009-next-guide-and-ai-advisor.md`。
- **统一材质层**：`config/material_library.yaml` 常用金属牌号库（46 个牌号，含别名；`grade` 可省略 `properties` 自动查表，显式 properties 优先），并同步生成 Workbench Engineering Data 用户库 `materials/engineering_data/ANSYS-SKILL-Materials.xml`；`material-library list|sync|add` 管理牌号。
- **简化梁螺栓连接**：`bolts[].connection=beam`（自动找同轴孔 / 手工兜底，默认 304 不锈钢可改，抑制贴合面接触），用于 `static_loads`、`static_multimaterial` 与预应力 RV 链；`bolt-candidates` 给候选孔位。
- **选面工具链**：
  - `inventory`：真实 Workbench 盘点（面 id / 面积 / 质心 / `surface_type` / 圆柱面半径与轴线，附 `model_sha256`）；
  - `suggest-selections`：只读离线面功能分组（外表面 / 连接孔 / 搭接面 / 细碎面）与带置信度的预选建议（不写 `case.yaml`）；
  - `preview-selections`：真实 Mechanical 出 3D 高亮 PNG（固定约束 / 载荷 / 激励/热源 + 预选候选用不同图例色；`<study>/04_preview/<run_id>/` 留 PNG 与摘要，重型工程出图后清理）；
  - `open-selection-review` / `sync-selections-from-project` / `clean-selection-review`：生成带 `NamedSelection`（`PV_<规则名>`）的 Workbench 复核工程并拉起 GUI 供人工改面，保存关闭后读回 `Location.Ids`；同步前校验 case/model/inventory SHA 与目标几何签名，变化返回 `review_stale`（需重新生成或显式 `--force --force-reason`），写回前生成 `case.yaml.bak` 并留 `sync_result.json` 证据；`clean-selection-review` 可丢弃复核临时工程（协议见 `docs/SELECTION_REVIEW.md`）。
- **结果复核与采用（TrustState v1）**：`review-run` 生成 `review_summary.json/.md`（含 `trust_state` 与 `engineering_checks`）；Core 统一计算 `formal/limited/exploratory/reject` 采用资格与 fatal flags，`record-adoption` 保存 `trust_state` 快照、显式 `operator_source` 与 `standalone_confirmed`；level run / 最终 run 绑定几何 gate、case/model/inventory SHA 与 `mesh_fingerprints`，不完整回读、失败 run 或证据损坏不能正式采用（见 `docs/adr/0007-trust-state-and-adoption-boundary.md`、`docs/adr/0008-engineering-checks-and-tolerances.md`、`docs/TRUST_STATE_MAPPING.md`）。
- **能力身份与失败恢复**：每个 run 写 `capability_snapshot.json`（源码 commit/dirty、ANSYS/Python 环境、route capability status），`run_manifest.json` 引用其 SHA 并记录 `study_binding`；异常退出（lease timeout / solver busy）若 run 目录已建立会登记 failed 到 `study.json`，`study-status` 同时扫描未登记 manifest 并拆分 `geometry_stale/case_stale/result_current`。
- **后处理**：`locate-stress-peak`（离线读 RST 定位峰值；多系统需 `--system/--rst`）、`export-viz`（离线 RST → 3D 可视化 JSON，支持 `--system`/`--fields` 与节点/三角面软上限）。
- **其它**：`study-status` / `study-confirm-case` 产物过期检测与基线确认；`doctor` 环境检查；全部子命令支持 `--json-out` 原子写盘。

### 当前边界

- **尚未接入**：预应力 SRS / 预应力 harmonic 或 transient 组合、热-结构的下游动力学链、疲劳的 harmonic/transient/RV 上游、拓扑的 modal/harmonic/thermal 准则与 Design Validation 下游链、多材料热/动态、动态链中的螺栓、螺栓预紧/螺纹接触/摩擦滑移、瞬态 direct 法、谐响应 full 法、塑性/接触非线性、Fluent 流体网格；`plan` / resolver 会显式拒绝。
- **默认假设**：随机振动 1% 阻尼 / 6 阶；SRS 2% 阻尼 / CQC；热-结构原型默认材料；显式材料属性在未实现路由会被拒绝而不是忽略。
- **环境**：ANSYS 2025 R2（v252）；直接 MAPDL solver 许可 node-lock 阻塞时须失败；单机 `SolverLease` 保证同一时刻只有一个求解实例。

## 快速使用

推荐 Windows + Python 3.12。仓库根目录若没有 `ANSYS_cae_wish`，或需要重建环境，使用安全重建脚本（不要直接在仓库根执行 `py -3.12 -m venv ANSYS_cae_wish`：本机仓库根继承 Low Mandatory Level ACL，会导致 .NET/`clr` 加载失败）：

```powershell
py -3.12 -X utf8 scripts\rebuild_env.py
```

脚本会在仓库外同卷父目录创建临时 venv、用 `--no-cache-dir` 安装 `requirements.txt`、校验版本/导入/`clr`/`pip check` 后原子替换现有 `ANSYS_cae_wish`，失败会保留旧环境。已有环境更新依赖可直接：

```powershell
.\ANSYS_cae_wish\Scripts\python.exe -m pip install --no-cache-dir -r requirements.txt
```

依赖分层：`pyproject.toml` 核心依赖仅 `pydantic` + `PyYAML`；PyAnsys / 可视化 / 测试 / 夹具生成在 extras（`ansys`、`fluent`、`test`、`dev`）。以下命令均在仓库根目录执行：

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH="$PWD\src"
$py = "$PWD\ANSYS_cae_wish\Scripts\python.exe"
& $py -m pytest -q tests\unit

# 门 1：建 study（<study-root>\<study-id>\：01_geometry、02_inventory、03_case/case.yaml、study.json）
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision skip --study-id <study-id>
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision optimize --study-id <study-id> --mode structural
& $py -X utf8 -m cae_auto.cli start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <study-id>

# 盘点与选面
& $py -X utf8 -m cae_auto.cli inventory <case.yaml> --run-id inv01
& $py -X utf8 -m cae_auto.cli suggest-selections <case.yaml>
& $py -X utf8 -m cae_auto.cli preview-selections <case.yaml> --study <study> --run-id pv01
& $py -X utf8 -m cae_auto.cli open-selection-review <case.yaml> --study <study> --review-id rv01
& $py -X utf8 -m cae_auto.cli sync-selections-from-project <case.yaml> --study <study> --review-id rv01

# 预检、求解、查询
& $py -X utf8 -m cae_auto.cli plan <study>\03_case\case.yaml
& $py -X utf8 -m cae_auto.cli next <study>
& $py -X utf8 -m cae_auto.cli run-case <study>\03_case\case.yaml --run-id r01 --study <study>
& $py -X utf8 -m cae_auto.cli study-status <study>

# 只读 AI 顾问（未配置时走离线规则，不联网）
& $py -X utf8 -m cae_auto.cli ai status
& $py -X utf8 -m cae_auto.cli ai models
& $py -X utf8 -m cae_auto.cli ai ask --question "现在卡在哪？" --study <study>
& $py -X utf8 -m cae_auto.cli ai diagnose --study <study>

# 网格、链、材质、环境
& $py -X utf8 -m cae_auto.cli chains
& $py -X utf8 -m cae_auto.cli mesh-convergence <case.yaml> --run-id c01 --sizes 2.8,2.0,1.43 --tolerance 0.05
& $py -X utf8 -m cae_auto.cli mesh-structural <mesh_spec.yaml> --run-id m01 --level medium
& $py -X utf8 -m cae_auto.cli material-library list
& $py -X utf8 -m cae_auto.cli doctor

# 复盘与后处理
& $py -X utf8 -m cae_auto.cli review-run <run_dir>
& $py -X utf8 -m cae_auto.cli record-adoption <run_dir> --decision accepted_with_limitations --reason "..." --scope "..." --operator <name>
& $py -X utf8 -m cae_auto.cli export-viz <run_dir>
& $py -X utf8 -m cae_auto.cli clean-selection-review <case.yaml> --study <study> --review-id rv01
```

`run-case` 默认把重型运行证据写到 ASCII 外部运行目录（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/<case_id>\<run_id>`）；`--study <study>` 时写到 `<study>\runs\<case_id>\<run_id>` 并登记 `study.json`。本地 `ANSYS_cae_wish/`、`logs/`、缓存与原始许可明细不入库。

## 内容

```text
SKILL.md                              # 技能入口（≤200 行）：命令表、停止条件、路由/证据索引
references/                           # 分层文档：workflow/evidence/selection/routes/legacy
pyproject.toml / requirements.txt     # 包、依赖与完整环境锁定
src/cae_auto/
  contract/                           # CaseSpec 契约、加载器与校验
  planning/                           # 链目录与链选择门、各路由 resolver、模态势、face_grouper、selection_suggester
  ansys/                              # Workbench/Mechanical 适配器与 IronPython 模板、inventory、selection_preview、selection_review、runtime、workbench_batch、meshing/
  meshing/                            # 独立网格能力（common / backends / structural / thermal）
  post/                               # locate-stress-peak（peak.py）、export-viz（viz_export.py）
  cli.py                              # cae-auto CLI 入口（全部子命令 + --json-out）
  guide.py / ai_assist.py             # next 下一步向导（离线只读）与 ai 只读顾问（OpenAI 兼容 + 离线兜底）
  pipeline.py                         # plan / run-case 统一调度与路由
  case_start.py / assembly_input.py   # 门 1 建 study 与装配模式输入
  study.py / convergence.py           # study.json、run 登记、mesh_gate、实测收敛研究
  staging.py / verification.py / quantity.py / review.py  # 输入快照、指标回读比对、量纲、四栏复核与采用
  materials.py / engineering_data.py  # 材质牌号库与 Engineering Data MatML 同步
  paths.py                            # 路径集中（CAE_AUTO_* 环境变量）与 doctor
  geometry_optimization.py            # 几何前处理桥接（子技能 sim-geom-opt，独立 venv）
config/                               # defaults.yaml / material_library.yaml / mesh_defaults.yaml / ai.yaml（AI 接口非敏感配置）
materials/engineering_data/           # Workbench Engineering Data 用户库 ANSYS-SKILL-Materials.xml
templates/                            # 单路由 / 组合链 / 装配 / 网格 / 螺栓等输入模板
cases/_benchmarks/                    # 真实夹具与契约样例（含各链与 shared_model 基准）
cases/mesh/                           # 结构 / 热固体网格基准 spec 与参考件
tests/unit/, tests/integration/       # 离线单测与真实求解驱动
scripts/                              # precheck_gate / release_check / build_review_bundle / rebuild_env 等门禁、打包与环境脚本
docs/                                 # 使用与链文档、ADR、SELECTION_REVIEW.md、证据矩阵与路线图
GLOSSARY.md                           # 术语表
subskills/sim-geom-opt/               # 几何前处理子技能（独立 venv）
subskills/ansys-fluent-visualization/ # Fluent 可视化子技能
LICENSE                               # MIT License
```

## 同步

本仓库为私有 `wsh1005266193-png/ANSYS-SKILL`；`G:/AI/01_git/MAVIS` 通过子模块 `ANSYS-SKILL` 引用。**MAVIS 里的子模块仅作发布引用指针，不承载第二份源码**：更新时先推送本仓库 main，再在 MAVIS 更新该子模块指针即可。几何前处理子技能位于本仓库 `subskills/sim-geom-opt/`，不再单独作为子模块维护。

## 许可证

MIT License：任何人可免费使用、复制、修改、合并、发布、分发、再许可和/或销售本软件副本，仅需保留版权声明与许可声明。全文见根目录 `LICENSE`。
