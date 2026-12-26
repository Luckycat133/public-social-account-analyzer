"""Constrain the first hop and reject redirects for platform Cookie requests."""

from __future__ import annotations

import math
from typing import Any, Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from ._constants import (
    STOP_ACCESS_RESTRICTED,
    STOP_ACCOUNT_UNAVAILABLE,
    STOP_LOGIN,
    STOP_RATE_LIMITED,
)
from .platform_cookies import cookie_header
from .url_policy import sanitize_routing_url


_ALLOWED_HOSTS = {
    "weibo": frozenset({"weibo.com", "www.weibo.com"}),
    "xiaohongshu": frozenset({"xiaohongshu.com", "www.xiaohongshu.com"}),
}


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request_carries_cookie(request: urllib.request.Request) -> bool:
    if request.has_header("Cookie"):
        return True
    header_items = getattr(request, "header_items", None)
    if callable(header_items):
        return any(key.lower() == "cookie" and bool(val) for key, val in header_items())
    return False


def _validate_positive_timeout(timeout: float | None) -> float | None:
    if timeout is None:
        return None
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("HTTP timeout must be a finite positive number")
    return float(timeout)


def open_platform_request(
    request: urllib.request.Request, *, platform: str, timeout: float
) -> Any:
    """Open one request; anonymous requests retain the default urllib behavior."""
    validated_timeout = _validate_positive_timeout(timeout)
    if not _request_carries_cookie(request):
        return urllib.request.urlopen(request, timeout=validated_timeout)
    # Use the routing guard to validate authority, not to rewrite API queries.
    safe_url = sanitize_routing_url(request.full_url)
    if (
        safe_url is None
        or urllib.parse.urlsplit(safe_url).hostname
        not in _ALLOWED_HOSTS.get(platform, ())
    ):
        raise urllib.error.URLError("Cookie request target rejected")
    return urllib.request.build_opener(_RejectRedirects()).open(request, timeout=validated_timeout)


MAX_HTTP_RESPONSE_BYTES = 16 * 1024 * 1024


def _read_bounded_bytes(response: Any, max_bytes: int = MAX_HTTP_RESPONSE_BYTES) -> bytes:
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    raw = response.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"HTTP response exceeded maximum size of {max_bytes} bytes")
    return raw


def fetch_platform_text(
    url: str,
    *,
    platform: str,
    headers: Mapping[str, str],
    cookie_records: tuple[dict[str, Any], ...] = (),
    timeout: float = 15,
    error_type: Callable[[str, str], Exception],
    platform_label: str,
    not_found_message: str | None = None,
    on_response: Callable[[Any], None] | None = None,
    max_bytes: int = MAX_HTTP_RESPONSE_BYTES,
) -> str:
    """Fetch UTF-8 text with bounded Cookie redirect isolation and safe error mapping."""
    request_headers = {
        key: val for key, val in headers.items() if key.lower() != "cookie"
    }
    encoded_cookie = cookie_header(cookie_records)
    if encoded_cookie is not None:
        request_headers["Cookie"] = encoded_cookie
    else:
        for key, val in headers.items():
            if key.lower() == "cookie" and val:
                request_headers["Cookie"] = val
                break
    request = urllib.request.Request(url, headers=request_headers)
    try:
        with open_platform_request(request, platform=platform, timeout=timeout) as response:
            if on_response is not None:
                on_response(response)
            return _read_bounded_bytes(response, max_bytes).decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        status_code = error.code
        try:
            error.close()
        except Exception:
            pass
        if status_code in (401, 403):
            raise error_type(
                STOP_LOGIN, f"{platform_label}要求登录或验证 (HTTP {status_code})"
            ) from None
        if status_code == 404 and not_found_message is not None:
            raise error_type(STOP_ACCOUNT_UNAVAILABLE, not_found_message) from None
        if status_code == 429:
            raise error_type(
                STOP_RATE_LIMITED, f"{platform_label}请求频率受限 (HTTP 429)"
            ) from None
        raise error_type(
            STOP_ACCESS_RESTRICTED,
            f"{platform_label}访问受限 (HTTP {status_code})",
        ) from None
    except urllib.error.URLError:
        raise error_type(
            STOP_ACCESS_RESTRICTED, f"{platform_label}网络不可达"
        ) from None
