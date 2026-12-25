"""模型级门 1（start-case）：建立 study 目录并冻结几何前处理结果。

流程：输入校验 → 建 study 目录 → 复制源模型 → [可选几何优化] →
盘点最终模型 → 写骨架 case.yaml → 写 study.json。
"""

from __future__ import annotations

import json
import math
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

from cae_auto import __version__, pipeline
from cae_auto.assembly_input import load_assembly_file, load_decisions_file
from cae_auto.contract.loader import load_yaml_strict
from cae_auto.geometry_optimization import (
    OPTIMIZER_MODES,
    assemble_geometry_parts,
    inspect_geometry_file,
    optimize_geometry_file,
)
from cae_auto.paths import get_study_root
from cae_auto.study import (
    STUDY_SCHEMA_VERSION,
    create_study_dir,
    save_study,
    sha256_file,
    study_dir_for,
    utc_now,
    validate_study_id,
    write_json_atomic,
)

_DECISIONS = ("skip", "optimize")
_DEFAULT_OPTIMIZER_MODE = "structural"
_INVENTORY_RUN_ID = "inv01"
_ASSEMBLY_BODY_VOLUME_REL_TOL = 2.0e-3
_ASSEMBLY_BODY_BBOX_REL_TOL = 1.0e-3
_STEP_SUFFIXES = (".step", ".stp")


def _handle_start_case_failure(study_dir: Path, exc: BaseException) -> None:
    """Handle a start-case failure without destroying evidence on interruption.

    - KeyboardInterrupt / SystemExit: keep the partial study, rename it out of the
      requested study slot (``<id>.interrupted-<UTC>``) so the same id can be retried.
    - Normal exception before study.json exists: roll back the incomplete directory;
      cleanup failure is reported explicitly instead of silently swallowed.
    - Once study.json exists the study is committed and is never rolled back.
    """
    if isinstance(exc, (KeyboardInterrupt, SystemExit)):
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        target = study_dir.with_name(f"{study_dir.name}.interrupted-{stamp}")
        try:
            study_dir.rename(target)
            kept = target
        except OSError:
            kept = study_dir
            try:
                (kept / "INTERRUPTED").write_text(
                    f"interrupted: {type(exc).__name__}\n", encoding="utf-8"
                )
            except OSError:
                pass
        print(
            f"[interrupted] 保留未完成的 study（已移出原 slot）: {kept}",
            file=sys.stderr,
        )
        return
    if (study_dir / "study.json").is_file():
        return
    try:
        shutil.rmtree(study_dir)
    except FileNotFoundError:
        return
    except OSError as cleanup_exc:
        raise RuntimeError(
            f"清理失败的 study 目录出错（已保留现场便于处理）: {study_dir}: {cleanup_exc}"
        ) from cleanup_exc


def _create_study_dir_checked(study_root: str | Path, study_id: str) -> Path:
    """Create a study directory and guarantee no partial residue blocks retries.

    ``study.create_study_dir`` already tries to clean up after itself, but its
    cleanup swallows errors.  If anything is still left at the requested slot
    after a non-``FileExistsError`` failure, remove it here and surface a clear
    error instead of leaving a directory that later reports "已存在，拒绝复用".
    A pre-existing directory is never touched: ``FileExistsError`` propagates
    untouched.
    """
    directory = study_dir_for(study_root, study_id)
    try:
        return create_study_dir(study_root, study_id)
    except FileExistsError:
        raise
    except BaseException as exc:
        if directory.exists():
            try:
                shutil.rmtree(directory)
            except OSError as cleanup_exc:
                raise RuntimeError(
                    "创建 study 目录失败且清理残留失败: "
                    f"{directory}; 原始错误 {type(exc).__name__}: {exc}; "
                    f"清理错误 {type(cleanup_exc).__name__}: {cleanup_exc}"
                ) from exc
        raise


def start_case(
    model_path: str | Path,
    *,
    decision: str,
    study_id: str,
    mode: str | None = None,
    config_path: str | Path | None = None,
    study_root: str | Path | None = None,
    timeout_s: int = 300,
) -> dict[str, Any]:
    """创建 study 并记录模型级门 1 决策（skip / optimize）。

    所有参数在创建 study 目录之前完成校验；失败直接抛出
    ValueError / FileNotFoundError / FileExistsError / RuntimeError。
    """
    # 1. 输入校验（全部通过后才允许创建 study 目录）
    if decision not in _DECISIONS:
        raise ValueError(
            f"decision 必须为 'skip' 或 'optimize'，收到 {decision!r}"
        )
    if decision == "skip":
        if mode is not None:
            raise ValueError("decision=skip 时不能给 mode（矛盾参数）")
        if config_path is not None:
            raise ValueError("decision=skip 时不能给 config_path（矛盾参数）")
    validate_study_id(study_id)
    if study_root is None:
        study_root = get_study_root()
    source_path = Path(model_path).expanduser().resolve()
    if not source_path.exists():
        raise FileNotFoundError(f"模型文件不存在: {source_path}")
    if not source_path.is_file():
        raise ValueError(f"model_path 必须是文件: {source_path}")
    if source_path.suffix.lower() not in _STEP_SUFFIXES:
        raise ValueError(
            f"模型文件必须是 STEP/STP（.step/.stp），收到: {source_path}"
        )
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
        raise ValueError(f"timeout_s 必须为正整数，收到 {timeout_s!r}")

    resolved_config: Path | None = None
    selected_mode: str | None = None
    if decision == "optimize":
        selected_mode = _DEFAULT_OPTIMIZER_MODE if mode is None else mode
        if selected_mode not in OPTIMIZER_MODES:
            raise ValueError(
                f"未知几何优化 mode={selected_mode!r}；"
                f"可用值: {', '.join(OPTIMIZER_MODES)}"
            )
        if config_path is not None:
            resolved_config = Path(config_path).expanduser().resolve()
            if not resolved_config.exists():
                raise FileNotFoundError(f"优化配置文件不存在: {resolved_config}")
            if not resolved_config.is_file():
                raise ValueError(f"优化配置必须是文件: {resolved_config}")

    target_study_dir = study_dir_for(study_root, study_id)
    if target_study_dir.exists():
        raise FileExistsError(f"study 目录已存在，拒绝复用: {target_study_dir}")

    # 2. 建立 study 目录结构
    study_dir = _create_study_dir_checked(study_root, study_id)
    try:
        created_at = utc_now()

        # 3. 复制源模型并核对 SHA-256
        source_copy = study_dir / "01_geometry" / f"source{source_path.suffix}"
        source_sha256 = sha256_file(source_path)
        shutil.copyfile(source_path, source_copy)
        copied_sha256 = sha256_file(source_copy)
        if copied_sha256 != source_sha256:
            raise RuntimeError(
                f"源模型副本 SHA-256 不一致: source={source_sha256} copy={copied_sha256}"
            )

        # 4. 模型级门 1：skip 或 optimize
        optimized = False
        optimization_status: str | None = None
        optimization_warnings: list[str] = []
        optimization_result_record: dict[str, Any] | None = None
        config_snapshot: dict[str, Any] | None = None
        if decision == "optimize":
            geometry_dir = study_dir / "01_geometry"
            config_for_optimizer = resolved_config
            if resolved_config is not None:
                config_copy_dir = geometry_dir / "geom"
                config_copy_dir.mkdir(parents=True, exist_ok=True)
                config_copy = config_copy_dir / "config.yaml"
                config_copy_sha256 = _copy_verified(resolved_config, config_copy)
                config_snapshot = {
                    "path": _relative_to_study(study_dir, config_copy),
                    "sha256": config_copy_sha256,
                    "source_path": str(resolved_config),
                }
                config_for_optimizer = config_copy
            final_path = geometry_dir / "final.step"
            outcome = optimize_geometry_file(
                source_copy,
                final_path,
                mode=selected_mode,
                config_path=config_for_optimizer,
                timeout_s=timeout_s,
            )
            optimization_payload, optimization_status = _validate_optimization_outcome(
                outcome, final_path
            )
            partial_reasons = optimization_payload.get("partial_reasons")
            if not isinstance(partial_reasons, list):
                partial_reasons = []
            raw_warnings = optimization_payload.get("warnings")
            if isinstance(raw_warnings, list):
                optimization_warnings.extend(
                    item for item in raw_warnings if isinstance(item, str)
                )
            optimization_result_path = geometry_dir / "optimization_result.json"
            write_json_atomic(optimization_result_path, optimization_payload)
            optimization_result_record = {
                "path": _relative_to_study(study_dir, optimization_result_path),
                "sha256": sha256_file(optimization_result_path),
            }
            optimized = True
            gate_executed_at = utc_now()
        else:
            final_path = source_copy
            gate_executed_at = utc_now()

        final_sha256 = sha256_file(final_path)

        # 5. 对最终模型生成盘点
        inventory_dir = study_dir / "02_inventory"
        inventory_path = inventory_dir / "observed_inventory.json"
        pipeline.run_inventory_for_model(
            final_path,
            case_id=study_id,
            run_id=_INVENTORY_RUN_ID,
            output_path=inventory_path,
            run_root=inventory_dir,
        )
        if not inventory_path.is_file():
            raise RuntimeError(f"盘点未生成 inventory 文件: {inventory_path}")
        try:
            inventory_data = json.loads(inventory_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"inventory JSON 无法解析: {inventory_path}: {exc}"
            ) from exc
        if not isinstance(inventory_data, dict):
            raise RuntimeError(f"inventory JSON 顶层必须是对象: {inventory_path}")
        inventory_model_sha256 = inventory_data.get("model_sha256")
        if (
            not isinstance(inventory_model_sha256, str)
            or inventory_model_sha256.strip().lower() != final_sha256
        ):
            raise RuntimeError(
                "inventory.model_sha256 与最终模型 SHA-256 不一致: "
                f"{inventory_model_sha256!r} != {final_sha256!r}"
            )
        inventory_model_sha256 = inventory_model_sha256.strip().lower()
        inventory_sha256 = sha256_file(inventory_path)

        # 6. 写骨架 case.yaml（不满足 CaseSpec 必填项，留给用户补全）
        case_path = study_dir / "03_case" / "case.yaml"
        _write_text_atomic(
            case_path, _skeleton_case_text(study_id, final_path.name)
        )
        case_sha256 = sha256_file(case_path)

        # 7. 写 study.json
        geometry_gate: dict[str, Any] = {
            "decision": decision,
            "mode": selected_mode if decision == "optimize" else None,
            # 兼容旧字段：保留原始配置绝对路径；冻结副本+哈希见 config_snapshot
            "config": str(resolved_config) if resolved_config is not None else None,
            "config_snapshot": config_snapshot,
            "executed_at": gate_executed_at,
        }
        if decision == "optimize":
            geometry_gate["status"] = optimization_status or "succeeded"
            geometry_gate["partial_reasons"] = list(partial_reasons)
            geometry_gate["warnings"] = list(optimization_warnings)
            geometry_gate["optimization_result"] = optimization_result_record
        study: dict[str, Any] = {
            "schema_version": STUDY_SCHEMA_VERSION,
            "study_id": study_id,
            "created_at": created_at,
            "updated_at": created_at,
            "tool_version": __version__,
            "model": {
                "source": {"path": str(source_path), "sha256": source_sha256},
                "final": {
                    "path": final_path.relative_to(study_dir).as_posix(),
                    "sha256": final_sha256,
                },
                "optimized": optimized,
            },
            "geometry_gate": geometry_gate,
            "inventory": {
                "path": inventory_path.relative_to(study_dir).as_posix(),
                "sha256": inventory_sha256,
                "model_sha256": inventory_model_sha256,
            },
            "case": {
                "path": case_path.relative_to(study_dir).as_posix(),
                "sha256": case_sha256,
            },
            "mesh_gate": {"decision": "ask"},
            "runs": [],
        }
        save_study(study_dir, study)
    except BaseException as exc:
        _handle_start_case_failure(study_dir, exc)
        raise

    # 8. 返回摘要
    return {
        "status": "succeeded",
        "study_id": study_id,
        "study_dir": str(study_dir),
        "decision": decision,
        "final_model": str(final_path),
        "final_model_sha256": final_sha256,
        "inventory": str(inventory_path),
        "inventory_model_sha256": inventory_model_sha256,
        "case": str(case_path),
        "study": study,
    }


def _relative_to_study(study_dir: Path, path: Path) -> str:
    return path.resolve().relative_to(study_dir.resolve()).as_posix()


def _write_text_atomic(path: str | Path, text: str) -> Path:
    """Atomically write UTF-8 text (same-directory temp + fsync + replace)."""
    target = Path(path)
    parent = target.parent
    if not parent.is_dir():
        raise FileNotFoundError(f"目标父目录不存在: {parent}")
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


def _validate_optimization_outcome(
    outcome: Any, output_path: Path, *, label: str | None = None
) -> tuple[dict[str, Any], str]:
    """Validate common optimize_geometry_file outcome/payload fields."""
    prefix = f"子零件 {label!r} " if label else ""
    to_dict = getattr(outcome, "to_dict", None)
    optimization_payload = to_dict() if callable(to_dict) else None
    if not isinstance(optimization_payload, dict):
        raise RuntimeError(
            f"{prefix}几何优化返回结果缺少 dict 形式的 to_dict()"
        )
    outcome_status = getattr(outcome, "status", None)
    if outcome_status is None:
        outcome_status = optimization_payload.get("status")
    payload_status = optimization_payload.get("status")
    if outcome_status not in ("succeeded", "partial") or payload_status not in (
        None,
        "succeeded",
        "partial",
    ):
        raise RuntimeError(
            f"{prefix}几何优化未成功: status={outcome_status!r}, "
            f"payload.status={payload_status!r}"
        )
    if (
        outcome_status != "succeeded"
        and payload_status not in (None, outcome_status)
    ):
        raise RuntimeError(
            f"{prefix}几何优化状态不一致: outcome.status={outcome_status!r}, "
            f"payload.status={payload_status!r}"
        )
    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise RuntimeError(
            f"{prefix}优化报告成功但输出模型不存在或为空: {output_path}"
        )
    return optimization_payload, outcome_status


def _skeleton_case_text(
    study_id: str,
    final_name: str,
    selection_rules: dict[str, str] | None = None,
) -> str:
    """Render the skeleton case.yaml shared by single-model and assembly modes."""
    lines = [
        'schema_version: "1.0"',
        f'case_id: "{study_id}"',
        'title: ""',
        "model:",
        f"  file: ../01_geometry/{final_name}",
        "  units: mm",
        "mesh:",
        "  decision: ask",
        "# 待补全（用 02_inventory/observed_inventory.json 里的 face id）：",
        "# materials: [...]",
        "# loads: [...]",
        "# supports: [...]",
    ]
    if selection_rules:
        lines.append("selection_rules:")
        for body_index, role in sorted(
            selection_rules.items(), key=lambda item: int(item[0])
        ):
            lines.append(f'  "body:{role}":')
            lines.append("    mode: body_ids")
            lines.append(f"    ids: [{body_index}]")
    else:
        lines.append("# selection_rules: {...}")
    return "\n".join(lines) + "\n"


def _part_source_rel(part: Any) -> str:
    return f"parts/{part.id}/source{part.file.suffix or '.stp'}"


def _write_rebased_manifest_copy(
    source_path: Path, target_path: Path, raw: dict[str, Any]
) -> tuple[str, str]:
    """Write a self-contained YAML copy; returns (copy_sha, source_sha)."""
    source_sha = sha256_file(source_path)
    text = yaml.safe_dump(raw, allow_unicode=True, sort_keys=False)
    _write_text_atomic(target_path, text)
    return sha256_file(target_path), source_sha


def _copy_verified(source: Path, target: Path) -> str:
    source_sha = sha256_file(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    copied_sha = sha256_file(target)
    if copied_sha != source_sha:
        raise RuntimeError(
            f"文件副本 SHA-256 不一致: source={source_sha} copy={copied_sha} ({target})"
        )
    return source_sha


def _validate_part_single_solid(part_id: str, path: Path, *, timeout_s: int) -> None:
    payload = inspect_geometry_file(path, timeout_s=timeout_s)
    solids = payload["counts"]["solids"]
    if solids != 1:
        raise ValueError(
            f"子零件 {part_id!r} 必须恰好包含 1 个实体，实际 {solids} 个: {path}"
        )


def _normalize_bbox(raw: Any) -> dict[str, list[float]] | None:
    if not isinstance(raw, dict):
        return None
    low = raw.get("min")
    high = raw.get("max")
    if not isinstance(low, list) or not isinstance(high, list):
        return None
    if len(low) != 3 or len(high) != 3:
        return None
    out: dict[str, list[float]] = {"min": [], "max": []}
    for key, values in (("min", low), ("max", high)):
        for value in values:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            number = float(value)
            if not math.isfinite(number):
                return None
            out[key].append(number)
    return out


def _body_bbox_from_inventory(body: dict[str, Any]) -> dict[str, list[float]] | None:
    direct = _normalize_bbox(body.get("bbox_raw"))
    if direct is not None:
        return direct
    vertices = body.get("vertices_raw")
    if not isinstance(vertices, list) or not vertices:
        return None
    points: list[list[float]] = []
    for vertex in vertices:
        if not isinstance(vertex, list) or len(vertex) != 3:
            return None
        point: list[float] = []
        for value in vertex:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None
            number = float(value)
            if not math.isfinite(number):
                return None
            point.append(number)
        points.append(point)
    return {
        "min": [min(point[axis] for point in points) for axis in range(3)],
        "max": [max(point[axis] for point in points) for axis in range(3)],
    }


def _bbox_close(
    part_bbox: dict[str, list[float]] | None,
    body_bbox: dict[str, list[float]] | None,
) -> bool:
    if part_bbox is None or body_bbox is None:
        return False
    for edge in ("min", "max"):
        for part_value, body_value in zip(part_bbox[edge], body_bbox[edge]):
            tolerance = max(
                1e-6,
                _ASSEMBLY_BODY_BBOX_REL_TOL
                * max(1.0, abs(part_value), abs(body_value)),
            )
            if abs(part_value - body_value) > tolerance:
                return False
    return True


def _map_body_roles(
    inventory_data: dict[str, Any], assembly_parts: list[dict[str, Any]]
) -> dict[str, str]:
    """用体积 + 面数 + 顶点数（候选歧义时加 bbox）绑定盘点实体到子零件 role。"""
    bodies = inventory_data.get("bodies")
    if not isinstance(bodies, list) or not bodies:
        raise RuntimeError("inventory.bodies 缺失或为空，无法映射 body→role")
    if len(bodies) != len(assembly_parts):
        raise RuntimeError(
            f"盘点实体数 {len(bodies)} 与装配子零件数 {len(assembly_parts)} 不一致，无法映射"
        )

    def body_sig(body: dict[str, Any]) -> dict[str, Any] | None:
        volume = body.get("volume_raw")
        face_count = body.get("face_count")
        vertex_count = body.get("vertex_count")
        index = body.get("index")
        if (
            isinstance(volume, bool)
            or not isinstance(volume, (int, float))
            or not isinstance(index, int)
            or isinstance(index, bool)
            or isinstance(face_count, bool)
            or not isinstance(face_count, int)
            or isinstance(vertex_count, bool)
            or not isinstance(vertex_count, int)
        ):
            return None
        return {
            "index": index,
            "volume": float(volume),
            "face_count": face_count,
            "vertex_count": vertex_count,
            "bbox": _body_bbox_from_inventory(body),
        }

    body_sigs = [body_sig(body) for body in bodies if isinstance(body, dict)]
    if len(body_sigs) != len(bodies) or any(sig is None for sig in body_sigs):
        raise RuntimeError(
            "inventory 中存在缺少 volume_raw/face_count/vertex_count 的实体，无法做指纹匹配"
        )
    typed_body_sigs = [sig for sig in body_sigs if sig is not None]

    matches: dict[str, dict[str, Any]] = {}
    for part in assembly_parts:
        part_id = str(part["id"])
        part_volume = float(part["volume_raw"])
        part_faces = int(part["face_count"])
        part_vertices = int(part["vertex_count"])
        part_bbox = _normalize_bbox(part.get("bbox_raw"))
        candidates = [
            sig
            for sig in typed_body_sigs
            if sig["face_count"] == part_faces
            and sig["vertex_count"] == part_vertices
            and abs(sig["volume"] - part_volume)
            <= max(1e-9, _ASSEMBLY_BODY_VOLUME_REL_TOL * max(abs(part_volume), 1e-12))
        ]
        if len(candidates) > 1 and part_bbox is not None:
            bbox_candidates = [
                sig for sig in candidates if _bbox_close(part_bbox, sig.get("bbox"))
            ]
            if bbox_candidates:
                candidates = bbox_candidates
        if len(candidates) != 1:
            raise RuntimeError(
                f"子零件 {part_id!r} 无法唯一匹配盘点实体：候选数 {len(candidates)}；"
                f"子零件指纹(volume={part_volume}, faces={part_faces}, vertices={part_vertices}, bbox={part_bbox})；"
                "盘点实体指纹="
                + str(
                    [
                        {
                            "index": sig["index"],
                            "volume": sig["volume"],
                            "face_count": sig["face_count"],
                            "vertex_count": sig["vertex_count"],
                            "bbox": sig["bbox"],
                        }
                        for sig in typed_body_sigs
                    ]
                )
            )
        matches[part_id] = candidates[0]

    assigned_bodies = [match["index"] for match in matches.values()]
    if len(set(assigned_bodies)) != len(assigned_bodies):
        raise RuntimeError(
            "多个子零件匹配到同一个盘点实体，body→role 映射存在歧义: "
            + str({pid: match["index"] for pid, match in matches.items()})
        )
    body_roles = {
        str(match["index"]): part_id for part_id, match in matches.items()
    }
    return {key: body_roles[key] for key in sorted(body_roles, key=int)}


def start_case_assembly(
    assembly_path: str | Path,
    *,
    decisions_path: str | Path,
    study_id: str,
    study_root: str | Path | None = None,
    timeout_s: int = 300,
) -> dict[str, Any]:
    """门 1 装配模式：逐件优化 → 装配 → 盘点 → body↔role 绑定 → 骨架 case。"""
    validate_study_id(study_id)
    if study_root is None:
        study_root = get_study_root()
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, int) or timeout_s <= 0:
        raise ValueError(f"timeout_s 必须为正整数，收到 {timeout_s!r}")

    assembly = load_assembly_file(assembly_path)
    decisions = load_decisions_file(decisions_path, assembly)
    decision_by_part = {item.part_id: item for item in decisions.parts}

    # 先检查 study 目录是否已存在，再做逐件 inspect 子进程预检（P2-17）。
    target_study_dir = study_dir_for(study_root, study_id)
    if target_study_dir.exists():
        raise FileExistsError(f"study 目录已存在，拒绝复用: {target_study_dir}")
    for part in assembly.parts:
        _validate_part_single_solid(part.id, part.file, timeout_s=timeout_s)

    study_dir = _create_study_dir_checked(study_root, study_id)
    try:
        created_at = utc_now()
        geometry_dir = study_dir / "01_geometry"

        manifest_copy = geometry_dir / "assembly.yaml"
        assembly_raw = load_yaml_strict(assembly.manifest_path, label="装配清单")
        if not isinstance(assembly_raw, dict) or not isinstance(
            assembly_raw.get("parts"), list
        ):
            raise RuntimeError(
                f"装配清单顶层结构非法，无法生成 study 内副本: {assembly.manifest_path}"
            )
        raw_parts = assembly_raw["parts"]
        if len(raw_parts) != len(assembly.parts):
            raise RuntimeError(
                f"装配清单 parts 数量 {len(raw_parts)} 与解析结果 {len(assembly.parts)} 不一致"
            )
        for raw_part, part in zip(raw_parts, assembly.parts):
            if not isinstance(raw_part, dict):
                raise RuntimeError(
                    f"装配清单 parts 条目必须为 mapping，无法重定路径: {raw_part!r}"
                )
            raw_part["file"] = _part_source_rel(part)
        manifest_sha, manifest_source_sha = _write_rebased_manifest_copy(
            assembly.manifest_path, manifest_copy, assembly_raw
        )

        decisions_copy = geometry_dir / "gate1_decisions.yaml"
        decisions_raw = load_yaml_strict(decisions.path, label="门 1 决策")
        if not isinstance(decisions_raw, dict) or not isinstance(
            decisions_raw.get("decisions"), dict
        ):
            raise RuntimeError(
                f"门 1 决策顶层结构非法，无法生成 study 内副本: {decisions.path}"
            )
        raw_decisions = decisions_raw["decisions"]
        for part in assembly.parts:
            decision = decision_by_part[part.id]
            if decision.config_path is not None:
                raw_entry = raw_decisions.get(part.id)
                if not isinstance(raw_entry, dict):
                    raise RuntimeError(
                        f"门 1 决策缺少子零件 {part.id!r} 的 mapping，无法重定 config 路径"
                    )
                raw_entry["config"] = f"geom/{part.id}.yaml"
        decisions_sha, decisions_source_sha = _write_rebased_manifest_copy(
            decisions.path, decisions_copy, decisions_raw
        )

        parts_root = geometry_dir / "parts"
        parts_root.mkdir(parents=True, exist_ok=True)
        geom_configs_dir = geometry_dir / "geom"

        part_records: list[dict[str, Any]] = []
        asm_inputs: list[tuple[str, Path]] = []
        optimization_payloads: dict[str, Any] = {}
        warnings: list[str] = []

        for part in assembly.parts:
            decision = decision_by_part[part.id]
            part_dir = parts_root / part.id
            part_dir.mkdir(parents=True, exist_ok=True)
            source_suffix = part.file.suffix or ".stp"
            source_copy = part_dir / f"source{source_suffix}"
            source_sha = _copy_verified(part.file, source_copy)

            config_study_rel: str | None = None
            config_source_path: str | None = None
            config_sha256: str | None = None
            if decision.config_path is not None:
                geom_configs_dir.mkdir(parents=True, exist_ok=True)
                config_copy = geom_configs_dir / f"{part.id}.yaml"
                config_sha256 = _copy_verified(decision.config_path, config_copy)
                config_study_rel = _relative_to_study(study_dir, config_copy)
                config_source_path = str(decision.config_path)

            record: dict[str, Any] = {
                "id": part.id,
                "source": {"path": str(part.file), "sha256": source_sha},
                "decision": decision.choice,
                "mode": decision.mode,
                "config": (
                    {
                        "path": config_study_rel,
                        "sha256": config_sha256,
                        "source_path": config_source_path,
                    }
                    if config_study_rel is not None
                    else None
                ),
                "request": decision.request,
                "provenance": (
                    part.provenance.model_dump(mode="json")
                    if part.provenance is not None
                    else None
                ),
                "optimized": decision.choice != "skip",
                "output": None,
                "optimization_result": None,
            }

            if decision.choice == "skip":
                final_part_path = source_copy
                optimization_payloads[part.id] = {
                    "status": "skipped",
                    "decision": "skip",
                }
            else:
                if decision.mode is None:
                    raise RuntimeError(
                        f"子零件 {part.id!r} 的非 skip 决策缺少 mode（内部状态不一致）"
                    )
                optimized_path = part_dir / "optimized.step"
                outcome = optimize_geometry_file(
                    source_copy,
                    optimized_path,
                    mode=decision.mode,
                    config_path=(
                        (study_dir / config_study_rel)
                        if config_study_rel is not None
                        else None
                    ),
                    timeout_s=timeout_s,
                )
                optimization_payload, outcome_status = _validate_optimization_outcome(
                    outcome, optimized_path, label=part.id
                )
                counts_after = optimization_payload.get("counts_after")
                if isinstance(counts_after, dict) and counts_after.get("solids") != 1:
                    raise RuntimeError(
                        f"子零件 {part.id!r} 优化后实体数应为 1，实际 {counts_after.get('solids')!r}"
                    )
                result_path = part_dir / "optimization_result.json"
                write_json_atomic(result_path, optimization_payload)
                record["optimization_result"] = {
                    "path": _relative_to_study(study_dir, result_path),
                    "sha256": sha256_file(result_path),
                }
                optimization_payloads[part.id] = optimization_payload
                part_warnings = optimization_payload.get("warnings")
                if isinstance(part_warnings, list):
                    warnings.extend(
                        f"{part.id}: {w}" for w in part_warnings if isinstance(w, str)
                    )
                final_part_path = optimized_path

            record["output"] = {
                "path": _relative_to_study(study_dir, final_part_path),
                "sha256": sha256_file(final_part_path),
            }
            part_records.append(record)
            asm_inputs.append((part.id, final_part_path))

        # 验证 study 内重定路径的副本可以独立重新加载（原输入目录不可用也不受影响）。
        staged_assembly = load_assembly_file(manifest_copy)
        load_decisions_file(decisions_copy, staged_assembly)

        final_path = geometry_dir / "final.step"
        asm_payload = assemble_geometry_parts(
            asm_inputs, final_path, timeout_s=timeout_s
        )
        final_sha256 = sha256_file(final_path)
        asm_parts = asm_payload["parts"]

        # 把装配签名回填进每件记录
        asm_part_by_id = {str(item["id"]): item for item in asm_parts}
        for record in part_records:
            signature = asm_part_by_id[record["id"]]
            record["signature"] = {
                "solid_index": signature["solid_index"],
                "volume_raw": signature["volume_raw"],
                "bbox_raw": signature["bbox_raw"],
                "face_count": signature["face_count"],
                "vertex_count": signature["vertex_count"],
            }

        # 5. 对最终装配体做一次真机盘点
        inventory_dir = study_dir / "02_inventory"
        inventory_path = inventory_dir / "observed_inventory.json"
        pipeline.run_inventory_for_model(
            final_path,
            case_id=study_id,
            run_id=_INVENTORY_RUN_ID,
            output_path=inventory_path,
            run_root=inventory_dir,
        )
        if not inventory_path.is_file():
            raise RuntimeError(f"盘点未生成 inventory 文件: {inventory_path}")
        try:
            inventory_data = json.loads(inventory_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(
                f"inventory JSON 无法解析: {inventory_path}: {exc}"
            ) from exc
        if not isinstance(inventory_data, dict):
            raise RuntimeError(f"inventory JSON 顶层必须是对象: {inventory_path}")
        inventory_model_sha256 = inventory_data.get("model_sha256")
        if (
            not isinstance(inventory_model_sha256, str)
            or inventory_model_sha256.strip().lower() != final_sha256
        ):
            raise RuntimeError(
                "inventory.model_sha256 与最终模型 SHA-256 不一致: "
                f"{inventory_model_sha256!r} != {final_sha256!r}"
            )
        inventory_model_sha256 = inventory_model_sha256.strip().lower()
        body_roles = _map_body_roles(inventory_data, asm_parts)
        inventory_sha256 = sha256_file(inventory_path)

        # 6. 装配清单/摘要产物
        assembly_manifest = {
            "schema_version": "1.0",
            "assembly_id": assembly.spec.assembly_id,
            "operation": "compound",
            "units": assembly.spec.units,
            "manifests": {
                "assembly": {
                    "path": _relative_to_study(study_dir, manifest_copy),
                    "sha256": manifest_sha,
                    "source_path": str(assembly.manifest_path),
                    "source_sha256": manifest_source_sha,
                    "rebased": True,
                },
                "decisions": {
                    "path": _relative_to_study(study_dir, decisions_copy),
                    "sha256": decisions_sha,
                    "source_path": str(decisions.path),
                    "source_sha256": decisions_source_sha,
                    "rebased": True,
                },
            },
            "parts": part_records,
            "final": {
                "path": _relative_to_study(study_dir, final_path),
                "sha256": final_sha256,
            },
        }
        assembly_manifest_path = geometry_dir / "assembly_manifest.json"
        write_json_atomic(assembly_manifest_path, assembly_manifest)
        assembly_manifest_sha = sha256_file(assembly_manifest_path)

        optimization_summary = {
            "schema_version": "1.0",
            "assembly_id": assembly.spec.assembly_id,
            "parts": optimization_payloads,
            "warnings": warnings,
            "assembly": {
                "solid_count": asm_payload["solid_count"],
                "parts": asm_parts,
            },
        }
        optimization_summary_path = geometry_dir / "optimization_summary.json"
        write_json_atomic(optimization_summary_path, optimization_summary)
        optimization_summary_record = {
            "path": _relative_to_study(study_dir, optimization_summary_path),
            "sha256": sha256_file(optimization_summary_path),
        }

        # 7. 骨架 case.yaml（预填 body:<role> 选择规则）
        case_path = study_dir / "03_case" / "case.yaml"
        _write_text_atomic(
            case_path, _skeleton_case_text(study_id, final_path.name, body_roles)
        )
        case_sha256 = sha256_file(case_path)

        # 8. study.json
        study: dict[str, Any] = {
            "schema_version": STUDY_SCHEMA_VERSION,
            "study_id": study_id,
            "created_at": created_at,
            "updated_at": created_at,
            "tool_version": __version__,
            "model": {
                "kind": "assembly",
                "assembly": {
                    "assembly_id": assembly.spec.assembly_id,
                    "operation": "compound",
                    "manifest": {
                        "path": _relative_to_study(study_dir, manifest_copy),
                        "sha256": manifest_sha,
                    },
                    "decisions": {
                        "path": _relative_to_study(study_dir, decisions_copy),
                        "sha256": decisions_sha,
                    },
                    "assembly_manifest": {
                        "path": _relative_to_study(study_dir, assembly_manifest_path),
                        "sha256": assembly_manifest_sha,
                    },
                    "optimization_summary": optimization_summary_record,
                },
                "parts": part_records,
                "final": {
                    "path": _relative_to_study(study_dir, final_path),
                    "sha256": final_sha256,
                },
                "optimized": any(record["optimized"] for record in part_records),
            },
            "geometry_gate": {
                "decision": "per_part",
                "mode": None,
                "config": None,
                "executed_at": utc_now(),
                "per_part": {
                    record["id"]: {
                        "choice": record["decision"],
                        "mode": record["mode"],
                        "config": record["config"]["path"] if record["config"] else None,
                        "request": record["request"],
                    }
                    for record in part_records
                },
            },
            "inventory": {
                "path": _relative_to_study(study_dir, inventory_path),
                "sha256": inventory_sha256,
                "model_sha256": inventory_model_sha256,
                "body_roles": body_roles,
            },
            "case": {
                "path": _relative_to_study(study_dir, case_path),
                "sha256": case_sha256,
            },
            "mesh_gate": {"decision": "ask"},
            "runs": [],
        }
        save_study(study_dir, study)
    except BaseException as exc:
        _handle_start_case_failure(study_dir, exc)
        raise

    return {
        "status": "succeeded",
        "study_id": study_id,
        "study_dir": str(study_dir),
        "decision": "per_part",
        "final_model": str(final_path),
        "final_model_sha256": final_sha256,
        "inventory": str(inventory_path),
        "inventory_model_sha256": inventory_model_sha256,
        "case": str(case_path),
        "body_roles": body_roles,
        "part_decisions": {
            record["id"]: {
                "choice": record["decision"],
                "mode": record["mode"],
                "config": record["config"]["path"] if record["config"] else None,
            }
            for record in part_records
        },
        "study": study,
    }
