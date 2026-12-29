import re

base = r"G:\GitHub\MAVIS\ANSYS-SKILL\.venv\Lib\site-packages\ansys\mechanical\stubs\v252\Ansys"
mech = base + r"\ACT\Automation\Mechanical\__init__.py"
enums = base + r"\Mechanical\DataModel\Enums\__init__.py"

lines = open(mech, encoding="utf-8").read().splitlines()

for name in [
    "OptimizationRegion",
    "Objective",
    "VolumeConstraint",
    "MassConstraint",
    "MemberSizeManufacturingConstraint",
    "TopologyDensity",
]:
    for i, l in enumerate(lines):
        if l.startswith("class " + name + "("):
            j = i + 1
            while j < len(lines) and not lines[j].startswith("class "):
                j += 1
            mem = []
            for k in range(i + 1, j):
                m = re.match(r"^    def ([A-Za-z_0-9]+)\(", lines[k])
                if m:
                    mem.append(m.group(1))
            noise = {
                "Equals", "GetHashCode", "GetObjectData", "GetPath", "GetIconFile",
                "Activate", "CopyTo", "GetDetailsView", "GroupAllSimilarChildren",
                "GroupSimilarObjects", "GetPropertyName", "GetPropertyValue",
                "IsPropertyVisible", "IsPropertyEditable", "GetChildren", "Delete",
                "AddComment", "AddFigure", "AddImage", "InitializeLifetimeService",
                "CreateObjRef", "GetLifetimeService", "GetVisiblePropertyNames",
                "GetVisibleProperties", "GetAllProperties", "PropertyByName",
                "PropertyByAPIName", "PropertyById", "CreateParameter",
                "GetParameter", "RemoveParameter", "GetAPIName", "GetEnumName",
            }
            uniq = [x for x in dict.fromkeys(mem) if x not in noise]
            print("===", name, "line", i + 1)
            print(", ".join(uniq))
            print()
            break

for i, l in enumerate(lines):
    if re.search(r"def (AddSmoothing|RemoveSmoothing|Smoothing|ExportStl|AddTopologyOptimizationAnalysis|AddOptimizationRegion)\b", l):
        print("METHOD", i + 1, l.strip())

print("=== enums ===")
elines = open(enums, encoding="utf-8").read().splitlines()
for name in [
    "BoundaryConditionType", "OptimizationType", "ObjectiveType",
    "ManuMemberSizeControlledType", "MemberSizeMeasurementType",
    "TopologyOptimizationResultShowType", "GeometryDefineByType",
    "OptimizationResponseConstraintType", "ObjectiveWorksheetType",
]:
    for i, l in enumerate(elines):
        if l.startswith("class " + name + "("):
            j = i + 1
            while j < len(elines) and not elines[j].startswith("class "):
                j += 1
            vals = [x.strip() for x in elines[i + 1:j] if "=" in x]
            print("===", name)
            print(" | ".join(vals))
            print()
            break
