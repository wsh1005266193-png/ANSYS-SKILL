#!/usr/bin/env python3
"""Real-machine release gate (E5). Requires local ANSYS/RunWB2; never fakes a pass.

Usage:
  python scripts/release_check.py --workspace G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence//release_<date>
  python scripts/release_check.py --list
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

FLOW_SPECS: dict[str, dict[str, Any]] = {
    "static_cantilever": {
        "kind": "run-case",
        "case": "cases/_benchmarks/cantilever_static/case.yaml",
        "short": "static",
    },
    "static_bolts": {
        "kind": "run-case",
        "case": "cases/_benchmarks/bolt_cover_case/case.yaml",
        "short": "bolts",
    },
    "multimaterial": {
        "kind": "run-case",
        "case": "cases/_benchmarks/two_bar_multimaterial/case.yaml",
        "short": "multi",
    },
    "thermal_material": {
        "kind": "run-case",
        "case": "cases/_benchmarks/thermal_material_case/case.yaml",
        "short": "thermal",
    },
    "thermal_coupled": {
        "kind": "run-case",
        "case": "cases/_benchmarks/coupled_thermal_case/case.yaml",
        "short": "coupled",
        "extra": ["--allow-model-default-material"],
    },
    "prestressed_rv": {
        "kind": "run-case",
        "case": "cases/_benchmarks/prestressed_rv_case/case.yaml",
        "short": "prv",
    },
    "rv": {
        "kind": "run-case",
        "case": "cases/_benchmarks/rv_case/case.yaml",
        "short": "rv",
    },
    "shock_srs": {
        "kind": "run-case",
        "case": "cases/_benchmarks/shock_srs_case/case.yaml",
        "short": "srs",
    },
    "transient_thermal": {
        "kind": "run-case",
        "case": "cases/_benchmarks/transient_thermal/case.yaml",
        "short": "tt",
    },
    "transient_thermal_hist": {
        "kind": "run-case",
        "case": "cases/_benchmarks/transient_thermal_hist/case.yaml",
        "short": "tth",
    },
    "steady_transient_thermal": {
        "kind": "run-case",
        "case": "cases/_benchmarks/steady_transient_thermal/case.yaml",
        "short": "stt",
    },
    "static_transient_structural": {
        "kind": "run-case",
        "case": "cases/_benchmarks/static_transient_direct/case.yaml",
        "short": "std",
    },
    "static_modal_harmonic": {
        "kind": "run-case",
        "case": "cases/_benchmarks/static_modal_harmonic/case.yaml",
        "short": "smh",
    },
    "static_modal_srs": {
        "kind": "run-case",
        "case": "cases/_benchmarks/static_modal_srs/case.yaml",
        "short": "smrs",
    },
    "static_modal_transient": {
        "kind": "run-case",
        "case": "cases/_benchmarks/static_modal_transient/case.yaml",
        "short": "smt",
    },
    "shared_static_steady": {
        "kind": "run-case",
        "case": "cases/_benchmarks/shared_static_steady/case.yaml",
        "short": "shss",
    },
    "shared_steady_transient": {
        "kind": "run-case",
        "case": "cases/_benchmarks/shared_steady_transient/case.yaml",
        "short": "shst",
    },
    "shared_static_modal": {
        "kind": "run-case",
        "case": "cases/_benchmarks/shared_static_modal/case.yaml",
        "short": "shsm",
    },
    "shared_modal_transient": {
        "kind": "run-case",
        "case": "cases/_benchmarks/shared_modal_transient/case.yaml",
        "short": "shmt",
    },
    "mesh_structural": {
        "kind": "mesh-structural",
        # 正例（docs/MESHING.md 的 fastS 三档）；fastQ（structural_cantilever）是
        # 文档明确预期 quality_failed 的负例，不作为发布通过流。
        "spec": "cases/mesh/structural_beam_refined/mesh_spec.yaml",
        "short": "mesh",
        "extra": ["--all-levels"],
    },
}

DEFAULT_FLOWS = tuple(FLOW_SPECS.keys())


def _git_info() -> dict[str, Any]:
    from cae_auto.run_manifest import capture_source_revision

    return capture_source_revision()


def _package_version() -> str:
    import cae_auto

    return str(getattr(cae_auto, "__version__", "unknown"))


def ansys_availability() -> tuple[bool, str]:
    awp = os.environ.get("AWP_ROOT252")
    if not isinstance(awp, str) or not awp.strip():
        return False, "AWP_ROOT252 未设置"
    root = Path(awp.strip())
    if not root.is_dir():
        return False, f"AWP_ROOT252 目录不存在: {root}"
    runwb2 = root / "Framework" / "bin" / "Win64" / "RunWB2.exe"
    if not runwb2.is_file():
        return False, f"RunWB2.exe 不存在: {runwb2}"
    return True, f"AWP_ROOT252={root}; RunWB2={runwb2}"


def build_flow_command(
    flow_name: str,
    *,
    workspace: Path,
    run_id: str,
    repo_root: Path = REPO_ROOT,
) -> list[str]:
    spec = FLOW_SPECS[flow_name]
    runs_root = workspace / "runs"
    mesh_root = workspace / "mesh_runs"
    if spec["kind"] == "run-case":
        return [
            sys.executable,
            "-m",
            "cae_auto.cli",
            "run-case",
            str((repo_root / spec["case"]).resolve()),
            "--run-id",
            run_id,
            "--run-root",
            str(runs_root),
            *spec.get("extra", []),
            "--timeout-s",
            "1800",
            "--setup-timeout-s",
            "600",
        ]
    if spec["kind"] == "mesh-structural":
        return [
            sys.executable,
            "-m",
            "cae_auto.cli",
            "mesh-structural",
            str((repo_root / spec["spec"]).resolve()),
            "--run-id",
            run_id,
            "--run-root",
            str(mesh_root),
            *spec.get("extra", []),
        ]
    raise ValueError(f"未知 flow kind: {spec['kind']!r}")


def _parse_cli_payload(stdout: str) -> dict[str, Any]:
    text = stdout.strip()
    if not text:
        return {}
    try:
        loaded = json.loads(text)
        return loaded if isinstance(loaded, dict) else {}
    except json.JSONDecodeError:
        start = text.rfind("{")
        while start >= 0:
            try:
                loaded = json.loads(text[start:])
            except json.JSONDecodeError:
                start = text.rfind("{", 0, start)
                continue
            return loaded if isinstance(loaded, dict) else {}
    return {}


def _output_path(payload: dict[str, Any]) -> str | None:
    for key in ("run_dir", "output_path", "manifest_path"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    prefix = payload.get("result_prefix")
    if isinstance(prefix, str) and prefix:
        return None
    return None


def run_release_flows(
    *,
    workspace: Path,
    flows: tuple[str, ...] = DEFAULT_FLOWS,
    timeout_s: int = 1900,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    workspace = workspace.expanduser().resolve()
    matrix_dir = workspace / "release_matrix"
    matrix_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc)
    date_text = stamp.strftime("%Y-%m-%d")
    time_tag = stamp.strftime("%H%M%S")
    version = _package_version()
    revision = _git_info()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    rows: list[dict[str, Any]] = []
    for flow in flows:
        spec = FLOW_SPECS[flow]
        run_id = f"rel_{time_tag}_{spec['short']}"
        command = build_flow_command(
            flow, workspace=workspace, run_id=run_id, repo_root=repo_root
        )
        started = time_now()
        try:
            proc = subprocess.run(
                command,
                cwd=str(repo_root),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                check=False,
            )
            payload = _parse_cli_payload(proc.stdout)
            passed = proc.returncode == 0 and payload.get("status") == "succeeded"
            row = {
                "flow": flow,
                "run_id": run_id,
                "status": "passed" if passed else "failed",
                "last_pass_version": version if passed else None,
                "commit": revision.get("git_head"),
                "date": date_text,
                "returncode": proc.returncode,
                "evidence_path": _output_path(payload),
                "error": (
                    None
                    if passed
                    else (
                        payload.get("error")
                        or proc.stderr.strip()[-800:]
                        or proc.stdout.strip()[-800:]
                        or f"rc={proc.returncode}"
                    )
                ),
                "command": command,
                "duration_s": round(time_now() - started, 3),
            }
        except Exception as exc:
            row = {
                "flow": flow,
                "run_id": run_id,
                "status": "failed",
                "last_pass_version": None,
                "commit": revision.get("git_head"),
                "date": date_text,
                "returncode": None,
                "evidence_path": None,
                "error": f"{type(exc).__name__}: {exc}",
                "command": command,
                "duration_s": round(time_now() - started, 3),
            }
        rows.append(row)

    ok = all(row["status"] == "passed" for row in rows)
    payload = {
        "schema_version": "1.0",
        "gate": "release_check",
        "status": "succeeded" if ok else "failed",
        "generated_at": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ansys_required": True,
        "real_ansys_verified": True,
        "source_revision": revision,
        "package_version": version,
        "workspace": str(workspace),
        "rows": rows,
    }
    json_path = matrix_dir / f"verified_matrix_{date_text}_{time_tag}.json"
    md_path = matrix_dir / f"verified_matrix_{date_text}_{time_tag}.md"
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    lines = [
        f"# Verified Matrix — {date_text}",
        "",
        f"- package_version: `{version}`",
        f"- commit: `{revision.get('git_head')}` (dirty={revision.get('git_dirty')})",
        f"- generated_at: `{payload['generated_at']}`",
        f"- workspace: `{workspace}`",
        "",
        "| Flow | Status | Last pass version | Commit | Date | Evidence | Notes |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        notes = str(row.get("error") or "").replace("|", "\\|").replace("\n", " ")
        lines.append(
            "| "
            + " | ".join(
                (
                    f"`{row['flow']}`",
                    row["status"],
                    str(row.get("last_pass_version") or "-"),
                    str(row.get("commit") or "-"),
                    row["date"],
                    str(row.get("evidence_path") or "-"),
                    notes or "-",
                )
            )
            + " |"
        )
    lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    payload["matrix_json"] = str(json_path)
    payload["matrix_md"] = str(md_path)
    # Rewrite JSON with the paths for callers.
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return payload


def time_now() -> float:
    import time

    return time.monotonic()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--flows", default=None, help="comma-separated flow names (default: all)")
    parser.add_argument("--timeout-s", type=int, default=1900)
    parser.add_argument("--list", action="store_true", help="list available flows and exit")
    args = parser.parse_args(argv)

    if args.list:
        print(
            json.dumps(
                {
                    "flows": list(FLOW_SPECS.keys()),
                    "default": list(DEFAULT_FLOWS),
                    "ansys_required": True,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.flows:
        flows = tuple(item.strip() for item in args.flows.split(",") if item.strip())
        if not flows:
            print(json.dumps({"status": "rejected", "error": "--flows 为空"}, ensure_ascii=False))
            return 2
        unknown = [name for name in flows if name not in FLOW_SPECS]
        if unknown:
            print(
                json.dumps(
                    {"status": "rejected", "error": f"未知 flows: {unknown}"},
                    ensure_ascii=False,
                )
            )
            return 2
    else:
        flows = DEFAULT_FLOWS

    available, reason = ansys_availability()
    if not available:
        print(
            json.dumps(
                {
                    "gate": "release_check",
                    "status": "unavailable",
                    "ansys_required": True,
                    "real_ansys_verified": False,
                    "error": f"ANSYS 真机环境不可用，未执行任何流程（不会假装通过）: {reason}",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2

    if args.workspace:
        workspace = Path(args.workspace)
    elif os.name == "nt":
        workspace = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence") / f"release_{datetime.now(timezone.utc):%Y%m%d}"
    else:
        workspace = Path.cwd() / f"release_{datetime.now(timezone.utc):%Y%m%d}"
    payload = run_release_flows(
        workspace=workspace,
        flows=flows,
        timeout_s=args.timeout_s,
    )
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["status"] == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
