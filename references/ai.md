# cae-auto AI 顾问层（只读）

`next` 是一步到位的离线向导；`ai` 是建立在 `next` 之上的只读顾问。
两者都不启动 ANSYS、不写 `case.yaml`、不改 study 产物、不参与 `TrustState` / 采用资格计算。

## 下一步向导（离线、确定性）

```bash
cae-auto next <study_dir>
cae-auto next <study_dir>/03_case/case.yaml
```

输出 JSON（`schema_version=1.0`）：`stage / headline / next_action / blocking / warnings / steps / details`。

- `stage`：`case_missing`、`inventory_missing`、`case_unconfirmed`、`plan_fix_input`、
  `plan_confirm_required`、`plan_run_convergence`、`study_status_unavailable`、`ready_to_run`、
  `run_needs_review`、`run_needs_adoption`、`results_stale`、`done`。
- `next_action.command` 是 argv 数组（首元素 `cae-auto`）；`manual=true` 表示需要人工/UI 操作
  （例如填写 `case.yaml`、决定 `mesh.decision`、给出采用结论）。
- `steps` 固定 6 项：`inventory / case / plan / run / review / adoption`，状态 `done|todo|blocked|warning`。
- 只读离线：不启动求解、不写文件；目标路径非法退出码 2，其余情况退出码 0。
- 约定：`next` 输出的命令仅作展示，执行仍走既有 CLI 门禁（`plan` / `run-case` / `review-run` / `record-adoption`）。

## AI 顾问（只读，在线可选 + 离线兜底）

**总开关（默认关闭）**：`config/ai.yaml` 的 `enabled: false`（默认）；环境变量
`CAE_AUTO_AI_ENABLED=1/true|0/false` 覆盖。关闭时 `ai ask/diagnose/models` 直接以退出码 2 拒绝、
不发起网络请求；`ai status` 仍只读返回 `enabled=false`。主流程（`next` 向导 / `plan` / `run-case` /
`review-run` / `record-adoption` / `study-status`）完全不受开关影响。UI 设置页有对应的
「启用 AI 助手（只读）」总开关（`Settings.ai_enabled`，默认 false）；关闭时隐藏 AI 面板与 API 配置、
不注入 `CAE_AUTO_AI_*`。

```bash
cae-auto ai status                       # 查看配置（只显示 api_key_set 布尔值）
cae-auto ai models                       # GET {base_url}/models 列出可用模型（只需接口地址+Key）
cae-auto ai ask --question "现在卡在哪？" --study <study_dir>
cae-auto ai diagnose --study <study_dir> # 固定诊断问题，等价于 ai ask
```

可选参数：`--study`、`--case`、`--run-dir`、`--context <file>`（可重复）。
输出 JSON 恒带 `advisory_only: true` 与 `suggested_commands`；`mode` 取值：

| mode | 含义 |
| --- | --- |
| `offline` | 未配置在线接口，使用基于 `next` 的离线规则回答 |
| `llm` | 已配置且请求成功（OpenAI 兼容 `POST {base_url}/chat/completions`） |
| `offline_fallback` | 已配置但请求/解析失败，回退离线规则，`error` 记录原因 |

`ai models` 输出 `{"schema_version","provider","models":[...],"error":null}`；
请求失败时 `models=[]` 且 `error` 已脱敏；未配置接口地址 / Key 时退出码 2。

## 配置（非敏感项在 `config/ai.yaml`，密钥只走环境变量）

```yaml
# config/ai.yaml
base_url: ""   # 示例：https://api.openai.com/v1
model: ""      # 示例：gpt-4o-mini
timeout_s: 60
```

环境变量覆盖 yaml：`CAE_AUTO_AI_BASE_URL`、`CAE_AUTO_AI_MODEL`、`CAE_AUTO_AI_API_KEY`、
`CAE_AUTO_AI_TIMEOUT_S`。

## 安全边界

- `api_key` 只从 `CAE_AUTO_AI_API_KEY` 读取，不写入仓库、不出现在 stdout / JSON / `error` 中。
- 上下文只发送：`study.json` 摘要、`case.yaml` 前 8000 字符、`plan`/`guide` 摘要、
  `review_summary`/`pipeline_result` 摘录与显式 `--context` 文件；总提示上限约 12000 字符，超限截断并注明。
- AI 文本只是建议：不写 `case.yaml`、不执行求解、不替代 `review-run` / `record-adoption` / `TrustState`。
- 任何 AI 输出都不构成采用依据；后续若让 AI 生成 `case.yaml`，必须走"草稿 → 人工确认 → 既有校验"。
