# G2 螺钉/螺栓连接建模可行性（LANE K）：Mechanical v252 API 与梁等效原型

- 日期：2026-12-17（Asia/Shanghai）
- 环境：本机第三方整合 ANSYS 2025 R2 v252；全部真实 Workbench/Mechanical 启动均经 `cae_auto.ansys.run_workbench_mechanical_batch`（共享 `SolverLease` `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock`），从未直接启动 `RunWB2.exe`。
- 结论：**可行，且已完成真实求解验证**。v252 的公开 ACT API 用 `Model.Connections.AddBeam()`（不是 `AddBeamConnection`）创建 `Beam` 连接；把参考/移动端分别指到两个面对面的几何面（默认 Rigid 刚性连接），或用 RemotePoint（可设 Deformable/Rigid）挂在面上再连到 Beam，均可脚本化、可求解、可在 Workbench `Update` 后持久化并回读。两根带 20 mm 间隙的 10×10×40 mm 钢杆，经半径 3 mm 的圆截面钢梁传递 1000 N 轴力：直接刚性连接最大总变形 `7.491407e-6 m`（与串联解析估计 `7.536777e-6 m` 差 `-0.602%`），支反力 X=`-999.99999983 N`；RemotePoint Deformable 方案最大总变形 `7.523987e-6 m`（差 `-0.170%`），支反力 X=`-1000.00000428 N`；两方案 `Update` 后 `Solution Status=Done` 且 Beam 连接仍在树中。原生 `Analysis.AddBoltPretension()` 绑定到 Beam 的路径（`InternalObject.GeometryDefineBy=19`、`BeamConnectionSelection=beam.ObjectId`）也完成了真实求解与持久化：两端固定、梁预紧 1000 N 时两端支反力分别为 `-1000.00000329 N` 与 `+1000.00000020 N`，`Update` 后 `Bolt Pretension` 子对象仍在且 `Preload=[1000 [N]]`。
- 边界：这是**线性梁等效/紧固件等效**，不是螺纹接触、螺栓杆实体、被连接件接触面压紧、摩擦/滑移或非线性预紧分析；螺钉位置→孔/面的解析尚未实现；原型从显式面 ID 出发。`SpotWeld`、`Joint`、`Spring` 只做了 API 映射，未做完整求解验证（其中 Spring 的 RemotePoint 赋值失败）。

## 1. 交付文件

| 路径 | 内容 |
|---|---|
| [`src/cae_auto/ansys/mechanical_bolts.py`](<G:/杂活儿/CAE-AUTO/src/cae_auto/ansys/mechanical_bolts.py>) | 新增隔离原型：`BeamBoltEquivalent` / `MechanicalBoltStaticSetup` / `beam_cross_section_area_m2` / `beam_axial_stiffness_N_per_m` / `render_mechanical_bolts_static_setup` / `render_mechanical_bolts_readback`。未改动任何既有共享模块或 `__init__.py`。 |
| [`tests/unit/test_mechanical_bolts.py`](<G:/杂活儿/CAE-AUTO/tests/unit/test_mechanical_bolts.py>) | 59 个离线单测：梁面积/轴向刚度/串联解析、全部非法输入边界、载荷 payload、模板 ASCII/可编译/占位符/payload 往返。 |
| [`reports/G2_bolts_api_probe01.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_probe01.py>) | 真实 ACT 只读/建对象探针（`finalize_update=False`，不求解）：Connections 树、Beam/Joint/Spring/SpotWeld/RemotePoint/BoltPretension 映射。 |
| [`reports/G2_bolts_api_probe02.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_probe02.py>) | 独立于原型的两杆间隙拉伸 Beam 求解探针（direct 模式，含 `Update` 后回读）。 |
| [`reports/G2_bolts_api_verify.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_verify.py>) | 使用 `mechanical_bolts.py` 自身渲染器的真实求解验证驱动（direct / remote_deformable）。 |
| [`reports/G2_bolts_api_probe04.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_probe04.py>) | 原生 Beam + BoltPretension（1000 N，两端固定）真实求解与回读探针。 |
| [`reports/G2_bolts_api_make_fixture.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_make_fixture.py>) | 生成两杆间隙 STEP 夹具（gmsh OCC）：杆 A x=0..40，杆 B x=60..100，截面 10×10 mm，间隙 20 mm。 |
| [`reports/G2_bolts_api_xml_scan.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_xml_scan.py>) / [`G2_bolts_api_xml_scan.json`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_xml_scan.json>) | 扫描安装自带 `Ansys.ACT.WB1.xml`（14,217 个文档成员），提取 Connections 全类型/属性/方法文档。 |
| [`reports/G2_bolts_api_docs_dump.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_docs_dump.py>)、[`G2_bolts_api_dll_strings.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_dll_strings.py>)、[`G2_bolts_api_collect.py`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api_collect.py>) | XML 文档摘要打印、DLL 字符串比对、原始证据汇总。 |
| [`reports/G2_bolts_api.json`](<G:/杂活儿/CAE-AUTO/reports/G2_bolts_api.json>) | 汇总证据：API 文档扫描、probe01 事实、4 次真实求解的原始结果与回读、数值字段。 |
| transport / summary JSON (`G2_bolts_api_*transport*.json`, `G2_bolts_api_verify_summary_r01.json`, `..._r02.json`) | 每次真实运行的 runner 传输记录与验证摘要。 |

真实运行目录（全部新建、互不复用；保留 `journal.wbjn`、`mech_setup.py`、`mech_readback.py`、`journal_log.txt`、`results*.json`、`DONE` 与原生 `proj\proj.wbpj`）：

- `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_inputs_r01`（夹具 STEP）
- `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_research_api`（反射/反汇编辅助输出：`reflect.txt`、`reflect_enums.txt`、`xml_docs_selected.txt`、辅助 `.ps1`/`.log`）
- `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_probe01_r02`（探针成功）
- `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_probe02_r01`（独立 direct 求解）
- `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_verify_r01`（原型 direct 求解）
- `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_verify_r02`（原型 remote_deformable 求解）
- `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_probe04_r01`（原生 Beam 预紧求解）
- `bolts_probe01_r01` 为中止的预启动目录（探针模板早期把 .NET 对象写进 JSON 的 bug，在等锁阶段即中止，未启动 Workbench）；仅作失败记录保留，未计入任何结果。

## 2. 安装版 v252 API 静态事实（XML 文档 + 程序集反射）

来源：`G:\Program Files\ANSYS Inc\v252\aisol\Bin\winx64\Ansys.ACT.WB1.xml`（14,217 成员，其中 644 个 Connections 相关成员、13 个连接类型）及对 `Ansys.ACT.WB1.dll` / `Ansys.Mechanical.DataModel.dll` 的 `ReflectionOnlyLoadFrom` 反射；原始输出见 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_research_api/`。

### 2.1 Connections 公开方法（节选，反射结果）

`AddAMBondConnection`、`AddBeam`、`AddBeamInternal`、`AddBearing`、`AddBodyInteraction`、`AddConnectionGroup`、`AddContactRegion`、`AddContactRegionInternal`、`AddContactSolutionInformation`、`AddContactTool`、`AddEndRelease`、`AddInterStage`、`AddJoint`、`AddJointInternal`、`AddSpotWeld`、`AddSpotWeldGroup`、`AddSpring`、`AddSpringInternal`、`CreateAutomaticConnections`。

**不存在公开的 `Connections.AddBeamConnection`**：`AddBeamConnection` 字符串只出现在 `Ansys.ACT.WB1.dll` 与 `Ansys.Common.Interop.252.dll`（内部/旧 COM 互操作封装）；公开的 ACT 建梁方法是 `Connections.AddBeam()` → `Ansys.ACT.Automation.Mechanical.Connections.Beam`。`IDSBeamConnectionAuto` 是 `Beam.InternalObject` 的类型。

### 2.2 各连接对象能力（属性/方法摘要）

- **Beam**：`Radius`（Quantity，默认 0）、`Material`（string，默认 `Structural Steel`）、`CrossSection`（只读 `Circular`）、`ReferenceLocation`/`MobileLocation`（`ISelectionInfo`，可接受几何选择或 `RemotePoint`）、`ReferenceLocationPoint`、`ReferenceBehavior`/`MobileBehavior`（`LoadBehavior`：`Rigid`/`Deformable`/`Beam`/`Coupled`/`Isopotential`）、`ReferenceAppliedBy`/`MobileAppliedBy`（`RemoteApplicationType`：`DirectAttachment`/`RemoteAttachment`）、`ReferenceBody`/`MobileBody`、`Reference/MobileBeamRadius`、`Reference/MobileX/Y/ZCoordinate`、`Reference/MobilePinballRegion`、`Scope`（`BodyToBody`/`BodyToGround`）、`BeamElementAPDLName`、`PromoteToRemotePoint()`。XML 文档：`AddBeam: Creates a new Beam`。
- **Joint**：`Type`（`JointType`：Fixed、Revolute、Translational、Slot、Cylindrical、Universal、Spherical、Planar、General、Bushing、PointOnCurve、PlaneRadialGap、SphericalGap、RadialGap3D、Screw、ConstantVelocity、Distance）、`ConnectionType`（BodyToBody/BodyToGround）、`Formulation`（MPC/Bushing）、`SolverElementType`（ProgramControlled/Element/ContactDirect）、`ReferenceLocation`/`MobileLocation`、平移/转动 DOF 字段、`ScrewPitch`、`JointElementAPDLName`。
- **Spring**：`SpringType`（Longitudinal/Torsional）、`SpringBehavior`（Linear/NonLinearCompressionOnly/...）、`LongitudinalStiffness`（N/m）、`PreloadType`、`Scope`、`ReferenceLocation`/`MobileLocation`。
- **SpotWeldConnection / SpotWeldGroup**：`SourceGeometry`/`TargetGeometry`、`Radius`、`Type`、`ConnectionBehavior`、`StiffnessBehavior`、`NumWeldPoints`、`AddNewSpotWeld()`、`SetX/Y/ZCoordinate()`、`ExportToCSVFile()`；组支持 `AddSpotWeldConnection()`、`GenerateSpotWeldConnections()`、`WeldRadius` 等。
- **ContactRegion**：`SourceLocation`/`TargetLocation`、`ContactType`（含 `Bonded`、`SpotWeld`、`GeneralWeld`、`NoSeparation` 等）、`Behavior`、`ScopeMode`、`PinballRegion`、`PinballFactor`、`Formulation` 等；`Connections.AddContactRegion()` 可手工建粘结接触（未实测求解）。
- **RemotePoint**：`Behavior`（LoadBehavior）、`Formulation`（MPC/LagrangeMultiplier）、`ScopingMethod`（Geometry 等）、`Location`、`X/Y/ZCoordinate`、`Radius`/`PinballRegion`、`DOFSelection`。
- **BoltPretension**（`Analysis.AddBoltPretension()`）：`DefineBy`（`BoltLoadDefineBy`: Load/Adjustment/Lock/Open/Increment）、`Preload`/`Preadjustment`/`Increment`（只读 `Field`，改 `Output.DiscreteValues`）、`Formulation`、`CoordinateSystemBehavior`、`SolveBehaviourType`、`Tolerance`、`Location`；`InternalObject` 提供 `GeometryDefineBy`、`BeamConnectionSelection`。反射枚举 `GeometryDefineByType` 含 `BeamConnection`。安装自带 `BoltTools\PretensionHelper.py` 与 `BoltHelper.py` 对梁预紧使用 `InternalObject.GeometryDefineBy=19` + `InternalObject.BeamConnectionSelection=Beam.ObjectId`，再由 `SetDefineBy(1, BoltLoadDefineBy.Load)` + 预紧字段赋值。
- **Model 自带螺栓几何创建 API**（反射可见，**未实测**）：`CreateCylindricalBolt(headHeight, headRadius, shankLength, shankRadius)`、`CreateCylindricalNut(height, innerRadius, outerRadius)`、`CreateHexBolt(headHeight, wrenchWidth, shankLength, shankRadius)`、`CreateHexNut(height, innerRadius, wrenchWidth)`，返回 `IGeoPart`；可作为“建真实螺钉实体”的另一条路线，但本次未验证。
- `SelectionTypeEnum` 仅 `GeometryEntities/MeshNodes/MeshElements/PathSpecific/SurfaceSpecific/WorksheetSpecific/MeshElementFaces`，没有 BeamConnection 选择类型；梁预紧的 beam 选择必须经 `InternalObject.BeamConnectionSelection`。

## 3. 真实探针 01（`bolts_probe01_r02`，setup-only，不求解）

命令：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 reports\G2_bolts_api_probe01.py r02
```

结果：`rc=0 timed_out=False done=True failed=False duration_s=64.672`，Mechanical setup `OK`（48.3 s），journal `DONE`。原始状态：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/probes/bolts_probe01_r02/bolts_probe_state.json`。

夹具盘点：2 个实体，各 6 面；单元制 `Length=m, Force=N, Stress=Pa`；两杆材料均为 `Structural Steel`，质量 `0.0314 kg`。识别出的面对：杆 A x=40 面 ID `27`（面积 100、质心 `[40,5,5]`），杆 B x=60 面 ID `53`（面积 100、质心 `[60,5,5]`）；杆 A x=0 面 ID `26`，杆 B x=100 面 ID `54`。初始 `Connections.Children=[]`（有间隙，没有自动接触）。

实测事实：

1. `AddBeam()` 返回 `Beam`，ObjectId `33`，加入 `Connections.Children`（`Beam`）。默认：`Radius=0 [m]`、`Material="Structural Steel"`、`CrossSection=Circular`、`ReferenceBehavior=MobileBehavior=Rigid`、`ReferenceAppliedBy=MobileAppliedBy=RemoteAttachment`、`Scope=BodyToBody`、`Suppressed=False`。设置 `beam.Radius = Quantity(3.0, "mm")` 后回读 `0.003 [m]`；`beam.Material="Structural Steel"` 正常。
2. **直接几何面赋值成功**：`beam.ReferenceLocation = SelectionInfo(GeometryEntities, Ids=[27])`、`beam.MobileLocation = SelectionInfo(..., [53])` 无异常；回读 `ReferenceLocation.Ids=[27]`、`ReferenceLocation.Entities` 1 个，`ReferenceBody`/`MobileBody` 分别变为两根杆的实体名；`ReferenceXCoordinate=0.04 [m]`、`MobileXCoordinate=0.06 [m]`。`ReferenceAppliedBy` 文本仍显示 `RemoteAttachment`，不能靠它判断是否直接面附着，应看 `ReferenceBody` 与 Location 类型/Ids。
3. **RemotePoint 路线成功**：`model.RemotePoints.AddRemotePoint()` 默认 `Behavior=Deformable`、`Formulation=MPC`、`ScopingMethod=Geometry`；把面 27/53 分别赋给 `rp.Location` 后，RP 坐标回读为 `(0.04,0.005,0.005) m` 与 `(0.06,0.005,0.005) m`。`rp.Behavior = LoadBehavior.Deformable` 可设。把 `RemotePoint` 对象赋给 `beam.ReferenceLocation`/`MobileLocation` 成功，随后 `beam.ReferenceBehavior/MobileBehavior` 变为 `Deformable`，Reference/Mobile 坐标随 RP 更新，Location 类型为 `RemotePoint`（Id 2473/2474）。
4. **Spring**：`AddSpring()` 返回 `Spring`，默认 `SpringType=Longitudinal`、`SpringBehavior=Linear`、`Scope=BodyToBody`、`LongitudinalStiffness=0 [N m^-1]`、`PreloadType=None`。设置 `Quantity(100000.0, "N/mm")` 回读 `100000000 [N m^-1]`。但把 RemotePoint 对象赋给 `Spring.ReferenceLocation/MobileLocation` 抛出 `COMException 0x80004005 E_FAIL`（`spring_assign_remote_points_error`），`ReferenceBody/MobileBody` 保持 `No Selection`；未再测试几何选择直接赋给 Spring。
5. **Joint**：`AddJoint()` 返回 `Joint`，默认 `Type=Fixed`、`Formulation=MPC`、`ConnectionType=BodyToBody`、`SolverElementType=ProgramControlled`、平移/转动全 Fixed。把两个 RemotePoint 赋给 `ReferenceLocation`/`MobileLocation` 成功并填充 Reference/MobileBody（两杆实体名）；`joint.Type=JointType.Fixed` 可设并回读 `Fixed`。
6. **SpotWeld**：`Connections.AddSpotWeld()` 返回 "`Spot Weld`" 的 **`ContactRegion`**（不是 `SpotWeldConnection`）；默认 `ContactType=SpotWeld`、`ScopeMode=Manual`、`Behavior=ProgramControlled`、`PinballFactor=1.0`；该对象无 `Formulation` 属性（读它得到 AttributeError）。基于点的 `SpotWeldConnection` 只在 `SpotWeldGroup` 下产生（未实测）。
7. **BoltPretension 映射**（未求解，仅建对象与读回）：`analysis.AddBoltPretension()` 返回 `BoltPretension`（ID 52），默认 `DefineBy=Load`、`Formulation=ProgramControlled`、`SolveBehaviourType=Combined`、`CoordinateSystemBehavior=ProgramControlled`、`Location` 为空 SelectionInfo；字段默认 `Preload=[0 [N]]`、`Preadjustment=[0 [m]]`、`Increment=[0 [m]]`。设 `InternalObject.GeometryDefineBy=19`、`InternalObject.BeamConnectionSelection=33` 后回读 `19` 与 `33`；`SetDefineBy(1, BoltLoadDefineBy.Load)` + `bp.Preload.Output.DiscreteValues=[Quantity(1000.0,"N")]` 后 `GetDefineBy(1)=Load`、`Preload.Output=[1000 [N]]`；`analysis.Children` 出现 `Bolt Pretension`。该路径随后在探针 04 完成真实求解与持久化验证。

## 4. 真实求解证据（全部经共享 runner）

### 4.1 解析对照（两杆 + 圆梁串联，端部刚性耦合假设）

材料由探针 02 现场回读：`E=200,000,000,000 Pa`、`ν=0.3`、`ρ=7850 kg/m³`。杆各长 40 mm、截面 100 mm²；梁长 20 mm、半径 3 mm（面积 `π*9=28.2743 mm²`）。

```
k_bar  = E*A/L = 200e9 * 1e-4 / 0.04 = 5.000000e8 N/m   （每根）
k_beam = E*π*r²/L = 200e9 * π*9e-6 / 0.02 = 2.827433e8 N/m
k_tot  = 1/(1/k_bar + 1/k_bar + 1/k_beam) = 1.326826e8 N/m
u_analytic = F/k_tot = 1000 / 1.326826e8 = 7.5367765e-6 m
```

（固定端/加载端完全固定、梁端与杆端面为刚性耦合时的 1D 串联估计；实际端面约束与梁端局部效应会带来 ~0.1–0.6% 偏差。）

### 4.2 汇总表

| 运行 | 连接方案 | runner 记录 | 最大总变形 (m) | 解析/实测比 | 支反力 X (N) | 支反力 Total (N) | 最大等效应力 (Pa) | Update 后状态 |
|---|---|---|---|---|---|---|---|---|
| `bolts_probe02_r01`（独立脚本） | `AddBeam` 直接面选择，默认 Rigid，r=3 mm | rc=0, DONE, `duration_s=316.859`（含等锁，setup 51.6 s） | `7.4914070156815715E-06` | `0.99398`（-0.602%） | `-999.9999998314828` | `999.9999998314828` | `13425942.100259962` | Beam 仍在（ID 33，Location Ids `[27]`/`[53]`，半径 `0.003 [m]`）；解状态 `Done` |
| `bolts_verify_r01`（原型渲染 direct） | 同上，`Bolt_B1` | rc=0, DONE, `duration_s=588.062`（含等锁，setup 53.8 s） | `7.4914070156815715E-06` | `0.99398`（-0.602%） | `-999.9999998314828` | `999.9999998314828` | `13425942.100259962` | Beam `Bolt_B1` 仍在（Location type `MechanicalSelectionInfo`，Ids `[27]`/`[53]`，Rigid）；解状态 `Done` |
| `bolts_verify_r02`（原型渲染 remote_deformable） | 每个端面一个 RemotePoint（Behavior=Deformable）+ Beam，r=3 mm | rc=0, DONE, `duration_s=142.953`（含等锁，setup 50.5 s） | `7.5239873341812289E-06` | `0.99830`（-0.170%） | `-1000.0000042841218` | `1000.0000042841218` | `13425942.099434242` | Beam `Bolt_B1` 仍在（Location type `RemotePoint`，Reference RP Id 3013、Mobile RP Id 3014，Behavior Deformable）；解状态 `Done` |

补充数值：

- `bolts_probe02_r01`：`min_total_deformation=0`；`min_equivalent_stress=5118977.96875 Pa`；`reaction_y=-2.7696902371587839E-07 N`；`reaction_z=-8.47409236226504E-07 N`；支反力 X 与 -1000 N 的平衡误差 `1.685e-07 N`。`Update` 后 `results_after_update.json` 的 `TotalDeformation.Maximum`、`ForceReaction.XAxis` 与求解时一致。
- `bolts_verify_r01`：`min_equivalent_stress=5118977.96875 Pa`；`reaction_y=-2.7696902371587839E-07 N`、`reaction_z=-8.47409236226504E-07 N`；回读 Beam 的 `ReferenceBehavior=MobileBehavior=Rigid`、`ReferenceBody`/`MobileBody` 为两杆实体名、`Radius="0.003 [m]"`、`Material="Structural Steel"`、`CrossSection="Circular"`、`Suppressed=False`；`results_after_update.json` 含 `TotalDeformation` 与 `ForceReaction`，`solution_status="Done"`。
- `bolts_verify_r02`：`min_equivalent_stress=5118978 Pa`；`reaction_y=1.7400568959047291E-06 N`、`reaction_z=7.2355833058423968E-07 N`；回读 RP 坐标 `(0.04,0.005,0.005)` 与 `(0.06,0.005,0.005) m`，Beam 半径 `0.003 [m]`，`solution_status="Done"`。
- 加载回读（原型 `bolts_results.json`）：`force_field_readback.XComponent=["1000 [N]"]`、`YComponent=["0 [N]"]`、`ZComponent=["0 [N]"]`；`element_size_mm=2.5`；`fixed_face_ids=[26]`、`load_face_ids=[54]`；`active_body_indices=[0,1]`，无抑制体。
- 两方案对照：direct（刚性梁端蜘蛛）比 remote_deformable 略刚（7.4914e-6 vs 7.5240e-6 m，约 -0.43%），两者都与 1D 串联解析相差 <0.61%，支反力均平衡 1000 N 到 ~1e-6 N 量级，说明 1000 N 载荷全部经 Beam 连接在两个实体间传递（间隙夹具无默认接触）。

### 4.3 原生 Beam 预紧真实求解（`bolts_probe04_r01`）

命令：`python reports\G2_bolts_api_probe04.py r01`。几何同上，Beam 直接面选择（id 27↔53，r=3 mm，Structural Steel）；两端外侧面 x=0（26）和 x=100（54）均加 Fixed Support；用 `InternalObject.GeometryDefineBy=19` + `BeamConnectionSelection=33` 将 `AddBoltPretension()` 绑到 Beams，`SetDefineBy(1, BoltLoadDefineBy.Load)`，`Preload.Output.DiscreteValues=[Quantity(1000.0,"N")]`；网格 2.5 mm。

结果：`rc=0 timed_out=False done=True failed=False duration_s=120.922`，setup 53.9 s，journal `DONE`。`pretension_results.json` / `results_after_update.json`：

- 预紧字段回读：`bp_preload_readback="[1000 [N]]"`，`bp_define_by="Load"`，`bp_internal={"GeometryDefineBy":"19","BeamConnectionSelection":"33"}`。
- 支反力：Fixed Support（x=0）`reaction_x=-1000.000003290686 N`、`Total=1000.000003290686 N`、y/z ~1.6e-6/1.4e-6 N；Fixed Support 2（x=100）`reaction_x=+1000.0000002011944 N`、`Total=1000.0000002011944 N`、y/z ~1.1e-6/1.8e-6 N。两端大小相等、方向相反、约 1000 N，符合梁内预紧作为内力在两端支座间的平衡。
- `max_total_deformation=1.9674166651384439E-06 m`；`max_equivalent_stress=13425943.257130658 Pa`；`min_equivalent_stress=5118977.90625 Pa`。
- `Update` 后：`analysis_children` 含 `Bolt Pretension`（`DefineBy="Load"`、`Preload="[1000 [N]]"`、`Preadjustment="[0 [m]]"`、`GeometryDefineBy="19"`、`BeamConnectionSelection="33"`）；`connections` 中 Beam 仍在（`Material=Structural Steel`，`Radius=0.003 [m]`，Reference/MobileBehavior Rigid，两端 ReferenceBody/MobileBody 正确）；`solution_status="Done"`。
- **解释边界**：该测试证明“Beam 连接 + 原生 Bolt Pretension 字段设置 + 单次 Static Structural 求解 + Update 持久化”在 v252 上真实可行；它不包含螺纹接触、螺母/垫圈/被连接件接触压力、Bolt Working Load 结果、多载荷步（Load→Lock）或非线性预紧，不能当作完整螺栓预紧强度/防松验证。

## 5. 原型模块 `mechanical_bolts.py`

用途：把显式面 ID 集合与梁等效参数渲染成 Mechanical IronPython 2.7 设置脚本，并配套 Update 后回读脚本。调用方只需提供已解析的参考/移动面 ID（生产层以后用位置/孔径/孔轴匹配得到）。

公共接口（未改动 `cae_auto.ansys.__init__`，目前需直接 `from cae_auto.ansys.mechanical_bolts import ...`）：

- `BeamBoltEquivalent(bolt_id, reference_face_ids, mobile_face_ids, radius_mm, material=None, scoping="direct" | "remote_deformable" | "remote_rigid")`：校验 bolt_id 合法、面 ID 非空/非负/不重复、两端面集合不相交、radius 有限正数、material 为可打印 ASCII 或 None、scoping 合法；`to_payload()`。
- `MechanicalBoltStaticSetup(active_body_indices, fixed_face_ids, load_face_ids, load_vector_N, element_size_mm, bolts, suppress_inactive_bodies=True, result_prefix="bolt_beam")`：校验体索引、面 ID、载荷非零有限、网格正数、螺栓列表/ID 唯一、前缀合法。
- `beam_cross_section_area_m2(radius_m)`、`beam_axial_stiffness_N_per_m(youngs_modulus_Pa, radius_m, length_m)`：纯数值辅助，供刚度敏感性/解析对照。
- `render_mechanical_bolts_static_setup(config)`：生成 ASCII IronPython 2.7 脚本：`Connections.AddBeam()` → 设半径/材料 → direct 面选择或 RemotePoint（Deformable/Rigid）→ 固定约束、三向力、`model.Mesh`、Total Deformation/Equivalent Stress/Force Reaction → `model.Solve(True)` → 写 `bolts_results.json` 与 `mech_status.txt`。
- `render_mechanical_bolts_readback()`：生成 ASCII 回读脚本，写 `results_after_update.json`（Connections/Beam 属性与 Location IDs、分析子对象、结果值、Solution Status）。

实现细节与坑（已在原型中处理）：

- 生成的 IronPython 脚本必须是纯 ASCII；IronPython 2.7 下不能把含 `null` 的 JSON 直接作为 Python 源码字面量（会 `NameError: null`）。生成器把 payload JSON 再 JSON 编码成字符串字面量，脚本里 `json.loads(BOLTS_JSON)` 还原，`material=None` 也安全。
- 结果用 `bolts_results.json`（不在既有 `results.json` 命名上冲突）；状态文件 `mech_status.txt` 保持与 runner journal 约定一致。
- 模块对 `beam.Name` 的赋值在 v252 实测成功（`Bolt_B1` 在回读中保留）。
- multi-bolt 渲染已经通过校验与离线模板测试（列表循环创建多个 Beam），但**未做真实多螺栓求解**；当前真实证据仅单螺栓。

### 5.1 离线单测

命令与结果：

```powershell
$env:PYTHONUTF8='1'; $env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 -m pytest tests\unit\test_mechanical_bolts.py -q
# 59 passed in 0.07s

& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 -m pytest tests\unit -q
# 692 passed, 2 warnings in 2.22s（当时全仓单测；已包含本 lane 59 个，其他 lane 也在并行追加测试）
```

覆盖：梁面积/轴向刚度数值、两杆+梁串联解析、非法半径/模量/长度、bolt_id/面 ID/重叠/半径/material/scoping 边界、bool 混入、setup 全部非法输入、多螺栓 payload 往返、生成脚本 ASCII/可编译/无令牌残留/关键语句、readback 脚本 ASCII/可编译。

## 6. 专有坑与集成注意事项

1. **API 名称**：公开 ACT 没有 `AddBeamConnection`；用 `Connections.AddBeam()`。`AddBeamConnection` 仅内部/旧 COM 名字。`BeamConnection` 是 `InternalObject`/枚举层概念。
2. **`AddSpotWeld()` 的返回类型**是 `ContactRegion`（`ContactType=SpotWeld`），不是 `SpotWeldConnection`；若要按点阵布置 `SpotWeldConnection`，走 `AddSpotWeldGroup()` → `AddSpotWeldConnection()`/`GenerateSpotWeldConnections()`（未求解验证）。
3. **Spring 的 RemotePoint 赋值失败**：`Spring.ReferenceLocation = RemotePoint` 抛 COM E_FAIL；在未进一步探测前不要把 Spring+RP 路径接入生产。Our verified equivalent uses Beam, not Spring.
4. **Beam 默认 `Radius=0`**：不设半径会得到零刚度/退化连接；必须显式设正半径。默认材料 `Structural Steel`；若模型使用导入材料/多材料，应显式设 `beam.Material` 为模型中存在的材料名，并确认目标杆件实际材料，必要时另做材料覆盖（本原型未做材料覆盖）。
5. **AppliedBy 读回会误导**：即使直接面选择，`ReferenceAppliedBy` 仍回读 `RemoteAttachment`；用 Location 类型/Ids 与 `ReferenceBody`/`MobileBody`、坐标判断实际附着。
6. **刚性 vs 变形附着**：direct 面选择的默认 `ReferenceBehavior/MobileBehavior=Rigid`；RemotePoint 路线可显式设 `Behavior=Deformable` 或 `Rigid`，Beam 的对应 Behavior 随之更新。二者真实位移差约 0.43%，生产报告应写明所选等效及做半径/材料/Behavior 敏感性（本 lane 只做了两种附着方式各 1 次）。
7. **接触干扰**：本夹具两杆有 20 mm 间隙，初始 Connections 为空；若两零件实际贴合，Mechanical 可能自动生成 Bonded 接触并与 Beam 并联传力，导致梁等效结果被接触短路。生产前必须检查/抑制或删除自动接触，或在模型中显式声明接触意图。
8. **预紧必须用 InternalObject 映射**：`AddBoltPretension()` 公开的 `Location` 不能直接选 Beam；用 `InternalObject.GeometryDefineBy=19` + `BeamConnectionSelection=beam.ObjectId`，预紧值改 `Preload.Output.DiscreteValues`；`Update` 后仍保留。仅验证了单步 `DefineBy=Load` 1000 N 固定-固定梁夹具，未验证多步 `Lock`/`Adjustment`、多螺栓预紧或接触非线性。
9. **Position→面 ID 尚未实现**：当前原型从显式面 ID 出发；用户契约的 `bolts.position_mm/axis/diameter_mm` 需要上游几何解析层映射到孔圆柱面/端面/法兰面等，并输出选择证据（面 ID、面积、质心/轴线、匹配误差）。没有孔或位置冲突时应失败，不应默默在空间中创建无附着点。
10. **实体螺栓选项未实测**：`Model.CreateCylindricalBolt/CreateHexBolt/CreateCylindricalNut/CreateHexNut` 存在，但本次未在 live Mechanical 调用；若生产需要真实螺栓实体/接触，需另开基准验证（几何创建、材料、接触/预紧、网格与求解成本）。
11. **输出流**：真实求解数值来自 setup 阶段的 `model.Solve(True)` 与 `results.json` 类结果文件；`Update` 后 readback（`results_after_update.json`）只作持久化/重开回读证据。runner 在 setup `OK` 后调 `target.Update()` 再发 readback；本 lane 各成功运行均为 `rc=0`、`DONE`、`failed=False`、`solution_status=Done`。
12. **单位制**：活动单位 m-N-Pa；`Quantity(3.0,"mm")` 回读 `0.003 [m]`；结果字符串带单位，解析时先取数值前缀再按 m/N/Pa 使用（`G2_bolts_api_verify.py` 的 `numeric()`）。

## 7. 推荐的生产化下一步

1. **几何解析（最高优先级）**：在输入契约/几何层把每个 `bolts[].position_mm`、`axis`、`diameter_mm` 映射为两侧参考/移动面 ID 集合；对通孔可用圆柱孔面/孔口端面，对盲孔/螺柱按约定选面；输出匹配证据与失败门禁（相关面不存在、轴线偏斜、孔径不匹配、位置冲突则报错）。
2. **默认等效策略**：线性静力/模态/随机振动默认用 `BeamBoltEquivalent`（建议默认 `remote_deformable` 以近似分布式紧固连接，或按结构习惯用 direct Rigid；二者均已在 v252 实测），半径与材料进入 `defaults.yaml` 并列假设；按方案要求做半径、材料、Behavior 的连接刚度敏感性；在报告中明确梁等效不模拟螺纹/接触/滑移。
3. **预紧路线**：原生 Beam + `BoltPretension`（InternalObject 映射）已证明可求解并可持久化，可在生产模块增加可选的 `pretension_N` 字段与多步 Load/Lock 设置，并补做“预紧+外载”工况与 Bolt Working Load/Beam Probe 后处理验证；在此之前不要把探针 04 的单步固定-固定结果外推为工程预紧校核。
4. **多螺栓与真实装配**：补做多螺栓、多体、贴合面/自动接触抑制、材料映射的基准；与实体螺栓+接触模型或解析刚度做交叉比较。
5. **集成**：评审通过后由主代理决定是否在 `cae_auto.ansys.__init__` 导出 `BeamBoltEquivalent`/`MechanicalBoltStaticSetup` 并把螺栓解析接入 `planning/static_resolver.py`（本 lane 按写范围未修改这些共享文件）。

## 8. 未验证 / 限制清单

- 仅单螺栓、两杆简单夹具、单一材料 `Structural Steel`、单轴 +X 1000 N 拉伸；未做多螺栓、剪切/扭矩、复杂装配、接触、热-结构耦合。
- 未实现位置/孔径→面 ID 映射与孔径到等效梁半径的工程换算。
- SpotWeld/SpotWeldGroup、Joint、Spring、手工 ContactRegion、BodyInteraction、AMBondConnection 未做求解验证；Spring+RemotePoint 已实测赋值失败。
- `Model.Create*Bolt/Nut` 实体螺栓创建未实测。
- 原生 Beam 预紧仅验证固定-固定单步 1000 N 的求解与持久化，未验证多步、锁定/调整定义、多预紧及工作载荷提取。
- 本机为第三方整合安装（v252），上述 API/求解行为只对当前安装有效；结果以各运行目录原始日志/JSON 为准。
