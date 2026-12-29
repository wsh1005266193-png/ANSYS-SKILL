# G5 统一 `run_case` 调度与真实冒烟

## 入口

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
$py='G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe'

# 先生成真实几何盘点（若 case 目录无 observed_inventory.json）
& $py -X utf8 -m cae_auto.cli inventory <case.yaml> --run-id <fresh>
   [--output path] [--run-root G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases]

# 再运行单一受支持分析族并写 manifest/结果摘要
& $py -X utf8 -m cae_auto.cli run-case <case.yaml> --run-id <fresh>
   [--inventory observed_inventory.json] [--element-size-mm 2.0]
   [--allow-model-default-material] [--run-root ...]

# 离线 intake：不启动 ANSYS，列出分析族、缺失选择规则、阻塞原因
& $py -X utf8 -m cae_auto.cli plan <case.yaml>
```

每次 `run-case` 生成外部 ASCII 运行目录 `<run_root>/<case_id>/<run_id>/`：

- `pipeline_result.json`：统一摘要（状态、指标、假设、manifest 状态）；
- `run_manifest.json`：输入/证据 SHA-256、求解环境、阶段状态；本次所有成功运行 `manifest_verified=True`；
- `input/` 不可变 case/inventory/模型快照（由 runner 复制几何）；
- 原生 Workbench 工程、`journal_log.txt`、`mech_setup.py`、`mech_readback.py`、`results.json`、`results_after_update.json`、`DONE`、`FAILED`（如失败）；
- `pipeline_resolution.json`：解析审计、transport、readback。

## 当前路由范围

| `analysis` 路由 | 使用模块 | 成功冒烟目录（`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/pipeline_smoke/...`） | 实际返回 |
|---|---|---|---|
| `static_loads` | `planning/static_loads_resolver.py` + `mechanical_static_loads.py` | `cantilever_loads_case\u02` | 支反力模 `100.175129 N`，变形 `9.252064e-5 m`，应力 `95.6712 MPa`；`manifest_verified=true` |
| `static_multimaterial` | `planning/multimaterial_resolver.py` + `materials_import.py` | `two_bar_multimaterial\u01` | 变形 `1.899148e-5 m`，锚定 1000 N 支反力平衡，两材料分别持久化；`manifest_verified=true` |
| `steady_thermal` | `planning/thermal_resolver.py` + `mechanical_thermal.py` | `thermal_case_body\u01` | `Tmin=25°C / Tmax=82.392105°C`；默认材料 k=60.5 假设写入 assumptions；`manifest_verified=true` |
| `steady_thermal`（显式热物性） | `thermal_resolver.py` + `material_thermal_props.py` | `thermal_material_case\u01` | 显式 k=121/cp=900 写入并重开回读；10W 体发热 `Tmin=25°C / Tmax=53.696053°C`，对一维解析 `53.696051°C`；`manifest_verified=true` |
| `random_vibration` | `planning/modal_random_resolver.py` + `modal_random.py` | `cantilever_modal_rv_case\u01` | 1σ 位移 `4.781731e-6 m`、应力 `1.886569 MPa`；4× 缩放后方向变形/应力均 2 倍；默认 1% 阻尼/6 阶截断写入 assumptions；`manifest_verified=true` |
| `response_spectrum_srs` | `planning/modal_shock_resolver.py` + `modal_shock.py` | `cantilever_shock_srs_case\u01` | Y 向常值 SRS 1g、20–20000Hz、CQC、默认 2% 阻尼；位移 max `1.295830e-7 m`、EquivalentStressRS max `137421.034 Pa`，Modal/RS 均 Solved；`manifest_verified=true` |
| `thermal_structural_one_way` | `planning/coupled_thermal_resolver.py` + `thermal_structural.py` | `coupled_thermal_case\u01` | 面热流 10W、端面定温 25°C；热 `Tmax=139.784210°C`，结构方向位移 max `6.905411e-5 m`、等效应力 max `24.508779 MPa`，热/结构均 Solved；全局平均方向位移 `2.310206e-5 m`（非端面平均）；`manifest_verified=true` |

`inventory` 子命令也实测通过：矩形悬臂 STEP → `reports/pipeline_smoke_inventory.json`，1 体/6 面，exit 0，无遗留 ANSYS 进程。

## 明确拒绝

- 一次 `run_case` 只允许一个分析族：同时给 thermal+static、random+static、shock、bolts 等会显式 `UnsupportedPipelineCase`，不静默丢输入或拼成未验证组合。
- 多材料 static 只支持恰好一个 force + 一个 fixed（多材料 resolver 的验证范围）；重力/压力多材料组合未接。
- thermal 若只给牌号而不给 `thermal_conductivity_W_mK/specific_heat_J_kgK`，需显式 `--allow-model-default-material` 才使用导入默认材料；显式 k/cp 已接 `run_case`，实际写回默认材料并重开审计。
- SRS（仅 `shock.kind='srs'`、正轴、单活动体/默认材料）已接入统一 `run_case`。
- `coupling: thermal_structural_one_way` 已接入：仅单活动体、一个面总热流源、一个定温/固定面、无机械载荷/重力/对流、模型默认材料。
- time_history/PSD 冲击、机械载荷/重力参与热-结构耦合、多材料热/动态仍未接统一路由。
- 螺栓连接有独立梁等效原型，但 `bolts.position_mm → 孔面/半径` 映射未接。

## 验证快照

- 统一流水线真实冒烟 6 条路由 + 显式热物性案例全部 exit 0、manifest 校验通过、无遗留 RunWB2/AnsysWBU/AnsysFW 进程。
- 离线单测 **711 passed, 2 warnings in 2.18s**（warnings 为 PyVista 弃用提示）。
- `u01` static_loads 首次在 manifest 写完后的结果封装阶段因 `verification.ok` 属性误调用失败，未删旧证据；修复为 `bool(verification.ok)` 后以全新 `u02` 完整通过。此类旧失败不冒充成功。
- Round 9 新增离线 `plan`：`templates/user_case_full_template.yaml` 能通过严格契约解析；模板同时含 thermal/static/rv/SRS 时为 `one_shot_supported=false`，`plan` 列出缺失模型/盘点与热+静力耦合未入统一 DAG，绝不启动求解。全量离线测试 710 passed。

## 未达成（总体目标仍 active）

目前只完成“统一 CLI + 单族路由 + 清单/摘要”；完整用户需求还需要：
1. 真实用户 CAD 的盘点与几何/面选择人工确认；
2. 组合多物理 DAG（热→静力、静力→预应力模态→随机/冲击、螺栓台账、热源/对流默认假设）；
3. 多材料+载荷/热/振动耦合的一键编排；
4. 网格收敛/敏感性矩阵与工程验收准则；
5. 用真实模型完成最终结果报告。
