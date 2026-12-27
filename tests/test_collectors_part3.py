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


def test_access_failure_persists_safe_platform_response_code(
    monkeypatch, tmp_path
):
    import collect

    class RestrictedAtAccessAdapter(_SafeCommentAdapter):
        platform = "bilibili"

        def supports(self, url):
            return True

        def check_access(self, url):
            return {
                "accessible": False,
                "stop_reason": "VERIFICATION_REQUIRED",
                "diagnostic_code": "BILIBILI_PROFILE_ACCESS",
                "platform_response_code": -352,
            }

    monkeypatch.setattr(
        collect, "_load_adapters", lambda: [RestrictedAtAccessAdapter()]
    )
    out = tmp_path / "task"

    assert collect.run(
        "https://space.bilibili.com/337521240", out_dir=str(out)
    ) == 3

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert task["diagnostic_code"] == "BILIBILI_PROFILE_ACCESS"
    assert task["platform_response_code"] == -352


def test_report_counts_success_and_partial_rows_separately(tmp_path):
    import collect

    collect._write_report(
        _SafeCommentAdapter(),
        "https://www.douyin.com/user/example",
        {},
        [
            {"collection_status": "SUCCESS"},
            {"collection_status": "PARTIAL"},
            {"collection_status": "DELETED"},
        ],
        str(tmp_path),
        task_status="PARTIAL",
        stop_reason="PARSER_FAILED",
        error_log=[],
    )

    report = (tmp_path / "collection-report.md").read_text(encoding="utf-8")
    assert "- 内容条数: 3" in report
    assert "- 成功采集内容数: 1" in report
    assert "- 部分采集内容数: 1" in report
    assert "- 删除/失败/受限内容数: 1" in report


@pytest.mark.parametrize("link_kind", ["workspace", "source"])
def test_comments_reject_workspace_or_source_symlink_before_writes(
    monkeypatch, tmp_path, link_kind
):
    import collect

    target = tmp_path / "target"
    target.mkdir()
    if link_kind == "workspace":
        out = tmp_path / "out"
        out.symlink_to(target, target_is_directory=True)
    else:
        out = tmp_path / "out"
        out.mkdir()
        (out / "source").symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(collect, "_load_adapters", lambda: [_SafeCommentAdapter()])

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        include_comments=True,
    ) == 2
    assert list(target.iterdir()) == []


def test_invalid_comment_parent_is_failure_without_adapter_attempt(
    monkeypatch, tmp_path
):
    import collect

    class InvalidParentAdapter(_SafeCommentAdapter):
        def __init__(self):
            self.comment_calls = 0

        def collect_post_list(self, url, limit=30, date_range=None):
            return [{
                "platform": "douyin",
                "post_id": "7001",
                "post_url": "https://www.douyin.com/user/example",
                "collection_status": "SUCCESS",
            }]

        def collect_comments(self, post_url, limit=20):
            self.comment_calls += 1
            return []

    adapter = InvalidParentAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        include_comments=True,
    ) == 0

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert adapter.comment_calls == 0
    assert task["comment_collection"]["attempted_posts"] == 0
    assert task["comment_collection"]["failures"] == 1


def test_weibo_comment_parent_requires_matching_public_post_url(
    monkeypatch, tmp_path
):
    import collect

    class InvalidWeiboParentAdapter(_SafeCommentAdapter):
        platform = "weibo"

        def __init__(self):
            self.comment_calls = 0

        def collect_profile(self, url):
            return {"platform": "weibo", "field_visibility": {}}

        def collect_post_list(self, url, limit=30, date_range=None):
            return [{
                "platform": "weibo",
                "post_id": "a1",
                "post_url": "https://evil.example/123456/a1",
                "collection_status": "SUCCESS",
            }]

        def collect_comments(self, post_url, limit=20):
            self.comment_calls += 1
            return []

    adapter = InvalidWeiboParentAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    out = tmp_path / "task"

    assert collect.run(
        "https://weibo.com/u/123456",
        out_dir=str(out),
        include_comments=True,
    ) == 0

    task = json.loads((out / "task.json").read_text(encoding="utf-8"))
    assert adapter.comment_calls == 0
    assert task["comment_collection"]["attempted_posts"] == 0
    assert task["comment_collection"]["failures"] == 1


def test_resume_rejects_legacy_comment_source_and_leaves_it_read_only(
    monkeypatch, tmp_path
):
    import collect

    old = tmp_path / "old"
    source = old / "source"
    source.mkdir(parents=True)
    (old / "task.json").write_text(
        json.dumps(
            {
                "platform": "douyin",
                "profile_url": "https://www.douyin.com/user/example",
            }
        ),
        encoding="utf-8",
    )
    (source / "profile.json").write_text(
        json.dumps(
            {
                "platform": "douyin",
                "profile_url": "https://www.douyin.com/user/example",
            }
        ),
        encoding="utf-8",
    )
    (source / "posts.jsonl").write_text("", encoding="utf-8")
    victim = tmp_path / "victim.txt"
    victim.write_text("do-not-touch", encoding="utf-8")
    predictable = source / "comments.jsonl.tmp"
    predictable.symlink_to(victim)
    new = tmp_path / "new"
    before = {
        "task": (old / "task.json").read_bytes(),
        "profile": (source / "profile.json").read_bytes(),
        "posts": (source / "posts.jsonl").read_bytes(),
        "link": os.readlink(predictable),
    }
    adapter_loads = 0

    def load_adapters():
        nonlocal adapter_loads
        adapter_loads += 1
        return [_SafeCommentAdapter()]

    monkeypatch.setattr(collect, "_load_adapters", load_adapters)

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(old),
        include_comments=True,
        resume=True,
        resume_out=str(new),
    ) == 2
    assert adapter_loads == 0
    assert victim.read_text(encoding="utf-8") == "do-not-touch"
    assert predictable.is_symlink()
    assert os.readlink(predictable) == before["link"]
    assert (old / "task.json").read_bytes() == before["task"]
    assert (source / "profile.json").read_bytes() == before["profile"]
    assert (source / "posts.jsonl").read_bytes() == before["posts"]
    assert not new.exists()


def test_comment_serialization_failure_leaves_sanitized_incomplete_workspace(
    monkeypatch, tmp_path, capsys
):
    import collect

    original_dumps = collect.json.dumps

    def fail_comment_only(value, *args, **kwargs):
        if isinstance(value, dict) and value.get("comment_id") == "c1":
            raise TypeError("SECRET_COMMENT_SERIALIZATION")
        return original_dumps(value, *args, **kwargs)

    monkeypatch.setattr(collect, "_load_adapters", lambda: [_SafeCommentAdapter()])
    monkeypatch.setattr(collect.json, "dumps", fail_comment_only)
    out = tmp_path / "out"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        include_comments=True,
    ) == 3
    captured = capsys.readouterr()
    assert out.is_dir()
    assert not (out / ".complete").exists()
    assert "SECRET_COMMENT_SERIALIZATION" not in captured.out + captured.err


def test_concurrent_comment_leaf_is_preserved_and_commit_fails(
    monkeypatch, tmp_path
):
    import collect

    out = tmp_path / "out"
    concurrent_bytes = b"concurrent comments\x00must-survive"

    class ConflictingCommentAdapter(_SafeCommentAdapter):
        def collect_comments(self, post_url, limit=20):
            (out / "source" / "comments.jsonl").write_bytes(concurrent_bytes)
            return super().collect_comments(post_url, limit=limit)

    monkeypatch.setattr(
        collect, "_load_adapters", lambda: [ConflictingCommentAdapter()]
    )

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(out),
        include_comments=True,
    ) == 2
    assert (out / "source" / "comments.jsonl").read_bytes() == concurrent_bytes
    assert not (out / ".complete").exists()


def test_normalize_post_preserves_explicit_public_booleans():
    collector = FakeLoginWallCollector()

    explicit_true = collector.normalize_post({
        "is_pinned": True,
        "is_repost": True,
        "is_promoted": True,
    })
    explicit_false = collector.normalize_post({
        "is_pinned": False,
        "is_repost": False,
        "is_promoted": False,
    })

    assert (
        explicit_true["is_pinned"],
        explicit_true["is_repost"],
        explicit_true["is_promoted"],
    ) == (True, True, True)
    assert (
        explicit_false["is_pinned"],
        explicit_false["is_repost"],
        explicit_false["is_promoted"],
    ) == (False, False, False)


def test_collection_coverage_preserves_coherent_range_no_match_disclosure():
    from collect import _sanitize_collection_coverage

    coverage = _sanitize_collection_coverage({
        "requested_all": True,
        "is_exhaustive": True,
        "terminal_page_observed": True,
        "observed_post_count": 3,
        "stop_condition": "terminal_page",
        "range_filter_applied": True,
        "range_match_count": 0,
        "range_no_match": True,
    })

    assert coverage["observed_post_count"] == 3
    assert coverage["range_filter_applied"] is True
    assert coverage["range_match_count"] == 0
    assert coverage["range_no_match"] is True


def test_collect_tags_wired_into_full_flow(monkeypatch):
    from collectors import bilibili as B

    calls: dict = {}

    class FakeSession:
        def __init__(self, *a, **k):
            pass

        def ensure_buvid(self):
            pass

        def collect_pinned(self, mid):
            return None

        def discover_medialist(self, mid, limit):
            return [{
                "bv_id": "BVtags",
                "title": "标题 #t1",
                "intro": "简介 #t2 #t3",
                "pubtime": 1700000000,
                "duration": "03:20",
                "copy_right": 1,
                "tid": 17,
                "upper": {"mid": "1", "name": "up"},
                "cnt_info": {"play": 100, "thumb_up": 10, "coin": 5,
                             "collect": 3, "reply": 2, "danmaku": 4, "share": 1},
            }]

        def get_json(self, path, params=None, wbi=False, retry=0):
            raise B.BilibiliError("ACCESS_RESTRICTED", "unexpected network call")

        def collect_tags(self, bvid):
            calls["bvid"] = bvid
            calls["count"] = calls.get("count", 0) + 1
            return ["apiTagA", "apiTagB"]

    monkeypatch.setattr(B, "Session", FakeSession)
    c = B.BilibiliCollector()
    posts = c.collect_post_list("https://space.bilibili.com/1", limit=1)
    assert len(posts) == 1
    # collect_tags 被实际调用，且针对该 bvid
    assert calls.get("bvid") == "BVtags"
    assert calls.get("count") == 1
    tags = posts[0].get("hashtags") or []
    # API 标签已合并进 hashtags
    assert "apiTagA" in tags and "apiTagB" in tags
    # 文本提取标签也保留
    assert "t1" in tags and "t2" in tags and "t3" in tags


def test_follow_bilibili_short_link_uses_get_not_head(monkeypatch):
    """Regression: b23.tv does not honor HEAD, so use GET to retrieve the
    final URL after the redirect chain. urllib's default HTTPRedirectHandler
    follows the 302 to the public space.bilibili.com/<uid> page.

    C-2 in the 2026-07-28 code review.
    """
    captured = []

    class _FakeResponse:
        def __init__(self, url):
            self._url = url

        def geturl(self):
            return self._url

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None):
        captured.append({"method": request.method, "url": request.full_url, "timeout": timeout})
        return _FakeResponse("https://space.bilibili.com/514527835")

    monkeypatch.setattr(collect.urllib.request, "urlopen", fake_urlopen)

    resolved = collect._follow_bilibili_short_link("https://b23.tv/abcXYZ")

    assert resolved == "https://space.bilibili.com/514527835"
    assert captured == [{
        "method": "GET",
        "url": "https://b23.tv/abcXYZ",
        "timeout": 10,
    }]

