"""End-to-end contract-driven multi-material static benchmark (Lane H).

Flow for a fresh tag (all real ANSYS launches go through
``cae_auto.ansys.run_workbench_mechanical_batch`` -> shared ``SolverLease``):

  inventory <tag>   real Workbench/Mechanical read-only geometry inventory into
                    G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//cases//h_multimaterial_<tag>_inv;
                    copies raw inventory.json to the fixture as
                    observed_inventory.json and saves the transport JSON.
  solve <tag> --inventory-dir DIR
                    loads cases/_benchmarks/two_bar_multimaterial/case.yaml via
                    the contract loader, resolves it with the new
                    multimaterial_resolver against the real inventory, renders
                    the Mechanical setup/readback via materials_import and runs
                    a real solve into h_multimaterial_<tag>_solve, then audits
                    the raw evidence and writes reports/G2_case_multimaterial_result_<tag>.json.
  verify <tag> --inventory-dir DIR --solve-dir DIR
                    offline re-audit of already produced raw evidence (no solver).
  run <tag>         inventory + solve with the same tag (two fresh run dirs).

Exit codes: 0 all checks passed; 1 batch/IO failure; 2 usage/tag error; 4 check failure.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from cae_auto.ansys import run_workbench_mechanical_batch  # noqa: E402
from cae_auto.ansys.inventory import mechanical_inventory_script, read_inventory  # noqa: E402
from cae_auto.ansys.materials_import import (  # noqa: E402
    render_multi_material_readback,
    render_multi_material_static_setup,
)
from cae_auto.contract import load_case_file  # noqa: E402
from cae_auto.planning.multimaterial_resolver import (  # noqa: E402
    build_multimaterial_static_setup_from_case,
)

CASE_DIR = ROOT / "cases" / "_benchmarks" / "two_bar_multimaterial"
CASE_YAML = CASE_DIR / "case.yaml"
GEOMETRY = CASE_DIR / "input" / "two_bar_multimaterial.step"
FIXTURE_INVENTORY = CASE_DIR / "observed_inventory.json"
REPORTS = ROOT / "reports"
REPORT_PREFIX = "G2_case_multimaterial"
RUN_ROOT = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/cases")

ELEMENT_SIZE_MM = 2.5
RESULT_PREFIX = "case_two_bar_multimaterial"
TAG_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,23}$")
_NUMBER_PREFIX = re.compile(r"^\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)")


def _run_dir(kind: str, tag: str) -> Path:
    if not TAG_PATTERN.fullmatch(tag):
        raise SystemExit(f"tag 必须是 1-24 位 ASCII 字母数字/下划线/连字符: {tag!r}")
    return RUN_ROOT / f"h_multimaterial_{tag}_{kind}"


def _numeric(text: Any) -> float:
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        value = float(text)
        if not math.isfinite(value):
            raise ValueError(f"非有限数值: {text!r}")
        return value
    if not isinstance(text, str):
        raise ValueError(f"无法从 {text!r} 解析数值")
    match = _NUMBER_PREFIX.match(text)
    if match is None:
        raise ValueError(f"no numeric prefix in {text!r}")
    value = float(match.group(1))
    if not math.isfinite(value):
        raise ValueError(f"非有限数值: {text!r}")
    return value


def _close(actual: Any, expected: Any, *, rel: float = 1e-9, abs_tol: float = 1e-12) -> bool:
    try:
        a = float(actual)
        e = float(expected)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(a) and math.isfinite(e)):
        return False
    return abs(a - e) <= max(abs_tol, rel * max(abs(a), abs(e)))


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_resolved(inventory_dir: Path):
    bundle = load_case_file(CASE_YAML)
    inventory = read_inventory(inventory_dir)
    resolved = build_multimaterial_static_setup_from_case(
        bundle.case,
        inventory,
        element_size_mm=ELEMENT_SIZE_MM,
        result_prefix=RESULT_PREFIX,
    )
    return bundle, inventory, resolved


def _analytic_series_bar(setup, inventory: dict[str, Any]) -> dict[str, Any]:
    """Build 1D series-bar analytic expectations from the resolved setup + inventory."""
    checks: dict[str, bool] = {}
    material_by_name = {m.name: m for m in setup.materials}
    material_by_body = dict(setup.body_materials)
    active = set(setup.active_body_indices)
    inactive = sorted(b["index"] for b in inventory["bodies"] if b["index"] not in active)

    checks["two_active_bodies"] = len(active) == 2
    checks["two_materials"] = len(setup.materials) == 2
    fx, fy, fz = (float(v) for v in setup.force_vector_N)
    checks["force_is_pure_positive_x"] = fx > 0 and abs(fy) <= 1e-12 * max(abs(fx), 1.0) and abs(fz) <= 1e-12 * max(abs(fx), 1.0)
    checks["single_fixed_face"] = len(setup.fixed_face_ids) == 1
    checks["single_force_face"] = len(setup.force_face_ids) == 1

    body_info: dict[int, dict[str, Any]] = {}
    face_info: dict[int, tuple[int, dict[str, Any]]] = {}
    for body in inventory["bodies"]:
        index = body["index"]
        vertices = body["vertices_raw"]
        xs = [float(v[0]) for v in vertices]
        ys = [float(v[1]) for v in vertices]
        zs = [float(v[2]) for v in vertices]
        xmin, xmax = min(xs), max(xs)
        ymin, ymax = min(ys), max(ys)
        zmin, zmax = min(zs), max(zs)
        length_mm = xmax - xmin
        volume_mm3 = float(body["volume_raw"])
        area_mm2 = volume_mm3 / length_mm if length_mm > 0 else float("nan")
        body_info[index] = {
            "name": body.get("name"),
            "xmin_mm": xmin,
            "xmax_mm": xmax,
            "ymin_mm": ymin,
            "ymax_mm": ymax,
            "zmin_mm": zmin,
            "zmax_mm": zmax,
            "length_mm": length_mm,
            "volume_mm3": volume_mm3,
            "area_mm2_from_volume_over_length": area_mm2,
            "rect_area_mm2": (ymax - ymin) * (zmax - zmin),
        }
        for face in body["faces"]:
            face_info[int(face["id"])] = (index, face)

    ordered_ids = sorted(active, key=lambda i: body_info[i]["xmin_mm"])
    checks["all_active_lengths_positive"] = all(body_info[i]["length_mm"] > 0 for i in ordered_ids)
    checks["contiguous_series_bars"] = all(
        abs(body_info[a]["xmax_mm"] - body_info[b]["xmin_mm"]) <= 1e-6
        for a, b in zip(ordered_ids, ordered_ids[1:])
    )
    areas = [body_info[i]["area_mm2_from_volume_over_length"] for i in ordered_ids]
    checks["uniform_section_area"] = all(_close(a, areas[0], rel=1e-6) for a in areas)
    for i in ordered_ids:
        info = body_info[i]
        checks[f"body_{i}_rect_section_matches_volume_area"] = _close(
            info["area_mm2_from_volume_over_length"], info["rect_area_mm2"], rel=1e-5
        )

    if setup.fixed_face_ids and setup.force_face_ids:
        fixed_body, fixed_face = face_info[int(setup.fixed_face_ids[0])]
        force_body, force_face = face_info[int(setup.force_face_ids[0])]
    else:  # pragma: no cover - guarded by earlier checks
        raise RuntimeError("missing fixed/force face id")
    area_mm2 = float(areas[0])
    checks["fixed_face_is_active_root_min_x"] = (
        fixed_body == ordered_ids[0]
        and abs(float(fixed_face["centroid_raw"][0]) - body_info[fixed_body]["xmin_mm"]) <= 1e-6
        and _close(fixed_face["area_raw"], area_mm2, rel=1e-4)
    )
    checks["force_face_is_active_tip_max_x"] = (
        force_body == ordered_ids[-1]
        and abs(float(force_face["centroid_raw"][0]) - body_info[force_body]["xmax_mm"]) <= 1e-6
        and _close(force_face["area_raw"], area_mm2, rel=1e-4)
    )
    # Benchmark identity: x in [0,40] must be CAE_AL_E70, x in [40,100] CAE_MG_E45.
    root_mat = material_by_body.get(ordered_ids[0])
    tip_mat = material_by_body.get(ordered_ids[-1])
    checks["benchmark_root_bar_is_CAE_AL_E70"] = root_mat == "CAE_AL_E70" and _close(
        material_by_name[root_mat].youngs_modulus_Pa if root_mat in material_by_name else None, 70.0e9, rel=1e-12
    )
    checks["benchmark_tip_bar_is_CAE_MG_E45"] = tip_mat == "CAE_MG_E45" and _close(
        material_by_name[tip_mat].youngs_modulus_Pa if tip_mat in material_by_name else None, 45.0e9, rel=1e-12
    )
    checks["benchmark_extents_0_40_and_40_100_mm"] = (
        len(ordered_ids) == 2
        and abs(body_info[ordered_ids[0]]["xmin_mm"] - 0.0) <= 1e-6
        and abs(body_info[ordered_ids[0]]["xmax_mm"] - 40.0) <= 1e-6
        and abs(body_info[ordered_ids[1]]["xmin_mm"] - 40.0) <= 1e-6
        and abs(body_info[ordered_ids[1]]["xmax_mm"] - 100.0) <= 1e-6
    )
    checks["benchmark_area_100_mm2"] = _close(area_mm2, 100.0, rel=1e-5)

    area_m2 = area_mm2 * 1e-6
    sigma_pa = fx / area_m2
    total_length_m = 0.0
    terms: list[dict[str, Any]] = []
    for index in ordered_ids:
        info = body_info[index]
        name = material_by_body[index]
        youngs = float(material_by_name[name].youngs_modulus_Pa)
        length_m = info["length_mm"] * 1e-3
        total_length_m += length_m
        terms.append(
            {
                "body_index": index,
                "body_name": info["name"],
                "assigned_material": name,
                "E_Pa": youngs,
                "xmin_mm": info["xmin_mm"],
                "xmax_mm": info["xmax_mm"],
                "length_mm": info["length_mm"],
                "length_m": length_m,
                "L_over_E_m_per_Pa": length_m / youngs,
            }
        )
    series_1d_m = sigma_pa * sum(term["L_over_E_m_per_Pa"] for term in terms)
    controls_m = {
        material.name: sigma_pa * total_length_m / float(material.youngs_modulus_Pa) for material in setup.materials
    }
    return {
        "force_vector_N": [fx, fy, fz],
        "axial_force_N": fx,
        "area_mm2": area_mm2,
        "area_m2": area_m2,
        "nominal_axial_stress_Pa": sigma_pa,
        "total_length_m": total_length_m,
        "series_terms": terms,
        "series_1d_elongation_m": series_1d_m,
        "uniform_material_controls_m": controls_m,
        "inactive_body_indices": inactive,
        "geometry_checks": checks,
    }


# ---------------------------------------------------------------------------
# Real runs (inventory / solve)
# ---------------------------------------------------------------------------


def cmd_inventory(tag: str) -> int:
    run_dir = _run_dir("inv", tag)
    if run_dir.exists():
        print(f"[FAIL] inventory run dir already exists (never reuse): {run_dir}")
        return 2
    batch = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=GEOMETRY,
        mech_setup_script=mechanical_inventory_script(),
        timeout_s=2400,
        setup_timeout_s=420,
        finalize_update=False,
    )
    transport_path = REPORTS / f"{REPORT_PREFIX}_inventory_transport_{tag}.json"
    transport_path.write_text(batch.to_json(), encoding="utf-8")
    print(
        f"inventory: rc={batch.returncode} done={batch.done} failed={batch.failed_marker} "
        f"timed_out={batch.timed_out} duration_s={batch.duration_s}"
    )
    print(f"inventory: run_dir={run_dir} transport={transport_path}")
    if not (batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker):
        print("\n".join(batch.journal_log.splitlines()[-15:]))
        for name in ("inventory_error.txt", "mech_status.txt"):
            path = run_dir / name
            if path.exists():
                print(f"--- {name} ---\n{path.read_text(encoding='utf-8', errors='replace')[:3000]}")
        return 1
    inventory = read_inventory(run_dir)
    if inventory.get("body_count") != 2 or len(inventory.get("bodies", [])) != 2:
        print(f"[FAIL] expected 2 bodies, got body_count={inventory.get('body_count')}")
        return 4
    shutil.copyfile(run_dir / "inventory.json", FIXTURE_INVENTORY)
    print(f"inventory copied to fixture: {FIXTURE_INVENTORY}")
    for body in inventory["bodies"]:
        xs = [v[0] for v in body["vertices_raw"]]
        print(
            f"  body {body['index']}: name={body['name']!r} volume_raw={body['volume_raw']} "
            f"x=[{min(xs):.4f},{max(xs):.4f}] faces={body['face_count']}"
        )
        for face in sorted(body["faces"], key=lambda f: -float(f.get("area_raw") or 0.0))[:3]:
            print(
                f"      face {face['id']}: area_raw={face['area_raw']} "
                f"centroid_raw={face['centroid_raw']}"
            )
    return 0


def cmd_solve(tag: str, inventory_dir: Path) -> int:
    run_dir = _run_dir("solve", tag)
    if run_dir.exists():
        print(f"[FAIL] solve run dir already exists (never reuse): {run_dir}")
        return 2
    bundle, inventory, resolved = _load_resolved(inventory_dir)
    analytic = _analytic_series_bar(resolved.setup, inventory)
    failed_pre = sorted(k for k, ok in analytic["geometry_checks"].items() if not ok)
    print(f"case_id={bundle.case.case_id} source={bundle.source_path}")
    print(f"resolved body_materials={resolved.setup.body_materials}")
    print(f"resolved materials={[(m.name, m.youngs_modulus_Pa, m.poisson_ratio, m.density_kg_m3) for m in resolved.setup.materials]}")
    print(f"resolved fixed_face_ids={resolved.setup.fixed_face_ids} force_face_ids={resolved.setup.force_face_ids}")
    if failed_pre:
        print(f"[FAIL] pre-solve geometry/mapping checks failed, not launching ANSYS: {failed_pre}")
        return 4
    setup_script = render_multi_material_static_setup(resolved.setup)
    readback_script = render_multi_material_readback()
    batch = run_workbench_mechanical_batch(
        run_dir,
        template="Static Structural",
        geometry_file=GEOMETRY,
        mech_setup_script=setup_script,
        mech_readback_script=readback_script,
        timeout_s=2400,
        setup_timeout_s=600,
    )
    transport = json.loads(batch.to_json())
    transport_path = REPORTS / f"{REPORT_PREFIX}_transport_{tag}.json"
    _write_json(transport_path, transport)
    print(
        f"solve: rc={batch.returncode} done={batch.done} failed={batch.failed_marker} "
        f"timed_out={batch.timed_out} duration_s={batch.duration_s}"
    )
    print(f"solve: run_dir={run_dir} transport={transport_path}")
    print("\n".join(batch.journal_log.splitlines()[-15:]))
    if not (batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker):
        for name in ("mechanical_error.txt", "mech_status.txt"):
            path = run_dir / name
            if path.exists():
                print(f"--- {name} ---\n{path.read_text(encoding='utf-8', errors='replace')[:4000]}")
        return 1
    return _evaluate_and_write(tag, inventory_dir, run_dir, transport)


# ---------------------------------------------------------------------------
# Evidence audit (offline)
# ---------------------------------------------------------------------------


def _evaluate_and_write(
    tag: str, inventory_dir: Path, solve_dir: Path, transport: dict[str, Any] | None
) -> int:
    bundle, inventory, resolved = _load_resolved(inventory_dir)
    setup = resolved.setup
    analytic = _analytic_series_bar(setup, inventory)
    checks: dict[str, bool] = {}
    for key, ok in analytic["geometry_checks"].items():
        checks[f"geometry_{key}"] = bool(ok)
    checks["resolver_audit_has_body_fixed_force_selectors"] = len(resolved.audits) == len(resolved.setup.materials) + 2
    checks["resolver_names_by_selector_match_library"] = [
        name for _, name in resolved.material_names_by_selector
    ] == [m.name for m in setup.materials]
    checks["resolver_body_materials_match_active_union"] = sorted(i for i, _ in setup.body_materials) == list(
        setup.active_body_indices
    )

    required = ("results.json", "materials_state.json", "results_after_update.json", "mech_setup.py", "materials_library.xml")
    missing = [name for name in required if not (solve_dir / name).is_file()]
    if missing:
        checks["raw_evidence_files_present"] = False
        summary = {
            "schema_version": "1.0",
            "lane": "H",
            "tag": tag,
            "error": f"solve dir missing required evidence files: {missing}",
            "inventory_dir": str(inventory_dir),
            "solve_dir": str(solve_dir),
            "checks": checks,
            "failed_checks": sorted(k for k, ok in checks.items() if not ok),
        }
        _write_json(REPORTS / f"{REPORT_PREFIX}_result_{tag}.json", summary)
        print(f"[FAIL] {summary['error']}")
        return 4

    results = json.loads((solve_dir / "results.json").read_text(encoding="utf-8"))
    state = json.loads((solve_dir / "materials_state.json").read_text(encoding="utf-8"))
    after = json.loads((solve_dir / "results_after_update.json").read_text(encoding="utf-8"))
    staged_setup = (solve_dir / "mech_setup.py").read_text(encoding="ascii")
    xml_text = (solve_dir / "materials_library.xml").read_text(encoding="utf-8")
    status_text = (solve_dir / "mech_status.txt").read_text(encoding="utf-8").strip() if (solve_dir / "mech_status.txt").is_file() else ""
    journal_text = (solve_dir / "journal_log.txt").read_text(encoding="utf-8", errors="replace") if (solve_dir / "journal_log.txt").is_file() else ""

    checks["status_ok"] = status_text == "OK"
    checks["done_marker_present"] = (solve_dir / "DONE").is_file()
    checks["no_failed_marker"] = not (solve_dir / "FAILED").exists()
    checks["no_mechanical_error_file"] = not (solve_dir / "mechanical_error.txt").exists()
    checks["journal_reports_setup_status_ok"] = "Mechanical setup status=OK" in journal_text
    checks["journal_reports_done"] = "----- journal DONE" in journal_text
    expected_body_materials_line = "BODY_MATERIALS = " + json.dumps(
        [[int(index), str(name)] for index, name in setup.body_materials]
    )
    checks["staged_setup_script_contains_resolver_body_materials"] = expected_body_materials_line in staged_setup
    checks["staged_setup_script_contains_resolver_active_bodies"] = (
        "ACTIVE_BODY_INDICES = " + json.dumps(list(setup.active_body_indices))
    ) in staged_setup
    checks["materials_xml_contains_every_derived_name"] = all(f"<Name>{m.name}</Name>" in xml_text for m in setup.materials)

    if transport is not None:
        checks["transport_returncode_0"] = transport.get("returncode") == 0
        checks["transport_done_true"] = transport.get("done") is True
        checks["transport_not_timed_out"] = transport.get("timed_out") is False
        checks["transport_no_failed_marker"] = transport.get("failed_marker") is False

    # --- results.json (setup + solver) ---
    defl = _numeric(results["max_total_deformation"])
    stress = _numeric(results["max_equivalent_stress"])
    react_total = _numeric(results["reaction_total"])
    react_x = _numeric(results["reaction_x"])
    react_y = _numeric(results["reaction_y"])
    react_z = _numeric(results["reaction_z"])
    fx, fy, fz = analytic["force_vector_N"]
    series = float(analytic["series_1d_elongation_m"])
    controls = analytic["uniform_material_controls_m"]
    control_low, control_high = min(controls.values()), max(controls.values())

    checks["results_solver_is_ansys_mechanical"] = results.get("solver") == "ANSYS Mechanical via Workbench"
    checks["results_material_mode_is_matml_import_per_body"] = (
        results.get("material_mode") == "imported_engineering_data_matml_per_body"
    )
    checks["results_all_material_checks_passed"] = results.get("all_material_checks_passed") is True
    checks["results_result_prefix_matches"] = results.get("result_prefix") == RESULT_PREFIX
    checks["results_active_body_indices_match"] = list(results.get("active_body_indices", [])) == list(
        setup.active_body_indices
    )
    checks["results_fixed_face_ids_match"] = list(results.get("fixed_face_ids", [])) == list(setup.fixed_face_ids)
    checks["results_force_face_ids_match"] = list(results.get("force_face_ids", [])) == list(setup.force_face_ids)
    checks["results_force_vector_matches"] = [float(v) for v in results.get("force_vector_N", [])] == [
        float(v) for v in setup.force_vector_N
    ]
    checks["results_element_size_matches"] = _close(results.get("element_size_mm"), setup.element_size_mm, rel=0.0)
    inactive = analytic["inactive_body_indices"]
    checks["results_suppressed_bodies_match"] = sorted(results.get("suppressed_body_indices", [])) == inactive
    checks["results_positive_finite_deformation"] = math.isfinite(defl) and defl > 0
    checks["results_positive_finite_stress"] = math.isfinite(stress) and stress > 0
    checks["deformation_matches_1d_series_within_2pct"] = abs(defl - series) <= 0.02 * series
    checks["deformation_between_uniform_material_controls"] = control_low * 1.05 < defl < control_high * 0.95
    checks["reaction_total_matches_applied_force_rel_1e-6"] = abs(react_total - abs(fx)) <= 1e-6 * abs(fx)
    checks["reaction_x_opposes_applied_force_rel_1e-6"] = react_x * fx < 0 and abs(react_x + fx) <= 1e-6 * abs(fx)
    checks["reaction_transverse_balance_1e-3_N"] = abs(react_y + fy) <= 1e-3 and abs(react_z + fz) <= 1e-3

    imported = {row["name"]: row for row in results.get("imported_materials", [])}
    for material in setup.materials:
        row = imported.get(material.name)
        checks[f"results_imported_{material.name}_present_once"] = row is not None
        if row is not None:
            verified = row.get("verified", {})
            expected = row.get("expected", {})
            checks[f"results_imported_{material.name}_expected_values"] = (
                _close(expected.get("youngs_modulus_Pa"), material.youngs_modulus_Pa, rel=1e-12)
                and _close(expected.get("poisson_ratio"), material.poisson_ratio, rel=1e-12, abs_tol=1e-12)
                and _close(expected.get("density_kg_m3"), material.density_kg_m3, rel=1e-12)
            )
            checks[f"results_imported_{material.name}_readback_values"] = (
                _close(verified.get("youngs_modulus_Pa"), material.youngs_modulus_Pa, rel=1e-9)
                and _close(verified.get("poisson_ratio"), material.poisson_ratio, rel=1e-9, abs_tol=1e-12)
                and _close(verified.get("density_kg_m3"), material.density_kg_m3, rel=1e-9)
                and str(verified.get("assigned_bodies")) == "1"
            )
    result_bodies = {row["index"]: row for row in results.get("body_materials_after_assign", [])}
    checks["results_body_material_assignment_matches_resolver"] = all(
        result_bodies.get(index, {}).get("material") == name
        for index, name in setup.body_materials
    )

    # --- materials_state.json (import & per-body assignment isolation) ---
    state_failed = state.get("failed_checks")
    checks["state_failed_checks_empty"] = state_failed == []
    checks["state_all_checks_true"] = bool(state.get("checks")) and all(state.get("checks", {}).values())
    state_bodies = {row["index"]: row for row in state.get("bodies_after_assign", [])}
    checks["state_body_materials_match_resolver"] = all(
        state_bodies.get(index, {}).get("material") == name and state_bodies[index].get("suppressed") is False
        for index, name in setup.body_materials
    )
    checks["state_suppressed_body_indices_match"] = sorted(state.get("suppressed_body_indices", [])) == inactive
    materials_after_assign = {row["name"]: row for row in state.get("materials_after_assign", [])}
    for material in setup.materials:
        row = materials_after_assign.get(material.name)
        checks[f"state_material_{material.name}_values_stable"] = row is not None and (
            _close(row.get("youngs_modulus_Pa"), material.youngs_modulus_Pa, rel=1e-9)
            and _close(row.get("poisson_ratio"), material.poisson_ratio, rel=1e-9, abs_tol=1e-12)
            and _close(row.get("density_kg_m3"), material.density_kg_m3, rel=1e-9)
            and str(row.get("assigned_bodies")) == "1"
        )
    materials_before = {row["name"]: row for row in state.get("materials_before", [])}
    derived_names = {m.name.casefold() for m in setup.materials}
    checks["no_preexisting_material_collides_with_derived_names"] = all(
        name.casefold() not in derived_names for name in materials_before
    )
    for name, before_row in materials_before.items():
        after_row = materials_after_assign.get(name)
        checks[f"state_preexisting_{name}_unchanged"] = (
            after_row is not None
            and _close(after_row.get("youngs_modulus_Pa"), before_row.get("youngs_modulus_Pa"), rel=1e-12)
            and _close(
                after_row.get("poisson_ratio"), before_row.get("poisson_ratio"), rel=1e-12, abs_tol=1e-12
            )
            and _close(after_row.get("density_kg_m3"), before_row.get("density_kg_m3"), rel=1e-12)
        )
    if "Structural Steel" in materials_before:
        steel = materials_after_assign.get("Structural Steel", {})
        checks["state_default_structural_steel_unassigned_and_unchanged"] = (
            str(steel.get("assigned_bodies")) == "0"
            and _close(steel.get("youngs_modulus_Pa"), 200.0e9, rel=1e-12)
            and _close(steel.get("poisson_ratio"), 0.30, rel=1e-12, abs_tol=1e-12)
            and _close(steel.get("density_kg_m3"), 7850.0, rel=1e-12)
        )

    # --- results_after_update.json (reopened Workbench project readback) ---
    checks["readback_no_error"] = isinstance(after, dict) and "error" not in after
    checks["readback_analysis_count_is_1"] = after.get("analysis_count") == 1
    rb_bodies = {row["index"]: row for row in after.get("bodies", [])}
    checks["readback_body_materials_and_unsuppressed"] = all(
        rb_bodies.get(index, {}).get("material") == name and rb_bodies[index].get("suppressed") is False
        for index, name in setup.body_materials
    )
    rb_materials = {row["name"]: row for row in after.get("materials", [])}
    for material in setup.materials:
        row = rb_materials.get(material.name)
        checks[f"readback_material_{material.name}_persisted"] = row is not None and (
            _close(row.get("youngs_modulus_Pa"), material.youngs_modulus_Pa, rel=1e-9)
            and _close(row.get("poisson_ratio"), material.poisson_ratio, rel=1e-9, abs_tol=1e-12)
            and _close(row.get("density_kg_m3"), material.density_kg_m3, rel=1e-9)
            and str(row.get("assigned_bodies")) == "1"
        )
    if "Structural Steel" in rb_materials:
        steel = rb_materials["Structural Steel"]
        checks["readback_default_steel_unassigned_and_unchanged"] = (
            str(steel.get("assigned_bodies")) == "0"
            and _close(steel.get("youngs_modulus_Pa"), 200.0e9, rel=1e-12)
            and _close(steel.get("poisson_ratio"), 0.30, rel=1e-12, abs_tol=1e-12)
            and _close(steel.get("density_kg_m3"), 7850.0, rel=1e-12)
        )
    rb_results = {rec.get("kind"): rec for rec in after.get("solution_results", [])}
    rb_defl = rb_stress = rb_rx = None
    try:
        rb_defl = _numeric(rb_results["TotalDeformation"]["maximum"])
        rb_stress = _numeric(rb_results["EquivalentStress"]["maximum"])
        rb_rx = _numeric(rb_results["ForceReaction"]["x_axis"])
    except (KeyError, TypeError, ValueError):
        pass
    checks["readback_deformation_present_and_matches_setup_rel_1e-9"] = rb_defl is not None and _close(
        rb_defl, defl, rel=1e-9
    )
    checks["readback_stress_present_and_matches_setup_rel_1e-9"] = rb_stress is not None and _close(
        rb_stress, stress, rel=1e-9
    )
    checks["readback_reaction_x_present_and_matches_setup_rel_1e-9"] = rb_rx is not None and _close(
        rb_rx, react_x, rel=1e-9
    )

    measured = {
        "max_total_deformation_m": defl,
        "max_equivalent_stress_Pa": stress,
        "deformation_min_raw": results.get("deformation_min"),
        "stress_min_raw": results.get("stress_min"),
        "reaction_total_N": react_total,
        "reaction_x_N": react_x,
        "reaction_y_N": react_y,
        "reaction_z_N": react_z,
        "deformation_rel_diff_vs_series_1d": (defl - series) / series,
        "deformation_abs_rel_diff_vs_series_1d": abs(defl - series) / series,
        "ratio_measured_over_uniform_stiff_control": defl / max(controls.values()),
        "ratio_measured_over_uniform_soft_control": defl / min(controls.values()),
        "state_check_count": len(state.get("checks", {})),
        "state_failed_checks": state_failed,
        "results_all_material_checks_passed": results.get("all_material_checks_passed"),
        "results_setup_seconds": results.get("setup_seconds"),
    }
    summary = {
        "schema_version": "1.0",
        "lane": "H",
        "tag": tag,
        "case_id": bundle.case.case_id,
        "case_yaml": str(CASE_YAML),
        "geometry_file": str(GEOMETRY),
        "inventory_dir": str(inventory_dir),
        "solve_dir": str(solve_dir),
        "solver": results.get("solver"),
        "resolver": resolved.to_dict(),
        "analytic": analytic,
        "measured": measured,
        "readback": {
            "bodies": after.get("bodies"),
            "materials": after.get("materials"),
            "solution_results": after.get("solution_results"),
            "analysis_count": after.get("analysis_count"),
        },
        "materials_state": {
            "check_count": len(state.get("checks", {})),
            "failed_checks": state_failed,
            "bodies_after_assign": state.get("bodies_after_assign"),
            "materials_before": [
                {k: v for k, v in row.items() if k != "as_dictionary"} for row in state.get("materials_before", [])
            ],
            "materials_after_assign": [
                {k: v for k, v in row.items() if k != "as_dictionary"}
                for row in state.get("materials_after_assign", [])
            ],
        },
        "imported_materials": results.get("imported_materials"),
        "transport": transport,
        "checks": checks,
        "passed_count": sum(1 for ok in checks.values() if ok),
        "total_checks": len(checks),
        "failed_checks": sorted(key for key, ok in checks.items() if not ok),
    }
    result_path = REPORTS / f"{REPORT_PREFIX}_result_{tag}.json"
    _write_json(result_path, summary)
    print(f"max_total_deformation_m={defl:.12g} series_1d_elongation_m={series:.12g} rel_diff={(defl - series) / series:+.4e}")
    print(
        "uniform_controls_m="
        + ", ".join(f"{name}:{value:.12g}" for name, value in controls.items())
        + f" reaction_total_N={react_total:.9g} reaction_x_N={react_x:.9g}"
    )
    print(f"readback_deformation_m={rb_defl!r} readback_stress_Pa={rb_stress!r} readback_reaction_x_N={rb_rx!r}")
    print(f"checks passed: {summary['passed_count']}/{summary['total_checks']} result={result_path}")
    print(f"failed checks: {summary['failed_checks']}")
    return 0 if not summary["failed_checks"] else 4


def cmd_verify(tag: str, inventory_dir: Path, solve_dir: Path, transport_json: Path | None) -> int:
    transport = None
    candidate = transport_json or (REPORTS / f"{REPORT_PREFIX}_transport_{tag}.json")
    if candidate.is_file():
        transport = json.loads(candidate.read_text(encoding="utf-8"))
    else:
        print(f"[WARN] transport JSON not found, skipping transport checks: {candidate}")
    return _evaluate_and_write(tag, inventory_dir, solve_dir, transport)


def cmd_run(tag: str) -> int:
    rc = cmd_inventory(tag)
    if rc != 0:
        return rc
    return cmd_solve(tag, _run_dir("inv", tag))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_inv = sub.add_parser("inventory", help="real Mechanical inventory into a fresh run dir")
    p_inv.add_argument("tag")
    p_solve = sub.add_parser("solve", help="contract -> resolver -> render -> real solve -> audit")
    p_solve.add_argument("tag")
    p_solve.add_argument("--inventory-dir", required=True, type=Path)
    p_verify = sub.add_parser("verify", help="offline re-audit of raw evidence")
    p_verify.add_argument("tag")
    p_verify.add_argument("--inventory-dir", required=True, type=Path)
    p_verify.add_argument("--solve-dir", required=True, type=Path)
    p_verify.add_argument("--transport-json", type=Path, default=None)
    p_run = sub.add_parser("run", help="inventory + solve with one fresh tag")
    p_run.add_argument("tag")
    args = parser.parse_args(argv)
    if args.command == "inventory":
        return cmd_inventory(args.tag)
    if args.command == "solve":
        return cmd_solve(args.tag, args.inventory_dir)
    if args.command == "verify":
        return cmd_verify(args.tag, args.inventory_dir, args.solve_dir, args.transport_json)
    if args.command == "run":
        return cmd_run(args.tag)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
