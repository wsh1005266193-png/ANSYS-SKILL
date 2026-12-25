"""合成 CAD 测试夹具生成器 / Synthetic CAD fixture factory.

仅包含几何夹具构建、STEP 导出函数与 ``__main__`` 示例生成；不包含 pytest 用例。
坐标约定：毫米；板件/盒件原点位于左前下角，Z 为厚度/高度方向。
运行 ``python tests/fixture_factory.py`` 可在仓库根生成 examples/models/*.step。
"""

from __future__ import annotations

import math
from pathlib import Path

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Builder
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.BRepPrimAPI import (
    BRepPrimAPI_MakeBox,
    BRepPrimAPI_MakeCylinder,
    BRepPrimAPI_MakeSphere,
    BRepPrimAPI_MakeTorus,
)
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Line
from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SOLID, TopAbs_ShapeEnum
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Edge, TopoDS_Shape, TopoDS_Solid
from OCP.TopTools import TopTools_IndexedMapOfShape

__all__ = [
    "make_rounded_plate",
    "make_chamfered_box",
    "make_boss_and_blind_hole_plate",
    "make_cavity_cover_assembly",
    "make_thermal_finned_plate",
    "make_high_boss_with_tall_post",
    "make_small_pad_with_center_hole",
    "make_deep_small_hole_plate",
    "make_concave_torus_sphere_plate",
    "make_mixed_scale_assembly",
]

# 板/盒件的基础尺寸（mm）；各夹具的局部特征均落在此坐标系内。
_PLATE_LENGTH = 100.0
_PLATE_WIDTH = 60.0
_PLATE_THICKNESS = 10.0


def _positive(value: float, name: str) -> float:
    """校验有限正数参数 / Validate a finite positive scalar."""
    result = float(value)
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError(f"{name} must be finite and > 0, got {value!r}")
    return result


def _edges(shape: TopoDS_Shape) -> list[TopoDS_Edge]:
    """返回去重后的全部边 / Collect unique edges (shared edges appear once)."""
    edge_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_EDGE, edge_map)
    result: list[TopoDS_Edge] = []
    for index in range(1, edge_map.Extent() + 1):
        result.append(TopoDS.Edge_s(edge_map.FindKey(index)))
    return result


def _solids(shape: TopoDS_Shape) -> list[TopoDS_Solid]:
    """返回去重后的全部独立实体 / Collect all unique independent solids."""
    solid_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, solid_map)
    result: list[TopoDS_Solid] = []
    for index in range(1, solid_map.Extent() + 1):
        result.append(TopoDS.Solid_s(solid_map.FindKey(index)))
    return result


def _count_topology(shape: TopoDS_Shape, top_abs: TopAbs_ShapeEnum) -> int:
    """统计去重后指定拓扑类型的数量 / Count unique sub-shapes by type."""
    subshapes = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, top_abs, subshapes)
    return subshapes.Extent()


def _make_box(
    dx: float,
    dy: float,
    dz: float,
    origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
) -> TopoDS_Shape:
    """构建轴对齐长方体 / Build an axis-aligned box."""
    x, y, z = origin
    return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), dx, dy, dz).Shape()


def _make_z_cylinder(
    x: float,
    y: float,
    z_base: float,
    radius: float,
    height: float,
) -> TopoDS_Shape:
    """构建沿 +Z 方向的圆柱 / Build a cylinder along +Z."""
    axis = gp_Ax2(gp_Pnt(x, y, z_base), gp_Dir(0.0, 0.0, 1.0))
    return BRepPrimAPI_MakeCylinder(axis, radius, height).Shape()


def _boolean(
    operation: type[BRepAlgoAPI_Cut] | type[BRepAlgoAPI_Fuse],
    left: TopoDS_Shape,
    right: TopoDS_Shape,
    label: str,
) -> TopoDS_Shape:
    """执行布尔运算并检查 IsDone；未完成时显式报错。"""
    op = operation(left, right)
    op.Build()
    if not op.IsDone():
        raise RuntimeError(f"{label}: boolean operation failed (IsDone() == False)")
    return op.Shape()


def _cut(left: TopoDS_Shape, tool: TopoDS_Shape, label: str) -> TopoDS_Shape:
    return _boolean(BRepAlgoAPI_Cut, left, tool, label)


def _fuse(left: TopoDS_Shape, tool: TopoDS_Shape, label: str) -> TopoDS_Shape:
    return _boolean(BRepAlgoAPI_Fuse, left, tool, label)


def _fillet_all_edges(shape: TopoDS_Shape, radius: float, label: str) -> TopoDS_Shape:
    """对形状当前全部边做等半径圆角，Build 后强制检查 IsDone。"""
    fillet = BRepFilletAPI_MakeFillet(shape)
    edges = _edges(shape)
    if not edges:
        raise RuntimeError(f"{label}: no edges available for filleting")
    for edge in edges:
        fillet.Add(radius, edge)
    fillet.Build()
    # OCP 在失败后访问 Shape() 可能硬崩溃，必须先查 IsDone()。
    if not fillet.IsDone():
        raise RuntimeError(f"{label}: fillet failed (radius={radius})")
    return fillet.Shape()


def _chamfer_all_edges(shape: TopoDS_Shape, distance: float, label: str) -> TopoDS_Shape:
    """对形状当前全部边做等距倒角，Build 后强制检查 IsDone。"""
    chamfer = BRepFilletAPI_MakeChamfer(shape)
    edges = _edges(shape)
    if not edges:
        raise RuntimeError(f"{label}: no edges available for chamfering")
    for edge in edges:
        chamfer.Add(distance, edge)
    chamfer.Build()
    if not chamfer.IsDone():
        raise RuntimeError(f"{label}: chamfer failed (distance={distance})")
    return chamfer.Shape()


def _ensure_valid_solids(
    shape: TopoDS_Shape,
    label: str,
    expected_solids: int = 1,
) -> None:
    """导出前门禁：实体数量、非空、BRepCheck 有效。"""
    if shape.IsNull():
        raise RuntimeError(f"{label}: generated shape is null")
    solids = _solids(shape)
    if len(solids) != expected_solids:
        raise RuntimeError(
            f"{label}: expected {expected_solids} solid(s), got {len(solids)}"
        )
    if not BRepCheck_Analyzer(shape).IsValid():
        raise RuntimeError(f"{label}: BRepCheck_Analyzer reports invalid shape")
    for index, solid in enumerate(solids):
        if not BRepCheck_Analyzer(solid).IsValid():
            raise RuntimeError(f"{label}: solid[{index}] fails BRepCheck_Analyzer")


def _export_step(shape: TopoDS_Shape, path: str | Path) -> Path:
    """将已验证形状写入 STEP 并返回调用方给出的目标 Path。"""
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    writer = STEPControl_Writer()
    transfer_status = writer.Transfer(shape, STEPControl_AsIs)
    if transfer_status != IFSelect_RetDone:
        raise RuntimeError(f"STEP transfer failed for {out}: status={transfer_status}")
    write_status = writer.Write(str(out.resolve()))
    if write_status != IFSelect_RetDone:
        raise RuntimeError(f"STEP write failed for {out}: status={write_status}")
    return out


def make_rounded_plate(
    path: str | Path,
    *,
    fillet_radius: float = 1.0,
    small_hole_radius: float = 1.5,
    small_boss_radius: float = 1.5,
) -> Path:
    """圆角保护板：100x60x10 板 + 全边圆角 + 2 通孔 + 1 小凸台。

    布局（mm）：基体 [0,100]x[0,60]x[0,10]；基体 12 条棱边全部按
    ``fillet_radius`` 圆角；通孔中心 (70,30)、(85,30)，沿 Z 贯穿；
    凸台中心 (20,15)，半径 ``small_boss_radius``，从顶面 z=10 向上高 3。
    孔口与凸台根部保留锐边，使小特征边界清晰且不被基体圆角吞并。
    输出为单个有效 solid 的 STEP。
    """
    radius = _positive(fillet_radius, "fillet_radius")
    hole_radius = _positive(small_hole_radius, "small_hole_radius")
    boss_radius = _positive(small_boss_radius, "small_boss_radius")

    # 等半径全边圆角必须小于最短边的一半（10/2=5）；再留安全裕量。
    if radius >= 4.9:
        raise ValueError(f"fillet_radius must be < 4.9 for a 10 mm thick plate, got {fillet_radius!r}")
    # 布局上限：两孔间距 15，孔半径 < 7.0 可避免自交/相互吞并；取 6.0 留裕量。
    if hole_radius >= 6.0:
        raise ValueError(f"small_hole_radius must be < 6.0 for the fixed hole layout, got {small_hole_radius!r}")
    # 凸台中心距最近自由边 y=1（扣除基体圆角）为 14，取 6.0 留裕量。
    if boss_radius >= 6.0:
        raise ValueError(f"small_boss_radius must be < 6.0 for the fixed boss layout, got {small_boss_radius!r}")

    base = _make_box(_PLATE_LENGTH, _PLATE_WIDTH, _PLATE_THICKNESS)
    rounded = _fillet_all_edges(base, radius, "rounded plate base")

    # 刀具上下各超出 1 mm，确保贯穿上下表面且不在表面残留零厚度面。
    for hole_x, hole_y in ((70.0, 30.0), (85.0, 30.0)):
        cutter = _make_z_cylinder(hole_x, hole_y, -1.0, hole_radius, 12.0)
        rounded = _cut(rounded, cutter, f"rounded plate through-hole at ({hole_x}, {hole_y})")

    boss = _make_z_cylinder(20.0, 15.0, 10.0, boss_radius, 3.0)
    shape = _fuse(rounded, boss, "rounded plate boss fuse")

    _ensure_valid_solids(shape, "make_rounded_plate", expected_solids=1)
    return _export_step(shape, path)


def make_chamfered_box(path: str | Path, *, chamfer: float = 1.0) -> Path:
    """倒角清理测试盒：100x60x10 盒，12 条棱边全部按 ``chamfer`` 等距倒角。

    原点 (0,0,0)，基体 [0,100]x[0,60]x[0,10]，输出单个有效 solid 的 STEP。
    """
    distance = _positive(chamfer, "chamfer")
    # 等距倒角必须小于最短边的一半（10/2=5）；留裕量后上限 4.9。
    if distance >= 4.9:
        raise ValueError(f"chamfer must be < 4.9 for a 10 mm thick box, got {chamfer!r}")

    box = _make_box(_PLATE_LENGTH, _PLATE_WIDTH, _PLATE_THICKNESS)
    shape = _chamfer_all_edges(box, distance, "chamfered box")

    _ensure_valid_solids(shape, "make_chamfered_box", expected_solids=1)
    return _export_step(shape, path)


def make_boss_and_blind_hole_plate(path: str | Path) -> Path:
    """小凸台/盲孔保护板：100x60x10 盒 + 顶面圆凸台 + 顶面盲孔。

    布局（mm）：基体 [0,100]x[0,60]x[0,10]；
    凸台：半径 3、高 4，中心 (20,20)，从 z=10 至 z=14；
    盲孔：半径 2、中心 (70,30)，从顶面 z=10 向下切至孔底 z=6（深 4）。
    输出单个有效 solid 的 STEP。
    """
    plate = _make_box(_PLATE_LENGTH, _PLATE_WIDTH, _PLATE_THICKNESS)
    boss = _make_z_cylinder(20.0, 20.0, 10.0, 3.0, 4.0)
    shape = _fuse(plate, boss, "boss and blind-hole plate boss fuse")

    # 刀具底端 z=6 决定平底孔底；顶端 z=11 高出顶面 1 mm 以保证开口干净。
    blind_hole = _make_z_cylinder(70.0, 30.0, 6.0, 2.0, 5.0)
    shape = _cut(shape, blind_hole, "boss and blind-hole plate blind hole cut")

    _ensure_valid_solids(shape, "make_boss_and_blind_hole_plate", expected_solids=1)
    return _export_step(shape, path)


def make_cavity_cover_assembly(path: str | Path) -> Path:
    """腔体-盖板装配：一个 compound 含两个独立 solid，同一世界坐标系。

    坐标系（mm）：腔体外形 [0,100]x[0,80]x[0,30]，四条外侧竖边 r=1 圆角；
    内腔 [5,95]x[5,75]x[4,30] 自顶面开口，底厚 4、侧壁厚 5、腔深 26。
    盖板 [0,100]x[0,80]x[30,33]，下表面 z=30 与腔体顶面贴合但不布尔融合。
    盖板带 4 个安装通孔 r=1.5，中心 (10,2.5)、(90,2.5)、(10,77.5)、
    (90,77.5)（位于腔体侧壁宽度带的中心线上）；另带中心通孔 r=4，
    中心 (50,40)。输出为含 2 个 valid solid 的多实体 STEP。
    """
    outer = _make_box(100.0, 80.0, 30.0)

    # 仅选外侧 4 条竖边做 r=1 圆角：曲线为直线，且 XY 恒定、Z 有跨度。
    vertical_edges: list[TopoDS_Edge] = []
    for edge in _edges(outer):
        curve = BRepAdaptor_Curve(edge)
        if curve.GetType() != GeomAbs_Line:
            continue
        first = curve.Value(curve.FirstParameter())
        last = curve.Value(curve.LastParameter())
        if (
            abs(first.X() - last.X()) <= 1e-9
            and abs(first.Y() - last.Y()) <= 1e-9
            and abs(first.Z() - last.Z()) > 1e-6
        ):
            vertical_edges.append(edge)
    if len(vertical_edges) != 4:
        raise RuntimeError(f"cavity outer box: expected 4 vertical edges, found {len(vertical_edges)}")

    fillet = BRepFilletAPI_MakeFillet(outer)
    for edge in vertical_edges:
        fillet.Add(1.0, edge)
    fillet.Build()
    # 必须先判断 IsDone 再取 Shape()，失败后访问 Shape() 可能触发 OCP 硬崩溃。
    if not fillet.IsDone():
        raise RuntimeError("cavity outer vertical fillet failed")
    cavity = fillet.Shape()

    # 内腔刀具向上超出顶面 1 mm（z 4..31），保证顶部完全开口；底面 z=4 为腔底。
    cavity_tool = _make_box(90.0, 70.0, 27.0, origin=(5.0, 5.0, 4.0))
    cavity = _cut(cavity, cavity_tool, "cavity inner pocket cut")

    cover = _make_box(100.0, 80.0, 3.0, origin=(0.0, 0.0, 30.0))
    # 刀具上下各超出盖板 1 mm（z 29..34），安装孔贯穿盖板并对准腔体壁带。
    for hole_x, hole_y in ((10.0, 2.5), (90.0, 2.5), (10.0, 77.5), (90.0, 77.5)):
        cutter = _make_z_cylinder(hole_x, hole_y, 29.0, 1.5, 5.0)
        cover = _cut(cover, cutter, f"cover mounting hole at ({hole_x}, {hole_y})")
    center_hole = _make_z_cylinder(50.0, 40.0, 29.0, 4.0, 5.0)
    cover = _cut(cover, center_hole, "cover center hole cut")

    # 两个独立 solid 直接加入 compound，不融合，保留装配上下文。
    _ensure_valid_solids(cavity, "make_cavity_cover_assembly cavity", expected_solids=1)
    _ensure_valid_solids(cover, "make_cavity_cover_assembly cover", expected_solids=1)
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, cavity)
    builder.Add(compound, cover)

    _ensure_valid_solids(compound, "make_cavity_cover_assembly compound", expected_solids=2)
    return _export_step(compound, path)


def make_thermal_finned_plate(path: str | Path) -> Path:
    """散热筋保留测试板：100x60x10 底板顶面中心加 1 条薄矩形翅片。

    布局（mm）：底板 [0,100]x[0,60]x[0,10]；翅片 [40,60]x[29,31]x[10,20]，
    即长 20（X）、宽 2（Y）、高 10（Z），沿 Y 居中位于顶面中心，输出单个
    有效 solid 的 STEP。
    """
    plate = _make_box(_PLATE_LENGTH, _PLATE_WIDTH, _PLATE_THICKNESS)
    fin = _make_box(20.0, 2.0, 10.0, origin=(40.0, 29.0, 10.0))
    shape = _fuse(plate, fin, "thermal finned plate fuse")

    _ensure_valid_solids(shape, "make_thermal_finned_plate", expected_solids=1)
    return _export_step(shape, path)


def make_high_boss_with_tall_post(path: str | Path, *, split_axial: bool = False) -> Path:
    """高凸台轴向分段回归夹具。

    基体 100x60x10；角落基准柱 r=2 高 10 (z=10..20，用于抬高整体 bbox)；
    中心功能凸台 r=1.5 高 8 (z=10..18)。``split_axial=True`` 时由两段
    r=1.5、高 4 (z=10..14 与 z=14..18) 的圆柱分别 fuse 形成同一凸台的两个
    轴向圆柱面；两段共享同一 axis_origin 但真实总高 8。
    """
    base = _make_box(100.0, 60.0, 10.0)
    shape = _fuse(base, _make_z_cylinder(10.0, 10.0, 10.0, 2.0, 10.0), "tall post fuse")
    if split_axial:
        shape = _fuse(shape, _make_z_cylinder(50.0, 30.0, 10.0, 1.5, 4.0), "lower high-boss segment fuse")
        shape = _fuse(shape, _make_z_cylinder(50.0, 30.0, 14.0, 1.5, 4.0), "upper high-boss segment fuse")
    else:
        shape = _fuse(shape, _make_z_cylinder(50.0, 30.0, 10.0, 1.5, 8.0), "high boss fuse")
    _ensure_valid_solids(shape, f"make_high_boss_with_tall_post(split_axial={split_axial})")
    return _export_step(shape, path)


def make_small_pad_with_center_hole(path: str | Path) -> Path:
    """带中心小孔的薄垫圈：外半径 2.25、高 6、中心通孔半径 1.5。

    顶面环形面积 8.84 <= 1.8*pi*r^2 (12.72)，质心在孔轴上，但径向外包络
    2.25 > 1.2*r=1.8；用于回归“顶面不应被误标为 hole_cap 连带删除”。
    输出为单个有效 solid 的 STEP。
    """
    outer = _make_z_cylinder(0.0, 0.0, 0.0, 2.25, 6.0)
    cutter = _make_z_cylinder(0.0, 0.0, -1.0, 1.5, 8.0)
    shape = _cut(outer, cutter, "small pad center hole cut")
    _ensure_valid_solids(shape, "make_small_pad_with_center_hole", expected_solids=1)
    return _export_step(shape, path)


def make_deep_small_hole_plate(path: str | Path) -> Path:
    """深小孔板：60x40x30 块，顶面中心 (30,20) 盲孔 r=1.5、深 20 (z=10..30)。

    半径很小但深度远超默认 max(small_hole_depth, 8*r) 约束，用于回归深孔
    默认保留、显式提高 small_hole_depth 才可删除。输出单个有效 solid。
    """
    block = _make_box(60.0, 40.0, 30.0)
    hole = _make_z_cylinder(30.0, 20.0, 10.0, 1.5, 21.0)
    shape = _cut(block, hole, "deep small hole cut")
    _ensure_valid_solids(shape, "make_deep_small_hole_plate", expected_solids=1)
    return _export_step(shape, path)


def make_concave_torus_sphere_plate(path: str | Path) -> Path:
    """凹圆环槽 + 凹球面孔板：60x40x10 块，顶面切出圆环槽（major=4, minor=1）
    与球面凹坑（r=2）。用于回归凹 torus/sphere 功能面不得被当圆角删除。
    """
    block = _make_box(60.0, 40.0, 10.0)
    torus = BRepPrimAPI_MakeTorus(
        gp_Ax2(gp_Pnt(15.0, 20.0, 10.0), gp_Dir(0.0, 0.0, 1.0)), 4.0, 1.0
    ).Shape()
    shape = _cut(block, torus, "concave torus groove cut")
    sphere = BRepPrimAPI_MakeSphere(gp_Pnt(45.0, 20.0, 10.0), 2.0).Shape()
    shape = _cut(shape, sphere, "concave sphere dimple cut")
    _ensure_valid_solids(shape, "make_concave_torus_sphere_plate", expected_solids=1)
    return _export_step(shape, path)


def make_mixed_scale_assembly(path: str | Path) -> Path:
    """大小尺度混合装配：大板 100x60x10（中心孔 r=1.5）+ 小板 10x10x4
    （中心孔 r=0.5，位于 x=200..210）。用于回归多实体阈值必须按各实体
    自身尺度推导，小零件不得继承大模型阈值而误删小孔。
    """
    big = _make_box(100.0, 60.0, 10.0)
    big = _cut(big, _make_z_cylinder(20.0, 30.0, -1.0, 1.5, 12.0), "mixed big hole cut")
    small = _make_box(10.0, 10.0, 4.0, origin=(200.0, 0.0, 0.0))
    small = _cut(small, _make_z_cylinder(205.0, 5.0, -1.0, 0.5, 6.0), "mixed small hole cut")
    _ensure_valid_solids(big, "make_mixed_scale_assembly big", expected_solids=1)
    _ensure_valid_solids(small, "make_mixed_scale_assembly small", expected_solids=1)
    compound = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, big)
    builder.Add(compound, small)
    _ensure_valid_solids(compound, "make_mixed_scale_assembly compound", expected_solids=2)
    return _export_step(compound, path)


def _inspect_step(path: Path, expected_solids: int) -> dict[str, object]:
    """回读 STEP 并验证；返回实体数、面数、包围盒摘要 / Read-back inspection."""
    reader = STEPControl_Reader()
    read_status = reader.ReadFile(str(path.resolve()))
    if read_status != IFSelect_RetDone:
        raise RuntimeError(f"STEP read failed for {path}: status={read_status}")
    roots = reader.TransferRoots()
    if roots <= 0:
        raise RuntimeError(f"STEP read for {path} transferred no roots")
    shape = reader.OneShape()
    if shape.IsNull():
        raise RuntimeError(f"STEP read for {path} produced a null shape")

    solids = _solids(shape)
    if len(solids) != expected_solids:
        raise RuntimeError(f"{path}: expected {expected_solids} solid(s) after read-back, got {len(solids)}")
    if not BRepCheck_Analyzer(shape).IsValid():
        raise RuntimeError(f"{path}: read-back shape fails BRepCheck_Analyzer")
    for index, solid in enumerate(solids):
        if not BRepCheck_Analyzer(solid).IsValid():
            raise RuntimeError(f"{path}: read-back solid[{index}] fails BRepCheck_Analyzer")

    bbox = Bnd_Box()
    BRepBndLib.Add_s(shape, bbox)
    xmin, ymin, zmin, xmax, ymax, zmax = bbox.Get()
    return {
        "solids": len(solids),
        "faces": _count_topology(shape, TopAbs_FACE),
        "edges": _count_topology(shape, TopAbs_EDGE),
        "bbox": (xmin, ymin, zmin, xmax, ymax, zmax),
        "solid_faces": [_count_topology(solid, TopAbs_FACE) for solid in solids],
    }


def _generate_examples() -> list[tuple[Path, int]]:
    """在 examples/models 生成全部示例 STEP；返回 (路径, 期望实体数)。"""
    models_dir = Path(__file__).resolve().parents[1] / "examples" / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    return [
        (make_rounded_plate(models_dir / "structural_plate.step"), 1),
        (make_chamfered_box(models_dir / "chamfered_box.step"), 1),
        (make_boss_and_blind_hole_plate(models_dir / "boss_blind_hole_plate.step"), 1),
        (make_cavity_cover_assembly(models_dir / "cavity_cover_assembly.step"), 2),
        (make_thermal_finned_plate(models_dir / "thermal_finned_plate.step"), 1),
    ]


if __name__ == "__main__":
    for model_path, expected_solid_count in _generate_examples():
        info = _inspect_step(model_path, expected_solid_count)
        bbox = info["bbox"]
        print(
            f"[OK] {model_path} | solids={info['solids']} faces={info['faces']} "
            f"edges={info['edges']} solid_faces={info['solid_faces']} "
            f"bbox=({bbox[0]:.3f},{bbox[1]:.3f},{bbox[2]:.3f}).."
            f"({bbox[3]:.3f},{bbox[4]:.3f},{bbox[5]:.3f}) valid=True"
        )
