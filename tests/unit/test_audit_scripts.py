from __future__ import annotations

import copy
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import time
import types

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
CORE = SCRIPTS / "core"
if str(CORE) not in sys.path:
    sys.path.insert(0, str(CORE))


def _load_script(relative: str, name: str):
    path = SCRIPTS / relative
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def solver_lock_mod():
    return _load_script("core/solver_lock.py", "audit_solver_lock")


@pytest.fixture(scope="module")
def probe_env_mod():
    try:
        return _load_script("core/probe_env.py", "audit_probe_env")
    except ModuleNotFoundError as exc:  # winreg 仅 Windows 可用
        pytest.skip(f"probe_env 依赖 Windows 模块: {exc}")


@pytest.fixture(scope="module")
def config_loader_mod():
    return _load_script("core/config_loader.py", "audit_config_loader")


@pytest.fixture(scope="module")
def geo_check_mod():
    return _load_script("core/geo_check.py", "audit_geo_check")


@pytest.fixture(scope="module")
def logging_setup_mod():
    return _load_script("core/logging_setup.py", "audit_logging_setup")


@pytest.fixture(scope="module")
def units_mod():
    return _load_script("core/units.py", "audit_units")


@pytest.fixture(scope="module")
def smoke_mech_mod():
    return _load_script("core/smoke_mech.py", "audit_smoke_mech")


@pytest.fixture(scope="module")
def smoke_mapdl_mod():
    return _load_script("mapdl/smoke_mapdl.py", "audit_smoke_mapdl")


@pytest.fixture(scope="module")
def probe_aedt_mod():
    return _load_script("icepak/probe_aedt.py", "audit_probe_aedt")


# --- P-01: solver_lock ---


def test_solver_lock_acquire_release_roundtrip(solver_lock_mod, tmp_path, monkeypatch):
    lock_path = tmp_path / "logs" / ".solver.lock"
    monkeypatch.setattr(solver_lock_mod, "LOCK_PATH", lock_path)
    lock = solver_lock_mod.SolverLock("holderA", timeout_s=1.0, poll_s=0.01)
    lock.acquire()
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    assert data["holder"] == "holderA"
    assert data["owner"]
    assert data["pid"] == os.getpid()
    assert data["acquired_at"]
    lock.release()
    assert not lock_path.exists()


def test_solver_lock_fresh_corrupt_lock_times_out_as_timeout_error(
    solver_lock_mod, tmp_path, monkeypatch
):
    lock_path = tmp_path / "logs" / ".solver.lock"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("{partial", encoding="utf-8")
    monkeypatch.setattr(solver_lock_mod, "LOCK_PATH", lock_path)
    lock = solver_lock_mod.SolverLock("B", timeout_s=0.05, poll_s=0.01)
    with pytest.raises(TimeoutError) as excinfo:
        lock.acquire()
    assert "不可解析" in str(excinfo.value) or "holder" in str(excinfo.value)
    assert lock_path.read_text(encoding="utf-8") == "{partial"


def test_solver_lock_fresh_valid_lock_not_stolen(solver_lock_mod, tmp_path, monkeypatch):
    lock_path = tmp_path / "logs" / ".solver.lock"
    lock_path.parent.mkdir(parents=True)
    other = json.dumps({"owner": "other-token", "holder": "other", "pid": 123})
    lock_path.write_text(other, encoding="utf-8")
    monkeypatch.setattr(solver_lock_mod, "LOCK_PATH", lock_path)
    lock = solver_lock_mod.SolverLock("B", timeout_s=0.05, poll_s=0.01, stale_after_s=3600)
    with pytest.raises(TimeoutError) as excinfo:
        lock.acquire()
    assert "other" in str(excinfo.value)
    assert lock_path.read_text(encoding="utf-8") == other


def test_solver_lock_reclaims_stale_lock(solver_lock_mod, tmp_path, monkeypatch):
    lock_path = tmp_path / "logs" / ".solver.lock"
    lock_path.parent.mkdir(parents=True)
    lock_path.write_text("", encoding="utf-8")  # 遗留空锁
    old = time.time() - 100
    os.utime(lock_path, (old, old))
    monkeypatch.setattr(solver_lock_mod, "LOCK_PATH", lock_path)
    lock = solver_lock_mod.SolverLock("C", timeout_s=1.0, poll_s=0.01, stale_after_s=5)
    lock.acquire()
    data = json.loads(lock_path.read_text(encoding="utf-8"))
    assert data["holder"] == "C"
    assert not (lock_path.with_name(lock_path.name + ".reclaim")).exists()
    lock.release()
    assert not lock_path.exists()


def test_solver_lock_release_does_not_delete_other_owner_lock(
    solver_lock_mod, tmp_path, monkeypatch
):
    lock_path = tmp_path / "logs" / ".solver.lock"
    monkeypatch.setattr(solver_lock_mod, "LOCK_PATH", lock_path)
    a = solver_lock_mod.SolverLock("A", timeout_s=1.0, poll_s=0.01)
    a.acquire()
    replacement = json.dumps({"owner": "someone-else", "holder": "B", "pid": 456})
    lock_path.write_text(replacement, encoding="utf-8")
    a.release()
    assert lock_path.read_text(encoding="utf-8") == replacement
    lock_path.unlink()


def test_solver_lock_release_tolerates_missing_or_corrupt_lock(
    solver_lock_mod, tmp_path, monkeypatch
):
    lock_path = tmp_path / "logs" / ".solver.lock"
    monkeypatch.setattr(solver_lock_mod, "LOCK_PATH", lock_path)
    lock = solver_lock_mod.SolverLock("A", timeout_s=1.0, poll_s=0.01)
    lock.acquire()
    lock_path.write_text("garbage", encoding="utf-8")
    lock.release()  # 不抛异常、不删不属于自己的内容
    assert lock_path.read_text(encoding="utf-8") == "garbage"
    lock_path.unlink()


# --- P-02: probe_env ---


def test_find_install_root_honors_ansys252_dir(probe_env_mod, tmp_path):
    ansys_dir = tmp_path / "ansys252"
    ansys_dir.mkdir()
    root, source = probe_env_mod.find_install_root({"ANSYS252_DIR": str(ansys_dir)})
    assert root == str(ansys_dir)
    assert source == "env:ANSYS252_DIR"
    awp = tmp_path / "awp"
    awp.mkdir()
    root2, source2 = probe_env_mod.find_install_root(
        {"ANSYS252_DIR": str(ansys_dir), "AWP_ROOT252": str(awp)}
    )
    assert root2 == str(awp)
    assert source2 == "env:AWP_ROOT252"


def test_lic_features_parse_flexlm_fields_and_enumerate_candidates(probe_env_mod, tmp_path):
    lic_dir = tmp_path / "lic"
    preferred = lic_dir / "license_files" / "ansyslmd.lic"
    preferred.parent.mkdir(parents=True)
    preferred.write_text(
        "FEATURE ansys ansyslmd 2025.1 31-dec-2026 10 ISSUER=\"ANSYS Inc\" ISSUED=01-jan-2025 \\\n"
        "  SIGN=\"ABC\"\n"
        "INCREMENT mech_1 ansyslmd 2025.1 31-dec-2026 1 ISSUER=ANSYS ISSUED=02-jan-2025\n"
        "FEATURE Icepak ansyslmd 2025.1 31-dec-2026 ISSUER=\"ANSYS Inc\"\n",
        encoding="utf-8",
    )
    alt = lic_dir / "other" / "extra.lic"
    alt.parent.mkdir(parents=True)
    alt.write_text("FEATURE fluent ansyslmd 2025.1 31-dec-2026 5\n", encoding="utf-8")

    out = probe_env_mod.check_lic_features({"ANSYSLIC_DIR": str(lic_dir)})
    assert out["lic_file"] == str(preferred)
    assert len(out["lic_candidates"]) == 2
    assert str(alt) in out["lic_candidates"]
    assert "vendor=ansyslmd" in out["features"]["ansys"]
    assert "ver=2025.1" in out["features"]["ansys"]
    assert "expires=31-dec-2026" in out["features"]["ansys"]
    assert "count=10" in out["features"]["ansys"]
    assert "count=?" in out["features"]["Icepak"]
    assert out["required"]["MAPDL"]["ansys"].startswith("OK")
    assert out["required"]["MAPDL"]["preppost"] == "缺失"
    assert "ANSYS Inc" in out["issuers"] and "ANSYS" in out["issuers"]
    assert "01-jan-2025" in out["issued"]

    nested_only = tmp_path / "lic_nested"
    (nested_only / "z").mkdir(parents=True)
    found = nested_only / "z" / "only.lic"
    found.write_text("FEATURE foo ansyslmd 2025.1 31-dec-2026 1\n", encoding="utf-8")
    out2 = probe_env_mod.check_lic_features({"ANSYSLIC_DIR": str(nested_only)})
    assert out2["lic_file"] == str(found)


def _base_report() -> dict:
    return {
        "install_root": {"path": "C:/ANSYS", "source": "env:AWP_ROOT252"},
        "executables": {"MAPDL": {"path": "x", "exists": True}},
        "license_server": {"port_1055": "OK: 本地 1055 有服务监听"},
        "lic_features": {
            "lic_file": "C:/x.lic",
            "required": {"MAPDL": {"ansys": "OK vendor=ansyslmd ver=2025.1"}},
        },
        "python": {"python": "3.11.9", "python_path": "python", "packages": {"ansys-mapdl-core": "0.1"}},
    }


def test_evaluate_report_flags_every_failure_class(probe_env_mod):
    good = _base_report()
    assert probe_env_mod.evaluate_report(good) == []

    cases = []
    missing_root = copy.deepcopy(good)
    missing_root["install_root"]["path"] = None
    cases.append(missing_root)
    missing_exe = copy.deepcopy(good)
    missing_exe["executables"]["MAPDL"]["exists"] = False
    cases.append(missing_exe)
    lic_fail = copy.deepcopy(good)
    lic_fail["license_server"]["port_1055"] = "FAIL: refused"
    cases.append(lic_fail)
    lic_file_fail = copy.deepcopy(good)
    lic_file_fail["lic_features"]["lic_file"] = "FAIL: 未找到"
    cases.append(lic_file_fail)
    feat_missing = copy.deepcopy(good)
    feat_missing["lic_features"]["required"]["MAPDL"]["preppost"] = "缺失"
    cases.append(feat_missing)
    pkg_missing = copy.deepcopy(good)
    pkg_missing["python"]["packages"]["ansys-mapdl-core"] = None
    cases.append(pkg_missing)
    for broken in cases:
        assert probe_env_mod.evaluate_report(broken)


def test_probe_env_main_exit_code_reflects_failures(
    probe_env_mod, tmp_path, monkeypatch, capsys
):
    good = _base_report()
    monkeypatch.setattr(probe_env_mod, "write_reports", lambda report: None)
    monkeypatch.setattr(probe_env_mod, "LOGS_DIR", tmp_path)
    monkeypatch.setattr(probe_env_mod, "check_env_vars", lambda: {})
    monkeypatch.setattr(probe_env_mod, "check_registry", lambda: {})
    monkeypatch.setattr(probe_env_mod, "find_install_root", lambda env: ("C:/ANSYS", "env:AWP_ROOT252"))
    monkeypatch.setattr(probe_env_mod, "check_exes", lambda root, parent: good["executables"])
    monkeypatch.setattr(probe_env_mod, "check_license_server", lambda: good["license_server"])
    monkeypatch.setattr(probe_env_mod, "check_lic_features", lambda env: good["lic_features"])
    monkeypatch.setattr(probe_env_mod, "check_python_and_packages", lambda: good["python"])
    assert probe_env_mod.main() == 0
    capsys.readouterr()

    monkeypatch.setattr(
        probe_env_mod,
        "check_python_and_packages",
        lambda: {"python": "3.11", "python_path": "python", "packages": {"ansys-mapdl-core": None}},
    )
    assert probe_env_mod.main() != 0
    output = capsys.readouterr().out
    assert "ansys-mapdl-core" in output and "[FAIL]" in output


# --- P-03: config_loader ---


def test_config_loader_resolves_relative_step_against_config_dir(
    config_loader_mod, tmp_path, monkeypatch
):
    cfg_dir = tmp_path / "configs"
    cfg_dir.mkdir()
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    (model_dir / "part.step").write_text("dummy", encoding="utf-8")
    cfg = cfg_dir / "case.yaml"
    cfg.write_text(
        "module: mapdl_steady_struct\n"
        "geometry:\n  step_file: ../models/part.step\n"
        "mesh: {}\nmaterials: {}\nboundary_conditions: {}\nsolver: {}\noutputs: {}\n",
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    loaded = config_loader_mod.load_config(cfg)
    assert loaded["geometry"]["step_file"] == "../models/part.step"

    missing = cfg_dir / "missing.yaml"
    missing.write_text(
        "module: mapdl_steady_struct\n"
        "geometry:\n  step_file: ../models/nope.step\n"
        "mesh: {}\nmaterials: {}\nboundary_conditions: {}\nsolver: {}\noutputs: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError):
        config_loader_mod.load_config(missing)


@pytest.mark.parametrize("geometry_value", ['"just-a-string"', "[1, 2]", "null"])
def test_config_loader_rejects_non_mapping_geometry(
    config_loader_mod, tmp_path, geometry_value: str
):
    cfg = tmp_path / "bad.yaml"
    cfg.write_text(
        "module: mapdl_steady_struct\n"
        f"geometry: {geometry_value}\n"
        "mesh: {}\nmaterials: {}\nboundary_conditions: {}\nsolver: {}\noutputs: {}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="geometry"):
        config_loader_mod.load_config(cfg)


# --- P-04: geo_check ---


_SAMPLE_STEP = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('test model'),'2;1');
FILE_NAME('part.v2.step','2026-01-01T00:00:00',(''),(''),'','','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));
ENDSEC;
DATA;
#1=CARTESIAN_POINT('',(0.,0.,0.));
#2=CARTESIAN_POINT('',(10.,0.,0.));
#3=CARTESIAN_POINT('',(0.,0.,30.));
#4=CARTESIAN_POINT('',(999.,999.,999.));
#10=VERTEX_POINT('',#1);
#11=VERTEX_POINT('',#2);
#12=VERTEX_POINT('',#20);
#20=CARTESIAN_POINT('',(0.,20.,0.));
#13=VERTEX_POINT('',#3);
#30=CYLINDRICAL_SURFACE('',#29,2.5);
#31=ADVANCED_FACE('',(#29),#30,.T.);
#40=MANIFOLD_SOLID_BREP('',#39);
#50=(LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.));
ENDSEC;
END-ISO-10303-21;
"""


def test_geo_check_bbox_uses_vertex_points_only(geo_check_mod):
    facts = geo_check_mod.parse_step(_SAMPLE_STEP)
    assert set(facts["points"]) == {(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 0.0, 30.0), (0.0, 20.0, 0.0)}
    assert (999.0, 999.0, 999.0) not in facts["points"]
    assert facts["unit"] == "mm"
    res = geo_check_mod.analyze(facts, 1.5, 0.25)
    assert res["bbox"]["dims_mm"] == pytest.approx([10.0, 20.0, 30.0])
    titles = " ".join(item["title"] for item in res["checks"])
    assert "异常大" not in titles and "异常小" not in titles


@pytest.mark.parametrize("bad", ["-1", "nan", "inf", "-inf"])
def test_geo_check_argparse_rejects_negative_or_nonfinite_tolerances(geo_check_mod, bad):
    with pytest.raises(SystemExit):
        geo_check_mod.build_parser().parse_args(["--step", "x.step", "--fillet-r", bad])
    with pytest.raises(SystemExit):
        geo_check_mod.build_parser().parse_args(["--step", "x.step", "--dia-tol", bad])
    args = geo_check_mod.build_parser().parse_args(["--step", "x.step", "--fillet-r", "0"])
    assert args.fillet_r == 0.0 and args.dia_tol == 0.25


def test_geo_check_report_paths_preserve_dotted_names(geo_check_mod, tmp_path):
    log_path = tmp_path / "geo_check_part.v2_20261219_093000_123.log"
    json_path, md_path = geo_check_mod.report_paths(log_path)
    assert json_path.name == "geo_check_part.v2_20261219_093000_123.json"
    assert md_path.name == "geo_check_part.v2_20261219_093000_123.md"
    assert json_path.parent == tmp_path and md_path.parent == tmp_path


# --- P-05: logging_setup ---


def test_logging_setup_sanitizes_paths_and_closes_old_handlers(logging_setup_mod, tmp_path):
    stage_logger = logging_setup_mod.setup("../evil/stage", "../../run name", logs_root=tmp_path)
    path1 = Path(stage_logger.path)
    assert path1.exists()
    assert tmp_path in path1.parents
    assert path1.parent.parent == tmp_path
    assert ".." not in path1.parent.name and ".." not in path1.name
    assert path1.parent.name == logging_setup_mod._sanitize_component("../evil/stage")
    assert path1.name.startswith(logging_setup_mod._sanitize_component("../../run name") + "_")
    file_handlers = [h for h in stage_logger.handlers if isinstance(h, logging.FileHandler)]
    assert len(file_handlers) == 1
    old_handler = file_handlers[0]
    assert old_handler.stream is not None

    stage_logger2 = logging_setup_mod.setup("../evil/stage", "../../run name", logs_root=tmp_path)
    assert old_handler.stream is None
    logger_key = f"{logging_setup_mod._sanitize_component('../evil/stage')}." \
                 f"{logging_setup_mod._sanitize_component('../../run name')}"
    assert logger_key == stage_logger2.name
    for lg in {stage_logger, stage_logger2}:
        for handler in list(lg.handlers):
            lg.removeHandler(handler)
            handler.close()


def test_sanitize_component_blocks_traversal(logging_setup_mod):
    cleaned = logging_setup_mod._sanitize_component("..\\..\\evil/name")
    assert "/" not in cleaned and "\\" not in cleaned and ".." not in cleaned
    assert logging_setup_mod._sanitize_component("../..") not in ("", ".", "..")


# --- P-06: units ---


def test_units_reject_bool_non_numeric_strings_and_nonfinite(units_mod):
    for bad in (True, False, "10", None, float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            units_mod.length_m_to_mm(bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            units_mod.modulus_pa_to_mpa(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        units_mod.specific_heat_j_kgk(1e308)  # 换算结果溢出为 inf
    assert units_mod.length_m_to_mm(0.1) == pytest.approx(100.0)
    assert all(units_mod.self_test())


# --- P-07: probe_aedt ---


class _FakeLog:
    def __init__(self):
        self.info_msgs: list[str] = []
        self.detail_msgs: list[str] = []
        self.path = "fake_probe_aedt.log"

    def info(self, msg: str) -> None:
        self.info_msgs.append(msg)

    def detail(self, msg: str) -> None:
        self.detail_msgs.append(msg)


class _FakeLock:
    instances: list["_FakeLock"] = []

    def __init__(self, holder: str, timeout_s: float = 600.0, **kwargs):
        self.holder = holder
        self.acquired = False
        self.released = False
        _FakeLock.instances.append(self)

    def acquire(self) -> None:
        self.acquired = True

    def release(self) -> None:
        self.released = True


class _FakePath:
    def __init__(self, value: str):
        self.value = value

    def is_file(self) -> bool:
        return True


def _install_fake_aedt(monkeypatch, *, version_error=None, release_error=None):
    state = {"released": 0}

    class _ODesktop:
        def GetVersion(self):
            if version_error is not None:
                raise version_error
            return "2025.2"

    class _Icepak:
        def __init__(self, *args, **kwargs):
            self.odesktop = _ODesktop()

        def release_desktop(self, *args, **kwargs):
            state["released"] += 1
            if release_error is not None:
                raise release_error

    core = types.ModuleType("ansys.aedt.core")
    core.__version__ = "0.0.0-test"
    core.Icepak = _Icepak  # type: ignore[attr-defined]
    aedt = types.ModuleType("ansys.aedt")
    aedt.core = core  # type: ignore[attr-defined]
    ansys = types.ModuleType("ansys")
    ansys.aedt = aedt  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ansys", ansys)
    monkeypatch.setitem(sys.modules, "ansys.aedt", aedt)
    monkeypatch.setitem(sys.modules, "ansys.aedt.core", core)
    return state


def test_probe_aedt_releases_desktop_in_finally_when_version_read_fails(
    probe_aedt_mod, monkeypatch
):
    log = _FakeLog()
    _FakeLock.instances.clear()
    state = _install_fake_aedt(monkeypatch, version_error=RuntimeError("version boom"))
    monkeypatch.setattr(probe_aedt_mod, "setup", lambda *a, **k: log)
    monkeypatch.setattr(probe_aedt_mod, "SolverLock", _FakeLock)
    monkeypatch.setattr(probe_aedt_mod, "Path", _FakePath)
    assert probe_aedt_mod.main() == 1
    assert state["released"] == 1
    assert _FakeLock.instances and _FakeLock.instances[0].acquired
    assert _FakeLock.instances[0].released is True
    joined = "\n".join(log.info_msgs)
    assert "checkout/启动失败" in joined
    assert "release_desktop 释放 AEDT 桌面失败" not in joined


def test_probe_aedt_reports_release_failure_separately(probe_aedt_mod, monkeypatch):
    log = _FakeLog()
    _FakeLock.instances.clear()
    state = _install_fake_aedt(monkeypatch, release_error=RuntimeError("release boom"))
    monkeypatch.setattr(probe_aedt_mod, "setup", lambda *a, **k: log)
    monkeypatch.setattr(probe_aedt_mod, "SolverLock", _FakeLock)
    monkeypatch.setattr(probe_aedt_mod, "Path", _FakePath)
    assert probe_aedt_mod.main() == 1
    assert state["released"] == 1
    joined = "\n".join(log.info_msgs)
    assert "release_desktop 释放 AEDT 桌面失败" in joined
    assert "checkout/启动失败" not in joined
    assert _FakeLock.instances[0].released is True


def test_probe_aedt_success_path(probe_aedt_mod, monkeypatch):
    log = _FakeLog()
    _FakeLock.instances.clear()
    state = _install_fake_aedt(monkeypatch)
    monkeypatch.setattr(probe_aedt_mod, "setup", lambda *a, **k: log)
    monkeypatch.setattr(probe_aedt_mod, "SolverLock", _FakeLock)
    monkeypatch.setattr(probe_aedt_mod, "Path", _FakePath)
    assert probe_aedt_mod.main() == 0
    assert state["released"] == 1
    assert any("OK: AEDT 启动并 checkout 成功" in msg for msg in log.info_msgs)


# --- P-09: smoke_mech sentinel ---


@pytest.mark.parametrize(
    "value, expected",
    [
        ("MECH-SMOKE-OK 3.11.9", True),
        ("  MECH-SMOKE-OK 3.10.2\n", True),
        ("MECH-SMOKE-OK", False),
        ("MECH-SMOKE-OK abc", False),
        ("prefix MECH-SMOKE-OK 3.11.9", False),
        ("Traceback: 'MECH-SMOKE-OK ' + __import__('sys')", False),
        ("MECH-SMOKE-OK 3.11.9 extra", False),
        (None, False),
    ],
)
def test_smoke_mech_sentinel_exact_token(smoke_mech_mod, value, expected):
    assert smoke_mech_mod.is_valid_sentinel(value) is expected


# --- H-12: smoke_mapdl ---


def test_smoke_mapdl_resolves_executable_from_env(monkeypatch, tmp_path, smoke_mapdl_mod):
    root = tmp_path / "ANSYS252_ROOT"
    exe = root / "ansys" / "bin" / "winx64" / "ANSYS252.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"fake")
    assert smoke_mapdl_mod.resolve_mapdl_executable({"ANSYS252_DIR": str(root)}) == exe
    other = tmp_path / "AWP"
    other_exe = other / "ansys" / "bin" / "winx64" / "ANSYS252.exe"
    other_exe.parent.mkdir(parents=True)
    other_exe.write_bytes(b"fake")
    assert (
        smoke_mapdl_mod.resolve_mapdl_executable(
            {"AWP_ROOT252": str(other), "ANSYS252_DIR": str(root)}
        )
        == other_exe
    )
    monkeypatch.setattr(smoke_mapdl_mod, "DEFAULT_AWP_ROOT", tmp_path / "missing_default")
    with pytest.raises(RuntimeError, match="ANSYS252"):
        smoke_mapdl_mod.resolve_mapdl_executable({"ANSYS252_DIR": str(tmp_path / "absent")})


def test_smoke_mapdl_validates_solver_outputs_and_results(smoke_mapdl_mod):
    with pytest.raises(RuntimeError, match="未找到非空"):
        smoke_mapdl_mod.validate_solver_outputs({})
    with pytest.raises(RuntimeError, match="VERIFICATION RUN"):
        smoke_mapdl_mod.validate_solver_outputs({"file.out": "*** VERIFICATION RUN ***"})
    smoke_mapdl_mod.validate_solver_outputs({"file.out": "SOLVED OK"})
    smoke_mapdl_mod.validate_smoke_result(0.123, 45.6)
    for umax, smax in ((0.0, 45.6), (float("nan"), 45.6), (0.1, float("inf")), (-1.0, 1.0)):
        with pytest.raises(RuntimeError):
            smoke_mapdl_mod.validate_smoke_result(umax, smax)


def test_smoke_mapdl_selection_count_guard(smoke_mapdl_mod):
    class _Mapdl:
        def __init__(self, count):
            self.count = count

        def get_value(self, *args):
            return self.count

    assert smoke_mapdl_mod._require_selected_nodes(_Mapdl(12), "加载面 X=100 ") == 12
    with pytest.raises(RuntimeError, match="选择集为空"):
        smoke_mapdl_mod._require_selected_nodes(_Mapdl(0), "加载面 X=100 ")
