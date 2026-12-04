"""Shared bounded retry loop and CLI mechanics for immutable collection attempts."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

from collectors._constants import PUBLIC_ALL_DEFAULT_MAX_ITEMS
from immutable_workspace import (
    COLLECTION_ARTIFACTS, VerifiedWorkspaceReader, WorkspaceError, ensure_container,
)
from task_contract import (
    LABEL_MISSING,
    LABEL_UNKNOWN,
    STOP_REASONS,
    TASK_STATUSES,
    safe_diagnostic_code,
    safe_platform_response_code,
    safe_stop_reason_label,
    safe_task_status_label,
    strict_json_loads,
)


BACKOFF_SECONDS = (30, 60)
Task = dict[str, object]
CommandBuilder = Callable[[Path], list[str]]
TaskPolicy = Callable[[Task], bool]
TaskScore = Callable[[Task, int], tuple[int, int, int, int]]
AttemptObserver = Callable[[int, int, Path, Task], None]


@dataclass(frozen=True)
class AttemptRunResult:
    """The richest sealed result selected from one bounded attempt series."""

    success: bool
    attempt_count: int
    selected_workspace: Path
    selected_task: Task


@dataclass(frozen=True)
class RetryResult:
    success: bool
    attempt_count: int
    selected_workspace: Path
    stop_reason: str | None
    task_status: str | None = None


@dataclass(frozen=True)
class DiagnosticRetryResult:
    success: bool
    attempt_count: int
    selected_workspace: Path
    stop_reason: str | None
    diagnostic_code: str | None = None
    task_status: str | None = None


class AttemptCommandError(ValueError):
    """A child collection process could not be started safely."""


class AttemptCommitIndeterminate(AttemptCommandError):
    """A visible child commit could not be confirmed durable and verified."""


def _nonneg_int(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def read_sealed_attempt_task(workspace: Path) -> Task:
    """Read task metadata from an identity-bound, fully verified collection."""
    try:
        with VerifiedWorkspaceReader.open(
            str(workspace), allowed_artifacts=COLLECTION_ARTIFACTS
        ) as reader:
            value = strict_json_loads(reader.read("task.json").payload.decode("utf-8"))
            reader.verify_unchanged()
    except (
        WorkspaceError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ):
        return {}
    return value if isinstance(value, dict) else {}


def attempt_succeeded(task: Task) -> bool:
    coverage = task.get("collection_coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    return bool(
        task.get("task_status") == "COMPLETED"
        and coverage.get("is_exhaustive") is True
    )


def default_task_score(task: Task, attempt: int) -> tuple[int, int, int, int]:
    """Prefer evidence count, then usable status, then exhaustive coverage."""
    coverage = task.get("collection_coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    return (
        _nonneg_int(task.get("collected_count")),
        {"COMPLETED": 2, "PARTIAL": 1}.get(task.get("task_status"), 0),  # type: ignore[arg-type]
        int(coverage.get("is_exhaustive") is True),
        -attempt,
    )


def _safe_optional_enum(value: object, allowed: frozenset[str]) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) and value in allowed else LABEL_UNKNOWN


def to_retry_result(
    result: AttemptRunResult, *, include_diagnostic: bool = False
) -> RetryResult | DiagnosticRetryResult:
    task = result.selected_task
    stop = None if result.success else _safe_optional_enum(task.get("stop_reason"), STOP_REASONS)
    status = "COMPLETED" if result.success else _safe_optional_enum(task.get("task_status"), TASK_STATUSES)
    if include_diagnostic:
        diag = None if result.success else safe_diagnostic_code(task.get("diagnostic_code"))
        return DiagnosticRetryResult(
            result.success, result.attempt_count, result.selected_workspace, stop, diag, status
        )
    return RetryResult(
        result.success, result.attempt_count, result.selected_workspace, stop, status
    )


def log_attempt_summary(
    attempt: int,
    max_attempts: int,
    workspace: Path,
    task: Task,
    *,
    include_collected_count: bool = False,
) -> None:
    coverage = task.get("collection_coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    status_label = safe_task_status_label(task.get("task_status"))
    if status_label == LABEL_MISSING:
        status_label = "INVALID"
    stop_label = safe_stop_reason_label(task.get("stop_reason"))
    diag_label = safe_diagnostic_code(task.get("diagnostic_code")) or "null"
    code = safe_platform_response_code(task.get("platform_response_code"))
    line = (
        f"attempt={attempt}/{max_attempts} workspace={workspace} "
        f"task_status={status_label} "
        f"stop_reason={stop_label} "
        f"diagnostic_code={diag_label} "
        f"platform_response_code={code if code is not None else 'null'} "
        f"is_exhaustive={str(coverage.get('is_exhaustive') is True).lower()}"
    )
    if include_collected_count:
        line += f" collected_count={_nonneg_int(task.get('collected_count'))}"
    print(line)


def build_complete_collect_command(
    script: Path,
    url: str,
    workspace: Path,
    *,
    max_items: int,
    extra_budget_args: Sequence[str] = (),
    date_from: str | None = None,
    date_to: str | None = None,
    analysis_goal: str | None = None,
    include_comments: bool = False,
    extra_tail_args: Sequence[str] = (),
) -> list[str]:
    cmd = [
        sys.executable, str(script), url, "--all", "--max-items", str(max_items),
        *extra_budget_args, "--out", str(workspace),
    ]
    for flag, val in (
        ("--date-from", date_from),
        ("--date-to", date_to),
        ("--analysis-goal", analysis_goal),
    ):
        if val is not None:
            cmd.extend([flag, val])
    if include_comments:
        cmd.append("--comments")
    cmd.extend(extra_tail_args)
    return cmd


def add_common_complete_arguments(
    parser: argparse.ArgumentParser, *, url_help: str
) -> None:
    parser.add_argument("url", help=url_help)
    parser.add_argument("--out-prefix", required=True, type=Path)
    parser.add_argument("--max-items", type=int, default=PUBLIC_ALL_DEFAULT_MAX_ITEMS)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--date-from", default=None)
    parser.add_argument("--date-to", default=None)
    parser.add_argument("--analysis-goal", default=None)
    parser.add_argument("--comments", action="store_true")


def report_complete_cli_result(
    invoke: Callable[[], RetryResult | DiagnosticRetryResult],
    *,
    include_diagnostic: bool = False,
) -> int:
    try:
        result = invoke()
    except AttemptCommitIndeterminate as exc:
        print(f"[INDETERMINATE] {exc}", file=sys.stderr)
        return 4
    except ValueError as exc:
        print(f"[FAILED] {exc}", file=sys.stderr)
        return 2
    if result.success:
        print(f"[OK] selected_workspace={result.selected_workspace}")
        return 0
    diag = (
        f" diagnostic_code={safe_diagnostic_code(getattr(result, 'diagnostic_code', None)) or 'null'}"
        if include_diagnostic
        else ""
    )
    if result.task_status == "PARTIAL":
        stop_label = safe_stop_reason_label(result.stop_reason)
        print(
            f"[PARTIAL] selected_workspace={result.selected_workspace} "
            f"task_status=PARTIAL stop_reason={stop_label}{diag}"
        )
        return 0
    status_label = safe_task_status_label(result.task_status)
    if status_label == LABEL_MISSING:
        status_label = "INVALID"
    stop_label = safe_stop_reason_label(result.stop_reason)
    if stop_label == LABEL_MISSING:
        stop_label = "INVALID"
    print(
        f"[FAILED] selected_workspace={result.selected_workspace} "
        f"task_status={status_label} "
        f"stop_reason={stop_label}{diag}",
        file=sys.stderr,
    )
    return 3


def run_bounded_attempts(
    *,
    output_prefix: Path,
    max_attempts: int,
    build_command: CommandBuilder,
    is_success: TaskPolicy,
    is_retryable: TaskPolicy,
    run_command: Callable[[list[str]], int] | None = None,
    sleep_fn: Callable[[int], None] = time.sleep,
    score_task: TaskScore = default_task_score,
    observe_attempt: AttemptObserver | None = None,
) -> AttemptRunResult:
    """Run at most three fresh attempts without changing platform identity."""
    if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
        raise ValueError("max_attempts must be an integer from 1 to 3")
    try:
        ensure_container(str(output_prefix.parent))
    except WorkspaceError as exc:
        raise ValueError("output prefix parent is unsafe or unavailable") from exc

    runner = run_command or (lambda command: subprocess.run(command).returncode)
    selected = output_prefix.with_name(f"{output_prefix.name}-attempt-1")
    selected_task: Task = {}
    selected_score = (-1, -1, -1, -1)

    for attempt in range(1, max_attempts + 1):
        workspace = output_prefix.with_name(f"{output_prefix.name}-attempt-{attempt}")
        if workspace.exists():
            raise ValueError(f"attempt workspace already exists: {workspace}")
        try:
            returncode = runner(build_command(workspace))
        except OSError as exc:
            raise AttemptCommandError("collection attempt command could not start") from exc
        if returncode == 4:
            raise AttemptCommitIndeterminate(
                "collection commit is indeterminate; preserve the attempt workspace and verify it before retrying"
            )
        task = read_sealed_attempt_task(workspace) if returncode in (0, 3) else {}
        if returncode != 0 and is_success(task):
            task = {}
        score = score_task(task, attempt)
        if score > selected_score:
            selected, selected_task, selected_score = workspace, task, score
        if observe_attempt is not None:
            observe_attempt(attempt, max_attempts, workspace, task)
        if is_success(task):
            return AttemptRunResult(True, attempt, workspace, task)
        if not is_retryable(task) or attempt >= max_attempts:
            return AttemptRunResult(False, attempt, selected, selected_task)
        sleep_fn(BACKOFF_SECONDS[attempt - 1])

    raise AssertionError("bounded retry loop must return")
