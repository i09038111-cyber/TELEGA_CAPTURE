import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import unittest

from legacy_online_fixture import legacy_module
from telega_capture.config import Config
from telega_capture.store import Store


Collector = legacy_module("collector").Collector

START = datetime(2026, 10, 18, 19, tzinfo=timezone.utc)


class Message:
    def __init__(self, mid, text="bet", media=False, date=START):
        self.id, self.text, self.date = mid, text, date
        self.document = SimpleNamespace(id=88) if media else None
        self.photo = None
        self.file = SimpleNamespace(name="../../original.zip") if media else None

    def to_json(self):
        return json.dumps({"_": "Message", "id": self.id, "message": self.text,
                           "date": self.date.isoformat(), "document": 88 if self.document else None,
                           "entities": [{"_": "MessageEntityBold", "offset": 0, "length": 3}]})


class Client:
    def __init__(self, messages):
        self.messages = messages
        self.downloads = 0
        self.fail_media = False
        self.fail_after = None

    async def get_messages(self, entity, limit=None, ids=None):
        if ids is not None:
            return [next((m for m in self.messages if m.id == i), None) for i in ids]
        return sorted(self.messages, key=lambda m: m.id, reverse=True)[:limit]

    async def iter_messages(self, entity, **kwargs):
        count = 0
        for message in sorted(self.messages, key=lambda m: m.id):
            if not kwargs.get("min_id", 0) < message.id < kwargs["max_id"]:
                continue
            if "offset_date" in kwargs and message.date <= kwargs["offset_date"]:
                continue
            if self.fail_after is not None and count >= self.fail_after:
                raise ConnectionError("simulated disconnect")
            count += 1
            yield message

    async def download_media(self, message, file):
        self.downloads += 1
        if self.fail_media:
            raise OSError("disk full")
        path = Path(file)
        path.write_bytes(b"PK\x03\x04archive-original-bytes")
        return str(path)


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))
        self.store.source(-1001, "test")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def collector(self, messages):
        client = Client(messages)
        return client, Collector(client, self.store, START)

    async def test_inclusive_cutoff_and_raw_fields(self):
        _, collector = self.collector([])
        self.assertFalse(await collector.capture(None, -1001, Message(1, date=START - timedelta(seconds=1))))
        self.assertTrue(await collector.capture(None, -1001, Message(2)))
        row = self.store.db.execute("SELECT * FROM revisions").fetchone()
        raw = json.loads((self.store.root / row["raw_path"]).read_bytes())
        self.assertEqual(raw["entities"][0]["length"], 3)
        self.assertEqual(self.store.checkpoint(-1001), 2)

    async def test_sync_includes_exact_start_second(self):
        _, collector = self.collector([Message(1, date=START - timedelta(seconds=1)), Message(2)])
        result = await collector.sync(None, -1001)
        self.assertEqual(result, {"new_revisions": 1, "checkpoint": 2})
        self.assertEqual(self.store.report()[0]["messages"], 1)

    async def test_truncated_document_is_not_committed(self):
        _, collector = self.collector([])
        message = Message(7, media=True)
        message.document.size = 100000
        with self.assertRaises(OSError):
            await collector.capture(None, -1001, message)
        self.assertEqual(self.store.checkpoint(-1001), 0)

    async def test_data_directory_lock(self):
        with self.assertRaises(RuntimeError):
            Store(self.store.root)

    async def test_changed_capture_boundary_rejected(self):
        self.store.bind_since(START)
        self.store.bind_since(START)
        with self.assertRaises(ValueError):
            self.store.bind_since(START - timedelta(days=1))

    async def test_duplicates_edits_and_chat_scope(self):
        _, collector = self.collector([])
        await collector.capture(None, -1001, Message(1))
        self.assertFalse(await collector.capture(None, -1001, Message(1)))
        await collector.capture(None, -1001, Message(1, "edited"))
        self.store.source(-1002, "second")
        await collector.capture(None, -1002, Message(1))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 3)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 2)

    async def test_media_failure_does_not_advance_or_save(self):
        client, collector = self.collector([])
        client.fail_media = True
        with self.assertRaises(OSError):
            await collector.capture(None, -1001, Message(9, media=True))
        self.assertEqual(self.store.checkpoint(-1001), 0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 0)
        self.assertEqual(list((self.store.root / "staging").iterdir()), [])
        client.fail_media = False
        await collector.capture(None, -1001, Message(9, media=True))
        self.assertEqual(self.store.checkpoint(-1001), 9)

    async def test_original_archive_reuse_and_safe_names(self):
        client, collector = self.collector([])
        await collector.capture(None, -1001, Message(3, media=True))
        await collector.capture(None, -1001, Message(3, "edit", media=True))
        self.assertEqual(client.downloads, 1)
        row = self.store.db.execute("SELECT * FROM revisions LIMIT 1").fetchone()
        self.assertEqual((self.store.root / row["media_path"]).read_bytes(), b"PK\x03\x04archive-original-bytes")
        self.assertTrue(row["media_path"].startswith("blobs/"))
        self.assertEqual(row["media_name"], "../../original.zip")
        self.assertEqual(self.store.verify(), [])

    async def test_resume_after_disconnect(self):
        messages = [Message(i, date=START + timedelta(seconds=i)) for i in (1, 2, 3)]
        client, collector = self.collector(messages)
        client.fail_after = 1
        with self.assertRaises(ConnectionError):
            await collector.sync(None, -1001, overlap_ids=0)
        self.assertEqual(self.store.checkpoint(-1001), 1)
        client.fail_after = None
        result = await collector.sync(None, -1001, overlap_ids=0)
        self.assertEqual(result, {"new_revisions": 2, "checkpoint": 3})
        self.assertEqual((await collector.sync(None, -1001))["new_revisions"], 0)

    async def test_overlap_finds_edit_and_historical_hole(self):
        client, collector = self.collector([Message(i, date=START + timedelta(seconds=i)) for i in (1, 3)])
        await collector.sync(None, -1001)
        self.assertEqual(list(self.store.gaps(-1001)), [[2, 2]])
        client.messages = [Message(1, "edited"), Message(2), Message(3)]
        await collector.sync(None, -1001)
        self.assertEqual(list(self.store.gaps(-1001)), [])
        self.assertEqual(self.store.report()[0]["revisions"], 5)  # message 3 also has a changed date

    async def test_audit_recovers_without_advancing_and_keeps_deleted_original(self):
        client, collector = self.collector([Message(1), Message(3), Message(500)])
        await collector.capture(None, -1001, Message(2))
        report = await collector.audit(None, -1001, 1, 3)
        self.assertEqual(report, {"present": 2, "unavailable": 1, "before_since": 0})
        self.assertEqual(self.store.checkpoint(-1001), 2)
        await collector.audit(None, -1001, 500, 500)
        self.assertEqual(self.store.checkpoint(-1001), 2)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM messages WHERE message_id=2").fetchone()[0], 1)
        self.assertEqual(self.store.db.execute("SELECT status FROM checks WHERE message_id=2").fetchone()[0], "unavailable")

    async def test_audit_bounds(self):
        _, collector = self.collector([])
        for start, end in ((0, 2), (3, 1), (1, 10001)):
            with self.assertRaises(ValueError):
                await collector.audit(None, -1001, start, end)

    async def test_integrity_reports_missing_and_corrupt_files(self):
        _, collector = self.collector([])
        await collector.capture(None, -1001, Message(1))
        rel = self.store.db.execute("SELECT raw_path FROM revisions").fetchone()[0]
        path = self.store.root / rel
        path.write_bytes(b"corrupt")
        self.assertEqual(self.store.verify()[0]["error"], "sha256 mismatch")
        path.unlink()
        self.assertEqual(self.store.verify()[0]["error"], "missing or unreadable")

    async def test_sql_failure_rolls_back_checkpoint_and_catalog(self):
        _, collector = self.collector([])
        self.store.db.execute("CREATE TRIGGER abort_save BEFORE INSERT ON messages BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(Exception):
            await collector.capture(None, -1001, Message(5))
        self.assertEqual(self.store.checkpoint(-1001), 0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 0)


class ConfigTests(unittest.TestCase):
    def test_date_timezone_and_relative_paths(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"sources": ["@test"]}))
            config = Config.read(path)
            self.assertEqual(config.since, START)
            self.assertEqual(config.data_dir, Path(tmp) / "data")

    def test_empty_sources_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"sources": []}')
            with self.assertRaises(ValueError):
                Config.read(path)


if __name__ == "__main__":
    unittest.main()
