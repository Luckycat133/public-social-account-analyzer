"""Incremental resume, sealed checkpoints, detail enrichment, and comment persistence."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from datetime import datetime
from typing import Any

from _collect_cli import (
    ArtifactWriteError,
    WorkspaceContractError,
    _MAX_RESUME_ARTIFACT_BYTES,
    _TASK_PROTECTION_REASONS,
    _WorkspaceReservation,
    _parse_date,
    _publication_datetime,
    _track_reservation,
)
from _collect_finalize import (
    _append_error_entry,
    _safe_stop_reason,
    _safe_timestamp,
    _sanitize_collection_coverage,
    _sanitize_report_error,
    _stop_reason_from_exc,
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
from collectors.url_policy import (
    canonical_item_url,
    canonical_profile_url,
    sanitize_routing_url,
)
from csv_contract import deserialize_csv_row
from immutable_workspace import (
    COLLECTION_ARTIFACTS as _PUBLIC_ARTIFACTS,
    ImmutableWorkspace,
    VerifiedWorkspaceReader,
    WorkspaceVerificationError,
    WorkspaceWriteError,
)
from task_contract import (
    safe_diagnostic_code as _safe_diagnostic_code,
    strict_json_loads as _strict_resume_json,
)

_CHECKPOINT_ARTIFACTS = frozenset({
    "checkpoint.json",
    "source/posts.jsonl",
})
_CHECKPOINT_FORMAT = "public-social-account-analyzer/collection-checkpoint-v1"
_CHECKPOINT_STAGE = "POST_LIST_COLLECTED"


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


def _post_key(p: dict) -> str:
    """增量去重主键:post_id > bvid > post_url。"""
    return str(p.get("post_id") or p.get("bvid") or p.get("post_url") or "")


def _resume_json_object(payload: bytes | None, label: str) -> dict:
    if payload is None:
        raise WorkspaceVerificationError(f"resume {label} is missing")
    try:
        value = _strict_resume_json(payload.decode("utf-8"))
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        MemoryError,
        RecursionError,
        ValueError,
    ) as exc:
        raise WorkspaceVerificationError(f"resume {label} is invalid") from exc
    if not isinstance(value, dict):
        raise WorkspaceVerificationError(f"resume {label} is invalid")
    return value


def _validate_resume_identity(
    task_payload: bytes | None,
    profile_payload: bytes | None,
    *,
    expected_platform: str,
    expected_profile_url: str,
) -> None:
    task = _resume_json_object(task_payload, "task.json")
    profile = _resume_json_object(profile_payload, "source/profile.json")
    for value in (task, profile):
        if value.get("platform") != expected_platform:
            raise WorkspaceVerificationError("resume platform identity mismatch")
        profile_url = value.get("profile_url")
        if (
            profile_url != expected_profile_url
            or canonical_profile_url(expected_platform, profile_url)
            != expected_profile_url
        ):
            raise WorkspaceVerificationError("resume profile identity mismatch")


def _parse_resume_posts(
    posts_payload: bytes | None,
    csv_payload: bytes | None,
) -> list[dict]:
    if posts_payload is not None:
        try:
            text = posts_payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceVerificationError(
                "resume posts JSONL encoding is invalid"
            ) from exc
        if not text:
            return []
        posts: list[dict] = []
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
        for line_number, line in enumerate(lines, start=1):
            if line.endswith("\r"):
                line = line[:-1]
            if not line.strip():
                raise WorkspaceVerificationError(
                    f"resume posts JSONL line {line_number} is invalid"
                )
            try:
                value = _strict_resume_json(line)
            except (
                json.JSONDecodeError,
                MemoryError,
                RecursionError,
                ValueError,
            ) as exc:
                raise WorkspaceVerificationError(
                    f"resume posts JSONL line {line_number} is invalid"
                ) from exc
            if not isinstance(value, dict):
                raise WorkspaceVerificationError(
                    f"resume posts JSONL line {line_number} is not an object"
                )
            posts.append(value)
        return posts

    if csv_payload is None:
        raise WorkspaceVerificationError("resume posts artifact is missing")
    try:
        text = csv_payload.decode("utf-8")
        if "\x00" in text:
            raise ValueError("NUL is not valid CSV text")
        with io.StringIO(text, newline="") as handle:
            reader = csv.DictReader(handle, strict=True)
            fieldnames = reader.fieldnames
            if (
                not fieldnames
                or any(not isinstance(field, str) or not field for field in fieldnames)
                or len(set(fieldnames)) != len(fieldnames)
            ):
                raise ValueError("resume CSV header is invalid")
            rows = []
            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("resume CSV row shape is invalid")
                rows.append(deserialize_csv_row(row))
            return rows
    except (UnicodeDecodeError, csv.Error, TypeError, ValueError) as exc:
        raise WorkspaceVerificationError("resume CSV artifact is invalid") from exc


def _load_committed_resume(
    ws: str,
    *,
    expected_platform: str,
    expected_profile_url: str,
) -> tuple[list[dict], str, str]:
    with VerifiedWorkspaceReader.open(ws, allowed_artifacts=_PUBLIC_ARTIFACTS) as reader:
        manifested = {item["path"] for item in reader.manifest.get("artifacts", [])}
        task = reader.read("task.json")
        profile = reader.read("source/profile.json")
        _validate_resume_identity(
            task.payload,
            profile.payload,
            expected_platform=expected_platform,
            expected_profile_url=expected_profile_url,
        )
        posts_payload = None
        csv_payload = None
        if "source/posts.jsonl" in manifested:
            posts_payload = reader.read(
                "source/posts.jsonl", max_bytes=_MAX_RESUME_ARTIFACT_BYTES
            ).payload
        elif "normalized-posts.csv" in manifested:
            csv_payload = reader.read(
                "normalized-posts.csv", max_bytes=_MAX_RESUME_ARTIFACT_BYTES
            ).payload
        reader.verify_unchanged()
        return (
            _parse_resume_posts(posts_payload, csv_payload),
            reader.source_format,
            reader.source_digest,
        )


def _load_existing_posts(
    ws: str,
    *,
    expected_platform: str,
    expected_profile_url: str,
) -> tuple[list[dict], str, str]:
    """Read posts from one identity-bound committed resume workspace."""
    return _load_committed_resume(
        os.path.abspath(ws),
        expected_platform=expected_platform,
        expected_profile_url=expected_profile_url,
    )


def _canonical_resume_identity(url: str) -> tuple[str, str]:
    routing_url = sanitize_routing_url(url)
    if routing_url is None:
        raise WorkspaceVerificationError("resume URL is invalid")
    matches = [
        (platform, canonical)
        for platform in ("bilibili", "douyin", "weibo", "xiaohongshu")
        if (canonical := canonical_profile_url(platform, routing_url)) is not None
    ]
    if len(matches) != 1:
        raise WorkspaceVerificationError(
            "resume requires one canonical account profile URL"
        )
    return matches[0]


_RESUME_ISO_WITH_CLOCK = re.compile(r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}")


def _latest_resume_published_at(posts: list[dict], platform: str) -> str | None:
    """Return the latest trustworthy automatic resume bound in Beijing time."""
    best: datetime | None = None
    for post in posts:
        if post.get("platform") not in (None, "", platform):
            continue
        raw = post.get("published_at")
        if not isinstance(raw, str) or not _RESUME_ISO_WITH_CLOCK.match(raw.strip()):
            continue

        metrics = post.get("platform_metrics")
        declared = []
        csv_precision = post.get("published_at_precision")
        if csv_precision is not None:  # A blank legacy CSV cell decodes to None.
            declared.append(csv_precision)
        if isinstance(metrics, dict) and "published_at_precision" in metrics:
            # Unlike a blank CSV cell, an explicit null here is a source declaration.
            declared.append(metrics["published_at_precision"])
        if declared:
            if any(precision != "datetime" for precision in declared):
                continue
        elif platform not in {"bilibili", "douyin"}:
            # Older Weibo/Xiaohongshu display dates can look like exact ISO times.
            continue

        try:
            moment = _publication_datetime(_parse_date(raw))
        except OverflowError:
            continue
        if moment is not None and (best is None or moment > best):
            best = moment
    return best.isoformat() if best is not None else None


def _merge_incremental(existing: list[dict], new: list[dict]) -> tuple[list[dict], int]:
    """合并既有与新抓取的帖子,按 post_id/bvid 去重(新抓取覆盖旧)。"""
    merged_map: dict[str, dict] = {}
    for p in existing:
        k = _post_key(p)
        if k:
            merged_map[k] = p
    kept_no_key: list[dict] = []
    new_count = 0
    for p in new:
        k = _post_key(p)
        if not k:
            kept_no_key.append(p)
            continue
        if k not in merged_map:
            new_count += 1
        merged_map[k] = p
    return list(merged_map.values()) + kept_no_key, new_count



def _canonical_checkpoint_json(value: object) -> bytes:
    """Serialize checkpoint-bound values with one stable JSON encoding."""
    try:
        text = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise WorkspaceWriteError("checkpoint payload is invalid") from exc
    return text.encode("utf-8")


def _checkpoint_parameters(
    *,
    requested_limit: int,
    date_from: str | None,
    date_to: str | None,
    include_comments: bool,
    enrich_details: bool,
    collect_all: bool,
    max_items: int | None,
    max_seconds: float | None,
    max_scrolls: int | None,
    analysis_goal: str | None,
    browser_fallback: bool | None,
) -> dict:
    """Return the exact user-visible parameters bound to one checkpoint."""
    return {
        "requested_limit": requested_limit,
        "date_from": date_from,
        "date_to": date_to,
        "include_comments": include_comments,
        "enrich_details": enrich_details,
        "collect_all": collect_all,
        "max_items": max_items,
        "max_seconds": max_seconds,
        "max_scrolls": max_scrolls,
        "analysis_goal": analysis_goal,
        "browser_fallback": browser_fallback,
    }


def _strict_checkpoint_object(payload: bytes) -> dict:
    """Decode checkpoint metadata without duplicate keys or non-JSON numbers."""
    try:
        value = _strict_resume_json(payload.decode("utf-8"))
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        MemoryError,
        RecursionError,
        ValueError,
    ) as exc:
        raise WorkspaceVerificationError("checkpoint metadata is invalid") from exc
    if not isinstance(value, dict):
        raise WorkspaceVerificationError("checkpoint metadata is invalid")
    return value


def _write_collection_checkpoint(
    path: str,
    *,
    platform: str,
    profile_url: str,
    parameters: dict,
    posts: list[dict],
    collected_at: str,
    stop_reason: str | None,
    diagnostic_code: str | None,
    collection_coverage: dict,
    error_log: list[dict],
) -> str:
    """Create and seal one post-list checkpoint; never update an old one."""
    posts_payload = b"".join(_canonical_checkpoint_json(post) + b"\n" for post in posts)
    parameter_payload = _canonical_checkpoint_json(parameters)
    metadata = {
        "format": _CHECKPOINT_FORMAT,
        "stage": _CHECKPOINT_STAGE,
        "platform": platform,
        "profile_url": profile_url,
        "parameters": parameters,
        "parameters_sha256": hashlib.sha256(parameter_payload).hexdigest(),
        "posts": {
            "path": "source/posts.jsonl",
            "digest_algorithm": "sha256",
            "digest": hashlib.sha256(posts_payload).hexdigest(),
            "count": len(posts),
        },
        "collected_at": _safe_timestamp(collected_at),
        "stop_reason": _safe_stop_reason(stop_reason) if stop_reason is not None else None,
        "diagnostic_code": _safe_diagnostic_code(diagnostic_code),
        "collection_coverage": _sanitize_collection_coverage(collection_coverage),
        "errors": [_sanitize_report_error(error) for error in error_log],
    }
    reservation = _track_reservation(
        ImmutableWorkspace.reserve(
            os.path.abspath(path), allowed_artifacts=_CHECKPOINT_ARTIFACTS
        )
    )
    try:
        with reservation.open_binary("source/posts.jsonl") as handle:
            handle.write(posts_payload)
        with reservation.open_binary("checkpoint.json") as handle:
            handle.write(_canonical_checkpoint_json(metadata) + b"\n")
        return reservation.commit()
    finally:
        reservation.close()


def _load_collection_checkpoint(
    path: str,
    *,
    expected_platform: str,
    expected_profile_url: str,
    expected_parameters: dict,
) -> dict:
    """Verify and read one explicitly sealed post-list checkpoint."""
    with VerifiedWorkspaceReader.open(
        os.path.abspath(path), allowed_artifacts=_CHECKPOINT_ARTIFACTS
    ) as reader:
        metadata_payload = reader.read("checkpoint.json").payload
        posts_payload = reader.read(
            "source/posts.jsonl", max_bytes=_MAX_RESUME_ARTIFACT_BYTES
        ).payload
        reader.verify_unchanged()
        source_digest = reader.source_digest

    metadata = _strict_checkpoint_object(metadata_payload)
    required_keys = {
        "format",
        "stage",
        "platform",
        "profile_url",
        "parameters",
        "parameters_sha256",
        "posts",
        "collected_at",
        "stop_reason",
        "diagnostic_code",
        "collection_coverage",
        "errors",
    }
    if set(metadata) != required_keys:
        raise WorkspaceVerificationError("checkpoint metadata is invalid")
    if (
        metadata.get("format") != _CHECKPOINT_FORMAT
        or metadata.get("stage") != _CHECKPOINT_STAGE
        or metadata.get("platform") != expected_platform
        or metadata.get("profile_url") != expected_profile_url
        or canonical_profile_url(expected_platform, metadata.get("profile_url"))
        != expected_profile_url
    ):
        raise WorkspaceVerificationError("checkpoint identity mismatch")

    parameters = metadata.get("parameters")
    if not isinstance(parameters, dict):
        raise WorkspaceVerificationError("checkpoint parameters are invalid")
    parameter_payload = _canonical_checkpoint_json(parameters)
    parameter_digest = metadata.get("parameters_sha256")
    if (
        not isinstance(parameter_digest, str)
        or parameter_digest != hashlib.sha256(parameter_payload).hexdigest()
        or parameter_payload != _canonical_checkpoint_json(expected_parameters)
    ):
        raise WorkspaceVerificationError("checkpoint parameters mismatch")

    posts_metadata = metadata.get("posts")
    if (
        not isinstance(posts_metadata, dict)
        or set(posts_metadata) != {"path", "digest_algorithm", "digest", "count"}
        or posts_metadata.get("path") != "source/posts.jsonl"
        or posts_metadata.get("digest_algorithm") != "sha256"
        or not isinstance(posts_metadata.get("digest"), str)
        or posts_metadata.get("digest") != hashlib.sha256(posts_payload).hexdigest()
        or type(posts_metadata.get("count")) is not int
        or posts_metadata["count"] < 0
    ):
        raise WorkspaceVerificationError("checkpoint posts binding is invalid")
    posts = _parse_resume_posts(posts_payload, None)
    if len(posts) != posts_metadata["count"]:
        raise WorkspaceVerificationError("checkpoint posts count changed")
    deduplicated, duplicate_count = dedup_posts(posts)
    if duplicate_count or len(deduplicated) != len(posts):
        raise WorkspaceVerificationError("checkpoint posts are not unique")
    if any(
        post.get("platform") != expected_platform or not _post_key(post)
        for post in posts
    ):
        raise WorkspaceVerificationError("checkpoint post identity is invalid")

    stop_reason = metadata.get("stop_reason")
    if stop_reason is not None:
        stop_reason = _safe_stop_reason(stop_reason)
    diagnostic_code = _safe_diagnostic_code(metadata.get("diagnostic_code"))
    errors = metadata.get("errors")
    if not isinstance(errors, list) or any(not isinstance(e, dict) for e in errors):
        raise WorkspaceVerificationError("checkpoint errors are invalid")
    return {
        "posts": posts,
        "source_format": _CHECKPOINT_FORMAT,
        "source_digest": source_digest,
        "stop_reason": stop_reason,
        "diagnostic_code": diagnostic_code,
        "collection_coverage": _sanitize_collection_coverage(
            metadata.get("collection_coverage")
        ),
        "error_log": [_sanitize_report_error(error) for error in errors],
    }

