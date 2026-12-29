"""Driver for the phase3 fatigue API probe (run with repo .venv python)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(r"G:\GitHub\MAVIS\ANSYS-SKILL")
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402

PROBE_DIR = Path(r"G:\测试文件\phase3_fatigue_probe")
RUN_DIR = Path(r"G:\ansys_work\cae_auto\phase3_fatigue_probe\fatigue_probe01")
GEOMETRY = ROOT / "cases" / "_benchmarks" / "cantilever_loads_case" / "input" / "Cantilever.stp"


def main() -> int:
    setup_script = (PROBE_DIR / "probe01_setup.py").read_text(encoding="utf-8")
    readback_script = (PROBE_DIR / "probe01_readback.py").read_text(encoding="utf-8")
    if not setup_script.isascii() or not readback_script.isascii():
        raise SystemExit("probe scripts must be ASCII")
    result = run_workbench_mechanical_batch(
        RUN_DIR,
        template="Static Structural",
        geometry_file=GEOMETRY,
        mech_setup_script=setup_script,
        mech_readback_script=readback_script,
        timeout_s=600,
        setup_timeout_s=300,
    )
    (PROBE_DIR / "probe01_transport.json").write_text(result.to_json(), encoding="utf-8")
    print(
        "rc=%r timeout=%r done=%r failed=%r duration=%.1fs"
        % (result.returncode, result.timed_out, result.done, result.failed_marker, result.duration_s)
    )
    print(result.journal_log[-2500:])
    return 0 if result.done and result.returncode == 0 and not result.timed_out else 1


if __name__ == "__main__":
    raise SystemExit(main())
