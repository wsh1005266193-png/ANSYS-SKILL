# 门 1：模型级几何前处理决策、`start-case` 与 study 目录（v0.10.0）

> 适用版本：`ANSYS-SKILL` v0.10.0（Windows 本机 ANSYS 2025 R2 / v252）。v0.10.0 新增**装配模式**：`assembly.yaml` 声明 N 个单实体子零件，门 1 逐件提问/逐件优化，再复合装配为一个多实体 STEP；单模型路径与 v0.9.1 完全兼容。见 §2.1。
> **v0.9.0 已移除**：`prepare-case` 命令、`src/cae_auto/case_preparation.py`、`GeometryOptimizationSpec` 契约与 case 级 `geometry_optimization` 块已全部删除。v0.9.0 的旧 case 若仍带 `geometry_optimization` 块，会被契约当作未知字段拒绝（删掉该块即可）；不带该块的老 case 行为不变。几何优化子技能 `subskills/sim-geom-opt/` 与单独命令 `optimize-geometry` 保留。
>
> 本文是**门 1（模型级几何前处理决策）与 study 目录**的权威说明。门 2（case 级 `mesh.decision`、`case.mesh`、`mesh-convergence`）见 `docs/MESHING.md`；Agent 执行步骤与问法模板见 `SKILL.md` 步骤 0 / 步骤 1。

## 1. 流程总览（v0.9.1）

```text
模型 STEP
  → 门 1（模型级，强制先问用户）：A 不优化 / B 优化·保守（选 mode，用默认规则）/ C 优化·精细（给 SIM-GEOM-OPT YAML）
  → start-case <model.step> --decision skip|optimize --study-id <id> [--mode ...] [--config geom.yaml]
  → study 目录（01_geometry 最终模型、02_inventory 盘点、03_case 骨架 case.yaml、study.json）
  → 步骤 1 边界条件：在最终几何上手动选面（读 observed_inventory.json 面清单，把清单给用户，由用户指定 face id）
  → 门 2（case 级 mesh.decision）：ask 待用户决策（plan 退出码 3、run-case 拒绝）；用户选 default / explicit / convergence
  → run-case <case.yaml> --run-id <id> [--study <study 目录>]
  → study-status <study 目录> 查过期
```

与 v0.9.0 的区别：决策门从「case 级 `geometry_optimization` + `prepare-case` 派生 case」前移到「模型级 `start-case` + study 目录」。因为门 1 发生在边界条件填写**之前**，所以没有自动保护区、没有优化后选择器重映射——边界条件是在**最终几何**的盘点清单上由用户手动指定的。

## 2. 门 1：模型级几何前处理决策（必须来自用户）

模型（STEP/STP）到位后、填写边界条件与求解之前，**必须停下来让用户选择**做不做几何前处理，Agent 不得替用户决定。用户三选一：

| 选项 | 含义 | 对应命令 |
|---|---|---|
| A 不优化 | 用原始模型直接往下走 | `start-case <model.step> --decision skip --study-id <id>` |
| B 优化·保守 | 选一个优化 `mode`，用该模式默认规则 | `start-case <model.step> --decision optimize --study-id <id> --mode <mode>` |
| C 优化·精细 | 给一份 SIM-GEOM-OPT YAML 配置（可含 `rules` / `tolerances` / `protected_regions` 等） | `start-case <model.step> --decision optimize --study-id <id> --config geom.yaml [--mode <mode>]` |

**优化器做什么**：调用子技能 `subskills/sim-geom-opt` 对 STEP 做几何清理——会删除小圆角 / 小倒角 / 碎面 / 小孔 / 小凸台等特征；**不划网格、不求解**；另存一份新的 STEP（study 内 `01_geometry/final.step`），**原始模型不动**。

**`--mode` 取值**：`structural`（默认，不传 `--mode` 时使用）、`thermal-steady`、`thermal-transient`、`icepak`。推荐：静力/螺栓/模态/随机振动/SRS/谐响应/瞬态/疲劳/拓扑为 `structural`；稳态热与热-结构链为 `thermal-steady`。传了 `--config` 且 YAML 里写了 `mode` 时，`--mode` 必须与 YAML 的 `mode` 一致（不一致会被子技能拒绝，退出码 2）。

**无保护区时的保守行为**：结构模式（`structural`）且未提供任何 `protected_regions` 时，子技能会自动关闭删小孔 / 删小凸台（若配置未显式设置这两个规则），只清理小圆角、小倒角、碎面等；若要保留特定特征或要删小孔/小凸台，用户走 C 在 YAML 中显式配置 `protected_regions` / `rules`（完整语法见 `subskills/sim-geom-opt/README.md` 与 `subskills/sim-geom-opt/docs/USER_GUIDE.md`）。

**问法模板**（`SKILL.md` 步骤 0 同款，Agent 可直接照抄）：

```text
模型已就位：<model.file>。下一步是几何前处理：清理小圆角 / 倒角 / 碎面 / 小孔 / 凸台以便划网格，
不划网格、不求解，会另存一份新的 STEP，原始模型不动。

  A. 不优化      —— 用原始模型直接往下走
  B. 优化·保守   —— <recommended_mode> 模式【推荐：本 case 是 <分析族> 工况】，用该模式默认规则
  C. 优化·精细   —— 我来指定规则 / 阈值 / 保护区（给你一份 SIM-GEOM-OPT YAML）
```

### 2.1 装配模式（v0.10.0）：子零件独立优化 → 装配 → 盘点

用于腔体+盖板、多盖板、PCB/FR4 等多零件装配体。与单模型路径一样，**原始模型只读**；所有过程产物都在 study 目录内。

输入两个 YAML（模板见 `templates/assembly_input.yaml`、`templates/gate1_decisions.yaml`）：

- `assembly.yaml`：`schema_version: "1.0"`、`units: mm`、`assembly_id`、`parts: [{id, file}]`。每个 `file` 必须恰好包含 1 个 solid；`file` 相对清单目录解析；**MVP 假设零件已按配合坐标导出，不做摆放变换**（需要移动/旋转时或加多个同型件时再扩展）。
- `gate1_decisions.yaml`：`decisions: {<part_id>: {choice, mode?, config?, request?}}`，必须覆盖且仅覆盖清单中的全部子零件。`choice` 四选一：

| choice | 含义 | 对应 Agent 问法 |
|---|---|---|
| `skip` | 不优化，原始几何直接装配 | A 不优化 |
| `conservative` | 该 `mode` 默认规则（`mode` 省略时默认 `structural`） | B 优化·保守 |
| `fine` | 用户提供 SIM-GEOM-OPT YAML（`config` 必填，相对决策文件解析；YAML 里 `mode` 若写了必须与决策 `mode` 一致） | C 优化·精细 |
| `custom` | 用户用一句话说删什么/留什么/保护哪里；Agent 生成 SIM-GEOM-OPT YAML 填到 `config`，用户原话记录在 `request` | D 自定义 |

**逐件提问**（Agent 必须对每个子零件分别问，不得代选；问完整理一张「零件→选项→配置摘要」表给用户确认）：

```text
子零件 <id>（<file>）的几何前处理怎么做？
  A. 不优化       —— 原始几何直接进入装配
  B. 优化·保守    —— <mode> 默认规则（删小圆角/小倒角/碎面；默认保留小孔/小凸台）【推荐】
  C. 优化·精细    —— 你提供一份 SIM-GEOM-OPT YAML
  D. 自定义       —— 你写要删什么/留什么/保护哪里；我生成 YAML 回显确认后再用
```

执行流程（`start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <id>`）：

1. 校验清单/决策/配置（含每件 `inspect` 单实体检查、config 与 mode 一致性）——全部在创建 study 目录之前，失败退出码 2；
2. 每件复制 `01_geometry/parts/<id>/source.<ext>` 并核对 SHA；非 `skip` 的件独立调用优化器输出 `optimized.step` 与独立 `optimization_result.json`（体积/包围盒守卫按单件计算）；
3. 按清单顺序把各件最终几何（优化后或源件）复合为一个多实体 `01_geometry/final.step`（**只 compound，不布尔融合**，各件保持独立实体；子技能 `sim_geom_opt assemble`）；回读校验 solid 数 = N、各件体积与输入一致；
4. 对 `final.step` 真机盘点一次；用**体积 + 面数 + 顶点数**指纹把盘点 body index 匹配回零件 role（匹配不上或歧义 → 运行失败退出码 1，不猜），写入 `study.json` 的 `inventory.body_roles`；
5. 写 `assembly_manifest.json`、`optimization_summary.json`、骨架 `03_case/case.yaml`（预填 `selection_rules` 的 `body:<role>: {mode: body_ids, ids: [<body_index>]}`）、`study.json`。

装配模式 `study.json` 的关键字段：`model.kind = "assembly"`、`model.parts[]`（`id`、`source{path,sha256}`、`decision`、`mode`、`config`、`request`、`optimized`、`output{path,sha256}`、`optimization_result`、`signature{solid_index,volume_raw,bbox_raw,face_count,vertex_count}`）、`model.assembly`（清单/决策/assembly_manifest 的路径与 SHA、`operation: compound`）、`model.final`、`geometry_gate.decision = "per_part"` + `geometry_gate.per_part`（每件 choice/mode/config/request）、`inventory.body_roles`。单件旧路径的 `study.json` 结构不变。

**边界**：不自动保护区/不重映射 face id；零件文件必须是单 solid；暂不做平移/旋转摆放；同体积+同面数+同顶点数的两个零件视为指纹歧义并拒绝；`custom` 的 YAML 生成由 Agent 完成，代码只校验 `config` 与 `mode`。

## 3. `start-case` 命令

```powershell
# 在 ANSYS-SKILL 仓库根目录执行
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"; $py = "$PWD\ANSYS_cae_wish\Scripts\python.exe"

# A 不优化
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision skip --study-id <id>
# B 优化·保守（省略 --mode 时默认 structural）
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision optimize --study-id <id> --mode structural
# C 优化·精细（YAML 原样交给子技能；若 YAML 里写了 mode，需与 --mode 一致）
& $py -X utf8 -m cae_auto.cli start-case <model.step> --decision optimize --study-id <id> --config geom.yaml

# v0.10.0 装配模式（逐件优化 → 装配；逐件决策写在 --decisions YAML，不再用 --decision/--mode/--config）
& $py -X utf8 -m cae_auto.cli start-case --assembly assembly.yaml --decisions gate1_decisions.yaml --study-id <id> --study-root <dir>
```

### 3.1 参数

| 参数 | 说明 |
|---|---|
| `<model>` | 单模型输入路径（STEP/STP）；与 `--assembly` 二选一 |
| `--assembly <YAML>` | v0.10.0 装配清单；与位置参数 `<model>` 互斥，且不能与 `--decision`/`--mode`/`--config` 同用 |
| `--decisions <YAML>` | v0.10.0 逐件门 1 决策；`--assembly` 必填，只能与 `--assembly` 一起用 |
| `--study-id <id>` | 必填；study 标识，匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$`；study 目录若已存在则拒绝（不复用） |
| `--decision skip\|optimize` | 单模型模式必填（没有 `--assembly` 时），**必须来自用户**；装配模式不允许使用 |
| `--mode structural\|thermal-steady\|thermal-transient\|icepak` | 可选；仅在 `--decision optimize` 时生效，不传时默认 `structural` |
| `--config <YAML>` | 可选；SIM-GEOM-OPT YAML 配置（选项 C）；文件必须存在 |
| `--study-root <DIR>` | 可选；study 根目录，默认 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/studies` |
| `--timeout-s <int>` | 可选；优化器子进程超时，默认 300 秒，必须为正整数 |

### 3.2 study 目录结构

study 目录为 `<study-root>/<study-id>/`（路径必须为纯 ASCII）。`skip` 与 `optimize` 都会建立以下结构：

```text
<study-root>/<study-id>/
  study.json                         # 研究状态文件（见 §3.4）
  01_geometry/
    source.<ext>                     # 源模型副本（SHA-256 与输入核对一致）
    final.step                       # 仅 optimize：优化器输出的最终 STEP
    optimization_result.json         # 仅 optimize：优化器 JSON 结果（模式、前后计数、删除特征摘要、警告等）
  02_inventory/
    observed_inventory.json          # 对最终模型做的真机盘点（含 model_sha256，与最终模型绑定）
  03_case/
    case.yaml                        # 骨架 case（见 §3.3）
  runs/                              # run-case --study 的运行输出根
```

装配模式（v0.10.0）目录（`01_geometry/` 下）：

```text
01_geometry/
  assembly.yaml                    # 装配清单副本（SHA 记录在 study.json）
  gate1_decisions.yaml             # 逐件门 1 决策副本
  geom/<part>.yaml                 # 仅 fine/custom：copied SIM-GEOM-OPT 配置
  parts/<part>/
    source.<ext>                   # 源件副本（SHA 核对）
    optimized.step                 # 仅非 skip：优化后单实体
    optimization_result.json       # 仅非 skip：该件独立优化结果
  final.step                       # 多实体复合装配体（不融合）
  assembly_manifest.json           # 零件顺序/决策/配置/各件与 final SHA/实体指纹
  optimization_summary.json        # 各件前后结果与警告汇总
02_inventory/observed_inventory.json   # 对 final.step 盘点一次；body_roles 在 study.json
03_case/case.yaml                  # 预填 body:<role> selection_rules（其余留空）
```

- `skip`：最终模型就是 `01_geometry/source.<ext>`（源模型扩展名），无 `final.step` / `optimization_result.json`，`study.json` 的 `model.optimized=false`。
- `optimize`：最终模型是 `01_geometry/final.step`；`start-case` 只调用一次几何优化，**随后对最终模型做一次真机盘点**并核对 `inventory.model_sha256 == final_sha256`；若优化未成功、输出为空、盘点或绑定失败，命令以退出码 1 失败，并自动清理本次新建的 study 目录（见 §3.5）。
- `start-case` 不做自动保护区、不做选择器重映射：边界条件尚未填写，选面在下一步基于最终几何的盘点清单手动完成（见 §4）。

### 3.3 骨架 `case.yaml`

`03_case/case.yaml` 由 `start-case` 写出，内容为：

```yaml
schema_version: "1.0"
case_id: "<study_id>"
title: ""
model:
  file: ../01_geometry/<最终模型文件名>   # skip 为 source.<ext>，optimize 为 final.step
  units: mm
mesh:
  decision: ask
# 待补全（用 02_inventory/observed_inventory.json 里的 face id）：
# materials: [...]
# loads: [...]
# supports: [...]
# selection_rules: {...}
```

- 骨架里 `materials` / `loads` / `supports` / `selection_rules` 是注释掉的，**补全前不满足 CaseSpec 必填项属于正常**（此时 `plan` 会因契约缺必填项报错，补全后再 `plan`）。
- `mesh.decision: ask` 让骨架天然带上**门 2**：不处理它，`plan` 退出码 3、`run-case` 拒绝。
- `model.file` 是相对 `03_case/` 的路径，指向最终几何。

### 3.4 `study.json` 字段

`start-case` 成功后写出（`schema_version: "1.0"`），后续 `run-case --study` 与 `study-status` 会更新/使用它：

| 字段 | 说明 |
|---|---|
| `study_id` / `created_at` / `updated_at` / `tool_version` | 标识、UTC 时间戳（`YYYY-MM-DDTHH:MM:SSZ`）、生成时的工具版本 |
| `model.source` | 源模型绝对路径与 SHA-256 |
| `model.final` | 最终模型相对 study 的 POSIX 路径与 SHA-256 |
| `model.optimized` | 是否执行了几何优化 |
| `geometry_gate` | 门 1 决定：`decision`、`mode`（skip 为 `null`）、`config`（绝对路径或 `null`）、`executed_at`；装配模式为 `decision: "per_part"` + `per_part: {<id>: {choice, mode, config, request}}` |
| `model.kind` / `model.parts` / `model.assembly` | 仅装配模式：`kind: "assembly"`；每件 source/decision/mode/config/request/output/optimization_result/signature；assembly 记录清单/决策/assembly_manifest 路径与 SHA、`operation: "compound"` |
| `inventory.body_roles` | 仅装配模式：盘点 body index → 子零件 role（如 `{"0":"cavity","1":"cover"}`），按体积+面数+顶点数指纹匹配 |
| `inventory` | `02_inventory/observed_inventory.json` 的相对路径、SHA-256、`model_sha256`（等于最终模型 SHA-256） |
| `case` | `03_case/case.yaml` 的相对路径与 SHA-256 |
| `mesh_gate` | 门 2 状态：start-case 写出 `{"decision": "ask"}`；`run-case --study` 结束后更新为 case 的 `mesh.decision`（未声明时为 `default`） |
| `runs` | 运行记录列表，初始为空；`run-case --study` 逐条追加/按 `run_id` 去重更新 |

`start-case` 成功时 stdout 为 JSON，包含 `status: "succeeded"`、`study_id`、`study_dir`、`decision`、`final_model`、`final_model_sha256`、`inventory`、`inventory_model_sha256`、`case` 与完整 `study` 对象。

### 3.5 退出码与失败现场

| 退出码 | 含义 | 典型情形 |
|---|---|---|
| 0 | 成功 | study 目录、最终模型、盘点、骨架 case 与 `study.json` 均可用 |
| 2 | 拒绝（参数/输入错误，或优化器拒绝） | `--decision` 非 `skip`/`optimize`；study-id 非法或 study 目录已存在；模型不存在/不是文件；`--config` 不存在；未知 `--mode`；`--config` 的 `mode` 与 `--mode` 冲突；优化器子技能被拒绝（`GeometryOptimizationError`，含找不到子技能/隔离 venv、子技能返回 `rejected`） |
| 1 | 运行失败 | 优化器超时；优化未成功/输出模型不存在或为空；源模型副本 SHA-256 不一致；真机盘点失败或 `inventory.model_sha256` 与最终模型不一致；其它 `RuntimeError` / `OSError` |

- 参数校验在创建 study 目录之前完成；study 目录已存在时直接拒绝（退出码 2），**不会删除或复用已有 study 目录**。
- `create_study_dir` 成功之后的任意失败（优化器拒绝、优化超时/未成功/输出为空、源模型副本 SHA 不一致、盘点失败或绑定不一致、写文件异常、`KeyboardInterrupt` 等）都会在重抛前 `shutil.rmtree(study_dir, ignore_errors=True)` 清理本次新建的整个 study 目录；因此退出码 2 与 1 都不留半成品，同一 `study-id` 重试不会被「目录已存在」挡住。
- 极端边界：`create_study_dir` 自身在子目录创建中途失败（例如权限/磁盘错误）不在清理 try 内，可能残留半成品；清理时若 `rmtree` 失败也会静默（低概率路径）。
- **装配模式补充（v0.10.0）**：建目录前拒绝（退出码 2）——清单/决策 YAML 非法或重复键、`--assembly` 与 `--decision/--mode/--config` 混用、缺 `--decisions`、零件 id 重复、缺决策/多余决策、零件文件缺失或同一文件声明两次、非 STEP、任一子零件不是恰好 1 个 solid（`inspect` 预检）、`config` 缺失或 YAML `mode` 与决策不一致。建目录后失败（退出码 1，自动清理整个新 study 目录）——任一子件优化拒绝/超时/输出为空/实体数不是 1、装配回读 solid 数 ≠ N 或体积不一致、盘点失败或哈希不一致、body↔role 指纹匹配失败或歧义。`start-case` 成功返回的 JSON 含 `decision: "per_part"`、`body_roles`、`part_decisions`。

## 4. 门 1 之后的步骤：边界条件（手动点选面）与门 2

**边界条件**（`SKILL.md` 步骤 1）：在最终几何上手动选面，Agent 不要猜。

1. 读 `02_inventory/observed_inventory.json` 的面清单：每个面给出 `id`、`area_raw`、`centroid_raw`、`surface_type`；圆柱面另有 `radius_raw`、`axis_point_raw`、`axis_direction_raw`（可据此识别螺栓孔）。
2. 把清单（或与工况相关的候选面摘要）给用户，由用户手动指定 face id，写进 `selection_rules` 的 `face_ids` 规则（`mode: face_ids` + `ids: [...]`）；也可沿用 `body_extreme_centroid` / `body_ids` / `body_name` 规则选择体或按体求极值面。
3. 补全 `03_case/case.yaml` 的 `materials`、`loads`、`supports`、`selection_rules`。

**v0.9.1 不提供按几何特征自动选面的新规则，也没有面法向字段**（inventory 面记录不含法向向量；`face_ids`、`body_extreme_centroid`、`body_ids`、`body_name` 是全部选择规则模式）。模型若被改动或重新优化，必须重开 study 重新盘点，旧 face id 不作数。

**门 2**（case 级网格决策）：`case.mesh` 可选块，`decision: ask|default|explicit|convergence`（不写 `mesh` 等同 `default`；骨架是 `ask`，`plan` 退出码 3、`run-case` 拒绝）。用户选 A 原生默认 → `decision: default`；B 指定全局尺寸 → `explicit` + `global_size_mm`；C 精细 → `explicit` + `refinements` / `quality_gates` 等（可先 `mesh-structural` 预览）；D 收敛研究 → `decision: convergence` 后运行 `mesh-convergence`。字段、约束、指标与退出码详见 `docs/MESHING.md` 与 `SKILL.md` 步骤 1。

## 5. study 状态与运行登记

### 5.1 `study-status <study_dir>`

```powershell
& $py -X utf8 -m cae_auto.cli study-status <study_dir>
```

- 重算 `study.json` 记录的最终模型、inventory、case 的 SHA-256，并与记录值比对；同时核对 inventory 的 `model_sha256` 是否等于当前最终模型 SHA-256、inventory 是否可读。
- stdout JSON 顶层含：`study_id`、`study_dir`、`status`（`ok` 或 `stale`）、`stale_reasons`、`model`、`inventory`、`case`、`runs`、`next_step`。
- `stale_reasons` 取值：`final_model_changed`、`inventory_changed`、`case_changed`。
- `runs` 列出 `study.json` 中每条运行记录：`run_id`、`kind`、`status`、`stale`、`error`。任一 `stale_reasons` 非空、或最终模型/case 文件缺失、或该 run 记录的 `case_sha256` / `model_sha256` 与当前值不一致时，`stale=true`。
- `next_step`：有过期产物时提示按 final 模型 → inventory → case 顺序重新生成并更新 runs；仅有过期 run 时提示重跑；有 run 且无过期时提示查看结果或修改 case 后重新 `plan`；无 run 时提示填写 `03_case/case.yaml`（materials/loads/supports/selection_rules）再运行 `plan`。
- 退出码：**0** 成功（即使 `status: "stale"` 也返回 0，以 `status` 字段判断）；**2** 拒绝（`study.json` 不存在/无法解析/`schema_version` 非法等）；**1** 运行失败（`OSError` 等）。

**典型过期情形**：人手动改了 `03_case/case.yaml` 后，`study-status` 报 `case_changed`，旧 runs 全部标 `stale=true`。当前 `run-case --study` 只登记新 run 与更新 `mesh_gate`，**不会**刷新 `study.json` 里记录的 `case.sha256`——没有自动刷新命令；确认改动是预期的后可重建 study（换新 study-id），或由维护者更新 `study.json` 中的哈希记录。

### 5.2 `run-case --study <study_dir>`

```powershell
& $py -X utf8 -m cae_auto.cli run-case <case.yaml> --run-id r01 --study <study_dir> [--timeout-s 1800] [--setup-timeout-s 600]
```

- `--study` 指向含 `study.json` 的 study 目录（先校验 `study.json` 可加载，否则拒绝退出码 2）。
- **inventory 自动定位**：未显式给 `--inventory` 时，`run-case --study <study>` 自动使用 `<study>/02_inventory/observed_inventory.json`；不带 `--study` 但 case 位于 `<study>/03_case` 且 `<study>/study.json` 存在时同样自动识别；`--inventory` 显式路径始终优先，显式路径不存在仍按缺 inventory 拒绝（退出码 2）。`plan` 同样支持 `--study` 与上述自动识别（`--inventory` > `--study` > 03_case 隐式 study > case 同目录）。
- 运行根变为 `<study>/runs`（忽略/覆盖 `--run-root`）：产物在 `<study>/runs/<case_id>/<run_id>/`。
- 运行结束后在 `study.json` 的 `runs` 中登记（按 `run_id` 去重更新）：`run_id`、`kind: "run-case"`、`run_dir`（study 内为相对 study 的 POSIX 路径）、`status`、`case_sha256`、`model_sha256`、`metrics`（仅 `succeeded` 时写入指标，否则 `{}`）、`error`、`recorded_at`、`updated_at`；同时把 `mesh_gate` 更新为 case 的 `mesh.decision`（未声明 `mesh` 块时为 `default`）。
- **登记失败只打印一条 warning JSON**（`{"status": "warning", "study_record_error": "..."}`），**不改变** `run-case` 的判定与退出码。
- 同一 `run_id` 已有运行目录时 `run-case` 按既有规则拒绝复用（退出码 2）。

以上由 CLI 完成；`mesh-convergence` 没有 `--study` 参数，不写入 `study.json`。

## 6. 单独调用 `optimize-geometry`

`optimize-geometry` 命令保留，仍可手工直接驱动子技能（流程中应走 `start-case`，由它建立 study 并冻结最终模型与盘点）：

```powershell
& $py -X utf8 -m cae_auto.cli optimize-geometry <original.step> `
  --mode structural [--config <sim_geom_opt.yaml>] --output <optimized.step> [--timeout-s 300]
```

- `--mode` 可选值：`structural`、`thermal-steady`、`thermal-transient`、`icepak`；不传时由子技能采用配置文件里的 `mode` 或默认 `structural`；`--config` 可省略（省略时用该模式的保守默认规则）。
- `--output` 必填，必须与输入不同；原模型只读。
- 退出码：0 成功（stdout 为单个 JSON）；2 输入被拒绝（`GeometryOptimizationError` / `ValueError` / `FileNotFoundError` / `FileExistsError`）。
- 这种方式不做 study 目录、不自动盘点、不写 `study.json`，也不做任何保护区或选择器映射。

桥接层（`src/cae_auto/geometry_optimization.py`）只使用标准库，定位子技能与解释器：

- `SIM_GEOM_OPT_HOME`：覆盖子技能根路径；默认定位本仓库 `subskills/sim-geom-opt`；
- `SIM_GEOM_OPT_PYTHON`：优化器 Python 解释器；否则使用其 `.venv\Scripts\python.exe`。

优化器在独立子进程中运行，**不会向 ANSYS-SKILL 的 `ANSYS_cae_wish` 安装 OCP/VTK**。标准输出为单个 JSON，包含模式、优化前后实体/面/边数量、体积、被移除特征摘要和警告。

## 7. 已知边界与未验证项

- **无自动保护区 / 无选择器重映射**：`start-case` 在边界条件填写之前执行，不做关键面自动保护，也不重映射 `face_ids`。需要保留特定面或特征时，用户走 C 并在 YAML 里写 `protected_regions` / `rules`；结构模式无保护区时子技能自动不删小孔/小凸台（只清理小圆角、小倒角、碎面等）。
- **`--config` 的 `mode` 与 `--mode` 必须一致**：`start-case --decision optimize` 不传 `--mode` 时固定传 `structural` 给优化器；YAML 里写了 `mode: thermal-steady` 等其它模式时必须同时传匹配的 `--mode`，否则被拒绝（退出码 2）。
- **study-id / study 路径为纯 ASCII**：`study-id` 需匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$`，解析后的 study 路径也必须纯 ASCII。
- **失败自动清理**：`start-case` 在 `create_study_dir` 成功后的任意失败都会清理本次新建的 study 目录后重抛；已存在的 study 目录（`FileExistsError`）不会被删除。
- **study 哈希不自动刷新**：`run-case --study` 只追加 run 记录与更新 `mesh_gate`，不改写 `case.sha256`；手动改 `case.yaml` 后 `study-status` 会报 `case_changed` 并把旧 runs 标 stale。
- **真机端到端验证**：离线单测覆盖了 `start-case` 的 skip/optimize 分支、study 状态与收敛研究逻辑；`start-case` 的 Workbench 盘点 + 子技能 OpenCascade 优化完整链路的真机结果见 `CHANGELOG.md` `[0.9.1]`。
- 子技能本身的规则、阈值、`protected_regions` 完整语法见 `subskills/sim-geom-opt/README.md` 与 `subskills/sim-geom-opt/docs/USER_GUIDE.md`；几何前处理只做 CAD 几何简化，不生成网格、不运行 ANSYS 求解、不生成验证报告。

## v1.3.0 路径与隔离 Python 口径

- study/run 默认根可在运行时用 `CAE_AUTO_STUDY_ROOT` / `CAE_AUTO_RUN_ROOT` / `CAE_AUTO_MESH_RUN_ROOT` / `CAE_AUTO_LOCK_FILE` 覆盖，旧 `G:` 值为 fallback；`cae-auto doctor` 可离线检查。
- `resolve_optimizer_python` 保留路径构造原样（`absolute()`，不解析符号链接），避免 symlinked venv 逃逸到目标解释器导致 `sys.prefix` 错位；优化器/inspect/assemble 启动前用 `python -c "import sys, yaml, OCP; print(sys.prefix)"` 自检，缺 PyYAML/OCP 时抛出含解释器路径与 stderr 的错误。
