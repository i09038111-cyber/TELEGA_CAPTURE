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
    def post(message_id, text, ocr="", digest=None, peer_id=-1001759600109, source_date=None):
        post = {
            "key": f"winstreak-{message_id}",
            "source_username": "c/1759600109",
            "source_peer_id": peer_id,
            "source_message_id": message_id,
            "saved_message_ids": [message_id],
            "text": text,
            "attachments": [{"sha256": digest or f"ticket-{message_id}", "ocr_text": ocr}] if ocr else [],
        }
        if source_date:
            post["source_date"] = source_date
        return post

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

    def test_coupon_market_wins_over_kickoff_and_dates_remain_separate(self):
        caption = (
            "БЕСПЛАТНЫЙ ОВЕРБЕТ С КФ 1.90!\nЖенская лига!\n"
            "Бенфика — Рома\nНачало в 22:45 по мск!\nБенфика победа!"
        )
        ocr = (
            "Одинар\n№ 99887766554 (O 20.11 00:48:15\nСегодня, 03:00\n"
            "Бенфика (ж) — Рома (ж)\nПоб 1 (осн. время)\n100 000 - 190 000\n1.90"
        )
        posts = [self.post(20902, caption, ocr, "a" * 64,
                           source_date="2026-11-19T18:05:20+00:00")]
        summary, rows, export = self.rebuild_posts(posts)
        row, = rows
        leg, = row["legs"]
        self.assertEqual(summary["records_needing_review"], 0)
        self.assertEqual(row["source_peer_id"], -1001759600109)
        self.assertEqual(row["source_message_id"], 20902)
        self.assertEqual(row["ticket_number"], "99887766554")
        self.assertNotEqual(row["ticket_number"], str(row["source_message_id"]))
        self.assertEqual(leg["event"], "Бенфика (ж) — Рома (ж)")
        self.assertEqual(leg["selection"], "Победа 1 (осн. время)")
        self.assertNotIn("Начало", leg["selection"])
        self.assertEqual(leg["odds"], "1.90")
        self.assertEqual(row["source_post_date"], "2026-11-19T18:05:20+00:00")
        self.assertEqual(row["ticket_placed_at_raw"], "20.11 00:48:15")
        self.assertEqual(leg["event_date"], "2026-11-20")
        self.assertEqual(leg["event_time_raw"], "03:00")
        self.assertIsNone(leg["reported_status"])
        self.assertIn("event", row["caption_ticket_evidence"])

    def test_new_batch_has_12_exact_single_records_and_preserves_conflicts(self):
        examples = read_jsonl(ROOT / "training-examples/winstreak_2026-12-02.jsonl")
        self.assertEqual(len(examples), 12)
        posts = [self.post(
            row["source_message_id"], row["caption_evidence"], row["ocr_text"],
            row["media_sha256"], row["source_peer_id"], row["source_posted_at"],
        ) for row in examples]
        summary, rows, export = self.rebuild_posts(posts)
        self.assertEqual(summary["bet_records"], 12)
        self.assertEqual(summary["bet_legs"], 12)
        self.assertEqual(summary["reviewed_training_records_applied"], 12)
        self.assertEqual(summary["records_needing_review"], 0)
        self.assertEqual(summary["unmatched_outcome_updates"], 0)
        self.assertEqual(len({row["source_message_id"] for row in rows}), 12)
        self.assertEqual(len({row["ticket_number"] for row in rows}), 12)
        self.assertEqual({row["source_peer_id"] for row in rows}, {-1001759600109})
        self.assertEqual(Counter(row["reported_status"] for row in rows),
                         {"WIN": 7, "REFUND": 1, None: 4})
        expected = {
            14849: ("Северная Македония — Словения", "Победа 2 (осн. время)", "1.52", "WIN", "22276375604"),
            14859: ("Польша — Швеция", "Индивидуальный тотал Швеции больше 1", "1.53", "REFUND", "22330958379"),
            14902: ("Бенфика (ж) — Рома (ж)", "Победа 1 (осн. время)", "1.90", None, "22440388746"),
            14909: ("Порту — Паредиш", "Обе забьют — нет", "1.52", None, "22491116731"),
            14920: ("Реал Мадрид — Сельта", "Фора 1 (-1.5)", "1.52", None, "22547994531"),
            14942: ("Леванте — Эльче", "Тотал матча меньше 3.5", "1.52", "WIN", "22660361816"),
            14953: ("Фейеноорд — Порту", "Победа 2 (осн. время)", "2.12", "WIN", "22696907053"),
            14986: ("Торренше — Селтик", "Фора 2 (-1)", "1.95", None, "22829110366"),
            14999: ("Ноттингем Форест — Челси", "Индивидуальный тотал Ноттингем Форест больше 1", "1.50", "WIN", "22887905746"),
            15010: ("ПСЖ — Лорьян", "Фора 1 (-1.5)", "1.60", "WIN", "22934985668"),
            15023: ("Комо — Ювентус", "Комо не проиграет и общий тотал больше 1.5 — да", "1.70", "WIN", "23000515212"),
            15059: ("Бенфика — Фамаликан", "Фора 1 (-1.5)", "1.50", "WIN", "23051124660"),
        }
        by_id = {row["source_message_id"]: row for row in rows}
        for message_id, (event, selection, odds, status, coupon) in expected.items():
            row = by_id[message_id]
            leg, = row["legs"]
            self.assertEqual((leg["event"], leg["selection"], leg["odds"], leg["reported_status"], row["ticket_number"]),
                             (event, selection, odds, status, coupon))
            self.assertEqual(row["source_peer_id"], -1001759600109)
            self.assertEqual(row["source_post_date"], next(x["source_posted_at"] for x in examples if x["source_message_id"] == message_id))
        for message_id, match_date, match_time in (
            (14902, "2026-11-20", "03:00"), (14909, "2026-11-21", "03:45"),
            (14920, "2026-11-22", "03:00"), (14986, "2026-11-27", "03:00"),
        ):
            leg, = by_id[message_id]["legs"]
            self.assertEqual((leg["event_date"], leg["event_time_raw"]), (match_date, match_time))
        refund, = by_id[14859]["legs"]
        self.assertEqual(refund["odds"], "1.53")
        self.assertEqual(refund["settlement_multiplier"], "1.00")
        self.assertNotEqual(refund["odds"], refund["settlement_multiplier"])
        conflict = by_id[14999]
        self.assertEqual(conflict["legs"][0]["score_raw"], "2:0")
        self.assertTrue(conflict["legs"][0]["source_conflicts"]["score_conflict"])
        self.assertEqual({item["score"] for item in conflict["score_evidence"]}, {"2:0", "3:2"})
        self.assertEqual(len({row["ticket_media_sha256"] for row in rows}), 12)
        self.assertEqual(len(export), 12)
        for message_id, (event, selection, odds, status, coupon) in expected.items():
            line = next(line for line in export if f"/{message_id} | " in line)
            self.assertIn(event, line)
            self.assertIn(selection, line)
            self.assertIn(f"купон № {coupon}", line)
            self.assertIn(f"@{odds.rstrip('0').rstrip('.')}" if odds.endswith("0") else f"@{odds}", line)
            self.assertTrue(line.endswith(status or "статус не указан"))
        self.assertIn("дата публикации", export[2])
        self.assertIn("дата купона 20.11 00:48:15", next(line for line in export if "/14902 | " in line))
        self.assertIn("дата матча 2026-11-20", next(line for line in export if "/14902 | " in line))
        self.assertIn("время матча 03:00", next(line for line in export if "/14902 | " in line))
        self.assertIn("конфликт счёта: купон 2:0; подпись 3:2", next(line for line in export if "/14999 | " in line))
        self.assertNotIn("@1.00", "\n".join(export))
