"""Shared public collection limits, stop reasons, coverage ledgers, and Douyin page states."""

from __future__ import annotations

import math
import re
from datetime import timedelta, timezone
from typing import Any


BEIJING_TZ = timezone(timedelta(hours=8))
PUBLIC_LIMIT_DEFAULT = 30
PUBLIC_LIMIT_MAX = 100

PUBLIC_ALL_DEFAULT_MAX_ITEMS = 10_000
PUBLIC_ALL_DEFAULT_MAX_SECONDS = 1_800.0
PUBLIC_ALL_DEFAULT_MAX_SCROLLS = 2_000

PUBLIC_ALL_HARD_MAX_ITEMS = 50_000
PUBLIC_ALL_HARD_MAX_SECONDS = 14_400.0
PUBLIC_ALL_HARD_MAX_SCROLLS = 20_000


def validate_public_limit(value: Any) -> int:
    """Return a valid limited-mode request without coercion or clamping."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > PUBLIC_LIMIT_MAX
    ):
        raise ValueError(f"limit must be an integer from 1 to {PUBLIC_LIMIT_MAX}")
    return value


def validate_public_all_max_items(value: Any) -> int:
    """Return an accepted bounded complete-collection item budget."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 1
        or value > PUBLIC_ALL_HARD_MAX_ITEMS
    ):
        raise ValueError(
            f"max_items must be an integer from 1 to {PUBLIC_ALL_HARD_MAX_ITEMS}"
        )
    return value


def validate_public_all_budgets(
    max_items: Any, max_seconds: Any, max_scrolls: Any
) -> tuple[int, float, int]:
    """Return accepted public ``--all`` budgets without silently changing them."""
    max_items = validate_public_all_max_items(max_items)
    if (
        isinstance(max_seconds, bool)
        or not isinstance(max_seconds, (int, float))
        or not math.isfinite(max_seconds)
        or max_seconds <= 0
        or max_seconds > PUBLIC_ALL_HARD_MAX_SECONDS
    ):
        raise ValueError(
            f"max_seconds must be finite, greater than 0, and at most "
            f"{PUBLIC_ALL_HARD_MAX_SECONDS}"
        )
    if (
        isinstance(max_scrolls, bool)
        or not isinstance(max_scrolls, int)
        or max_scrolls < 1
        or max_scrolls > PUBLIC_ALL_HARD_MAX_SCROLLS
    ):
        raise ValueError(
            f"max_scrolls must be an integer from 1 to "
            f"{PUBLIC_ALL_HARD_MAX_SCROLLS}"
        )
    return max_items, float(max_seconds), max_scrolls


STOP_LOGIN = "LOGIN_REQUIRED"
STOP_VERIFICATION = "VERIFICATION_REQUIRED"
STOP_ACCOUNT_UNAVAILABLE = "ACCOUNT_UNAVAILABLE"
STOP_ACCESS_RESTRICTED = "ACCESS_RESTRICTED"
STOP_RATE_LIMITED = "RATE_LIMITED"
STOP_PARSER_FAILED = "PARSER_FAILED"
STOP_NO_PUBLIC_CONTENT = "NO_PUBLIC_CONTENT"
STOP_UNSUPPORTED = "UNSUPPORTED_PLATFORM"
STOP_INTERNAL = "INTERNAL_ERROR"


DOUYIN_BROWSER_VISIBLE_RESTRICTION_SOURCE = "browser_visible_text"
DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS = {
    STOP_LOGIN: "LOGIN_WALL_VISIBLE",
    STOP_VERIFICATION: "VERIFICATION_CHALLENGE_VISIBLE",
    STOP_RATE_LIMITED: "RATE_LIMIT_VISIBLE",
    STOP_ACCESS_RESTRICTED: "ACCESS_RESTRICTION_VISIBLE",
    STOP_ACCOUNT_UNAVAILABLE: "ACCOUNT_UNAVAILABLE_VISIBLE",
    STOP_NO_PUBLIC_CONTENT: "NO_PUBLIC_CONTENT_VISIBLE",
}
DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKER_VALUES = frozenset(
    DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS.values()
)

COLLECTION_COVERAGE_BROWSER_SOURCES = frozenset({
    "none",
    "network",
    "dom",
    "network+dom",
})
COLLECTION_COVERAGE_EVIDENCE_ACCESS = frozenset({
    "anonymous_public",
    "user_authorized_session",
})
COLLECTION_COVERAGE_SANITIZED_STOPS = frozenset({
    "terminal_page",
    "idle",
    "timeout",
    "repeated_cursor",
    "max_items",
    "max_scrolls",
    "date_lower_bound",
    "limit",
})
COLLECTION_COVERAGE_STOP_CONDITIONS = COLLECTION_COVERAGE_SANITIZED_STOPS | {
    "repeated_zero_new_page",
    "api_error",
}
BILIBILI_REGULAR_SOURCES = frozenset({"medialist", "arc", "search"})
BILIBILI_DYNAMIC_STATUSES = frozenset({
    "NOT_ATTEMPTED",
    "UNAVAILABLE",
    "OBSERVED",
    STOP_LOGIN,
    STOP_VERIFICATION,
    STOP_ACCESS_RESTRICTED,
    STOP_RATE_LIMITED,
    STOP_PARSER_FAILED,
    STOP_INTERNAL,
})
BILIBILI_DYNAMIC_STOP_CONDITIONS = frozenset({
    "terminal_page",
    "idle",
    "repeated_cursor",
    "max_items",
    "date_lower_bound",
})


def sanitize_collection_coverage(
    value: Any,
    *,
    include_bilibili: bool = False,
    include_evidence_access: bool = False,
) -> dict[str, Any]:
    """Sanitize untrusted coverage metadata to the bounded schema allowlist."""
    if not isinstance(value, dict):
        return {}
    clean: dict[str, Any] = {}
    requested_all = value.get("requested_all") is True
    terminal_observed = value.get("terminal_page_observed") is True
    clean["requested_all"] = requested_all
    clean["terminal_page_observed"] = terminal_observed

    bool_keys: tuple[str, ...] = (
        "browser_fallback_requested",
        "browser_fallback_launched",
        "page_context_fallback_used",
        *(("dynamic_terminal_page_observed",) if include_bilibili else ()),
    )
    for key in bool_keys:
        if type(value.get(key)) is bool:
            clean[key] = value[key]

    evidence_source = value.get("browser_evidence_source")
    if evidence_source in COLLECTION_COVERAGE_BROWSER_SOURCES:
        clean["browser_evidence_source"] = evidence_source

    if include_evidence_access:
        evidence_access = value.get("evidence_access")
        if evidence_access in COLLECTION_COVERAGE_EVIDENCE_ACCESS:
            clean["evidence_access"] = evidence_access

    restriction_source = value.get("restriction_source")
    restriction_marker = value.get("restriction_marker")
    if (
        restriction_source == DOUYIN_BROWSER_VISIBLE_RESTRICTION_SOURCE
        and restriction_marker in DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKER_VALUES
    ):
        clean["restriction_source"] = restriction_source
        clean["restriction_marker"] = restriction_marker

    for key in (
        "max_items",
        "observed_page_count",
        "observed_post_count",
        "cursor_fingerprint_count",
        "repeated_cursor_count",
        "range_match_count",
        "unknown_date_count",
        "page_context_request_count",
    ):
        field_value = value.get(key)
        if type(field_value) is int:
            if key == "max_items":
                if 1 <= field_value <= PUBLIC_ALL_HARD_MAX_ITEMS:
                    clean[key] = field_value
            else:
                clean[key] = max(0, field_value)

    if include_bilibili:
        regular_source = value.get("regular_source")
        if regular_source in BILIBILI_REGULAR_SOURCES:
            clean["regular_source"] = regular_source
        dynamic_status = value.get("dynamic_status")
        if dynamic_status in BILIBILI_DYNAMIC_STATUSES:
            clean["dynamic_status"] = dynamic_status
        for key in ("regular_observed_count", "dynamic_observed_count"):
            field_value = value.get(key)
            if type(field_value) is int and field_value >= 0:
                clean[key] = field_value

    scroll_rounds = value.get("scroll_rounds")
    if type(scroll_rounds) is int and 0 <= scroll_rounds <= PUBLIC_ALL_HARD_MAX_SCROLLS:
        clean["scroll_rounds"] = scroll_rounds
    max_scrolls = value.get("max_scrolls")
    if type(max_scrolls) is int and 1 <= max_scrolls <= PUBLIC_ALL_HARD_MAX_SCROLLS:
        clean["max_scrolls"] = max_scrolls
    max_seconds = value.get("max_seconds")
    if (
        isinstance(max_seconds, (int, float))
        and not isinstance(max_seconds, bool)
        and math.isfinite(max_seconds)
        and 0 < max_seconds <= PUBLIC_ALL_HARD_MAX_SECONDS
    ):
        clean["max_seconds"] = float(max_seconds)

    stop_condition = value.get("stop_condition")
    if isinstance(stop_condition, str) and stop_condition in COLLECTION_COVERAGE_SANITIZED_STOPS:
        clean["stop_condition"] = stop_condition

    if include_bilibili:
        dynamic_stop = value.get("dynamic_stop_condition")
        if dynamic_stop in BILIBILI_DYNAMIC_STOP_CONDITIONS:
            clean["dynamic_stop_condition"] = dynamic_stop

    clean["is_exhaustive"] = bool(
        value.get("is_exhaustive") is True
        and requested_all
        and terminal_observed
        and stop_condition == "terminal_page"
    )
    range_filter_applied = value.get("range_filter_applied") is True
    range_match_count = clean.get("range_match_count")
    clean["range_filter_applied"] = range_filter_applied
    clean["range_no_match"] = bool(
        value.get("range_no_match") is True
        and range_filter_applied
        and clean.get("observed_post_count", 0) > 0
        and range_match_count == 0
    )
    return clean


# Order is the public status priority.  Parser failure is deliberately absent:
# callers run these page-state checks before deciding that a structure changed.
DOUYIN_PAGE_STATE_PATTERNS = (
    (
        re.compile(
            r"滑动验证|人机验证|安全验证|verify you are human|please verify",
            re.I,
        ),
        STOP_VERIFICATION,
    ),
    (
        re.compile(
            r"登录后查看|请先登录|登录抖音|需登录|登录后访问|扫码登录",
            re.I,
        ),
        STOP_LOGIN,
    ),
    (
        re.compile(
            r"访问过于频繁|操作过于频繁|请求频率过高|频繁",
            re.I,
        ),
        STOP_RATE_LIMITED,
    ),
    (
        re.compile(r"网络异常[，, ]?请稍后|访问受限", re.I),
        STOP_ACCESS_RESTRICTED,
    ),
    (
        re.compile(
            r"账号不存在|用户不存在|该账号已被封禁|账号已注销|帐号不存在|"
            r"用户已注销|账号不可用",
            re.I,
        ),
        STOP_ACCOUNT_UNAVAILABLE,
    ),
    (
        re.compile(
            r"暂无公开作品|暂无作品|还没有发布(?:任何)?(?:公开)?作品|"
            r"尚未发布(?:任何)?作品|没有公开内容",
            re.I,
        ),
        STOP_NO_PUBLIC_CONTENT,
    ),
)
