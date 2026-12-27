"""Sliced tests from tests/test_douyin.py (part 1/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_401_maps_to_login(monkeypatch):
    from collectors.douyin import DouyinCollector, DouyinError

    monkeypatch.setattr(
        "collectors.douyin.urllib.request.urlopen", _raise_http_error(401)
    )

    with pytest.raises(DouyinError) as exc_info:
        DouyinCollector()._fetch(ACCOUNT_URL)

    assert exc_info.value.stop_reason == "LOGIN_REQUIRED"

def test_403_maps_to_access_restricted(monkeypatch):
    from collectors.douyin import DouyinCollector, DouyinError

    monkeypatch.setattr(
        "collectors.douyin.urllib.request.urlopen", _raise_http_error(403)
    )

    with pytest.raises(DouyinError) as exc_info:
        DouyinCollector()._fetch(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED

def test_404_maps_to_account_unavailable(monkeypatch):
    from collectors.douyin import DouyinCollector, DouyinError

    monkeypatch.setattr(
        "collectors.douyin.urllib.request.urlopen", _raise_http_error(404)
    )

    with pytest.raises(DouyinError) as exc_info:
        DouyinCollector()._fetch(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_ACCOUNT_UNAVAILABLE

def test_proxy_credential_not_in_error(monkeypatch):
    import urllib.error

    from collectors.douyin import DouyinCollector, DouyinError

    secret = "proxy-user:proxy-password"

    def fail(*_args, **_kwargs):
        raise urllib.error.URLError(f"proxy authentication failed for {secret}")

    monkeypatch.setattr("collectors.douyin.urllib.request.urlopen", fail)

    with pytest.raises(DouyinError) as exc_info:
        DouyinCollector()._fetch(ACCOUNT_URL)

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert str(exc_info.value) == "网络层错误，未保留远端原因文本"
    assert secret not in str(exc_info.value)

def test_browser_error_type_check():
    from collectors.browser_backend import BrowserError
    from collectors.douyin import DouyinCollector, DouyinError

    unavailable = DouyinCollector(
        browser_collect=lambda **_request: (_ for _ in ()).throw(
            BrowserError(
                "message wording is irrelevant",
                diagnostic_code="BROWSER_UNAVAILABLE",
            )
        )
    )
    with pytest.raises(DouyinError) as unavailable_error:
        unavailable._request_browser_result(ACCOUNT_URL, 30, None)

    misleading_generic = DouyinCollector(
        browser_collect=lambda **_request: (_ for _ in ()).throw(
            RuntimeError("未找到可用的浏览器")
        )
    )
    with pytest.raises(DouyinError) as transport_error:
        misleading_generic._request_browser_result(ACCOUNT_URL, 30, None)

    assert unavailable_error.value.diagnostic_code == "BROWSER_UNAVAILABLE"
    assert transport_error.value.diagnostic_code == "BROWSER_TRANSPORT_FAILED"

def test_partial_gate_no_browser_required():
    from collectors.douyin import DouyinCollector

    post = DouyinCollector._build_post_raw(
        ACCOUNT_URL,
        {
            "aweme_id": "7001",
            "desc": "只有列表文案",
            "share_url": "https://www.douyin.com/video/7001",
        },
        source="list",
    )

    assert post["collection_status"] == "PARTIAL"

def test_douyin_supports_canonicalizable_profile_and_rejects_authority_data():
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(browser_fallback=False)

    assert collector.supports(
        "https://iesdouyin.com/user/example?token=QUERY#FRAGMENT"
    ) is True
    assert collector.supports(
        "https://user:pass@www.douyin.com/user/example"
    ) is False
    assert collector.supports("https://www.douyin.com:443/user/example") is False

def test_short_profile_url_resolves_once_from_sanitized_candidate(
    monkeypatch, tmp_path, capsys
):
    import collect
    from collectors.douyin import DouyinCollector

    safe_short_url = "https://v.douyin.com/AbC123/"
    canonical_profile_url = "https://www.douyin.com/user/resolved_account"

    class ShortLinkAdapter(DouyinCollector):
        def __init__(self):
            super().__init__(browser_fallback=False)
            self.resolution_calls = []
            self.account_calls = []

        def _resolve_final_url(self, url):
            self.resolution_calls.append(url)
            return (
                canonical_profile_url
                + "?token=REDIRECT_SECRET#REDIRECT_FRAGMENT_SECRET"
            )

        def check_access(self, url):
            self.account_calls.append(("access", url))
            return {"accessible": True}

        def collect_post_list(self, url, limit=30, date_range=None):
            self.account_calls.append(("list", url))
            return [{
                "platform": "douyin",
                "post_id": "7001",
                "post_url": "https://www.douyin.com/video/7001",
                "source_url": "https://www.douyin.com/video/7001",
                "collection_status": "SUCCESS",
            }]

        def collect_profile(self, url):
            self.account_calls.append(("profile", url))
            return {"platform": "douyin", "field_visibility": {}}

    adapter = ShortLinkAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        "https://v.douyin.com/AbC123/?token=SHORT_SECRET#SHORT_FRAGMENT_SECRET",
        out_dir=str(out),
    ) == 0

    assert adapter.resolution_calls == [safe_short_url]
    assert adapter.account_calls == [
        ("access", canonical_profile_url),
        ("list", canonical_profile_url),
        ("profile", canonical_profile_url),
    ]
    captured = capsys.readouterr()
    all_output = captured.out + captured.err
    for artifact in tmp_path.rglob("*"):
        if artifact.is_file():
            all_output += artifact.read_text(encoding="utf-8")
    assert "SHORT_SECRET" not in all_output
    assert "SHORT_FRAGMENT_SECRET" not in all_output
    assert "REDIRECT_SECRET" not in all_output
    assert "REDIRECT_FRAGMENT_SECRET" not in all_output

def test_docs_describe_zero_python_dependency_browser_fallback():
    """Public documentation states the implemented browser-fallback policy."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    usage = (root / "USAGE.md").read_text(encoding="utf-8")
    platform = (root / "skill/references/platforms/douyin.md").read_text(
        encoding="utf-8"
    )
    skill = (root / "skill/SKILL.md").read_text(encoding="utf-8")
    changelog = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    module_text = (
        root / "skill/scripts/collectors/douyin.py"
    ).read_text(encoding="utf-8")
    docs = "\n".join((readme, usage, platform, skill, changelog))

    assert "实验性支持" in readme
    assert "--no-browser-fallback" in usage
    assert "SOCIAL_BROWSER_FALLBACK" in usage
    assert "不新增 pip" in platform
    assert "临时用户目录" in platform
    assert "platforms/douyin.md" in skill
    bilibili = next(line for line in skill.splitlines() if line.startswith("| B站 |"))
    douyin = next(line for line in skill.splitlines() if line.startswith("| 抖音 |"))
    assert all(mode in bilibili for mode in ("公共采集", "有界完整采集", "可选授权会话"))
    assert all(mode in douyin for mode in ("公开 HTTP/SSR/临时浏览器", "本人 OpenAPI", "公开索引"))
    assert "条件支持" in douyin and "不得互相冒充" in douyin
    assert "SSR 缺失或作品列表结构无法识别" in platform
    assert "默认自动启动浏览器降级" in platform
    assert "--no-browser-fallback" in platform
    assert "BROWSER_UNAVAILABLE" in platform
    assert "SSR 作品列表缺失" not in docs
    assert "若 `RENDER_DATA` 存在但无法识别作品列表，仍返回 `PARSER_FAILED`" not in docs
    assert "仅在主页没有可解析的 `RENDER_DATA`" not in docs
    assert "B站遇到登录、验证、限流或访问限制时始终立即停止" in usage
    assert "同时禁止 B站和抖音" not in usage
    assert "Headless Chrome" not in skill
    assert "urllib-only" not in module_text
    assert "不模拟浏览器" not in module_text

def test_ssr_list_skips_invalid_ids_merges_duplicate_gaps_and_uses_item_urls():
    """Only numeric platform IDs may become posts; duplicate evidence fills gaps."""
    from collectors.douyin import DouyinCollector

    first = {
        "aweme_id": "7001",
        "author": {"sec_uid": "example"},
        "desc": "列表页可靠标题 #列表话题",
        "create_time": None,
        "video": {},
    }
    duplicate = {
        "aweme_id": "7001",
        "author": {"sec_uid": "example"},
        "desc": "后出现的冲突标题",
        "create_time": 1_700_000_000,
        "video": {"duration": 9_000},
    }
    invalid = {
        "author": {"sec_uid": "example"},
        "desc": "没有 ID，不能以主页充当作品证据",
    }
    collector = DouyinCollector(browser_fallback=False)
    collector._fetch = lambda _url: _ssr_html(
        {"user": {"post": {"data": [first, duplicate, invalid]}}}
    )

    posts = collector.collect_post_list(ACCOUNT_URL, limit=30)

    assert len(posts) == 1
    assert posts[0]["post_id"] == "7001"
    assert posts[0]["post_url"] == "https://www.douyin.com/video/7001"
    assert posts[0]["post_url"] != ACCOUNT_URL
    assert posts[0]["title"] == "列表页可靠标题 #列表话题"
    assert posts[0]["published_at"] is not None
    assert posts[0]["duration_seconds"] == 9

def test_detail_enrichment_is_bounded_preserves_list_evidence_and_records_outcomes(
    monkeypatch, tmp_path
):
    import collect

    class DetailAdapter:
        platform = "douyin"

        def __init__(self):
            self.detail_calls = []

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_profile(self, url):
            return {"platform": "douyin", "field_visibility": {}}

        def collect_post_list(self, url, limit=30, date_range=None):
            common = {
                "platform": "douyin",
                "collection_status": "SUCCESS",
                "platform_metrics": {"collection_source": "list"},
            }
            return [
                dict(
                    common,
                    post_id="7001",
                    post_url="https://www.douyin.com/video/7001",
                    title="列表标题",
                    published_at="2026-07-20T12:00:00+08:00",
                    duration_seconds=None,
                    hashtags=["列表话题"],
                ),
                dict(
                    common,
                    post_id="7002",
                    post_url="https://www.douyin.com/note/7002",
                    title="完整标题",
                    published_at="2026-07-21T12:00:00+08:00",
                    duration_seconds=8,
                    hashtags=["完整话题"],
                ),
                dict(
                    common,
                    post_id="7003",
                    post_url="https://www.douyin.com/video/7003",
                    title=None,
                    published_at="2026-07-22T12:00:00+08:00",
                    duration_seconds=9,
                    hashtags=["失败话题"],
                ),
                dict(
                    common,
                    post_id="7004",
                    post_url=ACCOUNT_URL,
                    title=None,
                    published_at=None,
                    duration_seconds=None,
                    hashtags=[],
                ),
            ]

        def collect_post_detail(self, post_url):
            self.detail_calls.append(post_url)
            if post_url.endswith("/7003"):
                raise RuntimeError("unsafe upstream body must not persist")
            return {
                "post_id": post_url.rsplit("/", 1)[-1],
                "title": "详情冲突标题",
                "published_at": "2026-07-19T12:00:00+08:00",
                "duration_seconds": 12,
                "hashtags": ["详情话题"],
            }

        def get_collection_coverage(self):
            return {}

    adapter = DetailAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        ACCOUNT_URL,
        out_dir=str(out),
        enrich_details=True,
    ) == 0

    assert adapter.detail_calls == [
        "https://www.douyin.com/video/7001",
        "https://www.douyin.com/video/7003",
    ]
    posts = [
        json.loads(line)
        for line in (out / "source" / "posts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert posts[0]["title"] == "列表标题"
    assert posts[0]["published_at"] == "2026-07-20T12:00:00+08:00"
    assert posts[0]["hashtags"] == ["列表话题"]
    assert posts[0]["duration_seconds"] == 12
    assert posts[0]["platform_metrics"]["detail_status"] == "SUCCESS"
    assert posts[1]["platform_metrics"]["detail_status"] == "NOT_NEEDED"
    assert posts[2]["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert posts[3]["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert posts[2]["collection_status"] == "PARTIAL"
    assert posts[3]["collection_status"] == "PARTIAL"
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["enrich_details"] is True
    assert task["task_status"] == "PARTIAL"
    assert task["stop_reason"] is None
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert "stage=collect_post_detail" in report
    assert "unsafe upstream body must not persist" not in report

def test_detail_enrichment_rejects_mismatched_detail_post_id():
    import collect

    class MismatchedDetailAdapter:
        def collect_post_detail(self, post_url):
            return {
                "post_id": "9999",
                "duration_seconds": 99,
                "title": "wrong item evidence",
            }

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "title": "list title",
        "published_at": "2026-07-20T10:00:00+08:00",
        "duration_seconds": None,
        "hashtags": ["list topic"],
        "collection_status": "SUCCESS",
    }
    errors = []

    unavailable = collect._enrich_douyin_details(
        MismatchedDetailAdapter(),
        [post],
        errors,
        "2026-07-24T10:00:00+08:00",
    )

    assert unavailable == 1
    assert post["duration_seconds"] is None
    assert post["title"] == "list title"
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert errors[0]["message"] == "作品详情补充不可用"

@pytest.mark.parametrize(
    "stop_reason",
    [
        "LOGIN_REQUIRED",
        "VERIFICATION_REQUIRED",
        "RATE_LIMITED",
        "ACCESS_RESTRICTED",
    ],
)
def test_detail_enrichment_circuit_breaks_on_platform_protection(stop_reason):
    import collect
    from collectors.douyin import DouyinError

    class ProtectedDetailAdapter:
        def __init__(self):
            self.calls = []

        def collect_post_detail(self, post_url):
            self.calls.append(post_url)
            raise DouyinError(stop_reason, "unsafe upstream protection text")

    posts = [
        {
            "platform": "douyin",
            "post_id": post_id,
            "post_url": f"https://www.douyin.com/video/{post_id}",
            "title": None,
            "published_at": None,
            "duration_seconds": None,
            "hashtags": [],
            "collection_status": "SUCCESS",
            "platform_metrics": {"collection_source": "list"},
        }
        for post_id in ("7001", "7002")
    ]
    errors = []
    adapter = ProtectedDetailAdapter()

    unavailable = collect._enrich_douyin_details(
        adapter,
        posts,
        errors,
        "2026-07-27T10:00:00+08:00",
    )

    assert unavailable == 2
    assert adapter.calls == ["https://www.douyin.com/video/7001"]
    assert len(errors) == 1
    assert errors[0]["stage"] == "collect_post_detail"
    assert errors[0]["error_code"] == stop_reason
    assert "unsafe upstream protection text" not in json.dumps(errors)
    assert posts[0]["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert posts[0]["platform_metrics"]["detail_attempted"] is True
    assert posts[0]["platform_metrics"]["detail_stop_reason"] == stop_reason
    assert posts[1]["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert posts[1]["platform_metrics"]["detail_attempted"] is False
    assert posts[1]["platform_metrics"]["detail_stop_reason"] == stop_reason

@pytest.mark.parametrize(
    "stop_reason",
    [
        "LOGIN_REQUIRED",
        "VERIFICATION_REQUIRED",
        "RATE_LIMITED",
        "ACCESS_RESTRICTED",
    ],
)
def test_detail_protection_stops_later_details_and_all_comments(
    monkeypatch, tmp_path, stop_reason
):
    import collect
    from collectors.douyin import DouyinError

    class ProtectedRunAdapter:
        platform = "douyin"

        def __init__(self):
            self.detail_calls = []
            self.comment_calls = []

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_profile(self, url):
            return {"platform": "douyin", "field_visibility": {}}

        def collect_post_list(self, url, limit=30, date_range=None):
            return [
                {
                    "platform": "douyin",
                    "post_id": post_id,
                    "post_url": f"https://www.douyin.com/video/{post_id}",
                    "title": None,
                    "published_at": None,
                    "duration_seconds": None,
                    "hashtags": [],
                    "collection_status": "SUCCESS",
                    "platform_metrics": {"collection_source": "list"},
                }
                for post_id in ("7001", "7002")
            ]

        def collect_post_detail(self, post_url):
            self.detail_calls.append(post_url)
            raise DouyinError(stop_reason, "unsafe protection response")

        def collect_comments(self, post_url, limit=20):
            self.comment_calls.append((post_url, limit))
            return [{"comment_id": "must-not-collect", "text": "unsafe"}]

        def get_collection_coverage(self):
            return {}

    adapter = ProtectedRunAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        ACCOUNT_URL,
        out_dir=str(out),
        enrich_details=True,
        include_comments=True,
    ) == 0

    assert adapter.detail_calls == ["https://www.douyin.com/video/7001"]
    assert adapter.comment_calls == []
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "PARTIAL"
    assert task["stop_reason"] == stop_reason
    assert task["comment_collection"] == {
        "attempted_posts": 0,
        "comments_collected": 0,
        "empty_results": 0,
        "failures": 0,
        "per_post_limit": 20,
    }
    assert (out / "source" / "comments.jsonl").read_text(encoding="utf-8") == ""
    posts = [
        json.loads(line)
        for line in (out / "source" / "posts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert posts[0]["platform_metrics"]["detail_attempted"] is True
    assert posts[1]["platform_metrics"]["detail_attempted"] is False
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert f"error_code={stop_reason}" in report
    assert "unsafe protection response" not in report

@pytest.mark.parametrize(
    "profile_stop_reason",
    [
        "LOGIN_REQUIRED",
        "VERIFICATION_REQUIRED",
        "RATE_LIMITED",
        "ACCESS_RESTRICTED",
    ],
)
def test_profile_protection_dominates_list_parser_failure_and_blocks_followups(
    monkeypatch, tmp_path, profile_stop_reason
):
    import collect
    from collectors.douyin import DouyinError

    partial_posts = [
        {
            "platform": "douyin",
            "post_id": post_id,
            "post_url": f"https://www.douyin.com/video/{post_id}",
            "title": None,
            "published_at": None,
            "duration_seconds": None,
            "hashtags": [],
            "collection_status": "SUCCESS",
            "platform_metrics": {"collection_source": "list"},
        }
        for post_id in ("7001", "7002")
    ]

    class ParserThenProtectedProfileAdapter:
        platform = "douyin"

        def __init__(self):
            self.detail_calls = []
            self.comment_calls = []

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_post_list(self, url, limit=30, date_range=None):
            raise DouyinError(
                "PARSER_FAILED",
                "unsafe list parser response",
                partial_posts=partial_posts,
            )

        def collect_profile(self, url):
            raise DouyinError(
                profile_stop_reason,
                "unsafe profile protection response",
            )

        def collect_post_detail(self, post_url):
            self.detail_calls.append(post_url)
            return {
                "post_id": post_url.rsplit("/", 1)[-1],
                "title": "must not fetch",
                "published_at": "2026-07-20T10:00:00+08:00",
                "duration_seconds": 1,
                "hashtags": [],
            }

        def collect_comments(self, post_url, limit=20):
            self.comment_calls.append((post_url, limit))
            return []

        def get_collection_coverage(self):
            return {}

    adapter = ParserThenProtectedProfileAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "profile-protection"

    assert collect.run(
        ACCOUNT_URL,
        out_dir=str(out),
        enrich_details=True,
        include_comments=True,
    ) == 0

    assert adapter.detail_calls == []
    assert adapter.comment_calls == []
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "PARTIAL"
    assert task["stop_reason"] == profile_stop_reason
    assert task["comment_collection"] == {
        "attempted_posts": 0,
        "comments_collected": 0,
        "empty_results": 0,
        "failures": 0,
        "per_post_limit": 20,
    }
    assert (out / "source" / "comments.jsonl").read_text(encoding="utf-8") == ""
    posts = [
        json.loads(line)
        for line in (out / "source" / "posts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert all(
        post["platform_metrics"]["detail_attempted"] is False
        and post["platform_metrics"]["detail_stop_reason"]
        == profile_stop_reason
        for post in posts
    )
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert "error_code=PARSER_FAILED" in report
    assert f"error_code={profile_stop_reason}" in report
    assert "unsafe list parser response" not in report
    assert "unsafe profile protection response" not in report

def test_douyin_detail_rejects_candidate_whose_id_does_not_match_url():
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(browser_fallback=False)
    collector._fetch = lambda _url: _ssr_html({
        "aweme": {"detail": dict(AWEME, aweme_id="9999", desc="wrong")},
        "analytics": {"aweme_id": "7001", "cursor": "unrelated"},
    })

    with pytest.raises(DouyinError) as exc_info:
        collector.collect_post_detail("https://www.douyin.com/video/7001")

    assert exc_info.value.stop_reason == "PARSER_FAILED"

def test_collect_post_detail_uses_one_browser_detail_fallback_after_ssr_parser_failure(
    monkeypatch,
):
    """Removing the parser-only browser fallback must make this test fail."""
    from collectors._douyin_browser_transport import DouyinBrowserResult
    from collectors.douyin import DouyinCollector

    calls = []

    def browser_detail(**request):
        calls.append(request)
        return DouyinBrowserResult(
            aweme_items=[
                {
                    "aweme_id": "7001",
                    "aweme_id_str": "7001",
                    "share_url": "https://www.douyin.com/video/7001",
                    "desc": "公开详情没有话题",
                    "text_extra": [],
                    "create_time": 1_700_000_000,
                    "statistics": {
                        "digg_count": 0,
                        "comment_count": None,
                    },
                    "video": {"duration": 0},
                    "_collection_source": "network",
                }
            ],
            source="network",
        )

    collector = DouyinCollector(browser_collect_detail=browser_detail)
    monkeypatch.setattr(collector, "_fetch", lambda _url: "<html>shell</html>")

    post = collector.collect_post_detail(
        "https://www.douyin.com/video/7001?secret=strip-me"
    )

    assert len(calls) == 1
    assert calls[0]["url"] == "https://www.douyin.com/video/7001"
    assert post["post_id"] == "7001"
    assert post["post_url"] == "https://www.douyin.com/video/7001"
    assert post["likes"] == 0
    assert post["comments"] is None
    assert post["views"] is None
    assert post["duration_seconds"] == 0
    assert post["hashtags"] == []
    assert post["collection_status"] == "SUCCESS"
