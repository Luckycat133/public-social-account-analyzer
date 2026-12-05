"""Bounded CDP session lifecycle, network response auditing, and DOM snapshots."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ._constants import (
    DOUYIN_PAGE_STATE_PATTERNS,
)
from ._douyin_dom_extractors import (
    _ACCOUNT_BINDING_KEYS,
    _ACCOUNT_ID,
    _ACCOUNT_POST_LIST_OWNER_PATHS,
    _ACCOUNT_POST_LIST_PATHS,
    _BINDING_ABSENT,
    _BINDING_CONFLICT,
    _BINDING_INVALID,
    _BINDING_MATCH,
    _DOM_CARDS_EXPRESSION,
    _DOM_PROFILE_EXPRESSION,
    _HEX_PAIR,
    _ITEM_LIST_KEYS,
    _KNOWN_STATISTICS,
    _account_post_item_id,
    _dedup_merge_aweme_items,
    _is_allowed_host,
    _is_trustworthy_aweme,
    _merge_missing,
    _visible_metric_value,
    sanitize_profile_raw,
)
from ._utils import dig
from .browser_backend import (
    BrowserError,
    BrowserSession,
    _sanitize_cleanup_diagnostics,
)
from .url_policy import canonical_item_url, canonical_profile_url


@dataclass
class DouyinBrowserResult:
    """Sanitized public browser collection output for the collector layer."""

    profile_raw: Optional[dict[str, Any]] = None
    aweme_items: list[dict[str, Any]] = field(default_factory=list)
    source: str = "network"
    restriction: Optional[str] = None
    diagnostic_code: Optional[str] = None
    diagnostics: dict[str, Any] = field(default_factory=dict)
    coverage: dict[str, Any] = field(default_factory=dict)


@dataclass
class PostPageObservation:
    """Ephemeral metadata from a dictionary that owns a recognized post list."""

    items: list[dict[str, Any]] = field(default_factory=list)
    has_more: Optional[bool] = None
    cursor: Any = None


@dataclass
class _AccountPostCandidateAudit:
    """Atomic account-list evidence extracted from one response candidate."""

    items: list[dict[str, Any]] = field(default_factory=list)
    observation: Optional[PostPageObservation] = None
    invalid: bool = False


_DETAIL_RESPONSE_PATHS = (
    ("aweme_detail",),
    ("awemeDetail",),
    ("data", "aweme_detail"),
    ("data", "awemeDetail"),
    ("aweme", "detail"),
    ("video", "aweme"),
    ("app", "aweme", "detail"),
)


def detect_restriction(text: str) -> Optional[str]:
    """Return the highest-priority visible restriction or explicit empty state."""
    for pattern, reason in DOUYIN_PAGE_STATE_PATTERNS:
        if pattern.search(text or ""):
            return reason
    return None


def sanitize_response_url(url: str) -> str:
    """Remove credentials, query, and fragment from an observed diagnostic URL."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return ""
    hostname = parsed.hostname
    if not hostname:
        authority = ""
    else:
        authority = f"[{hostname}]" if ":" in hostname else hostname
        try:
            port = parsed.port
        except ValueError:
            port = None
        if port is not None:
            authority = f"{authority}:{port}"
    return urllib.parse.urlunsplit((parsed.scheme, authority, parsed.path, "", ""))


def _detail_response_candidates(data: Any) -> list[dict[str, Any]]:
    """Read only frozen detail-object paths, never lists or recommendation trees."""
    candidates: list[dict[str, Any]] = []
    for path in _DETAIL_RESPONSE_PATHS:
        value = dig(data, *path)
        if isinstance(value, dict) and value not in candidates:
            candidates.append(value)
    return candidates


def _bound_detail_item(
    candidate: dict[str, Any], canonical_url: str
) -> Optional[dict[str, Any]]:
    """Return one detail item only when every supplied identity agrees."""
    expected_id = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    identifiers = [
        str(candidate[key]).strip()
        for key in ("aweme_id", "aweme_id_str")
        if key in candidate and candidate[key] is not None
    ]
    if not identifiers or any(identifier != expected_id for identifier in identifiers):
        return None
    share_url = candidate.get("share_url")
    if share_url is not None and canonical_item_url("douyin", share_url, expected_id) != canonical_url:
        return None
    if not _is_trustworthy_aweme(candidate):
        return None
    item = copy.deepcopy(candidate)
    item["share_url"] = canonical_url
    item["_collection_source"] = "network"
    return item


def _detail_identity_conflicts(
    candidate: dict[str, Any], canonical_url: str
) -> bool:
    """Detect explicit item identity contradictions without treating gaps as proof."""
    expected_id = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    for key in ("aweme_id", "aweme_id_str"):
        if key in candidate and candidate[key] is not None:
            if str(candidate[key]).strip() != expected_id:
                return True
    share_url = candidate.get("share_url")
    return bool(
        share_url is not None
        and canonical_item_url("douyin", share_url, expected_id) != canonical_url
    )


def _has_visible_detail_evidence(candidate: dict[str, Any]) -> bool:
    """Require an actual visible detail field in addition to the address bar."""
    description = candidate.get("desc")
    if isinstance(description, str) and bool(description.strip()):
        return True
    text_extra = candidate.get("text_extra")
    if isinstance(text_extra, list) and any(
        isinstance(item, dict) and bool(str(item.get("hashtag_name") or "").strip())
        for item in text_extra
    ):
        return True
    statistics = candidate.get("statistics")
    return isinstance(statistics, dict) and any(
        key in statistics and _visible_metric_value(statistics[key]) is not None
        for key in _KNOWN_STATISTICS
    )


def _strict_query_component(value: str) -> Optional[str]:
    """Decode one form-query component only when every escape and byte is valid."""
    offset = 0
    while offset < len(value):
        if value[offset] == "%":
            if (
                offset + 2 >= len(value)
                or _HEX_PAIR.fullmatch(value[offset + 1 : offset + 3]) is None
            ):
                return None
            offset += 3
            continue
        offset += 1
    try:
        raw = urllib.parse.unquote_to_bytes(value.replace("+", " "))
        return raw.decode("utf-8", errors="strict")
    except (UnicodeDecodeError, ValueError):
        return None


def _response_account_binding(
    event: dict[str, Any], expected_sec_uid: str
) -> str:
    """Classify one ephemeral response query without retaining any query value."""
    response_url = dig(event, "params", "response", "url")
    if not isinstance(response_url, str):
        return _BINDING_ABSENT
    try:
        parsed = urllib.parse.urlsplit(response_url)
    except ValueError:
        return _BINDING_INVALID
    if parsed.path not in _ACCOUNT_POST_LIST_PATHS:
        return _BINDING_ABSENT
    bindings: list[str] = []
    for part in parsed.query.split("&"):
        if not part:
            continue
        encoded_key, separator, encoded_value = part.partition("=")
        key = _strict_query_component(encoded_key)
        if key is None:
            return _BINDING_INVALID
        if key not in _ACCOUNT_BINDING_KEYS:
            continue
        if not separator:
            return _BINDING_INVALID
        value = _strict_query_component(encoded_value)
        if value is None or _ACCOUNT_ID.fullmatch(value) is None:
            return _BINDING_INVALID
        bindings.append(value)
    if not bindings:
        return _BINDING_ABSENT
    if len(bindings) != 1:
        return _BINDING_INVALID
    return _BINDING_MATCH if bindings[0] == expected_sec_uid else _BINDING_CONFLICT


def _is_account_post_response(event: dict[str, Any]) -> bool:
    """Accept account pagination only from frozen official response paths."""
    response_url = dig(event, "params", "response", "url")
    if not isinstance(response_url, str):
        return False
    try:
        parsed = urllib.parse.urlsplit(response_url)
    except ValueError:
        return False
    return parsed.path in _ACCOUNT_POST_LIST_PATHS


def _container_account_binding(
    container: dict[str, Any], expected_sec_uid: str
) -> str:
    """Read account identity only from frozen keys on the list-owning object."""
    supplied = [
        container[key] for key in _ACCOUNT_BINDING_KEYS if key in container
    ]
    if not supplied:
        return _BINDING_ABSENT
    if any(not isinstance(value, str) or value != expected_sec_uid for value in supplied):
        return _BINDING_CONFLICT
    return _BINDING_MATCH


def _item_belongs_to_account(
    item: dict[str, Any], expected_sec_uid: str
) -> bool:
    author = item.get("author")
    return bool(
        isinstance(author, dict)
        and isinstance(author.get("sec_uid"), str)
        and author["sec_uid"] == expected_sec_uid
    )


def _is_valid_pagination_cursor(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value >= 0
    return bool(
        isinstance(value, str) and value.strip() and len(value) <= 2_048
    )


def _normalized_has_more(value: Any) -> tuple[Optional[bool], bool]:
    if isinstance(value, bool):
        return value, True
    if type(value) is int and value in (0, 1):
        return bool(value), True
    return None, False


def _audit_account_post_candidate(
    data: Any,
    expected_sec_uid: str,
    response_binding: str,
) -> _AccountPostCandidateAudit:
    """Validate and merge every frozen list owner into one logical page."""
    if response_binding == _BINDING_CONFLICT:
        return _AccountPostCandidateAudit()
    if response_binding == _BINDING_INVALID:
        return _AccountPostCandidateAudit(invalid=True)
    if isinstance(data, dict):
        for status_key in ("status_code", "error_code"):
            if status_key not in data:
                continue
            if type(data[status_key]) is not int or data[status_key] != 0:
                return _AccountPostCandidateAudit(invalid=True)

    merged: dict[str, dict[str, Any]] = {}
    observations: list[PostPageObservation] = []
    invalid = False

    def retain(raw_item: dict[str, Any], item_id: str) -> None:
        if item_id not in merged:
            merged[item_id] = copy.deepcopy(raw_item)
        else:
            _merge_missing(merged[item_id], raw_item)

    for owner_path in _ACCOUNT_POST_LIST_OWNER_PATHS:
        owner = dig(data, *owner_path) if owner_path else data
        if not isinstance(owner, dict):
            continue
        list_keys = [key for key in _ITEM_LIST_KEYS if key in owner]
        if not list_keys:
            continue
        container_binding = _container_account_binding(owner, expected_sec_uid)
        if container_binding == _BINDING_CONFLICT:
            invalid = True
            continue

        has_more = owner.get("has_more")
        metadata_valid = True
        if "has_more" in owner:
            has_more, has_more_valid = _normalized_has_more(has_more)
            if not has_more_valid:
                metadata_valid = False
                invalid = True

        cursor_values: list[Any] = []
        for cursor_key in ("max_cursor", "cursor", "min_cursor"):
            if cursor_key not in owner or owner[cursor_key] is None:
                continue
            cursor_value = owner[cursor_key]
            if not _is_valid_pagination_cursor(cursor_value):
                metadata_valid = False
                invalid = True
                continue
            cursor_values.append(cursor_value)
        if len({_cursor_fingerprint(cv) for cv in cursor_values}) > 1:
            metadata_valid = False
            invalid = True
        cursor = cursor_values[0] if cursor_values else None

        for list_key in list_keys:
            raw_items = owner[list_key]
            if not isinstance(raw_items, list):
                invalid = True
                continue
            list_valid = metadata_valid
            valid_raw_items: list[dict[str, Any]] = []
            if not raw_items and _BINDING_MATCH not in {
                container_binding,
                response_binding,
            }:
                list_valid = False
                invalid = True
            for raw_item in raw_items:
                item_id = (
                    _account_post_item_id(raw_item)
                    if isinstance(raw_item, dict)
                    else None
                )
                if (
                    not isinstance(raw_item, dict)
                    or item_id is None
                    or not _is_trustworthy_aweme(raw_item)
                    or not _item_belongs_to_account(raw_item, expected_sec_uid)
                ):
                    list_valid = False
                    invalid = True
                    continue
                retain(raw_item, item_id)
                valid_raw_items.append(raw_item)
            if list_valid:
                observations.append(
                    PostPageObservation(
                        items=_dedup_merge_aweme_items(
                            valid_raw_items, _account_post_item_id
                        ),
                        has_more=has_more,
                        cursor=cursor,
                    )
                )

    items = list(merged.values())
    if invalid or not observations:
        return _AccountPostCandidateAudit(
            items=items,
            invalid=invalid or bool(items),
        )

    has_more_states = {observation.has_more for observation in observations}
    candidate_cursor_fingerprints = {
        fingerprint
        for observation in observations
        if (fingerprint := _cursor_fingerprint(observation.cursor)) is not None
    }
    if len(has_more_states) > 1 or len(candidate_cursor_fingerprints) > 1:
        return _AccountPostCandidateAudit(items=items, invalid=True)
    cursor = next(
        (obs.cursor for obs in observations if obs.cursor is not None),
        None,
    )
    return _AccountPostCandidateAudit(
        items=items,
        observation=PostPageObservation(
            items=items,
            has_more=observations[0].has_more,
            cursor=cursor,
        ),
    )


def extract_post_page_observations(
    data: Any,
    *,
    expected_sec_uid: Optional[str] = None,
    response_binding: str = _BINDING_ABSENT,
) -> list[PostPageObservation]:
    """Extract list-scoped pagination facts, optionally bound to one account."""
    if expected_sec_uid is not None:
        audit = _audit_account_post_candidate(data, expected_sec_uid, response_binding)
        return [audit.observation] if audit.observation is not None else []

    observations: list[PostPageObservation] = []

    def inspect_owner(value: dict[str, Any]) -> None:
        owned_lists = [
            value[key]
            for key in _ITEM_LIST_KEYS
            if key in value and isinstance(value[key], list)
        ]
        for raw_items in owned_lists:
            unique_items = _dedup_merge_aweme_items(
                raw_item
                for raw_item in raw_items
                if isinstance(raw_item, dict) and _is_trustworthy_aweme(raw_item)
            )
            if raw_items and not unique_items:
                continue
            has_more = value.get("has_more")
            if "has_more" in value:
                has_more, _ = _normalized_has_more(has_more)
            cursor = next(
                (
                    value[key]
                    for key in ("max_cursor", "cursor", "min_cursor")
                    if key in value and value[key] is not None
                ),
                None,
            )
            observations.append(
                PostPageObservation(items=unique_items, has_more=has_more, cursor=cursor)
            )

    def walk(value: Any, depth: int = 0) -> None:
        if depth > 10:
            return
        if isinstance(value, dict):
            inspect_owner(value)
            for child in value.values():
                walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                walk(child, depth + 1)

    walk(data)
    return observations


def _cursor_fingerprint(cursor: Any) -> Optional[str]:
    """Return an irreversible correlation token for an in-memory cursor value."""
    if cursor is None:
        return None
    try:
        encoded = json.dumps(
            cursor,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError):
        encoded = repr(type(cursor).__name__).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _allowed_response(event: dict[str, Any]) -> Optional[tuple[str, str]]:
    """Return request id and query-free URL for an eligible response header."""
    if event.get("method") != "Network.responseReceived":
        return None
    params = event.get("params")
    if not isinstance(params, dict):
        return None
    response = params.get("response")
    if not isinstance(response, dict):
        return None
    request_id = params.get("requestId")
    url = response.get("url")
    if not isinstance(request_id, str) or not request_id or not isinstance(url, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if (
        parsed.scheme.lower() != "https"
        or parsed.username is not None
        or parsed.password is not None
        or not _is_allowed_host(parsed.hostname or "")
    ):
        return None
    resource_type = str(params.get("type") or "").lower()
    mime_type = str(response.get("mimeType") or "").lower()
    if resource_type not in {"xhr", "fetch"} and "json" not in mime_type:
        return None
    return request_id, sanitize_response_url(url)


def _response_http_status(event: dict[str, Any]) -> Optional[int]:
    """Return an exact integral CDP HTTP status, rejecting coercible values."""
    status = dig(event, "params", "response", "status")
    if isinstance(status, bool) or not isinstance(status, (int, float)):
        return None
    numeric_status = float(status)
    if not math.isfinite(numeric_status) or not numeric_status.is_integer():
        return None
    return int(numeric_status)


def _call_with_timeout(method, *args, timeout: float):
    """Pass a deadline to production APIs while retaining simple test fakes."""
    try:
        return method(*args, timeout=timeout)
    except TypeError as exc:
        message = str(exc)
        if "timeout" not in message or "unexpected keyword" not in message:
            raise
        return method(*args)


def _dom_snapshot(
    session: BrowserSession,
    requested_url: str,
    timeout: float,
) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    """Read cards only with an exact same-snapshot account identity."""
    snapshot = _call_with_timeout(session.evaluate, _DOM_CARDS_EXPRESSION, timeout=timeout)
    if not isinstance(snapshot, dict):
        return [], None
    canonical_url = canonical_profile_url("douyin", requested_url)
    if canonical_url is None:
        return [], None
    expected_sec_uid = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    raw_profile = snapshot.get("profile")
    if (
        not isinstance(raw_profile, dict)
        or not isinstance(raw_profile.get("sec_uid"), str)
        or raw_profile["sec_uid"] != expected_sec_uid
    ):
        return [], None
    profile = sanitize_profile_raw(raw_profile, requested_url, allow_dom_badge=True)
    if profile is None:
        return [], None
    cards = snapshot.get("cards")
    clean_cards = (
        [card for card in cards if isinstance(card, dict)]
        if isinstance(cards, list)
        else []
    )
    return clean_cards, profile


def _dom_profile_snapshot(
    session: BrowserSession,
    requested_url: str,
    timeout: float,
) -> Optional[dict[str, Any]]:
    """Read only the visible account header after a task-level restriction."""
    snapshot = _call_with_timeout(session.evaluate, _DOM_PROFILE_EXPRESSION, timeout=timeout)
    if isinstance(snapshot, dict) and "profile" in snapshot:
        snapshot = snapshot.get("profile")
    return sanitize_profile_raw(snapshot, requested_url, allow_dom_badge=True)


def _date_bound(raw: Any) -> Optional[float]:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
    return parsed.timestamp()


def _date_bounds(date_range: Any) -> Optional[tuple[Optional[float], Optional[float]]]:
    if not date_range or not isinstance(date_range, (tuple, list)):
        return None
    lower = _date_bound(date_range[0] if len(date_range) > 0 else None)
    upper = _date_bound(date_range[1] if len(date_range) > 1 else None)
    return (lower, upper)


def _item_timestamp(item: dict[str, Any]) -> Optional[float]:
    raw = item.get("create_time")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        created = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(created) or created < 0:
        return None
    return created / 1000.0 if created > 100_000_000_000 else created


def _date_relation(
    item: dict[str, Any],
    bounds: Optional[tuple[Optional[float], Optional[float]]],
) -> str:
    """Classify a post for target counting and conservative lower-bound stop."""
    if bounds is None:
        return "unknown"
    created = _item_timestamp(item)
    if created is None:
        return "unknown"
    lower, upper = bounds
    if upper is not None and created > upper:
        return "newer_than_range"
    if lower is not None and created < lower:
        if bool(item.get("is_top") or item.get("is_top_aweme")):
            return "unknown"
        return "past_lower_bound"
    return "in_range"


@contextmanager
def _collection_session(session_factory, cleanup_state: dict[str, Any]):
    """Retain collection state when a normal context exit reports cleanup failure."""
    try:
        with session_factory() as session:
            yield session
    except BrowserError as exc:
        if not getattr(exc, "is_cleanup_failure", False):
            raise
        cleanup_state["diagnostic_code"] = "BROWSER_CLEANUP_FAILED"
        cleanup_state["cleanup_codes"] = list(
            _sanitize_cleanup_diagnostics(getattr(exc, "cleanup_diagnostics", ()))
        )



def _validate_positive_bound(
    value: Any,
    upper: float | int,
    *,
    allow_float: bool,
    message: str,
) -> None:
    expected_types = (int, float) if allow_float else (int,)
    if (
        isinstance(value, bool)
        or not isinstance(value, expected_types)
        or not math.isfinite(value)
        or value <= 0
        or value > upper
    ):
        raise ValueError(message)
