"""Real leased benchmark driver for the v1 Transient Structural (MSUP) single block.

Reads the controlled cantilever case in ``G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase1_transient_probe//case``,
verifies the inventory ``model_sha256`` against the model file, resolves the
setup through :mod:`cae_auto.planning.transient_resolver`, renders the ASCII
IronPython setup/readback scripts and runs them through the shared
``run_workbench_mechanical_batch`` (SolverLease-protected RunWB2 launch).
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

from cae_auto.ansys.transient_structural import (  # noqa: E402
    render_transient_structural_readback,
    render_transient_structural_setup,
)
from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning.transient_resolver import (  # noqa: E402
    build_transient_structural_setup_from_case,
)

PROBE_DIR = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/phase1_transient_probe")
RUN_ROOT = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/phase1_transient_probe")
CASE_FILE = PROBE_DIR / "case" / "case.yaml"
INVENTORY_FILE = PROBE_DIR / "case" / "observed_inventory.json"
ELEMENT_SIZE_MM = 2.0


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().lower()


def main() -> int:
    run_id = sys.argv[1] if len(sys.argv) > 1 else "msup01"
    run_dir = RUN_ROOT / run_id
    bundle = load_case_file(CASE_FILE)
    inventory = json.loads(INVENTORY_FILE.read_text(encoding="utf-8"))
    model_sha = _sha256(bundle.model_path)
    if inventory.get("model_sha256") != model_sha:
        raise SystemExit(
            f"inventory model_sha256 mismatch: inventory={inventory.get('model_sha256')!r} "
            f"model={model_sha!r}"
        )

    resolved = build_transient_structural_setup_from_case(
        bundle.case, inventory, element_size_mm=ELEMENT_SIZE_MM
    )
    resolution = resolved.to_dict()
    resolution["case_file"] = str(CASE_FILE)
    resolution["model_file"] = str(bundle.model_path)
    resolution["model_sha256"] = model_sha
    _write_json(PROBE_DIR / "resolution.json", resolution)

    setup_script = render_transient_structural_setup(resolved.setup)
    readback_script = render_transient_structural_readback()
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Transient Structural",
        geometry_file=bundle.model_path,
        mech_setup_script=setup_script,
        mech_readback_script=readback_script,
        timeout_s=1800,
        setup_timeout_s=900,
        finalize_update=True,
    )
    print(result.to_json())

    summary: dict[str, Any] = {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "returncode": result.returncode,
        "timed_out": result.timed_out,
        "duration_s": result.duration_s,
        "done": result.done,
        "failed_marker": result.failed_marker,
    }
    for name in ("results.json", "results_after_update.json"):
        path = run_dir / name
        if path.is_file():
            summary[name] = json.loads(path.read_text(encoding="utf-8"))
    _write_json(PROBE_DIR / f"{run_id}_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))

    after = summary.get("results_after_update.json", {})
    ok = (
        result.returncode == 0
        and result.done
        and not result.failed_marker
        and not result.timed_out
        and after.get("readback_status") == "OK"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
