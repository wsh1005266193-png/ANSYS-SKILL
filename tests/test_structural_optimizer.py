from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from sim_geom_opt.optimizer import inspect_file, optimize_file


def _write_config(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


STRUCT_TOLERANCES = """
tolerances:
  small_fillet_radius: 1.5
  small_hole_radius: 2.0
  small_boss_radius: 2.0
  small_boss_height: 4.0
"""


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_structural_full_cleanup_with_load_patch(models: dict[str, Path], tmp_path: Path) -> None:
    source = models["rounded"]
    original_hash = _sha256(source)
    cfg = _write_config(
        tmp_path,
        "structural.yaml",
        "mode: structural\n" + STRUCT_TOLERANCES + """
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [42, 26, -1], max: [58, 34, 11]}
""",
    )
    out = tmp_path / "optimized.step"
    result = optimize_file(source, out, config_path=cfg).to_dict()
    assert result["status"] == "succeeded"
    assert result["counts_before"]["faces"] == 30
    assert result["counts_after"]["faces"] == 6
    assert result["counts_after"]["solids"] == 1
    assert result["volume_after"] == pytest.approx(60000.0, abs=1e-3)
    assert result["warnings"] == []
    kinds = [item["kind"] for item in result["removed_features"]]
    assert kinds.count("hole") == 2
    assert kinds.count("boss") == 1
    fillets = next(item for item in result["removed_features"] if item["kind"] == "fillet")
    assert fillets["face_count"] == 20
    assert _sha256(source) == original_hash
    assert inspect_file(out)["counts"]["faces"] == 6


def test_box_protection_preserves_contact_hole(models: dict[str, Path], tmp_path: Path) -> None:
    cfg = _write_config(
        tmp_path,
        "protected.yaml",
        "mode: structural\n" + STRUCT_TOLERANCES + """
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [42, 26, -1], max: [58, 34, 11]}
  - name: contact_hole_85
    kind: contact
    box: {min: [83, 28, -1], max: [87, 32, 11]}
""",
    )
    out = tmp_path / "protected.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    remaining_curved = [face for face in inspect_file(out)["faces"] if face["surface"] != "plane"]
    assert len(remaining_curved) == 1
    assert remaining_curved[0]["radius"] == pytest.approx(1.5)
    assert remaining_curved[0]["center"] == pytest.approx([85.0, 30.0, 5.0], abs=1e-3)
    assert result["counts_after"]["faces"] == 7
    removed_hole_centres = [
        item["center"] for item in result["removed_features"] if item["kind"] == "hole"
    ]
    assert len(removed_hole_centres) == 1
    assert removed_hole_centres[0] == pytest.approx([70.0, 30.0, 5.0], abs=1e-3)


def test_face_id_protection_survives_other_removals(models: dict[str, Path], tmp_path: Path) -> None:
    inventory = inspect_file(models["rounded"])
    hole85_id = next(
        face["id"]
        for face in inventory["faces"]
        if face["surface"] == "cylinder"
        and face["concave"] is True
        and face["center"] == pytest.approx([85.0, 30.0, 5.0], abs=1e-3)
    )
    fillet_id = next(
        face["id"]
        for face in inventory["faces"]
        if face["surface"] == "cylinder"
        and face["concave"] is False
        and face["center"][0] == pytest.approx(50.0, abs=1e-3)
        and face["center"][1] < 1.0
        and face["center"][2] < 1.0
    )
    cfg = _write_config(
        tmp_path,
        "face-ids.yaml",
        "mode: structural\n" + STRUCT_TOLERANCES + f"""
protected_regions:
  - name: original_faces
    kind: critical
    face_ids: [{hole85_id}, {fillet_id}]
""",
    )
    out = tmp_path / "face-id.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    curved = [face for face in inspect_file(out)["faces"] if face["surface"] != "plane"]
    assert len(curved) == 2
    assert any(face["concave"] is True and face["center"] == pytest.approx([85.0, 30.0, 5.0], abs=1e-3) for face in curved)
    assert any(face["surface"] == "cylinder" and face["concave"] is False and face["radius"] == pytest.approx(1.0) for face in curved)
    fillet_removed = next(item for item in result["removed_features"] if item["kind"] == "fillet")
    assert fillet_removed["face_count"] == 19
    assert len([item for item in result["removed_features"] if item["kind"] == "hole"]) == 1
    assert len([item for item in result["removed_features"] if item["kind"] == "boss"]) == 1


def test_protected_sphere_is_not_incidentally_removed(models: dict[str, Path], tmp_path: Path) -> None:
    inventory = inspect_file(models["rounded"])
    sphere_id = next(
        face["id"]
        for face in inventory["faces"]
        if face["surface"] == "sphere"
        and face["center"] == pytest.approx([0.5, 0.5, 0.5], abs=1e-3)
    )
    cfg = _write_config(
        tmp_path,
        "protect-sphere.yaml",
        "mode: structural\n" + STRUCT_TOLERANCES + f"""
protected_regions:
  - name: protected_sphere
    kind: critical
    face_ids: [{sphere_id}]
""",
    )
    out = tmp_path / "protect_sphere.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    after = inspect_file(out)
    assert any(
        face["surface"] == "sphere"
        and face["center"] == pytest.approx([0.5, 0.5, 0.5], abs=1e-3)
        for face in after["faces"]
    )
    # The only fillet group would indirectly destroy the protected sphere, so
    # it must be skipped and reported rather than silently accepted.
    assert not any(item["kind"] == "fillet" for item in result["removed_features"])
    skipped_fillet = next(item for item in result["skipped_features"] if item["kind"] == "fillet")
    assert "受保护面" in skipped_fillet["reason"]
    assert any("skipped_features" in warning for warning in result["warnings"])


def test_conservative_default_without_protected_regions(models: dict[str, Path], tmp_path: Path) -> None:
    result = optimize_file(models["rounded"], tmp_path / "default.step", mode="structural").to_dict()
    assert result["counts_after"]["faces"] == 10
    assert result["warnings"]
    assert any("小孔/小凸台" in warning for warning in result["warnings"])
    assert [item["kind"] for item in result["removed_features"]] == ["fillet"]
    assert result["removed_features"][0]["face_count"] == 20
    curved = [face for face in inspect_file(tmp_path / "default.step")["faces"] if face["surface"] == "cylinder"]
    assert sum(1 for face in curved if face["concave"] is True) == 2
    assert sum(1 for face in curved if face["concave"] is False and face["radius"] == pytest.approx(1.5)) == 1


def test_chamfered_box_cleaned_to_six_faces(models: dict[str, Path], tmp_path: Path) -> None:
    out = tmp_path / "chamfer_clean.step"
    result = optimize_file(models["chamfered"], out, mode="structural").to_dict()
    assert result["counts_before"]["faces"] == 26
    assert result["counts_after"]["faces"] == 6
    assert result["volume_before"] == pytest.approx(59665.333333, abs=1e-3)
    assert result["volume_after"] == pytest.approx(60000.0, abs=1e-3)
    assert len(result["removed_features"]) == 1
    removed = result["removed_features"][0]
    assert removed["kind"] == "trim"
    assert "chamfer" in removed["details"]
    assert removed["face_count"] == 20


def test_boss_and_blind_hole_removed_as_complete_features(models: dict[str, Path], tmp_path: Path) -> None:
    cfg = _write_config(
        tmp_path,
        "boss.yaml",
        "mode: structural\n" + """
tolerances:
  small_hole_radius: 2.2
  small_boss_radius: 3.2
  small_boss_height: 4.5
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [40, 20, -1], max: [60, 40, 5]}
""",
    )
    out = tmp_path / "boss_clean.step"
    result = optimize_file(models["boss_blind"], out, config_path=cfg).to_dict()
    assert result["counts_before"]["faces"] == 10
    assert result["counts_after"]["faces"] == 6
    assert result["volume_after"] == pytest.approx(60000.0, abs=1e-3)
    by_kind = {item["kind"]: item for item in result["removed_features"]}
    assert set(by_kind) == {"boss", "hole"}
    assert by_kind["boss"]["face_count"] == 2
    assert by_kind["hole"]["face_count"] == 2
    assert "boss_cap" in by_kind["boss"]["details"]
    assert "hole_cap" in by_kind["hole"]["details"]
    assert all(face["surface"] == "plane" for face in inspect_file(out)["faces"])


def test_volume_limit_rejects_risky_removal(models: dict[str, Path], tmp_path: Path) -> None:
    cfg = _write_config(
        tmp_path,
        "tight-volume.yaml",
        "mode: structural\n" + STRUCT_TOLERANCES + """
  max_volume_change_percent: 0.001
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [42, 26, -1], max: [58, 34, 11]}
""",
    )
    out = tmp_path / "tight.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    assert result["removed_features"] == []
    assert result["counts_after"]["faces"] == 30
    assert result["volume_after"] == pytest.approx(result["volume_before"], rel=1e-12)
    assert result["skipped_features"]
    assert all("超过上限" in item["reason"] for item in result["skipped_features"])
    assert any("候选特征组未删除" in warning for warning in result["warnings"])


def test_split_cylinders_are_removed_as_whole_holes_and_boss(
    split_rounded: Path, tmp_path: Path
) -> None:
    cfg = _write_config(
        tmp_path,
        "split_structure.yaml",
        "mode: structural\n" + STRUCT_TOLERANCES + """
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [42, 26, -1], max: [58, 34, 11]}
""",
    )
    out = tmp_path / "split_struct.step"
    before = inspect_file(split_rounded)
    assert before["counts"]["faces"] == 33
    result = optimize_file(split_rounded, out, config_path=cfg).to_dict()
    assert result["counts_after"]["faces"] == 6
    assert result["volume_after"] == pytest.approx(60000.0, abs=1e-3)
    holes = [item for item in result["removed_features"] if item["kind"] == "hole"]
    assert len(holes) == 2
    assert all(item["total_area"] == pytest.approx(94.24778, abs=1e-2) for item in holes)
    boss = next(item for item in result["removed_features"] if item["kind"] == "boss")
    assert boss["total_area"] == pytest.approx(35.342917, abs=1e-2)


@pytest.mark.parametrize("fixture_name", ["high_boss_single", "high_boss_split"])
def test_axially_split_tall_boss_is_not_mistaken_for_small_boss(
    models: dict[str, Path], tmp_path: Path, fixture_name: str
) -> None:
    cfg = _write_config(
        tmp_path,
        f"{fixture_name}.yaml",
        """mode: structural
tolerances: {small_boss_radius: 1.8, small_boss_height: 4.5}
protected_regions:
  - name: load_patch
    kind: load
    box: {min: [42, 26, -1], max: [58, 34, 5]}
""",
    )
    out = tmp_path / f"{fixture_name}.step"
    before = inspect_file(models[fixture_name])
    result = optimize_file(models[fixture_name], out, config_path=cfg).to_dict()
    assert not any(item["kind"] == "boss" for item in result["removed_features"])
    assert result["volume_after"] == pytest.approx(result["volume_before"], abs=1e-6)
    # Center functional boss (r=1.5) is 8 mm tall and must remain complete.
    center_cylinders = [
        face
        for face in inspect_file(out)["faces"]
        if face["surface"] == "cylinder"
        and face["radius"] == pytest.approx(1.5)
        and abs(face["center"][0] - 50.0) < 0.5
        and abs(face["center"][1] - 30.0) < 0.5
    ]
    assert center_cylinders
    # The boss top cap at z=18 must also remain.
    assert any(
        face["surface"] == "plane"
        and face["center"] == pytest.approx([50.0, 30.0, 18.0], abs=1e-3)
        for face in inspect_file(out)["faces"]
    )


def test_output_cannot_overwrite_input(models: dict[str, Path], tmp_path: Path) -> None:
    source = tmp_path / "copy.step"
    source.write_bytes(models["rounded"].read_bytes())
    before = _sha256(source)
    with pytest.raises(ValueError, match="不能与输入模型相同"):
        optimize_file(source, source, mode="structural")
    assert _sha256(source) == before
