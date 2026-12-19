"""An observed event count must be integral after applying its display unit."""
import csv
import json
import subprocess
import sys
from pathlib import Path


def test_normalize_cli_keeps_fractional_events_partial_and_exact_digits_intact(tmp_path):
    data = [
        (0.5, None), ("0.5赞", None), ("1.00005万播放", None),
        ("1.00005000亿播放", 100005000), ("0.001万赞", 10), ("1.00000万", 10000),
        (3.0, 3), (0, 0), ("0.0000播放", 0), ("0.0001万赞", 1),
        ("9,007,199,254,740,993播放", 9007199254740993),
        ("9,007,199,254,740,993.0", 9007199254740993), ("9" * 310, None), (None, None),
    ]
    source = tmp_path / "source"
    source.mkdir()
    (source / "posts.jsonl").write_text("".join(
        json.dumps({"platform": "bilibili", "post_id": str(index), "views": raw,
                    "collection_status": "SUCCESS"}) + "\n"
        for index, (raw, _) in enumerate(data)), encoding="utf-8")
    scripts = Path(__file__).resolve().parents[1] / "skill" / "scripts"
    proc = subprocess.run([sys.executable, "-m", "analysis.normalize", "--input", str(tmp_path)],
                          cwd=scripts, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    with (tmp_path / "normalized-posts.csv").open(encoding="utf-8", newline="") as handle:
        rows = {int(row["post_id"]): row for row in csv.DictReader(handle)}
    for i, (raw, expected) in enumerate(data):
        assert rows[i]["views"] == ("" if expected is None else str(expected)), raw
        visibility = "hidden" if raw is None else ("partial" if expected is None else "visible")
        assert json.loads(rows[i]["field_visibility"])["views"] == visibility
    metric = json.loads((tmp_path / "normalized-coverage.json").read_text())["metric_coverage"]["views"]
    assert (metric["present"], metric["partial"], metric["missing"]) == (9, 4, 1)
