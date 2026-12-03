"""Synthetic CUPIS credited-odds and peer-ID link regressions."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import read_jsonl, rebuild
from review_saved_posts import saved_post_link


class CupisTradeSyntheticTests(unittest.TestCase):
    def test_explicit_credit_price_and_peer_id_link(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            posts = [{
                "source_message_id": 321,
                "source_peer_id": -1001234567890,
                "source_username": "c/1234567890",
                "text": "✅\nКф: 2.01 (кф 1.99 в зачёт)",
            }]
            source_path = root / "saved_posts.json"
            output_path = root / "rebuilt.jsonl"
            source_path.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            summary = rebuild(source_path, output_path, None, None,
                              "@cupistrade", root / "missing-review-state.json")
            bet = read_jsonl(output_path)[0]
            leg = bet["legs"][0]

            self.assertEqual(summary["source_post_records"], 1)
            self.assertEqual(leg["odds"], "1.99")
            self.assertEqual(leg["credited_odds"], "1.99")
            self.assertEqual(leg["announced_odds"], "2.01")
            self.assertEqual(leg["evidence"]["odds"]["source"], "cupis_credit_coefficient")
            self.assertEqual(bet["source_message_url"], "https://t.me/c/1234567890/321")
            self.assertEqual(leg["reported_status"], "WIN")

    def test_credit_marker_is_optional_and_missing_peer_fails_closed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = root / "saved_posts.json"
            output_path = root / "rebuilt.jsonl"
            source_path.write_text(json.dumps([{
                "source_message_id": 654,
                "text": "❌\nКф: 1.90",
            }], ensure_ascii=False), encoding="utf-8")
            rebuild(source_path, output_path, None, None,
                    "@cupistrade", root / "missing-review-state.json")
            bet = read_jsonl(output_path)[0]
            self.assertEqual(bet["legs"][0]["odds"], "1.90")
            self.assertEqual(bet["source_message_url"], "#654")

    def test_review_preview_link_uses_synthetic_peer_id(self):
        self.assertEqual(
            saved_post_link("@cupistrade", "c/1234567890", 321, -1001234567890),
            "https://t.me/c/1234567890/321",
        )


if __name__ == "__main__":
    unittest.main()
