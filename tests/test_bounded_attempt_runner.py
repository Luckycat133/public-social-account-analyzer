"""Shared immutable-attempt orchestration contracts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest


def _write_task(
    workspace: Path,
    *,
    status: str,
    reason: str | None,
    exhaustive: bool,
    collected_count: int,
) -> None:
    from immutable_workspace import ImmutableWorkspace

    reservation = ImmutableWorkspace.reserve(str(workspace), allowed_artifacts={"task.json"})
    try:
        with reservation.open_text("task.json") as handle:
            json.dump({
                'task_status': status,
                'stop_reason': reason,
                'collected_count': collected_count,
                'collection_coverage': {'is_exhaustive': exhaustive},
            }, handle)
        reservation.commit()
    finally:
        reservation.close()


def test_shared_runner_retries_only_policy_approved_results_and_keeps_best_evidence(
    tmp_path,
):
    from bounded_attempt_runner import run_bounded_attempts

    waits: list[int] = []
    calls: list[Path] = []

    def run_command(command: list[str]) -> int:
        workspace = Path(command[-1])
        calls.append(workspace)
        if len(calls) == 1:
            _write_task(
                workspace,
                status="PARTIAL",
                reason="ACCESS_RESTRICTED",
                exhaustive=False,
                collected_count=12,
            )
        else:
            _write_task(
                workspace,
                status="FAILED",
                reason="LOGIN_REQUIRED",
                exhaustive=False,
                collected_count=0,
            )
        return 3

    result = run_bounded_attempts(
        output_prefix=tmp_path / "account",
        max_attempts=3,
        build_command=lambda workspace: ["collector", str(workspace)],
        is_success=lambda task: task.get("task_status") == "COMPLETED",
        is_retryable=lambda task: task.get("stop_reason") == "ACCESS_RESTRICTED",
        run_command=run_command,
        sleep_fn=waits.append,
    )

    assert [path.name for path in calls] == ["account-attempt-1", "account-attempt-2"]
    assert waits == [30]
    assert result.success is False
    assert result.attempt_count == 2
    assert result.selected_workspace == tmp_path / "account-attempt-1"
    assert result.selected_task["collected_count"] == 12


def test_shared_runner_ignores_unsealed_attempt_metadata(tmp_path):
    from bounded_attempt_runner import run_bounded_attempts

    def run_command(command: list[str]) -> int:
        workspace = Path(command[-1])
        workspace.mkdir()
        (workspace / "task.json").write_text(
            '{"task_status":"COMPLETED"}', encoding="utf-8"
        )
        return 0

    result = run_bounded_attempts(
        output_prefix=tmp_path / "account",
        max_attempts=1,
        build_command=lambda workspace: ["collector", str(workspace)],
        is_success=lambda task: task.get("task_status") == "COMPLETED",
        is_retryable=lambda task: False,
        run_command=run_command,
        sleep_fn=lambda _seconds: None,
    )

    assert result.success is False
    assert result.selected_task == {}


def test_shared_runner_reports_command_start_failures_without_command_details(tmp_path):
    from bounded_attempt_runner import AttemptCommandError, run_bounded_attempts

    def unavailable(_command: list[str]) -> int:
        raise OSError("/private/secret/collector is unavailable")

    with pytest.raises(AttemptCommandError) as exc_info:
        run_bounded_attempts(
            output_prefix=tmp_path / "account",
            max_attempts=1,
            build_command=lambda workspace: ["collector", str(workspace)],
            is_success=lambda _task: False,
            is_retryable=lambda _task: False,
            run_command=unavailable,
            sleep_fn=lambda _seconds: None,
        )

    assert "secret" not in str(exc_info.value)


@pytest.mark.parametrize("corruption", ["marker-only", "task-bytes", "extra-artifact", "symlink"])
def test_shared_runner_rejects_unverified_completed_attempts(tmp_path, corruption):
    from bounded_attempt_runner import run_bounded_attempts

    def child(command):
        target = Path(command[-1])
        _write_task(target, status="COMPLETED", reason=None, exhaustive=True, collected_count=3)
        if corruption == "marker-only":
            (target / "manifest.json").unlink()
        elif corruption == "task-bytes":
            original = (target / "task.json").read_text()
            (target / "task.json").write_text(original.replace('"collected_count": 3', '"collected_count": 9'))
        elif corruption == "extra-artifact":
            (target / "unexpected.txt").write_text("unsealed evidence")
        else:
            original = (target / "task.json").read_bytes()
            other = tmp_path / "other.json"
            other.write_bytes(original)
            (target / "task.json").unlink()
            (target / "task.json").symlink_to(other)
        return 0

    result = run_bounded_attempts(output_prefix=tmp_path / "account", max_attempts=1,
        build_command=lambda target: ["fixture", str(target)],
        is_success=lambda task: task.get("task_status") == "COMPLETED",
        is_retryable=lambda _task: False, run_command=child)
    assert result.success is False
    assert result.selected_task == {}


def test_shared_runner_does_not_upgrade_indeterminate_child_commit(tmp_path):
    from bounded_attempt_runner import AttemptCommandError, run_bounded_attempts

    def child(command):
        _write_task(Path(command[-1]), status="COMPLETED", reason=None, exhaustive=True, collected_count=3)
        return 4

    with pytest.raises(AttemptCommandError, match="indeterminate"):
        run_bounded_attempts(output_prefix=tmp_path / "account", max_attempts=1,
            build_command=lambda target: ["fixture", str(target)],
            is_success=lambda task: task.get("task_status") == "COMPLETED",
            is_retryable=lambda _task: False, run_command=child)


@pytest.mark.parametrize("module_name,url", [
    ("collect_bilibili_complete", "https://space.bilibili.com/123"),
    ("collect_douyin_complete", "https://www.douyin.com/user/example"),
])
def test_platform_cli_preserves_indeterminate_exit(tmp_path, monkeypatch, capsys, module_name, url):
    import importlib
    from types import SimpleNamespace
    import bounded_attempt_runner

    def child(command):
        target = Path(command[command.index("--out") + 1])
        _write_task(target, status="COMPLETED", reason=None, exhaustive=True, collected_count=3)
        return SimpleNamespace(returncode=4)

    monkeypatch.setattr(bounded_attempt_runner.subprocess, "run", child)
    wrapper = importlib.import_module(module_name)
    assert wrapper.main([url, "--out-prefix", str(tmp_path / "account")]) == 4
    output = capsys.readouterr()
    assert "[INDETERMINATE]" in output.err
    assert "[OK]" not in output.out


@pytest.mark.parametrize("returncode", [-9, 1, 2, 3])
def test_failed_child_cannot_report_completed_from_leftover_metadata(tmp_path, returncode):
    from bounded_attempt_runner import run_bounded_attempts

    def child(command):
        _write_task(Path(command[-1]), status="COMPLETED", reason=None, exhaustive=True, collected_count=3)
        return returncode

    result = run_bounded_attempts(output_prefix=tmp_path / "account", max_attempts=1,
        build_command=lambda target: ["fixture", str(target)],
        is_success=lambda task: task.get("task_status") == "COMPLETED",
        is_retryable=lambda _task: False, run_command=child)
    assert result.success is False
    assert result.selected_task == {}
