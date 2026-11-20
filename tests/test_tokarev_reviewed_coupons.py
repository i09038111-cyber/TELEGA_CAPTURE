import json
import re
import sys
from collections import Counter
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.rebuild_saved_posts import (
    _apply_na_step_ahead_examples,
    _count_missing_or_ambiguous_fields,
    _tokarev_caption_status,
)


TRAINING = ROOT / "training-examples" / "tokarev_2026-11-20.jsonl"


def _examples():
    return [json.loads(line) for line in TRAINING.read_text(encoding="utf-8").splitlines()]


class TokarevReviewedCouponTests(unittest.TestCase):
    def test_reviewed_coupons_match_control_totals(self):
        examples = _examples()
        self.assertEqual(len(examples), 33)
        self.assertEqual(Counter(row["ticket_structure"] for row in examples), {"single": 25, "express": 8})
        self.assertEqual(Counter(row.get("reported_status") or "UNSET" for row in examples), {
        "WIN": 17, "LOSS": 5, "UNSET": 11
        })
        express_legs = sum(len(row["legs"]) for row in examples if row["ticket_structure"] == "express")
        self.assertEqual(express_legs, 16)
        self.assertEqual(sum(len(row["legs"]) for row in examples), 41)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", row["media_sha256"][0]) for row in examples))
        self.assertTrue(all(not forbidden in row for row in examples for forbidden in (
        "stake", "amount", "possible_payout", "possible_winnings"
        )))
        post_13292 = next(row for row in examples if row["source_message_id"] == 13292)
        self.assertEqual(post_13292["total_odds"], "3.72")
        self.assertIsNone(post_13292["reported_status"])


    def test_caption_status_requires_one_explicit_marker(self):
        markers = {"✅": "WIN", "❌": "LOSS", "🅾️": "LOSS"}
        self.assertEqual(_tokarev_caption_status(["✅"], markers), ("✅", "WIN"))
        self.assertIsNone(_tokarev_caption_status(["Прогноз принят"], markers))
        self.assertIsNone(_tokarev_caption_status(["✅ ❌"], markers))

    def test_missing_or_ambiguous_summary_uses_review_fields_as_fallback(self):
        records = [
            {"review_needed_fields": ["odds", "total_odds"]},
            {"review_needed_fields": ["reported_status"], "missing_or_ambiguous_field_count": 2},
            {"review_needed_fields": ["event"], "missing_or_ambiguous_field_count": 0},
            {"review_needed_fields": []},
        ]
        self.assertEqual(_count_missing_or_ambiguous_fields(records), 5)

    def test_post_13292_applies_visible_express_total_without_status(self):
        example = next(row for row in _examples() if row["source_message_id"] == 13292)
        result = {}
        _apply_na_step_ahead_examples(
            result,
            13292,
            [{"media_sha": example["media_sha256"][0], "text": "reviewed image OCR"}],
            "training-examples/tokarev_2026-11-20.jsonl",
        )
        self.assertEqual(result["total_odds"], "3.72")
        self.assertIsNone(result["reported_status"])
        self.assertEqual(len(result["legs"]), 2)


    def test_reviewed_example_uses_matching_media_and_preserves_price_change(self):
        example = next(row for row in _examples() if row["source_message_id"] == 13284)
        result = {}
        _apply_na_step_ahead_examples(
            result,
            13284,
            [{"media_sha": example["media_sha256"][0], "text": "reviewed image OCR"}],
            ["training-examples/tokarev_2026-11-04.jsonl", "training-examples/tokarev_2026-11-20.jsonl"],
        )
        self.assertEqual(result["ticket_structure"], "express")
        self.assertEqual(result["total_odds"], "2.68")
        self.assertEqual(result["legs"][0]["previous_odds"], "1.75")
        self.assertEqual(result["legs"][0]["odds"], "1.73")
        self.assertEqual(result["legs"][1]["odds"], "1.55")

        mismatch = {}
        _apply_na_step_ahead_examples(
            mismatch,
            13284,
            [{"media_sha": "0" * 64, "text": "different image"}],
            "training-examples/tokarev_2026-11-20.jsonl",
        )
        self.assertEqual(mismatch, {})
