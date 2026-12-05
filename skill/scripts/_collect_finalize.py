"""Cookie loading/persistence, error logging, final status resolution, and workspace commit."""
from __future__ import annotations

import csv
import json
import os
import re
import sys
import urllib.parse
from datetime import datetime
from typing import Any, Callable

from _collect_cli import (
    SR_INTERNAL,
    SR_NO_PUBLIC_CONTENT,
    _BEIJING,
    _ERROR_STAGE_MESSAGES,
    _KNOWN_STOP_REASONS,
    _REPORT_ERROR_CODES,
    _TASK_PROTECTION_REASONS,
    _WORKSPACE_IDENTITY_EXCEPTIONS,
    _WorkspaceReservation,
)
from collectors._constants import sanitize_collection_coverage
from collectors.base import BaseCollector
from csv_contract import DEFAULT_COLLECTION_FIELDS, collect_csv_fieldnames, serialize_csv_row
from immutable_workspace import (
    WorkspaceCommitIndeterminate,
    WorkspaceError,
)
from skill_metadata import skill_contract_sha256, skill_release
from task_contract import (
    safe_diagnostic_code as _safe_diagnostic_code,
    safe_platform_response_code as _safe_platform_response_code,
)


def _event_timestamp() -> str:
    """Timestamp an event when it is observed, not when the task started."""
    return datetime.now(_BEIJING).isoformat()


def _current_event_timestamp() -> str:
    collect_mod = sys.modules.get("collect")
    fn = getattr(collect_mod, "_event_timestamp", None) if collect_mod is not None else None
    return fn() if callable(fn) else _event_timestamp()


def _make_error_entry(
    stage: str,
    error_code: str,
    *,
    url: str | None = None,
    message: str | None = None,
    occurred_at: str | None = None,
    diagnostic_code: str | None = None,
    platform_response_code: int | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "url": url,
        "stage": stage,
        "error_code": error_code,
        "message": _ERROR_STAGE_MESSAGES[stage] if message is None else message,
        "occurred_at": _current_event_timestamp() if occurred_at is None else occurred_at,
        "retryable": False,
    }
    if isinstance(diagnostic_code, str) and diagnostic_code:
        entry["diagnostic_code"] = diagnostic_code
    if platform_response_code is not None:
        entry["platform_response_code"] = platform_response_code
    return entry


def _append_error_entry(
    error_log: list[dict],
    stage: str,
    error_code: str,
    *,
    url: str | None = None,
    message: str | None = None,
    occurred_at: str | None = None,
    diagnostic_code: str | None = None,
    platform_response_code: int | None = None,
) -> None:
    error_log.append(
        _make_error_entry(
            stage,
            error_code,
            url=url,
            message=message,
            occurred_at=occurred_at,
            diagnostic_code=diagnostic_code,
            platform_response_code=platform_response_code,
        )
    )


def _stop_reason_from_exc(e: Exception) -> str:
    """从适配器异常中提取 stop_reason;无法识别时 INTERNAL_ERROR。"""
    reason = getattr(e, "stop_reason", None)
    if isinstance(reason, str) and reason in _KNOWN_STOP_REASONS:
        return reason
    m = re.search(r"\[([A-Z_]+)\]", str(e))
    if m and m.group(1) in _KNOWN_STOP_REASONS:
        return m.group(1)
    return SR_INTERNAL


def _dominant_stop_reason(
    existing: str | None,
    candidate: str | None,
) -> str | None:
    """Keep the first reason unless a later platform protection must dominate."""
    if candidate is None:
        return existing
    if existing is None:
        return candidate
    if (
        candidate in _TASK_PROTECTION_REASONS
        and existing not in _TASK_PROTECTION_REASONS
    ):
        return candidate
    return existing



def _vis_count(profile: dict) -> int:
    vis = profile.get("field_visibility") or {}
    return sum(1 for v in vis.values() if v in ("visible", "partial", "public"))


def _open_output_text(
    reservation: _WorkspaceReservation | None,
    relative_path: str,
    fallback_path: str,
    *,
    newline: str | None = None,
):
    if reservation is not None:
        kwargs = {"newline": newline} if newline is not None else {}
        return reservation.open_text(relative_path, **kwargs)
    return open(fallback_path, "w", newline=newline, encoding="utf-8")


def _write_csv(
    posts: list[dict],
    path: str,
    *,
    reservation: _WorkspaceReservation | None = None,
) -> None:
    keys = collect_csv_fieldnames(posts) if posts else list(DEFAULT_COLLECTION_FIELDS)
    rel = os.path.relpath(path, reservation.path) if reservation is not None else path
    with _open_output_text(reservation, rel, path, newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        for p in posts:
            w.writerow(serialize_csv_row(p, keys))



def _ensure_post_collection_status_contract(posts: list[dict]) -> None:
    """Make directly persisted or resumed rows obey the status contract."""
    for post in posts:
        if not isinstance(post, dict):
            continue
        status, status_source = BaseCollector.resolve_status_contract(
            post.get("collection_status"), post.get("collection_status_source")
        )
        post["collection_status"] = status
        post["collection_status_source"] = status_source


def _sanitize_collection_coverage(value: Any) -> dict[str, Any]:
    """Enforce the persisted coverage allowlist at the workspace boundary."""
    return sanitize_collection_coverage(value, include_bilibili=True)


def _safe_public_url(value: Any) -> str | None:
    """Return a credential/query/fragment-free public URL for output fields."""
    if not isinstance(value, str):
        return None
    try:
        parsed = urllib.parse.urlparse(value)
        hostname = parsed.hostname
        if (
            parsed.scheme != "https"
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
        ):
            return None
    except ValueError:
        return None
    return urllib.parse.urlunsplit(("https", hostname.lower(), parsed.path or "/", "", ""))


def _safe_stop_reason(value: Any) -> str:
    return value if isinstance(value, str) and value in _KNOWN_STOP_REASONS else SR_INTERNAL


def _safe_timestamp(value: Any) -> str | None:
    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return value if parsed.tzinfo is not None else None


def _sanitize_report_error(value: Any) -> dict:
    """Map an internal/adaptor error to the report's fixed public vocabulary."""
    source = value if isinstance(value, dict) else {}
    stage = source.get("stage")
    if not isinstance(stage, str) or stage not in _ERROR_STAGE_MESSAGES:
        stage = "check_access"
    error_code = source.get("error_code")
    if not isinstance(error_code, str) or error_code not in _REPORT_ERROR_CODES:
        error_code = SR_INTERNAL
    clean: dict[str, Any] = {
        "stage": stage,
        "error_code": error_code,
        "url": _safe_public_url(source.get("url")),
        "message": _ERROR_STAGE_MESSAGES[stage],
        "occurred_at": _safe_timestamp(source.get("occurred_at")),
    }
    diagnostic_code = _safe_diagnostic_code(source.get("diagnostic_code"))
    if diagnostic_code is not None:
        clean["diagnostic_code"] = diagnostic_code
    platform_response_code = _safe_platform_response_code(
        source.get("platform_response_code")
    )
    if platform_response_code is not None:
        clean["platform_response_code"] = platform_response_code
    return clean



def _source_digest_ref(
    source_format: str | None, source_digest: str | None
) -> dict[str, str] | None:
    if source_format is None or source_digest is None:
        return None
    return {
        "format": source_format,
        "digest_algorithm": "sha256",
        "digest": source_digest,
    }


def _write_task_json(
    ws: str,
    *,
    platform: str,
    task_id: str,
    analysis_goal: str | None,
    profile_url: str,
    requested_limit: int,
    date_from: str | None,
    date_to: str | None,
    include_comments: bool,
    enrich_details: bool = False,
    task_status: str,
    stop_reason: str | None,
    collected_count: int,
    collected_at: str,
    incremental: bool = False,
    existing_count: int = 0,
    new_count: int = 0,
    resume_source_format: str | None = None,
    resume_source_digest: str | None = None,
    checkpoint_source_format: str | None = None,
    checkpoint_source_digest: str | None = None,
    collection_coverage: dict | None = None,
    comment_collection: dict | None = None,
    diagnostic_code: str | None = None,
    platform_response_code: int | None = None,
    execution_timing: dict,
    reservation: _WorkspaceReservation | None = None,
) -> None:
    """落盘 task.json(任务状态与停止原因,见 SKILL.md「任务状态与停止原因」)。"""
    payload = {
        "task_id": task_id,
        "skill_release": skill_release(),
        "skill_contract_sha256": skill_contract_sha256(),
        "platform": platform,
        "profile_url": _safe_public_url(profile_url),
        "requested_limit": requested_limit,
        "date_from": date_from,
        "date_to": date_to,
        "analysis_goal": analysis_goal,
        "include_comments": include_comments,
        "enrich_details": enrich_details,
        "task_status": task_status,
        "stop_reason": (
            _safe_stop_reason(stop_reason) if stop_reason is not None else None
        ),
        "diagnostic_code": _safe_diagnostic_code(diagnostic_code),
        "platform_response_code": _safe_platform_response_code(platform_response_code),
        "collected_count": collected_count,
        "collected_at": _safe_timestamp(collected_at),
        "incremental": incremental,
        "existing_count": existing_count,
        "new_count": new_count,
        "resume_source": _source_digest_ref(resume_source_format, resume_source_digest),
        "checkpoint_source": _source_digest_ref(
            checkpoint_source_format, checkpoint_source_digest
        ),
        "collection_coverage": _sanitize_collection_coverage(collection_coverage),
        "comment_collection": comment_collection or {},
        "started_at": execution_timing["started_at"],
        "ended_at": execution_timing["ended_at"],
        "duration_ms": execution_timing["duration_ms"],
        "phase_durations_ms": execution_timing["phase_durations_ms"],
    }
    with _open_output_text(reservation, "task.json", os.path.join(ws, "task.json")) as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _write_report(
    adapter,
    url: str,
    profile: dict,
    posts: list[dict],
    ws: str,
    *,
    task_status: str,
    stop_reason: str | None,
    error_log: list[dict],
    incremental: bool = False,
    existing_count: int = 0,
    new_count: int = 0,
    collection_coverage: dict | None = None,
    comment_collection: dict | None = None,
    reservation: _WorkspaceReservation | None = None,
) -> None:
    """生成采集质量报告(含停止位置、成功/失败数量、字段覆盖率、错误日志)。"""
    safe_errors = [_sanitize_report_error(error) for error in error_log]
    safe_stop_reason = _safe_stop_reason(stop_reason) if stop_reason else None
    stop_stage = next(
        (
            error.get("stage")
            for error in safe_errors
            if error.get("error_code") == safe_stop_reason
        ),
        None,
    )
    success_count = sum(1 for post in posts if post.get("collection_status") == "SUCCESS")
    partial_count = sum(1 for post in posts if post.get("collection_status") == "PARTIAL")
    unavailable_count = sum(
        1
        for post in posts
        if post.get("collection_status") in {"FAILED", "DELETED", "RESTRICTED"}
    )
    lines = [
        "# 采集质量报告",
        "",
        f"- 平台: {adapter.platform}",
        f"- 账号: {_safe_public_url(url)}",
        f"- 采集时间: {datetime.now(_BEIJING).isoformat()}",
        f"- 任务状态 task_status: {task_status}",
        f"- 停止原因 stop_reason: {safe_stop_reason if safe_stop_reason else 'null'}",
        f"- 资料 field_visibility 可见字段数: {_vis_count(profile)}",
        f"- 内容条数: {len(posts)}",
        f"- 成功采集内容数: {success_count}",
        f"- 部分采集内容数: {partial_count}",
        f"- 删除/失败/受限内容数: {unavailable_count}",
        f"- 错误或受限事件数: {len(safe_errors)}",
        f"- 停止阶段: {stop_stage if stop_stage else 'null'}",
    ]
    if incremental:
        lines.append(f"- 增量续采: 是(既有 {existing_count} 条 + 新增 {new_count} 条)")
    lines.extend(["", "## 覆盖与完备性", ""])
    coverage = _sanitize_collection_coverage(collection_coverage)
    if coverage:
        for key, value in coverage.items():
            lines.append(f"- {key}: {json.dumps(value, ensure_ascii=False)}")
    else:
        lines.append("- collection_coverage: {}")
    if comment_collection:
        lines.extend(["", "## 评论采集", ""])
        for key, value in comment_collection.items():
            lines.append(f"- {key}: {value}")
    lines.append("")
    if posts:
        for fld in ("views", "likes", "comments", "favorites", "shares", "coins", "danmaku"):
            visible = sum(1 for p in posts if p.get(fld) is not None)
            lines.append(f"- 指标 {fld}: {visible}/{len(posts)} 可见")
    if safe_errors:
        lines.extend(["", "## 错误日志", ""])
        for e in safe_errors:
            diagnostic_code = e.get("diagnostic_code")
            diagnostic = (
                f" diagnostic_code={diagnostic_code}"
                if isinstance(diagnostic_code, str) and diagnostic_code
                else ""
            )
            platform_response_code = _safe_platform_response_code(
                e.get("platform_response_code")
            )
            platform_diagnostic = (
                f" platform_response_code={platform_response_code}"
                if platform_response_code is not None
                else ""
            )
            lines.append(
                f"- stage={e.get('stage')} error_code={e.get('error_code')} "
                f"url={e.get('url')} message={e.get('message')} occurred_at={e.get('occurred_at')}"
                f"{diagnostic}{platform_diagnostic}"
            )
    with _open_output_text(
        reservation, "collection-report.md", os.path.join(ws, "collection-report.md")
    ) as f:
        f.write("\n".join(lines) + "\n")



def _load_platform_cookies(
    *,
    bilibili_cookie_file: str | None,
    douyin_cookie_file: str | None,
    weibo_cookie_file: str | None,
    xiaohongshu_cookie_file: str | None,
    cookie_workspace_root: str | None,
    default_cookie_root_fn: Callable[[], str | None] | None = None,
) -> tuple[dict[str, tuple[dict[str, Any], ...]], set[str], str | None] | None:
    from collectors.cookie_loader import (
        cached_cookie_record_exists,
        load_cached_cookie_records,
        load_cookie_records,
    )

    cookie_files = {
        "bilibili": (bilibili_cookie_file, "B站"),
        "douyin": (douyin_cookie_file, "抖音"),
        "weibo": (weibo_cookie_file, "微博"),
        "xiaohongshu": (xiaohongshu_cookie_file, "小红书"),
    }
    loaded: dict[str, tuple[dict[str, Any], ...]] = {}
    explicit: set[str] = set()
    for platform, (cookie_file, platform_label) in cookie_files.items():
        if cookie_file is None:
            loaded[platform] = ()
            continue
        try:
            loaded[platform] = load_cookie_records(cookie_file, platform)
            explicit.add(platform)
        except Exception:
            print(f"[FAILED] {platform_label} Cookie 文件无效或无法安全读取", file=sys.stderr)
            return None

    cache_root = cookie_workspace_root or (default_cookie_root_fn() if default_cookie_root_fn is not None else None)
    if cache_root is not None:
        for platform, records in loaded.items():
            if records:
                continue
            cache_path = os.path.join(cache_root, f"{platform}-cookies.json")
            if not cached_cookie_record_exists(cache_root, platform):
                continue
            cached = load_cached_cookie_records(cache_root, platform)
            if cached:
                loaded[platform] = cached
                print(f"[echo] {platform} Cookie 已从 {cache_path} 自动加载", file=sys.stderr)
            else:
                print(
                    f"[warn] {platform} Cookie 缓存文件 {cache_path} 已存在但无法安全解析,"
                    "本次任务忽略。需要时删除该文件并重新提供。",
                    file=sys.stderr,
                )
    return loaded, explicit, cache_root


def _persist_explicit_cookies(
    cache_root: str | None,
    explicit_cookie_provided: set[str],
    loaded_cookie_records: dict[str, tuple[dict[str, Any], ...]],
) -> bool:
    from collectors.cookie_loader import save_cookie_records

    if cache_root is None:
        print("[FAILED] Cookie 缓存目录不可用", file=sys.stderr)
        return False
    for cookie_platform in sorted(explicit_cookie_provided):
        target = os.path.join(cache_root, f"{cookie_platform}-cookies.json")
        try:
            save_cookie_records(
                loaded_cookie_records[cookie_platform], target, cookie_platform
            )
        except Exception:
            print(f"[FAILED] {cookie_platform} Cookie 无法安全持久化", file=sys.stderr)
            return False
        print(f"[OK] {cookie_platform} Cookie 已持久化到 {target}", file=sys.stderr)
    return True



def _latest_matching_error_field(
    error_log: list[dict],
    sanitizer,
    field_name: str,
    *,
    match_stop_reason: bool = False,
    stop_reason: str | None = None,
):
    for error in reversed(error_log):
        if match_stop_reason and stop_reason is not None and error.get("error_code") != stop_reason:
            continue
        code = sanitizer(error.get(field_name))
        if code is not None:
            return code
    return None


def _resolve_final_task_status(
    *,
    stop_reason: str | None,
    posts: list[dict],
    profile: dict,
    collect_all: bool,
    date_range: tuple[str | None, str | None] | None,
    collection_coverage: dict,
    detail_unavailable_count: int,
    content_issue_count: int,
) -> tuple[str, str | None]:
    exhaustive_range_no_match = bool(
        collect_all
        and date_range is not None
        and collection_coverage.get("is_exhaustive") is True
        and collection_coverage.get("range_filter_applied") is True
        and collection_coverage.get("range_no_match") is True
        and collection_coverage.get("observed_post_count", 0) > 0
        and collection_coverage.get("range_match_count") == 0
        and not posts
    )
    if stop_reason is None:
        task_status = "COMPLETED" if posts or exhaustive_range_no_match else "FAILED"
        if task_status == "COMPLETED" and (detail_unavailable_count or content_issue_count):
            task_status = "PARTIAL"
        if not posts and not profile:
            return "FAILED", SR_NO_PUBLIC_CONTENT
        return task_status, None
    task_status = "PARTIAL" if posts or _vis_count(profile) > 0 else "FAILED"
    return task_status, stop_reason




def _persist_access_failure(
    *,
    adapter,
    url: str,
    safe_url: str,
    profile: dict,
    posts: list[dict],
    ws: str,
    platform: str,
    task_id: str,
    analysis_goal: str | None,
    requested_count: int,
    date_from_iso: str | None,
    date_to_iso: str | None,
    include_comments: bool,
    enrich_details: bool,
    reason: str,
    collected_at: str,
    resume_source_format: str | None,
    resume_source_digest: str | None,
    collection_coverage: dict,
    access_diagnostic_code: str | None,
    access_platform_response_code: int | None,
    execution_timer,
    reservation: _WorkspaceReservation,
) -> int | None:
    error = _make_error_entry(
        "check_access",
        reason,
        url=safe_url,
        diagnostic_code=access_diagnostic_code,
        platform_response_code=access_platform_response_code,
    )
    try:
        with execution_timer.phase("persist"):
            _write_report(
                adapter,
                url,
                profile,
                posts,
                ws,
                task_status="FAILED",
                stop_reason=reason,
                collection_coverage=collection_coverage,
                error_log=[error],
                reservation=reservation,
            )
        _write_task_json(
            ws,
            platform=platform,
            task_id=task_id,
            analysis_goal=analysis_goal,
            profile_url=url,
            requested_limit=requested_count,
            date_from=date_from_iso,
            date_to=date_to_iso,
            include_comments=include_comments,
            task_status="FAILED",
            enrich_details=enrich_details,
            stop_reason=reason,
            collected_count=0,
            collected_at=collected_at,
            resume_source_format=resume_source_format,
            resume_source_digest=resume_source_digest,
            collection_coverage=collection_coverage,
            diagnostic_code=access_diagnostic_code,
            platform_response_code=access_platform_response_code,
            execution_timing=execution_timer.snapshot(),
            reservation=reservation,
        )
        reservation.commit()
        return None
    except WorkspaceCommitIndeterminate:
        raise
    except _WORKSPACE_IDENTITY_EXCEPTIONS:
        return 2
    except WorkspaceError:
        return 3


def _persist_and_commit_collection(
    *,
    adapter,
    url: str,
    platform: str,
    task_id: str,
    analysis_goal: str | None,
    requested_count: int,
    date_from_iso: str | None,
    date_to_iso: str | None,
    date_range: tuple[str | None, str | None] | None,
    include_comments: bool,
    enrich_details: bool,
    collect_all: bool,
    profile: dict,
    posts: list[dict],
    ws: str,
    src: str,
    stop_reason: str | None,
    error_log: list[dict],
    collected_at: str,
    resume_mode: bool,
    existing_posts: list[dict],
    new_count: int,
    resume_source_format: str | None,
    resume_source_digest: str | None,
    checkpoint_source_format: str | None,
    checkpoint_source_digest: str | None,
    collection_coverage: dict,
    detail_unavailable_count: int,
    content_issue_count: int,
    collect_comments_fn: Callable[..., dict],
    execution_timer,
    reservation: _WorkspaceReservation,
) -> int:
    comment_collection: dict = {}
    try:
        with execution_timer.phase("persist"):
            with reservation.open_text("source/profile.json") as f:
                json.dump(profile, f, ensure_ascii=False, indent=2)

            with reservation.open_text("source/posts.jsonl") as f:
                for p in posts:
                    f.write(json.dumps(p, ensure_ascii=False) + "\n")

            _write_csv(
                posts,
                os.path.join(ws, "normalized-posts.csv"),
                reservation=reservation,
            )

            if include_comments:
                comment_collection = collect_comments_fn(
                    adapter,
                    posts,
                    os.path.join(src, "comments.jsonl"),
                    error_log,
                    collected_at,
                    reservation=reservation,
                    blocked_reason=stop_reason,
                )
                comment_stop_reason = comment_collection.get("stop_reason")
                if comment_stop_reason in _TASK_PROTECTION_REASONS:
                    stop_reason = _dominant_stop_reason(stop_reason, comment_stop_reason)
                print(
                    "[OK] 评论采样: "
                    f"attempted_posts={comment_collection['attempted_posts']} "
                    f"comments_collected={comment_collection['comments_collected']} "
                    f"empty_results={comment_collection['empty_results']} "
                    f"failures={comment_collection['failures']}"
                )
    except WorkspaceCommitIndeterminate:
        raise
    except _WORKSPACE_IDENTITY_EXCEPTIONS:
        reservation.close()
        print("[FAILED] 输出目录身份已改变；拒绝写入", file=sys.stderr)
        return 2
    except WorkspaceError:
        reservation.close()
        print("[FAILED] 输出产物序列化失败", file=sys.stderr)
        return 3

    task_status, stop_reason = _resolve_final_task_status(
        stop_reason=stop_reason,
        posts=posts,
        profile=profile,
        collect_all=collect_all,
        date_range=date_range,
        collection_coverage=collection_coverage,
        detail_unavailable_count=detail_unavailable_count,
        content_issue_count=content_issue_count,
    )
    task_diagnostic_code = _latest_matching_error_field(
        error_log,
        _safe_diagnostic_code,
        "diagnostic_code",
        match_stop_reason=True,
        stop_reason=stop_reason,
    )
    task_platform_response_code = _latest_matching_error_field(
        error_log,
        _safe_platform_response_code,
        "platform_response_code",
        match_stop_reason=True,
        stop_reason=stop_reason,
    )

    try:
        _write_report(
            adapter,
            url,
            profile,
            posts,
            ws,
            task_status=task_status,
            stop_reason=stop_reason,
            error_log=error_log,
            incremental=resume_mode,
            existing_count=len(existing_posts),
            new_count=new_count,
            collection_coverage=collection_coverage,
            comment_collection=comment_collection,
            reservation=reservation,
        )
        _write_task_json(
            ws,
            platform=platform,
            profile_url=url,
            task_id=task_id,
            analysis_goal=analysis_goal,
            requested_limit=requested_count,
            date_from=date_from_iso,
            date_to=date_to_iso,
            include_comments=include_comments,
            task_status=task_status,
            enrich_details=enrich_details,
            stop_reason=stop_reason,
            collected_count=len(posts),
            collected_at=collected_at,
            incremental=resume_mode,
            existing_count=len(existing_posts),
            new_count=new_count,
            resume_source_format=resume_source_format,
            resume_source_digest=resume_source_digest,
            checkpoint_source_format=checkpoint_source_format,
            checkpoint_source_digest=checkpoint_source_digest,
            collection_coverage=collection_coverage,
            comment_collection=comment_collection,
            diagnostic_code=task_diagnostic_code,
            platform_response_code=task_platform_response_code,
            execution_timing=execution_timer.snapshot(),
            reservation=reservation,
        )
        reservation.commit()
    except WorkspaceCommitIndeterminate:
        raise
    except _WORKSPACE_IDENTITY_EXCEPTIONS:
        reservation.close()
        print("[FAILED] 输出目录身份已改变；拒绝写入", file=sys.stderr)
        return 2
    except WorkspaceError:
        reservation.close()
        print("[FAILED] 输出产物提交失败", file=sys.stderr)
        return 3

    summary = (
        f"平台={platform} 资料可见字段={_vis_count(profile)} "
        f"内容条数={len(posts)} task_status={task_status} "
        f"stop_reason={stop_reason if stop_reason else 'null'}"
    )
    if task_status == "FAILED":
        print(f"[COMMITTED] 输出目录: {ws}")
        print(f"[FAILED] {summary}")
    else:
        print(f"[OK] {summary}")
        print(f"[OK] 输出目录: {ws}")
    reservation.close()
    return 0 if task_status != "FAILED" else 3
