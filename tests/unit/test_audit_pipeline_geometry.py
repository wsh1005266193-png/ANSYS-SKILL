from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from cae_auto import geometry_optimization as geo
from cae_auto.cli import main as cli_main


def _fake_optimizer_tree(root: Path) -> tuple[Path, Path]:
    (root / "src" / "sim_geom_opt").mkdir(parents=True)
    (root / "src" / "sim_geom_opt" / "__main__.py").write_text("", encoding="utf-8")
    python_exe = root / "fake-python.exe"
    python_exe.write_bytes(b"not executable; subprocess is mocked")
    return root, python_exe


def _configure_env(monkeypatch: pytest.MonkeyPatch, root: Path, python_exe: Path) -> None:
    monkeypatch.setenv("SIM_GEOM_OPT_HOME", str(root))
    monkeypatch.setenv("SIM_GEOM_OPT_PYTHON", str(python_exe))


def _base_summary() -> dict:
    return {
        "status": "succeeded",
        "mode": "structural",
        "counts_before": {"solids": 1, "faces": 10},
        "counts_after": {"solids": 1, "faces": 6},
        "removed_feature_count": 2,
        "warnings": [],
    }


def _run_mocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    summary: dict,
    *,
    write_bytes: bytes | None = b"optimized",
    requested_mode: str | None = "structural",
):
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    _configure_env(monkeypatch, root, python_exe)
    model = tmp_path / "model.step"
    model.write_bytes(b"fake model")
    output = tmp_path / "optimized.step"

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        target = Path(command[command.index("--output") + 1])
        if write_bytes is not None:
            target.write_bytes(write_bytes)
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    return lambda: geo.optimize_geometry_file(model, output, mode=requested_mode)


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda s: s.pop("mode"), "mode"),
        (lambda s: s.update(mode="bogus"), "mode"),
        (lambda s: s.update(mode="icepak"), "不一致"),
        (lambda s: s.update(warnings="abc"), "warnings"),
        (lambda s: s.update(warnings=None), "warnings"),
        (lambda s: s.update(warnings=["ok", 3]), "warnings"),
        (lambda s: s.update(removed_feature_count=None), "removed_feature_count"),
        (lambda s: s.update(removed_feature_count=-1), "removed_feature_count"),
        (lambda s: s.update(removed_feature_count=True), "removed_feature_count"),
        (lambda s: s.update(counts_before=None), "counts_before"),
        (lambda s: s.update(counts_before=["not", "dict"]), "counts_before"),
        (lambda s: s.update(counts_after={"solids": "1"}), "counts_after"),
        (lambda s: s.update(counts_after={"solids": True}), "counts_after"),
    ],
)
def test_invalid_optimizer_summary_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutate, match: str
) -> None:
    summary = _base_summary()
    mutate(summary)
    run = _run_mocked(tmp_path, monkeypatch, summary)
    with pytest.raises(geo.GeometryOptimizationError, match=match):
        run()


def test_mode_mismatch_is_rejected_when_mode_requested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    summary = _base_summary()
    summary["mode"] = "icepak"
    run = _run_mocked(tmp_path, monkeypatch, summary, requested_mode="structural")
    with pytest.raises(geo.GeometryOptimizationError, match="不一致"):
        run()


def test_empty_or_missing_output_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_run = _run_mocked(
        tmp_path / "a", monkeypatch, _base_summary(), write_bytes=b""
    )
    with pytest.raises(geo.GeometryOptimizationError, match="为空"):
        empty_run()

    missing_run = _run_mocked(
        tmp_path / "b", monkeypatch, _base_summary(), write_bytes=None
    )
    with pytest.raises(geo.GeometryOptimizationError, match="不存在"):
        missing_run()


def test_existing_output_is_rejected_before_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    _configure_env(monkeypatch, root, python_exe)
    model = tmp_path / "model.step"
    model.write_bytes(b"fake model")
    output = tmp_path / "optimized.step"
    output.write_bytes(b"existing output")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("subprocess must not start for existing output")

    monkeypatch.setattr(geo, "_run_subprocess", fail_if_called)
    with pytest.raises(geo.GeometryOptimizationError, match="已存在"):
        geo.optimize_geometry_file(model, output, mode="structural")
    assert output.read_bytes() == b"existing output"


def test_same_input_output_path_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    _configure_env(monkeypatch, root, python_exe)
    model = tmp_path / "model.step"
    model.write_bytes(b"fake model")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("subprocess must not start for same path")

    monkeypatch.setattr(geo, "_run_subprocess", fail_if_called)
    with pytest.raises(geo.GeometryOptimizationError, match="不能与输入模型相同"):
        geo.optimize_geometry_file(model, model, mode="structural")


def test_cli_geometry_reports_structured_rejection_for_bad_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, python_exe = _fake_optimizer_tree(tmp_path / "opt-home")
    _configure_env(monkeypatch, root, python_exe)
    model = tmp_path / "model.step"
    model.write_bytes(b"fake model")
    output = tmp_path / "optimized.step"
    summary = _base_summary()
    summary["warnings"] = None

    def fake_run(command, **kwargs):
        if len(command) >= 3 and command[1] == "-c":
            return subprocess.CompletedProcess(command, 0, str(root / ".venv"), "")
        target = Path(command[command.index("--output") + 1])
        target.write_bytes(b"optimized")
        return subprocess.CompletedProcess(command, 0, json.dumps(summary), "")

    monkeypatch.setattr(geo, "_run_subprocess", fake_run)
    code = cli_main(
        [
            "optimize-geometry",
            str(model),
            "--output",
            str(output),
            "--mode",
            "structural",
        ]
    )
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected"
    assert "warnings" in payload["error"]
