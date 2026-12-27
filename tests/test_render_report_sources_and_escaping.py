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







def test_human_report_sources_list_only_cited_posts_and_point_to_audit_files():
    items = _auditable_performance_items(12)
    analysis = {
        "meta": {
            "platform": "douyin",
            "account_name": "可读报告测试",
            "main_sort_metric": "likes",
        },
        "posts": items,
        "high_performance": items[:1],
        "low_performance": [],
        "core_insights": [],
    }
    profile = {
        "platform": "douyin",
        "account_name": "可读报告测试",
        "profile_url": "https://www.douyin.com/user/example",
    }

    result = render_report.render_in_memory(
        profile=profile,
        posts_csv=items,
        analysis=analysis,
        template=_template_with_existing_placeholders(),
    )
    sources = result.markdown.split("## 12. 来源链接", 1)[1]

    assert "https://www.douyin.com/video/1000" in sources
    assert "https://www.douyin.com/video/1001" not in sources
    assert "normalized-posts.csv" in sources
    assert "analysis.json" in sources


def test_pending_semantic_analysis_is_labeled_as_data_overview():
    analysis = {
        "classification_status": "pending-model",
        "meta": {
            "platform": "douyin",
            "account_name": "待分析账号",
            "classification_status": "pending-model",
        },
        "posts": [],
        "high_performance": [],
        "low_performance": [],
    }

    result = render_report.render_in_memory(
        profile={"platform": "douyin", "account_name": "待分析账号"},
        posts_csv=[],
        analysis=analysis,
        template=_template_with_existing_placeholders(),
    )

    assert result.markdown.startswith("# 公开账号数据概览：待分析账号")
    assert "语义分类尚未完成" in result.markdown
    assert "不能作为深度内容策略报告" in result.markdown


def test_performance_rows_render_complete_audit_contract_in_both_formats():
    analysis = {
        "meta": {"main_sort_metric": "likes"},
        "high_performance": [_auditable_performance_item()],
        "low_performance": [],
    }

    md, html = render_report.build_high_performance(analysis)

    expected = (
        "1001",
        "审计样本",
        "item（作品链接）",
        "2026-07-01T12:30:00+08:00",
        "likes",
        "点赞: 42",
        "1.2500",
        "views=1,000",
        "likes=42",
        "comments=3",
        "favorites=4",
        "shares=5",
        "coins=—",
        "danmaku=—",
        "2026-07-02T09:00:00+08:00",
    )
    for rendered in (md, html):
        for value in expected:
            assert value in rendered
    assert "[作品链接](https://www.douyin.com/video/1001)" in md
    assert 'href="https://www.douyin.com/video/1001"' in html


def test_profile_index_evidence_is_never_rendered_as_an_item_link():
    profile_anchor = "https://www.douyin.com/user/profile-owner"
    item = _auditable_performance_item(
        post_id="idx-1",
        title="索引样本",
        post_url=None,
        evidence_url=profile_anchor,
        item_url_known=False,
        url_kind="profile_index",
    )
    analysis = {
        "meta": {"main_sort_metric": "likes"},
        "high_performance": [item],
        "low_performance": [],
    }

    md, html = render_report.build_high_performance(analysis)

    for rendered in (md, html):
        assert "profile_index" in rendered
        assert "主页证据锚点" in rendered
        assert "不是作品链接" in rendered
    assert f"[索引样本]({profile_anchor})" not in md
    assert f'<a href="{profile_anchor}">索引样本</a>' not in html
    assert "item（作品链接）" not in md
    assert "item（作品链接）" not in html


@pytest.mark.parametrize(
    "candidate",
    [
        "https://outside.example/video/1001",
        "https://www.douyin.com/user/1001",
        "https://www.douyin.com/video/9999",
    ],
)
def test_safe_https_without_platform_path_and_parent_binding_is_not_an_item_link(
    candidate
):
    item = _auditable_performance_item(
        post_url=candidate,
        evidence_url=candidate,
    )
    analysis = {
        "meta": {"platform": "douyin", "main_sort_metric": "likes"},
        "high_performance": [item],
        "low_performance": [],
        "posts": [],
    }
    template = "<html><body>" + "".join(
        f"{{{{{name}}}}}" for name in render_report.PLACEHOLDERS
    ) + "</body></html>"

    result = render_report.render_in_memory(
        profile={"platform": "douyin"},
        posts_csv=[],
        analysis=analysis,
        template=template,
    )

    assert "item（无安全作品链接）" in result.markdown
    assert "item（无安全作品链接）" in result.html
    assert f"]({candidate})" not in result.markdown
    assert f'href="{candidate}"' not in result.html


@pytest.mark.parametrize(
    "candidate",
    [
        "https://outside.example/user/profile-owner",
        "https://www.douyin.com/video/1001",
    ],
)
def test_profile_index_anchor_requires_a_canonical_douyin_profile(candidate):
    item = _auditable_performance_item(
        post_id="idx-1",
        post_url=None,
        evidence_url=candidate,
        item_url_known=False,
        url_kind="profile_index",
    )
    analysis = {
        "meta": {"platform": "douyin", "main_sort_metric": "likes"},
        "high_performance": [item],
        "low_performance": [],
    }

    md, html = render_report.build_high_performance(analysis)

    assert "profile_index（主页证据锚点，不是作品链接）" in md
    assert "profile_index（主页证据锚点，不是作品链接）" in html
    assert f"]({candidate})" not in md
    assert f'href="{candidate}"' not in html


def test_core_insights_remain_in_audit_payload_instead_of_repeating_in_report():
    item = _auditable_performance_item()
    analysis = {
        "meta": {"platform": "douyin", "main_sort_metric": "likes"},
        "high_performance": [item],
        "low_performance": [],
        "core_insights": [
            {
                "id": "performance-high",
                "kind": "high_performance",
                "statement": "高表现组按 likes 确定性排名。",
                "main_metric": "likes",
                "evidence": [
                    {
                        "post_id": "1002",
                        "url": "https://www.douyin.com/video/1002",
                        "url_kind": "item",
                        "collected_at": "2026-07-03T10:00:00+08:00",
                        "metrics": item["metrics"],
                        "rank": 2,
                        "value": 41,
                    }
                ],
            }
        ],
    }

    md, html = render_report.build_high_performance(analysis)

    for rendered in (md, html):
        assert "完整证据保存在 analysis.json" in rendered
        assert "performance-high" not in rendered
        assert "高表现组按 likes 确定性排名。" not in rendered
        assert "1002" not in rendered
    evidence = analysis["core_insights"][0]["evidence"]
    assert evidence[0]["post_id"] == "1002"
    assert evidence[0]["rank"] == 2
    assert evidence[0]["value"] == 41


def test_business_evidence_deduplicates_exact_records_in_first_seen_order():
    first = {
        "post_id": "1001",
        "source_field": "title",
        "excerpt": "证据甲",
        "url": "https://www.douyin.com/video/1001",
        "url_kind": "item",
        "item_url_known": True,
        "collected_at": "2026-07-03T10:00:00+08:00",
    }
    second = {
        "post_id": "1001",
        "source_field": "text",
        "excerpt": "证据乙",
        "url": "https://www.douyin.com/video/1001",
        "url_kind": "item",
        "item_url_known": True,
        "collected_at": "2026-07-03T10:00:00+08:00",
    }
    analysis = {
        "meta": {"platform": "douyin"},
        "business_insights": {
            "status": "completed",
            "topic_ideas": [
                {
                    "id": "topic-01",
                    "title": "可核验选题",
                    "rationale": "依据公开样本。",
                    "evidence": [first, second, dict(first)],
                }
            ],
            "experiments": [],
            "limitations": [],
        },
    }

    markdown, html = render_report.build_strategy(analysis, {})

    assert markdown.count("| 1001 | title | 证据甲 |") == 1
    assert html.count("<td>title</td><td>证据甲</td>") == 1
    assert markdown.count("| 1001 | text | 证据乙 |") == 1
    assert html.count("<td>text</td><td>证据乙</td>") == 1
    assert markdown.index("证据甲") < markdown.index("证据乙")
    assert html.index("证据甲") < html.index("证据乙")


def test_human_business_claim_caps_inline_evidence_and_points_to_audit_source():
    evidence = [
        {
            "post_id": str(2000 + index),
            "source_field": "title",
            "excerpt": f"证据 {index}",
            "url": f"https://www.douyin.com/video/{2000 + index}",
            "url_kind": "item",
            "item_url_known": True,
            "collected_at": "2026-07-03T10:00:00+08:00",
        }
        for index in range(6)
    ]
    analysis = {
        "meta": {"platform": "douyin"},
        "business_insights": {
            "status": "completed",
            "topic_ideas": [{
                "id": "topic-01",
                "title": "有判断的选题",
                "rationale": "这是面向人的解释，而不是证据清单。",
                "evidence": evidence,
            }],
            "experiments": [],
            "limitations": [],
        },
    }

    markdown, html = render_report.build_strategy(analysis, {})

    for rendered in (markdown, html):
        assert "证据 0" in rendered
        assert "证据 2" in rendered
        assert "证据 3" not in rendered
        assert "正文仅展示 3 条代表证据" in rendered
        assert "source/business-insight-results.json" in rendered
    assert len(analysis["business_insights"]["topic_ideas"][0]["evidence"]) == 6


def test_performance_and_insight_fields_escape_markup_and_reject_unsafe_urls():
    malicious_url = "javascript:alert(1)"
    item = _auditable_performance_item(
        title="<script>alert('title')</script>|[x](javascript:y)",
        post_url=malicious_url,
        evidence_url=malicious_url,
        metrics={
            "views": "<img src=x onerror=alert(1)>",
            "likes": 42,
            "comments": 3,
            "favorites": 4,
            "shares": 5,
            "coins": None,
            "danmaku": None,
        },
    )
    analysis = {
        "meta": {"main_sort_metric": "likes"},
        "high_performance": [item],
        "low_performance": [],
        "core_insights": [
            {
                "id": "performance-high",
                "kind": "high_performance",
                "statement": "<svg onload=alert('statement')>",
                "main_metric": "likes",
                "evidence": [
                    {
                        "post_id": "1001",
                        "url": malicious_url,
                        "url_kind": "item",
                        "collected_at": item["collected_at"],
                        "metrics": item["metrics"],
                        "rank": 1,
                        "value": 42,
                    }
                ],
            }
        ],
    }

    md, html = render_report.build_high_performance(analysis)

    assert "<script>" not in md
    assert "<img" not in md
    assert "<svg" not in md
    assert "](javascript:alert" not in md
    assert "javascript:alert%281%29" not in md
    assert "<script>" not in html
    assert "<img" not in html
    assert "<svg" not in html
    assert 'href="javascript:' not in html
    assert "&lt;script&gt;" in md
    assert "&lt;script&gt;" in html


def _template_with_existing_placeholders():
    return "<html><body>" + "".join(
        f"{{{{{name}}}}}" for name in render_report.PLACEHOLDERS
    ) + "</body></html>"


@pytest.mark.parametrize(
    "candidate",
    [
        "https://outside.example/video/1001",
        "https://www.douyin.com/video/9999",
        "https://www.douyin.com/user/1001",
    ],
)
def test_sources_do_not_link_or_reference_unbound_https_item_candidates(candidate):
    analysis = {
        "meta": {"platform": "douyin"},
        "posts": [
            {
                "platform": "douyin",
                "post_id": "1001",
                "post_url": candidate,
                "item_url_known": True,
                "url_kind": "item",
            }
        ],
        "high_performance": [],
        "low_performance": [],
    }

    result = render_report.render_in_memory(
        profile={"platform": "douyin"},
        posts_csv=[],
        analysis=analysis,
        template=_template_with_existing_placeholders(),
    )

    assert f"]({candidate})" not in result.markdown
    assert f'href="{candidate}"' not in result.html


def test_sources_keep_canonical_jingxuan_item_link_bound_to_parent_id():
    post_id = "7646342441319408036"
    url = f"https://jingxuan.douyin.com/m/video/{post_id}"
    analysis = {
        "meta": {
            "platform": "douyin",
            "collection_source": "douyin_jingxuan",
        },
        "posts": [
            {
                "platform": "douyin",
                "post_id": post_id,
                "post_url": url,
                "item_url_known": True,
                "url_kind": "item",
                "collection_source": "douyin_jingxuan",
            }
        ],
            "high_performance": [{
                "platform": "douyin",
                "post_id": post_id,
                "title": "精选作品",
                "post_url": url,
                "evidence_url": url,
                "item_url_known": True,
                "url_kind": "item",
                "collection_source": "douyin_jingxuan",
                "main_metric": "likes",
                "value": 1,
                "rank": 1,
                "metrics": {"likes": 1},
                "collected_at": "2026-07-30T10:00:00+08:00",
            }],
        "low_performance": [],
    }

    result = render_report.render_in_memory(
        profile={"platform": "douyin"},
        posts_csv=[{"post_url": url}],
        analysis=analysis,
        template=_template_with_existing_placeholders(),
    )

    assert f"[{post_id}]({url})" in result.markdown
    assert f'href="{url}"' in result.html


def test_sources_keep_profile_index_homepage_only_as_account_source():
    profile_url = "https://www.douyin.com/user/profile-owner"
    analysis = {
        "meta": {
            "platform": "douyin",
            "collection_source": "douyin_search_index",
        },
        "posts": [
            {
                "platform": "douyin",
                "post_id": "idx-1",
                "post_url": None,
                "evidence_url": profile_url,
                "item_url_known": False,
                "url_kind": "profile_index",
                "collection_source": "douyin_search_index",
            }
        ],
        "high_performance": [],
        "low_performance": [],
    }

    result = render_report.render_in_memory(
        profile={"platform": "douyin", "profile_url": profile_url},
        posts_csv=[],
        analysis=analysis,
        template=_template_with_existing_placeholders(),
    )
    sources_md, sources_html = render_report.build_sources(
        analysis, {"profile_url": profile_url}
    )

    assert result.diagnostics == ()
    assert sources_md.count(f"]({profile_url})") == 1
    assert sources_html.count(f'href="{profile_url}"') == 1
    assert "idx-1" not in sources_md
