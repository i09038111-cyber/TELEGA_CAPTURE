"""Regressions for @masterdraw's position-based express OCR and export."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from rebuild_saved_posts import rebuild
from telega_capture.masterdraw import caption_coupon_number, read_coupon_prices


OCR = """Ничья (осн. время)
Матч Альфа - Команда Бета X
Сегодня в 16:00

Ничья (осн. время)
Команда Гамма - Команда Дельта
Сегодня в 18:15

Ничья (осн. время)
Команда Эта - Команда Тета
Сегодня в 17:00

5.55
5.20
5.75
42.60 1
"""
EVENTS = [
    "Матч Альфа - Команда Бета",
    "Команда Гамма - Команда Дельта",
    "Команда Эта - Команда Тета",
]
PRICES = ["3.55", "3.20", "3.75"]
CAPTION = "1️⃣🅾️1️⃣\n\nБерем ординарами и экспрессом.\n\n❌✅❌"
DIGEST = "a" * 64


class MasterdrawTests(unittest.TestCase):
    def run_case(self, ocr=OCR, prices=None, alt=None, caption=CAPTION, source="@masterdraw"):
        attachment = {
            "filename": "coupon.jpg", "sha256": DIGEST, "mime": "image/jpeg",
            "ocr_text": ocr, "ocr_alternates": [{"text": alt or ocr}],
        }
        post = {"source_message_id": 341, "text": caption, "attachments": [attachment]}
        with TemporaryDirectory() as tmp, patch(
            "telega_capture.masterdraw.read_coupon_prices", return_value=prices or ([], None)
        ) as reader:
            path = Path(tmp)
            inputs = path / "saved_posts.json"
            inputs.write_text(json.dumps([post], ensure_ascii=False), encoding="utf-8")
            output = path / "output" / "rebuilt.jsonl"
            summary = rebuild(inputs, output, None, None, source)
            if source == "@masterdraw":
                reader.assert_called_once_with(path / "media" / "coupon.jpg", DIGEST)
            else:
                reader.assert_not_called()
            rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
            export = output.with_name("MASTERDRAW_PICKS.txt")
            return summary, rows[0], export.read_text(encoding="utf-8") if export.exists() else ""

    def test_future_post_has_three_ordered_games_and_two_kinds_of_prices(self):
        summary, coupon, export = self.run_case(prices=(PRICES, "42.60"))
        self.assertEqual(coupon["source_message_id"], 341)
        self.assertEqual(coupon["coupon_number"], "101")
        self.assertEqual(coupon["ticket_id"], "masterdraw-341")
        self.assertEqual(coupon["source_message_url"], "https://t.me/masterdraw/341")
        self.assertEqual(coupon["total_odds"], "42.60")
        self.assertIsNone(coupon["reported_status"])
        for legs in (coupon["legs"], coupon["express_leg_singles"]):
            self.assertEqual([leg["event"] for leg in legs], EVENTS)
            self.assertEqual([leg["odds"] for leg in legs], PRICES)
            self.assertEqual([leg["reported_status"] for leg in legs], ["LOSS", "WIN", "LOSS"])
        self.assertEqual(summary["bet_records"], 4)
        self.assertEqual(summary["missing_or_ambiguous_fields"], 0)
        self.assertIn("Купон №101 | Пост Telegram №341 | Экспресс | @42.6 [точный кэф 42.60]", export)

    def test_missing_image_prices_are_kept_for_review_and_in_export(self):
        summary, coupon, export = self.run_case()
        self.assertIsNone(coupon["total_odds"])
        self.assertEqual([leg["odds"] for leg in coupon["legs"]], [None] * 3)
        self.assertEqual(summary["records_needing_review"], 1)
        self.assertEqual(summary["missing_or_ambiguous_fields"], 4)
        self.assertIn("| @кэф не указан | LOSS | " + EVENTS[0], export)

    def test_inconsistent_price_product_keeps_footer_and_marks_odds(self):
        summary, coupon, _ = self.run_case(prices=(["5.55", *PRICES[1:]], "42.60"))
        self.assertEqual(coupon["total_odds"], "42.60")
        self.assertEqual([leg["odds"] for leg in coupon["legs"]], [None] * 3)
        self.assertEqual(summary["coefficient_discrepancies"], 1)
        self.assertEqual(summary["records_needing_review"], 1)

    def test_disagreeing_match_order_preserves_uncertainty_and_blocks_status_alignment(self):
        alternate = OCR.replace(EVENTS[1], EVENTS[2])
        summary, coupon, _ = self.run_case(prices=(PRICES, "42.60"), alt=alternate)
        self.assertEqual([leg["reported_status"] for leg in coupon["legs"]], [None] * 3)
        self.assertIn("status_alignment", coupon["review_needed_fields"])
        self.assertEqual(summary["records_needing_review"], 1)

    def test_explicit_parent_marker_can_be_exported(self):
        _, coupon, export = self.run_case(prices=(PRICES, "42.60"), caption=CAPTION + "\nЭкспресс: ❌")
        self.assertEqual(coupon["reported_status"], "LOSS")
        self.assertIn("Экспресс | @42.6 [точный кэф 42.60] | LOSS", export)

    def test_other_channel_with_shared_profile_does_not_use_this_layout(self):
        _, record, _ = self.run_case(prices=(PRICES, "42.60"), source="@drawxmaster")
        self.assertIsNone(record.get("total_odds"))
        self.assertNotIn("coupon_number", record)

    def test_coupon_number_requires_explicit_caption_evidence(self):
        self.assertEqual(caption_coupon_number(["1️⃣🅾️🅾️", "Купон №100", "3️⃣ матча"]), {"100"})
        self.assertEqual(caption_coupon_number(["Купон №101", "1️⃣🅾️2️⃣"]), {"101", "102"})

    def test_image_reader_separates_blue_footer_and_dark_rows(self):
        from PIL import Image, ImageDraw

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "coupon.png"
            with Image.new("RGB", (500, 400), "white") as image:
                draw = ImageDraw.Draw(image)
                for y in (30, 130, 230):
                    draw.rectangle((400, y, 430, y + 15), fill=(12, 21, 57))
                draw.rectangle((400, 330, 430, 345), fill=(14, 63, 186))
                draw.rectangle((400, 280, 430, 295), fill=(25, 120, 15))
                image.save(path)
            digest = sha256(path.read_bytes()).hexdigest()
            with patch("telega_capture.masterdraw.shutil.which", return_value="tesseract"), patch(
                "telega_capture.masterdraw._read_price", side_effect=[*PRICES, "42.60"]
            ) as read:
                self.assertEqual(read_coupon_prices(path, digest), (PRICES, "42.60"))
                self.assertEqual([call.args[1] for call in read.call_args_list],
                                 [(30, 45), (130, 145), (230, 245), (330, 345)])
                self.assertEqual(read_coupon_prices(path, DIGEST), ([], None))
