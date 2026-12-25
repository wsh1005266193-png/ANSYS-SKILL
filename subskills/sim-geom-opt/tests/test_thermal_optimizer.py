from __future__ import annotations

from pathlib import Path

import pytest

from sim_geom_opt.optimizer import inspect_file, optimize_file
from sim_geom_opt.features import FaceGeometry
from sim_geom_opt.geometry import BBox3
from sim_geom_opt.optimizer import _group_fully_removed


def _write_config(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


THERMAL_TOLERANCES = """
tolerances:
  small_fillet_radius: 1.5
  small_hole_radius: 2.0
  small_boss_radius: 2.0
  small_boss_height: 4.0
"""


def test_steady_thermal_preserves_cooling_holes_and_boss_by_default(
    models: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "thermal_default.step"
    result = optimize_file(models["rounded"], out, mode="thermal-steady").to_dict()
    assert result["counts_before"]["faces"] == 30
    assert result["counts_after"]["faces"] == 10
    assert [item["kind"] for item in result["removed_features"]] == ["fillet"]
    assert result["removed_features"][0]["face_count"] == 20
    assert result["warnings"]
    assert any("protected_regions" in warning for warning in result["warnings"])
    curved = [face for face in inspect_file(out)["faces"] if face["surface"] == "cylinder"]
    assert sum(1 for face in curved if face["concave"] is True) == 2
    assert any(face["concave"] is False and face["radius"] == pytest.approx(1.5) for face in curved)


def test_split_half_cylinders_remain_holes_and_are_not_removed_as_fillets(
    split_rounded: Path, tmp_path: Path
) -> None:
    out = tmp_path / "split_thermal.step"
    result = optimize_file(split_rounded, out, mode="thermal-steady").to_dict()
    assert result["volume_after"] == pytest.approx(59879.834081, abs=1e-3)
    removed_kinds = [item["kind"] for item in result["removed_features"]]
    assert removed_kinds == ["fillet"]
    assert result["removed_features"][0]["face_count"] == 20
    after = inspect_file(out)
    concave_cylinders = [
        face for face in after["faces"] if face["surface"] == "cylinder" and face["concave"] is True
    ]
    assert concave_cylinders
    centers = sorted((round(face["center"][0], 1), round(face["center"][1], 1)) for face in concave_cylinders)
    assert (70.0, 30.0) in centers and (85.0, 30.0) in centers
    assert any(
        face["surface"] == "cylinder" and face["concave"] is False and face["radius"] == pytest.approx(1.5)
        for face in after["faces"]
    )


def test_merged_back_cylinder_is_not_reported_as_removed() -> None:
    bbox = BBox3((0.0, 0.0, 0.0), (1.0, 1.0, 1.0))
    half_a = FaceGeometry(
        index=1, area=47.12, perimeter=50.0, hydraulic_diameter=3.77,
        center=(70.0, 31.0, 5.0), bbox=bbox, surface_type="cylinder",
        radius=1.5, angular_span=3.14159, axial_length=10.0, concave=True,
    )
    half_b = FaceGeometry(
        index=2, area=47.12, perimeter=50.0, hydraulic_diameter=3.77,
        center=(70.0, 29.0, 5.0), bbox=bbox, surface_type="cylinder",
        radius=1.5, angular_span=3.14159, axial_length=10.0, concave=True,
    )
    merged = FaceGeometry(
        index=1, area=94.25, perimeter=100.0, hydraulic_diameter=3.77,
        center=(70.0, 30.0, 5.0), bbox=bbox, surface_type="cylinder",
        radius=1.5, angular_span=6.28318, axial_length=10.0, concave=True,
    )
    summary = {
        "total_area": 94.24,
        "center": [70.0, 30.0, 5.0],
        "surface_types": ["cylinder"],
        "max_radius": 1.5,
    }
    assert _group_fully_removed([merged], [half_a, half_b], summary, 0.5) is False
    assert _group_fully_removed([], [half_a, half_b], summary, 0.5) is True


def test_heat_source_region_protects_boss_when_boss_cleaning_enabled(
    models: dict[str, Path], tmp_path: Path
) -> None:
    cfg = _write_config(
        tmp_path,
        "thermal_boss.yaml",
        "mode: thermal-steady\nrules: {small_bosses: true}\n" + THERMAL_TOLERANCES + """
protected_regions:
  - name: heat_source_boss
    kind: heat_source
    box: {min: [17, 12, 9], max: [23, 18, 14]}
""",
    )
    out = tmp_path / "thermal_boss.step"
    result = optimize_file(models["rounded"], out, config_path=cfg).to_dict()
    assert [item["kind"] for item in result["removed_features"]] == ["fillet"]
    curved = [face for face in inspect_file(out)["faces"] if face["surface"] == "cylinder"]
    assert any(face["concave"] is False and face["radius"] == pytest.approx(1.5) for face in curved)
    # Boss top cap is protected together with the side wall.
    assert any(face["surface"] == "plane" and face["center"] == pytest.approx([20.0, 15.0, 13.0], abs=1e-3) for face in inspect_file(out)["faces"])


def test_transient_margin_is_larger_than_steady_margin(models: dict[str, Path], tmp_path: Path) -> None:
    cfg_text = """
protected_regions:
  - name: near_fillet
    kind: heat_source
    sphere: {center: [50, -0.9, -0.9], radius: 0.1}
"""
    steady_cfg = _write_config(tmp_path, "steady_margin.yaml", "mode: thermal-steady\n" + THERMAL_TOLERANCES + cfg_text)
    transient_cfg = _write_config(tmp_path, "transient_margin.yaml", "mode: thermal-transient\n" + THERMAL_TOLERANCES + cfg_text)
    steady = optimize_file(models["rounded"], tmp_path / "steady_margin.step", config_path=steady_cfg).to_dict()
    transient = optimize_file(models["rounded"], tmp_path / "transient_margin.step", config_path=transient_cfg).to_dict()
    assert steady["counts_after"]["faces"] == 10
    assert transient["counts_after"]["faces"] > steady["counts_after"]["faces"]
    steady_fillet = next(item for item in steady["removed_features"] if item["kind"] == "fillet")
    transient_fillet = next(item for item in transient["removed_features"] if item["kind"] == "fillet")
    assert steady_fillet["face_count"] == 20
    assert transient_fillet["face_count"] < 20
    remaining_curved = [face for face in inspect_file(tmp_path / "transient_margin.step")["faces"] if face["surface"] != "plane"]
    assert remaining_curved
    assert any(face["surface"] == "cylinder" and face["concave"] is False and face["radius"] == pytest.approx(1.0) for face in remaining_curved)


def test_icepak_preserves_fin_and_planar_geometry_by_default(
    models: dict[str, Path], tmp_path: Path
) -> None:
    out = tmp_path / "icepak_default.step"
    result = optimize_file(models["finned"], out, mode="icepak").to_dict()
    assert result["counts_before"]["faces"] == 11
    assert result["counts_after"]["faces"] == 11
    assert result["removed_features"] == []
    assert result["volume_after"] == pytest.approx(60400.0, abs=1e-6)
    assert result["warnings"]

    cfg = _write_config(
        tmp_path,
        "icepak_protected.yaml",
        "mode: icepak\nprotected_regions:\n"
        "  - name: heatsink_fin\n    kind: heatsink\n    box: {min: [38, 27, 9], max: [62, 33, 21]}\n"
        "  - name: airflow\n    kind: airflow\n    box: {min: [-1, -1, 10], max: [101, 61, 21]}\n",
    )
    protected = optimize_file(models["finned"], tmp_path / "icepak_protected.step", config_path=cfg).to_dict()
    assert protected["counts_after"]["faces"] == 11
    assert protected["warnings"] == []


def test_thermal_chamfer_gate_and_planar_sliver_opt_in(
    models: dict[str, Path], tmp_path: Path
) -> None:
    # rules.chamfers owns chamfer removal and is independent of planar_slivers:
    # thermal defaults keep planar_slivers=false (fins/thin walls) yet still
    # remove geometry-recognized planar chamfers.
    default = optimize_file(models["chamfered"], tmp_path / "thermal_planar_off.step", mode="thermal-steady").to_dict()
    assert default["counts_after"]["faces"] == 6
    assert default["volume_after"] == pytest.approx(60000.0, abs=1e-3)
    assert [item["kind"] for item in default["removed_features"]] == ["trim"]

    # chamfers=false must protect chamfer strips and corner scraps even when
    # sliver_faces/planar_slivers are enabled.
    chamfers_off_cfg = _write_config(
        tmp_path,
        "thermal_chamfers_off.yaml",
        "mode: thermal-steady\n"
        "rules: {chamfers: false, sliver_faces: true, planar_slivers: true}\n"
        "tolerances: {small_chamfer_width: 1.5, sliver_max_area: 250, tiny_face_area: 20}\n",
    )
    chamfers_off = optimize_file(
        models["chamfered"], tmp_path / "thermal_chamfers_off.step", config_path=chamfers_off_cfg
    ).to_dict()
    assert chamfers_off["counts_after"]["faces"] == 26
    assert chamfers_off["removed_features"] == []

    # Explicit planar_slivers opt-in still cleans chamfers when chamfers=true.
    cfg = _write_config(
        tmp_path,
        "thermal_planar_on.yaml",
        "mode: thermal-steady\nrules: {planar_slivers: true}\n"
        "tolerances: {small_chamfer_width: 1.5, sliver_max_area: 250, tiny_face_area: 20}\n",
    )
    opt_in = optimize_file(models["chamfered"], tmp_path / "thermal_planar_on.step", config_path=cfg).to_dict()
    assert opt_in["counts_after"]["faces"] == 6
    assert opt_in["volume_after"] == pytest.approx(60000.0, abs=1e-3)
    assert [item["kind"] for item in opt_in["removed_features"]] == ["trim"]
