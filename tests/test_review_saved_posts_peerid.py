import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

from review_saved_posts_peerid import ensure_incremental_output_safe, post_signature


class ReviewSavedPostsPeerIdSafetyTests(unittest.TestCase):
    def test_post_signature_collapses_whitespace(self):
        self.assertEqual(
            post_signature({"text": "First\n\t second  post"}),
            post_signature({"text": "First second post"}),
        )

    def test_incremental_collection_refuses_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            existing = output / "saved_posts.json"
            existing.write_text('[{"preserve": true}]', encoding="utf-8")
            with self.assertRaisesRegex(FileExistsError, "укажи пустую папку"):
                ensure_incremental_output_safe(output, incremental=True)
            self.assertEqual(existing.read_text(encoding="utf-8"), '[{"preserve": true}]')

    def test_incremental_collection_accepts_empty_output(self):
        with tempfile.TemporaryDirectory() as temp:
            ensure_incremental_output_safe(Path(temp), incremental=True)

    def test_full_collection_keeps_existing_output_behavior(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            (output / "saved_posts.json").write_text("[]", encoding="utf-8")
            ensure_incremental_output_safe(output, incremental=False)


if __name__ == "__main__":
    unittest.main()
