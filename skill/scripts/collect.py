#!/usr/bin/env python3
"""采集入口:根据平台路由到对应采集器,采集账号资料与内容列表/详情。
对应 PRD FR-001~FR-009。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any

# 让脚本可直接运行:把 scripts/collectors/ 与 scripts/ 都加入 sys.path,
# 以支持采集器内的平级 `from base import` / `from bilibili import`。
_HERE = os.path.dirname(os.path.abspath(__file__))
_COLLECTORS = os.path.join(_HERE, "collectors")
for _p in (_COLLECTORS, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from analysis.normalize import dedup_posts, to_bool_flag  # noqa: E402
from collectors._constants import (  # noqa: E402
    BILIBILI_DYNAMIC_STATUSES as _BILIBILI_DYNAMIC_STATUSES,
    BILIBILI_REGULAR_SOURCES as _BILIBILI_REGULAR_SOURCES,
    PUBLIC_ALL_DEFAULT_MAX_ITEMS,
    PUBLIC_ALL_DEFAULT_MAX_SCROLLS,
    PUBLIC_ALL_DEFAULT_MAX_SECONDS,
    PUBLIC_LIMIT_DEFAULT,
    PUBLIC_LIMIT_MAX,
    validate_public_all_budgets,
    validate_public_limit,
)
from collectors._douyin_detail_contract import sanitize_partial_reasons  # noqa: E402
from collectors.base import BaseCollector  # noqa: E402
from collectors.url_policy import (  # noqa: E402
    canonical_profile_url,
    sanitize_routing_url,
)
from csv_contract import (  # noqa: E402
    DEFAULT_COLLECTION_FIELDS,
    collect_csv_fieldnames,
    deserialize_csv_row,
    serialize_csv_row,
)
from execution_timing import ExecutionTimer  # noqa: E402
from immutable_workspace import (  # noqa: E402
    COLLECTION_ARTIFACTS as _PUBLIC_ARTIFACTS,
    FORMAT as IMMUTABLE_WORKSPACE_FORMAT,
    ImmutableWorkspace,
    WorkspaceCommitIndeterminate,
    WorkspaceError,
    ensure_container,
)
from task_contract import (  # noqa: E402
    TaskContractError,
    account_output_key,
    new_task_id,
    safe_diagnostic_code as _safe_diagnostic_code,
    safe_platform_response_code as _safe_platform_response_code,
    validate_analysis_goal,
)

from _collect_cli import (  # noqa: E402
    ArtifactWriteError,
    SR_ACCESS_RESTRICTED,
    SR_ACCOUNT_UNAVAILABLE,
    SR_ADAPTER_UNAVAILABLE,
    SR_INTERNAL,
    SR_LOGIN,
    SR_NO_PUBLIC_CONTENT,
    SR_PARSER_FAILED,
    SR_RATE_LIMITED,
    SR_UNSUPPORTED,
    SR_VERIFICATION,
    WorkspaceContractError,
    _ACTIVE_RESERVATIONS,
    _BEIJING,
    _DETAIL_FIELDS,
    _ERROR_STAGE_MESSAGES,
    _INDETERMINATE_EXIT_CODE,
    _INDETERMINATE_MESSAGE,
    _KNOWN_STOP_REASONS,
    _MAX_COMMENT_ARTIFACT_BYTES,
    _MAX_RESUME_ARTIFACT_BYTES,
    _REPORT_ERROR_CODES,
    _TASK_PROTECTION_REASONS,
    _WORKSPACE_IDENTITY_EXCEPTIONS,
    _WorkspaceReservation,
    _build_collect_arg_parser,
    _default_date_to,
    _filter_by_date,
    _follow_bilibili_short_link,
    _format_unsupported_adapter_error,
    _guard_workspace_reservations,
    _parse_and_validate_cli_args,
    _parse_date,
    _preflight_explicit_workspace,
    _preflight_run_workspaces,
    _prepare_explicit_workspace,
    _publication_datetime,
    _reject_lexical_workspace_overlap,
    _reserve_resume_workspace,
    _reserve_unique_workspace,
    _track_reservation,
    _url_defaults_to_complete_collection,
    _validate_mode_combinations,
    canonicalize_entry_url,
)
from _collect_finalize import (  # noqa: E402
    _append_error_entry,
    _dominant_stop_reason,
    _ensure_post_collection_status_contract,
    _event_timestamp,
    _latest_matching_error_field,
    _load_platform_cookies as _load_platform_cookies_impl,
    _make_error_entry,
    _open_output_text,
    _persist_access_failure,
    _persist_and_commit_collection,
    _persist_explicit_cookies,
    _resolve_final_task_status,
    _safe_public_url,
    _safe_stop_reason,
    _safe_timestamp,
    _sanitize_collection_coverage,
    _sanitize_report_error,
    _source_digest_ref,
    _stop_reason_from_exc,
    _vis_count,
    _write_csv,
    _write_report,
    _write_task_json,
)
from _collect_session import (  # noqa: E402
    _CHECKPOINT_ARTIFACTS,
    _CHECKPOINT_FORMAT,
    _CHECKPOINT_STAGE,
    _canonical_checkpoint_json,
    _canonical_resume_identity,
    _canonicalize_post_urls,
    _checkpoint_parameters,
    _collect_and_persist_comments,
    _comment_parent_is_analysis_eligible,
    _douyin_item_url,
    _enrich_douyin_details,
    _latest_resume_published_at,
    _load_collection_checkpoint,
    _load_committed_resume,
    _load_existing_posts,
    _merge_incremental,
    _normalize_comment_record,
    _parse_resume_posts,
    _post_key,
    _resume_json_object,
    _set_detail_protection,
    _set_detail_status,
    _strict_checkpoint_object,
    _valid_comment_parent,
    _validate_resume_identity,
    _write_collection_checkpoint,
    _write_comments_atomic,
)


def _load_adapters(
    douyin_browser_fallback: bool = True,
    bilibili_browser_fallback: bool | None = None,
    bilibili_cookie_records: tuple[dict[str, Any], ...] = (),
    douyin_cookie_records: tuple[dict[str, Any], ...] = (),
    weibo_cookie_records: tuple[dict[str, Any], ...] = (),
    xiaohongshu_cookie_records: tuple[dict[str, Any], ...] = (),
    xiaohongshu_browser_fallback: bool = True,
) -> list[BaseCollector]:
    """Load registered adapters and emit only safe platform-level failures."""
    from collectors.adapter_registry import AdapterSettings, load_adapters

    result = load_adapters(AdapterSettings(
        douyin_browser_fallback=douyin_browser_fallback,
        bilibili_browser_fallback=bilibili_browser_fallback,
        xiaohongshu_browser_fallback=xiaohongshu_browser_fallback,
        bilibili_cookie_records=bilibili_cookie_records,
        douyin_cookie_records=douyin_cookie_records,
        weibo_cookie_records=weibo_cookie_records,
        xiaohongshu_cookie_records=xiaohongshu_cookie_records,
    ))
    for platform in result.failures:
        print(f"[warn] 加载 {platform} 适配器失败", file=sys.stderr)
    return list(result.adapters)


def _pick(adapters: list[BaseCollector], url: str) -> BaseCollector | None:
    for a in adapters:
        try:
            if a.supports(url):
                return a
        except Exception:
            continue
    return None



def _repository_root() -> str:
    return os.path.dirname(os.path.dirname(_HERE))


def _repository_root_cookie_root() -> str | None:
    """Return the workspace root used as the default Cookie persistence path."""
    try:
        return ensure_container(os.path.join(_repository_root(), "workspace"))
    except WorkspaceError:
        return None



def _reserve_default_workspace(base_name: str) -> _WorkspaceReservation:
    workspace = ensure_container(os.path.join(_repository_root(), "workspace"))
    return _reserve_unique_workspace(workspace, base_name)


def _load_platform_cookies(
    *,
    bilibili_cookie_file: str | None,
    douyin_cookie_file: str | None,
    weibo_cookie_file: str | None,
    xiaohongshu_cookie_file: str | None,
    cookie_workspace_root: str | None,
) -> tuple[dict[str, tuple[dict[str, Any], ...]], set[str], str | None] | None:
    return _load_platform_cookies_impl(
        bilibili_cookie_file=bilibili_cookie_file,
        douyin_cookie_file=douyin_cookie_file,
        weibo_cookie_file=weibo_cookie_file,
        xiaohongshu_cookie_file=xiaohongshu_cookie_file,
        cookie_workspace_root=cookie_workspace_root,
        default_cookie_root_fn=_repository_root_cookie_root,
    )


@_guard_workspace_reservations
def run(
    url: str,
    limit: int = PUBLIC_LIMIT_DEFAULT,
    out_dir: str | None = None,
    include_comments: bool = False,
    date_from: str | None = None,
    date_to: str | None = None,
    resume: bool = False,
    resume_out: str | None = None,
    since: str | None = None,
    browser_fallback: bool | None = None,
    collect_all: bool = False,
    max_items: int | None = None,
    max_seconds: float | None = None,
    max_scrolls: int | None = None,
    enrich_details: bool = False,
    analysis_goal: str | None = None,
    checkpoint_out: str | None = None,
    resume_checkpoint: str | None = None,
    douyin_cookie_file: str | None = None,
    bilibili_cookie_file: str | None = None,
    weibo_cookie_file: str | None = None,
    xiaohongshu_cookie_file: str | None = None,
    persist_cookie: bool = False,
    cookie_workspace_root: str | None = None,
    redirect_resolver=None,
) -> int:
    execution_timer = ExecutionTimer(wall_timezone=_BEIJING)
    try:
        analysis_goal = validate_analysis_goal(analysis_goal)
    except TaskContractError:
        print("[FAILED] analysis_goal 参数无效", file=sys.stderr)
        return 2
    try:
        url = canonicalize_entry_url(url, redirect_resolver)
    except (ValueError, OSError):
        print("[FAILED] B站短链未解析到受支持的公开账号主页", file=sys.stderr)
        return 2

    mode_error = _validate_mode_combinations(
        resume=resume,
        out_dir=out_dir,
        resume_out=resume_out,
        since=since,
        checkpoint_out=checkpoint_out,
        resume_checkpoint=resume_checkpoint,
    )
    if mode_error is not None:
        print(f"[FAILED] {mode_error}", file=sys.stderr)
        return 2

    budget_was_supplied = any(
        value is not None for value in (max_items, max_seconds, max_scrolls)
    )
    try:
        if collect_all:
            if validate_public_limit(limit) != PUBLIC_LIMIT_DEFAULT:
                raise ValueError("--all cannot be combined with a non-default limit")
            max_items, max_seconds, max_scrolls = validate_public_all_budgets(
                PUBLIC_ALL_DEFAULT_MAX_ITEMS if max_items is None else max_items,
                PUBLIC_ALL_DEFAULT_MAX_SECONDS if max_seconds is None else max_seconds,
                PUBLIC_ALL_DEFAULT_MAX_SCROLLS if max_scrolls is None else max_scrolls,
            )
        else:
            limit = validate_public_limit(limit)
            if budget_was_supplied:
                raise ValueError("--all budgets require --all")
    except ValueError as exc:
        print(f"[FAILED] 参数无效: {exc}", file=sys.stderr)
        return 2
    requested_count = max_items if collect_all else limit

    if not _preflight_run_workspaces(
        out_dir,
        resume=resume,
        resume_out=resume_out,
        checkpoint_out=checkpoint_out,
        resume_checkpoint=resume_checkpoint,
    ):
        return 2

    user_from = _parse_date(date_from)
    user_to = _default_date_to(date_to)
    explicit_since = _default_date_to(since) if since is not None else None
    for raw_arg, parsed_val, flag_label in (
        (date_from, user_from, "--date-from"),
        (date_to, user_to, "--date-to"),
        (since, explicit_since, "--since"),
    ):
        if raw_arg is not None and parsed_val is None:
            print(f"[FAILED] {flag_label} 无法解析", file=sys.stderr)
            return 2

    existing_posts: list[dict] = []
    resume_source_format: str | None = None
    resume_source_digest: str | None = None
    resume_platform: str | None = None
    resume_profile_url: str | None = None
    resume_mode = bool(resume)
    if resume_mode:
        try:
            resume_platform, resume_profile_url = _canonical_resume_identity(url)
            (
                existing_posts,
                resume_source_format,
                resume_source_digest,
            ) = _load_existing_posts(
                str(out_dir),
                expected_platform=resume_platform,
                expected_profile_url=resume_profile_url,
            )
        except (OSError, WorkspaceContractError):
            print("[FAILED] 增量续采目录无法安全读取", file=sys.stderr)
            return 2
        if not existing_posts:
            print(f"[warn] --resume 指定目录无既有帖子数据,退化为全量采集: {out_dir}", file=sys.stderr)
            resume_mode = False
        else:
            since_iso = (
                explicit_since if since is not None
                else _latest_resume_published_at(existing_posts, resume_platform)
            )
            if since_iso and (user_from is None or since_iso > user_from):
                user_from = since_iso
    if user_from and user_to and datetime.fromisoformat(user_from) > datetime.fromisoformat(user_to):
        print("[FAILED] --date-from 不能晚于 --date-to", file=sys.stderr)
        return 2

    checkpoint_parameters = _checkpoint_parameters(
        requested_limit=requested_count,
        date_from=user_from,
        date_to=user_to,
        include_comments=include_comments,
        enrich_details=enrich_details,
        collect_all=collect_all,
        max_items=max_items if collect_all else None,
        max_seconds=max_seconds if collect_all else None,
        max_scrolls=max_scrolls if collect_all else None,
        analysis_goal=analysis_goal,
        browser_fallback=browser_fallback,
    )
    checkpoint_state: dict | None = None
    checkpoint_platform: str | None = None
    checkpoint_profile_url: str | None = None
    checkpoint_source_format: str | None = None
    checkpoint_source_digest: str | None = None
    if resume_checkpoint is not None:
        try:
            checkpoint_platform, checkpoint_profile_url = _canonical_resume_identity(url)
            checkpoint_state = _load_collection_checkpoint(
                resume_checkpoint,
                expected_platform=checkpoint_platform,
                expected_profile_url=checkpoint_profile_url,
                expected_parameters=checkpoint_parameters,
            )
            checkpoint_source_format = checkpoint_state["source_format"]
            checkpoint_source_digest = checkpoint_state["source_digest"]
        except (OSError, WorkspaceContractError):
            print("[FAILED] checkpoint 无法安全核验", file=sys.stderr)
            return 2

    cookie_bundle = _load_platform_cookies(
        bilibili_cookie_file=bilibili_cookie_file,
        douyin_cookie_file=douyin_cookie_file,
        weibo_cookie_file=weibo_cookie_file,
        xiaohongshu_cookie_file=xiaohongshu_cookie_file,
        cookie_workspace_root=cookie_workspace_root,
    )
    if cookie_bundle is None:
        return 2
    loaded_cookie_records, explicit_cookie_provided, cache_root = cookie_bundle

    env_value = os.environ.get("SOCIAL_BROWSER_FALLBACK")
    if env_value is not None and env_value not in {"0", "1"}:
        print("[FAILED] SOCIAL_BROWSER_FALLBACK 只接受 0 或 1", file=sys.stderr)
        return 2
    adapter_options: dict[str, Any] = {}
    if any(loaded_cookie_records.values()):
        adapter_options.update({
            f"{p}_cookie_records": records
            for p, records in loaded_cookie_records.items()
        })
    if browser_fallback is not None or env_value is not None:
        enabled = browser_fallback if browser_fallback is not None else env_value == "1"
        adapter_options.update(
            douyin_browser_fallback=enabled,
            bilibili_browser_fallback=enabled,
            xiaohongshu_browser_fallback=enabled,
        )
    adapters = _load_adapters(**adapter_options)
    if not adapters:
        print("[FAILED] 没有可用适配器(采集器均未实现)", file=sys.stderr)
        return 2
    routing_url = sanitize_routing_url(url)
    if routing_url is None:
        print("[FAILED] 账号主页 URL 权限或路径格式无效", file=sys.stderr)
        return 2
    adapter = _pick(adapters, routing_url)
    for cookie_plat, cookie_label in (
        ("douyin", "抖音"),
        ("bilibili", "B站"),
        ("weibo", "微博"),
        ("xiaohongshu", "小红书"),
    ):
        if (
            cookie_plat in explicit_cookie_provided
            and loaded_cookie_records[cookie_plat]
            and getattr(adapter, "platform", None) != cookie_plat
        ):
            print(
                f"[FAILED] --{cookie_plat}-cookie-file 只适用于{cookie_label}账号主页",
                file=sys.stderr,
            )
            return 2
    if adapter is None:
        print(_format_unsupported_adapter_error(adapters), file=sys.stderr)
        return 2

    if persist_cookie and not _persist_explicit_cookies(
        cache_root, explicit_cookie_provided, loaded_cookie_records
    ):
        return 2

    platform = adapter.platform
    adapter_canonicalizer = getattr(adapter, "canonicalize_profile_url", None)
    canonical_url = (
        adapter_canonicalizer(routing_url)
        if callable(adapter_canonicalizer)
        else canonical_profile_url(platform, routing_url)
    )
    if canonical_url is None:
        print("[FAILED] 账号主页 URL 不符合平台公开路径规范", file=sys.stderr)
        return 2
    if resume and (platform != resume_platform or canonical_url != resume_profile_url):
        print("[FAILED] 增量续采账号身份与来源不一致", file=sys.stderr)
        return 2
    if checkpoint_state is not None and (
        platform != checkpoint_platform or canonical_url != checkpoint_profile_url
    ):
        print("[FAILED] checkpoint 账号身份与当前适配器不一致", file=sys.stderr)
        return 2
    url = canonical_url
    safe_url = canonical_url
    task_id = new_task_id(platform)
    if collect_all and platform not in {"bilibili", "douyin"}:
        print("[FAILED] --all 目前仅支持 B站或抖音账号主页", file=sys.stderr)
        return 2
    if enrich_details and platform != "douyin":
        print("[FAILED] --enrich-details 仅支持抖音账号主页", file=sys.stderr)
        return 2

    account = account_output_key(platform, canonical_url)
    date = datetime.now(_BEIJING).strftime("%Y%m%d")
    reservation: _WorkspaceReservation
    try:
        if resume:
            reservation = _reserve_resume_workspace(str(out_dir), resume_out=resume_out, date=date)
        elif out_dir:
            reservation = _prepare_explicit_workspace(out_dir)
        else:
            reservation = _reserve_default_workspace(f"{platform}-{account}-{date}")
    except (OSError, WorkspaceContractError):
        print("[FAILED] 输出目录无法安全预留", file=sys.stderr)
        return 2
    ws = reservation.path
    src = reservation.source_path

    date_from_iso = user_from
    date_to_iso = user_to
    date_range = (date_from_iso, date_to_iso) if (date_from_iso or date_to_iso) else None

    echo_parts = [
        f"platform={platform}",
        f"limit={requested_count}",
        f"date_range={date_range if date_range else 'unset'}",
        f"include_comments={include_comments}",
    ]
    if collect_all:
        echo_parts.extend(["all=on", f"max_seconds={max_seconds}", f"max_scrolls={max_scrolls}"])
    if resume_mode:
        echo_parts.append(f"resume=on existing={len(existing_posts)} since={date_from_iso}")
    if checkpoint_out is not None:
        echo_parts.append("checkpoint=on")
    if checkpoint_state is not None:
        echo_parts.append(f"checkpoint_resume=on existing={len(checkpoint_state['posts'])}")
    print("[echo] " + " ".join(echo_parts))

    collected_at = datetime.now(_BEIJING).isoformat()
    task_status = "COLLECTING"
    stop_reason: str | None = (
        checkpoint_state["stop_reason"] if checkpoint_state is not None else None
    )
    error_log: list[dict] = (
        list(checkpoint_state["error_log"]) if checkpoint_state is not None else []
    )
    posts: list = list(checkpoint_state["posts"]) if checkpoint_state is not None else []
    profile: dict = {}
    collection_coverage: dict = (
        dict(checkpoint_state["collection_coverage"])
        if checkpoint_state is not None
        else ({"requested_all": True, "max_items": max_items} if collect_all else {})
    )

    detail_unavailable_count = 0
    access_diagnostic_code: str | None = None
    access_platform_response_code: int | None = None

    access_failed = False
    if checkpoint_state is None:
        try:
            with execution_timer.phase("check_access"):
                access = adapter.check_access(url)
        except Exception as e:
            stop_reason = _stop_reason_from_exc(e)
            access_diagnostic_code = _safe_diagnostic_code(getattr(e, "diagnostic_code", None))
            access_platform_response_code = _safe_platform_response_code(
                getattr(e, "platform_response_code", None)
            )
            task_status = "FAILED"
            access_failed = True
        else:
            if not access.get("accessible"):
                stop_reason = _safe_stop_reason(access.get("stop_reason"))
                access_diagnostic_code = _safe_diagnostic_code(access.get("diagnostic_code"))
                access_platform_response_code = _safe_platform_response_code(
                    access.get("platform_response_code")
                )
                task_status = "FAILED"
                access_failed = True
    if access_failed:
        persistence_failure = _persist_access_failure(
            adapter=adapter,
            url=url,
            safe_url=safe_url,
            profile=profile,
            posts=posts,
            ws=ws,
            platform=platform,
            task_id=task_id,
            analysis_goal=analysis_goal,
            requested_count=requested_count,
            date_from_iso=date_from_iso,
            date_to_iso=date_to_iso,
            include_comments=include_comments,
            enrich_details=enrich_details,
            reason=stop_reason,  # type: ignore[arg-type]
            collected_at=collected_at,
            resume_source_format=resume_source_format,
            resume_source_digest=resume_source_digest,
            collection_coverage=collection_coverage,
            access_diagnostic_code=access_diagnostic_code,
            access_platform_response_code=access_platform_response_code,
            execution_timer=execution_timer,
            reservation=reservation,
        )
        if persistence_failure is not None:
            reservation.close()
            print("[FAILED] 输出产物无法安全提交", file=sys.stderr)
            return persistence_failure
        print(f"[STOP] task_status={task_status} stop_reason={stop_reason} stage=check_access")
        reservation.close()
        return 3

    if checkpoint_state is None:
        try:
            with execution_timer.phase("collect_post_list"):
                if collect_all:
                    posts = adapter.collect_all_post_list(
                        url,
                        date_range=date_range,
                        max_items=max_items,
                        max_seconds=max_seconds,
                        max_scrolls=max_scrolls,
                    )
                else:
                    posts = adapter.collect_post_list(url, limit=limit, date_range=date_range)
        except Exception as e:
            partial_posts = getattr(e, "partial_posts", None)
            if isinstance(partial_posts, list):
                posts = partial_posts[:requested_count]
            diagnostic_code = getattr(e, "diagnostic_code", None)
            platform_response_code = _safe_platform_response_code(
                getattr(e, "platform_response_code", None)
            )
            stop_reason = _stop_reason_from_exc(e)
            if platform == "douyin" and posts:
                for post in posts:
                    if post.get("collection_status") in {"SUCCESS", "PARTIAL"}:
                        post["collection_status"] = "PARTIAL"
                        metrics = post.get("platform_metrics")
                        metrics = dict(metrics) if isinstance(metrics, dict) else {}
                        metrics["partial_reasons"] = sanitize_partial_reasons(
                            sanitize_partial_reasons(metrics.get("partial_reasons"))
                            + [str(stop_reason).lower()]
                        )
                        post["platform_metrics"] = metrics
            task_status = "PARTIAL" if posts else "FAILED"
            _append_error_entry(
                error_log,
                "collect_post_list",
                stop_reason,
                url=safe_url,
                diagnostic_code=diagnostic_code,
                platform_response_code=platform_response_code,
            )
            diagnostic_summary = (
                f" diagnostic_code={diagnostic_code}"
                if _safe_diagnostic_code(diagnostic_code) is not None
                else ""
            )
            platform_summary = (
                f" platform_response_code={platform_response_code}"
                if platform_response_code is not None
                else ""
            )
            print(
                f"[warn] 内容列表采集异常 stop_reason={stop_reason}"
                f"{diagnostic_summary}{platform_summary}",
                file=sys.stderr,
            )
        try:
            collection_coverage = _sanitize_collection_coverage(
                adapter.get_collection_coverage()
            )
        except Exception:
            collection_coverage = {}
    if collect_all:
        collection_coverage["requested_all"] = True
        collection_coverage["max_items"] = max_items
    if (
        collect_all
        and stop_reason is None
        and not collection_coverage.get("is_exhaustive", False)
    ):
        stop_reason = SR_PARSER_FAILED
        task_status = "PARTIAL" if posts else "FAILED"
        _append_error_entry(
            error_log,
            "collection_coverage",
            SR_PARSER_FAILED,
            url=url,
            message="全量采集覆盖账本缺少一致的末页完备性证据",
            diagnostic_code="ALL_POSTS_INCOMPLETE",
        )

    if posts and (date_from_iso or date_to_iso):
        posts = _filter_by_date(posts, date_from_iso, date_to_iso)
    duplicate_count = 0
    if posts:
        posts, duplicate_count = dedup_posts(posts)
    if (
        duplicate_count > 0
        and not resume_mode
        and len(posts) < requested_count
        and stop_reason is None
    ):
        stop_reason = SR_PARSER_FAILED
        task_status = "PARTIAL"
        _append_error_entry(
            error_log,
            "collect_post_list",
            SR_PARSER_FAILED,
            url=safe_url,
            diagnostic_code="DUPLICATE_POSTS_DROPPED",
        )
    if posts and not resume_mode:
        posts = posts[:requested_count]

    new_count = len(posts) if not resume_mode else 0
    if resume_mode and existing_posts:
        posts, new_count = _merge_incremental(existing_posts, posts)
    _canonicalize_post_urls(platform, posts)
    _ensure_post_collection_status_contract(posts)

    if checkpoint_out is not None:
        checkpoint_diagnostic_code = _latest_matching_error_field(
            error_log, _safe_diagnostic_code, "diagnostic_code"
        )
        try:
            _write_collection_checkpoint(
                checkpoint_out,
                platform=platform,
                profile_url=url,
                parameters=checkpoint_parameters,
                posts=posts,
                collected_at=collected_at,
                stop_reason=stop_reason,
                diagnostic_code=checkpoint_diagnostic_code,
                collection_coverage=collection_coverage,
                error_log=error_log,
            )
        except WorkspaceCommitIndeterminate:
            raise
        except _WORKSPACE_IDENTITY_EXCEPTIONS:
            reservation.close()
            print("[FAILED] checkpoint 输出目录身份已改变", file=sys.stderr)
            return 2
        except WorkspaceError:
            reservation.close()
            print("[FAILED] checkpoint 产物无法安全提交", file=sys.stderr)
            return 3

    content_issue_count = sum(
        1
        for post in posts
        if post.get("collection_status") in {"PARTIAL", "FAILED", "DELETED", "RESTRICTED"}
    )

    try:
        with execution_timer.phase("collect_profile"):
            profile = adapter.collect_profile(url)
            if not isinstance(profile, dict):
                raise ValueError("invalid profile result")
            profile["profile_url"] = url
    except Exception as e:
        profile_reason = _stop_reason_from_exc(e)
        stop_reason = _dominant_stop_reason(stop_reason, profile_reason)
        task_status = "PARTIAL" if posts else "FAILED"
        _append_error_entry(
            error_log, "collect_profile", profile_reason, url=safe_url
        )
        print("[warn] 资料采集异常", file=sys.stderr)
        profile = {}

    if enrich_details and platform == "douyin" and posts:
        with execution_timer.phase("collect_post_detail"):
            detail_unavailable_count = _enrich_douyin_details(
                adapter,
                posts,
                error_log,
                collected_at,
                blocked_reason=stop_reason,
            )
        detail_protection = next(
            (
                error.get("error_code")
                for error in reversed(error_log)
                if error.get("stage") == "collect_post_detail"
                and error.get("error_code") in _TASK_PROTECTION_REASONS
            ),
            None,
        )
        stop_reason = _dominant_stop_reason(stop_reason, detail_protection)

    clear_detail_provenance = getattr(adapter, "_clear_detail_provenance", None)
    if callable(clear_detail_provenance):
        try:
            clear_detail_provenance()
        except Exception:
            pass


    return _persist_and_commit_collection(
        adapter=adapter,
        url=url,
        platform=platform,
        task_id=task_id,
        analysis_goal=analysis_goal,
        requested_count=requested_count,
        date_from_iso=date_from_iso,
        date_to_iso=date_to_iso,
        date_range=date_range,
        include_comments=include_comments,
        enrich_details=enrich_details,
        collect_all=collect_all,
        profile=profile,
        posts=posts,
        ws=ws,
        src=src,
        stop_reason=stop_reason,
        error_log=error_log,
        collected_at=collected_at,
        resume_mode=resume_mode,
        existing_posts=existing_posts,
        new_count=new_count,
        resume_source_format=resume_source_format,
        resume_source_digest=resume_source_digest,
        checkpoint_source_format=checkpoint_source_format,
        checkpoint_source_digest=checkpoint_source_digest,
        collection_coverage=collection_coverage,
        detail_unavailable_count=detail_unavailable_count,
        content_issue_count=content_issue_count,
        collect_comments_fn=_collect_and_persist_comments,
        execution_timer=execution_timer,
        reservation=reservation,
    )


def main() -> None:
    args, limit, collect_all, date_from_iso, date_to_iso = _parse_and_validate_cli_args(
        default_cookie_root_fn=_repository_root_cookie_root
    )
    raise SystemExit(run(
        args.url,
        limit,
        args.out,
        args.comments,
        date_from_iso,
        date_to_iso,
        resume=args.resume,
        resume_out=args.resume_out,
        since=args.since,
        browser_fallback=args.browser_fallback,
        collect_all=collect_all,
        max_items=args.max_items,
        max_seconds=args.max_seconds,
        max_scrolls=args.max_scrolls,
        enrich_details=args.enrich_details,
        analysis_goal=args.analysis_goal,
        checkpoint_out=args.checkpoint_out,
        resume_checkpoint=args.resume_checkpoint,
        douyin_cookie_file=args.douyin_cookie_file,
        bilibili_cookie_file=args.bilibili_cookie_file,
        weibo_cookie_file=args.weibo_cookie_file,
        xiaohongshu_cookie_file=args.xiaohongshu_cookie_file,
        persist_cookie=args.persist_cookie,
        cookie_workspace_root=args.cookie_store_path,
    ))


if __name__ == "__main__":
    main()
