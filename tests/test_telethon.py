"""Optional integration with actual Telethon TL objects; no network or session."""
from datetime import datetime, timezone
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from legacy_online_fixture import legacy_module
from telega_capture.store import Store


Collector = legacy_module("collector").Collector

@unittest.skipUnless(find_spec("telethon"), "Telethon not installed; core tests are dependency-free")
class TelethonObjectTests(unittest.IsolatedAsyncioTestCase):
    async def test_document_and_album_metadata_survive_capture(self):
        from telethon import types
        start = datetime(2026, 10, 18, 19, tzinfo=timezone.utc)
        payload = b"PK\x03\x04real-tl-object"
        document = types.Document(
            id=18, access_hash=9, file_reference=b"reference", date=start,
            mime_type="application/zip", size=len(payload), dc_id=2,
            attributes=[types.DocumentAttributeFilename("bets.zip")])
        message = types.Message(
            id=5, peer_id=types.PeerChannel(10), date=start, message="Ставка 2.10",
            media=types.MessageMediaDocument(document=document), grouped_id=555,
            entities=[types.MessageEntityBold(offset=0, length=6)])

        class Transport:
            async def download_media(self, msg, file):
                path = Path(file)
                path.write_bytes(payload)
                return str(path)

        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            try:
                store.source(-1000000000010, "@test")
                collector = Collector(Transport(), store, start)
                await collector.capture(None, -1000000000010, message)
                row = store.db.execute("SELECT * FROM revisions").fetchone()
                raw = json.loads((store.root / row["raw_path"]).read_bytes())
                self.assertEqual(raw, json.loads(message.to_json()))
                self.assertEqual(raw["grouped_id"], 555)
                self.assertEqual(row["media_name"], "bets.zip")
                self.assertEqual((store.root / row["media_path"]).read_bytes(), payload)
                self.assertEqual(store.verify(), [])
            finally:
                store.close()

    async def test_photo_download_and_caption(self):
        from telethon import types
        start = datetime(2026, 10, 18, 19, tzinfo=timezone.utc)
        photo = types.Photo(id=12, access_hash=7, file_reference=b"ref", date=start,
                            sizes=[types.PhotoSize(type="y", w=1280, h=720, size=3)], dc_id=2)
        message = types.Message(id=7, peer_id=types.PeerChannel(10), date=start,
                                message="Купон", media=types.MessageMediaPhoto(photo=photo))

        class Transport:
            async def download_media(self, msg, file):
                path = Path(file)
                path.write_bytes(b"jpg")
                return str(path)

        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp))
            try:
                store.source(-10, "photo")
                await Collector(Transport(), store, start).capture(None, -10, message)
                row = store.db.execute("SELECT * FROM revisions").fetchone()
                self.assertEqual(row["media_key"], "Photo:12")
                self.assertEqual(store.verify(), [])
            finally:
                store.close()
