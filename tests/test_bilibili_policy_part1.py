"""Offline policy tests for Bilibili protection and transport handling."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path
import pytest
from collectors.bilibili import (
    BilibiliCollector,
    BilibiliError,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_ACCESS_RESTRICTED,
    STOP_LOGIN,
    STOP_NO_PUBLIC_CONTENT,
    STOP_PARSER_FAILED,
    STOP_VERIFICATION,
    Session,
)


def test_bilibili_collector_uses_authorized_cookie_records_only_in_its_session():
    records = (
        {
            "name": "SESSDATA",
            "value": "session-secret",
            "domain": ".bilibili.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
        },
    )

    collector = BilibiliCollector(cookie_records=records)

    assert collector._new_session().cookies == {"SESSDATA": "session-secret"}


def test_complete_collection_reaches_terminal_before_applying_date_window(
    monkeypatch,
):
    collector = BilibiliCollector()
    calls = []

    def collect_posts(url, limit, date_range=None, *, _complete_mode=False):
        calls.append((url, limit, date_range))
        assert _complete_mode is True
        collector._collection_coverage = {
            "terminal_page_observed": True,
            "dynamic_status": "OBSERVED",
            "dynamic_terminal_page_observed": True,
            "observed_page_count": 2,
            "stop_condition": "terminal_page",
        }
        return [
            {"post_id": "old", "published_at": "2025-01-01T00:00:00+08:00"},
            {"post_id": "hit", "published_at": "2026-03-01T00:00:00+08:00"},
        ]

    monkeypatch.setattr(collector, "collect_post_list", collect_posts)

    posts = collector.collect_all_post_list(
        "https://space.bilibili.com/123",
        date_range=(
            "2026-01-01T00:00:00+08:00",
            "2026-06-30T23:59:59+08:00",
        ),
    )

    assert calls == [("https://space.bilibili.com/123", 10_000, None)]
    assert [post["post_id"] for post in posts] == ["hit"]
    assert collector.get_collection_coverage()["observed_post_count"] == 2
    assert collector.get_collection_coverage()["range_match_count"] == 1
    assert collector.get_collection_coverage()["is_exhaustive"] is True


def test_complete_collection_accepts_more_than_limited_mode_ceiling(monkeypatch):
    collector = BilibiliCollector()

    class CompleteSession:
        _buvid_established = True

        def ensure_buvid(self):
            return None

        def discover_medialist(self, mid, limit, date_range=None):
            assert mid == "123"
            assert limit == 225
            assert date_range is None
            return [
                {
                    "bv_id": f"BV{index:010d}",
                    "title": f"post-{index}",
                    "pubtime": 1_700_000_000 + index,
                    "cnt_info": {},
                }
                for index in range(225)
            ]

        def get_discovery_coverage(self):
            return {
                "terminal_page_observed": True,
                "observed_page_count": 5,
                "observed_post_count": 225,
                "stop_condition": "terminal_page",
            }

        def collect_pinned(self, mid):
            return False, None

        def discover_dynamics(self, mid, limit, date_range=None):
            return []

        def get_dynamic_discovery_coverage(self):
            return {
                "dynamic_terminal_page_observed": True,
                "dynamic_stop_condition": "terminal_page",
            }

    monkeypatch.setattr(collector, "_new_session", CompleteSession)

    posts = collector.collect_all_post_list(
        "https://space.bilibili.com/123",
        max_items=225,
    )

    assert len(posts) == 225
    assert collector.get_collection_coverage()["is_exhaustive"] is True


def test_limited_collection_emits_complete_bilibili_coverage_ledger(monkeypatch):
    """A successful limited collection must remain consumable by analysis."""
    collector = BilibiliCollector()

    class LimitedSession:
        _buvid_established = True

        def ensure_buvid(self):
            return None

        def discover_medialist(self, mid, limit, date_range=None):
            assert (mid, limit, date_range) == ("123", 1, None)
            return [
                {
                    "bv_id": "BV1limited",
                    "title": "limited post",
                    "pubtime": 1_700_000_000,
                    "cnt_info": {},
                }
            ]

        def get_discovery_coverage(self):
            return {
                "terminal_page_observed": False,
                "observed_page_count": 1,
                "observed_post_count": 1,
                "stop_condition": "limit",
            }

        def collect_pinned(self, mid):
            assert mid == "123"
            return False, None

        def collect_tags(self, bvid):
            assert bvid == "BV1limited"
            return []

    monkeypatch.setattr(collector, "_new_session", LimitedSession)

    posts = collector.collect_post_list(
        "https://space.bilibili.com/123",
        limit=1,
    )

    assert len(posts) == 1
    coverage = collector.get_collection_coverage()
    assert coverage["regular_source"] == "medialist"
    assert coverage["regular_observed_count"] == 1
    assert coverage["dynamic_status"] == "NOT_ATTEMPTED"
    assert coverage["dynamic_observed_count"] == 0


def test_platform_rate_limit_stops_without_retry_identity_rotation_or_browser(
    monkeypatch,
):
    session = Session(browser_fallback=True)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)
    calls: list[str] = []
    rotations: list[bool] = []
    browser_calls: list[str] = []
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: (
            calls.append(url)
            or json.dumps({"code": -799, "message": "request too frequent"})
        ),
    )
    monkeypatch.setattr(
        session,
        "ensure_buvid",
        lambda force=False: rotations.append(force),
    )
    monkeypatch.setattr(
        session,
        "_fetch_via_browser",
        lambda url, referer: (
            browser_calls.append(url) or json.dumps({"code": 0, "data": {}})
        ),
    )

    with pytest.raises(BilibiliError) as exc_info:
        session.get_json("/x/space/wbi/arc/search", retry=20)

    assert exc_info.value.stop_reason == "RATE_LIMITED"
    assert exc_info.value.platform_response_code == -799
    assert len(calls) == 1
    assert rotations == []
    assert browser_calls == []


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("<html>login 请先登录</html>", STOP_LOGIN),
        ("<html>verify_captcha 请完成滑块验证</html>", STOP_VERIFICATION),
    ],
)
def test_protection_html_stops_after_one_response(
    monkeypatch, body, reason
):
    session = Session(browser_fallback=True)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)
    calls: list[str] = []
    rotations: list[bool] = []
    browser_calls: list[str] = []
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or body,
    )
    monkeypatch.setattr(
        session,
        "ensure_buvid",
        lambda force=False: rotations.append(force),
    )
    monkeypatch.setattr(
        session,
        "_fetch_via_browser",
        lambda url, referer: browser_calls.append(url) or "{}",
    )

    with pytest.raises(BilibiliError) as exc_info:
        session.get_json("/x/web-interface/view", retry=20)

    assert exc_info.value.stop_reason == reason
    assert len(calls) == 1
    assert rotations == []
    assert browser_calls == []


@pytest.mark.parametrize(
    "body",
    [
        "not-json without platform-protection evidence",
        "<html>an article about captcha design and verification workflows</html>",
    ],
)
def test_plain_non_json_is_parser_failure_without_opening_circuit(
    monkeypatch, body
):
    session = Session(browser_fallback=False)
    calls: list[str] = []
    responses = iter([
        body,
        json.dumps({"code": 0, "data": {"ok": True}}),
    ])
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or next(responses),
    )

    with pytest.raises(BilibiliError) as first:
        session.get_json("/x/web-interface/view", retry=1)
    assert first.value.stop_reason == STOP_PARSER_FAILED

    result = session.get_json("/x/web-interface/card", retry=1)
    assert result["data"]["ok"] is True
    assert len(calls) == 2


@pytest.mark.parametrize(
    "body",
    [
        "<html>captcha required</html>",
        "<html>verification required</html>",
    ],
)
def test_explicit_english_verification_page_opens_circuit(monkeypatch, body):
    session = Session(browser_fallback=False)
    calls: list[str] = []
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or body,
    )

    with pytest.raises(BilibiliError) as first:
        session.get_json("/x/web-interface/view", retry=1)
    assert first.value.stop_reason == STOP_VERIFICATION

    with pytest.raises(BilibiliError) as second:
        session.get_json("/x/web-interface/card", retry=1)
    assert second.value.stop_reason == STOP_VERIFICATION
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("body", "expected_reason"),
    [
        ("<html>WAF request was banned</html>", STOP_ACCESS_RESTRICTED),
        ("<html>rate limit: too many requests</html>", "RATE_LIMITED"),
        ("<html>access denied</html>", STOP_ACCESS_RESTRICTED),
    ],
)
def test_explicit_non_json_access_protection_opens_circuit(
    monkeypatch, body, expected_reason
):
    session = Session(browser_fallback=False)
    calls: list[str] = []
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or body,
    )

    with pytest.raises(BilibiliError) as first:
        session.get_json("/x/web-interface/view", retry=1)
    assert first.value.stop_reason == expected_reason

    with pytest.raises(BilibiliError) as second:
        session.get_json("/x/web-interface/card", retry=1)
    assert second.value.stop_reason == expected_reason
    assert len(calls) == 1


def test_platform_block_opens_session_circuit_breaker(monkeypatch):
    session = Session(browser_fallback=False)
    calls: list[str] = []

    def blocked_response(url, referer):
        calls.append(url)
        return json.dumps({"code": -412, "message": "request was banned"})

    monkeypatch.setattr(session, "_curl", blocked_response)
    with pytest.raises(BilibiliError) as first:
        session.get_json("/x/web-interface/card", retry=1)
    assert first.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert first.value.platform_response_code == -412

    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or json.dumps({"code": 0}),
    )
    with pytest.raises(BilibiliError) as second:
        session.get_json("/x/relation/stat", retry=1)

    assert second.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert len(calls) == 1


def test_access_check_preserves_minus_352_for_bounded_outer_retry():
    class RestrictedSession:
        def ensure_buvid(self):
            return None

        def get_json(self, path, params, retry=2):
            raise BilibiliError(
                "VERIFICATION_REQUIRED",
                "restricted",
                platform_response_code=-352,
            )

    collector = BilibiliCollector()
    collector._task_session = RestrictedSession()

    result = collector.check_access("https://space.bilibili.com/123")

    assert result == {
        "accessible": False,
        "status": "restricted",
        "stop_reason": "VERIFICATION_REQUIRED",
        "diagnostic_code": "BILIBILI_PROFILE_ACCESS",
        "platform_response_code": -352,
    }


def test_pinned_discovery_failure_names_the_failed_stage():
    calls = []

    class RestrictedPinnedSession:
        _buvid_established = True

        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            calls.append("pinned")
            raise BilibiliError(
                STOP_ACCESS_RESTRICTED,
                "restricted",
                platform_response_code=-412,
            )

        def discover_medialist(self, mid, limit):
            calls.append("medialist")
            return [{
                "bv_id": "BVpreserved",
                "title": "已取得的常规投稿",
                "copy_right": 1,
                "cnt_info": {"play": 10},
            }]

    collector = BilibiliCollector()
    collector._task_session = RestrictedPinnedSession()

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_post_list("https://space.bilibili.com/123", limit=1)

    assert exc_info.value.diagnostic_code == "BILIBILI_PINNED_DISCOVERY"
    assert exc_info.value.platform_response_code == -412
    assert calls == ["medialist", "pinned"]
    assert [post["post_id"] for post in exc_info.value.partial_posts] == [
        "BVpreserved"
    ]


def test_transport_failure_retries_once_with_same_identity(monkeypatch):
    session = Session(browser_fallback=True)
    session.cookies = {"buvid3": "stable-public-id"}
    attempts: list[list[str]] = []
    inputs = []
    rotations: list[bool] = []

    def run_curl(cmd, **kwargs):
        attempts.append(list(cmd))
        inputs.append(kwargs.get("input"))
        if len(attempts) == 1:
            raise subprocess.TimeoutExpired(cmd, 10)
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=json.dumps({"code": 0, "data": {"ok": True}}),
            stderr="",
        )

    monkeypatch.setattr("collectors.bilibili.subprocess.run", run_curl)
    monkeypatch.setattr(session, "_throttle", lambda: None)
    monkeypatch.setattr(
        session,
        "ensure_buvid",
        lambda force=False: rotations.append(force),
    )
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    result = session.get_json("/x/web-interface/card", retry=99)

    assert result["data"]["ok"] is True
    assert len(attempts) == 2
    assert inputs == ['cookie = "buvid3=stable-public-id"\n'] * 2
    assert rotations == []
    assert session.cookies == {"buvid3": "stable-public-id"}


def test_fingerprint_initialization_is_once_and_non_recursive(monkeypatch):
    session = Session(browser_fallback=False)
    calls: list[str] = []
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: (
            calls.append(url)
            or json.dumps({"code": -412, "message": "request was banned"})
        ),
    )

    session.ensure_buvid()
    session.ensure_buvid(force=True)

    assert len(calls) == 1
    assert session.cookies == {}


def test_discover_arc_never_rotates_identity_between_pages(monkeypatch):
    session = Session(browser_fallback=False)
    page = {"value": 0}
    rotations: list[bool] = []

    def get_json(path, params=None, wbi=False, referer=None, retry=3):
        page["value"] += 1
        items = (
            [{"bvid": f"BV{index:010d}"} for index in range(50)]
            if page["value"] == 1
            else []
        )
        return {"code": 0, "data": {"list": {"vlist": items}}}

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr(
        session,
        "ensure_buvid",
        lambda force=False: rotations.append(force),
    )
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    assert len(session.discover_arc("123", 51)) == 50
    assert rotations == []


def test_arc_fallback_records_terminal_page_for_complete_collection(monkeypatch):
    session = Session(browser_fallback=False)
    pages = [
        [{"bvid": f"BVfirst{index}"} for index in range(50)],
        [{"bvid": f"BVlast{index}"} for index in range(45)],
    ]
    calls = 0

    def get_json(path, params=None, **kwargs):
        nonlocal calls
        page = pages[calls]
        calls += 1
        return {"code": 0, "data": {"list": {"vlist": page}}}

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    assert len(session.discover_arc("123", 100)) == 95
    assert session.get_discovery_coverage() == {
        "terminal_page_observed": True,
        "observed_page_count": 2,
        "observed_post_count": 95,
        "stop_condition": "terminal_page",
    }


def test_arc_page_protection_keeps_prior_page_entries(monkeypatch):
    session = Session(browser_fallback=False)
    calls = 0

    def get_json(path, params=None, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "code": 0,
                "data": {
                    "list": {
                        "vlist": [
                            {"bvid": f"BVarc{index}", "created": 300 - index}
                            for index in range(50)
                        ]
                    }
                },
            }
        raise BilibiliError(STOP_ACCESS_RESTRICTED, "page blocked")

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    with pytest.raises(BilibiliError) as exc_info:
        session.discover_arc("123", 51)

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert len(exc_info.value.partial_entries) == 50
    assert exc_info.value.partial_entries[0]["bvid"] == "BVarc0"


def test_medialist_date_window_pages_past_newer_items(monkeypatch):
    session = Session(browser_fallback=False)
    pages = [
        {
            "code": 0,
            "data": {
                "media_list": [
                    {
                        "id": index,
                        "bv_id": f"BVnew{index}",
                        "pubtime": 300 - index,
                    }
                    for index in range(20)
                ],
                "has_more": True,
            },
        },
        {
            "code": 0,
            "data": {
                "media_list": [
                    {
                        "id": 100 + index,
                        "bv_id": f"BVmatch{index}",
                        "pubtime": 200 - index,
                    }
                    for index in range(5)
                ],
                "has_more": False,
            },
        },
    ]
    calls = []

    def get_json(path, params=None, **kwargs):
        calls.append(params["oid"])
        return pages[len(calls) - 1]

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    entries = session.discover_medialist(
        "123",
        5,
        date_range=(
            "1970-01-01T08:03:10+08:00",
            "1970-01-01T08:03:30+08:00",
        ),
    )

    assert calls == ["0", "19"]
    assert [entry["bv_id"] for entry in entries] == [
        "BVmatch0",
        "BVmatch1",
        "BVmatch2",
        "BVmatch3",
        "BVmatch4",
    ]

