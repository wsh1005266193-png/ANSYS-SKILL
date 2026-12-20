"""研究目录（study）与门决策状态文件管理（v0.9.1）。

本模块是离线基础设施：只读写本地 JSON / 文本文件并计算 SHA-256，
不启动 Workbench、不调用 ANSYS，也不依赖第三方库。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STUDY_SCHEMA_VERSION = "1.0"
STUDY_FILENAME = "study.json"
DEFAULT_STUDY_ROOT = Path(
    r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\studies"
)
STUDY_SUBDIRS = ("01_geometry", "02_inventory", "03_case", "runs")
MESH_GATE_DECISIONS = ("ask", "default", "explicit", "convergence")

STUDY_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,47}$"
_STUDY_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")
_HASH_CHUNK_SIZE = 1024 * 1024


def utc_now() -> str:
    """返回 UTC ISO 时间戳（秒精度，YYYY-MM-DDTHH:MM:SSZ）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: str | Path) -> str:
    """返回已存在文件的 SHA-256（小写十六进制）。"""
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"文件不存在或不是普通文件: {target}")
    digest = hashlib.sha256()
    with target.open("rb") as handle:
        while True:
            chunk = handle.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def write_json_atomic(path: str | Path, data: Any) -> Path:
    """原子写入 UTF-8 JSON（先写同目录临时文件，再 os.replace）。"""
    target = Path(path)
    parent = target.parent
    if not parent.is_dir():
        raise FileNotFoundError(f"目标父目录不存在: {parent}")
    try:
        text = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    except (TypeError, ValueError) as exc:
        raise ValueError(f"JSON 序列化失败: {exc}") from exc
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return target


def validate_study_id(study_id: str) -> str:
    """校验 study_id 格式，非法时抛 ValueError。"""
    if not isinstance(study_id, str) or not _STUDY_ID_RE.match(study_id):
        raise ValueError(
            f"study_id 必须匹配 ^[A-Za-z0-9][A-Za-z0-9_.-]{{0,47}}$，收到 {study_id!r}"
        )
    return study_id


def study_dir_for(study_root: str | Path, study_id: str) -> Path:
    """返回解析后的 study 目录路径（不创建），要求路径为纯 ASCII。"""
    validate_study_id(study_id)
    candidate = (Path(study_root).expanduser() / study_id).resolve()
    if not str(candidate).isascii():
        raise ValueError(f"study 路径必须为 ASCII: {candidate}")
    return candidate


def create_study_dir(study_root: str | Path, study_id: str) -> Path:
    """创建全新 study 目录及标准子目录；已存在时抛 FileExistsError。"""
    study_dir = study_dir_for(study_root, study_id)
    if study_dir.exists():
        raise FileExistsError(f"study 目录已存在，拒绝复用: {study_dir}")
    try:
        study_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise FileExistsError(f"study 目录已存在，拒绝复用: {study_dir}") from exc
    for name in STUDY_SUBDIRS:
        (study_dir / name).mkdir(exist_ok=False)
    return study_dir


def load_study(study_dir: str | Path) -> dict[str, Any]:
    """读取并校验 study.json；缺文件抛 FileNotFoundError，非法内容抛 ValueError。"""
    directory = Path(study_dir).expanduser().resolve()
    path = directory / STUDY_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"study.json 不存在: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"study.json 无法解析: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"study.json 顶层必须是 JSON 对象: {path}")
    if data.get("schema_version") != STUDY_SCHEMA_VERSION:
        raise ValueError(
            f"study.json schema_version 必须为 {STUDY_SCHEMA_VERSION!r}，"
            f"收到 {data.get('schema_version')!r}"
        )
    study_id = data.get("study_id")
    if not isinstance(study_id, str) or not _STUDY_ID_RE.match(study_id):
        raise ValueError(f"study.json 缺少合法 study_id，收到 {study_id!r}")
    return data


def save_study(study_dir: str | Path, data: dict[str, Any]) -> None:
    """更新 updated_at 后原子写入 study.json。"""
    if not isinstance(data, dict):
        raise ValueError(f"study 数据必须是 dict，收到 {type(data).__name__}")
    if data.get("schema_version") != STUDY_SCHEMA_VERSION:
        raise ValueError(
            f"study 数据 schema_version 必须为 {STUDY_SCHEMA_VERSION!r}，"
            f"收到 {data.get('schema_version')!r}"
        )
    study_id = data.get("study_id")
    if not isinstance(study_id, str) or not _STUDY_ID_RE.match(study_id):
        raise ValueError(f"study 数据缺少合法 study_id，收到 {study_id!r}")
    directory = Path(study_dir).expanduser().resolve()
    data["updated_at"] = utc_now()
    write_json_atomic(directory / STUDY_FILENAME, data)


def _relative_artifact_path(study_dir: Path, path: str | Path) -> str:
    """study 内产物存相对 study 目录的 POSIX 路径；study 外存绝对路径。"""
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = study_dir / target
    target = target.resolve()
    try:
        return target.relative_to(study_dir).as_posix()
    except ValueError:
        return str(target)


def record_run(
    study_dir: str | Path,
    *,
    run_id: str,
    kind: str,
    run_dir: str | Path,
    status: str,
    case_sha256: str | None = None,
    model_sha256: str | None = None,
    metrics: dict[str, Any] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """按 run_id 去重追加/更新一条运行记录并保存 study.json。"""
    for name, value in (("run_id", run_id), ("kind", kind), ("status", status)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} 必须为非空字符串，收到 {value!r}")
    for name, value in (
        ("case_sha256", case_sha256),
        ("model_sha256", model_sha256),
        ("error", error),
    ):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name} 必须为字符串或 None，收到 {value!r}")
    if metrics is not None and not isinstance(metrics, dict):
        raise ValueError(f"metrics 必须为 dict 或 None，收到 {type(metrics).__name__}")

    directory = Path(study_dir).expanduser().resolve()
    data = load_study(directory)
    runs = data.get("runs")
    if runs is None:
        runs = []
        data["runs"] = runs
    elif not isinstance(runs, list):
        raise ValueError("study.json 的 runs 必须是列表")

    now = utc_now()
    record: dict[str, Any] = {
        "run_id": run_id,
        "kind": kind,
        "run_dir": _relative_artifact_path(directory, run_dir),
        "status": status,
        "case_sha256": case_sha256,
        "model_sha256": model_sha256,
        "metrics": {} if metrics is None else dict(metrics),
        "error": error,
        "recorded_at": now,
        "updated_at": now,
    }
    for index, existing in enumerate(runs):
        if isinstance(existing, dict) and existing.get("run_id") == run_id:
            record["recorded_at"] = existing.get("recorded_at", now)
            runs[index] = record
            break
    else:
        runs.append(record)
    save_study(directory, data)
    return record


def set_mesh_gate(study_dir: str | Path, decision: str) -> dict[str, Any]:
    """更新 study.json 的网格门 decision 并返回更新后的 study 数据。"""
    if decision not in MESH_GATE_DECISIONS:
        raise ValueError(
            f"mesh_gate.decision 必须为 {', '.join(MESH_GATE_DECISIONS)} 之一，"
            f"收到 {decision!r}"
        )
    directory = Path(study_dir).expanduser().resolve()
    data = load_study(directory)
    data["mesh_gate"] = {"decision": decision}
    save_study(directory, data)
    return data


def _sha_equal(first: Any, second: Any) -> bool:
    if not isinstance(first, str) or not isinstance(second, str):
        return False
    return first.strip().lower() == second.strip().lower()


def _sha_changed(recorded: Any, actual: Any) -> bool:
    return not _sha_equal(recorded, actual)


def _safe_sha(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    return sha256_file(path)


def _dict_field(container: Any, key: str) -> dict[str, Any]:
    if isinstance(container, dict):
        value = container.get(key)
        if isinstance(value, dict):
            return value
    return {}


def _resolve_artifact(study_dir: Path, raw: Any) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = study_dir / candidate
    return candidate


def study_status(study_dir: str | Path) -> dict[str, Any]:
    """重算 study 各产物 SHA-256，检测过期并汇总 runs 状态。"""
    directory = Path(study_dir).expanduser().resolve()
    data = load_study(directory)

    model_info = _dict_field(data, "model")
    final_info = _dict_field(model_info, "final")
    final_rel = final_info.get("path") if isinstance(final_info.get("path"), str) else None
    final_path = _resolve_artifact(directory, final_rel)
    final_recorded = final_info.get("sha256")
    final_actual = _safe_sha(final_path)
    final_changed = _sha_changed(final_recorded, final_actual)

    inventory_info = _dict_field(data, "inventory")
    inventory_rel = (
        inventory_info.get("path") if isinstance(inventory_info.get("path"), str) else None
    )
    inventory_path = _resolve_artifact(directory, inventory_rel)
    inventory_recorded = inventory_info.get("sha256")
    inventory_actual = _safe_sha(inventory_path)
    inventory_bound_model_sha: str | None = None
    inventory_readable = False
    if inventory_path is not None and inventory_path.is_file():
        try:
            inventory_data = json.loads(inventory_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            inventory_data = None
        if isinstance(inventory_data, dict):
            inventory_readable = True
            raw_bound = inventory_data.get("model_sha256")
            if isinstance(raw_bound, str) and raw_bound.strip():
                inventory_bound_model_sha = raw_bound
    inventory_changed = (
        _sha_changed(inventory_recorded, inventory_actual)
        or not inventory_readable
        or _sha_changed(inventory_bound_model_sha, final_actual)
    )

    case_info = _dict_field(data, "case")
    case_rel = case_info.get("path") if isinstance(case_info.get("path"), str) else None
    case_path = _resolve_artifact(directory, case_rel)
    case_recorded = case_info.get("sha256")
    case_actual = _safe_sha(case_path)
    case_changed = _sha_changed(case_recorded, case_actual)

    stale_reasons: list[str] = []
    if final_changed:
        stale_reasons.append("final_model_changed")
    if inventory_changed:
        stale_reasons.append("inventory_changed")
    if case_changed:
        stale_reasons.append("case_changed")

    runs_status: list[dict[str, Any]] = []
    raw_runs = data.get("runs")
    if isinstance(raw_runs, list):
        for item in raw_runs:
            if not isinstance(item, dict):
                continue
            run_case_sha = item.get("case_sha256")
            run_model_sha = item.get("model_sha256")
            stale = bool(
                stale_reasons
                or final_actual is None
                or case_actual is None
                or _sha_changed(run_case_sha, case_actual)
                or _sha_changed(run_model_sha, final_actual)
            )
            runs_status.append(
                {
                    "run_id": item.get("run_id"),
                    "kind": item.get("kind"),
                    "status": item.get("status"),
                    "stale": stale,
                    "error": item.get("error"),
                }
            )

    if stale_reasons:
        next_step = (
            "检测到过期产物（"
            + ", ".join(stale_reasons)
            + "）：请按 final 模型 → inventory → case 顺序重新生成并更新 runs。"
        )
    elif any(run["stale"] for run in runs_status):
        next_step = "存在过期的 run 记录：请重新运行对应案例并更新 runs 记录。"
    elif runs_status:
        next_step = "已记录 run：查看结果，或补充/修改 case 后重新运行 plan。"
    else:
        next_step = "下一步：填写 03_case/case.yaml（materials/loads/supports/selection_rules），再运行 plan。"

    return {
        "study_id": data.get("study_id"),
        "study_dir": str(directory),
        "status": "stale" if stale_reasons else "ok",
        "stale_reasons": stale_reasons,
        "model": {
            "final_path": str(final_path) if final_path is not None else None,
            "relative_path": final_rel,
            "final_sha256_actual": final_actual,
            "final_sha256_recorded": (
                final_recorded if isinstance(final_recorded, str) else None
            ),
        },
        "inventory": {
            "path": str(inventory_path) if inventory_path is not None else None,
            "relative_path": inventory_rel,
            "sha256_actual": inventory_actual,
            "sha256_recorded": (
                inventory_recorded if isinstance(inventory_recorded, str) else None
            ),
            "model_sha256": inventory_bound_model_sha,
            "model_sha256_expected": final_actual,
        },
        "case": {
            "path": str(case_path) if case_path is not None else None,
            "relative_path": case_rel,
            "sha256_actual": case_actual,
            "sha256_recorded": (
                case_recorded if isinstance(case_recorded, str) else None
            ),
        },
        "runs": runs_status,
        "next_step": next_step,
    }
