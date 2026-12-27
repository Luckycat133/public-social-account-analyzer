"""Sliced tests from tests/test_douyin.py (part 11/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_ssr_builder_absent_hashtag_evidence_survives_normalization_for_enrichment():
    import collect
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector()
    post = collector._normalized_posts_from_items(
        ACCOUNT_URL,
        [{
            "aweme_id": "7001",
            "desc": "没有话题字段的 SSR 文案",
            "create_time": 1700000000,
            "video": {"duration": 9000},
            "_collection_source": "list",
        }],
        "list",
    )[0]
    collector.collect_post_detail = lambda _post_url: {
        "post_id": "7001",
        "hashtags": ["详情话题"],
    }

    unavailable = collect._enrich_douyin_details(
        collector, [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert unavailable == 0
    assert post["hashtags"] == ["详情话题"]
    assert post["platform_metrics"]["detail_status"] == "SUCCESS"

@pytest.mark.parametrize(
    "invalid_text_extra",
    [[None], ["not-a-structure"], [{}], [{"hashtag_name": ""}]],
)
def test_malformed_text_extra_does_not_prove_an_observed_empty_hashtag_list(
    invalid_text_extra,
):
    from collectors.douyin import DouyinCollector

    aweme = dict(
        AWEME,
        desc="没有话题的公开文案",
        text_extra=invalid_text_extra,
        _collection_source="network",
    )

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, aweme, source="network")
    )

    assert post["hashtags"] == []
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["missing_detail_fields"] == ["hashtags"]

@pytest.mark.parametrize("nonfinite", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_post_metrics_become_unknown_without_losing_explicit_zero(nonfinite):
    from collectors.douyin import DouyinCollector

    aweme = dict(
        AWEME,
        text_extra=[],
        statistics={
            "play_count": 0,
            "digg_count": nonfinite,
            "comment_count": nonfinite,
            "collect_count": nonfinite,
            "share_count": nonfinite,
        },
        _collection_source="network",
    )

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, aweme, source="network")
    )

    assert post["views"] == 0
    assert post["likes"] is None
    assert post["comments"] is None
    assert post["favorites"] is None
    assert post["shares"] is None
