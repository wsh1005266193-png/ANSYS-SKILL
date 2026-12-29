# 用户指南

## 1. 基本工作流

1. 将模型从 SpaceClaim / DesignModeler / SolidWorks 导出为 STEP（`.step` 或 `.stp`）。
2. 运行 `inspect`，了解实体 ID、面 ID、面类型、质心与包围盒（`--output` 仅接受 `.json`，避免误覆盖模型文件）：

   ```powershell
   $env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
   .\.venv\Scripts\python.exe -X utf8 -m sim_geom_opt inspect input.step --output face_map.json
   ```

3. 新建一个 YAML 配置，选择 `mode`，填写 `protected_regions` 和（可选）`tolerances`（空文件/仅注释会被拒绝；需要全部默认时写 `{}`）。
4. 运行 `optimize`，确认 JSON 摘要中的 `status`/`completed`、`removed_features`、`skipped_features`（及每项 `reason`）、`counts_before/after`、`warnings`。输出路径必须**尚不存在**且不同于输入（拒绝覆盖已有文件）；退出码：0 = 完整成功，2 = 拒绝/错误，3 = `status="partial"`（输出 STEP 有效但仍有候选未处理，`partial_reasons` 与 `diagnostics` 给出原因，不能当完整成功）。
5. 将生成的 STEP 导入 ANSYS 做网格/求解确认。原模型不会被改动。

## 2. 选择模式

- **结构静力/强度**：`mode: structural`。必须标出受力面、约束、接触/配合面（`kind: load / constraint / contact`）。小孔/小凸台默认在提供保护区后允许清理；若不曾提供任何保护区，工具自动降级为保守清理。
- **稳态热**：`mode: thermal-steady`。标出热源（`heat_source`）、散热/冷却区域（`cooling`）、热接触（`thermal_contact`）。小孔、小凸台、非倒角平面薄片默认保留；几何识别的倒角/斜面仍由 `rules.chamfers`（默认 true）清理，需保留倒角时显式设 `rules.chamfers: false`。
- **瞬态热**：`mode: thermal-transient`。规则同稳态热；热源/热接触附近的默认保护外扩更大（包围盒对角线的 2% 对 1%），也可用 `kind: thermal_mass` 标出近热源大热容结构。需要更大保护时逐区域写 `margin`。
- **Icepak**：`mode: icepak`。标出 `heat_source`、`heatsink`、`fan`、`airflow`、`cooling`、`thermal_contact`；默认最保守，非倒角平面薄片（散热筋/PCB/导流面）一律保留，小孔/小凸台默认保留；倒角同样受 `chamfers` 独立控制。

## 3. 怎么标保护区

### box

`box: {min: [xmin, ymin, zmin], max: [xmax, ymax, zmax]}`（模型单位，通常 mm）。  
候选特征（小圆角/孔/凸台/倒角等）的**面质心**落在（外扩 `margin` 后的）盒内即保护；另外，若按 `margin` 外扩后的**保护区域中心**落入面包围盒内也保护（覆盖质心在区域外、但长面穿过保护区的场景；不按原始包围盒相交，避免端部保护区锁死整条长圆角）。

### sphere

`sphere: {center: [x,y,z], radius: r}`。  
候选特征面质心到球心距离 `<= r + margin` 即保护，适合局部热点/加载点/接触点；此外球心落入面 bounding box 内（距离 `<= 1e-12`）也保护，且不使用外扩 bbox 距离，避免圆角 AABB 空白角过度保护。

### face_ids

`face_ids: [19, 20]`，ID 来自对原始模型运行 `inspect` 的输出。  
即使后续其他面被删除、面序号变化，工具仍按原始表面类型、质心、面积快照匹配并保护对应面。

### margin 与 protected_solids

- 可在单个 region 上写 `margin: 1.5` 覆盖全局默认 `protection_margin`。
- `protected_solids: [1]` 跳过整个 1-based 实体；腔体+盖板中可用它冻结热源/盖板等关键实体。

### 允许的 region kind

| 模式 | 允许 kind |
|---|---|
| structural | load, constraint, contact, critical, keep |
| thermal-steady | heat_source, cooling, thermal_contact, critical, keep |
| thermal-transient | heat_source, cooling, thermal_contact, thermal_mass, critical, keep |
| icepak | heat_source, thermal_contact, cooling, airflow, heatsink, fan, critical, keep |

`kind` 用于表达载荷语义和防止配置写错模块；保护判定本身对所有 kind 一视同仁。

## 4. 阈值怎么调

- 不确定时先用默认自动阈值，运行后看 `removed_features` 中每类的中心、面数、半径；`solid_tolerances` 给出每个实体实际使用的阈值（自动阈值按各实体 bbox 对角线/表面积分别推导，显式配置值为绝对值）。
- 保护判定范围：`box` 除质心/盒外还含“保护区中心落入面 bbox”，`sphere` 除质心距离外还含“球心落入面 bbox”；包围盒守卫中凸台组相对初始包络、其它组相对凸台收缩后的已接受基线，避免累计漂移。
- 小孔除半径外还受深度约束：内凹整周圆柱需同时满足 `轴向长度 <= max(small_hole_depth, 8*半径)`；深油道/冷却孔默认保留，确实要删时提高 `small_hole_depth`。
- 整圈圆柱判定：同轴同半径圆柱分片聚合采样后，最大角间隙 `<= 0.06 rad`（约 3.4°）才算整圈；更大的开口弧按局部圆角（且仅凸面）处理，避免 C 形卡环/剖分套被误当整圈孔/凸台。`inspect` 的 `units` 为 mm（OCC 读入/导出工作单位显式设为 MM）。
- 想更激进地删除小特征：增大对应 `small_*` / `sliver_max_area`，或把 `planar_slivers` 打开。
- 想更保守：把 `small_*` 调小、关闭对应 `rules`、把关键区域加入 `protected_regions` 或 `protected_solids`。
- 倒角语义：`rules.chamfers` 独立控制几何识别的平面倒角窄条/锥面及相邻倒角残片；`false` 时不会被 tiny/sliver 规则删除；`true` 时不依赖 `planar_slivers`/`sliver_faces`。`planar_slivers` 只控制非倒角平面碎面薄片。
- `max_volume_change_percent` 为相对初始实体体积的总变化上限，默认 2.0；过小的值（如 0.001）会阻止几乎所有实际删除，可用于“只验证不改变几何”的干跑。
- 热/Icepak 模型如果确实没有翅片/薄壁，可显式设置 `rules.planar_slivers: true` 清理非倒角平面碎面；如果存在翅片但想清理别的部分，保持 false 并用 `protected_regions` 保护翅片。若需保留倒角，设 `rules.chamfers: false`。

## 5. 示例

`examples/models/` 包含：

- `structural_plate.step`：100×60×10 圆角板，两小孔 `(70,30)`、`(85,30)` r=1.5，小凸台 `(20,15)` r=1.5 高 3。
- `chamfered_box.step`：100×60×10 盒，12 条棱边倒角 1mm。
- `boss_blind_hole_plate.step`：凸台 `(20,20)` r=3 高 4；盲孔 `(70,30)` r=2 深 4。
- `cavity_cover_assembly.step`：腔体+盖板双实体，4 个安装孔 + 中心孔 r=4。
- `thermal_finned_plate.step`：底板+20×2×10 薄翅片。

对应 YAML 在 `examples/configs/`，运行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_examples.ps1
```

## 6. 与 ANSYS-SKILL 配合

若使用 `ANSYS-SKILL` 根仓库 v0.4.1+，可以：

```powershell
cd <ANSYS-SKILL 根目录>
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
& .\ANSYS_cae_wish\Scripts\python.exe -X utf8 -m cae_auto.cli optimize-geometry `
  G:\path\input.step --mode thermal-steady --config G:\path\geom.yaml `
  --output G:\path\optimized.step
```

优化后的 STEP 会改变面 ID；请将 case 的 `geometry` 指向优化后的模型后重新 `inventory`，更新 `selection_rules`，再执行 `run-case`。

## 7. 常见问题

**Q：为什么软圆角没被删？**  
A：该圆角超出了 `small_fillet_radius`，或所在连续圆角带的一部分被保护区遮住导致整组无法安全去特征，或几何校验未通过。查看 `removed_features` 是否包含它；必要时增加阈值或在配置中仅保护真正关键的区域。

**Q：为什么小孔/小凸台没删？**  
A：当前是热/Icepak 模式默认保留；或没有保护区导致结构模式保守回退；或孔/凸台在 `protected_regions` 内；或半径/高度超过阈值，或孔底/顶盖与圆柱面未成组。

**Q：`skipped_features` 是什么？**  
A：候选特征组被尝试删除但被安全守卫拒绝，例如体积变化超限、包围盒变化超限、几何无效、no-op、删除会连带破坏受保护面或非候选面、去特征后目标特征仍存在（可能被 OCC 合并/重分类）。这类特征保留在模型里，不会出现在 `removed_features`。每条摘要带 `solid_id`、`center`、`face_ids`、`max_radius` 等定位字段，便于回 `inspect` 核对；若之后其它组成功改变几何，被拒组会有限重试一次。输入含独立 shell/面/线等非 solid 拓扑时，`warnings` 也会明确提示这些拓扑不会保留。

**Q：输出目录里遗留的 `.simgeom_*` 文件是什么？**
A：超时/强杀可能留下原子写临时文件；下次运行会在输出目录清理仅匹配 `.simgeom_*` + `.step/.stp/.json.tmp` 的陈旧临时文件（不会删除输入/目标或普通用户文件）。

**Q：`status="partial"` 是什么意思？**
A：回退优化达到迭代上限或几何重新分析异常，仍有候选特征未尝试处理；已优化部分仍通过写回校验并写出 STEP，但 `status=partial`、`completed=false`、CLI 退出码 3，`partial_reasons` 与 `diagnostics` 给出未处理原因/数量。上层可显式决定是否接受该中间结果（建议至少告警并复核），不得当成完整成功。

## 8. 真实模型验证（DZ097 腔体）

2026-12-17 使用 `03.04.01.0182-QW8.034.179-腔体-CV1.0.STEP` 做了首轮真实模型验证（模型为单实体，原始 467 个面 / 1278 条边 / 789 个顶点，包围盒 180×116×20 mm，体积约 59622 mm³；输出文件未入库）。

默认无 `protected_regions`、无载荷/热源标注的结果：

- `structural`：467 → 192 面，体积约 59719.88 mm³（+0.16%），删除 127 组常规小圆角 + 14 组断裂圆角修复（16 个残弧连同小侧面）+ 24 组小倒角/平面条面，保留全部 33 个小孔（r=1.025 / 1.25 / 1.75 mm）；42 组候选因 OCC no-op / 包络守卫跳过。
- `thermal-steady` / `thermal-transient` / `icepak`：467 → 197 面，体积约 59297.57 mm³（-0.54%），删除 127 组常规小圆角 + 14 组断裂圆角修复（16 个残弧）+ 38 组小锥面倒角，保留全部 33 个小孔和平面薄片；24 组候选因 no-op 跳过（三种热模式在无保护区时结果一致）。
- 四个输出均为 1 个有效实体、`BRepCheck` 通过、包围盒保持 180×116×20 mm；红圈所示位置的 16 个 r2.5 断裂圆弧已全部清除并恢复尖角，输出中残弧数为 0；剩余少量无法自动去除的小锥面（结构 41 组 / 热 24 组 no-op）仍可能作为后续优化点。
- 由于没有提供实际受力/约束/热源区域，结构模式没有删除小孔/小凸台；如需要评估小孔/小凸台清理，应配置 `protected_regions` 或显式 `rules.small_holes/small_bosses`。
- 说明：上述 2026-12-17 真机数字为当时版本记录；此后 P2-3 收紧 healing 辅助小平面必须满足 `rules.planar_slivers` 与 `rules.sliver_faces`，热/Icepak 默认 `planar_slivers=false` 时不再自动移除断裂圆角残弧（结构默认仍可 healing）；需恢复该行为时显式设 `rules.planar_slivers: true` 并复核侧壁。其余自动阈值/保护区语义以当前版本文档为准。

**Q：可以一直接受任意 CAD 吗？**  
A：不能。当前只支持 STEP/STP 且核心针对解析曲面（圆柱/圆环/球/平面/锥面）。自由曲面复杂圆角、原生格式需后续扩展；典型零件提供后可针对其几何调整识别规则。
