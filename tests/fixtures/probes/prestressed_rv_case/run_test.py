r"""Real test driver: Static -> Prestressed Modal -> Random Vibration.

Input files live next to this script (G:\测试文件\prestressed_rv_case).
ANSYS Workbench requires an ASCII run directory, so solver evidence is written
to G:\ansys_work\cae_auto\cases\prestressed_rv_case\<run-id> and small copies
are archived back into G:\测试文件\结果\<run-id> after the run.

Usage:
    python run_test.py --plan          # offline preview, no ANSYS
    python run_test.py <fresh-run-id>  # fresh ASCII run id, launches ANSYS
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(r"G:\GitHub\MAVIS\ANSYS-SKILL")
sys.path.insert(0, str(REPO / "src"))

from cae_auto.pipeline import preview_case, run_case  # noqa: E402

CASE_DIR = Path(__file__).resolve().parent
CASE = CASE_DIR / "case.yaml"


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "--plan":
        print(json.dumps(preview_case(CASE), ensure_ascii=False, indent=2))
        return 0
    run_id = sys.argv[1] if len(sys.argv) > 1 else "fresh01"
    outcome = run_case(
        CASE,
        run_id=run_id,
        inventory_path=CASE_DIR / "observed_inventory.json",
        timeout_s=1800,
        setup_timeout_s=900,
    )
    print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
    return 0 if outcome.status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
