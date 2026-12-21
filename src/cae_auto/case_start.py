"""模型级门 1（start-case）：建立 study 目录并冻结几何前处理结果。

流程：输入校验 → 建 study 目录 → 复制源模型 → [可选几何优化] →
盘点最终模型 → 写骨架 case.yaml → 写 study.json。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from cae_auto import __version__, pipeline
from cae_auto.geometry_optimization import (
    OPTIMIZER_MODES,
    optimize_geometry_file,
)
from cae_auto.study import (
    DEFAULT_STUDY_ROOT,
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


def start_case(
    model_path: str | Path,
    *,
    decision: str,
    study_id: str,
    mode: str | None = None,
    config_path: str | Path | None = None,
    study_root: str | Path = DEFAULT_STUDY_ROOT,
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
    validate_study_id(study_id)
    source_path = Path(model_path).expanduser().resolve()
    if not source_path.exists():
        raise FileNotFoundError(f"模型文件不存在: {source_path}")
    if not source_path.is_file():
        raise ValueError(f"model_path 必须是文件: {source_path}")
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
    study_dir = create_study_dir(study_root, study_id)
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
        if decision == "optimize":
            final_path = study_dir / "01_geometry" / "final.step"
            outcome = optimize_geometry_file(
                source_copy,
                final_path,
                mode=selected_mode,
                config_path=resolved_config,
                timeout_s=timeout_s,
            )
            to_dict = getattr(outcome, "to_dict", None)
            optimization_payload = to_dict() if callable(to_dict) else None
            if not isinstance(optimization_payload, dict):
                raise RuntimeError("几何优化返回结果缺少 dict 形式的 to_dict()")
            outcome_status = getattr(outcome, "status", None)
            if outcome_status is None:
                outcome_status = optimization_payload.get("status")
            payload_status = optimization_payload.get("status")
            if outcome_status != "succeeded" or payload_status not in (None, "succeeded"):
                raise RuntimeError(
                    f"几何优化未成功: status={outcome_status!r}, "
                    f"payload.status={payload_status!r}"
                )
            if not final_path.is_file() or final_path.stat().st_size <= 0:
                raise RuntimeError(
                    f"几何优化报告成功但输出模型不存在或为空: {final_path}"
                )
            write_json_atomic(
                study_dir / "01_geometry" / "optimization_result.json",
                optimization_payload,
            )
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
        case_text = (
            'schema_version: "1.0"\n'
            f'case_id: "{study_id}"\n'
            'title: ""\n'
            "model:\n"
            f"  file: ../01_geometry/{final_path.name}\n"
            "  units: mm\n"
            "mesh:\n"
            "  decision: ask\n"
            "# 待补全（用 02_inventory/observed_inventory.json 里的 face id）：\n"
            "# materials: [...]\n"
            "# loads: [...]\n"
            "# supports: [...]\n"
            "# selection_rules: {...}\n"
        )
        case_path.write_text(case_text, encoding="utf-8", newline="\n")
        case_sha256 = sha256_file(case_path)

        # 7. 写 study.json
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
            "geometry_gate": {
                "decision": decision,
                "mode": selected_mode if decision == "optimize" else None,
                "config": str(resolved_config) if resolved_config is not None else None,
                "executed_at": gate_executed_at,
            },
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
    except BaseException:
        shutil.rmtree(study_dir, ignore_errors=True)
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
