"""Xiaohongshu public-page collector with a no-bypass evidence contract."""
from __future__ import annotations

import hashlib
import html
import json
import re
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Callable

from ._constants import (
    BEIJING_TZ,
    PUBLIC_LIMIT_DEFAULT,
    STOP_ACCESS_RESTRICTED,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_LOGIN,
    STOP_NO_PUBLIC_CONTENT,
    STOP_PARSER_FAILED,
    STOP_RATE_LIMITED,
    STOP_VERIFICATION,
    validate_public_limit,
)
from ._cookie_http import fetch_platform_text
from ._utils import (
    extract_hashtags,
    post_in_requested_window,
    now_iso,
    optional_public_bool as _optional_bool,
    parse_int,
    ts_to_iso,
)
from .base import BaseCollector, StopReasonRuntimeError
from .url_policy import canonical_item_url, canonical_profile_url


PLATFORM = "xiaohongshu"
LOGIN_REQUIRED = STOP_LOGIN
VERIFICATION_REQUIRED = STOP_VERIFICATION
ACCOUNT_UNAVAILABLE = STOP_ACCOUNT_UNAVAILABLE
ACCESS_RESTRICTED = STOP_ACCESS_RESTRICTED
RATE_LIMITED = STOP_RATE_LIMITED
PARSER_FAILED = STOP_PARSER_FAILED
NO_PUBLIC_CONTENT = STOP_NO_PUBLIC_CONTENT

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
_STATE_SCRIPT = re.compile(
    r"<script[^>]+id=[\"'](?:__XHS_INITIAL_STATE__|__NEXT_DATA__)[\"'][^>]*>(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_MODERN_STATE_SCRIPT = re.compile(
    r"<script[^>]*>\s*window\.__INITIAL_STATE__\s*=\s*(.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)
_NON_VISIBLE_BLOCK = re.compile(
    r"<(?:script|style)\b[^>]*>.*?</(?:script|style)\s*>",
    re.IGNORECASE | re.DOTALL,
)
_TAG = re.compile(r"<[^>]+>")


class XiaohongshuError(StopReasonRuntimeError):
    """Structured public-page failure for safe orchestration stop reasons."""


def _http_get_text(
    url: str, cookie_records: tuple[dict[str, Any], ...] = ()
) -> str:
    """Fetch one direct page with an optional in-memory user session, never bypassing protection."""
    requested_profile = canonical_profile_url(PLATFORM, url)

    def check_profile_binding(response: Any) -> None:
        final_url = getattr(response, "geturl", lambda: url)()
        if (
            requested_profile is not None
            and canonical_profile_url(PLATFORM, final_url) != requested_profile
        ):
            raise XiaohongshuError(
                ACCOUNT_UNAVAILABLE,
                "小红书公开主页跳转后不再绑定目标账号",
            )

    return fetch_platform_text(
        url,
        platform=PLATFORM,
        headers=_HEADERS,
        cookie_records=cookie_records,
        timeout=15,
        error_type=XiaohongshuError,
        platform_label="小红书公开页面",
        not_found_message="小红书账号或笔记不存在",
        on_response=check_profile_binding,
    )


def _browser_rendered_html(
    url: str, cookie_records: tuple[dict[str, Any], ...]
) -> str:
    """Render one direct page in a temporary browser without API retries."""
    from .browser_backend import BrowserError, BrowserSession

    try:
        with BrowserSession() as session:
            session.set_cookie_records(cookie_records)
            return session.navigate_and_get_html(url)
    except BrowserError as error:
        raise XiaohongshuError(
            ACCESS_RESTRICTED, "小红书浏览器页面无法加载"
        ) from error


def _page_protection_reason(page: str) -> str | None:
    """Classify visible page protection before attempting any state parsing."""
    visible = html.unescape(_TAG.sub(" ", _NON_VISIBLE_BLOCK.sub(" ", page)))
    lowered = visible.lower()
    if any(m in visible or m in lowered for m in ("验证码", "滑块", "captcha")):
        return VERIFICATION_REQUIRED
    if any(m in visible or m in lowered for m in ("请登录", "登录后", "扫码登录", "sign in", "log in")):
        return LOGIN_REQUIRED
    return None


def _find_dict_in_tree(
    value: Any, predicate: Callable[[dict[str, Any]], bool]
) -> dict[str, Any] | None:
    if isinstance(value, dict):
        if predicate(value):
            return value
        for child in value.values():
            found = _find_dict_in_tree(child, predicate)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_dict_in_tree(child, predicate)
            if found is not None:
                return found
    return None


def _find_state(value: Any) -> dict[str, Any] | None:
    """Find one page-state object containing a public user and note list."""
    return _find_dict_in_tree(
        value,
        lambda node: isinstance(node.get("user"), dict) and isinstance(node.get("notes"), list),
    )


def _find_modern_user_store(value: Any) -> dict[str, Any] | None:
    """Find the modern user store without treating viewer identity as the target."""
    return _find_dict_in_tree(
        value,
        lambda node: isinstance(node.get("userPageData"), dict) and isinstance(node.get("notes"), list),
    )


def _replace_js_undefined(value: str) -> str:
    """Replace JavaScript undefined tokens outside strings with JSON null."""
    output: list[str] = []
    index = 0
    in_string = False
    escaped = False
    while index < len(value):
        char = value[index]
        if in_string:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            output.append(char)
            index += 1
            continue
        if value.startswith("undefined", index):
            before = value[index - 1] if index else ""
            end = index + len("undefined")
            after = value[end] if end < len(value) else ""
            if not (before.isalnum() or before in "_$") and not (
                after.isalnum() or after in "_$"
            ):
                output.append("null")
                index = end
                continue
        output.append(char)
        index += 1
    return "".join(output)


def _decode_script_state(value: str, *, allow_undefined: bool = False) -> Any:
    payload = html.unescape(value).strip()
    if payload.endswith(";"):
        payload = payload[:-1].rstrip()
    if allow_undefined:
        payload = _replace_js_undefined(payload)
    return json.loads(payload)


def _interaction_counts(value: Any) -> dict[str, Any]:
    if not isinstance(value, list):
        return {}
    return {
        item["type"]: item.get("count")
        for item in value
        if isinstance(item, dict) and isinstance(item.get("type"), str)
    }


def _iter_note_wrappers(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    wrappers: list[dict[str, Any]] = []
    for bucket in value:
        candidates = bucket if isinstance(bucket, list) else [bucket]
        wrappers.extend(item for item in candidates if isinstance(item, dict))
    return wrappers


def _modern_note_owner_ids(value: Any) -> set[str]:
    """Return explicit owner IDs from modern profile-card wrappers."""
    owner_ids: set[str] = set()
    for wrapper in _iter_note_wrappers(value):
        card = wrapper.get("noteCard")
        owner = card.get("user") if isinstance(card, dict) else None
        owner_id = owner.get("userId") if isinstance(owner, dict) else None
        if isinstance(owner_id, str) and owner_id:
            owner_ids.add(owner_id)
    return owner_ids


def _modern_note_records(
    value: Any,
    target_id: str,
    profile_url: str,
    *,
    allow_ownerless: bool,
) -> list[dict[str, Any]]:
    notes: list[dict[str, Any]] = []
    for source_rank, wrapper in enumerate(_iter_note_wrappers(value), 1):
        card = wrapper.get("noteCard")
        if not isinstance(card, dict):
            continue
        owner = card.get("user")
        owner_id = owner.get("userId") if isinstance(owner, dict) else None
        if isinstance(owner_id, str) and owner_id and owner_id != target_id:
            continue
        if not owner_id and not allow_ownerless:
            continue
        interaction = card.get("interactInfo")
        interaction = interaction if isinstance(interaction, dict) else {}
        note_id = card.get("noteId") or wrapper.get("id")
        local_record_key = not isinstance(note_id, (str, int)) or not str(note_id).strip()
        if local_record_key:
            title = card.get("displayTitle")
            if not isinstance(title, str) or not title.strip():
                continue
            material = f"{profile_url}\0{title}\0{source_rank}".encode("utf-8")
            note_id = "xhs-card-" + hashlib.sha256(material).hexdigest()[:20]
        notes.append({
            "noteId": note_id,
            "title": card.get("displayTitle"),
            "type": card.get("type"),
            "likedCount": interaction.get("likedCount"),
            "isTop": interaction.get("sticky"),
            "_localRecordKey": local_record_key,
            "_sourceRank": source_rank,
            "_sourceUrl": profile_url,
        })
    return notes


def _modern_profile_state(
    parsed: Any, profile_url: str | None
) -> dict[str, Any] | None:
    canonical = canonical_profile_url(PLATFORM, profile_url)
    if canonical is None:
        return None
    store = _find_modern_user_store(parsed)
    if store is None:
        return None
    page_data = store.get("userPageData")
    basic = page_data.get("basicInfo") if isinstance(page_data, dict) else None
    if not isinstance(basic, dict):
        return None
    target_id = canonical.rsplit("/", 1)[-1]
    result = page_data.get("result")
    if isinstance(result, dict):
        if result.get("success") is False or result.get("code") not in (None, 0, "0"):
            return None
    explicit_target_id = basic.get("userId", page_data.get("userId"))
    if explicit_target_id is not None:
        if not isinstance(explicit_target_id, str) or explicit_target_id != target_id:
            return None
        identity_binding = "profile_user_id"
    elif target_id in _modern_note_owner_ids(store.get("notes")):
        identity_binding = "target_owned_card"
    else:
        return None
    counts = _interaction_counts(page_data.get("interactions"))
    return {
        "user": {
            "userId": target_id,
            "_identityBinding": identity_binding,
            "nickname": basic.get("nickname"),
            "desc": basic.get("desc"),
            "redId": basic.get("redId"),
            "follows": counts.get("follows"),
            "fans": counts.get("fans"),
            "likesAndFavorites": counts.get("interaction"),
        },
        "notes": _modern_note_records(
            store.get("notes"),
            target_id,
            canonical,
            allow_ownerless=identity_binding == "profile_user_id",
        ),
    }


def _parse_page_state(
    page: str, profile_url: str | None = None
) -> dict[str, Any]:
    protection_reason = _page_protection_reason(page)
    if protection_reason is not None:
        raise XiaohongshuError(protection_reason, "小红书页面要求登录或验证")
    for pattern, allow_undef, extractor in (
        (_STATE_SCRIPT, False, lambda parsed: _find_state(parsed)),
        (_MODERN_STATE_SCRIPT, True, lambda parsed: _modern_profile_state(parsed, profile_url)),
    ):
        for match in pattern.finditer(page):
            try:
                parsed = _decode_script_state(match.group(1), allow_undefined=allow_undef)
            except json.JSONDecodeError:
                continue
            state = extractor(parsed)
            if state is not None:
                return state
    raise XiaohongshuError(
        PARSER_FAILED, "小红书公开页面未提供可核验的嵌入账号与笔记数据"
    )


def _page_state(
    profile_url: str,
    cookie_records: tuple[dict[str, Any], ...] = (),
    browser_fallback: bool = True,
) -> dict[str, Any]:
    try:
        html_text = (
            _http_get_text(profile_url, cookie_records)
            if cookie_records
            else _http_get_text(profile_url)
        )
        return _parse_page_state(html_text, profile_url)
    except XiaohongshuError as error:
        if not (
            cookie_records
            and browser_fallback
            and error.stop_reason in {LOGIN_REQUIRED, PARSER_FAILED}
        ):
            raise
    return _parse_page_state(
        _browser_rendered_html(profile_url, cookie_records), profile_url
    )


def _note_id(note: dict[str, Any]) -> str | None:
    value = note.get("noteId", note.get("id"))
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    normalized = str(value).strip()
    return normalized or None


def _published_at(value: Any) -> str | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return ts_to_iso(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING_TZ)
    return parsed.astimezone(BEIJING_TZ).isoformat()


def _published_precision(value: Any, parsed: str | None) -> str:
    if not parsed:
        return "unknown"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "datetime"
    if isinstance(value, str):
        raw = value.strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return "date"
        if re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})",
            raw,
        ):
            return "datetime"
    return "unknown"


_DISPLAY_COUNT = re.compile(r"([0-9]{1,3}(?:[,，][0-9]{3})+|[0-9]+)(?:\.([0-9]+))?([万亿]?)")


def _display_count(value: Any) -> tuple[int | None, str]:
    """Preserve the distinction between an exact public count, a bound and no display."""
    if value is None or isinstance(value, bool) or (isinstance(value, str) and not value.strip()):
        return None, "hidden"
    if isinstance(value, int):
        return (value, "visible") if value >= 0 else (None, "partial")
    if isinstance(value, float):
        return (int(value), "visible") if value >= 0 and value.is_integer() else (None, "partial")
    match = _DISPLAY_COUNT.fullmatch(value.strip()) if isinstance(value, str) else None
    if not match:
        return None, "partial"
    whole, fraction, unit = match.groups()
    scale = {"": 0, "万": 4, "亿": 8}[unit]
    digits = (fraction or "").rstrip("0")
    if len(digits) > scale:
        return None, "partial"
    try:
        return int(whole.replace(",", "").replace("，", "") + digits.ljust(scale, "0")), "visible"
    except ValueError:
        return None, "partial"


def _raw_note(note: dict[str, Any]) -> dict[str, Any] | None:
    note_id = _note_id(note)
    if note_id is None:
        return None
    local_record_key = note.get("_localRecordKey") is True
    if local_record_key:
        note_url = None
        source_url = canonical_profile_url(PLATFORM, note.get("_sourceUrl"))
        if source_url is None:
            return None
    else:
        note_url = canonical_item_url(
            PLATFORM, f"https://www.xiaohongshu.com/explore/{note_id}", note_id
        )
        if note_url is None:
            return None
        source_url = note_url
    title = note.get("title") if isinstance(note.get("title"), str) else None
    text = note.get("desc", note.get("content"))
    text = text if isinstance(text, str) else None
    note_type = note.get("type")
    content_type = "video" if note_type in {"video", "vide"} else "image_text"
    raw_time = note.get("time", note.get("publishTime"))
    published_at = _published_at(raw_time)
    precision = _published_precision(raw_time, published_at)
    counts = {field: _display_count(value) for field, value in {
        "views": note.get("viewCount"), "likes": note.get("likedCount", note.get("likeCount")),
        "comments": note.get("commentCount"), "favorites": note.get("collectedCount", note.get("collectCount")),
        "shares": note.get("shareCount"),
    }.items()}
    raw = {
        "platform": PLATFORM,
        "post_id": note_id,
        "post_url": note_url,
        "published_at": published_at,
        "content_type": content_type,
        "title": title,
        "text": text,
        "duration_seconds": parse_int(note.get("duration")),
        "hashtags": extract_hashtags(title, text),
        "is_pinned": _optional_bool(note.get("isTop")),
        "is_repost": _optional_bool(note.get("isRepost")),
        "is_promoted": _optional_bool(note.get("isPromoted")),
        **{field: value for field, (value, _) in counts.items()},
        "field_visibility": {field: visibility for field, (_, visibility) in counts.items()},
        "coins": None,
        "danmaku": None,
        "collection_status": "PARTIAL" if local_record_key else "SUCCESS",
        "collected_at": now_iso(),
        "source_url": source_url,
        "platform_metrics": (
            {
                "note_type": note_type,
                "published_at_precision": precision,
                "collection_source": "xiaohongshu_profile_cards",
                "platform_post_id_known": False,
                "local_record_key": True,
                "item_url_known": False,
                "source_rank": note.get("_sourceRank"),
            }
            if local_record_key
            else {"note_type": note_type, "published_at_precision": precision}
        ),
    }
    return raw


class XiaohongshuCollector(BaseCollector):
    """Collect public fields embedded in one directly opened profile page."""

    platform = PLATFORM

    def __init__(
        self,
        cookie_records: tuple[dict[str, Any], ...] = (),
        browser_fallback: bool = True,
    ):
        self._cookie_records = tuple(cookie_records)
        self._browser_fallback = bool(browser_fallback)
        self._profile_state_cache: dict[str, dict[str, Any]] = {}

    def _page_state(self, profile_url: str) -> dict[str, Any]:
        cached = self._profile_state_cache.get(profile_url)
        if cached is not None:
            return cached
        state = _page_state(
            profile_url,
            self._cookie_records,
            browser_fallback=self._browser_fallback,
        )
        self._profile_state_cache[profile_url] = state
        return state

    def _get_text(self, url: str) -> str:
        return (
            _http_get_text(url, self._cookie_records)
            if self._cookie_records
            else _http_get_text(url)
        )

    def _require_canonical_profile(self, url: str) -> str:
        canonical = canonical_profile_url(PLATFORM, url)
        if canonical is None:
            raise XiaohongshuError(ACCOUNT_UNAVAILABLE, "不支持的小红书公开账号 URL")
        return canonical

    def supports(self, url: str) -> bool:
        return canonical_profile_url(PLATFORM, url) is not None

    def check_access(self, url: str) -> dict[str, Any]:
        canonical = self._require_canonical_profile(url)
        if not self._page_state(canonical).get("user"):
            raise XiaohongshuError(ACCOUNT_UNAVAILABLE, "小红书公开页面未提供账号资料")
        return {"accessible": True, "status": "ok", "stop_reason": None}

    def collect_profile(self, url: str) -> dict[str, Any]:
        canonical = self._require_canonical_profile(url)
        user = self._page_state(canonical).get("user")
        if not isinstance(user, dict):
            raise XiaohongshuError(ACCOUNT_UNAVAILABLE, "小红书公开页面未提供账号资料")
        followers, followers_visibility = _display_count(user.get("fans", user.get("followerCount")))
        post_count, count_visibility = _display_count(user.get("noteCount", user.get("notesCount")))
        raw = {
            "platform": PLATFORM,
            "account_id": canonical.rsplit("/", 1)[-1],
            "account_name": user.get("nickname", user.get("name")),
            "profile_url": canonical,
            "bio": user.get("desc", user.get("description")),
            "verified": _optional_bool(user.get("verified")),
            "followers": followers,
            "post_count": post_count,
            "field_visibility": {"followers": followers_visibility, "post_count": count_visibility},
            "platform_metrics": {
                "following": _display_count(user.get("follows", user.get("followingCount")))[0],
                "red_id": user.get("redId"),
                "likes_and_favorites": _display_count(user.get("likesAndFavorites"))[0],
                "identity_binding": user.get("_identityBinding"),
            },
            "collected_at": now_iso(),
        }
        return self.normalize_profile(raw)

    def collect_post_list(
        self,
        url: str,
        limit: int = PUBLIC_LIMIT_DEFAULT,
        date_range: tuple[str | None, str | None] | None = None,
    ) -> list[dict[str, Any]]:
        canonical = self._require_canonical_profile(url)
        limit = validate_public_limit(limit)
        notes = self._page_state(canonical).get("notes")
        if not isinstance(notes, list):
            raise XiaohongshuError(PARSER_FAILED, "小红书公开页面未提供笔记列表")
        posts: list[dict[str, Any]] = []
        seen: set[str] = set()
        unresolved_dates: set[str] = set()
        for note in notes:
            if not isinstance(note, dict):
                continue
            raw = _raw_note(note)
            if raw is None or raw["post_id"] in seen:
                continue
            matches = post_in_requested_window(raw, date_range)
            if matches is None:
                unresolved_dates.add(raw["post_id"])
                continue
            unresolved_dates.discard(raw["post_id"])
            seen.add(raw["post_id"])
            if not matches:
                continue
            posts.append(self.normalize_post(raw))
            if len(posts) >= limit:
                break
        if unresolved_dates and len(posts) < limit:
            error = XiaohongshuError(PARSER_FAILED, "部分作品无法判断是否落在指定日期范围")
            error.partial_posts = posts
            error.diagnostic_code = "PUBLICATION_DATE_UNKNOWN"
            raise error
        if not posts:
            raise XiaohongshuError(NO_PUBLIC_CONTENT, "小红书公开页面没有可核验笔记")
        return posts

    def collect_post_detail(self, post_url: str) -> dict[str, Any]:
        canonical = canonical_item_url(PLATFORM, post_url)
        if canonical is None:
            raise XiaohongshuError(PARSER_FAILED, "不支持的小红书公开笔记 URL")
        notes = _parse_page_state(self._get_text(canonical)).get("notes")
        if not isinstance(notes, list):
            raise XiaohongshuError(PARSER_FAILED, "小红书公开笔记页面未提供可核验数据")
        note_id = canonical.rsplit("/", 1)[-1]
        for note in notes:
            if isinstance(note, dict) and _note_id(note) == note_id:
                raw = _raw_note(note)
                if raw is not None:
                    return self.normalize_post(raw)
        raise XiaohongshuError(ACCESS_RESTRICTED, "小红书公开笔记详情不可见")

    def collect_comments(self, post_url: str, limit: int = 20) -> list[dict[str, Any]]:
        if canonical_item_url(PLATFORM, post_url) is None:
            raise XiaohongshuError(PARSER_FAILED, "不支持的小红书公开笔记 URL")
        raise XiaohongshuError(
            "COMMENTS_UNAVAILABLE", "小红书公开页面未提供可核验评论列表"
        )
