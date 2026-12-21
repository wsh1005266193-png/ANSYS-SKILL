"""Integration harness: import geometry in Workbench and inventory bodies/faces."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import mechanical_inventory_script, read_inventory, run_workbench_mechanical_batch


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "inventory01"
    case = ROOT / "cases" / "_benchmarks" / "cantilever_static"
    run_dir = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\cantilever_static") / tag
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=case / "input" / "Cantilever.stp",
        mech_setup_script=mechanical_inventory_script(),
        mech_readback_script=None,
        timeout_s=240,
        setup_timeout_s=180,
        finalize_update=False,
    )
    (ROOT / "reports" / "G2_geometry_inventory_transport.json").write_text(
        result.to_json(), encoding="utf-8"
    )
    print(
        f"rc={result.returncode} timed_out={result.timed_out} done={result.done} "
        f"failed={result.failed_marker} duration_s={result.duration_s}"
    )
    print("\n".join(result.journal_log.splitlines()[-10:]))
    if not (result.done and result.returncode == 0 and not result.timed_out):
        err = run_dir / "inventory_error.txt"
        if err.exists():
            print(err.read_text(encoding="utf-8", errors="replace"))
        return 1
    data = read_inventory(run_dir)
    compact = {
        "body_count": data["body_count"],
        "active_units": data["active_units"],
        "bodies": [
            {
                "index": b["index"],
                "name": b["name"],
                "suppressed": b["suppressed"],
                "vertex_count": b["vertex_count"],
                "volume_raw": b["volume_raw"],
                "mass": b["mass"],
                "face_count": b["face_count"],
                "faces": b["faces"][:5],
            }
            for b in data["bodies"]
        ],
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2)[:4000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
