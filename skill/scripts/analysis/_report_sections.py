"""Markdown and HTML section builders for overview, cadence, metrics dashboard, decision summary, and performance."""
from __future__ import annotations

from collections import Counter
import math

from analysis._report_html import (
    AUTHORIZED_DOUYIN_SOURCE,
    EMPTY_HTML,
    EMPTY_MD,
    INDEX_COLLECTION_SOURCES,
    METRIC_FIELDS,
    MdRaw,
    REPORT_REPRESENTATIVE_LIMIT,
    Raw,
    WEEKDAY_NAMES,
    _append_report_block,
    _business_patterns_block,
    _business_positioning_block,
    _cadence_inference_allowed,
    _classification_is_completed,
    _lifecycle_value,
    _metrics_contract_text,
    _performance_reference,
    _safe_get,
    fmt_float,
    fmt_int,
    fmt_metric,
    html_table,
    link_html,
    link_md,
    md_escape_text,
    md_table,
)
from analysis._report_patterns import _status_count_rows
from analysis.report_charts import (
    METRIC_LABELS,
    fmt_pct,
    h_esc,
    svg_coverage_badges,
    svg_high_low_radar,
    svg_post_hour_distribution,
    svg_timeline_scatter,
)


def _classification_lifecycle_rows(analysis) -> list[list[str]]:
    status = _lifecycle_value(analysis, "classification_status")
    status_labels = {
        "pending-model": "pending-model（待分类）",
        "partial-model": "partial-model（部分分类）",
        "completed": "completed（已完成）",
    }
    coverage = _lifecycle_value(analysis, "classification_coverage")
    if not isinstance(coverage, dict):
        coverage = {}
    rate = coverage.get("rate")
    rate_label = "—" if rate is None else fmt_float(rate, 4)
    return [
        ["分类状态 (classification_status)", status_labels.get(status, status or "—")],
        ["分类版本 (classification_version)", _lifecycle_value(analysis, "classification_version") or "—"],
        ["分类总数 (total_count)", fmt_int(coverage.get("total_count"))],
        ["已分类数 (classified_count)", fmt_int(coverage.get("classified_count"))],
        ["待分类数 (pending_count)", fmt_int(coverage.get("pending_count"))],
        ["分类覆盖率 (rate)", rate_label],
    ]


_INSIGHT_STATUS_LABELS = {
    "pending-model": "pending-model（待生成）",
    "partial-model": "partial-model（部分可核验）",
    "completed": "completed（已完成）",
}

_BUSINESS_INSIGHT_STATUS_LABELS = {
    **_INSIGHT_STATUS_LABELS,
    "not-requested": "not-requested（未请求）",
}


def _insight_lifecycle_rows(analysis, prefix, label, status_labels) -> list[list[str]]:
    required = _lifecycle_value(analysis, f"{prefix}_required")
    required_label = "是" if required is True else ("否" if required is False else "—")
    status = _lifecycle_value(analysis, f"{prefix}_status")
    version = _lifecycle_value(analysis, f"{prefix}_version")
    return [
        [f"{label}是否必需 ({prefix}_required)", required_label],
        [f"{label}状态 ({prefix}_status)", status_labels.get(status, status or "—")],
        [f"{label}版本 ({prefix}_version)", version or "—"],
    ]


def _business_insight_lifecycle_rows(analysis) -> list[list[str]]:
    rows = _insight_lifecycle_rows(
        analysis, "business_insight", "业务洞察",
        _BUSINESS_INSIGHT_STATUS_LABELS,
    )
    provenance = _safe_get(analysis, "business_insights", "provenance")
    if isinstance(provenance, dict):
        rows.extend(
            [
                [
                    "采集提交绑定 (collection_commit_sha256)",
                    provenance.get("collection_commit_sha256") or "—",
                ],
                [
                    "分类结果绑定 (classification_results_sha256)",
                    provenance.get("classification_results_sha256") or "—",
                ],
            ]
        )
    return rows


def _comment_insight_lifecycle_rows(analysis) -> list[list[str]]:
    return _insight_lifecycle_rows(
        analysis, "comment_insight", "评论语义", _INSIGHT_STATUS_LABELS,
    )



def build_task_info(analysis, profile, posts_csv) -> tuple[str, str]:
    meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
    account_name = meta.get("account_name") or (profile or {}).get("account_name") or "未知账号"
    platform = meta.get("platform") or (profile or {}).get("platform") or "—"
    profile_url = meta.get("profile_url") or (profile or {}).get("profile_url") or "—"
    profile_label = (
        "资料来源（OpenAPI userinfo）"
        if meta.get("collection_source") == AUTHORIZED_DOUYIN_SOURCE
        else "账号主页"
    )
    title = f"{account_name}（{platform}）公开账号分析报告"

    rows = [
        ["报告标题", title],
        ["任务 ID", meta.get("task_id") or "—"],
        ["平台", platform],
        ["账号名称", account_name],
        [profile_label, link_md(profile_url, profile_url) if profile_url != "—" else "—"],
        ["请求采集数量", fmt_int(meta.get("requested_limit"))],
        ["采集时间范围", f"{meta.get('date_from') or '—'} ~ {meta.get('date_to') or '—'}"],
        ["分析目的", meta.get("analysis_goal") or "—"],
        [
            "部分状态原因",
            ", ".join(meta.get("partial_reasons") or []) or "—",
        ],
        ["任务状态", meta.get("task_status") or "—"],
        ["停止原因", meta.get("stop_reason") or "—"],
        ["安全诊断码", meta.get("diagnostic_code") or "—"],
        [
            "平台响应码",
            (
                str(meta["platform_response_code"])
                if meta.get("platform_response_code") is not None
                else "—"
            ),
        ],
        ["采集来源", meta.get("collection_source") or "—"],
        ["索引快照时间", meta.get("snapshot_crawled_at") or "—"],
        ["索引年龄标注", meta.get("snapshot_age_label") or "—"],
        ["证据是否穷尽", (
            "否" if meta.get("evidence_is_exhaustive") is False
            else ("是" if meta.get("evidence_is_exhaustive") is True else "—")
        )],
        ["主排序指标", meta.get("main_sort_metric") or "—"],
    ]
    coverage = meta.get("collection_coverage")
    if platform == "bilibili":
        coverage = coverage if isinstance(coverage, dict) else {}
        unrecorded = "未记录（旧产物/未知）"
        rows.extend([
            ["B站常规列表来源", coverage.get("regular_source") or unrecorded],
            [
                "B站常规列表观测数",
                (
                    fmt_int(coverage.get("regular_observed_count"))
                    if "regular_observed_count" in coverage
                    else unrecorded
                ),
            ],
            ["B站动态入口状态", coverage.get("dynamic_status") or unrecorded],
            [
                "B站动态入口观测数",
                (
                    fmt_int(coverage.get("dynamic_observed_count"))
                    if "dynamic_observed_count" in coverage
                    else unrecorded
                ),
            ],
        ])
    if isinstance(meta.get("profile_overlay"), dict):
        rows.extend(
            [
                ["账号资料口径", "当前直连公开资料（已核验同账号密封提交）"],
                ["作品资料口径", "较旧索引作品证据（非实时、非穷尽）"],
            ]
        )
    rows.extend(_classification_lifecycle_rows(analysis))
    rows.extend(_business_insight_lifecycle_rows(analysis))
    rows.extend(_comment_insight_lifecycle_rows(analysis))
    md = md_table(["字段", "值"], rows)

    # 账号主页或授权资料来源行需要渲染为链接
    html_rows = []
    for k, v in rows:
        if k == profile_label and profile_url != "—":
            html_rows.append([Raw(h_esc(k)), link_html(profile_url, profile_url)])
        else:
            html_rows.append([Raw(h_esc(k)), Raw(h_esc(v))])
    html = html_table(["字段", "值"], html_rows)
    return md, html


def build_quality_summary(analysis) -> tuple[str, str]:
    sb = _safe_get(analysis, "sample_boundary", default={}) or {}
    if not sb:
        return EMPTY_MD, EMPTY_HTML

    tr = sb.get("time_range", {}) or {}
    time_range = f"{tr.get('content_earliest') or '—'} ~ {tr.get('content_latest') or '—'}"

    rows = [
        ["请求数量 (requested)", fmt_int(sb.get("requested"))],
        ["实际采集数量 (collected)", fmt_int(sb.get("collected"))],
        ["有效数量 (valid)", fmt_int(sb.get("valid"))],
        ["缺失内容 (missing)", fmt_int(sb.get("missing"))],
        ["受限内容 (restricted)", fmt_int(sb.get("restricted"))],
        ["被排除标记内容 (excluded_flagged)", fmt_int(sb.get("excluded_flagged"))],
        ["有效内容时间范围", time_range],
    ]
    rows.extend(_status_count_rows(sb))
    md = md_table(["样本边界指标", "数值"], rows)

    # 字段覆盖率子表
    fc = sb.get("field_coverage", {}) or {}
    if fc:
        fc_rows = [[METRIC_LABELS.get(k, k), fmt_pct(v)] for k, v in fc.items()]
        md += "\n\n**指标字段覆盖率**\n\n" + md_table(["指标", "覆盖率"], fc_rows)
        fc_html = [[Raw(h_esc(METRIC_LABELS.get(k, k))), Raw(h_esc(fmt_pct(v)))]
                   for k, v in fc.items()]
        cov_html = '<p class="note">指标字段覆盖率</p>' + html_table(["指标", "覆盖率"], fc_html)
        # 字段覆盖率徽章（阈值着色，零依赖）
        cov_html += svg_coverage_badges(fc)
    else:
        cov_html = ""

    html = html_table(["样本边界指标", "数值"],
                      [[Raw(h_esc(k)), Raw(h_esc(v))] for k, v in rows]) + cov_html
    return md, html


def build_account_card(profile, analysis=None) -> tuple[str, str]:
    if not profile:
        positioning_md, positioning_html = _business_positioning_block(analysis)
        return _append_report_block(
            EMPTY_MD, EMPTY_HTML, positioning_md, positioning_html
        )
    verified = profile.get("verified")
    if verified is True:
        verified_label = "是"
    elif verified is False:
        verified_label = "否"
    elif verified is None or verified == "":
        verified_label = "—"
    else:
        verified_label = str(verified)
    platform = profile.get("platform") or "—"
    platform_key = str(platform).casefold()
    platform_metrics = profile.get("platform_metrics")
    if not isinstance(platform_metrics, dict):
        platform_metrics = {}
    profile_label = (
        "资料来源（OpenAPI userinfo）"
        if platform_metrics.get("authorization_source")
        == AUTHORIZED_DOUYIN_SOURCE
        else "主页"
    )
    rows = [
        ["平台", platform],
        ["账号 ID", profile.get("account_id") or "—"],
        ["账号名称", profile.get("account_name") or "—"],
        ["认证信息", verified_label],
        ["粉丝数", fmt_int(profile.get("followers"))],
        ["作品数", fmt_int(profile.get("post_count"))],
    ]
    if platform_key == "bilibili":
        rows.append(["账号等级", fmt_int(profile.get("level"))])
    elif platform_key == "douyin":
        douyin_id = (
            platform_metrics.get("douyin_id")
            or platform_metrics.get("unique_id")
            or profile.get("unique_id")
        )
        rows.extend(
            [
                ["抖音号", douyin_id or "—"],
                ["获赞总量", fmt_int(platform_metrics.get("total_likes"))],
            ]
        )
    elif platform_key == "weibo":
        rows.append(["关注数", fmt_int(platform_metrics.get("following"))])
    rows.extend(
        [
            ["简介", profile.get("bio") or "—"],
            [
                profile_label,
                link_md(profile.get("profile_url") or "", profile.get("profile_url") or "—")
                if profile.get("profile_url")
                else "—",
            ],
        ]
    )
    md = md_table(["字段", "值"], rows)

    html_rows = []
    for k, v in rows:
        if k == profile_label and profile.get("profile_url"):
            html_rows.append([Raw(h_esc(k)), link_html(profile["profile_url"], profile["profile_url"])])
        else:
            html_rows.append([Raw(h_esc(k)), Raw(h_esc(v))])
    html = html_table(["字段", "值"], html_rows)
    positioning_md, positioning_html = _business_positioning_block(analysis)
    return _append_report_block(md, html, positioning_md, positioning_html)


def build_content_structure(analysis, posts_csv) -> tuple[str, str]:
    if not posts_csv and not analysis:
        return EMPTY_MD, EMPTY_HTML

    # 内容形态分布（来自 CSV）
    ct_counter = Counter(r.get("content_type") or "unknown" for r in posts_csv)
    ct_rows = [[k, fmt_int(v)] for k, v in ct_counter.most_common()]

    # 标记内容计数（置顶 / 转载 / 投放）
    def _b(v):
        return str(v).strip().lower() in ("true", "1", "yes")
    flag_rows = [
        ["置顶 (is_pinned)", fmt_int(sum(1 for r in posts_csv if _b(r.get("is_pinned"))))],
        ["转载 (is_repost)", fmt_int(sum(1 for r in posts_csv if _b(r.get("is_repost"))))],
        ["投放 (is_promoted)", fmt_int(sum(1 for r in posts_csv if _b(r.get("is_promoted"))))],
    ]

    carrier_note = "平台内容载体（采集字段 content_type；不同于模型分类的内容形式（format））"
    md = f"**{carrier_note}**\n\n" + md_table(["平台内容载体", "数量"], ct_rows) + \
         "\n\n**特殊标记内容**\n\n" + md_table(["标记类型", "数量"], flag_rows)

    html = f'<p class="note">{h_esc(carrier_note)}</p>' + \
        html_table(["平台内容载体", "数量"], [[Raw(h_esc(k)), Raw(h_esc(v))] for k, v in ct_rows]) + \
        '<p class="note">特殊标记内容</p>' + \
        html_table(["标记类型", "数量"], [[Raw(h_esc(k)), Raw(h_esc(v))] for k, v in flag_rows])
    return md, html



def build_publish_cadence(analysis) -> tuple[str, str]:
    cad = _safe_get(analysis, "publish_cadence", default={}) or {}
    if not cad:
        return EMPTY_MD, EMPTY_HTML

    inference_allowed = _cadence_inference_allowed(analysis, cad)
    unit = cad.get("interval_unit", "hours")
    rows = [
        ["总发布数量" if inference_allowed else "可见样本数量", fmt_int(cad.get("total_posts"))],
        ["活跃发布日数" if inference_allowed else "样本活跃发布日数", fmt_int(cad.get("coverage_days"))],
        ["覆盖周数" if inference_allowed else "样本覆盖周数", fmt_int(cad.get("coverage_weeks"))],
        ["周均发布量" if inference_allowed else "样本窗口折算周均", fmt_float(cad.get("weekly_avg"))],
        ["发布间隔中位数" if inference_allowed else "样本发布间隔中位数", f"{fmt_float(cad.get('median_interval_hours'))} {unit}"],
        ["最长断更时间" if inference_allowed else "样本最长间隔", f"{fmt_float(cad.get('longest_gap_hours'))} {unit}"],
    ]
    md = md_table(["节奏指标", "数值"], rows)

    ww = cad.get("weekday_weekend", {}) or {}
    if ww:
        md += "\n\n**工作日 / 周末分布**\n\n" + md_table(
            ["类别", "数量", "占比"],
            [["工作日", fmt_int(ww.get("weekday_count")), fmt_pct(ww.get("weekday_pct"))],
             ["周末", fmt_int(ww.get("weekend_count")), fmt_pct(ww.get("weekend_pct"))]],
        )

    html = html_table(["节奏指标", "数值"],
                      [[Raw(h_esc(k)), Raw(h_esc(v))] for k, v in rows])
    if not inference_allowed:
        sample_note = cad.get("scope_note")
        if not isinstance(sample_note, str) or not sample_note.strip():
            meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
            sample_note = (
                "索引证据并非穷尽作品列表；以下仅描述可见样本的日期分布，"
                "不用于推断账号发布频率、发布间隔或排播规律。"
                if meta.get("collection_source") in INDEX_COLLECTION_SOURCES
                else (
                    "当前证据不是已验证的穷尽作品列表；以下仅描述可见样本窗口，"
                    "不用于推断账号整体发布频率、发布间隔或排播规律。"
                )
            )
        md += f"\n\n> {sample_note}"
        html += f'<p class="note">{h_esc(sample_note)}</p>'
    cadence_note = cad.get("note")
    if cadence_note:
        md += f"\n\n> {md_escape_text(cadence_note)}"
        html += f'<p class="note">{h_esc(cadence_note)}</p>'
    intensity = cad.get("seasonal_intensity")
    if inference_allowed and intensity is not None:
        seasonality = f"季节性强度（月发布量变异系数）：{fmt_float(intensity, 4)}。"
        if 0 < len(cad.get("monthly_distribution") or {}) < 3:
            seasonality += "样本覆盖不足 3 个月，季节性结论置信度有限。"
        md += f"\n\n> {seasonality}"
        html += f'<p class="note">{h_esc(seasonality)}</p>'
    if ww:
        html += '<p class="note">工作日 / 周末分布</p>' + html_table(
            ["类别", "数量", "占比"],
            [[Raw("工作日"), Raw(h_esc(fmt_int(ww.get("weekday_count")))), Raw(h_esc(fmt_pct(ww.get("weekday_pct"))))],
             [Raw("周末"), Raw(h_esc(fmt_int(ww.get("weekend_count")))), Raw(h_esc(fmt_pct(ww.get("weekend_pct"))))],],
        )

    # 星期分布（横向条）
    wd = cad.get("weekday_distribution", {}) or {}
    if wd:
        maxv = max((int(v) for v in wd.values()), default=1) or 1
        bars = []
        for i in range(7):
            cnt = int(wd.get(str(i), 0))
            pct = (cnt / maxv * 100) if maxv else 0
            bars.append(f'<div style="display:flex;align-items:center;gap:8px;margin:3px 0;">'
                        f'<span style="width:32px;color:var(--text-soft);">{WEEKDAY_NAMES[i]}</span>'
                        f'<span style="flex:1;background:var(--accent-soft);border-radius:4px;height:14px;position:relative;">'
                        f'<span style="position:absolute;left:0;top:0;height:14px;width:{pct:.1f}%;'
                        f'background:var(--accent);border-radius:4px;"></span></span>'
                        f'<span style="width:28px;text-align:right;">{cnt}</span></div>')
        html += '<p class="note">星期分布</p>' + "".join(bars)

    # 发布时段分布（24 小时柱状图，内联 SVG，零依赖）
    hr = cad.get("hour_distribution", {}) or {}
    if hr:
        hour_svg = svg_post_hour_distribution(hr)
        if hour_svg:
            html += '<p class="note">发布时段分布（24 小时）</p>' + hour_svg
        total_hr = sum(int(v) for v in hr.values())
        if total_hr:
            ranked = sorted(((int(k), int(v)) for k, v in hr.items()), key=lambda x: -x[1])
            top = ranked[:3]
            # 白天(6-22) / 深夜(22-6) 占比，作为可解释提示
            daytime = sum(int(v) for k, v in hr.items() if 6 <= int(k) < 22)
            nighttime = total_hr - daytime
            md += "\n\n**发布时段分布（24 小时）**\n\n" + \
                  "峰值时段：" + "、".join(f"{h:02d}:00（{c} 条）" for h, c in top) + "\n\n" + \
                  f"- 白天(06:00–22:00)占比：{fmt_pct(daytime / total_hr)}，" + \
                  f"深夜(22:00–06:00)占比：{fmt_pct(nighttime / total_hr)}"

    # 时间轴散点图（内联 SVG，零依赖）
    scatter = svg_timeline_scatter(analysis.get("posts") or [])
    if scatter:
        html += '<p class="note">发布时间-播放量散点图</p>' + scatter
    return md, html


def build_metrics_dashboard(analysis) -> tuple[str, str]:
    ms = _safe_get(analysis, "metric_summary", default={}) or {}
    eng = _safe_get(analysis, "engagement", default={}) or {}
    if not ms and not eng:
        return EMPTY_MD, EMPTY_HTML

    headers = ["指标", "count", "median", "p25", "p75", "min", "max", "缺失率"]
    rows = []
    for f in METRIC_FIELDS:
        d = ms.get(f)
        if not isinstance(d, dict):
            continue
        rows.append([
            METRIC_LABELS.get(f, f),
            fmt_int(d.get("count")),
            fmt_metric(d.get("median")),
            fmt_metric(d.get("p25")),
            fmt_metric(d.get("p75")),
            fmt_metric(d.get("minimum")),
            fmt_metric(d.get("maximum")),
            fmt_pct(d.get("missing_rate")),
        ])
    md = md_table(headers, rows) if rows else EMPTY_MD
    html = html_table(headers, [[Raw(h_esc(c)) if i == 0 else Raw(h_esc(c))
                                 for i, c in enumerate(r)] for r in rows]) if rows else EMPTY_HTML

    # 互动率（分母透明，四分法分列呈现）
    er_defs = [
        ("view_based_engagement_rate", "基于播放的互动率 (view_based)"),
        ("follower_based_engagement_ratio", "基于粉丝的互动比 (follower_based)"),
        ("deep_approval_rate", "深度认可率 (coins+favorites)/views"),
        ("community_discussion_rate", "社群讨论率 (comments+danmaku)/views"),
    ]
    er_rows, er_html = [], []
    for key, label in er_defs:
        d = eng.get(key, {}) or {}
        if not isinstance(d, dict) or not d.get("count"):
            continue
        er_rows.append([label, fmt_int(d.get("count")), fmt_pct(d.get("median")),
                        fmt_pct(d.get("p25")), fmt_pct(d.get("p75")),
                        fmt_pct(d.get("minimum")), fmt_pct(d.get("maximum")),
                        fmt_pct(d.get("missing_rate"))])
        er_html.append([Raw(h_esc(label)), Raw(h_esc(fmt_int(d.get("count")))),
                        Raw(h_esc(fmt_pct(d.get("median")))), Raw(h_esc(fmt_pct(d.get("p25")))),
                        Raw(h_esc(fmt_pct(d.get("p75")))), Raw(h_esc(fmt_pct(d.get("minimum")))),
                        Raw(h_esc(fmt_pct(d.get("maximum")))), Raw(h_esc(fmt_pct(d.get("missing_rate"))))])
    if er_rows:
        md += "\n\n**互动率（分母透明，四分法分列呈现）**\n\n" + md_table(
            ["互动指标", "count", "median", "p25", "p75", "min", "max", "缺失率"], er_rows)
        note = eng.get("denominator_note")
        if note:
            md += f"\n\n> 说明：{note}"

        html += '<p class="note">互动率（分母透明，四分法分列呈现）</p>' + html_table(
            ["互动指标", "count", "median", "p25", "p75", "min", "max", "缺失率"], er_html)
        if note:
            html += f'<p class="note">{h_esc(note)}</p>'
    return md, html



def build_decision_summary(analysis) -> tuple[str, str]:
    """Render a compact evidence-backed reading of computed analysis results."""
    if not isinstance(analysis, dict):
        return EMPTY_MD, EMPTY_HTML

    meta = analysis.get("meta") if isinstance(analysis.get("meta"), dict) else {}
    sample = (
        analysis.get("sample_boundary")
        if isinstance(analysis.get("sample_boundary"), dict)
        else {}
    )
    rows_md: list[list[object]] = []
    rows_html: list[list[object]] = []

    def append_row(question: str, finding: str, evidence_md, evidence_html) -> None:
        rows_md.append([question, finding, evidence_md])
        rows_html.append([question, finding, evidence_html])

    valid = sample.get("valid")
    time_range = sample.get("time_range")
    time_range = time_range if isinstance(time_range, dict) else {}
    earliest = time_range.get("content_earliest")
    latest = time_range.get("content_latest")
    if valid is not None:
        scope = "已验证穷尽范围" if meta.get("evidence_is_exhaustive") is True else "当前可见样本"
        finding = f"{fmt_int(valid)} 条有效作品；{scope}。"
        evidence = (
            f"时间范围 {earliest or '—'} 至 {latest or '—'}；"
            "sample_boundary"
        )
        append_row("证据范围", finding, evidence, evidence)

    metric_summary = (
        analysis.get("metric_summary")
        if isinstance(analysis.get("metric_summary"), dict)
        else {}
    )
    sort_metric = meta.get("main_sort_metric")
    main_metric = sort_metric
    if not isinstance(metric_summary.get(main_metric), dict):
        main_metric = "views" if isinstance(metric_summary.get("views"), dict) else None
    if main_metric is None:
        main_metric = next(
            (key for key, value in metric_summary.items() if isinstance(value, dict)),
            None,
        )
    metric_stats = metric_summary.get(main_metric) if main_metric else None
    if isinstance(metric_stats, dict) and metric_stats.get("median") is not None:
        label = "播放" if main_metric == "views" else METRIC_LABELS.get(
            main_metric, str(main_metric)
        )
        finding = (
            f"{label}中位数 {fmt_metric(metric_stats.get('median'))}；"
            f"中间 50% 为 {fmt_metric(metric_stats.get('p25'))}–"
            f"{fmt_metric(metric_stats.get('p75'))}；"
            f"峰值 {fmt_metric(metric_stats.get('maximum'))}。"
        )
        try:
            median_value = float(metric_stats.get("median"))
            maximum_value = float(metric_stats.get("maximum"))
        except (TypeError, ValueError):
            median_value = maximum_value = 0.0
        if median_value > 0 and math.isfinite(maximum_value):
            finding += (
                "峰值约为中位数 "
                f"{fmt_float(maximum_value / median_value, 1)} 倍。"
            )
        evidence_md: object = f"analysis.json · metric_summary.{main_metric}"
        evidence_html: object = evidence_md
        # The primary performance list may rank engagement while this row
        # displays reach. Select evidence on the same metric as the peak.
        high = analysis.get("high_performance") if main_metric == sort_metric else None
        if main_metric == "views" and main_metric != sort_metric:
            axes = analysis.get("performance_axes")
            reach = axes.get("reach") if isinstance(axes, dict) else None
            if isinstance(reach, dict) and reach.get("main_metric") == "views":
                high = reach.get("high")
        top = high[0] if isinstance(high, list) and high else None
        if (
            isinstance(top, dict)
            and top.get("main_metric", main_metric) == main_metric
            and top.get("value") is not None
            and top.get("value") == metric_stats.get("maximum")
        ):
            reference_md, reference_html = _performance_reference(
                top,
                meta.get("platform"),
                meta.get("collection_source"),
            )
            title = top.get("title") or top.get("post_id") or "代表作品"
            evidence_md = MdRaw(
                f"{md_escape_text(title)}；{reference_md.s}"
            )
            evidence_html = Raw(
                f"{h_esc(title)}；{reference_html.s}"
            )
        append_row("触达基线", finding, evidence_md, evidence_html)

    engagement = (
        analysis.get("engagement")
        if isinstance(analysis.get("engagement"), dict)
        else {}
    )
    view_engagement = engagement.get("view_based_engagement_rate")
    if isinstance(view_engagement, dict) and view_engagement.get("median") is not None:
        engagement_parts = [
            "播放互动率中位数 "
            f"{fmt_pct(view_engagement.get('median'))}"
        ]
        deep_approval = engagement.get("deep_approval_rate")
        if isinstance(deep_approval, dict) and deep_approval.get("median") is not None:
            engagement_parts.append(
                f"深度认可率 {fmt_pct(deep_approval.get('median'))}"
            )
        discussion = engagement.get("community_discussion_rate")
        if isinstance(discussion, dict) and discussion.get("median") is not None:
            engagement_parts.append(
                f"社群讨论率 {fmt_pct(discussion.get('median'))}"
            )
        finding = "；".join(engagement_parts) + "；均以播放为分母，只用于账号内部比较。"
        evidence = "analysis.json · engagement.view_based_engagement_rate"
        append_row("互动基线", finding, evidence, evidence)

    posts = analysis.get("posts") if isinstance(analysis.get("posts"), list) else []
    if _classification_is_completed(analysis) and posts:
        for key, label in (("topic", "主题"), ("format", "内容形式")):
            values = [
                str(post.get(key))
                for post in posts
                if isinstance(post, dict)
                and post.get(key) not in (None, "", "unknown", "other")
            ]
            if not values:
                continue
            top_value, top_count = Counter(values).most_common(1)[0]
            finding = (
                f"{label}「{top_value}」占 {fmt_pct(top_count / len(values))}"
                f"（{top_count}/{len(values)}）。"
            )
            evidence = f"analysis.json · posts[].{key}（已完成分类）"
            append_row("内容结构", finding, evidence, evidence)

    cadence = (
        analysis.get("publish_cadence")
        if isinstance(analysis.get("publish_cadence"), dict)
        else {}
    )
    interval_hours = cadence.get("median_interval_hours")
    if _cadence_inference_allowed(analysis, cadence) and interval_hours is not None:
        try:
            interval_days = float(interval_hours) / 24
        except (TypeError, ValueError):
            interval_days = None
        if interval_days is not None:
            finding = f"发布间隔中位数 {fmt_float(interval_days, 1)} 天。"
            evidence = "analysis.json · publish_cadence.median_interval_hours"
            append_row("发布节奏", finding, evidence, evidence)

    if not rows_md:
        return EMPTY_MD, EMPTY_HTML
    note = (
        "这里先回答最重要的问题；详细分布、完整表现组、语义证据与限制"
        "在后续章节和 analysis.json 中展开。"
    )
    markdown = (
        "**决策摘要**\n\n"
        + md_table(["问题", "当前判断", "依据"], rows_md)
        + f"\n\n> {note}"
    )
    html = (
        '<p class="note">决策摘要</p>'
        + html_table(["问题", "当前判断", "依据"], rows_html)
        + f'<p class="note">{h_esc(note)}</p>'
    )
    return markdown, html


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
        main_metric_text = _main_metric_text(p, main_metric, metric_label)
        relative = _relative_to_main_median(p, p.get("main_metric") or main_metric)
        metrics_text = _metrics_contract_text(p.get("metrics"))
        collected_at = p.get("collected_at") or "—"
        rows_md.append(
            [
                fmt_int(p.get("rank")),
                pid,
                display,
                md_reference,
                pub,
                main_metric_text,
                relative,
                metrics_text,
                collected_at,
            ]
        )
        rows_html.append(
            [
                fmt_int(p.get("rank")),
                pid,
                display,
                html_reference,
                pub,
                main_metric_text,
                relative,
                metrics_text,
                collected_at,
            ]
        )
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
