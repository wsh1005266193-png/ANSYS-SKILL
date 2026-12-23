"""Minimal command line entrypoint for the verified unified pipeline."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .pipeline import (
    DEFAULT_RUN_ROOT,
    UnsupportedPipelineCase,
    preview_case,
    run_case,
    run_inventory_for_case,
)


def _study_inventory_path(study_dir: str | Path) -> Path:
    return Path(study_dir) / "02_inventory" / "observed_inventory.json"


def _implicit_study_inventory(case_yaml: str | Path) -> Path | None:
    case_path = Path(case_yaml).expanduser().resolve()
    if case_path.parent.name != "03_case":
        return None
    study_dir = case_path.parent.parent
    if not (study_dir / "study.json").is_file():
        return None
    inventory_path = _study_inventory_path(study_dir)
    if not inventory_path.is_file():
        return None
    return inventory_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cae-auto")
    sub = parser.add_subparsers(dest="command", required=True)
    p_inv = sub.add_parser("inventory", help="real Workbench geometry inventory for a case")
    p_inv.add_argument("case_yaml")
    p_inv.add_argument("--run-id", required=True)
    p_inv.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_inv.add_argument("--output", default=None)

    p_plan = sub.add_parser("plan", help="offline intake preview (no solver launch)")
    p_plan.add_argument("case_yaml")
    p_plan.add_argument("--inventory", default=None)
    p_plan.add_argument("--study", default=None)
    p_plan.add_argument("--element-size-mm", type=float, default=2.0)
    p_plan.add_argument(
        "--allow-unverified-inventory",
        action="store_true",
        help="accept an inventory without model_sha256 (recorded as unverified)",
    )

    p_run = sub.add_parser("run-case", help="dispatch one supported case and write RunManifest")
    p_run.add_argument("case_yaml")
    p_run.add_argument("--run-id", required=True)
    p_run.add_argument("--inventory", default=None)
    p_run.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_run.add_argument("--element-size-mm", type=float, default=2.0)
    p_run.add_argument("--allow-model-default-material", action="store_true")
    p_run.add_argument(
        "--allow-unverified-inventory",
        action="store_true",
        help="accept an inventory without model_sha256 (recorded as unverified; mismatches still rejected)",
    )
    p_run.add_argument("--timeout-s", type=int, default=1800)
    p_run.add_argument("--setup-timeout-s", type=int, default=600)
    p_run.add_argument(
        "--study",
        default=None,
        help="study directory: place the run under <study>/runs and record it in study.json",
    )

    p_geo = sub.add_parser(
        "optimize-geometry",
        help="optional load-aware geometry preprocessing via embedded subskill subskills/sim-geom-opt (no mesh / no solver)",
    )
    p_geo.add_argument("model", help="input STEP/STP path")
    p_geo.add_argument("--output", required=True, help="optimized STEP/STP path (must differ from input)")
    p_geo.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_geo.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config")
    p_geo.add_argument("--timeout-s", type=int, default=300)

    p_start = sub.add_parser(
        "start-case",
        help="gate 1 (model level): execute user's geometry decision and create a study (final model + inventory + skeleton case)",
    )
    p_start.add_argument(
        "model",
        nargs="?",
        default=None,
        help="single input model (STEP/STP) path; omit when using --assembly",
    )
    p_start.add_argument(
        "--assembly",
        default=None,
        help="assembly manifest YAML (multi-part gate 1: per-part optimize then compound)",
    )
    p_start.add_argument(
        "--decisions",
        default=None,
        help="gate 1 per-part decisions YAML (required with --assembly)",
    )
    p_start.add_argument("--study-id", required=True)
    p_start.add_argument(
        "--decision",
        default=None,
        choices=("skip", "optimize"),
        help="single-model gate 1 decision (required without --assembly; must come from the user)",
    )
    p_start.add_argument("--mode", default=None, choices=("structural", "thermal-steady", "thermal-transient", "icepak"))
    p_start.add_argument("--config", default=None, help="SIM-GEOM-OPT YAML config (fine-grained choice C)")
    p_start.add_argument("--study-root", default=None, help="default: study.DEFAULT_STUDY_ROOT")
    p_start.add_argument("--timeout-s", type=int, default=300)

    p_study = sub.add_parser(
        "study-status",
        help="recompute study artifact hashes and report stale steps",
    )
    p_study.add_argument("study_dir")

    p_cand = sub.add_parser(
        "bolt-candidates",
        help="discover coaxial cylindrical hole pairs in an inventory as suggested bolt candidates (no solver launch)",
    )
    p_cand.add_argument("inventory_json")
    p_cand.add_argument("--reference-body", type=int, required=True)
    p_cand.add_argument("--mobile-body", type=int, required=True)
    p_cand.add_argument("--units", default="mm", choices=("mm", "m"))
    p_cand.add_argument("--axis-angle-tol-deg", type=float, default=3.0)
    p_cand.add_argument("--position-tol-mm", type=float, default=0.5)

    p_conv = sub.add_parser(
        "mesh-convergence",
        help="gate 2 option D: solve the case at 2-5 global mesh sizes and compare metrics",
    )
    p_conv.add_argument("case_yaml")
    p_conv.add_argument("--run-id", required=True)
    p_conv.add_argument("--run-root", default=str(DEFAULT_RUN_ROOT))
    p_conv.add_argument("--inventory", default=None)
    p_conv.add_argument("--sizes", default=None, help="comma-separated mm sizes, coarse -> fine")
    p_conv.add_argument("--levels", type=int, default=3)
    p_conv.add_argument("--factor", type=float, default=1.4)
    p_conv.add_argument("--tolerance", type=float, default=0.05)
    p_conv.add_argument(
        "--criterion",
        choices=("legacy", "gci"),
        default="legacy",
        help="收敛判据：legacy=最细两档最大相对变化（默认）；gci=GCI/Richardson（converged=grade pass）",
    )
    p_conv.add_argument("--p-theory", type=float, default=None, help="GCI 理论阶（两档默认阶；缺省按 element_order 推断）")
    p_conv.add_argument("--element-size-mm", type=float, default=2.0)
    p_conv.add_argument("--timeout-s", type=int, default=1800)
    p_conv.add_argument("--setup-timeout-s", type=int, default=600)

    p_ml = sub.add_parser(
        "material-library",
        help="材质牌号库管理：列出 / 同步 Workbench Engineering Data XML / 新增牌号",
    )
    ml_sub = p_ml.add_subparsers(dest="material_action", required=True)
    ml_sub.add_parser("list", help="列出材质库牌号与 Engineering Data XML 路径")
    p_ml_sync = ml_sub.add_parser("sync", help="从材质库 YAML 重建 Engineering Data XML")
    p_ml_sync.add_argument("--output", default=None, help="可选 XML 输出路径")
    p_ml_add = ml_sub.add_parser(
        "add", help="新增牌号（写入材质库 YAML 并同步 Engineering Data XML）"
    )
    p_ml_add.add_argument("--grade", required=True)
    p_ml_add.add_argument("--e", type=float, required=True, dest="youngs_modulus_Pa")
    p_ml_add.add_argument("--nu", type=float, required=True, dest="poisson_ratio")
    p_ml_add.add_argument("--rho", type=float, required=True, dest="density_kg_m3")
    p_ml_add.add_argument("--k", type=float, default=None, dest="thermal_conductivity_W_mK")
    p_ml_add.add_argument("--cp", type=float, default=None, dest="specific_heat_J_kgK")
    p_ml_add.add_argument("--yield", type=float, default=None, dest="yield_strength_Pa")
    p_ml_add.add_argument("--uts", type=float, default=None, dest="ultimate_strength_Pa")
    p_ml_add.add_argument("--aliases", default="", help="可选，逗号分隔别名")
    p_ml_add.add_argument("--source", default="", help="可选，数据来源说明")

    # Additive mesh-only commands (structural / thermal-solid, separate modules
    # under cae_auto.meshing); existing routes stay unchanged.
    from .meshing.cli import register_mesh_subcommands

    register_mesh_subcommands(sub)
    args = parser.parse_args(argv)
    if args.command == "material-library":
        from . import engineering_data as ed
        from .materials import MaterialLibraryError

        try:
            if args.material_action == "list":
                library = ed.default_material_library()
                payload = {
                    "status": "succeeded",
                    "library": str(library.source_path),
                    "engineering_data_xml": str(ed.engineering_data_xml_path()),
                    "materials": [
                        {
                            "grade": entry.grade,
                            "aliases": list(entry.aliases),
                            "properties": entry.properties.model_dump(exclude_none=True),
                            "source": entry.source,
                        }
                        for entry in library.entries
                    ],
                }
            elif args.material_action == "sync":
                path = ed.sync_engineering_data_library(output_path=args.output)
                library = ed.default_material_library()
                payload = {
                    "status": "succeeded",
                    "library": str(library.source_path),
                    "engineering_data_xml": str(path),
                    "material_count": len(library.entries),
                }
            else:  # add
                aliases = [item.strip() for item in args.aliases.split(",") if item.strip()]
                entry = ed.material_library_yaml_entry(
                    grade=args.grade,
                    youngs_modulus_Pa=args.youngs_modulus_Pa,
                    poisson_ratio=args.poisson_ratio,
                    density_kg_m3=args.density_kg_m3,
                    thermal_conductivity_W_mK=args.thermal_conductivity_W_mK,
                    specific_heat_J_kgK=args.specific_heat_J_kgK,
                    yield_strength_Pa=args.yield_strength_Pa,
                    ultimate_strength_Pa=args.ultimate_strength_Pa,
                    aliases=aliases,
                    source=args.source,
                )
                library_path = ed.append_material_entry_to_library(entry)
                path = ed.ensure_engineering_data_synced(force=True)
                library = ed.default_material_library()
                payload = {
                    "status": "succeeded",
                    "library": str(library_path),
                    "engineering_data_xml": str(path),
                    "grade": args.grade,
                    "material_count": len(library.entries),
                }
        except (MaterialLibraryError, ValueError, FileNotFoundError, OSError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command in ("mesh-structural", "mesh-thermal"):
        from .meshing.cli import dispatch_mesh_command

        return dispatch_mesh_command(args)
    if args.command == "optimize-geometry":
        # Lazy import + isolated subprocess: existing plan/inventory/run-case
        # paths never import OCP and keep their original dependencies/behavior.
        from .geometry_optimization import GeometryOptimizationError, optimize_geometry_file

        try:
            outcome = optimize_geometry_file(
                args.model,
                args.output,
                mode=args.mode,
                config_path=args.config,
                timeout_s=args.timeout_s,
            )
        except (GeometryOptimizationError, ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "start-case":
        from .case_start import start_case, start_case_assembly
        from .engineering_data import ensure_engineering_data_synced
        from .geometry_optimization import GeometryOptimizationError

        try:
            ensure_engineering_data_synced()
            if args.assembly is not None:
                if args.model is not None:
                    raise ValueError("--assembly 与位置参数 <model> 不能同时使用")
                if args.decisions is None:
                    raise ValueError("--assembly 模式必须同时提供 --decisions <gate1_decisions.yaml>")
                if args.decision is not None or args.mode is not None or args.config is not None:
                    raise ValueError(
                        "--assembly 模式不接受 --decision/--mode/--config；逐件决定写在 --decisions YAML"
                    )
                assembly_kwargs: dict[str, object] = {
                    "decisions_path": args.decisions,
                    "study_id": args.study_id,
                    "timeout_s": args.timeout_s,
                }
                if args.study_root is not None:
                    assembly_kwargs["study_root"] = args.study_root
                payload = start_case_assembly(args.assembly, **assembly_kwargs)
            else:
                if args.model is None:
                    raise ValueError("需要位置参数 <model> 或 --assembly <assembly.yaml>")
                if args.decisions is not None:
                    raise ValueError("--decisions 只能与 --assembly 一起使用")
                if args.decision is None:
                    raise ValueError("单模型 start-case 需要 --decision skip|optimize（必须来自用户）")
                start_kwargs = {
                    "decision": args.decision,
                    "study_id": args.study_id,
                    "mode": args.mode,
                    "config_path": args.config,
                    "timeout_s": args.timeout_s,
                }
                if args.study_root is not None:
                    start_kwargs["study_root"] = args.study_root
                payload = start_case(args.model, **start_kwargs)
        except (GeometryOptimizationError, ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (TimeoutError, RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "bolt-candidates":
        from .planning.bolts_resolver import propose_bolt_hole_pairs

        try:
            inventory_path = Path(args.inventory_json).expanduser().resolve()
            inventory_payload = json.loads(inventory_path.read_text(encoding="utf-8"))
            candidates = propose_bolt_hole_pairs(
                inventory_payload,
                reference_body_index=args.reference_body,
                mobile_body_index=args.mobile_body,
                units=args.units,
                axis_angle_tolerance_deg=args.axis_angle_tol_deg,
                axis_distance_tolerance_mm=args.position_tol_mm,
            )
        except (ValueError, FileNotFoundError, OSError, json.JSONDecodeError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        print(
            json.dumps(
                {
                    "status": "succeeded",
                    "inventory": str(inventory_path),
                    "reference_body_index": args.reference_body,
                    "mobile_body_index": args.mobile_body,
                    "count": len(candidates),
                    "candidates": candidates,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "study-status":
        from .study import study_status

        try:
            payload = study_status(args.study_dir)
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    if args.command == "mesh-convergence":
        from .convergence import run_mesh_convergence

        sizes = None
        if args.sizes is not None:
            try:
                sizes = [float(part.strip()) for part in args.sizes.split(",") if part.strip()]
            except ValueError as exc:
                print(
                    json.dumps(
                        {"status": "rejected", "error": f"--sizes 无法解析: {exc}"},
                        ensure_ascii=False,
                    )
                )
                return 2
            if not sizes:
                print(json.dumps({"status": "rejected", "error": "--sizes 为空"}, ensure_ascii=False))
                return 2
        try:
            payload = run_mesh_convergence(
                args.case_yaml,
                run_id=args.run_id,
                run_root=args.run_root,
                inventory_path=args.inventory,
                sizes=sizes,
                levels=args.levels,
                factor=args.factor,
                tolerance=args.tolerance,
                element_size_mm=args.element_size_mm,
                timeout_s=args.timeout_s,
                setup_timeout_s=args.setup_timeout_s,
                decision_mode=getattr(args, "criterion", "legacy"),
                p_theory=getattr(args, "p_theory", None),
            )
        except (ValueError, FileNotFoundError, FileExistsError) as exc:
            print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
            return 2
        except (TimeoutError, RuntimeError, OSError) as exc:
            print(
                json.dumps(
                    {"status": "failed", "command": args.command, "error": str(exc)},
                    ensure_ascii=False,
                )
            )
            return 1
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if payload.get("status") == "succeeded" else 1
    try:
        if args.command == "inventory":
            output = run_inventory_for_case(
                args.case_yaml,
                run_id=args.run_id,
                output_path=args.output,
                run_root=args.run_root,
            )
            print(json.dumps({"status": "succeeded", "inventory": str(output)}, ensure_ascii=False))
            return 0
        if args.command == "plan":
            plan_inventory: str | Path | None = args.inventory
            if plan_inventory is None:
                if args.study is not None:
                    plan_inventory = _study_inventory_path(
                        Path(args.study).expanduser().resolve()
                    )
                else:
                    plan_inventory = _implicit_study_inventory(args.case_yaml)
            payload = preview_case(
                args.case_yaml,
                inventory_path=(
                    str(plan_inventory) if plan_inventory is not None else None
                ),
                allow_unverified_inventory=args.allow_unverified_inventory,
                element_size_mm=args.element_size_mm,
            )
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            if payload.get("mesh_gate", {}).get("pending"):
                return 3
            return 0
        study_dir = None
        if args.study is not None:
            from . import study as study_module

            study_dir = Path(args.study).expanduser().resolve()
            study_module.load_study(study_dir)
        run_root = (study_dir / "runs") if study_dir is not None else args.run_root
        run_inventory: str | Path | None = args.inventory
        if run_inventory is None:
            if study_dir is not None:
                run_inventory = _study_inventory_path(study_dir)
            else:
                run_inventory = _implicit_study_inventory(args.case_yaml)
        outcome = run_case(
            args.case_yaml,
            run_id=args.run_id,
            inventory_path=run_inventory,
            run_root=run_root,
            element_size_mm=args.element_size_mm,
            allow_model_default_material=args.allow_model_default_material,
            allow_unverified_inventory=args.allow_unverified_inventory,
            timeout_s=args.timeout_s,
            setup_timeout_s=args.setup_timeout_s,
        )
        if study_dir is not None:
            from . import study as study_module
            from .contract.loader import load_case_file

            try:
                bundle = load_case_file(args.case_yaml)
                study_module.record_run(
                    study_dir,
                    run_id=args.run_id,
                    kind="run-case",
                    run_dir=outcome.run_dir,
                    status=outcome.status,
                    case_sha256=study_module.sha256_file(bundle.source_path),
                    model_sha256=study_module.sha256_file(bundle.model_path),
                    metrics=outcome.metrics if outcome.status == "succeeded" else {},
                    error=outcome.error,
                )
                mesh_decision = (
                    bundle.case.mesh.decision
                    if bundle.case.mesh is not None
                    else "default"
                )
                study_module.set_mesh_gate(study_dir, mesh_decision)
            except Exception as exc:  # 运行已完成；登记失败只警告，不改动 outcome 判定
                print(
                    json.dumps(
                        {"status": "warning", "study_record_error": f"{type(exc).__name__}: {exc}"},
                        ensure_ascii=False,
                    )
                )
        print(json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2))
        return 0 if outcome.status == "succeeded" else 1
    except (UnsupportedPipelineCase, ValueError, FileNotFoundError, FileExistsError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2
    except (TimeoutError, RuntimeError, OSError) as exc:
        # SolverBusyError, lease timeouts and solver-side RuntimeErrors must not
        # escape as a traceback; callers need a structured failure and non-zero
        # exit status.
        print(
            json.dumps(
                {"status": "failed", "command": args.command, "error": str(exc)},
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
