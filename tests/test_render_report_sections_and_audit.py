"""仪表盘可视化升级（P1）单元测试：轻量内联 SVG 图表与发布节奏渲染。

离线、确定性，直接调用 render_report 纯函数。
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from analysis import analyze, normalize, render_report

def _template_with_existing_placeholders():
    return "<html><body>" + "".join(
        f"{{{{{name}}}}}" for name in render_report.PLACEHOLDERS
    ) + "</body></html>"







def test_account_card_uses_douyin_unique_id_fallback_and_dashes_for_nulls():
    profile = {
        "platform": "douyin",
        "account_id": None,
        "account_name": None,
        "verified": None,
        "followers": None,
        "post_count": None,
        "bio": None,
        "profile_url": None,
        "platform_metrics": {"unique_id": "fallback-id", "total_likes": None},
    }

    md, html = render_report.build_account_card(profile)

    assert "| 抖音号 | fallback-id |" in md
    assert "| 获赞总量 | — |" in md
    assert "| 认证信息 | — |" in md
    assert "<td>抖音号</td><td>fallback-id</td>" in html
    assert "<td>获赞总量</td><td>—</td>" in html
    assert "<td>认证信息</td><td>—</td>" in html
    assert "None" not in md
    assert "None" not in html


def test_account_card_escapes_certification_text_in_both_formats():
    profile = {
        "platform": "weibo",
        "account_name": "安全测试",
        "verified": "<script>alert('verified')</script>|[link](javascript:x)",
        "platform_metrics": {"following": None},
    }

    md, html = render_report.build_account_card(profile)

    assert "<script>" not in md
    assert "[link](javascript:x)" not in md
    assert "&lt;script&gt;" in md
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<td>关注数</td><td>—</td>" in html


def test_sample_quality_and_limits_render_all_status_counts_with_zero_defaults():
    analysis = {
        "sample_boundary": {
            "requested": 4,
            "collected": 4,
            "valid": 3,
            "missing": 1,
            "restricted": 0,
            "excluded_flagged": 0,
            "status_counts": {"SUCCESS": 2, "PARTIAL": 1},
            "time_range": {},
        }
    }
    expected_rows = (
        ("SUCCESS", "2"),
        ("PARTIAL", "1"),
        ("FAILED", "0"),
        ("DELETED", "0"),
        ("RESTRICTED", "0"),
    )

    quality = render_report.build_quality_summary(analysis)
    limits = render_report.build_sample_limits(analysis, {})

    for md, html in (quality, limits):
        for status, count in expected_rows:
            assert f"| 采集状态 {status} | {count} |" in md
            assert f"<td>采集状态 {status}</td><td>{count}</td>" in html


@pytest.mark.parametrize(
    ("status", "version", "coverage", "status_label", "version_label"),
    [
        (
            "pending-model",
            None,
            {
                "total_count": 4,
                "classified_count": 0,
                "pending_count": 4,
                "rate": 0.0,
            },
            "pending-model（待分类）",
            "—",
        ),
        (
            "completed",
            "llm-1",
            {
                "total_count": 4,
                "classified_count": 4,
                "pending_count": 0,
                "rate": 1.0,
            },
            "completed（已完成）",
            "llm-1",
        ),
    ],
)
def test_task_info_renders_complete_classification_lifecycle_in_both_formats(
    status, version, coverage, status_label, version_label
):
    analysis = {
        "meta": {
            "classification_status": status,
            "classification_version": version,
            "classification_coverage": coverage,
        },
        "classification_status": status,
        "classification_version": version,
        "classification_coverage": coverage,
    }

    md, html = render_report.build_task_info(analysis, {}, [])

    expected = (
        status_label,
        version_label,
        "分类总数 (total_count)",
        "4",
        "已分类数 (classified_count)",
        "待分类数 (pending_count)",
        "分类覆盖率 (rate)",
        "0.0000" if status == "pending-model" else "1.0000",
    )
    for rendered in (md, html):
        for value in expected:
            assert value in rendered
    if status == "pending-model":
        assert "classification_version = pending-model" not in md
        assert "classification_version = pending-model" not in html


def test_bilibili_task_info_and_limits_disclose_dynamic_coverage_gap():
    analysis = {
        "meta": {
            "platform": "bilibili",
            "diagnostic_code": "BILIBILI_DYNAMIC_DISCOVERY",
            "collection_coverage": {
                "regular_source": "medialist",
                "regular_observed_count": 29,
                "dynamic_status": "ACCESS_RESTRICTED",
                "dynamic_observed_count": 0,
            },
        },
        "sample_boundary": {
            "requested": 30,
            "collected": 29,
            "valid": 29,
            "missing": 1,
            "restricted": 0,
            "excluded_flagged": 0,
            "status_counts": {"SUCCESS": 29},
            "time_range": {},
        },
    }

    task_md, task_html = render_report.build_task_info(analysis, {}, [])
    limits_md, limits_html = render_report.build_sample_limits(analysis, {})

    for rendered in (task_md, task_html):
        assert "BILIBILI_DYNAMIC_DISCOVERY" in rendered
        assert "medialist" in rendered
        assert "ACCESS_RESTRICTED" in rendered
        assert "29" in rendered
    for rendered in (limits_md, limits_html):
        assert "动态入口" in rendered
        assert "ACCESS_RESTRICTED" in rendered
        assert "可能遗漏仅出现在动态入口的公开视频" in rendered


def test_bilibili_legacy_artifact_discloses_unrecorded_dynamic_coverage():
    analysis = {
        "meta": {
            "platform": "bilibili",
            "collection_coverage": {
                "requested_all": False,
                "is_exhaustive": False,
            },
        },
        "sample_boundary": {
            "requested": 30,
            "collected": 29,
            "valid": 29,
            "missing": 0,
            "restricted": 0,
            "excluded_flagged": 0,
            "status_counts": {"SUCCESS": 29},
            "time_range": {},
        },
    }

    task_md, task_html = render_report.build_task_info(analysis, {}, [])
    limits_md, limits_html = render_report.build_sample_limits(analysis, {})

    for rendered in (task_md, task_html):
        assert "B站动态入口状态" in rendered
        assert "未记录（旧产物/未知）" in rendered
    for rendered in (limits_md, limits_html):
        assert "动态入口覆盖状态未记录" in rendered
        assert "无法确认动态入口是否完成" in rendered
        assert "可能遗漏仅出现在动态入口的公开视频" in rendered


def test_content_patterns_separate_pending_from_model_unknown_and_other():
    analysis = {
        "posts": [
            {"topic": None, "format": None, "funnel_stage": None, "hook_type": None},
            {
                "topic": "unknown",
                "format": "other",
                "funnel_stage": "unknown",
                "hook_type": "unknown",
            },
            {
                "topic": "<script>topic</script>|[x](javascript:y)",
                "format": "tutorial",
                "funnel_stage": "education",
                "hook_type": "question",
            },
        ]
    }

    md, html = render_report.build_content_patterns(analysis)

    for rendered in (md, html):
        assert "待分类" in rendered
        assert "unknown（模型无法判断）" in rendered
        assert "other" in rendered
        assert "未分类/unknown" not in rendered
        assert "<script>" not in rendered
    assert "&lt;script&gt;topic&lt;/script&gt;" in md
    assert "&lt;script&gt;topic&lt;/script&gt;" in html


def test_content_patterns_render_comment_evidence_contract_in_both_formats():
    analysis = {
        "meta": {"platform": "douyin"},
        "posts": [],
        "comment_analysis": {
            "schema_version": 1,
            "status": "collected_pending_model",
            "requested": True,
            "sampled_comment_count": 2,
            "eligible_parent_posts": 3,
            "covered_parent_posts": 1,
            "parent_coverage_rate": 1 / 3,
            "collection_ledger": {
                "attempted_posts": 3,
                "comments_collected": 2,
                "empty_results": 1,
                "failures": 1,
                "per_post_limit": 20,
                "stop_reason": None,
            },
            "field_coverage": {
                "author": {"present": 1, "total": 2, "rate": 0.5},
                "text": {"present": 2, "total": 2, "rate": 1.0},
                "likes": {"present": 1, "total": 2, "rate": 0.5},
                "published_at": {"present": 0, "total": 2, "rate": 0.0},
                "collected_at": {"present": 2, "total": 2, "rate": 1.0},
            },
            "representative_selection": {
                "max_parent_posts": 3,
                "max_per_parent": 1,
                "order": "visible_likes_desc_then_source_line",
            },
            "representative_comments": [
                {
                    "comment_id": "c1",
                    "parent_post_id": "1001",
                    "parent_post_url": "https://www.douyin.com/video/1001",
                    "author": None,
                    "text": "公开问题",
                    "likes": None,
                    "published_at": None,
                    "collected_at": "2026-07-03T10:00:00+08:00",
                    "source_artifact": "source/comments.jsonl",
                    "source_line": 2,
                }
            ],
            "semantic": {
                "status": "pending-model",
                "model_version": None,
                "insights": None,
            },
            "limitations": ["仅为公开评论样本。"],
        },
    }

    md, html = render_report.build_content_patterns(analysis)

    for rendered in (md, html):
        for expected in (
            "评论证据",
            "collected_pending_model",
            "2",
            "1/3",
            "0.3333",
            "attempted_posts",
            "comments_collected",
            "empty_results",
            "failures",
            "per_post_limit",
            "stop_reason",
            "字段覆盖率",
            "author",
            "published_at",
            "代表评论",
            "c1",
            "公开问题",
            "source/comments.jsonl:2",
            "pending-model",
            "语义洞察待模型处理",
            "仅为公开评论样本。",
        ):
            assert expected in rendered
        assert "高频问题" not in rendered
        assert "争议点" not in rendered
        assert "需求洞察" not in rendered
    assert "—" in md
    assert "—" in html
    assert (
        "[作品 1001](https://www.douyin.com/video/1001)" in md
    )
    assert (
        'href="https://www.douyin.com/video/1001"' in html
    )


def test_comment_report_escapes_hostile_fields_and_drops_noncanonical_link():
    hostile = '<script>alert(1)</script>|![x](javascript:y)'
    analysis = {
        "meta": {"platform": "douyin"},
        "posts": [],
        "comment_analysis": {
            "schema_version": 1,
            "status": "collected_pending_model",
            "requested": True,
            "sampled_comment_count": 1,
            "eligible_parent_posts": 1,
            "covered_parent_posts": 1,
            "parent_coverage_rate": 1.0,
            "collection_ledger": {
                "attempted_posts": 1,
                "comments_collected": 1,
                "empty_results": 0,
                "failures": 0,
                "per_post_limit": 20,
                "stop_reason": None,
            },
            "field_coverage": {},
            "representative_selection": {
                "max_parent_posts": 3,
                "max_per_parent": 1,
                "order": "visible_likes_desc_then_source_line",
            },
            "representative_comments": [{
                "comment_id": hostile,
                "parent_post_id": hostile,
                "parent_post_url": "https://evil.example/video/1001",
                "author": hostile,
                "text": hostile,
                "likes": 1,
                "published_at": None,
                "collected_at": None,
                "source_artifact": "source/comments.jsonl",
                "source_line": 1,
            }],
            "semantic": {
                "status": "pending-model",
                "model_version": None,
                "insights": None,
            },
            "limitations": [hostile],
        },
    }

    md, html = render_report.build_content_patterns(analysis)

    for rendered in (md, html):
        assert "<script>" not in rendered
        assert "https://evil.example" not in rendered
    assert "[x](javascript:" not in md
    assert 'href="javascript:' not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in md
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "href=" not in html


def _auditable_performance_item(**overrides):
    item = {
        "platform": "douyin",
        "post_id": "1001",
        "title": "审计样本",
        "post_url": "https://www.douyin.com/video/1001",
        "evidence_url": "https://www.douyin.com/video/1001",
        "item_url_known": True,
        "url_kind": "item",
        "published_at": "2026-07-01T12:30:00+08:00",
        "main_metric": "likes",
        "value": 42,
        "relative_to_main_median": 1.25,
        "metrics": {
            "views": 1000,
            "likes": 42,
            "comments": 3,
            "favorites": 4,
            "shares": 5,
            "coins": None,
            "danmaku": None,
        },
        "collected_at": "2026-07-02T09:00:00+08:00",
        "collection_source": None,
        "rank": 1,
    }
    item.update(overrides)
    return item


def _auditable_performance_items(count):
    return [
        _auditable_performance_item(
            post_id=str(1000 + index),
            title=f"样本 {index}",
            post_url=f"https://www.douyin.com/video/{1000 + index}",
            evidence_url=f"https://www.douyin.com/video/{1000 + index}",
            rank=index + 1,
            value=100 - index,
        )
        for index in range(count)
    ]


def test_decision_summary_connects_computed_metrics_to_content_evidence():
    top_post = _auditable_performance_item(
        title="最高触达作品",
        value=10_771,
        main_metric="views",
        metrics={
            "views": 10_771,
            "likes": 420,
            "comments": 31,
            "favorites": 89,
            "shares": 12,
            "coins": None,
            "danmaku": None,
        },
    )
    posts = [
        {
            **_auditable_performance_item(
                post_id=str(2000 + index),
                post_url=f"https://www.douyin.com/video/{2000 + index}",
                evidence_url=f"https://www.douyin.com/video/{2000 + index}",
            ),
            "topic": "校园" if index < 12 else "游戏",
            "format": "故事" if index < 11 else "实况",
        }
        for index in range(20)
    ]
    analysis = {
        "meta": {
            "platform": "douyin",
            "main_sort_metric": "views",
            "evidence_is_exhaustive": True,
            "classification_status": "completed",
            "business_insight_status": "completed",
        },
        "classification_status": "completed",
        "sample_boundary": {
            "valid": 20,
            "time_range": {
                "content_earliest": "2024-01-01",
                "content_latest": "2026-07-01",
            },
        },
        "metric_summary": {
            "views": {
                "count": 20,
                "median": 212,
                "p25": 70,
                "p75": 427,
                "minimum": 12,
                "maximum": 10_771,
                "missing_rate": 0.0,
            }
        },
        "engagement": {
            "view_based_engagement_rate": {
                "count": 20,
                "median": 0.08,
            },
            "deep_approval_rate": {"count": 20, "median": 0.03},
            "community_discussion_rate": {"count": 20, "median": 0.012},
        },
        "publish_cadence": {
            "median_interval_hours": 288,
            "cadence_inference_allowed": True,
        },
        "high_performance": [top_post],
        "posts": posts,
    }

    markdown, html = render_report.build_decision_summary(analysis)

    for rendered in (markdown, html):
        assert "20 条有效作品" in rendered
        assert "播放中位数 212" in rendered
        assert "70–427" in rendered
        assert "峰值约为中位数 50.8 倍" in rendered
        assert "播放互动率中位数 8.0%" in rendered
        assert "深度认可率 3.0%" in rendered
        assert "社群讨论率 1.2%" in rendered
        assert "主题「校园」占 60.0%（12/20）" in rendered
        assert "发布间隔中位数 12.0 天" in rendered
        assert "最高触达作品" in rendered
    assert "[作品链接](https://www.douyin.com/video/1001)" in markdown
    assert 'href="https://www.douyin.com/video/1001"' in html


@pytest.mark.parametrize("goal", [None, "互动", "曝光"])
@pytest.mark.parametrize("observed_views", [14, 15])
def test_decision_summary_reach_links_confirm_the_displayed_peak(goal, observed_views):
    """Reach and engagement may rank the same public posts in opposite order."""
    profile = {"platform": "douyin", "account_id": "1234", "account_name": "样本账号"}
    views = [10_000, 100, *(200 + i * 100 for i in range(2, 15))]
    posts = [
        {
            "platform": "douyin",
            "post_id": str(1001 + i),
            "post_url": f"https://www.douyin.com/video/{1001 + i}",
            "title": "触达峰值作品" if i == 0 else "互动峰值作品" if i == 1 else f"样本 {i}",
            "content_type": "video",
            "published_at": "2026-07-15T10:20:00+08:00",
            "collected_at": "2026-07-16T10:20:00+08:00",
            "collection_status": "SUCCESS",
            "views": views[i] if i < observed_views else None,
            "likes": 50 if i == 0 else 99 if i == 1 else 1,
            "comments": 0,
            "favorites": 0,
            "shares": 0,
        }
        for i in range(15)
    ]
    normalized = normalize.normalize_in_memory(
        profile, "".join(json.dumps(post, ensure_ascii=False) + "\n" for post in posts)
    )
    analysis = analyze.analyze_in_memory(
        profile,
        normalized.rows,
        {"platform": "douyin", "task_id": "synthetic", "task_status": "SUCCESS", "analysis_goal": goal},
    ).analysis
    result = render_report.render_in_memory(
        profile=profile,
        posts_csv=normalized.rows,
        analysis=analysis,
        template=_template_with_existing_placeholders(),
    )
    md_row = next(line for line in result.markdown.splitlines() if line.startswith("| 触达基线 |"))
    html_row = result.html.split("<td>触达基线</td>", 1)[1].split("</tr>", 1)[0]
    for row in (md_row, html_row):
        assert "峰值 10,000" in row
        assert "/video/1002" not in row
        if observed_views == 15:
            assert "/video/1001" in row
        else:
            assert "analysis.json · metric_summary.views" in row
            assert "/video/" not in row
    if goal != "曝光" and isinstance(analysis["high_performance"], list):
        # Only the summary link changes; full performance still picks interaction.
        assert analysis["high_performance"][0]["post_id"] == "1002"
        assert "/video/1002" in result.markdown.replace(md_row, "")


def test_decision_summary_uses_aggregate_evidence_when_reach_record_cannot_prove_peak():
    actual = _auditable_performance_item(main_metric="views", value=100, metrics={"views": 100})
    analysis = {
        "meta": {"platform": "douyin", "main_sort_metric": "engagement_sum"},
        "metric_summary": {"views": {"median": 90, "p25": 80, "p75": 100, "maximum": 1000}},
        "high_performance": [_auditable_performance_item(main_metric="engagement_sum", value=1000)],
        "performance_axes": {"reach": {"main_metric": "views", "high": [actual]}},
    }
    both = render_report.build_decision_summary(analysis)
    for rendered in both:
        assert "峰值 1,000" in rendered
        assert "analysis.json · metric_summary.views" in rendered
        assert "/video/" not in rendered


def test_render_places_decision_summary_before_detailed_sections():
    top_post = _auditable_performance_item(
        main_metric="views",
        value=1000,
        metrics={"views": 1000},
    )
    analysis = {
        "classification_status": "completed",
        "meta": {
            "platform": "douyin",
            "account_name": "摘要账号",
            "classification_status": "completed",
            "main_sort_metric": "views",
            "evidence_is_exhaustive": False,
        },
        "sample_boundary": {
            "valid": 20,
            "time_range": {
                "content_earliest": "2026-01-01",
                "content_latest": "2026-07-01",
            },
        },
        "metric_summary": {
            "views": {
                "count": 20,
                "median": 200,
                "p25": 100,
                "p75": 400,
                "minimum": 10,
                "maximum": 1000,
                "missing_rate": 0.0,
            }
        },
        "high_performance": [top_post],
        "low_performance": [],
        "posts": [],
    }

    result = render_report.render_in_memory(
        profile={"platform": "douyin", "account_name": "摘要账号"},
        posts_csv=[{"post_url": top_post["post_url"]}],
        analysis=analysis,
        template=_template_with_existing_placeholders(),
    )

    assert result.markdown.index("**决策摘要**") < result.markdown.index(
        "## 1. 报告标题与任务信息"
    )
    assert "决策摘要" in result.html
    assert result.html.index("决策摘要") < result.html.index("任务状态")


def test_render_rejects_reversed_metric_quantiles():
    analysis = {
        "classification_status": "completed",
        "meta": {
            "platform": "bilibili",
            "account_name": "分位数校验账号",
            "classification_status": "completed",
            "main_sort_metric": "views",
            "evidence_is_exhaustive": False,
        },
        "sample_boundary": {"valid": 20},
        "metric_summary": {
            "views": {
                "count": 20,
                "median": 212,
                "p25": 427,
                "p75": 70,
                "minimum": 12,
                "maximum": 10_771,
                "missing_rate": 0.0,
            }
        },
        "high_performance": [],
        "low_performance": [],
        "posts": [],
    }

    with pytest.raises(
        render_report.RenderError,
        match="metric_summary.views quantiles are inconsistent",
    ):
        render_report.render_in_memory(
            profile={
                "platform": "bilibili",
                "account_name": "分位数校验账号",
            },
            posts_csv=[],
            analysis=analysis,
            template=_template_with_existing_placeholders(),
        )


def test_human_report_limits_high_group_without_mutating_audit_payload():
    items = _auditable_performance_items(12)
    analysis = {
        "meta": {"platform": "douyin", "main_sort_metric": "likes"},
        "high_performance": items,
        "low_performance": [],
        "core_insights": [{
            "id": "performance-high",
            "kind": "high_performance",
            "statement": "完整高表现组。",
            "main_metric": "likes",
            "evidence": [
                {
                    "post_id": item["post_id"],
                    "url": item["evidence_url"],
                    "url_kind": "item",
                    "collected_at": item["collected_at"],
                    "metrics": item["metrics"],
                    "rank": item["rank"],
                    "value": item["value"],
                }
                for item in items
            ],
        }],
    }

    markdown, html = render_report.build_high_performance(analysis)

    for rendered in (markdown, html):
        assert rendered.count("item（作品链接）") == 5
        assert "完整高表现组共 12 条" in rendered
        assert "完整证据保存在 analysis.json" in rendered
        assert "1004" in rendered
        assert "1005" not in rendered
        assert "核心洞察 performance-high" not in rendered
    assert len(analysis["high_performance"]) == 12
    assert len(analysis["core_insights"][0]["evidence"]) == 12


def test_human_report_uses_most_extreme_low_group_representatives():
    items = _auditable_performance_items(12)
    analysis = {
        "meta": {"platform": "douyin", "main_sort_metric": "likes"},
        "high_performance": [],
        "low_performance": items,
        "core_insights": [],
    }

    markdown, html = render_report.build_low_performance(analysis)

    for rendered in (markdown, html):
        assert rendered.count("item（作品链接）") == 5
        assert "完整低表现组共 12 条" in rendered
        assert "1007" in rendered
        assert "1011" in rendered
        assert "1006" not in rendered
    assert len(analysis["low_performance"]) == 12
