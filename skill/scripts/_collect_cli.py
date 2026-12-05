"""CLI argument parsing, URL/date normalization, and mode/workspace preflight for collect.py."""
from __future__ import annotations

import argparse
import contextvars
import functools
import json
import os
import re
import stat
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from collectors._constants import PUBLIC_LIMIT_DEFAULT
from collectors._douyin_detail_contract import P0_DETAIL_FIELDS
from collectors.base import BaseCollector
from immutable_workspace import (
    COLLECTION_ARTIFACTS as _PUBLIC_ARTIFACTS,
    ImmutableWorkspace,
    WorkspaceCapabilityError,
    WorkspaceCommitIndeterminate,
    WorkspaceError,
    WorkspaceExistsError,
    WorkspaceIdentityError,
    WorkspaceVerificationError,
    WorkspaceWriteError,
    preflight_backend,
    reject_workspace_overlap,
)
from task_contract import resolve_profile_url

# 北京时间为中国平台默认时区（见 references/artifact-contract.md §1）
_BEIJING = timezone(timedelta(hours=8))

WorkspaceContractError = WorkspaceError
ArtifactWriteError = WorkspaceWriteError
_WorkspaceReservation = ImmutableWorkspace


def _follow_bilibili_short_link(value: str) -> str:
    request = urllib.request.Request(
        value,
        method="GET",
        headers={"User-Agent": "Mozilla/5.0 public-profile-resolver"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.geturl()


def canonicalize_entry_url(value: str, redirect_resolver=None) -> str:
    """Resolve Bilibili profile short links without widening platform routing."""
    host = urllib.parse.urlsplit(value.strip()).hostname if isinstance(value, str) else None
    if host in {"b23.tv", "space.bilibili.com"}:
        return resolve_profile_url(
            value,
            redirect_resolver=redirect_resolver or _follow_bilibili_short_link,
        )
    return value


def _url_defaults_to_complete_collection(value: str) -> bool:
    """Choose implicit complete mode only for adapters that implement it."""
    try:
        host = urllib.parse.urlsplit(value.strip()).hostname
    except (AttributeError, ValueError):
        return False
    return host in {
        "space.bilibili.com",
        "b23.tv",
        "www.douyin.com",
        "v.douyin.com",
    }


SR_UNSUPPORTED = "UNSUPPORTED_PLATFORM"
SR_ADAPTER_UNAVAILABLE = "ADAPTER_UNAVAILABLE"
SR_LOGIN = "LOGIN_REQUIRED"
SR_VERIFICATION = "VERIFICATION_REQUIRED"
SR_ACCOUNT_UNAVAILABLE = "ACCOUNT_UNAVAILABLE"
SR_ACCESS_RESTRICTED = "ACCESS_RESTRICTED"
SR_RATE_LIMITED = "RATE_LIMITED"
SR_PARSER_FAILED = "PARSER_FAILED"
SR_NO_PUBLIC_CONTENT = "NO_PUBLIC_CONTENT"
SR_INTERNAL = "INTERNAL_ERROR"

_INDETERMINATE_EXIT_CODE = 4
_INDETERMINATE_MESSAGE = (
    "[INDETERMINATE] 输出目录可能已有可见提交，但持久化或最终验证未确认；"
    "请保留目录并重新核验"
)

_DETAIL_FIELDS = P0_DETAIL_FIELDS
_KNOWN_STOP_REASONS = frozenset({
    SR_UNSUPPORTED, SR_ADAPTER_UNAVAILABLE, SR_LOGIN, SR_VERIFICATION,
    SR_ACCOUNT_UNAVAILABLE, SR_ACCESS_RESTRICTED, SR_RATE_LIMITED,
    SR_PARSER_FAILED, SR_NO_PUBLIC_CONTENT, SR_INTERNAL,
})
_TASK_PROTECTION_REASONS = frozenset({
    SR_LOGIN, SR_VERIFICATION, SR_ACCESS_RESTRICTED, SR_RATE_LIMITED,
})
_ERROR_STAGE_MESSAGES = {
    "check_access": "访问检查不可用",
    "collect_post_list": "内容列表采集不可用",
    "collect_profile": "账号资料采集不可用",
    "collection_coverage": "全量采集覆盖证据不完整",
    "collect_post_detail": "作品详情补充不可用",
    "collect_comments": "公开评论采样不可用",
    "persist_comments": "评论产物写入失败",
}
_REPORT_ERROR_CODES = _KNOWN_STOP_REASONS | {
    "POST_UNAVAILABLE",
    "COMMENTS_UNAVAILABLE",
}
_MAX_COMMENT_ARTIFACT_BYTES = 16 * 1024 * 1024
_MAX_RESUME_ARTIFACT_BYTES = 64 * 1024 * 1024
_ACTIVE_RESERVATIONS: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "active_workspace_reservations", default=None
)
_WORKSPACE_IDENTITY_EXCEPTIONS = (
    WorkspaceCapabilityError,
    WorkspaceExistsError,
    WorkspaceIdentityError,
    WorkspaceVerificationError,
)



def _parse_date(s: str | None) -> str | None:
    """把 --date-from/--date-to 规范化为 +08:00 ISO 8601(中国平台默认时区)。"""
    if not isinstance(s, str) or not s.strip():
        return None
    s = s.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        dt = dt.replace(tzinfo=_BEIJING) if dt.tzinfo is None else dt.astimezone(_BEIJING)
        return dt.isoformat()
    except ValueError:
        pass
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        try:
            return datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=_BEIJING
            ).isoformat()
        except ValueError:
            return None
    return None


def _default_date_to(date_to_raw: str | None) -> str | None:
    """--date-to 为 YYYY-MM-DD 时补到当日 23:59:59 +08:00。"""
    if not isinstance(date_to_raw, str) or not date_to_raw.strip():
        return None
    s = date_to_raw.strip()
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
    if m:
        try:
            return datetime(
                int(m.group(1)), int(m.group(2)), int(m.group(3)), 23, 59, 59, tzinfo=_BEIJING
            ).isoformat()
        except ValueError:
            return None
    return _parse_date(s)


def _publication_datetime(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso)
    except (ValueError, TypeError):
        return None


def _filter_by_date(
    posts: list[dict],
    date_from: str | None,
    date_to: str | None,
) -> list[dict]:
    """Intersect known publication dates with an explicit requested range."""
    if not date_from and not date_to:
        return posts
    lo = _publication_datetime(date_from)
    hi = _publication_datetime(date_to)
    out: list[dict] = []
    for p in posts:
        pa = _publication_datetime(p.get("published_at"))
        if pa is None:
            continue
        if lo is not None and pa < lo:
            continue
        if hi is not None and pa > hi:
            continue
        out.append(p)
    return out



def _track_reservation(
    reservation: _WorkspaceReservation,
) -> _WorkspaceReservation:
    active = _ACTIVE_RESERVATIONS.get()
    if active is not None:
        active.append(reservation)
    return reservation


def _preflight_explicit_workspace(path: str, *, resume: bool) -> None:
    """Validate an explicit pathname without creating or changing it."""
    target = os.path.abspath(path)
    if resume:
        if not os.path.lexists(target):
            raise WorkspaceVerificationError("resume workspace does not exist")
        return
    if os.path.lexists(target):
        raise WorkspaceExistsError("new output directory already exists")
    parent = os.path.dirname(target)
    try:
        metadata = os.lstat(parent)
    except OSError as exc:
        raise WorkspaceWriteError("workspace parent does not exist") from exc
    if not stat.S_ISDIR(metadata.st_mode):
        raise WorkspaceWriteError("workspace parent is unsafe")


def _reject_lexical_workspace_overlap(first: str, second: str) -> None:
    """Reject equal or nested create-only targets before either exists."""
    left, right = os.path.abspath(first), os.path.abspath(second)
    try:
        common = os.path.commonpath((left, right))
    except ValueError:
        return
    if common in {left, right}:
        raise WorkspaceVerificationError("workspace targets overlap")


def _prepare_explicit_workspace(
    path: str,
    *,
    resume: bool = False,
    expected_identities=None,
) -> _WorkspaceReservation:
    """Atomically acquire a new final-name workspace."""
    if resume or expected_identities is not None:
        raise WorkspaceVerificationError("resume workspace is read-only")
    preflight_backend()
    return _track_reservation(
        ImmutableWorkspace.reserve(
            os.path.abspath(path), allowed_artifacts=_PUBLIC_ARTIFACTS
        )
    )


def _reserve_unique_workspace(parent: str, base_name: str) -> _WorkspaceReservation:
    for suffix in range(1, 1_000_001):
        name = base_name if suffix == 1 else f"{base_name}-{suffix}"
        try:
            return _track_reservation(
                ImmutableWorkspace.reserve(
                    os.path.join(parent, name),
                    allowed_artifacts=_PUBLIC_ARTIFACTS,
                )
            )
        except WorkspaceExistsError:
            continue
    raise WorkspaceWriteError("no collision-free output directory is available")


def _reserve_resume_workspace(
    source_workspace: str,
    *,
    resume_out: str | None,
    date: str,
) -> _WorkspaceReservation:
    if resume_out is not None:
        return _prepare_explicit_workspace(resume_out)
    source = os.path.abspath(source_workspace)
    return _reserve_unique_workspace(
        os.path.dirname(source), f"{os.path.basename(source)}-resume-{date}"
    )



def _guard_workspace_reservations(function):
    """Close every reservation created by one run, including exceptional exits."""

    @functools.wraps(function)
    def guarded(*args, **kwargs):
        active: list[_WorkspaceReservation] = []
        token = _ACTIVE_RESERVATIONS.set(active)
        try:
            return function(*args, **kwargs)
        except WorkspaceCommitIndeterminate:
            print(_INDETERMINATE_MESSAGE, file=sys.stderr)
            return _INDETERMINATE_EXIT_CODE
        except _WORKSPACE_IDENTITY_EXCEPTIONS:
            print("[FAILED] 输出目录不安全、已占用或身份已改变", file=sys.stderr)
            return 2
        except WorkspaceError:
            print("[FAILED] 产物序列化或提交失败", file=sys.stderr)
            return 3
        except Exception:
            print("[FAILED] 产物序列化或发布失败", file=sys.stderr)
            return 3
        finally:
            for reservation in reversed(active):
                reservation.close()
            _ACTIVE_RESERVATIONS.reset(token)

    return guarded


def _validate_mode_combinations(
    *,
    resume: bool,
    out_dir: str | None,
    resume_out: str | None,
    since: str | None,
    checkpoint_out: str | None,
    resume_checkpoint: str | None,
    check_resume_requires_out: bool = True,
) -> str | None:
    if check_resume_requires_out and resume and not out_dir:
        return "增量续采(--resume)必须配合 --out 指定既有任务目录"
    if resume_out is not None and not resume:
        return "--resume-out 必须与 --resume 联用"
    if (
        resume
        and out_dir is not None
        and resume_out is not None
        and os.path.abspath(str(out_dir)) == os.path.abspath(resume_out)
    ):
        return "--resume-out 必须不同于只读的 --out"
    if since is not None and not resume:
        return "--since 必须与 --resume 联用"
    if checkpoint_out is not None and resume_checkpoint is not None:
        return "--checkpoint-out 与 --resume-checkpoint 不能联用"
    if (checkpoint_out is not None or resume_checkpoint is not None) and not out_dir:
        return "checkpoint 模式必须显式指定新的 --out"
    if (checkpoint_out is not None or resume_checkpoint is not None) and (
        resume or resume_out is not None or since is not None
    ):
        return "checkpoint 恢复不能与增量 --resume 混用"
    return None


def _preflight_run_workspaces(
    out_dir: str | None,
    *,
    resume: bool,
    resume_out: str | None,
    checkpoint_out: str | None,
    resume_checkpoint: str | None,
) -> bool:
    checks = []
    if out_dir:
        checks.append((
            lambda: _preflight_explicit_workspace(out_dir, resume=resume),
            "[FAILED] 输出目录不安全或已包含其他任务数据",
        ))
    if resume_out is not None:
        checks.append((
            lambda: (
                _preflight_explicit_workspace(resume_out, resume=False),
                reject_workspace_overlap(str(out_dir), resume_out),
            ),
            "[FAILED] 续采输出目录不安全或已被占用",
        ))
    if checkpoint_out is not None:
        checks.append((
            lambda: (
                _preflight_explicit_workspace(checkpoint_out, resume=False),
                _reject_lexical_workspace_overlap(str(out_dir), checkpoint_out),
            ),
            "[FAILED] checkpoint 输出目录不安全或已被占用",
        ))
    if resume_checkpoint is not None:
        checks.append((
            lambda: (
                _preflight_explicit_workspace(resume_checkpoint, resume=True),
                reject_workspace_overlap(resume_checkpoint, str(out_dir)),
            ),
            "[FAILED] checkpoint 来源或输出目录不安全",
        ))
    for check_fn, err_msg in checks:
        try:
            check_fn()
        except WorkspaceContractError:
            print(err_msg, file=sys.stderr)
            return False
    return True



def _format_unsupported_adapter_error(adapters: list[BaseCollector]) -> str:
    loaded = sorted(
        (a.platform for a in adapters),
        key=lambda p: {"bilibili": 0, "douyin": 1, "weibo": 2, "xiaohongshu": 3}.get(p, 9),
    )
    url_examples = {
        "bilibili": "https://space.bilibili.com/<uid>",
        "douyin": "https://www.douyin.com/user/<sec_uid>",
        "weibo": "https://weibo.com/u/<uid>",
        "xiaohongshu": "https://www.xiaohongshu.com/user/profile/<user_id>",
    }
    if loaded:
        examples = " ; ".join(f"{p}={url_examples.get(p, '?')}" for p in loaded)
        return f"[FAILED] 无支持的适配器 (stop_reason={SR_UNSUPPORTED}); 已加载平台: {examples}"
    return f"[FAILED] 无支持的适配器 (stop_reason={SR_UNSUPPORTED})"



def _build_collect_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="公开社交媒体账号采集")
    ap.add_argument("url", nargs="?", help="账号主页 URL,如 https://space.bilibili.com/123")
    range_group = ap.add_mutually_exclusive_group()
    range_group.add_argument(
        "--limit",
        type=int,
        default=None,
        help="明确只采集最近 N 条（1-100）；省略时 B站/抖音默认有界完整采集，微博/小红书默认最近 30 条",
    )
    range_group.add_argument(
        "--all",
        dest="collect_all",
        action="store_true",
        help="在安全预算内采集 B站或抖音公开作品直到明确末页",
    )
    ap.add_argument("--max-items", type=int, default=None, help="完整采集最大保留作品数(默认10000,硬上限50000)")
    ap.add_argument("--max-seconds", type=float, default=None, help="完整采集最长秒数(默认1800,硬上限14400)")
    ap.add_argument("--max-scrolls", type=int, default=None, help="完整采集最大滚动次数(默认2000,硬上限20000)")
    ap.add_argument("--out", default=None, help="输出目录(默认 workspace/<platform>-<account>-<date>/)")
    ap.add_argument("--analysis-goal", default=None, help="可选分析目标（最多500字符，不允许控制字符）")
    ap.add_argument("--comments", action="store_true", help="开启评论采样(默认关)")
    ap.add_argument("--enrich-details", action="store_true", help="仅对缺少公开基础字段的抖音作品补充详情")
    ap.add_argument("--date-from", default=None, help="起始日期 YYYY-MM-DD 或 ISO 8601(北京时间)")
    ap.add_argument("--date-to", default=None, help="结束日期 YYYY-MM-DD 或 ISO 8601(北京时间)")
    ap.add_argument(
        "--resume",
        action="store_true",
        help=(
            "增量续采:核验 --out 指向的同平台、同账号不可变采集提交,以其最新 published_at "
            "为起点续采,按 post_id/bvid 去重合并(新覆盖旧),并写入新的不可变任务目录。必须配合 --out。"
        ),
    )
    ap.add_argument("--resume-out", default=None, help="增量续采的新输出目录；省略时原子预留 OLD-resume-<date> 及数字后缀。")
    ap.add_argument("--since", default=None, help="增量续采起点(YYYY-MM-DD 或 ISO 8601,北京时间);仅与 --resume 联用。")
    ap.add_argument("--checkpoint-out", default=None, help="在内容列表阶段创建独立、密封且只读的恢复点目录。")
    ap.add_argument("--resume-checkpoint", default=None, help="核验密封恢复点后跳过访问和列表采集，继续写入新 --out。")
    browser_group = ap.add_mutually_exclusive_group()
    browser_group.add_argument(
        "--browser-fallback",
        dest="browser_fallback",
        action="store_true",
        help="显式启用临时浏览器传输层降级（系统安装或已有 Playwright 缓存）。",
    )
    browser_group.add_argument(
        "--no-browser-fallback",
        dest="browser_fallback",
        action="store_false",
        help="禁止启动临时浏览器；仅使用 HTTP/SSR 快速路径。",
    )
    ap.set_defaults(browser_fallback=None)
    ap.add_argument("--douyin-cookie-file", default=None, help="用户主动提供的抖音 Cookie JSON/文本文件。")
    ap.add_argument("--bilibili-cookie-file", default=None, help="用户主动提供的B站 Cookie JSON/文本文件。")
    ap.add_argument("--weibo-cookie-file", default=None, help="用户主动提供的微博 Cookie JSON/文本文件。")
    ap.add_argument("--xiaohongshu-cookie-file", default=None, help="用户主动提供的小红书 Cookie JSON/文本文件。")
    ap.add_argument(
        "--persist-cookie",
        action="store_true",
        help="把本次 --xxx-cookie-file 提供的内容落盘到 workspace/<platform>-cookies.json(权限 0600)。",
    )
    ap.add_argument("--cookie-store-path", default=None, help="覆盖 Cookie 持久化/自动加载根目录(默认仓库 workspace/)。")
    ap.add_argument(
        "--clear-cached-cookie",
        default=None,
        choices=("bilibili", "douyin", "weibo", "xiaohongshu"),
        help="删除 workspace/<platform>-cookies.json 后退出。",
    )
    return ap


def _parse_and_validate_cli_args(
    *,
    default_cookie_root_fn: Callable[[], str | None],
) -> tuple[argparse.Namespace, int, bool, str | None, str | None]:
    ap = _build_collect_arg_parser()
    args = ap.parse_args()
    cookie_arg_values = (
        args.bilibili_cookie_file,
        args.douyin_cookie_file,
        args.weibo_cookie_file,
        args.xiaohongshu_cookie_file,
    )
    if args.clear_cached_cookie is not None:
        if args.url is not None:
            ap.error("--clear-cached-cookie 是独立操作，不接受账号 URL")
        if args.persist_cookie or any(cookie_arg_values):
            ap.error("--clear-cached-cookie 不能与 Cookie 导入或持久化参数联用")
        from collectors.cookie_loader import delete_cached_cookie_records

        cache_root = args.cookie_store_path or default_cookie_root_fn()
        if cache_root is None:
            print("[FAILED] Cookie 缓存目录不可用", file=sys.stderr)
            raise SystemExit(2)
        deleted = delete_cached_cookie_records(cache_root, args.clear_cached_cookie)
        print(
            json.dumps(
                {
                    "action": "clear_cached_cookie",
                    "platform": args.clear_cached_cookie,
                    "deleted": deleted,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        raise SystemExit(0)
    if args.url is None:
        ap.error("采集任务必须提供账号主页 URL")
    if args.persist_cookie and not any(cookie_arg_values):
        ap.error("--persist-cookie 必须与一个 --<platform>-cookie-file 联用")
    cli_mode_error = _validate_mode_combinations(
        resume=args.resume,
        out_dir=args.out,
        resume_out=args.resume_out,
        since=args.since,
        checkpoint_out=args.checkpoint_out,
        resume_checkpoint=args.resume_checkpoint,
        check_resume_requires_out=False,
    )
    if cli_mode_error is not None:
        ap.error(cli_mode_error)
    limit = PUBLIC_LIMIT_DEFAULT if args.limit is None else args.limit
    collect_all = bool(
        args.collect_all
        or (args.limit is None and _url_defaults_to_complete_collection(args.url))
    )
    date_from_iso = _parse_date(args.date_from)
    date_to_iso = _default_date_to(args.date_to)
    if args.date_from and not date_from_iso:
        print(f"[FAILED] --date-from 无法解析: {args.date_from}", file=sys.stderr)
        raise SystemExit(2)
    if args.date_to and not date_to_iso:
        print(f"[FAILED] --date-to 无法解析: {args.date_to}", file=sys.stderr)
        raise SystemExit(2)
    return args, limit, collect_all, date_from_iso, date_to_iso
