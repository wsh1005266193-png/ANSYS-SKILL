# 选面复核协议（Batch 3）：Workbench 3D 人工改面 + 读回同步

- 创建日期：2026-12-28
- 涉及命令：`cae-auto open-selection-review`、`cae-auto sync-selections-from-project`
- 设计决策：`docs/adr/0006-selection-review-workbench-loop.md`

## 1. 做什么

把「3D 高亮预览里发现预选不对」接到「在 Workbench 里直接改面 → 把最终面编号读回工况」的闭环：

1. `open-selection-review <case.yaml> --review-id <id> [--study <dir>] [--inventory PATH] [--no-launch]`
   - 读工况与盘点，收集被绑定的**面选择器**（`supports` / `loads` / `thermal.sources` / `thermal.convection_targets` / `harmonic_response.excitation` / `transient_structural.excitation` / `topology_optimization.design_region` / `exclude_regions`）；
   - 在 `<run_root>/reviews/<study_id>/<review_id>/` 用批处理生成 `Static Structural` 工程，每个选择器建一个 NamedSelection，名字 `PV_<规则名>`（如 `face:固定面B` → `PV_固定面B`；只保留中文 / 字母 / 数字 / `_` / `-`，重名追加 `_2`）；
   - 写 `review_manifest.json`（`selector ↔ ns_name ↔ 原面编号 ↔ 用途`）与 `<study>/04_preview/<review_id>/review_manifest.json`；
   - 默认以 `RunWB2.exe -F <proj.wbpj>` 拉起 Workbench GUI（打开项目页）；`--no-launch` 只准备工程。
2. `sync-selections-from-project <case.yaml> --review-id <id>`（或 `--review-dir <dir>`，与 `--review-id` 二选一）` [--study <dir>] [--inventory PATH]`
   - 检查工程锁：活跃锁（Workbench 还开着）→ 拒绝并返回「Workbench 窗口还开着：请先按 Ctrl+S 保存并关闭 Workbench 窗口，再点『读回我的修改并同步』」；强杀残留锁（`.lock` 在但 `.wbpj` 可写）→ 自动清锁继续；
   - 只读批处理重开工程读回各 NamedSelection 的 `Location.Ids`（同时把 `FixedSupport` / `Force` / `Pressure` / `Moment` / `Displacement` 的 `Location.Ids` 记进 `readback.json` 备查，不参与写回）；
   - 对比当前 `selection_rules` 生成 diff（`unchanged` / `changed`（`added` / `removed`）/ `missing` / `invalid`），任何 `missing` / `invalid`（NS 被删改、0 个面、面编号不在当前盘点里）→ 拒绝写回、保留工程；
   - 全部通过后：有变化的规则写成 `{mode: face_ids, ids: [...]}`，同目录临时文件 → `load_case_file` 校验 → `os.replace` 原子替换；写 `<study>/04_preview/<review_id>/sync_result.json`；成功后清理整个 `<run_root>/reviews/<study_id>/<review_id>/`（约 7 MB）。

## 2. UI 引导流程

1. 点选面区的「在 Workbench 中修改」（`TargetPicker` 按钮行 / 3D 高亮预览弹窗底部 / 随机振动模块的固定面入口）：
   - 界面先保存当前未保存的工况修改，再调 `open-selection-review <case> --study <study> --review-id rv-<时间戳>`；
   - 后端约 1–2 分钟生成工程并拉起 Workbench（打开项目页）。
2. 引导条（`WorkbenchReviewBar`）显示：
   - 「Workbench 已打开：双击『静态结构』进入 Mechanical → 在 Named Selections 里核对 / 修改高亮面组 → Ctrl+S 保存并关闭 Workbench → 点『读回我的修改并同步』」；
   - NS 映射列表：`PV_固定面B ← 固定约束（原 1 个面）` 等（v252 无逐组颜色 API，按 NS 名区分）。
3. 在 Workbench 里修改后保存关闭（正常关闭窗口），回界面点「读回我的修改并同步」：
   - 调 `sync-selections-from-project`，显示 diff 摘要（如「固定约束：保持 1 个面；载荷面：改为 3 个面（+2 / -1）」）；
   - 成功后界面重载工况（磁盘上的 `case.yaml` 已被后端原子更新）。

## 3. 目录与证据边界

```text
<run_root>/reviews/<study_id>/<review_id>/     [临时] 重型 Workbench 工程（proj.wbpj + proj_files，约 7 MB）
    project.wbpj 等由 Workbench 生成             sync 成功后整目录删除；失败时保留供重试/诊断
    review_manifest.json
    review_setup_result.json / journal_log.txt / ...（本次运行的批处理证据）
    sync_round/                                  重开读回时的 journal、mech_read.py、readback.json

<study>/04_preview/<review_id>/                [轻量证据] 保留
    review_manifest.json                          打开时写入
    sync_result.json                              同步后写入（changes / summary / 前后 case sha256）
```

不写 `runs/`，不改源码目录。

## 4. v252 真机探针证据（2026-12-28）

探针脚本与结果在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/probes/batch3_20261228/`（工作区外；未进仓库）：

| 项 | 实测结论 |
|---|---|
| 建工程 | `run_workbench_mechanical_batch(template="Static Structural", finalize_update=False)` 成功；`proj.wbpj` 约 50 KB，`proj` 目录 7.1 MB；系统名 `SYS` + `Geometry` |
| NamedSelection | `model.AddNamedSelection()` → `ns.Name` → `ns.Location = CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)`（`Ids`）可写；`model.GetChildren(DataModelObjectCategory.NamedSelection, True)` 可列；**中文名**（`PV_固定面B`）可创建、保存、重开读回 |
| 重开读取 | `Open(FilePath=proj.wbpj)` → `GetAllSystems()` 找 `SYS` → `GetContainer(ComponentName="Model")` → `SendCommand(Language="Python", Command=script)`；约 25–35 秒/轮 |
| 修改→保存→读回 | 改 `PV_loads` 的 ids 与 `Force.Location.Ids` → `model.Exit()` → `Save(FilePath=proj, Overwrite=True)` → 重开读回一致 |
| 载荷/约束对象 | `FixedSupport`/`Force` 的 `Location.Ids` 可读；**没有** `ScopingMethod` / `NamedSelection` 属性（AttributeError），全局也没有 `ScopingMethodEnum` |
| GUI | `RunWB2.exe -F <proj>` 打开 Workbench **项目页**（原理图）；`sys.Edit()` 不存在（`'DataReference' object has no attribute 'Edit'`）；脚本异常会让 Workbench 退出 |
| 锁 | GUI 打开时 `proj_files/.lock` 出现（内容 `\ufeff<用户名>\r\n<主机名>\r\n`）且 `proj.wbpj` 写入被拒（`open(path,"r+b")` → PermissionError）；batch `Open()` 抛中文异常「该项目被 26472@MAVIS 锁定在 …」；正常关闭窗口后进程退出、`.lock` 自动删除；强杀后 `.lock` 残留且 `Open()` 仍报锁定（但 `.wbpj` 可写，可判定残留） |

## 5. 已知限制

- 无法自动进入 Mechanical 3D 视图（需在项目页双击「静态结构」）。
- 无法给不同 NamedSelection 指定颜色（v252 无 API；按 `PV_<规则名>` 名字区分）。
- `sync` 用 PyYAML 全量重写 `case.yaml`（规范化格式、不保留手写注释）；写前校验、失败不替换；仅更新被改动选择器为 `face_ids` 规则。
- 只复核能解析成面编号的规则；`body_ids` / `body_name` 等实体规则不纳入，无法解析的选择器在 `open` 输出 `skipped` 里列出。
- Workbench GUI 打开工程期间不要对该工程并发 `sync` 或 `run-case`（`sync` 会拒绝；见 `SKILL.md` 安全边界）。
- 随机振动基础激励面 = 固定约束面（契约 `reference: base` 无独立激励面字段）；随机振动模块只提供「去修改固定约束面」入口。
