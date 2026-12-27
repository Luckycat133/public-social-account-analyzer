from __future__ import annotations

import copy
import csv
import json
from datetime import datetime
from pathlib import Path

import pytest

import collect
import collect_douyin_authorized as authorized
import immutable_workspace as immutable
import import_index_snapshot as importer
import run_pipeline
from analysis import analyze, normalize, render_report
from import_index_snapshot import EvidenceError
from tests._index_snapshot_helpers import (
    OBSERVED_AT,
    PROFILE_ID,
    PROFILE_URL,
    _account,
    _jingxuan_evidence,
    _search_evidence,
    _sealed_profile_collection,
)

def test_index_import_rejects_same_day_overlay_for_date_precision_snapshot(tmp_path):
    evidence = _search_evidence()
    evidence["snapshot_crawled_at"] = "2026-07-24"
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(evidence, ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(
        tmp_path,
        profile={"collected_at": "2026-07-24T23:00:00+08:00"},
    )
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="较新|时间"):
        importer.run(
            str(evidence_path),
            str(out),
            profile_collection_dir=str(profile_collection),
        )

    assert not out.exists()

def test_index_import_rejects_profile_overlay_without_source_task_id(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(
        tmp_path,
        task={"task_id": None},
    )
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="task_id"):
        importer.run(
            str(evidence_path),
            str(out),
            profile_collection_dir=str(profile_collection),
        )

    assert not out.exists()

def test_index_profile_overlay_nulls_do_not_erase_index_profile_values(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(
        tmp_path,
        profile={
            "bio": None,
            "followers": None,
            "platform_metrics": {
                "sec_uid": PROFILE_ID,
                "unique_id": "zgzfw-current",
                "total_likes": None,
            },
        },
    )
    out = tmp_path / "task"

    importer.run(
        str(evidence_path),
        str(out),
        profile_collection_dir=str(profile_collection),
    )

    profile = json.loads((out / "source" / "profile.json").read_text())
    task = json.loads((out / "task.json").read_text())
    assert profile["platform_metrics"]["total_likes"] == 73_000_000
    assert task["profile_overlay"]["field_sources"][
        "platform_metrics.total_likes"
    ] == "index_evidence"

def test_index_profile_overlay_provenance_reaches_analysis_and_report(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(tmp_path)
    collection = tmp_path / "collection"
    output = tmp_path / "analysis"
    importer.run(
        str(evidence_path),
        str(collection),
        profile_collection_dir=str(profile_collection),
    )

    run_pipeline.run_pipeline(str(collection), str(output))

    collection_task = json.loads((collection / "task.json").read_text())
    analysis = json.loads((output / "analysis.json").read_text())
    report = (output / "account-analysis-report.md").read_text()
    assert analysis["meta"]["profile_overlay"] == collection_task[
        "profile_overlay"
    ]
    assert "当前直连公开资料" in report
    assert "较旧索引作品" in report

def test_index_profile_overlay_rejects_cross_account_task_before_output(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(
        tmp_path,
        task={"profile_url": "https://www.douyin.com/user/another-account"},
    )
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="账号.*不一致"):
        importer.run(
            str(evidence_path),
            str(out),
            profile_collection_dir=str(profile_collection),
        )

    assert not out.exists()

def test_index_profile_overlay_rejects_authorized_owner_collection(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(
        tmp_path,
        task={"collection_source": "douyin_openapi_token_owner"},
    )
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="匿名公开采集"):
        importer.run(
            str(evidence_path),
            str(out),
            profile_collection_dir=str(profile_collection),
        )

    assert not out.exists()

def test_index_profile_overlay_rejects_conflicting_sec_uid_before_output(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(
        tmp_path,
        profile={
            "platform_metrics": {
                "sec_uid": "another-account",
                "unique_id": "zgzfw-current",
            }
        },
    )
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="绑定证据"):
        importer.run(
            str(evidence_path),
            str(out),
            profile_collection_dir=str(profile_collection),
        )

    assert not out.exists()

def test_index_profile_overlay_rejects_uncommitted_directory_before_output(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    uncommitted = tmp_path / "uncommitted"
    (uncommitted / "source").mkdir(parents=True)
    (uncommitted / "source" / "profile.json").write_text("{}")
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="已提交采集工作区"):
        importer.run(
            str(evidence_path),
            str(out),
            profile_collection_dir=str(uncommitted),
        )

    assert not out.exists()

def test_index_profile_overlay_rejects_tampered_commit_before_output(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    profile_collection, _ = _sealed_profile_collection(tmp_path)
    profile_path = profile_collection / "source" / "profile.json"
    profile_path.chmod(0o600)
    profile_path.write_text("{}", encoding="utf-8")
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="已提交采集工作区"):
        importer.run(
            str(evidence_path),
            str(out),
            profile_collection_dir=str(profile_collection),
        )

    assert not out.exists()

@pytest.mark.parametrize("goal", [123, "", " ", "x" * 501, "a\nb", "a\x00b"])
def test_index_rejects_invalid_goal_before_evidence_read_or_output(
    tmp_path, goal
):
    out = tmp_path / "task"

    with pytest.raises(importer.EvidenceError, match="analysis_goal"):
        importer.run(
            str(tmp_path / "missing-evidence.json"),
            str(out),
            analysis_goal=goal,
        )

    assert not out.exists()

def test_index_cli_forwards_analysis_goal_and_date_window(monkeypatch, capsys):
    captured = {}

    def fake_run(
        evidence,
        out,
        *,
        limit,
        analysis_goal,
        date_from,
        date_to,
        profile_collection_dir,
    ):
        captured.update(
            evidence=evidence,
            out=out,
            limit=limit,
            analysis_goal=analysis_goal,
            date_from=date_from,
            date_to=date_to,
            profile_collection_dir=profile_collection_dir,
        )
        return {
            "task_status": "PARTIAL",
            "stop_reason": "LOGIN_REQUIRED",
            "collected_count": 1,
            "collection_source": "douyin_search_index",
            "output_dir": out,
        }

    monkeypatch.setattr(importer, "run", fake_run)

    assert importer.main([
        "--evidence", "evidence.json",
        "--out", "task",
        "--analysis-goal", "分析公开索引",
        "--date-from", "2026-04-25",
        "--date-to", "2026-07-24",
        "--profile-from-collection", "profile-task",
    ]) == 0
    assert captured["analysis_goal"] == "分析公开索引"
    assert captured["date_from"] == "2026-04-25"
    assert captured["date_to"] == "2026-07-24"
    assert captured["profile_collection_dir"] == "profile-task"
    assert capsys.readouterr().err == ""

def test_index_refuses_existing_empty_workspace(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(json.dumps(_search_evidence()), encoding="utf-8")
    out = tmp_path / "task"
    out.mkdir()

    with pytest.raises(importer.EvidenceError, match="已存在|占用"):
        importer.run(str(evidence_path), str(out), limit=1)

    assert list(out.iterdir()) == []

def test_index_rejects_symlink_ancestor_without_writing_outside(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(json.dumps(_search_evidence()), encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    linked_parent = tmp_path / "linked"
    linked_parent.symlink_to(outside, target_is_directory=True)

    with pytest.raises(importer.EvidenceError, match="不安全|符号链接"):
        importer.run(str(evidence_path), str(linked_parent / "task"), limit=1)

    assert marker.read_text(encoding="utf-8") == "keep"
    assert sorted(path.name for path in outside.iterdir()) == ["keep.txt"]

def test_run_refuses_to_overwrite_nonempty_workspace(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(json.dumps(_search_evidence()), encoding="utf-8")
    out = tmp_path / "task"
    out.mkdir()
    (out / "keep.txt").write_text("user data", encoding="utf-8")

    with pytest.raises(importer.EvidenceError, match="非空"):
        importer.run(str(evidence_path), str(out), limit=30)

    assert (out / "keep.txt").read_text(encoding="utf-8") == "user data"

@pytest.mark.parametrize("limit", [0, 101, True])
def test_limit_must_be_an_integer_between_one_and_one_hundred(limit):
    with pytest.raises(importer.EvidenceError, match="limit"):
        importer.validate_evidence(_search_evidence(), limit=limit)

def test_normalize_preserves_index_provenance_columns():
    raw = importer.validate_evidence(_search_evidence(), limit=1)["posts"][0]

    row, errors = normalize.normalize_post(raw)

    assert errors == []
    assert row["collection_source"] == "douyin_search_index"
    assert row["platform_post_id_known"] is False
    assert row["local_record_key"] is True
    assert row["item_url_known"] is False
    assert row["source_rank"] == 1
    assert row["published_at_precision"] == "unknown"
    for field in (
        "collection_source",
        "platform_post_id_known",
        "local_record_key",
        "item_url_known",
        "source_rank",
        "published_at_precision",
    ):
        assert field in normalize.CSV_COLUMNS

def test_date_only_precision_does_not_fabricate_midnight_distribution():
    cadence = analyze.compute_cadence([
        {
            "published_at": datetime.fromisoformat("2026-07-18T00:00:00+08:00"),
            "published_at_precision": "date",
        }
    ])

    assert sum(cadence["hour_distribution"].values()) == 0
    assert cadence["time_precision"]["date_only"] == 1
    assert cadence["time_precision"]["datetime"] == 0
    assert "具体时段" in cadence["note"]
    assert analyze.format_published_at_for_boundary({
        "published_at": datetime.fromisoformat("2026-07-18T00:00:00+08:00"),
        "published_at_precision": "date",
    }) == "2026-07-18"

def test_missing_dates_do_not_fabricate_weekly_average():
    cadence = analyze.compute_cadence([
        {"published_at": None, "published_at_precision": "unknown"},
        {"published_at": None, "published_at_precision": "unknown"},
    ])

    assert cadence["weekly_avg"] is None
    assert cadence["coverage_weeks"] == 0

def test_nonexhaustive_index_keeps_date_counts_but_suppresses_cadence_claims():
    cadence = analyze.compute_cadence([
        {
            "published_at": datetime.fromisoformat("2026-07-01T09:00:00+08:00"),
            "published_at_precision": "datetime",
        },
        {
            "published_at": datetime.fromisoformat("2026-07-08T10:00:00+08:00"),
            "published_at_precision": "datetime",
        },
    ])

    restricted = analyze.restrict_nonexhaustive_index_cadence(cadence)

    assert sum(restricted["weekday_distribution"].values()) == 2
    assert restricted["weekly_avg"] is None
    assert restricted["median_interval_hours"] is None
    assert restricted["longest_gap_hours"] is None
    assert restricted["seasonal_intensity"] is None
    assert restricted["break_month_share"] is None
    assert restricted["cadence_inference_allowed"] is False
    assert "非穷尽索引样本" in restricted["note"]

def test_search_index_uses_visible_likes_not_inferred_total_engagement():
    raw = importer.validate_evidence(_search_evidence(), limit=2)["posts"]
    rows = [normalize.normalize_post(post)[0] for post in raw]
    posts = analyze.build_posts(rows)

    metric, note = analyze.choose_main_metric(None, posts)

    assert metric == "likes"
    assert "搜索索引" in note
    assert analyze.follower_based_ratio(posts[0], followers=22_000_000) is None

def test_analysis_record_keeps_title_and_does_not_claim_profile_as_item_url():
    raw = importer.validate_evidence(_search_evidence(), limit=1)["posts"][0]
    normalized = normalize.normalize_post(raw)[0]
    post = analyze.build_posts([normalized])[0]
    medians = analyze.compute_medians([post])

    record = analyze.build_post_records([post], medians, followers=None)[0]

    assert record["title"] == raw["title"]
    assert record["collection_source"] == "douyin_search_index"
    assert record["item_url_known"] is False
    assert record["post_url"] is None
    assert record["evidence_url"] == PROFILE_URL

def test_render_discloses_partial_index_source_and_suppresses_fake_item_links():
    analysis = {
        "meta": {
            "account_name": "中国政府网",
            "platform": "douyin",
            "profile_url": PROFILE_URL,
            "task_status": "PARTIAL",
            "stop_reason": "LOGIN_REQUIRED",
            "collection_source": "douyin_search_index",
            "snapshot_age_label": "约 6 个月前",
            "evidence_is_exhaustive": False,
        },
        "sample_boundary": {"valid": 1},
        "posts": [
            {
                "post_id": "idx-example",
                "post_url": None,
                "evidence_url": PROFILE_URL,
                "item_url_known": False,
            }
        ],
    }
    profile = {"profile_url": PROFILE_URL, "field_visibility": {}}

    task_md, _ = render_report.build_task_info(analysis, profile, [])
    limits_md, _ = render_report.build_sample_limits(analysis, profile)
    sources_md, _ = render_report.build_sources(analysis, profile)

    assert "PARTIAL" in task_md
    assert "LOGIN_REQUIRED" in task_md
    assert "douyin_search_index" in task_md
    assert "约 6 个月前" in task_md
    assert "索引快照" in limits_md and "非实时" in limits_md
    assert "idx-example" not in sources_md
    assert sources_md.count(PROFILE_URL) == 1

def test_search_index_runs_through_immutable_analysis_pipeline(tmp_path):
    evidence_path = tmp_path / "evidence.json"
    evidence_path.write_text(
        json.dumps(_search_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    out = tmp_path / "task"
    importer.run(str(evidence_path), str(out), limit=2)
    collection_digest = immutable.verify_committed_workspace(
        str(out), allowed_artifacts=importer._INDEX_ARTIFACTS
    )["commit_sha256"]
    derived = tmp_path / "analysis"

    result = run_pipeline.run_pipeline(str(out), str(derived))
    rows = list(
        csv.DictReader(
            (derived / "normalized-posts.csv").read_text(encoding="utf-8").splitlines()
        )
    )
    assert rows[0]["collection_source"] == "douyin_search_index"
    assert rows[0]["item_url_known"] == "false"
    assert result.task_status == "PARTIAL"
    assert immutable.verify_committed_workspace(
        str(out), allowed_artifacts=importer._INDEX_ARTIFACTS
    )["commit_sha256"] == collection_digest

    analysis = json.loads((derived / "analysis.json").read_text(encoding="utf-8"))
    assert analysis["meta"]["task_status"] == "PARTIAL"
    assert analysis["meta"]["collection_source"] == "douyin_search_index"
    assert analysis["meta"]["main_sort_metric"] == "likes"
    assert analysis["publish_cadence"]["weekly_avg"] is None
    assert analysis["publish_cadence"]["cadence_inference_allowed"] is False
    assert all(post["post_url"] is None for post in analysis["posts"])
    assert all(post["title"] for post in analysis["posts"])

    report = (derived / "account-analysis-report.md").read_text(encoding="utf-8")
    dashboard = (derived / "dashboard.html").read_text(encoding="utf-8")
    for rendered in (report, dashboard):
        assert "douyin_search_index" in rendered
        assert "PARTIAL" in rendered
        assert "非实时" in rendered
        assert "非穷尽索引样本" in rendered
    assert report.count(PROFILE_URL) >= 1
    assert "idx-" not in report.split("## 12. 来源链接", 1)[-1]

def test_profile_freshness_baseline_requires_observed_at():
    """I-4: _profile_freshness_baseline must raise EvidenceError, not KeyError,
    when the evidence dict is missing observed_at. The function is called
    from the profile-overlay path; if an internal caller passes an
    incomplete evidence dict, the failure must surface as the documented
    EvidenceError type, not an unhandled KeyError.
    """
    from import_index_snapshot import _profile_freshness_baseline, EvidenceError

    with pytest.raises(EvidenceError, match="observed_at"):
        _profile_freshness_baseline({})

    with pytest.raises(EvidenceError, match="observed_at"):
        _profile_freshness_baseline({"observed_at": None})

    with pytest.raises(EvidenceError, match="observed_at"):
        _profile_freshness_baseline({"observed_at": ""})

def test_profile_freshness_baseline_happy_path():
    """Sanity: the documented happy path still works after the defensive check."""
    from import_index_snapshot import _profile_freshness_baseline

    baseline = _profile_freshness_baseline(
        {"observed_at": "2026-07-01T12:00:00+08:00"}
    )
    assert baseline.tzinfo is not None
    assert baseline == datetime.fromisoformat("2026-07-01T12:00:00+08:00")

def test_canonical_url_normalizes_and_rejects_malformed_snapshots():
    assert importer._canonical_url("https://www.douyin.com/user/abc/", "profile_url") == (
        "https://www.douyin.com/user/abc"
    )
    for bad_url in (
        "http://www.douyin.com/user/abc",
        "https://www.douyin.com/user/abc?foo=1",
        "https://www.douyin.com:8443/user/abc",
        "https://evil.com/user/abc",
    ):
        with pytest.raises(importer.EvidenceError):
            importer._canonical_url(bad_url, "profile_url")

    bad_evidence = _jingxuan_evidence()
    bad_evidence["schema_version"] = 2
    with pytest.raises(importer.EvidenceError, match="schema_version"):
        importer.validate_evidence(bad_evidence)

def test_stratified_split_is_deterministic_and_disjoint():
    rows = [
        {"id": f"r-{i:02d}", "category": "a" if i % 2 == 0 else "b"}
        for i in range(10)
    ]
    val_a, test_a, detail_a = importer if False else __import__("split_dataset").stratified_split(
        rows, "category", 0.3, 42
    )
    val_b, test_b, detail_b = __import__("split_dataset").stratified_split(
        rows, "category", 0.3, 42
    )
    assert val_a == val_b and test_a == test_b and detail_a == detail_b
    ids_val = {r["id"] for r in val_a}
    ids_test = {r["id"] for r in test_a}
    assert not (ids_val & ids_test)
    assert ids_val | ids_test == {r["id"] for r in rows}
