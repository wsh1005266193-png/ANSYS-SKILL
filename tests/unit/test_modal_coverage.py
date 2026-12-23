"""A1 random-vibration modal coverage contract and evaluation tests."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from cae_auto.contract import load_case_file
from cae_auto.planning.modal_plan import evaluate_modal_coverage, resolve_rv_modal_plan
from cae_auto.planning.modal_random_resolver import build_modal_random_setup_from_case

REPO = Path(__file__).resolve().parents[2]
BENCH = REPO / "cases" / "_benchmarks"


def _rv_payload(**extra):
    return {
        "direction": "Z",
        "psd": [
            {"frequency_Hz": 20.0, "psd_g2_Hz": 0.002},
            {"frequency_Hz": 2000.0, "psd_g2_Hz": 0.01},
        ],
        **extra,
    }


def test_random_vibration_contract_optional_modal_fields() -> None:
    from cae_auto.contract.models import RandomVibrationSpec

    default = RandomVibrationSpec.model_validate(_rv_payload())
    assert default.maximum_modes is None
    assert default.target_frequency_hz is None
    assert default.coverage_factor == pytest.approx(1.5)

    configured = RandomVibrationSpec.model_validate(
        _rv_payload(maximum_modes=12, target_frequency_hz=3000.0, coverage_factor=1.8)
    )
    assert configured.maximum_modes == 12
    assert configured.target_frequency_hz == pytest.approx(3000.0)
    assert configured.coverage_factor == pytest.approx(1.8)

    for bad in (
        {"maximum_modes": 0},
        {"maximum_modes": True},
        {"target_frequency_hz": 0},
        {"coverage_factor": 1.0},
    ):
        with pytest.raises(ValidationError):
            RandomVibrationSpec.model_validate(_rv_payload(**bad))


def test_resolve_modal_plan_legacy_explicit_and_target_default() -> None:
    from cae_auto.contract.models import RandomVibrationSpec

    legacy = resolve_rv_modal_plan(RandomVibrationSpec.model_validate(_rv_payload()))
    assert legacy.maximum_modes == 6
    assert legacy.required_frequency_hz == pytest.approx(3000.0)
    assert legacy.source == "legacy_default"

    explicit = resolve_rv_modal_plan(
        RandomVibrationSpec.model_validate(_rv_payload(maximum_modes=12))
    )
    assert explicit.maximum_modes == 12
    assert explicit.source == "explicit_modes"

    target_only = resolve_rv_modal_plan(
        RandomVibrationSpec.model_validate(_rv_payload(target_frequency_hz=3200.0))
    )
    assert target_only.maximum_modes == 20
    assert target_only.required_frequency_hz == pytest.approx(3200.0)
    assert target_only.source == "target_default_20"

    explicit_target = resolve_rv_modal_plan(
        RandomVibrationSpec.model_validate(
            _rv_payload(maximum_modes=14, target_frequency_hz=3200.0)
        )
    )
    assert explicit_target.maximum_modes == 14
    assert explicit_target.required_frequency_hz == pytest.approx(3200.0)


def test_evaluate_modal_coverage_flags_dz097_and_handles_missing() -> None:
    dz097 = [471.0304643012, 721.5575375724, 876.8342836768, 954.1230170356, 1281.308732646, 1377.23949119]
    insufficient = evaluate_modal_coverage(
        dz097, required_hz=3000.0, maximum_modes=6, coverage_factor=1.5
    )
    assert insufficient["highest_extracted_hz"] == pytest.approx(1377.23949119)
    assert insufficient["required_hz"] == pytest.approx(3000.0)
    assert insufficient["sufficient"] is False
    assert insufficient["severity"] == "review"
    assert insufficient["suggested_maximum_modes"] == 20

    sufficient = evaluate_modal_coverage(
        [471.0, 1500.0, 3100.0], required_hz=3000.0, maximum_modes=12, coverage_factor=1.5
    )
    assert sufficient["sufficient"] is True
    assert sufficient["severity"] == "ok"
    assert sufficient["suggested_maximum_modes"] is None

    missing = evaluate_modal_coverage(None, required_hz=3000.0, maximum_modes=6)
    assert missing["sufficient"] is None
    assert missing["severity"] == "unverified"


def test_modal_random_resolver_uses_configured_maximum_modes(tmp_path: Path) -> None:
    case_dir = tmp_path / "rv_case"
    import shutil

    shutil.copytree(BENCH / "rv_case", case_dir)
    case_path = case_dir / "case.yaml"
    raw = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    raw["random_vibration"]["maximum_modes"] = 12
    raw["random_vibration"]["target_frequency_hz"] = 3000.0
    case_path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")
    bundle = load_case_file(case_path)
    inventory = yaml.safe_load((case_dir / "observed_inventory.json").read_text(encoding="utf-8"))
    resolved = build_modal_random_setup_from_case(
        bundle.case, inventory, element_size_mm=2.0
    )
    assert resolved.setup.maximum_modes == 12
