"""E4 geometry venv resolution preserves symlinks and probes imports."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from cae_auto import geometry_optimization as geo


def _optimizer_with_venv(root: Path) -> Path:
    (root / "src" / "sim_geom_opt").mkdir(parents=True)
    (root / "src" / "sim_geom_opt" / "__main__.py").write_text("", encoding="utf-8")
    venv_python = root / ".venv" / "Scripts" / "python.exe"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_bytes(b"fake venv python")
    return venv_python


def test_resolve_optimizer_python_does_not_resolve_symlinked_venv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_root = tmp_path / "real_opt"
    venv_python = _optimizer_with_venv(real_root)
    link_root = tmp_path / "link_opt"
    try:
        os.symlink(real_root, link_root, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"directory symlink not available on this host: {exc}")
    monkeypatch.delenv("SIM_GEOM_OPT_PYTHON", raising=False)
    resolved = geo.resolve_optimizer_python(link_root)
    assert resolved == link_root.absolute() / ".venv" / "Scripts" / "python.exe"
    assert str(resolved).lower().startswith(str(link_root.absolute()).lower())
    # The resolved path still points at the venv executable through the link.
    assert resolved.is_file()
    assert resolved.samefile(venv_python)


def test_probe_optimizer_python_success_and_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_exe = tmp_path / "fake-python.exe"
    python_exe.write_bytes(b"x")
    captured: dict = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, "/fake/venv/prefix\n", "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    prefix = geo.probe_optimizer_python(python_exe, timeout_s=12)
    assert prefix == "/fake/venv/prefix"
    command = captured["command"]
    assert command[0] == str(python_exe)
    assert command[1] == "-c"
    assert "import sys, yaml, OCP" in command[2]
    assert captured["kwargs"]["timeout"] == 12.0


def test_probe_optimizer_python_reports_clear_import_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_exe = tmp_path / "venv" / "python.exe"
    python_exe.parent.mkdir(parents=True)
    python_exe.write_bytes(b"x")

    def failing_run(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            1,
            "",
            "ModuleNotFoundError: No module named 'OCP'",
        )

    monkeypatch.setattr(geo, "_run_subprocess", failing_run)
    with pytest.raises(geo.GeometryOptimizationError) as info:
        geo.probe_optimizer_python(python_exe)
    message = str(info.value)
    assert str(python_exe) in message
    assert "自检失败" in message
    assert "OCP" in message
    assert "PyYAML" in message


def test_probe_optimizer_python_reports_timeout_and_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_exe = tmp_path / "python.exe"
    python_exe.write_bytes(b"x")

    def timeout_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(geo, "_run_subprocess", timeout_run)
    with pytest.raises(geo.GeometryOptimizationError, match="超时"):
        geo.probe_optimizer_python(python_exe, timeout_s=1)

    def oserror_run(command, **kwargs):
        raise FileNotFoundError("no such executable")

    monkeypatch.setattr(geo, "_run_subprocess", oserror_run)
    with pytest.raises(geo.GeometryOptimizationError, match="无法启动"):
        geo.probe_optimizer_python(python_exe)


def test_optimize_runs_probe_before_actual_optimizer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "opt"
    _optimizer_with_venv(root)
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.delenv("SIM_GEOM_OPT_PYTHON", raising=False)
    model = tmp_path / "model.step"
    model.write_bytes(b"step")
    output = tmp_path / "out.step"
    commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        commands.append(list(command))
        if len(command) >= 2 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv") + "\n", "")
        partial = Path(command[command.index("--output") + 1])
        partial.write_bytes(b"optimized")
        return subprocess.CompletedProcess(
            command,
            0,
            '{"status":"succeeded","mode":"structural","counts_before":{"solids":1,"faces":2},'
            '"counts_after":{"solids":1,"faces":1},"removed_feature_count":1,"warnings":[]}',
            "",
        )

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    outcome = geo.optimize_geometry_file(model, output, mode="structural", timeout_s=30)
    assert outcome.output == str(output.resolve())
    assert len(commands) == 2
    assert commands[0][1] == "-c"
    assert commands[1][1:6] == ["-X", "utf8", "-m", "sim_geom_opt", "optimize"]
