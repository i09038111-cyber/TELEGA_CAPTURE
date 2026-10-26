"""SQLite catalog with append-only revisions and content-addressed originals."""
from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import json
import os
import sqlite3
import tempfile
import fcntl
import re


def utcnow():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, root: Path):
        root = root.resolve()
        self.root = root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        root.chmod(0o700)
        self.db = None
        fd = os.open(root / "capture.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        self.lock = os.fdopen(fd, "a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.lock.close()
            raise RuntimeError("Another capture process is using this data directory") from None
        try:
            database = root / "capture.sqlite3"
            if any((root / name).is_symlink() for name in (
                "capture.sqlite3", "capture.sqlite3-wal", "capture.sqlite3-shm"
            )):
                raise ValueError("Unsafe database path")
            self.db = sqlite3.connect(database)
            database.chmod(0o600)
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise ValueError("Unsupported database schema version")
            self._initialize()
        except BaseException:
            self.close()
            raise

    def _initialize(self):
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sources (
            chat_id INTEGER PRIMARY KEY, label TEXT NOT NULL,
            checkpoint INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS revisions (
            id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
            raw_sha TEXT NOT NULL, raw_path TEXT NOT NULL, captured_at TEXT NOT NULL,
            message_date TEXT NOT NULL, media_key TEXT, media_sha TEXT, media_path TEXT,
            media_name TEXT, UNIQUE(chat_id,message_id,raw_sha));
        CREATE TABLE IF NOT EXISTS messages (
            chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
            revision_id INTEGER NOT NULL REFERENCES revisions(id),
            PRIMARY KEY(chat_id,message_id));
        CREATE TABLE IF NOT EXISTS checks (
            chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL,
            status TEXT NOT NULL, checked_at TEXT NOT NULL,
            PRIMARY KEY(chat_id,message_id));
        CREATE INDEX IF NOT EXISTS media_lookup ON revisions(chat_id,message_id,media_key);
        PRAGMA user_version=1;
        """)

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if not self.lock.closed:
            self.lock.close()

    def bind_since(self, since):
        value = since.isoformat()
        with self.db:
            row = self.db.execute("SELECT value FROM metadata WHERE key='since'").fetchone()
            if row and row[0] != value:
                raise ValueError("since changed: use a new data_dir for a different capture boundary")
            self.db.execute("INSERT OR IGNORE INTO metadata VALUES ('since',?)", (value,))

    def source(self, chat_id, label):
        with self.db:
            self.db.execute("INSERT INTO sources(chat_id,label) VALUES (?,?) "
                            "ON CONFLICT(chat_id) DO UPDATE SET label=excluded.label", (chat_id, label))

    def checkpoint(self, chat_id):
        row = self.db.execute("SELECT checkpoint FROM sources WHERE chat_id=?", (chat_id,)).fetchone()
        return row[0] if row else 0

    @contextmanager
    def staging(self):
        folder = self.root / "staging"
        self._ensure_directory(folder)
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            yield Path(tmp)

    def put_bytes(self, payload: bytes, kind: str):
        digest = sha256(payload).hexdigest()
        rel = Path(kind) / digest[:2] / digest
        target = self._object_path(kind, digest, rel.as_posix())
        self._ensure_directory(target.parent)
        if not self._matches(target, digest):
            fd, name = tempfile.mkstemp(dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(payload)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(name, target)
            finally:
                Path(name).unlink(missing_ok=True)
        self._sync_dir(target.parent)
        return digest, rel.as_posix()

    def _ensure_directory(self, path):
        current = self.root
        for part in path.relative_to(self.root).parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Unsafe storage directory")
            if not current.exists():
                current.mkdir(mode=0o700)
                self._sync_dir(current.parent)

    def _object_path(self, kind, digest, rel):
        if kind not in ("raw", "blobs") or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Unsafe object digest")
        expected = Path(kind) / digest[:2] / digest
        if rel != expected.as_posix():
            raise ValueError("Unsafe object path")
        current = self.root
        for part in expected.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Unsafe object symlink")
        return current

    @staticmethod
    def _hash_file(path):
        digest = sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _matches(self, path, digest):
        try:
            return self._hash_file(path) == digest
        except FileNotFoundError:
            return False

    @staticmethod
    def _sync_dir(path):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def put_file(self, path: Path):
        # Stream large archives: never load an attachment into RAM.
        hex_digest = self._hash_file(path)
        rel = Path("blobs") / hex_digest[:2] / hex_digest
        target = self._object_path("blobs", hex_digest, rel.as_posix())
        self._ensure_directory(target.parent)
        if not self._matches(target, hex_digest):
            path.chmod(0o600)
            with path.open("rb") as stream:
                os.fsync(stream.fileno())
            os.replace(path, target)
        self._sync_dir(target.parent)
        return hex_digest, rel.as_posix()

    def cached_media(self, chat_id, message_id, key):
        row = self.db.execute(
            "SELECT media_sha,media_path,media_name FROM revisions "
            "WHERE chat_id=? AND message_id=? AND media_key=? AND media_sha IS NOT NULL "
            "ORDER BY id DESC LIMIT 1", (chat_id, message_id, key)).fetchone()
        if row and self._matches(self._object_path("blobs", row["media_sha"], row["media_path"]), row["media_sha"]):
            return tuple(row)
        return None

    def save(self, chat_id, message_id, date, raw, media_key=None, media=None, advance=True):
        # Canonical JSON retains every field supplied by Telegram's TL serialization.
        payload = json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        raw_sha, raw_path = self.put_bytes(payload, "raw")
        media_sha, media_path, media_name = media or (None, None, None)
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO revisions(chat_id,message_id,raw_sha,raw_path,captured_at,"
                "message_date,media_key,media_sha,media_path,media_name) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (chat_id, message_id, raw_sha, raw_path, utcnow(), date.isoformat(),
                 media_key, media_sha, media_path, media_name))
            inserted = cur.rowcount == 1
            row = self.db.execute("SELECT id FROM revisions WHERE chat_id=? AND message_id=? AND raw_sha=?",
                                  (chat_id, message_id, raw_sha)).fetchone()
            self.db.execute("INSERT INTO messages VALUES (?,?,?) ON CONFLICT(chat_id,message_id) "
                            "DO UPDATE SET revision_id=excluded.revision_id", (chat_id, message_id, row[0]))
            self.db.execute("INSERT INTO checks VALUES (?,?,?,?) ON CONFLICT(chat_id,message_id) "
                            "DO UPDATE SET status=excluded.status,checked_at=excluded.checked_at",
                            (chat_id, message_id, "present", utcnow()))
            if advance:
                self.db.execute("UPDATE sources SET checkpoint=MAX(checkpoint,?) WHERE chat_id=?",
                                (message_id, chat_id))
        return inserted

    def mark_unavailable(self, chat_id, message_id):
        with self.db:
            self.db.execute("INSERT INTO checks VALUES (?,?,?,?) ON CONFLICT(chat_id,message_id) "
                            "DO UPDATE SET status=excluded.status,checked_at=excluded.checked_at",
                            (chat_id, message_id, "unavailable", utcnow()))

    def gaps(self, chat_id):
        # ID gaps are candidates only: deletions and service events also create gaps.
        rows = self.db.execute("SELECT message_id FROM messages WHERE chat_id=? ORDER BY message_id", (chat_id,))
        previous = None
        for row in rows:
            current = row[0]
            if previous is not None and current > previous + 1:
                yield [previous + 1, current - 1]
            previous = current

    def report(self):
        result = []
        for row in self.db.execute("SELECT * FROM sources ORDER BY chat_id"):
            item = dict(row)
            for table in ("messages", "revisions"):
                item[table] = self.db.execute(f"SELECT COUNT(*) FROM {table} WHERE chat_id=?", (row["chat_id"],)).fetchone()[0]
            item["gap_candidates"] = list(self.gaps(row["chat_id"]))
            item["checks"] = dict(self.db.execute("SELECT status,COUNT(*) FROM checks WHERE chat_id=? GROUP BY status", (row["chat_id"],)))
            result.append(item)
        return result

    def verify(self):
        errors = []
        integrity = self.db.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            errors.append({"database": integrity})
        for row in self.db.execute("PRAGMA foreign_key_check"):
            errors.append({"foreign_key": list(row)})
        for kind in ("raw", "media"):
            for row in self.db.execute(f"SELECT DISTINCT {kind}_sha,{kind}_path FROM revisions WHERE {kind}_sha IS NOT NULL"):
                digest, rel = row
                try:
                    path = self._object_path("raw" if kind == "raw" else "blobs", digest, rel)
                    if self._hash_file(path) != digest:
                        errors.append({"path": rel, "error": "sha256 mismatch"})
                except ValueError:
                    errors.append({"path": rel, "error": "unsafe object path"})
                except OSError:
                    errors.append({"path": rel, "error": "missing or unreadable"})
        return errors
