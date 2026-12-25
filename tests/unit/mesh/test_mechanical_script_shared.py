"""Regression tests for the shared IronPython mechanical script library.

P1-5: setup/study templates and ``mesh_script._quality_lines`` must share one
source for helpers, control creation, metric readback and custom warning
thresholds.  These tests exercise the shared code directly, verify both
templates embed the identical generated library, and check that the
``mesh_script`` block uses the same definitions (no inline copies left).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cae_auto.ansys.mesh_script import MESH_CONTROLS_MARKER, MeshOptions, render_mesh_block
from cae_auto.meshing.backends import mechanical_mesh
from cae_auto.meshing.backends.mechanical_mesh import (
    BodyMethodPlan,
    MechanicalMeshPlan,
    RefinementPlan,
    render_mechanical_mesh_setup,
    render_mechanical_mesh_study_setup,
)
from cae_auto.meshing.backends.mechanical_script_shared import (
    METHOD_ENUMS,
    SHARED_LIBRARY_PLACEHOLDER,
    render_ironpython_library,
    render_mesh_script_quality_helpers,
)


def _discover_ironpython_ipy() -> Path:
    candidates: list[Path] = []
    root_value = os.environ.get("AWP_ROOT252")
    if root_value:
        root = Path(root_value)
        candidates.extend(
            (
                root / "commonfiles" / "IronPython" / "ipy.exe",
                root.parent / "commonfiles" / "IronPython" / "ipy.exe",
            )
        )
    which = shutil.which("ipy.exe")
    if which:
        candidates.append(Path(which))
    candidates.append(Path(r"G:\Program Files\ANSYS Inc\v252\commonfiles\IronPython\ipy.exe"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[-1]


IRONPYTHON_IPY = _discover_ironpython_ipy()


def _plan(**overrides: Any) -> MechanicalMeshPlan:
    base: dict[str, Any] = {
        "domain": "structural",
        "template": "Static Structural",
        "global_size_mm": 2.0,
        "growth_rate": 1.3,
        "element_order": "quadratic",
        "capture_curvature": True,
        "curvature_normal_angle_deg": 30.0,
        "refinements": (
            RefinementPlan(kind="body", size_mm=0.5, behavior="soft", body_indices=(0,)),
            RefinementPlan(kind="face", size_mm=0.4, behavior="hard", face_ids=(10, 11)),
        ),
    }
    base.update(overrides)
    return MechanicalMeshPlan(**base)


def _extract_function(source: str, name: str) -> str:
    lines = source.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("def %s(" % name):
            block = [line]
            for following in lines[index + 1 :]:
                if following and not following[0].isspace():
                    break
                block.append(following)
            return "\n".join(block).rstrip()
    raise AssertionError("function %s not found in source" % name)


def _normalized_function(source: str, local_name: str, shared_name: str) -> str:
    body = _extract_function(source, local_name)
    aliases = {
        "_mesh_text": "clean",
        "_mesh_limit_number": "limit_number",
        "_mesh_safe_text": "safe_attr",
        local_name: shared_name,
    }
    for old, new in aliases.items():
        if old != new:
            body = body.replace(old, new)
    return body


def _shared_namespace() -> dict[str, Any]:
    namespace: dict[str, Any] = {"unicode": str}
    exec(compile(render_ironpython_library(), "<shared_lib>", "exec"), namespace)
    return namespace


# ---------------------------------------------------------------------------
# Shared library structure / helper behavior
# ---------------------------------------------------------------------------


def test_shared_library_is_ascii_python_syntax_and_defines_each_helper_once() -> None:
    library = render_ironpython_library()
    assert library.isascii()
    assert "@" not in library
    assert "print(" not in library
    compile(library, "<shared_lib>", "exec")
    for name in (
        "clean",
        "limit_number",
        "write_text",
        "safe_attr",
        "method_enum_names",
        "read_methods",
        "read_sizing_readback",
        "read_global_readback",
        "build_method_specs",
        "create_method_controls",
        "create_sizing_controls",
        "build_control_records",
        "read_controls",
        "read_quality_metrics",
        "read_ansys_quality_stats",
        "read_custom_exceedance",
    ):
        assert library.count("def %s(" % name) == 1, name
    # Core readback/threshold logic exists once in the library.
    assert library.count("GetVolumeMeshQualityCountFailed") == 1
    assert library.count("SetVolumeMeshQualityWarningLimit") == 2
    assert "readback_before_mesh" in library
    assert "GetVolumeMeshQualityWarningCountFailed" in library
    assert "GetVolumeMeshQualityErrorLimitIsDefault" in library
    assert "GetVolumeMeshQualityWarningLimitIsDefault" in library


def test_shared_helpers_match_expected_behavior() -> None:
    ns = _shared_namespace()
    clean = ns["clean"]
    limit_number = ns["limit_number"]
    safe_attr = ns["safe_attr"]
    method_enum_names = ns["method_enum_names"]

    assert clean("  a\x00b  ") == "ab"
    assert clean(None) == "None"
    assert limit_number("1.5 [mm]") == 1.5
    assert limit_number(2) == 2.0
    assert limit_number("  ") is None
    assert limit_number(None) is None
    assert safe_attr(SimpleNamespace(Name=" x\x00 "), "Name") == "x"
    assert safe_attr(SimpleNamespace(), "Name").startswith("ERR ")

    for name, (enum_member, algorithm_member) in METHOD_ENUMS.items():
        if name == "program_controlled":
            assert method_enum_names(name) == (None, None)
        else:
            assert method_enum_names(name) == (enum_member, algorithm_member)
    assert method_enum_names("bogus") == (None, None)


def test_shared_control_creation_and_record_building() -> None:
    ns = _shared_namespace()

    class FakeQuantity:
        def __init__(self, value: float, unit: str) -> None:
            self.value = float(value)
            self.unit = unit

        def __str__(self) -> str:
            return "%s [%s]" % (self.value, self.unit)

    class FakeSelection:
        def __init__(self) -> None:
            self.Ids: list[int] = []

    class FakeSelectionManager:
        def CreateSelectionInfo(self, enum_value: str) -> FakeSelection:
            assert enum_value == "GeometryEntities"
            return FakeSelection()

    class FakeGeoBody:
        def __init__(self, id_value: int) -> None:
            self.Id = id_value

    class FakeBody:
        def __init__(self, id_value: int, name: str) -> None:
            self._id = id_value
            self.Name = name

        def GetGeoBody(self) -> FakeGeoBody:
            return FakeGeoBody(self._id)

    class FakeSizing:
        def __init__(self) -> None:
            self.Location: FakeSelection | None = None
            self.ElementSize: FakeQuantity | None = None
            self.Behavior = None
            self.Name = "Body Sizing"
            self.Type = "ElementSize"
            self.Suppressed = "False"

    class FakeMethod:
        def __init__(self) -> None:
            self.Name = "Automatic Method"
            self.Method = None
            self.Algorithm = None
            self.Suppressed = "False"
            self.Active = "True"
            self.Location: FakeSelection | None = None

    class FakeMesh:
        def __init__(self) -> None:
            self.sizings: list[FakeSizing] = []
            self.methods: list[FakeMethod] = []

        def AddSizing(self) -> FakeSizing:
            obj = FakeSizing()
            self.sizings.append(obj)
            return obj

        def AddAutomaticMethod(self) -> FakeMethod:
            obj = FakeMethod()
            self.methods.append(obj)
            return obj

    class FakeMethodType:
        Sweep = "Sweep"
        MultiZone = "MultiZone"
        AllTriAllTet = "AllTriAllTet"

    class FakeAlgorithm:
        PatchConforming = "PatchConforming"
        PatchIndependent = "PatchIndependent"

    ns.update(
        {
            "ExtAPI": SimpleNamespace(SelectionManager=FakeSelectionManager()),
            "Quantity": FakeQuantity,
            "SelectionTypeEnum": SimpleNamespace(GeometryEntities="GeometryEntities"),
            "SizingBehavior": SimpleNamespace(Soft="Soft", Hard="Hard"),
            "MethodType": FakeMethodType,
            "MeshMethodAlgorithm": FakeAlgorithm,
        }
    )
    bodies = [FakeBody(100, "Body0"), FakeBody(101, "Body1")]
    mesh = FakeMesh()

    method_specs = ns["build_method_specs"](
        bodies,
        "sweep",
        [{"method": "multi_zone", "body_indices": [1]}],
    )
    assert method_specs[0]["scope"] == "all"
    assert method_specs[0]["selected_entity_ids"] == [100, 101]
    assert method_specs[1]["scope"] == "body"
    assert method_specs[1]["selected_entity_ids"] == [101]
    with pytest.raises(RuntimeError, match="method body index out of range"):
        ns["build_method_specs"](bodies, "program_controlled", [{"method": "multi_zone", "body_indices": [9]}])

    methods = ns["create_method_controls"](mesh, method_specs)
    assert len(methods) == 2
    assert methods[1].Location.Ids == [101]
    assert methods[0].Method == "Sweep"
    assert methods[1].Method == "MultiZone"

    refinements = [
        {"kind": "body", "size_mm": 0.5, "behavior": "soft", "body_indices": [0, 1], "face_ids": []},
        {"kind": "face", "size_mm": 0.4, "behavior": "hard", "body_indices": [], "face_ids": [10, 11]},
    ]
    control_objects, selected_ids, selected_body_names = ns["create_sizing_controls"](
        mesh, bodies, refinements
    )
    assert len(control_objects) == 2
    assert selected_ids == [[100, 101], [10, 11]]
    assert selected_body_names == [["Body0", "Body1"], []]
    assert control_objects[0].ElementSize.unit == "mm"
    assert control_objects[1].Behavior == "Hard"
    with pytest.raises(RuntimeError, match="body index out of range"):
        ns["create_sizing_controls"](
            mesh,
            bodies,
            [{"kind": "body", "size_mm": 0.5, "behavior": "soft", "body_indices": [9], "face_ids": []}],
        )

    before = [ns["read_sizing_readback"](obj) for obj in control_objects]
    records = ns["build_control_records"](
        refinements, selected_ids, selected_body_names, control_objects, before
    )
    assert records[0]["kind"] == "body"
    assert records[0]["intended_size_mm"] == 0.5
    assert records[0]["selected_entity_ids"] == [100, 101]
    assert records[0]["body_names"] == ["Body0", "Body1"]
    assert records[0]["readback_before_mesh"] == before[0]
    assert records[0]["readback"]["location_ids"] == [100, 101]
    assert "readback_before_mesh" not in ns["build_control_records"](
        refinements, selected_ids, selected_body_names, control_objects
    )[0]


def test_shared_metric_ansys_and_threshold_readback_behavior() -> None:
    ns = _shared_namespace()
    clean = ns["clean"]
    limit_number = ns["limit_number"]
    metric_type = SimpleNamespace(
        ElementQuality="ElementQuality",
        Skewness="Skewness",
        AspectRatio="AspectRatio",
        JacobianRatio="JacobianRatio",
    )
    setattr(metric_type, "None", "NONE")
    ns["MeshMetricType"] = metric_type

    class FakeMesh:
        def __init__(self) -> None:
            self.MeshMetric = None
            self.Minimum = "0.5"
            self.Maximum = "1.0"
            self.Average = "0.8"
            self.StandardDeviation = "0.1"
            self.computed = 0
            self.fail_compute = False
            self.limits = {"AspectRatio": 5.0}
            self.set_calls: list[tuple[str, float]] = []
            self.no_op_set = False

        def ComputeMeshQualityMetrics(self) -> None:
            self.computed += 1
            if self.fail_compute:
                raise RuntimeError("compute boom")

        def GetVolumeMeshQualityCountFailed(self, enum_value: str) -> str:
            return "0"

        def GetVolumeMeshQualityPercentageFailed(self, enum_value: str) -> str:
            return "0.0"

        def GetVolumeMeshQualityWarningCountFailed(self, enum_value: str) -> str:
            return "7"

        def GetVolumeMeshQualityWarningPercentageFailed(self, enum_value: str) -> str:
            return "2.5"

        def GetVolumeMeshQualityErrorLimit(self, enum_value: str) -> str:
            return "0.1"

        def GetVolumeMeshQualityWarningLimit(self, enum_value: str) -> str:
            return str(self.limits.get(enum_value, 0.0))

        def SetVolumeMeshQualityWarningLimit(self, enum_value: str, value: float) -> None:
            self.set_calls.append((enum_value, float(value)))
            if not self.no_op_set:
                self.limits[enum_value] = float(value)

        def GetVolumeMeshQualityErrorLimitIsDefault(self, enum_value: str) -> str:
            return "True"

        def GetVolumeMeshQualityWarningLimitIsDefault(self, enum_value: str) -> str:
            return "True"

    mesh = FakeMesh()
    metrics, warning = ns["read_quality_metrics"](mesh, ["ElementQuality"], clean)
    assert mesh.computed == 1
    assert warning is None
    assert metrics == {
        "ElementQuality": {
            "metric": "ElementQuality",
            "minimum": "0.5",
            "maximum": "1.0",
            "average": "0.8",
            "standard_deviation": "0.1",
        }
    }
    assert mesh.MeshMetric == "NONE"

    failing = FakeMesh()
    failing.fail_compute = True
    metrics2, warning2 = ns["read_quality_metrics"](failing, ["ElementQuality"], clean)
    assert warning2 is not None and "compute boom" in warning2
    assert "ElementQuality" in metrics2
    assert failing.MeshMetric == "NONE"

    stats = ns["read_ansys_quality_stats"](mesh, ["ElementQuality", "AspectRatio"], clean)
    assert stats["ElementQuality"]["count_failed"] == "0"
    assert stats["ElementQuality"]["warning_count"] == "7"
    assert stats["ElementQuality"]["error_limit_is_default"] == "True"
    assert stats["AspectRatio"]["warning_limit"] == "5.0"

    captured = ns["read_custom_exceedance"](mesh, [("AspectRatio", 3.0)], clean, limit_number)
    record = captured["AspectRatio"]
    assert record["threshold"] == 3.0
    assert record["applied_limit"] == "3.0"
    assert record["warning_count"] == "7"
    assert record["warning_percentage"] == "2.5"
    assert "error" not in record and "restore_error" not in record
    assert mesh.limits["AspectRatio"] == 5.0
    assert mesh.set_calls[-1] == ("AspectRatio", 5.0)

    failing_mesh = FakeMesh()
    failing_mesh.no_op_set = True
    failed = ns["read_custom_exceedance"](
        failing_mesh, [("AspectRatio", 3.0)], clean, limit_number
    )["AspectRatio"]
    assert "mesh quality warning limit not applied" in failed["error"]
    assert "restore_error" not in failed
    assert failing_mesh.limits["AspectRatio"] == 5.0
    assert failing_mesh.set_calls == [("AspectRatio", 3.0), ("AspectRatio", 5.0)]


# ---------------------------------------------------------------------------
# Template embedding / marker preservation
# ---------------------------------------------------------------------------


def test_setup_and_study_templates_embed_identical_shared_library() -> None:
    library = render_ironpython_library()
    setup = render_mechanical_mesh_setup(_plan())
    study = render_mechanical_mesh_study_setup(
        [("coarse", _plan(global_size_mm=3.0)), ("fine", _plan(global_size_mm=1.0))]
    )

    assert SHARED_LIBRARY_PLACEHOLDER in mechanical_mesh._SETUP_TEMPLATE
    assert SHARED_LIBRARY_PLACEHOLDER in mechanical_mesh._STUDY_TEMPLATE
    assert "def clean(" not in mechanical_mesh._SETUP_TEMPLATE
    assert "def clean(" not in mechanical_mesh._STUDY_TEMPLATE

    for script in (setup, study):
        assert script.isascii()
        assert script.count(library) == 1
        assert SHARED_LIBRARY_PLACEHOLDER not in script
        assert script.count("def clean(") == 1
        assert script.count("def read_quality_metrics(") == 1
        assert script.count("def read_ansys_quality_stats(") == 1
        assert script.count("def read_custom_exceedance(") == 1
        assert script.count("GetVolumeMeshQualityCountFailed") == 1
        assert script.count("SetVolumeMeshQualityWarningLimit") == 2
        assert "mesh.GenerateMesh()" in script

    # Setup wiring: latest P0-2 / P1-3 evidence fields remain produced.
    assert "create_sizing_controls(mesh, bodies, REFINEMENTS)" in setup
    assert "build_method_specs(bodies, METHOD, METHODS)" in setup
    assert "read_global_readback(mesh, CAPTURE_CURVATURE, True)" in setup
    assert "build_control_records(" in setup
    assert "read_quality_metrics(mesh, METRICS, clean)" in setup
    assert "read_ansys_quality_stats(mesh, METRICS, clean)" in setup
    assert "read_custom_exceedance(" in setup
    assert 'mesh.CaptureCurvature = bool(CAPTURE_CURVATURE)' in setup
    assert 'mesh.ElementSize = Quantity(float(GLOBAL_SIZE_MM), "mm")' in setup
    assert setup.index('mesh.CaptureCurvature = bool(CAPTURE_CURVATURE)') < setup.index(
        'mesh.ElementSize = Quantity(float(GLOBAL_SIZE_MM), "mm")'
    ) < setup.index("mesh.GenerateMesh()")
    assert "readback_before_mesh" in setup

    # Study wiring keeps per-level readbacks and P2-10/P1-3 fields.
    assert 'build_method_specs(\n            bodies, spec.get("method", "program_controlled"), spec.get("methods", [])\n        )' in study
    assert 'create_sizing_controls(\n            mesh, bodies, spec["refinements"]\n        )' in study
    assert 'read_global_readback(\n            mesh, spec["capture_curvature"], False\n        )' in study
    assert 'read_controls(selected_ids, spec["refinements"], control_objects, selected_body_names)' in study
    assert "build_control_records(" in study  # definition in shared library
    assert 'read_quality_metrics(mesh, spec["metrics"], clean)' in study
    assert 'read_ansys_quality_stats(mesh, spec["metrics"], clean)' in study
    assert "read_custom_exceedance(" in study
    assert '"body_names": out["body_names"]' in study
    assert 'mesh.ElementSize = Quantity(float(spec["global_size_mm"]), "mm")' in study
    assert "ClearGeneratedData()" in study
    assert "mesh_preview_%s.png" in study
    assert "mesh_optimization" in study and "target_quality" in study
    assert "getattr(MeshMetricType, \"None\")" in study
    assert ".None" not in study


def test_mesh_script_quality_block_reuses_shared_definitions() -> None:
    block = render_mesh_block(
        MeshOptions(
            element_order="linear",
            custom_warning_thresholds=(("AspectRatio", 3.0),),
        )
    )
    assert block.isascii()
    assert "# " + MESH_CONTROLS_MARKER in block
    assert 'os.path.join(RD, "mesh_extra.json")' in block
    assert "mesh.ComputeMeshQualityMetrics()" in block
    assert 'getattr(MeshMetricType, "None")' in block
    assert "getattr(MeshMetricType," in block
    for name in ("ElementQuality", "Skewness", "AspectRatio", "JacobianRatio"):
        assert name in block
    for attr in ("Minimum", "Maximum", "Average", "StandardDeviation"):
        assert attr in block

    # The inline copies of metric/threshold loops were removed; the generated
    # block now calls the shared helper definitions exactly once.
    assert "for _mesh_metric_name in" not in block
    assert "_mesh_native = {}" not in block
    assert "_mesh_quality, _mesh_compute_warning = _mesh_read_quality_metrics(" in block
    assert '_mesh_extra["ansys_quality_stats"] = _mesh_read_ansys_quality_stats(' in block
    assert '_mesh_extra["custom_exceedance"] = _mesh_read_custom_exceedance(' in block
    assert "SetVolumeMeshQualityWarningLimit(_mesh_cm_enum, float(_mesh_cm_limit))" in block
    assert "_mesh_cm_applied_raw = mesh.GetVolumeMeshQualityWarningLimit" in block
    assert "mesh quality warning limit not applied" in block
    assert "restore_error" in block
    assert block.count("SetVolumeMeshQualityWarningLimit(_mesh_cm_enum, float(_mesh_cm_limit))") == 1
    assert block.count("GetVolumeMeshQualityCountFailed") == 1
    assert block.count("def _mesh_read_custom_exceedance(") == 1

    # Shared helper/metric/threshold bodies are byte-identical to the library
    # generator after normalizing only the function names.
    dedented = textwrap.dedent(block)
    library = render_ironpython_library()
    comparisons = (
        ("_mesh_text", "clean"),
        ("_mesh_limit_number", "limit_number"),
        ("_mesh_safe_text", "safe_attr"),
        ("_mesh_read_quality_metrics", "read_quality_metrics"),
        ("_mesh_read_ansys_quality_stats", "read_ansys_quality_stats"),
        ("_mesh_read_custom_exceedance", "read_custom_exceedance"),
    )
    for local_name, shared_name in comparisons:
        assert dedented.count("def %s(" % local_name) == 1
        assert _normalized_function(dedented, local_name, shared_name) == _normalized_function(
            library, shared_name, shared_name
        )

    helpers = "\n".join(render_mesh_script_quality_helpers())
    for expected in (
        "_mesh_json_value",
        "_mesh_limit_number",
        "_mesh_read_quality_metrics",
        "_mesh_read_ansys_quality_stats",
        "_mesh_read_custom_exceedance",
    ):
        assert "def %s(" % expected in helpers


def test_mesh_script_options_block_keeps_location_before_ids_and_marker() -> None:
    block = render_mesh_block(
        MeshOptions(
            refinements=(
                {"target": "face", "ids": [24, 25], "size_mm": 1.0, "behavior": "hard"},
            )
        )
    )
    assert "# " + MESH_CONTROLS_MARKER in block
    assert "_mesh_location_before_ids = []" in block
    assert '_mesh_location_before_ids.append([int(_mesh_lid) for _mesh_lid in sizing.Location.Ids])' in block
    assert '"location_ids_before_mesh"' in block
    assert "mesh.AddSizing()" in block


# ---------------------------------------------------------------------------
# Runtime stub execution of the rendered setup/study scripts
# ---------------------------------------------------------------------------


class _FakeQuantity:
    def __init__(self, value: float, unit: str) -> None:
        self.value = float(value)
        self.unit = unit

    def __str__(self) -> str:
        return "%s [%s]" % (self.value, self.unit)


class _FakeSelection:
    def __init__(self) -> None:
        self.Ids: list[int] = []


class _FakeSelectionManager:
    def CreateSelectionInfo(self, enum_value: str) -> _FakeSelection:
        assert enum_value == "GeometryEntities"
        return _FakeSelection()


class _FakeGeoBody:
    def __init__(self, id_value: int) -> None:
        self.Id = id_value


class _FakeBody:
    def __init__(self, id_value: int, name: str) -> None:
        self._id = id_value
        self.Name = name

    def GetGeoBody(self) -> _FakeGeoBody:
        return _FakeGeoBody(self._id)


class _FakeGeometry:
    def __init__(self, bodies: list[_FakeBody]) -> None:
        self._bodies = bodies

    def GetChildren(self, category: str, recursive: bool) -> list[_FakeBody]:
        assert category == "Body" and recursive is True
        return list(self._bodies)


class _FakeSizing:
    def __init__(self) -> None:
        self.Location: _FakeSelection | None = None
        self.ElementSize: _FakeQuantity | None = None
        self.Behavior = None
        self.Name = "Body Sizing"
        self.Type = "ElementSize"
        self.Suppressed = "False"

    def Delete(self) -> None:
        pass


class _FakeMethod:
    def __init__(self) -> None:
        self.Name = "Automatic Method"
        self.Method = None
        self.Algorithm = None
        self.Suppressed = "False"
        self.Active = "True"
        self.Location: _FakeSelection | None = None

    def Delete(self) -> None:
        pass


class _FakeMesh:
    def __init__(self) -> None:
        self.UseAdaptiveSizing = True
        self.MeshOptimization = False
        self.TargetQuality = 0.0
        self.ElementOrder = "ProgramControlled"
        self.CaptureCurvature = False
        self.CurvatureNormalAngle = _FakeQuantity(0.0, "deg")
        self.GrowthRate = 1.0
        self.ElementSize = _FakeQuantity(0.0, "mm")
        self.Nodes = "1000"
        self.Elements = "500"
        self.SolidElements = "1000"
        self.ShellElements = "0"
        self.Smoothing = "Medium"
        self.sizings: list[_FakeSizing] = []
        self.methods: list[_FakeMethod] = []
        self.generated = 0
        self.computed = 0
        self.cleared = 0
        self._metric: Any = None
        self.Minimum = "0.5"
        self.Maximum = "1.0"
        self.Average = "0.8"
        self.StandardDeviation = "0.1"
        self._warning_limits = {"ElementQuality": 0.1, "Skewness": 0.5, "AspectRatio": 5.0}
        self.warning_sets: list[tuple[str, float]] = []

    def AddSizing(self) -> _FakeSizing:
        obj = _FakeSizing()
        self.sizings.append(obj)
        return obj

    def AddAutomaticMethod(self) -> _FakeMethod:
        obj = _FakeMethod()
        self.methods.append(obj)
        return obj

    def GenerateMesh(self) -> None:
        self.generated += 1

    def ClearGeneratedData(self) -> None:
        self.cleared += 1

    def Activate(self) -> None:
        pass

    def ComputeMeshQualityMetrics(self) -> None:
        self.computed += 1

    @property
    def MeshMetric(self) -> Any:
        return self._metric

    @MeshMetric.setter
    def MeshMetric(self, value: Any) -> None:
        self._metric = value
        if value in (None, "NONE", "None"):
            return
        self.Minimum = "0.5"
        self.Maximum = "1.0"
        self.Average = "0.8"
        self.StandardDeviation = "0.1"

    def GetVolumeMeshQualityCountFailed(self, enum_value: str) -> str:
        return "0"

    def GetVolumeMeshQualityPercentageFailed(self, enum_value: str) -> str:
        return "0.0"

    def GetVolumeMeshQualityWarningCountFailed(self, enum_value: str) -> str:
        return "7"

    def GetVolumeMeshQualityWarningPercentageFailed(self, enum_value: str) -> str:
        return "2.5"

    def GetVolumeMeshQualityErrorLimit(self, enum_value: str) -> str:
        return "0.1"

    def GetVolumeMeshQualityWarningLimit(self, enum_value: str) -> str:
        return str(self._warning_limits.get(enum_value, 0.0))

    def SetVolumeMeshQualityWarningLimit(self, enum_value: str, value: float) -> None:
        self.warning_sets.append((enum_value, float(value)))
        self._warning_limits[enum_value] = float(value)

    def GetVolumeMeshQualityErrorLimitIsDefault(self, enum_value: str) -> str:
        return "True"

    def GetVolumeMeshQualityWarningLimitIsDefault(self, enum_value: str) -> str:
        return "True"


class _FakeCamera:
    def SetFit(self) -> None:
        pass


class _FakeGraphics:
    def __init__(self) -> None:
        self.Camera = _FakeCamera()
        self.images: list[str] = []

    def ExportImage(self, path: str) -> None:
        with open(path, "wb") as handle:
            handle.write(b"fake-png")
        self.images.append(path)


def _fake_exec_namespace(mesh: _FakeMesh) -> dict[str, Any]:
    bodies = [_FakeBody(100, "Body0"), _FakeBody(101, "Body1")]

    class FakeDataModel:
        def __init__(self) -> None:
            self.Project = SimpleNamespace(Model=SimpleNamespace(Mesh=mesh, Geometry=_FakeGeometry(bodies)))

    class FakeElementOrder:
        Linear = "Linear"
        Quadratic = "Quadratic"
        ProgramControlled = "ProgramControlled"

    class FakeSizingBehavior:
        Soft = "Soft"
        Hard = "Hard"

    class FakeMethodType:
        Sweep = "Sweep"
        MultiZone = "MultiZone"
        AllTriAllTet = "AllTriAllTet"

    class FakeAlgorithm:
        PatchConforming = "PatchConforming"
        PatchIndependent = "PatchIndependent"

    class FakeMeshMetricType:
        ElementQuality = "ElementQuality"
        Skewness = "Skewness"
        AspectRatio = "AspectRatio"
        JacobianRatio = "JacobianRatio"

    setattr(FakeMeshMetricType, "None", "NONE")

    return {
        "ExtAPI": SimpleNamespace(
            DataModel=FakeDataModel(),
            SelectionManager=_FakeSelectionManager(),
            Graphics=_FakeGraphics(),
        ),
        "Quantity": _FakeQuantity,
        "ElementOrder": FakeElementOrder,
        "SizingBehavior": FakeSizingBehavior,
        "MethodType": FakeMethodType,
        "MeshMethodAlgorithm": FakeAlgorithm,
        "MeshMetricType": FakeMeshMetricType,
        "SelectionTypeEnum": SimpleNamespace(GeometryEntities="GeometryEntities"),
        "DataModelObjectCategory": SimpleNamespace(Body="Body"),
        "unicode": str,
    }


def _execute_rendered_script(script: str, run_dir: Path) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    rendered = script.replace('r"@ROUND_DIR@"', json.dumps(str(run_dir))).replace("@ROUND_DIR@", json.dumps(str(run_dir)))
    assert rendered.isascii()
    compile(rendered, "<rendered_mechanical>", "exec")
    mesh = _FakeMesh()
    namespace = _fake_exec_namespace(mesh)
    exec(compile(rendered, "<rendered_mechanical>", "exec"), namespace)
    assert (run_dir / "mech_status.txt").read_text(encoding="ascii") == "OK"
    return run_dir


def test_mesh_script_block_runs_with_stub_for_metrics_and_custom_thresholds(
    tmp_path: Path,
) -> None:
    mesh = _FakeMesh()
    namespace = _fake_exec_namespace(mesh)
    namespace.update(
        {
            "ELEMENT_SIZE_MM": 2.0,
            "RD": str(tmp_path),
            "os": os,
            "json": json,
        }
    )
    block = render_mesh_block(
        MeshOptions(
            element_order="linear",
            refinements=(
                {"target": "face", "ids": [10, 11], "size_mm": 0.4, "behavior": "hard"},
            ),
            write_quality=True,
            custom_warning_thresholds=(("AspectRatio", 3.0),),
        )
    )
    exec(compile("def _run(mesh):\n" + block, "<mesh_block_runtime>", "exec"), namespace)
    namespace["_run"](mesh)

    payload = json.loads((tmp_path / "mesh_extra.json").read_text(encoding="utf-8"))
    assert payload["mesh_stats"] == {"nodes": 1000.0, "elements": 500.0}
    assert payload["quality"]["ElementQuality"]["metric"] == "ElementQuality"
    assert payload["quality"]["ElementQuality"]["minimum"] == 0.5
    assert payload["ansys_quality_stats"]["ElementQuality"]["warning_count"] == 7.0
    assert payload["ansys_quality_stats"]["ElementQuality"]["count_failed"] == 0.0
    custom = payload["custom_exceedance"]["AspectRatio"]
    assert custom["threshold"] == 3.0
    assert custom["applied_limit"] == 3.0
    assert custom["warning_count"] == 7.0
    assert custom["warning_percentage"] == 2.5
    assert "error" not in custom and "restore_error" not in custom
    assert mesh._warning_limits["AspectRatio"] == 5.0
    assert mesh.warning_sets[-1] == ("AspectRatio", 5.0)
    assert payload["mesh_controls"]["readback"]["sizings"][0]["readback"]["location_ids"] == [
        10,
        11,
    ]
    assert payload["mesh_controls"]["readback"]["sizings"][0]["readback"][
        "location_ids_before_mesh"
    ] == [10, 11]


def test_rendered_setup_script_runs_with_stub_and_emits_expected_fields(tmp_path: Path) -> None:
    plan = _plan(
        body_names=("Body0", "Body1"),
        method="sweep",
        methods=(BodyMethodPlan(method="multi_zone", body_indices=(1,)),),
        use_adaptive_sizing=True,
        mesh_optimization=True,
        target_quality=0.3,
        custom_warning_thresholds=(("AspectRatio", 3.0),),
    )
    run_dir = _execute_rendered_script(render_mechanical_mesh_setup(plan), tmp_path / "setup_run")
    data = json.loads((run_dir / "mesh_mechanical_result.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == "1.0"
    assert "error" not in data
    assert data["body_names"] == ["Body0", "Body1"]
    assert data["requested"]["global_size_mm"] == 2.0
    assert data["applied_global_before_mesh"]["element_size"] == "2.0 [mm]"
    assert data["applied_global_before_mesh"]["capture_curvature"] == "True"
    assert data["applied_global_before_mesh"]["smoothing"] == "Medium"
    assert data["applied_global"]["element_size"] == "2.0 [mm]"
    assert data["applied_global"]["use_adaptive_sizing"] == "True"
    assert data["applied_global"]["mesh_optimization"] == "True"
    assert data["applied_global"]["target_quality"] == "0.3"
    assert data["mesh"]["element_order"] == "Quadratic"
    assert len(data["methods_before_mesh"]) == 2
    assert len(data["methods"]) == 2
    assert data["methods"][0]["method"] == "sweep"
    assert data["methods"][0]["scope"] == "all"
    assert data["methods"][0]["selected_entity_ids"] == [100, 101]
    assert data["methods"][1]["method"] == "multi_zone"
    assert data["methods"][1]["body_indices"] == [1]
    assert data["methods"][1]["selected_entity_ids"] == [101]

    assert len(data["controls"]) == 2
    body_control, face_control = data["controls"]
    assert body_control["kind"] == "body"
    assert body_control["intended_size_mm"] == 0.5
    assert body_control["selected_entity_ids"] == [100]
    assert body_control["body_names"] == ["Body0"]
    assert body_control["readback_before_mesh"]["location_ids"] == [100]
    assert body_control["readback_before_mesh"]["element_size"] == "0.5 [mm]"
    assert body_control["readback"]["location_ids"] == [100]
    assert body_control["readback"]["behavior"] == "Soft"
    assert face_control["kind"] == "face"
    assert face_control["selected_entity_ids"] == [10, 11]
    assert face_control["body_names"] == []
    assert face_control["readback_before_mesh"]["location_ids"] == [10, 11]
    assert face_control["readback"]["location_ids"] == [10, 11]
    assert face_control["readback"]["behavior"] == "Hard"

    assert set(data["metrics"]) == {"ElementQuality", "Skewness", "AspectRatio", "JacobianRatio"}
    assert data["metrics"]["ElementQuality"]["metric"] == "ElementQuality"
    assert data["metrics"]["ElementQuality"]["minimum"] == "0.5"
    assert set(data["ansys_quality_stats"]) == {
        "ElementQuality",
        "Skewness",
        "AspectRatio",
        "JacobianRatio",
    }
    assert data["ansys_quality_stats"]["ElementQuality"]["warning_count"] == "7"
    assert data["custom_exceedance"]["AspectRatio"]["threshold"] == 3.0
    assert data["custom_exceedance"]["AspectRatio"]["applied_limit"] == "3.0"
    assert data["custom_exceedance"]["AspectRatio"]["warning_count"] == "7"
    assert data["custom_exceedance"]["AspectRatio"]["warning_percentage"] == "2.5"
    assert "error" not in data["custom_exceedance"]["AspectRatio"]
    assert "restore_error" not in data["custom_exceedance"]["AspectRatio"]
    assert data["preview_image"] is not None
    assert len(data["quality_preview_images"]) == 1
    assert data["volume_metric_options"] == "unreported"


def test_rendered_study_script_runs_with_stub_and_emits_expected_fields(tmp_path: Path) -> None:
    coarse = _plan(
        global_size_mm=3.0,
        element_order="linear",
        capture_curvature=False,
        refinements=(RefinementPlan(kind="face", size_mm=0.4, behavior="hard", face_ids=(10, 11)),),
        custom_warning_thresholds=(("AspectRatio", 3.0),),
    )
    fine = _plan(
        global_size_mm=1.0,
        refinements=(RefinementPlan(kind="body", size_mm=0.25, behavior="soft", body_indices=(1,)),),
        method="sweep",
    )
    script = render_mechanical_mesh_study_setup([("coarse", coarse), ("fine", fine)])
    run_dir = _execute_rendered_script(script, tmp_path / "study_run")
    data = json.loads((run_dir / "mesh_study_mechanical.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == "1.0"
    assert "fatal_error" not in data
    assert data["body_names"] == ["Body0", "Body1"]
    assert len(data["plans"]) == 2
    coarse_rec, fine_rec = data["plans"]
    assert coarse_rec["level"] == "coarse"
    assert coarse_rec["errors"] == []
    assert "smoothing" not in coarse_rec["applied_global"]
    assert coarse_rec["applied_global"]["element_size"] == "3.0 [mm]"
    assert coarse_rec["applied_global"]["capture_curvature"] == "False"
    assert coarse_rec["applied_global"]["curvature_normal_angle"] is None
    assert coarse_rec["mesh"]["element_order"] == "Linear"
    assert len(coarse_rec["controls"]) == 1
    face_control = coarse_rec["controls"][0]
    assert face_control["kind"] == "face"
    assert face_control["selected_entity_ids"] == [10, 11]
    assert face_control["body_names"] == []
    assert "readback_before_mesh" not in face_control
    assert face_control["readback"]["location_ids"] == [10, 11]
    assert face_control["readback"]["behavior"] == "Hard"
    assert coarse_rec["custom_exceedance"]["AspectRatio"]["applied_limit"] == "3.0"
    assert coarse_rec["methods_before_mesh"] == []
    assert coarse_rec["methods"] == []
    assert set(coarse_rec["ansys_quality_stats"]) == {
        "ElementQuality",
        "Skewness",
        "AspectRatio",
        "JacobianRatio",
    }

    assert fine_rec["level"] == "fine"
    assert fine_rec["errors"] == []
    assert fine_rec["applied_global"]["element_size"] == "1.0 [mm]"
    assert fine_rec["applied_global"]["capture_curvature"] == "True"
    assert fine_rec["applied_global"]["curvature_normal_angle"] == "30.0 [deg]"
    assert fine_rec["mesh"]["element_order"] == "Quadratic"
    body_control = fine_rec["controls"][0]
    assert body_control["kind"] == "body"
    assert body_control["selected_entity_ids"] == [101]
    assert body_control["body_names"] == ["Body1"]
    assert body_control["readback"]["location_ids"] == [101]
    assert body_control["readback"]["behavior"] == "Soft"
    assert "custom_exceedance" not in fine_rec
    assert len(fine_rec["methods"]) == 1
    assert fine_rec["methods"][0]["method"] == "sweep"
    assert fine_rec["methods"][0]["selected_entity_ids"] == [100, 101]
    assert "mesh_preview_coarse.png" in str(coarse_rec["preview_image"])
    assert "mesh_preview_fine.png" in str(fine_rec["preview_image"])


# ---------------------------------------------------------------------------
# IronPython 2.7 compile probe (offline when ipy.exe is unavailable)
# ---------------------------------------------------------------------------


@pytest.mark.requires_ansys
@pytest.mark.skipif(
    not IRONPYTHON_IPY.is_file(), reason="IronPython ipy.exe (ANSYS v252) not installed"
)
def test_setup_study_and_mesh_block_compile_under_ironpython_27(tmp_path: Path) -> None:
    if not str(tmp_path.resolve()).isascii():
        pytest.skip("temporary script path must be ASCII for the IronPython probe")
    setup_script = render_mechanical_mesh_setup(_plan())
    study_script = render_mechanical_mesh_study_setup(
        [("coarse", _plan(global_size_mm=3.0)), ("fine", _plan(global_size_mm=1.0))]
    )
    block = render_mesh_block(
        MeshOptions(
            element_order="quadratic",
            refinements=(
                {"target": "body", "ids": [0], "size_mm": 0.5, "behavior": "soft"},
                {"target": "face", "ids": [10], "size_mm": 0.4, "behavior": "hard"},
            ),
            custom_warning_thresholds=(("AspectRatio", 3.0),),
        )
    )
    sources = {
        "setup.py": setup_script,
        "study.py": study_script,
        "mesh_block.py": "def _mesh_block_compile_check(mesh):\n" + block,
    }
    compile_commands: list[str] = []
    for name, text in sources.items():
        path = tmp_path / name
        path.write_text(text, encoding="ascii")
        compile_commands.append(
            "compile(open(%r).read(), %r, 'exec')" % (str(path.resolve()), name)
        )
    command = [
        str(IRONPYTHON_IPY),
        "-c",
        "; ".join(compile_commands),
    ]
    proc = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=dict(os.environ, PYTHONUTF8="1"),
    )
    assert proc.returncode == 0, (
        f"IronPython 2.7 compile failed rc={proc.returncode}\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )




def test_rendered_study_resets_adaptive_sizing_and_target_quality_per_level(
    tmp_path: Path,
) -> None:
    coarse = _plan(
        global_size_mm=3.0,
        use_adaptive_sizing=True,
        mesh_optimization=True,
        target_quality=0.3,
    )
    fine = _plan(
        global_size_mm=1.0,
        use_adaptive_sizing=False,
        mesh_optimization=False,
        target_quality=None,
    )
    script = render_mechanical_mesh_study_setup([("coarse", coarse), ("fine", fine)])
    assert 'mesh.UseAdaptiveSizing = bool(spec.get("use_adaptive_sizing", False))' in script
    assert "_initial_target_quality" in script
    run_dir = _execute_rendered_script(script, tmp_path / "study_reset")
    data = json.loads((run_dir / "mesh_study_mechanical.json").read_text(encoding="utf-8"))
    coarse_rec, fine_rec = data["plans"]
    assert coarse_rec["applied_global"]["use_adaptive_sizing"] == "True"
    assert coarse_rec["applied_global"]["mesh_optimization"] == "True"
    assert coarse_rec["applied_global"]["target_quality"] == "0.3"
    assert fine_rec["applied_global"]["use_adaptive_sizing"] == "False"
    assert fine_rec["applied_global"]["mesh_optimization"] == "False"
    assert fine_rec["applied_global"]["target_quality"] == "0.0"
