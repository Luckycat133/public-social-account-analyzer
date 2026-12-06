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


from ._douyin_helpers import (
    _public_boolean, _collection_source, _extract_hashtags,
    _text_extra_is_structurally_observed, _is_trusted_image_text,
    _has_trustworthy_detail_evidence, _extract_render_data,
    _detect_restriction, _aweme_identifiers,
    _find_user as _dh_find_user, _find_aweme_list as _dh_find_aweme_list,
    _aweme_detail_candidates as _dh_aweme_detail_candidates,
    _post_detail_identity_conflicts as _dh_post_detail_identity_conflicts,
    _find_aweme_detail as _dh_find_aweme_detail, _find_comments as _dh_find_comments,
    _search_key as _dh_search_key, _search_list_of_key as _dh_search_list_of_key,
    _build_profile_raw as _dh_build_profile_raw, _extract_verified as _dh_extract_verified,
    _build_post_raw as _dh_build_post_raw, _parse_post_date as _dh_parse_post_date,
    _filter_by_date as _dh_filter_by_date,
)
from ._douyin_detail_fetch import (
    collect_comments as _df_collect_comments,
    collect_post_detail as _df_collect_post_detail,
    fetch_profile_via_iesdouyin_api as _df_fetch_profile_via_iesdouyin_api,
    cache_browser_profile as _df_cache_browser_profile,
    merge_cached_profile as _df_merge_cached_profile,
    normalize_bound_post_detail as _df_normalize_bound_post_detail,
    request_browser_result as _df_request_browser_result,
)

class DouyinCollector(BaseCollector):
    platform = "douyin"

    def __init__(
        self,
        browser_fallback: bool = True,
        browser_collect=None,
        browser_collect_detail=None,
        cookie_records: tuple[dict[str, Any], ...] = (),
    ):
        """Configure the optional, dependency-free browser collection fallback."""
        if browser_collect is None or browser_collect_detail is None:
            from ._douyin_browser_transport import (
                collect_account_page,
                collect_post_page,
            )

            if browser_collect is None:
                browser_collect = collect_account_page
            if browser_collect_detail is None:
                browser_collect_detail = collect_post_page
        self.browser_fallback = bool(browser_fallback)
        self._browser_collect = browser_collect
        self._browser_collect_detail = browser_collect_detail
        self._browser_cookie_records = tuple(cookie_records)
        self._collection_coverage: dict[str, Any] = {}
        self._browser_profile_cache: dict[str, dict[str, Any]] = {}
        self._detail_provenance: dict[
            int, tuple[dict[str, Any], tuple[str, ...], bool]
        ] = {}

    def supports(self, url: str) -> bool:
        """仅支持抖音账号主页（含短链 best-effort 解析）；拒绝作品/搜索/其他。"""
        u = sanitize_routing_url(url)
        if u is None:
            return False
        try:
            parsed = urllib.parse.urlsplit(u)
        except ValueError:
            return False
        if parsed.hostname == "v.douyin.com":
            return re.fullmatch(r"/[A-Za-z0-9_-]+/?", parsed.path) is not None
        return canonical_profile_url("douyin", u) is not None

    def canonicalize_profile_url(self, url: str) -> str | None:
        """Resolve a sanitized short link once, then apply strict profile policy."""
        safe_url = sanitize_routing_url(url)
        if safe_url is None:
            return None
        direct = canonical_profile_url("douyin", safe_url)
        if direct is not None:
            return direct
        parsed = urllib.parse.urlsplit(safe_url)
        if (
            parsed.hostname != "v.douyin.com"
            or re.fullmatch(r"/[A-Za-z0-9_-]+/?", parsed.path) is None
        ):
            return None
        return canonical_profile_url("douyin", self._resolve_final_url(safe_url))

    @staticmethod
    def _is_user_url(url: str) -> bool:
        return canonical_profile_url("douyin", url) is not None

    @staticmethod
    def _resolve_final_url(url: str) -> str | None:
        """跟随重定向取最终落点（用于短链判定），不绕过任何保护。"""
        try:
            req = urllib.request.Request(url, headers={"User-Agent": _UA})
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                return resp.geturl()
        except Exception:
            return None

    def _fetch(self, url: str) -> str:
        """urllib 取页面文本；HTTP/网络错误如实上抛对应 stop_reason。"""
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _UA,
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Referer": "https://www.douyin.com/",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                charset = resp.headers.get_content_charset() or "utf-8"
                return resp.read().decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise DouyinError(STOP_LOGIN, f"HTTP 401 需登录: {url}")
            if e.code == 429:
                raise DouyinError(STOP_RATE_LIMITED, f"HTTP {e.code} 请求频率受限: {url}")
            if e.code == 403:
                raise DouyinError(STOP_ACCESS_RESTRICTED, f"HTTP {e.code} 访问受限: {url}")
            if e.code in (404, 410):
                raise DouyinError(
                    STOP_ACCOUNT_UNAVAILABLE, f"HTTP {e.code} 账号/页面不存在: {url}"
                )
            raise DouyinError(STOP_ACCESS_RESTRICTED, f"HTTP {e.code}: {url}")
        except urllib.error.URLError:
            raise DouyinError(
                STOP_ACCESS_RESTRICTED, "网络层错误，未保留远端原因文本"
            )

    def _raise_on_unbypassable_restriction(self, html: str, stage_label: str) -> None:
        restriction = _detect_restriction(html)
        if restriction and not (restriction == STOP_LOGIN and self._browser_cookie_records):
            raise DouyinError(restriction, f"{stage_label}时命中访问限制: {restriction}")

    def check_access(self, url: str) -> dict[str, Any]:
        """返回 {'accessible', 'reason', 'stop_reason'}，不绕过任何保护。"""
        if not self.supports(url):
            return {
                "accessible": False,
                "reason": "URL 不属于支持的抖音账号主页（或为作品/搜索/短链指向作品）",
                "stop_reason": STOP_UNSUPPORTED,
            }
        cookie_login_ok = {
            "accessible": True,
            "reason": "匿名预检命中登录墙，转交用户授权浏览器会话核验",
            "stop_reason": None,
        }
        try:
            html = self._fetch(url)
        except DouyinError as e:
            if e.stop_reason == STOP_LOGIN and self._browser_cookie_records:
                return cookie_login_ok
            return {
                "accessible": False,
                "reason": e.message,
                "stop_reason": e.stop_reason,
            }
        reason = _detect_restriction(html)
        if reason:
            if reason == STOP_LOGIN and self._browser_cookie_records:
                return cookie_login_ok
            return {
                "accessible": False,
                "reason": f"页面命中访问限制标记: {reason}",
                "stop_reason": reason,
            }
        return {
            "accessible": True,
            "reason": "账号主页可访问（是否含可解析数据由采集阶段判定）",
            "stop_reason": None,
        }

    @staticmethod
    def _extract_sec_uid(url: str) -> str | None:
        m = re.search(r"/(?:user|share/user)/([A-Za-z0-9_\-]+)", url)
        return m.group(1) if m else None

    def _fetch_profile_via_iesdouyin_api(self, sec_uid: str, url: str) -> dict[str, Any] | None:
        """fallback 降级调用 iesdouyin 公开 API 提取公开资料。"""
        return _df_fetch_profile_via_iesdouyin_api(self, sec_uid, url, timeout=_TIMEOUT, error_cls=DouyinError)

    def collect_profile(self, url: str) -> dict[str, Any]:
        """采集公开账号信息并归一化为统一 Profile。"""
        if not self.supports(url):
            raise DouyinError(STOP_UNSUPPORTED, f"不支持的账号主页 URL: {url}")
        html = self._fetch(url)
        canonical_key = canonical_profile_url("douyin", url) or ""
        restriction = _detect_restriction(html)
        if restriction:
            if restriction == STOP_LOGIN and self._browser_cookie_records:
                cached = self._browser_profile_cache.get(canonical_key)
                if cached is not None:
                    return self.normalize_profile(dict(cached))
            raise DouyinError(restriction, f"采集资料时命中访问限制: {restriction}")

        data = _extract_render_data(html)
        user = self._find_user(data) if data else None
        if not user:
            cached = self._browser_profile_cache.get(canonical_key)
            if cached is not None:
                return self.normalize_profile(dict(cached))
            self._request_browser_result(url, limit=1, date_range=None)
            cached = self._browser_profile_cache.get(canonical_key)
            if cached is not None:
                return self.normalize_profile(dict(cached))
            raise DouyinError(STOP_PARSER_FAILED, "页面未提供可绑定的账号资料")

        merged = self._merge_cached_profile(url, self._build_profile_raw(url, user))
        if merged is None:
            raise DouyinError(
                STOP_PARSER_FAILED,
                "SSR 账号证据与请求主页不一致，已拒绝输出",
            )
        return merged

    def _merge_cached_profile(self, url: str, profile_raw: Any) -> dict[str, Any] | None:
        return _df_merge_cached_profile(self, url, profile_raw)

    def _cache_browser_profile(self, url: str, profile_raw: Any) -> None:
        return _df_cache_browser_profile(self, url, profile_raw)

    def _request_browser_result(
        self, url: str, limit: int, date_range: tuple[str | None, str | None] | None,
    ):
        return _df_request_browser_result(
            self, url, limit, date_range, browser_error_cls=BrowserError, error_cls=DouyinError,
        )

    def _normalized_posts_from_items(
        self,
        url: str,
        items: list[dict[str, Any]],
        default_source: str,
    ) -> list[dict[str, Any]]:
        posts: list[dict[str, Any]] = []
        for item in items:
            raw = self._build_post_raw(
                url,
                item,
                source=_collection_source(item.get("_collection_source"), default_source),
            )
            trusted_missing = tuple(raw.pop("_trusted_detail_missing_fields", ()))
            duration_not_applicable = bool(
                raw.pop("_trusted_duration_not_applicable", False) is True
            )
            post = self.normalize_post(raw)
            if trusted_missing or duration_not_applicable:
                self._detail_provenance[id(post)] = (
                    post,
                    trusted_missing,
                    duration_not_applicable,
                )
            posts.append(post)
        return posts

    def _take_trusted_detail_provenance(
        self, post: dict[str, Any]
    ) -> tuple[tuple[str, ...], bool] | None:
        entry = self._detail_provenance.pop(id(post), None)
        if entry is None or entry[0] is not post:
            return None
        return entry[1], entry[2]

    def _clear_detail_provenance(self) -> None:
        self._detail_provenance.clear()

    def _retain_detail_provenance(self, posts: Any) -> None:
        exposed = (
            {id(post): post for post in posts if isinstance(post, dict)}
            if isinstance(posts, list)
            else {}
        )
        self._detail_provenance = {
            identity: entry
            for identity, entry in self._detail_provenance.items()
            if exposed.get(identity) is entry[0]
        }

    def _run_isolated_post_batch(
        self, loader: Callable[[], list[dict[str, Any]]]
    ) -> list[dict[str, Any]]:
        self._clear_detail_provenance()
        try:
            posts = loader()
        except Exception as exc:
            self._retain_detail_provenance(getattr(exc, "partial_posts", None))
            raise
        self._retain_detail_provenance(posts)
        return posts

    def _init_collection_coverage(self, **extras: Any) -> dict[str, Any]:
        coverage: dict[str, Any] = dict(extras)
        coverage.setdefault("browser_fallback_requested", self.browser_fallback)
        coverage.setdefault("browser_fallback_launched", False)
        return coverage

    @staticmethod
    def _date_summary(
        posts: list[dict[str, Any]],
        date_range: tuple[str | None, str | None] | None,
    ) -> tuple[list[dict[str, Any]], int]:
        unknown_count = sum(
            DouyinCollector._parse_post_date(post.get("published_at")) is None
            for post in posts
        )
        if date_range is None:
            return list(posts), unknown_count
        return DouyinCollector._filter_by_date(posts, date_range), unknown_count

    def _record_limited_coverage(
        self,
        posts_before_range: list[dict[str, Any]],
        matched_posts: list[dict[str, Any]],
        date_range: tuple[str | None, str | None] | None,
        transport_coverage: Any = None,
        *,
        browser_launched: bool = False,
    ) -> None:
        clean = self._sanitize_collection_coverage(transport_coverage)
        clean = self._init_collection_coverage(**clean)
        if browser_launched:
            clean["browser_fallback_launched"] = True
        _, unknown_count = self._date_summary(posts_before_range, date_range)
        clean.update({
            "requested_all": False,
            "terminal_page_observed": False,
            "is_exhaustive": False,
            "observed_post_count": max(
                clean.get("observed_post_count", 0), len(posts_before_range)
            ),
            "range_filter_applied": date_range is not None,
            "range_match_count": len(matched_posts),
            "range_no_match": bool(
                date_range is not None and posts_before_range and not matched_posts
            ),
        })
        if date_range is not None:
            clean["unknown_date_count"] = max(
                clean.get("unknown_date_count", 0), unknown_count
            )
        self._collection_coverage = self._sanitize_collection_coverage(clean)

    @staticmethod
    def _raise_on_browser_result_errors(
        result: Any,
        *,
        posts: list[dict[str, Any]],
        restriction_prefix: str,
        cleanup_message: str,
        include_raw_diagnostics: bool = True,
    ) -> None:
        raw_diag = getattr(result, "diagnostics", None) if include_raw_diagnostics else None
        if result.restriction:
            raise DouyinError(
                result.restriction,
                f"{restriction_prefix}: {result.restriction}",
                raw=raw_diag,
                partial_posts=posts,
                diagnostic_code=result.diagnostic_code,
            )
        if result.diagnostic_code:
            raise DouyinError(
                STOP_PARSER_FAILED,
                cleanup_message,
                raw=raw_diag,
                partial_posts=posts,
                diagnostic_code=result.diagnostic_code,
            )

    def _collect_posts_via_browser(
        self,
        url: str,
        limit: int,
        date_range: tuple[str | None, str | None] | None,
    ) -> list[dict[str, Any]]:
        """Run the optional browser path and preserve its status semantics."""
        result = self._request_browser_result(url, limit, date_range)
        valid_items = self._validated_aweme_items(result.aweme_items)
        normalized = self._normalized_posts_from_items(
            url, valid_items, str(result.source or "network")
        )
        matched, _ = self._date_summary(normalized, date_range)
        posts = matched[:limit]
        self._record_limited_coverage(
            normalized,
            matched,
            date_range,
            getattr(result, "coverage", {}),
            browser_launched=True,
        )
        self._raise_on_browser_result_errors(
            result,
            posts=posts,
            restriction_prefix="浏览器采集中止",
            cleanup_message="浏览器采集完成，但资源清理失败",
        )
        if result.aweme_items and not valid_items:
            raise DouyinError(
                STOP_PARSER_FAILED,
                "浏览器作品载荷未包含有效的数字平台作品 ID",
                partial_posts=[],
                diagnostic_code="INVALID_PLATFORM_POST_ID",
            )
        if not posts:
            raise DouyinError(
                STOP_PARSER_FAILED,
                "浏览器未识别到可验证的作品结构",
                raw=result.diagnostics,
            )
        return posts

    @staticmethod
    def _sanitize_collection_coverage(value: Any) -> dict[str, Any]:
        """Keep only the bounded coverage ledger; never retain transport secrets."""
        return sanitize_collection_coverage(value, include_evidence_access=True)

    def get_collection_coverage(self) -> dict[str, Any]:
        return dict(self._collection_coverage)

    def collect_all_post_list(
        self,
        url: str,
        date_range: tuple[str | None, str | None] | None = None,
        max_items: int = PUBLIC_ALL_DEFAULT_MAX_ITEMS,
        max_seconds: float = PUBLIC_ALL_DEFAULT_MAX_SECONDS,
        max_scrolls: int = PUBLIC_ALL_DEFAULT_MAX_SCROLLS,
    ) -> list[dict[str, Any]]:
        """Run one isolated all-post batch and retain only its returned evidence."""
        return self._run_isolated_post_batch(
            lambda: self._collect_all_post_list_current(
                url,
                date_range=date_range,
                max_items=max_items,
                max_seconds=max_seconds,
                max_scrolls=max_scrolls,
            )
        )

    def _collect_all_post_list_current(
        self,
        url: str,
        date_range: tuple[str | None, str | None] | None = None,
        max_items: int = PUBLIC_ALL_DEFAULT_MAX_ITEMS,
        max_seconds: float = PUBLIC_ALL_DEFAULT_MAX_SECONDS,
        max_scrolls: int = PUBLIC_ALL_DEFAULT_MAX_SCROLLS,
    ) -> list[dict[str, Any]]:
        """Passively observe public post-list pages until a verified terminal page."""
        self._collection_coverage = {}
        if not self.supports(url):
            raise DouyinError(STOP_UNSUPPORTED, f"不支持的账号主页 URL: {url}")
        max_items, max_seconds, max_scrolls = validate_public_all_budgets(
            max_items, max_seconds, max_scrolls
        )
        self._collection_coverage = self._init_collection_coverage(
            requested_all=True,
            max_items=max_items,
        )
        if not self.browser_fallback:
            raise DouyinError(
                STOP_PARSER_FAILED,
                "全量作品采集需要启用公开浏览器传输层",
                diagnostic_code="BROWSER_DISABLED",
            )
        self._collection_coverage["browser_fallback_launched"] = True
        try:
            request: dict[str, Any] = {
                "url": url,
                "limit": max_items,
                "date_range": date_range,
                "all_posts": True,
                "max_seconds": max_seconds,
                "max_scrolls": max_scrolls,
            }
            if self._browser_cookie_records:
                request["cookie_records"] = self._browser_cookie_records
            result = self._browser_collect(**request)
        except Exception as exc:
            raise DouyinError(
                STOP_PARSER_FAILED,
                "抖音全量浏览器采集失败",
                diagnostic_code="BROWSER_TRANSPORT_FAILED",
            ) from exc

        self._cache_browser_profile(url, getattr(result, "profile_raw", None))
        self._collection_coverage = self._sanitize_collection_coverage(
            getattr(result, "coverage", {})
        )
        self._collection_coverage.setdefault("browser_fallback_requested", True)
        self._collection_coverage["browser_fallback_launched"] = True
        self._collection_coverage["max_items"] = max_items
        valid_items = self._validated_aweme_items(result.aweme_items)
        normalized = self._normalized_posts_from_items(
            url, valid_items, str(result.source or "network")
        )
        matched, unknown_count = self._date_summary(normalized, date_range)
        posts = matched[:max_items]
        self._collection_coverage["observed_post_count"] = max(
            self._collection_coverage.get("observed_post_count", 0),
            len(valid_items),
        )
        if date_range is not None:
            self._collection_coverage["unknown_date_count"] = max(
                self._collection_coverage.get("unknown_date_count", 0),
                unknown_count,
            )
        self._collection_coverage["range_filter_applied"] = date_range is not None
        self._collection_coverage["range_match_count"] = len(matched)
        self._collection_coverage["range_no_match"] = bool(
            date_range is not None and valid_items and not posts
        )

        self._raise_on_browser_result_errors(
            result,
            posts=posts,
            restriction_prefix="浏览器全量采集中止",
            cleanup_message="全量作品采集完成，但资源清理失败",
            include_raw_diagnostics=False,
        )
        if result.aweme_items and not valid_items:
            self._collection_coverage["terminal_page_observed"] = False
            self._collection_coverage["is_exhaustive"] = False
            raise DouyinError(
                STOP_PARSER_FAILED,
                "浏览器作品载荷未包含有效的数字平台作品 ID",
                partial_posts=[],
                diagnostic_code="INVALID_PLATFORM_POST_ID",
            )
        if not self._collection_coverage.get("is_exhaustive", False):
            raise DouyinError(
                STOP_PARSER_FAILED,
                "全量作品采集在安全边界停止，结果不具完备性",
                partial_posts=posts,
                diagnostic_code="ALL_POSTS_INCOMPLETE",
            )
        if not valid_items:
            raise DouyinError(
                STOP_NO_PUBLIC_CONTENT,
                "公开作品列表已到末页，账号没有可验证的公开作品",
                partial_posts=[],
            )
        return posts

    def collect_post_list(
        self,
        url: str,
        limit: int = PUBLIC_LIMIT_DEFAULT,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Run one isolated limited batch and retain only its returned evidence."""
        return self._run_isolated_post_batch(
            lambda: self._collect_post_list_current(url, limit=limit, date_range=date_range)
        )

    def _collect_post_list_current(
        self,
        url: str,
        limit: int = PUBLIC_LIMIT_DEFAULT,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """采集作品摘要列表（标记 is_pinned），归一化后返回。"""
        self._collection_coverage = self._init_collection_coverage()
        limit = validate_public_limit(limit)
        if not self.supports(url):
            raise DouyinError(STOP_UNSUPPORTED, f"不支持的账号主页 URL: {url}")
        html = self._fetch(url)
        self._raise_on_unbypassable_restriction(html, "采集列表")

        data = _extract_render_data(html)
        expected_sec_uid = self._extract_sec_uid(url)
        aweme_list = (
            self._find_aweme_list(data, expected_sec_uid)
            if data is not None and expected_sec_uid is not None
            else None
        )
        if data is None or aweme_list is None:
            return self._collect_posts_via_browser(url, limit, date_range)
        if len(aweme_list) == 0:
            raise DouyinError(STOP_NO_PUBLIC_CONTENT, "账号主页明确显示没有公开作品")

        valid_items = self._validated_aweme_items(aweme_list)
        if aweme_list and not valid_items:
            raise DouyinError(
                STOP_PARSER_FAILED,
                "SSR 作品载荷未包含有效的数字平台作品 ID",
                partial_posts=[],
                diagnostic_code="INVALID_PLATFORM_POST_ID",
            )
        ssr_items = [{**item, "_collection_source": "list"} for item in valid_items]
        normalized = self._normalized_posts_from_items(url, ssr_items, "list")
        matched, _ = self._date_summary(normalized, date_range)

        if len(matched) >= limit or not self.browser_fallback:
            self._record_limited_coverage(normalized, matched, date_range)
            return matched[:limit]

        result = self._request_browser_result(url, limit, date_range)
        browser_items = self._validated_aweme_items(result.aweme_items)
        browser_payload_invalid = bool(result.aweme_items and not browser_items)
        fallback_source = _collection_source(result.source, "network")
        prepared_browser_items = [
            {
                **item,
                "_collection_source": _collection_source(
                    item.get("_collection_source"), fallback_source
                ),
            }
            for item in browser_items
        ]
        merged_items = self._validated_aweme_items(ssr_items + prepared_browser_items)
        merged_normalized = self._normalized_posts_from_items(url, merged_items, "list")
        merged_matched, _ = self._date_summary(merged_normalized, date_range)
        posts = merged_matched[:limit]
        self._record_limited_coverage(
            merged_normalized,
            merged_matched,
            date_range,
            getattr(result, "coverage", {}),
            browser_launched=True,
        )
        self._raise_on_browser_result_errors(
            result,
            posts=posts,
            restriction_prefix="浏览器采集中止",
            cleanup_message="浏览器采集完成，但资源清理失败",
        )
        if browser_payload_invalid:
            raise DouyinError(
                STOP_PARSER_FAILED,
                "浏览器作品载荷未包含有效的数字平台作品 ID",
                partial_posts=posts,
                diagnostic_code="INVALID_PLATFORM_POST_ID",
            )
        return posts

    @classmethod
    def _validated_aweme_items(cls, items: Any) -> list[dict[str, Any]]:
        """Keep numeric platform items and fill duplicate gaps without overwrites."""
        by_id: dict[str, dict[str, Any]] = {}
        if not isinstance(items, list):
            return []
        for item in items:
            if not isinstance(item, dict):
                continue
            post_id = str(item.get("aweme_id") or item.get("aweme_id_str") or "")
            if re.fullmatch(r"\d+", post_id) is None:
                continue
            if post_id not in by_id:
                by_id[post_id] = copy.deepcopy(item)
            else:
                cls._merge_missing_values(by_id[post_id], item)
        return list(by_id.values())

    @classmethod
    def _merge_missing_values(cls, target: dict[str, Any], incoming: dict[str, Any]) -> None:
        merge_missing_dict(target, incoming, treat_empty_dict_missing=True)

    @staticmethod
    def _missing_value(value: Any) -> bool:
        return value is None or value == "" or value == [] or value == {}

    def _normalize_bound_post_detail(
        self, canonical_url: str, aweme: Any, *, source: str,
    ) -> dict[str, Any]:
        """Normalize one detail only when raw and normalized identities agree."""
        return _df_normalize_bound_post_detail(self, canonical_url, aweme, source=source, error_cls=DouyinError)

    def collect_post_detail(self, post_url: str) -> dict[str, Any]:
        """采集单条作品详情并归一化。播放数可能不公开 → views=None。"""
        return _df_collect_post_detail(self, post_url, error_cls=DouyinError)

    def collect_comments(self, post_url: str, limit: int = 20) -> list[dict[str, Any]]:
        """公开评论采样；区分明确空结果与不可用，均不绕过保护。"""
        return _df_collect_comments(self, post_url, limit=limit, error_cls=DouyinError)

    # ----------------------------------------------------------------------
    # 内部解析（best-effort，安全取值）
    # ----------------------------------------------------------------------
    def _find_user(self, data: dict) -> dict | None: return _dh_find_user(data)
    def _find_aweme_list(self, data: dict, expected_sec_uid: str | None = None) -> list | None: return _dh_find_aweme_list(self, data, expected_sec_uid)
    @staticmethod
    def _aweme_detail_candidates(data: dict) -> list[dict[str, Any]]: return _dh_aweme_detail_candidates(data)
    @staticmethod
    def _post_detail_identity_conflicts(canonical_url: str, aweme: dict[str, Any]) -> bool: return _dh_post_detail_identity_conflicts(canonical_url, aweme)
    def _find_aweme_detail(self, data: dict, expected_post_id: str) -> dict | None: return _dh_find_aweme_detail(data, expected_post_id)
    def _find_comments(self, data: dict) -> list | None: return _dh_find_comments(data)
    @staticmethod
    def _search_key(node: Any, key: str, _depth: int = 0) -> Any: return _dh_search_key(node, key, _depth)
    @staticmethod
    def _search_list_of_key(node: Any, key: str, _depth: int = 0) -> list | None: return _dh_search_list_of_key(node, key, _depth)
    @staticmethod
    def _build_profile_raw(url: str, user: dict) -> dict: return _dh_build_profile_raw(url, user)
    @staticmethod
    def _extract_verified(user: dict) -> bool | str | None: return _dh_extract_verified(user)
    @staticmethod
    def _build_post_raw(url: str, aweme: dict, source: str) -> dict: return _dh_build_post_raw(url, aweme, source)
    @staticmethod
    def _parse_post_date(iso: Any) -> datetime | None: return _dh_parse_post_date(iso)
    @staticmethod
    def _filter_by_date(posts: list[dict], date_range: tuple[str | None, str | None]) -> list[dict]: return _dh_filter_by_date(posts, date_range)
