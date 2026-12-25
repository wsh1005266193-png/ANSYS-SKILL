from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from cae_auto import case_start, pipeline
from cae_auto.assembly_input import (
    AssemblyInputError,
    load_assembly_file,
    load_decisions_file,
)
from cae_auto.case_start import start_case_assembly
from cae_auto.geometry_optimization import GeometryOptimizationError
from cae_auto.study import load_study, sha256_file, study_status


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_assembly_tree(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "case"
    (root / "input").mkdir(parents=True)
    cavity = root / "input" / "cavity.stp"
    cover = root / "input" / "cover.stp"
    cavity.write_bytes(b"cavity-step-bytes")
    cover.write_bytes(b"cover-step-bytes")
    assembly = _write(
        root / "input" / "assembly.yaml",
        """schema_version: "1.0"
units: mm
assembly_id: dz098_power_supply
parts:
  - {id: cavity, file: cavity.stp}
  - {id: cover, file: cover.stp}
""",
    )
    decisions = _write(
        root / "input" / "gate1_decisions.yaml",
        """schema_version: "1.0"
decisions:
  cavity:
    choice: conservative
    mode: structural
  cover:
    choice: custom
    mode: structural
    config: geom/cover.yaml
    request: "只删小圆角和碎面，保留倒角"
""",
    )
    cover_cfg = _write(
        root / "input" / "geom" / "cover.yaml",
        "mode: structural\nrules:\n  small_holes: false\n",
    )
    return {
        "root": root,
        "cavity": cavity,
        "cover": cover,
        "assembly": assembly,
        "decisions": decisions,
        "cover_cfg": cover_cfg,
        "study_root": tmp_path / "studies",
    }


def _install_fake_geometry(
    monkeypatch: pytest.MonkeyPatch,
    tree: dict[str, Any],
    *,
    inspect_calls: list[Path] | None = None,
    optimize_calls: list[dict[str, Any]] | None = None,
    assemble_calls: list[dict[str, Any]] | None = None,
    optimize_error_on: str | None = None,
    assemble_error: Exception | None = None,
    solid_counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    volumes = {"cavity": 184086.7, "cover": 79948.78}
    faces = {"cavity": 131, "cover": 44}
    vertices = {"cavity": 212, "cover": 74}
    counter = {"n": 0}

    def fake_inspect(model_path: Any, *, timeout_s: int = 120) -> dict[str, Any]:
        path = Path(model_path)
        if inspect_calls is not None:
            inspect_calls.append(path)
        role = "cavity" if "cavity" in path.name else "cover"
        solids = 1 if solid_counts is None else solid_counts[role]
        return {"status": "succeeded", "counts": {"solids": solids}}

    def fake_optimize_geometry_file(
        model_path: Any,
        output_path: Any,
        *,
        mode: str | None = None,
        config_path: Any = None,
        timeout_s: int = 300,
    ) -> Any:
        counter["n"] += 1
        role = Path(model_path).parent.name
        if role not in ("cavity", "cover"):
            role = "cavity" if "cavity" in str(model_path) else "cover"
        if optimize_error_on == role:
            raise GeometryOptimizationError(f"{role} optimizer exploded")
        if optimize_calls is not None:
            optimize_calls.append(
                {
                    "model_path": Path(model_path),
                    "output_path": Path(output_path),
                    "mode": mode,
                    "config_path": Path(config_path) if config_path is not None else None,
                    "timeout_s": timeout_s,
                    "role": role,
                }
            )
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(f"optimized-{role}-{counter['n']}".encode())
        payload = {
            "status": "succeeded",
            "output": str(output.resolve()),
            "mode": mode or "structural",
            "counts_before": {"solids": 1, "faces": 10},
            "counts_after": {"solids": 1, "faces": 8},
            "removed_feature_count": 2,
            "warnings": [f"{role} warning"],
            "optimizer_root": "fake-optimizer",
            "summary": {"role": role},
        }
        return type("Outcome", (), {"status": "succeeded", "to_dict": lambda self: dict(payload)})()

    def fake_assemble_geometry_parts(
        parts: list[tuple[str, Path]], output_path: Any, *, timeout_s: int = 300
    ) -> dict[str, Any]:
        if assemble_error is not None:
            raise assemble_error
        if assemble_calls is not None:
            assemble_calls.append(
                {"parts": [(label, Path(path)) for label, path in parts], "output": Path(output_path)}
            )
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"final-assembly-step-bytes")
        return {
            "status": "succeeded",
            "output": str(target.resolve()),
            "solid_count": len(parts),
            "parts": [
                {
                    "id": label,
                    "input": str(Path(path).resolve()),
                    "solid_index": index,
                    "volume_raw": volumes[label],
                    "bbox_raw": {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]},
                    "face_count": faces[label],
                    "vertex_count": vertices[label],
                }
                for index, (label, path) in enumerate(parts)
            ],
        }

    def fake_run_inventory_for_model(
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
        # 故意把盘点体顺序反过来，验证 body→role 靠指纹而不是靠顺序
        payload = {
            "schema_version": "1.0",
            "model_sha256": _sha_file(model),
            "bodies": [
                {
                    "index": 0,
                    "name": "translator",
                    "volume_raw": volumes["cover"] + 3.0,
                    "face_count": faces["cover"],
                    "vertex_count": vertices["cover"],
                },
                {
                    "index": 1,
                    "name": "translator",
                    "volume_raw": volumes["cavity"] - 20.0,
                    "face_count": faces["cavity"],
                    "vertex_count": vertices["cavity"],
                },
            ],
        }
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return output

    monkeypatch.setattr(case_start, "inspect_geometry_file", fake_inspect)
    monkeypatch.setattr(case_start, "optimize_geometry_file", fake_optimize_geometry_file)
    monkeypatch.setattr(case_start, "assemble_geometry_parts", fake_assemble_geometry_parts)
    monkeypatch.setattr(pipeline, "run_inventory_for_model", fake_run_inventory_for_model)
    return {"volumes": volumes, "faces": faces, "vertices": vertices}


def test_load_assembly_and_decisions_valid(tmp_path: Path) -> None:
    tree = _make_assembly_tree(tmp_path)
    assembly = load_assembly_file(tree["assembly"])
    assert assembly.spec.assembly_id == "dz098_power_supply"
    assert [part.id for part in assembly.parts] == ["cavity", "cover"]
    assert assembly.parts[0].file == tree["cavity"].resolve()
    decisions = load_decisions_file(tree["decisions"], assembly)
    assert [d.part_id for d in decisions.parts] == ["cavity", "cover"]
    cavity, cover = decisions.parts
    assert cavity.choice == "conservative" and cavity.mode == "structural"
    assert cavity.config_path is None and cavity.request is None
    assert cover.choice == "custom" and cover.mode == "structural"
    assert cover.config_path == tree["cover_cfg"].resolve()
    assert cover.request == "只删小圆角和碎面，保留倒角"


@pytest.mark.parametrize(
    "field_change, message",
    [
        ({"parts": []}, "at least 1 item"),
        ({"units": "m"}, "Input should be 'mm'"),
        ({"assembly_id": "-bad"}, "String should match pattern"),
    ],
)
def test_load_assembly_rejects_invalid_manifest(
    tmp_path: Path, field_change: dict[str, Any], message: str
) -> None:
    tree = _make_assembly_tree(tmp_path)
    raw = yaml.safe_load(tree["assembly"].read_text(encoding="utf-8"))
    raw.update(field_change)
    bad = _write(tmp_path / "bad_assembly.yaml", yaml.safe_dump(raw))
    with pytest.raises(AssemblyInputError, match=message):
        load_assembly_file(bad)


def test_load_assembly_rejects_duplicate_ids_duplicate_files_and_missing_file(
    tmp_path: Path,
) -> None:
    tree = _make_assembly_tree(tmp_path)
    input_dir = tree["root"] / "input"
    dup_ids = _write(
        input_dir / "dup_ids.yaml",
        "schema_version: '1.0'\nunits: mm\nassembly_id: a\nparts:\n"
        "  - {id: cavity, file: cavity.stp}\n  - {id: cavity, file: cover.stp}\n",
    )
    with pytest.raises(AssemblyInputError, match="不能重复"):
        load_assembly_file(dup_ids)
    dup_files = _write(
        input_dir / "dup_files.yaml",
        "schema_version: '1.0'\nunits: mm\nassembly_id: a\nparts:\n"
        "  - {id: cavity, file: cavity.stp}\n  - {id: cover, file: cavity.stp}\n",
    )
    with pytest.raises(AssemblyInputError, match="同一个模型文件"):
        load_assembly_file(dup_files)
    missing = _write(
        input_dir / "missing.yaml",
        "schema_version: '1.0'\nunits: mm\nassembly_id: a\nparts:\n"
        "  - {id: cavity, file: nope.stp}\n",
    )
    with pytest.raises(FileNotFoundError, match="模型文件不存在"):
        load_assembly_file(missing)


def test_load_decisions_rejects_coverage_config_and_choice_errors(tmp_path: Path) -> None:
    tree = _make_assembly_tree(tmp_path)
    assembly = load_assembly_file(tree["assembly"])
    missing = _write(
        tmp_path / "missing_decision.yaml",
        "schema_version: '1.0'\ndecisions:\n  cavity: {choice: skip}\n",
    )
    with pytest.raises(AssemblyInputError, match="缺少子零件决策: cover"):
        load_decisions_file(missing, assembly)
    extra = _write(
        tmp_path / "extra_decision.yaml",
        "schema_version: '1.0'\ndecisions:\n  cavity: {choice: skip}\n"
        "  cover: {choice: skip}\n  pcb: {choice: skip}\n",
    )
    with pytest.raises(AssemblyInputError, match="未知子零件决策: pcb"):
        load_decisions_file(extra, assembly)
    fine_no_config = _write(
        tmp_path / "fine_no_config.yaml",
        "schema_version: '1.0'\ndecisions:\n  cavity: {choice: fine}\n  cover: {choice: skip}\n",
    )
    with pytest.raises(AssemblyInputError, match="必须给 config"):
        load_decisions_file(fine_no_config, assembly)
    skip_with_mode = _write(
        tmp_path / "skip_mode.yaml",
        "schema_version: '1.0'\ndecisions:\n"
        "  cavity: {choice: skip, mode: structural}\n  cover: {choice: skip}\n",
    )
    with pytest.raises(AssemblyInputError, match="choice=skip 时不能给 mode"):
        load_decisions_file(skip_with_mode, assembly)
    wrong_mode = _make_assembly_tree(tmp_path / "wrong_mode")
    _write(wrong_mode["cover_cfg"], "mode: thermal-steady\n")
    with pytest.raises(AssemblyInputError, match="不一致"):
        load_decisions_file(wrong_mode["decisions"], load_assembly_file(wrong_mode["assembly"]))
    missing_cfg = _make_assembly_tree(tmp_path / "missing_cfg")
    missing_cfg["decisions"].write_text(
        "schema_version: '1.0'\ndecisions:\n  cavity: {choice: skip}\n"
        "  cover: {choice: fine, config: geom/nope.yaml}\n",
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError, match="优化配置不存在"):
        load_decisions_file(missing_cfg["decisions"], load_assembly_file(missing_cfg["assembly"]))


def test_start_case_assembly_optimizes_each_part_then_assembles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    inspect_calls: list[Path] = []
    optimize_calls: list[dict[str, Any]] = []
    assemble_calls: list[dict[str, Any]] = []
    _install_fake_geometry(
        monkeypatch,
        tree,
        inspect_calls=inspect_calls,
        optimize_calls=optimize_calls,
        assemble_calls=assemble_calls,
    )

    result = start_case_assembly(
        tree["assembly"],
        decisions_path=tree["decisions"],
        study_id="dz098_asm",
        study_root=tree["study_root"],
    )

    study_dir = Path(result["study_dir"])
    geometry = study_dir / "01_geometry"
    assert result["status"] == "succeeded"
    assert result["decision"] == "per_part"
    assert result["body_roles"] == {"0": "cover", "1": "cavity"}
    assert result["final_model"] == str(geometry / "final.step")
    assert result["final_model_sha256"] == _sha_file(geometry / "final.step")

    # 预检逐个零件调用 inspect（顺序与清单一致），每件都要单 solid
    assert [p.name for p in inspect_calls] == ["cavity.stp", "cover.stp"]
    assert len(optimize_calls) == 2
    cavity_call, cover_call = optimize_calls
    assert cavity_call["role"] == "cavity"
    assert cavity_call["model_path"] == geometry / "parts" / "cavity" / "source.stp"
    assert cavity_call["output_path"] == geometry / "parts" / "cavity" / "optimized.step"
    assert cavity_call["mode"] == "structural"
    assert cavity_call["config_path"] is None
    assert cover_call["role"] == "cover"
    assert cover_call["config_path"] == geometry / "geom" / "cover.yaml"
    assert (geometry / "geom" / "cover.yaml").read_bytes() == tree["cover_cfg"].read_bytes()

    assert len(assemble_calls) == 1
    assert assemble_calls[0]["parts"] == [
        ("cavity", geometry / "parts" / "cavity" / "optimized.step"),
        ("cover", geometry / "parts" / "cover" / "optimized.step"),
    ]
    assert assemble_calls[0]["output"] == geometry / "final.step"
    assert (geometry / "final.step").read_bytes() == b"final-assembly-step-bytes"

    # 目录与产物
    assert (geometry / "assembly.yaml").is_file()
    assert (geometry / "gate1_decisions.yaml").is_file()
    assert (geometry / "assembly_manifest.json").is_file()
    assert (geometry / "optimization_summary.json").is_file()
    for role in ("cavity", "cover"):
        assert (geometry / "parts" / role / "source.stp").is_file()
        assert (geometry / "parts" / role / "optimized.step").is_file()
        assert (geometry / "parts" / role / "optimization_result.json").is_file()

    summary = json.loads((geometry / "optimization_summary.json").read_text(encoding="utf-8"))
    assert summary["parts"]["cavity"]["status"] == "succeeded"
    assert summary["parts"]["cover"]["summary"] == {"role": "cover"}
    assert "cavity: cavity warning" in summary["warnings"]
    assert "cover: cover warning" in summary["warnings"]

    manifest = json.loads((geometry / "assembly_manifest.json").read_text(encoding="utf-8"))
    assert manifest["assembly_id"] == "dz098_power_supply"
    assert manifest["operation"] == "compound"
    assert [p["id"] for p in manifest["parts"]] == ["cavity", "cover"]
    assert manifest["parts"][1]["decision"] == "custom"
    assert manifest["parts"][1]["config"]["path"] == "01_geometry/geom/cover.yaml"
    assert manifest["parts"][1]["request"] == "只删小圆角和碎面，保留倒角"
    assert manifest["parts"][0]["signature"]["volume_raw"] == 184086.7

    case_data = yaml.safe_load(
        (study_dir / "03_case" / "case.yaml").read_text(encoding="utf-8")
    )
    assert case_data["model"]["file"] == "../01_geometry/final.step"
    assert case_data["mesh"] == {"decision": "ask"}
    assert case_data["selection_rules"] == {
        "body:cover": {"mode": "body_ids", "ids": [0]},
        "body:cavity": {"mode": "body_ids", "ids": [1]},
    }
    assert "materials" not in case_data and "supports" not in case_data

    study = load_study(study_dir)
    assert study["model"]["kind"] == "assembly"
    assert study["model"]["optimized"] is True
    assert [p["id"] for p in study["model"]["parts"]] == ["cavity", "cover"]
    assert study["geometry_gate"]["decision"] == "per_part"
    assert study["geometry_gate"]["per_part"]["cavity"] == {
        "choice": "conservative",
        "mode": "structural",
        "config": None,
        "request": None,
    }
    assert study["geometry_gate"]["per_part"]["cover"]["choice"] == "custom"
    assert study["geometry_gate"]["per_part"]["cover"]["config"] == "01_geometry/geom/cover.yaml"
    assert study["inventory"]["body_roles"] == {"0": "cover", "1": "cavity"}
    status = study_status(study_dir)
    assert status["status"] == "ok"
    assert status["stale_reasons"] == []
    assert result["study"] == study


def test_start_case_assembly_skip_part_uses_source_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    tree["decisions"].write_text(
        "schema_version: '1.0'\ndecisions:\n"
        "  cavity: {choice: skip}\n"
        "  cover: {choice: conservative, mode: thermal-steady}\n",
        encoding="utf-8",
    )
    optimize_calls: list[dict[str, Any]] = []
    assemble_calls: list[dict[str, Any]] = []
    _install_fake_geometry(
        monkeypatch,
        tree,
        optimize_calls=optimize_calls,
        assemble_calls=assemble_calls,
    )
    result = start_case_assembly(
        tree["assembly"],
        decisions_path=tree["decisions"],
        study_id="mixed",
        study_root=tree["study_root"],
    )
    study_dir = Path(result["study_dir"])
    geometry = study_dir / "01_geometry"
    assert len(optimize_calls) == 1 and optimize_calls[0]["role"] == "cover"
    assert optimize_calls[0]["mode"] == "thermal-steady"
    assert assemble_calls[0]["parts"][0] == ("cavity", geometry / "parts" / "cavity" / "source.stp")
    assert assemble_calls[0]["parts"][1] == ("cover", geometry / "parts" / "cover" / "optimized.step")
    assert not (geometry / "parts" / "cavity" / "optimized.step").exists()
    assert not (geometry / "parts" / "cavity" / "optimization_result.json").exists()
    study = load_study(study_dir)
    assert study["model"]["optimized"] is True
    cavity_record = study["model"]["parts"][0]
    assert cavity_record["decision"] == "skip" and cavity_record["optimized"] is False
    assert cavity_record["output"]["path"] == "01_geometry/parts/cavity/source.stp"
    assert study["geometry_gate"]["per_part"]["cavity"]["mode"] is None


def test_start_case_assembly_rejects_before_creating_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    study_root = tree["study_root"]
    inspect_calls: list[Path] = []
    _install_fake_geometry(monkeypatch, tree, inspect_calls=inspect_calls, solid_counts={"cavity": 2, "cover": 1})
    with pytest.raises(ValueError, match="恰好包含 1 个实体"):
        start_case_assembly(
            tree["assembly"],
            decisions_path=tree["decisions"],
            study_id="multi_solid",
            study_root=study_root,
        )
    assert not (study_root / "multi_solid").exists()

    # 缺少决策：在建目录前拒绝，且不会调用 inspect
    inspect_calls.clear()
    bad_decisions = _write(
        tmp_path / "partial.yaml",
        "schema_version: '1.0'\ndecisions:\n  cavity: {choice: skip}\n",
    )
    with pytest.raises(AssemblyInputError, match="缺少子零件决策"):
        start_case_assembly(
            tree["assembly"],
            decisions_path=bad_decisions,
            study_id="missing_decision",
            study_root=study_root,
        )
    assert inspect_calls == []
    assert not (study_root / "missing_decision").exists()


def test_start_case_assembly_failure_cleans_study_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    _install_fake_geometry(monkeypatch, tree, optimize_error_on="cover")
    with pytest.raises(GeometryOptimizationError, match="cover optimizer exploded"):
        start_case_assembly(
            tree["assembly"],
            decisions_path=tree["decisions"],
            study_id="opt_fail",
            study_root=tree["study_root"],
        )
    assert not (tree["study_root"] / "opt_fail").exists()


def test_start_case_assembly_subdirectory_failure_leaves_no_residue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    _install_fake_geometry(monkeypatch, tree)
    study_root = tree["study_root"]
    real_mkdir = Path.mkdir

    def failing_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == "03_case" and "dir_fail" in str(self):
            raise OSError("simulated subdir mkdir failure")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    with pytest.raises(OSError, match="simulated subdir mkdir failure"):
        start_case_assembly(
            tree["assembly"],
            decisions_path=tree["decisions"],
            study_id="dir_fail",
            study_root=study_root,
        )
    assert not (study_root / "dir_fail").exists()


def test_start_case_assembly_mid_pipeline_failure_cleans_partial_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    _install_fake_geometry(monkeypatch, tree)
    study_root = tree["study_root"]
    real_mkdir = Path.mkdir

    def failing_mkdir(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name == "parts" and "mid_fail" in str(self):
            raise OSError("simulated parts directory failure")
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", failing_mkdir)
    with pytest.raises(OSError, match="simulated parts directory failure"):
        start_case_assembly(
            tree["assembly"],
            decisions_path=tree["decisions"],
            study_id="mid_fail",
            study_root=study_root,
        )
    assert not (study_root / "mid_fail").exists()


def test_start_case_assembly_failure_on_assemble_or_mapping_cleans_study_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    _install_fake_geometry(
        monkeypatch,
        tree,
        assemble_error=GeometryOptimizationError("assemble exploded"),
    )
    with pytest.raises(GeometryOptimizationError, match="assemble exploded"):
        start_case_assembly(
            tree["assembly"],
            decisions_path=tree["decisions"],
            study_id="asm_fail",
            study_root=tree["study_root"],
        )
    assert not (tree["study_root"] / "asm_fail").exists()

    # 盘点指纹对不上 → RuntimeError 且清理 study 目录
    tree2 = _make_assembly_tree(tmp_path / "mapping")
    _install_fake_geometry(monkeypatch, tree2)

    def bad_inventory(model_path: Any, **kwargs: Any) -> Path:
        output = Path(kwargs["output_path"])
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": "1.0",
            "model_sha256": _sha_file(Path(model_path)),
            "bodies": [
                {"index": 0, "volume_raw": 1.0, "face_count": 1, "vertex_count": 1},
                {"index": 1, "volume_raw": 2.0, "face_count": 1, "vertex_count": 1},
            ],
        }
        output.write_text(json.dumps(payload), encoding="utf-8")
        return output

    monkeypatch.setattr(pipeline, "run_inventory_for_model", bad_inventory)
    with pytest.raises(RuntimeError, match="无法唯一匹配盘点实体"):
        start_case_assembly(
            tree2["assembly"],
            decisions_path=tree2["decisions"],
            study_id="map_fail",
            study_root=tree2["study_root"],
        )
    assert not (tree2["study_root"] / "map_fail").exists()


def test_start_case_assembly_cli_validation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from cae_auto.cli import main as cli_main

    tree = _make_assembly_tree(tmp_path)
    rc = cli_main(
        ["start-case", "--assembly", str(tree["assembly"]), "--study-id", "cli_missing_dec"]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected" and "--decisions" in payload["error"]

    rc = cli_main(
        [
            "start-case",
            "--assembly",
            str(tree["assembly"]),
            "--decisions",
            str(tree["decisions"]),
            "--decision",
            "skip",
            "--study-id",
            "cli_conflict",
        ]
    )
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert "不接受 --decision" in payload["error"]

    rc = cli_main(["start-case", str(tree["cavity"]), "--study-id", "cli_no_decision"])
    assert rc == 2
    payload = json.loads(capsys.readouterr().out)
    assert "--decision" in payload["error"]


def test_assembly_provenance_roundtrip_and_manifest_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    raw = yaml.safe_load(tree["assembly"].read_text(encoding="utf-8"))
    raw["parts"][1]["provenance"] = {
        "source_solid_count": 3,
        "kept_solids": [0],
        "dropped_solids": [
            {"index": 1, "volume_raw": 73.63, "reason": "ignore small block 1"},
            {"index": 2, "volume_raw": 73.63, "reason": "ignore small block 2"},
        ],
        "transform": {
            "type": "rigid",
            "rotation_deg_xyz": [90.0, 0.0, 0.0],
            "translation_mm": [0.0, 0.0, 0.0],
            "rationale": "align cover to cavity top recess",
        },
        "confirmed_by": "tester",
    }
    tree["assembly"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    loaded = load_assembly_file(tree["assembly"])
    provenance = loaded.parts[1].provenance
    assert provenance is not None
    assert provenance.source_solid_count == 3
    assert provenance.kept_solids == [0]
    assert [item.index for item in provenance.dropped_solids] == [1, 2]
    assert provenance.transform is not None
    assert provenance.transform.rotation_deg_xyz == [90.0, 0.0, 0.0]
    assert provenance.confirmed_by == "tester"

    _install_fake_geometry(monkeypatch, tree)
    result = start_case_assembly(
        tree["assembly"],
        decisions_path=tree["decisions"],
        study_id="provenance_asm",
        study_root=tree["study_root"],
    )
    assert result["status"] == "succeeded"
    manifest = json.loads(
        (Path(result["study_dir"]) / "01_geometry" / "assembly_manifest.json").read_text(
            encoding="utf-8"
        )
    )
    rec = manifest["parts"][1]["provenance"]
    assert rec["kept_solids"] == [0]
    assert rec["dropped_solids"][0]["reason"] == "ignore small block 1"
    assert rec["transform"]["rotation_deg_xyz"] == [90.0, 0.0, 0.0]
    assert rec["confirmed_by"] == "tester"
    assert manifest["parts"][0]["provenance"] is None


def test_assembly_provenance_rejects_invalid_selection_and_missing_confirmer(
    tmp_path: Path,
) -> None:
    tree = _make_assembly_tree(tmp_path)
    raw = yaml.safe_load(tree["assembly"].read_text(encoding="utf-8"))
    bad = {
        "source_solid_count": 2,
        "kept_solids": [0, 1],
        "dropped_solids": [{"index": 1, "reason": "overlap"}],
        "confirmed_by": "tester",
    }
    raw["parts"][1]["provenance"] = bad
    tree["assembly"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(AssemblyInputError, match="重叠"):
        load_assembly_file(tree["assembly"])

    bad2 = dict(bad)
    bad2["kept_solids"] = [0]
    bad2["dropped_solids"] = [{"index": 5, "reason": "out of range"}]
    raw["parts"][1]["provenance"] = bad2
    tree["assembly"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(AssemblyInputError, match="超出"):
        load_assembly_file(tree["assembly"])

    bad3 = {
        "source_solid_count": 1,
        "kept_solids": [0],
        "dropped_solids": [],
    }
    raw["parts"][1]["provenance"] = bad3
    tree["assembly"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(AssemblyInputError):
        load_assembly_file(tree["assembly"])


def test_start_case_assembly_records_summary_and_rebased_self_contained_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    _install_fake_geometry(monkeypatch, tree)
    source_manifest_sha = _sha_file(tree["assembly"])
    source_decisions_sha = _sha_file(tree["decisions"])
    result = start_case_assembly(
        tree["assembly"],
        decisions_path=tree["decisions"],
        study_id="rebased_asm",
        study_root=tree["study_root"],
    )
    study_dir = Path(result["study_dir"])
    geometry = study_dir / "01_geometry"
    study = load_study(study_dir)
    summary_path = geometry / "optimization_summary.json"
    assert study["model"]["assembly"]["optimization_summary"] == {
        "path": "01_geometry/optimization_summary.json",
        "sha256": _sha_file(summary_path),
    }
    manifest = json.loads((geometry / "assembly_manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifests"]["assembly"] == {
        "path": "01_geometry/assembly.yaml",
        "sha256": _sha_file(geometry / "assembly.yaml"),
        "source_path": str(tree["assembly"].resolve()),
        "source_sha256": source_manifest_sha,
        "rebased": True,
    }
    assert manifest["manifests"]["decisions"] == {
        "path": "01_geometry/gate1_decisions.yaml",
        "sha256": _sha_file(geometry / "gate1_decisions.yaml"),
        "source_path": str(tree["decisions"].resolve()),
        "source_sha256": source_decisions_sha,
        "rebased": True,
    }

    # 原始 input 目录移走后，study 内的副本仍可独立重新加载。
    input_dir = tree["root"] / "input"
    moved = tree["root"] / "input_moved_away"
    input_dir.rename(moved)
    try:
        staged = load_assembly_file(geometry / "assembly.yaml")
        staged_decisions = load_decisions_file(
            geometry / "gate1_decisions.yaml", staged
        )
    finally:
        moved.rename(input_dir)
    assert [part.id for part in staged.parts] == ["cavity", "cover"]
    for part in staged.parts:
        assert part.file.is_relative_to(geometry)  # type: ignore[attr-defined]
        assert part.file.is_file()
    cover = next(item for item in staged_decisions.parts if item.part_id == "cover")
    assert cover.config_path == geometry / "geom" / "cover.yaml"
    assert cover.config_path.is_file()


def test_start_case_assembly_existing_study_rejected_before_inspect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _make_assembly_tree(tmp_path)
    inspect_calls: list[Path] = []
    _install_fake_geometry(monkeypatch, tree, inspect_calls=inspect_calls)
    study_root = tree["study_root"]
    existing = study_root / "already_exists"
    existing.mkdir(parents=True)
    (existing / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError, match="已存在"):
        start_case_assembly(
            tree["assembly"],
            decisions_path=tree["decisions"],
            study_id="already_exists",
            study_root=study_root,
        )
    assert inspect_calls == []
    assert sorted(path.name for path in existing.iterdir()) == ["keep.txt"]


def test_assembly_provenance_requires_complete_solid_coverage(
    tmp_path: Path,
) -> None:
    tree = _make_assembly_tree(tmp_path)
    raw = yaml.safe_load(tree["assembly"].read_text(encoding="utf-8"))
    raw["parts"][1]["provenance"] = {
        "source_solid_count": 3,
        "kept_solids": [0],
        "dropped_solids": [{"index": 1, "reason": "only one dropped"}],
        "confirmed_by": "tester",
    }
    tree["assembly"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(AssemblyInputError, match="未说明实体数=1"):
        load_assembly_file(tree["assembly"])


@pytest.mark.parametrize(
    "raw_path, message",
    [
        ("{absolute}", "禁止绝对路径"),
        ("~/cavity.stp", "不允许使用 ~"),
        ("../input/cavity.stp", "禁止包含 '\\.\\.'"),
        ("sub/../../cavity.stp", "禁止包含 '\\.\\.'"),
    ],
)
def test_assembly_manifest_rejects_escaping_part_paths(
    tmp_path: Path, raw_path: str, message: str
) -> None:
    tree = _make_assembly_tree(tmp_path)
    raw = yaml.safe_load(tree["assembly"].read_text(encoding="utf-8"))
    raw["parts"][0]["file"] = raw_path.format(absolute=tree["cavity"].resolve())
    tree["assembly"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(AssemblyInputError, match=message):
        load_assembly_file(tree["assembly"])


@pytest.mark.parametrize(
    "raw_path, message",
    [
        ("{absolute}", "禁止绝对路径"),
        ("~/cover.yaml", "不允许使用 ~"),
        ("../input/geom/cover.yaml", "禁止包含 '\\.\\.'"),
    ],
)
def test_decisions_reject_escaping_config_paths(
    tmp_path: Path, raw_path: str, message: str
) -> None:
    tree = _make_assembly_tree(tmp_path)
    assembly = load_assembly_file(tree["assembly"])
    raw = yaml.safe_load(tree["decisions"].read_text(encoding="utf-8"))
    raw["decisions"]["cover"]["config"] = raw_path.format(
        absolute=tree["cover_cfg"].resolve()
    )
    tree["decisions"].write_text(
        yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    with pytest.raises(AssemblyInputError, match=message):
        load_decisions_file(tree["decisions"], assembly)
