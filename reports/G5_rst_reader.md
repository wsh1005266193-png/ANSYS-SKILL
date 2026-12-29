# G5 独立 RST 离线后处理读取器（Lane Q，无求解器）

- 日期：2026-12-17（Asia/Shanghai）
- 范围：离线读取 ANSYS 二进制 `.rst` 结果文件——列结果集、提取节点位移最大幅值、等效应力极值（区分节点平均场与单元未平均场）、基本模型/材料元数据；**不启动 ANSYS/MAPDL/Workbench，不申请求解租约，不修改任何 RST**。
- 结论：**通过（离线读取能力已验证；非求解、非生产后处理全功能）**。本机已安装的 `ansys-mapdl-reader 0.56.0` 可离线解析真实 ANSYS 2025 R2 v252 的 `file.rst`，5 个静力基准文件的位移最大值、节点平均等效应力最大值与既有 Workbench/Mechanical 回读一致；应力最小值的差异已定位并明确记录（见 §4）。
- 新增文件（未改动任何既有源码、测试、共享导出或其它 lane 的报告）：
  - `src/cae_auto/post/__init__.py`
  - `src/cae_auto/post/rst_reader.py`
  - `tests/unit/test_rst_reader.py`
  - `reports/G5_rst_reader.md`
  - `reports/G5_rst_reader_crosscheck.json`
  - `reports/G5_rst_reader_unit_tests.txt`
- 原始证据目录（不在工作区，未复制大文件）：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/q_rst_reader_r01`

## 1. 结论与实测环境

- 包：`ansys-mapdl-reader 0.56.0`（`G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Lib\site-packages\ansys\mapdl\reader`），真实入口为 `from ansys.mapdl.reader.rst import Result`；顶层 `ansys.mapdl.reader` 不导出 `Result`/`Rst`，且 `Rst` 类名不存在，须使用 `rst.Result`。
- 环境：Python 3.12.10（`G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe`），Windows；`PYTHONUTF8=1`、`PYTHONPATH=G:\杂活儿\CAE-AUTO\src`。
- 5 个静力 RST 全部离线读取成功（详见 §3）：`cantilever_static r04/r05`、`rectangular_cantilever m1p0_r01/m1p5_r01/m2p0_r01`，大小 1.51–16.91 MB；另成功列出 `modal_random r01` 的 6 集模态 RST 与 2 集随机振动 RST（仅原始数组，不做 PSD/1σ/模态归一化解释，见 §6）。
- 读取期间未启动任何 ANSYS 进程、未访问许可证、未联网；所有 RST 读取前后文件大小、mtime、SHA-256 不变（`unchanged_after_reads=True` 5/5）。
- 未使用 `ansys-dpf-core`（G0 记录其未安装/未验证）；本任务不需要 DPF 备选。

## 2. 模块接口与实现要点

文件：`src/cae_auto/post/rst_reader.py`，`__init__.py` 显式导出；包导入不加载 ansys 库（`_import_result_class()` 懒加载），缺少依赖时抛出带安装提示的 `RstReadError`。

### 2.1 公开接口

| 函数 | 用途 | 加载策略 |
|---|---|---|
| `list_result_sets(path)` | 仅读头部表列出结果集（0-based `set_index`、load_step、substep、time_or_frequency、dofs、可用结果码） | `read_mesh=False, parse_vtk=False` |
| `read_model_metadata(path, include_mesh=True, include_materials=True)` | 标题、单位、文件版本、节点/单元/类型/材料 ID、节点/单元编号范围、包围盒、节点/单元组件、材料属性表 | `parse_vtk=False`；`include_mesh=False` 时完全不加载网格 |
| `extract_nodal_displacement_max(path, set_index=0)` | 节点位移三向量幅值极值（最大值/节点/向量、最小值、有效与跳过节点数） | `read_mesh=True, parse_vtk=False` |
| `extract_equivalent_stress_extrema(path, set_index=0, field="nodal" \| "element")` | von Mises 等效应力极值；`nodal` 为跨单元分量平均后的节点场，`element` 为未平均的单元应力节点记录 | `nodal` 需 `parse_vtk=True`（reader 用 VTK cell 邻接做节点平均）；`element` 用 `parse_vtk=False` |
| `summarize_rst(path, set_index=0, stress_field="nodal", ...)` | 一次打开汇总：元数据 + 单个结果集 + 位移 + 应力；`include_* = False` 可显式跳过字段 | 仅当包含节点应力时才 `parse_vtk=True` |
| 纯函数 `equivalent_stress(components)` | 6 分量 `(SX,SY,SZ,SXY,SYZ,SXZ)` → von Mises | 无 I/O，可单测 |
| 纯函数 `displacement_magnitude(vectors, dofs)` | 仅取 UX/UY/UZ 平移自由度求幅值；忽略转动自由度；纯温度 NSL 报 `RstFieldError` | 无 I/O |
| `summarize_displacement` / `summarize_nodal_stress` / `summarize_element_stress` | 对数组求极值并统计 NaN/Inf 跳过数量，返回 JSON 可序列化 dict | 无 I/O，可单测 |

所有返回值为普通 Python dict/list/float/int/str，可直接 `json.dumps`，不含 numpy 标量；错误类型为 `RstReadError` / `RstFormatError` / `RstFieldError`。

调用示例：

```python
from cae_auto.post import summarize_rst, extract_equivalent_stress_extrema

rst_path = r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/cantilever_static/r04/proj/proj_files/dp0/SYS/MECH/file.rst"
s = summarize_rst(rst_path, stress_field="nodal")
s["nodal_displacement"]["max_magnitude"]          # 8.967043812650903e-05 (m for this run)
s["equivalent_stress"]["max_equivalent_stress"]  # 89603626.88184057 (Pa for this run, nodal-averaged)
elem = extract_equivalent_stress_extrema(rst_path, field="element")
elem["max_equivalent_stress"]                    # 97009505.24892008 (unaveraged element-nodal record)
```

### 2.2 场定义（关键，避免混用）

- **节点场 `nodal`**：先对共享节点的各单元 6 个应力分量求平均，再由平均后的分量计算 von Mises（即 `von Mises(avg(S))`）。SOLID186 的 RST ENS 只在角节点写应力，中节点行为 NaN 并被跳过计数（例如 r04：5910 行中 1728 行有效、4182 行跳过）。
- **单元场 `element`**：对每条单元应力节点记录的 6 分量先算 von Mises（未跨单元平均，等价于 PRESOL 的单元值）；全 NaN 记录（如无应力的 SURF154 表面单元）跳过并计数。对壳单元顶层/底层行数多于节点数的情况，保留 `stress_node_index`，`node_id` 可为 `null`。
- **位移幅值**：`sqrt(UX²+UY²+UZ²)`，只取 `result_dof()` 中标注为 UX/UY/UZ 的列；转动自由度不参与；含 NaN 的行跳过计数，全部非有限则报错。
- **单位**：不做换算，值为 RST 的一致求解器单位。本报告 5 个基准为 SI（m、Pa、kg/m³）；元数据中 `system_units="User Defined"`，r04 节点坐标包围盒为 `[-0.050000000750, -0.009999999776, ~0] .. [0, 0, 0.01250000019]` m（即 50×10×12.5 mm），与几何盘点一致。

### 2.3 避免无谓加载

- 仅列结果集：r05 热启动约 `1.20 ms`（冷启动首次调用含懒加载约 `0.98 s`）；m1p0（16.9 MB）约 `2.78 ms`。
- 仅元数据不加载网格：r04 `0.83 ms`、m1p0 `2.42 ms`；加载网格但不建 VTK：r04 `7.7 ms`、m1p0 `73.7 ms`。
- 位移最大值：r04 `7.2 ms`、m1p0 `75.0 ms`。
- 等效应力：r04 节点场 `12.6 ms`、单元场 `34.4 ms`；m1p0 节点场 `123.6 ms`、单元场 `449.3 ms`（reader 的单元场需要遍历全部单元应力块）。
- 一次打开汇总 `summarize_rst`：r04 `13.9 ms`、m1p0 `141.9 ms`。所有时间来自探针脚本单次测量，仅用于量级证明，不是性能保证。

## 3. 真实 RST 与既有 Workbench/Mechanical 回读交叉核对

Workbench 对照值来自各运行目录既有 `results.json` 的 `max_total_deformation` / `max_equivalent_stress` / `stress_min`（单位 m、Pa），并与 `results_after_update.json` 的 `value_TotalDeformation` / `value_EquivalentStress` 核对；5/5 个运行的 `results_after_update.json` 与 `results.json` 三项数值相对差均 `< 1e-12`。

| 运行 | RST 字节 | 节点 / 单元 | 读取位移最大值 (m) | Workbench TotalDeformation 最大 (m) | 相对差 | 节点平均 Eqv 最大 (Pa) | 相对差 | 节点平均 Eqv 最小 (Pa) | Workbench Eqv 最小 (Pa) | 单元未平均 Eqv 最大 (Pa) | 相对节点最大 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| r04 | 1,507,328 | 5,910 / 885 | 8.9670438127e-05 | 8.9670438139e-05 | 1.41e-10 | 89603626.881840572 | 4.99e-16 | 60935.319935 | 11964.119416 | 97009505.248920083 | +8.27% |
| r05 | 1,507,328 | 5,910 / 885 | 2.5705342039e-04 | 2.5705342133e-04 | 3.66e-09 | 90766543.565123454 | 0.00e+00 | 58331.564555 | 18829.290677 | 95753425.683771476 | +5.49% |
| m1p0 | 16,908,288 | 65,481 / 14,544 | 9.2495379951e-06 | 9.2495379489e-06 | 5.00e-09 | 5185074.888230009 | 5.39e-16 | 11957.004910 | 11957.004910 | 5185074.888230009 | 0.00% |
| m1p5 | 5,373,952 | 20,727 / 4,352 | 9.2474893036e-06 | 9.2474891784e-06 | 1.35e-08 | 4497760.943123880 | 0.00e+00 | 46369.168003 | 20944.312725 | 4497760.943123880 | 0.00% |
| m2p0 | 2,490,368 | 9,233 / 1,836 | 9.2452283926e-06 | 9.2452281993e-06 | 2.09e-08 | 4079094.429579596 | 2.28e-16 | 29245.161381 | 18806.839398 | 4079094.429579596 | 0.00% |

补充细节：

- **位移最大值**：全部节点有限、无跳过；最大值节点：r04/r05 为 923，m1p0 为 14664，m1p5 为 4433，m2p0 为 1817；最小幅值均为 `0.0`，与 `results.json` 的 `deformation_min="0 [m]"` 一致。与 Workbench 的相对差 `1.4e-10 – 2.1e-8`，处于 RST 单/双精度存储舍入量级（reader 返回 float64，但 RST 数据精度明显低于 Mechanical 内部双精度回读），不是算法错误。
- **节点平均 Eqv 最大值**：5/5 与 Workbench `max_equivalent_stress` 一致到 `≤ 5.4e-16` 相对差（实质为浮点末位）；位置：r04/r05 节点 494，m1p0 节点 14369，m1p5 节点 4308，m2p0 节点 1821。
- **节点平均 Eqv 最小值**：仅 m1p0 与 Workbench 一致（相对差 `1.52e-16`），其余 4 个运行 Workbench 最小值明显更低，差异见 §4。
- **单元未平均 Eqv 最大值**：r04 `97,009,505.25 Pa`（单元 425 / 节点 529 / 应力节点行 7）、r05 `95,753,425.68 Pa`（单元 425 / 节点 529 / 行 7）；m1p0/m1p5/m2p0 的最大值与节点平均最大值相等。单元最小值：r04 `60,935.32 Pa`（单元 730 / 节点 485 / 行 6），r05 `58,331.56 Pa`（单元 726 / 节点 948 / 行 6），m1p0 `11,247.77 Pa`（单元 13686 / 节点 16472），m1p5 `44,606.36 Pa`（单元 28 / 节点 4998），m2p0 `19,890.65 Pa`（单元 1725 / 节点 2057）。
- **有效样本计数**（用于发现静默丢失）：
  - r04/r05：节点应力 1728 有效 / 4182 跳过；单元应力 6800 有效 / 140 跳过，885 个单元中 850 个有有效应力（其余 35 个为全 NaN 的 SURF154）。
  - m1p0：节点 17069 有效 / 48412 跳过；单元 115200 有效 / 576 跳过，元素有效 14400 / 14544。
  - m1p5：节点 5508 有效 / 15219 跳过；单元 34304 有效 / 256 跳过，有效单元 4288 / 4352。
  - m2p0：节点 2499 有效 / 6734 跳过；单元 14400 有效 / 144 跳过，有效单元 1800 / 1836。

## 4. 差值归因：节点/单元场平均差异与 Mechanical `Minimum`

1. **为什么 `element` 最大值不等于 Workbench 的 `Equivalent Stress` 最大值**：r04/r05 的最大应力位于多单元共享节点，单元未平均峰值（r04 97.01 MPa、r05 95.75 MPa）在节点平均后被削平为 89.60 MPa / 90.77 MPa，分别比节点平均最大值高 8.27% / 5.49%。Workbench 的 `AddEquivalentStress()` 最大值为节点平均后的值（与我们的 `nodal` 场一致到 `≤5.4e-16`），不是单元未平均峰值。m1p0/m1p5/m2p0 的最大点恰好由单一单元主导或相邻贡献相等，因此两种定义数值相同。**报告/验收若需要与 Mechanical 默认 EquivalentStress 对齐，应使用 `field="nodal"`；若关心峰值不平均的单元应力，必须单独声明使用 `field="element"`。**
2. **Mechanical `Minimum` 与 RST 角节点最小值不一致**：r04 Mechanical 11,964.12 Pa vs RST 节点平均 60,935.32 Pa（差 4.09×）；r05 18,829.29 vs 58,331.56（2.10×）；m1p5 20,944.31 vs 46,369.17（1.21×）；m2p0 18,806.84 vs 29,245.16（0.555×）；仅 m1p0 精确一致（11,957.004910 Pa，相对差 `1.52e-16`）。RST 的 `element` 字段最小值也等于节点平均最小值（r04/r05）或更低/更高，均不等于 Mechanical 最小值（m1p0 的 `element` 最小值为 11,247.77 Pa，也不等于 11,957.00 Pa）。
3. **证据边界**：`ansys-mapdl-reader` 的 `_nodstr` 说明 SOLID186 等高阶单元 RST ENS 只输出角节点（`nodstr=8`），中节点不写应力（r04 中 4182/5910 行 NaN）。因此 Mechanical 的 `Minimum` 很可能来自 RST ENS 之外的结果采样/插值位置（例如中节点或内部积分点/表面采样）——这是**推测**，本轮没有启动 Mechanical 去定位该最小值位置（按 lane 约束不启动求解器）。可以确定的是：**不能把 Workbench 的 `Minimum` 当作 RST 角节点最小值；RST 读取器应同时报告 `nodal` 与 `element` 定义及各自的最小值，并明确差值。** 最大值 5/5 一致是当前最可靠的交叉校验锚点。

## 5. 模型/材料元数据交叉核对

- 所有 5 个 RST：`title="proj--Static Structural"`，`system_units="User Defined"`，`verstring="25.2"`，`reader_version=25.2`，`nsets=1`，`dofs=["UX","UY","UZ"]`，`time_or_frequency=1.0`，`solution_info.timfrq=1.0`。
- 网格元数据：r04/r05 `5910` 节点、`885` 单元（ANSYS 类型 `154,186`，即 `SURF154` 与 `SOLID186`），节点 ID 1..5910，单元 ID 1..2395（**不连续**，切不可用单元 ID 当数组下标）；m1p0 `65481` 节点 / `14544` 单元（单元 ID 1..19632），m1p5 `20727` / `4352`（ID 1..6624），m2p0 `9233` / `1836`（ID 1..3108）；节点组件均为 `_FIXEDSU`，无单元组件；使用的材料 ID 为 1（实体）与 2（表面单元）。
- 材料表来自 `rst.materials`（`materials["1"]`）：
  - r04：`EX=2.0e11 Pa`、`NUXY=0.30`、`DENS=7850`；`results.json` 记录 `material_mode=model_default_unmodified`（无 material 字典），与默认结构钢一致。
  - r05：`EX=7.0e10 Pa`、`NUXY=0.33`、`DENS=2700`；与 `results.json` 的 `material`（`requested_label="AL-LIKE-E70"`、E=70 GPa、ν=0.33、ρ=2700）逐项相对差 `<1e-12` 吻合，证明工程内就地覆盖材料确实写入到了求解 RST。
  - m1p0/m1p5/m2p0：`EX=2.1e11 Pa`、`NUXY=0.30`、`DENS=7850`，与各自 `results.json` 的 `material` 字典逐项吻合。
- r05 位移最大值 `2.5705342133e-4 m`、r04 `8.9670438139e-5 m` 与报告中材料敏感性比值 `2.86665×` 复核一致。

## 6. 多集/非静力结果与失败路径

- **模态 RST**（`benchmarks\modal_random\r01\proj\proj_files\dp0\SYS-1\MECH\file.rst`）：`list_result_sets` 返回 6 集，`time_or_frequency` 为 `723.72 … 9433.78`（模态频率列，RST 原值）；`extract_nodal_displacement_max(set_index=0)` 返回原始特征向量 NSL 最大幅值 `10.395651`（**非物理静力位移**）。`nodal`/`element` 应力也能读出数值（如集合 0 节点最大 `4.6719e12`、单元最大 `5.7092e12`），但量纲/归一化依赖模态求解设置，本读取器不做物理解释。辅助函数是“按集返回原始数值”，调用方须按分析类型解释。
- **随机振动 RST**（`...\dp0\SYS\MECH\file.rst`）：`list_result_sets` 返回 2 集（时间列均为 `0.0`，load_step 2/3）。集合 0 应力读取抛出 `RstFieldError`，底层信息为 `ValueError: No element solution in result set 1 / Try running with "MXPAND,,,,YES"`（被包装为带 set 上下文的域错误，不崩溃）；集合 1 位移最大幅值 `4.8901565e-6`、节点平均等效应力最大 `6,472,736.35`、最小 `1,469.10`——仅原始逐集数值，**不**宣称为 1σ/PSD 物理结果。
- **纯温度 NSL**：`dofs=["TEMP"]` 时 `displacement_magnitude` 抛 `RstFieldError`（“does not contain UX/UY/UZ”），不会把温度当位移；单测覆盖。
- **路径/参数错误**：缺失文件 `FileNotFoundError`；非 `.rst` 后缀 `ValueError`；非法 `field="gauss"` 在打开前抛 `ValueError`；越界 `set_index` 抛 `IndexError`；缺失 NSL/ENS 抛 `RstFieldError` 并列出可用结果码；第三方读取异常包装为 `RstReadError` 并带路径上下文。

## 7. 只读安全与第三方库坑（实测）

1. **只读文件限制（关键）**：`ansys-mapdl-reader 0.56.0` 的 Cython 文件层 `AnsysFile` 以可写模式打开 RST；对写保护（`chmod 444`）的副本直接调用 `Result()`，独立子进程日志显示 `READ_ERROR error error('required argument is not an integer')`（误导性的头部解析错误，退出码 0），且在早先一次探索循环中进程以 `-1073741819 (0xC0000005)` 终止。因此 `rst_reader` 在调用第三方 reader **之前** 检查 `st_mode & S_IWRITE` 与 `os.access(W_OK)`，只读文件直接抛 `RstReadError` 并提示“复制到可写位置再读副本”；不会把只读文件交给 Cython reader。`verify_module.py` 实测：可写副本读取成功、哈希不变；写保护后 `readonly_rejected_cleanly=True` 且哈希不变。
2. **不要显式调用 `rst._cfile.close()`**：在 0.56.0 中显式 close 后 C++ 析构会再次 close，导致进程退出时堆损坏；受控探针 `close_probe.py` 记录 `exit_code=-1073740940 (0xC0000374)`（标准输出已打印 `closed_explicitly` 后才崩）。模块只让 `Result` 正常离开作用域释放句柄，未调用私有 close；集成方也不要对 reader 对象显式 close。
3. **只读读取不改文件**：对 5 个原始 RST 统计读取前后 `size`、`st_mtime_ns`、`SHA-256` 全部一致；r04 SHA-256 `18218869…3f5ff7c`，r05 `6a0dd0…e33206e`，m1p0 `a98028…681c313a`，m1p5 `1376c5…4a412222`，m2p0 `e86fce…93a93e3`（完整值见 JSON 报告）。**前提是文件对当前用户可写（仅权限要求，helper 不写字节）**；归档只读件请先复制到可写临时路径。
4. **PyVista 警告**：节点应力路径会触发 `PyVistaDeprecationWarning: UnstructuredGrid.offset is deprecated`（`ansys/mapdl/reader/misc.py:55`），只是第三方弃用警告，不影响结果；若日志门禁严格可在调用方抑制该警告，本模块未全局过滤警告。
5. **私有属性依赖**：步骤/子步来自 `rst._resultheader["ls_table"]`、材料来自 `rst.materials`；已在 0.56.0 + v252 实测。升级 reader 后应重跑真实 RST 回归（`tests/unit/test_rst_reader.py` 的 3 个真实文件测试在文件存在时自动执行）。

## 8. 测试与命令

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
$py='G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe'

# 新增测试（含 3 个真实 RST 回归，文件缺失时自动 skip）
& $py -m pytest tests\unit\test_rst_reader.py -q -p no:cacheprovider
# 28 passed, 2 warnings in 1.11s

# 全套单元回归（含其它 lane 的并发新增测试）
& $py -m pytest tests\unit -q -p no:cacheprovider
# 692 passed, 2 warnings in 1.98s

# 真实 RST 离线交叉核对（不启动求解器）
& $py 'G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/q_rst_reader_r01/verify_module.py'
# exit 0；摘要见 reports/G5_rst_reader_crosscheck.json 与 probe 目录 verify_module.log
```

- `tests/unit/test_rst_reader.py` 覆盖：von Mises 单轴/静水压/纯剪/一般三轴/空数组/NaN/非法形状；位移幅值只取平移自由度、NaN 传播、纯温度 DOF 拒绝；节点/单元场极值、并列确定性、全 NaN、坏形状、单元块多于节点数；fake `Result` 校验 `read_mesh`/`parse_vtk` 加载标志、元数据、`set_index` 类型/越界、缺 NSL/ENS、异常包装、JSON 可序列化；只读文件在导入 reader 之前被拒绝（注入哨兵确认未调用 `_import_result_class`）；3 个真实文件回归（r04 全字段、r05 材料与位移、m1p0 细网格 16.9 MB）。
- 原始证据：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/q_rst_reader_r01/` 下 `verify_module.log`、`crosscheck_results.json`（含所有原始数值与计时）、`pytest_rst_reader.log`、`pytest_unit_all.log`、`readonly_direct_probe.log`、`close_probe.log` 及独立探针脚本。

## 9. 限制与集成说明

- **单位不换算**：调用方需保证 RST 的一致单位制；本基准为 m/Pa，不要把数值直接当其它单位。
- **节点场只覆盖 SOLID186 角节点**：中节点 NaN 被跳过；对需要全节点平滑场的场景应使用 `element` 场或明确声明仅角节点。层状壳/高阶单元单元块行数可能大于节点数，`node_id` 可能为 `null`，用 `element_id + stress_node_index` 定位。
- **Mechanical `Minimum` 不可直接由 RST 复现**（4/5 差异）；`Maximum` 与节点平均场一致到浮点末位。若交付报告必须给“Mechanical Equivalent Stress Minimum”，应从 Mechanical 回读值引用并标注其评估位置未知，或仅报告 RST 角节点最小值并注明差异；绝不能用 RST 最小值冒充 Mechanical 最小值。
- **只读归档件**：由于第三方库要求写权限，先复制到可写路径（如 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/...`）再读；helper 不写原 RST，但会拒绝只读属性文件。
- **未验证范围**：未验证其它 ANSYS 版本/压缩 RST（reader 对压缩 RST 有 `/FCOMP,RST,0` 提示）、未验证分布式 RST、未实现通用热/疲劳/接触/支反力/1σ 统计提取；模态/随机振动仅原始数组读取。`ansys-dpf-core` 未安装，作为备选方案未实装；当前无需 DPF。
- **无求解器声明**：本 lane 全程未启动 ANSYS/Workbench/MAPDL、未申请 `SolverLease`、未产出任何新求解数值；报告中的数值全部来自既有真实运行 RST 与既有 `results.json`/`results_after_update.json` 的离线读取和比对。
