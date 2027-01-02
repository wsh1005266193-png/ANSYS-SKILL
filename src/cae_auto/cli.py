"""Minimal command line entrypoint for the verified unified pipeline."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

from .pipeline import (
    DEFAULT_RUN_ROOT,
    UnsupportedPipelineCase,
    preview_case,
    run_case,
    run_inventory_for_case,
)

_JSON_OUT_RAW_LIMIT_BYTES = 64 * 1024
_JSON_OUT_SCAN_LIMIT = 256


def _add_json_out_option(parser: argparse.ArgumentParser) -> None:
    """为根解析器及所有子命令添加 ``--json-out PATH``（保留 stdout 输出）。"""
    parser.add_argument(
        "--json-out",
        default=None,
        metavar="PATH",
        help="同时将最终 JSON 结果原子写入指定文件（stdout 行为不变）",
    )
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                _add_json_out_option(child)


def _extract_json_out(argv: list[str]) -> str | None:
    """在 argparse 之前扫描 ``--json-out`` 值（最后一个生效，与 argparse 一致）。"""
    value: str | None = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--json-out" and index + 1 < len(argv):
            value = argv[index + 1]
            index += 2
            continue
        if token.startswith("--json-out="):
            value = token.split("=", 1)[1]
        index += 1
    return value or None


def _json_out_payload_text(output: str) -> str:
    """把 stdout 文本转成合法 JSON 文本；非 JSON 输出封装为 unparsed payload。"""
    stripped = output.strip()
    if not stripped:
        return output
    try:
        json.loads(stripped)
        return output
    except json.JSONDecodeError:
        pass
    attempts = 0
    for match in reversed(list(re.finditer(r"[\[{]", stripped))):
        attempts += 1
        if attempts > _JSON_OUT_SCAN_LIMIT:
            break
        candidate = stripped[match.start() :]
        try:
            json.loads(candidate)
            return candidate + "\n"
        except json.JSONDecodeError:
            continue
    raw_bytes = output.encode("utf-8")
    if len(raw_bytes) > _JSON_OUT_RAW_LIMIT_BYTES:
        raw = raw_bytes[:_JSON_OUT_RAW_LIMIT_BYTES].decode("utf-8", errors="ignore")
    else:
        raw = output
    return json.dumps({"status": "unparsed", "raw": raw}, ensure_ascii=False) + "\n"


def _write_json_out(path_text: str, output: str) -> None:
    """同目录临时文件 + fsync + os.replace 原子写入；失败时清理临时文件。"""
    target = Path(path_text).expanduser()
    if target.exists() and not target.is_file():
        raise OSError(f"--json-out 目标不是普通文件: {target}")
    parent = target.parent if str(target.parent) else Path(".")
    if not parent.is_dir():
        raise FileNotFoundError(f"--json-out 目录不存在: {parent}")
    content = _json_out_payload_text(output)
    fd, tmp_name = tempfile.mkstemp(
        prefix=target.name + ".", suffix=".tmp", dir=str(parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _study_inventory_path(study_dir: str | Path) -> Path:
    return Path(study_dir) / "02_inventory" / "observed_inventory.json"


def _implicit_study_inventory(case_yaml: str | Path) -> Path | None:
    case_path = Path(case_yaml).expanduser().resolve()
    if case_path.parent.name != "03_case":
        return None
    study_dir = case_path.parent.parent
    if not (study_dir / "study.json").is_file():
        return None
    inventory_path = _study_inventory_path(study_dir)
    if not inventory_path.is_file():
        return None
    return inventory_path


def _register_failed_study_run(
    study_dir: str | Path,
    *,
    case_yaml: str | Path,
    run_id: str,
    run_root: str | Path | None,
    error: str,
) -> dict[str, object]:
    """Best-effort registration of an exception-failed run into study.json.

    Only records when the run directory + run_manifest.json were established;
    registration errors are returned (never raised) so the original failure is
    preserved in CLI output.
    """
    from . import study as study_module

    run_dir: Path | None = None
    candidates: list[Path] = []
    try:
        from .contract import load_case_file

        bundle = load_case_file(case_yaml)
        base_root = Path(run_root).expanduser() if run_root else Path(study_dir) / "runs"
        candidates.append(base_root / bundle.case.case_id / run_id)
    except Exception:
        pass
    if run_root is not None:
        root = Path(run_root).expanduser()
        if root.is_dir():
            candidates.extend(sorted(match.parent for match in root.glob(f"*/{run_id}/run_manifest.json")))
    for candidate in candidates:
        if (candidate / "run_manifest.json").is_file():
            run_dir = candidate
            break
    if run_dir is None:
        return {
            "status": "not_applicable",
            "reason": "run dir/run_manifest.json 未建立，无失败证据可登记",
        }
    try:
        manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {"status": "failed", "error": f"manifest 读取失败: {exc}"}
    if not isinstance(manifest, dict):
        return {"status": "failed", "error": "manifest 不是 JSON 对象"}
    hashes: dict[str, str | None] = {
        "case_sha256": None,
        "model_sha256": None,
        "inventory_sha256": None,
    }
    for item in manifest.get("inputs") or []:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role", "")).lower()
        sha = item.get("sha256")
        if not isinstance(sha, str):
            continue
        if role in ("case", "case_yaml"):
            hashes["case_sha256"] = sha
        elif role in ("model", "geometry"):
            hashes["model_sha256"] = sha
        elif role == "inventory":
            hashes["inventory_sha256"] = sha
    try:
        record = study_module.record_run(
            study_dir,
            run_id=run_id,
            kind="run-case",
            run_dir=run_dir,
            status="failed",
            case_sha256=hashes["case_sha256"],
            model_sha256=hashes["model_sha256"],
            inventory_sha256=hashes["inventory_sha256"],
            error=error,
            source_identity=(
                manifest.get("source_revision")
                if isinstance(manifest.get("source_revision"), dict)
                else None
            ),
        )
        return {
            "status": "recorded",
            "run_id": run_id,
            "run_dir": str(run_dir),
            "retryable": record.get("retryable"),
        }
    except Exception as exc:
        return {
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}",
            "run_id": run_id,
            "run_dir": str(run_dir),
        }


def _main_impl(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cae-auto")
    sub = parser.add_subparsers(dest="command", required=True)
    p_inv = sub.add_parser("inventory", help="real Workbench geometry inventory for a case")
    p_inv.add_argument("case_yaml")
    p_inv.add_argument("--run-id", required=True)
    p_inv.add_argument("--run-root", default=None, help="默认 CAE_AUTO_RUN_ROOT 或 <repo>/ansys_work/cae_auto/cases")
    p_inv.add_argument("--output", default=None)

    p_doctor = sub.add_parser(
        "doctor",
        help="offline environment/path/ANSYS checklist (never launches ANSYS)",
    )
    p_doctor.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="output format (json default; markdown report)",
    )

    p_chains = sub.add_parser(
        "chains",
        help="list selectable analysis chains, link types and shared-model rules (offline)",
    )
    p_chains.add_argument("--json", action="store_true", help="JSON output (default)")
    p_chains.add_argument(
        "--supported-only",
        action="store_true",
        help="only list implemented chains (hide planned entries)",
    )
    p_chains.add_argument(
        "--check",
        default=None,
        help="comma-separated analysis kinds to classify as a custom result-coupled chain",
    )
    p_chains.add_argument(
        "--check-shared",
        default=None,
        help="comma-separated analysis kinds to classify as a shared-model group",
    )

    p_plan = sub.add_parser("plan", help="offline intake preview (no solver launch)")
    p_plan.add_argument("case_yaml")
    p_plan.add_argument("--inventory", default=None)
    p_plan.add_argument("--study", default=None)
    p_plan.add_argument("--element-size-mm", type=float, default=None)
    p_plan.add_argument(
        "--allow-unverified-inventory",
        action="store_true",
        help="accept an inventory without model_sha256 (recorded as unverified)",
    )
    p_plan.add_argument(
        "--allow-model-default-material",
        action="store_true",
        help="acknowledge routes that fall back to the imported model default material",
    )

    p_run = sub.add_parser("run-case", help="dispatch one supported case and write RunManifest")
    p_run.add_argument("case_yaml")
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--inventory", default=None)
    p_run.add_argument("--run-root", default=None, help="默认 CAE_AUTO_RUN_ROOT 或 <repo>/ansys_work/cae_auto/cases")
    p_run.add_argument("--element-size-mm", type=float, default=None)
    p_run.add_argument("--allow-model-default-material", action="store_true")
    p_run.add_argument(
        "--allow-unverified-inventory",
        action="store_true",
        help="accept an inventory without model_sha256 (recorded as unverified; mismatches still rejected)",
    )
    p_run.add_argument("--timeout-s", type=int, default=1800)
    p_run.add_argument("--setup-timeout-s", type=int, default=600)
    p_run.add_argument(
        "--readback-rel-tol",
        type=float,
        default=1e-4,
        help="relative tolerance for initial vs post-update readback metric comparison (default 1e-4)",
    )
    p_run.add_argument(
        "--allow-readback-mismatch",
        action="store_true",
        help="explicitly allow readback mismatches as a warning instead of failing transport",
    )
    p_run.add_argument(
        "--study",
        default=None,
        help="study directory: place the run under <study>/runs and record it in study.json",
    )

    p_geo = sub.add_parser(
        "optimize-geometry",
        help="optional load-aware geometry preprocessing via embedded subskill subskills/sim-geom-opt (no mesh / no solver)",
    )
    p_geo.add_argument("model", help="input STEP/STP path")
    p_geo.add_argument("--output", required=True, help="optimized STEP/STP path (must differ from input)")
    p_geo.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_geo.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config")
    p_geo.add_argument("--timeout-s", type=int, default=300)

    p_start = sub.add_parser(
        "start-case",
        help="gate 1 (model level): execute user's geometry decision and create a study (final model + inventory + skeleton case)",
    )
    p_start.add_argument(
        "model",
        nargs="?",
        default=None,
        help="single input model (STEP/STP) path; omit when using --assembly",
    )
    p_start.add_argument(
        "--assembly",
        default=None,
        help="assembly manifest YAML (multi-part gate 1: per-part optimize then compound)",
    )
    p_start.add_argument(
        "--decisions",
        default=None,
        help="gate 1 per-part decisions YAML (required with --assembly)",
    )
    p_start.add_argument("--study-id", required=True)
    p_start.add_argument(
        "--decision",
        default=None,
        choices=("skip", "optimize"),
        help="single-model gate 1 decision (required without --assembly; must come from the user)",
    )
    p_start.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_start.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config (fine-grained choice C)")
    p_start.add_argument("--study-root", default=None, help="默认 CAE_AUTO_STUDY_ROOT 或 <repo>/ansys_work/cae_auto/studies")
    p_start.add_argument("--timeout-s", type=int, default=300)

    p_study = sub.add_parser(
        "study-status",
        help="recompute study artifact hashes and report stale steps",
    )
    p_study.add_argument("study_dir")
    p_confirm_case = sub.add_parser(
        "study-confirm-case",
        help="confirm the current 03_case/case.yaml hash as the study baseline",
    )
    p_confirm_case.add_argument("study_dir")
    p_confirm_case.add_argument("--operator", default=None)

    p_review = sub.add_parser(
        "review-run",
        help="write the four-column offline review_summary.json/.md for a run directory",
    )
    p_review.add_argument("run_dir")
    p_review.add_argument(
        "--convergence-result",
        default=None,
        help="optional convergence_result.json path to link into numerical_checks",
    )

    p_adopt = sub.add_parser(
        "record-adoption",
        help="validate and record adoption.json (accepted_with_limitations etc.) for a run",
    )
    p_adopt.add_argument("run_dir")
    p_adopt.add_argument("--run-id", default=None)
    p_adopt.add_argument(
        "--decision",
        required=True,
        choices=(
            "accepted_for_engineering",
            "accepted_with_limitations",
            "rejected",
        ),
    )
    p_adopt.add_argument("--reason", required=True)
    p_adopt.add_argument("--scope", default=None)
    p_adopt.add_argument("--operator", default=None)
    p_adopt.add_argument("--reviewer", default=None)
    p_adopt.add_argument("--linked-convergence", default=None)
    p_adopt.add_argument(
        "--accept-standalone",
        action="store_true",
        help="standalone 运行显式确认几何方法/来源/适用范围，允许有限采用（仍不能正式采用）",
    )

    p_peak = sub.add_parser(
        "locate-stress-peak",
        help="offline RST stress-peak location + suggested local mesh refinements",
    )
    p_peak.add_argument("run_dir")
    p_peak.add_argument("--kind", choices=("element", "nodal"), default="nodal")
    p_peak.add_argument("--top-n", type=int, default=5)
    p_peak.add_argument("--set-index", type=int, default=0)
    p_peak.add_argument("--face-tol-mm", type=float, default=1e-3)
    p_peak.add_argument("--system", default=None, help="多系统 RST 选择，如 SYS-1 / SYS-2")
    p_peak.add_argument("--rst", default=None, help="显式指定 RST 文件路径")

    p_viz = sub.add_parser(
        "export-viz",
        help="offline RST → 3D viz JSON (surface triangles + nodal fields + peaks; no ANSYS launch)",
    )
    p_viz.add_argument("run_dir")
    p_viz.add_argument("--output", default=None, help="输出路径（默认 <run_dir>/viz_export.json）")
    p_viz.add_argument("--set-index", type=int, default=0)
    p_viz.add_argument("--top-n", type=int, default=5)
    p_viz.add_argument("--rst", default=None, help="可选显式 RST 路径（默认从 run 目录定位）")
    p_viz.add_argument("--system", default=None, help="多系统 RST 选择，如 SYS-1 / SYS-2")
    p_viz.add_argument("--fields", default=None, help="逗号分隔的场子集（如 equivalent_stress,displacement_magnitude）")
    p_viz.add_argument("--max-nodes", type=int, default=None, help="软上限：节点数超过时告警（不截断）")
    p_viz.add_argument("--max-triangles", type=int, default=None, help="软上限：三角面数超过时告警（不截断）")

    p_cand = sub.add_parser(
        "bolt-candidates",
        help="discover coaxial cylindrical hole pairs in an inventory as suggested bolt candidates (no solver launch)",
    )
    p_cand.add_argument("inventory_json")
    p_cand.add_argument("--reference-body", type=int, required=True)
    p_cand.add_argument("--mobile-body", type=int, required=True)
    p_cand.add_argument("--units", default="mm", choices=("mm", "m"))
    p_cand.add_argument("--axis-angle-tol-deg", type=float, default=3.0)
    p_cand.add_argument("--position-tol-mm", type=float, default=0.5)

    p_suggest = sub.add_parser(
        "suggest-selections",
        help="suggest face selection rules: feature groups + candidates with suggested use and confidence (read-only, no solver launch)",
    )
    p_suggest.add_argument("case_yaml")
    p_suggest.add_argument(
        "--inventory",
        default=None,
        help="observed_inventory.json（缺省自动找 <study>/02_inventory/observed_inventory.json）",
    )

    p_preview = sub.add_parser(
        "preview-selections",
        help="colour bound faces and suggestion candidates in Mechanical and export a 3D highlight PNG (real Workbench batch)",
    )
    p_preview.add_argument("case_yaml")
    p_preview.add_argument("--run-id", required=True)
    p_preview.add_argument("--study", default=None, help="study 目录（缺省：case 在 <study>/03_case 下时自动取 <study>）")
    p_preview.add_argument("--inventory", default=None)

    p_open_review = sub.add_parser(
        "open-selection-review",
        help="create a Workbench review project with NamedSelections and launch Workbench GUI for manual face edits",
    )
    p_open_review.add_argument("case_yaml")
    p_open_review.add_argument("--review-id", required=True)
    p_open_review.add_argument("--study", default=None, help="study 目录（缺省：case 在 <study>/03_case 下时自动取 <study>）")
    p_open_review.add_argument("--inventory", default=None)
    p_open_review.add_argument(
        "--no-launch",
        action="store_true",
        help="只生成复核工程，不拉起 Workbench 窗口",
    )

    p_sync_review = sub.add_parser(
        "sync-selections-from-project",
        help="read NamedSelection face ids from a review project and sync changed selection_rules back to case.yaml",
    )
    p_sync_review.add_argument("case_yaml")
    review_target = p_sync_review.add_mutually_exclusive_group(required=True)
    review_target.add_argument("--review-id", default=None)
    review_target.add_argument("--review-dir", default=None, help="复核临时目录（含 review_manifest.json）")
    p_sync_review.add_argument("--study", default=None, help="study 目录（缺省：case 在 <study>/03_case 下时自动取 <study>）")
    p_sync_review.add_argument("--inventory", default=None)
    p_sync_review.add_argument(
        "--force",
        action="store_true",
        help="review_stale 时显式强制写回（必须同时提供 --force-reason）",
    )
    p_sync_review.add_argument("--force-reason", default=None)
    p_sync_review.add_argument("--run-root", default=None)

    p_clean_review = sub.add_parser(
        "clean-selection-review",
        help="discard a selection review project directory without writing back to case.yaml",
    )
    p_clean_review.add_argument("case_yaml")
    clean_target = p_clean_review.add_mutually_exclusive_group(required=True)
    clean_target.add_argument("--review-id", default=None)
    clean_target.add_argument("--review-dir", default=None)
    p_clean_review.add_argument("--study", default=None)
    p_clean_review.add_argument("--run-root", default=None)

    p_next = sub.add_parser(
        "next",
        help="offline deterministic next-step guide for a study dir or case.yaml (read-only)",
    )
    p_next.add_argument("target", help="study 目录或 case.yaml 路径")

    p_ai = sub.add_parser(
        "ai",
        help="read-only AI advisor (status / models / ask / diagnose; offline rule fallback)",
    )
    ai_sub = p_ai.add_subparsers(dest="ai_action", required=True)
    ai_sub.add_parser("status", help="show AI provider status (never prints api_key)")
    ai_sub.add_parser(
        "models",
        help="list models from the configured OpenAI-compatible endpoint (read-only; never prints api_key)",
    )
    p_ai_ask = ai_sub.add_parser(
        "ask", help="ask a question about a study/case (read-only; OpenAI-compatible or offline rules)"
    )
    p_ai_ask.add_argument("--question", required=True)
    p_ai_ask.add_argument("--study", default=None, help="study 目录")
    p_ai_ask.add_argument("--case", default=None, help="case.yaml 路径")
    p_ai_ask.add_argument("--run-dir", default=None, help="run 目录（可选，读取复核/指标摘要）")
    p_ai_ask.add_argument(
        "--context",
        action="append",
        default=None,
        metavar="PATH",
        help="附加上下文文件（可重复）",
    )
    p_ai_diag = ai_sub.add_parser(
        "diagnose", help="diagnose current study/case status (read-only)"
    )
    p_ai_diag.add_argument("--study", default=None, help="study 目录")
    p_ai_diag.add_argument("--case", default=None, help="case.yaml 路径")
    p_ai_diag.add_argument("--run-dir", default=None, help="run 目录（可选，读取复核/指标摘要）")
    p_ai_diag.add_argument(
        "--context",
        action="append",
        default=None,
        metavar="PATH",
        help="附加上下文文件（可重复）",
    )

    p_conv = sub.add_parser(
        "mesh-convergence",
        help="gate 2 option D: solve the case at 2-5 global mesh sizes and compare metrics",
        description=(
            "gate 2 option D: solve the case at 2-5 global mesh sizes and compare metrics; "
            "decision_mode defaults to legacy (finest-sample-pair max relative change); "
            "--criterion gci enables GCI and records separate gci_converged/gci_grade while "
            "legacy_converged is always kept distinct"
        ),
    )
    p_conv.add_argument("case_yaml")
    p_conv.add_argument("--run-id", required=True)
    p_conv.add_argument("--run-root", default=None, help="默认 CAE_AUTO_RUN_ROOT 或 <repo>/ansys_work/cae_auto/cases")
    p_conv.add_argument("--inventory", default=None)
    p_conv.add_argument("--sizes", default=None, help="comma-separated mm sizes, coarse -> fine")
    p_conv.add_argument("--levels", type=int, default=3)
    p_conv.add_argument("--factor", type=float, default=1.4)
    p_conv.add_argument("--tolerance", type=float, default=0.05)
    p_conv.add_argument(
        "--criterion",
        choices=("legacy", "gci"),
        default="legacy",
        help="收敛判据：legacy=最细两档最大相对变化（默认）；gci=GCI/Richardson（converged=grade pass）",
    )
    p_conv.add_argument("--p-theory", type=float, default=None, help="GCI 理论阶（两档默认阶；缺省按 element_order 推断）")
    p_conv.add_argument("--element-size-mm", type=float, default=2.0)
    p_conv.add_argument("--timeout-s", type=int, default=1800)
    p_conv.add_argument("--setup-timeout-s", type=int, default=600)
    p_conv.add_argument(
        "--allow-model-default-material",
        action="store_true",
        help="acknowledge routes that fall back to the imported model default material",
    )
    p_conv.add_argument(
        "--study",
        default=None,
        help="study directory: run under <study>/runs and register the convergence study + levels",
    )
    p_conv.add_argument(
        "--reuse-from",
        default=None,
        help="previous convergence run/result or study directory to reuse matching level results from",
    )
    p_conv.add_argument(
        "--allow-reuse",
        action="store_true",
        help="explicitly allow --reuse-from reuse after fingerprint/manifest/delivery checks",
    )
    p_conv.add_argument("--operator", default=None)
    p_conv.add_argument(
        "--qoi-metric",
        action="append",
        default=None,
        dest="qoi_metric",
        metavar="METRIC",
        help="要作为主量（primary）评估的指标名，可重复或逗号分隔（默认按 metric_role 推断）",
    )

    p_ml = sub.add_parser(
        "material-library",
        help="材质牌号库管理：列出 / 同步 Workbench Engineering Data XML / 新增牌号",
    )
    ml_sub = p_ml.add_subparsers(dest="material_action", required=True)
    ml_sub.add_parser("list", help="列出材质库牌号与 Engineering Data XML 路径")
    p_ml_sync = ml_sub.add_parser("sync", help="从材质库 YAML 重建 Engineering Data XML")
    p_ml_sync.add_argument("--output", default=None, help="可选 XML 输出路径")
    p_ml_add = ml_sub.add_parser(
        "add", help="新增牌号（写入材质库 YAML 并同步 Engineering Data XML）"
    )
    p_ml_add.add_argument("--grade", required=True)
    p_ml_add.add_argument("--e", type=float, required=True, dest="youngs_modulus_Pa")
    p_ml_add.add_argument("--nu", type=float, required=True, dest="poisson_ratio")
    p_ml_add.add_argument("--rho", type=float, required=True, dest="density_kg_m3")
    p_ml_add.add_argument("--k", type=float, default=None, dest="thermal_conductivity_W_mK")
    p_ml_add.add_argument("--cp", type=float, default=None, dest="specific_heat_J_kgK")
    p_ml_add.add_argument("--yield", type=float, default=None, dest="yield_strength_Pa")
    p_ml_add.add_argument("--uts", type=float, default=None, dest="ultimate_strength_Pa")
    p_ml_add.add_argument("--aliases", default="", help="可选，逗号分隔别名")
    p_ml_add.add_argument("--source", default="", help="可选，数据来源说明")

    # Additive mesh-only commands (structural / thermal-solid, separate modules
    # under cae_auto.meshing); existing routes stay unchanged.
    from .meshing.cli import register_mesh_subcommands

    register_mesh_subcommands(sub)
    _add_json_out_option(parser)
    args = parser.parse_args(argv)
    if (
        getattr(args, "study", None) is not None
        and getattr(args, "run_root", None) is not None
    ):
        print(
            json.dumps(
                {
                    "status": "rejected",
                    "error": "--study 与 --run-root 不能同时指定：--study 已把运行目录固定为 <study>/runs",
                },
                ensure_ascii=False,
            )
        )
        return 2
    if args.command == "material-library":
        from . import engineering_data as ed
        from .materials import MaterialLibraryError

        try:
            if args.material_action == "list":
                library = ed.default_material_library()
                payload = {
                    "status": "succeeded",
                    "library": str(library.source_path),
                    "engineering_data_xml": str(ed.engineering_data_xml_path()),
                    "materials": [
                        {
                            "grade": entry.grade,
                            "aliases": list(entry.aliases),
                            "properties": entry.properties.model_dump(exclude_none=True),
                            "source": entry.source,
                        }
                        for entry in library.entries
                    ],
                }
            elif args.material_action == "sync":
                path = ed.sync_engineering_data_library(output_path=args.output)
                library = ed.default_material_library()
                payload = {
                    "status": "succeeded",
                    "library": str(library.source_path),
                    "engineering_data_xml": str(path),
                    "material_count": len(library.entries),
                }
            else:  # add
                aliases = [item.strip() for item in args.aliases.split(",") if item.strip()]
                entry = ed.material_library_yaml_entry(
                    grade=args.grade,
                    youngs_modulus_Pa=args.youngs_modulus_Pa,
                    poisson_ratio=args.poisson_ratio,
                    density_kg_m3=args.density_kg_m3,
                    thermal_conductivity_W_mK=args.thermal_conductivity_W_mK,
                    specific_heat_J_kgK=args.specific_heat_J_kgK,
                    yield_strength_Pa=args.yield_strength_Pa,
                    ultimate_strength_Pa=args.ultimate_strength_Pa,
                    aliases=aliases,
                    source=args.source,
                )
                library_before = ed.default_material_library().source_path.read_bytes()
                library_path = ed.append_material_entry_to_library(entry)
                try:
                    path = ed.ensure_engineering_data_synced(force=True)
                except Exception as sync_exc:
                    try:
                        ed._atomic_replace_bytes(library_path, library_before)
                        ed.reset_material_library_cache()
                    except Exception as rollback_exc:
                        raise MaterialLibraryError(
                            "Engineering Data 同步失败，且材质库回滚失败: "
                            f"sync={sync_exc}; rollback={rollback_exc}"
                        ) from sync_exc
                    raise MaterialLibraryError(
                        f"Engineering Data 同步失败，已原子回滚材质库: {sync_exc}"
                    ) from sync_exc
                library = ed.default_material_library()
                payload = {
                    "status": "succeeded",
                    "library": str(library_path),
                    "engineering_data_xml": str(path),
                    "grade": args.grade,
                    "material_count": len(library.entries),
                }
        except (MaterialLibraryError, ValueError, FileNotFoundError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command in ("mesh-structural", "mesh-thermal"):
        from .meshing.cli import dispatch_mesh_command

        return dispatch_mesh_command(args)
    if args.command == "optimize-geometry":
        # Lazy import + isolated subprocess: existing plan/inventory/run-case
        # paths never import OCP and keep their original dependencies/behavior.
        from .geometry_optimization import GeometryOptimizationError, optimize_geometry_file

        try:
            outcome = optimize_geometry_file(
                args.model,
                args.output,
                mode=args.mode,
                config_path=args.config,
                timeout_s=args.timeout_s,
            )
        except (GeometryOptimizationError, ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "start-case":
        from .case_start import start_case, start_case_assembly
        from .engineering_data import ensure_engineering_data_synced
        from .geometry_optimization import GeometryOptimizationError

        try:
            ensure_engineering_data_synced()
            if args.assembly is not None:
                if args.model is not None:
                    raise ValueError("--assembly 与位置参数 <model> 不能同时使用")
                if args.decisions is None:
                    raise ValueError("--assembly 模式必须同时提供 --decisions <gate1_decisions.yaml>")
                if args.decision is not None or args.mode is not None or args.config is not None:
                    raise ValueError(
                        "--assembly 模式不接受 --decision/--mode/--config；逐件决定写在 --decisions YAML"
                    )
                assembly_kwargs: dict[str, object] = {
                    "decisions_path": args.decisions,
                    "study_id": args.study_id,
                    "timeout_s": args.timeout_s,
                }
                if args.study_root is not None:
                    assembly_kwargs["study_root"] = args.study_root
                payload = start_case_assembly(args.assembly, **assembly_kwargs)
            else:
                if args.model is None:
                    raise ValueError("需要位置参数 <model> 或 --assembly <assembly.yaml>")
                if args.decisions is not None:
                    raise ValueError("--decisions 只能与 --assembly 一起使用")
                if args.decision is None:
                    raise ValueError("单模型 start-case 需要 --decision skip|optimize（必须来自用户）")
                start_kwargs = {
                    "decision": args.decision,
                    "study_id": args.study_id,
                    "mode": args.mode,
                    "config_path": args.config,
                    "timeout_s": args.timeout_s,
                }
                if args.study_root is not None:
                    start_kwargs["study_root"] = args.study_root
                payload = start_case(args.model, **start_kwargs)
        except (GeometryOptimizationError, ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (TimeoutError, RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "bolt-candidates":
        from .planning.bolts_resolver import propose_bolt_hole_pairs

        try:
            inventory_path = Path(args.inventory_json).expanduser().resolve()
            inventory_payload = json.loads(inventory_path.read_text(encoding="utf-8"))
            candidates = propose_bolt_hole_pairs(
                inventory_payload,
                reference_body_index=args.reference_body,
                mobile_body_index=args.mobile_body,
                units=args.units,
                axis_angle_tolerance_deg=args.axis_angle_tol_deg,
                axis_distance_tolerance_mm=args.position_tol_mm,
            )
        except (ValueError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(
            json.dumps(
                {
                    "status": "succeeded",
                    "inventory": str(inventory_path),
                    "reference_body_index": args.reference_body,
                    "mobile_body_index": args.mobile_body,
                    "count": len(candidates),
                    "candidates": candidates,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "suggest-selections":
        from .planning.selection_suggester import suggest_selections

        case_path = Path(args.case_yaml).expanduser().resolve()
        try:
            import yaml as _yaml

            try:
                case_payload = _yaml.safe_load(case_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, _yaml.YAMLError) as exc:
                print(
                    json.dumps(
                        {"status": "rejected", "error": f"无法读取工况文件: {exc}"},
                        ensure_ascii=False,
                    )
                )
                return 2
        except ImportError:
            print(
                json.dumps(
                    {"status": "rejected", "error": "缺少 PyYAML，无法读取 case.yaml"},
                    ensure_ascii=False,
                )
            )
            return 2
        if not isinstance(case_payload, dict):
            print(
                json.dumps(
                    {"status": "rejected", "error": "case.yaml 顶层必须是映射对象"},
                    ensure_ascii=False,
                )
            )
            return 2
        inventory_path = args.inventory
        if inventory_path is None:
            inventory_path = _implicit_study_inventory(case_path)
        if inventory_path is None:
            print(
                json.dumps(
                    {
                        "status": "rejected",
                        "error": "找不到盘点文件：请用 --inventory 指定 observed_inventory.json"
                        "（或把工况放在带 study.json 的 study/03_case 下）",
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        try:
            inventory = json.loads(
                Path(inventory_path).expanduser().resolve().read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError) as exc:
            print(
                json.dumps(
                    {"status": "rejected", "error": f"无法读取盘点文件: {exc}"},
                    ensure_ascii=False,
                )
            )
            return 2
        rules = case_payload.get("selection_rules")
        existing = list(rules.keys()) if isinstance(rules, dict) else []
        try:
            suggested = suggest_selections(
                inventory,
                analysis_chain=case_payload.get("analysis_chain"),
                existing_selectors=existing,
            )
        except (ValueError, TypeError, KeyError) as exc:
            print(
                json.dumps(
                    {"status": "rejected", "error": f"生成选面建议失败: {exc}"},
                    ensure_ascii=False,
                )
            )
            return 2
        payload = {
            "status": "ok",
            "case": str(case_path),
            "inventory": str(Path(inventory_path).expanduser().resolve()),
            "analysis_chain": suggested.get("analysis_chain"),
            "degraded": suggested.get("degraded"),
            "degraded_reason": suggested.get("degraded_reason"),
            "groups": suggested.get("groups"),
            "candidates": suggested.get("candidates"),
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "preview-selections":
        from .ansys.selection_preview import run_selection_preview

        case_path = Path(args.case_yaml).expanduser().resolve()
        study_arg = args.study
        if study_arg is None:
            if case_path.parent.name == "03_case" and (case_path.parent.parent / "study.json").is_file():
                study_arg = str(case_path.parent.parent)
        if not study_arg:
            print(
                json.dumps(
                    {
                        "status": "rejected",
                        "error": "需要 --study <study目录>（或把工况放在 <study>/03_case/ 下）",
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        try:
            inventory_path = args.inventory
            if inventory_path is None:
                inventory_path = _implicit_study_inventory(case_path)
            payload = run_selection_preview(
                case_path,
                study_dir=study_arg,
                run_id=str(args.run_id),
                inventory_path=inventory_path,
            )
        except (ValueError, FileNotFoundError, FileExistsError, RuntimeError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "open-selection-review":
        from .ansys.selection_review import open_selection_review

        case_path = Path(args.case_yaml).expanduser().resolve()
        study_arg = args.study
        if study_arg is None:
            if case_path.parent.name == "03_case" and (case_path.parent.parent / "study.json").is_file():
                study_arg = str(case_path.parent.parent)
        if not study_arg:
            print(
                json.dumps(
                    {
                        "status": "rejected",
                        "error": "需要 --study <study目录>（或把工况放在 <study>/03_case/ 下）",
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        try:
            inventory_path = args.inventory
            if inventory_path is None:
                inventory_path = _implicit_study_inventory(case_path)
            payload = open_selection_review(
                case_path,
                study_dir=study_arg,
                review_id=str(args.review_id),
                inventory_path=inventory_path,
                launch_gui=not bool(args.no_launch),
            )
        except (ValueError, FileNotFoundError, FileExistsError, RuntimeError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "clean-selection-review":
        from .ansys.selection_review import clean_selection_review

        case_path = Path(args.case_yaml).expanduser().resolve()
        study_arg = args.study
        if study_arg is None:
            if case_path.parent.name == "03_case" and (case_path.parent.parent / "study.json").is_file():
                study_arg = str(case_path.parent.parent)
        if not study_arg:
            print(
                json.dumps(
                    {
                        "status": "rejected",
                        "error": "需要 --study <study目录>（或把工况放在 <study>/03_case/ 下）",
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        try:
            payload = clean_selection_review(
                study_dir=study_arg,
                review_id=args.review_id,
                review_dir=args.review_dir,
                run_root=args.run_root,
            )
        except (ValueError, FileNotFoundError, FileExistsError, RuntimeError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "sync-selections-from-project":
        from .ansys.selection_review import ReviewStaleError, sync_selections_from_project

        case_path = Path(args.case_yaml).expanduser().resolve()
        study_arg = args.study
        if study_arg is None:
            if case_path.parent.name == "03_case" and (case_path.parent.parent / "study.json").is_file():
                study_arg = str(case_path.parent.parent)
        if not study_arg:
            print(
                json.dumps(
                    {
                        "status": "rejected",
                        "error": "需要 --study <study目录>（或把工况放在 <study>/03_case/ 下）",
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        try:
            inventory_path = args.inventory
            if inventory_path is None:
                inventory_path = _implicit_study_inventory(case_path)
            payload = sync_selections_from_project(
                case_path,
                study_dir=study_arg,
                review_id=args.review_id,
                review_dir=args.review_dir,
                inventory_path=inventory_path,
                run_root=args.run_root,
                force=bool(args.force),
                force_reason=args.force_reason,
            )
        except ReviewStaleError as exc:
            print(
                json.dumps(
                    {
                        "status": "review_stale",
                        "error": str(exc),
                        "stale_reasons": list(getattr(exc, "reasons", []) or []),
                    },
                    ensure_ascii=False,
                )
            )
            return 2
        except (ValueError, FileNotFoundError, FileExistsError, RuntimeError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "study-confirm-case":
        from .study import confirm_case

        try:
            payload = confirm_case(args.study_dir, operator=args.operator)
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "study-status":
        from .study import study_status

        try:
            payload = study_status(args.study_dir)
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "next":
        from .guide import GuideTargetError, build_next_payload

        try:
            payload = build_next_payload(args.target)
        except GuideTargetError as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except Exception as exc:  # noqa: BLE001 - 运行期异常不输出 traceback
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "ai":
        from . import ai_assist

        try:
            if args.ai_action == "status":
                payload = ai_assist.ai_status()
            elif args.ai_action == "models":
                payload = ai_assist.ai_models()
            elif args.ai_action == "ask":
                payload = ai_assist.ai_ask(
                    args.question,
                    study=args.study,
                    case=args.case,
                    run_dir=args.run_dir,
                    context_paths=tuple(args.context or ()),
                )
            else:
                payload = ai_assist.ai_diagnose(
                    study=args.study,
                    case=args.case,
                    run_dir=args.run_dir,
                    context_paths=tuple(args.context or ()),
                )
        except (ValueError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except Exception as exc:  # noqa: BLE001 - 运行期异常不输出 traceback
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "mesh-convergence":
        from .convergence import run_mesh_convergence

        sizes = None
        if args.sizes is not None:
            try:
                sizes = [float(part.strip()) for part in args.sizes.split(",") if part.strip()]
            except ValueError as exc:
                print(
                    json.dumps(
                        {"status": "rejected", "error": f"--sizes 无法解析: {exc}"},
                        ensure_ascii=False,
                    )
                )
                return 2
            if not sizes:
                print(json.dumps({"status": "rejected", "error": "--sizes 为空"}, ensure_ascii=False))
                return 2
        conv_study_dir = (
            Path(args.study).expanduser().resolve() if args.study is not None else None
        )
        conv_run_root = (
            (conv_study_dir / "runs") if conv_study_dir is not None else args.run_root
        )
        try:
            payload = run_mesh_convergence(
                args.case_yaml,
                run_id=args.run_id,
                run_root=conv_run_root,
                inventory_path=args.inventory,
                sizes=sizes,
                levels=args.levels,
                factor=args.factor,
                tolerance=args.tolerance,
                element_size_mm=args.element_size_mm,
                timeout_s=args.timeout_s,
                setup_timeout_s=args.setup_timeout_s,
                decision_mode=getattr(args, "criterion", "legacy"),
                p_theory=getattr(args, "p_theory", None),
                study_dir=conv_study_dir,
                reuse_from=getattr(args, "reuse_from", None),
                allow_reuse=bool(getattr(args, "allow_reuse", False)),
                allow_model_default_material=bool(
                    getattr(args, "allow_model_default_material", False)
                ),
                operator=getattr(args, "operator", None),
                qoi_metrics=(
                    tuple(
                        item.strip()
                        for raw in (getattr(args, "qoi_metric", None) or [])
                        for item in str(raw).split(",")
                        if item.strip()
                    )
                    or None
                ),
            )
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (TimeoutError, RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("status") == "succeeded" else 1
    if args.command == "review-run":
        from .review import write_review_summary

        convergence_result = None
        if args.convergence_result is not None:
            try:
                convergence_result = json.loads(
                    Path(args.convergence_result).expanduser().read_text(encoding="utf-8")
                )
            except (OSError, json.JSONDecodeError) as exc:
                print(
                    json.dumps(
                        {"status": "rejected", "error": f"convergence_result 无法读取: {exc}"},
                        ensure_ascii=False,
                    )
                )
                return 2
            if not isinstance(convergence_result, dict):
                print(
                    json.dumps(
                        {"status": "rejected", "error": "convergence_result 不是 JSON 对象"},
                        ensure_ascii=False,
                    )
                )
                return 2
        try:
            json_path, md_path = write_review_summary(
                args.run_dir, convergence_result=convergence_result
            )
        except (ValueError, FileNotFoundError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        summary = json.loads(json_path.read_text(encoding="utf-8"))
        print(
            json.dumps(
                {
                    "status": "written",
                    "review_summary_json": str(json_path),
                    "review_summary_md": str(md_path),
                    "summary": summary,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "record-adoption":
        from .review import record_adoption

        try:
            payload = record_adoption(
                args.run_dir,
                decision=args.decision,
                reason=args.reason,
                scope=args.scope,
                operator=args.operator,
                run_id=args.run_id,
                linked_convergence=args.linked_convergence,
                reviewer=args.reviewer,
                standalone_confirmed=bool(args.accept_standalone),
                operator_source="cli" if args.operator else None,
            )
        except (ValueError, FileNotFoundError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "doctor":
        from .paths import check_environment, doctor_summary, render_doctor_markdown

        checks = check_environment()
        summary = doctor_summary(checks)
        if args.format == "markdown":
            print(render_doctor_markdown(checks), end="")
        else:
            print(
                json.dumps(
                    {"status": summary["status"], "summary": summary, "checks": checks},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        return 0
    if args.command == "locate-stress-peak":
        from .post.peak import locate_stress_peak

        try:
            payload = locate_stress_peak(
                args.run_dir,
                kind=args.kind,
                top_n=args.top_n,
                set_index=args.set_index,
                face_tol_mm=args.face_tol_mm,
                system=args.system,
                rst=args.rst,
            )
        except (ValueError, FileNotFoundError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "export-viz":
        from .post.rst_reader import RstReadError
        from .post.viz_export import export_run_viz

        try:
            payload = export_run_viz(
                args.run_dir,
                output=args.output,
                set_index=args.set_index,
                top_n=args.top_n,
                rst_path=args.rst,
                system=args.system,
                fields=(
                    [item.strip() for item in args.fields.split(",") if item.strip()]
                    if args.fields
                    else None
                ),
                max_nodes=args.max_nodes,
                max_triangles=args.max_triangles,
            )
        except (
            RstReadError,
            ValueError,
            TypeError,
            IndexError,
            FileNotFoundError,
            OSError,
        ) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    try:
        if args.command == "chains":
            from .planning.chain_catalog import (
                classify_result_chain_kinds,
                classify_shared_model_kinds,
                list_chains,
                shared_model_spec,
            )

            if args.check is not None and args.check_shared is not None:
                print(
                    json.dumps(
                        {
                            "status": "rejected",
                            "error": "--check 与 --check-shared 只能二选一",
                        },
                        ensure_ascii=False,
                    )
                )
                return 2
            if args.check is not None or args.check_shared is not None:
                kinds = [
                    item.strip()
                    for item in (args.check or args.check_shared or "").split(",")
                    if item.strip()
                ]
                if args.check_shared is not None:
                    payload = classify_shared_model_kinds(kinds)
                else:
                    payload = classify_result_chain_kinds(kinds)
                print(json.dumps(payload, ensure_ascii=False, indent=2))
                feasibility = payload.get("feasibility")
                if feasibility in ("infeasible", "feasible_not_implemented"):
                    return 2
                return 0
            payload = {
                "status": "ok",
                "chains": list_chains(include_planned=not args.supported_only),
                "shared_model": shared_model_spec(),
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.command == "inventory":
            output = run_inventory_for_case(
                args.case_yaml,
                run_id=args.run_id,
                output_path=args.output,
                run_root=args.run_root,
            )
            print(json.dumps({"status": "succeeded", "inventory": str(output)}, ensure_ascii=False))
            return 0
        if args.command == "plan":
            plan_inventory: str | Path | None = args.inventory
            if plan_inventory is None:
                if args.study is not None:
                    plan_inventory = _study_inventory_path(
                        Path(args.study).expanduser().resolve()
                    )
                else:
                    plan_inventory = _implicit_study_inventory(args.case_yaml)
            payload = preview_case(
                args.case_yaml,
                inventory_path=(
                    str(plan_inventory) if plan_inventory is not None else None
                ),
                allow_unverified_inventory=args.allow_unverified_inventory,
                allow_model_default_material=args.allow_model_default_material,
                element_size_mm=args.element_size_mm,
                study_dir=args.study,
            )
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            next_action = payload.get("next_action")
            if next_action == "fix_input":
                return 2
            if next_action == "confirm_required":
                return 3
            return 0
        study_dir = None
        if args.study is not None:
            from . import study as study_module

            study_dir = Path(args.study).expanduser().resolve()
            study_module.load_study(study_dir)
        run_root = (study_dir / "runs") if study_dir is not None else args.run_root
        run_inventory: str | Path | None = args.inventory
        if run_inventory is None:
            if study_dir is not None:
                run_inventory = _study_inventory_path(study_dir)
            else:
                run_inventory = _implicit_study_inventory(args.case_yaml)
        try:
            outcome = run_case(
                args.case_yaml,
                run_id=args.run_id,
                inventory_path=run_inventory,
                run_root=run_root,
                element_size_mm=args.element_size_mm,
                allow_model_default_material=args.allow_model_default_material,
                allow_unverified_inventory=args.allow_unverified_inventory,
                timeout_s=args.timeout_s,
                setup_timeout_s=args.setup_timeout_s,
                readback_rel_tol=args.readback_rel_tol,
                allow_readback_mismatch=args.allow_readback_mismatch,
                study_dir=study_dir,
            )
        except (ValueError, FileNotFoundError, FileExistsError):
            raise
        except Exception as exc:
            payload: dict[str, object] = {
                "status": "failed",
                "command": args.command,
                "error": str(exc),
            }
            if study_dir is not None:
                payload["study_record"] = _register_failed_study_run(
                    study_dir,
                    case_yaml=args.case_yaml,
                    run_id=args.run_id,
                    run_root=run_root,
                    error=str(exc),
                )
            print(json.dumps(payload, ensure_ascii=False))
            return 1
        if study_dir is not None:
            route_name = getattr(outcome, "analysis", None)
            if route_name:
                try:
                    from .capability import write_capability_snapshot

                    write_capability_snapshot(study_dir, route=route_name)
                except Exception as exc:
                    warning = (
                        f"study_capability_snapshot_error: {type(exc).__name__}: {exc}"
                    )
                    try:
                        if hasattr(outcome, "warnings"):
                            outcome = replace(
                                outcome,
                                warnings=tuple(outcome.warnings) + (warning,),
                            )
                        else:
                            setattr(outcome, "warnings", (warning,))
                    except Exception:
                        pass
            from . import study as study_module

            try:
                study_module.record_run(
                    study_dir,
                    run_id=args.run_id,
                    kind="run-case",
                    run_dir=outcome.run_dir,
                    status=outcome.status,
                    case_sha256=(getattr(outcome, "input_hashes", None) or {}).get("case_sha256"),
                    model_sha256=(getattr(outcome, "input_hashes", None) or {}).get("model_sha256"),
                    inventory_sha256=(getattr(outcome, "input_hashes", None) or {}).get("inventory_sha256"),
                    metrics=outcome.metrics if outcome.status == "succeeded" else {},
                    error=outcome.error,
                    mesh_decision=getattr(outcome, "mesh_decision", None) or "default",
                )
            except Exception as exc:  # 运行已完成；登记失败只警告，不改动 outcome 判定
                warning = f"study_record_error: {type(exc).__name__}: {exc}"
                if hasattr(outcome, "warnings"):
                    outcome = replace(
                        outcome,
                        warnings=tuple(outcome.warnings) + (warning,),
                    )
                else:
                    try:
                        setattr(outcome, "warnings", (warning,))
                    except Exception:
                        pass
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0 if outcome.status == "succeeded" else 1
    except (UnsupportedPipelineCase, ValueError, FileNotFoundError, FileExistsError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2
    except (TimeoutError, RuntimeError, OSError) as exc:
        # SolverBusyError, lease timeouts and solver-side RuntimeErrors must not
        # escape as a traceback; callers need a structured failure and non-zero
        # exit status.
        print(
            json.dumps(
                {"status": "failed", "command": args.command, "error": str(exc)},
                ensure_ascii=False,
            )
        )
        return 1


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：保留原 stdout 输出，并在指定 ``--json-out`` 时原子写盘。"""
    argv_list = list(sys.argv[1:] if argv is None else argv)
    json_out = _extract_json_out(argv_list)
    if json_out is None:
        return _main_impl(argv_list)
    buffer = io.StringIO()
    exit_code: int | None = None
    try:
        with contextlib.redirect_stdout(buffer):
            code = _main_impl(argv_list)
    except SystemExit as exc:
        # argparse --help / 参数错误会在重定向内抛 SystemExit，需先取出捕获文本写回 stdout，
        # 否则终端看不到任何输出。
        raw_code = exc.code
        exit_code = raw_code if isinstance(raw_code, int) else (0 if raw_code is None else 1)
        code = exit_code
    output = buffer.getvalue()
    sys.stdout.write(output)
    sys.stdout.flush()
    if exit_code is not None:
        return exit_code
    try:
        _write_json_out(json_out, output)
    except OSError as exc:
        # stdout 已经完整输出，写盘失败只警告，不改变原有退出码语义。
        print(f"json_out_error: {exc}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
