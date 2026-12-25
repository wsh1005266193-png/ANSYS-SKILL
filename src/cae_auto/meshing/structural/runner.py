"""Structural mesh runner: spec -> Mechanical mesh-only run -> evidence.

Shared staging/readback/report/manifest skeleton lives in
``common.runner_core``; this module binds structural metadata, defaults, spec
loader, planner and the Mechanical backend callables (module globals are read
at call time so existing monkeypatch points keep working).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from ..backends.mechanical_study import run_mechanical_study
from ..backends.mechanical_mesh import (
    applied_control_checks,
    normalized_mesh_stats,
    read_mechanical_mesh_result,
    run_mechanical_mesh_batch,
)
from ..common.defaults import structural_defaults
from ..common.run_support import failed_manifest_info, finalize_manifest
from ..common.runner_core import (
    MESH_EVIDENCE_NAMES,
    MeshRunBackend,
    RunnerDomainMeta,
    load_inventory,
    run_mesh_core,
    run_study_core,
)
from ..common.sizing import LEVELS
from .contract import load_structural_spec
from .planner import build_structural_plan

_EVIDENCE_NAMES = MESH_EVIDENCE_NAMES

_ASSUMPTIONS = (
    "几何盘点 raw 数值按 spec.raw_length_unit 换算为 mm（默认 mm，本仓库 STEP 基准实测为 mm）；inventory 的 active_units.Length 是 Workbench 显示单位，不用于 raw 数值。模型改动后应重新运行 inventory。",
    "单元阶次、门槛、尺寸规则来自 structural 专属配置/config/mesh_defaults.yaml；与热模块互不共享。",
    "脚本显式关闭 UseAdaptiveSizing 并在生成后回读核对为 False：v252 默认开启自适应尺寸时，实测全局 ElementSize 会被忽略（本仓库 dz097 真实件 2.0/1.5/1.0 mm 在开启时得到完全相同网格）；关闭后全局尺寸才真正参与控制。",
    "质量指标为 ANSYS 2025 R2 v252 Mechanical 体积网格指标（ElementQuality/Skewness/AspectRatio/JacobianRatio）；该版本体积指标列表无 OrthogonalQuality，因此未使用正交质量。",
    "门槛值为工程初始默认值，可按 spec.quality_gates 覆盖；不等同于具体产品的验收规范。",
    "mesh-structural 只生成网格并校验质量，不启动求解；三档网格的数值收敛（如最大应力/位移）需随后用求解器对照，本运行不宣称数值收敛。",
    "本机 ANSYS 为第三方整合安装（俗称学习版），许可与可用性以每次真实运行为准；结果反映本次运行实测，不保证长期许可稳定性。",
)

_DOMAIN_META = RunnerDomainMeta(
    domain="structural",
    stage_name="mesh-structural",
    study_stage_name="mesh-structural-study",
    module_title="结构网格（mesh-structural）",
    backend_description="ANSYS Mechanical via Workbench (mesh-only)",
    run_info_backend="ANSYS Mechanical via Workbench，仅划分网格（finalize_update=False，不求解）",
    report_title="结构网格报告",
    block_domain="structural",
    study_title="结构网格",
    assumptions=_ASSUMPTIONS,
)


def _require_inventory(spec: Any) -> Mapping[str, Any] | None:
    """Backward-compatible helper around ``common.runner_core.load_inventory``."""
    return load_inventory(spec)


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


def run_structural_mesh(
    spec_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path | None = None,
    level: str = "medium",
    timeout_s: int = 900,
    setup_timeout_s: int = 600,
) -> dict[str, Any]:
    """Generate one structural mesh level in a fresh ASCII run directory."""
    return run_mesh_core(
        spec_path,
        run_id=run_id,
        run_root=run_root,
        level=level,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s,
        meta=_DOMAIN_META,
        load_spec=load_structural_spec,
        load_defaults=structural_defaults,
        build_plan=build_structural_plan,
        backend=_backend(),
    )


def run_structural_study(
    spec_path: str | Path,
    *,
    run_id: str,
    run_root: str | Path | None = None,
    levels: tuple[str, ...] = LEVELS,
    timeout_s: int = 900,
    setup_timeout_s: int = 600,
) -> dict[str, Any]:
    """Run requested levels in ONE Workbench/Mechanical session (one cold start)."""
    return run_study_core(
        spec_path,
        run_id=run_id,
        run_root=run_root,
        levels=levels,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s,
        meta=_DOMAIN_META,
        load_spec=load_structural_spec,
        load_defaults=structural_defaults,
        build_plan=build_structural_plan,
        run_study=run_mechanical_study,
    )
