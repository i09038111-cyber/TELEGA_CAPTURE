from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest import mock

from telethon import types

import rebuild_saved_posts
import review_saved_posts


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "kflg_saved_posts_2026-11-21.json"
EXPECTED = {
    1325: ("1.90", "WIN", "✅"),
    1326: ("2.23", "REFUND", "🔄"),
    1327: ("1.70", "LOSS", "❌"),
    1328: ("1.77", "WIN", "✅"),
    1329: ("1.86", "REFUND", "🔄"),
    1330: ("1.78", "WIN", "✅"),
    1331: ("1.71", "REFUND", "🔄"),
    1332: ("1.80", "WIN", "✅"),
    1333: ("1.93", "LOSS", "❌"),
    1334: ("2.29", "LOSS", "❌"),
    1335: ("1.74", "LOSS", "❌"),
}


class KflgReviewRegressionTests(unittest.TestCase):
    def test_eleven_reviewed_singles_odds_statuses_links_and_export(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            posts_path = root / "saved_posts.json"
            output = root / "recheck" / "rebuilt_trained.jsonl"
            posts_path.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

            summary = rebuild_saved_posts.rebuild(
                posts_path, output, None, None, "@kefolog"
            )
            self.assertEqual(summary["reviewed_training_records_applied"], 11)

            records = [
                json.loads(line)
                for line in output.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(records), 11)
            by_id = {record["source_message_id"]: record for record in records}
            self.assertEqual(set(by_id), set(EXPECTED))
            for message_id, (odds, status, marker) in EXPECTED.items():
                record = by_id[message_id]
                self.assertEqual(record["ticket_structure"], "single")
                self.assertEqual(len(record["legs"]), 1)
                self.assertEqual(record["legs"][0]["odds"], odds)
                self.assertEqual(record["legs"][0]["reported_status"], status)
                self.assertEqual(record["legs"][0]["reported_status_marker"], marker)
                self.assertFalse(record["review_needed"])
                self.assertEqual(
                    record["source_message_url"],
                    f"https://t.me/kefolog/{message_id}",
                )

            export = output.with_name("KFLG_KEFOLOGY_STATUS_ODDS.txt").read_text(
                encoding="utf-8"
            )
            export_lines = [line for line in export.splitlines() if line.strip()]
            self.assertEqual(len(export_lines), 11)
            self.assertTrue(all("https://t.me/kefolog/" in line for line in export_lines))
            self.assertTrue(all("| @" in line for line in export_lines))
            self.assertNotIn("флэт", export.casefold())
            self.assertNotIn("0.5", export)
            self.assertNotIn("+0.4", export)

    def test_unprefixed_flat_caption_coefficient_is_parsed(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            posts_path = root / "saved_posts.json"
            output = root / "result.jsonl"
            post = {
                "key": "untrained-kflg-post",
                "source_username": "c/2221674905",
                "source_name": "KFLG | Кэфология",
                "saved_message_ids": [19001],
                "source_message_id": 19001,
                "source_date": "2026-11-21T00:00:00+00:00",
                "date": "2026-11-21T00:00:00+00:00",
                "text": "⚽️ 0.5 флэта. 1.93\n\n❌ -0.5 фл.",
                "attachments": [],
            }
            posts_path.write_text(json.dumps([post], ensure_ascii=False), encoding="utf-8")

            rebuild_saved_posts.rebuild(posts_path, output, None, None, "@kefolog")

            record = json.loads(output.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(record["legs"][0]["odds"], "1.93")
            self.assertEqual(record["legs"][0]["reported_status"], "LOSS")
            self.assertFalse(record["review_needed"])

    def test_collection_filters_saved_forwards_by_peer_id_without_resolving_channel(self):
        message = SimpleNamespace(
            id=19002,
            fwd_from=SimpleNamespace(
                from_id=types.PeerChannel(channel_id=2221674905),
                channel_post=1334,
                from_name=None,
                date=datetime(2026, 11, 21, tzinfo=timezone.utc),
            ),
            saved_peer_id=None,
            saved_from_peer=None,
            saved_from_msg_id=None,
            post_author=None,
            grouped_id=None,
            message="⚽️ 0.5 флэта. 2.29\n\n❌ -0.5 фл.",
            date=datetime(2026, 11, 21, tzinfo=timezone.utc),
            media=None,
        )

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def connect(self):
                return None

            async def is_user_authorized(self):
                return True

            async def iter_messages(self, peer, reverse=False):
                self.peer = peer
                self.reverse = reverse
                yield message

            async def disconnect(self):
                return None

        with TemporaryDirectory() as temporary:
            output = Path(temporary) / "review"
            env = {"TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": "test"}
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(
                    review_saved_posts.Config,
                    "read",
                    return_value=SimpleNamespace(session=Path("unused-session")),
                ),
                mock.patch.object(review_saved_posts, "TelegramClient", FakeClient),
                mock.patch.object(
                    review_saved_posts,
                    "resolve_source",
                    side_effect=AssertionError("KFLG should not resolve the source channel"),
                ),
            ):
                records, _ = asyncio.run(
                    review_saved_posts.collect(Path("unused-config.json"), output, "@kefolog")
                )

        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["source_message_id"], 1334)
        self.assertEqual(records[0]["source_username"], "kefolog")
        self.assertEqual(records[0]["source_name"], "KFLG | Кэфология")


if __name__ == "__main__":
    unittest.main()
