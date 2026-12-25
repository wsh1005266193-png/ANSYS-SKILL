from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cae_auto import case_start, pipeline
from cae_auto.case_start import start_case
from cae_auto.study import create_study_dir, load_study, study_status


def _install_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_inventory(
        model_path: Any,
        *,
        case_id: str,
        run_id: str,
        output_path: Any = None,
        run_root: Any = None,
    ) -> Path:
        model = Path(model_path)
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "1.0",
            "model_sha256": hashlib.sha256(model.read_bytes()).hexdigest(),
            "bodies": [{"index": 0, "volume_raw": 1.0, "face_count": 1, "vertex_count": 1}],
        }
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    monkeypatch.setattr(pipeline, "run_inventory_for_model", fake_inventory)


def _install_optimizer(
    monkeypatch: pytest.MonkeyPatch,
    *,
    calls: list[dict[str, Any]] | None = None,
    output_bytes: bytes = b"optimized geometry bytes",
) -> None:
    def fake_optimize(
        model_path: Any,
        output_path: Any,
        *,
        mode: str | None = None,
        config_path: Any = None,
        timeout_s: int = 300,
    ) -> Any:
        if calls is not None:
            calls.append(
                {
                    "model_path": Path(model_path),
                    "output_path": Path(output_path),
                    "mode": mode,
                    "config_path": Path(config_path) if config_path is not None else None,
                    "timeout_s": timeout_s,
                }
            )
        target = Path(output_path)
        target.write_bytes(output_bytes)
        payload = {
            "status": "succeeded",
            "output": str(target),
            "mode": mode or "structural",
            "counts_before": {"solids": 1, "faces": 10},
            "counts_after": {"solids": 1, "faces": 8},
            "removed_feature_count": 2,
            "warnings": [],
            "optimizer_root": "fake",
            "summary": {},
        }
        return SimpleNamespace(to_dict=lambda: dict(payload))

    monkeypatch.setattr(case_start, "optimize_geometry_file", fake_optimize)


def test_start_case_optimize_snapshots_config_into_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"original geometry bytes")
    cfg = tmp_path / "opt.yaml"
    cfg.write_text("mode: thermal-steady\nrules:\n  small_holes: false\n", encoding="utf-8")
    cfg_sha = hashlib.sha256(cfg.read_bytes()).hexdigest()
    opt_calls: list[dict[str, Any]] = []
    _install_optimizer(monkeypatch, calls=opt_calls)
    _install_inventory(monkeypatch)

    result = start_case(
        model,
        decision="optimize",
        study_id="snap_01",
        mode="thermal-steady",
        config_path=cfg,
        study_root=tmp_path / "studies",
    )

    study_dir = Path(result["study_dir"])
    copy_path = study_dir / "01_geometry" / "geom" / "config.yaml"
    assert copy_path.is_file()
    assert copy_path.read_bytes() == Path(cfg).read_bytes()
    assert opt_calls and opt_calls[0]["config_path"] == copy_path.resolve()

    study = load_study(study_dir)
    gate = study["geometry_gate"]
    assert gate["decision"] == "optimize"
    assert gate["config"] == str(cfg.resolve())  # 兼容已有字段
    assert gate["config_snapshot"] == {
        "path": "01_geometry/geom/config.yaml",
        "sha256": cfg_sha,
        "source_path": str(cfg.resolve()),
    }

    # 原始配置被修改/删除后，study 内的冻结副本与原记录哈希仍可复核
    cfg.write_text("tampered after start\n", encoding="utf-8")
    assert copy_path.read_text(encoding="utf-8") == "mode: thermal-steady\nrules:\n  small_holes: false\n"
    assert hashlib.sha256(copy_path.read_bytes()).hexdigest() == gate["config_snapshot"]["sha256"]
    assert study_status(study_dir)["status"] == "ok"


def test_start_case_skip_has_no_config_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"original geometry bytes")
    _install_inventory(monkeypatch)
    result = start_case(
        model,
        decision="skip",
        study_id="skip_01",
        study_root=tmp_path / "studies",
    )
    study = load_study(Path(result["study_dir"]))
    assert study["geometry_gate"]["config"] is None
    assert study["geometry_gate"]["config_snapshot"] is None
    assert not (Path(result["study_dir"]) / "01_geometry" / "geom").exists()


def test_create_study_dir_cleans_partial_subdirectories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    studies = tmp_path / "studies"
    real_mkdir = Path.mkdir

    def failing_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == "03_case" and "partial_01" in str(self):
            raise OSError("simulated disk full")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    with pytest.raises(OSError, match="simulated disk full"):
        create_study_dir(studies, "partial_01")
    assert not (studies / "partial_01").exists()


def test_start_case_subdirectory_creation_failure_leaves_no_residue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"original geometry bytes")
    studies = tmp_path / "studies"
    real_mkdir = Path.mkdir
    inv_calls: list[dict[str, Any]] = []
    _install_inventory(monkeypatch)

    def failing_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == "03_case" and "start_partial" in str(self):
            raise OSError("simulated subdir mkdir failure")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    with pytest.raises(OSError, match="simulated subdir mkdir failure"):
        start_case(
            model,
            decision="skip",
            study_id="start_partial",
            study_root=studies,
        )
    assert not (studies / "start_partial").exists()


def test_start_case_cleans_residue_even_if_create_study_dir_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"original geometry bytes")
    studies = tmp_path / "studies"

    def leaky_create(study_root: Any, study_id: str) -> Path:
        directory = Path(study_root) / study_id
        (directory / "01_geometry").mkdir(parents=True)
        raise OSError("simulated failure after mkdir")

    monkeypatch.setattr(case_start, "create_study_dir", leaky_create)
    # create_study_dir 泄漏时，study_dir_for 仍按 ASCII 规则解析
    with pytest.raises(OSError, match="simulated failure after mkdir"):
        start_case(
            model,
            decision="skip",
            study_id="leaky_01",
            study_root=studies,
        )
    assert not (studies / "leaky_01").exists()


def test_start_case_optimize_accepts_partial_and_records_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"original geometry bytes")
    _install_inventory(monkeypatch)

    def fake_optimize(model_path: Any, output_path: Any, **_kwargs: Any) -> Any:
        Path(output_path).write_bytes(b"partial optimized bytes")
        payload = {
            "status": "partial",
            "output": str(Path(output_path).resolve()),
            "mode": "structural",
            "counts_before": {"solids": 1, "faces": 10},
            "counts_after": {"solids": 1, "faces": 8},
            "removed_feature_count": 2,
            "warnings": ["优化未完全完成（partial）"],
            "partial_reasons": ["iteration limit reached"],
            "completed": False,
            "optimizer_root": "fake",
            "summary": {},
        }
        return SimpleNamespace(
            status="partial",
            to_dict=lambda: dict(payload),
        )

    monkeypatch.setattr(case_start, "optimize_geometry_file", fake_optimize)
    result = start_case(
        model,
        decision="optimize",
        study_id="partial_01",
        mode="structural",
        study_root=tmp_path / "studies",
    )
    study = load_study(Path(result["study_dir"]))
    gate = study["geometry_gate"]
    assert gate["status"] == "partial"
    assert gate["partial_reasons"] == ["iteration limit reached"]
    assert any("partial" in item for item in gate["warnings"])
    assert study["model"]["final"]["sha256"] == hashlib.sha256(
        b"partial optimized bytes"
    ).hexdigest()


def test_start_case_interruption_keeps_partial_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"original geometry bytes")
    studies = tmp_path / "studies"

    def interrupted_inventory(*_args: Any, **_kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(pipeline, "run_inventory_for_model", interrupted_inventory)
    with pytest.raises(KeyboardInterrupt):
        start_case(
            model,
            decision="skip",
            study_id="intr_01",
            study_root=studies,
        )
    slots = sorted(p.name for p in studies.iterdir())
    assert all(name.startswith("intr_01.interrupted-") for name in slots)
    assert len(slots) == 1
