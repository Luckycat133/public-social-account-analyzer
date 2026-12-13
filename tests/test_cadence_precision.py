"""Adapter timestamps are not necessarily observations of a publication time."""
import json

import pytest

from analysis import analyze, normalize, render_report
from collectors.weibo import _build_post_raw as weibo_post
from collectors.xiaohongshu import _raw_note as xhs_post


def _analyze(platform, stamps, **window):
    raw = []
    for index, stamp in enumerate(stamps, 1):
        pid = str(index) * 24
        if platform == "weibo":
            post = weibo_post(
                {"id": pid, "created_at": stamp, "play_count": 100, "attitudes_count": 3},
                "100",
            )
        else:
            post = xhs_post({"noteId": pid, "time": stamp, "viewCount": 100, "likedCount": 3})
        raw.append(json.dumps(post))
    profile = {"platform": platform}
    normalized = normalize.normalize_in_memory(profile, "\n".join(raw))
    return analyze.analyze_in_memory(profile, normalized.rows, window).analysis


@pytest.mark.parametrize(
    "platform, stamps",
    [
        ("weibo", ["10-03", "3小时前"]),
        ("xiaohongshu", ["2026-10-03T00:00:00", "2026-10-08T11:00:00"]),
    ],
)
def test_inferred_timestamps_preserve_evidence_not_frequency(platform, stamps):
    analysis = _analyze(platform, stamps)
    assert all(p["published_at"] and p["published_at_precision"] == "unknown"
               for p in analysis["posts"])
    assert analysis["metric_summary"]["likes"]["count"] == 2
    boundary = analysis["sample_boundary"]
    assert boundary["valid"] == 2
    assert boundary["time_range"]["content_earliest"] is None
    assert boundary["time_range"]["content_latest"] is None
    cadence = analysis["publish_cadence"]
    assert cadence["time_precision"] == {"datetime": 0, "date_only": 0, "unknown": 2}
    assert cadence["weekly_avg"] is None
    assert cadence["median_interval_hours"] is None
    assert cadence["longest_gap_hours"] is None
    assert cadence["coverage_days"] == 0
    assert cadence["monthly_distribution"] == {}
    md, html = render_report.build_publish_cadence(analysis)
    assert "未知" in md and "未知" in html
    assert "发布时间-播放量散点图" not in html


@pytest.mark.parametrize("unknown", ["2026-10-04T14:00:00", None])
def test_missing_precision_does_not_bridge_nonadjacent_posts(unknown):
    analysis = _analyze(
        "xiaohongshu", ["2026-10-03T09:00:00Z", unknown, "2026-10-05T09:00:00Z"]
    )
    cadence = analysis["publish_cadence"]
    assert cadence["total_posts"] == 3
    assert cadence["time_precision"] == {"datetime": 2, "date_only": 0, "unknown": 1}
    assert cadence["weekly_avg"] == 2
    assert cadence["monthly_distribution"] == {"2026-10": 2}
    assert sum(cadence["weekday_distribution"].values()) == 2
    assert cadence["median_interval_hours"] is None
    assert cadence["longest_gap_hours"] is None
    md, html = render_report.build_publish_cadence(analysis)
    assert "未知" in md and "未知" in html
    assert "峰值时段：17:00（2 条）\n" in md
    assert html.count("<circle ") == 2


def test_unknown_timestamp_cannot_satisfy_an_explicit_date_window():
    analysis = _analyze(
        "xiaohongshu",
        ["2026-10-03T09:00:00Z", "2026-10-03T14:00:00", "2026-10-04"],
        date_from="2026-10-01T00:00:00+08:00",
        date_to="2026-10-04T23:59:59+08:00",
    )
    assert analysis["sample_boundary"]["collected"] == 3
    assert analysis["sample_boundary"]["valid"] == 2
    assert analysis["sample_boundary"]["time_range"]["content_latest"] == "2026-10-04"
    cadence = analysis["publish_cadence"]
    assert cadence["time_precision"] == {"datetime": 1, "date_only": 1, "unknown": 0}
    assert cadence["hour_distribution"]["0"] == 0
    assert cadence["median_interval_hours"] is None
    _, html = render_report.build_publish_cadence(analysis)
    assert "发布时间-播放量散点图" not in html


def test_real_midnight_and_exact_intervals_survive_without_zero_count_peaks():
    analysis = _analyze("weibo", ["2026-10-03T00:00:00+08:00", "2026-10-04T00:00:00+08:00"])
    cadence = analysis["publish_cadence"]
    assert cadence["median_interval_hours"] == cadence["longest_gap_hours"] == 24
    assert cadence["hour_distribution"]["0"] == 2
    md, html = render_report.build_publish_cadence(analysis)
    assert "峰值时段：00:00（2 条）\n" in md
    assert html.count("<circle ") == 2


@pytest.mark.parametrize("platform", ["weibo", "xiaohongshu"])
def test_old_adapter_midnight_without_a_precision_marker_is_not_an_exact_time(platform):
    legacy = {
        "platform": platform, "post_id": "1", "collection_status": "SUCCESS",
        "published_at": "2026-10-03T00:00:00+08:00", "platform_metrics": {},
    }
    row, errors = normalize.normalize_post(legacy)
    assert not errors
    assert row["published_at"] == legacy["published_at"]
    assert row["published_at_precision"] == "unknown"
    analysis = analyze.analyze_in_memory({"platform": platform}, [row], {}).analysis
    assert analysis["publish_cadence"]["weekly_avg"] is None
    assert sum(analysis["publish_cadence"]["hour_distribution"].values()) == 0
