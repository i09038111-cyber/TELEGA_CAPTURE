"""Goodzon regression checks through the saved-post rebuild entry point."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import read_jsonl, rebuild
from telega_capture.goodzon import ImagePriceReader
from review_saved_posts import saved_post_link


class GoodzonTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "rebuilt.jsonl"

    def rebuild(self, posts, corrections=None, source="Goodzon Bet"):
        inputs = self.root / "saved_posts.json"
        inputs.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
        summary = rebuild(inputs, self.output, None, corrections, source)
        return (summary, read_jsonl(self.output),
                read_jsonl(self.root / "GOODZON_BET_REPORTS.jsonl"),
                (self.root / "GOODZON_BET_PICKS.txt").read_text(encoding="utf-8"))

    def test_verified_sample_and_private_links(self):
        examples = {
            record["source_message_id"]: record for record in read_jsonl(
                ROOT / "training-examples" / "goodzonbet_2026-11-20.jsonl"
            )
        }
        captions = {
            33: "🎾 Талия Гибсон - Александра Олийникова\nСтавка - тотал матча меньше 19.5 геймов за 1.90",
            56: "Алис Тубелло — Марина Бассольс-Рибера\nПрогноз: ТБ 20,5",
            140: "🇺🇦 Элина Свитолина — Каролина Мухова 🇨🇿\n📌 Прогноз: П2\n💰 Коэффициент: 1.719",
            1292: "✅ 0-6",
            1294: "7:5, 6:4 — уверенная победа в двух сетах✅💰\nСтавка прошла.",
        }
        posts = []
        prices = {}
        (self.root / "media").mkdir()
        for id_, row in examples.items():
            sha = row["media_sha256"][0]
            filename = sha + ".jpg"
            prices[filename] = (row["odds"], row.get("odds_source"))
            (self.root / "media" / filename).touch()
            posts.append({"source_message_id": id_, "source_username": "c/3266699676",
                          "text": captions[id_], "attachments": [
                              {"sha256": sha, "filename": filename, "mime": "image/jpeg"}
                          ]})
        with patch("telega_capture.goodzon.shutil.which", return_value="tesseract"),              patch("telega_capture.goodzon.subprocess.run"),              patch("telega_capture.goodzon.goodzon_image_price",
                   side_effect=lambda path, *_: prices[path.name]):
            summary, bets, reports, txt = self.rebuild(posts, source="c/3266699676")
        self.assertEqual(summary["bet_records"], 4)
        self.assertEqual(summary["records_needing_review"], 0)
        self.assertEqual(summary["unmatched_outcome_updates"], 1)
        self.assertEqual(summary["coefficient_discrepancies"], 1)
        for bet in bets:
            id_ = bet["source_message_id"]
            expected = examples[id_]
            leg = bet["legs"][0]
            self.assertEqual(leg["odds"], expected["odds"])
            self.assertEqual(leg["reported_status"], expected["reported_status"])
            if not leg["reported_status"]:
                self.assertEqual((leg["event"], leg["selection"]),
                                 (expected["event"], expected["selection"]))
            self.assertEqual(bet["source_message_url"], f"https://t.me/c/3266699676/{id_}")
        self.assertEqual(reports[0]["source_message_id"], 1294)
        self.assertEqual(reports[0]["link_status"], "unmatched")
        self.assertNotIn("1294", txt)
        self.assertIn("/1292 | @1.65 | WIN", txt)
        self.assertEqual(saved_post_link("Goodzon Bet", "Goodzon Bet", 33),
                         "https://t.me/c/3266699676/33")

    def test_saved_highlighted_odds_survive_image_reread_miss(self):
        media_dir = self.root / "media"
        media_dir.mkdir()
        filename = "selected.jpg"
        (media_dir / filename).touch()
        reader = ImagePriceReader(media_dir)
        reader.executable = "tesseract"
        with patch("telega_capture.goodzon.goodzon_image_price",
                   return_value=(None, "goodzon_multiple_selected_cells")):
            prices, ambiguous = reader.read([{
                "media_sha": "saved-highlight",
                "filename": filename,
                "highlighted_odds": "1.65",
            }], "✅ 0-6")
        self.assertFalse(ambiguous)
        self.assertEqual(prices[0][0], "1.65")
        self.assertEqual(prices[0][1]["source"], "goodzon_archived_selected_cell")

    def test_reports_link_by_private_reference_or_unique_pick(self):
        posts = [
            {"source_message_id": 1, "text": "Альфа — Бета\nПрогноз: П1\nКф: 1.90"},
            {"source_message_id": 2, "text": "Гамма — Дельта\nПрогноз: ТБ 20,5\nКф: 1.79"},
            {"source_message_id": 3, "text": "Отчёт ✅\nГамма — Дельта\nСтавка: ТБ 20.5"},
            {"source_message_id": 4, "text": "Ставка не прошла",
             "source_links": ["https://t.me/c/3266699676/1"]},
            {"source_message_id": 5, "text": "Отчёт ✅ https://t.me/c/777/1"},
        ]
        summary, bets, reports, txt = self.rebuild(posts)
        self.assertEqual(summary["linked_outcome_updates"], 2)
        self.assertEqual(summary["unmatched_outcome_updates"], 1)
        self.assertEqual([bet["reported_status"] for bet in bets], ["LOSS", "WIN"])
        self.assertEqual([report["link_status"] for report in reports], ["linked", "linked", "unmatched"])
        self.assertIn("/1 | @1.9 [точный кэф 1.90] | LOSS", txt)

    def test_ambiguous_reports_do_not_settle_picks(self):
        posts = [
            {"source_message_id": 1, "text": "Альфа — Бета\nПрогноз: П1\nКф: 1.90"},
            {"source_message_id": 2, "text": "Альфа — Бета\nПрогноз: П1\nКф: 1.79"},
            {"source_message_id": 3, "text": "Отчёт ✅\nАльфа — Бета\nСтавка: П1"},
            {"source_message_id": 4, "text": "Отчёт ✅ https://t.me/c/3266699676/1"},
            {"source_message_id": 5, "text": "Отчёт ❌ https://t.me/c/3266699676/1"},
        ]
        summary, bets, reports, _ = self.rebuild(posts)
        self.assertEqual(summary["linked_outcome_updates"], 0)
        self.assertEqual(summary["unmatched_outcome_updates"], 3)
        self.assertTrue(all(bet["reported_status"] is None for bet in bets))
        self.assertTrue(all(report["link_status"] == "unmatched" for report in reports))

    def test_old_cached_odds_and_reviewed_corrections(self):
        posts = [
            {"source_message_id": 1185, "text": "✅", "attachments": [
                {"sha256": "cached-test", "highlighted_odds": "2.85"}
            ]},
            {"source_message_id": 1186, "text": "❌", "attachments": [
                {"sha256": "cached-test2", "highlighted_odds": "1.80"}
            ]},
            {"source_message_id": 1187, "text": "✅ 0-6", "attachments": [
                {"sha256": "unreadable", "ocr_text": "Фора (-1.5) 1.38\nФора (+1.5) 2.10"}
            ]},
        ]
        summary, bets, _, _ = self.rebuild(
            posts, ROOT / "reviewed-corrections" / "goodzonbet_1185.jsonl"
        )
        self.assertEqual([bet["legs"][0]["odds"] for bet in bets], ["1.73", "1.80", None])
        self.assertEqual([bet["reported_status"] for bet in bets], ["WIN", "LOSS", "WIN"])
        self.assertEqual(summary["records_needing_review"], 1)
