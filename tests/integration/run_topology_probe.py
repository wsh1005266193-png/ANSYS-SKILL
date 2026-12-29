"""Leased live verification for the static -> topology_optimization generator.

Runs the generated Mechanical setup/readback scripts through the shared
``run_workbench_mechanical_batch`` (SolverLease) on a controlled cantilever
fixture. No direct RunWB2 launch.

Usage:
    python tests/integration/run_topology_probe.py [run_tag] [--case DIR]

Outputs stay under G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//phase4_topology_probe//<run_tag>\\
and a summary JSON is copied to G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase4_topology_probe//.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys.topology_static import (  # noqa: E402
    render_topology_static_readback,
    render_topology_static_setup,
)
from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning.topology_resolver import build_topology_static_setup_from_case  # noqa: E402

DEFAULT_RUN_ROOT = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/phase4_topology_probe")
DEFAULT_TEST_ROOT = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase4_topology_probe")
DEFAULT_CASE_DIR = DEFAULT_TEST_ROOT / "cantilever_topology_case"
ELEMENT_SIZE_MM = 2.0
RESULT_PREFIX = "topo"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_tag", nargs="?", default="run01")
    parser.add_argument("--case-dir", default=str(DEFAULT_CASE_DIR))
    parser.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    parser.add_argument("--element-size-mm", type=float, default=ELEMENT_SIZE_MM)
    args = parser.parse_args()

    run_tag = args.run_tag
    if not re.fullmatch(r"[A-Za-z0-9_]+", run_tag):
        raise SystemExit(f"run tag must match [A-Za-z0-9_]+: {run_tag!r}")
    case_dir = Path(args.case_dir)
    bundle = load_case_file(case_dir / "case.yaml")
    inventory = _load_json(case_dir / "observed_inventory.json")
    model_path = bundle.model_path
    model_sha = _sha256(model_path)
    if inventory.get("model_sha256") != model_sha:
        raise SystemExit(
            f"inventory model_sha256 mismatch: inventory={inventory.get('model_sha256')!r} "
            f"actual={model_sha!r}"
        )
    resolved = build_topology_static_setup_from_case(
        bundle.case,
        inventory,
        element_size_mm=float(args.element_size_mm),
        result_prefix=RESULT_PREFIX,
    )
    setup = resolved.setup
    setup_script = render_topology_static_setup(setup)
    readback_script = render_topology_static_readback()

    run_dir = Path(args.run_root) / run_tag
    if run_dir.exists():
        raise SystemExit(f"fresh run dir required, exists: {run_dir}")
    resolved_payload = {
        "case_id": bundle.case.case_id,
        "case_path": str(case_dir / "case.yaml"),
        "model_path": str(model_path),
        "model_sha256": model_sha,
        "inventory_sha256": _sha256(case_dir / "observed_inventory.json"),
        "element_size_mm": float(args.element_size_mm),
        "result_prefix": RESULT_PREFIX,
        "setup": {
            "active_body_indices": list(setup.active_body_indices),
            "fixed_face_ids": list(setup.fixed_face_ids),
            "design_body_indices": list(setup.design_body_indices),
            "exclude_face_ids": list(setup.exclude_face_ids),
            "objective": setup.objective,
            "volume_fraction_percent": setup.volume_fraction_percent,
            "mass_fraction_percent": setup.mass_fraction_percent,
            "member_size_min_mm": setup.member_size_min_mm,
            "member_size_max_mm": setup.member_size_max_mm,
            "smoothing": setup.smoothing,
            "export_stl": setup.export_stl,
            "max_iterations": setup.max_iterations,
        },
        "audits": [audit.to_dict() for audit in resolved.audits],
        "assumptions": list(resolved.assumptions),
    }

    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=model_path,
        mech_setup_script=setup_script,
        mech_readback_script=readback_script,
        timeout_s=2400,
        setup_timeout_s=1800,
        finalize_update=True,
    )
    print(result.to_json())
    (run_dir / "resolved_inputs.json").write_text(
        json.dumps(resolved_payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    shutil.copy2(case_dir / "case.yaml", run_dir / "case.yaml")

    summary: dict[str, Any] = {
        "run_dir": str(run_dir),
        "batch": json.loads(result.to_json()),
        "results_exists": (run_dir / "results.json").is_file(),
        "results_after_update_exists": (run_dir / "results_after_update.json").is_file(),
    }
    for name in ("results.json", "results_after_update.json", "mech_status.txt", "mechanical_error.txt", "journal_log.txt"):
        path = run_dir / name
        if path.is_file():
            summary[name] = path.read_text(encoding="utf-8", errors="replace")
    summary_path = DEFAULT_TEST_ROOT / f"run_{run_tag}_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"summary written: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
