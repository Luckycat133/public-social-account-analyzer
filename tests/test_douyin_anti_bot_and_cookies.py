"""Sliced tests from tests/test_douyin.py (part 8/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_collect_account_page_confirms_date_lower_bound_on_following_round():
    """An old non-pinned post needs a later round with no in-range addition."""
    from collectors._douyin_browser_transport import collect_account_page

    old = dict(
        ACCOUNT_AWEME, aweme_id="6999", create_time=1_600_000_000
    )
    recent = dict(
        ACCOUNT_AWEME, aweme_id="7001", create_time=1_700_000_000
    )
    browser = FakeBrowser(
        events=[
            _response_event("old"),
            _loading_event("Network.loadingFinished", "old"),
            None,
            _response_event("recent"),
            _loading_event("Network.loadingFinished", "recent"),
            None,
            None,
        ],
        bodies={
            "old": json.dumps({"aweme_list": [old]}),
            "recent": json.dumps({"aweme_list": [recent]}),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=10,
        date_range=("2023-01-01T00:00:00+08:00", None),
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert {item["aweme_id"] for item in result.aweme_items} == {"6999", "7001"}
    assert result.diagnostics["stop_condition"] == "date_lower_bound"
    assert result.diagnostics["scroll_rounds"] == 2

@pytest.mark.parametrize(
    "old_item",
    [
        dict(
            ACCOUNT_AWEME,
            aweme_id="6998",
            create_time=1_600_000_000,
            is_top=True,
        ),
        dict(ACCOUNT_AWEME, aweme_id="6997", create_time=None),
    ],
)
def test_collect_account_page_pin_or_unknown_date_cannot_trigger_date_stop(old_item):
    from collectors._douyin_browser_transport import collect_account_page

    browser = FakeBrowser(
        events=[
            _response_event("old"),
            _loading_event("Network.loadingFinished", "old"),
            None,
            None,
            None,
            None,
        ],
        bodies={"old": json.dumps({"aweme_list": [old_item]})},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=10,
        date_range=("2023-01-01T00:00:00+08:00", None),
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert result.diagnostics["stop_condition"] != "date_lower_bound"

def test_network_and_dom_items_keep_per_post_collection_source(monkeypatch):
    """Aggregate source does not erase the evidence source of each post."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    network = dict(AWEME, _collection_source="network")
    dom = {
        "aweme_id": "7002",
        "desc": "DOM 作品",
        "share_url": "https://www.douyin.com/video/7002?secret=x",
        "statistics": {},
        "_collection_source": "dom",
    }
    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[network, dom], source="network+dom"
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda url: "<html>shell</html>")

    posts = collector.collect_post_list(ACCOUNT_URL, limit=2)

    assert [post["platform_metrics"]["collection_source"] for post in posts] == [
        "network",
        "dom",
    ]
    assert posts[1]["likes"] is None

def test_network_share_url_is_replaced_by_canonical_public_url():
    """Signed, credentialed, or foreign share URLs are never persisted."""
    from collectors.douyin import DouyinCollector

    aweme = dict(
        AWEME,
        share_url="https://name:secret@evil.example/video/7001?signed=secret#x",
        _collection_source="network",
    )

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, aweme, source="network")
    )

    assert post["post_url"] == "https://www.douyin.com/video/7001"
    assert post["source_url"] == "https://www.douyin.com/video/7001"

@pytest.mark.parametrize("source", ["ssr", "network"])
def test_safe_note_share_url_is_preserved_for_ssr_and_network(source):
    """A matching public note URL keeps its kind while dropping query data."""
    from collectors.douyin import DouyinCollector

    aweme = dict(
        AWEME,
        share_url="https://www.douyin.com/note/7001?signed=secret#fragment",
    )

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, aweme, source=source)
    )

    assert post["post_url"] == "https://www.douyin.com/note/7001"
    assert "secret" not in post["source_url"]

def test_note_kind_is_inferred_from_image_media_without_safe_share_url():
    from collectors.douyin import DouyinCollector

    aweme = dict(AWEME, images=[{"url_list": ["https://example.test/image"]}])
    aweme.pop("video")

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, aweme, source="network")
    )

    assert post["post_url"] == "https://www.douyin.com/note/7001"

@pytest.mark.parametrize(
    "share_url",
    [
        "https://www.douyin.com/note/9999?signed=secret",
        "https://name:password@www.douyin.com/note/7001?signed=secret",
        "http://www.douyin.com/note/7001?signed=secret",
        "https://evil.example/note/7001?signed=secret",
    ],
)
def test_unsafe_or_mismatched_note_share_url_cannot_change_video_kind(share_url):
    from collectors.douyin import DouyinCollector

    aweme = dict(AWEME, share_url=share_url)

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, aweme, source="network")
    )

    assert post["post_url"] == "https://www.douyin.com/video/7001"
    assert "secret" not in post["source_url"]

def test_collect_account_page_returns_items_with_cleanup_diagnostic():
    """A normal-exit cleanup failure retains already-observed network items."""
    from collectors._douyin_browser_transport import collect_account_page
    from collectors.browser_backend import BrowserError

    class CleanupFailBrowser(FakeBrowser):
        def __exit__(self, exc_type, exc, traceback):
            raise BrowserError(
                "浏览器清理失败: PROFILE_REMOVE_FAILED",
                diagnostic_code="BROWSER_CLEANUP_FAILED",
                cleanup_diagnostics=(
                    "PROFILE_REMOVE_FAILED",
                    "/tmp/private-profile?cookie=secret",
                ),
                is_cleanup_failure=True,
            )

    browser = CleanupFailBrowser(
        events=[RESPONSE_EVENT],
        bodies={"r1": json.dumps({"aweme_list": [ACCOUNT_AWEME]})},
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: browser,
        sleep=lambda _: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001"]
    assert result.diagnostic_code == "BROWSER_CLEANUP_FAILED"
    assert result.diagnostics["cleanup_codes"] == ["PROFILE_REMOVE_FAILED"]

@pytest.mark.parametrize("items", [[AWEME], []])
def test_collector_maps_cleanup_diagnostic_to_parser_failure_with_partial_posts(
    monkeypatch,
    items,
):
    """Cleanup failure is a parser failure and retains any normalized evidence."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=items,
            source="network",
            diagnostic_code="BROWSER_CLEANUP_FAILED",
            diagnostics={"cleanup_codes": ["PROFILE_REMOVE_FAILED"]},
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL)

    error = exc_info.value
    assert error.stop_reason == STOP_PARSER_FAILED
    assert error.diagnostic_code == "BROWSER_CLEANUP_FAILED"
    assert [post["post_id"] for post in error.partial_posts] == (
        ["7001"] if items else []
    )

def test_limited_ssr_filters_every_valid_item_before_limit_and_counts_unknown_dates(
    monkeypatch,
):
    """Newer/unknown leading rows cannot consume the requested in-range limit."""
    from collectors.douyin import DouyinCollector

    items = [
        dict(ACCOUNT_AWEME, aweme_id="6001", create_time=1_640_995_200),
        dict(ACCOUNT_AWEME, aweme_id="6002", create_time=None),
        dict(ACCOUNT_AWEME, aweme_id="7001", create_time=1_685_577_600),
        dict(ACCOUNT_AWEME, aweme_id="7002", create_time=1_690_000_000),
    ]
    collector = DouyinCollector(browser_fallback=False)
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"user": {"post": {"data": items}}}),
    )

    posts = collector.collect_post_list(
        ACCOUNT_URL,
        limit=2,
        date_range=(
            "2023-01-01T00:00:00+08:00",
            "2023-12-31T23:59:59+08:00",
        ),
    )

    assert [post["post_id"] for post in posts] == ["7001", "7002"]
    assert collector.get_collection_coverage() == {
        "requested_all": False,
        "browser_fallback_requested": False,
        "browser_fallback_launched": False,
        "terminal_page_observed": False,
        "is_exhaustive": False,
        "observed_post_count": 4,
        "unknown_date_count": 1,
        "range_filter_applied": True,
        "range_match_count": 2,
        "range_no_match": False,
    }

def test_limited_nonempty_ssr_underfill_merges_browser_evidence_first_seen(
    monkeypatch,
):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    ssr_item = {
        "aweme_id": "7001",
        "author": {"sec_uid": "example"},
        "desc": "SSR 首见文案",
        "create_time": 1_700_000_000,
        "statistics": {"digg_count": 0},
        "video": {},
        "is_top": False,
    }
    browser_calls = []

    def browser_collect(**request):
        browser_calls.append(request)
        return DouyinBrowserResult(
            aweme_items=[
                {
                    "aweme_id": "7001",
                    "desc": "浏览器冲突文案",
                    "statistics": {"digg_count": 99, "comment_count": 5},
                    "video": {"duration": 9_000},
                    "is_top": True,
                },
                dict(AWEME, aweme_id="7002"),
            ],
            source="network",
        )

    collector = DouyinCollector(browser_collect=browser_collect)
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"user": {"post": {"data": [ssr_item]}}}),
    )

    posts = collector.collect_post_list(ACCOUNT_URL, limit=2)

    assert browser_calls == [{"url": ACCOUNT_URL, "limit": 2, "date_range": None}]
    assert [post["post_id"] for post in posts] == ["7001", "7002"]
    assert posts[0]["title"] == "SSR 首见文案"
    assert posts[0]["likes"] == 0
    assert posts[0]["comments"] == 5
    assert posts[0]["duration_seconds"] == 9
    assert posts[0]["is_pinned"] is False

def test_collection_source_is_internal_allowlisted_evidence(monkeypatch):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    ssr = dict(ACCOUNT_AWEME, _collection_source="SSR_SECRET")
    ssr_collector = DouyinCollector(browser_fallback=False)
    monkeypatch.setattr(
        ssr_collector,
        "_fetch",
        lambda _url: _ssr_html({"user": {"post": {"data": [ssr]}}}),
    )
    ssr_post = ssr_collector.collect_post_list(ACCOUNT_URL, limit=1)[0]
    assert ssr_post["platform_metrics"]["collection_source"] == "list"

    browser_collector = DouyinCollector(
        browser_collect=lambda **_request: DouyinBrowserResult(
            aweme_items=[dict(AWEME, _collection_source="BROWSER_SECRET")],
            source="network",
        )
    )
    monkeypatch.setattr(browser_collector, "_fetch", lambda _url: "<html>shell</html>")
    browser_post = browser_collector.collect_post_list(ACCOUNT_URL, limit=1)[0]
    assert browser_post["platform_metrics"]["collection_source"] == "network"
    assert "SECRET" not in json.dumps([ssr_post, browser_post], ensure_ascii=False)

def test_limited_ssr_browser_restriction_retains_merged_partial_posts(monkeypatch):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    ssr_item = dict(AWEME, aweme_id="7001", video={})
    collector = DouyinCollector(
        browser_collect=lambda **_request: DouyinBrowserResult(
            aweme_items=[
                dict(AWEME, aweme_id="7001", video={"duration": 7_000}),
                dict(AWEME, aweme_id="7002"),
            ],
            source="network",
            restriction=STOP_VERIFICATION,
            diagnostics={"stop_condition": STOP_VERIFICATION},
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"user": {"post": {"data": [ssr_item]}}}),
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL, limit=3)

    assert exc_info.value.stop_reason == STOP_VERIFICATION
    assert [post["post_id"] for post in exc_info.value.partial_posts] == [
        "7001",
        "7002",
    ]
    assert exc_info.value.partial_posts[0]["duration_seconds"] == 7

def test_restriction_batch_circuit_breaks_detail_enrichment_and_keeps_provenance(
    monkeypatch, tmp_path
):
    import collect
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **_request: DouyinBrowserResult(
            aweme_items=[{
                "aweme_id": "7001",
                "desc": "",
                "_collection_source": "network",
            }],
            restriction=STOP_VERIFICATION,
        )
    )
    collector.check_access = lambda _url: {"accessible": True}
    collector._fetch = lambda _url: "<html>shell</html>"
    collector.collect_profile = lambda _url: {
        "platform": "douyin",
        "field_visibility": {},
    }
    detail_calls = []

    def collect_post_detail(post_url):
        detail_calls.append(post_url)
        pytest.fail("detail collection must stop after a task protection reason")

    collector.collect_post_detail = collect_post_detail
    monkeypatch.setattr(collect, "_load_adapters", lambda: [collector])
    out = tmp_path / "restricted"

    assert collect.run(
        ACCOUNT_URL,
        out_dir=str(out),
        limit=1,
        enrich_details=True,
    ) == 0

    post = json.loads(
        (out / "source" / "posts.jsonl").read_text(encoding="utf-8")
    )
    assert detail_calls == []
    assert post["title"] == ""
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert post["platform_metrics"]["detail_attempted"] is False
    assert (
        post["platform_metrics"]["detail_stop_reason"]
        == "VERIFICATION_REQUIRED"
    )
    assert post["platform_metrics"]["partial_reasons"] == [
        "missing_p0_detail",
        "verification_required"
    ]
    assert collector._detail_provenance == {}

def test_ssr_underfill_keeps_restriction_priority_when_browser_rows_are_invalid(
    monkeypatch,
):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect=lambda **_request: DouyinBrowserResult(
            aweme_items=[{"aweme_id": "invalid", "desc": "不可采信"}],
            restriction=STOP_VERIFICATION,
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html(
            {"user": {"post": {"data": [ACCOUNT_AWEME]}}}
        ),
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_list(ACCOUNT_URL, limit=2)

    assert exc_info.value.stop_reason == STOP_VERIFICATION
    assert [post["post_id"] for post in exc_info.value.partial_posts] == ["7001"]

def test_explicit_range_excludes_unknown_dates_and_persists_unknown_count():
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **_request: DouyinBrowserResult(
            aweme_items=[
                dict(AWEME, aweme_id="7001", create_time=None),
                dict(AWEME, aweme_id="7002", create_time=1_700_000_000),
            ],
            coverage={
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "observed_page_count": 1,
                "observed_post_count": 2,
                "stop_condition": "terminal_page",
            },
        )
    )

    posts = collector.collect_all_post_list(
        ACCOUNT_URL,
        date_range=("2030-01-01T00:00:00+08:00", None),
    )

    assert posts == []
    coverage = collector.get_collection_coverage()
    assert coverage["unknown_date_count"] == 1
    assert coverage["range_match_count"] == 0
    assert coverage["range_filter_applied"] is True
    assert coverage["range_no_match"] is True

def test_workspace_coverage_allowlist_keeps_unknown_date_count():
    import collect

    clean = collect._sanitize_collection_coverage({
        "requested_all": False,
        "unknown_date_count": 3,
        "range_match_count": 0,
        "range_filter_applied": True,
        "range_no_match": True,
        "observed_post_count": 4,
        "cookie": "must-not-persist",
    })

    assert clean["unknown_date_count"] == 3
    assert "cookie" not in clean

def test_none_browser_evidence_source_survives_strict_sanitizers():
    import collect
    from collectors.douyin import DouyinCollector

    raw = {
        "browser_fallback_requested": True,
        "browser_fallback_launched": True,
        "browser_evidence_source": "none",
    }

    assert collect._sanitize_collection_coverage(raw)[
        "browser_evidence_source"
    ] == "none"
    assert DouyinCollector._sanitize_collection_coverage(raw)[
        "browser_evidence_source"
    ] == "none"

def test_browser_runtime_coverage_reaches_workspace_without_secrets(
    monkeypatch, tmp_path
):
    import collect
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect=lambda **kwargs: DouyinBrowserResult(
            aweme_items=[ACCOUNT_AWEME],
            source="network+dom",
            coverage={
                "requested_all": False,
                "browser_fallback_requested": True,
                "browser_fallback_launched": True,
                "page_context_fallback_used": True,
                "page_context_request_count": 2,
                "browser_evidence_source": "network+dom",
                "scroll_rounds": 3,
                "max_seconds": 90.0,
                "max_scrolls": 20,
                "observed_page_count": 1,
                "observed_post_count": 1,
                "stop_condition": "limit",
                "cookie": "must-not-persist",
                "response_paths": ["/must-not-persist"],
            },
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")
    monkeypatch.setattr(
        collector, "check_access", lambda _url: {"accessible": True}
    )
    monkeypatch.setattr(
        collector,
        "collect_profile",
        lambda _url: {"platform": "douyin", "field_visibility": {}},
    )
    monkeypatch.setattr(collect, "_load_adapters", lambda: [collector])
    out = tmp_path / "task"

    assert collect.run(ACCOUNT_URL, limit=1, out_dir=str(out)) == 0

    coverage = json.loads((out / "task.json").read_text(encoding="utf-8"))[
        "collection_coverage"
    ]
    assert coverage["browser_fallback_requested"] is True
    assert coverage["browser_fallback_launched"] is True
    assert coverage["page_context_fallback_used"] is True
    assert coverage["page_context_request_count"] == 2
    assert coverage["browser_evidence_source"] == "network+dom"
    assert coverage["scroll_rounds"] == 3
    assert coverage["max_seconds"] == 90.0
    assert coverage["max_scrolls"] == 20
    assert "cookie" not in coverage
    assert "response_paths" not in coverage

def test_visible_login_audit_reaches_collection_task_and_report_without_page_text(
    monkeypatch, tmp_path
):
    import collect
    from collectors._douyin_browser_transport import collect_account_page
    from collectors.douyin import DouyinCollector

    visible_text = "登录后查看 PAGE_TEXT_MUST_NOT_PERSIST"
    browser_result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: FakeBrowser(page_texts=[visible_text]),
        sleep=lambda _seconds: None,
    )
    collector = DouyinCollector(
        browser_collect=lambda **_request: browser_result,
    )
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")
    monkeypatch.setattr(
        collector, "check_access", lambda _url: {"accessible": True}
    )
    monkeypatch.setattr(
        collector,
        "collect_profile",
        lambda _url: {"platform": "douyin", "field_visibility": {}},
    )
    monkeypatch.setattr(collect, "_load_adapters", lambda: [collector])
    out = tmp_path / "task"

    assert collect.run(ACCOUNT_URL, limit=1, out_dir=str(out)) == 3

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "FAILED"
    assert task["stop_reason"] == STOP_LOGIN
    assert task["collection_coverage"]["restriction_source"] == (
        "browser_visible_text"
    )
    assert task["collection_coverage"]["restriction_marker"] == (
        "LOGIN_WALL_VISIBLE"
    )
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert '- restriction_source: "browser_visible_text"' in report
    assert '- restriction_marker: "LOGIN_WALL_VISIBLE"' in report
    persisted = "".join(
        artifact.read_text(encoding="utf-8")
        for artifact in out.rglob("*")
        if artifact.is_file()
    )
    assert "PAGE_TEXT_MUST_NOT_PERSIST" not in persisted

def test_workspace_date_intersection_excludes_unknown_rows_when_range_is_explicit():
    import collect

    posts = [
        {"post_id": "unknown", "published_at": None},
        {"post_id": "inside", "published_at": "2023-06-01T10:00:00+08:00"},
    ]

    filtered = collect._filter_by_date(
        posts,
        "2023-01-01T00:00:00+08:00",
        "2023-12-31T23:59:59+08:00",
    )

    assert [post["post_id"] for post in filtered] == ["inside"]

def test_limited_browser_targets_in_range_unique_posts_with_both_bounds():
    from collectors._douyin_browser_transport import collect_account_page

    newer = dict(
        ACCOUNT_AWEME, aweme_id="8001", create_time=1_704_067_200
    )
    unknown = dict(ACCOUNT_AWEME, aweme_id="8002", create_time=None)
    in_range_one = dict(
        ACCOUNT_AWEME, aweme_id="7001", create_time=1_685_577_600
    )
    in_range_two = dict(
        ACCOUNT_AWEME, aweme_id="7002", create_time=1_690_000_000
    )
    browser = FakeBrowser(
        events=[
            _response_event("outside"),
            _loading_event("Network.loadingFinished", "outside"),
            _response_event("inside-one"),
            _loading_event("Network.loadingFinished", "inside-one"),
            _response_event("inside-two"),
            _loading_event("Network.loadingFinished", "inside-two"),
        ],
        bodies={
            "outside": json.dumps({"aweme_list": [newer, unknown]}),
            "inside-one": json.dumps({"aweme_list": [in_range_one]}),
            "inside-two": json.dumps({"aweme_list": [in_range_two]}),
        },
    )

    result = collect_account_page(
        ACCOUNT_URL,
        limit=2,
        date_range=(
            "2023-01-01T00:00:00+08:00",
            "2023-12-31T23:59:59+08:00",
        ),
        session_factory=lambda: browser,
        sleep=lambda _seconds: None,
    )

    assert [item["aweme_id"] for item in result.aweme_items] == ["7001", "7002"]
    assert result.coverage["observed_post_count"] == 4
    assert result.coverage["unknown_date_count"] == 1
    assert result.coverage["range_match_count"] == 2
    assert result.coverage["range_filter_applied"] is True
    assert result.diagnostics["stop_condition"] == "limit"
