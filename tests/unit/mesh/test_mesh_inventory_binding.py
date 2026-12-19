"""Offline tests for model-fingerprint binding of exported inventories.

No Workbench / Mechanical process is launched: ``run_workbench_mechanical_batch``
and ``read_inventory`` are replaced with in-memory probes, and every output is
written under pytest's ``tmp_path``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import cae_auto.pipeline as pipeline
from cae_auto.contract import load_case_file
from cae_auto.meshing.common.geometry import check_inventory_model_binding, file_sha256

ROOT = Path(__file__).resolve().parents[3]
BENCH = ROOT / "cases" / "_benchmarks"


def _ascii_tmp(tmp_path: Path) -> Path:
    if not str(tmp_path.resolve()).isascii():
        pytest.skip("run dir must be ASCII on this platform")
    return tmp_path


def _copy_benchmark(tmp_path: Path, fixture: str, *, name: str | None = None) -> Path:
    destination = tmp_path / (name or f"case_{fixture}")
    shutil.copytree(BENCH / fixture, destination)
    return destination / "case.yaml"


def _batch(**overrides: Any) -> SimpleNamespace:
    values = {"done": True, "returncode": 0, "timed_out": False, "failed_marker": False}
    values.update(overrides)
    return SimpleNamespace(**values)


def _install_inventory_mocks(
    monkeypatch: pytest.MonkeyPatch,
    inventory_payload: dict[str, Any],
    *,
    batch_result: Any = None,
) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_batch(run_dir: Any, **kwargs: Any) -> Any:
        calls.append({"kind": "batch", "run_dir": Path(run_dir), "kwargs": kwargs})
        # The real batch helper stages a copy of the model under run_dir/input
        # before launching Workbench; the inventory hash binding now verifies
        # that staged copy against the pre-run source hash.
        model = Path(kwargs["geometry_file"])
        staged_dir = Path(run_dir) / "input"
        staged_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(model, staged_dir / model.name)
        return batch_result if batch_result is not None else _batch()

    def fake_read_inventory(run_dir: Any) -> dict[str, Any]:
        calls.append({"kind": "read_inventory", "run_dir": Path(run_dir)})
        return dict(inventory_payload)

    monkeypatch.setattr(pipeline, "run_workbench_mechanical_batch", fake_batch)
    monkeypatch.setattr(pipeline, "read_inventory", fake_read_inventory)
    return calls


_PAYLOAD = {
    "schema_version": "1.0",
    "active_units": {"Length": "m"},
    "body_count": 1,
    "bodies": [{"name": "beam", "volume_raw": 14400.0, "faces": [{"id": 10, "area_raw": 100.0}]}],
}


def test_run_inventory_for_case_exports_model_sha256_matching_model_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp = _ascii_tmp(tmp_path)
    case_path = _copy_benchmark(tmp, "cantilever_static", name="case_a")
    bundle = load_case_file(case_path)
    expected_hash = hashlib.sha256(bundle.model_path.read_bytes()).hexdigest()
    assert expected_hash == file_sha256(bundle.model_path)
    output = tmp / "out" / "inventory.json"
    calls = _install_inventory_mocks(monkeypatch, _PAYLOAD)

    result = pipeline.run_inventory_for_case(
        case_path, run_id="inv_ok", output_path=output, run_root=tmp / "runs"
    )
    assert Path(result) == output
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data["model_sha256"] == expected_hash
    for key, value in _PAYLOAD.items():
        assert data[key] == value

    batch_calls = [call for call in calls if call["kind"] == "batch"]
    read_calls = [call for call in calls if call["kind"] == "read_inventory"]
    assert len(batch_calls) == 1
    assert len(read_calls) == 1
    expected_run_dir = tmp / "runs" / bundle.case.case_id / "inventory_inv_ok"
    assert batch_calls[0]["run_dir"] == expected_run_dir
    assert read_calls[0]["run_dir"] == expected_run_dir
    kwargs = batch_calls[0]["kwargs"]
    assert kwargs["template"] == "Static Structural"
    assert kwargs["geometry_file"] == bundle.model_path
    assert kwargs["mech_readback_script"] is None
    assert kwargs["finalize_update"] is False
    assert isinstance(kwargs["mech_setup_script"], str) and kwargs["mech_setup_script"]
    assert kwargs["timeout_s"] == 600
    assert kwargs["setup_timeout_s"] == 300


def test_run_inventory_for_case_default_output_path_writes_sibling_observed_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp = _ascii_tmp(tmp_path)
    case_path = _copy_benchmark(tmp, "thermal_case", name="thermal_copy")
    bundle = load_case_file(case_path)
    expected_hash = hashlib.sha256(bundle.model_path.read_bytes()).hexdigest()
    original_repo_inventory = (BENCH / "thermal_case" / "observed_inventory.json").read_bytes()
    calls = _install_inventory_mocks(monkeypatch, _PAYLOAD)

    result = pipeline.run_inventory_for_case(case_path, run_id="inv_default", run_root=tmp / "runs")
    expected_output = case_path.parent / "observed_inventory.json"
    assert Path(result).resolve() == expected_output.resolve()
    data = json.loads(expected_output.read_text(encoding="utf-8"))
    assert data["model_sha256"] == expected_hash
    assert data["body_count"] == 1
    assert len([call for call in calls if call["kind"] == "batch"]) == 1
    # The copied fixture was written; the repository benchmark fixture stays untouched.
    assert (BENCH / "thermal_case" / "observed_inventory.json").read_bytes() == original_repo_inventory


def test_run_inventory_for_case_model_sha256_tracks_actual_model_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp = _ascii_tmp(tmp_path)
    case_a = _copy_benchmark(tmp, "cantilever_static", name="variant_a")
    case_b = _copy_benchmark(tmp, "cantilever_static", name="variant_b")
    bundle_a = load_case_file(case_a)
    bundle_b = load_case_file(case_b)
    with bundle_b.model_path.open("ab") as handle:
        handle.write(b"\n# variant B differs from variant A\n")
    hash_a = hashlib.sha256(bundle_a.model_path.read_bytes()).hexdigest()
    hash_b = hashlib.sha256(bundle_b.model_path.read_bytes()).hexdigest()
    assert hash_a != hash_b
    calls = _install_inventory_mocks(monkeypatch, _PAYLOAD)

    out_a = pipeline.run_inventory_for_case(
        case_a, run_id="inv_a", output_path=tmp / "a.json", run_root=tmp / "runs"
    )
    out_b = pipeline.run_inventory_for_case(
        case_b, run_id="inv_b", output_path=tmp / "b.json", run_root=tmp / "runs"
    )
    data_a = json.loads(Path(out_a).read_text(encoding="utf-8"))
    data_b = json.loads(Path(out_b).read_text(encoding="utf-8"))
    assert data_a["model_sha256"] == hash_a
    assert data_b["model_sha256"] == hash_b
    assert data_a["model_sha256"] != data_b["model_sha256"]
    assert check_inventory_model_binding(data_a, hash_a)["verified"] is True
    assert check_inventory_model_binding(data_b, hash_b)["verified"] is True
    assert len([call for call in calls if call["kind"] == "batch"]) == 2


def test_run_inventory_for_case_failed_batch_never_reads_inventory_or_writes_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp = _ascii_tmp(tmp_path)
    case_path = _copy_benchmark(tmp, "cantilever_static", name="case_fail")
    failed_states = [
        _batch(done=False),
        _batch(returncode=1),
        _batch(timed_out=True),
        _batch(failed_marker=True),
    ]
    for index, batch_result in enumerate(failed_states):
        output = tmp / f"out_{index}" / "inventory.json"
        calls = _install_inventory_mocks(monkeypatch, _PAYLOAD, batch_result=batch_result)
        with pytest.raises(RuntimeError, match="geometry inventory failed"):
            pipeline.run_inventory_for_case(
                case_path, run_id=f"inv_fail_{index}", output_path=output, run_root=tmp / "runs"
            )
        assert not output.exists()
        assert [call["kind"] for call in calls] == ["batch"]


@pytest.mark.parametrize("bad_run_id", ["../escape", "bad id", "", "a/b", "a\\b", "-leading", "中文", "run\n"])
def test_run_inventory_for_case_rejects_invalid_run_id_before_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_run_id: str
) -> None:
    tmp = _ascii_tmp(tmp_path)
    case_path = _copy_benchmark(tmp, "cantilever_static", name="case_bad_id")

    def forbid_batch(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("batch must not be called for an invalid run_id")

    monkeypatch.setattr(pipeline, "run_workbench_mechanical_batch", forbid_batch)
    with pytest.raises(ValueError, match="run_id"):
        pipeline.run_inventory_for_case(
            case_path, run_id=bad_run_id, output_path=tmp / "never.json", run_root=tmp / "runs"
        )
    assert not (tmp / "never.json").exists()


@pytest.mark.parametrize("fixture", ["cantilever_static", "thermal_case"])
def test_shipped_benchmark_inventories_are_hash_bound_to_their_models(fixture: str) -> None:
    case_path = BENCH / fixture / "case.yaml"
    inventory_path = case_path.parent / "observed_inventory.json"
    bundle = load_case_file(case_path)
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    expected = hashlib.sha256(bundle.model_path.read_bytes()).hexdigest()
    assert inventory["model_sha256"] == expected
    binding = check_inventory_model_binding(inventory, expected)
    assert binding["bound"] is True
    assert binding["verified"] is True
