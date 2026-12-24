# 网格划分能力（v1.2.0 文档；网格能力自 v0.5.0 引入）：结构网格、固体热网格与 case 级 `case.mesh`

> 适用版本：`ANSYS-SKILL` 子仓库 v1.3.0（v1.2.0 评审整改 Batch 1–3+5：staging/manifest、预检四态、回读比对、review/adoption、收敛 study 登记复用、峰值表、paths/doctor/门禁、N1 阈值回读修复；v1.2.0 批次 1/2 网格能力保留）；ANSYS 2025 R2 v252 真机校核（N1 探针、热静力链）；其余真机矩阵见 `docs/VERIFIED_MATRIX.md`。
> 本文件描述当前已实现并经过真实验证的网格能力、输入契约、质量门槛、提速逻辑与边界。

## 1. 范围与结论

- 新增两条**互相独立**的 mesh-only 命令（不启动求解）：
  - `mesh-structural`：结构类网格，ANSYS Mechanical（Static Structural 宿主模板），默认二次单元。
  - `mesh-thermal`：热网格的**固体导热分支**（`medium: solid`），ANSYS Mechanical（Steady-State Thermal 宿主模板），默认一次单元。
- **不做 Fluent 流体/共轭传热网格**：你的常用分析（稳态/瞬态热、稳态/瞬态结构、模态、随机振动、功率谱 PSD、拓扑优化）都在 Mechanical 固体域完成；空气侧用对流换热系数边界，导热硅脂/导热垫/灌封胶按薄层实体、接触热阻或等效材料层处理。只有需要求空气流场本身（CFD/共轭传热）才需要 Fluent Meshing。`medium: fluid` 显式 `ValueError` 拒绝；Fluent 会话探测记录见 `docs/mesh_fluid_notes.md`。
- v0.9.1 起 `case.mesh` 已接入 `run-case`（见 §9、§10）：`plan` 在 `mesh.decision=ask` 时退出码 3，`run-case` 在 `explicit` 下执行显式网格设置与质量门槛；`inventory` 输出含 `model_sha256`（v0.5.0 起，模型文件 SHA-256，供网格绑定核对）；离线单测最新基线与结果见 `CHANGELOG.md` / 以仓库实际运行为准（v0.5.0 引入网格时的历史基线为 2417 passed = 原 718 + 新增网格 1699，见 §7.1）。

### 你的分析类型怎么用

| 分析类型 | 用哪个模块 | 默认策略（可用 spec 覆盖） |
|---|---|---|
| 稳态结构 / 瞬态结构 / 模态 / 随机振动 / PSD / 响应谱 / 拓扑优化前处理 | `mesh-structural` | 二次单元；auto 或显式全局尺寸；曲率捕获 30°；按关键区做 body/face 局部加密；结构专属质量门槛；三档用 `--all-levels` 单会话完成 |
| 稳态热 / 瞬态热 / 热应力前处理 | `mesh-thermal`（`medium: solid`） | 一次单元（热应力用 quadratic）；thermal.solid 专属尺寸/门槛；热源、热界面、对流边界用 `refinements` 显式加密；薄壁导热方向保证足够层数 |
| 空气侧散热 | 不需流体网格 | 用表面对流边界（h + 环境温度）；只有需要 h 分布/流场本身才另立项 Fluent |

> 宿主模板说明：上表的**网格规则与单元阶次策略**适用于这些分析类型；当前工具真实生成的原生 Workbench 工程固定使用 `Static Structural`（结构）与 `Steady-State Thermal`（热-固体）作为 Mechanical 宿主，**没有**自动在 Transient Structural / Modal / Random Vibration / Transient Thermal 等系统里逐一生成，也不自动求解。v0.9.1 起 `run-case` 已通过门 2 的 `case.mesh`（`explicit`）接受精细网格设置（15 个求解模板的网格段统一由 `ansys/mesh_script.py` 生成），`mesh-structural` / `mesh-thermal` 保留为独立的**预览/评估**命令（不消费 `case.yaml`），精细网格求值走 `case.mesh`。跨分析系统复用时需人工在 Workbench 共享该模型，或后续扩展模板参数。

### 薄层材料（导热硅脂/导热垫/灌封胶）

- 模块负责把薄层划好：把薄层建为独立薄实体 body，在 `refinements` 中对它用 `target: body` 给局部尺寸，厚度方向通常至少 2–3 层单元（高热流/热应力建议 3 层以上）。
- 若薄层极薄，不建议用全局变小去迁就它；保留主体尺寸 + 对薄层 body 单独给局部尺寸（热专属门槛 AspectRatio 放宽到 10），或按工程判断改用接触热阻/壳模型（不在本网格模块范围）。
- 材料、接触热阻、时间步、载荷/边界条件不属于网格模块。

## 2. 快速开始

```powershell
$r = 'G:\AI\01_projects\agent-tooling\MAVIS\ANSYS-SKILL'
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = "$r\src"
$py = "$r\.venv\Scripts\python.exe"

# 单档（默认 medium）
& $py -X utf8 -m cae_auto.cli mesh-structural "$r\cases\mesh\structural_beam_refined\mesh_spec.yaml" --run-id m01 --level medium
& $py -X utf8 -m cae_auto.cli mesh-thermal "$r\cases\mesh\thermal_solid_beam\mesh_spec.yaml" --run-id t01 --level medium

# 三档研究（--all-levels）：一次 Workbench/Mechanical 冷启动内完成 coarse→medium→fine
& $py -X utf8 -m cae_auto.cli mesh-structural "$r\cases\mesh\structural_beam_refined\mesh_spec.yaml" --run-id study01 --all-levels
& $py -X utf8 -m cae_auto.cli mesh-thermal "$r\cases\mesh\thermal_solid_beam\mesh_spec.yaml" --run-id study01 --all-levels
```

- 运行目录：`G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\mesh\<case_id>\<run_id>`（单档与三档都是**一个**全新目录；`--all-levels` 按规范顺序执行并按需规范化输入 levels）。
- 退出码：`0` = 全部生成、控制项回读与质量门槛通过；`1` = 已执行但质量门槛失败/运行失败；`2` = 输入被拒绝（非法 spec、`medium: fluid`、缺 inventory、旧盘点无指纹、指纹不匹配、目录已存在等）。stdout 为 JSON。
- 所有真实运行走现有 SolverLease（`G:\AI\01_projects\simulation-automation\ansys_work\.cae_auto_solver.lock`）串行，失败不伪造结果。

### 三档单会话执行逻辑与提速

- 旧逻辑：`--all-levels` 为每档各启一次 Workbench/Mechanical 批处理，每档都付约 45–65 s 的冷启动/导入/Mechanical 启动开销。
- 新逻辑（`backends/mechanical_study.py` + `_STUDY_TEMPLATE`）：**一次冷启动**，在同一个 Mechanical 会话内循环各档：删除上一档 sizing 控制 → `mesh.ClearGeneratedData()` → 重设全局控制（含 `UseAdaptiveSizing=False`）与 sizing → `GenerateMesh()` → 回读/质量统计/预览导出；`mech_status.txt` 仅在循环结束后写出。
- 实测（本机）：结构梁三档 **65.9 s**（Mechanical 会话内三档合计 8.0 s；其余为一次性冷启动），热固体梁三档 **67.1 s**（会话内 7.6 s）；单档运行 56.8–63.1 s。三档研究耗时≈单档一次运行。每档结果与单独运行一致（如结构梁三档节点 2110/6313/13376、单元 348/1200/2695）。
- 单档运行仍是每次一次 Workbench/Mechanical 冷启动（未引入常驻服务或跨命令复用会话）。

## 3. 代码组成与独立性

```text
src/cae_auto/meshing/
  __init__.py
  cli.py                    # 注册/分发 mesh-structural、mesh-thermal（additive）
  common/                   # 共享底座（不含物理规则/不依赖域包）
    defaults.py             # 读取并严格校验 config/mesh_defaults.yaml
    geometry.py             # inventory 摘要、refinements 预检、模型指纹绑定
    sizing.py               # 纯函数：auto 全局尺寸、三档倍率
    quality.py              # 门槛校验/合并、Mechanical 指标解析与判定
    report.py               # 网格报告 / ANSYS 原生质量统计 Markdown 渲染
    run_support.py          # run 目录、快照、RunManifest 收尾、原子 JSON
    yaml_io.py              # 严格 YAML（重复键拒绝）
  backends/
    mechanical_mesh.py      # 单档/多档 Mechanical mesh-only 脚本渲染、批处理、回读解析与核对
    mechanical_study.py     # 单会话多档研究编排（证据/合并报告/Manifest/结论）
  structural/               # contract / planner / runner（结构专属）
  thermal/                  # contract（仅 solid；fluid 显式拒绝） + solid/{planner,runner}
config/mesh_defaults.yaml   # structural / thermal.solid 两套独立默认；thermal.fluid 仅预留占位
templates/mesh_structural_template.yaml, mesh_thermal_solid_template.yaml
cases/mesh/...              # 结构/热固体基准 spec + DZ097 真实参考件（input/inventory/spec/case）
tests/unit/mesh/            # 1699 个离线单测（契约、尺寸、门槛、脚本、独立性、指纹、单会话研究）
docs/MESHING.md, docs/mesh_fluid_notes.md
reports/mesh_structural.md, reports/mesh_thermal_solid.md
```

独立规则：`structural/*` 与 `thermal/solid/*` 互不 import，各自拥有专属默认段、单元阶次、模板、门槛与测试；共享的只有 `common` 与 `backends`。`common` 不 import 两个域模块。

## 4. 输入契约（严格 YAML，未知键/重复键报错）

| 字段 | 说明 |
|---|---|
| `schema_version` | 必须 `"1.0"` |
| `kind` / `medium` | 结构：`kind: structural`；热：`kind: thermal` + `medium: solid`（`fluid` 显式拒绝） |
| `case_id` | ASCII `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}`，作运行目录名 |
| `model` | STEP 等模型路径，相对 spec 所在目录解析；必须存在 |
| `inventory` | 可选；`global_size_mm: auto` 或给出 `refinements` 时**必须**提供（或 spec 同目录有 `observed_inventory.json`）。用当前 `inventory` 命令生成（输出含 `model_sha256`；模型改动后应重新盘点） |
| `allow_unverified_inventory` | 可选布尔，默认 `false`。inventory 缺少 `model_sha256`（旧盘点）时默认**拒绝**；设为 `true` 才接受旧盘点并在审计标记 `inventory_model_binding.verified=false` |
| `raw_length_unit` | 可选，inventory raw 数值单位：`mm`(默认)/`m`/`cm`/`in`/`um`/`ft`；网格尺寸始终是 mm |
| `global_size_mm` | `auto` 或正数（mm，medium 档基准尺寸）；显式数值时可不给 inventory（但给 `refinements` 仍需 inventory） |
| `refinement_factor` | 可选 `1.05..3.0`，默认 1.4；coarse = base×r，fine = base/r；局部尺寸同倍率缩放 |
| `element_order` | 结构默认 `quadratic`；热固体默认 `linear`；均支持 `program_controlled` |
| `growth_rate` / `curvature_normal_angle_deg` | 默认 1.3 / 30°（1..179）；CaptureCurvature 默认开（默认值来自 `config/mesh_defaults.yaml` 的 `capture_curvature`） |
| `capture_curvature` | 默认 true；v252 中切换它会清掉已设 ElementSize，脚本固定 ElementSize 最后设并在生成后回读 |
| `quality_plots` | 可选 `primary`（默认，仅 ElementQuality 质量云图）/ `all`（各指标各一张）/ `none`；生成 `mesh_preview_quality_<Metric>.png`（三档为 `mesh_preview_<level>_quality_<Metric>.png`），失败只记录原因不影响网格结果 |
| `size_strategy` | 可选 `legacy`（默认，现行 `min(bbox_diag/divisor, min_body_extent/3)`）/ `auto_v2`（opt-in：per-body `t_body/3`、薄体门控 `2V/A`、`L_max/14`、节点预算反推 `h_budget`；审计同时记录 `sizing_v2_suggestion` 供参考） |
| `method` / `methods` | `method` 默认 `program_controlled`，可选 `automatic/sweep/hex_dominant/multi_zone/tetra_patch_conforming/tetra_patch_independent`；`methods: [{target: body, body_indices: [...], method: ...}]` 按 body 控制，重复 body 拒绝 |
| `gate_mode` | `strict`（默认，现行 6 键最坏单元门槛 + L1 原生 error=0 硬门）/ `balanced`（原生 error=0 + 原生 warning 占比≤1% + 工程阈值超限占比≤1%；不要求最坏单单元达标） |
| `use_adaptive_sizing` / `mesh_optimization` / `target_quality` | 显式 opt-in 开关，默认 false / false / 不设；v1.3.1 起 `case.mesh.use_adaptive_sizing=true` 在 `run_case` 预检显式拒绝（求解模板统一要求回读 `UseAdaptiveSizing=False`，v252 自适应尺寸可能忽略显式 ElementSize）；独立 mesh 预览仍可探索 |
| `auto_refine` / `face_selectors` | `auto_refine` 默认 false：自动薄体/圆柱/圆角候选与 `face_selectors` 规则解析只在 audit/报告显示；为 true 才注入规划（显式 refinements 优先）；`face_selectors` 规则：`cylinder_radius_le/ge`、`face_area_le`、`centroid_axis_le/ge`、`surface_type_contains`（可选 `size_mm`/`behavior`/`axis`） |
| `refinements` | 局部 sizing 列表：`target: body` + `body_indices`（0-based，inventory bodies 顺序）或 `target: face` + `face_ids`；`size_mm`>0（medium 档尺寸）；`behavior: soft`(默认)/`hard`。同一 body/face 重复、越界 body index、未知 face id 启动前拒绝 |
| `quality_gates` | 可部分覆盖，与本域默认合并后完整校验 |

### 默认值（`config/mesh_defaults.yaml` 两段独立）

| 项 | structural | thermal.solid |
|---|---|---|
| auto 全局尺寸（medium） | `min(bbox_diagonal/24, min_body_extent/3.0)`，夹在 `[0.05, 200]` mm | `min(bbox_diagonal/20, min_body_extent/3.0)`，夹在 `[0.05, 200]` mm |
| 默认单元阶次 | `quadratic` | `linear` |
| growth_rate / curvature angle | 1.3 / 30° | 1.3 / 30° |
| capture_curvature / use_adaptive_sizing | true / false | true / false |
| mesh_method / quality_plots / size_strategy / gate_mode | program_controlled / primary / legacy / strict | program_controlled / primary / legacy / strict |
| 节点预算提醒 | 2,000,000 | 1,500,000 |
| 质量门槛（初值） | EQ min ≥0.30、EQ avg ≥0.70；Skew max ≤0.85；AR max ≤5；Jac max ≤10；网格非空 | EQ min ≥0.20、EQ avg ≥0.65；Skew max ≤0.90；AR max ≤10；Jac max ≤20；网格非空 |

- `min_body_extent` 为最小 body 包围盒的最小非零边长（薄壁厚度保守代理）；medium 取 3 层，配 1.4 倍率 coarse 仍 >2 层、fine ≈4 层。实际厚度方向层数还受几何与取整影响，报告以节点/单元与回读为准。
- 质量门槛为工程初值，可按 spec 覆盖；**不是产品验收标准**，超门槛如实返回，不放宽凑通过。

## 5. 正确性与质量证据链

1. **只划分不求解**：Workbench 批处理固定 `finalize_update=False`，仅 `model.Mesh.GenerateMesh()`；不调用 Solve。
2. **必须关闭自适应尺寸（用户要求保留的修复）**：v252 默认 `UseAdaptiveSizing=True` 时会忽略显式全局 `ElementSize`（真实 DZ097 件设 2.0/1.5/1.0 mm 得到逐位相同的 156,239 节点/100,868 单元）。脚本固定 `mesh.UseAdaptiveSizing = False`，在 GenerateMesh 后回读必须为 `False`，否则 `controls_ok=false`。关闭后 2.0/1.5/1.2 mm 分别得到 164,208/239,478/358,660 单元，全局尺寸真正生效。
3. **`MeshOptimization/TargetQuality` 已暂缓**：探索中曾测 `MeshOptimization=True + TargetQuality=0.30` 对 DZ097 有改善（EQ min 0.1377→0.3001、AR max 21.40→7.805、Jac max 18.35→8.948），但按用户要求**不纳入默认后端**（代码中已移除对应赋值与回读）；仅作为实验数据保留在文档/参考件记录中。
4. **设置顺序与生成后回读**：先设 ElementOrder/CaptureCurvature/CurvatureNormalAngle/GrowthRate 与局部 sizing，最后设 `ElementSize`；GenerateMesh 完成后重新读取全部控制项：全局尺寸（解析 mm 比对）、ElementOrder（设置回读+生成后两处）、UseAdaptiveSizing=False、CaptureCurvature、CurvatureNormalAngle、GrowthRate；每个 sizing 的 kind、选中实体 ID、回读尺寸、Behavior、名称（Body/Face Sizing）、类型（ElementSize）、Suppressed=False、Location IDs 与预期集合一致。任何缺失/ERR/不一致 → `controls_ok=false` → 档位 `failed`、Manifest `failed`。
5. **指标身份核验**：若脚本报告的实际激活 `MeshMetric` 名称缺失或与请求不一致，该指标全部当 None（门槛 FAIL），不会把旧指标套到新名字下。
6. **质量指标**：v252 Mechanical 原生体积指标 `ElementQuality`（0–1，越大越好，综合主指标）、`Skewness`、`AspectRatio`、`JacobianRatio`；v252 体积网格**无** OrthogonalQuality，不使用。同时记录 ANSYS 原生 Warning/Error 计数（`GetVolumeMeshQualityCountFailed/WarningCountFailed/WarningLimit/ErrorLimit` 等）作为参考。
7. **inventory 预检与指纹**：启动前校验 refinements 的 body 范围/face id/重复选择（`case.mesh explicit` 的 refinements 现在也在 run-case 启动前预检，越界/未知 face id 直接退出码 2；`face_ids` 统一为正整数）；inventory 必须带与当前模型 SHA-256 一致的 `model_sha256`（当前 `inventory` 命令自动写入；真实盘点 `meshinv01` 已验证），缺失或不一致默认拒绝；仅显式 `allow_unverified_inventory: true` 才接受旧盘点并标记未验证。输入的 spec/inventory 字节在启动前捕获，运行结束后写入 `input/` 快照；Manifest 哈希复验。`body_indices` 映射的当前 body geo ID 与回读 Location ID 对照；无跨版本持久 body 标识，模型变更须重新盘点。
8. **自动预览图**：GenerateMesh 后 `ExtAPI.Graphics.Camera.SetFit()` + `ExtAPI.Graphics.ExportImage(...)` 导出 `mesh_preview.png`（单档）或 `mesh_preview_<level>.png`（三档），已在批处理真实可用（800×600）；失败只记录原因不影响网格结果。单档报告内嵌相对链接。
9. **质量云图（v1.1.0，G1）**：预览后按 `quality_plots`（默认 `primary`）设 `mesh.MeshMetric = ElementQuality` 再导出 `mesh_preview_quality_ElementQuality.png`（`all` 则逐指标导出 `mesh_preview_quality_<Metric>.png`，三档为 `mesh_preview_<level>_quality_<Metric>.png`）；导出后恢复 `MeshMetric=None`，失败只写 `quality_preview_error` 不影响网格状态。
10. **case.mesh explicit 控制回读与 fail-closed（v1.1.0，P0-2/P0-3）**：`ansys/mesh_script.py` 在 `mesh_extra.json` 写 `mesh_controls`（expected + readback：global_size/ElementOrder/UseAdaptiveSizing/CaptureCurvature/CurvatureNormalAngle/GrowthRate/每个 sizing 的 name/type/element_size/behavior/suppressed/location_ids）；`_apply_mesh_extras` 比对不一致、`compute_quality_error`/`metrics` 记录带 error、`mesh_stats` 缺失或非法均 fail-closed（即使未写 `quality_gates`），`run-case` 判 `failed`。

## 6. 运行产物

单档运行（`<run_root>\<case_id>\<run_id>\`）：`input/`（模型副本、`mesh_spec_snapshot.yaml`、`inventory_snapshot.json`）、`proj\proj.wbpj`+`proj_files\`（含 `dp0\global\MECH\SYS.mechdb` 带网格模型）、`mech_setup.py`、`journal.wbjn`、`mesh_mechanical_result.json`、`mesh_quality.json`、`mesh_report.md`、`mesh_preview.png`、按需 `mesh_preview_quality_<Metric>.png`、`case_mesh_block.yaml`（可直接粘贴进 case.yaml 的 medium 档 mesh 块，G4）、`run_manifest.json`、`mesh_outcome.json`、`DONE/FAILED` 等。

三档研究（同一 `<run_root>\<case_id>\<run_id>\`）：`mesh_study_mechanical.json`（各档原始回读）、`mesh_study_quality.json`（规划审计/控制核对/指标/门槛/transport/耗时）、`mesh_study_report.md`（总览表 + 每档完整报告 + 预览图 + ANSYS 原生统计）、`mesh_preview_<level>.png`、按需 `mesh_preview_<level>_quality_<Metric>.png`、`case_mesh_block.yaml`（medium 档，G4）、`run_manifest.json`（stage `mesh-structural-study` / `mesh-thermal-solid-study`）、`mesh_study_outcome.json`（对外 JSON 摘要）、原生 `proj\proj.wbpj`（保存循环结束时最后一档的网格）、脚本/日志等。退出码与状态方式同单档；整体状态：全过 succeeded；均生成/控制通过但至少一档门槛失败 quality_failed；任一档生成/控制失败 failed。

**数值收敛**：三档只证明网格按档细化且质量达标；最大应力/位移/频率/温度等数值收敛需用求解器对三档分别求解后比较，本命令不求解、不宣称数值收敛。

## 7. 最终真机验证证据（2026-12-18，最终后端：仅 `UseAdaptiveSizing=False`，无 MeshOptimization 默认）

### 7.1 离线回归

- 环境：Windows；ANSYS 2025 R2 v252（第三方整合安装）；仓库 `.venv` Python 3.12。
- 离线单测：`tests/unit` 全量 **2417 passed, 2 warnings**（**v0.5.0 当时基线**；当前全量基线见 `CHANGELOG.md`）（原 718 + 网格新增 1699，其中单会话多档研究测试 32 个；IronPython 2.7.4 `ipy.exe` 编译新增研究脚本通过）。
- 生产端指纹实测：`inventory` 对 `thermal_case` 真实盘点（`meshinv01`）写出文件含 `model_sha256=a2397cbe...c975`，与模型一致。

复跑命令：
```powershell
$r='G:\AI\01_projects\agent-tooling\MAVIS\ANSYS-SKILL'; $env:PYTHONUTF8='1'; $env:PYTHONPATH="$r\src"
& "$r\.venv\Scripts\python.exe" -m pytest -q "$r\tests\unit" -p no:cacheprovider
```

### 7.2 结构模块（`mesh-structural`，最终后端）

| 运行（`G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\mesh\`） | 模式/档位 | 全局 / 局部尺寸 mm | 节点 / 单元 | EQ min / avg | AR max | Skew max | Jac max | 状态 |
|---|---|---|---:|---|---:|---:|---:|---|
| `mesh_structural_beam_refined\fastS`（单会话三档） | coarse | 5.6；body 3.5 / face 2.8 | 2110 / 348 | 0.9596 / 0.9596 | 1.333 | 1.31e-10 | 1.000 | succeeded |
| 同上 | medium | 4.0；2.5 / 2.0 | 6313 / 1200 | 0.9734 / 0.9734 | 1.250 | 1.31e-10 | 1.000 | succeeded |
| 同上 | fine | 2.857；1.786 / 1.429 | 13376 / 2695 | 0.9977 / 0.9977 | 1.061 | 1.31e-10 | 1.000 | succeeded |
| `mesh_structural_beam\fastB`（无局部加密，clean） | single medium | 4.0 | 1440 / 225（Hex20） | 1.000 / 1.000 | 1.000 | 1.31e-10 | 1.000 | succeeded |
| `probe_struct_prog_hard\fastPH`（program_controlled + body hard 3.0） | single medium | 4.0；body 3.0 hard | 3035 / 528 | 0.99993 / 0.99993 | 1.010 | 1.31e-10 | 1.000 | succeeded |
| `mesh_structural_cantilever\fastQ`（负例） | single medium | 3.333；body 2.5 / face 1.5 | 21764 / 4449 | **0.0947** / 0.9570 | **16.563** | 0.7722 | 6.320 | **quality_failed（2 项：EQ min、AR max）** |

- fastS 三档 `succeeded`、所有 `controls_ok=true`（含 UseAdaptiveSizing=False 回读）、`monotonic_refinement_observed=true`、`manifest_verified=true`、`inventory_model_binding.verified=true`；墙钟耗时 **65.9 s**（Mechanical 会话内三档合计 8.0 s：GenerateMesh 3.096/1.266/1.819 s）。
- fastB 单档墙钟 56.8 s；fastPH 63.1 s；fastQ 60.8 s。fastQ 控制项通过但严格门槛失败 2 项（EQ min 0.0947<0.30、AR max 16.563>5；EQ avg/Skew/Jac 通过），`status=quality_failed`、退出码 1、`manifest_stage_status=failed`、`manifest_verified=true`，证明门禁有效。
- 三档每档均有预览图 `mesh_preview_{coarse,medium,fine}.png` 与报告（含 ANSYS 原生 Warning/Error 统计）。

### 7.3 热模块-固体分支（`mesh-thermal`, `medium: solid`，最终后端）

| 运行（`mesh_thermal_solid_beam\fastT`，单会话三档） | 档位 | 全局 / face[24,25] mm | 节点 / 单元 | EQ min / avg | AR max | Skew max | Jac max | 状态 |
|---|---|---|---:|---|---:|---:|---:|---|
| 同上 | coarse | 5.6 / 4.2 | 320 / 171 | 0.9486 / 0.9486 | 1.316 | 1.31e-10 | 1.000 | succeeded |
| 同上 | medium | 4.0 / 3.0 | 650 / 400 | 0.9436 / 0.9436 | 1.333 | 1.31e-10 | 1.000 | succeeded |
| 同上 | fine | 2.857 / 2.143 | 1296 / 875 | 0.9792 / 0.9792 | 1.191 | 1.31e-10 | 1.000 | succeeded |

- 三档全部 `succeeded`，`controls_ok=true`（Linear 阶次设置与网格后回读、UseAdaptiveSizing=False、face[24,25] 位置/尺寸/行为/名称/类型/Suppressed 全一致）、热专属门槛全过、`monotonic_refinement_observed=true`、`manifest_verified=true`、绑定 verified；墙钟 **67.1 s**（Mechanical 会话内 7.6 s）。每档预览图与合并报告已生成。未做热求解/温度收敛。

### 7.4 真实参考件 DZ097（仅作外观参考，用户已接受）

- 模型：`SIM-GEOM-OPT\examples\output\dz097\dz097_structural_default.step`（冻结副本 `cases/mesh/dz097_structural/input/`，SHA-256 `1b2d99be…5d8285`）；真实 inventory `dzinv01` 已绑定；1 body、192 面、180×116×20 mm、约 59.7 cm³ 薄壁腔体。
- 交付的参考网格（`G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\mesh\mesh_dz097_structural\cand01`；截图/工程/报告已复制到 `G:\AI\04_tests\evidence\mesh-division-results\`）：1.5 mm 二次单元、曲率 30°、growth 1.2；**该次原型运行同时开启了 `MeshOptimization=True + TargetQuality=0.30`（现已按用户要求暂缓、非默认）**；406,024 节点 / 239,555 单元；EQ min/avg 0.3001/0.7922、AR max 7.805、Skew max 0.9357、Jac max 8.948；ANSYS 原生 Error 限值 0 超限、Warning 371 AR + 11 Skew（约 0.16%）。用户看截图后接受其外观，作为参考；默认后端（不含 MeshOptimization）在同一件上的结果为 405,910 节点/239,478 单元、EQ min 0.138、avg 0.792、AR max 21.4、Skew max 0.976、Jac max 18.35——默认后端指标不同，本参考件交付不影响基准验证结论。
- 交付说明见 `G:\AI\04_tests\evidence\mesh-division-results\README_查看说明.md`（该目录保持参考件原始产出）。

### 7.5 可复现证据

- 所有原始证据（Workbench 工程、脚本、日志、JSON、预览图、Manifest）在外部 `G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\mesh\...`，路径见上；不入库。
- 单档摘要报告 `reports/mesh_structural.md`、`reports/mesh_thermal_solid.md`；真实参考件交付目录 `G:\AI\04_tests\evidence\mesh-division-results\`。

## 8. 已知边界与未实现（显式拒绝/不宣称）

- 不做 Fluent 流体/共轭传热网格；`medium: fluid` 显式拒绝（`docs/mesh_fluid_notes.md` 留探测记录）。
- **`MeshOptimization/TargetQuality` 暂缓**：实验有效但按用户要求未纳入默认；默认后端仅保留 `UseAdaptiveSizing=False` 修复。
- 单档运行仍是每次一次 Workbench/Mechanical 冷启动（约 45–65 s 固定开销）；本版只对 `--all-levels` 做单会话复用，不提供跨命令常驻服务；每次 GenerateMesh 本身耗时随网格规模增长（如 DZ097 1.5 mm 约 21 s）。
- 不自动识别热源/热界面/接触对/螺栓孔；局部加密由用户在 `refinements` 用 body_indices / face_ids 显式指定（`inventory` 提供清单）。
- 不提供壳/梁/混合维单元建模，不自动检测薄壁并强制扫掠层数；只做三维实体网格（body/face sizing + 全局曲率捕获）。
- 不提供 Meshing 方法（Sweep/HexDominant/MultiZone 等）控制；默认由 Meshing 程序控制。
- 只有最小/最大/平均/标准差质量统计与 ANSYS 原生计数；无逐单元位置/超限分布导出（列为 P2）。门槛按最坏单元 min/max 判定，偏严格；`program_controlled` 只核对设置回读为 ProgramControlled，未逐单元核验实际阶次。v1.1.0 新增 strict/balanced 之外的 L1/L3/L4 仍属 P1 待做（当前仅原生计数参考）。
- 自动尺寸默认仍是 legacy 包围盒公式；v2 尺寸（per-body `t_body/3`、薄体门控 `2V/A`、`L_max/14`、节点预算反推 `h_budget`）已实现为纯函数，审计记录 `sizing_v2_suggestion`，需 spec 显式 `size_strategy: auto_v2` 才替换默认；不自动识别孔径/圆角做局部加密（P1）。
- v1.2.0 已提供 `method/methods`（Sweep/HexDominant/MultiZone/Tetra patch conforming/independent/Automatic）、自动加密建议器与规则选面（默认只出建议，`auto_refine: true` 才注入）、`gate_mode: balanced`、`MeshOptimization/UseAdaptiveSizing` opt-in；**runner 级自动重试循环（P1-5）、逐单元导出、常驻会话仍待后续批次**（重试决策纯函数 `common/retry.py` 已就绪）；`case.mesh explicit` 暂不消费 `auto_refine/face_selectors`（仅独立 mesh spec 支持）。
- `mesh-structural` / `mesh-thermal` 不求解、不消费 `case.yaml`（独立 mesh spec）；v0.9.1 起求解阶段的网格设置走 `case.mesh`、数值收敛研究走 `mesh-convergence`（只对比指标稳定性，不构成物理验收）；宿主模板固定 `Static Structural` / `Steady-State Thermal`，未在其它结构/热分析系统内逐一自动生成。
- 本机 ANSYS 为第三方整合“学习版”，许可/组件以每次真实运行实测为准，不保证长期稳定。
- 用户真实产品验收：DZ097 为参考样件（用户接受外观）；该件交付版使用了已暂缓的实验开关；其它真实模型尚未验收。

## 9. case 级网格契约 `case.mesh`（门 2，v0.9.1）

`case.mesh` 是 `CaseSpec` 的可选顶层块：**不写 `mesh` 等同 `decision: default`**（原生默认网格，全局尺寸由 `--element-size-mm` 决定，默认 2.0 mm；老 case 与基准行为不变）。`decision` 默认 `ask`——`start-case` 产出的骨架 `03_case/case.yaml` 就带 `mesh: {decision: ask}`，天然是门 2；用户必须选定方案后改写 `decision`，Agent 不得代选（问法模板与执行见 `SKILL.md` 步骤 1）。

| `decision` | `plan` | `run-case` | 行为 |
|---|---|---|---|
| `ask` | `mesh_gate.pending=true`、`blockers` 含待决策说明，**退出码 3** | **拒绝**（退出码 2） | 待用户决策 |
| `default` | 照旧 | 照旧 | 原生默认网格（2.0 mm，`--element-size-mm` 可覆盖） |
| `explicit` | 照旧 | 使用 `case.mesh` 给出的设置 | 见下；会把 `mesh_extra.json` 的统计/质量指标并入 `metrics` |
| `convergence` | 照旧 | **拒绝**并提示用 `mesh-convergence` | 走 §10 的收敛研究 |

`plan` 输出中的 `mesh_gate` 结构：`{declared, decision, pending, options: ["default","explicit","convergence"], note, settings}`；`settings` 汇总 `global_size_mm` / `growth_rate` / `capture_curvature` / `curvature_normal_angle_deg` / `element_order` / `refinement_count` / `quality_gates`。

**`explicit` 下允许的字段**（`contract/models.py::MeshSpec` + `MeshRefinementSpec`；其它 decision 带任何设置都会被契约拒绝）：

| 字段 | 约束 / 说明 |
|---|---|
| `global_size_mm` | 可选正数（mm）；不给时用 `--element-size-mm`（默认 2.0）；两处都给且不一致会抛 `ValueError`（退出码 2） |
| `growth_rate` | 1.0..5.0（有限数） |
| `capture_curvature` | 布尔；未给/为 false 时禁止给 `curvature_normal_angle_deg` |
| `curvature_normal_angle_deg` | 0 < 角度 < 180（有限数）；**必须同时 `capture_curvature: true`**，否则契约拒绝（避免角度被静默忽略） |
| `element_order` | `linear` \| `quadratic` \| `program_controlled` |
| `refinements` | 列表：`target: body` 配非空 `body_indices`（0-based，不重复）且不能给 `face_ids`；`target: face` 配非空 `face_ids`（正整数、不重复）且不能给 `body_indices`；`size_mm` 正数；`behavior: soft`（默认）\| `hard` |
| `quality_gates` | 可用键：`min_element_quality`、`min_average_element_quality`、`max_skewness`（有限数且 ∈[0,1]）、`max_aspect_ratio`、`max_jacobian_ratio`（有限数且 ≥1）、`require_mesh_nonempty`（布尔）；未知键、越界值、非有限数、错类型在契约加载阶段即拒绝（`plan`/`run-case` 退出码 2） |
| `quality_profile` | 可选 `structural`（默认，兼容旧行为）或 `thermal_solid`；仅在 `explicit` 下允许，决定 `quality_gates` 未覆盖键使用哪一段默认门槛（v1.1.0，P0-4） |
| `method` / `methods` | 可选，同独立 spec；`methods: [{target: body, body_indices: [...], method: ...}]`；v1.2.0 支持并回读核对 |
| `gate_mode` | 可选 `strict`（默认，兼容旧行为）或 `balanced`（v1.2.0，L1/L3 占比门禁） |

> **v1.3.0 N1 真机探针（v252，2026-12-23）**：结构梁 `balanced` + 自定义阈值 `ElementQuality 0.05 / AspectRatio 5.0 / Skewness 0.9` 在 `mesh-structural` 中 `succeeded`、`quality_gates_passed=true`、`manifest_verified=true`；`custom_exceedance.applied_limit` 回读分别为 `'0.05'` / `'5'` / `'0.9'`，Set/Get 及恢复均通过（`Quantity` 对象按字符串解析，不能直接 `float()`）。注意 v252 会把 `Skewness` 请求 1.0 夹到 0.9（回读 0.9 != 1.0 时按 fail-closed 报错，请请求 ≤0.9）。
| `use_adaptive_sizing` / `mesh_optimization` / `target_quality` | 可选显式 opt-in 开关，默认关闭；开启后回读核对 |

- **质量门槛只在显式写出时评估并强制**：不写 `quality_gates` 时 `run-case` 只把网格统计/质量指标记入 `metrics`，不判门槛（但指标/mesh_controls/统计损坏仍 fail-closed 判 `failed`）；写了则与 `config/mesh_defaults.yaml` 的对应段（`quality_profile: structural` 默认取 structural；`thermal_solid` 取 thermal.solid）默认值合并后逐项判定（默认 `min_element_quality 0.30`、`min_average_element_quality 0.70`、`max_skewness 0.85`、`max_aspect_ratio 5.0`、`max_jacobian_ratio 10.0`、`require_mesh_nonempty true`）。门槛默认为工程初值，不是产品验收标准。
- **convergence 的共用模板设置（v1.1.0，P0-6）**：`mesh.decision: convergence` 允许携带 `growth_rate` / `capture_curvature` / `curvature_normal_angle_deg` / `element_order` / `refinements` / `method` / `methods`（不能给 `global_size_mm` / `quality_gates` / `quality_profile` / `gate_mode` / `use_adaptive_sizing` / `mesh_optimization` / `target_quality`）；`mesh-convergence` 生成 level case 时继承这些设置，`global_size_mm` 按档位覆盖，`refinements` 的 `size_mm` 按 `size_i / element_size_mm` 同比例缩放（方案 A），`quality_gates` 不继承。
- **auto_retry（v1.2.x D-11/E7）**：`case.mesh.auto_retry: bool=false` 为显式 opt-in，默认关闭；当前版本尚未接入自动重试循环，声明 true 时 `run_case` 会在 `verification.auto_retry` 与 `warnings` 中如实记录 `requested=true, attempted=false, retries=0, result=not_attempted`，不会静默改方法或缩放尺寸；`decision=convergence` 与 `ask/default` 不接受 `auto_retry: true`。
- **运行结果（`explicit`）**：15 个求解模板的网格段统一由 `ansys/mesh_script.py` 生成（`MeshOptions`：element order / growth rate / 曲率捕获 / body·face 局部 sizing；全局 `ElementSize` 仍由既有 `UseAdaptiveSizing=False` + 回读逻辑保护）。`response_spectrum_srs`、`thermal_structural_one_way`、`thermal_static_chain` 三条专用 runner 路由同样把 `mesh_options` 透传进内部 `render_*_setup`，并在 `run_case` 拿到 batch 后校验实际落盘 `mech_setup.py` 含 `CAE_MESH_CONTROLS_APPLIED` 标记，缺失即 fail-closed（`failed` + 写 manifest）。运行目录写出 `mesh_extra.json`（节点/单元数与 `ElementQuality`/`Skewness`/`AspectRatio`/`JacobianRatio` 统计，进入 manifest 证据清单）；`run-case` 成功时 `metrics` 含 `mesh_nodes`、`mesh_elements`、`mesh_min_element_quality`、`mesh_avg_element_quality`、`mesh_max_skewness`、`mesh_max_aspect_ratio`、`mesh_max_jacobian_ratio`（`quality_gates` 非空时另有 `mesh_quality_gates_passed`）。门槛不过则 `run-case` 判 `failed`（`error` 含「网格质量门槛未通过」），`metrics` 清空；门槛合并/评估抛异常时由 `_apply_mesh_extras` 返回 error（`error` 含「网格质量门槛校验/评估失败」），同样判 `failed` 并写 manifest。
- **定位区分**：`mesh-structural` / `mesh-thermal` 仍是独立的 mesh-only 预览/评估命令（用各自模板的 mesh spec，**不消费 `case.yaml`**，不求解）；要给求解过程设定精细网格、看质量门槛是否通过，用 `case.mesh`（`explicit`）交给 `run-case`。
- 字段与门控细节以 `src/cae_auto/contract/models.py`、`src/cae_auto/pipeline.py::mesh_gate` 与 `SKILL.md` 步骤 1 为准。

## 10. 网格收敛研究 `mesh-convergence`（门 2 选项 D，v0.9.1）

```powershell
& $py -X utf8 -m cae_auto.cli mesh-convergence <case.yaml> --run-id c01 `
  [--run-root DIR] [--inventory PATH] [--sizes 2.8,2.0,1.43] [--levels 3] [--factor 1.4] [--tolerance 0.05] `
  [--criterion legacy|gci] [--p-theory P] [--study DIR] `
  [--reuse-from PREV] [--allow-reuse] [--operator WHO] `
  [--element-size-mm 2.0] [--timeout-s 1800] [--setup-timeout-s 600]
```

- **前提**：case 的 `mesh.decision` 必须为 `convergence`（否则拒绝，退出码 2）；inventory 定位优先级：`--inventory PATH` 优先；缺省先查 case 同目录 `observed_inventory.json`；若 case 位于 `<study>/03_case` 且 `<study>/study.json` 存在，则自动使用 `<study>/02_inventory/observed_inventory.json`；仍不存在则退出码 2。`--run-root` 默认同 `run-case`（`G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases`）。
- **档位尺寸**：`--sizes` 逗号分隔、coarse→fine，**必须 2..5 档且严格递减**（重复/递增/单档/超 5 档都被拒绝，退出码 2）；不给时按 `--levels`（2..5 的整数，默认 3）、`--factor`（`1.0 < factor <= 5.0`，默认 1.4）与 `--element-size-mm`（默认 2.0）推导：`size_i = element_size_mm × factor^((levels-1)/2 - i)`（i 从 0 起），例如默认 3 档/1.4/2.0 → 约 2.8 / 2.0 / 1.43 mm。`--tolerance` 默认 0.05（有限正数）。`run_id` 匹配 `[A-Za-z0-9][A-Za-z0-9_.-]{0,47}` 且拼接 `_L<i>` 后缀后不超过 48 字符；结果的 `levels_requested` 记录实际档数。
- **行为**：对每档尺寸在 `<run-root>/<case_id>/<run-id>/level_cases/level_<i>.yaml` 写出 level case——复制原 case，把 `mesh` 改为 `{decision: explicit, global_size_mm: <该档>}`，并继承原 convergence `mesh` 的 `growth_rate/capture_curvature/curvature_normal_angle_deg/element_order/refinements`（`refinements` 的 `size_mm` 按 `size_i / element_size_mm` 缩放；不继承 `quality_gates`），相对 `model.file` 改写为绝对路径；逐档调用 `pipeline.run_case`（`run_id` 加 `_L<i>` 后缀，运行产物在 `<run-root>/<case_id>/<run-id>_L<i>/`）。所有成功档共有的**有限数值指标**（`metrics` 中 int/float 且有限、非 bool；排除 `mesh_` 前缀的网格统计/质量指标，如 `mesh_nodes`、`mesh_elements`、`mesh_*_quality`——它们随网格加密必然变化，不是解的稳定性判据）用于比较：相邻档相对变化 `|b-a| / max(|a|,|b|,1e-300)`；**最细相邻两档**（最后两个成功档）的最大相对变化 ≤ tolerance 才判 `converged=true`，否则 `false`；成功档不足两档或缺少可比指标时 `converged=null`（无法判定），且若此时 `status` 仍为 `succeeded` 则改为 `failed` 并写明确 `error`（CLI 退出码 1）。任一档失败（`status != succeeded` 或运行异常）即停止后续档，整体 `status=failed` 并记录 `error`。
- **GCI 后处理（v1.1.0，P0-7）**：结果 JSON 始终新增 `decision_mode`（`legacy` 默认 / `gci`）、`legacy_converged`、`gci`（`config`/`levels_used`/`by_metric`/`summary`）、`gci_converged`、`gci_grade`、`observed_order_p`、`gci_fine_pct`、`gci_mid_pct`、`asymptotic_ratio`、`monotonic`、`extrapolated_value`、`level_mesh_settings`。GCI 采用 Celik(2008)：优先用 `mesh_elements` 计算 `r_eff=(N_fine/N_mid)^(1/3)`，否则回退名义 `r`；先按 `rho=eps32/eps21` 分类（单调收敛/发散、振荡收敛/发散、退化），均匀 `r` 用闭式、非均匀/振荡用不动点迭代求 `p`；`Fs=1.25`（三档及以上）/`3.0`（两档），两档假定 `p_theory` 且最高 `warn`；近零用 `scale` 归一化并 warn，跨零强制 warn；`mesh_` 前缀指标只用于取单元数；stress 系默认诊断角色，主指标按 displacement/deformation/frequency/temperature/reaction/strain_energy/heat_flow 规则识别（无主指标则 `grade=unknown`）。`decision_mode=gci` 时 `converged=(grade=="pass")`（`grade=unknown` → `converged=null` 走既有 failed 逻辑）；默认 `legacy` 仍按旧判据，旧字段与旧测试语义不变。`--criterion gci` 启用；`--p-theory` 可显式指定理论阶。
- **产物**：`<run-root>/<case_id>/<run-id>/convergence_result.json`（含 `schema_version`、`status`、`case_id`、`run_id`、`run_dir`、`sizes_mm`、`tolerance`、`factor`、`levels_requested`、`runs`、`metric_names`、`comparisons`、`finest_pair`、`finest_pair_max_relative_change`、`converged`、上述 GCI 字段、`note`、`error`、`result_path`、`report_path`）与 `convergence_report.md`（档位汇总表、相邻档对比表、GCI/Richardson 表、结论与说明）。
- **退出码**：`0` 成功（`status: succeeded`）；`1` 失败（任一档失败/异常、或无法判定收敛 `converged: null` → `status: failed`）；`2` 拒绝（`mesh.decision` 不是 `convergence`、缺 `observed_inventory.json`、参数非法含 `--sizes` 非 2..5 档/非严格递减、case 契约错误、`run_id` 拼接后超长等，stdout 为 `{"status": "rejected", "error": ...}`）。
- **双收敛口径（v1.2.x D-11/E7）**：结果始终同时写出 `decision_mode`（默认 `legacy`）、`legacy_converged`（最细相邻两档最大相对变化 ≤ tolerance）与 `gci`/`gci_converged`/`gci_grade`（GCI 独立判定）；默认 `--criterion legacy` 时 `converged` 取 legacy 口径，`--criterion gci` 时 `converged=(gci_grade=="pass")`（`grade=unknown` → `converged=null` → `failed`）。两套口径字段分开记录，不得互相替代或混写。
- **study 登记与安全复用（v1.2.x C5）**：`--study DIR` 时 run_root 使用 `<study>/runs`，结果写回后调用 `study.register_convergence(...)`：`study.json["convergence_studies"]` 追加研究级索引（run_id/status/converged/sizes_mm/tolerance/decision_mode/result_path/时间），每个成功或失败 level 以 `kind="mesh-convergence-level"` 写入 `runs[]`（带 `convergence_run_id`/`level`/`size_mm`/`fingerprint`/`reused`/`reused_from`），`study_status` 对 level run 使用同一组基线哈希校验，不会因 level_case 路径不同误报 stale。`--reuse-from PREV --allow-reuse` 显式开启复用（默认关闭；只给 `--reuse-from` 不给 `--allow-reuse` 退出码 2）：按 canonical JSON SHA-256 指纹（规范化 level case + model/inventory 哈希 + route/workflow + tool/ANSYS 标识 + 网格设置含 method/quality 设置）匹配历史 level，并逐项校验 `pipeline_result.status=succeeded`、manifest 证据哈希校验通过、全部必交文件存在、无 `FAILED`；任何一项不满足则不重用并记录 `reuse.reason`，重新运行该档且结果写 `reused=false`。重用档位记录 `reused=true`、`reused_from`、`source_run_id`，不重复启动求解。
- **峰值位置表（v1.2.x A2）**：报告增 `## Peak locations (static equivalent stress, nodal)`：优先从各 level 静力 RST（`results.json` 的 `static_solver_files_directory` 或 `proj/proj_files/dp0/*/MECH/file.rst`）用 `locate_top_peak_nodes`（只读、nodal 平均）读取每档峰值 value/node/coord；RST 缺失或解析失败时回退 `pipeline_result.metrics` 的静力应力最大值并标 `pipeline_metrics:*`；逐档给出 `distance_to_previous`（与上一档 coord 的欧氏距离，单位随 unit_system，StandardNMM 为 mm）与 `distance_to_previous_level`。单 run 可直接用 `cae-auto locate-stress-peak <run_dir>` 离线定位峰值、匹配 inventory 圆柱面并输出建议 `refinements`（例如 DZ097 R1.7 孔面 `[1197,1199,1200,1201,1206,1207,1208,1209]`，基准 `2πR/12≈0.89 mm`，三档建议 0.89/0.60/0.42 mm）。
- **定位与口径**：收敛研究只对比网格变化下指标是否稳定，**不构成物理模型、边界条件或工程验收结论**；结果 JSON 的 `note` 字段同样声明这一点。

## 11. 版本与维护

- 开工基线为子仓库 v0.3.0（几何前处理优化能力），本能力升 minor 到 **v0.5.0**；CHANGELOG 记录 Added/Fixed/Known limitations。**v0.9.1**：网格后端未改，新增 `case.mesh`（门 2）接入 `run-case`、`ansys/mesh_script.py` 统一 15 个求解模板网格段、`mesh-convergence` 收敛研究；`mesh-structural` / `mesh-thermal` 定位为预览/评估（不消费 `case.yaml`）。**v1.2.0**：批次 2——P1-1 方法控制（method/methods + 回读）、P1-2/G7 自动建议/规则选面（auto_refine/face_selectors，默认只出建议）、P1-3/G2 balanced 门禁 + L4 质量单调性、P1-4/G6 优化/自适应 opt-in 开关、P1-5 重试决策纯函数、P1-6 两路质量采集对齐。**v1.1.0**：批次 1——P0-1…P0-8（refinements 预检与 face_ids>0、case.mesh 控制回读、`_apply_mesh_extras` fail-closed、`quality_profile`、默认配置补键、convergence level case 继承/缩放、GCI/Richardson 纯函数与结果字段、尺寸 v2 纯函数与 `size_strategy: auto_v2`）、G1 质量云图、G4 `case_mesh_block.yaml` 导出、C2 清理；默认行为保持（新增能力 opt-in / 只增字段）。
- 修改先在子仓库 `G:\AI\01_projects\agent-tooling\MAVIS\ANSYS-SKILL` 完成并验证；父仓库 `G:\AI\01_projects\agent-tooling\MAVIS` 的子模块指针/README/总表按流程同步（接入后全量回归）。
