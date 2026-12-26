"""Offline production-call regressions through the real urllib opener chain."""
from email.message import Message
import io
import math
import socket
import traceback
import urllib.error
import urllib.parse
import urllib.request
import urllib.response

import pytest

from collectors import _cookie_http, _cookie_storage, weibo, xiaohongshu


_SENTINEL = "offline-cookie-sentinel-not-a-real-session"
_COOKIES = ({"name": "session", "value": _SENTINEL},)
_PLATFORMS = [
    (weibo, "https://weibo.com/ajax/profile/info?uid=123456", weibo.WeiboError),
    (xiaohongshu, "https://www.xiaohongshu.com/explore/0123456789abcdef", xiaohongshu.XiaohongshuError),
]


@pytest.fixture
def wire(monkeypatch):
    """Replace sockets only: keep urllib redirect/error/request processing real."""
    seen = []
    replies = []

    def no_network(*args, **kwargs):
        pytest.fail("This regression must never open a real socket")

    def open_response(handler, request):
        seen.append((request.full_url, request.get_header("Cookie")))
        code, location, body = replies.pop(0) if replies else (200, None, b"ok")
        headers = Message()
        if location is not None:
            headers["Location"] = location
        response = urllib.response.addinfourl(io.BytesIO(body), headers, request.full_url, code)
        response.msg = "offline response"
        return response

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})
    monkeypatch.setattr(urllib.request, "_opener", None)
    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", open_response)
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", open_response)
    return seen, replies


@pytest.mark.parametrize("module,url,error_type", _PLATFORMS)
@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("target_kind", ["cross_host", "downgrade", "same_origin", "loop"])
def test_cookie_requests_stop_before_any_redirect(module, url, error_type, code, target_kind, wire, caplog):
    seen, replies = wire
    targets = {
        "cross_host": "https://untrusted.invalid/collect",
        "downgrade": url.replace("https:", "http:", 1),
        "same_origin": url + "&page=2",
        "loop": url,
    }
    target = targets[target_kind]
    replies.append((code, target, b""))
    failure = None
    try:
        module._http_get_text(url, _COOKIES)
    except error_type as error:
        failure = error
    assert seen == [(url, "session=" + _SENTINEL)]
    assert failure is not None
    assert failure.stop_reason == module.ACCESS_RESTRICTED
    assert "HTTP " + str(code) in str(failure)
    assert _SENTINEL not in "".join(traceback.format_exception(type(failure), failure, failure.__traceback__))
    assert _SENTINEL not in caplog.text
    # Credential requests must not install or use the global default opener.
    assert urllib.request._opener is None


@pytest.mark.parametrize("module,url,error_type", _PLATFORMS)
@pytest.mark.parametrize("invalid_kind", ["http", "external", "suffix", "userinfo", "port", "subdomain"])
def test_cookie_requests_reject_initial_unsafe_authorities(module, url, error_type, invalid_kind, wire):
    seen, _ = wire
    host = urllib.parse.urlsplit(url).hostname
    invalid = {
        "http": url.replace("https:", "http:", 1),
        "external": "https://untrusted.invalid/page",
        "suffix": "https://" + host + ".untrusted.invalid/page",
        "userinfo": "https://" + host + "@untrusted.invalid/page",
        "port": "https://" + host + ":8443/page",
        "subdomain": "https://unapproved." + host + "/page",
    }[invalid_kind]
    failure = None
    try:
        module._http_get_text(invalid, _COOKIES)
    except error_type as error:
        failure = error
    assert seen == []
    assert failure is not None
    assert failure.stop_reason == module.ACCESS_RESTRICTED
    assert _SENTINEL not in str(failure)


@pytest.mark.parametrize("module,url,error_type", _PLATFORMS)
def test_cookie_request_keeps_original_query_and_normal_response(module, url, error_type, wire):
    seen, replies = wire
    url += ("&" if "?" in url else "?") + "q=encoded%20value&cursor=2"
    replies.append((200, None, "合成公开页面".encode()))
    assert module._http_get_text(url, _COOKIES) == "合成公开页面"
    assert seen == [(url, "session=" + _SENTINEL)]
    assert urllib.request._opener is None


@pytest.mark.parametrize("module,url,error_type", _PLATFORMS)
@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_anonymous_requests_keep_default_redirect_behavior(module, url, error_type, code, wire):
    seen, replies = wire
    target = "http://untrusted.invalid/anonymous"
    replies.append((code, target, b""))
    # Python 3.9/3.10 do not implement 308 redirects; preserve that existing
    # anonymous error as well as the supported redirects on each runtime.
    if code == 308 and not hasattr(urllib.request.HTTPRedirectHandler, "http_error_308"):
        with pytest.raises(error_type) as raised:
            module._http_get_text(url)
        assert raised.value.stop_reason == module.ACCESS_RESTRICTED
        assert "HTTP 308" in str(raised.value)
        assert seen == [(url, None)]
    else:
        assert module._http_get_text(url) == "ok"
        assert seen == [(url, None), (target, None)]


@pytest.mark.parametrize("module,url,error_type", _PLATFORMS)
def test_anonymous_requests_keep_existing_initial_transport(module, url, error_type, wire):
    seen, _ = wire
    url = "http://untrusted.invalid/anonymous"
    assert module._http_get_text(url) == "ok"
    assert seen == [(url, None)]


@pytest.mark.parametrize("module,url,error_type", _PLATFORMS)
def test_public_collector_uses_cookie_redirect_boundary(module, url, error_type, wire):
    seen, replies = wire
    replies.append((302, "https://untrusted.invalid/collect", b""))
    if module is weibo:
        collector = weibo.WeiboCollector(cookie_records=_COOKIES)
        profile = "https://weibo.com/u/123456"
    else:
        collector = xiaohongshu.XiaohongshuCollector(cookie_records=_COOKIES, browser_fallback=False)
        profile = "https://www.xiaohongshu.com/user/profile/0123456789abcdef"
    with pytest.raises(error_type) as raised:
        collector.collect_profile(profile)
    assert len(seen) == 1
    assert seen[0][0].startswith("https://")
    assert seen[0][1] == "session=" + _SENTINEL
    assert raised.value.stop_reason == module.ACCESS_RESTRICTED
    assert _SENTINEL not in str(raised.value)


def test_fetch_platform_text_rejects_oversized_response(monkeypatch):
    class _OversizedResponse:
        def __init__(self, payload):
            self._buf = io.BytesIO(payload)

        def read(self, size=-1):
            return self._buf.read(size)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        _cookie_http,
        "open_platform_request",
        lambda request, *, platform, timeout: _OversizedResponse(b"x" * 32),
    )
    with pytest.raises(ValueError, match="exceeded maximum size"):
        _cookie_http.fetch_platform_text(
            "https://weibo.com/ajax/profile/info?uid=123456",
            platform="weibo",
            headers={},
            error_type=weibo.WeiboError,
            platform_label="微博",
            max_bytes=16,
        )


def test_cookie_http_rejects_nonfinite_timeout_and_closes_httperror_stream(monkeypatch):
    req = urllib.request.Request("https://weibo.com/ajax/profile/info?uid=123456")
    for bad_timeout in (0, -5, math.nan, math.inf, True):
        with pytest.raises(ValueError, match="timeout"):
            _cookie_http.open_platform_request(req, platform="weibo", timeout=bad_timeout)

    closed = []

    class _TrackableStream(io.BytesIO):
        def close(self):
            closed.append(True)
            super().close()

    def raise_429(request, *, platform, timeout):
        raise urllib.error.HTTPError(
            request.full_url, 429, "Too Many Requests", Message(), _TrackableStream(b"rate")
        )

    monkeypatch.setattr(_cookie_http, "open_platform_request", raise_429)
    with pytest.raises(weibo.WeiboError) as exc_info:
        _cookie_http.fetch_platform_text(
            "https://weibo.com/ajax/profile/info?uid=123456",
            platform="weibo",
            headers={"cookie": "stale=1"},
            cookie_records=_COOKIES,
            error_type=weibo.WeiboError,
            platform_label="微博",
        )
    assert exc_info.value.stop_reason == weibo.RATE_LIMITED
    assert closed == [True]


def test_cookie_storage_avoids_double_fd_close_on_surrogate_encode_error(tmp_path, monkeypatch):
    import os as _os

    real_close = _os.close
    closed_fds = []

    def tracking_close(fd):
        closed_fds.append(fd)
        return real_close(fd)

    monkeypatch.setattr(_cookie_storage.os, "close", tracking_close)
    target = tmp_path / "cookies.json"
    with pytest.raises(ValueError, match="写入失败"):
        _cookie_storage.atomic_write_private_text(
            target,
            "\ud800",
            error_type=ValueError,
            error_message="写入失败",
        )
    # os.fdopen owns and closes the descriptor once; os.close(fd) must not double-close it.
    assert closed_fds == []
    assert not target.exists()
    assert list(tmp_path.glob("*.tmp")) == []
