# ANSYS-SKILL 三份审查报告合并核对与修复记录（2026-12-19，v0.7.1）

## 0. 摘要

- **输入报告**（位于 `G:\OPENCODE\ansys-skill-audit-2026-12-19\`）：
  - 报1：`deepseek-v4.1-flash-1214-free-opencode_ansys-skill-audit-2026-12-19.md`
  - 报2：`muse-ember-1.1-free-opencode_BUG_AUDIT_2026-12-19.md`
  - 报3：`SubQ-Savant-1.4-Free_opencode_ANSYS-SKILL_逻辑问题审查报告.md`
- **流程**：先只读合并去重 + 逐条源码核对（未改任何功能文件）；经用户确认修复范围与许可证（MIT，任何人可用）后，按模块并行修复并回归。
- **合并结果**：81 条可执行核对项（高 15 / 中 23 / 低 20 / 几何子技能 14 / 旧脚本 9）；核对阶段确认 79 条属实或部分属实，2 条低危仅转述未独立复核；另 7 条误报/设计如此不采纳；报2 S1–S33 为待真机确认（不计入缺陷）。
- **修复结果**：高 15 项全部修复；中 23 项中 20 项修复、1 项部分修复、2 项暂缓（待真机语义验证）；低危与子技能/旧脚本项绝大多数已修，少量低危/设计保留项见下文明细。
- **验证（离线，2026-12-19）**：
  - 主仓：`.\.venv\Scripts\python.exe -X utf8 -m pytest tests\unit -q` → **2969 passed, 7 warnings**（原基线 2749 passed）。
  - 几何子技能：`subskills\sim-geom-opt\.venv\Scripts\python.exe -m pytest subskills\sim-geom-opt\tests -q` → **83 passed**（原 61 passed）。
  - 模板：`templates/` 下 5 个新增 CaseSpec 模板均通过 `load_case_file(..., check_model_exists=False)` 契约解析；全部模板/配置 YAML 均通过 `yaml.safe_load`。
  - **未执行真实 ANSYS/Workbench 求解**：本轮所有验证为离线单测、模板渲染/编译断言与已有真机夹具数据回归。需要真机复跑的条目（M-16、PSD Direction、报2 S 区）明确保留为待验证，不宣称已真机通过。

> 状态标记：✅ 已修复 ｜ 🟡 部分修复/缓解 ｜ ⏸ 暂缓（待真机/需决策） ｜ ❌ 不采纳（误报/设计保留）

---

## 1. 高严重度（H-01 … H-15，全部 ✅）

| 编号 | 问题 | 来源 | 状态 | 修复摘要 |
|---|---|---|---|---|
| H-01 | 未消费顶层输入被静默忽略（classify + 7 resolver） | 报1 H1/M4；报2 H1；报3 1 | ✅ | 新增 `planning/scope_guard.py::unsupported_top_level_fields`；`pipeline.classify_case` 用已消费字段集做差集（bolts/requested_metrics 前置统一拒绝）；static、static_loads、modal_random、modal_shock、thermal、multimaterial、coupled 7 个 resolver 全部改用统一守卫；新增组合矩阵测试 |
| H-02 | plan_workflow/preview 只查块存在性；SRS 在对 plan 过严；preview 写死 2.0mm | 报3 中；报2 S29；报1 M4 | ✅ | `workflow.py` 增加字段级 scope：transient method=msup+damping、history≤end_time、thermal 单源/ambient/convection、热链 k+cp 成对、SRS 正轴+正谱值、harmonic pressure phase=0、fatigue 拒绝 history/exposure 等振动专属字段；SRS 允许 grade-only 材料（对齐 resolver）；`preview_case(..., element_size_mm=2.0)` 可传参、CLI `plan --element-size-mm`；**plan 有 blockers 仍返回 0 的既有约定未改** |
| H-03 | Transient `method` 默认 direct，resolver 只接受 msup | 报1 H2；报2 M13；报3 中 | ✅ | `models.py` 默认改 `msup`、docstring 更新；`method="direct"` 仍接受输入并由 resolver 给出明确拒绝；测试改为断言默认 msup |
| H-04 | 5 处 setup 求解后不验 Solved | 报2 H2 | ✅ | `mechanical_static`、`mechanical_static_loads`、`materials_import`、`mechanical_bolts`、`mechanical_thermal` 模板在 `Solve(True)` 后校验 analysis/Solution/结果对象 Solved 与指标非空，失败抛错走 FAIL |
| H-05 | 7 处 readback 无门禁（空结果/未求解也 OK），pipeline 只信 readback_status | 报2 H3；报3 2 | ✅ | `static_readback`、`mechanical_thermal`、`material_thermal_props`、`materials_import`、`modal_random`、`prestressed_modal_random`、`modal_shock`、`mechanical_bolts`、`thermal_structural` 回读增加 Solved/结果计数/非空门禁与 error；`static_readback` 补 `solution_state`；`_validate_readback` 校验所有实际输出的 analysis/solution 状态均为 Solved |
| H-06 | `static_prestressed_modal` 无专用 readback | 报2 H4 | ✅ | 采用替代方案：加强共用 `prestressed_modal_random.py` readback，强制 static+modal 精确存在且 Solved、结果非空，RV 仅在存在时要求 Solved/非空；pipeline 调用点无需改动 |
| H-07 | 热-结构 readback 按 kind 拍平，探针覆盖全局结果 | 报2 H5 | ✅ | `thermal_structural.py` 全局结果只写 `*_result_*`，探针写 `*_probe_result_*`/`*_probeN_result_*`；全局缺失/未 Solved/指标空即 FAIL；多个同类分析不再静默取首个 |
| H-08 | 拓扑百分比静默取整、迭代失败仅 WARN、readback 不比对、异常被吞 | 报1 H3；报2 M2；报3 中 | ✅ | `topology_static.py`：float 拒绝时仅允许无损整数回退并回读比对；max_iterations/DefineBy/ObjectiveType/PercentageToRetain 回读不符即 FAIL；`EvaluateAllResults` 异常必入错；readback 读取 setup `results.json` 核对请求值；smoothing/export_stl 保持声明的 WARN-only |
| H-09 | 多档网格 study 忽略 transport_ok | 报2 H6；报3 11 | ✅ | `mechanical_study.py` 的 generated/overall_status/manifest/outcome/退出码纳入 transport_ok，outcome 增加 transport_ok；rc=1/failed_marker/timed_out/done=False 均不会 succeeded；补测试 |
| H-10 | inventory `model_sha256` 运行后才计算（TOCTOU） | 报2 H7；报3 5 | ✅ | `pipeline.run_inventory_for_case`：启动前源哈希 → 运行后校验 `run_dir/input` 分阶段副本哈希与源结束哈希，不一致抛 RuntimeError 不写输出；绑定写实际分阶段副本哈希；既有测试 mock 已模拟分阶段拷贝 |
| H-11 | SolverLease 损坏锁死锁；release 异常掩盖原异常；陈旧锁竞态 | 报2 H8；报3 12 | ✅ | `ansys/runtime.py` 增加 `corrupt_stale_s`（默认 600s）回收陈旧损坏锁、`_unlink_if_unchanged` 缩小 read→unlink 窗口、release 容错不掩盖原异常；`scripts/core/solver_lock.py` 重写为 O_EXCL 原子创建/owner token/超龄回收/归属校验/统一 TimeoutError |
| H-12 | MAPDL 冒烟选空集且不验非零位移 → 假通过 | 报2 H9；报3 10 | ✅ | `scripts/mapdl/smoke_mapdl.py`：加载面改 X=100、固定面改 X=0；选择数>0 校验；umax 有限且 >0 否则非 0 退出 |
| H-13 | static resolver 不校验 element_size/label、未 validate、不查面归属；suppressed 活动体未拒绝 | 报2 H10/M1；报1 L1；报3 中 | ✅ | `static_resolver`：归属检查、`override.validate()`、`setup.validate()`、标签统一消毒截断至 64；新增 `assert_active_bodies_not_suppressed` 并在 static/static_loads/multimaterial/modal_random/modal_shock/thermal/coupled/harmonic/transient 等 resolver 调用 |
| H-14 | RST 公共 API 忽略 component_order，静默算错 von Mises | 报2 M9；报3 8 | ✅ | `post/rst_reader.py`：校验标签合法/无重复/六分量齐全，按 component_order 重排为 canonical 后计算（nodal 与 element 两路径一致），缺分量抛 `RstFieldError`，返回实际归一化顺序 |
| H-15 | harmonic readback 无条件要求两种结果 Solved，而 setup 允许单输出 | 报3 4 | ✅ | readback 读取 `results.json` 的 `requested_outputs`（`"total_deformation | equivalent_stress"`）仅校验已请求输出；pipeline 摘要按 requested_outputs 条件读取（缺字段旧结果保留双输出兼容） |

---

## 2. 中严重度（M-01 … M-23）

| 编号 | 问题 | 来源 | 状态 | 修复摘要 / 说明 |
|---|---|---|---|---|
| M-01 | manifest 证据缺 harmonic/transient 日志；fatigue/topology 无日志拷贝 | 报1 M1 | ✅ | `pipeline.py` 证据清单补 `solve_out_harmonic.txt`、`solve_out_transient.txt`、`solve_out_fatigue.txt`、`solve_out_topology.txt`（拓扑另含 `solve_out_static.txt` 已在清单）；`fatigue_static`/`topology_static` 增加 copy_solver_log |
| M-02 | 状态/完成度门禁弱（缺 *_state、setup_complete、状态键命名不一） | 报1 M2；报3 2；报2 H3 | ✅ | 所有 setup 结果补 `setup_complete="1"`/`readback_status`（含防守/热/疲劳/拓扑）；readback 补标准状态字段；`_validate_route_evidence` 对所有路由要求 `setup_complete=="1"`；`_validate_readback` 校验所有实际输出的状态键 Solved；random_vibration 摘要纳入已有 `final_*_state` 字段 |
| M-03 | 疲劳 S-N readback 取首个含表材料，不核对活动材料 | 报1 M3 | ✅ | `fatigue_static.py` 按未抑制活动体唯一材料名限定取 S-N 表；缺失/不唯一/无表即 FAIL |
| M-04 | CLI 异常穿透；timeout/element_size 数值校验缺失 | 报2 M4/M5；报3 中 | ✅ | `cli.py`/`pipeline.py`：run_case 校验 timeout 为正整数（拒 bool）、element_size 有限正数；CLI 捕获 TimeoutError/RuntimeError/OSError 输出结构化 failed JSON 退 1，ValueError/FileNotFound 等拒绝退 2 |
| M-05 | manifest 验签失败不影响 status/退出码 | 报2 M6；报3 7 | ✅ | `pipeline.run_case` 验签失败→status=failed、error 附原因、metrics={}；`meshing` 三条 runner（单档结构/单档热/多档）同样降级为 failed、清空 metrics、写 failed outcome，CLI 退 1 |
| M-06 | 相对 `--run-root` 导致路径重复拼接 | 报3 6 | ✅ | `run_case` 与 `run_inventory_for_case` 的 run_dir 均 `resolve()` 为绝对路径；补 chdir + `run_root="runs"` 测试 |
| M-07 | 快照冻结晚于解析/准备 | 报2 M7；报3 中 | ✅ | `run_case` 解析前读取 case 字节，inventory 以冻结字节 json.loads；解析后与准备后、求解启动前两次 `_ensure_source_unchanged` 不符即拒绝；manifest/快照用冻结字节 |
| M-08 | `--output` 可覆盖源文件/已有文件且非原子写；pipeline JSON 非原子；几何输出覆盖/空文件 | 报2 M8/M10d/S30；报3 9/10 | ✅ | `run_inventory_for_case` 用 samefile+resolve 拒绝指向模型/case/目录/已有非 JSON；inventory 输出与 pipeline_resolution/result 全部原子写；subskill inspect 同路径拒绝+原子写；`geometry_optimization` 拒绝覆盖已有输出、校验非空 |
| M-09 | 网格 CLI 把运行后 ManifestValidationError 当输入拒绝（退 2） | 报3 中 | ✅ | `meshing/cli.py`：ManifestValidationError/SolverBusyError/TimeoutError/OSError → failed JSON 退 1；ValueError/FileNotFound/FileExists → rejected 退 2；三个 runner 捕获 finalize_manifest 的 ManifestValidationError 写 failed outcome 后返回 |
| M-10 | 运行目录先于求解租约创建，失败占用 run_id | 报3 中 | 🟡 | 三条 runner 捕获租约/启动失败并回滚本次新建的脚手架目录（`discard_partial_run_dir` 仅删无证据临时目录）；**根治点 `ansys/workbench_batch.py` 的 mkdir 仍在租约前**（未移动，避免改动高风险批次顺序），保留建议：后续把 mkdir 移到 SolverLease 成功之后 |
| M-11 | 网格质量指标计算失败被吞；normalize 不检查 error；多档可能沿用旧指标 | 报3 中 | ✅ | `quality.normalize_mechanical_metrics` 遇 error 全部置 None（fail-closed）；单档/多档 runner 检测 compute_metrics_warning 或每指标 error → 清空 metrics、该档 failed、写入 audit/outcome/报告；旧缓存沿用未离线证实，保持 fail-closed 不依赖该行为 |
| M-12 | 两处 YAML loader 未处理 merge key | 报2 低；报3 中 | ✅ | `contract/loader.py` 与 `meshing/common/yaml_io.py` 先校验显式键唯一，再 `flatten_mapping` 展开 `<<`，支持多源合并/显式覆盖；显式重复键与锚点内重复仍拒绝；补测试 |
| M-13 | harmonic Amplitude 设置失败仅记录、回读不核对 | 报3 中；报2 低 | ✅ | `harmonic_response.py`：设置/立即回读失败即抛错；求解后 read_result_metrics 与 readback 均核对 Amplitude 为真，否则 FAIL |
| M-14 | 结果对象“存了不用”，回读按类型取首个同类对象 | 报3 中 | ✅ | `modal_random`、`prestressed_modal_random`、`modal_shock`、`harmonic_response` 回读使用 DATA 保存对象并校验类型，不再按类型名取 Solution 下首个 |
| M-15 | 多点温度相关材料表只写/只读第 0 点 | 报3 9 | ✅ | `thermal_static_chain.py` 写入前用 `GetAsDouble(1)` 探测多数据点，>1 点直接明确抛错拒绝（不静默只改首点）；readback 增加 `material_k_single_point`/`material_cp_single_point` 校验（与 `material_thermal_props.py` 一致） |
| M-16 | 体积只记录不比对；材料单位不做语义校验 | 报3 中 | ⏸ | 待真机验证，未改：`body.Volume` 与显式 `body_volume_m3`、EDA 变量 `Unit` 的实际字符串/单位制换算无法离线确定，按“不猜 API 误伤正常求解”暂缓；后续在真机探针确认后补比对 |
| M-17 | 用 `hasattr(AddHeatFlow)` 判热分析无效 | 报3 中 | ✅ | `mechanical_thermal.py` 改用 `PhysicsType=="thermal"`（空时回退 `LocalizedAnalysisType` 含 thermal） |
| M-18 | journal 仅凭结果文件存在即写 DONE；仅超时分支 kill 子进程 | 报2 H3 注；报3 中；报2 低 | ✅ | `workbench_batch.py`：写 DONE 前解析 `results_after_update.json`，要求 `readback_status=="OK"` 且无 error/analysis_error/materials_error，否则抛错写 FAILED；无 readback 脚本路径不校验；`Popen` 后 try/finally 确保异常/超时路径 taskkill+kill+wait |
| M-19 | modal_shock RS 加速度载荷状态非 FullyDefined 仅警告 | 报2 M3 | ✅ | 记录 `rs_load_state_error` 并抛异常 FAIL |
| M-20 | thermal_chain_resolver 交叉校验自比较；fixed_ids 未用 | 报3 中 | ✅ | 删除未使用参数 `fixed_ids`；文档与注释改为“不变量守卫（同源输入），不是独立验证”；比较保留为一致性断言 |
| M-21 | transient 回读模态过滤大小写错误 | 报3 3 | ✅ | 统一 `.lower()=="modal"` 并校验模态恰好 1 个 |
| M-22 | transient history 与 end_time 无一致性校验；harmonic 允许零宽扫频 | 报2 M13 | 🟡 | transient：contract 与 resolver 增加“history 末点 ≤ end_time_s”；**harmonic 零宽扫频保留不视为缺陷**：既有 `test_contract_allows_single_frequency` 明确固定单频合法，报告未提供 ANSYS 拒绝真机证据，保守不改（见第 5 节） |
| M-23 | 几何优化桥接对子进程 JSON 无校验 | 报2 M12 | ✅ | `geometry_optimization.py` 严格校验 warnings(list[str])/counts(dict[str,int])/removed_feature_count(非负 int)/mode(合法且与请求一致)，失败抛 `GeometryOptimizationError` → CLI rejected；输出非空/已有输出拒绝/同路径拒绝 |

---

## 3. 低严重度 / 文档与清理项（L-01 … L-20）

| 编号 | 问题 | 状态 | 说明 |
|---|---|---|---|
| L-01 | `SUPPORTED_ROUTES` 仅 2 条；workflow docstring 旧 | ✅ | `SUPPORTED_ROUTES = tuple(_SUPPORTED_CHAINS.values())`（9 条）；docstring/`UnsupportedWorkflow` 文案更新 |
| L-02 | 预应力 RV 假设字面矛盾 | ✅ | `prestressed_modal_random_resolver.py` 过滤单组 RV 的“静力载荷被显式拒绝”句，改写为链式明确表述（单组 RV 不叠加，链中 Static 段显式给出） |
| L-03 | inventory 空 bodies 仍写 OK；read_inventory 不验非空 | ✅ | `inventory.py` 空 bodies 抛错；`read_inventory` 校验非空与 `body_count==len(bodies)` |
| L-04 | mechanical_thermal 探针建失败被吞、缺 probe_* 仍 OK | ✅ | `mechanical_thermal.py` 探针创建失败直接使 setup FAIL；探针结果要求 Solved/非空 |
| L-05 | 螺栓 JSON 编码非法；结果文件名不一致 | 🟡 | JSON 改用 `json.dumps(..., allow_nan=False)`，编码失败写 FAIL+error；结果文件名 `bolts_results.json` 未改（bolts 路由当前被 pipeline 阻塞，避免破坏潜伏调用约定） |
| L-06 | 散 Low：频率表空行 continue；material_thermal_props untouched guard；thermal_structural 同类分析取首个 | 🟡 | `modal_random.py` 空行在已有数据后 `break`；`thermal_structural.py` 多个同类分析/重复前缀明确 FAIL；`material_thermal_props` untouched guard 未改（低危、未独立复核） |
| L-07 | 契约级小洞（PressureLoad 无正约束、HeatSource 允许负、PSD/SRS 点允许 0、不可达校验） | ❌ | 不可达的 BoltSpec/CaseSpec 死校验已删除；Pressure/HeatSource/PSD/SRS 契约约束收紧会改变契约层拒绝类型并影响既有测试（下游 resolver 已拒绝非正/零输入），按低危设计保留 |
| L-08 | 死代码/防御小坑：coupled 恒假守卫；static_resolver 畸形 inventory 抛裸 AttributeError；selector 前缀不强制 | 🟡 | 已删除 `coupled_thermal_resolver.py` 恒假“绝热面推导失败”分支；static_resolver 畸形 inventory 异常类型与 selector 前缀校验未改（低危，主路径均拒绝） |
| L-09 | label/一致性低危：modal_random 标签未消毒；audits 未去重；docstring 过度声称 | ✅ | 链式 resolver 已去重 audits、docstring 改为准确描述；**注**：各 resolver 的 `_material_label` 由主代理最后统一消毒（见文末 changelog） |
| L-10 | 拓扑未真机验证 objective/mass fraction 契约接受但仅 assumptions | 🟡 | 保留现有声明（`_TOPOLOGY_ASSUMPTIONS` 已写明仅 minimize_compliance+volume 真机验证；smoothing/STL WARN-only）；未新增 plan 警告/拒绝 |
| L-11 | setup 结果也写 readback_status="OK" 语义混淆 | ❌ | 统一约定：setup `results.json` 的 `readback_status` 只表示 setup 完成，最终验收只读 `results_after_update.json` 的 `readback_status` + 状态键 + pipeline 门禁；不改变既有字段兼容性 |
| L-12 | 网格低危：--all-levels 忽略 --level；sizing 不校验；defaults fluid 连带校验；monotonic 非严格；report 缺 UseAdaptiveSizing/共用标志 | ✅ | 全部修复并补测试（`--level` 默认 None、显式冲突拒绝；`_finite_positive` 校验；按域 accessor；严格递增；报告两行拆分标志） |
| L-13 | 测试硬编码 G:\ 外部路径 | 🟡 | `tests/unit/mesh/test_mesh_study_backend.py` 的 ipy.exe 改为环境发现+回退+skipif；`tests/integration` 手动脚本与其它单测的 G:\ 绝对路径未全面改造（不影响本机运行） |
| L-14 | 文档/模板过期；缺 v0.7.0 模板/benchmark/报告 | ✅ | SKILL/README/USER_INPUT_GUIDE/WORKFLOW_CHAINS/MESHING/ANSYS_AUTO_SIMULATION_PLAN 同步 v0.7.0；新增 5 个合法 CaseSpec 模板，更新全域模板；benchmark 夹具与专项报告仍只在外部 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work`/`G:\测试文件`，未复制/编造入库（见 §7 行为与遗留） |
| L-15 | pyproject 依赖声明与 requirements 不一致；缺 LICENSE | ✅ | pyproject extras 对齐 requirements（ansys/fluent/test/dev）；新增根 `LICENSE`（MIT，`Copyright (c) 2026 ANSYS-SKILL contributors`）与 SPDX `license="MIT"`；用户已确认 everyone can use |
| L-16 | configs 旧阶段字段体系/icepak 单位注释误读 | ✅ | 仅加“旧阶段 A/B 模板，非 run_case/CaseSpec 输入”头部注释；mapdl_steady_thermal 注释改为“体积发热率 W/m³；芯片总功耗 W 须除以体积”；字段值不动 |
| L-17 | cases 生成/基准脚本：rectangular 覆盖/无校验；two_bar 不验体积/半成品；keyopt2 诊断；readback close 误报 | ✅ | rectangular 默认拒绝覆盖+回读体积/包围盒；two_bar 校验 4000/6000 体积+原子替换；run_benchmark keyopt2 诊断修正；mechanical_readback 已有 close 属误报不改 |
| L-18 | scripts 低危：logging_setup/units/geo_check/probe_env lic | ✅ | 全部修复并纳入 `tests/unit/test_audit_scripts.py`（37 passed） |
| L-19 | 报2 测试 T1–T4 | 🟡 | T1（`test_dynamics_workflows.py` 传 dict 触发 Pydantic warning）已改为合法 `HarmonicResponseSpec` 实例；T2–T4（子技能测试注释/夹具健壮性）低危未改 |
| L-20 | 其他报告低危未复核项 | ❌ | 未逐条改；其中 `prestressed_modal_random_resolver.to_dict() 丢审计字段` 经核对不成立（已含 audits/assumptions/workflow/setup） |

---

## 4. 子表：`subskills/sim-geom-opt`（G-01 … G-14，全部 ✅）

来源：报2 M10a–n。修复文件：`optimizer.py`、`features.py`、`config.py`、`cli.py`、`geometry.py`；回归测试：子技能 `tests/test_audit_regressions.py` + 既有测试，最终 **83 passed**。

| 编号 | 子项 | 状态 | 修复摘要 |
|---|---|---|---|
| G-01 | M10a 基线体积未校验有限/正值 | ✅ | `unify`/基线体积先校验有限 >0 再算 change_pct，避免零除与负百分比绕过 |
| G-02 | M10b OCC/后处理异常不隔离，CLI 只捕 ValueError/OSError | ✅ | 逐组捕获 OCC Standard_Failure/异常记 skipped；CLI 捕获几何异常输出结构化 rejected JSON 退 2 |
| G-03 | M10c `extract_solids` 不去重 | ✅ | 使用 IndexedMap 去重，与 shape_counts 一致 |
| G-04 | M10d inspect `--output` 可覆盖输入 | ✅ | 同路径/硬链接拒绝 + 临时文件原子替换 |
| G-05 | M10e 保护区只看面质心 | ✅ | 面质心落入扩展保护区 或 保护区中心落在面扩展 BBox 内均判受保护；保守修复同时保持既有装配测试（竖长圆角不整条误冻结） |
| G-06 | M10f 写后校验失败不清理坏输出 | ✅ | 先写临时文件并重读校验通过后 `os.replace`；失败清理临时文件 |
| G-07 | M10g 输出后缀末尾才检查 | ✅ | `optimize_file` 入口即校验 `.step/.stp` |
| G-08 | M10h 迭代上限后残余不报告 | ✅ | 未处理 pending 记入 skipped/警告，不无条件 succeeded |
| G-09 | M10i 部分圆柱仅凭半径归类 fillet | ✅ | 增加最小角跨/轴向长度门槛（并核对既有测试） |
| G-10 | M10j 整圈阈值 0.22 rad 过松 | ✅ | 阈值按采样步长收紧；半圆柱合并等既有测试保持通过 |
| G-11 | M10k `protected_regions:false`/`protected_solids:{}` 被 `or []` 吞 | ✅ | 先类型检查再取值，拒绝假值配置被静默清空 |
| G-12 | M10l healing 删未归类平面且少计 auxiliary | ✅ | 报告计入 auxiliary 面数/面积；healing 门槛保守化并与 `test_thermal_optimizer` 既有期望对齐 |
| G-13 | M10m 逐组回退包围盒漂移 | ✅ | 回退路径使用原始全局 baseline+accepted 基线约束，允许多 boss 合法收缩但不累计漂移；修掉首轮引入的过度保护回归 |
| G-14 | M10n OCC stdout 污染读入/抑制 finally 不恢复 fd | ✅ | 读入/优化/导出全程抑制；finally 先恢复 fd 且不依赖 flush 成功；CLI JSON 输出不受污染 |

---

## 5. 子表：`scripts/` 与旧入口（P-01 … P-09，全部 ✅）

| 编号 | 子项 | 状态 | 修复摘要 |
|---|---|---|---|
| P-01 | `scripts/core/solver_lock.py` 竞态/空锁/无归属校验 | ✅ | O_EXCL 原子建锁+owner token；损坏/超龄回收；release 仅删自己的锁并容错；超时读锁统一 TimeoutError |
| P-02 | `probe_env.py` 忽略 ANSYS252_DIR/恒退出 0/FlexLM 字段错位/许可发现 | ✅ | 尊重 `ANSYS252_DIR`；失败项汇总后非 0；FEATURE 字段改 parts[3]/[4]/[5]；候选路径枚举 |
| P-03 | `config_loader.py` 相对路径/geometry 类型 | ✅ | 相对 step 路径按配置目录解析；geometry 非 dict 明确 ValueError |
| P-04 | `geo_check.py` 包围盒口径/退出码文档/负容差/with_suffix | ✅ | 只统计 VERTEX_POINT 关联坐标；退出码文档与实现一致；容差 finite≥0；输出文件名 base+后缀避免覆盖 |
| P-05 | `logging_setup.py` 不 close/秒级时间戳/stage 未消毒 | ✅ | removeHandler 前 close；时间戳毫秒/pid；stage/name 白名单消毒 |
| P-06 | `units.py` 接受 bool/数字字符串/nan/inf | ✅ | 拒绝 bool/非数值 str，校验输入/结果有限 |
| P-07 | `probe_aedt.py` 无锁/release 不在 finally/误报 | ✅ | 加 SolverLock；release_desktop 放 finally；checkout 与 release 错误分开归因 |
| P-08 | `smoke_mapdl.py` 硬编码路径/拿锁前删 file.lock | ✅ | MAPDL 路径从环境发现+覆盖回退；清理 file.lock 放到拿锁之后或安全路径 |
| P-09 | `smoke_mech.py` 哨兵子串判定 | ✅ | 改为精确 token 匹配（保留版本格式），避免回显/异常文本误过 |

---

## 6. 不采纳 / 误报 / 设计保留（❌）

| 编号 | 报告结论 | 依据 |
|---|---|---|
| F-01 | 报2 H8：`runtime.py` release 不校验归属、会删别人锁 | 源码 `runtime.py` 已校验 `payload.token==self.token` 才 unlink，既有 `test_runtime.py` 已覆盖；仅 `scripts/core/solver_lock.py` 有问题（已修 P-01） |
| F-02 | 报2 低：`require_mesh_nonempty=false` 空网格 passed=True | 有意关闭门禁，`test_mesh_common.py:2385-2396` 固定；各 runner 的 generated 仍要求 nodes/elements>0，空网格不可能 succeeded |
| F-03 | 报2：`node_budget` 超限不影响成功状态 | 设计为 advisory，`docs/MESHING.md` 标为节点预算提醒，只写 assumptions/报告 |
| F-04 | 报3：模板 bolts 示例同时给 bonded_equivalent 与 preload_N（违约） | 原模板这些行全部是 `#` 注释，实际 `bolts: []`；本次仅拆清注释，不构成违约修复 |
| F-05 | 报2 低：cantilever_static / loads 的 mechanical_readback.py 写完不 close | 两文件已有 `fh.close()`，不成立 |
| F-06 | 报3 低：`prestressed_modal_random_resolver.to_dict()` 丢审计字段 | 当前输出含 active_body_ids/audits/assumptions/workflow/setup，不成立 |
| F-07 | 报3 自否的 4 项（topology eval→str；预应力链链接/支撑顺序；modal_shock 链接属性；harmonic 回读 Field 字符串当数值） | 同意否定，不列入缺陷 |
| F-08 | 报2 M13：harmonic 零宽扫频放行（建议 end_Hz > start_Hz） | 保留单频合同：现有 `tests/unit/test_harmonic_response.py::test_contract_allows_single_frequency` 明确断言单频合法；报告未提供 ANSYS 真机拒绝证据，避免破坏已有单频用法。标待真机确认，不采纳为已确认缺陷 |
| F-09 | 报2 S29：`plan` 有 blockers 恒返回 0 | 仓内没有 plan 退出码契约/测试（仅 MESHING 文档定义 mesh 退出码）；本次新增 `--element-size-mm` 透传但**未改 plan 退出码**，避免脚本化调用方行为突变 |
| F-10 | 报3 低：契约层 PressureLoad/HeatSource/谱值零负约束、psd/srs 0 允许 | 下游 resolver 已明确拒绝（static_loads/thermal/coupled/modal_random/modal_shock），低危不改以免改变契约层错误类型/既有测试 |
| F-11 | 报1 L4：工作区 `.venv/.pytest_cache/logs` 残留 | 不属于功能缺陷；仍在 `.gitignore` 范围（未提交） |

### 暂缓 / 待真机确认（⏸，不计入已修复）

- **M-16**：`body.Volume` 回读值与 `body_volume_m3` 比对、EDA 材料变量单位语义校验——待真机确认实际单位字符串与 Quantity 换算后补。
- **PSD Direction 写入顺序**（报3 中，`modal_random.py` / `prestressed_modal_random.py` 先设 Direction 再写 LoadData/BoundaryCondition）——需真机确认 v252 是否清除 Direction；未改。
- **报2 S1–S33 其余疑似区**（EarthGravity 非 -Z、PSD/RS 单位候选、拓扑 eval/AddSmoothing 二次评估、fatigue 枚举加载、AssignedBodies int 串、journal rsplit 取系统、分量只验长度、Field 赋值方式、SetDoubleData 单位索引、pid 复用、CTE 回读必填、大小写单位 MN/mN、网格 body 顺序映射、RST 私有键、圆柱 UV 采样越界、STEP TransferRoots、保护面启发式、face_id 漂移、STEP 单位未读、shape_surface_area 双算接触面、基准 setup 复用残留结果、Interface_Static 并发、geo_check 头部正则、_plane_normal 类型不查、report 阶次标志、manifest evidence 相对路径信任、RuntimeConfig 直接传 0/负 face_id 等）：其中 S29/S30 已核实并入 H-02/M-08/M-23，其余保持“待真机/未复核”，不宣称已修。

---

## 7. 关键行为变化（对用户正常使用的影响）

1. **严格拒绝未消费输入**：例如 `static_loads + fatigue`、`thermal + topology` 等以前会“成功跑一个并忽略另一个”，现在 `plan`/`run-case` 均显式拒绝并提示；受支持写法请按 `docs/WORKFLOW_CHAINS.md` 的 9 条 workflow 或单组块。
2. **transient_structural**：`method` 默认改为 `msup`；省略 `damping_ratio` 会被契约校验拒绝；显式 `method: direct` 仍被 resolver 明确拒绝；`excitation.history` 末点时间不得超过 `end_time_s`。
3. **谐响应单输出**：readback/pipeline 只要求已请求的 `total_deformation`/`equivalent_stress` 输出；单频响应仍被允许。
4. **inventory**：`--output` 不允许指向模型/case/目录/非 JSON 已有文件；运行前后会校验源模型与分阶段副本 SHA-256，运行期间改动模型会报错并要求重跑；输出 JSON 改为原子写。
5. **几何优化桥接**：`geometry_optimization` 成功判定要求输出非空，且**拒绝覆盖已存在输出**（如工作流需要重复写同一目标，请先删除旧目标或改用新文件名——行为比之前更严格）；子进程 bad JSON 现在明确 rejected。
6. **子技能几何优化**：保护区判定改为保守相交/质心规则；整圈/圆角阈值收紧；healing 报告计入 auxiliary；迭代上限残余会记录；输出先临时文件校验再替换；inspect 拒绝覆盖输入。既有 83 项子技能测试全部通过，真机几何夹具回归有待实际 CAD 复跑。
7. **拓扑优化**：API 无法精确应用百分比/max_iterations 或回读不一致现在直接失败（以前可能四舍五入后 succeeded）；smoothing/export_stl 仍保持 WARN-only。
8. **网格**：多档 study 的 transport 失败不再 succeeded；manifest 验签失败会降级 failed；质量指标计算失败该档 fail-closed；`--all-levels` 与显式 `--level` 同时给出将被拒绝；报告补 UseAdaptiveSizing 行并拆分阶次标志。
9. **journal**：readback `readback_status != OK` 或含 error 时写 `FAILED` 而非 `DONE`。
10. **许可**：新增 MIT LICENSE，任何人可使用/复制/修改/分发/商用，须保留版权与许可声明。

---

## 8. 验证命令与结果（实际执行）

```powershell
# 主仓全量离线单测（最终）
.\.venv\Scripts\python.exe -X utf8 -m pytest tests\unit -q
# 结果：2969 passed, 7 warnings in ~31 s

# 几何子技能
subskills\sim-geom-opt\.venv\Scripts\python.exe -m pytest subskills\sim-geom-opt\tests -q
# 结果：83 passed

# 模板契约校验（5 个新增模板）
$env:PYTHONPATH="$PWD\src"
.\.venv\Scripts\python.exe -X utf8 -c "from cae_auto.contract import load_case_file; names=['harmonic_response_template.yaml','transient_structural_template.yaml','static_fatigue_template.yaml','static_topology_optimization_template.yaml','thermal_static_chain_template.yaml']; [load_case_file('templates/'+n, check_model_exists=False) for n in names]; print('contract ok:', len(names))"
# 结果：contract ok: 5

# YAML 语法校验（templates + configs）
.\.venv\Scripts\python.exe -X utf8 -c "import glob, yaml; fs=glob.glob('templates/*.yaml')+glob.glob('configs/*.yaml'); [yaml.safe_load(open(p, encoding='utf-8')) for p in fs]; print('yaml ok:', len(fs))"
# 结果：yaml ok: 14
```

专项测试统计（部分）：
- `tests/unit/test_audit_ansys_gate.py` + 16 个既有 ANSYS 适配/合同/流水线验证文件：**701 passed**
- `tests/unit/mesh` + `test_rst_reader.py` + `test_runtime.py` + `test_audit_mesh_post.py`：**1802 passed**
- `tests/unit/test_audit_scripts.py`：**37 passed**
- `tests/unit/test_audit_planning_contract.py`：**21 passed**
- `tests/unit/test_audit_pipeline_routing.py` / `runtime` / `geometry` + 既有 pipeline/manifest/geometry 测试：**156 passed**

未验证（需真机）：
- 所有 `src/cae_auto/ansys/*.py` 渲染脚本的 IronPython/Mechanical 运行时语义（对象状态名、`Amplitude` 属性回传、拓扑回读属性名、`GetAsDouble(1)` 多数据点探测、PhysicsType 字符串、workbench journal JSON 解析等）未在 ANSYS v252 上实跑；离线测试验证的是模板语法/关键门控片段/渲染与既有契约。
- 子技能 OCC 真机 CAD 回归（离线夹具通过，未对用户真实 STEP 复跑）。
- 建议首次真机验证顺序：`plan` 预检 → 小夹具 static/RV → 新链 harmonic/transient → thermal chain/fatigue/topology → mesh；若遇到与真机 API 相关的误报（如某个状态属性字符串不同），按错误信息调整 Python 渲染模板中的判定。

---

## 9. 遗留（不阻塞本版，已如实列出）

1. M-16 体积/单位语义比对、PSD Direction 写入顺序：待真机。
2. M-10：`workbench_batch.py` 的 `run_dir.mkdir` 仍在租约前，靠 runner 回滚兜底。
3. 报2 S1–S33 未逐条真机/夹具复核（S29/S30 已并入）。
4. benchmark 新夹具与专项报告仍在外部 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work`、`G:\测试文件`，未入库；未编造数据。
5. `tests/integration` 手动脚本 G:\ 绝对路径未全面参数化。
6. 低危未改：`material_thermal_props` untouched guard、`mechanical_bolts` 结果文件名、static_resolver inventory 畸形 AttributeError/selector 前缀校验、契约层低危输入前瞻约束等（均不影响主路径拒绝面）。
