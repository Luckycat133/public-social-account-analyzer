"""Bounded, standard-library observation of public Douyin page data.

The browser follows the public page normally.  This module observes eligible
CDP responses and falls back to visible DOM-card fields.  It does not issue
page-context API requests, copy signatures, or handle challenges.
"""

from __future__ import annotations

import copy
import json
import time
from typing import Any, Optional

from ._constants import (
    DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS,
    DOUYIN_BROWSER_VISIBLE_RESTRICTION_SOURCE,
    PUBLIC_ALL_DEFAULT_MAX_SCROLLS,
    PUBLIC_ALL_DEFAULT_MAX_SECONDS,
    validate_public_all_budgets,
    validate_public_limit,
)
from ._douyin_cdp_client import (
    DouyinBrowserResult as DouyinBrowserResult,
    PostPageObservation as PostPageObservation,
    _AccountPostCandidateAudit as _AccountPostCandidateAudit,
    _DETAIL_RESPONSE_PATHS as _DETAIL_RESPONSE_PATHS,
    _allowed_response,
    _audit_account_post_candidate,
    _bound_detail_item,
    _call_with_timeout,
    _collection_session,
    _container_account_binding as _container_account_binding,
    _cursor_fingerprint,
    _date_bound as _date_bound,
    _date_bounds,
    _date_relation,
    _detail_identity_conflicts,
    _detail_response_candidates,
    _dom_profile_snapshot,
    _dom_snapshot,
    _has_visible_detail_evidence,
    _is_account_post_response,
    _is_valid_pagination_cursor as _is_valid_pagination_cursor,
    _item_belongs_to_account as _item_belongs_to_account,
    _item_timestamp,
    _normalized_has_more as _normalized_has_more,
    _response_account_binding,
    _response_http_status,
    _strict_query_component as _strict_query_component,
    _validate_positive_bound,
    detect_restriction as detect_restriction,
    extract_post_page_observations as extract_post_page_observations,
    sanitize_response_url as sanitize_response_url,
)
from ._douyin_dom_extractors import (
    _ACCOUNT_BINDING_KEYS as _ACCOUNT_BINDING_KEYS,
    _ACCOUNT_ID as _ACCOUNT_ID,
    _ACCOUNT_POST_LIST_OWNER_PATHS as _ACCOUNT_POST_LIST_OWNER_PATHS,
    _ACCOUNT_POST_LIST_PATHS as _ACCOUNT_POST_LIST_PATHS,
    _ALLOWED_RESPONSE_HOSTS as _ALLOWED_RESPONSE_HOSTS,
    _BINDING_ABSENT as _BINDING_ABSENT,
    _BINDING_CONFLICT as _BINDING_CONFLICT,
    _BINDING_INVALID as _BINDING_INVALID,
    _BINDING_MATCH as _BINDING_MATCH,
    _DOM_CARDS_EXPRESSION as _DOM_CARDS_EXPRESSION,
    _DOM_DETAIL_EXPRESSION as _DOM_DETAIL_EXPRESSION,
    _DOM_PROFILE_EXPRESSION as _DOM_PROFILE_EXPRESSION,
    _DOM_PROFILE_HELPERS as _DOM_PROFILE_HELPERS,
    _GENERIC_CERTIFICATION_LABELS as _GENERIC_CERTIFICATION_LABELS,
    _HEX_PAIR as _HEX_PAIR,
    _ITEM_DETAIL_KEYS as _ITEM_DETAIL_KEYS,
    _ITEM_LIST_KEYS as _ITEM_LIST_KEYS,
    _KNOWN_STATISTICS as _KNOWN_STATISTICS,
    _KNOWN_VIDEO_FIELDS as _KNOWN_VIDEO_FIELDS,
    _NEGATIVE_CERTIFICATION_LABELS as _NEGATIVE_CERTIFICATION_LABELS,
    _POST_ID as _POST_ID,
    _POST_PATH as _POST_PATH,
    _PROFILE_CONFLICT_FIELDS as _PROFILE_CONFLICT_FIELDS,
    _PROFILE_HINT_KEYS as _PROFILE_HINT_KEYS,
    _VISIBLE_METRIC_NUMBER as _VISIBLE_METRIC_NUMBER,
    _account_id_strength as _account_id_strength,
    _account_post_item_id as _account_post_item_id,
    _certification_text as _certification_text,
    _dedup_merge_aweme_items as _dedup_merge_aweme_items,
    _first_present as _first_present,
    _is_allowed_host as _is_allowed_host,
    _is_missing as _is_missing,
    _is_trustworthy_aweme as _is_trustworthy_aweme,
    _item_id,
    _merge_missing,
    _merge_profile_evidence,
    _normalize_profile_conflicts as _normalize_profile_conflicts,
    _post_reference_from_public_url as _post_reference_from_public_url,
    _public_count as _public_count,
    _public_text as _public_text,
    _public_verified as _public_verified,
    _verification_evidence as _verification_evidence,
    _verification_strength as _verification_strength,
    _verification_type_status as _verification_type_status,
    _visible_metric_value as _visible_metric_value,
    canonical_post_url as canonical_post_url,
    canonical_post_url_for_item as canonical_post_url_for_item,
    extract_aweme_items as extract_aweme_items,
    extract_dom_items as extract_dom_items,
    extract_profile_raw as extract_profile_raw,
    sanitize_profile_raw as sanitize_profile_raw,
)
from .browser_backend import BrowserError, BrowserSession
from .url_policy import canonical_item_url, canonical_profile_url


MAX_SECONDS = 90.0
MAX_SCROLLS = 20
MAX_IDLE_ROUNDS = 3
DETAIL_DEFAULT_MAX_SECONDS = 20.0
DETAIL_MAX_SECONDS = 90.0
DETAIL_DEFAULT_MAX_CANDIDATES = 8
DETAIL_MAX_CANDIDATES = 32
DETAIL_DEFAULT_MAX_BODY_CHARS = 1_000_000
DETAIL_MAX_BODY_CHARS = 4_000_000
ACCOUNT_PAGE_CONTEXT_MAX_BODY_CHARS = 4_000_000



def collect_account_page(
    url: str,
    *,
    limit: int,
    date_range: Any = None,
    all_posts: bool = False,
    max_seconds: Optional[float] = None,
    max_scrolls: Optional[int] = None,
    cookie_records: tuple[dict[str, Any], ...] = (),
    session_factory=BrowserSession,
    monotonic=time.monotonic,
    sleep=time.sleep,
) -> DouyinBrowserResult:
    """Observe public response bodies within hard time/scroll/idle boundaries."""
    canonical_url = canonical_profile_url("douyin", url)
    if canonical_url is None:
        raise ValueError("invalid Douyin profile URL")
    expected_sec_uid = canonical_url.rstrip("/").rsplit("/", 1)[-1]
    if all_posts:
        requested, seconds_budget, scroll_budget = validate_public_all_budgets(
            limit,
            PUBLIC_ALL_DEFAULT_MAX_SECONDS if max_seconds is None else max_seconds,
            PUBLIC_ALL_DEFAULT_MAX_SCROLLS if max_scrolls is None else max_scrolls,
        )
    else:
        requested = validate_public_limit(limit)
        _, seconds_budget, scroll_budget = validate_public_all_budgets(
            requested,
            MAX_SECONDS if max_seconds is None else max_seconds,
            MAX_SCROLLS if max_scrolls is None else max_scrolls,
        )
    deadline = monotonic() + seconds_budget
    bounds = _date_bounds(date_range)
    items: dict[str, dict[str, Any]] = {}
    pending: dict[str, dict[str, Any]] = {}
    safe_paths: list[str] = []
    candidate_response_count = 0
    failed_account_post_count = 0
    cleanup_state: dict[str, Any] = {}
    restriction: Optional[str] = None
    scrolls = 0
    idle = 0
    stop_condition: Optional[str] = None
    deadline_expired = False
    round_in_progress = False
    round_start_count = 0
    in_range_since_boundary = False
    past_lower_bound_since_boundary = False
    date_confirmation_pending = False
    observed_page_count = 0
    terminal_page_observed = False
    cursor_fingerprints: set[str] = set()
    repeated_cursor_count = 0
    profile_raw: Optional[dict[str, Any]] = None

    def remaining() -> float:
        return max(0.0, deadline - monotonic())

    def target_count() -> int:
        if all_posts or bounds is None:
            return len(items)
        return sum(_date_relation(item, bounds) == "in_range" for item in items.values())

    def store_network_item(raw_item: dict[str, Any]) -> None:
        nonlocal in_range_since_boundary, past_lower_bound_since_boundary
        item_id = _item_id(raw_item)
        if item_id is None:
            return
        incoming = copy.deepcopy(raw_item)
        incoming["_collection_source"] = "network"
        if item_id in items:
            before_relation = _date_relation(items[item_id], bounds)
            _merge_missing(items[item_id], incoming)
            relation = _date_relation(items[item_id], bounds)
            if relation == "in_range" and before_relation != "in_range":
                in_range_since_boundary = True
            elif relation == "past_lower_bound" and before_relation != "past_lower_bound":
                past_lower_bound_since_boundary = True
            return
        items[item_id] = incoming
        relation = _date_relation(incoming, bounds)
        if relation == "in_range":
            in_range_since_boundary = True
        elif relation == "past_lower_bound":
            past_lower_bound_since_boundary = True

    def consume_decoded(
        decoded: Any,
        *,
        is_account_post_response: bool,
        account_binding: str,
        blocks_exhaustive: bool,
    ) -> tuple[bool, Optional[PostPageObservation]]:
        nonlocal observed_page_count, terminal_page_observed
        nonlocal repeated_cursor_count, stop_condition, profile_raw
        nonlocal failed_account_post_count
        before = len(items)
        audit = (
            _audit_account_post_candidate(decoded, expected_sec_uid, account_binding)
            if is_account_post_response
            else None
        )
        if audit is not None and audit.invalid:
            if blocks_exhaustive:
                failed_account_post_count += 1
            for item in audit.items:
                store_network_item(item)
            return len(items) > before, None
        observations = (
            [audit.observation]
            if audit is not None and audit.observation is not None
            else []
        )
        if audit is None or (account_binding != _BINDING_CONFLICT and not audit.invalid):
            discovered_profile = extract_profile_raw(decoded, url)
            if discovered_profile is not None:
                if profile_raw is None:
                    profile_raw = discovered_profile
                else:
                    _merge_profile_evidence(profile_raw, discovered_profile)
        if blocks_exhaustive and not observations:
            failed_account_post_count += 1
        observation_result: Optional[PostPageObservation] = None
        for observation in observations:
            observation_result = observation
            observed_page_count += 1
            fingerprint = _cursor_fingerprint(observation.cursor)
            if fingerprint is not None:
                if fingerprint in cursor_fingerprints:
                    repeated_cursor_count += 1
                    if all_posts and observation.has_more is not False:
                        stop_condition = "repeated_cursor"
                else:
                    cursor_fingerprints.add(fingerprint)
            if observation.has_more is False:
                terminal_page_observed = True
                if all_posts and stop_condition != "repeated_cursor":
                    stop_condition = "terminal_page"
            for item in observation.items:
                store_network_item(item)
        return len(items) > before, observation_result

    def read_pending(request_id: str, session: BrowserSession) -> bool:
        nonlocal failed_account_post_count
        candidate = pending.get(request_id)
        if candidate is None:
            return False
        budget = remaining()
        if budget <= 0:
            return False
        try:
            body = _call_with_timeout(session.get_response_body, request_id, timeout=budget)
        except (BrowserError, KeyError, RuntimeError, TypeError, UnicodeError):
            candidate["attempts"] += 1
            return False
        try:
            decoded = json.loads(body)
        except (json.JSONDecodeError, TypeError, UnicodeError):
            pending.pop(request_id, None)
            if candidate["blocks_exhaustive"]:
                failed_account_post_count += 1
            return False
        pending.pop(request_id, None)
        safe_url = candidate["safe_url"]
        if safe_url not in safe_paths:
            safe_paths.append(safe_url)
        added, _ = consume_decoded(
            decoded,
            is_account_post_response=candidate["is_account_post_response"],
            account_binding=candidate["account_binding"],
            blocks_exhaustive=candidate["blocks_exhaustive"],
        )
        return added

    def flush_pending(session: BrowserSession, *, drain: bool = False) -> None:
        for request_id in list(pending):
            read_pending(request_id, session)
            if (not drain and target_count() >= requested) or remaining() <= 0:
                break

    def process_event(event: Optional[dict[str, Any]], session: BrowserSession) -> None:
        nonlocal candidate_response_count, failed_account_post_count
        method = event.get("method") if isinstance(event, dict) else None
        params = event.get("params") if isinstance(event, dict) else None
        params = params if isinstance(params, dict) else {}
        candidate = _allowed_response(event or {})
        if candidate:
            candidate_response_count += 1
            request_id, safe_url = candidate
            if safe_url not in safe_paths:
                safe_paths.append(safe_url)
            is_account_post_response = _is_account_post_response(event or {})
            account_binding = _response_account_binding(event or {}, expected_sec_uid)
            blocks_exhaustive = bool(
                is_account_post_response and account_binding != _BINDING_CONFLICT
            )
            if blocks_exhaustive and _response_http_status(event or {}) != 200:
                failed_account_post_count += 1
                return
            pending[request_id] = {
                "safe_url": safe_url,
                "is_account_post_response": is_account_post_response,
                "account_binding": account_binding,
                "blocks_exhaustive": blocks_exhaustive,
                "ready": False,
                "attempts": 0,
                "quiet_retried": False,
            }
            return
        if method == "Network.loadingFinished":
            request_id = params.get("requestId")
            if isinstance(request_id, str) and request_id in pending:
                pending[request_id]["ready"] = True
                read_pending(request_id, session)
            return
        if method == "Network.loadingFailed":
            request_id = params.get("requestId")
            if isinstance(request_id, str):
                failed_candidate = pending.pop(request_id, None)
                if failed_candidate is not None and failed_candidate["blocks_exhaustive"]:
                    failed_account_post_count += 1

    def retry_pending_at_quiet_boundary(session: BrowserSession) -> bool:
        attempted = False
        for request_id in list(pending):
            candidate = pending.get(request_id)
            if candidate is None or candidate["quiet_retried"]:
                continue
            candidate["quiet_retried"] = True
            attempted = True
            read_pending(request_id, session)
            if remaining() <= 0:
                break
        return attempted

    def drain_terminal_until_quiet(session: BrowserSession) -> None:
        nonlocal deadline_expired, restriction, stop_condition
        needs_page_check = True
        while True:
            budget = remaining()
            if budget <= 0:
                deadline_expired = True
                stop_condition = "timeout"
                return
            event = session.poll_event(timeout=min(1.0, budget))
            if event is not None:
                process_event(event, session)
                needs_page_check = True
                continue
            if retry_pending_at_quiet_boundary(session):
                needs_page_check = True
                continue
            if needs_page_check:
                budget = remaining()
                if budget <= 0:
                    deadline_expired = True
                    stop_condition = "timeout"
                    return
                visible_text = _call_with_timeout(session.page_text, timeout=budget)
                if remaining() <= 0:
                    deadline_expired = True
                    stop_condition = "timeout"
                    return
                restriction = detect_restriction(visible_text)
                if restriction:
                    stop_condition = restriction
                    return
                needs_page_check = False
                continue
            return

    with _collection_session(session_factory, cleanup_state) as session:
        if cookie_records:
            session.set_cookie_records(cookie_records)
        budget = remaining()
        if budget <= 0:
            deadline_expired = True
            stop_condition = "timeout"
        else:
            _call_with_timeout(session.navigate, url, timeout=min(30.0, budget))

        while (
            not deadline_expired
            and target_count() < requested
            and not (all_posts and stop_condition in {"terminal_page", "repeated_cursor"})
        ):
            budget = remaining()
            if budget <= 0:
                deadline_expired = True
                stop_condition = "timeout"
                break

            event = session.poll_event(timeout=min(1.0, budget))
            process_event(event, session)
            if event is None:
                flush_pending(session, drain=all_posts)

            budget = remaining()
            if budget <= 0:
                deadline_expired = True
                stop_condition = "timeout"
                break
            visible_text = _call_with_timeout(session.page_text, timeout=budget)
            if remaining() <= 0:
                deadline_expired = True
                stop_condition = "timeout"
                break
            restriction = detect_restriction(visible_text)
            if restriction:
                stop_condition = restriction
                break
            if all_posts and stop_condition in {"terminal_page", "repeated_cursor"}:
                break
            if target_count() >= requested:
                stop_condition = "limit"
                break
            if event is not None:
                continue

            if round_in_progress:
                idle = 0 if len(items) > round_start_count else idle + 1
                if not all_posts and date_confirmation_pending:
                    if not in_range_since_boundary:
                        stop_condition = "date_lower_bound"
                        break
                elif not all_posts and past_lower_bound_since_boundary:
                    date_confirmation_pending = True
                if idle >= MAX_IDLE_ROUNDS:
                    stop_condition = "idle"
                    break
            elif not all_posts and past_lower_bound_since_boundary:
                date_confirmation_pending = True

            if scrolls >= scroll_budget:
                stop_condition = "max_scrolls"
                break

            round_start_count = len(items)
            in_range_since_boundary = False
            past_lower_bound_since_boundary = False
            budget = remaining()
            if budget <= 0:
                deadline_expired = True
                stop_condition = "timeout"
                break
            _call_with_timeout(session.scroll_by, 1, timeout=budget)
            scrolls += 1
            round_in_progress = True
            budget = remaining()
            if budget <= 0:
                deadline_expired = True
                stop_condition = "timeout"
                break
            sleep(min(1.0, budget))

        cards: list[dict[str, Any]] = []
        visible_profile: Optional[dict[str, Any]] = None
        if not deadline_expired:
            budget = remaining()
            if budget > 0:
                try:
                    if restriction:
                        visible_profile = _dom_profile_snapshot(session, url, budget)
                    else:
                        cards, visible_profile = _dom_snapshot(session, url, budget)
                except Exception:
                    if not restriction:
                        raise
                    cards, visible_profile = [], None
                if remaining() <= 0:
                    deadline_expired = True
                    stop_condition = "timeout"
            else:
                deadline_expired = True
                stop_condition = "timeout"

        if (
            all_posts
            and terminal_page_observed
            and not deadline_expired
            and not restriction
        ):
            drain_terminal_until_quiet(session)

        if visible_profile is not None:
            if profile_raw is None:
                profile_raw = visible_profile
            else:
                _merge_profile_evidence(profile_raw, visible_profile)
        if not restriction:
            for item in extract_dom_items(cards):
                item_id = str(item["aweme_id"])
                if item_id not in items:
                    items[item_id] = item
                else:
                    _merge_missing(items[item_id], item)
        network_count = sum(
            item.get("_collection_source") == "network" for item in items.values()
        )

    observed_items = list(items.values())
    range_items = (
        [item for item in observed_items if _date_relation(item, bounds) == "in_range"]
        if bounds is not None
        else observed_items
    )
    unknown_date_count = (
        sum(_item_timestamp(item) is None for item in observed_items)
        if bounds is not None
        else 0
    )
    if bounds is not None and not all_posts:
        matched_ids = {_item_id(item) for item in range_items}
        remaining_items = [
            item for item in observed_items if _item_id(item) not in matched_ids
        ]
        final = (range_items + remaining_items)[:requested]
    else:
        final = observed_items[:requested]
    dom_count = sum(item.get("_collection_source") == "dom" for item in final)
    source = (
        "network+dom"
        if network_count and dom_count
        else "dom"
        if dom_count
        else "network"
        if network_count
        else "none"
    )
    item_budget_truncated = len(items) > requested
    unresolved_account_post_count = sum(
        bool(candidate["blocks_exhaustive"]) for candidate in pending.values()
    )
    account_post_candidates_complete = bool(
        failed_account_post_count == 0 and unresolved_account_post_count == 0
    )
    if restriction:
        stop_condition = restriction
    elif deadline_expired or stop_condition == "timeout":
        stop_condition = "timeout"
    elif all_posts and repeated_cursor_count:
        stop_condition = "repeated_cursor"
    elif all_posts and terminal_page_observed and not item_budget_truncated:
        stop_condition = "terminal_page"
    elif (len(range_items) if bounds is not None and not all_posts else len(final)) >= requested:
        stop_condition = "max_items" if all_posts else "limit"
    elif stop_condition is None:
        stop_condition = "timeout" if deadline_expired else "idle"
    is_exhaustive = bool(
        all_posts
        and terminal_page_observed
        and not item_budget_truncated
        and not deadline_expired
        and not restriction
        and repeated_cursor_count == 0
        and account_post_candidates_complete
        and stop_condition == "terminal_page"
    )
    if profile_raw is not None:
        sanitized_profile = sanitize_profile_raw(
            profile_raw, url, allow_dom_badge=True
        )
        if sanitized_profile is not None:
            profile_raw = sanitized_profile
    return DouyinBrowserResult(
        profile_raw=profile_raw,
        aweme_items=final,
        source=source,
        restriction=restriction,
        diagnostic_code=cleanup_state.get("diagnostic_code"),
        diagnostics={
            "scroll_rounds": scrolls,
            "candidate_response_count": candidate_response_count,
            "response_paths": safe_paths,
            "pending_response_count": len(pending),
            "unresolved_account_post_count": unresolved_account_post_count,
            "failed_account_post_count": failed_account_post_count,
            "page_context_fallback_used": False,
            "page_context_request_count": 0,
            "stop_condition": stop_condition,
            **(
                {"cleanup_codes": cleanup_state["cleanup_codes"]}
                if cleanup_state.get("cleanup_codes")
                else {}
            ),
        },
        coverage={
            "requested_all": bool(all_posts),
            "evidence_access": (
                "user_authorized_session" if cookie_records else "anonymous_public"
            ),
            "browser_fallback_requested": True,
            "browser_fallback_launched": True,
            "browser_evidence_source": source,
            "page_context_fallback_used": False,
            "page_context_request_count": 0,
            **(
                {
                    "restriction_source": DOUYIN_BROWSER_VISIBLE_RESTRICTION_SOURCE,
                    "restriction_marker": DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS[restriction],
                }
                if restriction in DOUYIN_BROWSER_VISIBLE_RESTRICTION_MARKERS
                else {}
            ),
            "scroll_rounds": scrolls,
            "max_seconds": float(seconds_budget),
            "max_scrolls": scroll_budget,
            **({"max_items": requested} if all_posts else {}),
            "is_exhaustive": is_exhaustive,
            "terminal_page_observed": terminal_page_observed,
            "observed_page_count": observed_page_count,
            "observed_post_count": len(observed_items),
            "cursor_fingerprint_count": len(cursor_fingerprints),
            "repeated_cursor_count": repeated_cursor_count,
            "stop_condition": stop_condition,
            "unknown_date_count": unknown_date_count,
            "range_match_count": len(range_items) if bounds is not None else len(final),
            "range_filter_applied": bounds is not None,
            "range_no_match": bool(bounds is not None and observed_items and not range_items),
        },
    )



def collect_post_page(
    url: str,
    *,
    max_seconds: float = DETAIL_DEFAULT_MAX_SECONDS,
    max_candidates: int = DETAIL_DEFAULT_MAX_CANDIDATES,
    max_body_chars: int = DETAIL_DEFAULT_MAX_BODY_CHARS,
    cookie_records: tuple[dict[str, Any], ...] = (),
    session_factory=BrowserSession,
    monotonic=time.monotonic,
) -> DouyinBrowserResult:
    """Collect one already-known public detail item in one bounded session."""
    canonical_url = canonical_item_url("douyin", url)
    if canonical_url is None:
        raise ValueError("invalid Douyin item URL")
    _validate_positive_bound(
        max_seconds, DETAIL_MAX_SECONDS, allow_float=True, message="invalid detail max_seconds"
    )
    _validate_positive_bound(
        max_candidates, DETAIL_MAX_CANDIDATES, allow_float=False, message="invalid detail max_candidates"
    )
    _validate_positive_bound(
        max_body_chars, DETAIL_MAX_BODY_CHARS, allow_float=False, message="invalid detail max_body_chars"
    )
    deadline = monotonic() + float(max_seconds)
    pending: dict[str, str] = {}
    candidate_count = 0
    item: Optional[dict[str, Any]] = None
    restriction: Optional[str] = None
    identity_conflict = False
    deadline_expired = False
    source = "network"
    cleanup_state: dict[str, Any] = {}

    with _collection_session(session_factory, cleanup_state) as session:
        if cookie_records:
            session.set_cookie_records(cookie_records)
        budget = max(0.0, deadline - monotonic())
        if budget > 0:
            _call_with_timeout(
                session.navigate, canonical_url, timeout=min(float(max_seconds), budget)
            )
        else:
            deadline_expired = True
        while item is None and restriction is None:
            budget = max(0.0, deadline - monotonic())
            if budget <= 0:
                deadline_expired = True
                break
            event = session.poll_event(timeout=min(1.0, budget))
            method = event.get("method") if isinstance(event, dict) else None
            params = event.get("params") if isinstance(event, dict) else None
            params = params if isinstance(params, dict) else {}
            allowed = _allowed_response(event or {})
            discovered: Optional[dict[str, Any]] = None
            if allowed is not None:
                request_id, safe_url = allowed
                if candidate_count < max_candidates:
                    candidate_count += 1
                    pending[request_id] = safe_url
            elif method == "Network.loadingFinished":
                request_id = params.get("requestId")
                if isinstance(request_id, str) and request_id in pending:
                    pending.pop(request_id, None)
                    body_budget = max(0.0, deadline - monotonic())
                    if body_budget <= 0:
                        deadline_expired = True
                        body = None
                    else:
                        try:
                            body = _call_with_timeout(
                                session.get_response_body, request_id, timeout=body_budget
                            )
                        except (
                            BrowserError,
                            KeyError,
                            RuntimeError,
                            TypeError,
                            UnicodeError,
                        ):
                            body = None
                    if isinstance(body, str) and len(body) <= max_body_chars:
                        try:
                            decoded = json.loads(body)
                        except (json.JSONDecodeError, TypeError, UnicodeError):
                            decoded = None
                        candidates = _detail_response_candidates(decoded)
                        identity_conflict = any(
                            _detail_identity_conflicts(candidate, canonical_url)
                            for candidate in candidates
                        )
                        if not identity_conflict:
                            for candidate in candidates:
                                discovered = _bound_detail_item(candidate, canonical_url)
                                if discovered is not None:
                                    break

            budget = max(0.0, deadline - monotonic())
            if budget <= 0:
                deadline_expired = True
                break
            visible_text = _call_with_timeout(session.page_text, timeout=budget)
            restriction = detect_restriction(visible_text)
            if restriction is not None:
                break
            if deadline - monotonic() <= 0:
                deadline_expired = True
                break
            if identity_conflict:
                break
            if discovered is not None:
                item = discovered
                break
            if event is None:
                break

        if item is None and restriction is None and not identity_conflict:
            budget = max(0.0, deadline - monotonic())
            if budget > 0:
                snapshot = _call_with_timeout(
                    session.evaluate, _DOM_DETAIL_EXPRESSION, timeout=budget
                )
                if deadline - monotonic() <= 0:
                    deadline_expired = True
                elif isinstance(snapshot, dict):
                    identity_conflict = _detail_identity_conflicts(snapshot, canonical_url)
                    if not identity_conflict and _has_visible_detail_evidence(snapshot):
                        item = _bound_detail_item(snapshot, canonical_url)
                        if item is not None:
                            item["_collection_source"] = "dom"
                            source = "dom"
            else:
                deadline_expired = True

    return DouyinBrowserResult(
        aweme_items=[item] if item is not None else [],
        source=source,
        restriction=restriction,
        diagnostic_code=(
            cleanup_state.get("diagnostic_code")
            or ("DETAIL_ID_MISMATCH" if identity_conflict else None)
        ),
        diagnostics={
            "candidate_response_count": candidate_count,
            "pending_response_count": len(pending),
            "stop_condition": restriction
            or (
                "id_mismatch"
                if identity_conflict
                else "detail"
                if item is not None
                else "timeout"
                if deadline_expired
                else "empty"
            ),
            **(
                {"cleanup_codes": cleanup_state["cleanup_codes"]}
                if cleanup_state.get("cleanup_codes")
                else {}
            ),
        },
    )
