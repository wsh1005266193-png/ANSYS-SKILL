# Batch 2：面功能分组、预选建议与 3D 高亮预览——只读建议、候选与绑定同图

2026-12-27 与用户 grill 两轮（Q1–Q12）确认 Batch 2 的设计与接口。目标：用纯几何自动分组 + 预选建议 + 3D 彩色高亮截图，把选面确认成本降下来。

## 决策

1. **一次做完，含真机验收**：离线部分（面分组、`suggest-selections`、UI 分组选面与 AI 预选）与真机部分（`preview-selections` 出 PNG、UI 预览弹窗、v252 真机验收）同属 Batch 2，不再拆 2a/2b。
2. **面功能分组的输入是盘点，旧盘点降级**：`inventory.py` 对 `GeoSurfaceCylinder` 已输出 `radius_raw` / `axis_point_raw` / `axis_direction_raw`；`face_grouper.py` 纯离线读 `observed_inventory.json`。旧盘点 `surface_type` 缺失（基准样本里 792/812 个面）时降级为「按面积 + 质心方向分大外表面，其余归细碎」，结果标 `degraded`，界面提示重新盘点可获得完整分组。**否决**「直接拒绝旧盘点」。
3. **不单开分组命令**：分组数据放在 `suggest-selections` 的 JSON 输出里（`groups[]`），界面调一条命令拿全；`face_grouper.py` 仍是可单测、可复用的纯函数模块。**否决**单独开 `face-groups` 命令。
4. **`suggest-selections` 只读、不写 `case.yaml`**：输出分组 + 候选 selection_rules（含建议用途、置信度 `high`/`medium`/`low`、理由、建议面组名）。写回由界面在用户确认后做。**否决**默认写盘、否决 `--apply`（留待以后需要再加）。
5. **预选建议带「建议用途」标签**：候选按当前 `analysis_chain` 与几何特征给出建议用途（如外底面 → 固定面候选），但用途只是建议标签，不自动绑定任何字段。
6. **`preview-selections` 内部复用 suggest 纯函数**：一张 PNG 同时画已绑定用途（固定=蓝、载荷=红、激励=橙）与预选候选面组（另一种颜色）。输出到 `<study>/04_preview/<preview_id>/selection_preview.png`，重型 Workbench 临时工程放 `run_root` 下、出图后清理。**否决**只画已绑定、否决用 `--suggestions` 参数外部传候选。
7. **界面落点**：新建 `FaceGroupPicker`（按功能大组一键勾选 + 展开微调单面）嵌进现有 `FaceGroupDialog`，替换原单面表（原单面表保留为「高级：按单个面微调」）；「AI 预选面」与「生成 3D 高亮预览图」两个按钮放在 `TargetPicker` 选面区旁，不藏进弹窗。**否决**把按钮收进弹窗、否决混合摆放。
8. **「AI 预选面」确认行为**：弹建议列表（多选，高置信度默认勾选、低置信度默认不勾）；确认后勾选项全部创建为面组；仅当勾选恰好 1 条时才自动选用到当前作用对象字段，勾多条时不自动选，用户回下拉里挑。
9. **7 类模块（稳态热 / 瞬态热 / 响应谱 / 谐响应 / 瞬态结构 / 疲劳 / 拓扑优化）的激励 / 热源 / 对流面 / 设计域作用对象点选化本轮不做**，方案文档里标注「本轮不做，留待后续另行安排」，不塞进 Batch 3 清单。**否决**挪进 Batch 3。

## 后果与遗留

- `SKILL.md` 里「v0.9.1 不提供按几何特征自动选面的新规则」的旧说法要在 Batch 2 更新为两条新命令与选面 SOP。
- 3D 预览验证真机可用性依赖本机 v252 环境（`mechanical_mesh.py` 已有 `ExtAPI.Graphics.ExportImage` 先例）。
- 仍遗留：Batch 3 方案中「随机振动页支持独立开 Workbench 改激励面」与契约 `random_vibration.reference = base`（无独立激励面字段）矛盾，未解决，Batch 3 开工前先定。
