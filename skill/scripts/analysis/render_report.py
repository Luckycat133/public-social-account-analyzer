#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
render_report.py —— 公开社媒账号分析 · 报告渲染器

读取任务目录下三份产物：
  - source/profile.json       账号公开快照
  - normalized-posts.csv      归一化内容表
  - analysis.json             结构化分析结果

生成：
  - account-analysis-report.md  面向人的有界 Markdown 报告
  - dashboard.html              面向人的 HTML 报告
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

# Direct script invocation needs the same import root as run_pipeline.py.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from analysis.evidence import canonical_post_item_url as canonical_post_item_url
from analysis.report_charts import (
    METRIC_LABELS as METRIC_LABELS,
    fmt_pct as fmt_pct,
    h_esc as h_esc,
    svg_coverage_badges as svg_coverage_badges,
    svg_high_low_radar as svg_high_low_radar,
    svg_post_hour_distribution as svg_post_hour_distribution,
    svg_timeline_scatter as svg_timeline_scatter,
)
from analysis._report_html import (
    AUTHORIZED_DOUYIN_SOURCE as AUTHORIZED_DOUYIN_SOURCE,
    AUTHORIZED_FOOTER as AUTHORIZED_FOOTER,
    COLLECTION_STATUSES as COLLECTION_STATUSES,
    DISCLAIMER as DISCLAIMER,
    EMPTY_HTML as EMPTY_HTML,
    EMPTY_MD as EMPTY_MD,
    INDEX_COLLECTION_SOURCES as INDEX_COLLECTION_SOURCES,
    KNOWN_POST_URLS as KNOWN_POST_URLS,
    METRIC_FIELDS as METRIC_FIELDS,
    MdRaw as MdRaw,
    PLACEHOLDERS as PLACEHOLDERS,
    PUBLIC_PAGE_FOOTER as PUBLIC_PAGE_FOOTER,
    REFERENCED_POST_URLS as REFERENCED_POST_URLS,
    REPORT_INLINE_EVIDENCE_LIMIT as REPORT_INLINE_EVIDENCE_LIMIT,
    REPORT_REPRESENTATIVE_LIMIT as REPORT_REPRESENTATIVE_LIMIT,
    Raw as Raw,
    RenderError as RenderError,
    RenderResult as RenderResult,
    SECTION_DEFS as SECTION_DEFS,
    WARNINGS as WARNINGS,
    WEEKDAY_NAMES as WEEKDAY_NAMES,
    _BUSINESS_PATTERN_LABELS as _BUSINESS_PATTERN_LABELS,
    _BUSINESS_POSITIONING_LABELS as _BUSINESS_POSITIONING_LABELS,
    _PLACEHOLDER_PATTERN as _PLACEHOLDER_PATTERN,
    _RENDER_STATE as _RENDER_STATE,
    _RenderState as _RenderState,
    _analysis_html_rows as _analysis_html_rows,
    _analysis_html_text as _analysis_html_text,
    _append_report_block as _append_report_block,
    _business_contract as _business_contract,
    _business_evidence_table as _business_evidence_table,
    _business_modes_block as _business_modes_block,
    _business_patterns_block as _business_patterns_block,
    _business_positioning_block as _business_positioning_block,
    _business_strategy_block as _business_strategy_block,
    _cadence_inference_allowed as _cadence_inference_allowed,
    _canonical_report_item_url as _canonical_report_item_url,
    _classification_is_completed as _classification_is_completed,
    _contract_limitations as _contract_limitations,
    _dual_limitations_block as _dual_limitations_block,
    _dual_plain_table as _dual_plain_table,
    _is_safe_public_url as _is_safe_public_url,
    _lifecycle_value as _lifecycle_value,
    _md_link_destination as _md_link_destination,
    _metrics_contract_text as _metrics_contract_text,
    _performance_reference as _performance_reference,
    _render_business_card as _render_business_card,
    _report_reference as _report_reference,
    _safe_get as _safe_get,
    _validate_lifecycle_consistency as _validate_lifecycle_consistency,
    _validate_statistical_consistency as _validate_statistical_consistency,
    fmt_float as fmt_float,
    fmt_int as fmt_int,
    fmt_metric as fmt_metric,
    html_table as html_table,
    link_html as link_html,
    link_md as link_md,
    load_json as load_json,
    load_posts_csv as load_posts_csv,
    md_escape_text as md_escape_text,
    md_table as md_table,
    post_render_checks as post_render_checks,
    ref_post as ref_post,
    render_dashboard as render_dashboard,
    warn as warn,
)
from analysis._report_patterns import (
    _COMMENT_SEMANTIC_LABELS as _COMMENT_SEMANTIC_LABELS,
    _classification_breakdown_block as _classification_breakdown_block,
    _comment_evidence_block as _comment_evidence_block,
    _comment_parent_reference as _comment_parent_reference,
    _comment_scalar as _comment_scalar,
    _comment_semantic_insights_block as _comment_semantic_insights_block,
    _dist_table as _dist_table,
    _feature_value_text as _feature_value_text,
    _feature_values_text as _feature_values_text,
    _high_low_feature_block as _high_low_feature_block,
    _status_count_rows as _status_count_rows,
    build_content_patterns as build_content_patterns,
    build_sample_limits as build_sample_limits,
    build_sources as build_sources,
    build_strategy as build_strategy,
)
from analysis._report_performance import (
    _main_metric_text as _main_metric_text,
    _relative_to_main_median as _relative_to_main_median,
    _render_perf_group as _render_perf_group,
    _performance_metric_context as _performance_metric_context,
    _performance_provenance_context as _performance_provenance_context,
    _append_performance_note as _append_performance_note,
    _performance_axes_block as _performance_axes_block,
    _build_performance_section as _build_performance_section,
    build_high_performance as build_high_performance,
    build_low_performance as build_low_performance,
)
from analysis._report_sections import (
    _BUSINESS_INSIGHT_STATUS_LABELS as _BUSINESS_INSIGHT_STATUS_LABELS,
    _INSIGHT_STATUS_LABELS as _INSIGHT_STATUS_LABELS,
    _business_insight_lifecycle_rows as _business_insight_lifecycle_rows,
    _classification_lifecycle_rows as _classification_lifecycle_rows,
    _comment_insight_lifecycle_rows as _comment_insight_lifecycle_rows,
    _insight_lifecycle_rows as _insight_lifecycle_rows,
    build_account_card as build_account_card,
    build_content_structure as build_content_structure,
    build_decision_summary as build_decision_summary,
    build_metrics_dashboard as build_metrics_dashboard,
    build_publish_cadence as build_publish_cadence,
    build_quality_summary as build_quality_summary,
    build_task_info as build_task_info,
)
from collectors.url_policy import (
    canonical_item_url as canonical_item_url,
    canonical_profile_url as canonical_profile_url,
)
from immutable_workspace import WorkspaceError, reject_sealed_workspace
from task_contract import (
    AUTHORIZED_DISCLAIMER as AUTHORIZED_DISCLAIMER,
    PUBLIC_PAGE_DISCLAIMER as PUBLIC_PAGE_DISCLAIMER,
)


def render_in_memory(
    *,
    profile: dict,
    posts_csv: list[dict],
    analysis: dict,
    template: str,
) -> RenderResult:
    """Render and validate reports without filesystem or process-global state."""
    if not isinstance(profile, dict):
        raise RenderError("missing or invalid profile input")
    if not isinstance(posts_csv, list) or not all(
        isinstance(row, dict) for row in posts_csv
    ):
        raise RenderError("missing or invalid normalized posts input")
    if not isinstance(analysis, dict):
        raise RenderError("missing or invalid analysis input")
    _validate_lifecycle_consistency(analysis)
    _validate_statistical_consistency(analysis)
    if not isinstance(template, str) or not template:
        raise RenderError("missing or invalid report template")
    template_without_comments = re.sub(
        r"<!--.*?-->", "", template, flags=re.DOTALL
    )
    template_tokens = re.findall(
        r"\{\{([^{}]+)\}\}", template_without_comments
    )
    if sorted(template_tokens) != sorted(PLACEHOLDERS):
        raise RenderError("report template placeholder inventory is invalid")

    state = _RenderState(
        known_post_urls={
            str(row.get("post_url")).strip()
            for row in posts_csv
            if row.get("post_url")
        }
    )
    token = _RENDER_STATE.set(state)
    try:
        try:
            decision_summary_md, decision_summary_html = build_decision_summary(
                analysis
            )
        except Exception as exc:  # noqa: BLE001
            raise RenderError("render decision summary failed") from exc
        builders = {
            "task_info": lambda: build_task_info(analysis, profile, posts_csv),
            "quality_summary": lambda: build_quality_summary(analysis),
            "account_card": lambda: build_account_card(profile, analysis),
            "content_structure": lambda: build_content_structure(
                analysis, posts_csv
            ),
            "publish_cadence": lambda: build_publish_cadence(analysis),
            "metrics_dashboard": lambda: build_metrics_dashboard(analysis),
            "high_performance": lambda: build_high_performance(analysis),
            "low_performance": lambda: build_low_performance(analysis),
            "content_patterns": lambda: build_content_patterns(analysis),
            "strategy": lambda: build_strategy(analysis, profile),
            "sample_limits": lambda: build_sample_limits(analysis, profile),
            "sources": lambda: build_sources(analysis, profile),
        }

        sections_md: dict[str, str] = {}
        sections_html: dict[str, str] = {}
        for name, function in builders.items():
            try:
                markdown, html = function()
            except Exception as exc:  # noqa: BLE001
                raise RenderError(f"render section {name} failed") from exc
            sections_md[name] = markdown or EMPTY_MD
            sections_html[name] = html or EMPTY_HTML

        account_name = (
            (analysis.get("meta", {}) or {}).get("account_name")
            or profile.get("account_name")
            or "未知账号"
        )
        platform = (
            (analysis.get("meta", {}) or {}).get("platform")
            or profile.get("platform")
            or ""
        )
        safe_account_name = md_escape_text(account_name)
        safe_platform = md_escape_text(platform)
        classification_complete = _classification_is_completed(analysis)
        report_kind = "公开社媒账号分析报告" if classification_complete else "公开账号数据概览"
        title = (
            f"{report_kind}：{safe_account_name}（{safe_platform}）"
            if platform
            else f"{report_kind}：{safe_account_name}"
        )
        collection_source = (
            (analysis.get("meta", {}) or {}).get("collection_source")
        )
        authorized_source = collection_source == AUTHORIZED_DOUYIN_SOURCE
        disclaimer = (
            AUTHORIZED_DISCLAIMER
            if authorized_source
            else PUBLIC_PAGE_DISCLAIMER
        )
        md_parts = [f"# {title}", "", disclaimer, ""]
        if not classification_complete:
            overview_notice = (
                "当前语义分类尚未完成；本文件是公开数据概览，"
                "不能作为深度内容策略报告。完整语义分析完成后应重新生成。"
            )
            md_parts.extend([f"> {overview_notice}", ""])
            sections_html["task_info"] = (
                f'<p class="note">{h_esc(overview_notice)}</p>'
                + sections_html["task_info"]
            )
        if decision_summary_md != EMPTY_MD:
            md_parts.extend([decision_summary_md, ""])
        if decision_summary_html != EMPTY_HTML:
            sections_html["task_info"] = (
                decision_summary_html + sections_html["task_info"]
            )
        for index, (name, section_title) in enumerate(SECTION_DEFS, 1):
            md_parts.extend(
                [
                    f"## {index}. {section_title}",
                    "",
                    sections_md[name],
                    "",
                ]
            )
        markdown_text = "\n".join(md_parts).rstrip() + "\n"
        dashboard_template = template
        if authorized_source:
            dashboard_template = dashboard_template.replace(
                PUBLIC_PAGE_DISCLAIMER, AUTHORIZED_DISCLAIMER
            ).replace(PUBLIC_PAGE_FOOTER, AUTHORIZED_FOOTER)
        html_text = render_dashboard(dashboard_template, sections_html)
        post_render_checks(html_text)
        if state.diagnostics:
            raise RenderError(
                "; ".join(state.diagnostics), state.diagnostics
            )
        if not markdown_text.strip() or not html_text.strip():
            raise RenderError("render output is empty")
        return RenderResult(markdown_text, html_text, ())
    finally:
        _RENDER_STATE.reset(token)


def _check_legacy_report_profile(profile, analysis):
    """Reject a known cross-account source mix without guessing legacy identities."""
    if not isinstance(profile, dict) or not isinstance(analysis, dict):
        return
    meta = analysis.get("meta")
    platform = profile.get("platform")
    if not isinstance(meta, dict) or not isinstance(platform, str) or meta.get("platform") != platform:
        return
    names = [
        canonical_profile_url(platform, entry.get("profile_url"))
        for entry in (profile, meta)
    ]
    if any(name is None for name in names):
        return
    if platform == "weibo" and not all(name.startswith("https://weibo.com/u/") for name in names):
        # A vanity homepage and a numeric UID may identify the same account.
        return
    if platform in ("bilibili", "weibo"):
        names = [name.rsplit("/", 1)[-1].lstrip("0") or "0" for name in names]
    if names[0] != names[1]:
        raise RenderError("profile source does not match the account in analysis.json")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="渲染公开社媒账号分析报告的 Markdown 与 HTML。")
    parser.add_argument("--input", required=True,
                        help="任务目录（含 source/profile.json, normalized-posts.csv, analysis.json）")
    parser.add_argument("--output", default=None,
                        help="输出目录（默认与 --input 相同）")
    parser.add_argument("--template", default=None,
                        help="HTML 模板路径（默认 <skill根>/assets/report-template.html）")
    args = parser.parse_args(argv)

    input_dir = Path(args.input).resolve()
    output_dir = Path(args.output).resolve() if args.output else input_dir

    try:
        reject_sealed_workspace(str(input_dir))
        if output_dir != input_dir:
            reject_sealed_workspace(str(output_dir))
    except WorkspaceError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    WARNINGS.clear()
    KNOWN_POST_URLS.clear()
    REFERENCED_POST_URLS.clear()

    if args.template:
        template_path = Path(args.template).resolve()
    else:
        template_path = Path(__file__).resolve().parents[2] / "assets" / "report-template.html"

    try:
        template_text = template_path.read_text(encoding="utf-8")
        profile = json.loads(
            (input_dir / "source" / "profile.json").read_text(encoding="utf-8")
        )
        analysis = json.loads(
            (input_dir / "analysis.json").read_text(encoding="utf-8")
        )
        _check_legacy_report_profile(profile, analysis)
        with (input_dir / "normalized-posts.csv").open(
            encoding="utf-8", newline=""
        ) as handle:
            posts_csv = list(csv.DictReader(handle))
        rendered = render_in_memory(
            profile=profile,
            posts_csv=posts_csv,
            analysis=analysis,
            template=template_text,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, csv.Error) as exc:
        print(f"[ERROR] renderer input failed: {exc}", file=sys.stderr)
        return 2
    except RenderError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        md_path = output_dir / "account-analysis-report.md"
        html_path = output_dir / "dashboard.html"
        # A known-invalid second target must not overwrite the first report.
        for target in (md_path, html_path):
            if target.is_dir():
                raise IsADirectoryError(f"report target is a directory: {target}")
        md_path.write_text(rendered.markdown, encoding="utf-8")
        html_path.write_text(rendered.html, encoding="utf-8")
    except OSError as exc:
        print(f"[ERROR] renderer output failed: {exc}", file=sys.stderr)
        return 2

    print(f"已生成: {md_path}")
    print(f"已生成: {html_path}")
    print("完成，无告警。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
