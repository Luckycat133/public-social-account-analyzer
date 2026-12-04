"""Parse bounded user-supplied Douyin cookies without logging credentials."""

from __future__ import annotations

import os
from typing import Any

from .platform_cookies import load_platform_cookie_file, save_platform_cookie_file

_DOUYIN_DOMAIN = "douyin.com"
_DOUYIN_DOMAIN_ERROR = "Cookie 文件包含非抖音域记录"


class DouyinCookieError(ValueError):
    """Cookie input is missing or unsafe; messages never contain credentials."""


def load_douyin_cookie_file(path: str | os.PathLike[str]) -> tuple[dict[str, Any], ...]:
    """Load JSON export or Cookie-header text into sanitized CDP records."""
    return load_platform_cookie_file(
        path,
        _DOUYIN_DOMAIN,
        error_type=DouyinCookieError,
        domain_error_message=_DOUYIN_DOMAIN_ERROR,
    )


def save_douyin_cookie_file(
    records: tuple[dict[str, Any], ...],
    path: str | os.PathLike[str],
) -> None:
    """Persist a sanitized Douyin Cookie record tuple to ``path`` with mode 0600."""
    save_platform_cookie_file(
        records,
        path,
        allowed_domain=_DOUYIN_DOMAIN,
        error_type=DouyinCookieError,
        domain_error_message=_DOUYIN_DOMAIN_ERROR,
    )
