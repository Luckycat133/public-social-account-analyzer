"""抖音公开账号采集适配器（标准库 HTTP + 可选系统浏览器 CDP）。"""

from __future__ import annotations

import copy
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Callable

from ._constants import (
    BEIJING_TZ,
    DOUYIN_PAGE_STATE_PATTERNS,
    PUBLIC_ALL_DEFAULT_MAX_ITEMS,
    PUBLIC_ALL_DEFAULT_MAX_SCROLLS,
    PUBLIC_ALL_DEFAULT_MAX_SECONDS,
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
    sanitize_collection_coverage,
    validate_public_all_budgets,
    validate_public_limit,
)
from ._douyin_detail_contract import (
    MISSING_P0_DETAIL,
    missing_detail_fields,
)
from ._utils import (
    dig as _dig,
    merge_missing_dict,
    now_iso as _now_iso,
    parse_int as _int,
    ts_to_iso as _ts_to_iso,
    visibility_map,
)
from .base import BaseCollector, CollectorError
from .browser_backend import BrowserError
from .url_policy import (
    canonical_item_url,
    canonical_profile_url,
    sanitize_routing_url,
)


_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_TIMEOUT = 12
_RESTRICTION_PATTERNS = DOUYIN_PAGE_STATE_PATTERNS
_COLLECTION_SOURCES = frozenset({"list", "network", "dom", "network+dom", "detail"})
_IMAGE_TEXT_AWEME_TYPES = frozenset({68})


class DouyinError(CollectorError):
    """采集错误，携带 stop_reason 和可安全保留的部分结果。"""

    def __init__(
        self,
        stop_reason: str,
        message: str,
        raw: Any = None,
        partial_posts: list[dict[str, Any]] | None = None,
        diagnostic_code: str | None = None,
    ):
        super().__init__(message)
        self.stop_reason = stop_reason
        self.message = message
        self.raw = raw
        self.partial_posts = list(partial_posts or [])
        self.diagnostic_code = diagnostic_code


def _public_boolean(source: dict[str, Any], *keys: str) -> bool | None:
    """Preserve explicit public boolean evidence and leave absence unknown."""
    values = [source[key] for key in keys if isinstance(source.get(key), bool)]
    if True in values:
        return True
    if False in values:
        return False
    return None


def _collection_source(value: Any, fallback: Any = "unknown") -> str:
    if isinstance(value, str) and value in _COLLECTION_SOURCES:
        return value
    if isinstance(fallback, str) and fallback in _COLLECTION_SOURCES:
        return fallback
    return "unknown"


def _extract_hashtags(desc: Any, text_extra: Any) -> list[str]:
    """从文案与 text_extra 抽取话题标签，去重保序。"""
    tags: list[str] = []
    if isinstance(text_extra, list):
        for item in text_extra:
            name = (item or {}).get("hashtag_name") if isinstance(item, dict) else None
            if isinstance(name, str) and name.strip() and name.strip() not in tags:
                tags.append(name.strip())
    if isinstance(desc, str):
        for m in re.findall(r"#([^#\s]+)#?", desc):
            tag = m.strip()
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def _text_extra_is_structurally_observed(value: Any) -> bool:
    """Accept only an explicit, structurally valid public hashtag array."""
    if not isinstance(value, list):
        return False
    for item in value:
        if not isinstance(item, dict):
            return False
        name = item.get("hashtag_name")
        if not isinstance(name, str) or not name.strip():
            return False
    return True


def _is_trusted_image_text(aweme_type: Any, images: Any) -> bool:
    """Recognize image-text only from the platform's typed image payload."""
    def has_public_reference(image: Any) -> bool:
        if not isinstance(image, dict):
            return False
        url_list = image.get("url_list")
        return bool(
            isinstance(url_list, list)
            and url_list
            and all(isinstance(url, str) and bool(url.strip()) for url in url_list)
        )

    return bool(
        type(aweme_type) is int
        and aweme_type in _IMAGE_TEXT_AWEME_TYPES
        and isinstance(images, list)
        and images
        and all(has_public_reference(image) for image in images)
    )


def _has_trustworthy_detail_evidence(aweme: Any) -> bool:
    """Require one valid, mappable public field beyond item identity."""
    if not isinstance(aweme, dict):
        return False
    description = aweme.get("desc")
    if isinstance(description, str) and bool(description.strip()):
        return True
    if _text_extra_is_structurally_observed(aweme.get("text_extra")):
        return True
    created_at = _int(aweme.get("create_time"))
    if created_at is not None and created_at > 0 and _ts_to_iso(created_at) is not None:
        return True
    statistics = aweme.get("statistics")
    if isinstance(statistics, dict) and any(
        (count := _int(statistics.get(key))) is not None and count >= 0
        for key in ("play_count", "digg_count", "comment_count", "collect_count", "share_count")
    ):
        return True
    video = aweme.get("video")
    if isinstance(video, dict):
        duration = _int(video.get("duration"))
        if duration is not None and duration >= 0:
            return True
    if any(
        isinstance(aweme.get(key), bool)
        for key in ("is_top", "is_top_aweme", "is_repost", "is_forward", "is_ad", "is_commerce")
    ):
        return True
    if _is_trusted_image_text(aweme.get("aweme_type"), aweme.get("images")):
        return True
    collection = aweme.get("mix_info") or aweme.get("collection")
    if isinstance(collection, dict):
        collection_name = collection.get("mix_name")
        if isinstance(collection_name, str) and bool(collection_name.strip()):
            return True
    return False


def _extract_render_data(html: str) -> dict | None:
    """从页面提取内嵌 RENDER_DATA（URL 编码 JSON）及多变体 SSR 数据。"""
    if not html:
        return None
    m = re.search(
        r'<script[^>]*id=["\'](?:RENDER_DATA|_SSR_DATA|__INIT_DATA)["\'][^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.I,
    )
    raw = m.group(1) if m else None
    if raw:
        for candidate in (urllib.parse.unquote(raw), raw):
            try:
                return json.loads(candidate)
            except (json.JSONDecodeError, ValueError):
                continue
    for pattern in (
        r"window\._ROUTER_DATA\s*=\s*(\{.*?\});?\s*</script>",
        r"window\._SSR_DATA\s*=\s*(\{.*?\});?\s*</script>",
        r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\});?\s*</script>",
    ):
        m2 = re.search(pattern, html, re.DOTALL)
        if m2:
            try:
                return json.loads(m2.group(1))
            except (json.JSONDecodeError, ValueError):
                continue
    return None


def _detect_restriction(html: str) -> str | None:
    """扫描页面文本，返回命中的 stop_reason；无限制返回 None。"""
    if not html:
        return None
    for pattern, reason in _RESTRICTION_PATTERNS:
        if pattern.search(html):
            return reason
    return None


def _aweme_identifiers(aweme: dict[str, Any]) -> list[str]:
    return [
        str(aweme[key]).strip()
        for key in ("aweme_id", "aweme_id_str")
        if key in aweme and aweme[key] is not None
    ]


# --------------------------------------------------------------------------
# 适配器
# --------------------------------------------------------------------------

def _find_user(data: dict) -> dict | None:
    for path in (
        ("user", "user"),
        ("userInfo",),
        ("app", "user", "user"),
        ("8", "user", "user"),
    ):
        c = _dig(data, *path)
        if isinstance(c, dict) and (c.get("sec_uid") or c.get("unique_id")):
            return c
    found = _search_key(data, "sec_uid")
    return found if isinstance(found, dict) else None

def _find_aweme_list(
    self, data: dict, expected_sec_uid: str
) -> list | None:
    """Return only a frozen SSR account-post list with exact ownership."""
    candidates = (
        (_dig(data, "user", "post"), "data", (_dig(data, "user"), _dig(data, "user", "user"))),
        (_dig(data, "user", "user"), "awemeList", ()),
        (_dig(data, "app", "user", "post"), "data", (_dig(data, "app", "user"), _dig(data, "app", "user", "user"))),
        (_dig(data, "8", "user", "post"), "data", (_dig(data, "8", "user"), _dig(data, "8", "user", "user"))),
    )
    for owner, list_key, related in candidates:
        if not isinstance(owner, dict):
            continue
        items = owner.get(list_key)
        if not isinstance(items, list):
            continue
        binding_values = [
            node[key]
            for node in (owner, *related)
            if isinstance(node, dict)
            for key in ("sec_uid", "sec_user_id")
            if key in node
        ]
        if any(
            not isinstance(value, str) or value != expected_sec_uid
            for value in binding_values
        ):
            continue
        if items:
            if all(
                isinstance(item, dict)
                and isinstance(item.get("author"), dict)
                and item["author"].get("sec_uid") == expected_sec_uid
                for item in items
            ):
                return items
            continue
        if binding_values:
            return items
    return None

def _aweme_detail_candidates(data: dict) -> list[dict[str, Any]]:
    return [
        candidate
        for path in (
            ("aweme_detail",),
            ("awemeDetail",),
            ("data", "aweme_detail"),
            ("data", "awemeDetail"),
            ("aweme", "detail"),
            ("video", "aweme"),
            ("app", "aweme", "detail"),
        )
        if isinstance((candidate := _dig(data, *path)), dict)
    ]

def _post_detail_identity_conflicts(
    canonical_url: str,
    aweme: dict[str, Any],
) -> bool:
    expected_post_id = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    if any(ident != expected_post_id for ident in _aweme_identifiers(aweme)):
        return True
    share_url = aweme.get("share_url")
    return share_url is not None and (
        canonical_item_url("douyin", share_url, expected_post_id) != canonical_url
    )

def _find_aweme_detail(data: dict, expected_post_id: str) -> dict | None:
    for candidate in _aweme_detail_candidates(data):
        identifiers = _aweme_identifiers(candidate)
        if (
            identifiers
            and all(ident == expected_post_id for ident in identifiers)
            and _has_trustworthy_detail_evidence(candidate)
        ):
            return candidate
    return None

def _find_comments(data: dict) -> list | None:
    for path in (("comment", "data", "comments"), ("app", "comment", "data", "comments")):
        c = _dig(data, *path)
        if isinstance(c, list):
            return c
    return None

def _search_key(node: Any, key: str, _depth: int = 0) -> Any:
    if _depth > 6 or not isinstance(node, dict):
        return None
    if key in node:
        return node[key]
    for v in node.values():
        if isinstance(v, dict):
            r = _search_key(v, key, _depth + 1)
            if r is not None:
                return r
        elif isinstance(v, list) and _depth < 4:
            for item in v:
                r = _search_key(item, key, _depth + 1)
                if r is not None:
                    return r
    return None

def _search_list_of_key(node: Any, key: str, _depth: int = 0) -> list | None:
    if _depth > 6 or not isinstance(node, (dict, list)):
        return None
    if isinstance(node, list):
        items = [i for i in node if isinstance(i, dict) and key in i]
        if items:
            return items
        for i in node:
            r = _search_list_of_key(i, key, _depth + 1)
            if r:
                return r
        return None
    for v in node.values():
        r = _search_list_of_key(v, key, _depth + 1)
        if r:
            return r
    return None

def _build_profile_raw(url: str, user: dict) -> dict:
    sec_uid = user.get("sec_uid")
    unique_id = user.get("unique_id")
    follower_value = (
        user.get("follower_count")
        if user.get("follower_count") is not None
        else user.get("followers")
    )
    post_count_value = (
        user.get("aweme_count")
        if user.get("aweme_count") is not None
        else user.get("aweme_counts")
    )
    raw = {
        "platform": "douyin",
        "account_id": unique_id or sec_uid,
        "account_name": user.get("nickname"),
        "profile_url": user.get("profile_url") or user.get("share_url") or url,
        "bio": user.get("signature"),
        "verified": _extract_verified(user),
        "enterprise_verify_reason": user.get("enterprise_verify_reason"),
        "custom_verify": user.get("custom_verify"),
        "verification_type": user.get("verification_type"),
        "verification": user.get("verification"),
        "verify_info": user.get("verify_info"),
        "followers": _int(follower_value),
        "post_count": _int(post_count_value),
        "platform_metrics": {
            "total_likes": _int(user.get("total_favorited")),
            "sec_uid": sec_uid,
            "unique_id": unique_id,
            "uid": user.get("uid"),
        },
        "collected_at": _now_iso(),
    }
    raw["field_visibility"] = visibility_map(raw, ("followers", "post_count"))
    return raw

def _extract_verified(user: dict) -> bool | str | None:
    from ._douyin_browser_transport import _public_verified

    return _public_verified(user)

def _build_post_raw(url: str, aweme: dict, source: str) -> dict:
    del url
    from ._douyin_browser_transport import canonical_post_url_for_item

    desc = aweme.get("desc") or ""
    text_extra = aweme.get("text_extra")
    statistics = aweme.get("statistics")
    statistics = statistics if isinstance(statistics, dict) else {}
    video = aweme.get("video")
    video = video if isinstance(video, dict) else {}
    is_top = _public_boolean(aweme, "is_top", "is_top_aweme")
    is_repost = _public_boolean(aweme, "is_repost", "is_forward")
    is_ad = _public_boolean(aweme, "is_ad", "is_commerce")
    trusted_image_text = _is_trusted_image_text(
        aweme.get("aweme_type"), aweme.get("images")
    )
    content_type = "image_text" if trusted_image_text else "video"
    collection = aweme.get("mix_info") or aweme.get("collection")
    collection_name = collection.get("mix_name") if isinstance(collection, dict) else None
    single_text = (desc or "").split("\n")[0] if isinstance(desc, str) else None
    post_id = str(aweme.get("aweme_id") or aweme.get("aweme_id_str") or "")
    post_url = canonical_post_url_for_item(aweme, post_id)
    collection_source = _collection_source(aweme.get("_collection_source"), source)
    published_at = _ts_to_iso(aweme.get("create_time"))
    duration_ms = _int(video.get("duration"))
    duration_seconds = (
        duration_ms // 1000
        if duration_ms is not None and duration_ms >= 0
        else None
    )
    hashtags = _extract_hashtags(desc, text_extra)
    browser_source = collection_source in {"dom", "network", "network+dom"}
    raw_missing_evidence = (
        {"hashtags"}
        if not hashtags and not _text_extra_is_structurally_observed(text_extra)
        else set()
    )
    p0_missing_fields = missing_detail_fields(
        {
            "title": single_text,
            "published_at": published_at,
            "duration_seconds": duration_seconds,
            "hashtags": hashtags,
            "content_type": content_type,
        },
        trusted_missing_fields=raw_missing_evidence,
        trusted_duration_not_applicable=trusted_image_text,
    )
    return {
        "platform": "douyin",
        "post_id": post_id,
        "post_url": post_url,
        "published_at": published_at,
        "content_type": content_type,
        "title": single_text,
        "text": desc,
        "duration_seconds": duration_seconds,
        "hashtags": hashtags,
        "is_pinned": is_top,
        "is_repost": is_repost,
        "is_promoted": is_ad,
        "views": _int(statistics.get("play_count")),
        "likes": _int(statistics.get("digg_count")),
        "comments": _int(statistics.get("comment_count")),
        "favorites": _int(statistics.get("collect_count")),
        "shares": _int(statistics.get("share_count")),
        "coins": None,
        "danmaku": None,
        "collection_status": "PARTIAL" if p0_missing_fields else "SUCCESS",
        "collected_at": _now_iso(),
        "source_url": post_url,
        **(
            {"_trusted_detail_missing_fields": p0_missing_fields}
            if p0_missing_fields
            else {}
        ),
        **(
            {"_trusted_duration_not_applicable": True}
            if trusted_image_text
            else {}
        ),
        "platform_metrics": {
            "collection_name": collection_name,
            "aweme_type": aweme.get("aweme_type"),
            "collection_source": collection_source,
            **(
                {
                    "missing_detail_fields": p0_missing_fields,
                    "partial_reasons": [MISSING_P0_DETAIL] if p0_missing_fields else [],
                }
                if browser_source
                else {}
            ),
            "visible_is_pinned": (
                True
                if collection_source == "dom" and aweme.get("is_top") is True
                else None
                if collection_source == "dom"
                else is_top
            ),
        },
    }

def _parse_post_date(iso: Any) -> datetime | None:
    if not isinstance(iso, str) or not iso:
        return None
    try:
        parsed = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING_TZ)
    return parsed

def _filter_by_date(
    posts: list[dict[str, Any]],
    date_range: tuple[str | None, str | None],
) -> list[dict[str, Any]]:
    """Strictly intersect known publication dates with an explicit range."""
    df, dt = date_range
    lo = _parse_post_date(df)
    hi = _parse_post_date(dt)
    out: list[dict[str, Any]] = []
    for p in posts:
        pa = _parse_post_date(p.get("published_at"))
        if pa is None:
            continue
        if lo is not None and pa < lo:
            continue
        if hi is not None and pa > hi:
            continue
        out.append(p)
    return out
