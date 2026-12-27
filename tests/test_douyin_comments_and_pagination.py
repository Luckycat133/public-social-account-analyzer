"""Sliced tests from tests/test_douyin.py (part 3/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

@pytest.mark.parametrize(
    "coverage",
    [
        {
            "requested_all": True,
            "is_exhaustive": True,
            "terminal_page_observed": False,
            "stop_condition": "terminal_page",
        },
        {
            "requested_all": True,
            "is_exhaustive": True,
            "terminal_page_observed": True,
            "stop_condition": "idle",
        },
        {
            "requested_all": True,
            "is_exhaustive": True,
            "terminal_page_observed": True,
            "stop_condition": ["terminal_page"],
        },
    ],
)
def test_all_collector_rejects_contradictory_exhaustive_coverage(coverage):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[AWEME],
            coverage=coverage,
        )
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_all_post_list(ACCOUNT_URL)

    assert exc_info.value.stop_reason == "PARSER_FAILED"
    assert exc_info.value.partial_posts[0]["post_id"] == "7001"
    assert collector.get_collection_coverage()["is_exhaustive"] is False

def test_all_workspace_downgrades_contradictory_exhaustive_coverage(
    monkeypatch, tmp_path
):
    import collect

    class ContradictoryCoverageAdapter(_AllDouyinAdapter):
        def get_collection_coverage(self):
            return {
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "stop_condition": "idle",
            }

    monkeypatch.setattr(
        collect,
        "_load_adapters",
        lambda: [ContradictoryCoverageAdapter()],
    )
    out = tmp_path / "task"

    assert collect.run(ACCOUNT_URL, out_dir=str(out), collect_all=True) == 0
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["collection_coverage"]["is_exhaustive"] is False
    assert task["task_status"] == "PARTIAL"
    assert task["stop_reason"] == "PARSER_FAILED"

@pytest.mark.parametrize(
    "invalid_item",
    [
        {"desc": "缺少平台作品 ID"},
        {"aweme_id": "not-a-number", "desc": "非数字平台作品 ID"},
        {"aweme_id_str": "", "desc": "空平台作品 ID"},
    ],
)
def test_all_collector_rejects_items_without_numeric_platform_post_id(invalid_item):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[invalid_item],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "stop_condition": "terminal_page",
            },
        )
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_all_post_list(ACCOUNT_URL)

    assert exc_info.value.stop_reason == "PARSER_FAILED"
    assert exc_info.value.partial_posts == []
    assert collector.get_collection_coverage()["is_exhaustive"] is False
    assert collector.get_collection_coverage()["terminal_page_observed"] is False

def test_limited_ssr_invalid_only_payload_raises_parser_failed():
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(browser_fallback=False)
    collector._fetch = lambda _url: _ssr_html({
        "user": {"post": {"data": [
            {
                "author": {"sec_uid": "example"},
                "desc": "missing id",
            },
            {
                "aweme_id": "not-numeric",
                "author": {"sec_uid": "example"},
                "desc": "invalid id",
            },
        ]}}
    })

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL, limit=30)

    assert exc_info.value.stop_reason == "PARSER_FAILED"
    assert exc_info.value.diagnostic_code == "INVALID_PLATFORM_POST_ID"
    assert exc_info.value.partial_posts == []

def test_limited_browser_invalid_only_payload_raises_parser_failed():
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[{"aweme_id": "bad", "desc": "invalid id"}],
            source="network",
        )
    )
    collector._fetch = lambda _url: "<html>no render data</html>"

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL, limit=30)

    assert exc_info.value.stop_reason == "PARSER_FAILED"
    assert exc_info.value.diagnostic_code == "INVALID_PLATFORM_POST_ID"
    assert exc_info.value.partial_posts == []

def test_duplicate_merge_fills_empty_containers_but_preserves_zero_and_false():
    from collectors.douyin import DouyinCollector

    items = DouyinCollector._validated_aweme_items([
        {
            "aweme_id": "7001",
            "text_extra": [],
            "video": {},
            "statistics": {"digg_count": 0},
            "is_top": False,
        },
        {
            "aweme_id": "7001",
            "text_extra": [{"hashtag_name": "filled"}],
            "video": {"duration": 9000},
            "statistics": {"digg_count": 99, "comment_count": 5},
            "is_top": True,
        },
    ])

    assert items == [{
        "aweme_id": "7001",
        "text_extra": [{"hashtag_name": "filled"}],
        "video": {"duration": 9000},
        "statistics": {"digg_count": 0, "comment_count": 5},
        "is_top": False,
    }]

def test_duplicate_merge_does_not_mutate_input_evidence():
    from collectors.douyin import DouyinCollector

    first = {
        "aweme_id": "7001",
        "statistics": {"digg_count": 0},
        "video": {},
    }
    second = {
        "aweme_id": "7001",
        "statistics": {"comment_count": 5},
        "video": {"duration": 9_000},
    }

    DouyinCollector._validated_aweme_items([first, second])

    assert first == {
        "aweme_id": "7001",
        "statistics": {"digg_count": 0},
        "video": {},
    }
    assert second == {
        "aweme_id": "7001",
        "statistics": {"comment_count": 5},
        "video": {"duration": 9_000},
    }

def test_all_collector_drops_invalid_ids_without_profile_url_fallback():
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[
                {"aweme_id": "invalid", "desc": "必须丢弃"},
                AWEME,
            ],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "stop_condition": "terminal_page",
            },
        )
    )

    posts = collector.collect_all_post_list(ACCOUNT_URL)

    assert [post["post_id"] for post in posts] == ["7001"]
    assert posts[0]["post_url"] != ACCOUNT_URL
    assert posts[0]["source_url"] != ACCOUNT_URL

@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({}, (None, None, None)),
        (
            {"is_top": True, "is_repost": True, "is_ad": True},
            (True, True, True),
        ),
        (
            {"is_top": False, "is_repost": False, "is_ad": False},
            (False, False, False),
        ),
    ],
)
def test_all_collector_preserves_public_boolean_evidence(flags, expected):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[dict(AWEME, **flags)],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "stop_condition": "terminal_page",
            },
        )
    )

    post = collector.collect_all_post_list(ACCOUNT_URL)[0]

    assert (
        post["is_pinned"],
        post["is_repost"],
        post["is_promoted"],
    ) == expected

def test_all_terminal_empty_list_raises_no_public_content_with_coverage():
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "observed_page_count": 1,
                "observed_post_count": 0,
                "stop_condition": "terminal_page",
            },
        )
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_all_post_list(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_NO_PUBLIC_CONTENT
    assert collector.get_collection_coverage()["is_exhaustive"] is True

def test_all_terminal_empty_list_writes_failed_no_public_content(
    monkeypatch, tmp_path, capsys
):
    import collect
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "observed_page_count": 1,
                "observed_post_count": 0,
                "stop_condition": "terminal_page",
            },
        )
    )
    monkeypatch.setattr(
        collector,
        "check_access",
        lambda url: {"accessible": True},
    )
    monkeypatch.setattr(
        collector,
        "collect_profile",
        lambda url: {"platform": "douyin", "field_visibility": {}},
    )
    monkeypatch.setattr(collect, "_load_adapters", lambda: [collector])
    out = tmp_path / "task"

    assert collect.run(ACCOUNT_URL, out_dir=str(out), collect_all=True) == 3
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "FAILED"
    assert task["stop_reason"] == STOP_NO_PUBLIC_CONTENT
    assert task["collection_coverage"]["is_exhaustive"] is True
    captured = capsys.readouterr()
    assert "[COMMITTED]" in captured.out
    assert "[FAILED]" in captured.out
    assert "[OK]" not in captured.out

def test_all_exhaustive_date_range_with_no_matches_returns_successful_empty():
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[AWEME],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "observed_page_count": 1,
                "observed_post_count": 1,
                "stop_condition": "terminal_page",
            },
        )
    )

    posts = collector.collect_all_post_list(
        ACCOUNT_URL,
        date_range=("2030-01-01T00:00:00+08:00", None),
    )

    assert posts == []
    assert collector.get_collection_coverage()["observed_post_count"] == 1
    assert collector.get_collection_coverage()["range_filter_applied"] is True
    assert collector.get_collection_coverage()["range_match_count"] == 0
    assert collector.get_collection_coverage()["range_no_match"] is True

def test_all_exhaustive_date_range_no_match_writes_completed_workspace(
    monkeypatch, tmp_path
):
    import collect
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[AWEME],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "observed_page_count": 1,
                "observed_post_count": 1,
                "stop_condition": "terminal_page",
            },
        )
    )
    monkeypatch.setattr(
        collector,
        "check_access",
        lambda url: {"accessible": True},
    )
    monkeypatch.setattr(
        collector,
        "collect_profile",
        lambda url: {"platform": "douyin", "field_visibility": {}},
    )
    monkeypatch.setattr(collect, "_load_adapters", lambda: [collector])
    out = tmp_path / "task"

    assert collect.run(
        ACCOUNT_URL,
        out_dir=str(out),
        collect_all=True,
        date_from="2030-01-01",
    ) == 0
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "COMPLETED"
    assert task["stop_reason"] is None
    assert task["collected_count"] == 0
    assert task["collection_coverage"]["observed_post_count"] == 1
    assert task["collection_coverage"]["range_no_match"] is True

def test_collect_post_list_keeps_ssr_fast_path_without_browser(monkeypatch):
    """A valid SSR document must not start the optional browser fallback."""
    from collectors.douyin import DouyinCollector

    browser_calls = []
    collector = DouyinCollector(
        browser_collect=lambda **kwargs: browser_calls.append(kwargs),
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda url: _ssr_html({
            "user": {
                "post": {
                    "data": [dict(
                        ACCOUNT_AWEME,
                        share_url="https://www.douyin.com/note/7001?secret=x",
                    )]
                }
            }
        }),
    )

    posts = collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert [post["post_id"] for post in posts] == ["7001"]
    assert posts[0]["post_url"] == "https://www.douyin.com/note/7001"
    assert browser_calls == []
    coverage = collector.get_collection_coverage()
    assert coverage["browser_fallback_requested"] is True
    assert coverage["browser_fallback_launched"] is False

def test_collect_post_list_uses_browser_when_ssr_is_missing(monkeypatch):
    """Browser-aweme data shares the existing normalization path."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    browser_calls = []

    def browser_collect(**kwargs):
        browser_calls.append(kwargs)
        return DouyinBrowserResult(
            aweme_items=[dict(
                AWEME,
                share_url="https://www.douyin.com/note/7001?secret=x",
            )],
            source="network",
        )

    collector = DouyinCollector(browser_collect=browser_collect)
    monkeypatch.setattr(collector, "_fetch", lambda url: "<html>shell</html>")

    posts = collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert browser_calls == [{"url": ACCOUNT_URL, "limit": 1, "date_range": None}]
    assert posts[0]["post_id"] == "7001"
    assert posts[0]["post_url"] == "https://www.douyin.com/note/7001"
    assert posts[0]["likes"] == 12

def test_collect_post_list_uses_browser_when_ssr_shape_is_unrecognized(monkeypatch):
    """Present-but-unknown SSR is the same fallback case as absent SSR."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    browser_calls = []
    collector = DouyinCollector(
        browser_collect=lambda **kwargs: (
            browser_calls.append(kwargs)
            or DouyinBrowserResult(aweme_items=[AWEME], source="network")
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda url: _ssr_html({"user": {"post": {"unexpected": []}}}),
    )

    posts = collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert posts[0]["post_id"] == "7001"
    assert len(browser_calls) == 1

def test_limited_ssr_ignores_arbitrary_recommendation_tree(monkeypatch):
    """A same-author recommendation list is not an account-post container."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    browser_calls = []
    browser_item = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "浏览器账号作品",
    }
    collector = DouyinCollector(
        browser_collect=lambda **request: (
            browser_calls.append(request)
            or DouyinBrowserResult(aweme_items=[browser_item], source="network")
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html(
            {"recommendations": {"items": [ACCOUNT_AWEME]}}
        ),
    )

    posts = collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert browser_calls == [
        {"url": ACCOUNT_URL, "limit": 1, "date_range": None}
    ]
    assert [post["post_id"] for post in posts] == ["7999"]

@pytest.mark.parametrize(
    "author",
    [None, {"sec_uid": "foreign-account"}],
    ids=["missing-author", "foreign-author"],
)
def test_limited_ssr_frozen_nonempty_container_requires_target_author(
    monkeypatch, author
):
    """Every item in a frozen SSR account page must bind to the requested user."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    ssr_item = dict(AWEME)
    if author is not None:
        ssr_item["author"] = author
    browser_item = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "浏览器账号作品",
    }
    browser_calls = []
    collector = DouyinCollector(
        browser_collect=lambda **request: (
            browser_calls.append(request)
            or DouyinBrowserResult(aweme_items=[browser_item], source="network")
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html(
            {"user": {"post": {"data": [ssr_item]}}}
        ),
    )

    posts = collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert len(browser_calls) == 1
    assert [post["post_id"] for post in posts] == ["7999"]

@pytest.mark.parametrize(
    "post_container",
    [
        {"data": []},
        {"data": [], "sec_uid": "foreign-account"},
        {"data": [], "sec_user_id": "foreign-account"},
    ],
    ids=["missing-binding", "foreign-sec-uid", "foreign-sec-user-id"],
)
def test_limited_empty_ssr_requires_target_account_evidence(
    monkeypatch, post_container
):
    """An empty SSR list without exact account evidence must use the browser."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    browser_calls = []
    browser_item = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "浏览器账号作品",
    }
    collector = DouyinCollector(
        browser_collect=lambda **request: (
            browser_calls.append(request)
            or DouyinBrowserResult(aweme_items=[browser_item], source="network")
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"user": {"post": post_container}}),
    )

    posts = collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert len(browser_calls) == 1
    assert [post["post_id"] for post in posts] == ["7999"]

def test_limited_unbound_empty_ssr_fails_closed_without_browser(monkeypatch):
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(browser_fallback=False)
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"user": {"post": {"data": []}}}),
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert exc_info.value.stop_reason == "PARSER_FAILED"

def test_collect_post_list_maps_recognized_empty_ssr_to_no_public_content(monkeypatch):
    """A real empty list is not a parser failure and does not start Chrome."""
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: pytest.fail("recognized [] must not fallback")
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda url: _ssr_html(
            {"user": {"post": {"data": [], "sec_uid": "example"}}}
        ),
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_NO_PUBLIC_CONTENT

def test_collect_post_list_can_disable_browser_fallback(monkeypatch):
    """The opt-out preserves the previous public parser-failure behavior."""
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(
        browser_fallback=False,
        browser_collect=lambda **kwargs: pytest.fail("browser should stay disabled"),
    )
    monkeypatch.setattr(collector, "_fetch", lambda url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    assert collector.get_collection_coverage()["browser_fallback_requested"] is False
    assert collector.get_collection_coverage()["browser_fallback_launched"] is False

def test_collect_post_list_retains_normalized_partial_posts_on_restriction(monkeypatch):
    """A browser restriction retains already-collected normalized post data."""
    from collectors._constants import STOP_VERIFICATION
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[AWEME],
            source="network",
            restriction=STOP_VERIFICATION,
            diagnostics={"stop_condition": STOP_VERIFICATION},
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_VERIFICATION
    assert exc_info.value.partial_posts[0]["post_id"] == "7001"

@pytest.mark.parametrize(
    "kwargs",
    [
        {"limit": 0},
        {"limit": -1},
        {"limit": 50_001},
        {"limit": 1.5},
        {"limit": True},
        {"limit": 1, "max_seconds": 0},
        {"limit": 1, "max_seconds": float("nan")},
        {"limit": 1, "max_seconds": float("inf")},
        {"limit": 1, "max_seconds": 14_400.1},
        {"limit": 1, "max_scrolls": 0},
        {"limit": 1, "max_scrolls": 20_001},
        {"limit": 1, "max_scrolls": 1.5},
    ],
)
def test_all_transport_rejects_invalid_budgets_without_opening_browser(kwargs):
    from collectors._douyin_browser_transport import collect_account_page

    with pytest.raises(ValueError):
        collect_account_page(
            ACCOUNT_URL,
            all_posts=True,
            session_factory=lambda: pytest.fail("browser must not open"),
            **kwargs,
        )

@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_items": 0},
        {"max_items": 50_001},
        {"max_items": 1.5},
        {"max_seconds": float("nan")},
        {"max_seconds": 14_400.1},
        {"max_scrolls": 20_001},
        {"max_scrolls": 1.5},
    ],
)
def test_all_collector_rejects_invalid_budgets_before_transport(kwargs):
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **request: pytest.fail("transport must not run")
    )

    with pytest.raises(ValueError):
        collector.collect_all_post_list(ACCOUNT_URL, **kwargs)
