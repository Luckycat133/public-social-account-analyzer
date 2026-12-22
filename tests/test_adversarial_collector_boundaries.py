"""Round 4 adversarial regression tests for physical monolith decomposition and contracts."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILL_ROOT = REPO_ROOT / "skill"
SCRIPTS_ROOT = SKILL_ROOT / "scripts"

DECOMPOSED_MODULES = (
    "skill/scripts/analysis/analyze.py",
    "skill/scripts/analysis/_metrics.py",
    "skill/scripts/analysis/_cadence_coverage.py",
    "skill/scripts/analysis/_evidence_builders.py",
    "skill/scripts/collect.py",
    "skill/scripts/_collect_cli.py",
    "skill/scripts/_collect_session.py",
    "skill/scripts/_collect_recovery.py",
    "skill/scripts/_collect_finalize.py",
    "skill/scripts/analysis/render_report.py",
    "skill/scripts/analysis/_report_html.py",
    "skill/scripts/analysis/_report_patterns.py",
    "skill/scripts/analysis/_report_sections.py",
    "skill/scripts/collectors/_douyin_browser_transport.py",
    "skill/scripts/collectors/_douyin_cdp_client.py",
    "skill/scripts/collectors/_douyin_dom_extractors.py",
)

INTERNAL_TOP_LEVEL_MODULES = {
    path.stem for path in SCRIPTS_ROOT.rglob("*.py")
} | {"analysis", "collectors"}


def test_all_decomposed_modules_stay_under_900_lines() -> None:
    for rel_path in DECOMPOSED_MODULES:
        path = REPO_ROOT / rel_path
        assert path.is_file(), f"Missing decomposed module: {rel_path}"
        line_count = len(path.read_text(encoding="utf-8").splitlines())
        assert line_count < 900, f"{rel_path} has {line_count} lines (limit < 900)"


def test_collection_recovery_keeps_the_legacy_session_and_cli_imports() -> None:
    import _collect_recovery
    import _collect_session
    import collect

    for name in (
        "_canonical_resume_identity", "_load_existing_posts", "_parse_resume_posts",
        "_latest_resume_published_at", "_merge_incremental", "_checkpoint_parameters",
        "_load_collection_checkpoint", "_write_collection_checkpoint",
    ):
        implementation = getattr(_collect_recovery, name)
        assert getattr(_collect_session, name) is implementation
        assert getattr(collect, name) is implementation


def _stdlib_module_names() -> set[str]:
    stdlib_names = set(getattr(sys, "stdlib_module_names", ()))
    if stdlib_names:
        return stdlib_names | {"__future__"}

    import os
    import sysconfig

    names = set(sys.builtin_module_names) | {"__future__", "msvcrt"}
    stdlib_dir = Path(os.path.dirname(os.__file__))
    for entry in stdlib_dir.iterdir():
        if entry.name.startswith("_"):
            continue
        if entry.is_file() and entry.suffix == ".py":
            names.add(entry.stem)
        elif entry.is_dir() and (entry / "__init__.py").is_file():
            names.add(entry.name)
    dynload_dir = Path(sysconfig.get_path("platstdlib") or stdlib_dir) / "lib-dynload"
    if dynload_dir.is_dir():
        for entry in dynload_dir.iterdir():
            if entry.is_file() and entry.suffix == ".so":
                names.add(entry.name.split(".", 1)[0])
    return names


def test_all_skill_python_files_pass_py39_ast_and_stdlib_only_imports() -> None:
    stdlib_names = _stdlib_module_names()
    allowed_roots = stdlib_names | INTERNAL_TOP_LEVEL_MODULES
    py_files = sorted(SKILL_ROOT.rglob("*.py"))
    assert py_files

    for py_file in py_files:
        source = py_file.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(py_file), feature_version=(3, 9))
        if py_file.relative_to(REPO_ROOT).as_posix() == "skill/scripts/sign_server.py":
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root in allowed_roots, (
                        f"Third-party import {alias.name!r} in {py_file.relative_to(REPO_ROOT)}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                root = node.module.split(".")[0]
                assert root in allowed_roots, (
                    f"Third-party import {node.module!r} in {py_file.relative_to(REPO_ROOT)}"
                )


def test_render_report_shared_global_containers_and_default_template(tmp_path) -> None:
    from analysis import _report_html, analyze, render_report

    assert render_report.WARNINGS is _report_html.WARNINGS
    assert render_report.KNOWN_POST_URLS is _report_html.KNOWN_POST_URLS
    assert render_report.REFERENCED_POST_URLS is _report_html.REFERENCED_POST_URLS
    assert render_report._RENDER_STATE is _report_html._RENDER_STATE

    work = tmp_path / "unsealed_task"
    (work / "source").mkdir(parents=True)
    profile = {
        "platform": "bilibili",
        "account_id": "123",
        "account_name": "测试账号",
        "profile_url": "https://space.bilibili.com/123",
        "followers": 1000,
        "post_count": 1,
        "field_visibility": {"followers": "visible"},
    }
    row = {
        "platform": "bilibili",
        "post_id": "BV1abc",
        "post_url": "https://www.bilibili.com/video/BV1abc",
        "published_at": "2026-10-01T12:00:00+08:00",
        "published_at_precision": "datetime",
        "content_type": "video",
        "title": "测试标题",
        "text": "测试简介",
        "duration_seconds": "60",
        "hashtags": "[]",
        "views": "100",
        "likes": "10",
        "comments": "2",
        "favorites": "3",
        "shares": "1",
        "coins": "1",
        "danmaku": "0",
        "is_pinned": "false",
        "is_repost": "false",
        "is_promoted": "false",
        "collection_status": "SUCCESS",
        "collection_status_source": "collector",
        "collected_at": "2026-10-02T12:00:00+08:00",
        "source_url": "https://www.bilibili.com/video/BV1abc",
        "platform_metrics": "{}",
        "field_visibility": "{}",
    }
    (work / "source" / "profile.json").write_text(
        json.dumps(profile, ensure_ascii=False), encoding="utf-8"
    )
    import csv

    with (work / "normalized-posts.csv").open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(row.keys()))
        writer.writeheader()
        writer.writerow(row)
    analysis_payload = analyze.analyze_in_memory(
        profile, [row], {"task_id": "t1", "platform": "bilibili"}
    ).analysis
    (work / "analysis.json").write_text(
        json.dumps(analysis_payload, ensure_ascii=False), encoding="utf-8"
    )
    assert render_report.main(["--input", str(work)]) == 0
    assert (work / "dashboard.html").is_file()
    assert (work / "account-analysis-report.md").is_file()


def test_collect_cross_module_monkeypatch_seams(monkeypatch, tmp_path) -> None:
    import collect

    monkeypatch.setattr(collect, "_event_timestamp", lambda: "2026-12-05T00:00:00+08:00")
    entry = collect._make_error_entry("check_access", "LOGIN_REQUIRED")
    assert entry["occurred_at"] == "2026-12-05T00:00:00+08:00"

    called = {"count": 0}

    def fake_cookie_root():
        called["count"] += 1
        return str(tmp_path)

    monkeypatch.setattr(collect, "_repository_root_cookie_root", fake_cookie_root)
    bundle = collect._load_platform_cookies(
        bilibili_cookie_file=None,
        douyin_cookie_file=None,
        weibo_cookie_file=None,
        xiaohongshu_cookie_file=None,
        cookie_workspace_root=None,
    )
    assert bundle is not None
    assert bundle[2] == str(tmp_path)
    assert called["count"] == 1


def test_out_of_repo_unpacked_skill_python_no_site_entrypoints(tmp_path) -> None:
    from tools.package_skill import package_skill

    archive = tmp_path / "packaged.skill"
    package_skill(SKILL_ROOT, archive)
    extracted = tmp_path / "unpacked"
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(extracted)

    scripts = extracted / "skill" / "scripts"
    for rel in (
        "collect.py",
        "run_pipeline.py",
        "analysis/analyze.py",
        "analysis/render_report.py",
        "analysis/compare.py",
        "analysis/pattern_library.py",
    ):
        proc = subprocess.run(
            [sys.executable, "-S", str(scripts / rel), "--help"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{rel} failed under python -S: {proc.stderr}"
