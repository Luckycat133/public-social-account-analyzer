"""Offline policy tests for Bilibili protection and transport handling."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path
import pytest
from collectors.bilibili import (
    BilibiliCollector,
    BilibiliError,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_ACCESS_RESTRICTED,
    STOP_LOGIN,
    STOP_NO_PUBLIC_CONTENT,
    STOP_PARSER_FAILED,
    STOP_VERIFICATION,
    Session,
)


def test_deleted_arc_post_is_marked_deleted_without_stopping_batch(monkeypatch):
    class DeletedDetailSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return True, None

        def discover_medialist(self, mid, limit):
            return []

        def discover_arc(self, mid, limit):
            return [
                {"bvid": "BVdeleted", "title": "old list title", "play": 1},
                {"bvid": "BVhealthy", "title": "list title", "play": 2},
            ]

        def get_json(self, path, params=None, **kwargs):
            if params["bvid"] == "BVdeleted":
                raise BilibiliError(
                    STOP_ACCOUNT_UNAVAILABLE,
                    "video was deleted",
                )
            return {
                "code": 0,
                "data": {
                    "bvid": "BVhealthy",
                    "title": "detail succeeds",
                    "pubdate": 200,
                    "stat": {
                        "view": 2,
                        "like": 1,
                        "reply": 0,
                        "favorite": 0,
                        "share": 0,
                        "coin": 0,
                        "danmaku": 0,
                    },
                },
            }

        def collect_tags(self, bvid):
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", DeletedDetailSession)

    posts = collector.collect_post_list(
        "https://space.bilibili.com/123", limit=2
    )

    by_id = {post["post_id"]: post for post in posts}
    assert by_id["BVdeleted"]["collection_status"] == "DELETED"
    assert by_id["BVdeleted"]["platform_metrics"]["detail_status"] == "DELETED"
    assert by_id["BVhealthy"]["collection_status"] == "SUCCESS"


def test_platform_protection_carries_posts_collected_before_the_stop(monkeypatch):
    class TagProtectionSession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return True, None

        def discover_medialist(self, mid, limit):
            return [
                {"bv_id": "BVone", "title": "one", "cnt_info": {"play": 1}},
                {"bv_id": "BVtwo", "title": "two", "cnt_info": {"play": 2}},
            ]

        def collect_tags(self, bvid):
            if bvid == "BVtwo":
                raise BilibiliError(STOP_ACCESS_RESTRICTED, "restricted")
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", TagProtectionSession)

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_post_list(
            "https://space.bilibili.com/123", limit=2
        )

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert [post["post_id"] for post in exc_info.value.partial_posts] == [
        "BVone",
        "BVtwo",
    ]
    assert [
        post["collection_status"] for post in exc_info.value.partial_posts
    ] == ["SUCCESS", "PARTIAL"]


def test_dynamic_page_protection_keeps_partial_cards_and_safe_diagnostic(
    monkeypatch,
):
    session = Session(browser_fallback=False)
    calls = 0

    def get_json(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {
                "code": 0,
                "data": {
                    "items": [{
                        "orig": None,
                        "modules": {
                            "module_author": {"pub_ts": 100},
                            "module_dynamic": {
                                "major": {
                                    "archive": {
                                        "bvid": "BVpartial",
                                        "title": "partial",
                                        "stat": {},
                                    }
                                }
                            },
                            "module_stat": {},
                        },
                    }],
                    "has_more": True,
                    "offset": "safe-in-memory-offset",
                },
            }
        raise BilibiliError(
            STOP_ACCESS_RESTRICTED,
            "SECRET_PLATFORM_BODY",
        )

    monkeypatch.setattr(session, "get_json", get_json)
    monkeypatch.setattr("collectors.bilibili.time.sleep", lambda _: None)

    with pytest.raises(BilibiliError) as exc_info:
        session.discover_dynamics("123", 2)

    assert exc_info.value.diagnostic_code == "BILIBILI_DYNAMIC_DISCOVERY"
    assert [card["bvid"] for card in exc_info.value.partial_entries] == [
        "BVpartial"
    ]


def test_comments_use_the_shared_task_session_for_view_and_reply(monkeypatch):
    collector = BilibiliCollector(browser_fallback=False)
    session = collector._new_session()
    session.cookies = {"buvid3": "stable-public-id"}
    calls: list[tuple[str, dict | None]] = []

    def get_json(path, params=None, **kwargs):
        calls.append((path, params))
        if path == "/x/web-interface/view":
            return {"code": 0, "data": {"aid": 123}}
        if path == "/x/v2/reply":
            return {"code": 0, "data": {"replies": []}}
        raise AssertionError(path)

    monkeypatch.setattr(session, "get_json", get_json)
    assert collector.collect_comments(
        "https://www.bilibili.com/video/BV1abc"
    ) == []
    assert calls == [
        ("/x/web-interface/view", {"bvid": "BV1abc"}),
        (
            "/x/v2/reply",
            {"type": 1, "oid": 123, "mode": 3, "next": 0},
        ),
    ]


def test_comments_preserve_verification_and_open_task_circuit(monkeypatch):
    collector = BilibiliCollector(browser_fallback=False)
    session = collector._new_session()
    session.cookies = {"buvid3": "stable-public-id"}
    calls: list[str] = []
    bodies = iter([
        json.dumps({"code": 0, "data": {"aid": 123}}),
        json.dumps({"code": -401, "message": "verification required"}),
    ])
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or next(bodies),
    )

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_comments("https://www.bilibili.com/video/BV1abc")

    assert exc_info.value.stop_reason == STOP_VERIFICATION
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or json.dumps({"code": 0}),
    )
    with pytest.raises(BilibiliError) as later:
        collector.collect_profile("https://space.bilibili.com/123")
    assert later.value.stop_reason == STOP_VERIFICATION
    assert len(calls) == 2


def test_comments_check_existing_task_circuit_before_any_network(monkeypatch):
    collector = BilibiliCollector(browser_fallback=False)
    session = collector._new_session()
    calls: list[str] = []
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: (
            calls.append(url)
            or json.dumps({"code": -412, "message": "request was banned"})
        ),
    )
    with pytest.raises(BilibiliError):
        session.get_json("/x/web-interface/card", retry=1)

    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or json.dumps({"code": 0}),
    )
    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_comments("https://www.bilibili.com/video/BV1abc")

    assert exc_info.value.stop_reason == STOP_ACCESS_RESTRICTED
    assert len(calls) == 1


def test_missing_wbi_keys_are_parser_failure_not_platform_protection(
    monkeypatch,
):
    session = Session(browser_fallback=False)
    calls: list[str] = []
    bodies = iter([
        json.dumps({"code": 0, "data": {}}),
        json.dumps({"code": 0, "data": {"ok": True}}),
    ])
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or next(bodies),
    )

    with pytest.raises(BilibiliError) as exc_info:
        session.get_json("/x/space/wbi/arc/search", wbi=True, retry=1)
    assert exc_info.value.stop_reason == STOP_PARSER_FAILED

    result = session.get_json("/x/web-interface/card", retry=1)
    assert result["data"]["ok"] is True
    assert len(calls) == 2


def test_search_response_protection_trips_circuit_even_outside_get_json(
    monkeypatch,
):
    session = Session(browser_fallback=False)
    responses = iter([
        {"code": 0, "data": {"card": {"name": "safe"}}},
        {"code": -401, "message": "verification required"},
    ])
    monkeypatch.setattr(session, "get_json", lambda *args, **kwargs: next(responses))

    with pytest.raises(BilibiliError) as exc_info:
        session.discover_search("123", "https://space.bilibili.com/123", 30)
    assert exc_info.value.stop_reason == STOP_VERIFICATION

    calls: list[str] = []
    monkeypatch.setattr(
        session,
        "_curl",
        lambda url, referer: calls.append(url) or json.dumps({"code": 0}),
    )
    with pytest.raises(BilibiliError) as later:
        Session.get_json(session, "/x/web-interface/card", retry=1)
    assert later.value.stop_reason == STOP_VERIFICATION
    assert calls == []


def test_local_empty_and_parser_states_do_not_claim_access_restriction(
    monkeypatch,
):
    session = Session(browser_fallback=False)
    monkeypatch.setattr(
        session,
        "get_json",
        lambda *args, **kwargs: {"code": 0, "data": {"card": {}}},
    )
    with pytest.raises(BilibiliError) as search_error:
        session.discover_search("123", "https://space.bilibili.com/123", 30)
    assert search_error.value.stop_reason == STOP_PARSER_FAILED

    class EmptySession:
        def ensure_buvid(self):
            return None

        def collect_pinned(self, mid):
            return None

        def discover_medialist(self, mid, limit):
            return []

        def discover_arc(self, mid, limit):
            return []

        def discover_search(self, mid, url, limit):
            return []

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", EmptySession)
    with pytest.raises(BilibiliError) as empty_error:
        collector.collect_post_list("https://space.bilibili.com/123")
    assert empty_error.value.stop_reason == STOP_NO_PUBLIC_CONTENT


def test_empty_view_payload_is_parser_failure(monkeypatch):
    class EmptyViewSession:
        def ensure_buvid(self):
            return None

        def get_json(self, path, params):
            return {"code": 0, "data": None}

    collector = BilibiliCollector(browser_fallback=False)
    monkeypatch.setattr(collector, "_new_session", EmptyViewSession)

    with pytest.raises(BilibiliError) as exc_info:
        collector.collect_post_detail("https://www.bilibili.com/video/BV1abc")

    assert exc_info.value.stop_reason == STOP_PARSER_FAILED


def test_usage_allows_bounded_task_retry_without_browser_fallback():
    usage = (
        Path(__file__).resolve().parents[1] / "USAGE.md"
    ).read_text(encoding="utf-8")

    assert "该参数同时显式启用 B站既有的浏览器传输层降级" not in usage
    assert "设置为 `1` 启用 B站 传输层浏览器降级重试机制" not in usage
    faq = usage.split("### Q3:", 1)[1].split("### Q4:", 1)[0]
    assert "立即停止" in faq
    assert "总尝试数最多" in faq
    assert "30 秒" in faq and "60 秒" in faq
    assert "不要轮换 `buvid`、出口 IP 或切换浏览器" in faq


def test_authoritative_docs_keep_bilibili_protection_and_comment_contracts_exact():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    skill = (root / "skill/SKILL.md").read_text(encoding="utf-8")
    bilibili = (
        root / "skill/references/platforms/bilibili.md"
    ).read_text(encoding="utf-8")
    douyin = (
        root / "skill/references/platforms/douyin.md"
    ).read_text(encoding="utf-8")
    exceptions = (
        root / "skill/references/exceptions.md"
    ).read_text(encoding="utf-8")

    assert "`--no-browser-fallback` 会同时禁止 B站和抖音" not in readme
    assert "`--no-browser-fallback` 同时禁止 B站和抖音" not in skill
    assert "同时禁止 B站和抖音启动浏览器" not in douyin
    assert "第 3 层：浏览器降级路径" not in bilibili
    assert "BILIBILI_BROWSER_FALLBACK=1" not in bilibili

    assert "B站" in readme and "平台保护" in readme and "立即停止" in readme
    assert "platforms/douyin.md" in skill
    assert "仅控制抖音" in douyin
    assert "第 3 层：平台保护停止策略" in bilibili
    assert "同一任务" in bilibili and "浏览器" in bilibili
    assert "COMMENTS_UNAVAILABLE" in exceptions
    assert "LOGIN_REQUIRED" in exceptions
    assert "VERIFICATION_REQUIRED" in exceptions
    assert "ACCESS_RESTRICTED" in exceptions
    assert "优先于此前的非平台保护原因" in exceptions


def test_cookie_curl_request_ignores_implicit_config(monkeypatch):
    """The actual Session request must opt out of user curlrc before any flag."""
    session = Session(cookie_records=({"name": "SESSDATA", "value": "offline-sentinel"},))
    commands = []
    inputs = []

    def run_curl(command, **kwargs):
        commands.append(command)
        inputs.append(kwargs.get("input"))
        assert kwargs.get("shell", False) is False
        return subprocess.CompletedProcess(command, 0, stdout='{"code":0,"data":{}}', stderr="")

    monkeypatch.setattr("collectors.bilibili.subprocess.run", run_curl)
    monkeypatch.setattr(session, "_throttle", lambda: None)
    assert session.get_json("/x/web-interface/card", params={"mid": "123"})["code"] == 0
    assert len(commands) == 1
    command = commands[0]
    assert command[:2] == ["curl", "-q"]
    assert "--compressed" in command and "--max-time" in command
    assert "-L" not in command and "--location" not in command
    assert "offline-sentinel" not in repr(command)
    assert "-b" not in command
    assert command[command.index("--config") + 1] == "-"
    assert inputs == ['cookie = "SESSDATA=offline-sentinel"\n']
    assert command[-1] == "https://api.bilibili.com/x/web-interface/card?mid=123"


@pytest.mark.parametrize("cookie_value", ['offline-"quoted"', r"offline-back\slash", r'offline-\"mixed', "offline spaces=+/%"])
def test_cookie_config_escapes_values_without_putting_them_in_argv(monkeypatch, cookie_value):
    session = Session(cookie_records=({"name": "SESSDATA", "value": cookie_value},))
    captured = []

    def run_curl(command, **kwargs):
        captured.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="response", stderr="")

    monkeypatch.setattr("collectors.bilibili.subprocess.run", run_curl)
    monkeypatch.setattr(session, "_throttle", lambda: None)
    assert session._curl("https://api.bilibili.com/x", "https://space.bilibili.com") == "response"
    command, kwargs = captured[0]
    assert cookie_value not in repr(command)
    # JSON shares the backslash/double-quote escaping for these ASCII fixtures.
    assert kwargs["input"] == "cookie = " + json.dumps("SESSDATA=" + cookie_value) + "\n"
    assert kwargs["text"] is True


@pytest.mark.parametrize("failure", ["timeout", "nonzero"])
def test_cookie_transport_errors_do_not_expose_cookie(monkeypatch, failure):
    import traceback

    sentinel = "offline-error-cookie-sentinel"
    session = Session(cookie_records=({"name": "SESSDATA", "value": sentinel},))
    commands = []

    def run_curl(command, **kwargs):
        commands.append(command)
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 10, output=sentinel, stderr=sentinel)
        return subprocess.CompletedProcess(command, 2, stdout=sentinel, stderr=sentinel)

    monkeypatch.setattr("collectors.bilibili.subprocess.run", run_curl)
    monkeypatch.setattr(session, "_throttle", lambda: None)
    with pytest.raises(BilibiliError) as raised:
        session._curl("https://api.bilibili.com/x", "https://space.bilibili.com")
    assert sentinel not in repr(commands)
    assert sentinel not in str(raised.value)
    assert sentinel not in "".join(traceback.format_exception(type(raised.value), raised.value, raised.value.__traceback__))


def test_anonymous_curl_request_does_not_add_stdin_config(monkeypatch):
    session = Session()
    captured = []

    def run_curl(command, **kwargs):
        captured.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="response", stderr="")

    monkeypatch.setattr("collectors.bilibili.subprocess.run", run_curl)
    monkeypatch.setattr(session, "_throttle", lambda: None)
    assert session._curl("https://api.bilibili.com/x", "https://space.bilibili.com") == "response"
    command, kwargs = captured[0]
    assert command[:2] == ["curl", "-q"]
    assert "--config" not in command and "-b" not in command
    assert "input" not in kwargs


@pytest.mark.parametrize("control", ["\n", "\r", "\t", "\x00", "\x7f"])
def test_cookie_control_characters_fail_without_starting_curl(monkeypatch, control):
    sentinel = "offline-invalid-cookie"
    session = Session(cookie_records=({"name": "SESSDATA", "value": sentinel + control + "payload"},))
    monkeypatch.setattr(session, "_throttle", lambda: None)
    monkeypatch.setattr("collectors.bilibili.subprocess.run", lambda *args, **kwargs: pytest.fail("invalid config must not reach curl"))
    with pytest.raises(BilibiliError) as raised:
        session._curl("https://api.bilibili.com/x", "https://space.bilibili.com")
    assert str(raised.value).endswith("B站请求传输失败")
    assert sentinel not in str(raised.value)

