import gmsh
from pathlib import Path

out = Path(__file__).resolve().parent / "input" / "bolt_cover_case.step"
gmsh.initialize()
gmsh.option.setNumber("General.Terminal", 0)
occ = gmsh.model.occ
base = occ.addBox(0.0, 0.0, 0.0, 60.0, 40.0, 10.0)
cover = occ.addBox(0.0, 0.0, 10.0, 60.0, 40.0, 4.0)
holes = [(15.0, 15.0), (45.0, 15.0), (15.0, 25.0), (45.0, 25.0)]
for x, y in holes:
    base_hole = occ.addCylinder(x, y, -1.0, 0.0, 0.0, 12.0, 1.65)
    occ.cut([(3, base)], [(3, base_hole)])
    cover_hole = occ.addCylinder(x, y, 9.0, 0.0, 0.0, 6.0, 2.25)
    occ.cut([(3, cover)], [(3, cover_hole)])
occ.synchronize()
gmsh.write(str(out))
gmsh.finalize()
print(out, out.stat().st_size)
