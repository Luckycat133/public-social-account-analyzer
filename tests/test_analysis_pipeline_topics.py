"""Sliced tests from tests/test_analysis_pipeline.py (part 4/5)."""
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

@pytest.mark.parametrize(
    ("first_parent_override", "expected_failures"),
    [
        ({"is_pinned": True}, 0),
        ({"collection_status": "FAILED"}, 0),
        ({"post_url": "https://www.douyin.com/user/not-an-item"}, 1),
    ],
    ids=("pinned-first", "failed-first", "invalid-url-first"),
)
def test_comment_collection_first_wins_duplicate_parent_before_pipeline_analysis(
    monkeypatch, tmp_path, first_parent_override, expected_failures
):
    """A later duplicate cannot make normalization's first parent eligible."""
    import collect

    pipeline = _pipeline_module()

    def post(post_id, **overrides):
        value = {
            "platform": "douyin",
            "post_id": post_id,
            "post_url": f"https://www.douyin.com/video/{post_id}",
            "published_at": "2026-07-01T08:00:00+08:00",
            "content_type": "video",
            "collection_status": "SUCCESS",
            "likes": 10,
            "views": 100,
        }
        value.update(overrides)
        return value

    class DuplicateParentAdapter:
        platform = "douyin"

        def __init__(self):
            self.comment_calls = []

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_profile(self, url):
            return {
                "platform": "douyin",
                "account_name": "重复父作品账号",
                "field_visibility": {},
            }

        def collect_post_list(self, url, limit=30, date_range=None):
            return [
                post("9001", **first_parent_override),
                post("9001"),
                post("9000"),
            ]

        def collect_comments(self, post_url, limit=20):
            self.comment_calls.append(post_url)
            post_id = post_url.rsplit("/", 1)[-1]
            return [{"comment_id": f"c-{post_id}", "text": "公开评论"}]

    adapter = DuplicateParentAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    collection = tmp_path / "collection"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(collection),
        include_comments=True,
    ) == 0

    collection_before = _tree_snapshot(collection)
    output = tmp_path / "analysis"
    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    assert adapter.comment_calls == ["https://www.douyin.com/video/9000"]
    assert _tree_snapshot(collection) == collection_before
    comments = [
        json.loads(line)
        for line in (collection / "source" / "comments.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert [comment["parent_post_id"] for comment in comments] == ["9000"]
    task = json.loads((collection / "task.json").read_text(encoding="utf-8"))
    assert task["comment_collection"] == {
        "attempted_posts": 1,
        "comments_collected": 1,
        "empty_results": 0,
        "failures": expected_failures,
        "per_post_limit": 20,
    }
    comment_analysis = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )["comment_analysis"]
    assert comment_analysis["status"] == "collected_pending_model"
    assert comment_analysis["eligible_parent_posts"] == 1
    assert comment_analysis["covered_parent_posts"] == 1
    assert comment_analysis["collection_ledger"] == {
        **task["comment_collection"],
        "stop_reason": None,
    }

def test_rate_limited_comment_collection_commits_partial_unavailable_analysis(
    monkeypatch, tmp_path
):
    import collect
    from collectors.douyin import DouyinError

    pipeline = _pipeline_module()

    class RateLimitedCommentAdapter:
        platform = "douyin"

        def __init__(self):
            self.comment_calls = []

        def supports(self, url):
            return True

        def check_access(self, url):
            return {"accessible": True}

        def collect_profile(self, url):
            return {
                "platform": "douyin",
                "account_name": "频控账号",
                "field_visibility": {},
            }

        def collect_post_list(self, url, limit=30, date_range=None):
            return [_sample_post()]

        def collect_comments(self, post_url, limit=20):
            self.comment_calls.append((post_url, limit))
            raise DouyinError("RATE_LIMITED", "unsafe rate-limit response")

    adapter = RateLimitedCommentAdapter()
    monkeypatch.setattr(collect, "_load_adapters", lambda: [adapter])
    collection = tmp_path / "rate-limited-collection"

    assert collect.run(
        "https://www.douyin.com/user/example",
        out_dir=str(collection),
        include_comments=True,
    ) == 0
    assert adapter.comment_calls == [("https://www.douyin.com/video/1", 20)]
    assert (collection / ".complete").is_file()
    source_task = json.loads(
        (collection / "task.json").read_text(encoding="utf-8")
    )
    assert source_task["task_status"] == "PARTIAL"
    assert source_task["stop_reason"] == "RATE_LIMITED"
    assert source_task["comment_collection"] == {
        "attempted_posts": 1,
        "comments_collected": 0,
        "empty_results": 0,
        "failures": 1,
        "per_post_limit": 20,
        "stop_reason": "RATE_LIMITED",
    }

    output = tmp_path / "rate-limited-analysis"
    result = pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    assert result.task_status == "PARTIAL"
    assert (output / ".complete").is_file()
    analysis_payload = json.loads(
        (output / "analysis.json").read_text(encoding="utf-8")
    )
    assert analysis_payload["comment_analysis"]["status"] == "unavailable"
    assert (
        analysis_payload["comment_analysis"]["collection_ledger"]["stop_reason"]
        == "RATE_LIMITED"
    )
    assert "unsafe rate-limit response" not in json.dumps(
        analysis_payload, ensure_ascii=False
    )

def test_pipeline_copies_only_verified_optional_source_evidence(tmp_path):
    pipeline = _pipeline_module()
    comments = (
        json.dumps(
            {
                "comment_id": "c1",
                "parent_post_id": "1",
                "parent_post_url": "https://www.douyin.com/video/1",
                "author": None,
                "text": "原样\u2028字节\u2029保留",
                "likes": 0,
                "published_at": None,
                "collected_at": "2026-07-03T10:00:00+08:00",
            },
            ensure_ascii=False,
        ).encode("utf-8")
        + b"\r\n"
    )
    index = b'{"schema_version":1}\n'
    collection, _ = _collection(
        tmp_path,
        extra_artifacts={
            "source/comments.jsonl": comments,
            "source/index-evidence.json": index,
        },
        task_overrides={
            "include_comments": True,
            "comment_collection": {
                "attempted_posts": 1,
                "comments_collected": 1,
                "empty_results": 0,
                "failures": 0,
                "per_post_limit": 20,
            },
        },
    )
    output = tmp_path / "analysis"

    pipeline.run_pipeline(
        str(collection), str(output), template_text=_minimal_template()
    )

    assert (output / "source" / "comments.jsonl").read_bytes() == comments
    assert (output / "source" / "index-evidence.json").read_bytes() == index
    assert not (output / "collection-report.md").exists()

@pytest.mark.parametrize("separator", ["\u2028", "\u2029"])
def test_pipeline_rejects_unicode_separator_as_jsonl_record_delimiter_before_reserve(
    monkeypatch, tmp_path, separator
):
    pipeline = _pipeline_module()
    def comment(comment_id):
        return {
            "comment_id": comment_id,
            "parent_post_id": "1",
            "parent_post_url": "https://www.douyin.com/video/1",
            "author": None,
            "text": "公开评论",
            "likes": 0,
            "published_at": None,
            "collected_at": "2026-07-03T10:00:00+08:00",
        }

    comments = (
        json.dumps(comment("c1"), ensure_ascii=False)
        + separator
        + json.dumps(comment("c2"), ensure_ascii=False)
    ).encode("utf-8")
    collection, _ = _collection(
        tmp_path,
        extra_artifacts={"source/comments.jsonl": comments},
        task_overrides={
            "include_comments": True,
            "comment_collection": {
                "attempted_posts": 1,
                "comments_collected": 2,
                "empty_results": 0,
                "failures": 0,
                "per_post_limit": 20,
            },
        },
    )
    output = tmp_path / "analysis"
    reserve_calls = []
    original_reserve = pipeline.ImmutableWorkspace.reserve

    def recording_reserve(*args, **kwargs):
        reserve_calls.append(args[0])
        return original_reserve(*args, **kwargs)

    monkeypatch.setattr(pipeline.ImmutableWorkspace, "reserve", recording_reserve)

    with pytest.raises(pipeline.PipelineError, match="invalid JSON"):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )

    assert reserve_calls == []
    assert not output.exists()

def test_pipeline_rejects_comment_file_when_sampling_not_requested_before_reserve(
    monkeypatch, tmp_path
):
    pipeline = _pipeline_module()
    comments = json.dumps(
        {
            "comment_id": "c1",
            "parent_post_id": "1",
            "parent_post_url": "https://www.douyin.com/video/1",
            "author": None,
            "text": "unexpected",
            "likes": 0,
            "published_at": None,
            "collected_at": "2026-07-03T10:00:00+08:00",
        }
    ).encode() + b"\n"
    collection, _ = _collection(
        tmp_path,
        extra_artifacts={"source/comments.jsonl": comments},
        task_overrides={"include_comments": False},
    )
    output = tmp_path / "analysis"
    reserve_calls = []
    original_reserve = pipeline.ImmutableWorkspace.reserve

    def recording_reserve(*args, **kwargs):
        reserve_calls.append(args[0])
        return original_reserve(*args, **kwargs)

    monkeypatch.setattr(pipeline.ImmutableWorkspace, "reserve", recording_reserve)

    with pytest.raises(pipeline.PipelineError, match="not requested"):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )

    assert reserve_calls == []
    assert not output.exists()

def test_pipeline_rejects_malformed_comments_before_output_reservation(
    monkeypatch, tmp_path
):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        extra_artifacts={"source/comments.jsonl": b'{"comment_id": NaN}\n'},
        task_overrides={
            "include_comments": True,
            "comment_collection": {
                "attempted_posts": 1,
                "comments_collected": 1,
                "empty_results": 0,
                "failures": 0,
                "per_post_limit": 20,
            },
        },
    )
    output = tmp_path / "analysis"
    reserve_calls = []
    original_reserve = pipeline.ImmutableWorkspace.reserve

    def recording_reserve(*args, **kwargs):
        reserve_calls.append(args[0])
        return original_reserve(*args, **kwargs)

    monkeypatch.setattr(pipeline.ImmutableWorkspace, "reserve", recording_reserve)

    with pytest.raises(pipeline.PipelineError, match="JSON"):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )

    assert reserve_calls == []
    assert not output.exists()

def test_comment_semantic_status_does_not_change_global_analysis_completion():
    pipeline = _pipeline_module()
    result = analyze.AnalysisResult(
        analysis={
            "classification_status": "completed",
            "evidence_coverage": {"status": "COMPLETE"},
            "comment_analysis": {
                "status": "unavailable",
                "semantic": {
                    "status": "pending-model",
                    "model_version": None,
                    "insights": None,
                },
            },
        }
    )

    assert pipeline._analysis_status(result) == "COMPLETED"

def test_inconsistent_completed_feature_contract_fails_before_output_reservation(
    monkeypatch, tmp_path
):
    pipeline = _pipeline_module()
    posts = _performance_posts()
    collection, _ = _collection(
        tmp_path,
        task_status="COMPLETED",
        posts=posts,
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
    monkeypatch.setattr(
        analyze,
        "compute_high_low_feature_comparison",
        lambda *args, **kwargs: {
            "schema_version": 1,
            "status": "insufficient-sample",
            "main_metric": "views",
            "measured_count": 15,
            "groups": {
                "high": {"count": 0, "post_ids": []},
                "low": {"count": 0, "post_ids": []},
            },
            "duration_buckets": [],
            "features": [],
            "limitations": [],
        },
    )
    reserve_calls = []
    original_reserve = pipeline.ImmutableWorkspace.reserve

    def recording_reserve(*args, **kwargs):
        reserve_calls.append(args[0])
        return original_reserve(*args, **kwargs)

    monkeypatch.setattr(pipeline.ImmutableWorkspace, "reserve", recording_reserve)

    with pytest.raises(
        pipeline.PipelineError,
        match="deterministic analysis contract is inconsistent",
    ):
        pipeline.run_pipeline(
            str(collection),
            str(output),
            template_text=_minimal_template(),
            with_taxonomy_prompt=True,
            classification_results_path=str(classification_path),
        )

    assert reserve_calls == []
    assert not output.exists()

@pytest.mark.parametrize("mutation", ["metric-metadata", "matrix-cells"])
def test_inconsistent_breakdown_contract_fails_before_output_reservation(
    monkeypatch, tmp_path, mutation
):
    pipeline = _pipeline_module()
    posts = _performance_posts()
    collection, _ = _collection(
        tmp_path,
        task_status="COMPLETED",
        posts=posts,
    )
    output = tmp_path / "analysis"
    classification_path = tmp_path / "classification-results.json"
    classification_path.write_text(
        json.dumps(
            [
                _classification(
                    post["post_id"],
                    topic=(
                        "主题甲"
                        if int(post["post_id"]) % 2
                        else "主题乙"
                    ),
                    format=(
                        "tutorial"
                        if int(post["post_id"]) % 2
                        else "vlog"
                    ),
                )
                for post in posts
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    original_compute = analyze.compute_classification_breakdown

    def inconsistent_breakdown(*args, **kwargs):
        result = original_compute(*args, **kwargs)
        if mutation == "metric-metadata":
            result["main_metric"] = "likes"
        else:
            row = next(
                item
                for item in result["topic_format_matrix"]["rows"]
                if item["counts"][0] > 0
            )
            row["counts"][0] -= 1
            row["counts"][1] += 1
        return result

    monkeypatch.setattr(
        analyze,
        "compute_classification_breakdown",
        inconsistent_breakdown,
    )
    reserve_calls = []
    original_reserve = pipeline.ImmutableWorkspace.reserve

    def recording_reserve(*args, **kwargs):
        reserve_calls.append(args[0])
        return original_reserve(*args, **kwargs)

    monkeypatch.setattr(pipeline.ImmutableWorkspace, "reserve", recording_reserve)

    with pytest.raises(
        pipeline.PipelineError,
        match="deterministic analysis contract is inconsistent",
    ):
        pipeline.run_pipeline(
            str(collection),
            str(output),
            template_text=_minimal_template(),
            with_taxonomy_prompt=True,
            classification_results_path=str(classification_path),
        )

    assert reserve_calls == []
    assert not output.exists()

@pytest.mark.parametrize(
    "stage_name", ["normalize_in_memory", "analyze_in_memory", "render_in_memory"]
)
def test_in_memory_phase_failure_creates_no_output(monkeypatch, tmp_path, stage_name):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path)
    output = tmp_path / "analysis"

    def fail(*args, **kwargs):
        raise RuntimeError("PHASE_SENTINEL")

    monkeypatch.setattr(pipeline, stage_name, fail)
    with pytest.raises(pipeline.PipelineError, match="PHASE_SENTINEL"):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )
    assert not output.exists()

@pytest.mark.parametrize("kind", ["directory", "symlink"])
def test_existing_output_fails_before_processing(monkeypatch, tmp_path, kind):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path)
    output = tmp_path / "analysis"
    victim = tmp_path / "victim"
    victim.mkdir()
    if kind == "directory":
        output.mkdir()
    else:
        output.symlink_to(victim, target_is_directory=True)

    monkeypatch.setattr(
        pipeline,
        "normalize_in_memory",
        lambda *args, **kwargs: pytest.fail("processing started before preflight"),
    )
    with pytest.raises(workspace.WorkspaceExistsError):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )
    assert output.exists()
    assert list(victim.iterdir()) == []

@pytest.mark.parametrize("missing_kind", ["posts", "analyzable_rows"])
def test_invalid_collection_input_creates_no_output(tmp_path, missing_kind):
    pipeline = _pipeline_module()
    collection, _ = _collection(
        tmp_path,
        include_posts=missing_kind != "posts",
        posts=[] if missing_kind == "analyzable_rows" else None,
    )
    output = tmp_path / "analysis"

    with pytest.raises(pipeline.PipelineError):
        pipeline.run_pipeline(
            str(collection), str(output), template_text=_minimal_template()
        )
    assert not output.exists()

def test_missing_template_creates_no_output(tmp_path):
    pipeline = _pipeline_module()
    collection, _ = _collection(tmp_path)
    output = tmp_path / "analysis"

    with pytest.raises(pipeline.PipelineError, match="template"):
        pipeline.run_pipeline(str(collection), str(output), template_text="")
    assert not output.exists()

@pytest.mark.parametrize("legacy_cli", ["normalize", "analyze", "render"])
def test_legacy_clis_refuse_sealed_workspace_without_mutation(
    tmp_path, legacy_cli
):
    collection, _ = _collection(tmp_path)
    before = _tree_snapshot(collection)

    if legacy_cli == "normalize":
        code = normalize.main(["--input", str(collection)])
    elif legacy_cli == "analyze":
        code = analyze.main(["--input", str(collection)])
    else:
        code = render_report.main(["--input", str(collection)])

    assert isinstance(code, int) and code != 0
    assert _tree_snapshot(collection) == before

def test_legacy_renderer_missing_input_is_fatal_before_output(tmp_path):
    input_dir = tmp_path / "empty-input"
    input_dir.mkdir()
    output = tmp_path / "rendered"

    code = render_report.main(
        ["--input", str(input_dir), "--output", str(output)]
    )

    assert code != 0
    assert not output.exists()

def test_legacy_renderer_section_exception_is_fatal_before_output(
    monkeypatch, tmp_path
):
    input_dir = _legacy_analysis_dir(tmp_path)
    output = tmp_path / "rendered"
    template = tmp_path / "template.html"
    template.write_text(_minimal_template(), encoding="utf-8")
    monkeypatch.setattr(
        render_report,
        "build_quality_summary",
        lambda analysis: (_ for _ in ()).throw(RuntimeError("SECTION_SENTINEL")),
    )

    code = render_report.main(
        [
            "--input",
            str(input_dir),
            "--output",
            str(output),
            "--template",
            str(template),
        ]
    )

    assert code != 0
    assert not output.exists()

def test_legacy_renderer_bad_link_is_fatal_and_diagnostics_reset(tmp_path):
    bad_input = _legacy_analysis_dir(tmp_path, bad_link=True)
    bad_output = tmp_path / "bad-output"
    template = tmp_path / "template.html"
    template.write_text(_minimal_template(), encoding="utf-8")
    render_report.WARNINGS.clear()
    render_report.KNOWN_POST_URLS.clear()
    render_report.REFERENCED_POST_URLS.clear()

    bad_code = render_report.main(
        [
            "--input",
            str(bad_input),
            "--output",
            str(bad_output),
            "--template",
            str(template),
        ]
    )
    good_input = _legacy_analysis_dir(tmp_path / "good")
    good_output = tmp_path / "good-output"
    good_code = render_report.main(
        [
            "--input",
            str(good_input),
            "--output",
            str(good_output),
            "--template",
            str(template),
        ]
    )

    assert bad_code != 0
    assert not bad_output.exists()
    assert good_code == 0
    assert (good_output / "dashboard.html").is_file()
    assert render_report.WARNINGS == []

def test_delivery_summary_accepts_normalized_duplicate_counts(tmp_path):
    pipeline = _pipeline_module()
    post = _sample_post()
    collection, _ = _collection(
        tmp_path, task_status="COMPLETED", posts=[post, dict(post)]
    )
    output = tmp_path / "analysis"
    result = pipeline.run_pipeline(str(collection), str(output),
                                   template_text=_minimal_template())
    task = json.loads((output / "task.json").read_text(encoding="utf-8"))
    report = json.loads((output / "delivery-summary.json").read_text(encoding="utf-8"))
    assert result.task_status == "PARTIAL"
    assert "NORMALIZATION_PARTIAL" in task["partial_reasons"]
    assert report["sample"]["collected"] == report["sample"]["valid"] == 1

@pytest.mark.parametrize("months,exhaustive", [(1, True), (2, True), (3, True), (2, False)])
def test_pipeline_report_flags_low_month_seasonality_confidence(tmp_path, months, exhaustive):
    posts = [_sample_post(str(i)) for i in range(1, months + 1)]
    for i, post in enumerate(posts, 1):
        post["published_at"] = f"2026-{i:02d}-01T08:00:00+08:00"
    task = {}
    if exhaustive:
        task = {
            "requested_limit": 10_000,
            "collection_coverage": _public_terminal_coverage(observed_post_count=months),
        }
    collection, _ = _collection(tmp_path, posts=posts, task_overrides=task)
    output = tmp_path / "analysis"
    cadence = _run_sealed_cadence_cli(collection, output)
    assert cadence["seasonal_intensity"] == (0.0 if months > 1 else None)
    assert cadence["cadence_inference_allowed"] is exhaustive
    markdown = (output / "account-analysis-report.md").read_text(encoding="utf-8")
    html = (output / "dashboard.html").read_text(encoding="utf-8")
    for report in (markdown, html):
        assert ("样本覆盖不足 3 个月，季节性结论置信度有限。" in report) is (months == 2 and exhaustive)
        assert ("季节性强度" in report) is (months > 1 and exhaustive)
