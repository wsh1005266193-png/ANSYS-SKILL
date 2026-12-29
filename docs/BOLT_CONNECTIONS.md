# 简化螺栓连接（v0.8.0；v0.12.0 扩展到多材料静态 + 重力/多力/压力）

用于电源腔体 + 盖板这类用螺钉连接的装配：**不建螺纹、不把两个零件在贴合面上 bonded**，
每颗螺钉用一根圆截面等效梁把两个零件在孔位处连起来，只表达它们之间的相对受力/变形关系。

> 设计目的：两个零件贴合面直接 Bonded 会把整个面粘死，整体刚度过高；只用若干根等效梁连接
> 孔位更接近“各零件通过螺钉相对受力”的简化关系。该模型是线性等效，**不是**螺纹接触、
> 摩擦滑移、松动或精细预紧模型。

## 1. 当前支持范围（已真机验证）

- 路由（v0.12.0）：**单材料 `static_loads`** 与 **多材料 `static_multimaterial`**（≥2 材料 MatML 逐 body 赋材，支持 gravity / 任意多个 force / pressure；moment 拒绝）；均可用 `bolts` 简化梁连接。材料只写 `grade` 时走 `config/material_library.yaml`。
- `bolts[].connection`：只支持 `beam`（v1.3.4 起默认值即为 `beam`，省略时仍需补全 `diameter_mm`/`effective_diameter_mm` 与 `reference_body`/`mobile_body`）；`bonded_equivalent` / `rigid_spider` 仍被统一流水线拒绝。
- 每个螺栓：
  - 自动按 `position_mm` + `axis` + `diameter_mm` 找到参考零件（如腔体）和移动零件（如盖板）
    上各一个同轴圆柱孔面；
  - 建一根 `Beam`（圆截面），半径 = `effective_diameter_mm/2`（若给）否则 `diameter_mm/2`；
  - 默认材料为 **304 不锈钢**（见 §3，可随时改）；
  - 梁两端直接 scoping 到对应的孔圆柱面（`scoping: direct`，也可选 `remote_deformable`）。
- 自动抑制这两个零件之间由几何导入生成的 `ContactRegion`（Bonded 等）——不再靠面绑定传力；
  求解/回读时再次校验这些接触确实处于 `Suppressed=True`，且梁存在、未抑制、材料正确。
- 支持多颗螺钉（每颗必须匹配到不同孔面；轴向位置可给孔轴线上任意一点，按垂直距离判定）。
- 几何信息要求用本版 `inventory` 重新盘点；若自动找孔失败/有歧义，可用 `reference_face_ids` /
  `mobile_face_ids` 手工指定每个零件的面 ID（每侧限 1 个面）。
- 被连接的两个 body 必须都属于 `materials[].target` 解析出的活动体（多材料下每个 body 各自恰好绑定一种材料；门 1 装配模式预填的 `body:<role>` 可直接用作 `reference_body`/`mobile_body`）。
- **孔对候选发现（v0.12.0）**：`bolt-candidates <inventory.json> --reference-body N --mobile-body M [--units mm|m] [--axis-angle-tol-deg 3.0] [--position-tol-mm 0.5]` 按同轴圆柱孔输出候选列表（`position_mm`/`axis`/建议 `diameter_mm`/`diameter_range_mm`/两侧 face id 与半径）；只给建议，需用户确认后写入 `bolts[]`，不自动求解。
- **不支持**：workflow/动态链（RV/模态/谐响应/瞬态等）中的 bolts、预紧 `preload_N`、多面组/多个孔圆柱面合并、接触摩擦/
  分离/滑移、非线性螺栓、真实螺纹接触。`preload_N` 非空会被明确拒绝。

## 2. 输入字段

```yaml
bolts:
  - id: B1                                 # 字母开头，字母数字下划线连字符
    position_mm: [15.0, 15.0, 10.0]       # 全局坐标(mm)；点在螺栓轴线上即可
    axis: [0.0, 0.0, 1.0]                 # 螺栓方向（正负号均可，按同轴判定）
    diameter_mm: 4.0                      # 公称直径：用于找孔匹配
    effective_diameter_mm: 4.0            # 可选：等效梁直径（不写则用 diameter_mm）
    connection: beam
    reference_body: body:cavity           # 参考零件(如腔体) selector
    mobile_body: body:cover               # 移动零件(如盖板) selector
    scoping: direct                       # direct 或 remote_deformable
    material: "304不锈钢"                  # 默认值；见 §3 修改方式
    # material_properties:                # 可选：自定义材料属性（SI）
    #   youngs_modulus_Pa: 114000000000.0
    #   poisson_ratio: 0.34
    #   density_kg_m3: 4430.0
    # reference_face_ids: [45]            # 可选：自动找孔失败时手工指定参考面
    # mobile_face_ids: [96]               # 可选：必须与 reference_face_ids 同时给
```

- `reference_body` / `mobile_body` 必须在 `selection_rules` 中有规则（例如按 `body_ids` 或 `body_name`）。
- `materials[].target` 需覆盖这两个 body（例如规则 `body:all` 解析到 `[0, 1]`）。
- 模板：`templates/bolt_connection_template.yaml`。

## 3. 螺钉材料（默认 304 不锈钢，可随时修改）

每个螺栓的 `material` 默认 `"304不锈钢"`（契约默认值），保存到模型时用内部材料名
`BOLT_304_STAINLESS`，通过 MatML 导入 Engineering Data（若项目里尚无该材料）：

| 属性 | 数值（304 不锈钢典型值） |
|---|---|
| 弹性模量 E | 193 GPa |
| 泊松比 ν | 0.30 |
| 密度 ρ | 7930 kg/m³ |

修改方式任选其一：

1. **保留 304**：不写 `material` 或写 `304不锈钢` / `304` / `SUS304` / `304SS` 等别名 → 使用内置 304 属性。
2. **改成另一个带属性自定义材料**：写 `material: "钛合金 TC4"` + `material_properties`（E/ν/ρ），
   工具会导入成 `BOLT_MAT_01`（同一次运行内多个螺栓相同材料定义可复用；名称仅用于审计）。
3. **使用模型中已有材料名**：写 `material: "Structural Steel"` 等可打印 ASCII 的模型已有材料名，
   且不给 `material_properties` → 不导入新材料，直接把梁材料设为该名称并在回读时核对。
   非 ASCII 名称且不在 304 别名表里又没给 `material_properties` 时会明确报错。

真机验证示例（同一夹具，仅改螺栓材料）：默认 304 最大位移 `1.7110e-5 m`；
改为 TC4（E=114 GPa, ν=0.34, ρ=4430）后 `1.8422e-5 m`，梁回读材料为 `BOLT_MAT_01`。

## 4. 自动找孔规则与 `inventory` 几何字段

`inventory` 自 v0.8.0 起为每个面记录：

- `surface_type`：`GeoSurfacePlane` / `GeoSurfaceCylinder` 等；
- 圆柱面额外记录：`radius_raw`、`axis_point_raw`（轴线上一点，满圆柱取其形心）、
  `axis_direction_raw`（由圆柱面接缝顶点差得到，退化时用三角点/法向叉积兜底）。

匹配条件（默认，写明在结果 assumptions 中）：

- 同轴：与 `axis` 的夹角 ≤ 3°（`|dot| ≥ cos(3°)`）；
- 位置：螺栓点到孔轴线的垂直距离 ≤ 0.5 mm（轴向坐标不限，点在轴线上任意高度都行）；
- 孔径：孔半径在名义半径（`diameter_mm/2`）的 `0.55 .. 1.45` 倍内（覆盖 M4 的 4.5 mm 通孔与
  3.3 mm 底孔等常见间隙/攻丝孔径）；
- 每个零件必须恰好命中一个圆柱面：0 个 → 报错并列出被拒候选及原因；多个 → 报错列出候选
  面 ID/半径，不会猜；
- 同一个圆柱面不能被两颗螺栓重复选中；
- 坐标按 `model.units` 解释为 mm 或 m（内部与 inventory 原始数值换算）；
- 旧版 inventory（缺少 `surface_type` 等）在自动找孔时会明确要求重新运行 `inventory`；
  也可用 `reference_face_ids`/`mobile_face_ids` 手工兜底（不需要几何元数据，但面必须属于对应 body）。

## 5. 求解与证据行为

- 模板先导入螺栓材料（如需要，写 `bolt_materials.xml` 并列入 RunManifest 证据）；
- 抑制参考/移动零件之间自动生成的 `ContactRegion`（记录个数、名称、前后 `Suppressed`）；
- 创建每根 `Beam`，核对 `Material`/`Suppressed` 回读；
- 求解后 `results.json` 包含 `bolt_count`、`bolts`（梁读取明细）、`bolt_materials_import`、
  `contact_suppression`；`results_after_update.json` 由回读脚本再次核验梁数量/名称/材料/位置、
  接触仍被抑制且分析/Solution 为 `Solved`；`pipeline_result.json` 的 `assumptions` 记录建模假设，
  `pipeline_resolution.json` 记录自动找孔/材料/接触明细。
- 失败的梁/接触/材料核验会让本次运行 `failed`，不会伪造成功。

## 6. 真机基准结果（`cases/_benchmarks/bolt_cover_case`）

夹具：60×40 mm 底板(10 mm 厚) + 盖板(4 mm 厚)，四个 M4 螺栓位置；底板孔半径 1.65 mm（3.3 mm 底孔），
盖板孔半径 2.25 mm（4.5 mm 通孔）；两块均为 AL-6061（E=69 GPa, ν=0.33, ρ=2700 kg/m³）；
底板底面固定，盖板顶面 1000 N 向下；网格 2.0 mm。

| 配置 | 最大总位移 | 最大等效应力 | 说明 |
|---|---|---|---|
| **4×简化梁螺栓（默认 304）** | `1.710995e-5 m` | `3.211707e7 Pa` | 梁半径 2.0 mm；4 根 Beam 回读材料 `BOLT_304_STAINLESS`；自动 Bonded 接触已抑制 |
| 4×简化梁螺栓（改 TC4） | `1.842233e-5 m` | `3.074652e7 Pa` | 梁材料改为 `BOLT_MAT_01`（材料可随时修改已验证） |
| 无螺栓、保留自动面 Bonded 接触（同材料/载荷） | `1.178542e-7 m` | `1.201319e6 Pa` | 面绑定使整体刚度约为梁螺栓模型的 **145 倍**（位移小 145 倍） |

三组反力均为约 `1000.00000004 N`（载荷平衡）。真机运行目录：

- 默认 304：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/bolt_cover_case/boltlive01`
- TC4 改材料：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/bolt_cover_custom/boltlive01`
- Bonded 基线：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/bolt_cover_bonded/bonded01`
- 盘点：`G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases/bolt_cover_case/inventory_boltin03`

> 该夹具只用于验证连接等效传力与接触抑制；实际电源腔体/盖板需换真实模型、材料与载荷。

## 7. 使用顺序

```powershell
$env:PYTHONPATH="$PWD\src"; $py = "$PWD\ANSYS_cae_wish\Scripts\python.exe"
# 1) 新版本盘点（得到圆柱面几何字段）
& $py -X utf8 -m cae_auto.cli inventory <case.yaml> --run-id inv01 --run-root G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases
# 2a) 可选：从盘点发现同轴孔对候选（v0.12.0；只输出建议，不写 case）
& $py -X utf8 -m cae_auto.cli bolt-candidates <observed_inventory.json> --reference-body 0 --mobile-body 1
# 2) 离线检查（匹配螺栓孔、检查活动体/材料/选择器）
& $py -X utf8 -m cae_auto.cli plan <case.yaml> --inventory <observed_inventory.json>
# 3) 运行
& $py -X utf8 -m cae_auto.cli run-case <case.yaml> --run-id r01 --run-root G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases
```

## 8. 边界与后续可能扩展

- v0.12.0 已接入多材料静态（`static_multimaterial` + gravity/多 force/pressure + 螺栓）并真机验证（dz098 腔体+盖板：5052-H34 / 6061-T651 + 20×M2.5 梁螺栓 + 1g 重力，`G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/dz098_multimaterial_bolts_static_20261222/`）。
- **v0.13.0** 已接入 `static_structural → modal → random_vibration` 链（多材料 + 多活动体 + 简化梁螺栓，预应力 Modal / RV 共用同一 Model 材料/螺栓）；真机证据 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/dz098_prestressed_rv_20261222/runs/dz098_prestressed_rv/r02`（双材料 + 20 螺栓 + 1g 重力 + Z 向 PSD，三分析 Solved、readback OK）。其它 workflow 链与独立动态路由（独立 `random_vibration`、`static→modal` 等）仍不接螺栓；后续可扩展到模态/谐响应/瞬态/热-结构链等（需要各自真机验证）。
- 后续可接原生 `BoltPretension` 预紧（探针已验证过 but 未接入模板）、弹簧/RBE 等连接形式；
  当前不模拟预紧力、摩擦、滑移、分离、螺纹应力集中或疲劳细节。
- 自动找孔假设标准完整圆柱孔面；遇到沉头孔/阶梯孔多圆柱面、非圆柱简化孔、倾斜孔或距离过近的
  多孔歧义时会明确失败；此时可用手工 face ID 兜底或先修整几何。
