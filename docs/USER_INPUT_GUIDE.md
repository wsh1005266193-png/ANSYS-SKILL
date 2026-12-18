# 用户输入与统一流水线交接说明（Round 9）

## 当前可以一键运行的范围

`python -m cae_auto.cli run-case` 目前接受“单一分析族”输入，或 v0.6.0 的 `workflow` 单链：

| 输入组合 | 路由 | 依赖/边界 |
|---|---|---|
| 单材料 + force/gravity/pressure | `static_loads` | 单 fixed；无 thermal/bolt/PSD/shock |
| 多材料 + 单个 force + 单 fixed | `static_multimaterial` | MatML 导入；无 gravity/pressure |
| thermal 一个热源 + 单 fixed 温度端 | `steady_thermal` | 默认材料需 `--allow-model-default-material`，或显式 k/cp 覆盖 |
| random_vibration + 单材料 + 单 fixed | `random_vibration` | 正 X/Y/Z PSD；默认 1% 阻尼、6 阶；`damping_ratio` 非空拒绝 |
| shock.kind=srs + 单 fixed | `response_spectrum_srs` | 正 X/Y/Z、单活动体、默认材料；显式材料属性拒绝 |
| thermal（单面总热流）+ `coupling: thermal_structural_one_way` | `thermal_structural_one_way` | 单活动体、无机械载荷/重力/对流、默认材料需显式允许；输出热膨胀应力/位移 |
| `workflow: static_structural → modal → random_vibration`（另加 `loads/gravity` 与 `random_vibration`） | `static_prestressed_modal_random_vibration` | 单链、单材料显式 E/ν/ρ、单活动体、单 fixed；仅 force/pressure/gravity；固定约束只加在 Static；不接 bolts/thermal/shock(SRS/时程/PSD)/requested_metrics |

**不能自动一次运行**：带机械载荷/重力的热-静力组合、热+PSD、静力+PSD、随机+冲击、螺栓孔位映射等；`classify_case` 会显式拒绝，`plan` 会列出 blockers。无机械载荷的 `thermal_structural_one_way` 已可统一调度；更一般组合仍需 DAG。

**多任务块链（v0.6.0 引入，v0.6.1 校验加固）**：目前只接通一条线性链 `static_structural → modal → random_vibration`（`workflow` 字段声明；缺省假设：模态 6 阶、模板默认阻尼 1%、PSD 4×→1× 线性度标定、网格 2.0 mm 可经 CLI 改且 v0.6.1 起强制生效并回读）。详细语法、物理语义、扩展方式与“工况描述→输入拟定”规则见 `docs/WORKFLOW_CHAINS.md`，模板见 `templates/prestressed_modal_rv_case.yaml`；真实测试文件在 `G:\测试文件\prestressed_rv_case\`。

**v0.6.1 输入/结果校验**：

- `observed_inventory.json` 必须包含与当前模型文件一致的 `model_sha256`；缺失时 `plan`/`run-case` 默认拒绝，可显式加 `--allow-unverified-inventory`（计入 unverified 假设）；哈希不匹配始终拒绝并需重新 `inventory`。
- `run-case` 只有在 `readback_status=="OK"`、所有阶段/指标为 `Solved`、数值指标有限且（按单位换算后）非空时才返回 `succeeded`；否则返回 `failed` 并在 `error` 中说明。指标解析支持 mm/m、Pa/kPa/MPa、N/kN、C/K 等单位换算。
- 所有求解模板在 `GenerateMesh` 后会回读实际 `ElementSize` 与 `UseAdaptiveSizing=False`；不匹配/读取失败会让 setup 失败。`results.json` 的 `mesh_element_size_mm` 是实际回读值（请求值见 `mesh_element_size_requested_mm`）。
- `config/defaults.yaml` 是已实现默认值的参考表（不被 pipeline 加载）；实际默认值以结果 assumptions 为准。

## 建议用户交付的最小输入包

1. `CAD`：STEP（`.step/.stp`）或可在 Workbench 导入的格式，单位声明（通常 mm）。
2. 材料：每个体/体的物理名和目标牌号；若进入求解，当前静态至少需要 `E/Pa, ν, ρ`，稳态热需 `k` 或显式允许默认材料。
3. 坐标系：清楚说明重力方向、载荷方向、固定面、发热体/面和功率 W、PSD/SRS 数据。
4. 如果只有几何位置/面描述：先 `inventory` 导出 body/face ID，再通过 `selection_rules` 指定；当前生产脚本不按“底面/安装孔”猜面。
5. 验收：材料强度/许用值、变形/应力/温度限值、网格收敛/允许偏差；没有这些则只报告数值与假设，不签发合格结论。

## 建议工作流

```powershell
# 以下命令在 ANSYS-SKILL 仓库根目录执行
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
$py="$PWD\.venv\Scripts\python.exe"   # 若根 .venv 尚未创建，按根 README 的说明安装

& $py -X utf8 -m cae_auto.cli plan G:\<case>\case.yaml
& $py -X utf8 -m cae_auto.cli inventory G:\<case>\case.yaml --run-id inv01 --run-root G:\ansys_work\cae_auto\cases
# 用 inventory.json 的真实实体/面 ID 填写或修正 case.yaml 的 selection_rules
& $py -X utf8 -m cae_auto.cli run-case G:\<case>\case.yaml --run-id r01 --run-root G:\ansys_work\cae_auto\cases
```

模板：`templates/user_case_full_template.yaml`（含全部字段注释，不代表已支持全部组合）。

## 已核实的用户模型阻断

- 当前工程目录里没有用户提供的 `STEP`/CAD 和实际边界/材料/热源/谱数据；所有真实结果来自受控夹具/基准，不等于用户模型最终结果。
- 完整产品通常同时包含重力/静力+热+模态/PSD/冲击+螺钉，必须等统一多阶段 DAG 和真实模型数据后再执行，不应拆分后把孤立分析冒充耦合结果。
- 第三方整合 v252 的 Mechanical 当前可用，但许可/组件不稳定；以每次真实求解及 manifest 为证据。

## v0.7.0 新增单组与组合链输入

- 单组顶层字段：`harmonic_response`（method=msup；单个 force/pressure 激励；线性频率区间 + damping_ratio）、`transient_structural`（method=msup、damping_ratio、end_time_s/time_step_s、force/pressure 时间历程）、`fatigue`（StressLife、S-N 曲线 ≥2 点、loading_type/stress_component/scale_factor）、`topology_optimization`（TopologyDensity、design_region、exclude_regions、volume_fraction_percent 或 mass_fraction_percent 二选一、member_size_min/max_mm、max_iterations）。
- workflow 链（plan 白名单）：`static_structural→modal`、`static_structural→modal→random_vibration`、`modal→random_vibration`、`modal→response_spectrum_srs`、`modal→harmonic_response`、`modal→transient_structural`、`steady_thermal→static_structural`、`static_structural→fatigue`、`static_structural→topology_optimization`。
- 范围限制：transient 仅 MSUP（direct 被 v252 只读 SolutionMethod 阻塞）；harmonic pressure 仅 phase=0、force 默认 +Y；fatigue 当前只接 static 上游；topology 仅 static 上游 + minimize_compliance/volume_fraction 已真机验证，smoothing/export_stl WARN-only；thermal 链仅 `steady_thermal→static_structural`。未列出的组合被 `plan` 显式拒绝。详见 `CHANGELOG.md` `[0.7.0]`。
