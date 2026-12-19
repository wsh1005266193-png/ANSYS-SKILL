"""OpenCascade (OCP) geometry I/O and model-level measurements."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Iterator, Sequence

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Builder
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID, TopAbs_VERTEX
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Shape, TopoDS_Solid

from .config import ModelSize


class GeometryError(ValueError):
    """Raised when a CAD file cannot be loaded or a solid operation is invalid."""


@dataclass(frozen=True)
class BBox3:
    min: tuple[float, float, float]
    max: tuple[float, float, float]

    def center(self) -> tuple[float, float, float]:
        return tuple((a + b) * 0.5 for a, b in zip(self.min, self.max))  # type: ignore[return-value]

    def size(self) -> tuple[float, float, float]:
        return tuple(b - a for a, b in zip(self.min, self.max))  # type: ignore[return-value]

    def diagonal(self) -> float:
        sx, sy, sz = self.size()
        return math.sqrt(sx * sx + sy * sy + sz * sz)

    def expanded(self, margin: float) -> "BBox3":
        if margin < 0.0:
            raise ValueError(f"margin 不能为负: {margin}")
        return BBox3(
            min=tuple(v - margin for v in self.min),  # type: ignore[arg-type]
            max=tuple(v + margin for v in self.max),  # type: ignore[arg-type]
        )

    def intersects(self, other: "BBox3", margin: float = 0.0) -> bool:
        eps = 1e-9
        for a_min, a_max, b_min, b_max in zip(self.min, self.max, other.min, other.max):
            if a_max + margin < b_min - eps or b_max + margin < a_min - eps:
                return False
        return True

    def distance_to_point(self, point: tuple[float, float, float]) -> float:
        squared = 0.0
        for p, lo, hi in zip(point, self.min, self.max):
            if p < lo:
                squared += (lo - p) ** 2
            elif p > hi:
                squared += (p - hi) ** 2
        return math.sqrt(squared)

    def to_dict(self) -> dict[str, list[float]]:
        return {"min": [round(v, 6) for v in self.min], "max": [round(v, 6) for v in self.max]}


@contextmanager
def suppress_native_stdout() -> Iterator[None]:
    """Silence C++ stdout chatter from OpenCascade STEP statistics.

    Note: os.dup2 redirects the process-global fd 1, so this context is not
    thread-safe; concurrent exporters in one process must be serialized.
    """
    try:
        sys.stdout.flush()
    except Exception:  # noqa: BLE001 —— flush 失败不影响重定向
        pass
    stdout_fd = 1
    saved = os.dup(stdout_fd)
    devnull_fd: int | None = None
    try:
        devnull_fd = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull_fd, stdout_fd)
        yield
    finally:
        # 先无条件恢复 fd1；任何 flush 异常都不能阻止恢复，否则后续 stdout 永久丢失
        try:
            try:
                sys.stdout.flush()
            except Exception:  # noqa: BLE001
                pass
            os.dup2(saved, stdout_fd)
        finally:
            os.close(saved)
            if devnull_fd is not None:
                os.close(devnull_fd)


def _bbox_raw(shape: TopoDS_Shape, *, label: str) -> tuple[float, float, float, float, float, float]:
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    if box.IsVoid():
        raise GeometryError(f"{label} 的包围盒为空")
    values = box.Get()
    if len(values) != 6 or not all(math.isfinite(float(v)) for v in values):
        raise GeometryError(f"{label} 的包围盒非法: {values!r}")
    return tuple(float(v) for v in values)  # type: ignore[return-value]


def shape_bbox(shape: TopoDS_Shape, *, label: str = "shape") -> BBox3:
    xmin, ymin, zmin, xmax, ymax, zmax = _bbox_raw(shape, label=label)
    return BBox3(min=(xmin, ymin, zmin), max=(xmax, ymax, zmax))


def extract_solids(shape: TopoDS_Shape) -> list[TopoDS_Solid]:
    """Return unique solids in model order (IndexedMap dedups shared TShapes)."""
    shape_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, shape_map)
    solids: list[TopoDS_Solid] = []
    for index in range(1, shape_map.Extent() + 1):
        current = shape_map.FindKey(index)
        if current.IsNull():
            raise GeometryError("模型包含空实体")
        solids.append(TopoDS.Solid_s(current))
    return solids


def combine_solids(solids: Sequence[TopoDS_Solid]) -> TopoDS_Compound:
    if not solids:
        raise GeometryError("至少需要一个实体才能合成模型")
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for solid in solids:
        if solid.IsNull():
            raise GeometryError("拒绝把空实体加入输出模型")
        builder.Add(compound, solid)
    return compound


def load_shape(path: str | Path) -> TopoDS_Shape:
    """Read a STEP model.  IGES/native formats should be exported to STEP first."""
    model_path = Path(path)
    if not model_path.is_file():
        raise FileNotFoundError(f"模型文件不存在: {model_path}")
    suffix = model_path.suffix.lower()
    if suffix not in (".step", ".stp"):
        raise GeometryError(
            f"当前支持 STEP/STP 输入，收到 {suffix or '<无后缀>'}；请从 SpaceClaim/DesignModeler 导出为 STEP 后再运行"
        )
    reader = STEPControl_Reader()
    with suppress_native_stdout():
        status = reader.ReadFile(str(model_path))
        if status != IFSelect_RetDone:
            raise GeometryError(f"STEP 读取失败（status={status}）: {model_path}")
        reader.TransferRoots()
        shape = reader.OneShape()
    if shape.IsNull():
        raise GeometryError(f"STEP 未返回有效几何: {model_path}")
    if not extract_solids(shape):
        raise GeometryError(f"模型中未找到实体（solid）: {model_path}")
    return shape


def export_step(shape: TopoDS_Shape, path: str | Path) -> Path:
    """Write a shape atomically to a STEP file; the input file is never touched."""
    target = Path(path)
    if target.suffix.lower() not in (".step", ".stp"):
        raise GeometryError(f"输出文件必须为 .step 或 .stp，收到: {target}")
    if not extract_solids(shape):
        raise GeometryError("拒绝导出不含实体的几何")
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".simgeom_", suffix=".step", dir=str(target.parent))
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        Interface_Static.SetCVal_s("write.step.schema", "AP214")
        with suppress_native_stdout():
            writer = STEPControl_Writer()
            transfer_status = writer.Transfer(shape, STEPControl_AsIs)
            if transfer_status != IFSelect_RetDone:
                raise GeometryError(f"STEP 写入前转换失败（status={transfer_status}）")
            write_status = writer.Write(str(temp_path))
            if write_status != IFSelect_RetDone:
                raise GeometryError(f"STEP 写入失败（status={write_status}）: {target}")
        if not temp_path.is_file() or temp_path.stat().st_size == 0:
            raise GeometryError(f"STEP 写入后文件为空: {target}")
        os.replace(temp_path, target)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return target


def shape_counts(shape: TopoDS_Shape) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name, topology in (
        ("solids", TopAbs_SOLID),
        ("shells", TopAbs_SHELL),
        ("faces", TopAbs_FACE),
        ("edges", TopAbs_EDGE),
        ("vertices", TopAbs_VERTEX),
    ):
        shape_map = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(shape, topology, shape_map)
        counts[name] = shape_map.Extent()
    return counts


def shape_volume(shape: TopoDS_Shape) -> float:
    """Sum solid volumes in the model's native cubic units."""
    total = 0.0
    for solid in extract_solids(shape):
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, props)
        total += float(props.Mass())
    return total


def shape_surface_area(shape: TopoDS_Shape) -> float:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, props)
    return float(props.Mass())


def model_size(shape: TopoDS_Shape) -> ModelSize:
    bbox = shape_bbox(shape, label="model")
    return ModelSize(
        bbox_diagonal=bbox.diagonal(),
        surface_area=shape_surface_area(shape),
        solid_count=len(extract_solids(shape)),
    )
