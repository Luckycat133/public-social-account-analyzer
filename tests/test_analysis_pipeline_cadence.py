"""Sliced tests from tests/test_analysis_pipeline.py (part 3/5)."""
from __future__ import annotations
import pytest

from _analysis_pipeline_helpers import *  # noqa: F401,F403
import importlib
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
import pytest
from analysis import analyze
import immutable_workspace as workspace
from analysis import normalize
from analysis import render_report

@pytest.mark.parametrize("first,second,expected_weeks,expected_gap", [
    ("2026-12-25T23:59:00+08:00", "2027-01-02T00:01:00+08:00", 2, 168.03),
    ("2026-12-25T23:59:00+08:00", "2027-01-01T00:01:00+08:00", 1, 144.03),
    ("2026-12-25T23:59:00+08:00", "2027-01-09T00:01:00+08:00", 3, 336.03),
    ("2026-12-25", "2027-01-02", 2, None),
    ("2026-12-25T23:59:00+08:00", "2026-12-25T01:01:00+08:00", 1, 22.97),
    ("2026-12-24T23:50:00-05:00", "2027-01-01T00:10:00+09:00", 2, 154.33),
], ids=["eight-dates", "seven-dates", "fifteen-dates", "date-only", "same-day", "offsets"])
def test_pipeline_cadence_coverage_uses_local_calendar_dates(
    tmp_path, first, second, expected_weeks, expected_gap,
):
    posts = [_sample_post("1"), _sample_post("2")]
    for post, stamp in zip(posts, (first, second)):
        post["published_at"] = stamp
    collection, _ = _collection(tmp_path, posts=posts, task_overrides={"requested_limit": 2})
    output = tmp_path / "analysis"
    cadence = _run_sealed_cadence_cli(collection, output)
    assert cadence["scope"] == "latest_n_sample"
    assert cadence["coverage_days"] == len({first[:10], second[:10]})
    assert cadence["median_interval_hours"] == cadence["longest_gap_hours"] == expected_gap
    assert cadence["coverage_weeks"] == expected_weeks
    assert cadence["weekly_avg"] == round(2 / expected_weeks, 4)
    markdown = (output / "account-analysis-report.md").read_text(encoding="utf-8")
    assert f"| 样本覆盖周数 | {expected_weeks} |" in markdown
    assert f"| 样本窗口折算周均 | {2 / expected_weeks:.2f} |" in markdown

def test_native_publication_cadence_keeps_same_place_for_equivalent_serializations(tmp_path):
    from collectors.weibo import _build_post_raw

    local = ("2026-12-25T23:59:00+08:00", "2027-01-02T00:01:00+08:00")
    utc = ("2026-12-25T15:59:00Z", "2027-01-01T16:01:00Z")
    profile = {
        **_sample_profile(), "platform": "weibo", "account_id": "123456",
        "profile_url": "https://weibo.com/u/123456",
    }
    cadence = []
    for label, timestamps in (("local", local), ("utc", utc)):
        posts = [
            _build_post_raw({"id": post_id, "text": "作品", "created_at": stamp}, "123456")
            for post_id, stamp in zip(("5123400000000001", "5123400000000002"), timestamps)
        ]
        # The actual native adapter, not offset spelling alone, proves +08:00.
        assert tuple(post["published_at"] for post in posts) == local
        collection, _ = _collection(
            tmp_path, name=f"collection-{label}", posts=posts,
            task_overrides={"platform": "weibo", "requested_limit": 2},
            extra_artifacts={"source/profile.json": json.dumps(profile).encode("utf-8")},
        )
        cadence.append(_run_sealed_cadence_cli(collection, tmp_path / f"analysis-{label}"))
    assert cadence[0] == cadence[1]
    assert (cadence[0]["coverage_days"], cadence[0]["coverage_weeks"]) == (2, 2)
    assert cadence[0]["weekly_avg"] == 1.0
    assert {h: n for h, n in cadence[0]["hour_distribution"].items() if n} == {"0": 1, "23": 1}
    assert cadence[0]["longest_gap_hours"] == 168.03

def test_monthly_distribution_sort_key_orders_year_and_month_numerically():
    cadence = analyze.compute_cadence(
        [
            {
                "published_at": datetime(1000, 1, 1),
                "published_at_precision": "datetime",
            },
            {
                "published_at": datetime(999, 12, 1),
                "published_at_precision": "datetime",
            },
        ]
    )

    assert list(cadence["monthly_distribution"]) == ["999-12", "1000-01"]

def test_render_in_memory_rejects_missing_required_input():
    with pytest.raises(render_report.RenderError, match="profile"):
        render_report.render_in_memory(
            profile=None,
            posts_csv=_normalized_rows(),
            analysis={"meta": {}},
            template=_minimal_template(),
        )

def test_render_in_memory_fails_closed_on_section_exception(monkeypatch):
    analysis_result = analyze.analyze_in_memory(
        _sample_profile(), _normalized_rows(), {"task_id": "source", "platform": "douyin"}
    )
    monkeypatch.setattr(
        render_report,
        "build_quality_summary",
        lambda analysis: (_ for _ in ()).throw(RuntimeError("SECTION_SENTINEL")),
    )

    with pytest.raises(render_report.RenderError, match="quality_summary"):
        render_report.render_in_memory(
            profile=_sample_profile(),
            posts_csv=_normalized_rows(),
            analysis=analysis_result.analysis,
            template=_minimal_template(),
        )

def test_render_in_memory_fails_closed_on_bad_post_link():
    rows = _normalized_rows()
    analysis_result = analyze.analyze_in_memory(
        _sample_profile(), rows, {"task_id": "source", "platform": "douyin"}
    )
    analysis_result.analysis["posts"][0]["post_id"] = "2"
    analysis_result.analysis["posts"][0]["post_url"] = (
        "https://www.douyin.com/video/2"
    )

    with pytest.raises(render_report.RenderError, match="bad_link"):
        render_report.render_in_memory(
            profile=_sample_profile(),
            posts_csv=rows,
            analysis=analysis_result.analysis,
            template=_minimal_template(),
        )

def test_render_diagnostics_are_reset_between_calls():
    rows = _normalized_rows()
    analysis_result = analyze.analyze_in_memory(
        _sample_profile(), rows, {"task_id": "source", "platform": "douyin"}
    )
    bad = json.loads(json.dumps(analysis_result.analysis))
    bad["posts"][0]["post_id"] = "2"
    bad["posts"][0]["post_url"] = "https://www.douyin.com/video/2"
    with pytest.raises(render_report.RenderError):
        render_report.render_in_memory(
            profile=_sample_profile(),
            posts_csv=rows,
            analysis=bad,
            template=_minimal_template(),
        )

    good = render_report.render_in_memory(
        profile=_sample_profile(),
        posts_csv=rows,
        analysis=analysis_result.analysis,
        template=_minimal_template(),
    )
    assert good.diagnostics == ()

def test_render_in_memory_rejects_template_without_exact_section_inventory():
    analysis_result = analyze.analyze_in_memory(
        _sample_profile(), _normalized_rows(), {"task_id": "source", "platform": "douyin"}
    )

    with pytest.raises(render_report.RenderError, match="placeholder"):
        render_report.render_in_memory(
            profile=_sample_profile(),
            posts_csv=_normalized_rows(),
            analysis=analysis_result.analysis,
            template="<html><body>no report sections</body></html>",
        )

def test_render_in_memory_does_not_mutate_performance_module_state(monkeypatch):
    sentinel = "PERF_STATE_SENTINEL"
    monkeypatch.setattr(render_report, "_PERF_MAIN_METRIC", sentinel, raising=False)
    analysis_result = analyze.analyze_in_memory(
        _sample_profile(), _normalized_rows(), {"task_id": "source", "platform": "douyin"}
    )

    render_report.render_in_memory(
        profile=_sample_profile(),
        posts_csv=_normalized_rows(),
        analysis=analysis_result.analysis,
        template=_minimal_template(),
    )

    assert render_report._PERF_MAIN_METRIC == sentinel

def test_render_does_not_interpret_public_text_as_template_syntax():
    profile = _sample_profile()
    profile["account_name"] = "literal {{quality_summary}} and {{foo}}"
    analysis_result = analyze.analyze_in_memory(
        profile, _normalized_rows(), {"task_id": "source", "platform": "douyin"}
    )

    result = render_report.render_in_memory(
        profile=profile,
        posts_csv=_normalized_rows(),
        analysis=analysis_result.analysis,
        template=_minimal_template(),
    )

    assert "literal {{quality_summary}} and {{foo}}" in result.html

def test_pipeline_commits_exact_inventory_once_and_never_mutates_collection(
    monkeypatch, tmp_path
):
    pipeline = _pipeline_module()
    collection, source_digest = _collection(
        tmp_path,
        extra_artifacts={"normalized-posts.csv": b"STALE,COLLECTION,CSV\n"},
    )
    before = _tree_snapshot(collection)
    commit_calls = 0
    original_commit = workspace.ImmutableWorkspace.commit

    def counted_commit(reservation):
        nonlocal commit_calls
        commit_calls += 1
        return original_commit(reservation)

    monkeypatch.setattr(workspace.ImmutableWorkspace, "commit", counted_commit)
    output = tmp_path / "analysis"
    result = pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    assert commit_calls == 1
    assert result.commit_sha256
    assert _tree_snapshot(collection) == before
    assert workspace.verify_committed_workspace(
        str(collection), allowed_artifacts=COLLECTION_ARTIFACTS
    )["commit_sha256"] == source_digest
    verified = workspace.verify_committed_workspace(
        str(output), allowed_artifacts=pipeline.ANALYSIS_ARTIFACTS
    )
    assert {item["path"] for item in verified["artifacts"]} == set(
        pipeline.ANALYSIS_REQUIRED_ARTIFACTS
    )
    assert b"STALE,COLLECTION,CSV" not in (output / "normalized-posts.csv").read_bytes()
    provenance_text = (output / "source" / "collection-provenance.json").read_text()
    provenance = json.loads(provenance_text)
    assert provenance["collection_commit_sha256"] == source_digest
    assert provenance["source_task_id"] == "douyin-source-task"
    assert str(collection) not in provenance_text

def test_pipeline_persists_structured_phase_timing(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path)
    output = tmp_path / "timed-analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    task = json.loads((output / "task.json").read_text(encoding="utf-8"))
    started_at = datetime.fromisoformat(task["started_at"])
    ended_at = datetime.fromisoformat(task["ended_at"])
    assert started_at.tzinfo is not None
    assert ended_at.tzinfo is not None
    assert ended_at >= started_at
    assert isinstance(task["duration_ms"], int)
    assert task["duration_ms"] >= 0
    assert task["phase_durations_ms"].keys() >= {
        "collection_input",
        "normalization",
        "analysis",
        "render",
        "validation",
    }
    assert all(
        isinstance(duration_ms, int) and duration_ms >= 0
        for duration_ms in task["phase_durations_ms"].values()
    )
    pipeline_report = (output / "pipeline-report.md").read_text(
        encoding="utf-8"
    )
    assert f"- duration_ms: {task['duration_ms']}" in pipeline_report

def test_public_pipeline_keeps_public_page_snapshot_disclaimer(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path)
    output = tmp_path / "analysis"

    pipeline.run_pipeline(str(collection), str(output))

    markdown = (output / "account-analysis-report.md").read_text(
        encoding="utf-8"
    )
    dashboard = (output / "dashboard.html").read_text(encoding="utf-8")
    for rendered in (markdown, dashboard):
        assert "公开页面快照" in rendered
        assert "本报告基于公开来源证据" not in rendered

def test_pipeline_preserves_collection_date_window_in_all_task_outputs(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        task_overrides={
            "date_from": "2026-01-01T00:00:00+08:00",
            "date_to": "2026-01-31T23:59:59+08:00",
        },
    )
    output = tmp_path / "analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    task = json.loads((output / "task.json").read_text(encoding="utf-8"))
    analysis_payload = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )
    markdown = (output / "account-analysis-report.md").read_text(encoding="utf-8")
    assert task["date_from"] == "2026-01-01T00:00:00+08:00"
    assert task["date_to"] == "2026-01-31T23:59:59+08:00"
    assert analysis_payload["meta"]["date_from"] == task["date_from"]
    assert analysis_payload["meta"]["date_to"] == task["date_to"]
    assert "2026-01-01T00:00:00+08:00" in markdown
    assert "2026-01-31T23:59:59+08:00" in markdown

def test_limited_upstream_commits_partial_analysis(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path, task_status="PARTIAL")
    output = tmp_path / "analysis"

    result = pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    task = json.loads((output / "task.json").read_text(encoding="utf-8"))
    assert result.task_status == task["task_status"] == "PARTIAL"
    assert task["phase_results"] == {
        "collection_input": "VERIFIED",
        "normalization": "COMPLETED",
        "analysis": "PARTIAL",
        "render": "COMPLETED",
        "validation": "COMPLETED",
    }
    assert (output / ".complete").is_file()

@pytest.mark.parametrize("raw_status", [None, "NOT_A_STATUS"])
def test_inferred_collection_status_makes_pipeline_normalization_partial(
    tmp_path, raw_status
):
    pipeline = _pipeline_module()
    post = _sample_post()
    if raw_status is None:
        post.pop("collection_status")
    else:
        post["collection_status"] = raw_status
    collection, _ = _collection(
        tmp_path, task_status="COMPLETED", posts=[post]
    )
    output = tmp_path / "analysis"
    classification_path = tmp_path / "classification-results.json"
    classification_path.write_text(
        json.dumps([_classification()], ensure_ascii=False), encoding="utf-8"
    )

    result = pipeline.run_pipeline(
        str(collection),
        str(output),
        template_text=_minimal_template(),
        with_taxonomy_prompt=True,
        classification_results_path=str(classification_path),
    )

    task = json.loads((output / "task.json").read_text(encoding="utf-8"))
    coverage = json.loads(
        (output / "normalized-coverage.json").read_text(encoding="utf-8")
    )
    analysis_payload = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )
    assert result.task_status == task["task_status"] == "PARTIAL"
    assert task["partial_reasons"] == ["NORMALIZATION_PARTIAL"]
    assert task["phase_results"]["normalization"] == "PARTIAL"
    assert task["phase_results"]["analysis"] == "COMPLETED"
    assert coverage["warning_count"] == 1
    assert coverage["warnings"][0]["warning_code"] == (
        "COLLECTION_STATUS_INFERRED"
    )
    assert analysis_payload["sample_boundary"]["status_counts"]["PARTIAL"] == 1

def test_pending_classification_status_is_consistent_in_analysis_and_reports(
    tmp_path,
):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path, task_status="COMPLETED")
    output = tmp_path / "analysis"

    result = pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    analysis_payload = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )
    task_payload = json.loads((output / "task.json").read_text(encoding="utf-8"))
    markdown = (output / "account-analysis-report.md").read_text(encoding="utf-8")
    html = (output / "dashboard.html").read_text(encoding="utf-8")
    pipeline_report = (output / "pipeline-report.md").read_text(encoding="utf-8")
    assert result.task_status == "PARTIAL"
    assert task_payload["task_status"] == "PARTIAL"
    assert task_payload["partial_reasons"] == ["PENDING_CLASSIFICATION"]
    assert analysis_payload["meta"]["task_status"] == "PARTIAL"
    assert analysis_payload["classification_status"] == "pending-model"
    assert analysis_payload["classification_version"] is None
    assert analysis_payload["classification_coverage"] == {
        "total_count": 1,
        "classified_count": 0,
        "pending_count": 1,
        "rate": 0.0,
    }
    assert "- partial_reasons: PENDING_CLASSIFICATION" in pipeline_report
    assert "\nPENDING_CLASSIFICATION\n" not in pipeline_report
    assert "PARTIAL" in markdown
    assert "PARTIAL" in html
    assert "PENDING_CLASSIFICATION" in markdown
    assert "PENDING_CLASSIFICATION" in html
    assert "COMPLETED" not in markdown
    assert "COMPLETED" not in html

def test_complete_classification_is_validated_applied_and_copied_exactly(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path, task_status="COMPLETED")
    output = tmp_path / "analysis"
    classification_path = tmp_path / "classification-results.json"
    classification_payload = (
        json.dumps([_classification()], ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    classification_path.write_bytes(classification_payload)

    result = pipeline.run_pipeline(
        str(collection),
        str(output),
        template_text=_minimal_template(),
        with_taxonomy_prompt=True,
        classification_results_path=str(classification_path),
    )

    task_payload = json.loads((output / "task.json").read_text(encoding="utf-8"))
    analysis_payload = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )
    assert result.task_status == task_payload["task_status"] == "COMPLETED"
    assert task_payload["partial_reasons"] == []
    assert task_payload["phase_results"]["analysis"] == "COMPLETED"
    assert analysis_payload["classification_status"] == "completed"
    assert analysis_payload["classification_version"] == "llm-1"
    assert analysis_payload["classification_coverage"] == {
        "total_count": 1,
        "classified_count": 1,
        "pending_count": 0,
        "rate": 1.0,
    }
    assert analysis_payload["posts"][0]["topic"] == "示例主题"
    assert analysis_payload["meta"]["classification_status"] == "completed"
    assert analysis_payload["comment_analysis"]["semantic"]["status"] == (
        "not-applicable"
    )
    pipeline_report = (output / "pipeline-report.md").read_text(encoding="utf-8")
    assert "- partial_reasons: none" in pipeline_report
    assert "\nnone\n" not in pipeline_report
    assert (
        output / "source" / "classification-results.json"
    ).read_bytes() == classification_payload
    verified = workspace.verify_committed_workspace(
        str(output), allowed_artifacts=pipeline.ANALYSIS_ARTIFACTS
    )
    assert {item["path"] for item in verified["artifacts"]} == set(
        pipeline.ANALYSIS_REQUIRED_ARTIFACTS
    ) | {
        "source/classification-results.json",
        "taxonomy-prompt.md",
        "taxonomy-input.jsonl",
        "taxonomy-result-template.json",
    }

def test_complete_classification_with_incomplete_evidence_stays_partial(tmp_path):
    pipeline = _pipeline_module()
    posts = _performance_posts(missing_collected_at="01")
    collection, _ = _collection(
        tmp_path, task_status="COMPLETED", posts=posts
    )
    output = tmp_path / "analysis"
    classification_path = tmp_path / "classification-results.json"
    classification_path.write_text(
        json.dumps(
            [_classification(post["post_id"]) for post in posts],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = pipeline.run_pipeline(
        str(collection),
        str(output),
        template_text=_minimal_template(),
        with_taxonomy_prompt=True,
        classification_results_path=str(classification_path),
    )

    task = json.loads((output / "task.json").read_text(encoding="utf-8"))
    analysis_payload = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )
    assert result.task_status == task["task_status"] == "PARTIAL"
    assert task["phase_results"]["analysis"] == "PARTIAL"
    assert task["partial_reasons"] == ["EVIDENCE_INCOMPLETE"]
    assert analysis_payload["classification_status"] == "completed"
    assert analysis_payload["classification_version"] == "llm-1"
    assert analysis_payload["evidence_coverage"]["status"] == (
        "PARTIAL_EVIDENCE"
    )
    assert analysis_payload["evidence_coverage"]["missing_post_ids"] == [
        "01"
    ]
    assert analysis_payload["meta"]["partial_reasons"] == [
        "EVIDENCE_INCOMPLETE"
    ]

def test_complete_classification_and_item_evidence_complete_pipeline(tmp_path):
    pipeline = _pipeline_module()
    posts = _performance_posts()
    collection, _ = _collection(
        tmp_path, task_status="COMPLETED", posts=posts
    )
    output = tmp_path / "analysis"
    classification_path = tmp_path / "classification-results.json"
    classification_path.write_text(
        json.dumps(
            [_classification(post["post_id"]) for post in posts],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    result = pipeline.run_pipeline(
        str(collection),
        str(output),
        template_text=_minimal_template(),
        with_taxonomy_prompt=True,
        classification_results_path=str(classification_path),
    )

    task = json.loads((output / "task.json").read_text(encoding="utf-8"))
    analysis_payload = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )
    assert result.task_status == task["task_status"] == "COMPLETED"
    assert task["phase_results"]["analysis"] == "COMPLETED"
    assert task["partial_reasons"] == []
    assert analysis_payload["evidence_coverage"] == {
        "selected_count": 6,
        "complete_count": 6,
        "missing_count": 0,
        "missing_post_ids": [],
        "rate": 1.0,
        "status": "COMPLETE",
    }
    assert analysis_payload["classification_breakdown"]["status"] == "completed"
    assert analysis_payload["classification_breakdown"]["schema_version"] == 1
    assert analysis_payload["high_low_feature_comparison"]["status"] == (
        "completed"
    )
    assert analysis_payload["high_low_feature_comparison"]["schema_version"] == 1
    markdown = (output / "account-analysis-report.md").read_text(encoding="utf-8")
    html = (output / "dashboard.html").read_text(encoding="utf-8")
    for rendered in (markdown, html):
        assert "主题 × 形式计数矩阵" in rendered
        assert "分类维度主指标表现" in rendered
        assert "高低组结构化特征对比" in rendered

@pytest.mark.parametrize(
    "classification_results",
    [
        [],
        [_classification("not-a-parent-post")],
        [_classification(format="unsupported-format")],
        [_classification(), _classification()],
        [_classification(analysis_labels=[1])],
    ],
)
def test_invalid_or_incomplete_classification_creates_no_output(
    tmp_path, classification_results
):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path)
    output = tmp_path / "analysis"
    classification_path = tmp_path / "classification-results.json"
    classification_path.write_text(
        json.dumps(classification_results, ensure_ascii=False), encoding="utf-8"
    )

    with pytest.raises(pipeline.PipelineError, match="classification"):
        pipeline.run_pipeline(
            str(collection),
            str(output),
            template_text=_minimal_template(),
            with_taxonomy_prompt=True,
            classification_results_path=str(classification_path),
        )

    assert not output.exists()

@pytest.mark.parametrize(
    "classification_results",
    [
        [],
        [_classification("not-a-parent-post")],
        [_classification(), _classification()],
        [_classification(format="unsupported-format")],
        [_classification(analysis_labels=[1])],
    ],
)
def test_legacy_cli_rejects_invalid_classification_without_outputs(
    tmp_path, classification_results
):
    source = tmp_path / "source"
    source.mkdir()
    (source / "profile.json").write_text(
        json.dumps(_sample_profile(), ensure_ascii=False), encoding="utf-8"
    )
    normalize.write_csv(_normalized_rows(), str(tmp_path / "normalized-posts.csv"))
    classification_path = tmp_path / "incomplete-classification.json"
    classification_path.write_text(
        json.dumps(classification_results, ensure_ascii=False), encoding="utf-8"
    )

    code = analyze.main(
        [
            "--input",
            str(tmp_path),
            "--llm-tax-results",
            str(classification_path),
            "--with-llm-tax",
        ]
    )

    assert code != 0
    assert not (tmp_path / "analysis.json").exists()
    assert not (tmp_path / "account-analysis-report.md").exists()
    assert not (tmp_path / "taxonomy-prompt.md").exists()

def test_legacy_cli_complete_classification_matches_in_memory_contract(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    profile = _sample_profile()
    rows = _normalized_rows()
    (source / "profile.json").write_text(
        json.dumps(profile, ensure_ascii=False), encoding="utf-8"
    )
    normalize.write_csv(rows, str(tmp_path / "normalized-posts.csv"))
    classification = [_classification()]
    classification_path = tmp_path / "classification.json"
    classification_path.write_text(
        json.dumps(classification, ensure_ascii=False), encoding="utf-8"
    )
    expected = analyze.analyze_in_memory(
        profile,
        rows,
        {},
        classification_results=classification,
    ).analysis

    code = analyze.main(
        [
            "--input",
            str(tmp_path),
            "--llm-tax-results",
            str(classification_path),
        ]
    )
    actual = json.loads(
        (tmp_path / "analysis.json").read_text(encoding="utf-8")
    )
    report = (tmp_path / "account-analysis-report.md").read_text(
        encoding="utf-8"
    )

    assert code == 0
    for field in (
        "classification_status",
        "classification_version",
        "classification_coverage",
        "classification_breakdown",
        "high_low_feature_comparison",
        "posts",
    ):
        assert actual[field] == expected[field]
    assert actual["meta"]["classification_status"] == "completed"
    assert actual["meta"]["classification_version"] == "llm-1"
    assert "- classification_status = completed" in report
    assert "- classification_version = llm-1" in report
    assert "- classification_coverage = 1/1 (rate=1.0)" in report
    assert "classification_version = pending-model" not in report

def test_cli_accepts_classification_results_file(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path)
    output = tmp_path / "analysis"
    classification_path = tmp_path / "classification-results.json"
    classification_path.write_text(
        json.dumps([_classification()], ensure_ascii=False), encoding="utf-8"
    )
    template_path = tmp_path / "template.html"
    template_path.write_text(_minimal_template(), encoding="utf-8")

    code = pipeline.main(
        [
            "--input",
            str(collection),
            "--output",
            str(output),
            "--template",
            str(template_path),
            "--with-llm-tax",
            "--classification-results",
            str(classification_path),
        ]
    )

    assert code == 0
    assert (output / ".complete").is_file()
