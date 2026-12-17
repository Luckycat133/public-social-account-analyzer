"""Publish cadence, seasonality, collection coverage auditing, and sample boundary builders."""
from __future__ import annotations

import copy
import math
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from analysis._metrics import (
    _is_finite_number,
    _is_nonnegative_int,
    _known_published_at,
    collection_status_counts,
    format_published_at_for_boundary,
)
from analysis.numeric import percentile, rnd
from collectors._constants import (
    BILIBILI_DYNAMIC_STATUSES,
    BILIBILI_REGULAR_SOURCES,
    COLLECTION_COVERAGE_BROWSER_SOURCES,
    COLLECTION_COVERAGE_STOP_CONDITIONS,
    DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS,
    DOUYIN_BROWSER_VISIBLE_RESTRICTION_SOURCE,
    PUBLIC_ALL_HARD_MAX_ITEMS,
    PUBLIC_ALL_HARD_MAX_SCROLLS,
    PUBLIC_ALL_HARD_MAX_SECONDS,
)
from field_coverage import compute_field_coverage

_PROFILE_OVERLAY_FIELD_KEYS = frozenset({
    "account_id",
    "account_name",
    "bio",
    "verified",
    "followers",
    "post_count",
    "level",
    "platform_metrics.douyin_id",
    "platform_metrics.latest_post_at",
    "platform_metrics.sec_uid",
    "platform_metrics.total_likes",
    "platform_metrics.uid",
    "platform_metrics.unique_id",
})

INDEX_COLLECTION_SOURCES = frozenset({
    "douyin_jingxuan",
    "douyin_search_index",
})
AUTHORIZED_DOUYIN_SOURCE = "douyin_openapi_token_owner"
COLLECTION_COVERAGE_BOOL_FIELDS = frozenset({
    "requested_all",
    "is_exhaustive",
    "terminal_page_observed",
    "range_filter_applied",
    "range_no_match",
    "browser_fallback_requested",
    "browser_fallback_launched",
    "page_context_fallback_used",
})
COLLECTION_COVERAGE_COUNT_FIELDS = frozenset({
    "max_items",
    "observed_page_count",
    "observed_post_count",
    "cursor_fingerprint_count",
    "repeated_cursor_count",
    "zero_new_page_count",
    "range_match_count",
    "unknown_date_count",
    "scroll_rounds",
    "max_scrolls",
    "regular_observed_count",
    "dynamic_observed_count",
    "page_context_request_count",
})
DOUYIN_VISIBLE_RESTRICTION_SOURCE = DOUYIN_BROWSER_VISIBLE_RESTRICTION_SOURCE
DOUYIN_VISIBLE_RESTRICTION_MARKERS = dict(DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS)
COLLECTION_COVERAGE_CORE_FIELDS = frozenset({
    "requested_all",
    "is_exhaustive",
    "terminal_page_observed",
    "observed_page_count",
    "observed_post_count",
    "stop_condition",
})
BILIBILI_COVERAGE_STRING_FIELDS = frozenset({
    "regular_source",
    "dynamic_status",
})



def _empty_cadence_summary(total: int) -> Dict[str, Any]:
    return {
        "total_posts": total,
        "coverage_days": 0,
        "coverage_weeks": 0,
        "weekly_avg": None,
        "median_interval_hours": None,
        "longest_gap_hours": None,
        "weekday_distribution": {str(i): 0 for i in range(7)},
        "hour_distribution": {str(i): 0 for i in range(24)},
        "weekday_weekend": {
            "weekday_count": 0,
            "weekend_count": 0,
            "weekday_pct": None,
            "weekend_pct": None,
        },
        "monthly_distribution": {},
        "seasonal_intensity": None,
        "break_month_share": None,
        "seasonal_note": "有效内容均无可确认的发布日期，无法计算季节性/学期指标",
        "interval_unit": "hours",
        "time_precision": {"datetime": 0, "date_only": 0, "unknown": total},
        "note": "有效内容均无可确认的发布日期，无法计算基于时间的节奏指标",
    }


def _compute_monthly_seasonality(
    dates: List[datetime], min_d: datetime, max_d: datetime
) -> Tuple[Dict[str, int], Optional[float], Optional[float], Optional[str]]:
    monthly: Dict[str, int] = {}
    curr_y, curr_m = min_d.year, min_d.month
    end_y, end_m = max_d.year, max_d.month
    while (curr_y < end_y) or (curr_y == end_y and curr_m <= end_m):
        monthly[f"{curr_y}-{curr_m:02d}"] = 0
        curr_m += 1
        if curr_m > 12:
            curr_m = 1
            curr_y += 1
    for d in dates:
        key = f"{d.year}-{d.month:02d}"
        monthly[key] = monthly.get(key, 0) + 1
    monthly_distribution = dict(sorted(
        monthly.items(),
        key=lambda item: (int(item[0].split("-")[0]), int(item[0].split("-")[1])),
    ))

    month_counts = list(monthly_distribution.values())
    seasonal_intensity = None
    if len(month_counts) >= 2:
        mean_m = sum(month_counts) / len(month_counts)
        if mean_m > 0:
            var = sum((x - mean_m) ** 2 for x in month_counts) / (len(month_counts) - 1)
            seasonal_intensity = rnd(math.sqrt(var) / mean_m, 4)

    break_count = sum(
        v for k, v in monthly_distribution.items()
        if int(k.split("-")[1]) in (1, 2, 7, 8)
    )
    break_month_share = rnd(break_count / len(dates), 4) if dates else None
    if seasonal_intensity is None:
        seasonal_note = None
    elif seasonal_intensity >= 1.0:
        seasonal_note = "发布高度集中于少数月份（季节性/断更脉冲明显），节奏结论需谨慎。"
    elif seasonal_intensity >= 0.5:
        seasonal_note = "发布存在中等季节性波动。"
    else:
        seasonal_note = "发布在各月分布较均匀，季节性不明显。"
    return monthly_distribution, seasonal_intensity, break_month_share, seasonal_note


def compute_cadence(valid: List[Dict[str, Any]]) -> Dict[str, Any]:
    dated_posts = [post for post in valid if _known_published_at(post) is not None]
    dates = [post["published_at"] for post in dated_posts]
    total = len(valid)
    if not dates:
        return _empty_cadence_summary(total)

    date_only_count = sum(p.get("published_at_precision") == "date" for p in dated_posts)
    datetime_count = sum(p.get("published_at_precision") == "datetime" for p in dated_posts)
    min_d, max_d = min(dates), max(dates)
    # Coverage uses local calendar dates; hourly gaps still use elapsed time.
    active_dates = {d.date() for d in dates}
    calendar_span_days = (max(active_dates) - min(active_dates)).days
    coverage_weeks = max(math.ceil(calendar_span_days / 7), 1)
    coverage_days = len(active_dates)
    weekly_avg = len(dates) / coverage_weeks if coverage_weeks else None

    sorted_dates = sorted(dates)
    gaps = [
        (sorted_dates[i] - sorted_dates[i - 1]).total_seconds() / 3600.0
        for i in range(1, len(sorted_dates))
    ]
    median_gap = None if date_only_count or not gaps else percentile(sorted(gaps), 0.5)
    longest_gap = None if date_only_count or not gaps else max(gaps)

    wd = {str(i): 0 for i in range(7)}
    for d in dates:
        wd[str(d.weekday())] += 1
    hr = {str(i): 0 for i in range(24)}
    for post in dated_posts:
        if post.get("published_at_precision") == "datetime":
            hr[str(post["published_at"].hour)] += 1

    wd_count = sum(v for k, v in wd.items() if int(k) < 5)
    we_count = sum(v for k, v in wd.items() if int(k) >= 5)
    tot = wd_count + we_count
    monthly_distribution, seasonal_intensity, break_month_share, seasonal_note = (
        _compute_monthly_seasonality(dates, min_d, max_d)
    )

    return {
        "total_posts": total,
        "coverage_days": coverage_days,
        "coverage_weeks": coverage_weeks,
        "weekly_avg": rnd(weekly_avg, 4),
        "median_interval_hours": rnd(median_gap, 2),
        "longest_gap_hours": rnd(longest_gap, 2),
        "weekday_distribution": wd,
        "hour_distribution": hr,
        "weekday_weekend": {
            "weekday_count": wd_count,
            "weekend_count": we_count,
            "weekday_pct": rnd(wd_count / tot, 4) if tot else None,
            "weekend_pct": rnd(we_count / tot, 4) if tot else None,
        },
        "monthly_distribution": monthly_distribution,
        "seasonal_intensity": seasonal_intensity,
        "break_month_share": break_month_share,
        "seasonal_note": seasonal_note,
        "interval_unit": "hours",
        "time_precision": {
            "datetime": datetime_count,
            "date_only": date_only_count,
            "unknown": total - len(dates),
        },
        "note": (
            f"{date_only_count} 条仅有日期精度，未计入具体时段分布。"
            if date_only_count
            else None
        ),
    }


def restrict_nonexhaustive_index_cadence(cadence: Dict[str, Any]) -> Dict[str, Any]:
    """Keep sample date counts while suppressing account-level cadence claims."""
    restricted = dict(cadence)
    for field in (
        "weekly_avg",
        "median_interval_hours",
        "longest_gap_hours",
        "seasonal_intensity",
        "break_month_share",
        "seasonal_note",
    ):
        restricted[field] = None
    restricted["cadence_inference_allowed"] = False
    boundary_note = (
        "当前为非穷尽索引样本，仅展示可见作品的日期分布；不计算账号周均发布量、"
        "发布间隔、断更、季节性或排播建议。"
    )
    previous_note = restricted.get("note")
    restricted["note"] = (
        f"{previous_note} {boundary_note}" if previous_note else boundary_note
    )
    return restricted


def apply_cadence_scope(
    cadence: Dict[str, Any],
    params: Dict[str, Any],
    evidence_is_exhaustive: Optional[bool],
) -> Dict[str, Any]:
    """Label the evidence window and gate account-level cadence inference."""
    scoped = dict(cadence)
    has_date_window = bool(params.get("date_from") or params.get("date_to"))
    coverage = params.get("collection_coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    source = params.get("collection_source")
    if evidence_is_exhaustive is True:
        scoped["scope"] = (
            "explicit_date_window_exhaustive" if has_date_window else "exhaustive"
        )
        scoped["cadence_inference_allowed"] = True
        scoped["scope_note"] = (
            "节奏指标基于已验证到达末页的公开作品列表，并按指定日期窗口过滤。"
            if has_date_window
            else "节奏指标基于已验证到达末页的完整公开作品列表。"
        )
        return scoped
    scoped["cadence_inference_allowed"] = False
    if source in INDEX_COLLECTION_SOURCES:
        scoped["scope"] = "index_sample"
        scoped["scope_note"] = (
            "索引证据并非穷尽作品列表；以下仅描述可见样本的日期分布，"
            "不用于推断账号发布频率、发布间隔或排播规律。"
        )
    elif has_date_window:
        scoped["scope"] = "explicit_date_window_sample"
        scoped["scope_note"] = (
            "当前仅取得指定日期窗口内的非穷尽样本；以下描述样本窗口，"
            "不用于推断账号整体发布频率或排播规律。"
        )
    elif coverage.get("requested_all") is True:
        scoped["scope"] = "bounded_complete_attempt_sample"
        scoped["scope_note"] = (
            "完整采集尝试未取得末页完备性证据；以下仅描述已采样本窗口，"
            "不用于推断账号整体发布频率或排播规律。"
        )
    else:
        scoped["scope"] = "latest_n_sample"
        scoped["scope_note"] = (
            "当前为明确条数限制的最新作品样本；以下仅描述样本窗口，"
            "不用于推断账号整体发布频率或排播规律。"
        )
    return scoped



_ALLOWED_COVERAGE_FIELDS = (
    COLLECTION_COVERAGE_BOOL_FIELDS
    | COLLECTION_COVERAGE_COUNT_FIELDS
    | BILIBILI_COVERAGE_STRING_FIELDS
    | {
        "stop_condition",
        "browser_evidence_source",
        "max_seconds",
        "restriction_source",
        "restriction_marker",
    }
)


def _clean_coverage_fields(raw: Dict[str, Any], params: Dict[str, Any]) -> Dict[str, Any]:
    if set(raw) - _ALLOWED_COVERAGE_FIELDS:
        raise ValueError("collection coverage contains unsupported fields")

    clean: Dict[str, Any] = {}
    for key in COLLECTION_COVERAGE_BOOL_FIELDS:
        if key in raw:
            if type(raw[key]) is not bool:
                raise ValueError(f"collection coverage field {key} must be boolean")
            clean[key] = raw[key]

    for key in COLLECTION_COVERAGE_COUNT_FIELDS:
        if key not in raw:
            continue
        value = raw[key]
        if not _is_nonnegative_int(value):
            raise ValueError(
                f"collection coverage field {key} must be a non-negative integer"
            )
        if key == "max_items" and not 1 <= value <= PUBLIC_ALL_HARD_MAX_ITEMS:
            raise ValueError("collection coverage max_items is out of range")
        if key in {"scroll_rounds", "max_scrolls"} and value > PUBLIC_ALL_HARD_MAX_SCROLLS:
            raise ValueError(f"collection coverage {key} is out of range")
        if key == "max_scrolls" and value < 1:
            raise ValueError("collection coverage max_scrolls is out of range")
        clean[key] = value

    bilibili_fields_present = bool(
        set(raw)
        & (
            BILIBILI_COVERAGE_STRING_FIELDS
            | {"regular_observed_count", "dynamic_observed_count"}
        )
    )
    if bilibili_fields_present and params.get("platform") != "bilibili":
        raise ValueError("collection coverage Bilibili fields require platform bilibili")
    if "regular_source" in raw:
        if raw["regular_source"] not in BILIBILI_REGULAR_SOURCES:
            raise ValueError("collection coverage regular_source is invalid")
        clean["regular_source"] = raw["regular_source"]
    if "dynamic_status" in raw:
        if raw["dynamic_status"] not in BILIBILI_DYNAMIC_STATUSES:
            raise ValueError("collection coverage dynamic_status is invalid")
        clean["dynamic_status"] = raw["dynamic_status"]
    if bilibili_fields_present:
        missing_bili = {
            "regular_source",
            "regular_observed_count",
            "dynamic_status",
            "dynamic_observed_count",
        } - clean.keys()
        if missing_bili:
            raise ValueError(
                "collection coverage is missing Bilibili fields: "
                + ", ".join(sorted(missing_bili))
            )

    if "max_seconds" in raw:
        max_seconds = raw["max_seconds"]
        if not _is_finite_number(max_seconds) or not 0 < max_seconds <= PUBLIC_ALL_HARD_MAX_SECONDS:
            raise ValueError("collection coverage max_seconds is out of range")
        clean["max_seconds"] = float(max_seconds)

    if "browser_evidence_source" in raw:
        if raw["browser_evidence_source"] not in COLLECTION_COVERAGE_BROWSER_SOURCES:
            raise ValueError("collection coverage browser_evidence_source is invalid")
        clean["browser_evidence_source"] = raw["browser_evidence_source"]

    restriction_source = raw.get("restriction_source")
    restriction_marker = raw.get("restriction_marker")
    if (restriction_source is None) != (restriction_marker is None):
        raise ValueError("collection coverage visible restriction audit is incomplete")
    if restriction_source is not None:
        expected_marker = DOUYIN_VISIBLE_RESTRICTION_MARKERS.get(params.get("stop_reason"))
        if (
            params.get("platform") != "douyin"
            or restriction_source != DOUYIN_VISIBLE_RESTRICTION_SOURCE
            or restriction_marker != expected_marker
        ):
            raise ValueError("collection coverage visible restriction audit is invalid")
        clean["restriction_source"] = restriction_source
        clean["restriction_marker"] = restriction_marker

    if "stop_condition" in raw:
        stop_condition = raw["stop_condition"]
        if type(stop_condition) is not str or stop_condition not in COLLECTION_COVERAGE_STOP_CONDITIONS:
            raise ValueError("collection coverage stop_condition is invalid")
        clean["stop_condition"] = stop_condition
    return clean


def _is_coherent_exhaustive_claim(
    clean: Dict[str, Any], params: Dict[str, Any], normalized_count: int
) -> bool:
    source = params.get("collection_source")
    if not (
        params.get("platform") == "douyin"
        and (source == AUTHORIZED_DOUYIN_SOURCE or source is None)
        and clean.get("terminal_page_observed") is True
        and clean.get("stop_condition") == "terminal_page"
        and params.get("task_status") == "COMPLETED"
        and params.get("stop_reason") is None
        and clean.get("observed_page_count", 0) > 0
    ):
        return False

    collected_count = params.get("collected_count")
    if type(collected_count) is not int or collected_count != normalized_count:
        return False

    if source == AUTHORIZED_DOUYIN_SOURCE:
        requested_limit = params.get("requested_limit")
        valid_request_range = (
            requested_limit is None
            if clean.get("requested_all") is True
            else (type(requested_limit) is int and 1 <= requested_limit <= 100)
        )
        return valid_request_range and clean.get("observed_post_count") == normalized_count

    observed_post_count = clean.get("observed_post_count")
    if params.get("incremental") is True:
        existing_count = params.get("existing_count")
        new_count = params.get("new_count")
        count_matches = (
            _is_nonnegative_int(existing_count)
            and _is_nonnegative_int(new_count)
            and collected_count == existing_count + new_count
            and observed_post_count >= new_count
        )
    elif clean.get("range_filter_applied") is True:
        range_match_count = clean.get("range_match_count")
        count_matches = (
            type(range_match_count) is int
            and range_match_count == normalized_count
            and observed_post_count >= range_match_count
        )
    else:
        count_matches = observed_post_count == normalized_count

    return (
        clean.get("requested_all") is True
        and type(clean.get("max_items")) is int
        and params.get("requested_limit") == clean.get("max_items")
        and count_matches
    )


def _validated_collection_coverage(
    params: Dict[str, Any],
    *,
    normalized_count: int,
) -> Tuple[Dict[str, Any], Optional[bool]]:
    """Whitelist and bind untrusted task coverage before deriving claims."""
    raw_root_evidence = params.get("evidence_is_exhaustive")
    if raw_root_evidence is not None and type(raw_root_evidence) is not bool:
        raise ValueError("collection coverage evidence flag is invalid")

    source = params.get("collection_source")
    if "collection_coverage" not in params:
        if raw_root_evidence is True:
            raise ValueError("collection coverage cannot prove exhaustive evidence")
        return {}, (False if source in INDEX_COLLECTION_SOURCES else raw_root_evidence)

    raw = params.get("collection_coverage")
    if not isinstance(raw, dict):
        raise ValueError("collection coverage must be an object")
    if not raw:
        if raw_root_evidence is True:
            raise ValueError("collection coverage cannot prove exhaustive evidence")
        if source == AUTHORIZED_DOUYIN_SOURCE:
            raise ValueError("collection coverage is required for authorized source")
        return {}, (False if source in INDEX_COLLECTION_SOURCES else raw_root_evidence)

    clean = _clean_coverage_fields(raw, params)
    if source == AUTHORIZED_DOUYIN_SOURCE or clean.get("is_exhaustive") is True:
        missing = COLLECTION_COVERAGE_CORE_FIELDS - clean.keys()
        if missing:
            raise ValueError(
                "collection coverage is missing core fields: " + ", ".join(sorted(missing))
            )

    is_exhaustive = clean.get("is_exhaustive")
    if is_exhaustive is True:
        if not _is_coherent_exhaustive_claim(clean, params, normalized_count):
            raise ValueError("collection coverage has a false exhaustive claim")
        if raw_root_evidence is False:
            raise ValueError("collection coverage evidence flags conflict")
        evidence_is_exhaustive: Optional[bool] = True
    else:
        if raw_root_evidence is True:
            raise ValueError("collection coverage cannot prove exhaustive evidence")
        evidence_is_exhaustive = False if is_exhaustive is False else raw_root_evidence

    if source in INDEX_COLLECTION_SOURCES:
        if evidence_is_exhaustive is True:
            raise ValueError("index collection coverage cannot be exhaustive")
        evidence_is_exhaustive = False

    return clean, evidence_is_exhaustive


def _validate_profile_overlay(profile_overlay: Any) -> Optional[Dict[str, Any]]:
    if profile_overlay is None:
        return None
    if not isinstance(profile_overlay, dict):
        raise ValueError("profile overlay contract is invalid")
    field_sources = profile_overlay.get("field_sources")
    collected_at = profile_overlay.get("collected_at")
    source_task_id = profile_overlay.get("source_task_id")
    try:
        collected_datetime = datetime.fromisoformat(str(collected_at))
    except ValueError as exc:
        raise ValueError("profile overlay contract is invalid") from exc
    if not (
        set(profile_overlay) == {
            "source_format",
            "source_commit_sha256",
            "source_task_id",
            "collected_at",
            "field_sources",
        }
        and profile_overlay.get("source_format")
        == "public-social-account-analyzer/immutable-workspace-v1"
        and isinstance(profile_overlay.get("source_commit_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", profile_overlay["source_commit_sha256"])
        and isinstance(source_task_id, str)
        and bool(source_task_id)
        and len(source_task_id) <= 200
        and not any(ord(char) < 32 for char in source_task_id)
        and collected_datetime.tzinfo is not None
        and isinstance(field_sources, dict)
        and set(field_sources) == _PROFILE_OVERLAY_FIELD_KEYS
        and set(field_sources.values()) <= {"direct_public_collection", "index_evidence"}
    ):
        raise ValueError("profile overlay contract is invalid")
    return copy.deepcopy(profile_overlay)



def _build_sample_boundary(
    all_posts: List[Dict[str, Any]],
    valid: List[Dict[str, Any]],
    flagged: List[Dict[str, Any]],
    missing: List[Dict[str, Any]],
    restricted: List[Dict[str, Any]],
    params: Dict[str, Any],
) -> Dict[str, Any]:
    collected = len(all_posts)
    requested = params.get("requested_limit")
    requested_is_derived = requested is None
    if requested_is_derived:
        requested = collected
    dated_posts = [post for post in valid if _known_published_at(post) is not None]
    min_post = min(dated_posts, key=lambda post: post["published_at"]) if dated_posts else None
    max_post = max(dated_posts, key=lambda post: post["published_at"]) if dated_posts else None
    return {
        "requested": requested,
        "requested_is_derived": requested_is_derived,
        "collected": collected,
        "status_counts": collection_status_counts(all_posts),
        "valid": len(valid),
        "time_range": {
            "task_date_from": params.get("date_from"),
            "task_date_to": params.get("date_to"),
            "content_earliest": format_published_at_for_boundary(min_post) if min_post else None,
            "content_latest": format_published_at_for_boundary(max_post) if max_post else None,
        },
        "missing": len(missing),
        "restricted": len(restricted),
        "excluded_flagged": len(flagged),
        "excluded_flagged_post_ids": [
            post.get("post_id") for post in flagged if post.get("post_id")
        ],
        "field_coverage": compute_field_coverage(valid),
    }
