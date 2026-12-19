"""Generate the analytic rectangular cantilever STEP fixture with Gmsh OCC.

Geometry (mm): 100 long along +X, 12 wide along +Y, 12 deep along +Z.
The root face is x=0; the free-end face is x=L. This file documents the
fixture; the generated STEP is checked into input/ so solving needs no gmsh.

写盘前先写临时文件并回读校验 mm 单位、包围盒与体积，默认拒绝覆盖已入库 fixture。
"""

from __future__ import annotations

import argparse
import os
import re
import tempfile
from pathlib import Path

import gmsh

FIXTURE_DIR = Path(__file__).resolve().parent
TARGET = FIXTURE_DIR / "input" / "beam_100x12x12.step"
EXPECTED_BBOX_MM = (0.0, 0.0, 0.0, 100.0, 12.0, 12.0)
EXPECTED_VOLUME_MM3 = 100.0 * 12.0 * 12.0
_SI_MM_RE = re.compile(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)")
_CONV_MM_RE = re.compile(
    r"CONVERSION_BASED_UNIT\s*\(\s*'(?:MILLIMETRE|MILLIMETER|MM)'", re.IGNORECASE
)


def _verify_step_text_units(text: str) -> None:
    if "ISO-10303-21" not in text[:200]:
        raise RuntimeError("生成的文件不是 STEP（缺失 ISO-10303-21 头）")
    if not (_SI_MM_RE.search(text) or _CONV_MM_RE.search(text)):
        raise RuntimeError("STEP 未声明 mm 长度单位，fixture 单位不确定")


def _verify_readback(path: Path) -> None:
    """在已初始化的 gmsh 会话内回读生成文件并校验体积/包围盒。"""
    _verify_step_text_units(path.read_text(encoding="utf-8", errors="ignore"))
    gmsh.model.add("verify_rectangular_cantilever")
    gmsh.model.occ.importShapes(str(path))
    gmsh.model.occ.synchronize()
    volumes = gmsh.model.getEntities(3)
    if len(volumes) != 1:
        raise RuntimeError(f"回读期望 1 个 volume，实际 {len(volumes)}")
    dim, tag = volumes[0]
    volume = float(gmsh.model.occ.getMass(dim, tag))
    bbox = tuple(float(v) for v in gmsh.model.getBoundingBox(dim, tag))
    if abs(volume - EXPECTED_VOLUME_MM3) > 1e-4 * EXPECTED_VOLUME_MM3:
        raise RuntimeError(
            f"回读体积 {volume:.6f} 与期望 {EXPECTED_VOLUME_MM3:.6f} mm^3 不一致（单位/几何异常）"
        )
    for got, expected in zip(bbox, EXPECTED_BBOX_MM):
        if abs(got - expected) > 1e-3:
            raise RuntimeError(f"回读包围盒 {bbox} 与期望 {EXPECTED_BBOX_MM} 不一致")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成矩形悬臂 STEP fixture")
    parser.add_argument("--force", action="store_true", help="允许覆盖已存在的 fixture")
    args = parser.parse_args(argv)
    target = TARGET
    if target.exists() and not args.force:
        raise FileExistsError(
            f"refusing to overwrite existing fixture: {target}（如确需重建请加 --force）"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".beam_100x12x12_", suffix=".step", dir=str(target.parent)
    )
    os.close(fd)
    tmp = Path(temp_name)
    tmp.unlink()
    try:
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add("rectangular_cantilever")
            gmsh.model.occ.addBox(0.0, 0.0, 0.0, 100.0, 12.0, 12.0)
            gmsh.model.occ.synchronize()
            gmsh.write(str(tmp))
            _verify_readback(tmp)
        finally:
            gmsh.finalize()
        if target.exists() and not args.force:
            raise FileExistsError(f"refusing to overwrite existing fixture: {target}")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    print(target, target.stat().st_size)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
