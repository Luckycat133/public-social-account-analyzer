"""Sliced tests from tests/test_douyin.py (part 10/11)."""
from __future__ import annotations
import pytest

from _douyin_test_helpers import *  # noqa: F401,F403
import json
import pytest
from collectors._constants import STOP_LOGIN, STOP_PARSER_FAILED, STOP_RATE_LIMITED, STOP_VERIFICATION
from collectors.base import BaseCollector

def test_visible_browser_snapshot_can_supply_account_bound_profile():
    from collectors._douyin_browser_transport import collect_account_page

    class SnapshotBrowser(FakeBrowser):
        def evaluate(self, _expression):
            return {
                "cards": [{
                    "href": "https://www.douyin.com/video/7001",
                    "text": "公开作品",
                }],
                "profile": {
                    "profile_url": ACCOUNT_URL + "?signed=SECRET",
                    "sec_uid": "example",
                    "nickname": "可见昵称",
                    "follower_count": "0",
                    "verified": False,
                    "cookie": "COOKIE_SECRET",
                },
            }

    result = collect_account_page(
        ACCOUNT_URL,
        limit=1,
        session_factory=lambda: SnapshotBrowser(),
        sleep=lambda _seconds: None,
    )

    assert result.profile_raw["account_name"] == "可见昵称"
    assert result.profile_raw["followers"] == 0
    assert result.profile_raw["verified"] is False
    assert "SECRET" not in json.dumps(result.profile_raw, ensure_ascii=False)

def test_minimal_browser_rows_are_partial_but_complete_rows_are_success():
    from collectors.douyin import DouyinCollector

    minimal = {
        "aweme_id": "7001",
        "desc": "仅有卡片文案",
        "share_url": "https://www.douyin.com/video/7001",
        "statistics": {"digg_count": 0},
        "_collection_source": "dom",
    }
    complete = dict(AWEME, _collection_source="network")

    minimal_post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, minimal, source="dom")
    )
    complete_post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, complete, source="network")
    )

    assert minimal_post["collection_status"] == "PARTIAL"
    assert complete_post["collection_status"] == "SUCCESS"

@pytest.mark.parametrize("duration", ["not-a-duration", -1])
def test_malformed_browser_detail_fields_remain_partial_without_crashing(duration):
    from collectors.douyin import DouyinCollector

    malformed = {
        "aweme_id": "7001",
        "desc": "公开文案",
        "create_time": True,
        "statistics": ["must-not-persist"],
        "video": {"duration": duration},
        "_collection_source": "network",
    }

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(ACCOUNT_URL, malformed, source="network")
    )

    assert post["published_at"] is None
    assert post["duration_seconds"] is None
    assert post["likes"] is None
    assert post["collection_status"] == "PARTIAL"
    assert "must-not-persist" not in json.dumps(post, ensure_ascii=False)

def test_successful_detail_enrichment_upgrades_browser_partial_only_when_complete():
    import collect
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector()
    post = collector._normalized_posts_from_items(
        ACCOUNT_URL,
        [{
            "aweme_id": "7001",
            "desc": "",
            "create_time": None,
            "video": {},
            "text_extra": [],
            "_collection_source": "dom",
        }],
        "dom",
    )[0]
    collector.collect_post_detail = lambda _post_url: {
        "post_id": "7001",
        "title": "完整标题",
        "published_at": "2026-07-20T10:00:00+08:00",
        "duration_seconds": 9,
        "hashtags": [],
    }

    unavailable = collect._enrich_douyin_details(
        collector,
        [post],
        [],
        "2026-07-25T10:00:00+08:00",
    )

    assert unavailable == 0
    assert post["collection_status"] == "SUCCESS"
    assert post["platform_metrics"]["detail_status"] == "SUCCESS"

def test_transient_detail_provenance_never_reaches_jsonl_or_csv(
    monkeypatch, tmp_path
):
    import collect
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector()
    collector.check_access = lambda _url: {"accessible": True}
    collector.collect_profile = lambda _url: {
        "platform": "douyin",
        "field_visibility": {},
    }
    collector.collect_post_list = lambda url, limit=30, date_range=None: (
        collector._normalized_posts_from_items(
            url,
            [{
                "aweme_id": "7001",
                "desc": "仅有浏览器卡片",
                "_collection_source": "dom",
            }],
            "dom",
        )[:limit]
    )
    monkeypatch.setattr(collect, "_load_adapters", lambda: [collector])
    out = tmp_path / "task"

    assert collect.run(ACCOUNT_URL, out_dir=str(out), limit=1) == 0

    persisted = (
        (out / "source" / "posts.jsonl").read_text(encoding="utf-8")
        + (out / "normalized-posts.csv").read_text(encoding="utf-8")
    )
    assert "provenance" not in persisted.lower()
    assert "trusted_detail" not in persisted.lower()
    assert collector._detail_provenance == {}

def test_reused_collector_resets_detail_provenance_for_each_top_level_list_call():
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector(browser_fallback=False)
    call_count = 0

    def fetch(_url):
        nonlocal call_count
        call_count += 1
        return _ssr_html({
            "user": {
                "post": {
                    "data": [{
                        "aweme_id": str(7000 + call_count),
                        "author": {"sec_uid": "example"},
                        "desc": "无话题字段的 SSR 作品",
                        "create_time": 1700000000 + call_count,
                        "video": {"duration": 9000},
                    }]
                }
            }
        })

    collector._fetch = fetch
    previous_post = None
    for _ in range(25):
        posts = collector.collect_post_list(ACCOUNT_URL, limit=1)
        assert len(posts) == 1
        assert len(collector._detail_provenance) == 1
        if previous_post is not None:
            assert id(previous_post) not in collector._detail_provenance
        previous_post = posts[0]

def test_failed_top_level_list_call_discards_previous_batch_provenance():
    from collectors.douyin import DouyinCollector, DouyinError

    collector = DouyinCollector(browser_fallback=False)
    collector._fetch = lambda _url: _ssr_html({
        "user": {
            "post": {
                "data": [{
                    "aweme_id": "7001",
                    "author": {"sec_uid": "example"},
                    "desc": "无话题字段的 SSR 作品",
                    "create_time": 1700000000,
                    "video": {"duration": 9000},
                }]
            }
        }
    })
    collector.collect_post_list(ACCOUNT_URL, limit=1)
    assert len(collector._detail_provenance) == 1

    collector._fetch = lambda _url: (_ for _ in ()).throw(
        DouyinError("ACCESS_RESTRICTED", "blocked")
    )
    with pytest.raises(DouyinError):
        collector.collect_post_list(ACCOUNT_URL, limit=1)

    assert collector._detail_provenance == {}

def test_incomplete_successful_detail_response_downgrades_row_with_defined_status():
    import collect

    class IncompleteDetailAdapter:
        def collect_post_detail(self, _post_url):
            return {
                "post_id": "7001",
                "title": "仅补标题",
                "published_at": None,
                "duration_seconds": None,
                "hashtags": None,
            }

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "title": None,
        "published_at": None,
        "duration_seconds": None,
        "hashtags": [],
        "collection_status": "SUCCESS",
        "platform_metrics": {"collection_source": "list"},
    }
    errors = []

    unavailable = collect._enrich_douyin_details(
        IncompleteDetailAdapter(),
        [post],
        errors,
        "2026-07-25T10:00:00+08:00",
    )

    assert unavailable == 1
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["detail_status"] == "UNAVAILABLE"
    assert post["platform_metrics"]["partial_reasons"] == ["missing_p0_detail"]
    assert post["platform_metrics"]["missing_detail_fields"] == [
        "published_at",
        "duration_seconds",
    ]
    assert errors[-1]["message"] == "作品详情补充不完整"

def test_detail_enrichment_never_clears_an_independent_partial_reason():
    import collect

    class CompleteDetailAdapter:
        def collect_post_detail(self, _post_url):
            return {
                "post_id": "7001",
                "title": "完整标题",
                "published_at": "2026-07-20T10:00:00+08:00",
                "duration_seconds": 9,
                "hashtags": [],
            }

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "content_type": "video",
        "title": None,
        "published_at": None,
        "duration_seconds": None,
        "hashtags": [],
        "collection_status": "PARTIAL",
        "platform_metrics": {
            "collection_source": "network",
            "partial_reasons": ["missing_p0_detail", "restricted"],
            "missing_detail_fields": [
                "title",
                "published_at",
                "duration_seconds",
                "hashtags",
            ],
        },
    }

    unavailable = collect._enrich_douyin_details(
        CompleteDetailAdapter(),
        [post],
        [],
        "2026-07-25T10:00:00+08:00",
    )

    assert unavailable == 0
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["detail_status"] == "SUCCESS"
    assert post["platform_metrics"]["partial_reasons"] == [
        "restricted",
        "other_partial",
    ]
    assert post["platform_metrics"]["missing_detail_fields"] == []

def test_detail_enrichment_does_not_trust_stale_missing_metadata_over_list_values():
    import collect

    class MustNotRun:
        def collect_post_detail(self, _post_url):
            pytest.fail("complete list evidence must not be overwritten")

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "content_type": "video",
        "title": "列表可靠标题",
        "published_at": "2026-07-20T10:00:00+08:00",
        "duration_seconds": 9,
        "hashtags": ["列表话题"],
        "collection_status": "PARTIAL",
        "platform_metrics": {
            "collection_source": "network",
            "partial_reasons": ["missing_p0_detail"],
            "missing_detail_fields": ["title"],
        },
    }

    unavailable = collect._enrich_douyin_details(
        MustNotRun(),
        [post],
        [],
        "2026-07-25T10:00:00+08:00",
    )

    assert unavailable == 0
    assert post["title"] == "列表可靠标题"
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["detail_status"] == "NOT_NEEDED"
    assert post["platform_metrics"]["partial_reasons"] == ["other_partial"]
    assert post["platform_metrics"]["missing_detail_fields"] == []

def test_legacy_partial_without_transient_provenance_never_upgrades_after_detail():
    import collect

    class CompleteDetailAdapter:
        def collect_post_detail(self, _post_url):
            return {
                "post_id": "7001",
                "title": "补齐标题",
                "published_at": "2026-07-20T10:00:00+08:00",
                "duration_seconds": 0,
                "hashtags": [],
            }

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "content_type": "video",
        "title": None,
        "published_at": None,
        "duration_seconds": None,
        "hashtags": [],
        "collection_status": "PARTIAL",
        "platform_metrics": {"collection_source": "network"},
    }

    unavailable = collect._enrich_douyin_details(
        CompleteDetailAdapter(), [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert unavailable == 0
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["detail_status"] == "SUCCESS"
    assert post["platform_metrics"]["partial_reasons"] == ["other_partial"]

@pytest.mark.parametrize("reason_location", ["platform_metrics", "top_level"])
def test_legacy_singular_partial_reason_always_blocks_upgrade(reason_location):
    import collect

    class CompleteDetailAdapter:
        def collect_post_detail(self, _post_url):
            return {
                "post_id": "7001",
                "title": "补齐标题",
                "published_at": "2026-07-20T10:00:00+08:00",
                "duration_seconds": 1,
                "hashtags": [],
            }

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "content_type": "video",
        "title": None,
        "published_at": None,
        "duration_seconds": None,
        "hashtags": [],
        "collection_status": "PARTIAL",
        "platform_metrics": {"collection_source": "network"},
    }
    if reason_location == "platform_metrics":
        post["platform_metrics"]["partial_reason"] = "RESTRICTED"
    else:
        post["partial_reason"] = "RESTRICTED"

    collect._enrich_douyin_details(
        CompleteDetailAdapter(), [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["partial_reasons"] == ["other_partial"]
    assert "partial_reason" not in post
    assert "partial_reason" not in post["platform_metrics"]

def test_persisted_missing_hashtag_metadata_cannot_overwrite_observed_empty_list():
    import collect

    class MustNotRun:
        def collect_post_detail(self, _post_url):
            pytest.fail("persisted diagnostics cannot make observed [] missing")

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "content_type": "video",
        "title": "可靠标题",
        "published_at": "2026-07-20T10:00:00+08:00",
        "duration_seconds": 0,
        "hashtags": [],
        "collection_status": "PARTIAL",
        "platform_metrics": {
            "collection_source": "network",
            "partial_reasons": ["missing_p0_detail"],
            "missing_detail_fields": ["hashtags"],
        },
    }

    unavailable = collect._enrich_douyin_details(
        MustNotRun(), [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert unavailable == 0
    assert post["hashtags"] == []
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["partial_reasons"] == ["other_partial"]
    assert post["platform_metrics"]["missing_detail_fields"] == []

def test_detail_enrichment_does_not_reclassify_terminal_item_status():
    import collect

    class MustNotRun:
        def collect_post_detail(self, _post_url):
            pytest.fail("terminal rows are not eligible for enrichment")

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "title": None,
        "published_at": None,
        "duration_seconds": None,
        "hashtags": [],
        "collection_status": "RESTRICTED",
        "platform_metrics": {"collection_source": "network"},
    }

    assert collect._enrich_douyin_details(
        MustNotRun(), [post], [], "2026-07-25T10:00:00+08:00"
    ) == 0
    assert post["collection_status"] == "RESTRICTED"

def test_browser_p0_completeness_distinguishes_missing_from_known_empty_hashtags():
    from collectors.douyin import DouyinCollector

    empty_title = dict(AWEME, desc="", text_extra=[])
    known_no_hashtags = dict(AWEME, desc="无话题但完整", text_extra=[])
    unknown_hashtags = dict(AWEME, desc="无话题且标签字段缺失")

    empty_title_post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(
            ACCOUNT_URL,
            dict(empty_title, _collection_source="network"),
            source="network",
        )
    )
    known_empty_post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(
            ACCOUNT_URL,
            dict(known_no_hashtags, _collection_source="network"),
            source="network",
        )
    )
    unknown_hashtags_post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(
            ACCOUNT_URL,
            dict(unknown_hashtags, _collection_source="network"),
            source="network",
        )
    )

    assert empty_title_post["collection_status"] == "PARTIAL"
    assert empty_title_post["platform_metrics"]["missing_detail_fields"] == [
        "title"
    ]
    assert known_empty_post["collection_status"] == "SUCCESS"
    assert known_empty_post["hashtags"] == []
    assert known_empty_post["platform_metrics"]["missing_detail_fields"] == []
    assert unknown_hashtags_post["collection_status"] == "PARTIAL"
    assert unknown_hashtags_post["platform_metrics"]["missing_detail_fields"] == [
        "hashtags"
    ]

def test_trusted_raw_image_text_does_not_require_duration_or_detail_request():
    import collect
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector()
    post = collector._normalized_posts_from_items(
        ACCOUNT_URL,
        [{
            "aweme_id": "7001",
            "aweme_type": 68,
            "desc": "完整图文作品",
            "create_time": 1700000000,
            "images": [{"url_list": ["https://p.example/image.jpeg"]}],
            "text_extra": [],
            "_collection_source": "network",
        }],
        "network",
    )[0]
    collector.collect_post_detail = lambda _url: pytest.fail(
        "trusted image-text duration is not applicable"
    )

    unavailable = collect._enrich_douyin_details(
        collector, [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert unavailable == 0
    assert post["content_type"] == "image_text"
    assert post["duration_seconds"] is None
    assert post["collection_status"] == "SUCCESS"
    assert post["platform_metrics"]["detail_status"] == "NOT_NEEDED"
    assert "p.example" not in json.dumps(post, ensure_ascii=False)

@pytest.mark.parametrize(
    "invalid_images",
    [
        [{"junk": "x"}],
        [{"url_list": []}],
        [{"url_list": [""]}],
        [{"url_list": [123]}],
        [{"url_list": ["https://p.example/valid.jpeg", 123]}],
        [
            {"url_list": ["https://p.example/valid.jpeg"]},
            {"junk": "mixed-invalid-item"},
        ],
    ],
)
def test_malformed_image_evidence_cannot_grant_duration_not_applicable(
    invalid_images,
):
    from collectors.douyin import DouyinCollector

    post = DouyinCollector().normalize_post(
        DouyinCollector._build_post_raw(
            ACCOUNT_URL,
            {
                "aweme_id": "7001",
                "aweme_type": 68,
                "desc": "伪图文证据",
                "create_time": 1700000000,
                "images": invalid_images,
                "text_extra": [],
                "_collection_source": "network",
            },
            source="network",
        )
    )

    assert post["content_type"] == "video"
    assert post["duration_seconds"] is None
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["missing_detail_fields"] == [
        "duration_seconds"
    ]

def test_video_aweme_cannot_claim_image_text_from_images_or_external_content_type():
    import collect
    from collectors.douyin import DouyinCollector

    collector = DouyinCollector()
    post = collector._normalized_posts_from_items(
        ACCOUNT_URL,
        [{
            "aweme_id": "7001",
            "aweme_type": 0,
            "desc": "视频作品",
            "create_time": 1700000000,
            "images": [{"url_list": ["https://p.example/cover.jpeg"]}],
            "text_extra": [],
            "_collection_source": "network",
        }],
        "network",
    )[0]
    assert post["content_type"] == "video"
    post["content_type"] = "image_text"
    collector.collect_post_detail = lambda _url: {
        "post_id": "7001",
        "duration_seconds": 2,
    }

    unavailable = collect._enrich_douyin_details(
        collector, [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert unavailable == 0
    assert post["duration_seconds"] == 2
    assert post["collection_status"] == "SUCCESS"

def test_legacy_image_text_without_transient_evidence_never_upgrades():
    import collect

    class CompleteDetailAdapter:
        def collect_post_detail(self, _url):
            return {"post_id": "7001", "duration_seconds": 2}

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/note/7001",
        "content_type": "image_text",
        "title": "旧图文",
        "published_at": "2026-07-20T10:00:00+08:00",
        "duration_seconds": None,
        "hashtags": [],
        "collection_status": "PARTIAL",
        "platform_metrics": {"collection_source": "network"},
    }

    unavailable = collect._enrich_douyin_details(
        CompleteDetailAdapter(), [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert unavailable == 0
    assert post["duration_seconds"] == 2
    assert post["collection_status"] == "PARTIAL"
    assert post["platform_metrics"]["partial_reasons"] == ["other_partial"]

@pytest.mark.parametrize(
    ("field", "invalid_value", "replacement"),
    [
        ("published_at", "definitely-not-an-iso-date", "2026-07-20T10:00:00+08:00"),
        ("duration_seconds", 1.5, 1),
        ("hashtags", [""], ["有效话题"]),
    ],
)
def test_detail_enrichment_rejects_structurally_invalid_nonempty_p0_values(
    field, invalid_value, replacement
):
    import collect

    class StrictDetailAdapter:
        def collect_post_detail(self, _post_url):
            detail = {
                "post_id": "7001",
                "title": "可靠标题",
                "published_at": "2026-07-20T10:00:00+08:00",
                "duration_seconds": 1,
                "hashtags": ["有效话题"],
            }
            detail[field] = replacement
            return detail

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "content_type": "video",
        "title": "可靠标题",
        "published_at": "2026-07-20T10:00:00+08:00",
        "duration_seconds": 1,
        "hashtags": ["有效话题"],
        "collection_status": "SUCCESS",
        "platform_metrics": {"collection_source": "list"},
    }
    post[field] = invalid_value

    unavailable = collect._enrich_douyin_details(
        StrictDetailAdapter(), [post], [], "2026-07-25T10:00:00+08:00"
    )

    assert unavailable == 0
    assert post[field] == replacement
    assert post["collection_status"] == "SUCCESS"
    assert post["platform_metrics"]["detail_status"] == "SUCCESS"

def test_zero_duration_and_observed_empty_hashtags_are_complete_p0_values():
    import collect

    class MustNotRun:
        def collect_post_detail(self, _post_url):
            pytest.fail("zero duration and [] hashtags are complete evidence")

    post = {
        "platform": "douyin",
        "post_id": "7001",
        "post_url": "https://www.douyin.com/video/7001",
        "content_type": "video",
        "title": "可靠标题",
        "published_at": "2026-07-20T10:00:00+08:00",
        "duration_seconds": 0,
        "hashtags": [],
        "collection_status": "SUCCESS",
        "platform_metrics": {"collection_source": "list"},
    }

    assert collect._enrich_douyin_details(
        MustNotRun(), [post], [], "2026-07-25T10:00:00+08:00"
    ) == 0
    assert post["platform_metrics"]["detail_status"] == "NOT_NEEDED"
