# 第二波 2× Swarm 集成台账（2026-12-17）

两套并行 swarm 共 10 条实现/调研轨道 + 2 名独立复核者，所有真实 ANSYS 启动经共享 `SolverLease` 串行。

## A 波（契约解析与多物理原型）

| 轨道 | 状态 | 关键真实证据 |
|---|---|---|
| G 重力/压力/多力契约解析 | PASS | `planning/static_loads_resolver.py` + `cases/_benchmarks/cantilever_loads_case`；真实求解支反力 `Y=-99.674753 N, Z=+10.000003 N`，模 `100.175129 N`，与期望偏差约 `1e-8–1e-7`；40/40 |
| H 多材料契约解析 | PASS | `planning/multimaterial_resolver.py`；真实两段杆最大变形 `1.899148044e-5 m` vs 一维串联解析 `1.904761905e-5 m`，偏差 `-0.2947%`；支反力 `1000 N` 平衡；两体材料独立持久化；74/74 |
| I 稳态热契约解析 | PASS | `planning/thermal_resolver.py`；真实体发热 10W：`82.392105°C` vs 解析 `82.392103°C`，28/28；加对流工况：`71.647987°C` vs 一维肋片 `71.629686°C`，29/29 |
| J 随机振动契约解析 | PASS（边界如实记录） | `planning/modal_random_resolver.py` + `modal_random.py` 材料参数化；真实 Y 向 PSD：6 阶模态，1×/4× 1σ 位移 `4.781731e-6→9.563462e-6 m`，应力 `1.886568625→3.77313725 MPa`，均 2×；阻尼固定默认 1%、6 阶截断、仅 X/Y/Z 正轴，非空 `damping_ratio` 显式拒绝 |
| K 螺栓/连接原型 | PASS（API 原型） | `ansys/mechanical_bolts.py`；真实两杆间隙夹具：direct 梁等效 `7.491407016e-6 m`、remote_deformable `7.523987334e-6 m`，对解析约 `7.5367765e-6 m` 偏 `-0.602%/-0.170%`；native Bolt Pretension 1000N 两端反力约 ∓1000N（仅固定-固定预紧单步，不是工程预紧验证） |

首轮复核额外发现并已修复：

- G/H/I/J 对非空 `requested_metrics` 原会静默忽略；现 all 显式拒绝。
- G/J 对 E/ν/ρ 以外的可选材料属性原会忽略；现显式拒绝。I 对显式 E/ν/ρ/强度不用于纯热，但已逐项写入 assumptions；热物性覆盖仍在 I 中明确拒绝（P 提供独立实现）。
- `planning/__init__.py` 已统一导出 G–J 公共解析器、结果类型和异常。

## B 波（工程基础设施与耦合/谱/热物性/后处理）

| 轨道 | 状态 | 关键证据 |
|---|---|---|
| M Run Manifest | PASS（离线基础设施） | `src/cae_auto/run_manifest.py`；版本化 schema、阶段前向状态机、输入/证据 SHA-256、原子写；32 项单测。未接共享 runner，当前为运行后登记；`succeeded` 不替代物理验收 |
| N 稳态热→静力顺序耦合 | PASS（严格修正后） | `ansys/thermal_structural.py`；真实 Workbench 链接把 9233 节点温度传至 Static；端面平均 UX `6.885257159e-5 m`，vs αQL²/(2kA) `6.887052342e-5 m`，误差 `-0.02607%`；支反力近零；`r02`、新 `r03` 严格 60/60，`r01` 缺字段降为 59/60 |
| O Response Spectrum（SRS） | PASS（原型，验证边界有限） | `ansys/modal_shock.py`；真实 Workbench Modal→Response Spectrum，CModal 6 阶，Y 向常值 SRS 1g 20–20000 Hz、CQC、2% 阻尼：位移 max `1.295830145e-7 m`、EquivalentStressRS max `137421.0343`（活动 SI 单位 Pa）；65/65 离线核验；未做独立 SRS 解析/阻尼谱形敏感性，结果仅作原型 |
| P 材料热物性覆盖 | PASS | `ansys/material_thermal_props.py`；真实修改默认材料 k 60.5→121、cp 434→900 并重开回读；相同热流下 ΔT `114.78421→57.392105 K`，比值精确 `0.5`；稳态只验证 k 影响，未验证 cp 的瞬态效应 |
| Q RST 独立读取 | PASS（离线） | `post/rst_reader.py`；`ansys-mapdl-reader` 读取真实 RST 与现存结果交叉核对；位移最大差 `≤2.1e-8` 相对，节点平均等效应力 max `≤5.4e-16`；发现 Mechanical Minimum 不是 RST 角点最小值、单元未平均应力高 5–8%，不得混用场定义；只读文件需可写副本、勿显式关闭私有句柄 |

复核修复：N 的核验驱动器原先对缺失 `TransferTemperaturesDuringSolve` 默认 `"True"`，会让缺字段的 r01 误判全过。已删除默认值；r01 严格重评 59/60 exit4，r02 60/60，另全新真实运行 r03 60/60 exit0（数值与 r02 一致）。报告已更新。

## 当前整合状态与未完成项

- `cae_auto.ansys.__init__` 已统一导出 B/C/D/E/K/N/O/P/Q 主要公共配置、生成器、读取/验证函数；`cae_auto.planning.__init__` 已导出 G–J。
- 离线单测最终：**698 passed, 2 warnings in 2.01s**（warn 来自 PyVista 弃用提示）。
- 现有能力仍为**多个独立受控原型/契约解析器**，尚未合并为按 DAG 自动分派的一键 `run_case(case.yaml)`；`run_manifest` 尚未嵌入共享 runner；螺栓位置→孔面自动解析未完成；热+结构联合加载、随机/冲击多物理与用户完整模型验证尚未完成。
- 下一步：实现统一 planner/DAG + 运行清单 + 结果汇总 CLI；在用户真实模型上做 inventory、显式规则、各分析阶段验收与敏感性。
