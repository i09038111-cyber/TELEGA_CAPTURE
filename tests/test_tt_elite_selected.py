"""TT Elite: selected-cell provenance and conservative regression."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))
from rebuild_saved_posts import rebuild, read_jsonl
from telega_capture.tt_elite_selected import METHOD, selected_price_crop, selected_odds
from PIL import Image, ImageDraw


class TTEliteSelectedTests(unittest.TestCase):
    def board(self, directory, count=1, light=False):
        img = Image.new("RGB", (700, 800), "white" if light else "#212225")
        draw = ImageDraw.Draw(img)
        for i in range(count):
            draw.rounded_rectangle((24+i*340, 650, 310+i*340, 720),
                                   radius=8, fill="#f5f5f5")
            draw.text((240+i*340, 675), "1.85", fill="black")
        path = Path(directory) / "board.png"
        img.save(path)
        return path

    def test_unique_cell_and_exact_numeric_ocr(self):
        with TemporaryDirectory() as directory:
            p = self.board(directory)
            self.assertIsNotNone(selected_price_crop(p))
            with patch("telega_capture.tt_elite_selected.subprocess.run",
                       return_value=SimpleNamespace(returncode=0, stdout="1.850\n")):
                self.assertEqual(selected_odds(p, "tesseract", "eng"), "1.850")

    def test_ambiguous_missing_and_light_board_rejected(self):
        with TemporaryDirectory() as directory:
            for count, light in [(0, False), (2, False), (1, True)]:
                with self.subTest(count=count, light=light):
                    p = self.board(directory, count, light)
                    self.assertIsNone(selected_price_crop(p))
                    with patch("telega_capture.tt_elite_selected.subprocess.run") as run:
                        self.assertIsNone(selected_odds(p, "tesseract", "eng"))
                        run.assert_not_called()

    def test_partial_or_multiple_numbers_rejected(self):
        with TemporaryDirectory() as directory:
            p = self.board(directory)
            for raw in ["7", ".", "1.85 1.82", "1.0", "76.5\n1.85"]:
                with self.subTest(raw=raw):
                    with patch("telega_capture.tt_elite_selected.subprocess.run",
                               return_value=SimpleNamespace(returncode=0, stdout=raw)):
                        self.assertIsNone(selected_odds(p, "tesseract", "eng"))

    def parse(self, posts):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            inp, out = root / "saved_posts.json", root / "rebuilt.jsonl"
            inp.write_text(json.dumps(posts, ensure_ascii=False), encoding="utf-8")
            rebuild(inp, out, None, None, "@tt_eliteseries", root / "missing.json")
            return read_jsonl(out)

    def post(self, i=99991, digest="a"*64, status="✅", highlighted=None,
             method=None):
        a = {"sha256": digest, "mime": "image/jpeg",
             "ocr_text": "Победа в матче\nИгрок А — Игрок Б\nП2 1.82\nКф 1.82",
             "highlighted_odds": highlighted}
        if method:
            a["highlighted_odds_method"] = method
        return {"source_message_id": i, "source_username": "tt_eliteseries",
                "source_date": "2026-11-30T12:00:00+00:00",
                "text": status, "attachments": [a]}

    def test_generic_and_stale_selected_odds_are_not_accepted(self):
        rows = self.parse([self.post(), self.post(99992, highlighted="1.82")])
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIsNone(row["legs"][0]["odds"])
            self.assertTrue(row["review_needed"])
            self.assertEqual(row["reported_status"], "WIN")

    def test_versioned_selection_only(self):
        row = self.parse([self.post(highlighted="1.85", method=METHOD)])[0]
        self.assertEqual(row["legs"][0]["odds"], "1.85")
        self.assertEqual(row["legs"][0]["evidence"]["odds"]["source"],
                         "tt_elite_selected_market_cell")

    def test_version_marker_does_not_authorize_invalid_or_multiple_images(self):
        for value in ("1.0", "7", "NaN", "1.85 1.82"):
            with self.subTest(value=value):
                row = self.parse([self.post(highlighted=value, method=METHOD)])[0]
                self.assertIsNone(row["legs"][0]["odds"])
                self.assertTrue(row["review_needed"])
        post = self.post(highlighted="1.85", method=METHOD)
        post["attachments"].append({**post["attachments"][0], "sha256": "b"*64})
        row = self.parse([post])[0]
        self.assertIsNone(row["legs"][0]["odds"])
        self.assertTrue(row["review_needed"])

    def test_reviewed_examples_exact_hash_and_odds(self):
        examples = []
        for name in ("tt_elite_analytics_2026-11-01_2026-11-09.jsonl",
                     "tt_elite_analytics_2026-11-12_2026-11-30.jsonl"):
            examples.extend(read_jsonl(ROOT / "training-examples" / name))
        self.assertEqual(len(examples), 42)
        posts = [self.post(x["source_message_id"], x["media_sha256"][0],
                           x["raw_status_markers"], highlighted="1.01", method=METHOD)
                 for x in examples]
        rows = {x["source_message_id"]: x for x in self.parse(posts)}
        self.assertEqual(len(rows), 42)
        for example in examples:
            row = rows[example["source_message_id"]]
            leg = row["legs"][0]
            self.assertEqual(leg["odds"], example["legs"][0]["odds"])
            self.assertEqual(row["reported_status"], example["reported_status"])
            self.assertFalse(row["review_needed"])
            self.assertEqual(leg["evidence"]["odds"]["media_sha"], example["media_sha256"][0])
            self.assertEqual(leg["evidence"]["odds"]["source"], "reviewed_channel_training_example")
        row = self.parse([self.post(examples[-1]["source_message_id"], "f"*64)])[0]
        self.assertIsNone(row["legs"][0]["odds"])
        self.assertTrue(row["review_needed"])

    def test_ocr_markers_do_not_set_caption_status(self):
        post = self.post(status="")
        post["attachments"][0]["ocr_text"] += "\n✅"
        row = self.parse([post])[0]
        self.assertNotEqual(row["reported_status"], "WIN")


if __name__ == "__main__":
    unittest.main()
