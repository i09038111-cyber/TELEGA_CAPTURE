"""Ameneli Bets regression coverage from the archived 2026-11-27 posts."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from telega_capture.parser import parse_message
from scripts.rebuild_saved_posts import (
    _ameneli_training_example_paths,
    _apply_ameneli_status_markers,
    _apply_ameneli_text_picks,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "ameneli_bets_2026-11-27.json"


EXPECTED = {
    4345: [
        ("Legacy - The MongolZ", "ТБ 2.5", "2.04", None, "WIN", None),
        ("HEROIC - B8", "Победа B8", "2.41", None, "LOSS", None),
        ("Aurora - Liquid", "2:0 Aurora", "2.35", "2.31", "LOSS", None),
        ("PVISION - G2", "Победа G2", "1.78", None, "LOSS", None),
        ("FURIA - FaZe", "Победа FaZe", "3.09", None, "LOSS", None),
        ("9z - BB Team", "Победа 9z", "2.80", "2.59", "LOSS", None),
    ],
    4346: [
        ("NaVi - Falcons", "Победа Falcons", "1.72", None, "LOSS", "2026-11-02"),
    ],
    4349: [
        ("ЛАСК - Слован Братислава", "П1 в 1 мяч", "4.51", None, "LOSS", "03.11"),
        ("Фейеноорд - Интер", "П2 в 1 мяч", "4.43", None, "LOSS", "03.11"),
        ("АЕК - Реал Мадрид", "П2 в 1 мяч", "4.39", None, "WIN", "04.11"),
        ("Боруссия Д - Бетис", "П1 в 1 мяч", "4.21", None, "WIN", "04.11"),
        ("Лейпциг - Манчестер Сити", "П2 в 1 мяч", "4.36", None, "WIN", "04.11"),
        ("Славия Прага - Арсенал", "П2 в 1 мяч", "4.24", None, "WIN", "04.11"),
    ],
    4351: [
        ("Эвертон - Ковентри", "П1 в 1 мяч", "3.99", None, "LOSS", "06.11"),
        ("Лидс - Тоттенхэм", "П2 в 1 мяч", "4.62", None, "LOSS", "07.11"),
        ("Арсенал - Халл", "П1 в 1 мяч", "4.38", None, "WIN", "07.11"),
        ("Ноттингем - Манчестер Сити", "П2 в 1 мяч", "3.85", None, "LOSS", "07.11"),
        ("Боруссия Д - Эльферсберг", "П1 в 1 мяч", "4.36", None, "WIN", "07.11"),
        ("Майнц - Бавария", "П2 в 1 мяч", "4.78", None, "WIN", "07.11"),
        ("РБ Лейпциг - Аугсбург", "П1 в 1 мяч", "4.41", None, "LOSS", "07.11"),
        ("Рома - Сассуоло", "П1 в 1 мяч", "4.34", None, "LOSS", "07.11"),
        ("Факел - Динамо Москва", "П2 в 1 мяч", "4.04", None, "WIN", "07.11"),
        ("Ахмат - Родина", "П1 в 1 мяч", "3.87", None, "WIN", "07.11"),
        ("Краснодар - ЦСКА", "П1 в 1 мяч", "4.34", None, "LOSS", "07.11"),
        ("Кристал Пэлас - Ливерпуль", "П2 в 1 мяч", "3.87", None, "LOSS", "08.11"),
        ("Сандерленд - Челси", "П2 в 1 мяч", "4.19", None, "LOSS", "08.11"),
        ("Хоффенхайм - Шальке 04", "П1 в 1 мяч", "4.18", None, "WIN", "08.11"),
        ("Интер - Комо", "П1 в 1 мяч", "4.28", None, "LOSS", "08.11"),
        ("Спартак - Акрон", "П1 в 1 мяч", "4.37", None, "WIN", "08.11"),
        ("Зенит - Ростов", "П1 в 1 мяч", "3.70", None, "LOSS", "08.11"),
    ],
}


class AmeneliBetsTests(unittest.TestCase):
    def test_all_30_picks_match_archived_source(self):
        posts = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual({post["source_message_id"] for post in posts}, set(EXPECTED))

        actual_total = 0
        all_statuses = []
        for post in posts:
            parsed = parse_message(
                {"id": post["source_message_id"], "message": post["text"]},
                source_chat_id=post["source_peer_id"],
                source_label="Ameneli Bets",
                ocr_blocks=post["ocr_blocks"],
            )
            expected_type = "text_list" if len(EXPECTED[post["source_message_id"]]) > 1 else "tip_card"
            self.assertEqual(parsed["record_type"], expected_type)
            actual = [
                (
                    leg["event"], leg["selection"], leg["odds"],
                    leg.get("alternate_odds"), leg["reported_status"], leg["event_date"],
                )
                for leg in parsed["legs"]
            ]
            self.assertEqual(actual, EXPECTED[post["source_message_id"]], post["source_message_id"])
            self.assertEqual(parsed["stake"], None)
            self.assertEqual(parsed["possible_payout"], None)
            self.assertTrue(all(leg["stake"] is None and leg["possible_payout"] is None for leg in parsed["legs"]))
            actual_total += len(actual)
            all_statuses.extend(leg[4] for leg in actual)

        self.assertEqual(actual_total, 30)
        self.assertEqual(all_statuses.count("WIN"), 12)
        self.assertEqual(all_statuses.count("LOSS"), 18)

    def test_event_is_consumed_by_one_pick_and_dates_are_not_inferred(self):
        parsed = parse_message(
            {
                "id": 9999,
                "message": (
                    "🗓 03.11\n🏴 Alpha — Beta 🏴\n• П1 в 1 мяч за 2.00 ✅\n"
                    "Some commentary mentioning Gamma — Delta\n• П2 за 3.00 ❌"
                ),
            },
            source_label="Ameneli Bets",
        )
        self.assertEqual([leg["event"] for leg in parsed["legs"]], ["Alpha - Beta", None])
        self.assertEqual([leg["event_date"] for leg in parsed["legs"]], ["03.11", "03.11"])

    def test_rebuild_override_preserves_the_same_30_verified_picks(self):
        posts = json.loads(FIXTURE.read_text(encoding="utf-8"))
        actual_total = 0
        statuses = []
        for post in posts:
            result = {}
            _apply_ameneli_text_picks(
                result,
                [post["text"]],
                post["source_message_id"],
                post["ocr_blocks"],
            )
            actual = [
                (
                    leg["event"], leg["selection"], leg["odds"],
                    leg.get("alternate_odds"), leg["reported_status"], leg["event_date"],
                )
                for leg in result["legs"]
            ]
            self.assertEqual(actual, EXPECTED[post["source_message_id"]])
            self.assertEqual(result["ticket_structure"], "independent_singles")
            self.assertEqual(result["stake"], None)
            self.assertEqual(result["possible_payout"], None)
            actual_total += len(actual)
            statuses.extend(leg[4] for leg in actual)

        self.assertEqual(actual_total, 30)
        self.assertEqual(statuses.count("WIN"), 12)
        self.assertEqual(statuses.count("LOSS"), 18)


if __name__ == "__main__":
    unittest.main()



class AmeneliBetsDecember2026Tests(unittest.TestCase):
    def test_attached_coupon_ocr_extracts_separate_singles_and_ignores_payout(self):
        from telega_capture.parser import ameneli_bets_legs

        ocr = (
            "HEROIC vs Chinggis Warriors X\n"
            "Money Line (Match) - CS2 - PGL Major Singapore\n\n"
            "Chinggis Warriors 5.360\n"
            "Max Bet: USDT 300.00 Payout: USDT 0.00\n"
            "Ninjas in Pyjamas vs Lynn Vision X\n"
            "Handicap (Map 1) - CS2 - PGL Major Singapore\n\n"
            "Ninjas In Pyjamas -2.5 1.719\n"
            "Max Bet: USDT 417.00 Payout: USDT 0.00"
        )
        legs = ameneli_bets_legs("❌✅", 4368, [{"text": ocr, "media_sha": "fixture-sha"}])
        self.assertEqual(len(legs), 2)
        self.assertEqual([leg["event"] for leg in legs], [
            "HEROIC - Chinggis Warriors", "Ninjas in Pyjamas - Lynn Vision"
        ])
        self.assertEqual([leg["odds"] for leg in legs], ["5.360", "1.719"])
        self.assertTrue(all(leg["reported_status"] is None for leg in legs))

    def test_parenthetical_team_alias_does_not_drop_event(self):
        from telega_capture.parser import ameneli_bets_legs

        parsed = ameneli_bets_legs(
            "🇺🇸 Liquid — BC.Game (во многих БК GOSH) 🇨🇼\n"
            "➡️ТБ 21.5 за 1.91🐵❌",
            4367,
        )
        self.assertEqual(parsed[0]["event"], "Liquid - BC.Game")
        self.assertEqual(parsed[0]["odds"], "1.91")

    def test_post_4377_ignores_incidental_year_as_pick_and_keeps_inline_statuses(self):
        text = (
            "🇩🇪 Alpha — Beta 🇩🇪\n• П1 в 1 мяч за 4.16 ❌\n\n"
            "Плюса за 2026 год не осталось.\n\n"
            "🇮🇹 Gamma — Delta 🇮🇹\n• П2 в 1 мяч за 4.05 ✅\n\n"
            "🇷🇺 NoLine — Pending 🇷🇺\n• П2 в 1 мяч за тут пока нет линии."
        )
        result = {}
        _apply_ameneli_text_picks(result, [text], 4377)
        self.assertEqual(len(result["legs"]), 2)
        self.assertEqual([leg["reported_status"] for leg in result["legs"]], ["LOSS", "WIN"])
        self.assertFalse(result.get("review_needed"))

    def test_reviewed_batch_is_additive_and_full_archive_rebuild_matches_audit(self):
        configured = {"training_examples": "training-examples/ameneli_bets_2026-11-04.jsonl"}
        paths = _ameneli_training_example_paths(configured)
        self.assertEqual(paths[0], "training-examples/ameneli_bets_2026-11-04.jsonl")
        self.assertEqual(paths[1], "training-examples/ameneli_bets_2026-12-02.jsonl")

        fixture = ROOT / "tests" / "fixtures" / "ameneli_bets_2026-12-02_saved_posts.json"
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "rebuilt.jsonl"
            review_state = Path(temp_dir) / "review_state.json"
            review_state.write_text("{}", encoding="utf-8")
            import subprocess
            completed = subprocess.run(
                [
                    sys.executable, str(ROOT / "scripts" / "rebuild_saved_posts.py"),
                    "--source", "Ameneli Bets", "--input", str(fixture),
                    "--review-state", str(review_state), "--output", str(output),
                ],
                cwd=ROOT, capture_output=True, text=True, check=True,
            )
            self.assertIn('"bet_legs": 63', completed.stdout)
            self.assertIn('"missing_or_ambiguous_fields": 0', completed.stdout)
            records = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]

        legs = [(record["source_message_id"], index, leg)
                for record in records for index, leg in enumerate(record.get("legs") or [], 1)]
        self.assertEqual(len(records), 10)
        self.assertEqual(len(legs), 63)
        self.assertEqual(len({(message_id, index) for message_id, index, _ in legs}), 63)
        self.assertEqual(
            {status: sum(leg.get("reported_status") == status for _, _, leg in legs)
             for status in ("WIN", "LOSS")},
            {"WIN": 9, "LOSS": 53},
        )
        self.assertEqual(sum(leg.get("reported_status") is None for _, _, leg in legs), 1)

        by_id = {record["source_message_id"]: record for record in records}
        self.assertEqual(by_id[4362]["source_message_count"], 4)
        self.assertEqual(len(by_id[4368]["legs"]), 2)
        self.assertEqual(len(by_id[4369]["legs"]), 6)
        corrected_4369 = [
            (leg["event"], leg["market"], leg.get("market_period"), leg["selection"], leg["odds"])
            for leg in by_id[4369]["legs"]
        ]
        self.assertEqual(corrected_4369, [
            ("FaZe - GOSH", "Special (Match)", "Map 1", "FaZe победит + ТБ 21.5 раундов, карта 1", "3.410"),
            ("Liquid - Wildcard", "Special (Match)", "Map 1", "Liquid победит + ТБ 21.5 раундов, карта 1", "3.060"),
            ("Eternal Fire - DENDELE", "Money Line (Match)", "Match", "Победа DENDELE", "2.020"),
            ("PVISION - FlyQuest", "Handicap (Map 1)", "Map 1", "PVISION -3.5 раундов", "1.980"),
            ("9z - M80", "Total (Map 1)", "Map 1", "ТБ 21.5 раундов", "1.900"),
            ("100 Thieves - Imperial", "Special (Match)", "Map 1", "100 Thieves победит + ТБ 21.5 раундов, карта 1", "3.260"),
        ])
        self.assertEqual(len(by_id[4377]["legs"]), 18)
        fifth = by_id[4367]["legs"][4]
        self.assertEqual((fifth["event"], fifth["odds"], fifth["reported_status"]),
                         ("Liquid - BC.Game (GOSH)", "1.91", "LOSS"))
        self.assertEqual(by_id[4360]["legs"][0]["reported_status"], None)
        self.assertTrue(by_id[4360]["legs"][0]["status_absence_confirmed"])

