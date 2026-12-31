"""Deterministic metric statistics, engagement ratios, sample splitting, and high/low ranking."""
from __future__ import annotations

import copy
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from analysis.evidence import (
    _empty_evidence_coverage,
    _evidence_coverage,
    _resolve_post_evidence,
)
from analysis.normalize import normalize_collection_status_with_source
from analysis.numeric import percentile, rnd
from csv_contract import parse_hashtag_cell, parse_structured_object_cell
from field_coverage import METRIC_FIELDS as PUBLIC_METRIC_FIELDS

METRIC_FIELDS = list(PUBLIC_METRIC_FIELDS)
VALID_STATUS = {"SUCCESS", "PARTIAL"}  # 参与默认统计的采集状态(§1)
COLLECTION_STATUS_ORDER = (
    "SUCCESS",
    "PARTIAL",
    "FAILED",
    "DELETED",
    "RESTRICTED",
)
FLAG_FIELDS = ["is_pinned", "is_repost", "is_promoted"]
MIN_SAMPLE_FOR_HIGH_LOW = 15
WEEKDAY_NAMES = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]


def _is_finite_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_nonnegative_int(value: Any) -> bool:
    return type(value) is int and value >= 0


# ---------------------------------------------------------------------------
# 解析辅助
# ---------------------------------------------------------------------------

def parse_int(v: Any) -> Optional[int]:
    if v is None:
        return None
    s = str(v).strip()
    if s == "" or s.lower() in ("null", "none", "nan"):
        return None
    try:
        f = float(s)
    except (ValueError, TypeError):
        return None
    return int(f) if math.isfinite(f) else None


def parse_bool(
    v: Any, default: Optional[bool] = None
) -> Optional[bool]:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        if v in (0, 0.0):
            return False
        if v in (1, 1.0):
            return True
        return default
    if v is None:
        return default
    s = str(v).strip().lower()
    if s in ("true", "1", "yes", "y", "t"):
        return True
    if s in ("false", "0", "no", "n", "f"):
        return False
    return default


def parse_hashtags(v: Any) -> List[str]:
    return parse_hashtag_cell(v)


def parse_json_object(v: Any) -> Dict[str, Any]:
    """Read a structured CSV cell or in-memory object without sharing state."""
    return parse_structured_object_cell(v)


def parse_collection_status(v: Any) -> Tuple[str, str]:
    """Return a trusted collection status and its provenance."""
    return normalize_collection_status_with_source(v)


def parse_dt(v: Any) -> Optional[datetime]:
    """解析 ISO 8601 时间;无时区时按平台默认 +08:00 标注(§3)。"""
    if v is None:
        return None
    s = str(v).strip()
    if s == "" or s.lower() in ("null", "none"):
        return None
    s2 = s.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s2)
    except ValueError:
        try:
            dt = datetime.fromisoformat(s2.replace(" ", "T", 1))
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(hours=8)))
    return dt


def _known_published_at(post: Dict[str, Any]) -> Optional[datetime]:
    """Use known publication dates, not compatibility timestamps marked unknown."""
    published_at = post.get("published_at")
    if isinstance(published_at, datetime) and post.get("published_at_precision") != "unknown":
        return published_at
    return None


def format_published_at_for_boundary(post: Dict[str, Any]) -> Optional[str]:
    """Format a known sample-boundary date without inventing midnight precision."""
    published_at = _known_published_at(post)
    if published_at is None:
        return None
    if post.get("published_at_precision") == "date":
        return published_at.date().isoformat()
    return published_at.isoformat()



def build_posts(raw_rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """将 CSV 行映射为统一 Post 结构（见 collection-schema.md §5 / §6）。"""
    posts: List[Dict[str, Any]] = []
    for row in raw_rows:
        collection_status, collection_status_source = normalize_collection_status_with_source(
            row.get("collection_status"), row.get("collection_status_source")
        )
        published_dt = parse_dt(row.get("published_at"))
        precision = row.get("published_at_precision")
        post: Dict[str, Any] = {
            "platform": row.get("platform"),
            "post_id": row.get("post_id"),
            "post_url": row.get("post_url"),
            "published_at": published_dt,
            "content_type": row.get("content_type") or "other",
            "title": row.get("title") or None,
            "text": row.get("text") or None,
            "duration_seconds": parse_int(row.get("duration_seconds")),
            "hashtags": parse_hashtags(row.get("hashtags")),
            "is_pinned": parse_bool(row.get("is_pinned")),
            "is_repost": parse_bool(row.get("is_repost")),
            "is_promoted": parse_bool(row.get("is_promoted")),
            "collection_status": collection_status,
            "collection_status_source": collection_status_source,
            "collected_at": row.get("collected_at") or None,
            "source_url": row.get("source_url") or row.get("post_url"),
            "collection_source": row.get("collection_source") or None,
            "platform_post_id_known": parse_bool(
                row.get("platform_post_id_known"), default=bool(row.get("post_id"))
            ),
            "local_record_key": parse_bool(
                row.get("local_record_key"), default=False
            ),
            "item_url_known": parse_bool(
                row.get("item_url_known"), default=bool(row.get("post_url"))
            ),
            "source_rank": parse_int(row.get("source_rank")),
            "published_at_precision": (
                precision
                if precision in ("datetime", "date", "unknown")
                else ("datetime" if published_dt else "unknown")
            ),
            "platform_metrics": parse_json_object(row.get("platform_metrics")),
            "field_visibility": parse_json_object(row.get("field_visibility")),
        }
        for m in METRIC_FIELDS:
            post[m] = parse_int(row.get(m))
        posts.append(post)
    return posts


# ---------------------------------------------------------------------------
# 采样拆分(§1 分析前置条件)
# ---------------------------------------------------------------------------

def split_samples(
    all_posts: List[Dict[str, Any]],
) -> Tuple[List[Dict], List[Dict], List[Dict], List[Dict], List[Dict]]:
    valid = [
        p for p in all_posts
        if p["collection_status"] in VALID_STATUS
        and not (p["is_pinned"] or p["is_repost"] or p["is_promoted"])
    ]
    flagged = [
        p for p in all_posts
        if (p["is_pinned"] or p["is_repost"] or p["is_promoted"])
        and p["collection_status"] not in ("FAILED", "DELETED", "RESTRICTED")
    ]
    missing = [p for p in all_posts if p["collection_status"] in ("FAILED", "DELETED")]
    restricted = [p for p in all_posts if p["collection_status"] == "RESTRICTED"]
    return all_posts, valid, flagged, missing, restricted


def filter_task_date_window(
    posts: List[Dict[str, Any]],
    date_from: Any,
    date_to: Any,
) -> List[Dict[str, Any]]:
    """Keep only known publication dates inside an explicit task window."""
    if date_from is None and date_to is None:
        return posts
    lower = parse_dt(date_from)
    upper = parse_dt(date_to)
    if date_from is not None and lower is None:
        raise ValueError("date_from is invalid")
    if date_to is not None and upper is None:
        raise ValueError("date_to is invalid")
    if lower is not None and upper is not None and lower > upper:
        raise ValueError("date_from is after date_to")
    return [
        post
        for post in posts
        if (published_at := _known_published_at(post)) is not None
        and (lower is None or published_at >= lower)
        and (upper is None or published_at <= upper)
    ]


def collection_status_counts(all_posts: List[Dict[str, Any]]) -> Dict[str, int]:
    """Count every collected row before flag-based analysis exclusions."""
    counts = {status: 0 for status in COLLECTION_STATUS_ORDER}
    for post in all_posts:
        status = post.get("collection_status")
        if status in counts:
            counts[status] += 1
    return counts



def metric_stats(values_nonnull: List[float], valid_count: int) -> Dict[str, Any]:
    n = len(values_nonnull)
    missing_rate = (valid_count - n) / valid_count if valid_count else None
    if n == 0:
        return {
            "count": 0,
            "median": None,
            "p25": None,
            "p75": None,
            "iqr": None,
            "dispersion_ratio": None,
            "minimum": None,
            "maximum": None,
            "missing_rate": (1.0 if valid_count else None),
        }
    s = sorted(values_nonnull)
    median = percentile(s, 0.5)
    p25 = percentile(s, 0.25)
    p75 = percentile(s, 0.75)
    iqr = (p75 - p25) if (p75 is not None and p25 is not None) else None
    dispersion_ratio = (
        rnd(iqr / median, 4)
        if (median not in (None, 0) and iqr is not None)
        else None
    )
    return {
        "count": n,
        "median": rnd(median, 4),
        "p25": rnd(p25, 4),
        "p75": rnd(p75, 4),
        "iqr": rnd(iqr, 4) if iqr is not None else None,
        "dispersion_ratio": dispersion_ratio,
        "minimum": s[0],
        "maximum": s[-1],
        "missing_rate": rnd(missing_rate, 6),
    }


def compute_metric_summary(valid: List[Dict[str, Any]], profile: Dict[str, Any]) -> Dict[str, Any]:
    fv = profile.get("field_visibility") or {}
    summary: Dict[str, Any] = {}
    valid_count = len(valid)
    for m in METRIC_FIELDS:
        vals = [float(p[m]) for p in valid if p[m] is not None]
        st = metric_stats(vals, valid_count)
        st["visible"] = bool(fv.get(m) in ("visible", "partial", "public") or len(vals) > 0)
        summary[m] = st
    return summary


def compute_medians(valid: List[Dict[str, Any]]) -> Dict[str, Optional[float]]:
    medians: Dict[str, Optional[float]] = {}
    for m in METRIC_FIELDS:
        vals = [float(p[m]) for p in valid if p[m] is not None]
        medians[m] = percentile(sorted(vals), 0.5) if vals else None
    return medians


# ---------------------------------------------------------------------------
# 互动率(§4 分母透明)
# ---------------------------------------------------------------------------

def _is_search_index_post(p: Dict[str, Any]) -> bool:
    return p.get("collection_source") == "douyin_search_index"


def _partial_sum(p: Dict[str, Any], fields: Tuple[str, ...]) -> Optional[float]:
    values = [p.get(field) for field in fields]
    if all(value is None for value in values):
        return None
    return sum(value or 0 for value in values)


def _view_ratio(p: Dict[str, Any], numerator: Optional[float]) -> Optional[float]:
    if _is_search_index_post(p):
        return None
    views = p["views"]
    if views is None or views == 0 or numerator is None:
        return None
    return numerator / views


def engagement_numerator(p: Dict[str, Any]) -> Optional[float]:
    return _partial_sum(p, ("likes", "comments", "favorites", "shares"))


def view_based_rate(p: Dict[str, Any]) -> Optional[float]:
    return _view_ratio(p, engagement_numerator(p))


def follower_based_ratio(p: Dict[str, Any], followers: Optional[int]) -> Optional[float]:
    if _is_search_index_post(p) or followers is None or followers == 0:
        return None
    numerator = engagement_numerator(p)
    return None if numerator is None else numerator / followers


def deep_approval_rate(p: Dict[str, Any]) -> Optional[float]:
    """四分法·深度认可率 = (coins + favorites) / views（§4 扩展，混合口径）。"""
    return _view_ratio(p, _partial_sum(p, ("coins", "favorites")))


def community_discussion_rate(p: Dict[str, Any]) -> Optional[float]:
    """四分法·社群讨论率 = (comments + danmaku) / views（§4 扩展）。"""
    return _view_ratio(p, _partial_sum(p, ("comments", "danmaku")))


def compute_engagement(valid: List[Dict[str, Any]], profile: Dict[str, Any]) -> Dict[str, Any]:
    followers = parse_int(profile.get("followers"))
    vb = [r for p in valid if (r := view_based_rate(p)) is not None]
    fb = [r for p in valid if (r := follower_based_ratio(p, followers)) is not None]
    deep = [r for p in valid if (r := deep_approval_rate(p)) is not None]
    disc = [r for p in valid if (r := community_discussion_rate(p)) is not None]
    valid_count = len(valid)
    return {
        "view_based_engagement_rate": metric_stats(vb, valid_count),
        "follower_based_engagement_ratio": metric_stats(fb, valid_count),
        "deep_approval_rate": metric_stats(deep, valid_count),
        "community_discussion_rate": metric_stats(disc, valid_count),
        "followers": followers,
        "denominator_note": (
            "四分法互动率，分母各自透明、禁止混用(§4):"
            "view_based 以 views 为分母=(likes+comments+favorites+shares)/views;"
            "follower_based 以 followers 为分母=(likes+comments+favorites+shares)/followers;"
            "deep_approval_rate 以 views 为分母=(coins+favorites)/views;"
            "community_discussion_rate 以 views 为分母=(comments+danmaku)/views。"
            "所有比率的对应分子全部为 null 时比率为 null；"
            "至少一项已知时其余 null 按 0 计入。"
            "统一互动率分子 = likes+comments+favorites+shares;coins/danmaku 不并入统一互动率。"
        ),
    }


# ---------------------------------------------------------------------------
# §6 高低表现内容
# ---------------------------------------------------------------------------

def post_metric_value(p: Dict[str, Any], metric: str) -> Optional[float]:
    if metric == "views":
        return p["views"]
    if metric == "engagement_sum":
        return None if _is_search_index_post(p) else engagement_numerator(p)
    if metric == "view_based_engagement_rate":
        return view_based_rate(p)
    if metric in METRIC_FIELDS:
        return p[metric]
    return None


def choose_main_metric(analysis_goal: Optional[str], valid: List[Dict[str, Any]]) -> Tuple[str, Optional[str]]:
    """§6.1 主排序指标选择。"""
    if valid and all(_is_search_index_post(p) for p in valid):
        if any(p.get("likes") is not None for p in valid):
            return (
                "likes",
                "搜索索引只确认了卡片可见点赞数；不把缺失的评论/收藏/分享推算为总互动。",
            )
        return (
            "likes",
            "搜索索引没有可用于高低表现比较的公开指标，保持 likes 为空并跳过该模块。",
        )

    goal = (analysis_goal or "").lower()
    if any(k in goal for k in ("互动", "engagement", "interact")):
        metric = "engagement_sum"
    elif any(k in goal for k in ("awareness", "认知", "曝光", "播放", "浏览", "views", "play", "reach")):
        metric = "views"
    else:
        metric = "view_based_engagement_rate"

    def usable(m: str) -> bool:
        return any(post_metric_value(p, m) is not None for p in valid)

    if usable(metric):
        return metric, None
    for cand in ("view_based_engagement_rate", "engagement_sum", "views"):
        if cand != metric and usable(cand):
            return cand, f"指定指标 {metric} 全为 null,已回退至 {cand}"
    return metric, f"指定指标 {metric} 及所有回退指标均不可用,跳过高低表现"


def _measured_metric_items(
    valid: List[Dict[str, Any]], main_metric: str
) -> List[Tuple[Dict[str, Any], float]]:
    return [
        (post, value)
        for post in valid
        if (value := post_metric_value(post, main_metric)) is not None
    ]


def _main_metric_median(
    measured_items: List[Tuple[Dict[str, Any], float]],
) -> Optional[float]:
    values = sorted(float(value) for _, value in measured_items)
    return percentile(values, 0.5) if values else None


def _high_low_sort_key(
    item: Tuple[Dict[str, Any], float],
) -> Tuple[float, int, int, str, str]:
    post, value = item
    source_rank = post.get("source_rank")
    has_valid_source_rank = type(source_rank) is int and source_rank >= 1
    return (
        -float(value),
        0 if has_valid_source_rank else 1,
        source_rank if has_valid_source_rank else 0,
        str(post.get("post_id") or ""),
        str(post.get("platform") or ""),
    )


def _core_insight(
    insight_id: str,
    kind: str,
    label: str,
    main_metric: str,
    items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    evidence = [
        {
            "post_id": item.get("post_id"),
            "url": item.get("evidence_url"),
            "url_kind": item.get("url_kind"),
            "collected_at": item.get("collected_at"),
            "metrics": copy.deepcopy(item.get("metrics") or {}),
            "rank": item.get("rank"),
            "value": item.get("value"),
        }
        for item in items
    ]
    return {
        "id": insight_id,
        "kind": kind,
        "statement": (
            f"样本中主指标 {main_metric} 的{label}组包含 {len(items)} 条被选记录。"
        ),
        "main_metric": main_metric,
        "evidence": evidence,
    }


def _base_post_evidence_fields(p: Dict[str, Any]) -> Dict[str, Any]:
    evidence = _resolve_post_evidence(p)
    published_at = p.get("published_at")
    if isinstance(published_at, datetime):
        published_at = published_at.isoformat()
    return {
        "platform": p.get("platform"),
        "post_id": p["post_id"],
        "title": p.get("title"),
        "post_url": evidence["post_url"],
        "evidence_url": evidence["evidence_url"],
        "source_url": evidence["source_url"],
        "published_at": published_at,
        "published_at_precision": p.get("published_at_precision", "unknown"),
        "collection_status": p.get("collection_status"),
        "collection_status_source": p.get("collection_status_source"),
        "collected_at": p.get("collected_at"),
        "collection_source": p.get("collection_source"),
        "platform_post_id_known": p.get("platform_post_id_known", bool(p.get("post_id"))),
        "local_record_key": p.get("local_record_key", False),
        "item_url_known": evidence["item_url_known"],
        "source_rank": p.get("source_rank"),
        "metrics": {metric: p.get(metric) for metric in METRIC_FIELDS},
        "duration_seconds": p.get("duration_seconds"),
        "hashtags": list(p.get("hashtags") or []),
        "content_type": p.get("content_type"),
        "is_pinned": p.get("is_pinned"),
        "is_repost": p.get("is_repost"),
        "is_promoted": p.get("is_promoted"),
        "platform_metrics": copy.deepcopy(p.get("platform_metrics") or {}),
        "field_visibility": copy.deepcopy(p.get("field_visibility") or {}),
        "url_kind": evidence["url_kind"],
    }


def _rank_measured_items(
    measured_items: List[Tuple[Dict[str, Any], float]], main_metric: str
) -> Optional[Dict[str, Any]]:
    """Select high/low rows without building main-report-only evidence summaries."""
    n_meas = len(measured_items)
    if n_meas < MIN_SAMPLE_FOR_HIGH_LOW:
        return None

    main_metric_median = _main_metric_median(measured_items)
    items_sorted = sorted(measured_items, key=_high_low_sort_key)
    k = min(max(math.ceil(n_meas * 0.2), 3), n_meas // 2)
    high = items_sorted[:k]
    low = items_sorted[-k:]

    def to_item(t: Tuple[Dict, Optional[float]], rank: int) -> Dict[str, Any]:
        p, v = t
        relative_to_main_median = (
            None
            if main_metric_median in (None, 0) or v is None
            else rnd(float(v) / main_metric_median, 4)
        )
        rounded_val = rnd(v, 6) if v is not None else None
        return {
            **_base_post_evidence_fields(p),
            "value": rounded_val,
            "rank": rank,
            "reason": f"主指标 {main_metric} = {rounded_val if rounded_val is not None else 'null'}",
            "relative_to_main_median": relative_to_main_median,
            "main_metric": main_metric,
        }

    high_items = [to_item(t, i + 1) for i, t in enumerate(high)]
    low_items = [to_item(t, n_meas - k + i + 1) for i, t in enumerate(low)]
    return {
        "high": high_items,
        "low": low_items,
        "group_size": k,
        "measured_count": n_meas,
        "main_metric_median": main_metric_median,
        "main_metric": main_metric,
    }


def _high_low_from_measured(
    measured_items: List[Tuple[Dict[str, Any], float]], main_metric: str
) -> Optional[Dict[str, Any]]:
    ranking = _rank_measured_items(measured_items, main_metric)
    if ranking is None:
        return None
    high_items, low_items = ranking["high"], ranking["low"]
    return {
        **ranking,
        "note": "高低表现仅描述样本中的相关特征,不构成因果结论(§6.4)",
        "evidence_coverage": _evidence_coverage(high_items + low_items),
        "core_insights": [
            _core_insight("performance-high", "high_performance", "高表现", main_metric, high_items),
            _core_insight("performance-low", "low_performance", "低表现", main_metric, low_items),
        ],
    }


def compute_high_low(valid: List[Dict[str, Any]], main_metric: str) -> Optional[Dict[str, Any]]:
    return _high_low_from_measured(_measured_metric_items(valid, main_metric), main_metric)


def _performance_axis(valid: List[Dict[str, Any]], metric: str) -> Dict[str, Any]:
    measured_items = _measured_metric_items(valid, metric)
    result = _rank_measured_items(measured_items, metric)
    if result is None:
        return {
            "status": "INSUFFICIENT_SAMPLE",
            "main_metric": metric,
            "measured_count": len(measured_items),
            "high": [],
            "low": [],
        }
    return {
        "status": "ok",
        "main_metric": metric,
        "measured_count": result["measured_count"],
        "group_size": result["group_size"],
        "high": result["high"],
        "low": result["low"],
    }


def compute_performance_axes(valid: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compare public reach and engagement efficiency on separate axes."""
    reach = _performance_axis(valid, "views")
    positive_views = sorted(
        float(post["views"])
        for post in valid
        if _is_finite_number(post.get("views")) and post["views"] > 0
    )
    denominator_floor = percentile(positive_views, 0.25) if positive_views else None
    eligible = [
        post
        for post in valid
        if denominator_floor is not None
        and _is_finite_number(post.get("views"))
        and post["views"] >= denominator_floor
    ]
    efficiency = _performance_axis(eligible, "view_based_engagement_rate")
    efficiency["denominator_field"] = "views"
    efficiency["denominator_floor"] = denominator_floor
    efficiency["excluded_small_denominator_count"] = len(valid) - len(eligible)
    efficiency["denominator_rule"] = "views >= 样本正播放量第 25 百分位"
    return {"reach": reach, "engagement_efficiency": efficiency}



def _build_performance_summary(
    valid: List[Dict[str, Any]],
    main_metric: str,
    metric_note: Optional[str],
) -> Tuple[Any, Any, Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    measured_items = _measured_metric_items(valid, main_metric)
    hl = _high_low_from_measured(measured_items, main_metric)
    if hl is None:
        measured_count = len(measured_items)
        high_performance: Any = "INSUFFICIENT_SAMPLE"
        low_performance: Any = "INSUFFICIENT_SAMPLE"
        evidence_coverage = _empty_evidence_coverage()
        core_insights: List[Dict[str, Any]] = []
        status_reason = (
            f"主排序指标 {main_metric} 全为 null,遵循 §6.1 安全约束跳过高低表现模块"
            if measured_count == 0
            else f"主指标实测样本 {measured_count} < {MIN_SAMPLE_FOR_HIGH_LOW}"
        )
        performance_meta: Dict[str, Any] = {
            "status": "INSUFFICIENT_SAMPLE",
            "main_metric": main_metric,
            "measured_count": measured_count,
            "main_metric_median": _main_metric_median(measured_items),
            "reason": status_reason,
            "metric_note": metric_note,
        }
    else:
        high_performance = hl["high"]
        low_performance = hl["low"]
        evidence_coverage = hl["evidence_coverage"]
        core_insights = hl["core_insights"]
        performance_meta = {
            "status": "ok",
            "main_metric": main_metric,
            "group_size": hl["group_size"],
            "measured_count": hl["measured_count"],
            "main_metric_median": hl["main_metric_median"],
            "note": hl["note"],
            "metric_note": metric_note,
        }
    performance_meta["evidence_coverage"] = copy.deepcopy(evidence_coverage)
    return high_performance, low_performance, performance_meta, evidence_coverage, core_insights
