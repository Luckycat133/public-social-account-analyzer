"""Sliced tests from tests/test_douyin.py (part 7/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_consistent_duplicate_owners_commit_one_logical_page():
    from collectors._douyin_browser_transport import collect_account_page

    enriched = {
        **ACCOUNT_AWEME,
        "desc": "同页补充字段",
        "video": {"duration": 9000},
    }
    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
        ],
        bodies={
            "r1": json.dumps(
                {
                    "aweme_list": [ACCOUNT_AWEME],
                    "has_more": True,
                    "max_cursor": "same-page",
                    "data": {
                        "post_list": [enriched],
                        "has_more": True,
                        "cursor": "same-page",
                    },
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

    assert {item["aweme_id"] for item in result.aweme_items} == {"7001", "7002"}
    assert result.coverage["observed_page_count"] == 2
    assert result.coverage["repeated_cursor_count"] == 0
    assert result.coverage["is_exhaustive"] is True

def test_terminal_page_rejects_conflicting_cursor_aliases_in_one_owner():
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
                    "max_cursor": "first",
                    "cursor": "second",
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
    ("root_has_more", "root_cursor", "data_has_more", "data_cursor"),
    [
        (False, "same", True, "same"),
        (False, "first", False, "second"),
    ],
    ids=["has-more-conflict", "cursor-conflict"],
)
def test_conflicting_observations_in_one_candidate_do_not_prove_terminal(
    root_has_more,
    root_cursor,
    data_has_more,
    data_cursor,
):
    from collectors._douyin_browser_transport import collect_account_page

    second = {
        **ACCOUNT_AWEME,
        "aweme_id": "7002",
        "desc": "同一响应的第二个冻结 owner",
    }
    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={
            "r1": json.dumps(
                {
                    "aweme_list": [ACCOUNT_AWEME],
                    "has_more": root_has_more,
                    "max_cursor": root_cursor,
                    "data": {
                        "aweme_list": [second],
                        "has_more": data_has_more,
                        "max_cursor": data_cursor,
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

    assert {item["aweme_id"] for item in result.aweme_items} == {"7001", "7002"}
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1

def test_terminal_page_is_not_exhaustive_with_earlier_unresolved_bound_body():
    from collectors._douyin_browser_transport import collect_account_page
    from collectors.browser_backend import BrowserError

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
        ],
        bodies={"r2": _terminal_account_body()},
        body_errors={"r1": BrowserError("body is not ready")},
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
    assert result.diagnostics["unresolved_account_post_count"] == 1
    assert result.diagnostics["failed_account_post_count"] == 0

def test_terminal_page_is_not_exhaustive_after_bound_loading_failed():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFailed", "r1"),
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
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

    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["unresolved_account_post_count"] == 0
    assert result.diagnostics["failed_account_post_count"] == 1

def test_terminal_page_is_not_exhaustive_after_bound_invalid_json():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
        ],
        bodies={
            "r1": "{not-json",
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

    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["unresolved_account_post_count"] == 0
    assert result.diagnostics["failed_account_post_count"] == 1

def test_terminal_page_is_not_exhaustive_after_bound_invalid_schema():
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
            _bound_post_response("r2"),
            _loading_event("Network.loadingFinished", "r2"),
        ],
        bodies={
            "r1": "{}",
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

    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["unresolved_account_post_count"] == 0
    assert result.diagnostics["failed_account_post_count"] == 1

@pytest.mark.parametrize(
    "invalid_url",
    [
        (
            "https://www.douyin.com/aweme/v1/web/aweme/post/"
            "?sec_uid=example&sec_uid=example"
        ),
        (
            "https://www.douyin.com/aweme/v1/web/aweme/post/"
            "?sec_uid=%FF"
        ),
        "https://www.douyin.com/aweme/v1/web/aweme/post/?sec_uid=",
        "https://www.douyin.com/aweme/v1/web/aweme/post/?sec_uid=%20%20",
        "https://www.douyin.com/aweme/v1/web/aweme/post/?sec_uid=%0A",
    ],
    ids=[
        "duplicate-binding",
        "invalid-percent-encoding",
        "empty-binding",
        "whitespace-binding",
        "control-binding",
    ],
)
def test_terminal_page_is_not_exhaustive_after_ambiguous_binding(invalid_url):
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _response_event("r1", url=invalid_url),
            _loading_event("Network.loadingFinished", "r1"),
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

    assert [item["aweme_id"] for item in result.aweme_items] == ["7002"]
    assert result.coverage["terminal_page_observed"] is True
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["unresolved_account_post_count"] == 0
    assert result.diagnostics["failed_account_post_count"] == 1

@pytest.mark.parametrize(
    "status",
    [401, 403, 429, 500, 206, None, "200", True],
    ids=[
        "unauthorized",
        "forbidden",
        "rate-limited",
        "server-error",
        "partial-content",
        "missing",
        "string",
        "boolean",
    ],
)
def test_terminal_page_rejects_non_success_http_status(status):
    from collectors._douyin_browser_transport import collect_account_page

    event = _bound_post_response("r1")
    if status is None:
        event["params"]["response"].pop("status")
    else:
        event["params"]["response"]["status"] = status
    browser = FakeBrowser(
        events=[
            event,
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={"r1": _terminal_account_body()},
    )
    body_calls = []
    original_get_body = browser.get_response_body
    browser.get_response_body = lambda request_id: (
        body_calls.append(request_id) or original_get_body(request_id)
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
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1
    assert body_calls == []

@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status_code", 1),
        ("status_code", -1),
        ("status_code", True),
        ("status_code", "0"),
        ("error_code", 1),
    ],
    ids=[
        "status-nonzero",
        "status-negative",
        "status-boolean",
        "status-string",
        "error-nonzero",
    ],
)
def test_terminal_page_rejects_api_error_status(field, value):
    from collectors._douyin_browser_transport import collect_account_page

    body = json.loads(_terminal_account_body())
    body[field] = value
    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={"r1": json.dumps(body)},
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
    assert result.coverage["terminal_page_observed"] is False
    assert result.coverage["is_exhaustive"] is False
    assert result.diagnostics["failed_account_post_count"] == 1

def test_terminal_page_accepts_exact_zero_api_status():
    from collectors._douyin_browser_transport import collect_account_page

    body = json.loads(_terminal_account_body())
    body.update({"status_code": 0, "error_code": 0})
    browser = FakeBrowser(
        events=[
            _bound_post_response("r1"),
            _loading_event("Network.loadingFinished", "r1"),
        ],
        bodies={"r1": json.dumps(body)},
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

def test_collect_account_page_counts_duplicate_path_candidates_independently():
    """Each eligible response is counted even when safe paths de-duplicate."""
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(events=[
        _response_event("r1"),
        _loading_event("Network.loadingFailed", "r1"),
        _response_event("r2"),
        _loading_event("Network.loadingFailed", "r2"),
    ])

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.diagnostics["candidate_response_count"] == 2
    assert result.diagnostics["response_paths"] == [
        "https://www.douyin.com/aweme/v1/web/aweme/post/"
    ]

def test_collect_account_page_reads_body_only_after_loading_finished():
    """A response header registers a candidate; body retrieval waits for completion."""
    from collectors._douyin_browser_transport import collect_account_page
    from collectors.browser_backend import BrowserError

    class CompletionBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(
                events=[
                    _response_event("r1"),
                    _loading_event("Network.loadingFinished", "r1"),
                ],
                bodies={
                    "r1": json.dumps(
                        {"aweme_list": [ACCOUNT_AWEME]}
                    )
                },
            )
            self.finished = set()
            self.body_calls = []

        def poll_event(self, timeout):
            event = super().poll_event(timeout)
            if event and event["method"] == "Network.loadingFinished":
                self.finished.add(event["params"]["requestId"])
            return event

        def get_response_body(self, request_id):
            self.body_calls.append(request_id)
            if request_id not in self.finished:
                raise BrowserError("body not ready")
            return super().get_response_body(request_id)

    browser = CompletionBrowser()

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert browser.body_calls == ["r1"]

def test_collect_account_page_drops_candidates_on_loading_failed():
    """Failed requests never trigger response-body reads."""
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(events=[
        _response_event("r1"),
        _loading_event("Network.loadingFailed", "r1"),
    ])
    body_calls = []
    browser.get_response_body = lambda request_id: body_calls.append(request_id) or "{}"

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.aweme_items == []
    assert body_calls == []

def test_collect_account_page_retries_pending_body_for_header_only_fake():
    """A bounded compatibility path supports fakes that omit lifecycle events."""
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[_response_event("r1")],
        bodies={"r1": json.dumps({"aweme_list": [ACCOUNT_AWEME]})},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]

def test_collect_account_page_resets_idle_after_a_productive_round():
    """Three non-consecutive idle rounds do not stop collection early."""
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            None,
            None,
            _response_event("r1"),
            _loading_event("Network.loadingFinished", "r1"),
            None,
            None,
            None,
            None,
        ],
        bodies={"r1": json.dumps({"aweme_list": [ACCOUNT_AWEME]})},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=2,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.diagnostics["scroll_rounds"] >= 5

def test_collect_account_page_never_scrolls_more_than_twenty(monkeypatch):
    """The configured scroll cap has no <= off-by-one."""
    from collectors import _douyin_browser_transport as transport

    monkeypatch.setattr(transport, "MAX_IDLE_ROUNDS", 999)
    browser = FakeBrowser(events=[None] * 25)

    result = transport.collect_account_page(
        ACCOUNT_URL,
        limit=100,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.diagnostics["scroll_rounds"] == 20
    assert len(browser.scrolls) == 20
    assert result.coverage["browser_fallback_requested"] is True
    assert result.coverage["browser_fallback_launched"] is True
    assert result.coverage["browser_evidence_source"] == "none"
    assert result.coverage["scroll_rounds"] == 20
    assert result.coverage["max_seconds"] == 90.0
    assert result.coverage["max_scrolls"] == 20

def test_collect_account_page_skips_dom_after_deadline():
    """The 90-second budget is a hard boundary, including final DOM fallback."""
    from collectors._douyin_browser_transport import collect_account_page

    class DeadlineBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(cards=[{
                "href": "https://www.douyin.com/video/7002",
                "text": "must not be read",
            }])
            self.evaluations = []

        def evaluate(self, expression):
            self.evaluations.append(expression)
            return super().evaluate(expression)

    ticks = iter([0.0, 91.0, 92.0, 93.0])
    browser = DeadlineBrowser()

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: browser,
        monotonic=lambda: next(ticks),
        sleep=lambda _: None,
    )

    assert result.aweme_items == []
    assert browser.evaluations == []
    assert result.diagnostics["stop_condition"] == "timeout"

def test_terminal_page_timeout_after_response_decode_is_not_exhaustive():
    from collectors._douyin_browser_transport import collect_account_page

    state = {"decoded": False}

    class DecodeExpiryBrowser(FakeBrowser):
        def get_response_body(self, request_id):
            body = super().get_response_body(request_id)
            state["decoded"] = True
            return body

    browser = DecodeExpiryBrowser(
        events=[
            _response_event("terminal"),
            _loading_event("Network.loadingFinished", "terminal"),
        ],
        bodies={
            "terminal": json.dumps({
                "aweme_list": [ACCOUNT_AWEME],
                "has_more": False,
            })
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_seconds=1.0,
        session_factory=lambda: browser,
        monotonic=lambda: 2.0 if state["decoded"] else 0.0,
        sleep=lambda _: None,
    )

    assert result.diagnostics["stop_condition"] == "timeout"
    assert result.coverage["stop_condition"] == "timeout"
    assert result.coverage["is_exhaustive"] is False

def test_terminal_page_timeout_during_page_text_is_not_exhaustive():
    from collectors._douyin_browser_transport import collect_account_page

    state = {"decoded": False, "expired": False}

    class PageTextExpiryBrowser(FakeBrowser):
        def get_response_body(self, request_id):
            body = super().get_response_body(request_id)
            state["decoded"] = True
            return body

        def page_text(self):
            text = super().page_text()
            if state["decoded"]:
                state["expired"] = True
            return text

    browser = PageTextExpiryBrowser(
        events=[
            _response_event("terminal"),
            _loading_event("Network.loadingFinished", "terminal"),
        ],
        bodies={
            "terminal": json.dumps({
                "aweme_list": [ACCOUNT_AWEME],
                "has_more": False,
            })
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        all_posts=True,
        max_seconds=1.0,
        session_factory=lambda: browser,
        monotonic=lambda: 2.0 if state["expired"] else 0.0,
        sleep=lambda _: None,
    )

    assert result.diagnostics["stop_condition"] == "timeout"
    assert result.coverage["stop_condition"] == "timeout"
    assert result.coverage["is_exhaustive"] is False

def test_terminal_page_timeout_during_dom_fallback_is_not_exhaustive():
    from collectors._douyin_browser_transport import collect_account_page

    state = {"expired": False}

    class DomFallbackExpiryBrowser(FakeBrowser):
        def __init__(self):
            super().__init__(
                events=[
                    _response_event("terminal"),
                    _loading_event("Network.loadingFinished", "terminal"),
                ],
                bodies={
                    "terminal": json.dumps({
                        "aweme_list": [ACCOUNT_AWEME],
                        "has_more": False,
                    })
                },
                cards=[{
                    "href": "https://www.douyin.com/video/7002",
                    "text": "must not be read",
                }],
            )
            self.evaluations = []

        def evaluate(self, expression):
            self.evaluations.append(expression)
            cards = super().evaluate(expression)
            state["expired"] = True
            return cards

    browser = DomFallbackExpiryBrowser()

    result = collect_account_page(
        ACCOUNT_URL,
        limit=100,
        all_posts=True,
        max_seconds=1.0,
        session_factory=lambda: browser,
        monotonic=lambda: 2.0 if state["expired"] else 0.0,
        sleep=lambda _: None,
    )

    assert len(browser.evaluations) == 1
    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.diagnostics["stop_condition"] == "timeout"
    assert result.coverage["stop_condition"] == "timeout"
    assert result.coverage["is_exhaustive"] is False
