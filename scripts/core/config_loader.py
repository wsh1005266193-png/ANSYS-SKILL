"""YAML 配置加载与结构校验（方案 §6 参数化设计）。

原则：缺必填字段 → 显式报错（fail-fast，不静默补默认）；YAML 未出现的字段一律用各模块脚本内置默认并在报告标注「默认值，需复核」。
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

REQUIRED_SECTIONS: dict[str, list[str]] = {
    "mapdl_steady_struct": ["geometry", "mesh", "materials", "boundary_conditions", "solver", "outputs"],
    "mapdl_transient_struct": ["geometry", "mesh", "materials", "boundary_conditions", "loads_time_history", "solver", "outputs"],
    "mapdl_steady_thermal": ["geometry", "mesh", "materials", "boundary_conditions", "solver", "outputs"],
    "mapdl_transient_thermal": ["geometry", "mesh", "materials", "boundary_conditions", "solver", "outputs"],
    "icepak_steady": ["geometry", "heat_sources", "boundary_conditions", "mesh", "solver", "outputs"],
    "p1_modal": ["geometry", "mesh", "materials", "boundary_conditions", "solver", "outputs"],
}


def load_config(path: str | Path) -> dict:
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"配置文件不存在: {path}")
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise ValueError(f"配置文件结构错误（应为映射）: {path}")
    module = cfg.get("module")
    if not module:
        raise ValueError(f"配置缺少 module 字段: {path}")
    required = REQUIRED_SECTIONS.get(module)
    if required is None:
        raise ValueError(f"未知 module: {module}（已知: {sorted(REQUIRED_SECTIONS)}）")
    missing = [s for s in required if s not in cfg]
    if missing:
        raise ValueError(f"配置 {path.name} 缺少必填段: {missing}")
    step = (cfg.get("geometry") or {}).get("step_file")
    if step and not Path(step).is_file():
        raise FileNotFoundError(f"配置指向的 STP 文件不存在: {step}")
    return cfg


if __name__ == "__main__":
    # 自测：加载 configs/ 下全部模板
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    cfg_dir = Path(__file__).resolve().parents[2] / "configs"
    ok = True
    for f in sorted(cfg_dir.glob("*.yaml")):
        try:
            load_config(f)
            print(f"PASS {f.name}")
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"FAIL {f.name}: {e}")
    sys.exit(0 if ok else 1)
