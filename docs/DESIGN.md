# 设计说明

## 1. 目标与非目标

目标：依据工况载荷信息，对 ANSYS 前处理用的 CAD 几何做确定性简化，使几何更适合网格划分，同时不误删关键承力/传热/连接/配合特征。

非目标：划分网格、生成网格尺寸/扫掠方案、运行求解、输出结果验证报告、做力-热耦合、做结构拓扑优化或重新设计尺寸。

`structural`、`thermal-steady`、`thermal-transient`、`icepak` 是四个**独立模式**：每次调用只运行一个模式、只加载一套规则和保护区、只输出一份几何。方案不要求也不实现多物理重要性取交/并集。

## 2. 模块结构

```text
config.py     模式配置、YAML 严格校验、阈值解析、保守回退
geometry.py   OCP STEP 读写、原子导出、包围盒/体积/面积/拓扑计数
features.py   面测量、圆柱凹凸/角度、圆角/孔/凸台/倒角/碎面分类、面邻接、候选分组
optimizer.py  保护区匹配、成组去特征、有效性/体积/包围盒守卫、同域合并、结果汇总
cli.py        inspect / optimize 命令行入口
```

## 3. 几何识别

### 3.1 小圆角

- 圆柱面：半径 `<= small_fillet_radius`，非整周（角跨度 `< 0.85 × 2π`）的局部圆柱弧，包含外凸边缘圆角和内凹过渡圆角。
- 圆环面（torus）：`MinorRadius <= small_fillet_radius`。
- 球面：半径 `<= small_fillet_radius`，用于全圆角盒体的角部球面补片。

整周圆柱不会误判为圆角：

- 内凹整周圆柱（法向指向轴线）归为孔；
- 外凸整周圆柱归为凸台/销，仅当半径与高度阈值都满足才归为小凸台。

### 3.2 小孔

- 内凹整周圆柱，半径 `<= small_hole_radius`。整周性不是按单个面的 U 参数跨度判断，而是把同轴、同半径、同凹凸性的圆柱分片（例如 STEP 导出器拆出的两个半圆柱）聚合后按角度覆盖的最大间隙判断；拆分圆柱不会绕过孔规则被误判为圆角。
- 同轴分片只有在轴向区间重叠或相邻（容差 `max(1e-4, 1e-3 × max(1, r))`）时才归为同一特征；轴向区间来自面顶点在规范轴上的实际投影，绝不由任意参考点 `axis_origin ± 轴向长度/2` 推算，因此轴向分段的高凸台不会被低估总高度。
- 若存在相邻的同轴平底（面积不超过 `1.8 × πr²`、面心到轴线径向距离足够小），会一并作为 `hole_cap` 归入同一孔特征，支持平底盲孔。
- 不自动识别复杂沉头孔、交叉孔、螺纹孔牙型；如未识别不会被强行删除。

### 3.3 小凸台

- 外凸整周圆柱，半径 `<= small_boss_radius` 且聚合后的轴向总长度 `<= small_boss_height`；同样支持被拆分的半圆柱聚合。
- 相邻同轴小平面顶盖（面积不超过 `1.8 × πr²`）归为 `boss_cap`；去特征时侧面+顶盖一起提交，保证凸台整体移除。

### 3.4 小倒角 / 碎面

- 面窄度用水力直径 `4 × area / perimeter` 近似；对长条倒角面，水力直径约为条宽的 2 倍，因此阈值比较用 `hydraulic_diameter <= 2 × small_chamfer_width`，且面积 `<= sliver_max_area`。
- 平面或锥面满足窄度且 `rules.chamfers` 开启 → `trim/chamfer`。
- 平面还必须是“窄条”而不是小方块/小垫面：要求 `area / perimeter² <= 0.035`（正方形约为 0.0625）。否则像真实腔体中面积约 43.5 mm² 的小平面（靠近小孔）会被误当倒角，并在同组去特征时连带吞掉小孔。
- 任意面面积 `<= tiny_face_area` 或（水力直径 `<= sliver_width` 且面积 `<= sliver_max_area`）→ `trim/sliver_face`（仍受规则开关约束）。
- **平面特例**：`rules.planar_slivers` 为 false 时，上述平面处理全部跳过，避免热模型把散热翅片/薄壁当碎面删除。热模式默认 false；可在 YAML 中显式设 true。

### 3.5 候选成组

通过共享拓扑边建立面邻接，再对未保护候选面做并查集连通分量，但**只在相同 `kind` 内合并**：`hole` / `boss` / `fillet` / `trim` 不跨类合并。真实铸件里孔、孔口倒角、圆角带经常彼此相接，若跨类合并会把大量独立小特征并成一个巨型组，导致体积守卫过早拒绝或一次删除过多。孔底/凸台顶盖已继承父特征 `kind`，仍与圆柱面成组提交给 `BRepAlgoAPI_Defeaturing`。

## 4. 载荷感知保护

### 4.1 保护区选择器

- `box: {min:[x,y,z], max:[x,y,z]}`：候选特征面**质心**落在按 `margin` 外扩的盒内即保护（不是包围盒相交，避免一个端部载荷区把贯通整条边的长圆角全部锁死）。
- `sphere: {center, radius}`：候选特征面质心到球心距离 `<= radius + margin` 即保护。
- `face_ids: [..]`：`inspect` 输出中的原始全局面 ID。优化开始时记录这些面的表面类型、质心、面积快照；在每次重算后按几何快照（同表面类型、质心近似、面积变化 ≤35%）重新识别保护，避免面 ID 在部分删除后漂移导致保护失效。
- `margin` 可逐区域覆盖；默认使用模式的 `protection_margin`。
- `protected_solids: [..]`：直接跳过整个 1-based 实体。

### 4.2 模式默认值

| 模式 | 默认 protection_margin | 规则默认值（fillets/chamfers/sliver_faces/planar_slivers/holes/bosses） | 允许的 region kind |
|---|---|---|---|
| structural | 0 | T/T/T/T/T/T | load, constraint, contact, critical, keep |
| thermal-steady | 1% 包围盒对角线 | T/T/T/F/F/F | heat_source, cooling, thermal_contact, critical, keep |
| thermal-transient | 2% 包围盒对角线 | T/T/T/F/F/F | heat_source, cooling, thermal_contact, thermal_mass, critical, keep |
| icepak | 1.5% 包围盒对角线 | T/T/T/F/F/F | heat_source, thermal_contact, cooling, airflow, heatsink, fan, critical, keep |

当 `mode=structural` 且未提供任何 `protected_regions` 时，若 `rules.small_holes` / `rules.small_bosses` 未被显式设置，会自动关闭这两项并写入警告；显式在 YAML 开启的规则仍会执行。

当一个孔/凸台的圆柱面与顶/底盖已连通时，只要任一面被保护，整组连同圆柱面都放弃删除；圆角带不做全连通传播，允许保留被保护片段、删除其余可独立处理的圆角。

## 5. 阈值自动推导

设模型包围盒对角线为 `D`、总表面积为 `S`（模型原生单位，典型 STEP/ANSYS 为 mm / mm²）。未在 YAML 指定的阈值为：

| 阈值 | 自动值 |
|---|---|
| small_fillet_radius | 0.02 D |
| small_chamfer_width | 0.015 D |
| small_hole_radius | 0.015 D |
| small_boss_radius | 0.015 D |
| small_boss_height | 0.03 D |
| sliver_width | 0.005 D |
| tiny_face_area | 0.0003 S |
| sliver_max_area | 0.01 S |
| protection_margin | 模式系数 × D |
| max_volume_change_percent | 2.0 |

自动阈值只是通用默认；真实工作模型到位后应按其结构尺度校准并写进配置。

## 6. 去特征执行与守卫

1. 先尝试把当前实体全部候选面一次性提交 `BRepAlgoAPI_Defeaturing`。若返回有效单实体、面数/体积确有变化、结果不再残留未保护候选，则采用。
2. 否则回退为逐连通组删除：按 `hole > boss > fillet > trim` 优先级、组面积从大到小尝试；失败组记入 rejected，不再重复。
3. 每次提交后检查：
   - `BRepAlgoAPI_Defeaturing.IsDone()` 且形状非空；
   - 结果仍为 1 个 solid；
   - `BRepCheck_Analyzer.IsValid()` 为 true；
   - 无操作检测：面数与体积均未变化则判失败（OCC 对部分圆角带可能返回 IsDone 但形状没变）；
   - 相对初始实体体积的变化 ≤ `max_volume_change_percent`；
   - 包围盒边界相对初始变化 ≤ `max(0.002 D, small_boss_height)`（允许移除位于外包络上的小凸台造成的小幅收缩，其它变化过大即拒绝）。
   - **受保护面存活检查**：提交前记录当前所有受保护面的几何快照，结果中每一个都必须仍可匹配；否则拒绝该次去特征（防止删除相邻圆角支承时连带丢失受保护的球面/圆角补片）。
   - **目标组确实消失检查**：对每个被删组，既逐个检查原始成员面是否仍存在，也检查“被合并/重分类后的聚合特征”是否仍存在；只有真实消失的组才写入 `removed_features`。
4. 全部成功后可选 `ShapeUpgrade_UnifySameDomain` 合并清理后的共面碎片；若无效/体积超限则保留未合并结果并给出警告。
5. 多个实体分别简化，再用 compound 组合导出；实体数必须与输入一致。输出写临时文件后 `os.replace`，并重新读入验证实体数量。

所有被体积/包围盒/有效性/no-op/受保护面存活/目标组残留等守卫拒绝的候选组，都会写入摘要的 `skipped_features`（含 `reason`）并在 `warnings` 中给出数量提示，不会静默当作成功删除。

## 7. 输出与限制

- 输出仅优化后的 STEP 和 stdout JSON 摘要，不写验证报告、不划网格、不调用 ANSYS。
- 当前只读 `.step/.stp`；不支持 Parasolid `.x_t`、`.scdoc`、`.prt` 直接输入。
- 不解析 Ansys `.wbpj/.mechdat` 中的载荷；保护区需要按 `inspect` 坐标/面 ID 手工填写。后续若需要可从 Ansys 工程读 named selections 或由脚本生成配置。
- 自动特征识别只覆盖文档列出的常见解析曲面；自由曲面小圆角、B 样条碎面不一定识别，识别后失败也会回退保留。
