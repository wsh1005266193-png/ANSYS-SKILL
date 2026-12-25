"""Solid-thermal mesh runner: thermal.solid spec -> Mechanical mesh-only run.

Shared staging/readback/report/manifest skeleton lives in
``common.runner_core``; this module binds thermal.solid metadata, defaults,
spec loader, planner and the Mechanical backend callables (module globals are
read at call time so existing monkeypatch points keep working).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ...backends.mechanical_study import run_mechanical_study
from ...backends.mechanical_mesh import (
    applied_control_checks,
    normalized_mesh_stats,
    read_mechanical_mesh_result,
    run_mechanical_mesh_batch,
)
from ...common.defaults import thermal_solid_defaults
from ...common.run_support import failed_manifest_info, finalize_manifest
from ...common.runner_core import (
    MESH_EVIDENCE_NAMES,
    MeshRunBackend,
    RunnerDomainMeta,
    load_inventory,
    run_mesh_core,
    run_study_core,
)
from ...common.sizing import LEVELS
from ..contract import ThermalSolidMeshSpec, load_thermal_spec
from .planner import build_thermal_solid_plan

_EVIDENCE_NAMES = MESH_EVIDENCE_NAMES

_ASSUMPTIONS = (
    "热模块-固体分支（thermal.solid）规则来自 config/mesh_defaults.yaml 的 thermal.solid 段；不引用结构模块任何规则、门槛或默认值。",
    "脚本显式关闭 UseAdaptiveSizing 并在生成后回读核对为 False：v252 默认开启自适应尺寸时，实测全局 ElementSize 会被忽略；关闭后全局尺寸才真正参与控制。",
    "默认一次单元（element_order: linear）适合纯温度场/热流梯度；若同一网格用于后续热应力，请在 spec 中改为 quadratic 并按结构兼容性另行复核。",
    "v1 不自动识别热源、热界面或对流边界；请用 refinements 显式对热源 body/面、热界面、关键薄壁/高梯度区做 face/body sizing；薄壁沿导热主方向的层数由该局部尺寸与几何厚度共同决定，需在报告中对照确认。",
    "质量门槛是热专属放宽初值（见 thermal.solid.quality_gates），仍要求网格非空、ElementQuality/Skewness/AspectRatio/JacobianRatio 全部达标；指标为 v252 Mechanical 体积网格原生指标。",
    "几何盘点 raw 数值按 spec.raw_length_unit 换算为 mm（默认 mm，本仓库 STEP 基准实测为 mm）；模型改动后应重新运行 inventory。",
    "Mechanical 宿主模板为 Steady-State Thermal 仅用于加载 Model.Mesh；本命令不求解，所生成网格同样可作为瞬态固体热分析的网格，但瞬态时间步/热容设置不在网格模块内。",
    "本机 ANSYS 为第三方整合安装（俗称学习版），许可与可用性以每次真实运行为准；结果反映本次运行实测，不保证长期许可稳定性。",
)

_DOMAIN_META = RunnerDomainMeta(
    domain="thermal-solid",
    stage_name="mesh-thermal-solid",
    study_stage_name="mesh-thermal-solid-study",
    module_title="热网格-固体分支（mesh-thermal, medium=solid）",
    backend_description="ANSYS Mechanical via Workbench (mesh-only, Steady-State Thermal template)",
    run_info_backend="ANSYS Mechanical via Workbench，Steady-State Thermal 宿主模板（网格亦适用于瞬态固体热），仅划分网格（不求解）",
    report_title="热网格（固体）报告",
    block_domain="thermal-solid",
    study_title="热网格（固体）",
    assumptions=_ASSUMPTIONS,
)


def _require_inventory(spec: Any) -> Mapping[str, Any] | None:
    """Backward-compatible helper around ``common.runner_core.load_inventory``."""
    return load_inventory(spec)


def _require_solid_spec_mesh(spec: Any) -> None:
    if not isinstance(spec, ThermalSolidMeshSpec):
        raise ValueError("run_thermal_solid_mesh 只接受 medium: solid 的 thermal spec")


def _require_solid_spec_study(spec: Any) -> None:
    if not isinstance(spec, ThermalSolidMeshSpec):
        raise ValueError("run_thermal_solid_study 只接受 medium: solid 的 thermal spec")


def _backend() -> MeshRunBackend:
    """Bind backend module globals at call time (keeps monkeypatch points live)."""
    return MeshRunBackend(
        run_batch=run_mechanical_mesh_batch,
        read_result=read_mechanical_mesh_result,
        control_checks=applied_control_checks,
        normalized_stats=normalized_mesh_stats,
        finalize_manifest=finalize_manifest,
        failed_manifest_info=failed_manifest_info,
    )


def run_thermal_solid_mesh(
    spec_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path | None = None,
    level: str = "medium",
    timeout_s: int = 900,
    setup_timeout_s: int = 600,
) -> dict[str, Any]:
    """Generate one thermal-solid mesh level in a fresh ASCII run directory."""
    return run_mesh_core(
        spec_path,
        run_id=run_id,
        run_root=run_root,
        level=level,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s,
        meta=_DOMAIN_META,
        load_spec=load_thermal_spec,
        load_defaults=thermal_solid_defaults,
        build_plan=build_thermal_solid_plan,
        backend=_backend(),
        spec_guard=_require_solid_spec_mesh,
    )


def run_thermal_solid_study(
    spec_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path | None = None,
    levels: tuple[str, ...] = LEVELS,
    timeout_s: int = 900,
    setup_timeout_s: int = 600,
) -> dict[str, Any]:
    """Run requested thermal-solid levels in ONE Workbench/Mechanical session."""
    return run_study_core(
        spec_path,
        run_id=run_id,
        run_root=run_root,
        levels=levels,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s,
        meta=_DOMAIN_META,
        load_spec=load_thermal_spec,
        load_defaults=thermal_solid_defaults,
        build_plan=build_thermal_solid_plan,
        run_study=run_mechanical_study,
        spec_guard=_require_solid_spec_study,
    )
