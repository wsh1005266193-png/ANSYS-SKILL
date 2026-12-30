"""Versioned, fail-fast input contract.

User-provided inputs stay in business/SI units. Solver adapters convert to a
single solver unit system and record the conversion in the run manifest.
"""

from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

Axis = Literal["X", "Y", "Z", "-X", "-Y", "-Z"]


def _tuple_from_yaml(value: object) -> object:
    # YAML has no tuple type; only normalize the container, not numeric types.
    return tuple(value) if isinstance(value, list) else value


Vec3 = Annotated[tuple[float, float, float], BeforeValidator(_tuple_from_yaml)]
PositiveFinite = Annotated[float, Field(gt=0, allow_inf_nan=False)]
NonNegativeFinite = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Selector = Annotated[
    str,
    Field(
        min_length=3,
        max_length=160,
        pattern=r"^[a-z][a-z_]*:[^\s].*$",
        description="Stable selector, e.g. face:F_fixed or body:base",
    ),
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


def _require_nonzero(vec: Vec3, label: str) -> Vec3:
    if sum(v * v for v in vec) <= 1e-30:
        raise ValueError(f"{label} 不能是零向量")
    return vec


def _require_increasing(values: list[float], label: str) -> None:
    if any(b <= a for a, b in zip(values, values[1:])):
        raise ValueError(f"{label} 必须严格递增")


class ModelSpec(StrictModel):
    file: str = Field(min_length=1)
    units: Literal["mm", "m"] = "mm"

    @field_validator("file")
    @classmethod
    def validate_file(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("model.file 不能包含 NUL")
        return value


class FaceIdsRule(StrictModel):
    mode: Literal["face_ids"]
    ids: list[int] = Field(min_length=1)

    @field_validator("ids")
    @classmethod
    def validate_ids(cls, value: list[int]) -> list[int]:
        if any(item <= 0 for item in value):
            raise ValueError("face_ids 必须为正整数")
        if len(value) != len(set(value)):
            raise ValueError("face_ids 不能重复")
        return value


class BodyExtremeCentroidRule(StrictModel):
    """Deterministic selector from inventory centroids along one global axis."""

    mode: Literal["body_extreme_centroid"]
    bodies: list[int] = Field(min_length=1)
    axis: Literal["X", "Y", "Z"]
    side: Literal["min", "max"]
    tolerance_raw: NonNegativeFinite = 1e-6
    min_area_raw: NonNegativeFinite | None = None

    @field_validator("bodies")
    @classmethod
    def validate_bodies(cls, value: list[int]) -> list[int]:
        if any(item < 0 for item in value) or len(value) != len(set(value)):
            raise ValueError("bodies 必须是非负且不重复的整数列表")
        return value


class BodyIdsRule(StrictModel):
    mode: Literal["body_ids"]
    ids: list[int] = Field(min_length=1)

    @field_validator("ids")
    @classmethod
    def validate_ids(cls, value: list[int]) -> list[int]:
        if any(item < 0 for item in value):
            raise ValueError("body_ids 必须为非负整数")
        if len(value) != len(set(value)):
            raise ValueError("body_ids 不能重复")
        return value


class BodyNameRule(StrictModel):
    mode: Literal["body_name"]
    names: list[str] = Field(min_length=1)

    @field_validator("names")
    @classmethod
    def validate_names(cls, value: list[str]) -> list[str]:
        if any(not name for name in value) or len(value) != len(set(value)):
            raise ValueError("body_name.names 必须非空且不重复")
        return value


SelectionRule = Annotated[
    FaceIdsRule | BodyExtremeCentroidRule | BodyIdsRule | BodyNameRule,
    Field(discriminator="mode"),
]


class StructuralProperties(StrictModel):
    youngs_modulus_Pa: PositiveFinite
    poisson_ratio: float = Field(gt=-1, lt=0.5, allow_inf_nan=False)
    density_kg_m3: PositiveFinite
    thermal_conductivity_W_mK: PositiveFinite | None = None
    specific_heat_J_kgK: PositiveFinite | None = None
    yield_strength_Pa: PositiveFinite | None = None
    ultimate_strength_Pa: PositiveFinite | None = None

    @model_validator(mode="after")
    def validate_strengths(self) -> "StructuralProperties":
        if (
            self.yield_strength_Pa is not None
            and self.ultimate_strength_Pa is not None
            and self.ultimate_strength_Pa < self.yield_strength_Pa
        ):
            raise ValueError("ultimate_strength_Pa 不能小于 yield_strength_Pa")
        return self


class MaterialSpec(StrictModel):
    target: Selector
    grade: str | None = Field(default=None, min_length=1, max_length=80)
    properties: StructuralProperties | None = None

    @model_validator(mode="after")
    def require_grade_or_properties(self) -> "MaterialSpec":
        if self.grade is None and self.properties is None:
            raise ValueError("材料必须给 grade 或显式 properties 之一")
        return self


class ForceLoad(StrictModel):
    type: Literal["force"]
    target: Selector
    vector_N: Vec3

    @field_validator("vector_N")
    @classmethod
    def validate_vector(cls, value: Vec3) -> Vec3:
        return _require_nonzero(value, "force.vector_N")


class PressureLoad(StrictModel):
    type: Literal["pressure"]
    target: Selector
    value_Pa: float = Field(allow_inf_nan=False)


class MomentLoad(StrictModel):
    type: Literal["moment"]
    target: Selector
    vector_Nm: Vec3

    @field_validator("vector_Nm")
    @classmethod
    def validate_vector(cls, value: Vec3) -> Vec3:
        return _require_nonzero(value, "moment.vector_Nm")


LoadSpec = Annotated[ForceLoad | PressureLoad | MomentLoad, Field(discriminator="type")]


class GravitySpec(StrictModel):
    direction: Vec3
    acceleration_m_s2: PositiveFinite = 9.80665

    @field_validator("direction")
    @classmethod
    def validate_direction(cls, value: Vec3) -> Vec3:
        return _require_nonzero(value, "gravity.direction")


class FixedSupport(StrictModel):
    type: Literal["fixed"]
    target: Selector


class AcceptanceSpec(StrictModel):
    """User-provided engineering acceptance limits (never AI-inferred).

    ``acceptance_basis=provided`` when at least one limit is declared; otherwise
    runs stay ``missing`` and cannot reach formal adoption.
    """

    limits: dict[str, float | int] = Field(default_factory=dict)
    note: str | None = Field(default=None, max_length=500)

    @field_validator("limits")
    @classmethod
    def validate_limits(cls, value: dict[str, float | int]) -> dict[str, float | int]:
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("acceptance.limits 键必须为非空字符串")
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError(f"acceptance.limits.{key} 必须是数值")
            number = float(item)
            if not math.isfinite(number) or number <= 0.0:
                raise ValueError(f"acceptance.limits.{key} 必须是有限正数")
        return value


class ContactSpec(StrictModel):
    """Explicit multi-body contact policy (v1.0 B-01).

    ``bonded`` and ``user_review_required`` are accepted as explicit policies;
    ``frictionless`` / ``frictional`` are contract-level names rejected by the
    pipeline until implemented (never silently left to Mechanical defaults).
    """

    policy: Literal["bonded", "frictionless", "frictional", "user_review_required"]
    note: str | None = Field(default=None, max_length=500)


class BoltMaterialProperties(StrictModel):
    """Optional explicit linear-elastic properties for a bolt material preset."""

    youngs_modulus_Pa: PositiveFinite
    poisson_ratio: float = Field(gt=-1, lt=0.5, allow_inf_nan=False)
    density_kg_m3: PositiveFinite


class BoltSpec(StrictModel):
    """Bolt/connection input.

    ``connection='beam'`` selects the simplified equivalent beam connector
    (v0.8.0): one circular beam connects the reference and mobile parts at the
    bolt position; the two parts are not bonded at their mating faces.
    """

    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_\-]{0,31}$")
    position_mm: Vec3
    axis: Vec3 = (0.0, 0.0, 1.0)
    diameter_mm: PositiveFinite | None = None
    effective_diameter_mm: PositiveFinite | None = None
    grade: str | None = Field(default=None, min_length=1, max_length=40)
    # Default bolt material: 304 stainless steel.  Any other name is accepted:
    # with ``material_properties`` the tool imports it into Engineering Data,
    # without them it must name an existing model material (ASCII).
    material: str = Field(default="304不锈钢", min_length=1, max_length=64)
    material_properties: BoltMaterialProperties | None = None
    reference_body: Selector | None = None
    mobile_body: Selector | None = None
    reference_face_ids: list[int] | None = Field(default=None, min_length=1, max_length=1)
    mobile_face_ids: list[int] | None = Field(default=None, min_length=1, max_length=1)
    scoping: Literal["direct", "remote_deformable"] = "direct"
    preload_N: NonNegativeFinite | None = None
    # 统一流水线当前唯一支持的连接类型；显式写 bonded_equivalent/rigid_spider
    # 仍会被 classify_case 拒绝，但缺省值不再默默落到“必然被拒绝”的分支。
    connection: Literal["bonded_equivalent", "beam", "rigid_spider"] = "beam"
    allow_non_cylindrical_faces: bool = False

    def beam_missing_requirements(self) -> list[str]:
        """描述默认/显式 beam 连接仍缺少的必填字段（中文提示片段）。"""
        if self.connection != "beam":
            return []
        missing: list[str] = []
        if self.diameter_mm is None and self.effective_diameter_mm is None:
            missing.append("diameter_mm 或 effective_diameter_mm")
        if self.reference_body is None or self.mobile_body is None:
            missing.append("reference_body 与 mobile_body 选择器")
        return missing

    @field_validator("axis")
    @classmethod
    def validate_axis(cls, value: Vec3) -> Vec3:
        return _require_nonzero(value, "bolt.axis")

    @model_validator(mode="after")
    def validate_beam_requirements(self) -> "BoltSpec":
        face_override_fields = (
            self.reference_face_ids is not None or self.mobile_face_ids is not None
        )
        if face_override_fields and (
            self.reference_face_ids is None or self.mobile_face_ids is None
        ):
            raise ValueError(
                "reference_face_ids 与 mobile_face_ids 必须同时给出（手工指定孔面兜底）"
            )
        for label, ids in (
            ("reference_face_ids", self.reference_face_ids),
            ("mobile_face_ids", self.mobile_face_ids),
        ):
            if ids is not None and any(
                isinstance(item, bool) or not isinstance(item, int) or item <= 0
                for item in ids
            ):
                raise ValueError(f"{label} 必须是正整数列表")
        if self.connection == "beam":
            missing = self.beam_missing_requirements()
            beam_fields_supplied = (
                "connection" in self.model_fields_set
                or self.diameter_mm is not None
                or self.effective_diameter_mm is not None
                or self.reference_body is not None
                or self.mobile_body is not None
                or self.material_properties is not None
                or self.reference_face_ids is not None
                or self.mobile_face_ids is not None
                or self.preload_N is not None
                or self.scoping != "direct"
            )
            # 省略 connection 且未给任何梁相关字段的极简声明保留解析兼容性，
            # 由流水线 classify_case / 螺栓 resolver 给出完整的补字段提示。
            if missing and beam_fields_supplied:
                raise ValueError("connection=beam 时必须给 " + "、".join(missing))
        elif (
            self.reference_body is not None
            or self.mobile_body is not None
            or self.effective_diameter_mm is not None
            or self.material_properties is not None
            or self.reference_face_ids is not None
            or self.mobile_face_ids is not None
            or self.scoping != "direct"
        ):
            raise ValueError(
                "reference_body/mobile_body/effective_diameter_mm/material_properties/scoping "
                "只适用于 connection=beam"
            )
        if self.preload_N is not None and self.connection != "beam":
            raise ValueError("preload_N 只允许用于 connection=beam 的线性等效梁连接")
        return self


class HeatSource(StrictModel):
    target: Selector
    power_W: float = Field(allow_inf_nan=False)

    @field_validator("power_W")
    @classmethod
    def non_zero_power(cls, value: float) -> float:
        if value == 0:
            raise ValueError("heat source power_W 不能为 0")
        return value


class ThermalSpec(StrictModel):
    sources: list[HeatSource] = Field(min_length=1)
    ambient_C: float | None = Field(default=None, gt=-273.15, allow_inf_nan=False)
    convection_W_m2K: PositiveFinite | None = None
    convection_targets: list[Selector] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_cooling_inputs(self) -> "ThermalSpec":
        if self.convection_targets and self.convection_W_m2K is None:
            raise ValueError("给了 convection_targets 就必须给 convection_W_m2K")
        return self


class ThermalHistoryPoint(StrictModel):
    """A time-history point for a transient-thermal boundary value."""

    time_s: NonNegativeFinite
    value: float = Field(allow_inf_nan=False)


class TransientThermalSpec(StrictModel):
    """Linear transient-thermal controls (v1.3.1).

    Spatial heat boundaries live in the top-level ``thermal`` block; this
    block owns time stepping, initial temperature and optional time histories.
    ``initial_temperature_C`` is required for a standalone transient-thermal
    analysis and must be omitted for ``steady_thermal -> transient_thermal``
    (the steady temperature field supplies the initial temperature).
    """

    end_time_s: PositiveFinite
    time_step_s: PositiveFinite
    initial_temperature_C: float | None = Field(
        default=None, gt=-273.15, allow_inf_nan=False
    )
    source_history: list[ThermalHistoryPoint] | None = Field(default=None, min_length=2)
    sink_temperature_history: list[ThermalHistoryPoint] | None = Field(default=None, min_length=2)
    convection_ambient_history: list[ThermalHistoryPoint] | None = Field(default=None, min_length=2)
    convection_coefficient_history: list[ThermalHistoryPoint] | None = Field(default=None, min_length=2)

    @model_validator(mode="after")
    def validate_transient_thermal(self) -> "TransientThermalSpec":
        if self.time_step_s > self.end_time_s:
            raise ValueError("transient_thermal.time_step_s 不能大于 end_time_s")
        checks = (
            ("source_history", self.source_history, None),
            ("sink_temperature_history", self.sink_temperature_history, -273.15),
            ("convection_ambient_history", self.convection_ambient_history, -273.15),
            ("convection_coefficient_history", self.convection_coefficient_history, 0.0),
        )
        for label, history, lower in checks:
            if history is None:
                continue
            times = [point.time_s for point in history]
            if times[0] != 0:
                raise ValueError(f"transient_thermal.{label} 必须从 time_s=0 开始")
            _require_increasing(times, f"transient_thermal.{label}.time_s")
            if times[-1] > self.end_time_s:
                raise ValueError(
                    f"transient_thermal.{label} 末点 time_s 不能超过 end_time_s"
                )
            if lower is not None and any(point.value <= lower for point in history):
                raise ValueError(
                    f"transient_thermal.{label} 的 value 必须大于 {lower}"
                )
        if self.source_history is not None and any(
            point.value < 0 for point in self.source_history
        ):
            raise ValueError("transient_thermal.source_history 的 value 不能为负（热源功率需 >= 0）")
        if self.source_history is not None and all(
            point.value == 0 for point in self.source_history
        ):
            raise ValueError("transient_thermal.source_history 不能全为 0")
        return self


class PsdPoint(StrictModel):
    frequency_Hz: PositiveFinite
    psd_g2_Hz: NonNegativeFinite


class RandomVibrationSpec(StrictModel):
    direction: Axis
    reference: Literal["base"] = "base"
    damping_ratio: float | None = Field(default=None, gt=0, lt=1, allow_inf_nan=False)
    psd: list[PsdPoint] = Field(min_length=2)
    maximum_modes: int | None = Field(default=None, ge=1, le=500)
    target_frequency_hz: PositiveFinite | None = None
    coverage_factor: float = Field(default=1.5, gt=1.0, le=5.0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_psd_order(self) -> "RandomVibrationSpec":
        _require_increasing([p.frequency_Hz for p in self.psd], "random_vibration.psd.frequency_Hz")
        return self


class SrsPoint(StrictModel):
    frequency_Hz: PositiveFinite
    acceleration_g: NonNegativeFinite


class ShockSrsSpec(StrictModel):
    kind: Literal["srs"]
    direction: Axis
    damping_ratio: float | None = Field(default=None, gt=0, lt=1, allow_inf_nan=False)
    spectrum: list[SrsPoint] = Field(min_length=2)

    @model_validator(mode="after")
    def validate_order(self) -> "ShockSrsSpec":
        _require_increasing([p.frequency_Hz for p in self.spectrum], "shock.spectrum.frequency_Hz")
        return self


class TimeHistoryPoint(StrictModel):
    time_s: NonNegativeFinite
    acceleration_g: float = Field(allow_inf_nan=False)


class ShockTimeHistorySpec(StrictModel):
    kind: Literal["time_history"]
    direction: Axis
    samples: list[TimeHistoryPoint] = Field(min_length=3)

    @model_validator(mode="after")
    def validate_order(self) -> "ShockTimeHistorySpec":
        if self.samples[0].time_s != 0:
            raise ValueError("shock.samples 必须从 time_s=0 开始")
        _require_increasing([p.time_s for p in self.samples], "shock.samples.time_s")
        return self


class ShockPsdSpec(StrictModel):
    kind: Literal["psd"]
    direction: Axis
    damping_ratio: float | None = Field(default=None, gt=0, lt=1, allow_inf_nan=False)
    psd: list[PsdPoint] = Field(min_length=2)

    @model_validator(mode="after")
    def validate_order(self) -> "ShockPsdSpec":
        _require_increasing([p.frequency_Hz for p in self.psd], "shock.psd.frequency_Hz")
        return self


ShockSpec = Annotated[
    ShockSrsSpec | ShockTimeHistorySpec | ShockPsdSpec,
    Field(discriminator="kind"),
]


WorkflowKind = Literal[
    "static_structural",
    "steady_thermal",
    "transient_thermal",
    "modal",
    "random_vibration",
    "response_spectrum_srs",
    "harmonic_response",
    "transient_structural",
    "fatigue",
    "topology_optimization",
]

AnalysisChainId = Annotated[
    str, Field(min_length=2, max_length=64, pattern=r"^[a-z][a-z0-9_]{1,63}$")
]


class AnalysisChainSpec(StrictModel):
    """Structured chain selection for custom result chains or shared-model groups.

    - ``analysis_chain: static_modal`` (string) selects a catalog chain;
    - ``analysis_chain: {steps: [static_structural, modal]}`` asks the gate to
      classify a custom result-coupled kind sequence;
    - ``analysis_chain: {type: shared_model, analyses: [static_structural,
      steady_thermal]}`` selects a free shared-model analysis group.
    """

    id: AnalysisChainId | None = None
    type: Literal["result_coupled", "shared_model"] | None = None
    steps: list[WorkflowKind] | None = None
    analyses: list[WorkflowKind] | None = None

    @model_validator(mode="after")
    def validate_chain_selection(self) -> "AnalysisChainSpec":
        if self.id is not None:
            if any(item is not None for item in (self.type, self.steps, self.analyses)):
                raise ValueError("analysis_chain.id 不能与 type/steps/analyses 同时给")
            return self
        if self.type == "shared_model":
            if self.steps is not None:
                raise ValueError("shared_model 组不能给 steps")
            if not self.analyses:
                raise ValueError("shared_model 组必须给非空 analyses 列表")
            return self
        if self.steps is not None:
            if self.type not in (None, "result_coupled"):
                raise ValueError("steps 只用于 result_coupled 自定义链")
            if self.analyses is not None:
                raise ValueError("result_coupled 自定义链不能给 analyses")
            if not self.steps:
                raise ValueError("analysis_chain.steps 不能为空")
            return self
        raise ValueError("analysis_chain 对象必须给 id、type=shared_model+analyses 或 steps")


class WorkflowStep(StrictModel):
    """One declarative task block in a multi-stage analysis workflow.

    ``depends_on`` only names upstream blocks; the v0.6.0 planner accepts a
    single linear chain and expands each edge into an explicit solver link
    (for example: static prestress -> modal -> random vibration). Unknown
    combinations are rejected by the planner instead of silently ignored.
    """

    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_\-]{0,31}$")
    kind: WorkflowKind
    depends_on: list[str] = Field(default_factory=list)

    @field_validator("depends_on")
    @classmethod
    def validate_depends_on(cls, value: list[str]) -> list[str]:
        if len(value) != len(set(value)):
            raise ValueError("workflow.depends_on 不能重复")
        if any(len(item) == 0 for item in value):
            raise ValueError("workflow.depends_on 不能包含空字符串")
        return value


class HarmonicExcitation(StrictModel):
    """One harmonic excitation on a face selection (v1: force or pressure)."""

    type: Literal["force", "pressure"]
    target: Selector
    amplitude: PositiveFinite
    phase_deg: float = Field(default=0.0, allow_inf_nan=False)


class HarmonicFrequencyRange(StrictModel):
    start_Hz: PositiveFinite
    end_Hz: PositiveFinite
    points: int = Field(ge=2, le=1000)

    @model_validator(mode="after")
    def validate_range(self) -> "HarmonicFrequencyRange":
        if self.end_Hz < self.start_Hz:
            raise ValueError("harmonic_response.frequency_range.end_Hz 不能小于 start_Hz")
        return self


class HarmonicResponseSpec(StrictModel):
    """Harmonic response (v1: mode-superposition linked to a Modal analysis)."""

    method: Literal["msup"] = "msup"
    excitation: HarmonicExcitation
    frequency_range: HarmonicFrequencyRange
    damping_ratio: float = Field(gt=0, lt=1, allow_inf_nan=False)


class TransientHistoryPoint(StrictModel):
    time_s: NonNegativeFinite
    value: float = Field(allow_inf_nan=False)


class TransientExcitation(StrictModel):
    """One time-history force/pressure excitation for a transient analysis."""

    type: Literal["force", "pressure"]
    target: Selector
    history: list[TransientHistoryPoint] = Field(min_length=2)

    @model_validator(mode="after")
    def validate_history(self) -> "TransientExcitation":
        times = [point.time_s for point in self.history]
        if times[0] != 0:
            raise ValueError("transient.excitation.history 必须从 time_s=0 开始")
        _require_increasing(times, "transient.excitation.history.time_s")
        if self.type == "pressure" and any(point.value < 0 for point in self.history):
            raise ValueError("transient 压力时间历程的 value 不能为负")
        return self


class TransientStructuralSpec(StrictModel):
    """Linear elastic transient analysis (v1: MSUP linked to Modal only)."""

    # v252 probe: Transient Structural template exposes SolutionMethod read-only
    # (ModeSuperposition), so the only usable method is MSUP.  The Literal still
    # accepts "direct" so an explicit request reaches the resolver's detailed
    # UnsupportedTransientScope message instead of a generic schema error.
    method: Literal["direct", "msup"] = "msup"
    end_time_s: PositiveFinite
    time_step_s: PositiveFinite
    excitation: TransientExcitation
    damping_ratio: float | None = Field(default=None, gt=0, lt=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_transient(self) -> "TransientStructuralSpec":
        if self.time_step_s > self.end_time_s:
            raise ValueError("transient.time_step_s 不能大于 end_time_s")
        if self.method == "msup" and self.damping_ratio is None:
            raise ValueError("transient.method=msup 需要显式 damping_ratio")
        last_history_time = self.excitation.history[-1].time_s
        if last_history_time > self.end_time_s:
            raise ValueError(
                "transient.excitation.history 末点 time_s 不能超过 end_time_s；"
                f"收到末点 {last_history_time!r} > end_time_s {self.end_time_s!r}"
            )
        return self


class SnPoint(StrictModel):
    stress_amplitude_Pa: PositiveFinite
    cycles: PositiveFinite


class FatigueSpec(StrictModel):
    """Stress-life fatigue post-processing attached to an upstream stress solution."""

    method: Literal["stress_life"] = "stress_life"
    sn_curve: list[SnPoint] = Field(min_length=2)
    loading_type: Literal["fully_reversed", "zero_based", "ratio", "history"] = (
        "fully_reversed"
    )
    loading_ratio: float | None = Field(default=None, allow_inf_nan=False)
    stress_component: Literal[
        "signed_von_mises",
        "von_mises",
        "max_principal",
        "abs_max_principal",
        "max_shear",
    ] = "signed_von_mises"
    scale_factor: PositiveFinite = 1.0
    infinite_life_cycles: PositiveFinite | None = None
    exposure_duration_s: PositiveFinite | None = None
    frequency_selection: Literal["single", "multiple", "sine_sweep"] | None = None
    spectral_method: Literal["narrow_band", "steinberg", "wirsching"] | None = None

    @model_validator(mode="after")
    def validate_fatigue(self) -> "FatigueSpec":
        cycles = [point.cycles for point in self.sn_curve]
        _require_increasing(cycles, "fatigue.sn_curve.cycles")
        if self.loading_type == "ratio":
            if self.loading_ratio is None:
                raise ValueError("fatigue.loading_type=ratio 需要 loading_ratio")
            if not (-1.0 < self.loading_ratio < 1.0):
                raise ValueError("fatigue.loading_ratio 必须在 (-1, 1) 内")
        elif self.loading_ratio is not None:
            raise ValueError("fatigue.loading_ratio 只允许用于 loading_type=ratio")
        return self


class TopologyOptimizationSpec(StrictModel):
    """Density-based structural topology optimization (v1 scope)."""

    optimization_type: Literal["topology_density"] = "topology_density"
    design_region: Selector
    exclude_regions: list[Selector] = Field(default_factory=list)
    objective: Literal[
        "minimize_compliance", "minimize_mass", "minimize_volume"
    ] = "minimize_compliance"
    volume_fraction_percent: float | None = Field(
        default=None, gt=0, lt=100, allow_inf_nan=False
    )
    mass_fraction_percent: float | None = Field(
        default=None, gt=0, lt=100, allow_inf_nan=False
    )
    member_size_min_mm: PositiveFinite | None = None
    member_size_max_mm: PositiveFinite | None = None
    smoothing: bool = True
    export_stl: bool = True
    max_iterations: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_topology(self) -> "TopologyOptimizationSpec":
        if (self.volume_fraction_percent is None) == (self.mass_fraction_percent is None):
            raise ValueError(
                "topology_optimization 必须且只能给 volume_fraction_percent 或 "
                "mass_fraction_percent 之一"
            )
        if (
            self.member_size_min_mm is not None
            and self.member_size_max_mm is not None
            and self.member_size_max_mm < self.member_size_min_mm
        ):
            raise ValueError("member_size_max_mm 不能小于 member_size_min_mm")
        return self


class MeshRefinementSpec(StrictModel):
    """局部网格加密（与 mesh-structural 的 refinements 字段同义，v0.9.1）。"""

    target: Literal["body", "face"]
    size_mm: PositiveFinite
    behavior: Literal["soft", "hard"] = "soft"
    body_indices: list[int] | None = None
    face_ids: list[int] | None = None

    @model_validator(mode="after")
    def validate_target(self) -> "MeshRefinementSpec":
        if self.target == "body":
            if not self.body_indices or self.face_ids is not None:
                raise ValueError("refinements target=body 必须给非空 body_indices 且不能给 face_ids")
            if any(i < 0 for i in self.body_indices) or len(self.body_indices) != len(set(self.body_indices)):
                raise ValueError("body_indices 必须是非负且不重复的整数列表")
        else:
            if not self.face_ids or self.body_indices is not None:
                raise ValueError("refinements target=face 必须给非空 face_ids 且不能给 body_indices")
            if any(i <= 0 for i in self.face_ids) or len(self.face_ids) != len(set(self.face_ids)):
                raise ValueError("face_ids 必须为正且不重复的整数列表")
        return self


_MESH_QUALITY_GATE_KEYS = (
    "min_element_quality",
    "min_average_element_quality",
    "max_skewness",
    "max_aspect_ratio",
    "max_jacobian_ratio",
    "require_mesh_nonempty",
)


_METHOD_VALUES = (
    "program_controlled",
    "automatic",
    "sweep",
    "hex_dominant",
    "multi_zone",
    "tetra_patch_conforming",
    "tetra_patch_independent",
)


class MeshMethodSpec(StrictModel):
    """Per-body meshing method (explicit-only / convergence template)."""

    target: Literal["body"] = "body"
    body_indices: list[int]
    method: Literal[
        "automatic",
        "sweep",
        "hex_dominant",
        "multi_zone",
        "tetra_patch_conforming",
        "tetra_patch_independent",
    ]

    @model_validator(mode="after")
    def validate_body_indices(self) -> "MeshMethodSpec":
        if not self.body_indices:
            raise ValueError("methods.body_indices 必须是非空整数列表")
        if any(i < 0 for i in self.body_indices) or len(self.body_indices) != len(set(self.body_indices)):
            raise ValueError("methods.body_indices 必须是非负且不重复的整数列表")
        return self


class MeshSpec(StrictModel):
    """case 级网格决定（门 2，v0.9.1）。

    ``decision="ask"`` 待用户决策（plan 退出码 3、run-case 拒绝）；
    ``default`` 原生默认（2.0 mm，全局尺寸可由 --element-size-mm 覆盖）；
    ``explicit`` 使用给出的网格设置；``convergence`` 交由 ``mesh-convergence``
    做网格收敛研究（run-case 直接拒绝）。未声明本块等同 default。
    """

    decision: Literal["ask", "default", "explicit", "convergence"] = "ask"
    global_size_mm: PositiveFinite | None = None
    growth_rate: float | None = Field(default=None, ge=1.0, le=5.0, allow_inf_nan=False)
    capture_curvature: bool | None = None
    curvature_normal_angle_deg: float | None = Field(
        default=None, gt=0.0, lt=180.0, allow_inf_nan=False
    )
    element_order: Literal["linear", "quadratic", "program_controlled"] | None = None
    refinements: list[MeshRefinementSpec] = Field(default_factory=list)
    quality_gates: dict[str, float | bool] = Field(default_factory=dict)
    quality_policy: Literal["disabled"] | None = None
    quality_profile: Literal["structural", "thermal_solid"] | None = None
    method: Literal[
        "program_controlled",
        "automatic",
        "sweep",
        "hex_dominant",
        "multi_zone",
        "tetra_patch_conforming",
        "tetra_patch_independent",
    ] | None = None
    methods: list[MeshMethodSpec] = Field(default_factory=list)
    gate_mode: Literal["strict", "balanced"] | None = None
    use_adaptive_sizing: bool | None = None
    mesh_optimization: bool | None = None
    target_quality: float | None = Field(default=None, gt=0.0, le=1.0, allow_inf_nan=False)
    # D-11: opt-in only.  The retry loop is deliberately not enabled by default;
    # when true, run_case reports attempted=false honestly (not implemented yet).
    auto_retry: bool = False

    @field_validator("quality_gates")
    @classmethod
    def validate_quality_gate_keys(cls, value: dict[str, float | bool]) -> dict[str, float | bool]:
        unknown = sorted(set(value) - set(_MESH_QUALITY_GATE_KEYS))
        if unknown:
            raise ValueError(
                f"mesh.quality_gates 未知键: {unknown}；可用键: {list(_MESH_QUALITY_GATE_KEYS)}"
            )
        for key, item in value.items():
            if key == "require_mesh_nonempty":
                if not isinstance(item, bool):
                    raise ValueError("quality_gates.require_mesh_nonempty 必须是布尔值")
                continue
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise ValueError(f"quality_gates.{key} 必须是数值")
            number = float(item)
            if not math.isfinite(number):
                raise ValueError(f"quality_gates.{key} 必须是有限数，实际 {item!r}")
            if key in ("min_element_quality", "min_average_element_quality", "max_skewness"):
                if not 0.0 <= number <= 1.0:
                    raise ValueError(
                        f"quality_gates.{key} 必须在 [0, 1] 范围内，实际 {item!r}"
                    )
            elif number < 1.0:
                raise ValueError(
                    f"quality_gates.{key} 必须在 [1, +inf) 范围内且为有限数，实际 {item!r}"
                )
        return value

    @model_validator(mode="after")
    def validate_quality_policy(self) -> "MeshSpec":
        if self.quality_policy == "disabled" and self.quality_gates:
            raise ValueError("mesh.quality_policy=disabled 不能与 quality_gates 同时给出")
        if self.quality_policy == "disabled" and self.decision != "explicit":
            raise ValueError("mesh.quality_policy=disabled 仅适用于 decision=explicit")
        return self

    @model_validator(mode="after")
    def validate_curvature_capture(self) -> "MeshSpec":
        if self.curvature_normal_angle_deg is not None and self.capture_curvature is not True:
            raise ValueError(
                "mesh.curvature_normal_angle_deg 需要 capture_curvature: true"
                "（未启用曲率捕获时该角度会被忽略）"
            )
        return self

    @model_validator(mode="after")
    def validate_unique_method_bodies(self) -> "MeshSpec":
        seen: set[int] = set()
        for item in self.methods:
            for idx in item.body_indices:
                if idx in seen:
                    raise ValueError(f"mesh.methods 重复选择 body {idx}；拒绝重叠方法控制")
                seen.add(idx)
        return self

    @model_validator(mode="after")
    def validate_decision_shape(self) -> "MeshSpec":
        has_settings = (
            self.global_size_mm is not None
            or self.growth_rate is not None
            or self.capture_curvature is not None
            or self.curvature_normal_angle_deg is not None
            or self.element_order is not None
            or bool(self.refinements)
            or bool(self.quality_gates)
            or self.quality_policy is not None
            or self.quality_profile is not None
            or self.method is not None
            or bool(self.methods)
            or self.gate_mode is not None
            or self.use_adaptive_sizing is not None
            or self.mesh_optimization is not None
            or self.target_quality is not None
            or self.auto_retry
        )
        if self.decision == "explicit":
            return self
        if self.decision == "convergence":
            if self.auto_retry:
                raise ValueError(
                    "mesh.decision=convergence 不支持 auto_retry（尚未接入逐档自动重试）；"
                    "如确需重试请对单档 explicit case 显式声明"
                )
            # convergence 允许携带“同一网格族”的模板设置（growth_rate /
            # capture_curvature / curvature_normal_angle_deg / element_order /
            # refinements），由 mesh-convergence 逐档继承并缩放；尺寸由档位
            # 列表决定，质量门槛与 profile 不参与（避免中断收敛研究）。
            if (
                self.global_size_mm is not None
                or bool(self.quality_gates)
                or self.quality_policy is not None
                or self.quality_profile is not None
                or self.gate_mode is not None
                or self.use_adaptive_sizing is not None
                or self.mesh_optimization is not None
                or self.target_quality is not None
            ):
                raise ValueError(
                    "mesh.decision=convergence 不能给 global_size_mm/quality_gates/quality_policy/quality_profile/gate_mode/"
                    "use_adaptive_sizing/mesh_optimization/target_quality；"
                    "可给 growth_rate/capture_curvature/curvature_normal_angle_deg/element_order/refinements/method/methods 作为各档共用模板"
                )
            return self
        if has_settings:
            raise ValueError(
                "mesh.decision 为 ask/default 时不能同时给网格设置；"
                "需要显式设置请用 decision: explicit（或 convergence 的共用模板设置）"
            )
        return self


class CaseSpec(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    case_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
    title: str | None = Field(default=None, max_length=200)
    model: ModelSpec
    materials: list[MaterialSpec] = Field(min_length=1)
    loads: list[LoadSpec] = Field(default_factory=list)
    gravity: GravitySpec | None = None
    supports: list[FixedSupport] = Field(min_length=1)
    bolts: list[BoltSpec] = Field(default_factory=list)
    thermal: ThermalSpec | None = None
    transient_thermal: TransientThermalSpec | None = None
    random_vibration: RandomVibrationSpec | None = None
    shock: ShockSpec | None = None
    coupling: Literal["thermal_structural_one_way"] | None = None
    harmonic_response: HarmonicResponseSpec | None = None
    transient_structural: TransientStructuralSpec | None = None
    fatigue: FatigueSpec | None = None
    topology_optimization: TopologyOptimizationSpec | None = None
    mesh: MeshSpec | None = None
    contacts: ContactSpec | None = None
    acceptance: AcceptanceSpec | None = None
    workflow: list[WorkflowStep] | None = None
    analysis_chain: AnalysisChainId | AnalysisChainSpec | None = None
    requested_metrics: list[str] = Field(default_factory=list)
    selection_rules: dict[Selector, SelectionRule] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_unique_targets(self) -> "CaseSpec":
        bolt_ids = [b.id for b in self.bolts]
        if len(bolt_ids) != len(set(bolt_ids)):
            raise ValueError("bolts.id 不能重复")
        return self

    @model_validator(mode="after")
    def validate_analysis_chain_metadata(self) -> "CaseSpec":
        chain = self.analysis_chain
        if chain is None:
            return self
        if self.coupling is not None:
            raise ValueError(
                "analysis_chain 与 coupling 不能同时使用；"
                "热-结构链请选 analysis_chain=steady_thermal_static_structural"
            )
        if isinstance(chain, AnalysisChainSpec) and chain.type == "shared_model":
            if self.workflow is not None:
                raise ValueError("shared_model 共享模型组不能同时给 workflow")
        return self

    @model_validator(mode="after")
    def validate_workflow_graph(self) -> "CaseSpec":
        steps = self.workflow
        if steps is None:
            return self
        if len(steps) < 2:
            raise ValueError(
                "workflow 至少需要 2 个步骤；单步分析请直接使用顶层单族字段"
            )
        ids = [step.id for step in steps]
        if len(ids) != len(set(ids)):
            raise ValueError("workflow.id 不能重复")
        known = set(ids)
        for step in steps:
            if step.id in step.depends_on:
                raise ValueError(f"workflow 步骤 {step.id!r} 不能依赖自身")
            unknown = [dep for dep in step.depends_on if dep not in known]
            if unknown:
                raise ValueError(
                    f"workflow 步骤 {step.id!r} 依赖未知步骤 {unknown!r}"
                )
        remaining = {step.id: set(step.depends_on) for step in steps}
        while remaining:
            ready = [sid for sid, deps in remaining.items() if not deps]
            if not ready:
                raise ValueError("workflow 存在循环依赖")
            for sid in ready:
                del remaining[sid]
            for deps in remaining.values():
                deps.difference_update(ready)
        return self
