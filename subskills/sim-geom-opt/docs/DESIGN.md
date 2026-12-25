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

- 圆柱面：半径 `<= small_fillet_radius`，非整周（采样后最大角间隙 `> _FULL_CIRCLE_MAX_GAP_RAD = 0.06 rad`，约 3.4°）的局部圆柱弧，且必须是**凸面**（`concave is False`）；局部凹圆柱沟槽/凸筋保留。圆柱角采样步长约 0.04 rad，阈值仅容忍约 1.5 倍采样误差。
- 圆环面（torus）：仅**凸**圆环面（`concave is False`）且 `MinorRadius <= small_fillet_radius`；凹 torus（O 型圈槽、密封槽等）为功能特征，保留。
- 球面：仅**凸**球面（`concave is False`）且半径 `<= small_fillet_radius`（如全圆角盒体角部补片）；凹球面（球头座、球面凹坑等）保留。
- 凹凸由面中点处沿拓扑朝向的法向与曲面几何（圆柱轴径向、圆环管心径向、球心径向）的符号判定。

整周圆柱不会误判为圆角：

- 内凹整周圆柱（法向指向轴线）归为孔；
- 外凸整周圆柱归为凸台/销，仅当半径与高度阈值都满足才归为小凸台。

### 3.2 小孔

- 内凹整周圆柱，半径 `<= small_hole_radius`，且聚合后的轴向长度 `<= max(small_hole_depth, 8 × radius)`；默认 `small_hole_depth = 0.03 × solid bbox 对角线`。贯穿薄板的小螺栓孔仍可清理，但深油道/冷却通道等深小孔默认保留，需显式提高 `small_hole_depth` 才删除；`8 × radius` 长径比下限保证用户不能把约束设得比短孔更激进。
- 整周性不是按单个面的 U 参数跨度判断，而是把同轴、同半径、同凹凸性的圆柱分片（例如 STEP 导出器拆出的两个半圆柱）聚合后按角度覆盖的最大间隙判断；拆分圆柱不会绕过孔规则被误判为圆角。
- 同轴分片只有在轴向区间重叠或相邻（容差 `max(1e-4, 1e-3 × max(1, r))`）时才归为同一特征；轴向区间来自面顶点在规范轴上的实际投影，绝不由任意参考点 `axis_origin ± 轴向长度/2` 推算，因此轴向分段的高凸台不会被低估总高度。
- 若存在相邻的同轴平底（面积不超过 `1.8 × πr²`、面心到轴线径向距离不超过 `0.35r`，且**平面法向与圆柱轴近似平行**（`|dot| >= 0.999`）、**边界最大径向距离 `<= 1.2r`**），会一并作为 `hole_cap` 归入同一孔特征，支持平底盲孔。法向/径向包络检查防止带中心小孔的薄垫圈/小平板顶面被误标为 `hole_cap` 并连带提交删除。
- 不自动识别复杂沉头孔、交叉孔、螺纹孔牙型；如未识别不会被强行删除。

### 3.3 小凸台

- 外凸整周圆柱，半径 `<= small_boss_radius` 且聚合后的轴向总长度 `<= small_boss_height`；同样支持被拆分的半圆柱聚合。
- 相邻同轴小平面顶盖（面积不超过 `1.8 × πr²`、面心在轴附近、平面法向与圆柱轴近似平行且边界最大径向距离 `<= 1.2r`）归为 `boss_cap`；去特征时侧面+顶盖一起提交，保证凸台整体移除。

### 3.4 小倒角 / 碎面（规则矩阵）

- 面窄度用水力直径 `4 × area / perimeter` 近似；对长条倒角面，水力直径约为条宽的 2 倍，因此阈值比较用 `hydraulic_diameter <= 2 × small_chamfer_width`，且面积 `<= sliver_max_area`。
- 几何倒角/斜面判定（与规则开关无关）：平面必须同时是**窄条** `area / perimeter² <= 0.035`（正方形约为 0.0625，避免把紧凑小垫面误当倒角），锥面只需满足窄度。
- `rules.chamfers` 是倒角/斜面的**独立门控**：
  - `chamfers=true`：几何倒角平面条/锥面 → `trim/chamfer`，**不再受** `planar_slivers` / `sliver_faces` 压制；被倒角面完全包围的 tiny/sliver 平面残片（如全倒角盒的角部三角面）也归为 `trim/chamfer`。
  - `chamfers=false`：倒角平面/锥面一律不删，且不会回退到 tiny/sliver 路径；与倒角相邻的 tiny/sliver 平面残片同样保留。锥面若 `chamfers=false` 整体不进入 sliver 删除。
- 非倒角面：面积 `<= tiny_face_area` 或（水力直径 `<= sliver_width` 且面积 `<= sliver_max_area`）时，`rules.sliver_faces` 开启才可删除；**平面类**还必须同时满足 `rules.planar_slivers=true`，避免热模型把散热翅片/薄壁当碎面删除。热模式默认 `planar_slivers=false`、`chamfers=true`：保留非倒角平面薄片，但仍清理几何识别的倒角；如需连倒角一起保留，显式设 `rules.chamfers: false`。
- 断裂圆角 healing 的辅助小平面同样受过门控：只有 `rules.planar_slivers` 与 `rules.sliver_faces` 同时为真才允许作为辅助面删除；辅助平面若属于几何倒角且 `rules.chamfers=false` 也不会被删。

### 3.5 候选成组

通过共享拓扑边建立面邻接，再对未保护候选面做并查集连通分量，但**只在相同 `kind` 内合并**：`hole` / `boss` / `fillet` / `trim` 不跨类合并。真实铸件里孔、孔口倒角、圆角带经常彼此相接，若跨类合并会把大量独立小特征并成一个巨型组，导致体积守卫过早拒绝或一次删除过多。孔底/凸台顶盖已继承父特征 `kind`，仍与圆柱面成组提交给 `BRepAlgoAPI_Defeaturing`。

## 4. 载荷感知保护

### 4.1 保护区选择器

- `box: {min:[x,y,z], max:[x,y,z]}`：候选特征面**质心**落在按 `margin` 外扩的盒内即保护（不是包围盒相交，避免一个端部载荷区把贯通整条边的长圆角全部锁死）；此外，若**保护区域中心**落入按 `margin` 外扩后的面 bbox 内也保护（覆盖质心在区域外但长面穿过保护区的场景）。
- `sphere: {center, radius}`：候选特征面质心到球心距离 `<= radius + margin` 即保护；此外，球心落入面 bbox 内（距离 `<= 1e-12`）也保护，且**不使用**外扩 bbox 距离（避免四分之一圆柱圆角的 AABB 空白角造成过度保护）。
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

自动阈值按**每个 solid 自身**的包围盒对角线 `D_s` 与表面积 `S_s`（模型原生单位，典型 STEP/ANSYS 为 mm / mm²）分别推导，避免多实体装配中小零件继承大零件/全模型尺度阈值而被误删；YAML 中显式给出的阈值按绝对值应用于所有实体。未在 YAML 指定的阈值为：

| 阈值 | 自动值（逐 solid） |
|---|---|
| small_fillet_radius | 0.02 D_s |
| small_chamfer_width | 0.015 D_s |
| small_hole_radius | 0.015 D_s |
| small_boss_radius | 0.015 D_s |
| small_boss_height | 0.03 D_s |
| small_hole_depth | 0.03 D_s（实际生效下限 `max(small_hole_depth, 8r)`） |
| sliver_width | 0.005 D_s |
| tiny_face_area | 0.0003 S_s |
| sliver_max_area | 0.01 S_s |
| protection_margin | 模式系数 × D_s |
| max_volume_change_percent | 2.0 |

`center_tolerance` / `bbox_tolerance` 同样按实体的 `D_s` 缩放。JSON 摘要顶层的 `tolerances` 仍给出全模型尺度参考值，`solid_tolerances` 给出每个 solid 实际使用的阈值。自动阈值只是通用默认；真实工作模型到位后应按其结构尺度校准并写进配置。

## 6. 去特征执行与守卫

1. 先尝试把当前实体全部候选面一次性提交 `BRepAlgoAPI_Defeaturing`。若返回有效单实体、面数/体积确有变化、结果不再残留未保护候选，则采用。
2. 否则回退为逐连通组删除：按 `hole > boss > fillet > trim` 优先级、组面积从大到小尝试；失败组记入 rejected，不再重复；若之后有其它组成功删除导致几何变化，失败组最多再重试 1 次（`max_group_attempts = 2`），仍失败则永久跳过，避免无限重试。
3. 每次提交后检查：
   - `BRepAlgoAPI_Defeaturing.IsDone()` 且形状非空；
   - 结果仍为 1 个 solid；
   - `BRepCheck_Analyzer.IsValid()` 为 true；
   - 无操作检测：面数与体积均未变化则判失败（OCC 对部分圆角带可能返回 IsDone 但形状没变）；
   - 相对初始实体体积的变化 ≤ `max_volume_change_percent`；
   - 包围盒守卫：凸台组相对**初始外包络**比较（容差 `max(bbox_tolerance, small_boss_height)`，不可累计漂移）；非凸台组相对最近一次已接受基线（凸台收缩后更新）比较，容差 `bbox_tolerance`。
   - **受保护面存活检查**：提交前记录当前所有受保护面的几何快照，结果中每一个都必须仍可匹配；否则拒绝该次去特征（防止删除相邻圆角支承时连带丢失受保护的球面/圆角补片）。
   - **非候选、非保护面存活检查**：提交前还记录所有 `kind is None` 且未保护面的快照，去特征结果必须按面身份（表面类型、底层解析曲面、旧质心被新面覆盖）与旧快照**一一匹配**；两张旧面被合并成一张、或非候选面被删除/替换都会拒绝该次去特征。唯一的允许多对一是 STEP 拆分出的整圈圆柱角向碎片重新合并为完整圆柱（同轴同半径同轴向范围、覆盖角度合计 2π、面积一致），不丢失功能面边界。
   - **目标组确实消失检查**：对每个被删组，既逐个检查原始成员面是否仍存在，也检查“被合并/重分类后的聚合特征”是否仍存在；只有真实消失的组才写入 `removed_features`。
4. 全部成功后可选 `ShapeUpgrade_UnifySameDomain` 合并清理后的共面碎片（`ConcatBSplines=False`，不改写 B 样条）；合并后复核体积、包围盒（相对合并前）与受保护面存活，任一失败或无效/体积超限则保留未合并结果并给出警告。
5. 多个实体分别按 `solid_tolerances` 简化，再用 compound 组合导出；实体数必须与输入一致。输出写临时文件后 `os.replace`，并重新读入验证实体数量、逐 solid 体积（相对容差 `1e-5`）与包围盒（相对尺寸容差 `1e-5`）同内存优化结果一致。输出路径必须**尚不存在**且不同于输入，拒绝覆盖已有文件；inspect 的 `--output` 仅允许 `.json`。
6. **partial 语义**：回退循环若达到迭代上限或某次几何重新分析抛异常，仍有候选特征未处理时，整体结果 `status="partial"`、`completed=false`，保留 `partial_reasons` 与 `diagnostics`（每个 solid 的 `iteration_limit`/`analysis_error`/`unprocessed_candidates` 等），已生成并通过写回校验的 STEP 仍输出；CLI 对 partial 返回退出码 3，调用方不得当成完整成功。几何重新分析异常不会误报为迭代上限。

所有被体积/包围盒/有效性/no-op/面存活/目标组残留等守卫拒绝的候选组，以及 partial 时未处理的候选组，都会写入摘要的 `skipped_features`（含 `reason`）；`removed_features`/`skipped_features` 每组还带 `face_ids`（对应 `solid_id` 内当前分析的 1-based 面 ID）、`center`、`max_radius`、`surface_types` 等定位信息，并在 `warnings` 中给出数量提示，不会静默当作成功删除。

## 7. 输出与限制

- 输出仅优化后的 STEP 和 stdout JSON 摘要，不写验证报告、不划网格、不调用 ANSYS。CLI 退出码：0 = succeeded，2 = rejected（参数/配置/几何/意外异常均输出单个 `{"status":"rejected","error":...}` JSON），3 = partial（输出有效但未完整处理）。
- 输出路径必须尚不存在且不同于输入；`inspect --output` 仅接受 `.json`，避免误覆盖 STEP 模型。每次写文件前清理输出目录中遗留的 `.simgeom_*` 临时文件（仅限保留前缀+`.step/.stp/.json.tmp` 后缀的正规文件，排除输入/目标），防止上次超时/强杀残留。输入含独立非 solid 拓扑（shell/面/线/点）时只优化并输出 solid，并在 `warnings` 中明确告警。
- STEP 工作单位显式设为 mm：读入时以 `xstep.cascade.unit=MM` 转换，导出时设置 `write.step.unit=MM`；`inspect.units` 报告 mm。当前只读 `.step/.stp`；不支持 Parasolid `.x_t`、`.scdoc`、`.prt` 直接输入。
- 不解析 Ansys `.wbpj/.mechdat` 中的载荷；保护区需要按 `inspect` 坐标/面 ID 手工填写。后续若需要可从 Ansys 工程读 named selections 或由脚本生成配置。
- 自动特征识别只覆盖文档列出的常见解析曲面；自由曲面小圆角、B 样条碎面不一定识别，识别后失败也会回退保留。
- 当前没有时间预算/进度上报：回退循环有迭代上限并通过 partial/diagnostics 报告未处理候选；进程级超时由上层主内核的 subprocess timeout 兜底（默认 300 s），超时强杀后残留的 `.simgeom_*` 临时文件会在下一次子技能运行前清理。
