---
name: sim-geom-opt
description: 面向 ANSYS 结构/热仿真的载荷感知 CAD 几何前处理能力。按结构（受力/约束/接触）和热（稳态热/瞬态热/Icepak 热源/散热路径）四个独立模式，清理小圆角、小倒角、碎面、非关键小孔/小凸台，输出优化 STEP；不划网格、不启动求解、不出验证报告。
disable-model-invocation: true
---

# SIM-GEOM-OPT（几何前处理）

## 能力边界

- **做**：读 STEP，识别小圆角/倒角/碎面/小孔/小凸台，按工况保护区域过滤后执行 OpenCascade 去特征，输出新的 STEP 副本与简短 JSON 摘要。
- **不做**：不划分网格、不生成网格控制、不启动 ANSYS、不做结果验证报告、不做力-热耦合、不做拓扑/尺寸重设计。
- **四个独立模式**：`structural`、`thermal-steady`、`thermal-transient`、`icepak`。规则、默认阈值、保护区类型、输出互相独立。

## 入口

目录：`ANSYS-SKILL/subskills/sim-geom-opt`（本子技能根）；独立虚拟环境：`.venv\Scripts\python.exe`。以下独立命令在该目录执行：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
$py = "$PWD\.venv\Scripts\python.exe"

# 盘点面/实体 ID
& $py -X utf8 -m sim_geom_opt inspect <model.step>

# 优化
& $py -X utf8 -m sim_geom_opt optimize <model.step> `
  --mode structural --config <config.yaml> --output <optimized.step>

# 装配（v0.1.3）：多个单实体 STEP 按顺序复合为一个多实体装配 STEP（不融合、不改输入）
& $py -X utf8 -m sim_geom_opt assemble --output <assembly.step> `
  --part cavity=<cavity.step> --part cover=<cover.step>
```

或在 `ANSYS-SKILL` 根目录（v0.4.1+，注意用根 `ANSYS_cae_wish` 并先设置根 `PYTHONPATH`）：

```powershell
cd <ANSYS-SKILL 根目录>
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
& .\ANSYS_cae_wish\Scripts\python.exe -X utf8 -m cae_auto.cli optimize-geometry `
  subskills\sim-geom-opt\<model.step> --mode structural --config <config.yaml> --output <optimized.step>
```

桥接层通过独立子进程调用本仓库 `.venv`，不污染 ANSYS-SKILL 环境。几何简化后必须用优化模型重新 `inventory` 并更新选择器。

## 使用步骤

1. 先 `inspect` 看面 ID/质心/包围盒；
2. 选 `mode`，在 YAML 里写 `protected_regions`（载荷/约束/接触，或热源/散热/热接触/风道等）；
3. 运行 `optimize`，检查 JSON 摘要中的 `status`/`completed`、删除特征、前后面数、`partial_reasons`/`diagnostics` 和警告（退出码 0 成功 / 2 拒绝 / 3 partial；partial 输出 STEP 有效但未完整处理，不得当完整成功）；
4. 将输出 STEP 导入 ANSYS 做网格和求解验证。

详细配置、阈值含义、模式差异、限制与示例见 `README.md`、`docs/USER_GUIDE.md`、`docs/DESIGN.md`。

## 默认策略速查

| 模式 | 小圆角/碎面 | 平面薄片 | 小孔 | 小凸台 | 默认保护边界 |
|---|---|---|---|---|---|
| structural | 删 | 删 | 删（有保护区时默认；无保护区自动关闭） | 删（同上） | 0 |
| thermal-steady | 删 | 保留 | 保留 | 保留 | 1% 包围盒对角线 |
| thermal-transient | 删 | 保留 | 保留 | 保留 | 2% 包围盒对角线 |
| icepak | 删 | 保留 | 保留 | 保留 | 1.5% 包围盒对角线 |

热模式中“非倒角平面薄片”可能正是散热筋，因此默认不删；确认不是散热结构时才在 `rules.planar_slivers: true` 显式开启。倒角/斜面由 `rules.chamfers` 独立门控（`false` 时不经 tiny/sliver 删除；热模式默认 `true` 仍会清理识别的倒角，需保留请显式关闭）。详细边界和测试证据见 `README.md`。

