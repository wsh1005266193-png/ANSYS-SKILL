# 向导命令 next 与 AI 顾问层（AI-01）

2027-01-01 定稿。目标：让工作流更直白（一条命令回答"现在卡在哪、下一步做什么"），并把 AI 作为**只读顾问**接入 CLI 与 UI，不改变任何门禁与证据语义。

## 决策

1. **`next` 向导（确定性、离线、只读）**：`cae-auto next <study_dir | case.yaml>` 读取 study 状态，输出 `stage / headline / next_action / blocking / warnings / steps / details`；不启动 ANSYS、不写任何文件；目标非法退出码 2，其余 0。
2. **`ai` 顾问（只读建议，绝不改工况）**：
   - 子命令：`ai status`、`ai models`（`GET {base_url}/models` 只读列模型）、`ai ask --question ...`、`ai diagnose`；
   - 传输：OpenAI 兼容 `POST {base_url}/chat/completions`（标准库 `urllib`，不新增依赖）；
   - 配置：`config/ai.yaml` 提供 `base_url / model / timeout_s`；环境变量 `CAE_AUTO_AI_BASE_URL / CAE_AUTO_AI_MODEL / CAE_AUTO_AI_API_KEY / CAE_AUTO_AI_TIMEOUT_S` 覆盖；`api_key` 只来自环境变量，不写入仓库或输出；
   - 模式：`llm`（在线成功）/ `offline`（未配置，基于 `next` 的规则回答）/ `offline_fallback`（在线失败后降级，`error` 字段记录原因）；
   - 输出恒带 `advisory_only: true` 与 `suggested_commands`；`ai` 不写 `case.yaml`、不执行求解、不参与 `TrustState` / 采用资格计算。
3. **UI 接入**：Rust 白名单加入 `next` 与 `ai`；设置页新增 AI 接口配置（地址 / 模型 / 密钥），经环境变量透传给 CLI；工作区新增「下一步」提示条与「AI 助手」面板（快捷动作：下一步、预检诊断、结果解读、复核建议）。UI 不解析物理/证据，只展示内核返回的 JSON。
4. **边界不变**：任何 AI 文本都不构成采用依据；`review-run` / `record-adoption` / `TrustState` 语义不变。

## 输出契约（schema_version = 1.0）

`next`：

```json
{
  "schema_version": "1.0",
  "study_dir": "...", "study_id": "...",
  "stage": "case_missing|inventory_missing|case_unconfirmed|plan_fix_input|plan_confirm_required|plan_run_convergence|study_status_unavailable|ready_to_run|run_needs_review|run_needs_adoption|results_stale|done",
  "headline": "一句人话",
  "next_action": {"id": "...", "title": "...", "why": "...", "command": ["cae-auto", "..."], "blocking": true, "manual": false},
  "blocking": [{"code": "...", "message": "...", "fix": "..."}],
  "warnings": ["..."],
  "steps": [{"key": "inventory|case|plan|run|review|adoption", "label": "...", "status": "done|todo|blocked|warning"}],
  "details": {}
}
```

`ai ask` / `ai diagnose`：

```json
{
  "schema_version": "1.0",
  "advisory_only": true,
  "mode": "llm|offline|offline_fallback",
  "provider": {"base_url": null, "model": null},
  "question": "...",
  "answer": "中文回答",
  "suggested_commands": [["cae-auto", "..."]],
  "context_sources": ["study.json", "case.yaml", "plan", "guide"],
  "next": {"...next 输出的精简副本..."},
  "error": null
}
```

`ai status`：`{"schema_version":"1.0","configured":false,"provider":{"base_url":null,"model":null,"api_key_set":false},"config_sources":[],"hint":"..."}`。

## 后果与遗留

- 在线回答质量取决于用户配置的模型；离线模式只保证"下一步 + 阻塞原因"可解释，不冒充工程判断。
- 约定：AI 建议中的命令只作展示，执行仍走既有 CLI 门禁；后续若要让 AI 生成 `case.yaml`，必须走"草稿 → 人工确认 → 既有校验"路径。
