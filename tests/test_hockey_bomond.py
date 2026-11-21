from __future__ import annotations

import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import _apply_na_step_ahead_examples, read_jsonl


TRAINING = "training-examples/hockey_bomond_2026-11-21.jsonl"
OLD_TRAINING = "training-examples/hockey_bomond_2026-11-05.jsonl"


class HockeyBomondTrainingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.examples = {
            int(row["source_message_id"]): row
            for row in read_jsonl(ROOT / TRAINING)
        }

    def apply_review(self, message_id: int, starting_legs: list[dict]) -> dict:
        example = self.examples[message_id]
        result = {"source_message_id": message_id, "channel": "Хоккейный Бомонд", "legs": starting_legs}
        block = {"media_sha": example["media_sha256"][0], "text": "BETBOOM reviewed card"}
        _apply_na_step_ahead_examples(result, message_id, [block], TRAINING)
        return result

    def test_control_counts_eight_single_bets_and_statuses(self):
        self.assertEqual(len(self.examples), 8)
        new = [self.examples[mid] for mid in (3222, 3232, 3246, 3261, 3263, 3275, 3285, 3286)]
        self.assertTrue(all(row["reviewed"] for row in new))
        self.assertTrue(all(row["ticket_structure"] == "single" and len(row["legs"]) == 1 for row in new))
        self.assertEqual(sum(row["reported_status"] == "WIN" for row in new), 6)
        self.assertEqual(sum(row["reported_status"] == "LOSS" for row in new), 1)
        self.assertEqual(sum(row["reported_status"] is None for row in new), 1)
        self.assertTrue(all(not row["review_needed_fields"] for row in new))

    def test_current_pick_replaces_accumulated_report_and_false_ocr_leg(self):
        current = self.apply_review(3261, [{"event": f"report row {n}", "odds": "1.93"} for n in range(35)])
        self.assertEqual(len(current["legs"]), 1)
        self.assertEqual(current["legs"][0]["event"], "Миннесота - Сан-Хосе")
        self.assertEqual(current["legs"][0]["reported_status"], "WIN")
        self.assertEqual(current["reported_status"], "WIN")

        single = self.apply_review(3286, [{"event": "OCR noise"}, {"event": "false extra leg"}])
        self.assertEqual(len(single["legs"]), 1)
        self.assertEqual(single["legs"][0]["event"], "Эдмонтон - Филадельфия")
        self.assertEqual(single["legs"][0]["odds"], "1.80")
        self.assertIsNone(single["legs"][0]["reported_status"])
        self.assertIsNone(single["reported_status"])

    def test_caption_loss_is_applied_and_possible_payout_stays_unsettled(self):
        loss = self.apply_review(3263, [{"event": "Сиэтл - Рейнджерс", "reported_status": None}])
        self.assertEqual(loss["legs"][0]["reported_status"], "LOSS")
        self.assertEqual(loss["legs"][0]["odds"], "2.02")

        previous = {int(row["source_message_id"]): row for row in read_jsonl(ROOT / OLD_TRAINING)}[3207]
        self.assertIsNone(previous["reported_status"])
        self.assertIsNone(previous["author_status"])
        self.assertEqual(previous["legs"][0]["verified_outcome"], "LOSS")


if __name__ == "__main__":
    unittest.main()
