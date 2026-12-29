import re
base = r"G:\GitHub\MAVIS\ANSYS-SKILL\.venv\Lib\site-packages\ansys\mechanical\stubs\v252\Ansys\ACT\Automation\Mechanical\__init__.py"
lines = open(base, encoding="utf-8").read().splitlines()

def show_props(start_line, names):
    i = start_line - 1
    j = i + 1
    while j < len(lines) and not lines[j].startswith("class "):
        j += 1
    for k in range(i, j):
        m = re.match(r"^    def ([A-Za-z_0-9]+)\(self\) -> ([^:]+):$", lines[k])
        if m and m.group(1) in names:
            print(lines[k].strip())

print("--- MemberSizeManufacturingConstraint props ---")
show_props(3999, {"MinSize", "MaxSize", "Minimum", "Maximum", "GapSize", "ThicknessMeasureType", "ScopingMethod", "Location", "Selection"})
print("--- VolumeConstraint props ---")
show_props(126244, {"PercentageToRetain", "PercentageToRetainMin", "PercentageToRetainMax", "DefineBy", "ScopingMethod", "Selection", "Location", "EnvironmentSelection"})
print("--- OptimizationRegion additional props ---")
show_props(55010, {"BoundaryCondition", "OptimizationType", "DesignRegionLocation", "ExclusionRegionLocation", "ExclusionScopingMethod", "ExclusionThickness", "ExclusionExtension", "InitialVolumeFraction", "PenaltyFactor"})

# check setter docs for PercentageToRetain / MinSize
for needle in ["def PercentageToRetain(self", "def MinSize(self", "def MaxSize(self", "def Minimum(self", "def Maximum(self"]:
    for i, l in enumerate(lines):
        if needle in l:
            print("===", i + 1, l.strip())
            for k in range(i, min(i + 10, len(lines))):
                if lines[k].strip() and not lines[k].strip().startswith('"""'):
                    print("   ", lines[k].strip())
            print()
            break
