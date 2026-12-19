"""A displayed range or two labelled counts are not one exact observation."""
import unittest
import csv
import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / "skill" / "scripts"


class CompoundMetricEvidenceTest(unittest.TestCase):
    def test_normalize_cli_keeps_compound_displays_out_of_exact_counts(self):
        displays = ["1.2万～1.8万", "播放12 / 评论3", "1,200至2,500", "9~12", {"min": 3, "max": 5},
                    "12,345播放", "1.2万播放", "0赞", 12, None]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "source").mkdir()
            posts = [dict(platform="bilibili", post_id=str(i), collection_status="SUCCESS",
                          views=v, field_visibility={"views": "visible"} if v is not None else {})
                     for i, v in enumerate(displays)]
            (root / "source/posts.jsonl").write_text("".join(json.dumps(p) + "\n" for p in posts), encoding="utf-8")
            subprocess.run([sys.executable, "-m", "analysis.normalize", "--input", str(root)],
                           cwd=SCRIPTS, capture_output=True, check=True)
            with (root / "normalized-posts.csv").open(encoding="utf-8", newline="") as stream:
                by_id = {int(row["post_id"]): row for row in csv.DictReader(stream)}
            self.assertEqual([by_id[i]["views"] for i in range(len(posts))],
                             ["", "", "", "", "", "12345", "12000", "0", "12", ""])
            statuses = [json.loads(by_id[i]["field_visibility"])["views"] for i in range(len(posts))]
            self.assertEqual(statuses, ["partial"] * 5 + ["visible"] * 4 + ["hidden"])
            coverage = json.loads((root / "normalized-coverage.json").read_text())["metric_coverage"]["views"]
            self.assertEqual((coverage["present"], coverage["partial"], coverage["missing"]), (4, 5, 1))
