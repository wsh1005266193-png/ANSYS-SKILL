from __future__ import annotations

import json
import os

import pytest

from cae_auto.ansys.mechanical_static import (
    MechanicalStaticSetup,
    render_mechanical_static_setup,
)
from cae_auto.ansys.material_thermal_props import (
    ThermalPropertyOverride,
    render_thermal_setup_with_override,
)
from cae_auto.ansys.mechanical_thermal import MechanicalThermalSetup
from cae_auto.ansys.mesh_script import (
    MESH_CONTROLS_MARKER,
    MeshOptions,
    render_mesh_block,
)
from cae_auto.ansys.thermal_structural import (
    ThermalStructuralSetup,
    render_thermal_structural_setup,
)


LEGACY_THREE_LINES = (
    "    mesh.UseAdaptiveSizing = False\n"
    '    mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")\n'
    "    mesh.GenerateMesh()\n"
)


def _static_config() -> MechanicalStaticSetup:
    return MechanicalStaticSetup(
        active_body_indices=(1,),
        fixed_face_ids=(368,),
        force_face_ids=(362,),
        force_vector_N=(0.0, 100.0, 0.0),
        element_size_mm=2.0,
    )


def _thermal_structural_config() -> ThermalStructuralSetup:
    return ThermalStructuralSetup(
        active_body_indices=(0,),
        temperature_face_ids=(24,),
        temperature_C=25.0,
        heat_flow_face_ids=(25,),
        heat_flow_W=10.0,
        fixed_face_ids=(24,),
        insulated_face_ids=(26, 27, 28, 29),
        probe_face_ids=(25,),
        element_size_mm=2.0,
        reference_temperature_C=25.0,
        result_prefix="thermal_struct",
    )


def _full_options() -> MeshOptions:
    return MeshOptions(
        growth_rate=1.2,
        capture_curvature=True,
        curvature_normal_angle_deg=30.0,
        element_order="quadratic",
        refinements=(
            {"target": "body", "ids": [1], "size_mm": 0.5, "behavior": "soft"},
            {"target": "face", "ids": [24, 25], "size_mm": 1.0, "behavior": "hard"},
        ),
        write_quality=True,
    )


def test_render_mesh_block_none_matches_legacy_three_lines() -> None:
    assert render_mesh_block(None) == LEGACY_THREE_LINES
    assert MESH_CONTROLS_MARKER not in render_mesh_block(None)
    custom = render_mesh_block(None, indent="        ")
    assert custom == "".join("    " + line for line in LEGACY_THREE_LINES.splitlines(True))
    assert custom.isascii()


def test_render_mesh_block_options_contains_controls_and_expected_order() -> None:
    block = render_mesh_block(_full_options())
    assert block.isascii()
    compile("def _render_check(mesh):\n" + block, "<mesh_block>", "exec")
    assert all(line.startswith("    ") for line in block.splitlines())

    assert MESH_CONTROLS_MARKER in block
    assert "# " + MESH_CONTROLS_MARKER in block
    assert "mesh.UseAdaptiveSizing = False" in block
    assert "mesh.ElementOrder = ElementOrder.Quadratic" in block
    assert "mesh.CaptureCurvature = True" in block
    assert 'mesh.CurvatureNormalAngle = Quantity(30.0, "deg")' in block
    assert "mesh.GrowthRate = 1.2" in block
    assert "mesh.AddSizing()" in block
    assert "SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)" in block
    assert "selection.Ids = ids" in block
    assert "sizing.Location = selection" in block
    assert 'sizing.ElementSize = Quantity(float(_mesh_spec["size_mm"]), "mm")' in block
    assert "SizingBehavior.Hard" in block
    assert "SizingBehavior.Soft" in block

    assert block.index("mesh.UseAdaptiveSizing = False") < block.index("mesh.CaptureCurvature")
    assert block.index("mesh.CaptureCurvature") < block.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert block.index("mesh.GrowthRate") < block.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert block.index("mesh.AddSizing()") < block.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert block.index('mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")') < block.index(
        "mesh.GenerateMesh()"
    )


def test_render_mesh_block_refinements_body_and_face_targets() -> None:
    body = render_mesh_block(
        MeshOptions(
            refinements=(
                {"target": "body", "ids": [2], "size_mm": 0.25, "behavior": "soft"},
            ),
            write_quality=False,
        )
    )
    assert body.isascii()
    assert "bodies = list(ExtAPI.DataModel.Project.Model.Geometry.GetChildren(" in body
    assert "DataModelObjectCategory.Body, True))" in body
    assert "bodies[bi].GetGeoBody().Id" in body
    assert "body index out of range" in body
    assert '"ids": [2]' in body
    assert '"behavior": "soft"' in body

    face = render_mesh_block(
        MeshOptions(
            refinements=(
                {"target": "face", "ids": [24, 25], "size_mm": 1.0, "behavior": "hard"},
            ),
            write_quality=False,
        )
    )
    assert face.isascii()
    assert "bodies = list(" not in face
    assert 'elif _mesh_spec["target"] == "face":' in face
    assert 'ids = [int(_mesh_id) for _mesh_id in _mesh_spec["ids"]]' in face
    assert '"ids": [24, 25]' in face
    assert '"behavior": "hard"' in face
    assert "SizingBehavior.Hard" in face
    compile("def _render_check(mesh):\n" + body, "<mesh_block_body>", "exec")
    compile("def _render_check(mesh):\n" + face, "<mesh_block_face>", "exec")


def test_render_mesh_block_quality_output_toggle() -> None:
    with_quality = render_mesh_block(MeshOptions(element_order="linear", write_quality=True))
    assert with_quality.isascii()
    compile("def _render_check(mesh):\n" + with_quality, "<mesh_block_quality>", "exec")
    assert 'os.path.join(RD, "mesh_extra.json")' in with_quality
    assert "mesh_extra.json" in with_quality
    assert "mesh.ComputeMeshQualityMetrics()" in with_quality
    assert "getattr(MeshMetricType," in with_quality
    for name in ("ElementQuality", "Skewness", "AspectRatio", "JacobianRatio"):
        assert name in with_quality
    for attr in ("Minimum", "Maximum", "Average", "StandardDeviation"):
        assert attr in with_quality
    for key in ("mesh_stats", "quality", "minimum", "maximum", "average", "standard_deviation"):
        assert key in with_quality
    assert "mesh.Nodes" in with_quality
    assert "mesh.Elements" in with_quality
    assert 'getattr(MeshMetricType, "None")' in with_quality
    assert with_quality.index("mesh.GenerateMesh()") < with_quality.index("mesh_extra.json")

    without_quality = render_mesh_block(MeshOptions(element_order="linear", write_quality=False))
    assert "mesh_extra.json" not in without_quality
    assert "ComputeMeshQualityMetrics" not in without_quality
    assert "mesh.GenerateMesh()" in without_quality


def test_render_mesh_block_element_order_variants_and_curvature_false() -> None:
    linear = render_mesh_block(
        MeshOptions(element_order="linear", capture_curvature=False, write_quality=False)
    )
    assert "mesh.ElementOrder = ElementOrder.Linear" in linear
    assert "mesh.CaptureCurvature = False" in linear
    assert "CurvatureNormalAngle" not in linear

    program = render_mesh_block(MeshOptions(element_order="program_controlled", write_quality=False))
    assert "mesh.ElementOrder = ElementOrder.ProgramControlled" in program

    with pytest.raises(ValueError, match="element_order"):
        render_mesh_block(MeshOptions(element_order="cubic", write_quality=False))


def test_render_mesh_block_result_var_adaptation() -> None:
    assert render_mesh_block(None, result_var="result").endswith(
        "    result = mesh.GenerateMesh()\n"
    )
    options_block = render_mesh_block(_full_options(), result_var="result")
    assert "    result = mesh.GenerateMesh()\n" in options_block
    compile("def _render_check(mesh):\n" + options_block, "<mesh_block_result_var>", "exec")


def test_render_mesh_block_options_executes_with_stub_mesh_and_writes_quality(tmp_path) -> None:
    class FakeQuantity:
        def __init__(self, value, unit):
            self.value = value
            self.unit = unit

        def __str__(self):
            return "%s [%s]" % (self.value, self.unit)

    class FakeSizing:
        def __init__(self):
            self.Location = None
            self.ElementSize = None
            self.Behavior = None

    class FakeMesh:
        def __init__(self):
            self.UseAdaptiveSizing = True
            self.Nodes = 120
            self.Elements = 60
            self.sizings = []
            self.generated = 0
            self.computed = False
            self._metric = None
            self.Minimum = None
            self.Maximum = None
            self.Average = None
            self.StandardDeviation = None

        def AddSizing(self):
            sizing = FakeSizing()
            self.sizings.append(sizing)
            return sizing

        def GenerateMesh(self):
            self.generated += 1
            return "ok"

        def ComputeMeshQualityMetrics(self):
            self.computed = True

        @property
        def MeshMetric(self):
            return self._metric

        @MeshMetric.setter
        def MeshMetric(self, value):
            self._metric = value
            if value == "NONE":
                return
            self.Minimum = 0.5
            self.Maximum = 1.0
            self.Average = 0.8
            self.StandardDeviation = 0.1

    class FakeGeoBody:
        def __init__(self, id_value):
            self.Id = id_value

    class FakeBody:
        def __init__(self, id_value):
            self._id = id_value

        def GetGeoBody(self):
            return FakeGeoBody(self._id)

    class FakeSelection:
        def __init__(self):
            self.Ids = None

    class FakeSelectionManager:
        def CreateSelectionInfo(self, enum_value):
            assert enum_value == "GeometryEntities"
            return FakeSelection()

    class FakeGeometry:
        def GetChildren(self, category, recursive):
            assert category == "Body"
            assert recursive is True
            return [FakeBody(100), FakeBody(101)]

    class FakeModel:
        def __init__(self):
            self.Geometry = FakeGeometry()

    class FakeProject:
        def __init__(self):
            self.Model = FakeModel()

    class FakeDataModel:
        def __init__(self):
            self.Project = FakeProject()

    class FakeExtAPI:
        def __init__(self):
            self.DataModel = FakeDataModel()
            self.SelectionManager = FakeSelectionManager()

    class FakeElementOrder:
        Linear = "Linear"
        Quadratic = "Quadratic"
        ProgramControlled = "ProgramControlled"

    class FakeSizingBehavior:
        Soft = "Soft"
        Hard = "Hard"

    class FakeMeshMetricType:
        ElementQuality = "ElementQuality"
        Skewness = "Skewness"
        AspectRatio = "AspectRatio"
        JacobianRatio = "JacobianRatio"

    # Python syntax cannot declare an attribute named "None"; attach it explicitly.
    setattr(FakeMeshMetricType, "None", "NONE")

    class FakeSelectionTypeEnum:
        GeometryEntities = "GeometryEntities"

    class FakeDataModelObjectCategory:
        Body = "Body"

    mesh = FakeMesh()
    block = render_mesh_block(_full_options())
    namespace = {
        "ExtAPI": FakeExtAPI(),
        "Quantity": FakeQuantity,
        "ElementOrder": FakeElementOrder,
        "SizingBehavior": FakeSizingBehavior,
        "MeshMetricType": FakeMeshMetricType,
        "SelectionTypeEnum": FakeSelectionTypeEnum,
        "DataModelObjectCategory": FakeDataModelObjectCategory,
        "ELEMENT_SIZE_MM": 2.0,
        "RD": str(tmp_path),
        "os": os,
        "json": json,
    }
    exec(compile("def _run(mesh):\n" + block, "<mesh_block_runtime>", "exec"), namespace)
    namespace["_run"](mesh)

    assert mesh.generated == 1
    assert mesh.UseAdaptiveSizing is False
    assert mesh.ElementOrder == "Quadratic"
    assert mesh.CaptureCurvature is True
    assert mesh.CurvatureNormalAngle.value == 30.0
    assert mesh.CurvatureNormalAngle.unit == "deg"
    assert mesh.GrowthRate == 1.2
    assert mesh.ElementSize.value == 2.0
    assert mesh.ElementSize.unit == "mm"
    assert mesh.computed is True
    assert mesh.MeshMetric == "NONE"
    assert len(mesh.sizings) == 2

    body_sizing, face_sizing = mesh.sizings
    assert body_sizing.Location.Ids == [101]
    assert body_sizing.ElementSize.value == 0.5
    assert body_sizing.ElementSize.unit == "mm"
    assert body_sizing.Behavior == "Soft"
    assert face_sizing.Location.Ids == [24, 25]
    assert face_sizing.ElementSize.value == 1.0
    assert face_sizing.Behavior == "Hard"

    payload = json.loads((tmp_path / "mesh_extra.json").read_text(encoding="utf-8"))
    controls = payload["mesh_controls"]
    assert controls["expected"]["global_size_mm"] == 2.0
    assert controls["expected"]["element_order"] == "quadratic"
    assert controls["expected"]["capture_curvature"] is True
    assert controls["expected"]["curvature_normal_angle_deg"] == 30.0
    assert controls["expected"]["growth_rate"] == 1.2
    assert len(controls["expected"]["refinements"]) == 2
    assert controls["readback"]["use_adaptive_sizing"] == "False"
    assert controls["readback"]["global_size"].startswith("2")
    assert len(controls["readback"]["sizings"]) == 2
    assert controls["readback"]["sizings"][0]["selected_entity_ids"] == [101]
    assert controls["readback"]["sizings"][1]["selected_entity_ids"] == [24, 25]
    assert payload["mesh_stats"] == {"nodes": 120.0, "elements": 60.0}
    assert set(payload["quality"]) == {
        "ElementQuality",
        "Skewness",
        "AspectRatio",
        "JacobianRatio",
    }
    record = payload["quality"]["ElementQuality"]
    assert record == {
        "metric": "ElementQuality",
        "minimum": 0.5,
        "maximum": 1.0,
        "average": 0.8,
        "standard_deviation": 0.1,
    }


def test_mechanical_static_setup_renders_default_and_mesh_options() -> None:
    config = _static_config()

    plain = render_mechanical_static_setup(config)
    assert plain.isascii()
    compile(plain, "mechanical_static_plain.py", "exec")
    assert LEGACY_THREE_LINES in plain
    assert MESH_CONTROLS_MARKER not in plain
    assert "@MESH_GENERATE_BLOCK@" not in plain
    assert "@" not in plain.replace("@ROUND_DIR@", "")
    assert plain.index("mesh.UseAdaptiveSizing = False") < plain.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )

    options = _full_options()
    script = render_mechanical_static_setup(config, mesh_options=options)
    assert script.isascii()
    compile(script, "mechanical_static_mesh_options.py", "exec")
    assert "@MESH_GENERATE_BLOCK@" not in script
    assert "@" not in script.replace("@ROUND_DIR@", "")
    assert "    # " + MESH_CONTROLS_MARKER + "\n" in script
    assert "    mesh.UseAdaptiveSizing = False\n" in script
    assert "    mesh.ElementOrder = ElementOrder.Quadratic\n" in script
    assert "    mesh.CaptureCurvature = True\n" in script
    assert '    mesh.CurvatureNormalAngle = Quantity(30.0, "deg")\n' in script
    assert "    mesh.GrowthRate = 1.2\n" in script
    assert "    sizing = mesh.AddSizing()\n" in script
    assert "    selection.Ids = ids\n" in script
    assert "        ids.append(int(bodies[bi].GetGeoBody().Id))\n" in script
    assert '    mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")\n' in script
    assert "    mesh.GenerateMesh()\n" in script
    assert 'os.path.join(RD, "mesh_extra.json")' in script
    assert "mesh.ComputeMeshQualityMetrics()" in script
    assert script.index("mesh.UseAdaptiveSizing = False") < script.index(
        "mesh.CaptureCurvature"
    )
    assert script.index("mesh.CaptureCurvature") < script.index(
        'mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")'
    )
    assert script.index('mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")') < script.index(
        "mesh.GenerateMesh()"
    )


def test_thermal_setup_with_override_passes_mesh_options_through() -> None:
    config = MechanicalThermalSetup(
        active_body_indices=(0,),
        temperature_face_ids=(24,),
        temperature_C=25.0,
        heat_flow_face_ids=(25,),
        heat_flow_W=10.0,
        insulated_face_ids=(26, 27, 28, 29),
        probe_face_ids=(25,),
        element_size_mm=2.0,
        result_prefix="mt_thermal",
    )
    override = ThermalPropertyOverride(thermal_conductivity_W_mK=121.0)
    plain = render_thermal_setup_with_override(config, override)
    assert plain.isascii()
    compile(plain, "thermal_override_plain.py", "exec")
    assert MESH_CONTROLS_MARKER not in plain
    assert "mesh.UseAdaptiveSizing = False" in plain

    script = render_thermal_setup_with_override(config, override, mesh_options=_full_options())
    assert script.isascii()
    compile(script, "thermal_override_mesh_options.py", "exec")
    assert "    # " + MESH_CONTROLS_MARKER + "\n" in script
    assert "    sizing = mesh.AddSizing()\n" in script
    assert 'os.path.join(RD, "mesh_extra.json")' in script
    assert "@MESH_GENERATE_BLOCK@" not in script


def test_thermal_structural_setup_keeps_eight_space_indent_with_mesh_options() -> None:
    config = _thermal_structural_config()
    plain = render_thermal_structural_setup(config)
    assert plain.isascii()
    compile(plain, "thermal_structural_plain.py", "exec")
    assert (
        "        mesh.UseAdaptiveSizing = False\n"
        '        mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")\n'
        "        mesh.GenerateMesh()\n"
    ) in plain

    script = render_thermal_structural_setup(config, mesh_options=_full_options())
    assert script.isascii()
    compile(script, "thermal_structural_mesh_options.py", "exec")
    assert "@MESH_GENERATE_BLOCK@" not in script
    assert "        # " + MESH_CONTROLS_MARKER + "\n" in script
    assert "        mesh.UseAdaptiveSizing = False\n" in script
    assert "        sizing = mesh.AddSizing()\n" in script
    assert '        mesh.ElementSize = Quantity(float(ELEMENT_SIZE_MM), "mm")\n' in script
    assert "        mesh.GenerateMesh()\n" in script
    assert 'os.path.join(RD, "mesh_extra.json")' in script
    assert "\n        mesh.UseAdaptiveSizing = False\n" in script
    assert "\n    mesh.UseAdaptiveSizing = False\n" not in script


def test_render_mesh_block_custom_thresholds_reads_back_applied_limit() -> None:
    block = render_mesh_block(
        MeshOptions(
            element_order="linear",
            custom_warning_thresholds=(("AspectRatio", 3.0),),
        )
    )
    set_idx = block.index("SetVolumeMeshQualityWarningLimit(_mesh_cm_enum, float(_mesh_cm_limit))")
    get_idx = block.index("_mesh_cm_applied_raw = mesh.GetVolumeMeshQualityWarningLimit", set_idx)
    assert get_idx > set_idx
    assert "applied_limit" in block
    assert "mesh quality warning limit not applied" in block
    assert "restore_error" in block
    compile("def _render_check(mesh):" + chr(10) + block, "<mesh_block_n1>", "exec")
