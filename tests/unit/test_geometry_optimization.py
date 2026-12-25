from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from cae_auto import geometry_optimization as geo
from cae_auto.cli import main as cli_main


def test_build_optimize_command_with_and_without_optionals(tmp_path: Path) -> None:
    cmd = geo.build_optimize_command(
        "py.exe",
        tmp_path / "in.step",
        tmp_path / "out.step",
        mode="thermal-steady",
        config_path=tmp_path / "cfg.yaml",
    )
    assert cmd[:6] == ["py.exe", "-X", "utf8", "-m", "sim_geom_opt", "optimize"]
    assert "--output" in cmd and str(tmp_path / "out.step") in cmd
    assert cmd[cmd.index("--mode") + 1] == "thermal-steady"
    assert cmd[cmd.index("--config") + 1] == str(tmp_path / "cfg.yaml")
    minimal = geo.build_optimize_command("py.exe", "a.step", "b.step")
    assert "--mode" not in minimal and "--config" not in minimal
    with pytest.raises(geo.GeometryOptimizationError, match="未知几何优化 mode"):
        geo.build_optimize_command("py.exe", "a.step", "b.step", mode="coupled")


def _fake_optimizer_tree(root: Path) -> tuple[Path, Path]:
    (root / "src" / "sim_geom_opt").mkdir(parents=True)
    (root / "src" / "sim_geom_opt" / "__main__.py").write_text("", encoding="utf-8")
    python_exe = root / "fake-python.exe"
    python_exe.write_bytes(b"not a real executable; subprocess is mocked")
    return root, python_exe


def test_resolve_optimizer_root_and_python_from_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    assert geo.resolve_optimizer_root() == root.resolve()
    assert geo.resolve_optimizer_python(root.resolve()) == python_exe.resolve()


def test_default_resolver_targets_embedded_subskill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SIM_GEOM_OPT_HOME", raising=False)
    expected = (
        Path(geo.__file__).resolve().parents[2] / "subskills" / "sim-geom-opt"
    )
    assert geo.resolve_optimizer_root() == expected.resolve()


def test_optimize_geometry_file_passes_isolated_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake step")
    cfg = tmp_path / "config.yaml"
    cfg.write_text("mode: structural\n", encoding="utf-8")
    output = tmp_path / "optimized.step"

    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        captured["command"] = command
        captured["kwargs"] = kwargs
        output_arg = Path(command[command.index("--output") + 1])
        captured["output_arg"] = output_arg
        output_arg.write_bytes(b"optimized")
        summary = {
            "status": "succeeded",
            "mode": "structural",
            "output": str(output_arg),
            "counts_before": {"solids": 1, "faces": 10},
            "counts_after": {"solids": 1, "faces": 6},
            "removed_feature_count": 2,
            "warnings": [],
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    outcome = geo.optimize_geometry_file(
        model, output, mode="structural", config_path=cfg, timeout_s=45
    )
    command = captured["command"]
    kwargs = captured["kwargs"]
    assert isinstance(command, list)
    assert command[0] == str(python_exe.resolve())
    assert command[1:6] == ["-X", "utf8", "-m", "sim_geom_opt", "optimize"]
    assert command[command.index("--mode") + 1] == "structural"
    assert command[command.index("--config") + 1] == str(cfg.resolve())
    output_arg = captured["output_arg"]
    assert isinstance(output_arg, Path)
    assert output_arg != output.resolve()
    assert output_arg.parent == output.parent
    assert output_arg.name.endswith(".step")
    assert not output_arg.exists()
    assert output.read_bytes() == b"optimized"
    assert kwargs["cwd"] == str(root.resolve())
    assert kwargs["timeout"] == 45
    assert kwargs["check"] is False
    env = kwargs["env"]
    assert env["PYTHONPATH"] == str((root.resolve() / "src").resolve())
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONNOUSERSITE"] == "1"
    assert outcome.mode == "structural"
    assert outcome.removed_feature_count == 2
    assert outcome.output == str(output.resolve())
    payload = outcome.to_dict()
    assert payload["status"] == "succeeded"
    assert payload["counts_after"]["faces"] == 6
    assert payload["output"] == str(output.resolve())
    assert payload["summary"]["output"] == str(output.resolve())


def test_optimize_geometry_file_surfaces_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake")

    def fake_fail(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        return subprocess.CompletedProcess(
            command, 2, json.dumps({"status": "rejected", "error": "bad config"}), ""
        )

    monkeypatch.setattr(geo, "_run_subprocess", fake_fail)
    with pytest.raises(geo.GeometryOptimizationError, match="bad config"):
        geo.optimize_geometry_file(model, tmp_path / "out.step", mode="structural")


def test_optimize_geometry_file_surfaces_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake")

    def fake_timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(geo, "_run_subprocess", fake_timeout)
    with pytest.raises(geo.GeometryOptimizationError, match="超时"):
        geo.optimize_geometry_file(model, tmp_path / "out.step", timeout_s=3)


def test_subprocess_env_drops_dangerous_parent_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, _ = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("PYTHONPATH", "/parent/hijack")
    monkeypatch.setenv("PYTHONHOME", "/parent/python-home")
    monkeypatch.setenv("PYTHONSTARTUP", "/parent/startup.py")
    monkeypatch.setenv("ANSYS_252_DIR", "/ansys/252")
    monkeypatch.setenv("AWP_ROOT252", r"G:\Program Files\ANSYS Inc\v252")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/parent/lib")
    monkeypatch.setenv("VIRTUAL_ENV", "/parent/venv")
    monkeypatch.setenv("PYTHONNOUSERSITE", "0")
    env = geo._subprocess_env(root.resolve())
    for forbidden in (
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "ANSYS_252_DIR",
        "AWP_ROOT252",
        "LD_LIBRARY_PATH",
        "VIRTUAL_ENV",
    ):
        assert forbidden not in env
    assert env["PYTHONPATH"] == str((root.resolve() / "src").resolve())
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONNOUSERSITE"] == "1"
    assert "PATH" in env


def test_probe_optimizer_python_uses_isolated_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_exe = tmp_path / "fake-python.exe"
    python_exe.write_bytes(b"x")
    monkeypatch.setenv("PYTHONPATH", "/parent/hijack")
    monkeypatch.setenv("PYTHONHOME", "/parent/home")
    monkeypatch.setenv("ANSYS_252_DIR", "/ansys/252")
    captured: dict = {}

    def fake_run(command, **kwargs):
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, "/fake/prefix\n", "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    geo.probe_optimizer_python(python_exe, timeout_s=5)
    env = captured["kwargs"]["env"]
    assert "PYTHONPATH" not in env
    assert "PYTHONHOME" not in env
    assert "ANSYS_252_DIR" not in env
    assert env["PYTHONNOUSERSITE"] == "1"


@pytest.mark.parametrize(
    "failure",
    [
        "rc_nonzero",
        "invalid_json",
        "status_failed",
        "wrong_mode",
        "missing_output",
        "empty_output",
    ],
)
def test_optimize_failure_cleans_partial_and_keeps_target_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake")
    output = tmp_path / "optimized.step"

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        out_arg = Path(command[command.index("--output") + 1])
        if failure == "missing_output":
            return subprocess.CompletedProcess(command, 0, json.dumps({"status": "succeeded"}), "")
        out_arg.write_bytes(b"" if failure == "empty_output" else b"partial-bytes")
        if failure == "rc_nonzero":
            return subprocess.CompletedProcess(
                command, 2, json.dumps({"status": "rejected", "error": "boom"}), ""
            )
        if failure == "invalid_json":
            return subprocess.CompletedProcess(command, 0, "not json at all", "")
        summary = {
            "status": "failed" if failure == "status_failed" else "succeeded",
            "mode": "icepak" if failure == "wrong_mode" else "structural",
            "counts_before": {"solids": 1, "faces": 10},
            "counts_after": {"solids": 1, "faces": 8},
            "removed_feature_count": 1,
            "warnings": [],
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    with pytest.raises(geo.GeometryOptimizationError):
        geo.optimize_geometry_file(model, output, mode="structural")
    assert not output.exists()
    assert [p.name for p in tmp_path.iterdir() if ".partial" in p.name] == []


def test_optimize_failure_never_removes_pre_existing_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake")
    output = tmp_path / "optimized.step"
    output.write_bytes(b"existing-valid-output")

    def fail_if_called(command, **kwargs):  # pragma: no cover - must not run
        raise AssertionError("subprocess must not be launched when target exists")

    monkeypatch.setattr(geo, "_run_subprocess", fail_if_called)
    with pytest.raises(geo.GeometryOptimizationError, match="已存在"):
        geo.optimize_geometry_file(model, output)
    assert output.read_bytes() == b"existing-valid-output"


def test_cli_help_keeps_existing_commands_and_adds_geometry(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        cli_main(["--help"])
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    for command in ("plan", "inventory", "run-case", "optimize-geometry"):
        assert command in help_text


def test_cli_optimize_geometry_branch_delegates_without_loading_solver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    model = tmp_path / "model.step"
    model.write_bytes(b"fake")
    output = tmp_path / "out.step"
    fake_outcome = geo.GeometryOptimizationOutcome(
        output=str(output),
        mode="icepak",
        counts_before={"solids": 1, "faces": 11},
        counts_after={"solids": 1, "faces": 11},
        removed_feature_count=0,
        warnings=("kept",),
        optimizer_root="fake-root",
        summary={"status": "succeeded"},
    )
    called: dict[str, object] = {}

    def fake_optimize(model_path, output_path, **kwargs):
        called["args"] = (model_path, output_path, kwargs)
        return fake_outcome

    monkeypatch.setattr(geo, "optimize_geometry_file", fake_optimize)
    code = cli_main(
        [
            "optimize-geometry",
            str(model),
            "--mode",
            "icepak",
            "--output",
            str(output),
            "--config",
            str(tmp_path / "cfg.yaml"),
        ]
    )
    assert code == 0
    assert called["args"][0] == str(model)
    assert called["args"][1] == str(output)
    kwargs = called["args"][2]
    assert kwargs["mode"] == "icepak"
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "succeeded"
    assert payload["mode"] == "icepak"


def test_build_inspect_and_assemble_commands(tmp_path: Path) -> None:
    model = tmp_path / "part.step"
    inspect_cmd = geo.build_inspect_command("py.exe", model)
    assert inspect_cmd == ["py.exe", "-X", "utf8", "-m", "sim_geom_opt", "inspect", str(model)]

    out = tmp_path / "final.step"
    parts = [("cavity", tmp_path / "a.step"), ("cover", tmp_path / "b.step")]
    cmd = geo.build_assemble_command("py.exe", parts, out)
    assert cmd[:6] == ["py.exe", "-X", "utf8", "-m", "sim_geom_opt", "assemble"]
    assert cmd[cmd.index("--output") + 1] == str(out)
    part_args = [cmd[i + 1] for i, item in enumerate(cmd) if item == "--part"]
    assert part_args == [f"cavity={tmp_path / 'a.step'}", f"cover={tmp_path / 'b.step'}"]
    with pytest.raises(geo.GeometryOptimizationError, match="至少需要"):
        geo.build_assemble_command("py.exe", [], out)
    with pytest.raises(geo.GeometryOptimizationError, match="不能重复"):
        geo.build_assemble_command("py.exe", [("a", tmp_path / "x"), ("a", tmp_path / "y")], out)


def test_inspect_geometry_file_validates_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "part.step"
    model.write_bytes(b"fake")
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0, json.dumps({"counts": {"solids": 1}}), "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    payload = geo.inspect_geometry_file(model, timeout_s=12)
    assert payload["counts"]["solids"] == 1
    command = captured["command"]
    assert command[1:6] == ["-X", "utf8", "-m", "sim_geom_opt", "inspect"]

    def bad_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        return subprocess.CompletedProcess(command, 0, json.dumps({"counts": {"solids": 0}}), "")

    monkeypatch.setattr(geo, "_run_subprocess", bad_run)
    with pytest.raises(geo.GeometryOptimizationError, match="counts.solids"):
        geo.inspect_geometry_file(model)


def _valid_assembly_summary(out: Path, parts: list[tuple[str, Path]]) -> dict:
    return {
        "status": "succeeded",
        "output": str(out.resolve()),
        "solid_count": len(parts),
        "parts": [
            {
                "id": label,
                "input": str(path.resolve()),
                "solid_index": index,
                "volume_raw": 100.0 + index,
                "bbox_raw": {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
                "face_count": 10 + index,
                "vertex_count": 8 + index,
            }
            for index, (label, path) in enumerate(parts)
        ],
    }


def test_assemble_geometry_parts_accepts_and_validates_payload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    first = tmp_path / "a.step"
    second = tmp_path / "b.step"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    out = tmp_path / "final.step"
    parts = [("cavity", first), ("cover", second)]
    captured: dict[str, object] = {}

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        captured["command"] = command
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"assembled")
        return subprocess.CompletedProcess(
            command, 0, json.dumps(_valid_assembly_summary(partial, parts)), ""
        )

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    payload = geo.assemble_geometry_parts(parts, out, timeout_s=33)
    assert payload["status"] == "succeeded"
    assert payload["solid_count"] == 2
    assert [item["id"] for item in payload["parts"]] == ["cavity", "cover"]
    assert payload["output"] == str(out.resolve())
    assert out.read_bytes() == b"assembled"
    command = captured["command"]
    assert command[1:6] == ["-X", "utf8", "-m", "sim_geom_opt", "assemble"]
    assert "cavity=" + str(first.resolve()) in command
    assert "cover=" + str(second.resolve()) in command
    passed_output = Path(command[command.index("--output") + 1])
    assert passed_output != out.resolve()
    assert passed_output.parent == out.parent
    assert not passed_output.exists()

    # 输出已存在：不启动子进程直接拒绝，已有文件保持不变
    with pytest.raises(geo.GeometryOptimizationError, match="已存在"):
        geo.assemble_geometry_parts(parts, out)
    assert out.read_bytes() == b"assembled"

    out2 = tmp_path / "final2.step"

    def wrong_count(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"assembled")
        summary = _valid_assembly_summary(partial, parts)
        summary["solid_count"] = 1
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", wrong_count)
    with pytest.raises(geo.GeometryOptimizationError, match="solid_count"):
        geo.assemble_geometry_parts(parts, out2)
    assert not out2.exists()
    assert [p.name for p in tmp_path.iterdir() if ".partial" in p.name] == []

    out3 = tmp_path / "final3.step"

    def wrong_order(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"assembled")
        summary = _valid_assembly_summary(partial, parts)
        summary["parts"][1]["id"] = "wrong"
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", wrong_order)
    with pytest.raises(geo.GeometryOptimizationError, match="不在请求子零件"):
        geo.assemble_geometry_parts(parts, out3)
    assert not out3.exists()
    assert [p.name for p in tmp_path.iterdir() if ".partial" in p.name] == []

    out4 = tmp_path / "final4.step"

    def rc_failure_after_write(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"half-written")
        return subprocess.CompletedProcess(
            command, 3, json.dumps({"status": "rejected", "error": "assemble died"}), ""
        )

    monkeypatch.setattr(geo, "_run_subprocess", rc_failure_after_write)
    with pytest.raises(geo.GeometryOptimizationError, match="assemble died"):
        geo.assemble_geometry_parts(parts, out4)
    assert not out4.exists()
    assert [p.name for p in tmp_path.iterdir() if ".partial" in p.name] == []


def test_optimize_geometry_file_accepts_partial_with_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake step")
    output = tmp_path / "optimized.step"

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"partial optimized")
        summary = {
            "status": "partial",
            "mode": "structural",
            "output": str(partial),
            "counts_before": {"solids": 1, "faces": 10},
            "counts_after": {"solids": 1, "faces": 8},
            "removed_feature_count": 2,
            "warnings": ["部分特征未处理"],
            "partial_reasons": ["iteration limit reached"],
            "completed": False,
        }
        return subprocess.CompletedProcess(command, 3, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    outcome = geo.optimize_geometry_file(model, output, mode="structural")
    assert outcome.status == "partial"
    assert outcome.partial_reasons == ("iteration limit reached",)
    assert output.read_bytes() == b"partial optimized"
    assert any("partial" in item for item in outcome.warnings)
    payload = outcome.to_dict()
    assert payload["status"] == "partial"
    assert payload["partial_reasons"] == ["iteration limit reached"]


def test_assemble_maps_parts_by_id_and_accepts_non_identity_solid_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    first = tmp_path / "a.step"
    second = tmp_path / "b.step"
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    out = tmp_path / "final.step"
    parts = [("cavity", first), ("cover", second)]

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"assembled")
        summary = _valid_assembly_summary(partial, parts)
        summary["parts"] = list(reversed(summary["parts"]))
        summary["parts"][0]["solid_index"] = 0  # cover
        summary["parts"][1]["solid_index"] = 1  # cavity
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    payload = geo.assemble_geometry_parts(parts, out)
    assert [item["id"] for item in payload["parts"]] == ["cavity", "cover"]
    assert {item["id"]: item["solid_index"] for item in payload["parts"]} == {
        "cavity": 1,
        "cover": 0,
    }

    out2 = tmp_path / "final_dup.step"

    def duplicate_solid_index(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"assembled")
        summary = _valid_assembly_summary(partial, parts)
        summary["parts"][1]["solid_index"] = summary["parts"][0]["solid_index"]
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", duplicate_solid_index)
    with pytest.raises(geo.GeometryOptimizationError, match="solid_index"):
        geo.assemble_geometry_parts(parts, out2)
    assert not out2.exists()
    assert [p.name for p in tmp_path.iterdir() if ".partial" in p.name] == []


def test_parse_subskill_json_supports_logs_last_object_and_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {"status": "succeeded", "mode": "structural"}
    mixed = "INFO starting optimizer\n" + json.dumps(payload) + "\nINFO done.\n"
    assert geo._parse_subskill_json(mixed, label="inspect") == payload
    assert geo._parse_subskill_json('{"a": 1}\n{"b": 2}\n') == {"b": 2}

    monkeypatch.setattr(geo, "_MAX_SUBSKILL_STDOUT_BYTES", 16)
    with pytest.raises(geo.GeometryOptimizationError, match="输出过大"):
        geo._parse_subskill_json(json.dumps(payload), label="inspect")


def test_inspect_subskill_accepts_logs_around_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "part.step"
    model.write_bytes(b"fake")

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        stdout = "INFO importing OCP\n" + json.dumps({"counts": {"solids": 1}}) + "\nINFO done\n"
        return subprocess.CompletedProcess(command, 0, stdout, "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    payload = geo.inspect_geometry_file(model)
    assert payload["counts"]["solids"] == 1


def test_probe_optimizer_python_verifies_venv_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setattr(
        geo,
        "_run_subprocess",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, "/system/python/prefix\n", ""
        ),
    )
    with pytest.raises(geo.GeometryOptimizationError, match="sys.prefix"):
        geo.probe_optimizer_python(python_exe, optimizer_root=root.resolve())

    expected = str((root.resolve() / ".venv"))
    monkeypatch.setattr(
        geo,
        "_run_subprocess",
        lambda command, **kwargs: subprocess.CompletedProcess(
            command, 0, expected + "\n", ""
        ),
    )
    assert geo.probe_optimizer_python(python_exe, optimizer_root=root.resolve()) == expected


def test_optimize_rejects_non_isolated_python_before_running_optimizer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake")
    output = tmp_path / "optimized.step"
    commands: list[list[str]] = []

    def wrong_prefix_run(command, **kwargs):
        commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, "C:/Python312\n", "")

    monkeypatch.setattr(geo, "_run_subprocess", wrong_prefix_run)
    with pytest.raises(geo.GeometryOptimizationError, match="sys.prefix"):
        geo.optimize_geometry_file(model, output)
    assert len(commands) == 1  # only the probe ran, optimizer never launched
    assert not output.exists()


def test_run_subprocess_timeout_uses_process_group_and_terminates_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed: list[object] = []
    captured: dict[str, object] = {}

    class FakePopen:
        pid = 4242
        returncode = None
        calls = 0

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired(["cmd"], timeout)
            return "", ""

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

    proc = FakePopen()

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return proc

    monkeypatch.setattr(geo.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(geo, "_terminate_process_tree", lambda process: killed.append(process))
    with pytest.raises(subprocess.TimeoutExpired):
        geo._run_subprocess(["cmd"], timeout=1, env={}, cwd=None)
    assert killed == [proc]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    if os.name == "nt":
        assert "creationflags" in kwargs
    else:
        assert kwargs["start_new_session"] is True


def test_terminate_process_tree_kills_group_and_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []

    class FakeProc:
        pid = 999
        killed = False
        waited = False

        def kill(self):
            self.killed = True

        def wait(self, timeout=None):
            self.waited = True
            return 0

    proc = FakeProc()
    if os.name == "nt":
        monkeypatch.setattr(
            geo.subprocess,
            "run",
            lambda command, **kwargs: events.append(list(command)),
        )
        geo._terminate_process_tree(proc)
        assert events
        command = events[0]
        assert isinstance(command, list)
        assert command[:2] == ["taskkill", "/F"]
        assert "999" in command
    else:
        monkeypatch.setattr(geo.os, "getpgid", lambda pid: 123)
        monkeypatch.setattr(
            geo.os, "killpg", lambda pgid, sig: events.append((pgid, sig))
        )
        geo._terminate_process_tree(proc)
        assert events and events[0][0] == 123
    assert proc.killed and proc.waited
