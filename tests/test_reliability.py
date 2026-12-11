"""Regression scenarios for recovery, archive integrity and local security."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
import json
import os
import sqlite3
import subprocess
import sys
import unittest
import zipfile

from telega_capture.cli import main
from legacy_online_fixture import legacy_module
from telega_capture.config import Config
from telega_capture.store import Store
from test_capture import Client, Message, START


Collector = legacy_module("collector").Collector

class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.store.source(-1001, "test")
        self.client = Client([])
        self.collector = Collector(self.client, self.store, START)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_corrupt_cached_archive_is_downloaded_again(self):
        await self.collector.capture(None, -1001, Message(1, media=True))
        rel = self.store.db.execute("SELECT media_path FROM revisions").fetchone()[0]
        (self.root / rel).write_bytes(b"corrupt")
        await self.collector.capture(None, -1001, Message(1, "edited", media=True))
        self.assertEqual(self.client.downloads, 2)
        self.assertEqual(self.store.verify(), [])

    async def test_corrupt_raw_is_repaired_on_reobservation(self):
        message = Message(1)
        await self.collector.capture(None, -1001, message)
        rel = self.store.db.execute("SELECT raw_path FROM revisions").fetchone()[0]
        (self.root / rel).write_bytes(b"broken")
        self.assertFalse(await self.collector.capture(None, -1001, message))
        self.assertEqual(self.store.verify(), [])

    async def test_same_bytes_in_different_messages_share_blob(self):
        await self.collector.capture(None, -1001, Message(1, media=True))
        await self.collector.capture(None, -1001, Message(2, media=True))
        self.assertEqual(len(list((self.root / "blobs").glob("*/*"))), 1)
        self.assertEqual(self.store.report()[0]["messages"], 2)

    async def test_cached_archive_keeps_filename_of_each_revision(self):
        await self.collector.capture(None, -1001, Message(1, media=True))
        changed = Message(1, "renamed", media=True)
        changed.file.name = "renamed.zip"
        await self.collector.capture(None, -1001, changed)
        rows = self.store.db.execute("SELECT media_name FROM revisions ORDER BY id").fetchall()
        self.assertEqual([row[0] for row in rows], ["../../original.zip", "renamed.zip"])
        self.assertEqual(self.client.downloads, 1)

    async def test_real_large_zip_stays_identical_and_is_not_extracted(self):
        output = BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("../must-not-exist.txt", "do not extract")
            archive.writestr("coupons.bin", b"x" * (3 * 1024 * 1024 + 13))
        payload = output.getvalue()

        async def download(message, file):
            Path(file).write_bytes(payload)
            return file

        self.client.download_media = download
        message = Message(1, media=True)
        message.document.size = len(payload)
        await self.collector.capture(None, -1001, message)
        row = self.store.db.execute("SELECT media_sha,media_path FROM revisions").fetchone()
        self.assertEqual(row[0], sha256(payload).hexdigest())
        self.assertEqual((self.root / row[1]).read_bytes(), payload)
        self.assertFalse((self.root / "must-not-exist.txt").exists())
        self.assertEqual(self.store.verify(), [])

    async def test_failed_atomic_publication_keeps_checkpoint_and_cleans_temp(self):
        with patch("telega_capture.store.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                await self.collector.capture(None, -1001, Message(1))
        self.assertEqual(self.store.checkpoint(-1001), 0)
        self.assertEqual(list((self.root / "raw").glob("*/*")), [])
        await self.collector.capture(None, -1001, Message(1))
        self.assertEqual(self.store.checkpoint(-1001), 1)

    async def test_failed_directory_fsync_can_be_retried(self):
        payload = b"PK\x03\x04archive-original-bytes"
        digest = sha256(payload).hexdigest()
        target = self.root / "blobs" / digest[:2] / digest
        # Arrange existing directories so the failure occurs after blob rename.
        target.parent.mkdir(parents=True)
        (self.root / "staging").mkdir()
        with patch.object(self.store, "_sync_dir", side_effect=OSError("I/O failure")):
            with self.assertRaises(OSError):
                await self.collector.capture(None, -1001, Message(1, media=True))
        self.assertEqual(self.store.checkpoint(-1001), 0)
        self.assertEqual(target.read_bytes(), payload)
        self.assertEqual(self.store.report()[0]["revisions"], 0)
        await self.collector.capture(None, -1001, Message(1, media=True))
        self.assertEqual(self.store.checkpoint(-1001), 1)
        self.assertEqual(self.store.verify(), [])

    async def test_audit_transport_error_does_not_invent_unavailable_ids(self):
        self.client.get_messages = AsyncMock(side_effect=ConnectionError("offline"))
        with self.assertRaises(ConnectionError):
            await self.collector.audit(None, -1001, 1, 3)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM checks").fetchone()[0], 0)

    async def test_audit_batches_and_inclusive_bounds_without_advancing(self):
        self.client.messages = [Message(1), Message(101), Message(205)]
        original = self.client.get_messages
        self.client.get_messages = AsyncMock(side_effect=original)
        result = await self.collector.audit(None, -1001, 1, 205)
        self.assertEqual(result, {"present": 3, "unavailable": 202, "before_since": 0})
        self.assertEqual([len(call.kwargs["ids"]) for call in self.client.get_messages.call_args_list], [100, 100, 5])
        self.assertEqual(self.store.checkpoint(-1001), 0)

    async def test_sparse_history_reports_interval_without_allocating_id_list(self):
        await self.collector.capture(None, -1001, Message(1))
        await self.collector.capture(None, -1001, Message(10000000))
        self.assertEqual(list(self.store.gaps(-1001)), [[2, 9999999]])

    async def test_unexpected_transport_path_is_rejected(self):
        outside = self.root / "outside"
        outside.write_bytes(b"external")
        self.client.download_media = AsyncMock(return_value=str(outside))
        with self.assertRaises(OSError):
            await self.collector.capture(None, -1001, Message(1, media=True))
        self.assertEqual(self.store.checkpoint(-1001), 0)
        self.assertEqual(outside.read_bytes(), b"external")

    async def test_symlink_returned_by_transport_is_rejected(self):
        outside = self.root / "external"
        outside.write_bytes(b"external")

        async def download(message, file):
            Path(file).unlink()
            Path(file).symlink_to(outside)
            return file

        self.client.download_media = download
        with self.assertRaises(OSError):
            await self.collector.capture(None, -1001, Message(1, media=True))
        self.assertEqual(self.store.checkpoint(-1001), 0)
        self.assertEqual(outside.read_bytes(), b"external")

    async def test_catalog_traversal_is_reported_without_opening_external_file(self):
        await self.collector.capture(None, -1001, Message(1))
        self.store.db.execute("UPDATE revisions SET raw_path='../outside'")
        self.store.db.commit()
        errors = self.store.verify()
        self.assertEqual(errors[0]["error"], "unsafe object path")

    async def test_symlink_blob_is_not_followed(self):
        payload = b"private"
        external = self.root / "external"
        external.write_bytes(payload)
        digest = sha256(payload).hexdigest()
        target = self.root / "blobs" / digest[:2] / digest
        target.parent.mkdir(parents=True)
        target.symlink_to(external)
        with self.store.staging() as tmp:
            source = tmp / "payload"
            source.write_bytes(payload)
            with self.assertRaises(ValueError):
                self.store.put_file(source)
        self.assertEqual(external.read_bytes(), payload)

    async def test_library_store_protects_existing_data_directory(self):
        self.assertEqual(self.root.stat().st_mode & 0o777, 0o700)
        other = self.root / "permissive"
        other.mkdir(mode=0o755)
        other.chmod(0o755)
        store = Store(other)
        try:
            self.assertEqual(other.stat().st_mode & 0o777, 0o700)
        finally:
            store.close()

    async def test_hard_process_exit_rolls_back_uncommitted_message(self):
        child_root = self.root / "crash"
        code = """
import os, sys
from pathlib import Path
from datetime import datetime, timezone
from telega_capture.store import Store
s = Store(Path(sys.argv[1]))
s.source(-1, 'test')
date = datetime(2026, 10, 19, tzinfo=timezone.utc)
s.save(-1, 1, date, {'id': 1})
s.db.create_function('crash', 0, lambda: os._exit(77))
s.db.execute("CREATE TRIGGER crash_write BEFORE INSERT ON messages BEGIN SELECT crash(); END")
s.save(-1, 2, date, {'id': 2})
"""
        process = subprocess.run([sys.executable, "-c", code, str(child_root)],
                                 env={"PATH": os.defpath, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")},
                                 capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 77, process.stderr.decode())
        reopened = Store(child_root)
        try:
            self.assertEqual(reopened.checkpoint(-1), 1)
            self.assertEqual(reopened.report()[0]["messages"], 1)
            self.assertEqual(reopened.verify(), [])
            reopened.db.execute("DROP TRIGGER crash_write")
            reopened.save(-1, 2, START, {"id": 2})
            self.assertEqual(reopened.checkpoint(-1), 2)
        finally:
            reopened.close()

    async def test_foreign_key_corruption_is_reported(self):
        self.store.db.execute("PRAGMA foreign_keys=OFF")
        self.store.db.execute("INSERT INTO messages VALUES (-1001,1,999)")
        self.store.db.commit()
        errors = self.store.verify()
        self.assertTrue(any("foreign_key" in error for error in errors))


class ConfigAndCliTests(unittest.TestCase):
    def test_non_list_sources_are_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for sources in ("@test", {"@test": 1}, [""], ["   "], [True]):
                with self.subTest(sources=sources):
                    path.write_text(json.dumps({"sources": sources}))
                    with self.assertRaises(ValueError):
                        Config.read(path)

    def test_fractional_and_boolean_overlap_are_rejected(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            for overlap in (True, 1.5, "200"):
                with self.subTest(overlap=overlap):
                    path.write_text(json.dumps({"sources": ["@test"], "overlap_ids": overlap}))
                    with self.assertRaises(ValueError):
                        Config.read(path)

    def test_offline_cli_needs_no_credentials_or_online_client(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"sources": ["@test"]}')
            with patch.dict(os.environ, {}, clear=True), patch("telega_capture.cli.online", side_effect=AssertionError("online")):
                for command in ("status", "verify", "revision-audit"):
                    with redirect_stdout(StringIO()):
                        self.assertEqual(main(["--config", str(path), command]), 0)

    def test_cli_does_not_log_sensitive_exception_text(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"sources": ["@test"]}')
            stderr = StringIO()
            legacy_cli = legacy_module("cli")
            with patch.object(legacy_cli, "online", AsyncMock(side_effect=RuntimeError("SENSITIVE_SENTINEL"))), redirect_stderr(stderr):
                self.assertEqual(legacy_cli.main(["--config", str(path), "sync"]), 1)
            self.assertNotIn("SENSITIVE_SENTINEL", stderr.getvalue())

    def test_future_schema_is_not_silently_downgraded_and_lock_is_released(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            with sqlite3.connect(root / "capture.sqlite3") as db:
                db.execute("PRAGMA user_version=99")
            with self.assertRaises(ValueError):
                Store(root)
            with sqlite3.connect(root / "capture.sqlite3") as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)
                db.execute("PRAGMA user_version=0")
            store = Store(root)
            store.close()
