"""Re-use committed collection evidence and seal post-list recovery checkpoints."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
from datetime import datetime

from _collect_cli import (
    _MAX_RESUME_ARTIFACT_BYTES,
    _parse_date,
    _publication_datetime,
    _track_reservation,
)
from _collect_finalize import (
    _safe_stop_reason,
    _safe_timestamp,
    _sanitize_collection_coverage,
    _sanitize_report_error,
)
from analysis.normalize import dedup_posts
from collectors.url_policy import canonical_profile_url, sanitize_routing_url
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
