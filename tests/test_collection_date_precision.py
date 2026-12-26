"""Calendar windows require evidence before a row consumes the sample limit."""
import json

import collect
from collectors.weibo import WeiboCollector
from collectors.xiaohongshu import XiaohongshuCollector

START = "2026-01-02T00:00:00+08:00"
END = "2026-01-02T23:59:59+08:00"


def test_weibo_explicit_window_seals_known_post_not_yearless_guess(monkeypatch, tmp_path):
    from datetime import datetime
    from collectors import weibo

    year = datetime.now(weibo.BEIJING_TZ).year
    url = "https://weibo.com/u/123456"
    records = [
        {"id": "111", "created_at": "01-02", "text": "year unavailable"},
        {"id": "222", "created_at": f"{year}-01-01T16:01:00Z", "text": "exact"},
    ]

    def public_response(endpoint):
        if "mymblog" in endpoint:
            return {"data": {"list": records if "&page=1&" in endpoint else []}}
        return {"data": {"user": {"id": 123456, "screen_name": "test"}}}

    monkeypatch.setattr(weibo, "_http_get_json", public_response)
    monkeypatch.setattr(weibo.time, "sleep", lambda _: None)
    monkeypatch.setattr(collect, "_load_adapters", lambda: [WeiboCollector()])
    output = tmp_path / "explicit"
    assert collect.run(url, limit=1, out_dir=str(output), date_from=f"{year}-01-02",
                       date_to=f"{year}-01-02") == 0
    assert (output / ".complete").is_file()
    row = json.loads((output / "source/posts.jsonl").read_text())
    assert row["post_id"] == "222"
    assert row["published_at"] == f"{year}-01-02T00:01:00+08:00"
    assert json.loads((output / "task.json").read_text())["collected_count"] == 1
    assert WeiboCollector().collect_post_list(url, limit=1)[0]["post_id"] == "111"

    # An incomplete bounded sample must not turn into a completed task. Keep
    # only the supported row; preserve the reason even when no matches survive.
    for n, expected in ((2, ["222"]), (0, [])):
        if not n:
            records.pop()
        out = tmp_path / f"shortfall-{n}"
        collect.run(url, limit=2, out_dir=str(out), date_from=f"{year}-01-02",
                    date_to=f"{year}-01-02")
        assert (out / ".complete").is_file()
        task = json.loads((out / "task.json").read_text())
        assert task["task_status"] in ("PARTIAL", "FAILED")
        assert task["diagnostic_code"] == "PUBLICATION_DATE_UNKNOWN"
        assert [json.loads(line)["post_id"] for line in
                (out / "source/posts.jsonl").read_text().splitlines()] == expected


def test_xhs_unproven_time_cannot_displace_known_date(monkeypatch):
    url = "https://www.xiaohongshu.com/user/profile/5f2a1b3c4d5e6f708192a3b4"
    rows = [{"noteId": f"66aabbccddeeff001122334{i}", "time": stamp} for i, stamp in
            enumerate(("2026-01-02T08:17", "2026-01-02"))]
    c = XiaohongshuCollector()
    monkeypatch.setattr(c, "_page_state", lambda _: {"notes": rows})
    assert c.collect_post_list(url, 1)[0]["platform_metrics"]["published_at_precision"] == "unknown"
    result = c.collect_post_list(url, 1, date_range=(START, END))[0]
    assert result["post_id"] == rows[1]["noteId"]
    assert result["platform_metrics"]["published_at_precision"] == "date"

    import pytest
    from collectors.xiaohongshu import XiaohongshuError
    with pytest.raises(XiaohongshuError) as exc:
        c.collect_post_list(url, 2, date_range=(START, END))
    assert exc.value.diagnostic_code == "PUBLICATION_DATE_UNKNOWN"
    assert [p["post_id"] for p in exc.value.partial_posts] == [result["post_id"]]

    # A later visible observation of the same post can resolve the unknown one.
    rows[1]["noteId"] = rows[0]["noteId"]
    recovered = c.collect_post_list(url, 2, date_range=(START, END))
    assert len(recovered) == 1
    assert recovered[0]["platform_metrics"]["published_at_precision"] == "date"


def test_final_intersection_obeys_precision_and_default_zone():
    rows = [
        {"post_id": "unknown", "published_at": START, "published_at_precision": "unknown"},
        {"post_id": "legacy", "published_at": "2026-01-02T00:03:00"},
        {"post_id": "explicit", "published_at": "2026-01-01T16:03:00Z"},
        {"post_id": "override", "published_at": START, "published_at_precision": "datetime",
         "platform_metrics": {"published_at_precision": "unknown"}},
        {"post_id": "invalid", "published_at": "2026-01-02baddate"},
    ]
    assert collect._filter_by_date(rows, None, None) is rows
    assert [p["post_id"] for p in collect._filter_by_date(rows, START, END)] == ["legacy", "explicit"]
