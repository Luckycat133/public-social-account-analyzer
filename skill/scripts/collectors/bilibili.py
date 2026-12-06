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


from ._bilibili_session import (
    BilibiliError, _TransportError, get_mixin_key, enc_wbi,
    _stop_reason_for_code, _backoff, _is_platform_protection,
    _set_diagnostic, _discovery_ledger, _dynamic_ledger, Session,
)
from ._bilibili_transform import (
    _date_matches,
    _build_profile_raw, _copyright_repost, _normalize_typeid, _partition_evidence,
    _post_field_visibility, _assemble_bilibili_post_raw,
    _build_post_raw_from_medialist, _build_post_raw_from_vlist, _build_post_raw_from_view,
    _empty_post, _extract_dynamic_card, _build_dynamic_raw,
)

def _parse_duration(v: Any) -> int | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    if ":" in s:
        sec = 0
        for p in s.split(":"):
            sec = sec * 60 + int(p)
        return sec
    return _int(s)


def _mid_from_url(url: str) -> str:
    m = re.search(r"bilibili\.com/(?:space/)?(\d+)", url)
    if not m:
        raise BilibiliError(STOP_UNSUPPORTED, f"无法从 URL 解析 UID: {url}")
    return m.group(1)


def _mark_post_metric_state(
    post: dict, *, status: str, metric_key: str, metric_value: str
) -> None:
    post["collection_status"] = status
    metrics = post.get("platform_metrics")
    metrics = dict(metrics) if isinstance(metrics, dict) else {}
    metrics[metric_key] = metric_value
    post["platform_metrics"] = metrics


def _mark_detail_unavailable(post: dict) -> None:
    """Keep list evidence while declaring that detail enrichment failed."""
    _mark_post_metric_state(
        post, status="PARTIAL", metric_key="detail_status", metric_value="UNAVAILABLE"
    )


def _mark_post_deleted(post: dict) -> None:
    """Keep stale list evidence while recording an explicit deleted detail."""
    _mark_post_metric_state(
        post, status="DELETED", metric_key="detail_status", metric_value="DELETED"
    )


def _mark_tags_unavailable(post: dict) -> None:
    """Declare optional tag enrichment incomplete without losing list data."""
    _mark_post_metric_state(
        post, status="PARTIAL", metric_key="tags_status", metric_value="UNAVAILABLE"
    )


def _raise_with_partial_posts(
    error: BilibiliError,
    posts: list[dict],
    current: dict | None = None,
) -> None:
    partial_posts = list(posts)
    if current is not None:
        partial_posts.append(current)
    error.partial_posts = partial_posts
    raise error


def _entry_post_id(entry: dict) -> str:
    post_id = entry.get("bvid") or entry.get("bv_id") or str(entry.get("aid") or "")
    return "" if post_id == "None" else str(post_id)


def _deduplicate_by_key(
    items: list[dict], key_fn: Callable[[dict], str]
) -> list[dict]:
    unique: list[dict] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        post_id = key_fn(item)
        if not post_id or post_id in seen:
            continue
        seen.add(post_id)
        unique.append(item)
    return unique


def _deduplicate_discovery_entries(entries: list[dict]) -> list[dict]:
    """Keep the first public observation for each post before enrichment."""
    return _deduplicate_by_key(entries, _entry_post_id)


def _deduplicate_dynamic_cards(cards: list[dict]) -> list[dict]:
    """Keep the first dynamic observation for each BV before merging."""
    return _deduplicate_by_key(
        cards,
        lambda card: card["bvid"] if isinstance(card.get("bvid"), str) else "",
    )


# --------------------------------------------------------------------------
# 适配器
# --------------------------------------------------------------------------
class BilibiliCollector(BaseCollector):
    platform = "bilibili"

    def __init__(
        self,
        browser_fallback: bool | None = None,
        cookie_records: tuple[dict[str, Any], ...] = (),
    ):
        self.browser_fallback = browser_fallback
        self._cookie_records = tuple(cookie_records)
        self._task_session: Session | None = None
        self._cached_profile_card: dict | None = None
        self._collection_coverage: dict[str, Any] = {}
        self._skip_optional_tags = False

    def _new_session(self) -> Session:
        """Return the collector task's single shared session."""
        if self._task_session is None:
            self._task_session = Session(
                browser_fallback=self.browser_fallback,
                cookie_records=self._cookie_records,
            )
        return self._task_session

    def get_collection_coverage(self) -> dict[str, Any]:
        """Return a copy of the safe regular/dynamic observation ledger."""
        return dict(self._collection_coverage)

    def supports(self, url: str) -> bool:
        if not isinstance(url, str):
            return False
        return bool(re.fullmatch(
            r"https?://space\.bilibili\.com/\d+/?(?:\?[^#/]*)?(?:#[^/]*)?",
            url.strip(),
        ))

    def check_access(self, url: str) -> dict:
        mid = _mid_from_url(url)
        s = self._new_session()
        s.ensure_buvid()
        self._collection_coverage = {
            "regular_observed_count": 0,
            "dynamic_status": "NOT_ATTEMPTED",
            "dynamic_observed_count": 0,
        }
        last: BilibiliError | None = None
        for path, params in (
            ("/x/web-interface/card", {"mid": mid}),
            ("/x/relation/stat", {"mid": mid}),
        ):
            try:
                data = s.get_json(path, params, retry=2)
            except BilibiliError as e:
                last = e
                if _is_platform_protection(e):
                    break
                continue
            code = data.get("code")
            if code == 0:
                if path == "/x/web-interface/card":
                    self._cached_profile_card = data
                return {"accessible": True, "status": "normal", "stop_reason": None}
            if code == -404:
                return {
                    "accessible": False,
                    "status": "account_not_exist",
                    "stop_reason": STOP_ACCOUNT_UNAVAILABLE,
                }
            last = BilibiliError(_stop_reason_for_code(code), f"{path} code={code}")
        return {
            "accessible": False,
            "status": "restricted",
            "stop_reason": (last.stop_reason if last else STOP_ACCESS_RESTRICTED),
            "diagnostic_code": DIAG_PROFILE_ACCESS,
            "platform_response_code": (
                last.platform_response_code if last is not None else None
            ),
        }

    def collect_profile(self, url: str) -> dict:
        mid = _mid_from_url(url)
        s = self._new_session()
        s.ensure_buvid()
        card = self._cached_profile_card
        if card is None:
            card = s.get_json("/x/web-interface/card", {"mid": mid})
            self._cached_profile_card = card
        return self.normalize_profile(_build_profile_raw(mid, card, None, None))

    def _normalize_discovery_entries(
        self,
        entries: list[dict],
        source: str,
        account_url: str,
        pinned_observed: bool,
        pinned_bvid: str | None,
    ) -> list[dict]:
        """Normalize already-observed list pages without making more requests."""
        posts: list[dict] = []
        for entry in _deduplicate_discovery_entries(entries):
            bvid = _entry_post_id(entry)
            if not bvid:
                continue
            if source == "medialist":
                base = _build_post_raw_from_medialist(entry, account_url)
            elif source == "arc":
                base = _build_post_raw_from_vlist(entry, account_url)
                _mark_detail_unavailable(base)
            else:
                base = _empty_post(str(bvid))
                _mark_detail_unavailable(base)
            if pinned_observed:
                base["is_pinned"] = bool(pinned_bvid is not None and bvid == pinned_bvid)
            base["field_visibility"] = _post_field_visibility(base)
            posts.append(self.normalize_post(base))
        return posts

    def _merge_dynamic_cards(
        self,
        posts: list[dict],
        cards: list[dict],
        *,
        pinned_observed: bool,
        pinned_bvid: str | None,
    ) -> list[dict]:
        """Merge dynamic evidence by BV without duplicating regular posts."""
        by_id = {
            str(post.get("post_id")): post
            for post in posts
            if post.get("post_id") is not None
        }
        for card in _deduplicate_dynamic_cards(cards):
            dynamic_post = self.normalize_post(_build_dynamic_raw(card))
            post_id = str(dynamic_post.get("post_id") or "")
            if not post_id:
                continue
            existing = by_id.get(post_id)
            if existing is not None:
                existing_metrics = existing.get("platform_metrics")
                existing_metrics = (
                    dict(existing_metrics) if isinstance(existing_metrics, dict) else {}
                )
                dynamic_metrics = dynamic_post.get("platform_metrics") or {}
                existing_metrics["appeared_in_dynamic_feed"] = True
                existing_metrics["dynamic"] = dynamic_metrics.get("dynamic")
                if dynamic_metrics.get("collection_evidence_status") == "OBSERVED":
                    existing_metrics["collection_evidence_status"] = "OBSERVED"
                elif existing_metrics.get("collection_evidence_status") in {None, "UNAVAILABLE"}:
                    existing_metrics["collection_evidence_status"] = (
                        dynamic_metrics.get("collection_evidence_status")
                    )
                for key in ("is_in_collection", "series_name", "season_id"):
                    if existing_metrics.get(key) is None:
                        existing_metrics[key] = dynamic_metrics.get(key)
                existing["platform_metrics"] = existing_metrics
                continue
            if pinned_observed:
                dynamic_post["is_pinned"] = bool(
                    pinned_bvid is not None and post_id == pinned_bvid
                )
                dynamic_post["field_visibility"]["is_pinned"] = "visible"
            posts.append(dynamic_post)
            by_id[post_id] = dynamic_post
        return posts

    @staticmethod
    def _sort_posts(posts: list[dict]) -> None:
        posts.sort(
            key=lambda post: (
                post.get("published_at") is not None,
                post.get("published_at") or "",
            ),
            reverse=True,
        )

    def collect_post_list(
        self,
        url: str,
        limit: int = PUBLIC_LIMIT_DEFAULT,
        date_range=None,
        *,
        _complete_mode: bool = False,
    ) -> list:
        limit = (
            validate_public_all_max_items(limit)
            if _complete_mode
            else validate_public_limit(limit)
        )
        mid = _mid_from_url(url)
        s = self._new_session()
        s.ensure_buvid()
        self._collection_coverage = {
            "regular_observed_count": 0,
            "dynamic_status": "NOT_ATTEMPTED",
            "dynamic_observed_count": 0,
            "buvid_established": getattr(s, "_buvid_established", None),
        }

        pinned_observed, pinned_bvid = False, None
        entries = None
        source = None
        for cand_source, method_name, diag_code in (
            ("medialist", "discover_medialist", DIAG_MEDIALIST_DISCOVERY),
            ("arc", "discover_arc", DIAG_ARC_DISCOVERY),
        ):
            if entries:
                break
            discover_fn = getattr(s, method_name)
            try:
                entries = (
                    discover_fn(mid, limit, date_range=date_range)
                    if date_range
                    else discover_fn(mid, limit)
                )
                source = cand_source
            except BilibiliError as error:
                _set_diagnostic(error, diag_code)
                if _is_platform_protection(error):
                    partial_entries = _deduplicate_discovery_entries(
                        error.partial_entries
                    )
                    self._collection_coverage.update({
                        "regular_source": cand_source,
                        "regular_observed_count": len(partial_entries),
                    })
                    error.partial_posts = self._normalize_discovery_entries(
                        partial_entries,
                        cand_source,
                        url,
                        pinned_observed,
                        pinned_bvid,
                    )
                    raise
                entries = None

        if not entries or source is None:
            raise BilibiliError(
                STOP_NO_PUBLIC_CONTENT,
                "常规投稿列表未返回可验证作品",
                diagnostic_code=DIAG_ARC_DISCOVERY,
            )

        entries = _deduplicate_discovery_entries(entries)
        self._collection_coverage.update({
            "regular_source": source,
            "regular_observed_count": len(entries),
        })
        discovery_coverage = getattr(s, "get_discovery_coverage", None)
        if callable(discovery_coverage):
            self._collection_coverage.update(discovery_coverage())

        try:
            pinned_result = s.collect_pinned(mid)
        except BilibiliError as error:
            _set_diagnostic(error, DIAG_PINNED_DISCOVERY)
            error.partial_posts = self._normalize_discovery_entries(
                entries, source, url, pinned_observed, pinned_bvid
            )
            raise
        if (
            isinstance(pinned_result, tuple)
            and len(pinned_result) == 2
            and isinstance(pinned_result[0], bool)
        ):
            pinned_observed, pinned_bvid = pinned_result
        elif isinstance(pinned_result, str) and pinned_result.strip():
            pinned_observed, pinned_bvid = True, pinned_result.strip()

        posts = []
        for e in entries[:limit]:
            bvid = _entry_post_id(e)
            if not bvid:
                continue
            if source == "medialist":
                base = _build_post_raw_from_medialist(e, url)
            elif "title" in e or "play" in e:
                base = _build_post_raw_from_vlist(e, url)
                try:
                    v = s.get_json("/x/web-interface/view", {"bvid": bvid})
                    view_data = v.get("data") if isinstance(v, dict) else None
                    if v.get("code") == 0 and isinstance(view_data, dict):
                        base = _build_post_raw_from_view(view_data, url)
                    elif v.get("code") == -404:
                        _mark_post_deleted(base)
                    else:
                        _mark_detail_unavailable(base)
                except BilibiliError as error:
                    _set_diagnostic(error, DIAG_VIEW_DETAIL)
                    if _is_platform_protection(error):
                        _mark_detail_unavailable(base)
                        _raise_with_partial_posts(error, posts, self.normalize_post(base))
                    if error.stop_reason == STOP_ACCOUNT_UNAVAILABLE:
                        _mark_post_deleted(base)
                    else:
                        _mark_detail_unavailable(base)
                except Exception:
                    _mark_detail_unavailable(base)
            else:
                base = _empty_post(bvid)
                _mark_detail_unavailable(base)

            if pinned_observed:
                base["is_pinned"] = bool(pinned_bvid is not None and bvid == pinned_bvid)
            base["field_visibility"] = _post_field_visibility(base)
            posts.append(self.normalize_post(base))

        self._sort_posts(posts)
        if not posts:
            raise BilibiliError(
                STOP_NO_PUBLIC_CONTENT,
                f"两条常规列表路径均无可用投稿 (mid={mid})",
            )

        posts_before_range = list(posts)
        if date_range and posts:
            posts = [
                p
                for p in posts
                if in_date_range(p.get("published_at"), date_range, allow_unknown=True)
            ]
        self._collection_coverage["range_filter_applied"] = bool(date_range)
        self._collection_coverage["range_match_count"] = len(posts)
        self._collection_coverage["range_no_match"] = bool(
            date_range is not None and posts_before_range and not posts
        )

        posts = posts[:limit]
        for post in posts:
            if self._skip_optional_tags:
                _mark_tags_unavailable(post)
                continue
            if str(post.get("collection_status") or "").upper() == "DELETED":
                continue
            post_id = str(post.get("post_id") or "")
            if not post_id:
                continue
            try:
                api_tags = s.collect_tags(post_id)
            except BilibiliError as error:
                _set_diagnostic(error, DIAG_TAG_ENRICHMENT)
                if _is_platform_protection(error):
                    _mark_tags_unavailable(post)
                    error.partial_posts = list(posts)
                    raise
                api_tags = []
            except Exception:
                api_tags = []
            if not api_tags:
                continue
            base_tags = post.get("hashtags") or []
            if isinstance(base_tags, str):
                base_tags = [
                    tag for tag in base_tags.replace("|", ",").split(",") if tag.strip()
                ]
            merged = list(base_tags)
            for tag in api_tags:
                if tag and tag not in merged:
                    merged.append(tag)
            post["hashtags"] = merged
        return posts

    def collect_all_post_list(
        self,
        url: str,
        date_range=None,
        max_items: int = PUBLIC_ALL_DEFAULT_MAX_ITEMS,
        max_seconds: float = 1_800.0,
        max_scrolls: int = 2_000,
    ) -> list[dict]:
        """Collect Bilibili posts to a terminal page within bounded budgets."""
        max_items, max_seconds, max_scrolls = validate_public_all_budgets(
            max_items, max_seconds, max_scrolls
        )
        del max_seconds, max_scrolls
        self._skip_optional_tags = True
        try:
            observed_posts = self.collect_post_list(
                url, limit=max_items, date_range=None, _complete_mode=True
            )
        finally:
            self._skip_optional_tags = False
        posts = [
            post
            for post in observed_posts
            if _date_matches(post.get("published_at"), date_range)
        ]
        terminal = self._collection_coverage.get("terminal_page_observed") is True
        self._collection_coverage.update({
            "requested_all": True,
            "max_items": max_items,
            "observed_post_count": len(observed_posts),
            "is_exhaustive": bool(terminal),
            "range_filter_applied": date_range is not None,
            "range_match_count": len(posts),
            "range_no_match": bool(
                date_range is not None and observed_posts and not posts
            ),
        })
        return posts

    def collect_post_detail(self, post_url: str) -> dict:
        canonical_url = canonical_item_url("bilibili", post_url)
        if canonical_url is None:
            raise BilibiliError(STOP_UNSUPPORTED, "无法解析公开 BV URL")
        bv = canonical_url.rsplit("/", 1)[-1]
        s = self._new_session()
        s.ensure_buvid()
        data = s.get_json("/x/web-interface/view", {"bvid": bv})
        if data.get("code") != 0:
            s.raise_for_task(
                _stop_reason_for_code(data.get("code")),
                f"view 失败: {data.get('message')}",
                data,
            )
        view_data = data.get("data")
        if not view_data:
            raise BilibiliError(STOP_PARSER_FAILED, "view 响应数据为空")
        return self.normalize_post(_build_post_raw_from_view(view_data, canonical_url))

    def collect_comments(self, post_url: str, limit: int = 20) -> list[dict]:
        """取公开评论；仅明确成功的空 replies 可返回空列表。"""
        canonical_url = canonical_item_url("bilibili", post_url)
        if canonical_url is None:
            raise BilibiliError(STOP_COMMENTS_UNAVAILABLE, "公开评论采样不可用")
        bvid = canonical_url.rsplit("/", 1)[-1]
        session = self._new_session()
        try:
            session._raise_if_blocked()
            session.ensure_buvid()
            view = session.get_json("/x/web-interface/view", {"bvid": bvid}, retry=2)
            view_data = view.get("data")
            aid = view_data.get("aid") if isinstance(view_data, dict) else None
            if isinstance(aid, bool) or not isinstance(aid, int) or aid <= 0:
                raise BilibiliError(STOP_COMMENTS_UNAVAILABLE, "公开评论采样不可用")
            data = session.get_json(
                "/x/v2/reply",
                {"type": 1, "oid": aid, "mode": 3, "next": 0},
                referer=canonical_url,
                retry=2,
            )
            if not isinstance(data, dict) or data.get("code") != 0:
                if isinstance(data, dict) and data.get("code") is not None:
                    session.raise_for_task(
                        _stop_reason_for_code(data.get("code")),
                        "公开评论请求被平台拒绝",
                    )
                raise BilibiliError(STOP_COMMENTS_UNAVAILABLE, "公开评论采样不可用")
            payload = data.get("data")
            if not isinstance(payload, dict) or "replies" not in payload:
                raise BilibiliError(STOP_COMMENTS_UNAVAILABLE, "公开评论采样不可用")
            replies = payload.get("replies")
            if not isinstance(replies, list):
                raise BilibiliError(STOP_COMMENTS_UNAVAILABLE, "公开评论采样不可用")
            return [
                {
                    "comment_id": r.get("rpid"),
                    "post_id": bvid,
                    "author": (r.get("member") or {}).get("uname"),
                    "text": (r.get("content") or {}).get("message"),
                    "likes": r.get("like"),
                    "published_at": _to_iso(r.get("ctime")),
                    "collected_at": _now_iso(),
                }
                for r in replies[:limit]
            ]
        except BilibiliError as error:
            if _is_platform_protection(error):
                raise
            raise BilibiliError(STOP_COMMENTS_UNAVAILABLE, "公开评论采样不可用") from None
        except Exception:
            raise BilibiliError(STOP_COMMENTS_UNAVAILABLE, "公开评论采样不可用") from None

    def collect_dynamics(self, url: str, limit: int = 30) -> list[dict]:
        """采集空间动态中的视频类动态（content_type=dynamic）。"""
        mid = _mid_from_url(url)
        s = self._new_session()
        s.ensure_buvid()
        cards = s.discover_dynamics(mid, limit)
        return [self.normalize_post(_build_dynamic_raw(c)) for c in cards]


# --------------------------------------------------------------------------
# 内部构建（统一字段名，供 base.normalize_* 使用）
# --------------------------------------------------------------------------
