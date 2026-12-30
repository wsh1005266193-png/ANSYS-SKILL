"""Selection review loop (Batch 3): manual face edits in Workbench 3D + sync back to case.yaml.

流程（v252 真机探针证据见 ``docs/SELECTION_REVIEW.md``）：

1. ``open_selection_review``：读工况与盘点 → 收集被绑定的面选择器（固定约束 / 载荷 /
   热源 / 对流面 / 谐响应与瞬态激励 / 拓扑设计域与排除区）→ 在
   ``<run_root>/reviews/<study_id>/<review_id>/`` 用 batch 生成 ``Static Structural`` 工程，
   每个择器建一个 NamedSelection（``PV_<规则名>``）→ 写 ``review_manifest.json`` 与
   ``<study>/04_preview/<review_id>/review_manifest.json`` → 可选拉起
   ``RunWB2.exe -F proj.wbpj``（打开 Workbench 项目页）。
2. ``sync_selections_from_project``：确认工程未被 Workbench GUI 占用（或清理强杀残留锁）
   → 只读批处理重开工程读取 NamedSelection 的 ``Location.Ids`` → 与当前
   ``selection_rules`` 对比生成 diff → 原子写回 ``03_case/case.yaml`` → 写
   ``<study>/04_preview/<review_id>/sync_result.json`` → 清理重型 review 目录。

v252 实测约束：

- Workbench 脚本 API 没有逐组 NamedSelection 着色入口（Batch 2 已证），复核工程里只能
  靠 NS 名字区分（``PV_固定面B`` 这类中文名可创建、保存、重开后读回）；
- ``RunWB2.exe -F <proj>`` 打开的是 Workbench 项目页（原理图），没有 ``sys.Edit()`` 之类
  API 可直接进 Mechanical 3D 视图，需要用户在原理图双击「静态结构」；
- GUI 打开工程时 ``proj_files/.lock`` 出现且 ``.wbpj`` 写入被拒；正常关闭窗口会释放，
  强杀会留下残留 ``.lock``（此时 ``.wbpj`` 可写，batch ``Open`` 仍报锁）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Mapping

import yaml

from ..contract.loader import load_case_file
from ..paths import get_run_root
from ..study import sha256_file, utc_now, validate_study_id, write_json_atomic
from .runtime import SolverLease, launch_workbench_interactive, workbench_batch_launch, workbench_executable
from .selection_preview import _resolve_rule_face_ids
from .workbench_batch import _terminate_process_tree, run_workbench_mechanical_batch

SCHEMA_VERSION = "1.0"

_REVIEW_ID_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")
_NS_PREFIX = "PV_"
_NS_MAX_LEN = 60

_LOCKED_MESSAGE = (
    "Workbench 窗口还开着：请先按 Ctrl+S 保存并关闭 Workbench 窗口，再点「读回我的修改并同步」"
)

_BC_CATEGORIES = ("FixedSupport", "Force", "Pressure", "Moment", "Displacement")


class ReviewStaleError(ValueError):
    """Review project is stale relative to current case/model/inventory."""

    def __init__(self, message: str, *, reasons: list[str] | None = None) -> None:
        super().__init__(message)
        self.reasons = list(reasons or [])


# ---------------------------------------------------------------------------
# 路径与盘点
# ---------------------------------------------------------------------------


def _study_id_of(study_dir: Path) -> str:
    meta = study_dir / "study.json"
    if meta.is_file():
        try:
            payload = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict):
            study_id = payload.get("study_id")
            if isinstance(study_id, str) and study_id.strip():
                return validate_study_id(study_id.strip())
    return validate_study_id(study_dir.name)


def _resolve_inventory(study_dir: Path, inventory_path: str | Path | None) -> Path:
    if inventory_path:
        inventory = Path(inventory_path).expanduser().resolve()
    else:
        inventory = study_dir / "02_inventory" / "observed_inventory.json"
    if not inventory.is_file():
        raise FileNotFoundError(f"盘点文件不存在: {inventory}")
    return inventory


def _inventory_face_ids(inventory: Mapping[str, Any]) -> set[int]:
    ids: set[int] = set()
    bodies = inventory.get("bodies") if isinstance(inventory, Mapping) else None
    if isinstance(bodies, list):
        for body in bodies:
            if not isinstance(body, Mapping):
                continue
            faces = body.get("faces")
            if not isinstance(faces, list):
                continue
            for face in faces:
                if isinstance(face, Mapping):
                    face_id = face.get("id")
                    if isinstance(face_id, int) and not isinstance(face_id, bool):
                        ids.add(face_id)
    return ids


def _inventory_faces_by_id(inventory: Mapping[str, Any]) -> dict[int, Mapping[str, Any]]:
    faces: dict[int, Mapping[str, Any]] = {}
    bodies = inventory.get("bodies") if isinstance(inventory, Mapping) else None
    if isinstance(bodies, list):
        for body in bodies:
            if not isinstance(body, Mapping):
                continue
            raw_faces = body.get("faces")
            if not isinstance(raw_faces, list):
                continue
            for face in raw_faces:
                if not isinstance(face, Mapping):
                    continue
                face_id = face.get("id")
                if isinstance(face_id, int) and not isinstance(face_id, bool):
                    faces[face_id] = face
    return faces


def target_geometry_signature(
    inventory: Mapping[str, Any], face_ids: list[int] | tuple[int, ...]
) -> dict[str, Any]:
    """Geometric fingerprint of a reviewed face set (area/centroid/surface type)."""
    faces = _inventory_faces_by_id(inventory)
    ids = sorted({int(item) for item in face_ids if isinstance(item, int) and not isinstance(item, bool)})
    area_sum = 0.0
    centroid_sum = [0.0, 0.0, 0.0]
    surface_types: set[str] = set()
    missing: list[int] = []
    for face_id in ids:
        face = faces.get(face_id)
        if face is None:
            missing.append(face_id)
            continue
        area = face.get("area_raw")
        if isinstance(area, (int, float)) and not isinstance(area, bool):
            area_sum += float(area)
        centroid = face.get("centroid_raw")
        if (
            isinstance(centroid, (list, tuple))
            and len(centroid) == 3
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in centroid)
        ):
            for axis in range(3):
                centroid_sum[axis] += float(centroid[axis])
        surface = face.get("surface") or face.get("surface_type") or face.get("type")
        if isinstance(surface, str) and surface.strip():
            surface_types.add(surface.strip())
    centroid = [
        round(value / len(ids), 6) if ids else None for value in centroid_sum
    ]
    return {
        "face_count": len(ids),
        "area_sum_raw": round(area_sum, 6),
        "centroid_mean_raw": centroid,
        "surface_types": sorted(surface_types),
        "missing_face_ids": missing,
    }


def _lock_file_for(project_path: Path) -> Path:
    """``proj.wbpj`` 对应 ``proj_files/.lock``（Workbench 的工程锁文件）。"""
    return project_path.with_name(project_path.stem + "_files") / ".lock"


def project_lock_state(project_path: str | Path) -> str:
    """返回工程锁状态：``free`` / ``stale`` / ``active`` / ``missing``。

    - ``active``：Workbench GUI 正打开该工程（``.wbpj`` 写打开被拒）；
    - ``stale``：强杀后的残留锁（``.lock`` 还在但 ``.wbpj`` 可写）；
    - ``free``：可安全重开。
    """
    proj = Path(project_path)
    if not proj.is_file():
        return "missing"
    try:
        with open(proj, "r+b"):
            pass
        writable = True
    except OSError:
        writable = False
    if not writable:
        return "active"
    if _lock_file_for(proj).exists():
        return "stale"
    return "free"


def _find_active_review(run_root: Path, study_id: str) -> str | None:
    base = run_root / "reviews" / study_id
    if not base.is_dir():
        return None
    for child in sorted(base.iterdir(), key=lambda path: path.name):
        project = child / "proj" / "proj.wbpj"
        if project.is_file() and project_lock_state(project) == "active":
            return child.name
    return None


def _tail_detail(directory: Path, names: tuple[str, ...], limit: int = 600) -> str:
    for name in names:
        path = directory / name
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    return ""


# ---------------------------------------------------------------------------
# 复核目标收集
# ---------------------------------------------------------------------------


def _ns_safe(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff-]", "_", text)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return cleaned or "rule"


def ns_name_for_selector(selector: str, taken: set[str]) -> str:
    """``face:固定面B`` → ``PV_固定面B``；只保留字母 / 数字 / 中文 / _ / -；重名追加 _2。"""
    raw = selector.split(":", 1)[1] if ":" in selector else selector
    base = _NS_PREFIX + _ns_safe(raw)[:_NS_MAX_LEN]
    candidate = base
    suffix = 2
    while candidate in taken:
        candidate = f"{base}_{suffix}"
        suffix += 1
    taken.add(candidate)
    return candidate


def collect_review_targets(case: Any, inventory: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """把工况里被绑定的面选择器收成复核目标（去重合并用途），解析不了规则的进 skipped。"""
    rules = getattr(case, "selection_rules", None) or {}
    order: list[str] = []
    usage_map: dict[str, dict[str, list[str]]] = {}

    def add(selector: Any, usage: str, label: str) -> None:
        if not isinstance(selector, str) or not selector.strip():
            return
        sel = selector.strip()
        entry = usage_map.get(sel)
        if entry is None:
            entry = {"usages": [], "usage_labels": []}
            usage_map[sel] = entry
            order.append(sel)
        if usage not in entry["usages"]:
            entry["usages"].append(usage)
            entry["usage_labels"].append(label)

    for support in getattr(case, "supports", None) or []:
        add(getattr(support, "target", None), "supports", "固定约束")

    load_labels = {"force": "力载荷", "pressure": "压力载荷", "moment": "力矩载荷"}
    for load in getattr(case, "loads", None) or []:
        load_type = str(getattr(load, "type", "") or "")
        add(getattr(load, "target", None), "loads", load_labels.get(load_type, f"载荷（{load_type or '未知'}）"))

    thermal = getattr(case, "thermal", None)
    if thermal is not None:
        for source in getattr(thermal, "sources", None) or []:
            add(getattr(source, "target", None), "thermal_source", "热源")
        for selector in getattr(thermal, "convection_targets", None) or []:
            add(selector, "thermal_convection", "对流面")

    harmonic = getattr(case, "harmonic_response", None)
    if harmonic is not None:
        excitation = getattr(harmonic, "excitation", None)
        add(getattr(excitation, "target", None), "harmonic_excitation", "谐响应激励")

    transient = getattr(case, "transient_structural", None)
    if transient is not None:
        excitation = getattr(transient, "excitation", None)
        add(getattr(excitation, "target", None), "transient_excitation", "瞬态激励")

    topology = getattr(case, "topology_optimization", None)
    if topology is not None:
        add(getattr(topology, "design_region", None), "topology_design_region", "拓扑设计域")
        for selector in getattr(topology, "exclude_regions", None) or []:
            add(selector, "topology_exclude", "拓扑排除区")

    targets: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    taken: set[str] = set()
    for selector in order:
        rule = rules.get(selector)
        if rule is None:
            skipped.append({"selector": selector, "reason": "工况里没有这个选择器的规则"})
            continue
        rule_mode = str(getattr(rule, "mode", "face_ids"))
        if selector.startswith("body:"):
            skipped.append(
                {
                    "selector": selector,
                    "reason": "entity_selector_unsupported: 实体选择器暂不支持面级复核",
                }
            )
            continue
        face_ids = _resolve_rule_face_ids(case, selector, inventory)
        if not face_ids:
            skipped.append(
                {
                    "selector": selector,
                    "reason": "face_rule_unresolved: 无法从盘点解析这个选择器的面（body_extreme_centroid 或盘点缺失）",
                }
            )
            continue
        face_ids = sorted({int(item) for item in face_ids})
        targets.append(
            {
                "selector": selector,
                "usages": list(usage_map[selector]["usages"]),
                "usage_labels": list(usage_map[selector]["usage_labels"]),
                "mode": rule_mode,
                "original_face_ids": face_ids,
                "face_count": len(face_ids),
                "geometry_signature": target_geometry_signature(inventory, face_ids),
                "ns_name": ns_name_for_selector(selector, taken),
            }
        )
    return targets, skipped


# ---------------------------------------------------------------------------
# Mechanical / Workbench 脚本渲染
# ---------------------------------------------------------------------------

_SETUP_SCRIPT_TEMPLATE = r'''"""CAE-AUTO selection review: create NamedSelections (IronPython 2.7)."""
import json
import os
import traceback

ROUND_DIR = @ROUND_DIR@
RESULT_PATH = os.path.join(ROUND_DIR, "review_setup_result.json")
STATUS_PATH = os.path.join(ROUND_DIR, "mech_status.txt")
TARGETS = json.loads(@TARGETS_JSON@)


def main():
    model = ExtAPI.DataModel.Project.Model
    result = {"named_selections": [], "errors": []}
    for item in TARGETS:
        name = item.get("ns_name")
        ids = [int(x) for x in (item.get("face_ids") or []) if int(x) > 0]
        if not name or not ids:
            result["errors"].append("bad target: %r" % (item,))
            continue
        try:
            ns = model.AddNamedSelection()
            ns.Name = name
            sel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
            sel.Ids = ids
            ns.Location = sel
            back = [int(x) for x in ns.Location.Ids]
            result["named_selections"].append({"ns_name": name, "face_ids": back})
            if sorted(back) != sorted(ids):
                result["errors"].append("verify mismatch " + str(name))
        except Exception as exc:
            result["errors"].append("create " + str(name) + ": " + repr(exc))
    fh = open(RESULT_PATH, "wb")
    try:
        fh.write(json.dumps(result, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


status = "OK"
try:
    main()
except Exception as exc:
    try:
        fh = open(os.path.join(ROUND_DIR, "review_setup_error.txt"), "wb")
        try:
            fh.write((repr(exc) + "\n" + traceback.format_exc()).encode("utf-8"))
        finally:
            fh.close()
    except Exception:
        pass
    status = "FAIL"
fh = open(STATUS_PATH, "wb")
try:
    fh.write(status.encode("utf-8"))
finally:
    fh.close()
'''

_READ_SCRIPT_TEMPLATE = r'''"""CAE-AUTO selection review: read NamedSelections (IronPython 2.7)."""
import json
import os
import traceback

SYNC_DIR = @SYNC_DIR@
OUT_PATH = os.path.join(SYNC_DIR, "readback.json")
STATUS_PATH = os.path.join(SYNC_DIR, "mech_status.txt")
BC_CATEGORIES = ("FixedSupport", "Force", "Pressure", "Moment", "Displacement")


def clean(value):
    try:
        return unicode(value)
    except Exception:
        return str(value)


def ids_of(location):
    try:
        return [int(x) for x in location.Ids], None
    except Exception as exc:
        return None, repr(exc)


def main():
    model = ExtAPI.DataModel.Project.Model
    result = {"named_selections": [], "bound_objects": []}
    for item in model.GetChildren(DataModelObjectCategory.NamedSelection, True):
        ids, err = ids_of(item.Location)
        entry = {"name": clean(item.Name), "face_ids": ids}
        if err:
            entry["face_ids_error"] = err
        result["named_selections"].append(entry)
    for analysis in model.GetChildren(DataModelObjectCategory.Analysis, True):
        for child in analysis.Children:
            try:
                category = clean(child.DataModelObjectCategory)
            except Exception:
                continue
            if category not in BC_CATEGORIES:
                continue
            try:
                ids, err = ids_of(child.Location)
            except Exception as exc:
                ids, err = None, repr(exc)
            entry = {"category": category, "name": clean(getattr(child, "Name", "")), "face_ids": ids}
            if err:
                entry["face_ids_error"] = err
            result["bound_objects"].append(entry)
    fh = open(OUT_PATH, "wb")
    try:
        fh.write(json.dumps(result, ensure_ascii=True, sort_keys=True).encode("utf-8"))
    finally:
        fh.close()


status = "OK"
try:
    main()
except Exception as exc:
    try:
        fh = open(os.path.join(SYNC_DIR, "mech_read_error.txt"), "wb")
        try:
            fh.write((repr(exc) + "\n" + traceback.format_exc()).encode("utf-8"))
        finally:
            fh.close()
    except Exception:
        pass
    status = "FAIL"
fh = open(STATUS_PATH, "wb")
try:
    fh.write(status.encode("utf-8"))
finally:
    fh.close()
'''

_REOPEN_JOURNAL_TEMPLATE = r'''# CAE-AUTO generated Workbench journal: open saved project and read back. ASCII only.
import os
import time
import traceback

PROJ = __PROJ__
RD = __RD__
LOG = os.path.join(RD, "journal_log.txt")
SETUP_TIMEOUT_S = __SETUP_TIMEOUT_S__


def log(text):
    try:
        fh = open(LOG, "a")
        fh.write((unicode(text) + u"\n").encode("utf-8"))
        fh.close()
    except Exception:
        pass


def read_text(path):
    fh = open(path, "r")
    try:
        return fh.read()
    finally:
        fh.close()


def wait_for(path, timeout_s):
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if os.path.isfile(path):
            return True
        time.sleep(0.5)
    return os.path.isfile(path)


def main():
    t0 = time.time()
    log("----- selection review reopen start -----")
    Open(FilePath=PROJ)
    log("[OK] opened in %.1fs" % (time.time() - t0))
    systems = GetAllSystems()
    model_sys = None
    for s in systems:
        try:
            name = unicode(s.Name)
        except Exception:
            name = ""
        if name == "SYS":
            model_sys = s
    if model_sys is None:
        for s in systems:
            try:
                if s.GetContainer(ComponentName="Model") is not None:
                    model_sys = s
                    break
            except Exception:
                pass
    if model_sys is None:
        raise RuntimeError("no system with Model container in saved project")
    container = None
    try:
        container = model_sys.GetContainer(ComponentName="Model")
    except Exception as exc:
        log("GetContainer error: " + repr(exc))
    if container is None:
        model_sys.Update()
        container = model_sys.GetContainer(ComponentName="Model")
    if container is None:
        raise RuntimeError("Model container is None")
    code = read_text(os.path.join(RD, "mech_read.py"))
    container.SendCommand(Language="Python", Command=code)
    log("[..] mech_read sent chars=%d" % len(code))
    if not wait_for(os.path.join(RD, "mech_status.txt"), SETUP_TIMEOUT_S):
        raise RuntimeError("mechanical read did not finish in time")
    status = read_text(os.path.join(RD, "mech_status.txt")).strip()
    log("mech status=" + status)
    if status != "OK":
        raise RuntimeError("mechanical read script did not finish OK")
    container.Exit()
    log("[OK] container exit")
    fh = open(os.path.join(RD, "DONE"), "wb")
    try:
        fh.write(b"ok")
    finally:
        fh.close()
    log("----- selection review reopen DONE in %.1fs -----" % (time.time() - t0))


try:
    main()
except Exception as exc:
    log("[FAIL] " + repr(exc))
    try:
        log(traceback.format_exc())
    except Exception:
        pass
    fh = open(os.path.join(RD, "FAILED"), "wb")
    try:
        fh.write(repr(exc).encode("utf-8"))
    finally:
        fh.close()
'''


def render_review_setup_script(targets: list[Mapping[str, Any]]) -> str:
    """生成复核工程 Mechanical 脚本（ASCII），把每个目标建一个 NamedSelection。"""
    payload = [
        {
            "ns_name": str(target["ns_name"]),
            "face_ids": [int(item) for item in target.get("original_face_ids") or []],
        }
        for target in targets
    ]
    # 双重 dumps：把目标 JSON 作为 Python 字符串字面量嵌进 IronPython 源码
    literal = json.dumps(json.dumps(payload, ensure_ascii=True))
    script = _SETUP_SCRIPT_TEMPLATE.replace("@TARGETS_JSON@", literal)
    if not script.isascii():
        raise ValueError("生成的复核工程脚本不是 ASCII")
    return script


def render_review_read_script(sync_dir: str | Path) -> str:
    sync_text = str(Path(sync_dir).resolve())
    if not sync_text.isascii():
        raise ValueError(f"复核读回目录必须为 ASCII: {sync_text}")
    script = _READ_SCRIPT_TEMPLATE.replace("@SYNC_DIR@", json.dumps(sync_text))
    if not script.isascii():
        raise ValueError("生成的复核读回脚本不是 ASCII")
    return script


def render_reopen_journal(
    project_path: str | Path, sync_dir: str | Path, *, setup_timeout_s: int = 120
) -> str:
    proj_text = str(Path(project_path).resolve())
    sync_text = str(Path(sync_dir).resolve())
    if not proj_text.isascii() or not sync_text.isascii():
        raise ValueError("复核工程与日志目录必须为 ASCII 路径")
    journal = (
        _REOPEN_JOURNAL_TEMPLATE.replace("__PROJ__", json.dumps(proj_text))
        .replace("__RD__", json.dumps(sync_text))
        .replace("__SETUP_TIMEOUT_S__", str(int(setup_timeout_s)))
    )
    if not journal.isascii():
        raise ValueError("生成的复核重开 journal 不是 ASCII")
    return journal


# ---------------------------------------------------------------------------
# diff / 写回
# ---------------------------------------------------------------------------


def compute_review_changes(
    manifest: Mapping[str, Any],
    readback: Mapping[str, Any],
    *,
    current_rule_ids: Mapping[str, list[int]] | None = None,
    inventory_face_ids: set[int] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """对比 manifest 里的原面编号与读回的 NamedSelection 面编号，返回 (changes, problems)。"""
    ns_by_name: dict[str, dict[str, Any]] = {}
    for entry in readback.get("named_selections") or []:
        if isinstance(entry, Mapping) and isinstance(entry.get("name"), str):
            ns_by_name[entry["name"]] = dict(entry)
    changes: list[dict[str, Any]] = []
    problems: list[str] = []
    for target in manifest.get("targets") or []:
        if not isinstance(target, Mapping):
            continue
        selector = str(target.get("selector") or "")
        ns_name = str(target.get("ns_name") or "")
        usage_labels = [str(item) for item in (target.get("usage_labels") or [])]
        label = "、".join(usage_labels) or selector
        before = sorted({int(item) for item in (target.get("original_face_ids") or [])})
        if current_rule_ids is not None and selector in current_rule_ids:
            before = sorted({int(item) for item in current_rule_ids[selector]})
        before_mode = target.get("mode")
        if not isinstance(before_mode, str) or not before_mode.strip():
            before_mode = "face_ids"
        base = {
            "selector": selector,
            "ns_name": ns_name,
            "usage_labels": usage_labels,
            "label": label,
            "before_mode": before_mode,
            "rule_mode_changed": before_mode != "face_ids",
        }
        entry = ns_by_name.get(ns_name)
        if entry is None:
            problems.append(f"{label}（{ns_name}）在工程里找不到：可能在 Workbench 里被改名或删除")
            changes.append(
                {**base, "status": "missing", "before_face_ids": before, "after_face_ids": [], "added": [], "removed": []}
            )
            continue
        raw_ids = entry.get("face_ids")
        if not isinstance(raw_ids, list) or any(
            isinstance(item, bool) or not isinstance(item, int) for item in raw_ids
        ):
            detail = entry.get("face_ids_error") or "格式不对"
            problems.append(f"{label}（{ns_name}）的面编号读不出来: {detail}")
            changes.append(
                {**base, "status": "invalid", "before_face_ids": before, "after_face_ids": [], "added": [], "removed": []}
            )
            continue
        after = sorted({int(item) for item in raw_ids})
        if not after:
            problems.append(f"{label}（{ns_name}）在工程里是 0 个面，未写回")
            changes.append(
                {**base, "status": "invalid", "before_face_ids": before, "after_face_ids": after, "added": [], "removed": []}
            )
            continue
        if after == before:
            changes.append(
                {
                    **base,
                    "status": "unchanged",
                    "before_face_ids": before,
                    "after_face_ids": after,
                    "added": [],
                    "removed": [],
                    "face_count_before": len(before),
                    "face_count_after": len(after),
                }
            )
            continue
        if inventory_face_ids is not None:
            unknown = sorted(set(after) - inventory_face_ids)
            if unknown:
                shown = ", ".join(str(item) for item in unknown[:8])
                problems.append(f"{label}（{ns_name}）包含不在当前盘点里的面编号: {shown}（可能几何被换过）")
                changes.append(
                    {
                        **base,
                        "status": "invalid",
                        "before_face_ids": before,
                        "after_face_ids": after,
                        "added": [],
                        "removed": [],
                        "unknown_face_ids": unknown,
                    }
                )
                continue
        changes.append(
            {
                **base,
                "status": "changed",
                "before_face_ids": before,
                "after_face_ids": after,
                "added": sorted(set(after) - set(before)),
                "removed": sorted(set(before) - set(after)),
                "face_count_before": len(before),
                "face_count_after": len(after),
            }
        )
    return changes, problems


def format_change_summary(change: Mapping[str, Any]) -> str:
    label = str(change.get("label") or change.get("selector") or "")
    status = change.get("status")
    if status == "unchanged":
        return f"{label}：保持 {len(change.get('before_face_ids') or [])} 个面"
    if status == "changed":
        added = len(change.get("added") or [])
        removed = len(change.get("removed") or [])
        return f"{label}：改为 {len(change.get('after_face_ids') or [])} 个面（+{added} / -{removed}）"
    return f"{label}：未写回（{status}）"


def apply_review_changes(case_path: str | Path, changes: list[Mapping[str, Any]]) -> tuple[str, str]:
    """把 changed 项原子写回 case.yaml（只动目标选择器的 face_ids），返回 (sha_before, sha_after)。"""
    target = Path(case_path).expanduser().resolve()
    original_bytes = target.read_bytes()
    sha_before = hashlib.sha256(original_bytes).hexdigest()
    changed = [item for item in changes if item.get("status") == "changed"]
    if not changed:
        return sha_before, sha_before
    data = yaml.safe_load(original_bytes.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("case.yaml 顶层不是映射对象，无法写回")
    rules = data.get("selection_rules")
    if not isinstance(rules, dict):
        raise ValueError("case.yaml 缺少 selection_rules 映射，无法写回")
    for item in changed:
        selector = str(item.get("selector") or "")
        if not selector:
            raise ValueError("变更项缺少 selector")
        ids = sorted({int(x) for x in (item.get("after_face_ids") or [])})
        if not ids:
            raise ValueError(f"变更项 {selector} 的面编号为空")
        rules[selector] = {"mode": "face_ids", "ids": ids}
    # Zero new dependency: keep a .bak copy before rewriting YAML (comments are
    # not preserved by safe_dump; callers surface comment_loss_risk).
    backup_path = target.with_name(target.name + ".bak")
    fd_bak, tmp_bak_name = tempfile.mkstemp(
        prefix=".case.bak.", suffix=".tmp", dir=str(target.parent)
    )
    tmp_bak = Path(tmp_bak_name)
    try:
        with os.fdopen(fd_bak, "wb") as handle:
            handle.write(original_bytes)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_bak, backup_path)
    except BaseException:
        tmp_bak.unlink(missing_ok=True)
        raise
    text = yaml.safe_dump(
        data,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=4096,
    )
    fd, tmp_name = tempfile.mkstemp(prefix=".case.yaml.", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        # 用契约加载器验证临时文件（同目录相对 model 路径仍可解析），失败则不替换原文件
        load_case_file(tmp_path)
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return sha_before, hashlib.sha256(target.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# 批处理重开读回
# ---------------------------------------------------------------------------


def _looks_locked(text: str) -> bool:
    lowered = text.lower()
    return (
        "锁定" in text
        or "\\u9501\\u5b9a" in text
        or "is locked" in lowered
        or "project is locked" in lowered
    )


def _run_existing_project_readback(
    project_path: Path,
    review_dir: Path,
    *,
    timeout_s: int = 300,
    setup_timeout_s: int = 120,
    version: str = "252",
) -> dict[str, Any]:
    """批量重开已保存的复核工程，只读 NamedSelection 的 Location.Ids。"""
    sync_dir = Path(review_dir) / "sync_round"
    if sync_dir.exists():
        shutil.rmtree(sync_dir, ignore_errors=True)
    sync_dir.mkdir(parents=True, exist_ok=False)
    (sync_dir / "mech_read.py").write_text(render_review_read_script(sync_dir), encoding="ascii")
    journal_path = sync_dir / "open_project.wbjn"
    journal_path.write_text(
        render_reopen_journal(project_path, sync_dir, setup_timeout_s=setup_timeout_s),
        encoding="ascii",
    )
    exe = workbench_executable(version)
    launch_exe, launch_env = workbench_batch_launch(exe, version=version)
    timed_out = False
    returncode: int | None = None
    with SolverLease(f"cae_auto:selection_review:{Path(review_dir).name}", timeout_s=timeout_s):
        with open(sync_dir / "stdout.log", "wb") as stdout, open(sync_dir / "stderr.log", "wb") as stderr:
            popen_kwargs: dict[str, object] = {
                "cwd": str(sync_dir),
                "env": launch_env,
                "stdout": stdout,
                "stderr": stderr,
                "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
            }
            if os.name != "nt":
                popen_kwargs["start_new_session"] = True
            proc = subprocess.Popen(
                [str(launch_exe), "-B", "-R", str(journal_path)],
                **popen_kwargs,
            )
            try:
                returncode = proc.wait(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate_process_tree(proc)
                try:
                    returncode = proc.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    returncode = proc.poll()
    log_text = ""
    for name in ("journal_log.txt", "FAILED"):
        path = sync_dir / name
        if path.is_file():
            log_text += "\n" + path.read_text(encoding="utf-8", errors="replace")
    if _looks_locked(log_text):
        raise RuntimeError(_LOCKED_MESSAGE)
    done = (sync_dir / "DONE").is_file()
    if timed_out or not done or returncode not in (0, None):
        raise RuntimeError(
            f"重开复核工程读取失败（timed_out={timed_out}, returncode={returncode}）: {log_text[-600:]}"
        )
    readback_path = sync_dir / "readback.json"
    if not readback_path.is_file():
        raise RuntimeError(f"Mechanical 没有写出复核读回结果: {readback_path}")
    data = json.loads(readback_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("复核读回结果不是 JSON 对象")
    return data


# ---------------------------------------------------------------------------
# open / sync
# ---------------------------------------------------------------------------


def open_selection_review(
    case_path: str | Path,
    *,
    study_dir: str | Path,
    review_id: str,
    inventory_path: str | Path | None = None,
    run_root: str | Path | None = None,
    launch_gui: bool = True,
    timeout_s: int = 600,
    setup_timeout_s: int = 300,
    version: str = "252",
) -> dict[str, Any]:
    """生成带 NamedSelection 的 Workbench 复核工程并（可选）拉起 GUI，返回 CLI payload。"""
    if not isinstance(review_id, str) or not _REVIEW_ID_PATTERN.match(review_id):
        raise ValueError("review_id 格式非法（字母数字开头，仅字母数字 _ . -，最长 48）")
    case_file = Path(case_path).expanduser().resolve()
    bundle = load_case_file(case_file)
    study = Path(study_dir).expanduser().resolve()
    if not study.is_dir():
        raise FileNotFoundError(f"study 目录不存在: {study}")
    inventory_file = _resolve_inventory(study, inventory_path)
    inventory = json.loads(inventory_file.read_text(encoding="utf-8"))
    if not isinstance(inventory, dict):
        raise ValueError("inventory 必须是 JSON 对象")
    study_id = _study_id_of(study)

    root = Path(run_root).expanduser() if run_root else get_run_root()
    review_dir = (root / "reviews" / study_id / review_id).resolve()
    if not str(review_dir).isascii():
        raise ValueError(f"复核临时目录必须为 ASCII: {review_dir}")
    if review_dir.exists():
        raise FileExistsError(f"review 目录已存在，拒绝覆盖: {review_dir}")
    evidence_dir = study / "04_preview" / review_id
    if evidence_dir.exists():
        raise FileExistsError(f"预览 / 复核证据目录已存在，拒绝覆盖: {evidence_dir}")

    active = _find_active_review(root, study_id)
    if active:
        raise RuntimeError(
            f"已有打开的 Workbench 复核窗口（review_id={active}）："
            "请先保存并关闭 Workbench 窗口，再发起新的复核"
        )

    targets, skipped = collect_review_targets(bundle.case, inventory)
    if not targets:
        raise ValueError("工况里没有可复核的绑定面组：先绑定固定约束、载荷等作用面")

    script = render_review_setup_script(targets)
    cleanup_review_dir = True
    evidence_created = False
    try:
        try:
            batch = run_workbench_mechanical_batch(
                review_dir,
                template="Static Structural",
                geometry_file=bundle.model_path,
                mech_setup_script=script,
                mech_readback_script=None,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                version=version,
                finalize_update=False,
            )
        except FileExistsError:
            # 预检后并发冒出来的 review_dir：不是本次创建的，不能删
            cleanup_review_dir = False
            raise
        if not (batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker):
            detail = _tail_detail(review_dir, ("review_setup_error.txt", "journal_log.txt"))
            raise RuntimeError(
                f"生成复核工程失败（timed_out={batch.timed_out}, failed_marker={batch.failed_marker}, "
                f"returncode={batch.returncode}）: {detail}"
            )
        result_path = review_dir / "review_setup_result.json"
        if not result_path.is_file():
            raise RuntimeError(f"Mechanical 没有写出复核工程结果: {result_path}")
        setup_result = json.loads(result_path.read_text(encoding="utf-8"))
        errors = setup_result.get("errors") or []
        if errors:
            raise RuntimeError("创建 NamedSelection 失败: " + "；".join(str(item) for item in errors))
        created = {
            str(item.get("ns_name")): item
            for item in (setup_result.get("named_selections") or [])
            if isinstance(item, Mapping)
        }
        for target in targets:
            if target["ns_name"] not in created:
                raise RuntimeError(f"Mechanical 没有创建 NamedSelection: {target['ns_name']}")

        # 批处理期间（1-2 分钟）可能有另一个并发 open 已完成并拉起了 GUI：在落证据/拉起前复核一次，
        # 发现活跃复核则拒绝并清理本次目录（降低 TOCTOU 窗口）。
        other_active = _find_active_review(root, study_id)
        if other_active is not None and other_active != review_id:
            raise RuntimeError(
                f"已有打开的 Workbench 复核窗口（review_id={other_active}）："
                "请先保存并关闭 Workbench 窗口，再发起新的复核"
            )

        project_path = review_dir / "proj" / "proj.wbpj"
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "review_id": review_id,
            "study_id": study_id,
            "study_dir": str(study),
            "case_path": str(case_file),
            "case_sha256": sha256_file(case_file),
            "model_sha256": sha256_file(bundle.model_path),
            "inventory_path": str(inventory_file),
            "inventory_sha256": sha256_file(inventory_file),
            "project_path": str(project_path),
            "review_dir": str(review_dir),
            "evidence_dir": str(evidence_dir),
            "created_at": utc_now(),
            "targets": targets,
            "skipped": skipped,
        }
        manifest_path = review_dir / "review_manifest.json"
        write_json_atomic(manifest_path, manifest)
        evidence_dir.mkdir(parents=True, exist_ok=False)
        evidence_created = True
        write_json_atomic(evidence_dir / "review_manifest.json", manifest)
    except BaseException:
        # 后置写盘失败也要清掉本次创建的重型目录/证据，避免 7 MB 半成品卡住同 review_id 重试；
        # 但并发冒出来的目录（FileExistsError）与已存在的 evidence 目录不是本次创建的，不能删
        if evidence_created:
            shutil.rmtree(evidence_dir, ignore_errors=True)
        if cleanup_review_dir:
            shutil.rmtree(review_dir, ignore_errors=True)
        raise

    launched = False
    pid: int | None = None
    launch_error: str | None = None
    if launch_gui:
        try:
            pid = launch_workbench_interactive(project_path, version=version)
            launched = True
        except (FileNotFoundError, RuntimeError, OSError) as exc:
            launch_error = str(exc)
    payload: dict[str, Any] = {
        "status": "ok",
        "review_id": review_id,
        "study_id": study_id,
        "project_path": str(project_path),
        "review_dir": str(review_dir),
        "manifest_path": str(manifest_path),
        "evidence_dir": str(evidence_dir),
        "targets": targets,
        "skipped": skipped,
        "launched": launched,
        "pid": pid,
    }
    if launch_error:
        payload["launch_error"] = launch_error
    return payload


def clean_selection_review(
    *,
    study_dir: str | Path,
    review_id: str | None = None,
    review_dir: str | Path | None = None,
    run_root: str | Path | None = None,
) -> dict[str, Any]:
    """Discard a review project directory without writing back to case.yaml."""
    if (review_id is None) == (review_dir is None):
        raise ValueError("需要 review_id 或 review_dir 之一")
    study = Path(study_dir).expanduser().resolve()
    study_id = _study_id_of(study)
    root = Path(run_root).expanduser() if run_root else get_run_root()
    if review_dir is not None:
        rdir = Path(review_dir).expanduser().resolve()
    else:
        if not isinstance(review_id, str) or not _REVIEW_ID_PATTERN.match(review_id):
            raise ValueError("review_id 格式非法（字母数字开头，仅字母数字 _ . -，最长 48）")
        rdir = (root / "reviews" / study_id / review_id).resolve()
    if not rdir.is_dir():
        raise FileNotFoundError(f"复核临时目录不存在: {rdir}")
    project_path = rdir / "proj" / "proj.wbpj"
    if project_path.is_file() and project_lock_state(project_path) == "active":
        raise RuntimeError(_LOCKED_MESSAGE)
    if not (rdir / "review_manifest.json").is_file() and not project_path.is_file():
        raise ValueError(f"目录不像复核临时目录（缺 review_manifest.json/proj.wbpj），拒绝删除: {rdir}")
    shutil.rmtree(rdir)
    return {
        "status": "cleaned",
        "review_dir": str(rdir),
        "cleaned": True,
        "existed": True,
    }


def sync_selections_from_project(
    case_path: str | Path,
    *,
    study_dir: str | Path,
    review_id: str | None = None,
    review_dir: str | Path | None = None,
    inventory_path: str | Path | None = None,
    run_root: str | Path | None = None,
    timeout_s: int = 300,
    setup_timeout_s: int = 120,
    version: str = "252",
    force: bool = False,
    force_reason: str | None = None,
) -> dict[str, Any]:
    """读取复核工程里的 NamedSelection 面编号，diff 后原子写回 case.yaml 并清理重型目录。"""
    if (review_id is None) == (review_dir is None):
        raise ValueError("需要 review_id 或 review_dir 之一")
    case_file = Path(case_path).expanduser().resolve()
    bundle = load_case_file(case_file)
    study = Path(study_dir).expanduser().resolve()
    if not study.is_dir():
        raise FileNotFoundError(f"study 目录不存在: {study}")
    study_id = _study_id_of(study)
    root = Path(run_root).expanduser() if run_root else get_run_root()
    if review_dir is not None:
        rdir = Path(review_dir).expanduser().resolve()
    else:
        if not isinstance(review_id, str) or not _REVIEW_ID_PATTERN.match(review_id):
            raise ValueError("review_id 格式非法（字母数字开头，仅字母数字 _ . -，最长 48）")
        rdir = (root / "reviews" / study_id / review_id).resolve()
    if not str(rdir).isascii():
        raise ValueError(f"复核临时目录必须为 ASCII: {rdir}")

    manifest_path = rdir / "review_manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"复核清单不存在（可能已同步并清理）: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("复核清单必须是 JSON 对象")
    targets = manifest.get("targets")
    if (
        not isinstance(targets, list)
        or not targets
        or any(
            not isinstance(item, Mapping)
            or not str(item.get("selector") or "").strip()
            or not str(item.get("ns_name") or "").strip()
            for item in targets
        )
    ):
        raise ValueError("复核清单 targets 缺失或不合法，拒绝同步（保留复核工程）")
    manifest_case_raw = str(manifest.get("case_path") or "").strip()
    if not manifest_case_raw:
        raise ValueError("复核清单缺少 case_path，拒绝同步（保留复核工程）")
    manifest_case = Path(manifest_case_raw).expanduser()
    try:
        manifest_case_resolved = manifest_case.resolve()
    except OSError:
        manifest_case_resolved = manifest_case
    if manifest_case_resolved != case_file:
        raise ValueError("复核清单对应的不是这个 case.yaml")
    resolved_review_id = str(manifest.get("review_id") or review_id or rdir.name)
    if not _REVIEW_ID_PATTERN.match(resolved_review_id):
        raise ValueError(
            f"复核清单 review_id 格式非法（字母数字开头，仅字母数字 _ . -，最长 48）: {resolved_review_id!r}"
        )
    project_path = Path(
        str(manifest.get("project_path") or (rdir / "proj" / "proj.wbpj"))
    ).expanduser().resolve()
    if not project_path.is_file():
        raise FileNotFoundError(f"复核工程不存在: {project_path}")
    if not str(project_path).isascii():
        raise ValueError(f"复核工程路径必须为 ASCII: {project_path}")

    state = project_lock_state(project_path)
    if state == "active":
        raise RuntimeError(_LOCKED_MESSAGE)
    stale_lock_cleaned = False
    if state == "stale":
        try:
            _lock_file_for(project_path).unlink()
            stale_lock_cleaned = True
        except OSError as exc:
            raise RuntimeError(f"复核工程有残留锁文件且无法清理: {exc}") from exc

    inventory_file = _resolve_inventory(study, inventory_path)
    inventory_bytes = inventory_file.read_bytes()
    inventory = json.loads(inventory_bytes.decode("utf-8"))
    inventory_face_ids = _inventory_face_ids(inventory)

    # Fail-closed stale detection: case/model/inventory/target geometry must
    # match the snapshot recorded when the review project was created.
    stale_reasons: list[str] = []
    current_case_sha = sha256_file(case_file)
    manifest_case_sha = manifest.get("case_sha256")
    if not isinstance(manifest_case_sha, str) or manifest_case_sha.strip().lower() != current_case_sha:
        stale_reasons.append("case_changed")
    current_model_sha = sha256_file(bundle.model_path)
    manifest_model_sha = manifest.get("model_sha256")
    if not isinstance(manifest_model_sha, str) or manifest_model_sha.strip().lower() != current_model_sha:
        stale_reasons.append("model_changed")
    current_inventory_sha = sha256_file(inventory_file)
    manifest_inventory_sha = manifest.get("inventory_sha256")
    if (
        not isinstance(manifest_inventory_sha, str)
        or manifest_inventory_sha.strip().lower() != current_inventory_sha
    ):
        stale_reasons.append("inventory_changed")
    for target in manifest.get("targets") or []:
        if not isinstance(target, Mapping):
            continue
        selector = str(target.get("selector") or "")
        recorded_sig = target.get("geometry_signature")
        original_ids = target.get("original_face_ids") or []
        current_sig = target_geometry_signature(inventory, list(original_ids))
        if not isinstance(recorded_sig, dict):
            stale_reasons.append(f"target_geometry_signature_missing:{selector}")
        elif recorded_sig != current_sig:
            stale_reasons.append(f"target_geometry_changed:{selector}")
    stale_reasons = list(dict.fromkeys(stale_reasons))
    if stale_reasons and not force:
        raise ReviewStaleError(
            "review_stale: " + ", ".join(stale_reasons)
            + "；请重新生成复核工程或显式确认 --force 强制写回",
            reasons=stale_reasons,
        )
    force_reason_text = str(force_reason).strip() if force_reason is not None else ""
    if force and stale_reasons and not force_reason_text:
        raise ValueError("--force 必须同时提供 --force-reason 说明强制写回原因")

    readback = _run_existing_project_readback(
        project_path,
        rdir,
        timeout_s=timeout_s,
        setup_timeout_s=setup_timeout_s,
        version=version,
    )

    current_rule_ids: dict[str, list[int]] = {}
    for target in manifest.get("targets") or []:
        if not isinstance(target, Mapping):
            continue
        selector = str(target.get("selector") or "")
        if not selector:
            continue
        ids = _resolve_rule_face_ids(bundle.case, selector, inventory)
        if ids is not None:
            current_rule_ids[selector] = [int(item) for item in ids]

    changes, problems = compute_review_changes(
        manifest,
        readback,
        current_rule_ids=current_rule_ids,
        inventory_face_ids=inventory_face_ids,
    )
    if problems:
        raise RuntimeError("读回的面组有问题，未写回 case.yaml：" + "；".join(problems))

    sha_before, sha_after = apply_review_changes(case_file, changes)
    applied = any(item.get("status") == "changed" for item in changes)
    summary = [format_change_summary(item) for item in changes]
    rule_mode_changed = [
        str(item.get("selector"))
        for item in changes
        if item.get("status") == "changed" and item.get("rule_mode_changed")
    ]
    for item in changes:
        if item.get("status") == "changed" and item.get("rule_mode_changed"):
            summary.append(
                f"{item.get('label')}：原规则模式 {item.get('before_mode')} 已固化为 face_ids"
                "（后续几何重盘点不再自动跟踪极值面）"
            )
    backup_path = case_file.with_name(case_file.name + ".bak")
    backup_record = str(backup_path) if applied and backup_path.is_file() else None

    evidence_dir = study / "04_preview" / resolved_review_id
    evidence_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(evidence_dir / "review_manifest.json", manifest)
    sync_result = {
        "schema_version": SCHEMA_VERSION,
        "status": "ok",
        "review_id": resolved_review_id,
        "synced_at": utc_now(),
        "case_path": str(case_file),
        "applied": applied,
        "case_sha256_before": sha_before,
        "case_sha256_after": sha_after,
        "changes": changes,
        "summary": summary,
        "rule_mode_changed": rule_mode_changed,
        "backup_path": backup_record,
        "comment_loss_risk": bool(applied),
        "stale_reasons": stale_reasons,
        "force_used": bool(force and stale_reasons),
        "force_reason": force_reason_text or None,
        "stale_lock_cleaned": stale_lock_cleaned,
    }
    sync_path = evidence_dir / "sync_result.json"
    write_json_atomic(sync_path, sync_result)

    cleaned = True
    cleanup_error: str | None = None
    try:
        shutil.rmtree(rdir)
    except OSError as exc:
        cleaned = False
        cleanup_error = str(exc)
        if rdir.exists():
            # 清理失败不阻断结果；下一次 sync 前可手动删除
            pass

    payload: dict[str, Any] = {
        "status": "ok",
        "review_id": resolved_review_id,
        "case": str(case_file),
        "applied": applied,
        "changes": changes,
        "summary": summary,
        "rule_mode_changed": rule_mode_changed,
        "backup_path": backup_record,
        "comment_loss_risk": bool(applied),
        "stale_reasons": stale_reasons,
        "force_used": bool(force and stale_reasons),
        "force_reason": force_reason_text or None,
        "case_sha256_before": sha_before,
        "case_sha256_after": sha_after,
        "sync_result_path": str(sync_path),
        "stale_lock_cleaned": stale_lock_cleaned,
        "cleaned_review_dir": cleaned,
    }
    if cleanup_error:
        payload["cleanup_error"] = cleanup_error
    return payload
