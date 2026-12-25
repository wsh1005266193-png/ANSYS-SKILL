"""Regression tests for the shared meshing layer (review P1-6).

Covers the extracted ``common.refinements`` / ``common.contract_core`` /
``common.planner_core`` / ``common.runner_core`` modules, proves structural and
thermal.solid behaviour stays equivalent after sharing, and locks the
``controls_section`` drift fix (the structural runner's unused local is gone;
both domains emit the same single-run audit/outcome/report schema).
"""

from __future__ import annotations

import json
import shutil
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
import yaml

from cae_auto.meshing.backends.mechanical_mesh import (
    MechanicalMeshPlan,
    RefinementPlan,
)
from cae_auto.meshing.common import contract_core, refinements
from cae_auto.meshing.common.defaults import structural_defaults, thermal_solid_defaults
from cae_auto.meshing.common.geometry import file_sha256
from cae_auto.meshing.common.planner_core import PlannerDomainMeta, build_mechanical_plan
from cae_auto.meshing.common.runner_core import load_inventory
from cae_auto.meshing.structural import contract as structural_contract
from cae_auto.meshing.structural import runner as structural_runner
from cae_auto.meshing.structural.contract import load_structural_spec
from cae_auto.meshing.structural.planner import build_structural_plan
from cae_auto.meshing.thermal import contract as thermal_contract
from cae_auto.meshing.thermal.solid import runner as thermal_runner
from cae_auto.meshing.thermal.contract import load_thermal_spec
from cae_auto.meshing.thermal.solid.planner import build_thermal_solid_plan

_ORDER_DISPLAY = {
    "quadratic": "Quadratic",
    "linear": "Linear",
    "program_controlled": "ProgramControlled",
}


# ---------------------------------------------------------------------------
# Shared refinement parser / numeric helper
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        [{"target": "body", "body_indices": [0, 2], "size_mm": 0.5}],
        [
            {"target": "body", "body_indices": [1], "size_mm": 0.25, "behavior": "hard"},
            {"target": "face", "face_ids": [10, 11], "size_mm": 0.125},
        ],
    ],
)
def test_shared_refinement_parser_matches_both_domain_wrappers(raw: Any) -> None:
    expected = refinements.parse_refinements(raw, plan_factory=RefinementPlan)
    assert structural_contract._parse_refinements(raw) == expected
    assert thermal_contract._parse_refinements(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        {"target": "body", "body_indices": [0], "size_mm": 0.5},
        [{"target": "edge", "body_indices": [0], "size_mm": 0.5}],
        [{"target": "body", "body_indices": [0]}],
        [{"target": "body", "body_indices": [0], "size_mm": 0.5, "behavior": "medium"}],
        [{"target": "body", "body_indices": [-1], "size_mm": 0.5}],
        [{"target": "face", "face_ids": [0], "size_mm": 0.5}],
        [
            {"target": "body", "body_indices": [0], "size_mm": 0.5},
            {"target": "body", "body_indices": [0], "size_mm": 0.25},
        ],
        [{"target": "body", "body_indices": [0], "size_mm": 0.5, "face_ids": [1]}],
    ],
)
def test_shared_refinement_parser_error_messages_match_domains(raw: Any) -> None:
    def message(callable_: Any) -> str:
        with pytest.raises(ValueError) as exc_info:
            callable_(raw)
        return str(exc_info.value)

    shared = message(lambda value: refinements.parse_refinements(value, plan_factory=RefinementPlan))
    assert message(structural_contract._parse_refinements) == shared
    assert message(thermal_contract._parse_refinements) == shared


@pytest.mark.parametrize(
    "value,kwargs",
    [
        (2, {}),
        (2.5, {"minimum": 1.0, "maximum": 5.0}),
        (True, {}),
        ("1.0", {}),
        (float("nan"), {}),
        (float("inf"), {}),
        (0.5, {"minimum": 1.0}),
        (2.5, {"maximum": 2.0}),
    ],
)
def test_shared_require_number_matches_domain_num(value: Any, kwargs: dict[str, float]) -> None:
    def run(fn: Any) -> Any:
        try:
            return ("ok", fn(value, "field", **kwargs))
        except ValueError as exc:
            return ("error", str(exc))

    shared = run(refinements.require_number)
    assert run(structural_contract._num) == shared
    assert run(thermal_contract._num) == shared


# ---------------------------------------------------------------------------
# Shared contract / planner helpers
# ---------------------------------------------------------------------------


def test_validate_spec_keys_reports_missing_and_unknown() -> None:
    with pytest.raises(ValueError) as exc_info:
        contract_core.validate_spec_keys(
            {"a": 1, "c": 3},
            label="demo spec",
            required_keys={"a", "b"},
            allowed_keys={"a", "b"},
        )
    message = str(exc_info.value)
    assert "demo spec 缺少必需键" in message and "'b'" in message
    with pytest.raises(ValueError) as exc_info:
        contract_core.validate_spec_keys(
            {"a": 1, "c": 3},
            label="demo spec",
            required_keys={"a"},
            allowed_keys={"a"},
        )
    message = str(exc_info.value)
    assert "demo spec 含未知键" in message and "c" in message


def test_resolve_defaults_deep_copies_caller_mapping_and_skips_loader() -> None:
    called: list[bool] = []

    def loader() -> dict[str, Any]:
        called.append(True)
        return {"value": [1]}

    caller = {"value": [1]}
    resolved = contract_core.resolve_defaults(caller, loader)
    assert resolved == caller and resolved is not caller
    assert resolved["value"] is not caller["value"]
    assert called == []

    resolved_default = contract_core.resolve_defaults(None, loader)
    assert resolved_default == {"value": [1]}
    assert called == [True]


def test_load_inventory_reads_spec_inventory_path(tmp_path: Path) -> None:
    class _Spec:
        inventory_path = None

    assert load_inventory(_Spec()) is None
    inv_path = tmp_path / "inv.json"
    inv_path.write_text(json.dumps({"bodies": []}), encoding="utf-8")

    class _SpecWithInventory:
        inventory_path = inv_path

    assert load_inventory(_SpecWithInventory()) == {"bodies": []}


def test_build_mechanical_plan_uses_injected_domain_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Direct core test: injected meta/factories drive domain/template/domain token."""
    seen_domains: list[str] = []

    class _FakePlan:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def validate(self) -> None:
            return None

    from cae_auto.meshing.common import planner_core

    def fake_suggest(inventory: Any, *, base_global_mm: Any, raw_length_unit: Any, domain: str) -> dict[str, Any]:
        seen_domains.append(domain)
        return {"suggestions": []}

    monkeypatch.setattr(planner_core, "suggest_refinements", fake_suggest)
    spec = load_structural_spec(_spec_file(tmp_path / "core", _structural_raw()))
    inventory = _inventory()
    inventory["model_sha256"] = file_sha256(tmp_path / "core" / "model.step")
    plan, audit = build_mechanical_plan(
        spec,
        level="medium",
        defaults=structural_defaults(),
        inventory=inventory,
        meta=PlannerDomainMeta(
            domain="demo-domain",
            template="Demo Template",
            autosizing_domain="demo_autosizing",
        ),
        plan_factory=_FakePlan,
        refinement_factory=RefinementPlan,
    )
    assert seen_domains == ["demo_autosizing"]
    assert plan.kwargs["domain"] == "demo-domain"
    assert plan.kwargs["template"] == "Demo Template"
    assert audit["domain"] == "demo-domain"
    assert audit["mesh_template"] == "Demo Template"


# ---------------------------------------------------------------------------
# Domain equivalence after sharing
# ---------------------------------------------------------------------------


def _box_vertices() -> list[list[float]]:
    return [[x, y, z] for x in (0.0, 10.0) for y in (0.0, 5.0) for z in (0.0, 2.0)]


def _inventory() -> dict[str, Any]:
    return {
        "bodies": [
            {
                "name": "Body0",
                "vertices_raw": _box_vertices(),
                "volume_raw": 100.0,
                "faces": [{"id": fid, "area_raw": 10.0} for fid in (10, 11)],
            }
        ]
    }


def _structural_raw(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "schema_version": "1.0",
        "kind": "structural",
        "case_id": "shared_case",
        "model": "model.step",
        "global_size_mm": 2.5,
    }
    raw.update(overrides)
    return raw


def _thermal_raw(**overrides: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "schema_version": "1.0",
        "kind": "thermal",
        "medium": "solid",
        "case_id": "shared_case",
        "model": "model.step",
        "global_size_mm": 2.5,
    }
    raw.update(overrides)
    return raw


def _spec_file(directory: Path, raw: dict[str, Any], *, name: str = "spec.yaml") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    model = directory / "model.step"
    if not model.exists():
        model.write_text("fake step geometry\n", encoding="utf-8")
    target = directory / name
    target.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return target


def _specs_with_inventory(
    directory: Path,
    *,
    structural_overrides: dict[str, Any] | None = None,
    thermal_overrides: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model.step").write_text("fake step geometry\n", encoding="utf-8")
    inv = _inventory()
    inv["model_sha256"] = file_sha256(directory / "model.step")
    (directory / "inv.json").write_text(json.dumps(inv), encoding="utf-8")
    base_overrides: dict[str, Any] = {
        "inventory": "inv.json",
        "growth_rate": 1.7,
        "curvature_normal_angle_deg": 42.0,
        "capture_curvature": False,
        "element_order": "linear",
        "quality_plots": "all",
        "size_strategy": "auto_v2",
        "method": "sweep",
        "methods": [{"target": "body", "body_indices": [0], "method": "sweep"}],
        "gate_mode": "balanced",
        "use_adaptive_sizing": True,
        "mesh_optimization": True,
        "target_quality": 0.6,
        "auto_refine": False,
        "refinements": [{"target": "face", "face_ids": [10], "size_mm": 0.5}],
        "quality_gates": dict(structural_defaults()["quality_gates"]),
        "refinement_factor": 1.7,
        "raw_length_unit": "cm",
        "allow_unverified_inventory": True,
    }
    raw_s = _structural_raw(**(base_overrides | (structural_overrides or {})))
    raw_t = _thermal_raw(**(base_overrides | (thermal_overrides or {})))
    s_spec = load_structural_spec(_spec_file(directory, raw_s, name="structural.yaml"))
    t_spec = load_thermal_spec(_spec_file(directory, raw_t, name="thermal.yaml"))
    return s_spec, t_spec


def test_structural_and_thermal_contracts_parse_identical_shared_fields(tmp_path: Path) -> None:
    s_spec, t_spec = _specs_with_inventory(tmp_path / "case")
    shared_fields = [
        "model_path",
        "inventory_path",
        "global_size_mm",
        "growth_rate",
        "curvature_normal_angle_deg",
        "capture_curvature",
        "element_order",
        "refinements",
        "quality_gates",
        "refinement_factor",
        "raw_length_unit",
        "allow_unverified_inventory",
        "quality_plots",
        "size_strategy",
        "method",
        "methods",
        "gate_mode",
        "use_adaptive_sizing",
        "mesh_optimization",
        "target_quality",
        "auto_refine",
        "face_selectors",
    ]
    for field in shared_fields:
        assert getattr(s_spec, field) == getattr(t_spec, field), field
    assert s_spec.kind == "structural"
    assert t_spec.kind == "thermal" and t_spec.medium == "solid"


def test_structural_and_thermal_plans_share_schema_and_shared_values(tmp_path: Path) -> None:
    s_spec, t_spec = _specs_with_inventory(tmp_path / "case")
    inventory = json.loads((tmp_path / "case" / "inv.json").read_text(encoding="utf-8"))
    defaults = structural_defaults()
    s_plan = build_structural_plan(s_spec, level="fine", defaults=defaults, inventory=inventory)
    t_plan = build_thermal_solid_plan(t_spec, level="fine", defaults=defaults, inventory=inventory)

    s_mech = asdict(s_plan.mechanical)
    t_mech = asdict(t_plan.mechanical)
    assert s_mech["domain"] == "structural"
    assert t_mech["domain"] == "thermal-solid"
    assert s_mech["template"] == "Static Structural"
    assert t_mech["template"] == "Steady-State Thermal"
    s_mech.pop("domain"), s_mech.pop("template")
    t_mech.pop("domain"), t_mech.pop("template")
    assert s_mech == t_mech

    s_audit = dict(s_plan.audit)
    t_audit = dict(t_plan.audit)
    assert set(s_audit) == set(t_audit)
    assert s_audit.pop("domain") == "structural"
    assert t_audit.pop("domain") == "thermal-solid"
    assert s_audit.pop("mesh_template") == "Static Structural"
    assert t_audit.pop("mesh_template") == "Steady-State Thermal"
    assert s_audit == t_audit


# ---------------------------------------------------------------------------
# Single-run schema equivalence + controls_section drift regression
# ---------------------------------------------------------------------------


def _passing_metrics() -> dict[str, dict[str, Any]]:
    records = {
        "ElementQuality": ("0.9", "1.0", "0.95", "0.01"),
        "Skewness": ("0.0", "0.1", "0.05", "0.01"),
        "AspectRatio": ("1.0", "1.2", "1.1", "0.01"),
        "JacobianRatio": ("1.0", "1.0", "1.0", "0.0"),
    }
    return {
        name: {
            "metric": name,
            "minimum": minimum,
            "maximum": maximum,
            "average": average,
            "standard_deviation": standard_deviation,
        }
        for name, (minimum, maximum, average, standard_deviation) in records.items()
    }


def _record_for(plan: MechanicalMeshPlan) -> dict[str, Any]:
    order = _ORDER_DISPLAY[plan.element_order]
    return {
        "schema_version": "1.0",
        "level": "medium",
        "requested": {},
        "errors": [],
        "applied_global": {
            "element_size": f"{plan.global_size_mm} [mm]",
            "element_order": order,
            "use_adaptive_sizing": "False",
            "capture_curvature": str(bool(plan.capture_curvature)),
            "curvature_normal_angle": (
                f"{plan.curvature_normal_angle_deg} [deg]" if plan.capture_curvature else None
            ),
            "growth_rate": str(plan.growth_rate),
        },
        "controls": [],
        "mesh": {
            "nodes": "200",
            "elements": "100",
            "element_order": order,
            "element_size": f"{plan.global_size_mm} [mm]",
        },
        "metrics": _passing_metrics(),
        "ansys_quality_stats": {
            name: {"count_failed": "0", "warning_count": "0", "warning_percentage_failed": "0.0"}
            for name in ("ElementQuality", "Skewness", "AspectRatio")
        },
        "generate_seconds": 0.1,
    }


def _install_single_batch(monkeypatch: pytest.MonkeyPatch, module: Any) -> list[MechanicalMeshPlan]:
    calls: list[MechanicalMeshPlan] = []

    def fake_batch(
        run_dir: Any,
        *,
        geometry_file: Any,
        plan: MechanicalMeshPlan,
        timeout_s: int = 900,
        setup_timeout_s: int = 600,
    ) -> Any:
        calls.append(plan)
        rd = Path(run_dir)
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "input").mkdir(exist_ok=True)
        shutil.copy2(Path(geometry_file), rd / "input" / Path(geometry_file).name)
        (rd / "mesh_mechanical_result.json").write_text(json.dumps(_record_for(plan)), encoding="utf-8")
        (rd / "mesh_preview.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (rd / "mech_status.txt").write_text("OK", encoding="utf-8")
        (rd / "DONE").write_text("ok", encoding="utf-8")
        (rd / "journal.wbjn").write_text("# fake journal", encoding="utf-8")
        (rd / "journal_log.txt").write_text("fake log", encoding="utf-8")
        (rd / "mech_setup.py").write_text("# fake setup", encoding="utf-8")

        class _FakeBatch:
            done = True
            returncode = 0
            timed_out = False
            failed_marker = False

            def to_json(self) -> str:
                return json.dumps(
                    {
                        "returncode": 0,
                        "done": True,
                        "timed_out": False,
                        "failed_marker": False,
                        "duration_s": 0.1,
                    }
                )

        return _FakeBatch()

    monkeypatch.setattr(module, "run_mechanical_mesh_batch", fake_batch)
    return calls


def _report_headings(path: str | Path) -> list[str]:
    return [
        line
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if line.startswith("## ")
    ]


def test_single_run_schema_is_aligned_and_controls_section_drift_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path
    if not str(root.resolve()).isascii():
        pytest.skip("run_root must be an ASCII path on this platform")
    case_dir = root / "case"
    structural_path = _spec_file(case_dir, _structural_raw(case_id="shared_single"), name="structural.yaml")
    thermal_path = _spec_file(case_dir, _thermal_raw(case_id="shared_thermal"), name="thermal.yaml")
    _install_single_batch(monkeypatch, structural_runner)
    _install_single_batch(monkeypatch, thermal_runner)

    struct_outcome = structural_runner.run_structural_mesh(
        structural_path, run_id="singleS", run_root=root
    )
    thermal_outcome = thermal_runner.run_thermal_solid_mesh(
        thermal_path, run_id="singleT", run_root=root
    )

    assert struct_outcome["status"] == "succeeded"
    assert thermal_outcome["status"] == "succeeded"
    assert struct_outcome["domain"] == "structural"
    assert thermal_outcome["domain"] == "thermal-solid"
    assert set(struct_outcome) == set(thermal_outcome)

    struct_audit = json.loads(Path(struct_outcome["quality_path"]).read_text(encoding="utf-8"))
    thermal_audit = json.loads(Path(thermal_outcome["quality_path"]).read_text(encoding="utf-8"))
    assert set(struct_audit) == set(thermal_audit)
    assert set(struct_audit["plan_audit"]) == set(thermal_audit["plan_audit"])
    assert set(struct_audit["applied_controls"]) == set(thermal_audit["applied_controls"])
    assert struct_audit["applied_controls"]["refinement_details"] == []
    assert thermal_audit["applied_controls"]["refinement_details"] == []
    # The structural-only dead local must not leak into any persisted schema.
    assert "controls_section" not in struct_audit
    assert "controls_section" not in thermal_audit
    assert "controls_section" not in struct_outcome
    assert "controls_section" not in thermal_outcome

    struct_report = Path(struct_outcome["report_path"]).read_text(encoding="utf-8")
    thermal_report = Path(thermal_outcome["report_path"]).read_text(encoding="utf-8")
    assert _report_headings(struct_outcome["report_path"]) == _report_headings(
        thermal_outcome["report_path"]
    )
    assert "controls_section" not in struct_report
    assert "controls_section" not in thermal_report
    assert "局部 sizing 控制数量" in struct_report
    assert "局部 sizing 控制数量" in thermal_report


def test_shared_evidence_names_match_domain_aliases() -> None:
    from cae_auto.meshing.common.runner_core import MESH_EVIDENCE_NAMES

    assert structural_runner._EVIDENCE_NAMES == MESH_EVIDENCE_NAMES
    assert thermal_runner._EVIDENCE_NAMES == MESH_EVIDENCE_NAMES
    assert structural_runner._ASSUMPTIONS != thermal_runner._ASSUMPTIONS


def test_study_core_passes_domain_metadata_and_canonical_level_plans(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_dir = tmp_path / "case"
    structural_path = _spec_file(case_dir, _structural_raw(case_id="study_s"), name="structural.yaml")
    thermal_path = _spec_file(case_dir, _thermal_raw(case_id="study_t"), name="thermal.yaml")
    captured: dict[str, dict[str, Any]] = {}

    def make_fake(key: str) -> Any:
        def fake_study(**kwargs: Any) -> dict[str, Any]:
            captured[key] = kwargs
            return {"status": "succeeded", "domain": kwargs["domain"]}

        return fake_study

    monkeypatch.setattr(structural_runner, "run_mechanical_study", make_fake("structural"))
    monkeypatch.setattr(thermal_runner, "run_mechanical_study", make_fake("thermal"))

    s_out = structural_runner.run_structural_study(
        structural_path,
        run_id="studySharedS",
        run_root=tmp_path,
        levels=("fine", "coarse"),
        setup_timeout_s=10,
    )
    t_out = thermal_runner.run_thermal_solid_study(
        thermal_path,
        run_id="studySharedT",
        run_root=tmp_path,
        levels=("fine", "coarse"),
        setup_timeout_s=10,
    )
    assert s_out["domain"] == "structural"
    assert t_out["domain"] == "thermal-solid"

    s_call = captured["structural"]
    t_call = captured["thermal"]
    assert s_call["domain"] == "structural"
    assert t_call["domain"] == "thermal-solid"
    assert s_call["stage_name"] == "mesh-structural-study"
    assert t_call["stage_name"] == "mesh-thermal-solid-study"
    assert s_call["title"] == "结构网格"
    assert t_call["title"] == "热网格（固体）"
    assert [lv for lv, _ in s_call["plans"]] == ["coarse", "fine"] == [lv for lv, _ in t_call["plans"]]
    assert s_call["setup_timeout_s"] == 20 == t_call["setup_timeout_s"]
    assert set(s_call["case_mesh_block"]) == set(t_call["case_mesh_block"])
    assert s_call["plan_audits"][0]["domain"] == "structural"
    assert t_call["plan_audits"][0]["domain"] == "thermal-solid"
