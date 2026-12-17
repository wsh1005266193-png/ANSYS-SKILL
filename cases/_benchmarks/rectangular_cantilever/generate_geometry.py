"""Generate the analytic rectangular cantilever STEP fixture with Gmsh OCC.

Geometry (mm): 100 long along +X, 12 wide along +Y, 12 deep along +Z.
The root face is x=0; the free-end face is x=L. This file documents the
fixture; the generated STEP is checked into input/ so solving needs no gmsh.
"""

from __future__ import annotations

from pathlib import Path

import gmsh


def main() -> None:
    target = Path(__file__).resolve().parent / "input" / "beam_100x12x12.step"
    target.parent.mkdir(parents=True, exist_ok=True)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("rectangular_cantilever")
        gmsh.model.occ.addBox(0.0, 0.0, 0.0, 100.0, 12.0, 12.0)
        gmsh.model.occ.synchronize()
        gmsh.write(str(target))
    finally:
        gmsh.finalize()
    print(target, target.stat().st_size)


if __name__ == "__main__":
    main()
