"""Antigol TT explicit return marker regression; synthetic rows only."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import _antigol_nastolka_tt_singles, rebuild, read_jsonl


class AntigolTTReturnTests(unittest.TestCase):
    def report(self, count, minus="➖"):
        return "\n".join([
            "📊 TT Elite · итог дня 17.11",
            "✅ 10:25 A – B · ТБ 73.5 @ 1.83",
            f"{minus} 23:40 C – D · ТБ 74.5 @ 1.860",
            "❌ 01:05 E – F · ТМ 75.5 @ 1.84",
            f"ИТОГО: {count}",
        ])

    def parse(self, count, minus="➖"):
        return _antigol_nastolka_tt_singles(
            [{"source_message_id": 497, "source_post_date": "2026-11-18T06:00:00+00:00",
              "source_label": "-1004366525923"}],
            {497: {"texts": [self.report(count, minus)]}},
        )

    def test_return_excluded_from_author_count(self):
        rows = self.parse(2)
        self.assertEqual(len(rows), 3)
        self.assertEqual([x["reported_status"] for x in rows], ["WIN", "REFUND", "LOSS"])
        self.assertEqual([x["report_row_number"] for x in rows], [1, 2, 3])
        self.assertEqual(rows[1]["legs"][0]["odds"], "1.860")
        self.assertEqual(rows[1]["legs"][0]["reported_status_marker"], "➖")
        self.assertTrue(all(not x["legs"][0]["warnings"] for x in rows))

    def test_count_includes_return(self):
        self.assertTrue(all(not x["legs"][0]["warnings"] for x in self.parse(3, "➖️")))

    def test_actual_mismatch_not_suppressed(self):
        self.assertTrue(all(x["legs"][0]["warnings"] for x in self.parse(1)))

    def test_existing_recycle_marker_preserved(self):
        rows = self.parse(3, "♻️")
        self.assertEqual(rows[1]["reported_status"], "REFUND")
        self.assertTrue(all(not x["legs"][0]["warnings"] for x in rows))
        self.assertTrue(all(x["legs"][0]["warnings"] for x in self.parse(2, "♻️")))

    def test_full_rebuild(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            inp, out = root / "saved_posts.json", root / "rebuilt.jsonl"
            inp.write_text(json.dumps([{"source_message_id": 497,
                "source_username": "c/4366525923",
                "source_date": "2026-11-18T06:00:00+00:00",
                "text": self.report(2), "attachments": []}], ensure_ascii=False), encoding="utf-8")
            rebuild(inp, out, None, None, "-1004366525923", root / "missing.json")
            rows = read_jsonl(out)
            self.assertEqual(len(rows), 3)
            self.assertEqual([x["reported_status"] for x in rows], ["WIN", "REFUND", "LOSS"])
            self.assertEqual(rows[1]["legs"][0]["odds"], "1.860")
            self.assertEqual(rows[1]["source_message_url"], "https://t.me/c/4366525923/497")
            self.assertTrue(all(not x.get("review_needed") for x in rows))


if __name__ == "__main__":
    unittest.main()
