"""Integration harness: material override sensitivity on the cantilever fixture.

Baseline (r04): model-default Structural Steel (E=200 GPa, nu=0.30, rho=7850).
Override (r05): single active material edited in place to E=70 GPa, nu=0.33,
rho=2700 kg/m3. Load-controlled linear deflection should increase roughly by
200/70, while force equilibrium must remain exact.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.ansys.mechanical_static import (  # noqa: E402
    MechanicalStaticSetup,
    SingleMaterialOverride,
    render_mechanical_static_setup,
)


def numeric(text: str) -> float:
    match = re.match(r"\s*([-+0-9.eE]+)", text)
    if match is None:
        raise ValueError(f"no numeric prefix in {text!r}")
    return float(match.group(1))


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "r05"
    case = ROOT / "cases" / "_benchmarks" / "cantilever_static"
    run_dir = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\cantilever_static") / tag
    setup_script = render_mechanical_static_setup(
        MechanicalStaticSetup(
            active_body_indices=(1,),
            fixed_face_ids=(368,),
            force_face_ids=(362,),
            force_vector_N=(0.0, 100.0, 0.0),
            element_size_mm=2.0,
            result_prefix="generated_static_aluminum_like",
            material=SingleMaterialOverride(
                label="AL-LIKE-E70",
                youngs_modulus_Pa=70.0e9,
                poisson_ratio=0.33,
                density_kg_m3=2700.0,
            ),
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
    (ROOT / "reports" / "G2_material_override_transport.json").write_text(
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

    res = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    after = json.loads((run_dir / "results_after_update.json").read_text(encoding="utf-8"))
    baseline = json.loads(
        Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\cantilever_static\r04\results.json").read_text(
            encoding="utf-8"
        )
    )
    defl = numeric(res["max_total_deformation"])
    stress = numeric(res["max_equivalent_stress"])
    baseline_defl = numeric(baseline["max_total_deformation"])
    react = numeric(res["reaction_total"])
    material = res["material"]
    print(
        f"max_total_deformation_m={defl:.12g} max_equiv_stress_Pa={stress:.12g} "
        f"reaction_total_N={react:.9g} material={material}"
    )
    print("readback_keys", len(after), "readback_reaction_y", after.get("reaction_y"))
    checks = {
        "material_mode_modified_in_place": res.get("material_mode") == "modified_single_material_in_place",
        "material_values_readback": material.get("youngs_modulus_Pa") == 70.0e9
        and abs(material.get("poisson_ratio", 0) - 0.33) < 1e-12
        and material.get("density_kg_m3") == 2700.0,
        "deformation_increased_over_steel": defl > baseline_defl * 2.5,
        "deformation_ratio_near_E_ratio": 2.4 < defl / baseline_defl < 3.2,
        "force_balance_relative_1e-6": abs(react - 100.0) / 100.0 < 1e-6,
        "reopen_readback_has_deformation": "value_TotalDeformation" in after,
        "reopen_readback_has_stress": "value_EquivalentStress" in after,
    }
    print("ratio_vs_steel =", defl / baseline_defl, "E_ratio =", 200.0 / 70.0)
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if all(checks.values()) else 4


if __name__ == "__main__":
    raise SystemExit(main())
