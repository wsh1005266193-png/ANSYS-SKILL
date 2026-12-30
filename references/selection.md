# 选面 SOP（Batch 2 / Batch 3 + B-03）

## 流程

1. `inventory`：真实 Workbench 盘点，输出 `observed_inventory.json`（`model_sha256`、body/face id、`area_raw`、`centroid_raw`、`surface_type`、圆柱面 radius/axis）。
2. `suggest-selections <case.yaml> [--inventory PATH]`：只读离线分组与候选（外表面/连接孔/搭接面/细碎面；`confidence`、`suggested_name`；多实体装配体仅主承载件固定面候选为 high，其余降 medium）。**不写 case.yaml**，需用户确认后建规则。
3. `preview-selections <case.yaml> --run-id <pv> --study <study>`：Mechanical 上色导出 3D 高亮 PNG（固定约束=蓝、载荷=红、激励/热源=橙、候选=绿；PNG 含图例；忽略解析失败/实体选择器并输出 `skipped`）。产物 `<study>/04_preview/<pv>/selection_preview.png` + `preview_result.json`；重型工程出图后清理。
4. `open-selection-review <case.yaml> --review-id <rv> --study <study> [--no-launch]`：生成 Workbench 复核工程，每个被绑定面选择器一个 NamedSelection（`PV_<规则名>`：固定约束/载荷/热源/对流面/谐响应与瞬态激励/拓扑设计域与排除区）。同一 study 已有打开的复核时拒绝并提示先关闭。`review_manifest.json` 记录 case/model/inventory SHA、各目标 `original_face_ids`、`geometry_signature`（面积和/质心/面类型）与 `mode`。
5. 用户在 Workbench 里双击「静态结构」→ Named Selections 里核对/修改 → Ctrl+S 保存关闭。
6. `sync-selections-from-project <case.yaml> --review-id <rv> --study <study>`：
   - 校验自定义/规范化路径、targets、review_id、项目锁（active 拒绝；stale 残留锁自动清）；
   - **stale fail-closed**：case/model/inventory SHA 或任一目标几何签名与打开工程时不一致 → `ReviewStaleError`（CLI 返回 `status=review_stale`），保留复核工程、不写 `case.yaml`；
   - 显式 `--force --force-reason TEXT` 才可在 stale 时写回，并在 `sync_result.json` 记录 `stale_reasons/force_used/force_reason`；
   - 读回 NamedSelection 的 `Location.Ids` → diff → 只更新变化选择器为 `face_ids` 规则；`rule_mode_changed` 标记原参数化规则被固化，并在 summary 提示；
   - 写回前生成 `case.yaml.bak`，`sync_result.json` 记录 `backup_path/comment_loss_risk`（`safe_dump` 不保留原注释）；
   - 成功证据写到 `<study>/04_preview/<rv>/sync_result.json`（+ `review_manifest.json` 副本），清理重型 review 目录。
7. 放弃本次改面：`clean-selection-review <case.yaml> --study <study> --review-id <rv>`（或 `--review-dir`）删除复核临时目录；Workbench 窗口仍开着时拒绝删除；不写 `case.yaml`。

## 字段与限制

- 选面规则支持：`face_ids`、`body_extreme_centroid`、`body_ids`、`body_name` 等；面级 preview/review 目前只支持可解析出**面编号**的选择器（`face_ids` / `body_extreme_centroid`），实体选择器在 `skipped` 标注 `entity_selector_unsupported`，无法解析规则标注 `face_rule_unresolved`。
- `--review-dir` 可替代 `--review-id`（两者互斥）；`--run-root` 仅在未指定 `--study` 的旧流程使用（CLI 全局禁止与 `--study` 同时指定）。
- UI 侧入口：`TargetPicker` 的「在 Workbench 中修改」、`SelectionPreviewModal` 底部按钮与 `WorkbenchReviewBar`；UI 只调用 Core CLI，不复制同步/stale 规则。
- 相关文档：`docs/SELECTION_REVIEW.md`、`docs/adr/0005-face-grouping-suggestions-and-preview.md`、`docs/adr/0006-selection-review-workbench-loop.md`。
