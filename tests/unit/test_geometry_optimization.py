from __future__ import annotations

import json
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
            return subprocess.CompletedProcess(command, 0, "", "")
        captured["command"] = command
        captured["kwargs"] = kwargs
        output.write_bytes(b"optimized")
        summary = {
            "status": "succeeded",
            "mode": "structural",
            "counts_before": {"solids": 1, "faces": 10},
            "counts_after": {"solids": 1, "faces": 6},
            "removed_feature_count": 2,
            "warnings": [],
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo.subprocess, "run", fake_run)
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
    assert kwargs["cwd"] == str(root.resolve())
    assert kwargs["timeout"] == 45
    assert kwargs["check"] is False
    env = kwargs["env"]
    assert str(root.resolve() / "src") in env["PYTHONPATH"]
    assert env["PYTHONUTF8"] == "1"
    assert outcome.mode == "structural"
    assert outcome.removed_feature_count == 2
    assert outcome.output == str(output.resolve())
    payload = outcome.to_dict()
    assert payload["status"] == "succeeded"
    assert payload["counts_after"]["faces"] == 6


def test_optimize_geometry_file_surfaces_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))
    model = tmp_path / "model.step"
    model.write_bytes(b"fake")

    def fake_fail(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 2, json.dumps({"status": "rejected", "error": "bad config"}), ""
        )

    monkeypatch.setattr(geo.subprocess, "run", fake_fail)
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

    monkeypatch.setattr(geo.subprocess, "run", fake_timeout)
    with pytest.raises(geo.GeometryOptimizationError, match="超时"):
        geo.optimize_geometry_file(model, tmp_path / "out.step", timeout_s=3)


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
            return subprocess.CompletedProcess(command, 0, "", "")
        captured["command"] = command
        return subprocess.CompletedProcess(command, 0, json.dumps({"counts": {"solids": 1}}), "")

    monkeypatch.setattr(geo.subprocess, "run", fake_run)
    payload = geo.inspect_geometry_file(model, timeout_s=12)
    assert payload["counts"]["solids"] == 1
    command = captured["command"]
    assert command[1:6] == ["-X", "utf8", "-m", "sim_geom_opt", "inspect"]

    def bad_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, json.dumps({"counts": {"solids": 0}}), "")

    monkeypatch.setattr(geo.subprocess, "run", bad_run)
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
            return subprocess.CompletedProcess(command, 0, "", "")
        captured["command"] = command
        out.write_bytes(b"assembled")
        return subprocess.CompletedProcess(command, 0, json.dumps(_valid_assembly_summary(out, parts)), "")

    monkeypatch.setattr(geo.subprocess, "run", fake_run)
    payload = geo.assemble_geometry_parts(parts, out, timeout_s=33)
    assert payload["status"] == "succeeded"
    assert payload["solid_count"] == 2
    assert [item["id"] for item in payload["parts"]] == ["cavity", "cover"]
    command = captured["command"]
    assert command[1:6] == ["-X", "utf8", "-m", "sim_geom_opt", "assemble"]
    assert "cavity=" + str(first.resolve()) in command
    assert "cover=" + str(second.resolve()) in command

    # 输出已存在：不启动子进程直接拒绝
    with pytest.raises(geo.GeometryOptimizationError, match="已存在"):
        geo.assemble_geometry_parts(parts, out)

    out2 = tmp_path / "final2.step"

    def wrong_count(command, **kwargs):
        out2.write_bytes(b"assembled")
        summary = _valid_assembly_summary(out2, parts)
        summary["solid_count"] = 1
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo.subprocess, "run", wrong_count)
    with pytest.raises(geo.GeometryOptimizationError, match="solid_count"):
        geo.assemble_geometry_parts(parts, out2)

    out3 = tmp_path / "final3.step"

    def wrong_order(command, **kwargs):
        out3.write_bytes(b"assembled")
        summary = _valid_assembly_summary(out3, parts)
        summary["parts"][1]["id"] = "wrong"
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo.subprocess, "run", wrong_order)
    with pytest.raises(geo.GeometryOptimizationError, match="声明顺序"):
        geo.assemble_geometry_parts(parts, out3)
