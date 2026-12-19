"""Content patterns, taxonomy matrix, feature comparisons, comment evidence, strategy, limits, and sources."""
from __future__ import annotations

from collections import Counter

from analysis._report_html import (
    AUTHORIZED_DOUYIN_SOURCE,
    COLLECTION_STATUSES,
    EMPTY_HTML,
    EMPTY_MD,
    INDEX_COLLECTION_SOURCES,
    KNOWN_POST_URLS,
    MdRaw,
    REFERENCED_POST_URLS,
    Raw,
    WEEKDAY_NAMES,
    _RENDER_STATE,
    _analysis_html_rows,
    _append_report_block,
    _business_modes_block,
    _business_strategy_block,
    _cadence_inference_allowed,
    _canonical_report_item_url,
    _classification_is_completed,
    _contract_limitations,
    _dual_limitations_block,
    _dual_plain_table,
    _safe_get,
    fmt_float,
    fmt_int,
    fmt_metric,
    html_table,
    link_html,
    link_md,
    md_escape_text,
    md_table,
    ref_post,
    warn,
)
from analysis.report_charts import fmt_pct, h_esc
from collectors.url_policy import canonical_profile_url
from task_contract import AUTHORIZED_DISCLAIMER, PUBLIC_PAGE_DISCLAIMER


def _status_count_rows(sample_boundary) -> list[list[str]]:
    counts = sample_boundary.get("status_counts", {})
    if not isinstance(counts, dict):
        counts = {}
    return [
        [f"采集状态 {status}", fmt_int(counts.get(status, 0))]
        for status in COLLECTION_STATUSES
    ]


def _dist_table(posts, key, label) -> tuple[str, str]:
    counter = Counter()
    for p in posts:
        v = p.get(key)
        if v in (None, ""):
            counter["待分类"] += 1
        elif v == "unknown":
            counter["unknown（模型无法判断）"] += 1
        else:
            counter[str(v)] += 1
    if not counter:
        return "", ""
    rows = [[k, fmt_int(v)] for k, v in counter.most_common(10)]
    md = f"**{label} 分布**\n\n" + md_table([label, "数量"], rows)
    html = f'<p class="note">{h_esc(label)} 分布</p>' + html_table(
        [label, "数量"], [[Raw(h_esc(k)), Raw(h_esc(v))] for k, v in rows])
    return md, html



def _classification_breakdown_block(analysis: dict) -> tuple[str, str]:
    contract = analysis.get("classification_breakdown")
    if not isinstance(contract, dict):
        return "", ""
    status = contract.get("status")
    if status != "completed":
        return _contract_limitations(contract)

    matrix = contract.get("topic_format_matrix")
    performance = contract.get("dimension_performance")
    if not isinstance(matrix, dict) or not isinstance(performance, dict):
        return "", ""
    formats = matrix.get("formats") if isinstance(matrix.get("formats"), list) else []
    matrix_rows = matrix.get("rows") if isinstance(matrix.get("rows"), list) else []
    md_parts = ["### 主题 × 形式计数矩阵"]
    html_parts = ['<h3 class="subsection">主题 × 形式计数矩阵</h3>']
    rendered_matrix_rows = []
    for row in matrix_rows:
        if not isinstance(row, dict):
            continue
        counts = row.get("counts") if isinstance(row.get("counts"), list) else []
        rendered_matrix_rows.append(
            [row.get("topic"), fmt_int(row.get("post_count"))]
            + [fmt_int(value) for value in counts]
        )
    matrix_headers = ["主题", "合计"] + [str(value) for value in formats]
    if rendered_matrix_rows:
        md_parts.extend(["", md_table(matrix_headers, rendered_matrix_rows)])
        html_parts.append(
            html_table(matrix_headers, _analysis_html_rows(rendered_matrix_rows))
        )

    main_metric = contract.get("main_metric")
    md_parts.extend(["", "### 分类维度主指标表现"])
    html_parts.append('<h3 class="subsection">分类维度主指标表现</h3>')
    perf_headers = [
        "维度",
        "值",
        "作品数",
        "实测数",
        "缺失数",
        "实测率",
        f"{main_metric} 中位数",
    ]
    perf_rows = []
    for field in ("topic", "format"):
        values = performance.get(field)
        if not isinstance(values, list):
            continue
        for item in values:
            if not isinstance(item, dict):
                continue
            perf_rows.append(
                [
                    field,
                    item.get("value"),
                    fmt_int(item.get("post_count")),
                    fmt_int(item.get("measured_count")),
                    fmt_int(item.get("missing_count")),
                    fmt_float(item.get("measurement_rate"), 4),
                    fmt_metric(item.get("main_metric_median")),
                ]
            )
    if perf_rows:
        md_parts.extend(["", md_table(perf_headers, perf_rows)])
        html_parts.append(html_table(perf_headers, _analysis_html_rows(perf_rows)))

    limitation_md, limitation_html = _contract_limitations(contract)
    if limitation_md:
        md_parts.extend(["", limitation_md])
        html_parts.append(limitation_html)
    return "\n".join(md_parts), "".join(html_parts)


def _feature_value_text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "—"
    return str(value)


def _feature_values_text(values) -> str:
    if not isinstance(values, list) or not values:
        return "—"
    return "、".join(_feature_value_text(value) for value in values)


def _high_low_feature_block(analysis: dict) -> tuple[str, str]:
    contract = analysis.get("high_low_feature_comparison")
    if not isinstance(contract, dict):
        return "", ""
    if contract.get("status") != "completed":
        return _contract_limitations(contract)

    features = contract.get("features")
    if not isinstance(features, list):
        return "", ""
    md_parts = ["### 高低组结构化特征对比"]
    html_parts = ['<h3 class="subsection">高低组结构化特征对比</h3>']

    coverage_headers = [
        "字段",
        "高组已知/缺失",
        "低组已知/缺失",
        "共同值",
        "高组独有",
        "低组独有",
    ]
    coverage_rows = []
    comparison_headers = [
        "字段",
        "值",
        "高组 count/rate",
        "低组 count/rate",
        "rate_delta",
    ]
    comparison_rows = []
    for feature in features:
        if not isinstance(feature, dict):
            continue
        field = feature.get("field")
        coverage_rows.append(
            [
                field,
                f"{fmt_int(feature.get('high_known_count'))}/{fmt_int(feature.get('high_missing_count'))}",
                f"{fmt_int(feature.get('low_known_count'))}/{fmt_int(feature.get('low_missing_count'))}",
                _feature_values_text(feature.get("common_values")),
                _feature_values_text(feature.get("high_only_values")),
                _feature_values_text(feature.get("low_only_values")),
            ]
        )
        values = feature.get("values")
        if not isinstance(values, list):
            continue
        for item in values:
            if not isinstance(item, dict):
                continue
            comparison_rows.append(
                [
                    field,
                    _feature_value_text(item.get("value")),
                    f"{fmt_int(item.get('high_count'))}/{fmt_float(item.get('high_rate'), 4)}",
                    f"{fmt_int(item.get('low_count'))}/{fmt_float(item.get('low_rate'), 4)}",
                    fmt_float(item.get("rate_delta"), 4),
                ]
            )
    if coverage_rows:
        md_parts.extend(["", md_table(coverage_headers, coverage_rows)])
        html_parts.append(
            html_table(coverage_headers, _analysis_html_rows(coverage_rows))
        )
    if comparison_rows:
        md_parts.extend(["", md_table(comparison_headers, comparison_rows)])
        html_parts.append(
            html_table(comparison_headers, _analysis_html_rows(comparison_rows))
        )

    limitation_md, limitation_html = _contract_limitations(contract)
    if limitation_md:
        md_parts.extend(["", limitation_md])
        html_parts.append(limitation_html)
    return "\n".join(md_parts), "".join(html_parts)


def _comment_scalar(value) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _comment_parent_reference(
    item: dict,
    *,
    default_platform,
    default_collection_source,
) -> tuple[MdRaw, Raw]:
    parent_id = item.get("parent_post_id")
    parent_url = item.get("parent_post_url")
    record = {
        "platform": default_platform,
        "post_id": parent_id,
        "collection_source": default_collection_source,
    }
    canonical = _canonical_report_item_url(
        record,
        parent_url,
        default_platform,
        default_collection_source,
    )
    label = f"作品 {_comment_scalar(parent_id)}"
    if canonical is not None and canonical == parent_url:
        ref_post(canonical)
        return link_md(canonical, label), link_html(canonical, label)
    return MdRaw(md_escape_text(label)), Raw(h_esc(label))


_COMMENT_SEMANTIC_LABELS = (
    ("frequent_questions", "高频问题"),
    ("controversies", "争议"),
    ("needs", "需求"),
    ("concerns", "顾虑"),
    ("follow_up_topics", "后续选题线索"),
)


def _comment_semantic_insights_block(
    semantic: dict,
    *,
    default_platform,
    default_collection_source,
) -> tuple[str, str]:
    if semantic.get("status") not in {"completed", "partial-model"}:
        return "", ""
    md_parts = ["### 评论语义洞察（模型）"]
    html_parts = ['<h3 class="subsection">评论语义洞察（模型）</h3>']
    input_summary = semantic.get("input_summary")
    output_summary = semantic.get("output_summary")
    provenance = semantic.get("provenance")
    summary_rows = [
        ["status", _comment_scalar(semantic.get("status"))],
        ["model_version", _comment_scalar(semantic.get("model_version"))],
    ]
    if isinstance(input_summary, dict):
        summary_rows.extend(
            [
                [
                    "sampled_comment_count",
                    _comment_scalar(input_summary.get("sampled_comment_count")),
                ],
                [
                    "usable_comment_count",
                    _comment_scalar(input_summary.get("usable_comment_count")),
                ],
                [
                    "parent_post_count",
                    _comment_scalar(input_summary.get("parent_post_count")),
                ],
            ]
        )
    if isinstance(output_summary, dict):
        summary_rows.extend(
            [
                [
                    "total_insights",
                    _comment_scalar(output_summary.get("total_insights")),
                ],
                [
                    "evidence_reference_count",
                    _comment_scalar(
                        output_summary.get("evidence_reference_count")
                    ),
                ],
            ]
        )
    if isinstance(provenance, dict):
        for field in (
            "comments_source_sha256",
            "semantic_input_sha256",
            "result_sha256",
        ):
            summary_rows.append([field, _comment_scalar(provenance.get(field))])
    summary_md, summary_html = _dual_plain_table(["字段", "值"], summary_rows)
    md_parts.extend(["", summary_md])
    html_parts.append(summary_html)

    insights = semantic.get("insights")
    if isinstance(insights, dict):
        for category, label in _COMMENT_SEMANTIC_LABELS:
            values = insights.get(category)
            md_parts.extend(["", f"**{md_escape_text(label)}**"])
            html_parts.append(f'<p class="note">{h_esc(label)}</p>')
            if not isinstance(values, list) or not values:
                md_parts.extend(["", "> 当前公开评论样本无足够证据支持该类结论。"])
                html_parts.append(
                    '<p class="note">当前公开评论样本无足够证据支持该类结论。</p>'
                )
                continue
            for insight in values:
                if not isinstance(insight, dict):
                    continue
                insight_id = insight.get("id") or "—"
                statement = insight.get("statement") or "—"
                md_rows = []
                html_rows = []
                evidence_items = insight.get("evidence")
                if not isinstance(evidence_items, list):
                    evidence_items = []
                for evidence in evidence_items:
                    if not isinstance(evidence, dict):
                        continue
                    parent_md, parent_html = _comment_parent_reference(
                        evidence,
                        default_platform=default_platform,
                        default_collection_source=default_collection_source,
                    )
                    source = (
                        f"{_comment_scalar(evidence.get('source_artifact'))}:"
                        f"{_comment_scalar(evidence.get('source_line'))}"
                    )
                    md_rows.append(
                        [
                            _comment_scalar(evidence.get("parent_post_id")),
                            parent_md,
                            _comment_scalar(evidence.get("comment_id")),
                            _comment_scalar(evidence.get("source_line")),
                            _comment_scalar(evidence.get("excerpt")),
                            source,
                        ]
                    )
                    html_rows.append(
                        [
                            Raw(h_esc(_comment_scalar(evidence.get("parent_post_id")))),
                            parent_html,
                            Raw(h_esc(_comment_scalar(evidence.get("comment_id")))),
                            Raw(h_esc(_comment_scalar(evidence.get("source_line")))),
                            Raw(h_esc(_comment_scalar(evidence.get("excerpt")))),
                            Raw(h_esc(source)),
                        ]
                    )
                headers = [
                    "parent_post_id",
                    "parent_post_url",
                    "comment_id",
                    "source_line",
                    "原文摘录",
                    "source",
                ]
                md_block = (
                    f"**{md_escape_text(insight_id)}**："
                    f"{md_escape_text(statement)}"
                )
                html_block = (
                    '<div class="business-insight">'
                    f"<p><strong>{h_esc(insight_id)}</strong>："
                    f"{h_esc(statement)}</p>"
                )
                if md_rows:
                    md_block += "\n\n" + md_table(headers, md_rows)
                    html_block += html_table(headers, html_rows)
                md_parts.extend(["", md_block])
                html_parts.append(html_block + "</div>")

    lim_md, lim_html = _dual_limitations_block("评论语义限制", semantic.get("limitations"))
    if lim_md:
        md_parts.extend(["", lim_md])
        html_parts.append(lim_html)
    return "\n".join(md_parts), "".join(html_parts)


def _comment_evidence_block(analysis: dict) -> tuple[str, str]:
    comments = analysis.get("comment_analysis")
    if not isinstance(comments, dict):
        return "", ""

    meta = analysis.get("meta") if isinstance(analysis.get("meta"), dict) else {}
    default_platform = meta.get("platform")
    default_collection_source = meta.get("collection_source")
    eligible = comments.get("eligible_parent_posts")
    covered = comments.get("covered_parent_posts")
    coverage_rate = comments.get("parent_coverage_rate")
    coverage_label = (
        f"{_comment_scalar(covered)}/{_comment_scalar(eligible)} "
        f"(rate={fmt_float(coverage_rate, 4)})"
    )
    summary_rows = [
        ["schema_version", _comment_scalar(comments.get("schema_version"))],
        ["status", _comment_scalar(comments.get("status"))],
        ["sampling_state", _comment_scalar(comments.get("sampling_state"))],
        ["requested", _comment_scalar(comments.get("requested"))],
        [
            "sampled_comment_count",
            _comment_scalar(comments.get("sampled_comment_count")),
        ],
        ["parent_coverage", coverage_label],
    ]
    summary_md, summary_html = _dual_plain_table(["字段", "值"], summary_rows)
    md_parts = ["### 评论证据（确定性）", "", summary_md]
    html_parts = ['<h3 class="subsection">评论证据（确定性）</h3>', summary_html]

    ledger = comments.get("collection_ledger")
    if isinstance(ledger, dict):
        ledger_fields = ("attempted_posts", "comments_collected", "empty_results", "failures", "per_post_limit", "stop_reason")
        ledger_md, ledger_html = _dual_plain_table(["字段", "值"], [[f, _comment_scalar(ledger.get(f))] for f in ledger_fields])
        md_parts.extend(["", "**采集账本**", "", ledger_md])
        html_parts.extend(['<p class="note">采集账本</p>', ledger_html])

    field_coverage = comments.get("field_coverage")
    if isinstance(field_coverage, dict) and field_coverage:
        rows = [
            [f, _comment_scalar(ev.get("present")), _comment_scalar(ev.get("total")), fmt_float(ev.get("rate"), 4)]
            for f in ("author", "text", "likes", "published_at", "collected_at")
            if isinstance((ev := field_coverage.get(f)), dict)
        ]
        if rows:
            cov_md, cov_html = _dual_plain_table(["字段", "present", "total", "rate"], rows)
            md_parts.extend(["", "**字段覆盖率**", "", cov_md])
            html_parts.extend(['<p class="note">字段覆盖率</p>', cov_html])

    selection = comments.get("representative_selection")
    if isinstance(selection, dict):
        selection_text = (
            "max_parent_posts="
            f"{_comment_scalar(selection.get('max_parent_posts'))}; "
            "max_per_parent="
            f"{_comment_scalar(selection.get('max_per_parent'))}; "
            f"order={_comment_scalar(selection.get('order'))}"
        )
        md_parts.extend(["", f"> 代表评论选择：{md_escape_text(selection_text)}"])
        html_parts.append(
            f'<p class="note">代表评论选择：{h_esc(selection_text)}</p>'
        )

    representatives = comments.get("representative_comments")
    if isinstance(representatives, list) and representatives:
        md_rows = []
        html_rows = []
        for item in representatives:
            if not isinstance(item, dict):
                continue
            parent_md, parent_html = _comment_parent_reference(
                item,
                default_platform=default_platform,
                default_collection_source=default_collection_source,
            )
            artifact = item.get("source_artifact")
            source_line = item.get("source_line")
            source = f"{_comment_scalar(artifact)}:{_comment_scalar(source_line)}"
            values = [
                _comment_scalar(item.get("comment_id")),
                parent_md,
                _comment_scalar(item.get("author")),
                _comment_scalar(item.get("text")),
                _comment_scalar(item.get("likes")),
                _comment_scalar(item.get("published_at")),
                _comment_scalar(item.get("collected_at")),
                source,
            ]
            md_rows.append(values)
            html_rows.append(
                [
                    Raw(h_esc(values[0])),
                    parent_html,
                    Raw(h_esc(values[2])),
                    Raw(h_esc(values[3])),
                    Raw(h_esc(values[4])),
                    Raw(h_esc(values[5])),
                    Raw(h_esc(values[6])),
                    Raw(h_esc(values[7])),
                ]
            )
        if md_rows:
            headers = [
                "comment_id",
                "父作品",
                "author",
                "text",
                "likes",
                "published_at",
                "collected_at",
                "source",
            ]
            md_parts.extend(["", "**代表评论**", "", md_table(headers, md_rows)])
            html_parts.extend(
                [
                    '<p class="note">代表评论</p>',
                    html_table(headers, html_rows),
                ]
            )

    semantic = comments.get("semantic")
    semantic_status = (
        semantic.get("status") if isinstance(semantic, dict) else None
    )
    semantic_version = (
        semantic.get("model_version") if isinstance(semantic, dict) else None
    )
    if isinstance(semantic, dict) and semantic_status in {
        "completed",
        "partial-model",
    }:
        semantic_md, semantic_html = _comment_semantic_insights_block(
            semantic,
            default_platform=default_platform,
            default_collection_source=default_collection_source,
        )
        if semantic_md:
            md_parts.extend(["", semantic_md])
            html_parts.append(semantic_html)
    else:
        semantic_note = (
            "语义洞察待模型处理"
            f"（status={_comment_scalar(semantic_status)}, "
            f"model_version={_comment_scalar(semantic_version)}）；"
            "确定性阶段不生成评论语义结论。"
        )
        md_parts.extend(["", f"> {md_escape_text(semantic_note)}"])
        html_parts.append(f'<p class="note">{h_esc(semantic_note)}</p>')

    lim_md, lim_html = _dual_limitations_block("限制", comments.get("limitations"))
    if lim_md:
        md_parts.extend(["", lim_md])
        html_parts.append(lim_html)
    return "\n".join(md_parts), "".join(html_parts)


def build_content_patterns(analysis) -> tuple[str, str]:
    posts = analysis.get("posts", []) if isinstance(analysis, dict) else []
    blocks = []
    if posts:
        for key, label in [("topic", "主题"), ("format", "内容形式"),
                           ("funnel_stage", "漏斗阶段"), ("hook_type", "开头钩子")]:
            md, html = _dist_table(posts, key, label)
            if md:
                blocks.append((md, html))
        # 栏目 / 合集
        series = Counter()
        for p in posts:
            s = p.get("series_name")
            if s:
                series[str(s)] += 1
        if series:
            rows = [[k, fmt_int(v)] for k, v in series.most_common(10)]
            md = "**栏目 / 合集 分布**\n\n" + md_table(["栏目", "数量"], rows)
            html = '<p class="note">栏目 / 合集 分布</p>' + html_table(
                ["栏目", "数量"], [[Raw(h_esc(k)), Raw(h_esc(v))] for k, v in rows])
            blocks.append((md, html))

    breakdown_md, breakdown_html = _classification_breakdown_block(analysis)
    if breakdown_md:
        blocks.append((breakdown_md, breakdown_html))

    feature_md, feature_html = _high_low_feature_block(analysis)
    if feature_md:
        blocks.append((feature_md, feature_html))

    comment_md, comment_html = _comment_evidence_block(analysis)
    if comment_md:
        blocks.append((comment_md, comment_html))

    modes_md, modes_html = _business_modes_block(analysis)
    if modes_md:
        blocks.append((modes_md, modes_html))

    if not blocks:
        return EMPTY_MD, EMPTY_HTML
    md = "\n\n".join(b[0] for b in blocks)
    html = "".join(b[1] for b in blocks)
    return md, html


def build_strategy(analysis, profile) -> tuple[str, str]:
    """确定性、基于已计算数据的策略建议（非 LLM、非因果断言）。"""
    tips = []

    cad = _safe_get(analysis, "publish_cadence", default={}) or {}
    if _cadence_inference_allowed(analysis, cad):
        ww = cad.get("weekday_weekend", {}) or {}
        if ww:
            wc, ec = int(ww.get("weekday_count") or 0), int(ww.get("weekend_count") or 0)
            if wc == ec and wc > 0:
                tips.append(f"有效样本中工作日和周末发布数量相同（各 {wc} 条），没有占比更高的一方。")
            elif ec and wc:
                dom = "周末" if ec > wc else "工作日"
                tips.append(f"有效样本中 {dom}发布占比更高（周末 {fmt_pct(ww.get('weekend_pct'))} / "
                            f"工作日 {fmt_pct(ww.get('weekday_pct'))}），可在该时段优先排播，但需注意样本量是否足以支撑结论。")
        wd = cad.get("weekday_distribution", {}) or {}
        if wd:
            counts = [int(wd.get(str(i), 0)) for i in range(7)]
            peak = max(counts)
            if peak > 0:
                leaders = [day for day, count in zip(WEEKDAY_NAMES, counts) if count == peak]
                if len(leaders) == 1:
                    tips.append(f"发布最密集的星期为 {leaders[0]}（{peak} 条），"
                                f"可作为稳定更新锚点，但仍应结合表现数据验证。")
                else:
                    tips.append(f"有效样本中{'、'.join(leaders)}并列最多（各 {peak} 条），没有唯一的发布高峰日。")

    eng = _safe_get(analysis, "engagement", default={}) or {}
    vber = eng.get("view_based_engagement_rate", {}) or {}
    if vber:
        med = vber.get("median")
        if med is not None:
            tips.append(f"基于播放的互动率中位数为 {fmt_pct(med)}（分子=点赞+评论+收藏+分享，"
                        f"分母=播放）。该指标仅反映相对自身水平，不构成因果结论。")
    fber = eng.get("follower_based_engagement_ratio", {}) or {}
    if fber:
        med = fber.get("median")
        fol = eng.get("followers")
        if med is not None and fol:
            tips.append(f"基于粉丝的互动比中位数为 {fmt_pct(med)}（分母=粉丝数 {fmt_int(fol)}），"
                        f"与播放互动率分开解读，避免混用。")

    # 内容形式提示（基于分布，非因果）
    posts = analysis.get("posts", []) if isinstance(analysis, dict) else []
    fmt_counter = Counter()
    for p in posts:
        f = p.get("format")
        if f and f != "unknown":
            fmt_counter[f] += 1
    if fmt_counter:
        peak = max(fmt_counter.values())
        formats = sorted(f for f, count in fmt_counter.items() if count == peak)
        classification_note = (
            "分类已完成严格覆盖校验；该结论仍仅描述当前样本，不代表因果关系。"
            if _classification_is_completed(analysis)
            else "分类状态可能为 pending-model，结论仅供参考。"
        )
        if len(formats) == 1:
            tip = f"已分类内容中最常见的内容形式为「{formats[0]}」，可作为账号内容结构基线"
        else:
            names = "、".join(f"「{f}」" for f in formats)
            tip = f"已分类内容中{names}并列最多（各 {peak} 条）"
        tips.append(f"{tip}；{classification_note}")

    sb = _safe_get(analysis, "sample_boundary", default={}) or {}
    valid = sb.get("valid")
    if isinstance(valid, int) and valid < 15:
        tips.append(f"当前有效样本仅 {valid} 条（<15），高低表现对比与模式结论置信度有限，"
                    f"建议扩大采集周期或数量后再下结论。")

    if tips:
        md = "**确定性数据提示**\n\n" + "\n".join(
            f"{i}. {md_escape_text(t)}" for i, t in enumerate(tips, 1)
        )
        html = (
            '<p class="note">确定性数据提示</p><ul class="tight">'
            + "".join(f"<li>{h_esc(t)}</li>" for t in tips)
            + "</ul>"
        )
    else:
        md, html = EMPTY_MD, EMPTY_HTML
    business_md, business_html = _business_strategy_block(analysis)
    return _append_report_block(md, html, business_md, business_html)


def build_sample_limits(analysis, profile) -> tuple[str, str]:
    sb = _safe_get(analysis, "sample_boundary", default={}) or {}
    if not sb and not profile:
        return EMPTY_MD, EMPTY_HTML

    rows = [
        ["请求数量", fmt_int(sb.get("requested"))],
        ["实际采集", fmt_int(sb.get("collected"))],
        ["有效数量", fmt_int(sb.get("valid"))],
        ["缺失内容", fmt_int(sb.get("missing"))],
        ["受限内容", fmt_int(sb.get("restricted"))],
        ["被排除标记内容", fmt_int(sb.get("excluded_flagged"))],
    ]
    rows.extend(_status_count_rows(sb))
    # 字段可见性（来自 profile）
    fv = (profile or {}).get("field_visibility", {}) or {}
    hidden = [k for k, v in fv.items() if v in ("hidden", "partial")]

    meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
    collection_source = meta.get("collection_source")
    disclaimer = (
        AUTHORIZED_DISCLAIMER
        if collection_source == AUTHORIZED_DOUYIN_SOURCE
        else PUBLIC_PAGE_DISCLAIMER
    )
    note_pairs: list[tuple[str, str]] = [(disclaimer, disclaimer)]
    if collection_source in INDEX_COLLECTION_SOURCES:
        note_pairs.append((
            f"当前数据来自 `{collection_source}` 公开索引快照，属于非实时、非穷尽样本；不能据此推断账号完整发布量或后台表现。",
            f"当前数据来自 {collection_source} 公开索引快照，属于非实时、非穷尽样本；不能据此推断账号完整发布量或后台表现。",
        ))
        if collection_source == "douyin_search_index":
            note_pairs.append((
                "`idx-*` 是本地记录键；账号主页仅为证据锚点，不是单条作品详情链接。",
                "idx-* 是本地记录键；账号主页仅为证据锚点，不是单条作品详情链接。",
            ))
    elif collection_source == AUTHORIZED_DOUYIN_SOURCE:
        openapi_note = "当前数据来自账号本人授权 OpenAPI 公热视频列表；" + (
            "覆盖账本已观察到官方末页，对该授权接口返回集合为穷尽遍历。"
            if meta.get("evidence_is_exhaustive") is True
            else "尚未观察到官方末页，当前结果非穷尽。"
        )
        note_pairs.append((openapi_note, openapi_note))
    coverage = meta.get("collection_coverage")
    dynamic_status = coverage.get("dynamic_status") if isinstance(coverage, dict) else None
    if meta.get("platform") == "bilibili" and dynamic_status != "OBSERVED":
        bili_note = (
            f"B站动态入口状态为 {dynamic_status}；当前样本可能遗漏仅出现在动态入口的公开视频。"
            if dynamic_status
            else "B站动态入口覆盖状态未记录（旧产物或未知）；无法确认动态入口是否完成，当前样本可能遗漏仅出现在动态入口的公开视频。"
        )
        note_pairs.append((bili_note, bili_note))
    if hidden:
        h_note = f"受限/不可见字段：{', '.join(hidden)}（相关指标覆盖率相应下调）。"
        note_pairs.append((h_note, h_note))
    cls_note = "分类已完成严格覆盖校验。" if _classification_is_completed(analysis) else "分类字段由模型填充（可能为 pending-model）。"
    tail = f"默认排除置顶/转载/投放内容；统计仅基于有效样本，确定性数字由脚本计算，{cls_note}"
    note_pairs.append((tail, tail))

    table_md, table_html = _dual_plain_table(["样本边界", "数值"], rows)
    md = table_md + "".join(f"\n\n> {m_note}" for m_note, _ in note_pairs)
    html = table_html + "".join(f'<p class="note">{h_esc(h_note)}</p>' for _, h_note in note_pairs)
    return md, html


def build_sources(analysis, profile) -> tuple[str, str]:
    urls = []
    meta = analysis.get("meta", {}) if isinstance(analysis, dict) else {}
    default_platform = (
        meta.get("platform") or (profile or {}).get("platform")
    )
    default_collection_source = meta.get("collection_source")
    prof_url = (profile or {}).get("profile_url")
    canonical_profile = (
        canonical_profile_url(default_platform, prof_url)
        if isinstance(default_platform, str)
        else None
    )
    if canonical_profile is not None and canonical_profile == prof_url:
        urls.append(("账号主页", canonical_profile))
    state = _RENDER_STATE.get()
    referenced = (
        state.referenced_post_urls
        if state is not None
        else REFERENCED_POST_URLS
    )
    posts = analysis.get("posts", []) if isinstance(analysis, dict) else []
    for p in posts:
        if not isinstance(p, dict):
            continue
        if p.get("url_kind") != "item" or p.get("item_url_known") is not True:
            continue
        post_url = p.get("post_url")
        canonical_post = _canonical_report_item_url(
            p,
            post_url,
            default_platform,
            default_collection_source,
        )
        if canonical_post is None or canonical_post != post_url:
            continue
        if state is not None and canonical_post not in state.known_post_urls:
            warn(
                "bad_link: analysis.json 中的 post_url 不在 "
                f"normalized-posts.csv 中: {canonical_post}"
            )
        if canonical_post in referenced:
            urls.append((p.get("post_id") or canonical_post, canonical_post))

    audit_note = (
        "完整逐条作品、指标与证据保存在 workspace 的 "
        "normalized-posts.csv 和 analysis.json；正文来源仅列实际引用。"
    )
    md_parts = [f"- {link_md(u, t)}" for t, u in urls]
    md_parts.extend(["", f"> {audit_note}"])
    md = "\n".join(md_parts)
    html = ""
    if urls:
        html = "<ul class='tight'>" + "".join(
            f"<li>{link_html(u, t).s}</li>" for t, u in urls
        ) + "</ul>"
    html += f'<p class="note">{h_esc(audit_note)}</p>'
    return md, html
