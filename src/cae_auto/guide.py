"""离线、确定性、只读的下一步向导（ADR 0009 / AI-01）。

``build_next_payload(target)`` 接受 study 目录或 ``case.yaml`` 路径，输出
``schema_version / study_dir / study_id / stage / headline / next_action /
blocking / warnings / steps / details``。本模块不启动 ANSYS、不启动 Workbench、
不写任何文件、不访问网络；所有判定只依赖本地文件与 ``cae_auto.pipeline.preview_case``。

stage 判定顺序（自上而下，先命中先返回）：

1. ``inventory_missing``（study.json 损坏变体）：目标是 study 目录但
   ``study.json`` 缺失/损坏，``blocking.code = "study_invalid"``。stage 枚举里没有
   单独的 study_invalid，沿用最早可修复步骤名 ``inventory_missing``。
2. ``inventory_missing``：盘点文件缺失或不可读
   （study 取 ``<study>/02_inventory/observed_inventory.json``；独立 case 取
   其同目录 ``observed_inventory.json``）。
3. ``case_missing``：study 目录下 ``03_case/case.yaml`` 不存在。
4. ``plan_fix_input``：case.yaml 无法解析 / ``preview_case`` 抛异常 /
   预检 ``next_action == "fix_input"``（含 missing selection_rules、mesh 配置错误等）。
5. ``case_unconfirmed``：study 已有确认基线（``confirmed_sha256``）且当前
   ``case.yaml`` 与之不一致，同时尚无成功运行记录（有成功记录时归入后续
   review / adoption / results_stale 链）。
6. ``plan_confirm_required``：预检 ``next_action == "confirm_required"``
   （``mesh.decision=ask`` 待用户决策，或需要显式确认标志，如
   ``allow_model_default_material`` / ``chain_selection``）。
7. ``plan_run_convergence``：预检 ``next_action == "run_convergence"``。
   - 同阶段 ``plan_confirm_required`` + ``allow_model_default_material`` 时若
     ``mesh_gate.decision == "convergence"``，给出的仍是 ``mesh-convergence`` 命令
     （与预检 ``recommended_command`` 一致）。
7b. ``study_status_unavailable``：``study_status`` 计算失败（异常）→ fail-closed，
   不做完成判定，``blocking.code = "study_status_failed"``。
8. ``run_needs_review`` / ``run_needs_adoption`` / ``results_stale`` / ``done`` /
   ``ready_to_run``：
   - 最新 run 失败 → ``ready_to_run``（``blocking.code = "last_run_failed"``，
     以新 run_id 重试）；
   - 无成功 run（或独立 case 目标）→ ``ready_to_run``（``run_pending``）；
   - 最新成功 run 相对当前输入已过期（`stale` / `result_current=false`）→
     ``results_stale``（`blocking.code = "latest_run_stale"`，先以新 run_id 重跑，
     不得对过期结果复核/采用）；
   - 最新成功 run 缺 ``review_summary.json`` → ``run_needs_review``；
   - 有 review 缺 ``adoption.json`` → ``run_needs_adoption``；
   - 有 adoption 但 study_status 或最新 run 显示过期 → ``results_stale``；
   - 全部齐备且未过期 → ``done``。

``steps`` 固定 6 项（inventory / case / plan / run / review / adoption），
每项 ``status ∈ done|todo|blocked|warning``。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import study as study_module
from .pipeline import preview_case

SCHEMA_VERSION = "1.0"
_MESH_ASK_TOKEN = "mesh.decision=ask"
_RUN_ID_PLACEHOLDER = "<new_run_id>"

STEP_DEFS: tuple[tuple[str, str], ...] = (
    ("inventory", "几何盘点 inventory"),
    ("case", "工况文件 case.yaml"),
    ("plan", "离线预检 plan"),
    ("run", "求解运行 run-case"),
    ("review", "结果复核 review-run"),
    ("adoption", "采用结论 record-adoption"),
)

STAGES = (
    "case_missing",
    "inventory_missing",
    "case_unconfirmed",
    "plan_fix_input",
    "plan_confirm_required",
    "plan_run_convergence",
    "study_status_unavailable",
    "ready_to_run",
    "run_needs_review",
    "run_needs_adoption",
    "results_stale",
    "done",
)

_STEP_STATUSES = ("done", "todo", "blocked", "warning")

_CONFIRMATION_FIXES = {
    "allow_model_default_material": (
        "确认允许沿用模型默认材质后，在运行命令中加 --allow-model-default-material。"
    ),
    "mesh_decision": (
        "询问用户网格方案后，把 case.yaml 的 mesh.decision 写成 default / explicit / convergence。"
    ),
    "chain_selection": "在 case.yaml 明确指定 analysis_chain（或改用 workflow 编排）。",
    "allow_non_cylindrical_faces": "确认允许非圆柱面后，按预检提示显式确认并重跑 plan。",
    "study_geometry_gate": "检查 study geometry_gate 与最终模型/盘点绑定后再运行 plan。",
}


class GuideTargetError(ValueError):
    """目标路径非法：不存在，或既不是 study 目录也不是 case.yaml。"""


def _block(code: str, message: str, fix: str) -> dict[str, str]:
    return {"code": code, "message": message, "fix": fix}


def _action(
    action_id: str,
    title: str,
    why: str,
    command: list[str] | None = None,
    *,
    blocking: bool = True,
    manual: bool = False,
) -> dict[str, Any]:
    return {
        "id": action_id,
        "title": title,
        "why": why,
        "command": list(command or []),
        "blocking": bool(blocking),
        "manual": bool(manual),
    }


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        text = str(item)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _command_text(command: list[str]) -> str:
    return " ".join(command)


def _resolve_targets(target: str | Path) -> tuple[Path | None, Path, Path]:
    """把目标解析为 (study_dir|None, case_path, inventory_path)；非法目标抛 GuideTargetError。"""
    if target is None or (isinstance(target, str) and not target.strip()):
        raise GuideTargetError("目标路径为空：请提供 study 目录或 case.yaml 路径")
    raw = Path(target).expanduser()
    if not raw.exists():
        raise GuideTargetError(f"目标不存在: {raw}")
    path = raw.resolve()
    if path.is_dir():
        return (
            path,
            path / "03_case" / "case.yaml",
            path / "02_inventory" / "observed_inventory.json",
        )
    if path.is_file():
        if path.suffix.lower() not in (".yaml", ".yml"):
            raise GuideTargetError(f"目标既不是 study 目录也不是 case.yaml: {path}")
        study_dir: Path | None = None
        if path.parent.name == "03_case" and (path.parent.parent / "study.json").is_file():
            study_dir = path.parent.parent
        if study_dir is not None:
            inventory = study_dir / "02_inventory" / "observed_inventory.json"
        else:
            inventory = path.parent / "observed_inventory.json"
        return study_dir, path, inventory
    raise GuideTargetError(f"目标既不是 study 目录也不是 case.yaml: {path}")


def _payload(
    *,
    study_dir: Path | None,
    study_id: str | None,
    stage: str,
    headline: str,
    next_action: dict[str, Any],
    blocking: list[dict[str, str]],
    warnings: list[str],
    steps: dict[str, str],
    details: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "study_dir": str(study_dir) if study_dir is not None else None,
        "study_id": study_id,
        "stage": stage,
        "headline": headline,
        "next_action": next_action,
        "blocking": blocking,
        "warnings": _dedupe(warnings),
        "steps": [
            {
                "key": key,
                "label": label,
                "status": steps.get(key, "todo"),
            }
            for key, label in STEP_DEFS
        ],
        "details": details,
    }


def _plan_summary(preview: dict[str, Any]) -> dict[str, Any]:
    mesh_gate = preview.get("mesh_gate")
    mesh_summary: dict[str, Any] = {}
    if isinstance(mesh_gate, dict):
        for key in ("declared", "decision", "pending", "options", "note"):
            if key in mesh_gate:
                mesh_summary[key] = mesh_gate[key]
    return {
        "next_action": preview.get("next_action"),
        "next_action_label_zh": preview.get("next_action_label_zh"),
        "blockers": list(preview.get("blockers") or []),
        "required_confirmations": list(preview.get("required_confirmations") or []),
        "route_error": preview.get("route_error"),
        "single_route": preview.get("single_route"),
        "recommended_command": preview.get("recommended_command"),
        "one_shot_supported": preview.get("one_shot_supported"),
        "mesh_gate": mesh_summary,
        "analysis_chain": preview.get("analysis_chain"),
        "capability": preview.get("capability"),
        "study_binding": preview.get("study_binding"),
        "issues": list(preview.get("issues") or []),
    }


def _study_status_summary(status_payload: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(status_payload, dict):
        return None
    runs: list[dict[str, Any]] = []
    for item in status_payload.get("runs") or []:
        if not isinstance(item, dict):
            continue
        runs.append(
            {
                key: item.get(key)
                for key in (
                    "run_id",
                    "kind",
                    "status",
                    "stale",
                    "result_current",
                    "error",
                    "next_step",
                    "retryable",
                    "diff_from_current",
                )
                if key in item
            }
        )
    case_info = status_payload.get("case")
    case_summary: dict[str, Any] = {}
    if isinstance(case_info, dict):
        for key in (
            "path",
            "relative_path",
            "sha256_actual",
            "sha256_recorded",
            "confirmed_sha256",
        ):
            if key in case_info:
                case_summary[key] = case_info[key]
    return {
        "status": status_payload.get("status"),
        "stale_reasons": list(status_payload.get("stale_reasons") or []),
        "next_step": status_payload.get("next_step"),
        "draft_state": status_payload.get("draft_state"),
        "geometry_stale": status_payload.get("geometry_stale"),
        "case_stale": status_payload.get("case_stale"),
        "case": case_summary,
        "runs": runs,
        "unregistered_runs": list(status_payload.get("unregistered_runs") or []),
    }


def _plan_preview_issue_warnings(preview: dict[str, Any]) -> list[str]:
    messages: list[str] = []
    for issue in preview.get("issues") or []:
        if isinstance(issue, dict) and issue.get("severity") == "warning":
            text = str(issue.get("message") or "")
            if text:
                messages.append(text)
    binding = preview.get("study_binding")
    if isinstance(binding, dict):
        for item in binding.get("warnings") or []:
            text = str(item)
            if text:
                messages.append(text)
    return messages


def _needs_convergence(preview: dict[str, Any]) -> bool:
    """预检是否按网格收敛研究执行：``next_action`` 或 ``mesh_gate.decision`` 任一为 convergence。"""
    if preview.get("next_action") == "run_convergence":
        return True
    mesh_gate = preview.get("mesh_gate")
    return isinstance(mesh_gate, dict) and mesh_gate.get("decision") == "convergence"


def _run_command(
    preview: dict[str, Any],
    case_path: Path,
    study_dir: Path | None,
    *,
    allow_model_default_material: bool = False,
) -> list[str]:
    study_args = ["--study", str(study_dir)] if study_dir is not None else []
    if _needs_convergence(preview):
        command = [
            "cae-auto",
            "mesh-convergence",
            str(case_path),
            "--run-id",
            _RUN_ID_PLACEHOLDER,
            *study_args,
        ]
    else:
        command = [
            "cae-auto",
            "run-case",
            str(case_path),
            "--run-id",
            _RUN_ID_PLACEHOLDER,
            *study_args,
        ]
    if allow_model_default_material:
        command.append("--allow-model-default-material")
    return command


def _plan_command(case_path: Path, study_dir: Path | None) -> list[str]:
    command = ["cae-auto", "plan", str(case_path)]
    if study_dir is not None:
        command.extend(["--study", str(study_dir)])
    return command


class _GuideContext:
    """一次 next 计算的共享状态（路径 / steps / warnings / blocking / details）。"""

    def __init__(
        self,
        *,
        study_dir: Path | None,
        case_path: Path,
        inventory_path: Path,
        target: str | Path,
    ) -> None:
        self.study_dir = study_dir
        self.case_path = case_path
        self.inventory_path = inventory_path
        self.study_id: str | None = None
        self.steps: dict[str, str] = {key: "todo" for key, _ in STEP_DEFS}
        self.warnings: list[str] = []
        self.blocking: list[dict[str, str]] = []
        self.details: dict[str, Any] = {
            "target": str(Path(target).expanduser().resolve()),
            "study_dir": str(study_dir) if study_dir is not None else None,
            "study_id": None,
            "case_path": str(case_path),
            "inventory_path": str(inventory_path),
            "study_error": None,
            "study_status": None,
            "plan": None,
            "latest_run": None,
            "run_dir": None,
            "review_summary_path": None,
            "adoption_path": None,
        }

    def payload(
        self, *, stage: str, headline: str, next_action: dict[str, Any]
    ) -> dict[str, Any]:
        return _payload(
            study_dir=self.study_dir,
            study_id=self.study_id,
            stage=stage,
            headline=headline,
            next_action=next_action,
            blocking=self.blocking,
            warnings=self.warnings,
            steps=self.steps,
            details=self.details,
        )


def _stage_pre_plan(
    ctx: _GuideContext,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """步骤 1-3：study.json / inventory / case.yaml 存在性；返回 (提前返回 payload, study_data)。"""
    study_data: dict[str, Any] | None = None

    # 1. study.json 读取（仅目录目标 / 带 study 的 case 目标）
    if ctx.study_dir is not None:
        try:
            study_data = study_module.load_study(ctx.study_dir)
        except (FileNotFoundError, ValueError, OSError) as exc:
            error_text = str(exc)
            ctx.details["study_error"] = error_text
            ctx.steps["inventory"] = "blocked"
            ctx.blocking.append(
                _block(
                    "study_invalid",
                    f"study.json 缺失或损坏: {error_text}",
                    "修复 study.json（schema_version=1.0、合法 study_id、model/inventory/case 路径与哈希），"
                    "或重新运行 cae-auto start-case 生成 study 结构。",
                )
            )
            if not ctx.inventory_path.is_file():
                ctx.blocking.append(
                    _block(
                        "inventory_missing",
                        f"盘点文件不存在: {ctx.inventory_path}",
                        "补齐 02_inventory/observed_inventory.json（或重新 start-case / inventory）。",
                    )
                )
            return (
                ctx.payload(
                    stage="inventory_missing",
                    headline="study.json 缺失或损坏，无法确认研究状态",
                    next_action=_action(
                        "repair_study",
                        "修复或重建 study（study.json 无效）",
                        error_text,
                        command=[],
                        manual=True,
                    ),
                ),
                None,
            )
        study_id = study_data.get("study_id")
        if isinstance(study_id, str):
            ctx.details["study_id"] = study_id
    ctx.study_id = ctx.details["study_id"]

    # 2. inventory
    if not ctx.inventory_path.is_file():
        ctx.steps["inventory"] = "blocked"
        ctx.blocking.append(
            _block(
                "inventory_missing",
                f"盘点文件不存在: {ctx.inventory_path}",
                f"先运行 cae-auto inventory {ctx.case_path} --run-id <run_id> 生成盘点，"
                "或重新运行 cae-auto start-case 生成 study 结构。",
            )
        )
        if not ctx.case_path.is_file():
            ctx.steps["case"] = "blocked"
            ctx.blocking.append(
                _block(
                    "case_missing",
                    f"case.yaml 不存在: {ctx.case_path}",
                    "在 03_case/case.yaml 写入工况（可参考 cases/_benchmarks 样例），"
                    "或重新运行 cae-auto start-case 生成骨架。",
                )
            )
            return (
                ctx.payload(
                    stage="inventory_missing",
                    headline="study 缺少盘点与工况文件，请先补齐 study 目录",
                    next_action=_action(
                        "repair_study",
                        "补齐 study 产物（盘点 / case.yaml）",
                        f"缺少 {ctx.inventory_path.name} 与 {ctx.case_path.name}",
                        command=[],
                        manual=True,
                    ),
                ),
                None,
            )
        command = [
            "cae-auto",
            "inventory",
            str(ctx.case_path),
            "--run-id",
            _RUN_ID_PLACEHOLDER,
        ]
        return (
            ctx.payload(
                stage="inventory_missing",
                headline="缺少几何盘点 observed_inventory.json",
                next_action=_action(
                    "run_inventory",
                    "生成几何盘点（inventory）",
                    f"盘点文件不存在: {ctx.inventory_path}",
                    command=command,
                    manual=False,
                ),
            ),
            None,
        )
    inventory_error: str | None = None
    try:
        inventory_data = json.loads(ctx.inventory_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        inventory_data = None
        inventory_error = f"盘点文件无法解析: {exc}"
    if inventory_error is None and not isinstance(inventory_data, dict):
        inventory_error = f"盘点文件顶层不是 JSON 对象: {ctx.inventory_path}"
    if inventory_error is not None:
        ctx.steps["inventory"] = "blocked"
        ctx.blocking.append(
            _block(
                "inventory_unreadable",
                inventory_error,
                f"重新生成盘点: cae-auto inventory {ctx.case_path} --run-id <run_id>。",
            )
        )
        command = (
            ["cae-auto", "inventory", str(ctx.case_path), "--run-id", _RUN_ID_PLACEHOLDER]
            if ctx.case_path.is_file()
            else []
        )
        return (
            ctx.payload(
                stage="inventory_missing",
                headline="几何盘点文件不可读，需要重新生成",
                next_action=_action(
                    "run_inventory",
                    "重新生成几何盘点（inventory）",
                    inventory_error,
                    command=command,
                    manual=not command,
                ),
            ),
            None,
        )
    ctx.steps["inventory"] = "done"

    # 3. case.yaml 存在性
    if not ctx.case_path.is_file():
        ctx.steps["case"] = "blocked"
        ctx.blocking.append(
            _block(
                "case_missing",
                f"case.yaml 不存在: {ctx.case_path}",
                "在 03_case/ 下写入 case.yaml（materials / loads / supports / selection_rules / mesh），"
                "可参考 cases/_benchmarks 样例；或重新运行 cae-auto start-case 生成骨架。",
            )
        )
        return (
            ctx.payload(
                stage="case_missing",
                headline="缺少工况文件 03_case/case.yaml",
                next_action=_action(
                    "author_case",
                    "编写 03_case/case.yaml",
                    f"未找到 {ctx.case_path}",
                    command=[],
                    manual=True,
                ),
            ),
            None,
        )
    return None, study_data


def _preview_plan(
    ctx: _GuideContext,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """步骤 4：调用 preview_case（异常转结构化 blocking）；返回 (提前返回 payload, preview)。"""
    preview: dict[str, Any] | None = None
    preview_error: str | None = None
    try:
        preview = preview_case(
            ctx.case_path,
            inventory_path=ctx.inventory_path,
            study_dir=ctx.study_dir,
        )
    except Exception as exc:  # noqa: BLE001 - 预检异常必须转结构化 blocking
        preview_error = f"{type(exc).__name__}: {exc}"
    ctx.details["plan_case_path"] = str(ctx.case_path)

    if preview is None or preview_error is not None:
        ctx.steps["case"] = "blocked"
        ctx.steps["plan"] = "blocked"
        message = preview_error or "preview_case 未返回结果"
        ctx.blocking.append(
            _block(
                "case_invalid",
                f"case.yaml 无法通过预检: {message}",
                "按错误修正 case.yaml（必填项 / 字段取值 / 选择规则），再运行 "
                f"{_command_text(_plan_command(ctx.case_path, ctx.study_dir))} 复核。",
            )
        )
        return (
            ctx.payload(
                stage="plan_fix_input",
                headline="case.yaml 无法解析或未通过预检，需要修正输入",
                next_action=_action(
                    "fix_case",
                    "修正 case.yaml 使预检通过",
                    message.splitlines()[0][:300],
                    command=_plan_command(ctx.case_path, ctx.study_dir),
                    manual=True,
                ),
            ),
            None,
        )

    ctx.details["plan"] = _plan_summary(preview)
    ctx.warnings.extend(_plan_preview_issue_warnings(preview))
    return None, preview


def _fix_input_payload(
    ctx: _GuideContext, preview: dict[str, Any]
) -> dict[str, Any] | None:
    """预检 next_action == fix_input：汇总 blockers 并返回修复输入 payload。"""
    if preview.get("next_action") != "fix_input":
        return None
    ctx.steps["case"] = "blocked"
    ctx.steps["plan"] = "blocked"
    for item in preview.get("blockers") or []:
        text = str(item)
        code = "mesh_decision" if _MESH_ASK_TOKEN in text else "plan_blocker"
        ctx.blocking.append(
            _block(
                code,
                text,
                _CONFIRMATION_FIXES.get(
                    code,
                    f"按提示修正 case.yaml 后重跑 plan: {_command_text(_plan_command(ctx.case_path, ctx.study_dir))}",
                ),
            )
        )
    route_error = preview.get("route_error")
    if route_error:
        ctx.blocking.append(
            _block(
                "route_error",
                f"route 判定失败: {route_error}",
                "按错误修正 case.yaml 的 analysis_chain / 载荷 / 支撑配置。",
            )
        )
    if not ctx.blocking:
        ctx.blocking.append(
            _block(
                "plan_blocker",
                "预检判定需要修改输入（fix_input）",
                f"运行 {_command_text(_plan_command(ctx.case_path, ctx.study_dir))} 查看详情。",
            )
        )
    first_message = ctx.blocking[0]["message"]
    return ctx.payload(
        stage="plan_fix_input",
        headline="预检未通过：需要修正工况输入",
        next_action=_action(
            "fix_input",
            "按预检阻塞项修正 case.yaml",
            first_message[:300],
            command=_plan_command(ctx.case_path, ctx.study_dir),
            manual=True,
        ),
    )


def _compute_study_status(
    ctx: _GuideContext, study_data: dict[str, Any] | None
) -> tuple[dict[str, Any] | None, str | None]:
    """读取 study_status（异常降级为 warnings + 返回 status_error 供 fail-closed）。"""
    status_payload: dict[str, Any] | None = None
    status_error: str | None = None
    if ctx.study_dir is not None and study_data is not None:
        try:
            status_payload = study_module.study_status(ctx.study_dir)
        except Exception as exc:  # noqa: BLE001 - study_status 异常降级为警告
            status_error = f"{type(exc).__name__}: {exc}"
            ctx.warnings.append(f"study_status 计算失败: {status_error}")
        ctx.details["study_status"] = _study_status_summary(status_payload)
    return status_payload, status_error


def _study_status_unavailable_payload(
    ctx: _GuideContext, status_error: str | None
) -> dict[str, Any] | None:
    """study_status 异常 → fail-closed，不做 done 判定。"""
    if status_error is None or ctx.study_dir is None:
        return None
    status_command = ["cae-auto", "study-status", str(ctx.study_dir)]
    ctx.blocking.append(
        _block(
            "study_status_failed",
            f"study_status 计算失败: {status_error}",
            "先排查 study.json / 运行目录并运行 "
            f"{_command_text(status_command)} 确认状态后重试 next。",
        )
    )
    ctx.steps["run"] = "warning"
    return ctx.payload(
        stage="study_status_unavailable",
        headline="无法计算 study 状态：需先排查 status 错误（不做完成判定）",
        next_action=_action(
            "diagnose_study_status",
            "排查 study_status 错误（只读）",
            f"study_status 抛出异常: {status_error}",
            command=status_command,
            manual=True,
        ),
    )


def _latest_run_state(
    ctx: _GuideContext,
    study_data: dict[str, Any] | None,
    status_runs: dict[Any, dict[str, Any]],
) -> tuple[dict[str, Any] | None, Path | None]:
    """取 study.json 中最后一条非收敛档 run 的摘要与目录。"""
    raw_runs: list[dict[str, Any]] = []
    if isinstance(study_data, dict) and isinstance(study_data.get("runs"), list):
        raw_runs = [item for item in study_data["runs"] if isinstance(item, dict)]
    non_level = [
        item for item in raw_runs if item.get("kind") != "mesh-convergence-level"
    ]
    chosen_run = (non_level or raw_runs)[-1] if (non_level or raw_runs) else None
    run_dir_path: Path | None = None
    latest_run: dict[str, Any] | None = None
    if chosen_run is None:
        return latest_run, run_dir_path
    raw_dir = chosen_run.get("run_dir")
    if isinstance(raw_dir, str) and raw_dir.strip():
        candidate = Path(raw_dir)
        if not candidate.is_absolute() and ctx.study_dir is not None:
            candidate = ctx.study_dir / candidate
        run_dir_path = candidate
    run_id = chosen_run.get("run_id")
    status_entry = status_runs.get(run_id) if isinstance(run_id, str) else None
    latest_run = {
        "run_id": run_id,
        "kind": chosen_run.get("kind"),
        "status": chosen_run.get("status"),
        "run_dir": str(run_dir_path) if run_dir_path is not None else None,
        "run_dir_exists": bool(run_dir_path is not None and run_dir_path.is_dir()),
        "error": chosen_run.get("error"),
        "next_step": chosen_run.get("next_step"),
        "stale": bool(status_entry.get("stale")) if status_entry else None,
        "result_current": (
            bool(status_entry.get("result_current")) if status_entry else None
        ),
        "review_summary_exists": bool(
            run_dir_path is not None
            and (run_dir_path / "review_summary.json").is_file()
        ),
        "adoption_exists": bool(
            run_dir_path is not None and (run_dir_path / "adoption.json").is_file()
        ),
    }
    ctx.details["latest_run"] = latest_run
    if run_dir_path is not None:
        ctx.details["run_dir"] = str(run_dir_path)
        ctx.details["review_summary_path"] = str(run_dir_path / "review_summary.json")
        ctx.details["adoption_path"] = str(run_dir_path / "adoption.json")
    return latest_run, run_dir_path


def _case_unconfirmed_payload(
    ctx: _GuideContext, status_payload: dict[str, Any] | None
) -> dict[str, Any] | None:
    """步骤 5：已有确认基线但当前 case 被改动且无成功运行。"""
    case_status = (status_payload or {}).get("case") if status_payload else None
    confirmed_sha = (
        case_status.get("confirmed_sha256") if isinstance(case_status, dict) else None
    )
    actual_sha = case_status.get("sha256_actual") if isinstance(case_status, dict) else None
    has_succeeded_run = any(
        isinstance(item, dict) and item.get("status") == "succeeded"
        for item in ((status_payload or {}).get("runs") or [])
    )
    if not (
        ctx.study_dir is not None
        and isinstance(confirmed_sha, str)
        and confirmed_sha.strip()
        and isinstance(actual_sha, str)
        and actual_sha.strip()
        and confirmed_sha.strip().lower() != actual_sha.strip().lower()
        and not has_succeeded_run
    ):
        return None
    ctx.steps["case"] = "warning"
    confirm_cmd = ["cae-auto", "study-confirm-case", str(ctx.study_dir)]
    ctx.blocking.append(
        _block(
            "case_unconfirmed",
            "case.yaml 的 SHA-256 与 study 确认基线不一致（当前为未确认草稿）",
            "若改动仅涉及载荷/网格且几何未变，运行 "
            f"{_command_text(confirm_cmd)} 更新基线；否则继续修改 case.yaml 后重新 plan/run。",
        )
    )
    return ctx.payload(
        stage="case_unconfirmed",
        headline="case.yaml 已相对确认基线改动，需要重新确认基线",
        next_action=_action(
            "confirm_case",
            "确认工况基线（study-confirm-case）",
            "case.yaml 与 study 的 confirmed_sha256 不一致，且尚无成功的运行记录。",
            command=confirm_cmd,
            manual=False,
        ),
    )


def _confirm_required_payload(
    ctx: _GuideContext, preview: dict[str, Any], plan_next: Any, ask_message: str
) -> dict[str, Any] | None:
    """步骤 6：预检 next_action == confirm_required。"""
    if plan_next != "confirm_required":
        return None
    confirmations = [str(item) for item in (preview.get("required_confirmations") or [])]
    mesh_gate = preview.get("mesh_gate") if isinstance(preview.get("mesh_gate"), dict) else {}
    mesh_pending = bool(mesh_gate.get("pending"))
    if mesh_pending:
        ctx.blocking.append(
            _block(
                "mesh_decision",
                ask_message,
                _CONFIRMATION_FIXES["mesh_decision"],
            )
        )
    for item in confirmations:
        if item == "mesh_decision" and mesh_pending:
            continue
        ctx.blocking.append(
            _block(
                "confirmation",
                f"需要用户显式确认: {item}",
                _CONFIRMATION_FIXES.get(item, "按预检提示显式确认后重跑 plan。"),
            )
        )
    for item in preview.get("blockers") or []:
        text = str(item)
        if _MESH_ASK_TOKEN in text and mesh_pending:
            continue
        ctx.blocking.append(
            _block(
                "plan_blocker",
                text,
                f"按提示修正后重跑 plan: {_command_text(_plan_command(ctx.case_path, ctx.study_dir))}",
            )
        )
    needs_model_default_flag = "allow_model_default_material" in confirmations
    if mesh_pending:
        next_action = _action(
            "decide_mesh",
            "选择网格方案（mesh.decision=ask）",
            ask_message,
            command=[],
            manual=True,
        )
        headline = "预检待用户决策：mesh.decision=ask 需要选择网格方案"
    elif needs_model_default_flag:
        command = _run_command(
            preview,
            ctx.case_path,
            ctx.study_dir,
            allow_model_default_material=True,
        )
        next_action = _action(
            "confirm_and_run",
            "显式确认后运行（--allow-model-default-material）",
            "预检需要显式确认沿用模型默认材质。",
            command=command,
            manual=False,
        )
        headline = "预检待显式确认：需在运行命令中加 --allow-model-default-material"
    else:
        first = ctx.blocking[0]["message"] if ctx.blocking else "预检需要显式确认"
        next_action = _action(
            "confirm_required",
            "按预检提示人工确认后再运行",
            first[:300],
            command=[],
            manual=True,
        )
        headline = "预检待确认：需要人工确认后才能运行"
    return ctx.payload(
        stage="plan_confirm_required",
        headline=headline,
        next_action=next_action,
    )


def _run_convergence_payload(
    ctx: _GuideContext, preview: dict[str, Any], plan_next: Any
) -> dict[str, Any] | None:
    """步骤 7：预检 next_action == run_convergence。"""
    if plan_next != "run_convergence":
        return None
    command = _run_command(preview, ctx.case_path, ctx.study_dir)
    ctx.blocking.append(
        _block(
            "run_pending",
            "网格门 decision=convergence：需完成网格收敛研究（2-5 档网格）后才有可复核结果",
            f"运行 {_command_text(command)}（--run-id 换成新 id）。",
        )
    )
    return ctx.payload(
        stage="plan_run_convergence",
        headline="预检通过：网格门要求先做网格收敛研究",
        next_action=_action(
            "run_convergence",
            "运行网格收敛研究（mesh-convergence）",
            str(preview.get("next_action_label_zh") or "做收敛研究"),
            command=command,
            manual=False,
        ),
    )


def _run_once_payload(
    ctx: _GuideContext,
    preview: dict[str, Any],
    status_payload: dict[str, Any] | None,
    status_runs: dict[Any, dict[str, Any]],
    latest_run: dict[str, Any] | None,
    run_dir_path: Path | None,
) -> dict[str, Any]:
    """步骤 8：ready_to_run / review / adoption / stale / done。"""

    def _retry_ready(
        *,
        headline: str,
        action_id: str,
        title: str,
        why: str,
        code: str,
        message: str,
        fix: str,
        run_status: str,
    ) -> dict[str, Any]:
        command = _run_command(preview, ctx.case_path, ctx.study_dir)
        ctx.blocking.append(_block(code, message, fix))
        ctx.steps["run"] = run_status
        return ctx.payload(
            stage="ready_to_run",
            headline=headline,
            next_action=_action(
                action_id,
                title,
                why[:300],
                command=command,
                manual=False,
            ),
        )

    if latest_run is None:
        command = _run_command(preview, ctx.case_path, ctx.study_dir)
        reason = (
            "目标为独立 case（无 study），运行结果不会登记到 study"
            if ctx.study_dir is None
            else "尚未完成求解运行（study.json 无 run 记录）"
        )
        return _retry_ready(
            headline="预检通过，可以运行工况（run-case）",
            action_id="run_case",
            title="运行工况（run-case）",
            why=str(preview.get("next_action_label_zh") or "可单次运行"),
            code="run_pending",
            message=reason,
            fix=f"运行 {_command_text(command)}（--run-id 换成新 id）。",
            run_status="todo",
        )

    latest_status = latest_run.get("status")
    if latest_status != "succeeded":
        error_text = str(latest_run.get("error") or f"运行状态: {latest_status}")
        return _retry_ready(
            headline="最新运行失败：修复后以新的 run_id 重试",
            action_id="retry_run",
            title="修复后以新 run_id 重试运行",
            why=error_text,
            code="last_run_failed",
            message=f"最新运行 {latest_run.get('run_id')} 失败: {error_text}",
            fix=(
                "按错误修正输入/环境后，使用新的 --run-id 重新运行（旧 run_id 不可复用）；"
                "可先跑 cae-auto plan 复核输入变化。"
            ),
            run_status="blocked",
        )

    ctx.steps["run"] = "done" if latest_run.get("result_current") is not False else "warning"
    if latest_run.get("stale"):
        ctx.warnings.append(
            f"最新运行 {latest_run.get('run_id')} 相对当前输入已过期（diff: "
            f"{status_runs.get(str(latest_run.get('run_id')), {}).get('diff_from_current') or 'unknown'}）。"
        )

    latest_diff = status_runs.get(str(latest_run.get("run_id")), {}).get("diff_from_current")
    if (
        latest_run.get("stale") or latest_run.get("result_current") is False
    ) and not (
        latest_run.get("review_summary_exists") and latest_run.get("adoption_exists")
    ):
        # 过期运行不能进入复核/采用：先重跑当前 case，否则会把旧输入的结论当成本次结果。
        command = _run_command(preview, ctx.case_path, ctx.study_dir)
        diff_text = str(latest_diff or "unknown")
        ctx.blocking.append(
            _block(
                "latest_run_stale",
                f"最新运行 {latest_run.get('run_id')} 相对当前输入已过期（diff: {diff_text}）；"
                "过期运行不能复核/采用，应先用新 run_id 重跑当前 case。",
                f"使用新 run_id 重新运行: {_command_text(command)}；"
                "若当前 case 改动并非本意，先恢复/修正 case.yaml 再重新预检。",
            )
        )
        return ctx.payload(
            stage="results_stale",
            headline="最新运行结果已过期：先重新运行，再做复核与采用",
            next_action=_action(
                "rerun_stale",
                "重新运行以刷新结果",
                "过期原因: " + diff_text,
                command=command,
                manual=False,
            ),
        )

    if not latest_run.get("review_summary_exists"):
        if not latest_run.get("run_dir_exists"):
            return _retry_ready(
                headline="运行目录缺失：需要以新的 run_id 重新运行",
                action_id="retry_run",
                title="重新运行（运行目录缺失）",
                why=f"study.json 记录的 run_dir 不存在: {latest_run.get('run_dir')}",
                code="run_dir_missing",
                message=f"最新 run {latest_run.get('run_id')} 的运行目录不存在: {latest_run.get('run_dir')}",
                fix="使用新的 --run-id 重新运行，并以新运行产物为准。",
                run_status="blocked",
            )
        ctx.steps["review"] = "todo"
        ctx.blocking.append(
            _block(
                "review_missing",
                f"最新运行 {latest_run.get('run_id')} 尚未生成 review_summary.json",
                f"运行 cae-auto review-run {run_dir_path}。",
            )
        )
        return ctx.payload(
            stage="run_needs_review",
            headline="运行已完成：下一步生成结果复核摘要（review-run）",
            next_action=_action(
                "review_run",
                "生成结果复核摘要（review-run）",
                f"运行 {latest_run.get('run_id')} 成功，但缺少 review_summary.json。",
                command=["cae-auto", "review-run", str(run_dir_path)],
                manual=False,
            ),
        )
    ctx.steps["review"] = "done"

    if not latest_run.get("adoption_exists"):
        ctx.steps["adoption"] = "todo"
        ctx.blocking.append(
            _block(
                "adoption_missing",
                f"最新运行 {latest_run.get('run_id')} 尚无 adoption.json（采用结论未记录）",
                "由人工/评审决定后运行 cae-auto record-adoption "
                f"{run_dir_path} --decision <accepted_for_engineering|accepted_with_limitations|rejected> "
                "--reason <理由> --scope <适用范围> --operator <操作人> --reviewer <评审人>。",
            )
        )
        return ctx.payload(
            stage="run_needs_adoption",
            headline="复核摘要已就绪：下一步由人工记录采用结论（record-adoption）",
            next_action=_action(
                "record_adoption",
                "记录采用结论（需人工决定）",
                "review_summary.json 已有，但尚无 adoption.json；采用结论必须由人/评审给出，next 与 AI 不代填。",
                command=[
                    "cae-auto",
                    "record-adoption",
                    str(run_dir_path),
                    "--decision",
                    "<accepted_for_engineering|accepted_with_limitations|rejected>",
                    "--reason",
                    "<理由>",
                    "--scope",
                    "<适用范围>",
                    "--operator",
                    "<操作人>",
                    "--reviewer",
                    "<评审人>",
                ],
                manual=True,
            ),
        )
    ctx.steps["adoption"] = "done"

    stale_reasons = list((status_payload or {}).get("stale_reasons") or [])
    latest_stale = bool(latest_run.get("stale")) or latest_run.get("result_current") is False
    if stale_reasons or latest_stale:
        reasons = stale_reasons or ["latest_run_stale"]
        command = _run_command(preview, ctx.case_path, ctx.study_dir)
        ctx.blocking.append(
            _block(
                "results_stale",
                "已采用的结果相对当前输入已过期: " + ", ".join(reasons),
                f"更新产物后使用新 run_id 重新运行: {_command_text(command)}；"
                "若仅改动 case 载荷/网格且几何未变，是否只更新确认基线由人工判断。",
            )
        )
        status_next = (status_payload or {}).get("next_step")
        if isinstance(status_next, str) and status_next:
            ctx.warnings.append(status_next)
        return ctx.payload(
            stage="results_stale",
            headline="结果已过期：需要更新产物并重新运行",
            next_action=_action(
                "rerun_stale",
                "重新运行以刷新结果",
                "过期原因: " + ", ".join(reasons),
                command=command,
                manual=False,
            ),
        )

    return ctx.payload(
        stage="done",
        headline="研究流程已齐备：盘点、工况、运行、复核与采用结论均完成且未过期",
        next_action=_action(
            "done",
            "无需进一步操作",
            "全部步骤已完成且结果未过期；如需修改 case/几何请重新预检。",
            command=[],
            blocking=False,
            manual=False,
        ),
    )


def build_next_payload(target: str | Path) -> dict[str, Any]:
    """返回离线向导输出（纯函数式只读；不修改任何文件）。"""
    study_dir, case_path, inventory_path = _resolve_targets(target)
    ctx = _GuideContext(
        study_dir=study_dir,
        case_path=case_path,
        inventory_path=inventory_path,
        target=target,
    )

    early, study_data = _stage_pre_plan(ctx)
    if early is not None:
        return early

    early, preview = _preview_plan(ctx)
    if early is not None:
        return early
    assert preview is not None

    early = _fix_input_payload(ctx, preview)
    if early is not None:
        return early

    ctx.steps["case"] = "done"
    ctx.steps["plan"] = "done"

    status_payload, status_error = _compute_study_status(ctx, study_data)
    early = _study_status_unavailable_payload(ctx, status_error)
    if early is not None:
        return early

    status_runs = {
        item.get("run_id"): item
        for item in ((status_payload or {}).get("runs") or [])
        if isinstance(item, dict) and isinstance(item.get("run_id"), str)
    }
    latest_run, run_dir_path = _latest_run_state(ctx, study_data, status_runs)

    early = _case_unconfirmed_payload(ctx, status_payload)
    if early is not None:
        return early

    plan_next = preview.get("next_action")
    ask_message = next(
        (
            str(item)
            for item in (preview.get("blockers") or [])
            if _MESH_ASK_TOKEN in str(item)
        ),
        "mesh.decision=ask 待用户决策；请先询问用户网格方案（default / explicit / convergence）后修改 case.mesh",
    )

    early = _confirm_required_payload(ctx, preview, plan_next, ask_message)
    if early is not None:
        return early

    early = _run_convergence_payload(ctx, preview, plan_next)
    if early is not None:
        return early

    return _run_once_payload(
        ctx,
        preview,
        status_payload,
        status_runs,
        latest_run,
        run_dir_path,
    )


__all__ = [
    "GuideTargetError",
    "SCHEMA_VERSION",
    "STAGES",
    "STEP_DEFS",
    "build_next_payload",
]
