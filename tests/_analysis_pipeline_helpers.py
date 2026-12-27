"""Shared helpers and fixtures sliced from tests/test_analysis_pipeline.py."""
from __future__ import annotations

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

COLLECTION_ARTIFACTS = frozenset(
    {
        "source/profile.json",
        "source/posts.jsonl",
        "source/comments.jsonl",
        "source/index-evidence.json",
        "normalized-posts.csv",
        "task.json",
        "collection-report.md",
    }
)
def _sample_profile() -> dict:
    return {
        "platform": "douyin",
        "account_id": "account-1",
        "account_name": "示例账号",
        "profile_url": "https://www.douyin.com/user/example",
        "followers": 100,
    }
def _sample_post(post_id: str = "1") -> dict:
    return {
        "platform": "douyin",
        "post_id": post_id,
        "post_url": f"https://www.douyin.com/video/{post_id}",
        "published_at": "2026-01-01T08:00:00+08:00",
        "content_type": "video",
        "title": f"作品 {post_id}",
        "collection_status": "SUCCESS",
        "likes": 10,
        "comments": 2,
        "favorites": 1,
        "shares": 1,
        "views": 100,
    }
def _collection(
    tmp_path: Path,
    *,
    name: str = "collection",
    task_status: str = "COMPLETED",
    posts: list[dict] | None = None,
    include_posts: bool = True,
    extra_artifacts: dict[str, bytes] | None = None,
    task_overrides: dict | None = None,
) -> tuple[Path, str]:
    target = tmp_path / name
    source_posts = [_sample_post()] if posts is None else posts
    task = {
        "task_id": "douyin-source-task",
        "platform": "douyin",
        "task_status": task_status,
        "requested_limit": 1,
        "collected_count": len(source_posts),
        "analysis_goal": None,
    }
    task.update(task_overrides or {})
    artifacts = {
        "source/profile.json": json.dumps(
            _sample_profile(), ensure_ascii=False
        ).encode("utf-8"),
        "task.json": json.dumps(task, ensure_ascii=False).encode("utf-8"),
        "collection-report.md": b"# collection\n",
    }
    if include_posts:
        artifacts["source/posts.jsonl"] = "".join(
            json.dumps(post, ensure_ascii=False) + "\n" for post in source_posts
        ).encode("utf-8")
    artifacts.update(extra_artifacts or {})
    reservation = workspace.ImmutableWorkspace.reserve(
        str(target), allowed_artifacts=COLLECTION_ARTIFACTS
    )
    try:
        for relative, payload in artifacts.items():
            with reservation.open_text(relative) as handle:
                handle.write(payload.decode("utf-8"))
        digest = reservation.commit()
    finally:
        reservation.close()
    return target, digest
def _normalized_rows() -> list[dict]:
    return [normalize.normalize_post(_sample_post())[0]]
def _minimal_template() -> str:
    return "<!doctype html><html><body>" + "".join(
        "{{" + name + "}}" for name in render_report.PLACEHOLDERS
    ) + "</body></html>"
def _classification(post_id: str = "1", **overrides) -> dict:
    result = {
        "post_id": post_id,
        "topic": "示例主题",
        "format": "tutorial",
        "funnel_stage": "education",
        "hook_type": "result_first",
        "series_name": None,
        "is_original": True,
        "has_product_placement": False,
        "analysis_labels": ["示例"],
        "classification_confidence": 0.9,
    }
    result.update(overrides)
    return result
def _performance_posts(*, missing_collected_at: str | None = None) -> list[dict]:
    posts = []
    for index in range(1, 16):
        post_id = f"{index:02d}"
        post = _sample_post(post_id)
        post["views"] = 100 + index
        post["collected_at"] = "2026-07-02T09:00:00+08:00"
        if post_id == missing_collected_at:
            post["collected_at"] = None
        posts.append(post)
    return posts
def _pipeline_module():
    return importlib.import_module("run_pipeline")
def _tree_snapshot(path: Path) -> dict[str, bytes]:
    return {
        str(item.relative_to(path)): item.read_bytes()
        for item in sorted(path.rglob("*"))
        if item.is_file()
    }
def _legacy_analysis_dir(tmp_path: Path, *, bad_link: bool = False) -> Path:
    target = tmp_path / "legacy"
    (target / "source").mkdir(parents=True)
    rows = _normalized_rows()
    normalized = normalize.normalize_in_memory(
        _sample_profile(),
        (json.dumps(_sample_post(), ensure_ascii=False) + "\n").encode(),
    )
    analysis_result = analyze.analyze_in_memory(
        _sample_profile(), rows, {"task_id": "legacy", "platform": "douyin"}
    )
    if bad_link:
        analysis_result.analysis["posts"][0]["post_id"] = "2"
        analysis_result.analysis["posts"][0]["post_url"] = (
            "https://www.douyin.com/video/2"
        )
    (target / "source" / "profile.json").write_text(
        json.dumps(_sample_profile(), ensure_ascii=False), encoding="utf-8"
    )
    (target / "normalized-posts.csv").write_text(
        normalized.csv_text, encoding="utf-8"
    )
    (target / "analysis.json").write_text(
        json.dumps(analysis_result.analysis, ensure_ascii=False), encoding="utf-8"
    )
    return target
def _authorized_terminal_coverage(**overrides) -> dict:
    coverage = {
        "requested_all": True,
        "is_exhaustive": True,
        "terminal_page_observed": True,
        "observed_page_count": 1,
        "observed_post_count": 1,
        "repeated_cursor_count": 0,
        "zero_new_page_count": 0,
        "stop_condition": "terminal_page",
    }
    coverage.update(overrides)
    return coverage
def _public_terminal_coverage(**overrides) -> dict:
    coverage = {
        "requested_all": True,
        "max_items": 10_000,
        "is_exhaustive": True,
        "terminal_page_observed": True,
        "observed_page_count": 1,
        "observed_post_count": 1,
        "repeated_cursor_count": 0,
        "stop_condition": "terminal_page",
    }
    coverage.update(overrides)
    return coverage
def _publication_precision_analysis(samples, **window):
    raw = []
    for post_id, timestamp, precision in samples:
        post = _sample_post(post_id)
        post["published_at"] = timestamp
        post["platform_metrics"] = {"published_at_precision": precision}
        raw.append(post)
    profile = _sample_profile()
    original = "".join(json.dumps(post) + "\n" for post in raw)
    normalized = normalize.normalize_in_memory(profile, original)
    result = analyze.analyze_in_memory(
        profile,
        normalized.rows,
        {"task_id": "publication-precision-cadence", "platform": "douyin", **window},
    )
    return normalized, result.analysis
def _run_sealed_cadence_cli(collection, output):
    artifacts_before = {
        path: path.read_bytes() for path in collection.rglob("*") if path.is_file()
    }
    repo = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [sys.executable, str(repo / "skill/scripts/run_pipeline.py"),
         "--input", str(collection), "--output", str(output)],
        capture_output=True, text=True, timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    assert (output / ".complete").is_file()
    assert {
        path: path.read_bytes() for path in collection.rglob("*") if path.is_file()
    } == artifacts_before
    return json.loads((output / "analysis.json").read_text(encoding="utf-8"))["publish_cadence"]

__all__ = [
    "COLLECTION_ARTIFACTS",
    "_sample_profile",
    "_sample_post",
    "_collection",
    "_normalized_rows",
    "_minimal_template",
    "_classification",
    "_performance_posts",
    "_pipeline_module",
    "_tree_snapshot",
    "_legacy_analysis_dir",
    "_authorized_terminal_coverage",
    "_public_terminal_coverage",
    "_publication_precision_analysis",
    "_run_sealed_cadence_cli",
]
