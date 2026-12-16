"""Destination preflight for the legacy report renderer."""

import json

from analysis import analyze, normalize, render_report


def test_dashboard_directory_does_not_overwrite_existing_markdown(tmp_path):
    source = tmp_path / "collection"
    source.mkdir()
    (source / "source").mkdir()
    profile = {"platform": "douyin", "account_id": "fixture", "account_name": "fixture",
               "profile_url": "https://www.douyin.com/user/fixture"}
    post = {
        "platform": "douyin", "post_id": "123", "post_url": "https://www.douyin.com/video/123",
        "published_at": "2027-01-03T08:00:00+08:00", "content_type": "video",
        "collection_status": "SUCCESS", "title": "new report", "views": 11,
    }
    normalized = normalize.normalize_in_memory(profile, json.dumps(post) + "\n")
    analysis = analyze.analyze_in_memory(profile, normalized.rows, {"platform": "douyin"})
    (source / "source" / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
    (source / "analysis.json").write_text(json.dumps(analysis.analysis), encoding="utf-8")
    (source / "normalized-posts.csv").write_text(normalized.csv_text, encoding="utf-8")

    output = tmp_path / "output"
    output.mkdir()
    markdown = output / "account-analysis-report.md"
    dashboard = output / "dashboard.html"
    old_report = b"# Previously verified report\r\n"
    markdown.write_bytes(old_report)
    dashboard.mkdir()
    args = ["--input", str(source), "--output", str(output)]
    assert render_report.main(args) == 2
    assert markdown.read_bytes() == old_report
    assert dashboard.is_dir()

    dashboard.rmdir()
    assert render_report.main(args) == 0
    assert markdown.read_bytes() != old_report
    assert dashboard.is_file()
