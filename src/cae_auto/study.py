"""研究目录（study）与门决策状态文件管理（v0.9.1）。

本模块是离线基础设施：只读写本地 JSON / 文本文件并计算 SHA-256，
不启动 Workbench、不调用 ANSYS，也不依赖第三方库。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypeVar

STUDY_SCHEMA_VERSION = "1.0"
STUDY_FILENAME = "study.json"
# Legacy import-time alias; callers use get_study_root() at call time.
from cae_auto.paths import get_study_root as _get_study_root

DEFAULT_STUDY_ROOT = _get_study_root()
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
    try:
        for name in STUDY_SUBDIRS:
            (study_dir / name).mkdir(exist_ok=False)
    except BaseException:
        shutil.rmtree(study_dir, ignore_errors=True)
        raise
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


_STUDY_LOCK_TIMEOUT_S = 15.0
_STUDY_LOCK_STALE_S = 300.0
_T = TypeVar("_T")


def _reclaim_stale_study_lock(lock_path: Path) -> None:
    """原子抢占陈旧锁文件，避免误删并发重建的活跃锁。

    ``stat`` 判定陈旧与实际移除之间存在窗口：期间其他进程可能已 unlink 旧锁
    并用 O_CREAT|O_EXCL 建立了**活跃**新锁。直接 ``unlink`` 会删掉别人的活跃
    锁并破坏互斥（多进程同时"持锁"、study.json 读改写丢记录）。改为先原子
    ``os.rename`` 到唯一暂存名（同一时刻仅一个回收者能成功），再复核 mtime：
    仍是陈旧锁才清理；若在 stat→rename 窗口内被重建（mtime 变新鲜），则原路
    放回，绝不删除活跃锁。
    """
    stale_tmp = lock_path.with_name(
        f"{lock_path.name}.{os.getpid()}.{time.monotonic_ns()}.stale"
    )
    try:
        os.rename(lock_path, stale_tmp)
    except OSError:
        # 锁已被其他回收者移走或已被持锁者正常释放：回到 O_EXCL 竞争即可。
        return
    try:
        if time.time() - os.stat(stale_tmp).st_mtime > _STUDY_LOCK_STALE_S:
            os.unlink(stale_tmp)
            return
    except OSError:
        return
    # 误抢到 stat→rename 窗口内重建的活跃锁：尽力原路放回。
    if os.name == "nt":
        try:
            os.rename(stale_tmp, lock_path)  # Windows: 目标已存在则失败
        except OSError:
            # 恢复失败说明已有新锁：保留 stale_tmp（可能是活跃锁的唯一链接），
            # 绝不 unlink，避免删掉活跃持有者的锁。
            return
    else:
        try:
            os.link(stale_tmp, lock_path)  # POSIX: 已存在则 EEXIST，不覆盖
        except OSError:
            return
        try:
            os.unlink(stale_tmp)
        except OSError:
            pass


def _release_study_lock(lock_path: Path, token: str) -> None:
    """只释放自己持有的锁：锁被陈旧回收后重建时，不误删新持有者的锁。"""
    try:
        content = lock_path.read_text(encoding="ascii", errors="ignore")
    except OSError:
        return
    if token not in content:
        return
    try:
        lock_path.unlink(missing_ok=True)
    except OSError:
        pass


@contextmanager
def _study_lock(directory: Path, timeout_s: float = _STUDY_LOCK_TIMEOUT_S):
    """跨进程排他锁（同目录 O_CREAT|O_EXCL 锁文件），防止 study.json 读改写丢记录。"""
    lock_path = directory / f".{STUDY_FILENAME}.lock"
    deadline = time.monotonic() + max(0.0, float(timeout_s))
    token = f"{os.getpid()}-{time.monotonic_ns()}-{os.urandom(6).hex()}"
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            try:
                age = time.time() - lock_path.stat().st_mtime
                if age > _STUDY_LOCK_STALE_S:
                    _reclaim_stale_study_lock(lock_path)
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"等待 study.json 锁超时: {lock_path}")
            time.sleep(0.05)
            continue
        except OSError:
            raise
        try:
            os.write(fd, f"{os.getpid()} {time.time():.6f} {token}\n".encode("ascii"))
        finally:
            os.close(fd)
        break
    try:
        yield
    finally:
        _release_study_lock(lock_path, token)


def update_study(
    study_dir: str | Path, mutator: Callable[[dict[str, Any]], _T]
) -> tuple[dict[str, Any], _T]:
    """在排他锁内完成 study.json 的读取-修改-原子写，返回 (data, mutator 返回值)。"""
    directory = Path(study_dir).expanduser().resolve()
    with _study_lock(directory):
        data = load_study(directory)
        result = mutator(data)
        save_study(directory, data)
        return data, result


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
    inventory_sha256: str | None = None,
    metrics: dict[str, Any] | None = None,
    error: str | None = None,
    mesh_decision: str | None = None,
    source_identity: dict[str, Any] | None = None,
    retryable: bool | None = None,
    next_step: str | None = None,
) -> dict[str, Any]:
    """按 run_id 去重追加/更新一条运行记录并保存 study.json。

    若传入 ``mesh_decision``，与运行记录在同一次加锁事务中写入。
    """
    for name, value in (("run_id", run_id), ("kind", kind), ("status", status)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} 必须为非空字符串，收到 {value!r}")
    for name, value in (
        ("case_sha256", case_sha256),
        ("model_sha256", model_sha256),
        ("inventory_sha256", inventory_sha256),
        ("error", error),
        ("next_step", next_step),
    ):
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name} 必须为字符串或 None，收到 {value!r}")
    if metrics is not None and not isinstance(metrics, dict):
        raise ValueError(f"metrics 必须为 dict 或 None，收到 {type(metrics).__name__}")
    if source_identity is not None and not isinstance(source_identity, dict):
        raise ValueError(
            f"source_identity 必须为 dict 或 None，收到 {type(source_identity).__name__}"
        )
    if retryable is not None and not isinstance(retryable, bool):
        raise ValueError(f"retryable 必须为 bool 或 None，收到 {retryable!r}")
    if mesh_decision is not None and mesh_decision not in MESH_GATE_DECISIONS:
        raise ValueError(
            f"mesh_gate.decision 必须为 {', '.join(MESH_GATE_DECISIONS)} 之一，"
            f"收到 {mesh_decision!r}"
        )

    directory = Path(study_dir).expanduser().resolve()

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        runs = data.get("runs")
        if runs is None:
            runs = []
            data["runs"] = runs
        elif not isinstance(runs, list):
            raise ValueError("study.json 的 runs 必须是列表")

        now = utc_now()
        error_lower = (error or "").lower()
        resolved_retryable = retryable
        if resolved_retryable is None and status == "failed":
            resolved_retryable = any(
                token in error_lower
                for token in ("timeout", "timed out", "lease", "busy", "占用", "超时")
            )
        resolved_next_step = next_step
        if resolved_next_step is None and status == "failed":
            resolved_next_step = (
                f"检查错误后使用新的 run-id 重试（run_id={run_id} 已失败，不可复用旧运行目录）"
            )
        record: dict[str, Any] = {
            "run_id": run_id,
            "kind": kind,
            "run_dir": _relative_artifact_path(directory, run_dir),
            "status": status,
            "case_sha256": case_sha256,
            "model_sha256": model_sha256,
            "inventory_sha256": inventory_sha256,
            "metrics": {} if metrics is None else dict(metrics),
            "error": error,
            "source_identity": dict(source_identity) if isinstance(source_identity, dict) else None,
            "retryable": resolved_retryable,
            "next_step": resolved_next_step,
            "recorded_at": now,
            "updated_at": now,
        }
        if status == "succeeded":
            case_info = data.get("case")
            if isinstance(case_info, dict) and isinstance(case_sha256, str) and case_sha256:
                case_info.setdefault("initial_sha256", case_info.get("sha256"))
                case_info["confirmed_sha256"] = case_sha256
                case_info["sha256"] = case_sha256
                case_info["confirmed_at"] = now
                case_info["confirmed_by"] = "run-case"
                data["case"] = case_info
            confirmed = data.get("confirmed_artifacts")
            if not isinstance(confirmed, dict):
                confirmed = {}
                data["confirmed_artifacts"] = confirmed
            for key, value in (
                ("case_sha256", case_sha256),
                ("model_sha256", model_sha256),
                ("inventory_sha256", inventory_sha256),
            ):
                if isinstance(value, str) and value:
                    confirmed[key] = value
        for index, existing in enumerate(runs):
            if isinstance(existing, dict) and existing.get("run_id") == run_id:
                record["recorded_at"] = existing.get("recorded_at", now)
                runs[index] = record
                break
        else:
            runs.append(record)
        if mesh_decision is not None:
            data["mesh_gate"] = {"decision": mesh_decision}
        return record

    _, record = update_study(directory, apply)
    return record


def set_mesh_gate(study_dir: str | Path, decision: str) -> dict[str, Any]:
    """更新 study.json 的网格门 decision 并返回更新后的 study 数据。"""
    if decision not in MESH_GATE_DECISIONS:
        raise ValueError(
            f"mesh_gate.decision 必须为 {', '.join(MESH_GATE_DECISIONS)} 之一，"
            f"收到 {decision!r}"
        )
    directory = Path(study_dir).expanduser().resolve()

    def apply(data: dict[str, Any]) -> None:
        data["mesh_gate"] = {"decision": decision}

    data, _ = update_study(directory, apply)
    return data


def register_convergence(
    study_dir: str | Path,
    result: dict[str, Any],
    *,
    case_sha256: str,
    model_sha256: str,
    inventory_sha256: str,
    operator: str | None = None,
) -> dict[str, Any]:
    """把一次 mesh-convergence 结果及其各档 level run 登记到 study.json。

    ``convergence_studies`` 保存研究级索引；每个 level 以
    ``kind="mesh-convergence-level"`` 写入 ``runs[]``，路径相对 study 目录。
    """
    if not isinstance(result, dict):
        raise ValueError("result 必须是 dict")
    run_id = result.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("result.run_id 必须为非空字符串")
    status = result.get("status")
    if not isinstance(status, str) or not status.strip():
        raise ValueError("result.status 必须为非空字符串")
    for name, value in (
        ("case_sha256", case_sha256),
        ("model_sha256", model_sha256),
        ("inventory_sha256", inventory_sha256),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} 必须为非空字符串")
    runs = result.get("runs")
    if not isinstance(runs, list):
        raise ValueError("result.runs 必须是列表")
    directory = Path(study_dir).expanduser().resolve()

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()

        result_path_raw = result.get("result_path")
        if isinstance(result_path_raw, str) and result_path_raw.strip():
            result_ref = _relative_artifact_path(directory, result_path_raw)
        else:
            result_ref = None
        result_dir = Path(result.get("run_dir") or directory).expanduser()
        study_entry: dict[str, Any] = {
            "run_id": run_id,
            "kind": "mesh-convergence",
            "case_id": result.get("case_id"),
            "status": status,
            "completion": result.get("completion"),
            "converged": result.get("converged"),
            "decision_mode": result.get("decision_mode"),
            "sizes_mm": list(result.get("sizes_mm") or []),
            "tolerance": result.get("tolerance"),
            "finest_pair": result.get("finest_pair"),
            "finest_pair_max_relative_change": result.get(
                "finest_pair_max_relative_change"
            ),
            "result_path": result_ref,
            "case_sha256": case_sha256,
            "model_sha256": model_sha256,
            "inventory_sha256": inventory_sha256,
            "operator": operator or "operator",
            "recorded_at": now,
        }
        existing_studies = data.get("convergence_studies")
        if not isinstance(existing_studies, list):
            existing_studies = []
        existing_studies = [
            item
            for item in existing_studies
            if not (isinstance(item, dict) and item.get("run_id") == run_id)
        ]
        existing_studies.append(study_entry)
        data["convergence_studies"] = existing_studies

        existing_runs = data.get("runs")
        if not isinstance(existing_runs, list):
            existing_runs = []
        level_ids: list[str] = []
        for run in runs:
            if not isinstance(run, dict):
                continue
            level_run_id = run.get("run_id")
            if not isinstance(level_run_id, str) or not level_run_id.strip():
                continue
            level_ids.append(level_run_id)
            raw_run_dir = run.get("run_dir")
            if isinstance(raw_run_dir, str) and raw_run_dir.strip():
                level_dir: str | Path = raw_run_dir
            else:
                base = result_dir if result_dir.is_absolute() else directory / result_dir
                level_dir = base.parent / level_run_id
            record: dict[str, Any] = {
                "run_id": level_run_id,
                "kind": "mesh-convergence-level",
                "convergence_run_id": run_id,
                "level": run.get("level"),
                "size_mm": run.get("size_mm"),
                "run_dir": _relative_artifact_path(directory, level_dir),
                "status": run.get("status"),
                "case_sha256": case_sha256,
                "model_sha256": model_sha256,
                "inventory_sha256": inventory_sha256,
                "metrics": dict(run.get("metrics") or {}),
                "error": run.get("error"),
                "fingerprint": run.get("fingerprint"),
                "reused": bool(run.get("reused", False)),
                "reused_from": run.get("reused_from"),
                "recorded_at": now,
                "updated_at": now,
            }
            replaced = False
            for index, existing in enumerate(existing_runs):
                if isinstance(existing, dict) and existing.get("run_id") == level_run_id:
                    record["recorded_at"] = existing.get("recorded_at", now)
                    existing_runs[index] = record
                    replaced = True
                    break
            if not replaced:
                existing_runs.append(record)
        data["runs"] = existing_runs
        data["mesh_gate"] = {"decision": "convergence"}
        return {
            "status": "registered",
            "study_id": data.get("study_id"),
            "run_id": run_id,
            "convergence_studies_count": len(existing_studies),
            "levels": level_ids,
        }

    _, payload = update_study(directory, apply)
    return payload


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


def confirm_case(
    study_dir: str | Path,
    *,
    operator: str | None = None,
) -> dict[str, Any]:
    """将当前 03_case/case.yaml 的 SHA-256 确认为 study 的基线。"""
    directory = Path(study_dir).expanduser().resolve()

    def apply(data: dict[str, Any]) -> dict[str, Any]:
        case_info = _dict_field(data, "case")
        case_rel = case_info.get("path") if isinstance(case_info.get("path"), str) else None
        case_path = _resolve_artifact(directory, case_rel)
        case_actual = _safe_sha(case_path)
        if case_actual is None:
            raise FileNotFoundError(f"case 文件不存在: {case_path}")
        if "initial_sha256" not in case_info:
            case_info["initial_sha256"] = case_info.get("sha256")
        now = utc_now()
        case_info["confirmed_sha256"] = case_actual
        case_info["sha256"] = case_actual
        case_info["confirmed_at"] = now
        case_info["confirmed_by"] = operator or "operator"
        data["case"] = case_info
        confirmed = data.get("confirmed_artifacts")
        if not isinstance(confirmed, dict):
            confirmed = {}
            data["confirmed_artifacts"] = confirmed
        confirmed["case_sha256"] = case_actual
        inventory_info = _dict_field(data, "inventory")
        inventory_rel = inventory_info.get("path") if isinstance(inventory_info.get("path"), str) else None
        inventory_actual = _safe_sha(_resolve_artifact(directory, inventory_rel))
        if inventory_actual is not None:
            confirmed["inventory_sha256"] = inventory_actual
        final_info = _dict_field(_dict_field(data, "model"), "final")
        final_rel = final_info.get("path") if isinstance(final_info.get("path"), str) else None
        final_actual = _safe_sha(_resolve_artifact(directory, final_rel))
        if final_actual is not None:
            confirmed["model_sha256"] = final_actual
        return {
            "status": "confirmed",
            "study_id": data.get("study_id"),
            "case_sha256": case_actual,
            "confirmed_at": now,
            "confirmed_by": case_info["confirmed_by"],
        }

    _, payload = update_study(directory, apply)
    return payload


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
    confirmed_case = case_info.get("confirmed_sha256")
    case_actual = _safe_sha(case_path)

    raw_runs = data.get("runs")
    runs_list = raw_runs if isinstance(raw_runs, list) else []

    # 旧 study 没有 confirmed_sha256 时，若已有成功 run 的 case/model
    # 与当前文件一致，则以其快照作为当前基线，避免骨架哈希误报最新结果过期。
    baseline_case = (
        confirmed_case
        if isinstance(confirmed_case, str) and confirmed_case.strip()
        else case_recorded
    )
    if not (isinstance(confirmed_case, str) and confirmed_case.strip()):
        for item in runs_list:
            if not isinstance(item, dict):
                continue
            if (
                item.get("status") == "succeeded"
                and isinstance(item.get("case_sha256"), str)
                and item.get("case_sha256") == case_actual
                and (
                    final_actual is None
                    or item.get("model_sha256") == final_actual
                )
            ):
                baseline_case = case_actual
                break
    case_changed = _sha_changed(baseline_case, case_actual)

    stale_reasons: list[str] = []
    if final_changed:
        stale_reasons.append("final_model_changed")
    if inventory_changed:
        stale_reasons.append("inventory_changed")
    if case_changed:
        stale_reasons.append("case_changed")

    runs_status: list[dict[str, Any]] = []
    for item in runs_list:
        if not isinstance(item, dict):
            continue
        run_case_sha = item.get("case_sha256")
        run_model_sha = item.get("model_sha256")
        run_inventory_sha = item.get("inventory_sha256")
        model_match = bool(
            final_actual is not None
            and isinstance(run_model_sha, str)
            and run_model_sha == final_actual
        )
        if isinstance(run_inventory_sha, str):
            inventory_match: bool | None = bool(
                inventory_actual is not None and run_inventory_sha == inventory_actual
            )
        else:
            inventory_match = None
        case_match = bool(
            isinstance(run_case_sha, str) and run_case_sha == case_actual
        )
        diff: list[str] = []
        if not model_match:
            diff.append("model_changed")
        if inventory_match is False:
            diff.append("inventory_changed")
        if not case_match:
            diff.append("case_changed")
        geometry_stale = bool(
            final_actual is None
            or not model_match
            or inventory_match is False
        )
        case_stale = not case_match
        stale = geometry_stale or case_stale
        run_status: dict[str, Any] = {
            "run_id": item.get("run_id"),
            "kind": item.get("kind"),
            "status": item.get("status"),
            "stale": stale,
            "geometry_stale": geometry_stale,
            "case_stale": case_stale,
            "result_current": not stale,
            "error": item.get("error"),
            "source_identity": item.get("source_identity"),
            "retryable": item.get("retryable"),
            "next_step": item.get("next_step"),
            "case_sha256": run_case_sha,
            "model_sha256": run_model_sha,
            "inventory_sha256": run_inventory_sha,
            "model_match": model_match,
            "inventory_match": inventory_match,
            "case_match": case_match,
            "diff_from_current": diff,
        }
        if item.get("kind") == "mesh-convergence-level":
            for key in (
                "convergence_run_id",
                "level",
                "size_mm",
                "fingerprint",
                "reused",
                "reused_from",
            ):
                if key in item:
                    run_status[key] = item.get(key)
        runs_status.append(run_status)

    registered_run_ids = {
        item.get("run_id")
        for item in runs_list
        if isinstance(item, dict) and isinstance(item.get("run_id"), str)
    }
    unregistered_runs: list[dict[str, Any]] = []
    runs_root = directory / "runs"
    if runs_root.is_dir():
        for manifest_path in sorted(runs_root.rglob("run_manifest.json")):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(manifest, dict):
                continue
            run_id = manifest.get("run_id")
            if not isinstance(run_id, str) or not run_id.strip():
                continue
            if run_id in registered_run_ids:
                continue
            try:
                relative_dir = manifest_path.parent.relative_to(directory).as_posix()
            except ValueError:
                relative_dir = str(manifest_path.parent)
            entry: dict[str, Any] = {
                "run_id": run_id,
                "case_id": manifest.get("case_id"),
                "run_dir": relative_dir,
                "final_status": manifest.get("final_status"),
                "tool_version": manifest.get("tool_version"),
                "created_at": manifest.get("created_at"),
                "updated_at": manifest.get("updated_at"),
                "registered": False,
                "error": None,
            }
            pipeline_result_path = manifest_path.parent / "pipeline_result.json"
            if pipeline_result_path.is_file():
                try:
                    pipeline_result = json.loads(
                        pipeline_result_path.read_text(encoding="utf-8")
                    )
                except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                    pipeline_result = None
                if isinstance(pipeline_result, dict):
                    entry["error"] = pipeline_result.get("error")
                    entry["trust_state"] = pipeline_result.get("trust_state")
            unregistered_runs.append(entry)

    if stale_reasons:
        next_step = (
            "检测到过期产物（"
            + ", ".join(stale_reasons)
            + "）：请按 final 模型 → inventory → case 顺序重新生成并更新 runs。"
        )
        if "case_changed" in stale_reasons and not final_changed and not inventory_changed:
            next_step += (
                " 若仅修改了载荷/网格（几何未变）：可运行 study-confirm-case 更新确认基线，"
                "盘点仍可复用，无需重新选面；换几何才要求重新盘点/选面。"
            )
    elif any(run["stale"] for run in runs_status):
        next_step = "存在过期的 run 记录：请重新运行对应案例并更新 runs 记录。"
    elif runs_status:
        next_step = "已记录 run：查看结果，或补充/修改 case 后重新运行 plan。"
    else:
        next_step = "下一步：填写 03_case/case.yaml（materials/loads/supports/selection_rules），再运行 plan。"

    if unregistered_runs:
        next_step += (
            f" 发现 {len(unregistered_runs)} 个未登记的 run manifest（runs/ 下存在但 study.json 无记录），"
            "可用 study install-run 或对应 CLI 重新登记。"
        )
    return {
        "study_id": data.get("study_id"),
        "study_dir": str(directory),
        "status": "stale" if stale_reasons else "ok",
        "stale_reasons": stale_reasons,
        "geometry_stale": bool(final_changed or inventory_changed),
        "case_stale": bool(case_changed),
        "draft_state": "case_changed" if case_changed else "clean",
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
            "initial_sha256": (
                case_info.get("initial_sha256")
                if isinstance(case_info.get("initial_sha256"), str)
                else None
            ),
            "confirmed_sha256": (
                confirmed_case if isinstance(confirmed_case, str) else None
            ),
        },
        "runs": runs_status,
        "unregistered_runs": unregistered_runs,
        "convergence_studies": (
            list(data.get("convergence_studies") or [])
            if isinstance(data.get("convergence_studies"), list)
            else []
        ),
        "next_step": next_step,
    }
