# ANSYS-SKILL 交接文件（v0.14.0，2026-12-22）

## 1. 基本信息

- **技能仓库**：`G:\AI\01_projects\agent-tooling\MAVIS\ANSYS-SKILL`
- **Git 远端**：`https://github.com/wsh1005266193-png/ANSYS-SKILL.git`（分支 `main`；父仓库 `MAVIS` 以子模块 `ANSYS-SKILL` 引用）
- **本机 ANSYS**：2025 R2（v252），`AWP_ROOT252=G:\Program Files\ANSYS Inc\v252`
- **当前版本**：`0.14.0`（`VERSION` / `pyproject.toml` / `src/cae_auto/__init__.py`）；几何子技能 `subskills/sim-geom-opt` 为 `0.1.3`
- **原任务来源**：用户提供 DZ098 电源外壳（腔体 `腔体dz098.stp` + 盖板 `盖板dz098.stp`），要求装配建模、腔体 5052-H34 / 盖板 6061-T651、螺栓连接、腔体底面外底固定、向下全局重力、随机振动，并跑完整流程
- **用户硬要求**：中文沟通/注释（英文仅代码、命令、报错原文）；所有模型/测试过程文件放在 `G:\AI\` 下；门 1 几何前处理必须逐子零件询问 A/B/C/D；门 2 网格方案必须询问；边界条件面 ID 由用户手动确认；力学项目单位制同步为 **mm, kg, N, s（ANSYS StandardNMM）**

## 2. 本轮完成的版本演进（v0.10.0 → v0.14.0）

| 版本 | 主要能力 |
|---|---|
| v0.10.0 | 门 1 装配模式：`assembly.yaml` + `gate1_decisions.yaml`（每件 skip/conservative/fine/custom），逐件独立优化 → compound 装配（不融合）→ 真机盘点 → 体积/面数/顶点指纹把 `body` 绑定回 `role` → 骨架 case 预填 `body:<role>` selection_rules；`sim-geom-opt` 新增 `assemble` 子命令；单模型 `start-case` 兼容保留 |
| v0.11.0 | 统一材质层：`config/material_library.yaml`（5052-H34 / 6061-T651，含 aliases、source 与 k/cp/屈服/抗拉）+ `src/cae_auto/materials.py`；case 的 `materials[].properties` 可省略，按 `grade` 查库；显式 properties 优先且保持未应用字段拒绝；各 resolver 接入 grade-only |
| v0.12.0 | 多材料静态 + 重力/多力/压力 + 简化梁螺栓：`static_multimaterial` 扩展 `gravity/forces/pressures/bolts`，模板 `materials_import.py` 补载荷与螺栓段；`pipeline` 新增 `_resolve_multimaterial_for_case` / `_resolve_static_route_for_case`；`bolts_resolver.propose_bolt_hole_pairs` + CLI `bolt-candidates`；另包含并发完成的 **Workbench Engineering Data 集成**（`src/cae_auto/engineering_data.py`、`materials/engineering_data/ANSYS-SKILL-Materials.xml`、CLI `material-library list|sync|add`） |
| v0.13.0 | `static_structural → modal → random_vibration` 链支持多材料（MatML 逐 body 赋材）、多活动体、简化梁螺栓与材质库 grade；`workflow.py` 仅对该链开放 bolts 与多材料；`prestressed_modal_random_resolver.py` 多材料分支；`ansys/prestressed_modal_random.py` 模板新增 `configure_multi_materials`、`configure_bolts`、三分析共享 Model 材料/螺栓；修复 v252 Random Vibration `Solution.AddEquivalentStress()` 返回 None：优先 `AddEquivalentStressPSD()`（`prestressed_modal_random.py` 与 `modal_random.py`） |
| v0.14.0 | 单位制显式同步：`workbench_batch.render_unit_sync_script()` 在发送 setup 前把 `ExtAPI.DataModel.Project.UnitSystem` 设为 `UserUnitSystemType.StandardNMM`（mm, kg, N, s, mV, mA），回读写 `unit_system.txt`，失败 fail-closed；`modal_shock.py` / `thermal_structural.py`（`thermal_static_chain` 复用）journal 同步；`pipeline.py` 把 `unit_sync.py` / `unit_system.txt` 纳入证据清单，`pipeline_resolution.json["unit_system"]` 与 assumptions 记录单位制 |

## 3. 关键文件与模块

- `src/cae_auto/assembly_input.py`（新）：`assembly.yaml` / `gate1_decisions.yaml` 严格契约与路径解析
- `src/cae_auto/materials.py`（新）+ `config/material_library.yaml`（新）：材质牌号库加载/校验/别名解析；支持 `CAE_AUTO_MATERIAL_LIBRARY` 覆盖库路径
- `src/cae_auto/engineering_data.py`（新）+ `materials/engineering_data/ANSYS-SKILL-Materials.xml`：Engineering Data MatML 生成与 Workbench 用户库注册（本机已注册）
- `src/cae_auto/case_start.py`：`start_case`（单模型）与 `start_case_assembly`（逐件优化 → 装配 → 盘点 → role 绑定）
- `src/cae_auto/geometry_optimization.py`：子进程桥接 `optimize` / `inspect` / `assemble`
- `src/cae_auto/planning/bolts_resolver.py`：简化梁螺栓解析（自动找孔/手工 face id/默认 304 不锈钢）+ `propose_bolt_hole_pairs`
- `src/cae_auto/planning/multimaterial_resolver.py`：多材料静态（≥2 材料、gravity/多 force/pressure），每 body 冲突拒绝
- `src/cae_auto/planning/prestressed_modal_random_resolver.py`：多材料 + 多体 + 螺栓的三分析链 resolver
- `src/cae_auto/planning/workflow.py`：链白名单与范围校验（bolts/多材料仅对 `static_prestressed_modal_random_vibration` 开放，其它链保持单材料无螺栓）
- `src/cae_auto/pipeline.py`：统一路由、`plan`/`run-case`/`study` 登记、`unit_system` 证据；`run-case --study` 将运行放入 `<study>/runs/<case_id>/<run_id>/`
- `src/cae_auto/ansys/`：
  - `workbench_batch.py`：共享 Workbench 批处理、许可锁、`unit_sync.py` 注入
  - `materials_import.py`：多材料 MatML + 载荷 + 螺栓静态模板
  - `prestressed_modal_random.py`：三分析链模板（多材料/螺栓/PSD/AddEquivalentStressPSD）
  - `modal_random.py`：独立 Modal→RV 模板（同步 AddEquivalentStressPSD 修复）
  - `modal_shock.py` / `thermal_structural.py` / `thermal_static_chain.py`：链式 journal（已接 unit_sync）
  - 其它模板（static/thermal/harmonic/transient/fatigue/topology 等）由并发变更接入 Engineering Data `_prefer_engineering_data_material`
- `subskills/sim-geom-opt/`：v0.1.3，含 `assemble` CLI 与 `tests/test_assemble.py`；独立 venv `.venv\Scripts\python.exe`

## 4. 标准命令与流程（v0.14.0）

环境：`$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"; $py=".venv\Scripts\python.exe"`

```powershell
# 门 1 装配模式：先建 input/assembly.yaml + input/gate1_decisions.yaml（逐件询问用户）
& $py -X utf8 -m cae_auto.cli start-case --assembly input\assembly.yaml --decisions input\gate1_decisions.yaml --study-id study --study-root G:\AI\04_tests\<case_dir> --timeout-s 600

# 从盘点发现螺栓孔对候选（只建议，不自动写 case）
& $py -X utf8 -m cae_auto.cli bolt-candidates <study>\02_inventory\observed_inventory.json --reference-body 0 --mobile-body 1

# 材质库管理（v0.12.0 并发新增）
& $py -X utf8 -m cae_auto.cli material-library list
& $py -X utf8 -m cae_auto.cli material-library sync
& $py -X utf8 -m cae_auto.cli material-library add --grade <G> --e <Pa> --nu <ν> --rho <kg/m3> [--k --cp --yield --uts --aliases a,b --source "..."]

# 离线预检（mesh.decision=ask 时退出码 3）
& $py -X utf8 -m cae_auto.cli plan <study>\03_case\case.yaml --study <study>

# 真机求解（在 study 下登记 run 与 mesh_gate）
& $py -X utf8 -m cae_auto.cli run-case <study>\03_case\case.yaml --run-id r01 --study <study> --timeout-s 1200 --setup-timeout-s 900

# 产物过期检查（补全 case 后因无刷新哈希命令会报 stale/case_changed，属已知口径）
& $py -X utf8 -m cae_auto.cli study-status <study>
```

门 1 决策：每件 `choice ∈ {skip, conservative, fine, custom}`（A/B/C/D）；`custom` 由 Agent 将用户原话翻成 SIM-GEOM-OPT YAML 回显确认并把原话记入 `request`。门 2：`case.mesh.decision = ask|default|explicit|convergence`。
螺栓用 `bolts[]`：`position_mm`、`axis`、`diameter_mm`、`connection: beam`、`reference_body: body:cavity`、`mobile_body: body:cover`。

## 5. 本轮真机验证证据（2026-12-22）

### 5.1 材质库静态验证

- 目录：`G:\AI\04_tests\material_library_bolt_20261222\`
- case 只写 `materials[].grade: 6061-T651`（无 properties），bolt_cover_case 4×梁螺栓：`run-case r01` succeeded（64.25 s），`max_total_deformation_m=1.713145e-5`、`max_equivalent_stress_Pa=32.1214 MPa`、`reaction_total_N=1000.0`；与显式 AL-6061 基准 `1.7110e-5 m` 差 +0.12%，与 E 68.9 vs 69 GPa 的 0.15% 差一致

### 5.2 P0-2 多材料静态 + 20 颗螺栓

- 目录：`G:\AI\04_tests\dz098_multimaterial_bolts_static_20261222\`
- 模型：`study_v010\01_geometry\final.step`（门 1 装配模式双实体）；材料仅 grade 5052-H34 / 6061-T651；20×M2.5 梁螺栓；固定面 462；−Z 1 g；路由 `static_multimaterial`
- `run-case r01` succeeded（120.81 s）：`max_total_deformation_m=1.045134e-6`、`max_equivalent_stress_Pa=113009.97`、`reaction_total_N=6.994856`、`material_mode=imported_engineering_data_matml_per_body`、`bolt_contact_suppression.suppressed_count=1`、`bolt_count=20`、`readback_status=OK`

### 5.3 P0-3 预应力 RV 链（dz098 原工况）

- 目录：`G:\AI\04_tests\dz098_prestressed_rv_20261222\`
- 路由：`static_structural → modal → random_vibration`；双材料 grade、20×M2.5 螺栓、−Z 1 g、Z 向 16 点随机 PSD、固定面 462
- `run-case --run-id r02` succeeded（438.5 s，`manifest_verified=true`）：三分析 Solved，`readback_status=OK`；静态指标 `1.0451340411792899e-6 m / 113009.97093055122 Pa / 6.994855732515599 N`；模态频率 `[635.0747939623, 1079.407907559, 1384.5541481, 1748.559333701, 1802.608226629, 1958.356183498] Hz`；RV `random_1sigma_directional_deformation_m=2.5251234546885826e-5`、`random_1sigma_equivalent_stress_Pa=2545033.1375`、`scaled_4x_directional_deformation_m=5.050246909377165e-5`、`scaled_4x_equivalent_stress_Pa=5090066.275`
- 首次 r01 在读数阶段失败：v252 `Solution.AddEquivalentStress()` 返回 None（旧 chain05 脚本可复现），改用 `AddEquivalentStressPSD()` 后 r02 通过

### 5.4 全流程（从两个原始 STEP）

- 目录：`G:\AI\04_tests\dz098_full_pipeline_20261222\`
- 输入：`input\assembly.yaml`（cavity+cover）、`input\gate1_decisions.yaml`（两件均 `conservative/structural`，用户选择）
- 门 1：腔体 199→131 faces（移除 22）、盖板 67→44 faces（移除 23）、`final.step` 2 solids（SHA `f52df48d9db6a6b35ab362d85fbfab18049463728762e1627560c8bd0601ea92`）；`body_roles={"0":"cavity","1":"cover"}`；`bolt-candidates` 20 对同轴孔、建议直径 2.5 mm
- 用户确认边界：固定 face **462**（腔体外底面，z=-9.6，面积 24422.35 mm²）、20×M2.5 梁螺栓、材质库 grade、−Z 1 g、Z 向 16 点 PSD（seed 20261221）；门 2 用户选 **A 原生默认**（`mesh.decision: default`）
- `study\runs\dz098_full_pipeline\r01\`：`run-case r01` succeeded（464.78 s，`manifest_verified=true`）；指标同 §5.3；`study.json` runs 记录 `r01 succeeded`，`mesh_gate={"decision":"default"}`
- `study-status` 报 `stale/case_changed`（因 case 后补全无刷新哈希命令；runs 登记仍成功）
- 重新只读打开 `r01\proj\proj.wbpj` 探针（`work\reopen_probe\probe_mech.json`、`work\reopen_probe2`）：
  - 分析：`Random Vibration`(Spectrum, Solved)、`Static Structural`(Static, Solved)、`Modal`(Modal, Solved)
  - `Static Structural` 子对象含 `EarthGravity:Standard Earth Gravity`、`FixedSupport:Fixed Support`、`Analysis Settings`、`Solution`（gravity 1、fixed 1）
  - `Connections` 含 `Bolt_B01`…`Bolt_B20`（Beam，Radius `1.25 [mm]`，Material `BOLT_304_STAINLESS`，Suppressed False）
  - 两体：body0 `5052-H34`、body1 `6061-T651`，未抑制
  - 项目 `UnitSystem=StandardNMM`（mm, kg, N, s, mV, mA），重开后 `mesh.ElementSize="2 [mm]"`

### 5.5 单位制同步验证（v0.14.0）

- 目录：`G:\AI\04_tests\unit_sync_test_20261222\`（bolt_cover_case 静态+4 螺栓）
- `unit_system.txt`: `requested=StandardNMM | before=StandardNMM | after=StandardNMM`
- `results.json`: `mesh_element_size_readback="2 [mm]"`、`max_total_deformation="0.0171099499843027 [mm]"`、`max_equivalent_stress="32.1170689821281 [MPa]"`、`reaction_total="1000.0000000385809 [N]"`
- pipeline 指标换算 SI：`max_total_deformation_m=1.71099499843027e-5`、`max_equivalent_stress_Pa=32117068.982128102`、`reaction_total_N=1000.0000000385809`，succeeded

## 6. 测试基线

- 主仓库离线单测（最近一次全量）：**3204 passed, 0 failed**（含新增 `test_case_start_assembly.py` 12、`test_materials.py` 15、`test_p02_multimaterial_bolts.py` 4、`test_p03_multimaterial_chain.py` 4、`test_unit_system_sync.py` 3、`test_engineering_data.py` 与并发工程数据测试等）
- 几何子技能：`subskills\sim-geom-opt\venv` 下最近一次 **86 passed**（含 `test_assemble.py` 3 条）

## 7. 已知限制与注意事项（交接重点）

1. **多材料/多体/螺栓范围**：当前仅 `static_multimaterial` 与 `static_prestressed_modal_random_vibration` 链支持多材料与简化梁螺栓；独立 `random_vibration`、`static→modal`、`modal→RV`、`modal→SRS` 等其它链仍单材料、不含螺栓（会显式拒绝）；螺栓不支持 `preload_N` 预紧、螺纹接触/摩擦滑移、非线性。
2. **多材料动态链之外**：`workflow.py` 中多材料仅对 `static_prestressed_modal_random_vibration` 放行；`thermal_structural_one_way`（单向热-结构耦合）仍未接材料属性覆盖，命中材质库的 grade 会显式拒绝避免静默回退。
3. **单位制**：所有 Mechanical 批处理现在强制同步 `StandardNMM`（mm,kg,N,s）并写 `unit_system.txt`；结果 JSON 原始字符串是项目单位（如 `[mm]/[MPa]/[N]`），`pipeline_result.json` 的 metrics 按单位感知换算为 SI（m/Pa/N）。若以后需要把 metric 也直接输出 mm/MPa，需改指标呈现/解析约定。
4. **`study-status` stale/case_changed**：`start-case` 写出骨架 case 后，人工补全 case.yaml 不刷新 `study.json` 的 `case.sha256`，也没有 refresh 命令；因此 `study-status` 会报 stale（runs 仍可登记 succeed）。重建 study 或手工更新哈希可消除；这是设计上的已知口径。
5. **门 2**：全流程测试用 `mesh.decision: default`（原生默认 2.0 mm）；正式分析可按门 2 改 `explicit`（global_size_mm / refinements / quality_gates）或 `convergence`。
6. **项目可见性**：Workbench Project Schematic 显示多个 `SYS/SYS 1/SYS 2` 链接系统，需双击进入 Model；Mechanical 树内才有 `Static Structural` / `Modal` / `Random Vibration` 三分析与 `Connections` 下的 20 根梁、Static Structural 下的 `Standard Earth Gravity`。若只看到单 Static Structural/4 螺栓/无重力，通常打开了旧基准 `bolt_cover_case` 或旧工程。
7. **Engineering Data 本机注册**：`ANSYS-SKILL-Materials` 已在本机 Workbench Engineering Data Sources 注册并启用；换机/重装后需重新在 Engineering Data Sources 导入 `materials\engineering_data\ANSYS-SKILL-Materials.xml` 并启用；材质库内容改动后用 `material-library sync` 重建 XML。
8. **临时探测脚本**：`G:\AI\04_tests\dz098_full_pipeline_20261222\work\` 含本轮诊断探针（probe_saved_project.py / probe_all_systems.py / probe_units.py 等），仅作证据，不属于生产代码。
9. **未实现的下一步**：
   - `random_vibration` 独立路由 / 其它动态链的多材料+多体+螺栓扩展；
   - 螺栓预紧/接触非线性高保真模型与标定；
   - FR4/PCB 等正交各向异性材料 schema 与 MatML 支持（当前 `StructuralProperties` 仅各向同性 E/ν/ρ + 可选 k/cp/强度）；
   - `plan` 诊断：`mesh.decision=ask` 与 scope blocker 的退出码/信息分层；
   - `study.json` 哈希刷新命令；
   - 多项目/多实例同名构件、重复几何指纹的 role 消歧。

## 8. 复用/复算示例（dz098 全流程）

```powershell
$repo = "G:\AI\01_projects\agent-tooling\MAVIS\ANSYS-SKILL"
$case = "G:\AI\04_tests\dz098_full_pipeline_20261222\study"
$env:PYTHONUTF8 = "1"; $env:PYTHONPATH = "$repo\src"; $py = "$repo\.venv\Scripts\python.exe"
& $py -X utf8 -m cae_auto.cli plan "$case\03_case\case.yaml" --study $case
& $py -X utf8 -m cae_auto.cli run-case "$case\03_case\case.yaml" --run-id r02 --study $case --timeout-s 1200 --setup-timeout-s 900
& $py -X utf8 -m cae_auto.cli study-status $case
```

（重新跑会生成新的 run 目录并登记到 `study.json`；如需新 study 请换 `study-id`/`study-root`。）
