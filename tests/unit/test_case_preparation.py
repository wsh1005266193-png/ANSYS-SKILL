from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from cae_auto import case_preparation as prep
from cae_auto import geometry_optimization as geo
from cae_auto.case_preparation import prepare_case
from cae_auto.cli import main as cli_main
from cae_auto.contract import load_case_file
from cae_auto.contract.models import GeometryOptimizationSpec
from cae_auto.pipeline import (
    UnsupportedPipelineCase,
    geometry_optimization_gate,
    preview_case,
    run_case,
)
from cae_auto.run_manifest import sha256_file

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"


# ---------------------------------------------------------------------------
# 夹具：一个带固定面 / 载荷面 / 两个小圆角的板，离线模拟"去特征后面 ID 漂移"
# ---------------------------------------------------------------------------

_FACES_BEFORE = [
    (1, (0.0, 0.0, 0.0), 100.0),      # face:F_fixed
    (2, (50.0, 0.0, 0.0), 20.0),      # face:F_load
    (3, (10.0, 10.0, 0.0), 1.0),      # 小圆角，优化时被删
    (4, (20.0, 10.0, 0.0), 1.0),      # 小圆角，优化时被删
    (5, (0.0, 0.0, 5.0), 500.0),
    (6, (0.0, 0.0, -5.0), 500.0),
]
# 优化后固定面 1 -> 4、载荷面 2 -> 5，两个圆角消失
_FACES_AFTER = [
    (4, (0.0, 0.0, 0.0), 100.0),
    (5, (50.0, 0.0, 0.0), 20.0),
    (1, (0.0, 0.0, 5.0), 500.0),
    (2, (0.0, 0.0, -5.0), 500.0),
]


def _inventory(model_sha: str, faces, *, body_index: int = 0, extra_face: dict | None = None) -> dict:
    records = []
    for face_id, centroid, area in faces:
        record = {
            "id": face_id,
            "area_raw": area,
            "centroid_raw": list(centroid),
            "surface_type": "Plane",
        }
        records.append(record)
    return {
        "schema_version": "1.0",
        "model_sha256": model_sha,
        "body_count": 1,
        "bodies": [
            {
                "index": body_index,
                "name": "part",
                "suppressed": False,
                "volume_raw": 1000.0,
                "face_count": len(records),
                "faces": records,
            }
        ],
    }


def _case_dict(**extra) -> dict:
    case = {
        "schema_version": "1.0",
        "case_id": "prep_case",
        "title": "prepare-case 离线测试",
        "model": {"file": "model.step", "units": "mm"},
        "materials": [
            {
                "target": "body:part",
                "grade": "AL",
                "properties": {
                    "youngs_modulus_Pa": 70.0e9,
                    "poisson_ratio": 0.33,
                    "density_kg_m3": 2700.0,
                },
            }
        ],
        "supports": [{"type": "fixed", "target": "face:F_fixed"}],
        "loads": [{"type": "force", "target": "face:F_load", "vector_N": [0.0, 0.0, -100.0]}],
        "requested_metrics": [],
        "selection_rules": {
            "body:part": {"mode": "body_ids", "ids": [0]},
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "face:F_load": {"mode": "face_ids", "ids": [2]},
        },
    }
    case.update(extra)
    return case


def _write_case(directory: Path, case: dict, name: str = "case.yaml") -> Path:
    path = directory / name
    path.write_text(yaml.safe_dump(case, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _write_model(directory: Path, name: str = "model.step") -> Path:
    model = directory / name
    model.write_bytes(b"fake step for offline tests")
    return model


class _FakeOptimizer:
    """记录调用参数，写出假的优化 STEP，并返回与真实桥接层相同结构的 outcome。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, model_path, output_path, *, mode=None, config_path=None, timeout_s=300):
        self.calls.append(
            {
                "model": Path(model_path),
                "output": Path(output_path),
                "mode": mode,
                "config": None if config_path is None else Path(config_path),
                "timeout": timeout_s,
            }
        )
        output = Path(output_path)
        output.write_bytes(b"fake optimized step for offline tests")
        return geo.GeometryOptimizationOutcome(
            output=str(output),
            mode=mode or "structural",
            counts_before={"solids": 1, "faces": len(_FACES_BEFORE)},
            counts_after={"solids": 1, "faces": len(_FACES_AFTER)},
            removed_feature_count=2,
            warnings=(),
            optimizer_root="fake-root",
            summary={"status": "succeeded"},
        )


class _FakeRunner:
    """替代真实 Workbench 盘点：按给定面表写出带模型指纹的 inventory。"""

    def __init__(self, faces_after, *, faces_before=None) -> None:
        self.faces_after = faces_after
        self.faces_before = faces_before or _FACES_BEFORE
        self.calls: list[dict] = []

    def __call__(self, case_path, *, run_id, output_path=None, run_root=None):
        self.calls.append(
            {"case": Path(case_path), "run_id": run_id, "output": output_path}
        )
        case = load_case_file(case_path)
        faces = self.faces_before if run_id.endswith("_source") else self.faces_after
        data = _inventory(sha256_file(case.model_path), faces)
        target = Path(output_path) if output_path else Path(case_path).parent / "observed_inventory.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding="utf-8")
        return target


def _optimize_setup(tmp_path: Path, **case_extra):
    model = _write_model(tmp_path)
    case_path = _write_case(tmp_path, _case_dict(**case_extra))
    source_inventory = tmp_path / "observed_inventory.json"
    source_inventory.write_text(json.dumps(_inventory(sha256_file(model), _FACES_BEFORE)), encoding="utf-8")
    return case_path, model, source_inventory


# ---------------------------------------------------------------------------
# 契约与决策门
# ---------------------------------------------------------------------------


def test_geometry_block_defaults_and_validation() -> None:
    spec = GeometryOptimizationSpec()
    assert spec.decision == "ask"
    assert spec.mode is None and spec.config is None
    assert spec.source_model_sha256 is None and spec.prepared_model_sha256 is None
    with pytest.raises(ValueError, match="decision"):
        GeometryOptimizationSpec(decision="maybe")
    with pytest.raises(ValueError, match="mode"):
        GeometryOptimizationSpec(mode="coupled")
    with pytest.raises(ValueError, match="prepared_model_sha256"):
        GeometryOptimizationSpec(prepared_model_sha256="abc")


def test_legacy_case_without_geometry_block_is_unchanged(tmp_path: Path) -> None:
    legacy = load_case_file(BENCH / "cantilever_static" / "case.yaml").case
    assert legacy.geometry_optimization is None
    _write_model(tmp_path)
    assert load_case_file(_write_case(tmp_path, _case_dict())).case.geometry_optimization is None


def test_geometry_block_rejects_unknown_fields_and_values(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="geometry_optimization.decision"):
        load_case_file(
            _write_case(
                tmp_path,
                _case_dict(geometry_optimization={"decision": "later"}),
                name="bad_decision.yaml",
            )
        )
    with pytest.raises(ValueError, match="unknown_field"):
        load_case_file(
            _write_case(
                tmp_path,
                _case_dict(geometry_optimization={"decision": "skip", "unknown_field": 1}),
                name="bad_field.yaml",
            )
        )


def test_gate_reports_pending_only_for_ask() -> None:
    base = load_case_file(BENCH / "cantilever_static" / "case.yaml").case
    legacy = geometry_optimization_gate(base)
    assert legacy["declared"] is False
    assert legacy["decision"] == "skip" and legacy["pending"] is False
    assert legacy["recommended_mode"] == "structural"
    assert "未声明" in legacy["note"]
    asking = geometry_optimization_gate(
        base.model_copy(update={"geometry_optimization": GeometryOptimizationSpec()})
    )
    assert asking["declared"] is True and asking["pending"] is True
    assert asking["options"] == ["skip", "optimize"]
    assert "询问用户" in asking["note"]
    skipping = geometry_optimization_gate(
        base.model_copy(update={"geometry_optimization": GeometryOptimizationSpec(decision="skip")})
    )
    assert skipping["pending"] is False and "已决定不做" in skipping["note"]
    optimizing = geometry_optimization_gate(
        base.model_copy(
            update={"geometry_optimization": GeometryOptimizationSpec(decision="optimize", mode="structural")}
        )
    )
    assert optimizing["pending"] is False and optimizing["mode"] == "structural"
    assert "prepare-case" in optimizing["note"]


def test_recommended_mode_follows_analysis_family() -> None:
    thermal = load_case_file(BENCH / "thermal_case" / "case.yaml").case
    assert geometry_optimization_gate(thermal)["recommended_mode"] == "thermal-steady"
    static = load_case_file(BENCH / "cantilever_static" / "case.yaml").case
    assert geometry_optimization_gate(static)["recommended_mode"] == "structural"


def _dumped(tmp_path: Path, case, name: str = "case.yaml") -> Path:
    data = case.model_dump(mode="json")
    data["model"]["file"] = str(
        (BENCH / "cantilever_loads_case" / data["model"]["file"]).resolve()
    )
    return _write_case(tmp_path, data, name)


def test_plan_blocks_pending_ask_and_keeps_legacy_cases_unchanged(tmp_path: Path) -> None:
    fixture = BENCH / "cantilever_loads_case"
    inventory = fixture / "observed_inventory.json"
    legacy = preview_case(fixture / "case.yaml")
    assert legacy["geometry_optimization_gate"]["decision"] == "skip"
    assert legacy["geometry_optimization_gate"]["declared"] is False
    assert legacy["one_shot_supported"] is True

    base = load_case_file(fixture / "case.yaml").case
    asking_path = _dumped(tmp_path, base.model_copy(update={"geometry_optimization": GeometryOptimizationSpec()}))
    asking = preview_case(asking_path, inventory_path=inventory)
    gate = asking["geometry_optimization_gate"]
    assert gate["pending"] is True and gate["declared"] is True
    assert asking["one_shot_supported"] is False
    assert any("decision=ask" in blocker for blocker in asking["blockers"])

    resolved_path = _dumped(
        tmp_path,
        base.model_copy(update={"geometry_optimization": GeometryOptimizationSpec(decision="skip")}),
        name="skip.yaml",
    )
    resolved = preview_case(resolved_path, inventory_path=inventory)
    assert resolved["one_shot_supported"] is True
    assert resolved["geometry_optimization_gate"]["pending"] is False


def test_cli_plan_exits_3_only_when_decision_pending(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fixture = BENCH / "cantilever_loads_case"
    assert cli_main(["plan", str(fixture / "case.yaml")]) == 0
    capsys.readouterr()
    base = load_case_file(fixture / "case.yaml").case
    asking_path = _dumped(tmp_path, base.model_copy(update={"geometry_optimization": GeometryOptimizationSpec()}))
    assert cli_main(["plan", str(asking_path), "--inventory", str(fixture / "observed_inventory.json")]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["geometry_optimization_gate"]["pending"] is True


# ---------------------------------------------------------------------------
# run-case 的两道防线
# ---------------------------------------------------------------------------


def test_run_case_rejects_pending_ask_before_touching_inventory(tmp_path: Path) -> None:
    fixture = BENCH / "cantilever_loads_case"
    base = load_case_file(fixture / "case.yaml").case
    asking_path = _dumped(tmp_path, base.model_copy(update={"geometry_optimization": GeometryOptimizationSpec()}))
    with pytest.raises(UnsupportedPipelineCase, match="ask"):
        run_case(asking_path, run_id="r01", run_root=tmp_path / "runs")


def test_run_case_rejects_prepared_model_hash_mismatch(tmp_path: Path) -> None:
    fixture = BENCH / "cantilever_loads_case"
    base = load_case_file(fixture / "case.yaml").case
    stale = base.model_copy(
        update={
            "geometry_optimization": GeometryOptimizationSpec(
                decision="skip", prepared_model_sha256="0" * 64
            )
        }
    )
    stale_path = _dumped(tmp_path, stale)
    with pytest.raises(ValueError, match="prepared_model_sha256"):
        run_case(
            stale_path,
            run_id="r01",
            inventory_path=fixture / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )


def test_run_case_accepts_derived_case_with_matching_hash(tmp_path: Path) -> None:
    fixture = BENCH / "cantilever_loads_case"
    base = load_case_file(fixture / "case.yaml").case
    model_sha = sha256_file(fixture / base.model.file)
    derived = base.model_copy(
        update={
            "geometry_optimization": GeometryOptimizationSpec(
                decision="skip", prepared_model_sha256=model_sha
            )
        }
    )
    derived_path = _dumped(tmp_path, derived)
    existing = tmp_path / "runs" / base.case_id / "r_exists"
    existing.mkdir(parents=True)
    # 模型指纹校验、ask 门、inventory 绑定全部通过后，才会在创建运行目录时停在这里
    with pytest.raises(FileExistsError, match="拒绝复用"):
        run_case(
            derived_path,
            run_id="r_exists",
            inventory_path=fixture / "observed_inventory.json",
            run_root=tmp_path / "runs",
        )


# ---------------------------------------------------------------------------
# prepare-case：skip
# ---------------------------------------------------------------------------


def test_prepare_skip_writes_derived_case_and_leaves_source_untouched(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    case_path = _write_case(
        tmp_path, _case_dict(geometry_optimization={"decision": "ask", "mode": "structural"})
    )
    original = case_path.read_bytes()
    runs = tmp_path / "runs"
    outcome = prepare_case(case_path, run_id="p01", decision="skip", run_root=runs)
    assert outcome.status == "succeeded" and outcome.decision == "skip"
    assert outcome.declared_decision == "ask" and outcome.assumptions == ()
    assert Path(outcome.prepared_case) == (
        runs / "prep_case" / "prepare_p01" / "case_prepared.yaml"
    ).resolve()
    assert case_path.read_bytes() == original
    derived = load_case_file(outcome.prepared_case).case
    assert derived.geometry_optimization is not None
    assert derived.geometry_optimization.decision == "skip"
    assert derived.geometry_optimization.prepared_model_sha256 == sha256_file(model)
    assert derived.geometry_optimization.mode == "structural"
    assert Path(derived.model.file) == model.resolve()
    assert derived.selection_rules == load_case_file(case_path).case.selection_rules
    assert outcome.inventory_path is None
    with pytest.raises(FileExistsError, match="拒绝复用"):
        prepare_case(case_path, run_id="p01", decision="skip", run_root=runs)


def test_prepare_requires_explicit_decision_when_case_asks(tmp_path: Path) -> None:
    case_path, _model, _inventory = _optimize_setup(
        tmp_path, geometry_optimization={"decision": "ask"}
    )
    with pytest.raises(ValueError, match="--decision"):
        prepare_case(case_path, run_id="p01", run_root=tmp_path / "runs")
    with pytest.raises(ValueError, match="skip 或 optimize"):
        prepare_case(case_path, run_id="p02", decision="maybe", run_root=tmp_path / "runs")
    assert not (tmp_path / "runs").exists()


def test_prepare_skip_carries_matching_inventory_only(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    case_path = _write_case(tmp_path, _case_dict())
    stale = tmp_path / "observed_inventory.json"
    runs = tmp_path / "runs"
    stale.write_text(json.dumps(_inventory("f" * 64, _FACES_BEFORE)), encoding="utf-8")
    skipped = prepare_case(case_path, run_id="p01", decision="skip", run_root=runs)
    assert skipped.inventory_path is None
    assert any("指纹不一致" in warning for warning in skipped.warnings)
    stale.write_text(json.dumps(_inventory(sha256_file(model), _FACES_BEFORE)), encoding="utf-8")
    carried = prepare_case(case_path, run_id="p02", decision="skip", run_root=runs)
    assert Path(carried.inventory_path) == (
        runs / "prep_case" / "prepare_p02" / "observed_inventory.json"
    ).resolve()
    assert Path(carried.inventory_path).is_file()


def test_prepare_records_override_and_validates_inputs(tmp_path: Path) -> None:
    _write_model(tmp_path)
    case_path = _write_case(
        tmp_path,
        _case_dict(
            geometry_optimization={
                "decision": "optimize",
                "mode": "structural",
                "config": "geom.yaml",
            }
        ),
    )
    (tmp_path / "geom.yaml").write_text("mode: structural\n", encoding="utf-8")
    runs = tmp_path / "runs"
    # case 写的是 optimize，用户临时改主意选了不优化：按显式参数执行并留痕
    overridden = prepare_case(case_path, run_id="p01", decision="skip", run_root=runs)
    assert overridden.decision == "skip" and overridden.declared_decision == "optimize"
    assert len(overridden.assumptions) == 1 and "geometry_decision_override" in overridden.assumptions[0]
    assert overridden.config == str((tmp_path / "geom.yaml").resolve())
    with pytest.raises(ValueError, match="run_id"):
        prepare_case(case_path, run_id="bad id", decision="skip", run_root=runs)
    with pytest.raises(ValueError, match="timeout_s"):
        prepare_case(case_path, run_id="p03", decision="skip", run_root=runs, timeout_s=0)


# ---------------------------------------------------------------------------
# prepare-case：optimize
# ---------------------------------------------------------------------------


def test_prepare_optimize_remaps_face_ids_and_derives_case(tmp_path: Path) -> None:
    case_path, model, _inventory_path = _optimize_setup(tmp_path)
    runs = tmp_path / "runs"
    optimizer = _FakeOptimizer()
    runner = _FakeRunner(_FACES_AFTER)
    outcome = prepare_case(
        case_path,
        run_id="p01",
        decision="optimize",
        mode="structural",
        run_root=runs,
        optimizer=optimizer,
        inventory_runner=runner,
    )
    assert outcome.status == "succeeded", outcome.error
    run_dir = runs / "prep_case" / "prepare_p01"
    # 优化器收到的是合并后的配置（含自动保护区），原模型不被改写
    assert len(optimizer.calls) == 1
    call = optimizer.calls[0]
    assert call["model"] == model.resolve()
    assert call["output"] == run_dir / "optimized.step"
    assert call["mode"] == "structural"
    assert call["config"] == run_dir / "geom_config.yaml"
    merged = yaml.safe_load(call["config"].read_text(encoding="utf-8"))
    regions = merged["protected_regions"]
    assert [region["name"] for region in regions] == [
        "auto_support_face_F_fixed_1",
        "auto_load_face_F_load_2",
    ]
    assert [region["kind"] for region in regions] == ["constraint", "load"]
    assert regions[0]["sphere"]["center"] == [0.0, 0.0, 0.0]
    assert regions[1]["sphere"]["radius"] == pytest.approx(0.05)
    assert regions[0]["sphere"]["radius"] == pytest.approx(0.01 * (100.0 / 3.141592653589793) ** 0.5)
    # 只对派生 case 盘点了一次，且是对优化后的模型
    assert [item["run_id"] for item in runner.calls] == ["p01_prepared"]
    # 派生 case：决定已固化、面 ID 已重映射、模型指纹已记录
    derived = load_case_file(outcome.prepared_case).case
    block = derived.geometry_optimization
    assert block is not None and block.decision == "optimize" and block.mode == "structural"
    assert block.source_model_sha256 == sha256_file(model)
    assert block.prepared_model_sha256 == sha256_file(run_dir / "optimized.step")
    assert block.config == str(run_dir / "geom_config.yaml")
    assert derived.model.file == str(run_dir / "optimized.step")
    assert derived.selection_rules["face:F_fixed"].ids == [4]
    assert derived.selection_rules["face:F_load"].ids == [5]
    assert derived.selection_rules["body:part"].ids == [0]
    report = {entry["selector"]: entry for entry in outcome.selector_remap}
    assert report["face:F_fixed"]["status"] == "remapped"
    assert report["face:F_fixed"]["old_face_ids"] == [1] and report["face:F_fixed"]["new_face_ids"] == [4]
    assert report["body:part"]["status"] == "verified"
    assert outcome.failed_selectors == ()
    assert outcome.protected_regions == tuple(regions)
    assert outcome.inventory_path == str(run_dir / "observed_inventory.json")
    assert json.loads((run_dir / "preparation_result.json").read_text(encoding="utf-8"))["status"] == "succeeded"
    assert "small_holes" in " ".join(outcome.warnings)
    # 端到端：派生 case 通过 run-case 的 ask 门、指纹校验与 inventory 绑定
    existing = runs / "prep_case" / "r01"
    existing.mkdir()
    with pytest.raises(FileExistsError, match="拒绝复用"):
        run_case(outcome.prepared_case, run_id="r01", run_root=runs)


def test_prepare_optimize_failure_marks_derived_case_unusable(tmp_path: Path) -> None:
    case_path, _model, _inventory_path = _optimize_setup(tmp_path)
    # 载荷面被优化改掉：新模型里找不到质心 / 面积一致的 face 2
    damaged = [(4, (0.0, 0.0, 0.0), 100.0), (5, (50.0, 0.0, 0.0), 18.0)] + _FACES_AFTER[2:]
    outcome = prepare_case(
        case_path,
        run_id="p01",
        decision="optimize",
        mode="structural",
        run_root=tmp_path / "runs",
        optimizer=_FakeOptimizer(),
        inventory_runner=_FakeRunner(damaged),
    )
    assert outcome.status == "failed"
    assert outcome.failed_selectors == ("face:F_load",)
    assert "face:F_load" in outcome.error and "找不到" in outcome.error
    derived = load_case_file(outcome.prepared_case).case
    assert derived.geometry_optimization is not None
    assert derived.geometry_optimization.decision == "ask"
    with pytest.raises(UnsupportedPipelineCase, match="ask"):
        run_case(outcome.prepared_case, run_id="r01", run_root=tmp_path / "runs")
    result = json.loads(
        (tmp_path / "runs" / "prep_case" / "prepare_p01" / "preparation_result.json").read_text(
            encoding="utf-8"
        )
    )
    assert result["status"] == "failed" and result["failed_selectors"] == ["face:F_load"]


def test_prepare_optimize_keeps_unreferenced_broken_rule_with_warning(tmp_path: Path) -> None:
    case_path, _model, _inventory_path = _optimize_setup(tmp_path)
    data = yaml.safe_load(case_path.read_text(encoding="utf-8"))
    data["selection_rules"]["face:F_unused"] = {"mode": "face_ids", "ids": [3]}
    case_path = _write_case(tmp_path, data)
    outcome = prepare_case(
        case_path,
        run_id="p01",
        decision="optimize",
        mode="structural",
        run_root=tmp_path / "runs",
        optimizer=_FakeOptimizer(),
        inventory_runner=_FakeRunner(_FACES_AFTER),
    )
    assert outcome.status == "succeeded", outcome.error
    report = {entry["selector"]: entry for entry in outcome.selector_remap}
    assert report["face:F_unused"]["status"] == "kept_unreferenced"
    assert report["face:F_unused"]["referenced"] is False
    assert any("face:F_unused" in warning for warning in outcome.warnings)
    derived = load_case_file(outcome.prepared_case).case
    assert derived.selection_rules["face:F_unused"].ids == [3]


def test_face_mapping_states() -> None:
    # 旧 3 / 旧 4 质心与面积完全相同：若新模型只剩一个这样的面，两者都"唯一"指向它 -> merged
    old = _face_records_from(
        [
            (1, (0.0, 0.0, 0.0), 100.0),
            (2, (50.0, 0.0, 0.0), 20.0),
            (3, (10.0, 10.0, 0.0), 1.0),
            (4, (10.0, 10.0, 0.0), 1.0),
            (5, (0.0, 0.0, 5.0), 500.0),
        ]
    )
    # 新模型：旧 1 无对应 -> lost；旧 2 有两个一模一样的候选 -> ambiguous；旧 5 原样 -> unique
    new = _face_records_from(
        [
            (11, (50.0, 0.0, 0.0), 20.0),
            (12, (50.0, 0.0, 0.0), 20.0),
            (13, (10.0, 10.0, 0.0), 1.0),
            (15, (0.0, 0.0, 5.0), 500.0),
        ]
    )
    mapping = prep._face_mapping(old, new, tolerance=1.0e-3)
    assert mapping[1] == ("lost", None)
    assert mapping[2] == ("ambiguous", None)
    assert mapping[3] == ("merged", None) and mapping[4] == ("merged", None)
    assert mapping[5] == ("unique", 15)
    # 容差内的数值噪声不算变化
    noisy = _face_records_from([(21, (0.0, 0.0, 5.0 + 5.0e-4), 500.0 * (1.0 + 5.0e-5))])
    assert prep._face_mapping(old, noisy, tolerance=1.0e-3)[5] == ("unique", 21)


def _face_records_from(faces) -> dict:
    return prep._face_records(_inventory("0" * 64, faces), "test")


def test_prepare_optimize_rejects_unresolved_selectors_before_running(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    data = _case_dict()
    del data["selection_rules"]["face:F_load"]
    case_path = _write_case(tmp_path, data)
    (tmp_path / "observed_inventory.json").write_text(
        json.dumps(_inventory(sha256_file(model), _FACES_BEFORE)), encoding="utf-8"
    )
    optimizer = _FakeOptimizer()
    with pytest.raises(ValueError, match="face:F_load"):
        prepare_case(
            case_path,
            run_id="p01",
            decision="optimize",
            mode="structural",
            run_root=tmp_path / "runs",
            optimizer=optimizer,
            inventory_runner=_FakeRunner(_FACES_AFTER),
        )
    assert optimizer.calls == []
    assert not (tmp_path / "runs").exists()


def test_prepare_optimize_rejects_stale_source_inventory(tmp_path: Path) -> None:
    case_path, _model, inventory_path = _optimize_setup(tmp_path)
    data = json.loads(inventory_path.read_text(encoding="utf-8"))
    data["model_sha256"] = "f" * 64
    inventory_path.write_text(json.dumps(data), encoding="utf-8")
    optimizer = _FakeOptimizer()
    with pytest.raises(ValueError, match="指纹不一致"):
        prepare_case(
            case_path,
            run_id="p01",
            decision="optimize",
            mode="structural",
            run_root=tmp_path / "runs",
            optimizer=optimizer,
            inventory_runner=_FakeRunner(_FACES_AFTER),
        )
    assert optimizer.calls == []


def test_prepare_optimize_generates_missing_source_inventory(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    case_path = _write_case(tmp_path, _case_dict())
    runner = _FakeRunner(_FACES_AFTER)
    outcome = prepare_case(
        case_path,
        run_id="p01",
        decision="optimize",
        mode="structural",
        run_root=tmp_path / "runs",
        optimizer=_FakeOptimizer(),
        inventory_runner=runner,
    )
    assert outcome.status == "succeeded", outcome.error
    assert outcome.source_inventory_generated is True
    assert [item["run_id"] for item in runner.calls] == ["p01_source", "p01_prepared"]
    assert (tmp_path / "observed_inventory.json").is_file()
    assert model.read_bytes() == b"fake step for offline tests"


def test_prepare_optimize_merges_user_config_without_overwriting(tmp_path: Path) -> None:
    case_path, _model, _inventory_path = _optimize_setup(tmp_path)
    user_config = tmp_path / "geom.yaml"
    user_config.write_text(
        "mode: structural\nrules:\n  small_holes: false\nprotected_regions:\n"
        "  - name: auto_load_face_F_load_2\n    kind: critical\n"
        "    sphere: {center: [1.0, 2.0, 3.0], radius: 4.0}\n",
        encoding="utf-8",
    )
    optimizer = _FakeOptimizer()
    outcome = prepare_case(
        case_path,
        run_id="p01",
        decision="optimize",
        config_path=user_config,
        run_root=tmp_path / "runs",
        optimizer=optimizer,
        inventory_runner=_FakeRunner(_FACES_AFTER),
    )
    assert outcome.status == "succeeded", outcome.error
    assert optimizer.calls[0]["mode"] is None
    merged = yaml.safe_load(optimizer.calls[0]["config"].read_text(encoding="utf-8"))
    assert merged["rules"] == {"small_holes": False}
    names = [region["name"] for region in merged["protected_regions"]]
    assert names == [
        "auto_load_face_F_load_2",
        "auto_support_face_F_fixed_1",
        "auto_load_face_F_load_2_2",
    ]
    assert merged["protected_regions"][0]["sphere"]["center"] == [1.0, 2.0, 3.0]
    assert any("同名" in warning for warning in outcome.warnings)
    assert outcome.config == str(user_config.resolve())


def test_prepare_optimize_uses_mode_from_user_config_for_region_kinds(tmp_path: Path) -> None:
    case_path, _model, _inventory_path = _optimize_setup(tmp_path)
    user_config = tmp_path / "geom.yaml"
    user_config.write_text("mode: steady-thermal\n", encoding="utf-8")
    optimizer = _FakeOptimizer()
    outcome = prepare_case(
        case_path,
        run_id="p01",
        decision="optimize",
        config_path=user_config,
        run_root=tmp_path / "runs",
        optimizer=optimizer,
        inventory_runner=_FakeRunner(_FACES_AFTER),
    )
    assert outcome.status == "succeeded", outcome.error
    merged = yaml.safe_load(optimizer.calls[0]["config"].read_text(encoding="utf-8"))
    # 热模式下固定面 / 载荷面都落到各模式通用的 critical
    assert [region["kind"] for region in merged["protected_regions"]] == ["critical", "critical"]


def test_prepare_optimize_requires_step_model_and_mode(tmp_path: Path) -> None:
    model = _write_model(tmp_path, "model.x_t")
    data = _case_dict()
    data["model"]["file"] = "model.x_t"
    case_path = _write_case(tmp_path, data)
    (tmp_path / "observed_inventory.json").write_text(
        json.dumps(_inventory(sha256_file(model), _FACES_BEFORE)), encoding="utf-8"
    )
    optimizer = _FakeOptimizer()
    with pytest.raises(ValueError, match="STEP"):
        prepare_case(
            case_path,
            run_id="p01",
            decision="optimize",
            mode="structural",
            run_root=tmp_path / "runs",
            optimizer=optimizer,
            inventory_runner=_FakeRunner(_FACES_AFTER),
        )
    _write_model(tmp_path)
    case_path = _write_case(tmp_path, _case_dict())
    with pytest.raises(ValueError, match="mode 或 config"):
        prepare_case(
            case_path,
            run_id="p02",
            decision="optimize",
            run_root=tmp_path / "runs",
            optimizer=optimizer,
            inventory_runner=_FakeRunner(_FACES_AFTER),
        )
    with pytest.raises(ValueError, match="mode"):
        prepare_case(
            case_path,
            run_id="p03",
            decision="optimize",
            mode="coupled",
            run_root=tmp_path / "runs",
            optimizer=optimizer,
            inventory_runner=_FakeRunner(_FACES_AFTER),
        )
    assert optimizer.calls == []
    assert not (tmp_path / "runs").exists()


def test_prepare_optimize_protects_bolt_holes_and_rechecks_bolts(tmp_path: Path) -> None:
    model = _write_model(tmp_path, "cover.step")
    hole_a = {
        "id": 3,
        "area_raw": 56.55,
        "centroid_raw": [10.0, 10.0, 5.0],
        "surface_type": "Cylinder",
        "radius_raw": 2.25,
        "axis_point_raw": [10.0, 10.0, 5.0],
        "axis_direction_raw": [0.0, 0.0, 1.0],
    }
    hole_b = {
        "id": 2,
        "area_raw": 28.27,
        "centroid_raw": [10.0, 10.0, 12.0],
        "surface_type": "Cylinder",
        "radius_raw": 2.25,
        "axis_point_raw": [10.0, 10.0, 12.0],
        "axis_direction_raw": [0.0, 0.0, 1.0],
    }

    def two_body_inventory(model_sha: str, *, shift: int) -> dict:
        return {
            "schema_version": "1.0",
            "model_sha256": model_sha,
            "body_count": 2,
            "bodies": [
                {
                    "index": 0,
                    "name": "cavity",
                    "suppressed": False,
                    "volume_raw": 1000.0,
                    "face_count": 2,
                    "faces": [
                        {"id": 1 + shift, "area_raw": 100.0, "centroid_raw": [0.0, 0.0, 0.0], "surface_type": "Plane"},
                        {**hole_a, "id": hole_a["id"] + shift},
                    ],
                },
                {
                    "index": 1,
                    "name": "cover",
                    "suppressed": False,
                    "volume_raw": 100.0,
                    "face_count": 2,
                    "faces": [
                        {**hole_b, "id": hole_b["id"] + shift},
                        {"id": 4 + shift, "area_raw": 400.0, "centroid_raw": [30.0, 30.0, 14.0], "surface_type": "Plane"},
                    ],
                },
            ],
        }

    data = _case_dict(
        model={"file": "cover.step", "units": "mm"},
        materials=[
            {
                "target": "body:all",
                "grade": "AL",
                "properties": {
                    "youngs_modulus_Pa": 70.0e9,
                    "poisson_ratio": 0.33,
                    "density_kg_m3": 2700.0,
                },
            }
        ],
        loads=[{"type": "force", "target": "face:F_cover", "vector_N": [0.0, 0.0, -100.0]}],
        bolts=[
            {
                "id": "B1",
                "position_mm": [10.0, 10.0, 5.0],
                "axis": [0.0, 0.0, 1.0],
                "diameter_mm": 4.5,
                "connection": "beam",
                "reference_body": "body:cavity",
                "mobile_body": "body:cover",
            }
        ],
        selection_rules={
            "body:all": {"mode": "body_ids", "ids": [0, 1]},
            "body:cavity": {"mode": "body_ids", "ids": [0]},
            "body:cover": {"mode": "body_ids", "ids": [1]},
            "face:F_fixed": {"mode": "face_ids", "ids": [1]},
            "face:F_cover": {"mode": "face_ids", "ids": [4]},
        },
    )
    case_path = _write_case(tmp_path, data)
    (tmp_path / "observed_inventory.json").write_text(
        json.dumps(two_body_inventory(sha256_file(model), shift=0)), encoding="utf-8"
    )

    class _Runner(_FakeRunner):
        def __call__(self, case_path, *, run_id, output_path=None, run_root=None):
            self.calls.append({"case": Path(case_path), "run_id": run_id})
            case = load_case_file(case_path)
            target = Path(output_path) if output_path else Path(case_path).parent / "observed_inventory.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(two_body_inventory(sha256_file(case.model_path), shift=3)), encoding="utf-8"
            )
            return target

    optimizer = _FakeOptimizer()
    outcome = prepare_case(
        case_path,
        run_id="p01",
        decision="optimize",
        mode="structural",
        run_root=tmp_path / "runs",
        optimizer=optimizer,
        inventory_runner=_Runner(_FACES_AFTER),
    )
    assert outcome.status == "succeeded", outcome.error
    regions = outcome.protected_regions
    names = [region["name"] for region in regions]
    assert "auto_bolt_hole_bolt_B1_reference_3" in names
    assert "auto_bolt_hole_bolt_B1_mobile_2" in names
    kinds = {region["name"]: region["kind"] for region in regions}
    assert kinds["auto_bolt_hole_bolt_B1_reference_3"] == "contact"
    assert kinds["auto_support_face_F_fixed_1"] == "constraint"
    derived = load_case_file(outcome.prepared_case).case
    assert derived.selection_rules["face:F_fixed"].ids == [4]
    assert derived.selection_rules["face:F_cover"].ids == [7]

    # 孔面在优化后消失：选择器都还在，但螺栓校验失败，派生 case 不可用
    class _HoleRemoved(_Runner):
        def __call__(self, case_path, *, run_id, output_path=None, run_root=None):
            target = super().__call__(case_path, run_id=run_id, output_path=output_path)
            data = json.loads(Path(target).read_text(encoding="utf-8"))
            data["bodies"][1]["faces"] = [
                face for face in data["bodies"][1]["faces"] if "Cylinder" not in face["surface_type"]
            ]
            Path(target).write_text(json.dumps(data), encoding="utf-8")
            return target

    broken = prepare_case(
        case_path,
        run_id="p02",
        decision="optimize",
        mode="structural",
        run_root=tmp_path / "runs",
        optimizer=_FakeOptimizer(),
        inventory_runner=_HoleRemoved(_FACES_AFTER),
    )
    assert broken.status == "failed"
    assert "螺栓" in broken.error
    assert load_case_file(broken.prepared_case).case.geometry_optimization is not None
    assert load_case_file(broken.prepared_case).case.geometry_optimization.decision == "ask"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_prepare_case_dispatch_and_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case_path, _model, _inventory_path = _optimize_setup(tmp_path)
    seen: dict[str, object] = {}

    def fake_prepare(case_path_arg, **kwargs):
        seen["case"] = Path(case_path_arg)
        seen.update(kwargs)
        return prep.CasePreparationOutcome(
            status="succeeded",
            decision="optimize",
            declared_decision="ask",
            case_id="prep_case",
            source_case=str(case_path_arg),
            source_model="m.step",
            source_model_sha256="a" * 64,
            model_used="o.step",
            model_used_sha256="b" * 64,
            prepared_case="case_prepared.yaml",
            run_dir="run",
            recommended_mode="structural",
            mode=kwargs.get("mode"),
        )

    monkeypatch.setattr(prep, "prepare_case", fake_prepare)
    code = cli_main(
        [
            "prepare-case",
            str(case_path),
            "--run-id",
            "p01",
            "--decision",
            "optimize",
            "--mode",
            "structural",
            "--run-root",
            str(tmp_path / "runs"),
        ]
    )
    assert code == 0
    assert seen["case"] == case_path.resolve()
    assert seen["decision"] == "optimize" and seen["mode"] == "structural"
    assert seen["run_id"] == "p01"
    assert json.loads(capsys.readouterr().out)["status"] == "succeeded"

    def failing_prepare(case_path_arg, **kwargs):
        return prep.CasePreparationOutcome(
            status="failed",
            decision="optimize",
            declared_decision="ask",
            case_id="prep_case",
            source_case=str(case_path_arg),
            source_model="m.step",
            source_model_sha256="a" * 64,
            model_used="o.step",
            model_used_sha256="b" * 64,
            prepared_case="case_prepared.yaml",
            run_dir="run",
            recommended_mode="structural",
            error="选择器在优化后的模型上失效",
        )

    monkeypatch.setattr(prep, "prepare_case", failing_prepare)
    assert cli_main(["prepare-case", str(case_path), "--run-id", "p02"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"

    def rejected_prepare(case_path_arg, **kwargs):
        raise ValueError("待用户决策")

    monkeypatch.setattr(prep, "prepare_case", rejected_prepare)
    assert cli_main(["prepare-case", str(case_path), "--run-id", "p03"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "rejected" and "待用户决策" in payload["error"]

    def solver_failure(case_path_arg, **kwargs):
        raise RuntimeError("geometry inventory failed")

    monkeypatch.setattr(prep, "prepare_case", solver_failure)
    assert cli_main(["prepare-case", str(case_path), "--run-id", "p04"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "failed"
