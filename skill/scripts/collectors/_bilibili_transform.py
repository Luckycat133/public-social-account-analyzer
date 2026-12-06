"""B站公开账号采集适配器（P0）。

仅用标准库（subprocess 调 curl / json / hashlib）访问 *.bilibili.com 公开接口。
实现统一适配器接口：supports / check_access / collect_profile /
collect_post_list / collect_post_detail / collect_comments。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time
import urllib.parse
from functools import reduce
from typing import Any, Callable

from ._constants import (
    BILIBILI_DYNAMIC_STATUSES,
    PUBLIC_ALL_DEFAULT_MAX_ITEMS,
    PUBLIC_LIMIT_DEFAULT,
    STOP_ACCESS_RESTRICTED,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_INTERNAL,
    STOP_LOGIN,
    STOP_NO_PUBLIC_CONTENT,
    STOP_PARSER_FAILED,
    STOP_RATE_LIMITED,
    STOP_UNSUPPORTED,
    STOP_VERIFICATION,
    validate_public_all_budgets,
    validate_public_all_max_items,
    validate_public_limit,
)
from ._utils import (
    extract_hashtags as _extract_hashtags,
    in_date_range,
    now_iso as _now_iso,
    parse_int as _int,
    ts_to_iso as _to_iso,
    visibility_map,
)
from .base import BaseCollector, CollectorError
from .url_policy import canonical_item_url

API = "https://api.bilibili.com"
WEB = "https://space.bilibili.com"
VIDEO = "https://www.bilibili.com/video/"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

STOP_COMMENTS_UNAVAILABLE = "COMMENTS_UNAVAILABLE"

# 安全诊断码只描述内部阶段，不包含端点参数、账号 ID、响应正文或异常文本。
DIAG_MEDIALIST_DISCOVERY = "BILIBILI_MEDIALIST_DISCOVERY"
DIAG_PINNED_DISCOVERY = "BILIBILI_PINNED_DISCOVERY"
DIAG_ARC_DISCOVERY = "BILIBILI_ARC_DISCOVERY"
DIAG_SEARCH_DISCOVERY = "BILIBILI_SEARCH_DISCOVERY"
DIAG_DYNAMIC_DISCOVERY = "BILIBILI_DYNAMIC_DISCOVERY"
DIAG_VIEW_DETAIL = "BILIBILI_VIEW_DETAIL"
DIAG_TAG_ENRICHMENT = "BILIBILI_TAG_ENRICHMENT"
DIAG_PROFILE_ACCESS = "BILIBILI_PROFILE_ACCESS"

# WBI 置换表（bilibili-api-collect 项目权威值，长度 64，元素 0-63）
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43,
    5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16,
    24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59,
    6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]

# 这些业务码都是平台已明确返回的保护响应，绝不是传输层瞬态失败。
PLATFORM_PROTECTION_CODES = {-412, -799, -403, -400, -401, -352, -101}
PLATFORM_PROTECTION_REASONS = {
    STOP_LOGIN,
    STOP_VERIFICATION,
    STOP_ACCESS_RESTRICTED,
    STOP_RATE_LIMITED,
}
WEB_LOCATION_SPACE = "333.1007"
WEB_LOCATION_ARC = "333.1387"

TYPENAME_MAP = {
    17: "单机游戏", 21: "日常", 25: "MMD·3D", 28: "原创音乐", 31: "翻唱",
    65: "网络游戏", 95: "数码", 138: "搞笑", 171: "电子竞技", 172: "手机游戏",
    212: "美食侦探", 218: "喵星人", 249: "足球", 250: "出行",
}


from ._bilibili_session import BilibiliError

def _build_profile_raw(mid, card, stat, acc) -> dict:
    card_d = (card.get("data") or {}).get("card") or {}
    stat_d = (stat or {}).get("data") or {}
    acc_d = acc or {}
    official = card_d.get("official") or card_d.get("official_verify") or {}
    official_type = official.get("type") if isinstance(official, dict) else None
    if isinstance(official_type, bool) or not isinstance(official_type, int):
        verified = None
    elif official_type in (-1, 127):
        verified = False
    else:
        verified = official_type >= 0
    name = card_d.get("name") or acc_d.get("name")
    bio = (card_d.get("sign") or acc_d.get("sign")) or None
    level = acc_d.get("level")
    if level is None:
        level = (card_d.get("level_info") or {}).get("current_level")
    followers = stat_d.get("follower")
    if followers is None:
        followers = card_d.get("fans")
    post_count = acc_d.get("archive_count")
    if post_count is None:
        post_count = card_d.get("archive_count")
    raw = {
        "platform": "bilibili",
        "account_id": str(mid),
        "account_name": name,
        "profile_url": f"https://space.bilibili.com/{mid}",
        "bio": bio,
        "verified": verified,
        "followers": followers,
        "post_count": post_count,
        "level": level,
        "platform_metrics": {},
        "collected_at": _now_iso(),
    }
    raw["field_visibility"] = visibility_map(
        raw, ("account_name", "bio", "verified", "followers", "post_count", "level")
    )
    return raw


def _copyright_repost(value: Any) -> bool | None:
    """仅当 B 站返回明确 copyright 枚举时标记原创/转载。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        copyright_value = value
    elif isinstance(value, str) and value.strip() in {"1", "2"}:
        copyright_value = int(value.strip())
    else:
        return None
    return False if copyright_value == 1 else True if copyright_value == 2 else None


def _normalize_typeid(value: Any) -> int | None:
    """Canonicalize public numeric partition IDs without coercing booleans."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _partition_evidence(
    typeid: Any,
    api_name: Any = None,
) -> tuple[int | None, str | None, str | None, bool | None]:
    """Resolve partition from the audited map, then an explicit API name."""
    canonical_typeid = _normalize_typeid(typeid)
    if canonical_typeid in TYPENAME_MAP:
        return canonical_typeid, TYPENAME_MAP[canonical_typeid], "reference", True
    canonical_name = (
        api_name.strip() if isinstance(api_name, str) and api_name.strip() else None
    )
    if canonical_name is not None:
        return canonical_typeid, canonical_name, "api", None
    return canonical_typeid, None, None, None


_POST_VISIBILITY_FIELDS = (
    "published_at",
    "content_type",
    "title",
    "text",
    "duration_seconds",
    "hashtags",
    "is_pinned",
    "is_repost",
    "is_promoted",
    "views",
    "likes",
    "comments",
    "favorites",
    "shares",
    "coins",
    "danmaku",
)


def _post_field_visibility(post: dict) -> dict[str, str]:
    """Describe visibility from the raw public response, preserving zeroes."""
    return visibility_map(post, _POST_VISIBILITY_FIELDS)


def _parse_duration(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v) if v >= 0 else None
    if isinstance(v, str):
        s = v.strip()
        if s.isdigit():
            return int(s)
        parts = s.split(":")
        if len(parts) in (2, 3) and all(p.isdigit() for p in parts):
            total = 0
            for part in parts:
                total = total * 60 + int(part)
            return total
    return None


def _assemble_bilibili_post_raw(
    *,
    bvid: str,
    published_at: str | None,
    content_type: str,
    title: Any,
    text: Any,
    duration_seconds: int | None,
    hashtags: list[str],
    is_repost: bool | None,
    metrics: dict[str, int | None],
    collection_status: str,
    platform_metrics: dict[str, Any],
) -> dict:
    item_url = f"{VIDEO}{bvid}"
    raw = {
        "platform": "bilibili",
        "post_id": bvid,
        "post_url": item_url,
        "published_at": published_at,
        "content_type": content_type,
        "title": title,
        "text": text,
        "duration_seconds": duration_seconds,
        "hashtags": hashtags,
        "is_pinned": None,
        "is_repost": is_repost,
        "is_promoted": None,
        "views": metrics.get("views"),
        "likes": metrics.get("likes"),
        "comments": metrics.get("comments"),
        "favorites": metrics.get("favorites"),
        "shares": metrics.get("shares"),
        "coins": metrics.get("coins"),
        "danmaku": metrics.get("danmaku"),
        "collection_status": collection_status,
        "collected_at": _now_iso(),
        "source_url": item_url,
        "platform_metrics": platform_metrics,
    }
    raw["field_visibility"] = _post_field_visibility(raw)
    return raw


def _build_post_raw_from_medialist(p: dict, url: str) -> dict:
    """medialist/resource/list 条目 → 统一原始字典。"""
    del url
    bvid = p.get("bv_id") or p.get("bvid")
    if not bvid:
        return _empty_post("")
    cnt = p.get("cnt_info") or {}
    tid, partition, partition_source, partition_needs_verification = _partition_evidence(
        p.get("tid"), p.get("tname") or p.get("typename")
    )
    upper = p.get("upper") or {}
    intro = p.get("intro") or ""
    return _assemble_bilibili_post_raw(
        bvid=bvid,
        published_at=_to_iso(p.get("pubtime")),
        content_type="video",
        title=p.get("title"),
        text=intro or None,
        duration_seconds=_parse_duration(p.get("duration")),
        hashtags=_extract_hashtags(p.get("title"), intro),
        is_repost=_copyright_repost(p.get("copy_right")),
        metrics={
            "views": _int(cnt.get("play")),
            "likes": _int(cnt.get("thumb_up")),
            "comments": _int(cnt.get("reply")),
            "favorites": _int(cnt.get("collect")),
            "shares": _int(cnt.get("share")),
            "coins": _int(cnt.get("coin")),
            "danmaku": _int(cnt.get("danmaku")),
        },
        collection_status="ok",
        platform_metrics={
            "typeid": tid,
            "partition": partition,
            "partition_source": partition_source,
            "partition_needs_verification": partition_needs_verification,
            "owner_mid": upper.get("mid"),
            "owner_name": upper.get("name"),
            "collection_evidence_status": "UNAVAILABLE",
            "is_in_collection": None,
            "series_name": None,
            "season_id": None,
        },
    )


def _build_post_raw_from_vlist(p: dict, url: str) -> dict:
    """arc/search vlist 条目 → 统一原始字典。"""
    del url
    bvid = p.get("bvid") or str(p.get("aid"))
    tid, partition, partition_source, partition_needs_verification = _partition_evidence(
        p.get("typeid"), p.get("typename") or p.get("tname")
    )
    comment_count = p.get("comment") if p.get("comment") is not None else p.get("reply")
    desc = p.get("description") or p.get("desc")
    return _assemble_bilibili_post_raw(
        bvid=bvid,
        published_at=_to_iso(p.get("created") or p.get("pubdate")),
        content_type="video",
        title=p.get("title"),
        text=desc,
        duration_seconds=_parse_duration(p.get("length") or p.get("duration")),
        hashtags=_extract_hashtags(p.get("title"), desc),
        is_repost=_copyright_repost(p.get("copyright")),
        metrics={
            "views": _int(p.get("play")),
            "likes": None,
            "comments": _int(comment_count),
            "favorites": None,
            "shares": None,
            "coins": None,
            "danmaku": _int(p.get("video_review")),
        },
        collection_status="ok",
        platform_metrics={
            "typeid": tid,
            "typename": p.get("typename"),
            "partition": partition,
            "partition_source": partition_source,
            "partition_needs_verification": partition_needs_verification,
            "collection_evidence_status": "UNAVAILABLE",
            "is_in_collection": None,
            "series_name": None,
            "season_id": None,
        },
    )


def _build_post_raw_from_view(d: dict, url: str) -> dict:
    """web-interface/view 完整响应 → 统一原始字典（含完整 stat）。"""
    del url
    bvid = d.get("bvid") or str(d.get("aid"))
    stat = d.get("stat") or {}
    owner = d.get("owner") or {}
    tid, partition, partition_source, partition_needs_verification = _partition_evidence(
        d.get("tid"), d.get("tname") or d.get("tname_v2")
    )
    season = d.get("ugc_season") or {}
    series_name = season.get("title") if isinstance(season, dict) else None
    season_id = season.get("id") if isinstance(season, dict) else None
    expected_metrics = {
        "view": "views",
        "like": "likes",
        "reply": "comments",
        "favorite": "favorites",
        "share": "shares",
        "coin": "coins",
        "danmaku": "danmaku",
    }
    missing_detail_metrics = [
        field for api_key, field in expected_metrics.items() if stat.get(api_key) is None
    ]
    has_season = series_name is not None or season_id is not None
    return _assemble_bilibili_post_raw(
        bvid=bvid,
        published_at=_to_iso(d.get("pubdate") or d.get("ctime")),
        content_type="video",
        title=d.get("title"),
        text=d.get("desc"),
        duration_seconds=_parse_duration(d.get("duration")),
        hashtags=_extract_hashtags(d.get("title"), d.get("desc")),
        is_repost=_copyright_repost(d.get("copyright")),
        metrics={field: _int(stat.get(api_key)) for api_key, field in expected_metrics.items()},
        collection_status="PARTIAL" if missing_detail_metrics else "ok",
        platform_metrics={
            "typeid": tid,
            "partition": partition,
            "partition_source": partition_source,
            "partition_needs_verification": partition_needs_verification,
            "owner_mid": owner.get("mid"),
            "owner_name": owner.get("name"),
            "collection_evidence_status": "OBSERVED" if has_season else "NOT_OBSERVED",
            "is_in_collection": True if has_season else None,
            "series_name": series_name,
            "season_id": season_id,
            "detail_status": "INCOMPLETE" if missing_detail_metrics else "COMPLETE",
            "missing_detail_metrics": missing_detail_metrics,
        },
    )


def _empty_post(bvid: str) -> dict:
    raw = {
        "platform": "bilibili",
        "post_id": bvid,
        "post_url": f"{VIDEO}{bvid}",
        "content_type": "video",
        "hashtags": [],
        "is_pinned": None,
        "is_repost": None,
        "is_promoted": None,
        "collection_status": "PARTIAL",
        "collected_at": _now_iso(),
        "source_url": f"{VIDEO}{bvid}",
        "platform_metrics": {
            "collection_evidence_status": "UNAVAILABLE",
            "is_in_collection": None,
            "series_name": None,
            "season_id": None,
        },
    }
    raw["field_visibility"] = _post_field_visibility(raw)
    return raw


def _extract_dynamic_card(it: dict) -> dict | None:
    """从动态 feed item 提取视频类动态卡片；非视频类（无 bvid）返回 None。"""
    mods = it.get("modules") or {}
    author = mods.get("module_author") or {}
    md = mods.get("module_dynamic") or {}
    major = md.get("major") or {}
    season = major.get("ugc_season") or {}
    arch = major.get("archive") or (
        season.get("archive") if isinstance(season, dict) else None
    ) or {}
    bv = arch.get("bvid")
    if not bv:
        return None
    ms = mods.get("module_stat") or {}
    astat = arch.get("stat") or {}
    pts = author.get("pub_ts")
    try:
        pts = int(pts) if pts is not None else None
    except (TypeError, ValueError):
        pts = None
    return {
        "bvid": bv,
        "title": arch.get("title"),
        "desc": (md.get("desc") or {}).get("text"),
        "duration": arch.get("duration"),
        "series_name": season.get("title") if isinstance(season, dict) else None,
        "season_id": season.get("id") if isinstance(season, dict) else None,
        "pub_ts": pts,
        "pub_time": author.get("pub_time"),
        "is_forward": None if (orig := it.get("orig")) is None else bool(orig),
        "stat": {
            "play": astat.get("play"),
            "danmaku": astat.get("danmaku"),
            "like": (ms.get("like") or {}).get("count"),
            "comment": (ms.get("comment") or {}).get("count"),
            "forward": (ms.get("forward") or {}).get("count"),
        },
    }


def _build_dynamic_raw(card: dict) -> dict:
    """动态卡片 → 统一原始字典（content_type=dynamic）。"""
    st = card.get("stat") or {}
    metric_values = {
        "views": _int(st.get("play")),
        "likes": _int(st.get("like")),
        "comments": _int(st.get("comment")),
        "favorites": None,
        "shares": _int(st.get("forward")),
        "coins": None,
        "danmaku": _int(st.get("danmaku")),
    }
    missing_detail_metrics = [
        field for field, value in metric_values.items() if value is None
    ]
    has_collection_evidence = bool(
        card.get("series_name") is not None or card.get("season_id") is not None
    )
    return _assemble_bilibili_post_raw(
        bvid=card.get("bvid") or "",
        published_at=_to_iso(card.get("pub_ts")),
        content_type="dynamic",
        title=card.get("title"),
        text=card.get("desc"),
        duration_seconds=_parse_duration(card.get("duration")),
        hashtags=_extract_hashtags(card.get("title"), card.get("desc")),
        is_repost=card.get("is_forward"),
        metrics=metric_values,
        collection_status="PARTIAL" if missing_detail_metrics else "ok",
        platform_metrics={
            "appeared_in_dynamic_feed": True,
            "collection_evidence_status": (
                "OBSERVED" if has_collection_evidence else "NOT_OBSERVED"
            ),
            "is_in_collection": True if has_collection_evidence else None,
            "series_name": card.get("series_name"),
            "season_id": card.get("season_id"),
            "detail_status": "INCOMPLETE" if missing_detail_metrics else "COMPLETE",
            "missing_detail_metrics": missing_detail_metrics,
            "dynamic": {
                "is_dynamic": True,
                "pub_ts": card.get("pub_ts"),
                "play": _int(st.get("play")),
                "danmaku": _int(st.get("danmaku")),
                "like": _int(st.get("like")),
                "comment": _int(st.get("comment")),
                "forward": _int(st.get("forward")),
            },
        },
    )

def _date_matches(
    published_at: str | None,
    date_range: tuple[str | None, str | None] | None,
) -> bool:
    return in_date_range(published_at, date_range, allow_unknown=False)


