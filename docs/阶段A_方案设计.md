# ANSYS 自动化仿真能力 · 阶段 A 方案设计

> 状态：**待确认**（阶段门禁，任务书 §5）。本文件确认前，不进入阶段 B，不做任何 ANSYS 环境探测、不装任何依赖。
> 约束来源：任务书 §0–§10。开源仅限自动化控制层（PyAnsys 系列，Apache-2.0/MIT）；求解器为本机 ANSYS 2025 R2（目录标识 `v252`）商业闭源，许可为本地 license server / lic 文件。
> 工作区现状：`G:\ANSYS仿真分析` 为空目录，STP 文件尚未提供（阶段 C 收到后按 §6 一次问全参数）。

---

## 1. 目标与范围

| 项 | 内容 | 验收口径 |
|---|---|---|
| P0-MAPDL 线 | 稳态热 / 瞬态热 / 稳态结构 / 瞬态结构 | 端到端跑通、脚本可复用、结果可读 |
| P0-Icepak 线 | 稳态散热仿真 | **独立子任务、独立验收**（§7）：导入 STP + 设边界 + 跑通稳态 + 一次成功运行记录 |
| P1 | Modal / Fluent / Explicit Dynamics | 能调用 + 一个最小算例 |
| P2 | 其余模块 | 仅登记 API 入口 |
| 几何链路 | STP → 可求解模型 | 至少打通一条（见 §3 独立验收） |
| 交付物 | Skill + scripts/ + README.md | 目录结构见 §5 |

## 2. 总体架构

```
                    STP (.step/.stp)
                          │
          ┌───────────────┴────────────────────┐
          ▼ (MAPDL 线，路线乙)                  ▼ (Icepak 独立线，互不依赖)
┌───────────────────────────┐      ┌───────────────────────────┐
│ 几何/网格层  PyMechanical  │      │ PyAEDT  (ansys-aedt-core) │
│  headless 导入 STEP       │      │  自带 STEP 导入            │
│  → 几何体检 → 网格        │      │  腔体/开孔/风扇/热源       │
│  → Named Selection       │      │  稳态求解 → 温度云图       │
│  → 导出 .dat/.cdb (中性APDL)│     └───────────┬───────────────┘
└────────────┬──────────────┘                  │
             ▼                                 ▼
┌───────────────────────────┐      ┌───────────────────────────┐
│ 求解层  PyMAPDL           │      │  各自独立报告               │
│  gRPC 连 ANSYS252.exe     │      │                            │
│  材料/BC ← YAML configs   │      │                            │
│  ANTYPE/SOLVE/收敛监控    │      │                            │
└────────────┬──────────────┘      │                            │
             ▼                     │                            │
┌──────────────────────────────────────────────────────────────┐
│ 报告层  scripts/core/report.py                                │
│  run_summary.json + Markdown 摘要；全文日志落盘 logs/          │
└──────────────────────────────────────────────────────────────┘
```

两条线共用 `scripts/core/`（探测/配置/报告/锁），求解层互不依赖，一方失败不影响另一方（§7）。

## 3. 几何链路决策（§4 独立验收点）

| 路线 | 依赖组件 | 许可增量 | headless 可靠性 | 结论 |
|---|---|---|---|---|
| 甲：PyGeometry + SpaceClaim/Discovery | Discovery/Geometry Service，第三方安装器**很可能未装** | 需 Discovery/SpaceClaim 许可，未知 | PyGeometry 较新、与安装器耦合 | 第二备选 |
| **乙：PyMechanical 导入 STEP → 网格 → 导出 .dat/.cdb → PyMAPDL** | Mechanical（自带 CAD Import） | 仅需 Mechanical 现有许可 | Mechanical 控制台/gRPC 模式官方支持 headless；产物是中性 APDL | **主选** |
| 丙：MAPDL 批处理调 SpaceClaim 脚本转中性格式 | SpaceClaim 独立安装 | 需 SpaceClaim 许可 | 走批处理钩子，链路脆 | 降级备选（乙失败时） |

**选定：路线乙为主。** 理由：
1. 全程无 GUI，PyMechanical 与 2025 R2 官方匹配，ACT 脚本 API 覆盖 STEP 导入、网格、Named Selection、求解文件导出；
2. 不新增许可依赖（复用 Mechanical 许可）；
3. 导出物 `.dat`（求解命令流，含网格与命名组件）/ `.cdb`（数据库）为中性格式，PyMAPDL 可精确复现执行，边界条件在 Python 层注入，可复用性最好。

**降级预案**：阶段 B 若实测 Mechanical headless CAD 导入失败（CAD Integration 组件缺失），降级路线丙（SpaceClaim 命令行脚本 STEP→ANF/CDB）；甲仅在 Discovery 确认可用时作为第二备选。阶段 B 只投入打通一条，不做多余验证。

**Icepak 不共用此链路**：PyAEDT 自带 STEP 导入（§4 明确要求）。

## 4. 各模块技术选型

| 模块 | 级别 | 几何/网格 | 求解栈 | 关键 APDL/配置 | 验收 |
|---|---|---|---|---|---|
| steady_thermal | P0 | PyMechanical | PyMAPDL | `ANTYPE,0`；SOLID70 系；`D` 恒温 / `SF` 对流 | 端到端 + 收敛 + 温度云图 |
| transient_thermal | P0 | 同上 | PyMAPDL | `ANTYPE,4`；DELTIM/KBC/OUTRES 参数化 | 端到端 + 时程曲线 |
| steady_struct | P0 | 同上 | PyMAPDL | `ANTYPE,0`；SOLID185/187；`D` 约束 / 面压力 | 端到端 + 应力/变形 |
| transient_struct | P0 | 同上 | PyMAPDL | `ANTYPE,4`（full）；阻尼/质量参数化 | 端到端 + 时程 |
| modal | P1 | 同上 | PyMAPDL | `ANTYPE,2` + Block Lanczos | 最小算例 |
| fluent | P1 | PyFluent 自带 meshing | PyFluent | 内置 tutorial 或 box 网格 | 能调用 + 最小算例 |
| explicit | P1 | Mechanical | LS-DYNA 接口 | 仅当许可含 dyna | 入口登记 + 尽力最小算例 |
| P2 其余 | P2 | — | — | `registry_p2.py` 登记 API 入口，不调试 | 登记文件存在 |
| icepak | P0 | PyAEDT STEP 导入 | PyAEDT + AEDT/Icepak | 独立目录 `scripts/icepak/` | §7 独立验收 |

**单位制约定（关键决策）**：几何保持 mm；求解采用一致单位制 **N–mm–tonne–s–K**。所有材料/边界在 YAML 中以 SI 输入，由 `scripts/core/units.py` 统一换算，换算表附自测用例并在报告中显式标注换算值（防单位错是 ANSYS 脚本最高频事故源）。

## 5. 目录结构与接口设计（对应交付物 §9）

```
ansys-automation/
  SKILL.md                     触发条件、调用方式、参数说明
  docs/
    阶段A_方案设计.md           （本文件）
    阶段B_环境实测报告.md       （阶段 B 产出）
    阶段C_仿真报告_*.md         （每模块一份）
  scripts/
    core/
      probe_env.py             §2 五项探测，输出探测表 + 报告
      config_loader.py         YAML 加载与字段校验（含"默认值需复核"标记收集）
      units.py                 SI ↔ N-mm-t-s-K 换算（含自测）
      geo_check.py             几何体检：单位/实体数/缝隙干涉线索/小圆角螺孔等可简化特征
      report.py                run_summary.json + Markdown 摘要生成
      solver_lock.py           求解互斥文件锁（防多子智能体抢占许可）
      logging_setup.py         统一日志：控制台摘要 + logs/ 全文
    mapdl/
      _common.py               MAPDL 启动/读 dat / BC 注入 / 后处理 共用层
      steady_thermal.py
      steady_struct.py
      transient_thermal.py
      transient_struct.py
    icepak/
      probe_aedt.py            AEDT + Icepak 许可独立探测
      steady_thermal.py        PyAEDT 独立线
    p1/
      modal.py
      fluent_smoke.py
      explicit_smoke.py
      registry_p2.py
  configs/                     每模块一份 YAML 模板，字段注释标默认值
  logs/                        <阶段>/<模块>_<时间戳>.log + run_summary.json
  README.md                    环境要求、调用示例、已知坑（含几何链路耗时与失败点记录）
```

**统一 CLI 约定**：每个仿真脚本 `--config <yaml> [--step <file>] [--out-dir <dir>]`；退出码 `0` 成功 / `1` 可重试失败 / `2` 致命失败。

## 6. 参数化设计与 §6 参数采集表

YAML 示例（稳态热模板节选，全部字段带注释；未由用户指定的项填默认值并在报告标注「默认值，需复核」）：

```yaml
module: mapdl_steady_thermal
geometry:
  step_file: input/part.stp     # 体检报告核对单位（bbox 尺寸量级）
mesh:
  global_size_mm: 2.0           # 默认值，需复核
  refinements: []               # [{selection: {...}, size_mm: 0.5}]
materials:
  - bodies: [ALL]
    source: library             # library 或 user_values（用户给数值）
    name: "Aluminum Alloy"      # 牌号；user_values 时逐项给 k/E/ν/ρ/cp
boundary_conditions:
  fixed_temperature: [{selection: {by: bbox, z_min: 10.0}, value_c: 60}]
  convection: [{selection: {by: area_gt, value_mm2: 200}, h_w_m2k: 10, ambient_c: 22}]
  heat_flux: []                 # [{selection: ..., q_w_m2: ...}]
  structural:                   # 仅结构模块生效
    fixed: [{selection: ...}]
    pressure: [{selection: ..., value_mpa: ...}]
    contact_pairs: []           # 用户指定接触对；未指定默认绑定
solver:
  convergence: default          # 默认收敛准则，需复核
outputs:
  - maxmin_summary              # 极值表
  - contour_png                 # 云图 PNG
  - history_csv                 # 瞬态时程 CSV
```

**面选择语法**（STP 无命名选择，按规则定位，体检报告列候选面供复核）：
`{by: bbox, x_min/x_max/y_min/y_max/z_min/z_max}`、`{by: area_gt, value_mm2}`、`{by: normal, n: [nx,ny,nz], tol_deg}`、`{by: face_id, ids: [...]}`。

**收到 STP 后一次问全的采集表（§6，预告模板，届时发用户填写）**：

| 类别 | 待定项 |
|---|---|
| 材料 | 牌号 + 物性来源（库内 / 用户给数值） |
| 热边界 | 温度 / 对流系数与环境温 / 热流密度 / 作用面 |
| 结构边界 | 固定约束 / 载荷大小方向作用面 / 时间历程 / 接触对 |
| 求解 | 求解类型 / 时间步长与载荷步 / 收敛准则 / 输出间隔 / 结果提取项 |

## 7. 异常处理与日志纪律（落实 §10）

1. **统一 runner**：所有异常 → 完整 traceback 落 `logs/`；控制台只回传摘要（错误码、许可 feature 名、收敛结论、关键 WARNING）。
2. **重试上限 2**：重试前必须先读根因；第 2 次失败即停，报告根因，不换思路硬试。
3. **严禁静默吞错**：许可 checkout 失败、几何导入失败、网格失败一律 fail-fast 并回传具体错误；代码中禁止 `except: pass`。
4. **收敛监控**：MAPDL 求解输出逐行解析 ERROR/WARNING 与收敛残差，摘要进报告。
5. **求解互斥**：`solver_lock.py` 文件锁，防止多子智能体在同一 ANSYS 许可上并发求解（§8）。
6. **运行目录隔离**：工作区路径含中文（`G:\ANSYS仿真分析`），ANSYS 对非 ASCII 路径偶发故障 → 求解在 ASCII 运行目录（如 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work`）执行，输入复制过去、结果回拷。

## 8. 子智能体并行边界（落实 §8）

- **可并行**：模块 API 探测、依赖安装、脚本编写、文档整理、Icepak 独立线（独立子智能体 + 独立目录）。
- **不可并行**：同一许可上的求解（用 `solver_lock` 串行化）、同一几何中间文件的修改（中间文件只读共享）。
- 每个子智能体只负责一个模块的文件，禁止跨模块改代码；阶段 C 每次只推进一个模块，完成即汇报。

## 9. 阶段 B 执行计划（预告，确认后才执行）

按任务书 §2 五项探测逐项实测，缺一项即报告、不绕过：

1. 安装根目录：`ANSYSLMD_LICENSE_FILE` 环境变量 → 注册表 `HKLM\SOFTWARE\ANSYS, Inc.` → 各盘 `*/ANSYS Inc/v252` 常见位置；并枚举 `v252` 子目录（第三方安装器可能缺组件）。
2. 求解器 exe 存在性：`ANSYS252.exe`、`runwb2.exe`、`ansysedt.exe`，及 Mechanical/Fluent 可执行体。
3. **许可真实 checkout**（不看目录猜）：MAPDL、Mechanical、Icepak(AEDT) 必测，失败回传 feature 名与错误码。
4. Python 环境：版本（目标 3.10–3.12）、venv 位置、已装 ansys-* 包版本。
5. PyAnsys 可装版本与 2025 R2 匹配性：以 pip 实装为准，装完必须完成一次真实连接。

产出 `docs/阶段B_环境实测报告.md`（结果表 + 失败项明细），**停下等确认**后再进冒烟与阶段 C。

## 10. 风险清单与已知坑（阶段 B/C 重点盯防）

| # | 风险 | 对策 |
|---|---|---|
| 1 | 第三方安装器组件不全（缺 SpaceClaim/AEDT/Discovery 等） | 阶段 B 枚举 v252 目录逐 exe 实测，缺啥报啥 |
| 2 | 许可 feature 缺失（Icepak/LS-DYNA/Fluent 高发） | 真实 checkout，回传 feature + 错误码；按 §0 不找开源替代 |
| 3 | 中文路径 | ASCII 运行目录（§7-6） |
| 4 | Mechanical headless STEP 导入依赖 CAD Integration 组件 | 实测；失败降级路线丙 |
| 5 | STP 无命名选择，面定位易错 | 规则选择 + 体检报告候选面复核后才开始网格（§10/阶段C前置） |
| 6 | 单位换算错误 | units.py 带自测，报告标注换算值 |
| 7 | PyAnsys 版本与 v252 兼容矩阵 | 以 pip 实装 + 真实连接为准 |
| 8 | gRPC 端口占用/防火墙 | 固定端口 + 预检 |
| 9 | Embedded PyMechanical 与本机 Python 版本强耦合 | 优先 console/gRPC 模式，不依赖 pythonnet |

## 11. SKILL.md 设计草案

- 名称：`ansys-auto`（工作区 Skill，根目录即 `ansys-automation/`）。
- 触发：请求含 ANSYS / MAPDL / 热仿真 / 结构仿真 / 模态 / Icepak / Fluent / STP 仿真等。
- 入口命令：
  - 环境探测：`python scripts/core/probe_env.py`
  - 仿真：`python scripts/mapdl/steady_thermal.py --config configs/mapdl_steady_thermal.yaml --step <file>`
  - Icepak：`python scripts/icepak/steady_thermal.py --config configs/icepak_steady.yaml`
- 内置纪律：阶段门禁、§6 参数一次问全、重试上限、摘要回传。

## 12. 待确认清单（一次列出，请随方案确认一并拍板）

1. **几何链路**：主选乙（PyMechanical），降级丙（SpaceClaim 命令行）——是否同意？
2. **Python 环境**：在 `ansys-automation/.venv` 建虚拟环境（需 Python 3.10–3.12；本机若无合用版本则装 3.12）——是否同意？
3. **求解运行目录**：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work`（ASCII）——是否同意？
4. **阶段 C 首个模块**：默认从稳态热开始——是否同意？
5. **Icepak 验收条件**（功率/环境温度等）可后置到阶段 C 的 §6 表，暂不阻塞——是否同意？

---

**本文件即阶段 A 交付物。确认后进入阶段 B（环境探测 → 装依赖 → 冒烟测试），阶段 B 报告后再次停下等确认。**
