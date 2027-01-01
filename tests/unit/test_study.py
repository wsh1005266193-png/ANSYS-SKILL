from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

import cae_auto
from cae_auto import case_start, geometry_optimization as geo, pipeline
from cae_auto.case_start import start_case
from cae_auto.study import (
    STUDY_SCHEMA_VERSION,
    create_study_dir,
    load_study,
    record_run,
    save_study,
    set_mesh_gate,
    sha256_file,
    study_status,
    write_json_atomic,
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return _sha(path.read_bytes())


def install_fake_inventory(
    monkeypatch: pytest.MonkeyPatch,
    *,
    calls: list[dict[str, Any]] | None = None,
    model_sha_override: str | None = None,
) -> None:
    """把 cae_auto.pipeline.run_inventory_for_model 换成写最小 JSON 的假实现。"""

    def fake_run_inventory_for_model(
        model_path: Any,
        *,
        case_id: str,
        run_id: str,
        output_path: Any = None,
        run_root: Any = None,
    ) -> Path:
        model = Path(model_path)
        output = (
            Path(output_path)
            if output_path is not None
            else model.parent / "observed_inventory.json"
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "1.0",
            "model_sha256": (
                model_sha_override
                if model_sha_override is not None
                else _sha_file(model)
            ),
            "bodies": [{"id": 0, "name": "Part"}],
            "faces": [{"id": 1, "body_id": 0}],
        }
        output.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if calls is not None:
            calls.append(
                {
                    "model_path": model,
                    "case_id": case_id,
                    "run_id": run_id,
                    "output_path": Path(output_path) if output_path is not None else None,
                    "run_root": Path(run_root) if run_root is not None else None,
                }
            )
        return output

    monkeypatch.setattr(pipeline, "run_inventory_for_model", fake_run_inventory_for_model)


def install_fake_optimizer(
    monkeypatch: pytest.MonkeyPatch,
    *,
    calls: list[dict[str, Any]] | None = None,
    status: str = "succeeded",
    write_output: bool = True,
    output_bytes: bytes = b"optimized-step-bytes",
    include_status_attr: bool = True,
    raise_error: Exception | None = None,
) -> None:
    """把 cae_auto.case_start.optimize_geometry_file 换成假实现。"""

    def fake_optimize_geometry_file(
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
        if raise_error is not None:
            raise raise_error
        output = Path(output_path)
        if write_output:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(output_bytes)
        payload = {
            "status": status,
            "output": str(output.resolve()),
            "mode": mode or "structural",
            "counts_before": {"solids": 1, "faces": 8},
            "counts_after": {"solids": 1, "faces": 5},
            "removed_feature_count": 3,
            "warnings": ["fake warning"],
            "optimizer_root": "fake-optimizer",
            "summary": {"fake": True},
        }
        if include_status_attr:
            return SimpleNamespace(status=status, to_dict=lambda: dict(payload))
        return SimpleNamespace(to_dict=lambda: dict(payload))

    monkeypatch.setattr(case_start, "optimize_geometry_file", fake_optimize_geometry_file)


def make_skip_study(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    study_id: str = "study_skip",
    model_bytes: bytes = b"ISO-10303-21; fake STEP payload\n",
) -> tuple[Path, Path, dict[str, Any]]:
    model = tmp_path / "bracket.step"
    model.write_bytes(model_bytes)
    install_fake_inventory(monkeypatch)
    result = start_case(
        model,
        decision="skip",
        study_id=study_id,
        study_root=tmp_path / "studies",
    )
    return Path(result["study_dir"]), model, result


def test_start_case_skip_creates_layout_skeleton_and_ok_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "bracket.step"
    model_bytes = b"ISO-10303-21; fake STEP payload\n"
    model.write_bytes(model_bytes)
    inv_calls: list[dict[str, Any]] = []
    install_fake_inventory(monkeypatch, calls=inv_calls)
    study_root = tmp_path / "studies"

    result = start_case(
        model, decision="skip", study_id="bracket_01", study_root=study_root
    )

    study_dir = Path(result["study_dir"])
    assert study_dir == (study_root / "bracket_01").resolve()
    assert result["status"] == "succeeded"
    assert result["study_id"] == "bracket_01"
    assert result["decision"] == "skip"
    for sub in ("01_geometry", "02_inventory", "03_case", "runs"):
        assert (study_dir / sub).is_dir()

    final = study_dir / "01_geometry" / "source.step"
    assert final.read_bytes() == model_bytes
    assert result["final_model"] == str(final)
    assert result["final_model_sha256"] == _sha(model_bytes)
    assert not (study_dir / "01_geometry" / "final.step").exists()
    assert not (study_dir / "01_geometry" / "optimization_result.json").exists()

    inventory_path = study_dir / "02_inventory" / "observed_inventory.json"
    assert result["inventory"] == str(inventory_path)
    assert result["inventory_model_sha256"] == _sha(model_bytes)
    assert len(inv_calls) == 1
    call = inv_calls[0]
    assert call["model_path"] == final
    assert call["case_id"] == "bracket_01"
    assert call["run_id"] == "inv01"
    assert call["output_path"] == inventory_path
    assert call["run_root"] == study_dir / "02_inventory"
    inventory_data = json.loads(inventory_path.read_text(encoding="utf-8"))
    assert inventory_data["schema_version"] == "1.0"
    assert inventory_data["model_sha256"] == _sha(model_bytes)

    case_path = study_dir / "03_case" / "case.yaml"
    assert result["case"] == str(case_path)
    case_text = case_path.read_text(encoding="utf-8")
    assert "../01_geometry/source.step" in case_text
    assert "# 待补全" in case_text
    case_data = yaml.safe_load(case_text)
    assert case_data == {
        "schema_version": "1.0",
        "case_id": "bracket_01",
        "title": "",
        "model": {"file": "../01_geometry/source.step", "units": "mm"},
        "mesh": {"decision": "ask"},
    }
    assert "materials" not in case_data and "supports" not in case_data
    assert (case_path.parent / case_data["model"]["file"]).resolve() == final.resolve()

    study = load_study(study_dir)
    assert study == result["study"]
    assert study["schema_version"] == STUDY_SCHEMA_VERSION == "1.0"
    assert study["study_id"] == "bracket_01"
    assert study["created_at"].endswith("Z")
    assert study["updated_at"].endswith("Z")
    assert study["tool_version"] == cae_auto.__version__
    assert study["model"] == {
        "source": {"path": str(model.resolve()), "sha256": _sha(model_bytes)},
        "final": {"path": "01_geometry/source.step", "sha256": _sha(model_bytes)},
        "optimized": False,
    }
    assert study["geometry_gate"]["decision"] == "skip"
    assert study["geometry_gate"]["mode"] is None
    assert study["geometry_gate"]["config"] is None
    assert study["geometry_gate"]["executed_at"].endswith("Z")
    assert study["inventory"] == {
        "path": "02_inventory/observed_inventory.json",
        "sha256": _sha_file(inventory_path),
        "model_sha256": _sha(model_bytes),
    }
    assert study["case"] == {
        "path": "03_case/case.yaml",
        "sha256": _sha_file(case_path),
    }
    assert study["mesh_gate"] == {"decision": "ask"}
    assert study["runs"] == []

    status = study_status(study_dir)
    assert status["study_id"] == "bracket_01"
    assert status["study_dir"] == str(study_dir)
    assert status["status"] == "ok"
    assert status["stale_reasons"] == []
    assert status["model"]["final_path"] == str(final)
    assert status["model"]["final_sha256_actual"] == _sha(model_bytes)
    assert status["model"]["final_sha256_recorded"] == _sha(model_bytes)
    assert status["inventory"]["path"] == str(inventory_path)
    assert status["inventory"]["sha256_actual"] == _sha_file(inventory_path)
    assert status["inventory"]["sha256_recorded"] == _sha_file(inventory_path)
    assert status["inventory"]["model_sha256"] == _sha(model_bytes)
    assert status["inventory"]["model_sha256_expected"] == _sha(model_bytes)
    assert status["case"]["path"] == str(case_path)
    assert status["case"]["sha256_actual"] == _sha_file(case_path)
    assert status["case"]["sha256_recorded"] == _sha_file(case_path)
    assert status["runs"] == []
    assert isinstance(status["next_step"], str)
    assert "case" in status["next_step"] and "plan" in status["next_step"]


def test_start_case_optimize_calls_optimizer_and_freezes_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model_bytes = b"original geometry bytes"
    model.write_bytes(model_bytes)
    cfg = tmp_path / "opt.yaml"
    cfg.write_text("mode: thermal-steady\n", encoding="utf-8")
    opt_calls: list[dict[str, Any]] = []
    inv_calls: list[dict[str, Any]] = []
    install_fake_optimizer(
        monkeypatch, calls=opt_calls, output_bytes=b"optimized geometry bytes"
    )
    install_fake_inventory(monkeypatch, calls=inv_calls)

    result = start_case(
        model,
        decision="optimize",
        study_id="part_opt_01",
        mode="thermal-steady",
        config_path=cfg,
        study_root=tmp_path / "studies",
        timeout_s=42,
    )

    study_dir = Path(result["study_dir"])
    source_copy = study_dir / "01_geometry" / "source.step"
    final = study_dir / "01_geometry" / "final.step"
    assert source_copy.read_bytes() == model_bytes
    assert final.read_bytes() == b"optimized geometry bytes"
    assert len(opt_calls) == 1
    call = opt_calls[0]
    assert call["model_path"] == source_copy
    assert call["output_path"] == final
    assert call["mode"] == "thermal-steady"
    assert call["config_path"] == (study_dir / "01_geometry" / "geom" / "config.yaml").resolve()
    assert call["timeout_s"] == 42

    result_path = study_dir / "01_geometry" / "optimization_result.json"
    assert result_path.is_file()
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["status"] == "succeeded"
    assert payload["mode"] == "thermal-steady"
    assert payload["removed_feature_count"] == 3
    assert payload["warnings"] == ["fake warning"]
    assert payload["output"] == str(final)

    final_sha = _sha(b"optimized geometry bytes")
    assert result["status"] == "succeeded"
    assert result["decision"] == "optimize"
    assert result["final_model"] == str(final)
    assert result["final_model_sha256"] == final_sha
    assert result["inventory_model_sha256"] == final_sha
    assert len(inv_calls) == 1
    assert inv_calls[0]["model_path"] == final

    study = load_study(study_dir)
    assert study["model"]["optimized"] is True
    assert study["model"]["source"] == {
        "path": str(model.resolve()),
        "sha256": _sha(model_bytes),
    }
    assert study["model"]["final"] == {
        "path": "01_geometry/final.step",
        "sha256": final_sha,
    }
    assert study["geometry_gate"]["decision"] == "optimize"
    assert study["geometry_gate"]["mode"] == "thermal-steady"
    assert study["geometry_gate"]["config"] == str(cfg.resolve())
    assert study["geometry_gate"]["executed_at"].endswith("Z")

    case_data = yaml.safe_load(
        (study_dir / "03_case" / "case.yaml").read_text(encoding="utf-8")
    )
    assert case_data["model"]["file"] == "../01_geometry/final.step"
    assert study_status(study_dir)["status"] == "ok"


def test_start_case_optimize_defaults_mode_to_structural(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.STEP"
    model.write_bytes(b"orig")
    opt_calls: list[dict[str, Any]] = []
    install_fake_optimizer(monkeypatch, calls=opt_calls)
    install_fake_inventory(monkeypatch)

    result = start_case(
        model,
        decision="optimize",
        study_id="default_mode",
        study_root=tmp_path / "studies",
    )

    study_dir = Path(result["study_dir"])
    assert len(opt_calls) == 1
    assert opt_calls[0]["mode"] == "structural"
    assert opt_calls[0]["config_path"] is None
    assert opt_calls[0]["timeout_s"] == 300
    assert opt_calls[0]["model_path"] == study_dir / "01_geometry" / "source.STEP"
    assert opt_calls[0]["output_path"] == study_dir / "01_geometry" / "final.step"

    study = load_study(study_dir)
    assert study["geometry_gate"]["mode"] == "structural"
    assert study["geometry_gate"]["config"] is None
    assert study["model"]["final"]["path"] == "01_geometry/final.step"
    # 最终模型名固定为 final.step，即使源后缀大写
    assert (study_dir / "01_geometry" / "final.step").is_file()


def test_start_case_optimize_accepts_outcome_without_status_attribute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 GeometryOptimizationOutcome 没有 .status 属性，status 在 to_dict() 里。"""
    model = tmp_path / "part.step"
    model.write_bytes(b"orig")
    install_fake_optimizer(monkeypatch, include_status_attr=False)
    install_fake_inventory(monkeypatch)

    result = start_case(
        model,
        decision="optimize",
        study_id="no_status_attr",
        study_root=tmp_path / "studies",
    )
    assert result["status"] == "succeeded"
    study = load_study(Path(result["study_dir"]))
    assert study["model"]["optimized"] is True


def test_start_case_optimize_rejects_non_succeeded_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"orig")
    inv_calls: list[dict[str, Any]] = []
    install_fake_optimizer(monkeypatch, status="failed", write_output=False)
    install_fake_inventory(monkeypatch, calls=inv_calls)

    with pytest.raises(RuntimeError, match="几何优化未成功"):
        start_case(
            model,
            decision="optimize",
            study_id="opt_fail",
            study_root=tmp_path / "studies",
        )

    study_dir = (tmp_path / "studies" / "opt_fail").resolve()
    assert not study_dir.exists()
    assert not (study_dir / "01_geometry" / "optimization_result.json").exists()
    assert inv_calls == []


def test_start_case_optimize_propagates_optimizer_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"orig")
    inv_calls: list[dict[str, Any]] = []
    install_fake_optimizer(
        monkeypatch, raise_error=geo.GeometryOptimizationError("optimizer exploded")
    )
    install_fake_inventory(monkeypatch, calls=inv_calls)

    with pytest.raises(geo.GeometryOptimizationError, match="optimizer exploded"):
        start_case(
            model,
            decision="optimize",
            study_id="opt_raises",
            study_root=tmp_path / "studies",
        )
    assert not (tmp_path / "studies" / "opt_raises").exists()
    assert inv_calls == []


def test_start_case_optimize_requires_output_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"orig")
    inv_calls: list[dict[str, Any]] = []
    install_fake_optimizer(monkeypatch, write_output=False, status="succeeded")
    install_fake_inventory(monkeypatch, calls=inv_calls)

    with pytest.raises(RuntimeError, match="输出模型不存在"):
        start_case(
            model,
            decision="optimize",
            study_id="opt_no_output",
            study_root=tmp_path / "studies",
        )
    study_dir = Path(tmp_path / "studies" / "opt_no_output").resolve()
    assert not study_dir.exists()
    assert not (study_dir / "01_geometry" / "optimization_result.json").exists()
    assert inv_calls == []


@pytest.mark.parametrize("decision", ["auto", "SKIP", "", None, 1])
def test_start_case_rejects_invalid_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, decision: Any
) -> None:
    model = tmp_path / "m.step"
    model.write_bytes(b"x")
    inv_calls: list[dict[str, Any]] = []
    install_fake_inventory(monkeypatch, calls=inv_calls)

    with pytest.raises(ValueError, match="decision"):
        start_case(
            model,
            decision=decision,
            study_id="s1",
            study_root=tmp_path / "studies",
        )
    assert not (tmp_path / "studies" / "s1").exists()
    assert inv_calls == []


@pytest.mark.parametrize(
    "study_id",
    ["", "a/b", "..\\evil", "bad id", "-lead", ".lead", "x" * 49, "研究"],
)
def test_start_case_rejects_invalid_study_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, study_id: str
) -> None:
    model = tmp_path / "m.step"
    model.write_bytes(b"x")
    install_fake_inventory(monkeypatch)

    with pytest.raises(ValueError, match="study_id"):
        start_case(
            model,
            decision="skip",
            study_id=study_id,
            study_root=tmp_path / "studies",
        )
    assert not (tmp_path / "studies").exists()


def test_start_case_rejects_existing_study_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "m.step"
    model.write_bytes(b"x")
    study_root = tmp_path / "studies"
    existing = study_root / "dup"
    existing.mkdir(parents=True)
    (existing / "keep.txt").write_text("keep", encoding="utf-8")
    install_fake_inventory(monkeypatch)

    with pytest.raises(FileExistsError, match="已存在"):
        start_case(model, decision="skip", study_id="dup", study_root=study_root)

    assert sorted(p.name for p in existing.iterdir()) == ["keep.txt"]
    assert not (existing / "01_geometry").exists()


def test_start_case_rejects_missing_or_nonfile_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_fake_inventory(monkeypatch)
    study_root = tmp_path / "studies"
    missing = tmp_path / "missing.step"
    with pytest.raises(FileNotFoundError, match="模型文件不存在"):
        start_case(missing, decision="skip", study_id="m1", study_root=study_root)
    directory = tmp_path / "folder.step"
    directory.mkdir()
    with pytest.raises(ValueError, match="必须是文件"):
        start_case(directory, decision="skip", study_id="m2", study_root=study_root)
    assert not (study_root / "m1").exists()
    assert not (study_root / "m2").exists()


def test_start_case_rejects_invalid_optimize_mode_and_missing_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "m.step"
    model.write_bytes(b"x")
    install_fake_optimizer(monkeypatch)
    install_fake_inventory(monkeypatch)
    study_root = tmp_path / "studies"

    with pytest.raises(ValueError, match="mode"):
        start_case(
            model,
            decision="optimize",
            study_id="bad_mode",
            mode="coupled",
            study_root=study_root,
        )
    with pytest.raises(FileNotFoundError, match="配置文件不存在"):
        start_case(
            model,
            decision="optimize",
            study_id="no_cfg",
            config_path=tmp_path / "missing.yaml",
            study_root=study_root,
        )
    assert not (study_root / "bad_mode").exists()
    assert not (study_root / "no_cfg").exists()


def test_start_case_rejects_non_ascii_study_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "m.step"
    model.write_bytes(b"x")
    install_fake_inventory(monkeypatch)

    with pytest.raises(ValueError, match="ASCII"):
        start_case(
            model,
            decision="skip",
            study_id="s1",
            study_root=tmp_path / "研究",
        )
    assert not (tmp_path / "研究" / "s1").exists()


def test_start_case_rejects_inventory_model_binding_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "m.step"
    model.write_bytes(b"x")
    install_fake_inventory(monkeypatch, model_sha_override="0" * 64)

    with pytest.raises(RuntimeError, match="model_sha256"):
        start_case(
            model,
            decision="skip",
            study_id="bad_inventory",
            study_root=tmp_path / "studies",
    )
    assert not (tmp_path / "studies" / "bad_inventory").exists()


def test_start_case_inventory_failure_cleans_up_study_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"orig")
    study_root = tmp_path / "studies"

    def failing_inventory(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("inventory boom")

    monkeypatch.setattr(pipeline, "run_inventory_for_model", failing_inventory)
    with pytest.raises(RuntimeError, match="inventory boom"):
        start_case(
            model,
            decision="skip",
            study_id="inv_fail",
            study_root=study_root,
        )
    assert not (study_root / "inv_fail").exists()


def test_start_case_same_study_id_can_retry_after_optimizer_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = tmp_path / "part.step"
    model.write_bytes(b"orig")
    study_root = tmp_path / "studies"
    install_fake_inventory(monkeypatch)
    install_fake_optimizer(
        monkeypatch,
        raise_error=geo.GeometryOptimizationError("fake optimizer rejected"),
    )

    with pytest.raises(
        geo.GeometryOptimizationError, match="fake optimizer rejected"
    ):
        start_case(
            model,
            decision="optimize",
            study_id="retry_01",
            study_root=study_root,
        )
    failed_dir = (study_root / "retry_01").resolve()
    assert not failed_dir.exists()

    install_fake_optimizer(monkeypatch)
    result = start_case(
        model,
        decision="optimize",
        study_id="retry_01",
        study_root=study_root,
    )
    assert result["status"] == "succeeded"
    study_dir = Path(result["study_dir"])
    assert study_dir.is_dir()
    assert (study_dir / "01_geometry" / "final.step").is_file()
    assert load_study(study_dir)["study_id"] == "retry_01"


def test_study_status_detects_case_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    case_path = Path(result["case"])
    original = case_path.read_bytes()
    edited = original + b"# user edited\n"
    case_path.write_bytes(edited)

    status = study_status(study_dir)
    assert status["status"] == "stale"
    assert status["stale_reasons"] == ["case_changed"]
    assert status["case"]["sha256_recorded"] == _sha(original)
    assert status["case"]["sha256_actual"] == _sha(edited)
    assert "过期" in status["next_step"]


def test_study_status_detects_final_model_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    final = Path(result["final_model"])
    original_sha = result["final_model_sha256"]
    edited = final.read_bytes() + b"# changed geometry\n"
    final.write_bytes(edited)

    status = study_status(study_dir)
    assert status["status"] == "stale"
    assert status["stale_reasons"] == ["final_model_changed", "inventory_changed"]
    assert status["model"]["final_sha256_recorded"] == original_sha
    assert status["model"]["final_sha256_actual"] == _sha(edited)
    assert status["inventory"]["sha256_recorded"] == status["inventory"]["sha256_actual"]
    assert status["inventory"]["model_sha256"] == original_sha
    assert status["inventory"]["model_sha256_expected"] == _sha(edited)


def test_study_status_treats_missing_final_model_as_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    Path(result["final_model"]).unlink()

    status = study_status(study_dir)
    assert status["status"] == "stale"
    assert status["stale_reasons"] == ["final_model_changed", "inventory_changed"]
    assert status["model"]["final_sha256_actual"] is None
    assert status["model"]["final_sha256_recorded"] == result["final_model_sha256"]


def test_study_status_detects_inventory_model_sha_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    inventory_path = Path(result["inventory"])
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    inventory["model_sha256"] = "0" * 64
    inventory_path.write_text(
        json.dumps(inventory, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # 文件哈希记录更新为当前值，只留下 inventory 内部 model_sha256 绑定失效
    study = load_study(study_dir)
    study["inventory"]["sha256"] = _sha_file(inventory_path)
    save_study(study_dir, study)

    status = study_status(study_dir)
    assert status["status"] == "stale"
    assert status["stale_reasons"] == ["inventory_changed"]
    assert status["inventory"]["sha256_actual"] == status["inventory"]["sha256_recorded"]
    assert status["inventory"]["model_sha256"] == "0" * 64
    assert status["inventory"]["model_sha256_expected"] == result["final_model_sha256"]


def test_study_status_detects_inventory_file_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    inventory_path = Path(result["inventory"])
    original = inventory_path.read_bytes()
    inventory_path.write_bytes(original + b"\n")

    status = study_status(study_dir)
    assert status["status"] == "stale"
    assert status["stale_reasons"] == ["inventory_changed"]
    assert status["inventory"]["sha256_recorded"] == _sha(original)
    assert status["inventory"]["sha256_actual"] == _sha(original + b"\n")
    assert status["inventory"]["model_sha256"] == result["final_model_sha256"]


def test_record_run_dedupes_and_status_tracks_case_staleness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    case_path = Path(result["case"])
    case_sha = _sha_file(case_path)
    model_sha = result["final_model_sha256"]
    run_dir = study_dir / "runs" / "run_01"

    record = record_run(
        study_dir,
        run_id="run_01",
        kind="run-case",
        run_dir=run_dir,
        status="succeeded",
        case_sha256=case_sha,
        model_sha256=model_sha,
        metrics={"max_equivalent_stress_Pa": 123.0},
        error=None,
    )
    assert record["run_id"] == "run_01"
    assert record["kind"] == "run-case"
    assert record["run_dir"] == "runs/run_01"
    assert record["status"] == "succeeded"
    assert record["case_sha256"] == case_sha
    assert record["model_sha256"] == model_sha
    assert record["metrics"] == {"max_equivalent_stress_Pa": 123.0}
    assert record["error"] is None
    assert record["recorded_at"].endswith("Z")
    assert record["updated_at"].endswith("Z")

    loaded = load_study(study_dir)
    assert loaded["runs"] == [record]

    status = study_status(study_dir)
    assert status["status"] == "ok"
    assert status["stale_reasons"] == []
    assert len(status["runs"]) == 1
    run_status = status["runs"][0]
    assert run_status["run_id"] == "run_01"
    assert run_status["kind"] == "run-case"
    assert run_status["status"] == "succeeded"
    assert run_status["stale"] is False
    assert run_status["error"] is None
    assert run_status["case_match"] is True
    assert run_status["model_match"] is True
    assert run_status["inventory_match"] is None
    assert run_status["diff_from_current"] == []
    assert "run" in status["next_step"].lower()

    # 同 run_id 去重更新，保持单条记录
    updated = record_run(
        study_dir,
        run_id="run_01",
        kind="run-case",
        run_dir=run_dir,
        status="failed",
        case_sha256=case_sha,
        model_sha256=model_sha,
        metrics=None,
        error="solver returned 1",
    )
    assert updated["status"] == "failed"
    loaded = load_study(study_dir)
    assert len(loaded["runs"]) == 1
    assert loaded["runs"][0]["status"] == "failed"
    assert loaded["runs"][0]["error"] == "solver returned 1"
    assert loaded["runs"][0]["metrics"] == {}
    assert loaded["runs"][0]["recorded_at"] == record["recorded_at"]
    status = study_status(study_dir)
    assert status["status"] == "ok"
    assert status["runs"][0]["stale"] is False

    # 修改 case 后，所有已记录的 run 都标 stale
    case_path.write_bytes(case_path.read_bytes() + b"# edited after run\n")
    status = study_status(study_dir)
    assert status["status"] == "stale"
    assert status["stale_reasons"] == ["case_changed"]
    assert len(status["runs"]) == 1
    run_status = status["runs"][0]
    assert run_status["run_id"] == "run_01"
    assert run_status["status"] == "failed"
    assert run_status["stale"] is True
    assert run_status["geometry_stale"] is False
    assert run_status["case_stale"] is True
    assert run_status["result_current"] is False
    assert run_status["error"] == "solver returned 1"
    assert run_status["case_match"] is False
    assert run_status["model_match"] is True
    assert run_status["diff_from_current"] == ["case_changed"]
    assert status["geometry_stale"] is False
    assert status["case_stale"] is True
    assert status["draft_state"] == "case_changed"
    assert "过期" in status["next_step"]
    assert "study-confirm-case" in status["next_step"]


def test_set_mesh_gate_updates_study_and_validates_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, _result = make_skip_study(tmp_path, monkeypatch)

    updated = set_mesh_gate(study_dir, "explicit")
    assert updated["mesh_gate"] == {"decision": "explicit"}
    assert load_study(study_dir)["mesh_gate"] == {"decision": "explicit"}
    assert study_status(study_dir)["status"] == "ok"

    with pytest.raises(ValueError, match="mesh_gate"):
        set_mesh_gate(study_dir, "skip")
    assert load_study(study_dir)["mesh_gate"] == {"decision": "explicit"}


def test_record_run_combined_mesh_gate_and_lock_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, _result = make_skip_study(tmp_path, monkeypatch)
    record = record_run(
        study_dir,
        run_id="r-lock",
        kind="run-case",
        run_dir=tmp_path / "runs" / "r-lock",
        status="succeeded",
        case_sha256="a" * 64,
        model_sha256="b" * 64,
        inventory_sha256="c" * 64,
        metrics={},
        mesh_decision="explicit",
    )
    assert record["run_id"] == "r-lock"
    loaded = load_study(study_dir)
    assert loaded["mesh_gate"] == {"decision": "explicit"}
    assert any(item.get("run_id") == "r-lock" for item in loaded["runs"])
    assert not (study_dir / ".study.json.lock").exists()
    with pytest.raises(ValueError, match="mesh_gate"):
        record_run(
            study_dir,
            run_id="r-bad",
            kind="run-case",
            run_dir=tmp_path / "runs" / "r-bad",
            status="failed",
            mesh_decision="skip",
        )
    assert not any(
        item.get("run_id") == "r-bad" for item in load_study(study_dir)["runs"]
    )


def test_study_lock_times_out_while_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto.study import _study_lock

    study_dir, _model, _result = make_skip_study(tmp_path, monkeypatch)
    lock_path = study_dir / ".study.json.lock"
    lock_path.write_text("held", encoding="utf-8")
    try:
        with pytest.raises(TimeoutError, match="study.json 锁超时"):
            with _study_lock(study_dir, timeout_s=0.05):
                pass
    finally:
        lock_path.unlink(missing_ok=True)


def test_study_lock_release_does_not_remove_rebuilt_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锁被回收后重建时，原持有者退出不得删除新持有者的锁。"""
    from cae_auto.study import _study_lock

    study_dir, _model, _result = make_skip_study(tmp_path, monkeypatch)
    lock_path = study_dir / ".study.json.lock"
    with _study_lock(study_dir, timeout_s=1.0):
        # 模拟：锁被陈旧回收、另一进程用新 token 重建
        lock_path.unlink()
        lock_path.write_text("99999 0 new-token\n", encoding="ascii")
    assert lock_path.exists(), "原持有者释放时误删了新锁"
    lock_path.unlink(missing_ok=True)


def test_study_io_helpers_validate_and_write_atomically(tmp_path: Path) -> None:
    root = tmp_path / "studies"
    study_dir = create_study_dir(root, "io_check")
    assert study_dir == (root / "io_check").resolve()
    for sub in ("01_geometry", "02_inventory", "03_case", "runs"):
        assert (study_dir / sub).is_dir()
    with pytest.raises(FileExistsError):
        create_study_dir(root, "io_check")

    with pytest.raises(FileNotFoundError):
        load_study(tmp_path / "missing_study")

    bad_json = tmp_path / "bad_json"
    bad_json.mkdir()
    (bad_json / "study.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_study(bad_json)

    bad_schema = tmp_path / "bad_schema"
    bad_schema.mkdir()
    (bad_schema / "study.json").write_text(
        json.dumps({"schema_version": "0.9", "study_id": "x"}), encoding="utf-8"
    )
    with pytest.raises(ValueError):
        load_study(bad_schema)

    missing_id = tmp_path / "missing_id"
    missing_id.mkdir()
    (missing_id / "study.json").write_text(
        json.dumps({"schema_version": "1.0"}), encoding="utf-8"
    )
    with pytest.raises(ValueError):
        load_study(missing_id)

    data: dict[str, Any] = {
        "schema_version": "1.0",
        "study_id": "io_check",
        "updated_at": "old",
        "note": "中文内容",
        "runs": [],
    }
    save_study(study_dir, data)
    assert data["updated_at"].endswith("Z") and data["updated_at"] != "old"
    assert load_study(study_dir) == data

    target = tmp_path / "atomic.json"
    write_json_atomic(target, {"中文键": [1, 2, 3]})
    text = target.read_text(encoding="utf-8")
    assert "中文键" in text and "\\u" not in text
    assert json.loads(text) == {"中文键": [1, 2, 3]}
    assert text.startswith("{\n  ")
    assert [p.name for p in tmp_path.glob(".atomic.json.*")] == []

    outside = tmp_path / "outside_run"
    record = record_run(
        study_dir,
        run_id="outside",
        kind="mesh-convergence",
        run_dir=outside,
        status="succeeded",
    )
    assert record["run_dir"] == str(outside.resolve())
    assert sha256_file(study_dir / "study.json") == _sha_file(study_dir / "study.json")
    assert load_study(study_dir)["runs"][0]["run_id"] == "outside"

    with pytest.raises(ValueError, match="run_id"):
        record_run(
            study_dir,
            run_id="",
            kind="mesh-structural",
            run_dir=study_dir / "runs" / "bad",
            status="succeeded",
        )


def test_confirm_case_updates_baseline_without_touching_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cae_auto.study import confirm_case

    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    case_path = Path(result["case"])
    original = case_path.read_bytes()
    edited = original + b"# loads changed"
    case_path.write_bytes(edited)
    before = study_status(study_dir)
    assert before["status"] == "stale"
    assert before["stale_reasons"] == ["case_changed"]

    confirmed = confirm_case(study_dir, operator="tester")
    assert confirmed["status"] == "confirmed"
    assert confirmed["case_sha256"] == _sha(edited)
    assert confirmed["confirmed_by"] == "tester"

    after = study_status(study_dir)
    assert after["status"] == "ok"
    assert after["stale_reasons"] == []
    assert after["draft_state"] == "clean"
    assert after["case"]["initial_sha256"] == _sha(original)
    assert after["case"]["confirmed_sha256"] == _sha(edited)
    assert after["case"]["sha256_recorded"] == _sha(edited)
    assert after["inventory"]["sha256_actual"] == before["inventory"]["sha256_actual"]


def test_record_run_success_auto_confirms_case_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    case_path = Path(result["case"])
    original_sha = _sha_file(case_path)
    edited = case_path.read_bytes() + b"# loads changed"
    case_path.write_bytes(edited)
    edited_sha = _sha(edited)
    record_run(
        study_dir,
        run_id="run_ok",
        kind="run-case",
        run_dir=study_dir / "runs" / "run_ok",
        status="succeeded",
        case_sha256=edited_sha,
        model_sha256=result["final_model_sha256"],
        inventory_sha256=_sha_file(Path(result["inventory"])),
        metrics={},
        error=None,
    )
    status = study_status(study_dir)
    assert status["status"] == "ok"
    assert status["case"]["initial_sha256"] == original_sha
    assert status["case"]["confirmed_sha256"] == edited_sha
    assert status["runs"][0]["case_match"] is True
    assert status["runs"][0]["stale"] is False


def test_legacy_study_skeleton_hash_does_not_mark_matching_run_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    study_dir, _model, result = make_skip_study(tmp_path, monkeypatch)
    case_path = Path(result["case"])
    old_sha = _sha_file(case_path)
    edited = case_path.read_bytes() + b"# final case"
    case_path.write_bytes(edited)
    final_sha = _sha(edited)
    data = load_study(study_dir)
    data["case"]["sha256"] = old_sha
    data["case"].pop("confirmed_sha256", None)
    data["runs"] = [
        {
            "run_id": "r01",
            "kind": "run-case",
            "run_dir": "runs/r01",
            "status": "succeeded",
            "case_sha256": final_sha,
            "model_sha256": result["final_model_sha256"],
            "inventory_sha256": _sha_file(Path(result["inventory"])),
            "metrics": {},
            "error": None,
        }
    ]
    save_study(study_dir, data)
    status = study_status(study_dir)
    assert status["status"] == "ok"
    assert status["stale_reasons"] == []
    assert status["runs"][0]["stale"] is False
    assert status["runs"][0]["case_match"] is True
