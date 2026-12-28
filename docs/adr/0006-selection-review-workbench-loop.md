# Batch 3：一键拉起 Workbench 核对/改面 + 读回面编号同步工况

2026-12-28 与用户 grill 一轮（Q1–Q6）确认 Batch 3 的设计与接口。目标：打通「看图发现预选不对 → 一键打开 Workbench 直接改面 → 保存关闭后一键把最终面编号读回工况，终身复用」。

## 决策

1. **随机振动「独立激励面」不扩契约**：保持 `random_vibration.reference: Literal["base"]` 与 Batch 1 定案「随机振动基础激励面 = 固定约束面」；随机振动模块的「在 Workbench 中修改」直接复用固定面的复核流程（改固定约束面，随机振动跟着变）。**否决**扩契约加独立激励面字段并改 `modal_random.py` 的 PSD 绑定语义（破坏零契约破坏硬约束、需重跑随机振动基准回归）。
2. **复核工程只建 NamedSelection**：每个被工况绑定的面选择器（`supports` / `loads` / `thermal.sources` / `thermal.convection_targets` / `harmonic_response.excitation` / `transient_structural.excitation` / `topology_optimization.design_region` 与 `exclude_regions`）在 `Static Structural` 工程里建一个 NS，命名 `PV_<规则名>`（中文名可建可存可读回，见 `docs/SELECTION_REVIEW.md` 探针证据）；用户在 Mechanical 里改 NS 的几何选择。**否决**同时重建 FixedSupport / Force / Pressure 边界条件对象（探针显示 `FixedSupport`/`Force` 没有 `ScopingMethod`/`NamedSelection` 属性；重建载荷对象还需带材料/载荷参数，与求解脚本容易产生不一致的假象）。
3. **无逐组颜色，按 NS 名字区分**：v252 无 NamedSelection 着色 API（Batch 2 已实测）；复核工程里靠 `PV_<规则名>` 名字区分，UI 引导条列出「NS 名 ↔ 用途 / 原面数」映射。**否决**继续追求彩色区分。
4. **`sync-selections-from-project` 原子写回 `case.yaml`**：读回 NS 的 `Location.Ids` → 对比当前 `selection_rules` 生成 diff → 只更新有变化的选择器（写成 `face_ids` 规则）→ 同目录临时文件 + `load_case_file` 校验 + `os.replace` 原子替换；写 `<study>/04_preview/<review_id>/sync_result.json`（含 changes / summary / 前后 sha256）；成功后清理重型 review 目录（约 7 MB / 样例工程）。UI 在点「在 Workbench 中修改」与「读回我的修改并同步」前若工况有未保存修改会先保存。**否决**只返回 diff 由 UI 落盘（CLI 需可独立使用）。
5. **不自动进入 Mechanical 3D 视图**：v252 工作台脚本 API 没有 `sys.Edit()`（`DataReference` 无该属性），`RunWB2.exe -F <proj>` 打开的是 Workbench 项目页（原理图）；引导条写明「双击『静态结构』→ 在 Named Selections 里核对/修改面组 → Ctrl+S 保存并关闭 Workbench → 回来点『读回我的修改并同步』」。**否决**引入 Windows UI 自动化去点界面。
6. **默认执行项**：`open-selection-review <case.yaml> --study <study> --review-id <id> [--inventory PATH] [--no-launch]` 默认建完工程即拉起 GUI；review 临时目录 `<run_root>/reviews/<study_id>/<review_id>/`；同一 study 已有活跃 review（`.wbpj` 写打开被拒）时 `open` 拒绝并提示先关闭；活跃锁时 `sync` 返回大白话「请先保存并关闭 Workbench 窗口后再同步」且不动工程；强杀残留锁（`.lock` 在但 `.wbpj` 可写）自动清锁并继续；两条新命令加入 Tauri `ALLOWED_SUBCOMMANDS` 白名单（吸取 Batch 2 教训）。
7. **UI 落点**：`TargetPicker` 选面按钮行（「AI 预选面」「生成 3D 高亮预览图」之后）与 `SelectionPreviewModal` 底部新增「在 Workbench 中修改」；新增 `WorkbenchReviewBar` 引导条显示引导文字、NS 映射与同步 diff 摘要；`RandomVibrationSection` 复用同一入口（改固定面）。

## 后果与遗留

- 新增 `src/cae_auto/ansys/selection_review.py`、`docs/SELECTION_REVIEW.md`、`tests/unit/test_selection_review.py`；`runtime.py` 增加 `launch_workbench_interactive`（不占求解租约）；`cli.py` 注册 `open-selection-review` / `sync-selections-from-project`。
- `sync` 用 PyYAML 全量重写 `case.yaml`，会规范化格式（不保留注释）；写回后用 `load_case_file`（契约）校验，失败不替换原文件。
- 复核工程只覆盖能解析成面编号的选择器（`face_ids`、`body_extreme_centroid`）；`body_ids` / `body_name` 等实体规则不纳入。写回时目标选择器统一变为 `face_ids` 规则。
- 遗留：Batch 4（PSD 预设库 + 旧 `.wbpj` 抄选面）；随机振动独立激励面仍维持「= 固定约束面」。
