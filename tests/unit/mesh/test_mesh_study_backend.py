"""Strictly offline tests for the single-session multi-level mesh study backend.

No ANSYS / Workbench / Fluent process is launched. The only subprocess is the
IronPython 2.7 compiler probe (``ipy.exe``) used to verify that the rendered
Mechanical script is syntactically valid for its target interpreter.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Callable, Sequence

import pytest
import yaml

from cae_auto.meshing.backends import mechanical_study
from cae_auto.meshing.backends.mechanical_mesh import (
    MechanicalMeshPlan,
    RefinementPlan,
    read_mechanical_mesh_study_result,
    render_mechanical_mesh_study_setup,
)
from cae_auto.meshing.backends.mechanical_study import run_mechanical_study
from cae_auto.meshing.structural.contract import load_structural_spec
from cae_auto.run_manifest import StageStatus, load_manifest, verify_evidence_hashes

def _discover_ironpython_ipy() -> Path:
    candidates: list[Path] = []
    root_value = os.environ.get("AWP_ROOT252")
    if root_value:
        root = Path(root_value)
        candidates.extend(
            (
                root / "commonfiles" / "IronPython" / "ipy.exe",
                root.parent / "commonfiles" / "IronPython" / "ipy.exe",
            )
        )
    which = shutil.which("ipy.exe")
    if which:
        candidates.append(Path(which))
    candidates.append(Path(r"G:\Program Files\ANSYS Inc\v252\commonfiles\IronPython\ipy.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[-1]


IRONPYTHON_IPY = _discover_ironpython_ipy()
TOKEN_PATTERN = re.compile(r"@[A-Z0-9_]+@")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _plan(**overrides: Any) -> MechanicalMeshPlan:
    base: dict[str, Any] = {
        "domain": "structural",
        "template": "Static Structural",
        "global_size_mm": 2.0,
        "growth_rate": 1.3,
        "element_order": "quadratic",
        "capture_curvature": True,
        "curvature_normal_angle_deg": 30.0,
    }
    base.update(overrides)
    return MechanicalMeshPlan(**base)


def _three_levels() -> list[tuple[str, MechanicalMeshPlan]]:
    return [
        (
            "coarse",
            _plan(
                global_size_mm=3.0,
                growth_rate=1.4,
                element_order="linear",
                capture_curvature=False,
                curvature_normal_angle_deg=25.0,
                refinements=(
                    RefinementPlan(
                        kind="body", size_mm=0.8, behavior="soft", body_indices=(0, 1)
                    ),
                ),
                metrics=("ElementQuality", "Skewness"),
                node_budget=12345,
            ),
        ),
        (
            "medium",
            _plan(
                global_size_mm=2.0,
                refinements=(
                    RefinementPlan(
                        kind="face", size_mm=0.4, behavior="hard", face_ids=(3, 7)
                    ),
                ),
            ),
        ),
        (
            "fine",
            _plan(
                global_size_mm=1.0,
                capture_curvature=True,
                curvature_normal_angle_deg=45.0,
            ),
        ),
    ]


def _plans_from_script(script: str) -> list[dict[str, Any]]:
    match = re.search(r"^PLANS = (.+)$", script, re.M)
    assert match is not None, "rendered script must contain a literal PLANS assignment"
    payload = ast.literal_eval(match.group(1))
    assert isinstance(payload, list)
    return payload


def _ascii_run_root(tmp_path: Path) -> Path:
    if not str(tmp_path.resolve()).isascii():
        pytest.skip("run_root must be an ASCII path on this platform")
    return tmp_path


def _write_structural_spec(directory: Path, **overrides: Any) -> Any:
    raw: dict[str, Any] = {
        "schema_version": "1.0",
        "kind": "structural",
        "case_id": "case_study",
        "model": "model.step",
        "global_size_mm": 2.0,
    }
    raw.update(overrides)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "model.step").write_text("fake step geometry\n", encoding="utf-8")
    spec_path = directory / "mesh_spec.yaml"
    spec_path.write_text(
        yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8"
    )
    return load_structural_spec(spec_path)


def _audits(plans: Sequence[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
    return [
        {
            "level": level,
            "base_global_size_mm": plan.global_size_mm,
            "level_size_factor": 1.0,
            "level_global_size_mm": plan.global_size_mm,
            "rule": "offline-test",
            "sizing": {"mode": "explicit"},
            "raw_length_unit": "mm",
            "inventory_model_binding": None,
        }
        for level, plan in plans
    ]


_ORDER_DISPLAY = {
    "quadratic": "Quadratic",
    "linear": "Linear",
    "program_controlled": "ProgramControlled",
}


def _passing_metrics(skewness_max: str = "0.1") -> dict[str, dict[str, Any]]:
    return {
        "ElementQuality": {
            "metric": "ElementQuality",
            "minimum": "0.9",
            "maximum": "1.0",
            "average": "0.95",
            "standard_deviation": "0.01",
        },
        "Skewness": {
            "metric": "Skewness",
            "minimum": "0.0",
            "maximum": skewness_max,
            "average": "0.05",
            "standard_deviation": "0.01",
        },
        "AspectRatio": {
            "metric": "AspectRatio",
            "minimum": "1.0",
            "maximum": "1.2",
            "average": "1.1",
            "standard_deviation": "0.01",
        },
        "JacobianRatio": {
            "metric": "JacobianRatio",
            "minimum": "1.0",
            "maximum": "1.0",
            "average": "1.0",
            "standard_deviation": "0.0",
        },
    }


def _record_for(
    level: str,
    plan: MechanicalMeshPlan,
    *,
    nodes: int,
    elements: int,
    skewness_max: str = "0.1",
    adaptive: str = "False",
) -> dict[str, Any]:
    order = _ORDER_DISPLAY[plan.element_order]
    applied_global = {
        "element_size": f"{plan.global_size_mm} [mm]",
        "element_order": order,
        "use_adaptive_sizing": adaptive,
        "capture_curvature": str(bool(plan.capture_curvature)),
        "curvature_normal_angle": (
            f"{plan.curvature_normal_angle_deg} [deg]"
            if plan.capture_curvature
            else None
        ),
        "growth_rate": str(plan.growth_rate),
    }
    return {
        "level": level,
        "requested": {},
        "errors": [],
        "applied_global": applied_global,
        "controls": [],
        "mesh": {
            "nodes": str(nodes),
            "elements": str(elements),
            "element_order": order,
            "element_size": f"{plan.global_size_mm} [mm]",
        },
        "metrics": _passing_metrics(skewness_max),
        "ansys_quality_stats": {
            name: {
                "count_failed": "0",
                "warning_count": "0",
                "warning_percentage_failed": "0.0",
            }
            for name in ("ElementQuality", "Skewness", "AspectRatio")
        },
        "generate_seconds": 0.1,
        "level_total_seconds": 0.2,
    }


def _make_fake_batch(
    calls: list[dict[str, Any]],
    record_fn: Callable[[list[tuple[str, MechanicalMeshPlan]]], list[dict[str, Any]]],
    *,
    returncode: int = 0,
    done: bool = True,
    timed_out: bool = False,
    failed_marker: bool = False,
) -> Callable[..., Any]:
    def fake_study_batch(
        run_dir: Any,
        *,
        geometry_file: Any,
        plans: Any,
        timeout_s: int = 900,
        setup_timeout_s: int = 600,
    ) -> Any:
        items = list(plans)
        calls.append(
            {
                "run_dir": str(run_dir),
                "levels": [lv for lv, _ in items],
                "plans": items,
                "geometry": str(geometry_file),
                "timeout_s": timeout_s,
                "setup_timeout_s": setup_timeout_s,
            }
        )
        rd = Path(run_dir)
        (rd / "input").mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(geometry_file), rd / "input" / Path(geometry_file).name)
        records = record_fn(items)
        (rd / "mesh_study_mechanical.json").write_text(
            json.dumps({"schema_version": "1.0", "plans": records}), encoding="utf-8"
        )
        for lv, _ in items:
            (rd / f"mesh_preview_{lv}.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (rd / "mech_status.txt").write_text("OK", encoding="utf-8")
        (rd / "DONE").write_text("ok", encoding="utf-8")
        (rd / "journal.wbjn").write_text("# fake journal", encoding="utf-8")
        (rd / "journal_log.txt").write_text("fake log", encoding="utf-8")
        (rd / "mech_setup.py").write_text("# fake setup script", encoding="utf-8")

        class FakeBatch:
            pass

        batch = FakeBatch()
        batch.done = bool(done)
        batch.returncode = int(returncode)
        batch.timed_out = bool(timed_out)
        batch.failed_marker = bool(failed_marker)
        batch.to_json = lambda: json.dumps(
            {
                "returncode": int(returncode),
                "done": bool(done),
                "timed_out": bool(timed_out),
                "failed_marker": bool(failed_marker),
                "duration_s": 0.3,
            }
        )
        return batch

    return fake_study_batch


# ===========================================================================
# render_mechanical_mesh_study_setup
# ===========================================================================


def test_render_study_setup_rejects_empty_plans() -> None:
    with pytest.raises(ValueError, match="不能为空"):
        render_mechanical_mesh_study_setup([])
    with pytest.raises(ValueError, match="不能为空"):
        render_mechanical_mesh_study_setup(iter(()))


def test_render_study_setup_rejects_duplicate_level() -> None:
    plans = [("coarse", _plan()), ("coarse", _plan(global_size_mm=1.0))]
    with pytest.raises(ValueError, match="重复"):
        render_mechanical_mesh_study_setup(plans)


@pytest.mark.parametrize(
    "level",
    ["", "fine!", "coarse-1", "fine medium", "中", None, 3],
)
def test_render_study_setup_rejects_invalid_level_names(level: Any) -> None:
    with pytest.raises(ValueError, match="level"):
        render_mechanical_mesh_study_setup([(level, _plan())])


def test_render_study_setup_rejects_mixed_templates() -> None:
    plans = [
        ("coarse", _plan()),
        ("fine", _plan(template="Steady-State Thermal")),
    ]
    with pytest.raises(ValueError, match="模板"):
        render_mechanical_mesh_study_setup(plans)


def test_render_study_setup_rejects_mixed_domains() -> None:
    plans = [
        ("coarse", _plan()),
        ("fine", _plan(domain="thermal-solid")),
    ]
    with pytest.raises(ValueError, match="domain"):
        render_mechanical_mesh_study_setup(plans)


def test_render_study_setup_validates_each_plan() -> None:
    with pytest.raises(ValueError, match="growth_rate"):
        render_mechanical_mesh_study_setup([("coarse", _plan(growth_rate=0.5))])


@pytest.mark.parametrize("count", [2, 3])
def test_render_study_setup_accepts_two_or_three_levels(count: int) -> None:
    plans = _three_levels()[:count]
    script = render_mechanical_mesh_study_setup(plans)
    assert script.isascii()
    assert len(_plans_from_script(script)) == count
    ast.parse(script)


def test_render_study_setup_ascii_tokens_plans_and_retained_controls() -> None:
    plans = _three_levels()
    script = render_mechanical_mesh_study_setup(plans)

    # ASCII-only, with only @ROUND_DIR@ intentionally left for the runner.
    assert script.isascii()
    tokens = TOKEN_PATTERN.findall(script)
    assert set(tokens) == {"@ROUND_DIR@"}
    assert tokens.count("@ROUND_DIR@") == 1
    assert 'RD = os.path.normpath(r"@ROUND_DIR@")' in script

    # Retained hardening / evidence hooks.
    assert 'mesh.UseAdaptiveSizing = bool(spec.get("use_adaptive_sizing", False))' in script
    assert "ClearGeneratedData()" in script
    assert "GetVolumeMeshQualityCountFailed" in script
    assert "mesh_preview_%s.png" in script
    assert 'getattr(MeshMetricType, "None")' in script
    assert ".None" not in script

    # Removed per user request: must not be re-introduced as script defaults.
    assert "mesh_optimization" in script  # v1.2.0 opt-in switch (False by default in payloads)
    assert "target_quality" in script  # v1.2.0 opt-in switch (None/disabled by default)

    # Injected study metadata.
    assert 'DOMAIN = "structural"' in script
    assert 'TEMPLATE_NAME = "Static Structural"' in script
    assert "PLANS = [" in script

    # Python 3 syntax validity of the rendered script.
    ast.parse(script)

    payloads = _plans_from_script(script)
    assert [p["level"] for p in payloads] == ["coarse", "medium", "fine"]

    coarse, medium, fine = payloads
    assert coarse["global_size_mm"] == 3.0
    assert coarse["growth_rate"] == 1.4
    assert coarse["element_order"] == "linear"
    assert coarse["capture_curvature"] is False
    assert coarse["curvature_normal_angle_deg"] == 25.0
    assert coarse["metrics"] == ["ElementQuality", "Skewness"]
    assert coarse["node_budget"] == 12345
    assert coarse["refinements"] == [
        {
            "kind": "body",
            "size_mm": 0.8,
            "behavior": "soft",
            "body_indices": [0, 1],
            "face_ids": [],
        }
    ]

    assert medium["global_size_mm"] == 2.0
    assert medium["refinements"] == [
        {
            "kind": "face",
            "size_mm": 0.4,
            "behavior": "hard",
            "body_indices": [],
            "face_ids": [3, 7],
        }
    ]

    assert fine["global_size_mm"] == 1.0
    assert fine["capture_curvature"] is True
    assert fine["curvature_normal_angle_deg"] == 45.0
    assert fine["refinements"] == []


def test_render_study_setup_escapes_non_ascii_domain_and_template() -> None:
    plans = [
        ("coarse", _plan(domain="结构", template="Static Structural")),
        ("fine", _plan(domain="结构", template="Static Structural")),
    ]
    script = render_mechanical_mesh_study_setup(plans)
    assert script.isascii()
    assert [p["level"] for p in _plans_from_script(script)] == ["coarse", "fine"]
    assert "@ROUND_DIR@" in script
    ast.parse(script)


# ===========================================================================
# _STUDY_TEMPLATE IronPython 2.7 compile probe
# ===========================================================================


@pytest.mark.requires_ansys
@pytest.mark.skipif(
    not IRONPYTHON_IPY.is_file(), reason="IronPython ipy.exe (ANSYS v252) not installed"
)
def test_study_template_compiles_under_ironpython_27(tmp_path: Path) -> None:
    script = render_mechanical_mesh_study_setup(_three_levels())
    ast.parse(script)
    script_path = tmp_path / "rendered_study.py"
    script_path.write_text(script, encoding="ascii")
    if not str(script_path.resolve()).isascii():
        pytest.skip("temporary script path must be ASCII for the IronPython probe")
    command = [
        str(IRONPYTHON_IPY),
        "-c",
        f"compile(open({str(script_path.resolve())!r}).read(), 'mechanical_study.py', 'exec')",
    ]
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        env=dict(os.environ, PYTHONUTF8="1"),
    )
    assert proc.returncode == 0, (
        f"IronPython 2.7 compile failed rc={proc.returncode}\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )


# ===========================================================================
# read_mechanical_mesh_study_result
# ===========================================================================


def test_read_study_result_missing_file_raises_file_not_found(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="不存在"):
        read_mechanical_mesh_study_result(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        '"just a string"',
        json.dumps({"schema_version": "2.0", "plans": []}),
        json.dumps({"schema_version": "1.0"}),
        json.dumps({"schema_version": "1.0", "plans": {}}),
        json.dumps({"schema_version": "1.0", "plans": "not-a-list"}),
        json.dumps({"plans": []}),
    ],
)
def test_read_study_result_rejects_wrong_schema(tmp_path: Path, text: str) -> None:
    (tmp_path / "mesh_study_mechanical.json").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        read_mechanical_mesh_study_result(tmp_path)


def test_read_study_result_returns_parsed_json(tmp_path: Path) -> None:
    payload = {
        "schema_version": "1.0",
        "domain": "structural",
        "plans": [{"level": "coarse", "mesh": {"nodes": "10"}}],
    }
    (tmp_path / "mesh_study_mechanical.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )
    assert read_mechanical_mesh_study_result(tmp_path) == payload


# ===========================================================================
# run_mechanical_study -- fake batch only, never a real solver launch
# ===========================================================================


def _run_fake_study(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plans: list[tuple[str, MechanicalMeshPlan]],
    record_fn: Callable[[list[tuple[str, MechanicalMeshPlan]]], list[dict[str, Any]]],
    run_id: str,
    **batch_kwargs: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]], Any]:
    root = _ascii_run_root(tmp_path)
    spec = _write_structural_spec(tmp_path / "case")
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        mechanical_study,
        "run_mechanical_mesh_study_batch",
        _make_fake_batch(calls, record_fn, **batch_kwargs),
    )
    outcome = run_mechanical_study(
        spec=spec,
        plans=plans,
        plan_audits=_audits(plans),
        run_id=run_id,
        run_root=root,
        domain="structural",
        stage_name="mesh-structural-study",
        title="结构网格",
        assumptions=("offline test",),
    )
    return outcome, calls, spec


def test_run_mechanical_study_all_succeeded_in_single_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [
        ("coarse", _plan(global_size_mm=3.0)),
        ("medium", _plan(global_size_mm=2.0)),
        ("fine", _plan(global_size_mm=1.0)),
    ]
    nodes = {"coarse": 100, "medium": 300, "fine": 900}
    elements = {"coarse": 50, "medium": 150, "fine": 450}
    outcome, calls, spec = _run_fake_study(
        tmp_path,
        monkeypatch,
        plans=plans,
        record_fn=lambda items: [
            _record_for(lv, plan, nodes=nodes[lv], elements=elements[lv])
            for lv, plan in items
        ],
        run_id="studyOK",
    )
    assert len(calls) == 1
    assert calls[0]["levels"] == ["coarse", "medium", "fine"]
    assert calls[0]["geometry"] == str(spec.model_path)
    assert Path(calls[0]["run_dir"]).name == "studyOK"

    assert outcome["status"] == "succeeded"
    assert outcome["execution_mode"] == "single_session_multi_level"
    assert outcome["levels_requested"] == ["coarse", "medium", "fine"]
    assert outcome["manifest_verified"] is True
    assert outcome["manifest_stage_status"] == "succeeded"
    assert outcome["monotonic_refinement_observed"] is True
    assert outcome["error"] is None
    assert [p["level"] for p in outcome["runs"]] == ["coarse", "medium", "fine"]
    assert [r["status"] for r in outcome["runs"]] == [
        "succeeded",
        "succeeded",
        "succeeded",
    ]
    assert all(
        r["mesh_generated"] and r["controls_ok"] and r["quality_gates_passed"]
        for r in outcome["runs"]
    )
    assert [p["nodes"] for p in outcome["node_progression"]] == [100, 300, 900]
    assert [p["elements"] for p in outcome["element_progression"]] == [50, 150, 450]

    run_dir = Path(outcome["run_dir"])
    assert Path(outcome["report_path"]).is_file()
    assert Path(outcome["quality_path"]).is_file()
    assert (run_dir / "mesh_study_outcome.json").is_file()
    assert (run_dir / "mesh_study_mechanical.json").is_file()
    assert (run_dir / "input" / "model.step").is_file()
    for level in ("coarse", "medium", "fine"):
        assert (run_dir / f"mesh_preview_{level}.png").is_file()
    assert all(Path(r["preview_image_path"]).is_file() for r in outcome["runs"])

    manifest = load_manifest(run_dir)
    assert manifest.stages[0].status == StageStatus.SUCCEEDED
    assert verify_evidence_hashes(manifest, run_dir).ok is True


def test_run_mechanical_study_quality_failed_level_marks_stage_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [
        ("coarse", _plan(global_size_mm=3.0)),
        ("medium", _plan(global_size_mm=2.0)),
        ("fine", _plan(global_size_mm=1.0)),
    ]
    nodes = {"coarse": 100, "medium": 300, "fine": 900}
    elements = {"coarse": 50, "medium": 150, "fine": 450}
    skew = {"coarse": "0.1", "medium": "0.95", "fine": "0.1"}
    outcome, calls, _ = _run_fake_study(
        tmp_path,
        monkeypatch,
        plans=plans,
        record_fn=lambda items: [
            _record_for(
                lv,
                plan,
                nodes=nodes[lv],
                elements=elements[lv],
                skewness_max=skew[lv],
            )
            for lv, plan in items
        ],
        run_id="studyQF",
    )
    assert len(calls) == 1
    assert outcome["status"] == "quality_failed"
    assert outcome["manifest_stage_status"] == "failed"
    assert [r["status"] for r in outcome["runs"]] == [
        "succeeded",
        "quality_failed",
        "succeeded",
    ]
    medium = outcome["runs"][1]
    assert medium["mesh_generated"] is True
    assert medium["controls_ok"] is True
    assert medium["quality_gates_passed"] is False
    assert medium["failed_gate_count"] == 1
    assert medium["error"] is None
    assert outcome["monotonic_refinement_observed"] is True

    run_dir = Path(outcome["run_dir"])
    manifest = load_manifest(run_dir)
    assert manifest.stages[0].status == StageStatus.FAILED
    assert verify_evidence_hashes(manifest, run_dir).ok is True
    quality = json.loads((run_dir / "mesh_study_quality.json").read_text(encoding="utf-8"))
    assert quality["status"] == "quality_failed"
    assert [p["status"] for p in quality["plans"]] == [
        "succeeded",
        "quality_failed",
        "succeeded",
    ]


def test_run_mechanical_study_missing_level_result_fails_whole_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [
        ("coarse", _plan(global_size_mm=3.0)),
        ("medium", _plan(global_size_mm=2.0)),
    ]

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        return [
            _record_for(lv, plan, nodes=120, elements=60)
            for lv, plan in items
            if lv == "coarse"
        ]

    outcome, calls, _ = _run_fake_study(
        tmp_path,
        monkeypatch,
        plans=plans,
        record_fn=record_fn,
        run_id="studyMiss",
    )
    assert len(calls) == 1
    assert outcome["status"] == "failed"
    assert outcome["manifest_stage_status"] == "failed"
    assert [r["status"] for r in outcome["runs"]] == ["succeeded", "failed"]
    missing = outcome["runs"][1]
    assert missing["mesh_generated"] is False
    assert "medium" in missing["error"]
    assert "medium" in outcome["error"]
    assert outcome["monotonic_refinement_observed"] is False

    run_dir = Path(outcome["run_dir"])
    manifest = load_manifest(run_dir)
    assert manifest.stages[0].status == StageStatus.FAILED
    assert verify_evidence_hashes(manifest, run_dir).ok is True


def test_run_mechanical_study_single_level_has_no_monotonic_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [("medium", _plan(global_size_mm=2.0))]
    outcome, calls, _ = _run_fake_study(
        tmp_path,
        monkeypatch,
        plans=plans,
        record_fn=lambda items: [
            _record_for(lv, plan, nodes=250, elements=125) for lv, plan in items
        ],
        run_id="studyOne",
    )
    assert len(calls) == 1
    assert calls[0]["levels"] == ["medium"]
    assert outcome["status"] == "succeeded"
    assert outcome["levels_requested"] == ["medium"]
    assert outcome["monotonic_refinement_observed"] is None
    assert outcome["manifest_verified"] is True
    assert outcome["manifest_stage_status"] == "succeeded"
    assert len(outcome["runs"]) == 1
    assert outcome["runs"][0]["status"] == "succeeded"


def test_run_mechanical_study_adaptive_sizing_readback_mismatch_fails_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [("fine", _plan(global_size_mm=1.0))]
    outcome, calls, _ = _run_fake_study(
        tmp_path,
        monkeypatch,
        plans=plans,
        record_fn=lambda items: [
            _record_for(lv, plan, nodes=400, elements=200, adaptive="True")
            for lv, plan in items
        ],
        run_id="studyCtl",
    )
    assert len(calls) == 1
    assert outcome["status"] == "failed"
    assert outcome["manifest_stage_status"] == "failed"
    run = outcome["runs"][0]
    assert run["status"] == "failed"
    assert run["mesh_generated"] is True
    assert run["controls_ok"] is False
    assert run["quality_gates_passed"] is True
    assert "控制项" in run["error"]
    assert "fine" in outcome["error"]

    run_dir = Path(outcome["run_dir"])
    manifest = load_manifest(run_dir)
    assert manifest.stages[0].status == StageStatus.FAILED
    assert verify_evidence_hashes(manifest, run_dir).ok is True
    quality = json.loads((run_dir / "mesh_study_quality.json").read_text(encoding="utf-8"))
    controls = quality["plans"][0]["applied_controls"]
    assert controls["use_adaptive_sizing_ok"] is False
    assert controls["readback_use_adaptive_sizing"] == "True"
    assert controls["all_ok"] is False
