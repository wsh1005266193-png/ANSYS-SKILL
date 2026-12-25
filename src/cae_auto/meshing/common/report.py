"""Markdown report rendering for mesh-only runs (Mechanical solid/structural)."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence


def _escape_cell(text: str) -> str:
    """Escape Markdown table cell content: pipes and line breaks break tables."""
    return (
        text.replace("|", "\\|")
        .replace("\r\n", " ")
        .replace("\r", " ")
        .replace("\n", " ")
    )


def _fmt(value: Any) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, float):
        if not math.isfinite(value):
            return "—"
        return f"{value:.6g}"
    if isinstance(value, (list, tuple)):
        return ", ".join(_fmt(v) for v in value) if value else "—"
    if isinstance(value, Mapping):
        return (
            "; ".join(f"{_escape_cell(str(k))}={_fmt(v)}" for k, v in value.items())
            if value
            else "—"
        )
    if isinstance(value, str):
        return _escape_cell(value)
    return _escape_cell(str(value))


def _as_bool(value: Any) -> bool:
    """Explicit boolean conversion; string ``"False"`` must never be truthy."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "pass", "ok")
    if isinstance(value, (int, float)):
        return value != 0
    return False


def _control_rows(applied: Mapping[str, Any]) -> list[tuple[str, str, str, bool | None]]:
    rows: list[tuple[str, str, str, bool | None]] = []
    if "global_size_ok" in applied:
        rows.append(
            (
                "全局单元尺寸 (mm)",
                _fmt(applied.get("requested_global_size_mm")),
                _fmt(applied.get("readback_global_size_mm")),
                _as_bool(applied.get("global_size_ok")),
            )
        )
    if "use_adaptive_sizing_ok" in applied or "readback_use_adaptive_sizing" in applied:
        rows.append(
            (
                "UseAdaptiveSizing",
                "False",
                _fmt(applied.get("readback_use_adaptive_sizing")),
                _as_bool(applied.get("use_adaptive_sizing_ok")),
            )
        )
    if "element_order_ok" in applied:
        setting_ok = applied.get("element_order_setting_ok", applied.get("element_order_ok"))
        mesh_ok = applied.get("element_order_mesh_ok", applied.get("element_order_ok"))
        rows.append(
            (
                "单元阶次（设置回读）",
                _fmt(applied.get("requested_element_order")),
                _fmt(applied.get("readback_element_order")),
                _as_bool(setting_ok),
            )
        )
        rows.append(
            (
                "单元阶次（GenerateMesh 后）",
                _fmt(applied.get("requested_element_order")),
                _fmt(applied.get("readback_mesh_element_order")),
                _as_bool(mesh_ok),
            )
        )
    if "capture_curvature_ok" in applied:
        rows.append(
            (
                "CaptureCurvature",
                _fmt(applied.get("requested_capture_curvature")),
                _fmt(applied.get("readback_capture_curvature")),
                _as_bool(applied.get("capture_curvature_ok")),
            )
        )
    if "curvature_angle_ok" in applied:
        rows.append(
            (
                "CurvatureNormalAngle (deg)",
                _fmt(applied.get("requested_curvature_normal_angle_deg")),
                _fmt(applied.get("readback_curvature_normal_angle_deg")),
                _as_bool(applied.get("curvature_angle_ok")),
            )
        )
    if "growth_rate_ok" in applied:
        rows.append(
            (
                "GrowthRate",
                _fmt(applied.get("requested_growth_rate")),
                _fmt(applied.get("readback_growth_rate")),
                _as_bool(applied.get("growth_rate_ok")),
            )
        )
    if "refinements_ok" in applied:
        details = applied.get("refinement_details")
        rows.append(
            (
                "局部 sizing 控制数量",
                f"{len(details) if isinstance(details, list) else '—'} 项",
                "见下表",
                _as_bool(applied.get("refinements_ok")),
            )
        )
    if "all_ok" in applied:
        rows.append(("全部控制项回读", "—", "—", _as_bool(applied.get("all_ok"))))
    return rows


def _refinement_rows(details: Any) -> list[str]:
    if not isinstance(details, list) or not details:
        return []
    lines = [
        "| 类型 | 选中实体 ID | 请求尺寸 mm | 回读尺寸 mm | 请求行为 | 回读行为 | 回读名称 / 类型 / Suppressed | 回读位置 ID | 结果 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for d in details:
        if not isinstance(d, Mapping):
            continue
        name_type = "{} / {} / {}".format(
            _fmt(d.get("readback_name")), _fmt(d.get("readback_type")), _fmt(d.get("readback_suppressed"))
        )
        lines.append(
            "| {k} | {sel} | {req} | {got} | {rb} | {gb} | {nt} | {loc} | {ok} |".format(
                k=_fmt(d.get("kind")),
                sel=_fmt(d.get("selected_entity_ids")),
                req=_fmt(d.get("requested_size_mm")),
                got=_fmt(d.get("readback_size_mm")),
                rb=_fmt(d.get("requested_behavior")),
                gb=_fmt(d.get("readback_behavior")),
                nt=name_type,
                loc=_fmt(d.get("readback_location_ids")),
                ok="PASS" if _as_bool(d.get("ok")) else "FAIL",
            )
        )
    return lines


def render_ansys_quality_stats(stats: Any) -> str:
    """Render ANSYS-native warning/error count statistics for volume metrics."""
    if not isinstance(stats, Mapping) or not stats:
        return ""
    lines = [
        "| 指标 | Error 超限单元数 | Error 超限占比 | Warning 超限单元数 | Warning 限值 | Error 限值 |",
        "|---|---:|---:|---:|---|---|",
    ]
    for name, rec in stats.items():
        if not isinstance(rec, Mapping):
            continue
        lines.append(
            "| {n} | {cf} | {pf} | {cw} | {wl} | {el} |".format(
                n=_fmt(name),
                cf=_fmt(rec.get("count_failed")),
                pf=_fmt(rec.get("percentage_failed")),
                cw=_fmt(rec.get("warning_count")),
                wl=_fmt(rec.get("warning_limit")),
                el=_fmt(rec.get("error_limit")),
            )
        )
    return "\n".join(lines) + "\n"


def render_mesh_report(
    *,
    title: str,
    run_info: Mapping[str, Any],
    sizing: Mapping[str, Any],
    applied_controls: Mapping[str, Any],
    mesh_stats: Mapping[str, Any],
    metrics: Mapping[str, Mapping[str, Any]],
    quality: Mapping[str, Any],
    assumptions: Sequence[str],
    extra_sections: Sequence[tuple[str, str]] = (),
    flips: Sequence[str] = (),
) -> str:
    """Render the mesh report. ``quality`` uses the shared passed/failed_count/checks schema."""
    lines: list[str] = [f"# {title}", ""]
    counter = 0

    def heading(text: str) -> None:
        nonlocal counter
        counter += 1
        lines.extend([f"## {counter}. {text}", ""])

    heading("运行信息")
    lines += ["| 项 | 值 |", "|---|---|"]
    for key, value in run_info.items():
        lines.append(f"| {key} | {_fmt(value)} |")
    lines.append("")

    if flips:
        heading("特别说明 / 阻塞与偏差")
        for item in flips:
            lines.append(f"- {item}")
        lines.append("")

    heading("尺寸推导与档位")
    if sizing:
        lines += ["| 项 | 值 |", "|---|---|"]
        for key, value in sizing.items():
            lines.append(f"| {key} | {_fmt(value)} |")
    else:
        lines.append("（无尺寸推导记录）")
    lines.append("")

    heading("实际生效的控制项核对（GenerateMesh 之后回读）")
    rows = _control_rows(applied_controls) if applied_controls else []
    if rows:
        lines += ["| 检查 | 期望 | 回读/实际 | 结果 |", "|---|---|---|---|"]
        for name, expected, actual, ok in rows:
            result_text = "PASS" if ok else "FAIL" if ok is not None else "—"
            lines.append(f"| {name} | {expected} | {actual} | {result_text} |")
        lines.append("")
        detail_lines = _refinement_rows(applied_controls.get("refinement_details"))
        if detail_lines:
            lines += detail_lines
    else:
        lines.append("（无控制项回读记录）")
    lines.append("")

    heading("网格规模")
    lines += ["| 项 | 值 |", "|---|---|"]
    for key, value in mesh_stats.items():
        lines.append(f"| {key} | {_fmt(value)} |")
    lines.append("")

    heading("质量指标（ANSYS Mechanical 原生体积网格指标）")
    if metrics:
        lines += ["| 指标 | Minimum | Maximum | Average | StandardDeviation |", "|---|---|---|---|---|"]
        for name, rec in metrics.items():
            lines.append(
                f"| {name} | {_fmt(rec.get('minimum'))} | {_fmt(rec.get('maximum'))} | {_fmt(rec.get('average'))} | {_fmt(rec.get('standard_deviation'))} |"
            )
    else:
        lines.append("（未取得质量指标）")
    lines.append("")

    heading("质量门槛判定")
    passed = _as_bool(quality.get("passed"))
    lines.append(f"**总体结论：{'PASS' if passed else 'FAIL'}**（未通过项 {quality.get('failed_count', '—')}）")
    lines.append("")
    checks = quality.get("checks") if isinstance(quality.get("checks"), list) else []
    if checks:
        lines += ["| 检查项 | 实际值 | 比较 | 阈值 | 结果 | 备注 |", "|---|---|---|---|---|---|"]
        for check in checks:
            actual = check.get("actual")
            if isinstance(actual, Mapping):
                actual_text = ", ".join(f"{k}={_fmt(v)}" for k, v in actual.items())
            else:
                actual_text = _fmt(actual)
            lines.append(
                "| {name} | {actual} | {comp} | {thr} | {res} | {detail} |".format(
                    name=_fmt(check.get("name")),
                    actual=actual_text,
                    comp=_fmt(check.get("comparator")),
                    thr=_fmt(check.get("threshold")),
                    res="PASS" if _as_bool(check.get("passed")) else "FAIL",
                    detail=_fmt(check.get("detail") or ""),
                )
            )
    else:
        lines.append("（无门槛检查记录）")
    lines.append("")

    for section_heading, body in extra_sections:
        heading(section_heading)
        lines += [body.rstrip(), ""]

    heading("默认假设与边界")
    for item in assumptions:
        lines.append(f"- {item}")
    lines.append("")
    return "\n".join(lines) + "\n"
