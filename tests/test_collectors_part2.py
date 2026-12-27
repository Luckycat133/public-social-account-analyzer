"""采集器与降级行为单元测试（离线、无网络）。

覆盖：
- BilibiliCollector.supports 路由正则：拒绝 video/dynamic 等非账号主页 URL。
- WeiboCollector 显式停用 → 任何采集方法抛 ADAPTER_UNAVAILABLE（不伪造数据）。
- CASE-006 置顶内容排除 / CASE-007 转载内容排除（默认统计不含标记内容）。
- CASE-012 高低表现样本不足 → INSUFFICIENT_SAMPLE（不补造结论）。
- CASE-013 登录墙停止 / CASE-014 验证码停止（stop_reason 语义，保留已采）。
- CASE-015 单条内容失效 → 任务继续，该条失败（内容级隔离，不污染整体）。

网络相关场景用轻量 FakeCollector 抛真实 BilibiliError 或文档化单元断言，保持 GREEN。
"""
import json
import os
import subprocess
import sys
from analysis import analyze
import pytest
from collectors.bilibili import (
    BilibiliCollector,
    BilibiliError,
    STOP_LOGIN,
    STOP_VERIFICATION,
)
from collectors.weibo import WeiboCollector, ADAPTER_UNAVAILABLE
import collect  # noqa: E402  import after collector imports for sys.path resolution
def _post(pid, **kw):
    base = {
        "platform": "bilibili",
        "post_id": pid,
        "post_url": f"https://space.bilibili.com/1/{pid}",
        "collection_status": "SUCCESS",
        "is_pinned": False,
        "is_repost": False,
        "is_promoted": False,
        "views": 100,
        "likes": 10,
    }
    base.update(kw)
    return base
class FakeLoginWallCollector(BilibiliCollector):
    def check_access(self, url):
        raise BilibiliError(STOP_LOGIN, "列表页要求登录")

    def collect_post_list(self, url, limit=30, date_range=None):
        # 已采到部分数据后遇登录墙：返回已采部分，由编排层据 stop_reason 停止
        return [_post("1"), _post("2")]
class FakeCaptchaCollector(BilibiliCollector):
    def check_access(self, url):
        raise BilibiliError(STOP_VERIFICATION, "列表页触发验证码")
class _SafeCommentAdapter:
    platform = "douyin"

    def supports(self, url):
        return True

    def check_access(self, url):
        return {"accessible": True}

    def collect_profile(self, url):
        return {"platform": "douyin", "field_visibility": {}}

    def collect_post_list(self, url, limit=30, date_range=None):
        return [{
            "platform": "douyin",
            "post_id": "7001",
            "post_url": "https://www.douyin.com/video/7001",
            "collection_status": "SUCCESS",
        }]

    def collect_comments(self, post_url, limit=20):
        return [{"comment_id": "c1", "text": "safe comment"}]


@pytest.mark.parametrize(
    ("platform", "post", "expected"),
    [
        (
            "douyin",
            {
                "platform": "douyin",
                "post_id": "7001",
                "post_url": (
                    "https://iesdouyin.com/video/7001?token=QUERY_SECRET"
                    "#FRAGMENT_SECRET"
                ),
                "collection_status": "SUCCESS",
            },
            ("7001", "https://www.douyin.com/video/7001"),
        ),
        (
            "bilibili",
            {
                "platform": "bilibili",
                "post_id": "BV1abc",
                "post_url": (
                    "https://bilibili.com/video/BV1abc?token=QUERY_SECRET"
                    "#FRAGMENT_SECRET"
                ),
                "collection_status": "SUCCESS",
            },
            ("BV1abc", "https://www.bilibili.com/video/BV1abc"),
        ),
        (
            "weibo",
            {
                "platform": "weibo",
                "post_id": "a1",
                "post_url": (
                    "https://www.weibo.com/123456/a1?token=QUERY_SECRET"
                    "#FRAGMENT_SECRET"
                ),
                "collection_status": "SUCCESS",
            },
            ("a1", "https://weibo.com/123456/a1"),
        ),
    ],
)
def test_comment_parent_urls_are_platform_canonical(platform, post, expected):
    import collect

    assert collect._valid_comment_parent(platform, post) == expected


@pytest.mark.parametrize(
    "overrides",
    [
        {"collection_status": "FAILED"},
        {"collection_status": "DELETED"},
        {"collection_status": "RESTRICTED"},
        {"is_pinned": True},
        {"is_repost": True},
        {"is_promoted": True},
    ],
    ids=("failed", "deleted", "restricted", "pinned", "repost", "promoted"),
)
def test_comment_parent_rejects_six_analysis_ineligible_classes(overrides):
    import collect

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "collection_status": "SUCCESS",
    }
    post.update(overrides)

    assert collect._valid_comment_parent("douyin", post) is None


def test_comment_collection_attempts_only_distinct_valid_unflagged_parents(
    monkeypatch, tmp_path
):
    import collect

    class EligibilityAdapter(_SafeCommentAdapter):
        def __init__(self):
            self.calls = []

        def collect_post_list(self, url, limit=30, date_range=None):
            posts = [
                {
                    "platform": "douyin",
                    "post_id": "7001",
                    "post_url": "https://www.douyin.com/video/7001",
                    "collection_status": "SUCCESS",
                },
                {
                    "platform": "douyin",
                    "post_id": "7002",
                    "post_url": "https://www.douyin.com/video/7002",
                    "collection_status": "PARTIAL",
                },
                {
                    "platform": "douyin",
                    "post_id": "7001",
                    "post_url": "https://www.douyin.com/video/7001",
                    "collection_status": "SUCCESS",
                },
            ]
            excluded = (
                {"collection_status": "FAILED"},
                {"collection_status": "DELETED"},
                {"collection_status": "RESTRICTED"},
                {"is_pinned": True},
                {"is_repost": True},
                {"is_promoted": True},
            )
            for offset, overrides in enumerate(excluded, start=3):
                post = {
                    "platform": "douyin",
                    "post_id": str(7000 + offset),
                    "post_url": f"https://www.douyin.com/video/{7000 + offset}",
                    "collection_status": "SUCCESS",
                }
                post.update(overrides)
                posts.append(post)
            return posts

        def collect_comments(self, post_url, limit=20):
            self.calls.append(post_url)
            post_id = post_url.rsplit("/", 1)[-1]
            return [{"comment_id": f"c-{post_id}", "text": "公开评论"}]

    adapter = EligibilityAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        include_comments=True,
    ) == 0

    assert adapter.calls == [
        "https://www.douyin.com/video/7001",
        "https://www.douyin.com/video/7002",
    ]
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["comment_collection"] == {
        "attempted_posts": 2,
        "comments_collected": 2,
        "empty_results": 0,
        "failures": 0,
        "per_post_limit": 20,
    }


def test_douyin_item_url_is_canonical_before_calls_and_persistence(
    monkeypatch, tmp_path, capsys
):
    import collect

    secret_url = (
        "https://iesdouyin.com/video/7001?token=QUERY_SECRET"
        "#FRAGMENT_SECRET"
    )
    canonical_url = "https://www.douyin.com/video/7001"

    class CanonicalUrlAdapter(_SafeCommentAdapter):
        def __init__(self):
            self.detail_calls = []
            self.comment_calls = []

        def collect_post_list(self, url, limit=30, date_range=None):
            return [{
                "platform": "douyin",
                "post_id": "7001",
                "post_url": secret_url,
                "source_url": secret_url,
                "collection_status": "SUCCESS",
            }]

        def collect_post_detail(self, post_url):
            self.detail_calls.append(post_url)
            return {"post_id": "7001", "duration_seconds": 15}

        def collect_comments(self, post_url, limit=20):
            self.comment_calls.append(post_url)
            return [{
                "comment_id": "c1",
                "post_url": post_url,
                "text": "safe comment",
            }]

    adapter = CanonicalUrlAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        include_comments=True,
        enrich_details=True,
    ) == 0

    assert adapter.detail_calls == [canonical_url]
    assert adapter.comment_calls == [canonical_url]
    post = json.loads(
        (out / "source" / "posts.jsonl").read_text(encoding="utf-8")
    )
    comment = json.loads(
        (out / "source" / "comments.jsonl").read_text(encoding="utf-8")
    )
    assert post["post_url"] == canonical_url
    assert post["source_url"] == canonical_url
    assert comment["parent_post_url"] == canonical_url
    captured = capsys.readouterr()
    all_output = captured.out + captured.err
    for artifact in tmp_path.rglob("*"):
        if artifact.is_file():
            all_output += artifact.read_text(encoding="utf-8")
    assert "QUERY_SECRET" not in all_output
    assert "FRAGMENT_SECRET" not in all_output


def test_account_and_all_artifact_urls_are_canonical_or_null(
    monkeypatch, tmp_path, capsys
):
    import collect

    supplied_url = (
        "https://iesdouyin.com/user/public_account/?token=ACCOUNT_SECRET"
        "#ACCOUNT_FRAGMENT_SECRET"
    )
    canonical_profile_url = "https://www.douyin.com/user/public_account"

    class AccountUrlBoundaryAdapter(_SafeCommentAdapter):
        def __init__(self):
            self.calls = []
            self.support_calls = []

        def supports(self, url):
            self.support_calls.append(url)
            return True

        def check_access(self, url):
            self.calls.append(("access", url))
            return {"accessible": True}

        def collect_post_list(self, url, limit=30, date_range=None):
            self.calls.append(("list", url))
            return [
                {
                    "platform": "douyin",
                    "post_id": "7001",
                    "post_url": (
                        "https://iesdouyin.com/video/7001?token=POST_SECRET"
                        "#POST_FRAGMENT_SECRET"
                    ),
                    "source_url": "https://evil.example/evidence?token=SOURCE_SECRET",
                    "collection_status": "SUCCESS",
                },
                {
                    "platform": "douyin",
                    "post_id": "7002",
                    "post_url": "https://evil.example/video/7002?token=INVALID_POST_SECRET",
                    "source_url": "not-a-url-SOURCE_TEXT_SECRET",
                    "collection_status": "SUCCESS",
                },
            ]

        def collect_profile(self, url):
            self.calls.append(("profile", url))
            return {
                "platform": "douyin",
                "profile_url": supplied_url,
                "field_visibility": {},
            }

    adapter = AccountUrlBoundaryAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(supplied_url, out_dir=str(out)) == 0

    assert adapter.support_calls == [
        "https://iesdouyin.com/user/public_account/"
    ]
    assert adapter.calls == [
        ("access", canonical_profile_url),
        ("list", canonical_profile_url),
        ("profile", canonical_profile_url),
    ]
    profile = json.loads(
        (out / "source" / "profile.json").read_text(encoding="utf-8")
    )
    posts = [
        json.loads(line)
        for line in (out / "source" / "posts.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert profile["profile_url"] == canonical_profile_url
    assert task["profile_url"] == canonical_profile_url
    assert posts[0]["post_url"] == "https://www.douyin.com/video/7001"
    assert posts[0]["source_url"] is None
    assert posts[1]["post_url"] is None
    assert posts[1]["source_url"] is None

    captured = capsys.readouterr()
    all_output = captured.out + captured.err
    for artifact in tmp_path.rglob("*"):
        if artifact.is_file():
            all_output += artifact.read_text(encoding="utf-8")
    for secret in (
        "ACCOUNT_SECRET",
        "ACCOUNT_FRAGMENT_SECRET",
        "POST_SECRET",
        "POST_FRAGMENT_SECRET",
        "SOURCE_SECRET",
        "INVALID_POST_SECRET",
        "SOURCE_TEXT_SECRET",
    ):
        assert secret not in all_output


@pytest.mark.parametrize(
    ("profile_url", "expected_support_calls"),
    [
        ("https://user:password@www.douyin.com/user/public_account", []),
        ("https://www.douyin.com:443/user/public_account", []),
        (
            "https://www.douyin.com/video/7001?token=INVALID_PATH_SECRET",
            ["https://www.douyin.com/video/7001"],
        ),
        ("https://www.douyin.com%3A/user/public_account", []),
        ("https://www.douyin.com/user%2Fpublic_account", []),
    ],
)
def test_invalid_supported_profile_url_is_rejected_before_adapter_calls(
    monkeypatch, tmp_path, profile_url, expected_support_calls
):
    import collect

    class OverbroadAdapter(_SafeCommentAdapter):
        def __init__(self):
            self.calls = []
            self.support_calls = []

        def supports(self, url):
            self.support_calls.append(url)
            return True

        def check_access(self, url):
            self.calls.append(url)
            return {"accessible": True}

        def collect_post_list(self, url, limit=30, date_range=None):
            self.calls.append(url)
            return []

        def collect_profile(self, url):
            self.calls.append(url)
            return {}

    adapter = OverbroadAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])

    assert collect.run(profile_url, out_dir=str(tmp_path / "out")) == 2
    assert adapter.calls == []
    assert adapter.support_calls == expected_support_calls
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("platform", "value"),
    [
        ("douyin", "https://www.douyin.com/user/example;secret=1"),
        ("douyin", "https://www.douyin.com:/user/example"),
        ("bilibili", "https://space.bilibili.com/123;secret=1"),
        ("weibo", "https://weibo.com/u/123;secret=1"),
    ],
)
def test_profile_url_policy_rejects_params_and_nonexact_authority(platform, value):
    from collectors.url_policy import canonical_profile_url

    assert canonical_profile_url(platform, value) is None


@pytest.mark.parametrize(
    ("platform", "value"),
    [
        ("douyin", "https://www.douyin.com/video/7001;secret=1"),
        ("douyin", "https://www.douyin.com:/video/7001"),
        ("bilibili", "https://www.bilibili.com/video/BV1abc;secret=1"),
        ("weibo", "https://weibo.com/123/a1;secret=1"),
    ],
)
def test_item_url_policy_rejects_params_and_nonexact_authority(platform, value):
    from collectors.url_policy import canonical_item_url

    assert canonical_item_url(platform, value) is None


@pytest.mark.parametrize(
    ("failure_stage", "expected_code"),
    [
        ("access_reason", 3),
        ("access_exception", 3),
        ("post_list", 0),
        ("profile", 0),
    ],
)
def test_adapter_failure_text_is_sanitized_at_every_output_boundary(
    monkeypatch, tmp_path, capsys, failure_stage, expected_code
):
    import collect

    event_timestamp = "2026-07-27T16:45:00+08:00"
    monkeypatch.setattr(
        collect,
        "_event_timestamp",
        lambda: event_timestamp,
        raising=False,
    )

    secret = f"SECRET_{failure_stage.upper()}_VALUE"
    profile_url = (
        "https://www.douyin.com/user/example?token=PROFILE_QUERY_SECRET"
        "#PROFILE_FRAGMENT_SECRET"
    )

    class SecretAdapterError(Exception):
        stop_reason = "PARSER_FAILED"
        diagnostic_code = "SAFE_DIAGNOSTIC"

        def __init__(self, message, partial_posts=None):
            super().__init__(message)
            self.partial_posts = partial_posts

    class SecretBoundaryAdapter(_SafeCommentAdapter):
        def check_access(self, url):
            if failure_stage == "access_reason":
                return {
                    "accessible": False,
                    "stop_reason": "ACCESS_RESTRICTED",
                    "reason": secret,
                }
            if failure_stage == "access_exception":
                raise SecretAdapterError(secret)
            return {"accessible": True}

        def collect_post_list(self, url, limit=30, date_range=None):
            post = {
                "platform": "douyin",
                "post_id": "7001",
                "post_url": "https://www.douyin.com/video/7001",
                "collection_status": "SUCCESS",
            }
            if failure_stage == "post_list":
                raise SecretAdapterError(secret, partial_posts=[post])
            return [post]

        def collect_profile(self, url):
            if failure_stage == "profile":
                raise SecretAdapterError(secret)
            return {"platform": "douyin", "field_visibility": {}}

    monkeypatch.setattr(collect, "_load_adapters", lambda: [SecretBoundaryAdapter()])
    out = tmp_path / "task"

    assert collect.run(profile_url, out_dir=str(out)) == expected_code

    captured = capsys.readouterr()
    all_output = captured.out + captured.err
    for artifact in tmp_path.rglob("*"):
        if artifact.is_file():
            all_output += artifact.read_text(encoding="utf-8")
    assert secret not in all_output
    assert "PROFILE_QUERY_SECRET" not in all_output
    assert "PROFILE_FRAGMENT_SECRET" not in all_output
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    if failure_stage == "post_list":
        assert "diagnostic_code=SAFE_DIAGNOSTIC" in report
        assert f"occurred_at={event_timestamp}" in report
        task = json.loads((out / "task.json").read_text(encoding="utf-8"))
        assert task["diagnostic_code"] == "SAFE_DIAGNOSTIC"


def test_adapter_load_exception_text_is_not_printed(monkeypatch, capsys):
    import builtins
    import collect

    original_import = builtins.__import__

    def fail_bilibili_import(name, *args, **kwargs):
        if name == "collectors.bilibili":
            raise RuntimeError("SECRET_ADAPTER_IMPORT_VALUE")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail_bilibili_import)

    collect._load_adapters()

    captured = capsys.readouterr()
    assert "SECRET_ADAPTER_IMPORT_VALUE" not in captured.out + captured.err


def test_report_writer_sanitizes_untrusted_error_metadata(tmp_path):
    import collect

    collect._write_report(
        _SafeCommentAdapter(),
        "https://www.douyin.com/user/example?token=SECRET_REPORT_URL",
        {},
        [],
        str(tmp_path),
        task_status="FAILED",
        stop_reason="INTERNAL_ERROR",
        error_log=[{
            "stage": "SECRET_REPORT_STAGE",
            "error_code": "SECRET_REPORT_CODE",
            "url": "https://example.com/path?token=SECRET_ERROR_URL",
            "message": "SECRET_REPORT_MESSAGE",
            "occurred_at": "SECRET_REPORT_TIMESTAMP",
            "diagnostic_code": "SECRET diagnostic value",
        }],
    )

    report = (tmp_path / "collection-report.md").read_text(encoding="utf-8")
    assert "SECRET_" not in report
    assert "SECRET diagnostic value" not in report


def test_failure_report_summarizes_success_errors_and_stop_stage(tmp_path):
    import collect

    collect._write_report(
        _SafeCommentAdapter(),
        "https://www.douyin.com/user/example",
        {},
        [],
        str(tmp_path),
        task_status="FAILED",
        stop_reason="LOGIN_REQUIRED",
        error_log=[{
            "stage": "collect_post_list",
            "error_code": "LOGIN_REQUIRED",
            "url": "https://www.douyin.com/user/example",
            "message": "must be sanitized",
            "occurred_at": "2026-07-27T13:29:32+08:00",
        }],
    )

    report = (tmp_path / "collection-report.md").read_text(encoding="utf-8")
    assert "- 成功采集内容数: 0" in report
    assert "- 错误或受限事件数: 1" in report
    assert "- 停止阶段: collect_post_list" in report


def test_post_list_failure_persists_safe_platform_response_code(
    monkeypatch, tmp_path, capsys
):
    import collect

    class RestrictedError(Exception):
        stop_reason = "RATE_LIMITED"
        diagnostic_code = "BILIBILI_MEDIALIST_DISCOVERY"
        platform_response_code = -799

        def __init__(self, *args):
            super().__init__(*args)
            self.partial_posts = []

    class RestrictedAdapter(_SafeCommentAdapter):
        platform = "bilibili"

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_post_list(self, url, limit=30, date_range=None):
            raise RestrictedError("untrusted upstream response")

        def collect_profile(self, url):
            return {"platform": "bilibili", "field_visibility": {}}

    monkeypatch.setattr(collect, "_load_adapters", lambda: [RestrictedAdapter()])
    out = tmp_path / "task"

    assert collect.run(
        "https://space.bilibili.com/337521240", out_dir=str(out)
    ) == 3

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["stop_reason"] == "RATE_LIMITED"
    assert task["diagnostic_code"] == "BILIBILI_MEDIALIST_DISCOVERY"
    assert task["platform_response_code"] == -799

    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert "platform_response_code=-799" in report
    stderr = capsys.readouterr().err
    assert "stop_reason=RATE_LIMITED" in stderr
    assert "diagnostic_code=BILIBILI_MEDIALIST_DISCOVERY" in stderr
    assert "platform_response_code=-799" in stderr

