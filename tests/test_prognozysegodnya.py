import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import rebuild
from telega_capture.parser import parse_message

SOURCE = "@prognozysegodnya"
EXAMPLES = ROOT / "training-examples/prognozysegodnya_match_date_2026-11-01_2026-11-12.jsonl"


class PrognozysegodnyaTests(unittest.TestCase):
    def test_reviewed_posts_rebuild_as_45_singles_and_export_schedule(self):
        examples = [json.loads(line) for line in EXAMPLES.read_text(encoding="utf-8").splitlines()]
        posts = []
        for example in examples:
            evidence = example["evidence"]
            post_id = example["source_message_id"]
            text = "\n\n".join(filter(None, (
                evidence["heading"], evidence.get("analysis_marker_excerpt"), evidence["text"],
            )))
            posts.append({
                "source_message_id": post_id,
                "source_username": SOURCE.lstrip("@"),
                "source_date": example["source_post_date"],
                "saved_message_ids": [post_id],
                "text": text,
                "attachments": [],
            })
            with self.subTest(post_id=post_id):
                parsed = parse_message({"id": post_id, "message": text}, source_chat_id=SOURCE)
                leg, = parsed["legs"]
                self.assertEqual(parsed["record_type"], "tip_card")
                self.assertIsNone(parsed["reported_status"])
                self.assertEqual(parsed["reported_outcomes"], [])
                self.assertEqual({key: leg[key] for key in example["fields"]}, example["fields"])

        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / "saved_posts.json"
            source.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            output = folder / "rebuild" / "rebuilt.jsonl"
            summary = rebuild(source, output, None, None, SOURCE)
            records = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
            export = output.with_name("PROGNOZYSEGODNYA_PICKS.txt").read_text(encoding="utf-8").splitlines()

        for key in ("unique_source_posts", "bet_records", "bet_legs"):
            self.assertEqual(summary[key], 45)
        for key in ("records_needing_review", "unresolved_bet_fields", "express_parent_records",
                    "unmatched_outcome_updates", "source_posts_without_bets"):
            self.assertEqual(summary[key], 0)
        self.assertEqual(len(export), 45)
        self.assertEqual(
            [record["source_message_id"] for record in records],
            [example["source_message_id"] for example in examples],
        )
        for record, example, line in zip(records, examples, export, strict=True):
            fields = example["fields"]
            leg, = record["legs"]
            self.assertEqual({key: leg[key] for key in fields}, fields)
            self.assertIsNone(record["reported_status"])
            self.assertFalse(record["review_needed"])
            self.assertEqual(record["ticket_structure"], "single")
            self.assertEqual(line, (
                f"https://t.me/prognozysegodnya/{record['source_message_id']} | "
                f"{fields['event']} | {fields['selection']} | дата матча: {fields['event_date']} | "
                f"время: {fields['event_time_raw']} | "
                f"@{__import__('decimal').Decimal(fields['odds']).quantize(__import__('decimal').Decimal('0.01'), rounding=__import__('decimal').ROUND_HALF_UP).normalize()}"
                f"{' [точный кэф ' + fields['odds'] + ']' if fields['odds'] != str(__import__('decimal').Decimal(fields['odds']).quantize(__import__('decimal').Decimal('0.01'), rounding=__import__('decimal').ROUND_HALF_UP).normalize()) else ''}"
            ))
        self.assertEqual(
            [record["source_message_id"] for record in records if record["legs"][0]["odds"] == "2"],
            [1356, 1366, 1387],
        )

    def test_roundup_does_not_duplicate_bets(self):
        text = (
            "Прогноз на матч: А - Б. 25 октября 2026, 17:00 мск.\n"
            "✅ https://t.me/prognozysegodnya/1297\n"
            "Ставка на матч: П1 коэффициент 2."
        )
        parsed = parse_message({"id": 1312, "message": text}, source_chat_id=SOURCE)
        self.assertEqual(parsed["legs"], [])
        self.assertEqual(parsed["reported_outcomes"], [])
        self.assertEqual(parsed["telegram_references"][0]["message_id"], 1297)

    def test_analysis_date_cannot_replace_missing_heading_date(self):
        text = (
            "Прогноз на матч: А - Б. 31.11.2026, 19:30 мск.\n"
            "✅ Прошлый матч прошёл 2 ноября 2026 года.\n"
            "Ставка на матч: П1 с коэффициентом 1,85."
        )
        parsed = parse_message({"id": 2020, "message": text}, source_chat_id=SOURCE)
        leg, = parsed["legs"]
        self.assertIsNone(leg["event_date"])
        self.assertEqual(leg["odds"], "1.85")
        self.assertEqual(leg["selection"], "П1")
        self.assertEqual(parsed["reported_outcomes"], [])
