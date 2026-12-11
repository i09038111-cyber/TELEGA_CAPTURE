from contextlib import redirect_stderr
from io import StringIO
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telethon.tl.types import PeerChannel, PeerUser

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import review_saved_posts_peerid as reviewer
from review_saved_posts_peerid import ensure_incremental_output_safe, post_signature


class ReviewSavedPostsPeerIdSafetyTests(unittest.TestCase):
    def test_cli_blocks_excluded_source_before_collecting_or_writing(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "output"
            for mode in ("--collect-only", "--serve-only"):
                with (
                    self.subTest(mode=mode),
                    patch.object(sys, "argv", ["review_saved_posts_peerid.py", "--source", "@vpliuse",
                                               "--output", str(output), mode]),
                    patch.object(reviewer.os, "umask"),
                    patch.object(reviewer, "collect", side_effect=AssertionError("Collected")) as collect,
                    patch.object(reviewer, "refresh_profile_image_odds",
                                 side_effect=AssertionError("Read review output")) as refresh,
                    redirect_stderr(StringIO()) as stderr,
                ):
                    with self.assertRaises(SystemExit) as raised:
                        reviewer.main()
                    self.assertEqual(raised.exception.code, 2)
                    self.assertIn("Channel is excluded", stderr.getvalue())
                    collect.assert_not_called()
                    refresh.assert_not_called()
                    self.assertFalse(output.exists())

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


from legacy_online_fixture import legacy_module

legacy_reviewer = legacy_module("reviewer")


class VerifiedSavedPostsTests(unittest.IsolatedAsyncioTestCase):
    peer = -1001711631706

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.output = root / "output"
        self.config = root / "config.json"
        self.config.write_text('{"sources": ["@legacy"]}', encoding="utf-8")
        self.messages = []
        self.client = SimpleNamespace(
            connect=AsyncMock(), disconnect=AsyncMock(),
            is_user_authorized=AsyncMock(return_value=True),
            get_me=AsyncMock(return_value=SimpleNamespace(id=42)),
            get_entity=AsyncMock(return_value=PeerChannel(1711631706)),
            download_media=AsyncMock(),
            iter_messages=Mock(side_effect=self.iter_messages),
        )
        self.enterContext(patch.dict(os.environ, TELEGRAM_API_ID="1", TELEGRAM_API_HASH="test"))
        self.enterContext(patch.object(legacy_reviewer, "TelegramClient", return_value=self.client))

    async def iter_messages(self, chat, *, reverse):
        for message in self.messages:
            yield message

    def message(self, msg_id, original=None, saved=None, *, forwarded=True):
        fwd = SimpleNamespace(from_id=original, from_name="Ameneli Bets", date=None)
        return SimpleNamespace(
            id=msg_id, fwd_from=fwd if forwarded else None, saved_peer_id=saved,
            media=None, message=f"post {msg_id}", date=None,
        )

    async def test_numeric_peer_has_priority_over_label_and_raw_rule(self):
        for name, raw in (("Ameneli Bets", 1711631706), ("Фактор", 2282158065)):
            with self.subTest(source=name):
                self.client.get_entity.reset_mock()
                self.client.get_entity.return_value = PeerChannel(raw)
                peer = -(10**12 + raw)
                self.messages = [self.message(1, PeerChannel(raw))]
                records, _ = await legacy_reviewer.collect(
                    self.config, self.output / str(raw), name,
                    expected_peer_id=peer, expected_account_id=42,
                )
                self.client.get_entity.assert_awaited_once_with(peer)
                self.assertEqual(records[0]["source_peer_id"], peer)

    async def test_excluded_source_never_reads_config_creates_client_connects_or_writes(self):
        for source, peer in (
            ("@vpliuse", None),
            ("Вплюсе", None),
            ("-1001142024883", None),
            ("https://t.me/vpliuse", None),
            ("Ameneli Bets", -1001142024883),
            ("@in_the_plus_forecasts", None),
        ):
            with self.subTest(source=source, peer=peer), patch.object(legacy_reviewer.Config, "read") as read:
                with self.assertRaisesRegex(RuntimeError, "Channel is excluded"):
                    await legacy_reviewer.collect(self.config, self.output, source, expected_peer_id=peer)
                read.assert_not_called()
                legacy_reviewer.TelegramClient.assert_not_called()
                self.client.connect.assert_not_called()
                self.client.iter_messages.assert_not_called()
                self.assertFalse(self.output.exists())

    async def test_excluded_peer_discovered_during_resolution_is_never_collected(self):
        self.client.get_entity.return_value = PeerChannel(1142024883)
        with self.assertRaisesRegex(RuntimeError, "Channel is excluded"):
            await legacy_reviewer.collect(self.config, self.output, "https://t.me/+opaque-invite")
        self.client.iter_messages.assert_not_called()
        self.client.download_media.assert_not_called()
        self.client.disconnect.assert_awaited_once()
        self.assertFalse(self.output.exists())

    async def test_rejects_wrong_account_and_same_name_wrong_peer_before_read(self):
        self.client.get_me.return_value.id = 43
        with self.assertRaisesRegex(RuntimeError, "аккаунту"):
            await legacy_reviewer.collect(self.config, self.output, "Ameneli Bets",
                                   expected_peer_id=self.peer, expected_account_id=42)
        self.client.get_entity.assert_not_called()
        self.client.get_me.return_value.id = 42
        self.client.get_entity.return_value = SimpleNamespace(title="Ameneli Bets")
        with patch.object(legacy_reviewer.utils, "get_peer_id", return_value=self.peer - 1):
            with self.assertRaisesRegex(RuntimeError, "другим peer ID"):
                await legacy_reviewer.collect(self.config, self.output, "Ameneli Bets",
                                       expected_peer_id=self.peer, expected_account_id=42)
        self.client.iter_messages.assert_not_called()

    async def test_retains_unknown_and_conflicting_peers_separately_without_attribution(self):
        self.messages = [
            self.message(1, PeerChannel(1711631706)),
            self.message(2),
            self.message(3, PeerChannel(99)),
            self.message(4, PeerChannel(1711631706), PeerChannel(99)),
            self.message(5, PeerChannel(100)),
            self.message(6, saved=PeerUser(42), forwarded=False),
            self.message(7, saved=PeerUser(42)),
            self.message(8, saved=PeerUser(2666000)),
        ]
        self.messages[1].media = object()
        records, _ = await legacy_reviewer.collect(
            self.config, self.output, "Ameneli Bets",
            expected_peer_id=self.peer, expected_account_id=42,
            review_account_peer_ids=(self.peer, -(10**12 + 100)),
        )
        self.assertEqual([r["saved_message_ids"] for r in records], [[1]])
        review = json.loads((self.output / "review_required.json").read_text())
        self.assertEqual([r["saved_message_id"] for r in review], [2, 4, 7, 8])
        self.assertEqual([r["review_reason"] for r in review],
                         ["unknown_peer", "conflicting_peers", "unknown_peer", "unknown_peer"])
        self.assertEqual(review[0]["text"], "post 2")
        self.assertTrue(review[0]["has_media"])
        self.assertTrue(all(r["attachments"] == [] for r in review))
        self.client.download_media.assert_not_called()
        self.assertTrue(all("source_peer_id" not in r and "capture_source_peer_id" not in r for r in review))

    async def test_only_confirmed_in_scope_attachments_are_downloaded(self):
        approved = PeerChannel(1711631706)
        vip5 = PeerChannel(3918604784)
        parovoz = PeerChannel(2005850194)
        confirmed = self.message(1, approved)
        self.messages = [
            confirmed,
            self.message(2, vip5),
            self.message(3, parovoz),
            self.message(4, PeerChannel(99)),
            self.message(5),
            self.message(6, approved, vip5),
            self.message(7, parovoz, approved),
            self.message(8, vip5, parovoz),
        ]
        for message in self.messages:
            message.media = object()
        records, _ = await legacy_reviewer.collect(
            self.config, self.output, "Ameneli Bets",
            expected_peer_id=self.peer, expected_account_id=42,
            review_account_peer_ids=(self.peer,),
        )
        self.client.download_media.assert_awaited_once_with(
            confirmed, file=str(self.output / "media" / "tmp-1"),
        )
        self.assertEqual([record["saved_message_ids"] for record in records], [[1]])
        review = json.loads((self.output / "review_required.json").read_text())
        self.assertEqual([record["saved_message_id"] for record in review], [5, 6, 7, 8])
        self.assertTrue(all(record["has_media"] and not record["attachments"] for record in review))

    async def test_review_records_survive_failed_confirmed_attachment_download(self):
        self.messages = [self.message(1), self.message(2, PeerChannel(1711631706))]
        self.messages[1].media = object()
        self.client.download_media.side_effect = OSError("download failed")
        with self.assertRaisesRegex(OSError, "download failed"):
            await legacy_reviewer.collect(
                self.config, self.output, "Ameneli Bets",
                expected_peer_id=self.peer, expected_account_id=42,
                review_account_peer_ids=(self.peer,),
            )
        review = json.loads((self.output / "review_required.json").read_text())
        self.assertEqual([record["saved_message_id"] for record in review], [1])
        self.assertEqual(review[0]["text"], "post 1")

    async def test_legacy_call_keeps_name_fallback(self):
        self.messages = [self.message(1)]
        records, _ = await legacy_reviewer.collect(self.config, self.output, "Ameneli Bets")
        self.assertEqual(records[0]["saved_message_ids"], [1])
        self.assertNotIn("source_peer_id", records[0])
        self.assertFalse((self.output / "review_required.json").exists())

    async def test_strict_empty_result_is_written(self):
        records, _ = await legacy_reviewer.collect(
            self.config, self.output, "Ameneli Bets",
            expected_peer_id=self.peer, expected_account_id=42,
            review_account_peer_ids=(self.peer,),
        )
        self.assertEqual(records, [])
        self.assertEqual(json.loads((self.output / "saved_posts.json").read_text()), [])
        self.assertEqual(json.loads((self.output / "review_required.json").read_text()), [])


if __name__ == "__main__":
    unittest.main()
