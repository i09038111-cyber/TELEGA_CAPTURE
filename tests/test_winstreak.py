from collections import Counter
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import read_jsonl, rebuild


class WinStreakTests(unittest.TestCase):
    def rebuild_posts(self, posts, corrections=()):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            inputs = folder / "saved_posts.json"
            output = folder / "rebuilt.jsonl"
            inputs.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            correction_file = folder / "corrections.jsonl"
            correction_file.write_text(
                "".join(json.dumps(row) + "\n" for row in corrections), encoding="utf-8"
            )
            summary = rebuild(inputs, output, None, correction_file, "-1001759600109")
            export = output.with_name("WINSTREAK_STATUS_ODDS.txt").read_text(encoding="utf-8")
            return summary, read_jsonl(output), export.splitlines()

    @staticmethod
    def post(message_id, text, ocr="", digest=None):
        return {
            "key": f"winstreak-{message_id}",
            "source_username": "c/1759600109",
            "source_message_id": message_id,
            "saved_message_ids": [message_id],
            "text": text,
            "attachments": [{"sha256": digest or f"ticket-{message_id}", "ocr_text": ocr}] if ocr else [],
        }

    def test_reviewed_batch_rebuilds_eight_singles_with_full_missing_odds_rows(self):
        examples = read_jsonl(ROOT / "training-examples/winstreak_2026-11-21.jsonl")
        posts = [self.post(row["source_message_id"], row["caption_evidence"], row["ocr_text"],
                           row["media_sha256"]) for row in examples]
        summary, rows, export = self.rebuild_posts(posts)
        self.assertEqual(summary["bet_records"], 8)
        self.assertEqual(summary["reviewed_training_records_applied"], 8)
        self.assertEqual(summary["confirmed_missing_odds"], 4)
        self.assertEqual(summary["records_needing_review"], 0)
        self.assertEqual(summary["unmatched_outcome_updates"], 0)
        self.assertEqual(Counter(row["reported_status"] for row in rows), {"WIN": 4, "LOSS": 3, "REFUND": 1})
        expected = {
            14459: ("WIN", "1.55"), 14465: ("LOSS", None),
            14573: ("LOSS", None), 14615: ("REFUND", None),
            14626: ("LOSS", None), 14640: ("WIN", "2.10"),
            14666: ("WIN", "1.70"), 14677: ("WIN", "1.60"),
        }
        self.assertEqual(len(export), len(expected))
        for row, line in zip(rows, export, strict=True):
            message_id = row["source_message_id"]
            status, odds = expected.pop(message_id)
            self.assertEqual(row["ticket_structure"], "single")
            leg, = row["legs"]
            self.assertEqual((leg["reported_status"], leg["odds"]), (status, odds))
            self.assertTrue(line.startswith(f"https://t.me/c/1759600109/{message_id} | "))
            self.assertTrue(line.endswith(f" | {status}"))
            if odds is None:
                self.assertTrue(leg["odds_absence_confirmed"])
                self.assertIsNone(row["total_odds"])
                self.assertIn(f" | {leg['event']} | {leg['selection']} | ", line)
                self.assertIn("КФ не указан", line)
            else:
                from decimal import Decimal, ROUND_HALF_UP
                displayed = format(Decimal(odds).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP).normalize(), "f")
                exact = f" [точный кэф {odds}]" if odds != displayed else ""
                self.assertTrue(line.endswith(f" | @{displayed}{exact} | {status}"))
        self.assertFalse(expected)
        self.assertIn("купон № 17874269478", export[3])
        self.assertNotIn("1.00", "\n".join(export))

    def test_unseen_refund_marker_and_phrases_preserve_only_original_odds(self):
        events = "\nВенеция — Удинезе\nТотал матча меньше 3"
        posts = [
            self.post(20001, "\u200b🍀🔙🔙🔙" + events, "Одинар\n<3\n1.00"),
            self.post(20002, "ВОЗВРАТ БЕСПЛАТКИ!" + events, "Одинар возврат\n<3\n1.00"),
            self.post(20003, "ВОЗВРАТ БЕСПЛАТНОГО ПРОГНОЗА! КФ 1,80" + events,
                      "Одинар возврат\n<3\n1.00"),
            self.post(20004, "✅ ПОБЕДА БЕСПЛАТНОГО ПРОГНОЗА!" + events + "\n🔙 Архив",
                      "Одинар\n<3\n1.72"),
            self.post(20005, "🔙" + events, "Одинар\n<3\n1.00"),
        ]
        correction = {"source_message_id": 20005, "fields": {"odds": "1.00"}, "reviewed": True}
        summary, rows, export = self.rebuild_posts(posts, [correction])
        self.assertEqual(summary["confirmed_missing_odds"], 0)
        self.assertEqual([row["reported_status"] for row in rows], ["REFUND"] * 3 + ["WIN", "REFUND"])
        self.assertEqual([row["legs"][0]["odds"] for row in rows], [None, None, "1.80", "1.72", None])
        self.assertEqual(rows[0]["reported_status_marker"], "🔙")
        self.assertEqual(rows[1]["review_needed_fields"], ["odds"])
        self.assertIn("КФ не распознан | REFUND", export[1])
        self.assertNotIn("1.00", "\n".join(export))

    def test_historical_reviewed_market_odds_and_confirmed_stake_are_preserved(self):
        examples = read_jsonl(ROOT / "training-examples/winstreak_2026-11-03.jsonl")
        self.assertEqual(len(examples), 12)
        posts = [self.post(row["source_message_id"], "Текст без ставки", row["ocr_text"],
                           row["media_sha256"]) for row in examples]
        summary, rows, export = self.rebuild_posts(posts)
        legs = {row["source_message_id"]: row["legs"][0] for row in rows}
        self.assertEqual(summary["reviewed_training_records_applied"], 12)
        self.assertEqual(legs[14085]["selection"], "1X (основное время)")
        self.assertEqual(legs[14098]["odds"], "2.00")
        for message_id in (14146, 14320, 14369):
            self.assertEqual(legs[message_id]["stake"], "1000")
            self.assertIsNone(legs[message_id]["odds"])
            line = next(line for line in export if f"/{message_id} | " in line)
            self.assertIn("сумма 1000 | КФ не указан | LOSS", line)
