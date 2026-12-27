"""Sliced tests from tests/test_analysis_pipeline.py (part 5/5)."""
from __future__ import annotations

from _analysis_pipeline_helpers import *  # noqa: F401,F403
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

def test_pipeline_keeps_invalid_video_duration_out_of_normalized_evidence(tmp_path):
    import csv

    durations = {
        "negative-fraction": -0.25,
        "negative-int": -5,
        "overflow": 10**310,
        "boolean": True,
        "string": "30",
        "missing": None,
        "zero": 0,
        "valid": 29.75,
    }
    posts = [
        {**_sample_post(post_id), "duration_seconds": duration,
         "field_visibility": {"duration_seconds": "visible"}}
        for post_id, duration in durations.items()
    ]
    collection, _ = _collection(tmp_path, posts=posts)
    output = tmp_path / "analysis"
    _run_sealed_cadence_cli(collection, output)
    with (output / "normalized-posts.csv").open(encoding="utf-8", newline="") as handle:
        rows = {row["post_id"]: row for row in csv.DictReader(handle)}

    assert {post_id: row["duration_seconds"] for post_id, row in rows.items()} == {
        "negative-fraction": "", "negative-int": "", "boolean": "", "string": "",
        "overflow": "", "missing": "", "zero": "0", "valid": "30",
    }
    for post_id in ("negative-fraction", "negative-int", "overflow", "boolean", "string"):
        assert json.loads(rows[post_id]["field_visibility"])["duration_seconds"] == "partial"
    for post_id in ("zero", "valid"):
        assert json.loads(rows[post_id]["field_visibility"])["duration_seconds"] == "visible"

def test_pipeline_timestamp_types_do_not_create_false_epoch_posts(tmp_path):
    import csv

    timestamps = {"true": True, "false": False, "epoch": 0, "fraction": 0.75}
    posts = [
        {
            **_sample_post(post_id),
            "published_at": timestamp,
            "collected_at": timestamp,
            "platform_metrics": {"published_at_precision": "datetime"},
        }
        for post_id, timestamp in timestamps.items()
    ]
    collection, _ = _collection(tmp_path, posts=posts)
    output = tmp_path / "analysis"
    cadence = _run_sealed_cadence_cli(collection, output)
    with (output / "normalized-posts.csv").open(encoding="utf-8", newline="") as handle:
        rows = {row["post_id"]: row for row in csv.DictReader(handle)}
    for post_id in ("true", "false"):
        assert rows[post_id]["published_at"] == rows[post_id]["collected_at"] == ""
        assert rows[post_id]["published_at_precision"] == "unknown"
    assert rows["epoch"]["published_at"] == rows["epoch"]["collected_at"] == (
        "1970-01-01T08:00:00+08:00"
    )
    assert rows["fraction"]["published_at"] == rows["fraction"]["collected_at"] == (
        "1970-01-01T08:00:00.750000+08:00"
    )
    assert sum(cadence["hour_distribution"].values()) == 2
    coverage = json.loads((output / "normalized-coverage.json").read_text(encoding="utf-8"))
    assert sum(error["field"] == "published_at" for error in coverage["errors"]) == 2
    assert sum(error["field"] == "collected_at" for error in coverage["errors"]) == 2
