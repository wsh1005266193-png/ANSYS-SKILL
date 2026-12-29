"""Run the v252 Transient Structural direct-integration probe through the shared batch runner."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(r"G:\GitHub\MAVIS\ANSYS-SKILL")
sys.path.insert(0, str(REPO / "src"))

from cae_auto.ansys.workbench_batch import run_workbench_mechanical_batch

PROBE_DIR = Path(r"G:\测试文件\phase1_transient_probe")
RUN_ROOT = Path(r"G:\ansys_work\cae_auto\phase1_transient_probe")


def main() -> int:
    run_id = sys.argv[1] if len(sys.argv) > 1 else "directapi01"
    run_dir = RUN_ROOT / run_id
    setup = (PROBE_DIR / "probe_direct_setup.py").read_text(encoding="utf-8")
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Transient Structural",
        geometry_file=PROBE_DIR / "case" / "input" / "Cantilever.stp",
        mech_setup_script=setup,
        mech_readback_script=None,
        timeout_s=900,
        setup_timeout_s=600,
        finalize_update=False,
    )
    print(result.to_json())
    probe_json = run_dir / "results_probe.json"
    if probe_json.is_file():
        print(probe_json.read_text(encoding="utf-8"))
    return 0 if (result.done and result.returncode == 0 and not result.failed_marker) else 1


if __name__ == "__main__":
    raise SystemExit(main())
