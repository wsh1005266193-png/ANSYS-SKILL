# 几何前处理决策门与子技能 SIM-GEOM-OPT

`ANSYS-SKILL` 自 v0.4.0 起把几何前处理作为子技能内置于 `subskills/sim-geom-opt/`。**v0.9.0 起它是仿真流程"步骤 0"的决策门**：流程跑到这里必须由用户选择"不优化 / 优化·保守 / 优化·精细"，再由 `prepare-case` 执行用户的选择并完成收尾校验。几何前处理只做 CAD 几何简化：不生成网格、不运行 ANSYS 求解、不生成验证报告。

## 决策门如何工作

门由 case 的可选顶层块 `geometry_optimization` 驱动（契约见 `contract/models.py::GeometryOptimizationSpec`）：

```yaml
geometry_optimization:
  decision: ask          # ask（默认）| skip | optimize
  mode: structural       # 可选：structural | thermal-steady | thermal-transient | icepak
  config: geom.yaml      # 可选：SIM-GEOM-OPT YAML，相对路径相对 case 文件所在目录
```

| `decision` | `plan` | `run-case` | 说明 |
|---|---|---|---|
| 未声明该块 | 照旧；输出 `geometry_optimization_gate.decision=skip` 并提示仍须询问用户 | 照旧 | v0.9.0 之前的全部 case 与夹具都是这种情况，行为零变化 |
| `ask` | 输出待决策门（`geometry_optimization_gate.pending=true`、`blockers` 含说明）并以**退出码 3** 结束 | **拒绝**（退出码 2） | 新模板默认值；"不问就跑"这条路是堵死的 |
| `skip` / `optimize` | 照旧 | 照旧 | `optimize` 的派生 case 另带 `prepared_model_sha256`，`run-case` 发现当前模型指纹对不上就拒绝 |

`geometry_optimization_gate` 还给出 `recommended_mode`（按分析族推荐：含 `thermal` 为 `thermal-steady`，其余为 `structural`）与 `options`。Agent 的提问模板见 `SKILL.md` 步骤 0。

`source_model_sha256` / `prepared_model_sha256` 两个字段由 `prepare-case` 写入派生 case，手写 case 不需要填写。

## 为什么不能静默挂在 `run-case` 里

几何简化会删除圆角、碎面、小孔、小凸台等拓扑，删除后 body/face ID 会漂移，case 里的 `face_ids` 选择器会指到别的面上。因此 `run-case` 本身不调用几何优化；衔接工作全部放在 `prepare-case` 里显式完成：优化 → 强制重新 `inventory` → 逐个选择器重映射并校验 → 写出一份新的派生 case。原 `case.yaml` 与原始 STEP 始终不被修改。

## `prepare-case`

```powershell
# A 不优化
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision skip
# B 优化·保守（只选模式）
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision optimize --mode structural
# C 优化·精细（用户 YAML 原样保留，自动保护区追加在后）
& $py -X utf8 -m cae_auto.cli prepare-case <case.yaml> --run-id p01 --decision optimize --config geom.yaml
```

| 参数 | 说明 |
|---|---|
| `--run-id` | 必填，全新 ASCII 标识；运行目录 `<run-root>\<case_id>\prepare_<run-id>`，已存在即拒绝 |
| `--decision` | `skip` 或 `optimize`；case 写了 `ask` 时**必填**，且必须来自用户。与 case 声明不一致时按显式参数执行并记入 `assumptions` |
| `--mode` | 优先级高于 case 块的 `mode`；只给 `--config` 时采用配置文件里的模式 |
| `--config` | SIM-GEOM-OPT YAML（见 `subskills/sim-geom-opt/README.md`） |
| `--inventory` | 源模型的盘点；默认取 case 旁的 `observed_inventory.json` |
| `--run-root` | 默认 `G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases` |
| `--timeout-s` | 子技能子进程超时，默认 300 秒 |

**skip**：纯离线。只把决定固化进派生 case，模型与配置路径写成绝对路径；case 旁若已有与源模型指纹一致的 inventory，会一并带到派生目录，方便后续 `plan` / `run-case` 直接使用。

**optimize**（顺序）：

1. 离线预检：模型必须是 `.step` / `.stp`；`mode` 或 `config` 至少给一个；源 inventory 必须存在且 `model_sha256` 与源模型一致（没有则自动 `inventory` 一次，写回默认位置）。
2. 解析全部面目标：`supports` / `loads` / `thermal.sources` / `thermal.convection_targets` / 谐响应与瞬态的 `excitation.target` / 拓扑 `exclude_regions` 中按面规则（`face_ids`、`body_extreme_centroid`）解析的选择器，加上 `bolts[].connection=beam` 匹配到的参考 / 移动孔面。**任何一个解析不了就拒绝**（退出码 2），不带着未保护的关键面去优化。
3. 生成保护区并调用 `optimize-geometry`（见下）。
4. 对优化后的模型强制重新 `inventory`。
5. 选择器重映射与校验（见下）。
6. 写出派生 case；有螺栓时在新 inventory 上重新匹配孔面。
7. 写 `preparation_result.json`。

### 自动保护区

每个关键面生成一个球形保护区：球心取 inventory 的面质心，半径取 `max(50 µm, 1% × √(面积/π))`（按模型单位换算）。子技能把"包围盒包含球心"的候选面视为受保护，所以小球只命中关键面自身和它面上的特征，不会把周围一圈都冻住。类型按角色翻译：结构模式下固定面 → `constraint`、载荷面 → `load`、螺栓孔面 → `contact`；热模式下热源 → `heat_source`、对流面 → `cooling`；其余一律 `critical`（所有模式都接受）。按体选择的目标（例如整个体发热）不生成保护区，会列在结果的 `unprotected_body_targets` 里。

合并后的完整配置写在运行目录的 `geom_config.yaml`，用户原有配置原样保留，自动区追加在后；同名时自动区加序号而不是覆盖用户区。

> **注意**：结构模式只要存在任何一个保护区，子技能的"删小孔 / 删小凸台"就会启用（一个保护区都没有时才自动关闭）。自动保护区只覆盖上面列出的关键面，其余小孔会被删。另有必须保留的特征时，走"优化·精细"并在 YAML 里补 `protected_regions`。

### 选择器重映射

优化后 face ID 会整体漂移。`prepare-case` 按"质心 + 面积"在新旧两份 inventory 之间给每个旧面找回对应的新面（质心绝对容差 1 µm，面积相对容差 1e-4，均按模型单位换算）：

- `face_ids` 规则：每个旧 ID 都唯一匹配才改写成新 ID；否则该选择器失败。
- `body_extreme_centroid` 规则：在新 inventory 上重新解析，必须与"旧结果经映射后的面集合"完全一致；规则本身不变。
- `body_ids` / `body_name` 规则：在新 inventory 上重新解析，解析到的实体必须不变；体积变化记入报告。
- 螺栓手工指定的 `reference_face_ids` / `mobile_face_ids` 按同一映射改写。

状态有四种：`verified`（ID 没变）、`remapped`（已改写）、`failed`（被字段引用但对不上：`lost` 找不到、`ambiguous` 多个候选、`merged` 被合并）、`kept_unreferenced`（没有被任何字段引用，对不上也原样保留并给出警告）。**不猜**：找不到或有歧义一律算失败。

### 失败处理与退出码

| 退出码 | 含义 | 现场 |
|---|---|---|
| 0 | 成功 | 派生 case 与 `preparation_result.json` 可用 |
| 2 | 输入被拒绝，未做任何改动 | `ask` 未给 `--decision`、选择器未填、inventory 指纹不一致、模型不是 STEP、运行目录已存在、子技能拒绝等 |
| 1 | 已优化但结果不可用 | 被引用的选择器或螺栓孔面对不上。派生 case 已被改回 `decision: ask`，`run-case` 会继续拒绝；优化后的 STEP、新 inventory 与结果报告保留在运行目录供排查 |

结果为 1 时，向用户报告 `preparation_result.json` 的 `selector_remap` 与 `error`，由用户决定重试（把相关面加入保护区，或关闭 `unify_same_domain`）还是改选不优化。

### 产物

运行目录 `<run-root>\<case_id>\prepare_<run-id>\`：

| 文件 | 说明 |
|---|---|
| `case_prepared.yaml` | 派生 case：`geometry_optimization` 已固化、`model.file` 指向实际使用的模型、`face_ids` 已重映射。后续 `plan` / `run-case` 一律传它 |
| `observed_inventory.json` | 优化后模型（skip 时为源模型）的盘点，带 `model_sha256` |
| `optimized.step` | 优化后的 STEP（仅 optimize） |
| `geom_config.yaml` | 合并后的完整几何前处理配置（仅 optimize） |
| `preparation_result.json` | 完整结果：决定、保护区、优化摘要、逐选择器重映射报告、失败明细、假设与警告 |

## 单独调用 `optimize-geometry`

不经决策门直接使用子技能的入口保持不变：

```powershell
& $py -X utf8 -m cae_auto.cli optimize-geometry <original.step> `
  --mode structural --config <sim_geom_opt.yaml> --output <optimized.step>
```

`--mode` 可选值：`structural`、`thermal-steady`、`thermal-transient`、`icepak`；`--config` 可省略，省略时使用该模式的保守默认规则。这种方式不会做保护区生成、重新盘点与选择器重映射，流程中应走 `prepare-case`。

桥接层只使用标准库，优先读取：

- `SIM_GEOM_OPT_HOME`：覆盖子技能根路径；默认定位本仓库 `subskills/sim-geom-opt`；
- `SIM_GEOM_OPT_PYTHON`：优化器 Python 解释器；否则使用其 `.venv\Scripts\python.exe`。

优化器在独立子进程中运行，**不会向 ANSYS-SKILL 的 `.venv` 安装 OCP/VTK**。标准输出为单个 JSON，包含模式、优化前后实体/面/边数量、体积、被移除特征摘要和警告。原模型始终只读，优化结果写入 `--output`；输入输出不能为同一路径。

## 已知边界与未验证项

- **尚未做真机端到端验证**：本功能的离线单测用假的优化器与盘点器覆盖了门控、保护区、重映射与全部失败路径（`tests/unit/test_case_preparation.py`），但没有在真实 Workbench + OpenCascade 上跑过完整链路。
- 重映射依赖两个未被真机证实的假设：ANSYS 导入 STEP 后的面质心 / 面积与优化前对未受影响的面保持一致（1 µm / 1e-4 以内）；ANSYS inventory 的质心与 OCP 的面包围盒处于同一坐标系与单位。任一假设不成立会表现为选择器"对不上"而失败（不会静默放过），届时需要放宽容差或改用别的匹配依据。
- 自动保护区只保护关键面自身，不保护关键面附近的特征；关键面被邻近删除连带合并的情况由重映射校验拦截。
- 匹配容差目前是模块常量（`case_preparation.py` 顶部），CLI 未暴露。

规则、阈值、`protected_regions` 的完整语法见 `subskills/sim-geom-opt/README.md` 与 `subskills/sim-geom-opt/docs/USER_GUIDE.md`。
