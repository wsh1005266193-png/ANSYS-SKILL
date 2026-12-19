"""Mechanical geometry inventory for stable body/face selection evidence."""

from __future__ import annotations

from pathlib import Path

_SCRIPT = r'''"""CAE-AUTO read-only Mechanical geometry inventory (IronPython 2.7 compatible)."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
OUT_PATH = os.path.join(RD, "inventory.json")
STATUS_PATH = os.path.join(RD, "mech_status.txt")
ERROR_PATH = os.path.join(RD, "inventory_error.txt")


def clean(text):
    try:
        return unicode(text).replace(u"\x00", u"").strip()
    except Exception:
        return str(text)


def as_float(value):
    try:
        return float(value)
    except Exception:
        return None


def vec3(value):
    try:
        return [float(value.X), float(value.Y), float(value.Z)]
    except Exception:
        try:
            return [float(value[0]), float(value[1]), float(value[2])]
        except Exception:
            return None


try:
    model = ExtAPI.DataModel.Project.Model
    bodies = list(model.Geometry.GetChildren(DataModelObjectCategory.Body, True))
    if not bodies:
        raise RuntimeError("no bodies in imported Mechanical model")
    records = []
    for index in range(len(bodies)):
        body = bodies[index]
        geo = body.GetGeoBody()
        vertices = []
        for vertex in list(geo.Vertices):
            vertices.append([float(vertex.X), float(vertex.Y), float(vertex.Z)])
        faces = []
        for face in list(geo.Faces):
            faces.append({
                "id": int(face.Id),
                "area_raw": as_float(getattr(face, "Area", None)),
                "centroid_raw": vec3(face.Centroid),
            })
        record = {
            "index": index,
            "name": clean(getattr(body, "Name", "")),
            "suppressed": bool(getattr(body, "Suppressed", False)),
            "vertex_count": len(vertices),
            "vertices_raw": vertices,
            "volume_raw": as_float(getattr(geo, "Volume", None)),
            "mass": clean(getattr(body, "Mass", "")),
            "face_count": len(faces),
            "faces": faces,
        }
        records.append(record)

    data = {
        "schema_version": "1.0",
        "active_units": {
            "Length": str(ExtAPI.DataModel.CurrentUnitFromQuantityName("Length")),
            "Force": str(ExtAPI.DataModel.CurrentUnitFromQuantityName("Force")),
            "Stress": str(ExtAPI.DataModel.CurrentUnitFromQuantityName("Stress")),
        },
        "raw_coordinate_note": "vertices/centroids/areas/volume are raw geometry-interface numbers; infer CAD unit before mapping selectors",
        "body_count": len(records),
        "bodies": records,
    }
    fh = open(OUT_PATH, "wb")
    try:
        fh.write(json.dumps(data, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()
    status = "OK"
except Exception as exc:
    fh = open(ERROR_PATH, "wb")
    try:
        fh.write((repr(exc) + "\n" + traceback.format_exc()).encode("utf-8"))
    finally:
        fh.close()
    status = "FAIL"

fh = open(STATUS_PATH, "wb")
try:
    fh.write(status.encode("utf-8"))
finally:
    fh.close()
'''


def mechanical_inventory_script() -> str:
    return _SCRIPT


def read_inventory(round_dir: str | Path) -> dict:
    path = Path(round_dir) / "inventory.json"
    if not path.is_file():
        raise FileNotFoundError(f"inventory.json 不存在: {path}")
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema_version") != "1.0" or not isinstance(data.get("bodies"), list):
        raise ValueError("inventory.json schema 不符合 1.0")
    if not data["bodies"]:
        raise ValueError("inventory.json 的 bodies 为空，无法作为几何盘点使用")
    if data.get("body_count") != len(data["bodies"]):
        raise ValueError(
            f"inventory.json body_count={data.get('body_count')!r} 与 bodies 长度 {len(data['bodies'])} 不一致"
        )
    return data
