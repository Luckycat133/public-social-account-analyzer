#!/usr/bin/env python3
# 分析:确定性指标计算 + 模型分类槽位准备
# 对应 references/metrics-and-sampling.md §3/§4 与 references/model-insights.md §5/§6
# 纯 Python + 标准库实现,无模型、无网络、无 LLM。所有计算确定性、可复现。

from __future__ import annotations

import argparse
import copy
import csv
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from immutable_workspace import WorkspaceError, reject_sealed_workspace
# Re-export domain APIs for existing analysis.analyze callers.
from analysis.business import (
    _BUSINESS_MODEL_VERSION as _BUSINESS_MODEL_VERSION,
    _BUSINESS_ROOT_FIELDS as _BUSINESS_ROOT_FIELDS,
    _BUSINESS_SOURCE_FIELDS as _BUSINESS_SOURCE_FIELDS,
    _BUSINESS_PATTERN_ORDER as _BUSINESS_PATTERN_ORDER,
    _BUSINESS_PATTERN_BASIS as _BUSINESS_PATTERN_BASIS,
    _BUSINESS_SUCCESS_METRICS as _BUSINESS_SUCCESS_METRICS,
    _BUSINESS_POSITIONING_FIELDS as _BUSINESS_POSITIONING_FIELDS,
    _business_exact_fields as _business_exact_fields,
    _business_text as _business_text,
    _business_evidence_has_item_link as _business_evidence_has_item_link,
    _validate_business_evidence as _validate_business_evidence,
    _validate_business_evidence_list as _validate_business_evidence_list,
    _validate_business_claim as _validate_business_claim,
    validate_business_claim_support as validate_business_claim_support,
    _validate_business_statement_support as _validate_business_statement_support,
    _validate_business_pattern as _validate_business_pattern,
    _validate_business_items as _validate_business_items,
    validate_business_insight_results as validate_business_insight_results,
    _empty_business_insights as _empty_business_insights,
    _copy_safe_source_excerpt as _copy_safe_source_excerpt,
    _business_evidence_catalog as _business_evidence_catalog,
    _business_inventory_counts as _business_inventory_counts,
    build_business_result_template as build_business_result_template,
    build_business_evidence_catalog as build_business_evidence_catalog,
    build_business_context as build_business_context,
    build_business_insights_prompt as build_business_insights_prompt,
)
from analysis.comments import (
    COMMENT_FIELDS as COMMENT_FIELDS,
    COMMENT_COVERAGE_FIELDS as COMMENT_COVERAGE_FIELDS,
    COMMENT_LEDGER_FIELDS as COMMENT_LEDGER_FIELDS,
    COMMENT_STOP_REASONS as COMMENT_STOP_REASONS,
    COMMENT_ID_PATTERN as COMMENT_ID_PATTERN,
    COMMENT_PER_POST_LIMIT as COMMENT_PER_POST_LIMIT,
    COMMENT_REPRESENTATIVE_PARENT_LIMIT as COMMENT_REPRESENTATIVE_PARENT_LIMIT,
    COMMENT_INSIGHT_MODEL_VERSION as COMMENT_INSIGHT_MODEL_VERSION,
    COMMENT_INSIGHT_CATEGORIES as COMMENT_INSIGHT_CATEGORIES,
    COMMENT_INSIGHT_ROOT_FIELDS as COMMENT_INSIGHT_ROOT_FIELDS,
    _default_comment_ledger as _default_comment_ledger,
    _comment_field_coverage as _comment_field_coverage,
    _eligible_comment_parents as _eligible_comment_parents,
    _DuplicateCommentJSONKey as _DuplicateCommentJSONKey,
    _strict_comment_json as _strict_comment_json,
    _validate_comment_timestamp as _validate_comment_timestamp,
    _parse_comments_payload as _parse_comments_payload,
    _validated_comment_ledger as _validated_comment_ledger,
    _comment_sort_key as _comment_sort_key,
    _representative_comments as _representative_comments,
    _comment_insight_exact_fields as _comment_insight_exact_fields,
    _comment_insight_text as _comment_insight_text,
    _comment_semantic_input as _comment_semantic_input,
    _validate_comment_insight_input_summary as _validate_comment_insight_input_summary,
    _validate_comment_insight_evidence as _validate_comment_insight_evidence,
    _validate_comment_insight_category as _validate_comment_insight_category,
    validate_comment_insight_results as validate_comment_insight_results,
    _pending_comment_semantic as _pending_comment_semantic,
    analyze_comments_in_memory as analyze_comments_in_memory,
    build_comment_insights_prompt as build_comment_insights_prompt,
)
from analysis.evidence import (
    _canonical_jingxuan_item_url as _canonical_jingxuan_item_url,
    _canonical_post_evidence_url as _canonical_post_evidence_url,
    _is_coherent_search_index_record as _is_coherent_search_index_record,
    _resolve_post_evidence as _resolve_post_evidence,
    _has_auditable_collection_time as _has_auditable_collection_time,
    _item_has_complete_evidence as _item_has_complete_evidence,
    _empty_evidence_coverage as _empty_evidence_coverage,
    _evidence_coverage as _evidence_coverage,
)
from analysis.numeric import (
    percentile as percentile,
    rnd as rnd,
)
from analysis.normalize import (
    COLLECTION_STATUS_CANON as COLLECTION_STATUS_CANON,
    normalize_collection_status_with_source as normalize_collection_status_with_source,
)
from analysis._metrics import (
    COLLECTION_STATUS_ORDER as COLLECTION_STATUS_ORDER,
    FLAG_FIELDS as FLAG_FIELDS,
    METRIC_FIELDS as METRIC_FIELDS,
    MIN_SAMPLE_FOR_HIGH_LOW as MIN_SAMPLE_FOR_HIGH_LOW,
    VALID_STATUS as VALID_STATUS,
    WEEKDAY_NAMES as WEEKDAY_NAMES,
    _base_post_evidence_fields as _base_post_evidence_fields,
    _build_performance_summary as _build_performance_summary,
    _core_insight as _core_insight,
    _high_low_sort_key as _high_low_sort_key,
    _is_finite_number as _is_finite_number,
    _is_nonnegative_int as _is_nonnegative_int,
    _is_search_index_post as _is_search_index_post,
    _main_metric_median as _main_metric_median,
    _measured_metric_items as _measured_metric_items,
    _partial_sum as _partial_sum,
    _performance_axis as _performance_axis,
    _view_ratio as _view_ratio,
    build_posts as build_posts,
    choose_main_metric as choose_main_metric,
    collection_status_counts as collection_status_counts,
    community_discussion_rate as community_discussion_rate,
    compute_engagement as compute_engagement,
    compute_high_low as compute_high_low,
    compute_medians as compute_medians,
    compute_metric_summary as compute_metric_summary,
    compute_performance_axes as compute_performance_axes,
    deep_approval_rate as deep_approval_rate,
    engagement_numerator as engagement_numerator,
    filter_task_date_window as filter_task_date_window,
    follower_based_ratio as follower_based_ratio,
    format_published_at_for_boundary as format_published_at_for_boundary,
    metric_stats as metric_stats,
    parse_bool as parse_bool,
    parse_collection_status as parse_collection_status,
    parse_dt as parse_dt,
    parse_hashtags as parse_hashtags,
    parse_int as parse_int,
    parse_json_object as parse_json_object,
    post_metric_value as post_metric_value,
    split_samples as split_samples,
    view_based_rate as view_based_rate,
)
from analysis._cadence_coverage import (
    AUTHORIZED_DOUYIN_SOURCE as AUTHORIZED_DOUYIN_SOURCE,
    BILIBILI_COVERAGE_STRING_FIELDS as BILIBILI_COVERAGE_STRING_FIELDS,
    COLLECTION_COVERAGE_BOOL_FIELDS as COLLECTION_COVERAGE_BOOL_FIELDS,
    COLLECTION_COVERAGE_CORE_FIELDS as COLLECTION_COVERAGE_CORE_FIELDS,
    COLLECTION_COVERAGE_COUNT_FIELDS as COLLECTION_COVERAGE_COUNT_FIELDS,
    DOUYIN_VISIBLE_RESTRICTION_MARKERS as DOUYIN_VISIBLE_RESTRICTION_MARKERS,
    DOUYIN_VISIBLE_RESTRICTION_SOURCE as DOUYIN_VISIBLE_RESTRICTION_SOURCE,
    INDEX_COLLECTION_SOURCES as INDEX_COLLECTION_SOURCES,
    _ALLOWED_COVERAGE_FIELDS as _ALLOWED_COVERAGE_FIELDS,
    _PROFILE_OVERLAY_FIELD_KEYS as _PROFILE_OVERLAY_FIELD_KEYS,
    _build_sample_boundary as _build_sample_boundary,
    _clean_coverage_fields as _clean_coverage_fields,
    _compute_monthly_seasonality as _compute_monthly_seasonality,
    _empty_cadence_summary as _empty_cadence_summary,
    _is_coherent_exhaustive_claim as _is_coherent_exhaustive_claim,
    _validate_profile_overlay as _validate_profile_overlay,
    _validated_collection_coverage as _validated_collection_coverage,
    apply_cadence_scope as apply_cadence_scope,
    compute_cadence as compute_cadence,
    restrict_nonexhaustive_index_cadence as restrict_nonexhaustive_index_cadence,
)
from analysis._evidence_builders import (
    _CLASSIFICATION_OPTIONAL_FIELDS as _CLASSIFICATION_OPTIONAL_FIELDS,
    _CLASSIFICATION_REQUIRED_FIELDS as _CLASSIFICATION_REQUIRED_FIELDS,
    _DURATION_BUCKETS as _DURATION_BUCKETS,
    _HIGH_LOW_FEATURE_FIELDS as _HIGH_LOW_FEATURE_FIELDS,
    _TAX_FORMAT_ORDER as _TAX_FORMAT_ORDER,
    _classification_breakdown_is_coherent as _classification_breakdown_is_coherent,
    _dimension_performance_rows as _dimension_performance_rows,
    _duration_bucket as _duration_bucket,
    _empty_performance_groups as _empty_performance_groups,
    _empty_topic_format_matrix as _empty_topic_format_matrix,
    _feature_comparison as _feature_comparison,
    _feature_contract_is_coherent as _feature_contract_is_coherent,
    _feature_sort_key as _feature_sort_key,
    _feature_values as _feature_values,
    _metric_values_by_post_id as _metric_values_by_post_id,
    _public_opening_evidence as _public_opening_evidence,
    _public_originality as _public_originality,
    _public_series_name as _public_series_name,
    _rate_matches as _rate_matches,
    apply_taxonomy as apply_taxonomy,
    build_post_records as build_post_records,
    build_taxonomy_input as build_taxonomy_input,
    build_taxonomy_prompt as build_taxonomy_prompt,
    build_taxonomy_result_template as build_taxonomy_result_template,
    classification_contract as classification_contract,
    compute_classification_breakdown as compute_classification_breakdown,
    compute_high_low_feature_comparison as compute_high_low_feature_comparison,
    validate_classification_results as validate_classification_results,
    validate_deterministic_analysis_contracts as validate_deterministic_analysis_contracts,
)
from collectors.url_policy import (
    canonical_item_url as canonical_item_url,
    canonical_profile_url as canonical_profile_url,
    sanitize_routing_url as sanitize_routing_url,
)
from task_contract import (
    TAX_FORMAT as _TAX_FORMAT,
    TAX_FUNNEL as _TAX_FUNNEL,
    TAX_HOOK as _TAX_HOOK,
    is_valid_diagnostic_code,
    is_valid_platform_response_code,
)


def die(msg: str) -> None:
    """以非零状态退出并打印清晰错误。"""
    print(msg, file=sys.stderr)
    sys.exit(1)



def load_profile(task_dir: str) -> Dict[str, Any]:
    p = os.path.join(task_dir, "source", "profile.json")
    if not os.path.exists(p):
        die(f"ERROR: 缺少必要输入文件: {p}")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        die(f"ERROR: 解析 profile.json 失败: {p} ({e})")


def load_posts(task_dir: str) -> List[Dict[str, Any]]:
    p = os.path.join(task_dir, "normalized-posts.csv")
    if not os.path.exists(p):
        die(f"ERROR: 缺少必要输入文件: {p}")
    try:
        with open(p, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except (OSError, csv.Error) as e:
        die(f"ERROR: 读取 normalized-posts.csv 失败: {p} ({e})")



def _check_bilibili_normalized_source(task_dir: str, profile: Any) -> None:
    def uid(value: Any) -> Optional[str]:
        if type(value) is int and value > 0:
            return str(value)
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            return value.lstrip("0") or None
        return None

    if not isinstance(profile, dict) or profile.get("platform") != "bilibili":
        return
    expected = uid(profile.get("account_id"))
    if expected is None:
        return
    try:
        coverage = json.loads(
            (Path(task_dir) / "normalized-coverage.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return  # Historical or unbound input remains supported.
    source = coverage.get("profile") if isinstance(coverage, dict) else None
    if not isinstance(source, dict) or source.get("platform") != "bilibili":
        return
    actual = uid(source.get("account_id"))
    if actual is not None and actual != expected:
        raise ValueError("归一化来源的 B 站账号 UID 与当前 profile 不一致")


def load_task_params(task_dir: str, args: argparse.Namespace) -> Dict[str, Any]:
    params: Dict[str, Any] = {}
    for name in ("task.json", "task-params.json", "source/task.json"):
        p = os.path.join(task_dir, name)
        if os.path.exists(p):
            try:
                with open(p, encoding="utf-8") as f:
                    params.update(json.load(f))
            except (json.JSONDecodeError, OSError):
                pass
            break
    for attr in (
        "analysis_goal",
        "requested_limit",
        "date_from",
        "date_to",
        "task_id",
        "platform",
    ):
        val = getattr(args, attr, None)
        if val is not None:
            params[attr] = val
    return params


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------

def _stat_summary_bullet(st: Dict[str, Any]) -> str:
    return (
        f"- count={st['count']}, median={st['median']}, p25={st['p25']}, p75={st['p75']},"
        f" min={st['minimum']}, max={st['maximum']}, missing_rate={st['missing_rate']}"
    )


def _append_performance_group_lines(
    lines: List[str], header: str, items: List[Dict[str, Any]]
) -> None:
    lines.append(header)
    for it in items:
        target = it.get("post_url") or it.get("evidence_url") or "无单条作品链接"
        label = "作品链接" if it.get("item_url_known") else "证据锚点"
        lines.append(f"  - #{it['rank']} {it['post_id']} — {it['reason']} ({label}: {target})")


def generate_report(
    meta: Dict[str, Any],
    sample_boundary: Dict[str, Any],
    cadence: Dict[str, Any],
    metric_summary: Dict[str, Any],
    engagement: Dict[str, Any],
    high_performance: Any,
    low_performance: Any,
    main_metric: str,
    metric_note: Optional[str] = None,
) -> str:
    L: List[str] = []
    classification_status = meta.get("classification_status") or "pending-model"
    classification_version = meta.get("classification_version")
    classification_coverage = meta.get("classification_coverage") or {}
    classification_version_label = (
        "null" if classification_version is None else str(classification_version)
    )
    coverage_total = classification_coverage.get("total_count")
    coverage_classified = classification_coverage.get("classified_count")
    coverage_rate = classification_coverage.get("rate")
    coverage_rate_label = "null" if coverage_rate is None else str(coverage_rate)
    collection_source = meta.get("collection_source")
    authorized_source = collection_source == AUTHORIZED_DOUYIN_SOURCE
    L.extend([
        (
            "# 账号内容分析报告(账号本人授权 OpenAPI 公开证据)"
            if authorized_source
            else "# 账号内容分析报告(公开页面快照)"
        ),
        "",
        (
            "> 本报告基于账号本人授权 OpenAPI 返回的公开来源证据生成,"
            if authorized_source
            else "> 本报告基于无需登录即可查看的公开页面数据生成,代表公开页面快照,"
        ),
        "> **不代表账号后台真实曝光、触达、完播或转化**。",
        "> 分类字段(topic/format/funnel_stage/hook_type 等)由模型在运行时填充,",
        (
            f"> 当前状态:{classification_status};"
            f"classification_version = {classification_version_label};"
            f"覆盖 {coverage_classified}/{coverage_total}(比例 {coverage_rate_label})。"
        ),
    ])
    if collection_source:
        L.append(
            f"> 采集状态:{meta.get('task_status') or '未知'};停止原因:"
            f"{meta.get('stop_reason') or 'null'};来源:{collection_source}。"
        )
    if collection_source in INDEX_COLLECTION_SOURCES:
        L.append(
            "> 本批数据是非穷尽的公开索引快照，不是实时完整作品列表；"
            "搜索索引的 idx-* 为本地记录键。"
        )
    elif authorized_source:
        L.append(
            "> 本批数据来自账号本人授权 OpenAPI 公热视频列表；"
            "覆盖账本已观察到官方末页，对该授权接口返回集合为穷尽遍历。"
            if meta.get("evidence_is_exhaustive") is True
            else "> 本批数据来自账号本人授权 OpenAPI 公热视频列表；尚未观察到官方末页，当前结果非穷尽。"
        )
    tr = sample_boundary["time_range"]
    L.extend([
        "",
        "## 样本边界(报告必填,见 §2)",
        "",
        f"- 请求数量(requested):{sample_boundary['requested']}"
        + (" (由实际采集数量推导)" if sample_boundary.get("requested_is_derived") else ""),
        f"- 实际采集数量(collected):{sample_boundary['collected']}",
        f"- 有效数量(valid):{sample_boundary['valid']}",
        f"- 缺失内容数量(missing,FAILED/DELETED):{sample_boundary['missing']}",
        f"- 受限内容数量(restricted):{sample_boundary['restricted']}",
        f"- 被排除标记内容数量(excluded_flagged,置顶/转载/投放):{sample_boundary['excluded_flagged']}",
        f"- 时间范围:任务 {tr['task_date_from']} ~ {tr['task_date_to']};"
        f" 有效内容 {tr['content_earliest']} ~ {tr['content_latest']}",
        "",
        "### 指标字段覆盖率(有效样本中非 null 比例)",
        "",
        "| 字段 | 覆盖率 |",
        "|---|---|",
        *(
            f"| {m} | {cov if cov is not None else 'N/A'} |"
            for m, cov in sample_boundary["field_coverage"].items()
        ),
        "",
        "## 发布节奏(§3)",
        "",
        f"- 总发布数量:{cadence['total_posts']}",
        f"- 活跃发布日数:{cadence['coverage_days']}",
        f"- 覆盖周数:{cadence['coverage_weeks']}(不小于 1)",
        f"- 周均发布量:{cadence['weekly_avg']}",
        f"- 发布间隔中位数:{cadence['median_interval_hours']} 小时",
        f"- 最长断更时间:{cadence['longest_gap_hours']} 小时",
    ])
    wd = cadence["weekday_distribution"]
    L.append("- 星期分布:" + ", ".join(f"{WEEKDAY_NAMES[int(k)]}={v}" for k, v in wd.items()))
    wwe = cadence["weekday_weekend"]
    L.append(
        f"- 工作日/周末:工作日 {wwe['weekday_count']}({wwe['weekday_pct']}),"
        f" 周末 {wwe['weekend_count']}({wwe['weekend_pct']})"
    )
    md_dist = cadence.get("monthly_distribution") or {}
    if md_dist:
        L.append("- 月度发布分布:" + ", ".join(f"{k}={v}" for k, v in md_dist.items()))
    si = cadence.get("seasonal_intensity")
    if si is not None:
        L.append(f"- 季节性强度(月变异系数):{si}")
        L.append(f"- 寒暑假月份(1/2/7/8)发布占比:{cadence.get('break_month_share')}")
        if cadence.get("seasonal_note"):
            L.append(f"- 季节性提示:{cadence['seasonal_note']}")
    if cadence.get("note"):
        L.append(f"- 节奏边界:{cadence['note']}")
    L.extend([
        "",
        "## 公开表现指标(§4)",
        "",
        "| 指标 | count | median | p25 | p75 | min | max | missing_rate | 可见 |",
        "|---|---|---|---|---|---|---|---|---|",
        *(
            f"| {m} | {st['count']} | {st['median']} | {st['p25']} | {st['p75']} |"
            f" {st['minimum']} | {st['maximum']} | {st['missing_rate']} | {st['visible']} |"
            for m, st in metric_summary.items()
        ),
        "",
        "**指标散布比（IQR / 中位数，越高越离散）**",
        "",
        "| 指标 | IQR | 散布比 |",
        "|---|---|---|",
        *(
            f"| {m} | {st.get('iqr')} | {st.get('dispersion_ratio')} |"
            for m, st in metric_summary.items()
        ),
        "",
        "> 相对中位数表现(relative_performance = post_metric / metric_median)见 analysis.json 各 post 记录;"
        " metric_median 为 0/null 时该条该指标置 null。",
        "",
        "## 互动率(分母透明,§4)",
        "",
        "### 基于播放的互动率 (likes+comments+favorites+shares)/views",
        _stat_summary_bullet(engagement["view_based_engagement_rate"]),
        "### 基于粉丝的互动比 (likes+comments+favorites+shares)/followers",
        f"- followers={engagement['followers']}",
        _stat_summary_bullet(engagement["follower_based_engagement_ratio"]),
    ])
    for key, heading in (
        ("deep_approval_rate", "### 深度认可率 (coins+favorites)/views"),
        ("community_discussion_rate", "### 社群讨论率 (comments+danmaku)/views"),
    ):
        stat_block = engagement.get(key) or {}
        if stat_block:
            L.append(heading)
            L.append(_stat_summary_bullet(stat_block))
    L.extend([
        "",
        "## 高低表现内容(§6)",
        "",
        f"- 主排序指标(main_sort_metric):{main_metric}",
    ])
    if metric_note:
        L.append(f"- 主指标说明(§6.1 安全约束):{metric_note}")
    if high_performance == "INSUFFICIENT_SAMPLE":
        L.append(
            f"- **INSUFFICIENT_SAMPLE**:有效样本不足 {MIN_SAMPLE_FOR_HIGH_LOW} 条,"
            "不输出高低表现组,不补造结论。"
        )
    else:
        _append_performance_group_lines(L, f"- 高表现组(每组 {len(high_performance)} 条):", high_performance)
        _append_performance_group_lines(L, "- 低表现组:", low_performance)
        L.append("> 高低表现仅描述样本中事实性差异,不宣称因果关系(§6.4)。")
    L.extend([
        "",
        "## 模型分类状态(§5)",
        "",
        f"- classification_status = {classification_status}",
        f"- classification_version = {classification_version_label}",
        f"- classification_coverage = {coverage_classified}/{coverage_total} (rate={coverage_rate_label})",
    ])
    if classification_status == "completed":
        L.append("- 所有有效内容已通过父作品、字段类型、枚举与覆盖校验。")
    elif classification_status == "partial-model":
        L.append("- 仅 classification_version = llm-1 的内容计为已分类;其余分类槽位保持 null,analysis_labels 保持 []。")
    else:
        L.append("- 每条有效内容的分类槽位保持 null,analysis_labels 保持 [],等待模型填充。")
    L.extend(["- 确定性指标不写入分类结构。", ""])
    return "\n".join(L)


# ---------------------------------------------------------------------------
# 主流程与契约核验
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AnalysisResult:
    analysis: Dict[str, Any]
    taxonomy_prompt: Optional[str] = None
    business_insights_prompt: Optional[str] = None
    comment_insights_prompt: Optional[str] = None



def analyze_in_memory(
    profile: Dict[str, Any],
    normalized_rows: List[Dict[str, Any]],
    task_params: Dict[str, Any],
    *,
    classification_results: Any = None,
    with_taxonomy_prompt: bool = False,
    business_insight_results: Any = None,
    with_business_insights: bool = False,
    collection_commit_sha256: Optional[str] = None,
    classification_results_sha256: Optional[str] = None,
    comments_payload: bytes | None = None,
    comment_insight_results: Any = None,
    with_comment_insights: bool = False,
    comment_insight_results_sha256: Optional[str] = None,
) -> AnalysisResult:
    """Build analysis from verified values without filesystem side effects."""
    if not isinstance(profile, dict):
        raise ValueError("profile must be an object")
    if not isinstance(normalized_rows, list) or not all(
        isinstance(row, dict) for row in normalized_rows
    ):
        raise ValueError("normalized rows must be a list of objects")
    if not isinstance(task_params, dict):
        raise ValueError("task parameters must be an object")

    params = dict(task_params)
    diagnostic_code = params.get("diagnostic_code")
    if diagnostic_code is not None and not is_valid_diagnostic_code(diagnostic_code):
        raise ValueError("diagnostic code is invalid")
    platform_response_code = params.get("platform_response_code")
    if platform_response_code is not None and not is_valid_platform_response_code(
        platform_response_code
    ):
        raise ValueError("platform response code is invalid")

    collection_coverage, evidence_is_exhaustive = _validated_collection_coverage(
        params, normalized_count=len(normalized_rows)
    )
    all_posts = build_posts(normalized_rows)
    _, valid, flagged, missing, restricted = split_samples(all_posts)
    valid = filter_task_date_window(valid, params.get("date_from"), params.get("date_to"))
    platform = profile.get("platform") or params.get("platform")

    comment_insight_required = with_comment_insights or comment_insight_results is not None
    comment_analysis = analyze_comments_in_memory(
        valid,
        params,
        platform=platform,
        comments_payload=comments_payload,
        comment_insight_results=comment_insight_results,
        with_comment_insights=with_comment_insights,
        comment_insight_results_sha256=comment_insight_results_sha256,
    )
    comment_semantic = comment_analysis.get("semantic") or {}
    comment_insights_prompt = (
        build_comment_insights_prompt(valid, platform=platform, comments_payload=comments_payload)
        if with_comment_insights and comment_insight_results is None
        else None
    )

    cadence = compute_cadence(valid)
    if params.get("collection_source") in INDEX_COLLECTION_SOURCES and evidence_is_exhaustive is False:
        cadence = restrict_nonexhaustive_index_cadence(cadence)
    cadence = apply_cadence_scope(cadence, params, evidence_is_exhaustive)
    metric_summary = compute_metric_summary(valid, profile)
    medians = compute_medians(valid)
    followers = parse_int(profile.get("followers"))
    engagement = compute_engagement(valid, profile)

    main_metric, metric_note = choose_main_metric(params.get("analysis_goal"), valid)
    high_performance, low_performance, performance_meta, evidence_coverage, core_insights = (
        _build_performance_summary(valid, main_metric, metric_note)
    )
    performance_axes = compute_performance_axes(valid)
    sample_boundary = _build_sample_boundary(all_posts, valid, flagged, missing, restricted, params)

    post_records = build_post_records(valid, medians, followers)
    taxonomy_applied = classification_results is not None
    if taxonomy_applied:
        classification_results = validate_classification_results(post_records, classification_results)
        post_records = apply_taxonomy(post_records, classification_results)
    classification = classification_contract(post_records)
    classification_breakdown = compute_classification_breakdown(
        post_records, valid, main_metric, classification
    )
    high_low_feature_comparison = compute_high_low_feature_comparison(
        post_records, high_performance, low_performance, performance_meta, classification
    )
    validate_deterministic_analysis_contracts(
        classification_breakdown,
        high_low_feature_comparison,
        classification,
        performance_meta,
        high_performance,
        low_performance,
    )

    business_insight_required = with_business_insights or business_insight_results is not None
    if business_insight_results is not None:
        business_insights = validate_business_insight_results(
            post_records,
            high_performance,
            low_performance,
            classification,
            business_insight_results,
            collection_commit_sha256=collection_commit_sha256,
            classification_results_sha256=classification_results_sha256,
        )
    else:
        business_insights = _empty_business_insights(
            "pending-model" if business_insight_required else "not-requested",
            business_insight_required,
        )

    taxonomy_prompt = build_taxonomy_prompt(valid, followers) if with_taxonomy_prompt else None
    business_insights_prompt = (
        build_business_insights_prompt(
            profile,
            post_records,
            high_performance,
            low_performance,
            collection_commit_sha256,
            classification_results_sha256,
        )
        if with_business_insights and business_insight_results is None
        else None
    )
    classification_note = (
        "确定性指标由脚本计算;语义分类结果已完成严格父作品、字段类型、"
        "枚举与覆盖校验(classification_version='llm-1')。"
        if taxonomy_applied
        else (
            "确定性指标由脚本计算;topic/format/funnel_stage/hook_type/series_name/"
            "is_original/has_product_placement 等分类字段由模型在运行时填充"
            "(classification_status='pending-model', classification_version=null),"
            "本脚本仅准备结构。"
        )
    )
    profile_overlay = _validate_profile_overlay(params.get("profile_overlay"))

    lifecycle_fields = {
        **copy.deepcopy(classification),
        "business_insight_required": business_insight_required,
        "business_insight_status": business_insights["status"],
        "business_insight_version": business_insights["model_version"],
        "comment_insight_required": comment_insight_required,
        "comment_insight_status": comment_semantic.get("status"),
        "comment_insight_version": comment_semantic.get("model_version"),
    }
    meta = {
        "task_id": params.get("task_id"),
        "platform": platform,
        "profile_url": profile.get("profile_url"),
        "account_name": profile.get("account_name"),
        "requested_limit": params.get("requested_limit"),
        "date_from": params.get("date_from"),
        "date_to": params.get("date_to"),
        "analysis_goal": params.get("analysis_goal"),
        "include_comments": params.get("include_comments"),
        "task_status": params.get("task_status"),
        "stop_reason": params.get("stop_reason"),
        "diagnostic_code": diagnostic_code,
        "platform_response_code": platform_response_code,
        "collection_source": params.get("collection_source"),
        "source_kind": params.get("source_kind"),
        "source_url": params.get("source_url"),
        "snapshot_crawled_at": params.get("snapshot_crawled_at"),
        "snapshot_age_label": params.get("snapshot_age_label"),
        "evidence_is_exhaustive": evidence_is_exhaustive,
        "collection_coverage": collection_coverage,
        "profile_overlay": profile_overlay,
        "main_sort_metric": main_metric,
        **copy.deepcopy(lifecycle_fields),
        "note": classification_note,
    }
    if with_taxonomy_prompt or taxonomy_applied:
        meta["llm_taxonomy"] = {
            "enabled": True,
            "prompt_file": "taxonomy-prompt.md" if with_taxonomy_prompt else None,
            "backfilled": taxonomy_applied,
        }

    analysis = {
        "meta": meta,
        "sample_boundary": sample_boundary,
        "publish_cadence": cadence,
        "metric_summary": metric_summary,
        "engagement": engagement,
        "high_performance": high_performance,
        "low_performance": low_performance,
        "performance_meta": performance_meta,
        "performance_axes": performance_axes,
        "evidence_coverage": copy.deepcopy(evidence_coverage),
        "core_insights": core_insights,
        "comment_analysis": comment_analysis,
        "classification_breakdown": classification_breakdown,
        "high_low_feature_comparison": high_low_feature_comparison,
        "business_insights": business_insights,
        "posts": post_records,
        **copy.deepcopy(lifecycle_fields),
    }
    return AnalysisResult(
        analysis=analysis,
        taxonomy_prompt=taxonomy_prompt,
        business_insights_prompt=business_insights_prompt,
        comment_insights_prompt=comment_insights_prompt,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="确定性账号内容分析 + 模型分类槽位准备")
    parser.add_argument("--input", required=True, help="任务目录(含 normalized-posts.csv 与 source/profile.json)")
    parser.add_argument("--analysis-goal", default=None, help="分析目的(用于 §6 主排序指标选择)")
    parser.add_argument("--requested-limit", type=int, default=None, help="请求采集数量上限")
    parser.add_argument("--date-from", default=None, help="采集起始时间 ISO 8601")
    parser.add_argument("--date-to", default=None, help="采集结束时间 ISO 8601")
    parser.add_argument("--task-id", default=None, help="任务 ID")
    parser.add_argument("--platform", default=None, help="平台标识")
    parser.add_argument(
        "--with-llm-tax",
        action="store_true",
        help="生成 LLM 分类标注 Prompt 模版(taxonomy-prompt.md)；仅做语义标注，不调用模型",
    )
    parser.add_argument(
        "--llm-tax-results",
        default=None,
        help="LLM 返回的分类结果 JSON 路径，回填进分类槽位(classification_version=llm-1)",
    )
    args = parser.parse_args(argv)

    task_dir = args.input
    if not os.path.isdir(task_dir):
        print(f"ERROR: 任务目录不存在: {task_dir}", file=sys.stderr)
        return 2
    try:
        reject_sealed_workspace(task_dir)
    except WorkspaceError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    profile = load_profile(task_dir)
    try:
        _check_bilibili_normalized_source(task_dir, profile)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    normalized_rows = load_posts(task_dir)
    task_params = load_task_params(task_dir, args)
    comments_payload: bytes | None = None
    comments_path = os.path.join(task_dir, "source", "comments.jsonl")
    if os.path.exists(comments_path):
        try:
            with open(comments_path, "rb") as fh:
                comments_payload = fh.read()
        except OSError as e:
            print(f"ERROR: 评论证据读取失败: {e}", file=sys.stderr)
            return 2
    classification_results: Any = None
    if args.llm_tax_results:
        try:
            with open(args.llm_tax_results, encoding="utf-8") as fh:
                classification_results = json.load(fh)
        except (OSError, json.JSONDecodeError) as e:
            print(f"ERROR: 分类结果读取失败: {e}", file=sys.stderr)
            return 2

    try:
        result = analyze_in_memory(
            profile,
            normalized_rows,
            task_params,
            classification_results=classification_results,
            with_taxonomy_prompt=args.with_llm_tax,
            comments_payload=comments_payload,
        )
    except (TypeError, ValueError) as e:
        print(f"ERROR: 分析输入校验失败: {e}", file=sys.stderr)
        return 2

    analysis = result.analysis
    meta = analysis["meta"]
    sample_boundary = analysis["sample_boundary"]
    cadence = analysis["publish_cadence"]
    metric_summary = analysis["metric_summary"]
    engagement = analysis["engagement"]
    high_performance = analysis["high_performance"]
    low_performance = analysis["low_performance"]
    main_metric = meta["main_sort_metric"]
    metric_note = (analysis.get("performance_meta") or {}).get("metric_note")

    if metric_note:
        print(f"NOTE: 主排序指标回退/跳过 -> {metric_note}", file=sys.stderr)
    if classification_results is not None:
        print(f"OK: 已回填 LLM 分类结果 -> {args.llm_tax_results}", file=sys.stderr)
    if result.taxonomy_prompt is not None:
        prompt_path = os.path.join(task_dir, "taxonomy-prompt.md")
        with open(prompt_path, "w", encoding="utf-8") as fh:
            fh.write(result.taxonomy_prompt)
        print(f"OK: LLM 分类 Prompt 已生成 -> {prompt_path}", file=sys.stderr)

    out_json = os.path.join(task_dir, "analysis.json")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(analysis, f, ensure_ascii=False, indent=2)

    report = generate_report(
        meta, sample_boundary, cadence, metric_summary,
        engagement, high_performance, low_performance, main_metric, metric_note,
    )
    out_md = os.path.join(task_dir, "account-analysis-report.md")
    with open(out_md, "w", encoding="utf-8") as f:
        f.write(report)

    print(f"OK: 分析完成 -> {out_json}")
    print(f"OK: 报告完成 -> {out_md}")
    print(
        f"     有效样本={sample_boundary['valid']}, 主排序指标={main_metric}, "
        f"高低表现={analysis['performance_meta']['status']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
