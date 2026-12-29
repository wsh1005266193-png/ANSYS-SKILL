import re

base = r"G:\GitHub\MAVIS\ANSYS-SKILL\.venv\Lib\site-packages\ansys\mechanical\stubs\v252\Ansys"
mech = base + r"\ACT\Automation\Mechanical\__init__.py"
lines = open(mech, encoding="utf-8").read().splitlines()

def owner(n):
    for i in range(n - 1, -1, -1):
        if lines[i].startswith("class "):
            return i + 1, lines[i]
    return None, None

for n in (11321, 15529, 15613, 68681, 80475, 29567, 103558):
    o = owner(n)
    print(n, lines[n - 1].strip(), "->", o)
    if o[0]:
        j = o[0]
        while j < len(lines) and not lines[j].startswith("class "):
            j += 1
        mem = []
        for k in range(o[0], j):
            m = re.match(r"^    def ([A-Za-z_0-9]+)\(", lines[k])
            if m:
                mem.append(m.group(1))
        noise = {"Equals","GetHashCode","GetObjectData","GetPath","GetIconFile","Activate","CopyTo","GetDetailsView","GroupAllSimilarChildren","GroupSimilarObjects","GetPropertyName","GetPropertyValue","IsPropertyVisible","IsPropertyEditable","GetChildren","Delete","AddComment","AddFigure","AddImage","InitializeLifetimeService","CreateObjRef","GetLifetimeService","GetVisiblePropertyNames","GetVisibleProperties","GetAllProperties","PropertyByName","PropertyByAPIName","PropertyById","CreateParameter","GetParameter","RemoveParameter","GetAPIName","GetEnumName"}
        print("   members:", ", ".join(x for x in dict.fromkeys(mem) if x not in noise)[:2000])
    print()

# all class names containing Optimization/Optimiz/Topology/STL/Morph/Smooth
classes = [l for l in lines if l.startswith("class ") and re.search(r"Optim|Topo|STL|Smooth|Morph", l)]
print("CLASSES:")
print("\n".join(classes))
