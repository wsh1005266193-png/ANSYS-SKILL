from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from cae_auto.contract import load_case_file, parse_case_dict
from cae_auto.contract.loader import DuplicateKeyError


def minimal_case() -> dict:
    return {
        "schema_version": "1.0",
        "case_id": "demo_001",
        "model": {"file": "model.step", "units": "mm"},
        "materials": [{"target": "body:base", "grade": "ADC12"}],
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0, 0, -500]}],
        "gravity": {"direction": [0, 0, -1]},
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "bolts": [
            {
                "id": "B1",
                "position_mm": [10, 20, 0],
                "axis": [0, 0, 1],
                "diameter_mm": 5,
                "grade": "8.8",
                "connection": "bonded_equivalent",
            }
        ],
        "thermal": {"sources": [{"target": "body:chip", "power_W": 35}]},
        "random_vibration": {
            "direction": "Z",
            "psd": [
                {"frequency_Hz": 10, "psd_g2_Hz": 0.01},
                {"frequency_Hz": 2000, "psd_g2_Hz": 0.001},
            ],
        },
        "shock": {
            "kind": "srs",
            "direction": "Z",
            "spectrum": [
                {"frequency_Hz": 100, "acceleration_g": 20},
                {"frequency_Hz": 2000, "acceleration_g": 500},
            ],
        },
    }


def test_minimal_case_and_yaml_roundtrip(tmp_path: Path) -> None:
    case_dict = minimal_case()
    (tmp_path / "model.step").write_text("ISO-10303-21;", encoding="utf-8")
    source = tmp_path / "case.yaml"
    source.write_text(yaml.safe_dump(case_dict, allow_unicode=True, sort_keys=False), encoding="utf-8")
    bundle = load_case_file(source)
    assert bundle.case.case_id == "demo_001"
    assert bundle.case.gravity is not None
    assert bundle.case.loads[0].vector_N == (0.0, 0.0, -500.0)
    assert bundle.case.random_vibration is not None
    assert bundle.case.random_vibration.damping_ratio is None  # None -> solver template default 1%; not from defaults.yaml
    assert bundle.case.shock is not None and bundle.case.shock.kind == "srs"
    assert bundle.model_path == (tmp_path / "model.step").resolve()


def test_defaults_yaml_is_versioned_and_loadable() -> None:
    path = Path(__file__).resolve().parents[2] / "config" / "defaults.yaml"
    defaults = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert defaults["schema_version"] == "1.0"
    assert defaults["units"]["mechanical_active_units"] == {
        "length": "m",
        "force": "N",
        "stress": "Pa",
        "temperature": "C",
    }
    assert defaults["units"]["input_length_default"] == "mm"
    assert defaults["modal"]["extract_modes"] == 6
    assert defaults["random_vibration"]["damping_ratio"] == 0.01
    assert defaults["random_vibration"]["modal_basis"] == 6
    assert defaults["random_vibration"]["linearity_psd_scale_factor"] == 4.0
    assert defaults["random_vibration"]["output_sigma"] == [1.0]
    assert defaults["shock"]["srs_damping_ratio"] == 0.02
    assert defaults["shock"]["modal_combination"] == "CQC"
    assert defaults["shock"]["modal_basis"] == 6
    assert defaults["thermal"]["ambient_C"] is None
    assert "no implicit ambient" in defaults["thermal"]["note"]
    assert defaults["solver"]["serialized_license_access"] is True
    assert defaults["solver"]["run_root"].endswith("ansys_work")
    assert defaults["solver"]["env_overrides"]["run_root"] == "CAE_AUTO_RUN_ROOT"
    # These were removed: not wired into code / not loaded from this file.
    assert "radiation_enabled" not in defaults["thermal"]
    assert "fail_on_verification_mode" not in defaults["solver"]
    assert "fail_on_missing_or_stale_results" not in defaults["solver"]


def test_duplicate_yaml_key_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "duplicate.yaml"
    source.write_text("case_id: a\ncase_id: b\n", encoding="utf-8")
    with pytest.raises(DuplicateKeyError, match="重复键"):
        load_case_file(source, check_model_exists=False)


def test_missing_model_file_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "case.yaml"
    source.write_text(yaml.safe_dump(minimal_case(), allow_unicode=True), encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="model.file"):
        load_case_file(source)


def test_unknown_field_rejected() -> None:
    data = minimal_case()
    data["unexpected"] = True
    with pytest.raises(ValidationError):
        parse_case_dict(data)


def test_numeric_string_rejected() -> None:
    data = minimal_case()
    data["gravity"] = {"direction": [0, 0, "-1"]}
    with pytest.raises(ValidationError):
        parse_case_dict(data)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda d: d["gravity"].update(direction=[0, 0, 0]), "零向量"),
        (lambda d: d["loads"][0].update(vector_N=[0, 0, 0]), "零向量"),
        (lambda d: d["materials"][0].pop("grade"), "grade 或显式 properties"),
        (lambda d: d["materials"][0].update(properties={"youngs_modulus_Pa": 1e9, "poisson_ratio": 0.51, "density_kg_m3": 2700}), "less than 0.5"),
        (lambda d: d["thermal"].update(sources=[]), "at least 1 item"),
        (lambda d: d["thermal"].update(convection_targets=["face:F1"]), "convection_W_m2K"),
        (lambda d: d["random_vibration"].update(damping_ratio=1.0), "less than 1"),
    ],
)
def test_basic_invalid_values_rejected(mutation, message: str) -> None:
    data = minimal_case()
    mutation(data)
    with pytest.raises(ValidationError, match=message):
        parse_case_dict(data)


def test_psd_must_be_strictly_increasing() -> None:
    data = minimal_case()
    data["random_vibration"]["psd"] = [
        {"frequency_Hz": 100, "psd_g2_Hz": 0.01},
        {"frequency_Hz": 100, "psd_g2_Hz": 0.001},
    ]
    with pytest.raises(ValidationError, match="严格递增"):
        parse_case_dict(data)


def test_shock_kind_discriminates_and_time_starts_at_zero() -> None:
    data = minimal_case()
    data["shock"] = {
        "kind": "time_history",
        "direction": "Z",
        "samples": [
            {"time_s": 0.001, "acceleration_g": 0},
            {"time_s": 0.002, "acceleration_g": 10},
            {"time_s": 0.003, "acceleration_g": 0},
        ],
    }
    with pytest.raises(ValidationError, match="time_s=0"):
        parse_case_dict(data)


def test_bolt_beam_requires_spec_and_preload_only_on_beam() -> None:
    data = minimal_case()
    del data["bolts"][0]["diameter_mm"]
    data["bolts"][0]["connection"] = "beam"
    with pytest.raises(ValidationError, match="diameter_mm"):
        parse_case_dict(data)
    data = minimal_case()
    data["bolts"][0]["preload_N"] = 1000
    with pytest.raises(ValidationError, match="只允许用于"):
        parse_case_dict(data)


def test_duplicate_bolt_id_rejected() -> None:
    data = minimal_case()
    data["bolts"].append(deepcopy(data["bolts"][0]))
    with pytest.raises(ValidationError, match="bolts.id"):
        parse_case_dict(data)
