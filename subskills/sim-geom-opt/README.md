# SIM-GEOM-OPT

面向 ANSYS 结构 / 热仿真的**载荷感知几何前处理**工具：输入原始 STEP 模型和对应工况的受载/受热保护区域，按模块规则清理小圆角、小倒角、碎面、小孔、小凸台等不利于网格划分的几何细节，输出独立的优化后 STEP 副本。

当前版本：**v0.1.5**（评审剩余 P2 清理：拒绝覆盖输出/回导对账/inspect 输出限制/CLI 异常 JSON/临时文件清理/全圈阈值与同域合并复核/healing 门控/配置边界与文档对齐；历史 v0.1.4：深小孔深度约束、凸面圆角判定、多实体逐 solid 阈值、孔盖法向/包络校验、partial 语义与 CLI rc=3、chamfers 独立门控、非候选面存活校验）。

> 范围边界：只做几何简化。**不生成网格、不启动 ANSYS 求解、不做力-热耦合、不输出验证报告、不做拓扑优化。** 静力/稳态热/瞬态热/Icepak 是四个独立模式，各自判断、各自输出。

## 解决什么问题

复杂 CAD 中的小圆角、小倒角、窄面、小孔、小凸台和碎面，往往并不能显著影响结构受力或热流路径，却会让 ANSYS 网格划分产生大量局部加密和失败重试。

本工具按工况区分保护区域，只删除“非载荷/非热流关键”的细节：

- **结构（structural）**：保护受力、约束、接触区；可清理非承力小圆角、小倒角、碎面、非关键小孔、小凸台。
- **稳态热（thermal-steady）**：保护热源、散热路径、热接触区；默认保留小孔、小凸台和非倒角平面薄片（散热筋/薄壁在几何上类似碎面，避免误删）。识别为倒角/斜面的平面窄条与锥面由 `rules.chamfers` 独立控制（默认 true 会清理；需要保留时显式设 `rules.chamfers: false`）。
- **瞬态热（thermal-transient）**：同稳态热，并扩大热源附近的默认保护边界，避免删掉影响热响应的近热源特征。
- **Icepak**：保护热源、散热器、风机、风道/风口；默认最保守，不动小孔、小凸台和非倒角平面薄片。

## 安装

本机使用 Python 3.12 独立虚拟环境（避免改动 ANSYS-SKILL 现有 `ANSYS_cae_wish`）：

```powershell
cd subskills\sim-geom-opt   # 从 ANSYS-SKILL 根目录进入子技能
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

核心几何内核是 OpenCascade 的 OCP 绑定（`cadquery-ocp`，依赖固定 `vtk==9.6.2`），只支持 Windows x64 + Python 3.12 下当前锁定版本。

## 快速使用

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = "$PWD\src"
$py = "$PWD\.venv\Scripts\python.exe"

# 1. 列出实体/面 ID、质心、包围盒、面积、半径，辅助填写保护区域
& $py -X utf8 -m sim_geom_opt inspect examples\models\structural_plate.step

# 2. 按配置执行几何优化，输出新的 STEP
& $py -X utf8 -m sim_geom_opt optimize `
  examples\models\structural_plate.step `
  --config examples\configs\structural_plate.yaml `
  --output examples\output\structural_plate_optimized.step

# 3. 装配（v0.1.3）：按声明顺序把多个单实体 STEP 复合为一个多实体装配 STEP（不融合实体、不改输入）
& $py -X utf8 -m sim_geom_opt assemble `
  --output examples\output\assembly.step `
  --part cavity=examples\models\cavity.step `
  --part cover=examples\models\cover.step
```

不带 `--config` 时使用当前 `--mode` 的保守默认规则；结构模式在没有任何 `protected_regions` 时会自动关闭小孔/小凸台删除，仅清理小圆角、小倒角、碎面等。

一次运行全部示例（结果写到 `examples/output/`，该目录不入库）：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\run_examples.ps1
```

## 配置语法

```yaml
mode: structural          # structural | thermal-steady | thermal-transient | icepak

rules:                    # 可选；省略字段用对应模式默认值
  fillets: true
  chamfers: true
  sliver_faces: true
  planar_slivers: true
  small_holes: true
  small_bosses: true

tolerances:               # 全部可选；省略/auto 时按模型尺寸自适应
  small_fillet_radius: 1.5
  small_chamfer_width: 1.5
  small_hole_radius: 2.0
  small_boss_radius: 2.0
  small_boss_height: 4.0
  small_hole_depth: 25.0
  sliver_width: 0.8
  tiny_face_area: 15.0
  sliver_max_area: 250.0
  protection_margin: 1.0
  max_volume_change_percent: 2.0

protected_regions:        # 载荷/热流/接触保护区；候选特征面心落入即保留
  - name: load_patch
    kind: load            # 必须匹配当前 mode 的允许类型（见 docs/USER_GUIDE.md）
    box: {min: [42, 26, -1], max: [58, 34, 11]}
  - name: retained_hole
    kind: contact
    box: {min: [83, 28, -1], max: [87, 32, 11]}
  - name: exact_original_faces
    kind: critical
    face_ids: [19, 20]    # inspect 输出中的原始模型面 ID
  - name: local_zone
    kind: critical
    sphere: {center: [50, 30, 5], radius: 5}
    margin: 0.5

protected_solids: [1]     # 可选：1-based 实体 ID，整个实体不做简化
unify_same_domain: true   # 可选：清理后合并共面/同域面，默认 true
```

规则矩阵（`rules` 各开关职责）：

| 规则 | 控制对象 | 与其他开关的关系 |
|---|---|---|
| `chamfers` | 几何识别的倒角/斜面（窄条平面、锥面及相邻倒角残片） | 独立门控：`true` 即清理，不依赖 `planar_slivers` / `sliver_faces`；`false` 时倒角/斜面不会经 tiny/sliver 规则被删 |
| `planar_slivers` | 非倒角平面碎面/薄片 | 仅当 `sliver_faces` 同时为 true 时生效 |
| `sliver_faces` | 非倒角、非平面类的 tiny/sliver 面 | 平面类还需 `planar_slivers`；倒角/锥面由 `chamfers` 控制 |
| `fillets` | 凸圆柱弧 / 凸圆环面 / 凸球面小圆角 | 凹 torus/sphere、局部凹圆柱弧不视为圆角 |
| `small_holes` / `small_bosses` | 小孔 / 小凸台（含深度/高度约束） | 结构模式无保护区时若未显式设置会自动关闭 |

自动阈值按**每个 solid 自身**的包围盒对角线与表面积推导（`tolerances` 中显式值按绝对值应用于所有实体）；摘要里的 `solid_tolerances` 给出每个实体实际使用的阈值。

更完整的模式规则、阈值语义、约束条件和实例见 [docs/USER_GUIDE.md](docs/USER_GUIDE.md) 与 [docs/DESIGN.md](docs/DESIGN.md)。

## 输出与安全保证

- 原模型保持不变；输出必须是不同于输入、且尚不存在的 `.step` / `.stp` 路径（拒绝覆盖已有输出文件）。`inspect --output` 仅接受 `.json`；输出目录中遗留的 `.simgeom_*` 临时文件会在下次运行前安全清理（仅限保留前缀+临时后缀的正规文件，排除输入/目标）。
- 删除候选特征组后做几何有效性、实体数和体积变化检查（默认相对初始实体体积变化不超过 2%），并检查包围盒变化不超过小凸台高度量级。
- 支持单实体或简单多实体 STEP（例如腔体 + 盖板）；输出保持实体数不变。
- 标准输出只输出一个 JSON 摘要（`removed_features` 被删特征、`skipped_features` 被跳过特征及原因、前后拓扑计数、体积、警告），不生成验证报告；VTK/OCP 的原生统计输出已被静默。
- `assemble`（v0.1.3）：每个 `--part ID=PATH` 必须恰好是 1 个实体，按 `--part` 声明顺序用 `combine_solids` 复合（不布尔融合），输出必须为新路径；回读校验输出实体数 = 声明数且各实体体积与输入一致，JSON 摘要含 `solid_count` 与每个子零件的 `id`、`input`、`solid_index`（0-based）、`volume_raw`、`bbox_raw`、`face_count`、`vertex_count`（供上层把盘点 body 绑定回 role）。
- 每次去特征都会核验所有受保护面和非候选、非保护面仍然存在（后者按面身份快照一对一匹配，防止 OCC 重建合并/删除非候选功能面），并核验目标特征组确实已从结果中消失；被体积/包围盒/有效性/面存活守卫拒绝的组会进入 `skipped_features`，不会被伪报为已删除。
- **partial 语义**：若回退循环达到迭代上限或几何重新分析异常，仍有候选特征未处理，摘要 `status="partial"`、`completed=false`，并在 `partial_reasons` 与 `diagnostics`（含 `unprocessed_candidates`、`solids` 明细）保留诊断；已生成的 STEP 仍经过写回校验，但 CLI 退出码为 **3**（不再以 0 伪装成功）。完整成功退出码 0，拒绝/异常退出码 2。
- 同一模式内“独立的孔/凸台/圆角组”按几何连通关系成组删除；如果一个连续圆角带被保护区域部分遮挡，可能整段保留或只删除可独立处理的部分，不会强行破坏保护面。

## 目录结构

```text
sim-geom-opt/
├── src/sim_geom_opt/      # 配置、OCP 几何 I/O、特征识别、优化器、CLI
├── tests/                 # pytest 单测 + 合成 CAD 夹具生成器
├── examples/models/       # 5 个示例 STEP（板/倒角盒/凸台盲孔板/腔体盖板装配/散热筋板）
├── examples/configs/      # 四个模式和装配体示例 YAML
├── scripts/run_examples.ps1
├── docs/                  # 设计说明与用户指南
├── SKILL.md               # 能力入口摘要
├── CHANGELOG.md
└── pyproject.toml / requirements.txt / VERSION
```

## 与 ANSYS-SKILL 的衔接

本子技能通过 `ANSYS-SKILL` 根仓库（v0.4.1+）提供可选命令（注意用根仓库 `ANSYS_cae_wish`，不是子技能 `.venv`）：

```powershell
cd <ANSYS-SKILL 根目录>
$env:PYTHONUTF8='1'; $env:PYTHONPATH="$PWD\src"
& .\ANSYS_cae_wish\Scripts\python.exe -X utf8 -m cae_auto.cli optimize-geometry `
  input.step --mode structural --config geom.yaml --output optimized.step
```

桥接层在子进程中使用本仓库的独立 `.venv`，**不会向 ANSYS-SKILL 的 `ANSYS_cae_wish` 安装 OCP/VTK**，原有 `plan` / `inventory` / `run-case` 命令、依赖和行为均保持不变。几何简化会改变面 ID，所以优化后的 STEP 必须重新 `inventory` 并更新 case 选择器，再运行 `run-case`。

## 验证

```powershell
$env:PYTHONPATH = "$PWD\src"
.\.venv\Scripts\python.exe -X utf8 -m pytest -q
```

当前 130 条测试（pytest 参数化展开）覆盖配置校验、STEP 读写、特征识别、结构全清理、按 `box` / `face_ids` 保护、受保护球面不被连带删除、保守默认、倒角/碎面独立门控语义、盲孔+凸台成组清理、体积限制与跳过原因、被拆分半圆柱仍按孔/凸台处理、轴向分段高凸台不会被低估高度而误删、不同特征类型不跨类合并、紧凑小平面不误判为倒角、稳态/瞬态热差异、Icepak 散热翅片保护、腔体+盖板双实体装配、CLI stdout JSON 纯净性与错误拒绝；另含 P0/P1 回归：深小孔深度约束、凹 torus/sphere 保留、中心小孔垫圈顶面不误标 hole_cap、多实体逐 solid 阈值、chamfers 失败回退、非候选面存活快照与故障注入、partial 状态/退出码/诊断；P2 回归：拒绝覆盖已有输出、导出回读逐 solid 体积/包围盒对账、inspect 输出仅 .json、CLI 顶层异常/argparse rejected JSON、陈旧临时文件清理、全圈间隙阈值收紧、same-domain 合并后保护面/包围盒复核、healing 规则门控、几何变化后拒绝组有限重试、摘要 face_ids、单位/非 solid 拓扑告警与配置边界。测试使用 `tests/fixture_factory.py` 生成的合成模型，不代表任意真实工业 CAD 的最终验收；DZ097 真实腔体的验证结果见 `docs/USER_GUIDE.md` 末尾“真实模型验证”节，阈值和保护区域仍应以用户最终判定为准。

## 已知边界

- 输入仅支持 `.step` / `.stp`；Parasolid `.x_t`、原生 SpaceClaim、SolidWorks 零件需先导出 STEP。
- 不读取/推断 ANSYS 工程里的真实载荷和边界；`protected_regions` 由用户根据 `inspect` 结果和工况标注（后续可加 Ansys 工程解析）。
- 当前自动识别覆盖：圆柱/圆环/球形小圆角、平面/锥面小倒角与碎面、圆柱通孔/平底盲孔、带平顶盖的小圆柱凸台、同域合并；对任意自由曲面圆角、复杂沉头孔/交叉孔不做激进删除。
- 不会自动识别“散热筋”的物理功能；热模式通过默认 `planar_slivers: false`、`small_holes: false`、`small_bosses: false` 提供保守保护，必要时在配置中显式声明 `heat_source` / `cooling` / `heatsink` / `airflow` 等保护区。注意 `chamfers` 独立于 `planar_slivers`：热模式默认 `chamfers: true` 仍会清理几何识别的平面倒角窄条/锥面；若薄壁/薄筋被识别为倒角或需保留倒角，请设 `rules.chamfers: false` 或加保护区。
- 几何简化不保证对任意模型都成功；失败的特征组会被跳过并保留原几何，不会伪造成功。实际网格时间和仿真质量收益需在 ANSYS 中由用户验证。
