"""Selection suggestion candidates (Batch 2): read-only, confidence levels, unique names."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from cae_auto.planning.selection_suggester import CONFIDENCE_LEVELS, suggest_selections

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inventory_samples"


def _load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _candidates(res: dict) -> list[dict]:
    return list(res["candidates"])


def test_acpt_candidates_have_use_confidence_reason_and_chain_hint() -> None:
    res = suggest_selections(
        _load_fixture("ui_asm_acpt_20261224.json"),
        analysis_chain="static_modal_random_vibration",
    )
    assert res["degraded"] is False
    cands = _candidates(res)
    assert cands, "应至少给出固定面候选"
    for cand in cands:
        assert cand["confidence"] in CONFIDENCE_LEVELS
        assert isinstance(cand["reason"], str) and cand["reason"]
        assert isinstance(cand["suggested_name"], str) and cand["suggested_name"]
        assert cand["mode"] == "face_ids"
        assert cand["face_ids"]
        assert cand["group_ids"]
    by_use: dict[str, list[dict]] = {}
    for cand in cands:
        by_use.setdefault(cand["suggested_use"], []).append(cand)

    # 实体 1 最大外表面 Z-（面 94，面积 5670）→ 固定面候选 high；同轴对端 Z+（面 96）→ 载荷面候选
    fixed_b0 = [c for c in by_use["fixed_support"] if c["body_indices"] == [0]]
    assert len(fixed_b0) == 1
    assert fixed_b0[0]["confidence"] == "high"
    assert fixed_b0[0]["face_ids"] == [94]
    assert fixed_b0[0]["use_label"] == "固定面候选"
    assert "基础激励" in fixed_b0[0]["reason"]

    load_b0 = [c for c in by_use["load"] if c["body_indices"] == [0]]
    assert len(load_b0) == 1
    assert load_b0[0]["confidence"] == "medium"
    assert load_b0[0]["face_ids"] == [96]

    # Ø3 连接孔三处 → 一条连接孔候选
    assert len(by_use["bolt_hole"]) == 1
    hole = by_use["bolt_hole"][0]
    assert hole["confidence"] == "medium"
    assert hole["face_ids"] == [104, 105, 108]
    # 建议名要能直接当 UI 面组名用：不用 Ø / 小数点（UI 规范化会过滤它们）
    assert hole["suggested_name"] == "连接孔_直径3"
    assert "contact_lap" not in by_use


def test_candidates_do_not_duplicate_existing_selector_names() -> None:
    inv = _load_fixture("ui_asm_acpt_20261224.json")
    res = suggest_selections(
        inv,
        existing_selectors=["face:固定面候选", "body:beam", "face:固定面候选_2"],
    )
    names = [c["suggested_name"] for c in _candidates(res)]
    assert "固定面候选" not in names
    assert names.count("固定面候选_3") == 1
    assert all(name for name in names)


def test_bcd_sample_includes_contact_lap_candidate() -> None:
    res = suggest_selections(_load_fixture("ui_asm_bcd_20261224.json"))
    cands = _candidates(res)
    laps = [c for c in cands if c["suggested_use"] == "contact_lap"]
    assert len(laps) == 1
    assert laps[0]["confidence"] == "medium"
    assert laps[0]["suggested_name"] == "搭接面"
    assert 38 in laps[0]["face_ids"] and 102 in laps[0]["face_ids"]


def test_degraded_old_inventory_downgrades_confidence() -> None:
    inv = json.loads(
        (REPO / "cases" / "_benchmarks" / "cantilever_static" / "observed_inventory.json").read_text(
            encoding="utf-8"
        )
    )
    res = suggest_selections(inv, analysis_chain="static_structural")
    assert res["degraded"] is True
    cands = _candidates(res)
    assert cands
    assert all(c["confidence"] == "low" for c in cands)
    assert all(c["suggested_use"] in ("fixed_support", "load") for c in cands)


def test_suggest_is_read_only_and_returns_schema() -> None:
    inv = _load_fixture("ui_asm_acpt_20261224.json")
    before = copy.deepcopy(inv)
    res = suggest_selections(inv, analysis_chain=["static_structural", "modal"])
    assert inv == before, "不得修改传入的盘点"
    for key in ("schema_version", "degraded", "degraded_reason", "groups", "candidates"):
        assert key in res
    assert all(g["category"] in ("outer", "hole", "lap", "small") for g in res["groups"])


def test_suggested_names_are_valid_face_group_names() -> None:
    """建议名只含 UI 面组名允许的字符（中文 / 字母 / 数字 / _ / -），小数直径不丢点。"""
    import re

    allowed = re.compile(r"[\u4e00-\u9fffA-Za-z0-9_-]+")
    bolt = json.loads(
        (REPO / "cases" / "_benchmarks" / "bolt_cover_case" / "observed_inventory.json").read_text(
            encoding="utf-8"
        )
    )
    for inv in (_load_fixture("ui_asm_acpt_20261224.json"), _load_fixture("ui_asm_bcd_20261224.json"), bolt):
        for cand in suggest_selections(inv)["candidates"]:
            name = cand["suggested_name"]
            assert allowed.fullmatch(name), f"建议名含非法字符: {name!r}"
            assert "Ø" not in name and "." not in name
    bolt_names = [c["suggested_name"] for c in suggest_selections(bolt)["candidates"]]
    assert "连接孔_直径3_3" in bolt_names
    assert "连接孔_直径4_5" in bolt_names


def test_shared_model_analysis_chain_is_flattened() -> None:
    res = suggest_selections(
        _load_fixture("ui_asm_acpt_20261224.json"),
        analysis_chain={"type": "shared_model", "analyses": ["steady_thermal", "modal"]},
    )
    fixed = [c for c in res["candidates"] if c["suggested_use"] == "fixed_support"]
    assert fixed
    assert "定温面" in fixed[0]["reason"]


def test_large_diameter_suggestion_name_is_ui_safe() -> None:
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
                        "radius_raw": 500000.0,
                        "centroid_raw": [500.0, 500.0, 500.0],
                        "axis_direction_raw": [0.0, 0.0, 1.0],
                    }
                ],
            }
        ],
    }
    res = suggest_selections(inv)
    holes = [c for c in res["candidates"] if c["suggested_use"] == "bolt_hole"]
    assert holes and holes[0]["suggested_name"] == "连接孔_直径1000000"
    assert all(ch.isalnum() or ch in "_-" or "\u4e00" <= ch <= "\u9fff" for ch in holes[0]["suggested_name"])


def test_analysis_chain_model_instance_produces_chain_text_and_json() -> None:
    from cae_auto.contract.models import AnalysisChainSpec

    inv = _load_fixture("ui_asm_acpt_20261224.json")
    res = suggest_selections(
        inv,
        analysis_chain=AnalysisChainSpec(type="shared_model", analyses=["static_structural", "steady_thermal"]),
    )
    assert res["analysis_chain"] == {"type": "shared_model", "analyses": ["static_structural", "steady_thermal"]}
    fixed = [c for c in res["candidates"] if c["suggested_use"] == "fixed_support"]
    assert any("定温面" in c["reason"] for c in fixed)
