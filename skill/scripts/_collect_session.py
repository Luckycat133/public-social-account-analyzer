"""Post-list detail enrichment and comment persistence for a collection session."""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any

from _collect_cli import (
    ArtifactWriteError,
    WorkspaceContractError,
    _TASK_PROTECTION_REASONS,
    _WorkspaceReservation,
)
from _collect_finalize import _append_error_entry, _stop_reason_from_exc
# Keep the established session imports (including collect.py's CLI seams).
from _collect_recovery import (
    _CHECKPOINT_ARTIFACTS,
    _CHECKPOINT_FORMAT,
    _CHECKPOINT_STAGE,
    _RESUME_ISO_WITH_CLOCK,
    _canonical_checkpoint_json,
    _canonical_resume_identity,
    _checkpoint_parameters,
    _latest_resume_published_at,
    _load_collection_checkpoint,
    _load_committed_resume,
    _load_existing_posts,
    _merge_incremental,
    _parse_resume_posts,
    _post_key,
    _resume_json_object,
    _strict_checkpoint_object,
    _validate_resume_identity,
    _write_collection_checkpoint,
)
from analysis.normalize import dedup_posts, to_bool_flag
from collectors._douyin_detail_contract import (
    MISSING_P0_DETAIL,
    P0_DETAIL_FIELDS,
    derive_detail_contract,
    detail_value_is_observed,
    set_detail_contract,
)
from collectors.base import BaseCollector
from collectors.url_policy import canonical_item_url, canonical_profile_url


def _douyin_item_url(post: dict) -> str | None:
    """Return a genuine ID-matching Douyin item URL, never a profile URL."""
    post_id = str(post.get("post_id") or "")
    post_url = post.get("post_url")
    if re.fullmatch(r"\d+", post_id) is None or not isinstance(post_url, str):
        return None
    return canonical_item_url("douyin", post_url, post_id)


def _set_detail_status(post: dict, status: str) -> None:
    metrics = post.get("platform_metrics")
    post["platform_metrics"] = dict(metrics) if isinstance(metrics, dict) else {}
    post["platform_metrics"]["detail_status"] = status


def _set_detail_protection(
    post: dict,
    *,
    attempted: bool,
    stop_reason: str,
) -> None:
    _set_detail_status(post, "UNAVAILABLE")
    post["platform_metrics"]["detail_attempted"] = attempted
    post["platform_metrics"]["detail_stop_reason"] = stop_reason


def _comment_parent_is_analysis_eligible(platform: str, post: dict) -> bool:
    if not isinstance(post, dict) or post.get("platform") != platform:
        return False
    post_id = str(post.get("post_id") or "").strip()
    if not post_id:
        return False
    status = BaseCollector._canon_status_with_source(post.get("collection_status"))[0]
    if status not in {"SUCCESS", "PARTIAL"}:
        return False
    return not any(
        to_bool_flag(post.get(field)) is True
        for field in ("is_pinned", "is_repost", "is_promoted")
    )


def _valid_comment_parent(platform: str, post: dict) -> tuple[str, str] | None:
    if not _comment_parent_is_analysis_eligible(platform, post):
        return None
    post_id = str(post.get("post_id") or "").strip()
    post_url = post.get("post_url")
    if not post_id or not isinstance(post_url, str):
        return None
    canonical = canonical_item_url(platform, post_url, post_id)
    return (post_id, canonical) if canonical else None


def _canonicalize_post_urls(platform: str, posts: list[dict]) -> None:
    """Canonicalize item evidence and disclosed profile-card source anchors."""
    for post in posts:
        post_id = str(post.get("post_id") or "").strip()
        post["post_url"] = canonical_item_url(platform, post.get("post_url"), post_id)
        item_source_url = canonical_item_url(platform, post.get("source_url"), post_id)
        metrics = post.get("platform_metrics")
        profile_card_anchor = (
            isinstance(metrics, dict)
            and metrics.get("local_record_key") is True
            and metrics.get("item_url_known") is False
        )
        post["source_url"] = item_source_url or (
            canonical_profile_url(platform, post.get("source_url"))
            if profile_card_anchor
            else None
        )


def _normalize_comment_record(
    value: Any,
    parent_post_id: str,
    parent_post_url: str,
    occurred_at: str,
) -> dict | None:
    if not isinstance(value, dict):
        return None
    for key in ("parent_post_id", "post_id"):
        supplied = value.get(key)
        if supplied is not None and str(supplied).strip() != parent_post_id:
            return None
    for key in ("parent_post_url", "post_url"):
        supplied = value.get(key)
        if supplied is not None and supplied != parent_post_url:
            return None
    comment_id = value.get("comment_id")
    if isinstance(comment_id, bool) or not isinstance(comment_id, (str, int)):
        return None
    comment_id = str(comment_id).strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", comment_id) is None:
        return None

    def optional_text(key: str) -> str | None:
        item = value.get(key)
        if item is None:
            return None
        if not isinstance(item, str):
            raise ValueError(key)
        return item.strip() or None

    try:
        author = optional_text("author")
        text = optional_text("text")
        published_at = optional_text("published_at")
        collected_at = optional_text("collected_at") or occurred_at
    except ValueError:
        return None
    for timestamp in (published_at, collected_at):
        if timestamp is None:
            continue
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return None
    likes = value.get("likes")
    if likes is not None and (type(likes) is not int or likes < 0):
        return None
    return {
        "comment_id": comment_id,
        "parent_post_id": parent_post_id,
        "parent_post_url": parent_post_url,
        "author": author,
        "text": text,
        "likes": likes,
        "published_at": published_at,
        "collected_at": collected_at,
    }


def _write_comments_atomic(
    path: str,
    records: list[dict],
    *,
    reservation: _WorkspaceReservation | None = None,
) -> bool:
    if reservation is None:
        return False
    try:
        relative_path = os.path.relpath(path, reservation.path)
        with reservation.open_text(relative_path) as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return True
    except ArtifactWriteError:
        return False
    except WorkspaceContractError:
        raise
    except Exception:
        return False


def _enrich_douyin_details(
    adapter,
    posts: list[dict],
    error_log: list[dict],
    occurred_at: str,
    *,
    blocked_reason: str | None = None,
) -> int:
    """Fill only missing public fields; isolate and sanitize item failures."""
    unavailable_count = 0
    protection_reason = (
        blocked_reason if blocked_reason in _TASK_PROTECTION_REASONS else None
    )
    for post in posts:
        initial_status = post.get("collection_status")
        if initial_status not in {"SUCCESS", "PARTIAL"}:
            continue
        trusted_missing: tuple[str, ...] = ()
        trusted_duration_not_applicable = False
        take_provenance = getattr(adapter, "_take_trusted_detail_provenance", None)
        if callable(take_provenance):
            try:
                candidate = take_provenance(post)
            except Exception:
                candidate = ()
            if (
                isinstance(candidate, tuple)
                and len(candidate) == 2
                and isinstance(candidate[0], (list, tuple))
            ):
                trusted_missing = tuple(
                    field for field in candidate[0] if field in P0_DETAIL_FIELDS
                )
                trusted_duration_not_applicable = candidate[1] is True
        trusted_detail_only_partial = bool(trusted_missing)
        can_upgrade = initial_status == "SUCCESS" or (
            initial_status == "PARTIAL" and trusted_detail_only_partial
        )
        missing, reasons = derive_detail_contract(
            post,
            trusted_missing_fields=trusted_missing,
            trusted_duration_not_applicable=trusted_duration_not_applicable,
            trusted_detail_only_partial=trusted_detail_only_partial,
        )
        set_detail_contract(post, missing, reasons)
        if missing or reasons:
            post["collection_status"] = "PARTIAL"
        if not missing:
            _set_detail_status(post, "NOT_NEEDED")
            if can_upgrade and not reasons and post.get("collection_status") == "PARTIAL":
                post["collection_status"] = "SUCCESS"
            continue
        if protection_reason is not None:
            unavailable_count += 1
            _set_detail_protection(post, attempted=False, stop_reason=protection_reason)
            continue
        item_url = _douyin_item_url(post)
        if item_url is None:
            unavailable_count += 1
            _set_detail_status(post, "UNAVAILABLE")
            _append_error_entry(
                error_log,
                "collect_post_detail",
                "POST_UNAVAILABLE",
                message="作品详情补充跳过：缺少可验证的单条作品 URL",
                occurred_at=occurred_at,
            )
            continue
        try:
            detail = adapter.collect_post_detail(item_url)
            if not isinstance(detail, dict):
                raise ValueError("invalid detail result")
            if str(detail.get("post_id") or "") != str(post.get("post_id") or ""):
                raise ValueError("mismatched detail post id")
        except Exception as error:
            unavailable_count += 1
            reason = _stop_reason_from_exc(error)
            if reason in _TASK_PROTECTION_REASONS:
                protection_reason = reason
                _set_detail_protection(post, attempted=True, stop_reason=reason)
                _append_error_entry(
                    error_log,
                    "collect_post_detail",
                    reason,
                    url=item_url,
                    occurred_at=occurred_at,
                )
                continue
            _set_detail_status(post, "UNAVAILABLE")
            _append_error_entry(
                error_log,
                "collect_post_detail",
                "POST_UNAVAILABLE",
                url=item_url,
                occurred_at=occurred_at,
            )
            continue
        resolved: set[str] = set()
        for field in missing:
            value = detail.get(field)
            if detail_value_is_observed(field, value, content_type=post.get("content_type")):
                post[field] = value
                resolved.add(field)
        remaining = [field for field in missing if field not in resolved]
        if remaining:
            unavailable_count += 1
            post["collection_status"] = "PARTIAL"
            set_detail_contract(post, remaining, reasons)
            _set_detail_status(post, "UNAVAILABLE")
            _append_error_entry(
                error_log,
                "collect_post_detail",
                "POST_UNAVAILABLE",
                url=item_url,
                message="作品详情补充不完整",
                occurred_at=occurred_at,
            )
            continue

        remaining_reasons = [r for r in reasons if r != MISSING_P0_DETAIL]
        set_detail_contract(post, [], remaining_reasons)
        _set_detail_status(post, "SUCCESS")
        if (
            can_upgrade
            and not remaining_reasons
            and post.get("collection_status") == "PARTIAL"
        ):
            post["collection_status"] = "SUCCESS"
    return unavailable_count


def _collect_and_persist_comments(
    adapter,
    posts: list[dict],
    path: str,
    error_log: list[dict],
    occurred_at: str,
    reservation: _WorkspaceReservation | None = None,
    *,
    blocked_reason: str | None = None,
) -> dict:
    per_post_limit = 20
    records: list[dict] = []
    outcome = {
        "attempted_posts": 0,
        "comments_collected": 0,
        "empty_results": 0,
        "failures": 0,
        "per_post_limit": per_post_limit,
    }
    seen: set[tuple[str, str]] = set()
    failed_parents: set[str] = set()
    eligible_parents: dict[str, str] = {}
    ambiguous_parents: set[str] = set()
    eligible_posts = [] if blocked_reason in _TASK_PROTECTION_REASONS else posts
    first_wins_posts, _ = dedup_posts(eligible_posts)
    for post in first_wins_posts:
        platform = str(adapter.platform)
        if not _comment_parent_is_analysis_eligible(platform, post):
            continue
        parent = _valid_comment_parent(platform, post)
        if parent is None:
            outcome["failures"] += 1
            _append_error_entry(
                error_log, "collect_comments", "COMMENTS_UNAVAILABLE", occurred_at=occurred_at
            )
            continue
        post_id, post_url = parent
        existing_url = eligible_parents.get(post_id)
        if existing_url is not None and existing_url != post_url:
            ambiguous_parents.add(post_id)
            continue
        eligible_parents.setdefault(post_id, post_url)

    for post_id in ambiguous_parents:
        eligible_parents.pop(post_id, None)
        outcome["failures"] += 1
        _append_error_entry(
            error_log, "collect_comments", "COMMENTS_UNAVAILABLE", occurred_at=occurred_at
        )

    for post_id, post_url in eligible_parents.items():
        outcome["attempted_posts"] += 1
        try:
            returned = adapter.collect_comments(post_url, limit=per_post_limit)
            if not isinstance(returned, list):
                raise ValueError("invalid comments result")
        except Exception as error:
            reason = _stop_reason_from_exc(error)
            outcome["failures"] += 1
            failed_parents.add(post_id)
            if reason in _TASK_PROTECTION_REASONS:
                outcome["stop_reason"] = reason
                _append_error_entry(
                    error_log,
                    "collect_comments",
                    reason,
                    url=post_url or None,
                    occurred_at=occurred_at,
                )
                break
            _append_error_entry(
                error_log,
                "collect_comments",
                "COMMENTS_UNAVAILABLE",
                url=post_url or None,
                occurred_at=occurred_at,
            )
            continue
        if not returned:
            outcome["empty_results"] += 1
            continue
        malformed = False
        for comment in returned[:per_post_limit]:
            record = _normalize_comment_record(comment, post_id, post_url, occurred_at)
            if record is None:
                malformed = True
                continue
            key = (post_id, record["comment_id"])
            if key not in seen:
                seen.add(key)
                records.append(record)
        if malformed:
            outcome["failures"] += 1
            failed_parents.add(post_id)
            _append_error_entry(
                error_log,
                "collect_comments",
                "COMMENTS_UNAVAILABLE",
                url=post_url,
                message="公开评论响应包含无效记录",
                occurred_at=occurred_at,
            )
    if reservation is not None:
        reservation.verify_identity()
    if _write_comments_atomic(path, records, reservation=reservation):
        outcome["comments_collected"] = len(records)
    else:
        affected = {record["parent_post_id"] for record in records}
        outcome["failures"] += len(affected - failed_parents)
        outcome["comments_collected"] = 0
        _append_error_entry(
            error_log, "persist_comments", "COMMENTS_UNAVAILABLE", occurred_at=occurred_at
        )
    return outcome
