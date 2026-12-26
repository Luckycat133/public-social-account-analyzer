"""Validation, normalization, overlay, and formatting helpers for import_index_snapshot.py."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit, urlunsplit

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
    if parsed.hostname not in {"douyin.com", "[www.douyin.com](https://www.douyin.com)"}:
        raise EvidenceError("profile_url 必须使用 douyin.com 或 [www.douyin.com](https://www.douyin.com) 主站主页")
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
    """Return the latest instant the index evidence could represent."""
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


def _validate_account(
    raw: Any,
    *,
    profile_id: str,
    observed_at: str,
    profile_url: str,
    source_kind: str,
    source_url: str,
    snapshot_crawled_at: str | None,
) -> tuple[dict[str, Any], str]:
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


def _json_object_bytes(payload: bytes | None, label: str) -> dict[str, Any]:
    if payload is None:
        raise EvidenceError(f"{label} 缺失")
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EvidenceError(f"{label} 不是合法 JSON object") from exc
    return _object(value, label)


def _merge_profile_overlay(
    profile: dict[str, Any],
    overlay: dict[str, Any],
    provenance: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (merged_profile, overlay_provenance) without mutating input."""
    merged = copy.deepcopy(profile)
    field_sources: dict[str, str] = {}
    overlay_visibility = overlay.get("field_visibility") or {}
    visibility = dict(merged.get("field_visibility") or {})
    for field in _PROFILE_FIELDS:
        if overlay.get(field) is not None:
            merged[field] = overlay[field]
            field_sources[field] = "direct_public_collection"
            if field in overlay_visibility:
                visibility[field] = overlay_visibility[field]
        else:
            field_sources[field] = "index_evidence"
    merged["field_visibility"] = visibility

    metrics = dict(merged.get("platform_metrics") or {})
    overlay_metrics = overlay.get("platform_metrics") or {}
    for field in _PROFILE_METRIC_FIELDS:
        key = f"platform_metrics.{field}"
        if overlay_metrics.get(field) is not None:
            metrics[field] = overlay_metrics[field]
            field_sources[key] = "direct_public_collection"
        else:
            field_sources[key] = "index_evidence"
    merged["platform_metrics"] = metrics
    merged["collected_at"] = provenance["collected_at"]
    overlay_info = {**provenance, "field_sources": field_sources}
    return merged, overlay_info


def _json_text(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _markdown_text(value: Any) -> str:
    """Render evidence-derived values as inert Markdown text."""
    text = "" if value is None else str(value)
    text = " ".join(text.replace("\r\n", "\n").replace("\r", "\n").splitlines())
    text = text.replace("\\", "\\\\")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    for char in ("|", "!", "[", "]", "`", "*", "_"):
        text = text.replace(char, "\\" + char)
    return text


def _report_text(result: dict[str, Any]) -> str:
    task = result["task"]
    posts = result["posts"]
    source_kind = task["collection_source"]
    unknown_counts = {
        field: sum(1 for post in posts if post.get(field) is None)
        for field in ("published_at", "views", "likes", "comments", "favorites", "shares")
    }
    lines = [
        "# 抖音索引快照采集质量报告",
        "",
        "> 本任务导入的是公开 Web 索引快照，不是抖音实时完整作品列表。",
        "> 结果仅用于受限环境下的部分分析，不能代表账号后台数据或完整历史。",
        "",
        f"- 账号主页: {task['profile_url']}",
        f"- 证据来源: {source_kind}",
        f"- 证据 URL: {task['source_url']}",
        f"- 观察时间: {task['collected_at']}",
        f"- 索引快照时间: {task['snapshot_crawled_at'] or '未知'}",
        f"- 索引年龄标注: {_markdown_text(task['snapshot_age_label'] or '未知')}",
        "- 是否穷尽: 否",
        f"- 导入条数: {len(posts)}",
        f"- task_status: {task['task_status']}",
        f"- stop_reason: {task['stop_reason']}",
        f"- diagnostic_code: {task['diagnostic_code']}",
        "",
        "## 未知字段数量",
        "",
    ]
    lines.extend(f"- {field}: {count}/{len(posts)}" for field, count in unknown_counts.items())
    if source_kind == "douyin_search_index":
        lines.extend([
            "",
            "> 搜索索引没有单条平台作品 ID 或详情 URL；`idx-*` 是已披露的本地记录键，",
            "> `post_url`/`source_url` 仅锚定精确账号主页，不能当作单条作品链接。",
        ])
    return "\n".join(lines).rstrip() + "\n"
