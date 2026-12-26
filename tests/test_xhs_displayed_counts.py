"""Displayed thresholds are evidence of visibility, not observed exact counts."""
import json

import pytest

from analysis.normalize import normalize_in_memory
from collectors.xiaohongshu import XiaohongshuCollector


@pytest.mark.parametrize("bound", ["1万+", "1万＋", "≥10,000", "超过1万"])
def test_profile_and_note_bounds_stay_partial_through_normalization(bound, monkeypatch):
    profile_url = "https://www.xiaohongshu.com/user/profile/" + "a" * 24
    state = {
        "user": {"fans": bound, "follows": bound, "likesAndFavorites": bound},
        "notes": [{"noteId": "b" * 24, "likedCount": bound, "commentCount": "0",
                   "collectedCount": "1.2万", "shareCount": "1,234"}],
    }
    collector = XiaohongshuCollector()
    html = '<script id="__XHS_INITIAL_STATE__">' + json.dumps(state) + "</script>"
    monkeypatch.setattr("collectors.xiaohongshu._http_get_text", lambda _url: html)
    profile = collector.collect_profile(profile_url)
    post, = collector.collect_post_list(profile_url)

    assert (profile["followers"], profile["field_visibility"]["followers"]) == (None, "partial")
    assert (profile["post_count"], profile["field_visibility"]["post_count"]) == (None, "hidden")
    assert profile["platform_metrics"]["following"] is None
    assert profile["platform_metrics"]["likes_and_favorites"] is None
    assert (post["likes"], post["field_visibility"]["likes"]) == (None, "partial")
    row, = normalize_in_memory(profile, json.dumps(post) + "\n").rows
    assert row["likes"] is None and row["_visibility"]["likes"] == "partial"
    assert row["_visibility"]["views"] == "hidden"
    assert (row["comments"], row["favorites"], row["shares"]) == (0, 12000, 1234)


@pytest.mark.parametrize(("display", "expected"), [
    ("1.001万", (10010, "visible")), ("1，234", (1234, "visible")),
    ("1,23", (None, "partial")), ("12+3", (None, "partial")),
    ("", (None, "hidden")), (0, (0, "visible")),
])
def test_exact_count_grammar_in_note_detail(display, expected):
    from collectors.xiaohongshu import _raw_note
    row = _raw_note({"noteId": "c" * 24, "likedCount": display})
    assert (row["likes"], row["field_visibility"]["likes"]) == expected
