"""Random-vibration modal-plan helpers (v1.2.x A1).

Resolves ``maximum_modes`` / target-frequency config and evaluates whether the
extracted modes cover the requested frequency range.  Coverage checks never
rewrite the solver ``status``; they feed the review/verification block.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Sequence


@dataclass(frozen=True)
class ModalPlan:
    maximum_modes: int
    required_frequency_hz: float
    target_frequency_hz: float | None
    coverage_factor: float
    source: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def resolve_rv_modal_plan(rv: Any, *, legacy_default: int = 6) -> ModalPlan:
    """Resolve a ModalPlan from a ``RandomVibrationSpec`` (or compatible object)."""
    if getattr(rv, "psd", None) is None or len(rv.psd) == 0:
        raise ValueError("random_vibration.psd 不能为空")
    psd_max = max(float(point.frequency_Hz) for point in rv.psd)
    # coverage_factor=1.5 (required band = PSD max x 1.5) is an engineering
    # heuristic with no known standard basis (research review §3, "未找到标准
    # 依据").  The primary modal-coverage criterion should be the cumulative
    # effective modal mass participation >= 0.90 per direction
    # (EC8 / EN 1998-1 4.3.3.3.1(3)); see
    # cae_auto.engineering_checks.check_modal_mass_participation.  Default
    # value intentionally unchanged until a standard-sourced rule exists.
    coverage_factor = float(getattr(rv, "coverage_factor", 1.5))
    target = getattr(rv, "target_frequency_hz", None)
    if target is not None:
        required = float(target)
    else:
        required = psd_max * coverage_factor
    if required <= 0.0 or required != required:
        raise ValueError(f"required_frequency_hz 非法: {required!r}")
    explicit_modes = getattr(rv, "maximum_modes", None)
    if explicit_modes is not None:
        modes = int(explicit_modes)
        source = "explicit_modes"
    elif target is not None:
        # Initial default when only a target frequency is provided.  This is a
        # user-overridable starting assumption, not an automatic mode-expansion
        # rule; the post-solve coverage check flags insufficient plans.
        modes = 20
        source = "target_default_20"
    else:
        modes = int(legacy_default)
        source = "legacy_default"
    if modes <= 0:
        raise ValueError(f"maximum_modes 必须为正整数: {modes!r}")
    return ModalPlan(
        maximum_modes=modes,
        required_frequency_hz=required,
        target_frequency_hz=None if target is None else float(target),
        coverage_factor=coverage_factor,
        source=source,
    )


def evaluate_modal_coverage(
    modal_frequencies_hz: Sequence[Any] | None,
    *,
    required_hz: float,
    maximum_modes: int,
    coverage_factor: float = 1.5,
) -> dict[str, Any]:
    """Return a read-only modal coverage assessment (never raises on missing data)."""
    highest: float | None = None
    if isinstance(modal_frequencies_hz, (list, tuple)):
        values: list[float] = []
        for value in modal_frequencies_hz:
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number == number and number not in (float("inf"), float("-inf")):
                values.append(number)
        if values:
            highest = max(values)
    if highest is None:
        return {
            "highest_extracted_hz": None,
            "required_hz": float(required_hz),
            "coverage_ratio_of_psd_max": None,
            "coverage_factor": float(coverage_factor),
            "maximum_modes": int(maximum_modes),
            "sufficient": None,
            "severity": "unverified",
            "suggested_maximum_modes": None,
        }
    sufficient = bool(highest >= float(required_hz))
    return {
        "highest_extracted_hz": highest,
        "required_hz": float(required_hz),
        "coverage_ratio_of_psd_max": (
            None if float(required_hz) <= 0.0 else highest / float(required_hz)
        ),
        "coverage_factor": float(coverage_factor),
        "maximum_modes": int(maximum_modes),
        "sufficient": sufficient,
        "severity": "ok" if sufficient else "review",
        "suggested_maximum_modes": (
            None if sufficient else max(20, int(maximum_modes) * 2)
        ),
    }
