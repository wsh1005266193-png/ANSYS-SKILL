"""Face feature grouping (Batch 2): real multi-part inventory samples + degraded old format."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cae_auto.planning.face_grouper import group_faces

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inventory_samples"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _groups(res: dict, category: str) -> list[dict]:
    return [g for g in res["groups"] if g["category"] == category]


def _by_id(res: dict) -> dict[str, dict]:
    return {g["group_id"]: g for g in res["groups"]}


def test_acpt_sample_groups_outer_faces_and_connection_holes() -> None:
    res = group_faces(_load_fixture("ui_asm_acpt_20261224.json"))
    assert res["degraded"] is False
    assert res["degraded_reason"] is None
    g = _by_id(res)

    # 外表面：最大平面 Z-（面积 5670）与 Z+
    assert g["outer:b0:z-"]["face_ids"] == [94]
    assert g["outer:b0:z+"]["face_ids"] == [96]
    assert g["outer:b0:x-"]["face_ids"] == [86]
    assert g["outer:b0:x+"]["face_ids"] == [112]
    assert "实体 1" in g["outer:b0:z-"]["label"]

    # 三个 Ø3 整圆孔归一组；贴在棱边上的 r=1.0 圆角条不能算孔
    holes = _groups(res, "hole")
    assert len(holes) == 1
    hole = holes[0]
    assert hole["group_id"] == "hole:b0:r1.5"
    assert hole["face_ids"] == [104, 105, 108]
    assert hole["hole_count"] == 3
    assert "Ø3" in hole["label"] and "3 处" in hole["label"]

    # 圆角条（面 87 等）与小球面都进细碎面，且不属于孔
    small_b0 = g["small:b0"]
    assert 87 in small_b0["face_ids"]
    assert 91 in small_b0["face_ids"]
    assert 104 not in small_b0["face_ids"]
    # acpt 两实体不重合 → 没有搭接面
    assert _groups(res, "lap") == []


def test_bcd_sample_groups_lap_surfaces_and_holes() -> None:
    res = group_faces(_load_fixture("ui_asm_bcd_20261224.json"))
    assert res["degraded"] is False
    g = _by_id(res)

    hole = g["hole:b0:r1.5"]
    assert hole["face_ids"] == [37, 44, 45]
    assert hole["hole_count"] == 3

    laps = _groups(res, "lap")
    assert len(laps) == 1
    lap = laps[0]
    assert lap["group_id"] == "lap:b0-b2"
    assert "搭接面" in lap["label"]
    # 体 1 与体 3 的 z=0 / z=10 接触面对上了
    assert 38 in lap["face_ids"] and 102 in lap["face_ids"]
    assert 39 in lap["face_ids"] and 104 in lap["face_ids"]
    assert lap["face_count"] == 12
    assert lap["body_indices"] == [0, 2]

    # 搭接面只归 lap 组，不再重复出现在 outer 组；体 2 全是搭接面 → 没有 outer 组
    assert g["outer:b0:z+"]["face_ids"] == [46]
    assert not any(group_id.startswith("outer:b2:") for group_id in g)
    assert "small:b0" not in g


def test_groups_do_not_double_count_faces() -> None:
    """同一块面只能出现在一个功能分组里（lap 面不再同时算进 outer）。"""
    inventories = [
        _load_fixture("ui_asm_acpt_20261224.json"),
        _load_fixture("ui_asm_bcd_20261224.json"),
        json.loads(
            (REPO / "cases" / "_benchmarks" / "bolt_cover_case" / "observed_inventory.json").read_text(
                encoding="utf-8"
            )
        ),
    ]
    for inv in inventories:
        res = group_faces(inv)
        seen: dict[int, str] = {}
        for group in res["groups"]:
            for face_id in group["face_ids"]:
                assert face_id not in seen, (
                    f"面 {face_id} 同时出现在 {seen[face_id]} 与 {group['group_id']}"
                )
                seen[face_id] = group["group_id"]


def test_bolt_cover_sample_holes_grouped_by_body_and_radius() -> None:
    inv = json.loads(
        (REPO / "cases" / "_benchmarks" / "bolt_cover_case" / "observed_inventory.json").read_text(
            encoding="utf-8"
        )
    )
    res = group_faces(inv)
    assert res["degraded"] is False
    g = _by_id(res)
    assert g["hole:b0:r1.65"]["face_ids"] == [45, 46, 47, 48]
    assert g["hole:b0:r1.65"]["hole_count"] == 4
    assert g["hole:b1:r2.25"]["face_ids"] == [96, 97, 98, 99]
    assert "Ø3.3" in g["hole:b0:r1.65"]["label"]
    assert "Ø4.5" in g["hole:b1:r2.25"]["label"]
    # 两零件贴合平面被识为搭接面
    laps = _groups(res, "lap")
    assert [lap["group_id"] for lap in laps] == ["lap:b0-b1"]


def test_old_inventory_without_surface_type_is_degraded() -> None:
    inv = json.loads(
        (REPO / "cases" / "_benchmarks" / "cantilever_static" / "observed_inventory.json").read_text(
            encoding="utf-8"
        )
    )
    res = group_faces(inv)
    assert res["degraded"] is True
    assert isinstance(res["degraded_reason"], str) and "surface_type" in res["degraded_reason"]
    # 旧格式只给大外表面与细碎面，不猜连接孔 / 搭接面
    assert _groups(res, "hole") == []
    assert _groups(res, "lap") == []
    assert _groups(res, "outer") != []
    assert _groups(res, "small") != []


def _synthetic_inventory(faces: list[dict]) -> dict:
    return {
        "schema_version": "1.0",
        "bodies": [
            {
                "index": 0,
                "name": "Demo",
                "vertices_raw": [
                    [-10.0, -10.0, -10.0],
                    [10.0, -10.0, -10.0],
                    [-10.0, 10.0, -10.0],
                    [-10.0, -10.0, 10.0],
                    [10.0, 10.0, 10.0],
                ],
                "faces": faces,
            }
        ],
    }


def _cyl(face_id: int, centroid: list[float], radius: float, axis: list[float]) -> dict:
    return {
        "id": face_id,
        "area_raw": 10.0,
        "centroid_raw": centroid,
        "surface_type": "GeoSurfaceCylinder",
        "radius_raw": radius,
        "axis_point_raw": centroid,
        "axis_direction_raw": axis,
    }


def test_coaxial_half_cylinders_merge_into_one_hole() -> None:
    # 两个同轴互补半圆柱（质心距 2 = 1.0 × r）合并为 1 处孔
    inv = _synthetic_inventory(
        [
            _cyl(1, [1.0, 0.0, 0.0], 2.0, [0.0, 0.0, 1.0]),
            _cyl(2, [-1.0, 0.0, 0.0], 2.0, [0.0, 0.0, -1.0]),
            # 另一个远离轴线的整圆孔：单独成孔
            _cyl(3, [5.0, 5.0, 5.0], 1.0, [0.0, 0.0, 1.0]),
        ]
    )
    res = group_faces(inv)
    holes = _groups(res, "hole")
    by_id = {h["group_id"]: h for h in holes}
    # 两个同轴半圆柱合并为 1 处孔（半径 2 → 单独一组）
    merged_group = by_id["hole:b0:r2"]
    assert merged_group["hole_count"] == 1
    assert merged_group["face_ids"] == [1, 2]
    merged = [h for h in merged_group["holes"] if len(h["face_ids"]) == 2]
    assert len(merged) == 1
    assert merged[0]["face_ids"] == [1, 2]
    # 合并后的轴心在两质心中点
    assert merged[0]["center_raw"] == [0.0, 0.0, 0.0]
    # 另一个整圆孔按不同半径单独成组
    assert by_id["hole:b0:r1"]["face_ids"] == [3]


def test_touching_boundary_cylinder_stays_in_small_features() -> None:
    inv = _synthetic_inventory(
        [
            # 质心贴着包围盒 x=-10 端面 → 圆角条，不是孔
            _cyl(10, [-9.9, 0.0, 0.0], 0.5, [0.0, 0.0, 1.0]),
            # 内部整圆孔
            _cyl(11, [2.0, 2.0, 0.0], 1.0, [0.0, 0.0, 1.0]),
        ]
    )
    res = group_faces(inv)
    holes = _groups(res, "hole")
    assert len(holes) == 1
    assert holes[0]["face_ids"] == [11]
    assert 10 in _by_id(res)["small:b0"]["face_ids"]


def test_invalid_inputs_raise_value_error() -> None:
    with pytest.raises(ValueError):
        group_faces(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        group_faces({"bodies": []}, outer_area_fraction=0.0)


def test_group_faces_ignores_non_finite_vectors_and_stays_json_serializable() -> None:
    inv = {
        "schema_version": "1.0",
        "bodies": [
            {
                "index": 0,
                "vertices_raw": [[0.0, 0.0, 0.0], [10.0, 10.0, 10.0]],
                "faces": [
                    {
                        "id": 1,
                        "surface_type": "GeoSurfacePlane",
                        "area_raw": 100.0,
                        "centroid_raw": [float("nan"), 0.0, 0.0],
                    },
                    {
                        "id": 2,
                        "surface_type": "GeoSurfaceCylinder",
                        "area_raw": 10.0,
                        "radius_raw": 1.0,
                        "centroid_raw": [float("nan"), 0.0, 0.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                    },
                    {
                        "id": 3,
                        "surface_type": "GeoSurfacePlane",
                        "area_raw": 50.0,
                        "centroid_raw": [0.0, 0.0, 0.0],
                    },
                ],
            }
        ],
    }
    res = group_faces(inv)
    text = json.dumps(res, allow_nan=False)
    assert "NaN" not in text
    all_ids = {fid for group in res["groups"] for fid in group["face_ids"]}
    assert {1, 2, 3} <= all_ids
    holes = [g for g in res["groups"] if g["category"] == "hole"]
    assert holes == []


def test_large_radius_hole_group_ids_do_not_collide() -> None:
    inv = {
        "schema_version": "1.0",
        "bodies": [
            {
                "index": 0,
                "vertices_raw": [[0.0, 0.0, 0.0], [1000.0, 1000.0, 1000.0]],
                "faces": [
                    {
                        "id": 1,
                        "surface_type": "GeoSurfaceCylinder",
                        "area_raw": 10.0,
                        "radius_raw": 1000.001,
                        "centroid_raw": [500.0, 500.0, 500.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                    },
                    {
                        "id": 2,
                        "surface_type": "GeoSurfaceCylinder",
                        "area_raw": 10.0,
                        "radius_raw": 1000.002,
                        "centroid_raw": [500.0, 500.0, 500.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                    },
                ],
            }
        ],
    }
    res = group_faces(inv)
    holes = [g for g in res["groups"] if g["category"] == "hole"]
    assert len(holes) == 2
    assert len({g["group_id"] for g in holes}) == 2
    assert "1000.001" in holes[0]["group_id"] or "1000.001" in holes[1]["group_id"]
    assert len({g["label"] for g in holes}) == 2


def test_group_faces_rejects_duplicate_body_index_and_invalid_face_ids() -> None:
    def body(index: int, faces: list[dict]) -> dict:
        return {"index": index, "vertices_raw": [[0, 0, 0], [10, 10, 10]], "faces": faces}

    face = {"id": 1, "surface_type": "GeoSurfacePlane", "area_raw": 50.0, "centroid_raw": [5, 5, 10]}
    with pytest.raises(ValueError, match="body.index 重复"):
        group_faces({"schema_version": "1.0", "bodies": [body(0, [face]), body(0, [{"id": 2, **{k: v for k, v in face.items() if k != "id"}}])]})

    with pytest.raises(ValueError, match="face.id 必须为正整数"):
        group_faces({"schema_version": "1.0", "bodies": [body(0, [{"id": 0, **{k: v for k, v in face.items() if k != "id"}}])]})

    with pytest.raises(ValueError, match="face.id 重复"):
        group_faces({"schema_version": "1.0", "bodies": [body(0, [face, dict(face)])]})

def test_group_area_total_deduplicates_shared_face_ids() -> None:
    from cae_auto.planning.face_grouper import _group

    face_a = {"id": 1, "area_raw": 10.0, "centroid_raw": [0.0, 0.0, 0.0]}
    face_b = {"id": 2, "area_raw": 5.0, "centroid_raw": [1.0, 0.0, 0.0]}
    grouped = _group("lap:b0-b1", "lap", "搭接", [0, 1], [face_a, face_b, face_a])
    assert grouped["face_count"] == 2
    assert grouped["area_raw_total"] == 15.0

