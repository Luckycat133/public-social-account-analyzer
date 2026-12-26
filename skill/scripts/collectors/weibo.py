"""微博公开账号采集适配器（P1 默认启用，可通过 WEIBO_COLLECTOR_ENABLED=0 停用）。"""
from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any

from ._constants import (
    BEIJING_TZ,
    PUBLIC_LIMIT_DEFAULT,
    STOP_ACCESS_RESTRICTED,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_LOGIN,
    STOP_NO_PUBLIC_CONTENT,
    STOP_PARSER_FAILED,
    STOP_RATE_LIMITED,
    STOP_UNSUPPORTED,
    STOP_VERIFICATION,
    validate_public_limit,
)
from ._cookie_http import fetch_platform_text
from ._utils import (
    extract_hashtags as _extract_hashtags,
    post_in_requested_window,
    now_iso as _now_iso,
    optional_public_bool,
    parse_int as _int,
    visibility_map,
)
from .base import BaseCollector, StopReasonRuntimeError
from .url_policy import canonical_item_url, canonical_profile_url

# P1 平台默认启用；环境变量只允许显式关闭，不能让未设置时静默失效。
ENABLED = os.environ.get("WEIBO_COLLECTOR_ENABLED", "1") != "0"

PLATFORM = "weibo"

# 微博 stop_reason 取值严格对齐 references/exceptions.md 枚举（字符串值一致）
ADAPTER_UNAVAILABLE = "ADAPTER_UNAVAILABLE"
LOGIN_REQUIRED = STOP_LOGIN
VERIFICATION_REQUIRED = STOP_VERIFICATION
ACCOUNT_UNAVAILABLE = STOP_ACCOUNT_UNAVAILABLE
ACCESS_RESTRICTED = STOP_ACCESS_RESTRICTED
RATE_LIMITED = STOP_RATE_LIMITED
PARSER_FAILED = STOP_PARSER_FAILED
NO_PUBLIC_CONTENT = STOP_NO_PUBLIC_CONTENT
UNSUPPORTED_PLATFORM = STOP_UNSUPPORTED

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://weibo.com/",
    "Accept": "application/json, text/plain, */*",
}

_RE_UID = re.compile(r"^https?://weibo\.com/u/(\d+)(?:[/?].*)?$", re.IGNORECASE)
_RE_NAME = re.compile(r"^https?://weibo\.com/([A-Za-z0-9_\-]+)", re.IGNORECASE)

_RESERVED_SEGMENTS = frozenset({
    "search", "explore", "hot", "topic", "pub", "home", "login", "signup",
    "help", "about", "m", "p", "s", "wbprofile", "compose", "api", "comments",
    "attitude", "i", "fav", "tv",
})


def _optional_public_bool(mapping: dict, key: str) -> bool | None:
    return optional_public_bool(mapping.get(key)) if key in mapping else None


class WeiboError(StopReasonRuntimeError):
    """携带 stop_reason 的微博采集错误。"""


def _http_get_text(
    url: str, cookie_records: tuple[dict[str, Any], ...] = ()
) -> str:
    return fetch_platform_text(
        url,
        platform=PLATFORM,
        headers=_HEADERS,
        cookie_records=cookie_records,
        timeout=15,
        error_type=WeiboError,
        platform_label="微博",
    )


def _parse_json_response(data: dict) -> dict:
    """Map the platform's explicit JSON login marker before data parsing."""
    login_url = data.get("url")
    if data.get("ok") == -100 and isinstance(login_url, str) and "login" in login_url:
        raise WeiboError(LOGIN_REQUIRED, "微博公开接口要求登录")
    return data


def _http_get_json(
    url: str, cookie_records: tuple[dict[str, Any], ...] = ()
) -> dict:
    raw = _http_get_text(url, cookie_records)
    try:
        return _parse_json_response(json.loads(raw))
    except json.JSONDecodeError:
        low = raw.lower()
        if "passport" in low or "登录" in raw or "login" in low:
            raise WeiboError(LOGIN_REQUIRED, "微博返回登录页而非 JSON，需登录") from None
        raise WeiboError(PARSER_FAILED, "微博返回非 JSON，解析失败") from None


def _strip_html(html_text: str) -> str:
    if not html_text:
        return ""
    return html.unescape(re.sub(r"<[^>]+>", "", html_text)).strip()


def _parse_weibo_time(s: Any) -> str | None:
    """best-effort 解析微博 created_at 为 ISO(+08:00)。无法解析返回 None。"""
    if not s or not isinstance(s, str):
        return None
    s = s.strip()
    if re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?",
        s,
    ):
        try:
            exact = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if exact.tzinfo is None:
                exact = exact.replace(tzinfo=BEIJING_TZ)
            return exact.astimezone(BEIJING_TZ).isoformat()
        except (ValueError, OverflowError):
            return None
    now = datetime.now(BEIJING_TZ)
    for pattern, unit in (
        (r"^(\d+)\s*分钟前$", "minutes"),
        (r"^(\d+)\s*小时前$", "hours"),
        (r"^(\d+)\s*天前$", "days"),
    ):
        m = re.match(pattern, s)
        if m:
            return (now - timedelta(**{unit: int(m.group(1))})).isoformat()
    if s in ("刚刚", "刚才"):
        return now.isoformat()
    m = re.match(r"^(今天|昨天|前天)\s*(\d{1,2}:\d{2})$", s)
    if m:
        days = {"今天": 0, "昨天": 1, "前天": 2}[m.group(1)]
        hh, mm = m.group(2).split(":")
        return (now - timedelta(days=days)).replace(
            hour=int(hh), minute=int(mm), second=0, microsecond=0
        ).isoformat()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[ T](\d{1,2}:\d{2}(?::\d{2})?))?", s)
    if m:
        datepart, timepart = m.group(1), m.group(2)
        if timepart:
            t_iso = f"{timepart}:00+08:00" if timepart.count(":") == 1 else f"{timepart}+08:00"
            return f"{datepart}T{t_iso}"
        return f"{datepart}T00:00:00+08:00"
    m = re.match(r"^(\d{1,2})-(\d{1,2})$", s)
    if m:
        return now.replace(
            month=int(m.group(1)),
            day=int(m.group(2)),
            hour=0,
            minute=0,
            second=0,
            microsecond=0,
        ).isoformat()
    try:
        return datetime.strptime(
            s, "%a %b %d %H:%M:%S %z %Y"
        ).astimezone(BEIJING_TZ).isoformat()
    except ValueError:
        return None


def _published_precision(value: Any, parsed: str | None) -> str:
    """Do not promote a relative, date-only or yearless display to a timestamp."""
    if not parsed or not isinstance(value, str):
        return "unknown"
    value = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return "date"
    if re.fullmatch(
        r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?",
        value,
    ):
        return "datetime"
    if re.fullmatch(
        r"[A-Za-z]{3} [A-Za-z]{3} [0-9]{1,2} \d{2}:\d{2}:\d{2} [+-]\d{4} \d{4}",
        value,
    ):
        return "datetime"
    return "unknown"


def _extract_uid_candidates(page: str, name: str) -> list[str]:
    """从命名主页 HTML 提取候选 uid，优先 handle 锚定的候选（去重保序）。"""
    candidates: list[str] = []
    seen: set[str] = set()

    def push(uid: str) -> None:
        if uid and uid not in seen:
            seen.add(uid)
            candidates.append(uid)

    name_lower = name.lower()
    id_pattern = re.compile(r'(?:"(?:id|uid)"\s*:\s*"?(\d+)"?|/u/(\d+))')
    for m in id_pattern.finditer(page):
        uid = m.group(1) or m.group(2)
        window = page[max(0, m.start() - 160): m.end() + 160]
        if name_lower in window.lower():
            push(uid)
    for m in re.finditer(r'"uid"\s*:\s*"?(\d+)"?', page):
        push(m.group(1))
    return candidates


def _uid_confirms_handle(cand: str, name: str, fetch_json) -> bool:
    """profile/info 回证：该 uid 的账号 url/domain 是否就是请求的 handle。"""
    data = fetch_json(f"https://weibo.com/ajax/profile/info?uid={cand}")
    user = (data.get("data") or {}).get("user") or {}
    if not user:
        return False
    domain = (user.get("domain") or "").strip().lower()
    url = (user.get("url") or "").strip().rstrip("/").lower()
    target = name.lower()
    return domain == target or url.endswith("/" + target)


def _resolve_uid(
    url: str,
    fetch_text=None,
    fetch_json=None,
) -> str:
    """从 URL 解析微博 uid；命名主页提取候选后经 profile/info 回证身份。"""
    u = canonical_profile_url("weibo", url)
    if u is None:
        raise WeiboError(ACCOUNT_UNAVAILABLE, "不支持的微博公开账号 URL")
    m = _RE_UID.match(u)
    if m:
        return m.group(1)
    m = _RE_NAME.match(u)
    if m and m.group(1) not in _RESERVED_SEGMENTS and m.group(1) != "u":
        name = m.group(1)
        page = (fetch_text or _http_get_text)(f"https://weibo.com/{name}")
        candidates = _extract_uid_candidates(page, name)
        if not candidates:
            low = page.lower()
            if "login" in low or "登录" in page or "passport" in low:
                raise WeiboError(LOGIN_REQUIRED, f"微博命名主页要求登录，无法解析 uid: {name}")
            raise WeiboError(ACCOUNT_UNAVAILABLE, f"无法从微博主页解析 uid: {name}")
        if fetch_json is not None:
            last_error: WeiboError | None = None
            for cand in candidates:
                try:
                    if _uid_confirms_handle(cand, name, fetch_json):
                        return cand
                except WeiboError as exc:
                    last_error = exc
            if last_error is not None:
                raise last_error
            raise WeiboError(
                ACCOUNT_UNAVAILABLE,
                f"无法将命名主页 {name} 绑定到已解析的账号（身份未回证）",
            )
        return candidates[0]
    raise WeiboError(ACCOUNT_UNAVAILABLE, "不支持的微博公开账号 URL")


def _build_post_raw(it: dict, uid: str) -> dict:
    """单条博文 → 统一原始字典。"""
    bid = str(it.get("id") or it.get("bid") or "")
    text = _strip_html(it.get("text") or "")
    rt_raw = it.get("retweeted_status") if "retweeted_status" in it else ...
    if rt_raw is ...:
        is_repost = None
    elif isinstance(rt_raw, dict):
        is_repost = bool(rt_raw)
    elif rt_raw in (None, False):
        is_repost = False
    else:
        is_repost = None
    rto = it.get("retweeted_status") or {}
    ptype = (it.get("page_info") or {}).get("type")
    if ptype == "video":
        content_type = "video"
    elif ptype in ("picture", "image"):
        content_type = "image_text"
    else:
        content_type = "repost" if is_repost else "text"
    raw_time = it.get("created_at")
    published_at = _parse_weibo_time(raw_time)
    post_url = f"https://weibo.com/{uid}/{bid}"
    return {
        "platform": PLATFORM,
        "post_id": bid,
        "post_url": post_url,
        "published_at": published_at,
        "content_type": content_type,
        "title": (text.split("\n")[0][:50] if text else None),
        "text": text or None,
        "hashtags": _extract_hashtags(text),
        "is_pinned": _optional_public_bool(it, "isTop"),
        "is_repost": is_repost,
        "is_promoted": None,
        "views": _int(it.get("play_count")) if it.get("play_count") is not None else None,
        "likes": _int(it.get("attitudes_count")),
        "comments": _int(it.get("comments_count")),
        "shares": _int(it.get("reposts_count")),
        "favorites": None,
        "coins": None,
        "danmaku": None,
        "collection_status": "ok",
        "collected_at": _now_iso(),
        "source_url": post_url,
        "platform_metrics": {
            "published_at_precision": _published_precision(raw_time, published_at),
            "repost_source": (
                (rto.get("user") or {}).get("screen_name")
                if is_repost is True
                else None
            ),
            "pic_num": _int(it.get("pic_num")),
            "source": it.get("source"),
            "page_type": ptype,
        },
    }


class WeiboCollector(BaseCollector):
    platform = PLATFORM
    ENABLED = ENABLED

    def __init__(self, cookie_records: tuple[dict[str, Any], ...] = ()):
        """Use an already-sanitized, user-authorized session only in memory."""
        self._cookie_records = tuple(cookie_records)

    def _get_text(self, url: str) -> str:
        return (
            _http_get_text(url, self._cookie_records)
            if self._cookie_records
            else _http_get_text(url)
        )

    def _get_json(self, url: str) -> dict:
        return (
            _http_get_json(url, self._cookie_records)
            if self._cookie_records
            else _http_get_json(url)
        )

    def _resolve_uid(self, url: str) -> str:
        return _resolve_uid(url, self._get_text, self._get_json)

    def _require_enabled(self) -> None:
        if not ENABLED:
            raise RuntimeError(
                f"[{ADAPTER_UNAVAILABLE}] WeiboCollector 未启用（可选平台，"
                "ENABLED=False），采集被拒绝；不得伪装为已采集。"
            )

    def supports(self, url: str) -> bool:
        return canonical_profile_url("weibo", url) is not None

    def check_access(self, url: str) -> dict[str, Any]:
        self._require_enabled()
        uid = self._resolve_uid(url)
        data = self._get_json(f"https://weibo.com/ajax/profile/info?uid={uid}")
        if not (data.get("data") or {}).get("user"):
            raise WeiboError(ACCOUNT_UNAVAILABLE, "微博账号不存在或无公开资料")
        return {"accessible": True, "status": "ok", "stop_reason": None}

    def collect_profile(self, url: str) -> dict[str, Any]:
        self._require_enabled()
        canonical_url = canonical_profile_url("weibo", url)
        if canonical_url is None:
            raise WeiboError(ACCOUNT_UNAVAILABLE, "不支持的微博公开账号 URL")
        uid = self._resolve_uid(canonical_url)
        data = self._get_json(f"https://weibo.com/ajax/profile/info?uid={uid}")
        user = (data.get("data") or {}).get("user") or {}
        if not user:
            raise WeiboError(ACCOUNT_UNAVAILABLE, "微博 profile/info 未返回用户信息")
        followers = _int(user.get("followers_count"))
        post_count = _int(user.get("statuses_count"))
        verification = user.get("verified")
        raw = {
            "platform": PLATFORM,
            "account_id": str(user.get("id") or uid),
            "account_name": user.get("screen_name"),
            "profile_url": canonical_url,
            "bio": user.get("description"),
            "verified": optional_public_bool(verification),
            "followers": followers,
            "post_count": post_count,
            "level": None,
            "platform_metrics": {
                "following": _int(user.get("friends_count")),
                "user_type": user.get("user_type"),
                "verified_type": user.get("verified_type"),
                "gender": user.get("gender"),
                "location": user.get("location"),
            },
            "collected_at": _now_iso(),
        }
        raw["field_visibility"] = visibility_map(raw, ("followers", "post_count", "verified"))
        if raw["verified"] is None and verification is not None and not (
            isinstance(verification, str) and not verification.strip()
        ):
            raw["field_visibility"]["verified"] = "partial"
        return self.normalize_profile(raw)

    def collect_post_list(
        self,
        url: str,
        limit: int = PUBLIC_LIMIT_DEFAULT,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        limit = validate_public_limit(limit)
        self._require_enabled()
        uid = self._resolve_uid(url)
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        unresolved_dates: set[str] = set()
        page = 1
        while len(out) < limit and page <= 50:
            data = self._get_json(
                f"https://weibo.com/ajax/statuses/mymblog?uid={uid}&page={page}&feature=0"
            )
            items = (data.get("data") or {}).get("list") or []
            if not items:
                break
            for it in items:
                bid = str(it.get("id") or it.get("bid") or "")
                if not bid or bid in seen:
                    continue
                raw = _build_post_raw(it, uid)
                matches = post_in_requested_window(raw, date_range)
                if matches is None:
                    unresolved_dates.add(bid)
                    continue
                unresolved_dates.discard(bid)
                seen.add(bid)
                if not matches:
                    continue
                out.append(self.normalize_post(raw))
                if len(out) >= limit:
                    break
            page += 1
            time.sleep(1.0)
        if unresolved_dates and len(out) < limit:
            error = WeiboError(PARSER_FAILED, "部分作品无法判断是否落在指定日期范围")
            error.partial_posts = out
            error.diagnostic_code = "PUBLICATION_DATE_UNKNOWN"
            raise error
        if not out:
            raise WeiboError(NO_PUBLIC_CONTENT, f"微博账号 {uid} 无公开博文")
        return out[:limit]

    def collect_post_detail(self, post_url: str) -> dict[str, Any]:
        self._require_enabled()
        canonical_url = canonical_item_url("weibo", post_url)
        if canonical_url is None:
            raise WeiboError(PARSER_FAILED, "无法从公开 URL 解析博文")
        _, uid, bid = canonical_url.rsplit("/", 2)
        data = self._get_json(f"https://weibo.com/ajax/statuses/show?id={bid}")
        it = ((data.get("data") or {}).get("status")) or data.get("status") or {}
        if not it:
            raise WeiboError(ACCESS_RESTRICTED, "微博博文详情未公开")
        return self.normalize_post(_build_post_raw(it, uid))

    def collect_comments(self, post_url: str, limit: int = 20) -> list[dict[str, Any]]:
        self._require_enabled()
        raise WeiboError("COMMENTS_UNAVAILABLE", "微博公开评论采样未实现")
