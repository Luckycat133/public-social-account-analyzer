"""Report advice must not pick a winner when the evidence is tied."""

from analysis.render_report import build_strategy


def _cadence(wd, weekday, weekend):
    total = weekday + weekend
    return {
        "weekday_distribution": {str(i): n for i, n in enumerate(wd)},
        "weekday_weekend": {
            "weekday_count": weekday, "weekend_count": weekend,
            "weekday_pct": weekday / total if total else None,
            "weekend_pct": weekend / total if total else None,
        },
    }


def test_balanced_schedule_does_not_recommend_an_arbitrary_day():
    cadence = _cadence([3, 0, 0, 0, 0, 0, 3], 3, 3)
    analysis = {"publish_cadence": cadence, "sample_boundary": {"valid": 6}}
    for report in build_strategy(analysis, {}):
        assert "工作日和周末发布数量相同" in report
        assert "当前有效样本仅 6 条" in report
        assert "周一、周日并列最多" in report
        assert "周末发布占比更高" not in report
        assert "工作日发布占比更高" not in report
        assert "稳定更新锚点" not in report


def test_tied_formats_do_not_depend_on_post_order():
    posts = [{"format": f} for f in ("文字", "图片", "unknown", "文字", "图片", "短片")]
    result = build_strategy({"posts": posts}, {})
    assert result == build_strategy({"posts": list(reversed(posts))}, {})
    for report in result:
        assert "「图片」、「文字」并列最多" in report
        assert "各 2 条" in report
        assert "分类状态可能为 pending-model" in report
        assert "「短片」" not in report


def test_unique_modes_keep_existing_recommendations():
    analysis = {
        "publish_cadence": _cadence([4, 2, 0, 0, 0, 0, 1], 6, 1),
        "posts": [{"format": f} for f in ("unknown", "文字", "文字", "图片")],
    }
    for report in build_strategy(analysis, {}):
        assert "工作日发布占比更高" in report
        assert "发布最密集的星期为 周一（4 条）" in report
        assert "最常见的内容形式为「文字」" in report


def test_empty_or_nonexhaustive_schedule_does_not_report_a_tie():
    for cadence, meta in (
        (_cadence([0] * 7, 0, 0), {}),
        (_cadence([3, 0, 0, 0, 0, 0, 3], 3, 3), {"evidence_is_exhaustive": False}),
    ):
        for report in build_strategy({"publish_cadence": cadence, "meta": meta}, {}):
            assert "并列" not in report
            assert "发布数量相同" not in report
