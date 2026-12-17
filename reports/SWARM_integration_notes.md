# Swarm 轮次汇总与独立复核处置（2026-12-17）

## 已完成并验证的轨道

| 轨道 | 状态 | 真实证据 |
|---|---|---|
| A 矩形悬臂解析基准 | 数值 PASS；报告经复核更正后可信 | 三档网格 2.0/1.5/1.0 mm 真求解：总变形 `9.245228e-6 / 9.247489e-6 / 9.249538e-6 m`，相对 EB `+0.647% / +0.672% / +0.694%`，相对 Timoshenko `-0.471% / -0.446% / -0.424%`；支反力 10N 平衡；回读 Done |
| B 静力载荷扩展原型 | 通过（新增未接 resolver） | `mechanical_static_loads.py`；5 组真实求解：重力钢/铝支反力=质量·g 到约 `1e-7`，双集中力 100N 平衡，压力 20000Pa×500mm²=10N 平衡，组合加载平衡 |
| C Modal→Random Vibration | 通过（新增未接 resolver） | `modal_random.py`；r02 真求解 6 阶频率，1×/4× PSD 的 1σ 变形 `4.826405e-6→9.652809e-6 m`、应力 `5.385→10.771 MPa`，正好 2× 线性缩放，状态 Solved |
| D 稳态热 | 通过（新增未接 resolver） | `mechanical_thermal.py`；面热流 10W → 热端 139.784°C vs 解析 139.784°C；体发热 10W → 82.392°C vs 解析 82.392°C；对流工况通过。热端温度与一维解析一致到约 1e-8 相对量级（对流约 1e-4） |
| E 多材料导入 | 通过（新增未接 resolver） | `materials_import.py`；MatML 导入两材料分别赋值，r01 变形与单材料覆盖一致；r02 串联两段杆 `1.899148e-5 m` vs 一维解析 `1.904762e-5 m` 偏 `-0.2947%`，支反力 1000N 平衡；重开材料仍在 |

## 复核发现与修正

1. **A 轨积分方式误述（已修）**：求解器 `solve.out` 实际将 `SOLID186 KEYOPT(2)` 重置为 `0`，使用缩减积分；`ds.dat` 的 `KEYO,1,2,1` 只是输入回显。原报告误称全积分。已修正 `run_benchmark.py` 输出字段与报告，保留 `ds_dat_requested_keyopt2_full_integration=True` 与 `solver_reported_keyopt2=0` 两字段，重跑离线 `verify` 三档+探针均 exit 0。未验证全积分/hourglass 能量，结论仅适用于当前缩减积分设置，应力不纳入通过判据。
2. **A 轨探针平均值误称（已修）**：`(max+min)/2` 是结果极值中点，不是面积加权平均；字段改为 `midrange`、报告已注明。数值结论不变。
3. **E 轨名称大小写（已修）**：`body_materials` 校验按 casefold，但运行脚本原来用原字符串赋值；现已规范化成实际材料名，添加 pytest 回归。
4. **新模块导出**：`cae_auto.ansys.__init__` 已导出 B/C/D/E 的公共配置、生成器与解析函数；不改变已验证行为。
5. **热探针弹窗事故**：`thermal_probe02` 因 `Magnitude = Quantity("25 [C]")` 产生 ANSYS Expression Error 模态弹窗阻塞并持有求解锁；主代理只终止该探针进程树（已确认 PID/命令匹配）、移除其陈旧锁，后续探针改为 `Field.Output.DiscreteValues` 正常完成。该失败目录仅作证据，未计为成功结果。

## 当前验证快照

- 离线单测：`177 passed in 0.39s`（整合后重跑）。
- `G2_materials_import_selftest.py`：17/17，exit 0。
- 独立复核：A 数值真实但原报告有误述（已修）；B/C/D/E PASS。
- 无遗留 RunWB2/AnsysWBU/AnsysFW 求解进程；无租约持有。
- 尚未将 B/C/D/E 接入 `case.yaml` 的统一 planning/DAG 和端到端入口；目前它们是独立受控原型，不得宣称完整用户模型已能全自动求解。

## 下一步

1. 在 resolver/planner 中接载荷列表、重力、压力、多材料、热源、PSD/冲击。
2. 建统一 run manifest、默认假设注入、结果汇总与失败门禁。
3. 增加热-结构顺序耦合、模态阻尼参数化与独立 SDOF/PSD 解析基准。
4. 用真实用户模型做端到端验收；此前继续如实标为阶段性能力。
