#!/usr/bin/env python3
"""Run bounded, immutable Douyin complete-collection attempts."""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Callable

from bounded_attempt_runner import (
    AttemptCommitIndeterminate,
    AttemptRunResult,
    DiagnosticRetryResult as RetryResult,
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
    PUBLIC_ALL_DEFAULT_MAX_SCROLLS,
    PUBLIC_ALL_DEFAULT_MAX_SECONDS,
    validate_public_all_budgets,
)

RETRYABLE_REASONS = frozenset({"RATE_LIMITED", "ACCESS_RESTRICTED"})


def _log_attempt(attempt: int, max_attempts: int, workspace: Path, task: dict) -> None:
    log_attempt_summary(attempt, max_attempts, workspace, task, include_collected_count=True)


def _to_retry_result(result: AttemptRunResult) -> RetryResult:
    return to_retry_result(result, include_diagnostic=True)  # type: ignore[return-value]


def run_attempts(
    url: str,
    output_prefix: Path,
    *,
    max_items: int = PUBLIC_ALL_DEFAULT_MAX_ITEMS,
    max_seconds: float = PUBLIC_ALL_DEFAULT_MAX_SECONDS,
    max_scrolls: int = PUBLIC_ALL_DEFAULT_MAX_SCROLLS,
    max_attempts: int = 3,
    date_from: str | None = None,
    date_to: str | None = None,
    analysis_goal: str | None = None,
    include_comments: bool = False,
    enrich_details: bool = False,
    cookie_file: Path | None = None,
    run_command: Callable[[list[str]], int] | None = None,
    sleep_fn: Callable[[int], None] = time.sleep,
) -> RetryResult:
    """Retry transient restrictions only and retain the richest safe attempt."""
    max_items, max_seconds, max_scrolls = validate_public_all_budgets(
        max_items, max_seconds, max_scrolls
    )
    script = Path(__file__).with_name("collect.py")
    tail: list[str] = []
    if enrich_details:
        tail.append("--enrich-details")
    if cookie_file is not None:
        tail.extend(["--douyin-cookie-file", str(cookie_file)])
    return _to_retry_result(
        run_bounded_attempts(
            output_prefix=output_prefix,
            max_attempts=max_attempts,
            build_command=lambda ws: build_complete_collect_command(
                script, url, ws,
                max_items=max_items,
                extra_budget_args=("--max-seconds", str(max_seconds), "--max-scrolls", str(max_scrolls)),
                date_from=date_from,
                date_to=date_to,
                analysis_goal=analysis_goal,
                include_comments=include_comments,
                extra_tail_args=tail,
            ),
            is_success=_attempt_succeeded,
            is_retryable=lambda task: task.get("stop_reason") in RETRYABLE_REASONS,
            run_command=run_command,
            sleep_fn=sleep_fn,
            observe_attempt=_log_attempt,
        )
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="抖音公开作品完整采集：独立任务重试，固定30/60秒退避"
    )
    add_common_complete_arguments(parser, url_help="抖音公开账号主页 URL")
    parser.add_argument("--max-seconds", type=float, default=PUBLIC_ALL_DEFAULT_MAX_SECONDS)
    parser.add_argument("--max-scrolls", type=int, default=PUBLIC_ALL_DEFAULT_MAX_SCROLLS)
    parser.add_argument("--enrich-details", action="store_true")
    parser.add_argument(
        "--douyin-cookie-file",
        type=Path,
        default=None,
        help="用户授权的抖音 Cookie 文件；默认仅注入该任务临时浏览器。",
    )
    args = parser.parse_args(argv)
    return report_complete_cli_result(
        lambda: run_attempts(
            args.url, args.out_prefix,
            max_items=args.max_items,
            max_seconds=args.max_seconds,
            max_scrolls=args.max_scrolls,
            max_attempts=args.max_attempts,
            date_from=args.date_from,
            date_to=args.date_to,
            analysis_goal=args.analysis_goal,
            include_comments=args.comments,
            enrich_details=args.enrich_details,
            cookie_file=args.douyin_cookie_file,
        ),
        include_diagnostic=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
