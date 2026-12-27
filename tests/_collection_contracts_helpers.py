"""Shared fixtures, constants, and adapter helpers for collection contract tests."""

from __future__ import annotations

from pathlib import Path
import pytest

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


def _must_not_run(*args, **kwargs):
    pytest.fail("run must not be called for an argparse contract error")


def _must_not_load_adapters(*args, **kwargs):
    pytest.fail("adapter loading must not happen before argument validation")
