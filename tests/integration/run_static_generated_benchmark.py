"""Integration harness for the generated Mechanical static setup.

Uses stable body/face IDs measured by the inventory pass:
body 1 = Base|Cantilever, fixed face ID 368 (x=-50), loaded face ID 362
(x=0), +Y force 100 N, 2 mm global element size.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.ansys.mechanical_static import MechanicalStaticSetup, render_mechanical_static_setup  # noqa: E402


def numeric(text: str) -> float:
    match = re.match(r"\s*([-+0-9.eE]+)", text)
    if match is None:
        raise ValueError(f"no numeric prefix in {text!r}")
    return float(match.group(1))


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "r03"
    case = ROOT / "cases" / "_benchmarks" / "cantilever_static"
    run_dir = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\cantilever_static") / tag
    setup_script = render_mechanical_static_setup(
        MechanicalStaticSetup(
            active_body_indices=(1,),
            fixed_face_ids=(368,),
            force_face_ids=(362,),
            force_vector_N=(0.0, 100.0, 0.0),
            element_size_mm=2.0,
            result_prefix="generated_static",
        )
    )
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=case / "input" / "Cantilever.stp",
        mech_setup_script=setup_script,
        mech_readback_script=(case / "mechanical_readback.py").read_text(encoding="ascii"),
        timeout_s=420,
        setup_timeout_s=180,
    )
    (ROOT / "reports" / "G2_generated_static_transport.json").write_text(
        result.to_json(), encoding="utf-8"
    )
    print(
        f"rc={result.returncode} timed_out={result.timed_out} done={result.done} "
        f"failed={result.failed_marker} duration_s={result.duration_s}"
    )
    print("\n".join(result.journal_log.splitlines()[-12:]))
    if not (result.done and result.returncode == 0 and not result.timed_out):
        for error_name in ("mechanical_error.txt", "mech_status.txt"):
            err = run_dir / error_name
            if err.exists():
                print(error_name, err.read_text(encoding="utf-8", errors="replace"))
        return 1

    raw_results = run_dir / "results.json"
    readback = run_dir / "results_after_update.json"
    res = json.loads(raw_results.read_text(encoding="utf-8"))
    if not readback.is_file():
        print("missing results_after_update.json")
        return 3
    after = json.loads(readback.read_text(encoding="utf-8"))
    defl = numeric(res["max_total_deformation"])
    stress = numeric(res["max_equivalent_stress"])
    react = numeric(res["reaction_total"])
    force_y = float(res["force_vector_N"][1])
    print(
        f"max_total_deformation_m={defl:.12g} max_equivalent_stress_Pa={stress:.12g} "
        f"load_fy_N={force_y:.6g} reaction_total_N={react:.9g}"
    )
    print("readback_keys", len(after), "readback_reaction_y", after.get("reaction_y"))
    checks = {
        "result_schema_v1": res.get("schema_version") == "1.0",
        "material_mode_explicit": res.get("material_mode") == "model_default_unmodified",
        "fixed_face_ids_echo": res.get("fixed_face_ids") == [368],
        "force_face_ids_echo": res.get("force_face_ids") == [362],
        "deformation_matches_reference_1e-5": abs(defl - 8.9670438139141355e-05)
        / 8.9670438139141355e-05
        < 1e-5,
        "stress_matches_reference_1e-5": abs(stress - 89603626.881840527)
        / 89603626.881840527
        < 1e-5,
        "force_balance_relative_1e-6": abs(react - force_y) / abs(force_y) < 1e-6,
        "reopen_readback_has_deformation": "value_TotalDeformation" in after,
        "reopen_readback_has_stress": "value_EquivalentStress" in after,
    }
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if all(checks.values()) else 4


if __name__ == "__main__":
    raise SystemExit(main())
