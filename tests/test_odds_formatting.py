from decimal import Decimal
from pathlib import Path
import json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import (
    _format_export_coefficients,
    _format_odds_for_display,
    read_jsonl,
    rebuild,
)


class OddsFormattingTests(unittest.TestCase):
    def test_decimal_half_up_and_zero_trimming(self):
        cases = {
            "1.900": "1.9",
            "1.877": "1.88",
            "1.565": "1.57",
            "2.070": "2.07",
            "2.065": "2.07",
        }
        for source, expected in cases.items():
            with self.subTest(source=source):
                self.assertEqual(_format_odds_for_display(source), expected)

    def test_txt_rounds_labeled_odds_and_keeps_exact_value_for_track(self):
        actual = _format_export_coefficients(
            "single @1.900 | LOSS; express @1.877; leg @1.565; missing odds"
        )
        self.assertEqual(
            actual,
            "single @1.9 [точный кэф 1.900] | LOSS; express "
            "@1.88 [точный кэф 1.877]; leg @1.57 [точный кэф 1.565]; missing odds",
        )

    def test_source_coefficients_are_not_changed_by_display_formatting(self):
        self.assertEqual(str(Decimal("1.900")), "1.900")
        raw = {"legs": [{"odds": "1.900"}], "total_odds": "2.070"}
        rendered = _format_export_coefficients("@1.900 | коэффициент автора 2.070")
        self.assertEqual(raw, {"legs": [{"odds": "1.900"}], "total_odds": "2.070"})
        self.assertIn("коэффициент автора 2.07 [точный кэф 2.070]", rendered)


class SVBetRegressionTests(unittest.TestCase):
    def test_two_archived_losses_rebuild_from_text_and_keep_exact_odds(self):
        fixture = ROOT / "tests/fixtures/sv_bet_saved_posts_2232_2233.json"
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source = folder / "saved_posts.json"
            output = folder / "rebuilt.jsonl"
            source.write_bytes(fixture.read_bytes())
            summary = rebuild(source, output, None, None, "-1002442890395")
            records = read_jsonl(output)
            self.assertEqual(summary["bet_records"], 2)
            self.assertEqual(summary["records_needing_review"], 0)
            self.assertEqual(
                [(r["source_message_id"], r["legs"][0]["odds"], r["legs"][0]["reported_status"]) for r in records],
                [(2232, "1.900", "LOSS"), (2233, "1.877", "LOSS")],
            )
            self.assertEqual(
                [r["legs"][0]["evidence"]["odds"]["source"] for r in records],
                ["svbet_caption_coefficient", "svbet_caption_coefficient"],
            )
            self.assertEqual(
                [r["legs"][0]["evidence"]["odds"]["raw"] for r in records],
                ["1.900", "1.877"],
            )
            lines = output.with_name("SV_BET_STATUS_ODDS.txt").read_text().splitlines()
            self.assertIn("Пост Telegram №2232 | @1.9 [точный кэф 1.900] | LOSS", lines)
            self.assertIn("Пост Telegram №2233 | @1.88 [точный кэф 1.877] | LOSS", lines)

    def test_new_svbet_caption_odds_are_extracted_without_review_override(self):
        fixture = json.loads((ROOT / "tests/fixtures/sv_bet_saved_posts_2232_2233.json").read_text())
        post = fixture[0]
        post["source_message_id"] = 2234
        post["saved_message_ids"] = [15499]
        post["text"] = "🔜 LINE 🔜\n\n3) Team A - Team B\nMatch – CS2 - IEM Beijing\nTeam B 1.901 [5 флетов]✅ -5"
        post["attachments"] = []
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / "saved_posts.json", folder / "rebuilt.jsonl"
            source.write_text(json.dumps([post], ensure_ascii=False), encoding="utf-8")
            summary = rebuild(source, output, None, None, "-1002442890395")
            record, = read_jsonl(output)
            leg, = record["legs"]
            self.assertEqual(summary["records_needing_review"], 0)
            self.assertEqual(leg["odds"], "1.901")
            self.assertEqual(leg["reported_status"], "WIN")
            self.assertEqual(leg["evidence"]["odds"]["source"], "svbet_caption_coefficient")
            self.assertIn("1.901 [5 флетов]✅", leg["evidence"]["odds"]["text"])

    def test_reviewed_training_file_preserves_eight_and_adds_two_exact_examples(self):
        examples = read_jsonl(ROOT / "training-examples/sv_bet_esports_2026-11-06.jsonl")
        self.assertEqual(len(examples), 10)
        self.assertEqual(
            [(row["source_message_id"], row["fields"]["odds"], row["fields"]["reported_status"])
             for row in examples[-2:]],
            [(2232, "1.900", "LOSS"), (2233, "1.877", "LOSS")],
        )
