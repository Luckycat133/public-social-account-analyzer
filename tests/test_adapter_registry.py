"""Adapter registry contracts for extensible, diagnosable collector loading."""

from __future__ import annotations

import types


def test_registry_loads_supported_collectors_and_reports_constructor_failures(
    monkeypatch,
):
    from collectors.adapter_registry import AdapterSettings, load_adapters
    import collectors.adapter_registry as registry

    class WorkingCollector:
        platform = "working"

        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class BrokenCollector:
        platform = "broken"

        def __init__(self, **kwargs):
            raise RuntimeError("private transport detail")

    modules = {
        "collectors.working": types.SimpleNamespace(WorkingCollector=WorkingCollector),
        "collectors.broken": types.SimpleNamespace(BrokenCollector=BrokenCollector),
    }
    monkeypatch.setattr(registry.importlib, "import_module", modules.__getitem__)
    monkeypatch.setattr(
        registry,
        "ADAPTER_SPECS",
        (
            registry.AdapterSpec("working", "collectors.working", "WorkingCollector"),
            registry.AdapterSpec("broken", "collectors.broken", "BrokenCollector"),
        ),
    )

    result = load_adapters(AdapterSettings())

    assert [adapter.platform for adapter in result.adapters] == ["working"]
    assert result.adapters[0].kwargs == {}
    assert result.failures == ("broken",)


def test_registry_clones_cookie_records_and_omits_weibo_browser_fallback(monkeypatch):
    from collectors.adapter_registry import AdapterSettings, load_adapters
    import collectors.adapter_registry as registry

    class FakeBili:
        platform = "bilibili"

        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class FakeWeibo:
        platform = "weibo"

        def __init__(self, **kwargs):
            self.kwargs = kwargs

    modules = {
        "collectors.bilibili": types.SimpleNamespace(BilibiliCollector=FakeBili),
        "collectors.weibo": types.SimpleNamespace(WeiboCollector=FakeWeibo),
    }
    monkeypatch.setattr(registry.importlib, "import_module", modules.__getitem__)
    monkeypatch.setattr(
        registry,
        "ADAPTER_SPECS",
        (
            registry.AdapterSpec("bilibili", "collectors.bilibili", "BilibiliCollector"),
            registry.AdapterSpec(
                "weibo",
                "collectors.weibo",
                "WeiboCollector",
                supports_browser_fallback=False,
            ),
        ),
    )
    raw_cookie = {"name": "SESSDATA", "value": "ephemeral"}
    settings = AdapterSettings(
        bilibili_browser_fallback=False,
        bilibili_cookie_records=(raw_cookie,),
        weibo_cookie_records=({"name": "SUB", "value": "tok"},),
    )
    loaded = load_adapters(settings)
    assert loaded.failures == ()
    bili, wb = loaded.adapters
    assert bili.kwargs["browser_fallback"] is False
    assert bili.kwargs["cookie_records"][0] == raw_cookie
    assert bili.kwargs["cookie_records"][0] is not raw_cookie
    assert "browser_fallback" not in wb.kwargs
    assert wb.kwargs["cookie_records"] == ({"name": "SUB", "value": "tok"},)
