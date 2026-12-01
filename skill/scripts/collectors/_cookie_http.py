"""Constrain the first hop and reject redirects for platform Cookie requests."""
from __future__ import annotations

from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from .url_policy import sanitize_routing_url


_ALLOWED_HOSTS = {
    "weibo": frozenset({"weibo.com", "www.weibo.com"}),
    "xiaohongshu": frozenset({"xiaohongshu.com", "www.xiaohongshu.com"}),
}


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_platform_request(
    request: urllib.request.Request, *, platform: str, timeout: float
) -> Any:
    """Open one request; anonymous requests retain the default urllib behavior."""
    if not request.has_header("Cookie"):
        return urllib.request.urlopen(request, timeout=timeout)
    # Use the routing guard to validate authority, not to rewrite API queries.
    safe_url = sanitize_routing_url(request.full_url)
    if (
        safe_url is None
        or urllib.parse.urlsplit(safe_url).hostname
        not in _ALLOWED_HOSTS.get(platform, ())
    ):
        raise urllib.error.URLError("Cookie request target rejected")
    return urllib.request.build_opener(_RejectRedirects()).open(request, timeout=timeout)
