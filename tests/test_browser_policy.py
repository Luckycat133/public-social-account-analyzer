"""CLI browser permission is independent of explicit or cached credentials."""

from __future__ import annotations

import pytest

import collect
from collectors import bilibili, browser_backend, douyin, xiaohongshu
from collectors import _douyin_browser_transport as douyin_browser
from collectors.cookie_loader import save_cookie_records


URLS = {
    "douyin": "https://www.douyin.com/user/example",
    "bilibili": "https://space.bilibili.com/123456",
    "xiaohongshu": "https://www.xiaohongshu.com/user/profile/5f2a1b3c4d5e6f708192a3b4",
}


@pytest.mark.parametrize("platform", tuple(URLS))
@pytest.mark.parametrize("credential_source", ("none", "explicit", "same-cache", "other-cache"))
@pytest.mark.parametrize(
    ("cli", "environment", "enabled"),
    [(False, None, False), (False, "1", False), (None, "0", False),
     (True, "0", True), (None, "1", True), (None, None, True)],
    ids=("cli-disable", "cli-beats-enable-env", "env-disable",
         "cli-beats-disable-env", "env-enable", "collector-defaults"),
)
def test_cookie_source_cannot_expand_browser_permission(
    monkeypatch, tmp_path, capsys, platform, credential_source, cli, environment, enabled
):
    if environment is None:
        monkeypatch.delenv("SOCIAL_BROWSER_FALLBACK", raising=False)
    else:
        monkeypatch.setenv("SOCIAL_BROWSER_FALLBACK", environment)
    # An explicit global opt-out must beat even a legacy platform opt-in.
    monkeypatch.setenv("BILIBILI_BROWSER_FALLBACK", "1")
    monkeypatch.setattr(
        collect, "_repository_root_cookie_root",
        lambda: pytest.fail("must not inspect the operator's Cookie cache"),
    )
    cache = tmp_path / "isolated-cache"
    cache.mkdir()
    arguments = {}
    if credential_source != "none":
        cookie_platform = "weibo" if credential_source == "other-cache" else platform
        path = (tmp_path / "explicit.json" if credential_source == "explicit"
                else cache / f"{cookie_platform}-cookies.json")
        records = ({
            "name": "fixture_session", "value": "synthetic-policy-cookie",
            "domain": f".{cookie_platform}.com", "path": "/",
            "secure": True, "httpOnly": True,
        },)
        save_cookie_records(records, path, cookie_platform)
        if credential_source == "explicit":
            arguments[f"{platform}_cookie_file"] = str(path)

    browser_calls = []

    def forbidden_browser(*args, **kwargs):
        browser_calls.append("browser")
        raise RuntimeError("browser transport must stay disabled")

    monkeypatch.setattr(douyin_browser, "collect_account_page", forbidden_browser)
    monkeypatch.setattr(douyin_browser, "collect_post_page", forbidden_browser)
    monkeypatch.setattr(xiaohongshu, "_browser_rendered_html", forbidden_browser)
    monkeypatch.setattr(bilibili.Session, "_fetch_via_browser", forbidden_browser)
    monkeypatch.setattr(browser_backend.BrowserSession, "start", forbidden_browser)
    monkeypatch.setattr(xiaohongshu, "_http_get_text", lambda *args: "请登录后继续访问")
    monkeypatch.setattr(bilibili.Session, "_curl", lambda *args: '{"code": -412}')
    adapters = []
    load = collect._load_adapters

    def capture_adapters(**options):
        adapters.extend(load(**options))
        # Stop the command before any normal collection or workspace write.
        return []

    monkeypatch.setattr(collect, "_load_adapters", capture_adapters)
    output = tmp_path / "task"
    assert collect.run(
        URLS[platform], limit=1, out_dir=str(output), browser_fallback=cli,
        cookie_workspace_root=str(cache), **arguments,
    ) == 2
    by_platform = {adapter.platform: adapter for adapter in adapters}
    dy = by_platform["douyin"]
    xhs = by_platform["xiaohongshu"]
    bili = by_platform["bilibili"]._new_session()
    if not enabled:
        # Exercise actual fallback/restriction entry points, not only fields.
        with pytest.raises(douyin.DouyinError):
            dy._request_browser_result(URLS["douyin"], 1, None)
        with pytest.raises(xiaohongshu.XiaohongshuError):
            xhs._page_state(URLS["xiaohongshu"])
        with pytest.raises(bilibili.BilibiliError):
            bili.get_json("/x/web-interface/card", retry=1)
    assert browser_calls == []
    assert dy.browser_fallback is enabled
    assert xhs._browser_fallback is enabled
    assert bili._browser_fallback is enabled
    assert not output.exists()
    captured = capsys.readouterr()
    assert "synthetic-policy-cookie" not in captured.out + captured.err


@pytest.mark.parametrize("cli", (None, False, True))
def test_invalid_global_policy_fails_closed_even_with_cli_override(monkeypatch, tmp_path, cli):
    monkeypatch.setenv("SOCIAL_BROWSER_FALLBACK", "false")
    monkeypatch.setattr(
        collect, "_load_adapters",
        lambda **options: pytest.fail("invalid policy must not load adapters"),
    )
    assert collect.run(
        URLS["douyin"], limit=1, out_dir=str(tmp_path / "task"),
        browser_fallback=cli, cookie_workspace_root=str(tmp_path / "isolated-cache"),
    ) == 2
    assert not (tmp_path / "task").exists()
