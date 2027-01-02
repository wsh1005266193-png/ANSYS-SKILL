---
name: ansys-automation
description: Windows 本机 ANSYS 2025 R2（v252）自动仿真技能入口：受控 run-case 流水线、双决策门、网格收敛、TrustState 复核/采用与离线后处理。用于 ANSYS/Mechanical/Workbench 自动化、网格、手动选面/复核、求解证据和输入校验任务；具体路由、限制与验收以 references/ 和 CLI 输出为准。
disable-model-invocation: true
---

# ANSYS Automation（入口）

本仓库是 Windows 本机 ANSYS 自动仿真的唯一技能源码仓库；主入口为 `cae-auto`（等价 `python -X utf8 -m cae_auto.cli`）。细节按需读取 `references/`，历史全文只归档在 `references/legacy.md`（默认不加载）。

## 硬边界（先看这里）

- 不猜分析链、不替用户选门 1（几何前处理）或门 2（网格方案）、不自动扩频带/改约束/改接触/改材料牌号来“修到通过”。
- 采用/发布必须由责任人明确决定；Core `TrustState` 是采用资格唯一真相，UI/文档不得自行推断。
- 失败关闭：fatal flag（执行失败、manifest/transport 失败、readback mismatch/unavailable、非 Solved、mesh failed、convergence failed、blocking engineering check、未确认接触、材料非法、geometry gate stale/failed）只能 `rejected`。
- standalone（无 `--study` 绑定）默认只产生探索级结论；显式确认（`--accept-standalone`）后最多 `accepted_with_limitations`，不能 formal。
- 旧证据只读保留；不覆盖旧 run/adoption；不拿文档标签或旧真机证据冒充当前 commit 验证。
- `next` 与 `ai`（`ai status|models|ask|diagnose`）只读：不写 `case.yaml`、不启动求解、不参与 `TrustState`/采用资格；AI 输出只是建议，不能替代门禁与人工确认，`api_key` 只走环境变量 `CAE_AUTO_AI_API_KEY` 且不出现在输出。AI 顾问默认关闭（`enabled: false`，`CAE_AUTO_AI_ENABLED` 开关）：关闭时 `ai ask/diagnose/models` 以退出码 2 拒绝且不联网，主流程与 `next` 向导不受影响。

## 停止条件（必须先问用户 / 停下来）

1. **门 1**：模型到位后先问用户 A 不优化 / B 保守 / C 精细；`start-case --decision ...` 必填且来自用户。
2. **门 2**：`plan` 返回 `confirm_required`（退出码 3）或 `fix_input`（退出码 2）时停下修输入/请用户确认；`mesh.decision=ask` 不得求解。
3. `plan` 返回 `run_convergence`：先跑 `mesh-convergence`，不能 `run-case`。
4. 材料：`MODEL_DEFAULT` 需显式 `--allow-model-default-material`；未知牌号默认 `fix_input`（不得当模型默认材料吞掉）。
5. 采用：`review-run` 后先看 `trust_state.adoption_eligibility` 与未决 flags；formal 需显式 operator + reviewer；standalone 有限采用需 `--accept-standalone`。
6. 选面同步：`sync-selections-from-project` 返回 `review_stale` 时必须重新生成复核工程或显式 `--force --force-reason`，不能静默覆盖。

## 命令表（顶层子命令；均支持 `--json-out PATH`）

| 命令 | 用途 |
|---|---|
| `inventory` | 真实 Workbench 盘点 body/face 与 `model_sha256` |
| `doctor` | 离线环境/路径/ANSYS 检查（绝不启动求解） |
| `chains` | 链目录/可行性与 `capability_status` |
| `plan` | 离线预检四态：`fix_input` / `confirm_required` / `run_convergence` / `run_once` |
| `next` | 离线只读下一步向导：读 study 状态，输出 `stage/headline/next_action/blocking`（不写文件、不启动 ANSYS） |
| `ai status\|models\|ask\|diagnose` | 只读 AI 顾问（`models` 拉取 `{base_url}/models` 模型列表；OpenAI 兼容接口 + 离线规则兜底，`advisory_only=true`，不改工况/不参与采用资格） |
| `run-case` | 单次求解；写 `pipeline_result.json` / `run_manifest.json` / `capability_snapshot.json` / `trust_state` |
| `start-case` | 门 1：建 study（单模型 `skip`/`optimize`；`--assembly` 装配模式） |
| `optimize-geometry` | 可选独立几何前处理（子技能 sim-geom-opt） |
| `study-status` | 产物过期、run `stale/geometry_stale/case_stale/result_current`、未登记 manifest 扫描 |
| `study-confirm-case` | 确认当前 `case.yaml` 为 study 基线 |
| `review-run` | 写 `review_summary.json/.md`（含 `trust_state` 与 `engineering_checks`） |
| `record-adoption` | 校验并写 `adoption.json`（保存 `trust_state` 快照、`operator_source`） |
| `mesh-convergence` | 门 2 选项 D：多档收敛研究（`criterion legacy\|gci`，记录质量状态与 `mesh_fingerprints`） |
| `mesh-structural` / `mesh-thermal` | 独立网格预览/评估（不求解） |
| `material-library list\|sync\|add` | 材质牌号库与 Engineering Data XML 管理 |
| `locate-stress-peak` | 离线 RST 峰值定位（多系统需 `--system` 或 `--rst`） |
| `export-viz` | 离线 RST → 3D 可视化 JSON（多系统需 `--system` 或 `--rst`） |
| `bolt-candidates` | 从盘点同轴孔对生成螺栓候选 |
| `suggest-selections` / `preview-selections` | 选面分组/预选建议；Mechanical 3D 高亮 PNG |
| `open-selection-review` / `sync-selections-from-project` / `clean-selection-review` | Workbench 复核工程、读回同步（stale fail-closed / `--force` / `.bak`）、丢弃复核目录 |

## 路由入口

- 能力与链路由：`cae-auto chains --json`、`cae-auto plan` 输出中的 `capability`（`source_state`: `verified_revision` / `dirty_working_tree` / `unverified_revision`，对应“已验证版本 / 当前工作树（未提交） / 未验证”）。
- 每路由输入、选择器用途、限制见 `references/routes/index.md` 与 `references/routes/<route>.md`。

## 标准流程（摘要）

0. 不确定下一步：`cae-auto next <study>`（离线只读：`stage/headline/next_action/blocking`）；已配置在线 AI 时可用 `ai ask --question ... --study <study>` / `ai diagnose --study <study>`（只读建议，不替代门禁）。
1. 门 1：`start-case` 建 study（`01_geometry`、`02_inventory`、`03_case`、`study.json`）；已有 case 可直接用。
2. 补全 `03_case/case.yaml`：按盘点面 ID 写 `selection_rules`；门 2 `mesh.decision` 由用户决定（`ask/default/explicit/convergence`）。`explicit` 无 `quality_gates` 时 mesh=`not_enabled`，只能 limited；显式 `quality_policy: disabled` 也仅 limited + scope。
3. `plan <case> --study <study>`：四态；`fix_input` 退出 2、`confirm_required` 退出 3。
4. `run-case <case> --run-id <新ASCII> --study <study>`：校验 study `geometry_gate`、final model SHA、inventory SHA；standalone 需显式接受探索级。
5. `study-status <study>`：查过期/未登记；换载荷先 `study-confirm-case`，换几何必须重新盘点+选面。
6. `review-run <run_dir>`（需要时 `--convergence-result <path>`）→ 看 `trust_state` / `engineering_checks`；随后按资格 `record-adoption`。
7. `mesh-convergence <case> --run-id <c> --criterion legacy|gci`（要求 `case.mesh.decision=convergence`；level run 归入研究分组）。
8. 选面改面：`suggest-selections` → `preview-selections` → `open-selection-review` → GUI 改 NS → `sync-selections-from-project`；放弃用 `clean-selection-review`。

## 证据与采用（详见 `references/evidence.md`）

- TrustState v1 字段：`execution/numerical/mesh/convergence/acceptance_basis/engineering_checks/geometry_gate/contact_state/material_state/adoption_eligibility/fatal_flags/unresolved_flags/reasons`；schema 见 `schemas/trust_state.schema.json`，ADR 0007/0008。
- `review_summary.json` 顶层含 `trust_state` 与 `engineering_checks`；`adoption.json` 保存写入时 `trust_state` 快照、`operator_source`、`standalone_confirmed`。
- 采用资格：fatal→`reject`（只允许 rejected）；非致命未决→`limited`（scope 必填）；全通过→`formal`（operator+reviewer 必填）；`execution=not_started`→`exploratory`。
- 每个 run 写 `capability_snapshot.json`；`run_manifest.json` 引用其 sha256 并记录 `study_binding`（standalone 写 `bypass_reason/model_source/scope`）；dirty 工作树明确写“不能等同发布验证”。

## 选面（详见 `references/selection.md`）

- 只读建议不写 `case.yaml`；Workbench 复核只建 NamedSelection（`PV_<规则名>`）；同步前校验 case/model/inventory SHA 与目标几何签名，变化返回 `review_stale`；写回统一固化为 `face_ids`（提示 `rule_mode_changed`）并生成 `case.yaml.bak`。

## 文档索引

- `references/workflow.md` 工作流/门/退出码；`references/evidence.md` TrustState/review/adoption/检查；`references/selection.md` 选面 SOP；`references/ai.md` 下一步向导与 AI 顾问；`references/routes/` 路由卡；`references/legacy.md` 历史原文归档。
- `docs/`：`VERIFIED_MATRIX.md`、`WORKFLOW_CHAINS.md`、`MESHING.md`、`SELECTION_REVIEW.md`、`GEOMETRY_OPTIMIZATION.md`、`BOLT_CONNECTIONS.md`、`USER_INPUT_GUIDE.md`、`TRUST_STATE_MAPPING.md`、`adr/`、`reviews/`。
- `GLOSSARY.md` 术语；`CHANGELOG.md` 历史。
