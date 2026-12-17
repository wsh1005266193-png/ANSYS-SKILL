"""Generate the two-segment series-bar STEP fixture for Lane H.

Geometry (raw CAD mm): two 10 x 10 mm square bars in series along X, sharing
the conformal interface plane x=40 mm.

* Bar A: x in [0, 40] mm, volume 4000 mm^3 -> intended material CAE_AL_E70
* Bar B: x in [40, 100] mm, volume 6000 mm^3 -> intended material CAE_MG_E45

The OCC fragment keeps the shared interface conformal so both solids mesh and
solve together.  This fixture is new and independent of the earlier
G:\\ansys_work\\cae_auto\\probes\\materials_import_fixture\\two_bar.step probe
(even though the geometry parameters are the same benchmark definition).
"""

from __future__ import annotations

from pathlib import Path

import gmsh

FIXTURE_DIR = Path(__file__).resolve().parent
TARGET = FIXTURE_DIR / "input" / "two_bar_multimaterial.step"


def main() -> int:
    if TARGET.exists():
        raise FileExistsError(f"refusing to overwrite existing fixture: {TARGET}")
    TARGET.parent.mkdir(parents=True, exist_ok=True)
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
        for dim, tag in volumes:
            xmin, ymin, zmin, xmax, ymax, zmax = gmsh.model.getBoundingBox(dim, tag)
            volume = gmsh.model.occ.getMass(dim, tag)
            gmsh.model.setEntityName(dim, tag, "Bar_AL" if xmin < 1.0 else "Bar_MG")
            print(
                f"volume tag={tag} bbox=({xmin:.4f},{ymin:.4f},{zmin:.4f})-"
                f"({xmax:.4f},{ymax:.4f},{zmax:.4f}) volume={volume:.6f}"
            )
        gmsh.write(str(TARGET))
    finally:
        gmsh.finalize()
    print(f"{TARGET} {TARGET.stat().st_size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
