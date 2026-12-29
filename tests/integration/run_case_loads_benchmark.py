"""Real Workbench/Mechanical benchmark for the contract-driven static-loads resolver (Lane G).

Usage:
    python tests/integration/run_case_loads_benchmark.py <run_tag>

The fixture is ``cases/_benchmarks/cantilever_loads_case``: gravity (-Y) plus two
force objects (+Y 40 N, +Y 60 N on face 362) plus one pressure (20000 Pa on the
+Z top face 361), with a single explicit-property steel-like material. Every
ANSYS launch goes through ``run_workbench_mechanical_batch`` and its shared
``SolverLease``; the fresh run directory is
``G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//cases//lane_g_case_loads_<run_tag>``.
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from cae_auto.ansys import (  # noqa: E402
    expected_gravity_body_force_N,
    expected_support_reaction_N,
    render_mechanical_static_loads_setup,
    run_workbench_mechanical_batch,
    sum_force_vectors_N,
)
from cae_auto.ansys.mechanical_static_loads import gravity_components_for_act  # noqa: E402
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning.static_loads_resolver import build_static_loads_setup_from_case  # noqa: E402

CASE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_loads_case"
G05_SUMMARY = ROOT / "reports" / "G2_static_loads_g05_summary.json"
ELEMENT_SIZE_MM = 2.0
RESULT_PREFIX = "case_loads"


def numeric(text: str) -> float:
    match = re.match(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)", str(text))
    if match is None:
        raise ValueError(f"no numeric prefix in {text!r}")
    return float(match.group(1))


def rel_err(actual: float, expected: float) -> float:
    return abs(actual - expected) / max(abs(expected), 1e-12)


def close(actual: float, expected: float, *, rel: float = 1e-6, abs_tol: float = 1e-12) -> bool:
    return abs(actual - expected) <= max(abs_tol, rel * max(abs(actual), abs(expected)))


def approx_vector(actual: list[float], expected: tuple[float, ...], *, abs_tol: float = 1e-12) -> bool:
    return len(actual) == len(expected) and all(
        abs(float(a) - float(e)) <= abs_tol for a, e in zip(actual, expected)
    )


def derive_pressure_resultant(
    setup, inventory: dict, units: str
) -> tuple[tuple[float, float, float], dict]:
    """Fixture-specific pressure resultant derived from observed geometry.

    The inventory schema (1.0) has no face normals, so a general normal-based
    resultant is not derivable here.  This benchmark only accepts the one
    verified configuration: a single pressure on the unique planar top face at
    the body's maximum Z plane.  For a closed solid that face's outward normal
    is +Z, so positive pressure pushes inward along -Z with magnitude P*A.
    The sign was independently verified live in g04/g05 (20000 Pa on face 361
    produced reaction_z ~ +10 N).
    """
    if len(setup.pressures) != 1 or len(setup.pressures[0].face_ids) != 1:
        raise RuntimeError("fixture expects exactly one pressure on one face")
    pressure = setup.pressures[0]
    face_id = pressure.face_ids[0]
    owner = None
    face = None
    for body in inventory["bodies"]:
        for candidate in body.get("faces", []):
            if candidate["id"] == face_id:
                owner, face = body, candidate
    if owner is None or face is None:
        raise RuntimeError(f"pressure face {face_id} not found in inventory")
    if owner["index"] not in setup.active_body_indices:
        raise RuntimeError("pressure face owner is not an active body")
    z_max = max(float(vertex[2]) for vertex in owner["vertices_raw"])
    top_faces = [
        f for f in owner["faces"] if abs(float(f["centroid_raw"][2]) - z_max) <= 1.0e-6
    ]
    if [f["id"] for f in top_faces] != [face_id]:
        raise RuntimeError(f"face {face_id} is not the unique max-Z face: {[f['id'] for f in top_faces]}")
    top_vertices = [v for v in owner["vertices_raw"] if abs(float(v[2]) - z_max) <= 1.0e-6]
    xs = [float(v[0]) for v in top_vertices]
    ys = [float(v[1]) for v in top_vertices]
    bbox_area = (max(xs) - min(xs)) * (max(ys) - min(ys))
    area_raw = float(face["area_raw"])
    if abs(bbox_area - area_raw) > 1.0e-3 * area_raw:
        raise RuntimeError(
            f"top-face area {area_raw} inconsistent with top-vertex bounding area {bbox_area}"
        )
    if units == "mm":
        area_m2 = area_raw * 1.0e-6
    elif units == "m":
        area_m2 = area_raw
    else:
        raise RuntimeError(f"unsupported model units: {units!r}")
    magnitude_N = pressure.magnitude_Pa * area_m2
    resultant = (0.0, 0.0, -magnitude_N)
    basis = {
        "face_id": face_id,
        "assumption": "unique planar top face (max-Z) of a closed solid; outward normal +Z, pressure pushes -Z",
        "face_area_raw": area_raw,
        "face_area_m2": area_m2,
        "face_centroid_raw": face["centroid_raw"],
        "body_max_vertex_z_raw": z_max,
        "top_face_ids_at_max_z": [f["id"] for f in top_faces],
        "top_vertex_count": len(top_vertices),
        "top_vertex_bbox_area_raw": bbox_area,
        "pressure_magnitude_Pa": pressure.magnitude_Pa,
        "pressure_resultant_N": list(resultant),
        "sign_evidence": "g04/g05 prototype: 20000 Pa on face 361 produced reaction_z ~= +10 N",
    }
    return resultant, basis


def main() -> int:
    tag = sys.argv[1] if len(sys.argv) > 1 else "r01"
    if not re.fullmatch(r"[A-Za-z0-9_]+", tag):
        raise SystemExit(f"run tag must match [A-Za-z0-9_]+: {tag!r}")

    case_dir = CASE_DIR
    inventory = json.loads((case_dir / "observed_inventory.json").read_text(encoding="utf-8"))
    bundle = load_case_file(case_dir / "case.yaml")
    resolved = build_static_loads_setup_from_case(
        bundle.case,
        inventory,
        element_size_mm=ELEMENT_SIZE_MM,
        result_prefix=RESULT_PREFIX,
    )
    setup = resolved.setup
    assert setup.gravity is not None and setup.material is not None

    # ---- Expectations computed from contract/setup/inventory before launch ----
    volume_scale = 1.0e-9 if bundle.case.model.units == "mm" else 1.0
    active_records = [
        body for body in inventory["bodies"] if body["index"] in resolved.active_body_ids
    ]
    total_volume_raw = sum(float(body["volume_raw"]) for body in active_records)
    mass_kg = total_volume_raw * volume_scale * setup.material.density_kg_m3
    gravity_body_force = expected_gravity_body_force_N(mass_kg, setup.gravity)
    force_sum = sum_force_vectors_N(setup.forces)
    pressure_resultant, pressure_basis = derive_pressure_resultant(
        setup, inventory, bundle.case.model.units
    )
    expected_reaction = expected_support_reaction_N(
        force_sum_N=force_sum,
        gravity_body_force_N=gravity_body_force,
        pressure_resultant_N=pressure_resultant,
    )
    expected_reaction_total = math.sqrt(sum(v * v for v in expected_reaction))
    expected_stored_gravity = gravity_components_for_act(setup.gravity)

    resolution_payload = {
        "case_id": bundle.case.case_id,
        "model_path": str(bundle.model_path),
        "inventory_path": str(case_dir / "observed_inventory.json"),
        "resolver": "cae_auto.planning.static_loads_resolver.build_static_loads_setup_from_case",
        "active_body_ids": list(resolved.active_body_ids),
        "audits": [item.to_dict() for item in resolved.audits],
        "setup": {
            "active_body_indices": list(setup.active_body_indices),
            "fixed_face_ids": list(setup.fixed_face_ids),
            "element_size_mm": setup.element_size_mm,
            "result_prefix": setup.result_prefix,
            "material": {
                "label": setup.material.label,
                "youngs_modulus_Pa": setup.material.youngs_modulus_Pa,
                "poisson_ratio": setup.material.poisson_ratio,
                "density_kg_m3": setup.material.density_kg_m3,
            },
            "gravity": {
                "acceleration_m_s2": setup.gravity.acceleration_m_s2,
                "direction_physical": list(setup.gravity.direction),
                "acceleration_vector_m_s2": list(setup.gravity.acceleration_vector_m_s2()),
                "act_stored_components": list(expected_stored_gravity),
            },
            "forces": [
                {"face_ids": list(f.face_ids), "vector_N": list(f.vector_N)} for f in setup.forces
            ],
            "pressures": [
                {"face_ids": list(p.face_ids), "magnitude_Pa": p.magnitude_Pa}
                for p in setup.pressures
            ],
        },
        "expected": {
            "active_body_volume_raw": total_volume_raw,
            "mass_kg_from_inventory_rho_V": mass_kg,
            "gravity_body_force_N": list(gravity_body_force),
            "force_sum_N": list(force_sum),
            "pressure_resultant_N": list(pressure_resultant),
            "pressure_resultant_basis": pressure_basis,
            "support_reaction_N": list(expected_reaction),
            "support_reaction_total_N": expected_reaction_total,
        },
    }
    (ROOT / "reports" / "G2_case_loads_resolution.json").write_text(
        json.dumps(resolution_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    setup_script = render_mechanical_static_loads_setup(setup)
    if "GRAVITY_ACCEL_VECTOR_M_S2 = [0.0, -9.80665, 0.0]" not in setup_script:
        raise RuntimeError("rendered gravity physical vector is not -Y 9.80665")
    run_dir = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases") / f"lane_g_case_loads_{tag}"
    if run_dir.exists():
        raise SystemExit(f"refusing to reuse existing run dir: {run_dir}")
    print(
        f"case_id={bundle.case.case_id} run_dir={run_dir} "
        f"expected_reaction_N={list(expected_reaction)} expected_total_N={expected_reaction_total:.12g}"
    )
    result = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=bundle.model_path,
        mech_setup_script=setup_script,
        mech_readback_script=(case_dir / "mechanical_readback.py").read_text(encoding="ascii"),
        timeout_s=3600,
        setup_timeout_s=300,
        version="252",
        finalize_update=True,
    )
    transport = json.loads(result.to_json())
    (ROOT / "reports" / "G2_case_loads_transport.json").write_text(
        json.dumps(transport, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"rc={result.returncode} timed_out={result.timed_out} done={result.done} "
        f"failed={result.failed_marker} duration_s={result.duration_s}"
    )
    print("round_dir", result.round_dir)
    print("\n".join(result.journal_log.splitlines()[-16:]))
    if not (result.done and result.returncode == 0 and not result.timed_out and not result.failed_marker):
        for name in ("mechanical_error.txt", "mech_status.txt", "FAILED"):
            path = run_dir / name
            if path.exists():
                print(f"--- {name} ---")
                print(path.read_text(encoding="utf-8", errors="replace"))
        return 1

    res = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    after = json.loads((run_dir / "results_after_update.json").read_text(encoding="utf-8"))
    rx, ry, rz, rt = (numeric(res[k]) for k in ("reaction_x", "reaction_y", "reaction_z", "reaction_total"))
    defl = numeric(res["max_total_deformation"])
    stress = numeric(res["max_equivalent_stress"])
    material = res.get("material") or {}
    gravity_record = res.get("gravity") or {}
    mass_text = (res.get("active_body_masses") or [{}])[0].get("mass", "")
    mass_readback = numeric(mass_text)
    force_records = res.get("force_loads") or []
    pressure_records = res.get("pressure_loads") or []

    checks: dict[str, bool] = {}
    checks["resolved_active_body_is_1"] = resolved.active_body_ids == (1,)
    checks["resolved_fixed_face_is_368"] = setup.fixed_face_ids == (368,)
    checks["resolved_two_force_loads_on_face_362"] = (
        len(setup.forces) == 2
        and [f.face_ids for f in setup.forces] == [(362,), (362,)]
        and [tuple(f.vector_N) for f in setup.forces] == [(0.0, 40.0, 0.0), (0.0, 60.0, 0.0)]
    )
    checks["resolved_one_pressure_on_face_361"] = (
        len(setup.pressures) == 1
        and setup.pressures[0].face_ids == (361,)
        and setup.pressures[0].magnitude_Pa == 20000.0
    )
    checks["resolved_gravity_physical_minus_y"] = (
        setup.gravity.direction == (0.0, -1.0, 0.0)
        and approx_vector(list(setup.gravity.acceleration_vector_m_s2()), (0.0, -9.80665, 0.0))
    )
    checks["inventory_volume_is_4225_mm3"] = rel_err(total_volume_raw, 4225.0) < 1.0e-6

    checks["material_override_applied"] = (
        res.get("material_mode") == "modified_single_material_in_place"
    )
    checks["material_label_from_case"] = material.get("requested_label") == "STEEL-LIKE-200GPA"
    checks["material_E_from_case"] = rel_err(material.get("youngs_modulus_Pa", 0.0), 200.0e9) < 1.0e-9
    checks["material_nu_from_case"] = abs(material.get("poisson_ratio", 0.0) - 0.3) < 1.0e-12
    checks["material_rho_from_case"] = rel_err(material.get("density_kg_m3", 0.0), 7850.0) < 1.0e-9
    checks["mass_readback_matches_rho_V_1e-6"] = rel_err(mass_readback, mass_kg) < 1.0e-6

    stored = gravity_record.get("stored_field_outputs") or []
    requested = gravity_record.get("requested_acceleration_vector_m_s2") or []
    visible = gravity_record.get("visible_property_readback") or {}
    checks["gravity_record_is_addearthgravity"] = (
        gravity_record.get("act_constructor") == "AddEarthGravity"
    )
    checks["gravity_requested_vector_physical_minus_y"] = approx_vector(requested, (0.0, -9.80665, 0.0))
    checks["gravity_stored_fields_negated_for_act"] = approx_vector(stored, expected_stored_gravity)
    checks["gravity_direction_enum_negative_y"] = gravity_record.get("Direction") == "NegativeYAxis"
    checks["gravity_visible_y_readback_negative"] = "-9.80665" in str(visible.get("YComponent", ""))

    checks["two_force_objects_recorded"] = (
        res.get("force_load_count") == 2 and len(force_records) == 2
    )
    checks["force_vectors_match_case"] = [f.get("requested_vector_N") for f in force_records] == [
        [0.0, 40.0, 0.0],
        [0.0, 60.0, 0.0],
    ]
    checks["force_face_ids_match_case"] = [f.get("face_ids") for f in force_records] == [[362], [362]]
    checks["force_y_field_readbacks"] = (
        "40 [N]" in str((force_records[0].get("field_output_readback") or {}).get("YComponent"))
        and "60 [N]" in str((force_records[1].get("field_output_readback") or {}).get("YComponent"))
    )

    checks["one_pressure_object_recorded"] = (
        res.get("pressure_load_count") == 1 and len(pressure_records) == 1
    )
    checks["pressure_face_ids_match_case"] = (
        len(pressure_records) == 1 and pressure_records[0].get("face_ids") == [361]
    )
    checks["pressure_magnitude_matches_20000Pa"] = (
        len(pressure_records) == 1
        and pressure_records[0].get("requested_magnitude_Pa") == 20000.0
    )
    checks["pressure_field_readback_20000Pa"] = (
        len(pressure_records) == 1
        and "20000 [Pa]"
        in str((pressure_records[0].get("field_output_readback") or {}).get("Magnitude"))
    )

    checks["reaction_components_finite"] = all(math.isfinite(v) for v in (rx, ry, rz, rt))
    checks["reaction_y_matches_expected_1e-5"] = rel_err(ry, expected_reaction[1]) < 1.0e-5
    checks["reaction_z_matches_expected_1e-5"] = rel_err(rz, expected_reaction[2]) < 1.0e-5
    checks["reaction_x_within_1e-4_N_of_zero"] = abs(rx - expected_reaction[0]) < 1.0e-4
    checks["reaction_total_matches_expected_norm_1e-5"] = (
        rel_err(rt, expected_reaction_total) < 1.0e-5
    )
    checks["reaction_vector_matches_expected_1e-5"] = all(
        abs(a - e) < 1.0e-5 * max(expected_reaction_total, 1.0)
        for a, e in zip((rx, ry, rz), expected_reaction)
    )

    checks["finite_results"] = all(
        math.isfinite(v) for v in (defl, stress, rx, ry, rz, rt)
    )
    checks["nonzero_deformation"] = defl > 0.0
    checks["nonzero_stress"] = stress > 0.0
    checks["reopen_readback_has_deformation"] = "value_TotalDeformation" in after
    checks["reopen_readback_has_stress"] = "value_EquivalentStress" in after
    load_children = (
        "child_EarthGravity",
        "child_Force",
        "child_Force_2",
        "child_Pressure",
        "child_FixedSupport",
        "child_Solution",
    )
    checks["reopen_readback_has_all_load_children"] = all(key in after for key in load_children)
    readback_reaction = []
    for key in ("reaction_x", "reaction_y", "reaction_z"):
        try:
            readback_reaction.append(numeric(after.get(key, "nan")))
        except ValueError:
            readback_reaction.append(float("nan"))
    checks["reopen_reaction_matches_solve_readback_1e-6"] = all(
        close(a, e, rel=1.0e-6, abs_tol=1.0e-9)
        for a, e in zip(readback_reaction, (rx, ry, rz))
    )

    reference = None
    if G05_SUMMARY.is_file():
        g05 = json.loads(G05_SUMMARY.read_text(encoding="utf-8"))
        g05_observed = g05.get("observed", {})
        g05_defl = float(g05_observed["max_total_deformation_m"])
        g05_stress = float(g05_observed["max_equivalent_stress_Pa"])
        reference = {
            "source": str(G05_SUMMARY),
            "g05_run_dir": g05.get("run_dir"),
            "g05_gravity_direction": [0.0, -1.0, 0.0],
            "g05_force_vectors_N": [[0.0, 40.0, 0.0], [0.0, 60.0, 0.0]],
            "g05_pressure_Pa": 20000.0,
            "g05_max_total_deformation_m": g05_defl,
            "g05_max_equivalent_stress_Pa": g05_stress,
            "deformation_rel_diff": rel_err(defl, g05_defl),
            "stress_rel_diff": rel_err(stress, g05_stress),
            "note": "g05 used model-default Structural Steel; this run uses explicit 200 GPa / 0.3 / 7850 kg/m3 override",
        }
        checks["matches_g05_reference_deformation_1e-4"] = rel_err(defl, g05_defl) < 1.0e-4
        checks["matches_g05_reference_stress_1e-4"] = rel_err(stress, g05_stress) < 1.0e-4

    observed = {
        "reaction_x_N": rx,
        "reaction_y_N": ry,
        "reaction_z_N": rz,
        "reaction_total_N": rt,
        "reaction_relative_error": {
            "x_abs_error_N": abs(rx - expected_reaction[0]),
            "y_rel": rel_err(ry, expected_reaction[1]),
            "z_rel": rel_err(rz, expected_reaction[2]),
            "total_rel": rel_err(rt, expected_reaction_total),
        },
        "max_total_deformation_m": defl,
        "max_equivalent_stress_Pa": stress,
        "mass_readback_kg": mass_readback,
        "material_mode": res.get("material_mode"),
        "material": material,
        "gravity": gravity_record,
        "force_load_count": res.get("force_load_count"),
        "pressure_load_count": res.get("pressure_load_count"),
        "force_loads": force_records,
        "pressure_loads": pressure_records,
        "reopen_readback_keys": sorted(after.keys()),
        "reopen_reaction_raw": [after.get(k) for k in ("reaction_x", "reaction_y", "reaction_z")],
    }
    summary = {
        "lane": "G",
        "case_id": bundle.case.case_id,
        "run_tag": tag,
        "run_dir": str(run_dir),
        "transport": transport,
        "duration_s": result.duration_s,
        "resolution": resolution_payload,
        "expected": resolution_payload["expected"],
        "observed": observed,
        "reference_g05": reference,
        "checks": checks,
        "all_checks_passed": all(checks.values()),
        "results_raw": res,
    }
    summary_path = ROOT / "reports" / "G2_case_loads_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        "observed_reaction_N="
        + json.dumps({"x": rx, "y": ry, "z": rz, "total": rt}, ensure_ascii=False)
    )
    print(
        "expected_reaction_N="
        + json.dumps({"x": expected_reaction[0], "y": expected_reaction[1], "z": expected_reaction[2], "total": expected_reaction_total})
    )
    print(
        f"deformation_m={defl:.12g} stress_Pa={stress:.12g} mass_kg={mass_readback:.12g}"
    )
    print("checks=" + json.dumps(checks, ensure_ascii=False, indent=2))
    print("all_checks_passed=", summary["all_checks_passed"])
    print("summary_path=", summary_path)
    return 0 if summary["all_checks_passed"] else 4


if __name__ == "__main__":
    raise SystemExit(main())
