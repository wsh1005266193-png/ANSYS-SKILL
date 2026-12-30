"""``--json-out`` 跨仓契约：stdout 保持原样，同时原子写入最终 JSON。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from cae_auto import cli


def _no_tmp_files(directory: Path) -> list[Path]:
    return sorted(directory.glob("*.tmp"))


def test_json_out_writes_same_payload_as_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "chains.json"
    code = cli.main(["chains", "--json-out", str(out)])
    stdout = capsys.readouterr().out
    assert code == 0
    assert out.is_file()
    assert json.loads(stdout) == json.loads(out.read_text(encoding="utf-8"))
    assert _no_tmp_files(tmp_path) == []


def test_json_out_supports_equals_form(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "chains-eq.json"
    code = cli.main(["chains", f"--json-out={out}"])
    assert code == 0
    assert json.loads(capsys.readouterr().out) == json.loads(
        out.read_text(encoding="utf-8")
    )


def test_json_out_on_rejected_path_writes_rejected_payload(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "plan.json"
    missing = tmp_path / "missing-case.yaml"
    code = cli.main(["plan", str(missing), "--json-out", str(out)])
    stdout = capsys.readouterr().out
    assert code == 2
    assert json.loads(stdout)["status"] == "rejected"
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "rejected"
    assert json.loads(out.read_text(encoding="utf-8"))["error"]


def test_json_out_on_markdown_output_writes_unparsed_payload(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "doctor.json"
    code = cli.main(["doctor", "--format", "markdown", "--json-out", str(out)])
    stdout = capsys.readouterr().out
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "unparsed"
    assert payload["raw"] == stdout


def test_json_out_rejects_directory_target_without_changing_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "target-dir"
    directory.mkdir()
    code = cli.main(["chains", "--json-out", str(directory)])
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["status"] == "ok"
    assert "json_out_error" in captured.err
    assert directory.is_dir()
    assert list(directory.iterdir()) == []


def test_json_out_atomic_replace_failure_keeps_existing_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "payload.json"
    out.write_text('{"status": "old"}', encoding="utf-8")

    def fail_replace(src: str, dst: str) -> None:
        raise OSError("simulated replace failure")

    monkeypatch.setattr(cli.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        cli._write_json_out(str(out), '{"status": "new"}\n')
    assert out.read_text(encoding="utf-8") == '{"status": "old"}'
    assert _no_tmp_files(tmp_path) == []


def test_json_out_nested_material_library_subcommand(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "materials.json"
    code = cli.main(["material-library", "list", "--json-out", str(out)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "succeeded"
    assert json.loads(out.read_text(encoding="utf-8"))["status"] == "succeeded"


def test_json_out_encodes_prefixed_json_suffix(tmp_path: Path) -> None:
    out = tmp_path / "prefixed.json"
    cli._write_json_out(str(out), 'warning: retry\n{"status": "ok", "value": 3}\n')
    assert json.loads(out.read_text(encoding="utf-8")) == {"status": "ok", "value": 3}


def test_json_out_large_unparsed_raw_is_bounded(tmp_path: Path) -> None:
    out = tmp_path / "large.json"
    cli._write_json_out(str(out), "x" * (200 * 1024))
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "unparsed"
    assert len(payload["raw"].encode("utf-8")) <= cli._JSON_OUT_RAW_LIMIT_BYTES


def test_json_out_missing_parent_directory_reports_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "missing-dir" / "payload.json"
    code = cli.main(["chains", "--json-out", str(out)])
    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out)["status"] == "ok"
    assert "json_out_error" in captured.err
    assert not out.exists()
    assert os.path.isdir(tmp_path)


def test_json_out_with_help_preserves_stdout_and_returns_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "help.json"
    code = cli.main(["chains", "--help", "--json-out", str(out)])
    captured = capsys.readouterr()
    assert code == 0
    assert "usage" in captured.out.lower()
    assert not out.exists()
