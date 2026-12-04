#!/usr/bin/env python3
"""Run bounded, immutable Bilibili full-collection attempts."""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Callable

from bounded_attempt_runner import (
    AttemptCommitIndeterminate,
    AttemptRunResult,
    RetryResult,
    add_common_complete_arguments,
    attempt_succeeded as _attempt_succeeded,
    build_complete_collect_command,
    log_attempt_summary,
    report_complete_cli_result,
    run_bounded_attempts,
    to_retry_result,
)
from collectors._constants import (
    PUBLIC_ALL_DEFAULT_MAX_ITEMS,
    validate_public_all_max_items,
)

RETRYABLE_REASONS = frozenset({"RATE_LIMITED", "ACCESS_RESTRICTED"})
RETRYABLE_PLATFORM_CODES = frozenset({-352})


def _is_retryable_attempt(task: dict) -> bool:
    """Retry bounded protection outcomes, including Bilibili code -352."""
    return bool(
        task.get("stop_reason") in RETRYABLE_REASONS
        or task.get("platform_response_code") in RETRYABLE_PLATFORM_CODES
    )


def _log_attempt(attempt: int, max_attempts: int, workspace: Path, task: dict) -> None:
    log_attempt_summary(attempt, max_attempts, workspace, task)


def _to_retry_result(result: AttemptRunResult) -> RetryResult:
    return to_retry_result(result)  # type: ignore[return-value]


def run_attempts(
    url: str,
    output_prefix: Path,
    *,
    max_items: int = PUBLIC_ALL_DEFAULT_MAX_ITEMS,
    max_attempts: int = 3,
    date_from: str | None = None,
    date_to: str | None = None,
    analysis_goal: str | None = None,
    include_comments: bool = False,
    bilibili_cookie_file: str | None = None,
    run_command: Callable[[list[str]], int] | None = None,
    sleep_fn: Callable[[int], None] = time.sleep,
) -> RetryResult:
    """Retry only retryable protected attempts, always using a new workspace."""
    validate_public_all_max_items(max_items)
    script = Path(__file__).with_name("collect.py")
    tail = (
        ("--bilibili-cookie-file", bilibili_cookie_file)
        if bilibili_cookie_file is not None
        else ()
    )
    return _to_retry_result(
        run_bounded_attempts(
            output_prefix=output_prefix,
            max_attempts=max_attempts,
            build_command=lambda ws: build_complete_collect_command(
                script, url, ws,
                max_items=max_items,
                date_from=date_from,
                date_to=date_to,
                analysis_goal=analysis_goal,
                include_comments=include_comments,
                extra_tail_args=tail,
            ),
            is_success=_attempt_succeeded,
            is_retryable=_is_retryable_attempt,
            run_command=run_command,
            sleep_fn=sleep_fn,
            observe_attempt=_log_attempt,
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="B站公开作品安全全量采集：新任务重试，固定30/60秒退避"
    )
    add_common_complete_arguments(parser, url_help="B站数字 UID 空间主页")
    parser.add_argument(
        "--bilibili-cookie-file",
        default=None,
        help="用户主动提供的B站 Cookie JSON/文本文件；仅传递给每次临时采集任务。",
    )
    args = parser.parse_args(argv)
    return report_complete_cli_result(
        lambda: run_attempts(
            args.url, args.out_prefix,
            max_items=args.max_items,
            max_attempts=args.max_attempts,
            date_from=args.date_from,
            date_to=args.date_to,
            analysis_goal=args.analysis_goal,
            include_comments=args.comments,
            bilibili_cookie_file=args.bilibili_cookie_file,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
