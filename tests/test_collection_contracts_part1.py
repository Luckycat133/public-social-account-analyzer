"""Collection CLI, budget, and workspace boundary contracts."""

from __future__ import annotations

import json

import hashlib

import os

import csv

import subprocess

import sys

from datetime import datetime

from pathlib import Path

import pytest

import collect

import collect_douyin_authorized as authorized

import immutable_workspace as immutable

from collectors import _constants

from collectors.base import BaseCollector

DOUYIN_URL = "https://www.douyin.com/user/example"

BILIBILI_URL = "https://space.bilibili.com/123"

REPO_ROOT = Path(__file__).resolve().parent.parent

class RecordingDouyinAdapter(BaseCollector):
    platform = "douyin"

    def __init__(self) -> None:
        self.network_calls: list[tuple] = []
        self.all_request: dict | None = None

    def supports(self, url):
        return True

    def check_access(self, url):
        self.network_calls.append(("check_access", url))
        return {"accessible": True}

    def collect_profile(self, url):
        self.network_calls.append(("collect_profile", url))
        return {"platform": "douyin", "field_visibility": {}}

    def collect_post_list(self, url, limit=30, date_range=None):
        self.network_calls.append(("collect_post_list", url, limit, date_range))
        return [self._post()]

    def collect_all_post_list(
        self,
        url,
        date_range=None,
        max_items=10_000,
        max_seconds=1_800.0,
        max_scrolls=2_000,
    ):
        self.network_calls.append(("collect_all_post_list", url))
        self.all_request = {
            "max_items": max_items,
            "max_seconds": max_seconds,
            "max_scrolls": max_scrolls,
        }
        return [self._post()]

    def get_collection_coverage(self):
        return {
            "requested_all": True,
            "is_exhaustive": True,
            "terminal_page_observed": True,
            "observed_page_count": 1,
            "observed_post_count": 1,
            "stop_condition": "terminal_page",
            "max_items": (self.all_request or {}).get("max_items"),
        }

    def collect_post_detail(self, post_url):
        return {}

    @staticmethod
    def _post():
        return {
            "platform": "douyin",
            "post_id": "7001",
            "post_url": "https://www.douyin.com/video/7001",
            "source_url": "https://www.douyin.com/video/7001",
            "collection_status": "SUCCESS",
        }

class RecordingBilibiliAdapter(BaseCollector):
    platform = "bilibili"

    def __init__(self) -> None:
        self.network_calls: list[tuple] = []

    def supports(self, url):
        return True

    def check_access(self, url):
        self.network_calls.append(("check_access", url))
        return {"accessible": True}

    def collect_profile(self, url):
        self.network_calls.append(("collect_profile", url))
        return {"platform": "bilibili", "field_visibility": {}}

    def collect_post_list(self, url, limit=30, date_range=None):
        self.network_calls.append(("collect_post_list", url, limit, date_range))
        return [{
            "platform": "bilibili",
            "post_id": "BV1Contract",
            "bvid": "BV1Contract",
            "post_url": "https://www.bilibili.com/video/BV1Contract",
            "source_url": "https://www.bilibili.com/video/BV1Contract",
            "collection_status": "SUCCESS",
        }]

    def collect_post_detail(self, post_url):
        return {}

class CompleteBilibiliAdapter(RecordingBilibiliAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.all_request: dict | None = None

    def collect_all_post_list(
        self,
        url,
        date_range=None,
        max_items=100,
        max_seconds=1_800.0,
        max_scrolls=2_000,
    ):
        self.all_request = {
            "max_items": max_items,
            "max_seconds": max_seconds,
            "max_scrolls": max_scrolls,
        }
        return self.collect_post_list(url, limit=max_items, date_range=date_range)

    def get_collection_coverage(self):
        return {
            "requested_all": True,
            "terminal_page_observed": True,
            "observed_page_count": 5,
            "observed_post_count": 1,
            "stop_condition": "terminal_page",
            "is_exhaustive": True,
            "max_items": (self.all_request or {}).get("max_items"),
        }

def _must_not_run(*args, **kwargs):
    pytest.fail("run must not be called for an argparse contract error")

def _must_not_load_adapters(*args, **kwargs):
    pytest.fail("adapter loading must not happen before argument validation")

def test_shared_public_budget_defaults_and_hard_caps_are_exact():
    assert _constants.PUBLIC_ALL_DEFAULT_MAX_ITEMS == 10_000
    assert _constants.PUBLIC_ALL_DEFAULT_MAX_SECONDS == 1_800.0
    assert _constants.PUBLIC_ALL_DEFAULT_MAX_SCROLLS == 2_000
    assert _constants.PUBLIC_ALL_HARD_MAX_ITEMS == 50_000
    assert _constants.PUBLIC_ALL_HARD_MAX_SECONDS == 14_400.0
    assert _constants.PUBLIC_ALL_HARD_MAX_SCROLLS == 20_000

def test_all_accepts_exact_hard_caps_and_persists_one_effective_item_budget(
    monkeypatch, tmp_path
):
    adapter = RecordingDouyinAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    rc = collect.run(
        DOUYIN_URL,
        out_dir=str(out),
        collect_all=True,
        max_items=50_000,
        max_seconds=14_400.0,
        max_scrolls=20_000,
    )

    assert rc == 0
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert adapter.all_request == {
        "max_items": 50_000,
        "max_seconds": 14_400.0,
        "max_scrolls": 20_000,
    }
    assert task["requested_limit"] == 50_000
    assert task["collection_coverage"]["max_items"] == 50_000

def test_bilibili_all_uses_bounded_complete_budget_and_accepts_terminal_evidence(
    monkeypatch, tmp_path
):
    adapter = CompleteBilibiliAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "bilibili-all"

    rc = collect.run(BILIBILI_URL, out_dir=str(out), collect_all=True)

    assert rc == 0
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert adapter.all_request["max_items"] == 10_000
    assert task["requested_limit"] == 10_000
    assert task["collection_coverage"]["requested_all"] is True
    assert task["collection_coverage"]["terminal_page_observed"] is True
    assert task["collection_coverage"]["is_exhaustive"] is True
    assert task["skill_release"] == (REPO_ROOT / "skill/VERSION").read_text(
        encoding="utf-8"
    ).strip()
    assert len(task["skill_contract_sha256"]) == 64

def test_all_access_failure_still_persists_the_accepted_item_budget(
    monkeypatch, tmp_path
):
    class RestrictedAdapter(RecordingDouyinAdapter):
        def check_access(self, url):
            self.network_calls.append(("check_access", url))
            return {"accessible": False, "stop_reason": "ACCESS_RESTRICTED"}

    adapter = RestrictedAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(DOUYIN_URL, out_dir=str(out), collect_all=True) == 3

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["requested_limit"] == 10_000
    assert task["collection_coverage"]["requested_all"] is True
    assert task["collection_coverage"]["max_items"] == 10_000
    assert adapter.all_request is None

def test_all_collection_failure_cannot_drop_the_accepted_item_budget(
    monkeypatch, tmp_path
):
    from collectors.douyin import DouyinError

    class FailedAdapter(RecordingDouyinAdapter):
        def collect_all_post_list(self, url, **kwargs):
            self.all_request = dict(kwargs)
            raise DouyinError("PARSER_FAILED", "bounded failure")

        def get_collection_coverage(self):
            return {}

    adapter = FailedAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        DOUYIN_URL,
        out_dir=str(out),
        collect_all=True,
        max_items=50_000,
    ) == 3

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["requested_limit"] == 50_000
    assert task["collection_coverage"]["requested_all"] is True
    assert task["collection_coverage"]["max_items"] == 50_000
    assert adapter.all_request["max_items"] == 50_000

@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_items": 0},
        {"max_items": -1},
        {"max_items": 50_001},
        {"max_items": 1.5},
        {"max_seconds": 0},
        {"max_seconds": -1},
        {"max_seconds": float("nan")},
        {"max_seconds": float("inf")},
        {"max_seconds": 14_400.1},
        {"max_scrolls": 0},
        {"max_scrolls": -1},
        {"max_scrolls": 20_001},
        {"max_scrolls": 1.5},
    ],
)
def test_direct_run_rejects_invalid_all_budgets_before_adapters_or_output(
    monkeypatch, tmp_path, kwargs
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    out = tmp_path / "task"

    assert collect.run(
        DOUYIN_URL,
        out_dir=str(out),
        collect_all=True,
        **kwargs,
    ) == 2
    assert not out.exists()

@pytest.mark.parametrize("limit", [0, -1, 101, 1.5, True])
def test_direct_run_rejects_invalid_limited_limits_before_adapters_or_output(
    monkeypatch, tmp_path, limit
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    out = tmp_path / "task"

    assert collect.run(BILIBILI_URL, limit=limit, out_dir=str(out)) == 2
    assert not out.exists()

def test_direct_run_rejects_nondefault_limit_with_all_before_adapters(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)

    assert collect.run(
        DOUYIN_URL,
        limit=31,
        out_dir=str(tmp_path / "task"),
        collect_all=True,
    ) == 2

def test_direct_run_rejects_since_without_resume_before_adapters_or_output(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    out = tmp_path / "task"

    assert collect.run(BILIBILI_URL, out_dir=str(out), since="2026-07-01") == 2
    assert not out.exists()

def test_direct_run_rejects_resume_out_without_resume_before_any_mutation(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    out = tmp_path / "task"

    assert collect.run(
        BILIBILI_URL, resume_out=str(out)
    ) == 2
    assert not out.exists()

def test_resume_rejects_same_source_and_destination_before_adapters(
    monkeypatch, tmp_path
):
    old = tmp_path / "old"
    (old / "source").mkdir(parents=True)
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)

    assert collect.run(
        BILIBILI_URL,
        out_dir=str(old),
        resume=True,
        resume_out=str(old),
    ) == 2
    assert list(old.iterdir()) == [old / "source"]

def test_resume_rejects_occupied_explicit_destination_before_adapters(
    monkeypatch, tmp_path
):
    old = tmp_path / "old"
    (old / "source").mkdir(parents=True)
    destination = tmp_path / "destination"
    destination.mkdir()
    marker = destination / "keep.bin"
    marker.write_bytes(b"keep\x00bytes")
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)

    assert collect.run(
        BILIBILI_URL,
        out_dir=str(old),
        resume=True,
        resume_out=str(destination),
    ) == 2
    assert marker.read_bytes() == b"keep\x00bytes"

def test_direct_run_rejects_invalid_since_before_adapters_or_workspace_mutation(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    out = tmp_path / "resume-target"
    out.mkdir()

    assert collect.run(
        BILIBILI_URL,
        out_dir=str(out),
        resume=True,
        since="not-a-date",
    ) == 2
    assert list(out.iterdir()) == []

def test_direct_run_rejects_custom_all_budget_without_all_before_adapters(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)

    assert collect.run(
        BILIBILI_URL,
        out_dir=str(tmp_path / "task"),
        max_items=10_000,
    ) == 2

def test_all_and_explicit_limit_are_mutually_exclusive_at_cli(monkeypatch):
    monkeypatch.setattr(collect, "run", _must_not_run)
    monkeypatch.setattr(
        "sys.argv", ["collect.py", DOUYIN_URL, "--all", "--limit", "30"]
    )

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2

@pytest.mark.parametrize(
    ("extra_args", "expected_all"),
    [
        ([], True),
        (["--date-from", "2026-07-01"], True),
        (["--limit", "12"], False),
    ],
)
def test_cli_defaults_to_complete_collection_unless_limit_is_explicit(
    monkeypatch, extra_args, expected_all
):
    """A vague account-analysis request must not silently become latest-30."""
    captured = {}

    def fake_run(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(collect, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["collect.py", DOUYIN_URL, *extra_args])

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 0
    assert captured["kwargs"]["collect_all"] is expected_all
    assert captured["args"][1] == (12 if "--limit" in extra_args else 30)

@pytest.mark.parametrize(
    "profile_url",
    [
        "https://weibo.com/u/123456",
        "https://www.xiaohongshu.com/user/profile/5f2a1b3c4d5e6f708192a3b4",
    ],
)
def test_cli_uses_bounded_default_for_platforms_without_complete_collection(
    monkeypatch, profile_url
):
    captured = {}

    def fake_run(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(collect, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["collect.py", profile_url])

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 0
    assert captured["args"][1] == 30
    assert captured["kwargs"]["collect_all"] is False

@pytest.mark.parametrize(
    "profile_url",
    [
        "https://weibo.com/u/123456",
        "https://www.xiaohongshu.com/user/profile/5f2a1b3c4d5e6f708192a3b4",
    ],
)
def test_cli_preserves_explicit_all_for_capability_error(monkeypatch, profile_url):
    captured = {}

    def fake_run(*args, **kwargs):
        captured.update(kwargs)
        return 2

    monkeypatch.setattr(collect, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["collect.py", profile_url, "--all"])

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2
    assert captured["collect_all"] is True

@pytest.mark.parametrize("value", ["0", "-1", "101"])
def test_limited_cli_rejects_out_of_range_limit_without_clamping(
    monkeypatch, value
):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    monkeypatch.setattr("sys.argv", ["collect.py", BILIBILI_URL, "--limit", value])

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2

def test_since_requires_resume_at_cli(monkeypatch):
    monkeypatch.setattr(collect, "run", _must_not_run)
    monkeypatch.setattr(
        "sys.argv", ["collect.py", BILIBILI_URL, "--since", "2026-07-01"]
    )

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2

def test_resume_out_requires_resume_at_cli(monkeypatch):
    monkeypatch.setattr(collect, "run", _must_not_run)
    monkeypatch.setattr(
        "sys.argv",
        ["collect.py", BILIBILI_URL, "--resume-out", "new-task"],
    )

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2

@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--max-items", "10000"),
        ("--max-seconds", "1800"),
        ("--max-scrolls", "2000"),
    ],
)
def test_custom_all_budget_requires_all_at_cli(monkeypatch, flag, value):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    monkeypatch.setattr(
        "sys.argv",
        ["collect.py", BILIBILI_URL, "--limit", "30", flag, value],
    )

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2

@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--max-items", "50001"),
        ("--max-seconds", "14400.1"),
        ("--max-seconds", "inf"),
        ("--max-scrolls", "20001"),
    ],
)
def test_all_cli_rejects_values_above_hard_caps(monkeypatch, flag, value):
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)
    monkeypatch.setattr(
        "sys.argv", ["collect.py", DOUYIN_URL, "--all", flag, value]
    )

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2

def test_enrich_details_rejects_non_douyin_before_network_or_output(
    monkeypatch, tmp_path
):
    adapter = RecordingBilibiliAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        BILIBILI_URL,
        out_dir=str(out),
        enrich_details=True,
    ) == 2
    assert adapter.network_calls == []
    assert not out.exists()

def test_new_public_task_rejects_nonempty_explicit_output_before_adapters(
    monkeypatch, tmp_path
):
    out = tmp_path / "task"
    out.mkdir()
    marker = out / "keep.bin"
    marker.write_bytes(b"keep\x00this")
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)

    assert collect.run(BILIBILI_URL, out_dir=str(out)) == 2
    assert marker.read_bytes() == b"keep\x00this"
    assert [path.name for path in out.iterdir()] == ["keep.bin"]

def test_new_public_task_rejects_empty_explicit_output_before_adapters(
    monkeypatch, tmp_path
):
    out = tmp_path / "task"
    out.mkdir()
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)

    assert collect.run(BILIBILI_URL, out_dir=str(out)) == 2
    assert out.is_dir()
    assert list(out.iterdir()) == []

def test_resume_requires_existing_source_without_adapter_or_mutation(
    monkeypatch, tmp_path
):
    out = tmp_path / "task"
    out.mkdir()
    monkeypatch.setattr(collect, "_load_adapters", _must_not_load_adapters)

    assert collect.run(BILIBILI_URL, out_dir=str(out), resume=True) == 2
    assert out.is_dir()
    assert list(out.iterdir()) == []

def test_public_leaf_conflict_is_create_only_and_preserves_concurrent_bytes(
    monkeypatch, tmp_path
):
    out = tmp_path / "task"
    concurrent_bytes = b"concurrent profile\x00must-survive"

    class ConflictingAdapter(RecordingBilibiliAdapter):
        def collect_profile(self, url):
            (out / "source" / "profile.json").write_bytes(concurrent_bytes)
            return super().collect_profile(url)

    monkeypatch.setattr(collect, "_load_adapters", lambda: [ConflictingAdapter()])

    assert collect.run(BILIBILI_URL, out_dir=str(out)) == 2
    assert (out / "source" / "profile.json").read_bytes() == concurrent_bytes
    assert not (out / ".complete").exists()

def test_public_workspace_swap_preserves_replacement_and_leaves_it_uncommitted(
    monkeypatch, tmp_path
):
    out = tmp_path / "task"
    displaced = tmp_path / "displaced-task"
    replacement_bytes = b"replacement\x00must-survive"

    class SwappingAdapter(RecordingBilibiliAdapter):
        def collect_profile(self, url):
            out.rename(displaced)
            out.mkdir()
            (out / "replacement.bin").write_bytes(replacement_bytes)
            return super().collect_profile(url)

    monkeypatch.setattr(collect, "_load_adapters", lambda: [SwappingAdapter()])

    assert collect.run(BILIBILI_URL, out_dir=str(out)) == 2
    assert (out / "replacement.bin").read_bytes() == replacement_bytes
    assert not (out / ".complete").exists()
    assert not (displaced / ".complete").exists()
