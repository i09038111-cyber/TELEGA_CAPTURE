#!/usr/bin/env python3
"""Collect forwarded channel posts from Telegram Saved Messages and review them locally."""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import stat
import re
import asyncio
from collections import defaultdict
from hashlib import sha256
from html import escape
import json
import mimetypes
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from telega_capture.config import Config, secure_local_auth_paths
from telega_capture.channel_rules import get_channel_rule, normalize_source, source_message_link
from telethon import TelegramClient, utils
sys.path.insert(0, str(Path(__file__).resolve().parent))
from rebuild_saved_posts import rebuild as rebuild_saved_posts


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".saved-review-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def atomic_jsonl(path: Path, records: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".learned-corrections-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            for record in records:
                stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def persist_confirmed_corrections(path: Path, parsed_path: Path, posts: list[dict],
                                  key: str, field_corrections: dict) -> bool:
    post = next((item for item in posts if item.get("key") == key), None)
    if not post or post.get("source_message_id") is None:
        return False
    try:
        message_id = int(post["source_message_id"])
    except (TypeError, ValueError):
        return False
    parsed = next((item for item in load_jsonl(parsed_path)
                   if item.get("source_message_id") is not None
                   and int(item["source_message_id"]) == message_id), None)
    if not parsed:
        return False
    legs = [dict(leg) for leg in parsed.get("legs") or []]
    if not legs:
        return False
    try:
        correction_indices = [int(raw_index) for raw_index in field_corrections]
    except (TypeError, ValueError):
        return False
    if any(index < 0 or index >= len(legs) for index in correction_indices):
        return False
    for raw_index, fields in field_corrections.items():
        index = int(raw_index)
        for name, value in fields.items():
            if name in {"event", "selection", "odds", "stake", "reported_status"}:
                legs[index][name] = value.strip() or None
    image_examples = [
        {
            "media_sha": attachment.get("sha256"),
            "ocr_text": attachment.get("ocr_text") or "",
            "ocr_alternates": [
                str(alt.get("text") or "")
                for alt in attachment.get("ocr_alternates") or []
                if isinstance(alt, dict) and alt.get("text")
            ],
            "highlighted_odds": attachment.get("highlighted_odds"),
        }
        for attachment in post.get("attachments") or []
        if str(attachment.get("mime") or "").startswith("image/")
        and attachment.get("sha256")
    ]
    existing = load_jsonl(path) if path.exists() else []
    by_index = {
        int(item.get("leg_index", 0)): item
        for item in existing
        if item.get("source_message_id") is not None
        and int(item["source_message_id"]) == message_id
    }
    kept = [
        item for item in existing
        if item.get("source_message_id") is None
        or int(item["source_message_id"]) != message_id
    ]
    for index, leg in enumerate(legs):
        prior = by_index.get(index, {})
        fields = dict(prior.get("fields") or {})
        for name in ("event", "selection", "odds", "stake", "reported_status"):
            value = leg.get(name)
            if value not in (None, "", "unknown"):
                fields[name] = str(value)
        kept.append({
            "source_message_id": message_id,
            "leg_index": index,
            "reviewed": True,
            "fields": fields,
            "learning_evidence": image_examples,
        })
    atomic_jsonl(path, kept)
    return True

def learned_corrections_path(output: Path, source: str) -> Path:
    rule = get_channel_rule(source)
    configured = rule.get("feedback_store")
    if configured:
        relative = Path(str(configured))
        if not relative.is_absolute() and ".." not in relative.parts:
            return output.parent / relative
    channel = re.sub(r"[^a-z0-9_-]", "", source.lstrip("@").casefold()) or "channel"
    return output.parent / "learned-corrections" / f"{channel}.jsonl"


def backfill_verified_reviews(root: Path) -> tuple[int, int]:
    migrated = 0
    skipped = 0
    folders = [root]
    if root.exists():
        folders.extend(path for path in root.iterdir() if path.is_dir())
    for folder in folders:
        posts_path = folder / "saved_posts.json"
        state_path = folder / "review_state.json"
        parsed_path = folder / "rebuilt.jsonl"
        if not (posts_path.is_file() and state_path.is_file() and parsed_path.is_file()):
            continue
        try:
            posts = json.loads(posts_path.read_text(encoding="utf-8"))
            state = json.loads(state_path.read_text(encoding="utf-8"))
            parsed = load_jsonl(parsed_path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if not isinstance(posts, list) or not parsed:
            continue
        source = str(parsed[0].get("source_label") or "")
        if not source:
            source = str(next((post.get("source_username") for post in posts
                               if isinstance(post, dict) and post.get("source_username")), ""))
        if not source:
            continue
        learned_path = learned_corrections_path(folder, source)
        learned_path.parent.mkdir(parents=True, exist_ok=True)
        if not learned_path.exists():
            atomic_jsonl(learned_path, [])
        for key, review in (state.get("reviews") or {}).items():
            if review.get("status") == "correct":
                saved = persist_confirmed_corrections(
                    learned_path, parsed_path, posts, key,
                    review.get("field_corrections") or {},
                )
                if saved:
                    migrated += 1
                else:
                    skipped += 1
    return migrated, skipped


def peer_id(value) -> int | None:
    try:
        return utils.get_peer_id(value) if value else None
    except (TypeError, ValueError):
        return None


def is_target_message(message, target_id: int, source_aliases: tuple[str, ...] = ()) -> bool:
    fwd = getattr(message, "fwd_from", None)
    origin_id = peer_id(getattr(fwd, "from_id", None)) if fwd else None
    saved_id = peer_id(getattr(message, "saved_peer_id", None))
    saved_id = saved_id if saved_id is not None else peer_id(getattr(message, "saved_from_peer", None))
    if target_id in (origin_id, saved_id):
        return True

    # Some older forwards lack peer IDs. Match their author only against the
    # requested source, never against a channel name hard-coded for one project.
    author = " ".join(str(x or "") for x in (
        getattr(fwd, "from_name", None) if fwd else None,
        getattr(message, "post_author", None),
    )).casefold()
    normalized_author = re.sub(r"[^a-zа-я0-9]", "", author)
    aliases = (
        re.sub(r"[^a-zа-я0-9]", "", str(alias or "").casefold())
        for alias in source_aliases
    )
    return any(alias and alias in normalized_author for alias in aliases)


def saved_source_peer_ids(message) -> set[int]:
    fwd = getattr(message, "fwd_from", None)
    return {value for obj in (
        getattr(fwd, "from_id", None),
        getattr(fwd, "saved_from_peer", None),
        getattr(message, "saved_peer_id", None),
        getattr(message, "saved_from_peer", None),
    ) if (value := peer_id(obj)) is not None}


def source_post_id(message) -> int | None:
    fwd = getattr(message, "fwd_from", None)
    original_id = getattr(fwd, "channel_post", None) if fwd else None
    if original_id is None:
        original_id = getattr(message, "saved_from_msg_id", None)
    try:
        return int(original_id) if original_id is not None else None
    except (TypeError, ValueError):
        return None


def post_signature(post: dict) -> tuple[str, tuple[str, ...]]:
    text = re.sub(r"\s+", " ", str(post.get("text") or "")).strip()
    attachments = post.get("attachments") or []
    media = tuple(sorted(
        str(item.get("sha256")) for item in attachments
        if isinstance(item, dict) and item.get("sha256")
    ))
    return text, media


def ensure_incremental_output_safe(output: Path, incremental: bool) -> None:
    """Refuse to replace an existing full collection with an incremental delta."""
    if incremental and (output / "saved_posts.json").is_file():
        raise FileExistsError(
            "Инкрементальный сбор перезаписал бы существующий saved_posts.json; "
            "укажи пустую папку через --output. Исходная база сохранена."
        )


def media_suffix(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    suffix = path.suffix.lower()
    return suffix if suffix and len(suffix) <= 10 else (mimetypes.guess_extension(mime) or ".bin")


def media_type(message, path: Path) -> str:
    if getattr(message, "photo", None):
        return "image/jpeg"
    document = getattr(message, "document", None)
    declared = getattr(document, "mime_type", None) if document else None
    if declared and declared != "application/octet-stream":
        return declared
    with path.open("rb") as stream:
        head = stream.read(16)
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def suffix_for_mime(mime: str, path: Path) -> str:
    suffix = mimetypes.guess_extension(mime) if mime else None
    return suffix or media_suffix(path)


def _require_allowed_source(source: str, expected_peer_id: int | None) -> dict:
    channel_rule = get_channel_rule(source)
    username, is_invite = utils.parse_username(source)
    if (
        channel_rule.get("excluded_from_processing")
        or (username and not is_invite and get_channel_rule(username).get("excluded_from_processing"))
        or (expected_peer_id is not None
            and get_channel_rule(expected_peer_id).get("excluded_from_processing"))
    ):
        raise RuntimeError(f"Channel is excluded from collection and review: {source}")
    return channel_rule


async def resolve_source(client, source: str, channel_rule: dict | None = None):
    """Resolve configured channels by their reviewed peer ID before display names."""
    peer_id_value = (channel_rule or {}).get("peer_id")
    if peer_id_value is not None:
        try:
            return await client.get_entity(int(peer_id_value))
        except (TypeError, ValueError, KeyError):
            pass

    try:
        return await client.get_entity(source)
    except (TypeError, ValueError):
        pass

    aliases = [source, *((channel_rule or {}).get("aliases") or [])]
    wanted = {
        normalize_source(alias)
        for alias in aliases
        if alias and not str(alias).lstrip().startswith("-100")
        and not str(alias).casefold().startswith("c/")
    }
    matches = {}
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        title = str(getattr(entity, "title", None) or getattr(dialog, "name", None) or "").strip()
        username = str(getattr(entity, "username", None) or "").strip().lstrip("@")
        if normalize_source(title) in wanted or normalize_source(username) in wanted:
            matches[utils.get_peer_id(entity)] = entity
    if len(matches) == 1:
        return next(iter(matches.values()))
    if len(matches) > 1:
        raise RuntimeError(f"Название канала «{source}» совпало с несколькими диалогами; укажите @username")
    raise RuntimeError(f"Канал «{source}» не найден. Для закрытого канала укажите точное название из списка чатов")


async def collect(config_path: Path, output: Path, source: str,
                 after_source_message_id: int | None = None,
                 after_saved_message_id: int | None = None,
                 baseline_signatures: dict[int, tuple[str, tuple[str, ...]]] | None = None,
                 session_override: Path | None = None, *,
                 expected_peer_id: int | None = None,
                 expected_account_id: int | None = None,
                 review_account_peer_ids: tuple[int, ...] = (),
                 ) -> tuple[list[dict], Path]:
    raise RuntimeError("CAPTURE_PROSPECTIVE_ROUTE_REQUIRED")
    channel_rule = _require_allowed_source(source, expected_peer_id)
    if not os.environ.get("TELEGRAM_API_ID") or not os.environ.get("TELEGRAM_API_HASH"):
        raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH не заданы в этом окне Termux")
    config = Config.read(config_path.expanduser())
    session_path = session_override.expanduser().resolve() if session_override else config.session
    if session_override and not session_path.is_file():
        raise FileNotFoundError(f"Account2 session file not found: {session_path}")
    session_file = session_path if str(session_path).endswith(".session") else Path(f"{session_path}.session")
    secure_local_auth_paths(config_path, session_file)
    output = output.expanduser().resolve()
    media_dir = output / "media"
    client = TelegramClient(
        str(session_path), int(os.environ["TELEGRAM_API_ID"]), os.environ["TELEGRAM_API_HASH"]
    )
    records: list[dict] = []
    review_records: list[dict] = []
    saved_message_count = 0
    matched_message_count = 0
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise RuntimeError("Telegram-сессия не авторизована")
        if session_override:
            me = await client.get_me()
            username = str(getattr(me, "username", None) or "")
            if username.casefold() != "ilya0591984":
                raise RuntimeError(
                    "Account2-сессия не подтвердила @Ilya0591984; "
                    "сбор остановлен (username=" + (username or "нет") + ")"
                )
        if expected_account_id is not None:
            me = await client.get_me()
            if getattr(me, "id", None) != expected_account_id:
                raise RuntimeError("Telegram-сессия не соответствует ожидаемому аккаунту")
        if expected_peer_id is None:
            target = await resolve_source(client, source, channel_rule)
        else:
            target = await client.get_entity(expected_peer_id)
        target_id = utils.get_peer_id(target)
        if expected_peer_id is not None and target_id != expected_peer_id:
            raise RuntimeError("Telegram вернул канал с другим peer ID")
        if get_channel_rule(target_id).get("excluded_from_processing"):
            raise RuntimeError(f"Channel is excluded from collection and review: {source}")
        media_dir.mkdir(parents=True, exist_ok=True)
        source_username = str(getattr(target, "username", None) or (f"c/{target.id}" if getattr(target, "id", None) else source.lstrip("@")))
        source_name = str(getattr(target, "title", None) or source_username)
        source_aliases = tuple(dict.fromkeys(
            [source_name, source_username, source, *(channel_rule.get("aliases") or [])]
        ))
        groups: list[list] = []
        by_album: dict[tuple, list] = {}
        review_messages = []
        review_scope = set(review_account_peer_ids)
        async for message in client.iter_messages("me", reverse=True):
            saved_message_count += 1
            if expected_peer_id is None:
                if not is_target_message(message, target_id, source_aliases):
                    continue
            else:
                observed_ids = saved_source_peer_ids(message)
                # Telegram can use the account or the anonymous saved-dialog ID
                # when the original source is unavailable.
                unknown_peer = not observed_ids - {expected_account_id, 2666000}
                if review_scope and (
                    len(observed_ids) > 1
                    or (unknown_peer and getattr(message, "fwd_from", None))
                ):
                    reason = "unknown_peer" if unknown_peer else "conflicting_peers"
                    review_messages.append((message, observed_ids, reason))
                if observed_ids != {target_id}:
                    continue
            matched_message_count += 1
            grouped_id = getattr(message, "grouped_id", None)
            key = (grouped_id, target_id) if grouped_id else None
            if key and key in by_album:
                by_album[key].append(message)
            else:
                group = [message]
                groups.append(group)
                if key:
                    by_album[key] = group

        if after_source_message_id is not None or after_saved_message_id is not None:
            new_groups = []
            for group in groups:
                first = group[0]
                source_id = source_post_id(first)
                saved_ids = [int(message.id) for message in group]
                source_is_new = (
                    after_source_message_id is None
                    or (source_id is not None and source_id > after_source_message_id)
                )
                saved_is_new = (
                    after_saved_message_id is None
                    or any(saved_id > after_saved_message_id for saved_id in saved_ids)
                )
                if source_is_new and saved_is_new:
                    new_groups.append(group)
            groups = new_groups
            matched_message_count = sum(len(group) for group in groups)
            if after_source_message_id is not None:
                print(f"Фильтр новых постов: source_message_id > {after_source_message_id}", flush=True)
            if after_saved_message_id is not None:
                print(f"Фильтр новых сохранений: saved_message_id > {after_saved_message_id}", flush=True)
        total = len(groups)
        albums = sum(1 for group in groups if len(group) > 1)
        merged_messages = matched_message_count - total
        print(
            f"Сообщений в Избранном: {saved_message_count}; "
            f"совпало с каналом: {matched_message_count}; "
            f"карточек постов: {total}; альбомов объединено: {albums}; "
            f"дополнительных сообщений в альбомах: {merged_messages}",
            flush=True,
        )
        for message, observed_ids, reason in review_messages:
            review_records.append({
                "saved_message_id": message.id,
                "grouped_id": getattr(message, "grouped_id", None),
                "date": message.date.isoformat() if message.date else None,
                "source_message_id": source_post_id(message),
                "observed_peer_ids": sorted(observed_ids),
                "review_reason": reason,
                "forwarded_author": getattr(getattr(message, "fwd_from", None), "from_name", None),
                "text": message.message or "",
                "has_media": bool(message.media),
                "attachments": [],
            })
        if review_scope:
            atomic_json(output / "review_required.json", review_records)

        for index, group in enumerate(groups, 1):
            first = group[0]
            fwd = getattr(first, "fwd_from", None)
            original_id = source_post_id(first)
            key_seed = f"{source}:{original_id or ''}:" + ",".join(str(m.id) for m in group)
            post_key = sha256(key_seed.encode()).hexdigest()[:20]
            post_caption = "\n\n".join(
                (m.message or "").strip() for m in group if (m.message or "").strip()
            )
            attachments = []
            for message in group:
                if not message.media:
                    continue
                temp = await client.download_media(message, file=str(media_dir / f"tmp-{message.id}"))
                if not temp:
                    continue
                temp_path = Path(temp)
                if not temp_path.is_file():
                    continue
                digest = sha256(temp_path.read_bytes()).hexdigest()
                mime = media_type(message, temp_path)
                final = media_dir / f"{digest}{suffix_for_mime(mime, temp_path)}"
                if final.exists():
                    temp_path.unlink(missing_ok=True)
                else:
                    temp_path.replace(final)
                attachment = {"sha256": digest, "filename": final.name, "mime": mime}
                if mime.startswith("image/"):
                    attachment.update(run_ocr(final, source, post_caption))
                attachments.append(attachment)
            records.append({
                "key": post_key,
                "source_username": source_username,
                "source_name": source_name,
                **({"source_peer_id": target_id} if expected_peer_id is not None else {}),
                "saved_message_ids": [m.id for m in group],
                "source_message_id": original_id,
                "source_date": (
                    fwd.date.isoformat() if fwd and getattr(fwd, "date", None)
                    else getattr(first, "saved_from_date", None).isoformat()
                    if getattr(first, "saved_from_date", None) else None
                ),
                "date": first.date.isoformat() if first.date else None,
                "text": post_caption,
                "attachments": attachments,
            })
            if index == 1 or index % 10 == 0 or index == total:
                print(f"Посты обработаны: {index}/{total}", flush=True)
    finally:
        await client.disconnect()

    if baseline_signatures:
        kept = []
        known_signatures = set(baseline_signatures.values())
        duplicate_count = 0
        for record in records:
            source_id = record.get("source_message_id")
            signature = post_signature(record)
            prior = baseline_signatures.get(int(source_id)) if source_id is not None else None
            if prior == signature or (source_id is None and signature in known_signatures):
                duplicate_count += 1
                continue
            if prior is not None and prior != signature:
                revision_seed = json.dumps(signature, ensure_ascii=False, separators=(",", ":"))
                record["source_revision_id"] = sha256(revision_seed.encode("utf-8")).hexdigest()[:16]
            kept.append(record)
        records = kept
        if duplicate_count:
            print(f"Повторных исходных постов пропущено: {duplicate_count}", flush=True)
    if not records:
        print(f"Новых или изменённых постов канала {source} не найдено.", flush=True)
        if expected_peer_id is not None:
            atomic_json(output / "saved_posts.json", [])
        return [], output
    posts_path = output / "saved_posts.json"
    atomic_json(posts_path, records)
    state_path = output / "review_state.json"
    if not state_path.exists():
        atomic_json(state_path, {"reviews": {}})
    return records, output


def _orange_box_selected_odds(path: Path, executable: str, language: str) -> str | None:
    """OCR each separate orange-marked price region and accept one unique coefficient."""
    try:
        from collections import deque
        from PIL import Image, ImageOps
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return None

    image.thumbnail((900, 900))
    width, height = image.size
    if width < 60 or height < 40:
        return None

    pixels = image.load()
    mask = bytearray(width * height)
    for y in range(height):
        offset = y * width
        for x in range(width):
            red, green, blue = pixels[x, y]
            if red >= 190 and 45 <= green <= 185 and blue <= 125 and red > green * 1.2 and red > blue * 1.35:
                mask[offset + x] = 1

    seen = bytearray(width * height)
    prices = set()
    for start_index, marked in enumerate(mask):
        if not marked or seen[start_index]:
            continue
        queue = deque([start_index])
        seen[start_index] = 1
        min_x = max_x = start_index % width
        min_y = max_y = start_index // width
        count = 0
        while queue:
            index = queue.popleft()
            x, y = index % width, index // width
            count += 1
            min_x, max_x = min(min_x, x), max(max_x, x)
            min_y, max_y = min(min_y, y), max(max_y, y)
            for dy in (-1, 0, 1):
                ny = y + dy
                if ny < 0 or ny >= height:
                    continue
                row = ny * width
                for dx in (-1, 0, 1):
                    nx = x + dx
                    if dx == 0 and dy == 0 or nx < 0 or nx >= width:
                        continue
                    neighbor = row + nx
                    if mask[neighbor] and not seen[neighbor]:
                        seen[neighbor] = 1
                        queue.append(neighbor)

        box_width, box_height = max_x - min_x + 1, max_y - min_y + 1
        if (count < 8 or box_width < 18 or box_height < 9
                or box_width > width * 0.55 or box_height > height * 0.16
                or not 0.65 <= box_width / box_height <= 10):
            continue
        # Include the outline and a small margin; the numeric crop is enlarged
        # before OCR to preserve the narrow coefficient font.
        crop = image.crop((
            max(0, min_x - 2), max(0, min_y - 2),
            min(width, max_x + 3), min(height, max_y + 3),
        ))
        crop = crop.resize((crop.width * 7, crop.height * 7))
        with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
            crop.save(tmp.name)
            result = subprocess.run(
                [executable, tmp.name, "stdout", "-l", language, "--psm", "7",
                 "-c", "tessedit_char_whitelist=0123456789.,"],
                capture_output=True, text=True,
            )
        if result.returncode:
            continue
        for raw in re.findall(r"(?<!\d)(\d{1,2}[.,]\d{1,3})(?!\d)", result.stdout):
            try:
                value = float(raw.replace(",", "."))
            except ValueError:
                continue
            if 1.01 <= value <= 100:
                prices.add(f"{value:.3f}".rstrip("0").rstrip("."))

    return next(iter(prices)) if len(prices) == 1 else None


def _caption_team_total_price(tsv_text: str, caption: str) -> str | None:
    """Match a Goodzon team-total caption to its line and price cells in bookmaker OCR."""
    caption_norm = re.sub(r"[^a-zа-я0-9.,]+", " ", caption.casefold()).strip()
    line_match = re.search(
        r"(?i)\b(?:итб|итм|тб|тм|больше|меньше|over|under|б|м)\s*(\d{1,2}[.,]\d{1,2})",
        caption,
    )
    if not line_match or not re.search(r"(?i)\b(?:итб|итм|ит\s+)", caption):
        return None
    cue = line_match.group(0).casefold()
    is_over = bool(re.search(r"(?i)\b(?:итб|тб|больше|over|б)\b", cue))
    is_under = bool(re.search(r"(?i)\b(?:итм|тм|меньше|under|м)\b", cue))
    if is_over == is_under:
        return None
    try:
        target_line = float(line_match.group(1).replace(",", "."))
    except ValueError:
        return None

    tokens = []
    for row in tsv_text.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        raw = cols[11].strip()
        try:
            left, top, width, height = map(int, cols[6:10])
            confidence = float(cols[10])
        except (ValueError, TypeError):
            continue
        if confidence < 15 or not raw:
            continue
        tokens.append({
            "text": raw.casefold().strip(" .,:;"),
            "left": left, "top": top, "width": width, "height": height,
        })
    if not tokens:
        return None

    # The caption uses «Аякс», while bookmaker screenshots spell the team «Ajax».
    aliases = {"аякс": "ajax", "ajax": "ajax"}
    wanted_aliases = {
        normalized for name, normalized in aliases.items()
        if name in caption_norm
    }
    team_headers = []
    for token in tokens:
        if token["text"] != "team":
            continue
        nearby_totals = [
            other for other in tokens
            if "total" in other["text"]
            and abs(other["top"] - token["top"]) <= max(30, token["height"])
            and other["left"] >= token["left"]
        ]
        if not nearby_totals:
            continue
        totals = min(nearby_totals, key=lambda other: abs(other["top"] - token["top"]))
        team_headers.append({
            "left": token["left"],
            "top": min(token["top"], totals["top"]),
        })
    team_headers.sort(key=lambda header: header["left"])
    if not team_headers:
        return None

    matched_headers = []
    for index, header in enumerate(team_headers):
        section_end = (
            team_headers[index + 1]["left"]
            if index + 1 < len(team_headers)
            else max(token["left"] + token["width"] for token in tokens)
        )
        has_caption_team = any(
            any(
                alias in token["text"]
                # Low-resolution team labels may have one mistaken leading
                # glyph (e.g. "MJAXAMSTERDAM" for "AJAX AMSTERDAM").
                or (len(alias) >= 4 and alias[-3:] in token["text"])
                for alias in wanted_aliases
            )
            and header["left"] - 10 <= token["left"] < section_end
            and header["top"] <= token["top"] <= header["top"] + max(
                65, int(max(item["top"] for item in tokens) * 0.15)
            )
            for token in tokens
        )
        if has_caption_team or (not wanted_aliases and len(team_headers) == 1):
            matched_headers.append((header, section_end))
    if len(matched_headers) != 1:
        return None

    header, section_end = matched_headers[0]
    line_tokens = []
    for token in tokens:
        raw = token["text"].replace(",", ".")
        if not re.fullmatch(r"\d{1,2}\.\d{1,2}", raw):
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if (abs(value - target_line) < 0.001
                and header["left"] <= token["left"] < section_end
                and token["top"] > header["top"] + 10):
            line_tokens.append(token)
    if len(line_tokens) != 1:
        return None

    line = line_tokens[0]
    center_y = line["top"] + line["height"] / 2
    odds = []
    for token in tokens:
        raw = token["text"].replace(",", ".")
        if not re.fullmatch(r"\d{1,2}\.\d{2,3}", raw):
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if (1.01 <= value <= 100
                and line["left"] + line["width"] < token["left"] < section_end
                and abs(token["top"] + token["height"] / 2 - center_y)
                    <= max(12, line["height"])):
            odds.append(token)
    odds.sort(key=lambda token: token["left"])
    if len(odds) != 2:
        return None
    return odds[0 if is_over else 1]["text"].replace(",", ".")


def _selected_price_from_filled_cells(
    path: Path, executable: str, language: str
) -> str | None:
    """Find compact dark/vivid odds cells, then OCR only the number inside each cell."""
    try:
        from PIL import Image, ImageChops, ImageFilter, ImageOps, ImageStat
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return None

    width, height = image.size
    if width < 80 or height < 40:
        return None
    hsv = image.convert("HSV")
    _, saturation, value = hsv.split()
    dark = value.point(lambda pixel: 255 if pixel <= 145 else 0)
    vivid_sat = saturation.point(lambda pixel: 255 if pixel >= 70 else 0)
    vivid_value = value.point(lambda pixel: 255 if pixel >= 90 else 0)
    vivid = ImageChops.darker(vivid_sat, vivid_value)
    mask_image = ImageChops.lighter(dark, vivid)
    mask_image = mask_image.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))
    mask_pixels = mask_image.load()
    min_run = max(28, int(width * 0.015))
    row_runs = []
    for y in range(height):
        x = 0
        while x < width:
            if mask_pixels[x, y] == 0:
                x += 1
                continue
            left = x
            while x < width and mask_pixels[x, y] != 0:
                x += 1
            if x - left >= min_run:
                row_runs.append((y, left, x - 1))

    groups = []
    for y, left, right in row_runs:
        match = next(
            (group for group in reversed(groups)
             if y - group[-1][0] <= 4
             and min(right, group[0][2]) - max(left, group[0][1]) + 1
                 >= 0.55 * min(right - left + 1, group[0][2] - group[0][1] + 1)),
            None,
        )
        if match is None:
            groups.append([(y, left, right)])
        else:
            match.append((y, left, right))

    boxes = []
    for group in groups:
        top = min(run[0] for run in group)
        bottom = max(run[0] for run in group) + 1
        left = min(run[1] for run in group)
        right = max(run[2] for run in group) + 1
        box_width, box_height = right - left, bottom - top
        if (box_width > width * 0.80 or box_height > height * 0.14
                or box_height < max(8, int(height * 0.01))
                or not 1.3 <= box_width / box_height <= 18):
            continue
        density = ImageStat.Stat(mask_image.crop((left, top, right, bottom))).mean[0] / 255
        if density >= 0.45:
            boxes.append((density, left, top, right, bottom))
    boxes.sort(reverse=True)
    boxes = boxes[:12]

    found = []
    for _, left, top, right, bottom in boxes:
        crop = image.crop((
            max(0, left - 2), max(0, top - 2),
            min(width, right + 2), min(height, bottom + 2),
        ))
        candidates = [crop]
        if crop.height and crop.width / crop.height >= 6:
            # Wide highlighted rows include the pick text on the left and
            # the odds on the right. OCR that price cell first.
            candidates.insert(
                0, crop.crop((int(crop.width * 0.55), 0, crop.width, crop.height))
            )
        for candidate in candidates:
            if candidate.width < 12 or candidate.height < 8:
                continue
            candidate = candidate.resize((candidate.width * 6, candidate.height * 6))
            if ImageStat.Stat(candidate.convert("L")).mean[0] < 145:
                candidate = ImageOps.invert(candidate)
            values = set()
            with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
                candidate.save(tmp.name)
                for psm in ("7", "6"):
                    result = subprocess.run(
                        [executable, tmp.name, "stdout", "-l", language, "--psm", psm,
                         "-c", "tessedit_char_whitelist=0123456789.,"],
                        capture_output=True, text=True,
                    )
                    if result.returncode:
                        continue
                    for raw in re.findall(r"(?<!\d)(\d{1,2}[.,]\d{1,3})(?!\d)", result.stdout):
                        try:
                            value = float(raw.replace(",", "."))
                        except ValueError:
                            continue
                        if 1.01 <= value <= 100:
                            values.add(f"{value:.3f}".rstrip("0").rstrip("."))
                    if len(values) == 1:
                        break
            if len(values) == 1:
                found.append(next(iter(values)))
                break
    return found[0] if len(found) == 1 else None


def _goodzon_selected_price(
    path: Path, executable: str, language: str, caption: str = ""
) -> str | None:
    """Read only the selected odds from a Goodzon bookmaker screenshot."""
    try:
        from PIL import Image, ImageEnhance, ImageOps
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return None

    width, height = image.size
    longest = max(width, height)
    scale = 3 if longest <= 900 else 2 if longest <= 1400 else 1
    if scale > 1:
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        image = image.resize((width * scale, height * scale), resampling)

    temp_path = None
    enhanced_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            temp_path = Path(tmp.name)
        image.save(temp_path)

        ocr = subprocess.run(
            [executable, str(temp_path), "stdout", "-l", language, "--psm", "6", "tsv"],
            capture_output=True, text=True,
        )
        value = None
        if ocr.returncode == 0:
            value = _caption_team_total_price(ocr.stdout, caption)
            if not value:
                value = _selected_price_by_cell_contrast(temp_path, ocr.stdout)
            if not value:
                value = _selected_price_from_filled_cells(temp_path, executable, language)

        if not value:
            # PSM 3 recovers small odds cells missed by the block-layout OCR.
            # The selected fill is enough to choose the coefficient even if
            # the team/market text in the post is absent or garbled.
            enhanced = ImageEnhance.Contrast(image).enhance(1.8)
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                enhanced_path = Path(tmp.name)
            enhanced.save(enhanced_path)
            enhanced_ocr = subprocess.run(
                [executable, str(enhanced_path), "stdout", "-l", language,
                 "--psm", "3", "tsv"],
                capture_output=True, text=True,
            )
            if enhanced_ocr.returncode == 0:
                value = _caption_team_total_price(enhanced_ocr.stdout, caption)
                if not value:
                    value = _selected_price_by_cell_contrast(
                        temp_path, enhanced_ocr.stdout
                    )

        if not value:
            value = _orange_box_selected_odds(path, executable, language)
        return value
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)
        if enhanced_path:
            enhanced_path.unlink(missing_ok=True)
def _selected_price_by_cell_contrast(path: Path, tsv_text: str) -> str | None:
    """Choose an odds token only when its surrounding cell is visibly selected."""
    try:
        from PIL import Image, ImageOps
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return None

    width, height = image.size
    pixels = image.load()
    scores: dict[str, float] = {}
    for row in tsv_text.splitlines()[1:]:
        cols = row.split("\t")
        if len(cols) < 12:
            continue
        raw = cols[11].strip().replace(",", ".")
        if not re.fullmatch(r"\d{1,2}\.\d{1,3}", raw):
            continue
        try:
            value = float(raw)
            confidence = float(cols[10])
            left, top, token_width, token_height = map(int, cols[6:10])
        except (ValueError, TypeError):
            continue
        if not 1.01 <= value <= 100 or confidence < 20 or token_width < 4 or token_height < 4:
            continue

        # Sample the cell fill around the odds, excluding the printed digits.
        margin_x = max(5, min(12, token_width // 3))
        margin_y = max(4, min(10, token_height // 4))
        x0, y0 = max(0, left - margin_x), max(0, top - margin_y)
        x1, y1 = min(width, left + token_width + margin_x), min(height, top + token_height + margin_y)
        excluded = (left - 1, top - 1, left + token_width + 1, top + token_height + 1)
        luminance = []
        saturation = []
        for y in range(y0, y1):
            for x in range(x0, x1):
                if excluded[0] <= x < excluded[2] and excluded[1] <= y < excluded[3]:
                    continue
                red, green, blue = pixels[x, y]
                luminance.append(0.2126 * red + 0.7152 * green + 0.0722 * blue)
                maximum, minimum = max(red, green, blue), min(red, green, blue)
                saturation.append((maximum - minimum) / maximum if maximum else 0.0)
        if not luminance:
            continue
        luminance.sort()
        saturation.sort()
        median_lum = luminance[len(luminance) // 2]
        median_sat = saturation[len(saturation) // 2]
        key = f"{value:.3f}".rstrip("0").rstrip(".")
        score = 255 - median_lum + 100 * median_sat
        scores[key] = max(scores.get(key, 0.0), score)

    if not scores:
        return None
    ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
    # A lone OCR number is not enough: require evidence of a dark or vivid
    # selected fill. With several prices, require a clearly stronger cell.
    if ranked[0][1] < 90:
        return None
    if len(ranked) == 1 or ranked[0][1] - ranked[1][1] >= 25:
        return ranked[0][0]
    return None
def _tt_elite_selected_odds(path: Path, executable: str, language: str) -> str | None:
    """Read odds from the light-filled selected market cell in TT Elite screenshots."""
    try:
        from PIL import Image, ImageOps, ImageFilter
        image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    except (ImportError, OSError, ValueError):
        return None

    image.thumbnail((1000, 1000))
    width, height = image.size
    if width < 80 or height < 60:
        return None

    # The selected market cell is light on the app's dark board. Close small
    # dark letter gaps so each highlighted cell becomes a single OCR region.
    gray = image.convert("L")
    mask = gray.point(lambda value: 255 if value >= 195 else 0)
    mask = mask.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(5))
    pixels = mask.load()
    min_run = max(75, int(width * 0.17))
    row_runs = []
    for y in range(height):
        x = 0
        while x < width:
            if pixels[x, y] == 0:
                x += 1
                continue
            x1 = x
            while x < width and pixels[x, y] != 0:
                x += 1
            if x - x1 >= min_run:
                row_runs.append((y, x1, x - 1))

    # Group near-identical horizontal spans across rows into candidate cells.
    groups = []
    for y, x1, x2 in row_runs:
        match = next((group for group in reversed(groups)
                      if y - group[-1][0] <= 4
                      and min(x2, group[0][2]) - max(x1, group[0][1]) + 1
                          >= 0.55 * min(x2 - x1 + 1, group[0][2] - group[0][1] + 1)),
                     None)
        if match is None:
            groups.append([(y, x1, x2)])
        else:
            match.append((y, x1, x2))

    cells = []
    for group in groups:
        ys = [row[0] for row in group]
        left = min(row[1] for row in group)
        right = max(row[2] for row in group) + 1
        top, bottom = min(ys), max(ys) + 1
        cell_width, cell_height = right - left, bottom - top
        if (cell_height < max(16, int(height * 0.018))
                or not 2.0 <= cell_width / cell_height <= 10.0
                or cell_width > width * 0.85):
            continue
        cells.append((left, top, right, bottom))

    found = []
    for left, top, right, bottom in cells:
        cell_width, cell_height = right - left, bottom - top
        # Odds sit at the right edge of the selected option; crop that area
        # so handicap/total numbers on the left are not mistaken for odds.
        crop = image.crop((
            left + int(cell_width * 0.62),
            top + max(1, int(cell_height * 0.12)),
            right - 1,
            bottom - 1,
        ))
        if crop.width < 10 or crop.height < 8:
            continue
        crop = crop.resize((crop.width * 5, crop.height * 5))
        with tempfile.NamedTemporaryFile(suffix=".png") as tmp:
            crop.save(tmp.name)
            result = subprocess.run(
                [executable, tmp.name, "stdout", "-l", language, "--psm", "7",
                 "-c", "tessedit_char_whitelist=0123456789.,"],
                capture_output=True, text=True,
            )
        values = set()
        if result.returncode == 0:
            for raw in re.findall(r"(?<!\d)(\d{1,2}[.,]\d{1,3})(?!\d)", result.stdout):
                try:
                    value = float(raw.replace(",", "."))
                except ValueError:
                    continue
                if 1.01 <= value <= 100:
                    values.add(f"{value:.3f}".rstrip("0").rstrip("."))
        if len(values) == 1:
            found.append(next(iter(values)))

    # If more than one selected cell produces odds, leave the card ambiguous.
    return found[0] if len(found) == 1 else None

def run_ocr(path: Path, source: str = "", caption_text: str = "") -> dict:
    executable = shutil.which("tesseract")
    if not executable:
        return {"ocr_text": "", "ocr_confidence": None, "ocr_note": "Tesseract в Termux не найден"}
    try:
        langs = subprocess.run([executable, "--list-langs"], capture_output=True, text=True, check=True).stdout.splitlines()[1:]
        language = "rus+eng" if "rus" in langs and "eng" in langs else ("rus" if "rus" in langs else "eng" if "eng" in langs else None)
        if not language:
            return {"ocr_text": "", "ocr_confidence": None, "ocr_note": "Не установлены языки rus/eng для Tesseract"}
        result = subprocess.run([executable, str(path), "stdout", "-l", language], capture_output=True, text=True)
        if result.returncode:
            return {"ocr_text": "", "ocr_confidence": None, "ocr_note": "Ошибка OCR; изображение оставлено для ручной проверки"}
        alternates = []
        for psm in (11, 12):
            alternate = subprocess.run(
                [executable, str(path), "stdout", "-l", language, "--psm", str(psm)],
                capture_output=True, text=True,
            )
            if alternate.returncode == 0 and alternate.stdout.strip():
                alternates.append({"text": alternate.stdout.strip(), "psm": psm})
        tsv = subprocess.run([executable, str(path), "stdout", "-l", language, "tsv"], capture_output=True, text=True)
        confidence = []
        if tsv.returncode == 0:
            for line in tsv.stdout.splitlines()[1:]:
                cols = line.split("\t")
                if len(cols) >= 11 and cols[10].strip():
                    try:
                        score = float(cols[10])
                        if score >= 0:
                            confidence.append(score)
                    except ValueError:
                        pass
        highlighted_odds = None
        odds_strategy = get_channel_rule(source).get("odds_strategy")
        if odds_strategy == "selected_light_market_cell_right_edge":
            highlighted_odds = _tt_elite_selected_odds(path, executable, language)
        elif odds_strategy == "orange_box_selected_odds":
            highlighted_odds = _orange_box_selected_odds(path, executable, language)
        elif odds_strategy == "selected_price_by_cell_contrast":
            highlighted_odds = _goodzon_selected_price(
                path, executable, language, caption_text
            )
        return {
            "ocr_text": result.stdout.strip(),
            "highlighted_odds": highlighted_odds,
            "ocr_alternates": alternates,
            "ocr_confidence": round(sum(confidence) / len(confidence)) if confidence else None,
            "ocr_note": "",
        }
    except (OSError, subprocess.SubprocessError):
        return {"ocr_text": "", "ocr_confidence": None, "ocr_note": "Ошибка OCR; изображение оставлено для ручной проверки"}

def refresh_profile_image_odds(
    output: Path, source: str, parsed_path: Path | None = None
) -> int:
    """Re-read selected-price regions from already collected images without Telegram."""
    rule = get_channel_rule(source)
    strategy = rule.get("odds_strategy")
    if not strategy:
        return 0
    executable = shutil.which("tesseract")
    if not executable:
        return 0
    try:
        langs = subprocess.run(
            [executable, "--list-langs"], capture_output=True, text=True, check=True
        ).stdout.splitlines()[1:]
    except (OSError, subprocess.SubprocessError):
        return 0
    language = "rus+eng" if "rus" in langs and "eng" in langs else (
        "rus" if "rus" in langs else "eng" if "eng" in langs else None
    )
    if not language:
        return 0

    posts_path = output / "saved_posts.json"
    try:
        posts = json.loads(posts_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return 0
    unresolved_ids = None
    if parsed_path and parsed_path.is_file():
        parsed_records = load_jsonl(parsed_path)
        unresolved_ids = {
            int(record["source_message_id"])
            for record in parsed_records
            if record.get("source_message_id") is not None and needs_review(record)
        }
        try:
            review_state = json.loads((output / "review_state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError):
            review_state = {}
        verified_keys = {
            key for key, value in (review_state.get("reviews") or {}).items()
            if value.get("status") == "correct"
        }
        verified_ids = {
            int(post["source_message_id"])
            for post in posts if isinstance(posts, list)
            if post.get("key") in verified_keys and post.get("source_message_id") is not None
        }
        unresolved_ids.difference_update(verified_ids)

    jobs = []
    for post in posts if isinstance(posts, list) else []:
        source_message_id = post.get("source_message_id")
        if (unresolved_ids is not None and source_message_id is not None
                and int(source_message_id) not in unresolved_ids):
            continue
        caption = str(post.get("text") or "")
        caption_has_odds = bool(re.search(
            r"(?i)\b(?:за|кф|кэф|коэффициент)\s*[:：]?\s*\d+[.,]\d{1,3}\b",
            caption,
        ))
        for attachment in post.get("attachments") or []:
            if not str(attachment.get("mime") or "").startswith("image/") or caption_has_odds:
                continue
            # Re-run once with the current Goodzon visual-reader version; this
            # refreshes cached misses and values from older, weaker heuristics.
            if (strategy == "selected_price_by_cell_contrast"
                    and attachment.get("highlighted_odds_version") == 5):
                continue
            if (strategy != "selected_price_by_cell_contrast"
                    and attachment.get("highlighted_odds")):
                continue
            filename = attachment.get("filename")
            if not filename:
                continue
            image_path = output / "media" / str(filename)
            if image_path.is_file():
                jobs.append((post, attachment, image_path))

    updated = 0
    total = len(jobs)
    for index, (post, attachment, image_path) in enumerate(jobs, 1):
        if strategy == "orange_box_selected_odds":
            value = _orange_box_selected_odds(image_path, executable, language)
        elif strategy == "selected_light_market_cell_right_edge":
            value = _tt_elite_selected_odds(image_path, executable, language)
        elif strategy == "selected_price_by_cell_contrast":
            value = _goodzon_selected_price(
                image_path, executable, language, str(post.get("text") or "")
            )
        else:
            continue
        attachment["highlighted_odds"] = value
        if strategy == "selected_price_by_cell_contrast":
            attachment["highlighted_odds_version"] = 5
        updated += 1
        if index == 1 or index % 5 == 0 or index == total:
            print(f"Проверка коэффициентов на изображениях: {index}/{total}", flush=True)
            atomic_json(posts_path, posts)
    if total == 0:
        print("Новых изображений для проверки коэффициентов нет.", flush=True)
    atomic_json(posts_path, posts)
    return updated


def load_jsonl(path: Path) -> list[dict]:
    records = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_number}: ожидался JSON-объект")
        records.append(value)
    return records


def is_status_odds_only_source(record: dict) -> bool:
    source = record.get("source_label") or record.get("source_chat_id") or ""
    rule = get_channel_rule(source)
    if "status_odds_only" in str(rule.get("result_mode") or ""):
        return True
    normalized = normalize_source(source)
    return normalized in {"cupistrade", "infinitybets"}


def _status_and_odds_missing(record: dict) -> bool:
    legs = record.get("legs") or []
    return not legs or any(not leg.get("odds") for leg in legs)


def cupis_review_diagnostics(record: dict) -> dict:
    legs = record.get("legs") or []
    leg = legs[0] if legs else {}
    status = leg.get("reported_status") or record.get("reported_status")
    odds = leg.get("odds")
    source = record.get("source_label") or record.get("source_chat_id") or ""
    if (get_channel_rule(source).get("parser_profile") == "antigol_daily_report"
            and leg.get("source_bet_id") is not None):
        missing = []
        if status not in {"WIN", "LOSS", "REFUND"}:
            missing.append("статус")
        if not odds:
            missing.append("коэффициент")
        return {
            "status": status if status in {"WIN", "LOSS", "REFUND"} else "не указан",
            "event": None,
            "selection": None,
            "odds": odds or "не распознан",
            "missing": missing,
        }
    event = leg.get("event")
    selection = leg.get("selection")
    warnings = [str(w) for w in leg.get("warnings") or []]
    status_conflict = any(
        re.search(r"(?i)(?:conflicting.*status|conflicting outcome marker|статус.*конфликт)",
                  warning)
        for warning in warnings
    )
    settled = status in {"WIN", "REFUND", "LOSS"}
    missing = []
    if not odds:
        missing.append("коэффициент")
    if not settled:
        source = re.sub(r"[^a-zа-я0-9]", "", str(
            record.get("source_label") or record.get("source_chat_id") or ""
        ).casefold())
        if source == "infinitybets":
            missing.append("статус")
        else:
            if not event:
                missing.append("матч")
            if not selection:
                missing.append("исход")
    if status_conflict:
        missing.append("конфликт статуса")
    return {
        "status": status if settled else ("конфликт маркеров" if status_conflict else "не указан"),
        "event": event or "не распознан",
        "selection": selection or "не распознан",
        "odds": odds or "не распознан",
        "missing": missing,
    }


def _status_odds_missing_fields(record: dict) -> list[str]:
    missing = []
    source = record.get("source_label") or record.get("source_chat_id") or ""
    profile = get_channel_rule(source).get("parser_profile")
    for leg in record.get("legs") or []:
        status = leg.get("reported_status") or record.get("reported_status")
        if not leg.get("odds"):
            missing.append("odds")
        if status not in {"WIN", "LOSS", "REFUND"}:
            if profile == "antigol_daily_report" and leg.get("source_bet_id") is not None:
                missing.append("reported_status")
            else:
                if not leg.get("event"):
                    missing.append("event")
                if not leg.get("selection"):
                    missing.append("selection")
        for warning in leg.get("warnings") or []:
            if re.search(r"(?i)(?:odds|коэф|коэффициент|outcome marker|статус|результат)", str(warning)):
                missing.append("warning")
    return missing


def needs_review(record: dict) -> bool:
    legs = record.get("legs") or []
    if is_status_odds_only_source(record):
        source = record.get("source_label") or record.get("source_chat_id") or ""
        if get_channel_rule(source).get("parser_profile") == "tokarev_coupon":
            return bool(record.get("review_needed_fields") or _status_odds_missing_fields(record))
        return bool(_status_odds_missing_fields(record))
    missing = any(not leg.get(field) for leg in legs for field in ("event", "selection", "odds"))
    warnings = any(leg.get("warnings") for leg in legs)
    return bool(record.get("review_needed") or record.get("review_needed_fields") or missing or warnings)


def has_unresolved_required_fields(record: dict | None) -> bool:
    if not record:
        return True
    if is_status_odds_only_source(record):
        return bool(_status_odds_missing_fields(record))
    if record.get("review_needed_fields"):
        return True
    return any(
        not leg.get(field)
        for leg in record.get("legs") or []
        for field in ("event", "selection", "odds")
    )


def ambiguous_posts(posts: list[dict], parsed_path: Path, state: dict, extra_review_ids: set[int] | None = None) -> list[dict]:
    review_map = state.get("reviews", {})
    parsed_records = load_jsonl(parsed_path)
    records_by_id = {
        int(record["source_message_id"]): record
        for record in parsed_records
        if record.get("source_message_id") is not None
    }
    ambiguous_ids = {
        message_id for message_id, record in records_by_id.items()
        if needs_review(record)
    }
    ambiguous_ids.update(extra_review_ids or set())
    result = []
    for post in posts:
        if post.get("source_message_id") is None:
            continue
        message_id = int(post["source_message_id"])
        if message_id not in ambiguous_ids:
            continue
        # "Проверено" is an explicit user decision; do not reopen that card
        # because an optional or parser-derived field is still marked unresolved.
        if review_map.get(post.get("key"), {}).get("status") == "correct":
            continue
        entry = dict(post)
        record = records_by_id.get(message_id)
        if record:
            entry["_parsed_record"] = record
        if record and is_status_odds_only_source(record):
            entry["_review_diagnostics"] = cupis_review_diagnostics(record)
        result.append(entry)
    return result


def parsed_record_html(record: dict | None) -> str:
    """Show parsed fields and allow explicit corrections for an ambiguous post."""
    if not record:
        return ""
    legs = record.get("legs") or []
    no_legs = not legs
    if no_legs:
        legs = [{}]

    labels = {
        "event": "Матч/участник",
        "selection": "Рынок и выбор",
        "odds": "Коэффициент",
        "stake": "Сумма ставки",
    }
    source = record.get("source_label") or record.get("source_chat_id") or ""
    rule = get_channel_rule(source)
    settled_status_only = is_status_odds_only_source(record) and any(
        (leg.get("reported_status") or record.get("reported_status")) in {"WIN", "LOSS", "REFUND"}
        for leg in legs
    )
    if settled_status_only:
        required = rule.get("settled_review_fields") or ["odds"]
        labels = {name: labels[name] for name in required if name in labels}
        heading = "Статус распознан — проверьте только коэффициент:"
    else:
        if is_status_odds_only_source(record):
            antigol_report = (
                rule.get("parser_profile") == "antigol_daily_report"
                and any(leg.get("source_bet_id") is not None for leg in legs)
            )
            required = (
                rule.get("unsettled_report_fields") or ["odds"]
                if antigol_report else
                rule.get("unsettled_fields") or ["event", "selection", "odds"]
            )
            labels = {name: labels[name] for name in required if name in labels}
        heading = (
            "Ставка не распознана — заполните поля по тексту и скриншоту:"
            if no_legs else "Распознавание сборщика — можно исправить поля:"
        )
    blocks = [f'<section class="parsed"><strong>{heading}</strong>']
    for index, leg in enumerate(legs):
        fields = []
        for name, label in labels.items():
            value = escape(str(leg.get(name) or ""), quote=True)
            fields.append(
                f'<label>{label}<input class="review-field" data-leg-index="{index}" '
                f'data-field="{name}" value="{value}" autocomplete="off"></label>'
            )
        status = str(leg.get("reported_status") or record.get("reported_status") or "")
        if not settled_status_only:
            options = ['<option value="">Статус не указан</option>']
            for code, label in (("WIN", "WIN"), ("LOSS", "LOSS"), ("REFUND", "REFUND")):
                selected = " selected" if status == code else ""
                options.append(f'<option value="{code}"{selected}>{label}</option>')
            fields.append(
                f'<label>Явный статус<select class="review-field" data-leg-index="{index}" '
                f'data-field="reported_status">{"".join(options)}</select></label>'
            )
        blocks.append(f'<fieldset><legend>Позиция {index + 1}</legend>{"".join(fields)}</fieldset>')
        warnings = [str(value) for value in leg.get("warnings") or []]
        if warnings:
            blocks.append(f'<p class="warning">Проверить: {escape("; ".join(warnings))}</p>')
    blocks.append("</section>")
    return "".join(blocks)


def make_page(posts: list[dict], state: dict, token: str, source: str = "@solovyev_project") -> bytes:
    review_map = state.get("reviews", {})
    page = """<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>TELEGA_CAPTURE — проверка постов</title><style>
body{max-width:900px;margin:auto;padding:14px;font:16px system-ui;background:#111;color:#eee}.post{border:1px solid #666;border-radius:12px;padding:14px;margin:18px 0}.empty{padding:20px;border:1px solid #3b6;border-radius:12px;color:#bdf2cd}
header{display:flex;justify-content:space-between}.status{color:#ffcc66}.meta{opacity:.7;font-size:.9em}pre{white-space:pre-wrap;overflow-wrap:anywhere}
figure{margin:12px 0}img,video{max-width:100%;max-height:75vh;display:block;margin:8px auto}.full-image{display:block;cursor:zoom-in}.open-full{display:inline-block;padding:6px 9px;border:1px solid #777;border-radius:6px;text-decoration:none}textarea{display:block;width:100%;min-height:8em;box-sizing:border-box;margin:6px 0;padding:10px;font:15px monospace}
button{padding:10px 14px;margin:8px 8px 0 0}.parsed{border:1px solid #596779;border-radius:8px;padding:10px;margin:12px 0}.parsed fieldset{border:1px solid #596779;border-radius:8px;margin:10px 0;padding:10px}.parsed label{display:block;margin:8px 0}.parsed input,.parsed select{display:block;width:100%;box-sizing:border-box;padding:9px;margin-top:4px;font:inherit}.warning{color:#ffcc66}a{color:#82b7ff}.actions{margin-top:8px}.ocr-print{display:none}
@media print{body{max-width:none;padding:0;background:white;color:black}.post{break-inside:avoid;page-break-after:always;border:0;border-bottom:1px solid #777;border-radius:0;margin:0;padding:8mm}.actions,.export{display:none}a{color:black;text-decoration:none}img{max-height:58vh}textarea.ocr{display:none}.ocr-print{display:block;white-space:pre-wrap;overflow-wrap:anywhere;font:10pt monospace;border:1px solid #aaa;padding:5mm}}
</style><h1 class="export">Неоднозначные ставки</h1><p class="export">Показаны карточки с неоднозначными ставками и посты, связанные с несопоставленными отчётами. Каждый пост открыт целиком со всеми вложениями.</p><button class="export" onclick="window.open('/print','_blank')">Открыть страницу экспорта PDF</button><p class="export">Осталось карточек: <span id="remaining">__COUNT__</span></p>__CARDS__
<script>document.querySelectorAll('.review-field').forEach(x=>{x.addEventListener('input',()=>x.dataset.dirty='1');x.addEventListener('change',()=>x.dataset.dirty='1')});async function saveReview(button,status){const post=button.closest('.post'),ocr={},field_corrections={};post.querySelectorAll('textarea.ocr').forEach(x=>ocr[x.dataset.sha]=x.value);post.querySelectorAll('.review-field[data-dirty="1"]').forEach(x=>{const i=x.dataset.legIndex;field_corrections[i]??={};field_corrections[i][x.dataset.field]=x.value.trim()});try{let r=await fetch('/review',{method:'POST',headers:{'Content-Type':'application/json','X-Gallery-Token':'__TOKEN__'},body:JSON.stringify({key:post.dataset.key,status,ocr_corrections:ocr,field_corrections})});if(!r.ok){const detail=await r.text();throw Error(r.status+': '+detail)}post.dataset.status=status;post.querySelector('.status').textContent=status==='correct'?'Проверено':'Нужны изменения';if(status==='correct'){post.remove();document.getElementById('remaining').textContent=document.querySelectorAll('.post').length;}}catch(e){alert('Не удалось сохранить проверку: '+e.message)}}</script></html>"""
    cards = [make_post_card(post, review_map.get(post["key"], {}), i, source) for i, post in enumerate(posts, 1)]
    content = "".join(cards) if cards else '<p class="empty">Неоднозначных карточек нет.</p>'
    return page.replace("__COUNT__", str(len(posts))).replace("__CARDS__", content).replace("__TOKEN__", token).encode("utf-8")


def make_post_card(post: dict, review: dict, index: int, source: str = "@solovyev_project") -> str:
    status = review.get("status", "pending")
    label = {"pending": "Нужно проверить", "correct": "Проверено", "changes": "Нужны изменения"}.get(status, "Нужно проверить")
    source_id = post.get("source_message_id")
    source_username = str(post.get("source_username") or source.lstrip("@"))
    source_name = str(post.get("source_name") or source_username)
    media = []
    for attachment in post.get("attachments", []):
        digest, mime = attachment["sha256"], attachment.get("mime", "")
        if mime.startswith("image/"):
            conf = attachment.get("ocr_confidence")
            conf_text = f"Средняя уверенность OCR: {conf}%" if conf is not None else "Уверенность OCR недоступна"
            text = review.get("ocr_corrections", {}).get(digest, attachment.get("ocr_text", ""))
            media.append(f'<figure><a class="full-image" href="/media/{digest}" target="_blank" rel="noopener" title="Открыть оригинал"><img loading="lazy" src="/media/{digest}" alt="Вложение {digest[:12]}"></a><a class="open-full" href="/media/{digest}" target="_blank" rel="noopener">Открыть скриншот полностью</a><figcaption>{escape(conf_text)} {escape(attachment.get("ocr_note", ""))}</figcaption><label>OCR — проверь и исправь:<textarea data-sha="{digest}" class="ocr">{escape(text)}</textarea></label><pre class="ocr-print" data-sha="{digest}"></pre></figure>')
        elif mime.startswith("video/"):
            media.append(f'<video controls src="/media/{digest}"></video>')
        else:
            media.append(f'<p>Вложение: {escape(attachment.get("filename", "файл"))}</p>')
    link = f'<a target="_blank" rel="noopener" href="https://t.me/{escape(source_username, quote=True)}/{int(source_id)}">Открыть исходный пост</a>' if source_id else "Источник поста не определён"
    ids = ", ".join(map(str, post.get("saved_message_ids", [])))
    diagnostic = post.get("_review_diagnostics")
    diagnostic_html = ""
    if diagnostic:
        missing = ", ".join(diagnostic.get("missing") or []) or "нет"
        diagnostic_html = (
            '<p class="review-diagnostic">Сборщик видит: статус — '
            f'{escape(str(diagnostic.get("status") or "не распознан"))}; '
            f'коэффициент — {escape(str(diagnostic.get("odds") or "не распознан"))}. '
            f'Не распознано: {escape(missing)}.</p>'
        )
    return (f'<article class="post" data-key="{escape(post["key"], quote=True)}" data-status="{escape(str(status), quote=True)}"><header><strong>Пост №{index} · {escape(source_name)} · ID {escape(str(source_id or "не указан"))}</strong><span class="status">{label}</span></header>'
            f'<p class="meta">Дата оригинала: {escape(str(post.get("source_date") or "неизвестна"))} · Дата сохранения: {escape(str(post.get("date") or "неизвестна"))} · ID в Избранном: {escape(ids)}</p>{link}{diagnostic_html}'
            f'{parsed_record_html(post.get("_parsed_record"))}<pre class="post-text">{escape(post.get("text") or "[текст поста отсутствует]")}</pre>{"".join(media)}'
            f'<div class="actions"><button onclick="saveReview(this,\'correct\')">Проверено</button><button onclick="saveReview(this,\'changes\')">Нужны изменения</button></div></article>')


def make_print_page(posts: list[dict], state: dict, source: str = "@solovyev_project") -> bytes:
    review_map = state.get("reviews", {})
    cards = []
    for index, post in enumerate(posts, 1):
        review = review_map.get(post["key"], {})
        source_id = post.get("source_message_id")
        source_username = str(post.get("source_username") or source.lstrip("@"))
        source_name = str(post.get("source_name") or source_username)
        source_link = source_message_link(
            source, source_id, source_username=source_username,
            source_peer_id=post.get("source_peer_id"),
        )
        attachments = []
        for attachment in post.get("attachments", []):
            digest = attachment["sha256"]
            mime = attachment.get("mime", "")
            if mime.startswith("image/"):
                text = review.get("ocr_corrections", {}).get(digest, attachment.get("ocr_text", ""))
                attachments.append(
                    f'<figure><a href="/media/{digest}" target="_blank" rel="noopener"><img src="/media/{digest}" alt="Изображение {digest[:12]}"></a><a href="/media/{digest}" target="_blank" rel="noopener">Открыть скриншот полностью</a>'
                    f'<figcaption>{escape(attachment.get("ocr_note", ""))}</figcaption>'
                    f'<pre>{escape(text or "[OCR-текст отсутствует]")}</pre></figure>'
                )
            elif mime.startswith("video/"):
                attachments.append(f'<p>Видеовложение: {escape(attachment.get("filename", "видео"))}</p>')
            else:
                attachments.append(f'<p>Вложение: {escape(attachment.get("filename", "файл"))}</p>')
        link = f'<p><a href="{escape(source_link, quote=True)}">Открыть исходный пост</a></p>' if source_link else ""
        cards.append(
            f'<article><h2>Пост №{index} · {escape(str(post.get("source_name") or "Олег Соловьев"))} · ID {escape(str(source_id or "не указан"))}</h2>'
            f'<p>Дата оригинала: {escape(str(post.get("source_date") or "неизвестна"))} · Дата сохранения: {escape(str(post.get("date") or "неизвестна"))}</p>{link}'
            f'<pre>{escape(post.get("text") or "[текст поста отсутствует]")}</pre>{"".join(attachments)}</article>'
        )
    html = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>TELEGA_CAPTURE — экспорт постов</title>
<style>body{font:14px Arial,sans-serif;max-width:850px;margin:auto;padding:16px;color:#111}button{padding:12px;margin-bottom:14px}article{border-bottom:1px solid #777;padding:12px 0 20px}article:not(:last-child){break-after:page;page-break-after:always}h2{font-size:17px}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:12px monospace}img{display:block;max-width:100%;max-height:66vh;object-fit:contain;margin:10px auto}figure{margin:10px 0}figcaption{font-size:11px;color:#555}@media print{body{max-width:none;padding:0}button{display:none}img{max-height:60vh}}</style></head><body>
<button onclick="window.print()">Печать / сохранить как PDF</button><p>Посты в исходном порядке: __COUNT__</p>__CARDS__</body></html>"""
    return html.replace("__COUNT__", str(len(posts))).replace("__CARDS__", "".join(cards)).encode("utf-8")


def serve(output: Path, parsed_path: Path, host: str, port: int, extra_review_ids: set[int] | None = None, source: str = "@solovyev_project", corrections_path: list[Path] | None = None) -> None:
    output = output.expanduser().resolve(strict=True)
    all_posts = json.loads((output / "saved_posts.json").read_text(encoding="utf-8"))
    state_path = output / "review_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    parsed_path = parsed_path.expanduser().resolve(strict=True)
    extra_review_ids = extra_review_ids or set()
    posts = ambiguous_posts(all_posts, parsed_path, state, extra_review_ids)
    if not posts:
        print("Неоднозначных карточек: 0; повторная галерея не открывается.", flush=True)
        return
    files = {a["sha256"]: output / "media" / a["filename"] for p in posts for a in p.get("attachments", [])}
    if any(not p.is_file() or p.resolve().parent != (output / "media").resolve() for p in files.values()):
        raise ValueError("Вложение отсутствует или находится вне папки проекта")
    token = secrets.token_urlsafe(24)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path == "/":
                payload, content_type = make_page(ambiguous_posts(all_posts, parsed_path, state, extra_review_ids), state, token, source), "text/html; charset=utf-8"
            elif path == "/print":
                payload, content_type = make_print_page(ambiguous_posts(all_posts, parsed_path, state), state, source), "text/html; charset=utf-8"
            elif path.startswith("/media/"):
                digest = path.removeprefix("/media/")
                media_path = files.get(digest)
                if not media_path:
                    self.send_error(404); return
                payload = media_path.read_bytes()
                if sha256(payload).hexdigest() != digest:
                    self.send_error(409, "SHA-256 mismatch"); return
                content_type = mimetypes.guess_type(media_path.name)[0] or "application/octet-stream"
            else:
                self.send_error(404); return
            self.send_response(200); self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload))); self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers(); self.wfile.write(payload)

        def do_POST(self):
            if self.path != "/review" or not secrets.compare_digest(self.headers.get("X-Gallery-Token", ""), token):
                self.send_error(403); return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length > 1_000_000:
                    raise ValueError("Слишком большой запрос")
                value = json.loads(self.rfile.read(length))
                key, status = value.get("key"), value.get("status")
                known = {p["key"] for p in ambiguous_posts(all_posts, parsed_path, state, extra_review_ids)}
                if key not in known or status not in {"correct", "changes"}:
                    raise ValueError("Неизвестный пост или статус")
                corrections = value.get("ocr_corrections", {})
                if not isinstance(corrections, dict) or any(k not in files or not isinstance(v, str) for k, v in corrections.items()):
                    raise ValueError("Некорректные OCR-правки")
                field_corrections = value.get("field_corrections", {})
                allowed_fields = {"event", "selection", "odds", "stake", "reported_status"}
                if not isinstance(field_corrections, dict):
                    raise ValueError("Некорректные исправления полей")
                for leg_index, fields in field_corrections.items():
                    if (not str(leg_index).isdigit() or not isinstance(fields, dict)
                            or any(name not in allowed_fields or not isinstance(field_value, str)
                                   for name, field_value in fields.items())):
                        raise ValueError("Некорректные исправления полей")
                    if ("reported_status" in fields
                            and fields["reported_status"] not in {"", "WIN", "LOSS", "REFUND"}):
                        raise ValueError("Недопустимый статус")
                reviews = state.setdefault("reviews", {})
                prior_review = reviews.get(key, {})
                merged_fields = prior_review.get("field_corrections", {})
                for leg_index, fields in field_corrections.items():
                    merged_fields.setdefault(leg_index, {}).update(fields)
                reviews[key] = {
                    "status": status,
                    "ocr_corrections": corrections,
                    "field_corrections": merged_fields,
                }
                atomic_json(state_path, state)
                if status == "correct":
                    persisted = persist_confirmed_corrections(
                        learned_corrections_path(output, source),
                        parsed_path,
                        all_posts,
                        key,
                        field_corrections,
                    )
                    if not persisted:
                        print(
                            f"Подтверждение {source} [{key}] сохранено, но не перенесено в learned-corrections: "
                            "не удалось сопоставить review с текущим постом и плечами.",
                            flush=True,
                        )
                # Rebuild the candidate file immediately so a saved gallery edit
                # is reflected in the export without another Telegram collection.
                try:
                    rebuild_saved_posts(
                        output / "saved_posts.json",
                        parsed_path,
                        parsed_path if parsed_path.exists() else None,
                        corrections_path or [],
                        source,
                        state_path,
                    )
                except Exception as exc:
                    message = f"Проверка сохранена, но пересборка не выполнена: {exc}"
                    print(message, flush=True)
                    payload = message.encode("utf-8")
                    self.send_response(500); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)
                    return
                payload = b"OK"
                self.send_response(200); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)
            except Exception as exc:
                payload = str(exc).encode("utf-8")
                self.send_response(400); self.send_header("Content-Length", str(len(payload))); self.end_headers(); self.wfile.write(payload)

    server = ThreadingHTTPServer((host, port), Handler)
    url = f"http://127.0.0.1:{port}/"
    print(f"Неоднозначных карточек: {len(posts)}; просмотр: {url}", flush=True)
    opener = shutil.which("termux-open-url")
    if opener and host == "127.0.0.1":
        subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("Остановить сервер: Ctrl+C. Отметки и исправления сохраняются в review_state.json.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()



class CaptureCollectorLockBusy(RuntimeError):
    pass


@contextlib.contextmanager
def capture_collector_lock():
    """CAPTURE_COLLECT_LOCK_V2: whole-session lock shared with the bridge candidate."""
    lock_dir = Path.home() / ".cache" / "termux_bridge"
    lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    dst = lock_dir.lstat()
    if not stat.S_ISDIR(dst.st_mode) or dst.st_uid != os.getuid() or dst.st_mode & 0o077:
        raise RuntimeError("COLLECTOR_LOCK_UNAVAILABLE")
    lock_path = lock_dir / "capture_collect.lock"
    inherited = os.environ.get("CAPTURE_COLLECT_LOCK_FD")
    if inherited is not None:
        try:
            fd = int(inherited)
            st = os.fstat(fd)
            path_st = lock_path.lstat()
        except (ValueError, OSError):
            raise RuntimeError("COLLECTOR_LOCK_UNAVAILABLE") from None
        if (not stat.S_ISREG(st.st_mode) or st.st_dev != path_st.st_dev or st.st_ino != path_st.st_ino
                or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077):
            raise RuntimeError("COLLECTOR_LOCK_UNAVAILABLE")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CaptureCollectorLockBusy("COLLECTOR_BUSY") from None
        yield
        return
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1 or st.st_mode & 0o077:
            raise RuntimeError("COLLECTOR_LOCK_UNAVAILABLE")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise CaptureCollectorLockBusy("COLLECTOR_BUSY") from None
        yield
    finally:
        os.close(fd)


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description="Сбор и построчная ручная проверка постов из Telegram Избранного")
    parser.add_argument("--config", type=Path, default=Path("../TELEGA_CAPTURE-telega-capture-initial-mtproto-module/config.json"))
    parser.add_argument("--session", type=Path, help="Explicit session file; identity is checked as @Ilya0591984")
    parser.add_argument("--source", default="@solovyev_project")
    parser.add_argument("--expected-peer-id", type=int)
    parser.add_argument("--expected-account-id", type=int)
    parser.add_argument("--review-account-peer-id", type=int, action="append", default=[])
    parser.add_argument("--output", type=Path, default=Path.home() / "storage/shared/Download/TELEGA_CAPTURE_MTPROTO/saved-review")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8775)
    parser.add_argument("--parsed", type=Path, help="JSONL после rebuild_saved_posts.py; в галерею попадут только неоднозначные ставки")
    parser.add_argument("--previous", type=Path, help="Предыдущий JSONL, чтобы сохранить ранее подтверждённые поля")
    parser.add_argument("--corrections", type=Path, action="append", help="Файл правок JSONL; можно указать несколько раз")
    parser.add_argument("--serve-only", action="store_true", help="Перезапустить просмотр сохранённого набора без подключения к Telegram")
    parser.add_argument("--collect-only", action="store_true", help="Собрать и пересобрать сохранённые посты без запуска галереи")
    parser.add_argument("--bundle", type=Path, help="Сохранить собранные посты и изображения в ZIP")
    parser.add_argument("--after-source-message-id", type=int,
                        help="Собирать только сохранённые посты с source_message_id больше указанного ID")
    parser.add_argument("--after-saved-message-id", type=int,
                        help="Собирать только сообщения в Избранном с Telegram ID больше указанного ID")
    parser.add_argument("--baseline-posts", type=Path,
                        help="saved_posts.json прежнего сбора; автоматически отсекает уже сохранённые сообщения")
    args = parser.parse_args()
    try:
        _require_allowed_source(args.source, args.expected_peer_id)
    except RuntimeError as exc:
        parser.error(str(exc))
    if args.review_account_peer_id and args.expected_peer_id not in args.review_account_peer_id:
        parser.error("Ожидаемый peer ID должен входить в список источников аккаунта")
    output = args.output.expanduser().resolve()
    incremental = any((
        args.baseline_posts is not None,
        args.after_source_message_id is not None,
        args.after_saved_message_id is not None,
    ))
    try:
        ensure_incremental_output_safe(output, incremental)
    except FileExistsError as exc:
        parser.error(str(exc))
    parsed_path = args.parsed.expanduser().resolve() if args.parsed else output / "rebuilt.jsonl"
    baseline_signatures: dict[int, tuple[str, tuple[str, ...]]] = {}
    if args.baseline_posts:
        baseline_path = args.baseline_posts.expanduser().resolve()
        baseline_records = json.loads(baseline_path.read_text(encoding="utf-8"))
        baseline_ids = [
            int(message_id)
            for post in baseline_records if isinstance(post, dict)
            for message_id in post.get("saved_message_ids") or []
        ]
        if not baseline_ids:
            raise RuntimeError(f"В файле базового сбора нет saved_message_ids: {baseline_path}")
        if args.after_saved_message_id is not None:
            raise RuntimeError("Укажи либо --baseline-posts, либо --after-saved-message-id")
        args.after_saved_message_id = max(baseline_ids)
        print(f"Последний ID старого сбора: {args.after_saved_message_id}", flush=True)
        for post in baseline_records:
            if isinstance(post, dict) and post.get("source_message_id") is not None:
                baseline_signatures[int(post["source_message_id"])] = post_signature(post)
        channel_rule = get_channel_rule(args.source)
        if channel_rule.get("parser_profile") == "na_step_ahead":
            examples_path = Path(__file__).resolve().parents[1] / "training-examples" / "na_step_ahead_2026-11-03.jsonl"
            if examples_path.is_file():
                for line in examples_path.read_text(encoding="utf-8").splitlines():
                    try:
                        example = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if example.get("source_message_id") is not None:
                        signature = (
                            re.sub(r"\s+", " ", str(example.get("source_text") or "")).strip(),
                            tuple(sorted(str(value) for value in example.get("media_sha256") or [] if value)),
                        )
                        baseline_signatures.setdefault(int(example["source_message_id"]), signature)
    if not args.serve_only:
        records, output = asyncio.run(collect(
            args.config, output, args.source, args.after_source_message_id,
            args.after_saved_message_id, baseline_signatures, args.session,
            expected_peer_id=args.expected_peer_id,
            expected_account_id=args.expected_account_id,
            review_account_peer_ids=tuple(args.review_account_peer_id),
        ))
        if not records:
            return 0
        print(f"Распознано изображений: {sum(1 for p in records for a in p['attachments'] if a.get('mime','').startswith('image/'))}", flush=True)
    else:
        refreshed = refresh_profile_image_odds(output, args.source, parsed_path)
        if refreshed:
            print(f"Повторно проверены коэффициенты на неоднозначных карточках: {refreshed}", flush=True)
    previous_path = args.previous.expanduser().resolve() if args.previous else (parsed_path if parsed_path.exists() else None)
    corrections_dir = Path(__file__).resolve().parents[1] / "reviewed-corrections"
    correction_stem = re.sub(r"[^a-z0-9_-]", "", args.source.lstrip("@").casefold())
    repository_corrections = sorted(corrections_dir.glob(f"{correction_stem}*.jsonl"))
    learned_corrections = learned_corrections_path(output, args.source)
    learned_corrections.parent.mkdir(parents=True, exist_ok=True)
    if not learned_corrections.exists():
        atomic_jsonl(learned_corrections, [])
    corrections = [
        path for path in [*repository_corrections, learned_corrections, *(args.corrections or [])]
        if path.exists()
    ]
    summary = rebuild_saved_posts(
        output / "saved_posts.json", parsed_path, previous_path, corrections, args.source,
        output / "review_state.json",
    )
    migrated, skipped_reviews = backfill_verified_reviews(output.parent)
    if migrated:
        print(f"Проверенные примеры в памяти каналов: {migrated}", flush=True)
    if skipped_reviews:
        print(
            f"Не перенесено подтверждённых отзывов из-за несовпадения постов или индексов плеч: {skipped_reviews}",
            flush=True,
        )
    bet_summary = f"Ставок: {summary['bet_records']}"
    if summary.get("express_parent_records") and summary.get("express_leg_single_records"):
        bet_summary += (
            f" ({summary['express_parent_records']} экспрессов + "
            f"{summary['express_leg_single_records']} одиночных плеч)"
        )
    print(f"{bet_summary}; неоднозначных: {summary['records_needing_review']}; не связанных отчётов: {summary['unmatched_outcome_updates']}", flush=True)
    extra_review_ids = set()
    for detail in summary.get("unmatched_outcome_details", []):
        message_id = detail.get("source_message_id")
        if message_id is not None:
            extra_review_ids.add(int(message_id))
        for reference in detail.get("references") or []:
            if str(reference.get("channel") or "").casefold() == args.source.lstrip("@").casefold():
                referenced_id = reference.get("message_id")
                if referenced_id is not None:
                    extra_review_ids.add(int(referenced_id))
    if args.bundle:
        bundle_path = args.bundle.expanduser().resolve()
        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        included = set()
        with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in (output / "saved_posts.json", parsed_path, output / "review_state.json"):
                if path.is_file() and path not in included:
                    archive.write(path, path.relative_to(output) if path.is_relative_to(output) else Path("parsed") / path.name)
                    included.add(path)
            media_dir = output / "media"
            if media_dir.is_dir():
                for path in media_dir.rglob("*"):
                    if path.is_file() and path not in included:
                        archive.write(path, path.relative_to(output))
                        included.add(path)
        print(f"Архив сбора: {bundle_path}; файлов: {len(included)}", flush=True)

    if args.collect_only:
        return 0

    serve(output, parsed_path, args.host, args.port, extra_review_ids, args.source, corrections)
    return 0


if __name__ == "__main__":
    try:
        with capture_collector_lock():
            raise SystemExit(main())
    except CaptureCollectorLockBusy:
        print("COLLECTOR_BUSY", file=sys.stderr)
        raise SystemExit(75) from None
    except (OSError, RuntimeError):
        print("COLLECTOR_LOCK_UNAVAILABLE", file=sys.stderr)
        raise SystemExit(78) from None
