"""Live benchmark: contract-driven Static -> Prestressed Modal -> Random Vibration.

Runs through ``cae_auto.pipeline.run_case`` (shared solver lease + RunManifest).
Usage:
    python tests/integration/run_case_prestressed_rv_benchmark.py [run-id]
The run id must be fresh under G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//cases//prestressed_rv_case.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.pipeline import run_case  # noqa: E402

G_TEST_DIR = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/tests/fixtures/probes/prestressed_rv_case")
CASE_DIR = (
    G_TEST_DIR
    if (G_TEST_DIR / "case.yaml").is_file()
    else ROOT / "cases" / "_benchmarks" / "prestressed_rv_case"
)
RUN_ID = sys.argv[1] if len(sys.argv) > 1 else "fresh01"

outcome = run_case(
    CASE_DIR / "case.yaml",
    run_id=RUN_ID,
    inventory_path=CASE_DIR / "observed_inventory.json",
    timeout_s=1800,
    setup_timeout_s=900,
)
print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
