"""Shared fixtures, constants, and evidence helpers for index snapshot tests."""

from __future__ import annotations

import json
import immutable_workspace as immutable

PROFILE_ID = "MS4wLjABAAAAexample-sec-uid"
PROFILE_URL = f"https://www.douyin.com/user/{PROFILE_ID}"
OBSERVED_AT = "2026-07-24T18:07:51+08:00"


def _account(name="大漠叔叔"):
    return {
        "account_id": PROFILE_ID,
        "account_name": name,
        "bio": None,
        "verified": None,
        "followers": None,
        "post_count": None,
        "platform_metrics": {"douyin_id": "damashushu"},
    }


def _jingxuan_evidence():
    return {
        "schema_version": 1,
        "platform": "douyin",
        "profile_url": PROFILE_URL,
        "account": _account(),
        "source_kind": "douyin_jingxuan",
        "source_url": "https://jingxuan.douyin.com/m/video/7646317821839805739",
        "observed_at": OBSERVED_AT,
        "snapshot_crawled_at": "2026-07-18",
        "upstream_stop_reason": "LOGIN_REQUIRED",
        "posts": [
            {
                "post_id": "7646317821839805739",
                "post_url": "https://jingxuan.douyin.com/m/video/7646317821839805739",
                "author_name": "大漠叔叔",
                "title": "去海边看看",
                "published_at": "2026-07-18",
                "duration_seconds": 61,
                "likes": None,
                "comments": None,
                "favorites": None,
                "shares": None,
            },
            {
                "post_id": "7642203176673873203",
                "post_url": "https://jingxuan.douyin.com/m/video/7642203176673873203",
                "author_name": "大漠叔叔",
                "title": "第二条公开作品",
                "published_at": "2026-07-07T12:00:00+08:00",
                "duration_seconds": 42,
                "likes": 123,
                "comments": None,
                "favorites": None,
                "shares": None,
            },
        ],
    }


def _search_evidence():
    account = _account("中国政府网")
    account["platform_metrics"] = {
        "douyin_id": "zgzfw",
        "total_likes": 73_000_000,
    }
    return {
        "schema_version": 1,
        "platform": "douyin",
        "profile_url": PROFILE_URL,
        "account": account,
        "source_kind": "douyin_search_index",
        "source_url": PROFILE_URL,
        "observed_at": OBSERVED_AT,
        "snapshot_crawled_at": None,
        "snapshot_age_label": "约 6 个月前",
        "upstream_stop_reason": "LOGIN_REQUIRED",
        "posts": [
            {
                "post_id": None,
                "post_url": None,
                "author_name": "中国政府网",
                "title": "2026年高考全国统考于6月7日开始举行",
                "published_at": None,
                "duration_seconds": None,
                "likes": 523,
                "comments": None,
                "favorites": None,
                "shares": None,
            },
            {
                "post_id": None,
                "post_url": None,
                "author_name": "中国政府网",
                "title": "今年首批超长期特别国债支持设备更新资金下达",
                "published_at": None,
                "duration_seconds": None,
                "likes": 311,
                "comments": None,
                "favorites": None,
                "shares": None,
            },
        ],
    }


def _sealed_profile_collection(tmp_path, *, profile=None, task=None):
    target = tmp_path / "direct-profile"
    direct_profile = {
        "platform": "douyin",
        "account_id": "zgzfw-current",
        "account_name": "中国政府网（当前）",
        "profile_url": PROFILE_URL,
        "bio": "当前公开简介",
        "verified": True,
        "followers": 12_345_678,
        "post_count": 8_765,
        "level": None,
        "platform_metrics": {
            "sec_uid": PROFILE_ID,
            "unique_id": "zgzfw-current",
            "total_likes": 88_000_000,
        },
        "collected_at": "2026-07-25T09:00:00+08:00",
        "field_visibility": {
            "account_id": "visible",
            "account_name": "visible",
            "bio": "visible",
            "verified": "visible",
            "followers": "visible",
            "post_count": "visible",
        },
    }
    direct_profile.update(profile or {})
    direct_task = {
        "task_id": "douyin-direct-profile-task",
        "platform": "douyin",
        "profile_url": PROFILE_URL,
        "task_status": "FAILED",
        "stop_reason": "LOGIN_REQUIRED",
        "collected_count": 0,
    }
    direct_task.update(task or {})
    artifacts = {
        "source/profile.json": json.dumps(direct_profile, ensure_ascii=False),
        "source/posts.jsonl": "",
        "task.json": json.dumps(direct_task, ensure_ascii=False),
        "collection-report.md": "# direct profile\n",
    }
    reservation = immutable.ImmutableWorkspace.reserve(
        str(target),
        allowed_artifacts=frozenset(
            {
                "source/profile.json",
                "source/posts.jsonl",
                "source/comments.jsonl",
                "normalized-posts.csv",
                "task.json",
                "collection-report.md",
            }
        ),
    )
    try:
        for relative, payload in artifacts.items():
            with reservation.open_text(relative) as handle:
                handle.write(payload)
        digest = reservation.commit()
    finally:
        reservation.close()
    return target, digest
