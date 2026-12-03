from decimal import Decimal
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import (
    _apply_svbet_caption_structure,
    _format_export_coefficients,
    _format_odds_for_display,
    get_channel_rule,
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


def _rebuild_synthetic_svbet(source: Path, output: Path) -> dict:
    # CI and Termux must use identical controlled review data, even when
    # a real optional review batch is installed on the operator's phone.
    decoy = source.parent / "synthetic_reviewed_examples.jsonl"
    rows = [
        {"source_message_id": message_id, "leg_index": 0,
         "fields": {"event": "Synthetic decoy A — B", "selection": "A",
                    "odds": "9.999", "reported_status": "LOSS"},
         "training_batch": "2026-12-02"}
        for message_id in (2234, 2250, 2251)
    ]
    decoy.write_text(
        "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
    )
    rule = dict(get_channel_rule("-1002442890395"))
    rule["reviewed_training_examples"] = str(decoy)
    with patch("rebuild_saved_posts.get_channel_rule", return_value=rule):
        return rebuild(source, output, None, None, "-1002442890395")


class SVBetRegressionTests(unittest.TestCase):
    def test_unsettled_svbet_txt_uses_post_links_and_required_calculation_phrase(self):
        fixture = json.loads((ROOT / "tests/fixtures/sv_bet_saved_posts_2232_2233.json").read_text())
        posts = []
        for message_id, saved_id, url, text in (
            (900000002, 15500, "https://t.me/SVBet_Esports/900000002",
             "1) Alpha - Beta\nMoney Line – Match – League\nAlpha 3.030 [5 флета]"),
            (900000003, 15501, "https://t.me/SVBet_Esports/900000003",
             "2) Gamma - Delta\nTotal – Regulation Time – League\nOver 2.5 2.560 [5 флета]"),
        ):
            post = json.loads(json.dumps(fixture[0]))
            post.update({
                "source_message_id": message_id,
                "saved_message_ids": [saved_id],
                "source_message_url": url,
                "text": text,
                "attachments": [],
            })
            posts.append(post)

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / "saved_posts.json", folder / "rebuilt.jsonl"
            source.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            summary = _rebuild_synthetic_svbet(source, output)
            records = read_jsonl(output)
            lines = [line for line in output.with_name("SV_BET_STATUS_ODDS.txt").read_text(encoding="utf-8").splitlines() if line]

        self.assertEqual(summary["records_needing_review"], 0)
        self.assertEqual(len(lines), 2)
        self.assertIn("https://t.me/SVBet_Esports/900000002", lines[0])
        self.assertIn("https://t.me/SVBet_Esports/900000003", lines[1])
        self.assertIn("@3.03 [точный кэф 3.030]", lines[0])
        self.assertIn("@2.56 [точный кэф 2.560]", lines[1])
        self.assertTrue(all(line.endswith("| Расчет для чата телега") for line in lines))
        self.assertTrue(all("Пост Telegram №" not in line and "#90000000" not in line for line in lines))
        self.assertEqual([r["source_message_id"] for r in records], [900000002, 900000003])
        self.assertTrue(all((r.get("training") or {}).get("source") !=
                            "svbet_esports_2026-12-02_reviewed_training_example" for r in records))
        self.assertTrue(all("дата матча:" not in line for line in lines))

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
            self.assertIn("https://t.me/SVBet_Esports/2232 | @1.9 [точный кэф 1.900] | LOSS", lines)
            self.assertIn("https://t.me/SVBet_Esports/2233 | @1.88 [точный кэф 1.877] | LOSS", lines)

    def test_new_svbet_caption_odds_are_extracted_without_review_override(self):
        fixture = json.loads((ROOT / "tests/fixtures/sv_bet_saved_posts_2232_2233.json").read_text())
        post = fixture[0]
        post["source_message_id"] = 900000001
        post["source_message_url"] = "https://t.me/SVBet_Esports/900000001"
        post["saved_message_ids"] = [15499]
        post["text"] = "🔜 LINE 🔜\n\n3) Team A - Team B\nMatch – CS2 - IEM Beijing\nTeam B 1.901 [5 флетов]✅ -5"
        post["attachments"] = []
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            source, output = folder / "saved_posts.json", folder / "rebuilt.jsonl"
            source.write_text(json.dumps([post], ensure_ascii=False), encoding="utf-8")
            summary = _rebuild_synthetic_svbet(source, output)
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


class SVBetCaptionStructureTests(unittest.TestCase):
    def test_multiple_singles_and_unmarked_pick_are_preserved(self):
        result = {}
        _apply_svbet_caption_structure(result, [
            "1) Alpha - Beta\nMoney Line – Match – League\nBeta 1.777 [3 флета]✅ +2.3\n\n"
            "2) Gamma - Delta\nTotal – Regulation Time – League\nOver 2.5 2.050 [3 флета]"
        ])
        self.assertEqual(result["ticket_structure"], "independent_singles")
        self.assertEqual(
            [(leg["event"], leg["market"], leg["market_period"], leg["selection"], leg["odds"],
              leg["reported_status"], leg["status_absence_confirmed"]) for leg in result["legs"]],
            [
                ("Alpha — Beta", "Money Line", "Match", "Beta", "1.777", "WIN", False),
                ("Gamma — Delta", "Total", "Regulation Time", "Over 2.5", "2.050", None, True),
            ],
        )

    def test_explicit_express_keeps_parent_and_ordered_legs(self):
        result = {}
        _apply_svbet_caption_structure(result, [
            "4) Экспресс 2.312 [5 флетов]❌ -5\n"
            "1. Alpha - Beta\nHandicap – Match – League\nBeta +1.5 1.342 ❌\n\n"
            "2. Gamma - Delta\nHandicap – Match – League\nGamma +1.5 1.380✅"
        ])
        self.assertEqual(result["ticket_structure"], "express")
        self.assertEqual((result["total_odds"], result["reported_status"]), ("2.312", "LOSS"))
        self.assertEqual(
            [(leg["event"], leg["selection"], leg["odds"], leg["reported_status"])
             for leg in result["legs"]],
            [("Alpha — Beta", "Beta +1.5", "1.342", "LOSS"),
             ("Gamma — Delta", "Gamma +1.5", "1.380", "WIN")],
        )

    def test_map_and_match_context_infer_handicap_without_private_review_data(self):
        result = {}
        _apply_svbet_caption_structure(result, [
            "1) Alpha - Beta\nMap 2 – CS2 - League\nAlpha -4.5 2.110✅\n\n"
            "2) Gamma - Delta\nMatch – CS2 - League\nDelta +1.5 1.777❌"
        ])
        self.assertEqual(result["ticket_structure"], "independent_singles")
        self.assertEqual(
            [(leg["event"], leg["market"], leg["market_period"], leg["selection"], leg["odds"],
              leg["reported_status"]) for leg in result["legs"]],
            [
                ("Alpha — Beta", "Handicap", "Map 2", "Alpha -4.5", "2.110", "WIN"),
                ("Gamma — Delta", "Handicap", "Match", "Delta +1.5", "1.777", "LOSS"),
            ],
        )
