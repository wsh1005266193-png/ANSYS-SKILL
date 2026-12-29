import re

p = r"G:\GitHub\MAVIS\ANSYS-SKILL\.venv\Lib\site-packages\ansys\mechanical\stubs\v252\Ansys\ACT\Automation\Mechanical\Results\__init__.py"
lines = open(p, encoding="utf-8").read().splitlines()

def owner(n):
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
            out.append(m.group(1))
    return out

for n in (19879, 21133):
    print(n, lines[n - 1].strip(), "OWNER", owner(n))

for i, l in enumerate(lines):
    if l.startswith("class Smoothing("):
        print("Smoothing members:", members(i + 1))
        # show properties with types
        j = i + 1
        while j < len(lines) and not lines[j].startswith("class "):
            if "def " in lines[j]:
                print(lines[j].strip())
            j += 1
        break

# print TopologyDensity methods around 19800-19920
print("---- TopologyDensity region ----")
for k in range(19780, 19920):
    print(k + 1, lines[k])
