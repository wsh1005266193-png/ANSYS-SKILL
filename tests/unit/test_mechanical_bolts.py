from __future__ import annotations

import json
import math
import re

import pytest

from cae_auto.ansys.mechanical_bolts import (
    BeamBoltEquivalent,
    MechanicalBoltStaticSetup,
    beam_axial_stiffness_N_per_m,
    beam_cross_section_area_m2,
    render_mechanical_bolts_readback,
    render_mechanical_bolts_static_setup,
)

E_STEEL_PA = 200.0e9


def bolt(**overrides: object) -> BeamBoltEquivalent:
    kwargs: dict[str, object] = {
        "bolt_id": "B1",
        "reference_face_ids": (27,),
        "mobile_face_ids": (53,),
        "radius_mm": 3.0,
        "material": "Structural Steel",
        "scoping": "direct",
    }
    kwargs.update(overrides)
    return BeamBoltEquivalent(**kwargs)  # type: ignore[arg-type]


def setup(**overrides: object) -> MechanicalBoltStaticSetup:
    kwargs: dict[str, object] = {
        "active_body_indices": (0, 1),
        "fixed_face_ids": (20,),
        "load_face_ids": (46,),
        "load_vector_N": (1000.0, 0.0, 0.0),
        "element_size_mm": 2.5,
        "bolts": (bolt(),),
        "result_prefix": "bolt_beam",
    }
    kwargs.update(overrides)
    return MechanicalBoltStaticSetup(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Pure numerical helpers
# ---------------------------------------------------------------------------


def test_beam_area_and_stiffness_for_probe_fixture() -> None:
    area = beam_cross_section_area_m2(0.003)
    assert area == pytest.approx(math.pi * 9.0e-6, rel=1e-15)
    k = beam_axial_stiffness_N_per_m(E_STEEL_PA, 0.003, 0.02)
    assert k == pytest.approx(200.0e9 * math.pi * 0.003**2 / 0.02, rel=1e-15)
    assert k / 1.0e6 == pytest.approx(282.7433388230814, rel=1e-13)


def test_series_bar_plus_beam_analytic_estimate() -> None:
    # Not a module function: pins the hand-check used in the report.
    # 2 bars 0.04 m long, 10x10 mm section, plus 0.02 m circular beam r=3 mm.
    k_bar = E_STEEL_PA * (0.01 * 0.01) / 0.04
    k_beam = beam_axial_stiffness_N_per_m(E_STEEL_PA, 0.003, 0.02)
    k_total = 1.0 / (1.0 / k_bar + 1.0 / k_bar + 1.0 / k_beam)
    u = 1000.0 / k_total
    assert u == pytest.approx(7.536776529793182e-6, rel=1e-12)


@pytest.mark.parametrize("radius", [0.0, -0.003, float("nan"), float("inf"), -float("inf")])
def test_beam_area_rejects_invalid_radius(radius: float) -> None:
    with pytest.raises(ValueError, match="radius_m"):
        beam_cross_section_area_m2(radius)


@pytest.mark.parametrize(
    ("e", "r", "length", "message"),
    [
        (0.0, 0.003, 0.02, "youngs_modulus_Pa"),
        (-1.0, 0.003, 0.02, "youngs_modulus_Pa"),
        (float("nan"), 0.003, 0.02, "youngs_modulus_Pa"),
        (E_STEEL_PA, 0.0, 0.02, "radius_m"),
        (E_STEEL_PA, 0.003, 0.0, "length_m"),
        (E_STEEL_PA, 0.003, -0.02, "length_m"),
        (E_STEEL_PA, 0.003, float("inf"), "length_m"),
    ],
)
def test_beam_stiffness_rejects_invalid_inputs(e: float, r: float, length: float, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        beam_axial_stiffness_N_per_m(e, r, length)


# ---------------------------------------------------------------------------
# BeamBoltEquivalent validation
# ---------------------------------------------------------------------------


def test_bolt_payload_roundtrip() -> None:
    payload = bolt().to_payload()
    assert payload == {
        "bolt_id": "B1",
        "reference_face_ids": [27],
        "mobile_face_ids": [53],
        "radius_mm": 3.0,
        "material": "Structural Steel",
        "scoping": "direct",
    }
    assert bolt(material=None, scoping="remote_deformable").to_payload()["material"] is None


@pytest.mark.parametrize("scoping", ["direct", "remote_deformable", "remote_rigid"])
def test_bolt_accepts_documented_scoping_modes(scoping: str) -> None:
    b = bolt(scoping=scoping)
    b.validate()
    assert b.to_payload()["scoping"] == scoping


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"bolt_id": ""}, "bolt_id"),
        ({"bolt_id": "B 1"}, "bolt_id"),
        ({"bolt_id": "螺栓"}, "bolt_id"),
        ({"reference_face_ids": ()}, "reference_face_ids"),
        ({"mobile_face_ids": ()}, "mobile_face_ids"),
        ({"reference_face_ids": (27, 27)}, "reference_face_ids"),
        ({"reference_face_ids": (-1,)}, "reference_face_ids"),
        ({"reference_face_ids": (27, 53), "mobile_face_ids": (53,)}, "不能共用面"),
        ({"radius_mm": 0.0}, "radius_mm"),
        ({"radius_mm": -1.0}, "radius_mm"),
        ({"radius_mm": float("nan")}, "radius_mm"),
        ({"radius_mm": float("inf")}, "radius_mm"),
        ({"material": ""}, "material"),
        ({"material": "   "}, "material"),
        ({"material": "钢"}, "material"),
        ({"material": "line\nbreak"}, "material"),
        ({"scoping": "welded"}, "scoping"),
    ],
)
def test_invalid_bolt_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        bolt(**overrides).validate()


def test_bool_face_id_and_radius_rejected() -> None:
    with pytest.raises(ValueError, match="reference_face_ids"):
        BeamBoltEquivalent("B1", (True,), (53,), 3.0).validate()
    with pytest.raises(ValueError, match="radius_mm"):
        BeamBoltEquivalent("B1", (27,), (53,), True).validate()  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# MechanicalBoltStaticSetup validation
# ---------------------------------------------------------------------------


def test_setup_accepts_multiple_distinct_bolts() -> None:
    cfg = setup(bolts=(bolt(), bolt(bolt_id="B2", reference_face_ids=(28,), mobile_face_ids=(54,))))
    cfg.validate()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"active_body_indices": ()}, "active_body_indices"),
        ({"active_body_indices": (0, 0)}, "active_body_indices"),
        ({"active_body_indices": (-1,)}, "active_body_indices"),
        ({"fixed_face_ids": ()}, "fixed_face_ids"),
        ({"load_face_ids": ()}, "load_face_ids"),
        ({"fixed_face_ids": (20,), "load_face_ids": (20,)}, "不能共用面"),
        ({"load_vector_N": (0.0, 0.0, 0.0)}, "零向量"),
        ({"load_vector_N": (1.0, float("nan"), 0.0)}, "load_vector_N"),
        ({"load_vector_N": (1.0, 0.0)}, "load_vector_N"),
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"element_size_mm": -2.5}, "element_size_mm"),
        ({"element_size_mm": float("inf")}, "element_size_mm"),
        ({"bolts": ()}, "bolts"),
        ({"bolts": (bolt(), bolt())}, "bolt_id 不能重复"),
        ({"result_prefix": ""}, "result_prefix"),
        ({"result_prefix": "bad prefix"}, "result_prefix"),
        ({"result_prefix": "前缀"}, "result_prefix"),
    ],
)
def test_invalid_setup_rejected(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        setup(**overrides).validate()


def test_setup_rejects_non_bolt_element() -> None:
    with pytest.raises(ValueError, match="BeamBoltEquivalent"):
        setup(bolts=("B1",)).validate()


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

TOKENS = ("@ACTIVE_BODY_INDICES@", "@FIXED_FACE_IDS@", "@LOAD_FACE_IDS@", "@LOAD_VECTOR_N@",
          "@ELEMENT_SIZE_MM@", "@SUPPRESS_INACTIVE@", "@RESULT_PREFIX@", "@BOLTS_JSON@")


def test_render_setup_ascii_compiles_and_replaces_tokens() -> None:
    script = render_mechanical_bolts_static_setup(setup())
    assert script.isascii()
    compile(script, "<mechanical_bolts_setup>", "exec")
    assert "@ROUND_DIR@" in script
    for token in TOKENS:
        assert token not in script
    assert "ACTIVE_BODY_INDICES = [0, 1]" in script
    assert "FIXED_FACE_IDS = [20]" in script
    assert "LOAD_FACE_IDS = [46]" in script
    assert "LOAD_VECTOR_N = [1000.0, 0.0, 0.0]" in script
    assert "ELEMENT_SIZE_MM = 2.5" in script
    assert 'RESULT_PREFIX = "bolt_beam"' in script
    assert "SUPPRESS_INACTIVE = True" in script
    assert "conns.AddBeam()" in script
    assert 'beam.Radius = Quantity(float(item["radius_mm"]), "mm")' in script
    assert "beam.ReferenceLocation = ref_sel" in script
    assert "rp_ref.Behavior = behavior" in script
    assert "BOLTS = json.loads(BOLTS_JSON)" in script
    assert "analysis.AddFixedSupport()" in script
    assert "model.Solve(True)" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert "def parse_length_mm(raw):" in script
    assert "mesh_element_size_requested_mm" in script
    assert "mesh_element_size_readback" in script
    assert "mesh_use_adaptive_sizing_readback" in script


def test_render_setup_payload_json_roundtrip() -> None:
    cfg = setup(
        bolts=(
            bolt(bolt_id="B1", reference_face_ids=(27, 28), mobile_face_ids=(53, 54), radius_mm=4.5,
                 scoping="remote_deformable", material='Steel "A"'),
            bolt(bolt_id="B2", reference_face_ids=(29,), mobile_face_ids=(55,), radius_mm=2.0,
                 scoping="remote_rigid", material=None),
        )
    )
    script = render_mechanical_bolts_static_setup(cfg)
    match = re.search(r"^BOLTS_JSON = (\".*\")$", script, re.MULTILINE)
    assert match is not None
    inner_text = json.loads(match.group(1))
    payload = json.loads(inner_text)
    assert [p["bolt_id"] for p in payload] == ["B1", "B2"]
    assert payload[0] == {
        "bolt_id": "B1",
        "reference_face_ids": [27, 28],
        "mobile_face_ids": [53, 54],
        "radius_mm": 4.5,
        "material": 'Steel "A"',
        "scoping": "remote_deformable",
    }
    assert payload[1]["material"] is None
    assert payload[1]["scoping"] == "remote_rigid"
    assert script.isascii()


def test_render_setup_suppress_inactive_false() -> None:
    script = render_mechanical_bolts_static_setup(setup(suppress_inactive_bodies=False))
    assert "SUPPRESS_INACTIVE = False" in script


def test_render_readback_ascii_compiles_and_keeps_round_token() -> None:
    script = render_mechanical_bolts_readback()
    assert script.isascii()
    compile(script, "<mechanical_bolts_readback>", "exec")
    assert "@ROUND_DIR@" in script
    assert "results_after_update.json" in script
    assert "models" not in script  # no stray template text
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script
