"""回归测试：链式路由 mesh_options 透传/落盘校验（A1）与网格契约约束（A2/A3）。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from cae_auto import pipeline
from cae_auto.ansys import modal_shock as modal_shock_module
from cae_auto.ansys import thermal_static_chain as thermal_static_chain_module
from cae_auto.ansys import thermal_structural as thermal_structural_module
from cae_auto.ansys.mechanical_static_loads import (
    ForceLoad as ChainForceLoad,
)
from cae_auto.ansys.mechanical_static_loads import (
    GravityLoad as ChainGravityLoad,
)
from cae_auto.ansys.mesh_script import MESH_CONTROLS_MARKER, MeshOptions
from cae_auto.ansys.modal_shock import (
    OUTPUT_EQUIVALENT_STRESS,
    ModalShockSetup,
    SRSPoint,
)
from cae_auto.ansys.thermal_static_chain import (
    ThermalStaticChainSetup,
    UnifiedMaterialOverride,
)
from cae_auto.ansys.thermal_structural import ThermalStructuralSetup
from cae_auto.ansys.workbench_batch import WorkbenchBatchResult
from cae_auto.contract.models import MeshSpec

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"


class _StopBeforeRunWB(RuntimeError):
    pass


def _stop_before_runwb(*args, **kwargs):
    raise _StopBeforeRunWB("STOP_BEFORE_RUNWB")


def _mesh_options() -> MeshOptions:
    return MeshOptions(
        growth_rate=1.2,
        capture_curvature=True,
        curvature_normal_angle_deg=30.0,
        element_order="quadratic",
        refinements=(
            {"target": "face", "ids": [24, 25], "size_mm": 0.8, "behavior": "hard"},
        ),
        write_quality=True,
    )


def _modal_shock_config() -> ModalShockSetup:
    return ModalShockSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        srs_points=(
            SRSPoint(20.0, 0.2),
            SRSPoint(500.0, 1.0),
            SRSPoint(5000.0, 2.5),
        ),
        direction="Y",
        element_size_mm=2.0,
        damping_ratio=0.02,
        mode_combination="CQC",
        outputs=(OUTPUT_EQUIVALENT_STRESS,),
        maximum_modes=6,
        result_prefix="shock_case_01",
    )


def _thermal_structural_config() -> ThermalStructuralSetup:
    return ThermalStructuralSetup(
        active_body_indices=(0,),
        temperature_face_ids=(24,),
        temperature_C=25.0,
        heat_flow_face_ids=(25,),
        heat_flow_W=10.0,
        fixed_face_ids=(24,),
        insulated_face_ids=(26, 27, 28, 29),
        probe_face_ids=(25,),
        element_size_mm=2.0,
        reference_temperature_C=25.0,
        result_prefix="thermal_struct",
    )


def _thermal_static_chain_config() -> ThermalStaticChainSetup:
    return ThermalStaticChainSetup(
        active_body_indices=(0,),
        fixed_face_ids=(24,),
        element_size_mm=2.0,
        temperature_C=25.0,
        body_heat_power_W=10.0,
        body_volume_m3=1.44e-5,
        insulated_face_ids=(25, 26, 27, 28, 29),
        reference_temperature_C=25.0,
        gravity=ChainGravityLoad(9.80665, (0.0, -1.0, 0.0)),
        forces=(ChainForceLoad((25,), (0.0, -20.0, 0.0)),),
        material=UnifiedMaterialOverride(
            "AL-LIKE-K121", 70.0e9, 0.33, 2700.0, 121.0, 900.0
        ),
    )


# ---------------------------------------------------------------------------
# A1：三个专用 runner 把 mesh_options 传给内部 render_*_setup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("module", "runner_name", "config_factory"),
    [
        (modal_shock_module, "run_modal_shock_linked", _modal_shock_config),
        (
            thermal_structural_module,
            "run_thermal_structural_coupled",
            _thermal_structural_config,
        ),
        (
            thermal_static_chain_module,
            "run_thermal_static_chain",
            _thermal_static_chain_config,
        ),
    ],
)
def test_dedicated_runner_writes_mesh_controls_into_mech_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    module,
    runner_name: str,
    config_factory,
) -> None:
    geometry = tmp_path / "model.stp"
    geometry.write_text("fake geometry for offline render test\n", encoding="ascii")
    run_dir = tmp_path / f"run_{runner_name}"
    monkeypatch.setattr(module, "workbench_executable", _stop_before_runwb)

    with pytest.raises(_StopBeforeRunWB):
        getattr(module, runner_name)(
            run_dir,
            geometry_file=geometry,
            config=config_factory(),
            mesh_options=_mesh_options(),
        )

    setup_path = run_dir / "mech_setup.py"
    assert setup_path.is_file()
    script = setup_path.read_text(encoding="ascii")
    assert "# " + MESH_CONTROLS_MARKER in script
    assert "mesh.AddSizing()" in script
    assert "mesh.ElementOrder = ElementOrder.Quadratic" in script
    assert "mesh.CaptureCurvature = True" in script
    assert "mesh.CurvatureNormalAngle" in script


# ---------------------------------------------------------------------------
# A1：pipeline.run_case 在三条链式路由传 mesh_options，并校验落盘 mech_setup.py
# ---------------------------------------------------------------------------


def _fake_linked_batch(run_dir: Path, kwargs: dict, *, setup_text: str, extra_files: dict | None = None) -> WorkbenchBatchResult:
    run_dir.mkdir(parents=True, exist_ok=True)
    input_dir = run_dir / "input"
    input_dir.mkdir(exist_ok=True)
    shutil.copy2(kwargs["geometry_file"], input_dir / "model.stp")
    (run_dir / "mech_setup.py").write_text(setup_text, encoding="ascii")
    defaults = {
        "journal.wbjn": "# fake journal",
        "unit_sync.py": "# fake unit sync",
        "unit_system.txt": "requested=StandardNMM" + chr(10) + "after=StandardNMM",
        "DONE": "ok",
    }
    merged = dict(defaults)
    merged.update(extra_files or {})
    for name, payload in merged.items():
        target = run_dir / name
        if isinstance(payload, str):
            target.write_text(payload, encoding="utf-8")
        else:
            target.write_text(json.dumps(payload), encoding="utf-8")
    return WorkbenchBatchResult(
        returncode=0,
        timed_out=False,
        duration_s=0.1,
        round_dir=str(run_dir),
        done=True,
        failed_marker=False,
        journal_log="",
        stdout_path="",
        stderr_path="",
    )


def _prepare_shock_case(tmp_path: Path) -> tuple[Path, bool]:
    case_path = tmp_path / "cases" / "shock_srs_case" / "case.yaml"
    shutil.copytree(BENCH / "shock_srs_case", case_path.parent)
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    raw["mesh"] = {"decision": "explicit", "global_size_mm": 1.75}
    case_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return case_path, False


def _prepare_coupled_case(tmp_path: Path) -> tuple[Path, bool]:
    case_path = tmp_path / "cases" / "coupled_thermal_case" / "case.yaml"
    shutil.copytree(BENCH / "coupled_thermal_case", case_path.parent)
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    raw["mesh"] = {"decision": "explicit", "global_size_mm": 1.75}
    case_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return case_path, True


def _prepare_thermal_chain_case(tmp_path: Path) -> tuple[Path, bool]:
    case_path = tmp_path / "cases" / "thermal_case" / "case.yaml"
    shutil.copytree(BENCH / "thermal_case", case_path.parent)
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    raw["case_id"] = "chain_mesh_bug"
    raw["materials"] = [
        {
            "target": "body:beam",
            "grade": "AL-LIKE-K121",
            "properties": {
                "youngs_modulus_Pa": 70.0e9,
                "poisson_ratio": 0.33,
                "density_kg_m3": 2700.0,
                "thermal_conductivity_W_mK": 121.0,
                "specific_heat_J_kgK": 900.0,
            },
        }
    ]
    raw["loads"] = [
        {"type": "force", "target": "face:F_tip", "vector_N": [0.0, -20.0, 0.0]}
    ]
    raw["gravity"] = {"direction": [0.0, -1.0, 0.0], "acceleration_m_s2": 9.80665}
    raw["workflow"] = [
        {"id": "thermal", "kind": "steady_thermal"},
        {"id": "static", "kind": "static_structural", "depends_on": ["thermal"]},
    ]
    raw["selection_rules"]["face:F_tip"] = {
        "mode": "body_extreme_centroid",
        "bodies": [0],
        "axis": "X",
        "side": "max",
        "tolerance_raw": 1.0e-6,
        "min_area_raw": 100.0,
    }
    raw["mesh"] = {"decision": "explicit", "global_size_mm": 1.75}
    case_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return case_path, False


@pytest.mark.parametrize(
    ("prepare", "runner_attr", "allow_default"),
    [
        (_prepare_shock_case, "run_modal_shock_linked", False),
        (_prepare_coupled_case, "run_thermal_structural_coupled", True),
        (_prepare_thermal_chain_case, "run_thermal_static_chain", False),
    ],
)
def test_run_case_passes_mesh_options_to_linked_runner_and_rejects_markerless_setup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    prepare,
    runner_attr: str,
    allow_default: bool,
) -> None:
    case_path, _ = prepare(tmp_path)
    captured: dict = {}

    def fake_runner(run_dir, **kwargs):
        captured.update(kwargs)
        return _fake_linked_batch(
            Path(run_dir), kwargs, setup_text="# legacy setup without mesh controls\n"
        )

    monkeypatch.setattr(pipeline, runner_attr, fake_runner)
    outcome = pipeline.run_case(
        case_path,
        run_id="meshmarker01",
        run_root=tmp_path / "runs",
        allow_model_default_material=allow_default,
    )

    assert isinstance(captured["mesh_options"], MeshOptions)
    assert captured["mesh_options"].write_quality is True
    assert captured["config"] is not None
    assert outcome.status == "failed"
    assert outcome.transport_ok is False
    assert "mesh_options 未生效：实际 mech_setup.py 缺少网格控制标记" in (outcome.error or "")
    assert MESH_CONTROLS_MARKER in (outcome.error or "")
    assert Path(outcome.manifest_path).is_file()
    assert outcome.manifest_verified is True


def test_run_case_accepts_persisted_mech_setup_with_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_path, _ = _prepare_shock_case(tmp_path)
    raw = {
        "setup_complete": "1",
        "final_rs_directional_deformation_maximum": "1.0E-07 [m]",
        "final_rs_equivalent_stress_maximum": "1.0E5 [Pa]",
        "final_modal_state": "Solved",
        "final_rs_state": "Solved",
    }
    after = {"readback_status": "OK", "analysis_state": "Solved", "solution_state": "Solved", "responsespectrum_result_DirectionalDeformation_maximum": "1.0E-07 [m]", "responsespectrum_result_EquivalentStressRS_maximum": "1.0E5 [Pa]"}
    extra = {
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
        "mesh_stats": {"nodes": 100, "elements": 200},
        "quality": {
            "ElementQuality": {"metric": "ElementQuality", "minimum": "0.5", "maximum": "0.99", "average": "0.85"},
            "Skewness": {"metric": "Skewness", "minimum": "0.01", "maximum": "0.2"},
            "AspectRatio": {"metric": "AspectRatio", "minimum": "1.0", "maximum": "2.0"},
            "JacobianRatio": {"metric": "JacobianRatio", "minimum": "1.0", "maximum": "1.5"},
        },
    }

    def fake_runner(run_dir, **kwargs):
        return _fake_linked_batch(
            Path(run_dir),
            kwargs,
            setup_text="# " + MESH_CONTROLS_MARKER + "\n",
            extra_files={
                "results.json": raw,
                "results_after_update.json": after,
                "mesh_extra.json": extra,
            },
        )

    monkeypatch.setattr(pipeline, "run_modal_shock_linked", fake_runner)
    outcome = pipeline.run_case(
        case_path,
        run_id="meshok01",
        run_root=tmp_path / "runs",
    )
    assert outcome.status == "succeeded"
    assert outcome.transport_ok is True
    assert outcome.manifest_verified is True
    assert outcome.metrics["mesh_nodes"] == 100
    assert outcome.metrics["mesh_elements"] == 200


# ---------------------------------------------------------------------------
# A2/A3：契约约束的补充回归（与逐键用例互补）
# ---------------------------------------------------------------------------


def test_quality_gate_out_of_range_does_not_reach_consumer() -> None:
    # 复现证据里的 max_skewness=1.5：契约层即拒绝，不再等到 _apply_mesh_extras 才抛。
    with pytest.raises(ValidationError) as exc_info:
        MeshSpec(decision="explicit", quality_gates={"max_skewness": 1.5})
    assert "max_skewness" in str(exc_info.value)


def test_curvature_angle_requires_capture_curvature_message() -> None:
    with pytest.raises(ValidationError) as exc_info:
        MeshSpec(decision="explicit", curvature_normal_angle_deg=30.0)
    assert "capture_curvature: true" in str(exc_info.value)
