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


def test_medialist_deduplicates_page_boundary_before_applying_limit(monkeypatch):
    session = Session(browser_fallback=False)
    pages = [
        {
            "code": 0,
            "data": {
                "media_list": [
                    {
                        "id": index + 1,
                        "bv_id": f"BVunique{index}",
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
                        "id": 20,
                        "bv_id": "BVunique19",
                        "pubtime": 281,
                    },
                    *[
                        {
                            "id": index + 1,
                            "bv_id": f"BVunique{index}",
                            "pubtime": 300 - index,
                        }
                        for index in range(20, 31)
                    ],
                ],
                "has_more": False,
            },
        },
    ]
    calls = 0

    def get_json(path, params=None, **kwargs):
        nonlocal calls
        response = pages[calls]
        calls += 1
        return response

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    entries = session.discover_medialist("123", 30)

    ids = [entry["bv_id"] for entry in entries]
    assert len(ids) == len(set(ids)) == 30
    assert ids[-1] == "BVunique29"
    assert calls == 2


def test_medialist_records_terminal_page_for_complete_collection(monkeypatch):
    session = Session(browser_fallback=False)
    pages = [
        {
            "code": 0,
            "data": {
                "media_list": [
                    {"id": page * 20 + index + 1, "bv_id": f"BV{page}{index}"}
                    for index in range(size)
                ],
                "has_more": page < 2,
            },
        }
        for page, size in ((0, 20), (1, 20), (2, 5))
    ]
    calls = 0

    def get_json(path, params=None, **kwargs):
        nonlocal calls
        response = pages[calls]
        calls += 1
        return response

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    entries = session.discover_medialist("123", 100)

    assert len(entries) == 45
    assert session.get_discovery_coverage() == {
        "terminal_page_observed": True,
        "observed_page_count": 3,
        "observed_post_count": 45,
        "stop_condition": "terminal_page",
    }


def test_medialist_page_protection_keeps_prior_page_entries(monkeypatch):
    session = Session(browser_fallback=False)
    calls = 0

    def get_json(path, params=None, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "code": 0,
                "data": {
                    "media_list": [
                        {
                            "id": index + 1,
                            "bv_id": f"BVpage{index}",
                            "pubtime": 300 - index,
                            "cnt_info": {"play": index},
                        }
                        for index in range(20)
                    ],
                    "has_more": True,
                },
            }
        raise BilibiliError(STOP_ACCESS_RESTRICTED, "page blocked")

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    with pytest.raises(BilibiliError) as exc_info:
        session.discover_medialist("123", 30)

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert len(exc_info.value.partial_entries) == 20
    assert exc_info.value.partial_entries[0]["bv_id"] == "BVpage0"


def test_post_list_converts_prior_medialist_pages_to_partial_posts(monkeypatch):
    class ProtectedSecondPageSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return True, "BVpage0"

        def discover_medialist(self, mid, limit):
            raise BilibiliError(
                STOP_ACCESS_RESTRICTED,
                "page blocked",
                partial_entries=[
                    {
                        "bv_id": "BVpage0",
                        "title": "retained first-page record",
                        "pubtime": 300,
                        "cnt_info": {"play": 0, "reply": 0},
                    }
                ],
            )

        def discover_arc(self, mid, limit):
            raise AssertionError("must stop after platform protection")

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", ProtectedSecondPageSession)

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_post_list(
            "https://space.bilibili.com/123", limit=30
        )

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert len(exc_info.value.partial_posts) == 1
    retained = exc_info.value.partial_posts[0]
    assert retained["post_id"] == "BVpage0"
    assert retained["title"] == "retained first-page record"
    assert retained["views"] == 0
    assert retained["comments"] == 0
    assert retained["is_pinned"] is None


def test_dynamic_page_protection_keeps_prior_page_cards(monkeypatch):
    session = Session(browser_fallback=False)
    calls = 0

    dynamic_item = {
        "orig": None,
        "modules": {
            "module_author": {"pub_ts": 300},
            "module_dynamic": {
                "major": {
                    "archive": {
                        "bvid": "BVdynamic",
                        "title": "retained dynamic",
                        "stat": {"play": 0, "danmaku": 0},
                    }
                }
            },
            "module_stat": {
                "like": {"count": 0},
                "comment": {"count": 0},
                "forward": {"count": 0},
            },
        },
    }

    def get_json(path, params=None, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "code": 0,
                "data": {
                    "items": [dynamic_item],
                    "has_more": True,
                    "offset": "next",
                },
            }
        raise BilibiliError(STOP_ACCESS_RESTRICTED, "page blocked")

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    with pytest.raises(BilibiliError) as exc_info:
        session.discover_dynamics("123", 2)

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert len(exc_info.value.partial_entries) == 1
    assert exc_info.value.partial_entries[0]["bvid"] == "BVdynamic"


def test_dynamic_discovery_distinguishes_terminal_page_from_idle_stop(monkeypatch):
    session = Session(browser_fallback=False)
    responses = iter([
        {
            "code": 0,
            "data": {"items": [], "has_more": True, "offset": "next"},
        },
        {
            "code": 0,
            "data": {"items": [], "has_more": True, "offset": "next"},
        },
    ])
    monkeypatch.setattr(session, "get_json", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    assert session.discover_dynamics("123", 100) == []
    assert session.get_dynamic_discovery_coverage() == {
        "dynamic_terminal_page_observed": False,
        "dynamic_stop_condition": "idle",
    }


def test_post_list_forwards_date_window_to_the_selected_regular_path(monkeypatch):
    requested_range = (
        "1970-01-01T08:03:10+08:00",
        "1970-01-01T08:03:30+08:00",
    )
    calls = []

    class DateAwareSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return True, None

        def discover_medialist(self, mid, limit, date_range=None):
            calls.append(("medialist", date_range))
            return [{
                "bv_id": "BVrange",
                "title": "in range",
                "pubtime": 200,
                "cnt_info": {"play": 1},
            }]

        def collect_tags(self, bvid):
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", DateAwareSession)

    posts = collector.collect_post_list(
        "https://space.bilibili.com/123",
        limit=1,
        date_range=requested_range,
    )

    assert [post["post_id"] for post in posts] == ["BVrange"]
    assert calls == [("medialist", requested_range)]


def test_post_list_stops_after_the_two_regular_discovery_paths(monkeypatch):
    """A regular collection never expands into weak search or dynamic feeds."""
    calls = []

    class TwoPathSession:
        def ensure_buvid(self):
            return None

        def discover_medialist(self, mid, limit):
            calls.append("medialist")
            return []

        def discover_arc(self, mid, limit):
            calls.append("arc")
            return [{
                "bvid": "BVstable",
                "title": "stable fallback",
                "play": 1,
            }]

        def collect_pinned(self, mid):
            return True, None

        def get_json(self, path, params=None, **kwargs):
            return {"code": 0, "data": {"bvid": "BVstable", "stat": {}}}

        def collect_tags(self, bvid):
            return []

        def discover_search(self, *args, **kwargs):
            raise AssertionError("weak search fallback must not run")

        def discover_dynamics(self, *args, **kwargs):
            raise AssertionError("dynamic feed must not run by default")

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", TwoPathSession)

    posts = collector.collect_post_list("https://space.bilibili.com/123", limit=1)

    assert calls == ["medialist", "arc"]
    assert [post["post_id"] for post in posts] == ["BVstable"]


def test_post_list_does_not_change_endpoint_after_access_restriction(
    monkeypatch,
):
    class RestrictedSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return None

        def discover_medialist(self, mid, limit):
            raise BilibiliError(STOP_ACCESS_RESTRICTED, "restricted")

        def discover_arc(self, mid, limit):
            raise AssertionError("must not try another endpoint after restriction")

        def discover_search(self, mid, url, limit):
            raise AssertionError("must not try another endpoint after restriction")

    collector = BilibiliCollector(browser_fallback=True)
    monkeypatch.setattr(collector, "_new_session", RestrictedSession)

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_post_list("https://space.bilibili.com/123", limit=30)

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED


@pytest.mark.parametrize(
    ("observation", "expected_flags"),
    [
        ((False, None), [None, None]),
        ((True, None), [False, False]),
        ((True, "BVone"), [True, False]),
        ("BVone", [True, False]),
    ],
)
def test_post_list_marks_pin_only_from_an_observed_top_response(
    monkeypatch, observation, expected_flags
):
    class PinnedSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return observation

        def discover_medialist(self, mid, limit):
            return [
                {
                    "bv_id": "BVone",
                    "copy_right": 1,
                    "cnt_info": {},
                },
                {
                    "bv_id": "BVtwo",
                    "copy_right": 1,
                    "cnt_info": {},
                },
            ]

        def collect_tags(self, bvid):
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", PinnedSession)

    posts = collector.collect_post_list(
        "https://space.bilibili.com/123", limit=2
    )

    assert [post["is_pinned"] for post in posts] == expected_flags
    expected_visibility = (
        "visible"
        if isinstance(observation, str) or observation[0] is True
        else "hidden"
    )
    assert [
        post["field_visibility"]["is_pinned"] for post in posts
    ] == [expected_visibility, expected_visibility]


def test_post_list_never_emits_duplicate_regular_post_ids(monkeypatch):
    class DuplicateMedialistSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return True, None

        def discover_medialist(self, mid, limit):
            return [
                {
                    "bv_id": "BVduplicate",
                    "title": "first observation wins",
                    "pubtime": 200,
                    "cnt_info": {"play": 1},
                },
                {
                    "bv_id": "BVduplicate",
                    "title": "duplicate observation",
                    "pubtime": 200,
                    "cnt_info": {"play": 1},
                },
            ]

        def collect_tags(self, bvid):
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", DuplicateMedialistSession)

    posts = collector.collect_post_list(
        "https://space.bilibili.com/123", limit=2
    )

    assert [post["post_id"] for post in posts] == ["BVduplicate"]
    assert posts[0]["title"] == "first observation wins"


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ({"code": 0, "data": {"bvid": "BVtop"}}, (True, "BVtop")),
        ({"code": 0, "data": None}, (True, None)),
        ({"code": 0, "data": {}}, (False, None)),
        ({"code": 0, "data": {"bvid": ""}}, (False, None)),
        ({"code": 0, "data": {"bvid": 123}}, (False, None)),
        ({"code": -1, "data": None}, (False, None)),
    ],
)
def test_collect_pinned_distinguishes_observed_no_pin_from_failure(
    monkeypatch, response, expected
):
    session = Session(browser_fallback=False)
    monkeypatch.setattr(session, "get_json", lambda *args, **kwargs: response)

    assert session.collect_pinned("123") == expected


def test_collector_reuses_one_session_across_task_methods(monkeypatch):
    collector = BilibiliCollector(browser_fallback=False)
    session = collector._new_session()
    calls: list[str] = []
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: (
            calls.append(url)
            or json.dumps({"code": -412, "message": "request was banned"})
        ),
    )

    with pytest.raises(BilibiliError):
        session.get_json("/x/web-interface/card", retry=1)

    later = collector._new_session()
    monkeypatch.setattr(
        later,
        "_curl",
        lambda url, referer: calls.append(url) or json.dumps({"code": 0}),
    )
    with pytest.raises(BilibiliError) as exc_info:
        later.get_json("/x/relation/stat", retry=1)

    assert later is session
    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert len(calls) == 1


def test_profile_reuses_card_observed_during_access_check(monkeypatch):
    class CardThenBlockedSession:
        def __init__(self):
            self.calls = 0

        def ensure_buvid(self):
            return None

        def get_json(self, path, params=None, **kwargs):
            self.calls += 1
            if self.calls == 1 and path == "/x/web-interface/card":
                return {
                    "code": 0,
                    "data": {
                        "card": {
                            "mid": 123,
                            "name": "cached profile",
                            "sign": "public bio",
                            "fans": 5,
                            "archive_count": 7,
                            "level_info": {"current_level": 2},
                            "official": {"type": -1},
                        }
                    },
                }
            raise BilibiliError(STOP_ACCESS_RESTRICTED, "circuit open")

    session = CardThenBlockedSession()
    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", lambda: session)

    assert collector.check_access(
        "https://space.bilibili.com/123"
    )["accessible"] is True
    profile = collector.collect_profile("https://space.bilibili.com/123")

    assert session.calls == 1
    assert profile["account_name"] == "cached profile"
    assert profile["followers"] == 5
    assert profile["post_count"] == 7
    assert profile["level"] == 2


def test_collect_tags_propagates_platform_protection(monkeypatch):
    session = Session(browser_fallback=False)
    monkeypatch.setattr(
        session,
        "get_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            BilibiliError(STOP_ACCESS_RESTRICTED, "restricted")
        ),
    )

    with pytest.raises(BilibiliError) as exc_info:
        session.collect_tags("BV1restricted")

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED


def test_arc_detail_failure_keeps_list_evidence_as_partial(monkeypatch):
    class ArcDetailFailureSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return True, None

        def discover_medialist(self, mid, limit):
            return []

        def discover_arc(self, mid, limit):
            return [{
                "bvid": "BVpartial",
                "title": "list title",
                "play": 12,
                "comment": 0,
                "video_review": 1,
            }]

        def get_json(self, path, params=None, **kwargs):
            raise BilibiliError(STOP_PARSER_FAILED, "malformed view")

        def collect_tags(self, bvid):
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", ArcDetailFailureSession)

    posts = collector.collect_post_list(
        "https://space.bilibili.com/123", limit=1
    )

    assert len(posts) == 1
    assert posts[0]["title"] == "list title"
    assert posts[0]["views"] == 12
    assert posts[0]["comments"] == 0
    assert posts[0]["collection_status"] == "PARTIAL"
    assert posts[0]["platform_metrics"]["detail_status"] == "UNAVAILABLE"


def test_unexpected_arc_detail_error_is_isolated_to_one_post(monkeypatch):
    class UnexpectedDetailFailureSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return True, None

        def discover_medialist(self, mid, limit):
            return []

        def discover_arc(self, mid, limit):
            return [
                {"bvid": "BVbroken", "title": "list survives", "play": 1},
                {"bvid": "BVhealthy", "title": "list title", "play": 2},
            ]

        def get_json(self, path, params=None, **kwargs):
            if params["bvid"] == "BVbroken":
                raise ValueError("unexpected decoder failure")
            return {
                "code": 0,
                "data": {
                    "bvid": "BVhealthy",
                    "title": "detail succeeds",
                    "pubdate": 200,
                    "stat": {
                        "view": 2,
                        "like": 1,
                        "reply": 0,
                        "favorite": 0,
                        "share": 0,
                        "coin": 0,
                        "danmaku": 0,
                    },
                },
            }

        def collect_tags(self, bvid):
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", UnexpectedDetailFailureSession)

    posts = collector.collect_post_list(
        "https://space.bilibili.com/123", limit=2
    )

    by_id = {post["post_id"]: post for post in posts}
    assert by_id["BVbroken"]["title"] == "list survives"
    assert by_id["BVbroken"]["collection_status"] == "PARTIAL"
    assert by_id["BVbroken"]["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert by_id["BVhealthy"]["title"] == "detail succeeds"
    assert by_id["BVhealthy"]["collection_status"] == "SUCCESS"

