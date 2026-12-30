"""Selection highlight preview (Batch 2): colour bound faces & suggestion candidates and export one PNG.

实现说明（v252 实测的 Mechanical 脚本接口约束）：

- 脚本接口没有给 NamedSelection 指定颜色的 API；只有 ``NamedSelection.Activate()``
  会让该命名选择的面在 3D 视图里以红色高亮（并在图面左上角带名字图例）。
- 同一时刻只能有一个命名选择处于激活高亮状态。

因此流程是：按分类各建一个 NamedSelection → 逐个激活导出图片 → 用图像差分
（底图 vs 各组高亮图）把每组的面抠出来 → 按固定图例颜色合成为一张彩色高亮 PNG：

- 固定约束 ``supports``：#2f6feb（蓝）
- 载荷 ``loads``：#d73a49（红）
- 激励 / 热源 ``excitation``：#e8890c（橙）
- 预选候选 ``candidate``：#2ea043（绿）

产物写入 ``<study>/04_preview/<run_id>/selection_preview.png`` 与 ``preview_result.json``；
Workbench 临时工程放在 ``run_root`` 下，出图后删除。
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any, Mapping

from ..contract.loader import load_case_file
from ..paths import get_run_root
from .workbench_batch import run_workbench_mechanical_batch

PREVIEW_LEGEND: tuple[dict[str, str], ...] = (
    {"key": "supports", "label": "固定约束", "color": "#2f6feb"},
    {"key": "loads", "label": "载荷", "color": "#d73a49"},
    {"key": "excitation", "label": "激励 / 热源", "color": "#e8890c"},
    {"key": "candidate", "label": "预选候选", "color": "#2ea043"},
)

_RUN_ID_PATTERN = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")
_NS_PREFIX = {
    "supports": "PV_supports",
    "loads": "PV_loads",
    "excitation": "PV_excitation",
    "candidate": "PV_candidate",
    "topology": "PV_topology",
    "bolt": "PV_bolt",
}
_EXTRA_GROUPS: tuple[dict[str, str], ...] = (
    {"key": "topology", "label": "拓扑设计/排除区", "color": "#8250df"},
    {"key": "bolt", "label": "螺栓连接面", "color": "#8957e5"},
)


def _hex_to_rgb(color: str) -> tuple[int, int, int]:
    text = color.lstrip("#")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def _resolve_rule_face_ids(case: Any, selector: str, inventory: Mapping[str, Any]) -> list[int] | None:
    """借 planning.static_resolver 的规则解析，把选择器换成面编号；解析不了返回 None。"""
    from ..planning.static_resolver import _resolve_face_rule

    rule = getattr(case, "selection_rules", {}).get(selector)
    if rule is None:
        return None
    try:
        ids, _audit = _resolve_face_rule(rule, inventory)
        return [int(item) for item in ids]
    except Exception:
        return None


def collect_preview_groups_report(
    case_path: str | Path,
    inventory: Mapping[str, Any],
) -> dict[str, Any]:
    """Collect preview groups plus skipped selectors (parity with review targets).

    Topology design/exclude regions and bolt face overrides are included.
    Entity (body:) selectors are reported as entity_selector_unsupported instead
    of being silently dropped; unresolvable face rules are face_rule_unresolved.
    """
    from ..planning.selection_suggester import suggest_selections

    case = load_case_file(case_path).case
    faces_by_key: dict[str, list[int]] = {key: [] for key in _NS_PREFIX}
    skipped: list[dict[str, str]] = []
    seen_skipped: set[tuple[str, str]] = set()

    def add(key: str, selector: Any, usage: str) -> None:
        if not isinstance(selector, str) or not selector.strip():
            return
        text = selector.strip()
        if text.startswith("body:"):
            pair = (text, usage)
            if pair not in seen_skipped:
                seen_skipped.add(pair)
                skipped.append(
                    {
                        "selector": text,
                        "usage": usage,
                        "reason": "entity_selector_unsupported: 实体选择器暂不支持面级预览",
                    }
                )
            return
        ids = _resolve_rule_face_ids(case, text, inventory)
        if ids:
            faces_by_key[key].extend(ids)
        else:
            pair = (text, usage)
            if pair not in seen_skipped:
                seen_skipped.add(pair)
                skipped.append(
                    {
                        "selector": text,
                        "usage": usage,
                        "reason": "face_rule_unresolved: 无法从盘点解析这个选择器的面（缺少规则/body_extreme_centroid 或盘点缺失）",
                    }
                )

    for support in case.supports or []:
        add("supports", getattr(support, "target", None), "supports")
    for load in case.loads or []:
        add("loads", getattr(load, "target", None), "loads")
    thermal = getattr(case, "thermal", None)
    if thermal is not None:
        for source in getattr(thermal, "sources", []) or []:
            add("excitation", getattr(source, "target", None), "thermal_source")
        for selector in getattr(thermal, "convection_targets", []) or []:
            add("excitation", selector, "thermal_convection")
    harmonic = getattr(case, "harmonic_response", None)
    if harmonic is not None:
        add(
            "excitation",
            getattr(getattr(harmonic, "excitation", None), "target", None),
            "harmonic_excitation",
        )
    transient = getattr(case, "transient_structural", None)
    if transient is not None:
        add(
            "excitation",
            getattr(getattr(transient, "excitation", None), "target", None),
            "transient_excitation",
        )
    topology = getattr(case, "topology_optimization", None)
    if topology is not None:
        add("topology", getattr(topology, "design_region", None), "topology_design_region")
        for selector in getattr(topology, "exclude_regions", []) or []:
            add("topology", selector, "topology_exclude")
    for bolt in getattr(case, "bolts", None) or []:
        for field_name, usage in (
            ("reference_face_ids", "bolt_reference_face"),
            ("mobile_face_ids", "bolt_mobile_face"),
        ):
            raw_ids = getattr(bolt, field_name, None)
            if isinstance(raw_ids, (list, tuple)):
                faces_by_key["bolt"].extend(
                    int(item)
                    for item in raw_ids
                    if isinstance(item, int) and not isinstance(item, bool) and item > 0
                )

    try:
        suggested = suggest_selections(
            inventory,
            analysis_chain=getattr(case, "analysis_chain", None),
            existing_selectors=list(getattr(case, "selection_rules", {}).keys()),
        )
        for candidate in suggested.get("candidates", []):
            faces_by_key["candidate"].extend(int(x) for x in candidate.get("face_ids", []))
    except Exception:
        pass

    group_specs = [*PREVIEW_LEGEND, *_EXTRA_GROUPS]
    groups: list[dict[str, Any]] = []
    for legend in group_specs:
        key = legend["key"]
        face_ids = sorted(
            {
                item
                for item in faces_by_key.get(key, [])
                if isinstance(item, int) and not isinstance(item, bool) and item > 0
            }
        )
        if not face_ids:
            continue
        groups.append(
            {
                "key": key,
                "label": legend["label"],
                "color": legend["color"],
                "ns_name": _NS_PREFIX[key],
                "face_ids": face_ids,
            }
        )
    return {"groups": groups, "skipped": skipped}


def collect_preview_groups(
    case_path: str | Path,
    inventory: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper returning only the preview groups."""
    return collect_preview_groups_report(case_path, inventory)["groups"]


_SCRIPT_TEMPLATE = r'''"""CAE-AUTO selection preview: highlight face groups and export PNGs (IronPython 2.7)."""
import json
import os
import traceback

RD = os.path.normpath(r"@ROUND_DIR@")
STATUS_PATH = os.path.join(RD, "mech_status.txt")
OUT_PATH = os.path.join(RD, "selection_preview_result.json")
GROUPS = json.loads(@GROUPS_JSON@)


def export_png(path):
    try:
        ExtAPI.Graphics.ExportImage(path)
        if os.path.isfile(path):
            return None
        return "export returned but file missing"
    except Exception as exc:
        return repr(exc)


def main():
    model = ExtAPI.DataModel.Project.Model
    result = {"groups": [], "images": {}, "errors": []}
    ns_by_key = {}
    for group in GROUPS:
        key = group.get("key")
        ids = [int(x) for x in (group.get("face_ids") or []) if int(x) > 0]
        if not ids:
            continue
        try:
            ns = model.AddNamedSelection()
            ns.Name = group.get("ns_name") or ("PV_" + str(key))
            sel = ExtAPI.SelectionManager.CreateSelectionInfo(SelectionTypeEnum.GeometryEntities)
            sel.Ids = ids
            ns.Location = sel
            ns_by_key[key] = ns
            result["groups"].append({"key": key, "ns_name": ns.Name, "face_count": len(ids)})
        except Exception as exc:
            result["errors"].append("create %s: %r" % (key, exc))

    try:
        model.Geometry.Activate()
    except Exception as exc:
        result["errors"].append("activate geometry: %r" % (exc,))
    try:
        ExtAPI.Graphics.Camera.SetFit()
    except Exception as exc:
        result["errors"].append("camera fit: %r" % (exc,))

    base_path = os.path.join(RD, "base.png")
    err = export_png(base_path)
    result["images"]["base"] = base_path if os.path.isfile(base_path) else None
    if err:
        result["errors"].append("export base: " + str(err))

    for group in result["groups"]:
        key = group["key"]
        ns = ns_by_key.get(key)
        if ns is None:
            continue
        try:
            ns.Activate()
        except Exception as exc:
            result["errors"].append("activate %s: %r" % (key, exc))
            continue
        path = os.path.join(RD, "group_%s.png" % key)
        err = export_png(path)
        if os.path.isfile(path):
            result["images"][key] = path
        elif err:
            result["errors"].append("export %s: %s" % (key, err))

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
        fh = open(os.path.join(RD, "selection_preview_error.txt"), "wb")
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


def render_selection_preview_script(groups: list[Mapping[str, Any]]) -> str:
    """生成 Mechanical 侧脚本（ASCII），嵌入上色分组 JSON。"""
    payload = [
        {
            "key": method_key,
            "ns_name": str(group.get("ns_name") or _NS_PREFIX[str(method_key)]),
            "face_ids": [int(x) for x in group.get("face_ids", [])],
        }
        for group in groups
        for method_key in (group.get("key"),)
        if method_key in _NS_PREFIX
    ]
    # 双重 dumps：把分组 JSON 作为 Python 字符串字面量嵌进 IronPython 源码
    literal = json.dumps(json.dumps(payload, ensure_ascii=True))
    script = _SCRIPT_TEMPLATE.replace("@GROUPS_JSON@", literal)
    if not script.isascii():
        raise ValueError("生成的 Mechanical 脚本不是 ASCII")
    return script


def _compose_preview_image(
    base_path: Path,
    group_images: Mapping[str, str],
    groups: list[Mapping[str, Any]],
) -> tuple[Any, list[str], list[str]]:
    """用图像差分把各组的红线高亮面抠出来，按图例颜色合成一张 PNG。

    返回 (PIL.Image, 成功上色的组 key 列表, 说明/告警列表)。
    """
    try:
        import numpy as np
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - 环境缺库时给出明确报错
        raise RuntimeError(f"合成预览图需要 numpy 与 Pillow: {exc}") from exc

    base_img = Image.open(base_path).convert("RGB")
    base_arr = np.asarray(base_img).astype(np.float32)
    height, width = base_arr.shape[:2]
    composed = base_arr.copy()
    # Mechanical 自动绘制的命名选择图例文字区位于左上角；缩小排除区以减少
    # 误裁靠近左上角的真实高亮面（B-08 P2）。
    cut_h = int(height * 0.18)
    cut_w = int(width * 0.20)
    drawn: list[str] = []
    notes: list[str] = []
    # 绘制顺序：预选候选先画（底色），已绑定的用途（固定 / 载荷 / 激励）后画；
    # 同一块面既是已绑定又是候选时，以已绑定用途的颜色为准。
    priority = {"candidate": 0, "supports": 1, "loads": 2, "excitation": 3}
    ordered_groups = sorted(groups, key=lambda item: priority.get(str(item.get("key")), 9))
    for group in ordered_groups:
        key = str(group.get("key"))
        path = group_images.get(key)
        if not path or not Path(path).is_file():
            notes.append(f"{key}: 没有导出高亮图")
            continue
        arr = np.asarray(Image.open(path).convert("RGB")).astype(np.float32)
        if arr.shape != base_arr.shape:
            notes.append(f"{key}: 高亮图尺寸与底图不一致，跳过")
            continue
        diff = np.abs(arr - base_arr).sum(axis=2)
        # 高亮是红色叠加：R 通道要明显高于 G/B
        red = (arr[:, :, 0] >= arr[:, :, 1] + 6) & (arr[:, :, 0] >= arr[:, :, 2] + 6)
        mask = (diff > 55) & red
        mask[:cut_h, :cut_w] = False
        count = int(mask.sum())
        if count == 0:
            notes.append(f"{key}: 画面里没有可辨认的高亮像素（面可能在背面或被遮挡）")
            continue
        r, g, b = _hex_to_rgb(str(group.get("color") or "#888888"))
        color = np.array([r, g, b], dtype=np.float32)
        composed[mask] = base_arr[mask] * 0.35 + color * 0.65
        drawn.append(key)
    image = Image.fromarray(np.clip(composed, 0, 255).astype(np.uint8), mode="RGB")
    if drawn:
        from PIL import ImageDraw

        draw = ImageDraw.Draw(image)
        by_key = {str(group.get("key")): group for group in groups}
        bar_h = min(18, max(12, height // 8))
        y0 = max(0, height - bar_h)
        x = 4
        draw.rectangle([0, y0, width, height], fill=(255, 255, 255))
        for key in drawn:
            group = by_key.get(key) or {}
            r, g, b = _hex_to_rgb(str(group.get("color") or "#888888"))
            draw.rectangle([x, y0 + 3, x + 10, y0 + bar_h - 3], fill=(r, g, b))
            draw.text((x + 14, y0 + 3), key[:18], fill=(30, 30, 30))
            x += 24 + 7 * min(len(key), 18)
            if x > width - 30:
                break
    return image, drawn, notes


def run_selection_preview(
    case_path: str | Path,
    *,
    study_dir: str | Path,
    run_id: str,
    inventory_path: str | Path | None = None,
    run_root: str | Path | None = None,
    timeout_s: int = 600,
    setup_timeout_s: int = 300,
) -> dict[str, Any]:
    """在真实 Mechanical 里给面组上色并导出彩色高亮预览图，返回 CLI 输出 payload。"""
    if not isinstance(run_id, str) or not _RUN_ID_PATTERN.match(run_id):
        raise ValueError("run_id 格式非法（字母数字开头，仅字母数字 _ . -，最长 48）")
    case_file = Path(case_path).expanduser().resolve()
    bundle = load_case_file(case_file)
    study = Path(study_dir).expanduser().resolve()
    if not study.is_dir():
        raise FileNotFoundError(f"study 目录不存在: {study}")
    inv_path = (
        Path(inventory_path).expanduser().resolve()
        if inventory_path
        else study / "02_inventory" / "observed_inventory.json"
    )
    if not inv_path.is_file():
        raise FileNotFoundError(f"盘点文件不存在: {inv_path}")
    inventory = json.loads(inv_path.read_text(encoding="utf-8"))
    if not isinstance(inventory, dict):
        raise ValueError("inventory 必须是 JSON 对象")

    preview_report = collect_preview_groups_report(case_file, inventory)
    groups = preview_report["groups"]
    skipped = preview_report["skipped"]
    if not groups:
        raise ValueError(
            "没有可预览的面：工况里没有绑定面组（约束 / 载荷 / 激励 / 拓扑 / 螺栓），也没有预选候选"
        )

    preview_dir = study / "04_preview" / run_id
    if preview_dir.exists():
        raise FileExistsError(f"预览目录已存在，拒绝覆盖: {preview_dir}")

    root = Path(run_root).expanduser() if run_root else get_run_root()
    round_dir = (root / bundle.case.case_id / f"selection_preview_{run_id}").resolve()
    if round_dir.exists():
        # 上游批处理也会拒绝覆盖；先拦住，避免 finally 把旧运行证据目录删掉
        raise FileExistsError(f"round_dir 已存在，拒绝覆盖旧证据: {round_dir}")
    script = render_selection_preview_script(groups)
    cleanup_round_dir = True
    try:
        try:
            batch = run_workbench_mechanical_batch(
                round_dir,
                template="Static Structural",
                geometry_file=bundle.model_path,
                mech_setup_script=script,
                mech_readback_script=None,
                timeout_s=timeout_s,
                setup_timeout_s=setup_timeout_s,
                finalize_update=False,
            )
        except FileExistsError:
            # 调用前检查后并发冒出来的 round_dir：不是本次创建的，不能删
            cleanup_round_dir = False
            raise
        if not (batch.done and batch.returncode == 0 and not batch.timed_out and not batch.failed_marker):
            detail = ""
            for name in ("selection_preview_error.txt", "journal_log.txt"):
                p = round_dir / name
                if p.is_file():
                    detail = p.read_text(encoding="utf-8", errors="replace")[-600:]
                    break
            raise RuntimeError(
                f"3D 预览批处理失败（timed_out={batch.timed_out}, failed_marker={batch.failed_marker}, "
                f"returncode={batch.returncode}）: {detail}"
            )
        result_path = round_dir / "selection_preview_result.json"
        if not result_path.is_file():
            raise RuntimeError(f"Mechanical 没有写出预览结果: {result_path}")
        result = json.loads(result_path.read_text(encoding="utf-8"))
        base_path = Path(str(result.get("images", {}).get("base") or ""))
        if not base_path.is_file():
            raise RuntimeError("Mechanical 没有导出底图 base.png")
        images = {str(k): str(v) for k, v in (result.get("images") or {}).items() if k != "base"}
        composed, drawn_keys, notes = _compose_preview_image(base_path, images, groups)
        if not drawn_keys:
            raise RuntimeError(
                "预览图里没有识别到任何高亮面（可能面的朝向被遮挡）: " + "；".join(notes)
            )

        preview_dir.mkdir(parents=True, exist_ok=False)
        try:
            image_out = preview_dir / "selection_preview.png"
            composed.save(image_out, format="PNG")
            legend = [
                {"key": str(group["key"]), "label": str(group["label"]), "color": str(group["color"])}
                for group in groups
                if str(group["key"]) in drawn_keys
            ]
            group_summary = [
                {
                    "key": str(group["key"]),
                    "label": str(group["label"]),
                    "color": str(group["color"]),
                    "face_count": len(group["face_ids"]),
                    "drawn": str(group["key"]) in drawn_keys,
                }
                for group in groups
            ]
            payload = {
                "status": "ok",
                "preview_id": run_id,
                "image_path": str(image_out),
                "result_path": str(preview_dir / "preview_result.json"),
                "legend": legend,
                "groups": group_summary,
                "skipped": skipped,
                "notes": notes,
            }
            (preview_dir / "preview_result.json").write_text(
                json.dumps({"schema_version": "1.0", **payload}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except BaseException:
            # 本次新建的 preview_dir 保存/写 JSON 失败时清理半成品，避免同 run_id 重试被 FileExistsError 拒绝。
            shutil.rmtree(preview_dir, ignore_errors=True)
            raise
        return payload
    finally:
        # 重型 Workbench 临时工程用完即清理，只留 PNG 与摘要 JSON；
        # 只清本次运行创建的目录（并发/遗留的旧证据目录不能删）
        if cleanup_round_dir:
            shutil.rmtree(round_dir, ignore_errors=True)
