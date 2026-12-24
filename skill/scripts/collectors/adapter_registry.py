"""Declarative construction of public-platform collectors.

The collection entry point owns routing; this registry owns only optional
adapter imports and their constructor settings.  Failed optional adapters are
reported by platform name without exposing exception text or session data.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any


CookieRecords = tuple[dict[str, Any], ...]


def _clone_cookie_records(records: Any) -> CookieRecords:
    if not isinstance(records, (tuple, list)):
        return ()
    return tuple(dict(item) if isinstance(item, dict) else item for item in records)


@dataclass(frozen=True)
class AdapterSettings:
    """Process-local collector settings assembled by the CLI entry point."""

    douyin_browser_fallback: bool = True
    bilibili_browser_fallback: bool | None = None
    xiaohongshu_browser_fallback: bool = True
    bilibili_cookie_records: CookieRecords = ()
    douyin_cookie_records: CookieRecords = ()
    weibo_cookie_records: CookieRecords = ()
    xiaohongshu_cookie_records: CookieRecords = ()


@dataclass(frozen=True)
class AdapterSpec:
    """One optional adapter module and its stable public platform name."""

    platform: str
    module_name: str
    class_name: str
    supports_browser_fallback: bool = True


@dataclass(frozen=True)
class AdapterLoadResult:
    adapters: tuple[object, ...]
    failures: tuple[str, ...]


ADAPTER_SPECS = (
    AdapterSpec("bilibili", "collectors.bilibili", "BilibiliCollector"),
    AdapterSpec("douyin", "collectors.douyin", "DouyinCollector"),
    AdapterSpec(
        "weibo",
        "collectors.weibo",
        "WeiboCollector",
        supports_browser_fallback=False,
    ),
    AdapterSpec("xiaohongshu", "collectors.xiaohongshu", "XiaohongshuCollector"),
)


def _constructor_kwargs(
    spec_or_platform: AdapterSpec | str, settings: AdapterSettings
) -> dict[str, Any]:
    if isinstance(spec_or_platform, AdapterSpec):
        platform = spec_or_platform.platform
        supports_fallback = spec_or_platform.supports_browser_fallback
    else:
        platform = spec_or_platform
        supports_fallback = platform != "weibo"

    kwargs: dict[str, Any] = {}
    cookie_attr = f"{platform}_cookie_records"
    if hasattr(settings, cookie_attr):
        kwargs["cookie_records"] = _clone_cookie_records(getattr(settings, cookie_attr))
    fallback_attr = f"{platform}_browser_fallback"
    if supports_fallback and hasattr(settings, fallback_attr):
        kwargs["browser_fallback"] = getattr(settings, fallback_attr)
    return kwargs


def load_adapters(settings: AdapterSettings) -> AdapterLoadResult:
    """Instantiate available adapters while retaining safe failure attribution."""
    adapters: list[object] = []
    failures: list[str] = []
    for spec in ADAPTER_SPECS:
        try:
            module = importlib.import_module(spec.module_name)
            collector_class = getattr(module, spec.class_name)
            if not callable(collector_class):
                raise TypeError("collector class is not callable")
            adapters.append(collector_class(**_constructor_kwargs(spec, settings)))
        except Exception:
            failures.append(spec.platform)
    return AdapterLoadResult(tuple(adapters), tuple(failures))
