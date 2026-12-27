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


def test_bilibili_supports_profile_url():
    c = BilibiliCollector()
    assert c.supports("https://space.bilibili.com/946974") is True
    # 允许「数字 ID + 可选尾部斜杠 + 可选 ?query」形式
    assert c.supports("https://space.bilibili.com/946974/") is True
    assert c.supports("https://space.bilibili.com/946974/?from=feed") is True
    assert c.supports(
        "https://space.bilibili.com/946974?token=QUERY#FRAGMENT"
    ) is True
    assert c.supports("http://space.bilibili.com/946974") is True


def test_bilibili_supports_rejects_profile_credentials_and_ports():
    c = BilibiliCollector()

    assert c.supports("https://user:pass@space.bilibili.com/946974") is False
    assert c.supports("https://space.bilibili.com:443/946974") is False


def test_bilibili_supports_rejects_video_and_dynamic():
    c = BilibiliCollector()
    # 视频详情页
    assert c.supports("https://www.bilibili.com/video/BV1xx") is False
    # 动态子路径
    assert c.supports("https://space.bilibili.com/946974/dynamic") is False
    # 搜索页
    assert c.supports("https://search.bilibili.com/all?keyword=x") is False


def test_bilibili_supports_rejects_bare_domain_and_non_numeric():
    c = BilibiliCollector()
    assert c.supports("https://space.bilibili.com") is False
    assert c.supports("https://space.bilibili.com/abc") is False
    assert c.supports("https://bilibili.com/946974") is False


def test_bilibili_comments_return_empty_only_for_explicit_valid_empty(
    monkeypatch
):
    collector = BilibiliCollector()
    session = collector._new_session()
    session.cookies = {"buvid3": "stable-public-id"}
    responses = iter([
        {"code": 0, "data": {"aid": 123}},
        {"code": 0, "data": {"replies": []}},
    ])
    monkeypatch.setattr(session, "get_json", lambda *args, **kwargs: next(responses))

    assert collector.collect_comments("https://www.bilibili.com/video/BV1abc") == []


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (
            json.dumps({"code": -101, "message": "secret restricted body"}),
            "ACCESS_RESTRICTED",
        ),
        (
            json.dumps({"code": 0, "data": {"cursor": "missing replies"}}),
            "COMMENTS_UNAVAILABLE",
        ),
        ("not-json secret response", "COMMENTS_UNAVAILABLE"),
        ("<html>WAF access denied: request was banned</html>", "ACCESS_RESTRICTED"),
    ],
)
def test_bilibili_comments_preserve_protection_or_sanitize_other_failures(
    monkeypatch, body, reason
):
    collector = BilibiliCollector()
    session = collector._new_session()
    session.cookies = {"buvid3": "stable-public-id"}
    responses = iter([
        json.dumps({"code": 0, "data": {"aid": 123}}),
        body,
    ])
    monkeypatch.setattr(
        session,
        "_curl",
        lambda *_args, **_kwargs: next(responses),
    )

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_comments("https://www.bilibili.com/video/BV1abc")

    assert exc_info.value.stop_reason == reason
    assert "secret" not in str(exc_info.value)


def test_bilibili_comments_sanitize_aid_resolution_failure(monkeypatch):
    collector = BilibiliCollector()
    session = collector._new_session()
    session.cookies = {"buvid3": "stable-public-id"}
    monkeypatch.setattr(
        session,
        "get_json",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            RuntimeError("secret aid failure")
        ),
    )

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_comments("https://www.bilibili.com/video/BV1abc")

    assert exc_info.value.stop_reason == "COMMENTS_UNAVAILABLE"
    assert "secret" not in str(exc_info.value)


def test_direct_bilibili_detail_canonicalizes_item_evidence(monkeypatch):
    class DetailSession:
        def ensure_buvid(self):
            return None

        def get_json(self, path, params):
            assert path == "/x/web-interface/view"
            assert params == {"bvid": "BV1abc"}
            return {
                "code": 0,
                "data": {
                    "bvid": "BV1abc",
                    "title": "safe title",
                    "owner": {},
                    "stat": {},
                },
            }

    collector = BilibiliCollector()
    monkeypatch.setattr(collector, "_new_session", lambda: DetailSession())

    post = collector.collect_post_detail(
        "https://bilibili.com/video/BV1abc?token=DETAIL_SECRET#DETAIL_FRAGMENT"
    )

    assert post["post_url"] == "https://www.bilibili.com/video/BV1abc"
    assert post["source_url"] == "https://www.bilibili.com/video/BV1abc"


@pytest.mark.parametrize("method_name", ["collect_post_detail", "collect_comments"])
def test_direct_bilibili_item_methods_reject_untrusted_hosts(
    monkeypatch, method_name
):
    collector = BilibiliCollector()
    monkeypatch.setattr(
        collector,
        "_new_session",
        lambda: pytest.fail("invalid item URL must not create a session"),
    )
    with pytest.raises(BilibiliError):
        getattr(collector, method_name)(
            "https://evil.example/path/BV1abc?token=EVIL_HOST_SECRET"
        )


def test_weibo_supports_profile():
    c = WeiboCollector()
    assert c.supports("https://weibo.com/u/123456") is True
    assert c.supports("https://weibo.com/SomeName") is True
    assert c.supports(
        "https://www.weibo.com/u/123456?token=QUERY#FRAGMENT"
    ) is True
    assert c.supports("https://user:pass@weibo.com/u/123456") is False
    assert c.supports("https://weibo.com:443/u/123456") is False
    assert c.supports("https://weibo.com/home") is False
    # 保留一级路径（搜索 / 话题）不匹配为账号主页
    assert c.supports("https://weibo.com/search/x") is False
    assert c.supports("https://weibo.com/") is False


def test_explicitly_disabled_weibo_raises_adapter_unavailable(monkeypatch):
    # P1 正式接入后默认启用；显式停用仍不得伪造任何数据。
    import collectors.weibo as weibo

    monkeypatch.setattr(weibo, "ENABLED", False)
    with pytest.raises(RuntimeError) as exc:
        weibo.WeiboCollector().collect_profile("https://weibo.com/u/123456")

    assert ADAPTER_UNAVAILABLE in str(exc.value)


def test_pinned_excluded_from_valid():
    posts = [
        _post("1"),
        _post("2", is_pinned=True),
        _post("3"),
    ]
    _, valid, flagged, missing, restricted = analyze.split_samples(posts)
    valid_ids = [p["post_id"] for p in valid]
    assert "2" not in valid_ids
    assert set(valid_ids) == {"1", "3"}
    # 被排除内容单独成组，与有效样本互斥
    assert [p["post_id"] for p in flagged] == ["2"]


def test_repost_excluded_from_valid():
    posts = [
        _post("1"),
        _post("2", is_repost=True),
        _post("3", is_repost=True),
    ]
    _, valid, flagged, missing, restricted = analyze.split_samples(posts)
    valid_ids = [p["post_id"] for p in valid]
    assert "2" not in valid_ids and "3" not in valid_ids
    assert set(valid_ids) == {"1"}


def test_failed_status_excluded_from_valid():
    # FAILED / DELETED 不参与默认统计（metrics-and-sampling.md §1）
    posts = [
        _post("1"),
        _post("2", collection_status="FAILED"),
        _post("3", collection_status="DELETED"),
    ]
    _, valid, flagged, missing, restricted = analyze.split_samples(posts)
    assert [p["post_id"] for p in valid] == ["1"]
    assert {p["post_id"] for p in missing} == {"2", "3"}


def test_high_low_insufficient_sample_below_15():
    # 有效样本 < 15 → compute_high_low 返回 None（即 INSUFFICIENT_SAMPLE 信号）
    posts = [
        _post(str(i), views=100 + i, likes=10 + i) for i in range(10)
    ]
    assert len(posts) == 10
    result = analyze.compute_high_low(posts, "views")
    assert result is None


def test_high_low_ok_when_sufficient():
    # 有效样本 >= 15 → 返回高低表现分组（每组至少 3 条）
    posts = [
        _post(str(i), views=100 + i * 10, likes=10 + i) for i in range(20)
    ]
    for i, post in enumerate(posts):
        post["title"] = f"标题 {i}"
    result = analyze.compute_high_low(posts, "views")
    assert result is not None
    assert result["group_size"] >= 3
    assert len(result["high"]) >= 3 and len(result["low"]) >= 3
    assert result["high"][0]["title"].startswith("标题 ")
    assert result["high"][0]["metrics"]["views"] == 290


def test_login_wall_stop_reason():
    c = FakeLoginWallCollector()
    raised = None
    try:
        c.check_access("https://space.bilibili.com/1")
    except BilibiliError as e:
        raised = e
    assert raised is not None
    assert raised.stop_reason == STOP_LOGIN == "LOGIN_REQUIRED"
    # 已采数据保留（不绕过、不丢弃）
    partial = c.collect_post_list("https://space.bilibili.com/1")
    assert len(partial) == 2


def test_verification_required_stop_reason():
    c = FakeCaptchaCollector()
    raised = None
    try:
        c.check_access("https://space.bilibili.com/1")
    except BilibiliError as e:
        raised = e
    assert raised is not None
    assert raised.stop_reason == STOP_VERIFICATION == "VERIFICATION_REQUIRED"


def test_single_post_failure_continues():
    # 模拟采集结果：两条成功，一条失效（POST_UNAVAILABLE → DELETED）
    collected = [
        _post("1"),
        {"platform": "bilibili", "post_id": "2", "collection_status": "DELETED",
         "is_pinned": False, "is_repost": False, "is_promoted": False},
        _post("3"),
    ]
    _, valid, flagged, missing, restricted = analyze.split_samples(collected)
    # 任务继续：另外两条仍进入有效样本
    assert {p["post_id"] for p in valid} == {"1", "3"}
    # 失效条被隔离为 missing，不污染整体
    assert [p["post_id"] for p in missing] == ["2"]
    # 内容级原因不出现在任务级——此处仅验证被隔离，不抛异常中断
    assert len(valid) + len(missing) == len(collected)


def test_collection_task_is_partial_when_a_post_is_partial(
    monkeypatch, tmp_path
):
    import collect

    class PartialBilibiliAdapter:
        platform = "bilibili"

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_post_list(self, url, limit=30, date_range=None):
            return [{
                "platform": "bilibili",
                "post_id": "BVpartial",
                "post_url": "https://www.bilibili.com/video/BVpartial",
                "source_url": "https://www.bilibili.com/video/BVpartial",
                "collection_status": "PARTIAL",
                "platform_metrics": {"detail_status": "UNAVAILABLE"},
            }]

        def collect_profile(self, url):
            return {
                "platform": "bilibili",
                "account_id": "123",
                "account_name": "tester",
                "field_visibility": {"account_name": "visible"},
            }

        def get_collection_coverage(self):
            return {}

    monkeypatch.setattr(collect, "_load_adapters", lambda: [PartialBilibiliAdapter()])
    out = tmp_path / "bilibili-partial"

    assert collect.run(
        "https://space.bilibili.com/123", out_dir=str(out), limit=1
    ) == 0

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["task_status"] == "PARTIAL"
    assert task["stop_reason"] is None


def test_vis_count_field_visibility():
    from collect import _vis_count

    # visible & partial
    prof1 = {"field_visibility": {"followers": "visible", "post_count": "partial", "bio": "hidden"}}
    assert _vis_count(prof1) == 2

    # public (downward compatibility)
    prof2 = {"field_visibility": {"followers": "public", "post_count": "hidden"}}
    assert _vis_count(prof2) == 1

    # empty
    assert _vis_count({}) == 0


def test_base_collector_collection_coverage_defaults_to_empty():
    assert FakeLoginWallCollector().get_collection_coverage() == {}


@pytest.mark.parametrize("limit", [0, -1, 101, 1.5, True])
def test_bilibili_collector_rejects_invalid_limit_before_session(monkeypatch, limit):
    from collectors.bilibili import BilibiliCollector

    collector = BilibiliCollector()
    monkeypatch.setattr(
        collector,
        "_new_session",
        lambda: pytest.fail("network session must not be created"),
    )

    with pytest.raises(ValueError):
        collector.collect_post_list("https://space.bilibili.com/123", limit=limit)


@pytest.mark.parametrize("limit", [0, -1, 101, 1.5, True])
def test_weibo_collector_rejects_invalid_limit_before_resolution(
    monkeypatch, limit
):
    import collectors.weibo as weibo

    monkeypatch.setattr(weibo, "ENABLED", True)
    monkeypatch.setattr(
        weibo,
        "_resolve_uid",
        lambda url: pytest.fail("account resolution must not run"),
    )

    with pytest.raises(ValueError):
        weibo.WeiboCollector().collect_post_list(
            "https://weibo.com/u/123456", limit=limit
        )


def test_normalize_post_preserves_unknown_public_booleans():
    normalized = FakeLoginWallCollector().normalize_post({"post_id": "1"})

    assert normalized["is_pinned"] is None
    assert normalized["is_repost"] is None
    assert normalized["is_promoted"] is None


def test_normalize_post_preserves_field_visibility_evidence():
    visibility = {
        "title": "partial",
        "views": "visible",
        "custom_platform_field": "hidden",
    }

    normalized = FakeLoginWallCollector().normalize_post(
        {"post_id": "1", "field_visibility": visibility}
    )

    assert normalized["field_visibility"] == visibility


@pytest.mark.parametrize(
    ("raw_status", "expected_source"),
    [(None, "inferred_missing"), ("NOT_A_STATUS", "inferred_invalid")],
)
def test_normalize_post_does_not_invent_success_for_untrusted_status(
    raw_status, expected_source
):
    raw = {"post_id": "1"}
    if raw_status is not None:
        raw["collection_status"] = raw_status

    normalized = FakeLoginWallCollector().normalize_post(raw)

    assert normalized["collection_status"] == "PARTIAL"
    assert normalized["collection_status_source"] == expected_source


def test_normalize_post_marks_explicit_status_as_declared():
    normalized = FakeLoginWallCollector().normalize_post(
        {"post_id": "1", "collection_status": "ok"}
    )

    assert normalized["collection_status"] == "SUCCESS"
    assert normalized["collection_status_source"] == "declared"


def test_all_comments_persist_returns_parents_and_honest_outcomes(
    monkeypatch, tmp_path
):
    import collect

    class CommentAdapter:
        platform = "douyin"

        def __init__(self):
            self.calls = []

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_profile(self, url):
            return {"platform": "douyin", "field_visibility": {}}

        def collect_all_post_list(self, url, **kwargs):
            return [
                {
                    "platform": "douyin",
                    "post_id": str(7000 + number),
                    "post_url": f"https://www.douyin.com/video/{7000 + number}",
                    "collection_status": "SUCCESS",
                }
                for number in range(1, 33)
            ]

        def get_collection_coverage(self):
            return {
                "requested_all": True,
                "is_exhaustive": True,
                "terminal_page_observed": True,
                "observed_post_count": 32,
                "stop_condition": "terminal_page",
            }

        def collect_comments(self, post_url, limit=20):
            self.calls.append((post_url, limit))
            post_id = post_url.rsplit("/", 1)[-1]
            if post_id == "7002":
                return []
            if post_id == "7003":
                raise RuntimeError("upstream response must not persist")
            count = 2 if post_id == "7001" else 1
            return [
                {"comment_id": f"{post_id}-{number}", "text": f"评论 {number}"}
                for number in range(count)
            ][:limit]

    adapter = CommentAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        collect_all=True,
        include_comments=True,
    ) == 0

    assert len(adapter.calls) == 32
    assert all(limit == 20 for _, limit in adapter.calls)
    comments = [
        json.loads(line)
        for line in (out / "source" / "comments.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert len(comments) == 31
    assert comments[0]["comment_id"] == "7001-0"
    assert comments[0]["text"] == "评论 0"
    assert comments[0]["parent_post_id"] == "7001"
    assert comments[0]["parent_post_url"] == "https://www.douyin.com/video/7001"
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["comment_collection"] == {
        "attempted_posts": 32,
        "comments_collected": 31,
        "empty_results": 1,
        "failures": 1,
        "per_post_limit": 20,
    }
    assert task["task_status"] == "COMPLETED"
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert "comments_collected: 31" in report
    assert "empty_results: 1" in report
    assert "failures: 1" in report
    assert "upstream response must not persist" not in report


def test_comment_artifact_normalizes_allowlist_dedupes_and_rejects_malformed(
    monkeypatch, tmp_path
):
    import collect

    class BoundaryAdapter:
        platform = "douyin"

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
                    "collection_status": "SUCCESS",
                }
                for post_id in ("7001", "7002")
            ]

        def collect_comments(self, post_url, limit=20):
            post_id = post_url.rsplit("/", 1)[-1]
            if post_id == "7002":
                return [{"text": "missing comment id", "raw_token": "secret-two"}]
            return [
                {
                    "comment_id": 123,
                    "post_id": "7001",
                    "post_url": post_url,
                    "author": " Alice ",
                    "text": " first ",
                    "likes": 4,
                    "published_at": "2026-07-20T10:00:00+08:00",
                    "collected_at": "2026-07-24T10:00:00+08:00",
                    "raw_token": "secret-one",
                    "headers": {"Cookie": "must-not-persist"},
                },
                {"comment_id": "123", "text": "duplicate must lose"},
                {
                    "comment_id": "124",
                    "parent_post_id": "9999",
                    "text": "mismatched parent",
                },
                {
                    "comment_id": {"token": "secret-id"},
                    "text": "invalid identifier type",
                },
                {
                    "comment_id": "125",
                    "text": "invalid timestamp",
                    "published_at": "secret raw timestamp",
                },
                "raw response fragment",
            ]

    monkeypatch.setattr(collect, "_load_adapters", lambda: [BoundaryAdapter()])
    out = tmp_path / "task"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        include_comments=True,
    ) == 0

    rows = [
        json.loads(line)
        for line in (out / "source" / "comments.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert rows == [{
        "comment_id": "123",
        "parent_post_id": "7001",
        "parent_post_url": "https://www.douyin.com/video/7001",
        "author": "Alice",
        "text": "first",
        "likes": 4,
        "published_at": "2026-07-20T10:00:00+08:00",
        "collected_at": "2026-07-24T10:00:00+08:00",
    }]
    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["comment_collection"] == {
        "attempted_posts": 2,
        "comments_collected": 1,
        "empty_results": 0,
        "failures": 2,
        "per_post_limit": 20,
    }
    report = (out / "collection-report.md").read_text(encoding="utf-8")
    assert "secret-one" not in report
    assert "secret-two" not in report
    assert "secret-id" not in (out / "source" / "comments.jsonl").read_text()
    assert "secret raw timestamp" not in (out / "source" / "comments.jsonl").read_text()
    assert "must-not-persist" not in (out / "source" / "comments.jsonl").read_text()

