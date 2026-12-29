"""Generate the two-segment series-bar STEP fixture for Lane H.

Geometry (raw CAD mm): two 10 x 10 mm square bars in series along X, sharing
the conformal interface plane x=40 mm.

* Bar A: x in [0, 40] mm, volume 4000 mm^3 -> intended material CAE_AL_E70
* Bar B: x in [40, 100] mm, volume 6000 mm^3 -> intended material CAE_MG_E45

The OCC fragment keeps the shared interface conformal so both solids mesh and
solve together.  This fixture is new and independent of the earlier
G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto//probes//materials_import_fixture//two_bar.step probe
(even though the geometry parameters are the same benchmark definition).
"""

from __future__ import annotations

import math
import os
import re
import tempfile
from pathlib import Path

import gmsh

FIXTURE_DIR = Path(__file__).resolve().parent
TARGET = FIXTURE_DIR / "input" / "two_bar_multimaterial.step"
EXPECTED_VOLUMES_MM3 = (4000.0, 6000.0)
_SI_MM_RE = re.compile(r"SI_UNIT\s*\(\s*\.MILLI\.\s*,\s*\.METRE\.\s*\)")
_CONV_MM_RE = re.compile(
    r"CONVERSION_BASED_UNIT\s*\(\s*'(?:MILLIMETRE|MILLIMETER|MM)'", re.IGNORECASE
)


def _verify_parts(parts: list[tuple[float, tuple[float, float, float, float, float, float]]]) -> None:
    """校验两段串联梁的体积与包围盒（按 x 排序：Bar_AL 4000、Bar_MG 6000）。"""
    if len(parts) != 2:
        raise RuntimeError(f"expected exactly 2 volumes, got {parts!r}")
    ordered = sorted(parts, key=lambda item: item[1][0])
    for (volume, bbox), expected_volume in zip(ordered, EXPECTED_VOLUMES_MM3):
        if not math.isfinite(volume) or abs(volume - expected_volume) > 1e-4 * expected_volume:
            raise RuntimeError(
                f"volume {volume:.6f} != expected {expected_volume:.6f} mm^3; bbox={bbox}"
            )
        if abs(bbox[0]) > 1e-3:
            raise RuntimeError(f"Bar_AL xmin={bbox[0]:.6f} != 0")
    bar_a, bar_b = ordered
    a_bbox, b_bbox = bar_a[1], bar_b[1]
    if abs(a_bbox[3] - 40.0) > 1e-3 or abs(b_bbox[0] - 40.0) > 1e-3:
        raise RuntimeError(f"两段分界不在 x=40: A={a_bbox} B={b_bbox}")
    if abs(b_bbox[3] - 100.0) > 1e-3:
        raise RuntimeError(f"Bar_MG xmax={b_bbox[3]:.6f} != 100")
    for bbox in (a_bbox, b_bbox):
        # y/z 方向均为 10 mm 方截面，位于 [0,10]
        for got, expected in ((bbox[1], 0.0), (bbox[2], 0.0), (bbox[4], 10.0), (bbox[5], 10.0)):
            if abs(got - expected) > 1e-3:
                raise RuntimeError(f"截面包围盒异常: {bbox}")


def _verify_readback(path: Path, expected_count: int) -> list[tuple[float, tuple[float, ...]]]:
    """在已初始化 gmsh 会话内重新导入生成文件并取回各体体积/包围盒。"""
    text = path.read_text(encoding="utf-8", errors="ignore")
    if "ISO-10303-21" not in text[:200]:
        raise RuntimeError("生成的文件不是 STEP（缺失 ISO-10303-21 头）")
    if not (_SI_MM_RE.search(text) or _CONV_MM_RE.search(text)):
        raise RuntimeError("STEP 未声明 mm 长度单位，fixture 单位不确定")
    gmsh.model.add("verify_two_bar")
    gmsh.model.occ.importShapes(str(path))
    gmsh.model.occ.synchronize()
    volumes = gmsh.model.getEntities(3)
    if len(volumes) != expected_count:
        raise RuntimeError(f"回读期望 {expected_count} 个 volume，实际 {len(volumes)}")
    parts = []
    for dim, tag in volumes:
        mass = float(gmsh.model.occ.getMass(dim, tag))
        bbox = tuple(float(v) for v in gmsh.model.getBoundingBox(dim, tag))
        parts.append((mass, bbox))
    return parts


def main() -> int:
    if TARGET.exists():
        raise FileExistsError(f"refusing to overwrite existing fixture: {TARGET}")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=".two_bar_", suffix=".step", dir=str(TARGET.parent)
    )
    os.close(fd)
    tmp = Path(temp_name)
    tmp.unlink()
    try:
        gmsh.initialize()
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.model.add("two_bar_multimaterial")
            a = gmsh.model.occ.addBox(0.0, 0.0, 0.0, 40.0, 10.0, 10.0)
            b = gmsh.model.occ.addBox(40.0, 0.0, 0.0, 60.0, 10.0, 10.0)
            gmsh.model.occ.fragment([(3, a)], [(3, b)])
            gmsh.model.occ.synchronize()
            volumes = gmsh.model.getEntities(3)
            if len(volumes) != 2:
                raise RuntimeError(f"expected exactly 2 volumes, got {volumes!r}")
            parts: list[tuple[float, tuple[float, float, float, float, float, float]]] = []
            for dim, tag in volumes:
                xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(dim, tag)
                volume = float(gmsh.model.occ.getMass(dim, tag))
                parts.append((volume, (xmin, ymin, zmin, xmax, ymax, zmax)))
                print(
                    f"volume tag={tag} bbox=({xmin:.4f},{ymin:.4f},{zmin:.4f})-"
                    f"({xmax:.4f},{ymax:.4f},{zmax:.4f}) volume={volume:.6f}"
                )
            _verify_parts(parts)
            for dim, tag in volumes:
                xmin = gmsh.model.getBoundingBox(dim, tag)[0]
                gmsh.model.setEntityName(dim, tag, "Bar_AL" if xmin < 1.0 else "Bar_MG")
            gmsh.write(str(tmp))
            readback = _verify_readback(tmp, expected_count=2)
            _verify_parts(readback)
        finally:
            gmsh.finalize()
        if TARGET.exists():
            raise FileExistsError(f"refusing to overwrite existing fixture: {TARGET}")
        os.replace(tmp, TARGET)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    print(f"{TARGET} {TARGET.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
