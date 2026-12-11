"""Reproduce overlap inflation and preserve legacy originals during migration."""
from copy import deepcopy
from hashlib import sha256
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import sqlite3
import unittest

from legacy_online_fixture import legacy_module
from telega_capture.identity import canonical, content, fingerprint
from telega_capture.store import Store
from test_capture import Client, Message, START


Collector = legacy_module("collector").Collector

def raw(mid=1, text="Ставка 2.10", views=1):
    return {"_": "Message", "id": mid, "date": START.isoformat(), "message": text,
            "edit_date": None, "views": views, "forwards": 0, "reactions": None,
            "entities": [], "media": None, "reply_to": None}


def poll_raw(total_voters=1):
    snapshot = raw()
    snapshot["media"] = {
        "_": "MessageMediaPoll",
        "poll": {"_": "Poll", "id": 91, "question": {"_": "TextWithEntities", "text": "Which?"},
                 "answers": [{"_": "PollAnswer", "text": {"text": "A"}, "option": "A"}]},
        "results": {"_": "PollResults", "total_voters": total_voters,
                    "results": [{"_": "PollAnswerVoters", "option": "A", "voters": 1}]}}
    return snapshot


class Snapshot(Message):
    def __init__(self, snapshot, media=False):
        super().__init__(snapshot["id"], snapshot["message"], media=media)
        self.snapshot = snapshot

    def to_json(self):
        return json.dumps(self.snapshot)


class RevisionIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = Store(self.root)
        self.store.source(-1, "test")
        self.client = Client([])
        self.collector = Collector(self.client, self.store, START)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def test_436_plus_198_counter_updates_plus_one_message_adds_one_revision(self):
        self.client.messages = [Snapshot(raw(i)) for i in range(1, 437)]
        await self.collector.sync(None, -1)
        for message in self.client.messages[-198:]:
            message.snapshot["views"] += 1
        self.client.messages.append(Snapshot(raw(437)))
        result = await self.collector.sync(None, -1)
        self.assertEqual(result, {"new_revisions": 1, "checkpoint": 437})
        report = self.store.report()[0]
        self.assertEqual((report["messages"], report["revisions"], report["raw_snapshots"]), (437, 437, 437))
        self.assertEqual(self.store.verify(), [])

    async def test_poll_turnout_updates_do_not_create_revisions(self):
        self.assertTrue(await self.collector.capture(None, -1, Snapshot(poll_raw(1))))
        self.assertFalse(await self.collector.capture(None, -1, Snapshot(poll_raw(2))))
        self.assertEqual(self.store.report()[0]["revisions"], 1)
        self.assertEqual(self.store.report()[0]["raw_snapshots"], 1)
        self.assertEqual(self.store.report()[0]["metadata_only_observations"], 1)
        self.assertEqual(self.store.verify(), [])

    async def test_repeated_counter_updates_do_not_create_raw_objects(self):
        first = raw()
        await self.collector.capture(None, -1, Snapshot(first))
        for count in range(2, 102):
            self.assertFalse(await self.collector.capture(None, -1, Snapshot(raw(views=count))))
        self.assertEqual(len(list((self.root / "raw").glob("*/*"))), 1)
        report = self.store.report()[0]
        self.assertEqual(report["revisions"], 1)
        self.assertEqual(report["metadata_only_observations"], 100)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 1)

    async def test_retained_json_is_full_original_and_input_is_unchanged(self):
        snapshot = raw()
        before = deepcopy(snapshot)
        await self.collector.capture(None, -1, Snapshot(snapshot))
        row = self.store.db.execute("SELECT * FROM revisions").fetchone()
        self.assertEqual(json.loads((self.root / row["raw_path"]).read_bytes()), before)
        self.assertEqual(snapshot, before)

    async def test_text_edit_and_reversion_with_edit_dates_are_preserved(self):
        for text, edited in (("A", None), ("B", "2026-10-19T00:01:00+00:00"), ("A", "2026-10-19T00:02:00+00:00")):
            snapshot = raw(text=text)
            snapshot["edit_date"] = edited
            self.assertTrue(await self.collector.capture(None, -1, Snapshot(snapshot)))
        self.assertEqual(self.store.report()[0]["revisions"], 3)

    async def test_volatile_duplicate_audit_does_not_move_checkpoint(self):
        await self.collector.capture(None, -1, Snapshot(raw()))
        self.client.messages = [Snapshot(raw(views=999)), Snapshot(raw(100))]
        await self.collector.audit(None, -1, 1, 1)
        self.assertEqual(self.store.checkpoint(-1), 1)
        self.assertEqual(self.store.report()[0]["raw_snapshots"], 1)

    async def test_transport_reference_refresh_reuses_blob_and_original_json(self):
        snapshot = raw()
        snapshot["media"] = {"_": "MessageMediaDocument", "document": {
            "_": "Document", "id": 88, "file_reference": "old", "access_hash": 12,
            "size": 26, "attributes": [{"_": "DocumentAttributeFilename", "file_name": "bets.zip"}]}}
        await self.collector.capture(None, -1, Snapshot(snapshot, media=True))
        changed = deepcopy(snapshot)
        changed["media"]["document"].update(file_reference="new", access_hash=19)
        self.assertFalse(await self.collector.capture(None, -1, Snapshot(changed, media=True)))
        self.assertEqual(self.client.downloads, 1)
        self.assertEqual(self.store.report()[0]["raw_snapshots"], 1)
        self.assertEqual(self.store.verify(), [])

    async def test_content_duplicate_still_updates_presence_and_checkpoint(self):
        await self.collector.capture(None, -1, Snapshot(raw()), advance=False)
        self.store.mark_unavailable(-1, 1)
        await self.collector.capture(None, -1, Snapshot(raw(views=2)))
        self.assertEqual(self.store.checkpoint(-1), 1)
        self.assertEqual(self.store.report()[0]["checks"], {"present": 1})

    async def test_missing_retained_original_is_not_replaced_by_different_metadata(self):
        await self.collector.capture(None, -1, Snapshot(raw()))
        rel = self.store.db.execute("SELECT raw_path FROM revisions").fetchone()[0]
        (self.root / rel).unlink()
        with self.assertRaises(OSError):
            await self.collector.capture(None, -1, Snapshot(raw(views=2)))
        self.assertFalse((self.root / rel).exists())

    async def test_offline_diagnostics_report_paths_without_values(self):
        # Insert legacy snapshots with distinct raw identity, using a v1 fixture below.
        legacy = self.root / "legacy"
        snapshots = [raw(), raw(views=199), raw(text="PRIVATE_TEXT")]
        make_v1(legacy, snapshots)
        store = Store(legacy)
        try:
            report = store.revision_audit()
            self.assertEqual(report[0]["metadata_only_transitions"], 1)
            self.assertEqual(report[0]["content_transitions"], 1)
            self.assertEqual(report[0]["changed_fields"]["views"], 2)
            self.assertEqual(report[0]["metadata_changed_fields"], {"views": 1})
            self.assertNotIn("PRIVATE_TEXT", json.dumps(report))
        finally:
            store.close()

    async def test_verify_detects_corrupt_content_identity(self):
        await self.collector.capture(None, -1, Snapshot(raw()))
        self.store.db.execute("UPDATE revisions SET content_sha=?", (fingerprint(raw(text="new")),))
        self.store.db.commit()
        self.assertEqual(self.store.verify()[0]["error"], "content identity mismatch")
        with self.assertRaises(OSError):
            await self.collector.capture(None, -1, Snapshot(raw(text="new")))


class NormalizationTests(unittest.TestCase):
    def test_unknown_reply_fields_are_preserved_even_without_linked_channel(self):
        changed = raw()
        changed["replies"] = {"_": "MessageReplies", "comments": False, "channel_id": None,
                              "replies": 2, "future_content": "do not discard"}
        self.assertNotEqual(fingerprint(raw()), fingerprint(changed))

    @unittest.skipUnless(find_spec("telethon"), "Telethon optional outside full runner")
    def test_actual_telethon_serialization_keeps_media_edits_but_not_reference_refresh(self):
        from telethon import types
        document = types.Document(id=88, access_hash=12, file_reference=b"old", date=START,
                                  mime_type="application/zip", size=26, dc_id=2,
                                  attributes=[types.DocumentAttributeFilename("bets.zip")])
        message = types.Message(id=1, peer_id=types.PeerChannel(1), date=START,
                                message="bet", views=1, media=types.MessageMediaDocument(document=document))
        original = json.loads(message.to_json())
        document.file_reference = b"new"
        document.access_hash = 13
        message.views = 500
        self.assertEqual(fingerprint(original), fingerprint(json.loads(message.to_json())))
        document.attributes[0].file_name = "renamed.zip"
        self.assertNotEqual(fingerprint(original), fingerprint(json.loads(message.to_json())))

    def test_metrics_presence_reactions_and_reply_counters_are_ignored(self):
        first = raw()
        changed = deepcopy(first)
        changed.update(views=20, forwards=5, reactions={"_": "MessageReactions", "results": [1]})
        changed["replies"] = {"_": "MessageReplies", "comments": False, "channel_id": None,
                              "replies": 7, "replies_pts": 50, "read_max_id": 12}
        self.assertEqual(fingerprint(first), fingerprint(changed))
        del changed["views"]
        self.assertEqual(fingerprint(first), fingerprint(changed))

    def test_real_content_and_unknown_fields_remain_significant(self):
        first = raw()
        for key, value in {"message": "edit", "entities": [{"_": "MessageEntityBold", "length": 3}],
                           "reply_to": {"reply_to_msg_id": 9}, "grouped_id": 4,
                           "edit_date": "2026-10-19", "reply_markup": {"buttons": [1]},
                           "new_unknown_field": {"views": 999}, "pinned": True}.items():
            with self.subTest(key=key):
                changed = deepcopy(first)
                changed[key] = value
                self.assertNotEqual(fingerprint(first), fingerprint(changed))

    def test_nested_transport_fields_are_ignored_but_media_changes_are_kept(self):
        first = raw()
        first["media"] = {"_": "MessageMediaPhoto", "photo": {"_": "Photo", "id": 9,
                          "file_reference": "a", "access_hash": 1, "sizes": [{"w": 400, "h": 300}]}}
        changed = deepcopy(first)
        changed["media"]["photo"].update(file_reference="b", access_hash=2)
        self.assertEqual(fingerprint(first), fingerprint(changed))
        for field, value in (("id", 10), ("sizes", [{"w": 800, "h": 600}])):
            edited = deepcopy(changed)
            edited["media"]["photo"][field] = value
            self.assertNotEqual(fingerprint(first), fingerprint(edited))

    def test_reply_thread_identity_is_kept_and_unrecognized_fields_not_stripped(self):
        first = raw()
        first["replies"] = {"_": "MessageReplies", "comments": True, "channel_id": 10, "replies": 1}
        changed = deepcopy(first)
        changed["replies"]["replies"] = 2
        self.assertEqual(fingerprint(first), fingerprint(changed))
        changed["replies"]["channel_id"] = 11
        self.assertNotEqual(fingerprint(first), fingerprint(changed))
        other = raw()
        other["media"] = {"_": "UnknownType", "file_reference": "different"}
        self.assertNotEqual(fingerprint(raw()), fingerprint(other))

    def test_poll_turnout_is_telemetry_but_poll_definition_and_results_are_significant(self):
        first = poll_raw(1)
        later = poll_raw(999)
        self.assertEqual(fingerprint(first), fingerprint(later))
        self.assertEqual(content(later)["media"]["results"]["results"][0]["voters"], 1)
        later["media"]["poll"]["question"]["text"] = "Changed question"
        self.assertNotEqual(fingerprint(first), fingerprint(later))
        later = poll_raw(999)
        later["media"]["results"]["results"][0]["voters"] = 2
        self.assertNotEqual(fingerprint(first), fingerprint(later))

    def test_content_normalization_never_mutates_raw(self):
        snapshot = raw()
        before = deepcopy(snapshot)
        content(snapshot)
        self.assertEqual(snapshot, before)


def make_v1(root, snapshots):
    root.mkdir(parents=True)
    with sqlite3.connect(root / "capture.sqlite3") as db:
        db.executescript("""
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE sources(chat_id INTEGER PRIMARY KEY,label TEXT NOT NULL,checkpoint INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE revisions(id INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
          raw_sha TEXT NOT NULL,raw_path TEXT NOT NULL,captured_at TEXT NOT NULL,message_date TEXT NOT NULL,
          media_key TEXT,media_sha TEXT,media_path TEXT,media_name TEXT,UNIQUE(chat_id,message_id,raw_sha));
        CREATE TABLE messages(chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,
          revision_id INTEGER NOT NULL REFERENCES revisions(id),PRIMARY KEY(chat_id,message_id));
        CREATE TABLE checks(chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,status TEXT NOT NULL,
          checked_at TEXT NOT NULL,PRIMARY KEY(chat_id,message_id));
        INSERT INTO sources VALUES(-1,'test',1);
        INSERT INTO checks VALUES(-1,14,'unavailable','earlier');
        PRAGMA user_version=1;
        """)
        for index, snapshot in enumerate(snapshots, 1):
            payload = canonical(snapshot)
            digest = sha256(payload).hexdigest()
            rel = Path("raw") / digest[:2] / digest
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(payload)
            db.execute("INSERT INTO revisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                       (index, -1, snapshot["id"], digest, rel.as_posix(), "earlier", START.isoformat(), None, None, None, None))
            db.execute("INSERT OR REPLACE INTO messages VALUES (?,?,?)", (-1, snapshot["id"], index))


class MigrationTests(unittest.TestCase):
    def test_635_legacy_snapshots_keep_all_files_and_expose_437_content_revisions(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "legacy"
            snapshots = [raw(i) for i in range(1, 437)]
            snapshots.extend(raw(i, views=2) for i in range(239, 437))
            snapshots.append(raw(437))
            self.assertEqual(len(snapshots), 635)
            make_v1(root, snapshots)
            with sqlite3.connect(root / "capture.sqlite3") as db:
                db.execute("UPDATE sources SET checkpoint=437")
                db.executemany("INSERT INTO checks VALUES(-1,?,'unavailable','earlier')", [(i,) for i in range(1000, 1013)])
            store = Store(root)
            try:
                report = store.report()[0]
                self.assertEqual((report["messages"], report["revisions"], report["raw_snapshots"]), (437, 437, 635))
                self.assertEqual(report["legacy_metadata_snapshots"], 198)
                self.assertEqual(report["checks"], {"unavailable": 14})
                self.assertEqual(report["checkpoint"], 437)
                self.assertEqual(len(list((root / "raw").glob("*/*"))), 635)
                self.assertEqual(store.verify(), [])
            finally:
                store.close()

    def test_v1_migration_deduplicates_logically_without_deleting_originals(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "legacy"
            make_v1(root, [raw(), raw(views=2), raw(text="real edit")])
            original = {path.relative_to(root): path.read_bytes() for path in (root / "raw").glob("*/*")}
            store = Store(root)
            try:
                report = store.report()[0]
                self.assertEqual((report["revisions"], report["raw_snapshots"], report["legacy_metadata_snapshots"]), (2, 3, 1))
                self.assertEqual(store.checkpoint(-1), 1)
                self.assertEqual(report["checks"], {"unavailable": 1})
                self.assertEqual(store.db.execute("SELECT revision_id FROM messages").fetchone()[0], 3)
                self.assertEqual(store.verify(), [])
            finally:
                store.close()
            self.assertEqual(original, {path.relative_to(root): path.read_bytes() for path in (root / "raw").glob("*/*")})
            reopened = Store(root)
            try:
                self.assertEqual(reopened.report()[0]["revisions"], 2)
                self.assertEqual(reopened.db.execute("PRAGMA user_version").fetchone()[0], 2)
            finally:
                reopened.close()

    def test_prior_identity_migrates_poll_turnout_without_losing_originals(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "legacy"
            make_v1(root, [poll_raw(1), poll_raw(2)])
            retained = {p.relative_to(root): p.read_bytes() for p in (root / "raw").glob("*/*")}
            with sqlite3.connect(root / "capture.sqlite3") as db:
                db.execute("ALTER TABLE revisions ADD COLUMN content_sha TEXT")
                db.execute("UPDATE revisions SET content_sha=?", ("old-version-hash",))
                db.execute("INSERT INTO metadata VALUES (?,?)", ("revision_identity", "telegram-content-v1"))
                db.execute("PRAGMA user_version=2")
            store = Store(root)
            try:
                report = store.report()[0]
                self.assertEqual((report["messages"], report["revisions"], report["raw_snapshots"]), (1, 1, 2))
                self.assertEqual(report["legacy_metadata_snapshots"], 1)
                self.assertEqual(store.db.execute("SELECT value FROM metadata WHERE key='revision_identity'").fetchone()[0],
                                 "telegram-content-v2")
                self.assertEqual(store.db.execute("SELECT COUNT(DISTINCT content_sha) FROM revisions").fetchone()[0], 1)
                self.assertEqual(store.verify(), [])
            finally:
                store.close()
            self.assertEqual(retained, {p.relative_to(root): p.read_bytes() for p in (root / "raw").glob("*/*")})
            reopened = Store(root)
            try:
                self.assertEqual(reopened.report()[0]["revisions"], 1)
                self.assertEqual(reopened.verify(), [])
            finally:
                reopened.close()

    def test_corrupt_original_aborts_migration_atomically_and_releases_lock(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "legacy"
            make_v1(root, [raw(), raw(views=2)])
            path = next((root / "raw").glob("*/*"))
            payload = path.read_bytes()
            path.write_bytes(b"corrupt")
            with self.assertRaises(OSError):
                Store(root)
            with sqlite3.connect(root / "capture.sqlite3") as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
                self.assertNotIn("content_sha", [row[1] for row in db.execute("PRAGMA table_info(revisions)")])
                self.assertEqual(db.execute("SELECT COUNT(*) FROM revisions").fetchone()[0], 2)
            path.write_bytes(payload)
            repaired = Store(root)
            repaired.close()
