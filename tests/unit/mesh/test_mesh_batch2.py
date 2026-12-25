from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from cae_auto.contract.models import MeshSpec
from cae_auto.meshing.backends.mechanical_mesh import (
    BodyMethodPlan,
    MechanicalMeshPlan,
    applied_control_checks,
    render_mechanical_mesh_setup,
    render_mechanical_mesh_study_setup,
)
from cae_auto.meshing.common.case_controls import check_case_mesh_controls, parse_length_mm
from cae_auto.meshing.common.defaults import structural_defaults
from cae_auto.meshing.structural.contract import load_structural_spec
from cae_auto.meshing.structural.planner import build_structural_plan


def _inventory() -> dict:
    # one box (thin plate-ish) with a cylinder face for selector/suggestion tests
    return {
        "schema_version": "1.0",
        "bodies": [
            {
                "index": 0,
                "name": "plate",
                "vertices_raw": [[0, 0, 0], [100, 100, 2]],
                "volume_raw": 20000.0,
                "faces": [
                    {"id": 1, "area_raw": 20000.0, "centroid_raw": [50, 50, 2], "surface_type": "Plane"},
                    {"id": 2, "area_raw": 628.3, "centroid_raw": [10, 50, 1], "surface_type": "Cylinder", "radius_raw": 2.0},
                ],
            }
        ],
    }


def _write_spec(tmp_path: Path, extra: dict | None = None) -> Path:
    model = tmp_path / "model.step"
    model.write_text("ISO-10303-21;", encoding="utf-8")
    raw = {
        "schema_version": "1.0",
        "kind": "structural",
        "case_id": "batch2_case",
        "model": "model.step",
        "global_size_mm": 4.0,
    }
    if extra:
        raw.update(extra)
    path = tmp_path / "mesh_spec.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_new_spec_defaults_keep_legacy_behavior(tmp_path: Path) -> None:
    spec = load_structural_spec(_write_spec(tmp_path))
    assert spec.method == "program_controlled"
    assert spec.methods == ()
    assert spec.gate_mode == "strict"
    assert spec.use_adaptive_sizing is False
    assert spec.mesh_optimization is False
    assert spec.target_quality is None
    assert spec.auto_refine is False
    assert spec.face_selectors == ()
    assert structural_defaults()["gate_mode"] == "strict"


def test_spec_accepts_methods_gate_and_opt_in_switches(tmp_path: Path) -> None:
    spec = load_structural_spec(
        _write_spec(
            tmp_path,
            extra={
                "method": "sweep",
                "methods": [{"target": "body", "body_indices": [0], "method": "multi_zone"}],
                "gate_mode": "balanced",
                "use_adaptive_sizing": True,
                "mesh_optimization": True,
                "target_quality": 0.3,
            },
        )
    )
    assert spec.method == "sweep"
    assert spec.methods == (BodyMethodPlan(method="multi_zone", body_indices=(0,)),)
    assert spec.gate_mode == "balanced"
    assert spec.use_adaptive_sizing is True
    assert spec.mesh_optimization is True
    assert spec.target_quality == pytest.approx(0.3)
    assert spec.auto_refine is False
    assert spec.face_selectors == ()


@pytest.mark.parametrize(
    "extra",
    [
        {"method": "bogus"},
        {"methods": [{"target": "body", "body_indices": [0], "method": "program_controlled"}]},
        {"methods": [{"target": "face", "body_indices": [0], "method": "sweep"}]},
        {"methods": [{"target": "body", "body_indices": [0], "method": "sweep"}, {"target": "body", "body_indices": [0], "method": "multi_zone"}]},
        {"gate_mode": "loose"},
        {"use_adaptive_sizing": "yes"},
        {"mesh_optimization": 1},
        {"target_quality": 0.0},
        {"target_quality": 1.5},
        {"auto_refine": "yes"},
        {"face_selectors": [{"rule": "unknown", "value": 1.0}]},
        {"auto_refine": True},
    ],
)
def test_spec_rejects_invalid_new_fields(tmp_path: Path, extra: dict) -> None:
    with pytest.raises(ValueError):
        load_structural_spec(_write_spec(tmp_path, extra))


def test_planner_propagates_method_switches_and_balanced_thresholds(tmp_path: Path) -> None:
    inv = _inventory()
    (tmp_path / "inv.json").write_text(json.dumps(inv), encoding="utf-8")
    spec = load_structural_spec(
        _write_spec(
            tmp_path,
            extra={
                "inventory": "inv.json",
                "allow_unverified_inventory": True,
                "method": "sweep",
                "methods": [{"target": "body", "body_indices": [0], "method": "multi_zone"}],
                "gate_mode": "balanced",
                "use_adaptive_sizing": True,
                "mesh_optimization": True,
                "target_quality": 0.3,
            },
        )
    )
    resolved = build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=inv)
    plan = resolved.mechanical
    assert plan.method == "sweep"
    assert plan.methods == (BodyMethodPlan(method="multi_zone", body_indices=(0,)),)
    assert plan.gate_mode == "balanced"
    assert plan.use_adaptive_sizing is True
    assert plan.mesh_optimization is True
    assert plan.target_quality == pytest.approx(0.3)
    assert {name for name, _ in plan.custom_warning_thresholds} == {"ElementQuality", "Skewness", "AspectRatio"}
    assert resolved.audit["method"] == "sweep"
    assert resolved.audit["methods"][0]["method"] == "multi_zone"


def test_planner_auto_refine_is_audit_only_by_default_and_injects_when_enabled(tmp_path: Path) -> None:
    inv = _inventory()
    (tmp_path / "inv.json").write_text(json.dumps(inv), encoding="utf-8")
    base_extra = {
        "global_size_mm": "auto",
        "inventory": "inv.json",
        "allow_unverified_inventory": True,
    }
    legacy_spec = load_structural_spec(_write_spec(tmp_path, extra=base_extra))
    legacy = build_structural_plan(legacy_spec, level="medium", defaults=structural_defaults(), inventory=inv)
    assert legacy.mechanical.refinements == ()
    assert legacy.audit["auto_refine"] is False
    assert legacy.audit["candidate_refinements"], "should expose suggestions in audit"
    assert legacy.audit["auto_refine_suggestions"]["suggestions"]
    assert legacy.audit["auto_refine_suggestions"]["geometry_features_available"] is True

    auto_spec = load_structural_spec(_write_spec(tmp_path, extra=dict(base_extra, auto_refine=True)))
    auto = build_structural_plan(auto_spec, level="medium", defaults=structural_defaults(), inventory=inv)
    assert len(auto.mechanical.refinements) == len(auto.audit["candidate_refinements"]) >= 1
    assert all(item["source"] == "auto" for item in auto.audit["refinements"])
    # thin body suggestion uses t/3
    assert any(item.kind == "body" for item in auto.mechanical.refinements)


def test_planner_face_selectors_resolve_and_merge_explicit_precedence(tmp_path: Path) -> None:
    inv = _inventory()
    (tmp_path / "inv.json").write_text(json.dumps(inv), encoding="utf-8")
    spec = load_structural_spec(
        _write_spec(
            tmp_path,
            extra={
                "inventory": "inv.json",
                "allow_unverified_inventory": True,
                "auto_refine": True,
                "face_selectors": [
                    {"rule": "cylinder_radius_le", "value": 5.0, "size_mm": 0.5, "behavior": "hard"}
                ],
                "refinements": [
                    {"target": "face", "face_ids": [2], "size_mm": 0.75, "behavior": "soft"}
                ],
            },
        )
    )
    resolved = build_structural_plan(spec, level="medium", defaults=structural_defaults(), inventory=inv)
    resolution = resolved.audit["face_selector_resolution"]
    assert resolution["matched_face_ids"] == [2]
    # explicit refinement has precedence: only one face refinement for id 2, size 0.75 soft
    face_refs = [r for r in resolved.mechanical.refinements if r.kind == "face"]
    assert len(face_refs) == 1
    assert face_refs[0].face_ids == (2,)
    assert face_refs[0].size_mm == pytest.approx(0.75)
    assert face_refs[0].behavior == "soft"

    spec_no_explicit = load_structural_spec(
        _write_spec(
            tmp_path,
            extra={
                "inventory": "inv.json",
                "allow_unverified_inventory": True,
                "auto_refine": True,
                "face_selectors": [
                    {"rule": "cylinder_radius_le", "value": 5.0, "size_mm": 0.5, "behavior": "hard"}
                ],
            },
        )
    )
    resolved2 = build_structural_plan(spec_no_explicit, level="medium", defaults=structural_defaults(), inventory=inv)
    face_refs2 = [r for r in resolved2.mechanical.refinements if r.kind == "face" and r.face_ids == (2,)]
    assert len(face_refs2) == 1
    assert face_refs2[0].size_mm == pytest.approx(0.5)
    assert face_refs2[0].behavior == "hard"


def test_mesh_spec_new_fields_validate() -> None:
    spec = MeshSpec(
        decision="explicit",
        method="sweep",
        methods=[{"target": "body", "body_indices": [0], "method": "multi_zone"}],
        gate_mode="balanced",
        use_adaptive_sizing=True,
        mesh_optimization=True,
        target_quality=0.3,
    )
    assert spec.method == "sweep"
    assert spec.methods[0].method == "multi_zone"
    assert spec.gate_mode == "balanced"
    with pytest.raises(Exception):
        MeshSpec(decision="explicit", target_quality=0.0)
    with pytest.raises(Exception):
        MeshSpec(decision="explicit", gate_mode="loose")
    conv = MeshSpec(decision="convergence", method="sweep")
    assert conv.method == "sweep"
    with pytest.raises(Exception):
        MeshSpec(decision="convergence", gate_mode="balanced")


def _ok_globals(**overrides) -> dict:
    data = {
        "element_size": "2 [mm]",
        "element_order": "Quadratic",
        "use_adaptive_sizing": "False",
        "capture_curvature": "True",
        "curvature_normal_angle": "30 [deg]",
        "growth_rate": "1.3",
        "mesh_optimization": "False",
        "target_quality": "0",
    }
    data.update(overrides)
    return data


def test_applied_controls_methods_and_switches() -> None:
    plan = MechanicalMeshPlan(
        domain="structural",
        template="Static Structural",
        global_size_mm=2.0,
        growth_rate=1.3,
        element_order="quadratic",
        capture_curvature=True,
        curvature_normal_angle_deg=30.0,
        method="sweep",
    )
    result = {
        "applied_global": _ok_globals(),
        "mesh": {"element_order": "Quadratic"},
        "controls": [],
        "methods": [
            {
                "method": "sweep",
                "scope": "all",
                "body_indices": [],
                "selected_entity_ids": [10],
                "readback": {
                    "name": "扫描方法",
                    "method": "Sweep",
                    "algorithm": "PatchConforming",
                    "suppressed": "False",
                    "active": "True",
                    "location_ids": [10],
                },
            }
        ],
    }
    checks = applied_control_checks(plan, result)
    assert checks["methods_ok"] is True
    assert checks["all_ok"] is True
    result["methods"][0]["readback"]["method"] = "HexDominant"
    checks_bad = applied_control_checks(plan, result)
    assert checks_bad["methods_ok"] is False
    assert checks_bad["all_ok"] is False

    adaptive_plan = MechanicalMeshPlan(
        domain="structural",
        template="Static Structural",
        global_size_mm=2.0,
        growth_rate=1.3,
        element_order="quadratic",
        capture_curvature=True,
        curvature_normal_angle_deg=30.0,
        use_adaptive_sizing=True,
    )
    result2 = {"applied_global": _ok_globals(use_adaptive_sizing="True"), "mesh": {"element_order": "Quadratic"}, "controls": []}
    assert applied_control_checks(adaptive_plan, result2)["all_ok"] is True
    result2["applied_global"]["use_adaptive_sizing"] = "False"
    assert applied_control_checks(adaptive_plan, result2)["use_adaptive_sizing_ok"] is False


def test_render_methods_and_opt_in_switches_stay_ascii_and_compile() -> None:
    plan = MechanicalMeshPlan(
        domain="structural",
        template="Static Structural",
        global_size_mm=2.0,
        growth_rate=1.3,
        element_order="quadratic",
        capture_curvature=True,
        curvature_normal_angle_deg=30.0,
        method="sweep",
        methods=(BodyMethodPlan(method="multi_zone", body_indices=(0,)),),
        use_adaptive_sizing=True,
        mesh_optimization=True,
        target_quality=0.3,
    )
    script = render_mechanical_mesh_setup(plan)
    assert script.isascii()
    assert "mesh.UseAdaptiveSizing = True" in script
    assert "mesh.MeshOptimization = True" in script
    assert "MESH_OPTIMIZATION = True" in script and "TARGET_QUALITY = 0.3" in script
    assert "mesh.AddAutomaticMethod()" in script
    assert "MethodType" in script and "MeshMethodAlgorithm" in script
    compile(script, "batch2_single.py", "exec")

    study = render_mechanical_mesh_study_setup([("medium", plan), ("fine", plan)])
    assert study.isascii()
    assert "'use_adaptive_sizing': True" in study or '"use_adaptive_sizing": True' in study
    assert 'mesh.UseAdaptiveSizing = bool(spec.get("use_adaptive_sizing", False))' in study
    assert "AddAutomaticMethod()" in study
    compile(study, "batch2_study.py", "exec")


def test_case_controls_methods_and_switch_validation() -> None:
    base = _case_controls_base()
    ok = check_case_mesh_controls(base)
    assert ok["ok"] is True
    bad = json.loads(json.dumps(base))
    bad["readback"]["methods"][0]["readback"]["location_ids"] = [99]
    assert check_case_mesh_controls(bad)["ok"] is False
    bad2 = json.loads(json.dumps(base))
    bad2["readback"]["mesh_optimization"] = "False"
    assert check_case_mesh_controls(bad2)["ok"] is False


def _case_controls_base() -> dict:
    return {
        "expected": {
            "global_size_mm": 2.0,
            "element_order": None,
            "capture_curvature": None,
            "curvature_normal_angle_deg": None,
            "growth_rate": None,
            "refinements": [],
            "methods": [{"method": "sweep", "body_indices": [], "scope": "all"}],
            "use_adaptive_sizing": False,
            "mesh_optimization": True,
            "target_quality": 0.3,
        },
        "readback": {
            "global_size": "2 [mm]",
            "element_order": "ProgramControlled",
            "use_adaptive_sizing": "False",
            "capture_curvature": "True",
            "curvature_normal_angle": "30 [deg]",
            "growth_rate": "1.3",
            "mesh_optimization": "True",
            "target_quality": "0.3",
            "methods": [
                {
                    "method": "sweep",
                    "scope": "all",
                    "body_indices": [],
                    "selected_entity_ids": [10],
                    "readback": {
                        "name": "扫描方法",
                        "method": "Sweep",
                        "algorithm": "PatchConforming",
                        "suppressed": "False",
                        "active": "True",
                        "location_ids": [10],
                    },
                }
            ],
            "sizings": [],
        },
    }


@pytest.mark.parametrize(
    "bad_indices",
    ["abc", ["abc"], ["1.0"], [1.0], [0], None, [None], [True], {"a": 1}],
)
def test_case_controls_body_indices_invalid_fails_closed_without_raising(
    bad_indices,
) -> None:
    """P1-1: malformed body_indices readbacks must not raise out of the report path."""
    base = _case_controls_base()
    base["readback"]["methods"][0]["body_indices"] = bad_indices
    result = check_case_mesh_controls(base)
    assert result["ok"] is False
    assert result["checks"]["methods_ok"] is False
    assert any("body_indices" in error for error in result["errors"])
    detail = result["method_details"][0]
    assert detail["body_indices_ok"] is False
    assert detail["ok"] is False


def test_case_controls_body_indices_null_with_matching_expected_is_valid() -> None:
    base = _case_controls_base()
    base["readback"]["methods"][0]["body_indices"] = [0]
    base["expected"]["methods"][0]["body_indices"] = [0]
    base["expected"]["methods"][0]["scope"] = "body"
    base["readback"]["methods"][0]["scope"] = "body"
    assert check_case_mesh_controls(base)["ok"] is True


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("1000 [µm]", 1.0),
        ("500 [μm]", 0.5),
        ("1 [mil]", 0.0254),
        ("1 [yd]", 914.4),
        ("1.5 [mm]", 1.5),
    ],
)
def test_parse_length_mm_valid_units(raw: str, expected: float) -> None:
    assert parse_length_mm(raw) == pytest.approx(expected)


@pytest.mark.parametrize(
    "raw",
    [
        "1.25",
        "0.002",
        "1,5 [mm]",
        "1,234 [mm]",
        "1 [kg]",
        "",
        None,
    ],
)
def test_parse_length_mm_fails_closed_on_missing_unit_comma_or_unknown(raw) -> None:
    assert parse_length_mm(raw) is None


def test_case_controls_accepts_case_insensitive_boolean_readbacks() -> None:
    base = _case_controls_base()
    base["expected"]["mesh_optimization"] = True
    base["expected"]["capture_curvature"] = True
    base["readback"]["use_adaptive_sizing"] = "FALSE"
    base["readback"]["mesh_optimization"] = "tRuE"
    base["readback"]["capture_curvature"] = "true"
    base["readback"]["methods"][0]["readback"]["suppressed"] = "false"
    base["readback"]["methods"][0]["readback"]["active"] = "TRUE"
    result = check_case_mesh_controls(base)
    assert result["ok"] is True, result["errors"]
    assert result["checks"]["use_adaptive_sizing_ok"] is True
    assert result["checks"]["mesh_optimization_ok"] is True
    assert result["checks"]["capture_curvature_ok"] is True
    assert result["checks"]["methods_ok"] is True

    # A genuinely false value when true is expected must still fail closed.
    base["readback"]["mesh_optimization"] = "False"
    assert check_case_mesh_controls(base)["ok"] is False
