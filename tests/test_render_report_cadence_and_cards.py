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



def test_safe_get_preserves_explicit_none_and_defaults_missing_paths():
    payload = {"meta": {"classification_status": None}}

    assert render_report._safe_get(
        payload, "meta", "classification_status", default="missing"
    ) is None
    assert render_report._safe_get(
        payload, "meta", "stop_reason", default="missing"
    ) == "missing"


def test_disclaimer_alignment_uses_task_contract_source():
    scripts = Path(__file__).resolve().parents[1] / "skill" / "scripts"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(scripts)
    code = """
import json
import task_contract
task_contract.PUBLIC_PAGE_DISCLAIMER = "PUBLIC-DISCLAIMER-SENTINEL"
task_contract.AUTHORIZED_DISCLAIMER = "AUTHORIZED-DISCLAIMER-SENTINEL"
from analysis import render_report
print(json.dumps([
    render_report.PUBLIC_PAGE_DISCLAIMER,
    render_report.AUTHORIZED_DISCLAIMER,
]))
"""
    result = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    assert json.loads(result.stdout) == [
        "PUBLIC-DISCLAIMER-SENTINEL",
        "AUTHORIZED-DISCLAIMER-SENTINEL",
    ]


# ---------------------------------------------------------------------------
# 发布时段分布（24 小时柱状图）
# ---------------------------------------------------------------------------
def test_hour_distribution_empty_returns_empty():
    assert render_report.svg_post_hour_distribution({}) == ""


def test_hour_distribution_renders_bars():
    dist = {str(h): (3 if h == 9 else (1 if h == 20 else 0)) for h in range(24)}
    svg = render_report.svg_post_hour_distribution(dist)
    assert "<svg" in svg and "</svg>" in svg
    # 应有 24 根柱子（rect）
    assert svg.count("<rect") == 24
    # 峰值时段 09:00 计 3 条，tooltip 中出现
    assert "09:00 — 3 条" in svg


# ---------------------------------------------------------------------------
# 发布节奏章节接入时段分布（MD + HTML 双输出）
# ---------------------------------------------------------------------------
def _sample_analysis():
    return {
        "publish_cadence": {
            "total_posts": 5,
            "coverage_days": 5,
            "coverage_weeks": 1,
            "weekly_avg": 5,
            "median_interval_hours": 24,
            "longest_gap_hours": 48,
            "interval_unit": "hours",
            "weekday_weekend": {
                "weekday_count": 3, "weekend_count": 2,
                "weekday_pct": 0.6, "weekend_pct": 0.4,
            },
            "weekday_distribution": {str(i): (1 if i in (0, 1, 2) else 0) for i in range(7)},
            "hour_distribution": {str(h): (5 if h == 20 else (2 if h == 21 else 0)) for h in range(24)},
            "monthly_distribution": {},
            "seasonal_intensity": None,
            "break_month_share": None,
            "seasonal_note": None,
        },
        "posts": [],
    }


def test_build_publish_cadence_includes_hour_distribution():
    md, html = render_report.build_publish_cadence(_sample_analysis())
    # MD 含峰值时段摘要
    assert "发布时段分布" in md
    assert "20:00（5 条）" in md
    assert "白天(06:00" in md and "深夜(22:00" in md
    # HTML 含内联 SVG 图表
    assert "发布时段分布（24 小时）" in html
    assert "<svg" in html


def test_timeline_scatter_excludes_unconfirmed_timestamps_from_both_axes():
    midnight = {
        "post_id": "confirmed", "published_at": "2026-12-01T00:00:00Z",
        "published_at_precision": "datetime", "metrics": {"views": 0},
    }
    # Older reports have no precision field, but their timestamps remain usable.
    legacy = {
        "post_id": "legacy", "published_at": "2026-12-01T12:00:00Z",
        "metrics": {"views": 20},
    }
    unknown = {
        "post_id": "unknown", "published_at": "2021-01-01T09:00:00Z",
        "published_at_precision": "unknown", "metrics": {"views": 9000},
    }
    date_only = {
        "post_id": "date", "published_at": "2027-01-01T00:00:00Z",
        "published_at_precision": "date", "metrics": {"views": 8000},
    }
    expected = render_report.svg_timeline_scatter([midnight, legacy])
    assert "confirmed: views=0" in expected and "legacy: views=20" in expected
    report = _sample_analysis()
    report["posts"] = [unknown, midnight, date_only, legacy]
    _, html = render_report.build_publish_cadence(report)
    assert expected in html


@pytest.mark.parametrize("precision", ["date", "unknown"])
def test_timeline_scatter_requires_two_usable_points(precision):
    post = {"published_at": "2026-12-01T00:00:00Z", "metrics": {"views": 10}}
    unconfirmed = dict(post, published_at="2026-12-02T00:00:00Z", published_at_precision=precision)
    assert render_report.svg_timeline_scatter([post, unconfirmed]) == ""


def test_active_publication_day_label_does_not_imply_calendar_span():
    analysis = _sample_analysis()

    md, html = render_report.build_publish_cadence(analysis)

    for rendered in (md, html):
        assert "活跃发布日数" in rendered
        assert "覆盖天数" not in rendered
    assert analysis["publish_cadence"]["coverage_days"] == 5


def test_legacy_markdown_uses_same_active_publication_day_label():
    empty_stats = {
        "count": 0,
        "median": None,
        "p25": None,
        "p75": None,
        "minimum": None,
        "maximum": None,
        "missing_rate": None,
    }
    report = analyze.generate_report(
        {
            "classification_status": "pending-model",
            "classification_coverage": {
                "total_count": 1,
                "classified_count": 0,
                "rate": 0.0,
            },
        },
        {
            "requested": 1,
            "collected": 1,
            "valid": 1,
            "missing": 0,
            "restricted": 0,
            "excluded_flagged": 0,
            "time_range": {
                "task_date_from": None,
                "task_date_to": None,
                "content_earliest": "2026-01-01",
                "content_latest": "2026-01-30",
            },
            "field_coverage": {},
        },
        {
            "total_posts": 2,
            "coverage_days": 2,
            "coverage_weeks": 5,
            "weekly_avg": 0.4,
            "median_interval_hours": 696,
            "longest_gap_hours": 696,
            "weekday_distribution": {str(index): 0 for index in range(7)},
            "weekday_weekend": {
                "weekday_count": 2,
                "weekend_count": 0,
                "weekday_pct": 1.0,
                "weekend_pct": 0.0,
            },
        },
        {},
        {
            "view_based_engagement_rate": empty_stats,
            "follower_based_engagement_ratio": empty_stats,
            "followers": None,
        },
        "INSUFFICIENT_SAMPLE",
        "INSUFFICIENT_SAMPLE",
        "views",
    )

    assert "活跃发布日数:2" in report
    assert "覆盖天数" not in report


def test_completed_taxonomy_report_does_not_warn_that_it_may_be_pending():
    analysis = {
        "classification_status": "completed",
        "meta": {"classification_status": "completed"},
        "posts": [{"format": "news"}, {"format": "news"}],
        "sample_boundary": {"valid": 20},
    }

    strategy_md, strategy_html = render_report.build_strategy(analysis, {})
    limits_md, limits_html = render_report.build_sample_limits(analysis, {})

    for rendered in (strategy_md, strategy_html, limits_md, limits_html):
        assert "可能为 pending-model" not in rendered
        assert "分类已完成" in rendered


def test_content_structure_labels_platform_carrier_separately_from_model_format():
    md, html = render_report.build_content_structure(
        {}, [{"content_type": "other", "is_pinned": False}]
    )

    for rendered in (md, html):
        assert "平台内容载体" in rendered
        assert "content_type" in rendered
        assert "模型分类的内容形式（format）" in rendered


def test_high_performance_renders_analyzer_value_field():
    analysis = {
        "meta": {"main_sort_metric": "likes"},
        "high_performance": [
            {
                "post_id": "idx-example",
                "title": "财政贴息政策解读",
                "post_url": None,
                "evidence_url": "https://www.douyin.com/user/example",
                "item_url_known": False,
                "value": 3791,
                "rank": 1,
                "reason": "主指标 likes = 3791",
            }
        ],
        "low_performance": [],
    }

    md, html = render_report.build_high_performance(analysis)

    assert "点赞: 3,791" in md
    assert "点赞: 3,791" in html
    assert "财政贴息政策解读" in md
    assert "财政贴息政策解读" in html
    assert "href=" not in html


def test_radar_is_suppressed_when_only_one_metric_is_visible():
    high = [{"metrics": {"likes": 10, "views": None, "comments": None}}]
    low = [{"metrics": {"likes": 2, "views": None, "comments": None}}]

    assert render_report.svg_high_low_radar(
        high, low, ["views", "likes", "comments"]
    ) == ""


def test_markdown_table_escapes_untrusted_markup_but_keeps_trusted_links():
    hostile = (
        "账号|越界 ![pixel](https://tracker.example/pixel.png) "
        "[点击](javascript:alert(1)) <img src=https://tracker.example/x>"
    )

    table = render_report.md_table(
        ["字段", "值"],
        [
            ["账号名称", hostile],
            [
                "账号主页",
                render_report.link_md(
                    "https://www.douyin.com/user/example",
                    "https://www.douyin.com/user/example",
                ),
            ],
        ],
    )

    assert "账号\\|越界" in table
    assert "![pixel](" not in table
    assert "[点击](javascript:" not in table
    assert "<img" not in table
    assert (
        "[https://www.douyin.com/user/example]"
        "(https://www.douyin.com/user/example)"
    ) in table


def test_high_and_low_performance_render_index_metric_note():
    analysis = {
        "meta": {
            "main_sort_metric": "likes",
            "collection_source": "douyin_search_index",
        },
        "performance_meta": {
            "metric_note": (
                "搜索索引只确认了卡片可见点赞数；"
                "不把缺失的评论、收藏、分享推算为总互动。"
            )
        },
        "high_performance": [
            {
                "post_id": "idx-example",
                "title": "索引标题",
                "post_url": None,
                "item_url_known": False,
                "value": 3791,
            }
        ],
        "low_performance": [],
    }

    high_md, high_html = render_report.build_high_performance(analysis)
    low_md, low_html = render_report.build_low_performance(analysis)

    for rendered in (high_md, high_html, low_md, low_html):
        assert "搜索索引只确认了卡片可见点赞数" in rendered
    assert "索引可见点赞: 3,791" in high_md
    assert "索引可见点赞: 3,791" in high_html


def test_non_exhaustive_index_cadence_is_labeled_as_sample_distribution():
    analysis = _sample_analysis()
    analysis["meta"] = {
        "collection_source": "douyin_jingxuan",
        "evidence_is_exhaustive": False,
    }
    analysis["publish_cadence"]["cadence_inference_allowed"] = False
    analysis["publish_cadence"]["weekly_avg"] = None
    analysis["publish_cadence"]["median_interval_hours"] = None
    analysis["publish_cadence"]["longest_gap_hours"] = None

    md, html = render_report.build_publish_cadence(analysis)

    for rendered in (md, html):
        assert "可见样本数量" in rendered
        assert "仅描述可见样本的日期分布" in rendered
        assert "总发布数量" not in rendered


def test_non_exhaustive_index_skips_cadence_based_scheduling_advice():
    analysis = _sample_analysis()
    analysis["meta"] = {
        "collection_source": "douyin_jingxuan",
        "evidence_is_exhaustive": False,
    }
    analysis["publish_cadence"]["cadence_inference_allowed"] = False
    analysis["sample_boundary"] = {"valid": 20}

    md, html = render_report.build_strategy(analysis, {})

    assert md == render_report.EMPTY_MD
    assert html == render_report.EMPTY_HTML
    assert "优先排播" not in md
    assert "稳定更新锚点" not in md


def test_non_exhaustive_bilibili_sample_is_not_mislabeled_as_index_evidence():
    analysis = _sample_analysis()
    analysis["meta"] = {
        "platform": "bilibili",
        "collection_source": None,
        "evidence_is_exhaustive": False,
    }

    md, html = render_report.build_publish_cadence(analysis)

    for rendered in (md, html):
        assert "索引证据" not in rendered
        assert "样本窗口折算周均" in rendered
        assert "不用于推断账号整体发布频率" in rendered
        assert "5.00" in rendered


def test_latest_n_cadence_uses_sample_labels_and_skips_scheduling_advice():
    analysis = _sample_analysis()
    analysis["meta"] = {
        "platform": "douyin",
        "evidence_is_exhaustive": False,
    }
    analysis["publish_cadence"].update({
        "scope": "latest_n_sample",
        "cadence_inference_allowed": False,
        "scope_note": (
            "当前为明确条数限制的最新作品样本；仅描述样本窗口，"
            "不用于推断账号整体发布频率或排播规律。"
        ),
    })
    analysis["sample_boundary"] = {"valid": 5}

    cadence_md, cadence_html = render_report.build_publish_cadence(analysis)
    strategy_md, strategy_html = render_report.build_strategy(analysis, {})

    for rendered in (cadence_md, cadence_html):
        assert "样本窗口折算周均" in rendered
        assert "样本发布间隔中位数" in rendered
        assert "不用于推断账号整体发布频率" in rendered
    for rendered in (strategy_md, strategy_html):
        assert "优先排播" not in rendered
        assert "稳定更新锚点" not in rendered


def test_render_rejects_conflicting_root_and_meta_classification_lifecycle():
    analysis = _sample_analysis()
    analysis.update(
        {
            "classification_status": "pending-model",
            "classification_version": None,
            "classification_coverage": {
                "total_count": 0,
                "classified_count": 0,
                "pending_count": 0,
                "rate": None,
            },
            "meta": {
                "classification_status": "completed",
                "classification_version": "llm-1",
                "classification_coverage": {
                    "total_count": 1,
                    "classified_count": 1,
                    "pending_count": 0,
                    "rate": 1.0,
                },
            },
        }
    )
    template = "<!doctype html><html><body>" + "".join(
        "{{" + name + "}}" for name in render_report.PLACEHOLDERS
    ) + "</body></html>"

    with pytest.raises(render_report.RenderError, match="lifecycle"):
        render_report.render_in_memory(
            profile={
                "platform": "bilibili",
                "account_name": "冲突账号",
            },
            posts_csv=[],
            analysis=analysis,
            template=template,
        )


@pytest.mark.parametrize(
    ("profile", "expected", "unexpected"),
    [
        (
            {
                "platform": "bilibili",
                "account_id": "42",
                "account_name": "B 站账号",
                "verified": False,
                "level": 6,
                "platform_metrics": {},
            },
            ("认证信息", "否", "账号等级", "6"),
            (),
        ),
        (
            {
                "platform": "douyin",
                "account_id": "sec-id",
                "account_name": "抖音账号",
                "verified": True,
                "platform_metrics": {
                    "douyin_id": "public-douyin-id",
                    "unique_id": "legacy-id",
                    "total_likes": 12345,
                },
            },
            ("认证信息", "是", "抖音号", "public-douyin-id", "获赞总量", "12,345"),
            ("legacy-id",),
        ),
        (
            {
                "platform": "weibo",
                "account_id": "wb-1",
                "account_name": "微博账号",
                "verified": None,
                "platform_metrics": {"following": 88},
            },
            ("认证信息", "—", "关注数", "88"),
            (),
        ),
    ],
)
def test_account_card_renders_platform_fields_and_tri_state_verified(
    profile, expected, unexpected
):
    md, html = render_report.build_account_card(profile)

    for rendered in (md, html):
        for value in expected:
            assert value in rendered
        for value in unexpected:
            assert value not in rendered
