"""Transport-independent collector; Telethon is injected by the CLI."""
from datetime import timedelta, timezone
from pathlib import Path
import json


class Collector:
    def __init__(self, client, store, since):
        self.client, self.store, self.since = client, store, since

    async def capture(self, entity, chat_id, message, *, advance=True):
        raise RuntimeError("CAPTURE_PROSPECTIVE_ROUTE_REQUIRED")
        if not message or not getattr(message, "date", None):
            return False
        date = message.date.astimezone(timezone.utc)
        if date < self.since:
            return False
        raw = json.loads(message.to_json())
        downloadable = getattr(message, "document", None) or getattr(message, "photo", None)
        key = None
        media = None
        if downloadable:
            key = f"{type(downloadable).__name__}:{downloadable.id}"
            media = self.store.cached_media(chat_id, message.id, key)
            if media is not None:
                # The bytes may be unchanged while the document name was edited.
                name = getattr(getattr(message, "file", None), "name", None)
                media = (media[0], media[1], name or media[2])
            if media is None:
                with self.store.staging() as tmp:
                    # An existing fixed filename prevents the transport from using
                    # a sender-controlled document name, even on older Telethon.
                    target = tmp / "payload"
                    target.touch(mode=0o600)
                    filename = await self.client.download_media(message, file=str(target))
                    if target.is_symlink() or not filename or not Path(filename).is_file():
                        raise IOError(f"media download incomplete for {chat_id}/{message.id}")
                    if Path(filename).resolve() != target.resolve():
                        raise IOError("transport returned an unexpected media path")
                    expected_size = getattr(downloadable, "size", None)
                    if expected_size is not None and Path(filename).stat().st_size != expected_size:
                        raise IOError(f"media size mismatch for {chat_id}/{message.id}")
                    original_name = getattr(getattr(message, "file", None), "name", None) or Path(filename).name
                    digest, rel = self.store.put_file(Path(filename))
                    media = (digest, rel, original_name)
        return self.store.save(chat_id, message.id, date, raw, key, media, advance)

    async def sync(self, entity, chat_id, overlap_ids=200):
        raise RuntimeError("CAPTURE_PROSPECTIVE_ROUTE_REQUIRED")
        cursor = self.store.checkpoint(chat_id)
        latest = await self.client.get_messages(entity, limit=1)
        if not latest:
            return {"new_revisions": 0, "checkpoint": cursor}
        ceiling = latest[0].id
        count = 0
        # Revisit recent IDs for edits and previously unavailable messages.
        if cursor and overlap_ids:
            async for message in self.client.iter_messages(
                entity, min_id=max(0, cursor - overlap_ids), max_id=cursor + 1, reverse=True
            ):
                count += await self.capture(entity, chat_id, message, advance=False)
        # Stop at the run's initial head, so a busy channel cannot starve completion.
        kwargs = dict(min_id=cursor, max_id=ceiling + 1, reverse=True)
        if not cursor:
            # Telegram dates have second precision; reverse offset_date is exclusive.
            kwargs["offset_date"] = self.since - timedelta(seconds=1)
        async for message in self.client.iter_messages(entity, **kwargs):
            count += await self.capture(entity, chat_id, message)
        return {"new_revisions": count, "checkpoint": self.store.checkpoint(chat_id)}

    async def audit(self, entity, chat_id, start, end):
        raise RuntimeError("CAPTURE_PROSPECTIVE_ROUTE_REQUIRED")
        if start < 1 or end < start or end - start + 1 > 10000:
            raise ValueError("audit requires an inclusive range of 1..10000 positive IDs")
        report = {"present": 0, "unavailable": 0, "before_since": 0}
        for first in range(start, end + 1, 100):
            ids = list(range(first, min(first + 100, end + 1)))
            messages = await self.client.get_messages(entity, ids=ids)
            found = {m.id: m for m in messages if m and getattr(m, "date", None)}
            for message_id in ids:
                message = found.get(message_id)
                if message is None:
                    self.store.mark_unavailable(chat_id, message_id)
                    report["unavailable"] += 1
                elif message.date.astimezone(timezone.utc) < self.since:
                    report["before_since"] += 1
                else:
                    await self.capture(entity, chat_id, message, advance=False)
                    report["present"] += 1
        return report
