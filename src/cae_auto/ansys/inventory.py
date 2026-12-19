"""Mechanical geometry inventory for stable body/face selection evidence."""

from __future__ import annotations

from pathlib import Path

_SCRIPT = r'''"""CAE-AUTO read-only Mechanical geometry inventory (IronPython 2.7 compatible)."""
import json
import math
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
        return [float(value[0]), float(value[1]), float(value[2])]
    except Exception:
        try:
            return [float(value.X), float(value.Y), float(value.Z)]
        except Exception:
            return None


def surface_type(face):
    try:
        return clean(getattr(face, "SurfaceType", ""))
    except Exception:
        return ""


def normalize(v):
    try:
        n = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        if n != n or n == float("inf") or n == float("-inf") or n <= 1e-12:
            return None
        return [v[0] / n, v[1] / n, v[2] / n]
    except Exception:
        return None


def centroid_of(points):
    if not points:
        return None
    return [
        sum(p[i] for p in points) / len(points)
        for i in range(3)
    ]


def cylinder_axis(face, centroid, radius):
    """Extract a cylinder axis point/direction from the GeoFace API.

    Full cylindrical holes expose two seam vertices whose difference is
    parallel to the axis; the shell centroid lies on the axis.  When vertices
    are unavailable, fall back to triangulation points/normals (normals are
    radial, so the cross product of two non-parallel normals is axial).
    """
    axis_dir = None
    try:
        verts = [vec3(v) for v in list(face.Vertices)]
        verts = [v for v in verts if v is not None]
        if len(verts) >= 2:
            delta = [verts[-1][i] - verts[0][i] for i in range(3)]
            axis_dir = normalize(delta)
    except Exception:
        axis_dir = None
    axis_point = list(centroid) if centroid is not None else None

    if axis_dir is None:
        try:
            raw_points = [float(x) for x in list(getattr(face, "Points", []))]
            raw_normals = [float(x) for x in list(getattr(face, "Normals", []))]
            count = min(len(raw_points), len(raw_normals)) // 3
            points = [raw_points[3 * i:3 * i + 3] for i in range(count)]
            normals = [normalize(raw_normals[3 * i:3 * i + 3]) for i in range(count)]
            pairs = [(p, n) for p, n in zip(points, normals) if n is not None]
            if pairs:
                p0, n0 = pairs[0]
                if axis_point is None:
                    candidates = [
                        [p0[i] + radius * n0[i] for i in range(3)],
                        [p0[i] - radius * n0[i] for i in range(3)],
                    ]
                    axis_point = candidates[0]
                for _p, n1 in pairs[1:]:
                    dot = n0[0] * n1[0] + n0[1] * n1[1] + n0[2] * n1[2]
                    if abs(dot) < 0.9:
                        axis_dir = normalize([
                            n0[1] * n1[2] - n0[2] * n1[1],
                            n0[2] * n1[0] - n0[0] * n1[2],
                            n0[0] * n1[1] - n0[1] * n1[0],
                        ])
                        break
                if axis_point is None and centroid is not None:
                    axis_point = list(centroid)
        except Exception:
            pass
    return axis_point, axis_dir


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
            face_record = {
                "id": int(face.Id),
                "area_raw": as_float(getattr(face, "Area", None)),
                "centroid_raw": vec3(face.Centroid),
                "surface_type": surface_type(face),
            }
            if "Cylinder" in face_record["surface_type"]:
                radius_raw = as_float(getattr(face, "Radius", None))
                if radius_raw is not None and radius_raw > 0.0:
                    axis_point, axis_dir = cylinder_axis(
                        face, face_record["centroid_raw"], radius_raw
                    )
                    face_record["radius_raw"] = radius_raw
                    face_record["axis_point_raw"] = axis_point
                    face_record["axis_direction_raw"] = axis_dir
            faces.append(face_record)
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
