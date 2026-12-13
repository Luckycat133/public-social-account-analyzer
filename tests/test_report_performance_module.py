"""Exact regression for the extracted dual-format performance rendering."""

from copy import deepcopy
from hashlib import sha256

import pytest

from analysis import _report_performance, _report_sections, render_report


@pytest.fixture
def performance_analysis():
    items = [
        {
            "post_id": f"item-{i}",
            "title": f"样本 {i}",
            "rank": i + 1,
            "published_at": "2026-10-01",
            "collected_at": "2026-10-02",
            "value": 32 - i,
            "main_metric": "likes",
            "metrics": {"likes": 32 - i, "views": 100 - i * 5, "comments": i},
            "relative_performance": {"likes": (32 - i) / 25},
        }
        for i in range(12)
    ]
    return {
        "meta": {
            "main_sort_metric": "likes",
            "collection_source": "douyin_search_index",
        },
        "performance_meta": {"metric_note": "样本口径"},
        "high_performance": items,
        "low_performance": items,
        "performance_axes": {
            "reach": {"status": "completed", "measured_count": 12},
            "engagement_efficiency": {
                "status": "completed",
                "denominator_floor": 10,
                "excluded_small_denominator_count": 1,
            },
        },
    }


@pytest.mark.parametrize(
    ("builder", "expected"),
    [
        (
            "build_high_performance",
            (
                "a17029cafa0795644532d16ff828cfc4a0a830223784f2b8c856f0d4c0e56add",
                "bbc21dd7ed2f0b20d8a80135b9f267e3c879ee6875479769fde7d67eaa2fa4dc",
            ),
        ),
        (
            "build_low_performance",
            (
                "93183639c5fd1e6f907947bdef5c4aa0005bb22b30d546a476544fbcd7588ba4",
                "22fdee116a1d2e61c65f36b5f1acaa2125d321752724747c181f71ec919b25f4",
            ),
        ),
    ],
)
def test_performance_preserves_exact_report_bytes_and_legacy_aliases(
    performance_analysis, builder, expected
):
    # Digests recorded on original merged d123e67 before extraction.
    original = deepcopy(performance_analysis)
    function = getattr(_report_performance, builder)
    assert getattr(_report_sections, builder) is function
    assert getattr(render_report, builder) is function
    rendered = function(performance_analysis)
    assert tuple(sha256(s.encode("utf-8")).hexdigest() for s in rendered) == expected
    assert performance_analysis == original


def test_performance_without_valid_rows_matches_original_report():
    original = {"high_performance": [None, "bad"], "low_performance": []}
    rendered = _report_performance.build_high_performance(original)
    assert tuple(sha256(s.encode("utf-8")).hexdigest() for s in rendered) == (
        "32c6f1f39d274b63e71d0d69d2e386e9438a861ab3b1dde5a0e1503d1c161ad6",
        "fbd4a7f8ec450aed24963fe0caf47b787c0fb876b298bb0a8036464e7fd0b091",
    )
