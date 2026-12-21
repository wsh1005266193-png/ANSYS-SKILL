"""Integration harness: real Workbench + Mechanical cantilever static benchmark.

This is intentionally an integration test; it starts the licensed solver.
The expected legacy m0 values are used only as a repeatability reference,
and force equilibrium is checked independently.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402


def numeric(text: str) -> float:
    match = re.match(r"\s*([-+0-9.eE]+)", text)
    if match is None:
        raise ValueError(f"no numeric prefix in {text!r}")
    return float(match.group(1))


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "r01"
    case = ROOT / "cases" / "_benchmarks" / "cantilever_static"
    run_dir = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\cantilever_static") / tag
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=case / "input" / "Cantilever.stp",
        mech_setup_script=(case / "mechanical_setup.py").read_text(encoding="ascii"),
        mech_readback_script=(case / "mechanical_readback.py").read_text(encoding="ascii"),
        timeout_s=420,
        setup_timeout_s=180,
    )
    report = ROOT / "reports" / "G2_static_benchmark_transport.json"
    report.write_text(result.to_json(), encoding="utf-8")
    print(
        f"rc={result.returncode} timed_out={result.timed_out} done={result.done} "
        f"failed_marker={result.failed_marker} duration_s={result.duration_s}"
    )
    print("round_dir", result.round_dir)
    print("journal_tail:")
    print("\n".join(result.journal_log.splitlines()[-14:]))
    if not (result.done and result.returncode == 0 and not result.timed_out):
        return 1

    raw_results = run_dir / "results.json"
    readback = run_dir / "results_after_update.json"
    if not raw_results.is_file():
        print("missing results.json")
        return 2
    res = json.loads(raw_results.read_text(encoding="utf-8"))
    if not readback.is_file():
        print("missing results_after_update.json")
        return 3
    after = json.loads(readback.read_text(encoding="utf-8"))

    defl = numeric(res["max_total_deformation"])
    stress = numeric(res["max_equiv_stress"])
    fy = numeric(res["load_fy"])
    react = numeric(res["reaction_total"])
    print(
        f"max_total_deformation_m={defl:.12g} max_equiv_stress_Pa={stress:.12g} "
        f"load_fy_N={fy:.6g} reaction_total_N={react:.9g}"
    )
    print("readback_keys", len(after), "readback_reaction_y", after.get("reaction_y"))
    checks = {
        "deformation_repeat_legacy_relative_1e-5": abs(defl - 8.9670438139141355e-05)
        / 8.9670438139141355e-05
        < 1e-5,
        "stress_repeat_legacy_relative_1e-5": abs(stress - 89603626.881840527)
        / 89603626.881840527
        < 1e-5,
        "force_balance_relative_1e-6": abs(react - fy) / abs(fy) < 1e-6,
        "reopen_readback_has_deformation": "value_TotalDeformation" in after,
        "reopen_readback_has_stress": "value_EquivalentStress" in after,
    }
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if all(checks.values()) else 4


if __name__ == "__main__":
    raise SystemExit(main())
