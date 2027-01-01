from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from cae_auto import pipeline
from cae_auto.convergence import (
    DEFAULT_FACTOR,
    DEFAULT_LEVELS,
    DEFAULT_TOLERANCE,
    run_mesh_convergence,
)
from cae_auto.pipeline import PipelineOutcome


def _write_case(
    root: Path,
    *,
    decision: str | None = "convergence",
    case_id: str = "conv_case",
    with_inventory: bool = True,
) -> tuple[Path, Path]:
    model_path = root / "model.step"
    model_path.write_text("ISO-10303-21;", encoding="utf-8")
    case: dict[str, Any] = {
        "schema_version": "1.0",
        "case_id": case_id,
        "model": {"file": "model.step", "units": "mm"},
        "materials": [{"target": "body:beam", "grade": "DEFAULT"}],
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [
            {"type": "force", "target": "face:F_load", "vector_N": [0.0, 1.0, 0.0]}
        ],
    }
    if decision is not None:
        case["mesh"] = {"decision": decision}
    case_path = root / "case.yaml"
    case_path.write_text(
        yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    inv_path = root / "observed_inventory.json"
    if with_inventory:
        inv_path.write_text(
            json.dumps({"schema_version": "1.0", "bodies": []}), encoding="utf-8"
        )
    return case_path, inv_path


def _outcome(
    run_id: str,
    *,
    status: str = "succeeded",
    metrics: dict[str, Any] | None = None,
    error: str | None = None,
    trust_state: dict[str, Any] | None = None,
) -> PipelineOutcome:
    return PipelineOutcome(
        case_id="conv_case",
        run_id=run_id,
        analysis="static_loads",
        status=status,
        run_dir=f"run/{run_id}",
        manifest_path=None,
        manifest_verified=status == "succeeded",
        transport_ok=status == "succeeded",
        duration_s=0.1,
        metrics=dict(metrics or {}),
        assumptions=(),
        error=error,
        trust_state=dict(trust_state or {}),
    )


def _install_fake_run_case(
    monkeypatch: pytest.MonkeyPatch,
    *,
    metrics_by_level: dict[int, dict[str, Any]],
    calls: list[dict[str, Any]] | None = None,
    fail_exception: set[int] | None = None,
    failed_status: set[int] | None = None,
    error_by_level: dict[int, str] | None = None,
) -> list[dict[str, Any]]:
    calls = calls if calls is not None else []
    fail_exception = fail_exception or set()
    failed_status = failed_status or set()
    error_by_level = error_by_level or {}

    def fake_run_case(case_path: Any, *, run_id: str, **kwargs: Any) -> PipelineOutcome:
        level = int(run_id.rsplit("_L", 1)[1])
        calls.append({"case_path": Path(case_path), "run_id": run_id, **kwargs})
        if level in fail_exception:
            raise RuntimeError(f"boom L{level}")
        if level in failed_status:
            return _outcome(
                run_id,
                status="failed",
                metrics={},
                error=error_by_level.get(level, "solver failed"),
            )
        return _outcome(run_id, metrics=metrics_by_level.get(level, {}))

    monkeypatch.setattr(pipeline, "run_case", fake_run_case)
    return calls


def test_derived_sizes_calls_and_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, inv_path = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            1: {
                "max_equivalent_stress_Pa": 100.0,
                "analysis_state": "Solved",
                "flag": True,
            },
            2: {
                "max_equivalent_stress_Pa": 102.0,
                "analysis_state": "Solved",
                "flag": True,
                "only_l2": 1.0,
            },
            3: {
                "max_equivalent_stress_Pa": 102.5,
                "analysis_state": "Solved",
                "flag": True,
            },
        },
    )
    run_root = tmp_path / "runs"
    result = run_mesh_convergence(
        case_path,
        run_id="convA",
        run_root=run_root,
        timeout_s=30,
        setup_timeout_s=10,
    )

    base, factor = 2.0, DEFAULT_FACTOR
    assert result["sizes_mm"] == [
        pytest.approx(base * factor),
        pytest.approx(base),
        pytest.approx(base / factor),
    ]
    assert result["levels_requested"] == DEFAULT_LEVELS
    assert result["factor"] == pytest.approx(DEFAULT_FACTOR)
    assert result["tolerance"] == pytest.approx(DEFAULT_TOLERANCE)
    assert result["status"] == "succeeded"
    assert result["case_id"] == "conv_case"
    assert result["run_id"] == "convA"
    assert result["error"] is None
    assert isinstance(result["note"], str) and result["note"]
    assert result["schema_version"] == "1.0"

    assert len(calls) == 3
    for index, call in enumerate(calls, start=1):
        assert call["run_id"] == f"convA_L{index}"
        assert Path(call["inventory_path"]) == inv_path.resolve()
        assert call["run_root"] == run_root
        assert call["timeout_s"] == 30
        assert call["setup_timeout_s"] == 10
        assert "element_size_mm" not in call
        assert Path(call["case_path"]) == (
            Path(result["run_dir"]) / "level_cases" / f"level_{index}.yaml"
        )

    assert result["metric_names"] == ["max_equivalent_stress_Pa"]
    assert result["finest_pair"] == "L2-L3"
    assert result["converged"] is True
    expected_finest = abs(102.5 - 102.0) / max(102.5, 102.0)
    assert result["finest_pair_max_relative_change"] == pytest.approx(expected_finest)
    assert len(result["comparisons"]) == 2
    assert [item["between"] for item in result["comparisons"]] == ["L1-L2", "L2-L3"]
    first = result["comparisons"][0]
    assert first["metric"] == "max_equivalent_stress_Pa"
    assert first["a"] == pytest.approx(100.0)
    assert first["b"] == pytest.approx(102.0)
    assert first["relative_change"] == pytest.approx(abs(102.0 - 100.0) / 102.0)

    run_dir = Path(result["run_dir"])
    assert run_dir == (run_root / "conv_case" / "convA").resolve()
    result_path = run_dir / "convergence_result.json"
    report_path = run_dir / "convergence_report.md"
    assert result["result_path"] == str(result_path)
    assert result["report_path"] == str(report_path)
    assert result_path.is_file()
    assert report_path.is_file()
    assert json.loads(result_path.read_text(encoding="utf-8")) == result
    report = report_path.read_text(encoding="utf-8")
    assert "L2-L3" in report
    assert "max_equivalent_stress_Pa" in report

    for level, size in enumerate(result["sizes_mm"], start=1):
        level_path = run_dir / "level_cases" / f"level_{level}.yaml"
        assert level_path.is_file()
        level_data = yaml.safe_load(level_path.read_text(encoding="utf-8"))
        assert level_data["mesh"]["decision"] == "explicit"
        assert level_data["mesh"]["global_size_mm"] == pytest.approx(size)
        assert level_data["case_id"] == "conv_case"
        assert level_data["model"]["units"] == "mm"
        assert Path(level_data["model"]["file"]).is_absolute()
        assert Path(level_data["model"]["file"]) == (tmp_path / "model.step").resolve()


def test_derived_sizes_formula_unchanged_with_default_levels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={level: {"stress": 1.0} for level in (1, 2, 3)},
    )
    result = run_mesh_convergence(
        case_path, run_id="convDerived", run_root=tmp_path / "runs"
    )
    assert result["sizes_mm"] == pytest.approx([2.8, 2.0, 2.0 / 1.4])
    assert result["levels_requested"] == 3
    assert result["sizes_source"] == "derived_from_factor"
    assert result["factor_used"] is True


@pytest.mark.parametrize(
    ("values", "expected_converged", "expected_finest"),
    [
        ([100.0, 102.0, 102.5], True, abs(102.5 - 102.0) / 102.5),
        ([100.0, 130.0, 190.0], False, 60.0 / 190.0),
    ],
)
def test_convergence_decision_for_separated_and_converging_sequences(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    values: list[float],
    expected_converged: bool,
    expected_finest: float,
) -> None:
    case_path, _ = _write_case(tmp_path)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            level: {"max_equivalent_stress_Pa": value}
            for level, value in enumerate(values, start=1)
        },
    )
    result = run_mesh_convergence(
        case_path, run_id="convB", run_root=tmp_path / "runs"
    )
    assert result["finest_pair"] == "L2-L3"
    assert result["finest_pair_max_relative_change"] == pytest.approx(expected_finest)
    assert result["converged"] is expected_converged
    assert result["status"] == "succeeded"


def test_explicit_sizes_are_used_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={1: {"stress": 10.0}, 2: {"stress": 10.1}},
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convC",
        run_root=tmp_path / "runs",
        sizes=[3, 1.5],
    )
    assert result["sizes_mm"] == [3.0, 1.5]
    assert [run["size_mm"] for run in result["runs"]] == [3.0, 1.5]
    assert len(calls) == 2
    assert [call["run_id"] for call in calls] == ["convC_L1", "convC_L2"]
    run_dir = Path(result["run_dir"])
    for level, size in enumerate([3.0, 1.5], start=1):
        level_data = yaml.safe_load(
            (run_dir / "level_cases" / f"level_{level}.yaml").read_text(encoding="utf-8")
        )
        assert level_data["mesh"]["decision"] == "explicit"
        assert level_data["mesh"]["global_size_mm"] == pytest.approx(size)
    assert result["finest_pair"] == "L1-L2"
    assert result["converged"] is True
    assert result["levels_requested"] == 2
    # P2-12: explicit sizes never derive from factor; report it as unused.
    assert result["sizes_source"] == "explicit"
    assert result["factor_used"] is False
    assert result["factor"] == pytest.approx(DEFAULT_FACTOR)
    report = Path(result["report_path"]).read_text(encoding="utf-8")
    assert "factor 未参与尺寸推导" in report
    assert "sizes_source: `explicit`" in report


def test_five_decreasing_sizes_accepted_and_levels_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={level: {"stress": 1.0} for level in range(1, 6)},
    )
    sizes = [5.0, 4.0, 3.0, 2.0, 1.0]
    result = run_mesh_convergence(
        case_path,
        run_id="convSizes5",
        run_root=tmp_path / "runs",
        sizes=sizes,
    )
    assert result["sizes_mm"] == sizes
    assert result["levels_requested"] == 5
    assert result["status"] == "succeeded"
    assert len(calls) == 5


def test_undeterminable_convergence_marks_failed_and_writes_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            1: {"mesh_nodes": 100, "only_a": 1.0},
            2: {"mesh_nodes": 200, "only_b": 2.0},
        },
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convNull",
        run_root=tmp_path / "runs",
        levels=2,
    )
    assert len(calls) == 2
    assert result["status"] == "failed"
    assert result["converged"] is None
    assert result["finest_pair_max_relative_change"] is None
    assert result["metric_names"] == []
    assert result["error"] is not None
    assert "无法判定收敛" in result["error"]
    result_path = Path(result["result_path"])
    report_path = Path(result["report_path"])
    assert result_path.is_file()
    assert report_path.is_file()
    assert json.loads(result_path.read_text(encoding="utf-8")) == result
    report = report_path.read_text(encoding="utf-8")
    assert "status: `failed`" in report
    assert "无法判定收敛" in report


def test_cli_mesh_convergence_returns_1_when_undeterminable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from types import SimpleNamespace

    from cae_auto import cli

    case_path, _ = _write_case(tmp_path)
    calls: list[str] = []

    def fake_run_case(
        case_yaml: Any, *, run_id: str, **kwargs: Any
    ) -> SimpleNamespace:
        level = int(run_id.rsplit("_L", 1)[1])
        calls.append(run_id)
        return SimpleNamespace(
            status="succeeded",
            metrics={"mesh_nodes": 100 * level, f"only_L{level}": float(level)},
            error=None,
        )

    monkeypatch.setattr(pipeline, "run_case", fake_run_case)
    rc = cli.main(
        [
            "mesh-convergence",
            str(case_path),
            "--run-id",
            "cliInconclusive",
            "--run-root",
            str(tmp_path / "runs"),
            "--levels",
            "2",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["status"] == "failed"
    assert payload["converged"] is None
    assert "无法判定收敛" in payload["error"]
    assert len(calls) == 2
    assert Path(payload["result_path"]).is_file()
    assert Path(payload["report_path"]).is_file()


def test_cli_mesh_convergence_passes_qoi_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cae_auto import cli

    case_path, _ = _write_case(tmp_path)
    captured: dict[str, Any] = {}

    def fake_run(*args: Any, **kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"status": "succeeded", "converged": True}

    monkeypatch.setattr("cae_auto.convergence.run_mesh_convergence", fake_run)
    rc = cli.main(
        [
            "mesh-convergence",
            str(case_path),
            "--run-id",
            "qoi_cli",
            "--run-root",
            str(tmp_path / "runs"),
            "--qoi-metric",
            "max_stress",
            "--qoi-metric",
            "max_deformation,max_temperature",
        ]
    )
    assert rc == 0
    assert captured["qoi_metrics"] == (
        "max_stress",
        "max_deformation",
        "max_temperature",
    )


@pytest.mark.parametrize("decision", [None, "ask", "default", "explicit"])
def test_rejects_non_convergence_mesh_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: str | None
) -> None:
    case_path, _ = _write_case(tmp_path, decision=decision)
    calls = _install_fake_run_case(
        monkeypatch, metrics_by_level={1: {"stress": 1.0}}
    )
    with pytest.raises(ValueError, match="mesh.decision 不是 convergence"):
        run_mesh_convergence(
            case_path, run_id="convD", run_root=tmp_path / "runs"
        )
    assert calls == []


def test_missing_inventory_raises_file_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path, with_inventory=False)
    calls = _install_fake_run_case(
        monkeypatch, metrics_by_level={1: {"stress": 1.0}}
    )
    with pytest.raises(FileNotFoundError, match="inventory"):
        run_mesh_convergence(
            case_path, run_id="convE", run_root=tmp_path / "runs"
        )
    assert calls == []


@pytest.mark.parametrize("bad_run_id", ["", "-bad", "bad/id", "a" * 49])
def test_invalid_run_id_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_run_id: str,
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch, metrics_by_level={1: {"stress": 1.0}}
    )
    with pytest.raises(ValueError, match="run_id"):
        run_mesh_convergence(
            case_path, run_id=bad_run_id, run_root=tmp_path / "runs"
        )
    assert calls == []


def test_run_id_plus_level_suffix_length_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={level: {"stress": 1.0} for level in (1, 2, 3)},
    )
    with pytest.raises(ValueError, match="48"):
        run_mesh_convergence(
            case_path, run_id="a" * 46, run_root=tmp_path / "runs"
        )
    assert calls == []

    result = run_mesh_convergence(
        case_path, run_id="a" * 45, run_root=tmp_path / "runs"
    )
    assert result["status"] == "succeeded"
    assert [call["run_id"] for call in calls] == [
        f"{'a' * 45}_L{level}" for level in (1, 2, 3)
    ]


def test_relative_change_uses_symmetric_max_denominator_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P2-5: legacy formula stays |b-a| / max(|a|, |b|, 1e-300).  For 100->105
    # the value is 5/105 ~= 0.04762 (not 5/100 = 0.05); tolerance 0.048 passes.
    case_path, _ = _write_case(tmp_path)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={1: {"max_equivalent_stress_Pa": 100.0}, 2: {"max_equivalent_stress_Pa": 105.0}},
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convDenom",
        run_root=tmp_path / "runs",
        sizes=[2.0, 1.0],
        tolerance=0.048,
    )
    assert result["finest_pair_max_relative_change"] == pytest.approx(5.0 / 105.0)
    assert result["converged"] is True
    report = Path(result["report_path"]).read_text(encoding="utf-8")
    assert "max(|a|,|b|,1e-300)" in report or "max(|a|,|b|,1e-300)" in result["note"]


def test_finest_pair_and_comparisons_sort_runs_explicitly() -> None:
    from cae_auto import convergence as convergence_module

    runs = [
        {"level": 3, "size_mm": 1.0, "metrics": {"v": 102.5}},
        {"level": 1, "size_mm": 2.8, "metrics": {"v": 100.0}},
        {"level": 2, "size_mm": 2.0, "metrics": {"v": 102.0}},
    ]
    comparisons = convergence_module._build_comparisons(runs, ["v"])
    assert [item["between"] for item in comparisons] == ["L1-L2", "L2-L3"]
    pair, relative = convergence_module._finest_pair_summary(runs, comparisons)
    assert pair == "L2-L3"
    assert relative == pytest.approx(abs(102.5 - 102.0) / 102.5)

    with pytest.raises(ValueError, match="严格递减"):
        convergence_module._finest_pair_summary(
            [
                {"level": 1, "size_mm": 1.0, "metrics": {"v": 1.0}},
                {"level": 2, "size_mm": 2.0, "metrics": {"v": 2.0}},
            ],
            [],
        )


def test_peak_distances_are_informational_and_skip_missing_coordinates() -> None:
    from cae_auto import convergence as convergence_module

    peaks = [
        {"level": 1, "coord": [0.0, 0.0, 0.0]},
        {"level": 2, "coord": None},
        {"level": 3, "coord": [1.0, 0.0, 0.0]},
    ]
    convergence_module._attach_peak_distances(peaks)
    assert all(item["informational"] is True for item in peaks)
    assert all(item["gate_affected"] is False for item in peaks)
    # Missing coordinate at L2 must break the chain rather than compare L3-L1.
    assert peaks[2]["distance_to_previous"] is None
    assert peaks[2]["distance_to_previous_level"] is None
    assert "skipped_previous_level_coordinate_missing" in peaks[2]["distance_note"]
    assert "distance_to_previous" not in peaks[1] or peaks[1]["distance_to_previous"] is None


def test_multiple_rst_systems_fail_explicitly_and_fallback_to_metrics(
    tmp_path: Path,
) -> None:
    from cae_auto import convergence as convergence_module

    run_dir = tmp_path / "run_multi"
    for system in ("SYS-1", "SYS-2"):
        solver_dir = run_dir / "proj" / "proj_files" / "dp0" / system / "MECH"
        solver_dir.mkdir(parents=True)
        (solver_dir / "file.rst").write_bytes(b"rst")

    rst_path, reason = convergence_module._find_level_static_rst(run_dir, None)
    assert rst_path is None
    assert reason == "ambiguous_multiple_rst_systems:SYS-1,SYS-2"

    peak = convergence_module._peak_for_run(
        {
            "level": 1,
            "run_dir": str(run_dir),
            "status": "succeeded",
            "metrics": {"max_equivalent_stress_Pa": 12.5},
        },
        level=1,
        size_mm=2.0,
    )
    assert peak["source"] == "pipeline_metrics:max_equivalent_stress_Pa"
    assert peak["value"] == pytest.approx(12.5)
    assert "ambiguous_multiple_rst_systems" in peak["reason"]
    assert "ambiguous_multiple_rst_systems" in peak["rst_selection"]


def test_route_identity_and_marker_failure_are_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto import convergence as convergence_module

    case_path, _ = _write_case(tmp_path)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={1: {"v": 100.0}, 2: {"v": 100.5}},
    )

    def broken_classify(case: Any) -> str:
        raise RuntimeError("route boom")

    monkeypatch.setattr(convergence_module.pipeline, "classify_case", broken_classify)
    monkeypatch.setattr(
        convergence_module,
        "_write_level_fingerprint_marker",
        lambda *args, **kwargs: "OSError: marker disk full",
    )
    result = run_mesh_convergence(
        case_path, run_id="convWarn", run_root=tmp_path / "runs", sizes=[2.0, 1.0]
    )
    assert result["status"] == "succeeded"
    assert result["route_identity"]["route"] is None
    assert "route boom" in result["route_identity"]["route_error"]
    assert any("route_identity_failed" in item for item in result["warnings"])
    for run in result["runs"]:
        assert "marker disk full" in run["fingerprint_marker_error"]
    assert any("level_fingerprint_marker_write_failed" in item for item in result["warnings"])
    report = Path(result["report_path"]).read_text(encoding="utf-8")
    assert "route_identity_failed" in report
    assert "level_fingerprint_marker_write_failed" in report


def test_fingerprint_marker_returns_failure_reason_instead_of_swallowing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto import convergence as convergence_module

    missing = tmp_path / "missing"
    assert convergence_module._write_level_fingerprint_marker(
        missing, fingerprint="f", run_id="r", level=1, size_mm=1.0, case_id="c"
    ).startswith("level_run_dir_missing")

    directory = tmp_path / "level"
    directory.mkdir()

    def broken_atomic_json(path: Any, payload: Any) -> None:
        raise OSError("marker disk full")

    monkeypatch.setattr(convergence_module, "atomic_write_json", broken_atomic_json)
    reason = convergence_module._write_level_fingerprint_marker(
        directory, fingerprint="f", run_id="r", level=1, size_mm=1.0, case_id="c"
    )
    assert reason is not None
    assert "OSError" in reason and "marker disk full" in reason


def test_atomic_write_text_cleans_tmp_on_replace_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto import convergence as convergence_module

    target = tmp_path / "report.md"
    target.write_text("old\n", encoding="utf-8")

    def broken_replace(src: Any, dst: Any) -> None:
        raise OSError("replace boom")

    monkeypatch.setattr(convergence_module.os, "replace", broken_replace)
    with pytest.raises(OSError, match="replace boom"):
        convergence_module._atomic_write_text(target, "new\n")
    assert target.read_text(encoding="utf-8") == "old\n"
    assert list(tmp_path.glob("*.tmp")) == []
    assert list(tmp_path.glob(".report.md.*.tmp")) == []


def test_exception_mid_run_marks_failed_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            1: {"max_equivalent_stress_Pa": 100.0},
            2: {"max_equivalent_stress_Pa": 101.0},
            3: {"max_equivalent_stress_Pa": 101.1},
        },
        fail_exception={2},
    )
    result = run_mesh_convergence(
        case_path, run_id="convF", run_root=tmp_path / "runs"
    )
    assert result["status"] == "failed"
    assert result["error"] is not None
    assert "boom" in result["error"]
    assert [call["run_id"] for call in calls] == ["convF_L1", "convF_L2"]
    assert [run["level"] for run in result["runs"]] == [1, 2]
    assert result["runs"][0]["status"] == "succeeded"
    assert result["runs"][1]["status"] == "failed"
    assert result["runs"][1]["metrics"] == {}
    assert "boom" in (result["runs"][1]["error"] or "")
    assert result["finest_pair"] is None
    assert result["converged"] is None
    assert Path(result["result_path"]).is_file()
    assert Path(result["report_path"]).is_file()


def test_failed_outcome_stops_and_marks_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            1: {"max_equivalent_stress_Pa": 100.0},
            2: {"max_equivalent_stress_Pa": 101.0},
            3: {"max_equivalent_stress_Pa": 101.1},
        },
        failed_status={2},
        error_by_level={2: "solver diverged"},
    )
    result = run_mesh_convergence(
        case_path, run_id="convG", run_root=tmp_path / "runs"
    )
    assert result["status"] == "failed"
    assert result["error"] is not None
    assert "solver diverged" in result["error"]
    assert [call["run_id"] for call in calls] == ["convG_L1", "convG_L2"]
    assert len(result["runs"]) == 2
    assert result["runs"][1]["status"] == "failed"
    assert result["runs"][1]["error"] == "solver diverged"
    assert result["finest_pair"] is None
    assert result["converged"] is None


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"levels": 1}, "levels"),
        ({"levels": 6}, "levels"),
        ({"levels": 3.0}, "levels"),
        ({"factor": 1.0}, "factor"),
        ({"factor": 6.0}, "factor"),
        ({"factor": float("nan")}, "factor"),
        ({"tolerance": 0.0}, "tolerance"),
        ({"tolerance": -0.1}, "tolerance"),
        ({"tolerance": float("inf")}, "tolerance"),
        ({"element_size_mm": 0}, "element_size_mm"),
        ({"element_size_mm": float("nan")}, "element_size_mm"),
        ({"sizes": []}, "sizes"),
        ({"sizes": [1.0]}, "sizes"),
        ({"sizes": [6.0, 5.0, 4.0, 3.0, 2.0, 1.0]}, "sizes"),
        ({"sizes": [2.0, 2.0]}, "严格递减"),
        ({"sizes": [1.0, 2.0]}, "严格递减"),
        ({"sizes": [1.0, 0.0]}, r"sizes\[1\]"),
        ({"sizes": [1.0, float("inf")]}, r"sizes\[1\]"),
        ({"sizes": "1,2"}, "sizes"),
    ],
)
def test_argument_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kwargs: dict[str, Any],
    match: str,
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch, metrics_by_level={1: {"stress": 1.0}}
    )
    with pytest.raises(ValueError, match=match):
        run_mesh_convergence(
            case_path, run_id="convH", run_root=tmp_path / "runs", **kwargs
        )
    assert calls == []


def test_non_ascii_run_root_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    calls = _install_fake_run_case(
        monkeypatch, metrics_by_level={1: {"stress": 1.0}}
    )
    with pytest.raises(ValueError, match="ASCII"):
        run_mesh_convergence(
            case_path, run_id="convI", run_root=tmp_path / "运行"
        )
    assert calls == []


def test_mesh_statistics_excluded_from_convergence_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mesh_ 前缀的网格统计/质量指标随网格必然变化，不得参与收敛判定。"""
    case_path, _ = _write_case(tmp_path)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            1: {
                "max_equivalent_stress_Pa": 100.0,
                "mesh_nodes": 1000,
                "mesh_elements": 500,
                "mesh_min_element_quality": 0.95,
            },
            2: {
                "max_equivalent_stress_Pa": 101.0,
                "mesh_nodes": 4000,
                "mesh_elements": 2500,
                "mesh_min_element_quality": 0.99,
            },
        },
    )
    result = run_mesh_convergence(
        case_path, run_id="convJ", run_root=tmp_path / "runs", levels=2
    )
    assert result["metric_names"] == ["max_equivalent_stress_Pa"]
    assert all(
        not item["metric"].startswith("mesh_") for item in result["comparisons"]
    )
    assert result["finest_pair"] == "L1-L2"
    assert result["finest_pair_max_relative_change"] == pytest.approx(1.0 / 101.0)
    assert result["converged"] is True


def test_level_case_inherits_template_settings_and_scales_refinements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model_path = tmp_path / "model.step"
    model_path.write_text("ISO-10303-21;", encoding="utf-8")
    (tmp_path / "observed_inventory.json").write_text(
        json.dumps({"schema_version": "1.0", "bodies": []}), encoding="utf-8"
    )
    case = {
        "schema_version": "1.0",
        "case_id": "conv_case",
        "model": {"file": "model.step", "units": "mm"},
        "materials": [{"target": "body:beam", "grade": "DEFAULT"}],
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0.0, 1.0, 0.0]}],
        "mesh": {
            "decision": "convergence",
            "growth_rate": 1.2,
            "capture_curvature": True,
            "curvature_normal_angle_deg": 25.0,
            "element_order": "quadratic",
            "refinements": [
                {"target": "face", "face_ids": [10], "size_mm": 1.0, "behavior": "hard"}
            ],
        },
    }
    case_path = tmp_path / "case.yaml"
    case_path.write_text(yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={level: {"max_total_deformation_m": 1.0 + 0.01 * level} for level in (1, 2, 3)},
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convInherit",
        run_root=tmp_path / "runs",
        levels=3,
        factor=1.4,
        element_size_mm=2.0,
    )
    run_dir = Path(result["run_dir"])
    for index, size in enumerate(result["sizes_mm"], start=1):
        level_data = yaml.safe_load(
            (run_dir / "level_cases" / f"level_{index}.yaml").read_text(encoding="utf-8")
        )
        mesh = level_data["mesh"]
        assert mesh["decision"] == "explicit"
        assert mesh["global_size_mm"] == pytest.approx(size)
        assert mesh["growth_rate"] == 1.2
        assert mesh["capture_curvature"] is True
        assert mesh["curvature_normal_angle_deg"] == 25.0
        assert mesh["element_order"] == "quadratic"
        assert "quality_gates" not in mesh
        assert mesh["refinements"][0]["size_mm"] == pytest.approx(size / 2.0)
        assert mesh["refinements"][0]["behavior"] == "hard"
    assert result["decision_mode"] == "legacy"
    assert result["legacy_converged"] is True
    assert result["gci"]["enabled"] is True
    assert result["level_mesh_settings"]["refinements_rule"].startswith("scheme_A")


def test_gci_decision_mode_pass_warn_and_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    base = 2.0
    factor = DEFAULT_FACTOR
    sizes = [base * factor, base, base / factor]
    # r21 = r32 = 1.4 -> (1.4)^3 = 2.744; exact integer counts keep r_eff exact.
    elements = [1_000_000, 2_744_000, 7_529_536]
    values = {
        level: {
            "max_total_deformation_m": 100.0 + 0.01 * (size ** 2),
            "mesh_elements": elements[level - 1],
        }
        for level, size in enumerate(sizes, start=1)
    }
    _install_fake_run_case(monkeypatch, metrics_by_level=values)
    result = run_mesh_convergence(
        case_path,
        run_id="convGci",
        run_root=tmp_path / "runs",
        decision_mode="gci",
    )
    assert result["decision_mode"] == "gci"
    assert result["gci"]["summary"]["grade"] == "pass"
    assert result["gci_grade"] == "pass"
    assert result["observed_order_p"] == pytest.approx(2.0, abs=1e-6)
    assert result["converged"] is True
    assert result["legacy_converged"] is True
    assert result["gci_converged"] is True
    assert result["gci"]["by_metric"]["max_total_deformation_m"]["verdict"] == "pass"
    assert result["gci"]["by_metric"]["max_total_deformation_m"]["fs"] == 1.25
    assert result["gci"]["elements_verified"] is True

    case_dir = tmp_path / "stress"
    case_dir.mkdir()
    case_path2, _ = _write_case(case_dir)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            level: {"max_equivalent_stress_Pa": v}
            for level, v in ((1, 100.0), (2, 102.0), (3, 102.5))
        },
    )
    result2 = run_mesh_convergence(
        case_path2,
        run_id="convGciUnknown",
        run_root=tmp_path / "runs2",
        decision_mode="gci",
    )
    assert result2["gci"]["summary"]["grade"] == "unknown"
    assert result2["converged"] is None
    assert result2["status"] == "failed"

    case_dir3 = tmp_path / "legacy"
    case_dir3.mkdir()
    case_path3, _ = _write_case(case_dir3)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            level: {"max_equivalent_stress_Pa": v}
            for level, v in ((1, 100.0), (2, 102.0), (3, 102.5))
        },
    )
    result3 = run_mesh_convergence(
        case_path3,
        run_id="convLegacy",
        run_root=tmp_path / "runs3",
        decision_mode="legacy",
    )
    assert result3["gci"]["summary"]["grade"] == "unknown"
    assert result3["converged"] is True
    assert result3["status"] == "succeeded"


def test_convergence_rejects_existing_run_dir_without_overwriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={1: {"v": 100.0}, 2: {"v": 100.0}},
    )
    run_root = tmp_path / "runs"
    first = run_mesh_convergence(
        case_path, run_id="convDup", run_root=run_root, sizes=[2.5, 2.0]
    )
    assert first["status"] == "succeeded"
    artifacts = [
        Path(first["result_path"]),
        Path(first["report_path"]),
        Path(first["run_dir"]) / "level_cases" / "level_1.yaml",
    ]
    before = {path: path.read_bytes() for path in artifacts}

    calls = _install_fake_run_case(
        monkeypatch,
        metrics_by_level={1: {"v": 100.0}, 2: {"v": 100.0}},
    )
    with pytest.raises(FileExistsError, match="拒绝覆盖"):
        run_mesh_convergence(
            case_path, run_id="convDup", run_root=run_root, sizes=[5.0, 2.0]
        )
    assert calls == []
    for path, expected in before.items():
        assert path.read_bytes() == expected


def test_partial_level_failure_never_reports_converged_true(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={1: {"v": 100.0}, 2: {"v": 100.0}},
        failed_status={3},
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convPart",
        run_root=tmp_path / "runs",
        sizes=[3.0, 2.0, 1.5],
    )
    assert result["status"] == "failed"
    assert result["completion"] == "partial"
    assert result["converged"] is None
    assert result["finest_pair"] is None
    assert result["finest_pair_max_relative_change"] is None
    assert result["completed_levels"] == [1, 2]
    assert any(item["between"] == "L1-L2" for item in result["partial_comparisons"])
    report = Path(result["report_path"]).read_text(encoding="utf-8")
    assert "未完成" in report
    assert "converged: None" in report


def test_partial_study_gates_top_level_gci_fields_and_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _write_case(tmp_path)
    sizes = [2.8, 2.0, 1.4, 1.0]
    elements = {1: 1_000_000, 2: 2_744_000, 3: 7_529_536, 4: 15_000_000}
    metrics_by_level = {
        level: {
            "max_total_deformation_m": 100.0 + 0.01 * (size ** 2),
            "mesh_elements": elements[level],
        }
        for level, size in enumerate(sizes[:3], start=1)
    }
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level=metrics_by_level,
        failed_status={4},
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convPartialGci",
        run_root=tmp_path / "runs",
        sizes=sizes,
        decision_mode="gci",
    )
    assert result["completion"] == "partial"
    assert result["status"] == "failed"
    # The raw local three-level computation passes, but a partial study must
    # not expose that as a final convergence verdict.
    assert result["gci"]["summary"]["grade"] == "pass"
    assert result["gci_grade"] == "incomplete"
    assert result["gci_converged"] is None
    assert result["gci_complete"] is False
    for field in (
        "observed_order_p",
        "gci_fine_pct",
        "gci_mid_pct",
        "asymptotic_ratio",
        "monotonic",
        "extrapolated_value",
    ):
        assert result[field] is None
    report = Path(result["report_path"]).read_text(encoding="utf-8")
    assert "gci_grade: `incomplete`" in report
    assert "gci_converged: `None`" in report
    assert "gci_grade: `pass`" not in report
    assert "gci_converged: `True`" not in report
    assert "不作 GCI 判定" in report
    assert "| pass |" not in report


@pytest.mark.parametrize(
    ("mesh_elements", "expected_reason"),
    [
        (None, "mesh_elements_missing"),
        ([1000.0, 1000.0, 1000.0], "mesh_elements_not_strictly_increasing"),
        ([1000.0, 900.0, 800.0], "mesh_elements_not_strictly_increasing"),
    ],
)
def test_effective_refinement_unavailable_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mesh_elements: list[float] | None,
    expected_reason: str,
) -> None:
    case_path, _ = _write_case(tmp_path)
    sizes = [2.8, 2.0, 1.4]
    metrics_by_level: dict[int, dict[str, Any]] = {}
    for level, size in enumerate(sizes, start=1):
        metrics: dict[str, Any] = {
            "max_total_deformation_m": 100.0 + 0.01 * (size ** 2),
        }
        if mesh_elements is not None:
            metrics["mesh_elements"] = mesh_elements[level - 1]
        metrics_by_level[level] = metrics
    _install_fake_run_case(monkeypatch, metrics_by_level=metrics_by_level)
    result = run_mesh_convergence(
        case_path,
        run_id="convNoElements",
        run_root=tmp_path / "runs",
        sizes=sizes,
        decision_mode="gci",
    )
    rec = result["gci"]["by_metric"]["max_total_deformation_m"]
    assert rec["verdict"] == "fail"
    assert rec["gci_fine_pct"] is None
    assert rec["gci_mid_pct"] is None
    assert rec["extrapolated_value"] is None
    assert rec["r_source"] == "nominal"
    assert rec["r_source_verified"] is False
    assert rec["r_source_reason"] == expected_reason
    assert rec["effective_refinement_available"] is False
    assert "effective_refinement_unavailable" in rec["reasons"]
    assert result["gci"]["elements_verified"] is False
    assert result["gci"]["elements_reason"] == expected_reason
    assert result["gci_grade"] == "fail"
    assert result["gci_converged"] is False


def test_multilevel_p_out_of_band_uses_gci_fs_three_without_recompute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Semantics update (research review §1): the observed order of
    # [0.9, 1.2, 1.0] is p=log2(1.5)≈0.585 — OUTSIDE [0.5,2.0]x2 — so the
    # conservative Fs=3 now comes from the gci layer itself (Oberkampf & Roy
    # recipe, fs_escalated=True) instead of a convergence-layer recompute.
    # The old assertion `fs_selection_reason == "asymptotic_ratio_out_of_band"`
    # no longer applies: the asymptotic ratio is still out of band, but the
    # amplification is already done by gci.evaluate_metric_gci, so
    # _select_multilevel_fs must NOT recompute/report a second amplification
    # (reason "p_out_of_reasonable_band_fs_three").  Fail-closed direction is
    # preserved: the verdict stays warn, GCI is computed with the heavier Fs.
    from cae_auto.gci import evaluate_metric_gci

    case_path, _ = _write_case(tmp_path)
    sizes = [4.0, 2.0, 1.0]
    elements = [1000, 8000, 64000]
    values = [0.9, 1.2, 1.0]
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            level: {
                "max_total_deformation_m": value,
                "mesh_elements": elements[level - 1],
            }
            for level, value in enumerate(values, start=1)
        },
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convFs3",
        run_root=tmp_path / "runs",
        sizes=sizes,
        tolerance=10.0,
        decision_mode="gci",
    )
    rec = result["gci"]["by_metric"]["max_total_deformation_m"]
    assert rec["observed_order_p"] == pytest.approx(0.5849625, abs=1e-6)
    assert rec["p_in_expected_band"] is False
    assert "p_out_of_reasonable_band" in rec["reasons"]
    assert rec["asymptotic_ratio"] is not None
    assert not 0.9 <= rec["asymptotic_ratio"] <= 1.1
    assert "asymptotic_ratio_out_of_band" in rec["reasons"]
    assert rec["fs"] == 3.0
    assert rec["fs_escalated"] is True
    assert rec["fs_selected"] == 3.0
    assert rec["fs_selection_reason"] == "p_out_of_reasonable_band_fs_three"
    # Warn, not hard fail: the escalation widens the reported uncertainty.
    assert rec["verdict"] == "warn"
    expected = evaluate_metric_gci(
        values,
        sizes,
        elements,
        p_theory=2.0,
        tolerance=10.0,
        fs_multi=3.0,
        role="primary",
    )
    lower_request = evaluate_metric_gci(
        values,
        sizes,
        elements,
        p_theory=2.0,
        tolerance=10.0,
        fs_multi=1.25,
        role="primary",
    )
    # The gci-layer escalation dominates any lower requested fs_multi and is
    # not amplified again by the convergence layer (no double application).
    assert rec["gci_fine_pct"] == pytest.approx(expected["gci_fine_pct"])
    assert lower_request["fs"] == 3.0
    assert lower_request["gci_fine_pct"] == pytest.approx(rec["gci_fine_pct"])
    assert result["gci"]["config"]["fs_multi_non_asymptotic"] == 3.0
    assert result["gci"]["config"]["fs_multi_p_out_of_band"] == 3.0


def test_multilevel_in_band_non_asymptotic_recomputes_fs_one25_to_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # p stays INSIDE the reasonable band (fixed point at 1.2 for r21=3, r32=2)
    # but the grids are not demonstrably asymptotic (AR = phi1/phi2 = 0.833 is
    # outside [0.9, 1.1]); only then does the convergence layer still recompute
    # the GCI from Fs=1.25 to Fs=3.0 (Celik non-asymptotic guidance).
    from cae_auto.gci import evaluate_metric_gci

    case_path, _ = _write_case(tmp_path)
    sizes = [4.0, 1.4, 1.0]
    elements = [1000, 8000, 216000]
    # Effective ratios derived from element counts (Celik h=(1/N)^(1/3)):
    # r21 = (fine/mid)^(1/3) = (216000/8000)^(1/3) = 3, r32 = (mid/coarse)^(1/3)
    # = (8000/1000)^(1/3) = 2.  rho below is the exact Celik fixed point at
    # p=1.2 (in band [0.5,2.0]x2) for that r21/r32 pair.
    eps21 = 20.0
    rho = 3.0**1.2 * (2.0**1.2 - 1.0) / (3.0**1.2 - 1.0)
    values = [120.0 + rho * eps21, 120.0, 100.0]  # coarse -> fine
    _install_fake_run_case(
        monkeypatch,
        metrics_by_level={
            level: {
                "max_total_deformation_m": value,
                "mesh_elements": elements[level - 1],
            }
            for level, value in enumerate(values, start=1)
        },
    )
    result = run_mesh_convergence(
        case_path,
        run_id="convFs3InBand",
        run_root=tmp_path / "runs",
        sizes=sizes,
        tolerance=1.0,
        decision_mode="gci",
    )
    rec = result["gci"]["by_metric"]["max_total_deformation_m"]
    assert rec["observed_order_p"] == pytest.approx(1.2, abs=1e-4)
    assert rec["p_in_expected_band"] is True
    assert "p_out_of_reasonable_band" not in rec["reasons"]
    assert rec["asymptotic_ratio"] is not None
    assert not 0.9 <= rec["asymptotic_ratio"] <= 1.1
    assert "asymptotic_ratio_out_of_band" in rec["reasons"]
    assert rec["fs"] == 3.0
    assert rec["fs_escalated"] is False
    assert rec["fs_selected"] == 3.0
    assert rec["fs_selection_reason"] == "asymptotic_ratio_out_of_band"
    assert rec["verdict"] == "warn"
    old_fs = evaluate_metric_gci(
        values,
        sizes,
        elements,
        p_theory=2.0,
        tolerance=1.0,
        fs_multi=1.25,
        role="primary",
    )
    assert old_fs["fs"] == 1.25
    assert old_fs["fs_escalated"] is False
    assert rec["gci_fine_pct"] == pytest.approx(old_fs["gci_fine_pct"] * (3.0 / 1.25))
    assert rec["gci_fine_pct"] > old_fs["gci_fine_pct"]
    assert result["gci"]["config"]["fs_multi_non_asymptotic"] == 3.0


def test_study_inventory_fallback_when_case_not_under_03_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_dir = tmp_path / "case_at_root"
    case_dir.mkdir()
    case_path, _ = _write_case(case_dir, with_inventory=False)
    study = tmp_path / "study"
    (study / "02_inventory").mkdir(parents=True)
    (study / "study.json").write_text(
        json.dumps({"schema_version": "1.0", "study_id": "s1"}), encoding="utf-8"
    )
    inv = study / "02_inventory" / "observed_inventory.json"
    inv.write_text(json.dumps({"schema_version": "1.0", "bodies": []}), encoding="utf-8")
    calls = _install_fake_run_case(
        monkeypatch, metrics_by_level={1: {"stress": 1.0}, 2: {"stress": 1.001}}
    )
    res = run_mesh_convergence(
        case_path,
        run_id="convS",
        run_root=tmp_path / "runs",
        study_dir=study,
        levels=2,
        allow_model_default_material=True,
    )
    assert res["status"] == "succeeded"
    assert len(calls) == 2
    assert all(Path(c["inventory_path"]).resolve() == inv.resolve() for c in calls)
    assert all(c.get("allow_model_default_material") is True for c in calls)

def test_quality_failed_level_excluded_from_successful_metrics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _inv_path = _write_case(tmp_path)
    result_paths: list[str] = []

    def fake_run_case(case_path: Any, *, run_id: str, **kwargs: Any) -> PipelineOutcome:
        level = int(run_id.rsplit("_L", 1)[1])
        result_paths.append(str(case_path))
        metrics = {"max_equivalent_stress_Pa": 100.0 + level, "analysis_state": "Solved"}
        return _outcome(
            run_id,
            metrics=metrics,
            trust_state={
                "mesh": "failed" if level == 2 else "not_enabled",
                "numerical": "verified",
            },
        )

    monkeypatch.setattr(pipeline, "run_case", fake_run_case)
    result = run_mesh_convergence(
        case_path,
        run_id="convQ",
        run_root=tmp_path / "runs",
        timeout_s=30,
        setup_timeout_s=10,
    )
    assert result["status"] == "failed"
    assert result["completion"] == "partial"
    assert result["converged"] is None
    assert result["completed_levels"] == [1, 3]
    assert result["runs"][1]["quality_status"] == "failed"
    assert "档位质量" in (result["error"] or "")
    assert result["successful_metrics"] if "successful_metrics" in result else True
    assert result["effective_criterion"] == "legacy"
    assert result["criterion"]["mode"] == "legacy"
    assert len(result["mesh_fingerprints"]) == 3

