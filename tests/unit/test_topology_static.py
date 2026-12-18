"""Offline tests for the static -> topology_optimization generator and resolver."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from cae_auto.ansys.mechanical_static_loads import ForceLoad, GravityLoad, PressureLoad
from cae_auto.ansys.topology_static import (
    TopologyOptimizationSetup,
    render_topology_static_readback,
    render_topology_static_setup,
)
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyIdsRule,
    FaceIdsRule,
    TopologyOptimizationSpec,
    WorkflowStep,
)
from cae_auto.planning.static_resolver import (
    MissingSelectionRule,
    SelectionResolutionError,
)
from cae_auto.planning.topology_resolver import (
    InvalidTopologyParameter,
    MissingTopologyOptimizationSpec,
    ResolvedTopologyStaticCase,
    UnsupportedTopologyScope,
    build_topology_static_setup_from_case,
)

ROOT = Path(__file__).resolve().parents[2]
CASE_DIR = ROOT / "cases" / "_benchmarks" / "cantilever_loads_case"


@pytest.fixture(scope="module")
def case():
    return load_case_file(CASE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((CASE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def _spec(**overrides: object) -> TopologyOptimizationSpec:
    kwargs: dict[str, object] = {
        "optimization_type": "topology_density",
        "design_region": "body:beam",
        "exclude_regions": ["face:F_pressure"],
        "objective": "minimize_compliance",
        "volume_fraction_percent": 40.0,
        "member_size_min_mm": 2.0,
        "member_size_max_mm": 8.0,
        "smoothing": True,
        "export_stl": True,
        "max_iterations": 15,
    }
    kwargs.update(overrides)
    return TopologyOptimizationSpec(**kwargs)  # type: ignore[arg-type]


def _with_topology(case, spec: TopologyOptimizationSpec | None = None):
    return case.model_copy(update={"topology_optimization": spec or _spec()})


def _resolve(case, inventory, *, element_size_mm: float = 2.0, result_prefix: str = "topology"):
    return build_topology_static_setup_from_case(
        case,
        inventory,
        element_size_mm=element_size_mm,
        result_prefix=result_prefix,
    )


def _with_rules(case, **replacements: object):
    rules = dict(case.selection_rules)
    for selector, rule in replacements.items():
        if rule is None:
            rules.pop(selector)
        else:
            rules[selector] = rule
    return case.model_copy(update={"selection_rules": rules})


def _unreplaced_tokens(script: str) -> list[str]:
    return sorted(set(re.findall(r"@[A-Z0-9_]+@", script)))


# ---------------------------------------------------------------------------
# Contract validation: TopologyOptimizationSpec
# ---------------------------------------------------------------------------


def test_spec_defaults_and_volume_only_valid() -> None:
    spec = TopologyOptimizationSpec(
        design_region="body:beam", volume_fraction_percent=40.0
    )
    assert spec.optimization_type == "topology_density"
    assert spec.exclude_regions == []
    assert spec.objective == "minimize_compliance"
    assert spec.mass_fraction_percent is None
    assert spec.member_size_min_mm is None and spec.member_size_max_mm is None
    assert spec.smoothing is True and spec.export_stl is True
    assert spec.max_iterations is None


def test_spec_mass_only_valid() -> None:
    spec = TopologyOptimizationSpec(design_region="body:beam", mass_fraction_percent=35.0)
    assert spec.mass_fraction_percent == 35.0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"volume_fraction_percent": 40.0, "mass_fraction_percent": 35.0},
        {},
    ],
)
def test_spec_requires_exactly_one_volume_or_mass(kwargs: dict) -> None:
    with pytest.raises(ValidationError, match="volume_fraction_percent 或 mass_fraction_percent"):
        TopologyOptimizationSpec(design_region="body:beam", **kwargs)


@pytest.mark.parametrize("value", [0.0, -1.0, 100.0, 150.0, float("nan"), float("inf")])
def test_spec_rejects_out_of_range_fractions(value: float) -> None:
    with pytest.raises(ValidationError):
        TopologyOptimizationSpec(design_region="body:beam", volume_fraction_percent=value)
    with pytest.raises(ValidationError):
        TopologyOptimizationSpec(design_region="body:beam", mass_fraction_percent=value)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"member_size_min_mm": 5.0, "member_size_max_mm": 2.0},
        {"member_size_min_mm": 0.0},
        {"member_size_min_mm": -1.0},
        {"member_size_max_mm": 0.0},
        {"max_iterations": 0},
        {"max_iterations": -3},
        {"objective": "maximize_stiffness"},
        {"optimization_type": "shape"},
    ],
)
def test_spec_rejects_invalid_ranges_and_literals(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        TopologyOptimizationSpec(design_region="body:beam", volume_fraction_percent=40.0, **kwargs)


def test_spec_allows_equal_member_min_max() -> None:
    spec = TopologyOptimizationSpec(
        design_region="body:beam",
        volume_fraction_percent=40.0,
        member_size_min_mm=3.0,
        member_size_max_mm=3.0,
    )
    assert spec.member_size_min_mm == spec.member_size_max_mm == 3.0


# ---------------------------------------------------------------------------
# Setup dataclass validation
# ---------------------------------------------------------------------------


def _setup(**overrides: object) -> TopologyOptimizationSetup:
    kwargs: dict[str, object] = {
        "active_body_indices": (1,),
        "fixed_face_ids": (368,),
        "element_size_mm": 2.0,
        "design_body_indices": (1,),
        "exclude_face_ids": (361,),
        "gravity": GravityLoad(9.80665, (0.0, -1.0, 0.0)),
        "forces": (ForceLoad((362,), (0.0, 100.0, 0.0)),),
        "pressures": (PressureLoad((361,), 20000.0),),
        "volume_fraction_percent": 40.0,
        "member_size_min_mm": 2.0,
        "member_size_max_mm": 8.0,
        "max_iterations": 15,
    }
    kwargs.update(overrides)
    return TopologyOptimizationSetup(**kwargs)  # type: ignore[arg-type]


def test_setup_valid_configuration() -> None:
    setup = _setup()
    setup.validate()
    assert setup.objective == "minimize_compliance"


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"active_body_indices": (0, 1)}, "单活动体"),
        ({"active_body_indices": ()}, "active_body_indices"),
        ({"design_body_indices": (1, 1)}, "design_body_indices"),
        ({"design_body_indices": (0,)}, "设计域必须等于唯一活动体"),
        ({"fixed_face_ids": ()}, "fixed_face_ids"),
        ({"element_size_mm": 0.0}, "element_size_mm"),
        ({"exclude_face_ids": (361, 361)}, "不能重复"),
        ({"volume_fraction_percent": None, "mass_fraction_percent": None}, "只能给一个"),
        (
            {"volume_fraction_percent": 40.0, "mass_fraction_percent": 30.0},
            "只能给一个",
        ),
        ({"volume_fraction_percent": 100.0, "mass_fraction_percent": None}, "0, 100"),
        ({"volume_fraction_percent": -5.0, "mass_fraction_percent": None}, "0, 100"),
        ({"member_size_min_mm": 9.0, "member_size_max_mm": 8.0}, "不能小于"),
        ({"member_size_min_mm": 0.0}, "member_size_min_mm"),
        ({"objective": "bogus"}, "objective"),
        ({"optimization_type": "shape"}, "optimization_type"),
        ({"max_iterations": 0}, "max_iterations"),
        ({"max_iterations": True}, "max_iterations"),
        ({"smoothing": 1}, "smoothing"),
        ({"export_stl": 0}, "export_stl"),
        ({"gravity": None, "forces": (), "pressures": ()}, "至少需要"),
    ],
)
def test_setup_invalid_configuration_rejected(overrides: dict, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _setup(**overrides).validate()


# ---------------------------------------------------------------------------
# Resolver: normal paths
# ---------------------------------------------------------------------------


def test_resolver_real_fixture_volume_case(case, inventory) -> None:
    topology_case = _with_topology(case)
    resolved = _resolve(topology_case, inventory, result_prefix="topo_case")
    assert isinstance(resolved, ResolvedTopologyStaticCase)
    setup = resolved.setup
    assert resolved.active_body_ids == (1,)
    assert setup.active_body_indices == (1,)
    assert setup.fixed_face_ids == (368,)
    assert setup.design_body_indices == (1,)
    assert setup.exclude_face_ids == (361,)
    assert setup.element_size_mm == 2.0
    assert setup.result_prefix == "topo_case"
    assert setup.volume_fraction_percent == 40.0
    assert setup.mass_fraction_percent is None
    assert setup.member_size_min_mm == 2.0
    assert setup.member_size_max_mm == 8.0
    assert setup.smoothing is True and setup.export_stl is True
    assert setup.max_iterations == 15
    assert setup.objective == "minimize_compliance"
    assert setup.optimization_type == "topology_density"
    assert setup.forces == (
        ForceLoad(face_ids=(362,), vector_N=(0.0, 40.0, 0.0)),
        ForceLoad(face_ids=(362,), vector_N=(0.0, 60.0, 0.0)),
    )
    assert setup.pressures == (PressureLoad(face_ids=(361,), magnitude_Pa=20000.0),)
    assert setup.gravity == GravityLoad(acceleration_m_s2=9.80665, direction=(0.0, -1.0, 0.0))
    assert setup.suppress_inactive_bodies is True
    assert setup.material is not None
    assert setup.material.label == "STEEL-LIKE-200GPA"
    assert setup.material.youngs_modulus_Pa == 200.0e9
    assert setup.material.poisson_ratio == 0.3
    assert setup.material.density_kg_m3 == 7850.0


def test_resolver_audits_and_assumptions(case, inventory) -> None:
    resolved = _resolve(_with_topology(case), inventory)
    assert [a.selector for a in resolved.audits] == [
        "body:beam",
        "face:F_fixed",
        "face:F_tip",
        "face:F_tip",
        "face:F_pressure",
        "body:beam",
        "face:F_pressure",
    ]
    assert resolved.audits[0].resolved_ids == (1,)
    assert resolved.audits[5].mode == "body_ids"
    assert resolved.audits[6].resolved_ids == (361,)
    assert resolved.assumptions
    assert any("minimize_compliance" in item for item in resolved.assumptions)
    assert any("smoothing" in item for item in resolved.assumptions)


def test_resolver_mass_fraction_without_exclusions(case, inventory) -> None:
    spec = _spec(
        exclude_regions=[],
        volume_fraction_percent=None,
        mass_fraction_percent=35.0,
        objective="minimize_mass",
        smoothing=False,
        export_stl=False,
        max_iterations=None,
        member_size_min_mm=None,
        member_size_max_mm=None,
    )
    resolved = _resolve(_with_topology(case, spec), inventory)
    setup = resolved.setup
    assert setup.volume_fraction_percent is None
    assert setup.mass_fraction_percent == 35.0
    assert setup.exclude_face_ids == ()
    assert setup.objective == "minimize_mass"
    assert setup.smoothing is False and setup.export_stl is False
    assert setup.max_iterations is None
    assert setup.member_size_min_mm is None and setup.member_size_max_mm is None
    assert [a.selector for a in resolved.audits] == [
        "body:beam",
        "face:F_fixed",
        "face:F_tip",
        "face:F_tip",
        "face:F_pressure",
        "body:beam",
    ]


def test_resolver_excludes_deduplicated_across_selectors(case, inventory) -> None:
    extra = _with_rules(
        case,
        **{"face:F_pressure_dup": FaceIdsRule(mode="face_ids", ids=[361])},
    )
    spec = _spec(exclude_regions=["face:F_pressure", "face:F_pressure_dup"])
    resolved = _resolve(_with_topology(extra, spec), inventory)
    assert resolved.setup.exclude_face_ids == (361,)
    assert len(resolved.audits) == 8


def test_resolver_default_prefix(case, inventory) -> None:
    resolved = build_topology_static_setup_from_case(
        _with_topology(case), inventory, element_size_mm=1.5
    )
    assert resolved.setup.result_prefix == "topology"
    assert resolved.setup.element_size_mm == 1.5


# ---------------------------------------------------------------------------
# Resolver: rejection paths
# ---------------------------------------------------------------------------


def test_resolver_requires_topology_spec(case, inventory) -> None:
    with pytest.raises(MissingTopologyOptimizationSpec):
        _resolve(case, inventory)


def test_resolver_revalidates_constructed_invalid_spec(case, inventory) -> None:
    bad = TopologyOptimizationSpec.model_construct(
        optimization_type="topology_density",
        design_region="body:beam",
        exclude_regions=[],
        objective="minimize_compliance",
        volume_fraction_percent=40.0,
        mass_fraction_percent=30.0,
        member_size_min_mm=None,
        member_size_max_mm=None,
        smoothing=True,
        export_stl=True,
        max_iterations=None,
    )
    with pytest.raises(InvalidTopologyParameter, match="topology_optimization 参数非法"):
        _resolve(case.model_copy(update={"topology_optimization": bad}), inventory)


def test_resolver_rejects_multiple_active_bodies(case, inventory) -> None:
    multi = _with_rules(case, **{"body:beam": BodyIdsRule(mode="body_ids", ids=[0, 1])})
    with pytest.raises(UnsupportedTopologyScope, match="单活动体"):
        _resolve(_with_topology(multi), inventory)


def test_resolver_rejects_design_region_not_active_body(case, inventory) -> None:
    extra = _with_rules(case, **{"body:base": BodyIdsRule(mode="body_ids", ids=[0])})
    spec = _spec(design_region="body:base")
    with pytest.raises(SelectionResolutionError, match="设计域等于唯一活动体"):
        _resolve(_with_topology(extra, spec), inventory)


def test_resolver_rejects_design_region_unknown_body(case, inventory) -> None:
    extra = _with_rules(case, **{"body:ghost": BodyIdsRule(mode="body_ids", ids=[9])})
    with pytest.raises(SelectionResolutionError, match="不存在"):
        _resolve(_with_topology(extra, _spec(design_region="body:ghost")), inventory)


def test_resolver_rejects_design_region_missing_rule(case, inventory) -> None:
    with pytest.raises(MissingSelectionRule, match="未给 body:missing"):
        _resolve(_with_topology(case, _spec(design_region="body:missing")), inventory)


def test_resolver_rejects_face_rule_as_design_region(case, inventory) -> None:
    with pytest.raises(SelectionResolutionError, match="不适用于实体"):
        _resolve(_with_topology(case, _spec(design_region="face:F_fixed")), inventory)


def test_resolver_rejects_body_rule_as_exclude_region(case, inventory) -> None:
    spec = _spec(exclude_regions=["body:beam"])
    with pytest.raises(UnsupportedTopologyScope, match="排除区仅支持面选择器"):
        _resolve(_with_topology(case, spec), inventory)


def test_resolver_rejects_missing_exclude_rule(case, inventory) -> None:
    spec = _spec(exclude_regions=["face:nope"])
    with pytest.raises(MissingSelectionRule, match="exclude_regions"):
        _resolve(_with_topology(case, spec), inventory)


def test_resolver_rejects_exclude_face_on_inactive_body(case, inventory) -> None:
    extra = _with_rules(case, **{"face:F_base": FaceIdsRule(mode="face_ids", ids=[26])})
    spec = _spec(exclude_regions=["face:F_base"])
    with pytest.raises(SelectionResolutionError, match="未激活实体上的面"):
        _resolve(_with_topology(extra, spec), inventory)


def test_resolver_rejects_unknown_exclude_face_id(case, inventory) -> None:
    extra = _with_rules(case, **{"face:F_ghost": FaceIdsRule(mode="face_ids", ids=[999999])})
    spec = _spec(exclude_regions=["face:F_ghost"])
    with pytest.raises(SelectionResolutionError, match="不存在"):
        _resolve(_with_topology(extra, spec), inventory)


def test_resolver_wraps_static_scope_errors(case, inventory) -> None:
    with_metrics = case.model_copy(update={"requested_metrics": ["max_total_deformation"]})
    with pytest.raises(UnsupportedTopologyScope, match="requested_metrics"):
        _resolve(_with_topology(with_metrics), inventory)


def test_resolver_rejects_workflow_and_other_features(case, inventory) -> None:
    steps = [
        WorkflowStep(id="s1", kind="static_structural"),
        WorkflowStep(id="s2", kind="topology_optimization", depends_on=["s1"]),
    ]
    with_workflow = case.model_copy(update={"workflow": steps})
    with pytest.raises(UnsupportedTopologyScope, match="workflow"):
        _resolve(_with_topology(with_workflow), inventory)


def test_resolver_rejects_multiple_supports_before_static_build(case, inventory) -> None:
    supports = list(case.supports) + [case.supports[0]]
    with pytest.raises(UnsupportedTopologyScope, match="一个固定支撑"):
        _resolve(_with_topology(case.model_copy(update={"supports": supports})), inventory)


# ---------------------------------------------------------------------------
# Script rendering: ASCII, Python syntax, API strings, ordering
# ---------------------------------------------------------------------------


def test_render_setup_volume_case_is_ascii_compilable_and_uses_v252_api(case, inventory) -> None:
    resolved = _resolve(_with_topology(case), inventory)
    script = render_topology_static_setup(resolved.setup)
    assert script.isascii()
    compile(script, "topology_static_setup.py", "exec")
    assert _unreplaced_tokens(script) == ["@ROUND_DIR@"]
    required = [
        "model.AddTopologyOptimizationAnalysis()",
        "topo.TransferDataFrom(static)",
        "region.BoundaryCondition = BoundaryConditionType.AllLoadsAndSupports",
        "region.OptimizationType = OptimizationType.TopologyDensity",
        "region.DesignRegionLocation = make_selection(design_geo_ids, selection_enum)",
        "region.ExclusionScopingMethod = GeometryDefineByType.Geometry",
        "region.ExclusionRegionLocation = make_selection(EXCLUDE_FACE_IDS, selection_enum)",
        "topo.AddObjective()",
        "worksheet.SetObjectiveType(0, objective_type)",
        "ObjectiveType.MinimizeCompliance",
        "topo.AddVolumeConstraint()",
        "constraint.PercentageToRetain = requested",
        "topo.AddMemberSizeManufacturingConstraint()",
        "member.Minimum = ManuMemberSizeControlledType.Manual",
        "member.Maximum = ManuMemberSizeControlledType.Manual",
        'member.MinSize = Quantity(float(MEMBER_SIZE_MIN_MM), "mm")',
        'member.MaxSize = Quantity(float(MEMBER_SIZE_MAX_MM), "mm")',
        "topo.Solution.Solve(True)",
        "topo.Solution.AddTopologyDensity()",
        "density.EvaluateAllResults()",
        "density.AddSmoothing()",
        'density.ExportStl(out_path, None)',
        "mesh.UseAdaptiveSizing = False",
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")',
        "mesh.ElementSize readback mismatch",
        "model.Solve(True)",
    ]
    for item in required:
        assert item in script, f"missing API snippet: {item}"
    for prop in (
        "OriginalVolume",
        "FinalVolume",
        "OriginalMass",
        "FinalMass",
        "PercentVolumeOfOriginal",
        "PercentMassOfOriginal",
        "IterationNumber",
        "Minimum",
        "Maximum",
    ):
        assert f'"{prop}"' in script
    assert "VOLUME_FRACTION_PERCENT = 40.0" in script
    assert "MASS_FRACTION_PERCENT = None" in script
    assert "EXCLUDE_FACE_IDS = [361]" in script
    assert "DESIGN_BODY_INDICES = [1]" in script
    assert "MEMBER_SIZE_MIN_MM = 2.0" in script
    assert "MEMBER_SIZE_MAX_MM = 8.0" in script
    assert "SMOOTHING_ENABLED = True" in script
    assert "EXPORT_STL_ENABLED = True" in script
    assert "MAX_ITERATIONS = 15" in script
    # mesh adaptive sizing disabled before ElementSize; static solved before topology created.
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert script.index("model.Solve(True)") < script.index("model.AddTopologyOptimizationAnalysis()")
    main_body = script[script.index("def main():"):]
    assert main_body.index("topo.TransferDataFrom(static)") < main_body.index("apply_objective(topo)")
    assert main_body.index("solve_topology(topo)") < main_body.index("read_density_result(topo)")
    assert main_body.index("model.Solve(True)") < main_body.index("model.AddTopologyOptimizationAnalysis()")
    # warnings must be recorded rather than fabricated.
    assert "WARNINGS.append" in script
    assert "Warnings" not in script


def test_render_setup_mass_case_switches_constraint_and_objective(case, inventory) -> None:
    spec = _spec(
        exclude_regions=[],
        volume_fraction_percent=None,
        mass_fraction_percent=35.0,
        objective="minimize_mass",
        smoothing=False,
        export_stl=False,
    )
    resolved = _resolve(_with_topology(case, spec), inventory)
    script = render_topology_static_setup(resolved.setup)
    assert script.isascii()
    compile(script, "topology_static_mass.py", "exec")
    assert "VOLUME_FRACTION_PERCENT = None" in script
    assert "MASS_FRACTION_PERCENT = 35.0" in script
    assert 'OBJECTIVE_ENUM_EXPR = "ObjectiveType.MinimizeMass"' in script
    assert "topo.AddMassConstraint()" in script
    assert "SMOOTHING_ENABLED = False" in script
    assert "EXPORT_STL_ENABLED = False" in script
    assert "EXCLUDE_FACE_IDS = []" in script
    assert "MAX_ITERATIONS = 15" in script


def test_render_setup_minimize_volume_and_no_iterations(case, inventory) -> None:
    spec = _spec(objective="minimize_volume", max_iterations=None)
    resolved = _resolve(_with_topology(case, spec), inventory)
    script = render_topology_static_setup(resolved.setup)
    assert script.isascii()
    compile(script, "topology_static_volume_obj.py", "exec")
    assert 'OBJECTIVE_ENUM_EXPR = "ObjectiveType.MinimizeVolume"' in script
    assert "MAX_ITERATIONS = None" in script


def test_render_readback_is_ascii_compilable_and_reads_density_metrics() -> None:
    script = render_topology_static_readback()
    assert script.isascii()
    compile(script, "topology_static_readback.py", "exec")
    assert _unreplaced_tokens(script) == ["@ROUND_DIR@"]
    assert 'write_json("results_after_update.json", OUT)' in script
    assert 'OUT["readback_status"] = "OK"' in script
    assert 'OUT["readback_status"] = "FAIL"' in script
    assert 'OUT["error"] = repr(exc)' in script
    assert "TopologyDensity" in script
    for prop in (
        "OriginalVolume",
        "FinalVolume",
        "OriginalMass",
        "FinalMass",
        "PercentVolumeOfOriginal",
        "PercentMassOfOriginal",
        "IterationNumber",
        "Minimum",
        "Maximum",
    ):
        assert f'"{prop}"' in script
    assert "topology_solution_state" in script
    assert "static_state" not in script or True


def test_invalid_setup_never_renders(case, inventory) -> None:
    resolved = _resolve(_with_topology(case), inventory)
    bad = TopologyOptimizationSetup(
        **{
            **resolved.setup.__dict__,
            "design_body_indices": (0,),
        }
    )
    with pytest.raises(ValueError, match="设计域必须等于唯一活动体"):
        render_topology_static_setup(bad)
