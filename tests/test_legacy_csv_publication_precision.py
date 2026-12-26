"""Legacy CSV recovery must not upgrade explicit publication precision."""
import json

from analysis import analyze, normalize
from _collect_session import _parse_resume_posts


def test_resumed_csv_preserves_publication_precision_and_manual_bounds():
    profile = {"platform": "douyin", "account_id": "fixture", "account_name": "测试",
               "profile_url": "https://www.douyin.com/user/fixture"}
    csv_text = (
        "platform,post_id,published_at,published_at_precision,collection_status,views\n"
        "douyin,101,2027-01-03T00:00:00+08:00,date,SUCCESS,10\n"
        "douyin,102,2027-01-05T08:00:00,datetime,SUCCESS,20\n"
        "douyin,103,2027-01-09T07:00:00+08:00,unknown,SUCCESS,30\n"
    )
    old_rows = _parse_resume_posts(None, csv_text.encode("utf-8"))
    source_jsonl = "".join(json.dumps(row) + "\n" for row in old_rows)
    restored = _parse_resume_posts(source_jsonl.encode("utf-8"), None)
    assert restored == old_rows
    recovered = normalize.normalize_in_memory(profile, source_jsonl)
    assert [row["published_at_precision"] for row in recovered.rows] == [
        "date", "datetime", "unknown",
    ]
    result = analyze.analyze_in_memory(profile, recovered.rows, {"platform": "douyin"}).analysis
    cadence = result["publish_cadence"]
    assert cadence["coverage_days"] == 2
    assert sum(cadence["hour_distribution"].values()) == 1
    assert cadence["hour_distribution"]["8"] == 1
    assert cadence["median_interval_hours"] is None
    assert cadence["longest_gap_hours"] is None
    assert result["metric_summary"]["views"]["count"] == 3
    for lower, upper in [
        ("2027-01-05T08:00:00", "2027-01-05T08:00:00"),
        ("2027-01-05T00:00:00Z", "2027-01-10T00:00:00Z"),
    ]:
        report = analyze.analyze_in_memory(profile, recovered.rows, {
            "platform": "douyin", "date_from": lower, "date_to": upper,
        }).analysis
        assert [row["post_id"] for row in report["posts"]] == ["102"]


def test_csv_precision_does_not_override_nested_source_or_guess_missing():
    def row(**values):
        return normalize.normalize_post({
            "platform": "douyin", "post_id": "fixture", "published_at": "2027-01-03T00:00:00",
            **values,
        })[0]

    assert row(published_at_precision="date", platform_metrics={
        "published_at_precision": "datetime",
    })["published_at_precision"] == "datetime"
    assert row(published_at_precision="date", platform_metrics={
        "published_at_precision": None,
    })["published_at_precision"] == "datetime"
    assert row(published_at_precision="unrecognized")["published_at_precision"] == "datetime"
    assert row()["published_at_precision"] == "datetime"
