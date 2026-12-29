import os, re

base = r"G:\GitHub\MAVIS\ANSYS-SKILL\.venv\Lib\site-packages\ansys\mechanical\stubs\v252\Ansys\ACT\Automation\Mechanical"
main = os.path.join(base, "__init__.py")
lines = open(main, encoding="utf-8").read().splitlines()

def owner_of(n):
    for i in range(n - 1, -1, -1):
        if lines[i].startswith("class "):
            return i + 1, lines[i]

def members(cls_line):
    i = cls_line - 1
    j = i + 1
    while j < len(lines) and not lines[j].startswith("class "):
        j += 1
    out = []
    for k in range(i, j):
        m = re.match(r"^    def ([A-Za-z_0-9]+)\(", lines[k])
        if m:
            out.append((k + 1, m.group(1)))
    return out

for needle in ("ExportTopologyFile", "def TopologyResult", "AddTopologyDensity"):
    for i, l in enumerate(lines):
        if needle in l:
            o = owner_of(i + 1)
            print("NEEDLE", needle, "line", i + 1, "OWNER", o)
            if o[0] == 70300:
                pass
            if o[0]:
                # print topology-ish members of owner
                mem = members(o[0])
                keys = [x for x in mem if re.search(r"Topo|Iter|Export|Smooth|Density|Solution|Output|Result|STL", x[1], re.I)]
                print("  ", [(a, b) for a, b in dict.fromkeys(keys)])
            print()
            break

# AnalysisSettings class
for i, l in enumerate(lines):
    if l.startswith("class AnalysisSettings("):
        mem = members(i + 1)
        print("AnalysisSettings keys:", [(a, b) for a, b in mem if re.search(r"Topo|Iter|Optim|Smooth|Export|Density|Save|Output", b, re.I)])
        break

# Results package
res_main = os.path.join(base, "Results", "__init__.py")
if os.path.exists(res_main):
    rl = open(res_main, encoding="utf-8").read().splitlines()
    for i, l in enumerate(rl):
        if l.startswith("class TopologyDensity("):
            j = i + 1
            while j < len(rl) and not rl[j].startswith("class "):
                j += 1
            mem = []
            for k in range(i, j):
                m = re.match(r"^    def ([A-Za-z_0-9]+)\(", rl[k])
                if m:
                    mem.append(m.group(1))
            noise = {"Equals","GetHashCode","GetObjectData","GetPath","GetIconFile","Activate","CopyTo","GetDetailsView","GroupAllSimilarChildren","GroupSimilarObjects","GetPropertyName","GetPropertyValue","IsPropertyVisible","IsPropertyEditable","GetChildren","Delete","AddComment","AddFigure","AddImage","InitializeLifetimeService","CreateObjRef","GetLifetimeService","GetVisiblePropertyNames","GetVisibleProperties","GetAllProperties","PropertyByName","PropertyByAPIName","PropertyById","CreateParameter","GetParameter","RemoveParameter","GetAPIName","GetEnumName"}
            print("TopologyDensity members:", ", ".join(x for x in dict.fromkeys(mem) if x not in noise))
            break
else:
    print("Results package missing", os.listdir(base))
