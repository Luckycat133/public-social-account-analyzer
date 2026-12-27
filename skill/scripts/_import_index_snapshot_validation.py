"""Validation helpers and schema checks for import_index_snapshot."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from collectors._douyin_browser_transport import sanitize_profile_raw
from collectors.url_policy import canonical_profile_url
from task_contract import STOP_REASONS as _CONTRACT_STOP_REASONS

BEIJING = timezone(timedelta(hours=8))
SOURCE_KINDS = {"douyin_jingxuan", "douyin_search_index"}
STOP_REASONS = {
    "LOGIN_REQUIRED",
    "VERIFICATION_REQUIRED",
    "ACCESS_RESTRICTED",
    "PARSER_FAILED",
}
METRIC_FIELDS = ("views", "likes", "comments", "favorites", "shares", "coins", "danmaku")
ACCOUNT_METRIC_FIELDS = ("douyin_id", "total_likes", "latest_post_at")
DIAGNOSTIC_CODE = "SANDBOX_INDEX_FALLBACK"
_INDETERMINATE_EXIT_CODE = 4
_INDEX_ARTIFACTS = frozenset({
    "source/index-evidence.json",
    "source/profile.json",
    "source/posts.jsonl",
    "task.json",
    "collection-report.md",
})
_PUBLIC_COLLECTION_ARTIFACTS = frozenset({
    "source/profile.json",
    "source/posts.jsonl",
    "source/comments.jsonl",
    "normalized-posts.csv",
    "task.json",
    "collection-report.md",
})
_PROFILE_FIELDS = (
    "account_id",
    "account_name",
    "bio",
    "verified",
    "followers",
    "post_count",
    "level",
)
_PROFILE_METRIC_FIELDS = (
    "douyin_id",
    "latest_post_at",
    "sec_uid",
    "total_likes",
    "uid",
    "unique_id",
)


class EvidenceError(ValueError):
    """Evidence is malformed, ambiguous, or unsafe to import."""


class EmptyEvidenceError(EvidenceError):
    """Evidence is valid in shape but contains no importable records."""


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise EvidenceError(f"{label} 必须是 object")
    return value


def _text(value: Any, label: str, *, nullable: bool = False, maximum: int = 2000) -> str | None:
    if value is None and nullable:
        return None
    if not isinstance(value, str):
        raise EvidenceError(f"{label} 必须是字符串")
    cleaned = " ".join(unicodedata.normalize("NFKC", value).split())
    if not cleaned:
        raise EvidenceError(f"{label} 不能为空")
    if len(cleaned) > maximum:
        raise EvidenceError(f"{label} 过长")
    return cleaned


def _nonnegative_int(value: Any, label: str, *, nullable: bool = True) -> int | None:
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        suffix = "或 null" if nullable else ""
        raise EvidenceError(f"{label} 必须是非负整数{suffix}")
    return value


def _is_douyin_host(hostname: str | None) -> bool:
    host = (hostname or "").lower().rstrip(".")
    return host == "douyin.com" or host.endswith(".douyin.com")


def _canonical_url(value: Any, label: str) -> str:
    text = _text(value, label, maximum=2048)
    if text is None:
        raise EvidenceError(f"{label} 不可为空")
    try:
        parsed = urlsplit(text)
        port = parsed.port
    except ValueError as exc:
        raise EvidenceError(f"{label} 不是合法 URL") from exc
    if parsed.scheme.lower() != "https":
        raise EvidenceError(f"{label} 必须使用 https")
    if parsed.username is not None or parsed.password is not None or port is not None:
        raise EvidenceError(f"{label} 不允许 userinfo 或端口")
    if not _is_douyin_host(parsed.hostname):
        raise EvidenceError(f"{label} 必须属于 douyin.com 官方域名")
    if parsed.query or parsed.fragment:
        raise EvidenceError(f"{label} 不允许查询参数或片段")
    if not parsed.path.startswith("/"):
        raise EvidenceError(f"{label} 缺少路径")
    host = (parsed.hostname or "").lower().rstrip(".")
    path = re.sub(r"/{2,}", "/", parsed.path)
    if path != "/":
        path = path.rstrip("/")
    return urlunsplit(("https", host, path, "", ""))


def _profile_identity(profile_url: str) -> str:
    parsed = urlsplit(profile_url)
    if parsed.hostname not in {"douyin.com", "www.douyin.com"}:
        raise EvidenceError("profile_url 必须使用 douyin.com 或 www.douyin.com 主站主页")
    match = re.fullmatch(r"/user/([A-Za-z0-9_-]{1,512})", parsed.path)
    if not match:
        raise EvidenceError("profile_url 必须是包含安全账号 ID 的 /user/<account_id> 主站主页")
    return match.group(1)


def _post_identity(post_url: str, label: str) -> str:
    path = urlsplit(post_url).path
    match = re.fullmatch(r"/(?:m/)?(?:video|note)/(\d+)", path)
    if not match:
        raise EvidenceError(f"{label} 必须是官方 video/note 作品 URL")
    return match.group(1)


def _timestamp(
    value: Any,
    label: str,
    *,
    nullable: bool = False,
    allow_date: bool = True,
) -> tuple[str | None, str]:
    if value is None and nullable:
        return None, "unknown"
    text = _text(value, label, maximum=64)
    if text is None:
        raise EvidenceError(f"{label} 不可为空")
    if allow_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            parsed_date = datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError as exc:
            raise EvidenceError(f"{label} 不是合法日期") from exc
        dt = datetime.combine(parsed_date, datetime.min.time(), tzinfo=BEIJING)
        return dt.isoformat(), "date"
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise EvidenceError(f"{label} 不是合法 ISO 8601 时间") from exc
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise EvidenceError(f"{label} 必须包含时区")
    return dt.isoformat(), "datetime"


def _date_bound(value: Any, label: str, *, end_of_day: bool = False) -> str | None:
    if value is None:
        return None
    text = _text(value, label, maximum=64)
    if text is None:
        raise EvidenceError(f"{label} 不可为空")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            day = datetime.strptime(text, "%Y-%m-%d")
        except ValueError as exc:
            raise EvidenceError(f"{label} 不是合法日期") from exc
        if not 2000 <= day.year <= 2100:
            raise EvidenceError(f"{label} 年份必须在 2000 到 2100 之间")
        if end_of_day:
            day = day.replace(hour=23, minute=59, second=59)
        return day.replace(tzinfo=BEIJING).isoformat()
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise EvidenceError(f"{label} 不是合法 ISO 8601 时间") from exc
    if not 2000 <= parsed.year <= 2100:
        raise EvidenceError(f"{label} 年份必须在 2000 到 2100 之间")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=BEIJING)
    return parsed.isoformat()


def _date_window(date_from: Any, date_to: Any) -> tuple[str | None, str | None]:
    lower = _date_bound(date_from, "date_from")
    upper = _date_bound(date_to, "date_to", end_of_day=True)
    if lower is not None and upper is not None:
        if datetime.fromisoformat(lower) > datetime.fromisoformat(upper):
            raise EvidenceError("date_from 不得晚于 date_to")
    return lower, upper


def _profile_freshness_baseline(evidence: dict[str, Any]) -> datetime:
    """Return the latest instant the index evidence could represent.

    `observed_at` is always a lower bound for proving that a later direct
    profile is current. A date-only crawl timestamp has day precision, so its
    conservative upper bound is the end of that calendar day.
    """
    observed = evidence.get("observed_at")
    if not isinstance(observed, str) or not observed:
        raise EvidenceError("observed_at is required for profile freshness baseline")
    baseline = datetime.fromisoformat(observed)
    snapshot = evidence.get("snapshot_crawled_at")
    if snapshot is not None:
        snapshot_time = datetime.fromisoformat(snapshot)
        if evidence.get("snapshot_crawled_at_precision") == "date":
            snapshot_time = snapshot_time.replace(
                hour=23, minute=59, second=59, microsecond=999999
            )
        baseline = max(baseline, snapshot_time)
    return baseline


def _ensure_not_after(value: str | None, observed_at: str, label: str) -> None:
    """Reject evidence timestamps that occur after the observation time."""
    if value is None:
        return
    if datetime.fromisoformat(value) > datetime.fromisoformat(observed_at):
        raise EvidenceError(f"{label} 不得晚于 observed_at")


def _optional_bool_or_text(value: Any, label: str) -> bool | str | None:
    if value is None or isinstance(value, bool):
        return value
    return _text(value, label, maximum=500)


def _local_record_key(profile_url: str, title: str, rank: int) -> str:
    material = f"{profile_url}\0{title}\0{rank}".encode("utf-8")
    return "idx-" + hashlib.sha256(material).hexdigest()[:20]


def _validate_account(raw: Any, *, profile_id: str, observed_at: str, profile_url: str,
                      source_kind: str, source_url: str,
                      snapshot_crawled_at: str | None) -> tuple[dict[str, Any], str]:
    account = _object(raw, "account")
    account_id = _text(account.get("account_id"), "account.account_id", maximum=512)
    if account_id != profile_id:
        raise EvidenceError("account_id 必须与 profile_url 的账号 ID 完全一致")
    account_name = _text(account.get("account_name"), "account.account_name", maximum=200)
    if account_name is None:
        raise EvidenceError("account.account_name 不可为空")
    bio = _text(account.get("bio"), "account.bio", nullable=True, maximum=2000)
    verified = _optional_bool_or_text(account.get("verified"), "account.verified")
    followers = _nonnegative_int(account.get("followers"), "account.followers")
    post_count = _nonnegative_int(account.get("post_count"), "account.post_count")

    raw_metrics = account.get("platform_metrics") or {}
    raw_metrics = _object(raw_metrics, "account.platform_metrics")
    safe_metrics: dict[str, Any] = {}
    for key in ACCOUNT_METRIC_FIELDS:
        value = raw_metrics.get(key)
        if value is None:
            continue
        if key == "douyin_id":
            safe_metrics[key] = _text(value, f"account.platform_metrics.{key}", maximum=200)
        elif key == "total_likes":
            safe_metrics[key] = _nonnegative_int(value, f"account.platform_metrics.{key}", nullable=False)
        else:
            timestamp = _timestamp(
                value, f"account.platform_metrics.{key}", allow_date=True
            )[0]
            _ensure_not_after(timestamp, observed_at, f"account.platform_metrics.{key}")
            safe_metrics[key] = timestamp
    safe_metrics.update({
        "collection_source": source_kind,
        "source_url": source_url,
        "snapshot_crawled_at": snapshot_crawled_at,
    })
    fields = {
        "bio": bio,
        "verified": verified,
        "followers": followers,
        "post_count": post_count,
    }
    profile = {
        "platform": "douyin",
        "account_id": account_id,
        "account_name": account_name,
        "profile_url": profile_url,
        "bio": bio,
        "verified": verified,
        "followers": followers,
        "post_count": post_count,
        "level": None,
        "platform_metrics": safe_metrics,
        "collected_at": observed_at,
        "field_visibility": {
            "account_id": "visible",
            "account_name": "visible",
            "profile_url": "visible",
            **{key: ("visible" if value is not None else "hidden") for key, value in fields.items()},
            "level": "hidden",
        },
    }
    return profile, account_name


def validate_evidence(
    payload: Any,
    *,
    limit: int = 30,
    date_from: Any = None,
    date_to: Any = None,
) -> dict[str, Any]:
    """Validate an evidence object and return whitelisted workspace payloads."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
        raise EvidenceError("limit 必须是 1 到 100 的整数")
    date_from, date_to = _date_window(date_from, date_to)
    data = _object(payload, "evidence")
    if data.get("schema_version") != 1:
        raise EvidenceError("schema_version 必须为 1")
    if data.get("platform") != "douyin":
        raise EvidenceError("platform 必须为 douyin")

    profile_url = _canonical_url(data.get("profile_url"), "profile_url")
    profile_id = _profile_identity(profile_url)
    source_kind = data.get("source_kind")
    if source_kind not in SOURCE_KINDS:
        raise EvidenceError("source_kind 不受支持")
    source_url = _canonical_url(data.get("source_url"), "source_url")
    if source_kind == "douyin_search_index" and source_url != profile_url:
        raise EvidenceError("source_url 对搜索索引必须等于精确 profile_url")
    if source_kind == "douyin_jingxuan":
        _post_identity(source_url, "source_url")

    observed_at, _ = _timestamp(data.get("observed_at"), "observed_at", allow_date=False)
    if observed_at is None:
        raise EvidenceError("observed_at 不可为空")
    snapshot_crawled_at, snapshot_precision = _timestamp(
        data.get("snapshot_crawled_at"), "snapshot_crawled_at", nullable=True
    )
    _ensure_not_after(snapshot_crawled_at, observed_at, "snapshot_crawled_at")
    snapshot_age_label = _text(
        data.get("snapshot_age_label"), "snapshot_age_label", nullable=True, maximum=200
    )
    stop_reason = data.get("upstream_stop_reason")
    if stop_reason not in STOP_REASONS:
        raise EvidenceError("upstream_stop_reason 必须是受支持的既有 stop_reason")

    profile, account_name = _validate_account(
        data.get("account"),
        profile_id=profile_id,
        observed_at=observed_at,
        profile_url=profile_url,
        source_kind=source_kind,
        source_url=source_url,
        snapshot_crawled_at=snapshot_crawled_at,
    )

    raw_posts = data.get("posts")
    if not isinstance(raw_posts, list):
        raise EvidenceError("posts 必须是数组")
    if len(raw_posts) == 0:
        raise EmptyEvidenceError("证据中没有可导入作品")
    if len(raw_posts) > 100:
        raise EvidenceError("posts 最多包含 100 条证据")

    posts: list[dict[str, Any]] = []
    safe_posts: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()
    for source_rank, raw_item in enumerate(raw_posts, 1):
        item = _object(raw_item, f"posts[{source_rank - 1}]")
        author_name = _text(
            item.get("author_name"), f"posts[{source_rank - 1}].author_name", maximum=200
        )
        # _ACCOUNT_NAME_MATCH: strict equality after the shared NFKC/whitespace
        # normalization in _text; fuzzy or substring matching is not permitted.
        if author_name != account_name:
            raise EvidenceError(
                f"posts[{source_rank - 1}].author_name 与目标账号不一致"
            )
        title = _text(item.get("title"), f"posts[{source_rank - 1}].title", maximum=2000)
        if title is None:
            raise EvidenceError(f"posts[{source_rank - 1}].title 不可为空")
        published_at, published_precision = _timestamp(
            item.get("published_at"),
            f"posts[{source_rank - 1}].published_at",
            nullable=True,
        )
        _ensure_not_after(
            published_at, observed_at, f"posts[{source_rank - 1}].published_at"
        )
        duration = _nonnegative_int(
            item.get("duration_seconds"), f"posts[{source_rank - 1}].duration_seconds"
        )
        metrics = {
            field: _nonnegative_int(
                item.get(field), f"posts[{source_rank - 1}].{field}"
            )
            for field in METRIC_FIELDS
        }
        for unsupported_metric in ("coins", "danmaku"):
            if metrics[unsupported_metric] is not None:
                raise EvidenceError(
                    f"posts[{source_rank - 1}].{unsupported_metric} 对抖音必须为 null"
                )

        if source_kind == "douyin_search_index":
            if published_at is not None:
                raise EvidenceError(
                    f"posts[{source_rank - 1}].published_at 对搜索索引必须为 null"
                )
            if duration is not None:
                raise EvidenceError(
                    f"posts[{source_rank - 1}].duration_seconds 对搜索索引必须为 null"
                )
            for unsupported_metric in ("views", "comments", "favorites", "shares"):
                if metrics[unsupported_metric] is not None:
                    raise EvidenceError(
                        f"posts[{source_rank - 1}].{unsupported_metric} 对搜索索引必须为 null"
                    )

        raw_post_id = item.get("post_id")
        raw_post_url = item.get("post_url")
        if source_kind == "douyin_jingxuan":
            post_id = _text(raw_post_id, f"posts[{source_rank - 1}].post_id", maximum=64)
            if post_id is None:
                raise EvidenceError(f"posts[{source_rank - 1}].post_id 不可为空")
            if not post_id.isdigit():
                raise EvidenceError(f"posts[{source_rank - 1}].post_id 必须是数字作品 ID")
            post_url = _canonical_url(raw_post_url, f"posts[{source_rank - 1}].post_url")
            if _post_identity(post_url, f"posts[{source_rank - 1}].post_url") != post_id:
                raise EvidenceError(f"posts[{source_rank - 1}].post_id 与 post_url 不一致")
            dedupe_key = (post_id,)
            item_url_known = True
            platform_post_id_known = True
            local_record_key = False
            content_type = "video" if "/video/" in urlsplit(post_url).path else "image_text"
            record_source_url = post_url
        else:
            if raw_post_id is not None:
                raise EvidenceError(f"posts[{source_rank - 1}].post_id 对搜索索引必须为 null")
            if raw_post_url is not None:
                raise EvidenceError(f"posts[{source_rank - 1}].post_url 对搜索索引必须为 null")
            dedupe_key = (title, published_at, metrics["likes"])
            post_id = _local_record_key(profile_url, title, source_rank)
            # search-card 没有真实作品 URL:post_url 必须保持 null,
            # 否则下游渲染与统计会把账号主页锚点误当成作品链接。
            # 来源归属由 record_source_url(profile_url) 保留。
            post_url = None
            item_url_known = False
            platform_post_id_known = False
            local_record_key = True
            content_type = "other"
            record_source_url = profile_url

        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        platform_metrics = {
            "collection_source": source_kind,
            "platform_post_id_known": platform_post_id_known,
            "local_record_key": local_record_key,
            "item_url_known": item_url_known,
            "source_rank": source_rank,
            "published_at_precision": published_precision,
        }
        post = {
            "platform": "douyin",
            "post_id": post_id,
            "post_url": post_url,
            "published_at": published_at,
            "content_type": content_type,
            "title": title,
            "text": title,
            "duration_seconds": duration,
            "hashtags": [],
            "is_pinned": None,
            "is_repost": None,
            "is_promoted": None,
            "collection_status": "PARTIAL",
            "collection_status_source": "declared",
            "collected_at": observed_at,
            "source_url": record_source_url,
            "platform_metrics": platform_metrics,
            **metrics,
        }
        safe_post = {
            "post_id": raw_post_id if source_kind == "douyin_search_index" else post_id,
            "post_url": raw_post_url if source_kind == "douyin_search_index" else post_url,
            "author_name": author_name,
            "title": title,
            "published_at": published_at,
            "published_at_precision": published_precision,
            "duration_seconds": duration,
            **metrics,
        }
        posts.append(post)
        safe_posts.append(safe_post)

    if not posts:
        raise EmptyEvidenceError("证据中没有可导入作品")

    # Validate the complete evidence batch before applying the date window and
    # caller's output limit. Otherwise malformed excluded records could evade
    # checks, or early out-of-range records could consume the requested limit.
    if date_from is not None or date_to is not None:
        lower = datetime.fromisoformat(date_from) if date_from is not None else None
        upper = datetime.fromisoformat(date_to) if date_to is not None else None
        if len(posts) != len(safe_posts):
            # _validate_post 应保证两者等长；偏离时立刻失败而不是 zip 静默截断。
            raise EvidenceError(
                f"posts/safe_posts 长度不一致: {len(posts)} vs {len(safe_posts)}"
            )
        filtered = []
        for post, safe_post in zip(posts, safe_posts):
            published_at = post.get("published_at")
            if published_at is None:
                continue
            published = datetime.fromisoformat(published_at)
            if lower is not None and published < lower:
                continue
            if upper is not None and published > upper:
                continue
            filtered.append((post, safe_post))
        posts = [post for post, _ in filtered]
        safe_posts = [safe_post for _, safe_post in filtered]
        if not posts:
            raise EmptyEvidenceError("日期范围内没有可导入的已知发布日期作品")
    posts = posts[:limit]
    safe_posts = safe_posts[:limit]

    task = {
        "task_id": None,
        "platform": "douyin",
        "profile_url": profile_url,
        "requested_limit": limit,
        "date_from": date_from,
        "date_to": date_to,
        "analysis_goal": None,
        "include_comments": False,
        "task_status": "PARTIAL",
        "stop_reason": stop_reason,
        "collected_count": len(posts),
        "collected_at": observed_at,
        "incremental": False,
        "existing_count": 0,
        "new_count": len(posts),
        "diagnostic_code": DIAGNOSTIC_CODE,
        "collection_source": source_kind,
        "source_kind": source_kind,
        "source_url": source_url,
        "snapshot_crawled_at": snapshot_crawled_at,
        "snapshot_crawled_at_precision": snapshot_precision,
        "snapshot_age_label": snapshot_age_label,
        "evidence_is_exhaustive": False,
    }
    safe_evidence = {
        "schema_version": 1,
        "platform": "douyin",
        "profile_url": profile_url,
        "account": {
            key: profile.get(key)
            for key in ("account_id", "account_name", "bio", "verified", "followers", "post_count")
        },
        "source_kind": source_kind,
        "source_url": source_url,
        "observed_at": observed_at,
        "snapshot_crawled_at": snapshot_crawled_at,
        "snapshot_crawled_at_precision": snapshot_precision,
        "snapshot_age_label": snapshot_age_label,
        "upstream_stop_reason": stop_reason,
        "evidence_is_exhaustive": False,
        "posts": safe_posts,
    }
    return {"profile": profile, "posts": posts, "task": task, "evidence": safe_evidence}
