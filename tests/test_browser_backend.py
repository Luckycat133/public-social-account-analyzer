"""browser_backend 离线测试：仅验证跨平台探测与 WS 帧编解码，绝不真实启动浏览器。

运行：python tests/test_browser_backend.py
"""
import json
import os
import shutil
import socket
import subprocess
import sys
from collections import deque

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _d in (os.path.join(_REPO_ROOT, "skill", "scripts"), os.path.join(_REPO_ROOT, "scripts")):
    if os.path.isdir(_d) and _d not in sys.path:
        sys.path.insert(0, _d)

from collectors.browser_backend import (  # noqa: E402
    BrowserError,
    BrowserSession,
    _free_port,
    _platform_key,
    _WSClient,
    find_browser,
)


def _provision_owned_profile(session, tmp_path):
    profile = tmp_path / "profile"
    profile.mkdir()
    session._user_data_dir = str(profile)
    return str(profile)


# --------------------------------------------------------------------------
# 跨平台浏览器探测（find_browser）
# --------------------------------------------------------------------------
def test_find_browser_explicit(monkeypatch):
    assert find_browser("/some/explicit/chrome") == "/some/explicit/chrome"


def test_find_browser_env_override(monkeypatch):
    monkeypatch.setenv("BROWSER_BIN", "/env/chrome")
    monkeypatch.setattr("collectors.browser_backend.shutil.which", lambda _: None)
    monkeypatch.setattr("collectors.browser_backend.os.path.exists", lambda _: False)
    assert find_browser() == "/env/chrome"


def test_find_browser_darwin_via_absolute_path(monkeypatch):
    monkeypatch.setattr("collectors.browser_backend._platform_key", lambda: "darwin")
    monkeypatch.setenv("BROWSER_BIN", "")
    monkeypatch.setenv("CHROME_BIN", "")
    monkeypatch.setattr("collectors.browser_backend.shutil.which", lambda _: None)

    def _exists(p):
        return p == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

    monkeypatch.setattr("collectors.browser_backend.os.path.exists", _exists)
    assert (
        find_browser()
        == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    )


def test_find_browser_linux_via_path(monkeypatch):
    monkeypatch.setattr("collectors.browser_backend._platform_key", lambda: "linux")
    monkeypatch.setenv("BROWSER_BIN", "")
    monkeypatch.setenv("CHROME_BIN", "")
    monkeypatch.setattr("collectors.browser_backend.shutil.which", lambda _: None)

    def _exists(p):
        return p == "/usr/bin/google-chrome"

    monkeypatch.setattr("collectors.browser_backend.os.path.exists", _exists)
    assert find_browser() == "/usr/bin/google-chrome"


def test_find_browser_windows_path(monkeypatch):
    monkeypatch.setattr("collectors.browser_backend._platform_key", lambda: "windows")
    monkeypatch.setenv("BROWSER_BIN", "")
    monkeypatch.setenv("CHROME_BIN", "")
    monkeypatch.setattr("collectors.browser_backend.shutil.which", lambda _: None)

    def _exists(p):
        return p == r"C:\Program Files\Google\Chrome\Application\chrome.exe"

    monkeypatch.setattr("collectors.browser_backend.os.path.exists", _exists)
    assert find_browser() == r"C:\Program Files\Google\Chrome\Application\chrome.exe"


def test_find_browser_not_found(tmp_path, monkeypatch):
    monkeypatch.setenv("BROWSER_BIN", "")
    monkeypatch.setenv("CHROME_BIN", "")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    monkeypatch.setattr("collectors.browser_backend.shutil.which", lambda _: None)
    monkeypatch.setattr("collectors.browser_backend.os.path.exists", lambda _: False)
    assert find_browser() is None


def test_find_browser_uses_existing_playwright_managed_chromium(
    tmp_path, monkeypatch
):
    """A cached Playwright browser must not be misreported as unavailable."""
    browser = (
        tmp_path
        / "chromium-1234"
        / "chrome-linux64"
        / "chrome"
    )
    browser.parent.mkdir(parents=True)
    browser.write_bytes(b"browser")
    browser.chmod(0o755)
    real_access = os.access
    if not real_access(browser, os.X_OK):
        # Support basetemp on hardened noexec tmpfs mounts while still checking mode bits.
        monkeypatch.setattr(
            "collectors.browser_backend.os.access",
            lambda p, m: bool(os.stat(p).st_mode & 0o111)
            if m == os.X_OK
            else real_access(p, m),
        )

    monkeypatch.setattr("collectors.browser_backend._platform_key", lambda: "linux")
    monkeypatch.setenv("BROWSER_BIN", "")
    monkeypatch.setenv("CHROME_BIN", "")
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    monkeypatch.setattr("collectors.browser_backend.shutil.which", lambda _: None)
    monkeypatch.setattr(
        "collectors.browser_backend.os.path.exists", lambda _: False
    )

    assert find_browser() == str(browser)


def test_find_browsers_returns_every_usable_candidate_in_stable_order(
    tmp_path, monkeypatch
):
    import collectors.browser_backend as backend

    system_browser = tmp_path / "system-browser"
    playwright_browser = tmp_path / "playwright-browser"
    system_browser.write_bytes(b"system")
    playwright_browser.write_bytes(b"playwright")
    system_browser.chmod(0o755)
    playwright_browser.chmod(0o755)
    monkeypatch.setenv("BROWSER_BIN", "")
    monkeypatch.setenv("CHROME_BIN", "")
    monkeypatch.setattr(backend, "_platform_key", lambda: "linux")
    monkeypatch.setattr(backend, "_CANDIDATES", {"linux": [str(system_browser)]})
    monkeypatch.setattr(
        backend, "_find_playwright_browsers", lambda _platform: [str(playwright_browser)],
        raising=False,
    )

    assert backend.find_browsers() == [
        str(system_browser),
        str(playwright_browser),
    ]


def test_session_start_tries_next_discovered_browser_after_startup_failure(
    tmp_path, monkeypatch
):
    import collectors.browser_backend as backend

    bad = tmp_path / "bad-browser"
    good = tmp_path / "good-browser"
    bad.write_bytes(b"bad")
    good.write_bytes(b"good")
    bad.chmod(0o755)
    good.chmod(0o755)
    launched = []

    class FakeProc:
        def __init__(self):
            self.terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout):
            return 0

    monkeypatch.setattr(
        backend, "find_browsers", lambda explicit=None: [str(bad), str(good)],
        raising=False,
    )
    monkeypatch.setattr(backend, "find_browser", lambda explicit=None: str(bad))

    def fake_popen(args, **_kwargs):
        launched.append(args[0])\n        return FakeProc()
