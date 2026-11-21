from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import _apply_na_step_ahead_examples, read_jsonl, rebuild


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


    def test_full_rebuild_writes_hockey_txt_without_status_scope_error(self):
        posts = []
        for message_id in (3261, 3263, 3286):
            example = self.examples[message_id]
            leg = example["legs"][0]
            text = (
                f"{leg['event']}\\n{leg['market']}: {leg['selection']}\\n"
                f"Коэффициент {leg['odds']}\\n{example.get('raw_status_markers') or ''}"
            )
            if message_id == 3261:
                text += "\\n" + "\\n".join(
                    f"Коэффициент {1.70 + n / 100:.2f}✅" for n in range(35)
                )
            digest = example["media_sha256"][0]
            posts.append({
                "key": f"hockey-{message_id}",
                "source_username": "c/1186883866",
                "source_name": "Хоккейный Бомонд",
                "saved_message_ids": [10000 + message_id],
                "source_message_id": message_id,
                "source_date": "2026-11-11T00:00:00+00:00",
                "date": "2026-11-21T00:00:00+00:00",
                "text": text,
                "attachments": [{
                    "sha256": digest,
                    "filename": f"{digest}.jpg",
                    "mime": "image/jpeg",
                    "ocr_text": "BETBOOM",
                    "highlighted_odds": None,
                    "ocr_alternates": [],
                    "ocr_confidence": 90,
                    "ocr_note": "",
                }],
            })

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = root / "saved_posts.json"
            output_path = root / "recheck" / "rebuilt.jsonl"
            source_path.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            summary = rebuild(source_path, output_path, None, [], "Хоккейный Бомонд")
            records = read_jsonl(output_path)
            txt = output_path.with_name("HOCKEY_BOMOND_STATUS_ODDS.txt").read_text(encoding="utf-8")

        self.assertEqual(summary["bet_records"], 3)
        self.assertEqual(summary["missing_or_ambiguous_fields"], 0)
        self.assertEqual(len(records), 3)
        self.assertTrue(all(len(record["legs"]) == 1 for record in records))
        self.assertIn("https://t.me/c/1186883866/3263 | @2.02 | LOSS", txt)
        self.assertIn(
            "https://t.me/c/1186883866/3286 | Эдмонтон - Филадельфия | Исход: П1",
            txt,
        )
        self.assertEqual(txt.count("https://t.me/c/1186883866/3261"), 1)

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
