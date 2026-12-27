"""Sliced tests from tests/test_douyin.py (part 6/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_collect_account_page_keeps_allowed_network_items_and_safe_paths():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[RESPONSE_EVENT],
        bodies={"r1": json.dumps({"aweme_list": [ACCOUNT_AWEME]})},
    )

    result = collect_account_page(
        "https://www.douyin.com/user/example?secret=1",
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.aweme_items[0]["_collection_source"] == "network"
    assert result.source == "network"
    assert result.diagnostics["response_paths"] == [
        "https://www.douyin.com/aweme/v1/web/aweme/post/"
    ]
    assert result.diagnostics["candidate_response_count"] == 1

def test_collect_account_page_returns_restriction_with_retained_items():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[RESPONSE_EVENT, None],
        bodies={"r1": json.dumps({"aweme_list": [ACCOUNT_AWEME]})},
        page_texts=["", "请完成滑动验证"],
    )

    result = collect_account_page(
        "https://www.douyin.com/user/example",
        limit=2,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.restriction == STOP_VERIFICATION
    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.aweme_items[0]["_collection_source"] == "network"
    assert result.diagnostics["stop_condition"] == STOP_VERIFICATION

@pytest.mark.parametrize(
    ("visible_text", "expected_reason", "expected_marker"),
    [
        ("扫码登录", STOP_LOGIN, "LOGIN_WALL_VISIBLE"),
        ("请完成滑动验证", STOP_VERIFICATION, "VERIFICATION_CHALLENGE_VISIBLE"),
        ("访问过于频繁", STOP_RATE_LIMITED, "RATE_LIMIT_VISIBLE"),
        ("该账号已注销", STOP_ACCOUNT_UNAVAILABLE, "ACCOUNT_UNAVAILABLE_VISIBLE"),
        ("暂无公开作品", STOP_NO_PUBLIC_CONTENT, "NO_PUBLIC_CONTENT_VISIBLE"),
    ],
)
def test_collect_account_page_records_safe_visible_restriction_audit(
    visible_text, expected_reason, expected_marker
):
    """A visible platform state is persisted as fixed enums, never page text."""
    from collectors._douyin_browser_transport import collect_account_page

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: FakeBrowser(page_texts=[visible_text]),
        sleep=lambda _seconds: None,
    )

    assert result.restriction == expected_reason
    assert result.coverage["restriction_source"] == "browser_visible_text"
    assert result.coverage["restriction_marker"] == expected_marker
    assert visible_text not in json.dumps(result.coverage, ensure_ascii=False)

def test_restriction_retains_visible_profile_header_but_ignores_dom_cards():
    """Reading the already-visible account header must not bypass a login stop."""
    from collectors._douyin_browser_transport import collect_account_page

    class RestrictedProfileBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return {
                "cards": [
                    {
                        "href": "https://www.douyin.com/video/7999",
                        "text": "不得在限制后接纳的作品",
                    }
                ],
                "profile": {
                    "profile_url": ACCOUNT_URL,
                    "sec_uid": "example",
                    "nickname": "公开昵称",
                    "dom_verified_badge": "搞笑短视频创作者",
                },
            }

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: RestrictedProfileBrowser(
            page_texts=["登录后查看"]
        ),
        sleep=lambda _seconds: None,
    )

    assert result.restriction == STOP_LOGIN
    assert result.aweme_items == []
    assert result.profile_raw["account_name"] == "公开昵称"
    assert result.profile_raw["verified"] == "搞笑短视频创作者"

def test_restriction_uses_profile_only_dom_snapshot_contract():
    """The restricted path consumes only one raw profile-header snapshot."""
    from collectors._douyin_browser_transport import collect_account_page

    class ProfileOnlyBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return {
                "profile_url": ACCOUNT_URL,
                "sec_uid": "example",
                "nickname": "公开昵称",
                "verified": True,
            }

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: ProfileOnlyBrowser(page_texts=["登录后查看"]),
        sleep=lambda _seconds: None,
    )

    assert result.restriction == STOP_LOGIN
    assert result.aweme_items == []
    assert result.profile_raw["account_name"] == "公开昵称"
    assert result.profile_raw["verified"] is True

def test_restricted_dom_expression_is_scoped_profile_only():
    """Restricted reads may inspect badges, never body text or post cards."""
    from collectors._douyin_browser_transport import _DOM_PROFILE_EXPRESSION

    assert 'profileRoot.querySelectorAll(badgeSelector)' in _DOM_PROFILE_EXPRESSION
    assert 'img[alt*="认证"]' in _DOM_PROFILE_EXPRESSION
    assert '[aria-label*="认证"]' in _DOM_PROFILE_EXPRESSION
    assert '[title*="认证"]' in _DOM_PROFILE_EXPRESSION
    assert "dom_verified_badge" in _DOM_PROFILE_EXPRESSION
    assert "document.body" not in _DOM_PROFILE_EXPRESSION
    assert 'a[href*="/video/"]' not in _DOM_PROFILE_EXPRESSION
    assert 'a[href*="/note/"]' not in _DOM_PROFILE_EXPRESSION
    assert "const cards" not in _DOM_PROFILE_EXPRESSION

def test_restriction_remains_authoritative_when_profile_snapshot_fails():
    """Best-effort header evidence cannot replace an already observed stop."""
    from collectors._douyin_browser_transport import collect_account_page

    class BrokenProfileBrowser(FakeBrowser):
        def evaluate(self, _expression):
            raise RuntimeError("private browser detail must not escape")

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: BrokenProfileBrowser(page_texts=["登录后查看"]),
        sleep=lambda _seconds: None,
    )

    assert result.restriction == STOP_LOGIN
    assert result.profile_raw is None
    assert result.aweme_items == []

@pytest.mark.parametrize(
    ("visible_text", "expected"),
    [
        ("登录后查看", STOP_LOGIN),
        ("请完成滑动验证", STOP_VERIFICATION),
        ("访问过于频繁", STOP_RATE_LIMITED),
    ],
)
def test_terminal_page_cannot_bypass_visible_restriction(visible_text, expected):
    from collectors._douyin_browser_transport import collect_account_page

    terminal_payload = {
        "data": {
            "aweme_list": [ACCOUNT_AWEME],
            "has_more": False,
            "max_cursor": "must-not-persist",
        }
    }
    browser = FakeBrowser(
        events=[
            _response_event("terminal"),
            _loading_event("Network.loadingFinished", "terminal"),
        ],
        bodies={"terminal": json.dumps(terminal_payload)},
        page_texts=["", visible_text],
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.restriction == expected
    assert result.coverage["is_exhaustive"] is False
    assert result.coverage["stop_condition"] == expected

def test_collect_account_page_uses_dom_cards_when_network_is_empty():
    from collectors._douyin_browser_transport import collect_account_page

    class BoundDomBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return {
                "cards": [{
                    "href": (
                        "https://www.douyin.com/video/7002?token=secret"
                    ),
                    "text": "作品二",
                }],
                "profile": {
                    "profile_url": ACCOUNT_URL,
                    "sec_uid": "example",
                },
            }

    browser = BoundDomBrowser()

    result = collect_account_page(
        "https://www.douyin.com/user/example",
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.source == "dom"
    assert result.aweme_items[0]["aweme_id"] == "7002"
    assert result.aweme_items[0]["share_url"] == "https://www.douyin.com/video/7002"

@pytest.mark.parametrize(
    "snapshot",
    [
        [
            {
                "href": "https://www.douyin.com/video/7002",
                "text": "legacy list-only card",
            }
        ],
        {
            "cards": [{
                "href": "https://www.douyin.com/video/7002",
                "text": "missing profile card",
            }]
        },
        {
            "cards": [{
                "href": "https://www.douyin.com/video/7002",
                "text": "missing sec_uid card",
            }],
            "profile": {"profile_url": ACCOUNT_URL},
        },
        {
            "cards": [{
                "href": "https://www.douyin.com/video/7002",
                "text": "foreign profile card",
            }],
            "profile": {
                "profile_url": "https://www.douyin.com/user/foreign-account",
                "sec_uid": "foreign-account",
            },
        },
    ],
    ids=[
        "legacy-list-only",
        "missing-profile",
        "missing-profile-sec-uid",
        "foreign-profile",
    ],
)
def test_account_page_ignores_dom_cards_without_same_snapshot_binding(snapshot):
    """DOM cards need an exact profile.sec_uid in the same snapshot."""
    from collectors._douyin_browser_transport import collect_account_page

    class SnapshotBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return snapshot

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        max_scrolls=1,
        session_factory=lambda: SnapshotBrowser(),
        sleep=lambda _seconds: None,
    )

    assert result.aweme_items == []
    assert result.profile_raw is None
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False

def test_bound_dom_empty_snapshot_cannot_prove_terminal_or_exhaustive():
    """An account-bound visible empty card set is not a pagination terminal."""
    from collectors._douyin_browser_transport import collect_account_page

    class EmptyBoundSnapshotBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return {
                "cards": [],
                "profile": {
                    "profile_url": ACCOUNT_URL,
                    "sec_uid": "example",
                },
            }

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=1,
        session_factory=lambda: EmptyBoundSnapshotBrowser(),
        sleep=lambda _seconds: None,
    )

    assert result.aweme_items == []
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False

def test_collect_account_page_continues_after_response_body_is_unavailable():
    from collectors._douyin_browser_transport import collect_account_page
    from collectors.browser_backend import BrowserError

    later_event = {
        "method": "Network.responseReceived",
        "params": {
            "requestId": "r2",
            "type": "Fetch",
            "response": {
                "url": "https://www.iesdouyin.com/aweme/v1/web/aweme/post/?signed=later",
                "mimeType": "application/json",
                "status": 200,
            },
        },
    }
    browser = FakeBrowser(
        events=[RESPONSE_EVENT, later_event],
        bodies={"r2": json.dumps({"aweme_list": [ACCOUNT_AWEME]})},
        body_errors={"r1": BrowserError("response body is no longer available")},
    )

    result = collect_account_page(
        "https://www.douyin.com/user/example",
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.aweme_items[0]["_collection_source"] == "network"
    assert result.diagnostics["response_paths"] == [
        "https://www.douyin.com/aweme/v1/web/aweme/post/",
        "https://www.iesdouyin.com/aweme/v1/web/aweme/post/"
    ]
    assert result.diagnostics["candidate_response_count"] == 2

def test_terminal_page_drains_earlier_readable_bound_body_before_exhaustive():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
        ],
        bodies={
            "r1": json.dumps({"aweme_list": [ACCOUNT_AWEME], "has_more": True}),
            "r2": _terminal_account_body(),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert {item["aweme_id"] for item in result.aweme_items} == {"7001", "7002"}
    assert result.coverage["observed_page_count"] == 2
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is True
    assert result.diagnostics["unresolved_account_post_count"] == 0
    assert result.diagnostics["failed_account_post_count"] == 0

def test_terminal_page_quiet_drains_candidate_registered_after_terminal():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
            None,
        ],
        bodies={
            "r1": json.dumps({"aweme_list": [ACCOUNT_AWEME], "has_more": True}),
            "r2": _terminal_account_body(),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert {item["aweme_id"] for item in result.aweme_items} == {"7001", "7002"}
    assert result.coverage["observed_page_count"] == 2
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is True
    assert result.diagnostics["candidate_response_count"] == 2
    assert result.diagnostics["unresolved_account_post_count"] == 0
    assert result.diagnostics["failed_account_post_count"] == 0
    assert browser.events == []
    assert browser.scrolls == []

def test_terminal_page_quiet_drain_records_late_candidate_failure():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
            _bound_post_response("r1"),
            _loading_event("Network.loadingFailed", "r1"),
            None,
        ],
        bodies={"r2": _terminal_account_body()},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7002"]
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["candidate_response_count"] == 2
    assert result.diagnostics["unresolved_account_post_count"] == 0
    assert result.diagnostics["failed_account_post_count"] == 1
    assert browser.events == []
    assert browser.scrolls == []

def test_terminal_quiet_drain_cannot_overwrite_late_repeated_cursor():
    from collectors._douyin_browser_transport import collect_account_page

    late = {
        **ACCOUNT_AWEME,
        "aweme_id": "7003",
        "desc": "静默排空时出现的重复游标页",
    }
    browser = FakeBrowser(
        events=[
            _bound_post_response("r0"),
            _loading_event("Network.loadingFinished", "r0"),
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
            None,
        ],
        bodies={
            "r0": json.dumps(
                {
                    "aweme_list": [ACCOUNT_AWEME],
                    "has_more": True,
                    "max_cursor": "repeat-me",
                }
            ),
            "r1": json.dumps(
                {
                    "aweme_list": [late],
                    "has_more": True,
                    "max_cursor": "repeat-me",
                }
            ),
            "r2": _terminal_account_body(),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert {item["aweme_id"] for item in result.aweme_items} == {
        "7001",
        "7002",
        "7003",
    }
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["repeated_cursor_count"] == 1
    assert result.coverage["stop_condition"] == "repeated_cursor"
    assert result.coverage["is_exhaustive"] is False

def test_terminal_quiet_boundary_is_rechecked_after_page_text_cdp_events():
    from collectors._douyin_browser_transport import collect_account_page

    class InjectDuringPageTextBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(
                events=[
                    _bound_post_response("r2"),
                    _loading_event("Network.loadingFinished", "r2"),
                    None,
                ],
                bodies={
                    "r1": json.dumps(
                        {"aweme_list": [ACCOUNT_AWEME], "has_more": True}
                    ),
                    "r2": _terminal_account_body(),
                },
            )
            self.page_text_calls = 0

        def page_text(self):
            self.page_text_calls += 1
            if self.page_text_calls == 3:
                self.events.extend(
                    [
                        _bound_post_response("r1"),
                        _loading_event("Network.loadingFinished", "r1"),
                        None,
                    ]
                )
            return super().page_text()

    browser = InjectDuringPageTextBrowser()
    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert {item["aweme_id"] for item in result.aweme_items} == {"7001", "7002"}
    assert result.coverage["is_exhaustive"] is True
    assert result.diagnostics["candidate_response_count"] == 2
    assert browser.events == []

@pytest.mark.parametrize(
    "invalid_item",
    [
        {"aweme_id": "7002", "author": {"sec_uid": "example"}},
        "not-an-object",
        {
            "aweme_id": "invalid-id",
            "author": {"sec_uid": "example"},
            "desc": "ID 非法",
        },
    ],
    ids=["sparse", "non-object", "invalid-id"],
)
def test_terminal_page_rejects_mixed_invalid_raw_items(invalid_item):
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={
            "r1": json.dumps(
                {
                    "aweme_list": [ACCOUNT_AWEME, invalid_item],
                    "has_more": False,
                }
            )
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=1,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1

@pytest.mark.parametrize(
    "conflicting_item",
    [
        {
            **ACCOUNT_AWEME,
            "aweme_id": "7002",
            "aweme_id_str": "7999",
        },
        {
            **ACCOUNT_AWEME,
            "aweme_id": "7002",
            "share_url": "https://www.douyin.com/video/7999?source=test",
        },
        {
            **ACCOUNT_AWEME,
            "aweme_id": "7002",
            "share_url": "https://www.douyin.com/video/7999/",
        },
    ],
    ids=[
        "id-alias-conflict",
        "public-url-id-conflict",
        "trailing-slash-public-url-id-conflict",
    ],
)
def test_terminal_page_rejects_conflicting_raw_item_identity(conflicting_item):
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={
            "r1": json.dumps(
                {
                    "aweme_list": [ACCOUNT_AWEME, conflicting_item],
                    "has_more": False,
                }
            )
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=1,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1

def test_terminal_page_accepts_consistent_raw_item_identity_aliases():
    from collectors._douyin_browser_transport import collect_account_page

    item = {
        **ACCOUNT_AWEME,
        "aweme_id": "7002",
        "aweme_id_str": "7002",
        "share_url": "https://www.douyin.com/note/7002?source=test",
    }
    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={
            "r1": json.dumps(
                {"aweme_list": [item], "has_more": False}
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

    assert [item["aweme_id"] for item in result.aweme_items] == ["7002"]
    assert result.coverage["is_exhaustive"] is True
    assert result.diagnostics["failed_account_post_count"] == 0

def test_terminal_page_rejects_invalid_sibling_frozen_owner():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={
            "r1": json.dumps(
                {
                    "aweme_list": [ACCOUNT_AWEME],
                    "has_more": False,
                    "max_cursor": "root-terminal",
                    "data": {
                        "aweme_list": [
                            {
                                **ACCOUNT_AWEME,
                                "aweme_id": "7002",
                                "author": {},
                            }
                        ],
                        "has_more": True,
                        "max_cursor": "invalid-sibling",
                    },
                }
            )
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_scrolls=1,
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1
