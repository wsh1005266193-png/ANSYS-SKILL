"""End-to-end static benchmark driven by case.yaml + observed inventory."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.ansys.mechanical_static import render_mechanical_static_setup  # noqa: E402
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning import build_static_setup_from_case  # noqa: E402


def numeric(text: str) -> float:
    match = re.match(r"\s*([-+0-9.eE]+)", text)
    if match is None:
        raise ValueError(f"no numeric prefix in {text!r}")
    return float(match.group(1))


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "r06"
    case_dir = ROOT / "cases" / "_benchmarks" / "cantilever_static"
    inventory = json.loads((case_dir / "observed_inventory.json").read_text(encoding="utf-8"))
    bundle = load_case_file(case_dir / "case.yaml")
    resolved = build_static_setup_from_case(bundle.case, inventory, element_size_mm=2.0)
    audit_path = ROOT / "reports" / "G2_contract_static_resolution.json"
    audit_path.write_text(
        json.dumps(
            {
                "case_id": bundle.case.case_id,
                "model_path": str(bundle.model_path),
                "active_body_ids": list(resolved.active_body_ids),
                "audits": [item.to_dict() for item in resolved.audits],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    setup_script = render_mechanical_static_setup(resolved.setup)
    run_dir = Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\cases\cantilever_static") / tag
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=bundle.model_path,
        mech_setup_script=setup_script,
        mech_readback_script=(case_dir / "mechanical_readback.py").read_text(encoding="ascii"),
        timeout_s=420,
        setup_timeout_s=180,
    )
    (ROOT / "reports" / "G2_contract_static_transport.json").write_text(
        result.to_json(), encoding="utf-8"
    )
    print(
        f"rc={result.returncode} timed_out={result.timed_out} done={result.done} "
        f"failed={result.failed_marker} duration_s={result.duration_s}"
    )
    print("round_dir", result.round_dir)
    print("\n".join(result.journal_log.splitlines()[-12:]))
    if not (result.done and result.returncode == 0 and not result.timed_out):
        for error_name in ("mechanical_error.txt", "mech_status.txt"):
            err = run_dir / error_name
            if err.exists():
                print(error_name, err.read_text(encoding="utf-8", errors="replace"))
        return 1

    res = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    after = json.loads((run_dir / "results_after_update.json").read_text(encoding="utf-8"))
    reference = json.loads(
        Path(r"G:\AI\01_projects\simulation-automation\ansys_work\cae_auto\benchmarks\cantilever_static\r05\results.json").read_text(
            encoding="utf-8"
        )
    )
    defl = numeric(res["max_total_deformation"])
    stress = numeric(res["max_equivalent_stress"])
    react = numeric(res["reaction_total"])
    ref_defl = numeric(reference["max_total_deformation"])
    material = res["material"]
    print(
        f"max_total_deformation_m={defl:.12g} max_equiv_stress_Pa={stress:.12g} "
        f"reaction_total_N={react:.9g} material={material}"
    )
    print("readback_keys", len(after), "readback_reaction_y", after.get("reaction_y"))
    checks = {
        "resolved_body_is_1": resolved.active_body_ids == (1,),
        "resolved_fixed_face_is_368": resolved.setup.fixed_face_ids == (368,),
        "resolved_load_face_is_362": resolved.setup.force_face_ids == (362,),
        "material_mode_from_case": res.get("material_mode") == "modified_single_material_in_place",
        "material_label_from_case": material.get("requested_label") == "AL-LIKE-E70",
        "material_E_from_case": material.get("youngs_modulus_Pa") == 70.0e9,
        "material_nu_from_case": abs(material.get("poisson_ratio", 0.0) - 0.33) < 1e-12,
        "material_rho_from_case": material.get("density_kg_m3") == 2700.0,
        "deformation_matches_material_run_1e-9": abs(defl - ref_defl) / ref_defl < 1e-9,
        "force_balance_relative_1e-6": abs(react - 100.0) / 100.0 < 1e-6,
        "reopen_readback_has_deformation": "value_TotalDeformation" in after,
        "reopen_readback_has_stress": "value_EquivalentStress" in after,
    }
    print(json.dumps(checks, ensure_ascii=False, indent=2))
    return 0 if all(checks.values()) else 4


if __name__ == "__main__":
    raise SystemExit(main())
