"""v0.9.1 门 2（case.mesh）门控、MeshOptions 解析与质量门槛的离线测试。"""

from __future__ import annotations

import importlib
import json
import shutil
from pathlib import Path

import pytest
import yaml

from cae_auto import cli, pipeline
from cae_auto.contract import load_case_file
from cae_auto.pipeline import UnsupportedPipelineCase

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "cases" / "_benchmarks" / "bolt_cover_case"


def _copy_fixture(tmp_path: Path, mesh: dict | None = None) -> Path:
    target = tmp_path / "case"
    shutil.copytree(FIXTURE, target)
    case_path = target / "case.yaml"
    if mesh is not None:
        raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
        raw["mesh"] = mesh
        case_path.write_text(
            yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
    return case_path


def _extra_doc(*, min_eq: float, max_skew: float = 0.2, nodes: int = 100, elements: int = 200) -> dict:
    return {
        "mesh_controls": {
            "expected": {
                "global_size_mm": 2.0,
                "element_order": None,
                "capture_curvature": None,
                "curvature_normal_angle_deg": None,
                "growth_rate": None,
                "refinements": [],
                "methods": [],
                "use_adaptive_sizing": False,
                "mesh_optimization": False,
                "target_quality": None,
            },
            "readback": {
                "global_size": "2 [mm]",
                "element_order": "ProgramControlled",
                "use_adaptive_sizing": "False",
                "capture_curvature": "True",
                "curvature_normal_angle": "30 [deg]",
                "growth_rate": "1.3",
                "mesh_optimization": "False",
                "target_quality": "0",
                "methods": [],
                "sizings": [],
            },
        },
        "mesh_stats": {"nodes": nodes, "elements": elements},
        "ansys_quality_stats": {
            name: {
                "count_failed": "0",
                "warning_count": "0",
                "warning_percentage_failed": "0.0",
            }
            for name in ("ElementQuality", "Skewness", "AspectRatio")
        },
        "quality": {
            "ElementQuality": {
                "metric": "ElementQuality",
                "minimum": str(min_eq),
                "maximum": "0.99",
                "average": "0.85",
                "standard_deviation": "0.02",
            },
            "Skewness": {
                "metric": "Skewness",
                "minimum": "0.01",
                "maximum": str(max_skew),
                "average": "0.1",
                "standard_deviation": "0.01",
            },
            "AspectRatio": {
                "metric": "AspectRatio",
                "minimum": "1.0",
                "maximum": "2.0",
                "average": "1.3",
                "standard_deviation": "0.1",
            },
            "JacobianRatio": {
                "metric": "JacobianRatio",
                "minimum": "1.0",
                "maximum": "1.5",
                "average": "1.1",
                "standard_deviation": "0.05",
            },
        },
    }


def test_mesh_absent_defaults_to_default_gate(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path)).case
    gate = pipeline.mesh_gate(case)
    assert gate["declared"] is False
    assert gate["decision"] == "default"
    assert gate["pending"] is False
    assert gate["options"] == ["default", "explicit", "convergence"]
    options, size = pipeline._resolve_mesh_options(case, element_size_mm=2.0)
    assert options is None
    assert size == 2.0


def test_mesh_ask_is_pending_and_blocks_plan_and_run(tmp_path: Path, capsys) -> None:
    case_path = _copy_fixture(tmp_path, mesh={"decision": "ask"})
    payload = pipeline.preview_case(case_path)
    gate = payload["mesh_gate"]
    assert gate["declared"] is True
    assert gate["decision"] == "ask"
    assert gate["pending"] is True
    assert any("mesh.decision=ask" in item for item in payload["blockers"])
    assert payload["one_shot_supported"] is False

    capsys.readouterr()
    rc = cli.main(["plan", str(case_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 3
    assert out["mesh_gate"]["pending"] is True

    case = load_case_file(case_path).case
    with pytest.raises(UnsupportedPipelineCase, match="mesh.decision=ask"):
        pipeline._resolve_mesh_options(case, element_size_mm=2.0)


def test_mesh_default_plan_not_pending(tmp_path: Path, capsys) -> None:
    case_path = _copy_fixture(tmp_path, mesh={"decision": "default"})
    capsys.readouterr()
    rc = cli.main(["plan", str(case_path)])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["mesh_gate"]["pending"] is False
    assert out["mesh_gate"]["decision"] == "default"


def test_mesh_convergence_decision_rejected_for_run_path(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "convergence"})).case
    with pytest.raises(UnsupportedPipelineCase, match="mesh-convergence"):
        pipeline._resolve_mesh_options(case, element_size_mm=2.0)


def test_resolve_mesh_options_explicit(tmp_path: Path) -> None:
    case = load_case_file(
        _copy_fixture(
            tmp_path,
            mesh={
                "decision": "explicit",
                "global_size_mm": 1.5,
                "growth_rate": 1.3,
                "capture_curvature": True,
                "curvature_normal_angle_deg": 25.0,
                "element_order": "quadratic",
                "refinements": [
                    {"target": "face", "face_ids": [3], "size_mm": 0.8, "behavior": "hard"}
                ],
            },
        )
    ).case
    options, effective = pipeline._resolve_mesh_options(case, element_size_mm=None)
    assert effective == 1.5
    assert options.growth_rate == 1.3
    assert options.capture_curvature is True
    assert options.curvature_normal_angle_deg == 25.0
    assert options.element_order == "quadratic"
    assert options.refinements == (
        {"target": "face", "ids": [3], "size_mm": 0.8, "behavior": "hard"},
    )


def test_curvature_angle_only_rejected_by_case_load(tmp_path: Path) -> None:
    case_path = _copy_fixture(
        tmp_path, mesh={"decision": "explicit", "curvature_normal_angle_deg": 30.0}
    )
    with pytest.raises(ValueError, match="capture_curvature: true"):
        load_case_file(case_path)


def test_explicit_curvature_capture_renders_angle(tmp_path: Path) -> None:
    from cae_auto.ansys.mesh_script import MeshOptions, render_mesh_block

    case = load_case_file(
        _copy_fixture(
            tmp_path,
            mesh={
                "decision": "explicit",
                "capture_curvature": True,
                "curvature_normal_angle_deg": 35.0,
            },
        )
    ).case
    options, _effective = pipeline._resolve_mesh_options(case, element_size_mm=None)
    assert isinstance(options, MeshOptions)
    block = render_mesh_block(options, indent="    ")
    assert "mesh.CaptureCurvature = True" in block
    assert 'mesh.CurvatureNormalAngle = Quantity(35.0, "deg")' in block


def test_resolve_mesh_options_conflict_with_cli_size(tmp_path: Path) -> None:
    case = load_case_file(
        _copy_fixture(tmp_path, mesh={"decision": "explicit", "global_size_mm": 1.5})
    ).case
    with pytest.raises(ValueError, match="网格尺寸冲突"):
        pipeline._resolve_mesh_options(case, element_size_mm=3.0)
    _, effective = pipeline._resolve_mesh_options(case, element_size_mm=1.5)
    assert effective == 1.5


def test_apply_mesh_extras_records_metrics_and_passes_gates(tmp_path: Path) -> None:
    case = load_case_file(
        _copy_fixture(
            tmp_path,
            mesh={"decision": "explicit", "quality_gates": {"min_element_quality": 0.30}},
        )
    ).case
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "mesh_extra.json").write_text(
        json.dumps(_extra_doc(min_eq=0.50)), encoding="utf-8"
    )
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is None
    assert extra["mesh_nodes"] == 100
    assert extra["mesh_elements"] == 200
    assert extra["mesh_min_element_quality"] == pytest.approx(0.50)
    assert extra["mesh_avg_element_quality"] == pytest.approx(0.85)
    assert extra["mesh_max_skewness"] == pytest.approx(0.20)
    assert extra["mesh_quality_gates_passed"] is True


def test_apply_mesh_extras_fails_quality_gate(tmp_path: Path) -> None:
    case = load_case_file(
        _copy_fixture(
            tmp_path,
            mesh={"decision": "explicit", "quality_gates": {"min_element_quality": 0.9}},
        )
    ).case
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "mesh_extra.json").write_text(
        json.dumps(_extra_doc(min_eq=0.50)), encoding="utf-8"
    )
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert extra["mesh_quality_gates_passed"] is False
    assert error is not None and "网格质量门槛未通过" in error
    assert "element_quality_min" in error


def test_apply_mesh_extras_without_gates_does_not_enforce(tmp_path: Path) -> None:
    case = load_case_file(
        _copy_fixture(tmp_path, mesh={"decision": "explicit"})
    ).case
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "mesh_extra.json").write_text(
        json.dumps(_extra_doc(min_eq=0.01)), encoding="utf-8"
    )
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is None
    assert "mesh_quality_gates_passed" not in extra
    assert extra["mesh_min_element_quality"] == pytest.approx(0.01)


def test_apply_mesh_extras_requires_extra_file(tmp_path: Path) -> None:
    case = load_case_file(
        _copy_fixture(tmp_path, mesh={"decision": "explicit"})
    ).case
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert extra == {}
    assert error is not None and "mesh_extra.json" in error


@pytest.mark.parametrize(
    ("module_name", "attr"),
    [
        ("cae_auto.meshing.common.defaults", "structural_defaults"),
        ("cae_auto.meshing.common.quality", "merge_quality_gates"),
        ("cae_auto.meshing.common.quality", "evaluate_quality_gates"),
    ],
)
def test_apply_mesh_extras_wraps_gate_exceptions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module_name: str,
    attr: str,
) -> None:
    module = importlib.import_module(module_name)

    def boom(*args, **kwargs):
        raise RuntimeError("gate boom")

    monkeypatch.setattr(module, attr, boom)
    case = load_case_file(
        _copy_fixture(
            tmp_path,
            mesh={"decision": "explicit", "quality_gates": {"min_element_quality": 0.30}},
        )
    ).case
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "mesh_extra.json").write_text(
        json.dumps(_extra_doc(min_eq=0.50)), encoding="utf-8"
    )
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error == "网格质量门槛校验/评估失败: gate boom"
    assert "mesh_quality_gates_passed" not in extra
    assert extra["mesh_nodes"] == 100
    assert extra["mesh_elements"] == 200


def test_apply_mesh_extras_invalid_gate_from_constructed_spec_returns_error(
    tmp_path: Path,
) -> None:
    from cae_auto.contract.models import MeshSpec

    case = load_case_file(
        _copy_fixture(
            tmp_path,
            mesh={"decision": "explicit", "quality_gates": {"max_skewness": 0.5}},
        )
    ).case
    # 绕过契约校验构造越界门槛，确认 _apply_mesh_extras 仍 fail-closed 返回 error 而非抛出。
    bad_spec = MeshSpec.model_construct(decision="explicit", quality_gates={"max_skewness": 1.5})
    bad_case = case.model_copy(update={"mesh": bad_spec})
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "mesh_extra.json").write_text(
        json.dumps(_extra_doc(min_eq=0.50)), encoding="utf-8"
    )
    extra, error = pipeline._apply_mesh_extras(bad_case, run_dir, {})
    assert error is not None
    assert error.startswith("网格质量门槛校验/评估失败: ")
    assert "max_skewness" in error
    assert "mesh_quality_gates_passed" not in extra


def _write_extra(run_dir: Path, doc: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "mesh_extra.json").write_text(json.dumps(doc), encoding="utf-8")


def test_apply_mesh_extras_missing_mesh_controls_fails(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    doc = _extra_doc(min_eq=0.5)
    doc.pop("mesh_controls")
    run_dir = tmp_path / "run"
    _write_extra(run_dir, doc)
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is not None and "mesh_controls" in error


def test_apply_mesh_extras_control_mismatch_fails(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    doc = _extra_doc(min_eq=0.5)
    doc["mesh_controls"]["expected"]["growth_rate"] = 1.3
    doc["mesh_controls"]["readback"]["growth_rate"] = "1.4"
    run_dir = tmp_path / "run"
    _write_extra(run_dir, doc)
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is not None and "GrowthRate" in error
    assert "mesh_nodes" in extra


def test_apply_mesh_extras_quality_error_fails_without_gates(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    doc = _extra_doc(min_eq=0.5)
    doc["quality"]["ElementQuality"]["error"] = "boom"
    run_dir = tmp_path / "run"
    _write_extra(run_dir, doc)
    _extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is not None and "ElementQuality" in error


def test_apply_mesh_extras_compute_quality_error_fails_without_gates(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    doc = _extra_doc(min_eq=0.5)
    doc["compute_quality_error"] = "RuntimeError('compute boom')"
    run_dir = tmp_path / "run"
    _write_extra(run_dir, doc)
    _extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is not None and "ComputeMeshQualityMetrics" in error


def test_apply_mesh_extras_missing_or_bad_stats_fails_without_gates(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    for index, stats in enumerate((None, {}, {"nodes": 0, "elements": 0}, {"error": "stat boom"})):
        doc = _extra_doc(min_eq=0.5)
        if stats is None:
            doc.pop("mesh_stats")
        else:
            doc["mesh_stats"] = stats
        run_dir = tmp_path / f"run{index}"
        _write_extra(run_dir, doc)
        _extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
        assert error is not None and "mesh_stats" in error


def test_apply_mesh_extras_quality_profile_thermal_uses_thermal_defaults(tmp_path: Path) -> None:
    thermal_case = load_case_file(
        _copy_fixture(
            tmp_path / "thermal",
            mesh={
                "decision": "explicit",
                "quality_profile": "thermal_solid",
                "quality_gates": {"max_aspect_ratio": 20.0},
            },
        )
    ).case
    run_thermal = tmp_path / "thermal" / "run"
    _write_extra(run_thermal, _extra_doc(min_eq=0.22))
    extra, error = pipeline._apply_mesh_extras(thermal_case, run_thermal, {})
    assert error is None
    assert extra["mesh_quality_gates_passed"] is True

    structural_case = load_case_file(
        _copy_fixture(
            tmp_path / "structural",
            mesh={
                "decision": "explicit",
                "quality_profile": "structural",
                "quality_gates": {"max_aspect_ratio": 20.0},
            },
        )
    ).case
    run_structural = tmp_path / "structural" / "run"
    _write_extra(run_structural, _extra_doc(min_eq=0.22))
    extra2, error2 = pipeline._apply_mesh_extras(structural_case, run_structural, {})
    assert error2 is not None and "网格质量门槛未通过" in error2
    assert extra2["mesh_quality_gates_passed"] is False


def test_precheck_case_mesh_refinements_rejects_bad_body_before_run(tmp_path: Path) -> None:
    case_path = _copy_fixture(
        tmp_path,
        mesh={
            "decision": "explicit",
            "refinements": [{"target": "body", "body_indices": [999], "size_mm": 0.5}],
        },
    )
    run_root = tmp_path / "runs"
    with pytest.raises(ValueError, match="mesh.refinements 预检失败"):
        pipeline.run_case(case_path, run_id="pre01", run_root=run_root)
    assert not (run_root / "case" / "pre01").exists()


def test_precheck_case_mesh_refinements_rejects_unknown_face(tmp_path: Path) -> None:
    case_path = _copy_fixture(
        tmp_path,
        mesh={
            "decision": "explicit",
            "refinements": [{"target": "face", "face_ids": [999999], "size_mm": 0.5}],
        },
    )
    with pytest.raises(ValueError, match="mesh.refinements 预检失败"):
        pipeline.run_case(case_path, run_id="pre02", run_root=tmp_path / "runs")


def _doc_with_full_controls() -> dict:
    doc = _extra_doc(min_eq=0.5)
    doc["mesh_controls"]["expected"] = {
        "global_size_mm": 1.5,
        "element_order": "quadratic",
        "capture_curvature": True,
        "curvature_normal_angle_deg": 25.0,
        "growth_rate": 1.3,
        "refinements": [
            {"target": "face", "ids": [3], "size_mm": 0.8, "behavior": "hard"}
        ],
        "methods": [],
        "use_adaptive_sizing": False,
        "mesh_optimization": False,
        "target_quality": None,
    }
    doc["mesh_controls"]["readback"] = {
        "global_size": "1.5 [mm]",
        "element_order": "Quadratic",
        "use_adaptive_sizing": "False",
        "capture_curvature": "True",
        "curvature_normal_angle": "25 [deg]",
        "growth_rate": "1.3",
        "mesh_optimization": "False",
        "target_quality": "0",
        "methods": [],
        "sizings": [
            {
                "target": "face",
                "selected_entity_ids": [3],
                "readback": {
                    "name": "Face Sizing",
                    "type": "ElementSize",
                    "element_size": "0.8 [mm]",
                    "behavior": "Hard",
                    "suppressed": "False",
                    "location_ids": [3],
                },
            }
        ],
    }
    return doc


def test_apply_mesh_extras_full_controls_pass(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    run_dir = tmp_path / "run"
    _write_extra(run_dir, _doc_with_full_controls())
    extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is None
    assert extra["mesh_nodes"] == 100
    assert extra["mesh_min_element_quality"] == pytest.approx(0.5)


def test_apply_mesh_extras_sizing_location_mismatch_fails(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    doc = _doc_with_full_controls()
    doc["mesh_controls"]["readback"]["sizings"][0]["readback"]["location_ids"] = [4]
    run_dir = tmp_path / "run"
    _write_extra(run_dir, doc)
    _extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is not None and "refinements[0]" in error


def test_apply_mesh_extras_accepts_localized_sizing_names(tmp_path: Path) -> None:
    case = load_case_file(_copy_fixture(tmp_path, mesh={"decision": "explicit"})).case
    doc = _doc_with_full_controls()
    doc["mesh_controls"]["readback"]["sizings"][0]["readback"]["name"] = "面尺寸调整"
    run_dir = tmp_path / "run"
    _write_extra(run_dir, doc)
    _extra, error = pipeline._apply_mesh_extras(case, run_dir, {})
    assert error is None


def test_resolve_mesh_options_default_cli_2_0_conflicts_with_case_3_0(tmp_path: Path) -> None:
    case = load_case_file(
        _copy_fixture(tmp_path, mesh={"decision": "explicit", "global_size_mm": 3.0})
    ).case
    with pytest.raises(ValueError, match="网格尺寸冲突"):
        pipeline._resolve_mesh_options(case, element_size_mm=2.0)
    _, effective = pipeline._resolve_mesh_options(case, element_size_mm=None)
    assert effective == 3.0
