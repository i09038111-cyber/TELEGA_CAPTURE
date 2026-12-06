"""Synthetic Dodep regression; no private data or Telegram access."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sys
import unittest
from hashlib import sha256

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
try:
    from telega_capture import dodep_reviewed as m
except ModuleNotFoundError:
    import dodep_reviewed as m


def fixture(root, pid=999991, status="WIN", express=False):
    media = root / "media"
    media.mkdir(exist_ok=True)
    payload = f"synthetic-image-{pid}".encode()
    digest = sha256(payload).hexdigest()
    filename = digest + ".jpg"
    (media / filename).write_bytes(payload)
    marker = {"WIN": "✅", "LOSS": "❌", None: "🔄"}[status]
    caption = "Синтетический тест " + marker
    post = {"source_message_id": pid, "source_peer_id": m.PEER, "source_username": "D0DEP_BET",
            "source_date": "2026-01-01T00:00:00+00:00", "text": caption,
            "saved_message_ids": [pid + 1], "attachments": [{"filename": filename, "sha256": digest,
            "mime": "image/jpeg", "ocr_text": "Заголовок без распознанного рынка"}]}
    legs = [{"leg_index": 1, "event": "Команда А — Команда Б", "market": "П1",
             "selection": "П1", "market_details": "П1", "odds": "1.565",
             "reported_status": None if express else status,
             "reported_status_source": None if express or status is None else "single_ticket_status"}]
    if express:
        legs.append({**legs[0], "leg_index": 2, "odds": "1.77", "event": "Команда В — Команда Г"})
    row = {"candidate_only": False, "reviewed": True, "candidate_schema": "dodep_review_candidate_v1",
           "source_chat_id": m.PEER, "source_peer_id": m.PEER, "source_message_id": pid,
           "position_index": 1, "source_post_date": post["source_date"],
           "source_text_sha256": sha256(caption.encode()).hexdigest(), "media_sha256": [digest],
           "media_filename": filename, "audit_sha256": "a" * 64, "channel_rule_profile": "dodep_bet",
           "record_type": "bookmaker_slip", "ticket_number": str(pid + 10000000000),
           "ticket_structure": "express" if express else "single", "total_odds": "1.77" if express else "1.565",
           "reported_status": status, "reported_status_source": "telegram_caption" if status else None,
           "reported_status_marker_raw": marker, "legs": legs,
           "unresolved_source_flags": [] if status else ["TICKET_STATUS_UNCONFIRMED", "CAPTION_MARKER_UNQUALIFIED"]}
    return post, row


class DodepBoundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.post, self.row = fixture(self.root)

    def apply(self, posts=None, examples=None, results=None, strict=True):
        return m.apply_bound_reviews([self.post] if posts is None else posts,
                                     [] if results is None else results,
                                     [self.row] if examples is None else examples,
                                     self.root / "media", require_all=strict)

    def test_recover_missing_and_replace_false_legs(self):
        for results in ([], [{"source_message_id": self.row["source_message_id"], "legs": [{"odds": "9.99"}]}]):
            rows, count = self.apply(results=results)
            self.assertEqual((len(rows), count), (1, 1))
            self.assertEqual(rows[0]["legs"][0]["odds"], "1.565")
            self.assertEqual(rows[0]["reported_status"], "WIN")
            self.assertEqual(rows[0]["source_texts"], [self.post["text"]])

    def test_evidence_mutations_fail_closed(self):
        for key, value in (("source_peer_id", -1), ("source_message_id", 2),
                           ("source_date", "other"), ("text", "edited")):
            with self.subTest(key=key):
                post = deepcopy(self.post); post[key] = value
                with self.assertRaises(ValueError):
                    self.apply(posts=[post])
        for key, value in (("sha256", "0" * 64), ("filename", "../bad.jpg"), ("mime", "text/plain")):
            with self.subTest(key=key):
                post = deepcopy(self.post); post["attachments"][0][key] = value
                with self.assertRaises(ValueError):
                    self.apply(posts=[post])
        (self.root / "media" / self.row["media_filename"]).write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            self.apply()

    def test_invalid_examples_and_duplicate_source(self):
        mutations = {"reviewed": False, "candidate_only": True, "position_index": 2,
                     "total_odds": 1.565, "source_peer_id": -1, "ticket_structure": "express",
                     "reported_status": "REFUND", "reported_status_marker_raw": "🔄"}
        for key, value in mutations.items():
            with self.subTest(key=key):
                row = deepcopy(self.row); row[key] = value
                with self.assertRaises(ValueError):
                    self.apply(examples=[row])
        for posts, examples in (([self.post, self.post], [self.row]), ([self.post], [self.row, self.row]),
                                ([], [self.row]), ([self.post], [])):
            with self.assertRaises(ValueError):
                self.apply(posts=posts, examples=examples)

    def test_unknown_status_and_exact_settled_total(self):
        post, row = fixture(self.root, 999992, None, express=True)
        out, count = self.apply(posts=[post], examples=[row])
        self.assertEqual(out[0]["total_odds"], "1.77")  # NOT the product
        self.assertIsNone(out[0]["reported_status"])
        self.assertTrue(all(l["reported_status"] is None for l in out[0]["legs"]))
        self.assertTrue(out[0]["review_needed"])
        self.assertIn("Расчет для чата телега", m.render_bound_txt(out))

    def test_ticket_collision_and_unseen_post(self):
        post, row = fixture(self.root, 999993)
        row["ticket_number"] = self.row["ticket_number"]
        with self.assertRaises(ValueError):
            self.apply(posts=[self.post, post], examples=[self.row, row])
        out, count = self.apply(posts=[post], strict=False)
        self.assertEqual((out, count), ([], 0))
        cov = m.coverage([post["source_message_id"]], [], out)
        self.assertEqual(cov[0]["state"], "UNRESOLVED_NOT_EXPORTED")

    def test_source_uncertainty_and_display(self):
        row = deepcopy(self.row)
        row["ticket_number"] = None
        row["unresolved_source_flags"] = ["TICKET_NUMBER_NOT_VISIBLE", "GROUP_SECOND_TICKET_NOT_VISIBLE"]
        out, _ = self.apply(examples=[row])
        self.assertIsNone(out[0]["ticket_number"])
        self.assertEqual(out[0]["review_needed_fields"], ["additional_coupon", "ticket_number"])
        self.assertEqual(m.display_price("1.565"), "1.57 (точный: 1.565)")
        self.assertEqual(m.display_price("2.070"), "2.07")

    def test_coverage_reports_exclusions_and_duplicate_links(self):
        results = [{"source_message_id": 1, "legs": [], "record_type": "unknown"},
                   {"source_message_id": 2, "legs": [], "exclude_from_bet_output": True},
                   {"source_message_id": 3, "legs": [{}], "duplicate_source_message_ids": [4]}]
        coverage = m.coverage([1, 2, 3, 4], results, [results[2]])
        self.assertEqual([r["state"] for r in coverage], ["UNRESOLVED_NOT_EXPORTED",
                         "UNRESOLVED_NOT_EXPORTED", "EXPORTED", "LINKED_DUPLICATE"])
        self.assertTrue(coverage[1]["parser_candidates"][0]["excluded"])


class DodepRebuildIntegrationTests(unittest.TestCase):
    def test_rebuild_uses_bound_review_before_export_filter(self):
        from rebuild_saved_posts import rebuild
        with TemporaryDirectory() as directory:
            root = Path(directory)
            p, row = fixture(root, status=None, express=True)
            inp, examples, out = root / "saved_posts.json", root / "examples.jsonl", root / "result.jsonl"
            inp.write_text(json.dumps([p], ensure_ascii=False), encoding="utf-8")
            examples.write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
            stats = rebuild(inp, out, None, None, "-1003975677988", dodep_reviewed_path=examples)
            records = [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(stats["dodep_bound_records_applied"], 1)
            self.assertEqual(len(records), 1)
            self.assertEqual(len(records[0]["legs"]), 2)
            self.assertEqual(records[0]["total_odds"], "1.77")
            self.assertIsNone(records[0]["reported_status"])
            self.assertIn("Расчет для чата телега", (root / "DODEP_BET_REVIEW.txt").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((root / "DODEP_COVERAGE.jsonl").read_text())["state"], "EXPORTED")
            p["text"] += " edited"
            inp.write_text(json.dumps([p], ensure_ascii=False), encoding="utf-8")
            before = out.read_bytes()
            with self.assertRaises(ValueError):
                rebuild(inp, out, None, None, "-1003975677988", dodep_reviewed_path=examples)
            self.assertEqual(out.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
