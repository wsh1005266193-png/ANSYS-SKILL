"""共享 helper 收口回归：单测、旧私有符号别名与 monkeypatch 兼容。"""

from __future__ import annotations

import importlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from cae_auto import _utils
from cae_auto.ansys import _iron_helpers
from cae_auto.contract import load_case_file
from cae_auto.planning import _common
from cae_auto.planning.static_resolver import SelectionResolutionError

ROOT = Path(__file__).resolve().parents[2]


def _import(name: str):
    return importlib.import_module(name)


# ---------------------------------------------------------------------------
# 底层数值校验
# ---------------------------------------------------------------------------


def test_low_level_numeric_helpers() -> None:
    for value in (0, 1, -1, 2.5, -3.5):
        assert _utils.is_finite_number(value) is True
    for value in (True, False, None, "1", float("nan"), float("inf"), float("-inf")):
        assert _utils.is_finite_number(value) is False
    assert _utils.is_int(3) is True
    assert _utils.is_int(True) is False
    assert _utils.is_int(3.0) is False
    assert _utils._finite_number is _utils.is_finite_number
    assert _utils._is_finite_number is _utils.is_finite_number
    assert _utils._is_int is _utils.is_int
    assert _iron_helpers.is_finite_number is _utils.is_finite_number
    assert _common.is_finite_number is _utils.is_finite_number
    assert _iron_helpers.is_int is _utils.is_int
    assert _common.is_int is _utils.is_int


# ---------------------------------------------------------------------------
# ansys/_iron_helpers 纯函数
# ---------------------------------------------------------------------------


def test_iron_number_and_string_helpers() -> None:
    assert _iron_helpers.iron_number(2) == "2.0"
    assert _iron_helpers.iron_number(-2.5) == "-2.5"
    assert _iron_helpers.iron_string("C:/run") == json.dumps("C:/run")
    assert _iron_helpers.iron_string(Path("C:/run")) == json.dumps(
        str(Path("C:/run"))
    )
    assert _iron_helpers.iron_string('a"b') == '"a\\"b"'
    with pytest.raises(ValueError, match="批处理路径/模板必须为 ASCII"):
        _iron_helpers.iron_string("中文")
    with pytest.raises(ValueError, match="批处理路径/模板必须为 ASCII"):
        _iron_helpers.iron_string(Path("路径"))
    assert _iron_helpers.iron_path("C:/run") == json.dumps("C:/run")
    with pytest.raises(ValueError, match="批处理路径必须为 ASCII"):
        _iron_helpers.iron_path("中文")


def test_render_template_shared_behavior() -> None:
    assert (
        _iron_helpers.render_template(
            "A=@A@ R=@ROUND_DIR@", {"@A@": "1"}, ("@ROUND_DIR@",)
        )
        == "A=1 R=@ROUND_DIR@"
    )
    with pytest.raises(RuntimeError, match="渲染后仍残留未替换占位符"):
        _iron_helpers.render_template("X=@MISSING@ @MISSING@", {}, ())
    with pytest.raises(RuntimeError, match="自定义残留"):
        _iron_helpers.render_template(
            "@X@", {}, (), missing_message="自定义残留"
        )
    with pytest.raises(RuntimeError, match="自定义ASCII"):
        _iron_helpers.render_template(
            "中文", {}, (), ascii_message="自定义ASCII"
        )


def test_python_literal_shared_behavior() -> None:
    assert _iron_helpers.python_literal(None) == "None"
    assert _iron_helpers.python_literal(True) == "True"
    assert _iron_helpers.python_literal(False) == "False"
    assert _iron_helpers.python_literal(2) == "2"
    assert _iron_helpers.python_literal(2.5) == "2.5"
    assert _iron_helpers.python_literal('a"b') == '"a\\"b"'
    assert _iron_helpers.python_literal([1, "x", None, (True, 2.0)]) == (
        '[1, "x", None, [True, 2.0]]'
    )
    with pytest.raises(TypeError, match="unsupported literal type"):
        _iron_helpers.python_literal({"a": 1})
    assert (
        _iron_helpers.python_literal({"a": 1, "b": [True, None]}, allow_dict=True)
        == '{"a": 1, "b": [True, None]}'
    )


def test_history_and_id_and_quantity_helpers() -> None:
    points = [
        SimpleNamespace(time_s=0, value=1.5),
        SimpleNamespace(time_s=1, value=2),
    ]
    assert _iron_helpers.history_lists(points) == ([0.0, 1.0], [1.5, 2.0])

    @dataclass(frozen=True)
    class Point:
        time_s: float
        value: float

        def __repr__(self) -> str:
            return f"Point({self.time_s!r}, {self.value!r})"

    assert _iron_helpers.history_tuple(None, Point) == ()
    same = Point(time_s=0.0, value=1.0)
    assert _iron_helpers.history_tuple(
        [same, {"time_s": 1, "value": 2}, SimpleNamespace(time_s=2, value=3)], Point
    ) == (
        same,
        Point(time_s=1, value=2),
        Point(time_s=2, value=3),
    )
    with pytest.raises(ValueError, match="时间表元素必须"):
        _iron_helpers.history_tuple(["bad"], Point)

    _iron_helpers.check_ids("ids", (), allow_empty=True)
    _iron_helpers.check_ids("ids", [0, 2], allow_empty=False)
    with pytest.raises(ValueError, match="ids 不能为空"):
        _iron_helpers.check_ids("ids", (), allow_empty=False)
    with pytest.raises(ValueError, match="必须是整数元组/列表"):
        _iron_helpers.check_ids("ids", 1, allow_empty=True)
    with pytest.raises(ValueError, match="只能包含整数"):
        _iron_helpers.check_ids("ids", (1, True), allow_empty=False)
    with pytest.raises(ValueError, match="不能含负数"):
        _iron_helpers.check_ids("ids", (-1,), allow_empty=False)
    with pytest.raises(ValueError, match="不能重复"):
        _iron_helpers.check_ids("ids", (1, 1), allow_empty=False)
    assert _iron_helpers.check_int_ids is _iron_helpers.check_ids
    assert _iron_helpers.check_face_ids is _iron_helpers.check_ids

    _iron_helpers.validate_face_ids((1, 2), "faces", require_tuple=True)
    _iron_helpers.validate_face_ids([1, 2], "faces")
    with pytest.raises(ValueError, match="必须是非空整数元组"):
        _iron_helpers.validate_face_ids([1], "faces", require_tuple=True)
    with pytest.raises(ValueError, match="必须是非空整数元组"):
        _iron_helpers.validate_face_ids((), "faces", require_tuple=True)
    with pytest.raises(ValueError, match="必须非空且为非负整数"):
        _iron_helpers.validate_face_ids([], "faces")
    with pytest.raises(ValueError, match="必须非空且为非负整数"):
        _iron_helpers.validate_face_ids([1, -1], "faces")
    with pytest.raises(ValueError, match="不能重复"):
        _iron_helpers.validate_face_ids([1, 1], "faces")

    assert _iron_helpers.parse_quantity_string(" 4.8E-06 [m] ") == (4.8e-6, "m")
    assert _iron_helpers.parse_quantity_string("-6.9E-05 [m]") == (-6.9e-5, "m")
    assert _iron_helpers.parse_quantity_string("0. [Pa]") == (0.0, "Pa")
    with pytest.raises(TypeError, match="quantity text 必须是 str"):
        _iron_helpers.parse_quantity_string(1.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="无法解析带单位的 Mechanical 量"):
        _iron_helpers.parse_quantity_string("1.0")
    with pytest.raises(ValueError, match="无法解析带单位的 Mechanical 量"):
        _iron_helpers.parse_quantity_string("1.0 [m] extra")


# ---------------------------------------------------------------------------
# planning/_common 纯函数
# ---------------------------------------------------------------------------


def test_planning_material_label_variants() -> None:
    assert _common.material_label("my-case.v1", "Steel") == "Steel"
    assert _common.material_label("my-case.v1", " Steel ") == " Steel "
    assert (
        _common.material_label("my-case.v1", " Steel ", reject_unstripped=True)
        == "my_case_v1_mat1"
    )
    assert _common.material_label("my-case.v1", "45号钢") == "my_case_v1_mat1"
    assert _common.material_label("my-case.v1", "X" * 65) == "my_case_v1_mat1"
    assert (
        _common.material_label("my-case.v1", "X" * 64) == "X" * 64
    )
    assert (
        _common.material_label("-bad", None)
        == ("case__bad")[:59] + "_mat1"
    )
    assert (
        _common.material_label("c" * 64, None)
        == ("c" * 59) + "_mat1"
    )


def test_planning_prefix_face_and_load_helpers() -> None:
    assert (
        _common.default_result_prefix("my-case.01", "harmonic")
        == "harmonic_my_case_01"
    )
    assert _common.default_result_prefix("", "rv") == "rv_case"
    assert _common.default_result_prefix("x" * 100, "tr") == (
        "tr_" + "x" * 61
    )[:64]

    inventory = {
        "bodies": [
            {"index": 0, "faces": [{"id": 10}, {"id": 11}]},
            {"index": 1, "faces": [{"id": 20}]},
        ]
    }
    expected = {10: 0, 11: 0, 20: 1}
    assert _common.face_owner_indices(inventory) == expected
    assert _common.face_owner_indices(
        inventory, coerce_index_first=False
    ) == expected
    assert _common.face_owner_indices({}, missing_bodies_ok=True) == {}
    with pytest.raises(KeyError):
        _common.face_owner_indices({})
    assert _common.face_owner(inventory) == expected
    assert _common.face_owner({}, missing_bodies_ok=True) == {}
    with pytest.raises(KeyError):
        _common.face_owner({})
    tolerant = _common.face_owner(
        {
            "bodies": [
                None,
                {"index": 0, "faces": [None, {"id": "bad"}, {"id": 10}]},
            ]
        },
        tolerant=True,
    )
    assert tolerant == {10: 0}

    _common.assert_faces_on_active_bodies((10,), (0,), inventory, "sel")
    with pytest.raises(SelectionResolutionError, match="未激活实体上的面"):
        _common.assert_faces_on_active_bodies((20,), (0,), inventory, "sel")
    _common.assert_faces_on_active_bodies(
        (10,),
        (0,),
        {"bodies": [None, {"index": 0, "faces": [None, {"id": 10}]}]},
        "sel",
        tolerant=True,
    )

    class Gravity:
        def acceleration_vector_m_s2(self):
            return (0.0, 0.0, -9.8)

    setup = SimpleNamespace(
        gravity=Gravity(), forces=[1, 2], pressures=[1]
    )
    assert (
        _common.load_summary(setup)
        == "gravity=[0.0, 0.0, -9.8] m/s^2, forces=2, pressures=1"
    )
    assert (
        _common.load_summary(
            SimpleNamespace(gravity=None, forces=(), pressures=())
        )
        == "none"
    )


def test_planning_unsupported_case_fields_formats() -> None:
    case = SimpleNamespace(
        loads=[1, 2],
        gravity=object(),
        bolts=[1],
        thermal=object(),
        random_vibration=None,
        shock=None,
        coupling="cpl",
        harmonic_response=None,
        transient_structural=None,
        fatigue=None,
        topology_optimization=None,
        workflow=["w"],
        requested_metrics=["m"],
    )
    order = (
        "workflow",
        "loads",
        "gravity",
        "bolts",
        "thermal",
        "coupling",
        "requested_metrics",
    )
    assert _common.unsupported_case_fields(
        case, order=order, coupling="parens", workflow_text="wf"
    ) == [
        "wf",
        "loads(2)",
        "gravity",
        "bolts(1)",
        "thermal",
        "coupling('cpl')",
        "requested_metrics(1)",
    ]
    assert _common.unsupported_case_fields(
        case,
        order=("coupling",),
        coupling="equals",
    ) == ["coupling='cpl'"]
    assert _common.unsupported_case_fields(
        case, order=("coupling",), coupling="plain"
    ) == ["coupling"]
    with pytest.raises(ValueError, match="unknown coupling format"):
        _common.unsupported_case_fields(
            case, order=("coupling",), coupling="bad"
        )
    with pytest.raises(ValueError, match="unknown unsupported field key"):
        _common.unsupported_case_fields(case, order=("bogus",))


# ---------------------------------------------------------------------------
# ansys 旧私有符号兼容
# ---------------------------------------------------------------------------


def test_ansys_private_aliases_exist_and_match_behavior() -> None:
    for name in (
        "harmonic_response",
        "modal_random",
        "modal_shock",
        "prestressed_modal_harmonic",
        "prestressed_modal_random",
        "prestressed_modal_shock",
        "prestressed_modal_transient",
        "shared_model",
        "topology_static",
        "transient_structural",
    ):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._iron_number(2.5) == "2.5"

    for name in (
        "harmonic_response",
        "modal_random",
        "modal_shock",
        "prestressed_modal_shock",
        "shared_model",
        "thermal_structural",
        "thermal_transient_chain",
        "transient_structural",
        "transient_thermal",
    ):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._is_finite_number(1.5) is True
        assert mod._is_finite_number(True) is False
        assert mod._is_finite_number(float("nan")) is False

    for name in (
        "harmonic_response",
        "modal_random",
        "modal_shock",
        "transient_structural",
    ):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._is_int(2) is True
        assert mod._is_int(True) is False

    for name in (
        "fatigue_static",
        "mechanical_bolts",
        "mechanical_static_loads",
    ):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._finite_number(1.0) is True
        assert mod._finite_number(float("inf")) is False

    for name in (
        "thermal_structural",
        "thermal_transient_chain",
        "workbench_batch",
    ):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._iron_string("C:/x") == '"C:/x"'
        with pytest.raises(ValueError, match="批处理路径/模板必须为 ASCII"):
            mod._iron_string("中文")

    for name in ("modal_shock", "prestressed_modal_shock"):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._iron_path("C:/x") == '"C:/x"'
        with pytest.raises(ValueError, match="批处理路径必须为 ASCII"):
            mod._iron_path("中文")

    for name in ("shared_model", "thermal_transient_chain", "transient_thermal"):
        mod = _import(f"cae_auto.ansys.{name}")
        pts = [SimpleNamespace(time_s=0, value=1.0)]
        assert mod._history_lists(pts) == ([0.0], [1.0])

    for name in ("thermal_transient_chain", "transient_thermal"):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._history_tuple(None) == ()

    for name in ("shared_model", "thermal_static_chain", "thermal_transient_chain"):
        mod = _import(f"cae_auto.ansys.{name}")
        mod._check_int_ids("ids", (1,), allow_empty=False)
        with pytest.raises(ValueError, match="ids 不能为空"):
            mod._check_int_ids("ids", (), allow_empty=False)

    for name in ("mechanical_thermal", "thermal_structural", "transient_thermal"):
        mod = _import(f"cae_auto.ansys.{name}")
        mod._check_face_ids("ids", [1], allow_empty=False)
        with pytest.raises(ValueError, match="ids 不能重复"):
            mod._check_face_ids("ids", (1, 1), allow_empty=False)

    for name in ("mechanical_bolts", "mechanical_static_loads"):
        mod = _import(f"cae_auto.ansys.{name}")
        mod._validate_face_ids((1, 2), "faces")
        with pytest.raises(ValueError, match="faces 不能重复"):
            mod._validate_face_ids((1, 1), "faces")
    assert (
        _import("cae_auto.ansys.mechanical_bolts")._validate_face_ids.__name__
        == "_validate_face_ids"
    )
    with pytest.raises(ValueError, match="必须是非空整数元组"):
        _import("cae_auto.ansys.mechanical_bolts")._validate_face_ids(
            [1], "faces"
        )
    _import("cae_auto.ansys.mechanical_static_loads")._validate_face_ids(
        [1], "faces"
    )

    for name in ("modal_random", "thermal_structural"):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod.parse_quantity_string("4.8E-06 [m]") == (4.8e-6, "m")

    assert _import("cae_auto.ansys.thermal_static_chain")._finite(1.0) is True


def test_ansys_render_template_wrappers_preserve_messages() -> None:
    expected_missing = {
        "prestressed_modal_shock": "生成的脚本含未替换占位符",
        "shared_model": "渲染后仍残留未替换占位符",
        "thermal_static_chain": "渲染后仍残留未替换占位符",
        "thermal_structural": "渲染后仍残留未替换占位符",
        "thermal_transient_chain": "渲染后仍残留未替换占位符",
    }
    expected_ascii = {
        "prestressed_modal_shock": "生成的 Mechanical 脚本不是 ASCII",
        "shared_model": "生成的 shared_model Mechanical 脚本不是 ASCII",
        "thermal_static_chain": "生成的 Mechanical 脚本不是 ASCII",
        "thermal_structural": "生成的 Mechanical 脚本不是 ASCII",
        "thermal_transient_chain": "生成的纯热链 Mechanical 脚本不是 ASCII",
    }
    for name, missing in expected_missing.items():
        mod = _import(f"cae_auto.ansys.{name}")
        if name == "shared_model":
            assert mod._render_template("A=@A@", {"@A@": "1"}) == "A=1"
            assert mod._render_template("@ROUND_DIR@", {}) == "@ROUND_DIR@"
        else:
            assert mod._render_template("A=@A@", {"@A@": "1"}, ()) == "A=1"
        with pytest.raises(RuntimeError) as info:
            mod._render_template("@MISSING@", {}, ())
        assert missing in str(info.value)
        with pytest.raises(RuntimeError) as info:
            mod._render_template("中文", {}, ())
        assert expected_ascii[name] == str(info.value)


def test_ansys_python_literal_wrapper_differences_preserved() -> None:
    for name in (
        "prestressed_modal_transient",
        "shared_model",
        "transient_structural",
    ):
        mod = _import(f"cae_auto.ansys.{name}")
        assert mod._python_literal([1, "x", None, True]) == '[1, "x", None, True]'
    assert (
        _import("cae_auto.ansys.shared_model")._python_literal({"a": 1})
        == '{"a": 1}'
    )
    for name in ("prestressed_modal_transient", "transient_structural"):
        mod = _import(f"cae_auto.ansys.{name}")
        with pytest.raises(TypeError, match="unsupported literal type"):
            mod._python_literal({"a": 1})


# ---------------------------------------------------------------------------
# planning 旧私有符号兼容
# ---------------------------------------------------------------------------


def _fake_case(**updates):
    data = dict(
        case_id="my-case.v1",
        materials=[SimpleNamespace(grade="Steel")],
        loads=[],
        gravity=None,
        bolts=[],
        thermal=None,
        transient_thermal=None,
        random_vibration=None,
        shock=None,
        coupling=None,
        harmonic_response=None,
        transient_structural=None,
        fatigue=None,
        topology_optimization=None,
        workflow=None,
        requested_metrics=[],
        supports=[],
        selection_rules={},
    )
    data.update(updates)
    return SimpleNamespace(**data)


def test_planning_material_label_aliases_preserve_variants() -> None:
    for name in ("harmonic_resolver", "modal_random_resolver", "transient_resolver"):
        mod = _import(f"cae_auto.planning.{name}")
        case = _fake_case()
        assert mod._material_label(case, "Steel") == "Steel"
        assert mod._material_label(case, "45号钢") == "my_case_v1_mat1"
        assert mod._material_label(case, None) == "my_case_v1_mat1"
    for name in ("static_loads_resolver", "thermal_chain_resolver"):
        mod = _import(f"cae_auto.planning.{name}")
        assert mod._material_label(_fake_case(materials=[SimpleNamespace(grade="Steel")])) == "Steel"
        assert (
            mod._material_label(
                _fake_case(materials=[SimpleNamespace(grade=" Steel ")])
            )
            == " Steel "
        )
        assert (
            mod._material_label(
                _fake_case(materials=[SimpleNamespace(grade="45号钢")])
            )
            == "my_case_v1_mat1"
        )
    for name in ("shared_model_resolver", "transient_thermal_resolver"):
        mod = _import(f"cae_auto.planning.{name}")
        assert mod._material_label(_fake_case()) == "Steel"
        assert (
            mod._material_label(
                _fake_case(materials=[SimpleNamespace(grade=" Steel ")])
            )
            == "my_case_v1_mat1"
        )
    assert (
        _import("cae_auto.planning.static_resolver")._static_material_label(
            _fake_case(materials=[SimpleNamespace(grade=" Steel ")])
        )
        == " Steel "
    )


def test_planning_face_owner_aliases() -> None:
    inventory = {
        "bodies": [
            {"index": 0, "faces": [{"id": 10}]},
            {"index": 1, "faces": [{"id": 20}]},
        ]
    }
    expected = {10: 0, 20: 1}
    for name in (
        "harmonic_resolver",
        "modal_random_resolver",
        "prestressed_modal_harmonic_resolver",
        "prestressed_modal_resolver",
        "prestressed_modal_shock_resolver",
        "prestressed_modal_transient_resolver",
        "transient_resolver",
    ):
        mod = _import(f"cae_auto.planning.{name}")
        assert mod._face_owner_indices(inventory) == expected
        if name == "prestressed_modal_shock_resolver":
            assert mod._face_owner_indices({}) == {}
        else:
            with pytest.raises(KeyError):
                mod._face_owner_indices({})
    assert (
        _import("cae_auto.planning.modal_shock_resolver")._face_owners(inventory)
        == expected
    )
    for name in ("coupled_thermal_resolver", "thermal_chain_resolver"):
        mod = _import(f"cae_auto.planning.{name}")
        assert mod._face_owner(inventory) == expected
    coupled = _import("cae_auto.planning.coupled_thermal_resolver")
    thermal_chain = _import("cae_auto.planning.thermal_chain_resolver")
    shared = _import("cae_auto.planning.shared_model_resolver")
    with pytest.raises(KeyError):
        coupled._face_owner({})
    assert thermal_chain._face_owner({}) == {}
    assert shared._face_owner(
        {
            "bodies": [
                None,
                {"index": 0, "faces": [None, {"id": "bad"}, {"id": 10}]},
            ]
        }
    ) == {10: 0}
    assert _common.assert_faces_on_active(
        (10,),
        (0,),
        inventory,
        "sel",
        error_cls=SelectionResolutionError,
        owners=expected,
    ) is None
    with pytest.raises(SelectionResolutionError, match="未激活实体上的面/不存在的面"):
        _common.assert_faces_on_active(
            (20,),
            (0,),
            inventory,
            "sel",
            error_cls=SelectionResolutionError,
            owners=expected,
        )


def test_modal_shock_face_owners_preserve_key_first_edge_semantics() -> None:
    mod = _import("cae_auto.planning.modal_shock_resolver")
    # 旧 dict comprehension 在无 face 时不读取 body["index"]。
    assert mod._face_owners({"bodies": [{"faces": []}]}) == {}
    # 逐面 key 先于 value 求值：缺 index 时 bad face id 仍先抛 ValueError。
    with pytest.raises(ValueError, match="invalid literal for int"):
        mod._face_owners({"bodies": [{"faces": [{"id": "bad"}]}]})
    with pytest.raises(ValueError, match="bad2"):
        mod._face_owners(
            {"bodies": [{"index": "bad", "faces": [{"id": "bad2"}]}]}
        )
    assert mod._face_owners(
        {"bodies": [{"index": "2", "faces": [{"id": "10"}]}]}
    ) == {10: 2}


def test_planning_default_prefix_and_load_summary_aliases() -> None:
    for name, prefix in (
        ("harmonic_resolver", "harmonic"),
        ("modal_random_resolver", "rv"),
        ("transient_resolver", "tr"),
    ):
        mod = _import(f"cae_auto.planning.{name}")
        assert mod._default_result_prefix("my-case.01") == (
            f"{prefix}_my_case_01"
        )

    for name in (
        "prestressed_modal_harmonic_resolver",
        "prestressed_modal_random_resolver",
        "prestressed_modal_resolver",
        "prestressed_modal_shock_resolver",
        "prestressed_modal_transient_resolver",
    ):
        mod = _import(f"cae_auto.planning.{name}")
        assert (
            mod._load_summary(
                SimpleNamespace(gravity=None, forces=(), pressures=())
            )
            == "none"
        )

    shared = _import("cae_auto.planning.shared_model_resolver")
    summary = shared._load_summary(
        SimpleNamespace(
            gravity=SimpleNamespace(
                acceleration_m_s2=-9.8,
                acceleration_vector_m_s2=lambda: (0.0, 0.0, -9.8),
            ),
            forces=[SimpleNamespace(face_ids=(1,), vector_N=(1.0, 2.0, 3.0))],
            pressures=[SimpleNamespace(face_ids=(2,), magnitude_Pa=5.0)],
        )
    )
    assert "gravity acceleration=-9.8 m/s² direction=[0.0, 0.0, -9.8]" in summary
    assert "forces=[faces=[1] vector_N=[1.0, 2.0, 3.0]]" in summary
    assert "pressures=[faces=[2] magnitude_Pa=5.0]" in summary
    assert "；" in summary


def test_planning_assert_faces_aliases() -> None:
    inventory = {
        "bodies": [
            {"index": 0, "faces": [{"id": 10}]},
            {"index": 1, "faces": [{"id": 20}]},
        ]
    }
    for name in (
        "static_loads_resolver",
        "static_resolver",
        "topology_resolver",
    ):
        mod = _import(f"cae_auto.planning.{name}")
        mod._assert_faces_on_active_bodies((10,), (0,), inventory, "sel")
        with pytest.raises(SelectionResolutionError, match="未激活实体上的面"):
            mod._assert_faces_on_active_bodies((20,), (0,), inventory, "sel")

    static_mod = _import("cae_auto.planning.static_resolver")
    static_mod._assert_faces_on_active_bodies(
        (10,),
        (0,),
        {"bodies": [None, {"index": 0, "faces": [None, {"id": 10}]}]},
        "sel",
    )
    shared_mod = _import("cae_auto.planning.shared_model_resolver")
    thermal_chain_mod = _import("cae_auto.planning.thermal_chain_resolver")
    for mod, error_cls in (
        (shared_mod, shared_mod.UnsupportedSharedModelScope),
        (thermal_chain_mod, SelectionResolutionError),
    ):
        mod._assert_faces_on_active((10,), (0,), inventory, "sel")
        with pytest.raises(error_cls, match="未激活实体上的面/不存在的面"):
            mod._assert_faces_on_active((20,), (0,), inventory, "sel")


def test_planning_unsupported_fields_aliases_preserve_messages() -> None:
    harmonic = _import("cae_auto.planning.harmonic_resolver")
    case = _fake_case(
        harmonic_response=SimpleNamespace(method="msup"),
        coupling="cpl",
        workflow=[1, 2],
        requested_metrics=["m"],
    )
    assert harmonic._unsupported_fields(case) == [
        "coupling",
        "workflow(链式谐响应请走 workflow resolver)",
        "requested_metrics(1)",
    ]
    bad_method = _fake_case(
        harmonic_response=SimpleNamespace(method="direct")
    )
    assert harmonic._unsupported_fields(bad_method) == [
        "harmonic_response.method='direct'"
    ]

    transient = _import("cae_auto.planning.transient_resolver")
    assert transient._unsupported_fields(
        _fake_case(
            thermal=object(),
            coupling="cpl",
            workflow=[1],
            requested_metrics=["m"],
        )
    ) == [
        "thermal",
        "coupling('cpl')",
        "workflow",
        "requested_metrics(1)",
    ]
    thermal_chain = _import("cae_auto.planning.thermal_transient_chain_resolver")
    assert thermal_chain._unsupported_fields(
        _fake_case(coupling="cpl", requested_metrics=["m"])
    ) == ["coupling('cpl')", "requested_metrics(1)"]
    transient_thermal = _import("cae_auto.planning.transient_thermal_resolver")
    assert transient_thermal._unsupported_fields(
        _fake_case(coupling="cpl", workflow=[1])
    ) == ["coupling('cpl')", "workflow"]

    fatigue_mod = _import("cae_auto.planning.fatigue_resolver")
    fatigue = SimpleNamespace(
        loading_type="history",
        exposure_duration_s=1.0,
        frequency_selection="single",
        spectral_method="steinberg",
    )
    out = fatigue_mod._unsupported_fields(
        _fake_case(
            workflow=[1, 2],
            coupling="cpl",
            requested_metrics=["m"],
        ),
        fatigue,
    )
    assert out == [
        "workflow(2 steps; 单组 static->fatigue resolver 不解析 workflow)",
        "coupling='cpl'",
        "requested_metrics(1)",
        "fatigue.loading_type=history（Static upstream 没有载荷历程/HistoryDataLocation 输入）",
        "fatigue.exposure_duration_s=1.0（静态载荷没有频率/暴露时长基准，仅振动疲劳使用）",
        "fatigue.frequency_selection='single'（仅振动疲劳使用）",
        "fatigue.spectral_method='steinberg'（仅振动疲劳使用）",
    ]

    modal_random = _import("cae_auto.planning.modal_random_resolver")
    rv_case = _fake_case(
        random_vibration=SimpleNamespace(damping_ratio=None)
    )
    assert modal_random._unsupported_fields(rv_case) == []
    rv_damped = _fake_case(
        random_vibration=SimpleNamespace(damping_ratio=0.02)
    )
    assert modal_random._unsupported_fields(rv_damped) == [
        "random_vibration.damping_ratio=0.02（模板默认 0.01，尚未参数化）"
    ]


# ---------------------------------------------------------------------------
# monkeypatch 兼容抽查
# ---------------------------------------------------------------------------


def test_ansys_monkeypatch_call_sites(monkeypatch) -> None:
    thermal_structural = _import("cae_auto.ansys.thermal_structural")
    monkeypatch.setattr(
        thermal_structural, "_render_template", lambda *a, **k: "PATCHED"
    )
    assert thermal_structural.render_thermal_structural_readback() == "PATCHED"

    modal_random = _import("cae_auto.ansys.modal_random")
    monkeypatch.setattr(
        modal_random, "_is_finite_number", lambda value: False
    )
    with pytest.raises(ValueError, match="frequency_hz"):
        modal_random.PSDPoint(frequency_hz=1.0, level_g2_per_hz=1.0)

    fatigue = _import("cae_auto.ansys.fatigue_static")
    monkeypatch.setattr(fatigue, "_finite_number", lambda value: False)
    with pytest.raises(ValueError, match="stress_amplitude_Pa"):
        fatigue.FatigueSnPoint(
            stress_amplitude_Pa=1.0, cycles=1.0
        ).validate()

    workbench_batch = _import("cae_auto.ansys.workbench_batch")
    monkeypatch.setattr(
        workbench_batch, "_iron_string", lambda value: '"PATCHED"'
    )
    assert "PATCHED" in workbench_batch.render_unit_sync_script("C:/tmp/run")

    transient_thermal = _import("cae_auto.ansys.transient_thermal")
    monkeypatch.setattr(transient_thermal, "_history_tuple", lambda points: ())
    setup = transient_thermal.TransientThermalSetup(active_body_indices=(0,))
    assert setup.source_history == ()


def test_planning_monkeypatch_call_sites(monkeypatch) -> None:
    fixture_dir = ROOT / "cases" / "_benchmarks" / "cantilever_loads_case"
    case = load_case_file(fixture_dir / "case.yaml").case
    inventory = json.loads(
        (fixture_dir / "observed_inventory.json").read_text(encoding="utf-8")
    )
    static_loads = _import("cae_auto.planning.static_loads_resolver")
    calls = []
    monkeypatch.setattr(
        static_loads,
        "_assert_faces_on_active_bodies",
        lambda *args, **kwargs: calls.append(args),
    )
    monkeypatch.setattr(
        static_loads, "_material_label", lambda case: "PATCHED_MAT"
    )
    resolved = static_loads.build_static_loads_setup_from_case(
        case, inventory, element_size_mm=2.0
    )
    assert resolved.setup.material is not None
    assert resolved.setup.material.label == "PATCHED_MAT"
    assert calls

    rv_dir = ROOT / "cases" / "_benchmarks" / "rv_case"
    rv_case_model = load_case_file(rv_dir / "case.yaml").case
    rv_inventory = json.loads(
        (rv_dir / "observed_inventory.json").read_text(encoding="utf-8")
    )
    modal_random = _import("cae_auto.planning.modal_random_resolver")
    monkeypatch.setattr(
        modal_random,
        "_material_label",
        lambda case, grade: "PATCHED_RV_MAT",
    )
    monkeypatch.setattr(
        modal_random,
        "_default_result_prefix",
        lambda case_id: "PATCHED_PREFIX",
    )
    rv_resolved = modal_random.build_modal_random_setup_from_case(
        rv_case_model, rv_inventory, element_size_mm=2.0
    )
    assert rv_resolved.setup.material is not None
    assert rv_resolved.setup.material.label == "PATCHED_RV_MAT"
    assert rv_resolved.setup.result_prefix == "PATCHED_PREFIX"


def test_planning_unsupported_fields_reject_stray_transient_thermal() -> None:
    harmonic = _import("cae_auto.planning.harmonic_resolver")
    assert harmonic._unsupported_fields(
        _fake_case(
            harmonic_response=SimpleNamespace(method="msup"),
            transient_thermal=object(),
        )
    ) == ["transient_thermal"]

    transient = _import("cae_auto.planning.transient_resolver")
    assert transient._unsupported_fields(
        _fake_case(transient_thermal=object())
    ) == ["transient_thermal"]

    fatigue_mod = _import("cae_auto.planning.fatigue_resolver")
    fatigue = SimpleNamespace(
        loading_type="static",
        exposure_duration_s=None,
        frequency_selection=None,
        spectral_method=None,
    )
    assert fatigue_mod._unsupported_fields(
        _fake_case(transient_thermal=object()), fatigue
    ) == ["transient_thermal"]

    thermal_chain = _import("cae_auto.planning.thermal_chain_resolver")
    assert ("transient_thermal", "transient_thermal") in thermal_chain._UNSUPPORTED_FIELDS
    shared_model = _import("cae_auto.planning.shared_model_resolver")
    assert "transient_thermal" not in [
        attr for attr, _ in shared_model._UNSUPPORTED_FIELDS
    ]
