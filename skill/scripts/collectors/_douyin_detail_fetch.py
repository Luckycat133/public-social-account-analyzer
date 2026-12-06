"""Douyin iesdouyin profile API, single-post detail, and comment collection helpers."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from ._constants import (
    STOP_PARSER_FAILED,
    STOP_UNSUPPORTED,
)
from ._douyin_helpers import (
    _aweme_identifiers,
    _collection_source,
    _detect_restriction,
    _extract_render_data,
    _has_trustworthy_detail_evidence,
)
from ._utils import (
    now_iso as _now_iso,
    parse_int as _int,
    ts_to_iso as _ts_to_iso,
)
from .url_policy import canonical_item_url, canonical_profile_url


def fetch_profile_via_iesdouyin_api(
    collector: Any, sec_uid: str, url: str, *, timeout: int, error_cls: type[Exception]
) -> dict[str, Any] | None:
    """Fallback call to iesdouyin public API to extract public profile metadata."""
    if not sec_uid:
        return None
    canonical_url = canonical_profile_url("douyin", url)
    if canonical_url is None:
        return None
    api_url = f"https://www.iesdouyin.com/web/api/v2/user/info/?sec_uid={sec_uid}"
    try:
        req = urllib.request.Request(
            api_url,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                    "AppleWebKit/605.1.15"
                )
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            ui = data.get("user_info")
            if not ui:
                return None
            if "sec_uid" in ui and ui.get("sec_uid") is not None:
                response_sec_uid = ui.get("sec_uid")
                if not isinstance(response_sec_uid, str) or response_sec_uid.strip() != sec_uid:
                    raise error_cls(
                        STOP_PARSER_FAILED,
                        "iesdouyin API 返回账号标识与请求主页不一致",
                    )
                bound_sec_uid = response_sec_uid.strip()
            else:
                bound_sec_uid = sec_uid
            response_profile_url = None
            for key in ("profile_url", "share_url"):
                if key not in ui or ui.get(key) is None:
                    continue
                candidate_url = ui.get(key)
                if (
                    not isinstance(candidate_url, str)
                    or canonical_profile_url("douyin", candidate_url) != canonical_url
                ):
                    raise error_cls(
                        STOP_PARSER_FAILED,
                        "iesdouyin API 返回主页地址与请求主页不一致",
                    )
                response_profile_url = candidate_url
            follower_value = (
                ui.get("follower_count")
                if ui.get("follower_count") is not None
                else ui.get("mplatform_followers_count")
            )
            followers = _int(follower_value)
            post_count = _int(ui.get("aweme_count"))
            raw = {
                "platform": "douyin",
                "account_id": ui.get("unique_id") or ui.get("short_id") or bound_sec_uid,
                "account_name": ui.get("nickname"),
                "profile_url": response_profile_url or canonical_url,
                "bio": ui.get("signature") or None,
                "verified": collector._extract_verified(ui),
                "enterprise_verify_reason": ui.get("enterprise_verify_reason"),
                "custom_verify": ui.get("custom_verify"),
                "verification_type": ui.get("verification_type"),
                "followers": followers,
                "post_count": post_count,
                "platform_metrics": {
                    "total_likes": _int(ui.get("total_favorited")),
                    "sec_uid": bound_sec_uid,
                    "unique_id": ui.get("unique_id"),
                },
                "collected_at": _now_iso(),
                "field_visibility": {
                    "account_name": "visible" if ui.get("nickname") else "hidden",
                    "bio": "visible" if ui.get("signature") else "hidden",
                    "followers": "visible" if followers is not None else "hidden",
                    "post_count": "visible" if post_count is not None else "hidden",
                },
            }
            from ._douyin_browser_transport import sanitize_profile_raw

            clean = sanitize_profile_raw(raw, canonical_url)
            if clean is None:
                raise error_cls(
                    STOP_PARSER_FAILED,
                    "iesdouyin API 账号证据无法绑定到请求主页",
                )
            return collector.normalize_profile(clean)
    except error_cls:
        raise
    except Exception:
        return None


def normalize_bound_post_detail(
    collector: Any,
    canonical_url: str,
    aweme: Any,
    *,
    source: str,
    error_cls: type[Exception],
) -> dict[str, Any]:
    """Normalize one detail only when raw and normalized identities agree."""
    expected_post_id = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    if not isinstance(aweme, dict):
        raise error_cls(STOP_PARSER_FAILED, "单条作品详情结构无效")
    identifiers = _aweme_identifiers(aweme)
    if not identifiers or any(ident != expected_post_id for ident in identifiers):
        raise error_cls(STOP_PARSER_FAILED, "单条作品详情标识与请求 URL 不一致")
    share_url = aweme.get("share_url")
    if share_url is not None and (
        canonical_item_url("douyin", share_url, expected_post_id) != canonical_url
    ):
        raise error_cls(STOP_PARSER_FAILED, "单条作品详情地址与请求 URL 不一致")
    if not _has_trustworthy_detail_evidence(aweme):
        raise error_cls(STOP_PARSER_FAILED, "单条作品详情未包含可信的公开字段")
    normalized = collector.normalize_post(
        collector._build_post_raw(canonical_url, aweme, source=source)
    )
    if (
        str(normalized.get("post_id") or "").strip() != expected_post_id
        or normalized.get("post_url") != canonical_url
        or normalized.get("source_url") != canonical_url
    ):
        raise error_cls(STOP_PARSER_FAILED, "归一化作品详情与请求 URL 不一致")
    return normalized


def collect_post_detail(
    collector: Any, post_url: str, *, error_cls: type[Exception]
) -> dict[str, Any]:
    """Collect and normalize a single post detail."""
    canonical_url = canonical_item_url("douyin", post_url)
    if canonical_url is None:
        raise error_cls(STOP_UNSUPPORTED, "无效的作品 URL")
    expected_post_id = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    html = collector._fetch(canonical_url)
    collector._raise_on_unbypassable_restriction(html, "采集作品详情")

    data = _extract_render_data(html)
    if data:
        if any(
            collector._post_detail_identity_conflicts(canonical_url, candidate)
            for candidate in collector._aweme_detail_candidates(data)
        ):
            raise error_cls(
                STOP_PARSER_FAILED,
                "单条作品详情标识与请求 URL 不一致",
            )
        aweme = collector._find_aweme_detail(data, expected_post_id)
    else:
        aweme = None
    if aweme:
        return normalize_bound_post_detail(
            collector, canonical_url, aweme, source="detail", error_cls=error_cls
        )
    if not collector.browser_fallback:
        raise error_cls(
            STOP_PARSER_FAILED,
            "作品页无可解析单条详情，且浏览器降级已禁用",
        )
    try:
        request: dict[str, Any] = {"url": canonical_url}
        if collector._browser_cookie_records:
            request["cookie_records"] = collector._browser_cookie_records
        result = collector._browser_collect_detail(**request)
    except Exception as exc:
        raise error_cls(
            STOP_PARSER_FAILED,
            "抖音匿名作品详情浏览器降级失败",
            diagnostic_code="BROWSER_DETAIL_TRANSPORT_FAILED",
        ) from exc
    result_restriction = getattr(result, "restriction", None)
    diagnostic_code = getattr(result, "diagnostic_code", None)
    if result_restriction:
        raise error_cls(
            result_restriction,
            f"浏览器详情采集中止: {result_restriction}",
            diagnostic_code=diagnostic_code,
        )
    if diagnostic_code == "BROWSER_CLEANUP_FAILED":
        raise error_cls(
            STOP_PARSER_FAILED,
            "浏览器详情采集完成，但资源清理失败",
            diagnostic_code=diagnostic_code,
        )
    aweme_items = getattr(result, "aweme_items", None)
    if not isinstance(aweme_items, list) or len(aweme_items) != 1:
        raise error_cls(
            STOP_PARSER_FAILED,
            "浏览器详情页未提供可绑定的公开作品数据",
            diagnostic_code=diagnostic_code,
        )
    aweme = aweme_items[0]
    return normalize_bound_post_detail(
        collector,
        canonical_url,
        aweme,
        source=_collection_source(
            aweme.get("_collection_source") if isinstance(aweme, dict) else None,
            _collection_source(getattr(result, "source", None), "network"),
        ),
        error_cls=error_cls,
    )


def collect_comments(
    collector: Any, post_url: str, *, limit: int = 20, error_cls: type[Exception]
) -> list[dict[str, Any]]:
    """Sample public comments without bypassing any protection."""
    canonical_url = canonical_item_url("douyin", post_url)
    if canonical_url is None:
        raise error_cls(STOP_UNSUPPORTED, "无效的作品 URL")
    html = collector._fetch(canonical_url)
    restriction = _detect_restriction(html)
    if restriction:
        raise error_cls(restriction, "公开评论采样命中访问限制")
    data = _extract_render_data(html)
    if data is None:
        raise error_cls(STOP_PARSER_FAILED, "作品页无可解析公开数据")
    comments_raw = collector._find_comments(data)
    if comments_raw is None:
        raise error_cls("COMMENTS_UNAVAILABLE", "作品页未提供公开评论结构")
    out: list[dict[str, Any]] = []
    for comment in comments_raw[:limit]:
        if not isinstance(comment, dict):
            raise error_cls("COMMENTS_UNAVAILABLE", "公开评论结构无效")
        comment_id = comment.get("cid") or comment.get("id")
        user = comment.get("user")
        text = comment.get("text") or comment.get("content")
        if (
            isinstance(comment_id, bool)
            or not isinstance(comment_id, (str, int))
            or (user is not None and not isinstance(user, dict))
            or (text is not None and not isinstance(text, str))
        ):
            raise error_cls("COMMENTS_UNAVAILABLE", "公开评论结构无效")
        out.append({
            "comment_id": comment_id,
            "post_url": canonical_url,
            "author": (user or {}).get("nickname"),
            "text": text,
            "likes": _int(comment.get("digg_count")),
            "published_at": _ts_to_iso(comment.get("create_time")),
            "collected_at": _now_iso(),
        })
    return out


def merge_cached_profile(collector: Any, url: str, profile_raw: Any) -> dict[str, Any] | None:
    """Merge only profile evidence bound to the same canonical account."""
    from ._douyin_browser_transport import (
        _merge_profile_evidence,
        sanitize_profile_raw,
    )

    canonical_url = canonical_profile_url("douyin", url)
    if canonical_url is None:
        return None
    primary = sanitize_profile_raw(profile_raw, canonical_url)
    if primary is None:
        return None
    cached = collector._browser_profile_cache.get(canonical_url)
    if cached is not None:
        _merge_profile_evidence(primary, cached)
    clean = sanitize_profile_raw(primary, canonical_url, allow_dom_badge=True)
    return collector.normalize_profile(clean) if clean is not None else None


def cache_browser_profile(collector: Any, url: str, profile_raw: Any) -> None:
    """Re-sanitize browser profile evidence and bind it to one account."""
    from ._douyin_browser_transport import (
        _merge_profile_evidence,
        sanitize_profile_raw,
    )

    canonical_url = canonical_profile_url("douyin", url)
    if canonical_url is None:
        return
    incoming = sanitize_profile_raw(
        profile_raw, canonical_url, allow_dom_badge=True
    )
    if incoming is None:
        return
    existing = collector._browser_profile_cache.get(canonical_url)
    if existing is not None:
        clean_existing = sanitize_profile_raw(
            existing, canonical_url, allow_dom_badge=True
        )
        if clean_existing is not None:
            _merge_profile_evidence(clean_existing, incoming)
            incoming = clean_existing
    clean = sanitize_profile_raw(incoming, canonical_url, allow_dom_badge=True)
    if clean is not None:
        collector._browser_profile_cache[canonical_url] = clean


def request_browser_result(
    collector: Any,
    url: str,
    limit: int,
    date_range: tuple[str | None, str | None] | None,
    *,
    browser_error_cls: type[Exception],
    error_cls: type[Exception],
):
    if not collector.browser_fallback:
        raise error_cls(
            STOP_PARSER_FAILED,
            "账号主页 SSR 缺失或作品列表结构无法识别，且浏览器降级已禁用",
        )
    collector._collection_coverage["browser_fallback_launched"] = True
    try:
        request: dict[str, Any] = {"url": url, "limit": limit, "date_range": date_range}
        if collector._browser_cookie_records:
            request["cookie_records"] = collector._browser_cookie_records
        result = collector._browser_collect(**request)
    except Exception as exc:
        code = (
            "BROWSER_UNAVAILABLE"
            if isinstance(exc, browser_error_cls)
            and exc.diagnostic_code == "BROWSER_UNAVAILABLE"
            else "BROWSER_TRANSPORT_FAILED"
        )
        raise error_cls(
            STOP_PARSER_FAILED,
            f"抖音浏览器降级失败: {exc}",
            diagnostic_code=code,
        ) from exc
    collector._cache_browser_profile(url, getattr(result, "profile_raw", None))
    return result
