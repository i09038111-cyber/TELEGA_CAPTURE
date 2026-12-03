"""Synthetic CUPIS caption regression; no private Telegram data."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from rebuild_saved_posts import rebuild, read_jsonl


class CupisCreditTests(unittest.TestCase):
    def test_caption_credit_and_conflicts(self):
        cases = [
            ("Кф: 2.345 (кф 1.876 в зачёт)", "1.876", "2.345"),
            ("⤴️Кф: 2,345 (кф 1,876 в зачет)", "1.876", "2.345"),
            ("Кф: 2.345", "2.345", None),
            ("Кф: 2.345 (кф 1.876)", None, None),
            ("Кф: 2.345 (кф 1.876 в зачет)\nКф: 3.21", None, None),
            ("Кф: 2.345 (кф 0.90 в зачет)", None, None),
        ]
        posts = []
        for i, (caption, _, _) in enumerate(cases, 1):
            posts.append({
                "key": str(i), "source_message_id": 900000000 + i,
                "saved_message_ids": [i], "source_peer_id": -1004379676618,
                "source_username": "c/4379676618", "source_name": "CUPIS TRADE",
                "text": "✅✅✅\nСтавка: П1\n" + caption, "attachments": [],
            })
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "saved_posts.json"
            output = source.with_name("rebuilt.jsonl")
            source.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            rebuild(source, output, None, None, "@cupistrade")
            records = read_jsonl(output)
            self.assertEqual(len(records), len(cases))
            for record, (_, expected, original) in zip(records, cases):
                with self.subTest(message_id=record["source_message_id"]):
                    leg = record["legs"][0]
                    self.assertEqual(leg["odds"], expected)
                    self.assertEqual(leg.get("original_odds"), original)
                    self.assertEqual(record["reported_status"], "WIN")
                    self.assertEqual(record["source_message_url"],
                                     "https://t.me/c/4379676618/" + str(record["source_message_id"]))
                    if original:
                        self.assertEqual(leg["credited_odds"], expected)
                        self.assertEqual(leg["evidence"]["original_odds"]["raw"], original)
                        self.assertEqual(leg["evidence"]["odds"]["raw"], expected)
                        self.assertFalse(record["review_needed"])
                    if expected is None:
                        self.assertTrue(record["review_needed"])
            txt = output.with_name("CUPIS_TRADE_STATUS_ODDS.txt").read_text(encoding="utf-8")
            self.assertIn("https://t.me/c/4379676618/900000001", txt)


if __name__ == "__main__":
    unittest.main()
