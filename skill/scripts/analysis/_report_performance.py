"""Performance-group report rendering, shared by Markdown and HTML.

Selection, audit rows, metric notes, and dual-axis charts share one
report contract. The caller still owns the report render context.
"""
from __future__ import annotations

from analysis._report_html import (
    EMPTY_HTML,
    EMPTY_MD,
    METRIC_FIELDS,
    REPORT_REPRESENTATIVE_LIMIT,
    _append_report_block,
    _business_patterns_block,
    _metrics_contract_text,
    _performance_reference,
    fmt_float,
    fmt_int,
    fmt_metric,
    html_table,
    md_escape_text,
    md_table,
)
from analysis.report_charts import METRIC_LABELS, h_esc, svg_high_low_radar


def _main_metric_text(record, main_metric, metric_label) -> str:
    metric = record.get("main_metric") or main_metric
    label = metric_label or (METRIC_LABELS.get(metric, metric) if metric else "—")
    metrics = record.get("metrics") if isinstance(record.get("metrics"), dict) else {}
    raw_value = record.get("value") if "value" in record else metrics.get(metric)
    metric_name = str(metric) if metric else "—"
    return f"{label}: {fmt_metric(raw_value)} ({metric_name})"


def _relative_to_main_median(record, main_metric) -> str:
    value = record.get("relative_to_main_median")
    if value is None:
        relative_performance = record.get("relative_performance")
        if isinstance(relative_performance, dict) and main_metric:
            value = relative_performance.get(main_metric)
    return fmt_float(value, 4)


def _render_perf_group(
    group,
    main_metric: str | None = None,
    metric_label: str | None = None,
    default_platform=None,
    default_collection_source=None,
) -> tuple[str, str]:
    if not isinstance(group, list) or not group:
        return EMPTY_MD, EMPTY_HTML

    headers = [
        "排名",
        "post_id",
        "内容",
        "URL 类型 / 证据",
        "发布时间",
        "主指标名称与值",
        "relative_to_main_median",
        "完整 metrics",
        "collected_at",
    ]
    rows_md, rows_html = [], []
    for p in group:
        if not isinstance(p, dict):
            continue
        pid = p.get("post_id") or "—"
        display = p.get("title") or pid
        pub = p.get("published_at") or "—"
        md_reference, html_reference = _performance_reference(
            p, default_platform, default_collection_source
        )
        # Build the common cells once; only the evidence reference depends on
        # the output format. Keep the original string/table and link types.
        identity = [fmt_int(p.get("rank")), pid, display]
        audit = [
            pub,
            _main_metric_text(p, main_metric, metric_label),
            _relative_to_main_median(p, p.get("main_metric") or main_metric),
            _metrics_contract_text(p.get("metrics")),
            p.get("collected_at") or "—",
        ]
        rows_md.append([*identity, md_reference, *audit])
        rows_html.append([*identity, html_reference, *audit])
    if not rows_md:
        return EMPTY_MD, EMPTY_HTML
    return md_table(headers, rows_md), html_table(headers, rows_html)



def _performance_metric_context(analysis) -> tuple[str | None, str | None, str | None]:
    meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
    performance_meta = (
        analysis.get("performance_meta", {}) if isinstance(analysis, dict) else {}
    )
    main_metric = meta.get("main_sort_metric")
    metric_label = None
    if meta.get("collection_source") == "douyin_search_index" and main_metric == "likes":
        metric_label = "索引可见点赞"
    metric_note = performance_meta.get("metric_note")
    if not isinstance(metric_note, str) or not metric_note.strip():
        metric_note = None
    return main_metric, metric_label, metric_note


def _performance_provenance_context(analysis) -> tuple[object, object]:
    meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
    return meta.get("platform"), meta.get("collection_source")


def _append_performance_note(md: str, html: str, note: str | None) -> tuple[str, str]:
    if note is None:
        return md, html
    return (
        md + f"\n\n> 指标口径：{md_escape_text(note)}",
        html + f'<p class="note">指标口径：{h_esc(note)}</p>',
    )


def _performance_axes_block(analysis) -> tuple[str, str]:
    axes = analysis.get("performance_axes") if isinstance(analysis, dict) else None
    if not isinstance(axes, dict):
        return "", ""
    reach = axes.get("reach") or {}
    efficiency = axes.get("engagement_efficiency") or {}
    floor = efficiency.get("denominator_floor")
    floor_label = "—" if floor is None else fmt_float(floor, 2)
    md = (
        "**双轴表现口径**\n\n"
        f"- 触达轴：views；状态 {md_escape_text(reach.get('status') or 'unknown')}；"
        f"实测 {reach.get('measured_count', 0)} 条。\n"
        f"- 互动效率轴：view_based_engagement_rate；状态 "
        f"{md_escape_text(efficiency.get('status') or 'unknown')}；"
        f"仅纳入 views ≥ {floor_label} 的记录，排除小分母 "
        f"{efficiency.get('excluded_small_denominator_count', 0)} 条。"
    )
    html = (
        '<p class="note">双轴表现口径</p><ul class="tight">'
        f"<li>触达轴：views；状态 {h_esc(reach.get('status') or 'unknown')}；"
        f"实测 {reach.get('measured_count', 0)} 条。</li>"
        f"<li>互动效率轴：view_based_engagement_rate；状态 "
        f"{h_esc(efficiency.get('status') or 'unknown')}；仅纳入 views ≥ "
        f"{h_esc(floor_label)} 的记录，排除小分母 "
        f"{efficiency.get('excluded_small_denominator_count', 0)} 条。</li></ul>"
    )
    return md, html


def _build_performance_section(
    analysis, *, group_key: str, pattern_group: str, selection_desc: str, group_label: str, take_tail: bool = False
) -> tuple[str, str, str | None]:
    main_metric, metric_label, metric_note = _performance_metric_context(analysis)
    platform, collection_source = _performance_provenance_context(analysis)
    items = analysis.get(group_key)
    display_items = (
        (items[-REPORT_REPRESENTATIVE_LIMIT:] if take_tail else items[:REPORT_REPRESENTATIVE_LIMIT])
        if isinstance(items, list)
        else items
    )
    md, html = _render_perf_group(display_items, main_metric, metric_label, platform, collection_source)
    if isinstance(items, list) and items:
        audit = f"正文展示{selection_desc} {len(display_items)} 条；完整{group_label}共 {len(items)} 条，完整证据保存在 analysis.json。"
        md, html = _append_report_block(md, html, f"> {audit}", f'<p class="note">{audit}</p>')
    p_md, p_html = _business_patterns_block(analysis, pattern_group)
    md, html = _append_report_block(md, html, p_md, p_html)
    return md, html, metric_note


def build_high_performance(analysis) -> tuple[str, str]:
    md, html, metric_note = _build_performance_section(
        analysis, group_key="high_performance", pattern_group="high", selection_desc="最具代表性的", group_label="高表现组"
    )
    axes_md, axes_html = _performance_axes_block(analysis)
    md, html = _append_report_block(md, html, axes_md, axes_html)
    radar = svg_high_low_radar(analysis.get("high_performance"), analysis.get("low_performance"), METRIC_FIELDS)
    if radar:
        md += "\n\n**高低表现指标对比（雷达图）**\n\n> 说明：以各组在各指标上的均值按列最大值归一化，仅作形态对比，不构成因果结论。"
        html += '<p class="note">高低表现指标对比（雷达图）</p>' + radar
    return _append_performance_note(md, html, metric_note)


def build_low_performance(analysis) -> tuple[str, str]:
    md, html, metric_note = _build_performance_section(
        analysis, group_key="low_performance", pattern_group="low", selection_desc="差异最明显的", group_label="低表现组", take_tail=True
    )
    return _append_performance_note(md, html, metric_note)
