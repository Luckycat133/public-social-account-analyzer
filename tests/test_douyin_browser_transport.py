"""Sliced tests from tests/test_douyin.py (part 4/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_all_transport_accepts_exact_caps_and_reports_effective_max_items():
    from collectors._douyin_browser_transport import collect_account_page

    payload = {
        "aweme_list": [ACCOUNT_AWEME],
        "has_more": False,
        "cursor": "must-not-persist",
    }
    browser = FakeBrowser(
        events=[
            _response_event("cap"),
            _loading_event("Network.loadingFinished", "cap"),
        ],
        bodies={"cap": json.dumps(payload)},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=50_000,
        all_posts=True,
        max_seconds=14_400.0,
        max_scrolls=20_000,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.coverage["max_items"] == 50_000
    assert result.coverage["stop_condition"] == "terminal_page"

def test_account_post_integer_has_more_is_normalized_to_terminal_boolean():
    """Douyin's real public response uses 0/1 as well as JSON booleans."""
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("integer-terminal"),
            _loading_event("Network.loadingFinished", "integer-terminal"),
        ],
        bodies={
            "integer-terminal": json.dumps({
                "aweme_list": [ACCOUNT_AWEME],
                "has_more": 0,
                "max_cursor": 0,
            })
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is True
    assert result.diagnostics["failed_account_post_count"] == 0

def test_account_page_never_expands_to_page_context_fetch_when_passive_feed_is_empty():
    """The browser collector remains a passive page-observation path."""

    from collectors._douyin_browser_transport import collect_account_page

    second = {
        **ACCOUNT_AWEME,
        "aweme_id": "7002",
        "desc": "第二条公开作品",
    }
    browser = PageContextBrowser(
        [
            {
                "aweme_list": [ACCOUNT_AWEME],
                "has_more": 1,
                "max_cursor": "next-page",
            },
            {
                "aweme_list": [second],
                "has_more": 0,
                "max_cursor": "terminal",
            },
        ]
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=2,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert result.aweme_items == []
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["page_context_fallback_used"] is False
    assert result.diagnostics["page_context_request_count"] == 0
    assert browser.fetches == []

def test_page_context_fetch_never_runs_after_visible_login_wall():
    from collectors._douyin_browser_transport import collect_account_page

    browser = PageContextBrowser(
        [{"aweme_list": [ACCOUNT_AWEME], "has_more": 0}],
        page_texts=["登录后查看"],
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=1,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert result.restriction == STOP_LOGIN
    assert browser.fetches == []

def test_passive_browser_ignores_foreign_author_and_cannot_claim_complete():
    from collectors._douyin_browser_transport import collect_account_page

    foreign = {
        **ACCOUNT_AWEME,
        "author": {"sec_uid": "another-account"},
    }
    browser = PageContextBrowser(
        [{"aweme_list": [foreign], "has_more": 0, "max_cursor": 0}]
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=1,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert result.aweme_items == []
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 0
    assert browser.fetches == []

def test_all_collector_forwards_exact_caps_and_reports_effective_max_items():
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    captured = {}

    def browser_collect(**request):
        captured.update(request)
        return DouyinBrowserResult(
            aweme_items=[AWEME],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "observed_page_count": 1,
                "observed_post_count": 1,
                "stop_condition": "terminal_page",
                "max_items": request["limit"],
            },
        )

    collector = DouyinCollector(browser_collect=browser_collect)
    posts = collector.collect_all_post_list(
        ACCOUNT_URL,
        max_items=50_000,
        max_seconds=14_400.0,
        max_scrolls=20_000,
    )

    assert posts[0]["post_id"] == "7001"
    assert captured["limit"] == 50_000
    assert captured["max_seconds"] == 14_400.0
    assert captured["max_scrolls"] == 20_000
    assert collector.get_collection_coverage()["max_items"] == 50_000

def test_all_collector_transport_failure_keeps_accepted_max_items_coverage():
    from collectors.douyin import DouyinCollector, DouyinError

    def fail_transport(**request):
        raise RuntimeError("transport failed")

    collector = DouyinCollector(browser_collect=fail_transport)

    with pytest.raises(DouyinError):
        collector.collect_all_post_list(ACCOUNT_URL, max_items=50_000)

    coverage = collector.get_collection_coverage()
    assert coverage["requested_all"] is True
    assert coverage["max_items"] == 50_000

@pytest.mark.parametrize(
    ("unbound_items", "expected_ids"),
    [
        (
            [
                {
                    **AWEME,
                    "author": {"sec_uid": "foreign-account"},
                }
            ],
            ["7999"],
        ),
        ([AWEME], ["7999"]),
        (
            [
                ACCOUNT_AWEME,
                {
                    **AWEME,
                    "aweme_id": "7002",
                    "author": {"sec_uid": "foreign-account"},
                },
            ],
            ["7001", "7999"],
        ),
    ],
    ids=["foreign-author", "missing-author", "mixed-authors"],
)
def test_account_page_rejects_unvalidated_candidate_and_continues(
    unbound_items,
    expected_ids,
):
    """An unvalidated target candidate cannot donate data or prove continuity."""
    from collectors._douyin_browser_transport import collect_account_page

    later = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "目标账号后续作品",
    }
    browser = FakeBrowser(
        events=[
            _response_event(
                "unbound",
                url=(
                    "https://www.douyin.com/aweme/v1/web/aweme/post/"
                    "?sec_uid=example&signed=must-not-win"
                ),
            ),
            _loading_event("Network.loadingFinished", "unbound"),
            _response_event("bound"),
            _loading_event("Network.loadingFinished", "bound"),
        ],
        bodies={
            "unbound": json.dumps(
                {
                    "aweme_list": unbound_items,
                    "has_more": False,
                    "max_cursor": "foreign-terminal-cursor",
                }
            ),
            "bound": json.dumps(
                {
                    "aweme_list": [later],
                    "has_more": False,
                    "max_cursor": "bound-terminal-cursor",
                }
            ),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == expected_ids
    assert result.coverage["observed_page_count"] == 1
    assert result.coverage["cursor_fingerprint_count"] == 1
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1

@pytest.mark.parametrize(
    ("body_binding", "response_url"),
    [
        (
            {},
            (
                "https://www.douyin.com/aweme/v1/web/aweme/post/"
                "?sec_uid=foreign-account"
            ),
        ),
        (
            {"sec_uid": "foreign-account"},
            (
                "https://www.douyin.com/aweme/v1/web/aweme/post/"
                "?sec_uid=example"
            ),
        ),
        (
            {"sec_user_id": "foreign-account"},
            "https://www.douyin.com/aweme/v1/web/aweme/post/",
        ),
    ],
    ids=[
        "foreign-response-url",
        "foreign-container-sec-uid",
        "foreign-container-sec-user-id",
    ],
)
def test_nonempty_account_page_rejects_explicit_foreign_binding(
    body_binding, response_url
):
    """Matching item authors cannot override a foreign page-level identity."""
    from collectors._douyin_browser_transport import collect_account_page

    body = {
        "aweme_list": [ACCOUNT_AWEME],
        "has_more": False,
        "max_cursor": "foreign-terminal-cursor",
        **body_binding,
    }
    browser = FakeBrowser(
        events=[
            _response_event("foreign", url=response_url),
            _loading_event("Network.loadingFinished", "foreign"),
        ],
        bodies={"foreign": json.dumps(body)},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=1,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert result.aweme_items == []
    assert result.profile_raw is None
    assert result.coverage["observed_page_count"] == 0
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False

def test_limited_account_page_does_not_mix_foreign_network_items():
    """Limited mode applies the same account binding before satisfying its limit."""
    from collectors._douyin_browser_transport import collect_account_page

    foreign = {
        **AWEME,
        "author": {"sec_uid": "foreign-account"},
    }
    target = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "目标账号作品",
    }
    browser = FakeBrowser(
        events=[
            _response_event("foreign"),
            _loading_event("Network.loadingFinished", "foreign"),
            _response_event("target"),
            _loading_event("Network.loadingFinished", "target"),
        ],
        bodies={
            "foreign": json.dumps({"aweme_list": [foreign]}),
            "target": json.dumps({"aweme_list": [target]}),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7999"]
    assert result.coverage["observed_page_count"] == 1

def test_account_page_accepts_only_bound_list_items_not_detail_siblings():
    """Only a bound list container may contribute account-page network items."""
    from collectors._douyin_browser_transport import collect_account_page

    unrelated_detail = {
        **AWEME,
        "aweme_id": "7998",
        "desc": "同响应中的无关详情",
        "author": {"sec_uid": "foreign-account"},
    }
    browser = FakeBrowser(
        events=[
            _response_event("bound"),
            _loading_event("Network.loadingFinished", "bound"),
        ],
        bodies={
            "bound": json.dumps(
                {
                    "data": {
                        "aweme_list": [ACCOUNT_AWEME],
                        "has_more": False,
                    },
                    "aweme_detail": unrelated_detail,
                }
            )
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.coverage["is_exhaustive"] is True

@pytest.mark.parametrize(
    ("body", "response_url"),
    [
        (
            {"aweme_list": [], "has_more": False},
            "https://www.douyin.com/aweme/v1/web/aweme/post/",
        ),
        (
            {"aweme_list": [], "has_more": False},
            "https://www.douyin.com/aweme/v1/web/aweme/post/?signed=irrelevant",
        ),
        (
            {"aweme_list": [], "has_more": False},
            (
                "https://www.douyin.com/aweme/v1/web/aweme/post/"
                "?sec_uid=example&sec_uid=example"
            ),
        ),
        (
            {"aweme_list": [], "has_more": False},
            (
                "https://www.douyin.com/aweme/v1/web/aweme/post/"
                "?sec_uid=example&sec_user_id=foreign-account"
            ),
        ),
        (
            {"aweme_list": [], "has_more": False},
            (
                "https://www.douyin.com/aweme/v1/web/aweme/post/"
                "?sec_uid=%FF"
            ),
        ),
        (
            {"aweme_list": [], "has_more": False},
            (
                "https://www.douyin.com/aweme/v1/web/general/search/"
                "?sec_uid=example"
            ),
        ),
        (
            {
                "aweme_list": [],
                "sec_uid": "foreign-account",
                "has_more": False,
            },
            (
                "https://www.douyin.com/aweme/v1/web/aweme/post/"
                "?sec_uid=example"
            ),
        ),
        (
            {
                "aweme_list": [],
                "sec_uid": "example",
                "sec_user_id": "foreign-account",
                "has_more": False,
            },
            "https://www.douyin.com/aweme/v1/web/aweme/post/",
        ),
    ],
    ids=[
        "missing-binding",
        "unrelated-query",
        "duplicate-binding",
        "conflicting-query-bindings",
        "invalid-utf8-binding",
        "unrelated-response-path",
        "container-conflicts-with-query",
        "container-conflicting-bindings",
    ],
)
def test_unbound_empty_page_cannot_prove_terminal_or_exhaustive(body, response_url):
    """An empty list needs one unambiguous account proof from its owner or URL."""
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _response_event("empty", url=response_url),
            _loading_event("Network.loadingFinished", "empty"),
        ],
        bodies={"empty": json.dumps(body)},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert result.aweme_items == []
    assert result.coverage["observed_page_count"] == 0
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False

@pytest.mark.parametrize(
    ("body", "response_url"),
    [
        (
            {
                "aweme_list": [],
                "sec_uid": "example",
                "has_more": False,
            },
            "https://www.douyin.com/aweme/v1/web/aweme/post/",
        ),
        (
            {
                "aweme_list": [],
                "sec_user_id": "example",
                "has_more": False,
            },
            "https://www.douyin.com/aweme/v1/web/aweme/post/",
        ),
        (
            {"aweme_list": [], "has_more": False},
            (
                "https://www.douyin.com/aweme/v1/web/aweme/post/"
                "?sec_user_id=%65xample&signed=query-secret"
            ),
        ),
    ],
    ids=["container-sec-uid", "container-sec-user-id", "strict-decoded-url"],
)
def test_bound_empty_page_can_prove_terminal_without_leaking_query(body, response_url):
    """A single exact empty-page binding may prove exhaustion; query stays ephemeral."""
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _response_event("empty", url=response_url),
            _loading_event("Network.loadingFinished", "empty"),
        ],
        bodies={"empty": json.dumps(body)},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert result.aweme_items == []
    assert result.coverage["observed_page_count"] == 1
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is True
    assert result.diagnostics["response_paths"] == [
        "https://www.douyin.com/aweme/v1/web/aweme/post/"
    ]
    assert "example" not in json.dumps(result.diagnostics)
    assert "query-secret" not in json.dumps(result.diagnostics)

@pytest.mark.parametrize(
    "response_path",
    [
        "/aweme/v1/web/recommend/feed/",
        "/aweme/v1/web/general/search/",
        "/aweme/v1/web/aweme/detail/",
    ],
    ids=["recommend", "search", "detail"],
)
def test_account_page_ignores_matching_lists_from_non_post_responses(response_path):
    """A matching author cannot turn a non-account response into pagination."""
    from collectors._douyin_browser_transport import collect_account_page

    unrelated = {
        **ACCOUNT_AWEME,
        "aweme_id": "7888",
        "desc": "非账号作品列表响应",
    }
    target = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "账号作品接口结果",
    }
    browser = FakeBrowser(
        events=[
            _response_event(
                "unrelated",
                url=(
                    f"https://www.douyin.com{response_path}"
                    "?sec_uid=example"
                ),
            ),
            _loading_event("Network.loadingFinished", "unrelated"),
            _response_event("bound"),
            _loading_event("Network.loadingFinished", "bound"),
        ],
        bodies={
            "unrelated": json.dumps(
                {
                    "aweme_list": [unrelated],
                    "has_more": False,
                    "max_cursor": "unrelated-terminal-cursor",
                }
            ),
            "bound": json.dumps(
                {
                    "aweme_list": [target],
                    "has_more": False,
                    "max_cursor": "bound-terminal-cursor",
                }
            ),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7999"]
    assert result.coverage["observed_page_count"] == 1
    assert result.coverage["cursor_fingerprint_count"] == 1
    assert result.coverage["is_exhaustive"] is True

def test_account_post_response_ignores_recommendation_list_sibling():
    """A nested recommendation cannot donate items or a terminal flag."""
    from collectors._douyin_browser_transport import collect_account_page

    recommendation = {
        **ACCOUNT_AWEME,
        "aweme_id": "7888",
        "desc": "推荐区同作者作品",
    }
    later = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "下一页账号作品",
    }
    browser = FakeBrowser(
        events=[
            _response_event("first"),
            _loading_event("Network.loadingFinished", "first"),
            _response_event("later"),
            _loading_event("Network.loadingFinished", "later"),
        ],
        bodies={
            "first": json.dumps(
                {
                    "aweme_list": [ACCOUNT_AWEME],
                    "has_more": True,
                    "max_cursor": "account-cursor",
                    "recommendations": {
                        "aweme_list": [recommendation],
                        "has_more": False,
                        "max_cursor": "recommendation-terminal-cursor",
                    },
                }
            ),
            "later": json.dumps(
                {
                    "aweme_list": [later],
                    "has_more": False,
                    "max_cursor": "account-terminal-cursor",
                }
            ),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == [
        "7001",
        "7999",
    ]
    assert result.coverage["observed_page_count"] == 2
    assert result.coverage["cursor_fingerprint_count"] == 2
    assert result.coverage["is_exhaustive"] is True
