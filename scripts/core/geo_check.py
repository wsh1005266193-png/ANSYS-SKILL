"""几何体检（任务书 §10：阶段 C 网格前必须体检，结论经你确认后才网格）。

两层：
  L1 STEP 文本体检 —— 本脚本，纯标准库，不启动 ANSYS：
       长度单位、来源 CAD、实体/面/曲面类型计数、顶点估算包围盒、建模公差、可简化特征候选
  L2 CAD 内核实查 —— 需在 Mechanical 中执行：体积/面积、小面（logo/文字面）、缝隙/干涉、体间接触
L1 只能给线索与候选，不能替代 L2；WARN 项即「需你确认」清单。

用法：python geo_check.py --step <file.stp> [--stage stageC] [--fillet-r 3.0] [--dia-tol 0.25]
退出码：0 无 ERROR（WARN 需确认）/ 2 致命（解析失败或存在 ERROR 级体检项）
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from logging_setup import setup  # noqa: E402

REAL = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
STEP_STRING = r"(?:'(?:[^']|'')*'|\"[^\"]*\")"
_TOKEN_RE = re.compile(STEP_STRING + r"|/\*.*?\*/|;", re.S)
_ENTITY_RE = re.compile(r"#(\d+)\s*=\s*(.+)$", re.S)
_NAME_RE = re.compile(r"([A-Z0-9_]+)\s*\(")
_WS_RE = re.compile(r"\s+")
_CYL_RE = re.compile(
    r"CYLINDRICAL_SURFACE\s*\(\s*" + STEP_STRING + r"\s*,\s*#\d+\s*,\s*(" + REAL + r")\s*\)")
_POINT_RE = re.compile(
    r"CARTESIAN_POINT\s*\(\s*" + STEP_STRING + r"\s*,\s*\(\s*(" + REAL + r")\s*,\s*(" + REAL
    + r")\s*,\s*(" + REAL + r")\s*\)")
_VERTEX_POINT_RE = re.compile(
    r"VERTEX_POINT\s*\(\s*" + STEP_STRING + r"\s*,\s*#(\d+)\s*\)")
_SI_LEN_RE = re.compile(r"SI_UNIT\s*\(\s*(\.[A-Z]+\.|\$)?\s*,\s*\.METRE\.\s*\)")
_CONV_NAME_RE = re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'([^']*)'", re.I)
_UNCERT_RE = re.compile(
    r"UNCERTAINTY_MEASURE_WITH_UNIT\s*\(\s*LENGTH_MEASURE\s*\(\s*(" + REAL + r")\s*\)")
_SCHEMA_RE = re.compile(r"FILE_SCHEMA\s*\(\s*\(\s*(.*?)\s*\)\s*\)\s*;", re.S)
_FILENAME_RE = re.compile(r"FILE_NAME\s*\((.*?)\)\s*;", re.S)
_DESC_RE = re.compile(r"FILE_DESCRIPTION\s*\(\s*\(\s*'((?:[^']|'')*)'")

SOLID_TYPES = ("MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS", "FACETED_BREP")
SURFACE_TYPES = {
    "PLANE": "平面",
    "CYLINDRICAL_SURFACE": "圆柱面",
    "CONICAL_SURFACE": "圆锥面",
    "SPHERICAL_SURFACE": "球面",
    "TOROIDAL_SURFACE": "环面",
    "DEGENERATE_TOROIDAL_SURFACE": "退化环面",
    "B_SPLINE_SURFACE_WITH_KNOTS": "B 样条曲面",
    "B_SPLINE_SURFACE": "B 样条曲面(无节点)",
    "OFFSET_SURFACE": "偏置曲面",
    "SURFACE_OF_LINEAR_EXTRUSION": "拉伸曲面",
    "SURFACE_OF_REVOLUTION": "回转曲面",
    "RULED_SURFACE": "直纹曲面",
}
SI_PREFIX = {"": "m", "MILLI": "mm", "CENTI": "cm", "MICRO": "um", "KILO": "km"}
MM_PER_UNIT = {
    "mm": 1.0, "m": 1000.0, "cm": 10.0, "um": 1.0e-3, "km": 1.0e6,
    "inch": 25.4, "inches": 25.4, "in": 25.4,
    "foot": 304.8, "feet": 304.8, "ft": 304.8, "yard": 914.4, "mil": 0.0254, "micron": 1.0e-3,
}
# 常用螺纹过孔直径（mm），用于识别螺孔候选
SCREW_CLEARANCE = {"M2": 2.4, "M3": 3.4, "M4": 4.5, "M5": 5.5, "M6": 6.6, "M8": 9.0,
                   "M10": 11.0, "M12": 13.5, "M14": 15.5, "M16": 17.5, "M20": 22.0}


def read_step_text(path: Path) -> str:
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def iter_statements(text: str):
    """按 ';' 切分实体语句；字符串与注释内的 ';' 不作分隔。"""
    start = 0
    for m in _TOKEN_RE.finditer(text):
        if m.group(0) == ";":
            yield text[start:m.start()]
            start = m.end()
    if text[start:].strip():
        yield text[start:]


def _split_top_level(s: str) -> list[str]:
    """按深度 0 的逗号切分；字符串内的逗号不切。"""
    parts, cur, depth, in_str, i = [], [], 0, False, 0
    while i < len(s):
        c = s[i]
        if in_str:
            cur.append(c)
            if c == "'":
                if i + 1 < len(s) and s[i + 1] == "'":
                    cur.append("'")
                    i += 1
                else:
                    in_str = False
        elif c == "'":
            in_str = True
            cur.append(c)
        elif c == "(":
            depth += 1
            cur.append(c)
        elif c == ")":
            depth -= 1
            cur.append(c)
        elif c == "," and depth == 0:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    if cur:
        parts.append("".join(cur).strip())
    return parts


def _unquote(v: str) -> str:
    v = v.strip()
    if v.startswith("("):  # 列表值：('a','b')
        return ", ".join(x.strip("'") for x in _split_top_level(v[1:-1]) if x.strip())
    return v.strip("'")


def parse_header(text: str) -> dict:
    hdr = {"schema": None, "description": None}
    m = _DESC_RE.search(text)
    if m:
        hdr["description"] = m.group(1).replace("''", "'")
    m = _SCHEMA_RE.search(text)
    if m:
        schema = m.group(1).strip("'")
        for code, label in (("203", "AP203"), ("214", "AP214"), ("242", "AP242")):
            if re.search(r"\b" + code + r"\b", schema):
                schema = f"{label} ({schema})"
                break
        hdr["schema"] = schema
    m = _FILENAME_RE.search(text)
    if m:
        keys = ("name", "time_stamp", "author", "organization", "preprocessor",
                "originating_system", "authorization")
        vals = [_unquote(p) for p in _split_top_level(m.group(1))]
        hdr.update(dict(zip(keys, vals)))
    return hdr


_UNIT_SYNONYMS = {"metre": "m", "meter": "m", "millimetre": "mm", "millimeter": "mm",
                  "inches": "inch", "feet": "foot", "yards": "yard", "mils": "mil"}


def _canon_unit(name: str) -> str:
    key = name.strip().lower()
    return _UNIT_SYNONYMS.get(key, key)


def length_unit_in(names: list[str], body: str) -> str | None:
    """单条实体语句声明的长度单位（已归一）；不是长度单位则返回 None。

    按语句判定：角度单位 CONVERSION_BASED_UNIT('DEGREE') 不算长度；
    同一单位的两种写法（SI_UNIT($,.METRE.) 与 CONVERSION_BASED_UNIT('METRE')）归一为 m。
    """
    if "SI_UNIT" in names:
        m = _SI_LEN_RE.search(body)
        if m:
            # 第二参数 `$`（或缺省）表示无 SI 前缀，即米
            prefix = "" if m.group(1) in (None, "$") else m.group(1).strip(".")
            return SI_PREFIX.get(prefix, f"SI:{prefix}")
        return None
    if "CONVERSION_BASED_UNIT" in names:
        m = _CONV_NAME_RE.search(body)
        if m and ("LENGTH_UNIT" in names or _canon_unit(m.group(1)) in MM_PER_UNIT):
            return _canon_unit(m.group(1))
    return None


def parse_step(text: str) -> dict:
    counts: Counter = Counter()
    cyl_radii, face_names, units = [], [], []
    points_by_id: dict[int, tuple[float, float, float]] = {}
    vertex_point_ids: set[int] = set()
    n_statements, bad_numbers = 0, 0
    for raw in iter_statements(text):
        s = _WS_RE.sub(" ", raw).strip()
        m = _ENTITY_RE.match(s)
        if not m:
            continue
        n_statements += 1
        entity_id = int(m.group(1))
        body = m.group(2)
        if body.startswith("("):  # 复合实体：括号内并列多个子实体
            names = _NAME_RE.findall(body)
        else:
            head = _NAME_RE.match(body)
            names = [head.group(1)] if head else []
        counts.update(names)
        u = length_unit_in(names, body)
        if u and u not in units:
            units.append(u)
        try:
            if "CYLINDRICAL_SURFACE" in names:
                mm = _CYL_RE.search(body)
                if mm:
                    cyl_radii.append(float(mm.group(1)))
            if "CARTESIAN_POINT" in names:
                mm = _POINT_RE.search(body)
                if mm:
                    points_by_id[entity_id] = (
                        float(mm.group(1)), float(mm.group(2)), float(mm.group(3)))
            if "VERTEX_POINT" in names:
                vm = _VERTEX_POINT_RE.search(body)
                if vm:
                    vertex_point_ids.add(int(vm.group(1)))
        except ValueError:
            bad_numbers += 1
        if "ADVANCED_FACE" in names or "FACE_SURFACE" in names:
            sm = re.match(STEP_STRING, body[body.index("(") + 1:].strip())
            face_names.append(sm.group(0)[1:-1].replace("''", "'") if sm else "")

    # 包围盒只取 B-rep 顶点（VERTEX_POINT）引用的坐标点；样条极点、圆心、放置原点等
    # 其它 CARTESIAN_POINT 不代表零件外沿，计入会系统性放大尺寸。
    points = [points_by_id[pid] for pid in sorted(vertex_point_ids) if pid in points_by_id]
    # 多个长度单位并存时，无法从文本判定几何实体用的是哪个 → 不换算，报出全部
    units_seen = sorted(set(units))
    unit = units_seen[0] if len(units_seen) == 1 else None
    mm_per_unit = MM_PER_UNIT.get(unit) if unit else None
    tol = _UNCERT_RE.search(text)
    return {
        "header": parse_header(text),
        "unit": unit,
        "units_seen": units_seen,
        "mm_per_unit": mm_per_unit,
        "tolerance_file": float(tol.group(1)) if tol else None,
        "entity_statements": n_statements,
        "bad_numbers": bad_numbers,
        "counts": {
            "solids": sum(counts[t] for t in SOLID_TYPES),
            "surface_models": counts["SHELL_BASED_SURFACE_MODEL"],
            "open_shells": counts["OPEN_SHELL"],
            "faces": counts["ADVANCED_FACE"] + counts["FACE_SURFACE"],
            "faceted_faces": counts["POLY_LOOP"],
            "edges": counts["EDGE_CURVE"],
            "vertices": counts["VERTEX_POINT"],
            "products": counts["PRODUCT"],
            # 实例映射会让同一实体出现多次（也会把基准点算进包围盒）；结构信号本身不复制几何
            "mapped_items": counts["MAPPED_ITEM"] + counts["CONTEXT_DEPENDENT_SHAPE_REPRESENTATION"],
            "structure_signals": counts["NEXT_ASSEMBLY_USAGE_OCCURRENCE"]
            + counts["ITEM_DEFINED_TRANSFORMATION"],
        },
        "surfaces": {SURFACE_TYPES[k]: counts[k] for k in SURFACE_TYPES},
        "cyl_radii_file": cyl_radii,
        "thread_named_faces": sum(1 for n in face_names if "thread" in n.lower()),
        "points": points,  # 仅 VERTEX_POINT 引用的坐标，用于估算包围盒，不写入报告
    }


def analyze(facts: dict, fillet_r: float, dia_tol: float) -> dict:
    checks = []

    def add(level: str, title: str, detail: str = "", layer: str = "L1") -> None:
        checks.append({"level": level, "layer": layer, "title": title, "detail": detail,
                       "needs_confirm": level == "WARN"})

    unit, scale, c = facts["unit"], facts["mm_per_unit"], facts["counts"]
    # 多处实例映射才可能重复/平移几何；1 处是 SolidWorks 单零件导出的固定结构
    dup = c["mapped_items"] >= 2

    # --- 单位 ---
    if unit is None:
        add("ERROR", "长度单位无法唯一判定",
            f"文件中出现的长度单位：{facts['units_seen'] or '无声明'}；需在 CAD 中确认后再导入")
    elif unit == "mm":
        add("INFO", "长度单位 mm")
    else:
        add("WARN", f"长度单位非 mm：{unit}",
            "导入与 YAML geometry.units_hint 必须按此单位解释，否则尺寸错 10~1000 倍")

    # --- 估算包围盒（仅 VERTEX_POINT 引用的顶点坐标，未计曲面外沿；含装配变换时不可靠） ---
    bbox = None
    if facts["points"]:
        xs, ys, zs = zip(*facts["points"])
        lo, hi = (min(xs), min(ys), min(zs)), (max(xs), max(ys), max(zs))
        dims_file = [hi[i] - lo[i] for i in range(3)]
        bbox = {"min_file": lo, "max_file": hi, "dims_file": dims_file, "unit": unit}
        if scale:
            dims_mm = [d * scale for d in dims_file]
            bbox["dims_mm"] = dims_mm
            bbox["diag_mm"] = sum(d * d for d in dims_mm) ** 0.5
            longest = max(dims_mm)
            if longest < 0.5:
                add("WARN", f"包围盒异常小（最长边 {longest:g} mm）", "疑似单位与数值不一致，需复核")
            elif longest > 50000:
                add("WARN", f"包围盒异常大（最长边 {longest:g} mm）", "疑似单位与数值不一致，需复核")
            else:
                add("WARN" if dup else "INFO",
                    f"估算包围盒 {dims_mm[0]:.3g} × {dims_mm[1]:.3g} × {dims_mm[2]:.3g} mm",
                    "按 B-rep 顶点（VERTEX_POINT）坐标估算，不含样条极点/圆心等非顶点，未计曲面外沿；仅用于单位与量级核对"
                    + ("；含多处实例映射，基准点会被算入、数值可能偏大，以 L2 为准"
                       if dup else ""))
        else:
            add("WARN", "包围盒未换算为 mm",
                f"单位 {unit or '未知'} 无换算系数；文件单位下尺寸 "
                + " × ".join(f"{d:.4g}" for d in dims_file))
    else:
        add("ERROR", "未解析到任何坐标点", "文件可能为空或格式异常")

    # --- 实体 ---
    if c["solids"] == 0:
        add("ERROR", "没有可网格的实体",
            f"曲面模型 {c['surface_models']} 个、刻面体 {c['faceted_faces']} 面；"
            "曲面模型无法直接生成实体网格")
    elif c["solids"] == 1:
        add("INFO", "单实体")
    else:
        add("WARN", f"多实体（{c['solids']} 个）",
            "需确认体间关系（接触/干涉/缝隙，L2 实测）；YAML contact_pairs 需你指定")
    if c["open_shells"]:
        add("WARN", f"含 {c['open_shells']} 个开放壳", "实体可能不闭合，L2 核查体积")
    if dup:
        add("WARN", f"含 {c['mapped_items']} 处实例映射",
            f"PRODUCT {c['products']} 个；实体数按文件内定义计、未展开实例，实际体数以 L2 为准")
    elif c["mapped_items"]:
        add("INFO", "含 1 处实例映射（单零件导出常见）", "按单实例处理")
    elif c["structure_signals"] and c["solids"] <= 1:
        add("INFO", f"含装配结构信号（{c['structure_signals']} 处）但仅 1 个实体",
            "按单实体处理")

    # --- 复杂度 ---
    faces = c["faces"] or c["faceted_faces"]
    if faces > 2000:
        add("WARN", f"面数偏多（{faces}）", "网格量与定位难度上升，建议先做简化（去圆角/螺孔/logo）")
    else:
        add("INFO", f"面数 {faces}，边 {c['edges']}")

    # --- 可简化特征候选（均为线索，需 L2 按面积确认） ---
    radii_mm = [r * scale for r in facts["cyl_radii_file"]] if scale else []
    dia_hist, unmatched, screw_r = Counter(), set(), []
    for r in radii_mm:
        d = 2.0 * r
        hit = next((k for k, v in SCREW_CLEARANCE.items() if abs(d - v) <= dia_tol), None)
        if hit:
            dia_hist[hit] += 1
            screw_r.append(r)
        else:
            unmatched.add(round(d, 3))
    n_torus = facts["surfaces"].get("环面", 0)
    n_small_cyl = sum(1 for r in radii_mm if r <= fillet_r and r not in screw_r)
    n_thread = facts["thread_named_faces"]
    candidates = {
        "fillet": {"small_cylinders": n_small_cyl, "tori": n_torus, "radius_le_mm": fillet_r},
        "screw_holes": {"by_size": dict(sorted(dia_hist.items())), "thread_named_faces": n_thread},
        "other_cylinder_diameters_mm": sorted(unmatched)[:40],
        "freeform_faces": facts["surfaces"].get("B 样条曲面", 0)
        + facts["surfaces"].get("B 样条曲面(无节点)", 0),
    }
    if n_small_cyl + n_torus:
        add("WARN", f"疑似小圆角候选 {n_small_cyl + n_torus} 处",
            f"半径 ≤ {fillet_r:g} mm 的圆柱面 {n_small_cyl} + 环面 {n_torus}；"
            "圆柱面也可能是小孔，需 L2 按面积确认后再决定是否去除")
    if sum(dia_hist.values()) + n_thread:
        add("WARN", f"疑似螺孔 {sum(dia_hist.values())} 个（按过孔直径）+ 螺纹命名面 {n_thread} 个",
            "直径分布 " + (", ".join(f"{k}×{v}" for k, v in sorted(dia_hist.items())) or "无")
            + f"；对讲深度与是否封堵需你确认")
    if candidates["freeform_faces"]:
        add("WARN", f"自由曲面 {candidates['freeform_faces']} 个",
            "可能对应 logo/文字/复杂外形；是否抑制需 L2 按面积确认")

    l2_todo = [
        "各实体体积 > 0、体间最小距离（缝隙/干涉判定，阈值取建模公差）",
        "面面积分布：极小面（logo/文字/碎面）清单与抑制建议",
        "圆角候选逐面面积确认（去圆角 vs 小孔）",
        "多实体间的接触对清单（供 YAML contact_pairs 填写）",
    ]
    return {"checks": checks, "bbox": bbox, "candidates": candidates, "l2_todo": l2_todo}


def render_markdown(res: dict) -> str:
    h, c = res["header"], res["counts"]
    md = ["# 几何体检报告（L1 · STEP 文本层）", "",
          f"- 文件：`{res['step_file']}`",
          f"- 大小：{res['size_bytes'] / 1024:.1f} KB；实体语句 {res['entity_statements']} 条",
          f"- 生成时间：{res['generated_at']}", "",
          "L1 只读 STEP 文本，不启动 ANSYS；缝隙/干涉、面积类结论见文末 L2 待办。", "",
          "## 1. 文件来源", "",
          "| 项 | 值 |", "|---|---|",
          f"| Schema | {h.get('schema') or '未识别'}"
          + (f"（文件描述：{h['description']}）" if h.get('description') else "") + " |",
          f"| 生成系统 | {h.get('originating_system') or '未标注'} |",
          f"| 前处理 | {h.get('preprocessor') or '未标注'} |",
          f"| 导出时间 | {h.get('time_stamp') or '未标注'} |",
          f"| 长度单位 | {res['unit'] or '无法唯一判定：' + str(res['units_seen'])} |",
          f"| 建模公差 | {_fmt_tol(res)} |", "",
          "## 2. 拓扑计数", "",
          "| 实体 | 曲面模型 | 面 | 边 | 顶点 | PRODUCT |", "|---|---|---|---|---|---|",
          f"| {c['solids']} | {c['surface_models']} | {c['faces'] or c['faceted_faces']} | "
          f"{c['edges']} | {c['vertices']} | {c['products']} |", "",
          "曲面类型：" + "，".join(f"{k} {v}" for k, v in res["surfaces"].items() if v) + "。", ""]
    b = res.get("bbox")
    if b and "dims_mm" in b:
        md += ["## 3. 估算包围盒", "",
               f"{b['dims_mm'][0]:.4g} × {b['dims_mm'][1]:.4g} × {b['dims_mm'][2]:.4g} mm"
               f"（对角线 {b['diag_mm']:.4g} mm）—— 按 B-rep 顶点坐标估算（VERTEX_POINT），"
               "未计曲面外沿。", ""]
    md += ["## 4. 体检结论", "", "| 级别 | 层 | 项 | 说明 | 需确认 |", "|---|---|---|---|---|"]
    for k in res["checks"]:
        md.append(f"| {k['level']} | {k['layer']} | {k['title']} | {k['detail']} | "
                  f"{'是' if k['needs_confirm'] else ''} |")
    cd = res["candidates"]
    md += ["", "## 5. 可简化特征候选（线索，需 L2 按面积确认）", "",
           f"- 小圆角候选：圆柱面 {cd['fillet']['small_cylinders']} + 环面 {cd['fillet']['tori']}"
           f"（判据：半径 ≤ {cd['fillet']['radius_le_mm']:g} mm，默认值，需复核）",
           f"- 螺孔候选：{cd['screw_holes']['by_size'] or '无'}；螺纹命名面 "
           f"{cd['screw_holes']['thread_named_faces']} 个",
           f"- 自由曲面：{cd['freeform_faces']} 个",
           f"- 其余圆柱直径（mm）：{cd['other_cylinder_diameters_mm'] or '无'}", "",
           "## 6. L2 待办（需在 Mechanical 中执行）", ""]
    md += [f"- [ ] {t}" for t in res["l2_todo"]]
    md += ["", "## 7. 本报告不能回答的问题", "",
           "- 缝隙与干涉（需 CAD 内核计算体间距离）",
           "- logo 面/碎面（需面面积）",
           "- 小圆柱面是圆角还是小孔（需面面积与邻接关系）", ""]
    return "\n".join(md)


def _fmt_tol(res: dict) -> str:
    t = res["tolerance_file"]
    if t is None:
        return "未标注"
    if res["mm_per_unit"]:
        return f"{t * res['mm_per_unit']:g} mm"
    return f"{t:g}（文件单位 {res['unit'] or '未知'}）"


def _finite_non_negative(text: str) -> float:
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"需为有限非负数，收到 {text!r}") from exc
    if not math.isfinite(value) or value < 0.0:
        raise argparse.ArgumentTypeError(f"需为有限非负数，收到 {text!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="几何体检 L1：STEP 文本层")
    ap.add_argument("--step", required=True)
    ap.add_argument("--stage", default="stageC")
    ap.add_argument("--fillet-r", type=_finite_non_negative, default=3.0,
                    help="小圆角半径阈值 mm（有限非负，默认值，需复核）")
    ap.add_argument("--dia-tol", type=_finite_non_negative, default=0.25,
                    help="过孔直径匹配容差 mm（有限非负，默认值，需复核）")
    return ap


def report_paths(log_path: str | Path) -> tuple[Path, Path]:
    """由日志路径生成报告 .json/.md 路径；直接拼接后缀，保留文件名中的点号。"""
    log_file = Path(log_path)
    stem = log_file.name[:-4] if log_file.name.lower().endswith(".log") else log_file.name
    base = log_file.with_name(stem)
    return base.with_name(base.name + ".json"), base.with_name(base.name + ".md")


def main() -> int:
    args = build_parser().parse_args()

    step = Path(args.step)
    if not step.is_file():
        print(f"FAIL: 文件不存在: {step}")
        return 2
    log = setup(args.stage, f"geo_check_{step.stem}")
    try:
        text = read_step_text(step)
        if "ISO-10303-21" not in text[:200]:
            raise ValueError("不是 STEP 文件（头部缺 ISO-10303-21）")
        log.detail(f"读取 {step}：{len(text)} 字符")
        facts = parse_step(text)
        res = analyze(facts, args.fillet_r, args.dia_tol)
        points_n = len(facts.pop("points"))
    except Exception as e:  # noqa: BLE001 —— fail-fast，全文落盘
        import traceback
        log.detail(traceback.format_exc())
        log.info(f"FAIL: 几何体检失败: {type(e).__name__}: {e}")
        return 2

    res.update(step_file=str(step), size_bytes=step.stat().st_size,
               generated_at=datetime.datetime.now().isoformat(timespec="seconds"),
               header=facts["header"],
               unit=facts["unit"], units_seen=facts["units_seen"], mm_per_unit=facts["mm_per_unit"],
               tolerance_file=facts["tolerance_file"], entity_statements=facts["entity_statements"],
               bad_numbers=facts["bad_numbers"], counts=facts["counts"], surfaces=facts["surfaces"])
    json_path, md_path = report_paths(log.path)
    json_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path.write_text(render_markdown(res), encoding="utf-8")

    n = Counter(k["level"] for k in res["checks"])
    log.info(f"几何体检 L1：{step.name}  实体 {res['counts']['solids']} / 面 "
             f"{res['counts']['faces'] or res['counts']['faceted_faces']} / 单位 {res['unit']}")
    for k in res["checks"]:
        log.info(f"  [{k['level']}] {k['title']}")
    log.detail(f"坐标点 {points_n} 个，数值解析失败 {res['bad_numbers']} 条")
    log.info(f"合计 ERROR={n['ERROR']} WARN={n['WARN']} INFO={n['INFO']}；报告：{md_path}")
    return 2 if n["ERROR"] else 0


if __name__ == "__main__":
    sys.exit(main())
