import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skill" / "scripts"


class DisplayBoundsTest(unittest.TestCase):
    def test_explicit_bounds_are_not_exact_metric_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            source = root / "source"
            source.mkdir()
            raw = [
                {"post_id": "a", "views": "1万+播放", "field_visibility": {"views": "visible"}},
                {"post_id": "b", "views": "≥2,000"},
                {"post_id": "c", "views": "1.2万播放"},
                {"post_id": "d", "views": 0},
                {"post_id": "e"},
                {"post_id": "f", "views": "播放量超过1万"},
                {"post_id": "g", "views": "2,000次以上"},
                {"post_id": "h", "views": "不足100次"},
                {"post_id": "i", "views": "播放占比12.5％"},
            ]
            rows = [{"platform": "bilibili", "collection_status": "SUCCESS", **p} for p in raw]
            (source / "posts.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
            )
            result = subprocess.run(
                [sys.executable, "-m", "analysis.normalize", "--input", str(root)],
                cwd=SCRIPTS,
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            with (root / "normalized-posts.csv").open(encoding="utf-8", newline="") as handle:
                posts = {row["post_id"]: row for row in csv.DictReader(handle)}
            self.assertEqual({key: row["views"] for key, row in posts.items()},
                             {"a": "", "b": "", "c": "12000", "d": "0", "e": "",
                              "f": "", "g": "", "h": "", "i": ""})
            coverage = json.loads((root / "normalized-coverage.json").read_text(encoding="utf-8"))
            views = coverage["metric_coverage"]["views"]
            self.assertEqual((views["present"], views["partial"], views["missing"]), (2, 6, 1))
            self.assertEqual(json.loads(posts["a"]["field_visibility"])["views"], "partial")


if __name__ == "__main__":
    unittest.main()
