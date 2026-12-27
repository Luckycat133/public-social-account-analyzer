"""Shared helpers and fixtures sliced from tests/test_douyin.py."""
from __future__ import annotations

import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

STOP_ACCESS_RESTRICTED = "ACCESS_RESTRICTED"
STOP_ACCOUNT_UNAVAILABLE = "ACCOUNT_UNAVAILABLE"
STOP_NO_PUBLIC_CONTENT = "NO_PUBLIC_CONTENT"
AWEME = {
    "aweme_id": "7001",
    "desc": "公开作品 #测试",
    "create_time": 1700000000,
    "statistics": {"digg_count": 12, "comment_count": 3},
    "video": {"duration": 9000},
}
ACCOUNT_URL = "https://www.douyin.com/user/example"
ACCOUNT_AWEME = {**AWEME, "author": {"sec_uid": "example"}}
def _raise_http_error(status):
    import urllib.error

    def fail(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            ACCOUNT_URL,
            status,
            "controlled response",
            None,
            None,
        )

    return fail
def _ssr_html(data):
    return '<script id="RENDER_DATA">' + json.dumps(data) + "</script>"
class _PartialDouyinAdapter(BaseCollector):
    platform = "douyin"

    def supports(self, url):
        return True

    def check_access(self, url):
        return {"accessible": True}

    def collect_profile(self, url):
        return {
            "platform": "douyin",
            "account_name": "公开账号",
            "field_visibility": {},
        }

    def collect_post_list(self, url, limit=30, date_range=None):
        from collectors.douyin import DouyinError

        raise DouyinError(
            STOP_VERIFICATION,
            "验证",
            raw={"secret": "must not be written"},
            partial_posts=[{
                "platform": "douyin",
                "post_id": "7001",
                "post_url": "https://www.douyin.com/video/7001",
                "collection_status": "SUCCESS",
            }],
            diagnostic_code="BROWSER_RESTRICTION",
        )

    def collect_post_detail(self, post_url):
        return {}
class _AllDouyinAdapter(_PartialDouyinAdapter):
    def __init__(self, stop_condition="terminal_page"):
        self.stop_condition = stop_condition
        self.standard_calls = []

    def collect_post_list(self, url, limit=30, date_range=None):
        self.standard_calls.append((url, limit, date_range))
        return [{
            "platform": "douyin",
            "post_id": "7001",
            "post_url": "https://www.douyin.com/video/7001",
            "collection_status": "SUCCESS",
        }]

    def collect_all_post_list(
        self,
        url,
        date_range=None,
        max_items=10000,
        max_seconds=1800.0,
        max_scrolls=2000,
    ):
        from collectors.douyin import DouyinError

        posts = self.collect_post_list(url, limit=max_items, date_range=date_range)
        if self.stop_condition != "terminal_page":
            raise DouyinError(
                "PARSER_FAILED",
                "全量作品采集在安全边界停止",
                partial_posts=posts,
                diagnostic_code="ALL_POSTS_INCOMPLETE",
            )
        return posts

    def get_collection_coverage(self):
        terminal = self.stop_condition == "terminal_page"
        return {
            "requested_all": True,
            "is_exhaustive": terminal,
            "terminal_page_observed": terminal,
            "observed_page_count": 2,
            "observed_post_count": 1,
            "cursor_fingerprint_count": 1,
            "repeated_cursor_count": 0,
            "stop_condition": self.stop_condition,
            "raw_cursor": "must-not-persist",
        }
class FakeBrowser:
    """Small in-memory CDP page double for bounded collection tests."""

    def __init__(self, events=(), bodies=None, body_errors=None, page_texts=(), cards=()):
        self.events = list(events)
        self.bodies = dict(bodies or {})
        self.body_errors = dict(body_errors or {})
        self.page_texts = list(page_texts)
        self.cards = list(cards)
        self.navigations = []
        self.scrolls = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return None

    def navigate(self, url, timeout):
        self.navigations.append((url, timeout))

    def poll_event(self, timeout):
        return self.events.pop(0) if self.events else None

    def get_response_body(self, request_id):
        if request_id in self.body_errors:
            raise self.body_errors[request_id]
        return self.bodies[request_id]

    def page_text(self):
        return self.page_texts.pop(0) if self.page_texts else ""

    def scroll_by(self, viewports):
        self.scrolls.append(viewports)

    def evaluate(self, expression):
        return self.cards
class PageContextBrowser(FakeBrowser):
    """Browser double exposing same-origin fetch after profile navigation."""

    def __init__(self, responses, **kwargs):
        super().__init__(**kwargs)
        self.responses = list(responses)
        self.fetches = []

    def fetch_text(self, url, headers=None, timeout=None):
        self.fetches.append({"url": url, "headers": headers, "timeout": timeout})
        return json.dumps(self.responses.pop(0))
RESPONSE_EVENT = {
    "method": "Network.responseReceived",
    "params": {
        "requestId": "r1",
        "type": "Fetch",
        "response": {
            "url": "https://www.douyin.com/aweme/v1/web/aweme/post/?signed=secret#x",
            "mimeType": "application/json",
            "status": 200,
        },
    },
}
def _response_event(request_id, *, host="www.douyin.com", url=None, status=200):
    event = json.loads(json.dumps(RESPONSE_EVENT))
    event["params"]["requestId"] = request_id
    event["params"]["response"]["url"] = url or (
        f"https://{host}/aweme/v1/web/aweme/post/?signed=secret"
    )
    event["params"]["response"]["status"] = status
    return event
def _loading_event(method, request_id):
    return {"method": method, "params": {"requestId": request_id}}
def _bound_post_response(request_id):
    return _response_event(
        request_id,
        url=(
            "https://www.douyin.com/aweme/v1/web/aweme/post/"
            "?sec_uid=example&signed=secret"
        ),
    )
def _terminal_account_body(post_id="7002"):
    item = {
        **ACCOUNT_AWEME,
        "aweme_id": post_id,
        "desc": f"末页作品 {post_id}",
    }
    return json.dumps({"aweme_list": [item], "has_more": False})

__all__ = [
    "STOP_VERIFICATION",
    "STOP_RATE_LIMITED",
    "STOP_PARSER_FAILED",
    "STOP_LOGIN",
    "STOP_ACCESS_RESTRICTED",
    "STOP_ACCOUNT_UNAVAILABLE",
    "STOP_NO_PUBLIC_CONTENT",
    "AWEME",
    "ACCOUNT_URL",
    "ACCOUNT_AWEME",
    "_raise_http_error",
    "_ssr_html",
    "_PartialDouyinAdapter",
    "_AllDouyinAdapter",
    "FakeBrowser",
    "PageContextBrowser",
    "RESPONSE_EVENT",
    "_response_event",
    "_loading_event",
    "_bound_post_response",
    "_terminal_account_body",
]
