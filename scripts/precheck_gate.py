#!/usr/bin/env python3
"""Offline precheck gate (E5): unit tests + preflight matrix + entry/manifest checks.

Never launches ANSYS. Exit 0 when all chosen checks pass; 1 otherwise.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

BENCH = REPO_ROOT / "cases" / "_benchmarks"

_PREFLIGHT_EXPECTATIONS: tuple[tuple[str, str], ...] = (
    ("cantilever_static", "run_once"),
    ("bolt_cover_case", "run_once"),
    ("thermal_case", "confirm_required"),
    ("prestressed_rv_case", "run_once"),
    ("rv_case", "run_once"),
    ("shock_srs_case", "run_once"),
    ("coupled_thermal_case", "confirm_required"),
    ("two_bar_multimaterial", "run_once"),
    ("thermal_material_case", "run_once"),
    ("transient_thermal", "run_once"),
    ("transient_thermal_hist", "run_once"),
    ("steady_transient_thermal", "run_once"),
    ("static_transient_direct", "run_once"),
    ("static_modal_harmonic", "run_once"),
    ("static_modal_srs", "run_once"),
    ("static_modal_transient", "run_once"),
    ("shared_static_steady", "run_once"),
    ("shared_steady_transient", "run_once"),
    ("shared_static_modal", "run_once"),
    ("shared_modal_transient", "run_once"),
)

_ENTRY_MODULES = (
    "src/cae_auto/ansys/workbench_batch.py",
    "src/cae_auto/ansys/modal_shock.py",
    "src/cae_auto/ansys/thermal_structural.py",
    "src/cae_auto/ansys/thermal_static_chain.py",
)


def run_preflight_matrix(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Check preview_case four-state matrix on benchmarks + two synthetic edits."""

    from cae_auto.pipeline import preview_case

    bench = repo_root / "cases" / "_benchmarks"
    results: list[dict[str, Any]] = []
    ok = True
    for name, expected in _PREFLIGHT_EXPECTATIONS:
        case_path = bench / name / "case.yaml"
        inventory = bench / name / "observed_inventory.json"
        entry: dict[str, Any] = {
            "name": f"benchmark:{name}",
            "expected": expected,
            "passed": False,
        }
        try:
            payload = preview_case(case_path, inventory_path=inventory)
            actual = payload.get("next_action")
            entry["actual"] = actual
            entry["passed"] = actual == expected
            if not entry["passed"]:
                entry["error"] = f"next_action={actual!r} != {expected!r}"
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
        ok = ok and entry["passed"]
        results.append(entry)

    # Synthetic fix_input: invalid face id on a copied benchmark.
    import yaml

    with tempfile.TemporaryDirectory(prefix="cae_preflight_") as tmp_name:
        tmp = Path(tmp_name)
        fixed_dir = tmp / "cantilever_bad_face"
        shutil.copytree(bench / "cantilever_static", fixed_dir)
        raw = yaml.safe_load((fixed_dir / "case.yaml").read_text(encoding="utf-8"))
        raw["selection_rules"]["face:F_fixed"] = {"mode": "face_ids", "ids": [999999]}
        (fixed_dir / "case.yaml").write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        entry = {"name": "synthetic:invalid_face", "expected": "fix_input", "passed": False}
        try:
            payload = preview_case(
                fixed_dir / "case.yaml",
                inventory_path=fixed_dir / "observed_inventory.json",
            )
            actual = payload.get("next_action")
            entry["actual"] = actual
            entry["passed"] = actual == "fix_input"
            if not entry["passed"]:
                entry["error"] = f"next_action={actual!r} != 'fix_input'"
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
        ok = ok and entry["passed"]
        results.append(entry)

        conv_dir = tmp / "prestressed_convergence"
        shutil.copytree(bench / "prestressed_rv_case", conv_dir)
        raw = yaml.safe_load((conv_dir / "case.yaml").read_text(encoding="utf-8"))
        raw["mesh"] = {"decision": "convergence"}
        (conv_dir / "case.yaml").write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        entry = {"name": "synthetic:convergence_gate", "expected": "run_convergence", "passed": False}
        try:
            payload = preview_case(
                conv_dir / "case.yaml",
                inventory_path=conv_dir / "observed_inventory.json",
            )
            actual = payload.get("next_action")
            entry["actual"] = actual
            entry["passed"] = actual == "run_convergence"
            if not entry["passed"]:
                entry["error"] = f"next_action={actual!r} != 'run_convergence'"
        except Exception as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"
        ok = ok and entry["passed"]
        results.append(entry)

    return {"ok": ok, "checks": results}


def run_entry_file_checks(repo_root: Path = REPO_ROOT) -> dict[str, Any]:
    """Check the four runner entries stage unit_sync.py/setup/readback/journal through helpers."""

    from cae_auto.ansys.run_staging import REQUIRED_DELIVERY_FILES

    checks: list[dict[str, Any]] = []
    required_ok = "unit_sync.py" in REQUIRED_DELIVERY_FILES
    checks.append(
        {
            "name": "required_delivery_files",
            "expected": list(REQUIRED_DELIVERY_FILES),
            "passed": required_ok and "unit_system.txt" in REQUIRED_DELIVERY_FILES,
        }
    )
    for relative in _ENTRY_MODULES:
        path = repo_root / relative
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        passed = (
            path.is_file()
            and "write_runner_scripts" in text
            and "input_prepared" in text
        )
        checks.append(
            {
                "name": f"entry:{path.name}",
                "passed": passed,
                "error": None if passed else "缺少 write_runner_scripts 或 input_prepared 接入",
            }
        )
    ok = all(item.get("passed") for item in checks)
    return {"ok": ok, "checks": checks}


def run_manifest_sha_selfcheck() -> dict[str, Any]:
    """Create a temp manifest, verify hashes, then confirm tampering is detected."""

    from cae_auto.run_manifest import (
        begin_stage,
        capture_solver_environment,
        evidence_ref,
        finish_stage,
        make_input_ref,
        verify_evidence_hashes,
        write_manifest_atomic,
        create_manifest,
    )

    checks: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="cae_manifest_gate_") as tmp_name:
        tmp = Path(tmp_name)
        run_dir = tmp / "run"
        run_dir.mkdir()
        input_file = run_dir / "input_case.yaml"
        input_file.write_text("case_id: gate\n", encoding="utf-8")
        evidence_file = run_dir / "results.json"
        evidence_file.write_text('{"setup_complete": "1"}\n', encoding="utf-8")
        try:
            manifest = create_manifest(
                case_id="gate",
                run_id="gate01",
                operator="precheck",
                inputs=[make_input_ref(run_dir, "case_yaml", input_file)],
                solver_environment=capture_solver_environment(
                    environ={"AWP_ROOT252": str(tmp / "fake_awp")},
                    package_names=("pydantic",),
                    version_lookup=lambda name: "0",
                ),
                stage_names=["solve"],
                source_revision={"git_head": None, "status": "gate_selftest"},
            )
            manifest = begin_stage(manifest, "solve", command=["fake"])
            manifest = finish_stage(
                manifest,
                "solve",
                status="succeeded",
                returncode=0,
                evidence=[evidence_ref(run_dir, "results.json")],
            )
            write_manifest_atomic(run_dir, manifest)
            good_verification = verify_evidence_hashes(manifest, run_dir)
            checks.append(
                {
                    "name": "manifest_verify_ok",
                    "passed": bool(good_verification.ok),
                    "error": None if good_verification.ok else "good manifest failed",
                }
            )
            evidence_file.write_text('{"setup_complete": "0"}\n', encoding="utf-8")
            bad_verification = verify_evidence_hashes(manifest, run_dir)
            checks.append(
                {
                    "name": "manifest_detects_tamper",
                    "passed": not bad_verification.ok,
                    "error": None if not bad_verification.ok else "tamper not detected",
                }
            )
        except Exception as exc:
            checks.append(
                {
                    "name": "manifest_verify_ok",
                    "passed": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
    return {"ok": all(item["passed"] for item in checks), "checks": checks}


def run_unit_tests(repo_root: Path = REPO_ROOT, *, timeout_s: int = 600) -> dict[str, Any]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_ROOT) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/unit", "-q"],
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
        check=False,
    )
    output = proc.stdout + proc.stderr
    match = re.search(
        r"(\d+)\s+passed(?:,\s+(\d+)\s+skipped)?(?:,\s+(\d+)\s+failed)?",
        output,
    )
    passed = int(match.group(1)) if match else None
    skipped = int(match.group(2)) if match and match.group(2) else 0
    failed = int(match.group(3)) if match and match.group(3) else 0
    return {
        "ok": proc.returncode == 0 and failed == 0,
        "returncode": proc.returncode,
        "passed": passed,
        "skipped": skipped,
        "failed": failed,
        "summary_line": output.strip().splitlines()[-1] if output.strip() else "",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(REPO_ROOT))
    parser.add_argument("--skip-tests", action="store_true", help="offline checks only (no pytest run)")
    parser.add_argument("--timeout-s", type=int, default=600)
    args = parser.parse_args(argv)
    repo_root = Path(args.repo).expanduser().resolve()

    payload: dict[str, Any] = {
        "gate": "offline_precheck",
        "ansys_required": False,
        "real_ansys_verified": False,
        "note": "离线门禁不启动 ANSYS；真机未验证（需另运行 release_check.py）",
    }
    if not args.skip_tests:
        payload["unit_tests"] = run_unit_tests(repo_root, timeout_s=args.timeout_s)
    payload["preflight_matrix"] = run_preflight_matrix(repo_root)
    payload["entry_files"] = run_entry_file_checks(repo_root)
    payload["manifest_selfcheck"] = run_manifest_sha_selfcheck()
    ok = all(
        bool(payload[key].get("ok"))
        for key in ("preflight_matrix", "entry_files", "manifest_selfcheck")
    ) and bool(payload.get("unit_tests", {"ok": True}).get("ok"))
    payload["ok"] = ok
    payload["status"] = "passed" if ok else "failed"
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
