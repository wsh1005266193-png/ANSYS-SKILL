"""Offline regression tests for the mesh/post/runtime audit fixes."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np
import pytest
import yaml

from cae_auto.ansys.runtime import SolverBusyError, SolverLease
from cae_auto.meshing import cli as mesh_cli
from cae_auto.meshing.backends import mechanical_study
from cae_auto.meshing.backends.mechanical_mesh import (
    MechanicalMeshPlan,
    applied_control_checks,
)
from cae_auto.meshing.backends.mechanical_study import run_mechanical_study
from cae_auto.meshing.common import report as report_mod
from cae_auto.meshing.common import run_support
from cae_auto.meshing.common.defaults import (
    MeshDefaultsError,
    defaults_path,
    load_mesh_defaults,
    structural_defaults,
    thermal_fluid_defaults,
    thermal_solid_defaults,
)
from cae_auto.meshing.common.quality import (
    mechanical_metric_errors,
    normalize_mechanical_metrics,
)
from cae_auto.meshing.common.run_support import discard_partial_run_dir
from cae_auto.meshing.common.sizing import scale_sizes_for_level
from cae_auto.meshing.common.yaml_io import DuplicateKeyError, load_yaml_mapping
from cae_auto.meshing.structural import runner as structural_runner
from cae_auto.meshing.structural.contract import load_structural_spec
from cae_auto.post.rst_reader import (
    STRESS_COMPONENT_LABELS,
    RstFieldError,
    summarize_element_stress,
    summarize_nodal_stress,
)
from cae_auto.run_manifest import ManifestValidationError, verify_evidence_hashes


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ascii_root(tmp_path: Path) -> Path:
    if not str(tmp_path.resolve()).isascii():
        pytest.skip("run_root must be an ASCII path on this platform")
    return tmp_path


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


_ORDER_DISPLAY = {
    "quadratic": "Quadratic",
    "linear": "Linear",
    "program_controlled": "ProgramControlled",
}


def _passing_metrics() -> dict[str, dict[str, Any]]:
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
            "maximum": "0.1",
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
    metrics: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    order = _ORDER_DISPLAY[plan.element_order]
    return {
        "level": level,
        "requested": {},
        "errors": [],
        "applied_global": {
            "element_size": f"{plan.global_size_mm} [mm]",
            "element_order": order,
            "use_adaptive_sizing": "False",
            "capture_curvature": str(bool(plan.capture_curvature)),
            "curvature_normal_angle": (
                f"{plan.curvature_normal_angle_deg} [deg]"
                if plan.capture_curvature
                else None
            ),
            "growth_rate": str(plan.growth_rate),
        },
        "controls": [],
        "mesh": {
            "nodes": str(nodes),
            "elements": str(elements),
            "element_order": order,
            "element_size": f"{plan.global_size_mm} [mm]",
        },
        "metrics": metrics if metrics is not None else _passing_metrics(),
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


class _FakeBatch:
    def __init__(
        self,
        *,
        done: bool = True,
        returncode: int = 0,
        timed_out: bool = False,
        failed_marker: bool = False,
    ) -> None:
        self.done = bool(done)
        self.returncode = int(returncode)
        self.timed_out = bool(timed_out)
        self.failed_marker = bool(failed_marker)

    def to_json(self) -> str:
        return json.dumps(
            {
                "returncode": self.returncode,
                "done": self.done,
                "timed_out": self.timed_out,
                "failed_marker": self.failed_marker,
                "duration_s": 0.1,
            }
        )


def _install_study_batch(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[dict[str, Any]],
    record_fn: Callable[[list[tuple[str, MechanicalMeshPlan]]], list[dict[str, Any]]],
    *,
    done: bool = True,
    returncode: int = 0,
    timed_out: bool = False,
    failed_marker: bool = False,
) -> None:
    def fake_study_batch(
        run_dir: Any,
        *,
        geometry_file: Any,
        plans: Any,
        timeout_s: int = 900,
        setup_timeout_s: int = 600,
    ) -> Any:
        items = list(plans)
        calls.append({"run_dir": str(run_dir), "levels": [lv for lv, _ in items]})
        rd = Path(run_dir)
        (rd / "input").mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(geometry_file), rd / "input" / Path(geometry_file).name)
        records = record_fn(items)
        (rd / "mesh_study_mechanical.json").write_text(
            json.dumps({"schema_version": "1.0", "plans": records}), encoding="utf-8"
        )
        for lv, _ in items:
            (rd / f"mesh_preview_{lv}.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (rd / "mech_status.txt").write_text("FAIL" if failed_marker else "OK", encoding="utf-8")
        if done:
            (rd / "DONE").write_text("ok", encoding="utf-8")
        if failed_marker:
            (rd / "FAILED").write_text("failed", encoding="utf-8")
        (rd / "journal.wbjn").write_text("# fake journal", encoding="utf-8")
        (rd / "journal_log.txt").write_text("fake log", encoding="utf-8")
        (rd / "mech_setup.py").write_text("# fake setup", encoding="utf-8")
        return _FakeBatch(
            done=done,
            returncode=returncode,
            timed_out=timed_out,
            failed_marker=failed_marker,
        )

    monkeypatch.setattr(mechanical_study, "run_mechanical_mesh_study_batch", fake_study_batch)


def _run_study(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plans: list[tuple[str, MechanicalMeshPlan]] | None = None,
    record_fn: Callable[[list[tuple[str, MechanicalMeshPlan]]], list[dict[str, Any]]] | None = None,
    run_id: str = "studyAudit",
    **batch_kwargs: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]], Any]:
    root = _ascii_root(tmp_path)
    spec = _write_structural_spec(tmp_path / "specs", case_id="case_study")
    plans = plans or [("medium", _plan())]
    if record_fn is None:
        def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
            return [
                _record_for(lv, plan, nodes=100 * (index + 1), elements=50 * (index + 1))
                for index, (lv, plan) in enumerate(items)
            ]
    calls: list[dict[str, Any]] = []
    _install_study_batch(monkeypatch, calls, record_fn, **batch_kwargs)
    outcome = run_mechanical_study(
        spec=spec,
        plans=plans,
        plan_audits=_audits(plans),
        run_id=run_id,
        run_root=root,
        domain="structural",
        stage_name="mesh-structural-study",
        title="结构网格",
        assumptions=("offline audit test",),
    )
    return outcome, calls, spec


def _install_single_batch(
    monkeypatch: pytest.MonkeyPatch,
    record_factory: Callable[[MechanicalMeshPlan], dict[str, Any]],
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_batch(
        run_dir: Any,
        *,
        geometry_file: Any,
        plan: MechanicalMeshPlan,
        timeout_s: int = 900,
        setup_timeout_s: int = 600,
    ) -> Any:
        calls.append({"run_dir": str(run_dir), "plan": plan})
        rd = Path(run_dir)
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "input").mkdir(exist_ok=True)
        shutil.copy2(Path(geometry_file), rd / "input" / Path(geometry_file).name)
        rec = record_factory(plan)
        rec["schema_version"] = "1.0"
        (rd / "mesh_mechanical_result.json").write_text(json.dumps(rec), encoding="utf-8")
        (rd / "mesh_preview.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
        (rd / "mech_status.txt").write_text("OK", encoding="utf-8")
        (rd / "DONE").write_text("ok", encoding="utf-8")
        (rd / "journal.wbjn").write_text("# fake journal", encoding="utf-8")
        (rd / "journal_log.txt").write_text("fake log", encoding="utf-8")
        (rd / "mech_setup.py").write_text("# fake setup", encoding="utf-8")
        return _FakeBatch(done=True, returncode=0)

    monkeypatch.setattr(structural_runner, "run_mechanical_mesh_batch", fake_batch)
    return calls


def _run_single_structural(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    record_factory: Callable[[MechanicalMeshPlan], dict[str, Any]],
    *,
    run_id: str = "runSingle",
) -> tuple[dict[str, Any], list[dict[str, Any]], Any]:
    root = _ascii_root(tmp_path)
    spec = _write_structural_spec(tmp_path / "specs", case_id="case_single")
    calls = _install_single_batch(monkeypatch, record_factory)
    outcome = structural_runner.run_structural_mesh(
        spec.source_path, run_id=run_id, run_root=root
    )
    return outcome, calls, spec


# ===========================================================================
# H-09: multi-level study honors transport_ok
# ===========================================================================


@pytest.mark.parametrize(
    "batch_kwargs",
    [
        {"returncode": 1},
        {"failed_marker": True},
        {"timed_out": True},
        {"done": False},
    ],
)
def test_mechanical_study_transport_failure_never_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, batch_kwargs: dict[str, Any]
) -> None:
    plans = [
        ("coarse", _plan(global_size_mm=3.0)),
        ("medium", _plan(global_size_mm=2.0)),
        ("fine", _plan(global_size_mm=1.0)),
    ]
    nodes = {"coarse": 100, "medium": 300, "fine": 900}
    elements = {"coarse": 50, "medium": 150, "fine": 450}

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        return [
            _record_for(lv, plan, nodes=nodes[lv], elements=elements[lv])
            for lv, plan in items
        ]

    outcome, calls, _ = _run_study(
        tmp_path,
        monkeypatch,
        plans=plans,
        record_fn=record_fn,
        run_id="studyTransport",
        **batch_kwargs,
    )
    assert len(calls) == 1
    assert outcome["status"] == "failed"
    assert outcome["transport_ok"] is False
    assert all(r["status"] == "failed" for r in outcome["runs"])
    assert "Workbench 批处理失败" in outcome["error"]
    assert outcome["manifest_verified"] is True
    assert outcome["manifest_stage_status"] == (
        "timed_out" if batch_kwargs.get("timed_out") else "failed"
    )
    saved = json.loads(
        (Path(outcome["run_dir"]) / "mesh_study_outcome.json").read_text(encoding="utf-8")
    )
    assert saved["status"] == "failed"
    assert saved["transport_ok"] is False


# ===========================================================================
# H-14: rst_reader honors caller component_order
# ===========================================================================


def _permuted_columns(canonical: np.ndarray, order: Sequence[str]) -> np.ndarray:
    canonical_index = {label: index for index, label in enumerate(STRESS_COMPONENT_LABELS)}
    return canonical[:, [canonical_index[label] for label in order]]


_PERMUTED_ORDER = ("SXY", "SZ", "SY", "SXZ", "SX", "SYZ")


def test_rst_reader_nodal_stress_honors_component_order() -> None:
    nodes = np.array([1, 2, 3], dtype=np.int32)
    canonical = np.array(
        [
            [100.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            [0.0, 0.0, 0.0, 40.0, 0.0, 0.0],
            [10.0, 20.0, 30.0, 4.0, 5.0, 6.0],
        ]
    )
    baseline = summarize_nodal_stress(nodes, canonical)
    permuted = _permuted_columns(canonical, _PERMUTED_ORDER)
    out = summarize_nodal_stress(nodes, permuted, component_order=_PERMUTED_ORDER)
    assert out["component_order"] == list(_PERMUTED_ORDER)
    assert out["max_equivalent_stress"] == pytest.approx(baseline["max_equivalent_stress"])
    assert out["min_equivalent_stress"] == pytest.approx(baseline["min_equivalent_stress"])
    assert out["max_location"] == baseline["max_location"]
    assert out["min_location"] == baseline["min_location"]
    assert out["valid_samples"] == baseline["valid_samples"]


def test_rst_reader_element_stress_honors_component_order() -> None:
    elem_ids = np.array([11, 22, 33], dtype=np.int32)
    blocks = [
        np.array(
            [
                [100.0, 0.0, 0.0, 0.0, 0.0, 0.0],
                [0.0, 0.0, 0.0, 40.0, 0.0, 0.0],
            ]
        ),
        np.full((2, 6), np.nan),
        np.array(
            [
                [10.0, 20.0, 30.0, 4.0, 5.0, 6.0],
                [np.nan, 0.0, 0.0, 0.0, 0.0, 0.0],
            ]
        ),
    ]
    nodes = [np.array([101, 102]), np.array([201, 202]), np.array([301, 302])]
    baseline = summarize_element_stress(elem_ids, blocks, nodes)
    permuted_blocks = [_permuted_columns(block, _PERMUTED_ORDER) for block in blocks]
    out = summarize_element_stress(
        elem_ids, permuted_blocks, nodes, component_order=_PERMUTED_ORDER
    )
    assert out["component_order"] == list(_PERMUTED_ORDER)
    assert out["max_equivalent_stress"] == pytest.approx(baseline["max_equivalent_stress"])
    assert out["min_equivalent_stress"] == pytest.approx(baseline["min_equivalent_stress"])
    assert out["max_location"] == baseline["max_location"]
    assert out["min_location"] == baseline["min_location"]
    assert out["valid_samples"] == baseline["valid_samples"]
    assert out["elements_with_valid_stress"] == baseline["elements_with_valid_stress"]


def test_rst_reader_component_order_validation() -> None:
    nodes = np.array([1, 2], dtype=np.int32)
    comps = np.array([[10.0, 20.0, 30.0, 4.0, 5.0, 6.0], [0.0] * 6])
    with pytest.raises(RstFieldError, match="missing required"):
        summarize_nodal_stress(nodes, comps, component_order=["SX", "SY"])
    with pytest.raises(ValueError, match="unknown"):
        summarize_nodal_stress(
            nodes, comps, component_order=["SX", "SY", "SZ", "SXY", "SYZ", "BAD"]
        )
    with pytest.raises(ValueError, match="duplicate"):
        summarize_nodal_stress(
            nodes, comps, component_order=["SX", "SY", "SZ", "SXY", "SYZ", "SX"]
        )
    with pytest.raises(ValueError, match="component_order"):
        summarize_nodal_stress(nodes, comps, component_order="SX,SY,SZ,SXY,SYZ,SXZ")
    blocks = [np.zeros((2, 6))]
    with pytest.raises(RstFieldError, match="missing required"):
        summarize_element_stress(
            np.array([1], dtype=np.int32), blocks, [nodes], component_order=["SX", "SY"]
        )
    with pytest.raises(ValueError, match="unknown"):
        summarize_element_stress(
            np.array([1], dtype=np.int32),
            blocks,
            [nodes],
            component_order=["SX", "SY", "SZ", "SXY", "SYZ", "BAD"],
        )


def test_rst_reader_default_component_order_remains_canonical() -> None:
    nodes = np.array([1, 2], dtype=np.int32)
    comps = np.array([[10.0, 20.0, 30.0, 4.0, 5.0, 6.0], [0.0] * 6])
    out = summarize_nodal_stress(nodes, comps)
    assert out["component_order"] == list(STRESS_COMPONENT_LABELS)


# ===========================================================================
# H-11: SolverLease corrupt-lock recovery and release robustness
# ===========================================================================


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b'{"holder": "half", "pid":',
        b"\xff\xfe\x00",
        b"[]",
        b'{"pid": 123}',
    ],
)
def test_solver_lease_reclaims_old_corrupt_lock(tmp_path: Path, content: bytes) -> None:
    lock = tmp_path / "solver.lock"
    lock.write_bytes(content)
    old = time.time() - 700.0
    os.utime(lock, (old, old))
    lease = SolverLease(
        "fresh", lock_path=lock, timeout_s=0.3, poll_s=0.01, corrupt_stale_s=600.0
    )
    lease.acquire()
    try:
        payload = json.loads(lock.read_text(encoding="utf-8"))
        assert payload["holder"] == "fresh"
        assert payload["token"] == lease.token
    finally:
        lease.release()
    assert not lock.exists()


def test_solver_lease_keeps_fresh_corrupt_lock(tmp_path: Path) -> None:
    lock = tmp_path / "solver.lock"
    content = b'{"holder": "half", "pid":'
    lock.write_bytes(content)
    with pytest.raises(SolverBusyError, match="占用者"):
        SolverLease(
            "waiter", lock_path=lock, timeout_s=0.05, poll_s=0.01, corrupt_stale_s=600.0
        ).acquire()
    assert lock.read_bytes() == content


def test_solver_lease_release_tolerates_malformed_lock(tmp_path: Path) -> None:
    lock = tmp_path / "solver.lock"
    lease = SolverLease("owner", lock_path=lock, timeout_s=0.2, poll_s=0.01)
    lease.acquire()
    lock.write_text("{truncated", encoding="utf-8")
    lease.release()  # must not raise
    assert lease._owned is False
    assert lock.read_text(encoding="utf-8") == "{truncated"

    lock2 = tmp_path / "solver2.lock"
    lease2 = SolverLease("owner", lock_path=lock2, timeout_s=0.2, poll_s=0.01)
    lease2.acquire()
    lock2.write_bytes(b"\xff\xfe")
    lease2.release()  # non-UTF8 must not raise either
    assert lock2.read_bytes() == b"\xff\xfe"


def test_solver_lease_release_does_not_mask_with_block_exception(tmp_path: Path) -> None:
    lock = tmp_path / "solver.lock"
    lease = SolverLease("owner", lock_path=lock, timeout_s=0.2, poll_s=0.01)
    with pytest.raises(RuntimeError, match="original failure"):
        with lease:
            lock.write_text("{broken", encoding="utf-8")
            raise RuntimeError("original failure")
    assert lease._owned is False
    assert lock.read_text(encoding="utf-8") == "{broken"


def test_solver_lease_rejects_invalid_corrupt_stale_threshold(tmp_path: Path) -> None:
    lock = tmp_path / "solver.lock"
    for bad in (-1, True, float("nan"), float("inf"), "600"):
        with pytest.raises(ValueError, match="corrupt_stale_s"):
            SolverLease("owner", lock_path=lock, corrupt_stale_s=bad)  # type: ignore[arg-type]


# ===========================================================================
# M-05 / M-09: manifest verification and finalize failures fail closed
# ===========================================================================


class _FakeCheck:
    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "stage_evidence",
            "owner": "mesh-structural",
            "path": "mesh_mechanical_result.json",
            "ok": False,
            "issue": "hash_mismatch",
        }


class _FakeVerification:
    ok = False
    checks = (_FakeCheck(),)
    failures = (_FakeCheck(),)


def test_manifest_verification_failure_downgrades_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        run_support,
        "verify_evidence_hashes",
        lambda manifest, run_dir: _FakeVerification(),
    )
    outcome, _, _ = _run_single_structural(
        tmp_path,
        monkeypatch,
        lambda plan: _record_for("medium", plan, nodes=200, elements=100),
    )
    assert outcome["status"] == "failed"
    assert outcome["manifest_verified"] is False
    assert outcome["metrics"] == {}
    assert outcome["quality_gates_passed"] is False
    assert "RunManifest" in outcome["error"]
    saved = json.loads(
        (Path(outcome["run_dir"]) / "mesh_outcome.json").read_text(encoding="utf-8")
    )
    assert saved["status"] == "failed"
    assert saved["manifest_verified"] is False
    assert saved["metrics"] == {}


def test_structural_runner_manifest_finalize_error_writes_failed_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def bad_finalize(*args: Any, **kwargs: Any) -> Any:
        raise ManifestValidationError("manifest boom")

    monkeypatch.setattr(structural_runner, "finalize_manifest", bad_finalize)
    outcome, _, _ = _run_single_structural(
        tmp_path,
        monkeypatch,
        lambda plan: _record_for("medium", plan, nodes=200, elements=100),
    )
    assert outcome["status"] == "failed"
    assert outcome["manifest_verified"] is False
    assert outcome["metrics"] == {}
    assert "manifest boom" in outcome["error"]
    saved = json.loads(
        (Path(outcome["run_dir"]) / "mesh_outcome.json").read_text(encoding="utf-8")
    )
    assert saved["status"] == "failed"


def test_mechanical_study_manifest_finalize_error_writes_failed_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [("medium", _plan())]
    root = _ascii_root(tmp_path)
    spec = _write_structural_spec(tmp_path / "specs", case_id="case_study_fin")
    calls: list[dict[str, Any]] = []
    _install_study_batch(
        monkeypatch,
        calls,
        lambda items: [
            _record_for(lv, plan, nodes=100, elements=50) for lv, plan in items
        ],
    )

    def bad_finalize(*args: Any, **kwargs: Any) -> Any:
        raise ManifestValidationError("study manifest boom")

    monkeypatch.setattr(mechanical_study, "finalize_manifest", bad_finalize)
    outcome = run_mechanical_study(
        spec=spec,
        plans=plans,
        plan_audits=_audits(plans),
        run_id="studyFinErr",
        run_root=root,
        domain="structural",
        stage_name="mesh-structural-study",
        title="结构网格",
        assumptions=("offline audit test",),
    )
    assert outcome["status"] == "failed"
    assert outcome["manifest_verified"] is False
    assert "study manifest boom" in outcome["error"]
    saved = json.loads(
        (Path(outcome["run_dir"]) / "mesh_study_outcome.json").read_text(encoding="utf-8")
    )
    assert saved["status"] == "failed"


def _ns(**overrides: Any) -> argparse.Namespace:
    values: dict[str, Any] = {
        "command": "mesh-structural",
        "spec_yaml": "spec.yaml",
        "run_id": "run1",
        "run_root": "runs",
        "level": None,
        "all_levels": False,
        "timeout_s": 10,
        "setup_timeout_s": 5,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def test_dispatch_mesh_rejects_level_with_all_levels(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    called: list[Any] = []
    monkeypatch.setattr(
        structural_runner, "run_structural_study", lambda *a, **k: called.append((a, k))
    )
    code = mesh_cli.dispatch_mesh_command(_ns(level="fine", all_levels=True))
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected"
    assert "--all-levels" in payload["error"]
    assert called == []


def test_dispatch_mesh_defaults_level_to_medium(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_mesh(
        spec: Any, *, run_id: str, run_root: Any, level: str, timeout_s: int, setup_timeout_s: int
    ) -> dict[str, Any]:
        captured["level"] = level
        return {"status": "succeeded"}

    monkeypatch.setattr(structural_runner, "run_structural_mesh", fake_mesh)
    code = mesh_cli.dispatch_mesh_command(_ns(level=None, all_levels=False))
    assert code == 0
    assert captured["level"] == "medium"


@pytest.mark.parametrize(
    "exc_type", [ManifestValidationError, SolverBusyError, TimeoutError]
)
def test_dispatch_mesh_runtime_failure_returns_1(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc_type: type[BaseException],
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise exc_type("runtime exploded")

    monkeypatch.setattr(structural_runner, "run_structural_study", boom)
    code = mesh_cli.dispatch_mesh_command(_ns(level=None, all_levels=True))
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert "runtime exploded" in payload["error"]


def test_dispatch_mesh_input_validation_error_returns_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise ValueError("bad spec")

    monkeypatch.setattr(structural_runner, "run_structural_study", boom)
    code = mesh_cli.dispatch_mesh_command(_ns(level=None, all_levels=True))
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected"
    assert "bad spec" in payload["error"]


# ===========================================================================
# M-10: run directory rollback on lease/startup failure
# ===========================================================================


def test_structural_runner_rolls_back_partial_run_dir_on_lease_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_root(tmp_path)
    spec = _write_structural_spec(tmp_path / "specs_busy", case_id="case_busy")

    def busy_batch(run_dir: Any, **kwargs: Any) -> Any:
        rd = Path(run_dir)
        (rd / "input").mkdir(parents=True, exist_ok=True)
        (rd / "mech_setup.py").write_text("# staged", encoding="ascii")
        (rd / "journal.wbjn").write_text("# staged", encoding="ascii")
        raise SolverBusyError("lease busy")

    monkeypatch.setattr(structural_runner, "run_mechanical_mesh_batch", busy_batch)
    with pytest.raises(SolverBusyError, match="lease busy"):
        structural_runner.run_structural_mesh(
            spec.source_path, run_id="busy01", run_root=root
        )
    assert not (root / "case_busy" / "busy01").exists()


def test_study_rolls_back_partial_run_dir_on_lease_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_root(tmp_path)
    spec = _write_structural_spec(tmp_path / "specs_busy2", case_id="case_busy2")
    plans = [("medium", _plan())]

    def busy_batch(run_dir: Any, **kwargs: Any) -> Any:
        rd = Path(run_dir)
        (rd / "input").mkdir(parents=True, exist_ok=True)
        (rd / "mech_setup.py").write_text("# staged", encoding="ascii")
        (rd / "journal.wbjn").write_text("# staged", encoding="ascii")
        raise SolverBusyError("study lease busy")

    monkeypatch.setattr(mechanical_study, "run_mechanical_mesh_study_batch", busy_batch)
    with pytest.raises(SolverBusyError, match="study lease busy"):
        run_mechanical_study(
            spec=spec,
            plans=plans,
            plan_audits=_audits(plans),
            run_id="busy02",
            run_root=root,
            domain="structural",
            stage_name="mesh-structural-study",
            title="结构网格",
            assumptions=("offline audit test",),
        )
    assert not (root / "case_busy2" / "busy02").exists()


def test_discard_partial_run_dir_preserves_real_evidence(tmp_path: Path) -> None:
    staged = tmp_path / "staged"
    (staged / "input").mkdir(parents=True)
    (staged / "mech_setup.py").write_text("# staged", encoding="ascii")
    (staged / "journal.wbjn").write_text("# staged", encoding="ascii")
    assert discard_partial_run_dir(staged) is True
    assert not staged.exists()

    real_evidence = tmp_path / "ran"
    (real_evidence / "input").mkdir(parents=True)
    (real_evidence / "mech_setup.py").write_text("# ran", encoding="ascii")
    (real_evidence / "journal.wbjn").write_text("# ran", encoding="ascii")
    (real_evidence / "DONE").write_text("ok", encoding="ascii")
    assert discard_partial_run_dir(real_evidence) is False
    assert (real_evidence / "DONE").is_file()
    assert discard_partial_run_dir(tmp_path / "missing") is False


# ===========================================================================
# M-11: metric computation/read errors fail closed and are surfaced
# ===========================================================================


def test_normalize_mechanical_metrics_error_record_is_fail_closed() -> None:
    raw = {
        "ElementQuality": {
            "metric": "ElementQuality",
            "minimum": "0.9",
            "maximum": "1.0",
            "average": "0.95",
            "standard_deviation": "0.01",
            "error": "RuntimeError('read boom')",
        }
    }
    normalized = normalize_mechanical_metrics(raw)
    assert normalized["ElementQuality"] == {
        "minimum": None,
        "maximum": None,
        "average": None,
        "standard_deviation": None,
    }
    assert mechanical_metric_errors(raw) == {"ElementQuality": "RuntimeError('read boom')"}


def test_mechanical_study_compute_metrics_warning_fails_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [("medium", _plan())]

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        recs = [_record_for(lv, plan, nodes=100, elements=50) for lv, plan in items]
        recs[0]["compute_metrics_warning"] = "RuntimeError('compute boom')"
        return recs

    outcome, _, _ = _run_study(
        tmp_path, monkeypatch, plans=plans, record_fn=record_fn, run_id="studyMetricWarn"
    )
    assert outcome["status"] == "failed"
    run = outcome["runs"][0]
    assert run["status"] == "failed"
    assert run["metrics"] == {}
    assert run["quality_gates_passed"] is False
    assert "ComputeMeshQualityMetrics" in run["metric_error"]
    assert "ComputeMeshQualityMetrics" in run["error"]
    run_dir = Path(outcome["run_dir"])
    audit = json.loads((run_dir / "mesh_study_quality.json").read_text(encoding="utf-8"))
    assert audit["plans"][0]["metric_error"]
    assert audit["plans"][0]["compute_metrics_warning"] == "RuntimeError('compute boom')"
    assert audit["plans"][0]["mechanical_raw_readback"]["compute_metrics_warning"] == (
        "RuntimeError('compute boom')"
    )
    report = (run_dir / "mesh_study_report.md").read_text(encoding="utf-8")
    assert "质量指标错误" in report
    assert "ComputeMeshQualityMetrics" in report


def test_mechanical_study_metric_read_error_fails_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [("medium", _plan())]

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        recs = [_record_for(lv, plan, nodes=100, elements=50) for lv, plan in items]
        recs[0]["metrics"]["ElementQuality"]["error"] = "read boom"
        return recs

    outcome, _, _ = _run_study(
        tmp_path, monkeypatch, plans=plans, record_fn=record_fn, run_id="studyMetricErr"
    )
    assert outcome["status"] == "failed"
    run = outcome["runs"][0]
    assert run["status"] == "failed"
    assert run["metrics"] == {}
    assert "ElementQuality" in run["metric_error"]
    assert "ElementQuality" in run["error"]
    audit = json.loads(
        (Path(outcome["run_dir"]) / "mesh_study_quality.json").read_text(encoding="utf-8")
    )
    assert audit["plans"][0]["metric_errors"] == {"ElementQuality": "read boom"}


def test_structural_runner_compute_metrics_warning_fails_and_clears_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def record_factory(plan: MechanicalMeshPlan) -> dict[str, Any]:
        rec = _record_for("medium", plan, nodes=200, elements=100)
        rec["compute_metrics_warning"] = "RuntimeError('compute boom')"
        return rec

    outcome, _, _ = _run_single_structural(tmp_path, monkeypatch, record_factory)
    assert outcome["status"] == "failed"
    assert outcome["metrics"] == {}
    assert outcome["quality_gates_passed"] is False
    assert "ComputeMeshQualityMetrics" in outcome["metric_error"]
    assert "ComputeMeshQualityMetrics" in outcome["error"]
    assert outcome["manifest_verified"] is True
    assert outcome["manifest_stage_status"] == "failed"
    run_dir = Path(outcome["run_dir"])
    report = (run_dir / "mesh_report.md").read_text(encoding="utf-8")
    assert "质量指标错误" in report
    assert "ComputeMeshQualityMetrics" in report
    audit = json.loads((run_dir / "mesh_quality.json").read_text(encoding="utf-8"))
    assert audit["metric_error"]
    assert audit["compute_metrics_warning"] == "RuntimeError('compute boom')"


# ===========================================================================
# M-12: YAML merge keys
# ===========================================================================


def test_load_yaml_mapping_expands_merge_key(tmp_path: Path) -> None:
    target = tmp_path / "merge.yaml"
    target.write_text(
        "defaults: &d\n  a: 1\n  b: 2\n"
        "child:\n  <<: *d\n  c: 3\n",
        encoding="utf-8",
    )
    loaded = load_yaml_mapping(target)
    assert loaded["child"] == {"a": 1, "b": 2, "c": 3}


def test_load_yaml_mapping_merge_explicit_override_and_sequence(tmp_path: Path) -> None:
    target = tmp_path / "merge_override.yaml"
    target.write_text(
        "defaults: &d\n  a: 1\n  b: 2\n"
        "child:\n  <<: *d\n  b: 20\n"
        "first: &f\n  x: 1\n  y: 1\n"
        "second: &s\n  x: 2\n  z: 2\n"
        "combined:\n  <<: [*f, *s]\n",
        encoding="utf-8",
    )
    loaded = load_yaml_mapping(target)
    assert loaded["child"] == {"a": 1, "b": 20}
    assert loaded["combined"] == {"x": 1, "y": 1, "z": 2}


def test_load_yaml_mapping_merge_still_rejects_duplicate_explicit_key(tmp_path: Path) -> None:
    target = tmp_path / "merge_dup.yaml"
    target.write_text(
        "defaults: &d\n  a: 1\n"
        "child:\n  <<: *d\n  k: 1\n  k: 2\n",
        encoding="utf-8",
    )
    with pytest.raises(DuplicateKeyError) as exc_info:
        load_yaml_mapping(target)
    assert "k" in str(exc_info.value)


def test_load_yaml_mapping_duplicate_keys_in_anchor_rejected(tmp_path: Path) -> None:
    target = tmp_path / "merge_anchor_dup.yaml"
    target.write_text(
        "defaults: &d\n  a: 1\n  a: 2\n"
        "child:\n  <<: *d\n",
        encoding="utf-8",
    )
    with pytest.raises(DuplicateKeyError):
        load_yaml_mapping(target)


# ===========================================================================
# L-12: sizing, defaults isolation, monotonic strictness, report rows
# ===========================================================================


@pytest.mark.parametrize(
    "bad_base", [0, 0.0, -1, True, False, float("nan"), float("inf"), "4.0", None]
)
def test_scale_sizes_for_level_rejects_invalid_base_size(bad_base: Any) -> None:
    with pytest.raises(ValueError, match="base_global_size_mm"):
        scale_sizes_for_level(bad_base, [1.0], level="coarse", refinement_factor=1.4)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_value", [0, 0.0, -0.5, True, False, float("nan"), float("inf"), "1.0", None]
)
def test_scale_sizes_for_level_rejects_invalid_refinement_size(bad_value: Any) -> None:
    with pytest.raises(ValueError, match=r"refinement_sizes_mm\[1\]"):
        scale_sizes_for_level(
            4.0, [1.0, bad_value], level="coarse", refinement_factor=1.4  # type: ignore[list-item]
        )


def test_scale_sizes_for_level_rejects_non_iterable_refinements() -> None:
    with pytest.raises(ValueError, match="refinement_sizes_mm"):
        scale_sizes_for_level(4.0, 1.0, level="coarse", refinement_factor=1.4)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="refinement_sizes_mm"):
        scale_sizes_for_level(4.0, "1.0", level="coarse", refinement_factor=1.4)  # type: ignore[arg-type]


def test_defaults_domain_accessors_ignore_other_sections_invalid(tmp_path: Path) -> None:
    raw = yaml.safe_load(defaults_path().read_text(encoding="utf-8-sig"))
    raw["thermal"]["fluid"]["quality_limits"]["min_orthogonal_quality"] = "broken"
    target = tmp_path / "broken_fluid.yaml"
    target.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True), encoding="utf-8")
    with pytest.raises(MeshDefaultsError):
        load_mesh_defaults(target)
    with pytest.raises(MeshDefaultsError):
        thermal_fluid_defaults(target)
    assert structural_defaults(target) == structural_defaults()
    assert thermal_solid_defaults(target) == thermal_solid_defaults()

    raw2 = yaml.safe_load(defaults_path().read_text(encoding="utf-8-sig"))
    raw2["structural"]["quality_gates"]["require_mesh_nonempty"] = "not-bool"
    target2 = tmp_path / "broken_structural.yaml"
    target2.write_text(yaml.safe_dump(raw2, sort_keys=False, allow_unicode=True), encoding="utf-8")
    with pytest.raises(MeshDefaultsError):
        load_mesh_defaults(target2)
    with pytest.raises(MeshDefaultsError):
        structural_defaults(target2)
    assert thermal_solid_defaults(target2) == thermal_solid_defaults()


def test_mechanical_study_monotonic_requires_strict_node_increase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [
        ("coarse", _plan(global_size_mm=3.0)),
        ("medium", _plan(global_size_mm=2.0)),
        ("fine", _plan(global_size_mm=1.0)),
    ]

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        return [_record_for(lv, plan, nodes=100, elements=50) for lv, plan in items]

    outcome, _, _ = _run_study(
        tmp_path, monkeypatch, plans=plans, record_fn=record_fn, run_id="studyEqualNodes"
    )
    assert outcome["status"] == "succeeded"
    assert outcome["monotonic_refinement_observed"] is False


def test_applied_control_checks_split_element_order_flags() -> None:
    plan = _plan()
    result = _record_for("medium", plan, nodes=100, elements=50)
    result["applied_global"]["element_order"] = "Linear"
    checks = applied_control_checks(plan, result)
    assert checks["element_order_setting_ok"] is False
    assert checks["element_order_mesh_ok"] is True
    assert checks["element_order_ok"] is False
    assert checks["all_ok"] is False

    plan2 = _plan()
    result2 = _record_for("medium", plan2, nodes=100, elements=50)
    result2["mesh"]["element_order"] = "Linear"
    checks2 = applied_control_checks(plan2, result2)
    assert checks2["element_order_setting_ok"] is True
    assert checks2["element_order_mesh_ok"] is False
    assert checks2["element_order_ok"] is False
    assert checks2["all_ok"] is False


def test_report_rows_include_adaptive_sizing_and_separate_order_flags() -> None:
    controls = {
        "global_size_ok": True,
        "requested_global_size_mm": 2.0,
        "readback_global_size_mm": 2.0,
        "use_adaptive_sizing_ok": False,
        "readback_use_adaptive_sizing": "True",
        "element_order_ok": False,
        "element_order_setting_ok": True,
        "element_order_mesh_ok": False,
        "requested_element_order": "quadratic",
        "readback_element_order": "Quadratic",
        "readback_mesh_element_order": "Linear",
        "all_ok": False,
    }
    rows = {name: (expected, actual, ok) for name, expected, actual, ok in report_mod._control_rows(controls)}
    assert rows["UseAdaptiveSizing"] == ("False", "True", False)
    assert rows["单元阶次（设置回读）"][2] is True
    assert rows["单元阶次（GenerateMesh 后）"][2] is False
    report = report_mod.render_mesh_report(
        title="t",
        run_info={},
        sizing={},
        applied_controls=controls,
        mesh_stats={},
        metrics={},
        quality={"passed": False, "failed_count": 0, "checks": []},
        assumptions=(),
    )
    assert "UseAdaptiveSizing" in report


# ===========================================================================
# P2 cleanup regression tests (2026-12-25 meshing review)
# ===========================================================================


def test_run_support_and_dead_meshing_helpers_are_removed() -> None:
    from cae_auto.meshing.backends import mechanical_study
    from cae_auto.meshing.thermal import contract as thermal_contract

    assert not hasattr(run_support, "DEFAULT_RUN_ROOT")
    assert not hasattr(run_support, "relative_artifact_urls")
    assert not hasattr(mechanical_study, "DEFAULT_RUN_ROOT")
    assert not hasattr(mesh_cli, "DEFAULT_RUN_ROOT")
    assert not hasattr(thermal_contract, "_load_thermal_solid")


def test_runner_resolves_mesh_run_root_from_env_at_call_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_root(tmp_path)
    monkeypatch.setenv("CAE_AUTO_MESH_RUN_ROOT", str(root))
    spec = _write_structural_spec(tmp_path / "specs_env", case_id="case_envroot")
    calls = _install_single_batch(
        monkeypatch, lambda plan: _record_for("medium", plan, nodes=200, elements=100)
    )
    outcome = structural_runner.run_structural_mesh(spec.source_path, run_id="env01")
    assert Path(outcome["run_dir"]) == root / "case_envroot" / "env01"
    assert calls and Path(calls[0]["run_dir"]) == root / "case_envroot" / "env01"


def test_runner_assumptions_follow_plan_use_adaptive_sizing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _ascii_root(tmp_path)
    for adaptive, run_id in ((False, "assumpF"), (True, "assumpT")):
        spec = _write_structural_spec(
            tmp_path / f"specs_{run_id}",
            case_id=f"case_{run_id}",
            use_adaptive_sizing=adaptive,
        )

        def record_factory(plan: MechanicalMeshPlan, adaptive: bool = adaptive) -> dict[str, Any]:
            rec = _record_for("medium", plan, nodes=200, elements=100)
            rec["applied_global"]["use_adaptive_sizing"] = "True" if adaptive else "False"
            return rec

        _install_single_batch(monkeypatch, record_factory)
        outcome = structural_runner.run_structural_mesh(
            spec.source_path, run_id=run_id, run_root=root
        )
        assert outcome["status"] == "succeeded"
        audit = json.loads(Path(outcome["quality_path"]).read_text(encoding="utf-8"))
        assumptions = " ".join(audit["assumptions"])
        report = Path(outcome["report_path"]).read_text(encoding="utf-8")
        assert audit["plan_audit"]["bbox_limitation"]
        if adaptive:
            assert "use_adaptive_sizing=true" in assumptions
            assert "显式关闭 UseAdaptiveSizing" not in assumptions
            assert "显式关闭 UseAdaptiveSizing" not in report
        else:
            assert "显式关闭 UseAdaptiveSizing" in assumptions
            assert "use_adaptive_sizing=true 仅显式" not in assumptions



def test_report_fmt_escapes_markdown_pipe_and_newlines() -> None:
    assert report_mod._fmt("a|b\nc\r\nd") == "a\\|b c d"
    assert report_mod._fmt({"k|x": "v\n1"}) == "k\\|x=v 1"
    assert report_mod._fmt(["a|b", "c\nd"]) == "a\\|b, c d"


def test_report_control_rows_explicit_boolean_conversion() -> None:
    controls = {
        "global_size_ok": "False",
        "requested_global_size_mm": 2.0,
        "readback_global_size_mm": 2.0,
        "use_adaptive_sizing_ok": "False",
        "readback_use_adaptive_sizing": "True",
        "element_order_ok": "False",
        "element_order_setting_ok": "True",
        "element_order_mesh_ok": "False",
        "refinements_ok": "False",
        "refinement_details": [],
        "all_ok": "False",
    }
    rows = {name: ok for name, _, _, ok in report_mod._control_rows(controls)}
    assert rows["全局单元尺寸 (mm)"] is False
    assert rows["UseAdaptiveSizing"] is False
    assert rows["单元阶次（设置回读）"] is True
    assert rows["单元阶次（GenerateMesh 后）"] is False
    assert rows["局部 sizing 控制数量"] is False
    assert rows["全部控制项回读"] is False
    report = report_mod.render_mesh_report(
        title="t",
        run_info={},
        sizing={},
        applied_controls=controls,
        mesh_stats={},
        metrics={},
        quality={"passed": "False", "failed_count": 1, "checks": []},
        assumptions=(),
    )
    assert "**总体结论：FAIL**" in report


def test_mesh_cli_parser_rejects_non_positive_timeouts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    mesh_cli.register_mesh_subcommands(sub)
    for flag in ("--timeout-s", "--setup-timeout-s"):
        for bad in ("0", "-5"):
            with pytest.raises(SystemExit) as exc_info:
                parser.parse_args(
                    ["mesh-structural", "spec.yaml", "--run-id", "r", flag, bad]
                )
            assert exc_info.value.code == 2
            assert "正整数" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("attr", "value", "flag"),
    [
        ("timeout_s", 0, "--timeout-s"),
        ("timeout_s", -1, "--timeout-s"),
        ("setup_timeout_s", 0, "--setup-timeout-s"),
        ("setup_timeout_s", -5, "--setup-timeout-s"),
    ],
)
def test_dispatch_mesh_rejects_non_positive_timeouts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    attr: str,
    value: int,
    flag: str,
) -> None:
    called: list[Any] = []
    monkeypatch.setattr(
        structural_runner,
        "run_structural_mesh",
        lambda *a, **k: called.append((a, k)) or {"status": "succeeded"},
    )
    code = mesh_cli.dispatch_mesh_command(_ns(**{attr: value}))
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected"
    assert flag in payload["error"]
    assert called == []


def test_load_yaml_mapping_rejects_duplicate_merge_keys(tmp_path: Path) -> None:
    target = tmp_path / "dup_merge.yaml"
    target.write_text(
        "a: &a\n  x: 1\nb: &b\n  y: 2\nchild:\n  <<: *a\n  <<: *b\n  z: 3\n",
        encoding="utf-8",
    )
    with pytest.raises(DuplicateKeyError, match="<<") as exc_info:
        load_yaml_mapping(target)
    assert "重复合并键" in str(exc_info.value)


def test_load_yaml_mapping_value_key_with_merge_counts_explicit_keys(tmp_path: Path) -> None:
    ok = tmp_path / "value_merge_ok.yaml"
    ok.write_text(
        "a: &a\n  x: 1\nchild:\n  <<: *a\n  =: 2\n  y: 3\n",
        encoding="utf-8",
    )
    loaded = load_yaml_mapping(ok)
    assert loaded["child"] == {"x": 1, "=": 2, "y": 3}

    dup = tmp_path / "value_merge_dup.yaml"
    dup.write_text(
        "a: &a\n  x: 1\nchild:\n  <<: *a\n  =: 2\n  y: 3\n  y: 4\n",
        encoding="utf-8",
    )
    with pytest.raises(DuplicateKeyError, match="'y'"):
        load_yaml_mapping(dup)


@pytest.mark.parametrize(
    "bad_id",
    ["a..b", "a.", "a...", "CON", "con.txt", "NUL", "PRN", "AUX", "COM1", "LPT9", "com9.log"],
)
def test_validate_run_and_case_ids_reject_windows_ambiguous_names(bad_id: str) -> None:
    with pytest.raises(ValueError, match="run_id"):
        run_support.validate_run_id(bad_id)
    with pytest.raises(ValueError, match="case_id"):
        run_support.validate_case_id(bad_id)


@pytest.mark.parametrize("good_id", ["A", "a.b-c_9", "COM10", "console", "version.1"])
def test_validate_run_and_case_ids_keep_legitimate_dotted_ids(good_id: str) -> None:
    assert run_support.validate_run_id(good_id) == good_id
    assert run_support.validate_case_id(good_id) == good_id


def test_workbench_batch_token_substitution_escapes_special_paths() -> None:
    from cae_auto.ansys import workbench_batch

    special = 'C:\\tmp\\a"b\nc'
    raw_template = 'RD = os.path.normpath(r"@ROUND_DIR@")'
    rendered = workbench_batch.substitute_run_tokens(
        raw_template, round_dir=special, geometry_file="G:\\model.step"
    )
    assert rendered.isascii()
    namespace: dict[str, Any] = {"os": os}
    exec(compile(rendered, "<round_token>", "exec"), namespace)
    assert namespace["RD"] == os.path.normpath(special)
    assert 'r"@ROUND_DIR@"' not in rendered

    bare = workbench_batch.substitute_run_tokens(
        "RD = @ROUND_DIR@\nGEOM = @GEOM_FILE@\n",
        round_dir=special,
        geometry_file='G:\\m"odel.step',
    )
    bare_ns: dict[str, Any] = {}
    exec(compile(bare, "<bare_tokens>", "exec"), bare_ns)
    assert bare_ns["RD"] == special
    assert bare_ns["GEOM"] == 'G:\\m"odel.step'




def test_mechanical_study_missing_metrics_summary_uses_dash_not_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [("medium", _plan())]

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        recs = [_record_for(lv, plan, nodes=100, elements=50) for lv, plan in items]
        for rec in recs:
            rec["metrics"] = {}
        return recs

    outcome, _, _ = _run_study(
        tmp_path, monkeypatch, plans=plans, record_fn=record_fn, run_id="studyNoMetrics"
    )
    assert outcome["status"] == "quality_failed"
    report = Path(outcome["report_path"]).read_text(encoding="utf-8")
    row = next(line for line in report.splitlines() if line.startswith("| medium |"))
    assert "None" not in row
    assert "— / —" in row


def test_mechanical_study_honors_legacy_level_error_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [("medium", _plan())]

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        recs = [_record_for(lv, plan, nodes=100, elements=50) for lv, plan in items]
        recs[0]["error"] = "script boom"
        return recs

    outcome, _, _ = _run_study(
        tmp_path, monkeypatch, plans=plans, record_fn=record_fn, run_id="studyLegacyErr"
    )
    assert outcome["status"] == "failed"
    run = outcome["runs"][0]
    assert run["status"] == "failed"
    assert "script boom" in run["error"]
    assert run["errors"] == ["script boom"]
    audit = json.loads(
        (Path(outcome["run_dir"]) / "mesh_study_quality.json").read_text(encoding="utf-8")
    )
    assert audit["plans"][0]["errors"] == ["script boom"]
    assert audit["plans"][0]["mechanical_raw_readback"]["error"] == "script boom"


def test_mechanical_study_l4_failure_propagates_to_every_level_quality_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = [
        ("coarse", _plan(global_size_mm=3.0)),
        ("medium", _plan(global_size_mm=2.0)),
        ("fine", _plan(global_size_mm=1.0)),
    ]
    nodes = {"coarse": 100, "medium": 300, "fine": 900}
    elements = {"coarse": 50, "medium": 150, "fine": 450}
    avg_quality = {"coarse": "0.95", "medium": "0.80", "fine": "0.80"}

    def record_fn(items: list[tuple[str, MechanicalMeshPlan]]) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for lv, plan in items:
            rec = _record_for(lv, plan, nodes=nodes[lv], elements=elements[lv])
            metrics = _passing_metrics()
            metrics["ElementQuality"]["average"] = avg_quality[lv]
            rec["metrics"] = metrics
            rec["custom_exceedance"] = {
                "ElementQuality": {
                    "threshold": 0.3,
                    "applied_limit": 0.3,
                    "warning_percentage": "0.0",
                },
                "Skewness": {
                    "threshold": 0.85,
                    "applied_limit": 0.85,
                    "warning_percentage": "0.0",
                },
                "AspectRatio": {
                    "threshold": 5.0,
                    "applied_limit": 5.0,
                    "warning_percentage": "0.0",
                },
            }
            records.append(rec)
        return records

    root = _ascii_root(tmp_path)
    spec = _write_structural_spec(
        tmp_path / "specs_l4", case_id="case_l4", gate_mode="balanced"
    )
    calls: list[dict[str, Any]] = []
    _install_study_batch(monkeypatch, calls, record_fn)
    outcome = run_mechanical_study(
        spec=spec,
        plans=plans,
        plan_audits=_audits(plans),
        run_id="studyL4",
        run_root=root,
        domain="structural",
        stage_name="mesh-structural-study",
        title="结构网格",
        assumptions=("offline audit test",),
    )
    assert outcome["status"] == "quality_failed"
    assert outcome["quality_progression"]["ok"] is False
    assert [r["status"] for r in outcome["runs"]] == ["succeeded", "succeeded", "succeeded"]
    assert all(r["quality_gates_passed"] is False for r in outcome["runs"])
    assert "L4" in outcome["error"]
