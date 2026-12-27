"""Sliced tests from tests/test_douyin.py (part 5/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_account_post_response_rejects_deep_arbitrary_list_owner():
    """A deep arbitrary list is inert and leaves collection non-exhaustive."""
    from collectors._douyin_browser_transport import collect_account_page

    deep_item = {
        **ACCOUNT_AWEME,
        "aweme_id": "7888",
        "desc": "深层任意列表",
    }
    later = {
        **ACCOUNT_AWEME,
        "aweme_id": "7999",
        "desc": "冻结路径账号作品",
    }
    browser = FakeBrowser(
        events=[
            _response_event("deep"),
            _loading_event("Network.loadingFinished", "deep"),
            _response_event("later"),
            _loading_event("Network.loadingFinished", "later"),
        ],
        bodies={
            "deep": json.dumps(
                {
                    "envelope": {
                        "data": {
                            "aweme_list": [deep_item],
                            "has_more": False,
                            "max_cursor": "deep-terminal-cursor",
                        }
                    }
                }
            ),
            "later": json.dumps(
                {
                    "data": {
                        "aweme_list": [later],
                        "has_more": False,
                        "max_cursor": "bound-terminal-cursor",
                    }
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
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1

def test_collect_post_page_returns_only_the_bound_detail_payload():
    """Removing the dedicated detail extractor must make this contract fail."""
    from collectors._douyin_browser_transport import collect_post_page

    item_url = "https://www.douyin.com/video/7001"
    browser = FakeBrowser(
        events=[
            _response_event("detail"),
            _loading_event("Network.loadingFinished", "detail"),
        ],
        bodies={
            "detail": json.dumps(
                {
                    "aweme_detail": {
                        **AWEME,
                        "share_url": item_url,
                        "text_extra": [],
                    }
                }
            )
        },
    )

    result = collect_post_page(
        item_url,
        session_factory=lambda: browser,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.source == "network"
    assert result.restriction is None
    assert len(browser.navigations) == 1
    navigated_url, navigation_timeout = browser.navigations[0]
    assert navigated_url == item_url
    assert 0 < navigation_timeout <= 20.0
    assert browser.scrolls == []

def test_collect_post_page_ignores_lists_recommendations_and_arbitrary_id_objects():
    """A detail fallback must not discover an item from unrelated payload shapes."""
    from collectors._douyin_browser_transport import collect_post_page

    browser = FakeBrowser(
        events=[
            _response_event("pollution"),
            _loading_event("Network.loadingFinished", "pollution"),
        ],
        bodies={
            "pollution": json.dumps(
                {
                    "aweme_list": [AWEME],
                    "recommendations": {
                        "aweme_detail": {
                            **AWEME,
                            "share_url": "https://www.douyin.com/video/7001",
                        }
                    },
                    "analytics": {"aweme_id": "7001", "desc": "unrelated"},
                }
            )
        },
    )

    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        session_factory=lambda: browser,
    )

    assert result.aweme_items == []
    assert result.diagnostic_code is None

def test_collect_post_page_visible_restriction_overrides_a_network_detail():
    """Restriction evidence wins even when the same event reveals a bound item."""
    from collectors._douyin_browser_transport import collect_post_page

    class RestrictedBrowser(FakeBrowser):
        def evaluate(self, _expression):
            pytest.fail("restriction must stop before DOM fallback")

    browser = RestrictedBrowser(
        events=[
            _response_event("detail"),
            _loading_event("Network.loadingFinished", "detail"),
        ],
        bodies={
            "detail": json.dumps(
                {
                    "aweme_detail": {
                        **AWEME,
                        "share_url": "https://www.douyin.com/video/7001",
                    }
                }
            )
        },
        page_texts=["", "请登录后查看完整内容"],
    )

    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        session_factory=lambda: browser,
    )

    assert result.aweme_items == []
    assert result.restriction == STOP_LOGIN
    assert result.diagnostics["stop_condition"] == STOP_LOGIN

@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_seconds": 0},
        {"max_seconds": float("nan")},
        {"max_seconds": 90.1},
        {"max_candidates": 0},
        {"max_candidates": 33},
        {"max_candidates": 1.5},
        {"max_body_chars": 0},
        {"max_body_chars": 4_000_001},
        {"max_body_chars": 1.5},
    ],
)
def test_collect_post_page_rejects_invalid_budgets_before_opening_browser(kwargs):
    """Removing any hard detail budget validation must make this test fail."""
    from collectors._douyin_browser_transport import collect_post_page

    with pytest.raises(ValueError):
        collect_post_page(
            "https://www.douyin.com/video/7001",
            session_factory=lambda: pytest.fail("invalid budgets must not open Chrome"),
            **kwargs,
        )

def test_collect_post_page_does_not_navigate_after_its_deadline_is_spent():
    """Session startup time is part of the hard detail-page time budget."""
    from collectors._douyin_browser_transport import collect_post_page

    browser = FakeBrowser()
    clock_reads = iter([0.0, 2.0, 2.0, 2.0])

    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        max_seconds=1.0,
        session_factory=lambda: browser,
        monotonic=lambda: next(clock_reads),
    )

    assert browser.navigations == []
    assert result.aweme_items == []
    assert result.diagnostics["stop_condition"] == "timeout"

@pytest.mark.parametrize(
    "conflict",
    [
        {"aweme_id": "9999"},
        {"aweme_id": "7001", "aweme_id_str": "9999"},
        {
            "aweme_id": "7001",
            "share_url": "https://www.douyin.com/video/9999?secret=do-not-leak",
        },
        {
            "aweme_id": "7001",
            "share_url": "https://www.douyin.com/note/7001",
        },
    ],
)
def test_collect_post_page_fails_closed_on_every_explicit_detail_identity_conflict(
    conflict,
):
    """Removing raw ID/share-URL binding must make this test fail."""
    from collectors._douyin_browser_transport import collect_post_page

    browser = FakeBrowser(
        events=[
            _response_event("conflict"),
            _loading_event("Network.loadingFinished", "conflict"),
        ],
        bodies={
            "conflict": json.dumps(
                {"aweme_detail": {**AWEME, "text_extra": [], **conflict}}
            )
        },
    )

    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        session_factory=lambda: browser,
    )

    assert result.aweme_items == []
    assert result.diagnostic_code == "DETAIL_ID_MISMATCH"
    assert "secret" not in json.dumps(result.diagnostics)

def test_collect_post_page_uses_one_bound_visible_detail_snapshot_when_network_is_empty():
    """Removing the detail-page DOM fallback must make this test fail."""
    from collectors._douyin_browser_transport import collect_post_page

    class VisibleDetailBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(events=[], page_texts=[""])
            self.evaluations = 0

        def evaluate(self, _expression):
            self.evaluations += 1
            return {
                "aweme_id": "7001",
                "share_url": "https://www.douyin.com/video/7001",
                "desc": "可见详情 #现场",
                "text_extra": [{"hashtag_name": "现场"}],
                "statistics": {"digg_count": "0", "comment_count": "3"},
            }

    browser = VisibleDetailBrowser()
    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        session_factory=lambda: browser,
    )

    assert result.source == "dom"
    assert result.aweme_items == [
        {
            "aweme_id": "7001",
            "share_url": "https://www.douyin.com/video/7001",
            "desc": "可见详情 #现场",
            "text_extra": [{"hashtag_name": "现场"}],
            "statistics": {"digg_count": "0", "comment_count": "3"},
            "_collection_source": "dom",
        }
    ]
    assert browser.evaluations == 1
    assert browser.scrolls == []

def test_collect_post_page_rejects_a_path_only_dom_snapshot_without_visible_evidence():
    """A matching address alone must never be promoted to public detail data."""
    from collectors._douyin_browser_transport import collect_post_page

    class PathOnlyBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return {
                "aweme_id": "7001",
                "share_url": "https://www.douyin.com/video/7001",
                "desc": None,
                "text_extra": [],
                "statistics": {
                    "digg_count": None,
                    "comment_count": None,
                    "collect_count": None,
                    "share_count": None,
                },
            }

    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        session_factory=PathOnlyBrowser,
    )

    assert result.aweme_items == []
    assert result.diagnostic_code is None

def test_collect_post_page_candidate_cap_still_finishes_the_first_candidate_once():
    """Stopping before the accepted candidate finishes must make this test fail."""
    from collectors._douyin_browser_transport import collect_post_page

    class BodyCountingBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(
                events=[
                    _response_event("first"),
                    _response_event("ignored"),
                    _loading_event("Network.loadingFinished", "first"),
                    _loading_event("Network.loadingFinished", "ignored"),
                ],
                bodies={
                    "first": json.dumps(
                        {
                            "aweme_detail": {
                                **AWEME,
                                "share_url": "https://www.douyin.com/video/7001",
                            }
                        }
                    ),
                    "ignored": json.dumps(
                        {"aweme_detail": {**AWEME, "aweme_id": "9999"}}
                    ),
                },
            )
            self.body_reads = []

        def get_response_body(self, request_id):
            self.body_reads.append(request_id)
            return super().get_response_body(request_id)

        def evaluate(self, _expression):
            return None

    browser = BodyCountingBrowser()
    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        max_candidates=1,
        session_factory=lambda: browser,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert browser.body_reads == ["first"]
    assert result.diagnostics["candidate_response_count"] == 1

def test_collect_post_page_attempts_each_response_body_at_most_once():
    """Retrying or surfacing a transient body read must make this test fail."""
    from collectors._douyin_browser_transport import collect_post_page

    class OneShotBodyBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(
                events=[
                    _response_event("broken"),
                    _loading_event("Network.loadingFinished", "broken"),
                    None,
                ],
                body_errors={"broken": RuntimeError("signed body must not escape")},
            )
            self.body_reads = 0

        def get_response_body(self, request_id, timeout=None):
            del timeout
            self.body_reads += 1
            return super().get_response_body(request_id)

        def evaluate(self, _expression):
            return None

    browser = OneShotBodyBrowser()
    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        session_factory=lambda: browser,
    )

    assert result.aweme_items == []
    assert result.diagnostic_code is None
    assert browser.body_reads == 1
    assert "signed body" not in json.dumps(result.diagnostics)

def test_collect_post_page_never_reads_a_response_body_after_deadline():
    """A loading event cannot extend the hard deadline into a body read."""
    from collectors._douyin_browser_transport import collect_post_page

    class DeadlineBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(
                events=[
                    _response_event("late"),
                    _loading_event("Network.loadingFinished", "late"),
                ],
                bodies={
                    "late": json.dumps(
                        {
                            "aweme_detail": {
                                **AWEME,
                                "share_url": "https://www.douyin.com/video/7001",
                            }
                        }
                    )
                },
            )
            self.body_reads = 0

        def get_response_body(self, request_id, timeout=None):
            del timeout
            self.body_reads += 1
            return super().get_response_body(request_id)

    browser = DeadlineBrowser()
    clock_state = {"reads": 0}

    def clock():
        clock_state["reads"] += 1
        return 2.0 if clock_state["reads"] >= 7 else 0.0

    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        max_seconds=1.0,
        session_factory=lambda: browser,
        monotonic=clock,
    )

    assert browser.body_reads == 0
    assert result.aweme_items == []
    assert result.diagnostics["stop_condition"] == "timeout"

def test_collect_post_page_never_parses_a_body_past_the_character_budget():
    """Removing the body-size gate must make this test fail."""
    from collectors._douyin_browser_transport import collect_post_page

    body = json.dumps(
        {
            "aweme_detail": {
                **AWEME,
                "share_url": "https://www.douyin.com/video/7001",
            }
        }
    )

    class NoDomBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return None

    browser = NoDomBrowser(
        events=[
            _response_event("oversized"),
            _loading_event("Network.loadingFinished", "oversized"),
        ],
        bodies={"oversized": body},
    )
    result = collect_post_page(
        "https://www.douyin.com/video/7001",
        max_body_chars=len(body) - 1,
        session_factory=lambda: browser,
    )

    assert result.aweme_items == []
    assert result.diagnostic_code is None

def test_extract_aweme_items_deduplicates_nested_lists():
    from collectors._douyin_browser_transport import extract_aweme_items

    data = {"data": {"aweme_list": [AWEME, dict(AWEME)]}}
    assert [item["aweme_id"] for item in extract_aweme_items(data)] == ["7001"]

def test_page_observation_accepts_metadata_only_from_post_list_owner():
    from collectors._douyin_browser_transport import extract_post_page_observations

    payload = {
        "data": {
            "aweme_list": [AWEME],
            "has_more": False,
            "max_cursor": "secret-cursor",
        }
    }

    pages = extract_post_page_observations(payload)

    assert [item["aweme_id"] for item in pages[0].items] == ["7001"]
    assert pages[0].has_more is False
    assert pages[0].cursor == "secret-cursor"
    assert extract_post_page_observations({"feed": {"has_more": False}}) == []

def test_page_observation_merges_duplicate_items_without_persisting_cursor():
    from collectors._douyin_browser_transport import (
        collect_account_page,
        extract_post_page_observations,
    )

    listed = dict(ACCOUNT_AWEME, desc="列表文案", video={})
    enriched = dict(
        ACCOUNT_AWEME, desc="不同文案", video={"duration": 9000}
    )
    generic_payload = {
        "first": {"aweme_list": [listed], "has_more": True, "cursor": "alpha"},
        "second": {
            "post_list": [enriched],
            "has_more": False,
            "max_cursor": "secret-cursor",
        },
    }

    pages = extract_post_page_observations(generic_payload)
    assert len(pages) == 2
    assert pages[1].items[0]["video"] == {"duration": 9000}

    account_payload = {
        "aweme_list": [listed],
        "has_more": True,
        "cursor": "alpha",
        "data": {
            "post_list": [enriched],
            "has_more": False,
            "max_cursor": "secret-cursor",
        },
    }
    browser = FakeBrowser(
        events=[_response_event("r1")],
        bodies={"r1": json.dumps(account_payload)},
    )
    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1
    assert "cursor" not in result.coverage
    assert "secret-cursor" not in json.dumps(result.coverage)

def test_extract_aweme_items_rejects_id_only_objects():
    """An aweme-like identifier without credible post fields is unrelated JSON."""
    from collectors._douyin_browser_transport import extract_aweme_items

    data = {"data": {"aweme_list": [{"aweme_id": "7001", "cursor": 1}]}}

    assert extract_aweme_items(data) == []

def test_extract_aweme_items_merges_detail_into_only_missing_fields():
    """A later detail response enriches gaps without replacing reliable values."""
    from collectors._douyin_browser_transport import extract_aweme_items

    listed = {
        "aweme_id": "7001",
        "desc": "列表文案",
        "statistics": {"digg_count": 12, "comment_count": None},
    }
    detailed = {
        "aweme_id": "7001",
        "desc": "详情页不同文案",
        "statistics": {"digg_count": 999, "comment_count": 5},
        "video": {"duration": 9000},
    }

    result = extract_aweme_items({
        "aweme_list": [listed],
        "aweme_detail": detailed,
    })

    assert result[0]["desc"] == "列表文案"
    assert result[0]["statistics"] == {"digg_count": 12, "comment_count": 5}
    assert result[0]["video"] == {"duration": 9000}

def test_extract_dom_items_only_keeps_post_links():
    from collectors._douyin_browser_transport import extract_dom_items

    cards = [
        {"href": "https://www.douyin.com/video/7002?x=1", "text": "作品二"},
        {"href": "https://www.douyin.com/search?q=x", "text": "搜索"},
    ]
    result = extract_dom_items(cards)
    assert result[0]["aweme_id"] == "7002"
    assert result[0]["statistics"] == {}
    assert result[0]["_collection_source"] == "dom"

def test_extract_dom_items_requires_exact_post_path():
    from collectors._douyin_browser_transport import extract_dom_items

    cards = [
        {"href": "https://www.douyin.com/video/7002/extra", "text": "无效"},
        {"href": "https://www.douyin.com/note/7003?x=1#part", "text": "有效"},
    ]

    result = extract_dom_items(cards)

    assert [item["aweme_id"] for item in result] == ["7003"]
    assert result[0]["share_url"] == "https://www.douyin.com/note/7003"

def test_extract_dom_items_rejects_non_https_and_non_douyin_hosts():
    """Visible-card evidence must still be an allowlisted public Douyin URL."""
    from collectors._douyin_browser_transport import extract_dom_items

    cards = [
        {"href": "https://evil.example/video/7001", "text": "伪造"},
        {"href": "http://www.douyin.com/video/7002", "text": "非 HTTPS"},
        {"href": "https://www.iesdouyin.com/note/7003?token=x", "text": "有效"},
    ]

    result = extract_dom_items(cards)

    assert [item["aweme_id"] for item in result] == ["7003"]
    assert result[0]["share_url"] == "https://www.douyin.com/note/7003"

def test_extract_dom_items_keeps_only_explicit_visible_metrics_and_pin():
    """DOM fallback maps labeled public values and leaves unknowns absent."""
    from collectors._douyin_browser_transport import extract_dom_items

    result = extract_dom_items([
        {
            "href": "https://www.douyin.com/video/7002",
            "text": "作品二",
            "is_pinned": True,
            "statistics": {"digg_count": "1.2万", "comment_count": None},
        },
        {
            "href": "https://www.douyin.com/video/7003",
            "text": "作品三",
        },
    ])

    assert result[0]["is_top"] is True
    assert result[0]["statistics"] == {"digg_count": "1.2万"}
    assert result[1]["is_top"] is None
    assert result[1]["statistics"] == {}

def test_dom_labeled_metric_text_maps_without_inference():
    """A visible label is stripped to its displayed number, not guessed as zero."""
    from collectors._douyin_browser_transport import extract_dom_items
    from collectors.douyin import DouyinCollector

    item = extract_dom_items([{
        "href": "https://www.douyin.com/video/7002",
        "text": "作品二",
        "statistics": {
            "digg_count": "点赞 1.2万",
            "comment_count": "评论 3",
        },
    }])[0]
    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, item, source="dom")
    )

    assert post["likes"] == 12_000
    assert post["comments"] == 3

def test_dom_expression_requests_only_visible_pin_and_metric_fields():
    from collectors._douyin_browser_transport import _DOM_CARDS_EXPRESSION

    assert "is_pinned" in _DOM_CARDS_EXPRESSION
    assert "statistics" in _DOM_CARDS_EXPRESSION
    assert "digg_count" in _DOM_CARDS_EXPRESSION
    assert "comment_count" in _DOM_CARDS_EXPRESSION
    # Updated: now uses multiple fallback selectors
    assert "data-e2e=\"user-post-item\"" in _DOM_CARDS_EXPRESSION
    assert "data-e2e=\"user-post\"" in _DOM_CARDS_EXPRESSION
    assert "data-e2e=\"aweme-item\"" in _DOM_CARDS_EXPRESSION
    assert "class*=\"user-post-item\"" in _DOM_CARDS_EXPRESSION
    assert "class*=\"aweme-item\"" in _DOM_CARDS_EXPRESSION
    assert "li[data-aid]" in _DOM_CARDS_EXPRESSION
    assert "div[data-aid]" in _DOM_CARDS_EXPRESSION
    assert "document.querySelectorAll('a[href" not in _DOM_CARDS_EXPRESSION
    assert "a.parentElement" not in _DOM_CARDS_EXPRESSION
    assert "[data-e2e=\"user-post-item\"],li" not in _DOM_CARDS_EXPRESSION

def test_restriction_priority_and_url_sanitization():
    from collectors._douyin_browser_transport import (
        detect_restriction,
        sanitize_response_url,
    )

    assert detect_restriction("请先登录并完成滑动验证") == STOP_VERIFICATION
    assert detect_restriction("登录后查看") == STOP_LOGIN
    assert sanitize_response_url("https://www.douyin.com/aweme/post/?secret=1#x") == (
        "https://www.douyin.com/aweme/post/"
    )

@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("账号不存在，请先登录并完成滑动验证", STOP_VERIFICATION),
        ("访问过于频繁，请先登录", STOP_LOGIN),
        ("请求频率过高，账号不存在", STOP_RATE_LIMITED),
        ("该账号已注销，暂无作品", STOP_ACCOUNT_UNAVAILABLE),
        ("该账号还没有发布公开作品", STOP_NO_PUBLIC_CONTENT),
    ],
)
def test_restriction_and_empty_state_priority_is_shared(text, expected):
    """Visible page states use the approved priority before parser fallback."""
    from collectors._douyin_browser_transport import detect_restriction
    from collectors.douyin import _detect_restriction

    assert detect_restriction(text) == expected
    assert _detect_restriction(text) == expected

def test_sanitize_response_url_removes_userinfo_and_handles_ports():
    from collectors._douyin_browser_transport import sanitize_response_url

    assert sanitize_response_url(
        "https://name:password@www.douyin.com:8443/aweme/post/?secret=1#x"
    ) == "https://www.douyin.com:8443/aweme/post/"
    assert sanitize_response_url(
        "https://name:password@[2001:db8::1]:8443/aweme/post/?secret=1"
    ) == "https://[2001:db8::1]:8443/aweme/post/"
    assert sanitize_response_url(
        "https://name:password@www.douyin.com:not-a-port/aweme/post/?secret=1"
    ) == "https://www.douyin.com/aweme/post/"
