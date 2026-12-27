"""Sliced tests from tests/test_douyin.py (part 2/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

@pytest.mark.parametrize(
    "render_data",
    [
        {"awemeDetail": {**AWEME, "text_extra": []}},
        {"data": {"aweme_detail": {**AWEME, "text_extra": []}}},
        {"data": {"awemeDetail": {**AWEME, "text_extra": []}}},
    ],
)
def test_collect_post_detail_uses_every_frozen_ssr_detail_path_without_browser(
    monkeypatch, render_data
):
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect_detail=lambda **_request: pytest.fail(
            "a frozen SSR detail must stay on the existing fast path"
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html(render_data),
    )

    post = collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert post["post_id"] == "7001"
    assert post["hashtags"] == ["测试"]

def test_collect_post_detail_id_only_ssr_uses_exactly_one_browser_fallback(
    monkeypatch,
):
    """An identity is routing evidence, not sufficient public post detail."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    browser_calls = []

    def browser_detail(**request):
        browser_calls.append(request)
        return DouyinBrowserResult(
            aweme_items=[
                {
                    "aweme_id": "7001",
                    "share_url": "https://www.douyin.com/video/7001",
                    "desc": "浏览器公开详情",
                    "text_extra": [],
                }
            ],
            source="network",
        )

    collector = DouyinCollector(browser_collect_detail=browser_detail)
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"aweme_detail": {"aweme_id": "7001"}}),
    )

    post = collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert browser_calls == [{"url": "https://www.douyin.com/video/7001"}]
    assert post["post_id"] == "7001"
    assert post["title"] == "浏览器公开详情"

def test_collect_post_detail_id_only_ssr_fails_when_browser_fallback_is_disabled(
    monkeypatch,
):
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(
        browser_fallback=False,
        browser_collect_detail=lambda **_request: pytest.fail(
            "disabled fallback must not open a browser"
        ),
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"aweme_detail": {"aweme_id": "7001"}}),
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED

@pytest.mark.parametrize(
    "conflicting_identity",
    [
        {"aweme_id": "9999"},
        {
            "aweme_id": "7001",
            "share_url": "https://www.douyin.com/video/9999",
        },
    ],
)
def test_collect_post_detail_id_only_conflict_fails_before_browser(
    monkeypatch, conflicting_identity
):
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    browser_calls = []
    collector = DouyinCollector(
        browser_collect_detail=lambda **request: browser_calls.append(request)
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html({"aweme_detail": conflicting_identity}),
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    assert browser_calls == []

def test_collect_post_detail_empty_desc_without_hashtag_observation_uses_browser(
    monkeypatch,
):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    browser_calls = []

    def browser_detail(**request):
        browser_calls.append(request)
        return DouyinBrowserResult(
            aweme_items=[
                {
                    "aweme_id": "7001",
                    "desc": "浏览器补充文案",
                    "text_extra": [],
                }
            ]
        )

    collector = DouyinCollector(browser_collect_detail=browser_detail)
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html(
            {"aweme_detail": {"aweme_id": "7001", "desc": ""}}
        ),
    )

    post = collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert len(browser_calls) == 1
    assert post["title"] == "浏览器补充文案"

def test_collect_post_detail_empty_desc_with_known_empty_hashtags_is_trusted_ssr(
    monkeypatch,
):
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(
        browser_collect_detail=lambda **_request: pytest.fail(
            "known-empty hashtag evidence is a valid mapped detail field"
        )
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html(
            {
                "aweme_detail": {
                    "aweme_id": "7001",
                    "desc": "",
                    "text_extra": [],
                }
            }
        ),
    )

    post = collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert post["post_id"] == "7001"
    assert post["title"] == ""
    assert post["hashtags"] == []
    assert "hashtags" not in post["platform_metrics"].get(
        "missing_detail_fields", []
    )

def test_collect_post_detail_respects_the_browser_fallback_disable_switch(monkeypatch):
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(
        browser_fallback=False,
        browser_collect_detail=lambda **_request: pytest.fail(
            "disabled detail fallback must not open a browser"
        ),
    )
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED

@pytest.mark.parametrize(
    ("status", "expected_stop_reason"),
    [
        (401, "LOGIN_REQUIRED"),
        (403, STOP_ACCESS_RESTRICTED),
        (429, STOP_RATE_LIMITED),
    ],
    ids=["401-login", "403-access-restricted", "429-rate-limited"],
)
def test_collect_post_detail_never_falls_back_after_http_restrictions(
    monkeypatch, status, expected_stop_reason
):
    import urllib.error

    from collectors.douyin import DouyinCollector, DouyinError

    browser_calls = []
    collector = DouyinCollector(
        browser_collect_detail=lambda **request: browser_calls.append(request)
    )

    def restricted(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            "https://www.douyin.com/video/7001",
            status,
            "restricted",
            None,
            None,
        )

    monkeypatch.setattr("collectors.douyin.urllib.request.urlopen", restricted)

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == expected_stop_reason
    assert browser_calls == []

def test_collect_post_detail_preserves_browser_restriction_over_item_data(monkeypatch):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(
        browser_collect_detail=lambda **_request: DouyinBrowserResult(
            aweme_items=[AWEME],
            restriction=STOP_VERIFICATION,
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_VERIFICATION

def test_collect_post_detail_does_not_report_success_after_browser_cleanup_failure(
    monkeypatch,
):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(
        browser_collect_detail=lambda **_request: DouyinBrowserResult(
            aweme_items=[
                {
                    **AWEME,
                    "share_url": "https://www.douyin.com/video/7001",
                    "text_extra": [],
                }
            ],
            diagnostic_code="BROWSER_CLEANUP_FAILED",
            diagnostics={"cleanup_codes": ["TEMP_PROFILE_REMOVE_FAILED"]},
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    assert exc_info.value.diagnostic_code == "BROWSER_CLEANUP_FAILED"

@pytest.mark.parametrize(
    "identity",
    [
        {"aweme_id": "9999", "aweme_id_str": "9999"},
        {"aweme_id": "7001", "aweme_id_str": "9999"},
        {
            "aweme_id": "7001",
            "aweme_id_str": "7001",
            "share_url": "https://www.douyin.com/video/9999",
        },
        {
            "aweme_id": "7001",
            "aweme_id_str": "7001",
            "share_url": "https://www.douyin.com/note/7001",
        },
    ],
)
def test_collect_post_detail_rechecks_raw_and_normalized_browser_identity(
    monkeypatch, identity
):
    """Removing any collector-boundary identity check must make this test fail."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    browser_item = {
        **AWEME,
        "share_url": "https://www.douyin.com/video/7001",
        "text_extra": [],
        **identity,
    }
    collector = DouyinCollector(
        browser_collect_detail=lambda **_request: DouyinBrowserResult(
            aweme_items=[browser_item],
            source="network",
        )
    )
    collector._browser_profile_cache[ACCOUNT_URL] = {"sentinel": "unchanged"}
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    assert exc_info.value.raw is None
    assert collector._browser_profile_cache == {
        ACCOUNT_URL: {"sentinel": "unchanged"}
    }

def test_collect_post_detail_rejects_a_multi_item_browser_payload(monkeypatch):
    """The known-item fallback must not become an implicit discovery channel."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(
        browser_collect_detail=lambda **_request: DouyinBrowserResult(
            aweme_items=[
                {
                    **AWEME,
                    "share_url": "https://www.douyin.com/video/7001",
                    "text_extra": [],
                },
                {
                    **AWEME,
                    "share_url": "https://www.douyin.com/video/7001",
                    "text_extra": [],
                },
            ],
            source="network",
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    assert exc_info.value.raw is None

def test_collect_post_detail_fails_closed_on_a_malformed_single_browser_item(
    monkeypatch,
):
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(
        browser_collect_detail=lambda **_request: DouyinBrowserResult(
            aweme_items=[None],
            source="network",
        )
    )
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    assert exc_info.value.raw is None

def test_collect_post_detail_does_not_fallback_past_an_explicit_ssr_id_conflict(
    monkeypatch,
):
    """Treating an SSR identity conflict as mere absence must make this test fail."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    browser_calls = []

    def browser_detail(**request):
        browser_calls.append(request)
        return DouyinBrowserResult()

    collector = DouyinCollector(
        browser_collect_detail=browser_detail
    )
    monkeypatch.setattr(
        collector,
        "_fetch",
        lambda _url: _ssr_html(
            {
                "aweme": {
                    "detail": {
                        **AWEME,
                        "aweme_id": "9999",
                        "share_url": "https://www.douyin.com/video/9999",
                    }
                }
            }
        ),
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    assert browser_calls == []

def test_enrich_details_cli_flag_is_forwarded(monkeypatch):
    import collect

    captured = {}
    monkeypatch.setattr(
        collect,
        "run",
        lambda *args, **kwargs: captured.update(kwargs) or 0,
    )
    monkeypatch.setattr("sys.argv", ["collect.py", ACCOUNT_URL, "--enrich-details"])

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 0
    assert captured["enrich_details"] is True

def test_douyin_comments_distinguish_explicit_empty_from_unavailable():
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(browser_fallback=False)
    collector._fetch = lambda _url: _ssr_html(
        {"comment": {"data": {"comments": []}}}
    )
    assert collector.collect_comments("https://www.douyin.com/video/7001") == []

    collector._fetch = lambda _url: _ssr_html({"aweme": {"detail": AWEME}})
    with pytest.raises(DouyinError) as exc_info:
        collector.collect_comments("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == "COMMENTS_UNAVAILABLE"

@pytest.mark.parametrize(
    "comments",
    [
        ["secret malformed comment"],
        [
            {"cid": "c1", "user": {}, "text": "valid-looking comment"},
            "secret malformed comment",
        ],
    ],
)
def test_douyin_nonempty_malformed_comments_are_unavailable(comments):
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(browser_fallback=False)
    collector._fetch = lambda _url: _ssr_html(
        {"comment": {"data": {"comments": comments}}}
    )

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_comments("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == "COMMENTS_UNAVAILABLE"
    assert "secret malformed comment" not in str(exc_info.value)

def test_direct_douyin_item_methods_fetch_only_canonical_urls():
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(browser_fallback=False)
    fetched = []

    def detail_fetch(url):
        fetched.append(url)
        return _ssr_html({"aweme": {"detail": AWEME}})

    collector._fetch = detail_fetch
    detail = collector.collect_post_detail(
        "https://iesdouyin.com/video/7001?token=DETAIL_SECRET#DETAIL_FRAGMENT"
    )
    assert detail["post_url"] == "https://www.douyin.com/video/7001"

    def comments_fetch(url):
        fetched.append(url)
        return _ssr_html({"comment": {"data": {"comments": []}}})

    collector._fetch = comments_fetch
    assert collector.collect_comments(
        "https://iesdouyin.com/video/7001?token=COMMENT_SECRET#COMMENT_FRAGMENT"
    ) == []
    assert fetched == [
        "https://www.douyin.com/video/7001",
        "https://www.douyin.com/video/7001",
    ]

@pytest.mark.parametrize(
    "post_url",
    [
        "https://user:password@www.douyin.com/video/7001",
        "https://www.douyin.com:443/video/7001",
    ],
)
def test_direct_douyin_item_methods_reject_credentials_and_ports(post_url):
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(browser_fallback=False)
    collector._fetch = lambda _url: pytest.fail("invalid URL must not be fetched")

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail(post_url)

    assert exc_info.value.stop_reason == "UNSUPPORTED_PLATFORM"

def test_load_adapters_can_disable_only_douyin_browser_fallback():
    """Adapter policy controls the Douyin instance without changing others."""
    import collect

    adapters = collect._load_adapters(douyin_browser_fallback=False)

    douyin = next(adapter for adapter in adapters if adapter.platform == "douyin")
    assert douyin.browser_fallback is False

def test_no_browser_policy_overrides_bilibili_legacy_env(monkeypatch):
    """Explicit global opt-out beats BILIBILI_BROWSER_FALLBACK=1."""
    import collect

    monkeypatch.setenv("BILIBILI_BROWSER_FALLBACK", "1")

    adapters = collect._load_adapters(
        douyin_browser_fallback=False,
        bilibili_browser_fallback=False,
    )

    bilibili = next(adapter for adapter in adapters if adapter.platform == "bilibili")
    douyin = next(adapter for adapter in adapters if adapter.platform == "douyin")
    assert bilibili.browser_fallback is False
    assert bilibili._new_session()._browser_fallback is False
    assert douyin.browser_fallback is False

def test_run_passes_explicit_no_policy_to_all_browser_collectors(monkeypatch):
    """`--no-browser-fallback` is represented by run(..., False) globally."""
    import collect

    captured = {}

    def load(*, douyin_browser_fallback=True, bilibili_browser_fallback=None,
             xiaohongshu_browser_fallback=True):
        captured["douyin"] = douyin_browser_fallback
        captured["bilibili"] = bilibili_browser_fallback
        captured["xiaohongshu"] = xiaohongshu_browser_fallback
        return []

    monkeypatch.setenv("BILIBILI_BROWSER_FALLBACK", "1")
    monkeypatch.setattr(collect, "_load_adapters", load)

    assert collect.run(ACCOUNT_URL, browser_fallback=False) == 2
    assert captured == {"douyin": False, "bilibili": False, "xiaohongshu": False}

def test_positive_cli_policy_does_not_permanently_mutate_environment(monkeypatch):
    """Compatibility enablement is passed explicitly instead of leaking env state."""
    import collect

    captured = {}
    monkeypatch.delenv("BILIBILI_BROWSER_FALLBACK", raising=False)
    monkeypatch.setattr(
        collect,
        "run",
        lambda *args, **kwargs: captured.update(kwargs) or 0,
    )
    monkeypatch.setattr(
        "sys.argv",
        ["collect.py", ACCOUNT_URL, "--browser-fallback"],
    )

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 0
    assert captured["browser_fallback"] is True
    assert "BILIBILI_BROWSER_FALLBACK" not in __import__("os").environ

def test_run_persists_partial_douyin_posts_before_marking_task_partial(monkeypatch, tmp_path):
    """A restricted browser collection retains its safe normalized posts."""
    import collect

    monkeypatch.setattr(
        collect,
        "_load_adapters",
        lambda douyin_browser_fallback=True: [_PartialDouyinAdapter()],
    )
    out = tmp_path / "task"

    rc = collect.run(ACCOUNT_URL, limit=30, out_dir=str(out))

    assert rc == 0
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "PARTIAL"
    assert task["stop_reason"] == "VERIFICATION_REQUIRED"
    rows = (out / "source" / "posts.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1
    assert json.loads(rows[0])["post_id"] == "7001"
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert "BROWSER_RESTRICTION" in report
    assert "must not be written" not in report

def test_all_disabled_browser_records_requested_and_launched_false():
    from collectors.douyin import DouyinCollector, DouyinError, STOP_PARSER_FAILED

    collector = DouyinCollector(browser_fallback=False)

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_all_post_list(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED
    coverage = collector.get_collection_coverage()
    assert coverage["browser_fallback_requested"] is False
    assert coverage["browser_fallback_launched"] is False

def test_all_rejects_unsupported_platform_before_writing(monkeypatch, tmp_path):
    import collect

    class OtherAdapter(_AllDouyinAdapter):
        platform = "weibo"

    monkeypatch.setattr(collect, "_load_adapters", lambda: [OtherAdapter()])
    out = tmp_path / "task"

    rc = collect.run(
        "https://weibo.com/u/1",
        out_dir=str(out),
        collect_all=True,
    )

    assert rc == 2
    assert not (out / "task.json").exists()

@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--max-items", "0"),
        ("--max-seconds", "0"),
        ("--max-seconds", "nan"),
        ("--max-scrolls", "-1"),
    ],
)
def test_all_cli_budgets_must_be_positive(monkeypatch, flag, value):
    import collect

    monkeypatch.setattr(
        collect,
        "_load_adapters",
        lambda *args, **kwargs: pytest.fail("must reject before adapter loading"),
    )
    monkeypatch.setattr("sys.argv", ["collect.py", ACCOUNT_URL, "--all", flag, value])

    with pytest.raises(SystemExit) as exc_info:
        collect.main()

    assert exc_info.value.code == 2

def test_all_terminal_page_writes_exhaustive_coverage(monkeypatch, tmp_path):
    import collect

    adapter = _AllDouyinAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    rc = collect.run(ACCOUNT_URL, out_dir=str(out), collect_all=True)

    assert rc == 0
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "COMPLETED"
    assert task["collection_coverage"]["is_exhaustive"] is True
    assert "raw_cursor" not in task["collection_coverage"]
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert "## 覆盖与完备性" in report
    assert "is_exhaustive: true" in report
    assert "must-not-persist" not in report

@pytest.mark.parametrize(
    "stop_condition",
    ["idle", "timeout", "repeated_cursor", "max_items", "max_scrolls"],
)
def test_all_safety_stops_keep_posts_and_mark_task_partial(
    monkeypatch, tmp_path, stop_condition
):
    import collect

    adapter = _AllDouyinAdapter(stop_condition)
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    rc = collect.run(ACCOUNT_URL, out_dir=str(out), collect_all=True)

    assert rc == 0
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "PARTIAL"
    assert task["collection_coverage"]["is_exhaustive"] is False
    assert task["collection_coverage"]["stop_condition"] == stop_condition
    rows = (out / "source" / "posts.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 1

def test_standard_limit_thirty_keeps_existing_collection_path(monkeypatch, tmp_path):
    import collect

    adapter = _AllDouyinAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(ACCOUNT_URL, limit=30, out_dir=str(out)) == 0
    assert adapter.standard_calls == [(ACCOUNT_URL, 30, None)]
